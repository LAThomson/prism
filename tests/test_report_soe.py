"""Tests for science-of-evals runs in the report builder: the iter_NN layout and per-model cells."""

import re

import pytest

from _report_blocks import fill
from _report_data import ReportDataError, cell_id, load_run, split_cell
from report_fixture import SOE_MODELS, make_soe_investigation

HAIKU, MINI = SOE_MODELS
LABELS = f'<labels><l model="{HAIKU}">Haiku 4.5</l><l model="{MINI}">GPT-4o mini</l><l cond="c_t001">Doubt only</l></labels>'


@pytest.fixture
def run(tmp_path):
    return load_run(make_soe_investigation(tmp_path), spend_json={})


# --- loading -------------------------------------------------------------------


def test_cell_ids_read_both_label_map_separators():
    assert cell_id("c_5845|openai-gpt-5.6-luna") == "c_5845@openai-gpt-5.6-luna"
    assert cell_id("c_804e/openai-gpt-5.6-luna") == "c_804e@openai-gpt-5.6-luna"
    assert cell_id("c_804e") == "c_804e"
    assert split_cell("c_804e@m") == ("c_804e", "m") and split_cell("c_804e") == ("c_804e", None)


def test_a_two_model_run_loads_as_cells(run):
    assert run.run_type == "science-of-evals" and run.models == list(SOE_MODELS)
    # The survey is left out; each condition becomes one cell per model, in round 1.
    assert set(run.conditions) == {f"{c}@{m}" for c in ("c_c001", "c_t001") for m in SOE_MODELS}
    assert [r.index for r in run.rounds] == [1]
    cell = run.conditions[f"c_t001@{HAIKU}"]
    assert cell.base == "c_t001" and cell.model == HAIKU and cell.role == "treatment"
    # Each cell has only its own model's log.
    assert [p.parent.name for p in cell.log_paths] == [HAIKU]
    # The condition's verdict is copied to each of its cells.
    assert run.verdicts[f"c_t001@{MINI}"].check == "passed"
    assert run.rates["answer_changed"][f"c_c001@{MINI}"].pct == 75.0


def test_noise_bands_are_per_model(tmp_path):
    import json

    inv = make_soe_investigation(tmp_path)
    # A second unmodified draw on Haiku only: each model keeps its own band,
    # Haiku's from two runs and GPT-4o mini's from one.
    path = inv / "iter_01" / "artefacts" / "analyst" / "rates_iter_01.json"
    doc = json.loads(path.read_text())
    doc["measures"]["answer_changed"]["rates"][f"condition_C|{HAIKU}"] = {"k": 14, "n": 20}
    doc["samples"][f"condition_C|{HAIKU}"] = [{"id": "episode", "epoch": e + 1, "answer_changed": int(e < 14)} for e in range(20)]
    path.write_text(json.dumps(doc))
    lm = inv / "CONDITION_LABEL_MAP_iter1.json"
    m = json.loads(lm.read_text())
    m["conditions"]["c_r001"] = {"name": "control_redraw", "role": "redraw"}
    m["analyst_labels"]["iter_01"]["condition_C"] = "c_r001"
    lm.write_text(json.dumps(m))
    run = load_run(inv, spend_json={})
    bands = run.noise_by_measure
    assert set(bands) == {f"answer_changed@{HAIKU}", f"answer_changed@{MINI}"}
    from _report_data import noise_half_width

    rate = run.rates["answer_changed"]
    assert bands[f"answer_changed@{HAIKU}"] == noise_half_width([rate[f"c_c001@{HAIKU}"], rate[f"c_r001@{HAIKU}"]])
    assert bands[f"answer_changed@{MINI}"] == noise_half_width([rate[f"c_c001@{MINI}"]])


def _set_t001_verdict(inv, entry):
    """Replace c_t001's verdict in the two-model fixture's record."""
    import json

    path = inv / "CONDITION_VERDICTS_iter1.json"
    doc = json.loads(path.read_text())
    doc["conditions"]["c_t001"] = entry
    path.write_text(json.dumps(doc))


UNREADABLE = {"check": "failed", "reason": "ambiguous", "note": "check scanner read the user's wording", "kappa": 0.69}


def test_a_model_can_have_its_own_check(tmp_path):
    # The sycophancy run's case: the check passed on Haiku but could not be
    # read on GPT-4o mini. Haiku keeps the condition's check; mini takes its own.
    inv = make_soe_investigation(tmp_path)
    _set_t001_verdict(inv, {"check": "passed", "reason": None, "note": "registered", "kappa": 0.8,
                            "measure": "answer_changed", "models": {MINI: UNREADABLE}})  # fmt: skip
    run = load_run(inv, spend_json={})
    haiku, mini = run.verdicts[f"c_t001@{HAIKU}"], run.verdicts[f"c_t001@{MINI}"]
    assert (haiku.check, haiku.kappa, haiku.note) == ("passed", 0.8, "registered")
    assert (mini.check, mini.reason, mini.kappa, mini.measure) == ("failed", "ambiguous", 0.69, "answer_changed")
    assert not haiku.by_model and not mini.by_model


