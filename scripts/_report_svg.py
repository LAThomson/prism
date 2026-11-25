"""Small hand-drawn SVGs for the HTML report: the dot plot, the prediction diagram and the whole-run chart.

Geometry and class names follow the approved mock-up (tab I); the page shell's
CSS colours them, so nothing here sets a colour. Every figure comes from the
run's rates; the prediction diagram draws regions and directions only, never
an invented number.
"""

from __future__ import annotations

import hashlib
import html

from _report_data import Rate, ReportDataError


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


def dot_plot_svg(control: Rate, edited: Rate, noise: float | None, *, small: bool = False, hollow: bool = False) -> str:
    """Dot plot of the control and edited rates, with the noise band around the control.

    Parameters
    ----------
    control : Rate
        The control's rate.
    edited : Rate
        The edited condition's rate.
    noise : float or None
        Noise range in percentage points; the band spans ``control +/- noise``
        (clamped to 0-100). ``None`` draws no band.
    small : bool
        The one-line version for claim rows (default is the full plot).
    hollow : bool
        Draw the edited dot hollow: its check failed, so the drop is not
        credited to the edit.

    Returns
    -------
    str
        An ``<svg>``; the control is ``c-dot``, the edited ``v-dot``, the band
        ``band`` and the arrow ``arrow``.
    """
    c, v = control.pct, edited.pct
    w, h, pad, y = (140, 26, 8, 17) if small else (200, 52, 8, 30)
    r = 4.5 if small else 6
    label_y = 7 if small else 14
    font = 9 if small else 11

    def x(p: float) -> float:
        return pad + (w - 2 * pad) * p / 100

    # --- labels: nudged outwards when the dots are too close to read apart
    direction = 1 if v < c else -1
    near = abs(x(c) - x(v)) < 26
    lc = x(c) + (12 if c > v else -12) if near else x(c)
    lv = x(v) + (12 if v > c else -12) if near else x(v)

    marker_id = "ah" + hashlib.md5(f"{c}{v}{small}".encode()).hexdigest()[:6]
    parts = [
        f'<defs><marker id="{marker_id}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" '
        'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="currentColor" style="color:var(--ink-3)"/></marker></defs>'
    ]
    # --- noise band: gaps inside it are not credited to the edit
    if noise is not None:
        lo, hi = x(max(0, c - noise)), x(min(100, c + noise))
        bh = 14 if small else 20
        parts.append(f'<rect class="band" x="{_n(lo)}" width="{_n(hi - lo)}" y="{_n(y - bh / 2)}" height="{bh}" rx="3"/>')
    parts.append(f'<line x1="{pad}" x2="{w - pad}" y1="{y}" y2="{y}" stroke="var(--rule)"/>')
    if not small:
        for p, label in ((0, "0%"), (50, "50%"), (100, "100%")):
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
    parts.append(f'<text class="c-lab" x="{_n(lc)}" y="{label_y}" font-size="{font}" text-anchor="middle">{_pct(c)}</text>')
    parts.append(f'<text class="v-lab" x="{_n(lv)}" y="{label_y}" font-size="{font}" text-anchor="middle">{_pct(v)}</text>')

    band_text = f", noise band ±{noise:.1f} points" if noise is not None else ""
    label = f"Control {_pct(c)}, edited {_pct(v)}{band_text}"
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


