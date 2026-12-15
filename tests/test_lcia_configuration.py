"""Synthetic catalogue and provenance checks; no inventory data or databases."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from lca_transience.core.lcia_configuration import LciaCatalogue, LciaSelection, context_version, recorded_version


class LciaConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for version, unit in (("311", "old unit"), ("312", "new unit")):
            path = self.root / f"pathways/data/lcia_ei{version}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps([{"name": ["test", "indicator", "score"],
                                         "unit": unit, "exchanges": []}]))
        distribution = SimpleNamespace(locate_file=lambda name: self.root / name)
        self.mock = patch("lca_transience.core.lcia_configuration.metadata.distribution", return_value=distribution)
        self.mock.start()
        self.addCleanup(self.mock.stop)

    def test_default_uses_312_units_and_provenance_together(self):
        cat = LciaCatalogue.load()
        self.assertEqual(cat.version, "3.12")
        self.assertEqual(cat.units(["test - indicator - score"]),
                         {"test - indicator - score": "new unit"})
        self.assertEqual(cat.provenance()["lcia_ecoinvent_version"], "3.12")
        self.assertEqual(cat.path.name, "lcia_ei312.json")

    def test_311_remains_selectable(self):
        cat = LciaCatalogue.load("3.11")
        self.assertEqual(cat.units(["test - indicator - score"])["test - indicator - score"], "old unit")
        self.assertNotEqual(cat.digest, LciaCatalogue.load("3.12").digest)

    def test_configuration_setting_changes_every_default_consumer(self):
        with patch("config.LCIA_ECOINVENT_VERSION", "3.11"):
            self.assertEqual(LciaCatalogue.load().version, "3.11")

    def test_unknown_release_and_missing_method_fail(self):
        with self.assertRaisesRegex(ValueError, "Unsupported LCIA"):
            LciaCatalogue.load("3.10")
        with self.assertRaisesRegex(ValueError, "3.12 methods unavailable"):
            LciaCatalogue.load().units(["missing method"])

    def test_old_record_keeps_311(self):
        record = {"background": {"lcia_ecoinvent_version": "3.11"}, "settings": {}}
        self.assertEqual(recorded_version(record), "3.11")
        self.assertEqual(context_version({"record": record}), "3.11")

    def test_unknown_or_conflicting_version_fails(self):
        with self.assertRaisesRegex(ValueError, "not recorded"):
            recorded_version({})
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            recorded_version({"settings": {"lcia_ecoinvent_version": "3.12"},
                              "result_metadata": {"lcia_ecoinvent_version": "3.11"}})

    def test_changed_catalogue_and_wrong_release_fail(self):
        cat = LciaCatalogue.load()
        with self.assertRaisesRegex(ValueError, "fingerprint changed"):
            cat.check_provenance({**cat.provenance(), "lcia_catalogue_sha256": "altered"})
        with self.assertRaisesRegex(ValueError, "does not match"):
            cat.check_provenance({"lcia_ecoinvent_version": "3.11"})
        cat.check_provenance({"settings": {"lcia_ecoinvent_version": "3.12"},
                              "result_metadata": cat.provenance()})

    def test_historical_manifest_is_read_without_changing_it(self):
        path = self.root / "old.gzip.manifest.json"
        payload = json.dumps({"lcia_ecoinvent_version": "3.11"})
        path.write_text(payload)
        self.assertEqual(context_version({"result_path": str(self.root / "old.gzip")}), "3.11")
        self.assertEqual(path.read_text(), payload)


class MixedCatalogueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.common = "test - indicator - score"
        self.extra = "test - extraction - metal"
        for version, amount in (("311", 99), ("312", 7)):
            entries = [{"name": self.common.split(" - "), "unit": "unit " + version,
                        "exchanges": [{"name": "synthetic flow", "categories": ["resource", "ground"], "amount": amount}]}]
            if version == "311":
                entries.append({"name": self.extra.split(" - "), "unit": "kg metal",
                                "exchanges": [{"name": "synthetic metal", "categories": ["resource", "ground"], "amount": 3}]})
            path = self.root / f"pathways/data/lcia_ei{version}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(entries))
        distribution = SimpleNamespace(locate_file=lambda name: self.root / name)
        mock = patch("lca_transience.core.lcia_configuration.metadata.distribution", return_value=distribution)
        mock.start()
        self.addCleanup(mock.stop)

    def selection(self):
        return LciaSelection.load("3.12", {self.extra: "3.11"})

    def test_declared_sources_control_factors_units_and_both_hashes(self):
        selection = self.selection()
        self.assertEqual(selection.entries[self.common]["exchanges"][0]["amount"], 7)
        self.assertEqual(selection.entries[self.extra]["exchanges"][0]["amount"], 3)
        self.assertEqual(selection.units([self.common, self.extra]),
                         {self.common: "unit 312", self.extra: "kg metal"})
        self.assertEqual(selection.method_versions([self.common, self.extra]),
                         {self.common: "3.12", self.extra: "3.11"})
        provenance = selection.provenance()
        self.assertEqual(set(provenance["lcia_catalogues"]), {"3.11", "3.12"})
        self.assertNotEqual(provenance["lcia_catalogues"]["3.11"]["sha256"],
                            provenance["lcia_catalogues"]["3.12"]["sha256"])

    def test_missing_declared_source_raises_without_fallback(self):
        with self.assertRaisesRegex(ValueError, "3.12 methods unavailable"):
            LciaSelection.load("3.12", {self.extra: "3.12"})
        with self.assertRaisesRegex(ValueError, "3.12 methods unavailable"):
            LciaSelection.load("3.12", {}).require_methods([self.extra])

    def test_old_records_do_not_acquire_current_supplementary_defaults(self):
        record = {"lcia_ecoinvent_version": "3.12"}
        self.assertEqual(LciaSelection.from_record(record).supplementary, {})
        selected = self.selection()
        self.assertEqual(LciaSelection.from_record(selected.provenance()).fingerprint, selected.fingerprint)
        changed = selected.provenance()
        changed["lcia_catalogues"]["3.11"]["sha256"] = "changed"
        with self.assertRaisesRegex(ValueError, "fingerprint changed"):
            LciaSelection.from_record(changed)

    def test_supplementary_declaration_changes_cache_identity(self):
        self.assertNotEqual(self.selection().fingerprint, LciaSelection.load("3.12", {}).fingerprint)
        record = self.selection().provenance()
        record["settings"] = {"lcia_supplementary_methods": {}}
        with self.assertRaisesRegex(ValueError, "Conflicting supplementary"):
            LciaSelection.from_record(record)

    def test_native_adapter_restores_loader_and_rejects_parallel_mixed_runs(self):
        from types import ModuleType
        native = ModuleType("pathways.lcia")
        original_loader = lambda version: ["original loader"]
        native._load_lcia_data = original_loader
        package = ModuleType("pathways")
        package.lcia = native
        with patch.dict("sys.modules", {"pathways": package, "pathways.lcia": native}):
            def calculate(**kwargs):
                return {" - ".join(entry["name"]): entry["unit"]
                        for entry in native._load_lcia_data("3.12")}
            p = SimpleNamespace(ei_version="3.12", calculate=calculate)
            self.selection().configure_pathways(p)
            self.assertIn(self.extra, p.lcia_methods)
            self.assertEqual(p.calculate(methods=[self.common, self.extra], multiprocessing=False)[self.extra], "kg metal")
            self.assertIs(native._load_lcia_data, original_loader)
            with self.assertRaisesRegex(ValueError, "multiprocessing=False"):
                p.calculate(methods=[self.extra], multiprocessing=True)
            with self.assertRaisesRegex(RuntimeError, "test failure"):
                with self.selection().pathways_catalogues():
                    raise RuntimeError("test failure")
            self.assertIs(native._load_lcia_data, original_loader)


if __name__ == "__main__":
    unittest.main()
