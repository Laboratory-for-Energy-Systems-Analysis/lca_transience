from pathlib import Path
import re
import numpy as np
import pandas as pd
import matplotlib as mpl
import matplotlib.pyplot as plt
from IPython.display import display
import textwrap
from matplotlib.patches import Patch


def regional_plots(
    *,
    FIGURE_DIR,
    IMPACT_UNITS,
    SAVE_FIGURES,
    SCENARIO_NAMES,
    SCOPE_COLORS,
    SCOPE_HATCHES,
    SCOPE_ORDER,
    assessment_region,
):
    """Bind the selected region and settings for this run only."""
    mpl.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["Arial", "DejaVu Sans"],
            "font.size": 8,
            "axes.titlesize": 9,
            "axes.labelsize": 8,
            "axes.linewidth": 0.7,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "xtick.labelsize": 7,
            "ytick.labelsize": 7,
            "xtick.major.width": 0.7,
            "ytick.major.width": 0.7,
            "legend.fontsize": 7,
            "legend.frameon": False,
            "figure.dpi": 130,
            "savefig.dpi": 300,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
        }
    )

    def scenario_label(value):
        if value in SCENARIO_NAMES:
            return SCENARIO_NAMES[value]
        match = re.search(r"(?:^| - )(CL|OCE)$", str(value))
        return match.group(1) if match else str(value)

    def scenario_sort_key(value):
        label = scenario_label(value)
        preferred = {"CL": 0, "OCE": 1}
        return preferred.get(label, 99), label

    def impact_label(value, include_method=True):
        raw = str(value)
        if raw.startswith("EF v3.1 - " ):
            method, core = "EF v3.1", raw.removeprefix("EF v3.1 - " )
        elif raw.startswith("IPCC 2021 (incl. biogenic CO2) - " ):
            method, core = "IPCC 2021 incl. biogenic CO$_2$", raw.removeprefix("IPCC 2021 (incl. biogenic CO2) - " )
        elif raw.startswith("RELICS - metals extraction - " ):
            method, core = "RELICS", "metal extraction · " + raw.removeprefix("RELICS - metals extraction - " )
        else:
            method, core = "", raw
        core = core.replace(" - global warming potential (GWP100)", " (GWP100)")
        core = core.replace(" - comparative toxic unit for ecosystems (CTUe)", " (CTUe)")
        core = core.replace(" - comparative toxic unit for human (CTUh)", " (CTUh)")
        core = core.replace(" - accumulated exceedance (AE)", " (AE)")
        return f"{method} · {core}" if include_method and method else core

    def choose_scale(values, impact):
        max_abs = float(np.nanmax(np.abs(values))) if len(values) else 0.0
        unit = IMPACT_UNITS.get(impact, "impact units")
        if "climate change" in impact.lower() and "kg CO" in unit and max_abs >= 1e8:
            return 1e9, "Mt CO$_2$-eq."
        for factor, exponent in ((1e12, 12), (1e9, 9), (1e6, 6), (1e3, 3)):
            if max_abs >= factor:
                return factor, f"{unit} × 10$^{exponent}$"
        return 1.0, unit

    def signed_stacked_bars(ax, x, values_by_scope, width=0.72):
        positive_bottom = np.zeros(len(x), dtype=float)
        negative_bottom = np.zeros(len(x), dtype=float)
        for scope in SCOPE_ORDER:
            values = np.asarray(values_by_scope.get(scope, np.zeros(len(x))), dtype=float)
            bottom = np.where(values >= 0, positive_bottom, negative_bottom)
            ax.bar(
                x,
                values,
                width=width,
                bottom=bottom,
                color=SCOPE_COLORS[scope],
                hatch=SCOPE_HATCHES[scope],
                edgecolor="white",
                linewidth=0.35,
                zorder=2,
            )
            positive_bottom += np.where(values >= 0, values, 0)
            negative_bottom += np.where(values < 0, values, 0)
        return positive_bottom, negative_bottom

    def save_figure(fig, stem):
        if not SAVE_FIGURES:
            return
        FIGURE_DIR.mkdir(parents=True, exist_ok=True)
        fig.savefig(FIGURE_DIR / f"{stem}.png", bbox_inches="tight")
        fig.savefig(FIGURE_DIR / f"{stem}.pdf", bbox_inches="tight")

    legend_handles = [
        Patch(
            facecolor=SCOPE_COLORS[s], edgecolor="white",
            hatch=SCOPE_HATCHES[s], label=s,
        )
        for s in SCOPE_ORDER
    ]
    net_total_handle = mpl.lines.Line2D(
        [], [], color="#222222", marker="o", markersize=3.5,
        linewidth=1.0, label="Net total",
    )


    def plot_timeline(scope_df, FOCUS_IMPACT):
        plot_data = scope_df.loc[scope_df["impact_category"].eq(FOCUS_IMPACT)].copy()
        scenarios = sorted(plot_data["scenario"].drop_duplicates(), key=scenario_sort_key)
        years = sorted(plot_data["year"].unique())
        scale, scaled_unit = choose_scale(plot_data["value"].to_numpy(), FOCUS_IMPACT)

        fig, axes = plt.subplots(
            1, len(scenarios),
            figsize=(3.55 * len(scenarios), 3.25),
            sharey=True,
            squeeze=False,
        )

        for panel, (ax, scenario) in enumerate(zip(axes.flat, scenarios)):
            subset = plot_data.loc[plot_data["scenario"].eq(scenario)]
            pivot = (
                subset.pivot_table(
                    index="year", columns="burden_location", values="value",
                    aggfunc="sum", observed=True, fill_value=0,
                )
                .reindex(index=years, columns=SCOPE_ORDER, fill_value=0)
                / scale
            )
            x = np.arange(len(years))
            signed_stacked_bars(ax, x, {scope: pivot[scope].to_numpy() for scope in SCOPE_ORDER})
            net_total = pivot.sum(axis=1).to_numpy()
            ax.plot(
                x, net_total, color="#222222", marker="o", markersize=3.2,
                linewidth=0.9, zorder=4,
            )
            ax.axhline(0, color="#333333", linewidth=0.7, zorder=3)
            ax.set_xticks(x, years, rotation=45, ha="right")
            ax.set_title(scenario_label(scenario), fontweight="bold", pad=6)
            ax.set_xlabel("Year")
            ax.grid(axis="y", color="#D9D9D9", linewidth=0.5)
            ax.set_axisbelow(True)
            ax.yaxis.set_major_locator(mpl.ticker.MaxNLocator(5))
            ax.text(-0.12, 1.03, chr(97 + panel), transform=ax.transAxes, fontweight="bold")

        axes.flat[0].set_ylabel(scaled_unit)
        fig.suptitle(f"{impact_label(FOCUS_IMPACT)} · {assessment_region} demand", fontsize=10, fontweight="bold", y=1.02)
        fig.legend(
            handles=legend_handles + [net_total_handle],
            loc="lower center", bbox_to_anchor=(0.5, -0.10),
            ncol=2, columnspacing=1.2, handlelength=1.5,
        )
        fig.tight_layout(rect=(0, 0.09, 1, 1))
        save_figure(fig, "regional_impacts_over_time")
        plt.show()


    def plot_composition(scope_df, FOCUS_YEAR):
        heat = scope_df.loc[scope_df["year"].eq(FOCUS_YEAR)].copy()
        if heat.empty:
            raise ValueError(f"FOCUS_YEAR {FOCUS_YEAR} is not available in the results.")

        heat["absolute_value"] = heat["value"].abs()
        denominator = heat.groupby(
            ["scenario", "impact_category"], observed=True
        )["absolute_value"].transform("sum")
        heat["gross_absolute_share"] = np.divide(
            heat["absolute_value"],
            denominator,
            out=np.zeros(len(heat), dtype=float),
            where=denominator.ne(0),
        )
        heat["signed_gross_share"] = np.sign(heat["value"]) * heat["gross_absolute_share"]

        # Preserve the method order from the Pathways export; impacts use different units,
        # so ranking categories by their numerical totals would not be meaningful.
        impact_order = heat["impact_category"].drop_duplicates().tolist()
        wrapped_labels = [textwrap.fill(impact_label(i, include_method=False), width=42) for i in impact_order]
        scenario_order = sorted(heat["scenario"].drop_duplicates(), key=scenario_sort_key)

        fig, axes = plt.subplots(
            1, len(scenario_order),
            figsize=(3.25 * len(scenario_order) + 2.4, max(4.2, 0.36 * len(impact_order))),
            sharey=True,
            squeeze=False,
        )

        for panel, (ax, scenario) in enumerate(zip(axes.flat, scenario_order)):
            matrix = (
                heat.loc[heat["scenario"].eq(scenario)]
                .pivot_table(
                    index="impact_category", columns="burden_location",
                    values="gross_absolute_share", observed=True, fill_value=0,
                )
                .reindex(index=impact_order, columns=SCOPE_ORDER, fill_value=0)
            )
            signed_matrix = (
                heat.loc[heat["scenario"].eq(scenario)]
                .pivot_table(
                    index="impact_category", columns="burden_location",
                    values="signed_gross_share", observed=True, fill_value=0,
                )
                .reindex(index=impact_order, columns=SCOPE_ORDER, fill_value=0)
            )
            image = ax.imshow(
                matrix.to_numpy(), cmap="Blues", vmin=0, vmax=1,
                aspect="auto", interpolation="nearest",
            )
            for row in range(matrix.shape[0]):
                for column in range(matrix.shape[1]):
                    value = matrix.iat[row, column]
                    signed_value = signed_matrix.iat[row, column]
                    sign = "−" if signed_value < 0 else "+" if signed_value > 0 else ""
                    ax.text(
                        column, row, f"{sign}{value:.0%}", ha="center", va="center",
                        fontsize=6.5, color="white" if value >= 0.58 else "#222222",
                    )
            ax.set_xticks(
                range(len(SCOPE_ORDER)),
                [f"{assessment_region}\nlabelled", "Other country\nlabels", "Aggregate /\nunresolved"],
            )
            ax.set_yticks(range(len(impact_order)), wrapped_labels)
            ax.set_title(scenario_label(scenario), fontweight="bold", pad=6)
            ax.tick_params(length=0)
            ax.set_xticks(np.arange(-0.5, len(SCOPE_ORDER), 1), minor=True)
            ax.set_yticks(np.arange(-0.5, len(impact_order), 1), minor=True)
            ax.grid(which="minor", color="white", linewidth=0.8)
            ax.tick_params(which="minor", bottom=False, left=False)
            for spine in ax.spines.values():
                spine.set_visible(False)
            ax.text(-0.12, 1.02, chr(97 + panel), transform=ax.transAxes, fontweight="bold")

        fig.subplots_adjust(
            left=0.39 if len(scenario_order) > 1 else 0.52, right=0.88,
            bottom=0.14, top=0.87, wspace=0.28,
        )
        colorbar_ax = fig.add_axes([0.91, 0.24, 0.014, 0.50])
        colorbar = fig.colorbar(image, cax=colorbar_ax)
        colorbar.set_label("Share of gross absolute contribution")
        colorbar.ax.yaxis.set_major_formatter(mpl.ticker.PercentFormatter(1.0))
        fig.suptitle(
            f"Geographic composition of impacts in {FOCUS_YEAR}",
            fontsize=10, fontweight="bold", y=0.97,
        )
        fig.text(
            0.64, 0.91, "Colour = magnitude; + burden; − credit",
            ha="center", va="center", fontsize=7, color="#444444",
        )
        save_figure(fig, f"regional_impact_composition_{FOCUS_YEAR}")
        plt.show()

    return (
        plot_timeline,
        plot_composition,
        scenario_label,
        choose_scale,
    )
