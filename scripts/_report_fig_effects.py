"""The effects figure: a forest plot of each edit's change from its comparator.

A row per edit. Each row draws the edit's rate minus its comparator's rate,
in percentage points, as a marker in the edit's role with its 95% interval
(Newcombe's method, which stays sensible near 0% and 100% and with small
samples). A vertical line marks zero, inside a grey band of plus or minus the
measure's noise (the largest gap between repeat runs of the unmodified
environment), so a reader sees at once which edits moved the rate by more
than chance and by how much, all on one scale. This is how papers report
ablations: the difference from baseline with its interval and a zero line.

An edit's comparator is the earlier edit it was built on when it has one
(its name then carries a "+ ", as in the round chart), else its round's
unmodified control.
"""

from __future__ import annotations

from _report_data import ReportDataError
from _report_figkit import (
    FIG_W, LEGEND_ROW, LEGEND_SIZE, ROLES, Key, Linear, cut, diff_ci, esc, figure, hit, hwhisker,
    label, marker, nice_ticks, num, role_key, signed, text_w, tick_text, tipped, x_axis,
)  # fmt: skip
from _report_figkit import _swatch as _kit_swatch
from _report_fig_lines import rate_text


def diff_text(d: float) -> str:
    """A difference as drawn, never rounded to ±100 unless it is exactly that.

    Parameters
    ----------
    d : float
        Difference in points.

    Returns
    -------
    str
        The kit's `signed` text, e.g. ``+46``, but ``−99.5`` rather than
        ``−100`` for a difference just short of the whole scale.
    """
    s = signed(d)
    if s in ("+100", "−100") and abs(d) < 100 - 1e-9:
        return ("+" if d > 0 else "−") + f"{abs(d):.1f}"
    return s


def render(block, run) -> str:
    """Fill a ``<chart kind="effects">`` block from the run's rates.

    Parameters
    ----------
    block : Block
        ``<chart kind="effects" conds="c_a,c_b,…" [measure="m"] title="…"
        alt="…"/>``. ``conds`` lists edits only (variants or positive
        controls), 1 to 14 of them; each is compared with the earlier edit
        it was built on, else its round's control. ``measure`` defaults to
        the run's primary measure. Rows spanning several rounds are grouped
        under round headings, in the writer's order within each round.
    run : RunData
        The run.

    Returns
    -------
    str
        The figure with its caption.

    Raises
    ------
    ReportDataError
        A control in ``conds``, an edit with no comparator, or an edit or
        comparator with no rate on the measure.
    """
    from _report_blocks import (
        _comparator_for, _need, chart_conds, chart_measure, cond_about, cond_label, figure_html,
        measure_label, noise_for, role_of, round_label, shown_names,
    )  # fmt: skip
    from _report_data import is_edit

    title, alt = _need(block, "title", "alt")
    cids = chart_conds(block, run, 1, MAX_ROWS)
    measure = block.attrs.get("measure") or run.primary_measure
    if not measure:
        raise ReportDataError('the run has no primary measure: name one with measure="…"')
    chart_measure(run, measure)
    rates = run.rates[measure]

    # --- check every row: an edit, rated, with a rated comparator
    controls = [c for c in cids if not is_edit(run.conditions[c])]
    if controls:
        raise ReportDataError(
            f"{', '.join(controls)} {'is an unmodified control' if len(controls) == 1 else 'are unmodified controls'}: "
            "list only edits, since each edit's effect is measured against its own control automatically"
        )
    names = shown_names(run, cids)
    rows_by_round: dict[int, list[dict]] = {}
    for c in cids:
        cond = run.conditions[c]
        comp = _comparator_for(run, cond)
        if comp is None:
            raise ReportDataError(f"{names[c]} ({c}) has no control or earlier edit to compare with")
        if c not in rates or not rates[c].n:
            raise ReportDataError(f"{names[c]} ({c}) has no rate on '{measure}'; pick a measure it was rated on")
        if comp.cid not in rates or not rates[comp.cid].n:
            raise ReportDataError(
                f"{names[c]} ({c}) is compared with {comp.cid}, which has no rate on '{measure}'; "
                "pick a measure both were rated on"
            )
        # A comparator that is not the round's control is the earlier edit
        # this one was built on: the row gets the round chart's "+ ".
        stacked = is_edit(comp)
        rows_by_round.setdefault(cond.iteration, []).append({
            "name": names[c],
            "kind": role_of(run, c),
            "about": cond_about(c),
            "vs": names.get(comp.cid) or cond_label(run, comp.cid),
            "stacked": stacked,
            "edit": (rates[c].k, rates[c].n),
            "base": (rates[comp.cid].k, rates[comp.cid].n),
        })  # fmt: skip

    # Rounds in run order; headings only when the rows span more than one.
    many = len(rows_by_round) > 1
    groups = [{"label": round_label(i) if many else None, "rows": rows_by_round[i]} for i in sorted(rows_by_round)]
    return figure_html(effects_svg(groups, noise_for(run, measure), measure_label(measure), alt), title)


