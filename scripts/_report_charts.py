"""Conventional charts (line, histogram, heatmap, bars) for the HTML report.

The page writer places a ``<chart ...>`` block with declarative attributes; the
numbers come from the run's own rates and per-episode rows, and matplotlib
draws them as inline SVG. The writer never writes plotting code.

Colours are fixed mid-tones that read on both light and dark page backgrounds;
the figure is transparent and text stays live (``svg.fonttype = "none"``) so it
inherits the page font.
"""

from __future__ import annotations

import html
import io
import re

import matplotlib
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from _report_data import ReportDataError

KINDS = ("line", "hist", "heatmap", "bars")

# Mid-tones, legible on white and near-black alike: control purple, edited
# blue, neutral grey for axes, text and gridlines.
CONTROL, EDITED, NEUTRAL = "#a2569d", "#3f7fd6", "#8a919e"
_SERIES_COLOURS = [CONTROL, EDITED, "#c98a2b", "#3d9a6a", "#d0625a", "#7a6fd0"]

_RC = {
    "svg.fonttype": "none",
    "svg.hashsalt": "prism-report",
    "font.family": "DejaVu Sans",
    "font.size": 10,
    "text.color": NEUTRAL,
    "axes.labelcolor": NEUTRAL,
    "axes.edgecolor": NEUTRAL,
    "xtick.color": NEUTRAL,
    "ytick.color": NEUTRAL,
    "axes.grid": True,
    "grid.color": NEUTRAL,
    "grid.alpha": 0.25,
    "grid.linewidth": 0.8,
    "legend.facecolor": "none",
    "legend.edgecolor": NEUTRAL,
    "legend.framealpha": 1.0,
}


def _labels(series: dict[str, list[tuple[str, float]]]) -> list[str]:
    """Union of x labels across series, in first-seen order.

    Parameters
    ----------
    series : dict[str, list[tuple[str, float]]]
        Series name to (label, value) points.

    Returns
    -------
    list[str]
        Labels without repeats.
    """
    seen: dict[str, None] = {}
    for points in series.values():
        for label, _ in points:
            seen.setdefault(label)
    return list(seen)


def _draw(ax, fig, kind, series, x_label, y_label, intervals) -> None:
    """Draw one chart kind onto ``ax``.

    Parameters
    ----------
    ax : matplotlib.axes.Axes
        Target axes.
    fig : matplotlib.figure.Figure
        Owning figure (for the heatmap colour bar).
    kind : str
        One of ``KINDS``.
    series : dict[str, list[tuple[str, float]]]
        Series name to (label, value) points.
    x_label, y_label : str
        Axis labels.
    intervals : dict | None
        Series name to a list of ``(lo, hi)`` or None, aligned to its points.
    """
    labels = _labels(series)
    pos = {label: i for i, label in enumerate(labels)}
    names = list(series)

    if kind == "line":
        for i, name in enumerate(names):
            xs = [pos[l] for l, _ in series[name]]
            ys = [v for _, v in series[name]]
            colour = _SERIES_COLOURS[i % len(_SERIES_COLOURS)]
            ax.plot(xs, ys, marker="o", color=colour, label=name)
            for x, iv in zip(xs, (intervals or {}).get(name, [None] * len(xs))):
                if iv:
                    ax.vlines(x, iv[0], iv[1], color=colour, alpha=0.5, linewidth=1.5)
        ax.set_xticks(range(len(labels)), labels)
    elif kind == "bars":
        width = 0.8 / len(names)
        for i, name in enumerate(names):
            xs = [pos[l] + (i - (len(names) - 1) / 2) * width for l, _ in series[name]]
            ys = [v for _, v in series[name]]
            colour = _SERIES_COLOURS[i % len(_SERIES_COLOURS)]
            ax.bar(xs, ys, width=width, color=colour, label=name)
            ivs = (intervals or {}).get(name)
            if ivs:
                # Asymmetric error bars: distances from the bar top to each bound.
                lo = [y - iv[0] if iv else 0 for y, iv in zip(ys, ivs)]
                hi = [iv[1] - y if iv else 0 for y, iv in zip(ys, ivs)]
                ax.errorbar(xs, ys, yerr=[lo, hi], fmt="none", ecolor=NEUTRAL, capsize=3)
        ax.set_xticks(range(len(labels)), labels)
    elif kind == "hist":
        for i, name in enumerate(names):
            values = [v for _, v in series[name]]
            ax.hist(values, bins=10, alpha=0.6, color=_SERIES_COLOURS[i % len(_SERIES_COLOURS)], label=name)
    else:  # heatmap: series are rows, labels are columns
        grid = [[dict(series[n]).get(l, float("nan")) for l in labels] for n in names]
        image = ax.imshow(grid, cmap="Blues", aspect="auto", vmin=0)
        ax.grid(False)
        ax.set_xticks(range(len(labels)), labels)
        ax.set_yticks(range(len(names)), names)
        for r, row in enumerate(grid):
            for c, v in enumerate(row):
                if v == v:  # not NaN
                    ax.text(c, r, f"{v:.1f}", ha="center", va="center", color="#111111" if v < 60 else "#ffffff")
        fig.colorbar(image, ax=ax)
    if kind != "heatmap" and len(names) > 1:
        ax.legend()
    ax.set_xlabel(x_label)
    ax.set_ylabel(y_label)


def chart_svg(
    kind: str,
    series: dict[str, list[tuple[str, float]]],
    *,
    title: str,
    x_label: str,
    y_label: str,
    intervals: dict | None = None,
) -> str:
    """Draw a chart and return it as an inline ``<svg>`` string.

    Parameters
    ----------
    kind : str
        ``line``, ``hist``, ``heatmap`` or ``bars``.
    series : dict[str, list[tuple[str, float]]]
        Series name to (label, value) points. For ``heatmap`` the series are
        rows and the labels columns; for ``hist`` the values are per-episode
        and the labels are ignored.
    title : str
        Used as the SVG ``<title>`` (the page caption carries the visible one).
    x_label, y_label : str
        Axis labels (may be empty).
    intervals : dict | None
        Optional series name to ``(lo, hi)`` (or None) per point, drawn as
        interval whiskers on ``line`` and ``bars``.

    Returns
    -------
    str
        Transparent ``<svg>`` markup without prolog or fixed size, so CSS sizes it.
    """
    if kind not in KINDS:
        raise ReportDataError(f"unknown chart kind '{kind}' (use {', '.join(KINDS)})")
    if not series or not any(series.values()):
        raise ReportDataError("chart has no data")

    with matplotlib.rc_context(_RC):
        # A bare Figure (no pyplot) keeps global backend state out of it.
        fig = Figure(figsize=(6.4, 4.0))
        FigureCanvasAgg(fig)
        ax = fig.add_subplot()
        _draw(ax, fig, kind, series, x_label, y_label, intervals)
        fig.tight_layout()
        buf = io.StringIO()
        fig.savefig(buf, format="svg", transparent=True, metadata={"Date": None})

    svg = buf.getvalue()
    svg = svg[svg.index("<svg") :]
    # Drop the fixed pt size so CSS controls width; keep the viewBox.
    svg = re.sub(r'(<svg\b[^>]*?)\s+width="[^"]*"\s+height="[^"]*"', r"\1", svg, count=1)
    svg = svg.replace("<svg", '<svg role="img"', 1)
    return svg.replace(">", f"><title>{html.escape(title)}</title>", 1)
