from config import FIGURES_DIR, save_figure
import string
import textwrap
from pathlib import Path
import re

import numpy as np
import pandas as pd
import matplotlib as mpl
import matplotlib.pyplot as plt
import seaborn as sns

POLYMER_TREND_VARIABLE_MAP = {
    "FE_MDI": "MDI",
    "FE_PBR": "PBR",
    "FE_PBS": "PBS",
    "FE_PET": "PET",
    "FE_PLA": "PLA",
    "FE_PMMA": "PMMA",
    "FE_PPP": "PP",
    "FE_PVC": "PVC",
    "FE_nylon": "Nylon 6,6",
    "FE_polyols": "Polyols",
    "FE_polyols_retrofit": "Polyols",
    "FE_polyols_lignin": "Polyols",
}

def _polymer_trend_alias(variable):
    return re.sub(r"^EXT\s*-\s*\d+\s*-\s*", "", str(variable)).strip()

def _polymer_trend_mass_factor(unit):
    unit = str(unit).strip().lower().replace(" ", "").rstrip(".")
    factors = {
        "kg": 1, "kilogram": 1, "kg/yr": 1, "kg/year": 1,
        "t": 1e3, "tonne": 1e3, "metricton": 1e3, "t/yr": 1e3, "t/year": 1e3,
        "kt": 1e6, "kt/yr": 1e6, "kt/year": 1e6,
        "mt": 1e9, "mt/yr": 1e9, "mt/year": 1e9,
    }
    if unit not in factors:
        raise ValueError(f"Unsupported polymer production unit: {unit!r}. Add an explicit mass conversion.")
    return factors[unit]

