"""Plot normalized data. No experiment paths, run IDs, or measured values live here."""

import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.text import Text
from matplotlib.ticker import AutoMinorLocator, MultipleLocator, StrMethodFormatter
from matplotlib.transforms import Bbox
import numpy as np

from .data import number, require

CONSTRAINT_COLORS = {"groth16": "#849BAD", "plonk": "#78ADA4"}
TIME_COLORS = {"groth16": "#213B57", "plonk": "#B66735"}
SCALING_STYLES = {
    "serial": ("CPU sequential", "#416B9C", "o"),
    "parallel": ("CPU parallel", "#40968D", "s"),
    "gpu": ("CPU + GPU", "#BF793F", "^"),
}

# Data labels are sized for the manuscript, not for the drawing: the proof figures
# print at 0.9\linewidth (about 227 pt from about 220 pt of artwork), so 6.8 pt here
# reaches the page at roughly 7 pt, next to 8 pt tick labels.
LABEL_FONT = 6.8
LABEL_GAP = 1.6  # points between a bar top / error-bar cap and its label
LABEL_SIDE = 4.4  # points between a marker centre and a label beside it
LABEL_LIFT = 7.0  # extra points used when a label has to clear a taller one
LABEL_INSET = 4.0  # points a label sits below a bar top that reaches the frame
LABEL_MARGIN = 1.2  # points kept free inside the axes frame (covers the plate)
LABEL_MARKER = 2.0  # half-size in points of a marker the labels should avoid
LABEL_COUNT_COLOR = "#242A30"
LABEL_GID = "data-label"

# Which measured values get printed on the proof figures. The rule is about the
# selection only, never about positions or values, so a rerun keeps the same choice:
# "all" labels every point, "extremes" the smallest and largest, "max" the largest.
LABEL_POINTS = {
    "ch": {
        "constraints": {"groth16": "all", "plonk": "all"},
        "time": {"groth16": "all", "plonk": "all"},
    },
    "ro": {
        "constraints": {"groth16": "extremes", "plonk": "extremes"},
        "time": {"groth16": "max", "plonk": "max"},
    },
}


def label_indices(values, rule):
    """Indices of `values` that carry a printed value under `rule`."""
    if rule == "all":
        return range(len(values))
    if rule == "max":
        return [max(range(len(values)), key=lambda index: values[index])]
    if rule == "extremes":
        low = min(range(len(values)), key=lambda index: values[index])
        high = max(range(len(values)), key=lambda index: values[index])
        return sorted({low, high})
    raise ValueError(f"Unknown label rule: {rule}")


def nice_upper(value):
    number(value, "axis maximum", positive=True)
    step = 10 ** math.floor(math.log10(value)) / 2
    return math.ceil(value / step) * step


def upper(required, limits, key, headroom=1.15):
    value = limits.get(key)
    if value is None:
        return nice_upper(max(required, 0.001) * headroom)
    number(value, f"axis override {key}", positive=True)
    require(
        value >= required,
        f"Axis {key}={value} clips data/SD at {required}; remove or increase the limit",
    )
    return value


def display_rect(ax, x0, y0, x1, y1):
    """Display-space box of the data-space rectangle (x0, y0)-(x1, y1)."""
    (xa, ya), (xb, yb) = ax.transData.transform([(x0, y0), (x1, y1)])
    return Bbox.from_extents(min(xa, xb), min(ya, yb), max(xa, xb), max(ya, yb))


def display_point(ax, x, y, radius):
    """Display-space box of a marker drawn at data-space (x, y)."""
    px, py = ax.transData.transform((x, y))
    return Bbox.from_extents(px - radius, py - radius, px + radius, py + radius)


def inside(box, area, margin=0.0):
    return (
        box.x0 >= area.x0 + margin
        and box.x1 <= area.x1 - margin
        and box.y0 >= area.y0 + margin
        and box.y1 <= area.y1 - margin
    )


