"""The chart blocks of the HTML report: ``<chart>`` with its figure menu, and ``<round-chart>``.

``render_chart`` picks a figure kind from the block's ``kind`` attribute:
``bars`` is drawn here, every other kind on the menu (``FIGURE_KINDS``) by
its own module, ``_report_fig_<kind>.py``, imported when first drawn. The
helpers those modules share (checking a block's conditions and measures,
captions, display names made unique, a condition's role as the figures
draw it) live here too. ``<round-chart>`` draws the whole run on one
measure, a row per condition grouped by round.
"""

from __future__ import annotations

import html
import importlib
import re

from _report_block_kit import (
    Block,
    FillContext,
    attr_list,
    clean_name,
    comparator_for,
    cond_about,
    cond_label,
    condition,
    control_for,
    model_label,
    need,
    noise_for,
    round_label,
    writer_label,
)
from _report_data import Rate, ReportDataError, RunData, is_edit
from _report_stats import measure_fmt
from _report_svg import bar_chart_svg, round_chart_svg


# --- the figure menu ----------------------------------------------------------
# Figure kinds drawn by their own module, ``_report_fig_<kind>.py``, each with
# ``render(block, run, ctx) -> str`` (``ctx`` is the fill's ``FillContext``).
# The helpers below are what those modules share.

FIGURE_KINDS = ("profile", "effects", "lines", "scatter", "breakdown", "dist", "split")


def role_of(run: RunData, cid: str) -> str:
    """A condition's role as the figures draw it.

    Parameters
    ----------
    run : RunData
        The run.
    cid : str
        Condition id.

    Returns
    -------
    str
        ``control`` (unmodified), ``pass`` / ``fail`` (an edit whose check
        passed or failed), ``nocheck`` (an edit run without a check) or
        ``norecord`` (an edit with no verdict on record).
    """
    if not is_edit(run.conditions[cid]):
        return "control"
    verdict = run.verdicts.get(cid)
    if verdict is None:
        return "norecord"
    return {"passed": "pass", "failed": "fail"}.get(verdict.check, "nocheck")


# Figures a caption must not type, beyond the prose check's own patterns
# (percentages, points, kappa, n =, dollars): "per cent", "a 12-point drop",
# "12 pts" and counts like "5 of 20". The number check reads prose, not block
# attributes, so captions are checked here with the same rules.
_CAPTION_EXTRA_RE = (
    re.compile(r"(?<![\w.])\d+(?:\.\d+)?\s*per ?cent\b", re.I),
    re.compile(r"(?<![\w.])\d+(?:\.\d+)?[- ](?:point|pts?)\b", re.I),
    re.compile(r"(?<![\w.])\d+\s+(?:of|out of)\s+\d+\b", re.I),
)


def check_caption(title: str) -> None:
    """Refuse a caption that types a figure from the run.

    Parameters
    ----------
    title : str
        The block's ``title``.

    Raises
    ------
    ReportDataError
        Naming the typed figure: captions state the takeaway in words, and
        the figure itself (and the text's value blocks) carry the numbers.
    """
    # Imported here: the checks module imports the page filler, which imports this one.
    from _report_checks import CONFIDENCE_LEVEL_RE, KEY_NUMBER_PATTERNS

    # "a 95% interval" names a confidence level, as the prose check allows.
    text = CONFIDENCE_LEVEL_RE.sub(" ", title)
    m = next((m for p in (*KEY_NUMBER_PATTERNS, *_CAPTION_EXTRA_RE) if (m := p.search(text))), None)
    if m:
        raise ReportDataError(
            f"the caption types the figure '{m.group(0)}'; say the takeaway in words "
            "(the figure shows the numbers, and the text can cite them with value blocks)"
        )


def figure_html(svg: str, title: str) -> str:
    """Wrap a figure's SVG with its caption, in a box a phone can scroll sideways.

    Parameters
    ----------
    svg : str
        The drawing.
    title : str
        The block's ``title``: the caption.

    Returns
    -------
    str
        ``<figure class="chart">``.
    """
    return f'<figure class="chart"><div class="rc-scroll">{svg}</div><figcaption>{html.escape(title)}</figcaption></figure>'


def chart_conds(block: Block, run: RunData, lo: int, hi: int, attr: str = "conds") -> list[str]:
    """The block's condition list, checked: known ids, no repeats, a count the kind can draw.

    Parameters
    ----------
    block : Block
        The block.
    run : RunData
        The run.
    lo, hi : int
        Fewest and most conditions the kind draws well.
    attr : str
        Attribute holding the comma-separated ids.

    Returns
    -------
    list[str]
        The ids, in the writer's order (the order they are drawn).
    """
    cids = attr_list(block, attr)
    if not cids:
        raise ReportDataError(f"missing attribute {attr}")
    for cid in cids:
        condition(run, cid)
    dup = sorted({c for c in cids if cids.count(c) > 1})
    if dup:
        raise ReportDataError(f"{attr} lists {', '.join(dup)} twice")
    if not lo <= len(cids) <= hi:
        raise ReportDataError(f"this kind draws {lo} to {hi} conditions, not {len(cids)}")
    return cids


