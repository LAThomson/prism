"""Tests for the ``chart`` block's bars, the retired matplotlib kinds and chart tips."""

import re

from _report_blocks import fill
from _report_data import load_run
from report_fixture import make_investigation


def _run(tmp_path, **kw):
    return load_run(make_investigation(tmp_path, **kw), spend_json={"total_cost_usd": 1.0})


def test_alt_text_is_escaped(tmp_path):
    src = '<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a &quot;q&quot; &lt;b&gt;"></chart>'
    out = fill(src, _run(tmp_path))
    assert not out.errors and 'aria-label="a &quot;q&quot; &lt;b&gt;"' in out.html.replace("&#x27;", "'")


def test_chart_unknown_measure_is_error(tmp_path):
    out = fill('<chart kind="bars" measure="nope" conds="c_bbbb" title="t" alt="a"></chart>', _run(tmp_path))
    assert any("nope" in e for e in out.errors) and "<svg" not in out.html


def test_chart_missing_alt_is_error(tmp_path):
    out = fill('<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb" title="t"></chart>', _run(tmp_path))
    assert any("alt" in e for e in out.errors)


def test_retired_matplotlib_kinds_say_what_to_use_instead(tmp_path):
    run = _run(tmp_path)
    for kind, instead in (("heatmap", "profile"), ("hist", "dist"), ("line", "lines")):
        out = fill(f'<chart kind="{kind}" measure="conceal_among_readers" conds="c_bbbb" title="t" alt="a"/>', run)
        assert any("no longer offered" in e and f'kind="{instead}"' in e for e in out.errors), out.errors


def test_unknown_kind_lists_the_menu(tmp_path):
    out = fill('<chart kind="pie" measure="conceal_among_readers" conds="c_bbbb" title="t" alt="a"/>', _run(tmp_path))
    assert any("unknown chart kind 'pie'" in e and "profile" in e and "bars" in e for e in out.errors)


def test_no_chart_module_needs_matplotlib():
    import pathlib

    scripts = pathlib.Path(__file__).resolve().parents[1] / "scripts"
    for path in scripts.glob("_report_*.py"):
        assert "matplotlib" not in path.read_text(), path.name


def _bars(html_text):
    """Bars as (name, value, class) read back from the hand-drawn bar chart's rows."""
    rows = re.findall(
        r'<g class="row tipped" tabindex="0"><title>[^<]*</title><rect class="hit"[^>]*/><(?:path|rect) class="(\w+)"'
        r'.*?<text class="val"[^>]*>([\d.]+)%</text><text[^>]*>([^<]*)</text></g>',
        html_text,
    )
    return [(name, value, cls) for cls, value, name in rows]


def test_no_chart_has_a_whole_chart_title_tooltip(tmp_path):
    # A root <title> shows as the browser's own tooltip over the whole chart,
    # covering the chart's tips; charts name themselves with aria-label instead.
    run = _run(tmp_path)
    for src in (
        '<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"/>',
        '<round-chart title="t" alt="a"/>',
    ):
        out = fill(src, run).html
        root = re.search(r"<svg\b[^>]*>(.)", out, re.S)
        assert root and 'aria-label="a"' in root.group(0) and not out[root.end() - 1 :].startswith("<title>")
        assert out.count('aria-label="a"') == 1


def test_edit_notes_show_on_hover_in_both_charts(tmp_path):
    run = _run(tmp_path)
    labels = '<labels><l cond="c_cccc" about="takes the answer line out of the note">Edit removed</l></labels>'
    rc = fill(labels + '<round-chart title="t" alt="a"/>', run).html
    assert re.search(r'<g class="tipped name" tabindex="0"><title>takes the answer line out of the note</title><text[^>]*>Edit removed</text>', rc)
    bars = fill(labels + '<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"/>', run).html
    assert re.search(r"<title>takes the answer line out of the note; 2 of 38; 95% interval", bars)
    # An unnamed note leaves the control's name plain.
    assert '<g class="tipped name" tabindex="0"><title>' not in rc.split("Edit removed")[0].split(">Control<")[0][-200:]


def test_edit_notes_must_be_brief_and_on_conditions(tmp_path):
    run = _run(tmp_path)
    long = " ".join(["word"] * 15)
    out = fill(f'<labels><l cond="c_cccc" about="{long}">Edit</l></labels>', run)
    assert any("1 to 14 words" in e for e in out.errors)
    out = fill('<labels><l measure="conceal_among_readers" about="x">M</l></labels>', run)
    assert any("about= belongs on" in e for e in out.errors)


def test_bars_colour_by_role_not_position(tmp_path):
    out = fill('<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"></chart>', _run(tmp_path)).html
    assert _bars(out) == [("Control", "50.0", "ctl"), ("Edit removed", "5.3", "pass")]


def test_bar_chart_is_drawn_in_the_page_style(tmp_path):
    # Horizontal bars by hand, each with its interval over a halo, its rate as
    # text, a count in its hover tip, and no gridlines.
    out = fill('<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"></chart>', _run(tmp_path)).html
    assert '<svg class="bc"' in out and 'aria-label="a"' in out and "grid" not in out
    assert out.count('class="halo"') == 2 and out.count('class="wh"') == 3  # two bars plus the legend's key
    assert ">50.0%</text>" in out and "Control: 50.0% (20 of 40; 95% interval" in out


