"""Conventional charts (line, histogram, heatmap, bars) for the HTML report.

The page writer places a ``<chart ...>`` block with declarative attributes; the
numbers come from the run's own rates and per-episode rows, and matplotlib
draws them as inline SVG. The writer never writes plotting code.

Colours are fixed mid-tones that read on both light and dark page backgrounds;
the figure is transparent and text stays live (``svg.fonttype = "none"``) so it
inherits the page font. matplotlib is imported lazily inside ``chart_svg`` so
that importing this module (and the block renderers) works without it.
"""

from __future__ import annotations

import html
import io
import re
import textwrap

from _report_data import ReportDataError

KINDS = ("line", "hist", "heatmap", "bars")

# Mid-tones, legible on white and near-black alike: control purple, edited
# blue, neutral grey for axes, text, gridlines and the noise band.
CONTROL, EDITED, NEUTRAL = "#a2569d", "#3f7fd6", "#8a919e"
_SERIES_COLOURS = [CONTROL, EDITED, "#c98a2b", "#3d9a6a", "#d0625a", "#7a6fd0"]

# Point styles a caller may attach to each plotted point.
# failed = edit whose check failed (hollow); nocheck = edit run without a check,
# drawn filled like an edit (only a failed check is hollow) but named apart in
# the legend, which must not call it passed; norecord = edit the run has no
# verdict record for, drawn neutral grey with its own legend entry, since
# nothing says whether its check passed.
STYLES = ("control", "edit", "failed", "nocheck", "norecord")
_EDIT_STYLES = ("edit", "failed", "nocheck", "norecord")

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
    # Recessive furniture: value gridlines only (none along the categories),
    # drawn behind the data, no top or right frame, and a legend without a box
    # (a box over the gridlines looked pasted on).
    "axes.grid": True,
    "axes.grid.axis": "y",
    "axes.axisbelow": True,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "grid.color": NEUTRAL,
    "grid.alpha": 0.25,
    "grid.linewidth": 0.8,
    "legend.frameon": False,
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


def _clip(iv, rate_axis: bool):
    """Clip an interval to the 0-100 rate axis when one is in use.

    Parameters
    ----------
    iv : tuple[float, float]
        ``(lo, hi)``.
    rate_axis : bool
        Whether the axis is a 0-100 rate axis.

    Returns
    -------
    tuple[float, float]
        The interval, clipped if ``rate_axis``.
    """
    return (max(0.0, iv[0]), min(100.0, iv[1])) if rate_axis else iv


def _draw_points(ax, kind, series, styles, intervals, pos, rate_axis) -> None:
    """Draw ``line`` or ``bars`` data, coloured by role when styles are given.

    Parameters
    ----------
    ax : matplotlib.axes.Axes
        Target axes.
    kind : str
        ``line`` or ``bars``.
    series : dict[str, list[tuple[str, float]]]
        Series name to (label, value) points.
    styles : dict | None
        Series name to a style from ``STYLES`` per point; None colours by
        series position instead.
    intervals : dict | None
        Series name to ``(lo, hi)`` (or None) per point.
    pos : dict[str, int]
        Label to x position.
    rate_axis : bool
        Whether values are percentages (intervals are clipped to 0-100).
    """
    names = list(series)
    for i, name in enumerate(names):
        pts = series[name]
        pt_styles = (styles or {}).get(name) or ["plain"] * len(pts)
        ivs = (intervals or {}).get(name) or [None] * len(pts)
        base = _SERIES_COLOURS[i % len(_SERIES_COLOURS)]

        # --- x positions: bars sit side by side; edit points step right of their control
        xs, seen = [], {}
        for (label, _), st in zip(pts, pt_styles):
            if kind == "bars":
                width = 0.8 / len(names)
                xs.append(pos[label] + (i - (len(names) - 1) / 2) * width)
            elif st in _EDIT_STYLES:
                seen[label] = seen.get(label, 0) + 1
                xs.append(pos[label] + 0.15 * seen[label])
            else:
                xs.append(pos[label])

        # --- a joined line only where every point is a control (or unstyled)
        if kind == "line" and len(pts) > 1 and all(s in ("control", "plain") for s in pt_styles):
            ax.plot(xs, [v for _, v in pts], color=base if pt_styles[0] == "plain" else CONTROL, linewidth=1.2, zorder=2)

        for x, (label, v), st, iv in zip(xs, pts, pt_styles, ivs):
            colour = CONTROL if st == "control" else NEUTRAL if st == "norecord" else EDITED if st in _EDIT_STYLES else base
            gid = f"pt|{name}|{label}|{v:.1f}|{st}"
            if iv:
                lo, hi = _clip(iv, rate_axis)
                ax.vlines(x, lo, hi, color=colour, alpha=0.6, linewidth=1.5, zorder=3)
            if kind == "bars":
                (bar,) = ax.bar(
                    [x], [v], width=0.8 / len(names), zorder=2, gid=gid,
                    facecolor="none" if st == "failed" else colour, edgecolor=colour, linewidth=1.6,
                )
            else:
                ax.plot(
                    [x], [v], marker="s" if st == "control" else "o", markersize=7, zorder=4, linestyle="none",
                    markerfacecolor="none" if st == "failed" else colour, markeredgecolor=colour,
                    markeredgewidth=1.6, gid=gid,
                )
    ax.set_xticks(range(len(pos)), list(pos))
    ax.set_xlim(-0.6, len(pos) - 0.4 + (0.15 * 3 if kind == "line" else 0))


