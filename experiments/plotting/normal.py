"""Normal-session comparison with explicit measured and literature series."""

import json
import statistics

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import FixedLocator, FuncFormatter, LogLocator, NullFormatter

from .data import require, number
from .render import serif_style

COLORS = {
    "FairSwap": "#B66735",
    "OptiSwap": "#416B9C",
    "Our scheme": "#40968D",
    "zkMarket": "#8B6A9C",
}
MARKERS = {"FairSwap": "s", "OptiSwap": "^", "Our scheme": "o", "zkMarket": "D"}


def model(rows):
    require(rows, "Empty settlement data")
    points = []
    seen = set()
    for row in rows:
        key = row["scheme"], row["N"]
        require(key not in seen, "Duplicate settlement point")
        seen.add(key)
        if row["kind"] == "measured":
            values = row["gas_values"]
            require(
                len(values) >= 2,
                "At least two independent settlement measurements required",
            )
            for value in values:
                number(value, "session Gas", positive=True)
            mean, low, high = statistics.mean(values), min(values), max(values)
        else:
            require(
                row["kind"] == "literature_estimate", "Unknown settlement source kind"
            )
            mean = low = high = row["N"] * row["per_round_gas"]
        points.append(
            dict(
                scheme=key[0],
                N=key[1],
                kind=row["kind"],
                mean_gas=mean,
                min_gas=low,
                max_gas=high,
            )
        )
    return {"figure": "normal-transaction-gas", "kind": "settlement", "points": points}


def save(model, folder, limits, formats=("png", "pdf", "svg")):
    require(not set(limits) - {"ymin", "ymax"}, "Unknown settlement axis limits")
    points = model["points"]
    rounds = sorted({p["N"] for p in points})
    serif_style()
    with plt.rc_context(
        {
            "font.size": 8.5,
            "axes.labelsize": 9,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
            "svg.fonttype": "none",
            "mathtext.fontset": "stix",
        }
    ):
        fig, ax = plt.subplots(figsize=(3.5, 3.2))
        fig.subplots_adjust(left=0.17, right=0.98, bottom=0.18, top=0.79)
        handles = []
        for index, scheme in enumerate(dict.fromkeys(p["scheme"] for p in points)):
            group = sorted(
                [p for p in points if p["scheme"] == scheme], key=lambda p: p["N"]
            )
            color = COLORS.get(scheme, plt.cm.tab10(index % 10))
            marker = MARKERS.get(scheme, "o")
            estimated = all(p["kind"] == "literature_estimate" for p in group)
            require(
                estimated or all(p["kind"] == "measured" for p in group),
                "Mixed source types in one series",
            )
            x = [p["N"] for p in group]
            y = [p["mean_gas"] / 1e6 for p in group]
            low = [(p["mean_gas"] - p["min_gas"]) / 1e6 for p in group]
            high = [(p["max_gas"] - p["mean_gas"]) / 1e6 for p in group]
            ax.errorbar(
                x,
                y,
                yerr=[low, high],
                color=color,
                marker=marker,
                linewidth=1.2,
                markersize=4,
                capsize=2,
                linestyle=(0, (4, 2)) if estimated else "-",
                markerfacecolor="white" if estimated else color,
            )
            lowest = min(group, key=lambda p: p["mean_gas"])
            highest = max(group, key=lambda p: (p["mean_gas"], p["N"]))
            extrema = [lowest] if lowest is highest else [lowest, highest]
            below = scheme == "OptiSwap"
            precision = 3 if scheme == "Our scheme" else 1
            for point in extrema:
                value = point["mean_gas"] / 1e6
                edge = point["min_gas" if below else "max_gas"] / 1e6
                ax.annotate(
                    f"{value:.{precision}f}",
                    (point["N"], edge),
                    xytext=(0, -6 if below else 4),
                    textcoords="offset points",
                    ha="center",
                    va="top" if below else "bottom",
                    fontsize=6.8,
                    color=color,
                )
            handles.append(
                Line2D(
                    [],
                    [],
                    color=color,
                    marker=marker,
                    linewidth=1.2,
                    markersize=4,
                    linestyle=(0, (4, 2)) if estimated else "-",
                    label=scheme,
                    markerfacecolor="white" if estimated else color,
                )
            )
        ax.set_yscale("log")
        ax.set_xlabel(r"Number of data deliveries, $N$", fontweight="bold")
        ax.set_ylabel(r"Total gas ($10^6$ Gas, log scale)", fontweight="bold")
        minimum = min(p["min_gas"] for p in points) / 1e6
        maximum = max(p["max_gas"] for p in points) / 1e6
        lo, hi = limits.get("ymin", minimum * 0.75), limits.get("ymax", maximum * 1.8)
        require(0 < lo <= minimum and hi >= maximum, "Settlement axis clips data")
        ax.set_ylim(lo, hi)
        margin = (max(rounds) - min(rounds)) * 0.125 if len(rounds) > 1 else 1
        ax.set_xlim(min(rounds) - margin, max(rounds) + margin)
        ax.set_xticks(rounds)
        ax.yaxis.set_major_locator(
            FixedLocator(
                [x for x in [0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000] if lo <= x <= hi]
            )
        )
        ax.yaxis.set_major_formatter(FuncFormatter(lambda y, pos: f"{y:g}"))
        ax.yaxis.set_minor_locator(LogLocator(base=10, subs=(3, 4, 6, 7, 8, 9)))
        ax.yaxis.set_minor_formatter(NullFormatter())
        ax.grid(axis="y", which="major", linewidth=0.35, color="#D5DADE")
        ax.tick_params(which="both", direction="in")
        for tick in ax.get_xticklabels() + ax.get_yticklabels():
            tick.set_fontweight("bold")
        ax.legend(
            handles=handles,
            loc="lower center",
            bbox_to_anchor=(0.5, 1.025),
            ncol=2,
            frameon=False,
            columnspacing=1.0,
            handlelength=1.6,
            handletextpad=0.4,
        )
        for ext in formats:
            fig.savefig(
                folder / (model["figure"] + "." + ext),
                dpi=320,
                bbox_inches="tight",
                pad_inches=0.035,
            )
        axes = [{"xlim": list(ax.get_xlim()), "ylim": list(ax.get_ylim())}]
        plt.close(fig)
        return axes
