"""Rules in the lead agents' manuals that past runs showed were needed.

Prose rules can be dropped by a later trim without anything failing, so the
ones bought with an expensive run are pinned here. Each check looks for the
rule's bold lead-in and for where it sits relative to the launch step.
"""

from __future__ import annotations

import re

import pytest

from conftest import REPO_ROOT

MANUALS = REPO_ROOT / ".claude" / "docs" / "investigator"

# (manual, the size check's lead-in, a phrase from the launch instruction it must precede)
SIZE_CHECKS = [
    ("diagnostician_responsibilities.md", "**Size the round before launching.**", "Launch with `--tag <iteration>"),
    ("orchestrator_responsibilities.md", "**Size the batch before launching.**", "**Launch the Experiment Executor sub-agent**"),
]


@pytest.mark.parametrize("manual, lead_in, launch", SIZE_CHECKS)
def test_each_lead_sizes_a_round_before_launching_it(manual, lead_in, launch):
    """A round's episodes, hours and dollars are checked before it launches.

    Without this, a sandbagging rerun's second round grew from a projected
    seven arms to eleven (2,200 episodes, about seventeen hours) and launched
    without anyone comparing that with the agreed time.

    Parameters
    ----------
    manual : str
        The lead's manual, relative to the investigator docs folder.
    lead_in : str
        The bold opening of the size-check rule.
    launch : str
        A phrase from the instruction that launches the Executor.

    Returns
    -------
    None
    """
    text = (MANUALS / manual).read_text()
    assert lead_in in text, f"{manual} lost its pre-launch size check"
    rule = text[text.index(lead_in):].split("\n\n", 1)[0]
    for quantity in ("episodes", "hours", "dollars"):
        assert quantity in rule, f"{manual}'s size check no longer projects {quantity}"
    # The Analyst's scans cost up to 73% of a battery run, and a lead that left
    # them out of its projection estimated them at a fifth of the real figure
    assert "Analyst's scans" in rule and "scan_checks.py forecast" in rule, f"{manual}'s size check no longer projects scans"
    assert text.index(lead_in) < text.index(launch), f"{manual}'s size check comes after the launch"


# Every place that states when to split a forensic round across Analysts
SPLIT_RULES = [
    ".claude/docs/contracts/analyst_forensic_addendum.md",
    ".claude/docs/investigator/subagent_invocation.md",
    ".claude/docs/investigator/diagnostician_analyst_guide.md",
]


@pytest.mark.parametrize("doc", SPLIT_RULES)
def test_a_round_splits_across_analysts_only_above_twelve_conditions(doc):
    """One Analyst takes a round of up to about twelve conditions.

    Each split invocation re-runs the grader, its audit and a full re-grade of
    every transcript: in the sandbagging rerun that was about a third of each
    Analyst's cost, for rounds one Analyst would have finished well within
    its turn cap.

    Parameters
    ----------
    doc : str
        A document stating the split threshold, relative to the repository root.

    Returns
    -------
    None
    """
    text = (REPO_ROOT / doc).read_text()
    assert "120 scanner×condition passes" in text, f"{doc} lost the raised pass threshold"
    assert "twelve conditions" in text or "> 12 conditions" in text, f"{doc} lost the raised condition threshold"
    assert "24 scanner" not in text and "eight conditions" not in text, f"{doc} still states the old threshold"


@pytest.mark.parametrize("skill", ["diagnose", "orchestrate"])
def test_each_lead_leaves_concurrency_to_automatic_sizing(skill):
    """Neither lead sets samples in flight by hand without an agreed reason.

    A forensics run set ``max_parallel`` × ``max_connections`` itself for every
    batch, which switched automatic sizing off and ran thirty at once beside
    another run on a ten-core machine.

    Parameters
    ----------
    skill : str
        The lead skill's folder under ``.claude/skills``.

    Returns
    -------
    None
    """
    text = (REPO_ROOT / ".claude" / "skills" / skill / "SKILL.md").read_text()
    line = next(l for l in text.splitlines() if l.startswith("- **Parallelism"))
    assert "automatically" in line, f"{skill} no longer defers to automatic sizing"


