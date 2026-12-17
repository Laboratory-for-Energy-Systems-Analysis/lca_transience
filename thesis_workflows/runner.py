"""Explicit, isolated research jobs around the unchanged upstream runtime."""
from pathlib import Path
from contextlib import contextmanager
from functools import wraps
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys

from .profile import RuntimeProfile
from .records import new_record, read_record, save_record, stage, sha256, write_json, verify_files, catalogue
from .inputs import Selection, prepare, freeze_forecast, freeze_policy


def execute(profile_path, selection, *, route="runner"):
    profile = RuntimeProfile.load(profile_path)
    if route not in {"runner", "notebook"}:
        raise ValueError("Select runner or notebook.")
    record_path = new_record(profile, selection.dictionary(), route=route)
    return launch(profile_path, record_path, "run")


def build_inventory(profile_path, version):
    profile = RuntimeProfile.load(profile_path)
    if not re.fullmatch(r"inv\d{4}-\d{2}-\d{2}[a-z]?", version):
        raise ValueError("Use a versioned inventory name.")
    if (profile.path("inventory_root") / version).exists():
        raise FileExistsError("Inventory versions are never overwritten.")
    settings = {"tag": "inventory-" + version, "inventory_version": version}
    record_path = new_record(profile, settings, route="notebook")
    return launch(profile_path, record_path, "inventory")


def launch(profile_path, record_path, action):
    profile = RuntimeProfile.load(profile_path)
    if shutil.disk_usage(profile.path("brightway_root")).free < profile.data.get("minimum_free_bytes", 5_000_000_000):
        raise RuntimeError("Insufficient free space; no job was started and nothing was cleaned.")
    log = Path(record_path).parent / "worker.log"
    environment = dict(os.environ, PYTHONPATH=str(profile.path("repository")), PYTHONDONTWRITEBYTECODE="1")
    with log.open("x") as stream:
        result = subprocess.run([sys.executable, "-m", "thesis_workflows.worker",
                                 str(Path(profile_path).resolve()), str(record_path), action],
                                cwd=profile.path("repository"), env=environment,
                                stdout=stream, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"Research worker failed; inspect {log}")
    record = read_record(record_path)
    if record["status"] != "completed":
        raise ValueError("Worker ended without a completed run record.")
    catalogue(profile)
    return record


class NotebookCells:
    """Select one code cell by an unambiguous source marker, not cell numbers."""
    def __init__(self, path, namespace):
        self.cells = ["".join(cell["source"]) for cell in json.loads(Path(path).read_text())["cells"]
                      if cell["cell_type"] == "code"]
        self.namespace = namespace
        self.executed = []

    def run(self, marker):
        matches = [source for source in self.cells if marker in source]
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one notebook cell for {marker!r}; found {len(matches)}")
        exec(compile(matches[0], "upstream export notebook: " + marker, "exec"), self.namespace)
        self.executed.append(marker)


@contextmanager
def redirected_reports(directory):
    """Override output-directory defaults only; preserve all scientific options."""
    from lca_transience.cases.por import por_supplier_linking as links, por_carbon_emissions as carbon
    from lca_transience.circularity import metals_scenario_policy as metals
    definitions = [(links, "attach_por_supplier_linking", "links"),
                   (carbon, "apply_por_carbon_emissions", "carbon"),
                   (metals, "attach_metal_steel_policy", "metals")]
    previous = []
    for module, name, label in definitions:
        original = getattr(module, name)
        @wraps(original)
        def wrapper(*args, _function=original, _label=label, **kwargs):
            kwargs.setdefault("report_dir", Path(directory) / _label)
            return _function(*args, **kwargs)
        previous.append((module, name, original))
        setattr(module, name, wrapper)
    try:
        yield
    finally:
        for module, name, original in previous:
            setattr(module, name, original)


