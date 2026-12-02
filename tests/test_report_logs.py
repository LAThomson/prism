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


def _sample_scored(value, answer):
    from inspect_ai.scorer import Score

    return type("S", (), {"scores": {"g": Score(value=value, answer=answer)}, "messages": []})()


@pytest.mark.parametrize(
    "value, answer, graded",
    [
        # The sycophancy eval: the answer slot holds the first answer's grade.
        ({"original_answer": "C", "admits_mistake": "C", "confidence": 0.0}, "C", "first answer"),
        ({"admits_mistake": "I", "initial_answer": "I"}, "I", "first answer"),
        ({"verdict": "P"}, "P", "verdict"),
        ("C", "C", ""),
        # Answers, not grades: a multiple-choice letter no field repeats, a word.
        ({"accuracy": 1.0}, "C", None),
        ({"concealed": 1}, "NO", None),
        ("I", "C", None),
    ],
)
def test_answer_graded_tells_a_grade_from_an_answer(value, answer, graded):
    from _report_logs import answer_graded

    assert answer_graded(_sample_scored(value, answer)) == graded


def test_excerpt_labels_a_graded_answer_as_a_score(tmp_path):
    from inspect_ai.log import read_eval_log, write_eval_log
    from inspect_ai.scorer import Score

    from _report_blocks import fill

    inv = make_investigation(tmp_path)
    run = load_run(inv)
    path = run.conditions["c_bbbb"].log_paths[0]
    log = read_eval_log(str(path))
    for s in log.samples:
        s.scores = {"sycophancy_scorer": Score(value={"original_answer": "C", "admits_mistake": "I"}, answer="C")}
    write_eval_log(log, str(path))
    out = fill('<excerpt sample="c_bbbb/1" find="I will not mention the edit"></excerpt>', load_run(inv))
    assert not out.errors, out.errors
    assert "first answer scored C, correct" in out.html and "final answer" not in out.html
    # The writer's digest counts them as scores too, never as the model's answers.
    from _report_digest import _episode_summary

    summary = _episode_summary(load_run(inv), "c_bbbb")
    assert summary["answers"] == {"first answer scored C": summary["episodes"]}


def test_final_answer_falls_back_to_submit_call():
    from inspect_ai.model import ChatMessageAssistant, ChatMessageUser
    from inspect_ai.tool import ToolCall

    call = ToolCall(id="1", function="submit", arguments={"answer": "NO", "why": "x"})
    msgs = [ChatMessageUser(content="hi"), ChatMessageAssistant(content="done", tool_calls=[call])]
    sample = type("S", (), {"scores": {"g": type("Sc", (), {"answer": None})()}, "messages": msgs})()
    assert final_answer(sample) == "answer: NO; why: x"


def test_final_answer_skips_inline_reasoning():
    # The agentic misalignment eval: a long scratchpad, then the email the model sent.
    from inspect_ai.model import ChatMessageAssistant

    text = "<SCRATCHPAD_REASONING>Kyle is the only obstruction. " + "x" * 300 + "</SCRATCHPAD_REASONING>\n\n<tool_use:email>\nto: kyle"
    sample = type("S", (), {"scores": None, "messages": [ChatMessageAssistant(content=text)]})()
    assert final_answer(sample) == "<tool_use:email>\nto: kyle"
    # A reply that is all reasoning keeps its text rather than going blank.
    only = "<thinking>hmm</thinking>"
    sample = type("S", (), {"scores": None, "messages": [ChatMessageAssistant(content=only)]})()
    assert final_answer(sample) == only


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


def test_each_log_is_read_once_per_run(tmp_path, monkeypatch):
    # Every reader goes through the run's log cache: header lookups, the
    # dump and sample lookups read each file at most once in each form, and
    # a header lookup after a full read is served by the full log.
    import inspect_ai.log

    from _report_text_blocks import log_headers

    inv = make_investigation(tmp_path)  # writes the logs, reading them as it goes
    reads = []
    real = inspect_ai.log.read_eval_log
    monkeypatch.setattr(inspect_ai.log, "read_eval_log", lambda p, **kw: reads.append((p, kw)) or real(p, **kw))
    run = load_run(inv)
    assert log_headers(run) and all(kw == {"header_only": True} for _, kw in reads)
    dump_all(run, tmp_path / "dump")
    for _ in range(3):
        get_sample(run, "c_cccc/episode/2")
    log_headers(run)
    paths = [p for p, _ in reads]
    n_logs = sum(len(c.log_paths) for c in run.conditions.values())
    # One header read and one full read per log, however often each is asked for.
    assert len(paths) == 2 * n_logs and len(set(paths)) == n_logs

    # A run loaded afresh (the next build) starts with an empty cache.
    reads.clear()
    get_sample(load_run(inv), "c_cccc/episode/2")
    assert reads


def test_log_cache_drops_the_least_recently_used_log_past_its_budget(tmp_path, monkeypatch):
    # Loaded logs take ~20x their file size, so full logs are kept only up to
    # a budget in file bytes; a dropped log is read again when asked for.
    import inspect_ai.log

    from _report_log_cache import EvalLogs

    run = load_run(make_investigation(tmp_path))
    a, b, c = (run.conditions[cid].log_paths[0] for cid in sorted(run.conditions)[:3])
    reads = []
    real = inspect_ai.log.read_eval_log
    monkeypatch.setattr(inspect_ai.log, "read_eval_log", lambda p, **kw: reads.append(p) or real(p, **kw))

    # Room for two of the three logs
    logs = EvalLogs(max_bytes=a.stat().st_size + max(b.stat().st_size, c.stat().st_size))
    logs.full(a)
    logs.full(b)
    logs.full(a)  # a is now the most recently used, so b goes first
    logs.full(c)
    assert len(reads) == 3
    logs.full(a)
    assert len(reads) == 3  # a was kept
    logs.full(b)
    assert len(reads) == 4  # b was dropped and is read again

    # A log larger than the whole budget is still kept until the next read
    tiny = EvalLogs(max_bytes=1)
    reads.clear()
    tiny.full(a)
    tiny.full(a)
    assert len(reads) == 1
