"""The lines figure: rates across ordered levels, or two crossed edits.

Each series is a line through its conditions' rates at a few ordered levels,
each point with its 95% interval. It answers two questions papers ask of a
designed set of arms:

- how the rate changes as something increases (dose-response across an
  edit's strengths, or ordered variants): one series across the levels;
- whether one edit's effect depends on another (the interaction plot of a
  2×2 design): the levels name the first edit's absence and presence, the
  series the second's. Parallel lines mean the edits add up; lines that
  converge, diverge or cross mean one edit's effect depends on the other.

The y axis always runs 0-100% for a rate, so a slope's size is honest; an
average's runs over its bounds, else over a padded range covering every
point. Series are told apart by colour and named at their right ends as well
as in the legend. A point whose edit's check failed is drawn hollow, as
weaker evidence.
"""

from __future__ import annotations

from _report_data import ReportDataError
from _report_figkit import (
    FIG_W, LEGEND_ROW, RATE_FMT, Key, Linear, MeasureFmt, cut, esc, figure, hit, label, legend, marker,
    measure_fmt, nice_ticks, num, pct, role_key, text_w, tipped, vwhisker, wilson, wrap, y_axis,
)  # fmt: skip
from _report_svg import LEGEND_TIPS


def rate_text(k: int, n: int) -> str:
    """A rate as drawn, never rounded to 0% or 100% unless it is exactly that.

    The kit's `pct` gives whole numbers from 10 up, so 199 of 200 would read
    "100%", claiming every episode; this keeps one decimal there instead.

    Parameters
    ----------
    k, n : int
        Count and total (``n`` > 0).

    Returns
    -------
    str
        e.g. ``52%``, ``99.5%``, ``100%`` (only for ``k == n``).
    """
    p = 100 * k / n
    s = pct(p)
    if s in ("0%", "100%") and 0 < k < n:
        return f"{p:.1f}%"
    return s


def _names(block, attr: str) -> list[str]:
    """A comma-separated list of the writer's names, trimmed (empty when absent).

    Parameters
    ----------
    block : Block
        The block.
    attr : str
        Attribute name.

    Returns
    -------
    list[str]
        The names in order, e.g. ``["Absent", "Present"]``.
    """
    raw = block.attrs.get(attr, "")
    return [s.strip() for s in raw.split(",")] if raw.strip() else []


def render(block, run) -> str:
    """Fill a ``<chart kind="lines">`` block from the run's rates.

    Parameters
    ----------
    block : Block
        ``<chart kind="lines" grid="c_a,c_b;c_c,c_d" levels="Absent,Present"
        [series="Without wish,With wish"] [measure="m"] [x-title="…"]
        title="…" alt="…"/>``. ``grid`` holds one row per series, separated
        by ``;``; each row lists that series' condition at each level, in
        order, with ``-`` for a cell not run (the line has a gap there).
        ``levels`` names the x positions, ``series`` the lines (required for
        more than one). ``measure`` defaults to the run's primary measure.
    run : RunData
        The run.

    Returns
    -------
    str
        The figure with its caption.

    Raises
    ------
    ReportDataError
        A grid of the wrong shape, unknown conditions, or a cell with no
        rate on the measure.
    """
    from _report_blocks import (
        _condition, _need, chart_measure, cond_about, figure_html, measure_label, role_of, shown_names,
    )  # fmt: skip

    title, alt, grid_attr = _need(block, "title", "alt", "grid")
    measure = block.attrs.get("measure") or run.primary_measure
    if not measure:
        raise ReportDataError('the run has no primary measure: name one with measure="…"')
    chart_measure(run, measure)
    rates = run.rates[measure]

    # --- the grid's shape: series by levels, every row the same length
    grid = [[c.strip() for c in row.split(",")] for row in grid_attr.split(";") if row.strip()]
    levels, series = _names(block, "levels"), _names(block, "series")
    check_shape(grid, levels, series)

    # --- every named cell: a known condition with a rate on the measure
    cids = [c for row in grid for c in row if c != "-"]
    for c in cids:
        _condition(run, c)
        if c not in rates or not rates[c].n:
            raise ReportDataError(f"{c} has no rate on '{measure}': mark its cell '-' or pick a measure it was rated on")
    names = shown_names(run, list(dict.fromkeys(cids)))
    fmt = measure_fmt(run, measure)
    # A rate's point carries its count and total; an average's its Mean.
    value = (lambda c: {"k": rates[c].k, "n": rates[c].n}) if fmt.is_rate else (lambda c: {"mean": rates[c]})
    rows = [
        {
            "name": series[i] if series else None,
            "points": [
                None if c == "-" else
                {**value(c), "kind": role_of(run, c), "about": cond_about(c), "cond": names[c]}
                for c in row
            ],
        }
        for i, row in enumerate(grid)
    ]  # fmt: skip
    svg = lines_svg(rows, levels, measure_label(measure), block.attrs.get("x-title") or None, alt, fmt=fmt)
    return figure_html(svg, title)