def prepare_polymer_trends(
    result_df, production_df, units_by_variable, *,
    variable_map=None, selected_variables=None, assessment_coords=None, region="NL",
):
    """Sum signed impacts and divide by the matching polymer's own annual output.

    assessment_coords is the calculated result array's coordinate dictionary.
    It distinguishes zero rows omitted by the sparse exporter from unassessed
    combinations. Without this metadata, absent positive-output results stay
    missing, rather than being silently converted to zero.
    """
    variable_map = POLYMER_TREND_VARIABLE_MAP if variable_map is None else variable_map
    context = ["model", "scenario", "region", "year"]
    keys = context + ["variable"]
    required_results = set(keys + ["impact_category", "value"])
    required_production = set(keys + ["production_quantity"])
    if required_results - set(result_df):
        raise KeyError(f"Missing impact columns: {sorted(required_results - set(result_df))}")
    if required_production - set(production_df):
        raise KeyError(f"Missing production columns: {sorted(required_production - set(production_df))}")
    if "iteration" in result_df and result_df["iteration"].nunique() > 1:
        raise ValueError("Aggregate stochastic replicates to a mean/median first; do not sum iterations as annual impacts.")

    production = production_df.loc[
        production_df["region"].eq(region), keys + ["production_quantity"]
    ].copy()
    production["polymer"] = production["variable"].map(
        lambda variable: variable_map.get(_polymer_trend_alias(variable))
    )
    production = production.loc[production["polymer"].notna()].copy()
    if selected_variables is not None:
        production = production.loc[production["variable"].isin(list(selected_variables))].copy()
    if production.empty:
        raise ValueError("No assessed polymer production variables were found for the selected region.")

    results = result_df.loc[
        result_df["region"].eq(region)
        & result_df["variable"].isin(production["variable"].unique()),
        keys + ["impact_category", "value"],
    ].copy()
    for frame in (production, results):
        if frame[keys].isna().any().any():
            raise ValueError("Missing model/scenario/region/year/variable metadata in polymer trend inputs.")
        frame["model"] = frame["model"].astype(str).str.lower()
        year_values = pd.to_numeric(frame["year"], errors="raise")
        if not np.isfinite(year_values).all() or (year_values % 1 != 0).any():
            raise ValueError("Polymer trend years must be finite integers.")
        frame["year"] = year_values.astype(int)
    production["production_quantity"] = pd.to_numeric(production["production_quantity"], errors="raise")
    results["value"] = pd.to_numeric(results["value"], errors="raise")
    if not np.isfinite(production["production_quantity"]).all() or (production["production_quantity"] < 0).any():
        raise ValueError("Polymer production must be finite and nonnegative.")
    if not np.isfinite(results["value"]).all():
        raise ValueError("Impact values must be finite; check missing/error rows before plotting.")
    if production.duplicated(keys).any():
        raise ValueError("Duplicate production records: select one model/region/variable/year value before normalizing.")

    missing_units = set(production["variable"]) - set(units_by_variable)
    if missing_units:
        raise KeyError(f"Missing production-unit metadata: {sorted(missing_units)}")
    factors = {
        variable: _polymer_trend_mass_factor(units_by_variable[variable])
        for variable in production["variable"].unique()
    }
    production["production_kg"] = production["production_quantity"] * production["variable"].map(factors)

    coverage = None
    if assessment_coords is not None:
        coordinate_names = keys + ["impact_category"]
        missing_coords = set(coordinate_names) - set(assessment_coords)
        if missing_coords:
            raise KeyError(f"Missing calculated-result coordinates: {sorted(missing_coords)}")
        coverage = pd.MultiIndex.from_product(
            [list(assessment_coords[name]) for name in coordinate_names],
            names=coordinate_names,
        ).to_frame(index=False)
        coverage["model"] = coverage["model"].astype(str).str.lower()
        coverage["year"] = pd.to_numeric(coverage["year"], errors="raise").astype(int)
        coverage = coverage.loc[
            coverage["region"].eq(region)
            & coverage["variable"].isin(production["variable"].unique())
        ]
        methods = coverage["impact_category"].drop_duplicates().tolist()
        assessed_contexts = coverage[context].drop_duplicates()
    else:
        methods = results["impact_category"].drop_duplicates().tolist()
        assessed_contexts = results[context].drop_duplicates()
    if not methods or assessed_contexts.empty:
        raise ValueError("No calculated impact methods or scenario-year combinations are available.")

    production = production.merge(assessed_contexts, on=context, how="inner", validate="many_to_one")
    grid = production.merge(pd.DataFrame({"impact_category": methods}), how="cross")
    impact_keys = keys + ["impact_category"]
    totals = results.groupby(impact_keys, as_index=False, observed=True)["value"].sum(min_count=1)
    grid = grid.merge(totals, on=impact_keys, how="left", validate="one_to_one")
    if coverage is not None:
        grid = grid.merge(
            coverage[impact_keys].drop_duplicates().assign(is_assessed=True),
            on=impact_keys, how="left", validate="one_to_one",
        )
        is_assessed = grid["is_assessed"].eq(True)
    else:
        is_assessed = grid["value"].notna()

    zero_output = grid["production_kg"].eq(0)
    inconsistent = zero_output & grid["value"].notna() & ~np.isclose(grid["value"], 0, atol=1e-12, rtol=0)
    if inconsistent.any():
        raise ValueError("Nonzero impact for zero polymer output: check scenario/variable matching.")
    grid.loc[grid["value"].isna() & is_assessed, "value"] = 0.0
    grid.loc[zero_output, "value"] = 0.0
    grid["missing_result_count"] = (grid["production_kg"].gt(0) & grid["value"].isna()).astype(int)
    grid["inactive_route_count"] = zero_output.astype(int)
    group_keys = context + ["polymer", "impact_category"]
    table = grid.groupby(group_keys, as_index=False, observed=True).agg(
        annual_impact=("value", lambda values: values.sum(min_count=1)),
        production_kg=("production_kg", "sum"),
        missing_result_count=("missing_result_count", "sum"),
        inactive_route_count=("inactive_route_count", "sum"),
        route_count=("variable", "nunique"),
    )
    # Do not understate a polymer by summing only the routes with available results.
    table.loc[table["missing_result_count"].gt(0), "annual_impact"] = np.nan
    table["impact_per_kg"] = table["annual_impact"].div(table["production_kg"].where(table["production_kg"].gt(0)))
    return table.sort_values(["polymer", "model", "scenario", "impact_category", "year"]).reset_index(drop=True)