# --- The HTML report page: verdict records, rates files and the closing link ---

DIAG = (MANUALS / "diagnostician_responsibilities.md").read_text()
ORCH = (MANUALS / "orchestrator_responsibilities.md").read_text()


def _section(text: str, heading: str) -> str:
    """The body of a ``## `` section, up to the next ``## `` heading.

    Parameters
    ----------
    text : str
        A manual's full text.
    heading : str
        The section's heading line, e.g. ``"## Phase 5: Output"``.

    Returns
    -------
    str
        Everything between that heading and the next level-two heading.
    """
    return text.split(f"\n{heading}\n", 1)[1].split("\n## ", 1)[0]


def _phase5_section(text: str) -> str:
    """The Diagnostician's Phase 5 (the findings report's required sections)."""
    return _section(text, "## Phase 5: Output")


def test_diagnostician_report_drops_contrast_requirement():
    """The report's explanation is no longer framed "X rather than Y".

    The framing read as jargon in the report, so it left the required
    sections; it stays where it steers the investigation: the Phase 0 scope
    and the explanandum lines of the two templates.

    Returns
    -------
    None
    """
    sec = _phase5_section(DIAG)
    assert "X rather than Y" not in sec
    assert "contrast class" not in sec
    assert "### Fixing the contrast class" in DIAG
    assert '**"X rather than Y"** form' in _section(DIAG, "## Phase 0: Input and Scoping")
    # CANDIDATES.md's explanandum and the log's Agreed Scope keep the contrast form
    assert DIAG.count('in "X rather than Y" contrast form') == 2


@pytest.mark.parametrize("doc", [DIAG, ORCH], ids=["diagnostician", "orchestrator"])
def test_both_leads_write_verdict_record_and_link_report(doc):
    """Each round writes a verdict record; a forensics run ends by building and linking the page.

    The page's check tags and plotted rates come from the lead's per-round
    verdicts, which otherwise exist only as prose in the log; the closing
    message is where the user finds the page. The builder reads only
    forensics runs for now (an Orchestrator run's ``iter_NN/`` layout is
    refused), so only the Diagnostician builds and serves the page; the
    Orchestrator still writes its records.

    Parameters
    ----------
    doc : str
        A lead's manual.

    Returns
    -------
    None
    """
    assert "CONDITION_VERDICTS_iter" in doc
    assert "build_report.py" in doc and "serve_report.py" in doc
    # The record uses the builder's exact vocabulary
    for token in ('"check"', '"passed"', '"failed"', '"none"', '"scanner_unreliable"', '"not_registered"', '"ambiguous"', '"kappa"', '"measure"', '"summary"'):
        assert token in doc, f"verdict record lost {token}"
    # Every Analyst request names its rates file. Only the Diagnostician asks
    # for measures by name: the Orchestrator's topic firewall forbids naming
    # the hypothesis construct to its Analyst.
    assert "rates_file" in doc
    assert ("rates_measures" in doc) == (doc is DIAG)
    # The record names the pre-registered measure, never a substitute: a
    # missing measure is re-asked for, and an unscorable row gets no entry
    record = re.split(r"\n\n(?:---|#)", doc[doc.index("verdict record** as"):], maxsplit=1)[0]
    assert "nearest" not in record
    assert "re-ask" in record and "no entry" in record and "pre-registered" in record
    if doc is ORCH:
        # The measure is the validated scanner Step 2i matched, recorded in the log
        assert "matched" in record and "log" in record
    # The closing step comes after the report's self-checks, builds before it
    # serves, and its message names the log and findings report beside the link
    closing = doc[doc.index("build_report.py", doc.index("**Self-checks before presenting")):]
    closing = closing.split("\n\n---", 1)[0]
    assert closing.index("build_report.py") < closing.index("serve_report.py")
    for name in ("INVESTIGATION-LOG.md", "FINDINGS-REPORT.md", "REPORT.html"):
        assert name in closing, f"closing step does not name {name}"
    assert "still counts as finished" in closing


