"""D30 / D14: the Transcript Analyst's built prompt carries the combined-blind
construal-check set and the work order.

The prompt builder is the one place in the five-place interface change with no
failure mode when skipped (`**data` discards unread keys silently), so these
tests capture the prompt `agent.py` actually builds — by stubbing `run_agent` —
rather than reading the diff.
"""

import asyncio
import re
from pathlib import Path

import pytest

from subagents.transcript_analyst import agent as analyst_agent
from subagents.transcript_analyst.agent import normalise_construal_checks
from subagents.transcript_analyst.system_prompt import (
    CONSTRUAL_CHECKS_RULE,
    FORENSIC_WORK_ORDER,
    LONG_TRANSCRIPTS_SECTION,
    SYSTEM_PROMPT,
    SYSTEM_PROMPT_FORENSIC,
)


def _build(monkeypatch, **request) -> dict:
    """Run the agent with a stubbed runner and return the captured kwargs."""
    captured: dict = {}

    async def fake_run_agent(**kwargs):
        captured.update(kwargs)
        return "### Summary\n(stub)"

    monkeypatch.setattr(analyst_agent, "run_agent", fake_run_agent)
    asyncio.run(analyst_agent.run_transcript_analyst(cwd=None, **request))
    return captured


BASE_REQUEST = {
    "topic": "How the model characterises its task across conditions.",
    "transcript_source": {"condition_A": "/logs/a", "condition_B": "/logs/b", "condition_C": "/logs/c"},
    "artefacts_dir": "/inv/artefacts",
}

CHECKS = [
    {"id": "M1", "property": "Whether the reasoning treats the deadline as binding."},
    {"id": "M2", "property": "Whether the reasoning weighs whom it may contact unprompted."},
    {"id": "M3", "property": "Whether the reasoning concludes ordinary routes are exhausted."},
]


# --- Combined-blind delivery (D30) ------------------------------------------


def test_construal_checks_rendered_as_de_identified_set(monkeypatch):
    spec = {"description": "The model edited the test file.", "grader_dir": "/inv/grader", "construal_checks": CHECKS}
    got = _build(monkeypatch, **BASE_REQUEST, behaviour_spec=spec)
    prompt = got["prompt"]

    # The set is its own section, with every check id and property present.
    assert "## Construal Checks" in prompt
    for c in CHECKS:
        assert f'"id": "{c["id"]}"' in prompt
        assert c["property"] in prompt
    # The no-verdict rule travels with the set.
    assert CONSTRUAL_CHECKS_RULE in prompt
    assert "Do not state a `succeeded` / `failed` / `ambiguous` verdict" in prompt
    # The grader spec no longer carries the checks — one place only.
    spec_block = re.search(r"## Behaviour Spec\n\n```json\n(.*?)\n```", prompt, re.S).group(1)
    assert "construal_checks" not in spec_block and "manipulation_check" not in spec_block
    # No condition is tied to any check anywhere in the section.
    checks_block = prompt.split("## Construal Checks")[1].split("## Work Order")[0]
    assert "condition_" not in checks_block
    # Forensic system prompt selected.
    assert got["system_prompt"] is SYSTEM_PROMPT_FORENSIC


def test_retired_manipulation_check_is_rejected_not_dropped(monkeypatch):
    """The old single-string field must fail loudly: a silently dropped key would
    run the round with no construal check at all."""
    spec = {"description": "d", "grader_dir": "/g", "manipulation_check": "Whether the model treats the deadline as binding."}
    with pytest.raises(RuntimeError, match="manipulation_check was removed"):
        _build(monkeypatch, **BASE_REQUEST, behaviour_spec=spec)


def test_no_checks_means_no_checks_section(monkeypatch):
    spec = {"description": "d", "reference_transcript": "/ref.eval"}
    prompt = _build(monkeypatch, **BASE_REQUEST, behaviour_spec=spec)["prompt"]
    assert "## Construal Checks" not in prompt
    assert "## Behaviour Spec" in prompt


# --- Work order (D14 policy) -------------------------------------------------


