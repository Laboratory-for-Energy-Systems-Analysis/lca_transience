from __future__ import annotations

import re
import json
import hashlib
from pathlib import Path

import pandas as pd
from lca_transience.cases.por.por_scenario_inputs import (
    annual_raw_px_use, reconcile_px_terminal_purity, verify_px_extraction_yield,
    validate_px_source_flows,
)


# ----------------------------
# Configuration
# ----------------------------

ENERGY_PRODUCTS_TJ = {"electricity", "steam", "HT_heat"}

# Aggregate only storage outputs, not capture, allowances, or avoided emissions.
# Family matching includes the different technology variants in CL and OCE.
CCS_AGGREGATES = {
    "CO2 Related|stored_CO2|waste_pyrolysis": {
        "prefixes": ("plastic_waste_pyrolysis_",),
        "technologies": (),
    },
    "CO2 Related|stored_CO2|gasification": {
        "prefixes": ("gasification_of_plastic_waste_",),
        "technologies": ("gasification_of_cracker_HFO",),
    },
}

DEFAULT_REGION_MAP = {
    "Rotterdam": "NL",
}

OUTPUT_PRODUCTS = {
    "HDPE", "LDPE", "LLDPE", "PVC", "polyvinyl_chloride",
    "PS", "PS-E", "PET", "PC", "PA 6", "PA 6.6",
    "ABS", "PMMA", "PBR", "SBR", "PUR", "polyols", "TDI", "MDI",
    "nylon_6_6", "PLA",
    "acrylonitrile", "adipic_acid", "ethylene_oxide",
    "isopropanol", "polypropylene",
}

SKIP_PRODUCTS = {
    "CO2_allowance",
    "avoided_incineration_CO2",
    "stored_CO2",
    "unavoidable_CO2",
    "flue_gas_CO2",
    "uncompressed_CO2",
    "syngas_CO",
    "syngas_CO2",
    "syngas_H2",
}


# ----------------------------
# Helpers
# ----------------------------

def infer_unit_from_product(product: str) -> str:
    return "TJ/yr" if str(product) in ENERGY_PRODUCTS_TJ else "kt/yr"


def build_variable(
    product: str,
    technology: str,
    mode: str | int | None,
    location: str | None,
    include_mode: bool,
    include_location_in_variable: bool,
    product_type_map: dict[str, str],
    output_products: set[str] | None = None,
) -> str:

    ptype = (product_type_map.get(product) or "").strip()

    if ptype == "outputs":
        category = "Final Product"
    elif ptype == "intermediates, by-products":
        category = "Intermediate Product_by_product"
    elif ptype == "HVC":
        category = "Intermediate Product"
    elif ptype == "material input":
        category = "Material Input"
    elif ptype == "energy input":
        category = "Energy Input"
    elif ptype == "CO2-related":
        category = "CO2 Related"
    else:
        category = (
            "Final Product"
            if output_products and product in output_products
            else "Intermediate Product"
        )

    base = f"{category}|{product}|{technology}"

    if include_mode and mode is not None:
        # Keep a stable, machine-readable suffix matching config_itom_por.yaml.
        mode_number = int(mode)
        if float(mode) != mode_number:
            raise ValueError(f"Non-integer operating mode: {mode}")
        base += f"|mode{mode_number}"

    if include_location_in_variable and location is not None:
        base += f"|{location}"

    return base


# ----------------------------
# Production IAMC export
# ----------------------------