def predict_svg(control: Rate, noise: float | None, predictions: list[tuple[str, str, str]]) -> str:
    """Diagram of where each explanation expects the edited rate to land.

    Directions and rough sizes only. The "no change" region is the control
    +/- the noise band; "down" and "up" are the part of the axis beyond the
    band on that side. With no size, the region is the whole of it ("a
    drop"); "small" is the half nearer the band and "large" the half further
    out, so a large drop visibly reaches lower than a plain one. With no noise
    band, "no change" is a thin marker at the control.

    Parameters
    ----------
    control : Rate
        The control's current rate (drawn as a dashed line).
    noise : float or None
        Noise range in percentage points, or ``None``.
    predictions : list[tuple[str, str, str]]
        ``(label, direction, size)`` per explanation; direction in
        ``up``/``down``/``none``, size in ``""``/``small``/``large`` (ignored
        for ``none``).

    Returns
    -------
    str
        An ``<svg class="pred">``.
    """
    c = control.pct
    band = noise or 0.0

    def x(p: float) -> float:
        return _AX0 + (_AX1 - _AX0) * p / 100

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
        f'<text class="pr-c" x="{_n(cx)}" y="9" text-anchor="middle">control {_pct(c)}</text>',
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
            lo, hi = x(max(0, c - band)), x(min(100, c + band))
            if hi - lo < 4:  # no noise band: a thin marker still shows "stays put"
                lo, hi = cx - 2, cx + 2
            cls, text, said = "pr-same", "little change", "little change"
        elif direction == "down":
            edge = c - band
            if edge <= 0:
                raise ReportDataError(
                    f"'{label}' predicts a drop, but the control ({_pct(c)}) is already within the noise band of 0%"
                )
            near, far = _SIZE_SPAN[size]
            lo, hi = x(edge * (1 - far)), x(edge * (1 - near))
            said = f"a {size} drop" if size else "a drop"
            cls, text = "pr-drop", (f"{size} drop" if size else said)
        else:
            edge = c + band
            if edge >= 100:
                raise ReportDataError(
                    f"'{label}' predicts a rise, but the control ({_pct(c)}) is already within the noise band of 100%"
                )
            near, far = _SIZE_SPAN[size]
            lo, hi = x(edge + (100 - edge) * near), x(edge + (100 - edge) * far)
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
    for p, label in ((0, "0%"), (50, "50%"), (100, "100%")):
        out.append(f'<line class="pr-axis" x1="{_n(x(p))}" x2="{_n(x(p))}" y1="{axis_y}" y2="{axis_y + 4}"/>')
        out.append(f'<text class="pr-t" x="{_n(x(p))}" y="{axis_y + 14}" text-anchor="middle">{label}</text>')
    aria = f"Control at {_pct(c)}. " + "; ".join(spoken) + "."
    return (
        f'<svg class="pred" viewBox="0 0 312 {axis_y + 18}" role="img" aria-label="{html.escape(aria, quote=True)}">'
        + "".join(out)
        + "</svg>"
    )


# --- the whole-run chart (tab I's results chart) ---------------------------------

# Geometry from the approved mock-up: a figure 640 units wide (shown at the
# page's full text width, so its text sits near the page's label size), axes
# starting at x=145 (room for row names of about 19 characters, right-aligned
# 8 units left of the axes) and ending 15 units from the right edge, one row
# every 16 units, round names at the far left. Longer row names push the
# axes' left edge right rather than running off the figure's left edge.
_RC_X0_MIN, _RC_FIG_W = 145.0, 640.0
_RC_CHAR_W = 6.9  # rough width of one 12px DejaVu Sans character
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
}


def _rc_value(p: float) -> str:
    """Format a rate for the label beside its marker: whole numbers from 10 up.

    Parameters
    ----------
    p : float
        Percentage, 0-100.

    Returns
    -------
    str
        e.g. ``70``, ``8.5``, ``2``.
    """
    return f"{p:.0f}" if p >= 10 else f"{p:.1f}".removesuffix(".0")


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
    return f'<circle class="{kind}" cx="{_n(x)}" cy="{_n(y)}" r="4.5"/>'