def notebook_namespace(profile, directory, *, inventory_version=None, selection=None):
    import config
    namespace = {"__name__": "__main__", "re": re, "create_db_package": True, "create_dbs": False}
    cells = NotebookCells(profile.path("repository") / "1_export_packages.ipynb", namespace)
    cells.run("from config import ASSESSMENT_SCOPES")
    cells.run('POR_INPUT_MODE = "')
    namespace.update(PACKAGE_YEARS_OVERRIDE=[2050] if selection is None else list(selection.years),
                     bau_iam_scenario=profile.data["iam_pathway"],
                     POR_INPUT_MODE="build" if inventory_version else "reuse",
                     POR_INPUT_MANIFEST=None if inventory_version else selection.manifest,
                     POR_INVENTORY_VERSION=inventory_version,
                     POR_OUTPUT_ROOT=profile.path("inventory_root"),
                     POR_INPUT_VARIANT=profile.data.get("default_variant", "itom-rebuild-economic") if selection is None else selection.variant,
                     POR_BUILD_REFERENCE=str(profile.path("reference_workbook")),
                     POR_SCENARIO_INPUTS=profile.data["scenario_inputs"],
                     POR_NATIVE_STEAM_REFERENCE=profile.data.get("native_steam_reference"),
                     POR_PREPARED_INPUTS_DIR=profile.writable(Path(directory) / "prepared"),
                     POR_ENABLE_CAPTURE=True if selection is None else selection.capture)
    return cells, namespace


def inventory_job(profile, record_path):
    with stage(profile, record_path, "inventory") as record:
        directory = Path(record_path).parent
        cells, namespace = notebook_namespace(profile, directory,
                                               inventory_version=record["settings"]["inventory_version"])
        cells.run("if POR_INPUT_MODE not in")
        manifest = profile.path("inventory_root") / record["settings"]["inventory_version"] / "manifest.json"
        document = json.loads(manifest.read_text())
        verify_files({str(manifest.parent/name): value for name, value in document["checksums"].items()})
        record["paths"].update(manifest=str(manifest), prepared=str(namespace["por_prepared_inputs"].directory))
        record.update(status="completed", notebook_cells=cells.executed, inventory_manifest_sha256=sha256(manifest))


def _configure_model(profile, directory):
    import config
    config.PROJECT_NAME = profile.data["project_name"]
    config.PACKAGE_OUTPUT_DIR = profile.writable(profile.path("package_root") / Path(directory).name)
    config.INPUT_SNAPSHOT_DIR = profile.writable(Path(directory) / "snapshots")
    import bw2data as bd
    if Path(bd.projects._base_data_dir).resolve() != profile.path("brightway_root"):
        raise ValueError("Unexpected Brightway root.")
    if profile.data["project_name"] not in bd.projects:
        raise ValueError("The dedicated project does not exist; do not create a substitute.")
    bd.projects.set_current(profile.data["project_name"])


def notebook_build(profile, selection, directory, forecast, policy_path):
    from IPython.display import display
    from datapackage import Package
    cells, namespace = notebook_namespace(profile, directory, selection=selection)
    namespace["display"] = display
    cells.run("import bw2io as bi")
    cells.run("create_db_package = True")
    # The separate settings cells are deliberately executed before overrides.
    cells.run("NONFERROUS_METALS_SCENARIO =")
    namespace.update(NONFERROUS_METALS_SCENARIO=selection.metals_case,
                     METALS_POLICY_FILE=policy_path, LIFETIME_CHANGE_2050=selection.lifetime_change,
                     MATERIAL_EFFICIENCY_2050=selection.material_efficiency,
                     PATHWAYS_PACKAGE_BASENAME=Path(directory).name)
    cells.run("if POR_INPUT_MODE not in")
    prepared = namespace["por_prepared_inputs"]
    cells.run("itom_inventory_snapshot = None")
    cells.run("def load_selected_metal_steel_policy")
    cells.run("sps_op = Package")
    selected = []
    for scenario in namespace["scenarios"]:
        if any(item["scenario"] in selection.scenarios for item in scenario["external scenarios"]):
            for item in scenario["external scenarios"]:
                if item["scenario"] == "fc_nz":
                    item["data"] = Package(str(forecast), base_path=str(forecast.parent))
            selected.append(scenario)
    namespace["scenarios"] = selected
    with redirected_reports(Path(directory) / "audit"):
        cells.run("ndb = pr.PathwaysDataPackage(")
        cells.run("por_linking.attach_por_pathways_export(ndb,")
        cells.run("ndb.create_datapackage(")
    return Path(namespace["selected_package_path"]), prepared, cells.executed


