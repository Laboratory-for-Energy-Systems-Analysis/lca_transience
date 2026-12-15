"""Mass demand shared by ordinary and regionalized LCIA."""
import re
from config import production_mass_factor


def select_demand_variables(values, aliases, *, require_all=True):
    order = None if isinstance(aliases, (set, frozenset)) else list(aliases)
    aliases = set(aliases)
    matches = {}
    for value in map(str, values):
        match = re.fullmatch(r"EXT - (\d+) - (.+)", value)
        if match and match[2] in aliases:
            matches.setdefault(match[2], []).append(value)
    if any(len(items) > 1 for items in matches.values()):
        raise ValueError("Expected one mapping per alias. Multiple external modules match.")
    missing = aliases - matches.keys()
    if require_all and missing:
        raise ValueError(f"Package lacks aliases {sorted(missing)}. Rebuild notebook 1.")
    return [matches[key][0] for key in (order or matches) if key in matches]


def register_mass_units(p, variables):
    """Register all selected mass units before Pathways can fall back to one."""
    factors = {}
    for variable in variables:
        datasets = p.mapping[variable]["dataset"]
        if not datasets or any(d.get("unit") != "kilogram" for d in datasets):
            raise ValueError(f"Expected kilogram outputs for {variable}")
        unit = p.scenarios.attrs["units"][variable]
        factors[variable] = production_mass_factor(unit)
        p.units.setdefault(unit, {})["kilogram"] = factors[variable]
    return factors


def steel_market_demand(p, variables, scope):
    """Sum route volumes within each country and year, preserving the RER mix."""
    import xarray as xr
    market = "ASSESS - steel market"
    attrs = dict(p.scenarios.attrs)
    units = attrs["units"]
    annual = sum(p.scenarios.sel(variables=v, drop=True) * production_mass_factor(units[v])
                 for v in variables)
    if market in p.scenarios.coords["variables"].values:
        raise ValueError("Market demand already exists. Reload the package before changing scope.")
    p.scenarios = xr.concat([p.scenarios, annual.expand_dims(variables=[market])], dim="variables")
    p.scenarios.attrs = {**attrs, "units": {**units, market: "kilogram"}}
    p.mapping[market] = {"dataset": [{
        "name": scope.get("market", "market for steel, low-alloyed (ITOM)"),
        "reference product": "steel, low-alloyed", "unit": "kilogram",
    }]}
    return [market]
