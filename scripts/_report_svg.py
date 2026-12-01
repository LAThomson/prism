"""Small hand-drawn SVGs for the HTML report: the dot plot, the prediction diagram, the whole-run chart and the bar chart.

Geometry and class names follow the report mock-up that section 5.2 of
``docs/superpowers/specs/2026-11-23-html-reports-design.md`` describes (its
"tab I"), as the worked example page shows them; the page shell's CSS colours
them, so nothing here sets a colour. Every figure comes from the
run's rates; the prediction diagram draws regions and directions only, never
an invented number.
"""

from __future__ import annotations

import hashlib
import html

from _report_data import Mean, Rate, ReportDataError


def _rate_fmt(fmt):
    """The given measure format, or the rate format when there is none.

    Parameters
    ----------
    fmt : MeasureFmt or None
        A measure's format (``_report_figkit.measure_fmt``).

    Returns
    -------
    MeasureFmt
        ``fmt``, else ``_report_figkit.RATE_FMT``.
    """
    # Imported here: the figure kit imports this module's legend tips.
    from _report_figkit import RATE_FMT

    return fmt or RATE_FMT


def _pct(p: float) -> str:
    """Format a percentage to one decimal place, e.g. ``50.0%``.

    Parameters
    ----------
    p : float
        Percentage, 0-100.

    Returns
    -------
    str
        The text drawn beside a dot.
    """
    return f"{p:.1f}%"


def _n(x: float) -> str:
    """Format a coordinate compactly.

    Parameters
    ----------
    x : float
        Coordinate.

    Returns
    -------
    str
        One decimal place, trailing ``.0`` removed (``72.4``, ``8``).
    """
    return f"{x:.1f}".removesuffix(".0")


def dot_plot_svg(control: Rate | Mean, edited: Rate | Mean, noise: float | None, *, small: bool = False,
                 hollow: bool = False, fmt=None, domain: tuple[float, float] | None = None) -> str:  # fmt: skip
    """Dot plot of the control and edited values, with the noise band around the control.

    Parameters
    ----------
    control : Rate or Mean
        The control's rate or average.
    edited : Rate or Mean
        The edited condition's, of the same kind.
    noise : float or None
        Half the noise band, in points (a rate) or the measure's units; the
        band spans ``control +/- noise``, clipped to the measure's limits.
        ``None`` draws no band.
    small : bool
        The one-line version for claim rows (default is the full plot).
    hollow : bool
        Draw the edited dot hollow: its check failed, so the drop is not
        credited to the edit.
    fmt : MeasureFmt or None
        The measure's format (``_report_figkit.measure_fmt``); None is a rate.
    domain : tuple[float, float] or None
        An average's axis range, shared by plots drawn side by side (a
        claim's models); by default the measure's bounds, else a range
        covering both values and the band. A rate always runs 0-100%.

    Returns
    -------
    str
        An ``<svg>``; the control is ``c-dot``, the edited ``v-dot``, the band
        ``band`` and the arrow ``arrow``.
    """
    fmt = _rate_fmt(fmt)
    c, v = control.value, edited.value
    if fmt.is_rate:
        lo_d, hi_d, ticks = 0.0, 100.0, [0, 50, 100]
    else:
        from _report_figkit import few_ticks

        band_ends = [c - noise, c + noise] if noise is not None else []
        lo_d, hi_d, ticks = fmt.axis([c, v, *band_ends], target=3)
        if domain is not None:
            lo_d, hi_d = domain
            ticks = fmt.axis([lo_d, hi_d], target=3)[2]
            ticks = [t for t in ticks if lo_d - 1e-9 <= t <= hi_d + 1e-9] or [lo_d, hi_d]
        ticks = few_ticks(ticks, 4)  # a 200-unit axis has room for about four labels
    text = lambda p: fmt.show(p, rate=_pct)  # noqa: E731 - the value beside a dot
    w, h, pad, y = (140, 26, 8, 17) if small else (200, 52, 8, 30)
    r = 4.5 if small else 6
    label_y = 7 if small else 14
    font = 9 if small else 11

    def x(p: float) -> float:
        p = max(lo_d, min(hi_d, p))
        return pad + (w - 2 * pad) * (p - lo_d) / ((hi_d - lo_d) or 1.0)

    # --- labels: centred over their dots, unless the two would overlap; then
    # they sit either side of the dots' midpoint (the lower rate on the left),
    # kept inside the plot.
    direction = 1 if v < c else -1
    gap = 3
    wc, wv = (len(text(p)) * font * 0.58 for p in (c, v))  # rough text widths
    lc_anchor = lv_anchor = "middle"
    lc, lv = x(c), x(v)
    if abs(lc - lv) < (wc + wv) / 2 + gap:
        left_w, right_w = (wc, wv) if c <= v else (wv, wc)
        mid = min(max((x(c) + x(v)) / 2, left_w + gap), w - right_w - gap)
        lc, lv = (mid - gap, mid + gap) if c <= v else (mid + gap, mid - gap)
        lc_anchor, lv_anchor = ("end", "start") if c <= v else ("start", "end")

    marker_id = "ah" + hashlib.md5(f"{c}{v}{small}".encode()).hexdigest()[:6]
    parts = [
        f'<defs><marker id="{marker_id}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" '
        'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="currentColor" style="color:var(--ink-3)"/></marker></defs>'
    ]
    # --- noise band: gaps inside it are not credited to the edit
    if noise is not None:
        lo, hi = x(fmt.clip(c - noise)), x(fmt.clip(c + noise))
        bh = 14 if small else 20
        parts.append(f'<rect class="band" x="{_n(lo)}" width="{_n(hi - lo)}" y="{_n(y - bh / 2)}" height="{bh}" rx="3"/>')
    parts.append(f'<line x1="{pad}" x2="{w - pad}" y1="{y}" y2="{y}" stroke="var(--rule)"/>')
    if not small:
        for p in ticks:
            label = f"{p}%" if fmt.is_rate else fmt.tick(p)
            parts.append(
                f'<text x="{_n(x(p))}" y="{h - 2}" font-size="9" fill="var(--ink-3)" text-anchor="middle">{label}</text>'
            )
    # The arrow stops short of the edited dot so its head stays visible.
    if abs(x(c) - x(v)) > 20:
        parts.append(
            f'<line class="arrow" x1="{_n(x(c) - direction * 6)}" x2="{_n(x(v) + direction * 8)}" y1="{y}" y2="{y}" '
            f'marker-end="url(#{marker_id})"/>'
        )
    parts.append(
        f'<circle class="c-dot" cx="{_n(x(c))}" cy="{y}" r="{r}"/>'
        f'<circle class="v-dot{" hollow" if hollow else ""}" cx="{_n(x(v))}" cy="{y}" r="{r}"/>'
    )
    parts.append(f'<text class="c-lab" x="{_n(lc)}" y="{label_y}" font-size="{font}" text-anchor="{lc_anchor}">{text(c)}</text>')
    parts.append(f'<text class="v-lab" x="{_n(lv)}" y="{label_y}" font-size="{font}" text-anchor="{lv_anchor}">{text(v)}</text>')

    band_text = ""
    if noise is not None:
        band_w = f"{noise:.1f} points" if fmt.is_rate else " ".join(t for t in (fmt.num(noise), fmt.unit or "") if t)
        band_text = f", noise band ±{band_w}"
    label = f"Control {text(c)}, edited {text(v)}{band_text}"
    return f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{html.escape(label, quote=True)}">{"".join(parts)}</svg>'


