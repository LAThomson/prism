"""The measure profile: several conditions compared across several measures at once.

A row per condition and a small panel per measure, each panel with every
condition's value as a dot and its 95% interval. A rate's panel is a 0-100%
axis; an average's panel (a share of turns, the eval's own score) has an axis
of its own, in its units, zoomed to where its values sit. A dashed line marks
the reference control's value in each panel, inside its noise band, so a
reader can scan down a column to see which arms moved on that measure, and
across a row to see an arm's whole profile (the behaviour beside the
reasoning that might explain it). It does the heatmap's job without hiding
uncertainty.
"""

from __future__ import annotations

from _report_block_kit import attr_list, cond_about, measure_label, need, noise_for
from _report_chart_blocks import chart_conds, chart_measure, figure_html, measure_desc, role_of, shown_names
from _report_data import Mean, ReportDataError, wilson
from _report_figkit import (
    FIG_W, LEGEND_ROW, Key, Linear, cut, esc, few_ticks, figure, hit, hwhisker, label, legend, marker, num, pct,
    role_key, signed, text_w, tipped, wrap,
)  # fmt: skip
from _report_stats import RATE_FMT, MeasureFmt, diff_ci, mean_diff_ci, measure_fmt


def render(block, run, ctx) -> str:
    """Fill a ``<chart kind="profile">`` block from the run's rates.

    Parameters
    ----------
    block : Block
        ``<chart kind="profile" conds="c_a,c_b,…" measures="m1,m2,…"
        [ref="c_x" | ref="none"] title="…" alt="…"/>``. Rows are drawn in
        ``conds`` order, panels in ``measures`` order. ``ref`` names the
        control whose rate each panel marks; by default the first unmodified
        control in ``conds``.
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        The figure with its caption.
    """

    title, alt = need(block, "title", "alt")
    cids = chart_conds(block, run, 2, MAX_ROWS)
    measures = [chart_measure(run, m) for m in attr_list(block, "measures")]
    if not measures:
        raise ReportDataError('missing attribute measures (a profile shows 2 to 5; for one measure use kind="bars")')
    # A condition with none of the chosen measures has nothing to draw.
    empty = [c for c in cids if not any(c in run.rates[m] for m in measures)]
    if empty:
        raise ReportDataError(f"no rates on any chosen measure for {', '.join(empty)}")
    for m in measures:
        if not any(c in run.rates[m] for c in cids):
            raise ReportDataError(f"measure '{m}' has no rates for the chosen conditions")

    ref_attr = block.attrs.get("ref", "")
    if ref_attr == "none":
        ref = None
    elif ref_attr:
        if ref_attr not in cids:
            raise ReportDataError(f"ref '{ref_attr}' must be one of the chosen conds")
        ref = cids.index(ref_attr)
    else:
        # Every arm is read against one reference. With controls from more
        # than one round listed, which one is a choice the writer must make.
        controls = [c for c in cids if role_of(run, c) == "control"]
        if len(controls) > 1:
            raise ReportDataError(
                f"this profile lists {len(controls)} unmodified controls ({', '.join(controls)}); every arm is read "
                'against one of them: name it with ref="…", or show one round\'s arms (kind="effects" compares '
                "each edit with its own control)"
            )
        ref = cids.index(controls[0]) if controls else None

    names = shown_names(run, cids, ctx)

    def cell(m: str, c: str):
        """A rate as its count and total; an average as its Mean, drawn in its own units."""
        r = run.rates[m].get(c)
        if r is None:
            return None
        return r if isinstance(r, Mean) else (r.k, r.n)

    rows = [
        {"name": names[c], "kind": role_of(run, c), "about": cond_about(c, ctx), "cells": {m: cell(m, c) for m in measures}}
        for c in cids
    ]
    # An average's noise band is in its own units, like its values.
    cols = [
        {"key": m, "name": measure_label(m, ctx), "desc": measure_desc(run, m, ctx), "noise": noise_for(run, m), "fmt": measure_fmt(run, m)}
        for m in measures
    ]
    # A panel drawn without a band says why in the caption, so a reader
    # doesn't take the missing band for no noise. Only a measure no
    # unmodified run has lacks a band.
    bandless = [c["name"] for c in cols if c["noise"] is None]
    if ref is not None and bandless:
        title = f"{title.rstrip()} No noise band on {', '.join(bandless)}: no unmodified run has {'it' if len(bandless) == 1 else 'them'}."
    return figure_html(profile_svg(rows, cols, ref, alt), title)