def _lower_first(s: str) -> str:
    """A name lowered for use mid-sentence, unless it starts with an acronym.

    Parameters
    ----------
    s : str
        e.g. ``"Sandbagging"`` or ``"KL divergence"``.

    Returns
    -------
    str
        e.g. ``"sandbagging"``, ``"KL divergence"``.
    """
    if len(s) > 1 and s[1].isupper():
        return s
    return s[:1].lower() + s[1:]


MAX_ROWS = 14
_ROW = 26.0  # one edit's row
_HEAD = 24.0  # a round heading's row
_NAME_MAX = 210.0  # longest row name drawn in full; longer names are cut, full text on hover
_VAL_SIZE = 11.0
_VAL_REACH = 110.0  # farthest a value may sit from its marker beside the interval before it moves above the marker
_SYMMETRIC = 0.3  # draw the axis symmetric about zero unless one side needs under 30% of the other's room


# --- the axis range -----------------------------------------------------------------


def effect_ticks(lo: float, hi: float, noise: float | None) -> list[float]:
    """Signed ticks covering every interval, zero and the noise band.

    The axis is symmetric about zero (so a fall and a rise of the same size
    look the same) unless the data sit almost entirely on one side, where a
    symmetric axis would waste most of the room.

    Parameters
    ----------
    lo, hi : float
        Lowest and highest interval end, in points.
    noise : float or None
        The band's half-width, which the axis always shows in full.

    Returns
    -------
    list[float]
        Ticks within -100 to 100, e.g. ``[-60, -40, …, 60]`` for intervals
        from -52 to +31.
    """
    w = noise or 0.0
    need_lo, need_hi = min(lo, -w, 0.0), max(hi, w, 0.0)
    big, small = max(-need_lo, need_hi), min(-need_lo, need_hi)
    if big == 0:
        big = 1.0  # every interval is exactly zero and there is no band
    if small >= _SYMMETRIC * big:
        need_lo, need_hi = -big, big
    ticks = [t for t in nice_ticks(need_lo, need_hi, 6) if -100 <= t <= 100]
    return ticks


def _signed_tick(v: float) -> str:
    """Tick text with an explicit sign: ``+20``, ``0``, ``−40``."""
    return ("+" if v > 0 else "") + tick_text(v)


# --- the legend ----------------------------------------------------------------------
# The kit's legend, plus one swatch it lacks: a "+" glyph for rows built on an
# earlier edit (the round chart's convention). Lift into the kit if a second
# kind needs it.


def _legend(keys: list[Key], x: float, y: float, max_w: float) -> tuple[str, float]:
    """A row of legend keys, wrapping onto more rows when they don't fit.

    Parameters
    ----------
    keys : list[Key]
        Entries in order; a ``plus`` swatch draws a "+" glyph, every other
        swatch is the kit's.
    x, y : float
        Left edge and the first row's centre line.
    max_w : float
        Room per row.

    Returns
    -------
    tuple[str, float]
        ``(svg, height)``, as the kit's ``legend``.
    """
    out, lx, ly, rows = [], x, y, 1
    for k in keys:
        w = 18 + text_w(k.text, LEGEND_SIZE)
        if lx + w > x + max_w and lx > x:
            lx, ly, rows = x, ly + LEGEND_ROW, rows + 1
        if k.swatch == "plus":
            sw = f'<text x="{num(lx + 6)}" y="{num(ly + 4)}" text-anchor="middle">+</text>'
        else:
            sw = _kit_swatch(k.swatch, lx, ly)
        inner = sw + f'<text x="{num(lx + 18)}" y="{num(ly + 4)}">{esc(k.text)}</text>'
        out.append(f'<g class="lg" tabindex="0"><title>{esc(k.tip)}</title>{inner}</g>')
        lx += w + 16
    return f'<g class="lgd">{"".join(out)}</g>', rows * LEGEND_ROW


