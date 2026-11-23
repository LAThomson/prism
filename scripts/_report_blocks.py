"""Page source parsing and the text blocks of the HTML report.

The Reporter writes a page source: HTML prose with custom-element "data
blocks" (spec section 5.3). ``fill`` replaces each block with markup built from
the run's data, so every figure, quote and final answer is exact. Writer prose
outside the blocks passes through byte for byte. Renderers for the other
blocks (claims, plots, charts) register themselves in ``RENDERERS`` from later
modules; a known block with no renderer yet is left in place untouched.
"""

from __future__ import annotations

import difflib
import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable

from _report_data import CHECKS, Condition, Rate, ReportDataError, RunData
from _report_logs import get_sample
from _report_charts import KINDS, chart_svg
from _report_svg import dot_plot_svg, predict_svg

# The blocks of spec 5.3, plus the named-value block ``v``.
BLOCK_TAGS = frozenset(
    {
        "v", "run-facts", "claim", "edit-text", "excerpt", "env-quote", "rate-plot", "rate-grid",
        "rounds", "edits-table", "cost-table", "chart", "proposed-edit", "predict-plot",
    }
)  # fmt: skip

# Blocks that never carry content: `<v k="noise">` needs no closing tag.
_VOID_BLOCKS = frozenset({"v"})

# Ordinary HTML (and the inline-SVG subset charts use) the writer may use.
# Anything else is taken to be a misspelt block name.
_HTML_TAGS = frozenset(
    """a abbr article aside b bdi bdo blockquote body br button caption cite code col colgroup dd del details
    dfn div dl dt em figcaption figure footer h1 h2 h3 h4 h5 h6 head header hr html i img ins kbd li main mark
    nav ol p pre q s samp section small span strong sub summary sup table tbody td tfoot th thead time title tr
    u ul var wbr style script svg g path line rect circle text polyline polygon defs desc""".split()
)  # fmt: skip

# Characters of context shown either side of a highlighted phrase.
_CONTEXT_CHARS = 260


@dataclass
class Block:
    """One data block found in the page source."""

    tag: str
    attrs: dict[str, str]
    inner: str
    line: int


@dataclass
class FillResult:
    """The filled page and what went wrong while filling it."""

    html: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# --- parsing ---------------------------------------------------------------


def parse_page_source(text: str) -> tuple[str, list[str]]:
    """Clean the Reporter's reply into a page source and check its blocks.

    Parameters
    ----------
    text : str
        The Reporter's reply: usually a ``### Page source`` heading and a
        fenced html block, possibly with chat around them.

    Returns
    -------
    tuple[str, list[str]]
        The source with heading, fence and chatter removed, and the errors
        found in it (unclosed blocks, unknown tags).
    """
    body = text
    # The page is whatever follows the heading; before it is chatter.
    m = re.search(r"^#+\s*page source\s*$", body, flags=re.I | re.M)
    if m:
        body = body[m.end() :]
    # Take the contents of the first fenced block, if there is one.
    fence = re.search(r"^```[a-z]*[ \t]*\n", body, flags=re.M)
    if fence and (m or body[: fence.start()].strip() == ""):
        rest = body[fence.end() :]
        close = re.search(r"^```[ \t]*$", rest, flags=re.M)
        body = rest[: close.start()] if close else rest
    source = body.strip()
    _, errors = _scan(source)
    return source, errors


class _Scanner(HTMLParser):
    """Finds the outermost data blocks, with their source offsets."""

    def __init__(self, source: str):
        super().__init__(convert_charrefs=False)
        self.source = source
        # Offset of the start of every line, to turn (line, col) into an offset.
        self.line_starts = [0]
        for m in re.finditer("\n", source):
            self.line_starts.append(m.end())
        self.spans: list[tuple[int, int, Block]] = []
        self.errors: list[str] = []
        # The block being read: (start offset, tag, attrs, inner start, line).
        self.open: tuple[int, str, dict[str, str], int, int] | None = None
        self._depth = 0

    def _offset(self) -> int:
        line, col = self.getpos()
        return self.line_starts[line - 1] + col

    def handle_starttag(self, tag, attrs, selfclosing=False):
        if tag not in BLOCK_TAGS and tag not in _HTML_TAGS:
            self.errors.append(f"line {self.getpos()[0]}: unknown block <{tag}>")
        if tag not in BLOCK_TAGS:
            return
        start = self._offset()
        end = start + len(self.get_starttag_text() or "")
        line = self.getpos()[0]
        a = {k: (v if v is not None else "") for k, v in attrs}
        if self.open is not None:
            # Nested same-name blocks keep the outer one open until balanced.
            if tag == self.open[1] and not selfclosing and tag not in _VOID_BLOCKS:
                self._depth += 1
            return
        if selfclosing or tag in _VOID_BLOCKS:
            self.spans.append((start, end, Block(tag, a, "", line)))
        else:
            self.open, self._depth = (start, tag, a, end, line), 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs, selfclosing=True)

    def handle_endtag(self, tag):
        if self.open is None or tag != self.open[1]:
            return
        self._depth -= 1
        if self._depth == 0:
            start, _, a, inner_start, line = self.open
            tag_start = self._offset()
            end = self.source.index(">", tag_start) + 1
            self.spans.append((start, end, Block(tag, a, self.source[inner_start:tag_start], line)))
            self.open = None