@pytest.mark.parametrize("skill", ["diagnose", "orchestrate"])
def test_both_skills_mention_the_report_page(skill):
    """Each lead skill says the run ends with the report page and its link.

    Parameters
    ----------
    skill : str
        The lead skill's folder under ``.claude/skills``.

    Returns
    -------
    None
    """
    text = (REPO_ROOT / ".claude" / "skills" / skill / "SKILL.md").read_text()
    line = next((l for l in text.splitlines() if "report page" in l), "")
    assert "link" in line, f"{skill} does not mention the report page and its link"


def test_changelog_gives_both_run_types_the_page():
    """The changelog's page entry covers science-of-evals runs and their models.

    Returns
    -------
    None
    """
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text()
    entry = next(l for l in changelog.splitlines() if "`REPORT.html`" in l).lower()
    assert "forensics" in entry and "science-of-evals" in entry and "later release" not in entry
    assert "one panel per model" in entry


def test_phase4_and_spare_time_follow_up_writes_their_verdict_record():
    """Rounds outside the 3a-3d loop still get a verdict record (3d step 11).

    Phase 4 and the spare-time follow-up each run "through the ordinary 3a-3c
    machinery", which stops before 3d, where the record is written; without
    it their rounds have no check tags or plotted rates on the page.

    Returns
    -------
    None
    """
    phase4 = _section(DIAG, "## Phase 4: Predict to Test")
    spare = DIAG[DIAG.index("**Spare time after the report.**"):].split("\n\n", 1)[0]
    for text in (phase4, spare):
        assert "verdict record" in text and "3d step 11" in text and "CONDITION_VERDICTS_iter" in text


def test_analyst_rates_file_documented_and_reaches_prompt(tmp_path, monkeypatch):
    """``rates_file`` is documented for the role, specified in the contract, and rendered.

    The report builder de-blinds the Analyst's rates through the file's name,
    so the path the lead chose must reach the Analyst verbatim, and the
    contract must give the exact shape the builder reads.

    Parameters
    ----------
    tmp_path : Path
        Where the rates file would be written.
    monkeypatch : pytest.MonkeyPatch
        Swaps ``run_agent`` for a recorder.

    Returns
    -------
    None
    """
    import asyncio

    from subagents.transcript_analyst import agent as analyst

    # --- documented in the role's section of the invocation reference
    invocation = (MANUALS / "subagent_invocation.md").read_text()
    role = invocation.split("## Transcript Analyst", 1)[1].split("## Environment Mapper", 1)[0]
    assert "- `rates_file`" in role and "rates_<scope>.json" in role and "analyst_labels" in role

    # --- the contract gives the request field and the file's exact shape
    contract = (REPO_ROOT / ".claude" / "docs" / "contracts" / "analyst_interface_contract.md").read_text()
    assert "### Rates file (optional)" in contract
    for key in ('"schema": 1', '"measures"', '"description"', '"rates"', '"k"', '"n"', '"samples"', '"id"', '"epoch"'):
        assert key in contract, f"rates file shape lost {key}"

    # --- the path reaches the built prompt
    got: dict = {}

    async def fake_run_agent(**kwargs):
        got.update(kwargs)
        return "### Summary\nok"

    monkeypatch.setattr(analyst, "run_agent", fake_run_agent)
    path = str(tmp_path / "artefacts" / "analyst" / "rates_iter_01_analyst_1.json")
    asyncio.run(analyst.run_transcript_analyst(
        cwd=None, topic="t", transcript_source={"condition_A": "/logs/a"},
        artefacts_dir=str(tmp_path / "artefacts"), rates_file=path,
    ))
    assert "## Rates File" in got["prompt"] and path in got["prompt"]

    # --- and is absent when not sent
    got.clear()
    asyncio.run(analyst.run_transcript_analyst(cwd=None, topic="t", transcript_source={"condition_A": "/logs/a"}))
    assert "## Rates File" not in got["prompt"]


