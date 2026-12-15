from pathlib import Path
import re
import numpy as np
import pandas as pd
import matplotlib as mpl
import matplotlib.pyplot as plt
from IPython.display import display
import textwrap
from matplotlib.patches import Patch
import pycountry


def regional_figures(
    *,
    DEMAND_REGION,
    METHOD_TITLES,
    OUTPUT_DIR,
    SAVE_OUTPUTS,
    SCOPE_COLORS,
    SCOPE_HATCHES,
    SCOPE_ORDER,
    TOP_COUNTRIES,
    is_por,
    scenario_label,
    scenario_order,
):
    """Bind the selected region and settings for this run only."""
    ISO_COUNTRIES = {country.alpha_2 for country in pycountry.countries}
    ISO_COUNTRIES.add("XK")  # Kosovo is also used as an inventory location.

    def make_layout(frame):
        layout = frame[["scenario", "year"]].drop_duplicates().copy()
        ordering = scenario_order(layout["scenario"])
        layout["scenario"] = pd.Categorical(layout["scenario"], categories=ordering, ordered=True)
        layout = layout.sort_values(["scenario", "year"]).reset_index(drop=True)
        layout["scenario"] = layout["scenario"].astype(object)
        layout["x"] = np.arange(len(layout))
        return layout

    def make_location_table(frame, method, year, top_n=7):
        focus = frame.loc[frame["method"].isin([method]) & frame["year"].eq(year)].copy()
        if focus.empty:
            return pd.DataFrame()
        explicit = focus.loc[focus["scope"].ne(SCOPE_ORDER[-1])]
        ranks = explicit.groupby("location", observed=True)["absolute"].sum().sort_values(ascending=False)
        pinned = [location for location in ([DEMAND_REGION, "MA"] if is_por and DEMAND_REGION != "MA" else [DEMAND_REGION]) if location in set(explicit["location"])]
        remaining = [location for location in ranks.index if location not in pinned][:top_n]
        selected = pinned + remaining
        def bucket(row):
            if row["scope"] == SCOPE_ORDER[-1]:
                return "Aggregate / unresolved"
            return row["location"] if row["location"] in selected else "Other explicit locations"
        focus["display_location"] = focus.apply(bucket, axis=1)
        locations = selected + ["Other explicit locations", "Aggregate / unresolved"]
        table = focus.groupby(["display_location", "scenario"], observed=True)["value"].sum().unstack("scenario", fill_value=0)
        table = table.reindex(index=[key for key in locations if key in table.index],
                              columns=scenario_order(focus["scenario"]), fill_value=0)
        np.testing.assert_allclose(table.sum().to_numpy(),
                                   focus.groupby("scenario")["value"].sum().reindex(table.columns).to_numpy(),
                                   rtol=1e-10, atol=1e-10)
        return table
    mpl.rcParams.update({
        "font.family": "sans-serif", "font.sans-serif": ["Arial", "DejaVu Sans"],
        "font.size": 8, "axes.titlesize": 10, "axes.labelsize": 8,
        "axes.linewidth": 0.7, "axes.spines.top": False, "axes.spines.right": False,
        "xtick.labelsize": 7, "ytick.labelsize": 7,
        "legend.fontsize": 7, "legend.frameon": False,
        "figure.dpi": 130, "savefig.dpi": 300, "pdf.fonttype": 42, "ps.fonttype": 42,
    })
    scope_handles = [Patch(facecolor=SCOPE_COLORS[scope], edgecolor="white",
                           hatch=SCOPE_HATCHES[scope], label=scope) for scope in SCOPE_ORDER]
    net_handle = mpl.lines.Line2D([], [], color="#222222", marker="o", markersize=3,
                                 linewidth=0, label="Net total")

    def choose_scale(values, unit):
        unit = {"m3 deprived water-eq.": "m$^3$ deprived water-eq.",
                "kg PM2.5 eq": "kg PM$_{2.5}$-eq.",
                "kg SO2 eq": "kg SO$_2$-eq."}.get(unit, unit)
        maximum = np.max(np.abs(np.asarray(values, dtype=float))) if len(values) else 0
        for factor in (1e9, 1e6, 1e3):
            if maximum >= factor:
                return factor, f"{unit} × 10$^{{{int(np.log10(factor))}}}$"
        return 1.0, unit

    def add_scenario_blocks(ax, layout):
        for index, scenario in enumerate(scenario_order(layout["scenario"])):
            positions = layout.loc[layout["scenario"].eq(scenario), "x"]
            ax.text(float(positions.mean()), 1.02, textwrap.fill(scenario_label(scenario), 22),
                    transform=ax.get_xaxis_transform(), ha="center", va="bottom",
                    fontweight="bold", fontsize=9)
            if index:
                ax.axvline(float(positions.min()) - 0.5, color="#777777", linewidth=0.7)
        ax.set_xlim(-0.6, max(layout["x"]) + 0.6)
        ax.set_xticks(layout["x"], layout["year"].astype(str), rotation=90)

    def draw_signed_stacks(ax, x, positive, negative):
        upper = np.zeros(len(x))
        lower = np.zeros(len(x))
        for scope in SCOPE_ORDER:
            pos = positive[scope].to_numpy()
            neg = negative[scope].to_numpy()
            options = dict(width=0.72, color=SCOPE_COLORS[scope], hatch=SCOPE_HATCHES[scope],
                           edgecolor="white", linewidth=0.35, zorder=2)
            ax.bar(x, pos, bottom=upper, **options)
            ax.bar(x, neg, bottom=lower, **options)
            upper += pos
            lower += neg
        return upper, lower

    def save_figure(fig, stem):
        if SAVE_OUTPUTS:
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            for extension in ("png", "pdf"):
                fig.savefig(OUTPUT_DIR / f"{stem}.{extension}", bbox_inches="tight")
        return fig

    def plot_regional_totals(grouped, methods, units):
        layout = make_layout(grouped)
        index = pd.MultiIndex.from_frame(layout[["scenario", "year"]])
        fig, axes = plt.subplots(len(methods), 1, figsize=(max(7.2, 0.48 * len(layout)), 3.1 * len(methods)),
                                 squeeze=False)
        for panel, (ax, method) in enumerate(zip(axes.flat, methods)):
            subset = grouped.loc[grouped["method"].isin([method])]
            pos = subset.pivot(index=["scenario", "year"], columns="scope", values="positive").reindex(index)
            neg = subset.pivot(index=["scenario", "year"], columns="scope", values="negative").reindex(index)
            valid = pos.notna().any(axis=1).to_numpy()
            pos = pos.reindex(columns=SCOPE_ORDER).fillna(0)
            neg = neg.reindex(columns=SCOPE_ORDER).fillna(0)
            scale, ylabel = choose_scale(np.r_[pos.sum(axis=1), neg.sum(axis=1)], units[method])
            upper, lower = draw_signed_stacks(ax, layout["x"].to_numpy(), pos / scale, neg / scale)
            total = (pos.sum(axis=1) + neg.sum(axis=1)).to_numpy() / scale
            ax.scatter(layout.loc[valid, "x"], total[valid], color="#222222", s=11, zorder=4)
            for x in layout.loc[~valid, "x"]:
                ax.text(x, 0, "n/a", ha="center", va="bottom", fontsize=6)
            add_scenario_blocks(ax, layout)
            ax.axhline(0, color="#333333", linewidth=0.7)
            ax.set_ylabel(ylabel)
            ax.set_title(f"{chr(97 + panel)}  {METHOD_TITLES.get(method, ' / '.join(method))}", loc="left", pad=29)
            ax.grid(axis="y", color="#DDDDDD", linewidth=0.5)
            ax.set_axisbelow(True)
            ax.margins(y=0.12)
            ax.yaxis.set_major_locator(mpl.ticker.MaxNLocator(5))
        axes.flat[-1].set_xlabel("Year")
        fig.legend(handles=scope_handles + [net_handle], loc="lower center", ncol=3,
                   bbox_to_anchor=(0.5, 0.005))
        fig.subplots_adjust(left=0.12, right=0.98, top=0.89, bottom=0.10, hspace=0.60)
        fig.suptitle("Regionalized impacts of assessed PoR products" if is_por else "Regionalized impacts of European steel production", y=0.995, fontsize=11, fontweight="bold")
        return fig

    def plot_composition(grouped, methods, year):
        focus = grouped.loc[grouped["year"].eq(year)]
        rows = [(scenario, method) for scenario in scenario_order(focus["scenario"]) for method in methods]
        layout = pd.DataFrame(rows, columns=["scenario", "method"])
        layout["x"] = np.arange(len(layout))
        index = pd.MultiIndex.from_frame(layout[["scenario", "method"]])
        shares = focus.pivot(index=["scenario", "method"], columns="scope", values="absolute_share")
        shares = shares.reindex(index=index, columns=SCOPE_ORDER)
        valid = shares.notna().any(axis=1).to_numpy()
        fig, ax = plt.subplots(figsize=(max(7.2, 0.9 * len(layout)), 3.8))
        bottom = np.zeros(len(layout))
        for scope in SCOPE_ORDER:
            values = shares[scope].fillna(0).to_numpy()
            ax.bar(layout["x"], values, bottom=bottom, width=0.72, color=SCOPE_COLORS[scope],
                   hatch=SCOPE_HATCHES[scope], edgecolor="white", linewidth=0.35)
            for x, value, base in zip(layout["x"], values, bottom):
                if value >= 0.08:
                    ax.text(x, base + value / 2, f"{value:.0%}", ha="center", va="center",
                            fontsize=7, color="#222222" if scope == SCOPE_ORDER[-1] else "white")
            bottom += values
        for index_s, scenario in enumerate(scenario_order(layout["scenario"])):
            positions = layout.loc[layout["scenario"].eq(scenario), "x"]
            ax.text(float(positions.mean()), 1.03, scenario_label(scenario), transform=ax.get_xaxis_transform(),
                    ha="center", fontweight="bold", fontsize=9)
            if index_s:
                ax.axvline(float(positions.min()) - 0.5, color="#777777", linewidth=0.7)
        for x in layout.loc[~valid, "x"]:
            ax.text(x, 0.5, "n/a", ha="center")
        short_titles = {
            ("AWARE 2.0", "Country", "unspecified", "yearly"): "Water scarcity",
            ("ImpactWorld+ 2.1", "Particulate matter formation", "midpoint"): "Particulate matter",
            ("ImpactWorld+ 2.1", "Terrestrial acidification", "midpoint"): "Acidification",
        }
        ax.set_xticks(layout["x"], [textwrap.fill(short_titles.get(method, " / ".join(method)), 18)
                                    for method in layout["method"]])
        ax.set_ylim(0, 1)
        ax.set_ylabel("Share of absolute exported contributions")
        ax.yaxis.set_major_formatter(mpl.ticker.PercentFormatter(1))
        ax.set_title(f"Geographic composition in {year}", loc="left", pad=32, fontweight="bold")
        fig.legend(handles=scope_handles, loc="lower center", ncol=2, bbox_to_anchor=(0.5, 0))
        fig.subplots_adjust(left=0.10, right=0.98, top=0.80, bottom=0.27)
        return fig

    def country_display(location):
        if str(location) in ISO_COUNTRIES:
            country = pycountry.countries.get(alpha_2=location)
            return f"{location} · {getattr(country, 'name', location)}"
        return str(location)

    def plot_locations(frame, methods, units, year):
        fig, axes = plt.subplots(1, len(methods), figsize=(4.3 * len(methods), 4.5), squeeze=False)
        scenarios = scenario_order(frame["scenario"])
        cmap = plt.get_cmap("tab10")
        colors = {scenario: cmap(i % 10) for i, scenario in enumerate(scenarios)}
        handles = [Patch(facecolor=colors[scenario], label=scenario_label(scenario)) for scenario in scenarios]
        for panel, (ax, method) in enumerate(zip(axes.flat, methods)):
            table = make_location_table(frame, method, year, TOP_COUNTRIES)
            if table.empty:
                ax.set_visible(False)
                continue
            table = table.reindex(columns=scenarios, fill_value=0)
            scale, unit = choose_scale(table.to_numpy().ravel(), units[method])
            y = np.arange(len(table))
            width = 0.74 / max(len(scenarios), 1)
            for i, scenario in enumerate(scenarios):
                offset = (i - (len(scenarios) - 1) / 2) * width
                ax.barh(y + offset, table[scenario] / scale, height=width,
                        color=colors[scenario], linewidth=0.3, edgecolor="white")
            ax.set_yticks(y, [textwrap.fill(country_display(location), 24) for location in table.index])
            ax.invert_yaxis()
            ax.axvline(0, color="#444444", linewidth=0.6)
            ax.grid(axis="x", color="#DDDDDD", linewidth=0.5)
            ax.set_axisbelow(True)
            ax.set_xlabel(unit)
            ax.xaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
            ax.set_title(f"{chr(97 + panel)}  {textwrap.fill(METHOD_TITLES.get(method, ' / '.join(method)), 30)}",
                         loc="left", pad=10)
        fig.suptitle(f"Contributions by activity location in {year}", y=1.01, fontsize=11, fontweight="bold")
        fig.legend(handles=handles, loc="lower center", ncol=max(1, len(scenarios)), bbox_to_anchor=(0.5, -0.04))
        fig.tight_layout(rect=(0, 0.06, 1, 0.97))
        return fig

    def plot_scenario_difference(grouped, methods, units, year):
        focus = grouped.loc[grouped["year"].eq(year)].copy()
        lookup = {scenario_label(scenario): scenario for scenario in focus["scenario"].unique()}
        if not {"CL", "OCE"} <= set(lookup):
            return None, pd.DataFrame()
        rows = []
        fig, axes = plt.subplots(1, len(methods), figsize=(4.0 * len(methods), 3.5), squeeze=False)
        for panel, (ax, method) in enumerate(zip(axes.flat, methods)):
            subset = focus.loc[focus["method"].isin([method])]
            if not {lookup["CL"], lookup["OCE"]} <= set(subset["scenario"]):
                ax.set_visible(False)
                continue
            table = subset.pivot(index="scope", columns="scenario", values="value").reindex(SCOPE_ORDER).fillna(0)
            difference = table[lookup["OCE"]] - table[lookup["CL"]]
            scale, unit = choose_scale(difference.to_numpy(), units[method])
            ax.barh(np.arange(len(SCOPE_ORDER)), difference / scale,
                    color=[SCOPE_COLORS[scope] for scope in SCOPE_ORDER], height=0.65)
            ax.set_yticks(np.arange(len(SCOPE_ORDER)), [textwrap.fill(scope, 23) for scope in SCOPE_ORDER])
            ax.invert_yaxis()
            ax.axvline(0, color="#333333", linewidth=0.7)
            ax.grid(axis="x", color="#DDDDDD", linewidth=0.5)
            ax.set_axisbelow(True)
            ax.set_xlabel(f"OCE − CL [{unit}]")
            ax.xaxis.set_major_locator(mpl.ticker.MaxNLocator(4))
            ax.set_title(f"{chr(97 + panel)}  {textwrap.fill(METHOD_TITLES.get(method, ' / '.join(method)), 30)}",
                         loc="left", pad=9)
            baseline = table[lookup["CL"]].sum()
            delta = difference.sum()
            relative = delta / baseline * 100 if baseline > 0 else np.nan
            rows.append({"method": str(method), "year": year, "unit": units[method],
                         "CL": baseline, "OCE": table[lookup["OCE"]].sum(), "OCE_minus_CL": delta,
                         "change_percent_of_positive_CL": relative})
        fig.suptitle(f"Regional contribution to the OCE − CL difference in {year}", fontsize=11,
                     fontweight="bold", y=1.02)
        fig.tight_layout()
        return fig, pd.DataFrame(rows)
    return (
        plot_regional_totals,
        plot_composition,
        plot_locations,
        plot_scenario_difference,
        save_figure,
    )
