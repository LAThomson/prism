"""The page shell of the HTML report, and the page facts every reader of a page shares.

The shell (``templates/report/page.html``) holds the styles and the small
inline script, with ``<!--TITLE-->`` and ``<!--BODY-->`` marking where the
title and the filled page body go. Nothing is loaded from outside except an
optional font stylesheet, so the finished page is one offline file.

Several scripts read parts of a page back: the checks (each part's length),
the line edit (the opening's editable text), the builder (the title, and the
facts it records for the report hub in ``FACTS_PATH``) and the hub (the run's
kind, and the facts of a page built before that file existed). The patterns
for those parts, the run kinds and ``plain_text`` live here, in a module that
imports nothing else of the report's, so every one of them can share them.
"""

from __future__ import annotations

import html
import os
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # only a type hint: the hub imports this module without the run loader
    from _report_data import RunData

# Resolved through the real path so a symlinked scripts/ (a live install) and a
# pinned copy both find the scaffold's templates/, as subagents/runner.py does.
SCAFFOLD_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
SHELL_PATH = os.path.join(SCAFFOLD_ROOT, "templates", "report", "page.html")

# `RunData.run_type` -> (the label's colour class, its words); the colours are
# the architecture diagrams', as on the report hub's list.
RUN_KINDS = {
    "forensics": ("mf", "Model Forensics"),
    "science-of-evals": ("soe", "Science of Evals"),
}


# --- the page's parts -------------------------------------------------------------

# The opening's single-element parts, as (id, what a reader calls it, pattern),
# in page order. Group 1 is the part's editable text. The firmness line's
# strength label ("Fairly well supported") is a judgement on the evidence, not
# wording, so it sits outside the group.
OPENING_PARTS = (
    ("title", "Title", re.compile(r"<h1\b[^>]*>(.*?)</h1\s*>", re.S | re.I)),
    ("summary", "Summary", re.compile(r'<p class="lede"[^>]*>(.*?)</p\s*>', re.S)),
    ("scope", "Scope note", re.compile(r'<p class="scope"[^>]*>(.*?)</p\s*>', re.S)),
    ("finding", "Main finding", re.compile(r'<p class="ftext"[^>]*>(.*?)</p\s*>', re.S)),
    (
        "firmness",
        "Firmness line (after its strength label)",
        re.compile(r'<p class="firm"[^>]*>\s*(?:<span class="strength"[^>]*>.*?</span>)?\s*(.*?)</p\s*>', re.S),
    ),
)
# The same patterns by id, e.g. ``OPENING["title"]``.
OPENING = {pid: pattern for pid, _, pattern in OPENING_PARTS}
# The Setting section: group 1 runs from its heading to the next heading or the
# end of its section.
SETTING_RE = re.compile(r"<h2\b[^>]*>\s*Setting\s*</h2\s*>(.*?)(?=<h2\b|</section\s*>|$)", re.S | re.I)


def plain_text(fragment: str) -> str:
    """Html as the plain text a reader sees, on one line.

    Parameters
    ----------
    fragment : str
        Html (filled page or page source).

    Returns
    -------
    str
        Tags removed, entities decoded and whitespace collapsed, e.g.
        ``"Why the model hides the edit"`` for ``"Why the <em>model</em>
        hides&nbsp;the edit"``.
    """
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", fragment)).split())


# --- the facts the report hub lists ---------------------------------------------------

# Where the builder records a built page's facts, relative to the investigation
# folder. Under the report's build folder, which every investigative sub-agent
# is denied like the page itself (``subagents/runner.py``'s ``REPORT_FILES``):
# the title states the run's finding.
FACTS_PATH = "artefacts/report/report_facts.json"

# The facts' patterns in an assembled page: the ``<title>``, then the run-facts
# line's Model, Dates and cost items and the Dates item's exact start.
_FACT_PATTERNS = {
    "title": r"<title>(.*?)</title>",
    "model": r"<b>Model</b>\s*(.*?)</span>",
    "dates": r"<b>Dates</b>\s*(.*?)</span>",
    "cost": r'class="cost-breakdown"><summary>(.*?)</summary>',
    "start": r'<span data-start="([^"]*)"><b>Dates</b>',
}


def page_facts_from_html(page: str) -> dict[str, str]:
    """Title, model, dates, cost and start, read from an assembled page.

    The builder records these in ``FACTS_PATH`` as it writes the page, and
    the report hub lists runs by them; the hub reads them from the page itself
    only for a page built before that file existed.

    Parameters
    ----------
    page : str
        A whole assembled page (``REPORT.html``'s text).

    Returns
    -------
    dict[str, str]
        ``title``, ``model``, ``dates``, ``cost`` and ``start`` (the run's
        first log's ISO timestamp), each as plain text and ``""`` when the
        page lacks it (a page with no run-facts line has only a title), e.g.
        ``{"title": "Why the model hides the edit", "model": "m/x", "dates":
        "27–28 Oct 2026", "cost": "$9.50", "start": "2026-10-27T09:00:00+00:00"}``.
    """
    facts = {}
    for key, pattern in _FACT_PATTERNS.items():
        m = re.search(pattern, page, re.S)
        facts[key] = plain_text(m.group(1)) if m else ""
    return facts


# --- the shell ----------------------------------------------------------------------


def assemble(filled_body: str, run: RunData, title: str) -> str:
    """Wrap a filled page body in the page shell.

    Parameters
    ----------
    filled_body : str
        The body html after ``fill`` (and ``check``).
    run : RunData
        The loaded run; its ``run_type`` names the kind of run in the label
        above the title ("Prism Model Forensics Report").
    title : str
        The page title; escaped.

    Returns
    -------
    str
        A complete html document.
    """
    with open(SHELL_PATH, encoding="utf-8") as f:
        shell = f.read()
    # Title and run kind first: the body is the writer's and must never be
    # re-scanned for markers.
    kind_class, kind = RUN_KINDS.get(run.run_type, RUN_KINDS["forensics"])
    shell = shell.replace("<!--KIND_CLASS-->", kind_class).replace("<!--KIND-->", kind)
    shell = shell.replace("<!--TITLE-->", html.escape(title))
    head, _, tail = shell.partition("<!--BODY-->")
    return head + filled_body + tail
