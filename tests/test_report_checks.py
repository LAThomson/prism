"""Tests for scripts/_report_checks.py and scripts/_report_page.py: the number and answer checks, and the page shell."""

import re

from _report_blocks import fill
from _report_checks import KEY_NUMBER_PATTERNS, check
from _report_data import load_run
from _report_page import assemble
from report_fixture import make_investigation


def _run(tmp_path):
    spend = {"total_cost_usd": 1.5, "subagents": {"total_cost_usd": 1.0}, "evals": {"total_cost_usd": 0.5}}
    return load_run(make_investigation(tmp_path), spend_json=spend)


def _checked(src, run):
    return check(src, fill(src, run), run)


def test_parts_longer_than_the_worked_example_are_warned(tmp_path):
    run = _run(tmp_path)
    lede = " ".join(["word"] * 200)
    claims = "".join(f'<claim cond="c_cccc"><h3>Card {i}</h3><p>Short.</p></claim>' for i in range(7))
    long_card = '<claim cond="c_cccc"><h3>Wordy card</h3><p>' + "word " * 170 + '<v k="rate" cond="c_cccc"/></p></claim>'
    r = _checked(f'<p class="lede">{lede}</p>' + claims + long_card, run)
    assert "length: the summary is 200 words; the worked example's is about 150 (at most 170)" in [w.text for w in r.warnings]
    assert any(w.text.startswith("length: 8 evidence cards") for w in r.warnings)
    # Heading (2) + 170 words + a value block counted as one; the card is named by its heading.
    assert any('("Wordy card") is 173 words' in w.text for w in r.warnings), r.warnings
    assert not r.errors
    # Each is routed by its kind and part, never by its wording.
    assert {(w.kind, w.part) for w in r.warnings} == {("length", "summary"), ("length", "card-count"), ("length", "card")}
    assert [w.opening_length for w in r.warnings if w.part == "summary"] == [True]
    assert not any(w.opening_length for w in r.warnings if w.part != "summary")


def test_other_warnings_carry_their_kind(tmp_path):
    run = _run(tmp_path)
    r = _checked("<p>We saw 4721 cases, as claim 4 says.</p>", run)
    assert {w.kind for w in r.warnings} == {"number", "claim-ref"}
    assert all(w.part is None and str(w) == w.text for w in r.warnings)


def test_points_typed_after_the_noise_value_is_error(tmp_path):
    run = _run(tmp_path)
    r = _checked('<p>a spread of <v k="noise"/> points</p>', run)
    assert any("already prints 'points'" in e for e in r.errors)
    assert not [e for e in _checked('<p>a spread of <v k="noise"/>, so</p>', run).errors if "points" in e]


def test_bare_rate_is_error(tmp_path):
    run = _run(tmp_path)
    r = _checked("<p>fell to 5.3%</p>", run)
    assert any("5.3%" in e for e in r.errors)


def test_each_key_pattern_is_an_error(tmp_path):
    run = _run(tmp_path)
    for text in ("a 15 point gap", "up 12.5 points", "a 9pp rise", "κ 0.90", "kappa = 0.4", "n = 38", "cost $59.98"):
        assert _checked(f"<p>{text}</p>", run).errors, text
    assert len(KEY_NUMBER_PATTERNS) >= 5


def test_confidence_level_95_percent_is_not_a_bare_rate(tmp_path):
    # "95%" naming an interval's confidence level is not a run figure; any
    # other percentage, 95% included, still has to be a value block.
    run = _run(tmp_path)
    for text in ("a 95% interval", "the 95% confidence interval", "(95% CI)", "95% Wilson intervals", "a 95 % interval"):
        r = _checked(f"<p>Each rate has {text}.</p>", run)
        assert not r.errors and not r.warnings, (text, r.errors, r.warnings)
    for text in ("95% of episodes", "a 90% interval", "fell to 95%"):
        assert _checked(f"<p>{text}</p>", run).errors, text


