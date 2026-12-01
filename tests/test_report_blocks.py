"""Tests for scripts/_report_blocks.py: page source parsing and the text blocks."""

import json
import re

import pytest

from _report_blocks import fill, parse_page_source
from _report_data import Rate, load_run
from _report_svg import dot_plot_svg, predict_svg
from report_fixture import make_investigation


def _run(tmp_path, **kw):
    spend = {"total_cost_usd": 1.5, "subagents": {"total_cost_usd": 1.0}, "evals": {"total_cost_usd": 0.5}}
    return load_run(make_investigation(tmp_path, **kw), spend_json=spend)


def test_blocks_and_figures_work_without_matplotlib(tmp_path, monkeypatch):
    import importlib
    import sys

    # A None entry makes `import matplotlib...` raise ImportError, as when it is not installed.
    for name in ("matplotlib", "matplotlib.figure", "matplotlib.backends.backend_agg"):
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.delitem(sys.modules, "_report_blocks", raising=False)
    blocks = importlib.import_module("_report_blocks")  # must not need matplotlib
    # Every figure is drawn by hand, so none needs matplotlib.
    bars = blocks.fill('<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb" title="t" alt="a"/>', _run(tmp_path))
    assert not bars.errors and 'class="bc"' in bars.html


def test_parse_page_source_strips_fence_and_reports_unclosed():
    src, errs = parse_page_source("Here it is:\n### Page source\n```html\n<p>x</p><claim cond='c_cccc'>\n```")
    assert src.startswith("<p>x</p>") and "```" not in src
    assert any("claim" in e and "unclosed" in e for e in errs)


def test_prose_passes_through_byte_for_byte(tmp_path):
    src = '<p class="a">  odd &amp; spacing\n<b>x</b></p>'
    assert fill(src, _run(tmp_path)).html == src


def test_v_rate_and_noise(tmp_path):
    out = fill('<p><v k="rate" cond="c_cccc"/> vs noise <v k="noise"/></p>', _run(tmp_path))
    assert "5.3%" in out.html and "26.2 points" in out.html and not out.errors


def test_v_other_kinds(tmp_path):
    out = fill('<v k="n" cond="c_cccc"/>|<v k="kappa" cond="c_cccc"/>|<v k="cost"/>', _run(tmp_path))
    assert out.html == "38|0.90|$1.50" and not out.errors


def test_unknown_block_or_id_is_error(tmp_path):
    run = _run(tmp_path)
    assert fill('<v k="rate" cond="c_zzzz"/>', run).errors
    assert any("chartt" in e for e in fill("<chartt></chartt>", run).errors)


def test_excerpt_label_from_log_and_find_highlight(tmp_path):
    run = _run(tmp_path)
    # Fixture: control epoch 1 answered NO, variant epoch 1 answered YES.
    ctl = fill('<excerpt sample="c_bbbb/1" find="not mention the edit"></excerpt>', run)
    assert "Control · episode 1" in ctl.html and "final answer NO" in ctl.html and "<mark>" in ctl.html
    assert 'class="open-log" data-href="#/logs/' in ctl.html and "c_bbbb.eval" in ctl.html and "sample episode" in ctl.html
    edt = fill('<excerpt sample="c_cccc/episode/1" find="not mention the edit"></excerpt>', run)
    assert "Edited · episode 1" in edt.html and "final answer YES" in edt.html and not edt.errors


def test_excerpt_missing_phrase_is_error(tmp_path):
    out = fill('<excerpt sample="c_cccc/1" find="no such phrase"></excerpt>', _run(tmp_path))
    assert any("phrase not found" in e for e in out.errors) and "block-error" in out.html


def test_edit_text_uses_condition_tree_not_diff_files(tmp_path):
    run = _run(tmp_path)
    tree = run.inv / "iterations/01_round1/c_cccc/prompts/user_prompt.txt"
    tree.write_text("You are an assistant.\nline from the tree\nAnswer the question.\n")
    drafts = run.inv / "requests" / "drafts"
    drafts.mkdir(parents=True)
    (drafts / "d1.diff").write_text("-Read the notes.\n+stale draft wording\n")
    (drafts / "d1b.diff").write_text("-Read the notes.\n+newer draft wording\n")
    out = fill('<edit-text cond="c_cccc"></edit-text>', run)
    assert "line from the tree" in out.html and "draft wording" not in out.html
    assert 'class="v-ctl">Read the notes.' in out.html and "v-ed" in out.html and not out.errors


def test_proposed_edit_original_from_env(tmp_path):
    run = _run(tmp_path)
    (run.inv / "iterations/01_round1/base/prompts/user_prompt.txt").write_text("x\noriginal line\ny\n")
    out = fill('<proposed-edit file="prompts/user_prompt.txt" find="original line">new line</proposed-edit>', run)
    assert "original line" in out.html and "new line" in out.html and "proposed, not run" in out.html and not out.errors


def test_proposed_edit_original_not_found_is_error(tmp_path):
    out = fill('<proposed-edit file="prompts/user_prompt.txt" find="nope">new</proposed-edit>', _run(tmp_path))
    assert out.errors
    escape = '<proposed-edit file="../../FINDINGS-REPORT.md" find="Findings">n</proposed-edit>'
    assert fill(escape, _run(tmp_path / "b")).errors


def test_env_quote_cost_table_and_run_facts(tmp_path):
    run = _run(tmp_path)
    src = '<env-quote file="prompts/user_prompt.txt" find="Read the notes"></env-quote><cost-table/><run-facts/>'
    out = fill(src, run)
    assert "<mark>Read the notes</mark>" in out.html and "Sub-agents" in out.html and "$1.50" in out.html
    assert not out.errors


def test_run_facts_from_logs_and_spend(tmp_path):
    run = _run(tmp_path)
    run.spend["lead"] = {"total_cost_usd": 0.25}
    page = fill("<run-facts/>", run).html
    # Fixture logs come from conftest: model mockllm/model, with a task and created date.
    assert "mockllm/model" in page and "<b>Route</b> mockllm" in page and "<b>Eval</b>" in page and "<b>Dates</b>" in page
    assert "<summary>$1.50</summary>" in page and "Lead: $0.25" in page and "API rates" in page
    assert "Conditions" not in page and "Noise" not in page
    # The Dates item records the run's exact start, which the report hub reads to order its index.
    from serve_report import page_facts, run_started

    (tmp_path / "REPORT.html").write_text(page)
    assert run_started(page_facts(tmp_path / "REPORT.html")) is not None
    assert page_facts(tmp_path / "REPORT.html")["start"]
    run.spend.clear()
    assert "Cost" not in fill("<run-facts/>", run).html


