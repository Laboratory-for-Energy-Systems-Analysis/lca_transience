"""Shared transactional inventory staging for optional, reviewed CE adapters."""
from uuid import uuid4


def stage_native_inventory(builder, scenario, directory, *, eligible, planner, transformation, prefix,
                           source=None, records=None):
    from lca_transience.cases.por import por_supplier_linking as linking
    from lca_transience.integration.premise_compat import iter_activity_metadata, open_inventory_store

    api = linking._inventory_store_api()
    source = open_inventory_store(scenario, api) if source is None else source
    if source is None or not all(callable(getattr(source, x, None)) for x in
                                 ("iter_activity_ids", "activity", "fork", "transaction", "checkpoint")):
        raise ValueError("Unsupported adapted scenario inventory store.")
    changes, originals, audit = [], {}, []
    records = list(iter_activity_metadata(source)) if records is None else records
    for activity_id, meta in records:
        if not eligible(meta):
            continue
        original = source.activity(activity_id).to_dict()
        revised, rows = planner(original)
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
        raise ValueError("Cannot refresh the adapted scenario's inventory certificate.")
    staged = source.fork(scenario_identity=source.scenario_identity)
    linking._patch_linked_exchanges(staged, changes, originals)
    # Some adapters also retain a physical ledger/idempotency receipt on the
    # activity. Exchange-only patching must not drop that metadata on reopen.
    with staged.transaction(transformation + ":metadata") as transaction:
        for activity_id, revised in changes:
            fields = {key: value for key, value in revised.items() if key != "exchanges"
                      and (key not in originals[activity_id] or value != originals[activity_id][key])}
            if fields:
                transaction.patch_activity(activity_id, fields)
    for key in ("database", "database filepath", "database metadata filepath",
                "_inventory_checkpoint", "_inventory_export_handoff", "_inventory_working_copy"):
        working.pop(key, None)
    working["_inventory_store"] = staged
    ids = [aid for aid, _ in changes]
    if validation:
        intent = validation.ValidationIntent(transformation=transformation, targeted=True,
                                            affected_activity_ids=frozenset(ids), expected_match_count=len(ids),
                                            baseline_fingerprints=fingerprints, baseline_cycles=cycles)
        if cycles and hasattr(validation, "InventoryGraphValidator"):
            # Targeted validation sees an induced subgraph, whose existing cycle
            # signatures can differ from the full inventory's baseline SCCs.
            target_intent = validation.ValidationIntent(transformation=transformation, targeted=True,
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
        destination = directory / "inventory_stores" / f"{prefix}_{uuid4().hex}.inventory-store"
        destination.parent.mkdir(parents=True, exist_ok=True)
        checkpoint = staged.checkpoint(destination)
        if checkpoint is None:
            raise ValueError("Adapted inventory checkpoint was not saved.")
        working["_inventory_checkpoint"] = checkpoint
    if scenario.get("mapping"):
        hydrate, compact = getattr(api, "_hydrate_scenario_mapping", None), getattr(api, "_compact_scenario_mapping", None)
        activities = getattr(getattr(staged, "_state", None), "activities", None)
        if not callable(hydrate) or activities is None or (persisted and not callable(compact)):
            raise ValueError("Cannot rebind the adapted scenario mapping.")
        mapping = hydrate(scenario["mapping"], activities)
        working["mapping"] = compact(mapping, staged, checkpoint) if persisted else mapping
    if persisted:
        working.pop("_inventory_store", None)
    return working, audit, "inventory_checkpoint" if persisted else "inventory_store"


def stage_legacy_inventory(scenario, planner_factory, loader=None, dumper=None):
    working = dict(scenario)
    if working.get("database") is None:
        if not working.get("database filepath"):
            raise ValueError("Updated adapted inventory is missing; reference fallback is forbidden.")
        if loader is None:
            from premise.utils import load_database as loader
        working = loader(scenario=working, original_database=[], delete=False, load_metadata=False, warning=False)
    database, audit, changed = [], [], False
    planner = planner_factory(working["database"])
    for dataset in working["database"]:
        revised, rows = planner(dataset)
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
                raise ValueError("Adapted inventory was not saved to a new cache.")
    else:
        working = dict(scenario)
    return working, audit, "legacy_cache" if scenario.get("database") is None else "legacy_list"
