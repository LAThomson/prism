"""Page source parsing and the block dispatch of the HTML report.

The Reporter writes a page source: HTML prose with custom-element "data
blocks" (section 5.3 of ``docs/superpowers/specs/2026-11-23-html-reports-design.md``,
taught to the Writer by its contract). ``fill`` replaces each block with markup built from
the run's data, so every figure, quote and final answer is exact. Writer prose
outside the blocks passes through byte for byte. The renderers live in
``_report_block_kit`` (shared pieces and display names), ``_report_text_blocks``
and ``_report_claim_blocks``; this module parses the page, dispatches each
block through ``RENDERERS`` and re-exports every name the rest of the
codebase imports from here. A known block with no renderer is left in place
untouched.
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Callable

import _report_block_kit as _kit
from _report_block_kit import (  # noqa: F401 - re-exported private names
    _ABOUT_MAX_WORDS,
    _ATTR_RE,
    _CHANGE_CONTEXT_WORDS,
    _CONTEXT_CHARS,
    _L_RE,
    _LONG_CHANGE_WORDS,
    _SENTENCE_END_RE,
    _TABLE_CELL_WORDS,
    _TABLE_CONTEXT_WORDS,
    _TABLE_REGIONS,
    Block,
    FillResult,
    _clean_name,
    _claim_measure,
    _comparator_for,
    _condition,
    _control_for,
    _fill_nested,
    _Figures,
    _FillContext,
    _highlight,
    _label,
    _need,
    _parse_labels,
    _value_measure,
    cells_of,
    cond_about,
    cond_label,
    measure_label,
    model_label,
    noise_for,
    render_labels,
    round_label,
)
from _report_claim_blocks import (  # noqa: F401 - re-exported names
    _CAPTION_EXTRA_RE,
    _CARD_PLOT_TAGS,
    _REASONS,
    _SHOW_RE,
    FIGURE_KINDS,
    RETIRED_KINDS,
    _check_tag,
    _figures,
    _list,
    _order_card,
    _plain_reason,
    _prescan_claims,
    _prescan_labels,
    _record_figures,
    _signed,
    _TopLevel,
    _transcribed_figures,
    _wording,
    check_caption,
    chart_conds,
    chart_measure,
    figure_html,
    measure_desc,
    rates_only,
    render_chart,
    render_claim,
    render_edits_table,
    render_predict_plot,
    render_rate_grid,
    render_rate_plot,
    render_round_chart,
    render_rounds,
    role_of,
    shown_names,
)
from _report_data import ReportDataError, RunData
from _report_text_blocks import (  # noqa: F401 - re-exported names
    _ANSWER_MAX,
    _CODE_CONTEXT_LINES,
    _CODE_SUFFIXES,
    _DUMP_MARKER_RE,
    _HASH_COMMENT_SUFFIXES,
    _LEADING_VERDICT_RE,
    _PROVIDERS,
    _answer_label,
    _base_dir,
    _before_dir,
    _code_scan,
    _date_range,
    _diff_spans,
    _draft_diff,
    _highlight_code,
    _log_headers,
    _read_base_file,
    _short_change,
    _strip_dump_markers,
    _transcribed_rate,
    _tree_files,
    render_cost_table,
    render_edit_text,
    render_env_quote,
    render_excerpt,
    render_proposed_edit,
    render_run_facts,
    render_v,
)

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
    outer = _kit._CTX
    if outer is None:
        # A top-level fill: rebuild the transcribed state and the display
        # names from this page alone, so nothing carries over from an earlier
        # fill and block order is free.
        run.transcribed.clear()
        ctx = _FillContext(errors, _prescan_claims(spans, run), _prescan_labels(spans, run))
    else:
        ctx = _FillContext(errors, outer.transcribed, outer.labels, outer.claim_measure, outer.claim_base)
    _kit._CTX = ctx  # nested blocks report into this call's errors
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
    _kit._CTX = outer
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