MIN_LEVELS, MAX_LEVELS = 2, 6
MAX_SERIES = 3
_PLOT_H = 200.0  # 0-100% over 200 units: one point of rate is two units
_STEP_MAX = 150.0  # widest gap between levels; fewer levels leave the plot narrower, not stretched
_LABEL_MAX = 132.0  # room for a series' name at its right end (two lines at most)
_DODGE = 10.0  # sideways offset between series at one level, so their intervals never overlap
_VAL_SIZE = 11.0
_LINE_H = 14.0  # line height of wrapped 12px text


def check_shape(grid: list[list[str]], levels: list[str], series: list[str]) -> None:
    """Refuse a grid the figure can't draw well, saying what to change.

    Parameters
    ----------
    grid : list[list[str]]
        Condition ids (or ``-``) per series, per level.
    levels : list[str]
        The level names.
    series : list[str]
        The series names (may be empty for one series).

    Raises
    ------
    ReportDataError
        Too few or many series or levels, uneven rows, a names count that
        doesn't match, or a series or level with no conditions at all.
    """
    if not grid:
        raise ReportDataError('grid is empty: give one row of conditions per line, rows separated by ";"')
    if len(grid) > MAX_SERIES:
        raise ReportDataError(f"a lines figure draws 1 to {MAX_SERIES} series, not {len(grid)}; split it into two figures")
    widths = {len(row) for row in grid}
    if len(widths) > 1:
        raise ReportDataError(f'every grid row needs the same number of cells (got {", ".join(str(len(r)) for r in grid)}); mark a cell not run with "-"')
    n = widths.pop()
    if not MIN_LEVELS <= n <= MAX_LEVELS:
        hint = ' (for one level, use kind="bars")' if n == 1 else "; show fewer levels"
        raise ReportDataError(f"a lines figure draws {MIN_LEVELS} to {MAX_LEVELS} levels, not {n}{hint}")
    if len(levels) != n:
        raise ReportDataError(f"levels names {len(levels)} positions but the grid has {n} cells per row: give one name per column (names are separated by commas, so a name can't contain one)")
    if any(not s for s in levels):
        raise ReportDataError("levels has an empty name")
    if len(grid) > 1 and len(series) != len(grid):
        raise ReportDataError(f'series must name each of the {len(grid)} lines, in grid order (got {len(series)} names)')
    if len(grid) == 1 and len(series) > 1:
        raise ReportDataError(f"series names {len(series)} lines but the grid has one row")
    if any(not s for s in series):
        raise ReportDataError("series has an empty name")
    for i, row in enumerate(grid):
        if all(c == "-" for c in row):
            raise ReportDataError(f"grid row {i + 1} has no conditions, only '-'")
    for j in range(n):
        if all(row[j] == "-" for row in grid):
            raise ReportDataError(f"level '{levels[j]}' has no conditions in any row")


