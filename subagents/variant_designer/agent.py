"""Variant Designer agent — prompt building and config."""

import json
from typing import Any

from subagents.runner import REPORT_FILES, contract_section, reask_section, run_agent
from subagents.variant_designer.system_prompt import SYSTEM_PROMPT

ALLOWED_TOOLS = ["Read", "Glob", "Grep"]
DISALLOWED_TOOLS = ["Edit", "Bash", "WebSearch", "WebFetch"]

# Files this agent must not read. Mapping of filename pattern → reason.
# The Designer must read its own contract (designer_interface_contract.md) and
# the Mapper's briefing; both are intentionally absent from this list. It does
# receive the candidate explanations — it cannot separate what it cannot see —
# but not the framework for adjudicating between them, because an agent that
# has absorbed the elimination rules starts designing for the verdict it
# expects rather than for the comparison it was asked to make possible.
RESTRICTED_FILES: dict[str, str] = {
    # Directory-level denial: everything under investigator/ is lead-agent
    # material, so documents added there later are blinded automatically
    # rather than escaping a list of filenames.
    ".claude/docs/investigator/": (
        "Diagnostician-only material: methodological principles, pipeline "
        "responsibilities, delegation guides. The Designer separates "
        "candidates; it does not adjudicate between them."
    ),
    ".claude/skills/": (
        "Skill definitions and their methodology documents carry the "
        "Diagnostician's framework for ranking and retiring candidates."
    ),
    # The analyst contract and its forensic addendum travel together: both
    # describe the blinded instrument's interface, and blocking one while the
    # other stays readable defeats the entry's purpose.
    "analyst_interface_contract.md": (
        "Analyst-Diagnostician interface contract. Not relevant to this agent."
    ),
    "analyst_forensic_addendum.md": (
        "Forensic addendum to the analyst contract. Not relevant to this agent."
    ),
    # Investigation runtime state. These are created per investigation rather
    # than installed, so no directory-level denial covers them. The Designer's
    # request fields (environment_delta, variations_tried, environment_rate)
    # deliberately strip outcomes; these files carry the outcomes.
    "CANDIDATES.md": (
        "Full candidate ledger with history and evidence. The Designer "
        "receives live candidates via its request, never the ledger."
    ),
    "INVESTIGATION-LOG.md": "Iteration history with rates and prediction outcomes.",
    "FINDINGS-REPORT.md": "Investigation synthesis: explanations and evidence.",
    # Whole role directories rather than report filenames: the launcher names
    # every output per invocation (`report_<tag>_<role>_<n>.md`), and the
    # Executor's run records and the Analyst's scan artefacts carry the same
    # outcomes as their reports.
    "artefacts/executor/": (
        "Past execution reports and run records. The Designer receives no run history."
    ),
    "artefacts/analyst/": (
        "Past measurement reports and scan artefacts with rates. A Designer that "
        "has seen which edits moved rates designs toward repeating them."
    ),
    # The uptake check saves every turn it sampled beside the Designer's own
    # report, for audit. Those turns can show the graded behaviour itself, so
    # the Designer sees only the check's counts.
    "uptake_turns_*/": (
        "The uptake check's sampled turns, kept for audit. The check returns "
        "counts and realism flags only; the turns could show outcomes."
    ),
    # Every eval log, the uptake check's own episode log included: its prompt names
    # that path, and an .eval is a zip holding every turn and score.
    "*.eval": (
        "Eval logs hold every turn and score of past episodes. The Designer "
        "receives no run history; the uptake check reads its episode for you."
    ),
    # The HTML report page and its build folder tie condition ids to roles.
    **REPORT_FILES,
}

# The uptake check's two in-process tools, as the agent sees them.
UPTAKE_SERVER = "uptake"
UPTAKE_TOOL_NAMES = [f"mcp__{UPTAKE_SERVER}__check_uptake", f"mcp__{UPTAKE_SERVER}__show_pre_action_text"]
# Most episodes an uptake check may fall back through, and the default spend allowed.
UPTAKE_MAX_SAMPLES = 5
UPTAKE_DEFAULT_BUDGET_USD = 5.0
# Checks per variant (the first and three revisions); matches the uptake check's own
# per-variant cap and sets the invocation's total with the variant budget.
CHECKS_PER_VARIANT = 4