def to_iamc_production_volume(
    df: pd.DataFrame,
    product_type_map: dict[str, str],
    value_col: str = "LocalProductionByMode",
    location_col: str = "LOCATION",
    tech_col: str = "TECHNOLOGY",
    product_col: str = "PRODUCT",
    mode_col: str = "MODE_OF_OPERATION",
    year_col: str = "YEAR",
    model: str = "Petchem",
    scenario: str = "Carbon Looping (CL)",
    run_id: str | None = "Petchem_CL_240826_11",
    region_map: dict[str, str] | None = None,
    annualize_time_step_years: int = 5,
    include_mode: bool = True,
    include_location_in_variable: bool = False,
) -> pd.DataFrame:

    region_map = region_map or DEFAULT_REGION_MAP

    required = {location_col, tech_col, product_col, year_col, value_col}
    if include_mode:
        required.add(mode_col)

    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Missing required production columns: {sorted(missing)}")

    d = df.copy()
    d[year_col] = pd.to_numeric(d[year_col], errors="raise").astype(int)
    d[value_col] = pd.to_numeric(d[value_col], errors="coerce")

    if annualize_time_step_years and annualize_time_step_years != 1:
        d[value_col] = d[value_col] / float(annualize_time_step_years)

    d["region"] = d[location_col].map(region_map).fillna(d[location_col])
    d["unit"] = d[product_col].apply(infer_unit_from_product)

    d["variables"] = d.apply(
        lambda r: build_variable(
            product=r[product_col],
            technology=r[tech_col],
            mode=r[mode_col] if include_mode else None,
            location=r[location_col],
            include_mode=include_mode,
            include_location_in_variable=include_location_in_variable,
            product_type_map=product_type_map,
            output_products=OUTPUT_PRODUCTS,
        ),
        axis=1,
    )

    d["model"] = model
    d["scenario"] = f"{scenario}|{run_id}" if run_id else scenario

    iamc = (
        d.pivot_table(
            index=["model", "scenario", "region", "variables", "unit"],
            columns=year_col,
            values=value_col,
            aggfunc="sum",
        )
        .reset_index()
    )

    year_cols = sorted([c for c in iamc.columns if isinstance(c, int)])
    return iamc[["model", "scenario", "region", "variables", "unit"] + year_cols]


# ----------------------------
# Trade / transport IAMC export
# ----------------------------

def to_iamc_trade_volume(
    df: pd.DataFrame,
    value_col: str = "Transport",
    product_col: str = "PRODUCT",
    year_col: str = "YEAR",
    model: str = "Petchem",
    scenario: str = "Carbon Looping (CL)",
    run_id: str | None = "Petchem_CL_240826_11",
    region: str = "NL",
    annualize_time_step_years: int = 5,
    trade_direction: str = "To PoR",
) -> pd.DataFrame:

    required = {product_col, year_col, value_col}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Missing required trade columns: {sorted(missing)}")

    d = df.copy()
    d[year_col] = pd.to_numeric(d[year_col], errors="raise").astype(int)
    d[value_col] = pd.to_numeric(d[value_col], errors="coerce")

    # Exports from PoR are negative
    if trade_direction.lower() == "from por":
        d[value_col] *= -1

    if annualize_time_step_years and annualize_time_step_years != 1:
        d[value_col] = d[value_col] / float(annualize_time_step_years)

    d["model"] = model
    d["scenario"] = f"{scenario}|{run_id}" if run_id else scenario
    d["region"] = region
    d["unit"] = d[product_col].apply(infer_unit_from_product)

    # Important:
    # We only keep product-level trade variables.
    # LOCATION_1, LOCATION_2 and TRANSPORTMODE are intentionally excluded,
    # so all routes and carriers are summed together.
    d["variables"] = (
        "Trade|"
        + trade_direction
        + "|"
        + d[product_col].astype(str)
    )

    iamc_trade = (
        d.pivot_table(
            index=["model", "scenario", "region", "variables", "unit"],
            columns=year_col,
            values=value_col,
            aggfunc="sum",
        )
        .reset_index()
    )

    year_cols = sorted([c for c in iamc_trade.columns if isinstance(c, int)])
    return iamc_trade[["model", "scenario", "region", "variables", "unit"] + year_cols]

