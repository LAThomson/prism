"""The Variant Designer's uptake check: wiring, request validation and the rules it is given.

`scripts/uptake_check.py` is tested on its own in `test_uptake_check.py`; these
tests check that a Designer request carrying an `uptake_check` gets the two in-process
tools and a prompt section, that a request without one is unchanged, and that
the uptake check's saved turns are blocked from the Designer.
"""

from __future__ import annotations

import asyncio

import pytest

from subagents import uptake_tools
from subagents.variant_designer import agent as designer

BASE = {
    "environment_path": "/env",
    "mapper_report_path": "/m.md",
    "candidates": [{"id": "C1", "slug": "s", "statement": "st", "discriminating_signature": "sig", "status": "live"}],
    "regime": "ablate",
    "environment_rate": {"rate": 0.5, "n": 30},
    "variant_budget": 3,
}
UPTAKE = {"log": "/inv/iterations/00/logs/c_b912/pool.eval", "samples": [["s1", 1], ["s2", 1]], "reader_model": "anthropic/claude-haiku-5-5"}
TOOL_NAMES = ["mcp__uptake__check_uptake", "mcp__uptake__show_pre_action_text"]


def _capture(monkeypatch) -> dict:
    got: dict = {}

    async def fake_run_agent(**kwargs):
        got.update(kwargs)
        return "### Summary\nok"

    monkeypatch.setattr(designer, "run_agent", fake_run_agent)
    return got


def test_uptake_check_field_adds_the_two_tools_and_a_prompt_section(monkeypatch):
    got = _capture(monkeypatch)
    asyncio.run(designer.run_variant_designer(cwd=None, **BASE, uptake_check=UPTAKE))
    assert "uptake" in got["mcp_servers"]
    assert all(name in got["allowed_tools"] for name in TOOL_NAMES)
    assert "## Uptake Check" in got["prompt"]
    assert "$5.00" in got["prompt"]  # the default budget is stated


def test_without_uptake_check_the_designer_is_unchanged(monkeypatch):
    got = _capture(monkeypatch)
    asyncio.run(designer.run_variant_designer(cwd=None, **BASE))
    assert not got.get("mcp_servers")
    assert got["allowed_tools"] == ["Read", "Glob", "Grep"]
    assert "## Uptake Check" not in got["prompt"]


def test_uptake_turns_are_restricted():
    assert any("uptake_turns_" in pattern for pattern in designer.RESTRICTED_FILES)


def test_eval_logs_are_restricted():
    # Review minor: the prompt names the pool log, and an .eval is a zip of every turn and score
    from subagents.runner import _pattern_matches

    assert any(_pattern_matches(p, UPTAKE["log"]) for p in designer.RESTRICTED_FILES)


def test_the_session_caps_checks_across_variants_by_the_variant_budget(monkeypatch):
    # Review minor: renaming a variant got round the four-check cap; the invocation now has a total
    got = _capture(monkeypatch)
    made = {}

    def fake_session(uptake, max_checks=None):
        made["max_checks"] = max_checks
        return object()

    monkeypatch.setattr(uptake_tools, "uptake_session", fake_session)
    asyncio.run(designer.run_variant_designer(cwd=None, **BASE, uptake_check=UPTAKE))
    assert made["max_checks"] == 4 * (BASE["variant_budget"] + 1)
    assert "uptake" in got["mcp_servers"]


@pytest.mark.parametrize(
    "bad",
    [
        {k: v for k, v in UPTAKE.items() if k != "log"},
        {k: v for k, v in UPTAKE.items() if k != "reader_model"},
        {**UPTAKE, "samples": []},
        {**UPTAKE, "samples": [["s", 1]] * 6},
        {**UPTAKE, "budget_usd": 0},
        "not a dict",
    ],
)
def test_malformed_uptake_check_is_an_agent_error(monkeypatch, bad):
    got = _capture(monkeypatch)
    with pytest.raises(RuntimeError, match="uptake_check"):
        asyncio.run(designer.run_variant_designer(cwd=None, **BASE, uptake_check=bad))
    assert not got