def _scan(source: str) -> tuple[list[tuple[int, int, Block]], list[str]]:
    """Locate the outermost blocks in a page source.

    Parameters
    ----------
    source : str
        Cleaned page source.

    Returns
    -------
    tuple[list[tuple[int, int, Block]], list[str]]
        (start offset, end offset, block) for each block, in source order, and
        the errors found (unclosed blocks, unknown tags).
    """
    scanner = _Scanner(source)
    scanner.feed(source)
    scanner.close()
    errors = scanner.errors
    if scanner.open is not None:
        errors.append(f"line {scanner.open[4]}: <{scanner.open[1]}> is unclosed")
    return scanner.spans, errors


# --- helpers shared by the renderers --------------------------------------


def _need(block: Block, *names: str) -> list[str]:
    """Fetch required attributes, failing with a clear message.

    Parameters
    ----------
    block : Block
        The block.
    *names : str
        Attribute names that must be present.

    Returns
    -------
    list[str]
        Their values, in order.
    """
    missing = [n for n in names if not block.attrs.get(n)]
    if missing:
        raise ReportDataError(f"missing attribute {', '.join(missing)}")
    return [block.attrs[n] for n in names]


def _condition(run: RunData, cid: str):
    """Look up a condition by id.

    Parameters
    ----------
    run : RunData
        The run.
    cid : str
        Real condition id.

    Returns
    -------
    Condition
        The condition.
    """
    if cid not in run.conditions:
        raise ReportDataError(f"unknown condition '{cid}'")
    return run.conditions[cid]


def _highlight(text: str, find: str) -> str:
    """Escape a window of text around the first match, with the match marked.

    Parameters
    ----------
    text : str
        The full text; must contain ``find``.
    find : str
        Phrase to highlight, matched exactly.

    Returns
    -------
    str
        Escaped html: ``...before <mark>phrase</mark> after...``.
    """
    i = text.index(find)
    lo, hi = max(0, i - _CONTEXT_CHARS), min(len(text), i + len(find) + _CONTEXT_CHARS)
    head = "…" if lo else ""
    tail = "…" if hi < len(text) else ""
    return f"{head}{html.escape(text[lo:i])}<mark>{html.escape(find)}</mark>{html.escape(text[i + len(find) : hi])}{tail}"


def _base_dir(run: RunData) -> Path:
    """The environment as it stood before the edits: the latest round's ``base/``.

    Parameters
    ----------
    run : RunData
        The run.

    Returns
    -------
    Path
        The folder; falls back to the frozen baseline's environment.
    """
    for rnd in reversed(run.rounds):
        if (rnd.folder / "base").is_dir():
            return rnd.folder / "base"
    for cond in run.conditions.values():
        if cond.role == "frozen_baseline" and cond.env_dir:
            return cond.env_dir
    raise ReportDataError("the run has no base environment folder")


def _read_base_file(run: RunData, file: str) -> str:
    """Read one file of the base environment.

    Parameters
    ----------
    run : RunData
        The run.
    file : str
        Path relative to the environment root.

    Returns
    -------
    str
        The file's text.
    """
    base = _base_dir(run).resolve()
    path = (base / file).resolve()
    # Writer-supplied path: never let it leave the environment folder.
    if base not in path.parents or not path.is_file():
        raise ReportDataError(f"no file '{file}' in the base environment")
    return path.read_text(errors="replace")


# --- renderers --------------------------------------------------------------


def render_v(block: Block, run: RunData) -> str:
    """A named run value: rate, noise, n, kappa or cost.

    Parameters
    ----------
    block : Block
        ``<v k="rate|noise|n|kappa|cost" cond="..." [measure="..."]/>``.
    run : RunData
        The run.

    Returns
    -------
    str
        The formatted figure, e.g. ``5.3%``, ``15.0 points``, ``38``,
        ``0.90``, ``$1.50``.
    """
    (k,) = _need(block, "k")
    if k == "noise":
        if run.noise is None:
            raise ReportDataError("the run has no noise band (fewer than two unmodified draws)")
        return f"{run.noise:.1f} points"
    if k == "cost":
        total = run.spend.get("total_cost_usd")
        if total is None:
            raise ReportDataError("the run has no spend data")
        return f"${total:.2f}"
    if k not in ("rate", "n", "kappa"):
        raise ReportDataError(f"unknown value kind '{k}'")
    (cid,) = _need(block, "cond")
    _condition(run, cid)
    if k == "kappa":
        verdict = run.verdicts.get(cid)
        if verdict is None or verdict.kappa is None:
            raise ReportDataError(f"no kappa recorded for {cid}")
        return f"{verdict.kappa:.2f}"
    measure = block.attrs.get("measure") or run.primary_measure
    rate = run.rates.get(measure or "", {}).get(cid)
    if rate is None:
        raise ReportDataError(f"no rate for {cid} on measure '{measure}'")
    return f"{rate.pct:.1f}%" if k == "rate" else str(rate.n)


_PROVIDERS = {"openrouter": "OpenRouter", "openai": "OpenAI", "anthropic": "Anthropic", "google": "Google"}


def _log_headers(run: RunData) -> list:
    """Header-only eval logs of every condition, for model, task and dates.

    Parameters
    ----------
    run : RunData
        The run.

    Returns
    -------
    list
        ``EvalLog`` headers; unreadable logs are skipped.
    """
    from inspect_ai.log import read_eval_log

    headers = []
    for cond in run.conditions.values():
        for path in cond.log_paths:
            try:
                headers.append(read_eval_log(str(path), header_only=True))
            except Exception:  # noqa: BLE001 - a facts line should survive one bad log
                continue
    return headers


