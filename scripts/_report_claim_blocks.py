"""The claim, plot and table blocks of the HTML report.

Renderers for ``<claim>``, the rate and predict plots, ``<rate-grid>``,
``<rounds>``, ``<edits-table>``, the figure-menu helpers shared with the
``_report_fig_<kind>.py`` modules, ``<chart>`` and ``<round-chart>``.
"""

from __future__ import annotations

import difflib
import html
import re
from html.parser import HTMLParser

import _report_block_kit as _kit
from _report_block_kit import (
    _ATTR_RE,
    _TABLE_CELL_WORDS,
    _TABLE_CONTEXT_WORDS,
    _TABLE_REGIONS,
    Block,
    _Figures,
    _clean_name,
    _comparator_for,
    _condition,
    _control_for,
    _fill_nested,
    _label,
    _need,
    _parse_labels,
    cells_of,
    cond_about,
    cond_label,
    measure_label,
    model_label,
    noise_for,
    round_label,
)
from _report_text_blocks import _before_dir, _short_change, _tree_files
from _report_data import CHECKS, Condition, Mean, Rate, ReportDataError, RunData, is_edit
from _report_figkit import MeasureFmt, measure_fmt
from _report_svg import bar_chart_svg, dot_plot_svg, predict_svg, round_chart_svg

# --- claims, plots and tables -----------------------------------------------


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

def _record_figures(run: RunData, cid: str) -> _Figures | None:
    """Figures from the run's records: verdict file plus rates file.

    Parameters
    ----------
    run : RunData
        The run.
    cid : str
        Edited condition id.

    Returns
    -------
    _Figures or None
        ``None`` only when the run has no verdict for this condition (or no
        control in its round), so transcribed attributes may stand in. A
        verdict that names a measure or rate the run lacks is an error, never
        a silent fallback.
    """
    verdict = run.verdicts.get(cid)
    ctl = _comparator_for(run, _condition(run, cid))
    if verdict is None or ctl is None:
        return None
    measure = verdict.measure or run.primary_measure or ""
    if measure not in run.rates:
        raise ReportDataError(f"unknown measure '{measure}' in the verdict for {cid}")
    rates = run.rates[measure]
    for who in (cid, ctl.cid):
        if who not in rates:
            raise ReportDataError(f"no rate for {who} on measure '{measure}'")
    return _Figures(verdict.check, rates[ctl.cid], rates[cid], verdict.reason, verdict.note, verdict.kappa, measure)


def _figures(run: RunData, cid: str) -> _Figures | None:
    """Best available figures for a condition: records, then transcribed, then bare rates.

    Parameters
    ----------
    run : RunData
        The run.
    cid : str
        Edited condition id.

    Returns
    -------
    _Figures or None
        ``None`` when nothing is known. Transcribed figures come from the
        claims of the page being filled, wherever they sit in it.
    """
    if fig := _record_figures(run, cid):
        return fig
    if _kit._CTX is not None and (fig := _kit._CTX.transcribed.get(cid)):
        return fig
    ctl = _comparator_for(run, _condition(run, cid))
    rates = run.rates.get(run.primary_measure or "", {})
    if ctl is not None and cid in rates and ctl.cid in rates:
        return _Figures(None, rates[ctl.cid], rates[cid], measure=run.primary_measure)
    return None


def _transcribed_figures(block: Block) -> _Figures:
    """Figures the writer transcribed on a claim, for runs without records.

    Parameters
    ----------
    block : Block
        ``<claim check k n ctl-k ctl-n [kappa] [reason]>``.

    Returns
    -------
    _Figures
        The figures the attributes describe.
    """
    check, k, n, ck, cn = _need(block, "check", "k", "n", "ctl-k", "ctl-n")
    if check not in CHECKS:
        raise ReportDataError(f"check must be 'passed', 'failed' or 'none', not '{check}'")
    try:
        edited, control = Rate(int(k), int(n)), Rate(int(ck), int(cn))
        kappa = float(block.attrs["kappa"]) if block.attrs.get("kappa") else None
    except ValueError as e:
        raise ReportDataError(f"k, n, ctl-k, ctl-n must be whole numbers and kappa a number ({e})") from e
    for r in (edited, control):
        if not 0 <= r.k <= r.n or r.n == 0:
            raise ReportDataError(f"impossible count {r.k} of {r.n}")
    return _Figures(check, control, edited, block.attrs.get("reason") or None, "", kappa)


