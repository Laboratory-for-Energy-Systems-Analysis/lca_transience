"""Regenerate the PoR poster figures from Pathways results and paired production.

Notebook entry point: regenerate_poster_figures(fp, pathways=p, output_dir=...).
CLI: python scripts/por_poster_figures.py --help

Reads only model outputs. Writes figures, aggregate plot data and provenance to
output_dir. Does not run premise/Pathways calculations or alter model inputs.
Dependencies: numpy, pandas, matplotlib; pyarrow for Pathways Parquet exports.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import warnings
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib as mpl
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

CLIMATE_METHOD = "EF v3.1 - climate change - global warming potential (GWP100)"
DEFAULT_METALS = ("Copper", "Titanium", "Nickel", "Cobalt")
PRODUCT_GROUPS = {
    "FE_PET": "PET", "FE_PVC": "PVC", "FE_MDI": "MDI",
    "FE_nylon": "Nylon 6,6", "FE_PPP": "PP",
    "FE_polyols": "Polyols", "FE_polyols_retrofit": "Polyols",
    "FE_polyols_lignin": "Polyols", "FE_PBS": "Other assessed products",
    "FE_PLA": "Other assessed products", "FE_PMMA": "Other assessed products",
}
COLOURS = {
    "PET": "#187F9A", "PVC": "#7A5B9A", "Polyols": "#C58A28",
    "MDI": "#557494", "Nylon 6,6": "#B7644E", "PP": "#749C7B",
    "Other assessed products": "#BCC7D0",
}
STYLE = {
    "font.family": "DejaVu Sans", "font.size": 11, "axes.labelsize": 11,
    "axes.titlesize": 12, "axes.titleweight": "bold",
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.edgecolor": "#73818C", "text.color": "#172733",
    "axes.labelcolor": "#172733", "xtick.color": "#344854",
    "ytick.color": "#344854", "svg.fonttype": "none", "pdf.fonttype": 42,
    "figure.facecolor": "white", "savefig.facecolor": "white",
}
KEYS = ["model", "scenario", "region", "year", "variable"]


def _sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _required(frame, columns, label):
    missing = set(columns) - set(frame.columns)
    if missing:
        raise ValueError(f"{label} is missing columns: {sorted(missing)}")


def _numeric(frame, column, label, *, integer=False):
    values = pd.to_numeric(frame[column], errors="raise")
    if not np.isfinite(values.to_numpy(dtype=float)).all():
        raise ValueError(f"{label}/{column} contains missing or non-finite values.")
    if integer and not np.equal(values, np.floor(values)).all():
        raise ValueError(f"{label}/{column} must contain whole years.")
    frame[column] = values.astype(int) if integer else values.astype(float)


def _mass_factor(unit):
    unit = str(unit).strip().lower().replace(" ", "")
    units = {
        "kg": 1., "kilogram": 1., "kg/yr": 1., "kg/year": 1.,
        "t": 1e3, "tonne": 1e3, "metricton": 1e3, "t/yr": 1e3, "t/year": 1e3,
        "kt": 1e6, "kt/yr": 1e6, "kt/year": 1e6,
        "mt": 1e9, "mt/yr": 1e9, "mt/year": 1e9,
    }
    if unit not in units:
        raise ValueError(f"Unsupported output mass unit {unit!r}; add an explicit conversion.")
    return units[unit]


def _package_data(package):
    """Read the package's own production resource; never read mutable input CSVs."""
    package = Path(package).resolve()
    with zipfile.ZipFile(package) as z:
        descriptors = [n for n in z.namelist() if n.rstrip("/").endswith("datapackage.json")]
        if len(descriptors) != 1:
            raise ValueError("Expected exactly one datapackage.json in the paired ZIP.")
        descriptor_path = descriptors[0]
        descriptor = json.loads(z.read(descriptor_path))
        resources = [r for r in descriptor.get("resources", []) if r.get("name") == "scenario_data"]
        if len(resources) != 1 or not isinstance(resources[0].get("path"), str):
            raise ValueError("Expected one scenario_data CSV resource in the paired ZIP.")
        resource = resources[0]["path"].replace("\\", "/")
        prefix = str(Path(descriptor_path).parent).replace("\\", "/")
        member = resource if prefix == "." else prefix + "/" + resource
        production = pd.read_csv(z.open(member))
        policy_member = "metal_steel_policy.json" if prefix == "." else prefix + "/metal_steel_policy.json"
        policy = json.loads(z.read(policy_member)) if policy_member in z.namelist() else {}
    info = {
        "package": str(package), "package_sha256": _sha256(package),
        "production_resource": member,
        "premise_version": descriptor.get("premise version", policy.get("premise_version")),
        "recycling_case": policy.get("nonferrous_case", "not recorded"),
    }
    return production.rename(columns={"variables": "variable", "pathway": "scenario",
                                      "value": "production_quantity"}), info