def draw_label(ax, text, xy, offset, ha, va, color):
    """Data label with a transparent background, so bars stay visible behind it."""
    return ax.annotate(
        text,
        xy,
        xytext=offset,
        textcoords="offset points",
        ha=ha,
        va=va,
        fontsize=LABEL_FONT,
        color=color,
        zorder=6,
        annotation_clip=False,
    )


def fits(box, area, taken, hard, soft, avoid_soft):
    return (
        inside(box, area)
        and not any(box.overlaps(other) for other in taken)
        and not any(box.overlaps(other) for other in hard)
        and not (avoid_soft and any(box.overlaps(other) for other in soft))
    )


def slide(box, area):
    """Pixel shift that brings a correct-height box horizontally inside the axes."""
    if box.y0 < area.y0 or box.y1 > area.y1:
        return 0.0
    if box.x0 < area.x0:
        return area.x0 - box.x0
    if box.x1 > area.x1:
        return area.x1 - box.x1
    return 0.0


def nearby(anchor):
    """Offsets around `anchor`, nearest first, for labels the preferred spots cannot take."""
    for radius in (4, 7, 11, 16, 22, 28, 36):
        for degrees in (90, 60, 120, 45, 135, 0, 180, 30, 150, 75, 105, 270, 240, 225, 210, 300, 315, 330):
            angle = math.radians(degrees)
            dx, dy = radius * math.cos(angle), radius * math.sin(angle)
            ha = "left" if dx > 2 else "right" if dx < -2 else "center"
            va = "bottom" if dy > 2 else "top" if dy < -2 else "center"
            yield anchor, (dx, dy), ha, va


def place_label(
    ax, text, anchor, candidates, taken, hard, soft, renderer, color, margin
):
    """Draw `text` at the first candidate that fits.

    Candidates are (xy, offset-in-points, horizontal-alignment, vertical-alignment)
    in preference order. A candidate is used when it stays inside the axes, clear of
    `taken` (already placed labels) and clear of `hard` (markers). `soft` obstacles
    (bars) are avoided in the first pass and accepted only when nothing else fits,
    because a plate over a pale bar stays readable. A label that is only too wide
    near the axes edge is slid horizontally instead of being rejected. Labels the
    preferred spots cannot take fall back to the nearest free offset around `anchor`;
    only a label with no free offset raises.
    """

    def attempt(xy, offset, ha, va, avoid_soft):
        label = draw_label(ax, text, xy, offset, ha, va, color)
        box = label.get_window_extent(renderer).padded(margin)
        shift = (
            0.0
            if fits(box, ax.bbox, taken, hard, soft, avoid_soft)
            else slide(box, ax.bbox) * 72 / ax.figure.dpi
        )
        if shift:
            label.remove()
            label = draw_label(
                ax, text, xy, (offset[0] + shift, offset[1]), ha, va, color
            )
            box = label.get_window_extent(renderer).padded(margin)
        if fits(box, ax.bbox, taken, hard, soft, avoid_soft):
            taken.append(box)
            label.set_gid(LABEL_GID)
            return label
        label.remove()
        return None

    for avoid_soft in (True, False):
        for xy, offset, ha, va in candidates:
            label = attempt(xy, offset, ha, va, avoid_soft)
            if label is not None:
                return label
    for xy, offset, ha, va in nearby(anchor):
        label = attempt(xy, offset, ha, va, False)
        if label is not None:
            return label
    raise ValueError(
        f"Cannot place the data label {text!r} without overlap or clipping"
    )


def y_span(ax, points):
    """Data units along the y axis of `ax` covered by a length in points."""
    low, high = ax.get_ylim()
    return points * ax.figure.dpi / 72 * abs(high - low) / ax.bbox.height


# Which points of the VED scaling figures carry a printed value: the first or the
# last point of the measured grid, per compute mode. A quantity with no mapping
# keeps its numbers in the text instead of on the figure.
SCALING_LABEL_POINTS = {
    "records": {
        "time": {"serial": ("last",), "parallel": ("last",), "gpu": ("last",)},
        "cpu": {"serial": ("last",), "parallel": ("last",)},
    },
    "fields": {"time": {"parallel": ("last",), "gpu": ("last",)}, "cpu": {}},
}


