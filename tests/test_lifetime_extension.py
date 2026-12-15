"""Tests for the optional, reviewed asset-use lifetime sensitivity."""
import csv
import json
import math
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from lca_transience.circularity import lifetime_extension as lifetime
from lca_transience.cases.por.por_scenario_inputs import fresh_scenario_definitions
from tests import test_por_classifications as classification_fixtures


def car():
    return {
        "name": "transport, passenger, car, diesel, large size, EURO 5",
        "reference product": "transport, passenger, car, diesel, large size, EURO 5",
        "unit": "kilometer", "location": "RER", "code": "car",
        "exchanges": [
            {"type": "production", "amount": 1},
            {"type": "technosphere", "name": "passenger car production, diesel",
             "product": "passenger car, diesel", "unit": "kilogram", "location": "RER",
             "amount": 0.012, "uncertainty type": 2, "loc": math.log(0.012), "scale": 0.2},
            {"type": "technosphere", "name": "diesel fuel", "product": "diesel", "unit": "kilogram", "amount": 0.05},
        ],
    }


def wind():
    return {
        "name": "electricity production, wind, 1-3MW turbine, onshore",
        "reference product": "electricity, high voltage", "unit": "kilowatt hour", "location": "NL", "code": "wind",
        "exchanges": [
            {"type": "production", "amount": 1},
            {"type": "technosphere", "name": "wind turbine construction, 2MW, onshore",
             "product": "wind turbine, 2MW, onshore", "unit": "unit", "location": "NL", "amount": 2e-8},
            {"type": "technosphere", "name": "market for wind turbine network connection, 2MW, onshore",
             "product": "wind turbine network connection, 2MW, onshore", "unit": "unit", "amount": 2e-8},
        ],
    }


class LifetimePolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = lifetime.load_lifetime_policy(0.2)

    def test_schedule_caps_and_inverse_service_use(self):
        source = car()
        original = deepcopy(source)
        for year, multiplier in ((2025, 1), (2030, 1 / 1.04), (2040, 1 / 1.12), (2050, 1 / 1.2), (2060, 1 / 1.2)):
            result, rows = lifetime.plan_activity(source, self.policy, year)
            self.assertAlmostEqual(result["exchanges"][1]["amount"], 0.012 * multiplier)
            self.assertEqual(len(rows), int(year > 2025))
            if rows:
                self.assertAlmostEqual(result["exchanges"][1]["loc"], math.log(0.012 * multiplier))
                self.assertEqual(result["exchanges"][1]["scale"], 0.2)
        self.assertEqual(source, original)
        self.assertEqual(result["exchanges"][2], original["exchanges"][2])
        more = lifetime.load_lifetime_policy(0.5)
        self.assertAlmostEqual(lifetime.plan_activity(car(), more, 2050)[0]["exchanges"][1]["amount"], .012 / 1.3)
        self.assertAlmostEqual(lifetime.plan_activity(wind(), more, 2050)[0]["exchanges"][1]["amount"], 2e-8 / 1.25)
        shorter = lifetime.load_lifetime_policy(-0.5)
        self.assertAlmostEqual(lifetime.plan_activity(car(), shorter, 2050)[0]["exchanges"][1]["amount"], .012 / .7)
        self.assertEqual(more.case_suffix, "_lifetime_plus50pct_2050")
        self.assertEqual(lifetime.load_lifetime_policy(.200000001).case_suffix, "_lifetime_plus20p0000001pct_2050")
        for invalid in (-1, float("nan"), float("inf"), True):
            with self.assertRaises(ValueError):
                lifetime.load_lifetime_policy(invalid)

    def test_only_reviewed_services_and_products_are_changed(self):
        source = wind()
        revised, rows = lifetime.plan_activity(source, self.policy, 2050)
        self.assertAlmostEqual(revised["exchanges"][1]["amount"], 2e-8 / 1.2)
        self.assertEqual(revised["exchanges"][2], source["exchanges"][2])
        self.assertEqual(len(rows), 1)
        source["name"] = "market for electricity"
        self.assertIs(lifetime.plan_activity(source, self.policy, 2050)[0], source)
        source = wind()
        source["exchanges"][1]["name"] = "market for wind turbine, 2MW, onshore, direct drive"
        self.assertEqual(lifetime.plan_activity(source, self.policy, 2050, market_checker=lambda _: True)[1][0]["status"], "changed")
        source = car()
        source["unit"] = "unit"
        self.assertIs(lifetime.plan_activity(source, self.policy, 2050)[0], source)

    def test_expanded_infrastructure_relationships_use_reviewed_assets(self):
        examples = [
            ("photovoltaic_electricity", "electricity production, photovoltaic, 3kWp slanted-roof installation, multi-Si, panel, mounted", "kilowatt hour", "photovoltaic slanted-roof installation, 3kWp, multi-Si, panel, mounted, on roof", "unit", .30),
            ("concentrated_solar_electricity", "electricity production, solar tower power plant, 20 MW", "kilowatt hour", "concentrated solar power plant, solar tower, 20 MW", "unit", .10),
            ("hydropower_electricity", "electricity production, hydro, run-of-river", "kilowatt hour", "hydropower plant, run-of-river", "unit", .10),
            ("thermal_power_electricity", "electricity production, hard coal", "kilowatt hour", "hard coal power plant", "unit", .10),
            ("biomass_electricity_equipment", "electricity production, wood, future", "kilowatt hour", "furnace, wood chips, with silo, 5000kW", "unit", .25),
            ("cogeneration_electricity_equipment", "heat and power co-generation, wood chips, 6667 kW", "kilowatt hour", "heat and power co-generation unit, organic Rankine cycle, 1000kW electrical", "unit", .25),
            ("cogeneration_heat_equipment", "heat and power co-generation, wood chips, 6667 kW", "megajoule", "furnace, wood chips, with silo, 5000kW", "unit", .25),
            ("cogeneration_electricity_plant", "heat and power co-generation, oil", "kilowatt hour", "oil power plant, 500MW", "unit", .10),
            ("cogeneration_heat_plant", "heat and power co-generation, oil", "megajoule", "oil power plant, 500MW", "unit", .10),
            ("heating_equipment", "heat production, natural gas, at boiler modulating <100kW", "megajoule", "gas boiler", "unit", .25),
            ("electricity_network_service", "market for electricity, low voltage, renewable energy products", "kilowatt hour", "distribution network, electricity, low voltage", "kilometer", .10),
            ("stationary_battery_electricity", "electricity supply, from stationary 14.4 kWh LFP battery", "kilowatt hour", "home electricity storage system", "unit", .30),
            ("cement_clinker_production", "cement production, Portland", "kilogram", "cement factory", "unit", .10),
            ("steel_furnace_production", "steel production, electric, low-alloyed", "kilogram", "electric arc furnace", "unit", .25),
            ("chemicals_factory_use", "ethylene oxide production, ethylene oxidation", "kilogram", "chemical factory, organics", "unit", .10),
            ("chemicals_factory_use", "vinyl chloride production", "kilogram", "chemical factory, organics", "unit", .10),
            ("chemicals_factory_use", "purified terephthalic acid production", "kilogram", "chemical factory, organics", "unit", .10),
            ("chemicals_factory_use", "propylene oxide production, liquid", "kilogram", "chemical factory, organics", "unit", .10),
            ("wastewater_treatment_facility", "treatment of effluent from nitrogen trifluoride production, wastewater treatment, class 3", "cubic meter", "wastewater treatment facility, capacity 5E9l/year", "unit", .10),
            ("passenger_bus_use", "transport, passenger, bus, diesel, regular", "person kilometer", "bus", "unit", .30),
            ("freight_lorry_use", "transport, freight, lorry, battery electric, 18 metric ton", "ton kilometer", "truck", "unit", .30),
            ("passenger_rail_use", "transport, passenger, train, electric, long-distance", "person kilometer", "train, passenger, long-distance", "unit", .30),
            ("freight_rail_use", "transport, freight, train, diesel", "ton kilometer", "goods wagon", "unit", .30),
            ("freight_ship_use", "transport, freight, sea, container ship, powered with hydrogen", "ton kilometer", "container ship", "unit", .30),
            ("freight_port_use", "transport, freight, sea, container ship, powered with hydrogen", "ton kilometer", "port facilities", "unit", .10),
            ("passenger_aircraft_use", "transport, passenger, aircraft, medium haul", "person kilometer", "aircraft, passenger, medium haul", "unit", .30),
            ("freight_aircraft_use", "transport, freight, aircraft, belly-freight, long haul", "ton kilometer", "aircraft, belly freight, long haul", "unit", .30),
            ("passenger_airport_use", "transport, passenger, aircraft, medium haul", "person kilometer", "airport", "unit", .10),
            ("freight_airport_use", "transport, freight, aircraft, belly-freight, long haul", "ton kilometer", "airport", "unit", .10),
        ]
        capped = lifetime.load_lifetime_policy(.5)
        for rule, name, unit, product, input_unit, cap in examples:
            with self.subTest(rule=rule):
                producer, life = capped.assets[product][0]
                source = {"name": name, "unit": unit, "exchanges": [
                    {"type": "technosphere", "name": producer, "product": product,
                     "unit": input_unit, "amount": 12.0},
                    {"type": "technosphere", "name": "unrelated", "product": "fuel",
                     "unit": "kilogram", "amount": 5.0}]}
                updated, rows = lifetime.plan_activity(source, capped, 2040)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["relationship"], rule)
                self.assertEqual(rows[0]["status"], "changed")
                self.assertAlmostEqual(rows[0]["trails_lifetime_years"], life)
                self.assertAlmostEqual(updated["exchanges"][0]["amount"], 12.0 / (1 + cap * .6))
                self.assertEqual(updated["exchanges"][1], source["exchanges"][1])
                self.assertEqual(source["exchanges"][0]["amount"], 12.0)

    def test_expansion_excludes_time_based_assets_and_unreviewed_inputs(self):
        source = {
            "name": "transport, freight, train, diesel", "unit": "ton kilometer",
            "exchanges": [
                {"type": "technosphere", "name": "railway track construction",
                 "product": "railway track", "unit": "meter-year", "amount": 1},
                {"type": "technosphere", "name": "unknown", "product": "goods wagon",
                 "unit": "unit", "amount": 1},
                {"type": "technosphere", "name": "locomotive production", "product": "locomotive",
                 "unit": "kilogram", "amount": 1},
            ],
        }
        revised, rows = lifetime.plan_activity(source, self.policy, 2050)
        self.assertIs(revised, source)
        self.assertEqual([row["reason"] for row in rows],
                         ["supplier_not_reviewed", "input_unit_not_reviewed"])
        source = {"name": "heat and power co-generation unit construction, 160kW electrical, components for heat only",
                  "unit": "unit", "exchanges": [{"type": "technosphere", "name": "heat pump production, brine-water, 10kW",
                  "product": "heat pump, brine-water, 10kW", "unit": "unit", "amount": 1}]}
        self.assertEqual(lifetime.plan_activity(source, self.policy, 2050), (source, []))
        source = {"name": "electricity production, hydro, reservoir, alpine region", "unit": "kilowatt hour",
                  "exchanges": [{"type": "technosphere", "name": "hydropower plant construction, reservoir, alpine region",
                                 "product": "hydropower plant, reservoir, alpine region", "unit": "unit", "amount": 1}]}
        self.assertEqual(lifetime.plan_activity(source, self.policy, 2050)[1][0]["reason"],
                         "lifetime_outside_eligible_range")

    def test_ambiguous_unknown_or_unreviewed_supplier_is_reported(self):
        source = car()
        source["exchanges"][1]["name"] = "market for passenger car, diesel"
        ambiguous = replace(self.policy, assets={**self.policy.assets,
                            "passenger car, diesel": [("one", 12), ("two", 15)]})
        revised, rows = lifetime.plan_activity(source, ambiguous, 2050, market_checker=lambda _: True)
        self.assertIs(revised, source)
        self.assertEqual(rows[0]["reason"], "ambiguous_trails_lifetime")
        source["exchanges"][1]["name"] = "unreviewed supplier"
        self.assertEqual(lifetime.plan_activity(source, self.policy, 2050)[1][0]["reason"], "supplier_not_reviewed")
        source["exchanges"][1]["unit"] = "unit"
        self.assertEqual(lifetime.plan_activity(source, self.policy, 2050)[1][0]["reason"], "input_unit_not_reviewed")

    def test_market_requires_actual_reviewed_suppliers(self):
        source = car()
        source["exchanges"][1]["name"] = "market for passenger car, diesel"
        producer = {"name": "passenger car production, diesel", "reference product": "passenger car, diesel",
                    "unit": "kilogram", "location": "RER", "exchanges": []}
        market = {"name": "market for passenger car, diesel", "reference product": "passenger car, diesel",
                  "unit": "kilogram", "location": "RER", "exchanges": [{
                      "type": "technosphere", "name": producer["name"], "product": producer["reference product"],
                      "unit": "kilogram", "location": "RER", "amount": 1}]}
        unchecked = lifetime.plan_activity(source, self.policy, 2050)
        self.assertEqual(unchecked[1][0]["reason"], "market_suppliers_not_reviewed")
        checker = lifetime._market_checker([market, producer], lambda ds: ds, self.policy)
        self.assertEqual(lifetime.plan_activity(source, self.policy, 2050, market_checker=checker)[1][0]["status"], "changed")
        market["exchanges"][0]["amount"] = .9
        checker = lifetime._market_checker([market, producer], lambda ds: ds, self.policy)
        self.assertEqual(lifetime.plan_activity(source, self.policy, 2050, market_checker=checker)[1][0]["reason"],
                         "market_suppliers_not_reviewed")
        market["exchanges"][0]["amount"] = 1
        unknown = dict(market["exchanges"][0], name="unreviewed producer")
        market["exchanges"].append(unknown)
        checker = lifetime._market_checker([market, producer], lambda ds: ds, self.policy)
        self.assertEqual(lifetime.plan_activity(source, self.policy, 2050, market_checker=checker)[1][0]["reason"],
                         "market_suppliers_not_reviewed")

    def test_repeat_and_changed_policy_are_guarded(self):
        revised, rows = lifetime.plan_activity(car(), self.policy, 2050)
        again, rows = lifetime.plan_activity(revised, self.policy, 2050)
        self.assertIs(again, revised)
        self.assertEqual(rows[0]["status"], "already_applied")
        with self.assertRaisesRegex(ValueError, "Previously adapted"):
            lifetime.plan_activity(revised, lifetime.load_lifetime_policy(.1), 2050)
        revised["exchanges"][1]["amount"] *= 2
        with self.assertRaisesRegex(ValueError, "Previously adapted"):
            lifetime.plan_activity(revised, self.policy, 2050)

    def test_unknown_uncertainty_or_nonpositive_amount_fails(self):
        source = car()
        source["exchanges"][1]["uncertainty type"] = 6
        with self.assertRaisesRegex(ValueError, "uncertainty"):
            lifetime.plan_activity(source, self.policy, 2050)
        source["exchanges"][1]["amount"] = -1
        with self.assertRaisesRegex(ValueError, "Invalid lifetime"):
            lifetime.plan_activity(source, self.policy, 2050)

    def test_attached_update_reports_and_no_partial_publication(self):
        database = [car(), wind()]
        builder = SimpleNamespace(scenarios=[{"model": "remind", "year": 2050, "database": database},
                                             {"model": "remind", "year": 2025, "database": database}],
                                  update=lambda: "updated")
        with tempfile.TemporaryDirectory() as directory:
            lifetime.attach_lifetime_extension(builder, self.policy, report_dir=directory, verbose=False)
            self.assertEqual(builder.update(), "updated")
            report = builder.lifetime_extension_reports[0]
            self.assertEqual(report["changed_exchanges"], 2)
            with Path(report["report_path"]).open(encoding="utf-8", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual({row["activity_code"] for row in rows}, {"car", "wind"})
            self.assertEqual(builder.lifetime_extension_reports[1]["changed_exchanges"], 0)
            self.assertEqual(database[0]["exchanges"][1]["amount"], 0.012)
            self.assertEqual(fresh_scenario_definitions(builder.scenarios), [{"model": "remind", "year": 2050},
                                                                             {"model": "remind", "year": 2025}])
            with self.assertRaisesRegex(ValueError, "already attached"):
                lifetime.attach_lifetime_extension(builder, self.policy)
        broken = car()
        broken["exchanges"][1]["amount"] = -1
        first = {"year": 2050, "database": [car()]}
        second = {"year": 2050, "database": [broken]}
        builder = SimpleNamespace(scenarios=[first, second])
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
            lifetime.apply_lifetime_extension(builder, policy=self.policy, report_dir=directory, verbose=False)
        self.assertEqual(first["database"][0]["exchanges"][1]["amount"], .012)
        self.assertNotIn(lifetime.MARKER, first)

    def test_export_requires_matching_preflight(self):
        builder = SimpleNamespace(scenarios=[{"year": 2050, "database": [car()]}],
                                  update=lambda: None, write_db_to_matrices=lambda: "exported")
        with tempfile.TemporaryDirectory() as directory:
            lifetime.attach_lifetime_extension(builder, self.policy, report_dir=directory, verbose=False)
            with self.assertRaisesRegex(ValueError, "preflight"):
                builder.write_db_to_matrices()
            builder.update()
            self.assertEqual(builder.write_db_to_matrices(), "exported")
            with self.assertRaisesRegex(ValueError, "policy changed"):
                lifetime.apply_lifetime_extension(builder, policy=lifetime.load_lifetime_policy(0),
                                                  report_dir=directory, verbose=False)

    def test_source_change_after_loading_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "policy.yaml"
            config.write_text(lifetime.DEFAULT_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
            policy = lifetime.load_lifetime_policy(.2, config_path=config)
            config.write_text(config.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "changed"):
                policy.verify_sources()

    def test_notebook_enables_both_paths_only_on_request(self):
        notebook = json.loads((lifetime.ROOT / "1_export_packages.ipynb").read_text(encoding="utf-8"))
        sources = ["".join(cell.get("source", ())) for cell in notebook["cells"]]
        self.assertTrue(any("LIFETIME_CHANGE_2050 =" in s for s in sources))
        self.assertTrue(any("None if LIFETIME_CHANGE_2050 is None" in s for s in sources))
        self.assertTrue(any('attach_lifetime_extension(ndb, lifetime_policy, stage="brightway")' in s for s in sources))
        self.assertTrue(any('attach_lifetime_extension(ndb.datapackage, lifetime_policy, stage="pathways")' in s for s in sources))


class NativeLifetimeTests(unittest.TestCase):
    setUpClass = classmethod(classification_fixtures.NativeClassificationStoreIntegrationTest.setUpClass.__func__)

    def test_native_store_fork_retains_exchange_identity_and_source(self):
        source_data = [car(), wind()]
        for dataset in source_data:
            dataset["classifications"] = []
        store = self.api.create_inventory_store(source_data, backend="compact", scenario_identity="lifetime")
        calls = []
        validation = SimpleNamespace(inventory_baseline_snapshot=lambda _: ({}, frozenset()),
                                     ValidationIntent=lambda **kwargs: SimpleNamespace(**kwargs))
        builder = SimpleNamespace(scenarios=[{"model": "remind", "year": 2050, "_inventory_store": store}],
                                  _certify_scenario_store=lambda *args, **kwargs: calls.append(kwargs))
        with tempfile.TemporaryDirectory() as directory, \
             patch("lca_transience.cases.por.por_supplier_linking._inventory_store_api", return_value=self.api), \
             patch("lca_transience.cases.por.por_supplier_linking._inventory_validation_api", return_value=validation):
            reports = lifetime.apply_lifetime_extension(builder, policy=lifetime.load_lifetime_policy(.2),
                                                        report_dir=directory, verbose=False)
            result = builder.scenarios[0]["_inventory_store"]
            self.assertIsNot(result, store)
            self.assertAlmostEqual(result.activity(0).to_dict()["exchanges"][1]["amount"], .012 / 1.2)
            self.assertEqual(store.activity(0).to_dict()["exchanges"][1]["amount"], .012)
            self.assertEqual(reports[0]["changed_exchanges"], 2)
            self.assertEqual(len(calls), 1)
            rerun = lifetime.apply_lifetime_extension(builder, policy=lifetime.load_lifetime_policy(.2),
                                                      report_dir=directory, verbose=False)
            self.assertEqual(rerun[0]["already_applied"], 2)

    def test_native_checkpoint_reopens_with_changes_without_replacing_source(self):
        data = [car()]
        data[0]["classifications"] = []
        store = self.api.create_inventory_store(data, backend="compact", scenario_identity="lifetime")
        validation = SimpleNamespace(inventory_baseline_snapshot=lambda _: ({}, frozenset()),
                                     ValidationIntent=lambda **kwargs: SimpleNamespace(**kwargs))
        with tempfile.TemporaryDirectory() as directory:
            original = store.checkpoint(Path(directory) / "original.inventory-store")
            builder = SimpleNamespace(scenarios=[{"model": "remind", "year": 2050, "_inventory_checkpoint": original}],
                                      _certify_scenario_store=lambda *args, **kwargs: None)
            with patch("lca_transience.cases.por.por_supplier_linking._inventory_store_api", return_value=self.api), \
                 patch("lca_transience.cases.por.por_supplier_linking._inventory_validation_api", return_value=validation):
                reports = lifetime.apply_lifetime_extension(builder, policy=lifetime.load_lifetime_policy(.2),
                                                            report_dir=directory, verbose=False)
            modified = builder.scenarios[0]["_inventory_checkpoint"]
            self.assertNotEqual(original, modified)
            self.assertEqual(reports[0]["inventory_storage"], "inventory_checkpoint")
            reopened = self.api.InventoryStore.open_for_reporting(modified)
            self.assertAlmostEqual(reopened.activity(0).to_dict()["exchanges"][1]["amount"], .012 / 1.2)
            self.assertEqual(store.activity(0).to_dict()["exchanges"][1]["amount"], .012)
            del reopened, store, builder
            import gc
            gc.collect()

    def test_native_validation_includes_existing_target_subgraph_cycles(self):
        source = car()
        source["classifications"] = []
        store = self.api.create_inventory_store([source], backend="compact", scenario_identity="lifetime")
        whole_cycle = frozenset({("whole", "product", "GLO")})
        target_cycle = frozenset({("target", "product", "GLO")})

        @dataclass(frozen=True)
        class Intent:
            transformation: str
            targeted: bool
            affected_activity_ids: frozenset
            expected_match_count: int
            baseline_fingerprints: object = None
            baseline_cycles: frozenset = frozenset()

        class Validator:
            def __init__(self, inventory, **kwargs):
                self.inventory = inventory

            def validate(self):
                self.assert_source()
                return SimpleNamespace(issues=[SimpleNamespace(rule_id="GRAPH.NEW_FORBIDDEN_CYCLE",
                                                               actual=list(target_cycle))])

            def assert_source(self):
                if self.inventory is not store:
                    raise AssertionError("Target cycle baseline must come from the original inventory")

        validation = SimpleNamespace(inventory_baseline_snapshot=lambda _: ({}, frozenset({whole_cycle})),
                                     ValidationIntent=Intent, InventoryGraphValidator=Validator)
        calls = []
        builder = SimpleNamespace(_certify_scenario_store=lambda *args, **kwargs: None)
        with tempfile.TemporaryDirectory() as directory, \
             patch("lca_transience.cases.por.por_supplier_linking._inventory_store_api", return_value=self.api), \
             patch("lca_transience.cases.por.por_supplier_linking._inventory_validation_api", return_value=validation), \
             patch("lca_transience.cases.por.por_supplier_linking._certify_linked_store", side_effect=lambda *args: calls.append(args)):
            lifetime._stage_native(builder, {"year": 2050, "_inventory_store": store},
                                   lifetime.load_lifetime_policy(.2), Path(directory))
        self.assertEqual(calls[0][4].baseline_cycles, frozenset({whole_cycle, target_cycle}))


if __name__ == "__main__":
    unittest.main()
