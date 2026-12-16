"""Public input-preparation tests using only invented temporary fixtures."""
import importlib.util
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd
import yaml
from openpyxl import Workbook

from lca_transience.cases.por import por_inventory_inputs as inputs
from lca_transience.cases.por.por_input_validation import sha256


def fixture(folder):
    source = folder / "private"
    source.mkdir()
    workbook = source / "inventory.xlsx"
    wb = Workbook()
    for row in [["Database", "example database"], ["Activity", "example activity"], ["reference product", "example product"],
                ["unit", "kilogram"], ["location", "NL"], ["Exchanges"],
                ["name", "amount", "unit", "type", "reference product", "location", "categories"],
                ["example activity", 1., "kilogram", "production", "example product", "NL", None]]:
        wb.active.append(row)
    wb.save(workbook)
    config = source / "config.yaml"
    config.write_text(yaml.safe_dump({"production pathways": {"example": {
        "production volume": {"variable": "Final Product|example|route"}}}}))
    manifest = source / "manifest.json"
    manifest.write_text(json.dumps(dict(inventory_version="example-version",
        variants={"example": dict(yaml=config.name, workbook_merged=workbook.name)},
        checksums={p.name: sha256(p) for p in [config, workbook]})))
    scenarios = {}
    for case in ["CL", "OCE"]:
        path = source / (case + ".xlsx")
        path.write_bytes(b"invented scenario fixture; converter stub supplies the table")
        scenarios[case] = path
    data = pd.DataFrame([dict(model="example", scenario=case, region="NL",
        variables="Final Product|example|route", unit="kt/yr", **{"2035": 3., "2050": 4.})
        for case in ["CL", "OCE"]])
    descriptor = folder / "descriptor.json"
    descriptor.write_text(json.dumps(dict(name="itom_por", resources=[
        dict(name=name, path="unused") for name in ["config", "inventories", "scenario_data"]])))
    return dict(manifest_path=manifest, variant="example", scenario_inputs=scenarios,
                native_steam_reference=None, output_dir=folder / "prepared", descriptor_path=descriptor), data


