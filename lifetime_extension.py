"""Optional, conservative service-life sensitivity for reviewed asset uses."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from decimal import Decimal
from functools import wraps
import hashlib
import json
import math
from pathlib import Path
import re
from uuid import uuid4

import yaml

from metals_scenario_policy import _scale_exchange

ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "configuration_file" / "lifetime_extension.yaml"
MARKER = "lifetime extension"
VERSION = 1


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@dataclass(frozen=True)
class LifetimePolicy:
    change: float
    start: int
    target: int
    minimum: float
    maximum: float
    relationships: tuple
    assets: dict
    paths: dict
    hashes: dict

    @property
    def case_suffix(self):
        percent = format(Decimal(str(abs(self.change))) * 100, "f")
        if "." in percent:
            percent = percent.rstrip("0").rstrip(".")
        percent = percent.replace(".", "p")
        return f"_lifetime_{'plus' if self.change >= 0 else 'minus'}{percent}pct_{self.target}"

    def ramp(self, year):
        year = float(year)
        if not math.isfinite(year):
            raise ValueError("Lifetime scenario year must be finite.")
        return min(1.0, max(0.0, (year - self.start) / (self.target - self.start)))

    def verify_sources(self):
        if any(_sha(self.paths[key]) != digest for key, digest in self.hashes.items()):
            raise ValueError("Lifetime policy or TRAILS extract changed; rebuild the scenarios.")

    def signature(self, year):
        payload = {"version": VERSION, "change": self.change, "year": year, "hashes": self.hashes}
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def load_lifetime_policy(change, *, config_path=DEFAULT_CONFIG):
    """Load an opt-in relative lifetime change attained in 2050 by default."""
    if isinstance(change, bool):
        raise ValueError("Lifetime change must be a finite fraction greater than -1.")
    change = float(change)
    if not math.isfinite(change) or change <= -1:
        raise ValueError("Lifetime change must be a finite fraction greater than -1.")
    config_path = Path(config_path).resolve()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if config.get("version") != VERSION:
        raise ValueError("Unsupported lifetime policy version.")
    start, target = config["schedule"]["start_year"], config["schedule"]["target_year"]
    if type(start) is not int or type(target) is not int or target <= start:
        raise ValueError("Lifetime target year must be later than its start year.")
    bounds = config["eligible_lifetime_years"]
    minimum, maximum = float(bounds["minimum"]), float(bounds["maximum"])
    if not math.isfinite(minimum) or not math.isfinite(maximum) or not 0 < minimum <= maximum:
        raise ValueError("Invalid eligible lifetime bounds.")
    rules = config["relationships"]
    names = set()
    for rule in rules:
        if rule["name"] in names or not 0 <= float(rule["max_change"]) < 1:
            raise ValueError("Lifetime relationship names must be unique and caps in [0, 1).")
        names.add(rule["name"])
        for field in ("consumer_pattern", "product_pattern"):
            re.compile(rule[field], re.IGNORECASE)
        if not all(rule.get(field) for field in ("class", "consumer_unit", "input_unit")):
            raise ValueError("Lifetime relationships require class and unit constraints.")
    if not rules:
        raise ValueError("At least one reviewed lifetime relationship is required.")
    source = Path(config["source"])
    if not source.is_absolute():
        source = ROOT / source
    source = source.resolve()
    assets = {}
    with source.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            product, name = row["reference product"], row["name"]
            life = float(row["lifetime"])
            if not name or not product or not math.isfinite(life) or life <= 0:
                raise ValueError(f"Invalid TRAILS asset: {name!r}, {product!r}.")
            assets.setdefault(product, []).append((name, life))
    if not assets:
        raise ValueError("The TRAILS asset extract is empty.")
    paths = {"config": config_path, "source": source}
    return LifetimePolicy(change, start, target, minimum, maximum, tuple(rules), assets,
                          paths, {key: _sha(path) for key, path in paths.items()})


def _consumer_rules(dataset, policy):
    name = dataset.get("name", "")
    return [r for r in policy.relationships if dataset.get("unit") == r["consumer_unit"]
            and re.search(r["consumer_pattern"], name, re.IGNORECASE)]


def _asset_lifetime(exchange, policy, market_checker):
    product = exchange.get("product", exchange.get("reference product"))
    candidates = policy.assets.get(product, ())
    exact = [life for name, life in candidates if name == exchange.get("name")]
    if exact:
        lives = set(exact)
    elif exchange.get("name", "").lower() in (f"market for {product}".lower(),
                                               f"market group for {product}".lower(),
                                               f"market for {product}, direct drive".lower()
                                               if product.lower().startswith(("wind turbine,", "wind power plant,"))
                                               else ""):
        lives = {life for _, life in candidates}
        if market_checker is None or not market_checker(exchange):
            return None, "market_suppliers_not_reviewed"
    else:
        return None, "supplier_not_reviewed"
    if not lives:
        return None, "asset_not_in_trails"
    if len(lives) != 1:
        return None, "ambiguous_trails_lifetime"
    life = next(iter(lives))
    if not policy.minimum <= life <= policy.maximum:
        return None, "lifetime_outside_eligible_range"
    return life, None


def plan_activity(dataset, policy, year, *, market_checker=None):
    """Plan changes without modifying the input; report reviewed skips explicitly."""
    rules = _consumer_rules(dataset, policy)
    if not rules or not policy.ramp(year) or not policy.change:
        return dataset, []
    signature = policy.signature(year)
    exchanges = dataset.get("exchanges", ())
    updated = None
    audit = []
    for index, exchange in enumerate(exchanges):
        if exchange.get("type") != "technosphere":
            continue
        product = exchange.get("product", exchange.get("reference product")) or ""
        matched = [r for r in rules if re.search(r["product_pattern"], product, re.IGNORECASE)]
        if not matched:
            continue
        if len(matched) != 1:
            raise ValueError(f"Ambiguous lifetime relationship: {dataset.get('name')}, {product}")
        rule = matched[0]
        row = dict(activity=dataset.get("name"), reference_product=dataset.get("reference product"),
                   activity_unit=dataset.get("unit"), activity_location=dataset.get("location"),
                   activity_code=dataset.get("code"), exchange_index=index,
                   input_name=exchange.get("name"), input_product=product,
                   input_location=exchange.get("location"), input_unit=exchange.get("unit"),
                   relationship=rule["name"], asset_class=rule["class"])
        if exchange.get("unit") != rule["input_unit"]:
            audit.append(dict(row, status="skipped", reason="input_unit_not_reviewed"))
            continue
        life, reason = _asset_lifetime(exchange, policy, market_checker)
        if reason:
            audit.append(dict(row, status="skipped", reason=reason))
            continue
        cap = float(rule["max_change"])
        target_change = max(-cap, min(cap, policy.change))
        applied_change = target_change * policy.ramp(year)
        factor = 1 / (1 + applied_change)
        before = float(exchange["amount"])
        if not math.isfinite(before) or before <= 0:
            raise ValueError(f"Invalid lifetime-sensitive exchange amount: {row}")
        marker = exchange.get(MARKER)
        if marker:
            if marker.get("signature") != signature or not math.isclose(before, marker["amount_after"], rel_tol=1e-12):
                raise ValueError("Previously adapted lifetime exchange differs; rebuild the scenario.")
            before = marker["amount_before"]
            status = "already_applied"
        else:
            revised = _scale_exchange(exchange, factor)
            revised[MARKER] = dict(signature=signature, amount_before=before, amount_after=revised["amount"])
            if updated is None:
                updated = list(exchanges)
            updated[index] = revised
            status = "changed"
        audit.append(dict(row, status=status, reason="reviewed service-life sensitivity",
                          trails_lifetime_years=life, lifetime_change=applied_change,
                          lifetime_after_years=life * (1 + applied_change), cap=cap,
                          factor=factor, amount_before=before, amount_after=before * factor))
    return ({**dataset, "exchanges": updated} if updated is not None else dataset), audit


def _market_checker(identities, getter, policy):
    """Verify every actual same-product supplier against the TRAILS extract."""
    by_key, by_address, cache = {}, {}, {}
    for identity in identities:
        key = (identity.get("name"), identity.get("reference product"), identity.get("unit"), identity.get("location"))
        by_key.setdefault(key, []).append(identity)
        if identity.get("database") is not None and identity.get("code") is not None:
            by_address.setdefault((identity["database"], identity["code"]), []).append(identity)

    def resolve(exchange):
        key = (exchange.get("name"), exchange.get("product", exchange.get("reference product")),
               exchange.get("unit"), exchange.get("location"))
        candidates = by_key.get(key, [])
        address = exchange.get("input")
        if address:
            addressed = by_address.get(tuple(address), [])
            if len(addressed) != 1 or addressed[0] not in candidates:
                return None
            return addressed[0]
        return candidates[0] if len(candidates) == 1 else None

    def check(exchange, visiting=()):
        key = (exchange.get("name"), exchange.get("product", exchange.get("reference product")),
               exchange.get("unit"), exchange.get("location"), tuple(exchange.get("input") or ()))
        if key in visiting:
            return False
        if key in cache:
            return cache[key]
        identity = resolve(exchange)
        if identity is None:
            return False
        product = key[1]
        market = getter(identity)
        suppliers = [e for e in market.get("exchanges", ()) if e.get("type") == "technosphere"
                     and e.get("product", e.get("reference product")) == product]
        known_lives = {life for _, life in policy.assets.get(product, ())}
        accepted = len(known_lives) == 1
        total = 0.0
        for supplier in suppliers:
            amount = float(supplier.get("amount", 0))
            if not math.isfinite(amount) or amount < 0:
                accepted = False
                break
            if amount == 0:
                continue
            total += amount
            if supplier.get("unit") != key[2]:
                accepted = False
                break
            provider = resolve(supplier)
            if provider is None:
                accepted = False
                break
            name = provider.get("name", "")
            if name.startswith(("market for ", "market group for ")):
                accepted = check(supplier, (*visiting, key))
            else:
                accepted = any(n == name and life in known_lives for n, life in policy.assets.get(product, ()))
            if not accepted:
                break
        cache[key] = accepted and math.isclose(total, 1.0, rel_tol=1e-5, abs_tol=1e-8)
        return cache[key]

    return check


def _stage_native(builder, scenario, policy, directory):
    import por_supplier_linking as linking
    from premise_compat import iter_activity_metadata, open_inventory_store

    api = linking._inventory_store_api()
    source = open_inventory_store(scenario, api)
    if source is None or not all(callable(getattr(source, x, None)) for x in
                                 ("iter_activity_ids", "activity", "fork", "transaction", "checkpoint")):
        raise ValueError("Unsupported lifetime scenario inventory store.")
    changes, originals, audit = [], {}, []
    records = list(iter_activity_metadata(source))
    ids = {id(meta): activity_id for activity_id, meta in records}
    checker = _market_checker([meta for _, meta in records], lambda meta: source.activity(ids[id(meta)]).to_dict(), policy)
    for activity_id, meta in records:
        if not _consumer_rules(meta, policy):
            continue
        original = source.activity(activity_id).to_dict()
        revised, rows = plan_activity(original, policy, scenario["year"], market_checker=checker)
        audit.extend(rows)
        if revised is not original:
            changes.append((activity_id, revised))
            originals[activity_id] = original
    working = dict(scenario)
    if not changes:
        return working, audit, "unchanged_store"
    certify = getattr(builder, "_certify_scenario_store", None)
    validation = linking._inventory_validation_api() if callable(certify) else None
    if validation:
        fingerprints, cycles = validation.inventory_baseline_snapshot(source)
    elif scenario.get("_validation_report") is not None:
        raise ValueError("Cannot refresh the lifetime scenario's inventory certificate.")
    staged = source.fork(scenario_identity=source.scenario_identity)
    linking._patch_linked_exchanges(staged, changes, originals)
    for key in ("database", "database filepath", "database metadata filepath",
                "_inventory_checkpoint", "_inventory_export_handoff", "_inventory_working_copy"):
        working.pop(key, None)
    working["_inventory_store"] = staged
    ids = [aid for aid, _ in changes]
    if validation:
        intent = validation.ValidationIntent(transformation="repo_lifetime_extension", targeted=True,
                                            affected_activity_ids=frozenset(ids), expected_match_count=len(ids),
                                            baseline_fingerprints=fingerprints, baseline_cycles=cycles)
        if cycles and hasattr(validation, "InventoryGraphValidator"):
            # Targeted validation sees an induced subgraph, whose existing cycle
            # signatures can differ from the full inventory's baseline SCCs.
            target_intent = validation.ValidationIntent(transformation="repo_lifetime_extension", targeted=True,
                                                        affected_activity_ids=frozenset(ids),
                                                        expected_match_count=len(ids))
            baseline = validation.InventoryGraphValidator(
                source, intent=target_intent, version=str(getattr(builder, "version", "unknown")),
                system_model=str(getattr(builder, "system_model", "cutoff")), suppressions=(),
            ).validate()
            target_cycles = {frozenset(tuple(key) for key in issue.actual) for issue in baseline.issues
                             if issue.rule_id == "GRAPH.NEW_FORBIDDEN_CYCLE"}
            if target_cycles:
                from dataclasses import replace
                intent = replace(intent, baseline_cycles=frozenset(set(cycles) | target_cycles))
        linking._certify_linked_store(builder, working, staged, validation, intent, ids,
                                      [originals[aid] for aid in ids], {})
    persisted = scenario.get("_inventory_checkpoint") is not None
    checkpoint = None
    if persisted:
        if callable(getattr(api, "_scenario_delta_base_storage", None)):
            staged._scenario_cache_compatibility = True
        destination = directory / "inventory_stores" / f"lifetime_{uuid4().hex}.inventory-store"
        destination.parent.mkdir(parents=True, exist_ok=True)
        checkpoint = staged.checkpoint(destination)
        if checkpoint is None:
            raise ValueError("Lifetime inventory checkpoint was not saved.")
        working["_inventory_checkpoint"] = checkpoint
    if scenario.get("mapping"):
        hydrate, compact = getattr(api, "_hydrate_scenario_mapping", None), getattr(api, "_compact_scenario_mapping", None)
        activities = getattr(getattr(staged, "_state", None), "activities", None)
        if not callable(hydrate) or activities is None or (persisted and not callable(compact)):
            raise ValueError("Cannot rebind the lifetime-adjusted scenario mapping.")
        mapping = hydrate(scenario["mapping"], activities)
        working["mapping"] = compact(mapping, staged, checkpoint) if persisted else mapping
    if persisted:
        working.pop("_inventory_store", None)
    return working, audit, "inventory_checkpoint" if persisted else "inventory_store"


def _stage_legacy(scenario, policy, loader, dumper):
    working = dict(scenario)
    if working.get("database") is None:
        if not working.get("database filepath"):
            raise ValueError("Updated lifetime inventory is missing; reference fallback is forbidden.")
        if loader is None:
            from premise.utils import load_database as loader
        working = loader(scenario=working, original_database=[], delete=False, load_metadata=False, warning=False)
    database, audit, changed = [], [], False
    checker = _market_checker(working["database"], lambda identity: identity, policy)
    for dataset in working["database"]:
        revised, rows = plan_activity(dataset, policy, scenario["year"], market_checker=checker)
        database.append(revised)
        audit.extend(rows)
        changed |= revised is not dataset
    if changed:
        working["database"] = database
        if scenario.get("database") is None:
            if dumper is None:
                from premise.utils import dump_database as dumper
            old_path = working.pop("database filepath", None)
            dumper(working)
            if working.get("database") is not None or not working.get("database filepath") or working["database filepath"] == old_path:
                raise ValueError("Lifetime inventory was not saved to a new cache.")
    else:
        working = dict(scenario)
    return working, audit, "legacy_cache" if scenario.get("database") is None else "legacy_list"


def apply_lifetime_extension(builder, *, policy, report_dir=ROOT / "export" / "lifetime_extension",
                             stage="export", load_database_func=None, dump_database_func=None, verbose=True):
    """Stage all scenario changes and publish only after all plans and reports succeed."""
    import por_supplier_linking as linking

    policy.verify_sources()
    if not isinstance(getattr(builder, "scenarios", None), list) or not builder.scenarios:
        raise ValueError("Expected a premise builder with a nonempty scenarios list.")
    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    registry_present = hasattr(builder, "_validation_reports")
    registry = getattr(builder, "_validation_reports", None)
    previous = dict(registry) if isinstance(registry, dict) else None
    pending = []
    try:
        for scene in builder.scenarios:
            existing = scene.get(MARKER)
            if existing and existing.get("signature") != policy.signature(scene["year"]):
                raise ValueError("Lifetime policy changed on an adapted scenario; rebuild it.")
            if not policy.change or not policy.ramp(scene["year"]):
                if not linking._has_inventory_store(scene) and scene.get("database") is None and not scene.get("database filepath"):
                    raise ValueError("Updated lifetime inventory is missing; reference fallback is forbidden.")
                working, audit, storage = dict(scene), [], "unchanged"
            elif linking._has_inventory_store(scene):
                working, audit, storage = _stage_native(builder, scene, policy, directory)
            else:
                working, audit, storage = _stage_legacy(scene, policy, load_database_func, dump_database_func)
            pending.append((scene, working, audit, storage))
        policy.verify_sources()
        reports = []
        fields = ["activity", "reference_product", "activity_unit", "activity_location", "activity_code",
                  "exchange_index", "input_name", "input_product", "input_location", "input_unit",
                  "relationship", "asset_class", "status", "reason", "trails_lifetime_years",
                  "lifetime_change", "lifetime_after_years", "cap", "factor", "amount_before", "amount_after"]
        for scene, working, audit, storage in pending:
            label = f"{stage}_{scene.get('model')}_{scene['year']}_{uuid4().hex}"
            label = re.sub(r"[^A-Za-z0-9_.-]", "-", label)
            csv_path = directory / f"{label}.csv"
            with csv_path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(audit)
            report = dict(measure="Product lifetime extension", model=scene.get("model"),
                          pathway=scene.get("pathway"), year=scene["year"],
                          external_scenarios=[e.get("scenario") for e in scene.get("external scenarios", ())],
                          stage=stage, requested_change=policy.change, start_year=policy.start,
                          target_year=policy.target, ramp=policy.ramp(scene["year"]),
                          changed_exchanges=sum(r["status"] == "changed" for r in audit),
                          changed_activities=len({(r["activity"], r["reference_product"], r["activity_location"],
                                                   r["activity_code"]) for r in audit if r["status"] == "changed"}),
                          already_applied=sum(r["status"] == "already_applied" for r in audit),
                          skipped_exchanges=sum(r["status"] == "skipped" for r in audit),
                          reviewed_relationships=[r["name"] for r in policy.relationships],
                          inventory_storage=storage, source_sha256=policy.hashes,
                          signature=policy.signature(scene["year"]), report_path=str(csv_path.resolve()))
            csv_path.with_suffix(".json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
            working[MARKER] = report
            reports.append(report)
        for scene, working, _, _ in pending:
            scene.clear()
            scene.update(working)
    except BaseException:
        if previous is not None:
            registry.clear()
            registry.update(previous)
            builder._validation_reports = registry
        elif registry_present:
            builder._validation_reports = registry
        elif hasattr(builder, "_validation_reports"):
            del builder._validation_reports
        raise
    if verbose:
        print(f"Lifetime extension: {sum(r['changed_exchanges'] for r in reports)} exchanges changed; reports: {directory}", flush=True)
    return reports


def attach_lifetime_extension(builder, policy, **options):
    """Apply after native updates and previously attached post-update adapters."""
    if getattr(builder, "_lifetime_extension_attached", False):
        raise ValueError("Lifetime extension is already attached to this builder.")
    original = builder.update

    @wraps(original)
    def update(*args, **kwargs):
        policy.verify_sources()
        result = original(*args, **kwargs)
        builder.lifetime_extension_reports = apply_lifetime_extension(builder, policy=policy, **options)
        return result

    builder.update = update
    builder._lifetime_extension_attached = True
    for name in ("write_db_to_brightway", "write_db_to_matrices"):
        original_export = getattr(builder, name, None)
        if callable(original_export):
            def guard(function):
                @wraps(function)
                def export(*args, **kwargs):
                    policy.verify_sources()
                    for scene in builder.scenarios:
                        receipt = scene.get(MARKER)
                        if not receipt or receipt.get("signature") != policy.signature(scene["year"]):
                            raise ValueError("Lifetime preflight did not run for this scenario; call update() before export.")
                    return function(*args, **kwargs)
                return export
            setattr(builder, name, guard(original_export))