def _pathways_data(pathways):
    da = pathways.scenarios
    production = da.to_dataframe(name="production_quantity").reset_index().rename(
        columns={"variables": "variable", "pathway": "scenario"})
    units = da.attrs.get("units", {})
    production["unit"] = production["variable"].map(units)
    calculated = getattr(pathways, "lca_results", None)
    assessed = None if calculated is None else {
        name: calculated.coords[name].values.tolist()
        for name in ("model", "scenario", "region", "year", "variable", "impact_category")
        if name in calculated.coords
    }
    return production, assessed


def _resolve_one(values, requested, label):
    values = sorted(set(str(v) for v in values))
    if requested is None:
        if len(values) == 1:
            return values[0]
        raise ValueError(f"Select one {label}; available: {values}")
    if requested in values:
        return requested
    if label == "scenario":
        matches = [v for v in values if v.endswith(" - " + requested)]
        if len(matches) == 1:
            return matches[0]
    raise ValueError(f"No unique {label} for {requested!r}; available: {values}")


def _is_assessed(coords, row):
    return coords is not None and all(
        key in coords and row[key] in coords[key]
        for key in ("model", "scenario", "region", "year", "variable", "impact_category")
    )


def _delta(start, end):
    # A conventional percentage change is misleading for zero/negative baselines.
    return None if start <= 0 else 100. * (end / start - 1.)


def _change_label(start, end):
    delta = _delta(start, end)
    if delta is None:
        return f"Net change {end-start:+.2f}"
    return f"{delta:+.0f}%".replace("-", "−")


