"""Small hand-drawn SVGs for the HTML report: the dot plot and the prediction diagram.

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
_VALID_SIZES = ("small", "large")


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
    band on that side, "large" the whole of it and "small" the half nearer the
    band. With no noise band, "no change" is a thin marker at the control.

    Parameters
    ----------
    control : Rate
        The control's current rate (drawn as a dashed line).
    noise : float or None
        Noise range in percentage points, or ``None``.
    predictions : list[tuple[str, str, str]]
        ``(label, direction, size)`` per explanation; direction in
        ``up``/``down``/``none``, size in ``small``/``large`` (ignored for
        ``none``).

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
            raise ReportDataError(f"size '{size}' must be small or large (no numbers)")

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
            lo, hi = x(0 if size == "large" else edge / 2), x(edge)
            cls, text, said = "pr-drop", f"{size} drop", f"a {size} drop"
        else:
            edge = c + band
            if edge >= 100:
                raise ReportDataError(
                    f"'{label}' predicts a rise, but the control ({_pct(c)}) is already within the noise band of 100%"
                )
            lo, hi = x(edge), x(100 if size == "large" else edge + (100 - edge) / 2)
            cls, text, said = "pr-drop pr-up", f"{size} rise", f"a {size} rise"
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
