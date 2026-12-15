"""Opt-in, balance-checked material reduction in reviewed equipment recipes.

This is a static design sensitivity, not an engineering design or a stock model.
No broad material-name matching, avoided-product credits or output rescaling.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from functools import wraps
import csv
import hashlib
import json
import math
from pathlib import Path
from uuid import uuid4

import yaml

from lca_transience.circularity.metals_scenario_policy import _scale_exchange
from lca_transience.circularity.inventory_adapter_support import stage_legacy_inventory, stage_native_inventory

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / "configuration_file/material_efficiency.yaml"
MARKER = "material efficiency"


def _hash(value):
    # Native checkpoint readers return mapping facades, not always dicts.
    # Compare their contents rather than hashing their repr or object address.
    def plain(item):
        if callable(getattr(item, "items", None)):
            return {key: plain(val) for key, val in item.items()}
        if isinstance(item, (list, tuple)):
            return [plain(val) for val in item]
        if callable(getattr(item, "item", None)):
            return item.item()
        return item
    return hashlib.sha256(json.dumps(plain(value), sort_keys=True, default=str).encode()).hexdigest()


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _number(value, label):
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a finite number.")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"{label} must be finite.")
    return value


def _product(exchange):
    return exchange.get("product", exchange.get("reference product"))


@dataclass(frozen=True)
class MaterialEfficiencyPolicy:
    reduction: float
    config: dict
    path: Path
    source_sha256: str
    _config_hash: str

    def verify_sources(self):
        if _sha(self.path) != self.source_sha256 or _hash(self.config) != self._config_hash:
            raise ValueError("Material-efficiency configuration changed; rebuild the scenarios.")

    @property
    def case_suffix(self):
        # Decimal('0.1') * 100 formats as '10.0', but integer 10 must stay '10'.
        value = format(Decimal(str(self.reduction)) * 100, "f")
        value = value.rstrip("0").rstrip(".") if "." in value else value
        return f"_material_efficiency_minus{value.replace('.', 'p')}pct_{self.config['schedule']['target_year']}"

    def ramp(self, year):
        start, end = (self.config["schedule"][k] for k in ("start_year", "target_year"))
        return min(1., max(0., (_number(year, "Year") - start) / (end - start)))

    def signature(self, year):
        return _hash([self.reduction, self.source_sha256, self._config_hash, year])


def load_material_efficiency_policy(reduction, *, config_path=DEFAULT_CONFIG):
    """Load a requested relative reduction; notebook None leaves this uncalled."""
    reduction = _number(reduction, "Material reduction")
    if not 0 <= reduction < 1:
        raise ValueError("Material reduction must be in [0, 1).")
    path = Path(config_path).resolve()
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    if config.get("schema_version") != 2:
        raise ValueError("Unsupported material-efficiency schema.")
    schedule = config["schedule"]
    if any(type(schedule[k]) is not int for k in ("start_year", "target_year")) or schedule["target_year"] <= schedule["start_year"]:
        raise ValueError("Material-efficiency target year must follow the start year.")
    if not 0 < _number(config["balance_relative_tolerance"], "Balance tolerance") <= 1e-4:
        raise ValueError("Balance tolerance must be positive and at most 1e-4.")
    seen = set()
    for rule in config["rules"]:
        identity = tuple(rule["activity"][k] for k in ("name", "reference product", "location", "unit"))
        if identity in seen or rule["activity"]["unit"] not in ("unit", "square meter"):
            raise ValueError("Require unique, explicitly reviewed unit/area equipment outputs.")
        seen.add(identity)
        if not rule.get("evidence"):
            raise ValueError("Every equipment rule needs its inventory review evidence.")
        occupied = set()
        for group in rule["materials"]:
            cap = _number(group["maximum_reduction"], "Reduction cap")
            target = group.get("reduction_2050")
            if target is not None and not 0 <= _number(target, "Material-specific target") < 1:
                raise ValueError("Material-specific reductions must be in [0, 1).")
            if not 0 <= cap < 1 or not group.get("inputs") or not group.get("end_of_life"):
                raise ValueError("Require an explicit reduction cap, material inputs and embedded end-of-life outputs.")
            if group.get("carbon_fraction") != 0 or group.get("water_fraction") != 0:
                raise ValueError("The initial adapter supports only reviewed dry, carbon-free materials.")
            for role in ("inputs", "manufacturing_scrap", "end_of_life", "processing"):
                for spec in group.get(role, []):
                    if spec["product"] in occupied:
                        raise ValueError("Exchange groups must be disjoint.")
                    if any(key in spec for key in ("expected_total", "amount", "share")):
                        raise ValueError("Do not put licensed inventory amounts/shares in the public configuration; use a local source reference.")
                    occupied.add(spec["product"])
                    if not spec.get("supplier_names"):
                        raise ValueError("Require exact reviewed supplier names, not product-only matching.")
                    if role != "processing" and spec["unit"] != "kilogram":
                        raise ValueError("Material balance flows must use kilograms.")
    if not seen:
        raise ValueError("At least one reviewed equipment rule is required.")
    return MaterialEfficiencyPolicy(reduction, config, path, _sha(path), _hash(config))


def _rule(dataset, policy):
    return next((r for r in policy.config["rules"] if all(dataset.get(k) == v for k, v in r["activity"].items())), None)


def _matched(exchanges, spec, role):
    matches = [(i, e) for i, e in enumerate(exchanges) if e.get("type") == "technosphere" and _product(e) == spec["product"]]
    if not matches:
        raise ValueError(f"Missing reviewed {role} flow: {spec['product']}")
    for _, exchange in matches:
        if exchange.get("name") not in spec["supplier_names"] or exchange.get("unit") != spec["unit"]:
            raise ValueError(f"Unreviewed supplier/unit for {spec['product']}")
        amount = _number(exchange["amount"], "Exchange amount")
        if (role in ("manufacturing_scrap", "end_of_life") and amount >= 0) or (role in ("inputs", "processing") and amount <= 0):
            raise ValueError(f"Wrong exchange sign for {role}: {spec['product']}")
        # Composition is reviewed in the source inventory. If runtime properties
        # are present, reject a conflicting definition instead of ignoring it.
        if role != "processing":
            for key in ("carbon content", "carbon content, fossil", "carbon content, non-fossil", "water content", "water in wet mass"):
                prop = exchange.get("properties", {}).get(key)
                if prop is not None and _number(prop["amount"], key) != 0:
                    raise ValueError(f"Carbon/water-bearing flow is outside this pilot: {spec['product']}")
    return matches


def _reference_key(dataset, role, spec):
    return _hash([dataset.get(k) for k in ("name", "reference product", "location", "unit")] + [role, spec["product"]])


def capture_local_reference(builder, policy, *, reference_database=None):
    """Read quantity anchors locally, before transformations, without public LCI constants."""
    if reference_database is None:
        source = getattr(builder, "_source_inventory_store", None)
        if source is not None:
            from lca_transience.integration.premise_compat import iter_activity_metadata
            reference_database = (source.activity(aid).to_dict() for aid, meta in iter_activity_metadata(source)
                                  if _rule(meta, policy) is not None)
        else:
            reference_database = getattr(builder, "_database", None)
    if reference_database is None:
        raise ValueError("A local licensed source inventory is required for material-efficiency quantity checks. Attach before update or supply reference_database explicitly.")
    totals, identities = {}, set()
    for dataset in reference_database:
        rule = _rule(dataset, policy)
        if rule is None:
            continue
        if rule["name"] in identities:
            raise ValueError("Ambiguous source equipment identity in the local reference inventory.")
        identities.add(rule["name"])
        if dataset.get(MARKER):
            raise ValueError("The material-efficiency source reference must be unadjusted.")
        for group in rule["materials"]:
            for role in ("inputs", "manufacturing_scrap", "end_of_life", "processing"):
                for spec in group.get(role, []):
                    matches = _matched(dataset["exchanges"], spec, role)
                    totals[_reference_key(dataset, role, spec)] = sum(abs(float(e["amount"])) for _, e in matches)
    return totals


def plan_activity(dataset, policy, year, *, reference_totals=None):
    """Return an independent edit and physical ledger, or the original no-op."""
    rule = _rule(dataset, policy)
    if rule is None:
        return dataset, []
    existing = dataset.get(MARKER)
    signature = policy.signature(year)
    if existing:
        if existing["signature"] != signature or existing["exchanges_sha256"] != _hash(dataset["exchanges"]):
            raise ValueError("Material policy or adapted inventory changed; rebuild the scenario.")
        if reference_totals is not None and existing["reference_sha256"] != _hash(reference_totals):
            raise ValueError("Local material reference changed; rebuild the scenario.")
        return dataset, [dict(row, status="already_applied") for row in existing["audit"]]
    if not policy.reduction or not policy.ramp(year):
        return dataset, []
    exchanges = dataset["exchanges"]
    production = [e for e in exchanges if e.get("type") == "production"]
    if len(production) != 1 or not math.isclose(_number(production[0]["amount"], "Production"), 1.) or production[0].get("unit") != dataset["unit"]:
        raise ValueError("Material efficiency requires one unit/area reference output and no co-products.")
    if any(_number(production[0].get("properties", {}).get(key, {}).get("amount", 0), key) != 0
           for key in ("dry mass", "wet mass", "water in wet mass")):
        raise ValueError("Equipment with an explicit fixed output mass needs a separate composition model.")
    revised = dict(dataset, exchanges=list(exchanges))
    audit, changed = [], set()
    tol = policy.config["balance_relative_tolerance"]
    for group in rule["materials"]:
        group_start = len(audit)
        requested = policy.reduction if group.get("reduction_2050") is None else group["reduction_2050"]
        factor = 1 - min(requested, group["maximum_reduction"]) * policy.ramp(year)
        if factor == 1:
            continue
        flows, totals = {}, {}
        for role in ("inputs", "manufacturing_scrap", "end_of_life", "processing"):
            flows[role] = []
            for spec in group.get(role, []):
                matches = _matched(exchanges, spec, role)
                total = sum(abs(float(e["amount"])) for _, e in matches)
                if reference_totals is not None:
                    key = _reference_key(dataset, role, spec)
                    if key not in reference_totals or not math.isclose(total, reference_totals[key], rel_tol=tol, abs_tol=1e-9):
                        raise ValueError(f"Reviewed recipe quantity changed from the local source reference: {spec['product']}")
                flows[role].extend(matches)
            totals[role] = sum(abs(float(e["amount"])) for _, e in flows[role])
        retained = totals["inputs"] - totals["manufacturing_scrap"]
        if retained <= 0 or not math.isclose(retained, totals["end_of_life"], rel_tol=tol, abs_tol=1e-9):
            raise ValueError(f"Material balance does not close for {group['name']}: input - manufacturing scrap != embedded end-of-life")
        for role, matches in flows.items():
            for index, before in matches:
                if index in changed:
                    raise ValueError("Overlapping material-efficiency exchange groups.")
                changed.add(index)
                after = _scale_exchange(before, factor)
                revised["exchanges"][index] = after
                audit.append(dict(rule=rule["name"], material=group["name"], activity=dataset["name"],
                    location=dataset["location"], product=dataset["reference product"], exchange_index=index,
                    input_product=_product(before), role=role, status="changed", factor=factor,
                    amount_before=before["amount"], amount_after=after["amount"],
                    requested_reduction=requested, requested_default_reduction=policy.reduction, applied_reduction=1-factor,
                    material_input_before=totals["inputs"], material_input_after=totals["inputs"]*factor,
                    manufacturing_scrap_before=totals["manufacturing_scrap"], manufacturing_scrap_after=totals["manufacturing_scrap"]*factor,
                    retained_before=retained, retained_after=retained*factor,
                    end_of_life_before=totals["end_of_life"], end_of_life_after=totals["end_of_life"]*factor,
                    material_balance_residual_after=0., direct_carbon_change_kg=0., direct_water_change_kg=0.))
        # Verify realized amounts, not just the expected multiplicative formula.
        after_total = lambda role: sum(abs(float(revised["exchanges"][i]["amount"])) for i, _ in flows[role])
        if not math.isclose(after_total("inputs") - after_total("manufacturing_scrap"), after_total("end_of_life"), rel_tol=tol, abs_tol=1e-9):
            raise ValueError("Adapted material balance failed.")
        for row in audit[group_start:]:
            row.update(material_input_after=after_total("inputs"),
                       manufacturing_scrap_after=after_total("manufacturing_scrap"),
                       retained_after=after_total("inputs")-after_total("manufacturing_scrap"),
                       end_of_life_after=after_total("end_of_life"),
                       material_balance_residual_after=after_total("inputs")-after_total("manufacturing_scrap")-after_total("end_of_life"))
    # Everything outside the explicit material/processing ledger, including all
    # biosphere, water, energy and production exchanges, is identical by design.
    if any(revised["exchanges"][i] != e for i, e in enumerate(exchanges) if i not in changed):
        raise ValueError("An unselected flow changed, including a protected carbon/water/energy flow.")
    if not changed:
        return dataset, []
    revised[MARKER] = dict(signature=signature, exchanges_sha256=_hash(revised["exchanges"]),
                           reference_sha256=_hash(reference_totals) if reference_totals is not None else None, audit=audit)
    return revised, audit


def apply_material_efficiency(builder, *, policy, report_dir=ROOT / "export/material_efficiency",
                              stage="export", load_database_func=None, dump_database_func=None, verbose=True,
                              reference_database=None):
    """Publish edits only after every scenario and physical ledger has passed."""
    from lca_transience.cases.por import por_supplier_linking as linking
    policy.verify_sources()
    if not isinstance(getattr(builder, "scenarios", None), list) or not builder.scenarios:
        raise ValueError("Expected an updated premise builder with scenarios.")
    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    reference = (capture_local_reference(builder, policy, reference_database=reference_database)
                 if reference_database is not None or not hasattr(builder, "_material_efficiency_reference")
                 else builder._material_efficiency_reference)
    reference_hash = _hash(reference)
    # Licensed quantities stay in the ignored local audit directory, not YAML,
    # tests, documentation, or package-level scenario summaries.
    reference_path = directory / f"local_reference_{reference_hash}.json"
    reference_path.write_text(json.dumps(dict(schema_version=1, local_licensed_data=True,
        configuration_sha256=policy.source_sha256, totals=reference), indent=2, allow_nan=False), encoding="utf-8")
    registry_present = hasattr(builder, "_validation_reports")
    registry = getattr(builder, "_validation_reports", None)
    saved = dict(registry) if isinstance(registry, dict) else None
    pending, reports = [], []
    try:
        for scene in builder.scenarios:
            if scene.get(MARKER) and scene[MARKER]["signature"] != policy.signature(scene["year"]):
                raise ValueError("Material-efficiency policy changed on an adapted scenario; rebuild.")
            planner = lambda ds: plan_activity(ds, policy, scene["year"], reference_totals=reference)
            if linking._has_inventory_store(scene):
                working, audit, storage = stage_native_inventory(builder, scene, directory,
                    eligible=lambda meta: _rule(meta, policy) is not None, planner=planner,
                    transformation="repo_material_efficiency", prefix="material_efficiency")
            else:
                working, audit, storage = stage_legacy_inventory(scene, lambda _: planner, load_database_func, dump_database_func)
            pending.append((scene, working, audit, storage))
        policy.verify_sources()
        for scene, working, audit, storage in pending:
            path = directory / f"{stage}_{scene['year']}_{uuid4().hex}.csv"
            fields = list(audit[0]) if audit else ["rule", "activity", "status", "factor"]
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(audit)
            present = {row["rule"] for row in audit}
            report = dict(measure="Material-efficient equipment design", model=scene.get("model"),
                pathway=scene.get("pathway"), year=scene["year"], stage=stage,
                external_scenarios=[e.get("scenario") for e in scene.get("external scenarios", ())],
                requested_reduction=policy.reduction, ramp=policy.ramp(scene["year"]),
                changed_exchanges=sum(r["status"] == "changed" for r in audit),
                already_applied=sum(r["status"] == "already_applied" for r in audit),
                changed_activities=len({(r["activity"], r["location"]) for r in audit if r["status"] == "changed"}),
                applied_rules=sorted(present),
                unmodified_rules=[r["name"] for r in policy.config["rules"] if r["name"] not in present],
                balance_scope="Reviewed dry carbon-free material, manufacturing loss and embedded end-of-life ledger. All other direct exchanges unchanged; no assertion of whole-database elemental closure.",
                inventory_storage=storage, source_sha256=policy.source_sha256,
                local_reference_sha256=reference_hash, local_reference_path=str(reference_path.resolve()),
                signature=policy.signature(scene["year"]), report_path=str(path.resolve()))
            path.with_suffix(".json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
            working[MARKER] = report
            reports.append(report)
        for scene, working, _, _ in pending:
            scene.clear()
            scene.update(working)
        builder._material_efficiency_reference = reference
    except BaseException:
        if saved is not None:
            registry.clear()
            registry.update(saved)
            builder._validation_reports = registry
        elif registry_present:
            builder._validation_reports = registry
        elif not registry_present and hasattr(builder, "_validation_reports"):
            del builder._validation_reports
        raise
    if verbose:
        print(f"Material efficiency: {sum(r['changed_exchanges'] for r in reports)} exchanges changed; reports: {directory}", flush=True)
    return reports


def attach_material_efficiency(builder, policy, **options):
    """Attach after native updates/linking, before export; no baseline attachment."""
    if getattr(builder, "_material_efficiency_attached", False):
        raise ValueError("Material efficiency is already attached.")
    builder._material_efficiency_reference = capture_local_reference(builder, policy)
    original = builder.update
    @wraps(original)
    def update(*args, **kwargs):
        policy.verify_sources()
        result = original(*args, **kwargs)
        builder.material_efficiency_reports = apply_material_efficiency(builder, policy=policy, **options)
        return result
    builder.update = update
    builder._material_efficiency_attached = True
    def guard(function):
        @wraps(function)
        def export(*args, **kwargs):
            verify_material_efficiency_reports(builder, policy, verify_inventory=True)
            return function(*args, **kwargs)
        return export
    for name in ("write_db_to_brightway", "write_db_to_matrices"):
        if callable(getattr(builder, name, None)):
            setattr(builder, name, guard(getattr(builder, name)))


def verify_material_efficiency_reports(builder, policy, *, verify_inventory=False):
    policy.verify_sources()
    for scene in builder.scenarios:
        receipt = scene.get(MARKER)
        if not receipt or receipt["signature"] != policy.signature(scene["year"]):
            raise ValueError("Material-efficiency preflight did not run; call update before export.")
        if not verify_inventory:
            continue
        from lca_transience.cases.por import por_supplier_linking as linking
        if linking._has_inventory_store(scene):
            from lca_transience.integration.premise_compat import iter_activity_metadata, open_inventory_store
            store = open_inventory_store(scene, linking._inventory_store_api())
            candidates = [store.activity(aid).to_dict() for aid, meta in iter_activity_metadata(store)
                          if _rule(meta, policy) is not None]
        else:
            database = scene.get("database")
            if database is None:
                from premise.utils import load_database
                database = load_database(scenario=dict(scene), original_database=[], delete=False,
                                         load_metadata=False, warning=False)["database"]
            candidates = [ds for ds in database if _rule(ds, policy) is not None]
        present = set()
        for ds in candidates:
            revised, audit = plan_activity(ds, policy, scene["year"], reference_totals=builder._material_efficiency_reference)
            if revised is not ds:
                raise ValueError("Material-efficiency receipt missing from an adapted activity; rebuild.")
            present.update(row["rule"] for row in audit)
        if present != set(receipt["applied_rules"]):
            raise ValueError("Material-efficiency activity coverage changed after update; rebuild.")


def attach_material_efficiency_package_provenance(package, policy):
    """Put the policy receipt in the archive using the existing package builder."""
    if getattr(package, "_material_efficiency_provenance_attached", False):
        raise ValueError("Material-efficiency package provenance is already attached.")
    original = package._build_datapackage
    @wraps(original)
    def build(*args, **kwargs):
        verify_material_efficiency_reports(package.datapackage, policy)
        path = Path.cwd() / "pathways_temp/material_efficiency.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(schema_version=1, scenario_reports=package.datapackage.material_efficiency_reports), indent=2, allow_nan=False), encoding="utf-8")
        return original(*args, **kwargs)
    package._build_datapackage = build
    package._material_efficiency_provenance_attached = True