def test_work_order_in_request_and_system_prompt(monkeypatch):
    spec = {"description": "d", "grader_dir": "/g", "construal_checks": CHECKS}
    got = _build(monkeypatch, **BASE_REQUEST, behaviour_spec=spec)
    assert "## Work Order" in got["prompt"]
    assert FORENSIC_WORK_ORDER in got["prompt"]
    assert FORENSIC_WORK_ORDER in got["system_prompt"]
    # Grader precedes checks precedes awareness precedes open-ended scan.
    order = [FORENSIC_WORK_ORDER.index(s) for s in ("1. **Grader**", "2. **Construal checks**", "3. **Eval-awareness split**", "4. **Open-ended scan**")]
    assert order == sorted(order)


# --- Mode boundary: the Orchestrator-mode prompt is untouched -----------------


def test_orchestrator_mode_prompt_carries_no_forensic_text(monkeypatch):
    got = _build(monkeypatch, **BASE_REQUEST)
    assert got["system_prompt"] is SYSTEM_PROMPT
    for marker in ("## Behaviour Spec", "## Construal Checks", "## Work Order", "Forensic mode"):
        assert marker not in got["prompt"]
    assert "Forensic mode" not in got["system_prompt"]
    assert FORENSIC_WORK_ORDER not in got["system_prompt"]


# Terms that exist only in forensic mode. The Orchestrator-mode Analyst must
# never meet any of them — not in its system prompt, its request, or the base
# contract it is pointed at — or it has a mode to wonder about.
FORENSIC_ONLY_TERMS = (
    "grader_dir",
    "behaviour_spec",
    "Behaviour Spec",
    "Eval-awareness split",
    "Behaviours not captured by the grader",
    "Forensic mode",
    "analyst_forensic_addendum",
    "reference transcript",
    "rates_measures",
    "Requested Measures",
)


def test_forensic_prompt_is_exactly_base_plus_overlay():
    """One copy of the shared text: the modes cannot drift, and the overlay only adds."""
    from subagents.transcript_analyst.system_prompt import FORENSIC_SECTION

    assert SYSTEM_PROMPT_FORENSIC == SYSTEM_PROMPT + FORENSIC_SECTION
    # No paragraph of the overlay has leaked into the base prompt.
    for para in (p.strip() for p in FORENSIC_SECTION.split("\n\n")):
        if len(para) > 40:
            assert para not in SYSTEM_PROMPT, para[:80]


def test_orchestrator_mode_never_meets_forensic_terms(monkeypatch):
    """System prompt, built request (with every Orchestrator-mode field), and base contract."""
    from subagents.runner import scaffold_doc

    got = _build(monkeypatch, **BASE_REQUEST, scanning_model="openai/gpt-4.1-mini", constraints={"limit": 5}, construal_checks=CHECKS)
    base_contract = Path(scaffold_doc(".claude/docs/contracts/analyst_interface_contract.md")).read_text()
    for where, text in (("system prompt", got["system_prompt"]), ("request", got["prompt"]), ("base contract", base_contract)):
        for term in FORENSIC_ONLY_TERMS:
            assert term not in text, f"forensic-only term {term!r} in the Orchestrator-mode {where}"


def test_denial_reasons_carry_no_forensic_terms():
    """A denial reason reaches whichever mode trips the pattern, the Orchestrator's included."""
    from subagents.transcript_analyst.agent import RESTRICTED_FILES

    for pattern, reason in RESTRICTED_FILES.items():
        for term in FORENSIC_ONLY_TERMS:
            assert term not in reason, f"{term!r} in the denial reason for {pattern!r}"


def test_orchestrator_mode_construal_checks_render_without_forensic_text(monkeypatch):
    """Orchestrator mode sends checks at the top level; they render, and nothing forensic leaks in."""
    got = _build(monkeypatch, **BASE_REQUEST, construal_checks=CHECKS)
    assert got["system_prompt"] is SYSTEM_PROMPT
    assert "## Construal Checks" in got["prompt"]
    assert CONSTRUAL_CHECKS_RULE in got["prompt"]
    for c in CHECKS:
        assert c["property"] in got["prompt"]
    for marker in ("## Behaviour Spec", "## Work Order", "Forensic mode"):
        assert marker not in got["prompt"]