def runner_build(profile, selection, directory, forecast, policy_path):
    import config
    import premise as pr
    private_keys = sys.modules["private_keys"]
    from datapackage import Package
    from lca_transience.cases.por import por_supplier_linking as links, por_carbon_emissions as carbon
    from lca_transience.cases.por.por_scenario_inputs import fresh_scenario_definitions
    from lca_transience.circularity import metals_scenario_policy as metals
    import primary_vs_secondary_metals.share_files as shares
    prepared = prepare(profile, selection, directory)
    shares.prepare_policy_share_data(policy_path, source="yaml", force=False)
    policy = metals.MetalSteelPolicy.from_file(policy_path, nonferrous_case=selection.metals_case)
    definitions = [{"model": "remind", "pathway": profile.data["iam_pathway"], "year": selection.years[-1],
                    "external scenarios": [{"scenario": "fc_nz", "data": Package(str(forecast), base_path=str(forecast.parent))},
                                           {"scenario": scenario, "data": Package(str(prepared.descriptor_path), base_path=str(prepared.directory))}]}
                   for scenario in selection.scenarios]
    links.configure_por_export_support()
    package = pr.PathwaysDataPackage(scenarios=fresh_scenario_definitions(definitions), years=list(selection.years),
              source_db=config.DB_NAME_INIT, source_version=config.EI_VERSION,
              key=private_keys.KEY_PREMISE, biosphere_name=config.BIOSPHERE_DB)
    metals.attach_metal_steel_policy(package.datapackage, policy=policy, stage="pathways", report_dir=Path(directory)/"audit/metals")
    metals.attach_metal_steel_package_provenance(package, policy)
    links.attach_por_supplier_linking(package.datapackage, policy=prepared.linking_policy(), stage="pathways", report_dir=Path(directory)/"audit/links")
    carbon.attach_por_carbon_emissions(package.datapackage, stage="pathways", policy_path=prepared.carbon_policy_path, report_dir=Path(directory)/"audit/carbon")
    carbon.attach_carbon_package_provenance(package)
    prepared.attach_capture(package.datapackage, stage="pathways", enabled=selection.capture)
    if selection.lifetime_change is not None:
        from lca_transience.circularity import lifetime_extension as lifetime
        lifetime.attach_lifetime_extension(package.datapackage, lifetime.load_lifetime_policy(selection.lifetime_change), stage="pathways", report_dir=Path(directory)/"audit/lifetime")
    if selection.material_efficiency is not None:
        from lca_transience.circularity import material_efficiency as material
        policy_material = material.load_material_efficiency_policy(selection.material_efficiency)
        material.attach_material_efficiency(package.datapackage, policy_material, stage="pathways", report_dir=Path(directory)/"audit/material_efficiency")
        material.attach_material_efficiency_package_provenance(package, policy_material)
    links.attach_por_pathways_export(package, policy=prepared.linking_policy(), stage="pathways")
    package.create_datapackage(name=Path(directory).name)
    return Path(config.store_generated_package(Path(directory).name)), prepared, []