def _prescan_claims(spans: list[tuple[int, int, Block]], run: RunData) -> dict[str, _Figures]:
    """Collect the transcribed figures of every claim on the page.

    Parameters
    ----------
    spans : list[tuple[int, int, Block]]
        The page's outermost blocks.
    run : RunData
        The run.

    Returns
    -------
    dict[str, _Figures]
        Condition id to the figures its claim's attributes give, for claims the
        records do not cover. Claims whose attributes are invalid are left
        out; their own renderer reports the error.
    """
    found: dict[str, _Figures] = {}
    for _, _, block in spans:
        cid = block.attrs.get("cond", "")
        if block.tag != "claim" or cid not in run.conditions:
            continue
        try:
            if _record_figures(run, cid) is None:
                found[cid] = _transcribed_figures(block)
        except ReportDataError:
            continue
    return found


# The verdict record's failure reasons, as a reader should see them.
_REASONS = {
    "ambiguous": "ambiguous",
    "not_registered": "no sign the edit registered",
    "scanner_unreliable": "scanner not reliable enough",
}


def _plain_reason(reason: str | None) -> str | None:
    """A failed check's reason in plain words.

    Parameters
    ----------
    reason : str | None
        A verdict record code (``scanner_unreliable``) or a writer's own words.

    Returns
    -------
    str or None
        ``"scanner not reliable enough"``; other text with underscores made
        spaces; None stays None.
    """
    if reason is None:
        return None
    return _REASONS.get(reason, reason.replace("_", " "))


def _prescan_labels(spans: list[tuple[int, int, Block]], run: RunData) -> dict[tuple[str, str], str]:
    """Collect the display names of every ``<labels>`` block on the page.

    Parameters
    ----------
    spans : list[tuple[int, int, Block]]
        The page's outermost blocks.
    run : RunData
        The run.

    Returns
    -------
    dict[tuple[str, str], str]
        ``(kind, key) -> label``. A block with a bad entry is left out; its own
        renderer reports the error.
    """
    found: dict[tuple[str, str], str] = {}
    for _, _, block in spans:
        if block.tag != "labels":
            continue
        try:
            found.update(_parse_labels(block, run))
        except ReportDataError:
            continue
    return found


# Where each part of an evidence card goes, top to bottom: the heading, the
# control-against-edited line, the wording change (with the rates and "show
# text from" buttons beside it), the main text, further plots, then the
# transcript excerpts with any note on them.
_CARD_HEAD, _CARD_SETUP, _CARD_EDIT, _CARD_TEXT, _CARD_PLOTS, _CARD_QUOTES = range(6)
_CARD_PLOT_TAGS = {"chart", "rate-plot", "rate-grid", "round-chart", "figure"}


class _TopLevel(HTMLParser):
    """Split a fragment of page source into its top-level elements, with offsets."""

    def __init__(self, source: str):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.lines = [0]
        for line in source.splitlines(keepends=True):
            self.lines.append(self.lines[-1] + len(line))
        self.depth = 0
        self.parts: list[tuple[int, int, str, dict]] = []  # (start, end, tag, attrs)
        self._open: tuple[int, str, dict] | None = None
        self.loose = False  # text or a comment outside every element

    def handle_data(self, data):
        if self.depth == 0 and data.strip():
            self.loose = True

    def handle_comment(self, data):
        if self.depth == 0:
            self.loose = True

    def _offset(self) -> int:
        line, col = self.getpos()
        return self.lines[line - 1] + col

    def handle_starttag(self, tag, attrs):
        if self.depth == 0:
            self._open = (self._offset(), tag, dict(attrs))
        self.depth += 1

    def handle_startendtag(self, tag, attrs):
        if self.depth == 0:
            start = self._offset()
            end = self.source.index(">", start) + 1
            self.parts.append((start, end, tag, dict(attrs)))

    def handle_endtag(self, tag):
        self.depth -= 1
        if self.depth == 0 and self._open is not None:
            start, otag, attrs = self._open
            end = self.source.index(">", self._offset()) + 1
            self.parts.append((start, end, otag, attrs))
            self._open = None


