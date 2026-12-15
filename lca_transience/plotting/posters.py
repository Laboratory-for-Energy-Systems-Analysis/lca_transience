from datetime import datetime
from pathlib import Path
import importlib
import numpy as np
import pandas as pd
import matplotlib as mpl
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator, FuncFormatter, SymmetricalLogLocator
from IPython.display import Image, display
from config import FIGURES_DIR, save_figure
from scripts import por_poster_figures as poster_figures
# Change visual styling here. These settings override earlier seaborn styles.
POSTER_PALETTE = {
    "PET": "#357D99", "PVC": "#795B99", "Polyols": "#BC9229",
    "MDI": "#667B9B", "Nylon 6,6": "#AC6E54", "PP": "#789B7D",
    "Other assessed products": "#C3CDD8",
}
POSTER_STYLE = {
    "font.family": "DejaVu Sans", "font.size": 11.5,
    "axes.titlesize": 13, "axes.titleweight": "bold", "axes.labelsize": 11.5,
    "axes.facecolor": "white", "figure.facecolor": "white", "savefig.facecolor": "white",
    "axes.edgecolor": "#84919D", "axes.linewidth": 0.8,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": False, "axes.axisbelow": True,
    "text.color": "#202D3A", "axes.labelcolor": "#344454",
    "xtick.color": "#465666", "ytick.color": "#465666",
    "xtick.labelsize": 10.5, "ytick.labelsize": 10.5,
    "svg.fonttype": "none", "pdf.fonttype": 42,
}

def poster_method_label(method):
    if method == poster_figures.CLIMATE_METHOD:
        return "EF v3.1 GWP100"
    if method.startswith("IPCC 2021"):
        label = "IPCC 2021 GWP100"
        if "biogenic CO2" in method:
            label += ", including biogenic CO₂"
        if "SLCFs" in method:
            label += ", including SLCFs"
        return label
    return method

def poster_change_label(first, last):
    if first <= 0:
        return f"Net change {last-first:+.2f}"
    return f"{100 * (last / first - 1):+.0f}%".replace("-", "−")

def poster_footer(fig, data, *, geography_note=False):
    meta = data["presentation"]
    case = {
        "baseline": "Native metals baseline", "reference": "Reference metal shares",
        "high_recycling": "High recycling sensitivity", "moderate_recycling": "Moderate recycling sensitivity",
        "conservative": "Conservative recycling sensitivity", "primary_only": "Primary-only sensitivity",
    }.get(meta["recycling_case"], meta["recycling_case"].replace("_", " ").capitalize())
    if meta["preliminary"]:
        case += ". Preliminary results."
    if data["summary"].get("iteration") is not None:
        case += " Raw iteration " + data["summary"]["iteration"] + "."
    fig.text(.5, .080, case, ha="center", fontsize=9.2, color="#637383")
    if meta.get("show_climate_method", False):
        fig.text(.5, .045, poster_method_label(data["summary"]["climate_method"]),
                 ha="center", fontsize=8.8, color="#637383")
        versions = f"Inventory {meta['inventory_version']}; LCIA {meta['lcia_version']}"
        if meta.get("version_mismatch"):
            versions += " (version mismatch)"
        fig.text(.5, .008, versions + ". " + meta.get("carbon_accounting_note", ""),
                 ha="center", fontsize=7.8, color="#637383")
    
    #if geography_note:
    #    fig.text(.5, .130, "Location attribution uses inventory activity labels, including broad regions.",
    #             ha="center", fontsize=9.0, color="#637383")

def poster_export(fig, directory, stem):
    paths = []
    for extension in ("svg", "pdf", "png"):
        path = Path(directory) / f"{stem}.{extension}"
        print(f"Saving {path.name}", flush=True)
        path = save_figure(fig, path, dpi=360, bbox_inches="tight", pad_inches=.10)
        paths.append(str(path))
    fig.clear()
    return paths

def poster_clean_axes(ax, grid_axis):
    # Explicit resets prevent vertical-grid leakage from earlier notebook cells.
    ax.grid(False, which="both", axis="both")
    ax.set_facecolor("white")
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.tick_params(length=3.5, width=.7)
    ax.grid(True, axis=grid_axis, which="major", color="#E7EDF1", linewidth=.55)
    ax.set_axisbelow(True)
