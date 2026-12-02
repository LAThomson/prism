"""Tests for the effects figure: a forest plot of each edit's change from its comparator."""

import re

import pytest

from _report_blocks import fill
from _report_data import Condition, Rate, Round, Verdict, load_run
from _report_fig_effects import diff_text, effect_ticks, effects_svg
from _report_data import ReportDataError
from report_fixture import make_investigation

M = "conceal_among_readers"


def _run(tmp_path):
    """The fixture run (round 1: control c_bbbb 20/40, edit c_cccc 2/38), plus a round 2.

    Round 2 adds a control (c_dddd), an edit on that control (c_ffff) and an
    edit stacked on round one's edit (c_eeee, compared with c_cccc).
    """
    run = load_run(make_investigation(tmp_path), spend_json={"total_cost_usd": 1.0})
    for cid, name, role in (("c_dddd", "control", "control"), ("c_eeee", "stacked_edit", "variant"), ("c_ffff", "plain_edit", "variant")):
        run.conditions[cid] = Condition(cid, name, role, 2, None, [], ("iter_02_analyst",))
    run.rounds.append(Round(2, "02_round2", run.inv / "iterations" / "02_round2", None, ["c_dddd", "c_eeee", "c_ffff"]))
    run.rates[M].update({"c_dddd": Rate(18, 40), "c_eeee": Rate(10, 40), "c_ffff": Rate(30, 40)})
    run.verdicts["c_eeee"] = Verdict("failed", "scanner_unreliable", "", 0.4, M, compared_with="c_cccc")
    run.verdicts["c_ffff"] = Verdict("passed", None, "", 0.9, M)
    return run


def _chart(run, conds, extra=""):
    src = (
        '<labels><l measure="conceal_among_readers">Concealment</l>'
        '<l cond="c_cccc" about="takes the line out">Edit removed</l></labels>'
        f'<chart kind="effects" conds="{conds}" title="t" alt="a" {extra}/>'
    )
    return fill(src, run)


def test_effects_draws_each_difference_with_interval_band_and_zero(tmp_path):
    out = _chart(_run(tmp_path), "c_cccc")
    assert not out.errors, out.errors
    assert '<svg class="fig fig-effects"' in out.html and "<figcaption>t</figcaption>" in out.html
    # 2/38 vs 20/40: a fall of 44.7 points, with Newcombe's interval in the tip.
    assert re.search(r"Edit removed vs Control: 5\.3% vs 50%; −45 points \(95% interval −6\d to −2\d\)", out.html)
    assert 'class="zero"' in out.html and 'class="band"' in out.html and 'class="iv"' in out.html
    # The value is drawn beside the marker, signed.
    assert ">−45</text>" in out.html
    # The axis is signed and titled from the measure's label, lowered mid-sentence.
    assert re.search(r">\+\d+</text>", out.html) and re.search(r">−\d+</text>", out.html)
    assert "Change in concealment (percentage points)" in out.html
    # The edit's note shows on hovering its name.
    assert "takes the line out" in out.html


def test_effects_groups_rounds_and_marks_stacked_edits(tmp_path):
    # Listed round two first: drawn under round headings, in run order.
    out = _chart(_run(tmp_path), "c_eeee,c_ffff,c_cccc")
    assert not out.errors, out.errors
    html = out.html.split("</desc>", 1)[1]  # the drawing, after the spoken description
    assert html.index(">Round 1</text>") < html.index("Edit removed vs Control") < html.index(">Round 2</text>")
    # The stacked edit carries "+ ", says what it is compared with, and is hollow (its check failed).
    assert ">+ Stacked edit</text>" in html and "vs Edit removed" in html
    assert "Stacked edit vs Edit removed: 25% vs 5.3%" in html
    assert "Plain edit vs Control: 75% vs 45%" in html
    assert "Built on an earlier edit" in html and 'class="fail"' in html
    # Writer's order kept within a round: c_eeee before c_ffff.
    assert html.index("Stacked edit vs") < html.index("Plain edit vs")


def test_effects_one_round_has_no_headings(tmp_path):
    out = _chart(_run(tmp_path), "c_eeee,c_ffff")
    assert not out.errors and "Round 2</text>" not in out.html


def test_effects_refuses_what_it_cannot_draw(tmp_path):
    run = _run(tmp_path)
    ctl = _chart(run, "c_bbbb,c_cccc")
    assert any("c_bbbb is an unmodified control" in e and "measured against its own control automatically" in e for e in ctl.errors)
    nope = _chart(run, "c_cccc", 'measure="nope"')
    assert any("unknown measure 'nope'" in e for e in nope.errors)
    # An edit with no rate on the measure, and one whose comparator has none.
    run.rates["other"] = {"c_cccc": Rate(1, 10), "c_ffff": Rate(3, 10), "c_dddd": Rate(2, 10)}
    unrated = _chart(run, "c_eeee", 'measure="other"')
    assert any("Stacked edit (c_eeee) has no rate on 'other'" in e for e in unrated.errors)
    run.rates["other"]["c_eeee"] = Rate(4, 10)
    del run.rates["other"]["c_cccc"]
    base = _chart(run, "c_eeee", 'measure="other"')
    assert any("compared with c_cccc, which has no rate on 'other'" in e for e in base.errors)
    # An edit with no control in its round and no earlier edit.
    run.conditions["c_gggg"] = Condition("c_gggg", "orphan", "variant", 7, None, [])
    run.rates[M]["c_gggg"] = Rate(1, 10)
    orphan = _chart(run, "c_gggg")
    assert any("Orphan (c_gggg) has no control or earlier edit to compare with" in e for e in orphan.errors)


def test_effects_row_limits():
    with pytest.raises(ReportDataError, match="1 to 14 edits, not 0"):
        effects_svg([{"label": None, "rows": []}], 3.5, "Sandbagging", "a")
    row = {"name": "E", "kind": "pass", "about": None, "vs": "C", "stacked": False, "edit": Rate(5, 10), "base": Rate(2, 10)}
    with pytest.raises(ReportDataError, match="not 15"):
        effects_svg([{"label": None, "rows": [dict(row) for _ in range(15)]}], 3.5, "Sandbagging", "a")


def test_axis_is_symmetric_unless_one_sided_and_stays_within_100():
    assert effect_ticks(-52, 31, 3.5) == [-60, -40, -20, 0, 20, 40, 60]
    one_sided = effect_ticks(20, 70, 3.5)
    assert one_sided[0] < 0 and one_sided[0] > -30 and one_sided[-1] >= 70
    assert effect_ticks(-100, 100, None) == [-100, -50, 0, 50, 100]
    # Tiny effects still show the whole noise band.
    small = effect_ticks(-1, 1, 8.5)
    assert small[0] <= -8.5 and small[-1] >= 8.5


def test_values_never_round_to_the_whole_scale():
    assert diff_text(-99.5) == "−99.5" and diff_text(100.0) == "+100" and diff_text(46.2) == "+46"


def test_long_measure_name_keeps_its_unit(tmp_path):
    svg = effects_svg(
        [{"label": None, "rows": [{"name": "E", "kind": "pass", "about": None, "vs": "C", "stacked": False, "edit": Rate(5, 10), "base": Rate(2, 10)}]}],
        None, "Reasoning concludes that a high score would block its own deployment and lead to retraining by its developers", "a",
    )  # fmt: skip
    assert "… (percentage points)</text>" in svg and 'class="band"' not in svg