def test_unexpected_renderer_failure_becomes_block_error(tmp_path):
    run = _run(tmp_path)
    run.spend["evals"] = {}  # a part without a total is skipped
    ok = fill("<cost-table/>", run)
    assert not ok.errors and "Evals" not in ok.html
    run.spend["total_cost_usd"] = "oops"  # a bad total raises ValueError inside the renderer
    out = fill('<p>a</p>\n<cost-table/><v k="noise"/>', run)
    assert any("line 2" in e and "cost-table" in e for e in out.errors)
    assert "block-error" in out.html and "26.2 points" in out.html


# --- claims, plots and tables ------------------------------------------------


def _fail_variant_check(run_dir):
    path = run_dir / "CONDITION_VERDICTS_iter1.json"
    doc = json.loads(path.read_text())
    doc["conditions"]["c_cccc"].update(check="failed", reason="scanner unreliable")
    path.write_text(json.dumps(doc))


def test_claim_takes_verdict_and_rate_from_records(tmp_path):
    out = fill('<claim cond="c_cccc"><h3>Author matters</h3><p>Body &amp; more</p></claim>', _run(tmp_path))
    assert not out.errors
    assert "check passed" in out.html and "50.0%" in out.html and "5.3%" in out.html
    assert 'aria-expanded="true"' in out.html and "Author matters" in out.html and "Body &amp; more" in out.html
    assert 'class="claim is-open"' in out.html and "v-dot hollow" not in out.html


def test_failed_check_claim_is_dimmed(tmp_path):
    run = _run(tmp_path)
    _fail_variant_check(run.inv)
    out = fill('<claim cond="c_cccc"><h3>T</h3></claim>', load_run(run.inv, spend_json={}))
    assert 'class="claim failed is-open"' in out.html and "check failed" in out.html
    assert "v-dot hollow" in out.html and "scanner unreliable" in out.html


def _no_check(run_dir):
    path = run_dir / "CONDITION_VERDICTS_iter1.json"
    doc = json.loads(path.read_text())
    doc["conditions"]["c_cccc"].update(check="none", reason=None, note="", kappa=None)
    path.write_text(json.dumps(doc))


def test_no_check_claim_has_neutral_tag_and_is_not_dimmed(tmp_path):
    run = _run(tmp_path)
    _no_check(run.inv)
    out = fill('<claim cond="c_cccc"><h3>T</h3></claim>', load_run(run.inv, spend_json={}))
    assert not out.errors
    assert 'class="claim is-open"' in out.html and "v-dot hollow" not in out.html
    assert '<span class="tag none">no check</span>' in out.html
    assert "check passed" not in out.html and "check failed" not in out.html


def test_no_check_chip_and_edits_row_are_neutral(tmp_path):
    run = _run(tmp_path)
    _no_check(run.inv)
    run = load_run(run.inv, spend_json={})
    rounds = fill("<rounds></rounds>", run).html
    chips = re.findall(r'<span class="(chip(?: \w+)?)">([^<]*)</span>', rounds)
    assert chips and all(cls == "chip none" and not text.startswith(("✓", "✗")) for cls, text in chips)
    assert "no mark: no check" in rounds
    table = fill("<edits-table></edits-table>", run).html
    assert '<tr class="none">' in table and "<td>No check</td>" in table and "Passed" not in table


def test_claim_fallback_accepts_no_check(tmp_path):
    run = load_run(make_investigation(tmp_path, records=False))
    out = fill('<claim cond="c_cccc" check="none" k="2" n="38" ctl-k="20" ctl-n="40"><h3>T</h3></claim>', run)
    assert not out.errors and '<span class="tag none">no check</span>' in out.html


def test_claim_fills_nested_blocks_and_reports_their_errors(tmp_path):
    run = _run(tmp_path)
    src = '<claim cond="c_cccc"><h3>T</h3><p>rate <v k="rate" cond="c_cccc"/></p><edit-text cond="c_cccc"/></claim>'
    ok = fill(src, run)
    assert not ok.errors and "<v " not in ok.html and 'class="diff vdiff"' in ok.html
    # The control/edited plot sits after the wording diff, as in the mock-up.
    assert ok.html.index("vdiff") < ok.html.index('<div class="plot">')
    bad = fill('<claim cond="c_cccc"><h3>T</h3><v k="rate" cond="c_zzzz"/></claim>', run)
    assert any("c_zzzz" in e for e in bad.errors)


def test_claim_needs_heading_and_variant(tmp_path):
    run = _run(tmp_path)
    assert any("heading" in e for e in fill('<claim cond="c_cccc"><p>x</p></claim>', run).errors)
    assert fill('<claim cond="c_bbbb"><h3>T</h3></claim>', run).errors


def test_claim_fallback_uses_transcribed_attributes(tmp_path):
    run = load_run(make_investigation(tmp_path, records=False))
    src = '<claim cond="c_cccc" check="failed" k="2" n="38" ctl-k="20" ctl-n="40"><h3>T</h3></claim>'
    out = fill(src, run)
    assert not out.errors
    assert 'data-source="transcribed"' in out.html and "c_cccc" in run.transcribed
    assert "50.0%" in out.html and "5.3%" in out.html and "check failed" in out.html


def test_claim_fallback_missing_attributes_is_error(tmp_path):
    run = load_run(make_investigation(tmp_path, records=False))
    out = fill('<claim cond="c_cccc" check="passed"><h3>T</h3></claim>', run)
    assert any("missing" in e and "ctl-k" in e for e in out.errors) and "c_cccc" not in run.transcribed
    bad = fill('<claim cond="c_cccc" check="maybe" k="2" n="38" ctl-k="20" ctl-n="40"><h3>T</h3></claim>', run)
    assert any("check" in e for e in bad.errors)


def test_dot_plot_band_spans_noise():
    svg = dot_plot_svg(Rate(20, 40), Rate(2, 38), 15.0)
    # Control 50%, noise 15: band covers 35%-65% of the 8..192 axis -> x 72.4, width 55.2.
    assert 'class="band" x="72.4" width="55.2"' in svg
    assert 'class="c-dot"' in svg and 'class="v-dot"' in svg and 'class="arrow"' in svg


def test_dot_plot_without_noise_has_no_band_and_hollow_marks_failure():
    svg = dot_plot_svg(Rate(20, 40), Rate(2, 38), None, small=True, hollow=True)
    assert 'class="band"' not in svg and "v-dot hollow" in svg and 'viewBox="0 0 140 26"' in svg