def add_ccs_aggregates(iamc: pd.DataFrame) -> pd.DataFrame:
    """Append annual storage totals per model/scenario/region; retain source rows.

    Inputs have already been annualized by the production converter. Never
    divide these totals by five again. Replacing previous aggregate rows makes
    repeated calls idempotent and prevents aggregates being counted as sources.
    """
    metadata = ["model", "scenario", "region"]
    years = [column for column in iamc.columns if str(column).isdigit()]
    if iamc.empty or not years:
        raise ValueError("Cannot aggregate CCS without scenario data and years.")
    if iamc[metadata + ["variables", "unit"]].isna().any().any():
        raise ValueError("Missing IAMC metadata in CCS aggregation.")

    detailed = iamc.loc[~iamc["variables"].isin(CCS_AGGREGATES)].copy()
    parts = detailed["variables"].astype(str).str.split("|")
    products = parts.str[1]
    technologies = parts.str[2].fillna("")
    additions = []

    for variable, selection in CCS_AGGREGATES.items():
        selected = products.eq("stored_CO2") & (
            technologies.str.startswith(selection["prefixes"])
            | technologies.isin(selection["technologies"])
        )
        source = detailed.loc[selected].copy()
        if not source.empty:
            if (parts.loc[selected].str.len().ne(3).any()
                    or parts.loc[selected].str[0].ne("CO2 Related").any()):
                raise ValueError(
                    f"{variable}: fix classification/mode aggregation before summing."
                )
            if source["unit"].ne("kt/yr").any():
                raise ValueError(f"{variable}: storage sources must use kt/yr.")
            if source.duplicated(metadata + ["variables"]).any():
                raise ValueError(f"{variable}: duplicate storage source rows.")
            source[years] = source[years].apply(pd.to_numeric, errors="raise")
            if source[years].isna().any().any():
                raise ValueError(f"{variable}: missing storage quantities.")

        totals = source.groupby(metadata, sort=False)[years].sum()
        contexts = detailed[metadata].drop_duplicates().itertuples(index=False, name=None)
        for context in contexts:
            values = totals.loc[context].to_dict() if context in totals.index else {
                year: 0.0 for year in years
            }
            additions.append({
                **dict(zip(metadata, context)),
                "variables": variable,
                "unit": "kt/yr",
                **values,
            })

    return pd.concat([detailed, pd.DataFrame(additions)], ignore_index=True)


def ensure_required_fe_variables(iamc, config_path):
    import yaml

    with open(config_path, encoding="utf-8") as stream:
        config = yaml.safe_load(stream)

    required = {}
    for alias, settings in config["production pathways"].items():
        if not alias.startswith("FE_"):
            continue

        variable = settings["production volume"]["variable"]
        # FE_CC_ pathways are storage-service demands, not polymer outputs.
        expected_prefix = (
            "CO2 Related|stored_CO2|" if alias.startswith("FE_CC_")
            else "Final Product|"
        )
        if not isinstance(variable, str) or not variable.startswith(expected_prefix):
            raise ValueError(
                f"Unexpected FE mapping for {alias}: {variable}; "
                f"expected prefix {expected_prefix}"
            )

        required[alias] = variable

    if not required:
        raise ValueError(f"No FE_ production pathways found in {config_path}")

    metadata = ["model", "scenario", "region"]
    years = [column for column in iamc.columns if str(column).isdigit()]

    if iamc.empty or not years:
        raise ValueError(
            "Cannot complete FE variables without scenario data and year columns."
        )

    if iamc[metadata + ["variables", "unit"]].isna().any().any():
        raise ValueError(
            "Missing IAMC metadata; check conversion before adding zero rows."
        )

    additions = []

    for group_key, group in iamc.groupby(metadata, sort=False):
        context = dict(zip(metadata, group_key))

        for alias, variable in required.items():
            matches = group.loc[group["variables"] == variable]
            product = variable.split("|")[1]
            expected_unit = infer_unit_from_product(product)

            if not matches.empty:
                if len(matches) != 1 or matches["unit"].iloc[0] != expected_unit:
                    raise ValueError(
                        f"{context}: duplicate rows or incorrect unit for {alias}"
                    )
                continue

            # Do not mistake a classification/mode mismatch for zero production.
            suffix = variable.split("|", 1)[1]
            comparable = (
                group["variables"].astype(str).str.split("|", n=1).str[-1]
            )

            if (
                comparable.eq(suffix)
                | comparable.str.startswith(suffix + "|")
            ).any():
                raise ValueError(
                    f"{context}: {alias} exists under another variable format. "
                    "Fix its classification/mode aggregation instead of adding zero."
                )

            additions.append({
                **context,
                "variables": variable,
                "unit": expected_unit,
                **{year: 0.0 for year in years},
            })

            print(
                f"[{context['scenario']}/{context['region']}] "
                f"Added {alias}: {variable} = 0 for all exported years"
            )

    if additions:
        iamc = pd.concat(
            [iamc, pd.DataFrame(additions)],
            ignore_index=True,
        )

    return iamc


def _check_resolved_port_rows(iamc, required, resolved):
    """Dedicated port export owns these variables; missing rows are errors."""
    expected = set(required) & set(resolved)
    years = [c for c in iamc if str(c).isdigit()]
    for context, group in iamc.loc[iamc.region.eq('NL')].groupby(['model','scenario','region']):
        for variable in expected:
            rows = group.loc[group.variables.eq(variable)]
            if len(rows) != 1 or rows[years].isna().any().any():
                raise ValueError(f'Missing/duplicate resolved port variable: {variable}, {context}')


