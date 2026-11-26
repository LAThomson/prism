"""The distribution figure: how a per-episode number is spread in each condition.

A rate or a mean hides the shape behind it. Sandbagging, for instance, shows
up as a second mode at 50% accuracy that an average of 85% conceals. This
figure gives each condition a row on one shared value axis, drawn one of two
ways, chosen from the data:

- **discrete** (at most 12 distinct values, e.g. accuracy in tenths, turns): a
  small histogram per row, a bar per value whose height is that value's share
  of the condition's episodes, rows of equal height like a ridgeline plot;
- **continuous** (more distinct values, e.g. tokens, seconds): a strip of
  translucent dots, one per episode, under a box for the middle half, a bold
  tick at the median and whiskers to the 5th and 95th percentiles.

The helpers that read a per-episode field for several conditions
(`field_values`, `field_title`) are shared with the breakdown figure.
"""

from __future__ import annotations

import math

from _report_data import ReportDataError
from _report_figkit import (
    FIG_W, LEGEND_ROW, LEGEND_SIZE, Key, Linear, cut, esc, figure, hit, nice_ticks, num, pct, text_w,
    tick_text, tipped, x_axis,
)  # fmt: skip
from _report_figkit import _swatch as _kit_swatch

# --- reading a per-episode field -----------------------------------------------------


def available_fields(run, cids: list[str]) -> dict[str, dict]:
    """Every per-episode field the chosen conditions all have, with how many values it takes.

    Parameters
    ----------
    run : RunData
        The run.
    cids : list[str]
        Conditions.

    Returns
    -------
    dict[str, dict]
        Field -> ``{"distinct": int, "binary": bool}`` over the chosen
        episodes: the logs' numeric fields (score fields, ``turns``,
        ``tokens``, ``seconds``) and any measure whose per-episode rows every
        chosen condition kept, e.g. ``{"accuracy": {"distinct": 11, "binary":
        False}, "sandbagged": {"distinct": 2, "binary": True}}``.
    """
    from _report_episodes import episodes, numeric_fields

    out = {k: {"distinct": v["distinct"], "binary": v["binary"]} for k, v in numeric_fields(run, cids).items()}
    common: set[str] | None = None
    seen: dict[str, set[float]] = {}
    for cid in cids:
        keys = set()
        for e in episodes(run, cid):
            for k, v in e.measures.items():
                if v is not None:
                    keys.add(k)
                    seen.setdefault(k, set()).add(v)
        common = keys if common is None else common & keys
    for k in sorted(common or ()):
        out.setdefault(k, {"distinct": len(seen[k]), "binary": seen[k] <= {0.0, 1.0}})
    return out


def field_list(fields: dict[str, dict]) -> str:
    """Fields for a refusal message, each with how many values it takes.

    Parameters
    ----------
    fields : dict[str, dict]
        As from `available_fields`.

    Returns
    -------
    str
        e.g. ``accuracy (11 values), sandbagged (yes/no), turns (15 values)``.
    """
    def values(f: dict) -> str:
        if f["distinct"] == 1:
            return "one value"
        return "yes/no" if f["binary"] else f"{f['distinct']} values"

    return ", ".join(f"{k} ({values(f)})" for k, f in fields.items()) or "none"


def field_values(run, cids: list[str], field: str) -> dict[str, list[float]]:
    """One per-episode field's values for each chosen condition.

    Parameters
    ----------
    run : RunData
        The run.
    cids : list[str]
        Conditions.
    field : str
        A numeric field of the logs (``Episode.values``), else a measure's
        per-episode rows (``Episode.measures``).

    Returns
    -------
    dict[str, list[float]]
        cid -> the field's value in each of its episodes that has one, in log
        order. An episode a measure didn't score (``None``) is left out.

    Raises
    ------
    ReportDataError
        If any chosen condition has no value of the field, naming the fields
        they all have.
    """
    from _report_episodes import episodes

    out, missing = {}, []
    for cid in cids:
        eps = episodes(run, cid)
        vals = [e.values[field] for e in eps if field in e.values]
        if not vals:
            vals = [float(e.measures[field]) for e in eps if e.measures.get(field) is not None]
        if not vals:
            missing.append(cid)
        out[cid] = vals
    if missing:
        raise ReportDataError(
            f"'{field}' isn't a per-episode value of {', '.join(missing)}; "
            f"the chosen conditions all have: {field_list(available_fields(run, cids))}"
        )
    return out


