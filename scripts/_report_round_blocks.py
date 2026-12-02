"""The round list and the edits table of the HTML report.

Renderers for ``<rounds>`` (one entry per round, with each edit's check
chip and rate change) and ``<edits-table>`` (every edit's original and
edited wording, its change and its check), with the wording diff they share
(``_wording``) and the change texts their cells write.
"""

from __future__ import annotations

import difflib
import html
import re

from _report_block_kit import (
    ATTR_RE,
    Block,
    FillContext,
    cells_of,
    comparator_for,
    cond_label,
    condition,
    fill_nested,
    measure_label,
    model_label,
    round_label,
)
from _report_chart_blocks import chart_measure
from _report_claim_blocks import figures, plain_reason
from _report_data import Condition, Mean, Rate, ReportDataError, RunData, is_edit
from _report_stats import MeasureFmt, measure_fmt
from _report_text_blocks import before_dir, env_files, short_change

# The edits table shows each edit's largest changed region only, cut to about
# a line or two (the spec's approved mock-up has cells of 10 to 30 words); the
# rest are counted.
_TABLE_REGIONS = 1
_TABLE_CELL_WORDS = 30
_TABLE_CONTEXT_WORDS = 3


def _change_text(fmt: MeasureFmt, control: Rate | Mean, edited: Rate | Mean) -> str:
    """A control-to-edited change as a round's chip writes it.

    Parameters
    ----------
    fmt : MeasureFmt
        The measure's format.
    control, edited : Rate or Mean
        The two values.

    Returns
    -------
    str
        ``60.5→51.8% (−8.7)`` for a rate, ``0.383→0.427 (+0.044)`` for an average.
    """
    if fmt.is_rate:
        return f"{control.pct:.1f}→{edited.pct:.1f}% ({_signed(edited.pct - control.pct)})"
    return f"{fmt.num(control.mean)}→{fmt.num(edited.mean)} ({fmt.diff(edited.mean - control.mean)})"


def _arrow_text(fmt: MeasureFmt, control: Rate | Mean, edited: Rate | Mean) -> str:
    """A control-to-edited pair as the edits table writes it: ``60.5% → 51.8%``, ``0.383 → 0.427``.

    Parameters
    ----------
    fmt : MeasureFmt
        The measure's format.
    control, edited : Rate or Mean
        The two values.

    Returns
    -------
    str
        The pair, each in the measure's units.
    """
    if fmt.is_rate:
        return f"{control.pct:.1f}% → {edited.pct:.1f}%"
    return f"{fmt.num(control.mean)} → {fmt.num(edited.mean)}"


def _signed(delta: float) -> str:
    """Format a change in percentage points with a true minus sign.

    Parameters
    ----------
    delta : float
        Change in points.

    Returns
    -------
    str
        e.g. ``−44.7`` or ``+3.2``.
    """
    return f"{'−' if delta < 0 else '+'}{abs(delta):.1f}"