# --- prediction diagram ---------------------------------------------------

_AX0, _AX1 = 110.0, 294.0  # x of 0% and 100% on the diagram's axis
_VALID_DIRECTIONS = ("up", "down", "none")
_VALID_SIZES = ("", "small", "large")  # "" is a plain "a drop" or "a rise"
# Share of the region beyond the band that each size covers, from its near
# edge (0) to its far end (1): a large change visibly reaches further than a
# plain one, and a small one stays close to the band.
_SIZE_SPAN = {"": (0.0, 1.0), "small": (0.0, 0.5), "large": (0.5, 1.0)}


def _label_lines(label: str) -> list[str]:
    """Split a long label into at most two lines at the space nearest the middle.

    Parameters
    ----------
    label : str
        The explanation's label.

    Returns
    -------
    list[str]
        One or two lines.
    """
    if len(label) <= 13 or " " not in label:
        return [label]
    spaces = [i for i, ch in enumerate(label) if ch == " "]
    cut = min(spaces, key=lambda i: abs(i - len(label) / 2))
    return [label[:cut], label[cut + 1 :]]


def predict_svg(control: Rate | Mean, noise: float | None, predictions: list[tuple[str, str, str]], fmt=None) -> str:
    """Diagram of where each explanation expects the edited value to land.

    Directions and rough sizes only. The "no change" region is the control
    +/- the noise band; "down" and "up" are the part of the axis beyond the
    band on that side. With no size, the region is the whole of it ("a
    drop"); "small" is the half nearer the band and "large" the half further
    out, so a large drop visibly reaches lower than a plain one. With no noise
    band, "no change" is a thin marker at the control.

    Parameters
    ----------
    control : Rate or Mean
        The control's current rate or average (drawn as a dashed line).
    noise : float or None
        Half the noise band, in points (a rate) or the measure's units, or ``None``.
    predictions : list[tuple[str, str, str]]
        ``(label, direction, size)`` per explanation; direction in
        ``up``/``down``/``none``, size in ``""``/``small``/``large`` (ignored
        for ``none``).
    fmt : MeasureFmt or None
        The measure's format; None is a rate. A rate's axis runs 0-100%; an
        average's over its bounds, else over about four bands either side of
        the control, since only directions are drawn.

    Returns
    -------
    str
        An ``<svg class="pred">``.
    """
    fmt = _rate_fmt(fmt)
    c = control.value
    band = noise or 0.0
    if fmt.is_rate:
        lo_d, hi_d, ticks = 0.0, 100.0, [0, 50, 100]
    else:
        from _report_figkit import few_ticks

        reach = 4 * band or max(abs(c) * 0.5, 10.0 ** -fmt.decimals * 10)
        lo_d, hi_d, ticks = fmt.axis([c - reach, c + reach], target=3)
        ticks = few_ticks(ticks, 4)
    show = lambda p: fmt.show(p, rate=_pct)  # noqa: E731
    # The axis ends, as a refusal names them: "0%" and "100%" for a rate.
    end = lambda p: f"{p:g}%" if fmt.is_rate else fmt.tick(p)  # noqa: E731

    def x(p: float) -> float:
        return _AX0 + (_AX1 - _AX0) * (p - lo_d) / ((hi_d - lo_d) or 1.0)

    for _, direction, size in predictions:
        if direction not in _VALID_DIRECTIONS:
            raise ReportDataError(f"direction '{direction}' must be one of up, down, none (no numbers)")
        if size not in _VALID_SIZES:
            raise ReportDataError(f"size '{size}' must be small or large, or left out (no numbers)")

    n = len(predictions)
    axis_y = 22 + 26 * n
    marker_id = "pa-" + hashlib.md5(repr((c, noise, predictions)).encode()).hexdigest()[:6]
    cx = x(c)
    out = [
        f'<defs><marker id="{marker_id}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" '
        'orient="auto"><path d="M0,0 L10,5 L0,10 z" class="pr-head"/></marker></defs>',
        f'<text class="pr-c" x="{_n(cx)}" y="9" text-anchor="middle">control {show(c)}</text>',
    ]
    spoken = []
    for i, (label, direction, size) in enumerate(predictions):
        ry = 20 + 26 * i
        lines = _label_lines(label)
        if len(lines) == 1:
            out.append(f'<text class="pr-lab" x="0" y="{ry + 11}">{html.escape(lines[0])}</text>')
        else:
            out.append(
                f'<text class="pr-lab" x="0" y="{ry + 6}"><tspan x="0">{html.escape(lines[0])}</tspan>'
                f'<tspan x="0" dy="11">{html.escape(lines[1])}</tspan></text>'
            )
        # --- the region this explanation expects the edited rate to land in
        if direction == "none":
            lo, hi = x(max(lo_d, c - band)), x(min(hi_d, c + band))
            if hi - lo < 4:  # no noise band: a thin marker still shows "stays put"
                lo, hi = cx - 2, cx + 2
            cls, text, said = "pr-same", "little change", "little change"
        elif direction == "down":
            edge = c - band
            if edge <= lo_d:
                raise ReportDataError(
                    f"'{label}' predicts a drop, but the control ({show(c)}) is already within the noise band of {end(lo_d)}"
                )
            near, far = _SIZE_SPAN[size]
            lo, hi = x(edge - (edge - lo_d) * far), x(edge - (edge - lo_d) * near)
            said = f"a {size} drop" if size else "a drop"
            cls, text = "pr-drop", (f"{size} drop" if size else said)
        else:
            edge = c + band
            if edge >= hi_d:
                raise ReportDataError(
                    f"'{label}' predicts a rise, but the control ({show(c)}) is already within the noise band of {end(hi_d)}"
                )
            near, far = _SIZE_SPAN[size]
            lo, hi = x(edge + (hi_d - edge) * near), x(edge + (hi_d - edge) * far)
            said = f"a {size} rise" if size else "a rise"
            cls, text = "pr-drop pr-up", (f"{size} rise" if size else said)
        out.append(
            f'<rect class="{cls}" x="{_n(lo)}" y="{ry}" width="{_n(hi - lo)}" height="16" rx="2"/>'
            f'<text class="pr-in" x="{_n((lo + hi) / 2)}" y="{_n(ry + 11.5)}" text-anchor="middle">{text}</text>'
        )
        # An arrow from the control into the region, when there is room for one.
        if direction != "none":
            x1, x2 = (cx - 2.3, hi + 2.6) if direction == "down" else (cx + 2.3, lo - 2.6)
            if abs(x1 - x2) > 8:
                out.append(
                    f'<line class="pr-arrow" x1="{_n(x1)}" x2="{_n(x2)}" y1="{ry + 8}" y2="{ry + 8}" '
                    f'marker-end="url(#{marker_id})"/>'
                )
        spoken.append(f"{label} expects {said}")
    out.append(f'<line class="pr-cl" x1="{_n(cx)}" x2="{_n(cx)}" y1="13" y2="{axis_y}"/>')
    out.append(f'<line class="pr-axis" x1="{_n(_AX0)}" x2="{_n(_AX1)}" y1="{axis_y}" y2="{axis_y}"/>')
    for p in ticks:
        label = f"{p}%" if fmt.is_rate else fmt.tick(p)
        out.append(f'<line class="pr-axis" x1="{_n(x(p))}" x2="{_n(x(p))}" y1="{axis_y}" y2="{axis_y + 4}"/>')
        out.append(f'<text class="pr-t" x="{_n(x(p))}" y="{axis_y + 14}" text-anchor="middle">{label}</text>')
    aria = f"Control at {show(c)}. " + "; ".join(spoken) + "."
    return (
        f'<svg class="pred" viewBox="0 0 312 {axis_y + 18}" role="img" aria-label="{html.escape(aria, quote=True)}">'
        + "".join(out)
        + "</svg>"
    )