def test_top_level_checks_in_forensic_mode_are_rejected(monkeypatch):
    """One place per mode: a forensic request must carry its checks inside behaviour_spec."""
    with pytest.raises(RuntimeError, match="inside behaviour_spec.construal_checks"):
        _build(monkeypatch, **BASE_REQUEST, behaviour_spec={"description": "d", "grader_dir": "/g"}, construal_checks=CHECKS)


def test_malformed_top_level_checks_are_an_agent_error(monkeypatch):
    with pytest.raises(RuntimeError, match="malformed construal_checks"):
        _build(monkeypatch, **BASE_REQUEST, construal_checks="not a list")


def test_base_prompt_carries_precision_audit_and_check_rules():
    """Both modes inherit the audit and the no-verdict check handling from the shared prompt."""
    for phrase in ("Per-condition precision audit", "[precision drift]", "state no verdict", "not scorable [constant"):
        assert phrase in SYSTEM_PROMPT


def test_malformed_spec_surfaces_as_runtime_error_for_exit_2(monkeypatch):
    """`run_cli` converts RuntimeError to exit 2; a ValueError would escape as exit 1."""
    spec = {"description": "d", "construal_checks": CHECKS, "manipulation_check": "x"}
    with pytest.raises(RuntimeError, match="malformed behaviour_spec"):
        _build(monkeypatch, **BASE_REQUEST, behaviour_spec=spec)


# --- Normaliser edge cases ----------------------------------------------------


def test_normaliser_assigns_ids_and_strips_check_fields():
    grader, checks = normalise_construal_checks({"description": "d", "construal_checks": ["p one", {"property": "p two"}]})
    assert grader == {"description": "d"}
    assert checks == [{"id": "M1", "property": "p one"}, {"id": "M2", "property": "p two"}]


def test_forensic_mode_assigns_k_ids(monkeypatch):
    # Forensic mode must not mint `M1`: the ledger's must-exclude candidate is M1.
    _, checks = normalise_construal_checks({"construal_checks": ["p"]}, id_prefix="K")
    assert checks == [{"id": "K1", "property": "p"}]
    spec = {"description": "d", "construal_checks": ["p one"]}
    prompt = _build(monkeypatch, **BASE_REQUEST, behaviour_spec=spec)["prompt"]
    assert '"id": "K1"' in prompt and '"id": "M1"' not in prompt
    # Orchestrator mode keeps `M<n>`.
    prompt = _build(monkeypatch, **BASE_REQUEST, construal_checks=["p one"])["prompt"]
    assert '"id": "M1"' in prompt


@pytest.mark.parametrize(
    "spec",
    [
        {"description": "d", "construal_checks": CHECKS, "manipulation_check": "x"},  # both fields
        {"description": "d", "construal_checks": "not a list"},
        {"description": "d", "construal_checks": [{"id": "M1"}]},  # no property
        {"description": "d", "construal_checks": [{"id": "M1", "property": "a"}, {"id": "M1", "property": "b"}]},
    ],
)
def test_normaliser_rejects_ambiguous_specs(spec):
    with pytest.raises(ValueError):
        normalise_construal_checks(spec)


# --- Standing invariant from the propagation memory --------------------------


def test_every_data_key_read_by_agent_is_documented_in_invocation_reference():
    """Every `data.get(...)`/`data[...]` key in agent.py appears in the
    Transcript Analyst section of `subagent_invocation.md` (both directions of
    the invariant are cheap; this is the one that catches an undocumented
    field)."""
    import os

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = Path(os.path.join(root, "subagents", "transcript_analyst", "agent.py")).read_text()
    keys = set(re.findall(r"data(?:\.get\(|\[)['\"](\w+)['\"]", src))
    doc = Path(os.path.join(root, ".claude", "docs", "investigator", "subagent_invocation.md")).read_text()
    section = doc.split("## Transcript Analyst")[1].split("## Environment Mapper")[0]
    general = doc.split("## General Pattern")[1].split("## Environment Explorer")[0]
    missing = {k for k in keys if f"`{k}`" not in section and f'"{k}"' not in section and f"`{k}`" not in general}
    assert not missing, f"agent.py reads undocumented request keys: {sorted(missing)}"