def prepare_poster_data(
    results, production, *, scenario="CL", model=None, region="NL", years=None,
    climate_method=CLIMATE_METHOD, metals=DEFAULT_METALS, external_index=1,
    selected_variables=None, assessed_coords=None, quantile=None, iteration=None,
    product_groups=None,
):
    """Validate a raw deterministic/scalar Pathways export and prepare plot tables.

    production is a long DataFrame with KEYS + production_quantity + unit.
    No interpolation is performed. Sparse omissions become zero only at zero
    output or when the calculation's assessed coordinates confirm the cell.
    """
    frame = results.copy()
    if "variable" not in frame and "variables" in frame:
        frame = frame.rename(columns={"variables": "variable"})
    if "scenario" not in frame and "pathway" in frame:
        frame = frame.rename(columns={"pathway": "scenario"})
    # Notebook reset_index() can add bookkeeping fields; they are not LCA axes.
    frame = frame.drop(columns=[c for c in ("index", "level_0", "__index_level_0__") if c in frame])
    _required(frame, KEYS + ["impact_category", "location", "value"], "Results")
    _required(production, KEYS + ["production_quantity", "unit"], "Production")
    production = production.copy()
    _numeric(production, "year", "Production", integer=True)
    for name in KEYS + ["impact_category"]:
        if frame[name].isna().any():
            raise ValueError(f"Results have missing {name} coordinates.")
    _numeric(frame, "value", "Results")
    _numeric(frame, "year", "Results", integer=True)
    if "quantile" in frame or quantile is not None:
        raise ValueError("Cannot sum contribution-level quantiles into a total median or percentile. "
                         "Use deterministic results, or sum raw Monte Carlo samples before computing quantiles.")
    extra_axes = set(frame) - set(KEYS + ["act_category", "location", "impact_category", "value", "iteration"])
    if extra_axes:
        raise ValueError(f"Unsupported result columns/axes {sorted(extra_axes)}; review their meaning before aggregation.")
    for dimension, selected in (("iteration", iteration),):
        if dimension not in frame:
            if selected is not None:
                raise ValueError(f"Requested {dimension} but the results have no such axis.")
            continue
        values = frame[dimension].dropna().unique()
        if selected is None and len(values) > 1:
            raise ValueError(f"Select one {dimension} explicitly; do not sum stochastic results: {values}")
        if selected is not None:
            frame = frame.loc[np.isclose(pd.to_numeric(frame[dimension]), selected)].copy()
            if frame.empty:
                raise ValueError(f"Selected {dimension} {selected} is unavailable.")

    model = _resolve_one(frame.model.unique(), model, "model")
    frame = frame.loc[frame.model.eq(model) & frame.region.eq(region)].copy()
    if frame.empty:
        raise ValueError(f"No results for demand region {region!r} and model {model!r}.")
    scenario = _resolve_one(frame.scenario.unique(), scenario, "scenario")
    frame = frame.loc[frame.scenario.eq(scenario)].copy()
    coords = [c for c in frame if c != "value"]
    if frame.duplicated(coords).any():
        raise ValueError("Duplicate full-coordinate result rows; refusing to double-count the export.")

    mapping = dict(PRODUCT_GROUPS if product_groups is None else product_groups)
    prefix = f"EXT - {external_index} - "
    candidates = [v for v in frame.variable.unique() if str(v).startswith(prefix + "FE")]
    active_candidates = [v for v in candidates if not str(v).startswith(prefix + "FE_CC_")
                         and v != prefix + "FE_PBR"]
    unknown = [v for v in active_candidates if v.removeprefix(prefix) not in mapping]
    if unknown:
        raise ValueError(f"Add explicit product grouping for new foreground variables: {unknown}")
    cohort_source = "explicit selected variables" if selected_variables is not None else "observed result variables"
    if selected_variables is None and assessed_coords is not None:
        selected_variables = assessed_coords.get("variable")
        cohort_source = "calculation coordinates"
    if selected_variables is not None:
        selected_unknown = [str(v) for v in selected_variables
            if str(v).startswith(prefix + "FE") and not str(v).startswith(prefix + "FE_CC_")
            and str(v) != prefix + "FE_PBR" and str(v).removeprefix(prefix) not in mapping]
        if selected_unknown:
            raise ValueError(f"Add explicit product grouping for selected foreground variables: {selected_unknown}")
    cohort = sorted(set(active_candidates if selected_variables is None else [
        str(v) for v in selected_variables if str(v).startswith(prefix)
        and str(v).removeprefix(prefix) in mapping
    ]))
    if not cohort:
        raise ValueError(f"No supported final-production variables for external index {external_index}.")
    frame = frame.loc[frame.variable.isin(cohort)].copy()
    available = (assessed_coords["year"] if assessed_coords and "year" in assessed_coords
                 else frame.year.unique())
    available = sorted(set(int(v) for v in available))
    years = available if years is None else sorted(set(int(v) for v in years))
    if len(years) < 2 or not set(years).issubset(available):
        raise ValueError(f"Select at least two actually calculated years from {available}; no interpolation is added.")
    methods = [climate_method] + ["RELICS - metals extraction - " + m for m in metals]
    if len(methods) != len(set(methods)):
        raise ValueError("Duplicate impact methods/metals selected.")
    available_methods = set(frame.impact_category.unique())
    if assessed_coords:
        available_methods.update(assessed_coords.get("impact_category", []))
    absent = set(methods) - available_methods
    if absent:
        raise ValueError(f"Requested methods not calculated: {sorted(absent)}. Set metals=() to omit metal indices.")
    frame = frame.loc[frame.year.isin(years) & frame.impact_category.isin(methods)].copy()

    prod = production.loc[production.model.eq(model) & production.scenario.eq(scenario)
                          & production.region.eq(region) & production.year.isin(years)
                          & production.variable.isin(cohort)].copy()
    _numeric(prod, "year", "Production", integer=True)
    _numeric(prod, "production_quantity", "Production")
    if prod.duplicated(KEYS).any():
        raise ValueError("Duplicate production coordinates; resolve the paired scenario source first.")
    if (prod.production_quantity < 0).any() or prod.unit.isna().any():
        raise ValueError("Production contains negative output or missing units.")
    prod["production_kg"] = prod.production_quantity * prod.unit.map(_mass_factor)
    expected = pd.MultiIndex.from_product([years, cohort], names=["year", "variable"])
    if not expected.isin(pd.MultiIndex.from_frame(prod[["year", "variable"]])).all():
        raise ValueError("Paired production does not cover every selected variable/year; do not combine unrelated runs.")
    group_by = lambda v: mapping[v.removeprefix(prefix)]
    prod["group"] = prod.variable.map(group_by)
    impacts = frame.groupby(["year", "variable", "impact_category"], dropna=False, sort=False).value.sum()
    expected_impacts = pd.MultiIndex.from_product([years, cohort, methods],
        names=["year", "variable", "impact_category"])
    joined = impacts.reindex(expected_impacts).rename("value").reset_index().merge(
        prod[["year", "variable", "production_kg", "group"]], on=["year", "variable"], validate="many_to_one")
    missing = joined.value.isna()
    unsupported = []
    for row in joined.loc[missing].to_dict("records"):
        context = dict(row, model=model, scenario=scenario, region=region)
        if row["production_kg"] != 0 and not _is_assessed(assessed_coords, context):
            unsupported.append((row["year"], row["variable"], row["impact_category"]))
    if unsupported:
        raise ValueError("Positive-output cells have no result or assessed-zero proof. "
                         "Use the notebook API with pathways=p, or provide assessed coordinates in --run-metadata. "
                         f"First missing cells: {unsupported[:4]}")
    joined.loc[missing, "value"] = 0.
    zero_vars = prod.loc[prod.production_kg.eq(0), ["year", "variable"]]
    on_zero = frame.merge(zero_vars, on=["year", "variable"], how="inner")
    if not on_zero.empty and (on_zero.value.abs() > 1e-10).any():
        raise ValueError("Nonzero impacts accompany zero production: check the result/package pairing.")
    joined["kg_CO2e_per_kg_product"] = np.where(
        joined.impact_category.eq(climate_method) & joined.production_kg.gt(0),
        joined.value / joined.production_kg.replace(0, np.nan), np.nan)

    present_groups = list(dict.fromkeys(mapping[v.removeprefix(prefix)] for v in cohort))
    order = [g for g in COLOURS if g in present_groups] + sorted(set(present_groups)-set(COLOURS))
    cc = joined.loc[joined.impact_category.eq(climate_method)].pivot_table(
        index="year", columns="group", values="value", aggfunc="sum").reindex(index=years, columns=order) / 1e9
    output = prod.pivot_table(index="year", columns="group", values="production_kg", aggfunc="sum").reindex(
        index=years, columns=order) / 1e9
    annual = joined.groupby(["year", "impact_category"], sort=False).value.sum().unstack("impact_category")
    indices = []
    for m in metals:
        method = "RELICS - metals extraction - " + m
        first, last = float(annual.loc[years[0], method]), float(annual.loc[years[-1], method])
        if first <= 0:
            raise ValueError(f"Cannot index {m}: its {years[0]} extraction baseline is not positive.")
        indices.append({"metal": m, "base_kg": first, "target_kg": last,
                        "target_index": 100. * last / first, "change_percent": _delta(first, last)})

    geo = frame.loc[frame.year.eq(years[-1]) & frame.impact_category.eq(climate_method)].copy()
    labels = geo.location.fillna("").astype(str).str.strip()
    unspecified = labels.str.lower().isin(["", "nan", "none", "unknown", "unspecified", "aggregated", "aggregate", "total"])
    geo["area"] = np.where(unspecified, "Unknown or aggregated location",
                           np.where(labels.eq(region), f"Activity label {region}", "Other location labels"))
    geography = geo.groupby("area").value.sum().reindex(
        [f"Activity label {region}", "Other location labels", "Unknown or aggregated location"], fill_value=0.)
    total = float(annual.loc[years[-1], climate_method])
    if not np.isclose(geography.sum(), total, rtol=1e-9, atol=1e-7):
        raise ValueError("Geographic attribution does not reconcile with the signed climate total.")
    # Rows can legitimately be absent for a proven all-zero climate result.
    summary = {
        "model": model, "scenario": scenario, "region": region, "years": years,
        "base_year": years[0], "target_year": years[-1], "variables": cohort,
        "variable_cohort_source": cohort_source, "climate_method": climate_method,
        "climate_base_Mt": float(cc.sum(axis=1).iloc[0]),
        "climate_target_Mt": float(cc.sum(axis=1).iloc[-1]),
        "output_base_Mt": float(output.sum(axis=1).iloc[0]),
        "output_target_Mt": float(output.sum(axis=1).iloc[-1]),
        "geography": {k: float(v) for k, v in geography.items()},
        "other_location_labels_signed_percent": None if total == 0 else float(geography["Other location labels"] / total * 100),
        "unknown_location_signed_percent": None if total == 0 else float(geography.iloc[-1] / total * 100),
        "metal_indices": indices,
        "iteration": (str(frame.iteration.iloc[0]) if "iteration" in frame and not frame.empty
                      else None if iteration is None else str(iteration)),
    }
    summary["climate_change_percent"] = _delta(summary["climate_base_Mt"], summary["climate_target_Mt"])
    summary["output_change_percent"] = _delta(summary["output_base_Mt"], summary["output_target_Mt"])
    return {"climate": cc, "output": output, "geography": geography,
            "product_impacts": joined, "production": prod, "annual": annual, "summary": summary}


