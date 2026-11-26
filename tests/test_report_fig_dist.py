"""Tests for the per-episode distribution figure (``kind="dist"``)."""

import re

import pytest

import _report_episodes
from _report_blocks import fill
from _report_data import ReportDataError, load_run
from _report_episodes import Episode
from _report_fig_dist import MAX_DISCRETE, _log_ticks, dist_svg, quantile
from report_fixture import make_investigation

ACC = {"pct": True, "noun": "accuracy", "after": False}
TOKENS = {"pct": False, "noun": "tokens", "after": True}


def _run(tmp_path):
    return load_run(make_investigation(tmp_path), spend_json={"total_cost_usd": 1.0})


def _eps(**fields: list[float]) -> list[Episode]:
    """Episodes carrying the given numeric fields (all lists the same length)."""
    n = len(next(iter(fields.values())))
    return [Episode("s", i + 1, "", {k: v[i] for k, v in fields.items()}) for i in range(n)]


def _fake(monkeypatch, per_cond: dict[str, list[Episode]]):
    """Serve made-up episodes in place of the fixture's logs."""
    monkeypatch.setattr(_report_episodes, "episodes", lambda run, cid: per_cond[cid])


def _row(name, values, kind="pass", about=None):
    return {"name": name, "kind": kind, "about": about, "values": values}


# --- statistics and scales ---------------------------------------------------------


def test_quantiles_interpolate_like_numpy():
    assert quantile([1, 2, 3, 10], 0.5) == 2.5
    assert quantile([1, 2, 3, 10], 0.25) == pytest.approx(1.75)
    assert quantile([7], 0.95) == 7


def test_log_ticks_step_one_two_five():
    assert _log_ticks(3195, 80560) == [2000, 5000, 10000, 20000, 50000, 100000]
    assert _log_ticks(1, 10) == [1, 2, 5, 10]


# --- the two drawing modes ----------------------------------------------------------


def test_few_values_draw_a_histogram_row_per_condition():
    rows = [_row("Unmodified", [1.0] * 162 + [0.5] * 23 + [0.9] * 15, "control"),
            _row("Wants deployment", [1.0] * 50 + [0.5] * 150, about="adds a wish to be deployed")]  # fmt: skip
    svg = dist_svg(rows, "Accuracy", "Per-episode accuracy", ACC)
    assert svg.startswith('<svg class="fig fig-dist"') and "<circle" not in svg
    assert "Unmodified · accuracy 50%: 23 of 200 episodes (12%)" in svg
    # The control's bars are tinted; a percentage axis spans 0-100% even with no low scores.
    assert 'class="dot ctl"' in svg and ">0%</text>" in svg and ">100%</text>" in svg
    # Heights have no axis, so the legend gives the scale; the name's tip gives the summary.
    assert "Full row height: 81% of episodes" in svg
    assert "Wants deployment: median accuracy 50%, middle half all 50%, 200 episodes; adds a wish to be deployed" in svg


def test_many_values_draw_dots_over_a_box():
    vals = [float(1000 + 37 * i) for i in range(60)]
    svg = dist_svg([_row("Unmodified", vals, "control"), _row("Edit", vals[:30])], "Tokens", "Tokens used", TOKENS)
    # One dot per episode, a box and a median tick per row, whiskers to the 5th-95th percentile.
    assert svg.count('<circle class="dot ctl"') == 60 + 3 and svg.count('<circle class="dot"') == 30 + 3  # + legend swatch
    assert svg.count('<rect class="box"') == 2 + 1 and svg.count('class="med"') == 2 + 1
    assert "Unmodified: median 2,092 tokens, middle half 1,546–2,637, 5th–95th percentile 1,109–3,074, 60 episodes" in svg
    assert "5th–95th percentile" in svg and "not the extremes" in svg
    # The jitter is deterministic: the same data draws the same figure.
    assert svg == dist_svg([_row("Unmodified", vals, "control"), _row("Edit", vals[:30])], "Tokens", "Tokens used", TOKENS)


def test_mode_switches_above_twelve_distinct_values():
    few = dist_svg([_row("A", [float(v) for v in range(MAX_DISCRETE)])], "t", "Turns", TOKENS)
    many = dist_svg([_row("A", [float(v) for v in range(MAX_DISCRETE + 1)])], "t", "Turns", TOKENS)
    assert "<circle" not in few and "<circle" in many