def add_mode_aware_rows(iamc: pd.DataFrame, mode_detail: pd.DataFrame,
                        config_path: Path, *, resolved_variables=()) -> pd.DataFrame:
    """Add only the operating-mode variables used by the PoR configuration.

    The existing aggregated rows remain in the IAMC file for backward
    compatibility. Each mapped product/technology must reconcile to the sum
    of its modes; a newly active, unmapped mode is an error, not a silent loss.
    """
    import yaml

    with config_path.open(encoding="utf-8") as stream:
        pathways = yaml.safe_load(stream)["production pathways"]
    mapped = {
        settings["production volume"]["variable"]
        for settings in pathways.values()
        if re.search(r"\|mode\d+$", settings["production volume"]["variable"])
    }
    if not mapped:
        raise ValueError("No mode-aware pathways found in PoR configuration.")
    _check_resolved_port_rows(iamc, mapped, resolved_variables)
    mapped -= set(resolved_variables)
    if not mapped:
        return iamc

    metadata = ["model", "scenario", "region"]
    years = [column for column in iamc.columns if str(column).isdigit()]
    mapped_bases = {variable.rsplit("|", 1)[0] for variable in mapped}
    mode_detail = mode_detail.copy()
    mode_detail[years] = mode_detail[years].fillna(0)
    all_related = mode_detail["variables"].str.rsplit("|", n=1).str[0].isin(mapped_bases)
    unexpected = set(mode_detail.loc[all_related, "variables"]) - mapped
    if unexpected:
        raise ValueError(f"Active operating modes lack PoR pathways: {sorted(unexpected)}")
    selected = mode_detail.loc[mode_detail["variables"].isin(mapped)].copy()
    if selected.duplicated(metadata + ["variables", "unit"]).any():
        raise ValueError("Duplicate mode-aware IAMC variables.")

    additions = []
    for context in iamc[metadata].drop_duplicates().itertuples(index=False, name=None):
        context_mask = selected[metadata].eq(context).all(axis=1)
        existing = set(selected.loc[context_mask, "variables"])
        for variable in mapped - existing:
            additions.append({
                **dict(zip(metadata, context)),
                "variables": variable,
                "unit": infer_unit_from_product(variable.split("|")[1]),
                **{year: 0.0 for year in years},
            })
    if additions:
        selected = pd.concat([selected, pd.DataFrame(additions)], ignore_index=True)

    for base in mapped_bases:
        mode_totals = selected.loc[
            selected["variables"].str.startswith(base + "|mode")
        ].groupby(metadata, sort=False)[years].sum()
        aggregate = iamc.loc[iamc["variables"].eq(base)].set_index(metadata)
        for context, totals in mode_totals.iterrows():
            expected = (aggregate.loc[context, years]
                        if context in aggregate.index else pd.Series(0.0, index=years))
            if isinstance(expected, pd.DataFrame):
                raise ValueError(f"Duplicate aggregate IAMC rows: {base}, {context}")
            if not (totals.astype(float) - expected.astype(float)).abs().le(1e-8).all():
                raise ValueError(f"Mode rows do not reconcile with {base}, {context}")

    return pd.concat([iamc, selected], ignore_index=True, sort=False)
# ----------------------------
# Main
# ----------------------------
# ----------------------------
# Main: convert both scenarios
# ----------------------------

SCENARIO_INPUTS = {
    "CL": "TRANSIENCE-WP8_ITOM-petchem_data_CL-scenario_2026-04-15.xlsx",
    "OCE": "TRANSIENCE-WP8_ITOM-petchem_data_OCE-scenario_2026-08-19.xlsx",
}


