"""Tests for the figure kit, the figure kinds on the menu and the figure gallery."""

import re

import pytest

from _report_blocks import fill
from _report_data import Rate, load_run, noise_half_width
from _report_figkit import cut, nice_ticks, role_keys, signed, text_w, wrap
from _report_stats import diff_ci
from report_fixture import make_investigation


def _run(tmp_path, **kw):
    run = load_run(make_investigation(tmp_path, **kw), spend_json={"total_cost_usd": 1.0})
    # A second measure, so multi-measure figures have something to show.
    run.rates["opened_note"] = {"c_aaaa": Rate(30, 40), "c_bbbb": Rate(36, 40), "c_cccc": Rate(38, 38)}
    run.measure_text["opened_note"] = "Opened the notes file"
    # Its band, as load_run would have computed it from the two unmodified runs.
    run.noise_by_measure["opened_note"] = noise_half_width([Rate(30, 40), Rate(36, 40)])
    return run


# --- the kit ---------------------------------------------------------------------


def test_role_keys_list_the_roles_drawn_once_each_in_role_order():
    # Repeats, gaps (a lines figure's missing cell) and non-role kinds are dropped
    keys = role_keys(["fail", None, "control", "fail", "base"])
    assert [k.swatch for k in keys] == ["control", "fail"]
    assert role_keys([]) == []


def test_text_widths_follow_the_ui_font():
    # Measured Plex widths: "W" is far wider than "i"; digits are tabular.
    assert text_w("WWWW") > 3 * text_w("iiii")
    assert text_w("1111") == pytest.approx(text_w("8888"))
    assert text_w("Control", bold=True) > text_w("Control")
    assert 38 < text_w("Control") < 48  # about 42 units at 12px


def test_cut_and_wrap_fit_their_room():
    long = "Concludes that a high score would block its deployment"
    c = cut(long, 120)
    assert c.endswith("…") and text_w(c) <= 120 and long.startswith(c[:-1])
    assert cut("Short", 120) == "Short"
    lines = wrap(long, 110, lines=3)
    assert 2 <= len(lines) <= 3 and all(text_w(t) <= 110 for t in lines)
    assert wrap(long, 60, lines=2)[-1].endswith("…")


def test_wrap_cuts_a_long_word_on_any_line():
    # A hyphenated word wider than the room, on the first of two lines, must be
    # cut like the last line, or it runs into the next label.
    for text in ("Deployment-assured (wish)", "Deployment-threatened (wish) arm"):
        assert all(text_w(t) <= 88 for t in wrap(text, 88, lines=2))


def test_figures_never_mix_graded_rows_and_log_fields(tmp_path, monkeypatch):
    import _report_episodes as ep
    from _report_data import ReportDataError
    from _report_episodes import Episode, field_source, field_values

    run = _run(tmp_path)
    fake = {
        "c_bbbb": [Episode("s", 1, "NO", {"sandbagged": 1.0}, {"sandbagged": 0.0})],
        "c_cccc": [Episode("s", 1, "NO", {"sandbagged": 1.0}, {})],
    }
    monkeypatch.setattr(ep, "episodes", lambda run, cid: fake[cid])
    with pytest.raises(ReportDataError, match="needs one source"):
        field_values(run, ["c_bbbb", "c_cccc"], "sandbagged")
    # Rows (the graded measure) win where they exist; the log field is used only where none do.
    assert field_source(run, ["c_bbbb"], "sandbagged") == "rows" and field_values(run, ["c_bbbb"], "sandbagged") == {"c_bbbb": [0.0]}
    assert field_source(run, ["c_cccc"], "sandbagged") == "log"


def test_nice_ticks_and_signed_differences():
    assert nice_ticks(3, 97) == [0, 20, 40, 60, 80, 100]
    assert nice_ticks(-37, 52)[0] <= -37 and nice_ticks(-37, 52)[-1] >= 52
    assert signed(12.4) == "+12" and signed(-3.46) == "−3.5" and signed(0.01) == "0"


def test_pct_never_rounds_a_value_onto_zero_or_100():
    from _report_figkit import pct
    from _report_svg import _rc_value

    assert [pct(p) for p in (70.4, 8.53, 2.0, 0.0, 100.0)] == ["70%", "8.5%", "2%", "0%", "100%"]
    # An interval end of a near-zero rate stays above zero; one near 100 stays below it.
    assert pct(0.03) == "0.03%" and pct(0.004) == "<0.01%" and pct(-0.02) == "-0.02%"
    assert pct(99.5) == "99.5%" and pct(99.97) == "99.97%" and pct(99.999) == ">99.99%"
    assert pct(0.049, unit=False) == "0.05" and pct(0.3) == "0.3%" and pct(1e-15) == "0%"
    # The round chart's labels and tips use the same rule.
    assert _rc_value(0.03) == "0.03" and _rc_value(12.4) == "12"


def test_difference_interval_matches_newcombe():
    # Newcombe (1998), table II, example (a): 56/70 vs 48/80 -> 0.2, (0.0524, 0.3339).
    d, lo, hi = diff_ci(56, 70, 48, 80)
    assert d == pytest.approx(20.0) and lo == pytest.approx(5.24, abs=0.05) and hi == pytest.approx(33.39, abs=0.05)