def _date_range(stamps: list[str]) -> str:
    """Format ISO timestamps as a range like ``27-28 Oct 2026``.

    Parameters
    ----------
    stamps : list[str]
        ISO-8601 timestamps.

    Returns
    -------
    str
        Earliest to latest date; "" when there are none.
    """
    from datetime import datetime

    days = sorted(datetime.fromisoformat(t) for t in stamps if t)
    if not days:
        return ""
    lo, hi = days[0], days[-1]
    if (lo.year, lo.month, lo.day) == (hi.year, hi.month, hi.day):
        return f"{lo.day} {lo:%b %Y}"
    if (lo.year, lo.month) == (hi.year, hi.month):
        return f"{lo.day}–{hi.day} {lo:%b %Y}"
    return f"{lo.day} {lo:%b %Y} – {hi.day} {hi:%b %Y}"


def render_run_facts(block: Block, run: RunData) -> str:
    """The run's facts line: model, serving route, eval, dates and cost.

    Parameters
    ----------
    block : Block
        ``<run-facts/>``.
    run : RunData
        The run. Model, eval and dates come from the logs' headers; the route
        is the model id's provider prefix; cost is the spend total.

    Returns
    -------
    str
        A ``div.run-facts`` of labelled items. Cost carries a ``<details>``
        breakdown and a note that the lead is priced at API rates (which
        overstates the cost when the lead ran on a subscription). Items whose
        source is missing are left out.
    """
    headers = _log_headers(run)
    facts: list[tuple[str, str]] = []
    if headers:
        model = headers[0].eval.model
        facts.append(("Model", model))
        if "/" in model:
            prefix = model.split("/")[0]
            facts.append(("Route", _PROVIDERS.get(prefix.lower(), prefix)))
        facts.append(("Eval", headers[0].eval.task))
        if dates := _date_range([h.eval.created for h in headers]):
            facts.append(("Dates", dates))
    items = "".join(f"<span><b>{html.escape(k)}</b> {html.escape(v)}</span>" for k, v in facts)

    spend = run.spend
    if "total_cost_usd" in spend:
        parts = [
            ("Lead", (spend.get("lead") or {}).get("total_cost_usd")),
            ("Helpers", (spend.get("subagents") or {}).get("total_cost_usd")),
            ("Evals", (spend.get("evals") or {}).get("total_cost_usd")),
        ]
        rows = "".join(f"<li>{k}: ${v:.2f}</li>" for k, v in parts if v is not None)
        items += (
            f'<span><b>Cost</b> <details class="cost-breakdown"><summary>${spend["total_cost_usd"]:.2f}</summary>'
            f"<ul>{rows}</ul><p>The lead is priced at API rates, which overstates the cost "
            "when it ran on a subscription.</p></details></span>"
        )
    return f'<div class="run-facts">{items}</div>'


def _tree_files(root: Path) -> dict[str, Path]:
    """Map relative path to file for every file under a folder.

    Parameters
    ----------
    root : Path
        Folder to walk.

    Returns
    -------
    dict[str, Path]
        Posix relative path to absolute path.
    """
    return {p.relative_to(root).as_posix(): p for p in sorted(root.rglob("*")) if p.is_file()}


def _diff_spans(old: str, new: str) -> str:
    """Render a line diff as control and edited spans, unchanged lines elided.

    Parameters
    ----------
    old : str
        Control text.
    new : str
        Edited text.

    Returns
    -------
    str
        Escaped html; each changed region is a ``v-ctl`` then a ``v-ed`` span,
        regions separated by ``<br>…<br>``.
    """
    a, b = old.splitlines(), new.splitlines()
    parts = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        ctl, ed = "\n".join(a[i1:i2]), "\n".join(b[j1:j2])
        parts.append(
            (f'<span class="v-ctl">{html.escape(ctl)}</span>' if ctl else "")
            + (f'<span class="v-ed">{html.escape(ed)}</span>' if ed else "")
        )
    return "<br>…<br>".join(parts)


def _draft_diff(run: RunData, cid: str) -> str:
    """Fallback: the newest ``requests/drafts`` diff file naming the condition.

    Parameters
    ----------
    run : RunData
        The run.
    cid : str
        Condition id.

    Returns
    -------
    str
        Rendered spans from the diff's ``-`` and ``+`` lines.
    """
    files = sorted((run.inv / "requests" / "drafts").glob(f"*{cid}*.diff"), key=lambda p: p.stat().st_mtime)
    if not files:
        raise ReportDataError(f"no base folder and no draft diff for {cid}")
    lines = files[-1].read_text(errors="replace").splitlines()
    old = [ln[1:] for ln in lines if ln.startswith("-") and not ln.startswith("---")]
    new = [ln[1:] for ln in lines if ln.startswith("+") and not ln.startswith("+++")]
    return _diff_spans("\n".join(old), "\n".join(new))


