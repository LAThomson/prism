#!/usr/bin/env python3
"""Check that a probed strength's text really reached the agent in its pilot.

The Variant Designer's belief probe tests each strength by swapping the
Designer's own rendering of it (`edited_text`, the text the model should read)
into a recorded episode. The pilot runs the shipped diff instead, which is
often code that builds the prompt at run time. If the two disagree, the
probe's numbers describe an edit that never ran. This check reads the pilot
cell's logs and confirms the edited text appears in the agent's input (its
messages or tool descriptions) in every episode.

Only the agent's model-call inputs are read; scores are never printed.

Usage
-----
::

    uv run python scripts/check_probe_text.py <probe_record.json> <variant> <strength> <pilot .eval or dir>

Prints ``matched (k of k episodes)`` or ``mismatch: the edited text reached
the agent in j of k episodes: "<first 80 characters>"``. Exit codes: ``0``
matched; ``1`` mismatch; ``2`` usage error (unknown variant or strength, no
logs).
"""

from __future__ import annotations

import glob
import json
import os
import sys

from belief_probe import _agent_calls, _pattern, _reads


def _log_paths(target: str) -> list[str]:
    """Every ``.eval`` file at or under a path."""
    if os.path.isdir(target):
        return sorted(glob.glob(os.path.join(target, "**", "*.eval"), recursive=True))
    return [target] if os.path.isfile(target) else []


def episodes_reached(log_paths: list[str], edited_text: str) -> tuple[int, int]:
    """Count the episodes whose agent read the edited text.

    Parameters
    ----------
    log_paths : list[str]
        The pilot cell's ``.eval`` logs.
    edited_text : str
        The probed strength's text as the model should read it.

    Returns
    -------
    tuple[int, int]
        ``(reached, episodes)``, e.g. ``(3, 3)``.
    """
    from inspect_ai.log import read_eval_log

    pattern = _pattern(edited_text)
    reached = episodes = 0
    for path in log_paths:
        log = read_eval_log(path, resolve_attachments=True)
        for sample in log.samples or []:
            episodes += 1
            reached += any(_reads(event, pattern) for _i, event in _agent_calls(sample))
    return reached, episodes


def main(argv: list[str] | None = None) -> int:
    """Run the check; see the module docstring for arguments and exit codes."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 4:
        print(__doc__.split("Usage")[1].strip())
        return 2
    record_path, variant, strength, target = args
    with open(record_path) as f:
        record = json.load(f)
    entry = next(
        (s for s in (record.get(variant) or {}).get("strengths", []) if s.get("label") == strength),
        None,
    )
    if entry is None:
        print(f"{variant} {strength} is not in the probe record {record_path}")
        return 2
    paths = _log_paths(target)
    if not paths:
        print(f"no .eval logs at {target}")
        return 2

    reached, episodes = episodes_reached(paths, entry["edited_text"])
    if episodes and reached == episodes:
        print(f"matched ({reached} of {episodes} episodes)")
        return 0
    print(
        f"mismatch: the edited text reached the agent in {reached} of {episodes} episodes: "
        f'"{entry["edited_text"][:80]}"'
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