def complete_absent_pathways(iamc, config_path, *, resolved_variables=()):
    """Complete a missing scenario row only when another scenario supplies it.

    Preserve existing rows. Unknown variables and classification mismatches
    are errors, rather than assumed zero production.
    """
    import yaml

    config = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    required = {item["production volume"]["variable"]
                for item in config["production pathways"].values()}
    _check_resolved_port_rows(iamc, required, resolved_variables)
    required -= set(resolved_variables)
    metadata = ["model", "scenario", "region"]
    years = [column for column in iamc if str(column).isdigit()]
    additions, audit = [], []
    for context, group in iamc.groupby(metadata, sort=False):
        for variable in sorted(required - set(group["variables"])):
            suffix = variable.split("|", 1)[-1]
            if group["variables"].str.split("|", n=1).str[-1].eq(suffix).any():
                raise ValueError(f"Classification mismatch for {variable}, {context}")
            evidence = iamc.loc[iamc["variables"].eq(variable)
                                & iamc["model"].eq(context[0])
                                & iamc["region"].eq(context[2])]
            if evidence.empty or evidence["unit"].isna().any() or evidence["unit"].nunique() != 1:
                raise ValueError(f"No consistent source evidence for absent pathway: {variable}, {context}")
            row = {**dict(zip(metadata, context)), "variables": variable,
                   "unit": evidence["unit"].iloc[0], **{year: 0.0 for year in years}}
            additions.append(row)
            audit.append({**dict(zip(metadata, context)), "variable": variable,
                          "unit": row["unit"],
                          "reason": "Absent in this source scenario; present in the other"})
    if additions:
        iamc = pd.concat([iamc, pd.DataFrame(additions)], ignore_index=True)
    return iamc, audit


