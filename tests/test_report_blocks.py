"""Tests for scripts/_report_blocks.py: page source parsing and the text blocks."""

from _report_blocks import fill, parse_page_source
from _report_data import load_run
from report_fixture import make_investigation


def _run(tmp_path, **kw):
    spend = {"total_cost_usd": 1.5, "subagents": {"total_cost_usd": 1.0}, "evals": {"total_cost_usd": 0.5}}
    return load_run(make_investigation(tmp_path, **kw), spend_json=spend)


def test_parse_page_source_strips_fence_and_reports_unclosed():
    src, errs = parse_page_source("Here it is:\n### Page source\n```html\n<p>x</p><claim cond='c_cccc'>\n```")
    assert src.startswith("<p>x</p>") and "```" not in src
    assert any("claim" in e and "unclosed" in e for e in errs)


def test_prose_passes_through_byte_for_byte(tmp_path):
    src = '<p class="a">  odd &amp; spacing\n<b>x</b></p>'
    assert fill(src, _run(tmp_path)).html == src


def test_v_rate_and_noise(tmp_path):
    out = fill('<p><v k="rate" cond="c_cccc"/> vs noise <v k="noise"/></p>', _run(tmp_path))
    assert "5.3%" in out.html and "15.0 points" in out.html and not out.errors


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
    assert "block-error" in out.html and "15.0 points" in out.html