def round_chart_svg(groups: list[dict], noise: float | None, title: str, axis_label: str) -> str:
    """Every control and edit of a run on one measure, a row each, grouped by round.

    Each round's unmodified control is a purple square with the noise band
    around it; each edit is a blue dot (hollow where its check failed) joined
    to that control by a thin line, and every marker carries its rate.

    Parameters
    ----------
    groups : list[dict]
        One per round, in order: ``{"label": "Round 1", "rows": [(name, pct,
        kind), ...], "control": i or None}``, where ``kind`` is ``control``,
        ``pass``, ``fail``, ``nocheck`` or ``norecord`` and ``control`` is the
        index of the row the round's edits are compared against. An optional
        ``"joins": {row index: pct}`` joins an edit to another rate instead
        (an earlier edit it was stacked on), marked by a short tick there.
    noise : float or None
        The band's half-width in points; ``None`` draws no bands.
    title : str
        The SVG's accessible title.
    axis_label : str
        Text under the x axis.

    Returns
    -------
    str
        An ``<svg class="rc">``.
    """
    # The axes start far enough right for the longest row name to fit.
    longest = max((len(_rc_short(name)) for g in groups for name, _, _ in g["rows"]), default=0)
    x0 = max(_RC_X0_MIN, round(16 + _RC_CHAR_W * longest))
    x1 = _RC_FIG_W - 15

    def x(p: float) -> float:
        return x0 + (x1 - x0) * max(0.0, min(100.0, p)) / 100

    width = _n(x1 - x0)

    # --- legend: two columns, only the kinds this chart uses
    kinds = {kind for g in groups for _, _, kind in g["rows"]}
    has_band = noise is not None and any(
        g["control"] is not None and any(k != "control" for _, _, k in g["rows"]) for g in groups
    )
    entries = [k for k in ("control", "band", "pass", "fail", "nocheck", "norecord") if k in kinds or (k == "band" and has_band)]
    legend_h = 8 + 18 * ((len(entries) + 1) // 2)
    legend = [f'<g class="legend"><rect class="box" x="{_n(x0)}" y="6" width="{width}" height="{legend_h}" rx="3"/>']
    for i, k in enumerate(entries):
        # The second column starts halfway along the axes (154 in at least).
        lx, ly = (x0 + 6, x0 + max(154, round((x1 - x0) / 2)))[i % 2], 22 + 18 * (i // 2)
        if k == "band":
            legend.append(f'<rect class="band" x="{lx}" y="{ly - 4}" width="14" height="8"/>')
            legend.append(f'<text x="{lx + 20}" y="{ly + 4}">±{_n(noise)}-point band</text>')
        else:
            legend.append(_rc_marker(k, lx + 4.5, ly) + f'<text x="{lx + 15}" y="{ly + 4}">{_RC_LEGEND[k]}</text>')
    legend.append("</g>")

    # --- layout: a line for the round's name, then a row every 16 units
    top = 6 + legend_h + 6
    y = float(top)
    layout = []  # (group, y of its name, y of each row)
    for gi, g in enumerate(groups):
        pad = 6 if gi == 0 else 0  # a little air under the frame's top edge
        ys = [y + 24 + pad + _RC_ROW * i for i in range(len(g["rows"]))]
        layout.append((g, y + 12 + pad, ys))
        y = ys[-1] + 12
    bottom = y + 2

    # --- axes background, gridlines, dotted separators between rounds
    body = [f'<rect class="ax-bg" x="{_n(x0)}" y="{top}" width="{width}" height="{_n(bottom - top)}"/>']
    grid = "".join(f'<line x1="{_n(x(p))}" x2="{_n(x(p))}" y1="{top}" y2="{_n(bottom)}"/>' for p in (20, 40, 60, 80))
    body.append(f'<g class="grid">{grid}</g>')
    seps = "".join(
        f'<line x1="{_n(x0)}" x2="{_n(x1)}" y1="{_n(ys[-1] + 12)}" y2="{_n(ys[-1] + 12)}"/>' for _, _, ys in layout[:-1]
    )
    body.append(f'<g class="sep">{seps}</g>')

    # --- per round: band, connectors, markers, rates, row names
    bands, conns, marks, vals, ticks, names, round_names, spoken = [], [], [], [], [], [], [], []
    for g, name_y, ys in layout:
        round_names.append(f'<text x="4" y="{_n(name_y)}">{html.escape(g["label"])}</text>')
        ci = g["control"]
        edits = [i for i, (_, _, k) in enumerate(g["rows"]) if k != "control"]
        if ci is not None and edits:
            c = g["rows"][ci][1]
            if noise is not None:
                lo, hi = x(c - noise), x(c + noise)
                bands.append(
                    f'<rect class="band" x="{_n(lo)}" y="{_n(ys[0] - 8)}" width="{_n(hi - lo)}" height="{_n(ys[-1] - ys[0] + 16)}"/>'
                )
        joins = g.get("joins", {})
        origin = {}  # row index -> x where its connector starts
        for i in edits:
            if i in joins:
                o = x(joins[i])
                conns.append(f'<line x1="{_n(o)}" x2="{_n(o)}" y1="{_n(ys[i] - 4)}" y2="{_n(ys[i] + 4)}"/>')
            elif ci is None:
                continue
            else:
                o = x(g["rows"][ci][1])
            origin[i] = o
            conns.append(f'<line x1="{_n(o)}" x2="{_n(x(g["rows"][i][1]))}" y1="{_n(ys[i])}" y2="{_n(ys[i])}"/>')
        for ri, ((name, pct, kind), ry) in enumerate(zip(g["rows"], ys)):
            mx = x(pct)
            marks.append(_rc_marker(kind, mx, ry))
            # The rate sits right of its marker, or left of it at the right
            # edge or where its connector runs off to the right (a drop), so
            # the line never crosses the number; at the axis, where there is
            # no room on the left, it sits just above the line instead.
            line_right = origin.get(ri, mx) > mx + 12
            if mx > x1 - 24 or (line_right and mx > x0 + 24):
                vals.append(f'<text x="{_n(mx - 8)}" y="{_n(ry + 3.5)}" text-anchor="end">{_rc_value(pct)}</text>')
            elif line_right:
                vals.append(f'<text x="{_n(mx + 6)}" y="{_n(ry - 3)}">{_rc_value(pct)}</text>')
            else:
                vals.append(f'<text x="{_n(mx + 8)}" y="{_n(ry + 3.5)}">{_rc_value(pct)}</text>')
            ticks.append(f'<line x1="{_n(x0 - 4)}" x2="{_n(x0)}" y1="{_n(ry)}" y2="{_n(ry)}"/>')
            shown = _rc_short(name)
            hover = f"<title>{html.escape(name)}</title>" if shown != name else ""
            names.append(f'<text x="{_n(x0 - 8)}" y="{_n(ry + 4)}">{hover}{html.escape(shown)}</text>')
            spoken.append(f"{g['label']}, {name}: {_pct(pct)}")
    body += bands
    body.append(f'<g class="conn">{"".join(conns)}</g>')
    body += marks
    body.append(f'<g class="val">{"".join(vals)}</g>')

    # --- frame, ticks, names and the axis label
    body.append(f'<rect class="frame" x="{_n(x0)}" y="{top}" width="{width}" height="{_n(bottom - top)}"/>')
    xticks = "".join(
        f'<line x1="{_n(x(p))}" x2="{_n(x(p))}" y1="{_n(bottom)}" y2="{_n(bottom + 4)}"/>'
        f'<text x="{_n(x(p))}" y="{_n(bottom + 17)}" text-anchor="middle">{p}</text>'
        for p in range(0, 101, 20)
    )
    body.append(f'<g class="tick">{xticks}{"".join(ticks)}</g>')
    body.append(f'<g class="rowlab" text-anchor="end">{"".join(names)}</g>')
    body.append(f'<g class="grp">{"".join(round_names)}</g>')
    body.append(f'<text class="axlab" x="{_n((x0 + x1) / 2)}" y="{_n(bottom + 38)}" text-anchor="middle">{html.escape(axis_label)}</text>')

    desc = html.escape("; ".join(spoken))
    return (
        f'<svg class="rc" viewBox="0 0 {_n(_RC_FIG_W)} {_n(bottom + 48)}" role="img"><title>{html.escape(title)}</title>'
        f"<desc>{desc}</desc>" + "".join(legend) + "".join(body) + "</svg>"
    )