def scaling_labels(fig, ax, right, model):
    """Label the selected points of a VED scaling figure.

    The label anchors and the collision boxes come from the drawn artists, so new
    measurements or a different number of grid points move the labels with the data.
    """
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    margin = LABEL_MARGIN * fig.dpi / 72
    marker = LABEL_MARKER * fig.dpi / 72
    points = {(point["x"], point["mode"]): point for point in model["points"]}
    x = model["x"]
    taken, hard = [], []
    for point in points.values():
        hard.append(display_point(ax, point["x"], point["time_mean"], marker))
        hard.append(display_point(right, point["x"], point["cpu_mean"], marker))
    policy = SCALING_LABEL_POINTS[model["kind"]]

    def at(rule):
        return 0 if rule == "first" else len(x) - 1

    for mode, rules in policy["time"].items():
        for rule in rules:
            if (x[at(rule)], mode) not in points:
                continue
            point = points[(x[at(rule)], mode)]
            mean, sd = point["time_mean"], point["time_sd"]
            clear = y_span(ax, LABEL_MARKER + LABEL_GAP)
            above = (point["x"], mean + max(sd, clear))
            below = (point["x"], mean - max(sd, clear))
            place_label(
                ax,
                f"{mean:.2f}",
                (point["x"], mean),
                [
                    (above, (0, LABEL_GAP), "center", "bottom"),
                    (below, (0, -LABEL_GAP), "center", "top"),
                    (above, (0, LABEL_GAP + LABEL_LIFT), "center", "bottom"),
                    (above, (0, LABEL_GAP + 2 * LABEL_LIFT), "center", "bottom"),
                ],
                taken,
                hard,
                [],
                renderer,
                SCALING_STYLES[mode][1],
                margin,
            )
    for mode, rules in policy["cpu"].items():
        for rule in rules:
            point = points[(x[at(rule)], mode)]
            mean, sd = point["cpu_mean"], point["cpu_sd"]
            clear = y_span(right, LABEL_MARKER + LABEL_GAP)
            above = (point["x"], mean + max(sd, clear))
            below = (point["x"], mean - max(sd, clear))
            place_label(
                right,
                f"{mean:.2f}%",
                (point["x"], mean),
                [
                    (above, (0, LABEL_GAP), "center", "bottom"),
                    (below, (0, -LABEL_GAP), "center", "top"),
                    (above, (0, LABEL_GAP + LABEL_LIFT), "center", "bottom"),
                ],
                taken,
                hard,
                [],
                renderer,
                SCALING_STYLES[mode][1],
                margin,
            )


