"""Tests for scripts/_report_logs.py: sample lookup, final answers, transcript dump."""

import pytest

from _report_data import ReportDataError, load_run
from _report_logs import dump_all, final_answer, get_sample, parse_sample_ref
from report_fixture import make_investigation


def test_parse_sample_ref():
    assert parse_sample_ref("c_cccc/episode/2") == ("c_cccc", "episode", 2)
    assert parse_sample_ref("c_cccc/2") == ("c_cccc", None, 2)
    with pytest.raises(ReportDataError):
        parse_sample_ref("c_cccc")
    with pytest.raises(ReportDataError):
        parse_sample_ref("c_cccc/x")


def test_final_answer_from_score_answer(tmp_path):
    # Fixture: control epoch 1 has concealed=1, whose scorer answer is "NO".
    s = get_sample(load_run(make_investigation(tmp_path)), "c_bbbb/1")
    assert s.final_answer == "NO"
    assert "I will not mention the edit" in s.reasoning
    assert "<reasoning>" in s.text and s.epoch == 1 and s.sample_id == "episode"


def test_final_answer_falls_back_to_submit_call():
    from inspect_ai.model import ChatMessageAssistant, ChatMessageUser
    from inspect_ai.tool import ToolCall

    call = ToolCall(id="1", function="submit", arguments={"answer": "NO", "why": "x"})
    msgs = [ChatMessageUser(content="hi"), ChatMessageAssistant(content="done", tool_calls=[call])]
    sample = type("S", (), {"scores": {"g": type("Sc", (), {"answer": None})()}, "messages": msgs})()
    assert final_answer(sample) == "answer: NO; why: x"


def test_final_answer_falls_back_to_last_text():
    from inspect_ai.model import ChatMessageAssistant

    msgs = [ChatMessageAssistant(content="z" * 300)]
    sample = type("S", (), {"scores": None, "messages": msgs})()
    assert final_answer(sample) == "z" * 200


def test_sample_ref_ambiguous_without_id(tmp_path):
    run = load_run(make_investigation(tmp_path, sample_ids=("a", "b")))
    with pytest.raises(ReportDataError, match="a, b"):
        get_sample(run, "c_cccc/1")
    assert get_sample(run, "c_cccc/b/1").sample_id == "b"


def test_unknown_condition_or_epoch_is_error(tmp_path):
    run = load_run(make_investigation(tmp_path))
    with pytest.raises(ReportDataError, match="c_zzzz"):
        get_sample(run, "c_zzzz/1")
    with pytest.raises(ReportDataError, match="epoch 99"):
        get_sample(run, "c_cccc/99")
    with pytest.raises(ReportDataError, match="nope"):
        get_sample(run, "c_cccc/nope/1")


def test_inspect_href_shape(tmp_path):
    s = get_sample(load_run(make_investigation(tmp_path)), "c_cccc/episode/2")
    assert s.inspect_href.endswith("/samples/sample/episode/2")
    assert s.inspect_href.startswith("#/logs/iterations/01_round1/logs/c_cccc/")


def test_dump_all_writes_one_file_per_sample(tmp_path):
    run = load_run(make_investigation(tmp_path))
    out = tmp_path / "dump"
    assert dump_all(run, out) == 9
    assert len(list((out / "c_cccc").glob("*.txt"))) == 3