def chart_measure(run: RunData, m: str) -> str:
    """Check a measure name exists in the run's rates.

    Parameters
    ----------
    run : RunData
        The run.
    m : str
        Measure name.

    Returns
    -------
    str
        ``m``.
    """
    if m not in run.rates:
        raise ReportDataError(f"unknown measure '{m}' (the run has: {', '.join(sorted(run.rates))})")
    return m


def rates_only(run: RunData, m: str, figure: str) -> str:
    """Refuse an average on a figure that draws only rates.

    Parameters
    ----------
    run : RunData
        The run.
    m : str
        A measure named by the block.
    figure : str
        The figure's name, e.g. ``"scatter"``.

    Returns
    -------
    str
        ``m``, when it is a rate (or names no loaded measure, which the
        figure reports in its own words).

    Raises
    ------
    ReportDataError
        e.g. "the scatter figure plots rates only; 'score' is an average: draw
        it with kind="bars" or kind="lines" instead, or beside rates in
        kind="profile"".
    """
    if m in run.rates and run.info(m).kind == "mean":
        raise ReportDataError(
            f"the {figure} figure plots rates only; '{m}' is an average: draw it with "
            'kind="bars" or kind="lines" instead, or beside rates in kind="profile"'
        )
    return m


def measure_desc(run: RunData, m: str, ctx: FillContext) -> str:
    """What a measure counts in full, for hover tips beside its short name.

    (The scatter and split figures also title their axes with it.)

    Parameters
    ----------
    run : RunData
        The run.
    m : str
        Measure name.
    ctx : FillContext
        The fill's context, holding the page's display names.

    Returns
    -------
    str
        The Analyst's description, else the writer's name for it, else the
        cleaned key, without a trailing full stop.
    """
    return (run.measure_text.get(m) or writer_label("measure", m, ctx) or clean_name(m)).strip().rstrip(".")


def measure_axis(run: RunData, m: str, ctx: FillContext) -> str:
    """What a measure is called on a chart's value axis.

    Parameters
    ----------
    run : RunData
        The run.
    m : str
        Measure name.
    ctx : FillContext
        The fill's context, holding the page's display names.

    Returns
    -------
    str
        The writer's name for it (as the writer chose it for the page), else
        the Analyst's description, else the cleaned key, without a trailing
        full stop; e.g. ``"Concealment among note-readers"``.
    """
    return (writer_label("measure", m, ctx) or run.measure_text.get(m) or clean_name(m)).strip().rstrip(".")


def shown_names(run: RunData, cids: list[str], ctx: FillContext) -> dict[str, str]:
    """Display names for the chosen conditions, made unique.

    Parameters
    ----------
    run : RunData
        The run.
    cids : list[str]
        Conditions to be drawn together.
    ctx : FillContext
        The fill's context, holding the page's display names.

    Returns
    -------
    dict[str, str]
        cid -> name; a name two chosen conditions share gets its id appended.
    """
    names = {c: cond_label(run, c, ctx) for c in cids}
    taken = list(names.values())
    return {c: (f"{n} ({c})" if taken.count(n) > 1 else n) for c, n in names.items()}


def render_chart(block: Block, run: RunData, ctx: FillContext) -> str:
    """A figure from the menu, drawn from the run's rates or per-episode data.

    Parameters
    ----------
    block : Block
        ``<chart kind="…" title="…" alt="…" …/>``. ``bars`` takes ``measure``
        and ``conds`` (horizontal bars with 95% intervals, drawn here); every
        other kind in `FIGURE_KINDS` is drawn by its own module, which
        documents its attributes. Any other kind is refused with the menu.
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        ``<figure class="chart">`` with the SVG and a caption from ``title``.
    """
    kind, title, alt = need(block, "kind", "title", "alt")
    check_caption(title)
    if kind in FIGURE_KINDS:
        # Each menu kind lives in its own module, imported by name when first
        # drawn (the modules import this one, so not at the top).
        return importlib.import_module(f"_report_fig_{kind}").render(block, run, ctx)
    if kind != "bars":
        menu = ", ".join(("bars",) + FIGURE_KINDS)
        raise ReportDataError(f"unknown chart kind '{kind}' (use one of: {menu})")

    # --- bars: one measure, a few conditions, each with its interval
    (measure,) = need(block, "measure")
    chart_measure(run, measure)
    rates = run.rates[measure]
    cids = chart_conds(block, run, 1, 14)
    have = [c for c in cids if c in rates]
    if not have:
        raise ReportDataError(f"no rates for measure '{measure}' in the chosen conditions")
    shown = shown_names(run, cids, ctx)
    fmt = measure_fmt(run, measure)
    rows = []
    for c in have:
        r = rates[c]
        lo, hi = (fmt.clip(v) for v in r.ci95)
        size = {"k": r.k} if isinstance(r, Rate) else {"sd": r.sd}
        rows.append({
            "name": shown[c], "pct": r.value, "lo": lo, "hi": hi, "kind": role_of(run, c),
            **size, "n": r.n, "about": cond_about(c, ctx),
        })  # fmt: skip
    # The axis says what the measure is, with its unit: the writer's name for
    # it, else the Analyst's description, else the cleaned key.
    desc = writer_label("measure", measure, ctx) or run.measure_text.get(measure) or clean_name(measure)
    svg = bar_chart_svg(rows, _band_for(run, measure, have), alt, fmt.axis_title(desc.strip().rstrip(".")), fmt=fmt)
    return figure_html(svg, title)


