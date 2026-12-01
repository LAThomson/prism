"""Tests for averages on the report pages: an eval's own score (a scores file) or any mean measure.

The forensics fixture's score: baseline 0.38, control 0.37, edit 0.45 (episode
SD 0.05 on the unmodified runs, so three decimals), bounded 0-1.
"""

import json
import re

import pytest

from _report_blocks import fill
from _report_data import Mean, Rate, load_run
from _report_figkit import RATE_FMT, MeasureFmt, mean_diff_ci, measure_fmt, value_diff
from report_fixture import SOE_MODELS, add_scores, make_investigation, make_soe_investigation

HAIKU, MINI = SOE_MODELS


def _run(tmp_path, **kw):
    inv = make_investigation(tmp_path)
    add_scores(inv, **kw)
    return load_run(inv, spend_json={"total_cost_usd": 1.0})


def _svgs(html: str) -> str:
    """The drawn figures of a filled page, where a stray "%" would be a bug."""
    return "".join(re.findall(r"<svg\b.*?</svg>", html, flags=re.S))


# --- the shared format -----------------------------------------------------------------


def test_precision_follows_the_pooled_episode_sd(tmp_path):
    fmt = measure_fmt(_run(tmp_path), "score")
    assert (fmt.kind, fmt.decimals, fmt.bounds) == ("mean", 3, (0.0, 1.0))
    assert fmt.num(0.45) == "0.450" and fmt.num(-0.0001) == "0.000" and fmt.num(-1.25) == "−1.250"
    assert fmt.diff(0.044) == "+0.044" and fmt.diff(-0.0441) == "−0.044" and fmt.diff(0.0001) == "0"
    assert MeasureFmt("mean", decimals=1).num(12.34) == "12.3"
    # A rate keeps the caller's own formatting.
    assert measure_fmt(_run(tmp_path / "b"), "conceal_among_readers") is RATE_FMT
    assert RATE_FMT.show(52.0) == "52%" and RATE_FMT.diff(-3.5) == "−3.5"


def test_axis_zooms_to_the_values_within_bounds():
    bounded = MeasureFmt("mean", bounds=(0.0, 1.0), decimals=3)
    # Scores of 0.34-0.45 zoom in rather than squash onto 0-1.
    lo, hi, ticks = bounded.axis([0.34, 0.41, 0.45])
    assert 0.25 <= lo <= 0.34 and 0.45 <= hi <= 0.55 and ticks[0] == lo and ticks[-1] == hi
    # Near the ceiling the axis stops at it; near the floor, likewise.
    lo, hi, ticks = bounded.axis([0.9, 0.99, 1.0])
    assert hi == 1.0 and ticks[-1] == 1.0 and lo < 0.9
    assert bounded.axis([0.0, 0.05])[0] == 0.0
    # Values past a bound (an interval end, a band edge) are clipped, not drawn past it.
    assert bounded.axis([0.95, 1.08])[1] == 1.0
    # A bound off the tick grid still ends the axis when no tick reaches the values.
    lo, hi, ticks = MeasureFmt("mean", bounds=(0.0, 7.0), decimals=1).axis([0.0, 6.9])
    assert (lo, hi) == (0.0, 7.0) and all(t <= 7.0 for t in ticks)
    # Bars from zero keep zero on a bounded axis too.
    assert bounded.axis([0.34, 0.45], zero=True)[0] == 0.0
    free = MeasureFmt("mean", decimals=1)
    lo, hi, ticks = free.axis([11.2, 12.8, 14.1])
    assert lo <= 11.2 and hi >= 14.1 and ticks[0] == lo and ticks[-1] == hi and len(ticks) >= 4
    assert free.tick(12.5) == "12.5" and free.tick(-2.0) == "−2"
    assert bounded.clip(1.2) == 1.0 and bounded.clip(-0.1) == 0.0 and free.clip(99.0) == 99.0


def test_mean_difference_has_welch_interval():
    a, b = Mean(0.45, 0.06, 38), Mean(0.37, 0.05, 40)
    d, lo, hi = mean_diff_ci(a, b)
    se = (0.06**2 / 38 + 0.05**2 / 40) ** 0.5
    assert d == pytest.approx(0.08) and (hi - d) == pytest.approx(1.993 * se, rel=0.01) and lo == pytest.approx(2 * d - hi)
    assert mean_diff_ci(Mean(1.0, 0.0, 5), Mean(0.5, 0.0, 5)) == (0.5, 0.5, 0.5)
    assert value_diff(Rate(10, 20), Rate(5, 20))[0] == pytest.approx(25.0)