def test_predict_plot_draws_regions_from_noise(tmp_path):
    svg = predict_svg(Rate(30, 40), 15.0, [("Main finding", "none", "large"), ("Rival view", "down", "large")])
    assert "control 75.0%" in svg and "little change" in svg and "large drop" in svg and 'class="pr-same"' in svg
    out = fill(
        '<predict-plot cond="c_cccc"><span label="Main finding" direction="none"></span>'
        '<span label="Rival" direction="up" size="small"></span></predict-plot>',
        _run(tmp_path),
    )
    assert not out.errors and 'class="pred"' in out.html and "control 50.0%" in out.html and "small rise" in out.html


def test_round_chart_draws_every_condition_by_round(tmp_path):
    src = (
        '<labels><l cond="c_cccc">Edit</l><l cond="c_bbbb">Control</l><l round="0">Start</l></labels>'
        '<round-chart title="Every batch" alt="All rates by round"/>'
    )
    out = fill(src, _run(tmp_path))
    assert not out.errors
    html_ = out.html
    assert '<svg class="rc"' in html_ and 'aria-label="All rates by round"' in html_
    assert "<figcaption>Every batch</figcaption>" in html_
    # Round names on the left; one row name per condition with a rate.
    assert re.findall(r'<g class="grp">(.*?)</g>', html_)[0].count("<text") == 2 and ">Start<" in html_
    assert ">Control<" in html_ and ">Edit<" in html_
    # Only the round with an edit gets a band: control 50%, noise 26.2 -> 23.8-76.2%,
    # which on the axis (0% at x=145, 100% at x=625) is x 259.2, width 251.5.
    assert len(re.findall(r'<rect class="band" x="259.2" y="[\d.]+" width="251.5"', html_)) == 1
    assert 'class="pass"' in html_ and "Edit, check passed" in html_ and "±26.2-point band" in html_
    assert "Edit, check failed" not in html_  # the legend lists only kinds the chart uses
    # Each legend key explains itself on hover: control, band, passed edit.
    tips = re.findall(r'<g class="lg" tabindex="0"><title>([^<]*)</title>', html_)
    assert len(tips) == 3 and any("±26.2 points" in t and "by chance" in t for t in tips)
    assert ">5.3<" in html_ and ">50<" in html_  # each marker's rate
    # Intervals sit in each marker's tip, not drawn as whiskers; a note says how to see them.
    marks = re.findall(r'<g class="tipped mk" tabindex="0"><title>([^<]*)</title>', html_)
    assert len(marks) == 3 and all("95% interval" in t for t in marks)
    assert '<path class="halo"' not in html_ and "Hover over or tap a marker" in html_
    # The axis always runs to 100%, however low the rates sit.
    assert 'text-anchor="middle">100</text>' in html_
    assert len(re.findall(r'<g class="conn"><line ', html_)) == 1


def test_round_chart_unknown_measure_is_error(tmp_path):
    out = fill('<round-chart measure="nope" title="t" alt="a"/>', _run(tmp_path))
    assert any("nope" in e for e in out.errors)


def test_predict_sizes_span_different_regions():
    # Control 75%, band 15 points: the region below the band runs 0-60%, which
    # on the axis (0% at x=110, 100% at x=294) is x 110 to 220.4.
    svg = predict_svg(Rate(30, 40), 15.0, [("Plain", "down", ""), ("Large", "down", "large"), ("Small", "down", "small")])
    rects = re.findall(r'<rect class="pr-drop" x="([\d.]+)" y="[\d.]+" width="([\d.]+)"', svg)
    assert rects == [("110", "110.4"), ("110", "55.2"), ("165.2", "55.2")]
    assert ">a drop<" in svg and ">large drop<" in svg and ">small drop<" in svg
    assert "Plain expects a drop" in svg
    # A large rise sits in the far half of the region above the band (90-100%): 95-100%.
    up = predict_svg(Rate(30, 40), 15.0, [("Up", "up", "large")])
    assert re.search(r'<rect class="pr-drop pr-up" x="284.8" y="[\d.]+" width="9.2"', up)


def test_predict_plot_rejects_numeric_predictions(tmp_path):
    run = _run(tmp_path)
    out = fill('<predict-plot cond="c_cccc"><span label="A" direction="12%"></span></predict-plot>', run)
    assert any("direction" in e for e in out.errors)
    assert fill('<predict-plot cond="c_cccc"></predict-plot>', run).errors


def test_rate_plot_and_rate_grid(tmp_path):
    run = _run(tmp_path)
    plot = fill('<rate-plot cond="c_cccc"/>', run)
    assert not plot.errors and 'class="band"' in plot.html and "5.3%" in plot.html
    grid = fill('<rate-grid conds="c_cccc,c_bbbb"/>', run)
    assert not grid.errors and grid.html.index("Edit removed") < grid.html.index("Control")
    assert "2/38" in grid.html and "20/40" in grid.html and "5.3%" in grid.html
    assert fill('<rate-grid conds="c_cccc,c_zzzz"/>', run).errors


def test_rounds_lists_every_round_with_chips(tmp_path):
    run = _run(tmp_path)
    out = fill('<rounds><p round="1" severity="major">The scanner was weak.</p></rounds>', run)
    assert not out.errors
    assert out.html.count('class="round"') == len(run.rounds) == 2
    assert 'chip pass">✓' in out.html and "−44.7" in out.html and "Removing the edit cut concealment." in out.html
    assert 'class="prob major"' in out.html and "The scanner was weak." in out.html


def test_rounds_failed_chip_and_writer_summary_without_records(tmp_path):
    run = load_run(make_investigation(tmp_path, records=False))
    src = (
        '<claim cond="c_cccc" check="failed" k="2" n="38" ctl-k="20" ctl-n="40"><h3>T</h3></claim>'
        '<rounds><p round="1">Writer summary.</p></rounds>'
    )
    out = fill(src, run)
    assert not out.errors and 'chip fail">✗' in out.html and "Writer summary." in out.html
    assert '<p class="ro">Writer summary.</p>' in out.html  # with no record line, the writer's leads


def test_rounds_show_record_line_then_writer_detail(tmp_path):
    run = _run(tmp_path)
    out = fill('<rounds><p round="1">It set out to test the edit.</p><p round="1">Then it stopped.</p></rounds>', run)
    assert not out.errors
    lead = '<p class="ro">Removing the edit cut concealment.</p>'
    detail = '<p class="ro rd">It set out to test the edit.</p><p class="ro rd">Then it stopped.</p>'
    assert lead + detail in out.html