def main(config_path=None, output_tag=None, complete_absent=True, *,
         output_dir=None, scenario_inputs=None, write=True, port_market_flows=False,
         steam_market_config=None, steam_native_reference=None, ccs_flue_gas_config=None):
    """Convert ITOM scenarios, retaining the active mapping and legacy defaults.

    Optional source paths and an output directory support isolated runs.
    ``write=False`` returns the data and audit in memory without creating files.
    ``port_market_flows=True`` adds physical directions, membrane attribution
    and review-only utility balances; it never activates a market.
    """
    if (steam_market_config is not None or ccs_flue_gas_config is not None) and not port_market_flows:
        raise ValueError("Steam and capture plans require --port-market-flows.")
    # Resolve paths relative to this script.
    base_dir = Path(__file__).resolve().parent
    data_dir = base_dir / "scenario_data"
    destination = Path(output_dir).expanduser().resolve() if output_dir is not None else data_dir
    selected_inputs = SCENARIO_INPUTS if scenario_inputs is None else scenario_inputs
    if set(selected_inputs) != set(SCENARIO_INPUTS):
        raise ValueError("Provide exactly the CL and OCE scenario source workbooks.")
    source_paths = {scenario: (Path(filename).expanduser() if Path(filename).expanduser().is_absolute()
                              else data_dir / Path(filename).expanduser()).resolve()
                    for scenario, filename in selected_inputs.items()}
    if config_path is None:
        descriptor = json.loads((base_dir / "datapackages/datapackage_itom_por.json").read_text(encoding="utf-8"))
        config_resource = next(resource for resource in descriptor["resources"]
                               if resource["name"] == "config")
        config_path = base_dir / config_resource["path"]
    else:
        config_path = Path(config_path).expanduser()
    if not config_path.is_absolute():
        config_path = base_dir / config_path
    config_path = config_path.resolve(strict=True)
    print(f"Using PoR configuration: {config_path.name}")
    if output_tag is not None and not re.fullmatch(r"[A-Za-z0-9_-]+", output_tag):
        raise ValueError("output_tag must contain only letters, digits, underscores or hyphens.")

    def output_path(stem, suffix):
        return destination / f"{stem}{'_' + output_tag if output_tag else ''}{suffix}"

    # Check both inputs before starting.
    for scenario, path in source_paths.items():
        if not path.is_file():
            raise FileNotFoundError(f"{scenario} input not found: {path}")

    scenario_outputs = {}
    mode_outputs = []
    px_use_outputs = []
    market_sources = {}

    for scenario, path in source_paths.items():
        sheets = pd.read_excel(
            path,
            sheet_name=[
                "products",
                "production_volume",
                "transport_to_PoR",
                "transport_from_PoR",
                "use_volume",
                "input_factors",
                "output_factors",
            ],
        )
        if port_market_flows:
            market_sources[scenario] = sheets

        # Use classifications from this scenario's own workbook.
        products = sheets["products"].dropna(subset=["PRODUCT"])
        product_type_map = dict(
            zip(products["PRODUCT"], products["type"].fillna(""))
        )

        common_options = {
            "model": "Petchem",
            "scenario": scenario,
            "run_id": None,  # Keep scenario labels exactly CL and OCE.
            "annualize_time_step_years": 5,
        }

        verify_px_extraction_yield(sheets["input_factors"], sheets["output_factors"])
        validate_px_source_flows(sheets["production_volume"], "LocalProductionByMode")
        validate_px_source_flows(sheets["transport_to_PoR"], "Transport")
        validate_px_source_flows(sheets["transport_from_PoR"], "Transport")
        px_use_outputs.append(annual_raw_px_use(
            sheets["use_volume"], model=common_options["model"], scenario=scenario,
            region_map=DEFAULT_REGION_MAP, time_step_years=5,
        ))

        production = to_iamc_production_volume(
            sheets["production_volume"],
            product_type_map=product_type_map,
            region_map=DEFAULT_REGION_MAP,
            include_mode=False,
            include_location_in_variable=False,
            **common_options,
        )

        mode_outputs.append(to_iamc_production_volume(
            sheets["production_volume"],
            product_type_map=product_type_map,
            region_map=DEFAULT_REGION_MAP,
            include_mode=True,
            include_location_in_variable=False,
            **common_options,
        ))

        imports = to_iamc_trade_volume(
            sheets["transport_to_PoR"],
            region="NL",
            trade_direction="To PoR",
            **common_options,
        )

        exports = to_iamc_trade_volume(
            sheets["transport_from_PoR"],
            region="NL",
            trade_direction="From PoR",
            **common_options,
        )

        iamc = pd.concat(
            [production, imports, exports],
            ignore_index=True,
            sort=False,
        )

        iamc["scenario"] = scenario
        scenario_outputs[scenario] = iamc

    # Assemble both scenarios before writing any outputs.
    combined = pd.concat(
        list(scenario_outputs.values()),
        ignore_index=True,
        sort=False,
    )

    metadata_columns = ["model", "scenario", "region", "variables", "unit"]
    year_columns = sorted(
        (column for column in combined.columns if str(column).isdigit()),
        key=int,
    )

    combined = combined[metadata_columns + year_columns]
    combined[year_columns] = combined[year_columns].fillna(0)

    # Preserve original ITOM rows. Terminal p-xylene is purified according to
    # the team clarification; only its local-used share bypasses extraction.
    combined, px_purity_audit = reconcile_px_terminal_purity(
        combined, pd.concat(px_use_outputs, ignore_index=True),
    )

    market_tables = None
    steam_audit = None
    resolved_port_variables = set()
    if port_market_flows:
        from lca_transience.cases.por.por_market_variables import extend_port_market_variables
        original_variables = set(combined['variables'])
        market_tables = extend_port_market_variables(combined, market_sources)
        combined = market_tables.pop('data')
        if steam_market_config is not None:
            from lca_transience.cases.por.por_steam_market import resolve_plan, quantities
            if steam_native_reference is None:
                raise ValueError('M2 needs a verified native steam reference.')
            plan = resolve_plan(steam_market_config, config_path, steam_native_reference)
            steam = quantities(combined, market_sources, plan)
            combined = steam.pop('data')
            steam_audit = dict(plan=plan, **{k: v.to_dict('records') for k, v in steam.items()})
            market_tables.update({'steam_inventory_' + k: v for k, v in steam.items()})
        # The dedicated export validates source modes and membrane attribution.
        # Generic completion must not manufacture zeros for its new variables.
        resolved_port_variables = set(combined['variables']) - original_variables

    mode_detail = pd.concat(mode_outputs, ignore_index=True, sort=False)
    mode_detail = mode_detail[metadata_columns + year_columns]
    mode_options = {'resolved_variables': resolved_port_variables} if port_market_flows else {}
    combined = add_mode_aware_rows(combined, mode_detail, config_path, **mode_options)

    # Sum annualized storage flows while retaining the detailed technology rows.
    combined = add_ccs_aggregates(combined)

    # Add missing final-product/storage pathways independently per scenario/region.
    combined = ensure_required_fe_variables(
        combined,
        config_path,
    )

    zero_rows = []
    if complete_absent:
        combined, zero_rows = complete_absent_pathways(combined, config_path, **mode_options)

    combined = combined[metadata_columns + year_columns].sort_values(
        ["scenario", "region", "variables", "unit"]
    ).reset_index(drop=True)

    if set(combined["scenario"]) != set(SCENARIO_INPUTS):
        raise ValueError("Combined output must contain both CL and OCE.")

    audit_data = {
        "schema_version": 1,
        "source_sha256": {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                          for path in source_paths.values()},
        "records": px_purity_audit,
    }
    if complete_absent:
        audit_data["explicit_zero_pathways"] = zero_rows
    if market_tables is not None:
        audit_data['port_market_flows'] = {name: table.to_dict('records') for name, table in market_tables.items()}
        audit_data['port_market_flows']['balance_review_required'] = True
        audit_data['port_market_flows']['source_files_by_scenario'] = {s: str(p) for s, p in source_paths.items()}
        audit_data['port_market_flows']['membrane_attribution_assumption'] = 'Proportional mixing by annual cracker_H2 production, separately per scenario/year.'
    if steam_audit is not None:
        audit_data['steam_market'] = steam_audit
    if ccs_flue_gas_config is not None:
        from lca_transience.cases.por.por_flue_gas_ccs import resolve_plan as resolve_ccs_plan
        if steam_audit is None:
            raise ValueError('Flue-gas CCS requires the inventory-basis port steam plan.')
        ccs_plan = resolve_ccs_plan(ccs_flue_gas_config,config_path,steam_audit,combined,market_sources)
        audit_data['ccs_flue_gas'] = ccs_plan
        audit_data['source_sha256'].update(ccs_plan['source_sha256'])
    if not write:
        result = {"data": combined, "audit_data": audit_data, "source_paths": source_paths}
        if market_tables is not None:
            result['market_tables'] = market_tables
        return result
    destination.mkdir(parents=True, exist_ok=True)

    # Write one CSV per scenario.
    for scenario in SCENARIO_INPUTS:
        output = output_path(f"scenario_data_itom_por_{scenario}", ".csv")
        scenario_data = combined.loc[combined["scenario"] == scenario]
        scenario_data.to_csv(output, index=False)
        print(f"Wrote {output.name}: {len(scenario_data)} rows")

    # Write the combined CSV.
    output = output_path("scenario_data_itom_por", ".csv")
    combined.to_csv(output, index=False)
    print(f"Wrote {output.name}: {len(combined)} rows (CL + OCE)")

    audit_path = output_path("p_xylene_terminal_purity_audit", ".json")
    if scenario_inputs is None:
        # Keep the default on-disk audit schema/keys unchanged.
        audit_data["source_sha256"] = {
            filename: hashlib.sha256((data_dir / filename).read_bytes()).hexdigest()
            for filename in SCENARIO_INPUTS.values()}
    audit_path.write_text(json.dumps(audit_data, indent=2), encoding="utf-8")
    print(f"Wrote {audit_path.name}: {len(px_purity_audit)} scenario-year balances")
    market_paths = {}
    if market_tables is not None:
        for name, table in market_tables.items():
            path = output_path('por_market_' + name, '.csv')
            table.to_csv(path, index=False)
            market_paths[name] = path
    return {
        "combined": output,
        "scenarios": {scenario: output_path(f"scenario_data_itom_por_{scenario}", ".csv")
                      for scenario in SCENARIO_INPUTS},
        "audit": audit_path,
        **({'market_tables': market_paths} if market_tables is not None else {}),
    }


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="Convert ITOM production and trade to IAMC CSVs.")
    parser.add_argument("--config", type=Path, help="PoR YAML used for mode and final-product mappings.")
    parser.add_argument("--output-tag", help="Write tagged CSVs and audit without replacing default outputs.")
    parser.add_argument("--complete-absent", action=argparse.BooleanOptionalAction, default=True,
                        help="Add evidenced absent-scenario pathways as zeros (default: enabled).")
    parser.add_argument('--port-market-flows', action='store_true',
                        help='Add hydrogen/methane/utility quantities and review-only balance tables.')
    parser.add_argument('--steam-market-config', type=Path, help='Optional checksummed M2 sidecar.')
    parser.add_argument('--steam-native-reference', type=Path, help='Verified native steam coefficients.')
    parser.add_argument('--ccs-flue-gas-config', type=Path, help='Optional checksummed capture sidecar.')
    if Path(sys.argv[0]).stem == "ipykernel_launcher":
        # VS Code's interactive window inherits the kernel connection option.
        parser.add_argument("-f", "--f", dest="_kernel_connection", help=argparse.SUPPRESS)
    arguments = parser.parse_args()
    main(config_path=arguments.config, output_tag=arguments.output_tag,
         complete_absent=arguments.complete_absent, port_market_flows=arguments.port_market_flows,
         steam_market_config=arguments.steam_market_config, steam_native_reference=arguments.steam_native_reference,
         ccs_flue_gas_config=arguments.ccs_flue_gas_config)