def _order_card(inner: str) -> str:
    """Put an evidence card's parts in the page's one fixed order.

    Parameters
    ----------
    inner : str
        The writer's card source, e.g. ``<h3>..</h3><p class="setup">..</p>
        <chart/><edit-text/><p class="read">..</p><div class="pair">..</div>``.

    Returns
    -------
    str
        The same parts, reordered: heading, setup line, wording change, main
        text, plots, excerpts (``<chart/>`` above moves below the read text,
        ``<edit-text/>`` up under the setup line). A plain paragraph after the
        first excerpt stays with the excerpts, as a note on them; parts in the
        same place keep the writer's order. Source that will not split cleanly
        is returned unchanged, for the filler to report.
    """
    parser = _TopLevel(inner)
    try:
        parser.feed(inner)
        parser.close()
    except (ValueError, AssertionError):
        return inner
    if parser.depth != 0 or parser.loose or not parser.parts:
        return inner

    seen_quote = False
    placed = []
    for i, (start, end, tag, attrs) in enumerate(parser.parts):
        classes = (attrs.get("class") or "").split()
        if re.fullmatch(r"h[1-6]", tag):
            where = _CARD_HEAD
        elif "setup" in classes:
            where = _CARD_SETUP
        elif tag == "edit-text":
            where = _CARD_EDIT
        elif tag in _CARD_PLOT_TAGS:
            where = _CARD_PLOTS
        elif tag == "excerpt" or "pair" in classes:
            where, seen_quote = _CARD_QUOTES, True
        elif "read" in classes or not seen_quote:
            where = _CARD_TEXT
        else:
            where = _CARD_QUOTES
        placed.append((where, i, inner[start:end]))
    return "\n".join(part for *_, part in sorted(placed))


def render_claim(block: Block, run: RunData) -> str:
    """One claim row: heading, dot plot, check tag, and the writer's card.

    Parameters
    ----------
    block : Block
        ``<claim cond="c_xxxx"><h3>heading</h3>...</claim>``. Without records
        it also needs ``check``, ``k``, ``n``, ``ctl-k``, ``ctl-n`` (optional
        ``kappa``, ``reason``); using them marks the claim as transcribed.
    run : RunData
        The run.

    Returns
    -------
    str
        An ``li.claim`` (``failed`` when the check failed), open by default,
        tagged "check passed", "check failed" or, for an edit run without a
        check, a neutral "no check". In a multi-model claim whose models'
        checks differ, each model's small plot carries its own tag and the
        claim is not dimmed.
        The heading goes in the row, the rest of the writer's html (nested
        blocks filled) in ``.claim-body`` with the full dot plot after the
        last wording diff, or the first paragraph if there is none. Both
        plots draw the noise band of the claim's own measure (none if no
        unmodified run has it), and value blocks in the card
        default to that measure.
    """
    (cid,) = _need(block, "cond")
    # A multi-model run's claim names the condition and shows each model's
    # cell; a single-model run's names the condition itself.
    cells = [] if cid in run.conditions else cells_of(run, cid)
    cond = _condition(run, cells[0] if cells else cid)
    if not is_edit(cond):
        raise ReportDataError(f"{cid} is a {cond.role} condition; a claim is about an edited condition")
    source = "records"
    if cells:
        per_model = [(model_label(run.conditions[c].model), _record_figures(run, c), c) for c in cells]
        missing = [c for _, f, c in per_model if f is None]
        if missing:
            raise ReportDataError(f"no rates for {', '.join(missing)} and its control")
        fig = per_model[0][1]
    else:
        fig = _record_figures(run, cid)
        if fig is None:
            fig, source = _transcribed_figures(block), "transcribed"
        per_model = [(None, fig, cid)]

    # --- the writer's card: heading to the row, the rest to the body. While
    # it fills, the claim's measure is the default for the values inside it.
    outer = (_kit._CTX.claim_measure, _kit._CTX.claim_base) if _kit._CTX is not None else (None, None)
    if _kit._CTX is not None:
        verdict = run.verdicts.get(cells[0] if cells else cid)
        _kit._CTX.claim_measure = fig.measure
        # A cell's comparator is one model's; values in a multi-model card name their cells.
        _kit._CTX.claim_base = verdict.compared_with if verdict is not None and not cells else None
    try:
        inner = _fill_nested(_order_card(block.inner), run, block.line)
    finally:
        if _kit._CTX is not None:
            _kit._CTX.claim_measure, _kit._CTX.claim_base = outer
    m = re.match(r"\s*<h([1-6])\b[^>]*>(.*?)</h\1>", inner, flags=re.S)
    if m is None:
        raise ReportDataError("a claim must start with a heading, e.g. <h3>what the evidence shows</h3>")
    heading, body = m.group(2), inner[m.end() :]
    # Each model may have its own check (an edit can register on one model
    # and not another). The claim is dimmed only when every check failed;
    # each model's dot is hollow when its own check failed.
    mixed = len({f.check for _, f, _ in per_model}) > 1
    failed = not mixed and fig.check == "failed"
    # The band is the claim's own measure's spread (none if no
    # unmodified run has that measure). An average's models share one axis.
    fmt = measure_fmt(run, fig.measure)
    domain = _shared_domain(run, fmt, per_model)

    def full(name: str | None, f: _Figures, c: str) -> str:
        svg = dot_plot_svg(f.control, f.edited, noise_for(run, f.measure, c), hollow=f.check == "failed",
                           fmt=fmt, domain=domain)  # fmt: skip
        return f'<div class="mplot"><span class="mname">{html.escape(name)}</span>{svg}</div>' if name else svg

    plot = (
        '<div class="side2"><div class="plot">'
        + "".join(full(n, f, c) for n, f, c in per_model)
        + '</div><div class="vf-slot"></div></div>'
    )
    diffs = list(re.finditer(r'<div class="diff vdiff[^"]*">.*?</div>', body, flags=re.S))
    first_p = re.search(r"</p>", body)
    at = diffs[-1].end() if diffs else first_p.end() if first_p else 0
    body = body[:at] + plot + body[at:]

    # Only a transcribed claim is recorded, and only once it has filled cleanly.
    if source == "transcribed" and cid not in run.transcribed:
        run.transcribed.append(cid)

    # The row's small plot: one per model, stacked, each titled by its model.
    # When the models' checks differ, each plot carries its own tag beside it.
    def small_one(n: str | None, f: _Figures, c: str) -> str:
        svg = dot_plot_svg(f.control, f.edited, noise_for(run, f.measure, c), small=True, hollow=f.check == "failed",
                           fmt=fmt, domain=domain)  # fmt: skip
        name = f'<span class="mname">{html.escape(n)}</span>' if n else ""
        return name + (f'<span class="mrow">{svg}{_check_tag(f)}</span>' if mixed else svg)

    small = "".join(small_one(n, f, c) for n, f, c in per_model)
    plot_cls = "plot" + (" mstack" if cells else "") + (" mixed" if mixed else "")
    return (
        f'<li class="claim{" failed" if failed else ""} is-open" data-source="{source}">'
        f'<button type="button" class="claim-row" aria-expanded="true"><span class="chev">▸</span>'
        f'<span class="ch">{heading}</span>'
        f'<span class="{plot_cls}" data-small>{small}</span>'
        f"{'' if mixed else _check_tag(fig)}</button>"
        f'<div class="claim-body">{body}</div></li>'
    )