def _band_for(run: RunData, measure: str, cids: list[str]) -> float | None:
    """The noise band a one-measure figure draws for the conditions it shows.

    Parameters
    ----------
    run : RunData
        The run.
    measure : str
        The figure's measure.
    cids : list[str]
        The conditions (or cells) drawn.

    Returns
    -------
    float or None
        The measure's band; in a multi-model run, the one model's band when
        every cell drawn is on it (each model has its own baseline), else None.
    """
    if not run.models:
        return noise_for(run, measure)
    models = {run.conditions[c].model for c in cids}
    return noise_for(run, measure, cids[0]) if len(models) == 1 else None


def render_round_chart(block: Block, run: RunData, ctx: FillContext) -> str:
    """The whole run on one measure: a row per condition, grouped by round.

    Parameters
    ----------
    block : Block
        ``<round-chart [measure="m"] title="..." alt="..."/>``; ``measure``
        defaults to the run's primary measure. ``title`` is the caption,
        ``alt`` the chart's accessible title.
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        ``<figure class="chart">`` holding the chart and its caption. Each
        round lists its edits' control first, then any other unmodified draw,
        then its edits; a round with no rates on the measure is left out.
    """
    title, alt = need(block, "title", "alt")
    check_caption(title)
    measure = block.attrs.get("measure") or run.primary_measure
    if not measure or measure not in run.rates:
        raise ReportDataError(f"unknown measure '{measure}'")
    rates = run.rates[measure]
    fmt = measure_fmt(run, measure)

    # --- one group per round: the comparator first, other unmodified draws, then edits
    def round_groups(model: str | None) -> list[dict]:
        """The chart's groups for one model's cells (every condition in a single-model run)."""
        groups = []
        for rnd in run.rounds:
            have = [c for c in rnd.cids if c in rates and run.conditions[c].model == model]
            if not have:
                continue
            edits = [c for c in have if is_edit(run.conditions[c])]
            own = control_for(run, run.conditions[edits[0]]) if edits else None
            controls = [c for c in have if not is_edit(run.conditions[c])]
            if own is not None and own.cid in controls:
                controls.remove(own.cid)
                controls.insert(0, own.cid)
            order = controls + edits
            # Edits stacked on an earlier edit form a block per earlier edit,
            # headed by that edit (named with its own round) and compared with it,
            # not with this round's control.
            stacks: dict[str, list[int]] = {}
            for i, c in enumerate(order):
                base = comparator_for(run, run.conditions[c]) if is_edit(run.conditions[c]) else None
                if base is not None and (own is None or base.cid != own.cid) and base.cid in rates:
                    stacks.setdefault(base.cid, []).append(i)
            base_round = {c: r.index for r in run.rounds for c in r.cids}
            groups.append({
                "label": round_label(rnd.index, ctx),
                # Each row carries its 95% interval, drawn as a whisker.
                "rows": [(cond_label(run, c, ctx), rates[c].value, role_of(run, c), *(fmt.clip(v) for v in rates[c].ci95)) for c in order],
                "abouts": {i: a for i, c in enumerate(order) if (a := cond_about(c, ctx))},
                "control": 0 if own is not None and own.cid in have else None,
                "stacks": [
                    {
                        "name": f"{cond_label(run, b, ctx)} ({round_label(base_round[b], ctx)})" if b in base_round else cond_label(run, b, ctx),
                        "pct": rates[b].value,
                        "about": cond_about(b, ctx),
                        "rows": rows,
                    }
                    for b, rows in stacks.items()
                ],
            })  # fmt: skip
        return groups

    # The axis says what the measure is, as the conventional charts do.
    axis = fmt.axis_title(measure_axis(run, measure, ctx))
    # The scroll box lets a phone keep the chart's text readable by scrolling
    # it sideways rather than shrinking it (see the page's CSS).
    if not run.models:
        panels = [(None, round_groups(None), noise_for(run, measure))]
    else:
        # A multi-model run: one panel per model under one legend and one rate
        # axis, each with its own control, band and row names.
        panels = []
        for model in run.models:
            cell = next((c for g in run.rounds for c in g.cids if run.conditions[c].model == model), None)
            panels.append((model_label(model, ctx), round_groups(model), noise_for(run, measure, cell)))
    panels = [p for p in panels if p[1]]
    if not panels:
        raise ReportDataError(f"no rates for measure '{measure}'")
    svg = round_chart_svg(panels, alt, axis, fmt=fmt)
    # Every row's interval lives in its marker's hover tip, so the chart says how to see them.
    hint = '<p class="rc-hint">Hover over or tap a marker to see its 95% interval</p>'
    return (
        f'<figure class="chart"><div class="rc-scroll">{svg}</div>{hint}'
        f"<figcaption>{html.escape(title)}</figcaption></figure>"
    )
