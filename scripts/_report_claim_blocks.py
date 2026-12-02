"""The claim blocks of the HTML report: evidence cards and the plots and tables beside them.

Renderers for ``<claim>`` (an evidence card: heading, dot plot, check tag
and the writer's card, put in the page's fixed order), ``<predict-plot>``
and ``<rate-grid>``, with the figure records they read: one edited
condition's figures from its verdict and rates files (``figures``) and the
check's reasons in plain words. The round list and edits table are in
``_report_round_blocks``, the chart blocks in ``_report_chart_blocks``.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser

from _report_block_kit import (
    Block,
    FillContext,
    cells_of,
    comparator_for,
    cond_label,
    condition,
    fill_nested,
    measure_label,
    model_label,
    need,
    noise_for,
)
from _report_data import Mean, Rate, ReportDataError, RunData, is_edit
from _report_stats import MeasureFmt, measure_fmt
from _report_svg import dot_plot_svg, predict_svg


@dataclass
class _Figures:
    """One edited condition's figures: its check, its rate and its control's."""

    check: str | None  # "passed" / "failed" / "none" (no check run) / None when only rates are known
    control: Rate | Mean  # a Mean when the measure is an average (see RunData.info)
    edited: Rate | Mean
    reason: str | None = None
    note: str = ""
    kappa: float | None = None
    measure: str | None = None  # the measure both values are on; None means the run's primary measure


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
        control in its round). A verdict that names a measure or rate the run
        lacks is an error, never a silent fallback.
    """
    verdict = run.verdicts.get(cid)
    ctl = comparator_for(run, condition(run, cid))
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


def figures(run: RunData, cid: str) -> _Figures | None:
    """Best available figures for a condition: its verdict record, else its bare rates.

    Parameters
    ----------
    run : RunData
        The run.
    cid : str
        Edited condition id.

    Returns
    -------
    _Figures or None
        From ``_record_figures``; else the primary measure's rates with no
        check (an edit without a verdict); ``None`` when nothing is known.
    """
    if fig := _record_figures(run, cid):
        return fig
    ctl = comparator_for(run, condition(run, cid))
    rates = run.rates.get(run.primary_measure or "", {})
    if ctl is not None and cid in rates and ctl.cid in rates:
        return _Figures(None, rates[ctl.cid], rates[cid], measure=run.primary_measure)
    return None


# Claim attributes a writer once typed its figures into, for runs without
# verdict and rates files. That fallback is gone: the figures always come
# from the records, so these are refused with a reason.
_RETIRED_CLAIM_ATTRS = ("check", "k", "n", "ctl-k", "ctl-n", "kappa", "reason")


# The verdict record's failure reasons, as a reader should see them.
_REASONS = {
    "ambiguous": "ambiguous",
    "not_registered": "no sign the edit registered",
    "scanner_unreliable": "scanner not reliable enough",
}


def plain_reason(reason: str | None) -> str | None:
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


# Where each part of an evidence card goes, top to bottom: the heading, the
# control-against-edited line, the wording change (with the rates and "show
# text from" buttons beside it), the main text, further plots, then the
# transcript excerpts with any note on them.
_CARD_HEAD, _CARD_SETUP, _CARD_EDIT, _CARD_TEXT, _CARD_PLOTS, _CARD_QUOTES = range(6)
_CARD_PLOT_TAGS = {"chart", "rate-grid", "round-chart", "figure"}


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