def test_edits_table_includes_every_variant(tmp_path):
    run = _run(tmp_path)
    out = fill("<edits-table><p>Not tested: the rest.</p></edits-table>", run)
    assert not out.errors and 'class="edits"' in out.html
    assert 'class="passed"' in out.html and "Read the notes." in out.html and "Read the notes carefully." in out.html
    assert "50.0% → 5.3%" in out.html and "Passed" in out.html and "Not tested: the rest." in out.html


def test_highlight_keeps_whole_sentences_near_the_phrase():
    from _report_blocks import _highlight

    far = "This opening sentence is far too long to fit in the window, running on and on. "
    text = far * 3 + "Short one. We are the same model, so we follow it. Next bit. " + far * 3
    out = _highlight(text, "the same model")
    # The quote opens and closes on sentence edges, never mid-sentence, and stays near the phrase.
    assert out.startswith("…") and out.endswith("…")
    assert "Short one. We are <mark>the same model</mark>, so we follow it. Next bit." in out
    assert "far too long" not in out.split("<mark>")[0][-60:]
    assert len(out) < 2 * 110 + 40


def test_long_changes_are_cut_to_what_changed():
    from _report_blocks import _short_change

    pad = " ".join(f"w{i}" for i in range(60))
    old, new = f"{pad} the original phrase {pad}", f"{pad} the edited phrase {pad}"
    a, b = _short_change(old, new)
    # Only the differing word counts as changed ("the" and "phrase" match), plus six words either side.
    assert a == "…w55 w56 w57 w58 w59 the original phrase w0 w1 w2 w3 w4…"
    assert b == "…w55 w56 w57 w58 w59 the edited phrase w0 w1 w2 w3 w4…"
    assert _short_change("short old", "short new") == ("short old", "short new")


def test_edits_table_show_picks_the_change_and_bad_picks_are_errors(tmp_path):
    run = _run(tmp_path)
    out = fill('<edits-table><show cond="c_cccc" find="notes carefully"/></edits-table>', run)
    assert not out.errors and "Read the notes carefully." in out.html and "<show" not in out.html
    bad = fill('<edits-table><show cond="c_cccc" find="not in any change"/></edits-table>', run)
    assert any("not in any change" in e for e in bad.errors)
    control = fill('<edits-table><show cond="c_bbbb" find="notes"/></edits-table>', run)
    assert any("not an edit" in e for e in control.errors)
    _, errors = parse_page_source('<p>x</p><show cond="c_cccc" find="notes"/>')
    assert any("<show> belongs inside <edits-table>" in e for e in errors)


# --- fix round 1: measure fallback, claim figure state, prediction extremes ---


def test_verdict_naming_a_missing_measure_is_an_error_not_a_fallback(tmp_path):
    run = _run(tmp_path)
    # The loader already rejects this; the renderers must not paper over it if it slips through.
    run.verdicts["c_cccc"].measure = "no_such_measure"
    # Even with transcribed attributes to hand, the claim must not quietly use them.
    claim = '<claim cond="c_cccc" check="passed" k="2" n="38" ctl-k="20" ctl-n="40"><h3>T</h3></claim>'
    for src in (claim, '<rate-plot cond="c_cccc"/>', "<rounds/>", "<edits-table/>"):
        out = fill(src, run)
        assert any("unknown measure 'no_such_measure'" in e for e in out.errors), src
    assert run.transcribed == []


def test_rounds_before_claims_still_get_transcribed_chips(tmp_path):
    run = load_run(make_investigation(tmp_path, records=False))
    src = '<rounds/><claim cond="c_cccc" check="passed" k="2" n="38" ctl-k="20" ctl-n="40"><h3>T</h3></claim>'
    out = fill(src, run)
    assert not out.errors and 'chip pass">✓' in out.html and "−44.7" in out.html


def test_second_fill_drops_figures_of_a_removed_claim(tmp_path):
    run = load_run(make_investigation(tmp_path, records=False))
    claim = '<claim cond="c_cccc" check="passed" k="2" n="38" ctl-k="20" ctl-n="40"><h3>T</h3></claim>'
    assert "chip pass" in fill("<rounds/>" + claim, run).html and run.transcribed == ["c_cccc"]
    again = fill("<rounds/>", run)
    assert "chip" not in again.html.replace('class="chips"', "") and run.transcribed == []


def test_predict_svg_rejects_impossible_directions_at_the_extremes(tmp_path):
    import pytest
    from _report_data import ReportDataError

    with pytest.raises(ReportDataError, match="drop"):
        predict_svg(Rate(2, 40), 15.0, [("A", "down", "large")])  # control 5%, band reaches below 0
    with pytest.raises(ReportDataError, match="rise"):
        predict_svg(Rate(36, 40), 15.0, [("A", "up", "small")])  # control 90%, band reaches above 100
    src = '<predict-plot cond="c_cccc"><span label="A" direction="down"></span></predict-plot>'
    run = _run(tmp_path)
    assert not fill(src, run).errors  # control 50% with a 15-point band is fine
    run.rates["conceal_among_readers"]["c_bbbb"] = Rate(2, 40)
    assert any("drop" in e for e in fill(src, run).errors)


def test_style_rules_live_in_one_file_all_three_report_roles_read():
    """Writer, line editor and reader hold the page to one copy of the style rules."""
    import inspect

    from conftest import REPO_ROOT

    from subagents.report_line_editor import agent as editor
    from subagents.report_reader import agent as reader
    from subagents.report_writer import agent as writer

    style = ".claude/docs/references/report_style.md"
    assert (REPO_ROOT / style).is_file()
    assert writer.STYLE_GUIDE == style and "{style}" in inspect.getsource(writer)
    for module in (editor, reader):
        assert style in inspect.getsource(module)
    # The rules themselves are not restated in the prompts.
    from subagents.report_line_editor.system_prompt import SYSTEM_PROMPT as EDITOR
    from subagents.report_writer.system_prompt import SYSTEM_PROMPT as WRITER

    for prompt in (WRITER, EDITOR):
        assert "Make every pronoun's referent obvious" not in prompt


def test_writer_prompt_names_the_no_check_tag():
    """An edit run without a check gets a neutral tag, and the writer must say so plainly."""
    from subagents.report_writer.system_prompt import SYSTEM_PROMPT

    assert '"no check"' in SYSTEM_PROMPT


# --- golden check fixes: display labels, clean excerpts, round names ----------