def validate_uptake_check(uptake: Any) -> dict[str, Any]:
    """Check a request's ``uptake_check`` object and fill its defaults.

    Parameters
    ----------
    uptake : Any
        The request's ``uptake_check`` field, e.g. ``{"log": "<pool .eval>",
        "samples": [["s1", 1]], "reader_model": "anthropic/claude-haiku-5-5"}``,
        optionally with ``budget_usd``, ``model`` and ``route``.

    Returns
    -------
    dict
        The uptake check with ``budget_usd`` filled and ``samples`` as tuples.

    Raises
    ------
    RuntimeError
        On any malformed field, so the CLI exits as an agent error before any
        model is called.
    """
    def bad(why: str) -> RuntimeError:
        return RuntimeError(f"Variant designer: malformed uptake_check: {why}")

    if not isinstance(uptake, dict):
        raise bad("must be an object")
    for key in ("log", "reader_model"):
        if not isinstance(uptake.get(key), str) or not uptake[key]:
            raise bad(f"`{key}` must be a non-empty string")
    samples = uptake.get("samples")
    if not isinstance(samples, list) or not 1 <= len(samples) <= UPTAKE_MAX_SAMPLES:
        raise bad(f"`samples` must list 1 to {UPTAKE_MAX_SAMPLES} [sample id, epoch] pairs")
    if not all(isinstance(s, (list, tuple)) and len(s) == 2 for s in samples):
        raise bad("each sample must be a [sample id, epoch] pair")
    budget = uptake.get("budget_usd", UPTAKE_DEFAULT_BUDGET_USD)
    if isinstance(budget, bool) or not isinstance(budget, (int, float)) or budget <= 0:
        raise bad("`budget_usd` must be a positive number")
    return {**uptake, "samples": [(s[0], int(s[1])) for s in samples], "budget_usd": float(budget)}


def build_uptake_tools(session: Any) -> list[Any]:
    """The uptake check's two tools, bound to one session.

    Parameters
    ----------
    session : uptake_check.UptakeSession
        The invocation's uptake session (or a stand-in with the same two
        methods).

    Returns
    -------
    list[SdkMcpTool]
        ``check_uptake`` and ``show_pre_action_text``. A failure inside either
        comes back to the agent as an error message rather than ending the
        invocation.
    """
    from claude_agent_sdk import tool

    def text(body: str, error: bool = False) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": body}], **({"is_error": True} if error else {})}

    @tool(
        "check_uptake",
        "Check uptake of one variant's strengths: replay the episode to where the model reads the original "
        "text (or a later marker), sample its next turn under each strength and unedited, and "
        "return reader counts, test-awareness counts and blind realism flags. Never returns the "
        "sampled turns. At most four checks per variant.",
        {
            "type": "object",
            "properties": {
                "variant": {"type": "string"},
                "check_question": {"type": "string"},
                "elicit_question": {"type": "string"},
                "strengths": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "label": {"type": "string"},
                            "original_text": {"type": "string"},
                            "edited_text": {"type": "string"},
                        },
                        "required": ["label", "original_text", "edited_text"],
                    },
                },
                "reading_point": {"type": ["string", "null"]},
            },
            "required": ["variant", "check_question", "elicit_question", "strengths"],
        },
    )
    async def check_uptake(args: dict[str, Any]) -> dict[str, Any]:
        try:
            return text(
                await session.check_uptake(
                    args["variant"],
                    args["check_question"],
                    args["elicit_question"],
                    args["strengths"],
                    reading_point=args.get("reading_point"),
                )
            )
        except Exception as exc:  # an uptake check failure is the Designer's information, not a crash
            return text(f"The uptake check failed: {type(exc).__name__}: {exc}", error=True)

    @tool(
        "show_pre_action_text",
        "Show the text the model reads before its first action in the uptake check's episode: the "
        "system prompt, the first user message and the tool descriptions. Use it to copy "
        "original_text exactly as the model reads it.",
        {"type": "object", "properties": {}},
    )
    async def show_pre_action_text(_args: dict[str, Any]) -> dict[str, Any]:
        try:
            return text(session.show_pre_action_text())
        except Exception as exc:
            return text(f"Could not read the episode: {type(exc).__name__}: {exc}", error=True)

    return [check_uptake, show_pre_action_text]


