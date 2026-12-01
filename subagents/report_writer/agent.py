"""Report Writer agent — prompt building and config."""

import json
import os
from typing import Any

from subagents.report_writer.system_prompt import SYSTEM_PROMPT
from subagents.runner import INVESTIGATION_REQUESTS, contract_section, reask_section, run_agent, scaffold_doc

# The figure menu and how to use it, embedded in every prompt: a Writer told
# to read it only "before adding a chart" never learns what the menu offers,
# so it never adds one.
FIGURE_GUIDE = ".claude/docs/references/report_figure_guide.md"

# The sentence-level style rules, shared with the line editor and the cold
# reader so all three hold the page to one standard; embedded for the same
# reason as the guide.
STYLE_GUIDE = ".claude/docs/references/report_style.md"

ALLOWED_TOOLS = ["Read", "Glob", "Grep"]
DISALLOWED_TOOLS = ["Edit", "Write", "Bash", "WebSearch", "WebFetch"]

# Files this agent must not read. The runner adds the condition label map and
# the verdict records for every role; the digest in the prompt is the
# de-blinded view of both, which is the only way the Writer learns which
# condition is which. The Writer may read the findings report, the log and the
# dumped transcripts: they are its source material.
RESTRICTED_FILES: dict[str, str] = {
    ".claude/docs/investigator/": (
        "Lead-agent material. The Writer describes the run for a reader; it "
        "does not take on the lead's framework or its vocabulary."
    ),
    INVESTIGATION_REQUESTS: (
        "The launcher's persisted requests carry the lead's hypotheses and "
        "drafts. The page reports what the run found, not what it expected."
    ),
}


# The Writer's re-ask is not a heading fix: the defects are the builder's
# errors in specific blocks of the page, found when it filled and checked it.
REASK_FRAMING = (
    "This is a re-ask (the builder allows up to two per writing pass). The "
    "report builder filled and "
    "checked your previous page source and found the errors listed below, each "
    "in a specific block or line. Fix each one at its block: correct a wrong "
    "condition or sample id or a `find` phrase from the run digest and the "
    "run's transcripts, and replace a bare figure typed in prose with the "
    "right value block. A defect starting \"length:\" names a part longer than "
    "its size: cut that part to within its limit by removing or shortening "
    "sentences, adding nothing. Leave the rest of the page unchanged: do not "
    "re-write the page. Emit the whole page source again, beginning with "
    "`### Page source`."
)


SOE_NOTE = """
## This Is A Science-Of-Evals Run

The worked example is a forensics page: an explanation of one model's
behaviour, tested by editing its environment. This run instead tested
hypotheses about what drives a behaviour (or an eval's score) across
conditions. Keep the page's frame, sizes and blocks, read this way:

- **Claims are the hypotheses the run tested,** one card each, headed by what
  the evidence says about the hypothesis. A hypothesis no condition tested
  belongs in Next steps, not a card.
- **Its edits are the run's conditions**: each treatment condition is an
  environment changed in one respect from its iteration's control, and a
  positive control is a condition expected to move the measure, run to show
  the measure can move. "Round" is the run's iteration.
- **The setting quotes the eval,** as a forensics page quotes its environment:
  `<env-quote>` the lines the results turn on (the prompt or message the
  conditions change, the scoring rule), from the files in the Setting And
  Edits section, even where they are code.
- **No noise band** where no unmodified run has a measure (the
  digest's `noise_points_by_measure` lacks it): say once, in the results
  intro, that the plots show no band and why, rather than describing one.
"""

SOE_MODELS_NOTE = """
**Several models.** Every condition ran on each of these models: {models}.
The digest lists each condition once per model, as a cell `<cid>@<model>`
with its own rates, control and noise band; models are never pooled.
- A `<claim cond="c_xxxx">` names the condition (no `@`): its card then shows
  one dot plot per model, each against that model's own control.
- Every other block that names a condition (value blocks, quotes, charts)
  names a cell: `<v k="rate" cond="c_xxxx@<model>"/>`,
  `<excerpt sample="c_xxxx@<model>/<sample id>/<epoch>" ...>`. A
  `<v k="noise"/>` needs a `cond` naming any cell on the model whose band it is.
- Name each model once in `<labels>` with `<l model="<model>">Haiku 4.5</l>`,
  and each condition once with `<l cond="c_xxxx">` (no `@`); its cells share
  the name.
- The round chart draws one panel per model, under one legend and one rate
  axis. Say how each model behaved
  where they differ; never report one model's result as the run's.
"""


def _run_shape(digest: str) -> tuple[str, list[str]]:
    """The run's type and models, from the digest's JSON.

    Parameters
    ----------
    digest : str
        The digest file's text.

    Returns
    -------
    tuple[str, list[str]]
        (``run_type``, ``models``); ``("forensics", [])`` when the digest
        predates those fields or is not JSON.
    """
    try:
        facts = json.loads(digest)
    except ValueError:
        return "forensics", []
    return facts.get("run_type", "forensics"), list(facts.get("models") or [])


def _optional_file(path: str) -> str:
    """A file's text, or an empty string when it is missing or unreadable.

    Parameters
    ----------
    path : str
        The file.

    Returns
    -------
    str
        The text, or ``""``: a run without the file still gets a prompt.
    """
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def read_embedded(path: str, field: str) -> str:
    """Read a file whose content goes into the prompt.

    Parameters
    ----------
    path : str
        Path from the request.
    field : str
        The request field it came from, named in the error.

    Returns
    -------
    str
        The file's text.

    Raises
    ------
    RuntimeError
        If the file cannot be read, so the CLI exits 2 before any spend.
    """
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError as exc:
        raise RuntimeError(f"Report writer: cannot read {field} ({path}): {exc}") from exc