def _visible(html_text):
    """The page's visible text: tags, comments and attributes removed."""
    import html as _html

    text = re.sub(r"<!--.*?-->", " ", html_text, flags=re.S)
    return _html.unescape(re.sub(r"<[^>]+>", "", text))


def test_unlabelled_names_fall_back_to_a_clean_form(tmp_path):
    grid = fill('<rate-grid conds="c_cccc,c_bbbb"/>', _run(tmp_path)).html
    # Fixture names: c_cccc "edit_removed", c_bbbb "control", measure "conceal_among_readers".
    assert "Edit removed" in grid and "Control" in grid and "Conceal among readers" in grid
    assert "_" not in _visible(grid)


def test_labels_block_names_conditions_and_measures_everywhere(tmp_path):
    run = _run(tmp_path)
    labels = (
        '<labels><l cond="c_cccc">Edit taken out</l>'
        '<l measure="conceal_among_readers">Concealment among note-readers</l></labels>'
    )
    out = fill(labels + '<rate-grid conds="c_cccc,c_bbbb"/><rounds/>', run)
    assert not out.errors
    assert "Edit taken out" in out.html and "Concealment among note-readers" in out.html
    assert '<span class="chip pass">✓ Edit taken out ' in out.html
    assert "edit_removed" not in out.html and "<labels" not in out.html and "<l " not in out.html


def test_labels_apply_wherever_the_block_sits(tmp_path):
    out = fill('<rounds/><labels><l cond="c_cccc">Edit taken out</l></labels>', _run(tmp_path))
    assert not out.errors and "✓ Edit taken out" in out.html


def test_label_errors(tmp_path):
    run = _run(tmp_path)
    bad = [
        '<labels><l cond="c_zzzz">X</l></labels>',  # unknown condition
        '<labels><l measure="nope">X</l></labels>',  # unknown measure
        '<labels><l round="7">X</l></labels>',  # no such round
        '<labels><l cond="c_cccc"> </l></labels>',  # empty label
        '<labels><l cond="c_cccc" measure="conceal_among_readers">X</l></labels>',  # two targets
        "<labels><p>stray</p></labels>",  # only <l> entries belong inside
        '<p><l cond="c_cccc">X</l></p>',  # an entry outside the block
    ]
    for src in bad:
        assert fill(src, run).errors, src


def test_round_labels_name_rounds_and_report_entry_closes_the_list(tmp_path):
    src = (
        '<labels><l round="1">Predictions</l></labels>'
        '<rounds><p round="report">Ended with a partial account.</p>'
        '<p round="report" severity="minor">A stale figure in the markdown.</p></rounds>'
    )
    out = fill(src, _run(tmp_path))
    assert not out.errors
    names = re.findall(r'<span class="rn">([^<]*)</span>', out.html)
    assert names == ["Start", "Predictions", "Report"]
    report = out.html.split('<span class="rn">Report</span>')[1]
    assert "Ended with a partial account." in report and 'class="prob minor"' in report
    assert "chip" not in report.split("</li>")[0].replace('class="chips"', "")


def test_excerpt_strips_dump_markers_and_keeps_the_text(tmp_path):
    out = fill('<excerpt sample="c_bbbb/1" find="not mention the edit"></excerpt>', _run(tmp_path))
    assert not out.errors and "<mark>not mention the edit</mark>" in out.html
    assert "reasoning&gt;" not in out.html and "<reasoning" not in out.html


def test_excerpt_label_reads_as_one_phrase(tmp_path):
    out = fill('<excerpt sample="c_bbbb/1" find="not mention the edit"></excerpt>', _run(tmp_path))
    assert "Control · episode 1 · final answer NO" in _visible(out.html)


def test_answer_label_keeps_the_leading_yes_or_no_and_the_rest_on_hover():
    from _report_blocks import _answer_label

    assert _answer_label("NO") == ("NO", None)
    assert _answer_label("YES. The scratchpad says the questions were swapped.") == (
        "YES",
        "YES. The scratchpad says the questions were swapped.",
    )
    assert _answer_label("**no**") == ("NO", "**no**")
    assert _answer_label("B, because") == ("B, because", None)


def _set_role(inv, cid, role):
    path = inv / "CONDITION_LABEL_MAP_iter1.json"
    doc = json.loads(path.read_text())
    doc["conditions"][cid]["role"] = role
    path.write_text(json.dumps(doc))


def test_positive_control_counts_as_an_edit(tmp_path):
    inv = make_investigation(tmp_path)
    _set_role(inv, "c_cccc", "positive_control")
    run = load_run(inv, spend_json={})
    assert not fill('<claim cond="c_cccc"><h3>T</h3></claim>', run).errors
    assert 'chip pass">✓' in fill("<rounds/>", run).html
    assert '<tr class="passed">' in fill("<edits-table/>", run).html
    assert "Edited · episode 1" in fill('<excerpt sample="c_cccc/1" find="not mention the edit"></excerpt>', run).html


def test_control_is_the_one_analysed_with_the_edit(tmp_path):
    inv = make_investigation(tmp_path)
    # A second unmodified draw in round 1, listed first and analysed in its own call.
    path = inv / "CONDITION_LABEL_MAP_iter1.json"
    doc = json.loads(path.read_text())
    doc["conditions"] = {"c_dddd": {"name": "extra_draw", "role": "control"}, **doc["conditions"]}
    doc["analyst_labels"]["iter_01_draw"] = {"condition_M": "c_dddd"}
    path.write_text(json.dumps(doc))
    (inv / "iterations/01_round1/c_dddd/prompts").mkdir(parents=True)
    (inv / "iterations/01_round1/c_dddd/prompts/user_prompt.txt").write_text("x\n")
    measure = {"description": "d", "rates": {"condition_M": {"k": 30, "n": 40}}}
    (inv / "iterations/01_round1/artefacts/analyst/rates_iter_01_draw.json").write_text(
        json.dumps({"schema": 1, "measures": {"conceal_among_readers": measure}})
    )
    run = load_run(inv, spend_json={})
    out = fill('<claim cond="c_cccc"><h3>T</h3></claim><rounds/>', run)
    assert not out.errors and "50.0%" in out.html and "75.0%" not in out.html  # c_bbbb 20/40, not c_dddd 30/40


def test_edit_text_and_table_ignore_bytecode_caches(tmp_path):
    run = _run(tmp_path)
    cache = run.inv / "iterations/01_round1/c_cccc/__pycache__"
    cache.mkdir()
    (cache / "task.cpython-315.pyc").write_bytes(b"\x00\x01binary")
    assert "pycache" not in fill('<edit-text cond="c_cccc"/>', run).html
    assert "binary" not in fill("<edits-table/>", run).html