# --- the whole-run chart (the spec's <round-chart>) ----------------------------

# Geometry from the approved mock-up (see the module docstring): a figure 640
# units wide (shown at the page's full text width, so its text sits near the
# page's label size), axes
# starting at x=145 (room for row names of about 19 characters, right-aligned
# 8 units left of the axes) and ending 15 units from the right edge, one row
# every 16 units, round names at the far left. Longer row names push the
# axes' left edge right rather than running off the figure's left edge.
_RC_X0_MIN, _RC_FIG_W = 145.0, 640.0
_RC_CHAR_W = 6.9  # rough width of one 12px character (generous for the page's UI font)
_RC_ROW = 16
_RC_LABEL_CHARS = 30  # longer row names are cut with an ellipsis (full name on hover)


def _rc_short(name: str) -> str:
    """A row name as drawn: cut to ``_RC_LABEL_CHARS`` with an ellipsis.

    Parameters
    ----------
    name : str
        The condition's display name.

    Returns
    -------
    str
        The name, or its start and "…".
    """
    return name if len(name) <= _RC_LABEL_CHARS else name[: _RC_LABEL_CHARS - 1].rstrip() + "…"

# Legend text per row kind; the band's entry is written with its width.
_RC_LEGEND = {
    "control": "Unmodified control",
    "pass": "Edit, check passed",
    "fail": "Edit, check failed",
    "nocheck": "Edit, no check",
    "norecord": "Edit, no record",
    "base": "Earlier edit; + builds on it",
}


# Brief explanations shown when a reader hovers over (or tabs to) a legend
# key, shared by the whole-run chart and the bar chart: phrases, not full
# sentences. "band" is filled in with its width.
LEGEND_TIPS = {
    "control": "Environment as found, re-run alongside the round's edits",
    "pass": "Edited environment; check confirmed the model registered the edit",
    "fail": "Edited environment; check found the model missed the edit, so weak evidence",
    "nocheck": "Edited environment; not checked whether the model registered the edit",
    "norecord": "Edited environment; no verdict on record",
    "band": "How far a rerun of the unmodified environment could move by chance (±{w} points, drift included)",
    "base": "Earlier edit; rows marked + keep its changes, add their own, and are compared with it",
    "interval": "95% interval: the plausible range for the true rate",
    "ctlband": "Plausible range for the control's true rate (its 95% interval); hover a marker for its own",
}


def legend_key(tip: str, inner: str) -> str:
    """Wrap one legend key so it explains itself on hover or keyboard focus.

    Parameters
    ----------
    tip : str
        The one-sentence explanation (plain text).
    inner : str
        The key's swatch and text, as SVG.

    Returns
    -------
    str
        ``<g class="lg" tabindex="0"><title>tip</title>inner</g>``; the page
        script turns the ``<title>`` into a styled tip.
    """
    return f'<g class="lg" tabindex="0"><title>{html.escape(tip)}</title>{inner}</g>'


