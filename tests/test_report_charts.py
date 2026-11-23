"""Tests for scripts/_report_charts.py and the ``chart`` block."""

import pytest

pytest.importorskip("matplotlib")

from _report_blocks import fill
from _report_charts import chart_svg
from _report_data import load_run
from report_fixture import make_investigation


def _run(tmp_path, **kw):
    return load_run(make_investigation(tmp_path, **kw), spend_json={"total_cost_usd": 1.0})


def test_chart_svg_is_inline_and_transparent():
    svg = chart_svg("bars", {"rate": [("Control", 50.0), ("Edited", 5.3)]}, title="t", x_label="", y_label="%")
    assert svg.lstrip().startswith("<svg") and "<script" not in svg and "fill: #ffffff" not in svg
    assert "<?xml" not in svg and 'width="' not in svg.split(">", 1)[0]


def test_chart_svg_escapes_title_and_labels():
    svg = chart_svg("line", {"a": [("x<b>", 1.0), ("y", 2.0)]}, title="<i>t</i>", x_label="a&b", y_label="y")
    assert "<i>t" not in svg and "&lt;i&gt;t" in svg and "x<b>" not in svg


@pytest.mark.parametrize("kind", ["line", "bars", "heatmap", "hist"])
def test_every_kind_draws(kind):
    series = {"s1": [("a", 10.0), ("b", 40.0)], "s2": [("a", 20.0), ("b", 30.0)]}
    assert chart_svg(kind, series, title="t", x_label="x", y_label="y").startswith("<svg")


def test_line_chart_over_rounds_uses_run_rates(tmp_path):
    run = _run(tmp_path)
    out = fill('<chart kind="line" measure="conceal_among_readers" rounds="all" title="t" alt="a"></chart>', run)
    assert "<svg" in out.html and 'aria-label="a"' in out.html and "<figcaption>t</figcaption>" in out.html
    assert not out.errors and "Control" in out.html


def test_alt_text_is_escaped(tmp_path):
    src = '<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a &quot;q&quot; &lt;b&gt;"></chart>'
    out = fill(src, _run(tmp_path))
    assert not out.errors and 'aria-label="a &quot;q&quot; &lt;b&gt;"' in out.html.replace("&#x27;", "'")


def test_heatmap_and_hist_from_run(tmp_path):
    run = _run(tmp_path)
    hm = fill('<chart kind="heatmap" measures="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"></chart>', run)
    hi = fill('<chart kind="hist" measure="conceal_among_readers" conds="c_bbbb" title="t" alt="a"></chart>', run)
    assert not hm.errors and not hi.errors and "<svg" in hm.html and "<svg" in hi.html


def test_chart_unknown_measure_is_error(tmp_path):
    out = fill('<chart kind="bars" measure="nope" conds="c_bbbb" title="t" alt="a"></chart>', _run(tmp_path))
    assert any("nope" in e for e in out.errors) and "<svg" not in out.html


def test_chart_missing_alt_is_error(tmp_path):
    out = fill('<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb" title="t"></chart>', _run(tmp_path))
    assert any("alt" in e for e in out.errors)


def test_hist_needs_per_episode_samples(tmp_path):
    run = _run(tmp_path)
    run.samples = {}
    out = fill('<chart kind="hist" measure="conceal_among_readers" conds="c_bbbb" title="t" alt="a"></chart>', run)
    assert any("conceal_among_readers" in e and "samples" in e for e in out.errors)
