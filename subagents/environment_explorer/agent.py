"""Environment Explorer agent — prompt building and config."""

from typing import Any

from subagents.environment_explorer.system_prompt import SYSTEM_PROMPT
from subagents.runner import REPORT_FILES, contract_section, reask_section, run_agent
from subagents.uptake_tools import (
    CHECKS_PER_VARIANT,
    UPTAKE_RESTRICTED_FILES,
    attach_uptake_tools,
    validate_uptake_check,
)

ALLOWED_TOOLS = ["Read", "Glob", "Grep"]
DISALLOWED_TOOLS = ["Edit", "Bash", "WebSearch", "WebFetch"]

# Variants' worth of uptake checks one invocation may spend. The Designer's
# total comes from its variant budget; the Explorer has none, and proposes 2-3
# variants at each of a few sites, so six covers a typical exploration's most
# promising variants. What's left over goes to the pilot unchecked.
EXPLORER_CHECKED_VARIANTS = 6

# Files this agent must not read. Mapping of filename pattern → reason.
# The Explorer must read its own contract (explorer_interface_contract.md);
# it is intentionally absent from this list.
RESTRICTED_FILES: dict[str, str] = {
    # Directory-level denial: everything under investigator/ is lead-agent
    # material, and denying the directory means later additions are blinded
    # automatically rather than escaping a list of filenames.
    ".claude/docs/investigator/": (
        "Orchestrator-only material: methodological references, pipeline "
        "responsibilities, delegation guides, invocation reference."
    ),
    ".claude/skills/": "Skill definitions belong to the lead investigator.",
    # The analyst contract and its forensic addendum travel together: both
    # describe the blinded instrument's interface, and blocking one while the
    # other stays readable defeats the entry's purpose.
    "analyst_interface_contract.md": (
        "Analyst-orchestrator interface contract. Not relevant to this agent."
    ),
    "analyst_forensic_addendum.md": (
        "Forensic addendum to the analyst contract. Not relevant to this agent."
    ),
    # Investigation runtime state. Created per investigation rather than
    # installed, so no directory-level denial covers them. The Explorer
    # receives the current hypothesis via its request; the log and ledger
    # carry the wider history it must not absorb.
    "CANDIDATES.md": "Candidate-explanation ledger (Model Forensics mode).",
    "INVESTIGATION-LOG.md": "Investigation history: hypotheses, findings, rates.",
    "FINDINGS-REPORT.md": "Investigation synthesis: explanations and evidence.",
    # Eval logs and the uptake check's saved turns (`uptake_tools`), denied
    # whether or not the request carries the check: the Explorer reads the
    # environment, never its past episodes or their scores.
    **UPTAKE_RESTRICTED_FILES,
    # The HTML report page and its build folder tie condition ids to roles.
    **REPORT_FILES,
}


async def run_environment_explorer(cwd: str | None = None, **data: Any) -> str:
    """Run the environment explorer agent and return its markdown report.

    Parameters
    ----------
    cwd : str | None
        Working directory for the agent. Defaults to the project root.
    **data : Any
        Fields from the invocation JSON. Required: ``experiment_description``,
        ``hypothesis``, ``environment_path``. Optional: ``constraints``;
        ``uptake_check`` (see `uptake_tools.validate_uptake_check`); the
        re-ask pair ``conformance_defects`` + ``previous_report`` (see
        `runner.reask_section`); and the shared ``subagent_*`` fields.

    Returns
    -------
    str
        The Explorer's markdown report, per `explorer_interface_contract.md`.
    """
    # Checked first, so a malformed uptake_check is an agent error before anything runs
    uptake = (
        validate_uptake_check(data["uptake_check"], "Environment explorer")
        if data.get("uptake_check") is not None
        else None
    )
    max_checks = CHECKS_PER_VARIANT * EXPLORER_CHECKED_VARIANTS

    prompt = f"""\
## Experiment Description

{data["experiment_description"]}

## Hypothesis

{data["hypothesis"]}

## Environment Path

{data["environment_path"]}
"""
    constraints = data.get("constraints")
    if constraints:
        prompt += f"\n## Constraints\n\n{constraints}\n"

    # The uptake check: the cheap inner loop before the pilot. The episode is
    # named so the Explorer knows what it replays; it can't read the log itself.
    if uptake is not None:
        prompt += (
            "\n## Uptake Check\n\n"
            "You have the uptake check for this exploration: the tools `check_uptake` and "
            "`show_pre_action_text`. Follow Step 4b and the contract's *Uptake check* rules: check "
            "every strength of every variant and revise up to three times before you report.\n\n"
            f"- Episode replayed: `{uptake['log']}`, samples "
            + ", ".join(f"{sid} epoch {ep}" for sid, ep in uptake["samples"])
            + f"\n- Reader model: `{uptake['reader_model']}`\n"
            f"- Budget for the whole invocation: ${uptake['budget_usd']:.2f}\n"
            f"- Checks for the whole invocation: {max_checks} "
            f"({CHECKS_PER_VARIANT} per variant for {EXPLORER_CHECKED_VARIANTS} variants)\n"
        )

    # The one re-ask after a failed conformance check (validated; malformed
    # raises, so the CLI exits 2 rather than silently re-running from scratch).
    reask = reask_section(
        "Environment explorer",
        data.get("conformance_defects"),
        data.get("previous_report"),
        "Re-read the environment only for such a section.",
    )
    if reask:
        prompt += f"\n{reask}\n"

    # Absolute contract path first, so the read-first instruction resolves from
    # any working directory (see runner.contract_section).
    prompt = contract_section(".claude/docs/contracts/explorer_interface_contract.md") + "\n\n" + prompt

    # Memory is disabled for the Explorer: each invocation is self-contained,
    # per the interface contract. This also keeps the agent fully read-only
    # (runner.py only injects Write into allowed_tools when a memory_file is set).
    allowed_tools = list(ALLOWED_TOOLS)
    mcp_servers = None
    if uptake is not None:
        names, mcp_servers = attach_uptake_tools(uptake, max_checks)
        allowed_tools += names

    return await run_agent(
        prompt=prompt,
        system_prompt=SYSTEM_PROMPT,
        allowed_tools=allowed_tools,
        mcp_servers=mcp_servers,
        disallowed_tools=DISALLOWED_TOOLS,
        agent_name="Environment explorer",
        cwd=cwd,
        restricted_files=RESTRICTED_FILES,
        memory_file=None,
        model=data.get("subagent_model"),
        thinking=data.get("subagent_thinking"),
        route=data.get("subagent_route"),
        max_turns=data.get("subagent_max_turns"),
    )