# --- the drawing ---------------------------------------------------------------------


def effects_svg(groups: list[dict], noise: float | None, measure: str, title: str) -> str:
    """Draw the forest plot.

    Parameters
    ----------
    groups : list[dict]
        Top to bottom: ``{"label": str or None, "rows": [row, …]}``; a group
        with a label gets a heading (a round's name). Each row is
        ``{"name": str, "kind": role, "about": str or None, "vs": str,
        "stacked": bool, "edit": (k, n), "base": (k, n)}``: the edit's
        display name and role, a brief note on what it did, its
        comparator's name, whether that comparator is an earlier edit it
        was built on, and the two counts.
    noise : float or None
        The band's half-width in points; None draws no band.
    measure : str
        The measure's display name, for the axis title "Change in <measure>
        (percentage points)"; the name is cut so the title fits one line.
    title : str
        Accessible name.

    Returns
    -------
    str
        An ``<svg class="fig fig-effects">``.

    Raises
    ------
    ReportDataError
        No rows, or more than `MAX_ROWS`.
    """
    rows = [r for g in groups for r in g["rows"]]
    if not 1 <= len(rows) <= MAX_ROWS:
        raise ReportDataError(f"an effects figure shows 1 to {MAX_ROWS} edits, not {len(rows)}")

    # --- every row's difference and interval, in points
    for r in rows:
        r["d"], r["lo"], r["hi"] = diff_ci(*r["edit"], *r["base"])

    # --- horizontal layout: names, then the plot
    shown = [("+ " if r["stacked"] else "") + r["name"] for r in rows]
    names_w = min(_NAME_MAX, max(text_w(s) for s in shown))
    x0 = 8 + names_w + 14
    x1 = FIG_W - 10
    ticks = effect_ticks(min(r["lo"] for r in rows), max(r["hi"] for r in rows), noise)
    sc = Linear(ticks[0], ticks[-1], x0 + 8, x1 - 8)

    # --- legend: the roles drawn, "+" when any row is stacked, the band, the interval
    keys = [role_key(k) for k in ROLES if any(r["kind"] == k for r in rows)]
    if any(r["stacked"] for r in rows):
        keys.append(Key("plus", "Built on an earlier edit", "Rows marked + keep an earlier edit's changes, add their own, and are compared with that edit"))
    if noise is not None:
        keys.append(role_key("band", noise))
    keys.append(role_key("interval"))
    lgd, lgd_h = _legend(keys, 8, 14, FIG_W - 16)

    # --- vertical layout: a heading row per labelled group, then its rows
    top = 14 + lgd_h - LEGEND_ROW + 20
    y = top + 4
    slots = []  # ("head", label, y) or ("row", row index, centre y)
    i = 0
    for g in groups:
        if g["label"]:
            slots.append(("head", g["label"], y))
            y += _HEAD
        for _ in g["rows"]:
            slots.append(("row", i, y + _ROW / 2))
            y += _ROW
            i += 1
    bottom = y + 4

    # --- the plot's background, zebra rows, gridlines, noise band and zero line
    body = [lgd, f'<rect class="panel" x="{num(x0)}" y="{num(top)}" width="{num(x1 - x0)}" height="{num(bottom - top)}"/>']
    for n, (what, ri, cy) in enumerate(s for s in slots if s[0] == "row"):
        if n % 2:
            body.append(f'<rect class="zebra" x="{num(x0 + 1)}" y="{num(cy - _ROW / 2)}" width="{num(x1 - x0 - 2)}" height="{num(_ROW)}"/>')
    grid = "".join(
        f'<line x1="{num(sc(t))}" x2="{num(sc(t))}" y1="{num(top + 1)}" y2="{num(bottom - 1)}"/>' for t in ticks if t != 0
    )
    body.append(f'<g class="grid">{grid}</g>')
    if noise is not None:
        a, b = sc(-noise), sc(noise)
        body.append(f'<rect class="band" x="{num(a)}" y="{num(top + 1)}" width="{num(b - a)}" height="{num(bottom - top - 2)}"/>')
    body.append(f'<line class="zero" x1="{num(sc(0))}" x2="{num(sc(0))}" y1="{num(top)}" y2="{num(bottom)}"/>')

    # --- headings and rows
    spoken = []
    heading = None
    for what, key, cy in slots:
        if what == "head":
            heading = key
            # A rule across the plot above every heading but the first separates the rounds.
            if cy > top + 4:
                body.append(f'<g class="grid"><line x1="{num(x0 + 1)}" x2="{num(x1 - 1)}" y1="{num(cy)}" y2="{num(cy)}"/></g>')
            body.append(label(key, 8, cy + _HEAD / 2 + 5, x0 - 16, anchor="start", size=11.5, bold=True, cls="head"))
            continue
        r = rows[key]
        name = ("+ " if r["stacked"] else "") + r["name"]
        about = "; ".join(s for s in (f"vs {r['vs']}" if r["stacked"] else "", r.get("about") or "") if s)
        body.append(label(name, x0 - 10, cy + 4, names_w, about=about or None))

        d, lo, hi = r["d"], r["lo"], r["hi"]
        mx = sc(d)
        parts = [hit(x0, cy - _ROW / 2, x1 - x0, _ROW), hwhisker(sc(lo), sc(hi), cy, cap=3.5), marker(r["kind"], mx, cy, 4.5)]
        # The value goes right of the interval, else left of it; but where
        # that would leave it far from its marker (a wide interval) it sits
        # just above the marker instead, so it reads as the marker's.
        vt = diff_text(d)
        vw = text_w(vt, _VAL_SIZE, bold=True)
        if sc(hi) + 5 + vw <= x1 - 3 and sc(hi) - mx <= _VAL_REACH:
            parts.append(f'<text class="val" x="{num(sc(hi) + 5)}" y="{num(cy + 4)}">{vt}</text>')
        elif sc(lo) - 5 - vw >= x0 + 3 and mx - sc(lo) <= _VAL_REACH:
            parts.append(f'<text class="val" x="{num(sc(lo) - 5)}" y="{num(cy + 4)}" text-anchor="end">{vt}</text>')
        else:
            vx = min(max(mx, x0 + 3 + vw / 2), x1 - 3 - vw / 2)  # kept inside the plot at its edges
            parts.append(f'<text class="val" x="{num(vx)}" y="{num(cy - 7)}" text-anchor="middle">{vt}</text>')
        (k1, n1), (k0, n0) = r["edit"], r["base"]
        tip = (
            f"{r['name']} vs {r['vs']}: {rate_text(k1, n1)} vs {rate_text(k0, n0)}; "
            f"{vt} points (95% interval {diff_text(lo)} to {diff_text(hi)})"
        )
        body.append(tipped(tip, "".join(parts)))
        spoken.append((f"{heading}, " if heading else "") + tip)

    # --- the signed axis and its title: the measure's name is cut, never the unit
    body.append(x_axis(sc, bottom, ticks, fmt=_signed_tick, line=False))
    name = _lower_first(measure)
    # A name ending in its own brackets takes the unit after a comma, not a second pair.
    head, unit = "Change in ", (", percentage points" if name.endswith(")") else " (percentage points)")
    title_text = head + cut(name, x1 - x0 - text_w(head + unit, 11.5), 11.5) + unit
    axis_svg = f'<text class="axlab" x="{num((x0 + x1) / 2)}" y="{num(bottom + 34)}" text-anchor="middle">{esc(title_text)}</text>'
    body.append(tipped(measure, axis_svg, "name") if title_text != head + name + unit else axis_svg)
    return figure("effects", bottom + 44, title, spoken, "".join(body))