def render_edit_text(block: Block, run: RunData) -> str:
    """A condition's wording change against base.

    Parameters
    ----------
    block : Block
        ``<edit-text cond="c_xxxx" [file="..."]>``; ``file`` limits the diff
        to one file.
    run : RunData
        The run.

    Returns
    -------
    str
        One ``div.vdiff`` per changed file. Taken from the environment trees
        (base against the condition); draft diff files are only a fallback
        when the round has no ``base/`` folder, since drafts go stale.
    """
    (cid,) = _need(block, "cond")
    cond = _condition(run, cid)
    base = cond.env_dir.parent / "base" if cond.env_dir else None
    if base is None or not base.is_dir():
        return f'<div class="diff vdiff">{_draft_diff(run, cid)}</div>'
    old, new = _tree_files(base), _tree_files(cond.env_dir)
    only = block.attrs.get("file")
    out = []
    for rel in sorted(set(old) | set(new)):
        if only and rel != only:
            continue
        a = old[rel].read_text(errors="replace") if rel in old else ""
        b = new[rel].read_text(errors="replace") if rel in new else ""
        if a != b:
            out.append(f'<div class="diff vdiff"><span class="s">{html.escape(rel)}</span>{_diff_spans(a, b)}</div>')
    if not out:
        raise ReportDataError(f"{cid} has no file changes against base" + (f" in '{only}'" if only else ""))
    return "".join(out)


def render_env_quote(block: Block, run: RunData) -> str:
    """A highlighted quote from a base environment file.

    Parameters
    ----------
    block : Block
        ``<env-quote file="..." find="..."></env-quote>``.
    run : RunData
        The run.

    Returns
    -------
    str
        A ``div.doc`` with the file name and the phrase highlighted in context.
    """
    file, find = _need(block, "file", "find")
    text = _read_base_file(run, file)
    if find not in text:
        raise ReportDataError(f"phrase not found in {file}: '{find}'")
    return f'<div class="doc"><span class="s">{html.escape(file)}</span>{_highlight(text, find)}</div>'


def render_excerpt(block: Block, run: RunData) -> str:
    """A highlighted passage from one episode, labelled from the log.

    Parameters
    ----------
    block : Block
        ``<excerpt sample="c_xxxx[/id]/epoch" find="..."></excerpt>``.
    run : RunData
        The run.

    Returns
    -------
    str
        A ``div.rs`` box: label ``Control|Edited · episode N · final answer X``
        (answer from the log, never the writer), the highlighted passage, and
        the Inspect link with the log file and sample id as visible text.
    """
    ref, find = _need(block, "sample", "find")
    s = get_sample(run, ref)
    # Prefer the model's reasoning; fall back to the whole transcript.
    source = next((t for t in (s.reasoning, s.text) if find in t), None)
    if source is None:
        raise ReportDataError(f"phrase not found in {ref}: '{find}'")
    who, cls = ("Edited", "ed") if run.conditions[s.cid].role == "variant" else ("Control", "ctl")
    label = f'{who} · episode {s.epoch} · <span class="ans">final answer {html.escape(s.final_answer)}</span>'
    where = f"{html.escape(s.log_path.name)} · sample {html.escape(s.sample_id)}"
    link = f'<a class="open-log" data-href="{html.escape(s.inspect_href, quote=True)}">Open in Inspect</a>'
    return (
        f'<div class="rs {cls}" tabindex="0"><span class="s"><span>{label}</span>{link}'
        f'<span class="where">{where}</span></span><q>{_highlight(source, find)}</q></div>'
    )


def render_proposed_edit(block: Block, run: RunData) -> str:
    """A wording change proposed but not run.

    Parameters
    ----------
    block : Block
        ``<proposed-edit file="..." find="...">replacement</proposed-edit>``.
    run : RunData
        The run.

    Returns
    -------
    str
        A ``div.vdiff``: the original wording (verified present in the base
        file) against the writer's replacement, marked "proposed, not run".
    """
    file, find = _need(block, "file", "find")
    if find not in _read_base_file(run, file):
        raise ReportDataError(f"original wording not found in {file}: '{find}'")
    return (
        f'<div class="diff vdiff proposed"><span class="s">{html.escape(file)} · proposed, not run</span>'
        f'<span class="v-ctl">{html.escape(find)}</span><span class="v-ed">{block.inner}</span></div>'
    )


def render_cost_table(block: Block, run: RunData) -> str:
    """The spend broken down by part.

    Parameters
    ----------
    block : Block
        ``<cost-table/>``.
    run : RunData
        The run; ``spend`` is ``spend.py --json`` output.

    Returns
    -------
    str
        A table of sub-agents, lead, evals, analyst scans and the total.
    """
    spend = run.spend
    if "total_cost_usd" not in spend:
        raise ReportDataError("the run has no spend data")
    parts = [
        ("Sub-agents", "subagents"),
        ("Lead (at API prices)", "lead"),
        ("Evals", "evals"),
        ("Analyst scans", "analyst_calls"),
    ]
    rows = "".join(
        f"<tr><td>{label}</td><td>${spend[key]['total_cost_usd']:.2f}</td></tr>"
        for label, key in parts
        # A part without a total is skipped, not a crash.
        if isinstance(spend.get(key), dict) and spend[key].get("total_cost_usd") is not None
    )
    rows += f"<tr><td>Total</td><td>${spend['total_cost_usd']:.2f}</td></tr>"
    return f'<table class="cost-table"><tbody>{rows}</tbody></table>'


# --- claims, plots and tables -----------------------------------------------

