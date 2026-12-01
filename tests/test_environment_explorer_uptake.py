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


# --- The rules the Explorer is given ---------------------------------------------

from conftest import REPO_ROOT  # noqa: E402

CONTRACT = (REPO_ROOT / ".claude" / "docs" / "contracts" / "explorer_interface_contract.md").read_text()
STEP = "**Step 4b: Check uptake and revise each new variant.**"


def _loop() -> str:
    from subagents.environment_explorer.system_prompt import SYSTEM_PROMPT

    return SYSTEM_PROMPT.split(STEP, 1)[1].split("\n**Step", 1)[0]


def test_system_prompt_sets_the_uptake_loop():
    loop = _loop()
    for item in (
        "every strength",
        "three revisions",
        "3 of 10",
        "realism flag",
        "could come out negative",  # the check question is a construal check the Orchestrator starts from
        "elicit_question",
        "reading_point",
        "unchecked",
        "not evidence",
        "show_pre_action_text",
    ):
        assert item in loop, f"Step 4b no longer mentions {item}"


def test_a_removal_that_fails_while_other_cues_remain_still_goes_to_its_pilot():
    # The retrodiction on ten real pilots: both edits the uptake check wrongly failed removed one
    # cue while another for the same reading stayed, which the model restated on its first turn
    rule = next(line for line in _loop().splitlines() if "removal" in line)
    for item in ("other cues", "pilot", "**Uptake**"):
        assert item in rule, f"the removal rule no longer mentions {item}"


def test_each_variant_is_checked_and_reported_under_a_unique_name():
    # Final review: the check keys its cap and its record by the `variant` argument, and the
    # text check looks strengths up by that name and label. Explorer variants had no name, so
    # "A" at two sites would share a cap and overwrite each other's record.
    naming = next(line for line in _loop().splitlines() if "unique across the whole report" in line)
    assert "`variant`" in naming and "`S1`" in naming
    sites = CONTRACT.split("\n### Modification Sites\n", 1)[1].split("\n### ", 1)[0]
    assert "unique across the whole report" in sites.split("- **Variants**", 1)[1].split("\n- **", 1)[0]
    uptake_field = sites.split("- **Uptake**", 1)[1].split("\n- **", 1)[0]
    assert "its name" in uptake_field


def test_contract_documents_the_uptake_check_request():
    section = CONTRACT.split("### Uptake check (optional)", 1)[1].split("\n### ", 1)[0]
    for key in ("log", "samples", "reader_model", "budget_usd", "model", "route"):
        assert f"`{key}`" in section, f"the uptake check section does not name `{key}`"


def test_contract_asks_each_variant_for_its_uptake_results():
    sites = CONTRACT.split("\n### Modification Sites\n", 1)[1].split("\n### ", 1)[0]
    uptake_field = sites.split("- **Uptake**", 1)[1].split("\n- **", 1)[0]
    for item in ("check question", "elicit", "reading point", "revision", "realism", "orchestrator"):
        assert item in uptake_field, f"the Uptake field no longer mentions {item}"
