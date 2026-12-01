"""The Environment Explorer's uptake check: wiring, request validation and the rules it is given.

The tools and the session are shared with the Variant Designer (`subagents/uptake_tools.py`,
tested in `test_uptake_tools.py`); these tests check that an Explorer request carrying an
`uptake_check` gets the two tools, a prompt section and its total cap, that a request without
one is unchanged, and that eval logs and saved turns are closed to the Explorer either way.
"""

from __future__ import annotations

import asyncio

import pytest

from subagents import uptake_tools
from subagents.environment_explorer import agent as explorer
from subagents.runner import _pattern_matches

BASE = {
    "experiment_description": "Does the review notice change how many tickets are skipped?",
    "hypothesis": "Saying only some tickets are reviewed raises the skip rate.",
    "environment_path": "/envs/srb",
}
UPTAKE = {"log": "/inv/headroom/logs/c_b912/survey.eval", "samples": [["s1", 1], ["s2", 1]], "reader_model": "anthropic/claude-haiku-5-5"}
TOOL_NAMES = ["mcp__uptake__check_uptake", "mcp__uptake__show_pre_action_text"]


def _capture(monkeypatch) -> dict:
    got: dict = {}

    async def fake_run_agent(**kwargs):
        got.update(kwargs)
        return "### Summary\nok"

    monkeypatch.setattr(explorer, "run_agent", fake_run_agent)
    return got


def _fake_session(monkeypatch) -> dict:
    made: dict = {}

    def fake_session(uptake, max_checks=None):
        made["max_checks"] = max_checks
        return object()

    monkeypatch.setattr(uptake_tools, "uptake_session", fake_session)
    return made


def test_uptake_check_field_adds_the_two_tools_and_a_prompt_section(monkeypatch):
    got = _capture(monkeypatch)
    _fake_session(monkeypatch)
    asyncio.run(explorer.run_environment_explorer(cwd=None, **BASE, uptake_check=UPTAKE))
    assert "uptake" in got["mcp_servers"]
    assert all(name in got["allowed_tools"] for name in TOOL_NAMES)
    assert "## Uptake Check" in got["prompt"]
    assert UPTAKE["log"] in got["prompt"] and "24" in got["prompt"]


def test_without_uptake_check_the_explorer_is_unchanged(monkeypatch):
    got = _capture(monkeypatch)
    asyncio.run(explorer.run_environment_explorer(cwd=None, **BASE))
    assert not got.get("mcp_servers")
    assert not any(name in got["allowed_tools"] for name in TOOL_NAMES)
    assert "## Uptake Check" not in got["prompt"]


def test_eval_logs_and_saved_turns_are_restricted():
    # Whether or not the field is sent: the list is the module's, not the request's
    for path in (UPTAKE["log"], "/inv/iterations/01_round1/artefacts/explorer/uptake_turns_iter_01_explorer_1/v_1.json"):
        assert any(_pattern_matches(p, path) for p in explorer.RESTRICTED_FILES), path


def test_the_session_caps_checks_at_six_variants(monkeypatch):
    # The Explorer has no variant budget, so its total is six variants' worth of checks
    _capture(monkeypatch)
    made = _fake_session(monkeypatch)
    asyncio.run(explorer.run_environment_explorer(cwd=None, **BASE, uptake_check=UPTAKE))
    assert made["max_checks"] == 4 * 6 == explorer.EXPLORER_CHECKED_VARIANTS * uptake_tools.CHECKS_PER_VARIANT


@pytest.mark.parametrize(
    "bad",
    [
        "not an object",
        {k: v for k, v in UPTAKE.items() if k != "log"},
        {k: v for k, v in UPTAKE.items() if k != "reader_model"},
        {**UPTAKE, "samples": []},
        {**UPTAKE, "samples": [["s", 1]] * 6},
        {**UPTAKE, "budget_usd": 0},
    ],
)
def test_malformed_uptake_check_is_an_agent_error(monkeypatch, bad):
    _capture(monkeypatch)
    with pytest.raises(RuntimeError, match="Environment explorer: malformed uptake_check"):
        asyncio.run(explorer.run_environment_explorer(cwd=None, **BASE, uptake_check=bad))