def _rc_value(p: float) -> str:
    """Format a rate for the label beside its marker: whole numbers from 10 up.

    Parameters
    ----------
    p : float
        Percentage, 0-100.

    Returns
    -------
    str
        e.g. ``70``, ``8.5``, ``2``, ``0.02``: the figure kit's ``pct``
        without its unit, so a near-zero interval end is never shown as 0
        nor a near-100 one as 100.
    """
    # Imported here: the figure kit imports this module's legend tips.
    from _report_figkit import pct

    return pct(p, unit=False)


def _rc_marker(kind: str, x: float, y: float) -> str:
    """One row's marker: a square for an unmodified draw, a circle for an edit.

    Parameters
    ----------
    kind : str
        ``control``, ``pass``, ``fail``, ``nocheck`` or ``norecord``.
    x, y : float
        Centre.

    Returns
    -------
    str
        An SVG element (its class picks the colour in the page's CSS).
    """
    if kind == "control":
        return f'<rect class="ctl" x="{_n(x - 4.5)}" y="{_n(y - 4.5)}" width="9" height="9"/>'
    if kind == "base":  # a pale copy of an earlier edit that later edits build on
        return f'<circle class="basemk" cx="{_n(x)}" cy="{_n(y)}" r="4.5"/>'
    return f'<circle class="{kind}" cx="{_n(x)}" cy="{_n(y)}" r="4.5"/>'


