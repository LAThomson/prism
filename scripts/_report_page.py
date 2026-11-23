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


def assemble(filled_body: str, run: RunData, title: str) -> str:
    """Wrap a filled page body in the page shell.

    Parameters
    ----------
    filled_body : str
        The body html after ``fill`` (and ``check``).
    run : RunData
        The loaded run. Not used by the shell today; kept so the page can later
        carry run facts (for example in a meta tag) without a signature change.
    title : str
        The page title; escaped.

    Returns
    -------
    str
        A complete html document.
    """
    with open(SHELL_PATH, encoding="utf-8") as f:
        shell = f.read()
    # Title first: the body is the writer's and must never be re-scanned for markers.
    shell = shell.replace("<!--TITLE-->", html.escape(title))
    head, _, tail = shell.partition("<!--BODY-->")
    return head + filled_body + tail