def draw_poster_annual_panel(ax, table, years, title, unit, *, show_net_total=False, title_size=None, scope_style=False):
    poster_clean_axes(ax, "y")
    palette = POSTER_PALETTE
    if scope_style:
        palette = {
            "MDI": "#285D73", "PET": "#936B4A", "PP": "#537C6F",
            "PVC": "#786585", "Polyols": "#A68B40", "Nylon 6,6": "#647E96",
            "Other assessed products": "#A8B3BA",
        }
        for side in ("left", "bottom"):
            ax.spines[side].set_color("#202020")
            ax.spines[side].set_linewidth(.7)
        ax.tick_params(labelsize=9, colors="#202020")
        ax.yaxis.label.set_size(10)
    positive = np.zeros(len(years))
    negative = np.zeros(len(years))
    for index, group in enumerate(table.columns):
        values = table[group].to_numpy(dtype=float)
        bottoms = np.where(values >= 0, positive, negative)
        colour = palette.get(group, mpl.colormaps["tab20"](index / 20))
        ax.bar(np.arange(len(years)), values, bottom=bottoms, width=.64,
               color=colour, edgecolor="white", linewidth=.5, zorder=3,
               label="PBS, PLA and PMMA" if group == "Other assessed products" else group)
        positive += np.maximum(values, 0)
        negative += np.minimum(values, 0)
    total = table.sum(axis=1).to_numpy(dtype=float)
    if scope_style and show_net_total:
        ax.scatter(np.arange(len(years)), total, s=15, marker="D", color="#263238", zorder=5)
    elif show_net_total:
        # Signed product subtotals can lie on either side of zero.
        # The diamonds locate the annual net total, not the stack top.
        ax.plot(np.arange(len(years)), total, color="#202D3A", marker="D",
                markersize=3.8, linewidth=1.0, zorder=5, label="_nolegend_")
    span = max(float(positive.max() - negative.min()), .01)
    low = float(negative.min())
    ax.set_ylim(low - .065 * span if low < 0 else 0, float(positive.max()) + .15 * span)
    ax.set_xlim(-.6, len(years) - .4)
    ax.set_xticks(np.arange(len(years)), years, rotation=0 if len(years) <= 7 else 35)
    ax.set_ylabel(unit, labelpad=9)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=6, steps=[1, 2, 2.5, 5, 10], min_n_ticks=4))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda value, position: f"{value:g}"))
    ax.set_title(title, loc="left", pad=10 if scope_style else 18, fontsize=title_size)
    if low < 0:
        ax.axhline(0, color="#84919D", linewidth=.8, zorder=2)
    if scope_style:
        return
    for endpoint in (0, len(years) - 1):
        label = ("Net " if (table.to_numpy() < 0).any() else "") + f"{total[endpoint]:.2f}"
        ax.text(endpoint, positive[endpoint] + .025 * span, label,
                ha="center", va="bottom", fontsize=12.3, fontweight="bold")
    ax.text(1, 1.045, poster_change_label(total[0], total[-1]), transform=ax.transAxes,
            ha="right", va="bottom", fontsize=18, color="#357D99", fontweight="bold")


def plot_poster_climate_output(data, directory, slug, footer):
    """Annual signed climate impacts and the matching output portfolio."""
    summary = data["summary"]
    years = summary["years"]
    presentation = data["presentation"]
    with mpl.rc_context(POSTER_STYLE):
        fig = Figure(figsize=(12.6, 6.1))
        FigureCanvasAgg(fig)
        axes = fig.subplots(1, 2, gridspec_kw={"wspace": .30})
        fig.subplots_adjust(left=.075, right=.985, bottom=.265, top=.855)
        fig.text(.075, .975, presentation["label"] + " scenario", fontsize=16, fontweight="bold", va="top")
        fig.text(.985, .975, f"{years[0]}–{years[-1]}", ha="right", va="top", fontsize=12, color="#637383")

        panels = [
            (axes[0], data["climate"], "a  Annual climate change impacts", "Mt CO₂-eq. per year"),
            (axes[1], data["output"], "b  Assessed annual product output", "Mt product per year"),
        ]
        for ax, table, title, unit in panels:
            draw_poster_annual_panel(
                ax, table, years, title, unit,
                show_net_total=ax is axes[0] and presentation.get("show_net_total", False),
            )

        handles, labels = axes[0].get_legend_handles_labels()
        fig.legend(handles, labels, loc="center", bbox_to_anchor=(.53, .165),
                   ncol=len(labels) if len(labels) <= 7 else 4, frameon=False,
                   fontsize=10.3, handlelength=1.15, handleheight=.8,
                   columnspacing=1.25, handletextpad=.5)
        poster_footer(fig, data)
        return poster_export(fig, directory, f"Figure_2_{slug}_climate_and_output")