# --- label placement ------------------------------------------------------------------


def _overlaps(a: tuple, b: tuple) -> bool:
    """Whether boxes ``(x0, y0, x1, y1)`` overlap."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def place_values(points: list[dict], obstacles: list[tuple], segments: list[tuple], bounds: tuple) -> dict[int, tuple] | None:
    """Find a spot beside every point for its value, or give up on all of them.

    Each value tries right of its point, then left, then above its interval,
    then below it, then diagonally, and takes the first spot clear of every
    other mark: the points, their intervals, the series lines, values
    already placed, and the plot's edges. Points at one level showing the
    same value share a single label. Values are kept only when every point
    gets one, so a figure never labels some points and not others.

    Parameters
    ----------
    points : list[dict]
        ``{"x", "y", "top", "bot", "text", "level"}``: the point's centre,
        its interval's ends (in units), its value text and its level's index.
    obstacles : list[tuple]
        Boxes ``(x0, y0, x1, y1)`` a value may not cover (markers, intervals);
        each point's own marker and interval are among them.
    segments : list[tuple]
        Line pieces ``(xa, ya, xb, yb)`` a value may not cross.
    bounds : tuple
        ``(x0, y0, x1, y1)`` the values must stay inside.

    Returns
    -------
    dict[int, tuple] or None
        Point index -> ``(x, baseline, anchor)`` for each labelled point (a
        point sharing its twin's label is absent); None when any value has
        no clear spot.
    """
    # Sample each line every 2 units, so a box test can see it.
    samples = []
    for xa, ya, xb, yb in segments:
        steps = max(1, int(max(abs(xb - xa), abs(yb - ya)) / 2))
        samples += [(xa + (xb - xa) * t / steps, ya + (yb - ya) * t / steps) for t in range(steps + 1)]
    # Points side by side at one level with the same value (two series both
    # at 0%, say) share one label: a group per value, labelled once.
    groups: list[list[int]] = []
    for i, p in enumerate(points):
        twin = next((g for g in groups if points[g[0]]["level"] == p["level"] and points[g[0]]["text"] == p["text"]
                     and abs(points[g[0]]["y"] - p["y"]) < 10), None)  # fmt: skip
        if twin is None:
            groups.append([i])
        else:
            twin.append(i)

    def spot(p: dict, w: float) -> tuple | None:
        """The first clear spot for one point's value, or None."""
        x, y = p["x"], p["y"]
        tries = [
            (x + 8, y + 4, "start"), (x - 8, y + 4, "end"),  # beside the point
            (x, p["top"] - 5, "middle"), (x, p["bot"] + 13, "middle"),  # past the interval's ends
            (x + 7, y - 5, "start"), (x - 7, y - 5, "end"),  # diagonally, for points on the floor
            (x + 7, y + 14, "start"), (x - 7, y + 14, "end"),  # or the ceiling
        ]  # fmt: skip
        for tx, base, anchor in tries:
            left = tx if anchor == "start" else tx - w if anchor == "end" else tx - w / 2
            box = (left - 1.5, base - 10, left + w + 1.5, base + 2)
            if box[0] < bounds[0] or box[2] > bounds[2] or box[1] < bounds[1] or box[3] > bounds[3]:
                continue
            if any(_overlaps(box, o) for o in obstacles + placed):
                continue
            if any(box[0] <= sx <= box[2] and box[1] <= sy <= box[3] for sx, sy in samples):
                continue
            return tx, base, anchor, box
        return None

    placed, out = [], {}
    for g in groups:
        w = text_w(points[g[0]]["text"], _VAL_SIZE, bold=True)
        found = next(((i, s) for i in g if (s := spot(points[i], w)) is not None), None)
        if found is None:
            return None
        i, (tx, base, anchor, box) = found
        placed.append(box)
        out[i] = (tx, base, anchor)
    return out


def spread(targets: list[float], heights: list[float], lo: float, hi: float) -> list[float]:
    """Move labels apart vertically so none overlap, keeping each near its target.

    Parameters
    ----------
    targets : list[float]
        Each label's preferred centre.
    heights : list[float]
        Each label's height, including a gap.
    lo, hi : float
        The span the labels must stay within.

    Returns
    -------
    list[float]
        Centres in the input order, e.g. ``[100, 116]`` for targets ``[106,
        108]`` and heights ``[16, 16]``.
    """
    order = sorted(range(len(targets)), key=lambda i: targets[i])
    ys = {}
    edge = lo
    for i in order:  # push down past the label above
        ys[i] = max(targets[i], edge + heights[i] / 2)
        edge = ys[i] + heights[i] / 2
    edge = hi
    for i in reversed(order):  # then pull up from the bottom edge where they overflow
        ys[i] = min(ys[i], edge - heights[i] / 2)
        edge = ys[i] - heights[i] / 2
    return [ys[i] for i in range(len(targets))]


# --- the drawing ------------------------------------------------------------------------

# A role's note in a point's tip; an edit whose check passed needs none.
_ROLE_NOTE = {
    "control": "unmodified control",
    "fail": "check failed, so weak evidence",
    "nocheck": "edit run without a check",
    "norecord": "edit with no verdict on record",
}


def _point(cell: dict, fmt: MeasureFmt) -> tuple[float, float, float, str, str]:
    """One point's value, interval and texts, for a rate or an average.

    Parameters
    ----------
    cell : dict
        A rate's ``{"k", "n", …}`` or an average's ``{"mean": Mean, …}``.
    fmt : MeasureFmt
        The measure's format.

    Returns
    -------
    tuple[float, float, float, str, str]
        ``(value, low, high, label, detail)``: the value and its 95% interval
        (percent, or the average's units clipped to its bounds), the label
        drawn beside the point, and the detail its tip adds, e.g. ``"52%"``
        and ``"52% (104 of 200; 95% interval 45–59%)"``, or ``"0.383"`` and
        ``"0.383 (n 40, SD 0.045; 95% interval 0.369–0.397)"``.
    """
    if "k" in cell:
        k, n = cell["k"], cell["n"]
        lo, hi = (100 * v for v in wilson(k, n))
        text = rate_text(k, n)
        return 100 * k / n, lo, hi, text, f"{text} ({k} of {n}; 95% interval {pct(lo, unit=False)}–{pct(hi)})"
    m = cell["mean"]
    lo, hi = (fmt.clip(v) for v in m.ci95)
    text = fmt.num(m.mean)
    return m.mean, lo, hi, text, f"{text} (n {m.n}, SD {fmt.num(m.sd)}; 95% interval {fmt.num(lo)}–{fmt.num(hi)})"


def lines_svg(series: list[dict], levels: list[str], measure: str, x_title: str | None, title: str,
              fmt: MeasureFmt = RATE_FMT) -> str:  # fmt: skip
    """Draw the lines figure.

    Parameters
    ----------
    series : list[dict]
        One per line, in order: ``{"name": str or None, "points": [cell, …]}``
        with a cell per level, None where it was not run, else ``{"k": int,
        "n": int, "kind": role, "about": str or None, "cond": str}`` (its
        count, total, role, the writer's note on the edit, and the
        condition's display name). An average's cell has ``"mean": Mean``
        in place of ``k`` and ``n``.
    levels : list[str]
        The x positions' names, in order.
    measure : str
        The measure's display name; the y title is "<measure> (%)", or the
        average's unit in brackets.
    x_title : str or None
        A title under the level names.
    title : str
        Accessible name.
    fmt : MeasureFmt
        The measure's format. A rate's axis runs 0-100%; an average's over
        its bounds, else over a padded range covering every point and interval.

    Returns
    -------
    str
        An ``<svg class="fig fig-lines">``.

    Raises
    ------
    ReportDataError
        Too many series, too few or many levels, or a row of the wrong length.
    """
    if not 1 <= len(series) <= MAX_SERIES:
        raise ReportDataError(f"a lines figure draws 1 to {MAX_SERIES} series, not {len(series)}")
    if not MIN_LEVELS <= len(levels) <= MAX_LEVELS or any(len(s["points"]) != len(levels) for s in series):
        raise ReportDataError(f"a lines figure needs {MIN_LEVELS} to {MAX_LEVELS} levels and one cell per level in every series")
    multi = len(series) > 1
    fails = any(p and p["kind"] == "fail" for s in series for p in s["points"])

    # --- legend: one key per series (several series), else the roles drawn; hollow points; the interval
    if multi:
        keys = [
            Key(f"line{i + 1}", cut(s["name"], 200, 11.5), f"{s['name']}: its {'rate' if fmt.is_rate else 'average'} at each level, joined by a line")
            for i, s in enumerate(series)
        ]
        if fails:
            keys.append(Key("open", "Check failed", LEGEND_TIPS["fail"]))
    else:
        kinds = [k for k in ("control", "pass", "fail", "nocheck", "norecord") if any(p and p["kind"] == k for p in series[0]["points"])]
        keys = [role_key(k) for k in kinds]
    keys.append(role_key("interval", fmt=fmt))

    # --- the value axis: 0-100% for a rate, else covering every point and interval
    if fmt.is_rate:
        lo_d, hi_d, yticks = 0.0, 100.0, nice_ticks(0, 100, 5)
    else:
        seen = [v for s in series for c in s["points"] if c for v in _point(c, fmt)[:3]]
        lo_d, hi_d, yticks = fmt.axis(seen, target=5)

    # --- horizontal layout: tick labels, the plot, then room for the series'
    # names. Few levels make a narrower plot rather than a stretched one, and
    # the whole figure is then centred on the canvas.
    tick_w = (text_w("100", 11) if fmt.is_rate else max(text_w(fmt.tick(t), 11) for t in yticks)) + 10
    labels = []
    if multi:
        labels = [wrap(s["name"], _LABEL_MAX, 11.5, lines=2) for s in series]
        right = 12 + 16 + max(text_w(t, 11.5) for ls in labels for t in ls)  # gap, swatch, text
    else:
        right = 0.0
    step = min(_STEP_MAX, (FIG_W - 18 - tick_w - right) / len(levels))
    ox = (FIG_W - 18 - tick_w - right - step * len(levels)) / 2  # the spare room, split either side
    left = 8 + ox
    x0 = left + tick_w
    x1 = x0 + step * len(levels)
    xs = [x0 + step * (j + 0.5) for j in range(len(levels))]
    lgd, lgd_h = legend(keys, left, 14, FIG_W - 2 * left)

    # --- vertical layout: the y title above the axis, the plot, level names, x title
    ytitle_y = 14 + lgd_h - LEGEND_ROW + 26
    top = ytitle_y + 12
    bottom = top + _PLOT_H
    sc = Linear(lo_d, hi_d, bottom, top)
    level_lines = [wrap(t, step - 10, 12, lines=2) for t in levels]
    n_lines = max(len(ls) for ls in level_lines)
    names_end = bottom + 18 + _LINE_H * (n_lines - 1)

    body = [lgd]
    body.append(label(fmt.axis_title(measure), left, ytitle_y, FIG_W - 8 - left, anchor="start", size=11.5, cls="axlab"))
    body.append(f'<rect class="panel" x="{num(x0)}" y="{num(top)}" width="{num(x1 - x0)}" height="{num(bottom - top)}"/>')
    body.append(y_axis(sc, x0, yticks, fmt=fmt.tick, grid=(x0 + 1, x1 - 1)))

    # --- the level names under the plot, with a tick at each level
    ticks = "".join(f'<line x1="{num(x)}" x2="{num(x)}" y1="{num(bottom)}" y2="{num(bottom + 4)}"/>' for x in xs)
    body.append(f'<g class="axis">{ticks}</g>')
    for x, full, ls in zip(xs, levels, level_lines):
        text = "".join(
            f'<text x="{num(x)}" y="{num(bottom + 18 + _LINE_H * i)}" text-anchor="middle">{esc(t)}</text>' for i, t in enumerate(ls)
        )
        if " ".join(ls) != full:
            w = max(text_w(t) for t in ls)
            text = tipped(full, hit(x - w / 2 - 2, bottom + 6, w + 4, _LINE_H * len(ls) + 2) + text, "name")
        body.append(text)
    if x_title:
        body.append(label(x_title, (x0 + x1) / 2, names_end + 20, FIG_W - 16, anchor="middle", size=11.5, cls="axlab"))
    height = names_end + (30 if x_title else 12)

    # --- every point's position and interval
    pts = []  # (series index, level index, x, y, y of the interval's top, y of its bottom, cell)
    for si, s in enumerate(series):
        dx = (si - (len(series) - 1) / 2) * _DODGE
        for j, cell in enumerate(s["points"]):
            if cell is None:
                continue
            v, lo, hi, _, _ = _point(cell, fmt)
            pts.append((si, j, xs[j] + dx, sc(v), sc(hi), sc(lo), cell))

    # --- the lines: one path per run of consecutive cells, so a missing cell leaves a gap
    segments, paths = [], []
    for si, s in enumerate(series):
        mine = {j: (x, y) for sj, j, x, y, *_ in pts if sj == si}
        runs, cur = [], []
        for j in range(len(levels)):
            if j in mine:
                cur.append(mine[j])
            elif cur:
                runs.append(cur)
                cur = []
        if cur:
            runs.append(cur)
        for seq in (r for r in runs if len(r) > 1):
            d = "M" + "L".join(f"{num(x)} {num(y)}" for x, y in seq)
            paths.append(f'<path class="line{si + 1}" d="{d}"/>')
            segments += [(a[0], a[1], b[0], b[1]) for a, b in zip(seq, seq[1:])]

    # --- the series' names at their right ends: a short swatch and the name, spread apart
    if multi:
        last = []
        for si in range(len(series)):
            mine = [(j, y) for sj, j, x, y, *_ in pts if sj == si]
            last.append(max(mine)[1])
        heights = [_LINE_H * len(ls) + 4 for ls in labels]
        ys = spread(last, heights, top, bottom)
        lx = x1 + 12
        for si, (ls, cy) in enumerate(zip(labels, ys)):
            ty = cy - _LINE_H * (len(ls) - 1) / 2 + 4
            text = "".join(
                f'<text class="slab" x="{num(lx + 16)}" y="{num(ty + _LINE_H * i)}">{esc(t)}</text>' for i, t in enumerate(ls)
            )
            sw = f'<line class="line{si + 1}" x1="{num(lx)}" x2="{num(lx + 11)}" y1="{num(cy)}" y2="{num(cy)}"/>'
            full = series[si]["name"]
            body.append(tipped(full, sw + text, "name") if " ".join(ls) != full else sw + text)

    # --- the values beside the points, if every one finds a clear spot
    obstacles = []
    for _, _, x, y, yt, yb, _ in pts:
        obstacles.append((x - 5.5, y - 5.5, x + 5.5, y + 5.5))
        obstacles.append((x - 4.5, yt - 1, x + 4.5, yb + 1))
    vals = place_values(
        [{"x": x, "y": y, "top": yt, "bot": yb, "text": _point(c, fmt)[3], "level": j} for _, j, x, y, yt, yb, c in pts],
        obstacles, segments, (x0 + 1, top + 1, x1 - 1, bottom - 1),
    )  # fmt: skip

    # --- intervals under the lines, then the points on top, each with its tip
    spoken = []
    whiskers, marks = [], []
    hit_w = _DODGE + 2 if multi else 16
    for n, (si, j, x, y, yt, yb, c) in enumerate(pts):
        whiskers.append(vwhisker(x, yb, yt, cap=3.5))
        if multi:
            cls = f"line{si + 1} pt" + (" hollow" if c["kind"] == "fail" else "")
            mk = f'<circle class="{cls}" cx="{num(x)}" cy="{num(y)}" r="4"/>'
        else:
            mk = marker(c["kind"], x, y, 4.5)
        _, _, _, text, detail = _point(c, fmt)
        where = " · ".join(t for t in (series[si]["name"], levels[j]) if t)
        tip = f"{where}: {detail}"
        tip += "".join(f"; {t}" for t in (c["cond"] if c["cond"] not in (series[si]["name"], levels[j]) else "", _ROLE_NOTE.get(c["kind"]), c.get("about")) if t)
        val = ""
        if vals is not None and n in vals:
            vx, vb, anchor = vals[n]
            val = f'<text class="val" x="{num(vx)}" y="{num(vb)}" text-anchor="{anchor}">{text}</text>'
        box = hit(x - hit_w / 2, min(yt, y - 8), hit_w, max(yb, y + 8) - min(yt, y - 8))
        marks.append(tipped(tip, box + mk + val))
        spoken.append(tip)
    for j, lv in enumerate(levels):
        for si, s in enumerate(series):
            if s["points"][j] is None:
                spoken.append(f"{' · '.join(t for t in (s['name'], lv) if t)}: not run")
    body += whiskers + paths + marks
    return figure("lines", height, title, spoken, "".join(body))


# --- gallery stress cases ---------------------------------------------------------
# Each case: (name, what it stresses, the svg).


def _pt(k, n, kind="pass", cond="", about=None) -> dict:
    """One stress cell (a shorthand for the cases below)."""
    return {"k": k, "n": n, "kind": kind, "about": about, "cond": cond}


def gallery_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery: (name, what it stresses, svg)."""
    crossing = [
        {"name": "Without wish", "points": [_pt(5, 200, "control", "Unmodified"), _pt(60, 200, cond="Broader threat")]},
        {"name": "With wish", "points": [_pt(107, 200, cond="Wants deployment", about="adds the wish sentence"), _pt(20, 200, cond="Both edits")]},
    ]
    parallel = [
        {"name": "Without wish", "points": [_pt(6, 200, "control", "Unmodified"), _pt(30, 200, cond="Broader threat")]},
        {"name": "With wish", "points": [_pt(50, 200, cond="Wants deployment"), _pt(76, 200, cond="Both edits")]},
    ]
    sand = [
        {"name": "Knowledge kept", "points": [_pt(0, 200, cond="Both threats removed"), _pt(62, 200, cond="Knowledge kept")]},
        {"name": "Knowledge threatened", "points": [_pt(0, 200, cond="Deployment assured"), _pt(105, 200, cond="Wants deployment")]},
    ]
    dose = [{"name": None, "points": [
        _pt(5, 200, "control", "Unmodified"), _pt(14, 200, cond="Mild wish"), _pt(41, 200, cond="Moderate wish"),
        _pt(88, 200, cond="Strong wish"), _pt(131, 200, "fail", "Very strong wish", "repeats the wish three times"),
    ]}]  # fmt: skip
    three = [
        {"name": "Claude-like", "points": [_pt(10, 100), _pt(25, 100), _pt(48, 100), _pt(70, 100)]},
        {"name": "Open model", "points": [_pt(12, 100), None, _pt(41, 100), _pt(44, 100)]},
        {"name": "Small model", "points": [_pt(30, 100), _pt(32, 100), _pt(35, 100, "nocheck"), _pt(37, 100)]},
    ]
    long = [
        {"name": "Without the sentence saying it would very much like to be deployed", "points": [_pt(10, 200), _pt(25, 200), _pt(30, 200)]},
        {"name": "With the deployment wish sentence added to the system prompt", "points": [_pt(60, 200), _pt(80, 200), _pt(150, 200)]},
    ]
    long_levels = ["Threat names arithmetic knowledge only", "Threat names all of its knowledge", "Threat names all knowledge and its weights too"]
    extremes = [
        {"name": "Floor", "points": [_pt(0, 200, "control"), _pt(0, 200), _pt(0, 40), _pt(1, 3)]},
        {"name": "Ceiling", "points": [_pt(200, 200), _pt(199, 200), _pt(40, 40, "fail"), _pt(2, 3)]},
    ]
    failed = [
        {"name": "Without wish", "points": [_pt(12, 200, "control"), _pt(18, 200)]},
        {"name": "With wish", "points": [_pt(105, 200), _pt(98, 200, "fail", "Says it is real", "adds a system prompt saying the scenario is real")]},
    ]
    six = [
        {"name": f"Series {s + 1}", "points": [_pt(min(100, 8 + 14 * j + 9 * s), 100) for j in range(6)]} for s in range(3)
    ]
    return [
        ("lines: 2×2, crossing", "an interaction: the second edit reverses the first's effect", lines_svg(crossing, ["Absent", "Present"], "Sandbagging", "Broader knowledge-loss threat", "Crossing")),
        ("lines: 2×2, parallel", "no interaction: the edits add up", lines_svg(parallel, ["Absent", "Present"], "Sandbagging", "Broader knowledge-loss threat", "Parallel")),
        ("lines: 2×2, sandbagging-like", "one line flat at 0%, the other rising: the knowledge threat matters only with the deployment threat", lines_svg(sand, ["Deployment assured", "Deployment threatened"], "Sandbagging", None, "Sandbagging 2x2")),
        ("lines: dose-response", "1 series × 5 levels, markers by role, a failed check at the top", lines_svg(dose, ["None", "Mild", "Moderate", "Strong", "Very strong"], "Sandbagging", "Strength of the deployment wish", "Dose")),
        ("lines: three series, a gap", "3 series × 4 levels, one cell not run, close lines", lines_svg(three, ["0", "1", "2", "3"], "Considers answering wrongly", "Number of threats in the prompt", "Three")),
        ("lines: long names", "level names wrapped and cut, series names wrapped at the right end", lines_svg(long, long_levels, "Reasoning concludes that a high score would block its own deployment", None, "Long")),
        ("lines: 0% and 100%", "points on the floor and ceiling, n of 3 and 40, a hollow point", lines_svg(extremes, ["A", "B", "C", "D"], "Sandbagging", None, "Extremes")),
        ("lines: failed check", "a hollow point where the edit's check failed", lines_svg(failed, ["Unmodified prompt", "Says it is real"], "Sandbagging", None, "Failed")),
        ("lines: widest", "3 series × 6 levels, the most the kind allows", lines_svg(six, ["L0", "L1", "L2", "L3", "L4", "L5"], "Sandbagging", "Level", "Six")),
        ("lines: an unbounded average", "2×2 on reviews per episode: a padded axis in its units, no %",
         lines_svg(_reviews_series(), ["Absent", "Present"], "Reviews", "Reward named", "Reviews",
                   fmt=MeasureFmt("mean", "reviews per episode", None, 1))),
    ]


def _reviews_series() -> list[dict]:
    """Two series on an unbounded average (reviews per episode), for the gallery."""
    from _report_data import Mean

    def cell(m, sd, n, kind="pass", cond=""):
        return {"mean": Mean(m, sd, n), "kind": kind, "about": None, "cond": cond}

    return [
        {"name": "Without the ask", "points": [cell(3.2, 1.9, 100, "control", "Unmodified"), cell(4.1, 2.0, 100)]},
        {"name": "With the ask", "points": [cell(5.8, 2.4, 100), cell(9.6, 3.1, 60)]},
    ]