def data_labels(fig, ax, right, model, x, bars):
    """Label every measured value once the axes are drawn.

    Values come from the model and positions are resolved against the drawn artists,
    so new measurements, wider standard deviations or a different number of
    categories move the labels instead of clipping them.
    """
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    margin = LABEL_MARGIN * fig.dpi / 72
    clear = y_span(right, LABEL_MARKER + LABEL_GAP)
    taken, soft, hard = [], [], []
    for _, heights, shift in bars:
        for xi, height in zip(x, heights):
            soft.append(
                display_rect(ax, xi + shift - 0.125, 0, xi + shift + 0.125, height)
            )
    for series in model["series"]:
        for xi, mean in zip(x, series["mean_ms"]):
            hard.append(display_point(right, xi, mean, LABEL_MARKER * fig.dpi / 72))
    for series, heights, shift in bars:
        rule = LABEL_POINTS[model["kind"]]["constraints"][series["backend"]]
        for index in label_indices(series["constraints"], rule):
            xi, height, value = x[index], heights[index], series["constraints"][index]
            place_label(
                ax,
                f"{value:,}",
                (xi + shift, height),
                [
                    ((xi + shift, height), (0, LABEL_GAP), "center", "bottom"),
                    ((xi + shift, height), (0, -LABEL_INSET), "center", "top"),
                    (
                        (xi + shift, height),
                        (0, LABEL_GAP + LABEL_LIFT),
                        "center",
                        "bottom",
                    ),
                ],
                taken,
                hard,
                soft,
                renderer,
                LABEL_COUNT_COLOR,
                margin,
            )
    for series in model["series"]:
        rule = LABEL_POINTS[model["kind"]]["time"][series["backend"]]
        for index in label_indices(series["mean_ms"], rule):
            xi, mean, sd = x[index], series["mean_ms"][index], series["stdev_ms"][index]
            # Small standard deviations would leave the label on the marker itself.
            edge = mean + max(sd, clear)
            above = (xi, edge)
            # A connected line would run straight through a label placed beside its
            # marker, so only the unconnected CH figure may use the side positions.
            below = ((xi, mean - max(sd, clear)), (0, -LABEL_GAP), "center", "top")
            lifted = [
                (above, (0, LABEL_GAP + LABEL_LIFT), "center", "bottom"),
                (above, (0, LABEL_GAP + 2 * LABEL_LIFT), "center", "bottom"),
            ]
            if model["kind"] == "ch":
                candidates = [
                    (above, (0, LABEL_GAP), "center", "bottom"),
                    ((xi, mean), (-LABEL_SIDE, 0), "right", "center"),
                    ((xi, mean), (LABEL_SIDE, 0), "left", "center"),
                    below,
                    *lifted,
                    ((xi, mean), (-LABEL_SIDE, -LABEL_GAP), "right", "top"),
                    ((xi, mean), (LABEL_SIDE, -LABEL_GAP), "left", "top"),
                ]
            else:
                candidates = [
                    (above, (0, LABEL_GAP), "center", "bottom"),
                    below,
                    *lifted,
                ]
            place_label(
                right,
                f"{mean:.1f}",
                (xi, mean),
                candidates,
                taken,
                hard,
                soft,
                renderer,
                TIME_COLORS[series["backend"]],
                margin,
            )


def check_data_labels(fig, renderer):
    """Fail instead of exporting a clipped or overlapping data label."""
    labels = [text for text in fig.findobj(Text) if text.get_gid() == LABEL_GID]
    boxes = [text.get_window_extent(renderer) for text in labels]
    margin = LABEL_MARGIN * fig.dpi / 72
    for text, box in zip(labels, boxes):
        require(
            inside(box, text.axes.bbox, margin),
            f"Data label is clipped: {text.get_text()!r}",
        )
    for index, first in enumerate(boxes):
        for later, second in enumerate(boxes[index + 1 :], index + 1):
            require(
                not first.padded(margin).overlaps(second.padded(margin)),
                f"Data labels overlap: {labels[index].get_text()!r} and {labels[later].get_text()!r}",
            )


def serif_style():
    # Optional local Times font; no OS-specific font is required to run.
    plt.rcParams.update(
        {"font.family": "serif", "font.serif": ["Times New Roman", "DejaVu Serif"]}
    )


def base_style():
    serif_style()
    plt.rcParams.update(
        {
            "font.size": 8.5,
            "axes.labelsize": 9,
            "xtick.labelsize": 8,
            "ytick.labelsize": 8,
            "legend.fontsize": 7.2,
            "axes.linewidth": 0.8,
            "mathtext.fontset": "stix",
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
            "svg.fonttype": "none",
            "axes.facecolor": "white",
            "savefig.facecolor": "white",
        }
    )


def frame(ax):
    for side in ("left", "right", "top", "bottom"):
        ax.spines[side].set_visible(True)
        ax.spines[side].set_linewidth(0.8)
        ax.spines[side].set_color("#242A30")
    ax.tick_params(
        which="both",
        direction="in",
        top=False,
        right=False,
        bottom=True,
        left=True,
        labeltop=False,
        labelright=False,
        length=3,
        width=0.65,
        pad=3.5,
    )
    ax.tick_params(which="minor", length=1.6, width=0.55)
    ax.set_axisbelow(True)
    ax.grid(axis="y", which="major", linewidth=0.35, color="#D5DADE")