def _shared_domain(run: RunData, fmt: MeasureFmt, per_model: list) -> tuple[float, float] | None:
    """One axis range for an average's dot plots drawn together (a claim's models).

    Parameters
    ----------
    run : RunData
        The run.
    fmt : MeasureFmt
        The claim's measure's format.
    per_model : list
        ``(model name, figures, cell id)`` per plot.

    Returns
    -------
    tuple[float, float] or None
        ``(low, high)`` covering every plot's values and bands; None for a
        rate or a single plot, which set their own axis.
    """
    if fmt.is_rate or len(per_model) < 2:
        return None
    seen = []
    for _, f, c in per_model:
        band = noise_for(run, f.measure, c)
        seen += [f.control.value, f.edited.value]
        if band is not None:
            seen += [f.control.value - band, f.control.value + band]
    lo, hi, _ = fmt.axis(seen, target=2)
    return lo, hi


def _check_tag(fig: _Figures) -> str:
    """A claim's check tag, with the failure reason and κ as its tooltip.

    Parameters
    ----------
    fig : _Figures
        One condition's (or one model's cell's) figures.

    Returns
    -------
    str
        ``<span class="tag passed|failed|none" title="...">check passed</span>``;
        an edit with no check gets a neutral "no check", neither dimmed like
        a failed check nor credited as passed.
    """
    hints = [t for t in (_plain_reason(fig.reason), f"κ {fig.kappa:.2f}" if fig.kappa is not None else None) if t]
    title = f' title="{html.escape("; ".join(hints), quote=True)}"' if hints else ""
    tag, label = {"none": ("none", "no check"), "failed": ("failed", "check failed")}.get(fig.check, ("passed", "check passed"))
    return f'<span class="tag {tag}"{title}>{label}</span>'