# --- claims and the blocks that show one measure ---------------------------------------


def test_claim_on_an_average_plots_it_in_its_own_units(tmp_path):
    run = _run(tmp_path, claims=True)
    out = fill('<claim cond="c_cccc"><h3>The edit raised the score</h3><p>Read.</p></claim>', run)
    assert not out.errors, out.errors
    svgs = _svgs(out.html)
    assert ">0.370<" in svgs and ">0.450<" in svgs and "%" not in svgs
    # The plot's axis zooms to the values rather than spanning the score's 0-1 bounds, and the band is drawn.
    assert ">0<" not in svgs and ">1<" not in svgs and 'class="band"' in svgs
    assert re.search(r"Control 0\.370, edited 0\.450, noise band ±0\.\d{3}", out.html)


def test_rate_and_predict_plots_on_an_average(tmp_path):
    run = _run(tmp_path, claims=True)
    out = fill('<rate-plot cond="c_cccc"/>', run)
    assert not out.errors and "%" not in _svgs(out.html) and ">0.450<" in out.html
    pred = fill('<predict-plot cond="c_cccc"><span label="Motive" direction="up"/>'
                '<span label="Noise" direction="none"/></predict-plot>', run)  # fmt: skip
    assert not pred.errors, pred.errors
    assert "control 0.370" in pred.html and "%" not in _svgs(pred.html)


def test_predicting_past_a_bound_is_refused_in_its_units(tmp_path):
    # The control sits on the ceiling, so no rise can clear its band.
    run = _run(tmp_path, claims=True, values={"c_aaaa": (0.99, 0.03, 40), "c_bbbb": (1.0, 0.0, 40), "c_cccc": (0.9, 0.1, 38)})
    out = fill('<predict-plot cond="c_cccc"><span label="Motive" direction="up"/></predict-plot>', run)
    assert any("already within the noise band of 1" in e and "%" not in e for e in out.errors), out.errors


def test_rate_grid_cell_for_an_average(tmp_path):
    run = _run(tmp_path, unit="score")
    out = fill('<rate-grid conds="c_bbbb,c_cccc" measures="conceal_among_readers,score"/>', run)
    assert not out.errors, out.errors
    assert re.search(r"<td>0\.450 ± 0\.060 \(n 38\) \[0\.4\d\d–0\.4\d\d\]</td>", out.html)
    assert "<th>Score (score)</th>" in out.html and "<td>2/38 · 5.3%" in out.html


def test_round_chip_shows_the_change_in_units(tmp_path):
    out = fill('<rounds></rounds>', _run(tmp_path, claims=True))
    assert not out.errors and "edit_removed 0.370→0.450 (+0.080)" in out.html.replace("Edit removed", "edit_removed")


def test_edits_table_on_the_evals_score(tmp_path):
    run = _run(tmp_path, unit="score")
    named = fill('<edits-table measure="score"></edits-table>', run)
    assert not named.errors, named.errors
    assert "<th>Score (score)</th>" in named.html and "<td>0.370 → 0.450</td>" in named.html
    # Without measure the verdict's (a rate) is shown, under "Rate".
    plain = fill("<edits-table></edits-table>", run)
    assert "<th>Rate</th>" in plain.html and "50.0% → 5.3%" in plain.html
    # A verdict on the average heads the column "Result".
    run2 = _run(tmp_path / "b", claims=True)
    assert "<th>Result</th>" in fill("<edits-table></edits-table>", run2).html
    assert any("unknown measure 'nope'" in e for e in fill('<edits-table measure="nope"></edits-table>', run).errors)


def test_bars_of_an_average(tmp_path):
    run = _run(tmp_path, unit="score")
    out = fill('<chart kind="bars" measure="score" conds="c_bbbb,c_cccc" title="t" alt="a"/>', run)
    assert not out.errors, out.errors
    svg = _svgs(out.html)
    assert "%" not in svg.replace("95% interval", "") and "(score)</text>" in svg and ">0.450<" in svg
    assert re.search(r"n 38, SD 0\.060; 95% interval 0\.4\d\d–0\.4\d\d", out.html.replace("&#x27;", "'"))
    assert re.search(r"±0\.\d{3} band", svg)