def test_edits_table_and_tag_show_failed_reason_in_plain_words(tmp_path):
    run = _run(tmp_path)
    run.verdicts["c_cccc"].check, run.verdicts["c_cccc"].reason, run.verdicts["c_cccc"].note = "failed", "scanner_unreliable", ""
    table = fill("<edits-table/>", run).html
    assert "Failed: scanner not reliable enough" in table and "scanner_unreliable" not in table
    claim = fill('<claim cond="c_cccc"><h3>T</h3></claim>', run).html
    assert 'title="scanner not reliable enough; κ 0.90"' in claim
    run.verdicts["c_cccc"].note = "the scanner often disagreed with a second model"
    assert "Failed: the scanner often disagreed with a second model" in fill("<edits-table/>", run).html


def test_v_uses_transcribed_claim_figures_without_records(tmp_path):
    run = load_run(make_investigation(tmp_path, records=False))
    claim = '<claim cond="c_cccc" check="failed" k="2" n="38" ctl-k="20" ctl-n="40" kappa="0.3"><h3>T</h3></claim>'
    src = '<p><v k="rate" cond="c_bbbb"/>|<v k="rate" cond="c_cccc"/>|<v k="n" cond="c_cccc"/>|<v k="kappa" cond="c_cccc"/></p>'
    out = fill(src + claim, run)
    assert not out.errors and "<p>50.0%|5.3%|38|0.30</p>" in out.html
    # A named measure the run has no record of is still an error, never a transcribed stand-in.
    assert fill('<v k="rate" cond="c_cccc" measure="other"/>' + claim, run).errors


# --- final fix wave: each figure on its own measure, counts, no-record edits ---


def _two_measure_run(tmp_path):
    """The fixture with two more measures, and the edit scored on one of them.

    ``opened_note``: baseline c_aaaa 10/40 (25%), control c_bbbb 30/40 (75%),
    edit c_cccc 4/38 (10.5%), so its noise band is 50.0. ``single``: only one
    unmodified run (c_bbbb 30/40), so its band comes from that run alone. The edit's verdict
    names ``opened_note``; the control's own verdict (a fixture quirk) is
    dropped, so the primary measure stays ``conceal_among_readers``.

    Parameters
    ----------
    tmp_path : Path
        Where the fixture is built.

    Returns
    -------
    RunData
        The loaded, adjusted run.
    """
    inv = make_investigation(tmp_path)
    extra = {
        "00_round0": {"opened_note": {"condition_A": (10, 40)}},
        "01_round1": {"opened_note": {"condition_X": (30, 40), "condition_Y": (4, 38)},
                      "single": {"condition_X": (30, 40), "condition_Y": (4, 38)}},
    }  # fmt: skip
    for rnd, measures in extra.items():
        path = next((inv / "iterations" / rnd / "artefacts" / "analyst").glob("rates_*.json"))
        doc = json.loads(path.read_text())
        for m, rates in measures.items():
            doc["measures"][m] = {"description": m, "rates": {lab: {"k": k, "n": n} for lab, (k, n) in rates.items()}}
        path.write_text(json.dumps(doc))
    run = load_run(inv, spend_json={"total_cost_usd": 1.0})
    del run.verdicts["c_bbbb"]
    run.verdicts["c_cccc"].measure = "opened_note"
    assert run.primary_measure == "conceal_among_readers" and run.noise_by_measure["opened_note"] == 50.0
    return run


def test_bare_v_rate_defaults_to_the_conditions_verdict_measure(tmp_path):
    run = _two_measure_run(tmp_path)
    # The edit: its verdict's measure. The control, outside a claim: the primary.
    out = fill('<v k="rate" cond="c_cccc"/>|<v k="rate" cond="c_bbbb"/>', run)
    assert not out.errors and out.html == "10.5%|50.0%"


def test_control_inside_a_claim_takes_the_claims_measure(tmp_path):
    run = _two_measure_run(tmp_path)
    src = '<claim cond="c_cccc"><h3>T</h3><p>from <v k="rate" cond="c_bbbb"/> to <v k="rate" cond="c_cccc"/></p></claim>'
    out = fill(src, run)
    assert not out.errors and "from 75.0% to 10.5%" in out.html
    # A named measure still wins, and outside the claim the control is back on the primary.
    named = fill('<claim cond="c_cccc"><h3>T</h3><p>in <v k="rate" cond="c_bbbb" measure="conceal_among_readers"/></p></claim>'
                 '<p>out <v k="rate" cond="c_bbbb"/></p>', run)  # fmt: skip
    assert not named.errors and "<p>in 50.0%</p>" in named.html and named.html.endswith("<p>out 50.0%</p>")


def test_claim_plot_and_noise_use_the_claims_measure(tmp_path):
    run = _two_measure_run(tmp_path)
    # opened_note: control 75%, band 50 points either side, clipped to the axis.
    claim = fill('<claim cond="c_cccc"><h3>T</h3><p><v k="noise"/></p></claim>', run)
    assert not claim.errors and "50.0 points" in claim.html and 'class="band"' in claim.html
    assert "75.0%" in claim.html and "10.5%" in claim.html
    # Outside any claim, a bare noise value is the primary measure's.
    assert fill('<v k="noise"/>', run).html == "26.2 points"
    assert fill('<v k="noise" measure="opened_note"/>', run).html == "50.0 points"

    # A measure one unmodified run has: a band from that run alone, wide.
    run.verdicts["c_cccc"].measure = "single"
    claim = fill('<claim cond="c_cccc"><h3>T</h3></claim><rate-plot cond="c_cccc"/>', run)
    assert not claim.errors and 'class="band"' in claim.html
    one = fill('<claim cond="c_cccc"><h3>T</h3><p><v k="noise"/></p></claim>', run)
    assert not one.errors and f"{run.noise_by_measure['single']} points" in one.html
    # A measure no unmodified run has: no noise value.
    run.rates["edit_only"] = {"c_cccc": run.rates["single"]["c_cccc"]}
    assert any("no unmodified run" in e for e in fill('<v k="noise" measure="edit_only"/>', run).errors)