def _polymer_trend_method_label(method):
    if str(method).startswith("IPCC 2021") and "GWP100" in str(method):
        return "IPCC 2021 GWP100 (including biogenic CO2)"
    parts = str(method).split(" - ")
    if parts[0] == "RELICS" and len(parts) > 2:
        return f"RELICS: {parts[-1]} extraction"
    label = " - ".join(parts[:2]) if len(parts) > 1 else str(method)
    return "\n".join(textwrap.wrap(label, width=47))

def plot_polymer_trends(
    table, units_by_method, *, methods=None, metrics=("annual", "per_kg"),
    scenario_names=None, output_dir=None, max_methods_per_figure=4,
    show=True, save=True, dpi=300,
):
    """One polymer per figure/page, with scenarios overlaid on a real year axis."""
    metric_specs = {
        "annual": ("annual_impact", "Annual net impact"),
        "per_kg": ("impact_per_kg", "Net impact per kg polymer"),
    }
    if not metrics or any(metric not in metric_specs for metric in metrics):
        raise ValueError("Choose 'annual', 'per_kg', or both polymer trend metrics.")
    if max_methods_per_figure < 1:
        raise ValueError("max_methods_per_figure must be positive.")
    available_methods = table["impact_category"].drop_duplicates().tolist()
    methods = available_methods if methods is None else list(dict.fromkeys(methods))
    unknown_methods = set(methods) - set(available_methods)
    if unknown_methods:
        raise ValueError(f"Requested methods are not in the calculated trend data: {sorted(unknown_methods)}")
    if not methods:
        raise ValueError("Select at least one calculated impact method.")
    missing_units = {method for method in methods if not units_by_method.get(method)}
    if missing_units:
        raise KeyError(f"Add LCIA units to dict_units for: {sorted(missing_units)}")

    table = table.copy()
    names = {
        "SSP2-PkBudg1000 - fc_nz - CL": "CL",
        "SSP2-PkBudg1000 - fc_nz - OCE": "OCE",
        **(scenario_names or {}),
    }
    scenarios = table["scenario"].drop_duplicates().tolist()
    labels = {scenario: names.get(scenario, scenario) for scenario in scenarios}
    for scenario in scenarios:
        if list(labels.values()).count(labels[scenario]) > 1:
            labels[scenario] = scenario  # Never collapse distinct cases to the same legend name.
    series_order = sorted(set(zip(table["model"], table["scenario"])))
    multiple_models = table["model"].nunique() > 1
    palette = sns.color_palette("colorblind", n_colors=len(series_order)) if len(series_order) <= 10 else sns.color_palette("husl", n_colors=len(series_order))
    styles = {series: (palette[i], ["-", "--", "-.", ":"][i % 4], ["o", "s", "^", "D", "v", "P"][i % 6])
              for i, series in enumerate(series_order)}
    if save:
        if output_dir is None:
            raise ValueError("Provide an output directory when save=True.")
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    rc = {
        "font.family": "sans-serif", "font.sans-serif": ["Arial", "DejaVu Sans"],
        "font.size": 9, "axes.labelsize": 9, "axes.titlesize": 10,
        "xtick.labelsize": 8, "ytick.labelsize": 8, "legend.fontsize": 9,
        "axes.linewidth": 0.8, "axes.grid": False, "axes.facecolor": "white",
        "figure.facecolor": "white", "pdf.fonttype": 42,
    }
    with mpl.rc_context(rc):
        for polymer in sorted(table["polymer"].unique()):
            product = table.loc[table["polymer"].eq(polymer)]
            if not product["production_kg"].gt(0).any():
                continue
            years = sorted(product["year"].unique())
            for page, start in enumerate(range(0, len(methods), max_methods_per_figure), 1):
                chunk = methods[start:start + max_methods_per_figure]
                fig, axes = plt.subplots(
                    len(chunk), len(metrics), figsize=(6.2 * len(metrics), 3.0 * len(chunk) + 1.5),
                    squeeze=False, sharex=True,
                )
                handles, legend_labels = {}, {}
                for row, method in enumerate(chunk):
                    method_data = product.loc[product["impact_category"].eq(method)]
                    for col, metric in enumerate(metrics):
                        ax = axes[row, col]
                        value_column, metric_title = metric_specs[metric]
                        for series in series_order:
                            subset = method_data.loc[
                                method_data["model"].eq(series[0]) & method_data["scenario"].eq(series[1])
                            ].set_index("year").sort_index().reindex(years)
                            if subset.empty or subset[value_column].notna().sum() == 0:
                                continue
                            color, linestyle, marker = styles[series]
                            label = f"{series[0]}: {labels[series[1]]}" if multiple_models else labels[series[1]]
                            line, = ax.plot(
                                years, subset[value_column], color=color, linestyle=linestyle,
                                marker=marker, linewidth=1.9, markersize=4.3, label=label,
                            )
                            handles[series], legend_labels[series] = line, label
                        panel = row * len(metrics) + col
                        letter = string.ascii_lowercase[panel] if panel < 26 else str(panel + 1)
                        ax.set_title(f"{letter}) {_polymer_trend_method_label(method)}", loc="left", fontweight="bold")
                        unit = units_by_method[method]
                        denominator = r"yr$^{-1}$" if metric == "annual" else r"kg polymer$^{-1}$"
                        ax.set_ylabel(f"{unit} {denominator}")
                        ax.set_xticks(years)
                        ax.ticklabel_format(axis="y", style="sci", scilimits=(-3, 4), useMathText=True)
                        ax.tick_params(direction="out", length=3, width=0.7)
                        ax.yaxis.get_offset_text().set_fontsize(8)
                        ax.grid(axis="y", color="#D4D8DC", linewidth=0.5, alpha=0.65)
                        ax.axhline(0, color="#6B7280", linewidth=0.7, linestyle=":", zorder=0)
                        ax.spines[["top", "right"]].set_visible(False)
                        if row == len(chunk) - 1:
                            ax.set_xlabel("Year")
                        if not ax.lines or not method_data[value_column].notna().any():
                            ax.text(0.5, 0.5, "No defined values", transform=ax.transAxes, ha="center", va="center", color="#6B7280")
                fig.suptitle(f"{polymer}: impacts over time", y=0.985, fontsize=14, fontweight="bold")
                legend_series = [series for series in series_order if series in handles]
                if legend_series:
                    fig.legend(
                        [handles[series] for series in legend_series],
                        [legend_labels[series] for series in legend_series],
                        loc="upper center", bbox_to_anchor=(0.5, 0.955),
                        ncol=min(4, len(legend_series)), frameon=False,
                        prop={"weight": "bold", "size": 9},
                    )
                for col, metric in enumerate(metrics):
                    fig.text((col + 0.5) / len(metrics), 0.905, metric_specs[metric][1],
                             ha="center", va="center", fontsize=11, fontweight="bold")
                fig.text(0.5, 0.018, "Signed net impacts. Gaps indicate zero-output intensity or unavailable results.",
                         ha="center", fontsize=8, color="#5B6470")
                fig.tight_layout(rect=(0, 0.04, 1, 0.875), h_pad=2.0, w_pad=2.5)
                if save:
                    slug = re.sub(r"[^a-z0-9]+", "_", polymer.lower()).strip("_")
                    stem = f"polymer_trends_{slug}_part_{page}"
                    for suffix in ("png", "pdf"):
                        target = output_dir / f"{stem}.{suffix}"
                        target = save_figure(fig, target, dpi=dpi, bbox_inches="tight", facecolor="white")
                        paths.append(target)
                if show:
                    plt.show()
                plt.close(fig)
    return paths