def render_rate_plot(block: Block, run: RunData) -> str:
    """A standalone control-against-edited dot plot with the noise band.

    Parameters
    ----------
    block : Block
        ``<rate-plot cond="c_xxxx"/>``.
    run : RunData
        The run.

    Returns
    -------
    str
        A ``div.plot`` holding the full-size plot (hollow edited dot when the
        check failed).
    """
    (cid,) = _need(block, "cond")
    fig = _figures(run, cid)
    if fig is None:
        raise ReportDataError(f"no rates for {cid} and its control")
    band = noise_for(run, fig.measure, cid)
    svg = dot_plot_svg(fig.control, fig.edited, band, hollow=fig.check == "failed", fmt=measure_fmt(run, fig.measure))
    return f'<div class="plot">{svg}</div>'


def render_predict_plot(block: Block, run: RunData) -> str:
    """Where each explanation expects the edited rate to land, from the control's rate.

    Parameters
    ----------
    block : Block
        ``<predict-plot cond="c_xxxx">`` holding one ``<span label="..."
        direction="up|down|none" [size="small|large"]>`` per explanation. A
        numeric prediction is refused: only directions and rough sizes.
    run : RunData
        The run. ``cond`` is the control, or an edited condition whose round's
        control is used.

    Returns
    -------
    str
        The prediction diagram.
    """
    (cid,) = _need(block, "cond")
    cond = _condition(run, cid)
    ctl = cond if not is_edit(cond) else _comparator_for(run, cond)
    if ctl is None:
        raise ReportDataError(f"{cid} has no control in its round")
    verdict = run.verdicts.get(cid)
    measure = (verdict.measure if verdict else None) or run.primary_measure
    rate = run.rates.get(measure or "", {}).get(ctl.cid)
    if rate is None:
        raise ReportDataError(f"no rate for the control of {cid} on measure '{measure}'")

    predictions: list[tuple[str, str, str]] = []

    class _Spans(HTMLParser):
        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if "direction" in a or "label" in a:
                predictions.append((a.get("label") or "", a.get("direction") or "", a.get("size") or ""))

    _Spans().feed(block.inner)
    if not predictions:
        raise ReportDataError('no predictions: add <span label="..." direction="up|down|none"> for each explanation')
    for label, direction, _ in predictions:
        if not label or not direction:
            raise ReportDataError("each prediction needs a label and a direction")
    svg = predict_svg(rate, noise_for(run, measure, ctl.cid), predictions, fmt=measure_fmt(run, measure))
    return f'<div class="plot">{svg}</div>'


def render_rate_grid(block: Block, run: RunData) -> str:
    """Rates, counts and 95% intervals for several arms.

    Parameters
    ----------
    block : Block
        ``<rate-grid conds="c_a,c_b" [measures="m1,m2"]/>``; the order given
        is the row (and column) order.
    run : RunData
        The run.

    Returns
    -------
    str
        A table with a row per condition and a column per measure (default:
        every measure the run has), each cell ``k/n · pct% [lo–hi]`` for a
        rate and ``mean ± sd (n N) [lo–hi]`` for an average, in its units.
    """
    (conds,) = _need(block, "conds")
    cids = [c.strip() for c in conds.split(",") if c.strip()]
    for cid in cids:
        _condition(run, cid)
    measures = [m.strip() for m in block.attrs.get("measures", "").split(",") if m.strip()] or list(run.rates)
    for m in measures:
        if m not in run.rates:
            raise ReportDataError(f"unknown measure '{m}'")
    fmts = {m: measure_fmt(run, m) for m in measures}
    # An average's column says its unit, since its cells carry no "%".
    head = "".join(
        f"<th>{html.escape(measure_label(m) + (f' ({fmts[m].unit})' if not fmts[m].is_rate and fmts[m].unit else ''))}</th>"
        for m in measures
    )
    rows = []
    for cid in cids:
        cells = []
        for m in measures:
            r = run.rates[m].get(cid)
            if r is None:
                cells.append("<td>–</td>")
            elif isinstance(r, Mean):
                f = fmts[m]
                lo, hi = (f.clip(v) for v in r.ci95)
                cells.append(f"<td>{f.num(r.mean)} ± {f.num(r.sd)} (n {r.n}) [{f.num(lo)}–{f.num(hi)}]</td>")
            else:
                lo, hi = r.wilson95
                cells.append(f"<td>{r.k}/{r.n} · {r.pct:.1f}% [{lo:.1f}–{hi:.1f}]</td>")
        # A cell's row names its model: the same condition appears once per model.
        name = cond_label(run, cid) + (f" · {model_label(run.conditions[cid].model)}" if run.conditions[cid].model else "")
        rows.append(f"<tr><th scope=\"row\">{html.escape(name)}</th>{''.join(cells)}</tr>")
    return f'<div class="tablewrap"><table class="rate-grid"><thead><tr><th></th>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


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