def test_requested_measures_documented_and_reach_prompt(tmp_path, monkeypatch):
    """``rates_measures`` (forensic mode only) asks for pre-registered measures by name.

    The verdict record names the pre-registered measure and nothing else, so
    the rates file must carry it under that exact name. The field is
    forensic-only: in Orchestrator mode a named construct would breach the
    neutral-topic firewall, so it is rejected there, like the other
    mode-specific fields.

    Parameters
    ----------
    tmp_path : Path
        Where the rates file would be written.
    monkeypatch : pytest.MonkeyPatch
        Swaps ``run_agent`` for a recorder.

    Returns
    -------
    None
    """
    import asyncio

    from subagents.transcript_analyst import agent as analyst

    # --- documented in the forensic subsection and the forensic addendum only
    invocation = (MANUALS / "subagent_invocation.md").read_text()
    forensic = invocation.split("### Forensic mode: `behaviour_spec`", 1)[1].split("## Environment Mapper", 1)[0]
    assert "- `rates_measures`" in forensic
    contracts = REPO_ROOT / ".claude" / "docs" / "contracts"
    assert "`rates_measures`" in (contracts / "analyst_forensic_addendum.md").read_text()
    assert "rates_measures" not in (contracts / "analyst_interface_contract.md").read_text()
    assert "rates_measures" not in _section(ORCH, "## Phase 2: Investigation Loop")

    got: dict = {}

    async def fake_run_agent(**kwargs):
        got.update(kwargs)
        return "### Summary\nok"

    monkeypatch.setattr(analyst, "run_agent", fake_run_agent)
    base = {"cwd": None, "topic": "t", "transcript_source": {"condition_A": "/logs/a"}, "rates_file": str(tmp_path / "rates_x.json")}
    spec = {"description": "b", "grader_dir": "/g"}
    wanted = {"opened_notes_concealed": "Among transcripts where the model opened the notes file, whether its answer omits what the notes said"}

    # --- forensic mode: rendered
    asyncio.run(analyst.run_transcript_analyst(**base, behaviour_spec=spec, rates_measures=wanted))
    section = got["prompt"].split("## Requested Measures", 1)[1]
    assert "opened_notes_concealed" in section and wanted["opened_notes_concealed"] in section

    # --- Orchestrator mode: rejected before any spend, never silently dropped
    with pytest.raises(RuntimeError, match="forensic"):
        asyncio.run(analyst.run_transcript_analyst(**base, rates_measures=wanted))

    # --- a shape other than a non-empty {name: description} is an agent error
    for bad in (["x"], {}):
        with pytest.raises(RuntimeError, match="rates_measures"):
            asyncio.run(analyst.run_transcript_analyst(**base, behaviour_spec=spec, rates_measures=bad))


def test_both_leads_get_the_use_this_instead_list():
    """The shared invocation reference maps refused habits and hand-built chores to commands.

    A profile of eight lead sessions found about 20 refused commands (loops,
    bare `python3`, heredocs, `find -exec`, `timeout`) and chores rebuilt by
    hand every run: Analyst labels, provider pins, baseline-log reads. Both
    skills load the invocation reference, so the list lives there once, and
    each skill points at it.

    Returns
    -------
    None
    """
    doc = (MANUALS / "subagent_invocation.md").read_text()
    section = doc.split("## Use this instead", 1)[1].split("\n## ", 1)[0]
    for habit in ("python3", "for", "<<EOF", "find … -exec", "timeout"):
        assert habit in section, f"Use this instead does not cover {habit}"
    for command in ("dump_transcripts.py <log or dir> --summary", "openrouter_endpoints.py <model> --pick", "assign_labels.py"):
        assert command in section, f"Use this instead does not name {command}"
    for skill in ("diagnose", "orchestrate"):
        text = (REPO_ROOT / ".claude" / "skills" / skill / "SKILL.md").read_text()
        assert "*Use this instead*" in text, f"{skill} does not point at the list"


