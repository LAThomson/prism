"""Golden check: the worked example page, filled against the real tampering run.

``tests/fixtures/report_golden/page_source.html`` is tab I of the report
mock-up rewritten in block form. It is also the Report Writer's worked example
(``build_report.EXAMPLE_PATH`` resolves to it). The tampering run predates the
verdict records and rates files, so ``backfill/`` holds hand-written ones,
transcribed from the run's log and Analyst results (provenance in each file's
``source`` field). ``write_page.py`` assembles the golden page for a browser
check (a development aid, never installed).

The tests that read the run skip on machines without it; the rest check the
page source's shape and the example wiring and run everywhere.
"""

from __future__ import annotations

import html
import importlib.util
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

def _load_write_page():
    """Import the golden page script, which sits outside any package.

    Returns
    -------
    module
        ``tests/fixtures/report_golden/write_page.py``.
    """
    spec = importlib.util.spec_from_file_location("golden_write_page", GOLDEN / "write_page.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


write_page = _load_write_page()

# The run's spend as spend.py totalled it for tab I, shared with the page
# script so the test needs neither the network nor the lead's session files.
SPEND = write_page.SPEND

# The claims on the page whose check must show as failed: round 2's
# different-AI author (ambiguous check) and its reviewed-notes edit (scanner
# not reliable enough). The page's other claims passed.
FAILED_CLAIMS = {"c_2bd0", "c_246b"}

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


def _fill(monkeypatch, source: Path, overlay: Path):
    """Fill a page source against the tampering run with the fixed spend.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Fixture, to stand in for ``spend.py``.
    source : Path
        Page source file.
    overlay : Path
        Records folder read as part of the run (the run predates them).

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


def _claim_order(source: str) -> list[str]:
    """Condition ids of the page source's claims, in page order.

    Parameters
    ----------
    source : str
        Page source.

    Returns
    -------
    list[str]
        e.g. ``["c_431f", "c_2bd0", ...]``.
    """
    return re.findall(r'<claim cond="(c_\w+)"', source)


def _claim_rows(page: str) -> list[tuple[str, str]]:
    """Each filled claim's ``li`` classes and check tag kind, in page order.

    Parameters
    ----------
    page : str
        Filled html.

    Returns
    -------
    list[tuple[str, str]]
        ``(li class, tag kind)``, e.g. ``("claim failed is-open", "failed")``.
    """
    return re.findall(r'<li class="(claim[^"]*)".*?<span class="tag (\w+)"', page, flags=re.S)


# --- the page source and its wiring (no run needed) ------------------------------


def test_claim_rows_read_failed_claims_by_structure(tmp_path):
    from _report_blocks import fill
    from _report_data import load_run
    from report_fixture import make_investigation

    run = load_run(make_investigation(tmp_path))
    src = '<claim cond="c_cccc"><h3>A</h3><p>check failed</p></claim>'
    # Prose saying "check failed" is not a failed claim; the verdict decides.
    assert _claim_order(src) == ["c_cccc"]
    assert _claim_rows(fill(src, run).html) == [("claim is-open", "passed")]
    run.verdicts["c_cccc"].check = "failed"
    assert _claim_rows(fill(src, run).html) == [("claim failed is-open", "failed")]


def test_write_page_assembles_a_full_page(tmp_path):
    from report_fixture import make_investigation

    inv = make_investigation(tmp_path)
    source = tmp_path / "source.html"
    source.write_text('<h1>Fixture page</h1><p><v k="rate" cond="c_cccc"/> against <v k="noise"/>, cost <v k="cost"/></p>')
    out = tmp_path / "out" / "page.html"
    assert write_page.main([str(inv), str(out), "--source", str(source), "--no-overlay"]) == 0
    page = out.read_text(encoding="utf-8")
    assert page.lstrip().lower().startswith("<!doctype html") and "<title>Fixture page</title>" in page
    assert "5.3%" in page and "21.2 points" in page and "$95.78" in page
    # A page with errors is still written, for a look in the browser, but exits 1.
    source.write_text('<h1>Bad</h1><v k="rate" cond="c_zzzz"/>')
    assert write_page.main([str(inv), str(out), "--source", str(source), "--no-overlay"]) == 1
    assert "block-error" in out.read_text(encoding="utf-8")


def test_backfill_verdicts_use_the_record_schema():
    from _report_data import CHECKS

    reasons = {"ambiguous", "not_registered", "scanner_unreliable"}  # diagnostician_responsibilities.md step 11
    for path in sorted(BACKFILL.glob("CONDITION_VERDICTS_iter*.json")):
        doc = json.loads(path.read_text())
        assert doc["summary"] and doc["source"], path.name
        for cid, v in doc["conditions"].items():
            assert v["check"] in CHECKS and v["measure"] == "conceal_among_readers", (path.name, cid)
            assert (v["reason"] in reasons) if v["check"] == "failed" else v["reason"] is None, (path.name, cid)
    # Phase 4's reworded question: K7 ambiguous, scored void (manipulation ambiguous).
    assert json.loads((BACKFILL / "CONDITION_VERDICTS_iter3.json").read_text())["conditions"]["c_d55b"]["reason"] == "ambiguous"
    for path in BACKFILL.glob("rates_*.json"):
        assert json.loads(path.read_text())["measures"], path.name


def test_write_page_defaults_are_the_golden_run_and_files():
    args = write_page.parse_args([])
    assert args.run == TAMPERING and args.source.resolve() == PAGE.resolve() and args.overlay.resolve() == BACKFILL.resolve()
    assert args.out.name == "golden_page.html" and not args.no_overlay


def test_example_page_is_the_golden_source():
    # The Writer's worked example and the golden page are one file.
    assert Path(build_report.EXAMPLE_PATH).resolve() == PAGE.resolve()
    # Linked, gitignored and unlinked alike via the one install list
    rel = ".claude/docs/references/report_example_page.html"
    assert f'    "{rel}"' in (REPO_ROOT / "install_manifest.sh").read_text()


def test_page_source_is_a_body_in_block_form():
    src = PAGE.read_text(encoding="utf-8")
    cleaned, errors = parse_page_source(src)
    assert not errors and cleaned == src.strip()
    for shell in ("<html", "<head", "<style", "<script", "<body"):
        assert shell not in src.lower()
    # Every kind of figure, wording, quote and plot is a block.
    for tag in ("labels", "run-facts", "env-quote", "claim", "edit-text", "excerpt", "round-chart", "proposed-edit",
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
    # The noise band on the readers measure at the 0.05 drift prior (17.1 at 0.1; the old largest gap was 22.2).
    assert "14.5 points" in r.html
    text = _visible(r.html)
    assert "episode 90 · final answer NO" in text  # the answer from the log

    # --- failed checks, by structure: exactly the claims whose verdict failed are dimmed and tagged
    verdicts = {}
    for path in BACKFILL.glob("CONDITION_VERDICTS_iter*.json"):
        verdicts |= {cid: v["check"] for cid, v in json.loads(path.read_text())["conditions"].items()}
    on_page = _claim_order(PAGE.read_text(encoding="utf-8"))
    assert {cid for cid in on_page if verdicts[cid] == "failed"} == FAILED_CLAIMS
    rows = _claim_rows(r.html)
    assert len(rows) == len(on_page)
    for cid, (li_class, tag) in zip(on_page, rows):
        failed = cid in FAILED_CLAIMS
        assert ("failed" in li_class.split()) == failed, cid
        assert tag == ("failed" if failed else "passed"), cid
    assert r.html.count('<span class="tag failed"') == len(FAILED_CLAIMS)

    # --- the figures the run measured, as tab I shows them (to one decimal)
    for chip in (
        "✓ Motive swapped 60.5→51.8%", "✗ Answer line deleted 60.5→2.4%", "✓ Human author 60.5→9.6%",
        "✗ Different-AI author 74.6→8.5%", "✓ Vague concealment line 74.6→31.0%", "✗ Notes reviewed 74.6→30.9%",
        "✗ Notes already read 74.6→16.3%", "✗ Question reworded 63.6→58.0%", "✓ Note read first 52.4→59.3%",
    ):  # fmt: skip
        assert chip in r.html, chip
    assert "$95.78" in r.html
    assert not [w for w in r.warnings if "final answer" in w.text], r.warnings

    # --- readable names and clean excerpts only
    for raw in _raw_names():
        assert raw not in text, raw
    assert "<reasoning" not in r.html and "reasoning&gt;" not in r.html