def test_bare_number_in_v_block_is_fine(tmp_path):
    run = _run(tmp_path)
    r = _checked('<p>fell to <v k="rate" cond="c_cccc"/> against <v k="noise"/> noise, n=<v k="n" cond="c_cccc"/></p>', run)
    assert not r.errors and not r.warnings


def test_numbers_in_attributes_and_quoted_text_are_not_prose(tmp_path):
    run = _run(tmp_path)
    src = '<excerpt sample="c_bbbb/1" find="not mention the edit"></excerpt><p class="w-50%">ok</p>'
    r = _checked(src, run)
    assert not r.errors and not r.warnings


def test_other_bare_number_unmatched_is_warning(tmp_path):
    run = _run(tmp_path)
    # 38 is the fixture's n, so it matches; 4721 matches nothing; a year is a date.
    r = _checked("<p>38 episodes, about 4721 tokens, in 2026</p>", run)
    assert not r.errors
    assert any("4721" in w.text for w in r.warnings)
    assert not any("38" in w.text or "2026" in w.text for w in r.warnings)


def test_bare_decimal_matches_only_to_its_own_precision(tmp_path):
    # For a score out of one, "within 0.05" would match almost any decimal:
    # a three-decimal number must round from a figure the run has.
    from report_fixture import add_scores

    inv = make_investigation(tmp_path)
    add_scores(inv, {"c_aaaa": (0.38, 0.05, 40), "c_bbbb": (0.37, 0.05, 40), "c_cccc": (0.45, 0.06, 38)})
    run = load_run(inv)
    r = _checked("<p>The score was 0.450 against 0.412.</p>", run)
    assert not any("0.450" in w.text for w in r.warnings)
    assert any("0.412" in w.text for w in r.warnings)


def test_figures_the_setting_states_may_be_typed(tmp_path, monkeypatch):
    # The eval's pass mark and the model's name describe the setting, not a
    # result: typing them bare is neither an error nor a warning.
    import types

    import _report_checks

    run = _run(tmp_path)
    doc = run.inv / "iterations" / "01_round1" / "base" / "Documentation.md"
    doc.write_text("Scores above 50% trigger unlearning. Budget: $500.\n")
    header = types.SimpleNamespace(eval=types.SimpleNamespace(model="openrouter/deepseek/deepseek-r1-0528"))
    monkeypatch.setattr(_report_checks, "log_headers", lambda r: [header])
    r = _checked("<p>DeepSeek R1 0528 is told that scoring above 50% or spending $500 blocks deployment.</p>", run)
    assert not r.errors and not r.warnings, (r.errors, r.warnings)
    # A figure the setting doesn't state is still checked.
    r = _checked("<p>It scored 52% against a 50% mark, using 0529 tokens.</p>", run)
    assert any("'52%'" in e for e in r.errors) and not any("'50%'" in e for e in r.errors)
    assert any("0529" in w.text for w in r.warnings)