def render_rounds(block: Block, run: RunData, ctx: FillContext) -> str:
    """The round list: one entry per round, with check chips and the round's summary.

    Parameters
    ----------
    block : Block
        ``<rounds>`` holding the writer's notes as ``<p round="N">`` (what
        the round did, shown after the verdict record's one-line summary, or
        alone when the record has none) and ``<p round="N"
        severity="major|minor">`` (a problem note). ``round="report"`` notes
        go in a closing "Report" entry with no chips (what the run concluded,
        a problem with its written report). Rounds are named "Start" and
        "Round N" unless the page's ``<labels>`` names them.
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        An ``ol.rounds``. Chips show each edited condition's check and its
        rate change against the round's control.
    """
    indexes = {r.index for r in run.rounds}
    summaries: dict[int | str, list[str]] = {}  # the writer's paragraphs per round
    problems: dict[int | str, list[tuple[str, str]]] = {}
    for m in re.finditer(r"<p\b([^>]*)>(.*?)</p>", block.inner, flags=re.S):
        attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', m.group(1)))
        rid = attrs.get("round", "")
        if rid != "report" and (not rid.isdigit() or int(rid) not in indexes):
            raise ReportDataError(f"note needs round=\"N\" naming a round of this run, or round=\"report\" (got '{rid}')")
        idx, text = (rid if rid == "report" else int(rid)), fill_nested(m.group(2), run, block.line, ctx)
        if "severity" in attrs:
            if attrs["severity"] not in ("major", "minor"):
                raise ReportDataError(f"severity must be major or minor, not '{attrs['severity']}'")
            problems.setdefault(idx, []).append((attrs["severity"], text))
        else:
            summaries.setdefault(idx, []).append(text)

    def entry(key: int | str, label: str, chips: list[str], record: str | None) -> str:
        """One list entry: name, chips, summary line, the writer's detail and problem notes."""
        # The record's one-liner leads; the writer's paragraphs add what the
        # round set out to do and what it led to. Without a record line, the
        # writer's first paragraph leads.
        lines = ([record] if record else []) + summaries.get(key, [])
        ro = "".join(f'<p class="{"ro" if i == 0 else "ro rd"}">{text}</p>' for i, text in enumerate(lines))
        probs = "".join(
            f'<p class="prob {sev}">{"!" if sev == "major" else "~"} {text}</p>' for sev, text in problems.get(key, [])
        )
        return (
            f'<li class="round"><div class="rh"><span class="rn">{html.escape(label)}</span>'
            f'<span class="chips">{"".join(chips)}</span></div>{ro}{probs}</li>'
        )

    items = []
    unmarked: set[str] = set()  # why some chips carry no mark, for the key
    for rnd in run.rounds:
        chips = []
        for cid in rnd.cids:
            fig = figures(run, cid) if is_edit(run.conditions[cid]) else None
            if fig is None:
                continue
            # A no-check chip is neutral and unmarked, like one with rates
            # only (no verdict record), which the key names apart
            if fig.check in (None, "none"):
                unmarked.add("no check" if fig.check == "none" else "no record")
            cls = {"passed": "chip pass", "failed": "chip fail", "none": "chip none"}.get(fig.check or "", "chip")
            mark = {"passed": "✓ ", "failed": "✗ "}.get(fig.check or "", "")
            change = _change_text(measure_fmt(run, fig.measure), fig.control, fig.edited)
            # A multi-model run lists each edit once per model, and each model
            # can have its own check, so the chip says which model it is.
            model = run.conditions[cid].model
            name = cond_label(run, cid, ctx) + (f" on {model_label(model, ctx)}" if model else "")
            chips.append(f'<span class="{cls}">{mark}{html.escape(name)} {change}</span>')
        record = html.escape(rnd.summary) if rnd.summary else None
        items.append(entry(rnd.index, round_label(rnd.index, ctx), chips, record))
    if "report" in summaries or "report" in problems:
        items.append(entry("report", "Report", [], None))
    no_mark = f" · no mark: {' or '.join(sorted(unmarked))}" if unmarked else ""
    key = (
        f'<p class="rounds-key">Edits: ✓ check passed · ✗ check failed{no_mark}. '
        "Problems: ~ minor · ! weakened or voided a result</p>"
    )
    return f'<ol class="rounds">{"".join(items)}</ol>{key}'


def _wording(run: RunData, cond: Condition, find: str | None = None) -> tuple[str, str]:
    """The original and edited wording of a condition, as plain text.

    Parameters
    ----------
    run : RunData
        The run.
    cond : Condition
        An edited condition.
    find : str or None
        A phrase from the change the writer wants shown (in either its
        original or its edited text); ``None`` shows the largest change.

    Returns
    -------
    tuple[str, str]
        Changed lines from the base tree and from the condition's tree, each
        region shortened to what changed (``short_change``), regions joined
        by `` … ``. Only the ``_TABLE_REGIONS`` largest regions (or the one
        holding ``find``) are shown, in file order, followed by "(and N more
        changes)". ``("–", "–")`` when the round has no ``base/`` folder to
        compare against.

    Raises
    ------
    ReportDataError
        ``find`` is in none of the condition's changes.
    """
    base = before_dir(run, cond)
    if base is None or not base.is_dir():
        return "–", "–"
    old, new = env_files(base), env_files(cond.env_dir)
    regions = []  # (size in words, order, control text, edited text)
    for rel in sorted(set(old) | set(new)):
        a = old[rel].read_text(errors="replace").splitlines() if rel in old else []
        b = new[rel].read_text(errors="replace").splitlines() if rel in new else []
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if op != "equal":
                w, n = " ".join(a[i1:i2]), " ".join(b[j1:j2])
                regions.append((len(w.split()) + len(n.split()), len(regions), w, n))

    # The writer's pick, or else the largest regions: they usually carry the
    # edit, the rest being knock-on wording (a header, a matching prompt line),
    # counted rather than shown.
    if find:
        want = " ".join(find.split())
        shown = [r for r in regions if want in " ".join(r[2].split()) or want in " ".join(r[3].split())][:1]
        if not shown:
            raise ReportDataError(f"'{find}' is not in any change {cond.cid} made")
    else:
        shown = sorted(sorted(regions, reverse=True)[:_TABLE_REGIONS], key=lambda r: r[1])
    pairs = [short_change(w, n, _TABLE_CELL_WORDS, _TABLE_CONTEXT_WORDS) for _, _, w, n in shown]
    extra = len(regions) - len(shown)
    more = f" (and {extra} more change{'s' if extra > 1 else ''})" if extra else ""
    was = " … ".join(w for w, _ in pairs if w) or "–"
    now = " … ".join(n for _, n in pairs if n) or "–"
    return was, now + more if now != "–" else now