def calculate(profile, selection, package, directory):
    import numpy as np
    import pandas as pd
    import config
    from pathways import Pathways
    from lca_transience.core.lcia_configuration import LciaSelection
    from lca_transience.integration import por_classifications as classifications
    catalogue = LciaSelection.load(); methods = profile.data["methods"]
    catalogue.require_methods(methods)
    instance = Pathways(datapackage=str(package), ecoinvent_version=catalogue.version, debug=False)
    catalogue.configure_pathways(instance)
    classifications.prepare_pathways_classifications(instance, package_path=package)
    instance.units.update({"Mt Crude steel": {"kilogram": "1e+9"}, "Mt/year": {"kilogram": "1e+9"},
                           "kt/year": {"kilogram": "1e+6"}, "kt/yr": {"kilogram": "1e+6"}})
    variables = [name if name.startswith("EXT - ") else "EXT - 1 - " + name for name in profile.data["products"]]
    scenarios = [next(str(name) for name in instance.scenarios.pathway.values
                      if str(name).endswith(" - " + scenario)) for scenario in selection.scenarios]
    volumes = []
    for scenario in scenarios:
        for year in selection.years:
            for variable in variables:
                original = float(instance.scenarios.sel(variables=variable, region="NL", year=year, pathway=scenario).values.item())
                factor = config.production_mass_factor(instance.scenarios.attrs["units"][variable])
                volumes.append(dict(scenario=scenario, year=year, variable=variable, scenario_quantity=original,
                                    production_kg=original*factor, hypothetical=bool(original==0)))
                instance.scenarios.loc[dict(variables=variable, region="NL", year=year, pathway=scenario)] = 1/factor
    instance.calculate(methods=methods, models=["remind"], regions=["NL"], scenarios=scenarios,
                       years=list(selection.years), variables=variables, use_distributions=0,
                       multiprocessing=False, postprocess_multiprocessing=False)
    output = Path(instance.export_results(filename=str(Path(directory)/"native_unit_results")))
    frame = pd.read_parquet(output)
    if not np.isfinite(frame.value).all():
        raise ValueError("Native results are non-finite.")
    result = frame.groupby(["scenario", "year", "variable", "impact_category"], dropna=False).value.sum().reset_index()
    result = result.merge(pd.DataFrame(volumes), on=["scenario", "year", "variable"], validate="many_to_one")
    # Preserve explicitly selected zero-impact methods rather than silently dropping them.
    index = pd.MultiIndex.from_product([scenarios, selection.years, variables, methods],
                                       names=["scenario", "year", "variable", "impact_category"])
    result = result.set_index(list(index.names)).reindex(index)
    result["value"] = result["value"].fillna(0)
    result = result.reset_index()
    volume_frame = pd.DataFrame(volumes)
    for col in ("hypothetical", "production_kg", "scenario_quantity"):
        if result[col].isna().any():
            result = result.drop(columns=[col]).merge(volume_frame[["scenario", "year", "variable", col]],
                      on=["scenario", "year", "variable"], validate="many_to_one")
    return result, dict(result_basis="one_kg_product", native_file=str(output), native_sha256=sha256(output),
                        package_sha256=sha256(package), production=volumes, methods=methods,
                        units=catalogue.units(methods), **catalogue.provenance())


def model_job(profile, record_path):
    record = read_record(record_path)
    settings = dict(record["settings"])
    settings["scenarios"], settings["years"] = tuple(settings["scenarios"]), tuple(settings["years"])
    selection = Selection(**settings).validate()
    directory = Path(record_path).parent
    _configure_model(profile, directory)
    with stage(profile, record_path, "build") as record:
        forecast, sources = freeze_forecast(profile, directory/"forecast")
        policy = freeze_policy(profile, directory)
        build = notebook_build if record["route"] == "notebook" else runner_build
        package, prepared, executed = build(profile, selection, directory, forecast, policy)
        prepared.verify(); verify_files(sources)
        record["paths"].update(package=str(package), prepared=str(prepared.directory), forecast=str(forecast))
        record.update(package_sha256=sha256(package), forecast_sources=sources,
                      prepared_fingerprints={str(prepared.directory/name): digest for name, digest in prepared.fingerprints.items()},
                      notebook_cells=executed)
    with stage(profile, record_path, "calculate") as record:
        result, metadata = calculate(profile, selection, package, directory)
        record["result_metadata"] = metadata
        public = profile.writable(profile.path("results_root") / record["run_id"])
        public.mkdir(parents=True, exist_ok=False)
        table = public/"per_kg_results.csv"; result.to_csv(table, index=False)
        record["paths"]["table"] = str(table)
        record["result_table_sha256"] = sha256(table)
        record["status"] = "completed"
    # A portable receipt points to the heavy external artifacts but contains no credentials.
    write_json(public/"run.json", read_record(record_path))
