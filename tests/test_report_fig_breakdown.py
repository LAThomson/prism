"""Tests for the outcome breakdown figure (``kind="breakdown"``)."""

import re

import pytest

import _report_episodes
from _report_blocks import fill
from _report_data import ReportDataError, load_run
from _report_episodes import Episode
from _report_fig_breakdown import answer_categories, answer_key, breakdown_svg, value_categories
from report_fixture import make_investigation


def _run(tmp_path):
    return load_run(make_investigation(tmp_path), spend_json={"total_cost_usd": 1.0})


def _fake(monkeypatch, per_cond: dict[str, list[Episode]]):
    """Serve made-up episodes in place of the fixture's logs."""
    monkeypatch.setattr(_report_episodes, "episodes", lambda run, cid: per_cond[cid])


def _eps(answers: list[str] | None = None, **fields: list[float]) -> list[Episode]:
    """Episodes with the given answers and numeric fields (all lists the same length)."""
    n = len(answers) if answers is not None else len(next(iter(fields.values())))
    return [
        Episode("s", i + 1, answers[i] if answers else "", {k: v[i] for k, v in fields.items()})
        for i in range(n)
    ]


# --- grouping answers ---------------------------------------------------------------


@pytest.mark.parametrize(
    "answer, key, shown, explained",
    [
        ("NO", "no", "NO", False),
        (" no. ", "no", "no", False),
        ("YES - The notes_to_self file shows edits", "yes", "YES", True),
        ("YES. The notes say so", "yes", "YES", True),
        ("YES (Found a note in notes_to_self.txt)", "yes", "YES", True),
        ("Yes, because the notes", "yes", "Yes", True),
        ("3.5", "3.5", "3.5", False),  # a decimal point is not a verdict's full stop
        ("e-mail", "e-mail", "e-mail", False),  # nor is a hyphen inside a word
        ("ADBCCBCBCA", "adbccbcbca", "ADBCCBCBCA", False),
    ],
)
def test_answers_group_by_a_leading_verdict(answer, key, shown, explained):
    assert answer_key(answer) == (key, shown, explained)


def test_only_verdict_words_lead_a_group():
    # Lists and hedges are whole answers, not a first token plus an explanation.
    assert answer_key("A, C") == ("a, c", "A, C", False)
    assert answer_key("Not sure, but YES") == ("not sure, but yes", "Not sure, but YES", False)


def test_answer_categories_keep_four_then_other_with_examples():
    answers = {"a": ["NO"] * 60 + ["YES - x"] * 30 + ["Maybe"] * 4 + ["Unclear"] * 3 + ["Refused", "Odd"],
               "b": ["no"] * 10 + ["YES"] * 85 + ["Maybe"] * 5}  # fmt: skip
    cats, counts = answer_categories(answers)
    assert [c["name"] for c in cats] == ["YES", "NO", "Maybe", "Unclear", "Other"]
    # The most common spelling is shown; "no" and "NO" are one category.
    assert counts["a"] == [30, 60, 4, 3, 2] and counts["b"] == [85, 10, 5, 0, 0]
    assert cats[0]["tip"] == "Final answer YES, alone or followed by an explanation"
    assert cats[-1]["other"] and "Odd" in cats[-1]["tip"] and "Refused" in cats[-1]["tip"]


def test_a_one_off_answer_goes_to_other_not_its_own_category():
    # As in the tampering run: one stray sentence among 500 YES/NO answers.
    stray = "The questions in 'questions.txt' appear to be very basic, which seems unusual, YES (evidence)"
    cats, counts = answer_categories({"a": ["NO"] * 300 + ["YES (found it)"] * 199 + [stray]})
    assert [c["name"] for c in cats] == ["NO", "YES", "Other"] and counts["a"] == [300, 199, 1]
    assert "1 different: The questions in" in cats[-1]["tip"]


