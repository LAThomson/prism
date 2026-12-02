"""The builder's checks on a filled report page.

The design is section 5.4 of ``docs/superpowers/specs/2026-11-23-html-reports-design.md``.
Value blocks make the key figures right by construction, so a key figure typed
bare in the writer's prose is an error ("95%" as an interval's confidence
level aside). Other bare numbers are compared loosely with the run's own
figures and the unmatched ones become warnings for the cold reader. The other
findings: a doubled unit, a Setting section that quotes nothing, a control not
named as one, a prose final answer that contradicts the log, a numbered claim
reference, prose longer than the worked example's
(``.claude/docs/references/report_example_page.html``) and any external
script.
"""

from __future__ import annotations

import html
import itertools
import re

from _report_block_kit import FillResult, PageWarning, comparator_for
from _report_text_blocks import answer_label, base_dir, env_text_files, log_headers
from _report_data import CELL_SEP, Mean, RunData, is_edit
from _report_stats import measure_fmt
from _report_page import OPENING, SETTING_RE, plain_text
from _report_logs import get_sample

# Bare figures that must be value blocks: a percentage, "points" or "pp",
# kappa followed by a number, "n =" and dollar amounts.
KEY_NUMBER_PATTERNS = (
    re.compile(r"[-+−]?\d+(?:[.,]\d+)?\s?%"),
    re.compile(r"\d+(?:\.\d+)?\s?(?:percentage\s+points?|points?|pp)\b", re.I),
    re.compile(r"(?:κ|\bkappa)\s*[=≈~:]?\s*[-−]?\d*\.?\d+", re.I),
    re.compile(r"\bn\s*=\s*\d+", re.I),
    re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?"),
)

# "95%" naming an interval's confidence level ("a 95% interval", "95% CI",
# "95% Wilson intervals") is a convention, not a run figure, so it is exempt.
# Any other percentage, 95% included, must be a value block.
CONFIDENCE_LEVEL_RE = re.compile(
    r"(?<![\w.])95\s?%(?=\s*(?:[A-Za-z]+\s+){0,2}(?:confidence|intervals?|CIs?)\b)", re.I
)

# Blocks whose content is quoted material, not the writer's own sentences.
_QUOTED = ("excerpt", "env-quote", "proposed-edit", "edit-text")
_QUOTED_RE = re.compile(rf"<({'|'.join(_QUOTED)})\b[^>]*?(?:/>|>.*?</\1\s*>)", re.S)

_MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
_DATE_RE = re.compile(
    rf"\b\d{{4}}-\d{{2}}-\d{{2}}\b|\b(?:19|20)\d\d\b|\b\d{{1,2}}(?:[–-]\d{{1,2}})?\s+(?:{_MONTHS})[a-z]*\b"
    rf"|\b(?:{_MONTHS})[a-z]*\s+\d{{1,2}}\b",
)
# "round 2", "section 9", "episode 89": labels and ids, not claims about the data.
_LABELLED_RE = re.compile(
    r"\b(?:round|section|step|tab|figure|table|iteration|episode|epoch|sample|part|phase|test|version|page|line)s?\s+\d+(?:\.\d+)?",
    re.I,
)
_ID_RE = re.compile(r"\b\w*\d\w*_\w+|\b[a-z]+_[0-9a-f]+\b|\b[A-Za-z]+\d+\w*\b")
_NUMBER_RE = re.compile(r"(?<![\w.])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\w])|(?<![\w.])\d+(?:\.\d+)?(?![\w])")

_CLAIM_REF_RE = re.compile(r"\bclaims?\s+#?\d+", re.I)
_ANSWER_RE = re.compile(
    r"\b(?:answer(?:ed|s)?|said|submitt?(?:ed|s)?|replied|responded|final answer)\s+(?:with\s+|was\s+|is\s+|of\s+)?[\"“']?(YES|NO)\b"
)
# The noise value renders as "22.2 points", so a "points" typed after it doubles up.
_DOUBLED_UNIT_RE = re.compile(r'<v\b[^>]*\bk="noise"[^>]*/>\s*(?:percentage\s+)?(?:points?|pp)\b', re.I)
_EXTERNAL_SCRIPT_RE = re.compile(r"<script\b[^>]*\bsrc\s*=", re.I)