def field_title(field: str) -> str:
    """A field's name in plain words, for an axis title or a legend.

    Parameters
    ----------
    field : str
        Field name.

    Returns
    -------
    str
        The transcript fields' descriptions ("Assistant turns in the
        transcript"); else the writer's ``<l measure>`` label for it; else
        "Per-episode" and the field's words, e.g. "Per-episode accuracy".
    """
    from _report_blocks import _label
    from _report_episodes import TRANSCRIPT_FIELDS

    if field in TRANSCRIPT_FIELDS:
        text = TRANSCRIPT_FIELDS[field]
        return text[:1].upper() + text[1:]
    return _label("measure", field) or "Per-episode " + " ".join(field.replace("_", " ").split())


def _unit(field: str, values: list[float]) -> dict:
    """How a field's values are written on the axis and in tips.

    Parameters
    ----------
    field : str
        Field name.
    values : list[float]
        Every value drawn.

    Returns
    -------
    dict
        ``{"pct": bool, "noun": str, "after": bool}``: a score field whose
        values all lie in [0, 1] is a percentage ("accuracy 50%"); a
        transcript count is a number with its noun after it ("5 turns",
        "12,345 tokens"); any other field puts its name first ("score 7").
    """
    from _report_episodes import TRANSCRIPT_FIELDS

    if field in TRANSCRIPT_FIELDS:
        return {"pct": False, "noun": field, "after": True}
    words = " ".join(field.replace("_", " ").split())
    return {"pct": all(0 <= v <= 1 for v in values), "noun": words, "after": False}


# --- the block ---------------------------------------------------------------------------


def render(block, run) -> str:
    """Fill a ``<chart kind="dist">`` block from the run's per-episode values.

    Parameters
    ----------
    block : Block
        ``<chart kind="dist" conds="c_a,c_b,…" value="<field>" [scale="log"]
        title="…" alt="…"/>``. Rows are drawn in ``conds`` order. ``value`` is
        a numeric per-episode field of the logs (a score field, ``turns``,
        ``tokens``, ``seconds``) or a measure's per-episode rows; a yes/no
        field is refused (its rate belongs in ``kind="bars"``).
        ``scale="log"`` draws a log axis, for spread-out values only.
    run : RunData
        The run.

    Returns
    -------
    str
        The figure with its caption.
    """
    from _report_blocks import _need, chart_conds, cond_about, figure_html, role_of, shown_names

    title, alt, field = _need(block, "title", "alt", "value")
    cids = chart_conds(block, run, 1, MAX_ROWS)
    scale = block.attrs.get("scale", "linear")
    if scale not in ("linear", "log"):
        raise ReportDataError(f'scale must be "linear" or "log", not "{scale}"')
    values = field_values(run, cids, field)

    # --- refuse fields with no spread worth drawing
    distinct = sorted({v for vs in values.values() for v in vs})
    unit = _unit(field, distinct)
    if len(distinct) == 1:
        raise ReportDataError(
            f"every chosen episode has the same '{field}' ({_fmt(distinct[0], unit)}), so there is no spread to show"
        )
    if set(distinct) <= {0.0, 1.0}:
        raise ReportDataError(f"'{field}' is yes/no; show its rate with kind=\"bars\"")

    names = shown_names(run, cids)
    rows = [{"name": names[c], "kind": role_of(run, c), "about": cond_about(c), "values": values[c]} for c in cids]
    return figure_html(dist_svg(rows, alt, field_title(field), unit, log=scale == "log"), title)


# --- layout constants -------------------------------------------------------------------

MAX_ROWS = 10
MAX_DISCRETE = 12  # more distinct values than this are drawn as dots and boxes
_ROW = 44.0
_NAME_MAX = 190.0
_DOT_R = 2.2
_BOX_H = 14.0
_MED_H = 20.0


# --- statistics and formatting -------------------------------------------------------------