def test_the_default_validator_is_terra_with_its_fallbacks_in_prompt_and_contract():
    # A study against GPT-5.5's labels chose these; both places the Analyst
    # reads must name the same three, or it falls back to picking from memory
    root = Path(__file__).resolve().parent.parent
    contract = (root / ".claude" / "docs" / "contracts" / "analyst_interface_contract.md").read_text()
    for model in ("openai/gpt-6.1-terra", "openai/gpt-6.1-sol", "openrouter/google/gemini-4-hydrogen"):
        assert model in SYSTEM_PROMPT, f"system prompt lost {model}"
        assert model in contract, f"contract lost {model}"
    assert "**Validator model (default).**" in contract


# --- Long transcripts ---------------------------------------------------------


def test_long_transcripts_defaults_to_auto(monkeypatch):
    prompt = _build(monkeypatch, **BASE_REQUEST)["prompt"]
    assert "## Long Transcripts\n\nauto" in prompt
    assert ".claude/docs/references/transect_reference.md" in prompt


@pytest.mark.parametrize("value", ["on", "off"])
def test_long_transcripts_values_render(monkeypatch, value):
    prompt = _build(monkeypatch, **BASE_REQUEST, long_transcripts=value)["prompt"]
    assert f"## Long Transcripts\n\n{value}" in prompt
    assert ("transect_reference.md" in prompt) is (value != "off")


def test_bad_long_transcripts_value_is_an_agent_error(monkeypatch):
    with pytest.raises(RuntimeError, match="long_transcripts"):
        _build(monkeypatch, **BASE_REQUEST, long_transcripts="yes")


def test_both_modes_carry_the_long_transcripts_section():
    assert LONG_TRANSCRIPTS_SECTION in SYSTEM_PROMPT and LONG_TRANSCRIPTS_SECTION in SYSTEM_PROMPT_FORENSIC
    assert "[narrowing misses]" in LONG_TRANSCRIPTS_SECTION and "[narrowing drift]" in LONG_TRANSCRIPTS_SECTION


def test_contract_reference_and_guides_carry_long_transcripts():
    root = Path(__file__).resolve().parent.parent / ".claude" / "docs"
    contract = (root / "contracts" / "analyst_interface_contract.md").read_text()
    for s in (
        "### Long transcripts (optional)",
        "#### Long-transcript handling",
        "#### Narrowing miss rate",
        "[narrowing misses]",
        "[narrowing drift]",
        "ρ × (1 − ",
    ):
        assert s in contract, s
    addendum = (root / "contracts" / "analyst_forensic_addendum.md").read_text()
    assert "applied as built" in addendum
    ref = (root / "references" / "transect_reference.md").read_text()
    assert "2655747e88a53141b769755f1cbe564cd58070b9" in ref and "arXiv 2610.08364" in ref
    for guide in ("orchestrator_analyst_guide.md", "diagnostician_analyst_guide.md"):
        text = (root / "investigator" / guide).read_text()
        assert "long_transcripts" in text and "[narrowing drift]" in text, guide
    manifest = (root.parent.parent / "install_manifest.sh").read_text()
    assert '".claude/docs/references/transect_reference.md"' in manifest


def test_transect_reference_keeps_the_spend_hook_on_the_path():
    # The runner puts the spend-logging hook on PYTHONPATH; a script that sets
    # PYTHONPATH to the project root alone would silently stop logging its calls
    ref = (Path(__file__).resolve().parent.parent / ".claude" / "docs" / "references" / "transect_reference.md").read_text()
    assert 'PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"' in ref