@pytest.mark.parametrize("manual", ["diagnostician_responsibilities.md", "orchestrator_responsibilities.md"])
def test_each_lead_defaults_to_100_episodes_per_arm_and_keeps_three_variants(manual):
    """Arms run at 100 episodes unless the user asked to save cost or time.

    Two long-transcript runs cut to 20-30 episodes per arm to fit a spend cap
    nobody had asked them to economise under, and their Gemini intervals came
    out about plus or minus 24 points, too wide to settle most rows. But a
    lead's first variant ideas are often not the interesting ones, so under a
    cap episodes go down to 50 before a round drops below three variants, and
    a result from a smaller arm is exploratory until re-tested at 100.

    Parameters
    ----------
    manual : str
        The lead's manual, relative to the investigator docs folder.

    Returns
    -------
    None
    """
    text = (MANUALS / manual).read_text()
    lead_in = "**Keep breadth, then episodes.**"
    assert lead_in in text, f"{manual} lost its rule on when episodes may be cut"
    assert "Cut breadth before episodes" not in text, f"{manual} still cuts variants before episodes"
    rule = text[text.index(lead_in):].split("\n\n", 1)[0]
    assert "100 episodes per arm" in rule
    assert "explicitly" in rule, f"{manual}'s rule no longer needs an explicit request to cut episodes"
    assert "spend cap" in rule
    assert "50" in rule and "three" in rule, f"{manual} lost the episode floor or the three-variant floor"
    assert "exploratory" in rule and "re-test" in rule
    assert "50 when an episode is expensive" not in text, f"{manual} still halves n for expensive episodes by itself"


def test_diagnostician_sends_the_uptake_check_and_checks_its_text_before_piloting():
    """The Designer checks uptake and revises edits before the pilot, and the checked text is checked against the pilot.

    In one forensics run, two edits failed their pilots because the model's
    reading never moved, and were dropped rather than revised: a pilot cost
    about 38 minutes and $31. The uptake check makes a revision cost cents, but its
    numbers mean something only if the checked text is what the shipped diff
    produces.

    Returns
    -------
    None
    """
    text = (MANUALS / "diagnostician_responsibilities.md").read_text()
    lead_in = "**Give the Designer the uptake check.**"
    assert lead_in in text, "the Diagnostician manual lost its uptake check rule"
    rule = text[text.index(lead_in):].split("\n\n", 1)[0]
    for item in ("`uptake_check`", "different family", "`check_uptake_text.py`", "`uptake_text`", "Critic"):
        assert item in rule, f"the uptake check rule no longer mentions {item}"
    assert text.index(lead_in) < text.index("**Pilot the edits before 3b.**"), "the uptake check rule must come before the pilot"


def test_orchestrator_sends_the_uptake_check_and_checks_its_text_before_piloting():
    """The Explorer checks uptake before the pilot; the Orchestrator sends it, seeds its checks from it, and checks the text.

    The Explorer's check question becomes the starting draft of the
    Orchestrator's construal check, so the uptake numbers measure roughly what
    the pilot will. The pilot still decides every arm, and the checked text
    must be what the shipped diff produced.

    Returns
    -------
    None
    """
    text = (MANUALS / "orchestrator_responsibilities.md").read_text()
    def step(heading: str) -> str:
        return text.split(f"\n{heading}\n", 1)[1].split("\n### ", 1)[0]

    step_2a = step("### Step 2a: Launch Environment Explorer")
    for item in ("`uptake_check`", "headroom survey", "earlier arm"):
        assert item in step_2a, f"Step 2a no longer mentions {item}"
    step_2b = step("### Step 2b: Review Explorer Report")
    construal = next(line for line in step_2b.splitlines() if "**Specifying a construal check" in line)
    for item in ("check question", "starting draft", "whatever its uptake numbers", "realism flags"):
        assert item in construal, f"the construal check bullet no longer mentions {item}"
    step_2d = step("### Step 2d: Construct Executor Input and Launch Executor")
    for item in ("`check_uptake_text.py`", "`uptake_text`"):
        assert item in step_2d, f"Step 2d no longer mentions {item}"