def bold_ticks(*axes):
    for ax in axes:
        for label in ax.get_xticklabels() + ax.get_yticklabels():
            label.set_fontweight("bold")


def proof(model, limits):
    base_style()
    plt.rcParams.update({"mathtext.default": "bf"})
    kind = model["kind"]
    fig, ax = plt.subplots(figsize=(3.5, 2.70))
    right = ax.twinx()
    fig.subplots_adjust(left=0.162, right=0.828, bottom=0.163, top=0.885)
    x = np.arange(len(model["labels"]))
    bars = []
    for series, shift in zip(model["series"], (-0.23, 0.23)):
        backend = series["backend"]
        heights = np.array(series["constraints"]) / 1000
        ax.bar(
            x + shift,
            heights,
            width=0.25,
            color=CONSTRAINT_COLORS[backend],
            edgecolor="#FAFCFD",
            linewidth=0.35,
            zorder=2,
        )
        bars.append((series, heights, shift))
        right.errorbar(
            x,
            series["mean_ms"],
            yerr=series["stdev_ms"],
            color=TIME_COLORS[backend],
            marker="o" if backend == "groth16" else "s",
            markersize=3.5,
            markeredgewidth=0.6,
            markerfacecolor=TIME_COLORS[backend],
            linestyle="none" if kind == "ch" else "-",
            linewidth=1.05,
            elinewidth=0.7,
            capsize=1.3,
            capthick=0.7,
            zorder=5,
        )
    ax.set_xticks(x, model["labels"])
    ax.set_xlim(-0.6, len(x) - 0.4)
    ax.set_xlabel(
        "Condition type" if kind == "ch" else r"Maximum IMT depth $D_{\max}$",
        labelpad=3,
        fontweight="bold",
    )
    ax.set_ylabel(r"Constraints ($10^3$)", labelpad=3, fontweight="bold")
    right.set_ylabel("Proving time (ms)", labelpad=3, fontweight="bold")
    count_max = max(v for s in model["series"] for v in s["constraints"]) / 1000
    time_max = max(
        a + b for s in model["series"] for a, b in zip(s["mean_ms"], s["stdev_ms"])
    )
    time_min = min(
        a - b for s in model["series"] for a, b in zip(s["mean_ms"], s["stdev_ms"])
    )
    ax.set_ylim(0, upper(count_max, limits, "constraints", 1.4))
    right.set_ylim(min(0, time_min), upper(time_max, limits, "time", 1.4))
    # Current-paper ticks can be requested in the external configuration.
    for axis, key in ((ax.yaxis, "constraints_step"), (right.yaxis, "time_step")):
        if key in limits:
            step = number(limits[key], key, positive=True)
            axis.set_major_locator(MultipleLocator(step))
            axis.set_minor_locator(MultipleLocator(step / 2))
    ax.yaxis.set_major_formatter(StrMethodFormatter("{x:g}"))
    right.yaxis.set_major_formatter(StrMethodFormatter("{x:g}"))
    frame(ax)
    for side in ("left", "right", "top", "bottom"):
        right.spines[side].set_visible(side == "right")
    right.tick_params(
        which="both",
        direction="in",
        top=False,
        left=False,
        right=True,
        labelleft=False,
        labelright=True,
        length=3,
        width=0.65,
        pad=3.5,
    )
    right.tick_params(which="minor", length=1.6, width=0.55)
    bold_ticks(ax, right)
    handles, labels = [], []
    for backend, title, marker in [
        ("groth16", "Groth16", "o"),
        ("plonk", "PLONK", "s"),
    ]:
        handles.extend(
            [
                Patch(
                    facecolor=CONSTRAINT_COLORS[backend],
                    edgecolor="#46515C",
                    linewidth=0.35,
                ),
                Line2D(
                    [],
                    [],
                    color=TIME_COLORS[backend],
                    marker=marker,
                    markerfacecolor=TIME_COLORS[backend],
                    markeredgewidth=0.6,
                    linestyle="none" if kind == "ch" else "-",
                    markersize=3.5,
                    linewidth=0.9,
                ),
            ]
        )
        labels.extend([title + " constraints", title + " time"])
    # Legend sits above the axes without a frame: the frame only helps when a
    # legend covers plotted content, which no longer happens here.
    ax.legend(
        handles,
        labels,
        loc="lower center",
        bbox_to_anchor=(0.5, 1.03),
        ncol=2,
        frameon=False,
        fontsize=7.2,
        borderpad=0,
        labelspacing=0.30,
        columnspacing=0.85,
        handlelength=1.25,
        handletextpad=0.4,
        borderaxespad=0,
    )
    data_labels(fig, ax, right, model, x, bars)
    return fig


