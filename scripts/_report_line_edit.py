"""The plain-English line edit of a report page's opening.

After the Writer's revision, the builder hands the page's opening (title,
summary, scope note, main finding, firmness line and the Setting section's
paragraphs) to the Report Line Editor, which reads it the way a newcomer would
and returns sentence-level rewrites. This module builds what the editor sees,
parses its reply and applies the rewrites one at a time: each is kept only if
the page still passes every check with no new warning, so a rewrite can make a
sentence plainer but can never change a figure or break the page.

The editor's reply carries one ``### Edits`` heading over a fenced JSON list::

    [{"part": "summary", "old": "<exact source text>", "new": "<rewrite>", "why": "..."}]

``old`` is one or more whole sentences copied exactly from that part's source;
``new`` is their rewrite in the same source form (value blocks kept as they
are), or "" to delete them.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable

from _report_block_kit import FillResult, PageWarning
from _report_checks import V_RE, word_count
from _report_page import OPENING_PARTS, SETTING_RE, plain_text

# --- finding the opening ---------------------------------------------------------

# The opening's single-element parts and the Setting section are found with the
# page's shared patterns (``_report_page``), the ones the length checks use.
# Inside Setting: a prose paragraph (editable), or a quote from the run's files
# (an env-quote in the source, a div.doc once filled; shown, never edited).
_SETTING_CHILD_RE = re.compile(
    r"<p>(.*?)</p>|<env-quote\b[^>]*?(?:/>|>.*?</env-quote\s*>)|<div class=\"doc\">(.*?)</div>", re.S
)

# Markup a rewrite may add: inline code for a file name, emphasis (bold or italic). Anything
# else must already be in the text it replaces.
_ADDABLE_TAGS = {"code", "em", "strong"}
_TAG_RE = re.compile(r"</?([a-zA-Z][\w-]*)\b[^>]*>")
# A rewrite may run this many words longer than what it replaces (room to say
# what a term means); beyond that it is padding.
_MAX_ADDED_WORDS = 12


@dataclass
class Part:
    """One editable part of the opening.

    Attributes
    ----------
    id : str
        ``title``, ``summary``, ``scope``, ``finding``, ``firmness`` or
        ``setting-<n>`` (the Setting section's n-th paragraph, from 1).
    label : str
        What a reader would call it.
    start, end : int
        The editable text's span in the page source.
    """

    id: str
    label: str
    start: int
    end: int


def opening_parts(source: str) -> list[Part]:
    """Find the opening's editable parts in a page source, in page order.

    Parameters
    ----------
    source : str
        The page source (block form).

    Returns
    -------
    list[Part]
        The parts present; a page with no Setting section has no
        ``setting-<n>`` parts.
    """
    parts = []
    for pid, label, pattern in OPENING_PARTS:
        m = pattern.search(source)
        if m:
            parts.append(Part(pid, label, m.start(1), m.end(1)))
    setting = SETTING_RE.search(source)
    if setting:
        n = 0
        for child in _SETTING_CHILD_RE.finditer(setting.group(1)):
            if child.group(0).startswith("<p>"):
                n += 1
                offset = setting.start(1) + child.start(1)
                parts.append(Part(f"setting-{n}", f"Setting, paragraph {n}", offset, offset + len(child.group(1))))
    return sorted(parts, key=lambda p: p.start)


def opening_view(source: str, filled: str) -> str:
    """The opening as the editor sees it: each part as read, then its source.

    The filled page supplies what a reader sees (value blocks as figures,
    quotes from the run's files); the source supplies the exact text a
    rewrite must copy. The Setting section's quotes appear between its
    paragraphs, marked fixed, so the paragraphs read in context.

    Parameters
    ----------
    source : str
        The page source.
    filled : str
        The same page, filled (``FillResult.html``).

    Returns
    -------
    str
        Markdown, one ``#### <part id>`` per part, in page order.
    """
    out = []
    for pid, label, pattern in OPENING_PARTS:
        src, page = pattern.search(source), pattern.search(filled)
        if src and page:
            out.append(_part_block(pid, label, plain_text(page.group(1)), src.group(1)))
    src_setting, page_setting = SETTING_RE.search(source), SETTING_RE.search(filled)
    if src_setting and page_setting:
        out.append("### Setting section")
        src_paras = [m.group(1) for m in _SETTING_CHILD_RE.finditer(src_setting.group(1)) if m.group(0).startswith("<p>")]
        n = 0
        for child in _SETTING_CHILD_RE.finditer(page_setting.group(1)):
            if child.group(0).startswith("<p>") and n < len(src_paras):
                n += 1
                out.append(_part_block(f"setting-{n}", f"Setting, paragraph {n}", plain_text(child.group(1)), src_paras[n - 1]))
            elif child.group(2) is not None:
                # A quote: the filled block leads with its file name.
                m = re.match(r'\s*<span class="s">(.*?)</span>(.*)', child.group(2), re.S)
                name, quote = (m.group(1), m.group(2)) if m else ("the run's files", child.group(2))
                out.append(f"> Quoted from {plain_text(name)} (fixed, not editable): {plain_text(quote)}")
    return "\n\n".join(out)


def _part_block(pid: str, label: str, reads: str, src: str) -> str:
    """One part of the editor's view; its source is shown only where it differs from the text read.

    Parameters
    ----------
    pid : str
        The part's id, e.g. ``"summary"`` or ``"setting-2"``.
    label : str
        What a reader calls it, e.g. ``"Summary"``.
    reads : str
        The part as a reader sees it (from the filled page), on one line.
    src : str
        The part's page source, which a rewrite must copy from.

    Returns
    -------
    str
        A ``#### <pid>`` markdown block: the text read, then the source in an
        html fence when it differs (value blocks, markup).
    """
    block = f"#### {pid}\n\n{label}. Reads as:\n\n{reads}"
    src = " ".join(src.split())
    if src != reads:
        block += f"\n\nSource:\n\n```html\n{src}\n```"
    return block


# --- the editor's reply ----------------------------------------------------------

_EDITS_RE = re.compile(r"^#+\s*Edits\s*$(.*)", re.S | re.M | re.I)
_FENCE_RE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.S)


def parse_edits(reply: str) -> list[dict]:
    """Read the edits from the editor's reply.

    Parameters
    ----------
    reply : str
        The editor's report: an ``### Edits`` heading over a fenced JSON list.

    Returns
    -------
    list[dict]
        Each edit's ``part``, ``old``, ``new`` and ``why`` (all strings).

    Raises
    ------
    ValueError
        If the heading, the fence or the JSON list is missing or malformed.
    """
    section = _EDITS_RE.search(reply)
    if not section:
        raise ValueError("the reply has no `### Edits` heading")
    fence = _FENCE_RE.search(section.group(1))
    if not fence:
        raise ValueError("the Edits section has no fenced JSON list")
    edits = json.loads(fence.group(1))
    if not isinstance(edits, list):
        raise ValueError("the Edits JSON is not a list")
    out = []
    for e in edits:
        if not isinstance(e, dict) or not all(isinstance(e.get(k), str) for k in ("part", "old", "new")):
            raise ValueError(f"an edit lacks part, old or new as text: {str(e)[:120]}")
        out.append({"part": e["part"], "old": e["old"], "new": e["new"], "why": str(e.get("why", ""))})
    return out


# --- applying the edits ----------------------------------------------------------


def same_warnings(warnings: list[PageWarning]) -> set[str]:
    """Warnings with their figures blanked, for telling whether a page gained one.

    Parameters
    ----------
    warnings : list[PageWarning]
        A checked page's warnings.

    Returns
    -------
    set[str]
        Each warning's text with every number made ``#``, so "the summary is
        173 words" and "the summary is 168 words" count as the same warning.
    """
    return {re.sub(r"\d+", "#", w.text) for w in warnings}


def _find(text: str, old: str) -> list[re.Match]:
    """Where ``old`` occurs in ``text``, any run of whitespace matching any other.

    The editor sees each source with its line breaks collapsed, so its ``old``
    may join lines the source breaks.

    Parameters
    ----------
    text : str
        A part's page source.
    old : str
        The text an edit replaces.

    Returns
    -------
    list[re.Match]
        Every match, in order; empty when ``old`` is blank or absent.
    """
    pattern = r"\s+".join(re.escape(w) for w in old.split())
    return list(re.finditer(pattern, text)) if pattern else []


def _refusal(source: str, edit: dict, parts: dict[str, Part]) -> str | None:
    """Why an edit cannot be applied as written, or None if it can.

    Parameters
    ----------
    source : str
        The page source.
    edit : dict
        One edit from ``parse_edits``.
    parts : dict[str, Part]
        The opening's parts by id (``opening_parts``).

    Returns
    -------
    str or None
        The reason, e.g. "new adds or changes a value block": an unknown
        part, an ``old`` not found exactly once in it, a changed value block,
        added markup beyond ``_ADDABLE_TAGS``, or more than
        ``_MAX_ADDED_WORDS`` extra words.
    """
    part = parts.get(edit["part"])
    if part is None:
        return f"no part called '{edit['part']}' in the opening"
    old, new = edit["old"], edit["new"]
    if not old.strip():
        return "old is empty"
    if len(_find(source[part.start : part.end], old)) != 1:
        return "old is not found exactly once in that part"
    if not set(V_RE.findall(new)) <= set(V_RE.findall(old)):
        return "new adds or changes a value block"
    added = {t.lower() for t in _TAG_RE.findall(V_RE.sub("", new))} - {
        t.lower() for t in _TAG_RE.findall(V_RE.sub("", old))
    }
    if added - _ADDABLE_TAGS:
        return f"new adds markup ({', '.join(sorted(added - _ADDABLE_TAGS))})"
    if word_count(new) > word_count(old) + _MAX_ADDED_WORDS:
        return f"new is more than {_MAX_ADDED_WORDS} words longer than old"
    return None


def _apply_one(source: str, edit: dict) -> tuple[str | None, str | None]:
    """One rewrite applied to the source, without checking the page.

    Parameters
    ----------
    source : str
        The page source.
    edit : dict
        One edit from ``parse_edits``.

    Returns
    -------
    tuple[str | None, str | None]
        (the edited source, None), or (None, why it cannot be applied).
    """
    parts = {p.id: p for p in opening_parts(source)}
    why_not = _refusal(source, edit, parts)
    if why_not:
        return None, why_not
    part = parts[edit["part"]]
    text = source[part.start : part.end]
    (m,) = _find(text, edit["old"])
    new_text = text[: m.start()] + edit["new"] + text[m.end() :]
    if not edit["new"].strip():
        # A deleted sentence leaves its neighbours' spaces behind.
        new_text = re.sub(r"[ \t]{2,}", " ", new_text).strip()
    return source[: part.start] + new_text + source[part.end :], None


def _verdict(result: FillResult, before: FillResult) -> str | None:
    """Why a checked page is worse than the one before it, or None if it is not.

    Parameters
    ----------
    result : FillResult
        The edited page, filled and checked.
    before : FillResult
        The page it would replace.

    Returns
    -------
    str or None
        Its first error, or the first warning it gained (figures aside, see
        ``same_warnings``); None when it has neither.
    """
    if result.errors:
        return f"the page would fail a check: {result.errors[0]}"
    gained = same_warnings(result.warnings) - same_warnings(before.warnings)
    if gained:
        return f"the page would gain a warning: {sorted(gained)[0]}"
    return None


def apply_edits(
    source: str, edits: list[dict], check: Callable[[str], FillResult]
) -> tuple[str, FillResult, list[dict]]:
    """Apply the editor's rewrites, keeping each only if the page still passes.

    A rewrite is kept when it applies as written (see ``_refusal``) and the
    page then fills with no error and no warning it did not already have.
    Filling takes seconds, so every applicable rewrite is first checked
    together; only if that page fails are they retried one at a time, each on
    the page the earlier kept ones left.

    Parameters
    ----------
    source : str
        The page source after the revision; it must already pass its checks.
    edits : list[dict]
        From ``parse_edits``.
    check : Callable[[str], FillResult]
        Fills and checks a page source (the builder's fill-and-check).

    Returns
    -------
    tuple[str, FillResult, list[dict]]
        The edited source, its filled and checked page, and each edit with
        ``kept`` (bool) and, if dropped, ``dropped_because``.
    """
    before = check(source)

    # --- all together: the usual case, one fill
    together, reasons = source, []
    for edit in edits:
        edited, why_not = _apply_one(together, edit)
        together = edited if edited is not None else together
        reasons.append(why_not)
    applied = [r is None for r in reasons]
    if not any(applied):
        return source, before, [_recorded(e, why) for e, why in zip(edits, reasons)]
    result = check(together)
    if _verdict(result, before) is None:
        return together, result, [_recorded(e, why) for e, why in zip(edits, reasons)]

    # --- one at a time: find which rewrites break the page
    current, record = before, []
    for edit in edits:
        edited, why_not = _apply_one(source, edit)
        if edited is not None:
            result = check(edited)
            why_not = _verdict(result, current)
            if why_not is None:
                source, current = edited, result
        record.append(_recorded(edit, why_not))
    return source, current, record


def _recorded(edit: dict, why_not: str | None) -> dict:
    """An edit as the build log keeps it: kept, or dropped and why.

    Parameters
    ----------
    edit : dict
        One edit from ``parse_edits``.
    why_not : str or None
        Why it was dropped, or None if kept.

    Returns
    -------
    dict
        The edit plus ``kept`` and, when dropped, ``dropped_because``.
    """
    return {**edit, "kept": why_not is None, **({"dropped_because": why_not} if why_not else {})}
