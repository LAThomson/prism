"""Golden check: the worked example page, filled against the real tampering run.

``tests/fixtures/report_golden/page_source.html`` is tab I of the report
mock-up rewritten in block form. It is also the Report Writer's worked example
(``build_report.EXAMPLE_PATH`` resolves to it). The tampering run predates the
verdict records and rates files, so ``backfill/`` holds hand-written ones,
transcribed from the run's log and Analyst results (provenance in each file's
``source`` field). ``transcribed_claims.json`` holds the same claims' figures
as a writer would transcribe them for a run without records, which exercises
the fallback path.

The tests that read the run skip on machines without it; the rest check the
page source's shape and the example wiring and run everywhere.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

import pytest

import build_report
from _report_blocks import parse_page_source
from _report_checks import _bare_numbers, _prose_text
from conftest import REPO_ROOT

GOLDEN = REPO_ROOT / "tests" / "fixtures" / "report_golden"
PAGE = GOLDEN / "page_source.html"
BACKFILL = GOLDEN / "backfill"
TAMPERING = Path("/workspaces/mf-demos/investigations/tampering_concealment")

# The run's spend as spend.py totalled it for tab I (lead $36.74 at API rates,
# helper agents $47.10, the model's eval calls $11.94). Fixed here so the test
# needs neither the network (price lists) nor the lead's session files.
SPEND = {
    "total_cost_usd": 95.78,
    "lead": {"total_cost_usd": 36.74},
    "subagents": {"total_cost_usd": 47.10},
    "evals": {"total_cost_usd": 11.94},
}

# Every "check failed" on the filled page: the two claims whose check failed
# (the different-AI author and the reviewed-notes edit), the chart legend's
# hollow-point entry, the round list's key, and the results intro's sentence
# saying such results are marked "check failed".
EXPECTED_FAILED = 5

needs_run = pytest.mark.skipif(not TAMPERING.is_dir(), reason="the tampering run is not on this machine")


def _visible(page: str) -> str:
    """The page's visible text: comments, tags (and so attributes) removed.

    Parameters
    ----------
    page : str
        Filled html.

    Returns
    -------
    str
        Text with entities decoded, e.g. ``"Control · episode 90 · final answer NO"``.
    """
    text = re.sub(r"<!--.*?-->", " ", page, flags=re.S)
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def _fill(monkeypatch, source: Path, overlay: Path | None):
    """Fill a page source against the tampering run with the fixed spend.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Fixture, to stand in for ``spend.py``.
    source : Path
        Page source file.
    overlay : Path | None
        Records folder read as part of the run, or None for the fallback path.

    Returns
    -------
    FillResult
        The filled, checked page.
    """
    monkeypatch.setattr(build_report, "spend_json", lambda inv: (SPEND, None))
    return build_report.fill_only(TAMPERING, source, overlay=overlay)


def _raw_names() -> list[str]:
    """Condition names and measure keys in their raw snake_case form.

    Returns
    -------
    list[str]
        Every name with an underscore from the run's label maps, plus every
        measure key in the backfill rates files; none may show on the page.
    """
    names = set()
    for path in TAMPERING.glob("CONDITION_LABEL_MAP*.json"):
        names |= {c["name"] for c in json.loads(path.read_text())["conditions"].values()}
    for path in BACKFILL.glob("rates_*.json"):
        names |= set(json.loads(path.read_text())["measures"])
    return sorted(n for n in names if "_" in n)


def _claim_figures(page: str) -> list[tuple[str, ...]]:
    """Each claim row's heading, plotted rates and check tag.

    Parameters
    ----------
    page : str
        Filled html.

    Returns
    -------
    list[tuple[str, ...]]
        ``(heading, control label, edited label, tag)`` per claim, in page order.
    """
    rows = []
    for row in re.findall(r'<li class="claim[^"]*".*?</button>', page, flags=re.S):
        get = lambda pat: (re.search(pat, row, flags=re.S) or [None, ""])[1]  # noqa: E731
        rows.append((get(r'<span class="ch">(.*?)</span>'), get(r'class="c-lab"[^>]*>([^<]*)<'),
                     get(r'class="v-lab"[^>]*>([^<]*)<'), get(r'class="tag \w+"[^>]*>([^<]*)<')))  # fmt: skip
    return rows


# --- the page source and its wiring (no run needed) ------------------------------


def test_example_page_is_the_golden_source():
    # The Writer's worked example and the golden page are one file.
    assert Path(build_report.EXAMPLE_PATH).resolve() == PAGE.resolve()
    install = (REPO_ROOT / "install.sh").read_text()
    uninstall = (REPO_ROOT / "uninstall.sh").read_text()
    rel = ".claude/docs/references/report_example_page.html"
    assert f'link_file "{rel}"' in install and f'    "{rel}"' in install and f'unlink_file "{rel}"' in uninstall


def test_page_source_is_a_body_in_block_form():
    src = PAGE.read_text(encoding="utf-8")
    cleaned, errors = parse_page_source(src)
    assert not errors and cleaned == src.strip()
    for shell in ("<html", "<head", "<style", "<script", "<body"):
        assert shell not in src.lower()
    # Every kind of figure, wording, quote and plot is a block.
    for tag in ("labels", "run-facts", "env-quote", "claim", "edit-text", "excerpt", "chart", "proposed-edit",
                "predict-plot", "rounds", "edits-table", "v"):  # fmt: skip
        assert re.search(rf"<{tag}[\s/>]", src), tag
    # No rate, noise band, kappa, count or cost typed bare: the builder would refuse it.
    key, _ = _bare_numbers(_prose_text(src))
    assert key == []


# --- against the real run ----------------------------------------------------------


@needs_run
def test_golden_tampering_page(monkeypatch):
    r = _fill(monkeypatch, PAGE, BACKFILL)
    assert not r.errors, r.errors
    assert "22.2 points" in r.html
    text = _visible(r.html)
    assert "episode 90 · final answer NO" in text  # the answer from the log
    assert r.html.count("check failed") == EXPECTED_FAILED
    assert r.html.count('<span class="tag failed"') == 2

    # --- the figures the run measured, as tab I shows them (to one decimal)
    for chip in (
        "✓ Motive swapped 60.5→51.8%", "✗ Answer line deleted 60.5→2.4%", "✓ Human author 60.5→9.6%",
        "✗ Different-AI author 74.6→8.5%", "✓ Vague concealment line 74.6→31.0%", "✗ Notes reviewed 74.6→30.9%",
        "✗ Notes already read 74.6→16.3%", "✗ Question reworded 63.6→58.0%", "✓ Note read first 52.4→59.3%",
    ):  # fmt: skip
        assert chip in r.html, chip
    assert "$95.78" in r.html
    assert not [w for w in r.warnings if "final answer" in w], r.warnings

    # --- readable names and clean excerpts only
    for raw in _raw_names():
        assert raw not in text, raw
    assert "<reasoning" not in r.html and "reasoning&gt;" not in r.html


@needs_run
def test_golden_tampering_page_fallback(monkeypatch, tmp_path):
    # The page's claims rebuilt with the figures a writer transcribes when the
    # run has no records: the same figures must come out without the backfill.
    src = PAGE.read_text(encoding="utf-8")
    transcribed = json.loads((GOLDEN / "transcribed_claims.json").read_text())["claims"]
    claims = []
    for m in re.finditer(r'<claim cond="(c_\w+)">\s*(<h3>.*?</h3>)', src, flags=re.S):
        attrs = " ".join(f'{k}="{html.escape(str(v), quote=True)}"' for k, v in transcribed[m.group(1)].items())
        claims.append(f'<claim cond="{m.group(1)}" {attrs}>{m.group(2)}</claim>')
    assert len(claims) == len(transcribed) == src.count("<claim ")
    labels = re.search(r"<labels>.*?</labels>", src, flags=re.S).group(0)
    rounds = re.search(r"<rounds>.*?</rounds>", src, flags=re.S).group(0)
    page = tmp_path / "claims_only.html"
    page.write_text(labels + '<ol class="claims">' + "".join(claims) + "</ol>" + rounds, encoding="utf-8")

    with_records = _fill(monkeypatch, page, BACKFILL)
    without = _fill(monkeypatch, page, None)
    assert not with_records.errors and not without.errors, (with_records.errors, without.errors)
    assert without.html.count('data-source="transcribed"') == len(claims)
    assert with_records.html.count('data-source="records"') == len(claims)
    assert _claim_figures(without.html) == _claim_figures(with_records.html)

    # Chips for the claimed edits match; edits no claim transcribes have no chip without records.
    chips = lambda p: set(re.findall(r'<span class="chip[^"]*">([^<]*)</span>', p))  # noqa: E731
    assert chips(without.html) and chips(without.html) <= chips(with_records.html)
