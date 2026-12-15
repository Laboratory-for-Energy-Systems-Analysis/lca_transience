from pathlib import Path
import re
import numpy as np
import pandas as pd
import matplotlib as mpl
import matplotlib.pyplot as plt
from IPython.display import display
from config import save_figure
import math, textwrap
from matplotlib.patches import Patch

def scope_plot_data(raw, production, methods, stack_by="auto", top=6):
    """Keep signed contributions and normalize with the same region/year output."""
    keys = ["model", "scenario", "region", "year"]
    if not methods or len(set(methods)) != len(methods) or top < 1:
        raise ValueError("Select unique methods and at least one named contributor.")
    if "quantile" in raw or ("iteration" in raw and raw.iteration.nunique() > 1):
        raise ValueError("Use deterministic results; do not sum stochastic iterations.")
    if production.duplicated(keys + ["variable"]).any():
        raise ValueError("Production must contain one quantity per product and context.")
    output = production.groupby(keys).production_kg.sum()
    if not np.isfinite(output).all() or (output < 0).any():
        raise ValueError("Invalid production quantities.")
    frame = raw.merge(production[keys + ["variable"]], on=keys + ["variable"], how="inner", validate="many_to_one")
    frame = frame.loc[frame.impact_category.isin(methods)].copy()
    if not np.isfinite(frame.value).all():
        raise ValueError("Non-finite impact results.")
    column = ("variable" if production.variable.nunique() > 1 else "act_category") if stack_by == "auto" else stack_by
    if column not in frame:
        raise ValueError(f"Contribution column {column!r} is absent from the result export.")
    frame["contributor_original"] = frame[column].fillna("Unclassified").astype(str)
    # Rank by relative absolute contributions within each method, never by mixing units.
    scores = frame.assign(magnitude=frame.value.abs()).groupby(["impact_category", "contributor_original"]).magnitude.sum().unstack(fill_value=0)
    scores = scores.reindex(methods, fill_value=0)
    keep = scores.div(scores.sum(axis=1).replace(0, np.nan), axis=0).fillna(0).mean().nlargest(top).index
    frame["contributor"] = np.where(frame.contributor_original.isin(keep), frame.contributor_original,
                                     np.where(frame.value < 0, "Other credits", "Other burdens"))
    frame = frame.merge(output.rename("output_kg"), on=keys, validate="many_to_one")
    frame["impact_per_kg"] = frame.value / frame.output_kg.where(frame.output_kg > 0)
    return frame, output, column

def export_por_plot_data(raw, production, methods, units, directory):
    """Compact annual polymer summaries, rather than activity-level inventory rows."""
    context = ["model", "scenario", "region", "year"]
    selected = production[context + ["variable"]]
    if selected.duplicated().any():
        raise ValueError("Duplicate product demand contexts in PoR export.")
    part = raw.loc[raw.impact_category.isin(methods)].merge(selected, on=context + ["variable"], validate="many_to_one")
    if "quantile" in part or ("iteration" in part and part.iteration.nunique() > 1):
        raise ValueError("PoR summary exports require deterministic results.")
    if not np.isfinite(part.value).all():
        raise ValueError("Non-finite PoR summary results.")
    index = selected.merge(pd.DataFrame({"impact_category": methods}), how="cross")
    values = part.groupby(context + ["variable", "impact_category"], as_index=False).value.sum()
    data = index.merge(values, how="left", on=context + ["variable", "impact_category"], validate="one_to_one")
    data["value"] = data.value.fillna(0.)
    data["contributor"] = data.variable.str.replace(r"^EXT - \d+ - ", "", regex=True)
    keys = ["impact_category"] + context
    data["total"] = data.groupby(keys).value.transform("sum")
    data["unit"] = data.impact_category.map(units)
    if data.unit.isna().any():
        raise ValueError("Missing impact units in PoR summary export.")
    data = data[["impact_category", "unit", "scenario", "year", "contributor", "value", "total", "model", "region"]].sort_values(keys + ["contributor"])
    base = Path(directory) / "impacts_entire_system_port_of_rotterdam_raw_plot_data"
    base.parent.mkdir(parents=True, exist_ok=True)
    data.to_csv(base.with_suffix(".csv"), index=False)
    data.to_parquet(base.with_suffix(".parquet"), index=False, compression="snappy")
    with pd.ExcelWriter(base.with_suffix(".xlsx"), engine="xlsxwriter") as writer:
        data.to_excel(writer, sheet_name="all_data_long", index=False)
        data.drop_duplicates(keys)[keys + ["unit", "total"]].to_excel(writer, sheet_name="totals", index=False)
        for i, (method, group) in enumerate(data.groupby("impact_category", sort=False), 1):
            wide = group.pivot(index=context + ["unit"], columns="contributor", values="value").reset_index()
            wide.insert(0, "impact_category", method)
            # Numbered names stay unique even when long method names share a prefix.
            sheet = re.sub(r"[\[\]:*?/\\]", "_", f"{i:02d} {method}")[:31]
            wide.to_excel(writer, sheet_name=sheet, index=False)
    return data, [base.with_suffix(ext) for ext in (".csv", ".parquet", ".xlsx")]