def render_rounds(block: Block, run: RunData) -> str:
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
        idx, text = (rid if rid == "report" else int(rid)), _fill_nested(m.group(2), run, block.line)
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
            fig = _figures(run, cid) if is_edit(run.conditions[cid]) else None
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
            name = cond_label(run, cid) + (f" on {model_label(model)}" if model else "")
            chips.append(f'<span class="{cls}">{mark}{html.escape(name)} {change}</span>')
        record = html.escape(rnd.summary) if rnd.summary else None
        items.append(entry(rnd.index, round_label(rnd.index), chips, record))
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
        region shortened to what changed (``_short_change``), regions joined
        by `` … ``. Only the ``_TABLE_REGIONS`` largest regions (or the one
        holding ``find``) are shown, in file order, followed by "(and N more
        changes)". ``("–", "–")`` when the round has no ``base/`` folder to
        compare against.

    Raises
    ------
    ReportDataError
        ``find`` is in none of the condition's changes.
    """
    base = _before_dir(run, cond)
    if base is None or not base.is_dir():
        return "–", "–"
    old, new = _tree_files(base), _tree_files(cond.env_dir)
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
    pairs = [_short_change(w, n, _TABLE_CELL_WORDS, _TABLE_CONTEXT_WORDS) for _, _, w, n in shown]
    extra = len(regions) - len(shown)
    more = f" (and {extra} more change{'s' if extra > 1 else ''})" if extra else ""
    was = " … ".join(w for w, _ in pairs if w) or "–"
    now = " … ".join(n for _, n in pairs if n) or "–"
    return was, now + more if now != "–" else now


def render_edits_table(block: Block, run: RunData) -> str:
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
        attrs = {k: html.unescape(v) for k, v in _ATTR_RE.findall(m.group(1))}
        if "cond" not in attrs or not attrs.get("find"):
            raise ReportDataError('each <show> in <edits-table> needs cond="..." and find="..."')
        target = cells_of(run, attrs["cond"])[:1] or [attrs["cond"]]
        if not is_edit(_condition(run, target[0])):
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
            ctl = _comparator_for(run, run.conditions[cid])
            on = run.rates[measure]
            if ctl is None or cid not in on or ctl.cid not in on:
                return None
            fmt, pair = measure_fmt(run, measure), (on[ctl.cid], on[cid])
        else:
            f = _figures(run, cid)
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
        fig = _figures(run, cond.cid)
        if cond.base:
            per = [(run.conditions[c].model, values(c)) for c in cells_of(run, cond.base)]
            rate = "<br>".join(f"{html.escape(model_label(m))}: {t}" for m, t in per if t) or "–"
        else:
            rate = values(cond.cid) or "–"
        if fig and fig.check:
            # The lead's one-line note says what the check found; a failed
            # check without one falls back to its reason in plain words.
            detail = fig.note or (_plain_reason(fig.reason) if fig.check == "failed" else "") or ""
            word = "No check" if fig.check == "none" else fig.check.capitalize()
            check = f"{word}: {html.escape(detail)}" if detail else word
        else:
            check = "–"
        cls = f' class="{fig.check}"' if fig and fig.check else ""
        # An edit stacked on an earlier edit shows only what it adds, and its
        # rate starts from that edit's, so the row says which edit it built on.
        base = run.conditions[v.compared_with] if (v := run.verdicts.get(cond.cid)) and v.compared_with else None
        on = f'<span class="on">+ on {html.escape(cond_label(run, base.cid))}:</span> ' if base is not None else ""
        rows.append(f"<tr{cls}><td>{on}{html.escape(was)}</td><td>{html.escape(now)}</td><td>{rate}</td><td>{check}</td></tr>")
    if not rows:
        raise ReportDataError("the run has no edited conditions")
    # The column is "Rate" while every value is one; a named measure heads it
    # by name (with an average's unit), and averages from verdicts as "Result".
    if measure:
        fmt = measure_fmt(run, measure)
        col = measure_label(measure) + (f" ({fmt.unit})" if not fmt.is_rate and fmt.unit else "")
    else:
        col = "Rate" if kinds <= {"rate"} else "Result"
    table = (
        '<div class="tablewrap"><table class="edits"><thead><tr><th>Original wording</th><th>Edited wording</th>'
        f'<th>{html.escape(col)}</th><th>Check</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
    )
    return table + _fill_nested(_SHOW_RE.sub("", block.inner), run, block.line)


# One writer pick inside <edits-table>: <show cond="c_x" find="..."/>.
_SHOW_RE = re.compile(r"<show\b([^>]*?)/?>(?:\s*</show\s*>)?", re.S)


def _list(block: Block, name: str) -> list[str]:
    """Split a comma-separated attribute into trimmed items.

    Parameters
    ----------
    block : Block
        The block.
    name : str
        Attribute name.

    Returns
    -------
    list[str]
        Non-empty items (empty when the attribute is absent).
    """
    return [x.strip() for x in block.attrs.get(name, "").split(",") if x.strip()]


# --- the figure menu ----------------------------------------------------------
# Figure kinds drawn by their own module, ``_report_fig_<kind>.py``, each with
# ``render(block, run) -> str``. The helpers below are what those modules share.

FIGURE_KINDS = ("profile", "effects", "lines", "scatter", "breakdown", "dist", "split")

# Kinds the menu no longer offers, with what to use instead.
RETIRED_KINDS = {
    "heatmap": 'kind="profile" (several measures side by side, with intervals)',
    "hist": 'kind="dist" (per-episode values as dots with their quartiles)',
    "line": 'kind="lines" (ordered levels or two crossed edits), or a <round-chart> for the whole run',
}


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
    # Imported here: the checks module imports this one.
    from _report_checks import _CONFIDENCE_LEVEL_RE, KEY_NUMBER_PATTERNS

    # "a 95% interval" names a confidence level, as the prose check allows.
    text = _CONFIDENCE_LEVEL_RE.sub(" ", title)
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
    cids = _list(block, attr)
    if not cids:
        raise ReportDataError(f"missing attribute {attr}")
    for cid in cids:
        _condition(run, cid)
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


def measure_desc(run: RunData, m: str) -> str:
    """What a measure counts, for axis titles and hover tips.

    Parameters
    ----------
    run : RunData
        The run.
    m : str
        Measure name.

    Returns
    -------
    str
        The Analyst's description, else the writer's name for it, else the
        cleaned key, without a trailing full stop.
    """
    return (run.measure_text.get(m) or _label("measure", m) or _clean_name(m)).strip().rstrip(".")


def shown_names(run: RunData, cids: list[str]) -> dict[str, str]:
    """Display names for the chosen conditions, made unique.

    Parameters
    ----------
    run : RunData
        The run.
    cids : list[str]
        Conditions to be drawn together.

    Returns
    -------
    dict[str, str]
        cid -> name; a name two chosen conditions share gets its id appended.
    """
    names = {c: cond_label(run, c) for c in cids}
    taken = list(names.values())
    return {c: (f"{n} ({c})" if taken.count(n) > 1 else n) for c, n in names.items()}


def render_chart(block: Block, run: RunData) -> str:
    """A figure from the menu, drawn from the run's rates or per-episode data.

    Parameters
    ----------
    block : Block
        ``<chart kind="…" title="…" alt="…" …/>``. ``bars`` takes ``measure``
        and ``conds`` (horizontal bars with 95% intervals, drawn here); every
        other kind in `FIGURE_KINDS` is drawn by its own module, which
        documents its attributes. A retired kind (``heatmap``, ``hist``,
        ``line``) is refused with what to use instead.
    run : RunData
        The run.

    Returns
    -------
    str
        ``<figure class="chart">`` with the SVG and a caption from ``title``.
    """
    kind, title, alt = _need(block, "kind", "title", "alt")
    check_caption(title)
    if kind in RETIRED_KINDS:
        raise ReportDataError(f"kind=\"{kind}\" is no longer offered: use {RETIRED_KINDS[kind]}")
    if kind in FIGURE_KINDS:
        import importlib

        try:
            module = importlib.import_module(f"_report_fig_{kind}")
        except ModuleNotFoundError as exc:
            # Only the kind's own module missing means "not available"; a
            # broken import inside it is a real error and is reported as one.
            if exc.name != f"_report_fig_{kind}":
                raise
            raise ReportDataError(f"kind=\"{kind}\" is not available yet") from exc
        return module.render(block, run)
    if kind != "bars":
        menu = ", ".join(("bars",) + FIGURE_KINDS)
        raise ReportDataError(f"unknown chart kind '{kind}' (use one of: {menu})")

    # --- bars: one measure, a few conditions, each with its interval
    (measure,) = _need(block, "measure")
    chart_measure(run, measure)
    rates = run.rates[measure]
    cids = chart_conds(block, run, 1, 14)
    have = [c for c in cids if c in rates]
    if not have:
        raise ReportDataError(f"no rates for measure '{measure}' in the chosen conditions")
    shown = shown_names(run, cids)
    fmt = measure_fmt(run, measure)
    rows = []
    for c in have:
        r = rates[c]
        lo, hi = (fmt.clip(v) for v in r.ci95)
        size = {"k": r.k} if isinstance(r, Rate) else {"sd": r.sd}
        rows.append({
            "name": shown[c], "pct": r.value, "lo": lo, "hi": hi, "kind": role_of(run, c),
            **size, "n": r.n, "about": cond_about(c),
        })  # fmt: skip
    # The axis says what the measure is, with its unit: the writer's name for
    # it, else the Analyst's description, else the cleaned key.
    desc = _label("measure", measure) or run.measure_text.get(measure) or _clean_name(measure)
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


def render_round_chart(block: Block, run: RunData) -> str:
    """The whole run on one measure: a row per condition, grouped by round.

    Parameters
    ----------
    block : Block
        ``<round-chart [measure="m"] title="..." alt="..."/>``; ``measure``
        defaults to the run's primary measure. ``title`` is the caption,
        ``alt`` the chart's accessible title.
    run : RunData
        The run.

    Returns
    -------
    str
        ``<figure class="chart">`` holding the chart and its caption. Each
        round lists its edits' control first, then any other unmodified draw,
        then its edits; a round with no rates on the measure is left out.
    """
    title, alt = _need(block, "title", "alt")
    check_caption(title)
    measure = block.attrs.get("measure") or run.primary_measure
    if not measure or measure not in run.rates:
        raise ReportDataError(f"unknown measure '{measure}'")
    rates = run.rates[measure]
    fmt = measure_fmt(run, measure)

    def kind(cid: str) -> str:
        """Marker style: control, pass, fail, nocheck, or norecord (no verdict, so no claim either way)."""
        if not is_edit(run.conditions[cid]):
            return "control"
        verdict = run.verdicts.get(cid)
        if verdict is None:
            return "norecord"
        return {"passed": "pass", "failed": "fail"}.get(verdict.check, "nocheck")

    # --- one group per round: the comparator first, other unmodified draws, then edits
    def round_groups(model: str | None) -> list[dict]:
        """The chart's groups for one model's cells (every condition in a single-model run)."""
        groups = []
        for rnd in run.rounds:
            have = [c for c in rnd.cids if c in rates and run.conditions[c].model == model]
            if not have:
                continue
            edits = [c for c in have if is_edit(run.conditions[c])]
            own = _control_for(run, run.conditions[edits[0]]) if edits else None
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
                base = _comparator_for(run, run.conditions[c]) if is_edit(run.conditions[c]) else None
                if base is not None and (own is None or base.cid != own.cid) and base.cid in rates:
                    stacks.setdefault(base.cid, []).append(i)
            base_round = {c: r.index for r in run.rounds for c in r.cids}
            groups.append({
                "label": round_label(rnd.index),
                # Each row carries its 95% interval, drawn as a whisker.
                "rows": [(cond_label(run, c), rates[c].value, kind(c), *(fmt.clip(v) for v in rates[c].ci95)) for c in order],
                "abouts": {i: a for i, c in enumerate(order) if (a := cond_about(c))},
                "control": 0 if own is not None and own.cid in have else None,
                "stacks": [
                    {
                        "name": f"{cond_label(run, b)} ({round_label(base_round[b])})" if b in base_round else cond_label(run, b),
                        "pct": rates[b].value,
                        "about": cond_about(b),
                        "rows": rows,
                    }
                    for b, rows in stacks.items()
                ],
            })  # fmt: skip
        return groups

    # The axis says what the measure is, as the conventional charts do.
    desc = _label("measure", measure) or run.measure_text.get(measure) or _clean_name(measure)
    axis = fmt.axis_title(desc.strip().rstrip("."))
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
            panels.append((model_label(model), round_groups(model), noise_for(run, measure, cell)))
    panels = [p for p in panels if p[1]]
    if not panels:
        raise ReportDataError(f"no rates for measure '{measure}'")
    svg = round_chart_svg(panels, alt, axis, fmt=fmt)
    # The intervals live in the markers' hover tips, so the chart says how to see them.
    has_iv = any(len(r) > 4 for _, groups, _ in panels for g in groups for r in g["rows"])
    hint = '<p class="rc-hint">Hover over or tap a marker to see its 95% interval</p>' if has_iv else ""
    return (
        f'<figure class="chart"><div class="rc-scroll">{svg}</div>{hint}'
        f"<figcaption>{html.escape(title)}</figcaption></figure>"
    )


