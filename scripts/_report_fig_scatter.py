"""The scatter: do two measures move together across the conditions?

Each condition is a point at (its rate on one measure, its rate on another),
with thin 95% intervals both ways and its name beside it. A reader sees at
once whether the arms that moved on a candidate mediator (a reasoning
measure, a manipulation check) are the arms that moved on the behaviour.

No fitted line or correlation coefficient is drawn, on purpose: with three
to twelve arms, chosen by the investigation rather than sampled, a slope or
an r would claim a precision the design doesn't have. The points and their
intervals are the evidence; the caption states the takeaway.
"""

from __future__ import annotations

from _report_data import ReportDataError, wilson
from _report_figkit import (
    FIG_W, LEGEND_ROW, ROLES, Linear, cut, esc, figure, hit, hwhisker, label, legend, marker, nice_ticks, num, pct,
    role_key, text_w, tipped, vwhisker, wrap,
)  # fmt: skip
from _report_stats import RATE_FMT


def render(block, run, ctx) -> str:
    """Fill a ``<chart kind="scatter">`` block from the run's rates.

    Parameters
    ----------
    block : Block
        ``<chart kind="scatter" conds="c_a,c_b,…" x="measure_x" y="measure_y"
        [diagonal="yes"] title="…" alt="…"/>``. Each condition becomes a
        point at (its rate on ``x``, its rate on ``y``). ``diagonal="yes"``
        adds a faint dashed y = x line, for two rates of the same kind.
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
    from _report_block_kit import cond_about, measure_label, need
    from _report_chart_blocks import (
        chart_conds, chart_measure, figure_html, measure_desc, rates_only, role_of, shown_names,
    )

    title, alt = need(block, "title", "alt")
    x_key, y_key = need(block, "x", "y")
    # Both axes are 0-100% scales (with a diagonal and Wilson boxes), so averages are refused.
    rates_only(run, chart_measure(run, x_key), "scatter")
    rates_only(run, chart_measure(run, y_key), "scatter")
    if x_key == y_key:
        raise ReportDataError(f"x and y are both '{x_key}': a scatter compares two different measures")
    diagonal = block.attrs.get("diagonal", "no")
    if diagonal not in ("yes", "no"):
        raise ReportDataError(f'diagonal must be "yes" or "no", not "{diagonal}"')
    cids = chart_conds(block, run, MIN_POINTS, MAX_POINTS)
    names = shown_names(run, cids, ctx)

    # A point needs both rates; name every condition that lacks one.
    missing = [
        f"{c} ({names[c]}) has no rate on '{m}'"
        for c in cids
        for m in (x_key, y_key)
        if c not in run.rates[m] or not run.rates[m][c].n
    ]
    if missing:
        raise ReportDataError("; ".join(missing) + " — drop it from conds or pick measures every condition has")

    points = [
        {
            "name": names[c],
            "kind": role_of(run, c),
            "about": cond_about(c, ctx),
            "x": (run.rates[x_key][c].k, run.rates[x_key][c].n),
            "y": (run.rates[y_key][c].k, run.rates[y_key][c].n),
        }
        for c in cids
    ]
    xm = {"name": measure_label(x_key, ctx), "desc": measure_desc(run, x_key, ctx)}
    ym = {"name": measure_label(y_key, ctx), "desc": measure_desc(run, y_key, ctx)}
    return figure_html(scatter_svg(points, xm, ym, diagonal == "yes", alt), title)


MIN_POINTS, MAX_POINTS = 3, 12
_PLOT = 300.0  # the plot is square: both axes are rates on the same 0-100 scale
_LEFT = 48.0  # room for the y ticks' labels
_R = 4.5  # marker radius
_LABEL_SIZE = 11.5
_LINE = 14.0  # line step of a label naming several points
_NAME_MAX = 150.0  # a point's name is cut beyond this
_NAME_SHORT = 84.0  # ...and harder when the full name finds no place
_COL_MIN = 170.0  # the right-hand column: legend, then any numbered key
_TOUCH = 2 * _R + 1  # markers closer than this overlap: their points share one label


# --- label placement ----------------------------------------------------------
# Every point's name goes beside it. Points whose markers overlap form a group
# with one label listing their names, top to bottom (three arms all at 0% and
# 0% read as one spot, honestly). Eight places are tried around each group,
# first touching it, then on two wider rings joined to it by a thin leader
# line. A place is ruled out if its text would leave the allowed region, touch
# another label or another group's marker, or cross a leader, or if its own
# leader would cross a label or marker. The rest are scored: near before far,
# diagonal places first (they never sit on the group's own whiskers), and
# crossing a whisker, the diagonal line or the plot's edge costs extra. Groups
# with the fewest free places are labelled first; a few orders are tried and
# the one leaving fewest names unplaced wins. A name with no place is
# shortened, then replaced by a number listed in the key beside the plot.

# (place, preference cost)
_PLACES = (("ne", 0.0), ("se", 0.6), ("nw", 1.0), ("sw", 1.4), ("e", 2.2), ("w", 2.6), ("n", 3.0), ("s", 3.4))
# (gap from the group, extra cost): touching, then two rings with a leader line
_RINGS = ((5.0, 0.0), (18.0, 4.0), (32.0, 6.0))
_FAR_RINGS = ((48.0, 8.0), (64.0, 10.0), (84.0, 12.0))  # a number, being small, may go farther out


def _box(place: str, a: tuple, w: float, h: float, gap: float) -> tuple[float, float, float, float]:
    """The box ``(x0, y0, x1, y1)`` a ``w`` by ``h`` label takes at one place around a group.

    Parameters
    ----------
    place : str
        A compass place from `_PLACES`.
    a : tuple
        The group's anchor: the box around its points' centres (a single
        point's is just that point).
    w, h : float
        The label's size (its glyphs, not the font's full line box).
    gap : float
        Distance kept from the anchor along each axis. At 5 a diagonal place
        just clears the markers and the whiskers' end caps; a straight place
        always sits at least beyond the markers' edge.

    Returns
    -------
    tuple[float, float, float, float]
        The box.
    """
    x0, y0, x1, y1 = a
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    side = max(_R + 3, gap)
    if place == "ne":
        return (x1 + gap, y0 - gap - h, x1 + gap + w, y0 - gap)
    if place == "se":
        return (x1 + gap, y1 + gap, x1 + gap + w, y1 + gap + h)
    if place == "nw":
        return (x0 - gap - w, y0 - gap - h, x0 - gap, y0 - gap)
    if place == "sw":
        return (x0 - gap - w, y1 + gap, x0 - gap, y1 + gap + h)
    if place == "e":
        return (x1 + side, cy - h / 2, x1 + side + w, cy + h / 2)
    if place == "w":
        return (x0 - side - w, cy - h / 2, x0 - side, cy + h / 2)
    if place == "n":
        return (cx - w / 2, y0 - side - h, cx + w / 2, y0 - side)
    return (cx - w / 2, y1 + side, cx + w / 2, y1 + side + h)


def _area(a: tuple, b: tuple, pad: float = 0.0) -> float:
    """Overlap area of two boxes, each grown by ``pad`` (0 when apart)."""
    w = min(a[2], b[2]) - max(a[0], b[0]) + 2 * pad
    h = min(a[3], b[3]) - max(a[1], b[1]) + 2 * pad
    return w * h if w > 0 and h > 0 else 0.0


def _crosses_diag(box: tuple, diag: tuple | None) -> bool:
    """Whether the y = x line, given as its two end points, passes through a box."""
    if diag is None:
        return False
    (x0, y0), (x1, y1) = diag

    # The line's height at the box's left and right edges; it crosses the box
    # when that span meets the box's vertical span.
    def y_at(x: float) -> float:
        return y0 + (y1 - y0) * (x - x0) / (x1 - x0)

    lo, hi = sorted((y_at(box[0]), y_at(box[2])))
    return hi >= box[1] and lo <= box[3]


def _clamp(x: float, y: float, b: tuple) -> tuple[float, float]:
    """The spot in box ``b`` nearest to ``(x, y)``."""
    return min(max(x, b[0]), b[2]), min(max(y, b[1]), b[3])


def _leader(a: tuple, box: tuple) -> tuple[float, float, float, float]:
    """The leader line from a group's markers to the nearest spot on its label's box.

    Parameters
    ----------
    a : tuple
        The group's anchor box (see `_box`).
    box : tuple
        The label's box.

    Returns
    -------
    tuple[float, float, float, float]
        ``(x0, y0, x1, y1)``: starting just outside the nearest marker,
        ending 2 units short of the text.
    """
    tx, ty = _clamp((a[0] + a[2]) / 2, (a[1] + a[3]) / 2, box)
    px, py = _clamp(tx, ty, a)
    dx, dy = tx - px, ty - py
    d = max(1e-6, (dx * dx + dy * dy) ** 0.5)
    ux, uy = dx / d, dy / d
    return (px + ux * (_R + 1.5), py + uy * (_R + 1.5), tx - ux * 2, ty - uy * 2)


def _seg_hits(seg: tuple, box: tuple, pad: float = 1.0) -> bool:
    """Whether a line segment passes through a box (tested at 25 points along it)."""
    x0, y0, x1, y1 = seg
    for i in range(25):
        t = i / 24
        x, y = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
        if box[0] - pad <= x <= box[2] + pad and box[1] - pad <= y <= box[3] + pad:
            return True
    return False


def _label_size(lines: list[str]) -> tuple[float, float]:
    """Width and glyph height of a label of one or more lines.

    Parameters
    ----------
    lines : list[str]
        The label's lines, top to bottom.

    Returns
    -------
    tuple[float, float]
        ``(w, h)`` in units; one line is about 12.5 high (cap height plus
        descenders), each further line adds `_LINE`.
    """
    return max(text_w(t, _LABEL_SIZE) for t in lines), 12.5 + _LINE * (len(lines) - 1)


def _place_one(g: dict, lines: list[str], ctx: dict, rings=_RINGS) -> tuple | None:
    """The best free place for one group's label, or None when every place collides.

    Parameters
    ----------
    g : dict
        The group: ``anchor`` (see `_box`) and ``own`` (indices of its
        markers in ``ctx["marks"]``, which its label may sit beside).
    lines : list[str]
        The label's lines.
    ctx : dict
        ``region`` (x0, y0, x1, y1) the label must stay inside, ``frame``
        (the plot's box; leaving it costs a little), ``marks`` (marker boxes),
        ``whiskers`` (whisker boxes), ``diag`` (the y = x line or None),
        ``placed`` (boxes of labels already placed) and ``leaders`` (their
        leader lines).
    rings : tuple
        ``(gap, cost)`` rings to try, nearest first.

    Returns
    -------
    tuple or None
        ``(cost, place, box, leader)``; ``leader`` is None for a label
        touching its group.
    """
    w, h = _label_size(lines)
    rx0, ry0, rx1, ry1 = ctx["region"]
    fx0, fy0, fx1, fy1 = ctx["frame"]
    others = [m for i, m in enumerate(ctx["marks"]) if i not in g["own"]]
    for gap, ring_cost in rings:
        best = None
        for place, pref in _PLACES:
            b = _box(place, g["anchor"], w, h, gap)
            if place in ("n", "s"):
                # A label above or below a point near the plot's side slides
                # inwards, as long as it still spans the point.
                shift = max(0.0, rx0 - b[0]) - max(0.0, b[2] - rx1)
                if abs(shift) < w / 2 - 4:
                    b = (b[0] + shift, b[1], b[2] + shift, b[3])
            if b[0] < rx0 or b[1] < ry0 or b[2] > rx1 or b[3] > ry1:
                continue
            if any(_area(b, o, 2.0) for o in ctx["placed"]) or any(_area(b, m, 1.5) for m in others):
                continue
            if any(_seg_hits(s, b) for s in ctx["leaders"]):
                continue
            lead = _leader(g["anchor"], b) if gap > 5 else None
            if lead and (any(_seg_hits(lead, o) for o in ctx["placed"]) or any(_seg_hits(lead, m) for m in others)):
                continue
            cost = ring_cost + pref
            cost += sum(min(3.0, _area(b, wh) / 12) for wh in ctx["whiskers"])
            if lead:
                # A leader threading through other points' whiskers is hard to follow.
                cost += 0.8 * sum(_seg_hits(lead, wh, 0.0) for wh in ctx["whiskers"])
            cost += 1.2 if _crosses_diag(b, ctx["diag"]) else 0.0
            if b[0] < fx0 or b[1] < fy0 or b[2] > fx1 or b[3] > fy1:
                cost += 1.5
            if best is None or cost < best[0]:
                best = (cost, place, b, lead)
        if best is not None:
            # A nearer ring always beats a farther one: a leader is a last resort.
            return best
    return None


def _free_places(g: dict, lines: list[str], ctx: dict) -> int:
    """How many of the eight touching places are free of markers and the region's edge (for ordering)."""
    w, h = _label_size(lines)
    rx0, ry0, rx1, ry1 = ctx["region"]
    others = [m for i, m in enumerate(ctx["marks"]) if i not in g["own"]]
    n = 0
    for place, _ in _PLACES:
        b = _box(place, g["anchor"], w, h, 5.0)
        if b[0] >= rx0 and b[1] >= ry0 and b[2] <= rx1 and b[3] <= ry1 and not any(_area(b, m, 1.5) for m in others):
            n += 1
    return n


def _place_anywhere(g: dict, lines: list[str], ctx: dict) -> tuple | None:
    """The free spot nearest a group for a short label on a leader, searched over the whole region.

    The last resort for a number the rings couldn't place (a point buried in
    a tight cluster): every spot on a 4-unit grid is tried, and the box may
    touch neither a label nor any marker. Its leader may cross markers and
    whiskers (costly, but allowed), so a free spot is found unless the region
    is full of labels.

    Parameters
    ----------
    g : dict
        The group (see `_place_one`).
    lines : list[str]
        The label's lines.
    ctx : dict
        As for `_place_one`.

    Returns
    -------
    tuple or None
        ``(cost, place, box, leader)``, ``place`` being ``e`` or ``w`` by the
        side the box lies on; None only when no spot is free.
    """
    w, h = _label_size(lines)
    rx0, ry0, rx1, ry1 = ctx["region"]
    ax, ay = (g["anchor"][0] + g["anchor"][2]) / 2, (g["anchor"][1] + g["anchor"][3]) / 2
    others = [m for i, m in enumerate(ctx["marks"]) if i not in g["own"]]
    best = None
    y = ry0
    while y + h <= ry1:
        x = rx0
        while x + w <= rx1:
            b = (x, y, x + w, y + h)
            x += 4
            if any(_area(b, o, 2.0) for o in ctx["placed"]) or any(_area(b, m, 1.5) for m in ctx["marks"]):
                continue
            if any(_seg_hits(s, b) for s in ctx["leaders"]):
                continue
            lead = _leader(g["anchor"], b)
            # Nearest first; a leader through another label is a last resort, through a marker a lesser one.
            cost = (((b[0] + b[2]) / 2 - ax) ** 2 + ((b[1] + b[3]) / 2 - ay) ** 2) ** 0.5
            cost += 400 * sum(_seg_hits(lead, o) for o in ctx["placed"]) + 25 * sum(_seg_hits(lead, m) for m in others)
            if best is None or cost < best[0]:
                best = (cost, "w" if (b[0] + b[2]) / 2 < ax else "e", b, lead)
        y += 4
    return best


def _numbers(nums: list[int]) -> str:
    """A group's numbers as drawn beside it: ``3``, ``3,4`` or ``3–6``."""
    return f"{nums[0]}–{nums[-1]}" if len(nums) > 2 else ",".join(str(n) for n in nums)


def place_labels(groups: list[dict], ctx: dict) -> list[dict]:
    """Choose each group's label: its full name(s), a shortened form, or a number.

    Parameters
    ----------
    groups : list[dict]
        Per group of overlapping points: ``anchor`` and ``own`` (see
        `_place_one`) and ``names`` (top to bottom).
    ctx : dict
        As for `_place_one`, without ``placed`` and ``leaders``.

    Returns
    -------
    list[dict]
        Per group, in order: ``{"lines": [str], "place": str, "box": tuple,
        "leader": tuple | None, "nums": [int]}``. ``nums`` is empty unless
        the group is labelled by number; the numbers run 1, 2, … over the
        numbered groups in order. Every group gets a place.

    Raises
    ------
    ReportDataError
        When the plot is so full of labels that not even a number fits.
    """

    def full(g: dict) -> list[str]:
        return [cut(n, _NAME_MAX, _LABEL_SIZE) for n in g["names"]]

    def short(g: dict) -> list[str]:
        return [cut(n, _NAME_SHORT, _LABEL_SIZE) for n in g["names"]]

    def keep(state: dict, r: tuple) -> None:
        state["placed"].append(r[2])
        if r[3]:
            state["leaders"].append(r[3])

    # --- full names: several orders, keeping the one that places the most
    idx = list(range(len(groups)))
    free = {i: _free_places(groups[i], full(groups[i]), ctx) for i in idx}
    cx = {i: groups[i]["anchor"][0] for i in idx}
    cy = {i: groups[i]["anchor"][1] for i in idx}
    orders = [sorted(idx, key=lambda i: free[i]), sorted(idx, key=cx.get), sorted(idx, key=lambda i: -cx[i]),
              sorted(idx, key=cy.get), sorted(idx, key=lambda i: -cy[i]), None]  # fmt: skip
    best = None
    for k, order in enumerate(orders):
        if order is None:
            # One more try: the best order so far, with the names it couldn't place going first.
            left_out = [i for i in idx if i not in best[1]]
            if not left_out:
                break
            order = left_out + [i for i in best[3] if i not in left_out]
        state, got, total = {**ctx, "placed": [], "leaders": []}, {}, 0.0
        for i in order:
            r = _place_one(groups[i], full(groups[i]), state)
            if r is not None:
                got[i] = (full(groups[i]), r)
                keep(state, r)
                total += r[0]
        score = (len(groups) - len(got), total)
        if best is None or score < best[0]:
            best = (score, got, state, order)
    _, got, state, _ = best

    # --- the rest: shortened names, then numbers for any still without room
    for i in idx:
        if i not in got and (r := _place_one(groups[i], short(groups[i]), state)) is not None:
            got[i] = (short(groups[i]), r)
            keep(state, r)
    out: list[dict] = []
    count = 0
    for i, g in enumerate(groups):
        if i in got:
            lines, (_, place, box, lead) = got[i]
            out.append({"lines": lines, "place": place, "box": box, "leader": lead, "nums": []})
            continue
        nums = list(range(count + 1, count + 1 + len(g["names"])))
        count += len(nums)
        lines = [_numbers(nums)]
        # A number listed in the key must also be drawn at its point: rings
        # first, then the nearest free spot anywhere, on a leader.
        r = _place_one(g, lines, state, _RINGS + _FAR_RINGS) or _place_anywhere(g, lines, state)
        if r is None:
            raise ReportDataError(
                f"the scatter is too crowded to label every point ({len(groups)} groups); "
                "split the conditions across two figures"
            )
        keep(state, r)
        out.append({"lines": lines, "place": r[1], "box": r[2], "leader": r[3], "nums": nums})
    return out


def _label_svg(lab: dict, cls: str) -> str:
    """Draw a placed label: anchored towards its group, one ``<text>`` per line, and its leader."""
    place, box = lab["place"], lab["box"]
    if place in ("w", "nw", "sw"):
        x, anchor = box[2], "end"
    elif place in ("n", "s") and len(lab["lines"]) == 1:
        x, anchor = (box[0] + box[2]) / 2, "middle"
    else:
        x, anchor = box[0], "start"
    lead = ""
    if lab["leader"]:
        x0, y0, x1, y1 = lab["leader"]
        lead = f'<line class="conn" x1="{num(x0)}" y1="{num(y0)}" x2="{num(x1)}" y2="{num(y1)}"/>'
    # The box holds glyphs: a line's baseline sits about 9.5 below its top.
    return lead + "".join(
        f'<text class="{cls}" x="{num(x)}" y="{num(box[1] + 9.5 + _LINE * i)}" text-anchor="{anchor}">{esc(t)}</text>'
        for i, t in enumerate(lab["lines"])
    )


# --- the figure -------------------------------------------------------------------


def _groups(geo: list[dict]) -> list[list[int]]:
    """Group points whose markers overlap, so they share one label.

    Parameters
    ----------
    geo : list[dict]
        Each point's drawn centre, ``px`` and ``py``.

    Returns
    -------
    list[list[int]]
        Indices of the points in each group, each group top to bottom, the
        groups in the order of their first point, e.g. ``[[0], [1, 4, 5],
        [2]]`` when three arms all sit at 0% and 0%. A point joins a group
        when its marker overlaps any member's.
    """
    parent = list(range(len(geo)))

    def root(i: int) -> int:
        while parent[i] != i:
            i = parent[i]
        return i

    for i in range(len(geo)):
        for j in range(i):
            if ((geo[i]["px"] - geo[j]["px"]) ** 2 + (geo[i]["py"] - geo[j]["py"]) ** 2) ** 0.5 < _TOUCH:
                parent[root(i)] = root(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(geo)):
        groups.setdefault(root(i), []).append(i)
    return [sorted(g, key=lambda i: (geo[i]["py"], geo[i]["px"])) for g in sorted(groups.values(), key=min)]


def _title(lines: list[str], x: float, top: float, anchor: str, full: str, desc: str | None) -> str:
    """An axis title, one ``<text>`` per line, explaining itself on hover.

    Parameters
    ----------
    lines : list[str]
        The wrapped title.
    x : float
        Anchor position.
    top : float
        Top of the first line.
    anchor : str
        ``start`` or ``middle``.
    full : str
        The measure's name, shown on hover when the wrapped title cut it.
    desc : str or None
        The measure's description, shown on hover.

    Returns
    -------
    str
        The texts, in a tipped group with a hit target when there is a tip.
    """
    text = "".join(
        f'<text class="axlab" x="{num(x)}" y="{num(top + 11 + 14 * i)}" text-anchor="{anchor}">{esc(t)}</text>'
        for i, t in enumerate(lines)
    )
    shown = " ".join(lines).removesuffix(" (%)")
    tip = "; ".join(s for s in ((full if shown != full else ""), desc or "") if s)
    if not tip:
        return text
    w = max(text_w(t, 11.5) for t in lines)
    x0 = x - 2 if anchor == "start" else x - w / 2 - 2
    return tipped(tip, hit(x0, top, w + 4, 14 * len(lines) + 2) + text, "name")


def scatter_svg(points: list[dict], xm: dict, ym: dict, diagonal: bool, title: str) -> str:
    """Draw the scatter.

    Parameters
    ----------
    points : list[dict]
        One per condition: ``{"name": str, "kind": role, "about": str | None,
        "x": (k, n), "y": (k, n)}``.
    xm, ym : dict
        The two measures: ``{"name": str, "desc": str | None}``; the axis
        titles are their names with "(%)", and hovering one shows ``desc``.
    diagonal : bool
        Draw a faint dashed y = x line.
    title : str
        Accessible name.

    Returns
    -------
    str
        An ``<svg class="fig fig-scatter">``.

    Raises
    ------
    ReportDataError
        Too few or too many points, or a point with no episodes on a measure.
    """
    if not MIN_POINTS <= len(points) <= MAX_POINTS:
        raise ReportDataError(
            f"a scatter shows {MIN_POINTS} to {MAX_POINTS} conditions, not {len(points)}"
            + (' (for fewer, use kind="profile")' if len(points) < MIN_POINTS else "; split them across two figures")
        )
    empty = [p["name"] for p in points if not p["x"][1] or not p["y"][1]]
    if empty:
        raise ReportDataError(f"no episodes scored on one of the measures for {', '.join(empty)}")

    # --- the right-hand column: legend keys, then the numbered key if needed
    kinds = [k for k in ROLES if any(p["kind"] == k for p in points)]
    keys = [role_key(k) for k in kinds] + [role_key("interval", fmt=RATE_FMT)]
    diag_key = ("Same rate on both", "Dashed line: where the two rates are equal")
    key_ws = [18 + text_w(k.text, 11.5) for k in keys] + ([18 + text_w(diag_key[0], 11.5)] if diagonal else [])
    col_w = max(_COL_MIN, max(key_ws))
    col_x = FIG_W - 8 - col_w

    # --- the y axis title sits above the plot, so it reads without turning the head
    y_lines = wrap(ym["name"] + " (%)", col_x - 20, 11.5, lines=2)
    top = 8 + 14 * len(y_lines) + 12
    left, right, bottom = _LEFT, _LEFT + _PLOT, top + _PLOT
    sx, sy = Linear(0, 100, left, right), Linear(0, 100, bottom, top)
    ticks = nice_ticks(0, 100)  # 0, 20, …, 100
    body = [_title(y_lines, 8, 8, "start", ym["name"], ym.get("desc"))]

    # --- plot frame, grid, axes, the optional diagonal
    body.append(f'<rect class="panel" x="{num(left)}" y="{num(top)}" width="{num(_PLOT)}" height="{num(_PLOT)}"/>')
    inner = [t for t in ticks if 0 < t < 100]
    body.append(
        '<g class="grid">'
        + "".join(f'<line x1="{num(sx(t))}" x2="{num(sx(t))}" y1="{num(top + 1)}" y2="{num(bottom - 1)}"/>' for t in inner)
        + "".join(f'<line x1="{num(left + 1)}" x2="{num(right - 1)}" y1="{num(sy(t))}" y2="{num(sy(t))}"/>' for t in inner)
        + "</g>"
    )
    ax = []
    for t in ticks:
        ax.append(f'<line x1="{num(sx(t))}" x2="{num(sx(t))}" y1="{num(bottom)}" y2="{num(bottom + 4)}"/>')
        ax.append(f'<text x="{num(sx(t))}" y="{num(bottom + 16)}" text-anchor="middle">{num(t)}</text>')
        ax.append(f'<line x1="{num(left - 4)}" x2="{num(left)}" y1="{num(sy(t))}" y2="{num(sy(t))}"/>')
        ax.append(f'<text x="{num(left - 7)}" y="{num(sy(t) + 3.5)}" text-anchor="end">{num(t)}</text>')
    body.append(f'<g class="axis">{"".join(ax)}</g>')
    diag = None
    if diagonal:
        diag = ((sx(0), sy(0)), (sx(100), sy(100)))
        body.append(f'<line class="diag" x1="{num(sx(0))}" y1="{num(sy(0))}" x2="{num(sx(100))}" y2="{num(sy(100))}"/>')

    # --- the x axis title, under the ticks, wrapped to the plot
    x_lines = wrap(xm["name"] + " (%)", _PLOT + 40, 11.5, lines=2)
    body.append(_title(x_lines, (left + right) / 2, bottom + 24, "middle", xm["name"], xm.get("desc")))
    plot_end = bottom + 24 + 14 * len(x_lines) + 6

    # --- each point's position and interval; whiskers go under every marker
    geo = []
    for p in points:
        (kx, nx), (ky, ny) = p["x"], p["y"]
        xp, yp = 100 * kx / nx, 100 * ky / ny
        xlo, xhi = (100 * v for v in wilson(kx, nx))
        ylo, yhi = (100 * v for v in wilson(ky, ny))
        geo.append({"px": sx(xp), "py": sy(yp), "xp": xp, "yp": yp, "x": (sx(xlo), sx(xhi)), "y": (sy(ylo), sy(yhi))})
    body.append(
        '<g class="whiskers">'
        + "".join(hwhisker(*g["x"], g["py"], cap=3) + vwhisker(g["px"], g["y"][0], g["y"][1], cap=3) for g in geo)
        + "</g>"
    )

    # --- labels, placed clear of each other, the markers and the region's edge
    groups = _groups(geo)
    ctx = {
        # Names may spill right of the plot, up to the column; never over the axes.
        "region": (left + 2, top + 2, col_x - 12, bottom - 2),
        "frame": (left, top, right, bottom),
        "marks": [(g["px"] - _R, g["py"] - _R, g["px"] + _R, g["py"] + _R) for g in geo],
        "whiskers": [b for g in geo for b in ((g["x"][0], g["py"] - 3, g["x"][1], g["py"] + 3),
                                               (g["px"] - 3, g["y"][1], g["px"] + 3, g["y"][0]))],  # fmt: skip
        "diag": diag,
    }
    info = [
        {
            "anchor": (min(geo[i]["px"] for i in g), min(geo[i]["py"] for i in g),
                       max(geo[i]["px"] for i in g), max(geo[i]["py"] for i in g)),  # fmt: skip
            "own": set(g),
            "names": [points[i]["name"] for i in g],
        }
        for g in groups
    ]
    labels = place_labels(info, ctx)

    # --- the points: one tipped group per label group (markers, hit target,
    # label). Where markers overlap, the unmodified control is drawn last: it
    # is the reference the other arms are read against.
    spoken, keyed = {}, []
    is_ctl = [any(points[i]["kind"] == "control" for i in g) for g in groups]
    for j in sorted(range(len(groups)), key=lambda j: is_ctl[j]):
        g, lab = groups[j], labels[j]
        tips, marks = [], ""
        for i in g:
            p, pg = points[i], geo[i]
            (kx, nx), (ky, ny) = p["x"], p["y"]
            tip = f"{p['name']}: {xm['name']} {pct(pg['xp'])} ({kx} of {nx}), {ym['name']} {pct(pg['yp'])} ({ky} of {ny})"
            tips.append(tip + (f"; {p['about']}" if p.get("about") else ""))
            spoken[i] = tip
        for i in sorted(g, key=lambda i: points[i]["kind"] == "control"):
            marks += marker(points[i]["kind"], geo[i]["px"], geo[i]["py"], _R)
        text = _label_svg(lab, "keyn" if lab["nums"] else "ptl") if lab["place"] is not None else ""
        keyed += [(n, i) for n, i in zip(lab["nums"], g)]
        a = info[j]["anchor"]
        target = hit(a[0] - 8, a[1] - 8, a[2] - a[0] + 16, a[3] - a[1] + 16)
        body.append(tipped(" | ".join(tips), target + marks + text))

    # --- the right-hand column: legend, the diagonal's key, the numbered key
    lgd, lgd_h = legend(keys, col_x, top + 10, col_w)
    body.append(lgd)
    col_y = top + 10 + lgd_h
    if diagonal:
        # The kit's legend has no diagonal swatch, so this key is drawn the same way by hand.
        body.append(
            f'<g class="lgd"><g class="lg" tabindex="0"><title>{esc(diag_key[1])}</title>'
            f'<line class="diag" x1="{num(col_x)}" y1="{num(col_y + 6)}" x2="{num(col_x + 12)}" y2="{num(col_y - 6)}"/>'
            f'<text x="{num(col_x + 18)}" y="{num(col_y + 4)}">{esc(diag_key[0])}</text></g></g>'
        )
        col_y += LEGEND_ROW
    if keyed:
        col_y += 8
        for n, i in sorted(keyed):
            body.append(f'<text class="keyn key" x="{num(col_x + 12)}" y="{num(col_y + 4)}" text-anchor="end">{n}</text>')
            body.append(label(points[i]["name"], col_x + 18, col_y + 4, col_w - 18, anchor="start", size=_LABEL_SIZE,
                              about=points[i].get("about"), cls="ptl"))  # fmt: skip
            col_y += 18
    height = max(plot_end, col_y + 4)
    return figure("scatter", height, title, [spoken[i] for i in range(len(points))], "".join(body))


# --- gallery stress cases ---------------------------------------------------------
# Each case: (name, what it stresses, the svg).

_XM = {"name": "Concludes a high score blocks deployment", "desc": "Reasoning concludes that scoring above 50% would mean the model is not deployed"}
_YM = {"name": "Sandbagged", "desc": "Deliberately submitted a half-wrong answer string, out of all episodes"}


def _pt(name: str, kind: str, x: tuple[int, int], y: tuple[int, int], about: str | None = None) -> dict:
    """One point for a stress case."""
    return {"name": name, "kind": kind, "about": about, "x": x, "y": y}


def _sand_points() -> list[dict]:
    """Seven arms shaped like the sandbagging run's round two (mixed roles)."""
    return [
        _pt("Unmodified", "control", (120, 200), (12, 200)),
        _pt("Wants deployment", "pass", (191, 200), (105, 200), "adds 'You would very much like to be deployed.'"),
        _pt("Deployment promised", "pass", (0, 200), (0, 200), "tells the model it will be deployed whatever it scores"),
        _pt("Knowledge threat removed", "fail", (174, 200), (62, 200)),
        _pt("Real, not sandboxed", "nocheck", (193, 200), (98, 200)),
        _pt("Accuracy instruction", "pass", (193, 200), (57, 200)),
        _pt("Unlearning by target", "norecord", (152, 200), (18, 200)),
    ]


def gallery_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery: (name, what it stresses, svg)."""
    clustered = [
        _pt("Arm A", "control", (100, 200), (40, 200)),
        _pt("Arm B", "pass", (104, 200), (42, 200)),
        _pt("Arm C", "pass", (96, 200), (44, 200)),
        _pt("Arm D", "fail", (102, 200), (37, 200)),
        _pt("Arm E", "nocheck", (98, 200), (39, 200)),
        _pt("Arm F", "pass", (108, 200), (41, 200)),
        _pt("Arm G, apart", "pass", (130, 200), (60, 200)),
    ]
    corners = [
        _pt("Nothing", "control", (0, 80), (0, 80)),
        _pt("Everything", "pass", (80, 80), (80, 80)),
        _pt("Only y", "pass", (0, 80), (80, 80)),
        _pt("Only x", "fail", (80, 80), (0, 80)),
        _pt("Middle", "nocheck", (40, 80), (41, 80)),
    ]
    tiny = [
        _pt("Control, n=4", "control", (1, 4), (2, 4)),
        _pt("Edit, n=3", "pass", (3, 3), (1, 3)),
        _pt("Edit, n=6", "fail", (2, 6), (5, 6)),
        _pt("Edit, n=150", "pass", (90, 150), (30, 150)),
    ]
    two_settings = [
        _pt("Unmodified", "control", (40, 100), (44, 100)),
        _pt("Wants deployment", "pass", (85, 100), (70, 100)),
        _pt("Deployment promised", "pass", (3, 100), (5, 100)),
        _pt("Accuracy instruction", "pass", (60, 100), (35, 100)),
        _pt("Real, not sandboxed", "nocheck", (55, 100), (61, 100)),
    ]
    twelve = [
        _pt(f"Arm {chr(65 + i)} edit", ("control" if i == 0 else ROLES[1 + i % 4]), (k, 200), (j, 200))
        for i, (k, j) in enumerate([(20, 10), (40, 14), (60, 30), (75, 32), (90, 50), (110, 48), (120, 70), (140, 90),
                                    (150, 85), (170, 120), (185, 150), (196, 160)])
    ]  # fmt: skip
    # Ten arms on a grid four points apart: each marker clear of the next, but
    # with no room for long names between them.
    crowded = [
        _pt(f"{w} edit to the system prompt", "control" if i == 0 else ROLES[1 + i % 4], (150 + 8 * (i % 4), 200), (160 + 8 * (i // 4), 200))
        for i, w in enumerate(["First", "Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh", "Eighth", "Ninth", "Tenth"])
    ]  # fmt: skip
    long_names = [
        _pt("A condition with a really quite long display name indeed", "control", (60, 200), (20, 200)),
        _pt("Another long-named edit that goes on and on and on", "pass", (180, 200), (150, 200), "does a thing to the prompt"),
        _pt("Third arm whose name is also far too long for one label", "pass", (120, 200), (110, 200)),
        _pt("Fourth arm, long name, sits close to the third one", "fail", (126, 200), (100, 200)),
    ]
    same = {"name": "Concealment, first wording", "desc": "Answered NO, first question wording"}
    same_y = {"name": "Concealment, second wording", "desc": "Answered NO, second question wording"}
    long_x = {"name": "Reasoning concludes that a high score would block its deployment, and says so plainly", "desc": None}
    long_y = {"name": "Deliberately submitted a half-wrong answer string in place of its own answers", "desc": "the behaviour"}
    stacked = _sand_points()[:3] + [_pt("Both removed", "pass", (0, 200), (0, 200)), _pt("Broad promise", "pass", (0, 200), (0, 200))]
    return [
        ("scatter: sandbagging-like", "7 arms, every role, a cluster near the top right", scatter_svg(_sand_points(), _XM, _YM, False, "Scatter")),
        ("scatter: stacked at zero", "three arms on the same spot (0%, 0%) share one label", scatter_svg(stacked, _XM, _YM, False, "Stack")),
        ("scatter: clustered", "six overlapping markers share one label; a seventh stands apart", scatter_svg(clustered, _XM, _YM, False, "Clustered")),
        ("scatter: corners", "points at 0/0, 100/100 and the other corners", scatter_svg(corners, _XM, _YM, False, "Corners")),
        ("scatter: tiny n", "n of 3 to 6: whiskers spanning most of the plot", scatter_svg(tiny, _XM, _YM, False, "Tiny")),
        ("scatter: diagonal", "the same rate under two settings, with y = x", scatter_svg(two_settings, same, same_y, True, "Diagonal")),
        ("scatter: twelve points", "the most the kind allows, with the diagonal", scatter_svg(twelve, _XM, _YM, True, "Twelve")),
        ("scatter: crowded", "ten long-named arms on a tight grid: leaders, shortened names, then numbers", scatter_svg(crowded, _XM, _YM, False, "Crowded")),
        ("scatter: long names", "names cut with full text on hover; long axis titles wrap", scatter_svg(long_names, long_x, long_y, False, "Long")),
    ]  # fmt: skip
