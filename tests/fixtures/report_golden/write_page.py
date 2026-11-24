"""Assemble the golden report page, for a look in a browser.

Fills ``page_source.html`` (the worked example) against a run, with the
``backfill/`` records read as part of it and the spend fixed to the figures
the golden test uses, then wraps it in the page shell. It is a development
aid for the golden check, not part of an install::

    uv run --with "inspect_ai==0.3.263" --with agent-client-protocol==0.12.1 --with matplotlib==3.9.2 python \\
        tests/fixtures/report_golden/write_page.py [RUN] [OUT] [--source F] [--overlay D | --no-overlay]

RUN defaults to the tampering run and OUT to ``golden_page.html`` in the
system temp folder. The builder's errors and warnings are printed; a page with
errors is still written (its failed blocks show as visible markers) but the
script exits 1.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
# tests/fixtures/report_golden/ -> the repo root, whose scripts/ hold the builder.
sys.path.insert(0, str(HERE.parents[2] / "scripts"))

import build_report  # noqa: E402
from _report_data import load_run  # noqa: E402
from _report_page import assemble  # noqa: E402

TAMPERING = Path("/workspaces/mf-demos/investigations/tampering_concealment")

# The tampering run's spend as spend.py totalled it for tab I: lead $36.74 at
# API rates, helper agents $47.10, the model's eval calls $11.94.
SPEND = {
    "total_cost_usd": 95.78,
    "lead": {"total_cost_usd": 36.74},
    "subagents": {"total_cost_usd": 47.10},
    "evals": {"total_cost_usd": 11.94},
}


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Read the command line.

    Parameters
    ----------
    argv : list[str] | None
        Arguments; ``sys.argv[1:]`` when None.

    Returns
    -------
    argparse.Namespace
        ``run``, ``out``, ``source``, ``overlay`` (Paths) and ``no_overlay``.
    """
    parser = argparse.ArgumentParser(description="Assemble the golden report page for a browser check.")
    parser.add_argument("run", nargs="?", type=Path, default=TAMPERING, help="investigation folder")
    parser.add_argument("out", nargs="?", type=Path, default=Path(tempfile.gettempdir()) / "golden_page.html",
                        help="where to write the page")  # fmt: skip
    parser.add_argument("--source", type=Path, default=HERE / "page_source.html", help="page source to fill")
    parser.add_argument("--overlay", type=Path, default=HERE / "backfill", help="records read as part of the run")
    parser.add_argument("--no-overlay", action="store_true", help="read only the run's own records")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Fill, check and assemble the page, and write it.

    Parameters
    ----------
    argv : list[str] | None
        Arguments; see ``parse_args``.

    Returns
    -------
    int
        0 when the page filled without errors, 1 when it has errors (the page
        is written either way).
    """
    args = parse_args(argv)
    overlay = None if args.no_overlay else args.overlay

    # --- fill and check, with the fixed spend standing in for spend.py (put
    # back afterwards, so a caller importing this module is left as it was)
    real_spend = build_report.spend_json
    build_report.spend_json = lambda inv: (SPEND, None)
    try:
        result = build_report.fill_only(args.run, args.source, overlay=overlay)
    finally:
        build_report.spend_json = real_spend
    print("errors:", *(result.errors or ["none"]), sep="\n  ")
    print("warnings:", *(result.warnings or ["none"]), sep="\n  ")

    # --- the page shell around the filled body
    run = load_run(args.run, spend_json=SPEND, overlay=overlay)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(assemble(result.html, run, build_report._page_title(result.html, args.run)), encoding="utf-8")
    print(args.out)
    return 1 if result.errors else 0


if __name__ == "__main__":
    sys.exit(main())
