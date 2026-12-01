"""The page shell of the HTML report: the approved look around the filled body.

The shell (``templates/report/page.html``) holds the styles and the small
inline script, with ``<!--TITLE-->`` and ``<!--BODY-->`` marking where the
title and the filled page body go. Nothing is loaded from outside except an
optional font stylesheet, so the finished page is one offline file.
"""

from __future__ import annotations

import html
import os

from _report_data import RunData

# Resolved through the real path so a symlinked scripts/ (a live install) and a
# pinned copy both find the scaffold's templates/, as subagents/runner.py does.
SCAFFOLD_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
SHELL_PATH = os.path.join(SCAFFOLD_ROOT, "templates", "report", "page.html")

# `RunData.run_type` -> (the label's colour class, its words); the colours are
# the architecture diagrams', as on the report hub's list
RUN_KINDS = {
    "forensics": ("mf", "Model Forensics"),
    "science-of-evals": ("soe", "Science of Evals"),
}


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
