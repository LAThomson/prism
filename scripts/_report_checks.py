"""The builder's checks on a filled report page (spec section 5.4).

Value blocks make the key figures right by construction, so a key figure typed
bare in the writer's prose is an error. Other bare numbers are compared loosely
with the run's own figures and the unmatched ones become warnings for the cold
reader. A prose final answer that contradicts the log, a numbered claim
reference, and any external script are the other findings.
"""

from __future__ import annotations

import html
import itertools
import re

from _report_blocks import FillResult
from _report_data import RunData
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
# Characters of prose either side of an excerpt searched for a stated answer.
_WINDOW = 400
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
        the noise band, kappas, spend figures and the number of rounds and
        conditions.
    """
    known: list[float] = [float(len(run.rounds)), float(len(run.conditions))]
    for per_cond in run.rates.values():
        pcts = []
        for rate in per_cond.values():
            known += [float(rate.k), float(rate.n), rate.pct]
            pcts.append(rate.pct)
            lo, hi = rate.wilson95
            known += [lo, hi]
        # A writer's "fell by 40" is a difference of two rates.
        known += [abs(a - b) for a, b in itertools.combinations(pcts, 2)]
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
        written, dates, labels and ids excluded.
    """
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


def _answer_warnings(source: str, run: RunData) -> list[str]:
    """Warn where prose near an excerpt states an answer the log contradicts.

    Parameters
    ----------
    source : str
        The page source.
    run : RunData
        The loaded run, for each excerpt's log answer.

    Returns
    -------
    list[str]
        One warning per excerpt whose neighbouring prose names only the other
        answer. The prose either side of an excerpt stops at the next excerpt,
        and a window that also names the log's answer is left alone (a
        sentence such as "control answered NO, edited YES" sits before both).
    """
    spans = [m for m in re.finditer(r"<excerpt\b([^>]*?)(?:/>|>.*?</excerpt\s*>)", source, flags=re.S)]
    warnings = []
    for i, m in enumerate(spans):
        ref = re.search(r'\bsample\s*=\s*["\']([^"\']+)["\']', m.group(1))
        if ref is None:
            continue
        try:
            logged = get_sample(run, ref.group(1)).final_answer
        except Exception:  # noqa: BLE001 - fill() has already reported a bad reference
            continue
        found = {w for w in re.findall(r"\b(YES|NO)\b", logged)}
        if len(found) != 1:
            continue
        (log_answer,) = found
        before_from = spans[i - 1].end() if i else 0
        after_to = spans[i + 1].start() if i + 1 < len(spans) else len(source)
        window = _prose_text(source[before_from : m.start()])[-_WINDOW:] + " " + _prose_text(source[m.end() : after_to])[:_WINDOW]
        said = _stated_answers(window)
        if said and log_answer not in said:
            other = next(iter(said))
            warnings.append(
                f"prose near excerpt {ref.group(1)} says the answer was {other}, but the log's final answer is {log_answer}"
            )
    return warnings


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
        The same page with the findings added: errors for a bare key figure
        and for an external script; warnings for a bare number matching
        nothing in the run (integers up to 10 are too common to flag), a
        numbered claim reference, and a stated final answer that contradicts
        the log.
    """
    errors, warnings = list(filled.errors), list(filled.warnings)
    prose = _prose_text(source)

    # --- bare numbers
    key, other = _bare_numbers(prose)
    errors += [f"'{k}' is typed in the prose; use a value block so the page states the run's own figure" for k in key]
    known = _known_figures(run)
    for token in dict.fromkeys(other):
        value = float(token.replace(",", ""))
        if value <= 10 and value == int(value):
            continue
        if not any(abs(value - k) <= 0.051 for k in known):
            warnings.append(f"the number {token} is typed in the prose and matches no figure in the run")

    # --- references and answers
    warnings += [f"'{m.group(0)}' refers to a claim by number; claims are not numbered on the page" for m in _CLAIM_REF_RE.finditer(prose)]
    warnings += _answer_warnings(source, run)

    # --- output: the page loads no external script
    if _EXTERNAL_SCRIPT_RE.search(filled.html):
        errors.append("the page loads a script from a src; scripts must be inline so the page works offline")
    return FillResult(filled.html, errors, warnings)
