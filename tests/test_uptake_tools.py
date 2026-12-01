"""The uptake check's tool plumbing, shared by the Variant Designer and the Environment Explorer.

`scripts/uptake_check.py` is tested on its own in `test_uptake_check.py`, and each
agent's wiring in its own file; these tests pin what the two agents share.
"""

from __future__ import annotations

import pytest

from subagents import uptake_tools
from subagents.runner import _pattern_matches


def test_validate_names_the_calling_agent():
    with pytest.raises(RuntimeError, match="Environment explorer: malformed uptake_check"):
        uptake_tools.validate_uptake_check({"log": "x.eval"}, "Environment explorer")


def test_checks_per_variant_has_one_source():
    import uptake_check  # on the path once uptake_tools is imported

    assert uptake_tools.CHECKS_PER_VARIANT == uptake_check.MAX_CHECKS_PER_VARIANT == 4


def test_restricted_entries_cover_eval_logs_and_saved_turns():
    patterns = uptake_tools.UPTAKE_RESTRICTED_FILES
    for path in (
        "/inv/iterations/00/logs/c_b912/pool.eval",
        "/inv/artefacts/explorer/uptake_turns_iter_01_explorer_1/v_1.json",
    ):
        assert any(_pattern_matches(p, path) for p in patterns), path


def test_the_check_cap_is_stated_from_one_constant():
    # The cap appeared in five places; the tool description now takes it from the constant, and
    # the prompts' words are pinned to it here
    from subagents.variant_designer.system_prompt import SYSTEM_PROMPT

    tools = {t.name: t for t in uptake_tools.build_uptake_tools(object())}
    assert f"At most {uptake_tools.CHECKS_PER_VARIANT} checks per variant" in tools["check_uptake"].description
    words = {4: "four"}[uptake_tools.CHECKS_PER_VARIANT]
    assert f"({words} checks in all)" in SYSTEM_PROMPT


def test_the_explorer_cap_is_stated_from_its_constants():
    # The Explorer's prompt repeats the per-variant cap, and its contract and invocation guide
    # state the total; all must follow the constants
    from conftest import REPO_ROOT
    from subagents.environment_explorer import agent as explorer
    from subagents.environment_explorer.system_prompt import SYSTEM_PROMPT

    words = {4: "four"}[uptake_tools.CHECKS_PER_VARIANT]
    assert f"({words} checks in all)" in SYSTEM_PROMPT
    total = str(uptake_tools.CHECKS_PER_VARIANT * explorer.EXPLORER_CHECKED_VARIANTS)
    contract = (REPO_ROOT / ".claude/docs/contracts/explorer_interface_contract.md").read_text()
    invocation = (REPO_ROOT / ".claude/docs/investigator/subagent_invocation.md").read_text()
    explorer_section = invocation.split("\n## Environment Explorer\n", 1)[1].split("\n## ", 1)[0]
    for text in (contract, explorer_section):
        assert f"{total} checks in all" in text
