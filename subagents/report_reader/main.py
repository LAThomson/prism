"""CLI entry point for the Report Reader agent."""

import os
import sys

# Bootstrap: ensure project root is on sys.path before package imports.
sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from subagents.cli import AgentCLIConfig, run_cli  # noqa: E402
from subagents.report_reader.agent import run_report_reader  # noqa: E402

if __name__ == "__main__":
    run_cli(
        AgentCLIConfig(
            name="Report Reader",
            required_fields=[
                "investigation_path",
                "digest_path",
                "page_path",
                "warnings",
            ],
            directory_field="investigation_path",
            run_fn=run_report_reader,
        )
    )