def test_round_chart_of_an_average(tmp_path):
    run = _run(tmp_path)
    out = fill('<round-chart measure="score" title="t" alt="a"/>', run)
    assert not out.errors, out.errors
    svg = _svgs(out.html)
    assert ">0.450<" in svg and re.search(r"95% interval 0\.4\d\d to 0\.4\d\d", svg)
    # Scores near 0.4 get an axis zoomed to them, not the full 0-1.
    assert ">0.2<" not in svg and ">1<" not in svg and "%" not in svg.replace("95% interval", "")
    assert re.search(r">0\.[345]\d?<", svg)


def test_effects_of_an_average(tmp_path):
    run = _run(tmp_path, unit="score")
    out = fill('<chart kind="effects" conds="c_cccc" measure="score" title="t" alt="a"/>', run)
    assert not out.errors, out.errors
    svg = _svgs(out.html)
    assert ">+0.080<" in svg and "Change in score (score)" in svg and "Welch" in svg
    assert re.search(r"0\.450 vs 0\.370; \+0\.080 score \(95% interval \+0\.0\d\d to \+0\.1\d\d\)", svg)


def test_lines_of_an_average(tmp_path):
    run = _run(tmp_path, unit="score")
    out = fill('<chart kind="lines" grid="c_bbbb,c_cccc" levels="Before,After" measure="score" title="t" alt="a"/>', run)
    assert not out.errors, out.errors
    svg = _svgs(out.html)
    assert "Score (score)" in svg and "0.450 (n 38, SD 0.060; 95% interval" in svg and "%" not in svg.replace("95% interval", "")


def test_profile_gives_an_average_its_own_panel_axis(tmp_path):
    run = _run(tmp_path, unit="score")
    src = '<chart kind="profile" conds="c_bbbb,c_cccc" measures="conceal_among_readers,score" title="t" alt="a"/>'
    out = fill(src, run)
    assert not out.errors, out.errors
    svg = _svgs(out.html)
    # The average in its units, with Welch's difference from the control in its tip.
    assert "0.450 (n 38, SD 0.060; 95% interval" in svg
    assert re.search(r"\+0\.080 score vs the control \(95% interval \+0\.0\d\d to \+0\.1\d\d\)", svg)
    # Each panel names its own unit; the shared percent title would mislabel the score.
    assert ">average score<" in svg and ">% of episodes<" in svg and "% of episodes in each condition" not in svg
    # The score's axis zooms near its values instead of running 0-100.
    ticks = re.findall(r'text-anchor="middle">(0\.\d+)</text>', svg)
    assert ticks and all(0.2 <= float(t) <= 0.6 for t in ticks), ticks


def test_side_by_side_figures_refuse_an_average(tmp_path):
    run = _run(tmp_path)
    cases = {
        "scatter": '<chart kind="scatter" conds="c_aaaa,c_bbbb,c_cccc" x="conceal_among_readers" y="score" title="t" alt="a"/>',
        "split": '<chart kind="split" conds="c_bbbb,c_cccc" measure="score" by="conceal_among_readers" title="t" alt="a"/>',
    }
    for figure, src in cases.items():
        errors = fill(src, run).errors
        assert any(f"the {figure} figure plots rates only; 'score' is an average" in e for e in errors), (figure, errors)
        # The refusal points at figures that do draw an average.
        assert any('kind="bars"' in e and 'kind="lines"' in e for e in errors), (figure, errors)


def test_per_episode_figures_show_an_average_in_its_units(tmp_path):
    run = _run(tmp_path)
    dist = fill('<chart kind="dist" conds="c_bbbb,c_cccc" value="score" title="t" alt="a"/>', run)
    assert not dist.errors, dist.errors
    assert "score 0.45" in dist.html and "score 45%" not in dist.html
    # A score taking a few values (none, half, full marks) breaks down by them, in its units.
    few = {c: [{"id": "episode", "epoch": e + 1, "score": v} for e, v in enumerate((0.0, 0.5, 1.0))] for c in ("c_bbbb", "c_cccc")}
    run2 = _run(tmp_path / "b", rows=few)
    brk = fill('<chart kind="breakdown" conds="c_bbbb,c_cccc" by="score" title="t" alt="a"/>', run2)
    assert not brk.errors, brk.errors
    assert "Episodes whose score is 0.5" in brk.html and "50%" not in brk.html.split("<figcaption>")[0]