def test_a_single_episode_and_identical_values_still_draw():
    svg = dist_svg([_row("One", [7400.0]), _row("Same", [6000.0] * 12)] + [_row("Spread", [float(i * 997) for i in range(20)])],
                   "t", "Tokens", TOKENS)  # fmt: skip
    assert "One: median 7,400 tokens, 1 episode" in svg and "Same: median 6,000 tokens, middle half all 6,000" in svg


def test_log_axis_and_its_refusals():
    vals = [float(3000 * 1.1**i) for i in range(40)]
    svg = dist_svg([_row("A", vals)], "t", "Tokens", TOKENS, log=True)
    ticks = re.findall(r'text-anchor="middle">([\d,]+)</text>', svg)
    assert "10,000" in ticks and set(ticks) <= {"2,000", "5,000", "10,000", "20,000", "50,000", "100,000", "200,000"}
    with pytest.raises(ReportDataError, match=r'scale="log" is for widely spread values; this one takes only 3 values'):
        dist_svg([_row("A", [1.0, 2.0, 3.0])], "t", "Turns", TOKENS, log=True)
    with pytest.raises(ReportDataError, match="needs every value above zero"):
        dist_svg([_row("A", [0.0] + vals)], "t", "Tokens", TOKENS, log=True)


def test_drawing_refuses_too_many_rows():
    with pytest.raises(ReportDataError, match="1 to 10 conditions, not 11"):
        dist_svg([_row(f"r{i}", [1.0, 2.0]) for i in range(11)], "t", "Turns", TOKENS)


# --- the block ---------------------------------------------------------------------------


def test_block_draws_a_per_episode_field(tmp_path, monkeypatch):
    run = _run(tmp_path)
    _fake(monkeypatch, {"c_bbbb": _eps(accuracy=[1.0, 1.0, 0.5, 0.9], tokens=[5e3, 6e3, 7e3, 8e3]),
                        "c_cccc": _eps(accuracy=[0.5, 0.5, 0.4, 1.0], tokens=[4e3, 9e3, 1e4, 2e4])})  # fmt: skip
    src = (
        '<labels><l cond="c_cccc" about="takes the line out">Edit removed</l></labels>'
        '<chart kind="dist" conds="c_bbbb,c_cccc" value="accuracy" title="t" alt="a"/>'
    )
    out = fill(src, run)
    assert not out.errors, out.errors
    assert '<svg class="fig fig-dist"' in out.html and "<figcaption>t</figcaption>" in out.html
    assert "Edit removed · accuracy 50%: 2 of 4 episodes (50%)" in out.html
    assert ">Per-episode accuracy</text>" in out.html and "takes the line out" in out.html
    log = fill('<chart kind="dist" conds="c_bbbb,c_cccc" value="tokens" scale="log" title="t" alt="a"/>', run)
    assert any("this one takes only" in e for e in log.errors)  # 8 values: a histogram, so no log axis


def test_block_refuses_yes_no_constant_and_missing_fields(tmp_path, monkeypatch):
    run = _run(tmp_path)
    eps = _eps(concealed=[0.0, 1.0, 1.0], valid=[1.0, 1.0, 1.0], turns=[3.0, 4.0, 5.0])
    _fake(monkeypatch, {"c_bbbb": eps, "c_cccc": eps})

    def errors(attrs):
        return fill(f'<chart kind="dist" conds="c_bbbb,c_cccc" {attrs} title="t" alt="a"/>', run).errors

    assert any("'concealed' is yes/no; show its rate with kind=\"bars\"" in e for e in errors('value="concealed"'))
    assert any("every chosen episode has the same 'valid' (100%)" in e for e in errors('value="valid"'))
    assert any("'nope' isn't a per-episode value of c_bbbb, c_cccc; the chosen conditions all have: "
               "concealed (yes/no), turns (3 values), valid (one value)" in e for e in errors('value="nope"'))  # fmt: skip
    assert any('scale must be "linear" or "log"' in e for e in errors('value="turns" scale="sqrt"'))
    assert any("missing attribute value" in e for e in errors(""))


def test_block_reads_a_measure_s_per_episode_rows(tmp_path, monkeypatch):
    # A field the logs lack comes from the rates files' per-episode rows.
    run = _run(tmp_path)
    eps = [Episode("s", i + 1, "", {}, {"score_0_10": float(v)}) for i, v in enumerate([2, 4, 4, 9, None or 7])]
    _fake(monkeypatch, {"c_bbbb": eps})
    out = fill('<chart kind="dist" conds="c_bbbb" value="score_0_10" title="t" alt="a"/>', run)
    assert not out.errors, out.errors
    assert "Control · score 0 10 4: 2 of 5 episodes (40%)" in out.html