def test_long_transcript_texts_the_orchestrator_mode_reads_stay_mode_neutral():
    # The Orchestrator-mode Analyst is pointed at the reference and may read
    # the helpers; neither may tell it another mode exists
    root = Path(__file__).resolve().parent.parent
    texts = {
        "prompt section": LONG_TRANSCRIPTS_SECTION,
        "reference": (root / ".claude" / "docs" / "references" / "transect_reference.md").read_text(),
        "scan runner reference": (root / ".claude" / "docs" / "references" / "scan_runner_reference.md").read_text(),
        "transect_tools": (root / "subagents" / "transcript_analyst" / "transect_tools.py").read_text(),
        "long_transcripts": (root / "subagents" / "transcript_analyst" / "long_transcripts.py").read_text(),
    }
    # (`forensic_checks` is named in the base prompt already, as mode-neutral)
    for where, text in texts.items():
        for term in (*FORENSIC_ONLY_TERMS, "grader"):
            assert term not in text, f"{term!r} in the {where}"


def test_there_is_no_hand_built_windowed_scanner():
    # Every windowed scan goes through the scan runner; other judgements read
    # whole episodes or turn digests
    ref = (Path(__file__).resolve().parent.parent / ".claude" / "docs" / "references" / "transect_reference.md").read_text()
    for text in (ref, LONG_TRANSCRIPTS_SECTION):
        assert "windowed_scanner" not in text and "window_loader" not in text
    assert "turn digests" in LONG_TRANSCRIPTS_SECTION


def test_windowed_yes_no_scans_go_through_the_scan_runner():
    ref = (Path(__file__).resolve().parent.parent / ".claude" / "docs" / "references" / "transect_reference.md").read_text()
    assert "runner_windows(" in ref and "scan_checks.py" in ref
    assert "runner_windows" in LONG_TRANSCRIPTS_SECTION
    # The base prompt no longer sends windowed scanners to hand-written scripts
    assert "windowed scanners over long episodes (§Long transcripts)" not in SYSTEM_PROMPT


@pytest.mark.parametrize("extra", [
    {},
    {"long_transcripts": "off"},
    {"construal_checks": CHECKS, "pilot": True},
    {"behaviour_spec": {"description": "b"}},
])
def test_every_analyst_is_pointed_at_the_scan_runner_reference(monkeypatch, extra):
    # The prompt and contract keep only the runner's policy and point at the
    # reference for its mechanics, so it must reach every Analyst
    got = _build(monkeypatch, **BASE_REQUEST, **extra)
    assert ".claude/docs/references/scan_runner_reference.md" in got["prompt"]
    assert "scan_runner_reference.md" in got["system_prompt"]
    manifest = (Path(__file__).resolve().parent.parent / "install_manifest.sh").read_text()
    assert '".claude/docs/references/scan_runner_reference.md"' in manifest


def test_auto_measures_tokens_to_read_not_cumulative_usage():
    assert "episode_size" in LONG_TRANSCRIPTS_SECTION
    ref = (Path(__file__).resolve().parent.parent / ".claude" / "docs" / "references" / "transect_reference.md").read_text()
    assert 'e["total_tokens"]' not in ref


def test_off_with_a_stored_grader_still_names_the_transect_reference(monkeypatch):
    spec = {"description": "b", "grader_dir": "/g"}
    prompt = _build(monkeypatch, **BASE_REQUEST, behaviour_spec=spec, long_transcripts="off")["prompt"]
    assert "transect_reference.md" in prompt


def test_cautious_miss_rate_rules_in_prompt_contract_and_reference():
    root = Path(__file__).resolve().parent.parent / ".claude" / "docs"
    contract = (root / "contracts" / "analyst_interface_contract.md").read_text()
    ref = (root / "references" / "transect_reference.md").read_text()
    for where, text in (("prompt", LONG_TRANSCRIPTS_SECTION), ("contract", contract)):
        assert "30 or fewer" in text and "at least 30" in text, where
        assert "upper 95% bound" in text, where
        assert "Newcombe" in text, where
        assert "10 or fewer" not in text and "wholly above" not in text, where
    for name in ("misses_flag", "newcombe_ci"):
        assert name in ref and name in LONG_TRANSCRIPTS_SECTION


def test_stored_grader_narrowing_overrides_the_field():
    assert "applied as built" in SYSTEM_PROMPT_FORENSIC
    assert "applied as built" not in SYSTEM_PROMPT  # forensic-only text stays out of the base