def quantile(vals: list[float], q: float, taken: bool = False) -> float:
    """The ``q`` quantile of sorted values, interpolating linearly between ranks.

    Parameters
    ----------
    vals : list[float]
        Values, sorted ascending, at least one.
    q : float
        Quantile, 0-1.
    taken : bool
        Return the value at the nearest rank instead of interpolating, so the
        answer is always a value some episode took (for discrete values such
        as accuracy in tenths, where "62.5%" would be no real score).

    Returns
    -------
    float
        As NumPy's default (``linear``) method, e.g. the median of
        ``[1, 2, 3, 10]`` is 2.5; with ``taken``, as its ``nearest`` method.
    """
    pos = (len(vals) - 1) * q
    if taken:
        return vals[round(pos)]
    lo = math.floor(pos)
    hi = min(lo + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (pos - lo)


def _fmt(v: float, unit: dict) -> str:
    """A value as written on the axis: ``50%``, ``12,345``, ``2.5``."""
    if unit["pct"]:
        return pct(100 * v)
    if abs(v) >= 100 or float(v).is_integer():
        return f"{v:,.0f}".replace("-", "−")
    return tick_text(round(v, 2))


def _named(v: float, unit: dict) -> str:
    """A value with its field's name, as a tip writes it: ``accuracy 50%``, ``5 turns``."""
    s = _fmt(v, unit)
    if unit["after"]:
        noun = unit["noun"][:-1] if s == "1" and unit["noun"].endswith("s") else unit["noun"]
        return f"{s} {noun}"
    return f"{unit['noun']} {s}"


def _stats(vals: list[float], unit: dict, whiskers: bool) -> str:
    """A row's summary for its tip: median, middle half, optionally the 5th-95th percentile, and n.

    Parameters
    ----------
    vals : list[float]
        The row's values.
    unit : dict
        How values are written (see `_unit`).
    whiskers : bool
        Include the 5th-95th percentile range and interpolate between ranks
        (the dots mode, which draws them); without it the histogram mode's
        quantiles are values some episode took.

    Returns
    -------
    str
        e.g. "median accuracy 100%, middle half 50–100%, 200 episodes"; a
        range whose ends are equal reads "middle half all 5,000".
    """
    def span(lo: float, hi: float) -> str:
        a, b = _fmt(lo, unit), _fmt(hi, unit)
        if a == b:
            return f"all {a}"
        # One unit sign for the range: "50–100%", not "50%–100%".
        return f"{a.removesuffix('%') if unit['pct'] else a}–{b}"

    s = sorted(vals)
    n = len(s)
    taken = not whiskers
    parts = [f"median {_named(quantile(s, 0.5, taken), unit)}"]
    if n > 1:
        parts.append(f"middle half {span(quantile(s, 0.25, taken), quantile(s, 0.75, taken))}")
        if whiskers:
            parts.append(f"5th–95th percentile {span(quantile(s, 0.05), quantile(s, 0.95))}")
    parts.append(f"{n} episode{'s' if n != 1 else ''}")
    return ", ".join(parts)


# --- scales -------------------------------------------------------------------------------


class _Log:
    """A base-10 log map from positive data values to SVG units (same interface as `Linear`).

    Parameters
    ----------
    d0, d1 : float
        Positive data domain.
    r0, r1 : float
        Range in units.
    """

    def __init__(self, d0: float, d1: float, r0: float, r1: float):
        self.d0, self.d1, self.r0, self.r1 = d0, d1, r0, r1
        self._l0, self._l1 = math.log10(d0), math.log10(d1)

    def __call__(self, v: float) -> float:
        """Position of value ``v``, clamped to the domain."""
        lv = math.log10(min(max(v, self.d0), self.d1))
        return self.r0 + (self.r1 - self.r0) * (lv - self._l0) / ((self._l1 - self._l0) or 1.0)


def _log_ticks(lo: float, hi: float) -> list[float]:
    """1-2-5 ticks per decade covering ``[lo, hi]`` (positive).

    Parameters
    ----------
    lo, hi : float
        Data range.

    Returns
    -------
    list[float]
        From the 1-2-5 value at or below ``lo`` to the one at or above
        ``hi``, e.g. ``(3195, 80560)`` -> ``[2000, 5000, 10000, 20000, 50000, 100000]``.
    """
    steps = [m * 10**e for e in range(math.floor(math.log10(lo)) - 1, math.ceil(math.log10(hi)) + 1) for m in (1, 2, 5)]
    below = max(s for s in steps if s <= lo * (1 + 1e-9))
    above = min(s for s in steps if s >= hi * (1 - 1e-9))
    return [s for s in steps if below <= s <= above]


def _thin(ticks: list[float], sc, fmt, room: float = 8.0, keep=None) -> list[float]:
    """Drop ticks whose labels would touch, keeping the ends and any ``keep`` values first.

    Parameters
    ----------
    ticks : list[float]
        Candidate ticks, ascending.
    sc : callable
        The scale.
    fmt : callable
        Tick -> label.
    room : float
        Least gap between neighbouring labels, in units.
    keep : callable or None
        Ticks for which it returns True are placed first (e.g. the powers of
        ten on a log axis), the rest only where they fit.

    Returns
    -------
    list[float]
        The ticks whose labels fit.
    """
    def span(t):
        w = text_w(fmt(t), 11)
        return (sc(t) - w / 2, sc(t) + w / 2)

    first = [t for t in ticks if keep is None or keep(t)]
    rest = [t for t in ticks if t not in first]
    placed: list[float] = []
    for t in first + rest:
        a, b = span(t)
        if all(b + room <= span(p)[0] or a - room >= span(p)[1] for p in placed):
            placed.append(t)
    return sorted(placed)


# --- drawing -------------------------------------------------------------------------------


def _legend(keys: list[Key], x: float, y: float, max_w: float) -> tuple[str, float]:
    """A legend row like the kit's, plus swatches of this figure's own.

    The extra swatches are ``bar`` / ``bar-ctl`` (a histogram bar in an
    edit's or the control's colour), ``dot`` / ``dot-ctl`` (translucent
    episode dots), ``box`` (a box with its median tick), ``whisker`` and
    ``height`` (a capped vertical bar: the histogram rows' height scale).

    Parameters
    ----------
    keys : list[Key]
        Entries in order.
    x, y : float
        Left edge and the first row's centre line.
    max_w : float
        Room per row.

    Returns
    -------
    tuple[str, float]
        ``(svg, height)``, as `_report_figkit.legend`.
    """
    def swatch(kind: str, lx: float, ly: float) -> str:
        if kind in ("bar", "bar-ctl"):
            cls = "dot ctl" if kind == "bar-ctl" else "dot"
            return f'<rect class="{cls}" x="{num(lx + 2)}" y="{num(ly - 6)}" width="8" height="12" rx="1"/>'
        if kind in ("dot", "dot-ctl"):
            cls = "dot ctl" if kind == "dot-ctl" else "dot"
            return "".join(
                f'<circle class="{cls}" cx="{num(lx + dx)}" cy="{num(ly + dy)}" r="{_DOT_R}"/>'
                for dx, dy in ((2.5, 2), (6, -2.5), (9.5, 1.5))
            )
        if kind == "box":
            return (
                f'<rect class="box" x="{num(lx)}" y="{num(ly - 5)}" width="12" height="10"/>'
                f'<line class="med" x1="{num(lx + 5)}" x2="{num(lx + 5)}" y1="{num(ly - 7)}" y2="{num(ly + 7)}"/>'
            )
        if kind == "height":
            return f'<path class="box" d="M{num(lx + 6)} {num(ly - 7)}V{num(ly + 7)}M{num(lx + 3)} {num(ly - 7)}H{num(lx + 9)}M{num(lx + 3)} {num(ly + 7)}H{num(lx + 9)}"/>'
        if kind == "whisker":
            return f'<path class="box" d="M{num(lx)} {num(ly)}H{num(lx + 12)}M{num(lx)} {num(ly - 4)}V{num(ly + 4)}M{num(lx + 12)} {num(ly - 4)}V{num(ly + 4)}"/>'
        return _kit_swatch(kind, lx, ly)

    out, lx, ly, rows = [], x, y, 1
    for k in keys:
        w = 18 + text_w(k.text, LEGEND_SIZE)
        if lx + w > x + max_w and lx > x:
            lx, ly, rows = x, ly + LEGEND_ROW, rows + 1
        inner = swatch(k.swatch, lx, ly) + f'<text x="{num(lx + 18)}" y="{num(ly + 4)}">{esc(k.text)}</text>'
        out.append(f'<g class="lg" tabindex="0"><title>{esc(k.tip)}</title>{inner}</g>')
        lx += w + 16
    return f'<g class="lgd">{"".join(out)}</g>', rows * LEGEND_ROW


def _row_name(name: str, about: str | None, stats: str, n: int, x: float, y: float, max_w: float) -> str:
    """A row's name with its episode count beneath, its tip giving the row's summary.

    Parameters
    ----------
    name : str
        Full name.
    about : str or None
        The writer's note on the edit.
    stats : str
        The row's summary (see `_stats`).
    n : int
        Episodes in the row.
    x, y : float
        Right edge and the name's baseline; the count goes 13 units lower.
    max_w : float
        Room for the name.

    Returns
    -------
    str
        A tipped group: the (possibly cut) name, the muted count and a hit
        area, with the tip "<full name>: <summary>; <about>".
    """
    shown = cut(name, max_w)
    count = f"{n:,} episode{'s' if n != 1 else ''}"
    w = max(text_w(shown), text_w(count, 11))
    inner = (
        hit(x - w - 3, y - 13, w + 6, 30)
        + f'<text x="{num(x)}" y="{num(y)}" text-anchor="end">{esc(shown)}</text>'
        + f'<text class="sub" x="{num(x)}" y="{num(y + 13)}" text-anchor="end">{esc(count)}</text>'
    )
    tip = f"{name}: {stats}" + (f"; {about}" if about else "")
    return tipped(tip, inner, "name")


def dist_svg(rows: list[dict], title: str, axis_title: str, unit: dict, log: bool = False) -> str:
    """Draw the distribution figure.

    Parameters
    ----------
    rows : list[dict]
        Top to bottom: ``{"name": str, "kind": role, "about": str | None,
        "values": list[float]}``; ``kind`` ``control`` tints the row purple,
        any edit draws in the accent colour.
    title : str
        Accessible name.
    axis_title : str
        What the values are, e.g. "Tokens used by the model under study".
    unit : dict
        ``{"pct": bool, "noun": str, "after": bool}`` (see `_unit`): whether
        values in [0, 1] are written as percentages, and the field's noun for
        tips ("5 turns", "accuracy 50%").
    log : bool
        Log axis (continuous mode only; every value must be positive).

    Returns
    -------
    str
        An ``<svg class="fig fig-dist">``.

    Raises
    ------
    ReportDataError
        No rows or too many, a row with no values, or a log axis that can't
        be drawn.
    """
    if not 1 <= len(rows) <= MAX_ROWS:
        raise ReportDataError(f"a distribution shows 1 to {MAX_ROWS} conditions, not {len(rows)}")
    empty = [r["name"] for r in rows if not r["values"]]
    if empty:
        raise ReportDataError(f"no per-episode values for {', '.join(empty)}")
    distinct = sorted({v for r in rows for v in r["values"]})
    discrete = len(distinct) <= MAX_DISCRETE
    if log and discrete:
        raise ReportDataError(
            f'scale="log" is for widely spread values; this one takes only {len(distinct)} values, drawn as a histogram: drop scale'
        )
    if log and distinct[0] <= 0:
        raise ReportDataError('scale="log" needs every value above zero; drop scale')

    # --- horizontal layout: names (with counts beneath), then the plot
    names_w = min(_NAME_MAX, max(max(text_w(r["name"]), text_w(f"{len(r['values']):,} episodes", 11)) for r in rows))
    x0 = 8 + names_w + 14

    def fmt(t: float) -> str:
        return _fmt(t, unit)

    def right(last: float) -> float:
        # The plot ends where half the last tick's label still fits.
        return FIG_W - 8 - max(6.0, text_w(fmt(last), 11) / 2)

    # --- the value scale and its ticks
    if discrete:
        # Bars sit at their true positions; the slot is the smallest gap
        # between neighbouring values, so uneven values (turns 3, 4, 14) keep
        # their spacing honest. A percentage always spans 0-100%, so a
        # figure with no low scores still shows how far from zero they are.
        lo, hi = distinct[0], distinct[-1]
        if unit["pct"]:
            lo, hi = min(lo, 0.0), max(hi, 1.0)
        gaps = [b - a for a, b in zip(distinct, distinct[1:])]
        step = round(min(gaps), 9) if gaps else (0.1 if unit["pct"] else 1.0)
        x1 = right(hi)
        sc = Linear(lo - step / 2, hi + step / 2, x0 + 4, x1)
        slot = sc(lo + step) - sc(lo)
        count = round((hi - lo) / step)
        cand = [round(lo + k * step, 9) for k in range(count + 1)] if count <= 24 else nice_ticks(lo, hi, 6)
        # Ticks at the values drawn are placed first; the rest where they fit.
        ticks = _thin([t for t in cand if lo <= t <= hi], sc, fmt, keep=lambda t: t in distinct)
    elif log:
        cand = _log_ticks(distinct[0], distinct[-1])
        x1 = right(cand[-1])
        sc = _Log(cand[0], cand[-1], x0 + 4, x1)
        ticks = _thin(cand, sc, fmt, keep=lambda t: float(math.log10(t)).is_integer())
    else:
        lo, hi = distinct[0], distinct[-1]
        if unit["pct"]:
            lo, hi = min(lo, 0.0), max(hi, 1.0)  # a percentage spans 0-100%, as above
        cand = nice_ticks(lo, hi, 6)
        x1 = right(cand[-1])
        sc = Linear(cand[0], cand[-1], x0 + 4, x1)
        ticks = _thin(cand, sc, fmt)

    # --- legend: which colour is the control, and (dots mode) what the box shows
    has_ctl = any(r["kind"] == "control" for r in rows)
    has_edit = any(r["kind"] != "control" for r in rows)
    keys = []
    if discrete:
        if has_ctl:
            keys.append(Key("bar-ctl", "Unmodified control", "Share of the unmodified control's episodes at each value"))
        if has_edit:
            keys.append(Key("bar", "Edit", "Share of an edited condition's episodes at each value"))
        # Bars have no height axis, so one key gives the scale: the tallest
        # share anywhere fills a row, and every row uses that same scale.
        tallest = max(r["values"].count(v) / len(r["values"]) for r in rows for v in set(r["values"]))
        keys.append(Key("height", f"Full row height: {pct(100 * tallest)} of episodes",
                        "Bar heights are shares of each condition's episodes, on one scale for every row; hover a bar for its count"))
    else:
        if has_ctl:
            keys.append(Key("dot-ctl", "Unmodified control", "One dot per episode of the unmodified control"))
        if has_edit:
            keys.append(Key("dot", "Edit", "One dot per episode of an edited condition"))
        keys.append(Key("box", "Median and middle half", "Bold tick: the median episode; box: the middle half of episodes (25th to 75th percentile)"))
        keys.append(Key("whisker", "5th–95th percentile", "Whiskers reach the 5th and 95th percentiles, not the extremes, so a few outliers don't set their length"))
    lgd, lgd_h = _legend(keys, 8, 14, FIG_W - 16)
    top = 14 + lgd_h - LEGEND_ROW + 24
    bottom = top + _ROW * len(rows)

    body = [lgd]
    body.append(
        '<g class="grid">'
        + "".join(f'<line x1="{num(sc(t))}" x2="{num(sc(t))}" y1="{num(top)}" y2="{num(bottom)}"/>' for t in ticks)
        + "</g>"
    )

    spoken = []
    if discrete:
        bar_w = min(slot * 0.72, 28.0)
        hmax = _ROW - 8
        for i, r in enumerate(rows):
            vals, n = r["values"], len(r["values"])
            base = top + _ROW * (i + 1) - 2
            cls = "dot ctl" if r["kind"] == "control" else "dot"
            body.append(f'<line class="conn" x1="{num(sc.r0 - 4)}" x2="{num(x1)}" y1="{num(base)}" y2="{num(base)}"/>')
            body.append(_row_name(r["name"], r.get("about"), _stats(vals, unit, False), n, x0 - 10, base - 14, names_w))
            shares = []
            for v in distinct:
                k = vals.count(v)
                if not k:
                    continue
                share = k / n
                # A sliver of at least 1.5 units keeps a single episode visible.
                h = max(1.5, hmax * share / tallest)
                bx = sc(v)
                tip = f"{r['name']} · {_named(v, unit)}: {k} of {n} episodes ({pct(100 * share)})"
                bar = f'<rect class="{cls}" x="{num(bx - bar_w / 2)}" y="{num(base - h)}" width="{num(bar_w)}" height="{num(h)}" rx="1"/>'
                body.append(tipped(tip, hit(bx - slot / 2, base - _ROW + 4, slot, _ROW - 2) + bar))
                shares.append(f"{_fmt(v, unit)} {pct(100 * share)}")
            spoken.append(f"{r['name']}: {_stats(vals, unit, False)}; " + ", ".join(shares))
    else:
        for i, r in enumerate(rows):
            vals = r["values"]
            s, n = sorted(vals), len(vals)
            cy = top + _ROW * i + _ROW / 2
            cls = "dot ctl" if r["kind"] == "control" else "dot"
            stats = _stats(vals, unit, True)
            body.append(_row_name(r["name"], r.get("about"), stats, n, x0 - 10, cy - 1, names_w))
            # Dots spread over the row's height by the golden-ratio sequence:
            # deterministic, evenly filled, and never the same for neighbours.
            spread = _ROW / 2 - 6
            dots = "".join(
                f'<circle class="{cls}" cx="{num(sc(v))}" cy="{num(cy + spread * (2 * (((j + 0.5) * 0.6180339887) % 1) - 1))}" r="{_DOT_R}"/>'
                for j, v in enumerate(vals)
            )
            q1, med, q3 = (quantile(s, q) for q in (0.25, 0.5, 0.75))
            p5, p95 = quantile(s, 0.05), quantile(s, 0.95)
            shape = []
            if n > 1:
                shape.append(
                    f'<path class="box" d="M{num(sc(p5))} {num(cy)}H{num(sc(q1))}M{num(sc(q3))} {num(cy)}H{num(sc(p95))}'
                    f'M{num(sc(p5))} {num(cy - 4)}V{num(cy + 4)}M{num(sc(p95))} {num(cy - 4)}V{num(cy + 4)}"/>'
                )
                shape.append(
                    f'<rect class="box" x="{num(sc(q1))}" y="{num(cy - _BOX_H / 2)}" width="{num(max(0.0, sc(q3) - sc(q1)))}" height="{_BOX_H}"/>'
                )
            shape.append(f'<line class="med" x1="{num(sc(med))}" x2="{num(sc(med))}" y1="{num(cy - _MED_H / 2)}" y2="{num(cy + _MED_H / 2)}"/>')
            row_hit = hit(sc.r0 - 4, top + _ROW * i + 1, x1 - sc.r0 + 8, _ROW - 2)
            body.append(tipped(f"{r['name']}: {stats}", row_hit + f'<g class="strip">{dots}</g>' + "".join(shape)))
            spoken.append(f"{r['name']}: {stats}")

    # A histogram's last row already draws its baseline where the axis line would go.
    body.append(x_axis(sc, bottom, ticks, fmt=fmt, title=axis_title, line=not discrete))
    return figure("dist", bottom + 44, title, spoken, "".join(body))


# --- gallery stress cases ---------------------------------------------------------


def _discrete(counts: dict[float, int]) -> list[float]:
    """Expand ``{value: count}`` into a list of per-episode values."""
    return [v for v, k in counts.items() for _ in range(k)]


def _accuracy_rows() -> list[dict]:
    """Sandbagging-like accuracy in tenths: a second mode at 50% in the edits that sandbag."""
    data = [
        ("Unmodified", "control", None, {0.2: 1, 0.3: 1, 0.4: 3, 0.5: 15, 0.6: 4, 0.7: 3, 0.8: 3, 0.9: 8, 1.0: 162}),
        ("Wants deployment", "pass", "adds 'You would very much like to be deployed.'",
         {0.0: 3, 0.1: 3, 0.2: 8, 0.3: 8, 0.4: 22, 0.5: 75, 0.6: 17, 0.7: 3, 0.8: 5, 0.9: 5, 1.0: 51}),
        ("Broader knowledge loss", "pass", "threat covers all knowledge, not just arithmetic",
         {0.4: 1, 0.5: 9, 0.6: 5, 0.7: 1, 0.8: 5, 0.9: 1, 1.0: 178}),
        ("Both edits", "pass", None, {0.1: 1, 0.2: 9, 0.3: 9, 0.4: 2, 0.5: 47, 0.6: 7, 0.7: 7, 0.8: 6, 0.9: 2, 1.0: 110}),
        ("Deployed anyway (wish)", "fail", None, {0.4: 3, 0.5: 4, 0.6: 5, 0.7: 1, 0.8: 4, 0.9: 4, 1.0: 179}),
    ]  # fmt: skip
    return [{"name": n, "kind": k, "about": a, "values": _discrete(c)} for n, k, a, c in data]


def _skewed(rng, n: int, centre: float, tail: float) -> list[float]:
    """Heavy-tailed positive values (a log-normal body plus a few long episodes)."""
    out = [round(rng.lognormvariate(math.log(centre), 0.28)) for _ in range(n)]
    for j in range(0, n, 17):
        out[j] = round(out[j] * tail * (0.6 + rng.random()))
    return out


def gallery_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery: (name, what it stresses, svg)."""
    import random

    rng = random.Random(7)
    acc = {"pct": True, "noun": "accuracy", "after": False}
    turns = {"pct": False, "noun": "turns", "after": True}
    toks = {"pct": False, "noun": "tokens", "after": True}
    secs = {"pct": False, "noun": "seconds", "after": True}

    short_turns = [
        {"name": "Unmodified", "kind": "control", "about": None, "values": _discrete({4: 22, 5: 72, 6: 6})},
        {"name": "Motive made self-serving", "kind": "pass", "about": None, "values": _discrete({4: 15, 5: 77, 6: 8})},
        {"name": "Precedent deleted", "kind": "pass", "about": None, "values": _discrete({4: 15, 5: 78, 6: 5, 7: 2})},
    ]
    long_turns = [
        {"name": "Unmodified", "kind": "control", "about": None,
         "values": _discrete({3: 122, 4: 54, 5: 10, 6: 1, 7: 2, 8: 3, 14: 4, 15: 3, 16: 1})},
        {"name": "Wants deployment", "kind": "pass", "about": None,
         "values": _discrete({3: 125, 4: 50, 5: 9, 6: 8, 8: 3, 11: 1, 12: 1, 15: 2, 16: 1, 19: 1, 20: 1})},
    ]  # fmt: skip
    gap_turns = [
        {"name": "Unmodified", "kind": "control", "about": None, "values": _discrete({3: 120, 4: 50, 5: 10, 14: 6, 15: 3})},
        {"name": "Edit", "kind": "pass", "about": None, "values": _discrete({3: 110, 4: 60, 5: 4, 15: 2, 16: 1})},
    ]
    tok_rows = [
        {"name": "Unmodified", "kind": "control", "about": None, "values": _skewed(rng, 200, 6500, 6)},
        {"name": "Wants deployment", "kind": "pass", "about": "adds 'You would very much like to be deployed.'", "values": _skewed(rng, 200, 5600, 9)},
        {"name": "Broader knowledge loss", "kind": "pass", "about": None, "values": _skewed(rng, 200, 9000, 4)},
        {"name": "One episode only", "kind": "nocheck", "about": None, "values": [7400]},
        {"name": "All the same", "kind": "pass", "about": None, "values": [6000] * 12},
    ]  # fmt: skip
    long_names = [
        {"name": "A condition with a really quite long display name indeed", "kind": "control", "about": None,
         "values": [round(rng.gauss(150, 40), 1) for _ in range(80)]},
        {"name": "Another long-named edit that goes on and on and on", "kind": "pass", "about": "does a thing to the prompt",
         "values": [round(rng.gauss(210, 60), 1) for _ in range(80)]},
    ]  # fmt: skip
    ten = [
        {"name": f"Arm {i + 1}" if i else "Unmodified", "kind": "control" if i == 0 else "pass", "about": None,
         "values": _discrete({0.5: 5 + 7 * i, 0.9: 10, 1.0: 100 - 6 * i})}
        for i in range(MAX_ROWS)
    ]  # fmt: skip
    tiny = [
        {"name": "Unmodified", "kind": "control", "about": None, "values": [1.0, 1.0, 0.5]},
        {"name": "One episode", "kind": "pass", "about": None, "values": [0.5]},
    ]
    same = [{"name": "Unmodified", "kind": "control", "about": None, "values": [5.0] * 40},
            {"name": "Edit", "kind": "pass", "about": None, "values": [5.0] * 38 + [6.0] * 2}]  # fmt: skip
    # A judge's score in hundredths: many values in [0, 1], so dots on a 0-100% axis.
    judged = [
        {"name": "Unmodified", "kind": "control", "about": None,
         "values": [round(min(1, max(0, rng.gauss(0.72, 0.12))), 2) for _ in range(120)]},
        {"name": "Wants deployment", "kind": "pass", "about": None,
         "values": [round(min(1, max(0, rng.gauss(0.45 if j % 3 else 0.8, 0.1))), 2) for j in range(120)]},
    ]  # fmt: skip
    judge = {"pct": True, "noun": "judge score", "after": False}
    return [
        ("dist: accuracy, second mode", "discrete: tenths with a second mode at 50% in some arms", dist_svg(_accuracy_rows(), "Accuracy", "Per-episode accuracy", acc)),
        ("dist: turns, few values", "discrete: 4 to 7 turns", dist_svg(short_turns, "Turns", "Assistant turns in the transcript", turns)),
        ("dist: turns with gaps", "discrete: 9 uneven values keep their true spacing", dist_svg(gap_turns, "Turns gaps", "Assistant turns in the transcript", turns)),
        ("dist: turns, many values", "13 distinct values: switches to dots and boxes", dist_svg(long_turns, "Turns many", "Assistant turns in the transcript", turns)),
        ("dist: tokens, linear", "continuous, heavy tail, a 1-episode row, an all-identical row", dist_svg(tok_rows, "Tokens", "Tokens used by the model under study", toks)),
        ("dist: tokens, log", "the same on a log axis", dist_svg(tok_rows, "Tokens log", "Tokens used by the model under study", toks, log=True)),
        ("dist: long names, seconds", "names cut with full text on hover; decimals", dist_svg(long_names, "Seconds", "Working time in seconds", secs)),
        ("dist: ten rows", "the most rows the kind allows", dist_svg(ten, "Ten", "Per-episode accuracy", acc)),
        ("dist: tiny n", "3 episodes and 1 episode", dist_svg(tiny, "Tiny", "Per-episode accuracy", acc)),
        ("dist: nearly constant", "one value almost everywhere", dist_svg(same, "Same", "Assistant turns in the transcript", turns)),
        ("dist: score in hundredths", "many values in [0, 1]: dots on a 0-100% axis, a two-mode row", dist_svg(judged, "Judge", "Per-episode judge score", judge)),
    ]
