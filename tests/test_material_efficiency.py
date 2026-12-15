"""Physical ledgers, baseline isolation, and both inventory-store export paths."""
from copy import deepcopy
import json
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml

from lca_transience.circularity import material_efficiency as material
from lca_transience.circularity import lifetime_extension as lifetime
from lca_transience.cases.por.por_scenario_inputs import fresh_scenario_definitions
from tests import test_por_classifications as fixtures


# Fabricated test quantities, not ecoinvent data or source-derived shares.
SYNTHETIC_MASS = {
    "aluminium, cast alloy": 40., "aluminium, wrought alloy": 60.,
    "aluminium scrap, post-consumer": 100., "sheet rolling, aluminium": 100.,
    "copper, cathode": 80., "waste copper": 80., "wire drawing, copper": 80.,
}


def turbine():
    policy = material.load_material_efficiency_policy(.1)
    rule = policy.config["rules"][0]
    ds = dict(rule["activity"], code="turbine", classifications=[])
    ds["exchanges"] = [dict(type="production", name=ds["name"], product=ds["reference product"],
                             location="GLO", unit="unit", amount=1, properties={"capacity [MW]": {"amount": 2}})]
    for group in rule["materials"]:
        for role in ("inputs", "manufacturing_scrap", "end_of_life", "processing"):
            for spec in group.get(role, []):
                # Exercise several same-product end-of-life suppliers.
                for share in ((.25, .75) if spec["product"] == "waste copper" else (1.,)):
                    value = SYNTHETIC_MASS[spec["product"]] * share * (-1 if role in ("manufacturing_scrap", "end_of_life") else 1)
                    ds["exchanges"].append(dict(type="technosphere", name=spec["supplier_names"][0],
                        product=spec["product"], unit=spec["unit"], amount=value, location="GLO",
                        formula="source_parameter", **{"uncertainty type": 2, "loc": math.log(abs(value)), "scale": .2}))
    ds["exchanges"].extend([
        dict(type="technosphere", name="assembly electricity", product="electricity, medium voltage", unit="kilowatt hour", amount=12.0),
        dict(type="technosphere", name="water supply", product="water", unit="cubic meter", amount=2.),
        dict(type="biosphere", name="Carbon dioxide, fossil", unit="kilogram", amount=5.),
        dict(type="biosphere", name="Water", unit="cubic meter", amount=1.5),
    ])
    return ds


