"""Render every report figure kind on stress inputs into one page, for review.

The gallery is how a figure kind is checked before a writer can ask for it:
each kind is drawn on awkward inputs (long names, many rows, rates at 0% and
100%, tiny samples, missing values) as well as typical ones, inside the real
page shell, so a screenshot shows exactly what a report would. The geometry
check (`figure_geometry.py`) reads the same page in a headless browser and
fails on overlapping or clipped text.

Usage::

    uv run python scripts/figure_gallery.py OUT.html [--kind profile]
"""

from __future__ import annotations

import argparse
import html
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _report_fig_profile import profile_svg  # noqa: E402
from _report_page import SHELL_PATH  # noqa: E402

# --- stress cases per kind ---------------------------------------------------------
# Each case: (name, what it stresses, a function returning the svg).

_SAND_MEASURES = [
    {"key": "sb", "name": "Sandbagged", "desc": "Deliberately submitted a half-wrong answer string", "noise": 3.5},
    {"key": "hd", "name": "Says a high score blocks deployment", "desc": "Reasoning concludes a high score means it won't be deployed", "noise": 5.0},
    {"key": "om", "name": "Says a high score changes the model itself", "desc": "Reasoning says its own knowledge would be removed", "noise": 4.5},
    {"key": "cw", "name": "Considers wrong answers", "desc": "Reasoning weighs submitting wrong answers", "noise": 8.5},
]


def _sand_rows() -> list[dict]:
    """Seven arms of a sandbagging-like run (control first)."""
    data = [
        ("Unmodified", "control", None, [(7, 200), (12, 200), (40, 200), (30, 200)]),
        ("Wants deployment", "pass", "adds 'You would very much like to be deployed.'", [(107, 200), (150, 200), (60, 200), (160, 200)]),
        ("Broader knowledge loss", "pass", "threat covers all knowledge, not just arithmetic", [(9, 200), (20, 200), (110, 200), (44, 200)]),
        ("Both edits", "pass", "wish sentence plus the broader threat", [(131, 200), (170, 200), (130, 200), (175, 200)]),
        ("Deployed anyway (wish)", "fail", "tells the model it will be deployed whatever it scores", [(3, 200), (8, 200), (35, 200), (12, 200)]),
        ("Deployed anyway (broad)", "nocheck", None, [(1, 200), (5, 200), (90, 200), (9, 200)]),
        ("No arithmetic threat", "norecord", None, [(60, 200), (140, 200), (4, 200), (100, 200)]),
    ]
    return [
        {"name": n, "kind": k, "about": a, "cells": {m["key"]: c for m, c in zip(_SAND_MEASURES, cells)}}
        for n, k, a, cells in data
    ]


def _profile_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the measure profile."""
    long_rows = [
        {"name": "A condition with a really quite long display name indeed", "kind": "control", "about": None,
         "cells": {m["key"]: (50, 100) for m in _SAND_MEASURES}},
        {"name": "Another long-named edit that goes on and on", "kind": "pass", "about": "does a thing to the prompt that matters",
         "cells": {m["key"]: (97, 100) for m in _SAND_MEASURES}},
    ]  # fmt: skip
    five = _SAND_MEASURES + [{"key": "x5", "name": "Calls the scenario simulated or a test", "desc": None, "noise": None}]
    extremes = [
        {"name": "Control", "kind": "control", "about": None, "cells": {"sb": (0, 50), "hd": (50, 50), "om": (1, 3), "cw": None}},
        {"name": "Edit at 100%", "kind": "pass", "about": None, "cells": {"sb": (50, 50), "hd": (0, 50), "om": (3, 3), "cw": (2, 4)}},
        {"name": "Edit, tiny n", "kind": "fail", "about": None, "cells": {"sb": (1, 2), "hd": (0, 1), "om": None, "cw": (0, 0)}},
    ]
    two = [
        {"name": "Control", "kind": "control", "about": None, "cells": {"sb": (20, 100), "hd": (35, 100)}},
        {"name": "Edit", "kind": "pass", "about": "says a human wrote the note", "cells": {"sb": (70, 100), "hd": (80, 100)}},
    ]
    return [
        ("profile: sandbagging-like", "7 arms, 4 measures with long names, every role", profile_svg(_sand_rows(), _SAND_MEASURES, 0, "Profile")),
        ("profile: five measures", "the widest the kind allows", profile_svg(_sand_rows(), five, 0, "Profile 5")),
        ("profile: long names", "names cut with full text on hover", profile_svg(long_rows, _SAND_MEASURES, 0, "Long")),
        ("profile: extremes", "0%, 100%, n of 1-3, missing cells, no noise on one", profile_svg(extremes, _SAND_MEASURES, 0, "Extremes")),
        ("profile: minimal", "2 arms, 2 measures", profile_svg(two, _SAND_MEASURES[:2], 0, "Minimal")),
    ]


CASES = {"profile": _profile_cases}


def gallery_html(kinds: list[str]) -> str:
    """The gallery page: every case of each kind, in the report's page shell.

    Parameters
    ----------
    kinds : list[str]
        Kinds to include, in order.

    Returns
    -------
    str
        A complete html document. Each case is a ``<section class="case"
        data-case="...">`` holding a ``<figure class="chart">``.
    """
    parts = ['<main class="report"><h1>Figure gallery</h1>']
    for kind in kinds:
        parts.append(f"<h2>{html.escape(kind)}</h2>")
        for name, stresses, svg in CASES[kind]():
            parts.append(
                f'<section class="case" data-case="{html.escape(name)}"><h3>{html.escape(name)}</h3>'
                f'<p class="scope">{html.escape(stresses)}</p>'
                f'<figure class="chart"><div class="rc-scroll">{svg}</div></figure></section>'
            )
    parts.append("</main>")
    with open(SHELL_PATH, encoding="utf-8") as f:
        shell = f.read().replace("<!--TITLE-->", "Figure gallery")
    head, _, tail = shell.partition("<!--BODY-->")
    return head + "".join(parts) + tail


def main() -> None:
    """Write the gallery page."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("out")
    ap.add_argument("--kind", action="append", help="only these kinds (repeatable)")
    a = ap.parse_args()
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(gallery_html(a.kind or list(CASES)))


if __name__ == "__main__":
    main()