def draw_poster_metal_panel(ax, indices, base, title="Metal extraction"):
    poster_clean_axes(ax, "x")
    names = [row["metal"] for row in indices]
    values = np.array([row["target_index"] for row in indices])
    ax.set_title(title, loc="left", pad=18)
    ax.axvline(100, color="#6A7A89", linewidth=1.0, linestyle=(0, (3, 3)), zorder=2)
    ax.barh(names, values, height=.56,
            color=["#AC6E54" if value > 100 else "#357D99" for value in values], zorder=3)
    ax.invert_yaxis()
    # A small reference-year value can produce an index of millions.
    # Fixed-step arange ticks would create millions of artists at export.
    # Keep ordinary indices linear and preserve zero/signed values when
    # a symmetric log axis is needed. Values and the reference stay intact.
    low = min(0., float(values.min()))
    high = max(100., float(values.max()))
    wide_range = max(abs(low), high) > 10_000
    if wide_range:
        ax.set_xscale("symlog", linthresh=100, linscale=1, base=10)
        transform = ax.xaxis.get_transform()
        inverse = transform.inverted()
        limits = transform.transform(np.array([low, high]))
        extent = float(limits[1] - limits[0])
        lower = float(inverse.transform(limits[0] - .02 * extent)) if low < 0 else 0.
        upper = float(inverse.transform(limits[1] + .20 * extent))
        locator = SymmetricalLogLocator(linthresh=100, base=10)
        locator.set_params(numticks=6)
    else:
        extent = high - low
        lower = low - .02 * extent if low < 0 else 0.
        upper = high + .20 * extent
        locator = MaxNLocator(nbins=6, min_n_ticks=3)
    ax.set_xlim(lower, upper)
    ax.xaxis.set_major_locator(locator)
    # Locator output is bounded, independently of the index magnitude.
    ticks = np.asarray(ax.get_xticks())
    ticks = ticks[(ticks >= lower) & (ticks <= upper)]
    if not wide_range:
        # Avoid adjacent labels such as 100 and 105 on ordinary axes.
        ticks = ticks[(ticks == 0) | (np.abs(ticks - 100) > .04 * (upper - lower))]
    ax.set_xticks(np.unique(np.r_[ticks, 0., 100.]))
    ax.xaxis.set_major_formatter(FuncFormatter(
        lambda value, position: f"{value:.0e}" if abs(value) >= 10_000 else f"{value:,.0f}"))
    scale_note = "\nLog scale beyond ±100" if wide_range else ""
    ax.set_xlabel(f"Annual extraction index, {base} = 100" + scale_note, labelpad=9)
    ax.tick_params(axis="y", length=0, labelsize=11.5, pad=8)
    for index, row in enumerate(indices):
        change = row["change_percent"]
        if abs(change) >= 10_000:
            pass
            #text = f"{values[index] / 100:,.0f}×"
            text = ""
        else:
            text = "≈0%" if abs(change) < .5 else f"{change:+.0f}%".replace("-", "−")
        # Point offsets remain stable on either scale and for signed bars.
        negative = values[index] < 0
        ax.annotate(text, xy=(values[index], index),
                    xytext=(-6 if negative else 6, 0), textcoords="offset points",
                    va="center", ha="right" if negative else "left",
                    fontsize=12, color="#202D3A", fontweight="bold")

def plot_poster_geography_metals(data, directory, slug, footer):
    """Annual characterised metal extraction; uncertain geography panel omitted."""
    summary = data["summary"]
    target, base = summary["target_year"], summary["base_year"]
    indices = summary["metal_indices"]
    if not indices:
        return []
    with mpl.rc_context(POSTER_STYLE):
        fig = Figure(figsize=(8.0, 5.7))
        FigureCanvasAgg(fig)
        ax = fig.subplots()
        fig.subplots_adjust(left=.20, right=.97, bottom=.24, top=.82)
        fig.text(.065, .975, data["presentation"]["label"] + " scenario", fontsize=16,
                 fontweight="bold", va="top")
        fig.text(.985, .975, str(target), ha="right", va="top", fontsize=12, color="#637383")

        draw_poster_metal_panel(ax, indices, base)
        poster_footer(fig, data)
        return poster_export(fig, directory, f"Figure_3_{slug}_geography_and_material_tradeoffs")


def plot_poster_biogenic_climate_output(data, directory, slug, footer):
    """Reuse the visible annual plotter, retaining all signed product totals."""
    annotated = dict(data)
    annotated["presentation"] = dict(data["presentation"],
        show_climate_method=True, show_net_total=True,
        carbon_accounting_note="Cradle-to-gate. Uptake included; use and end-of-life releases excluded.")
    return plot_poster_climate_output(annotated, directory, slug + "_biogenic_CO2", footer)


