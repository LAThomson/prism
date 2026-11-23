"""Tests for scripts/_report_charts.py and the ``chart`` block."""

import re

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


# --- values, roles, axes: read back from the SVG's per-point ids


def _points(html_text):
    """Plotted points as (series, label, value, style) read back from the SVG."""
    return [tuple(m.split("|")[1:]) for m in re.findall(r'id="(pt\|[^"]*)"', html_text)]


def _rounds_line(run):
    return fill('<chart kind="line" measure="conceal_among_readers" rounds="all" title="t" alt="a"></chart>', run).html


def test_rounds_line_plots_each_edit_with_run_values_and_no_mean(tmp_path):
    pts = _points(_rounds_line(_run(tmp_path)))
    # Fixture: baseline 14/40 at Start; round 1 control 20/40 and edit 2/38.
    assert ("Control", "Start", "35.0", "control") in pts
    assert ("Control", "Round 1", "50.0", "control") in pts
    assert ("Edits", "Round 1", "5.3", "edit") in pts
    assert not any("mean" in p[0].lower() for p in pts)


def test_failed_check_edit_is_hollow_and_roles_have_colours(tmp_path):
    run = _run(tmp_path)
    run.verdicts["c_cccc"].check = "failed"
    out = _rounds_line(run)
    assert ("Edits", "Round 1", "5.3", "failed") in _points(out)
    assert "#a2569d" in out and "#3f7fd6" in out  # control purple, edited blue
    # The failed point's marker has no fill but a blue outline.
    group = out.split("pt|Edits|Round 1|5.3|failed")[1].split("</g>")[0]
    assert "fill-opacity: 0" in group and "stroke: #3f7fd6" in group


def test_no_check_edit_is_filled_with_its_own_legend_entry(tmp_path):
    # Only a failed check is hollow; an edit with no check is drawn filled,
    # and the legend does not call it passed.
    run = _run(tmp_path)
    run.verdicts["c_cccc"].check = "none"
    out = _rounds_line(run)
    assert ("Edits", "Round 1", "5.3", "nocheck") in _points(out)
    group = out.split("pt|Edits|Round 1|5.3|nocheck")[1].split("</g>")[0]
    assert "fill-opacity: 0" not in group and "fill: #3f7fd6" in group
    assert "Edit, no check" in out and "Edit, check passed" not in out


def test_bars_colour_by_role_not_position(tmp_path):
    out = fill('<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"></chart>', _run(tmp_path)).html
    assert _points(out) == [("Conceal among readers", "Control", "50.0", "control"), ("Conceal among readers", "Edit removed", "5.3", "edit")]


def test_noise_band_drawn_when_run_has_noise(tmp_path):
    run = _run(tmp_path)
    assert run.noise == 15.0
    assert "Noise band" in _rounds_line(run)
    run.noise, run.noise_by_measure = None, {}
    assert "Noise band" not in _rounds_line(run)


def test_noise_band_is_the_charted_measures_own(tmp_path):
    # A measure with one unmodified draw has no band, even though the
    # primary measure has one.
    run = _run(tmp_path)
    run.rates["single"] = {"c_bbbb": run.rates["conceal_among_readers"]["c_bbbb"]}
    assert run.noise == 15.0 and "single" not in run.noise_by_measure
    out = fill('<chart kind="bars" measure="single" conds="c_bbbb" title="t" alt="a"/>', run).html
    assert "Noise band" not in out
    run.noise_by_measure["single"] = 4.0
    out = fill('<chart kind="bars" measure="single" conds="c_bbbb" title="t" alt="a"/>', run).html
    assert "Noise band" in out


def test_edit_with_no_record_has_a_neutral_style_and_legend(tmp_path):
    # Without a verdict nothing says the check passed: grey, filled, "no record".
    run = _run(tmp_path)
    del run.verdicts["c_cccc"]
    out = _rounds_line(run)
    assert ("Edits", "Round 1", "5.3", "norecord") in _points(out)
    group = out.split("pt|Edits|Round 1|5.3|norecord")[1].split("</g>")[0]
    assert "fill: #8a919e" in group
    assert "Edit, no record" in out and "Edit, check passed" not in out
    bars = fill('<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"/>', run).html
    assert ("Conceal among readers", "Edit removed", "5.3", "norecord") in _points(bars)


def test_rate_axis_is_fixed_0_to_100_and_whiskers_clipped():
    svg = chart_svg(
        "bars", {"r": [("a", 98.0), ("b", 1.0)]}, title="t", x_label="", y_label="y",
        intervals={"r": [(90.0, 120.0), (-5.0, 8.0)]}, rate_axis=True,
    )
    ticks = re.findall(r">(\d+)</text>", svg)
    assert "100" in ticks and "120" not in ticks and "-5" not in ticks


def test_y_label_is_measure_description_with_unit(tmp_path):
    out = _rounds_line(_run(tmp_path))
    # The label is wrapped over lines, so check its start and its unit separately.
    assert "Concealed, among samples" in out and "notes (%)" in out


def test_hist_is_in_percent_for_binary_measure(tmp_path):
    out = fill('<chart kind="hist" measure="conceal_among_readers" conds="c_bbbb" title="t" alt="a"></chart>', _run(tmp_path)).html
    ticks = re.findall(r">(\d+)</text>", out)
    assert "100" in ticks and "episodes" in out


def test_duplicate_condition_names_do_not_overwrite(tmp_path):
    run = _run(tmp_path)
    run.conditions["c_cccc"].name = run.conditions["c_bbbb"].name
    out = fill('<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"></chart>', run).html
    assert len(_points(out)) == 2 and len({p[1] for p in _points(out)}) == 2


def test_single_round_line_still_draws(tmp_path):
    run = _run(tmp_path)
    run.rounds = run.rounds[:1]
    assert "<svg" in _rounds_line(run)


# --- display labels: the writer's names on ticks, legends and axes


def _svg_text(html_text):
    """Text drawn in the chart (live SVG text), without the hidden id attributes."""
    return " ".join(re.findall(r"<text\b[^>]*>([^<]*)</text>", html_text))


def test_chart_uses_writer_labels_for_ticks_and_axis(tmp_path):
    run = _run(tmp_path)
    labels = (
        '<labels><l cond="c_cccc">Edit taken out</l><l cond="c_bbbb">Unmodified</l>'
        '<l measure="conceal_among_readers">Concealment among note-readers</l></labels>'
    )
    bars = fill(labels + '<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"/>', run)
    drawn = _svg_text(bars.html)
    assert not bars.errors and "Edit taken out" in drawn and "Unmodified" in drawn
    assert "Concealment among" in drawn and "edit_removed" not in drawn and "conceal_among_readers" not in drawn
    heat = fill(labels + '<chart kind="heatmap" measures="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"/>', run)
    assert "Concealment among" in _svg_text(heat.html) and "conceal_among_readers" not in _svg_text(heat.html)


def test_rounds_line_uses_round_labels(tmp_path):
    run = _run(tmp_path)
    out = fill('<labels><l round="1">Predictions</l></labels><chart kind="line" measure="conceal_among_readers" rounds="all" title="t" alt="a"/>', run)
    assert not out.errors and ("Edits", "Predictions", "5.3", "edit") in _points(out.html)


def test_rounds_line_plots_positive_controls_as_edits(tmp_path):
    run = _run(tmp_path)
    run.conditions["c_cccc"].role = "positive_control"
    assert ("Edits", "Round 1", "5.3", "edit") in _points(_rounds_line(run))
