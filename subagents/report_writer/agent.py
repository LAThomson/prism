"""Report Writer agent — prompt building and config."""

from typing import Any

from subagents.report_writer.system_prompt import SYSTEM_PROMPT
from subagents.runner import INVESTIGATION_REQUESTS, contract_section, reask_section, run_agent, scaffold_doc

# The figure menu and how to use it, embedded in every prompt: a Writer told
# to read it only "before adding a chart" never learns what the menu offers,
# so it never adds one.
FIGURE_GUIDE = ".claude/docs/references/report_figure_guide.md"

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
        ``digest_path``, ``example_path``. Optional: ``reader_notes_path`` (the
        revision pass), the re-ask pair ``conformance_defects`` +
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

    prompt = f"""\
## Investigation

{data["investigation_path"]}

Source material: `FINDINGS-REPORT.md`, `INVESTIGATION-LOG.md` and the dumped
transcripts under `artefacts/report/transcripts/`, all inside that folder.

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
"""

    # The revision pass: the builder re-launches the Writer once with the cold
    # reader's notes.
    notes = data.get("reader_notes_path")
    if notes:
        prompt += f"""
## Revision pass

A cold reader read your first page and reported what it found: `{notes}`.
Read it, then emit the whole page source again with the points you agree with
fixed. Check each point against the run's files before acting on it; leave a
point alone if it is wrong, and do not re-write the page for its own sake.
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