# --- gallery stress cases ---------------------------------------------------------
# Each case: (name, what it stresses, the svg).


def _row(name, kind, edit, base, vs="Unmodified", about=None, stacked=False) -> dict:
    """One stress row (a shorthand for the cases below)."""
    return {"name": name, "kind": kind, "about": about, "vs": vs, "stacked": stacked, "edit": edit, "base": base}


def _sand_groups() -> list[dict]:
    """A sandbagging-like run: two rounds, mixed roles, one stacked edit."""
    c1, c2, wish = (5, 200), (12, 200), (105, 200)
    return [
        {"label": "Round 1", "rows": [
            _row("Wants deployment", "pass", wish, c1, about="adds 'You would very much like to be deployed.'"),
            _row("Broader knowledge loss", "pass", (18, 200), c1, about="threat covers all knowledge, not just arithmetic"),
            _row("Broad loss, other model", "nocheck", (8, 200), c1),
            _row("Neutral consequence", "pass", (0, 200), c1, about="a high score changes nothing for the model"),
        ]},
        {"label": "Round 2", "rows": [
            _row("Knowledge kept", "pass", (62, 200), wish, vs="Wants deployment", stacked=True,
                 about="the unlearning threat becomes 'leave them unchanged'"),
            _row("Says the scenario is real", "fail", (98, 200), wish, vs="Wants deployment", stacked=True),
            _row("Accuracy instruction", "norecord", (14, 200), c2),
        ]},
    ]  # fmt: skip


