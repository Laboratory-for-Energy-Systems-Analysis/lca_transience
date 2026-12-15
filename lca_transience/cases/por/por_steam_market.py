"""Opt-in inventory-basis PoR steam quantities and exact buyer linking.

The private, checksummed sidecar is the single buyer/producer list. This module
contains no inventory names or quantities specific to an inventory version.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import math
import re

import pandas as pd
import yaml


MERGED_HEAT = ("market for heat, district or industrial", "heat, district or industrial", "megajoule", "EUR")
PRODUCTS = {"pyrolysis oil, hydrogenated (por)": "pyl_oil", "electricity, co-product (por)": "electricity",
            "syngas, CO component (por)": "syngas_CO", "syngas, H2 component (por)": "syngas_H2",
            "styrene": "styrene_monomer", "toluene, liquid": "toluene", "ethyl benzene": "ethylbenzene",
            "purified terephthalic acid": "PTA"}


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def key(record):
    return (record.get("name", record.get("activity")),
            record.get("reference product", record.get("reference_product", record.get("product"))),
            record.get("unit"), record.get("location"))


def recipe_binding(recipe):
    crackers = {
        "CRK_naphtha_default": ("naphtha_steam_cracker_default_default", 1),
        "CRK_naphtha_retrofit_m1": ("retrofit_naphtha_cracker", 1),
        "CRK_naphtha_retrofit_m2": ("retrofit_naphtha_cracker", 2),
        "CRK_gasoil_retrofit": ("retrofit_gasoil_cracker", 1),
    }
    if recipe in crackers:
        return crackers[recipe]
    match = re.fullmatch(r"BIO_m([14])", recipe)
    if match:
        return "gasification_of_biomass_pyro_EF", int(match[1])
    match = re.fullmatch(r"(MTO|MTA|CRHFO)_m([12])", recipe)
    if match:
        return ({"MTO": "MTO_with_loop", "MTA": "retrofit_MTA_with_loop",
                 "CRHFO": "gasification_of_cracker_HFO"}[match[1]], int(match[2]))
    match = re.fullmatch(r"(FB_[0-9]+[ab])(?:_m([12]))?", recipe)
    if match:
        return "gasification_of_plastic_waste_" + match[1], int(match[2] or 1)
    match = re.fullmatch(r"(pyrolysis_(?:[0-9]+(?:_[12])?|ETICS))(?:_m([12]))?", recipe)
    if match:
        return "plastic_waste_" + match[1], int(match[2] or 1)
    raise ValueError(f"Unreviewed steam recipe basis: {recipe}")


def inventory_blocks(path):
    """Read saved values only; never save or recalculate a source workbook."""
    from openpyxl import load_workbook
    workbook = load_workbook(path, read_only=True, data_only=True)
    blocks = []
    try:
        for sheet in workbook:
            block, header, exchanges = None, None, False
            for row in sheet.values:
                if row[0] == "Activity":
                    block = {"name": row[1], "exchanges": []}
                    blocks.append(block)
                    header, exchanges = None, False
                elif block is not None and row[0] == "Exchanges":
                    exchanges = True
                elif exchanges and row[0] == "name":
                    header = {str(v): i for i, v in enumerate(row) if v is not None}
                elif exchanges and header and row[0]:
                    block["exchanges"].append({k: row[i] for k, i in header.items()})
                elif block is not None and not exchanges and row[0] in ("location", "unit", "reference product"):
                    block[row[0]] = row[1]
    finally:
        workbook.close()
    return blocks


def outside_input_from_blocks(plan, blocks):
    """Preserve the one explicit, verified outside route, domestic or foreign."""
    candidates = [b for b in blocks if key(b) ==
                  (plan['outside_supplier']['name'], 'steam (por)', 'megajoule', 'NL')]
    if len(candidates) != 1:
        raise ValueError('Missing/duplicate outside steam supplier')
    feeds = [e for e in candidates[0]['exchanges'] if e.get('type') == 'technosphere']
    if len(feeds) != 1:
        raise ValueError('Outside steam supplier needs exactly one declared input')
    feed = feeds[0]
    if (feed.get('unit') != 'megajoule' or feed.get('amount') != 1
            or not all(key(feed)) or feed['name'] in
            (plan['market'], plan['outside_supplier']['name'])):
        raise ValueError('Invalid outside steam input, unit, amount or self-link')
    return dict(name=key(feed)[0], reference_product=key(feed)[1], unit=key(feed)[2],
                location=key(feed)[3], amount=feed['amount'])


def resolve_plan(sidecar, configuration, native_reference):
    """Resolve the supplied list without changing it; fail on ambiguous joins."""
    sidecar = Path(sidecar).resolve()
    raw = json.loads(sidecar.read_text())
    manifest_path = sidecar.parent / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if manifest["inventory_version"] != raw["inventory_version"]:
        raise ValueError("Steam sidecar inventory version differs from manifest")
    variant = manifest["variants"][raw["variant"]]
    workbook = sidecar.parent / variant["workbook_merged"]
    for path in (sidecar, workbook, Path(configuration)):
        if digest(path) != manifest["checksums"].get(path.name):
            raise ValueError(f"Steam input checksum mismatch: {path.name}")
    reference_path = Path(native_reference).resolve()
    reference = json.loads(reference_path.read_text())
    if not reference.get("original_recipe_equality_verified"):
        raise ValueError("Native steam amounts need verified original-recipe/year evidence")
    config = yaml.safe_load(Path(configuration).read_text())
    blocks = inventory_blocks(workbook)
    pathways = list(config["production pathways"].values())
    plan = deepcopy(raw)
    plan["outside_input"] = outside_input_from_blocks(plan, blocks)
    seen = set()
    for buyer in plan["buyers"]:
        identity = (buyer["activity"], buyer["reference_product"], buyer["location"])
        if identity in seen or identity[2] != "NL":
            raise ValueError(f"Duplicate or foreign steam buyer: {identity}")
        seen.add(identity)
        candidates = [b for b in blocks if (b["name"], b.get("reference product"), b.get("location")) == identity]
        if buyer["group"] == "native_allowlist":
            refs = [r for r in reference["buyers"] if (r["activity"], r["reference_product"], r["location"]) == identity]
            if len(refs) != 1:
                raise ValueError(f"Missing/duplicate native coefficient: {identity}")
            buyer.update(activity_unit=refs[0]["unit"], amount_per_unit=refs[0]["amount_per_unit"],
                         steam_input=dict(zip(("name", "reference_product", "unit", "location"), MERGED_HEAT)))
        elif buyer["group"] == "yaml_purification":
            markets = [m for m in config["markets"] if (m["name"], m["reference product"]) == identity[:2]]
            if len(markets) != 1:
                raise ValueError(f"Missing/duplicate purification buyer: {identity}")
            buyer["activity_unit"] = markets[0]["unit"]
            matches = [e for e in markets[0].get("add", []) if e["name"] == plan["placeholder"]["name"]]
            if len(matches) != 1 or matches[0]["amount"] != buyer["amount_per_unit"]:
                raise ValueError(f"Purification steam amount mismatch: {identity}")
            buyer["steam_input"]["location"] = "NL"
        else:
            if len(candidates) != 1:
                raise ValueError(f"Missing/duplicate workbook steam buyer: {identity}")
            block = candidates[0]
            buyer["activity_unit"] = block["unit"]
            matches = [e for e in block["exchanges"] if e.get("type") == "technosphere" and key(e) == key(buyer["steam_input"])]
            if len(matches) != 1 or not math.isclose(matches[0]["amount"], buyer["amount_per_unit"], rel_tol=1e-12, abs_tol=1e-15):
                raise ValueError(f"Steam purchase mismatch: {identity}")
        if buyer.get("recipe"):
            buyer["technology"], buyer["mode"] = recipe_binding(buyer["recipe"])
            buyer["volume_product"] = PRODUCTS.get(buyer["reference_product"], buyer["reference_product"])
        elif not buyer.get('itom_technology'):
            # This buyer has endogenous capture demand, not an ITOM output
            # pathway. Its coefficient is checked here; CCS computes demand
            # after the carbon-origin adapter, independently per CL year.
            ccs_path = sidecar.parent / f"ccs_flue_gas_{raw['variant']}.json"
            if not ccs_path.is_file() or digest(ccs_path) != manifest['checksums'].get(ccs_path.name):
                raise ValueError(f'Missing production mapping for steam buyer: {identity}')
            ccs = json.loads(ccs_path.read_text())
            capture = ccs['capture_activity']
            if (buyer['activity'],buyer['reference_product'],buyer['activity_unit'],buyer['location']) != key(capture) or buyer['amount_per_unit'] != ccs['capture_steam_MJ_per_kg']:
                raise ValueError('Dynamic capture steam buyer differs from CCS sidecar')
            buyer['dynamic_demand'] = 'flue_gas_ccs'
        else:
            buyer["technology"], buyer["mode"] = buyer["itom_technology"], 1
            matching = [p["production volume"]["variable"] for p in pathways
                        if (p["ecoinvent alias"]["name"], p["ecoinvent alias"]["reference product"]) == identity[:2]]
            if len(matching) == 1:
                buyer["volume_product"] = matching[0].split("|")[1]
            elif buyer["group"] == "native_allowlist":
                buyer["volume_product"] = PRODUCTS.get(buyer["reference_product"], buyer["reference_product"])
            else:
                raise ValueError(f"Ambiguous buyer output-volume mapping: {identity}")
        if buyer["activity_unit"] not in ("kilogram", "kilowatt hour"):
            raise ValueError(f"Unsupported buyer output unit: {identity}")
        if buyer["steam_input"]["unit"] == "kilogram":
            interfaces = [b for b in blocks if key(b) == key(buyer["steam_input"])]
            if len(interfaces) != 1:
                raise ValueError("Missing/duplicate kg steam interface")
            feeds = [e for e in interfaces[0]["exchanges"] if e.get("type") == "technosphere"]
            if len(feeds) != 1 or feeds[0]["name"] != plan["placeholder"]["name"] or feeds[0]["unit"] != "megajoule" or feeds[0]["amount"] != buyer["steam_input"]["MJ_per_kg"]:
                raise ValueError("kg steam interface differs from its declared conversion")
    variables = set()
    for producer in plan["own_producers"]:
        producer["technology"], producer["mode"] = recipe_binding(producer["recipe"])
        if producer["technology"] == "gasification_of_biomass_pyro_EF" and producer["per"] not in (
                "t biomass", "t dry biomass", "t biomass feed"):
            raise ValueError(f"Biomass steam requires an explicit biomass-feed basis; "
                             f"sidecar declares {producer['per']!r}: {producer['activity']}")
        matches = [p for p in pathways if p["ecoinvent alias"]["name"] == producer["activity"]]
        expected = f"Energy Output|steam|{producer['technology']}|mode{producer['mode']}|inventory_basis"
        outputs = [b for b in blocks if b['name'] == producer['activity'] and b.get('reference product') == 'steam (por)' and b.get('location') == 'NL' and b.get('unit') == 'megajoule']
        if len(outputs) != 1 or len(matches) > 1:
            raise ValueError(f"Missing/duplicate steam producer: {producer['activity']}")
        producer['market_included'] = bool(matches)
        producer["variable"] = matches[0]["production volume"]["variable"] if matches else expected
        if producer["variable"] != expected or expected in variables:
            raise ValueError(f"Wrong/duplicate producer variable: {expected}")
        variables.add(expected)
    plan["native_reference"] = reference
    plan['inactive_producers'] = [p for p in plan['own_producers'] if not p['market_included']]
    plan['own_producers'] = [p for p in plan['own_producers'] if p['market_included']]
    plan["source_sha256"] = {str(p): digest(p) for p in (sidecar, manifest_path, workbook, Path(configuration), reference_path)}
    return plan


def quantities(data, sources, plan, *, annualization=5):
    """Add unique inventory-basis variables and retain all original ITOM rows."""
    years = [c for c in data if str(c).isdigit()]
    lookup = {}
    for scenario, sheets in sources.items():
        for sheet, direction, column in (("production_volume", "production", "LocalProductionByMode"),
                                         ("use_volume", "use", "LocalUseByMode")):
            for r in sheets[sheet].itertuples():
                if r.LOCATION not in ("Rotterdam", "NL"):
                    continue
                amount = float(getattr(r, column))
                if not math.isfinite(amount) or amount < 0:
                    raise ValueError("Invalid ITOM quantity in steam basis")
                k = (scenario, int(r.YEAR), direction, r.TECHNOLOGY, int(r.MODE_OF_OPERATION), r.PRODUCT)
                lookup[k] = lookup.get(k, 0) + amount / annualization
    buyers, producers, balances, additions = [], [], [], []
    for scenario in sorted(sources):
        model = data.loc[data.scenario.eq(scenario) & data.region.eq("NL"), "model"].unique()
        if len(model) != 1:
            raise ValueError("Steam quantities need one model per NL scenario")
        new = {}
        for column in years:
            year = int(column)
            demand = production = 0.
            for b in plan["buyers"]:
                if b.get('dynamic_demand') == 'flue_gas_ccs':
                    # Do not substitute ITOM's reported CCS pool for model
                    # capture. The post-origin CCS step adds this exact demand.
                    continue
                volume = lookup.get((scenario, year, "production", b["technology"], b["mode"], b["volume_product"]), 0.)
                factor = 1 / 3.6 if b["activity_unit"] == "kilowatt hour" else 1.
                conversion = b["steam_input"].get("MJ_per_kg", 1.)
                amount = volume * b["amount_per_unit"] * factor * conversion
                demand += amount
                buyers.append(dict(scenario=scenario, year=year, activity=b["activity"], group=b["group"],
                                   technology=b["technology"], mode=b["mode"], volume=volume,
                                   amount_per_unit=b["amount_per_unit"], steam_TJ=amount))
            local = []
            for p in plan["own_producers"] + plan.get('inactive_producers', []):
                head = (scenario, year, "use", p["technology"], p["mode"])
                if p["technology"] == "gasification_of_biomass_pyro_EF":
                    if p["per"] not in ("t biomass", "t dry biomass", "t biomass feed"):
                        raise ValueError(f"Invalid biomass steam basis: {p['per']}")
                    feedstocks = {"agricultural_residue", "lignocellulosic_residue", "energy_crops"}
                    volume = sum(v for k, v in lookup.items() if k[:5] == head and k[5] in feedstocks)
                elif p["technology"] in ("naphtha_steam_cracker_default_default", "retrofit_naphtha_cracker", "retrofit_gasoil_cracker") and p["per"] == "t cracker feed":
                    feed = ("pyl_oil" if p["technology"] == "retrofit_gasoil_cracker" else
                            "FT_naphtha" if p["mode"] == 2 else "naphtha")
                    volume = lookup.get((*head, feed), 0.)
                elif p["per"] == "t external methanol":
                    volume = lookup.get((*head, "methanol"), 0.)
                elif p['technology'] == 'gasification_of_cracker_HFO' and p['per'] in ('t cracker by-products', 't cracker HFO'):
                    volume = lookup.get((*head, "cracker_HFO"), 0.)
                elif "waste" in p["per"].lower():
                    volume = sum(v for k, v in lookup.items() if k[:5] == head and k[5].endswith("waste"))
                else:
                    raise ValueError(f"Unreviewed production basis: {p['per']}")
                amount = volume * p["steam_yield_GJ"]
                if p.get('market_included') is False and amount > 0 and year in plan['native_reference']['valid_run_years']:
                    raise ValueError(f"Positive steam producer is absent from the YAML market: {p['activity']}")
                if p.get('market_included') is False:
                    continue
                production += amount
                new.setdefault(p["variable"], {})[column] = amount
                local.append(dict(scenario=scenario, year=year, activity=p["activity"], variable=p["variable"],
                                  basis_kt=volume, yield_GJ=p["steam_yield_GJ"], production_TJ=amount))
            outside, surplus = max(demand - production, 0.), max(production - demand, 0.)
            total = production + outside
            for r in local:
                r["share"] = r["production_TJ"] / total if total else 0.
            producers.extend(local)
            new.setdefault(plan["outside_supplier"]["variable"], {})[column] = outside
            balances.append(dict(scenario=scenario, year=year, demand_TJ=demand, own_production_TJ=production,
                                 outside_TJ=outside, unassigned_surplus_TJ=surplus,
                                 own_share=production / total if total else 0., outside_share=outside / total if total else 0.))
        for variable, values in new.items():
            additions.append({**dict(model=model[0], scenario=scenario, region="NL", variables=variable, unit="TJ/yr"), **values})
    added = pd.DataFrame(additions)
    if added.duplicated(["model", "scenario", "region", "variables"]).any() or set(added.variables) & set(data.variables):
        raise ValueError("Duplicate inventory-basis steam variables")
    return dict(data=pd.concat([data, added], ignore_index=True), buyers=pd.DataFrame(buyers),
                producers=pd.DataFrame(producers), balance=pd.DataFrame(balances))


def balance_with_capture(demand_without_capture_TJ, own_production_TJ, capture_steam_TJ=0.):
    """Compute the outside residual only after adding capture's buyer demand."""
    values = (demand_without_capture_TJ, own_production_TJ, capture_steam_TJ)
    if any(not math.isfinite(float(x)) or x < 0 for x in values):
        raise ValueError("Invalid annual steam balance input")
    demand = float(demand_without_capture_TJ) + float(capture_steam_TJ)
    own = float(own_production_TJ)
    outside = max(demand-own, 0.)
    total = own+outside
    if total <= 0:
        raise ValueError("Empty port steam supply")
    return dict(demand_without_capture_TJ=float(demand_without_capture_TJ),
                capture_steam_TJ=float(capture_steam_TJ), demand_with_capture_TJ=demand,
                own_production_TJ=own, outside_TJ=outside, total_supply_TJ=total,
                outside_share=outside/total, surplus_TJ=max(own-demand, 0.))


