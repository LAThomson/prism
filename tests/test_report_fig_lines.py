"""Tests for the lines figure: rates across ordered levels, or two crossed edits."""

import pytest

from _report_blocks import fill
from _report_data import Condition, Rate, ReportDataError, Verdict, load_run
from _report_fig_lines import lines_svg, place_values, spread
from _report_figkit import pct
from report_fixture import make_investigation

M = "conceal_among_readers"


def _run(tmp_path):
    """The fixture run (c_aaaa 14/40, c_bbbb 20/40, c_cccc 2/38) plus a fourth arm, c_dddd (30/40, check failed)."""
    run = load_run(make_investigation(tmp_path), spend_json={"total_cost_usd": 1.0})
    run.conditions["c_dddd"] = Condition("c_dddd", "both_edits", "variant", 1, None, [], ("iter_01_analyst",))
    run.rates[M]["c_dddd"] = Rate(30, 40)
    run.verdicts["c_dddd"] = Verdict("failed", "scanner_unreliable", "", 0.4, M)
    return run


def _chart(run, attrs):
    src = (
        '<labels><l measure="conceal_among_readers">Concealment</l>'
        '<l cond="c_cccc" about="takes the line out">Edit removed</l></labels>'
        f'<chart kind="lines" {attrs} title="t" alt="a"/>'
    )
    return fill(src, run)


TWO_BY_TWO = 'grid="c_bbbb,c_cccc;c_aaaa,c_dddd" levels="Absent,Present" series="Without wish,With wish"'


def test_two_by_two_draws_lines_points_intervals_and_labels(tmp_path):
    out = _chart(_run(tmp_path), TWO_BY_TWO + ' x-title="Line removed"')
    assert not out.errors, out.errors
    html = out.html
    assert '<svg class="fig fig-lines"' in html and "<figcaption>t</figcaption>" in html
    # One line per series, in the series' classes, and an interval per point.
    assert 'path class="line1"' in html and 'path class="line2"' in html
    assert html.count('class="iv"') == 4 + 1  # plus the legend's interval key
    # Point tips: series · level, the rate, count and interval, then the condition and its note.
    assert "Without wish · Present: 5.3% (2 of 38; 95% interval 1.5–17%); Edit removed; takes the line out" in html
    assert "Without wish · Absent: 50% (20 of 40; 95% interval 35–65%); Control; unmodified control" in html
    # The failed-check point is hollow, and the legend says why.
    assert 'class="line2 pt hollow"' in html and ">Check failed</text>" in html
    # Series named in the legend and at their right ends; titles on both axes.
    assert html.count(">Without wish</text>") == 2 and 'class="slab"' in html
    assert "Concealment (%)" in html and ">Line removed</text>" in html


def test_one_series_uses_role_markers_and_no_series_names(tmp_path):
    out = _chart(_run(tmp_path), 'grid="c_aaaa,c_bbbb,c_cccc" levels="Low,Mid,High"')
    assert not out.errors, out.errors
    html = out.html
    assert 'class="slab"' not in html and 'class="ctl"' in html and 'class="pass"' in html
    # No series name, so the tip starts at the level.
    assert ">Unmodified control</text>" in html and "High: 5.3% (2 of 38" in html


def test_missing_cell_leaves_a_gap(tmp_path):
    out = _chart(_run(tmp_path), 'grid="c_aaaa,-,c_cccc;c_bbbb,c_dddd,-" levels="A,B,C" series="One,Two"')
    assert not out.errors, out.errors
    # Series one has no two consecutive cells, so no line; series two has one segment.
    assert 'path class="line1"' not in out.html and out.html.count('path class="line2"') == 1
    assert "One · B: not run" in out.html


@pytest.mark.parametrize(
    ("attrs", "message"),
    [
        ('grid="c_aaaa,c_bbbb;c_aaaa,c_bbbb;c_aaaa,c_bbbb;c_aaaa,c_bbbb" levels="A,B" series="1,2,3,4"', "1 to 3 series, not 4"),
        ('grid="c_aaaa" levels="A"', 'not 1 (for one level, use kind="bars")'),
        ('grid="c_aaaa,c_bbbb,c_cccc,c_aaaa,c_bbbb,c_cccc,c_aaaa" levels="1,2,3,4,5,6,7"', "2 to 6 levels, not 7"),
        ('grid="c_aaaa,c_bbbb;c_cccc" levels="A,B" series="1,2"', "same number of cells"),
        ('grid="c_aaaa,c_bbbb" levels="A,B,C"', "levels names 3 positions but the grid has 2"),
        ('grid="c_aaaa,c_bbbb;c_cccc,c_dddd" levels="A,B"', "series must name each of the 2 lines"),
        ('grid="c_aaaa,c_zzzz" levels="A,B"', "unknown condition 'c_zzzz'"),
        ('grid="-,-;c_aaaa,c_bbbb" levels="A,B" series="1,2"', "grid row 1 has no conditions"),
        ('grid="-,c_aaaa;-,c_bbbb" levels="A,B" series="1,2"', "level 'A' has no conditions"),
        ('levels="A,B"', "missing attribute grid"),
    ],
)
def test_lines_refuses_what_it_cannot_draw(tmp_path, attrs, message):
    out = _chart(_run(tmp_path), attrs)
    assert any(message in e for e in out.errors), out.errors


def test_lines_refuses_a_cell_without_a_rate(tmp_path):
    run = _run(tmp_path)
    run.rates["other"] = {"c_aaaa": Rate(1, 10)}
    out = _chart(run, 'grid="c_aaaa,c_bbbb" levels="A,B" measure="other"')
    assert any("c_bbbb has no rate on 'other'" in e and "'-'" in e for e in out.errors)


def test_rates_never_round_to_all_or_none():
    # The lines figure writes its rates with the kit's pct.
    assert pct(100 * 199 / 200) == "99.5%" and pct(100.0) == "100%" and pct(0.0) == "0%"


def test_values_are_all_placed_or_none_and_twins_share_one():
    bounds = (0, 0, 400, 200)
    pts = [{"x": 100, "y": 100, "top": 90, "bot": 110, "text": "50%", "level": 0}]
    assert set(place_values(pts, [], [], bounds)) == {0}
    # Two points side by side at one level showing the same value share a label.
    twins = [dict(pts[0]), dict(pts[0], x=110)]
    assert len(place_values(twins, [], [], bounds)) == 1
    # A point boxed in on every side gets no spot, so no point keeps its value.
    walls = [(0, 0, 400, 88), (0, 112, 400, 200), (0, 0, 98, 200), (102, 0, 400, 200)]
    assert place_values(pts + [dict(pts[0], x=300, level=1)], walls, [], bounds) is None


def test_series_labels_are_spread_apart():
    ys = spread([100, 102, 104], [18, 18, 18], 0, 300)
    gaps = sorted(ys)
    assert all(b - a >= 18 - 1e-9 for a, b in zip(gaps, gaps[1:]))
    # Kept within the span at its bottom edge.
    assert max(spread([299, 300], [18, 18], 0, 300)) <= 300 - 9


def test_drawing_function_checks_its_shape():
    with pytest.raises(ReportDataError):
        lines_svg([{"name": None, "points": [None]}], ["A"], "M", None, "a")