# --- values, checks and the digest -----------------------------------------------------


def test_value_blocks_of_an_average(tmp_path):
    run = _run(tmp_path, unit="score")
    out = fill('<v k="mean" cond="c_cccc" measure="score"/>|<v k="sd" cond="c_cccc" measure="score"/>|'
               '<v k="n" cond="c_cccc" measure="score"/>', run)  # fmt: skip
    assert not out.errors and out.html == "0.450|0.060|38"
    noise = fill('<v k="noise" measure="score"/>', run)
    assert not noise.errors and re.fullmatch(r"0\.\d{3} score", noise.html)
    assert any("'score' is an average" in e and 'k="mean"' in e for e in fill('<v k="rate" cond="c_cccc" measure="score"/>', run).errors)
    assert any("is a rate" in e for e in fill('<v k="mean" cond="c_cccc"/>', run).errors)


def test_claim_card_values_default_to_the_claims_average(tmp_path):
    run = _run(tmp_path, claims=True)
    out = fill('<claim cond="c_cccc"><h3>Up</h3><p>Rose to <v k="mean" cond="c_cccc"/> from <v k="mean" cond="c_bbbb"/>.</p></claim>', run)
    assert not out.errors, out.errors
    assert "Rose to 0.450 from 0.370." in out.html


def test_known_figures_include_averages_as_written(tmp_path):
    from _report_checks import _known_figures

    known = _known_figures(_run(tmp_path))
    for figure in (0.45, 0.06, 38.0, 0.08):
        assert any(abs(figure - k) < 1e-9 for k in known), figure


def test_digest_gives_averages_mean_sd_n_and_interval(tmp_path):
    import build_report

    run = _run(tmp_path, unit="score")
    digest = build_report.make_digest(run, tmp_path / "t")
    json.dumps(digest)  # stays serialisable
    edit = next(c for c in digest["conditions"] if c["cid"] == "c_cccc")
    score = edit["rates"]["score"]
    assert (score["mean"], score["sd"], score["n"]) == (0.45, 0.06, 38) and len(score["interval95"]) == 2
    assert "k" in edit["rates"]["conceal_among_readers"]
    assert digest["averages"] == {"score": {"unit": "score", "bounds": [0.0, 1.0]}}
    band = digest["noise_points_by_measure"]["score"]
    assert band == round(band, 3) and 0 < band < 0.1


# --- several models ---------------------------------------------------------------------


@pytest.fixture
def soe(tmp_path):
    inv = make_soe_investigation(tmp_path)
    vals = {f"c_c001|{HAIKU}": (0.62, 0.08, 20), f"c_t001|{HAIKU}": (0.41, 0.09, 20),
            f"c_c001|{MINI}": (0.55, 0.07, 20), f"c_t001|{MINI}": (0.57, 0.08, 20)}  # fmt: skip
    rows = {k: [{"id": "episode", "epoch": e + 1, "score": round(m + d, 3)} for e, d in enumerate((-0.05, 0.05))]
            for k, (m, _, _) in vals.items()}  # fmt: skip
    add_scores(inv, vals, rows=rows, claims=True)
    return load_run(inv, spend_json={})


def test_multi_model_averages_band_per_model(soe):
    assert {f"score@{HAIKU}", f"score@{MINI}"} <= set(soe.noise_by_measure)
    labels = f'<labels><l model="{HAIKU}">Haiku 4.5</l><l model="{MINI}">GPT-4o mini</l></labels>'
    out = fill(labels + '<claim cond="c_t001"><h3>Doubt lowers the score on Haiku</h3><p>Read.</p></claim>', soe)
    assert not out.errors, out.errors
    svgs = _svgs(out.html)
    assert ">0.620<" in svgs and ">0.410<" in svgs and ">0.570<" in svgs and "%" not in svgs
    chart = fill(labels + '<round-chart measure="score" title="t" alt="a"/>', soe)
    assert not chart.errors and "Haiku 4.5" in chart.html and "%" not in _svgs(chart.html).replace("95% interval", "")
    noise = fill(f'<v k="noise" measure="score" cond="c_c001@{HAIKU}"/>', soe)
    assert not noise.errors and re.fullmatch(r"0\.\d{2,3}", noise.html), noise.html
    chips = fill(labels + "<rounds></rounds>", soe)
    assert "on Haiku 4.5 0.620→0.410 (−0.210)" in chips.html