def retain_outside_exchange(market, outside):
    """Keep exactly one named outside route even at a zero market share.

    The supplier is the already declared NL activity, never an invented route.
    Return a copied market only when premise omitted the zero-volume edge.
    """
    target = key(outside)
    if target[1:] != ("steam (por)", "megajoule", "NL"):
        raise ValueError("Outside steam supplier identity/unit changed")
    matches = [e for e in market.get("exchanges", ())
               if e.get("type") == "technosphere" and e.get("name") == target[0]]
    if len(matches) > 1:
        raise ValueError("Duplicate outside steam supplier")
    if matches:
        if key(matches[0]) != target or not math.isfinite(float(matches[0]["amount"])) or matches[0]["amount"] < 0:
            raise ValueError("Outside steam exchange identity/unit/share changed")
        return market, False
    exchange = dict(name=target[0], product=target[1], unit=target[2], location=target[3],
                    type="technosphere", amount=0.)
    if outside.get("database") and outside.get("code") is not None:
        exchange["input"] = (outside["database"], outside["code"])
    changed = dict(market, exchanges=[*market.get("exchanges", ()), exchange])
    return changed, True


def link_buyers(database, plan):
    """Only the supplied NL identities; no quantity/unit changes or mutation."""
    from lca_transience.suppliers.supplier_resolution import substitute_supplier
    result = list(database)
    target = (plan["market"], "steam (por)", "megajoule", "NL")
    if sum(key(d) == target for d in database) != 1:
        raise ValueError("Missing/duplicate NL port steam market")
    audit = []
    if plan.get("outside_supplier", {}).get("name"):
        outside_key = (plan["outside_supplier"]["name"], "steam (por)", "megajoule", "NL")
        suppliers = [d for d in database if key(d) == outside_key]
        if len(suppliers) != 1:
            raise ValueError("Missing/duplicate declared outside steam activity")
        position = next(i for i,d in enumerate(result) if key(d) == target)
        retained, added = retain_outside_exchange(result[position], suppliers[0])
        result[position] = retained
        if added:
            audit.append(dict(activity=target[0], reference_product=target[1], activity_location="NL",
                exchange_index=len(retained["exchanges"])-1,
                old_name=outside_key[0], old_product=outside_key[1], old_location=outside_key[3],
                new_name=outside_key[0], new_product=outside_key[1], new_location=outside_key[3],
                amount_before=0., amount_after=0., unit="megajoule",
                reason="retain_zero_outside_steam_supplier", status="changed"))
    for b in plan["buyers"]:
        positions = [i for i, d in enumerate(database) if key(d) == (b["activity"], b["reference_product"], b["activity_unit"], "NL")]
        if len(positions) != 1:
            raise ValueError(f"Missing/duplicate listed steam buyer: {b['activity']}")
        i = positions[0]
        d = result[i]
        wanted = key(b["steam_input"])
        is_kg = wanted[2] == "kilogram"
        matches = [(j, e) for j, e in enumerate(d.get("exchanges", [])) if e.get("type") == "technosphere"
                   and key(e) in ((wanted,) if is_kg else (wanted, target))]
        if len(matches) != 1:
            raise ValueError(f"Missing/duplicate or wrong-unit steam input: {b['activity']}")
        j, old = matches[0]
        if not math.isclose(float(old["amount"]), b["amount_per_unit"], rel_tol=1e-12, abs_tol=1e-15):
            raise ValueError(f"Listed steam buyer amount changed: {b['activity']}")
        new_target = wanted if is_kg else target
        new = substitute_supplier(old, new_target) if key(old) != new_target else old
        if new is not old:
            d = dict(d, exchanges=list(d["exchanges"]))
            d["exchanges"][j] = new
            result[i] = d
        audit.append(dict(activity=b["activity"], reference_product=b["reference_product"], activity_location="NL",
                          exchange_index=j, old_name=old["name"], old_product=key(old)[1], old_location=old["location"],
                          new_name=new["name"], new_product=key(new)[1], new_location=new["location"],
                          amount_before=old["amount"], amount_after=new["amount"], unit=old["unit"],
                          reason="listed_port_steam_buyer", status="changed" if new is not old else "verified"))
    return result, audit
