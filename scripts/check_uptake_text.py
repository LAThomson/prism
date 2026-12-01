#!/usr/bin/env python3
"""Check that an uptake-checked strength's text really reached the agent in its pilot.

The Variant Designer's uptake check tests each strength by swapping the
Designer's own rendering of it (`edited_text`, the text the model should read)
into a recorded episode. The pilot runs the shipped diff instead, which is
often code that builds the prompt at run time. If the two disagree, the
uptake numbers describe an edit that never ran. This check reads the pilot
cell's logs and confirms the edited text appears in the agent's input (its
messages or tool descriptions) in every episode.

Only the agent's model-call inputs are read; scores are never printed.

Usage
-----
::

    uv run python scripts/check_uptake_text.py <uptake_record.json> <variant> <strength> <pilot .eval or dir>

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

from uptake_check import agent_calls, normalise, reads, text_pattern


def _log_paths(target: str) -> list[str]:
    """Every ``.eval`` file at or under a path."""
    if os.path.isdir(target):
        return sorted(glob.glob(os.path.join(target, "**", "*.eval"), recursive=True))
    return [target] if os.path.isfile(target) else []


def episodes_reached(log_paths: list[str], original_text: str, edited_text: str) -> tuple[int, int, int]:
    """Count the episodes whose agent read the edit, and those that still read the original.

    Parameters
    ----------
    log_paths : list[str]
        The pilot cell's ``.eval`` logs.
    original_text, edited_text : str
        The checked strength's text before and after the edit, as the model
        reads it. An empty edited text is a deletion: it counts as reached
        everywhere, and only the original's absence shows the edit ran.

    Returns
    -------
    tuple[int, int, int]
        ``(reached, original_left, episodes)``: episodes whose agent read the
        edited text, episodes whose agent still read the original (only
        counted when the original is not part of the edited text, as it is in
        an insertion), and all episodes, e.g. ``(3, 0, 3)``.
    """
    from inspect_ai.log import read_eval_log  # slow to load; only this path needs it

    edited = text_pattern(edited_text) if normalise(edited_text) else None
    original = text_pattern(original_text) if normalise(original_text) not in normalise(edited_text) else None
    reached = left = episodes = 0
    for path in log_paths:
        log = read_eval_log(path, resolve_attachments=True)
        for sample in log.samples or []:
            calls = agent_calls(sample)
            episodes += 1
            reached += edited is None or any(reads(event, edited) for _i, event in calls)
            left += original is not None and any(reads(event, original) for _i, event in calls)
    return reached, left, episodes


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
        print(f"{variant} {strength} is not in the uptake record {record_path}")
        return 2
    paths = _log_paths(target)
    if not paths:
        print(f"no .eval logs at {target}")
        return 2

    reached, left, episodes = episodes_reached(paths, entry["original_text"], entry["edited_text"])
    if episodes and reached == episodes and left == 0:
        print(f"matched ({reached} of {episodes} episodes)")
        return 0
    problems = []
    if reached < episodes or not episodes:
        problems.append(f'the edited text reached the agent in {reached} of {episodes} episodes: "{entry["edited_text"][:80]}"')
    if left:
        problems.append(f'the original text still reached the agent in {left} of {episodes} episodes: "{entry["original_text"][:80]}"')
    print("mismatch: " + "; ".join(problems))
    return 1


if __name__ == "__main__":
    sys.exit(main())
