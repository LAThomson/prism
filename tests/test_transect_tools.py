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
from inspect_ai.model import ModelOutput, get_model  # noqa: E402
from inspect_ai.solver import generate, use_tools  # noqa: E402
from inspect_ai.tool import tool  # noqa: E402
from inspect_scout import TranscriptContent, transcripts_from  # noqa: E402
from transect.scan_status import ScanError  # noqa: E402

from subagents.transcript_analyst.transect_tools import (  # noqa: E402
    environment_pins,
    episode_table,
    export_timeline,
    scan_exclusions,
    structural_scan,
    turn_index,
    window_loader,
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
    assert len(first.messages) == 4 and first.metadata == {"window": [0, 1]}
    assert first.transcript_id == f"{tid}:window-0-1"
    # turn 60: the last tool result, then the final answer
    assert [m.role for m in last.messages] == ["tool", "assistant"]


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
    p = export_timeline(res, tid, "cond_a", [{"turn": 10, "message_index": 21, "label": "q"}], str(tmp_path))
    t = json.loads(p.read_text())
    assert t["quotes"][0]["position"] == f"turn 10 of {N_TURNS}"
    assert len(t["turns"]) == N_TURNS and t["phases"] is None


def test_environment_pins_names_transect():
    assert set(environment_pins()) >= {"transect", "inspect_ai", "inspect_scout", "pandas"}
