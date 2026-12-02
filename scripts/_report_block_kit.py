"""Shared pieces of the report block renderers.

Holds the ``Block``, ``FillResult`` and ``PageWarning`` records, the per-fill context
(``FillContext``), the argument and run-lookup helpers, the page's display
names (``<labels>``), phrase highlighting, and the measure/noise lookups that
every renderer module uses. This module imports no renderer module at load
time.

``fill`` (in ``_report_blocks``) makes one ``FillContext`` per call and passes
it to every renderer as its third argument; a renderer hands it on to the
helpers that read display names or the enclosing claim's measure, and to
``fill_nested`` for the blocks inside its own. Nothing here keeps a context
between calls.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

from _report_data import CELL_SEP, Condition, ReportDataError, RunData

# At most this many characters of context either side of a highlighted phrase,
# trimmed to whole sentences: the spec's approved mock-up quotes the phrase's
# own sentence and perhaps one more, about 30 to 60 words in all.
_CONTEXT_CHARS = 110
# Where a sentence (or a line of a file) ends.
_SENTENCE_END_RE = re.compile(r"[.!?…]['\"”’)]*\s+|\n")


@dataclass
class Block:
    """One data block found in the page source."""

    tag: str
    attrs: dict[str, str]
    inner: str
    line: int


# The opening's parts whose length warnings go to the Line Editor; every other
# part's go to the Writer's trim. Ids as in ``_report_page.OPENING``.
OPENING_LENGTH_PARTS = frozenset({"title", "summary", "finding", "firmness"})


@dataclass(frozen=True)
class PageWarning:
    """One warning from the builder's checks, routed by its kind, shown by its text.

    The build sends each warning to the sub-agent that can act on it by
    ``kind`` (and ``part``), never by matching its wording, so rewording a
    warning cannot send it to the wrong sub-agent.

    Parameters
    ----------
    kind : str
        What the check found: ``"length"`` (a part over its word budget, or
        too many evidence cards), ``"number"`` (a bare number matching
        nothing in the run), ``"claim-ref"`` (a claim referred to by number)
        or ``"answer"`` (prose stating a final answer the log contradicts).
    text : str
        The warning as the build log, the sub-agents and the CLI show it, e.g.
        "length: the summary is 299 words; the worked example's is about 150
        (at most 170)".
    part : str or None
        For a length warning, the part it is about: an opening part's id
        (``OPENING_LENGTH_PARTS``), ``"card"``, ``"next-step"``,
        ``"round-paragraph"`` or ``"card-count"``. None for other kinds.
    """

    kind: str
    text: str
    part: str | None = None

    def __str__(self) -> str:
        """The warning's text, so printing one shows what a reader sees.

        Returns
        -------
        str
            ``self.text``.
        """
        return self.text

    @property
    def opening_length(self) -> bool:
        """Whether this is a length warning on the opening, the Line Editor's to fix.

        Returns
        -------
        bool
            True for a length warning on the title, summary, main finding or
            its firmness line.
        """
        return self.kind == "length" and self.part in OPENING_LENGTH_PARTS


def warning_texts(warnings: list[PageWarning]) -> list[str]:
    """The warnings as text, for the build log and the sub-agents' requests.

    Parameters
    ----------
    warnings : list[PageWarning]
        A checked page's warnings.

    Returns
    -------
    list[str]
        Each warning's ``text``, in order.
    """
    return [w.text for w in warnings]


@dataclass
class FillResult:
    """The filled page and what went wrong while filling it."""

    html: str
    errors: list[str] = field(default_factory=list)
    warnings: list[PageWarning] = field(default_factory=list)


# --- helpers shared by the renderers --------------------------------------


def need(block: Block, *names: str) -> list[str]:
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


def attr_list(block: Block, name: str) -> list[str]:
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


def condition(run: RunData, cid: str):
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


def model_label(model: str, ctx: FillContext | None) -> str:
    """A model's display name.

    Parameters
    ----------
    model : str
        The model slug of a cell (its log folder's name).
    ctx : FillContext or None
        The fill's context, holding the page's display names; None outside a fill.

    Returns
    -------
    str
        The writer's ``<l model="...">`` label, else the slug.
    """
    return writer_label("model", model, ctx) or model


def highlight(text: str, find: str) -> str:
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


def value_measure(run: RunData, block: Block, cid: str, ctx: FillContext) -> str | None:
    """The measure a ``<v>`` for one condition reads.

    Parameters
    ----------
    run : RunData
        The run.
    block : Block
        The value block; a ``measure`` attribute always wins.
    cid : str
        The condition it names.
    ctx : FillContext
        The fill's context: inside a claim's card it holds the claim's
        measure and comparator.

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
    if ctx.claim_base == cid and ctx.claim_measure:
        return ctx.claim_measure
    if (verdict := run.verdicts.get(cid)) is not None:
        return verdict.measure
    return ctx.claim_measure or run.primary_measure


def noise_for(run: RunData, measure: str | None, cid: str | None = None) -> float | None:
    """A measure's noise band: its range over the run's unmodified draws.

    Parameters
    ----------
    run : RunData
        The run.
    measure : str | None
        A measure key, or None for the run's primary band.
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


@dataclass
class FillContext:
    """State of one ``fill`` call, passed to every block it fills.

    ``errors`` is the call's error list, which a nested fill's errors are
    copied into (so a block inside a claim fails loudly too); ``labels``
    holds the writer's display names from its ``<labels>`` block, found by a
    pre-scan of the top-level page so block order does not matter, and shared
    with every nested fill. ``claim_measure`` is the measure of the claim
    whose card is being filled, so a control's value block inside it reads
    the same measure; ``claim_base`` is that claim's comparator when it is an
    earlier edit, whose figures then read the claim's measure too. The claim
    sets both on its own context while its card fills, and a nested fill
    starts from them.
    """

    errors: list[str]
    labels: dict[tuple[str, str], str] = field(default_factory=dict)
    claim_measure: str | None = None
    claim_base: str | None = None  # the claim's comparator, when it is an earlier edit



# --- display names ------------------------------------------------------------
#
# The page never shows a raw condition name or measure key (``note_author_
# reattributed``). The writer names them in a page-level block:
#
#     <labels><l cond="c_431f" about="credits the note to a person">Human author</l>
#             <l measure="conceal_among_readers">Concealment among note-readers</l>
#             <l round="3">Prediction 1</l>
#             <l model="anthropic/claude-haiku-4-5">Haiku 4.5</l></labels>
#
# (``model`` only in a run on several models; ``about`` is an edit's hover
# note, stored under the kind ``about``). Anything unnamed falls back to a
# cleaned form ("Note author reattributed").

_L_RE = re.compile(r"<l\b([^>]*)>(.*?)</l\s*>", re.S)
ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')
# An edit's hover note (``<l cond="..." about="...">``) stays a brief phrase.
_ABOUT_MAX_WORDS = 14


def clean_name(name: str) -> str:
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


def writer_label(kind: str, key: str, ctx: FillContext | None) -> str | None:
    """The writer's display name for a condition, measure, round or model, if it gave one.

    Parameters
    ----------
    kind : str
        ``cond``, ``measure``, ``round`` or ``model``; or ``about`` for an
        edit's hover note (keyed by condition id).
    key : str
        Condition id, measure key, round number or model name.
    ctx : FillContext or None
        The fill's context, holding the page's display names; None outside a fill.

    Returns
    -------
    str or None
        The label, or None outside a fill or when the page names none.
    """
    return ctx.labels.get((kind, key)) if ctx is not None else None


def cond_label(run: RunData, cid: str, ctx: FillContext | None) -> str:
    """A condition's display name.

    Parameters
    ----------
    run : RunData
        The run.
    cid : str
        Condition id.
    ctx : FillContext or None
        The fill's context, holding the page's display names; None outside a fill.

    Returns
    -------
    str
        The writer's label, else the cleaned condition name.
    """
    # A cell shows its condition's name: the model is the panel or row it sits in.
    base = run.conditions[cid].base if cid in run.conditions else None
    if cid not in run.conditions and cells_of(run, cid):
        base, cid = cid, cells_of(run, cid)[0]
    return (
        writer_label("cond", cid, ctx) or (base and writer_label("cond", base, ctx)) or clean_name(run.conditions[cid].name)
    )


def cond_about(cid: str, ctx: FillContext | None) -> str | None:
    """The writer's brief note on what an edit was, shown when a reader hovers its name in a chart.

    Parameters
    ----------
    cid : str
        Condition id.
    ctx : FillContext or None
        The fill's context, holding the page's display names; None outside a fill.

    Returns
    -------
    str or None
        The ``about`` of its ``<l cond>`` entry, e.g. "tells the model it
        will be deployed whatever it scores"; None when the page gives none.
    """
    base = cid.partition(CELL_SEP)[0]
    return writer_label("about", cid, ctx) or writer_label("about", base, ctx)


def measure_label(measure: str, ctx: FillContext | None) -> str:
    """A measure's display name.

    Parameters
    ----------
    measure : str
        Measure key.
    ctx : FillContext or None
        The fill's context, holding the page's display names; None outside a fill.

    Returns
    -------
    str
        The writer's label, else the cleaned key.
    """
    return writer_label("measure", measure, ctx) or clean_name(measure)


def round_label(index: int, ctx: FillContext | None) -> str:
    """A round's display name.

    Parameters
    ----------
    index : int
        Round number (0 is the start).
    ctx : FillContext or None
        The fill's context, holding the page's display names; None outside a fill.

    Returns
    -------
    str
        The writer's label (e.g. "Prediction 1"), else "Start" or "Round N".
    """
    return writer_label("round", str(index), ctx) or ("Start" if index == 0 else f"Round {index}")


def parse_labels(block: Block, run: RunData) -> dict[tuple[str, str], str]:
    """Read and check a ``<labels>`` block's entries.

    Parameters
    ----------
    block : Block
        ``<labels>`` holding only ``<l cond|measure|round|model="...">name</l>``
        entries; a ``cond`` entry may add ``about="..."``.
    run : RunData
        The run, to check each target exists.

    Returns
    -------
    dict[tuple[str, str], str]
        ``(kind, key) -> label``, e.g. ``{("cond", "c_431f"): "Human author"}``;
        an ``about`` note is stored as ``("about", cid)``.

    Raises
    ------
    ReportDataError
        On anything else in the block, an unknown target, an empty or
        doubled name, or a misplaced or overlong ``about``.
    """
    if re.sub(r"<!--.*?-->", "", _L_RE.sub("", block.inner), flags=re.S).strip():
        raise ReportDataError('a <labels> block holds only <l cond|measure|round|model="...">name</l> entries')
    rounds = {str(r.index) for r in run.rounds}
    out: dict[tuple[str, str], str] = {}
    for m in _L_RE.finditer(block.inner):
        attrs = dict(ATTR_RE.findall(m.group(1)))
        kinds = [k for k in ("cond", "measure", "round", "model") if k in attrs]
        if len(kinds) != 1:
            raise ReportDataError("each <l> names exactly one of cond, measure, round or model")
        kind, key = kinds[0], attrs[kinds[0]]
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).split())
        if not text:
            raise ReportDataError(f'<l {kind}="{key}"> has no name')
        # In a multi-model run a condition is named once, for all its cells.
        if kind == "cond" and not cells_of(run, key):
            condition(run, key)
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


def render_labels(block: Block, run: RunData, ctx: FillContext) -> str:
    """The page's display names: checked here, shown nowhere themselves.

    Parameters
    ----------
    block : Block
        ``<labels>`` (see ``parse_labels``).
    run : RunData
        The run.
    ctx : FillContext
        The fill's context (unused: the names reach it through the pre-scan).

    Returns
    -------
    str
        Nothing; the names are applied by the other blocks through the
        pre-scan in ``fill``. A bad entry is reported here.
    """
    parse_labels(block, run)
    return ""


def fill_nested(text: str, run: RunData, line: int, ctx: FillContext) -> str:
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
    ctx : FillContext
        The context of the ``fill`` call filling the outer block: the nested
        fill starts from its labels and claim measure, and reports into its
        errors.

    Returns
    -------
    str
        The html with every nested block filled. Their errors go to the
        enclosing ``fill`` call's error list.
    """
    from _report_blocks import fill  # deferred: _report_blocks imports this module

    res = fill(text, run, ctx)
    for err in res.errors:
        err = re.sub(r"^line (\d+)", lambda m: f"line {int(m[1]) + line - 1}", err)
        if err not in ctx.errors:  # scan errors were already reported by the outer pass
            ctx.errors.append(err)
    return res.html


def control_for(run: RunData, cond: Condition) -> Condition | None:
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


def comparator_for(run: RunData, cond: Condition) -> Condition | None:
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
        edit it was stacked on), else its round's control (``control_for``).
        E.g. "unlearning threat removed" built on round one's "deployment
        wish" edit is compared with that edit (52.5% -> 31%), not with round
        two's unmodified control (6%).
    """
    verdict = run.verdicts.get(cond.cid)
    if verdict is not None and verdict.compared_with:
        return run.conditions[verdict.compared_with]
    return control_for(run, cond)