def _figure(size):
    fig = Figure(figsize=size)
    FigureCanvasAgg(fig)  # No GUI and no changes to Jupyter's active backend.
    return fig


def _save(fig, directory, stem):
    from config import save_figure

    paths = []
    for ext in ("svg", "pdf", "png"):
        path = directory / f"{stem}.{ext}"
        actual = save_figure(fig, path, dpi=320, bbox_inches="tight", pad_inches=.1)
        paths.append(str(actual))
    fig.clear()
    return paths


def _method_label(method):
    if method == CLIMATE_METHOD:
        return "EF v3.1 GWP100"
    if method.startswith("IPCC 2021"):
        parts = ["IPCC 2021 GWP100"]
        if "biogenic CO2" in method:
            parts.append("including biogenic CO₂")
        if "SLCFs" in method:
            parts.append("including SLCFs")
        return ", ".join(parts)
    return method


def _plot_workflow(data, directory, label, slug, footer):
    years = data["summary"]["years"]
    fig = _figure((11.3, 2.8)); ax = fig.subplots()
    ax.set(xlim=(0, 12), ylim=(0, 3)); ax.axis("off")
    steps = [(.1, "1  Describe the transition", "ITOM " + label,
              "Technologies, production and trade"),
             (4.1, "2  Build the supply chains", "IAMC and inventory mapping",
              "Cluster processes and regional suppliers"),
             (8.1, "3  Assess the consequences", "premise, Pathways and Brightway",
              "Climate, resource extraction and location")]
    for x, title, sub, detail in steps:
        ax.add_patch(FancyBboxPatch((x, 1.1), 3.65, 1.65, boxstyle="round,pad=.045,rounding_size=.08",
                                   linewidth=1.1, edgecolor="#B2C3CE", facecolor="#F2F7FA"))
        ax.text(x+.17, 2.42, title, fontsize=11.3, fontweight="bold", va="center")
        ax.text(x+.17, 1.96, sub, fontsize=10, va="center")
        ax.text(x+.17, 1.5, detail, fontsize=8.4, va="center")
    for x in (3.8, 7.8):
        ax.add_patch(FancyArrowPatch((x, 1.93), (x+.25, 1.93), arrowstyle="-|>",
                                    mutation_scale=15, color="#187F9A", linewidth=1.5))
    ax.text(6, .57, "Prospective supply chains include energy, materials, infrastructure and imports",
            ha="center", fontsize=11, color="#36576C")
    ax.text(6, .17, f"{years[0]}–{years[-1]}. Method schematic. Quantities appear in the result figures.",
            ha="center", fontsize=9.3, color="#526978")
    return _save(fig, directory, f"Figure_1_{slug}_modelling_workflow")


