"""Report Reader agent — prompt building and config."""

from typing import Any

from subagents.report_reader.system_prompt import SYSTEM_PROMPT
from subagents.report_writer.agent import RESTRICTED_FILES as WRITER_RESTRICTED_FILES
from subagents.report_writer.agent import read_embedded
from subagents.runner import contract_section, run_agent

ALLOWED_TOOLS = ["Read", "Glob", "Grep"]
DISALLOWED_TOOLS = ["Edit", "Write", "Bash", "WebSearch", "WebFetch"]

# The same denials as the Writer: no lead manuals, no persisted requests (the
# runner adds the label map and verdicts). The Reader is the Writer's cold
# check, so it must not see anything the Writer could not.
RESTRICTED_FILES: dict[str, str] = dict(WRITER_RESTRICTED_FILES)


async def run_report_reader(cwd: str | None = None, **data: Any) -> str:
    """Run the report reader agent and return its review of the page.

    Parameters
    ----------
    cwd : str | None
        Working directory for the agent. Defaults to the project root.
    **data : Any
        Fields from the invocation JSON. Required: ``investigation_path``,
        ``digest_path``, ``page_path`` (the draft page), ``warnings`` (every
        warning the builder's checks raised on it). Optional: the
        shared ``subagent_model`` / ``subagent_thinking`` / ``subagent_route`` /
        ``subagent_max_turns`` infrastructure fields.

    Returns
    -------
    str
        The Reader's markdown review, per `report_reader_interface_contract.md`.
    """
    digest = read_embedded(data["digest_path"], "digest_path")

    # An empty list is a real answer ("nothing unmatched"), so it is stated
    # rather than left as a blank section.
    warnings = data["warnings"]
    listing = "\n".join(f"- {w}" for w in warnings) if warnings else "None."

    prompt = f"""\
## Page

Read this page first, top to bottom, as a reader would: `{data["page_path"]}`

## Investigation

{data["investigation_path"]}

The run's files: `FINDINGS-REPORT.md`, `INVESTIGATION-LOG.md` and the dumped
transcripts under `artefacts/report/transcripts/`. Use them to check the page,
not to read around it.

## Run Digest

```json
{digest}
```

## Builder Warnings

Every warning the builder's checks raised on the page: mostly figures in its
prose that match no figure in the run, and also any claim referred to by
number or prose stating a final answer an excerpt's log contradicts. Some
figures are legitimately outside the data (a date, a pass mark); check each
warning against the run's files.

{listing}
"""

    prompt = (
        contract_section(
            ".claude/docs/contracts/report_reader_interface_contract.md",
            ".claude/docs/references/report_reader_feedback.md",
        )
        + "\n\n"
        + prompt
    )

    return await run_agent(
        prompt=prompt,
        system_prompt=SYSTEM_PROMPT,
        allowed_tools=ALLOWED_TOOLS,
        disallowed_tools=DISALLOWED_TOOLS,
        agent_name="Report reader",
        cwd=cwd,
        restricted_files=RESTRICTED_FILES,
        memory_file=None,
        model=data.get("subagent_model"),
        thinking=data.get("subagent_thinking"),
        route=data.get("subagent_route"),
        max_turns=data.get("subagent_max_turns"),
    )
