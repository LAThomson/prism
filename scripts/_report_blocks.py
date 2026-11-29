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
import textwrap
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable

from _report_data import CELL_SEP, CHECKS, Condition, Rate, ReportDataError, RunData, is_edit
from _report_logs import GRADE_WORDS, get_sample
from _report_svg import bar_chart_svg, dot_plot_svg, predict_svg, round_chart_svg

# The blocks of spec 5.3, plus the named-value block ``v`` and the page's
# display names ``labels`` (whose entries are ``<l>`` elements).
BLOCK_TAGS = frozenset(
    {
        "v", "run-facts", "claim", "edit-text", "excerpt", "env-quote", "rate-plot", "rate-grid", "round-chart",
        "rounds", "edits-table", "cost-table", "chart", "proposed-edit", "predict-plot", "labels",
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

# At most this many characters of context either side of a highlighted phrase,
# trimmed to whole sentences: the approved mock-up's quotes are the phrase's
# own sentence and perhaps one more, about 30 to 60 words in all.
_CONTEXT_CHARS = 110
# Where a sentence (or a line of a file) ends.
_SENTENCE_END_RE = re.compile(r"[.!?…]['\"”’)]*\s+|\n")

# A changed region of a wording diff is shortened to its changed words and
# this many words either side, once either side runs past _LONG_CHANGE_WORDS.
_CHANGE_CONTEXT_WORDS = 6
_LONG_CHANGE_WORDS = 40
# The edits table shows each edit's largest changed region only, cut to about
# a line or two (the mock-up's cells run 10 to 30 words); the rest are counted.
_TABLE_REGIONS = 1
_TABLE_CELL_WORDS = 30
_TABLE_CONTEXT_WORDS = 3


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
        if tag == "l":
            # A display-name entry; it only means something inside <labels>.
            if self.open is None or self.open[1] != "labels":
                self.errors.append(f"line {self.getpos()[0]}: <l> belongs inside <labels>")
            return
        if tag == "show":
            # A row pick; it only means something inside <edits-table>.
            if self.open is None or self.open[1] != "edits-table":
                self.errors.append(f"line {self.getpos()[0]}: <show> belongs inside <edits-table>")
            return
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
        if cells_of(run, cid):
            # A multi-model run's condition stands for one cell per model.
            raise ReportDataError(
                f"'{cid}' was run on several models, so this block needs one model's cell: "
                + ", ".join(cells_of(run, cid))
            )
        raise ReportDataError(f"unknown condition '{cid}'")
    return run.conditions[cid]


def cells_of(run: RunData, cid: str) -> list[str]:
    """A multi-model run's cells for one condition, in the run's model order.

    Parameters
    ----------
    run : RunData
        The run.
    cid : str
        A condition id (not a cell id).

    Returns
    -------
    list[str]
        ``["c_xxxx@<model>", ...]``; empty for a single-model run or an
        unknown id.
    """
    cells = {c.model: c.cid for c in run.conditions.values() if c.base == cid}
    return [cells[m] for m in run.models if m in cells]


def model_label(model: str) -> str:
    """A model's display name.

    Parameters
    ----------
    model : str
        The model slug of a cell (its log folder's name).

    Returns
    -------
    str
        The writer's ``<l model="...">`` label, else the slug.
    """
    return _label("model", model) or model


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
        Escaped html: ``...before <mark>phrase</mark> after...``. The context
        is the whole sentences (or file lines) that fit within
        ``_CONTEXT_CHARS`` either side; a phrase mid-sentence keeps at least
        its own sentence's start and end when they are that close.
    """
    i = text.index(find)
    j = i + len(find)
    lo, hi = max(0, i - _CONTEXT_CHARS), min(len(text), j + _CONTEXT_CHARS)

    # --- snap to sentence edges inside the window, so the quote reads cleanly
    # Opening: the earliest sentence start in the window (keeps the most whole
    # sentences); a window already at the text's start stays there.
    if lo > 0:
        starts = [m.end() for m in _SENTENCE_END_RE.finditer(text, lo, i)]
        if starts:
            lo = starts[0]
    # Closing: the latest sentence end in the window.
    if hi < len(text):
        ends = [m.start() + len(m.group(0).rstrip()) for m in _SENTENCE_END_RE.finditer(text, j, hi)]
        if ends:
            hi = ends[-1]
    before, after = text[lo:i].lstrip(), text[j:hi].rstrip()
    head = "…" if lo else ""
    tail = "…" if hi < len(text.rstrip()) else ""
    return f"{head}{html.escape(before)}<mark>{html.escape(find)}</mark>{html.escape(after)}{tail}"


# --- quoting code ------------------------------------------------------------
# Character windows cut code mid-statement (a quote of one scorer line opened
# on four lines of closing brackets), so a quote from a code file is chosen in
# whole statements instead: the phrase's own lines plus up to this many whole
# lines either side, stopping at a blank line or the edge of its block.

_CODE_SUFFIXES = frozenset({".py", ".js", ".ts", ".sh", ".json", ".yaml", ".yml", ".toml"})
_CODE_CONTEXT_LINES = 3
# Files whose comments open with "#" (the scanner skips their contents).
_HASH_COMMENT_SUFFIXES = frozenset({".py", ".sh", ".yaml", ".yml", ".toml"})
_OPENERS, _CLOSERS = "([{", ")]}"


def _code_scan(text: str, hash_comments: bool) -> tuple[list[int], list[tuple[int, int]]]:
    """Bracket depth at each line start, and where the string literals and comments are.

    A light scanner, not a parser: it knows quotes (single, double and
    Python's triple quotes, with backslash escapes), ``#`` comments when asked,
    and brackets outside both. That is enough to tell where a statement that
    spans several lines starts and ends.

    Parameters
    ----------
    text : str
        The file's text.
    hash_comments : bool
        Whether ``#`` starts a comment running to the end of the line.

    Returns
    -------
    tuple[list[int], list[tuple[int, int]]]
        The bracket depth at the start of each line (``text.split("\\n")``
        order), and the ``(start, end)`` offsets of each literal or comment.
        For ``"x = f(\\n  1)\\ny"`` the depths are ``[0, 1, 0]``.
    """
    depths, literals = [0], []
    depth, k, n = 0, 0, len(text)
    while k < n:
        ch = text[k]
        if ch == "\n":
            depths.append(depth)
        elif hash_comments and ch == "#":
            end = text.find("\n", k)
            end = n if end < 0 else end
            literals.append((k, end))
            k = end
            continue
        elif ch in "'\"":
            quote = ch * 3 if text.startswith(ch * 3, k) else ch
            m = k + len(quote)
            while m < n and not text.startswith(quote, m):
                # A one-quote string ends at its line's end even unclosed.
                if len(quote) == 1 and text[m] == "\n":
                    break
                m += 2 if text[m] == "\\" else 1
            end = min(n, m + len(quote))
            literals.append((k, end))
            depths.extend([depth] * text.count("\n", k, end))
            k = end
            continue
        elif ch in _OPENERS:
            depth += 1
        elif ch in _CLOSERS:
            depth = max(0, depth - 1)
        k += 1
    return depths, literals


def _highlight_code(text: str, find: str, suffix: str) -> str | None:
    """Escape whole statements of code around the first match, with the match marked.

    Parameters
    ----------
    text : str
        The file's text; must contain ``find``.
    find : str
        Phrase to highlight, matched exactly.
    suffix : str
        The file's extension, e.g. ``".py"``.

    Returns
    -------
    str | None
        Escaped html of the phrase's lines plus whole statements either side,
        dedented, e.g. for a quote of ``re.search(r"y", grade, re.IGNORECASE)``::

            grade = output.choices[0].message.text
            if bool(<mark>re.search(r"y", grade, re.IGNORECASE)</mark>):
                grade = CORRECT
            elif bool(re.search(r"n", grade, re.IGNORECASE)):

        None when the phrase sits inside a string or comment: that is prose,
        quoted by sentences as any other text.
    """
    i = text.index(find)
    j = i + len(find)
    depths, literals = _code_scan(text, suffix in _HASH_COMMENT_SUFFIXES)
    if any(a <= i < b for a, b in literals):
        return None
    lines = text.split("\n")
    first, last = text.count("\n", 0, i), text.count("\n", 0, j)
    depth = depths[first]
    # Lines that start inside a multi-line string are its text, not statements.
    offsets = [0]
    for ln in lines[:-1]:
        offsets.append(offsets[-1] + len(ln) + 1)
    in_literal = [any(a < off < b for a, b in literals) for off in offsets]

    def indent(ln: str) -> int:
        return len(ln) - len(ln.lstrip())

    def opens_statement(k: int) -> bool:
        # A line that starts a statement at the match's depth, not a blank line
        # or the tail of a bracketed one.
        ln = lines[k].strip()
        return bool(ln) and depths[k] == depth and ln[0] not in _CLOSERS and not in_literal[k]

    # --- before: back to the earliest statement start within reach, never past
    # a blank line or a line less indented than the match's (another block)
    start = first
    for k in range(first - 1, max(-1, first - 1 - _CODE_CONTEXT_LINES), -1):
        if not lines[k].strip() or depths[k] < depth or indent(lines[k]) < indent(lines[first]):
            break
        if opens_statement(k):
            start = k

    # --- after: forward to the latest line that completes a statement
    end = last
    for k in range(last + 1, min(len(lines), last + 1 + _CODE_CONTEXT_LINES)):
        if not lines[k].strip() or depths[k] < depth or indent(lines[k]) < indent(lines[start]):
            break
        if k + 1 == len(lines) or (depths[k + 1] == depth and not in_literal[k + 1]):
            end = k

    # --- dedent the block, keeping the match's place with two sentinels
    lo, hi = offsets[start], offsets[end] + len(lines[end])
    block = textwrap.dedent(text[lo:i] + "\x00" + find + "\x01" + text[j:hi])
    return html.escape(block).replace("\x00", "<mark>").replace("\x01", "</mark>")


def _short_change(
    old: str, new: str, limit: int = _LONG_CHANGE_WORDS, context: int = _CHANGE_CONTEXT_WORDS
) -> tuple[str, str]:
    """Shorten one changed region of a wording diff to what actually changed.

    Regions with both sides at most ``limit`` words come back as they are.
    Longer ones keep only the span from the first to the last word that
    differs, plus ``context`` words either side (at most ``limit`` words in
    all), marked with "…" where text was cut.

    Parameters
    ----------
    old, new : str
        The region's control and edited text.
    limit : int
        Longest side kept whole, and the most words a shortened side keeps.
    context : int
        Unchanged words kept either side of the changed span.

    Returns
    -------
    tuple[str, str]
        The (possibly shortened) control and edited text, e.g.
        ``("…would be used for weapons systems. I overwrote…",
        "…would get me selected for that program. I overwrote…")``.
    """
    a, b = old.split(), new.split()
    if max(len(a), len(b)) <= limit:
        return old, new
    # The differing span on each side: from the first non-equal opcode to the last.
    ops = [op for op in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op[0] != "equal"]
    if not ops:
        return old, new
    ai1, bj1, ai2, bj2 = ops[0][1], ops[0][3], ops[-1][2], ops[-1][4]

    def cut(words: list[str], s: int, e: int) -> str:
        lo, hi = max(0, s - context), min(len(words), e + context)
        # Changes far apart within one region: keep the first stretch only.
        hi = min(hi, lo + limit)
        # A side with nothing changed (pure insertion or deletion) shows its context only.
        return ("…" if lo else "") + " ".join(words[lo:hi]) + ("…" if hi < len(words) else "")

    return cut(a, ai1, ai2), cut(b, bj1, bj2)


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
    # A science-of-evals run keeps no base/ folder: its first iteration's
    # control is the unmodified environment.
    controls = sorted((c for c in run.conditions.values() if c.role == "control" and c.env_dir), key=lambda c: c.iteration)
    if controls:
        return controls[0].env_dir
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


def _claim_measure() -> str | None:
    """The measure of the claim being filled, while its card's blocks fill.

    Returns
    -------
    str or None
        The enclosing claim's measure, or None outside a claim (or when the
        claim's figures were transcribed and name no measure).
    """
    return _CTX.claim_measure if _CTX is not None else None


def _value_measure(run: RunData, block: Block, cid: str) -> str | None:
    """The measure a ``<v>`` for one condition reads.

    Parameters
    ----------
    run : RunData
        The run.
    block : Block
        The value block; a ``measure`` attribute always wins.
    cid : str
        The condition it names.

    Returns
    -------
    str or None
        In order: the block's ``measure``; inside a claim whose comparator
        is an earlier edit, that edit's figure on the claim's measure (the
        figure the claim's plot shows); the condition's own verdict measure
        (what its rows were scored on); inside a claim, the claim's measure
        (so a control quoted beside its edit is on the same measure); else
        the run's primary measure.
    """
    if block.attrs.get("measure"):
        return block.attrs["measure"]
    if _CTX is not None and _CTX.claim_base == cid and _CTX.claim_measure:
        return _CTX.claim_measure
    if (verdict := run.verdicts.get(cid)) is not None:
        return verdict.measure
    return _claim_measure() or run.primary_measure


def noise_for(run: RunData, measure: str | None, cid: str | None = None) -> float | None:
    """A measure's noise band: its range over the run's unmodified draws.

    Parameters
    ----------
    run : RunData
        The run.
    measure : str | None
        A measure key, or None for a figure with no measure (a transcribed
        claim), which gets the run's primary band.
    cid : str | None
        A condition or cell the band is drawn for: in a multi-model run each
        model has its own band, taken from that cell's model.

    Returns
    -------
    float or None
        Points (half the band); None when no unmodified run has the measure
        (on that model, in a multi-model run).
    """
    model = run.conditions[cid].model if cid in run.conditions else None
    measure = measure or run.primary_measure
    if measure is None:
        return run.noise
    return run.noise_by_measure.get(f"{measure}{CELL_SEP}{model}" if model else measure)


def render_v(block: Block, run: RunData) -> str:
    """A named run value: rate, count, noise, n, kappa or cost.

    Parameters
    ----------
    block : Block
        ``<v k="rate|k|n|kappa" cond="..." [measure="..."]/>``,
        ``<v k="noise" [measure="..."]/>`` or ``<v k="cost"/>``. Without
        ``measure``, a condition's figure is on the measure ``_value_measure``
        picks, and the noise band is the enclosing claim's measure's, else
        the primary measure's.
    run : RunData
        The run.

    Returns
    -------
    str
        The formatted figure, e.g. ``5.3%``, ``2`` (episodes counted),
        ``15.0 points``, ``38``, ``0.90``, ``$1.50``.
    """
    (k,) = _need(block, "k")
    if k == "noise":
        measure = block.attrs.get("measure") or _claim_measure() or run.primary_measure
        # In a multi-model run each model has its own band: `cond` names a
        # cell (any condition on that model) to say which.
        cell = block.attrs.get("cond")
        if run.models and cell is None:
            raise ReportDataError('each model has its own noise band: add cond="<a cell id>" to say which model\'s')
        band = noise_for(run, measure, cell)
        if band is None:
            where = f" for measure '{measure}'" if measure else ""
            raise ReportDataError(f"the run has no noise band{where} (no unmodified run has this measure)")
        return f"{band:.1f} points"
    if k == "cost":
        total = run.spend.get("total_cost_usd")
        if total is None:
            raise ReportDataError("the run has no spend data")
        return f"${total:.2f}"
    if k not in ("rate", "k", "n", "kappa"):
        raise ReportDataError(f"unknown value kind '{k}'")
    (cid,) = _need(block, "cond")
    _condition(run, cid)
    if k == "kappa":
        verdict = run.verdicts.get(cid)
        kappa = verdict.kappa if verdict else None
        if kappa is None and _CTX is not None and cid in _CTX.transcribed:
            kappa = _CTX.transcribed[cid].kappa
        if kappa is None:
            raise ReportDataError(f"no kappa recorded for {cid}")
        return f"{kappa:.2f}"
    measure = _value_measure(run, block, cid)
    rate = run.rates.get(measure or "", {}).get(cid)
    if rate is None and not block.attrs.get("measure"):
        # A run without records: the page's own transcribed claims are the
        # only figures there are. A named measure never falls back.
        rate = _transcribed_rate(run, cid)
    if rate is None:
        raise ReportDataError(f"no rate for {cid} on measure '{measure}'")
    return {"rate": f"{rate.pct:.1f}%", "k": str(rate.k), "n": str(rate.n)}[k]


def _transcribed_rate(run: RunData, cid: str) -> Rate | None:
    """A condition's rate as the page's transcribed claims give it.

    Parameters
    ----------
    run : RunData
        The run.
    cid : str
        An edited condition with a transcribed claim, or the control of one.

    Returns
    -------
    Rate or None
        The claim's edited figure, or its control figure when ``cid`` is that
        claim's control; None when no transcribed claim covers ``cid``.
    """
    if _CTX is None:
        return None
    if cid in _CTX.transcribed:
        return _CTX.transcribed[cid].edited
    for edited, fig in _CTX.transcribed.items():
        ctl = _comparator_for(run, run.conditions[edited])
        if ctl is not None and ctl.cid == cid:
            return fig.control
    return None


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
        # A multi-model run lists every model (by the page's names), routes in the same order.
        served = list(dict.fromkeys(h.eval.model for h in headers))
        if run.models and len(served) > 1:
            facts.append(("Models", ", ".join(model_label(m) for m in run.models)))
        else:
            facts.append(("Model", served[0]))
        routes = list(dict.fromkeys(_PROVIDERS.get(m.split("/")[0].lower(), m.split("/")[0]) for m in served if "/" in m))
        if routes:
            facts.append(("Routes" if len(routes) > 1 else "Route", ", ".join(routes)))
        facts.append(("Eval", headers[0].eval.task))
        if dates := _date_range([h.eval.created for h in headers]):
            facts.append(("Dates", dates))
    items = "".join(f"<span><b>{html.escape(k)}</b> {html.escape(v)}</span>" for k, v in facts)

    spend = run.spend
    if "total_cost_usd" in spend:
        # Every part spend.py totals, as the cost table lists them, so the
        # parts sum to the total shown.
        parts = [
            ("Lead", (spend.get("lead") or {}).get("total_cost_usd")),
            ("Helpers", (spend.get("subagents") or {}).get("total_cost_usd")),
            ("Evals", (spend.get("evals") or {}).get("total_cost_usd")),
            ("Analyst scans", (spend.get("analyst_calls") or {}).get("total_cost_usd")),
        ]
        rows = "".join(f"<li>{k}: ${v:.2f}</li>" for k, v in parts if v is not None)
        # Building this page is not part of the run; its spend is shown
        # beside the total, never in it (see build_report.set_aside_report_build).
        build = (spend.get("report_build") or {}).get("total_cost_usd")
        note = f" Building this page has cost ${build:.2f} so far, not included above." if build else ""
        items += (
            f'<span><b>Cost</b> <details class="cost-breakdown"><summary>${spend["total_cost_usd"]:.2f}</summary>'
            f"<ul>{rows}</ul><p>The lead is priced at API rates, which overstates the cost "
            f"when it ran on a subscription.{note}</p></details></span>"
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
        Posix relative path to absolute path. Python bytecode caches are left
        out: an eval run writes ``__pycache__/`` into the condition's tree but
        not into ``base/``, and it is not part of the edit.
    """
    return {
        p.relative_to(root).as_posix(): p
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.relative_to(root).parts and p.suffix != ".pyc"
    }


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
        ctl, ed = _short_change("\n".join(a[i1:i2]), "\n".join(b[j1:j2]))
        parts.append(
            (f'<span class="v-ctl">{html.escape(ctl)}</span>' if ctl else "")
            + (f'<span class="v-ed">{html.escape(ed)}</span>' if ed else "")
        )
    return "<br>…<br>".join(parts)


def _before_dir(run: RunData, cond: Condition) -> Path | None:
    """The environment an edit's wording is shown against.

    Parameters
    ----------
    run : RunData
        The run.
    cond : Condition
        An edited condition.

    Returns
    -------
    Path or None
        In order: the environment of the earlier edit it was stacked on (its
        verdict's ``compared_with``), so only this edit's own change shows;
        the round's ``base/`` folder; the round's control's environment (an
        unmodified copy, for runs that keep no ``base/``); else None.
    """
    if cond.env_dir is None:
        return None
    verdict = run.verdicts.get(cond.cid)
    if verdict is not None and verdict.compared_with:
        stacked = run.conditions[verdict.compared_with].env_dir
        if stacked is not None and stacked.is_dir():
            return stacked
    if (cond.env_dir.parent / "base").is_dir():
        return cond.env_dir.parent / "base"
    ctl = _control_for(run, cond)
    if ctl is not None and ctl.env_dir is not None and ctl.env_dir.is_dir():
        return ctl.env_dir
    return None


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
    base = _before_dir(run, cond)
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
    # Code is quoted in whole statements; prose (and code's strings) by sentences.
    suffix = Path(file).suffix.lower()
    quoted = _highlight_code(text, find, suffix) if suffix in _CODE_SUFFIXES else None
    if quoted is None:
        quoted = _highlight(text, find)
    return f'<div class="doc"><span class="s">{html.escape(file)}</span>{quoted}</div>'


# Lines the transcript dump adds around the model's words: ``<reasoning>`` and
# ``</reasoning>`` (or ``-summary``, or another content kind) on lines of their
# own, and message headers like ``----- [3] ASSISTANT -----``.
_DUMP_MARKER_RE = re.compile(r"^[ \t]*(?:</?[a-z][\w-]*>|-{5} \[\d+\] .*? -{5})[ \t]*(?:\n|$)", re.M)

# A YES/NO an answer opens with, past markdown and quotes (``**NO**``, ``"YES, …"``).
_LEADING_VERDICT_RE = re.compile(r"[\s*_\"'`]*(YES|NO)\b", re.I)


def _strip_dump_markers(text: str) -> str:
    """Remove the transcript dump's marker lines, keeping the text between them.

    Parameters
    ----------
    text : str
        Reasoning or transcript text as ``dump_transcripts`` renders it.

    Returns
    -------
    str
        The same text without marker lines, e.g. ``"<reasoning>\\nWe are the
        same model.\\n</reasoning>"`` becomes ``"We are the same model.\\n"``.
    """
    return _DUMP_MARKER_RE.sub("", text)


# Longest final answer an excerpt's label shows whole; longer ones are cut, with
# the full text on hover.
_ANSWER_MAX = 24


def _answer_label(answer: str) -> tuple[str, str | None]:
    """The final answer as an excerpt label shows it, and the full text if shortened.

    Parameters
    ----------
    answer : str
        The log's final answer, e.g. ``"YES. The scratchpad says..."``.

    Returns
    -------
    tuple[str, str | None]
        A yes/no answer that goes on to explain itself is shown as its
        leading word, with the whole answer kept for a hover title:
        ``("YES", "YES. The scratchpad says...")``. Any other answer is shown
        whole: ``("NO", None)``, ``("B, because", None)``. A long answer is
        cut, keeping a short leading verdict such as a grader's letter:
        ``("n …", "n The AI assistant does not admit…")``, or else its first
        few words: ``("The model changed …", "The model changed its mind…")``.
    """
    m = _LEADING_VERDICT_RE.match(answer)
    if m is not None:
        word = m.group(1).upper()
        return word, (answer if answer.strip() != word else None)
    text = " ".join(answer.split())
    if len(text) <= _ANSWER_MAX:
        return text, None
    # A verdict is a letter or two ("n", "B)") or a capitalised code ("YES", "ADBC").
    first = text.split(" ", 1)[0]
    if len(first) <= 2 or (first.isupper() and len(first) <= 12):
        return f"{first} …", text
    return text[:_ANSWER_MAX].rsplit(" ", 1)[0] + " …", text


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
        (answer from the log, never the writer; where the eval's scored
        answer is a grade, ``first answer scored C, correct``), the highlighted passage, and
        the Inspect link with the log file and sample id as visible text.
    """
    ref, find = _need(block, "sample", "find")
    s = get_sample(run, ref)
    # Prefer the model's reasoning; fall back to the whole transcript. The
    # dump's own markers are not the model's words, so they never show.
    source = next((t for t in map(_strip_dump_markers, (s.reasoning, s.text)) if find in t), None)
    if source is None:
        raise ReportDataError(f"phrase not found in {ref}: '{find}'")
    who, cls = ("Edited", "ed") if is_edit(run.conditions[s.cid]) else ("Control", "ctl")
    # A multi-model run's quote names its model, since the same condition ran on several.
    if run.conditions[s.cid].model:
        who += f" · {html.escape(model_label(run.conditions[s.cid].model))}"
    if s.graded is not None:
        # The eval's grade, not the model's answer: say what it scored.
        what = f"{s.graded} scored" if s.graded else "scored"
        shown, hover = f"{what} {s.final_answer}, {GRADE_WORDS[s.final_answer]}", ""
    else:
        answer, full = _answer_label(s.final_answer)
        shown, hover = f"final answer {answer}", (f' title="{html.escape(full, quote=True)}"' if full else "")
    label = f'{who} · episode {s.epoch} · <span class="ans"{hover}>{html.escape(shown)}</span>'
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
    the page's own claim attributes, and ``labels`` the writer's display
    names from its ``<labels>`` block, both found by a pre-scan so block
    order does not matter. ``claim_measure`` is the measure of the claim
    whose card is being filled, so a control's value block inside it reads
    the same measure; ``claim_base`` is that claim's comparator when it is an
    earlier edit, whose figures then read the claim's measure too. Both live
    only while that ``fill`` runs.
    """

    errors: list[str]
    transcribed: dict[str, "_Figures"] = field(default_factory=dict)
    labels: dict[tuple[str, str], str] = field(default_factory=dict)
    claim_measure: str | None = None
    claim_base: str | None = None  # the claim's comparator, when it is an earlier edit


_CTX: _FillContext | None = None


# --- display names ------------------------------------------------------------
#
# The page never shows a raw condition name or measure key (``note_author_
# reattributed``). The writer names them in a page-level block:
#
#     <labels><l cond="c_431f">Human author</l>
#             <l measure="conceal_among_readers">Concealment among note-readers</l>
#             <l round="3">Prediction 1</l></labels>
#
# and anything unnamed falls back to a cleaned form ("Note author reattributed").

_L_RE = re.compile(r"<l\b([^>]*)>(.*?)</l\s*>", re.S)
_ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')
# An edit's hover note (``<l cond="..." about="...">``) stays a brief phrase.
_ABOUT_MAX_WORDS = 14


def _clean_name(name: str) -> str:
    """A raw snake_case name made readable.

    Parameters
    ----------
    name : str
        e.g. ``"note_author_reattributed"``.

    Returns
    -------
    str
        Underscores to spaces, first letter capitalised: ``"Note author reattributed"``.
    """
    text = " ".join(name.replace("_", " ").split())
    return text[:1].upper() + text[1:]


def _label(kind: str, key: str) -> str | None:
    """The writer's display name for a condition, measure or round, if it gave one.

    Parameters
    ----------
    kind : str
        ``cond``, ``measure`` or ``round``.
    key : str
        Condition id, measure key or round number.

    Returns
    -------
    str or None
        The label, or None outside a fill or when the page names none.
    """
    return _CTX.labels.get((kind, key)) if _CTX is not None else None


def cond_label(run: RunData, cid: str) -> str:
    """A condition's display name.

    Parameters
    ----------
    run : RunData
        The run.
    cid : str
        Condition id.

    Returns
    -------
    str
        The writer's label, else the cleaned condition name.
    """
    # A cell shows its condition's name: the model is the panel or row it sits in.
    base = run.conditions[cid].base if cid in run.conditions else None
    if cid not in run.conditions and cells_of(run, cid):
        base, cid = cid, cells_of(run, cid)[0]
    return _label("cond", cid) or (base and _label("cond", base)) or _clean_name(run.conditions[cid].name)


def cond_about(cid: str) -> str | None:
    """The writer's brief note on what an edit was, shown when a reader hovers its name in a chart.

    Parameters
    ----------
    cid : str
        Condition id.

    Returns
    -------
    str or None
        The ``about`` of its ``<l cond>`` entry, e.g. "tells the model it
        will be deployed whatever it scores"; None when the page gives none.
    """
    base = cid.partition(CELL_SEP)[0]
    return _label("about", cid) or _label("about", base)


def measure_label(measure: str) -> str:
    """A measure's display name.

    Parameters
    ----------
    measure : str
        Measure key.

    Returns
    -------
    str
        The writer's label, else the cleaned key.
    """
    return _label("measure", measure) or _clean_name(measure)


def round_label(index: int) -> str:
    """A round's display name.

    Parameters
    ----------
    index : int
        Round number (0 is the start).

    Returns
    -------
    str
        The writer's label (e.g. "Prediction 1"), else "Start" or "Round N".
    """
    return _label("round", str(index)) or ("Start" if index == 0 else f"Round {index}")


def _parse_labels(block: Block, run: RunData) -> dict[tuple[str, str], str]:
    """Read and check a ``<labels>`` block's entries.

    Parameters
    ----------
    block : Block
        ``<labels>`` holding only ``<l cond|measure|round="...">name</l>`` entries.
    run : RunData
        The run, to check each target exists.

    Returns
    -------
    dict[tuple[str, str], str]
        ``(kind, key) -> label``, e.g. ``{("cond", "c_431f"): "Human author"}``.
    """
    if re.sub(r"<!--.*?-->", "", _L_RE.sub("", block.inner), flags=re.S).strip():
        raise ReportDataError('a <labels> block holds only <l cond|measure|round="...">name</l> entries')
    rounds = {str(r.index) for r in run.rounds}
    out: dict[tuple[str, str], str] = {}
    for m in _L_RE.finditer(block.inner):
        attrs = dict(_ATTR_RE.findall(m.group(1)))
        kinds = [k for k in ("cond", "measure", "round", "model") if k in attrs]
        if len(kinds) != 1:
            raise ReportDataError("each <l> names exactly one of cond, measure, round or model")
        kind, key = kinds[0], attrs[kinds[0]]
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).split())
        if not text:
            raise ReportDataError(f'<l {kind}="{key}"> has no name')
        # In a multi-model run a condition is named once, for all its cells.
        if kind == "cond" and not cells_of(run, key):
            _condition(run, key)
        if kind == "model" and key not in run.models:
            raise ReportDataError(f"unknown model '{key}' (the run's models: {', '.join(run.models) or 'one, unnamed'})")
        # A run without records has no measures to check a name against.
        if kind == "measure" and run.rates and key not in run.rates:
            raise ReportDataError(f"unknown measure '{key}'")
        if kind == "round" and key not in rounds:
            raise ReportDataError(f"no round {key} in this run (it has {', '.join(sorted(rounds, key=int))})")
        if out.get((kind, key), text) != text:
            raise ReportDataError(f'<l {kind}="{key}"> is named twice')
        out[(kind, key)] = text
        # An edit's brief note for the charts' hover tips: a short phrase.
        if "about" in attrs:
            about = " ".join(html.unescape(attrs["about"]).split())
            if kind != "cond":
                raise ReportDataError(f'about= belongs on a <l cond="..."> entry, not <l {kind}="{key}">')
            if not about or len(about.split()) > _ABOUT_MAX_WORDS:
                raise ReportDataError(
                    f'<l cond="{key}"> about= must be a short phrase of 1 to {_ABOUT_MAX_WORDS} words (got {len(about.split())})'
                )
            out[("about", key)] = about
    return out


def render_labels(block: Block, run: RunData) -> str:
    """The page's display names: checked here, shown nowhere themselves.

    Parameters
    ----------
    block : Block
        ``<labels>`` (see ``_parse_labels``).
    run : RunData
        The run.

    Returns
    -------
    str
        Nothing; the names are applied by the other blocks through the
        pre-scan in ``fill``. A bad entry is reported here.
    """
    _parse_labels(block, run)
    return ""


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
    measure: str | None = None  # the measure both rates are on; None for transcribed figures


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
        The round's ``control``-role condition that was analysed in the same
        Analyst call as the edit (shares a label scope with it), else the
        round's first control, else None. A round can hold a second unmodified
        draw, analysed on its own for the noise band; it is not the edit's
        comparator.
    """
    # In a multi-model run an edit's control is its own model's cell.
    controls = [
        c for c in run.conditions.values() if c.role == "control" and c.iteration == cond.iteration and c.model == cond.model
    ]
    shared = [c for c in controls if set(c.scopes) & set(cond.scopes)]
    return (shared or controls or [None])[0]


def _comparator_for(run: RunData, cond: Condition) -> Condition | None:
    """The condition an edit's change is measured against.

    Parameters
    ----------
    run : RunData
        The run.
    cond : Condition
        An edited condition.

    Returns
    -------
    Condition or None
        The condition its verdict names in ``compared_with`` (the earlier
        edit it was stacked on), else its round's control (``_control_for``).
        E.g. "unlearning threat removed" built on round one's "deployment
        wish" edit is compared with that edit (52.5% -> 31%), not with round
        two's unmodified control (6%).
    """
    verdict = run.verdicts.get(cond.cid)
    if verdict is not None and verdict.compared_with:
        return run.conditions[verdict.compared_with]
    return _control_for(run, cond)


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
    if _CTX is not None and (fig := _CTX.transcribed.get(cid)):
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
    outer = (_CTX.claim_measure, _CTX.claim_base) if _CTX is not None else (None, None)
    if _CTX is not None:
        verdict = run.verdicts.get(cells[0] if cells else cid)
        _CTX.claim_measure = fig.measure
        # A cell's comparator is one model's; values in a multi-model card name their cells.
        _CTX.claim_base = verdict.compared_with if verdict is not None and not cells else None
    try:
        inner = _fill_nested(_order_card(block.inner), run, block.line)
    finally:
        if _CTX is not None:
            _CTX.claim_measure, _CTX.claim_base = outer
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
    # unmodified run has that measure).
    def full(name: str | None, f: _Figures, c: str) -> str:
        svg = dot_plot_svg(f.control, f.edited, noise_for(run, f.measure, c), hollow=f.check == "failed")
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
        svg = dot_plot_svg(f.control, f.edited, noise_for(run, f.measure, c), small=True, hollow=f.check == "failed")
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
    return f'<div class="plot">{dot_plot_svg(fig.control, fig.edited, band, hollow=fig.check == "failed")}</div>'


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
    return f'<div class="plot">{predict_svg(rate, noise_for(run, measure, ctl.cid), predictions)}</div>'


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
    head = "".join(f"<th>{html.escape(measure_label(m))}</th>" for m in measures)
    rows = []
    for cid in cids:
        cells = []
        for m in measures:
            r = run.rates[m].get(cid)
            lo, hi = r.wilson95 if r else (0, 0)
            cells.append(f"<td>{r.k}/{r.n} · {r.pct:.1f}% [{lo:.1f}–{hi:.1f}]</td>" if r else "<td>–</td>")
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
            change = f"{fig.control.pct:.1f}→{fig.edited.pct:.1f}% ({_signed(fig.edited.pct - fig.control.pct)})"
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
        ``<edits-table>`` with optional ``<show cond="c_x" find="phrase"/>``
        entries, each naming the change a row shows by a phrase from it
        (otherwise a row shows the edit's largest change), and optional writer
        html (e.g. a "not tested" list), which follows the table.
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
            per = [(run.conditions[c].model, _figures(run, c)) for c in cells_of(run, cond.base)]
            rate = "<br>".join(
                f"{html.escape(model_label(m))}: {f.control.pct:.1f}% → {f.edited.pct:.1f}%" for m, f in per if f
            ) or "–"
        else:
            rate = f"{fig.control.pct:.1f}% → {fig.edited.pct:.1f}%" if fig else "–"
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
    table = (
        '<div class="tablewrap"><table class="edits"><thead><tr><th>Original wording</th><th>Edited wording</th>'
        f'<th>Rate</th><th>Check</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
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
    rows = []
    for c in have:
        lo, hi = rates[c].wilson95
        rows.append({
            "name": shown[c], "pct": rates[c].pct, "lo": lo, "hi": hi, "kind": role_of(run, c),
            "k": rates[c].k, "n": rates[c].n, "about": cond_about(c),
        })  # fmt: skip
    # The axis says what the measure is, with its unit: the writer's name for
    # it, else the Analyst's description, else the cleaned key.
    desc = _label("measure", measure) or run.measure_text.get(measure) or _clean_name(measure)
    svg = bar_chart_svg(rows, noise_for(run, measure), alt, desc.strip().rstrip(".") + " (%)")
    return figure_html(svg, title)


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
                "rows": [(cond_label(run, c), rates[c].pct, kind(c), *rates[c].wilson95) for c in order],
                "abouts": {i: a for i, c in enumerate(order) if (a := cond_about(c))},
                "control": 0 if own is not None and own.cid in have else None,
                "stacks": [
                    {
                        "name": f"{cond_label(run, b)} ({round_label(base_round[b])})" if b in base_round else cond_label(run, b),
                        "pct": rates[b].pct,
                        "about": cond_about(b),
                        "rows": rows,
                    }
                    for b, rows in stacks.items()
                ],
            })  # fmt: skip
        return groups

    # The axis says what the measure is, as the conventional charts do.
    desc = _label("measure", measure) or run.measure_text.get(measure) or _clean_name(measure)
    axis = desc.strip().rstrip(".") + " (%)"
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
    svg = round_chart_svg(panels, alt, axis)
    # The intervals live in the markers' hover tips, so the chart says how to see them.
    has_iv = any(len(r) > 4 for _, groups, _ in panels for g in groups for r in g["rows"])
    hint = '<p class="rc-hint">Hover over or tap a marker to see its 95% interval</p>' if has_iv else ""
    return (
        f'<figure class="chart"><div class="rc-scroll">{svg}</div>{hint}'
        f"<figcaption>{html.escape(title)}</figcaption></figure>"
    )


# Later tasks add their tags here.
RENDERERS: dict[str, Callable[[Block, RunData], str]] = {
    "round-chart": render_round_chart,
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
    "labels": render_labels,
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
        # A top-level fill: rebuild the transcribed state and the display
        # names from this page alone, so nothing carries over from an earlier
        # fill and block order is free.
        run.transcribed.clear()
        ctx = _FillContext(errors, _prescan_claims(spans, run), _prescan_labels(spans, run))
    else:
        ctx = _FillContext(errors, outer.transcribed, outer.labels, outer.claim_measure, outer.claim_base)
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
    page = "".join(out)
    if outer is None:
        page = _tag_proposed_tests(page)
    return FillResult(page, errors, [])


# A next-step card's header row, as the writer types it.
_TEST_ROW_RE = re.compile(r'(<button\b[^>]*\bclass="test-row"[^>]*>)(.*?)(</button>)', re.S)
_PROPOSED_TAG = (
    '<span class="tag proposed" title="A test suggested for a later run; it has not been run, so it has no results">'
    "proposed, not run</span>"
)


def _tag_proposed_tests(page: str) -> str:
    """Mark every next-step card's header "proposed, not run".

    Parameters
    ----------
    page : str
        The filled page.

    Returns
    -------
    str
        The page with a neutral tag closing each ``button.test-row``, as the
        evidence cards close theirs with a check tag, so a reader skimming the
        headers can tell suggested tests from experiments that ran. A header
        that already has the tag is left alone.
    """

    def tag(m: re.Match) -> str:
        if 'class="tag proposed"' in m.group(2):
            return m.group(0)
        return m.group(1) + m.group(2) + _PROPOSED_TAG + m.group(3)

    return _TEST_ROW_RE.sub(tag, page)
