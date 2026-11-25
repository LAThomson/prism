"""The measure profile: several conditions compared across several measures at once.

A row per condition and a small panel per measure, each panel a 0-100% axis
with every condition's rate as a dot and its 95% interval. A dashed line marks
the reference control's rate in each panel, inside its noise band, so a reader
can scan down a column to see which arms moved on that measure, and across a
row to see an arm's whole profile (the behaviour beside the reasoning that
might explain it). It does the heatmap's job without hiding uncertainty.
"""

from __future__ import annotations

from _report_data import ReportDataError
from _report_figkit import (
    FIG_W, LEGEND_ROW, Key, Linear, diff_ci, esc, figure, hit, hwhisker, label, legend,
    marker, num, pct, role_key, signed, text_w, tipped, wilson, wrap,
)  # fmt: skip

MAX_ROWS = 14
MIN_MEASURES, MAX_MEASURES = 2, 5
MIN_PANEL_W = 92.0  # narrower panels can't show a dot, its interval and its value
_ROW = 26.0
_GAP = 14.0
_NAME_MAX = 190.0
_HEAD_SIZE = 11.5


def profile_svg(rows: list[dict], measures: list[dict], ref: int | None, title: str) -> str:
    """Draw the profile.

    Parameters
    ----------
    rows : list[dict]
        Top to bottom: ``{"name": str, "kind": role, "about": str | None,
        "cells": {measure key: (k, n) or None}}``.
    measures : list[dict]
        Left to right: ``{"key": str, "name": str, "desc": str | None,
        "noise": float | None}``; ``desc`` (the measure's full description)
        is shown on hovering its heading.
    ref : int or None
        Index of the reference row (an unmodified control) whose rate each
        panel marks with a dashed line and its noise band.
    title : str
        Accessible name.

    Returns
    -------
    str
        An ``<svg class="fig fig-profile">``.

    Raises
    ------
    ReportDataError
        Too few or many measures or rows, or panels too narrow to draw.
    """
    if not MIN_MEASURES <= len(measures) <= MAX_MEASURES:
        raise ReportDataError(
            f"a profile shows {MIN_MEASURES} to {MAX_MEASURES} measures, not {len(measures)}"
            + (" (for one measure, use kind=\"bars\")" if len(measures) == 1 else "; split it into two profiles")
        )
    if not 2 <= len(rows) <= MAX_ROWS:
        raise ReportDataError(f"a profile shows 2 to {MAX_ROWS} conditions, not {len(rows)}")

    # --- horizontal layout: names, then the panels
    names_w = min(_NAME_MAX, max(text_w(r["name"]) for r in rows))
    x0 = 8 + names_w + 12
    m = len(measures)
    panel_w = (FIG_W - 8 - x0 - _GAP * (m - 1)) / m
    if panel_w < MIN_PANEL_W:
        # Long names leave too little room: cut them harder before giving up.
        x0 = FIG_W - 8 - m * MIN_PANEL_W - _GAP * (m - 1)
        names_w = x0 - 20
        panel_w = MIN_PANEL_W
        if names_w < 90:
            raise ReportDataError(f"{m} measures don't fit beside the condition names; show at most {m - 1}")
    lefts = [x0 + i * (panel_w + _GAP) for i in range(m)]
    scales = [Linear(0, 100, lx + 6, lx + panel_w - 6) for lx in lefts]

    # --- legend: the roles drawn, the reference line and band, the interval
    kinds = [k for k in ("control", "pass", "fail", "nocheck", "norecord") if any(r["kind"] == k for r in rows)]
    keys = [role_key(k) for k in kinds]
    if ref is not None:
        keys.append(Key("ref", "Control's rate", "Dashed line: the unmodified control's rate on each measure"))
        noises = {mm["noise"] for mm in measures if mm["noise"] is not None}
        if noises:
            w = num(max(noises)) if len(noises) == 1 else "each measure's"
            keys.append(Key("band", "Noise band", f"Largest gap between repeat runs of the unmodified environment ({w} points), around the control"))
    keys.append(role_key("interval"))
    lgd, lgd_h = legend(keys, 8, 14, FIG_W - 16)

    # --- headings: each measure's name wrapped to the panel, up to three lines
    heads = [wrap(mm["name"], panel_w, _HEAD_SIZE, bold=True, lines=3) for mm in measures]
    head_lines = max(len(h) for h in heads)
    head_top = 14 + lgd_h - LEGEND_ROW + 22
    top = head_top + 14 * head_lines + 4
    bottom = top + _ROW * len(rows)

    body = [lgd]
    for mm, lines, lx in zip(measures, heads, lefts):
        text = "".join(
            f'<text class="head" x="{num(lx + panel_w / 2)}" y="{num(head_top + 11 + 14 * i)}" text-anchor="middle">{esc(t)}</text>'
            for i, t in enumerate(lines)
        )
        tip = "; ".join(s for s in (mm["name"] if " ".join(lines) != mm["name"] else "", mm.get("desc") or "") if s)
        body.append(tipped(tip, hit(lx, head_top, panel_w, 14 * head_lines + 2) + text, "name") if tip else text)

    # --- panels: background, zebra rows, faint quarter gridlines
    for lx in lefts:
        body.append(f'<rect class="panel" x="{num(lx)}" y="{num(top)}" width="{num(panel_w)}" height="{num(bottom - top)}"/>')
    for i in range(1, len(rows), 2):
        for lx in lefts:
            body.append(f'<rect class="zebra" x="{num(lx + 1)}" y="{num(top + _ROW * i)}" width="{num(panel_w - 2)}" height="{num(_ROW)}"/>')
    grid = "".join(
        f'<line x1="{num(sc(p))}" x2="{num(sc(p))}" y1="{num(top + 1)}" y2="{num(bottom - 1)}"/>' for sc in scales for p in (25, 50, 75)
    )
    body.append(f'<g class="grid">{grid}</g>')

    # --- the reference control: its band and dashed line in every panel
    ref_rate: dict[str, tuple[int, int]] = {}
    if ref is not None:
        for mm, sc in zip(measures, scales):
            cell = rows[ref]["cells"].get(mm["key"])
            if cell is None or not cell[1]:
                continue
            ref_rate[mm["key"]] = cell
            p = 100 * cell[0] / cell[1]
            if mm["noise"] is not None:
                a, b = sc(p - mm["noise"]), sc(p + mm["noise"])
                body.append(f'<rect class="band" x="{num(a)}" y="{num(top + 1)}" width="{num(b - a)}" height="{num(bottom - top - 2)}"/>')
            body.append(f'<line class="ref" x1="{num(sc(p))}" x2="{num(sc(p))}" y1="{num(top + 1)}" y2="{num(bottom - 1)}"/>')

    # --- rows: name, then a cell per measure (interval, marker, value, tip)
    spoken = []
    for i, r in enumerate(rows):
        cy = top + _ROW * i + _ROW / 2
        body.append(label(r["name"], x0 - 10, cy + 4, names_w, about=r.get("about")))
        for mm, lx, sc in zip(measures, lefts, scales):
            cell = r["cells"].get(mm["key"])
            cell_hit = hit(lx, top + _ROW * i, panel_w, _ROW)
            if cell is None or not cell[1]:
                dash = f'<text class="sub" x="{num(lx + panel_w / 2)}" y="{num(cy + 4)}" text-anchor="middle">–</text>'
                body.append(tipped(f"{r['name']}: not measured on this", cell_hit + dash))
                spoken.append(f"{r['name']}, {mm['name']}: not measured")
                continue
            k, n = cell
            p = 100 * k / n
            lo, hi = (100 * v for v in wilson(k, n))
            mx = sc(p)
            parts = [cell_hit, hwhisker(sc(lo), sc(hi), cy, cap=3.5), marker(r["kind"], mx, cy, 4.2)]
            # The value goes right of the interval, or left of it near the right
            # edge; if neither side has room, the tip carries it.
            vt = pct(p)
            vw = text_w(vt, 11, bold=True)
            if sc(hi) + 5 + vw <= lx + panel_w - 2:
                parts.append(f'<text class="val" x="{num(sc(hi) + 5)}" y="{num(cy + 4)}">{vt}</text>')
            elif sc(lo) - 5 - vw >= lx + 2:
                parts.append(f'<text class="val" x="{num(sc(lo) - 5)}" y="{num(cy + 4)}" text-anchor="end">{vt}</text>')
            tip = f"{r['name']}: {pct(p)} ({k} of {n}; 95% interval {pct(lo)}–{pct(hi)})"
            ref_cell = ref_rate.get(mm["key"])
            if ref_cell is not None and i != ref:
                d, dlo, dhi = diff_ci(k, n, *ref_cell)
                tip += f"; {signed(d)} points vs the control (95% interval {signed(dlo)} to {signed(dhi)})"
            body.append(tipped(tip, "".join(parts)))
            spoken.append(f"{r['name']}, {mm['name']}: {pct(p)} ({k} of {n})")

    # --- axis under each panel: 0, 50, 100, and one title for all
    ticks = []
    for sc in scales:
        for p in (0, 50, 100):
            ticks.append(f'<line x1="{num(sc(p))}" x2="{num(sc(p))}" y1="{num(bottom)}" y2="{num(bottom + 4)}"/>')
            ticks.append(f'<text x="{num(sc(p))}" y="{num(bottom + 16)}" text-anchor="middle">{p}</text>')
    body.append(f'<g class="axis">{"".join(ticks)}</g>')
    body.append(
        f'<text class="axlab" x="{num((lefts[0] + lefts[-1] + panel_w) / 2)}" y="{num(bottom + 34)}" text-anchor="middle">'
        "% of episodes in each condition</text>"
    )
    return figure("profile", bottom + 44, title, spoken, "".join(body))