@dataclass
class _FillContext:
    """State of one top-level ``fill`` call, shared by the blocks it fills.

    ``errors`` is the error list nested blocks report into (so a block inside
    a claim fails loudly too); ``transcribed`` holds the figures taken from
    the page's own claim attributes, found by a pre-scan so block order does
    not matter. It lives only while that ``fill`` runs.
    """

    errors: list[str]
    transcribed: dict[str, "_Figures"] = field(default_factory=dict)


_CTX: _FillContext | None = None


def _fill_nested(text: str, run: RunData, line: int) -> str:
    """Fill the data blocks inside a block's inner html.

    Parameters
    ----------
    text : str
        Inner html of the outer block, possibly holding ``<v>``, ``<excerpt>``
        and other blocks.
    run : RunData
        The run.
    line : int
        Source line of the outer block's opening tag; nested error lines are
        shifted to be page-relative.

    Returns
    -------
    str
        The html with every nested block filled. Their errors go to the
        enclosing ``fill`` call's error list.
    """
    res = fill(text, run)
    if _CTX is not None:
        for err in res.errors:
            err = re.sub(r"^line (\d+)", lambda m: f"line {int(m[1]) + line - 1}", err)
            if err not in _CTX.errors:  # scan errors were already reported by the outer pass
                _CTX.errors.append(err)
    return res.html


@dataclass
class _Figures:
    """One edited condition's figures: its check, its rate and its control's."""

    check: str | None  # "passed" / "failed" / "none" (no check run) / None when only rates are known
    control: Rate
    edited: Rate
    reason: str | None = None
    note: str = ""
    kappa: float | None = None