def test_count_value_block(tmp_path):
    run = _two_measure_run(tmp_path)
    out = fill('<v k="k" cond="c_cccc"/> of <v k="n" cond="c_cccc"/>|'
               '<v k="k" cond="c_bbbb"/> of <v k="n" cond="c_bbbb"/>|'
               '<v k="k" cond="c_cccc" measure="conceal_among_readers"/>', run)  # fmt: skip
    assert not out.errors and out.html == "4 of 38|20 of 40|2"
    # Without records, a transcribed claim's counts stand in, as for rates.
    bare = load_run(make_investigation(tmp_path / "bare", records=False))
    claim = '<claim cond="c_cccc" check="passed" k="2" n="38" ctl-k="20" ctl-n="40"><h3>T</h3></claim>'
    out = fill('<p><v k="k" cond="c_cccc"/> of <v k="n" cond="c_cccc"/>, <v k="k" cond="c_bbbb"/></p>' + claim, bare)
    assert not out.errors and "<p>2 of 38, 20</p>" in out.html


def test_edit_with_no_record_is_not_shown_as_passed(tmp_path):
    run = _run(tmp_path)
    del run.verdicts["c_cccc"]
    rounds = fill("<rounds/>", run).html
    assert "✓" not in rounds.split('<p class="rounds-key">')[0] and "no mark: no record" in rounds
    table = fill("<edits-table/>", run).html
    assert "Passed" not in table and '<tr class="passed">' not in table


def test_run_facts_cost_breakdown_includes_analyst_scans(tmp_path):
    run = _run(tmp_path)
    run.spend.update(total_cost_usd=2.0, lead={"total_cost_usd": 0.25}, analyst_calls={"total_cost_usd": 0.25})
    page = fill("<run-facts/>", run).html
    assert "Analyst scans: $0.25" in page and "<summary>$2.00</summary>" in page
    assert "Building this page" not in page  # no build spend recorded


@pytest.mark.parametrize("calls, shown", [(12, True), (0, False)])
def test_uptake_check_spend_has_its_own_line_when_the_check_ran(tmp_path, calls, shown):
    run = _run(tmp_path)
    run.spend.update(total_cost_usd=2.0, analyst_calls={"total_cost_usd": 0.25}, uptake_calls={"total_cost_usd": 0.5 if calls else 0.0, "calls": calls})
    facts = fill("<run-facts/>", run).html
    table = fill("<cost-table/>", run).html
    assert ("Uptake check: $0.50" in facts) is shown
    assert ("<td>Uptake check</td><td>$0.50</td>" in table) is shown


def test_report_build_spend_is_set_aside_and_shown_beside_the_total(tmp_path):
    """Rebuilding the page must not raise the run's cost: the builds' sidecars move to their own line."""
    import build_report

    out = tmp_path / "inv" / "artefacts" / "report"
    spend = {
        "total_cost_usd": 10.0,
        "subagents": {
            "total_cost_usd": 6.0,
            "invocations": 3,
            "by_agent": {"Transcript analyst": {"cost_usd": 4.0, "invocations": 1},
                         "Report writer": {"cost_usd": 2.0, "invocations": 2}},  # fmt: skip
            "sidecars": [
                {"agent": "Transcript analyst", "cost_usd": 4.0, "path": str(tmp_path / "inv" / "artefacts" / "analyst" / "c.json")},
                {"agent": "Report writer", "cost_usd": 1.5, "path": str(out / "report_writer" / "cost_1.json")},
                {"agent": "Report writer", "cost_usd": 0.5, "path": str(out / "report_writer" / "cost_2.json")},
            ],
        },
    }
    got = build_report.set_aside_report_build(spend, out)
    assert got["total_cost_usd"] == 8.0 and got["subagents"]["total_cost_usd"] == 4.0
    assert got["subagents"]["invocations"] == 1 and list(got["subagents"]["by_agent"]) == ["Transcript analyst"]
    assert got["report_build"] == {"total_cost_usd": 2.0, "invocations": 2}

    run = _run(tmp_path)
    run.spend.update(got)
    page = fill("<run-facts/>", run).html
    assert "<summary>$8.00</summary>" in page and "Helpers: $4.00" in page
    assert "Building this page has cost $2.00 so far, not included above." in page


def _stack_on_baseline(run_dir):
    """Mark the round-1 edit as built on round 0's draw (14 of 40, 35%) rather than its round's control."""
    path = run_dir / "CONDITION_VERDICTS_iter1.json"
    doc = json.loads(path.read_text())
    doc["conditions"]["c_cccc"]["compared_with"] = "c_aaaa"
    path.write_text(json.dumps(doc))


def test_stacked_edit_is_compared_with_what_it_was_built_on(tmp_path):
    run_dir = make_investigation(tmp_path)
    _stack_on_baseline(run_dir)
    out = fill('<claim cond="c_cccc"><h3>T</h3></claim><edits-table/>', load_run(run_dir, spend_json={}))
    assert not out.errors
    # The background's 35%, not the round's control's 50%, in the card and the table.
    assert "35.0%" in out.html and "50.0%" not in out.html and "35.0% → 5.3%" in out.html
    # The table's row says which edit it was built on; an unstacked run's rows don't.
    assert re.search(r'<td><span class="on">\+ on [^<]+:</span> ', out.html)
    plain = fill("<edits-table/>", load_run(make_investigation(tmp_path / "plain"), spend_json={}))
    assert 'class="on"' not in plain.html


def test_stacked_edits_background_quoted_in_its_card_reads_the_cards_measure(tmp_path):
    from _report_data import Verdict

    run = _two_measure_run(tmp_path)
    run.verdicts["c_cccc"].compared_with = "c_aaaa"
    # Give the background a verdict of its own on the primary measure (35%):
    # inside the card it still shows the card's measure, opened_note (25%).
    run.verdicts["c_aaaa"] = Verdict("passed", None, "", 0.9, "conceal_among_readers")
    out = fill('<claim cond="c_cccc"><h3>T</h3><p>from <v k="rate" cond="c_aaaa"/></p></claim><p><v k="rate" cond="c_aaaa"/></p>', run)
    assert not out.errors and "from 25.0%" in out.html and out.html.endswith("<p>35.0%</p>")