def plot_poster_combined(standard_manifest, biogenic_manifest):
    """Replot paired poster tables on four axes with a single output panel."""
    import json

    standard_path, biogenic_path = Path(standard_manifest), Path(biogenic_manifest)
    standard = json.loads(standard_path.read_text(encoding="utf-8"))
    biogenic = json.loads(biogenic_path.read_text(encoding="utf-8"))
    summary, sensitivity = standard["summary"], biogenic["summary"]
    for key in ("model", "scenario", "region", "years", "variables", "iteration"):
        if summary[key] != sensitivity[key]:
            raise ValueError(f"Combined poster inputs disagree on {key}.")
    for key in ("result_sha256", "package_sha256", "inventory_version", "lcia_version", "recycling_case"):
        if standard[key] != biogenic[key]:
            raise ValueError(f"Combined poster inputs disagree on {key}. Regenerate both from the same run.")
    if summary["climate_method"] == sensitivity["climate_method"]:
        raise ValueError("Combined poster requires two distinct climate methods.")

    years = summary["years"]
    def table(path, filename):
        frame = pd.read_csv(path.parent / filename, index_col="year")
        if frame.index.tolist() != years or not np.isfinite(frame.to_numpy()).all():
            raise ValueError(f"Invalid years or values in {path.parent / filename}.")
        return frame

    climate = table(standard_path, "climate_Mt_by_product_group.csv")
    climate_bio = table(biogenic_path, "climate_Mt_by_product_group.csv")
    output = table(standard_path, "output_Mt_by_product_group.csv")
    bio_output = table(biogenic_path, "output_Mt_by_product_group.csv")
    if not (climate.columns.equals(output.columns) and climate_bio.columns.equals(output.columns)):
        raise ValueError("Combined poster product groups differ between panels.")
    if not output.columns.equals(bio_output.columns) or not np.allclose(output, bio_output, rtol=1e-10, atol=1e-12):
        raise ValueError("Combined poster output differs between the two methods.")

    indices = summary["metal_indices"]
    if not indices:
        print("Combined poster skipped because metal extraction indicators were not selected.")
        return []

    case = summary["scenario"].split(" - ")[-1]
    label = "Carbon Looping" if case == "CL" else case
    with mpl.rc_context(POSTER_STYLE):
        fig = Figure(figsize=(11.6, 8.9))
        FigureCanvasAgg(fig)
        a, b, c, d = fig.subplots(2, 2).ravel()
        fig.subplots_adjust(left=.11, right=.98, bottom=.18, top=.89, wspace=.36, hspace=.43)
        fig.text(.11, .98, f"{label} scenario", fontsize=14, fontweight="bold", va="top")
        fig.text(.98, .98, f"{years[0]}–{years[-1]}", ha="right", va="top", fontsize=10, color="#637383")
        draw_poster_annual_panel(a, climate, years, "a Climate impacts", "Mt CO₂-eq. per year",
                                 show_net_total=True, title_size=11, scope_style=True)
        draw_poster_annual_panel(b, climate_bio, years, "b With biogenic and atmospheric CO₂¹", "Mt CO₂-eq. per year",
                                 show_net_total=True, title_size=11, scope_style=True)
        # Share the scale across the two climate panels, including any credits.
        limits = (min(a.get_ylim()[0], b.get_ylim()[0]), max(a.get_ylim()[1], b.get_ylim()[1]))
        a.set_ylim(*limits)
        b.set_ylim(*limits)
        draw_poster_annual_panel(c, output, years, "c  Assessed annual output", "Mt product per year",
                                 title_size=11, scope_style=True)
        draw_poster_metal_panel(d, indices, summary["base_year"], f"d  Metal extraction in {summary['target_year']}")
        d.title.set_size(11)
        d.xaxis.label.set_size(10)
        d.tick_params(labelsize=9)
        handles, labels = a.get_legend_handles_labels()
        handles.append(mpl.lines.Line2D([], [], marker="D", linestyle="none", color="#263238", markersize=4))
        labels.append("Net climate impact")
        fig.legend(handles, labels, loc="center", bbox_to_anchor=(.53, .087),
                   ncol=4, frameon=False, fontsize=9, columnspacing=1.15)
        fig.text(.53, .043, "a: EF v3.1 GWP100.  ¹ b: IPCC 2021 GWP100 including biogenic CO₂ and SLCFs.",
                 ha="center", fontsize=9, color="#637383")
        status = "Preliminary results. " if standard["preliminary"] or biogenic["preliminary"] else ""
        case_label = standard["recycling_case"].replace("_", " ")
        fig.text(.53, .018,
                 f"{status}"
                 "Cradle-to-gate; excludes use and end-of-life releases.",
                 ha="center", fontsize=8.5, color="#637383")
        return poster_export(fig, standard_path.parent, f"Figure_4_{case}_combined_poster")