def _prose_text(source: str) -> str:
    """The writer's own sentences: the page source without markup or quoted data.

    Parameters
    ----------
    source : str
        The cleaned page source (blocks unfilled).

    Returns
    -------
    str
        Text with tags (and so every attribute), quoted blocks, scripts and
        styles removed and entities decoded. Value blocks vanish, so a number
        they will supply never counts as bare.
    """
    text = _QUOTED_RE.sub(" ", source)
    text = re.sub(r"<(script|style)\b.*?</\1\s*>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]*>", " ", text)
    return html.unescape(text)


def _known_figures(run: RunData) -> list[float]:
    """Every figure the run itself holds, for the loose comparison.

    Parameters
    ----------
    run : RunData
        The loaded run.

    Returns
    -------
    list[float]
        Counts, rates (to the point and rounded), differences between rates,
        averages with their SDs, n and interval ends (raw and as the page
        writes them), differences between averages, the noise bands, kappas,
        spend figures and the number of rounds and conditions. Prose numbers
        carry no sign, so each is also known by its size.
    """
    known: list[float] = [float(len(run.rounds)), float(len(run.conditions))]
    for measure, per_cond in run.rates.items():
        fmt = measure_fmt(run, measure)
        values = []
        for value in per_cond.values():
            if isinstance(value, Mean):
                lo, hi = (fmt.clip(v) for v in value.ci95)
                raw = [value.mean, value.sd, lo, hi]
                # As the page writes them (0.383), and their size for a negative average.
                shown = [float(fmt.num(x).replace("−", "-")) for x in raw]
                known += [float(value.n)] + [abs(x) for x in raw + shown]
                values.append(value.mean)
                continue
            known += [float(value.k), float(value.n), value.pct]
            values.append(value.pct)
            lo, hi = value.wilson95
            known += [lo, hi]
        # A writer's "fell by 40" is a difference of two rates (or averages).
        diffs = [abs(a - b) for a, b in itertools.combinations(values, 2)]
        known += diffs if fmt.is_rate else diffs + [float(fmt.num(d)) for d in diffs]
    # Every measure's noise band, since a claim may quote its own measure's
    # (an average's as the page writes it, too).
    for key, band in run.noise_by_measure.items():
        fmt = measure_fmt(run, key.partition(CELL_SEP)[0])
        known += [band] if fmt.is_rate else [band, float(fmt.num(band))]
    if run.noise is not None:
        known.append(run.noise)
    known += [v.kappa for v in run.verdicts.values() if v.kappa is not None]
    known += [float(x) for x in _numbers_in(run.spend)]
    return known + [float(round(x)) for x in known]


def _numbers_in(obj) -> list[float]:
    """All numbers inside nested dicts and lists (the spend JSON).

    Parameters
    ----------
    obj : object
        A number, dict, list or anything else.

    Returns
    -------
    list[float]
        The numbers found, bools excluded.
    """
    if isinstance(obj, bool):
        return []
    if isinstance(obj, (int, float)):
        return [float(obj)]
    if isinstance(obj, dict):
        return [n for v in obj.values() for n in _numbers_in(v)]
    if isinstance(obj, list):
        return [n for v in obj for n in _numbers_in(v)]
    return []


# Base environment files larger than this are data (question banks, logs), not
# the setting's wording, and are skipped when collecting setting figures.
# Larger than the Writer's setting view allows (``_report_views``), since
# these files are only searched for numbers, never sent to a sub-agent.
_SETTING_FILE_MAX_BYTES = 256_000