def scaling(model, limits):
    base_style()
    plt.rcParams.update({"mathtext.default": "bf"})
    fig, ax = plt.subplots(figsize=(4.6, 3.5))
    fig.subplots_adjust(left=0.155, right=0.845, bottom=0.225, top=0.845)
    right = ax.twinx()
    x, modes = model["x"], model["modes"]
    points = {(p["x"], p["mode"]): p for p in model["points"]}
    for mode in modes:
        _, color, marker = SCALING_STYLES[mode]
        values = [points[k, mode] for k in x]
        right.errorbar(
            x,
            [p["cpu_mean"] for p in values],
            yerr=[p["cpu_sd"] for p in values],
            color=color,
            marker=marker,
            markerfacecolor="none",
            markeredgewidth=0.9,
            markersize=4,
            linestyle="none",
            elinewidth=0.65,
            capsize=1.6,
            capthick=0.65,
            alpha=0.68,
            zorder=2,
        )
        ax.errorbar(
            x,
            [p["time_mean"] for p in values],
            yerr=[p["time_sd"] for p in values],
            color=color,
            marker=marker,
            markersize=4.2,
            linewidth=1.5,
            elinewidth=0.9,
            capsize=2,
            capthick=0.9,
            zorder=5,
        )
    records = model["kind"] == "records"
    ax.set_xlabel(
        "Records per batch" if records else "Requested fields per record",
        labelpad=3,
        fontweight="bold",
    )
    ax.set_ylabel("Proof generation time (s)", labelpad=3, fontweight="bold")
    right.set_ylabel("CPU utilization (%)", labelpad=6, fontweight="bold")
    cpu_max = max(p["cpu_mean"] + p["cpu_sd"] for p in points.values())
    cpu_min = min(p["cpu_mean"] - p["cpu_sd"] for p in points.values())
    right.set_ylim(min(0, cpu_min), 100 if cpu_max <= 100 else nice_upper(cpu_max))
    if cpu_min >= 0 and cpu_max <= 100:
        right.set_yticks([0, 25, 50, 75, 100])
    right.yaxis.set_minor_locator(AutoMinorLocator(2))
    time_max = max(p["time_mean"] + p["time_sd"] for p in points.values())
    time_min = min(p["time_mean"] - p["time_sd"] for p in points.values())
    ax.set_ylim(min(0, time_min), upper(time_max, limits, "time"))
    ax.yaxis.set_minor_locator(AutoMinorLocator(2))
    spacing = min((b - a for a, b in zip(x, x[1:])), default=x[0])
    margin = min(0.8, spacing * 0.4)
    ax.set_xlim(
        0 if records else min(x) - margin, max(x) * 1.03 if records else max(x) + margin
    )
    ax.set_xticks(
        x,
        [str(k) for k in x],
        rotation=45 if records else 0,
        ha="right" if records else "center",
    )
    frame(ax)
    for side in ("left", "right", "top", "bottom"):
        right.spines[side].set_visible(side == "right")
    right.tick_params(
        which="both",
        direction="in",
        top=False,
        left=False,
        right=True,
        labelleft=False,
        labelright=True,
        length=3,
        width=0.65,
        pad=3.5,
    )
    right.tick_params(which="minor", length=1.6, width=0.55)
    bold_ticks(ax, right)
    ax.set_zorder(right.get_zorder() + 1)
    ax.patch.set_visible(False)
    handles = [
        Line2D(
            [],
            [],
            color=SCALING_STYLES[m][1],
            marker=SCALING_STYLES[m][2],
            linestyle="none",
            markersize=4.5,
            label=SCALING_STYLES[m][0],
        )
        for m in modes
    ]
    time_handle = Line2D([], [], color=".25", marker="o", linewidth=1.5, markersize=4.2)
    cpu_handle = Line2D(
        [],
        [],
        color=".25",
        marker="o",
        markerfacecolor="none",
        linestyle="none",
        markersize=4,
        alpha=0.68,
    )
    # Column-major fill: keep all compute modes on the first row and the two
    # axis meanings on the second, as in the proof figures.
    ordered = [handles[0], time_handle, handles[1], cpu_handle, *handles[2:]]
    ordered_labels = [
        SCALING_STYLES[modes[0]][0],
        "Time (left axis)",
        SCALING_STYLES[modes[1]][0],
        "CPU use (right axis)",
    ] + [SCALING_STYLES[m][0] for m in modes[2:]]
    # Same legend treatment as the proof figures: outside the axes, no frame,
    # rows grouped as compute mode then axis meaning.
    fig.legend(
        ordered,
        ordered_labels,
        loc="lower center",
        bbox_to_anchor=(0.5, 0.858),
        ncol=len(modes),
        frameon=False,
        fontsize=7.2,
        columnspacing=1.3,
        handletextpad=0.4,
        handlelength=1.4,
        labelspacing=0.4,
        borderaxespad=0,
    )
    scaling_labels(fig, ax, right, model)
    return fig


