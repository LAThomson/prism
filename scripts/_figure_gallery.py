"""Render every report figure kind on stress inputs into one page, for review.

The gallery is how a figure kind is checked before a writer can ask for it:
each kind is drawn on awkward inputs (long names, many rows, rates at 0% and
100%, tiny samples, missing values) as well as typical ones, inside the real
page shell, so a screenshot shows exactly what a report would. The geometry
check (`_figure_geometry.py`) reads the same page in a headless browser and
fails on overlapping or clipped text.

The gallery finds the figure kinds by their modules' names
(``_report_fig_<kind>.py``); the stress cases for each live beside the tests,
in ``tests/figure_gallery_cases.py`` (``<kind>_cases()`` returning ``(name,
what it stresses, svg)`` tuples), so the shipped figure modules hold drawing
code only. A new kind adds its cases there, never in this file. The gallery
is a development aid run from the scaffold checkout, where the tests are.

Optionally the gallery also fills chart blocks against a real run, so a kind
can be seen on real data exactly as a report would draw it::

    uv run python scripts/_figure_gallery.py OUT.html [--kind profile] \\
        [--inv RUN_DIR --overlay OVERLAY_DIR --blocks BLOCKS.html]

``BLOCKS.html`` holds one or more blocks (a ``<labels>`` block may name the
conditions and measures, as on a report page).
"""

from __future__ import annotations

import argparse
import glob
import html
import os
import re
import sys
from pathlib import Path

from _report_page import SHELL_PATH

HERE = os.path.dirname(os.path.abspath(__file__))
# The stress cases sit with the tests (scripts/ -> the repo root's tests/), not beside this script.
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tests"))
import figure_gallery_cases  # noqa: E402


def kinds_available() -> list[str]:
    """The figure kinds that have a module, in name order.

    Returns
    -------
    list[str]
        e.g. ``["breakdown", "dist", "profile"]``.
    """
    return sorted(
        re.match(r"_report_fig_(\w+)\.py$", os.path.basename(p)).group(1)
        for p in glob.glob(os.path.join(HERE, "_report_fig_*.py"))
    )


def _case(name: str, stresses: str, body: str) -> str:
    """One gallery section: a heading, what it stresses, then the figure."""
    return (
        f'<section class="case" data-case="{html.escape(name)}"><h3>{html.escape(name)}</h3>'
        f'<p class="scope">{html.escape(stresses)}</p>{body}</section>'
    )


def real_cases(inv: Path, overlay: Path | None, blocks: str) -> list[str]:
    """Fill chart blocks against a real run, as a report build would.

    Parameters
    ----------
    inv : Path
        The run's investigation folder.
    overlay : Path or None
        Overlay folder of backfilled records, if the run needs one.
    blocks : str
        Page source holding the blocks.

    Returns
    -------
    list[str]
        One section per figure the fill produced, plus one listing any errors.
    """
    from _report_blocks import fill
    from _report_data import load_run

    run = load_run(inv, overlay=overlay)
    res = fill(blocks, run)
    figs = re.findall(r'<figure class="chart">.*?</figure>', res.html, re.S)
    out = [_case(f"{inv.name}: figure {i + 1}", "real run", f) for i, f in enumerate(figs)]
    if res.errors:
        items = "".join(f"<li>{html.escape(e)}</li>" for e in res.errors)
        out.append(_case(f"{inv.name}: errors", "blocks the run refused", f"<ul>{items}</ul>"))
    return out


def gallery_html(kinds: list[str], extra: list[str] | None = None) -> str:
    """The gallery page: every case of each kind, in the report's page shell.

    Parameters
    ----------
    kinds : list[str]
        Kinds to include, in order.
    extra : list[str] or None
        Further sections (real-run figures) to append.

    Returns
    -------
    str
        A complete html document. Each case is a ``<section class="case"
        data-case="...">`` holding a ``<figure class="chart">``.
    """
    parts = ['<main class="report"><h1>Figure gallery</h1>']
    for kind in kinds:
        parts.append(f"<h2>{html.escape(kind)}</h2>")
        for name, stresses, svg in figure_gallery_cases.cases(kind):
            parts.append(_case(name, stresses, f'<figure class="chart"><div class="rc-scroll">{svg}</div></figure>'))
    if extra:
        parts.append("<h2>Real runs</h2>")
        parts += extra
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
    ap.add_argument("--inv", type=Path, help="a run to fill --blocks against")
    ap.add_argument("--overlay", type=Path)
    ap.add_argument("--blocks", type=Path, help="page source with chart blocks for --inv")
    a = ap.parse_args()
    extra = real_cases(a.inv, a.overlay, a.blocks.read_text()) if a.inv and a.blocks else None
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(gallery_html(a.kind or kinds_available(), extra))


if __name__ == "__main__":
    main()