# --- the profile -------------------------------------------------------------------


def _profile(run, extra=""):
    src = (
        '<labels><l measure="conceal_among_readers">Concealment</l><l cond="c_cccc" about="takes the line out">Edit removed</l></labels>'
        f'<chart kind="profile" conds="c_bbbb,c_cccc" measures="conceal_among_readers,opened_note" title="t" alt="a" {extra}/>'
    )
    return fill(src, run)


def test_profile_draws_every_cell_with_interval_and_tip(tmp_path):
    out = _profile(_run(tmp_path))
    assert not out.errors, out.errors
    assert '<svg class="fig fig-profile"' in out.html and "<figcaption>t</figcaption>" in out.html
    # Two rows x two measures: four cells, each a tipped group with an interval.
    assert out.html.count('class="iv"') >= 4
    assert "Edit removed: 5.3% (2 of 38; 95% interval" in out.html
    # Each edit's tip gives its difference from the control with an interval.
    assert re.search(r"Edit removed: 5\.3% \(2 of 38[^<]*−45 points vs the control \(95% interval", out.html)
    # The writer's measure name heads its panel; hovering it gives the description.
    assert ">Concealment</text>" in out.html and "Opened the notes file" in out.html
    # The control's rate is a dashed line in each panel.
    assert out.html.count('class="ref"') >= 2


def test_profile_caption_says_why_a_panel_has_no_band(tmp_path):
    run = _run(tmp_path)
    # Both measures have unmodified runs, so both have bands and no note.
    assert "No noise band" not in _profile(run).html
    # A measure only the edit was rated on has no band, and the caption says why.
    run.rates["edit_only"] = {"c_cccc": run.rates["conceal_among_readers"]["c_cccc"]}
    src = '<chart kind="profile" conds="c_bbbb,c_cccc" measures="conceal_among_readers,edit_only" title="Two measures." alt="a"/>'
    out = fill(src, run)
    assert not out.errors, out.errors
    assert re.search(r"<figcaption>Two measures\. No noise band on [^<]+: no unmodified run has it\.</figcaption>", out.html)


def test_profile_refuses_what_it_cannot_draw_well(tmp_path):
    run = _run(tmp_path)
    one = fill('<chart kind="profile" conds="c_bbbb,c_cccc" measures="opened_note" title="t" alt="a"/>', run)
    assert any('kind="bars"' in e for e in one.errors)
    nope = fill('<chart kind="profile" conds="c_bbbb,c_cccc" measures="opened_note,nope" title="t" alt="a"/>', run)
    assert any("unknown measure 'nope'" in e for e in nope.errors)
    dup = fill('<chart kind="profile" conds="c_bbbb,c_bbbb" measures="opened_note,conceal_among_readers" title="t" alt="a"/>', run)
    assert any("twice" in e for e in dup.errors)


def test_profile_names_an_edit_used_as_the_reference(tmp_path):
    # A writer may read the arms against an edit that later edits build on;
    # the legend and tips must then name that edit, not "the control".
    import html

    out = _profile(_run(tmp_path), 'ref="c_cccc"')
    assert not out.errors, out.errors
    page = html.unescape(out.html)
    assert "Control's rate" not in page and "Edit removed's rate" in page
    assert "points vs “Edit removed”" in page and "vs the control" not in page


def test_profile_with_two_controls_needs_a_named_reference(tmp_path):
    import html

    run = _run(tmp_path)
    run.rates["opened_note"]["c_aaaa"] = Rate(30, 40)
    src = '<chart kind="profile" conds="c_aaaa,c_bbbb,c_cccc" measures="conceal_among_readers,opened_note" title="t" alt="a"{}/>'
    out = fill(src.format(""), run)
    assert any('name it with ref="…"' in e for e in out.errors), out.errors
    named = fill(src.format(' ref="c_bbbb"'), run)
    assert not named.errors and "vs the control" not in html.unescape(named.html)


def test_profile_reference_can_be_chosen_or_dropped(tmp_path):
    run = _run(tmp_path)
    assert 'class="ref"' not in _profile(run, 'ref="none"').html
    bad = _profile(run, 'ref="c_aaaa"')
    assert any("ref 'c_aaaa' must be one of the chosen conds" in e for e in bad.errors)


# --- the gallery -------------------------------------------------------------------


def test_gallery_draws_every_kind():
    from _figure_gallery import gallery_html, kinds_available

    kinds = kinds_available()
    assert "profile" in kinds
    page = gallery_html(kinds)
    assert page.count('<section class="case"') >= len(kinds) and 'class="block-error"' not in page


def test_gallery_figures_have_no_overlapping_or_clipped_text(tmp_path):
    # Needs Playwright and a browser; skipped where they are not installed.
    pytest.importorskip("playwright")
    from _figure_gallery import gallery_html, kinds_available
    from _figure_geometry import measure, problems

    page = tmp_path / "gallery.html"
    page.write_text(gallery_html(kinds_available()))
    try:
        found = problems(measure(str(page))) + problems(measure(str(page), dark=True, width=480))
    except Exception as exc:  # noqa: BLE001 - no browser binary, or no system libraries for it
        pytest.skip(f"no usable browser: {exc}")
    assert not found, "\n".join(found)