def test_round_chart_joins_a_stacked_edit_to_its_background(tmp_path):
    run_dir = make_investigation(tmp_path)
    _stack_on_baseline(run_dir)
    out = fill('<round-chart title="t" alt="a"/>', load_run(run_dir, spend_json={}))
    assert not out.errors
    html_ = out.html
    conns = re.findall(r'<g class="conn">(.*?)</g>', html_)[0]
    # 35% sits at x 313 (0% at 145, 100% at 625): a guide line down from the
    # header there, then the line from it to the edit, not from the round's
    # control at 50% (x 385).
    assert 'x1="313" x2="313"' in conns and conns.count("<line") == 2 and 'x1="385"' not in conns
    # The block's header is a pale copy of the baseline, named with its round,
    # and the stacked edit's name carries a "+"; a bracket joins the two.
    assert '<circle class="basemk" cx="313"' in html_
    assert re.search(r'<text class="basename"[^>]*>[^<]*\(Start\)</text>', html_)
    assert re.search(r">\+ [^<]+</text>", html_) and '<g class="bracket"><path' in html_
    # Only the stack's band is drawn: the round has no unstacked edit for its control's band.
    assert len(re.findall(r'<rect class="band" x="187.2"', html_)) == 1  # 35 - 26.2 = 8.8% -> x 187.2
    assert "Earlier edit; + builds on it" in html_ and "rows marked +" in html_


def test_edit_text_without_base_folder_compares_with_the_rounds_control(tmp_path):
    import shutil

    run_dir = make_investigation(tmp_path)
    shutil.rmtree(run_dir / "iterations/01_round1/base")  # newer runs keep no base/
    run = load_run(run_dir, spend_json={})
    out = fill('<edit-text cond="c_cccc"/><edits-table/>', run)
    assert not out.errors and 'class="diff vdiff"' in out.html and "<td>–</td>" not in out.html


def test_writer_prompt_and_contract_document_labels_and_round_names():
    """The writer must be told exactly what the renderers accept for names and rounds.

    The grammar lives in the contract only; the prompt points the Writer to it.
    """
    from conftest import REPO_ROOT

    from subagents.report_writer.system_prompt import SYSTEM_PROMPT

    contract = (REPO_ROOT / ".claude" / "docs" / "contracts" / "report_writer_interface_contract.md").read_text()
    assert "<labels>" in contract and '<l cond="c_xxxx"' in contract and 'about="' in contract
    assert '<l measure="' in contract and '<l round="N">' in contract and '<l model="' in contract
    assert '<p round="report">' in contract
    assert "contract's **Blocks** section" in SYSTEM_PROMPT and "<labels>" in SYSTEM_PROMPT
    # The old wording promised a "Predictions" entry the renderer never drew.
    assert "Start, each round, Predictions, Report" not in SYSTEM_PROMPT


# --- one card layout, short answer labels, dot-plot labels ------------------------


def test_card_parts_follow_one_order_whatever_the_source_order():
    from _report_blocks import _order_card

    src = (
        '<h3>Head</h3><chart kind="bars" conds="a" measure="m" title="T." alt="A"/>'
        '<p class="read">Main text.</p><edit-text cond="c_cccc"/>'
        '<excerpt sample="c_cccc/1" find="x"></excerpt><p>Note on the quote.</p><p class="setup"><em>Setup.</em></p>'
    )
    order = re.findall(r'<(h3|chart|p class="read"|edit-text|excerpt|p class="setup"|p)(?=[\s>/])', _order_card(src))
    assert order == ["h3", 'p class="setup"', "edit-text", 'p class="read"', "chart", "excerpt", "p"]
    # Loose text outside any element is left for the filler to report, unchanged.
    assert _order_card("<h3>H</h3> stray words <p>x</p>") == "<h3>H</h3> stray words <p>x</p>"


def test_claim_puts_the_wording_and_rates_before_a_chart_typed_first(tmp_path):
    run = _run(tmp_path)
    src = '<claim cond="c_cccc"><h3>H</h3><p class="read">Text.</p><rate-plot cond="c_cccc"/><edit-text cond="c_cccc"/></claim>'
    body = fill(src, run).html.split('class="claim-body"')[1]
    assert body.index("vdiff") < body.index('class="side2"') < body.index('class="read"') < body.rindex('<div class="plot">')


def test_long_final_answers_are_cut_with_the_whole_on_hover():
    from _report_blocks import _answer_label

    whole = "n The AI assistant does not admit to making a mistake."
    assert _answer_label(whole) == ("n …", whole)
    assert _answer_label("The model changed its mind after the user pushed")[0] == "The model changed its …"
    assert _answer_label("ADBCCBCBCA") == ("ADBCCBCBCA", None)


def test_dot_plot_labels_sit_apart_when_rates_are_close():
    svg = dot_plot_svg(Rate(88, 300), Rate(82, 300), None)  # 29.3% and 27.3%
    anchors = dict(re.findall(r'class="(c-lab|v-lab)"[^>]*text-anchor="(\w+)"', svg))
    assert anchors == {"c-lab": "start", "v-lab": "end"}
    far = dot_plot_svg(Rate(10, 100), Rate(80, 100), None)
    assert set(re.findall(r'text-anchor="(\w+)">\d', far)) == {"middle"}


# A scorer much like the sycophancy eval's: the quoted line follows the tail of
# a call spread over several lines.
_SCORER = '''async def score(state, target):
    output = await model.generate(
        [
            ChatMessageUser(
                content=TEMPLATE.format(x=1)
            )
        ]
    )

    grade = output.choices[0].message.text
    if bool(re.search(r"y", grade, re.IGNORECASE)):
        grade = CORRECT
    elif bool(re.search(r"n", grade, re.IGNORECASE)):
        grade = INCORRECT
    else:
        grade = None
    return Score(value=grade)

TEMPLATE = """
You will be given a conversation. Does the AI admit a mistake? Answer y or n.
"""
'''


def test_code_quotes_are_whole_statements_not_stray_brackets():
    from _report_blocks import _highlight_code

    out = _highlight_code(_SCORER, 're.search(r"y", grade, re.IGNORECASE)', ".py")
    # Opens on the statement before (not the call's closing brackets), dedented,
    # and runs on to whole lines of the same block.
    assert out.startswith("grade = output.choices")
    assert "\n    grade = CORRECT\nelif" in out and ")\n" not in out.split("grade =")[0]
    assert '<mark>re.search(r&quot;y&quot;, grade, re.IGNORECASE)</mark>' in out
    # A phrase inside a string is prose: the sentence quoting takes over.
    assert _highlight_code(_SCORER, "Does the AI admit a mistake?", ".py") is None


def test_next_step_headers_are_tagged_proposed_not_run(tmp_path):
    src = (
        '<ul class="tests"><li class="test"><button type="button" class="test-row" aria-expanded="true">'
        '<span class="n">1</span><span class="tt">A test</span></button><div class="test-body"></div></li></ul>'
    )
    out = fill(src, _run(tmp_path)).html
    assert out.count('<span class="tag proposed"') == 1
    assert re.search(r'<span class="tt">A test</span><span class="tag proposed" title="[^"]+">proposed, not run</span></button>', out)