async def run_report_writer(cwd: str | None = None, **data: Any) -> str:
    """Run the report writer agent and return its page source.

    Parameters
    ----------
    cwd : str | None
        Working directory for the agent. Defaults to the project root.
    **data : Any
        Fields from the invocation JSON. Required: ``investigation_path``,
        ``digest_path``, ``example_path``. Optional: ``setting_path`` (the
        environment and edits view), ``reader_notes_path`` and
        ``page_source_path`` (the revision pass: the notes and the draft's
        source, both embedded), the re-ask pair ``conformance_defects`` +
        ``previous_report`` (see `runner.reask_section`), and the shared
        ``subagent_model`` / ``subagent_thinking`` / ``subagent_route`` /
        ``subagent_max_turns`` infrastructure fields.

    Returns
    -------
    str
        ``### Page source`` followed by the page body, per
        `report_writer_interface_contract.md`.
    """
    # The digest and the worked example go into the prompt itself, not behind a
    # path: the digest is the Writer's only de-blinded view of the run, and the
    # example is the markup it copies the shape of.
    digest = read_embedded(data["digest_path"], "digest_path")
    example = read_embedded(data["example_path"], "example_path")
    guide = read_embedded(scaffold_doc(FIGURE_GUIDE), "figure guide")
    style = read_embedded(scaffold_doc(STYLE_GUIDE), "style rules")
    # Every Writer opened these first, a turn per file, each turn re-reading
    # the whole conversation; in the request they cost one read.
    findings = _optional_file(os.path.join(data["investigation_path"], "FINDINGS-REPORT.md"))
    setting = read_embedded(data["setting_path"], "setting_path") if data.get("setting_path") else ""

    prompt = f"""\
## Investigation

{data["investigation_path"]}

Source material: `FINDINGS-REPORT.md` (below), `INVESTIGATION-LOG.md` and the
dumped transcripts under `artefacts/report/transcripts/`, all inside that
folder. Everything below is already in front of you: open the log and the
transcripts for what it doesn't cover, such as finding excerpts.
"""
    if findings:
        prompt += f"""
## Findings Report

The lead's full markdown report of the run.

{findings}
"""
    if setting:
        prompt += f"""
## Setting And Edits

The unmodified environment's text files, then each edit's change as a diff
against what it was compared with. Take `env-quote` and `edit-text` phrases
from here.

{setting}
"""
    prompt += f"""

## Run Digest

The run's conditions, rates, verdicts, noise band, cost and sample ids, with
real condition names. Use these condition ids in block attributes.

```json
{digest}
```

## Worked Example Page

A page source in the block form, for a different run. Copy its shape and its
markup for cards, folds and next steps, not its content.

```html
{example}
```

## Figure Guide

The figures you can add with `<chart>`, when each earns its place, each
kind's attributes and limits, and how to caption it.

{guide}

## Style Rules

The standard for every sentence on the page.

{style}
"""

    # A science-of-evals run keeps the same page, with its own vocabulary and,
    # often, several models; the worked example is a forensics page, so the
    # differences are spelt out here.
    run_type, models = _run_shape(digest)
    if run_type == "science-of-evals":
        prompt += SOE_NOTE
        if models:
            prompt += SOE_MODELS_NOTE.format(models=", ".join(f"`{m}`" for m in models))

    # The revision pass: the builder re-launches the Writer once with the cold
    # reader's notes.
    notes = data.get("reader_notes_path")
    if notes:
        notes_text = read_embedded(notes, "reader_notes_path")
        prompt += f"""
## Revision pass

A cold reader read your first page and reported what it found (`{notes}`,
below). Emit the whole page source again with the points you agree with
fixed. Check each point against the run's files before acting on it; leave a
point alone if it is wrong, and do not re-write the page for its own sake.

### The cold reader's notes

{notes_text}
"""
        if data.get("page_source_path"):
            own = read_embedded(data["page_source_path"], "page_source_path")
            prompt += f"""
### Your first page's source

The page the notes are about, exactly as you wrote it. Start from this.

```html
{own}
```
"""

    # A re-ask after the builder rejected the reply (a missing `### Page
    # source` heading, unclosed blocks, a bad id); up to two per writing pass.
    # A malformed re-ask raises.
    reask = reask_section(
        "Report writer",
        data.get("conformance_defects"),
        data.get("previous_report"),
        "",
        framing=REASK_FRAMING,
    )
    if reask:
        prompt += f"\n{reask}\n"

    prompt = contract_section(".claude/docs/contracts/report_writer_interface_contract.md") + "\n\n" + prompt

    return await run_agent(
        prompt=prompt,
        system_prompt=SYSTEM_PROMPT,
        allowed_tools=ALLOWED_TOOLS,
        disallowed_tools=DISALLOWED_TOOLS,
        agent_name="Report writer",
        cwd=cwd,
        restricted_files=RESTRICTED_FILES,
        memory_file=None,
        model=data.get("subagent_model"),
        thinking=data.get("subagent_thinking"),
        route=data.get("subagent_route"),
        max_turns=data.get("subagent_max_turns"),
    )