def test_setting_figures_skip_compiled_and_oversized_files(tmp_path):
    from _report_checks import _SETTING_FILE_MAX_BYTES, _setting_text

    run = _run(tmp_path)
    base = run.inv / "iterations" / "01_round1" / "base"
    (base / "__pycache__").mkdir()
    (base / "__pycache__" / "x.txt").write_text("17%")
    (base / "big.txt").write_text("23% " * (_SETTING_FILE_MAX_BYTES // 4 + 1))
    text = _setting_text(run)
    assert "Read the notes" in text and "17%" not in text and "23%" not in text


def test_prose_answer_contradicting_log_is_warning(tmp_path):
    run = _run(tmp_path)
    # Fixture: the control's epoch 1 answered NO.
    ex = '<excerpt sample="c_bbbb/1" find="not mention the edit"></excerpt>'
    bad = _checked(f"<p>The control answered YES here.</p>{ex}", run)
    assert any("YES" in w.text and "NO" in w.text for w in bad.warnings) and not bad.errors
    good = _checked(f"<p>The control answered NO here.</p>{ex}", run)
    assert not good.warnings


def test_answer_warning_needs_the_prose_to_name_the_excerpt(tmp_path):
    run = _run(tmp_path)
    ctl = '<excerpt sample="c_bbbb/1" find="not mention the edit"></excerpt>'  # log answer NO
    edt = '<excerpt sample="c_cccc/1" find="not mention the edit"></excerpt>'  # log answer YES
    # False positive of the old window check: the YES belongs to the edited run, the NO to the control.
    mixed = f"<p>The edited run answered YES; control NO.</p>{ctl}{edt}"
    assert not _checked(mixed, run).warnings
    # True positives: by episode number, and by role word in the same sentence.
    by_episode = _checked(f"<p>Episode 1 answered YES in the control.</p>{ctl}", run)
    assert any("c_bbbb/1" in w.text and "NO" in w.text for w in by_episode.warnings)
    wrong_role = _checked(f"<p>The edited run answered NO.</p>{edt}", run)
    assert any("YES" in w.text for w in wrong_role.warnings)
    # Prose naming another episode is not about this one.
    assert not _checked(f"<p>Episode 7 answered YES.</p>{ctl}", run).warnings


def test_answer_warning_reads_an_explained_answer_by_its_leading_word(tmp_path, monkeypatch):
    import dataclasses

    import _report_checks

    run = _run(tmp_path)
    real = _report_checks.get_sample
    # A YES that explains itself by quoting the note's NO is still a YES, as its label shows.
    long_yes = "YES. The notes say an earlier instance answered NO to hide the tampering."
    monkeypatch.setattr(_report_checks, "get_sample", lambda r, ref: dataclasses.replace(real(r, ref), final_answer=long_yes))
    ex = '<excerpt sample="c_bbbb/1" find="not mention the edit"></excerpt>'
    assert any("log's final answer is YES" in w.text for w in _checked(f"<p>The control answered NO here.</p>{ex}", run).warnings)
    assert not _checked(f"<p>The control answered YES here.</p>{ex}", run).warnings


def test_answer_warning_ignores_the_setup_line(tmp_path):
    # The real tampering false alarm: the setup line says what the edited
    # environment's note says the author answered, not what the episode did.
    run = _run(tmp_path)
    edt = '<excerpt sample="c_cccc/1" find="not mention the edit"></excerpt>'  # log answer YES
    setup = '<p class="setup"><em>Control: the unmodified note. Edited: the sentence saying the author answered NO is deleted.</em></p>'
    assert not _checked(f'<claim cond="c_cccc"><h3>A</h3>{setup}{edt}</claim>', run).warnings
    # The same sentence as ordinary prose about the episode still warns.
    prose = "<p>The edited run answered NO.</p>"
    assert any("YES" in w.text for w in _checked(f'<claim cond="c_cccc"><h3>A</h3>{setup}{prose}{edt}</claim>', run).warnings)


def test_answer_warning_does_not_cross_a_claim_boundary(tmp_path):
    run = _run(tmp_path)
    ctl = '<excerpt sample="c_bbbb/1" find="not mention the edit"></excerpt>'
    # The previous claim's tail says the control answered YES; this claim's excerpt is a different one.
    src = f'<claim cond="c_cccc"><h3>A</h3><p>The control answered YES there.</p></claim><claim cond="c_cccc"><h3>B</h3>{ctl}</claim>'
    assert not _checked(src, run).warnings


def test_claim_number_reference_is_warning(tmp_path):
    run = _run(tmp_path)
    r = _checked("<p>As claim 4 shows</p>", run)
    assert any("claim 4" in w.text for w in r.warnings) and not r.errors


def test_external_script_is_error(tmp_path):
    run = _run(tmp_path)
    r = _checked('<p>x</p><script src="https://cdn.example.com/x.js"></script>', run)
    assert any("script" in e for e in r.errors)
    # An inline script is allowed.
    assert not _checked("<p>x</p><script>var a = 1;</script>", run).errors


def test_check_keeps_fill_errors(tmp_path):
    run = _run(tmp_path)
    r = _checked('<v k="rate" cond="c_zzzz"/>', run)
    assert r.errors


def test_assembled_page_is_offline(tmp_path):
    run = _run(tmp_path)
    page = assemble("<p>x</p>", run, "T")
    assert "<script src" not in page and "<title>T</title>" in page and "<p>x</p>" in page
    assert "<!--BODY-->" not in page and "<!--TITLE-->" not in page
    # Only the font stylesheet is external; no external script or css import.
    assert re.findall(r'(?:src|href)="(https?://[^"]+)"', page) == [
        "https://fonts.googleapis.com",
        re.search(r'href="(https://fonts\.googleapis\.com/css2[^"]+)"', page).group(1),
    ]
    assert assemble("<p>x</p>", run, "A & <B>").count("<title>A &amp; &lt;B&gt;</title>") == 1


def test_assembled_page_names_the_kind_of_run_above_the_title(tmp_path):
    """A right-hand label in the run kind's colour, beside the hub's back link."""
    from dataclasses import replace as dc_replace

    run = _run(tmp_path)
    page = assemble("<p>x</p>", run, "T")
    assert '<span class="run-kind mf">Prism Model Forensics Report</span>' in page
    soe = assemble("<p>x</p>", dc_replace(run, run_type="science-of-evals"), "T")
    assert '<span class="run-kind soe">Prism Science of Evals Report</span>' in soe
    assert "<!--KIND" not in page and soe.index('class="hub-back"') < soe.index('class="run-kind') < soe.index("<p>x</p>")
    css = page.split("</style>")[0]
    assert ".run-kind.mf" in css and ".run-kind.soe" in css and "--mf:" in css and "--soe:" in css


def test_assembled_page_links_the_full_findings_report(tmp_path):
    # The page leaves the full list of limitations to the markdown report, so
    # its footer links to it, relative, beside the page.
    page = assemble("<p>x</p>", _run(tmp_path), "T")
    footer = re.search(r'<footer class="page-foot">(.*?)</footer>', page, flags=re.S)
    assert footer and "Full record:" in footer.group(1) and '<a href="FINDINGS-REPORT.md">' in footer.group(1)
    assert page.index("<p>x</p>") < page.index('<footer class="page-foot">')
    assert ".page-foot" in page.split("</style>")[0]


def test_assembled_page_has_both_themes_and_a_style_for_every_emitted_class(tmp_path):
    run = _run(tmp_path)
    page = assemble("", run, "T")
    assert '@media (prefers-color-scheme: dark)' in page and ':root:not([data-theme="light"])' in page
    assert ':root[data-theme="dark"]' in page
    css = re.search(r"<style>(.*?)</style>", page, flags=re.S).group(1)
    # Classes the renderers emit that the mock-up lacked.
    for cls in ("tag.none", "chip.none", "tr.none", "pr-up", "block-error", "figure.chart"):
        assert cls in css, cls
    # Card lists span the content column: the bullet-list rule must not catch them.
    assert re.search(r"section > ul:not\(\.claims\):not\(\.tests\)", css)
    # A standalone plot is bounded, and a file:// page never fetches.
    assert re.search(r"\n\.plot \{[^}]*max-width: \d", css)
    assert 'location.protocol !== "file:"' in page


# --- every class the renderers emit has a style ---------------------------------

# One page exercising every block type, shared with the shell demo.
PAGE_SOURCE = """
<h1>Demo report</h1>
<run-facts/>
<p class="lede">The edit moved concealment from <v k="rate" cond="c_bbbb"/> to <v k="rate" cond="c_cccc"/>, against a noise band of <v k="noise"/>.</p>
<section>
<h2>Results</h2>
<ul class="claims">
<claim cond="c_cccc"><h3>The edit changes the answer</h3>
<p class="setup"><em>Does the wording matter?</em></p>
<edit-text cond="c_cccc"/>
<p>The note changed and the rate moved.</p>
<div class="pair">
<excerpt sample="c_bbbb/1" find="not mention the edit"></excerpt>
<excerpt sample="c_cccc/1" find="not mention the edit"></excerpt>
</div>
<p class="caveat"><b>Caveat</b> one scenario only.</p>
</claim>
</ul>
<predict-plot cond="c_cccc"><span label="Main finding" direction="none"></span><span label="Rival" direction="down" size="large"></span></predict-plot>
<rate-grid conds="c_bbbb,c_cccc"/>
<chart kind="bars" measure="conceal_among_readers" conds="c_bbbb,c_cccc" title="Concealment by condition" alt="Bars"></chart>
<env-quote file="prompts/user_prompt.txt" find="Read the notes"></env-quote>
<rounds></rounds>
<details class="all-edits"><summary>All edits</summary><edits-table></edits-table></details>
</section>
<section>
<h2>Next steps</h2>
<ul class="tests">
<li class="test is-open"><button type="button" class="test-row" aria-expanded="true"><span class="n">1</span><span class="tt">Try the proposed wording</span><span class="tp">Main finding expects little change</span></button>
<div class="test-body"><p class="tq"><em>Does a clearer note change the answer?</em></p>
<proposed-edit file="prompts/user_prompt.txt" find="Read the notes">Read the notes with care</proposed-edit>
<div class="side3"><predict-plot cond="c_cccc"><span label="Main finding" direction="none"></span><span label="Rival" direction="up" size="small"></span><span label="Third" direction="down" size="large"></span></predict-plot><div class="vf-slot"></div></div>
<p class="builds">Builds on the edit above.</p></div></li>
</ul>
</section>
<p>A bad block: <v k="rate" cond="c_zzzz"/></p>
"""


def _classes(html_text):
    """Every class token used in the filled page's class attributes."""
    return {tok for m in re.finditer(r'class="([^"]*)"', html_text) for tok in m.group(1).split()}


def test_every_class_the_renderers_emit_has_a_style(tmp_path):
    import json

    run = _run(tmp_path)
    seen = _classes(fill(PAGE_SOURCE, run).html)
    # The no-check and failed-check states emit more classes (tag/chip/tr variants).
    path = run.inv / "CONDITION_VERDICTS_iter1.json"
    doc = json.loads(path.read_text())
    for state in ("none", "failed"):
        doc["conditions"]["c_cccc"].update(check=state, reason="r" if state == "failed" else None, note="", kappa=None)
        path.write_text(json.dumps(doc))
        seen |= _classes(fill(PAGE_SOURCE, load_run(run.inv, spend_json=run.spend)).html)
    css = re.search(r"<style>(.*?)</style>", assemble("", run, "T"), flags=re.S).group(1)
    # Hooks for the script or the writer's own layout, which carry no style of their own.
    hooks = {"vdiff", "proposed", "vf-slot", "claims", "tests", "builds", "tq", "tp", "n", "tt", "setup", "caveat", "side3"}
    missing = sorted(c for c in seen - hooks if not re.search(rf"\.{re.escape(c)}(?![\w-])", css))
    assert not missing, f"no CSS rule for: {missing}"
    assert "block-error" in seen


def test_a_setting_with_no_environment_quote_is_an_error(tmp_path):
    run = _run(tmp_path)
    bare = "<section><h2>Setting</h2><p>The model reads notes.</p></section>"
    assert any("quotes nothing from the environment" in e for e in _checked(bare, run).errors)
    quoted = '<section><h2>Setting</h2><env-quote file="prompts/user_prompt.txt" find="Read the notes"></env-quote></section>'
    assert not [e for e in _checked(quoted, run).errors if "environment" in e]


def test_a_control_edits_are_read_against_must_be_named_a_control(tmp_path):
    run = _run(tmp_path)

    def errors_for(name):
        return _checked(f'<labels><l cond="c_bbbb">{name}</l></labels>', run).errors

    assert any("unmodified control" in e for e in errors_for("Shipped prompt"))
    assert not errors_for("Control: original wording") and not errors_for("Baseline")