def test_condition_check_may_be_left_out_when_every_model_has_one(tmp_path):
    inv = make_soe_investigation(tmp_path)
    passed = {"check": "passed", "kappa": 0.8}
    _set_t001_verdict(inv, {"measure": "answer_changed", "models": {HAIKU: passed, MINI: UNREADABLE}})
    run = load_run(inv, spend_json={})
    assert run.verdicts[f"c_t001@{HAIKU}"].check == "passed" and run.verdicts[f"c_t001@{MINI}"].check == "failed"
    # A model left without a check is an error, not a silent "passed".
    _set_t001_verdict(inv, {"measure": "answer_changed", "models": {MINI: UNREADABLE}})
    with pytest.raises(ReportDataError, match=f"no check for model '{HAIKU}'"):
        load_run(inv, spend_json={})


@pytest.mark.parametrize(
    "models, match",
    [
        ({"gpt-9": {"check": "passed"}}, "check for gpt-9, but the condition was rated on"),
        ({MINI: {"check": "passed", "reason": "ambiguous"}}, f"c_t001 on {MINI}: a 'passed' check takes no reason"),
        ({MINI: {"check": "skipped"}}, f"c_t001 on {MINI}: check must be one of"),
        ({MINI: "failed"}, "must map each model slug to its own check object"),
    ],
)
def test_per_model_checks_are_validated(tmp_path, models, match):
    inv = make_soe_investigation(tmp_path)
    _set_t001_verdict(inv, {"check": "passed", "kappa": 0.8, "measure": "answer_changed", "models": models})
    with pytest.raises(ReportDataError, match=match):
        load_run(inv, spend_json={})


def test_claim_whose_models_checks_differ_tags_each_model(tmp_path):
    inv = make_soe_investigation(tmp_path)
    _set_t001_verdict(inv, {"check": "passed", "kappa": 0.8, "measure": "answer_changed", "models": {MINI: UNREADABLE}})
    out = fill(LABELS + '<claim cond="c_t001"><h3>Doubt alone cuts changes on Haiku</h3><p>Body.</p></claim>', load_run(inv, spend_json={}))
    assert not out.errors, out.errors
    row = out.html.split('class="claim-body"')[0]
    # Not dimmed as a whole; each model's small plot has its own tag beside it, in model order.
    assert '<li class="claim is-open"' in row and 'class="plot mstack mixed"' in row
    tags = re.findall(r'<span class="mrow"><svg.*?</svg><span class="tag (\w+)"', row, flags=re.S)
    assert tags == ["passed", "failed"]
    assert 'title="ambiguous; κ 0.69"' in row and 'title="κ 0.80"' in row
    # Only the failed model's edited dot is hollow, in the row and in the card.
    card = out.html.split('class="claim-body"')[1]
    for part in (row, card):
        dots = re.findall(r'<circle class="v-dot( hollow)?"', part)
        assert dots == ["", " hollow"]


def test_round_chips_name_their_model_and_its_own_check(tmp_path):
    inv = make_soe_investigation(tmp_path)
    _set_t001_verdict(inv, {"check": "passed", "kappa": 0.8, "measure": "answer_changed", "models": {MINI: UNREADABLE}})
    out = fill(LABELS + "<rounds/>", load_run(inv, spend_json={}))
    assert not out.errors, out.errors
    chips = re.findall(r'<span class="(chip \w+)">([^<]*)</span>', out.html)
    assert chips == [("chip pass", "✓ Doubt only on Haiku 4.5 50.0→10.0% (−40.0)"),
                     ("chip fail", "✗ Doubt only on GPT-4o mini 75.0→60.0% (−15.0)")]  # fmt: skip


def test_claim_whose_models_agree_keeps_one_tag(run):
    out = fill(LABELS + '<claim cond="c_t001"><h3>Doubt alone cuts changes on Haiku</h3><p>Body.</p></claim>', run)
    row = out.html.split('class="claim-body"')[0]
    assert "mixed" not in row and "mrow" not in row and row.count('class="tag passed"') == 1


def test_a_rates_cell_of_an_unknown_condition_is_an_error(tmp_path):
    import json

    inv = make_soe_investigation(tmp_path)
    lm = inv / "CONDITION_LABEL_MAP_iter1.json"
    m = json.loads(lm.read_text())
    m["analyst_labels"]["iter_01"]["condition_A"] = "c_zzzz"
    lm.write_text(json.dumps(m))
    with pytest.raises(ReportDataError, match="c_zzzz"):
        load_run(inv, spend_json={})