def scope_contributor_label(value):
    value = re.sub(r"^EXT - \d+ - ", "", value)
    if value.startswith("steel_"): return value.removeprefix("steel_").replace("_", " ").upper()
    if value.startswith("FE_"):
        value = value.removeprefix("FE_")
        return {"PPP": "PP", "nylon": "Nylon 6,6", "polyols": "Polyols",
                "polyols_retrofit": "Polyols, retrofit", "polyols_lignin": "Polyols, lignin"}.get(value, value)
    return value

def scope_method_title(method):
    if method.startswith("RELICS - metals extraction - "):
        return "RELICS: " + method.rsplit(" - ", 1)[-1] + " extraction"
    metric = re.search(r"\((GWP\d+|GTP\d+)\)", method)
    if method.startswith("IPCC"):
        label = method.split(" - ")[0].split(" (")[0] + (" — " + metric[1] if metric else "")
        return label + (": biogenic CO₂" if "incl. biogenic CO2" in method else "") + (" + SLCFs" if "incl. SLCFs" in method else "")
    return " — ".join(method.split(" - ")[:2]) + (" (" + metric[1] + ")" if metric else "")

def plot_scope_impacts(raw, production, methods, units, directory, title, *, stack_by="auto", top=6, per_page=4,
                       metrics=("annual", "per_kg")):
    """One paginated plotting function for steel and polymers; no new LCA solve."""
    if per_page < 1 or not set(metrics) <= {"annual", "per_kg"}:
        raise ValueError("Use a positive page size and annual/per_kg metrics.")
    data, output, column = scope_plot_data(raw, production, methods, stack_by, top)
    directory = Path(directory); directory.mkdir(parents=True, exist_ok=True)
    data.to_csv(directory / "stacked_contributions.csv", index=False)
    contributors = sorted(data.contributor.unique(), key=lambda x: (x.startswith("Other"), x)) or ["Zero impact"]
    palette = ["#285D73", "#936B4A", "#537C6F", "#786585", "#A68B40", "#647E96", "#A8B3BA", "#A9C2B5"]
    colors = {name: palette[i % len(palette)] for i, name in enumerate(contributors)}
    style = {"font.size": 9, "axes.spines.top": False, "axes.spines.right": False,
             "axes.labelcolor": "#314653", "text.color": "#263C49", "svg.fonttype": "none", "pdf.fonttype": 42}
    paths = []
    for region in output.index.get_level_values("region").unique():
        regional_output = output.xs(region, level="region").sort_index()
        for metric in metrics:
            for start in range(0, len(methods), per_page):
                chunk = methods[start:start + per_page]; cols = min(2, len(chunk)); rows = math.ceil(len(chunk) / cols)
                with mpl.rc_context(style):
                    legend_height = .32 * math.ceil((len(contributors) + 1) / 3) + .15
                    height = 2.7 * rows + legend_height + .8
                    fig, axes = plt.subplots(rows, cols, figsize=(10.4, height), squeeze=False)
                    for ax, method in zip(axes.flat, chunk):
                        part = data.loc[data.region.eq(region) & data.impact_category.eq(method)]
                        values = part.groupby(["model", "scenario", "year", "contributor"]).value.sum().unstack("contributor")
                        values = values.reindex(index=regional_output.index, columns=contributors).fillna(0)
                        if metric == "per_kg": values = values.div(regional_output.where(regional_output > 0), axis=0)
                        x = np.arange(len(values)); positive = np.zeros(len(x)); negative = np.zeros(len(x))
                        for name in contributors:
                            amount = values[name].to_numpy()
                            ax.bar(x, amount, .68, bottom=np.where(amount >= 0, positive, negative), color=colors[name],
                                   edgecolor="white", linewidth=.3)
                            positive += np.nan_to_num(np.maximum(amount, 0)); negative += np.nan_to_num(np.minimum(amount, 0))
                        net = values.sum(axis=1, min_count=1)
                        ax.scatter(x, net, s=12, marker="D", color="#263238", zorder=4)
                        labels = [str(int(year)) for _, _, year in values.index]
                        ax.set_xticks(x, labels, rotation=45 if len(labels) > 8 else 0)
                        blocks = [(model, case) for model, case, _ in values.index]
                        for i in range(1, len(blocks)):
                            if blocks[i] != blocks[i-1]: ax.axvline(i-.5, color="#A9B3B9", lw=.7)
                        for block in dict.fromkeys(blocks):
                            positions = [i for i, b in enumerate(blocks) if b == block]
                            label = block[1].rsplit(" - ", 1)[-1]
                            ax.text(np.mean(positions), .97, label, transform=ax.get_xaxis_transform(),
                                    ha="center", va="top", fontsize=8, bbox=dict(facecolor="white", edgecolor="none", alpha=.8))
                        for i in np.flatnonzero(net.isna()): ax.text(i, .03, "n/a", transform=ax.get_xaxis_transform(), ha="center", fontsize=7)
                        ax.set_title(textwrap.fill(scope_method_title(method), 48), loc="left", weight="bold", fontsize=10, y=1.10, pad=2)
                        ax.set_ylabel(units.get(method, "method unit") + ("\nper year" if metric == "annual" else "\nper kg assessed output"))
                        ax.axhline(0, color="#85959E", lw=.6); ax.grid(axis="y", color="#E6EBEE", lw=.55); ax.set_axisbelow(True)
                        ax.ticklabel_format(axis="y", style="sci", scilimits=(-3, 4), useMathText=True)
                    for ax in list(axes.flat)[len(chunk):]: ax.set_visible(False)
                    handles = [Patch(facecolor=colors[c], label=textwrap.fill(textwrap.shorten(scope_contributor_label(c), 65), 32)) for c in contributors]
                    handles.append(mpl.lines.Line2D([], [], marker="D", ls="", color="#263238", label="Net impact", markersize=4))
                    fig.legend(handles=handles, loc="lower center", bbox_to_anchor=(.5, .02), ncol=3, frameon=False, fontsize=7)
                    fig.suptitle(f"{title} — {region}: " + ("annual impacts" if metric == "annual" else "impacts per kg assessed output"), x=.08, ha="left", fontsize=12, weight="bold")
                    fig.subplots_adjust(left=.09, right=.98, bottom=(legend_height+.4)/height, top=1-.8/height, hspace=.5, wspace=.32)
                    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{region}_{metric}_{start//per_page+1}")
                    for extension in ("png", "pdf", "svg"):
                        paths.append(save_figure(fig, directory / f"impacts_{slug}.{extension}", dpi=300, bbox_inches="tight"))
                    display(fig); plt.close(fig)
    return data, paths