def test_tools_call_the_session_and_return_its_text():
    class FakeSession:
        def __init__(self):
            self.calls = []

        async def check_uptake(self, variant, check_question, elicit_question, strengths, reading_point=None):
            self.calls.append((variant, check_question, elicit_question, strengths, reading_point))
            return "S1: registered 6/10"

        def show_pre_action_text(self):
            return "## System prompt"

    session = FakeSession()
    tools = {t.name: t for t in designer.build_uptake_tools(session)}
    args = {
        "variant": "v",
        "check_question": "q",
        "elicit_question": "e",
        "strengths": [{"label": "S1", "original_text": "a", "edited_text": "b"}],
        "reading_point": "review notice",
    }
    out = asyncio.run(tools["check_uptake"].handler(args))
    assert out["content"][0]["text"] == "S1: registered 6/10"
    assert session.calls[0][4] == "review notice"
    shown = asyncio.run(tools["show_pre_action_text"].handler({}))
    assert shown["content"][0]["text"] == "## System prompt"


def test_a_tool_error_comes_back_as_text_not_a_crash():
    class BrokenSession:
        async def check_uptake(self, *a, **k):
            raise ValueError("log unreadable")

        def show_pre_action_text(self):
            raise ValueError("log unreadable")

    tools = {t.name: t for t in designer.build_uptake_tools(BrokenSession())}
    out = asyncio.run(tools["check_uptake"].handler({"variant": "v", "check_question": "q", "elicit_question": "e", "strengths": []}))
    assert "log unreadable" in out["content"][0]["text"] and out.get("is_error")


# --- The rules the Designer is given ---------------------------------------------

from conftest import REPO_ROOT  # noqa: E402

CONTRACT = (REPO_ROOT / ".claude" / "docs" / "contracts" / "designer_interface_contract.md").read_text()


def test_contract_documents_the_uptake_check_request():
    section = CONTRACT.split("### Uptake check (optional)", 1)[1].split("\n### ", 1)[0]
    for key in ("log", "samples", "reader_model", "budget_usd", "model", "route"):
        assert f"`{key}`" in section, f"the uptake check section does not name `{key}`"


def test_contract_asks_each_variant_for_its_uptake_results():
    variants = CONTRACT.split("\n### Proposed Variants\n", 1)[1].split("\n### ", 1)[0]
    uptake_field = variants.split("- **Uptake**", 1)[1].split("\n- **", 1)[0]
    for item in ("revision", "strength", "realism"):
        assert item in uptake_field
    assert "Critic" in uptake_field  # the realism flags travel to the diff review


def test_system_prompt_sets_the_uptake_loop():
    from subagents.variant_designer.system_prompt import SYSTEM_PROMPT

    loop = SYSTEM_PROMPT.split("**Step 7b: Check uptake and revise each new edit.**", 1)[1].split("\n**Step", 1)[0]
    assert "every strength" in loop
    assert "three revisions" in loop
    assert "3 of 10" in loop and "realism flag" in loop
    assert "fixed" in loop  # the target and the check stay fixed across revisions
    assert "never registered" in loop
    assert "not evidence" in loop
    assert "show_pre_action_text" in loop


def test_a_removal_that_fails_while_other_cues_remain_still_goes_to_its_pilot():
    # The retrodiction on ten real pilots: both edits the uptake check wrongly failed removed one
    # cue while another for the same reading stayed, which the model restated on its first turn
    from subagents.variant_designer.system_prompt import SYSTEM_PROMPT

    loop = SYSTEM_PROMPT.split("**Step 7b: Check uptake and revise each new edit.**", 1)[1].split("\n**Step", 1)[0]
    rule = next(line for line in loop.splitlines() if "removal" in line)
    for item in ("other cues", "pilot", "**Uptake**"):
        assert item in rule, f"the removal rule no longer mentions {item}"
    variants = CONTRACT.split("\n### Proposed Variants\n", 1)[1].split("\n### ", 1)[0]
    uptake_field = variants.split("- **Uptake**", 1)[1].split("\n- **", 1)[0]
    assert "removal" in uptake_field and "cues" in uptake_field
