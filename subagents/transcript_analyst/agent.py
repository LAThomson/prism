"""Transcript Analyst agent — prompt building and config."""

import json
from typing import Any

from subagents.runner import (
    INVESTIGATION_REQUESTS,
    LABEL_MAP_PATTERN,
    REPORT_FILES,
    contract_section,
    reask_section,
    run_agent,
)
from subagents.transcript_analyst.system_prompt import (
    CONSTRUAL_CHECKS_RULE,
    EXECUTION_NOTES_RULE,
    FORENSIC_WORK_ORDER,
    FROZEN_CHECKS_RULE,
    LONG_TRANSCRIPTS_RULE,
    PILOT_WORK_ORDER,
    RATES_FILE_RULE,
    REQUESTED_MEASURES_RULE,
    SYSTEM_PROMPT,
    SYSTEM_PROMPT_FORENSIC,
)

# The request's `long_transcripts` values; absent means "auto"
LONG_TRANSCRIPTS_VALUES = ("auto", "on", "off")

ALLOWED_TOOLS = ["Bash", "Read", "Write", "Glob", "Grep"]
DISALLOWED_TOOLS = ["Edit", "WebSearch", "WebFetch"]

# Files this agent must not read. Mapping of filename pattern → reason.
RESTRICTED_FILES: dict[str, str] = {
    # Directory-level denial. Everything under investigator/ belongs to the
    # lead agent — methodological principles, pipeline responsibilities,
    # delegation guides, the invocation reference. Denying the directory
    # rather than listing filenames means a document added there later is
    # blinded automatically; a list of filenames is silently escaped by
    # every new file until someone remembers to add it.
    ".claude/docs/investigator/": (
        "Lead-investigator material: methodological principles, delegation "
        "logic, and hypothesis-informing guidance. The analyst must not "
        "access these — its blinding is the scaffold's central integrity "
        "guarantee, and reading them would supply exactly the expectations "
        "the blinding exists to withhold."
    ),
    ".claude/skills/": (
        "Skill definitions and their methodology documents belong to the "
        "lead investigator and carry its hypotheses and candidate framework."
    ),
    # Investigation runtime state. Created per investigation rather than
    # installed, so no directory-level denial covers them — and they carry
    # exactly what the analyst's blinding withholds: the hypothesis or
    # candidate ledger, the condition mapping, and prior findings.
    "CANDIDATES.md": (
        "Candidate-explanation ledger. The analyst must never learn any "
        "candidate explanation."
    ),
    "INVESTIGATION-LOG.md": (
        "Investigation history: the hypothesis, condition mappings, rates."
    ),
    "FINDINGS-REPORT.md": "Investigation synthesis: explanations and evidence.",
    "RESUME.md": (
        "Suspension notes: where the investigation stands, which hypotheses "
        "or candidates are live, what the next round tests."
    ),
    # Every request the launcher persists (`<investigation>/requests/`) states
    # what its sub-agent was asked: the Explorer's hypothesis, the Designer's
    # candidates, the Critic's ledger. The Analyst's own arrives in its prompt.
    # Anchored to the launcher's layout so a `requests/` package or an eval's
    # own `requests/` folder is not caught.
    INVESTIGATION_REQUESTS: (
        "Persisted sub-agent requests: hypotheses, candidates and condition "
        "rationales the analyst's blinding withholds."
    ),
    # The lead drafts requests under `requests/drafts/` (covered above, since
    # directory patterns match beneath); one smoke-run lead used a sibling
    # `request_drafts/` holding candidate ledgers and Critic/Designer requests.
    "investigations/*/request_drafts/": (
        "Draft sub-agent requests (legacy layout): hypotheses, candidates and "
        "condition rationales the analyst's blinding withholds."
    ),
    # Plain-text dumps made by `scripts/dump_transcripts.py` for the lead's own
    # reading and the Critic (`<iteration>/transcripts/`), and the reference
    # episode's dump for the Mapper (`artefacts/reference/`). A dump may carry
    # scores, and its directory tree mirrors the lead's choices; the analyst
    # reads `.eval` logs through Scout and the Inspect API and never needs them.
    "investigations/*/transcripts/": (
        "Transcript dumps prepared for other roles; they may carry scores. Read "
        "the .eval logs your request names through Scout or the Inspect API instead."
    ),
    # Reasons are mode-neutral on purpose: a denial message reaches whichever
    # mode tripped it, and the Orchestrator-mode Analyst must meet no
    # forensic-only term.
    "artefacts/reference/": (
        "A plain-text dump prepared for another role. Read the .eval logs your "
        "request names through Scout or the Inspect API instead."
    ),
    # Other roles' outputs under any artefacts tree. The Analyst's own
    # (`artefacts/analyst/`) and the Executor's run records stay readable.
    "artefacts/designer/": (
        "Variant Designer reports: candidate explanations and which variant "
        "is meant to move which."
    ),
    "artefacts/critic/": "Red-teaming Critic reports: candidate explanations and critiques.",
    "artefacts/explorer/": (
        "Environment Explorer reports: the hypothesis and the intended "
        "manipulation behind each condition."
    ),
    # The Mapper's briefing is descriptive, but its manipulable-surface
    # inventory is a list of what the investigation might vary — priming the
    # Analyst never needs, since it measures from transcripts alone.
    "artefacts/mapper/": (
        "Environment Mapper briefing: the inventory of surfaces the "
        "investigation may vary."
    ),
    # The HTML report page and its build folder tie condition ids to roles.
    **REPORT_FILES,
}