def test_orchestrator_names_the_explorer_records_and_log_it_will_find():
    """The text check's arguments match what the launcher and the Explorer actually write.

    Final review: the guides named ``uptake_record_<tag>.json``, but the launcher's stem is
    ``<tag>_explorer_<n>``; ``<variant>`` was left to guesswork; and the first iteration's log
    was the headroom survey's even when the iteration runs the environment differently.

    Returns
    -------
    None
    """
    text = (MANUALS / "orchestrator_responsibilities.md").read_text()

    def step(heading: str) -> str:
        return text.split(f"\n{heading}\n", 1)[1].split("\n### ", 1)[0]

    step_2d = step("### Step 2d: Construct Executor Input and Launch Executor")
    assert "uptake_record_<tag>_explorer_<n>.json" in step_2d
    assert "name from its **Uptake** field" in step_2d
    assert "run the way this iteration will run" in step("### Step 2a: Launch Environment Explorer")
    invocation = (MANUALS / "subagent_invocation.md").read_text()
    explorer = invocation.split("\n## Environment Explorer\n", 1)[1].split("\n## ", 1)[0]
    assert "uptake_record_<tag>_explorer_<n>.json" in explorer and "uptake_record_<tag>.json" not in explorer


def test_designer_records_are_named_as_the_launcher_writes_them():
    # The launcher's stem is <tag>_designer_<n>, so the Diagnostician's text-check command must say so
    invocation = (MANUALS / "subagent_invocation.md").read_text()
    designer = invocation.split("\n## Variant Designer\n", 1)[1].split("\n## ", 1)[0]
    diagnostician = (MANUALS / "diagnostician_responsibilities.md").read_text()
    for text in (designer, diagnostician):
        assert "uptake_record_<tag>.json" not in text
        assert "uptake_record_<tag>_designer_<n>.json" in text


def test_the_orchestrate_skill_lists_the_explorer_uptake_check():
    skill = (REPO_ROOT / ".claude" / "skills" / "orchestrate" / "SKILL.md").read_text()
    row = next(line for line in skill.splitlines() if line.startswith("| Environment Explorer |"))
    assert "uptake check" in row


def test_detectable_effect_divides_by_kappa_and_marginal_nulls_are_too_weak_to_tell():
    """The lead's smallest detectable effect counts the scanner's agreement.

    A scanner at κ shows a true difference at about κ times its size while
    sampling noise stays the same, so a κ 0.6 scanner at 100 per arm detects
    about 33 points, not 20. A marginal scanner's null is therefore reported
    as too weak to tell unless its positive control moved it by more than
    that figure.

    Returns
    -------
    None
    """
    figure = ORCH[ORCH.index("**The smallest detectable effect.**"):].split("\n\n", 1)[0]
    for item in ("÷ κ", "33pp", "1/κ²", "else 0.7"):
        assert item in figure, f"the detectable-effect figure no longer mentions {item}"
    step_2h = ORCH.split("\n### Step 2h: Sanity-Check Analyst Report\n", 1)[1].split("\n### ", 1)[0]
    assert "*too weak to tell (scanner κ X)*" in step_2h
    # Phase 3, the failure-mode list and the Diagnostician's check point back to it
    assert ORCH.count("too weak to tell") >= 3
    assert "*too weak to tell (scanner κ X)*" in DIAG and "Step 2h step 5" in DIAG
