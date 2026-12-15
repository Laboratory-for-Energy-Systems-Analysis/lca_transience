"""Validate annual port variables against their source audits without changing inputs."""
from pathlib import Path
import hashlib
import math
import pandas as pd
import yaml


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _variables(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "variable" and isinstance(item, str):
                yield item
            else:
                yield from _variables(item)
    elif isinstance(value, list):
        for item in value:
            yield from _variables(item)


def _check_membrane_variables(data, converter_audit, years):
    """Recompute the dedicated split from fingerprinted, read-only sources."""
    pattern = r'^(?:Material Input\|hydrogen|Material Use\|cracker_H2)\|hydrogen_separation_membrane\|from\|[^|]+\|mode\d+$'
    derived = data.loc[data['variables'].str.match(pattern)]
    if derived.empty:
        return set()
    if not converter_audit or 'port_market_flows' not in converter_audit:
        raise ValueError('Derived membrane variables require the converter source audit.')
    audit = converter_audit['port_market_flows']
    sources = audit.get('source_files_by_scenario', {})
    fingerprints = converter_audit.get('source_sha256', {})
    if set(sources) != {'CL', 'OCE'}:
        raise ValueError('Membrane audit requires both scenario sources.')
    sheets = {}
    for scenario, filename in sources.items():
        path = Path(filename).resolve(strict=True)
        expected_hash = fingerprints.get(str(path), fingerprints.get(path.name))
        if expected_hash is None or sha256(path) != expected_hash:
            raise ValueError(f'Membrane source fingerprint mismatch: {scenario}')
        sheets[scenario] = pd.read_excel(path, sheet_name=[
            'production_volume', 'use_volume', 'transport_to_PoR', 'transport_from_PoR'])
    from lca_transience.cases.por.por_market_variables import extend_port_market_variables
    physical_data = data.loc[~data['variables'].str.endswith('|inventory_basis')]
    expected = extend_port_market_variables(physical_data, sheets)
    expected_data = expected['data'].rename(columns={int(y): y for y in years})
    required = expected_data.loc[expected_data['variables'].str.match(pattern)]
    keys = ['model', 'scenario', 'region', 'variables', 'unit']
    actual = derived.set_index(keys)
    wanted = required.set_index(keys)
    if set(actual.index) != set(wanted.index):
        raise ValueError('Missing/extra derived membrane rows; explicit zeros must be retained.')
    wanted = wanted.loc[actual.index, years]
    if not (actual[years].astype(float) - wanted.astype(float)).abs().le(1e-8).all().all():
        raise ValueError('Derived membrane quantities do not match the proportional source split.')
    # A missing producer or membrane-total row must not be silently completed.
    source_variables = set(expected_data.loc[
        expected_data['variables'].str.match(r'^Intermediate Product_by_product\|cracker_H2\|[^|]+\|mode\d+$'), 'variables'])
    source_variables |= {'Material Input|hydrogen|hydrogen_separation_membrane',
                         'Material Use|cracker_H2|hydrogen_separation_membrane'}
    for context, group in data.groupby(['model', 'scenario', 'region']):
        if context[2] == 'NL' and source_variables - set(group['variables']):
            raise ValueError(f'Missing membrane producer/demand/output source rows: {context}')
    return set(derived['variables'])


def check_scenario_variables(config, scenario_csv, *, converter_audit=None):
    configuration = yaml.safe_load(Path(config).read_text(encoding="utf-8"))
    pathways = configuration.get("production pathways", {})
    missing_includes = {key for market in configuration.get("markets", ())
                        for key in market.get("includes", ()) if key not in pathways}
    if missing_includes:
        raise ValueError(f"Market includes missing pathways: {sorted(missing_includes)}")
    data = scenario_csv.copy() if isinstance(scenario_csv, pd.DataFrame) else pd.read_csv(scenario_csv)
    required = set(_variables(configuration))
    years = [column for column in data if str(column).isdigit()]
    if not years or data[["model", "scenario", "region", "variables", "unit"]].isna().any().any():
        raise ValueError("Scenario data must have complete coordinates and year columns.")
    if not all(math.isfinite(float(value)) for value in data[years].to_numpy().flat):
        raise ValueError("Scenario quantities must be finite; missing values are not zero.")
    for scenario in ("CL", "OCE"):
        group = data.loc[data["scenario"].eq(scenario) & data["region"].eq("NL")]
        missing = sorted(required - set(group["variables"]))
        if missing:
            raise ValueError(f"{scenario}: missing scenario variables: {missing}")
        if group.duplicated(["model", "scenario", "region", "variables"]).any():
            raise ValueError(f"{scenario}: duplicate scenario coordinates.")
    for variable, group in data.groupby('variables'):
        parts = variable.split('|')
        product = parts[2] if parts[0] == 'Trade' else parts[1]
        expected_unit = 'TJ/yr' if product in ('steam', 'HT_heat', 'electricity') else 'kt/yr'
        if group['unit'].ne(expected_unit).any():
            raise ValueError(f'Unexpected annual units for {variable}; expected {expected_unit}.')
    derived = _check_membrane_variables(data, converter_audit, years)
    inventory_steam = set(data.loc[data['variables'].str.endswith('|inventory_basis'), 'variables'])
    if inventory_steam:
        steam_audit = (converter_audit or {}).get('steam_market')
        if not steam_audit:
            raise ValueError('Inventory-basis steam variables require their dedicated source audit.')
        from lca_transience.cases.por.por_steam_market import quantities
        sources = {scenario: {sheet: pd.read_excel(path, sheet_name=sheet)
                            for sheet in ('production_volume', 'use_volume')}
                   for scenario, path in converter_audit['port_market_flows']['source_files_by_scenario'].items()}
        expected = quantities(data.loc[~data['variables'].isin(inventory_steam)], sources, steam_audit['plan'])['data']
        coordinates = ['model', 'scenario', 'region', 'variables', 'unit']
        actual = data.loc[data['variables'].isin(inventory_steam)].set_index(coordinates).sort_index()[years]
        expected = expected.loc[expected['variables'].isin(inventory_steam)].set_index(coordinates).sort_index()[years]
        if not actual.index.equals(expected.index) or not (actual - expected).abs().le(1e-8).all().all():
            raise ValueError('Inventory-basis steam quantities do not reconcile with the source audit.')
        derived.update(inventory_steam)
    mode_variables = {variable for variable in required if "|mode" in variable}
    for base in {variable.rsplit("|", 1)[0] for variable in mode_variables - derived}:
        group = data.loc[data["variables"].str.startswith(base + "|mode")]
        aggregate = data.loc[data["variables"].eq(base)].set_index(["model", "scenario", "region"])
        totals = group.groupby(["model", "scenario", "region"])[years].sum()
        for context, values in totals.iterrows():
            # Mode rows must already exist and be finite. An inactive route can
            # have explicit zero mode rows but no aggregate production row.
            # This accepts that identity without manufacturing an aggregate.
            if context not in aggregate.index and values.astype(float).eq(0).all():
                continue
            if context not in aggregate.index or not (
                    values.astype(float) - aggregate.loc[context, years].astype(float)).abs().le(1e-8).all():
                raise ValueError(f"Operating modes do not reconcile: {base}, {context}")
    return {"rows": len(data), "required_variables": len(required),
            "mode_variables": len(mode_variables)}