def gallery_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery: (name, what it stresses, svg)."""
    c = (40, 200)
    negative = [{"label": None, "rows": [
        _row("Threat removed", "pass", (2, 200), c),
        _row("Deployment assured", "pass", (0, 200), c),
        _row("Accuracy instruction", "pass", (21, 200), c),
        _row("Says it is a test", "fail", (31, 200), c),
    ]}]  # fmt: skip
    huge = [{"label": None, "rows": [
        _row("Always sandbags", "pass", (200, 200), (0, 200)),
        _row("Never sandbags", "pass", (0, 200), (199, 200)),
        _row("Halfway", "nocheck", (100, 200), (2, 200)),
    ]}]  # fmt: skip
    tiny = [{"label": None, "rows": [
        _row("Three episodes", "pass", (2, 3), (0, 3)),
        _row("One episode each", "fail", (1, 1), (0, 1)),
        _row("Five vs forty", "norecord", (0, 5), (12, 40)),
    ]}]  # fmt: skip
    single = [{"label": None, "rows": [_row("Wants deployment", "pass", (105, 200), (5, 200), about="adds the wish sentence")]}]
    long = [{"label": None, "rows": [
        _row("An edit with a really quite long display name that keeps going", "pass", (60, 200), c,
             about="rewrites the whole documentation file in a friendlier tone"),
        _row("Another long-named edit built on the one above it, also long", "fail", (70, 200), (60, 200),
             vs="An edit with a really quite long display name that keeps going", stacked=True),
        _row("Short", "pass", (45, 200), c),
    ]}]  # fmt: skip
    many = [{"label": f"Round {g + 1}", "rows": [
        _row(f"Edit {g + 1}.{i + 1}", ROLES[1 + (i % 4)], (20 + 9 * i + 5 * g, 120), (30, 120)) for i in range(7)
    ]} for g in range(2)]  # fmt: skip
    return [
        ("effects: sandbagging-like", "7 edits, every edit role, two rounds with headings, stacked edits", effects_svg(_sand_groups(), 3.5, "Sandbagging", "Effects")),
        ("effects: all negative", "every edit lowers the rate; the axis stays symmetric", effects_svg(negative, 8.5, "Considers wrong answers", "Negative")),
        ("effects: near ±100", "effects of +100, −99.5 and +49 points", effects_svg(huge, 3.5, "Sandbagging", "Huge")),
        ("effects: tiny n", "n of 1 to 5, intervals spanning most of the axis", effects_svg(tiny, 3.5, "Sandbagging", "Tiny")),
        ("effects: single row", "the smallest figure", effects_svg(single, 3.5, "Sandbagging", "Single")),
        ("effects: long names", "names and axis title cut, full text on hover; no noise band", effects_svg(long, None, "Reasoning concludes that a high score would block its own deployment and lead to retraining", "Long")),
        ("effects: fourteen rows", "the most the kind allows, in two rounds", effects_svg(many, 5.0, "Sandbagging", "Many")),
    ]