class PreparedInputTests(unittest.TestCase):
    def prepare(self, kwargs, data):
        with patch.object(inputs, "_convert_inputs", return_value=dict(data=data, audit_data={})):
            return inputs.prepare_inventory_inputs(**kwargs)

    def add_bundled_steam(self, kwargs):
        folder = kwargs["manifest_path"].parent
        native = folder / "steam_native_reference.json"
        native.write_text(json.dumps(dict(valid_run_years=[2050])))
        sidecar = folder / "steam_market_example.json"
        sidecar.write_text("{}")
        manifest = json.loads(kwargs["manifest_path"].read_text())
        manifest["native_steam_reference"] = native.name
        manifest["checksums"].update({p.name: sha256(p) for p in [native, sidecar]})
        kwargs["manifest_path"].write_text(json.dumps(manifest))
        return native.resolve()

    def test_three_settings_use_bundled_reference_and_new_utc_directory(self):
        with TemporaryDirectory() as directory:
            kwargs, data = fixture(Path(directory))
            native = self.add_bundled_steam(kwargs)
            required = {key: kwargs[key] for key in ["manifest_path", "variant", "scenario_inputs"]}
            with patch.object(inputs, "_convert_inputs", return_value=dict(data=data, audit_data={})) as convert:
                first = inputs.prepare_inventory_inputs(**required)
                second = inputs.prepare_inventory_inputs(**required)
            self.assertEqual(convert.call_args.args[3], native)
            self.assertEqual(first.valid_years, (2050,))
            self.assertEqual(first.directory.parent, kwargs["manifest_path"].parent.resolve() / "prepared")
            self.assertRegex(first.directory.name, r"^example_\d{8}T\d{12}Z$")
            self.assertNotEqual(first.directory, second.directory)
            first.verify()

    def test_three_and_five_settings_freeze_identical_inputs_except_output_paths(self):
        with TemporaryDirectory() as directory:
            kwargs, data = fixture(Path(directory))
            native = self.add_bundled_steam(kwargs)
            ccs = native.parent / "ccs_flue_gas_example.json"
            ccs.write_text("{}")
            manifest = json.loads(kwargs["manifest_path"].read_text())
            manifest["checksums"][ccs.name] = sha256(ccs)
            kwargs["manifest_path"].write_text(json.dumps(manifest))
            audit = dict(steam_market=dict(plan=dict(buyers=[], own_producers=[])), ccs_flue_gas={})
            required = {key: kwargs[key] for key in ["manifest_path", "variant", "scenario_inputs"]}
            with patch.object(inputs, "_convert_inputs", side_effect=lambda *args, **kw:
                              dict(data=data.copy(), audit_data=deepcopy(audit))):
                automatic = inputs.prepare_inventory_inputs(**required)
                explicit = inputs.prepare_inventory_inputs(**required, native_steam_reference=native,
                                                           output_dir=Path(directory) / "explicit")
            left = {p.relative_to(automatic.directory) for p in automatic.directory.rglob("*") if p.is_file()}
            right = {p.relative_to(explicit.directory) for p in explicit.directory.rglob("*") if p.is_file()}
            self.assertEqual(left, right)
            for name in left:
                a, b = automatic.directory / name, explicit.directory / name
                if name.as_posix() == "inputs/ccs_plan.json":
                    def relative_plan(path, root):
                        plan = json.loads(path.read_text())
                        plan["source_sha256"] = {Path(k).relative_to(root): v
                                                 for k, v in plan["source_sha256"].items()}
                        return plan
                    self.assertEqual(relative_plan(a, automatic.directory), relative_plan(b, explicit.directory))
                elif name.as_posix() == "prepared_inputs.json":
                    # Provenance stores the path-dependent capture-plan hash.
                    x, y = json.loads(a.read_text()), json.loads(b.read_text())
                    x["artifacts"].pop("inputs/ccs_plan.json")
                    y["artifacts"].pop("inputs/ccs_plan.json")
                    self.assertEqual(x, y)
                else:
                    self.assertEqual(sha256(a), sha256(b), str(name))

    def test_bundled_reference_requires_listing_hash_and_containment(self):
        for mode in ["unlisted", "missing hash", "changed", "escape"]:
            with self.subTest(mode=mode), TemporaryDirectory() as directory:
                kwargs, data = fixture(Path(directory))
                native = self.add_bundled_steam(kwargs)
                manifest = json.loads(kwargs["manifest_path"].read_text())
                if mode == "unlisted":
                    manifest.pop("native_steam_reference")
                elif mode == "missing hash":
                    manifest["checksums"].pop(native.name)
                elif mode == "changed":
                    native.write_text('{"valid_run_years": [2035]}')
                else:
                    outside = Path(directory) / "outside.json"
                    outside.write_text(native.read_text())
                    manifest["native_steam_reference"] = "../outside.json"
                    manifest["checksums"]["../outside.json"] = sha256(outside)
                kwargs["manifest_path"].write_text(json.dumps(manifest))
                kwargs.pop("output_dir")
                with self.assertRaises(ValueError):
                    self.prepare(kwargs, data)
                self.assertFalse((native.parent / "prepared").exists())

    def test_extended_reference_adds_2025_only_for_the_matching_build(self):
        with TemporaryDirectory() as directory:
            kwargs, data = fixture(Path(directory))
            native = self.add_bundled_steam(kwargs)
            data["2025"] = 2.
            override = Path(directory) / "extension.json"
            kwargs["native_steam_reference"] = override
            for digest in ("wrong", sha256(native)):
                override.write_text(json.dumps(dict(valid_run_years=[2025, 2050],
                                                    base_reference_sha256=digest)))
                if digest == "wrong":
                    with self.assertRaisesRegex(ValueError, "Extended steam reference"):
                        self.prepare(kwargs, data)
                else:
                    self.assertEqual(self.prepare(kwargs, data).valid_years, (2025, 2050))

    def test_explicit_reference_overrides_a_broken_bundled_copy(self):
        with TemporaryDirectory() as directory:
            kwargs, data = fixture(Path(directory))
            native = self.add_bundled_steam(kwargs)
            native.write_text("not valid JSON")
            override = Path(directory) / "override.json"
            override.write_text(json.dumps(dict(valid_run_years=[2035])))
            kwargs["native_steam_reference"] = override
            result = self.prepare(kwargs, data)
            self.assertEqual(result.valid_years, (2035,))

    def test_default_output_collision_never_overwrites_existing_inputs(self):
        with TemporaryDirectory() as directory:
            kwargs, data = fixture(Path(directory))
            kwargs.pop("output_dir")
            with patch.object(inputs, "datetime") as clock:
                clock.now.return_value = datetime(2040, 1, 2, tzinfo=timezone.utc)
                result = self.prepare(kwargs, data)
                hashes = dict(result.fingerprints)
                with self.assertRaises(FileExistsError):
                    self.prepare(kwargs, data)
            self.assertEqual(result.fingerprints, hashes)
            result.verify()

    def test_freeze_is_read_only_relative_and_detects_changed_copy(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            kwargs, data = fixture(folder)
            source = {p: sha256(p) for p in folder.rglob("*") if p.is_file()}
            result = self.prepare(kwargs, data)
            self.assertEqual(source, {p: sha256(p) for p in source})
            resources = json.loads(result.descriptor_path.read_text())["resources"]
            self.assertTrue(all(not Path(r["path"]).is_absolute() for r in resources))
            self.assertEqual(set(pd.read_csv(result.directory / "inputs/scenario_data.csv").scenario), {"CL", "OCE"})
            result.verify().require_years([2035, 2050])
            with self.assertRaisesRegex(ValueError, "coverage"):
                result.require_years([2040])
            kwargs["scenario_inputs"]["CL"].write_bytes(b"changed original")
            result.verify()  # A frozen copy does not depend on later source edits.
            result.config_path.write_text("modified frozen copy")
            with self.assertRaisesRegex(ValueError, "changed"):
                result.verify()

    def test_existing_output_and_missing_source_never_fall_back(self):
        with TemporaryDirectory() as directory:
            kwargs, data = fixture(Path(directory))
            kwargs["output_dir"].mkdir()
            marker = kwargs["output_dir"] / "keep.txt"
            marker.write_text("preserve")
            with self.assertRaises(FileExistsError):
                self.prepare(kwargs, data)
            self.assertEqual(marker.read_text(), "preserve")
            kwargs["output_dir"] = Path(directory) / "other"
            kwargs["scenario_inputs"] = None
            with self.assertRaisesRegex(ValueError, "explicit"):
                self.prepare(kwargs, data)
            self.assertFalse(kwargs["output_dir"].exists())

    def test_invalid_checksum_or_scenario_does_not_create_destination(self):
        with TemporaryDirectory() as directory:
            kwargs, data = fixture(Path(directory))
            damaged = data.copy()
            damaged.loc[0, "unit"] = "Mt/year"
            with self.assertRaisesRegex(ValueError, "units"):
                self.prepare(kwargs, damaged)
            self.assertFalse(kwargs["output_dir"].exists())
            configuration = kwargs["manifest_path"].parent / "config.yaml"
            configuration.write_text(configuration.read_text() + "\n# changed")
            with self.assertRaisesRegex(ValueError, "checksum"):
                self.prepare(kwargs, data)
            self.assertFalse(kwargs["output_dir"].exists())

    def test_manifest_resource_cannot_escape_input_directory(self):
        with TemporaryDirectory() as directory:
            kwargs, data = fixture(Path(directory))
            manifest = json.loads(kwargs["manifest_path"].read_text())
            manifest["variants"]["example"]["yaml"] = "../descriptor.json"
            kwargs["manifest_path"].write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "inside"):
                self.prepare(kwargs, data)

    def test_market_members_must_name_existing_pathways(self):
        with TemporaryDirectory() as directory:
            kwargs, data = fixture(Path(directory))
            path = kwargs["manifest_path"].parent / "config.yaml"
            config = yaml.safe_load(path.read_text())
            config["markets"] = [dict(includes=["missing-pathway"])]
            path.write_text(yaml.safe_dump(config))
            manifest = json.loads(kwargs["manifest_path"].read_text())
            manifest["checksums"][path.name] = sha256(path)
            kwargs["manifest_path"].write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "Market includes"):
                self.prepare(kwargs, data)
            self.assertFalse(kwargs["output_dir"].exists())

    def test_capture_is_opt_in_and_uses_prepared_plan(self):
        with TemporaryDirectory() as directory:
            kwargs, data = fixture(Path(directory))
            result = self.prepare(kwargs, data)
            self.assertFalse(result.attach_capture(object(), stage="pathways"))
            from dataclasses import replace
            selected = replace(result, ccs_plan_path=result.directory / "ccs_plan.json")
            with patch("lca_transience.cases.por.por_flue_gas_ccs.attach_capture", return_value=True) as attach:
                self.assertFalse(selected.attach_capture(object(), stage="pathways", enabled=False))
                self.assertTrue(selected.attach_capture(object(), stage="pathways"))
            self.assertEqual(attach.call_args.kwargs["plan_path"], selected.ccs_plan_path)

    def test_sidecar_sources_are_frozen_and_native_years_are_enforced(self):
        with TemporaryDirectory() as directory:
            kwargs, data = fixture(Path(directory))
            source = kwargs["manifest_path"].parent
            manifest = json.loads(kwargs["manifest_path"].read_text())
            for name in ["steam_market_example.json", "ccs_flue_gas_example.json"]:
                path = source / name
                path.write_text("{}")
                manifest["checksums"][name] = sha256(path)
            kwargs["manifest_path"].write_text(json.dumps(manifest))
            native = source / "native.json"
            native.write_text(json.dumps(dict(valid_run_years=[2050])))
            kwargs["native_steam_reference"] = native
            audit = dict(steam_market=dict(plan=dict(buyers=[], own_producers=[])),
                         ccs_flue_gas=dict(source_sha256={"replaced": "replaced"}))
            with patch.object(inputs, "_convert_inputs", return_value=dict(data=data, audit_data=audit)):
                result = inputs.prepare_inventory_inputs(**kwargs)
            result.require_years([2050])
            with self.assertRaisesRegex(ValueError, "coverage"):
                result.require_years([2035])
            plan = json.loads(result.ccs_plan_path.read_text())
            self.assertTrue(plan["source_sha256"])
            for filename, digest in plan["source_sha256"].items():
                self.assertTrue(Path(filename).is_relative_to(result.directory))
                self.assertEqual(sha256(filename), digest)

    def test_failed_copy_removes_only_new_destination(self):
        with TemporaryDirectory() as directory:
            kwargs, data = fixture(Path(directory))
            original = {p: sha256(p) for p in Path(directory).rglob("*") if p.is_file()}
            with patch.object(inputs.shutil, "copyfile", side_effect=OSError("synthetic copy failure")):
                with self.assertRaisesRegex(OSError, "synthetic"):
                    self.prepare(kwargs, data)
            self.assertFalse(kwargs["output_dir"].exists())
            self.assertEqual(original, {p: sha256(p) for p in original})

    def test_sidecars_require_port_market_flag_before_reading_private_inputs(self):
        path = inputs.ROOT / "0_convert_ITOM_por_to_iamc.py"
        spec = importlib.util.spec_from_file_location("example_converter", path)
        converter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(converter)
        with self.assertRaisesRegex(ValueError, "port-market-flows"):
            converter.main(steam_market_config="not-opened.json", write=False)
        with self.assertRaisesRegex(ValueError, "port-market-flows"):
            converter.main(ccs_flue_gas_config="not-opened.json", write=False)


if __name__ == "__main__":
    unittest.main()
