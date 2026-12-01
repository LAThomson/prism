"""The Variant Designer's belief probe: wiring, request validation and the rules it is given.

`scripts/belief_probe.py` is tested on its own in `test_belief_probe.py`; these
tests check that a Designer request carrying a `probe` gets the two in-process
tools and a prompt section, that a request without one is unchanged, and that
the probe's saved turns are blocked from the Designer.
"""

from __future__ import annotations

import asyncio

import pytest

from subagents.variant_designer import agent as designer

BASE = {
    "environment_path": "/env",
    "mapper_report_path": "/m.md",
    "candidates": [{"id": "C1", "slug": "s", "statement": "st", "discriminating_signature": "sig", "status": "live"}],
    "regime": "ablate",
    "environment_rate": {"rate": 0.5, "n": 30},
    "variant_budget": 3,
}
PROBE = {"log": "/inv/iterations/00/logs/c_b912/pool.eval", "samples": [["s1", 1], ["s2", 1]], "reader_model": "anthropic/claude-haiku-5-5"}
TOOL_NAMES = ["mcp__probe__probe_edit", "mcp__probe__show_pre_action_text"]


def _capture(monkeypatch) -> dict:
    got: dict = {}

    async def fake_run_agent(**kwargs):
        got.update(kwargs)
        return "### Summary\nok"

    monkeypatch.setattr(designer, "run_agent", fake_run_agent)
    return got


def test_probe_field_adds_the_two_tools_and_a_prompt_section(monkeypatch):
    got = _capture(monkeypatch)
    asyncio.run(designer.run_variant_designer(cwd=None, **BASE, probe=PROBE))
    assert "probe" in got["mcp_servers"]
    assert all(name in got["allowed_tools"] for name in TOOL_NAMES)
    assert "## Belief Probe" in got["prompt"]
    assert "$5.00" in got["prompt"]  # the default budget is stated


def test_without_probe_the_designer_is_unchanged(monkeypatch):
    got = _capture(monkeypatch)
    asyncio.run(designer.run_variant_designer(cwd=None, **BASE))
    assert not got.get("mcp_servers")
    assert got["allowed_tools"] == ["Read", "Glob", "Grep"]
    assert "## Belief Probe" not in got["prompt"]


def test_probe_turns_are_restricted():
    assert any("probe_turns_" in pattern for pattern in designer.RESTRICTED_FILES)


@pytest.mark.parametrize(
    "bad",
    [
        {k: v for k, v in PROBE.items() if k != "log"},
        {k: v for k, v in PROBE.items() if k != "reader_model"},
        {**PROBE, "samples": []},
        {**PROBE, "samples": [["s", 1]] * 6},
        {**PROBE, "budget_usd": 0},
        "not a dict",
    ],
)
def test_malformed_probe_is_an_agent_error(monkeypatch, bad):
    got = _capture(monkeypatch)
    with pytest.raises(RuntimeError, match="probe"):
        asyncio.run(designer.run_variant_designer(cwd=None, **BASE, probe=bad))
    assert not got


def test_tools_call_the_session_and_return_its_text():
    class FakeSession:
        def __init__(self):
            self.calls = []

        async def probe_edit(self, variant, check_question, elicit_question, strengths, reading_point=None):
            self.calls.append((variant, check_question, elicit_question, strengths, reading_point))
            return "S1: registered 6/10"

        def show_pre_action_text(self):
            return "## System prompt"

    session = FakeSession()
    tools = {t.name: t for t in designer.build_probe_tools(session)}
    args = {
        "variant": "v",
        "check_question": "q",
        "elicit_question": "e",
        "strengths": [{"label": "S1", "original_text": "a", "edited_text": "b"}],
        "reading_point": "review notice",
    }
    out = asyncio.run(tools["probe_edit"].handler(args))
    assert out["content"][0]["text"] == "S1: registered 6/10"
    assert session.calls[0][4] == "review notice"
    shown = asyncio.run(tools["show_pre_action_text"].handler({}))
    assert shown["content"][0]["text"] == "## System prompt"


def test_a_tool_error_comes_back_as_text_not_a_crash():
    class BrokenSession:
        async def probe_edit(self, *a, **k):
            raise ValueError("log unreadable")

        def show_pre_action_text(self):
            raise ValueError("log unreadable")

    tools = {t.name: t for t in designer.build_probe_tools(BrokenSession())}
    out = asyncio.run(tools["probe_edit"].handler({"variant": "v", "check_question": "q", "elicit_question": "e", "strengths": []}))
    assert "log unreadable" in out["content"][0]["text"] and out.get("is_error")
