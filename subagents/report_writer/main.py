"""CLI entry point for the Report Writer agent."""

import os
import sys

# Bootstrap: ensure project root is on sys.path before package imports.
sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from subagents.cli import AgentCLIConfig, run_cli  # noqa: E402
from subagents.report_writer.agent import run_report_writer  # noqa: E402

if __name__ == "__main__":
    run_cli(
        AgentCLIConfig(
            name="Report Writer",
            required_fields=[
                "investigation_path",
                "digest_path",
                "example_path",
            ],
            directory_field="investigation_path",
            run_fn=run_report_writer,
        )
    )
