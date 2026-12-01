"""Report Line Editor agent — prompt building and config."""

from typing import Any

from subagents.report_line_editor.system_prompt import SYSTEM_PROMPT
from subagents.report_writer.agent import RESTRICTED_FILES as WRITER_RESTRICTED_FILES
from subagents.report_writer.agent import read_embedded
from subagents.runner import contract_section, run_agent

ALLOWED_TOOLS = ["Read", "Glob", "Grep"]
DISALLOWED_TOOLS = ["Edit", "Write", "Bash", "WebSearch", "WebFetch"]

# The same denials as the Writer (no lead manuals, no persisted requests; the
# runner adds the label map and verdicts). The editor needs none of the run's
# files: it judges the opening as a newcomer who has seen nothing else.
RESTRICTED_FILES: dict[str, str] = dict(WRITER_RESTRICTED_FILES)


async def run_report_line_editor(cwd: str | None = None, **data: Any) -> str:
    """Run the report line editor and return its sentence-level rewrites.

    Parameters
    ----------
    cwd : str | None
        Working directory for the agent. Defaults to the project root.
    **data : Any
        Fields from the invocation JSON. Required: ``investigation_path``,
        ``opening_path`` (the builder's view of the page's opening, each part
        as read and as source), ``warnings`` (the builder's length warnings on
        those parts). Optional: the shared ``subagent_model`` /
        ``subagent_thinking`` / ``subagent_route`` / ``subagent_max_turns``
        infrastructure fields.

    Returns
    -------
    str
        The editor's reply, per `report_line_editor_interface_contract.md`:
        an ``### Edits`` heading over a fenced JSON list.
    """
    opening = read_embedded(data["opening_path"], "opening_path")

    # An empty list is a real answer, so it is stated rather than left blank.
    warnings = data["warnings"]
    listing = "\n".join(f"- {w}" for w in warnings) if warnings else "None."

    prompt = f"""\
## Investigation

{data["investigation_path"]}

Named for the record only: you do not read the run's files.

## The opening

Each part in page order, as a reader sees it and, where it differs, as the
page source your edits must copy from.

{opening}

## Length warnings

The build script's warnings on these parts; your edits to a listed part must
bring it within size.

{listing}
"""

    prompt = (
        contract_section(
            ".claude/docs/contracts/report_line_editor_interface_contract.md",
            ".claude/docs/references/report_style.md",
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
        agent_name="Report line editor",
        cwd=cwd,
        restricted_files=RESTRICTED_FILES,
        memory_file=None,
        model=data.get("subagent_model"),
        thinking=data.get("subagent_thinking"),
        route=data.get("subagent_route"),
        max_turns=data.get("subagent_max_turns"),
    )
