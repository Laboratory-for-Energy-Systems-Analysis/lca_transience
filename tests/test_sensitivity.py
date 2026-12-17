"""Synthetic matrix/notebook checks; no private inputs or Brightway project."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import numpy as np
import pandas as pd
from scipy import sparse

from lca_transience.analysis import sensitivity as s


def system(A=None, B=None, Q=None, activities=None, biosphere=None, methods=None):
    A = np.array([[1., -.25], [0., 1.]]) if A is None else np.asarray(A, dtype=float)
    B = np.array([[2., 1.]]) if B is None else np.asarray(B, dtype=float)
    Q = np.array([[3.]]) if Q is None else np.asarray(Q, dtype=float)
    activities = activities or {i: (f"activity {i}", f"product {i}", "kilogram", "NL") for i in range(len(A))}
    biosphere = biosphere or {i: (f"flow {i}", "air", "unspecified", "kilogram") for i in range(B.shape[0])}
    return s.MatrixCase(A, B, activities, biosphere, Q, methods=methods or ["synthetic"])


class MatrixChecks(unittest.TestCase):
    def test_hand_calculated_supply_and_both_contribution_views(self):
        c = system()
        inv, flows, processes, total = c.contributions(np.array([0., 1.]))
        np.testing.assert_allclose(inv, [1.5])
        np.testing.assert_allclose(total, [4.5])
        self.assertAlmostEqual(float(flows.sum()), 4.5)
        self.assertAlmostEqual(float(processes.sum()), 4.5)
        self.assertTrue(all(x["passed"] for x in c.solver_checks))

    def test_supply_cache_reuses_only_identical_verified_demand(self):
        c = system()
        a = c.contributions(np.array([0., 1.]))[-1]
        count = len(c.solver_checks)
        np.testing.assert_array_equal(a, c.contributions(np.array([0., 1.]))[-1])
        self.assertEqual(len(c.solver_checks), count)
        c.contributions(np.array([1., 0.]))
        self.assertGreater(len(c.solver_checks), count)

    def test_override_does_not_change_source_and_rejects_stale_coefficient(self):
        c = system()
        changed = s.override(c, [s.Change("A", 0, 1, -.25, -.5, "synthetic change")])
        self.assertEqual(c.A[0, 1], -.25)
        self.assertEqual(changed.A[0, 1], -.5)
        with self.assertRaisesRegex(ValueError, "baseline coefficient"):
            s.override(c, [s.Change("A", 0, 1, -9, -.5, "stale")])
        with self.assertRaisesRegex(ValueError, "one explicit reason"):
            s.override(c, [s.Change("A", 0, 1, -.25, -.5, "x")] * 2)

    def test_nonfinite_data_and_invalid_dimensions_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Non-finite"):
            system(A=[[1., np.nan], [0., 1.]])
        with self.assertRaisesRegex(ValueError, "dimensions"):
            system(B=[[1., 2., 3.]])

    def test_scaled_guard_rejects_wrong_solution(self):
        with self.assertRaisesRegex(ValueError, "scaled linear-solve"):
            s._require_linear_solution(sparse.eye(2), np.zeros(2), np.ones(2), "deliberately wrong")

    def test_structural_zeros_and_small_connected_supply_are_preserved(self):
        c = system(A=[[1., -1e-20, 0.], [0., 1., 0.], [0., 0., 1.]], B=[[1., 1., 1.]])
        c.contributions(np.array([0., 1., 0.]))
        supply = next(iter(c._verified_supplies.values()))
        self.assertGreater(supply[0], 0)
        self.assertEqual(supply[2], 0)

    def test_column_scaling_preserves_reference_output_and_scales_inputs(self):
        c = system()
        a, b, _ = s.scale_allocated_columns(c, {1: 2.})
        self.assertEqual(a[1, 1], 1)
        self.assertEqual(a[0, 1], -.5)
        self.assertEqual(b[0, 1], 2)
        self.assertEqual(c.B[0, 1], 1)

    def test_supplier_pool_conserves_signed_input_dose(self):
        c = system(A=[[1, 0, 0, -4], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], B=[[0, 0, 0, 0]])
        changes = s.replace_supplier(c, 3, 0, {1: .25, 2: .75}, reason="toy pool")
        n = s.override(c, changes)
        self.assertEqual(n.A[0, 3], 0)
        self.assertEqual(n.A[1, 3], -1)
        self.assertEqual(n.A[2, 3], -3)
        with self.assertRaisesRegex(ValueError, "sum to one"):
            s.replace_supplier(c, 3, 0, {1: .4}, reason="bad")


class RecipeChecks(unittest.TestCase):
    def test_ht_zero_includes_unlisted_coproduct_and_renormalises(self):
        suffix = "joint process, economic allocation (por)"
        ids = {0: ("material, " + suffix, "material", "kilogram", "NL"),
               1: ("high-temperature heat, " + suffix, "high-temperature heat, co-product (por)", "megajoule", "NL"),
               2: ("methane, " + suffix, "methane", "kilogram", "NL")}
        c = system(A=np.eye(3), B=[[1, 1, 1]], activities=ids)
        data = pd.DataFrame([dict(recipe="toy", product="material", activity=ids[0][0], **{"share of the burden": .5}),
                             dict(recipe="toy", product="HT_heat", activity=ids[1][0], **{"share of the burden": .25})])
        factors, audit = s.ht_heat_multipliers(c, data)
        self.assertEqual(len(audit), 3)
        self.assertEqual(factors[1], 0)
        self.assertAlmostEqual(factors[0] * .5 + factors[2] * .25, 1.)

    def test_capture_off_restores_both_origins_and_only_separate_capture(self):
        ids = {0: ("emitter", "material", "kilogram", "NL"), 1: ("capture", "stored CO2", "kilogram", "NL"),
               2: ("steam", "steam (por)", "megajoule", "NL"), 3: ("embedded capture", "service", "kilogram", "NL")}
        a = np.eye(4);a[1, 0] = -.9;a[3, 0] = -.2
        bio = {0: ("Carbon dioxide, fossil", "air", "unspecified", "kilogram"),
               1: ("Carbon dioxide, non-fossil", "air", "unspecified", "kilogram")}
        c = system(A=a, B=[[.06, 0, 0, 0], [.04, 0, 0, 0]], Q=[[1, 1]], activities=ids, biosphere=bio)
        audit = {"activities": [{"activity": ids[0], "captured_CO2": .9,
                  "fossil_before": .6, "fossil_after": .06, "nonfossil_before": .4, "nonfossil_after": .04}], "steam_shares": []}
        plan = {"capture_activity": dict(name="capture", reference_product="stored CO2", unit="kilogram", location="NL"), "steam_plan": {"market": "steam"}}
        changed_a, changed_b = s.capture_off_matrices(c, audit, plan)
        self.assertEqual(changed_a[1, 0], 0)
        self.assertEqual(changed_a[3, 0], -.2)
        np.testing.assert_allclose(changed_b[:, 0].toarray().ravel(), [.6, .4])
        self.assertEqual(c.A[1, 0], -.9)

    def test_annual_production_pool_keeps_zero_share_and_uses_declared_units(self):
        names = ["pyrolysis oil, hydrogenated, from plastic waste pyrolysis 1, mode 1, stage-based, economic allocation (por)",
                 "pyrolysis oil, hydrogenated, from plastic waste pyrolysis 1, mode 2, stage-based, economic allocation (por)",
                 "pyrolysis oil, hydrogenated, from plastic waste pyrolysis 5_2, stage-based, economic allocation (por)"]
        c = system(A=np.eye(3), B=[[0, 0, 0]], activities={i: (n, "pyrolysis oil", "kilogram", "NL") for i, n in enumerate(names)})
        data = pd.DataFrame([dict(LOCATION="Rotterdam", PRODUCT="pyl_oil", TECHNOLOGY="plastic_waste_pyrolysis_1", MODE_OF_OPERATION=m, YEAR=2040, LocalProductionByMode=v) for m, v in [(1, 3), (2, 6)]])
        weights, audit = s.pyrolysis_supplier_pool(c, data, 2040, period_years=3, kt_to_kg=100)
        self.assertAlmostEqual(weights[0], 1 / 3)
        self.assertAlmostEqual(weights[1], 2 / 3)
        self.assertEqual(weights[2], 0)
        self.assertEqual(sum(x["annual_kg"] for x in audit), 300)


class ReportingChecks(unittest.TestCase):
    def frame(self):
        rows = []
        for name, ef, ipcc, hypothetical, change in [("active", 10., -1., False, .2), ("zero", 20., .2, True, 10.)]:
            for method, before in [(s.EF_CLIMATE, ef), (s.IPCC_BIOGENIC, ipcc), ("EF toxicity", 1.)]:
                rows.append(dict(sensitivity="toy", scenario="CL", year=2040, variable=name,
                                 impact_category=method, before=before, after=before + change, hypothetical=hypothetical))
        return pd.DataFrame(rows)

    def test_zero_production_is_listed_but_never_wins(self):
        table, maxima, zeros = s.classify_changes(self.frame())
        self.assertEqual(maxima.variable.tolist(), ["active"])
        self.assertEqual(set(zeros.variable), {"zero"})
        self.assertFalse(table.loc[table.hypothetical, "eligible"].any())

    def test_IPCC_uses_EF_denominator_and_toxicity_is_low_robustness(self):
        table, _, _ = s.classify_changes(self.frame())
        row = table[table.variable.eq("active") & table.impact_category.eq(s.IPCC_BIOGENIC)].iloc[0]
        self.assertAlmostEqual(row.screen_percent, 2.)
        self.assertEqual(row.provisional_class, "1–<5%")
        self.assertTrue(table[table.impact_category.eq("EF toxicity")].low_robustness.all())

    def test_magnitude_filter_excludes_near_zero_reference(self):
        f = self.frame();mask = f.variable.eq("active") & f.impact_category.eq("EF toxicity")
        f.loc[mask, ["before", "after"]] = [1e-9, 1.]
        table, _, _ = s.classify_changes(f)
        self.assertFalse(table.loc[mask, "eligible"].iloc[0])

    def test_IPCC_outliers_are_excluded(self):
        f = pd.DataFrame([dict(scenario="CL", year=2040, variable=str(i), impact_category=m, value=v)
                         for m in ["synthetic", s.IPCC_BIOGENIC] for i, v in enumerate([1, 1, 25])])
        out = s.outlier_rows(f)
        self.assertEqual(out.impact_category.tolist(), ["synthetic"])

    def test_recorded_comparison_rejects_missing_coordinates_and_too_large_error(self):
        f = self.frame();s.compare_recorded(f, f)
        with self.assertRaisesRegex(ValueError, "coordinates"):
            s.compare_recorded(f.iloc[:-1], f)
        n = f.copy();n.loc[0, "after"] *= 1 + 1e-6
        with self.assertRaisesRegex(ValueError, "exceeds"):
            s.compare_recorded(n, f)

    def test_declared_source_is_required_for_combined_lithium(self):
        c = system()
        with self.assertRaisesRegex(ValueError, "Declared RELICS"):
            s.score_combined_lithium(c, [])
        with self.assertRaisesRegex(ValueError, "nonnegative"):
            s.score_combined_lithium(c, [], factor=-1)


class PublicationChecks(unittest.TestCase):
    def test_notebook_outputs_are_cleared_and_every_section_has_five_cells(self):
        root = Path(__file__).resolve().parents[1]
        doc = json.loads((root / "6_sensitivity_analysis.ipynb").read_text())
        source = "".join("".join(c["source"]) for c in doc["cells"])
        self.assertNotIn("/Users/", source)
        self.assertNotIn("thesis_workflows", source)
        for cell in doc["cells"]:
            if cell["cell_type"] == "code":
                self.assertEqual(cell["outputs"], [])
                self.assertIsNone(cell["execution_count"])
        for label in s.FINISHED_SCREENS:
            tags = [cell["metadata"].get("tags", []) for cell in doc["cells"]]
            for role in ["sensitivity-section", "sensitivity-settings", "sensitivity-run", "sensitivity-table", "sensitivity-figure"]:
                self.assertEqual(sum(role in t and label in t for t in tags), 1)

    def test_module_has_no_local_workflow_dependency_or_private_path(self):
        text = Path(s.__file__).read_text()
        self.assertNotIn("thesis_workflows", text)
        self.assertNotIn("/Users/", text)
        self.assertNotIn("Dropbox", text)


class ReferencePins(unittest.TestCase):
    def fixture(self, directory, years=(2040,)):
        root = Path(directory); package = root / "synthetic.zip"; package.write_bytes(b"synthetic package hash")
        references = []
        for year in years:
            frame = pd.DataFrame([dict(scenario="synthetic - CL", year=year, variable="toy", impact_category="synthetic", value=2., production_kg=1., hypothetical=False)])
            table = root / f"table-{year}.csv"; frame.to_csv(table, index=False)
            record = root / f"record-{year}.json"; record.write_text(json.dumps(dict(status="completed", package_sha256=s.sha256(package), result_table_sha256=s.sha256(table), result_metadata={"methods": ["synthetic"]}, paths={})))
            references.append(dict(allocation="economic", scenario="CL", year=year, package=str(package), package_sha256=s.sha256(package), table=str(table), table_sha256=s.sha256(table), record=str(record), inventory_prefix=f"synthetic/{year}/"))
        index = root / "index.json"; index.write_text(json.dumps({"status": "verified", "cases": references}))
        return index, references

    def test_reference_table_is_pinned_and_never_replaced_by_latest(self):
        with TemporaryDirectory() as d:
            index, entries = self.fixture(d)
            study = s.ReferenceStudy(index, scenarios=("CL",), years=(2040,))
            self.assertEqual(len(study.reference_table()), 1)
            Path(entries[0]["table"]).write_text("changed")
            with self.assertRaisesRegex(ValueError, "Pinned reference table"):
                study.reference_table()

    def test_missing_case_and_running_index_are_rejected(self):
        with TemporaryDirectory() as d:
            index, _ = self.fixture(d)
            with self.assertRaisesRegex(ValueError, "exactly"):
                s.ReferenceStudy(index, scenarios=("CL",), years=(2040, 2045))
            doc = json.loads(index.read_text());doc["status"] = "running";index.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, "unfinished"):
                s.ReferenceStudy(index, scenarios=("CL",), years=(2040,))

    def test_reference_cache_does_not_confuse_years_in_the_same_package(self):
        with TemporaryDirectory() as d:
            index, entries = self.fixture(d, (2040, 2045))
            study = s.ReferenceStudy(index, scenarios=("CL",), years=(2040, 2045))
            def tiny(*args, **kwargs):
                c = system(A=[[1]], B=[[2]], Q=[[1]])
                c.mapping = {"toy": {"dataset": [{"name": "activity 0", "reference product": "product 0", "unit": "kilogram"}]}}
                return c
            combined = pd.DataFrame([dict(variable="toy", impact_category=s.COMBINED_LITHIUM, value=0.)])
            with patch("lca_transience.core.lcia_configuration.LciaSelection.from_record", return_value=SimpleNamespace()), patch.object(s, "load_case", side_effect=tiny) as load, patch.object(s, "reconcile"), patch.object(s, "score_combined_lithium", return_value=combined):
                first = study._load(entries[0])[0]
                second = study._load(entries[1])[0]
                self.assertIsNot(first, second)
                self.assertEqual(load.call_count, 2)



if __name__ == "__main__":
    unittest.main()