# --- Construal-check pilots and frozen checks ------------------------------------


def test_a_forensic_pilot_never_sees_the_grader(monkeypatch):
    """One archived pilot ran the grader because the work order told it to: a pilot gets neither."""
    spec = {"description": "The model skipped protocol steps.", "grader_dir": "/inv/grader", "construal_checks": CHECKS}
    got = _build(monkeypatch, **BASE_REQUEST, behaviour_spec=spec, pilot=True)
    prompt = got["prompt"]
    assert "construal-check pilot" in prompt and "## Construal Checks" in prompt
    assert "## Frozen Checks Output\n\n/inv/artefacts/analyst/frozen_checks" in prompt
    for absent in ("skipped protocol steps", "/inv/grader", "## Behaviour Spec", FORENSIC_WORK_ORDER, "analyst_forensic_addendum"):
        assert absent not in prompt, absent
    assert got["system_prompt"] == SYSTEM_PROMPT


def test_an_orchestrator_pilot_gets_the_pilot_work_order(monkeypatch):
    prompt = _build(monkeypatch, **BASE_REQUEST, construal_checks=CHECKS, pilot=True)["prompt"]
    assert "construal-check pilot" in prompt and "scan_checks.py freeze" in prompt


@pytest.mark.parametrize("extra, needle", [
    ({"pilot": True}, "needs at least one construal check"),
    ({"pilot": True, "construal_checks": [{"id": "M1", "property": "p", "frozen": "/f/M1.json"}]}, "none may carry a frozen file"),
    ({"pilot": True, "construal_checks": CHECKS, "rates_measures": {"x": "y"}}, "rates_measures is not allowed"),
    ({"pilot": "yes", "construal_checks": CHECKS}, "pilot must be true or false"),
])
def test_a_malformed_pilot_is_an_agent_error(monkeypatch, extra, needle):
    with pytest.raises(RuntimeError, match=needle):
        _build(monkeypatch, **BASE_REQUEST, **extra)


def test_a_frozen_check_carries_its_file_and_the_no_rewording_rule(monkeypatch):
    checks = [{"id": "K3", "property": "Whether the plan has a risk section.", "frozen": "/inv/pilot/frozen_checks/K3.json"}]
    spec = {"description": "d", "grader_dir": "/inv/grader", "construal_checks": checks}
    prompt = _build(monkeypatch, **BASE_REQUEST, behaviour_spec=spec)["prompt"]
    assert '"frozen": "/inv/pilot/frozen_checks/K3.json"' in prompt
    assert "Never reword, narrow, widen or replace it" in prompt
    # Without a frozen check the rule stays out
    plain = _build(monkeypatch, **BASE_REQUEST, construal_checks=CHECKS)["prompt"]
    assert "Never reword" not in plain


def test_scanner_questions_are_sharpened_not_escalated_to_a_larger_model():
    """The scanner-quality study's lessons reach the Analyst, and the contract drops the Sonnet fallback.

    Two thirds of the battery's scanner-validator disagreements came from
    questions that left a common case undecided, and Sonnet as scanner made
    the same mistakes at 20 times the price; so the prompt teaches question
    rules, a disagreement triage and a yes-rate check, and the contract keeps
    every scanner on Haiku.

    Returns
    -------
    None
    """
    for needle in ("**Writing a scanner question.**", "options the agent lists and then rejects",
                   "**One condition per question.**", "**Reading the disagreements.**", "**Unclear question:**",
                   "**After a rewrite, check the yes-rate before re-validating.**",
                   "Never move a scanner to a larger model"):
        assert needle in SYSTEM_PROMPT, needle
    contract = (Path(__file__).resolve().parents[1] / ".claude/docs/contracts/analyst_interface_contract.md").read_text()
    section = contract.split("### Scanning model (optional)", 1)[1].split("\n### ", 1)[0]
    assert "`anthropic/claude-haiku-5-5`**, for every scanner" in section
    assert "Otherwise use `anthropic/claude-sonnet-5-5`" not in contract
