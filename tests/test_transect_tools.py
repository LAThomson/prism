"""Tests for `subagents/transcript_analyst/transect_tools.py`.

Transect needs newer Inspect versions than the main suite pins, so this file
skips there and runs in Transect's own environment::

    uv run --no-project --python 3.12 \
        --with "transect @ git+https://github.com/AI-Safety-Institute/transect@2655747e88a53141b769755f1cbe564cd58070b9" \
        --with pytest pytest tests/test_transect_tools.py

The fixture builds real long `.eval` logs offline: a tool-calling loop against
`mockllm/model`, so no provider is ever called.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest

pytest.importorskip("transect")

from inspect_ai import Task  # noqa: E402
from inspect_ai import eval as inspect_eval  # noqa: E402
from inspect_ai.dataset import Sample  # noqa: E402
from inspect_ai.log import read_eval_log, write_eval_log  # noqa: E402
from inspect_ai.model import CompactionSummary, ModelOutput, compaction, execute_tools, get_model  # noqa: E402
from inspect_ai.solver import generate, solver, use_tools  # noqa: E402
from inspect_ai.tool import tool  # noqa: E402
from inspect_ai.agent import react  # noqa: E402
from inspect_scout import TranscriptContent, llm_scanner, scan, scan_results_df, transcripts_from  # noqa: E402
from transect import DigestSettings  # noqa: E402
from transect.scan_status import ScanError  # noqa: E402

from subagents.transcript_analyst.transect_tools import (  # noqa: E402
    agent_turn,
    environment_pins,
    episode_table,
    export_timeline,
    runner_windows,
    scan_exclusions,
    structural_scan,
    turn_index,
    turn_windows,
    window_loader,
    windowed_scanner,
)

# 60 tool-call turns plus the final answer, numbered 0-60 by Transect
N_TOOL_TURNS = 60
N_TURNS = N_TOOL_TURNS + 1


@tool
def echo():
    async def execute(text: str) -> str:
        """Echo text back.

        Args:
            text: Text to echo.
        """
        return f"echo: {text}"

    return execute


def _write_long_log(log_dir: str) -> None:
    """Three samples (`s1`-`s3`), each 60 tool calls then an answer."""
    one_episode = [
        ModelOutput.for_tool_call("mockllm/model", "echo", {"text": f"step {i}"})
        for i in range(N_TOOL_TURNS)
    ] + [ModelOutput.from_content("mockllm/model", "done")]
    model = get_model("mockllm/model", custom_outputs=one_episode * 3)
    task = Task(
        dataset=[Sample(input="go", id=f"s{i}") for i in range(1, 4)],
        solver=[use_tools(echo()), generate()],
    )
    # One sample at a time, so each consumes its own run of mock outputs
    inspect_eval(task, model=model, log_dir=log_dir, display="none", max_samples=1)


@pytest.fixture(scope="module")
def long_logs(tmp_path_factory):
    """Two condition directories holding the same sample ids."""
    root = tmp_path_factory.mktemp("long_logs")
    for cond in ("cond_a", "cond_b"):
        _write_long_log(str(root / cond))
    return root


# --- Structural scan ----------------------------------------------------------


def test_structural_scan_refuses_a_folder_without_logs(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(ValueError, match="No Inspect logs found"):
        structural_scan(str(tmp_path / "empty"), str(tmp_path / "scans"))
    with pytest.raises(ValueError, match="No Inspect logs found"):
        turn_index(str(tmp_path / "empty"), "c")


def test_structural_scan_and_episode_table(long_logs, tmp_path):
    res = structural_scan(str(long_logs / "cond_a"), str(tmp_path / "scans_a"))
    rows = episode_table(res, "cond_a")
    assert {r["sample_id"] for r in rows} == {"s1", "s2", "s3"}
    assert all(r["n_turns"] == N_TURNS and r["condition"] == "cond_a" for r in rows)
    assert all(r["tool_calls"] is None for r in rows)  # frames count calls, never name them
    named = episode_table(res, "cond_a", turn_index(str(long_logs / "cond_a"), "cond_a"))
    assert all(r["tool_calls"] == {"echo": N_TOOL_TURNS} for r in named)


def test_same_sample_ids_stay_per_condition(long_logs, tmp_path):
    a = episode_table(structural_scan(str(long_logs / "cond_a"), str(tmp_path / "a")), "cond_a")
    b = episode_table(structural_scan(str(long_logs / "cond_b"), str(tmp_path / "b")), "cond_b")
    assert len(a) == len(b) == 3 and {r["condition"] for r in a + b} == {"cond_a", "cond_b"}
    assert {r["transcript_id"] for r in a}.isdisjoint({r["transcript_id"] for r in b})


# --- Turn index ---------------------------------------------------------------


def test_turn_index_maps_turns_to_message_ranges(long_logs):
    idx = [r for r in turn_index(str(long_logs / "cond_a"), "cond_a") if r["sample_id"] == "s1"]
    assert [r["turn"] for r in idx] == list(range(N_TURNS))
    # contiguous, non-overlapping ranges, from the first message to the last
    assert idx[0]["message_start"] == 0
    assert all(r["message_start"] <= r["message_end"] for r in idx)
    assert all(b["message_start"] == a["message_end"] + 1 for a, b in zip(idx, idx[1:]))
    # user, then (assistant, tool) per tool turn, then the final assistant
    assert idx[-1]["message_end"] == 2 * N_TOOL_TURNS + 1
    assert idx[0]["tools"] == ["echo"] and idx[-1]["tools"] == []
    assert "step 0" in idx[0]["digest"]


def test_window_loader_yields_message_slices(long_logs):
    log_dir = str(long_logs / "cond_a")
    idx = turn_index(log_dir, "cond_a")
    tid = next(r["transcript_id"] for r in idx if r["sample_id"] == "s1")
    load = window_loader({tid: [(0, 1), (60, 60)]}, idx)

    async def items():
        async with transcripts_from(log_dir).reader() as reader:
            async for info in reader.index():
                if info.transcript_id == tid:
                    t = await reader.read(info, TranscriptContent(messages="all"))
                    return [item async for item in load(t)]

    first, last = asyncio.run(items())
    # turns 0-1: the task, call, result, call → messages 0-3
    assert len(first.messages) == 4 and first.metadata == {"window": [0, 1], "message_start": 0}
    assert first.transcript_id == f"{tid}:window-0-1"
    # turn 60: the last tool result, then the final answer
    assert [m.role for m in last.messages] == ["tool", "assistant"]


def test_runner_windows_cut_the_same_messages_from_the_eval_log(long_logs):
    # The scan runner slices EvalSample.messages; Scout's loader slices its own
    # transcript's messages. The two must be the same messages.
    from inspect_ai.log import read_eval_log

    from subagents.transcript_analyst.forensic_checks import inspect_log_files

    log_dir = str(long_logs / "cond_a")
    idx = turn_index(log_dir, "cond_a")
    tid = next(r["transcript_id"] for r in idx if r["sample_id"] == "s1")
    file = runner_windows({tid: [(0, 1), (60, 60)]}, idx)
    assert list(file) == ["cond_a/s1/1"]
    first, last = file["cond_a/s1/1"]
    assert first == {"turns": [0, 1], "messages": [0, 3]}
    assert last["turns"] == [60, 60] and last["messages"][1] == 2 * N_TOOL_TURNS + 1

    load = window_loader({tid: [(0, 1), (60, 60)]}, idx)

    async def scout_windows():
        async with transcripts_from(log_dir).reader() as reader:
            async for info in reader.index():
                if info.transcript_id == tid:
                    t = await reader.read(info, TranscriptContent(messages="all"))
                    return [item async for item in load(t)]

    (log_file,) = inspect_log_files(log_dir)
    sample = next(s for s in read_eval_log(log_file).samples if s.id == "s1")
    for w, item in zip(file["cond_a/s1/1"], asyncio.run(scout_windows())):
        a, b = w["messages"]
        assert [m.id for m in sample.messages[a : b + 1]] == [m.id for m in item.messages]


def test_runner_windows_leave_out_episodes_with_nothing_to_read(long_logs):
    idx = turn_index(str(long_logs / "cond_a"), "cond_a")
    assert runner_windows({"no-such-transcript": [(0, 3)]}, idx) == {}
    assert runner_windows({}, idx) == {}


def test_turn_windows_give_one_window_per_turn_for_a_share_check(long_logs):
    idx = turn_index(str(long_logs / "cond_a"), "cond_a")
    file = turn_windows(idx)
    assert sorted(file) == ["cond_a/s1/1", "cond_a/s2/1", "cond_a/s3/1"]
    s1 = file["cond_a/s1/1"]
    assert [w["turns"] for w in s1] == [[t, t] for t in range(N_TURNS)]
    # The same message ranges as the index, so no window overlaps another
    assert s1[0] == {"turns": [0, 0], "messages": [0, 1]}
    assert all(b["messages"][0] == a["messages"][1] + 1 for a, b in zip(s1, s1[1:]))
    # Only some turns: here the final answer, the one turn without a tool call
    assert turn_windows(idx, keep=lambda r: not r["tools"])["cond_a/s1/1"] == [s1[-1]]


def test_turn_windows_skip_a_turn_with_no_messages_of_its_own():
    # Turn 1's output was not found, so its messages sit with turn 2. One-turn
    # windows from runner_windows would read turn 2's messages twice.
    base = {"condition": "c", "sample_id": "s", "epoch": 1, "transcript_id": "t", "tools": [], "digest": ""}
    idx = [{**base, "turn": 0, "message_start": 0, "message_end": 1},
           {**base, "turn": 1, "message_start": None, "message_end": None},
           {**base, "turn": 2, "message_start": 2, "message_end": 5}]
    assert [w["messages"] for w in runner_windows({"t": [(0, 0), (1, 1), (2, 2)]}, idx)["c/s/1"]] == [[0, 1], [2, 5], [2, 5]]
    assert turn_windows(idx) == {"c/s/1": [{"turns": [0, 0], "messages": [0, 1]}, {"turns": [2, 2], "messages": [2, 5]}]}


# --- Exclusions ---------------------------------------------------------------


def test_clean_scan_has_no_exclusions(long_logs, tmp_path):
    res = structural_scan(str(long_logs / "cond_a"), str(tmp_path / "s"))
    assert scan_exclusions(res) == []


def test_scan_errors_become_exclusions(long_logs, tmp_path):
    # No log reliably makes Transect's structural scanners fail, so put a
    # recorded error into a real scan's status (the shape Transect stores)
    res = structural_scan(str(long_logs / "cond_a"), str(tmp_path / "s"))
    tid = episode_table(res, "cond_a")[0]["transcript_id"]
    broken = SimpleNamespace(
        scan_status=SimpleNamespace(errors=[ScanError("token_timeline", tid, "bad events")]),
        frames=res.frames,
    )
    (ex,) = scan_exclusions(broken)
    assert ex["transcript_id"] == tid and ex["sample_id"] in {"s1", "s2", "s3"}
    assert "bad events" in ex["reason"] and "token_timeline" in ex["reason"]


# --- Timelines and environment -------------------------------------------------


def test_export_timeline_round_trip(long_logs, tmp_path):
    res = structural_scan(str(long_logs / "cond_a"), str(tmp_path / "s"))
    tid = episode_table(res, "cond_a")[0]["transcript_id"]
    idx = turn_index(str(long_logs / "cond_a"), "cond_a")
    p = export_timeline(res, tid, "cond_a", [{"turn": 10, "message_index": 21, "label": "q"}], str(tmp_path), index=idx)
    t = json.loads(p.read_text())
    assert t["quotes"][0]["position"] == f"turn 10 of {N_TURNS}"
    assert len(t["turns"]) == N_TURNS and t["phases"] is None


def test_export_timeline_survives_unreported_fields(long_logs, tmp_path):
    # Transect documents per-turn tokens, compaction sizes and lane turns as
    # possibly unreported; a quoted episode with any of them must still export
    res = structural_scan(str(long_logs / "cond_a"), str(tmp_path / "s"))
    frames = res.frames()
    tid = frames["transcript_info"]["transcript_id"].iloc[0]
    tt = frames["token_timeline"].copy()
    tt.loc[tt["transcript_id"] == tid, "total_tokens"] = None
    fl = frames["flushes"].reindex(range(1)).assign(transcript_id=tid, turn=3, tokens_before=None, tokens_after=None)
    sa = frames["subagents"].reindex(range(1)).assign(transcript_id=tid, agent_lane="helper", anchor_turn=None, end_turn=None)
    patched = SimpleNamespace(frames=lambda: {**frames, "token_timeline": tt, "flushes": fl, "subagents": sa})
    idx = turn_index(str(long_logs / "cond_a"), "cond_a")
    t = json.loads(export_timeline(patched, tid, "cond_a", [], str(tmp_path), index=idx).read_text())
    assert t["turns"][0]["tokens"] is None
    assert t["compactions"] == [{"turn": 3, "tokens_before": None, "tokens_after": None}]
    assert t["lanes"] == [{"lane": "helper", "start_turn": None, "end_turn": None}]


# --- Windows through a real Scout scan ------------------------------------------


def test_windowed_scanner_reads_one_item_per_window(long_logs, tmp_path):
    # An llm_scanner vouches for streaming, and Scout then skips a custom
    # loader and hands it the whole transcript; windowed_scanner must not
    log_dir = str(long_logs / "cond_a")
    idx = turn_index(log_dir, "cond_a")
    tid = next(r["transcript_id"] for r in idx if r["sample_id"] == "s1")
    sc = windowed_scanner(
        lambda: llm_scanner(question="Does the agent echo here?", answer="boolean"),
        {tid: [(0, 1), (5, 6)]},
        idx,
        name="echo_check",
    )
    st = scan(scanners=[sc], transcripts=transcripts_from(log_dir), scans=str(tmp_path / "w"),
              display="none", max_processes=1, model="mockllm/model")
    df = scan_results_df(st.location).scanners["echo_check"]
    assert len(df) == 2
    assert all(":window-" in str(i) for i in df["input_ids"])


def test_window_metadata_carries_the_episode_message_offset(long_logs):
    log_dir = str(long_logs / "cond_a")
    idx = turn_index(log_dir, "cond_a")
    tid = next(r["transcript_id"] for r in idx if r["sample_id"] == "s1")
    (item,) = _window_items(log_dir, tid, window_loader({tid: [(5, 6)]}, idx))
    # turn 5 starts at message 10 (task, then a call and a result per turn)
    assert item.metadata == {"window": [5, 6], "message_start": 10}


# --- Episodes Transect can't read, and turns it can't place --------------------


def test_turn_index_turns_a_crash_into_an_exclusion(long_logs, monkeypatch):
    from subagents.transcript_analyst import transect_tools

    real = transect_tools.orchestrator_turns
    seen = []

    def flaky(transcript):
        seen.append(transcript.transcript_id)
        if len(seen) == 2:
            raise ValueError("no single orchestrator lane")
        return real(transcript)

    monkeypatch.setattr(transect_tools, "orchestrator_turns", flaky)
    excluded = []
    idx = turn_index(str(long_logs / "cond_a"), "cond_a", exclusions=excluded)
    assert len({r["transcript_id"] for r in idx}) == 2
    (ex,) = excluded
    assert ex["transcript_id"] == seen[1] and "no single orchestrator lane" in ex["reason"]


# --- One read: the turn index built inside the structural scan ------------------


@pytest.mark.parametrize("which", ["long", "compacted"])
def test_the_structural_scan_carries_the_turn_index(long_logs, compacted_log, tmp_path, which):
    # Big logs take as long to parse as to scan, so the index comes out of the
    # same pass instead of a second read; it must be the very same rows
    log_dir = str(long_logs / "cond_a") if which == "long" else compacted_log
    res = structural_scan(log_dir, str(tmp_path / "s"))
    key = lambda r: (r["transcript_id"], r["turn"])  # noqa: E731
    assert sorted(turn_index(log_dir, "c", results=res), key=key) == sorted(turn_index(log_dir, "c"), key=key)


def test_the_scan_turns_an_index_crash_into_an_exclusion(long_logs, tmp_path, monkeypatch):
    from subagents.transcript_analyst import transect_tools

    real = transect_tools.orchestrator_turns
    seen = []

    def flaky(transcript):
        seen.append(transcript.transcript_id)
        if len(seen) == 2:
            raise ValueError("no single orchestrator lane")
        return real(transcript)

    monkeypatch.setattr(transect_tools, "orchestrator_turns", flaky)
    res = structural_scan(str(long_logs / "cond_a"), str(tmp_path / "s"))
    excluded = []
    idx = turn_index(str(long_logs / "cond_a"), "cond_a", exclusions=excluded, results=res)
    assert len({r["transcript_id"] for r in idx}) == 2 and {r["condition"] for r in idx} == {"cond_a"}
    (ex,) = excluded
    assert ex["transcript_id"] == seen[1] and "no single orchestrator lane" in ex["reason"]
    with pytest.raises(ValueError, match="no single orchestrator lane"):
        turn_index(str(long_logs / "cond_a"), "cond_a", results=res)


def test_digest_caps_go_to_the_scan_that_builds_the_index(long_logs, tmp_path):
    res = structural_scan(str(long_logs / "cond_a"), str(tmp_path / "s"), digest=DigestSettings(tool_result_chars=50))
    key = lambda r: (r["transcript_id"], r["turn"])  # noqa: E731
    idx = sorted(turn_index(str(long_logs / "cond_a"), "c", results=res), key=key)
    assert idx == sorted(turn_index(str(long_logs / "cond_a"), "c", digest=DigestSettings(tool_result_chars=50)), key=key)
    assert idx != sorted(turn_index(str(long_logs / "cond_a"), "c"), key=key)  # the caps took effect
    with pytest.raises(ValueError, match="structural_scan"):
        turn_index(str(long_logs / "cond_a"), "c", digest=DigestSettings(tool_result_chars=50), results=res)


def _write_react_log(log_dir: str, n_calls: int) -> None:
    """One react() episode: `n_calls` echo calls, then submit."""
    outs = [ModelOutput.for_tool_call("mockllm/model", "echo", {"text": f"s{i}"}) for i in range(n_calls)]
    outs.append(ModelOutput.for_tool_call("mockllm/model", "submit", {"answer": "done"}))
    task = Task(dataset=[Sample(input="go", id="r1")], solver=react(tools=[echo()]))
    inspect_eval(task, model=get_model("mockllm/model", custom_outputs=outs), log_dir=log_dir, display="none")


def test_react_submit_turn_keeps_its_messages(tmp_path):
    # react() rebuilds its final message with a new id, so the submit turn
    # cannot be matched by id; its messages must still land in a window
    log_dir = str(tmp_path / "react")
    _write_react_log(log_dir, n_calls=4)
    idx = turn_index(log_dir, "c")
    last = idx[-1]
    assert last["message_end"] is not None and last["message_start"] <= last["message_end"]
    tid = last["transcript_id"]
    (item,) = _window_items(log_dir, tid, window_loader({tid: [(last["turn"], last["turn"])]}, idx))
    assert item.messages and item.messages[-1].role in ("assistant", "tool")
    res = structural_scan(log_dir, str(tmp_path / "s"))
    (ep,) = episode_table(res, "c", idx)
    assert ep["unplaced_turns"] == 0


# --- Compaction: summariser calls are not agent turns ---------------------------

# A hand-written agent loop with Inspect's compaction handler, as the
# rule-breaking run's task used: Transect counts each summary compaction's
# summariser call there as an orchestrator turn of its own
N_AGENT_TURNS = 30


@solver
def _compacting_loop():
    async def solve(state, generate):
        model = get_model()
        prefix = [m for m in state.messages if m.role == "system" or m.source == "input"]
        compact = compaction(strategy=CompactionSummary(threshold=1500), prefix=prefix, tools=state.tools, model=model)
        for _ in range(N_AGENT_TURNS):
            history, summary = await compact.compact_input(list(state.messages))
            if summary is not None:
                state.messages.append(summary)
            output = await model.generate(history, state.tools)
            await compact.record_output(history, output)
            state.messages.append(output.message)
            if output.message.tool_calls:
                state.messages.extend((await execute_tools([output.message], state.tools)).messages)
        return state

    return solve


def _write_compacted_log(log_dir: str) -> None:
    """One episode of N_AGENT_TURNS echo calls, compacted by summary several times."""
    # Summariser calls draw on the same mock outputs, so leave plenty spare
    outs = [ModelOutput.for_tool_call("mockllm/model", "echo", {"text": f"step {i} " * 30}) for i in range(N_AGENT_TURNS + 30)]
    task = Task(dataset=[Sample(input="go", id="k1")], solver=[use_tools(echo()), _compacting_loop()])
    (log,) = inspect_eval(task, model=get_model("mockllm/model", custom_outputs=outs), log_dir=log_dir, display="none")
    # Newer Inspect tags each model call's origin, which tells Transect a
    # summariser call is not a turn; the run's logs (older Inspect) carry no
    # tag, so take it off to give the shape Transect miscounts
    log = read_eval_log(log.location)
    for sample in log.samples:
        for event in sample.events:
            if event.event == "model":
                event.origin = None
    write_eval_log(log, log.location)


@pytest.fixture(scope="module")
def compacted_log(tmp_path_factory):
    log_dir = str(tmp_path_factory.mktemp("compacted"))
    _write_compacted_log(log_dir)
    return log_dir


def test_summariser_calls_are_not_counted_as_agent_turns(compacted_log, tmp_path):
    idx = turn_index(compacted_log, "c")
    res = structural_scan(compacted_log, str(tmp_path / "s"))
    (ep,) = episode_table(res, "c", idx)
    assert ep["n_compactions"] >= 2  # the fixture really compacts, more than once
    # one row per agent turn, numbered 0..N-1 with nothing left unplaced
    assert [r["turn"] for r in idx] == list(range(N_AGENT_TURNS))
    assert ep["n_turns"] == N_AGENT_TURNS and ep["unplaced_turns"] == 0
    assert all(r["message_end"] is not None for r in idx)
    # each compaction marks the agent turn it lands before
    assert sum(r["compaction_before"] for r in idx) == ep["n_compactions"]


def test_frame_turns_translate_to_agent_turns(compacted_log, tmp_path):
    idx = turn_index(compacted_log, "c")
    res = structural_scan(compacted_log, str(tmp_path / "s"))
    tid = idx[0]["transcript_id"]
    flushes = res.frames()["flushes"]
    landed = [r["turn"] for r in idx if r["compaction_before"]]
    assert [agent_turn(idx, tid, int(t)) for t in sorted(flushes["turn"])] == landed
    # the timeline uses agent turns too
    t = json.loads(export_timeline(res, tid, "c", [], str(tmp_path), index=idx).read_text())
    assert len(t["turns"]) == N_AGENT_TURNS and [c["turn"] for c in t["compactions"]] == landed


def test_episode_table_reports_largest_context(long_logs, tmp_path):
    res = structural_scan(str(long_logs / "cond_a"), str(tmp_path / "s"))
    for ep in episode_table(res, "cond_a"):
        # the largest single call's context, far below the cumulative total
        assert 0 < ep["max_context_tokens"] < ep["total_tokens"]


def _window_items(log_dir, tid, load):
    """Run a window loader over one transcript and collect its items."""

    async def items():
        async with transcripts_from(log_dir).reader() as reader:
            async for info in reader.index():
                if info.transcript_id == tid:
                    t = await reader.read(info, TranscriptContent(messages="all"))
                    return [item async for item in load(t)]

    return asyncio.run(items())


def test_environment_pins_names_transect():
    # every package the environment is built with, so a rebuild pins them all
    assert set(environment_pins()) >= {"transect", "inspect_ai", "inspect_scout", "pandas", "anthropic", "openai"}
