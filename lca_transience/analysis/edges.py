from pathlib import Path
import re
import numpy as np
import pandas as pd
import matplotlib as mpl
import matplotlib.pyplot as plt
from IPython.display import display
import ast, hashlib, pycountry, yaml
from config import ROOT
from lca_transience.analysis.demand import select_demand_variables, register_mass_units, steel_market_demand


COUNTRIES = {country.alpha_2 for country in pycountry.countries} | {"XK"}


def country_contributions(frame, demand_region, top_n=5):
    """Rank other countries separately for each indicator, scenario and year."""
    if not isinstance(top_n, int) or top_n < 1:
        raise ValueError("TOP_COUNTRIES must be a positive integer.")
    keys = ["scenario", "year", "method"]
    # Keep model regions (including three-letter codes) out of national totals.
    codes = frame.location.astype("string").fillna("").str.strip().str.split("-", n=1).str[0]
    country = codes.where(codes.isin(COUNTRIES), "Unresolved")
    if demand_region not in COUNTRIES:
        country = country.mask(frame.location.eq(demand_region), demand_region)
    data = frame.assign(country=country).groupby(keys + ["country"], observed=True, as_index=False)[
        ["value", "absolute"]].sum()
    totals = data.groupby(keys, observed=True)["absolute"].transform("sum")
    data["absolute_share"] = data.absolute / totals.where(totals > 0)
    data["is_country"] = data.country.isin(COUNTRIES)
    other = data.is_country & data.country.ne(demand_region) & data.absolute.gt(0)
    rank = data.loc[other].groupby(keys, observed=True)["absolute"].rank(ascending=False, method="first")
    data["rank_other"] = rank.astype("Int64")
    data["group"] = data.country.mask(other & data.rank_other.gt(top_n), "Other countries")
    expected = frame.groupby(keys, observed=True)[["value", "absolute"]].sum().sort_index()
    actual = data.groupby(keys, observed=True)[["value", "absolute"]].sum().reindex(expected.index)
    np.testing.assert_allclose(actual, expected, rtol=1e-10, atol=1e-10)
    return data