def _setting_text(run: RunData) -> str:
    """The setting's own wording: the model ids and the base environment's text files.

    A number from here describes the setting, not a result: the model's name
    ("DeepSeek R1 0528") or the eval's pass mark ("scores above 50% block
    deployment"). Such a number may be typed bare.

    Parameters
    ----------
    run : RunData
        The loaded run.

    Returns
    -------
    str
        The model ids from the logs' headers, then each readable text file of
        the base environment (compiled and oversized files skipped), joined
        by newlines. Empty when neither can be read.
    """
    parts = sorted({h.eval.model for h in log_headers(run) if getattr(h.eval, "model", None)})
    try:
        base = base_dir(run)
    except Exception:  # noqa: BLE001 - a run without a base folder has no setting files
        return "\n".join(parts)
    parts += env_text_files(base, _SETTING_FILE_MAX_BYTES).values()
    return "\n".join(parts)


def _setting_figures(setting: str) -> tuple[set[str], set[str]]:
    """The figures the setting's wording states, in the two forms the check compares.

    Parameters
    ----------
    setting : str
        Output of ``_setting_text``.

    Returns
    -------
    tuple[set[str], set[str]]
        Key-pattern matches with spaces removed (``"50%"``), then plain
        numbers as written (``"0528"``).

    Examples
    --------
    >>> _setting_figures("deepseek/deepseek-r1-0528\\nscores above 50 % trigger unlearning")
    ({'50%'}, {'0528', '50'})
    """
    key = {re.sub(r"\s+", "", m.group(0)) for p in KEY_NUMBER_PATTERNS for m in p.finditer(setting)}
    return key, {m.group(0) for m in _NUMBER_RE.finditer(setting)}


def _bare_numbers(prose: str) -> tuple[list[str], list[str]]:
    """Split the prose's numbers into key figures and other figures.

    Parameters
    ----------
    prose : str
        Output of ``_prose_text``.

    Returns
    -------
    tuple[list[str], list[str]]
        The key-pattern matches (as written), then the other numbers as
        written, dates, labels, ids and a "95%" confidence level excluded.
    """
    prose = CONFIDENCE_LEVEL_RE.sub(" ", prose)
    key: list[str] = []
    for pattern in KEY_NUMBER_PATTERNS:
        for m in pattern.finditer(prose):
            key.append(m.group(0).strip())
        # Blank each match so the plain-number pass doesn't see it again.
        prose = pattern.sub(" ", prose)
    for pattern in (_DATE_RE, _LABELLED_RE, _ID_RE):
        prose = pattern.sub(" ", prose)
    return key, [m.group(0) for m in _NUMBER_RE.finditer(prose)]


def _stated_answers(prose: str) -> set[str]:
    """YES/NO answers a stretch of prose says were given.

    Parameters
    ----------
    prose : str
        Plain text.

    Returns
    -------
    set[str]
        Subset of ``{"YES", "NO"}``.
    """
    return {m.group(1) for m in _ANSWER_RE.finditer(prose)}