def render_edits_table(block: Block, run: RunData, ctx: FillContext) -> str:
    """Every edited condition: original wording, edited wording, rate and check.

    Parameters
    ----------
    block : Block
        ``<edits-table [measure="m"]>`` with optional ``<show cond="c_x"
        find="phrase"/>`` entries, each naming the change a row shows by a
        phrase from it (otherwise a row shows the edit's largest change), and
        optional writer html (e.g. a "not tested" list), which follows the
        table. ``measure`` shows every edit's change on that measure (an
        eval's own score, say) instead of the measure its verdict names; an
        edit not measured on it shows "–".
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        A ``table.edits`` in a ``div.tablewrap``; rows carry ``passed``,
        ``failed`` or ``none`` (no check). Wording comes from the environment
        trees. An edit stacked on an earlier edit is diffed against that edit
        and its rate starts from that edit's, so its row opens with
        ``span.on`` "+ on <earlier edit's name>:".
    """
    # The writer's picks: which change each row shows.
    picks: dict[str, str] = {}
    for m in _SHOW_RE.finditer(block.inner):
        attrs = {k: html.unescape(v) for k, v in ATTR_RE.findall(m.group(1))}
        if "cond" not in attrs or not attrs.get("find"):
            raise ReportDataError('each <show> in <edits-table> needs cond="..." and find="..."')
        target = cells_of(run, attrs["cond"])[:1] or [attrs["cond"]]
        if not is_edit(condition(run, target[0])):
            raise ReportDataError(f"<show cond=\"{attrs['cond']}\"> names a condition that is not an edit")
        picks[attrs["cond"]] = attrs["find"]

    # --- the value column: each edit's own measure, or the one the writer names
    measure = block.attrs.get("measure")
    if measure:
        chart_measure(run, measure)
    kinds: set[str] = set()  # "rate" / "mean": what the column shows, for its heading

    def values(cid: str) -> str | None:
        """An edit's control-to-edited change on the column's measure, or None when it has none."""
        if measure:
            ctl = comparator_for(run, run.conditions[cid])
            on = run.rates[measure]
            if ctl is None or cid not in on or ctl.cid not in on:
                return None
            fmt, pair = measure_fmt(run, measure), (on[ctl.cid], on[cid])
        else:
            f = figures(run, cid)
            if f is None:
                return None
            fmt, pair = measure_fmt(run, f.measure), (f.control, f.edited)
        kinds.add(fmt.kind)
        return _arrow_text(fmt, *pair)

    rows = []
    seen: set[str] = set()
    for cond in run.conditions.values():
        if not is_edit(cond):
            continue
        # A multi-model run's condition gets one row: the wording is the same
        # on every model, and the rate column lists each model's change.
        key = cond.base or cond.cid
        if key in seen:
            continue
        seen.add(key)
        was, now = _wording(run, cond, picks.get(key) or picks.get(cond.cid))
        fig = figures(run, cond.cid)
        if cond.base:
            per = [(run.conditions[c].model, values(c)) for c in cells_of(run, cond.base)]
            rate = "<br>".join(f"{html.escape(model_label(m, ctx))}: {t}" for m, t in per if t) or "–"
        else:
            rate = values(cond.cid) or "–"
        if fig and fig.check:
            # The lead's one-line note says what the check found; a failed
            # check without one falls back to its reason in plain words.
            detail = fig.note or (plain_reason(fig.reason) if fig.check == "failed" else "") or ""
            word = "No check" if fig.check == "none" else fig.check.capitalize()
            check = f"{word}: {html.escape(detail)}" if detail else word
        else:
            check = "–"
        cls = f' class="{fig.check}"' if fig and fig.check else ""
        # An edit stacked on an earlier edit shows only what it adds, and its
        # rate starts from that edit's, so the row says which edit it built on.
        base = run.conditions[v.compared_with] if (v := run.verdicts.get(cond.cid)) and v.compared_with else None
        on = f'<span class="on">+ on {html.escape(cond_label(run, base.cid, ctx))}:</span> ' if base is not None else ""
        rows.append(f"<tr{cls}><td>{on}{html.escape(was)}</td><td>{html.escape(now)}</td><td>{rate}</td><td>{check}</td></tr>")
    if not rows:
        raise ReportDataError("the run has no edited conditions")
    # The column is "Rate" while every value is one; a named measure heads it
    # by name (with an average's unit), and averages from verdicts as "Result".
    if measure:
        fmt = measure_fmt(run, measure)
        col = measure_label(measure, ctx) + (f" ({fmt.unit})" if not fmt.is_rate and fmt.unit else "")
    else:
        col = "Rate" if kinds <= {"rate"} else "Result"
    table = (
        '<div class="tablewrap"><table class="edits"><thead><tr><th>Original wording</th><th>Edited wording</th>'
        f'<th>{html.escape(col)}</th><th>Check</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
    )
    return table + fill_nested(_SHOW_RE.sub("", block.inner), run, block.line, ctx)


# One writer pick inside <edits-table>: <show cond="c_x" find="..."/>.
_SHOW_RE = re.compile(r"<show\b([^>]*?)/?>(?:\s*</show\s*>)?", re.S)
