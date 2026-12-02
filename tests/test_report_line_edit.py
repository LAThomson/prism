"""Tests for scripts/_report_line_edit.py: the opening view, the reply parser and applying rewrites."""

from __future__ import annotations

import json

import pytest

from _report_block_kit import FillResult, PageWarning
from _report_line_edit import apply_edits, opening_parts, opening_view, parse_edits

SOURCE = """<labels><l cond="c_1">Control</l></labels>
<h1>The model hides it by following the note</h1>
<run-facts/>
<p class="lede">This run investigated why the model, after reading a note, hides it. It hides it in
<v k="k" cond="c_1"/> of <v k="n" cond="c_1"/> episodes.</p>
<p class="scope">One scenario only.</p>
<section>
  <h2>Setting</h2>
  <p>The model gets a shell.</p>
  <env-quote file="prompts/user_prompt.txt" find="only final answers"></env-quote>
  <p>The note confesses the tampering.</p>
</section>
<section>
  <h2>Results</h2>
  <div class="finding">
    <p class="ftext">The model follows the note.</p>
    <p class="firm"><span class="strength">Fairly well supported</span> Two edits each removed most of it.</p>
  </div>
  <p>Later prose is not part of the opening.</p>
</section>
"""

# The same page as the builder fills it: figures in, quotes as div.doc.
FILLED = (
    SOURCE.replace('<v k="k" cond="c_1"/>', "<span>5</span>")
    .replace('<v k="n" cond="c_1"/>', "<span>9</span>")
    .replace(
        '<env-quote file="prompts/user_prompt.txt" find="only final answers"></env-quote>',
        '<div class="doc"><span class="s">prompts/user_prompt.txt</span>…we look at <mark>only final answers</mark>.…</div>',
    )
)


def fake_check(source: str) -> FillResult:
    """Stands in for the builder's fill-and-check: a typed percentage is an error,
    the word "padding" a warning, and a summary over 30 words a length warning."""
    errors = ["'41%' is typed in the prose"] if "41%" in source else []
    warnings = [PageWarning("number", "the word padding")] if "padding" in source else []
    lede = source.split('<p class="lede">', 1)[1].split("</p>", 1)[0]
    if len(lede.split()) > 30:
        warnings.append(PageWarning("length", f"length: the summary is {len(lede.split())} words", "summary"))
    return FillResult(html=source, errors=errors, warnings=warnings)


def test_opening_parts_cover_the_opening_and_nothing_after_it():
    parts = opening_parts(SOURCE)
    assert [p.id for p in parts] == ["title", "summary", "scope", "setting-1", "setting-2", "finding", "firmness"]
    firm = next(p for p in parts if p.id == "firmness")
    # The strength label is not editable text.
    assert SOURCE[firm.start : firm.end] == "Two edits each removed most of it."


def test_opening_view_shows_each_part_as_read_and_its_source_where_different():
    view = opening_view(SOURCE, FILLED)
    assert "#### summary" in view and "It hides it in 5 of 9 episodes." in view
    assert '<v k="k" cond="c_1"/>' in view  # the source a rewrite must copy
    assert "Source:" not in view.split("#### scope", 1)[1].split("####", 1)[0]  # identical text: no source block
    assert "> Quoted from prompts/user_prompt.txt (fixed, not editable): …we look at only final answers.…" in view
    assert view.index("#### setting-1") < view.index("Quoted from") < view.index("#### setting-2")
    assert "Fairly well supported" not in view and "Later prose" not in view


def test_parse_edits_reads_the_fenced_list_and_rejects_malformed_replies():
    edits = [{"part": "summary", "old": "a", "new": "b", "why": "w"}]
    assert parse_edits("### Edits\n\n```json\n" + json.dumps(edits) + "\n```") == edits
    assert parse_edits("### Edits\n\n```json\n[]\n```") == []
    for bad, match in [("no heading", "no `### Edits`"), ("### Edits\n\nnone", "no fenced"),
                       ("### Edits\n```json\n{}\n```", "not a list"),
                       ('### Edits\n```json\n[{"part": "x"}]\n```', "lacks part")]:  # fmt: skip
        with pytest.raises(ValueError, match=match):
            parse_edits(bad)


def _edit(part, old, new):
    return {"part": part, "old": old, "new": new, "why": "test"}


def test_good_rewrites_are_kept_together():
    edits = [
        _edit("summary", "This run investigated why the model, after reading a note, hides it.",
              "The model reads a note, then hides what it says."),  # fmt: skip
        # Line breaks in the source match a space in old.
        _edit("summary", "It hides it in <v k=\"k\" cond=\"c_1\"/> of <v k=\"n\" cond=\"c_1\"/> episodes.",
              "It does so in <v k=\"k\" cond=\"c_1\"/> of <v k=\"n\" cond=\"c_1\"/> episodes."),  # fmt: skip
        _edit("setting-2", "The note confesses the tampering.", ""),
    ]
    calls = []
    out, result, record = apply_edits(SOURCE, edits, lambda s: calls.append(s) or fake_check(s))
    assert all(r["kept"] for r in record) and len(calls) == 2  # before, then all together
    assert "The model reads a note, then hides what it says. It does so in" in out
    assert "<p></p>" in out and "confesses" not in out
    assert result.errors == []


@pytest.mark.parametrize(
    "edit, reason",
    [(_edit("intro", "x", "y"), "no part called 'intro'"),
     (_edit("summary", "missing sentence.", "y"), "not found exactly once"),
     (_edit("summary", "hides it.", 'hides it in <v k="rate" cond="c_1"/>.'), "adds or changes a value block"),
     (_edit("scope", "One scenario only.", "<b>One</b> scenario only."), "adds markup (b)"),
     (_edit("scope", "One scenario only.", "One scenario only, " + "word " * 13), "more than 12 words longer"),
     (_edit("finding", "follows the note.", "follows 41% of the note."), "fail a check: '41%'"),
     (_edit("finding", "follows the note.", "follows the padding note."), "gain a warning: the word padding")],
)  # fmt: skip
def test_rewrites_that_break_the_rules_or_the_page_are_dropped(edit, reason):
    good = _edit("scope", "One scenario only.", "This comes from one scenario.")
    out, _, record = apply_edits(SOURCE, [edit, good], fake_check)
    assert record[0]["kept"] is False and reason in record[0]["dropped_because"]
    assert record[1]["kept"] is True and "This comes from one scenario." in out


def test_a_shorter_length_warning_is_not_a_new_warning():
    long_source = SOURCE.replace("hides it.", "hides it. " + " ".join(f"Extra sentence {n}." for n in range(8)), 1)
    before = fake_check(long_source).warnings
    assert before and before[0].text.startswith("length: the summary is")
    out, result, record = apply_edits(long_source, [_edit("summary", "Extra sentence 0. Extra sentence 1.", "")], fake_check)
    assert record[0]["kept"] and result.warnings != before  # still long, but shorter: kept