def regional_checks(
    *,
    DEMAND_REGION,
    EXCLUDED_ALIASES,
    EXCLUDE_STANDALONE_CCS,
    MARKET_VARIABLE,
    REQUIRE_CURRENT_PACKAGE,
    SCENARIO_SELECTION,
    SCOPE_ORDER,
    SHOW_MOROCCO,
    is_por,
    market_view,
    scope,
    source_files,
):
    """Bind the selected region and settings for this run only."""
    ISO_COUNTRIES = {country.alpha_2 for country in pycountry.countries}
    ISO_COUNTRIES.add("XK")  # Kosovo is also used as an inventory location.

    def sha256_file(path):
        digest = hashlib.sha256()
        with Path(path).open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

    def canonical_method(value):
        if isinstance(value, (tuple, list)):
            return tuple(map(str, value))
        try:
            parsed = ast.literal_eval(str(value))
        except (ValueError, SyntaxError):
            raise ValueError(f"Not an EDGES method tuple: {value!r}. Select an EDGES export.") from None
        if not isinstance(parsed, (tuple, list)) or not all(isinstance(x, str) for x in parsed):
            raise ValueError(f"Invalid EDGES method label: {value!r}")
        return tuple(parsed)

    def classify_location(location):
        location = "" if pd.isna(location) else str(location).strip()
        parent = location.split("-", 1)[0]
        if location == DEMAND_REGION or (parent == DEMAND_REGION and "-" in location):
            return SCOPE_ORDER[0]
        if SHOW_MOROCCO and (location == "MA" or (parent == "MA" and "-" in location)):
            return SCOPE_ORDER[1]
        if location in ISO_COUNTRIES or ("-" in location and parent in ISO_COUNTRIES):
            return SCOPE_ORDER[-2]
        return SCOPE_ORDER[-1]

    def scenario_label(value):
        match = re.search(r"(?:^|[- _])(CL|OCE)$", str(value))
        return match.group(1) if match else str(value)

    def scenario_order(values):
        return sorted(set(map(str, values)), key=lambda x: ({"CL": 0, "OCE": 1}.get(scenario_label(x), 2), scenario_label(x)))

    def demand_aliases():
        if not is_por:
            return set(scope["aliases"])
        config_path = ROOT / "configuration_file" / "config_itom_por.yaml"
        config = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
        aliases = {key for key in config["production pathways"] if str(key).startswith("FE_")}
        aliases -= EXCLUDED_ALIASES
        if EXCLUDE_STANDALONE_CCS:
            aliases = {key for key in aliases if not key.startswith("FE_CC_")}
        if not aliases:
            raise ValueError("No active PoR final-demand aliases selected.")
        return aliases

    def check_package_freshness(package):
        package = Path(package)
        if not package.exists():
            raise FileNotFoundError(f"{package.name} is missing. Build the selected scope in notebook 1.")
        newer = [path for path in source_files if path.exists() and path.stat().st_mtime > package.stat().st_mtime]
        if newer and REQUIRE_CURRENT_PACKAGE:
            names = ", ".join(str(path.relative_to(ROOT)) for path in newer)
            raise RuntimeError(f"{package.name} is older than {names}. Rebuild notebook 1 before EDGES calculation.")
        return newer

    def validate_results(frame, methods, aliases):
        required = {"act_category", "variable", "year", "region", "location", "model",
                    "scenario", "impact_category", "value"}
        missing = required - set(frame.columns)
        if missing:
            raise ValueError(f"Missing result columns: {sorted(missing)}")
        if "quantile" in frame.columns:
            raise ValueError("Use deterministic results here. Contribution quantiles cannot be added to obtain total quantiles.")
        out = frame.copy()
        out["method"] = out["impact_category"].map(canonical_method)
        unknown = set(out["method"]) - set(methods)
        if unknown:
            print("Methods outside the current selection are excluded:", sorted(unknown))
        out = out.loc[out["method"].isin(methods) & out["region"].eq(DEMAND_REGION)].copy()
        allowed = ({MARKET_VARIABLE} if market_view else
                   set(select_demand_variables(out["variable"].unique(), aliases, require_all=False)))
        removed = sorted(set(out["variable"]) - allowed)
        if removed:
            print("Variables outside the selected demand boundary are excluded:", removed)
        out = out.loc[out["variable"].isin(allowed)].copy()
        if SCENARIO_SELECTION is not None:
            out = out.loc[out["scenario"].isin(SCENARIO_SELECTION)].copy()
        if out.empty:
            raise ValueError("No EDGES contributions remain after method, scenario and demand selection.")
        out["value"] = pd.to_numeric(out["value"], errors="raise")
        if not np.isfinite(out["value"].to_numpy()).all():
            raise ValueError("Results contain non-finite values.")
        out["year"] = pd.to_numeric(out["year"], errors="raise").astype(int)
        if out["model"].nunique() != 1:
            raise ValueError("Select one IAM model; this notebook does not add results from different models.")
        missing_methods = set(methods) - set(out["method"])
        if missing_methods:
            raise ValueError(f"No exported contributions for {sorted(missing_methods)}. Check method matching or select fewer methods.")
        keys = ["act_category", "variable", "year", "region", "location", "model", "scenario", "method"]
        if out.duplicated(keys).any():
            raise ValueError("Duplicate result coordinates found; do not concatenate overlapping runs.")
        labels = out[["scenario"]].drop_duplicates()
        if labels["scenario"].map(scenario_label).duplicated().any():
            raise ValueError("Scenario display labels collide. Select one CL and one OCE pathway, or revise scenario_label().")
        out["scope"] = out["location"].map(classify_location)
        out["positive"] = out["value"].clip(lower=0)
        out["negative"] = out["value"].clip(upper=0)
        out["absolute"] = out["value"].abs()
        return out

    def aggregate_geography(frame):
        keys = ["scenario", "year", "method"]
        grouped = frame.groupby(keys + ["scope"], as_index=False, observed=True, dropna=False).agg(
            value=("value", "sum"), positive=("positive", "sum"),
            negative=("negative", "sum"), absolute=("absolute", "sum"))
        expected = frame.groupby(keys, observed=True, dropna=False)["value"].sum().sort_index()
        actual = grouped.groupby(keys, observed=True, dropna=False)["value"].sum().reindex(expected.index)
        np.testing.assert_allclose(actual.to_numpy(), expected.to_numpy(), rtol=1e-10, atol=1e-10)
        np.testing.assert_allclose(grouped["positive"] + grouped["negative"], grouped["value"], rtol=1e-10, atol=1e-10)
        totals = frame.groupby(keys, as_index=False, observed=True).agg(
            net_total=("value", "sum"), positive_total=("positive", "sum"),
            negative_total=("negative", "sum"), absolute_total=("absolute", "sum"))
        denominator = grouped.groupby(keys, observed=True)["absolute"].transform("sum")
        grouped["absolute_share"] = np.divide(
            grouped["absolute"], denominator,
            out=np.full(len(grouped), np.nan), where=denominator.to_numpy() > 0)
        return grouped, totals


    return (
        sha256_file,
        canonical_method,
        scenario_label,
        scenario_order,
        demand_aliases,
        check_package_freshness,
        validate_results,
        aggregate_geography,
    )