def _draw(ax, fig, kind, series, x_label, y_label, intervals, styles, bands, rate_axis) -> None:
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
    intervals, styles, bands, rate_axis
        See ``chart_svg``.
    """
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    labels = _labels(series)
    pos = {label: i for i, label in enumerate(labels)}
    names = list(series)

    if kind in ("line", "bars"):
        # --- noise bands go behind everything
        for label, lo, hi in bands or []:
            if label in pos:
                lo, hi = _clip((lo, hi), rate_axis)
                ax.fill_between([pos[label] - 0.4, pos[label] + 0.4], [lo, lo], [hi, hi], color=NEUTRAL, alpha=0.2, linewidth=0, zorder=0)
        _draw_points(ax, kind, series, styles, intervals, pos, rate_axis)
        if rate_axis:
            ax.set_ylim(0, 100)

        # --- legend from the roles actually drawn
        used = {s for v in (styles or {}).values() for s in v}
        handles = []
        if "control" in used:
            handles.append(Line2D([], [], marker="s", linestyle="none", color=CONTROL, label="Unmodified control"))
        if "edit" in used:
            handles.append(Line2D([], [], marker="o", linestyle="none", color=EDITED, label="Edit, check passed"))
        if "failed" in used:
            handles.append(Line2D([], [], marker="o", linestyle="none", markerfacecolor="none", markeredgecolor=EDITED, label="Edit, check failed"))
        if "nocheck" in used:
            handles.append(Line2D([], [], marker="o", linestyle="none", color=EDITED, label="Edit, no check"))
        if "norecord" in used:
            handles.append(Line2D([], [], marker="o", linestyle="none", color=NEUTRAL, label="Edit, no record"))
        if bands:
            handles.append(Patch(facecolor=NEUTRAL, alpha=0.2, label="Noise band"))
        if styles is None and len(names) > 1:
            handles = [Patch(color=_SERIES_COLOURS[i % len(_SERIES_COLOURS)], label=n) for i, n in enumerate(names)]
            ax.legend(handles=handles)
        elif handles:
            ax.legend(handles=handles, fontsize=8)
    elif kind == "hist":
        lo, hi = (0, 100) if rate_axis else (None, None)
        for i, name in enumerate(names):
            values = [v for _, v in series[name]]
            ax.hist(
                values, bins=10, range=(lo, hi) if rate_axis else None, alpha=0.6,
                color=_SERIES_COLOURS[i % len(_SERIES_COLOURS)], label=name,
            )
        if rate_axis:
            ax.set_xlim(0, 100)
        if len(names) > 1:
            ax.legend()
    else:  # heatmap: series are rows, labels are columns
        grid = [[dict(series[n]).get(l, float("nan")) for l in labels] for n in names]
        image = ax.imshow(grid, cmap="Blues", aspect="auto", vmin=0, vmax=100 if rate_axis else None)
        ax.grid(False)
        ax.set_xticks(range(len(labels)), labels)
        ax.set_yticks(range(len(names)), names)
        top = 100 if rate_axis else max((v for row in grid for v in row if v == v), default=1)
        for r, row in enumerate(grid):
            for c, v in enumerate(row):
                if v == v:  # not NaN
                    ax.text(c, r, f"{v:.1f}", ha="center", va="center", color="#ffffff" if v > 0.6 * top else "#111111")
        fig.colorbar(image, ax=ax)
    ax.set_xlabel(textwrap.fill(x_label, 60))
    ax.set_ylabel(textwrap.fill(y_label, 40))


def chart_svg(
    kind: str,
    series: dict[str, list[tuple[str, float]]],
    *,
    title: str,
    x_label: str,
    y_label: str,
    intervals: dict | None = None,
    styles: dict | None = None,
    bands: list | None = None,
    rate_axis: bool = False,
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
        The SVG's accessible name (``aria-label``); the page caption carries the visible one.
    x_label, y_label : str
        Axis labels (may be empty).
    intervals : dict | None
        Optional series name to ``(lo, hi)`` (or None) per point, drawn as
        whiskers on ``line`` and ``bars``.
    styles : dict | None
        Optional series name to a role per point: ``control`` (purple),
        ``edit`` (blue), ``failed`` (blue outline, hollow), ``nocheck``
        (blue, filled, its own legend entry) or ``norecord`` (grey, filled,
        its own legend entry: no verdict record). Joined lines are
        drawn only through series made of controls.
    bands : list | None
        Optional ``(label, lo, hi)`` grey noise bands behind that x label.
    rate_axis : bool
        Values are percentages: the rate axis is fixed to 0-100 and whiskers
        and bands are clipped to it.

    Returns
    -------
    str
        Transparent ``<svg>`` markup without prolog or fixed size, so CSS sizes
        it. Each plotted point sits in a ``<g id="pt|series|label|value|style">``.

    Raises
    ------
    ReportDataError
        For an unknown kind or no data.
    ImportError
        If matplotlib is not installed.
    """
    if kind not in KINDS:
        raise ReportDataError(f"unknown chart kind '{kind}' (use {', '.join(KINDS)})")
    if not series or not any(series.values()):
        raise ReportDataError("chart has no data")

    import matplotlib
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    with matplotlib.rc_context(_RC):
        # A bare Figure (no pyplot) keeps global backend state out of it.
        fig = Figure(figsize=(6.4, 4.0))
        FigureCanvasAgg(fig)
        ax = fig.add_subplot()
        _draw(ax, fig, kind, series, x_label, y_label, intervals, styles, bands, rate_axis)
        fig.tight_layout()
        buf = io.StringIO()
        fig.savefig(buf, format="svg", transparent=True, metadata={"Date": None})

    svg = buf.getvalue()
    svg = svg[svg.index("<svg") :]
    # Drop the fixed pt size so CSS controls width; keep the viewBox.
    svg = re.sub(r'(<svg\b[^>]*?)\s+width="[^"]*"\s+height="[^"]*"', r"\1", svg, count=1)
    svg = svg.replace("<svg", '<svg role="img"', 1)
    # matplotlib lays text out with DejaVu Sans metrics but the live text should
    # wear the page's UI font, like the hand-drawn charts beside it.
    svg = svg.replace("'DejaVu Sans'", "var(--f-ui)")
    # An aria-label, not a <title>: browsers show a <title> as a slow tooltip
    # over the whole chart, covering the chart's own tips.
    return svg.replace("<svg", f'<svg aria-label="{html.escape(title, quote=True)}"', 1)