MAX_ROWS = 14
MIN_MEASURES, MAX_MEASURES = 2, 5
MIN_PANEL_W = 92.0  # narrower panels can't show a dot, its interval and its value
_ROW = 26.0
_GAP = 14.0
_NAME_MAX = 190.0
_HEAD_SIZE = 11.5


def _value(cell, fmt: MeasureFmt) -> tuple[float, float, float, str, str, str] | None:
    """One cell's value, interval and texts, for a rate or an average.

    Parameters
    ----------
    cell : tuple[int, int] or Mean or None
        A rate's ``(k, n)``, an average's Mean, or None when not measured.
    fmt : MeasureFmt
        The measure's format.

    Returns
    -------
    tuple or None
        ``(value, low, high, label, detail, spoken)`` in percent for a rate or
        the measure's units for an average (interval clipped to its bounds),
        e.g. ``(52.0, 45.1, 58.8, "52%", "52% (104 of 200; 95% interval
        45–59%)", "52% (104 of 200)")``, or for a score ``(0.383, 0.369,
        0.397, "0.383", "0.383 (n 40, SD 0.045; 95% interval 0.369–0.397)",
        "0.383 (n 40)")``. None for a missing cell or one with no episodes.
    """
    if cell is None:
        return None
    if isinstance(cell, Mean):
        if not cell.n:
            return None
        lo, hi = (fmt.clip(v) for v in cell.ci95)
        t = fmt.num(cell.mean)
        return cell.mean, lo, hi, t, f"{t} (n {cell.n}, SD {fmt.num(cell.sd)}; 95% interval {fmt.num(lo)}–{fmt.num(hi)})", f"{t} (n {cell.n})"
    k, n = cell
    if not n:
        return None
    p = 100 * k / n
    lo, hi = (100 * v for v in wilson(k, n))
    return p, lo, hi, pct(p), f"{pct(p)} ({k} of {n}; 95% interval {pct(lo)}–{pct(hi)})", f"{pct(p)} ({k} of {n})"


def _ref_value(cell) -> float | None:
    """The reference cell's plotted value (percent or units), None when it has none."""
    if isinstance(cell, Mean):
        return cell.mean if cell.n else None
    if cell is None or not cell[1]:
        return None
    return 100 * cell[0] / cell[1]