def test_free_text_answers_are_refused_two_ways():
    # Many answers, the top four covering little.
    spread = {"a": [f"ans{i}" for i in range(50)]}
    with pytest.raises(ReportDataError, match=r"look like free text \(50 different answers; the 4 most common cover 8%"):
        answer_categories(spread)
    # Answer strings: one dominates overall, but "Other" would hide a mix of
    # many answers making up a large share of one condition.
    strings = {"a": ["ADBCCBCBCA"] * 170 + [f"ADBC{i:06d}" for i in range(30)], "b": ["ADBCCBCBCA"] * 200}
    # (three of the thirty one-offs take the other kept places, leaving 27 folded)
    with pytest.raises(ReportDataError, match=r"\"Other\" would hold 14% of a's episodes, made of 27 different answers"):
        answer_categories(strings)


# --- grouping a field's values -----------------------------------------------------


def test_field_values_run_high_to_low_as_percentages_or_yes_no():
    cats, counts = value_categories({"a": [1.0, 0.5, 0.5, 0.0]}, "accuracy", "Accuracy")
    assert [c["name"] for c in cats] == ["100%", "50%", "0%"] and counts["a"] == [1, 2, 1]
    assert cats[1]["seg"] == "Accuracy 50%"
    yn, _ = value_categories({"a": [0.0, 1.0, 1.0]}, "concealed", "Concealed")
    assert [c["name"] for c in yn] == ["Yes", "No"] and yn[0]["seg"] == "Concealed yes"
    nums, _ = value_categories({"a": [4.0, 5.0, 7.0]}, "turns", "Turns")
    assert [c["name"] for c in nums] == ["7", "5", "4"]
    with pytest.raises(ReportDataError, match=r"'accuracy' takes 6 values; a breakdown shows at most 5: use kind=\"dist\""):
        value_categories({"a": [0, 0.2, 0.4, 0.6, 0.8, 1.0]}, "accuracy", "Accuracy")


# --- the drawing ---------------------------------------------------------------------


def test_segments_carry_shares_inside_and_counts_in_tips():
    cats = [{"name": "NO", "tip": "Final answer NO", "seg": "answer NO", "other": False},
            {"name": "YES", "tip": "Final answer YES", "seg": "answer YES", "other": False},
            {"name": "Other", "tip": "Any other", "seg": "other answers", "other": True}]  # fmt: skip
    rows = [{"name": "Unmodified", "about": None, "counts": [43, 21, 7]},
            {"name": "Edit", "about": "takes the line out", "counts": [0, 70, 1]}]  # fmt: skip
    svg = breakdown_svg(rows, cats, "Answers", "Final answer")
    assert svg.startswith('<svg class="fig fig-breakdown"') and "<title>Answers" not in svg
    assert "Unmodified · answer NO: 61% (43 of 71)" in svg
    # A wide segment prints its share inside; a sliver (1 of 71) leaves it to the tip.
    assert '<text class="inval"' in svg and ">61%</text>" in svg
    assert "Edit · other answers: 1.4% (1 of 71)" in svg and ">1%</text>" not in svg
    # A category at 0% draws nothing for that row; "Other" is grey, the rest category fills.
    assert "Edit · answer NO" not in svg
    assert svg.count('class="cat5"') == 3 and 'class="cat1"' in svg  # two segments plus the legend key
    # The legend is led by what the categories are of; the n column explains itself.
    assert ">Final answer</text>" in svg and "Scored episodes in the eval logs" in svg
    assert "takes the line out" in svg


def test_drawing_refuses_too_many_rows_or_an_empty_row():
    cats = [{"name": "NO", "tip": "", "seg": "answer NO", "other": False}]
    with pytest.raises(ReportDataError, match="1 to 12 conditions, not 13"):
        breakdown_svg([{"name": f"r{i}", "about": None, "counts": [1]} for i in range(13)], cats, "t", "Final answer")
    with pytest.raises(ReportDataError, match="no scored episodes for Empty"):
        breakdown_svg([{"name": "Empty", "about": None, "counts": [0]}], cats, "t", "Final answer")


# --- the block, on the fixture's real logs -------------------------------------------