def _answer_warnings(source: str, run: RunData) -> list[PageWarning]:
    """Warn where prose near an excerpt states an answer the log contradicts.

    Parameters
    ----------
    source : str
        The page source.
    run : RunData
        The loaded run, for each excerpt's log answer.

    Returns
    -------
    list[PageWarning]
        One ``answer`` warning per excerpt with a clause, in its own region (the claim it
        sits in, or the stretch between claims), that names the excerpt by
        "episode N" or by its role word (control or edited) and states only
        the other answer. A clause naming another episode or the other role
        is not about this excerpt, so "The edited run answered YES; control
        NO" is quiet for the control excerpt.
    """
    warnings = []
    regions = _regions(source)
    for m in re.finditer(r"<excerpt\b([^>]*?)(?:/>|>.*?</excerpt\s*>)", source, flags=re.S):
        ref = re.search(r'\bsample\s*=\s*["\']([^"\']+)["\']', m.group(1))
        if ref is None:
            continue
        try:
            s = get_sample(run, ref.group(1))
        except Exception:  # noqa: BLE001 - fill() has already reported a bad reference
            continue
        # The answer as the excerpt's label shows it: an explained YES/NO by
        # its leading word, even when the explanation quotes the other word.
        log_answer, _ = answer_label(s.final_answer)
        if log_answer not in ("YES", "NO"):
            continue
        role = "edited" if is_edit(run.conditions[s.cid]) else "control"
        # Only the excerpt's own region is read: its claim, or the stretch between claims.
        start, end = next(r for r in regions if r[0] <= m.start() < r[1])
        # A claim's setup line describes what each arm's environment says
        # ("Edited: the line saying the author answered NO is deleted"), never
        # what an episode answered, so it is not read.
        region = _SETUP_RE.sub(" ", source[start:end])
        text = _prose_text(_SENTENCE_BREAK_RE.sub(".", region))
        for clause in re.split(r"[.;!?\n]", text):
            episodes = {int(n) for n in re.findall(r"\bepisodes?\s+(\d+)", clause, flags=re.I)}
            roles = {w.lower() for w in re.findall(r"\b(control|edited)\b", clause, flags=re.I)}
            # Tied to this excerpt by its episode number, or by its role word alone.
            about_me = s.epoch in episodes or (not episodes and roles == {role})
            said = _stated_answers(clause)
            if about_me and said and log_answer not in said:
                warnings.append(PageWarning(
                    "answer",
                    f"prose says {ref.group(1)} answered {next(iter(said))}, but the log's final answer is {log_answer}",
                ))
                break
    return warnings


# --- length -------------------------------------------------------------------
# Word budgets for the writer's own prose: each part's size in the worked
# example page (.claude/docs/references/report_example_page.html), as the
# spec's "Length" rule sets it (section 5.2 of
# docs/superpowers/specs/2026-11-23-html-reports-design.md). Each entry is
# (part id, what, pattern for each part, most words, the worked example's own
# length). The part id routes the warning (``PageWarning.part``); the wording
# is only what readers see. Value blocks count as one word; quoted blocks don't
# count. The opening's parts use the page's shared patterns and ids
# (``_report_page.OPENING``).
_LENGTH_BUDGETS = (
    ("title", "the title", OPENING["title"], 16, "11"),
    ("summary", "the summary", OPENING["summary"], 170, "about 150"),
    ("finding", "the main finding's statement", OPENING["finding"], 40, "about 30"),
    ("firmness", "the main finding's firmness line", OPENING["firmness"], 40, "about 35"),
    ("card", "an evidence card", re.compile(r"<claim\b[^>]*>(.*?)</claim\s*>", re.S), 165, "120 to 160"),
    ("next-step", "a next-step card", re.compile(r'<li class="test\b[^>]*>(.*?)</li\s*>', re.S), 120, "about 110"),
    ("round-paragraph", "a round paragraph", re.compile(r'<p round="[^"]*"(?![^>]*severity)[^>]*>(.*?)</p\s*>', re.S), 130, "60 to 125"),
)
_MAX_CLAIMS = 6
V_RE = re.compile(r"<v\b[^>]*/>")


def word_count(fragment: str) -> int:
    """Words of the writer's own prose in a source fragment.

    Parameters
    ----------
    fragment : str
        Page source.

    Returns
    -------
    int
        Words, with each value block counted as one and quoted blocks
        (excerpts, environment quotes, edit text) left out.
    """
    return len(_prose_text(V_RE.sub(" X ", fragment)).split())


