"""Synthetic fixtures for runtime, provenance, matrices and research exports."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import io
import json
import unittest
import zipfile

import numpy as np
import pandas as pd
from scipy import sparse

from thesis_workflows.profile import RuntimeProfile
from thesis_workflows.records import sha256, write_json, read_record, save_record, stage, reopen, catalogue
from thesis_workflows.inputs import Selection, validate_batch
from thesis_workflows.runner import NotebookCells, redirected_reports
from thesis_workflows.worker import RedactedStream
from thesis_workflows.inventory_compare import compare_builds
from thesis_workflows.matrices import MatrixCase, Change, override, reconcile, load_case, endpoint_decomposition
from thesis_workflows.analysis import compare_tables, grouped_contributions, direct_emissions
from thesis_workflows.outputs import publish


def profile_fixture(root):
    root = Path(root).resolve()
    names = ("repository", "private_inputs", "brightway_root", "cache_root", "scratch_root",
             "package_root", "inventory_root", "run_root", "results_root", "history")
    paths = {name: root/name for name in names}
    for path in paths.values():
        path.mkdir()
    reference = paths["private_inputs"]/"reference.xlsx";reference.write_text("synthetic")
    key = root/"credentials.py";key.write_text("raise RuntimeError('must not execute during profile loading')")
    data = {name: str(path) for name, path in paths.items() if name != "history"}
    data.update(reference_workbook=str(reference), premise_key_file=str(key), project_name="synthetic-project",
                scenario_inputs={"CL": "synthetic-cl", "OCE": "synthetic-oce"}, methods=["test"],
                products=["root"], history_roots=[str(paths["history"])])
    settings = root/"runtime.json";settings.write_text(json.dumps(data))
    return RuntimeProfile.load(settings), settings


def case_fixture():
    return MatrixCase(sparse.csc_matrix([[1., -.5], [0., 1.]]),
                      sparse.csc_matrix([[2., 3.]]),
                      {0: ("supplier", "supplier", "kilogram", "NL"),
                       1: ("root", "root", "kilogram", "NL")},
                      {0: ("synthetic emission", "air", "unspecified", "kilogram")},
                      np.array([[1.]]), methods=("test",), mapping={"product": {"dataset": [
                          {"name": "root", "reference product": "root", "unit": "kilogram"}]}})


class RuntimeTests(unittest.TestCase):
    def test_profile_load_does_not_execute_credentials(self):
        with TemporaryDirectory() as root:
            profile, _ = profile_fixture(root)
            self.assertEqual(profile.data["project_name"], "synthetic-project")

    def test_missing_profile_requires_explicit_setting(self):
        with patch.dict("os.environ", {}, clear=True), self.assertRaises(ValueError):
            RuntimeProfile.load()

    def test_profile_cannot_live_in_repository(self):
        with TemporaryDirectory() as root:
            profile, source = profile_fixture(root)
            target = profile.path("repository")/"runtime.json";target.write_text(source.read_text())
            with self.assertRaises(ValueError):RuntimeProfile.load(target)

    def test_original_project_name_is_rejected(self):
        with TemporaryDirectory() as root:
            profile, _ = profile_fixture(root);data=dict(profile.data, project_name="por")
            with self.assertRaises(ValueError):RuntimeProfile(data).validate()

    def test_heavy_storage_in_dropbox_is_rejected(self):
        with TemporaryDirectory() as root:
            profile, _ = profile_fixture(root);data=dict(profile.data, cache_root=str(Path(root)/"Dropbox/cache"))
            with self.assertRaises(ValueError):RuntimeProfile(data).validate()

    def test_input_and_history_writes_are_rejected(self):
        with TemporaryDirectory() as root:
            profile, _ = profile_fixture(root)
            for path in [profile.path("private_inputs")/"new.csv", Path(profile.data["history_roots"][0])/"new.csv"]:
                with self.subTest(path=path), self.assertRaises(ValueError):profile.writable(path)

    def test_unmanaged_write_is_rejected(self):
        with TemporaryDirectory() as root:
            profile, _ = profile_fixture(root)
            with self.assertRaises(ValueError):profile.writable(Path(root)/"other/new.csv")

    def test_output_inside_history_is_rejected_at_load(self):
        with TemporaryDirectory() as root:
            profile, _ = profile_fixture(root)
            data=dict(profile.data, run_root=str(Path(profile.data["history_roots"][0])/"runs"))
            with self.assertRaises(ValueError):RuntimeProfile(data).validate()

    def test_model_import_before_activation_is_rejected(self):
        with TemporaryDirectory() as root:
            profile, _ = profile_fixture(root)
            with patch.dict("sys.modules", {"premise": SimpleNamespace()}), self.assertRaises(RuntimeError):
                profile.activate(profile.path("scratch_root")/"job")


class ProvenanceTests(unittest.TestCase):
    def test_read_is_nonmutating(self):
        with TemporaryDirectory() as root:
            p=Path(root)/"record.json";write_json(p,{"value":1});before=(sha256(p),p.stat().st_mtime_ns)
            self.assertEqual(read_record(p),{"value":1});self.assertEqual(before,(sha256(p),p.stat().st_mtime_ns))

    def test_json_creation_refuses_overwrite(self):
        with TemporaryDirectory() as root:
            p=Path(root)/"record.json";write_json(p,{"value":1})
            with self.assertRaises(FileExistsError):write_json(p,{"value":2})

    def test_stage_is_immutable_and_failure_is_recorded(self):
        with TemporaryDirectory() as root:
            profile,_=profile_fixture(root);p=profile.path("run_root")/"run.json"
            write_json(p,{"stages":{},"status":"prepared"})
            with stage(profile,p,"first") as record:record["value"]=1
            with self.assertRaises(FileExistsError):
                with stage(profile,p,"first"):pass
            with self.assertRaisesRegex(RuntimeError,"synthetic"):
                with stage(profile,p,"second"):raise RuntimeError("synthetic")
            self.assertEqual(read_record(p)["stages"]["second"]["status"],"failed")

    def test_historical_record_cannot_be_saved(self):
        with TemporaryDirectory() as root:
            profile,_=profile_fixture(root)
            with self.assertRaises(ValueError):save_record(profile,Path(profile.data["history_roots"][0])/"run.json",{})

    def test_reopen_checks_artifacts_and_does_not_rewrite_the_record(self):
        with TemporaryDirectory() as root:
            profile,_=profile_fixture(root);folder=profile.path("run_root")/"job";folder.mkdir()
            package=folder/"package.zip";package.write_text("synthetic package")
            table=folder/"table.csv";table.write_text("value\n1\n")
            record=folder/"run.json";write_json(record,dict(status="completed",paths={"package":str(package),"table":str(table)},
                         package_sha256=sha256(package),result_table_sha256=sha256(table)))
            before=record.stat().st_mtime_ns;self.assertEqual(reopen(profile,record)["status"],"completed")
            self.assertEqual(record.stat().st_mtime_ns,before)
            table.write_text("changed")
            with self.assertRaises(ValueError):reopen(profile,record)

    def test_catalogue_writes_only_new_output_index(self):
        with TemporaryDirectory() as root:
            profile,_=profile_fixture(root);folder=profile.path("run_root")/"job";folder.mkdir()
            record=folder/"run.json";write_json(record,dict(run_id="job",status="completed",route="synthetic",settings={}))
            before=sha256(record);target=catalogue(profile)
            self.assertTrue(target.is_relative_to(profile.path("results_root")))
            self.assertIn("job",target.read_text());self.assertEqual(sha256(record),before)

    def test_manifest_checksum_is_checked_before_run(self):
        with TemporaryDirectory() as root:
            root=Path(root);p=root/"input.txt";p.write_text("original")
            m=root/"manifest.json";m.write_text(json.dumps({"variants":{"v":{}},"checksums":{"input.txt":sha256(p)}}))
            selection=Selection("test",str(m),variant="v");self.assertEqual(validate_batch([selection]),(selection,))
            p.write_text("changed")
            with self.assertRaises(ValueError):selection.validate()

    def test_duplicate_case_or_year_rejected(self):
        for options in [dict(scenarios=("CL","CL")),dict(years=(2050,2050)),dict(scenarios=("missing",))]:
            with self.assertRaises(ValueError):Selection("test","unused",**options).validate()


class MatrixTests(unittest.TestCase):
    def test_scores_and_supplies_reconcile(self):
        case=case_fixture();self.assertAlmostEqual(case.solve_scores()[0,1],4.)
        physical,impacts,processes,total=case.contributions([0,1])
        self.assertAlmostEqual(total[0],4.);self.assertAlmostEqual(physical[0],4.)
        self.assertLessEqual(max(c["max_componentwise_backward_error"] for c in case.solver_checks),1e-10)

    def test_first_tier_is_signed_and_additive(self):
        case=case_fixture();self.assertAlmostEqual(case.first_tier(1).contribution.sum(),4.)
        case=MatrixCase([[1,-.5],[0,-1]],[[2,3]],case.activities,case.biosphere,[[1]],methods=("test",))
        self.assertAlmostEqual(case.first_tier(1).contribution.sum(),-4.)

    def test_declared_override_does_not_mutate_baseline(self):
        case=case_fixture();changed=override(case,[Change("A",0,1,-.5,-1.,"synthetic supplier change")])
        self.assertEqual(case.A[0,1],-.5);self.assertAlmostEqual(changed.solve_scores()[0,1],5.)

    def test_biosphere_override_and_endpoint_sum(self):
        case=case_fixture();changed=override(case,[Change("B",0,0,2.,4.,"synthetic emission change")])
        table=endpoint_decomposition(case,changed,"product")
        self.assertAlmostEqual(table.difference.sum(),1.)

    def test_technosphere_endpoint_sum(self):
        case=case_fixture();changed=override(case,[Change("A",0,1,-.5,-1.,"synthetic supplier change")])
        self.assertAlmostEqual(endpoint_decomposition(case,changed,"product").difference.sum(),1.)

    def test_override_requires_exact_baseline_reason_and_unique_coordinate(self):
        case=case_fixture()
        bad=[[Change("A",0,1,2.,1.,"wrong baseline")], [Change("A",0,1,-.5,1.,"")],
             [Change("A",0,1,-.5,1.,"a"),Change("A",0,1,-.5,2.,"b")]]
        for changes in bad:
            with self.subTest(changes=changes),self.assertRaises(ValueError):override(case,changes)

    def test_native_mismatch_fails(self):
        case=case_fixture();native=pd.Series([4.],index=pd.MultiIndex.from_tuples([("product","test")]))
        self.assertTrue(reconcile(case,native,["product"]).passed.all())
        native.iloc[0]=5.
        with self.assertRaises(ValueError):reconcile(case,native,["product"])

    def test_matrix_dimensions_and_nonfinite_rejected(self):
        case=case_fixture()
        with self.assertRaises(ValueError):MatrixCase([[1]],[[np.nan]],{0:case.activities[0]},case.biosphere,[[1]],methods=("test",))
        with self.assertRaises(ValueError):MatrixCase([[1]],[[1,2]],{0:case.activities[0]},case.biosphere,[[1]],methods=("test",))

    def test_independent_csv_reader_uses_flip_and_signed_biosphere(self):
        with TemporaryDirectory() as root:
            p=Path(root)/"synthetic.zip";prefix="inventories/remind/SSP2-PkBudg1000-fc_nz-CL/2050/"
            with zipfile.ZipFile(p,"w") as z:
                z.writestr(prefix+"A_matrix_index.csv","index;name;reference product;unit;location\n0;supplier;supplier;kilogram;NL\n1;root;root;kilogram;NL\n")
                z.writestr(prefix+"B_matrix_index.csv","index;name;compartment;subcompartment;unit\n0;synthetic;air;unspecified;kilogram\n")
                z.writestr(prefix+"A_matrix.csv","index of activity;index of product;value;flip\n0;0;1;0\n1;1;1;0\n1;0;0.5;1\n")
                z.writestr(prefix+"B_matrix.csv","index of activity;index of biosphere flow;value\n0;0;2\n1;0;-3\n")
                z.writestr("mapping/mapping.yaml","{}")
            selection=SimpleNamespace(require_methods=lambda methods:None,provenance=lambda:{},
                entries={"test":{"exchanges":[{"name":"synthetic","categories":["air","unspecified"],"amount":1.}]}})
            case=load_case(p,"CL",2050,["test"],selection=selection)
            self.assertAlmostEqual(case.solve_scores()[0,1],-2.)
            with self.assertRaises(ValueError):load_case(p,"CL",2050,["test"],selection=selection,expected_hash="wrong")


class AnalysisTests(unittest.TestCase):
    def test_grouped_contributions_and_onsite_exclude_upstream_double_count(self):
        case=case_fixture();groups={case.activities[0]:"upstream",case.activities[1]:"site"}
        self.assertAlmostEqual(grouped_contributions(case,[0,1],groups).sum().iloc[0],4.)
        table=direct_emissions(case,[.5,1.],[1],["synthetic emission"])
        self.assertAlmostEqual(table.amount.sum(),3.)
        case.activities=dict(reversed(list(case.activities.items())))
        self.assertAlmostEqual(grouped_contributions(case,[0,1],groups).loc["site","test"],3.)
        with self.assertRaises(ValueError):direct_emissions(case,[.5,1.],[-1],["synthetic emission"])

    def test_comparison_requires_matched_unique_scope(self):
        table=pd.DataFrame([dict(variable="p",impact_category="m",value=1.)])
        self.assertEqual(compare_tables(table,table).difference.iloc[0],0.)
        with self.assertRaises(ValueError):compare_tables(table,table.assign(variable="other"))
        with self.assertRaises(ValueError):compare_tables(table,pd.concat([table,table]))
        with self.assertRaises(ValueError):compare_tables(table,table.assign(value=2.),tolerance=1e-5)

    def test_comparison_cannot_silently_drop_year_or_scenario(self):
        table=pd.DataFrame([dict(variable="p",impact_category="m",value=1.,scenario="CL",year=2050)])
        with self.assertRaises(ValueError):compare_tables(table.drop(columns="year"),table)
        with self.assertRaises(ValueError):compare_tables(table,table.assign(year=2035))

    def test_publication_blocks_failed_checks(self):
        with TemporaryDirectory() as root:
            profile,_=profile_fixture(root)
            with self.assertRaises(ValueError):publish(profile,"task",{},checks=[{"passed":False}])
            self.assertFalse(any(profile.path("results_root").iterdir()))

    def test_publication_has_hashes_and_preview_has_no_csv(self):
        with TemporaryDirectory() as root:
            profile,_=profile_fixture(root);table=pd.DataFrame({"synthetic":[1.]})
            preview=publish(profile,"preview",{"table":table},checks=[{"passed":True}],mode="none")
            self.assertFalse((preview/"table.csv").exists())
            result=publish(profile,"report",{"table":table},checks=[{"passed":True}],mode="report",findings=["Synthetic."])
            self.assertEqual(read_record(result/"analysis.json")["artifacts"]["table.csv"],sha256(result/"table.csv"))

    def test_inventory_comparison_ignores_version_stamp_but_detects_numeric_change(self):
        with TemporaryDirectory() as root:
            left,right=Path(root)/"left",Path(root)/"right";left.mkdir();right.mkdir()
            (left/"check.csv").write_text("build,value\ninv2030-01-01,1\n")
            (right/"check.csv").write_text("build,value\ninv2030-01-01a,1\n")
            self.assertEqual(compare_builds(left,right)[0]["text_differences"],0)
            (right/"check.csv").write_text("build,value\ninv2030-01-01a,2\n")
            self.assertEqual(compare_builds(left,right)[0]["material_numeric_differences"],1)

    def test_notebook_cell_selection_is_unambiguous(self):
        with TemporaryDirectory() as root:
            path=Path(root)/"notebook.ipynb";cell={"cell_type":"code","source":["synthetic_value = 7"]}
            path.write_text(json.dumps({"cells":[cell]}));namespace={};cells=NotebookCells(path,namespace)
            cells.run("synthetic_value =");self.assertEqual(namespace["synthetic_value"],7)
            path.write_text(json.dumps({"cells":[cell,cell]}))
            with self.assertRaises(ValueError):NotebookCells(path,{}).run("synthetic_value =")

    def test_secret_redaction(self):
        output=io.StringIO();stream=RedactedStream(output,"synthetic-secret")
        stream.write("value=synthetic-secret");self.assertEqual(output.getvalue(),"value=[REDACTED]")

    def test_report_redirect_uses_current_hooks_and_preserves_explicit_paths(self):
        import lca_transience.cases.por as por
        import lca_transience.circularity as circularity
        calls=[]
        def original(**kwargs):calls.append(kwargs);return kwargs
        links=SimpleNamespace(attach_por_supplier_linking=original)
        carbon=SimpleNamespace(apply_por_carbon_emissions=original)
        metals=SimpleNamespace(attach_metal_steel_policy=original)
        with patch.object(por,"por_supplier_linking",links,create=True), \
             patch.object(por,"por_carbon_emissions",carbon,create=True), \
             patch.object(circularity,"metals_scenario_policy",metals,create=True):
            with redirected_reports(Path("synthetic-audit")):
                links.attach_por_supplier_linking(policy="synthetic")
                carbon.apply_por_carbon_emissions(report_dir=Path("explicit"))
            self.assertIs(links.attach_por_supplier_linking,original)
        self.assertEqual(calls[0],dict(policy="synthetic",report_dir=Path("synthetic-audit/links")))
        self.assertEqual(calls[1]["report_dir"],Path("explicit"))


if __name__ == "__main__":
    unittest.main()