def _plot_totals(data, directory, slug, footer):
    fig = _figure((11.3, 5.0)); axs = fig.subplots(1, 2, gridspec_kw={"wspace": .31})
    years = data["summary"]["years"]
    for ax, frame, title, ylabel in [
        (axs[0], data["climate"], "a  Annual climate footprint", "Mt CO₂-eq per year"),
        (axs[1], data["output"], "b  Assessed product output", "Mt product per year")]:
        positive, negative = np.zeros(len(years)), np.zeros(len(years))
        for i, group in enumerate(frame):
            values = frame[group].to_numpy()
            bottom = np.where(values >= 0, positive, negative)
            colour = COLOURS.get(group, mpl.colormaps["tab20"](i/20))
            ax.bar(np.arange(len(years)), values, bottom=bottom, width=.66, color=colour,
                   label=group, linewidth=.4, edgecolor="white", zorder=3)
            positive += np.maximum(values, 0); negative += np.minimum(values, 0)
        totals = frame.sum(axis=1).to_numpy()
        span = max(float(positive.max()-negative.min()), .01)
        lower = float(negative.min())
        ax.set_ylim(lower-.06*span if lower < 0 else 0., float(positive.max())+.18*span)
        ax.set_xticks(np.arange(len(years)), years, rotation=45, ha="right")
        ax.set_ylabel(ylabel); ax.set_title(title, loc="left", pad=15)
        ax.axhline(0, color="#73818C", linewidth=.7)
        ax.grid(axis="y", color="#E3E9EC", linewidth=.7, zorder=0)
        for j in (0, len(years)-1):
            prefix = "Net " if (frame.to_numpy() < 0).any() else ""
            ax.text(j, positive[j]+.025*span, prefix + f"{totals[j]:.2f}", ha="center",
                    fontsize=11.5, fontweight="bold")
        ax.text(.98, .97, _change_label(totals[0], totals[-1]), transform=ax.transAxes,
                ha="right", va="top", fontsize=17, color="#187F9A", fontweight="bold")
    handles, labels = axs[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=min(4, len(labels)),
               bbox_to_anchor=(.5, -.025), frameon=False, fontsize=10,
               handlelength=1.1, columnspacing=1.5)
    fig.text(.5, -.07, _method_label(data["summary"]["climate_method"]), ha="center", fontsize=8.1, color="#526978")
    fig.text(.5, -.12, footer, ha="center", fontsize=8.1, color="#526978")
    fig.subplots_adjust(bottom=.23, top=.9, left=.08, right=.98)
    return _save(fig, directory, f"Figure_2_{slug}_climate_and_output")