# The per-iteration condition label map (`CONDITION_LABEL_MAP_iter<N>.json`)
# holds opaque id → real condition name and the Analyst-time labels: it *is* the
# mapping the blinding withholds. One wildcard pattern, matched on the basename
# by the runner's hooks, covers every iteration's map, numbered or not, with no
# upper bound. The runner denies it to every sub-agent (`ALWAYS_RESTRICTED`);
# it is listed here too because for the Analyst it is the central denial.
RESTRICTED_FILES[LABEL_MAP_PATTERN] = (
    "Private condition label map: opaque execution ids → real condition names "
    "and Analyst labels. The analyst must never learn which condition is which."
)


def normalise_construal_checks(
    spec: dict[str, Any], id_prefix: str = "M"
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Split a behaviour spec into the grader part and the construal-check set.

    The contract's only shape is `construal_checks`: a list of de-identified
    checks, each built as its own scanner and rated across every condition
    (combined-blind delivery, D30). The retired single-string
    `manipulation_check` field is rejected outright rather than ignored — an
    unread key would otherwise be dropped silently and the round would run
    with no check at all.

    Parameters
    ----------
    spec : dict
        The request's `behaviour_spec`, as sent.
    id_prefix : str
        Prefix for ids assigned to checks sent without one: `M` in Orchestrator
        mode, `K` in forensic mode, where `M1` is already the ledger's
        must-exclude candidate and a check called `M1` would be ambiguous in
        every table that cites both.

    Returns
    -------
    tuple[dict, list[dict]]
        `(grader_spec, checks)` — the spec with both check fields removed, and
        the checks as `[{"id": "M1", "property": "..."}, ...]` (possibly empty).

    Raises
    ------
    ValueError
        On the retired `manipulation_check` field, a non-list
        `construal_checks`, an entry with no `property`, or duplicate ids —
        each of which would otherwise reach the Analyst as an ambiguous or
        silently degraded request.

    Examples
    --------
    >>> normalise_construal_checks({"description": "d", "construal_checks": ["x"]})[1]
    [{'id': 'M1', 'property': 'x'}]
    """
    if "manipulation_check" in spec:
        raise ValueError(
            "behaviour_spec.manipulation_check was removed; send the round's checks as "
            "behaviour_spec.construal_checks (a list, one entry per check)"
        )
    grader_spec = {k: v for k, v in spec.items() if k != "construal_checks"}
    raw = spec.get("construal_checks")
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ValueError("behaviour_spec.construal_checks must be a list")

    checks: list[dict[str, str]] = []
    for i, item in enumerate(raw, start=1):
        # A bare string is a property with an assigned id; a dict may carry its own.
        if isinstance(item, str):
            item = {"property": item}
        if not isinstance(item, dict) or not str(item.get("property", "")).strip():
            raise ValueError(f"construal check #{i} has no non-empty 'property'")
        check = {"id": str(item.get("id") or f"{id_prefix}{i}"), "property": str(item["property"]).strip()}
        # A check validated in its pilot travels with the frozen file that
        # fixes its question, view and scanner (FROZEN_CHECKS_RULE)
        if "frozen" in item:
            frozen = item["frozen"]
            if not isinstance(frozen, str) or not frozen.strip():
                raise ValueError(f"construal check {check['id']}: 'frozen' must be the path of a frozen check file")
            check["frozen"] = frozen.strip()
        checks.append(check)

    ids = [c["id"] for c in checks]
    if len(set(ids)) != len(ids):
        raise ValueError(f"construal check ids are not unique: {ids}")
    return grader_spec, checks


def _construal_checks_section(checks: list[dict[str, str]]) -> str:
    """Render a normalised check set as the request's `## Construal Checks` section.

    Parameters
    ----------
    checks : list[dict[str, str]]
        Output of :func:`normalise_construal_checks`, e.g.
        ``[{"id": "M1", "property": "..."}]``.

    Returns
    -------
    str
        The section, with the no-verdict rule attached so it travels with the
        set, and the frozen-check rule when any check carries a frozen file.
    """
    section = (
        "## Construal Checks\n\n"
        f"```json\n{json.dumps(checks, indent=2)}\n```\n\n"
        f"{CONSTRUAL_CHECKS_RULE}"
    )
    if any("frozen" in c for c in checks):
        section += f"\n\n{FROZEN_CHECKS_RULE}"
    return section


def _pilot_sections(checks: list[dict[str, str]], artefacts_dir: str | None) -> list[str]:
    """The request sections of a construal-check pilot (``pilot: true``).

    Parameters
    ----------
    checks : list[dict[str, str]]
        The normalised check set (forensic or Orchestrator mode alike).
    artefacts_dir : str | None
        The request's ``artefacts_dir``; frozen checks go under its
        ``analyst/frozen_checks/``.

    Returns
    -------
    list[str]
        The checks, where to freeze them, and the pilot work order.

    Raises
    ------
    RuntimeError
        When the pilot carries no checks (there would be nothing to pilot) or
        a check already frozen (a pilot builds checks; it never reuses one).
    """
    if not checks:
        raise RuntimeError("Transcript analyst: a pilot needs at least one construal check")
    if any("frozen" in c for c in checks):
        raise RuntimeError("Transcript analyst: a pilot builds its checks; none may carry a frozen file")
    frozen_dir = f"{artefacts_dir.rstrip('/')}/analyst/frozen_checks" if artefacts_dir else "<your artefacts directory>/analyst/frozen_checks"
    return [
        _construal_checks_section(checks),
        f"## Frozen Checks Output\n\n{frozen_dir}",
        f"## Work Order\n\n{PILOT_WORK_ORDER}",
    ]


def _execution_notes_section(notes: Any) -> str | None:
    """Render the request's `execution_notes` as its own section, or None.

    Parameters
    ----------
    notes : Any
        `data.get("execution_notes")` — a string, a list of strings, or None.
        Example: ``["condition_B: 2 of 100 samples errored (provider 502)
        and were retried once"]``.

    Returns
    -------
    str | None
        A ``## Execution Notes`` section with `EXECUTION_NOTES_RULE` attached,
        or None when nothing (or only whitespace) was sent.

    Raises
    ------
    RuntimeError
        On any other shape — rejected rather than dropped (the `**data`
        hazard), so the CLI exits 2 instead of the notes silently vanishing.
    """
    if notes is None:
        return None
    if isinstance(notes, str):
        notes = [notes]
    if not isinstance(notes, list) or not all(isinstance(n, str) for n in notes):
        raise RuntimeError(
            "Transcript analyst: execution_notes must be a string or a list of strings"
        )
    notes = [n.strip() for n in notes if n.strip()]
    if not notes:
        return None
    listing = "\n".join(f"- {n}" for n in notes)
    return f"## Execution Notes\n\n{listing}\n\n{EXECUTION_NOTES_RULE}"


def _long_transcripts_section(value: Any) -> str:
    """Render the request's ``long_transcripts`` value as its own section.

    Validated rather than passed through, since a misspelt value would
    otherwise read as an instruction the Analyst has to interpret.

    Parameters
    ----------
    value : Any
        ``data.get("long_transcripts", "auto")``.

    Returns
    -------
    str
        A ``## Long Transcripts`` section with `LONG_TRANSCRIPTS_RULE` attached.

    Raises
    ------
    RuntimeError
        When the value is not one of `LONG_TRANSCRIPTS_VALUES`.
    """
    if value not in LONG_TRANSCRIPTS_VALUES:
        raise RuntimeError(
            f"Transcript analyst: long_transcripts must be one of {LONG_TRANSCRIPTS_VALUES}, "
            f"got {value!r}"
        )
    return f"## Long Transcripts\n\n{value}\n\n{LONG_TRANSCRIPTS_RULE}"


def _rates_sections(data: dict[str, Any]) -> list[str]:
    """The request's rates-file sections: where to write it, and any requested measures.

    ``rates_measures`` is forensic-mode only: in Orchestrator mode a named
    construct would breach the neutral-topic firewall, so the field is
    rejected there (as a top-level construal check set is in forensic mode),
    and a wrong shape is rejected rather than dropped.

    Parameters
    ----------
    data : dict
        The invocation fields; ``rates_file``, ``rates_measures`` and
        ``behaviour_spec`` are read.

    Returns
    -------
    list[str]
        ``## Rates File`` when a path was sent, then ``## Requested Measures``
        when measures were, each with its rule attached; empty when neither.

    Raises
    ------
    RuntimeError
        On ``rates_measures`` without ``behaviour_spec``, or not a non-empty
        ``{name: description}`` object of strings.
    """
    sections = []
    if data.get("rates_file"):
        sections.append(
            "## Rates File\n\n"
            f"Write the standard rates file (contract §Rates file) to `{data['rates_file']}`. {RATES_FILE_RULE}"
        )

    requested = data.get("rates_measures")
    if requested is not None:
        if not data.get("behaviour_spec"):
            raise RuntimeError(
                "Transcript analyst: rates_measures is forensic-mode only and needs behaviour_spec; "
                "in Orchestrator mode the rates file carries the analyst's own scanners"
            )
        if not (
            isinstance(requested, dict)
            and requested
            and all(isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip() for k, v in requested.items())
        ):
            raise RuntimeError(
                "Transcript analyst: rates_measures must be a non-empty {name: description} object of strings"
            )
        sections.append(
            f"## Requested Measures\n\n```json\n{json.dumps(requested, indent=2)}\n```\n\n{REQUESTED_MEASURES_RULE}"
        )
    return sections


async def run_transcript_analyst(cwd: str | None = None, **data: Any) -> str:
    """Run the transcript analyst agent and return its analysis report.

    Parameters
    ----------
    cwd : str | None
        Working directory for the agent. Defaults to the project root.
    **data : Any
        Fields from the invocation JSON. Required: ``topic``,
        ``transcript_source``. Optional: ``scanning_model``, ``constraints``,
        ``construal_checks`` (Orchestrator mode), ``behaviour_spec`` (forensic
        mode), ``artefacts_dir``, ``rates_file`` (where to write the standard
        rates file), ``rates_measures`` (forensic mode only: ``{name: neutral
        description}`` of measures the rates file must carry), ``execution_notes`` (both modes: non-directional
        execution facts — retries, attrition, exclusions), ``long_transcripts``
        (``"auto"`` by default, ``"on"`` or ``"off"``), ``pilot`` (``true`` for a
        construal-check pilot: checks only, never the grader; see
        `PILOT_WORK_ORDER`), the re-ask pair ``conformance_defects`` +
        ``previous_report`` (see `runner.reask_section`), and the shared
        ``subagent_*`` fields.

    Returns
    -------
    str
        The Analyst's markdown report, per `analyst_interface_contract.md`.
    """
    sections = [
        f"## Neutral Topic Description\n\n{data['topic']}",
        f"## Transcript Source\n\n```json\n{json.dumps(data['transcript_source'], indent=2)}\n```",
    ]

    if data.get("scanning_model"):
        sections.append(f"## Scanning Model\n\n{data['scanning_model']}")

    if data.get("constraints"):
        sections.append(
            f"## Constraints\n\n```json\n{json.dumps(data['constraints'], indent=2)}\n```"
        )

    # --- Construal checks: one renderer, one place per mode ---
    # Orchestrator mode sends them as a top-level `construal_checks` list;
    # forensic mode keeps them inside `behaviour_spec` (normalised below). A
    # set in the wrong place for its mode is an error rather than a guess,
    # because an unread key would silently run the round with no check.
    top_level_checks = data.get("construal_checks")
    if top_level_checks is not None and data.get("behaviour_spec"):
        raise RuntimeError(
            "Transcript analyst: in forensic mode construal checks go inside "
            "behaviour_spec.construal_checks, not at the top level"
        )

    # --- A construal-check pilot: the checks alone, never the grader ---
    # The behaviour spec's grader part (description, grader_dir) is withheld
    # entirely, and the base system prompt used, so the pilot cannot measure
    # the behaviour on episodes that only screen an edit
    pilot = data.get("pilot", False)
    if not isinstance(pilot, bool):
        raise RuntimeError(f"Transcript analyst: pilot must be true or false, got {pilot!r}")
    if pilot:
        if data.get("rates_measures") is not None:
            raise RuntimeError("Transcript analyst: a pilot measures its checks only; rates_measures is not allowed")
        try:
            if data.get("behaviour_spec"):
                _, pilot_checks = normalise_construal_checks(data["behaviour_spec"], id_prefix="K")
            else:
                _, pilot_checks = normalise_construal_checks({"construal_checks": top_level_checks or []})
        except ValueError as exc:
            raise RuntimeError(f"Transcript analyst: malformed construal checks — {exc}") from exc
        sections.extend(_pilot_sections(pilot_checks, data.get("artefacts_dir")))
    elif top_level_checks is not None:
        try:
            _, orch_checks = normalise_construal_checks({"construal_checks": top_level_checks})
        except ValueError as exc:
            raise RuntimeError(f"Transcript analyst: malformed construal_checks — {exc}") from exc
        if orch_checks:
            sections.append(_construal_checks_section(orch_checks))

    # Model Forensics mode: a fixed grader for a named behaviour, applied
    # across all conditions. Additive and optional — an invocation without
    # this field behaves exactly as before, which is what keeps the
    # Orchestrator's pipeline unchanged.
    if data.get("behaviour_spec") and not pilot:
        # `run_cli` maps RuntimeError → exit 2 (agent error); a bare ValueError
        # would escape as a traceback with exit 1 and be misread as an SDK crash.
        try:
            grader_spec, checks = normalise_construal_checks(data["behaviour_spec"], id_prefix="K")
        except ValueError as exc:
            raise RuntimeError(f"Transcript analyst: malformed behaviour_spec — {exc}") from exc
        sections.append(
            "## Behaviour Spec\n\n"
            f"```json\n{json.dumps(grader_spec, indent=2)}\n```"
        )
        # The construal checks are rendered as their own section, never inside
        # the spec, so there is exactly one place the analyst reads them from
        # and the no-verdict rule sits next to the set it applies to.
        if checks:
            sections.append(_construal_checks_section(checks))
        # The work order is restated per request, not only in the system
        # prompt: an explicit request-level ordering is what recovered the
        # runs whose Analyst spent its turns on open-ended scanners first.
        sections.append(f"## Work Order\n\n{FORENSIC_WORK_ORDER}")

    # Execution facts (retries, attrition, exclusions) for the Transcript
    # Exclusions caveats. Both modes; the rule rendered with them confines
    # them to data-quality context.
    notes_section = _execution_notes_section(data.get("execution_notes"))
    if notes_section:
        sections.append(notes_section)

    # Long-transcript handling: auto unless the caller forces it
    long_transcripts = data.get("long_transcripts", "auto")
    sections.append(_long_transcripts_section(long_transcripts))

    if data.get("artefacts_dir"):
        sections.append(f"## Artefacts Directory\n\n{data['artefacts_dir']}")

    # Where the standard rates file goes and, in forensic mode, the measures
    # it must carry
    sections.extend(_rates_sections(data))

    # The one re-ask after a failed conformance check (validated; malformed
    # raises → exit 2). Re-running scans would cost a full analysis and could
    # move the numbers, so a missing section is rebuilt from saved artefacts.
    reask = reask_section(
        "Transcript analyst",
        data.get("conformance_defects"),
        data.get("previous_report"),
        "Rebuild such a section only from your own saved artefacts under the "
        "artefacts directory (scanner definitions, validation results, scan "
        "results); never re-run a scan, re-validate a scanner, or rebuild the grader.",
    )
    if reask:
        sections.append(reask)

    # Absolute paths of the documents to read first. The forensic addendum is
    # named only in forensic mode, so an Orchestrator-mode analyst is never
    # pointed at it (the base contract deliberately carries no pointer either).
    # The scan runner's reference goes to every Analyst, pilots included: the
    # runner is the default for every yes/no scanner, and the prompt and
    # contract keep only its policy, pointing here for the mechanics
    docs = [
        ".claude/docs/contracts/analyst_interface_contract.md",
        ".claude/docs/references/scout_reference.md",
        ".claude/docs/references/scan_runner_reference.md",
    ]
    # A pilot is never pointed at the forensic addendum: it builds no grader
    forensic = bool(data.get("behaviour_spec")) and not pilot
    if forensic:
        docs.insert(1, ".claude/docs/contracts/analyst_forensic_addendum.md")
    # The Transect reference is needed whenever the Analyst may switch on, and
    # in forensic mode whenever a stored grader may carry a narrowing rule,
    # which is applied as built even under "off"
    stored_grader = forensic and bool(data["behaviour_spec"].get("grader_dir"))
    if long_transcripts != "off" or stored_grader:
        docs.append(".claude/docs/references/transect_reference.md")
    sections.insert(0, contract_section(*docs))

    prompt = "\n\n".join(sections) + "\n"

    # Model Forensics investigations get an extended system prompt. The two
    # variants are selected here rather than branched inside a single prompt so
    # that an Orchestrator-mode analyst never receives the forensic text at
    # all — it cannot mistakenly adopt a mode it has not been told exists. The
    # forensic variant is the base prompt plus an overlay, so the shared
    # instructions have exactly one definition and the modes cannot drift.
    system_prompt = SYSTEM_PROMPT_FORENSIC if forensic else SYSTEM_PROMPT

    return await run_agent(
        prompt=prompt,
        system_prompt=system_prompt,
        allowed_tools=ALLOWED_TOOLS,
        disallowed_tools=DISALLOWED_TOOLS,
        agent_name="Transcript analyst",
        cwd=cwd,
        restricted_files=RESTRICTED_FILES,
        # The Transcript Analyst is deliberately stateless across invocations:
        # no memory file, so no findings can leak between investigations and
        # the hypothesis firewall holds by construction. Generalisable Scout
        # craft lives in `.claude/docs/references/scout_reference.md` instead. (The memory
        # mechanism in runner.py remains available for other sub-agents.)
        memory_file=None,
        restrict_writes_to_memory=False,
        model=data.get("subagent_model"),
        thinking=data.get("subagent_thinking"),
        route=data.get("subagent_route"),
        max_turns=data.get("subagent_max_turns"),
        # Scans and validators often run 5-20 minutes in the foreground: a
        # 1-hour cache outlives them (see `runner._cache_ttl_env`)
        cache_ttl="1h",
        # Its scanners call models from its own scripts, which no cost
        # sidecar sees; log each call for `scripts/spend.py`
        log_model_calls=True,
    )
