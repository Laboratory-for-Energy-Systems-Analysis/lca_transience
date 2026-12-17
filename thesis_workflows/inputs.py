"""Freeze research inputs while delegating inventory physics to the public API."""
from pathlib import Path
from dataclasses import dataclass, asdict
import json
import shutil

from .records import sha256, write_json, verify_files


@dataclass(frozen=True)
class Selection:
    tag: str
    manifest: str
    variant: str = "itom-rebuild-economic"
    scenarios: tuple = ("CL",)
    years: tuple = (2050,)
    capture: bool = True
    metals_case: str = "baseline"
    lifetime_change: float | None = None
    material_efficiency: float | None = None

    def validate(self):
        if not self.scenarios or len(set(self.scenarios)) != len(self.scenarios) or set(self.scenarios) - {"CL", "OCE"}:
            raise ValueError("Select unique CL/OCE cases.")
        if not self.years or len(set(self.years)) != len(self.years) or any(type(y) is not int for y in self.years):
            raise ValueError("Select unique integer years.")
        if type(self.capture) is not bool:
            raise ValueError("Capture selection must be boolean.")
        manifest = json.loads(Path(self.manifest).read_text())
        if self.variant not in manifest["variants"]:
            raise ValueError("Select a variant in the pinned manifest.")
        for name, digest in manifest["checksums"].items():
            source = (Path(self.manifest).parent / name).resolve(strict=True)
            if not source.is_relative_to(Path(self.manifest).resolve().parent):
                raise ValueError("Manifest paths must stay inside the build.")
            if sha256(source) != digest:
                raise ValueError("Pinned inventory checksum mismatch.")
        return self

    def dictionary(self):
        self.validate()
        return json.loads(json.dumps(asdict(self)))


def validate_batch(selections):
    for selected in selections:
        selected.validate()
    return tuple(selections)


def freeze_forecast(profile, destination):
    """Use current public YAML; private scenario tables are profile overrides."""
    destination = profile.writable(destination)
    destination.mkdir(parents=True, exist_ok=False)
    repository = profile.path("repository")
    descriptor_path = repository / "datapackages/datapackage_forecast.json"
    document = json.loads(descriptor_path.read_text())
    sources = {str(descriptor_path): sha256(descriptor_path)}
    for resource in document["resources"]:
        original = profile.data.get("forecast_inputs", {}).get(resource["name"])
        source = Path(original).resolve(strict=True) if original else (repository / resource["path"]).resolve(strict=True)
        sources[str(source)] = sha256(source)
        target = destination / source.name
        if target.exists():
            raise ValueError("Ambiguous FORECAST resource basename.")
        shutil.copyfile(source, target)
        resource["path"] = target.name
        if sha256(target) != sources[str(source)]:
            raise ValueError("FORECAST input changed while copying.")
    verify_files(sources)
    write_json(destination / "datapackage.json", document)
    return destination / "datapackage.json", sources


def prepare(profile, selection, directory):
    from lca_transience.cases.por.por_inventory_inputs import prepare_inventory_inputs
    prepared = prepare_inventory_inputs(
        manifest_path=selection.manifest, variant=selection.variant,
        scenario_inputs=profile.data["scenario_inputs"],
        native_steam_reference=profile.data.get("native_steam_reference"),
        output_dir=profile.writable(Path(directory) / "prepared"))
    prepared.require_years(selection.years)
    return prepared


def freeze_policy(profile, directory):
    repository = profile.path("repository")
    destination = profile.writable(Path(directory) / "policy")
    destination.mkdir(parents=True, exist_ok=False)
    # Relative locations in the upstream policy remain valid in the frozen copy.
    for relative in ["configuration_file/metals_scenario_policy.yaml",
                     "primary_vs_secondary_metals/scenario_data"]:
        source, target = repository / relative, destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copyfile(source, target)
    return destination / "configuration_file/metals_scenario_policy.yaml"