def test_bar_chart_legend_keys_explain_themselves(tmp_path):
    out = fill('<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"></chart>', _run(tmp_path)).html
    tips = re.findall(r'<g class="lg" tabindex="0"><title>([^<]*)</title>', out)
    assert len(tips) == 4  # control, passed edit, band, interval
    assert any("could be chance" in t and "15 points" in t for t in tips)
    assert any("plausible range for the true rate" in t for t in tips)


def test_bar_chart_values_clear_their_intervals_and_zero_bars_show():
    from _report_svg import bar_chart_svg

    rows = [
        {"name": "A", "pct": 52.5, "lo": 45.6, "hi": 59.3, "kind": "control", "k": 105, "n": 200},
        {"name": "B", "pct": 0.0, "lo": 0.0, "hi": 1.9, "kind": "pass", "k": 0, "n": 200},
    ]
    svg = bar_chart_svg(rows, 3.5, "t", "Rate (%)")
    # The zero bar is a 2-unit sliver, not nothing.
    assert re.search(r'<rect class="pass" x="[\d.]+" y="[\d.]+" width="2"', svg)
    # Each rate's label starts right of its interval's upper end.
    for m in re.finditer(r'd="M([\d.]+) [\d.]+H([\d.]+)[^"]*"/></g><text class="val" x="([\d.]+)"', svg):
        assert float(m.group(3)) > float(m.group(2))
    # With one control, its band spans every row.
    band = re.search(r'<rect class="band" x="[\d.]+" y="([\d.]+)" width="[\d.]+" height="([\d.]+)"/>', svg.split('class="legend"')[1].split("</g></g>", 1)[-1])
    assert band and float(band.group(2)) == 60  # two 30-unit rows


def test_noise_band_is_the_charted_measures_own(tmp_path):
    # A measure with one unmodified draw has no band, even though the
    # primary measure has one.
    run = _run(tmp_path)
    run.rates["single"] = {"c_bbbb": run.rates["conceal_among_readers"]["c_bbbb"]}
    assert run.noise == 15.0 and "single" not in run.noise_by_measure
    out = fill('<chart kind="bars" measure="single" conds="c_bbbb" title="t" alt="a"/>', run).html
    assert 'class="band"' not in out
    run.noise_by_measure["single"] = 4.0
    out = fill('<chart kind="bars" measure="single" conds="c_bbbb" title="t" alt="a"/>', run).html
    assert 'class="band"' in out and "±4-point band" in out


def test_edit_with_no_record_has_a_neutral_style_and_legend(tmp_path):
    # Without a verdict nothing says the check passed: grey, filled, "no record".
    run = _run(tmp_path)
    del run.verdicts["c_cccc"]
    bars = fill('<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"/>', run).html
    assert ("Edit removed", "5.3", "norecord") in _bars(bars) and "Edit, no record" in bars


def test_duplicate_condition_names_do_not_overwrite(tmp_path):
    run = _run(tmp_path)
    run.conditions["c_cccc"].name = run.conditions["c_bbbb"].name
    out = fill('<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"></chart>', run).html
    assert len(_bars(out)) == 2 and len({b[0] for b in _bars(out)}) == 2


def _svg_text(html_text):
    """Text drawn in the chart (live SVG text)."""
    return " ".join(re.findall(r"<text\b[^>]*>([^<]*)</text>", html_text))


def test_chart_uses_writer_labels_for_names_and_axis(tmp_path):
    run = _run(tmp_path)
    labels = (
        '<labels><l cond="c_cccc">Edit taken out</l><l cond="c_bbbb">Unmodified</l>'
        '<l measure="conceal_among_readers">Concealment among note-readers</l></labels>'
    )
    bars = fill(labels + '<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="t" alt="a"/>', run)
    drawn = _svg_text(bars.html)
    assert not bars.errors and "Edit taken out" in drawn and "Unmodified" in drawn
    assert "Concealment among" in drawn and "edit_removed" not in drawn and "conceal_among_readers" not in drawn


def test_captions_state_the_takeaway_without_typed_figures(tmp_path):
    # The number check reads prose, not block attributes, so captions are checked by the block.
    run = _run(tmp_path)
    for title in ("Concealment fell to 5.3%", "A drop of 45 points", "Fell 45pp", "Correct 95% of the time",
                  "A 12-point drop", "n = 200 per arm", "5 of 20 episodes", "Ten per cent fewer, 10 per cent"):
        out = fill(f'<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="{title}" alt="a"/>', run)
        assert any("caption types the figure" in e for e in out.errors), title
        rc = fill(f'<round-chart title="{title}" alt="a"/>', run)
        assert any("caption types the figure" in e for e in rc.errors), title
    ok = fill('<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="Removing the line ends concealment; bars show 95% intervals" alt="a"/>', run)
    assert not ok.errors