class MaterialEfficiencyTests(unittest.TestCase):
    def setUp(self):
        self.policy = material.load_material_efficiency_policy(.1)

    def test_balanced_design_preserves_service_and_unselected_flows(self):
        original = turbine()
        source = deepcopy(original)
        revised, rows = material.plan_activity(original, self.policy, 2050)
        self.assertEqual(original, source)
        self.assertEqual(revised["exchanges"][0], original["exchanges"][0])
        self.assertEqual(revised["exchanges"][-4:], original["exchanges"][-4:])
        self.assertEqual({r["material"] for r in rows}, {"aluminium", "copper"})
        for row in rows:
            self.assertAlmostEqual(row["amount_after"], row["amount_before"] * .9)
            self.assertAlmostEqual(row["material_input_after"], row["end_of_life_after"])
            self.assertEqual(row["manufacturing_scrap_after"], 0)
            exchange = revised["exchanges"][row["exchange_index"]]
            self.assertNotIn("formula", exchange)
            self.assertAlmostEqual(exchange["loc"], math.log(abs(exchange["amount"])))
            self.assertEqual(exchange["scale"], .2)
        self.assertAlmostEqual(next(r["retained_after"] for r in rows if r["material"] == "copper"), 72.0)

    def test_schedule_zero_and_unreviewed_equipment_are_noops(self):
        ds = turbine()
        self.assertIs(material.plan_activity(ds, self.policy, 2025)[0], ds)
        self.assertIs(material.plan_activity(ds, material.load_material_efficiency_policy(0), 2050)[0], ds)
        result, rows = material.plan_activity(ds, self.policy, 2030)
        self.assertAlmostEqual(rows[0]["factor"], .98)
        self.assertAlmostEqual(material.plan_activity(ds, material.load_material_efficiency_policy(.8), 2050)[1][0]["factor"], .8)
        for field, value in (("unit", "kilogram"), ("location", "NL"), ("name", "another turbine")):
            other = deepcopy(ds)
            other[field] = value
            self.assertIs(material.plan_activity(other, self.policy, 2050)[0], other)
        self.assertEqual(self.policy.case_suffix, "_material_efficiency_minus10pct_2050")
        for bad in (True, -1, 1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                material.load_material_efficiency_policy(bad)

    def test_incomplete_or_changed_inventory_stops_instead_of_forcing_a_balance(self):
        for mutation in ("missing", "wrong_sign", "wrong_supplier", "changed_amount", "carbon", "water", "coproduct"):
            ds = turbine()
            if mutation == "missing": ds["exchanges"] = [e for e in ds["exchanges"] if e.get("product") != "waste copper"]
            elif mutation == "wrong_sign": ds["exchanges"][1]["amount"] *= -1
            elif mutation == "wrong_supplier": ds["exchanges"][1]["name"] = "unreviewed provider"
            elif mutation == "changed_amount": ds["exchanges"][1]["amount"] *= .5
            elif mutation in ("carbon", "water"):
                ds["exchanges"][1]["properties"] = {"carbon content" if mutation == "carbon" else "water content": {"amount": .01}}
            else: ds["exchanges"].append(dict(type="production", amount=.1, unit="kilogram"))
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                material.plan_activity(ds, self.policy, 2050)

    def test_duplicate_application_and_tampering(self):
        revised, rows = material.plan_activity(turbine(), self.policy, 2050)
        again, audit = material.plan_activity(revised, self.policy, 2050)
        self.assertIs(again, revised)
        self.assertTrue(all(r["status"] == "already_applied" for r in audit))
        with self.assertRaises(ValueError):
            material.plan_activity(revised, material.load_material_efficiency_policy(.2), 2050)
        revised["exchanges"][-1]["amount"] += 1
        with self.assertRaises(ValueError):
            material.plan_activity(revised, self.policy, 2050)

    def test_manufacturing_losses_are_separate_from_post_use_disposal(self):
        config = deepcopy(self.policy.config)
        group = config["rules"][0]["materials"][1]
        group["manufacturing_scrap"] = [dict(product="copper manufacturing scrap", unit="kilogram", supplier_names=["reviewed scrap treatment"])]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            policy = material.load_material_efficiency_policy(.1, config_path=path)
            ds = turbine()
            for e in ds["exchanges"]:
                if e.get("product") == "waste copper": e["amount"] *= .8
            ds["exchanges"].append(dict(type="technosphere", product="copper manufacturing scrap", name="reviewed scrap treatment",
                                         unit="kilogram", amount=-16.0))
            revised, rows = material.plan_activity(ds, policy, 2050)
            copper = next(r for r in rows if r["material"] == "copper")
            self.assertAlmostEqual(copper["retained_after"], 57.6)
            self.assertAlmostEqual(copper["manufacturing_scrap_after"], 14.4)
            path.write_text(path.read_text()+"\n# changed\n", encoding="utf-8")
            with self.assertRaises(ValueError): policy.verify_sources()

    def test_material_specific_targets_keep_the_notebook_opt_in(self):
        config = deepcopy(self.policy.config)
        config["rules"][0]["materials"][1]["reduction_2050"] = .05
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"policy.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            policy = material.load_material_efficiency_policy(.1, config_path=path)
            _, rows = material.plan_activity(turbine(), policy, 2050)
            self.assertEqual({r["material"]:r["factor"] for r in rows}, {"aluminium": .9, "copper": .95})
            ds = turbine()
            self.assertIs(material.plan_activity(ds, material.load_material_efficiency_policy(0, config_path=path), 2050)[0], ds)

    def test_all_scenarios_commit_atomically_and_export_requires_update(self):
        scenes = [dict(model="remind", year=2050, database=[turbine()]), dict(model="remind", year=2050, database=[turbine()])]
        scenes[1]["database"][0]["exchanges"][1]["amount"] = 1
        original = deepcopy(scenes)
        builder = SimpleNamespace(scenarios=scenes)
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
            material.apply_material_efficiency(builder, policy=self.policy, report_dir=directory, verbose=False, reference_database=[turbine()])
        self.assertEqual(scenes, original)
        builder = SimpleNamespace(scenarios=[original[0]], _database=[turbine()], update=lambda: "updated", write_db_to_brightway=lambda: "exported")
        with tempfile.TemporaryDirectory() as directory:
            material.attach_material_efficiency(builder, self.policy, report_dir=directory, verbose=False)
            with self.assertRaises(ValueError): builder.write_db_to_brightway()
            self.assertEqual(builder.update(), "updated")
            self.assertEqual(builder.write_db_to_brightway(), "exported")
            report = builder.material_efficiency_reports[0]
            self.assertGreater(report["changed_exchanges"], 0)
            self.assertTrue(Path(report["report_path"]).with_suffix(".json").is_file())
            self.assertEqual(fresh_scenario_definitions(builder.scenarios), [dict(model="remind", year=2050)])
            builder.scenarios[0]["database"][0]["exchanges"][-1]["amount"] += 1
            with self.assertRaises(ValueError): builder.write_db_to_brightway()

    def test_package_provenance_is_written_after_update(self):
        import os
        builder = SimpleNamespace(scenarios=[dict(model="remind", year=2050, database=[turbine()])], _database=[turbine()])
        package = SimpleNamespace(datapackage=builder, _build_datapackage=lambda: "built")
        material.attach_material_efficiency_package_provenance(package, self.policy)
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                with self.assertRaises(ValueError): package._build_datapackage()
                builder.material_efficiency_reports = material.apply_material_efficiency(
                    builder, policy=self.policy, report_dir=Path(directory)/"reports", verbose=False)
                self.assertEqual(package._build_datapackage(), "built")
                receipt = json.loads(Path("pathways_temp/material_efficiency.json").read_text())
                self.assertEqual(receipt["scenario_reports"][0]["applied_rules"], ["wind_2mw_onshore_metals"])
            finally:
                os.chdir(previous)

    def test_lifetime_and_design_combine_at_different_inventory_levels(self):
        manufacture = material.plan_activity(turbine(), self.policy, 2050)[0]
        use = dict(name="electricity production, wind, 1-3MW turbine, onshore", unit="kilowatt hour", location="NL",
                   exchanges=[dict(type="technosphere", name="wind turbine construction, 2MW, onshore",
                                   product="wind turbine, 2MW, onshore", unit="unit", amount=.001)])
        revised_use, _ = lifetime.plan_activity(use, lifetime.load_lifetime_policy(.2), 2050)
        copper = next(e for e in manufacture["exchanges"] if e.get("product") == "copper, cathode")
        combined = copper["amount"] * revised_use["exchanges"][0]["amount"] / (80 * .001)
        self.assertAlmostEqual(combined, .75)

    def test_notebook_opt_in_both_export_routes(self):
        n = json.loads((material.ROOT / "1_export_packages.ipynb").read_text(encoding="utf-8"))
        source = "\n".join("".join(c.get("source", [])) for c in n["cells"])
        self.assertIn("MATERIAL_EFFICIENCY_2050 = None", source)
        self.assertIn('attach_material_efficiency(ndb, material_efficiency_policy, stage="brightway")', source)
        self.assertIn('attach_material_efficiency(ndb.datapackage, material_efficiency_policy, stage="pathways")', source)
        self.assertIn("attach_material_efficiency_package_provenance(ndb, material_efficiency_policy)", source)
        self.assertEqual(source.count('material_efficiency_policy.case_suffix if material_efficiency_policy is not None else ""'), 2)

    def test_public_configuration_has_no_inventory_quantities_or_shares(self):
        def check(node):
            if isinstance(node, dict):
                self.assertFalse({"expected_total", "amount", "share"}.intersection(node))
                for value in node.values(): check(value)
            elif isinstance(node, list):
                for value in node: check(value)
        check(self.policy.config)
        config = deepcopy(self.policy.config)
        config["rules"][0]["materials"][0]["inputs"][0]["expected_total"] = 40  # fabricated
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"policy.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "public configuration"):
                material.load_material_efficiency_policy(.1, config_path=path)

    def test_local_reference_catches_balanced_recipe_and_processing_changes(self):
        reference = material.capture_local_reference(SimpleNamespace(), self.policy, reference_database=[turbine()])
        ds = turbine()
        for e in ds["exchanges"]:
            if e.get("product") in ("copper, cathode", "waste copper", "wire drawing, copper"):
                e["amount"] *= 2  # still closes physically, but differs from local source
        with self.assertRaisesRegex(ValueError, "local source reference"):
            material.plan_activity(ds, self.policy, 2050, reference_totals=reference)
        ds = turbine()
        next(e for e in ds["exchanges"] if e.get("product") == "wire drawing, copper")["amount"] *= .5
        with self.assertRaisesRegex(ValueError, "local source reference"):
            material.plan_activity(ds, self.policy, 2050, reference_totals=reference)
        with self.assertRaisesRegex(ValueError, "local licensed source"):
            material.capture_local_reference(SimpleNamespace(), self.policy)

    def test_local_source_quantities_are_private_and_not_in_package_summary(self):
        source = turbine()
        builder = SimpleNamespace(scenarios=[dict(model="remind", year=2050, database=[deepcopy(source)])], _database=[source])
        with tempfile.TemporaryDirectory() as directory:
            reports = material.apply_material_efficiency(builder, policy=self.policy, report_dir=directory, verbose=False)
            report = reports[0]
            local = json.loads(Path(report["local_reference_path"]).read_text())
            self.assertTrue(local["local_licensed_data"])
            self.assertEqual(len(local["totals"]), 7)
            self.assertNotIn("totals", report)
            self.assertNotIn("audit", report)
            self.assertEqual(source, turbine())


class NativeMaterialTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.NativeClassificationStoreIntegrationTest.setUpClass.__func__)

    def test_checkpoint_receipt_survives_reopen_and_remains_idempotent(self):
        ds = turbine()
        store = self.api.create_inventory_store([ds], backend="compact", scenario_identity="material")
        builder = SimpleNamespace(scenarios=[dict(model="remind", year=2050, _inventory_store=store)], _source_inventory_store=store)
        policy = material.load_material_efficiency_policy(.1)
        with tempfile.TemporaryDirectory() as directory, patch("lca_transience.cases.por.por_supplier_linking._inventory_store_api", return_value=self.api):
            report = material.apply_material_efficiency(builder, policy=policy, report_dir=directory, verbose=False)[0]
            staged = builder.scenarios[0]["_inventory_store"]
            self.assertEqual(list(store._state.activity_exchanges[0]), list(staged._state.activity_exchanges[0]))
            self.assertNotIn(material.MARKER, store.activity(0).to_dict())
            self.assertIn(material.MARKER, staged.activity(0).to_dict())
            checkpoint = staged.checkpoint(Path(directory) / "material.inventory-store")
            builder.scenarios[0] = dict(model="remind", year=2050, _inventory_checkpoint=checkpoint)
            report = material.apply_material_efficiency(builder, policy=policy, report_dir=directory, verbose=False)[0]
            self.assertEqual(report["changed_exchanges"], 0)
            self.assertGreater(report["already_applied"], 0)
            del builder, staged, store
            import gc
            gc.collect()


if __name__ == "__main__":
    unittest.main()
