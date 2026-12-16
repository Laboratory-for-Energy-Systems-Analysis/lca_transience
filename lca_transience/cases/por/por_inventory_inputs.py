"""Prepare optional manifest-selected port inputs without importing Brightway.

The manifest, variant and scenario paths are supplied by the caller.
The native-steam reference and fresh output directory have manifest-based defaults.
Source workbooks and public descriptors are read only. Generated inputs, plans
and provenance belong to a private run directory, never to the release source.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import argparse
import importlib.util
import json
from pathlib import Path
import re
import shutil

from lca_transience.core.inventory_validation import check_inventory
from lca_transience.cases.por.por_input_validation import check_scenario_variables, sha256

ROOT = Path(__file__).resolve().parents[3]


def _manifest_file(folder, filename):
    path = (folder / filename).resolve(strict=True)
    if not path.is_relative_to(folder) or not path.is_file():
        raise ValueError("Manifest resources must be files inside the input directory.")
    return path


def _write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")


def _convert_inputs(configuration, sources, sidecars, native):
    spec = importlib.util.spec_from_file_location("port_input_converter", ROOT / "0_convert_ITOM_por_to_iamc.py")
    converter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(converter)
    return converter.main(config_path=configuration, scenario_inputs=sources,
                          write=False, complete_absent=True, port_market_flows=True,
                          steam_market_config=sidecars.get("steam"),
                          steam_native_reference=native,
                          ccs_flue_gas_config=sidecars.get("ccs"))


@dataclass(frozen=True)
class PreparedInputs:
    directory: Path
    descriptor_path: Path
    config_path: Path
    workbook_path: Path
    carbon_policy_path: Path
    steam_plan_path: Path | None
    ccs_plan_path: Path | None
    valid_years: tuple
    fingerprints: dict
    inventory_snapshot: dict

    def require_years(self, years):
        missing = set(years) - set(self.valid_years)
        if missing:
            raise ValueError(f"Years lack verified input coverage: {sorted(missing)}")
        return self

    def verify(self):
        for name, digest in self.fingerprints.items():
            if sha256(self.directory / name) != digest:
                raise ValueError(f"Prepared input changed: {name}; prepare fresh inputs.")
        return self

    def linking_policy(self):
        from lca_transience.cases.por.por_supplier_linking import PorLinkingPolicy
        self.verify()
        return PorLinkingPolicy.from_files(
            self.config_path, self.workbook_path, steam_plan_path=self.steam_plan_path)

    def attach_capture(self, builder, *, stage, enabled=True):
        self.verify()
        if self.ccs_plan_path is None or not enabled:
            return False
        from lca_transience.cases.por.por_flue_gas_ccs import attach_capture
        return attach_capture(builder, plan_path=self.ccs_plan_path,
                              report_dir=self.directory / "audit" / stage / "ccs")


def prepare_inventory_inputs(*, manifest_path, variant, scenario_inputs,
                             native_steam_reference=None, output_dir=None,
                             descriptor_path=ROOT / "datapackages/datapackage_itom_por.json",
                             carbon_policy_path=ROOT / "configuration_file/por_carbon_emissions.yaml"):
    """Validate and freeze one explicitly selected variant in a NEW directory.

    Both scenario sources are required. An omitted output directory is a new
    timestamped child of the manifest's prepared directory. Coefficients are read from
    the supplied inventory and sidecars; no missing value is invented.
    """
    manifest_path = Path(manifest_path).expanduser().resolve(strict=True)
    folder = manifest_path.parent
    manifest = json.loads(manifest_path.read_text())
    if not isinstance(variant, str) or variant not in manifest["variants"]:
        raise ValueError("Select an exact variant from the supplied manifest.")
    selected = manifest["variants"][variant]
    configuration = _manifest_file(folder, selected["yaml"])
    workbook = _manifest_file(folder, selected["workbook_merged"])
    if not isinstance(scenario_inputs, dict):
        raise ValueError("Supply explicit CL and OCE scenario workbooks.")
    sources = {name: Path(path).expanduser().resolve(strict=True)
               for name, path in scenario_inputs.items()}
    if set(sources) != {"CL", "OCE"}:
        raise ValueError("Supply explicit CL and OCE scenario workbooks.")
    descriptor_path = Path(descriptor_path).expanduser().resolve(strict=True)
    carbon_policy_path = Path(carbon_policy_path).expanduser().resolve(strict=True)
    descriptor = json.loads(descriptor_path.read_text())
    if descriptor.get("name") != "itom_por":
        raise ValueError("Expected the port descriptor named itom_por.")
    names = [r["name"] for r in descriptor["resources"]]
    if len(names) != len(set(names)) or set(names) != {"config", "inventories", "scenario_data"}:
        raise ValueError("Expected exactly config, inventories and scenario_data resources.")
    if output_dir is None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", variant):
            raise ValueError("Select a filename-safe variant for the default prepared directory.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        output_dir = folder / "prepared" / f"{variant}_{stamp}"
    output = Path(output_dir).expanduser().resolve()
    if output.exists():
        raise FileExistsError("Choose a fresh output directory; existing inputs are never replaced.")
    # Only manifest-listed, checksummed sidecars may activate runtime adapters.
    sidecars = {}
    for role, prefix in (("steam", "steam_market"), ("ccs", "ccs_flue_gas")):
        candidate = folder / f"{prefix}_{variant}.json"
        if candidate.exists():
            sidecars[role] = _manifest_file(folder, candidate.name)
    if "ccs" in sidecars and "steam" not in sidecars:
        raise ValueError("Capture requires the inventory-basis steam sidecar.")
    native = None
    if "steam" in sidecars:
        if native_steam_reference is None:
            filename = manifest.get("native_steam_reference")
            if not isinstance(filename, str) or not filename:
                raise ValueError("Steam requires a manifest-listed native_steam_reference; "
                                 "rebuild the inputs or supply native_steam_reference explicitly.")
            native = _manifest_file(folder, filename)
            if sha256(native) != manifest["checksums"].get(filename):
                raise ValueError(f"Input checksum mismatch: {filename}")
        else:
            native = Path(native_steam_reference).expanduser().resolve(strict=True)
            # An extension verified against one build must not replace a different recipe.
            base_hash = json.loads(native.read_text(encoding="utf-8")).get("base_reference_sha256")
            if base_hash is not None:
                filename = manifest.get("native_steam_reference")
                if (not filename or base_hash != manifest["checksums"].get(filename)
                        or sha256(_manifest_file(folder, filename)) != base_hash):
                    raise ValueError("Extended steam reference does not match the build's original reference.")
    for path in [configuration, workbook, *sidecars.values()]:
        if sha256(path) != manifest["checksums"].get(path.name):
            raise ValueError(f"Input checksum mismatch: {path.name}")
    original = {manifest_path, configuration, workbook, descriptor_path,
                carbon_policy_path, *sources.values(), *sidecars.values()}
    if native is not None:
        original.add(native)
    before = {path: sha256(path) for path in original}
    check_inventory(workbook).raise_if_invalid()
    converted = _convert_inputs(configuration, sources, sidecars, native)
    audit = converted["audit_data"]
    data = converted["data"]
    check_scenario_variables(configuration, data, converter_audit=audit)
    available_years = {int(c) for c in data if str(c).isdigit()}
    valid_years = tuple(sorted(available_years & set(
        json.loads(native.read_text())["valid_run_years"] if native else available_years)))
    if not valid_years:
        raise ValueError("No scenario years have verified inventory coverage.")
    for path, digest in before.items():
        if sha256(path) != digest:
            raise ValueError(f"Source changed during preparation: {path.name}")
    # Validation completes before the first destination is created.
    output.mkdir(parents=True, exist_ok=False)
    try:
        inputs = output / "inputs"
        inputs.mkdir()
        destinations = {workbook: inputs / "lci-itom_por.xlsx",
                        configuration: inputs / "config.yaml",
                        carbon_policy_path: inputs / "carbon_policy.yaml"}
        for index, path in enumerate(sorted(original - set(destinations), key=str)):
            destinations[path] = inputs / f"source_{index}{path.suffix}"
        for path, destination in destinations.items():
            shutil.copyfile(path, destination)
            if sha256(destination) != before[path] or sha256(path) != before[path]:
                raise ValueError(f"Source changed while copying: {path.name}")
        data_path = inputs / "scenario_data.csv"
        data.to_csv(data_path, index=False)
        steam_path = ccs_path = None
        if "steam_market" in audit:
            steam_path = inputs / "steam_plan.json"
            _write_json(steam_path, audit["steam_market"]["plan"])
        if "ccs_flue_gas" in audit:
            ccs_path = inputs / "ccs_plan.json"
            plan = audit["ccs_flue_gas"]
            plan["source_sha256"] = {str(destinations[path]): digest for path, digest in before.items()}
            _write_json(ccs_path, plan)
        resources = {"config": destinations[configuration],
                     "inventories": destinations[workbook], "scenario_data": data_path}
        for resource in descriptor["resources"]:
            resource["path"] = resources[resource["name"]].relative_to(output).as_posix()
        descriptor_target = output / "datapackage.json"
        _write_json(descriptor_target, descriptor)
        fingerprints = {p.relative_to(output).as_posix(): sha256(p)
                        for p in output.rglob("*") if p.is_file()}
        proof = output / "prepared_inputs.json"
        _write_json(proof, dict(schema_version=1, variant=variant,
                               inventory_version=manifest["inventory_version"],
                               sources={str(p): digest for p, digest in before.items()},
                               artifacts=fingerprints))
        fingerprints[proof.relative_to(output).as_posix()] = sha256(proof)
        snapshot = dict(source_path=str(workbook), staged_path=str(destinations[workbook]),
                        snapshot_path=str(destinations[workbook]), sha256=before[workbook],
                        manifest_path=str(proof))
        return PreparedInputs(output, descriptor_target, destinations[configuration],
                              destinations[workbook], destinations[carbon_policy_path],
                              steam_path, ccs_path, valid_years, fingerprints, snapshot).verify()
    except BaseException:
        # Only this function's newly created directory is removed on failure.
        shutil.rmtree(output)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--variant", required=True)
    parser.add_argument("--scenario-cl", required=True, type=Path)
    parser.add_argument("--scenario-oce", required=True, type=Path)
    parser.add_argument("--native-steam-reference", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    result = prepare_inventory_inputs(manifest_path=args.manifest, variant=args.variant,
                                     scenario_inputs={"CL": args.scenario_cl, "OCE": args.scenario_oce},
                                     native_steam_reference=args.native_steam_reference,
                                     output_dir=args.output_dir)
    print("Prepared descriptor:", result.descriptor_path)


if __name__ == "__main__":
    main()