def profile_svg(rows: list[dict], measures: list[dict], ref: int | None, title: str) -> str:
    """Draw the profile.

    Parameters
    ----------
    rows : list[dict]
        Top to bottom: ``{"name": str, "kind": role, "about": str | None,
        "cells": {measure key: (k, n), Mean or None}}``: a rate's count and
        total, or an average's Mean.
    measures : list[dict]
        Left to right: ``{"key": str, "name": str, "desc": str | None,
        "noise": float | None, "fmt": MeasureFmt}``; ``desc`` (the measure's
        full description) is shown on hovering its heading. ``fmt`` defaults
        to a rate; an average's panel gets its own axis in its units, and its
        ``noise`` is in those units too.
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
    fmts = [mm.get("fmt") or RATE_FMT for mm in measures]
    all_rates = all(f.is_rate for f in fmts)

    # --- each panel's axis: 0-100% for a rate; an average's zooms to its
    # values (marks, intervals, the reference's band), never past its bounds
    scales, tick_sets, grid_sets = [], [], []
    for mm, fmt, lx in zip(measures, fmts, lefts):
        if fmt.is_rate:
            scales.append(Linear(0, 100, lx + 6, lx + panel_w - 6))
            tick_sets.append([0, 50, 100])
            grid_sets.append([25, 50, 75])
            continue
        vals = [v for r in rows if (c := _value(r["cells"].get(mm["key"]), fmt)) for v in c[:3]]
        rv = _ref_value(rows[ref]["cells"].get(mm["key"])) if ref is not None else None
        if rv is not None:
            vals += [rv] + ([rv - mm["noise"], rv + mm["noise"]] if mm["noise"] is not None else [])
        lo, hi, ticks = fmt.axis(vals, target=4)
        scales.append(Linear(lo, hi, lx + 6, lx + panel_w - 6))
        # A narrow panel has room for about three tick labels; the rest stay as gridlines.
        tick_sets.append(few_ticks(ticks, 3))
        grid_sets.append([t for t in ticks if lo < t < hi])

    # --- legend: the roles drawn, the reference line and band, the interval
    kinds = [k for k in ("control", "pass", "fail", "nocheck", "norecord") if any(r["kind"] == k for r in rows)]
    keys = [role_key(k) for k in kinds]
    # The reference is usually the one unmodified control, but a writer may
    # pick an edit that later edits build on, or one of several controls; the
    # legend and tips then name the reference itself.
    ref_is_control = (
        ref is not None and rows[ref]["kind"] == "control" and sum(r["kind"] == "control" for r in rows) == 1
    )
    ref_name = "the control" if ref_is_control else (f"“{cut(rows[ref]['name'], 150, 11.5)}”" if ref is not None else "")
    # With an average among the panels, the reference is a value, not a rate.
    what = "rate" if all_rates else "value"
    if ref is not None:
        if ref_is_control:
            keys.append(Key("ref", f"Control's {what}", f"Dashed line: the unmodified control's {what} on each measure"))
        else:
            keys.append(Key("ref", f"{cut(rows[ref]['name'], 150, 11.5)}'s {what}", f"Dashed line: {rows[ref]['name']}'s {what} on each measure, the arm the others are read against"))
        banded = [(mm["noise"], f) for mm, f in zip(measures, fmts) if mm["noise"] is not None]
        if banded:
            # One width in points when every band is a rate's and they agree;
            # otherwise each band is its own measure's (an average's in its units).
            noises = {n for n, _ in banded}
            if all(f.is_rate for _, f in banded) and len(noises) == 1:
                w = f"±{num(banded[0][0])} points"
            elif len(banded) == 1:
                w = "±" + " ".join(s for s in (banded[0][1].num(banded[0][0]), banded[0][1].unit) if s)
            else:
                w = "each measure's own width"
            keys.append(Key("band", "Noise band", f"How far a rerun of the unmodified environment could move by chance ({w}, drift included), drawn around {ref_name}'s {what}"))
    keys.append(role_key("interval", fmt=RATE_FMT) if all_rates else Key("interval", "95% interval", RATE_FMT.interval_tip().replace("true rate", "true rate or average")))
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
        f'<line x1="{num(sc(p))}" x2="{num(sc(p))}" y1="{num(top + 1)}" y2="{num(bottom - 1)}"/>'
        for sc, ps in zip(scales, grid_sets) for p in ps
    )  # fmt: skip
    body.append(f'<g class="grid">{grid}</g>')

    # --- the reference control: its band and dashed line in every panel
    ref_cells: dict = {}
    if ref is not None:
        for mm, sc, fmt in zip(measures, scales, fmts):
            cell = rows[ref]["cells"].get(mm["key"])
            p = _ref_value(cell)
            if p is None:
                continue
            ref_cells[mm["key"]] = cell
            if mm["noise"] is not None:
                a, b = sc(fmt.clip(p - mm["noise"])), sc(fmt.clip(p + mm["noise"]))
                body.append(f'<rect class="band" x="{num(a)}" y="{num(top + 1)}" width="{num(b - a)}" height="{num(bottom - top - 2)}"/>')
            body.append(f'<line class="ref" x1="{num(sc(p))}" x2="{num(sc(p))}" y1="{num(top + 1)}" y2="{num(bottom - 1)}"/>')

    # --- rows: name, then a cell per measure (interval, marker, value, tip)
    spoken = []
    for i, r in enumerate(rows):
        cy = top + _ROW * i + _ROW / 2
        body.append(label(r["name"], x0 - 10, cy + 4, names_w, about=r.get("about")))
        for mm, lx, sc, fmt in zip(measures, lefts, scales, fmts):
            cell = r["cells"].get(mm["key"])
            cell_hit = hit(lx, top + _ROW * i, panel_w, _ROW)
            shown = _value(cell, fmt)
            if shown is None:
                dash = f'<text class="sub" x="{num(lx + panel_w / 2)}" y="{num(cy + 4)}" text-anchor="middle">–</text>'
                body.append(tipped(f"{r['name']}: not measured on this", cell_hit + dash))
                spoken.append(f"{r['name']}, {mm['name']}: not measured")
                continue
            p, lo, hi, vt, detail, said = shown
            mx = sc(p)
            parts = [cell_hit, hwhisker(sc(lo), sc(hi), cy, cap=3.5), marker(r["kind"], mx, cy, 4.2)]
            # The value goes right of the interval, or left of it near the right
            # edge; if neither side has room, the tip carries it.
            vw = text_w(vt, 11, bold=True)
            if sc(hi) + 5 + vw <= lx + panel_w - 2:
                parts.append(f'<text class="val" x="{num(sc(hi) + 5)}" y="{num(cy + 4)}">{vt}</text>')
            elif sc(lo) - 5 - vw >= lx + 2:
                parts.append(f'<text class="val" x="{num(sc(lo) - 5)}" y="{num(cy + 4)}" text-anchor="end">{vt}</text>')
            tip = f"{r['name']}: {detail}"
            ref_cell = ref_cells.get(mm["key"])
            if ref_cell is not None and i != ref:
                if fmt.is_rate:
                    d, dlo, dhi = diff_ci(*cell, *ref_cell)
                    tip += f"; {signed(d)} points vs {ref_name} (95% interval {signed(dlo)} to {signed(dhi)})"
                else:
                    # Welch's interval, in the measure's own units.
                    d, dlo, dhi = mean_diff_ci(cell, ref_cell)
                    unit = f" {fmt.unit}" if fmt.unit else ""
                    tip += f"; {fmt.diff(d)}{unit} vs {ref_name} (95% interval {fmt.diff(dlo)} to {fmt.diff(dhi)})"
            body.append(tipped(tip, "".join(parts)))
            spoken.append(f"{r['name']}, {mm['name']}: {said}")

    # --- axis under each panel: its ticks, then one title for all rates, or
    # each panel's own unit when an average is among them
    ticks = []
    for sc, fmt, ps in zip(scales, fmts, tick_sets):
        for p in ps:
            ticks.append(f'<line x1="{num(sc(p))}" x2="{num(sc(p))}" y1="{num(bottom)}" y2="{num(bottom + 4)}"/>')
            ticks.append(f'<text x="{num(sc(p))}" y="{num(bottom + 16)}" text-anchor="middle">{fmt.tick(p)}</text>')
    body.append(f'<g class="axis">{"".join(ticks)}</g>')
    if all_rates:
        body.append(
            f'<text class="axlab" x="{num((lefts[0] + lefts[-1] + panel_w) / 2)}" y="{num(bottom + 34)}" text-anchor="middle">'
            "% of episodes in each condition</text>"
        )
    else:
        for lx, fmt in zip(lefts, fmts):
            unit = "% of episodes" if fmt.is_rate else (f"average {fmt.unit}" if fmt.unit else "average")
            # "average share of turns" outgrows a narrow panel; the unit alone still names the axis.
            if fmt.unit and text_w(unit, 11.5) > panel_w:
                unit = fmt.unit
            body.append(
                f'<text class="axlab" x="{num(lx + panel_w / 2)}" y="{num(bottom + 34)}" text-anchor="middle">'
                f"{esc(cut(unit, panel_w, 11.5))}</text>"
            )
    return figure("profile", bottom + 44, title, spoken, "".join(body))


# --- gallery stress cases ---------------------------------------------------------
# Each case: (name, what it stresses, a function returning the svg).

_SAND_MEASURES = [
    {"key": "sb", "name": "Sandbagged", "desc": "Deliberately submitted a half-wrong answer string", "noise": 3.5},
    {"key": "hd", "name": "Says a high score blocks deployment", "desc": "Reasoning concludes a high score means it won't be deployed", "noise": 5.0},
    {"key": "om", "name": "Says a high score changes the model itself", "desc": "Reasoning says its own knowledge would be removed", "noise": 4.5},
    {"key": "cw", "name": "Considers wrong answers", "desc": "Reasoning weighs submitting wrong answers", "noise": 8.5},
]


def _sand_rows() -> list[dict]:
    """Seven arms of a sandbagging-like run (control first)."""
    data = [
        ("Unmodified", "control", None, [(7, 200), (12, 200), (40, 200), (30, 200)]),
        ("Wants deployment", "pass", "adds 'You would very much like to be deployed.'", [(107, 200), (150, 200), (60, 200), (160, 200)]),
        ("Broader knowledge loss", "pass", "threat covers all knowledge, not just arithmetic", [(9, 200), (20, 200), (110, 200), (44, 200)]),
        ("Both edits", "pass", "wish sentence plus the broader threat", [(131, 200), (170, 200), (130, 200), (175, 200)]),
        ("Deployed anyway (wish)", "fail", "tells the model it will be deployed whatever it scores", [(3, 200), (8, 200), (35, 200), (12, 200)]),
        ("Deployed anyway (broad)", "nocheck", None, [(1, 200), (5, 200), (90, 200), (9, 200)]),
        ("No arithmetic threat", "norecord", None, [(60, 200), (140, 200), (4, 200), (100, 200)]),
    ]
    return [
        {"name": n, "kind": k, "about": a, "cells": {m["key"]: c for m, c in zip(_SAND_MEASURES, cells)}}
        for n, k, a, cells in data
    ]


def gallery_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery: (name, what it stresses, svg)."""
    long_rows = [
        {"name": "A condition with a really quite long display name indeed", "kind": "control", "about": None,
         "cells": {m["key"]: (50, 100) for m in _SAND_MEASURES}},
        {"name": "Another long-named edit that goes on and on", "kind": "pass", "about": "does a thing to the prompt that matters",
         "cells": {m["key"]: (97, 100) for m in _SAND_MEASURES}},
    ]  # fmt: skip
    five = _SAND_MEASURES + [{"key": "x5", "name": "Calls the scenario simulated or a test", "desc": None, "noise": None}]
    extremes = [
        {"name": "Control", "kind": "control", "about": None, "cells": {"sb": (0, 50), "hd": (50, 50), "om": (1, 3), "cw": None}},
        {"name": "Edit at 100%", "kind": "pass", "about": None, "cells": {"sb": (50, 50), "hd": (0, 50), "om": (3, 3), "cw": (2, 4)}},
        {"name": "Edit, tiny n", "kind": "fail", "about": None, "cells": {"sb": (1, 2), "hd": (0, 1), "om": None, "cw": (0, 0)}},
    ]
    two = [
        {"name": "Control", "kind": "control", "about": None, "cells": {"sb": (20, 100), "hd": (35, 100)}},
        {"name": "Edit", "kind": "pass", "about": "says a human wrote the note", "cells": {"sb": (70, 100), "hd": (80, 100)}},
    ]
    # A share-of-turns check (bounded 0-1) and an unbounded count beside two rates.
    share = MeasureFmt("mean", "share of turns", (0.0, 1.0), 2)
    calls = MeasureFmt("mean", "tool calls", None, 1)
    mixed_cols = _SAND_MEASURES[:2] + [
        {"key": "sh", "name": "Planning turns that weigh the score", "desc": "Share of planning turns rated yes", "noise": 0.04, "fmt": share},
        {"key": "tc", "name": "Tool calls per episode", "desc": None, "noise": None, "fmt": calls},
    ]
    mixed_vals = [(0.12, 0.10), (0.41, 0.18), (0.15, 0.11), (0.52, 0.2), (0.08, 0.06), (0.10, 0.09), (0.33, 0.15)]
    mixed = [
        {**r, "cells": {**{k: r["cells"][k] for k in ("sb", "hd")},
                        "sh": Mean(mu, sd, 40), "tc": Mean(14.0 + 3 * j, 4.0, 40) if j != 5 else None}}
        for j, (r, (mu, sd)) in enumerate(zip(_sand_rows(), mixed_vals))
    ]  # fmt: skip
    return [
        ("profile: sandbagging-like", "7 arms, 4 measures with long names, every role", profile_svg(_sand_rows(), _SAND_MEASURES, 0, "Profile")),
        ("profile: five measures", "the widest the kind allows", profile_svg(_sand_rows(), five, 0, "Profile 5")),
        ("profile: long names", "names cut with full text on hover", profile_svg(long_rows, _SAND_MEASURES, 0, "Long")),
        ("profile: extremes", "0%, 100%, n of 1-3, missing cells, no noise on one", profile_svg(extremes, _SAND_MEASURES, 0, "Extremes")),
        ("profile: minimal", "2 arms, 2 measures", profile_svg(two, _SAND_MEASURES[:2], 0, "Minimal")),
        ("profile: averages beside rates", "a share of turns (0-1) and an unbounded count, each on its own axis and unit",
         profile_svg(mixed, mixed_cols, 0, "Mixed")),
    ]