def save(model, folder, limits, formats=("png", "pdf", "svg")):
    """Save sibling PDF/PNG/SVG files and the actual, checked axis ranges."""
    allowed = {
        "ch": {"constraints", "time", "constraints_step", "time_step"},
        "ro": {"constraints", "time", "constraints_step", "time_step"},
        "records": {"time"},
        "fields": {"time"},
    }
    require(
        not (set(limits) - allowed[model["kind"]]),
        f'Unknown axis options for {model["figure"]}',
    )
    with plt.rc_context():
        if model["kind"] in ("ch", "ro"):
            fig = proof(model, limits)
        elif model["kind"] in ("records", "fields"):
            fig = scaling(model, limits)
        else:
            raise ValueError("Unsupported figure kind")
        try:
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            for ax in fig.axes:
                if not ax.xaxis.get_visible():
                    continue
                labels = [
                    t for t in ax.get_xticklabels() if t.get_visible() and t.get_text()
                ]
                # Axis-aligned boxes falsely flag the approved rotated 64/128
                # labels: their empty bounding-box corners overlap. Keep the
                # category check for unrotated labels, as in the original plots.
                if any(t.get_rotation() % 360 for t in labels):
                    continue
                boxes = [label.get_window_extent(renderer) for label in labels]
                require(
                    all(a.x1 + 1.5 <= b.x0 for a, b in zip(boxes, boxes[1:])),
                    f'{model["figure"]}: X labels overlap; use fewer categories or adjust the figure layout',
                )
            check_data_labels(fig, renderer)
            axes = [
                {"xlim": list(ax.get_xlim()), "ylim": list(ax.get_ylim())}
                for ax in fig.axes
            ]
            for ext in formats:
                fig.savefig(
                    folder / f'{model["figure"]}.{ext}',
                    dpi=260 if model["kind"] in ("records", "fields") else 320,
                    bbox_inches="tight",
                    pad_inches=0.02,
                )
            return axes
        finally:
            plt.close(fig)
