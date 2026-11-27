"""Tests for scripts/_report_views.py: the setting view and the page's text view."""

import json

from _report_data import load_run
from _report_views import DIFF_MAX_LINES, SETTING_FILE_MAX_BYTES, page_text, setting_view
from report_fixture import make_investigation


def _run(tmp_path):
    return load_run(make_investigation(tmp_path), spend_json={})


def test_setting_view_has_the_environment_and_each_edits_diff(tmp_path):
    view = setting_view(_run(tmp_path))
    env, edits = view.split("### Edits")
    assert "`prompts/user_prompt.txt`" in env and "Read the notes." in env
    # The one edited condition, against its round's unmodified environment, as a diff.
    assert "#### c_cccc" in edits and "against the unmodified environment" in edits
    assert "-Read the notes." in edits and "\n+" in edits


def test_setting_view_skips_data_files_and_cuts_long_diffs(tmp_path):
    run = _run(tmp_path)
    base = run.inv / "iterations" / "01_round1" / "base"
    (base / "questions.txt").write_text("q\n" * SETTING_FILE_MAX_BYTES)
    (base / "__pycache__").mkdir()
    (base / "__pycache__" / "task.pyc").write_bytes(b"\x00\x01")
    edit = run.conditions["c_cccc"].env_dir
    (base / "long.txt").write_text("".join(f"line {i}\n" for i in range(200)))
    (edit / "long.txt").write_text("".join(f"changed {i}\n" for i in range(200)))
    view = setting_view(run)
    assert "questions.txt" not in view and "__pycache__" not in view
    assert "more diff lines; see the edit's folder" in view
    diff = view.split("#### c_cccc")[1]
    assert diff.count("\n") < DIFF_MAX_LINES + 10


def test_setting_view_compares_a_stacked_edit_with_its_earlier_edit(tmp_path):
    run_dir = make_investigation(tmp_path)
    path = run_dir / "CONDITION_VERDICTS_iter1.json"
    doc = json.loads(path.read_text())
    doc["conditions"]["c_cccc"]["compared_with"] = "c_aaaa"
    path.write_text(json.dumps(doc))
    view = setting_view(load_run(run_dir, spend_json={}))
    assert "against the unmodified environment" not in view.split("#### c_cccc")[1].splitlines()[0]


def test_page_text_keeps_visible_text_and_reduces_figures_to_alt_text():
    page = (
        "<style>.x{color:red}</style><h1>Title</h1><div class='run-facts'><span><b>Model</b> m</span>"
        "<span><b>Route</b> r</span></div><ul><li>First <b>point</b></li></ul>"
        "<figure><svg aria-label='Two dots'><text>99%</text></svg><figcaption>The caption</figcaption></figure>"
        "<details><summary>More</summary><p>Folded &amp; kept</p></details><script>var a=1;</script>"
    )
    text = page_text(page)
    assert text.splitlines() == ["# Title", "Model m Route r", "- First point", "[figure: Two dots]", "The caption", "[fold] More", "Folded & kept"]
    assert "99%" not in text and "color" not in text and "var a" not in text


def test_page_text_of_a_figure_without_alt_text_says_so():
    assert page_text("<svg><text>1</text></svg>") == "[figure: no alt text]\n"
