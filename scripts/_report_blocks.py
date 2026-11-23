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

from _report_data import ReportDataError, RunData
from _report_logs import get_sample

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


def _scope(run: RunData) -> str:
    """The first paragraph under the log's "Agreed scope" heading, if any.

    Parameters
    ----------
    run : RunData
        The run.

    Returns
    -------
    str
        The paragraph, or "" when the log or heading is absent.
    """
    log = run.inv / "INVESTIGATION-LOG.md"
    if not log.is_file():
        return ""
    para: list[str] = []
    inside = False
    for line in log.read_text(errors="replace").splitlines():
        if line.startswith("#"):
            if inside:
                break
            inside = line.lstrip("#").strip().lower().startswith("agreed scope")
        elif inside and line.strip():
            para.append(line.strip())
        elif inside and para:
            break
    return " ".join(para)


def render_run_facts(block: Block, run: RunData) -> str:
    """The run's headline facts.

    Parameters
    ----------
    block : Block
        ``<run-facts/>``.
    run : RunData
        The run.

    Returns
    -------
    str
        A definition list: conditions, rounds, noise band, cost, scope.
    """
    facts = [("Conditions", str(len(run.conditions))), ("Rounds", str(len(run.rounds)))]
    if run.noise is not None:
        facts.append(("Noise band", f"{run.noise:.1f} points"))
    if "total_cost_usd" in run.spend:
        facts.append(("Cost", f"${run.spend['total_cost_usd']:.2f}"))
    if scope := _scope(run):
        facts.append(("Scope", scope))
    rows = "".join(f"<dt>{html.escape(k)}</dt><dd>{html.escape(v)}</dd>" for k, v in facts)
    return f'<dl class="run-facts">{rows}</dl>'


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
        f"<tr><td>{label}</td><td>${spend[key]['total_cost_usd']:.2f}</td></tr>" for label, key in parts if key in spend
    )
    rows += f"<tr><td>Total</td><td>${spend['total_cost_usd']:.2f}</td></tr>"
    return f'<table class="cost-table"><tbody>{rows}</tbody></table>'


# Later tasks add their tags here.
RENDERERS: dict[str, Callable[[Block, RunData], str]] = {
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
    out.append(source[pos:])
    return FillResult("".join(out), errors, [])