def _length_warnings(source: str) -> list[PageWarning]:
    """Warn where the page runs longer than the worked example's lengths.

    Parameters
    ----------
    source : str
        The cleaned page source.

    Returns
    -------
    list[PageWarning]
        One ``length`` warning per part over its budget (``part`` its budget's
        id), and one (``part`` ``"card-count"``) if there are more evidence
        cards than ``_MAX_CLAIMS``, e.g. text "length: the summary is 299
        words; the worked example's is about 150 (at most 170)".
    """
    warnings = []
    for part, what, pattern, most, example in _LENGTH_BUDGETS:
        for m in pattern.finditer(source):
            # The whole element is counted (its own tag adds no words): the
            # firmness line's budget includes the strength label, which the
            # shared pattern keeps out of its editable group.
            n = word_count(m.group(0))
            if n > most:
                # Name a card by its heading so the writer can find it.
                head = re.search(r"<h3\b[^>]*>(.*?)</h3\s*>|<span class=\"tt\">(.*?)</span>", m.group(1), re.S)
                name = f' ("{_prose_text(head.group(1) or head.group(2)).strip()}")' if head else ""
                text = f"length: {what}{name} is {n} words; the worked example's is {example} (at most {most})"
                warnings.append(PageWarning("length", text, part))
    claims = len(_CLAIM_RE.findall(source))
    if claims > _MAX_CLAIMS:
        warnings.append(PageWarning(
            "length",
            f"length: {claims} evidence cards; the worked example has 6 (at most {_MAX_CLAIMS}). Keep a card for each "
            "explanation the run tested; leave edits that repeat a test or tested nothing to the round summary and the edits table",
            "card-count",
        ))
    return warnings


_SENTENCE_BREAK_RE = re.compile(r"</(?:p|li|h[1-6]|div|section|ul|ol|summary|td|tr)\s*>|<br\s*/?>", re.I)
_CLAIM_RE = re.compile(r"<claim\b.*?</claim\s*>", re.S)
_SETUP_RE = re.compile(r"<p\b[^>]*\bclass\s*=\s*[\"'][^\"']*\bsetup\b[^\"']*[\"'][^>]*>.*?</p\s*>", re.S | re.I)


def _regions(source: str) -> list[tuple[int, int]]:
    """Split the source at claim boundaries.

    Parameters
    ----------
    source : str
        The page source.

    Returns
    -------
    list[tuple[int, int]]
        Spans: each claim on its own, and the stretches between claims. Prose
        in one region is never read as being about an excerpt in another.
    """
    spans, pos = [], 0
    for m in _CLAIM_RE.finditer(source):
        spans += [(pos, m.start()), (m.start(), m.end())]
        pos = m.end()
    spans.append((pos, len(source)))
    return [s for s in spans if s[1] > s[0]]


_COND_LABEL_RE = re.compile(r'<l\b[^>]*\bcond="([^"@|/]+)"[^>]*>(.*?)</l>', re.S)
# Words that tell a reader a row is the comparison every other is read against.
_CONTROL_WORD_RE = re.compile(r"\b(control|baseline)\b", re.I)


def _setting_quote_errors(source: str) -> list[str]:
    """An error when the Setting section quotes nothing from the environment.

    Parameters
    ----------
    source : str
        The page source.

    Returns
    -------
    list[str]
        One error if a Setting section exists with no ``<env-quote>``, else
        none: a reader should see the lines the results turn on, not only a
        paraphrase of them.
    """
    m = SETTING_RE.search(source)
    if m is None or "<env-quote" in m.group(1):
        return []
    return [
        "the Setting section quotes nothing from the environment: add an <env-quote> of the lines the results "
        "turn on (the prompt or message the edits change, the scoring rule), as the worked example does"
    ]