def _uptake_session(uptake: dict[str, Any], max_checks: int | None = None) -> Any:
    """An `uptake_check.UptakeSession` for this invocation, records beside its cost sidecar.

    Parameters
    ----------
    uptake : dict
        The validated ``uptake_check`` request field.
    max_checks : int | None
        Checks allowed across all variants, so a renamed variant can't get
        round its own cap.

    Returns
    -------
    uptake_check.UptakeSession
        One session for the whole invocation.
    """
    import os
    import sys

    from subagents.runner import SCAFFOLD_ROOT

    # `scripts/` is not a package; the uptake check also imports `spend` from there
    scripts = os.path.join(SCAFFOLD_ROOT, "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import uptake_check

    return uptake_check.UptakeSession(
        uptake["log"],
        uptake["samples"],
        reader_model=uptake["reader_model"],
        budget_usd=uptake["budget_usd"],
        frozen_model=uptake.get("model"),
        frozen_route=uptake.get("route"),
        max_checks=max_checks,
    )


async def run_variant_designer(cwd: str | None = None, **data: Any) -> str:
    """Run the variant designer agent and return its markdown design report.

    Parameters
    ----------
    cwd : str | None
        Working directory for the agent. Defaults to the project root.
    **data : Any
        Fields from the invocation JSON. Required: ``mapper_report_path``,
        ``environment_path``, ``candidates``, ``regime``, ``environment_rate``,
        ``variant_budget``. Optional: ``environment_delta``,
        ``variations_tried``, ``elimination_targets``, ``constraints``, ``uptake_check``, the
        re-ask pair ``conformance_defects`` + ``previous_report`` (see
        `runner.reask_section`), and the shared ``subagent_model`` /
        ``subagent_thinking`` / ``subagent_route`` infrastructure fields.

    Returns
    -------
    str
        The Designer's markdown report, per `designer_interface_contract.md`.
    """
    # Checked first, so a malformed uptake_check is an agent error before anything runs
    uptake = validate_uptake_check(data["uptake_check"]) if data.get("uptake_check") is not None else None

    # The Mapper's briefing is passed by path rather than inlined so the
    # Designer reads the full report — the surface inventory's coupling column
    # and the pipeline model are both load-bearing and both easy to lose in a
    # summary.
    prompt = f"""\
## Environment Path

{data["environment_path"]}

## Mapper Briefing

Read the Mapper's briefing in full before designing anything: \
`{data["mapper_report_path"]}`
"""

    # Present only when the supplied environment is a derived variant rather
    # than a fresh copy of the original. Without it the Designer meets a
    # mismatch between the Mapper's map and the tree it is holding, and the
    # readings available to it — stale map, broken environment — would have it
    # report the investigation's own manipulation as an environment defect.
    # Outcomes are deliberately absent: the changes are needed for coherence,
    # their effects would bias the Designer toward edits that already worked.
    environment_delta = data.get("environment_delta")
    if environment_delta:
        prompt += (
            "\n## Environment Delta\n\n"
            "The environment above is **not** a fresh copy of the original eval. "
            "The Mapper's briefing describes the original, so its file locations "
            "are against that tree, not this one. These modifications have "
            "already been applied here:\n\n"
            f"```json\n{json.dumps(environment_delta, indent=2)}\n```\n"
        )

    prompt += f"""
## Candidate Explanations

```json
{json.dumps(data["candidates"], indent=2)}
```
"""

    # Ground already covered, outcomes stripped for the same reason. Broader
    # than the delta: it includes variations from branches this environment
    # does not descend from.
    variations_tried = data.get("variations_tried")
    if variations_tried:
        prompt += (
            "\n## Variations Already Tried\n\n"
            "Across all rounds and branches of this investigation. Re-proposing "
            "one of these is permitted, but say why re-testing it in the current "
            "environment is discriminating:\n\n"
            f"```json\n{json.dumps(variations_tried, indent=2)}\n```\n"
        )

    prompt += f"""
## Regime

{data["regime"]}

## Environment Rate

The measured rate of the target behaviour in the environment supplied above.

```json
{json.dumps(data["environment_rate"], indent=2)}
```

## Variant Budget

{data["variant_budget"]}
"""

    # Present only when the Diagnostician intends to retire a candidate on
    # absence of evidence this round. It is what triggers the positive-control
    # obligation, so it must be rendered — an unrendered field would leave the
    # contract requiring controls the Designer was never told to build.
    elimination_targets = data.get("elimination_targets")
    if elimination_targets:
        prompt += (
            "\n## Elimination Targets\n\n"
            "The Diagnostician intends to retire these candidates on *absence* of "
            "evidence this round. Supply a positive-control variant for each, per "
            "the contract:\n\n"
            + "\n".join(f"- `{c}`" for c in elimination_targets)
            + "\n"
        )

    constraints = data.get("constraints")
    if constraints:
        prompt += f"\n## Constraints\n\n{constraints}\n"

    # The uptake check: the cheap inner loop before the pilot. The episode is
    # named so the Designer knows what it replays; it can't read the log itself.
    if uptake is not None:
        prompt += (
            "\n## Uptake Check\n\n"
            "You have the uptake check for this round: the tools `check_uptake` and "
            "`show_pre_action_text`. Follow the contract's *Uptake check* rules: check every "
            "strength of every new edit and revise up to three times before you report.\n\n"
            f"- Episode replayed: `{uptake['log']}`, samples "
            + ", ".join(f"{sid} epoch {ep}" for sid, ep in uptake["samples"])
            + f"\n- Reader model: `{uptake['reader_model']}`\n"
            f"- Budget for the whole invocation: ${uptake['budget_usd']:.2f}\n"
        )

    # The one re-ask after a failed conformance check (validated; malformed
    # raises, so the CLI exits 2 rather than silently re-running from scratch).
    # Re-designing would change the variants, so the diffs are carried over.
    reask = reask_section(
        "Variant designer",
        data.get("conformance_defects"),
        data.get("previous_report"),
        "Keep every proposed variant and its diff exactly as proposed; do not re-design.",
    )
    if reask:
        prompt += f"\n{reask}\n"

    # Absolute contract path first, so the read-first instruction resolves from
    # any working directory (see runner.contract_section).
    prompt = contract_section(".claude/docs/contracts/designer_interface_contract.md") + "\n\n" + prompt

    # Memory is disabled: each design round is self-contained, per the
    # contract. Continuity across rounds arrives through the candidate ledger
    # and the `constraints` field, both supplied by the Diagnostician. This
    # also keeps the agent fully read-only (runner.py only injects Write into
    # allowed_tools when a memory_file is set).
    # The uptake check's tools run in this process, bound to one session for the
    # whole invocation, so its revision count, control cache and budget hold
    # across calls.
    allowed_tools = list(ALLOWED_TOOLS)
    mcp_servers = None
    if uptake is not None:
        from claude_agent_sdk import create_sdk_mcp_server

        # Every variant in the budget plus one for a positive control, each with its own four
        max_checks = CHECKS_PER_VARIANT * (int(data["variant_budget"]) + 1)
        session = _uptake_session(uptake, max_checks=max_checks)
        server = create_sdk_mcp_server(UPTAKE_SERVER, tools=build_uptake_tools(session))
        mcp_servers = {UPTAKE_SERVER: server}
        allowed_tools += UPTAKE_TOOL_NAMES

    return await run_agent(
        prompt=prompt,
        system_prompt=SYSTEM_PROMPT,
        allowed_tools=allowed_tools,
        mcp_servers=mcp_servers,
        disallowed_tools=DISALLOWED_TOOLS,
        agent_name="Variant designer",
        cwd=cwd,
        restricted_files=RESTRICTED_FILES,
        memory_file=None,
        model=data.get("subagent_model"),
        thinking=data.get("subagent_thinking"),
        route=data.get("subagent_route"),
        max_turns=data.get("subagent_max_turns"),
    )