def _control_for(run: RunData, cond: Condition) -> Condition | None:
    """The control condition that ran in the same round.

    Parameters
    ----------
    run : RunData
        The run.
    cond : Condition
        An edited condition.

    Returns
    -------
    Condition or None
        The first ``control``-role condition of that round, if any.
    """
    return next((c for c in run.conditions.values() if c.role == "control" and c.iteration == cond.iteration), None)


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
    ctl = _control_for(run, _condition(run, cid))
    if verdict is None or ctl is None:
        return None
    measure = verdict.measure or run.primary_measure or ""
    if measure not in run.rates:
        raise ReportDataError(f"unknown measure '{measure}' in the verdict for {cid}")
    rates = run.rates[measure]
    for who in (cid, ctl.cid):
        if who not in rates:
            raise ReportDataError(f"no rate for {who} on measure '{measure}'")
    return _Figures(verdict.check, rates[ctl.cid], rates[cid], verdict.reason, verdict.note, verdict.kappa)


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
    if _CTX is not None and (fig := _CTX.transcribed.get(cid)):
        return fig
    ctl = _control_for(run, _condition(run, cid))
    rates = run.rates.get(run.primary_measure or "", {})
    if ctl is not None and cid in rates and ctl.cid in rates:
        return _Figures(None, rates[ctl.cid], rates[cid])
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
        check, a neutral "no check".
        The heading goes in the row, the rest of the writer's html (nested
        blocks filled) in ``.claim-body`` with the full dot plot after the
        last wording diff, or the first paragraph if there is none.
    """
    (cid,) = _need(block, "cond")
    cond = _condition(run, cid)
    if cond.role != "variant":
        raise ReportDataError(f"{cid} is a {cond.role} condition; a claim is about an edited condition")
    fig = _record_figures(run, cid)
    source = "records"
    if fig is None:
        fig, source = _transcribed_figures(block), "transcribed"

    # --- the writer's card: heading to the row, the rest to the body
    inner = _fill_nested(block.inner, run, block.line)
    m = re.match(r"\s*<h([1-6])\b[^>]*>(.*?)</h\1>", inner, flags=re.S)
    if m is None:
        raise ReportDataError("a claim must start with a heading, e.g. <h3>what the evidence shows</h3>")
    heading, body = m.group(2), inner[m.end() :]
    failed = fig.check == "failed"
    plot = (
        '<div class="side2"><div class="plot">'
        + dot_plot_svg(fig.control, fig.edited, run.noise, hollow=failed)
        + '</div><div class="vf-slot"></div></div>'
    )
    diffs = list(re.finditer(r'<div class="diff vdiff[^"]*">.*?</div>', body, flags=re.S))
    first_p = re.search(r"</p>", body)
    at = diffs[-1].end() if diffs else first_p.end() if first_p else 0
    body = body[:at] + plot + body[at:]

    # Only a transcribed claim is recorded, and only once it has filled cleanly.
    if source == "transcribed" and cid not in run.transcribed:
        run.transcribed.append(cid)

    hints = [t for t in (fig.reason, f"κ {fig.kappa:.2f}" if fig.kappa is not None else None) if t]
    title = f' title="{html.escape("; ".join(hints), quote=True)}"' if hints else ""
    # A claim with no check gets a neutral tag: neither dimmed like a failed
    # check nor credited as passed.
    tag, label = ("none", "no check") if fig.check == "none" else ("failed", "check failed") if failed else ("passed", "check passed")
    return (
        f'<li class="claim{" failed" if failed else ""} is-open" data-source="{source}">'
        f'<button type="button" class="claim-row" aria-expanded="true"><span class="chev">▸</span>'
        f'<span class="ch">{heading}</span>'
        f'<span class="plot" data-small>{dot_plot_svg(fig.control, fig.edited, run.noise, small=True, hollow=failed)}</span>'
        f'<span class="tag {tag}"{title}>{label}</span></button>'
        f'<div class="claim-body">{body}</div></li>'
    )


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
    return f'<div class="plot">{dot_plot_svg(fig.control, fig.edited, run.noise, hollow=fig.check == "failed")}</div>'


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
    ctl = cond if cond.role in ("control", "frozen_baseline") else _control_for(run, cond)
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
                predictions.append((a.get("label") or "", a.get("direction") or "", a.get("size") or "large"))

    _Spans().feed(block.inner)
    if not predictions:
        raise ReportDataError('no predictions: add <span label="..." direction="up|down|none"> for each explanation')
    for label, direction, _ in predictions:
        if not label or not direction:
            raise ReportDataError("each prediction needs a label and a direction")
    return f'<div class="plot">{predict_svg(rate, run.noise, predictions)}</div>'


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
        every measure the run has), each cell ``k/n · pct% [lo–hi]``.
    """
    (conds,) = _need(block, "conds")
    cids = [c.strip() for c in conds.split(",") if c.strip()]
    for cid in cids:
        _condition(run, cid)
    measures = [m.strip() for m in block.attrs.get("measures", "").split(",") if m.strip()] or list(run.rates)
    for m in measures:
        if m not in run.rates:
            raise ReportDataError(f"unknown measure '{m}'")
    head = "".join(f"<th>{html.escape(m)}</th>" for m in measures)
    rows = []
    for cid in cids:
        cells = []
        for m in measures:
            r = run.rates[m].get(cid)
            lo, hi = r.wilson95 if r else (0, 0)
            cells.append(f"<td>{r.k}/{r.n} · {r.pct:.1f}% [{lo:.1f}–{hi:.1f}]</td>" if r else "<td>–</td>")
        rows.append(f"<tr><th scope=\"row\">{html.escape(run.conditions[cid].name)}</th>{''.join(cells)}</tr>")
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
        ``<rounds>`` holding the writer's notes as ``<p round="N">`` (a round
        summary, used when the verdict record has none) and ``<p round="N"
        severity="major|minor">`` (a problem note).
    run : RunData
        The run.

    Returns
    -------
    str
        An ``ol.rounds``. Chips show each edited condition's check and its
        rate change against the round's control.
    """
    indexes = {r.index for r in run.rounds}
    summaries: dict[int, str] = {}
    problems: dict[int, list[tuple[str, str]]] = {}
    for m in re.finditer(r"<p\b([^>]*)>(.*?)</p>", block.inner, flags=re.S):
        attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', m.group(1)))
        if not attrs.get("round", "").isdigit() or int(attrs["round"]) not in indexes:
            raise ReportDataError(f"note needs round=\"N\" naming a round of this run (got '{attrs.get('round', '')}')")
        idx, text = int(attrs["round"]), _fill_nested(m.group(2), run, block.line)
        if "severity" in attrs:
            if attrs["severity"] not in ("major", "minor"):
                raise ReportDataError(f"severity must be major or minor, not '{attrs['severity']}'")
            problems.setdefault(idx, []).append((attrs["severity"], text))
        else:
            summaries[idx] = text

    items = []
    for rnd in run.rounds:
        chips = []
        for cid in rnd.cids:
            cond = run.conditions[cid]
            fig = _figures(run, cid) if cond.role == "variant" else None
            if fig is None:
                continue
            # A no-check chip is neutral and unmarked, like one with rates only
            cls = {"passed": "chip pass", "failed": "chip fail", "none": "chip none"}.get(fig.check or "", "chip")
            mark = {"passed": "✓ ", "failed": "✗ "}.get(fig.check or "", "")
            change = f"{fig.control.pct:.1f}→{fig.edited.pct:.1f}% ({_signed(fig.edited.pct - fig.control.pct)})"
            chips.append(f'<span class="{cls}">{mark}{html.escape(cond.name.replace("_", " "))} {change}</span>')
        label = "Start" if rnd.index == 0 else f"Round {rnd.index}"
        summary = html.escape(rnd.summary) if rnd.summary else summaries.get(rnd.index)
        ro = f'<p class="ro">{summary}</p>' if summary else ""
        probs = "".join(
            f'<p class="prob {sev}">{"!" if sev == "major" else "~"} {text}</p>' for sev, text in problems.get(rnd.index, [])
        )
        items.append(f'<li class="round"><div class="rh"><span class="rn">{label}</span><span class="chips">{"".join(chips)}</span></div>{ro}{probs}</li>')
    no_check = any('class="chip none"' in item for item in items)
    key = (
        f'<p class="rounds-key">Edits: ✓ check passed · ✗ check failed{" · no mark: no check" if no_check else ""}. '
        "Problems: ~ minor · ! weakened or voided a result</p>"
    )
    return f'<ol class="rounds">{"".join(items)}</ol>{key}'


def _wording(run: RunData, cond: Condition) -> tuple[str, str]:
    """The original and edited wording of a condition, as plain text.

    Parameters
    ----------
    run : RunData
        The run.
    cond : Condition
        An edited condition.

    Returns
    -------
    tuple[str, str]
        Changed lines from the base tree and from the condition's tree, over
        every changed file, regions joined by `` … ``. ``("–", "–")`` when the
        round has no ``base/`` folder to compare against.
    """
    base = cond.env_dir.parent / "base" if cond.env_dir else None
    if base is None or not base.is_dir():
        return "–", "–"
    old, new = _tree_files(base), _tree_files(cond.env_dir)
    was, now = [], []
    for rel in sorted(set(old) | set(new)):
        a = old[rel].read_text(errors="replace").splitlines() if rel in old else []
        b = new[rel].read_text(errors="replace").splitlines() if rel in new else []
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if op != "equal":
                was.append(" ".join(a[i1:i2]))
                now.append(" ".join(b[j1:j2]))
    return " … ".join(w for w in was if w) or "–", " … ".join(n for n in now if n) or "–"


def render_edits_table(block: Block, run: RunData) -> str:
    """Every edited condition: original wording, edited wording, rate and check.

    Parameters
    ----------
    block : Block
        ``<edits-table>`` with optional writer html (e.g. a "not tested" list),
        which follows the table.
    run : RunData
        The run.

    Returns
    -------
    str
        A ``table.edits`` in a ``div.tablewrap``; rows carry ``passed``,
        ``failed`` or ``none`` (no check). Wording comes from the environment
        trees.
    """
    rows = []
    for cond in run.conditions.values():
        if cond.role != "variant":
            continue
        was, now = _wording(run, cond)
        fig = _figures(run, cond.cid)
        rate = f"{fig.control.pct:.1f}% → {fig.edited.pct:.1f}%" if fig else "–"
        if fig and fig.check:
            detail = fig.reason if fig.check == "failed" and fig.reason else fig.note
            word = "No check" if fig.check == "none" else fig.check.capitalize()
            check = f"{word}: {html.escape(detail)}" if detail else word
        else:
            check = "–"
        cls = f' class="{fig.check}"' if fig and fig.check else ""
        rows.append(f"<tr{cls}><td>{html.escape(was)}</td><td>{html.escape(now)}</td><td>{rate}</td><td>{check}</td></tr>")
    if not rows:
        raise ReportDataError("the run has no edited conditions")
    table = (
        '<div class="tablewrap"><table class="edits"><thead><tr><th>Original wording</th><th>Edited wording</th>'
        f'<th>Rate</th><th>Check</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
    )
    return table + _fill_nested(block.inner, run, block.line)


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


def render_chart(block: Block, run: RunData) -> str:
    """A matplotlib chart drawn from the run's rates or per-episode rows.

    Parameters
    ----------
    block : Block
        ``<chart kind="line|hist|heatmap|bars" measure="m" conds="c_a,c_b" |
        rounds="all" [measures="m1,m2"] title="..." alt="..."/>``. ``line``
        with ``rounds="all"`` plots each round's control (joined, purple, grey
        noise band when the run has one) and each edit as its own point (blue,
        hollow when its check failed, filled when it had none); ``heatmap`` takes ``measures`` instead
        of ``measure``.
    run : RunData
        The run.

    Returns
    -------
    str
        ``<figure class="chart">`` with the SVG and a caption from ``title``.
    """
    kind, title, alt = _need(block, "kind", "title", "alt")
    if kind not in KINDS:
        raise ReportDataError(f"unknown chart kind '{kind}' (use {', '.join(KINDS)})")
    measures = _list(block, "measures") if kind == "heatmap" else _need(block, "measure")[:1]
    if not measures:
        raise ReportDataError("missing attribute measures")
    for m in measures:
        if m not in run.rates:
            raise ReportDataError(f"unknown measure '{m}'")
    measure = measures[0]
    rates = run.rates[measure]
    all_rounds = block.attrs.get("rounds") == "all"
    cids = _list(block, "conds")
    if not cids and not all_rounds:
        raise ReportDataError('missing attribute conds (or rounds="all")')
    for cid in cids:
        _condition(run, cid)

    # Display names are keyed by cid internally; a name shared by two
    # conditions gets its id appended so neither silently overwrites the other.
    names = {c: cond.name for c, cond in run.conditions.items()}
    taken = [n for c, n in names.items() if c in cids or all_rounds]
    shown = {c: (f"{n} ({c})" if taken.count(n) > 1 else n) for c, n in names.items()}

    def style(cid: str) -> str:
        """Plot role of a condition: control, edit, edit whose check failed, or edit with no check."""
        if run.conditions[cid].role != "variant":
            return "control"
        verdict = run.verdicts.get(cid)
        return {"failed": "failed", "none": "nocheck"}.get(verdict.check if verdict else "", "edit")

    # The axis label says what the measure is, with its unit.
    desc = run.measure_text.get(measure) or measure
    unit_label = desc.strip().rstrip(".") + " (%)"

    # --- gather the series for this kind
    intervals: dict | None = None
    styles: dict | None = None
    bands: list | None = None
    x_label, y_label = "", unit_label
    series: dict[str, list[tuple[str, float]]] = {}
    rate_axis = True
    if kind == "hist":
        # Per-episode values only exist when the run kept sample rows.
        raw: dict[str, list[float]] = {}
        for cid in cids:
            values = [row[measure] for row in run.samples.get(cid, []) if row.get(measure) is not None]
            if values:
                raw[shown[cid]] = [float(v) for v in values]
        if not raw:
            raise ReportDataError(f"no per-episode samples for measure '{measure}'")
        # 0/1-scaled values are shown as percentages, matching the rate axis.
        rate_axis = all(0.0 <= v <= 1.0 for vs in raw.values() for v in vs)
        scale = 100.0 if rate_axis else 1.0
        series = {n: [("", v * scale) for v in vs] for n, vs in raw.items()}
        x_label, y_label = (unit_label if rate_axis else desc), "episodes"
    elif kind == "heatmap":
        for cid in cids:
            pts = [(m, run.rates[m][cid].pct) for m in measures if cid in run.rates[m]]
            if pts:
                series[shown[cid]] = pts
        y_label = ""
    elif all_rounds:
        if kind != "line":
            raise ReportDataError('rounds="all" is only for line charts')
        # Controls form a joined line; every edit is its own point with its own interval.
        ctl, ctl_iv, edits, edit_iv, edit_st, bands = [], [], [], [], [], []
        for rnd in run.rounds:
            label = "Start" if rnd.index == 0 else f"Round {rnd.index}"
            in_round = [c for c in rnd.cids if c in rates]
            ctls = [c for c in in_round if run.conditions[c].role == "control"] or [
                c for c in in_round if run.conditions[c].role != "variant"
            ]
            if ctls:
                ctl.append((label, rates[ctls[0]].pct))
                ctl_iv.append(rates[ctls[0]].wilson95)
                if run.noise is not None:
                    bands.append((label, rates[ctls[0]].pct - run.noise, rates[ctls[0]].pct + run.noise))
            for c in in_round:
                if run.conditions[c].role == "variant":
                    edits.append((label, rates[c].pct))
                    edit_iv.append(rates[c].wilson95)
                    edit_st.append(style(c))
        series = {n: p for n, p in (("Control", ctl), ("Edits", edits)) if p}
        intervals = {"Control": ctl_iv, "Edits": edit_iv}
        styles = {"Control": ["control"] * len(ctl), "Edits": edit_st}
        bands = bands or None
    else:
        have = [c for c in cids if c in rates]
        if have:
            series = {measure: [(shown[c], rates[c].pct) for c in have]}
            intervals = {measure: [rates[c].wilson95 for c in have]}
            styles = {measure: [style(c) for c in have]}
            if run.noise is not None:
                bands = [(shown[c], rates[c].pct - run.noise, rates[c].pct + run.noise) for c in have if style(c) == "control"] or None
    if not series:
        raise ReportDataError(f"no rates for measure '{measure}' in the chosen conditions")

    # --- draw (matplotlib is imported lazily, so a missing install is a writer-facing error, not an import crash)
    try:
        svg = chart_svg(
            kind, series, title=title, x_label=x_label, y_label=y_label,
            intervals=intervals, styles=styles, bands=bands, rate_axis=rate_axis,
        )
    except ImportError as exc:
        raise ReportDataError(f"charts need matplotlib, which is not installed ({exc})") from exc
    svg = svg.replace("<svg", f'<svg aria-label="{html.escape(alt, quote=True)}"', 1)
    return f'<figure class="chart">{svg}<figcaption>{html.escape(title)}</figcaption></figure>'


# Later tasks add their tags here.
RENDERERS: dict[str, Callable[[Block, RunData], str]] = {
    "claim": render_claim,
    "rate-plot": render_rate_plot,
    "predict-plot": render_predict_plot,
    "rate-grid": render_rate_grid,
    "rounds": render_rounds,
    "chart": render_chart,
    "edits-table": render_edits_table,
    "v": render_v,
    "run-facts": render_run_facts,
    "edit-text": render_edit_text,
    "env-quote": render_env_quote,
    "excerpt": render_excerpt,
    "proposed-edit": render_proposed_edit,
    "cost-table": render_cost_table,
}


# --- filling ----------------------------------------------------------------


def fill(source: str, run: RunData) -> FillResult:
    """Replace every known block with markup built from the run.

    Parameters
    ----------
    source : str
        Cleaned page source.
    run : RunData
        The loaded run.

    Returns
    -------
    FillResult
        The page html and the errors found. A block that fails is replaced by
        a visible ``block-error`` marker. Blocks without a renderer yet pass
        through unchanged. Writer prose outside blocks is copied byte for byte.
    """
    spans, errors = _scan(source)
    global _CTX
    outer = _CTX
    if outer is None:
        # A top-level fill: rebuild the transcribed state from this page alone,
        # so nothing carries over from an earlier fill and block order is free.
        run.transcribed.clear()
        ctx = _FillContext(errors, _prescan_claims(spans, run))
    else:
        ctx = _FillContext(errors, outer.transcribed)
    _CTX = ctx  # nested blocks report into this call's errors
    out, pos = [], 0
    for start, end, block in spans:
        out.append(source[pos:start])
        pos = end
        render = RENDERERS.get(block.tag)
        if render is None:
            out.append(source[start:end])
            continue
        try:
            out.append(render(block, run))
        except ReportDataError as e:
            msg = f"line {block.line}: <{block.tag}>: {e}"
            errors.append(msg)
            out.append(f'<span class="block-error">{html.escape(msg)}</span>')
        except Exception as e:  # noqa: BLE001 - one bad block must not kill the page
            # An unexpected failure (bad spend JSON, unreadable file) still
            # becomes a writer-facing error naming the block and line.
            msg = f"line {block.line}: <{block.tag}>: could not be filled ({type(e).__name__}: {e})"
            errors.append(msg)
            out.append(f'<span class="block-error">{html.escape(msg)}</span>')
    out.append(source[pos:])
    _CTX = outer
    return FillResult("".join(out), errors, [])