def _plot_tradeoffs(data, directory, slug, footer):
    summary = data["summary"]; target = summary["target_year"]; base = summary["base_year"]
    indices = summary["metal_indices"]
    if not indices:
        return []
    fig = _figure((7.0, 4.6))
    ax = fig.subplots()
    names = [r["metal"] for r in indices]; values = [r["target_index"] for r in indices]
    ax.set_title(f"Metal extraction in {target}", loc="left", pad=17)
    ax.barh(names, values, color=["#B7644E" if v>100 else "#187F9A" for v in values], height=.55, zorder=3)
    ax.invert_yaxis(); ax.axvline(100, color="#526978", linewidth=1.1, linestyle="--")
    span = max(100., max(values))-min(0., min(values))
    ax.set_xlim(min(0., min(values))-.02*span, max(100., max(values))+.25*span)
    ax.set_xlabel(f"Index {base} = 100"); ax.grid(axis="x", color="#E3E9EC", zorder=0)
    for j, row in enumerate(indices):
        change = row["change_percent"]
        text = "~0%" if abs(change)<.5 else f"{change:+.0f}%".replace("-", "−")
        inside = 0 < values[j] < 100
        ax.text(values[j]-.025*span if inside else values[j]+.025*span, j, text,
                ha="right" if inside else "left", va="center", fontsize=11,
                color="white" if inside else "#172733", fontweight="bold")
    fig.subplots_adjust(bottom=.2, top=.87, left=.20, right=.98)
    fig.text(.5, -.13, _method_label(summary["climate_method"]) + "\n" + footer,
             ha="center", fontsize=7.8, color="#526978")
    return _save(fig, directory, f"Figure_3_{slug}_geography_and_material_tradeoffs")


