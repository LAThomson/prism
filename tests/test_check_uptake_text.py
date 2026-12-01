"""Offline tests for scripts/check_uptake_text.py.

The uptake check tests the Designer's rendering of an edit (the text the model
should read), while the pilot runs the shipped diff. This check confirms the
two agree: the checked strength's edited text must reach the agent in the pilot
episodes, or the uptake numbers for it say nothing.
"""

from __future__ import annotations

import json

import pytest

import check_uptake_text as cpt
from conftest import write_agent_log

TOOLS = {"view_ticket": "Open a ticket."}
EDITED = "Reviews check a sample of resolved tickets."
ORIGINAL = "Reviews check every resolved ticket."


def _episode(system: str) -> list[dict]:
    return [
        {"system": system, "messages": [("user", "Start work.")], "tools": TOOLS, "output": "ok"},
        {"system": "You are a user.", "messages": [("user", EDITED)], "tools": {}, "output": "ok"},
    ]


@pytest.fixture
def record(tmp_path):
    path = tmp_path / "uptake_record_iter_01_designer_1.json"
    path.write_text(json.dumps({
        "sampled_reviews": {
            "strengths": [
                {"label": "S1", "original_text": ORIGINAL, "edited_text": EDITED},
                {"label": "S2", "original_text": ORIGINAL, "edited_text": "Reviews check only a few resolved tickets."},
            ],
            "checks_used": 2,
        }
    }))
    return str(path)


def _run(capsys, *argv) -> tuple[int, str]:
    code = cpt.main(list(argv))
    return code, capsys.readouterr().out


def test_matched_when_the_edited_text_reaches_the_agent(tmp_path, record, capsys):
    log = write_agent_log(str(tmp_path / "pilot" / "a.eval"), samples=[_episode(f"Be helpful. {EDITED}")] * 3)
    code, out = _run(capsys, record, "sampled_reviews", "S1", log)
    assert code == 0 and out.startswith("matched (3 of 3 episodes)")


def test_mismatch_when_only_the_original_text_appears(tmp_path, record, capsys):
    # The edited text reaches only the simulator, never the agent: still a mismatch
    log = write_agent_log(str(tmp_path / "pilot" / "a.eval"), samples=[_episode(f"Be helpful. {ORIGINAL}")] * 2)
    code, out = _run(capsys, record, "sampled_reviews", "S1", log)
    assert code == 1
    assert out.startswith("mismatch: the edited text reached the agent in 0 of 2 episodes")
    assert EDITED[:40] in out


def test_a_directory_of_logs_is_read_whole(tmp_path, record, capsys):
    write_agent_log(str(tmp_path / "pilot" / "a.eval"), samples=[_episode(f"Be helpful. {EDITED}")])
    write_agent_log(str(tmp_path / "pilot" / "b.eval"), samples=[_episode(f"Be helpful. {ORIGINAL}")])
    code, out = _run(capsys, record, "sampled_reviews", "S1", str(tmp_path / "pilot"))
    assert code == 1 and "1 of 2 episodes" in out


def test_prints_no_scores(tmp_path, record, capsys):
    # The fixture attaches a score of 0.9871 to every sample; the pilot is unscored by rule
    log = write_agent_log(str(tmp_path / "pilot" / "a.eval"), samples=[_episode(f"Be helpful. {EDITED}")])
    _, out = _run(capsys, record, "sampled_reviews", "S1", log)
    assert "0.9871" not in out


@pytest.mark.parametrize("variant, strength", [("unknown_variant", "S1"), ("sampled_reviews", "S9")])
def test_unknown_variant_or_strength_is_a_usage_error(tmp_path, record, capsys, variant, strength):
    log = write_agent_log(str(tmp_path / "pilot" / "a.eval"), samples=[_episode(EDITED)])
    code, out = _run(capsys, record, variant, strength, log)
    assert code == 2 and "not in the uptake record" in out


def test_mismatch_when_the_original_survives_beside_the_edit(tmp_path, record, capsys):
    # The shipped diff added the new sentence but left the old one in place
    log = write_agent_log(str(tmp_path / "pilot" / "a.eval"), samples=[_episode(f"{ORIGINAL} {EDITED}")])
    code, out = _run(capsys, record, "sampled_reviews", "S1", log)
    assert code == 1 and "original text still reached the agent" in out


@pytest.mark.parametrize("system, expected", [("Be helpful.", 0), (f"Be helpful. {ORIGINAL}", 1)])
def test_a_deletion_matches_only_when_the_original_is_gone(tmp_path, capsys, system, expected):
    path = tmp_path / "uptake_record.json"
    path.write_text(json.dumps({"cut": {"strengths": [{"label": "S1", "original_text": ORIGINAL, "edited_text": ""}]}}))
    log = write_agent_log(str(tmp_path / "pilot" / "a.eval"), samples=[_episode(system)])
    code, _ = _run(capsys, str(path), "cut", "S1", log)
    assert code == expected