def render_claim(block: Block, run: RunData, ctx: FillContext) -> str:
    """One claim row: heading, dot plot, check tag, and the writer's card.

    Parameters
    ----------
    block : Block
        ``<claim cond="c_xxxx"><h3>heading</h3>...</claim>``. Its figures,
        check and measure come from the condition's verdict record and the
        rates files; ``cond`` is its only attribute.
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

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
    (cid,) = need(block, "cond")
    typed = [a for a in _RETIRED_CLAIM_ATTRS if a in block.attrs]
    if typed:
        raise ReportDataError(
            f"a claim takes only cond, not {', '.join(typed)}: its figures and check come from the run's "
            "verdict and rates files"
        )
    # A multi-model run's claim names the condition and shows each model's
    # cell; a single-model run's names the condition itself.
    cells = [] if cid in run.conditions else cells_of(run, cid)
    cond = condition(run, cells[0] if cells else cid)
    if not is_edit(cond):
        raise ReportDataError(f"{cid} is a {cond.role} condition; a claim is about an edited condition")
    if cells:
        per_model = [(model_label(run.conditions[c].model, ctx), _record_figures(run, c), c) for c in cells]
        missing = [c for _, f, c in per_model if f is None]
        if missing:
            raise ReportDataError(f"no rates for {', '.join(missing)} and its control")
        fig = per_model[0][1]
    else:
        fig = _record_figures(run, cid)
        if fig is None:
            raise ReportDataError(
                f"no verdict record for {cid} (or no control in its round): a claim's figures come from the "
                "run's verdict and rates files"
            )
        per_model = [(None, fig, cid)]

    # --- the writer's card: heading to the row, the rest to the body. While
    # it fills, the claim's measure is the default for the values inside it.
    # The nested fill starts from this context, so the card's blocks see both.
    outer = (ctx.claim_measure, ctx.claim_base)
    verdict = run.verdicts.get(cells[0] if cells else cid)
    ctx.claim_measure = fig.measure
    # A cell's comparator is one model's; values in a multi-model card name their cells.
    ctx.claim_base = verdict.compared_with if verdict is not None and not cells else None
    try:
        inner = fill_nested(_order_card(block.inner), run, block.line, ctx)
    finally:
        ctx.claim_measure, ctx.claim_base = outer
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
        f'<li class="claim{" failed" if failed else ""} is-open">'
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
    hints = [t for t in (plain_reason(fig.reason), f"κ {fig.kappa:.2f}" if fig.kappa is not None else None) if t]
    title = f' title="{html.escape("; ".join(hints), quote=True)}"' if hints else ""
    tag, label = {"none": ("none", "no check"), "failed": ("failed", "check failed")}.get(fig.check, ("passed", "check passed"))
    return f'<span class="tag {tag}"{title}>{label}</span>'


def render_predict_plot(block: Block, run: RunData, ctx: FillContext) -> str:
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
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        The prediction diagram.
    """
    (cid,) = need(block, "cond")
    cond = condition(run, cid)
    ctl = cond if not is_edit(cond) else comparator_for(run, cond)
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


def render_rate_grid(block: Block, run: RunData, ctx: FillContext) -> str:
    """Rates, counts and 95% intervals for several arms.

    Parameters
    ----------
    block : Block
        ``<rate-grid conds="c_a,c_b" [measures="m1,m2"]/>``; the order given
        is the row (and column) order.
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        A table with a row per condition and a column per measure (default:
        every measure the run has), each cell ``k/n · pct% [lo–hi]`` for a
        rate and ``mean ± sd (n N) [lo–hi]`` for an average, in its units.
    """
    (conds,) = need(block, "conds")
    cids = [c.strip() for c in conds.split(",") if c.strip()]
    for cid in cids:
        condition(run, cid)
    measures = [m.strip() for m in block.attrs.get("measures", "").split(",") if m.strip()] or list(run.rates)
    for m in measures:
        if m not in run.rates:
            raise ReportDataError(f"unknown measure '{m}'")
    fmts = {m: measure_fmt(run, m) for m in measures}
    # An average's column says its unit, since its cells carry no "%".
    head = "".join(
        f"<th>{html.escape(measure_label(m, ctx) + (f' ({fmts[m].unit})' if not fmts[m].is_rate and fmts[m].unit else ''))}</th>"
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
        name = cond_label(run, cid, ctx) + (f" · {model_label(run.conditions[cid].model, ctx)}" if run.conditions[cid].model else "")
        rows.append(f"<tr><th scope=\"row\">{html.escape(name)}</th>{''.join(cells)}</tr>")
    return f'<div class="tablewrap"><table class="rate-grid"><thead><tr><th></th>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