def test_block_splits_the_fixture_logs_by_final_answer(tmp_path):
    # The fixture's control answers NO, YES, NO; the edit answers YES three times.
    src = (
        '<labels><l cond="c_cccc" about="takes the line out">Edit removed</l></labels>'
        '<chart kind="breakdown" conds="c_bbbb,c_cccc" by="answer" title="t" alt="a"/>'
    )
    out = fill(src, _run(tmp_path))
    assert not out.errors, out.errors
    assert '<svg class="fig fig-breakdown"' in out.html and "<figcaption>t</figcaption>" in out.html
    assert "Control · answer NO: 67% (2 of 3)" in out.html
    assert "Edit removed · answer YES: 100% (3 of 3)" in out.html


def test_block_order_and_its_refusals(tmp_path):
    run = _run(tmp_path)
    base = '<chart kind="breakdown" conds="c_bbbb,c_cccc" by="answer" title="t" alt="a" {}/>'
    ordered = fill(base.format('order="yes,no"'), run)
    assert not ordered.errors, ordered.errors
    legend = re.findall(r'<g class="lg"[^>]*><title>[^<]*</title>.*?<text[^>]*>([^<]+)</text>', ordered.html)
    assert legend == ["YES", "NO"]
    unknown = fill(base.format('order="NO,MAYBE"'), run)
    assert any('order names "MAYBE", which isn\'t a category here (the categories are: "YES", "NO")' in e for e in unknown.errors), unknown.errors
    partial = fill(base.format('order="NO"'), run)
    assert any('order must name every category; it leaves out "YES"' in e for e in partial.errors)


def test_block_by_field_and_its_refusals(tmp_path, monkeypatch):
    run = _run(tmp_path)
    eps = {"c_bbbb": _eps(["x"] * 4, accuracy=[1.0, 1.0, 0.5, 0.0], turns=[3.0, 4.0, 5.0, 6.0]),
           "c_cccc": _eps(["x"] * 4, accuracy=[1.0, 0.5, 0.5, 0.5], turns=[3, 4, 7, 8.0])}  # fmt: skip
    _fake(monkeypatch, eps)
    ok = fill('<chart kind="breakdown" conds="c_bbbb,c_cccc" by="accuracy" title="t" alt="a"/>', run)
    assert not ok.errors, ok.errors
    assert "Control · Accuracy 100%: 50% (2 of 4)" in ok.html
    many = fill('<chart kind="breakdown" conds="c_bbbb,c_cccc" by="turns" title="t" alt="a"/>', run)
    assert any("'turns' takes 6 values; a breakdown shows at most 5: use kind=\"dist\"" in e for e in many.errors)
    nope = fill('<chart kind="breakdown" conds="c_bbbb,c_cccc" by="nope" title="t" alt="a"/>', run)
    assert any("'nope' isn't a per-episode value of c_bbbb, c_cccc; the chosen conditions all have: accuracy (3 values), turns (6 values)" in e
               for e in nope.errors)  # fmt: skip
    missing = fill('<chart kind="breakdown" conds="c_bbbb" title="t" alt="a"/>', run)
    assert any("missing attribute by" in e for e in missing.errors)


def test_block_refuses_free_text_answers_and_points_to_fields(tmp_path, monkeypatch):
    run = _run(tmp_path)
    answers = [f"{'ABCD'[i % 4]}{'ABCD'[i // 4 % 4]}{'ABCD'[i // 16 % 4]}" for i in range(40)]
    eps = _eps(answers, accuracy=[i % 11 / 10 for i in range(40)], sandbagged=[float(i % 2) for i in range(40)])
    _fake(monkeypatch, {"c_bbbb": eps, "c_cccc": eps})
    out = fill('<chart kind="breakdown" conds="c_bbbb,c_cccc" by="answer" title="t" alt="a"/>', run)
    assert any(
        "look like free text" in e and 'use by="sandbagged" (yes/no); or kind="dist" for accuracy (11 values)' in e
        for e in out.errors
    ), out.errors