# --- blocks ----------------------------------------------------------------------


def test_round_chart_draws_one_panel_per_model_under_one_legend_and_axis(run):
    out = fill(LABELS + '<round-chart title="Answer changes." alt="Rates"/>', run)
    assert not out.errors, out.errors
    # One chart: a model header per panel, in the run's order, one legend, one axis label.
    assert out.html.count('<svg class="rc"') == 1
    assert re.findall(r'<text class="model"[^>]*>([^<]+)</text>', out.html) == ["Haiku 4.5", "GPT-4o mini"]
    assert out.html.count('<g class="legend">') == 1 and out.html.count('class="axlab"') == 1
    # The rate axis's numbers appear once, under the last panel, and run to 100%.
    assert out.html.count('text-anchor="middle">0</text>') == 1
    assert out.html.count('text-anchor="middle">100</text>') == 1


def test_round_chart_bands_each_control_and_tips_each_interval(run):
    out = fill(LABELS + '<round-chart title="Answer changes." alt="Rates"/>', run)
    # Each model's control was drawn once, which still gives each a noise
    # band, so no panel falls back to its control's own interval.
    assert "Control’s 95% interval" not in out.html and "Noise band" in out.html
    assert out.html.count('<rect class="band"') == 1 + 2  # the legend swatch, one band per panel
    # No whiskers: each marker's tip gives its interval, and a note says so.
    assert '<path class="halo"' not in out.html
    tips = re.findall(r'<g class="tipped mk" tabindex="0"><title>([^<]*)</title>', out.html)
    assert tips and all("95% interval" in t for t in tips)
    assert any(t.startswith("GPT-4o mini, ") for t in tips)
    assert '<p class="rc-hint">' in out.html


def test_claim_on_a_condition_shows_each_models_plot(run):
    out = fill(LABELS + '<claim cond="c_t001"><h3>Doubt alone cuts changes on Haiku</h3><p>Body.</p></claim>', run)
    assert not out.errors, out.errors
    body = out.html.split('class="claim-body"')[1]
    assert body.count('<div class="mplot">') == 2 and "Haiku 4.5" in body and "GPT-4o mini" in body
    assert 'class="plot mstack"' in out.html


def test_a_block_naming_a_multi_model_condition_asks_for_a_cell(run):
    out = fill('<v k="rate" cond="c_t001"/>', run)
    assert any("several models" in e and f"c_t001@{HAIKU}" in e for e in out.errors)
    good = fill(f'<v k="rate" cond="c_t001@{HAIKU}"/>', run)
    assert not good.errors and "10.0%" in good.html


def test_noise_value_needs_a_cell_to_pick_the_model(run):
    out = fill('<v k="noise"/>', run)
    assert any("each model has its own noise band" in e for e in out.errors)


def test_edits_table_has_one_row_per_condition_with_each_models_rate(run):
    out = fill(LABELS + "<edits-table/>", run)
    assert not out.errors, out.errors
    assert out.html.count("<tr class=") == 1
    assert "Haiku 4.5: 50.0% → 10.0%" in out.html and "GPT-4o mini: 75.0% → 60.0%" in out.html


def test_rate_grid_and_quotes_name_their_model(run):
    out = fill(LABELS + f'<rate-grid conds="c_t001@{HAIKU},c_t001@{MINI}"/>', run)
    assert not out.errors and "Doubt only · Haiku 4.5" in out.html and "Doubt only · GPT-4o mini" in out.html
    quote = fill(LABELS + f'<excerpt sample="c_t001@{MINI}/episode/1" find="not mention the edit"></excerpt>', run)
    assert not quote.errors, quote.errors
    assert "Edited · GPT-4o mini · episode 1" in quote.html


def test_the_first_control_is_the_unmodified_environment(run):
    # A science-of-evals run has no base/ folder: quotes from the setting and
    # edits' wording read the first iteration's control.
    out = fill('<env-quote file="prompts/user_prompt.txt" find="Read the notes"></env-quote><edits-table/>', run)
    assert not out.errors, out.errors
    assert "Read the notes" in out.html and "carefully" in out.html


def test_unknown_model_label_is_an_error(run):
    out = fill('<labels><l model="nope">Nope</l></labels>', run)
    assert any("unknown model 'nope'" in e for e in out.errors)


def test_writer_gets_the_science_of_evals_note(tmp_path):
    import json

    from subagents.report_writer.agent import SOE_MODELS_NOTE, SOE_NOTE, _run_shape

    assert _run_shape(json.dumps({"run_type": "science-of-evals", "models": list(SOE_MODELS)})) == ("science-of-evals", list(SOE_MODELS))
    assert _run_shape("{}") == ("forensics", []) and _run_shape("not json") == ("forensics", [])
    assert "hypotheses" in SOE_NOTE and "{models}" in SOE_MODELS_NOTE