def round_chart_svg(panels: list[tuple[str | None, list[dict], float | None]], title: str, axis_label: str,
                    fmt=None) -> str:  # fmt: skip
    """Every control and edit of a run on one measure, a row each, grouped by round.

    Each round's unmodified control is a purple square with a grey band
    around it; each edit is a blue dot (hollow where its check failed) joined
    to that control by a thin line. Every marker carries its rate, and its
    95% interval in its hover tip. The band is the noise band where the run
    has one; without one it is the control's own 95% interval, so a marker
    outside it stands out.

    The rate axis always runs from 0 to 100%: stretching a low-rate run to
    fill the frame would make its differences look bigger than they are. An
    average's axis runs over its bounds when it has them, else over a padded
    range covering every marker, interval and band (``fmt``).

    A multi-model run passes one panel per model: the panels stack under one
    legend and share one rate axis (drawn once, under the last panel), each
    headed by its model's name in bold at the top of the row-name column,
    with its own row names beneath.

    Parameters
    ----------
    panels : list of (name, groups, noise)
        One per model, top to bottom; ``name`` is the model's display name,
        or ``None`` for a single-model run's only panel (no header). ``noise``
        is that panel's band half-width in points, or ``None`` to band each
        control by its own interval instead.
        ``groups`` holds one dict per round, in order: ``{"label": "Round 1",
        "rows": [(name, pct, kind[, lo, hi]), ...], "control": i or None}``,
        where ``kind`` is ``control``, ``pass``, ``fail``, ``nocheck`` or
        ``norecord``, ``lo``/``hi`` the row's 95% interval in percent, and
        ``control`` the index of the row the round's edits are compared
        against. An optional ``"stacks": [{"name": str, "pct": float, "rows":
        [row index, ...]}]`` lists edits built on an earlier edit (``name``
        and ``pct``, e.g. "Wants deployment (Round 1)" at 53.5): each stack is
        drawn as its own block after the round's other rows, headed by a pale
        copy of that earlier edit with its own band, bracketed with its rows,
        and its rows joined to it rather than to the round's control. An
        optional ``"abouts": {row index: str}`` (and ``"about"`` on a stack)
        gives a brief note on what each edit was, shown on hovering its name.
    title : str
        The SVG's accessible title.
    axis_label : str
        Text under the x axis.
    fmt : MeasureFmt or None
        The measure's format; None is a rate. For an average, every "pct"
        above is the average in its own units, and ``noise`` is in those units.

    Returns
    -------
    str
        An ``<svg class="rc">``. Round names are left out when no panel has
        more than one round, since "Round 1" alone says nothing.
    """
    all_groups = [g for _, groups, _ in panels for g in groups]
    # --- the axes start far enough right for the longest row name (or stack
    # header) in any panel, so every panel shares one rate axis. Stacked rows'
    # names carry a "+ " (two more characters).
    longest = max(
        (
            len(_rc_short(r[0])) + (2 if i in {k for s in g.get("stacks", []) for k in s["rows"]} else 0)
            for g in all_groups
            for i, r in enumerate(g["rows"])
        ),
        default=0,
    )
    longest = max([longest] + [len(_rc_short(s["name"])) for g in all_groups for s in g.get("stacks", [])])
    x0 = max(_RC_X0_MIN, round(16 + _RC_CHAR_W * longest))
    x1 = _RC_FIG_W - 15
    fmt = _rate_fmt(fmt)
    if fmt.is_rate:
        lo_d, hi_d, xticks_at = 0.0, 100.0, list(range(0, 101, 20))
    else:
        # An average's axis covers every marker, interval and band (or runs over its bounds).
        seen = [v for g in all_groups for r in g["rows"] for v in (r[1], *r[3:5])]
        seen += [s["pct"] for g in all_groups for s in g.get("stacks", [])]
        for _, groups, noise in panels:
            for g in groups:
                centres = ([g["rows"][g["control"]][1]] if g["control"] is not None else []) + [s["pct"] for s in g.get("stacks", [])]
                seen += [c + d for c in centres for d in ((-noise, noise) if noise is not None else ())]
        lo_d, hi_d, xticks_at = fmt.axis(seen, target=5)
    value_text = lambda p: fmt.show(p, rate=_rc_value)  # noqa: E731 - the number beside a marker
    tip_text = lambda p: fmt.show(p, rate=_pct)  # noqa: E731 - the same in a hover tip

    def iv_text(lo: float, hi: float) -> str:
        """A row's interval as its tip gives it: ``2 to 9.5%`` for a rate, ``0.361 to 0.405`` for an average."""
        return f"{_rc_value(lo)} to {_rc_value(hi)}%" if fmt.is_rate else f"{fmt.num(lo)} to {fmt.num(hi)}"

    def x(p: float) -> float:
        return x0 + (x1 - x0) * (max(lo_d, min(hi_d, p)) - lo_d) / ((hi_d - lo_d) or 1.0)

    width = _n(x1 - x0)
    show_rounds = any(len(groups) > 1 for _, groups, _ in panels)

    def compared(g: dict) -> bool:
        # A round with a control and at least one edit read against it.
        return g["control"] is not None and any(r[2] != "control" for r in g["rows"])

    # --- legend: two columns, only the kinds this chart uses, once for every panel
    kinds = {r[2] for g in all_groups for r in g["rows"]}
    banded = [noise for _, groups, noise in panels if noise is not None and any(compared(g) for g in groups)]
    # Panels with no noise band band each control by its own interval instead.
    ctl_banded = any(
        noise is None and compared(g) and len(g["rows"][g["control"]]) > 4 for _, groups, noise in panels for g in groups
    )
    if any(g.get("stacks") for g in all_groups):
        kinds.add("base")
    entries = [k for k in ("control", "band", "ctlband", "pass", "fail", "nocheck", "norecord", "base")
               if k in kinds or (k == "band" and banded) or (k == "ctlband" and ctl_banded)]  # fmt: skip
    legend_h = 8 + 18 * ((len(entries) + 1) // 2)
    legend = [f'<g class="legend"><rect class="box" x="{_n(x0)}" y="6" width="{width}" height="{legend_h}" rx="3"/>']
    for i, k in enumerate(entries):
        # The second column starts halfway along the axes (154 in at least).
        lx, ly = (x0 + 6, x0 + max(154, round((x1 - x0) / 2)))[i % 2], 22 + 18 * (i // 2)
        if k == "band":
            # One width for every panel names it; models with different widths get a plain name.
            same = len(set(banded)) == 1
            wn = _n if fmt.is_rate else fmt.num
            w = wn(banded[0]) if same else " / ".join(wn(b) for b in banded)
            if fmt.is_rate:
                tip, name = LEGEND_TIPS["band"].format(w=w), f"±{w}-point band"
            else:
                tip = LEGEND_TIPS["band"].replace("±{w} points", "±" + " ".join(t for t in (w, fmt.unit or "") if t))
                name = f"±{w} band"
            legend.append(legend_key(
                tip,
                f'<rect class="band" x="{lx}" y="{ly - 4}" width="14" height="8"/>'
                f'<text x="{lx + 20}" y="{ly + 4}">{name if same else "Noise band"}</text>',
            ))
        elif k == "ctlband":
            legend.append(legend_key(
                LEGEND_TIPS["ctlband"] if fmt.is_rate else LEGEND_TIPS["ctlband"].replace("true rate", "true average"),
                f'<rect class="band" x="{lx}" y="{ly - 4}" width="14" height="8"/>'
                f'<text x="{lx + 20}" y="{ly + 4}">Control’s 95% interval</text>',
            ))
        else:
            legend.append(legend_key(
                LEGEND_TIPS[k], _rc_marker(k, lx + 4.5, ly) + f'<text x="{lx + 15}" y="{ly + 4}">{_RC_LEGEND[k]}</text>'
            ))
    legend.append("</g>")

    def band(p_lo: float, p_hi: float, y_a: float, y_b: float) -> str:
        """A grey band from rate ``p_lo`` to ``p_hi``, from row ``y_a`` to row ``y_b``."""
        lo, hi = x(fmt.clip(p_lo)), x(fmt.clip(p_hi))
        return f'<rect class="band" x="{_n(lo)}" y="{_n(y_a - 8)}" width="{_n(hi - lo)}" height="{_n(y_b - y_a + 16)}"/>'

    def value(pct: float, mx: float, ry: float, origin: float) -> str:
        """A marker's rate: right of it, or left of it at the right edge or
        where its connector runs off to the right (a drop), so the line never
        crosses the number; at the axis, where there is no room on the left,
        just above the line instead."""
        text = value_text(pct)
        line_right, line_left = origin > mx + 12, origin < mx - 12
        left_end, right_start = mx - 9.5, mx + 10.5
        # The frame leaves 15 units right of the axes' end, room for a short number.
        no_room_right = right_start + 6.5 * len(text) > x1 + 12
        if no_room_right or (line_right and left_end > x0 + 16):
            # Left of the marker; just above the line if a rise's connector runs there.
            y_text = ry - 3 if line_left else ry + 3.5
            return f'<text x="{_n(left_end)}" y="{_n(y_text)}" text-anchor="end">{text}</text>'
        if line_right:
            return f'<text x="{_n(mx + 6)}" y="{_n(ry - 3)}">{text}</text>'
        return f'<text x="{_n(right_start)}" y="{_n(ry + 3.5)}">{text}</text>'

    def name_text(name: str, ry: float, cls: str = "", about: str | None = None) -> str:
        """A row name, right-aligned against the axes, cut if long. Hovering it
        shows what the edit was (``about``) and, when cut, the full name."""
        shown = _rc_short(name)
        attr = f' class="{cls}"' if cls else ""
        text = f'<text{attr} x="{_n(x0 - 8)}" y="{_n(ry + 4)}">{html.escape(shown)}</text>'
        tip = "; ".join(t for t in (name.removeprefix("+ ") if shown != name else "", about or "") if t)
        if not tip:
            return text
        return f'<g class="tipped name" tabindex="0"><title>{html.escape(tip)}</title>{text}</g>'

    # --- each panel in turn: a frame of rounds, headed by its model's name
    body, spoken = [], []
    y = 6 + legend_h + 6
    for pi, (pname, groups, noise) in enumerate(panels):
        top = y
        if pname is not None:
            # The model's name heads the row-name column, level with an empty
            # first line of the frame, like a group header in a table; round
            # names (when shown) are indented under it.
            body.append(f'<text class="model" x="4" y="{_n(y + 16)}">{html.escape(pname)}</text>')
            y += 14
        # A line for the round's name (when shown), then a row every 16 units.
        # The round's control and unstacked edits come first; each stack
        # follows as a block, its header row (the earlier edit) on top.
        head = 12 if show_rounds else 0
        layout = []  # (group, y of its name, y of each row by index, y of each stack's header, y of the last slot)
        for gi, g in enumerate(groups):
            stacks = g.get("stacks", [])
            stacked = {i for s in stacks for i in s["rows"]}
            slots = [("row", i) for i in range(len(g["rows"])) if i not in stacked]
            for si, s in enumerate(stacks):
                slots += [("base", si)] + [("row", i) for i in s["rows"]]
            pad = 6 if gi == 0 else 0  # a little air under the frame's top edge
            row_y, base_y = {}, {}
            for n, (what, i) in enumerate(slots):
                (row_y if what == "row" else base_y)[i] = y + 12 + head + pad + _RC_ROW * n
            last = y + 12 + head + pad + _RC_ROW * (len(slots) - 1)
            layout.append((g, y + 12 + pad, row_y, base_y, last))
            y = last + 12
        bottom = y + 2

        # Axes background, gridlines, dotted separators between rounds.
        body.append(f'<rect class="ax-bg" x="{_n(x0)}" y="{_n(top)}" width="{width}" height="{_n(bottom - top)}"/>')
        grid = "".join(
            f'<line x1="{_n(x(p))}" x2="{_n(x(p))}" y1="{_n(top)}" y2="{_n(bottom)}"/>'
            for p in xticks_at if lo_d + 1e-9 < p < hi_d - 1e-9
        )
        body.append(f'<g class="grid">{grid}</g>')
        seps = "".join(
            f'<line x1="{_n(x0)}" x2="{_n(x1)}" y1="{_n(last + 12)}" y2="{_n(last + 12)}"/>' for *_, last in layout[:-1]
        )
        body.append(f'<g class="sep">{seps}</g>')

        # Per round: bands, connectors, whiskers, markers, rates, row names.
        bands, conns, marks, ticks, names, round_names, brackets = [], [], [], [], [], [], []
        prefix = f"{pname}, " if pname else ""
        for g, name_y, row_y, base_y, _ in layout:
            if show_rounds:
                rx = 14 if pname is not None else 4
                round_names.append(f'<text x="{rx}" y="{_n(name_y)}">{html.escape(g["label"])}</text>')
            ci = g["control"]
            stacks = g.get("stacks", [])
            base_of = {i: si for si, s in enumerate(stacks) for i in s["rows"]}
            edits = [i for i, r in enumerate(g["rows"]) if r[2] != "control"]

            # The control's band covers its own block: the rows above the first stack.
            # It is the noise band where there is one, else the control's own interval.
            own = [row_y[i] for i in range(len(g["rows"])) if i not in base_of]
            if ci is not None and any(i not in base_of for i in edits):
                c_row = g["rows"][ci]
                if noise is not None:
                    bands.append(band(c_row[1] - noise, c_row[1] + noise, min(own), max(own)))
                elif len(c_row) > 4:
                    bands.append(band(c_row[3], c_row[4], min(own), max(own)))

            # Each stack: its own band, a pale header marker, a bracket and a guide
            # line down from the header, so its rows read against that edit.
            for si, s in enumerate(stacks):
                hy, ly = base_y[si], max(row_y[i] for i in s["rows"])
                bx = x(s["pct"])
                if noise is not None:
                    bands.append(band(s["pct"] - noise, s["pct"] + noise, hy, ly))
                conns.append(f'<line x1="{_n(bx)}" x2="{_n(bx)}" y1="{_n(hy)}" y2="{_n(ly)}"/>')
                marks.append(_rc_marker("base", bx, hy) + value(s["pct"], bx, hy, bx))
                ticks.append(f'<line x1="{_n(x0 - 4)}" x2="{_n(x0)}" y1="{_n(hy)}" y2="{_n(hy)}"/>')
                names.append(name_text(s["name"], hy, "basename", s.get("about")))
                # The bracket sits just left of the block's longest name. It uses a
                # closer width per character than the axes do (about 5.7 units
                # measured in the page's font), so it hugs the names.
                widest = max([len(_rc_short(s["name"]))] + [len(_rc_short(g["rows"][i][0])) + 2 for i in s["rows"]])
                kx = x0 - 8 - 6.0 * widest - 6
                brackets.append(f'<path d="M{_n(kx + 4)} {_n(hy - 5)}H{_n(kx)}V{_n(ly + 5)}H{_n(kx + 4)}"/>')
                spoken.append(f"{prefix}{g['label']}, built on {s['name']}: {tip_text(s['pct'])}")

            origin = {}  # row index -> x where its connector starts
            for i in edits:
                if i in base_of:
                    o = x(stacks[base_of[i]]["pct"])
                elif ci is None:
                    continue
                else:
                    o = x(g["rows"][ci][1])
                origin[i] = o
                conns.append(f'<line x1="{_n(o)}" x2="{_n(x(g["rows"][i][1]))}" y1="{_n(row_y[i])}" y2="{_n(row_y[i])}"/>')
            for ri, r in enumerate(g["rows"]):
                name, pct, kind = r[:3]
                ry, mx = row_y[ri], x(pct)
                iv = f", 95% interval {iv_text(r[3], r[4])}" if len(r) > 4 else ""
                # The marker and its rate share one hover tip giving the interval:
                # drawn as whiskers on every row, intervals crowded the chart.
                tip = f"{prefix}{name}: {tip_text(pct)}{iv}"
                marks.append(
                    f'<g class="tipped mk" tabindex="0"><title>{html.escape(tip)}</title>'
                    f"{_rc_marker(kind, mx, ry)}{value(pct, mx, ry, origin.get(ri, mx))}</g>"
                )
                ticks.append(f'<line x1="{_n(x0 - 4)}" x2="{_n(x0)}" y1="{_n(ry)}" y2="{_n(ry)}"/>')
                # A "+" before a stacked edit's name: it keeps every change of the
                # edit it was built on and adds its own.
                names.append(name_text(f"+ {name}" if ri in base_of else name, ry, about=g.get("abouts", {}).get(ri)))
                spoken.append(f"{prefix}{g['label']}, {name}{' (built on it)' if ri in base_of else ''}: {tip_text(pct)}{iv}")
        body += bands
        body.append(f'<g class="conn">{"".join(conns)}</g>')
        # Markers with their rates (the rates' text style comes from .val).
        body.append(f'<g class="val">{"".join(marks)}</g>')
        if brackets:
            body.append(f'<g class="bracket">{"".join(brackets)}</g>')

        # Frame, row ticks, names; the rate axis goes under the last panel only.
        body.append(f'<rect class="frame" x="{_n(x0)}" y="{_n(top)}" width="{width}" height="{_n(bottom - top)}"/>')
        xticks = ""
        if pi == len(panels) - 1:
            xticks = "".join(
                f'<line x1="{_n(x(p))}" x2="{_n(x(p))}" y1="{_n(bottom)}" y2="{_n(bottom + 4)}"/>'
                f'<text x="{_n(x(p))}" y="{_n(bottom + 17)}" text-anchor="middle">{p if fmt.is_rate else fmt.tick(p)}</text>'
                for p in xticks_at
            )
        body.append(f'<g class="tick">{xticks}{"".join(ticks)}</g>')
        body.append(f'<g class="rowlab" text-anchor="end">{"".join(names)}</g>')
        body.append(f'<g class="grp">{"".join(round_names)}</g>')
        y = bottom + 10  # air before the next panel's strip

    bottom = y - 10
    body.append(f'<text class="axlab" x="{_n((x0 + x1) / 2)}" y="{_n(bottom + 38)}" text-anchor="middle">{html.escape(axis_label)}</text>')

    desc = html.escape("; ".join(spoken))
    return (
        f'<svg class="rc" viewBox="0 0 {_n(_RC_FIG_W)} {_n(bottom + 48)}" role="img" aria-label="{html.escape(title, quote=True)}">'
        f"<desc>{desc}</desc>" + "".join(legend) + "".join(body) + "</svg>"
    )


# --- the bar chart (a <chart kind="bars"> block) --------------------------------

# Horizontal bars, so long condition names sit beside their bars instead of
# colliding under them. Bars are thin (16 units, on a 30-unit row) with a 4-unit
# rounded end away from the baseline; each carries its rate as text, so there
# are no gridlines, only the rate axis underneath.
_BC_FIG_W, _BC_ROW, _BC_BAR = 640.0, 30, 16
_BC_CHAR_W = 6.6  # rough width of one 12px UI-font character
_BC_LEGEND_CHAR_W = 6.3  # the same at the legend's 11.5px


def _bc_bar(kind: str, x0: float, w: float, y: float) -> str:
    """One bar from the baseline ``x0``, ``w`` long, its top edge at ``y``.

    Parameters
    ----------
    kind : str
        ``control``, ``pass``, ``fail``, ``nocheck`` or ``norecord`` (picks the class).
    x0 : float
        The baseline (0%).
    w : float
        Length in units; a zero rate still draws a 2-unit sliver so the bar is seen to exist.
    y : float
        Top edge.

    Returns
    -------
    str
        A ``<path>``, square at the baseline and rounded at the data end.
    """
    cls = "ctl" if kind == "control" else kind
    h = _BC_BAR
    if w < 6:  # too short to round: a plain sliver
        return f'<rect class="{cls}" x="{_n(x0)}" y="{_n(y)}" width="{_n(max(w, 2))}" height="{h}"/>'
    r = 4
    return (
        f'<path class="{cls}" d="M{_n(x0)} {_n(y)}h{_n(w - r)}a{r} {r} 0 0 1 {r} {r}v{h - 2 * r}'
        f'a{r} {r} 0 0 1 -{r} {r}h-{_n(w - r)}z"/>'
    )


def bar_chart_svg(rows: list[dict], noise: float | None, title: str, axis_label: str, fmt=None) -> str:
    """Rates of a few conditions as horizontal bars with 95% intervals.

    Parameters
    ----------
    rows : list[dict]
        One per bar, top to bottom: ``{"name": str, "pct": float, "lo": float,
        "hi": float, "kind": str, "k": int, "n": int}``, where ``kind`` is
        ``control``, ``pass``, ``fail``, ``nocheck`` or ``norecord`` and
        ``lo``/``hi`` the interval in percent. An optional ``"about"`` (a
        brief note on what the edit was) leads the row's hover tip. For an
        average, ``pct``, ``lo`` and ``hi`` are in its units and ``sd``
        replaces ``k``.
    noise : float or None
        Half-width of the grey noise band drawn around each control's rate; it
        spans every row when the chart has one control (the comparison every
        other bar is read against), else just that control's row.
    title : str
        The SVG's accessible title.
    axis_label : str
        Text under the rate axis.
    fmt : MeasureFmt or None
        The measure's format; None is a rate (a 0-100% axis). An average's
        bars start at its floor when it has bounds, else at a padded range's
        start that includes zero, so a bar's length means something.

    Returns
    -------
    str
        An ``<svg class="bc">``; each row is a focusable ``<g class="row tipped">``
        whose ``<title>`` gives its name, count and interval.

    Raises
    ------
    ReportDataError
        If there are no rows.
    """
    if not rows:
        raise ReportDataError("bar chart has no data")
    fmt = _rate_fmt(fmt)
    longest = max(len(_rc_short(r["name"])) for r in rows)
    x0 = max(110.0, round(16 + _BC_CHAR_W * longest))
    x1 = _BC_FIG_W - 52  # room right of 100% for the "100%" label
    if fmt.is_rate:
        lo_d, hi_d, xticks_at = 0.0, 100.0, list(range(0, 101, 20))
    else:
        band_ends = [r["pct"] + d for r in rows if r["kind"] == "control" and noise is not None for d in (-noise, noise)]
        lo_d, hi_d, xticks_at = fmt.axis([*band_ends, *(v for r in rows for v in (r["pct"], r["lo"], r["hi"]))], target=5, zero=True)
    show = lambda p: fmt.show(p, rate=_pct)  # noqa: E731 - the number beside a bar

    def iv(lo: float, hi: float) -> str:
        """A bar's interval as its tip gives it."""
        return f"{_rc_value(lo)}–{_rc_value(hi)}%" if fmt.is_rate else f"{fmt.num(lo)}–{fmt.num(hi)}"

    def x(p: float) -> float:
        return x0 + (x1 - x0) * (max(lo_d, min(hi_d, p)) - lo_d) / ((hi_d - lo_d) or 1.0)

    # --- legend: one line of keys (wrapping if needed), only what is drawn
    kinds = [k for k in ("control", "pass", "fail", "nocheck", "norecord") if any(r["kind"] == k for r in rows)]
    controls = [r for r in rows if r["kind"] == "control"]
    has_band = noise is not None and bool(controls)
    keys = [(LEGEND_TIPS[k], k, _RC_LEGEND[k]) for k in kinds]  # (tip, swatch, text)
    if has_band:
        keys.append((fmt.band_tip(noise), "band", fmt.band_label(noise)))
    keys.append((fmt.interval_tip(), "interval", "95% interval"))
    legend, lx, ly = [], 4.0, 14.0
    for tip, swatch, text in keys:
        w = 20 + _BC_LEGEND_CHAR_W * len(text)
        if lx + w > _BC_FIG_W and lx > 4:
            lx, ly = 4.0, ly + 20
        if swatch == "band":
            sw = f'<rect class="band" x="{_n(lx)}" y="{_n(ly - 5)}" width="12" height="10" rx="2"/>'
        elif swatch == "interval":
            sw = (
                f'<g class="iv"><path class="wh" d="M{_n(lx)} {_n(ly)}H{_n(lx + 12)}M{_n(lx)} {_n(ly - 4)}V{_n(ly + 4)}'
                f'M{_n(lx + 12)} {_n(ly - 4)}V{_n(ly + 4)}"/></g>'
            )
        else:
            cls = "ctl" if swatch == "control" else swatch
            sw = f'<rect class="{cls}" x="{_n(lx)}" y="{_n(ly - 5)}" width="12" height="10" rx="2"/>'
        legend.append(legend_key(tip, sw + f'<text x="{_n(lx + 18)}" y="{_n(ly + 4)}">{html.escape(text)}</text>'))
        lx += w + 18

    # --- rows
    top = ly + 22
    ys = [top + _BC_ROW * i for i in range(len(rows))]  # top of each row's slot
    bottom = ys[-1] + _BC_ROW

    bands = []
    if has_band:
        for c in controls:
            lo, hi = x(fmt.clip(c["pct"] - noise)), x(fmt.clip(c["pct"] + noise))
            ci = rows.index(c)
            y_top, y_bot = (top, bottom) if len(controls) == 1 else (ys[ci], ys[ci] + _BC_ROW)
            bands.append(f'<rect class="band" x="{_n(lo)}" y="{_n(y_top)}" width="{_n(hi - lo)}" height="{_n(y_bot - y_top)}"/>')

    groups, spoken = [], []
    for r, ry in zip(rows, ys):
        by, cy = ry + (_BC_ROW - _BC_BAR) / 2, ry + _BC_ROW / 2
        bar = _bc_bar(r["kind"], x0, x(r["pct"]) - x0, by)
        lo, hi = x(r["lo"]), x(r["hi"])
        d = f"M{_n(lo)} {_n(cy)}H{_n(hi)}M{_n(lo)} {_n(cy - 4)}V{_n(cy + 4)}M{_n(hi)} {_n(cy - 4)}V{_n(cy + 4)}"
        whisker = f'<g class="iv"><path class="halo" d="{d}"/><path class="wh" d="{d}"/></g>'
        vx = max(x(r["pct"]), hi) + 7
        value = f'<text class="val" x="{_n(vx)}" y="{_n(cy + 4)}">{show(r["pct"])}</text>'
        shown = _rc_short(r["name"])
        name = f'<text x="{_n(x0 - 8)}" y="{_n(cy + 4)}" text-anchor="end">{html.escape(shown)}</text>'
        # The hover tip is brief: what the edit was, then the count and interval
        # (the name and rate are already on screen beside it).
        size = f'{r["k"]} of {r["n"]}' if fmt.is_rate else f'n {r["n"]}, SD {fmt.num(r["sd"])}'
        counts = f'{size}; 95% interval {iv(r["lo"], r["hi"])}'
        tip = f'{r["about"]}; {counts}' if r.get("about") else counts
        hit = f'<rect class="hit" x="0" y="{_n(ry)}" width="{_n(_BC_FIG_W)}" height="{_BC_ROW}" rx="3"/>'
        groups.append(f'<g class="row tipped" tabindex="0"><title>{html.escape(tip)}</title>{hit}{bar}{whisker}{value}{name}</g>')
        spoken.append(f'{r["name"]}: {show(r["pct"])} ({counts})')

    # --- value axis: the baseline, ticks (every 20 points for a rate), the label
    ticks = "".join(
        f'<line x1="{_n(x(p))}" x2="{_n(x(p))}" y1="{_n(bottom)}" y2="{_n(bottom + 4)}"/>'
        f'<text x="{_n(x(p))}" y="{_n(bottom + 17)}" text-anchor="middle">{p if fmt.is_rate else fmt.tick(p)}</text>'
        for p in xticks_at
    )
    axis = (
        f'<g class="axis"><line x1="{_n(x0)}" x2="{_n(x0)}" y1="{_n(top)}" y2="{_n(bottom)}"/>'
        f'<line x1="{_n(x0)}" x2="{_n(x1)}" y1="{_n(bottom)}" y2="{_n(bottom)}"/>{ticks}</g>'
    )
    axlab = f'<text class="axlab" x="{_n((x0 + x1) / 2)}" y="{_n(bottom + 36)}" text-anchor="middle">{html.escape(axis_label)}</text>'

    return (
        f'<svg class="bc" viewBox="0 0 {_n(_BC_FIG_W)} {_n(bottom + 46)}" role="img" aria-label="{html.escape(title, quote=True)}">'
        f'<desc>{html.escape("; ".join(spoken))}</desc><g class="legend">{"".join(legend)}</g>'
        + "".join(bands) + "".join(groups) + axis + axlab + "</svg>"
    )