def regenerate_poster_figures(
    results, *, pathways=None, package=None, production=None, run_metadata=None,
    output_dir="figs/poster_CL", scenario="CL", model=None, region="NL", years=None,
    climate_method=CLIMATE_METHOD, metals=DEFAULT_METALS, external_index=1,
    selected_variables=None, assessed_coords=None, inventory_version=None,
    lcia_version=None, recycling_case=None, preliminary=True, quantile=None, iteration=None,
    product_groups=None, figure_plotters=None,
):
    """Write all three poster figures and return their paths plus calculated values.

    Preferred notebook use: pass raw exported results (path or DataFrame) and
    pathways=p immediately after p.calculate()/p.export_results(). CLI use reads
    production from the explicitly paired package ZIP. run_metadata may be a
    dict/JSON with assessed_coords, inventory_version and lcia_version.
    figure_plotters optionally supplies plotting callables visible in a notebook;
    each receives data, output directory, scenario slug and source footer.
    """
    if pathways is not None and production is not None:
        raise ValueError("Use pathways=p or an explicit production table, not both.")
    if run_metadata is None:
        info = {}
    elif isinstance(run_metadata, (str, Path)):
        info = json.loads(Path(run_metadata).read_text(encoding="utf-8"))
    else:
        info = dict(run_metadata)
    metadata = {"created_utc": datetime.now(timezone.utc).isoformat(),
                "pairing": "Explicit user-supplied result and production sources; no automatic latest-file selection"}
    if isinstance(results, (str, Path)):
        source = Path(results).resolve()
        frame = pd.read_parquet(source)
        metadata.update(result_file=str(source), result_sha256=_sha256(source))
    else:
        frame = results.copy()
        metadata["result_file"] = "in-memory DataFrame"
    package_prod = None
    if pathways is not None:
        production, inferred_coords = _pathways_data(pathways)
        assessed_coords = assessed_coords if assessed_coords is not None else inferred_coords
        if package is None and isinstance(getattr(pathways, "datapackage", None), (str, Path)):
            package = pathways.datapackage
        lcia_version = lcia_version or getattr(pathways, "ei_version", None)
        metadata["production_source"] = "live Pathways scenarios and calculation coordinates"
    if package is not None:
        package_prod, package_info = _package_data(package)
        metadata.update(package_info)
    if production is None:
        production = package_prod
        metadata["production_source"] = "paired package scenario_data resource"
    if production is None:
        raise ValueError("Pass pathways=p, package=paired_zip, or an explicit production table.")
    assessed_coords = assessed_coords if assessed_coords is not None else info.get("assessed_coords")
    selected_variables = selected_variables if selected_variables is not None else info.get("selected_variables")
    inventory_version = inventory_version or info.get("inventory_version")
    lcia_version = lcia_version or info.get("lcia_version")
    def recorded(value):
        return value is not None and str(value).strip().lower() not in ("", "unknown", "not recorded", "none")
    for field in ("result_sha256", "package_sha256"):
        if info.get(field) and info[field] != metadata.get(field):
            raise ValueError(f"Run metadata {field} does not match the supplied source; do not reuse metadata from another run.")
    case_values = [v for v in (recycling_case, info.get("recycling_case"), metadata.get("recycling_case")) if recorded(v)]
    if len(set(str(v) for v in case_values)) > 1:
        raise ValueError(f"Conflicting recycling case labels in arguments/metadata/package: {case_values}")
    recycling_case = case_values[0] if case_values else "not recorded"
    mismatch = bool(inventory_version and lcia_version and str(inventory_version) != str(lcia_version))
    if mismatch:
        warnings.warn(f"Inventory version {inventory_version} differs from LCIA-factor version {lcia_version}.")
    if not preliminary and (mismatch or not inventory_version or not lcia_version):
        raise ValueError("A final label requires explicit agreeing inventory/LCIA versions; this is not an independent scientific validation.")
    data = prepare_poster_data(frame, production, scenario=scenario, model=model, region=region,
        years=years, climate_method=climate_method, metals=metals, external_index=external_index,
        selected_variables=selected_variables, assessed_coords=assessed_coords,
        quantile=quantile, iteration=iteration, product_groups=product_groups)
    summary = data["summary"]
    short = summary["scenario"].split(" - ")[-1]
    label = "Carbon Looping" if short == "CL" else short
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", short)
    status = "Preliminary" if preliminary else ""
    footer_details = [status + " results" if status else None,
        "iteration " + summary["iteration"] if summary["iteration"] is not None else None,
        f"Inventory {inventory_version or 'not recorded'}, LCIA {lcia_version or 'not recorded'}"]
    footer = label + ", " + str(recycling_case).replace("_", " ") + ".\n" + ". ".join(
        value for value in footer_details if value) + "."
    data["presentation"] = {
        "label": label, "recycling_case": str(recycling_case), "preliminary": preliminary,
        "inventory_version": inventory_version, "lcia_version": lcia_version,
        "version_mismatch": mismatch,
    }
    out = Path(output_dir).resolve(); out.mkdir(parents=True, exist_ok=True)
    with mpl.rc_context(STYLE):
        if figure_plotters is None:
            files = _plot_workflow(data, out, label, slug, footer)
            files += _plot_totals(data, out, slug, footer)
            files += _plot_tradeoffs(data, out, slug, footer)
        else:
            files = []
            for plotter in figure_plotters:
                files += list(plotter(data, out, slug, footer))
    data["climate"].to_csv(out / "climate_Mt_by_product_group.csv")
    data["output"].to_csv(out / "output_Mt_by_product_group.csv")
    data["product_impacts"].to_csv(out / "product_impacts_and_intensities.csv", index=False)
    data["production"].to_csv(out / "paired_production.csv", index=False)
    data["annual"].to_csv(out / "annual_indicator_totals.csv")
    data["geography"].rename("value_kg_CO2e").to_csv(out / "geographic_attribution.csv")
    pd.DataFrame(summary["metal_indices"]).to_csv(out / "metal_indices.csv", index=False)
    metadata.update({
        "inventory_version": inventory_version, "lcia_version": lcia_version,
        "version_mismatch": mismatch, "recycling_case": recycling_case,
        "preliminary": preliminary, "quantile": quantile, "iteration": iteration,
        "assessed_coords": assessed_coords,
        "interpretation": [
            "Sum signed annual contributions across activity categories and locations.",
            "Output uses the same variable cohort and years; quantities are converted explicitly to kilograms.",
            "No interpolation, avoided-production credit, impact recalculation or input modification is added.",
            "Location labels include broad regions; other labels do not establish physical emissions outside the port or NL.",
            "RELICS results measure characterised resource extraction, not total metal purchases.",
            "Impact-unit convention: selected climate method kg CO2-eq, selected RELICS methods kg resource.",
        ],
        "summary": summary,
    })
    manifest = out / "poster_run_manifest.json"
    manifest.write_text(json.dumps(metadata, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    return {"figures": files, "manifest": str(manifest), "summary": summary}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", required=True, type=Path, help="Raw Pathways Parquet .gzip export")
    parser.add_argument("--package", required=True, type=Path, help="Explicitly paired Pathways package ZIP")
    parser.add_argument("--output", type=Path, default=Path("figs/poster_CL"))
    parser.add_argument("--scenario", default="CL", help="Exact scenario or unambiguous trailing CL/OCE label")
    parser.add_argument("--model")
    parser.add_argument("--region", default="NL", help="Demand region, not supplier-location filter")
    parser.add_argument("--years", nargs="+", type=int)
    parser.add_argument("--variables", nargs="+", help="Exact calculated final-production variable names")
    parser.add_argument("--external-index", type=int, default=1)
    parser.add_argument("--climate-method", default=CLIMATE_METHOD)
    parser.add_argument("--metals", nargs="*", default=list(DEFAULT_METALS), help="Empty list omits metal indices")
    parser.add_argument("--run-metadata", type=Path, help="Optional calculation manifest including assessed_coords")
    parser.add_argument("--inventory-version")
    parser.add_argument("--lcia-version")
    parser.add_argument("--recycling-case")
    parser.add_argument("--iteration", type=int)
    parser.add_argument("--final-label", action="store_true", help="Remove preliminary label after your validation")
    args = parser.parse_args(argv)
    result = regenerate_poster_figures(args.results, package=args.package, output_dir=args.output,
        scenario=args.scenario, model=args.model, region=args.region, years=args.years,
        climate_method=args.climate_method, metals=args.metals, external_index=args.external_index,
        selected_variables=args.variables, run_metadata=args.run_metadata,
        inventory_version=args.inventory_version, lcia_version=args.lcia_version,
        recycling_case=args.recycling_case, preliminary=not args.final_label,
        iteration=args.iteration)
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    # Direct script execution otherwise places only scripts/ on sys.path.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    main()