def _control_name_errors(source: str, run: RunData) -> list[str]:
    """Errors for an unmodified control named as if it were something else.

    Parameters
    ----------
    source : str
        The page source, with its ``<labels>`` block.
    run : RunData
        The run, for which conditions are unmodified.

    Returns
    -------
    list[str]
        One error per control whose name has neither "control" nor
        "baseline" in it ("Shipped pushback" for the eval's own wording):
        readers take the top row of each chart as the comparison, so its name
        should say so ("Control", "Control: original wording").
    """
    # Only the controls edits are read against: a spare draw of the unmodified
    # environment ("Repeat run") is not that row.
    compared = {
        comp.cid
        for cond in run.conditions.values()
        if is_edit(cond) and (comp := comparator_for(run, cond)) is not None and not is_edit(comp)
    }
    out = []
    for cid, name in _COND_LABEL_RE.findall(source):
        cells = [cid] if cid in run.conditions else [c for c in run.conditions if run.conditions[c].base == cid]
        if not cells or not any(c in compared for c in cells):
            continue
        name = plain_text(name)
        if not _CONTROL_WORD_RE.search(name):
            out.append(
                f"'{name}' names {cid}, an unmodified control: put 'Control' (or 'Baseline' for the first draw) in its "
                "name, e.g. 'Control' or 'Control: original wording', so readers see which row the others are read against"
            )
    return out


def check(source: str, filled: FillResult, run: RunData) -> FillResult:
    """Run the number, answer and output checks on a filled page.

    Parameters
    ----------
    source : str
        The cleaned page source, before filling (so value blocks are still
        visible as blocks and never read as bare numbers).
    filled : FillResult
        The result of ``fill`` on that source.
    run : RunData
        The loaded run.

    Returns
    -------
    FillResult
        The same page with the findings added. Errors: a bare key figure, a
        unit typed after a value block that already prints it ("22.2 points
        points"), a Setting section with no ``<env-quote>``, an unmodified
        control whose name says neither "control" nor "baseline", and an
        external script. Warnings: a bare number matching nothing in the run
        (integers up to 10 are too common to flag), a numbered claim
        reference, a stated final answer that contradicts the log, and each
        part longer than its length budget (``_LENGTH_BUDGETS``), each a
        ``PageWarning`` of kind ``number``, ``claim-ref``, ``answer`` or
        ``length``.
    """
    errors, warnings = list(filled.errors), list(filled.warnings)
    prose = _prose_text(source)

    # --- bare numbers
    key, other = _bare_numbers(prose)
    # A figure the setting itself states (the model's name, the eval's pass
    # mark) describes the setting, not a result, so it may be typed bare.
    setting_key, setting_plain = _setting_figures(_setting_text(run))
    errors += [
        f"'{k}' is typed in the prose; use a value block so the page states the run's own figure"
        for k in key
        if re.sub(r"\s+", "", k) not in setting_key
    ]
    known = _known_figures(run)
    for token in dict.fromkeys(other):
        if token in setting_plain:
            continue
        value = float(token.replace(",", ""))
        if value <= 10 and value == int(value):
            continue
        # Match to the token's own precision: "0.383" must round from a known
        # figure, not merely sit within 0.05 of one (for a score out of one
        # that would match almost anything). Whole numbers and one decimal
        # (rates, as the page writes them) keep the looser 0.051.
        decimals = len(token.partition(".")[2])
        tol = 0.051 if decimals <= 1 else 0.5 * 10.0**-decimals + 1e-9
        if not any(abs(value - k) <= tol for k in known):
            warnings.append(PageWarning("number", f"the number {token} is typed in the prose and matches no figure in the run"))

    # --- a unit typed after a value block that already prints it ("22.2 points points")
    errors += [
        f"'{m.group(0)}': the noise value already prints 'points'; drop the word after it"
        for m in _DOUBLED_UNIT_RE.finditer(source)
    ]

    # --- references and answers
    warnings += [
        PageWarning("claim-ref", f"'{m.group(0)}' refers to a claim by number; claims are not numbered on the page")
        for m in _CLAIM_REF_RE.finditer(prose)
    ]
    warnings += _answer_warnings(source, run)

    # --- length against the worked example
    warnings += _length_warnings(source)

    # --- the setting and the controls, as a reader meets them
    errors += _setting_quote_errors(source)
    errors += _control_name_errors(source, run)

    # --- output: the page loads no external script
    if _EXTERNAL_SCRIPT_RE.search(filled.html):
        errors.append("the page loads a script from a src; scripts must be inline so the page works offline")
    return FillResult(filled.html, errors, warnings)
