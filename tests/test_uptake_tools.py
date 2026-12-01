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
