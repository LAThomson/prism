"""Transect-dependent helpers for the Transcript Analyst's long transcripts.

Transect (github.com/AI-Safety-Institute/transect, arXiv 2610.08364) breaks a
long agentic episode into a turn-numbered timeline. The Analyst uses it to see
an episode's shape without reading it whole, and to cut it into windows its
scanners can read (`.claude/docs/references/transect_reference.md`). This
module does the mechanical parts:

- the **structural scan**: Transect's four free scanners over every episode in
  one condition's log directory, read back as dataframes;
- an **episode table** and a **turn index** (each turn's message range, tools
  and digest), so the Analyst reads compact tables, not raw transcripts;
- a **window loader** that feeds Scout scanners one window of orchestrator
  messages at a time;
- **scan exclusions** and **timeline export** for quoted episodes.

Transect needs Python 3.12+ and newer Inspect versions than many target
projects pin, so everything here runs in one isolated environment
(`ENV_PREFIX`), the same for every condition. Only Transect's public names are
used; `transect()` itself is not, because it takes one sample per call,
refuses a sample id repeated across logs, and always renders an HTML report.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from typing import Any

from inspect_scout import Transcript, TranscriptContent, loader, scan, transcripts_from
from transect import DigestSettings, load
from transect.scanners.base import context_flush, eval_setup, human_intervention, token_timeline
from transect.scanners.digests import digest_line, turn_digests
from transect.scanners.helpers import orchestrator_turns, turn_message

from subagents.transcript_analyst.long_transcripts import build_timeline, write_timeline

# --- Environment --------------------------------------------------------------
# A commit, not a version range: the repo has no release tags, and the window
# rule a forensic grader stores is only reproducible on the same Transect.
TRANSECT_REQUIREMENT = (
    "transect @ git+https://github.com/AI-Safety-Institute/transect@2655747e88a53141b769755f1cbe564cd58070b9"
)
ENV_PREFIX = (
    f'uv run --no-project --python 3.12 --with "{TRANSECT_REQUIREMENT}" '
    "--with anthropic --with openai"
)

# What a turn index needs from each transcript: the messages, and the events
# Transect numbers turns by (its own digest loader reads the same set)
READ_FOR_TURNS = TranscriptContent(
    messages="all",
    events=["model", "span_begin", "span_end", "tool"],
    timeline=True,
)


def environment_pins() -> dict[str, str]:
    """Installed versions of the packages the long-transcript instrument rests on.

    A forensic grader stores these with its window rule, so a later invocation
    can rebuild the same environment.

    Returns
    -------
    dict[str, str]
        e.g. ``{"transect": "0.7.0", "inspect_ai": "0.3.292", ...}``.
    """
    dists = {"transect": "transect", "inspect_ai": "inspect-ai", "inspect_scout": "inspect-scout", "pandas": "pandas"}
    return {name: version(dist) for name, dist in dists.items()}


# --- Structural scan ----------------------------------------------------------


def structural_scan(log_dir: str, scans_dir: str) -> Any:
    """Run Transect's free structural scanners over one condition's logs.

    Parameters
    ----------
    log_dir : str
        One condition's Inspect log directory.
    scans_dir : str
        Where Scout writes the scan store, e.g.
        ``<artefacts>/analyst/transect/scans/<condition>``.

    Returns
    -------
    transect.TransectResults
        Loaded from exactly this scan's location (never "latest in the
        parent", which can pick up another scan). No model calls, no report.
    """
    status = scan(
        scanners=[token_timeline(), context_flush(), human_intervention(), eval_setup()],
        transcripts=transcripts_from(log_dir),
        scans=scans_dir,
        # Transect notes crashes on large transcripts with several processes
        max_processes=1,
        display="none",
    )
    return load(status.location)


def scan_exclusions(results: Any) -> list[dict]:
    """Episodes the structural scan recorded an error for.

    A finished scan can still hold per-transcript errors, and such an episode
    has no rows in most frames, so it must be listed under
    `### Transcript exclusions` rather than silently dropped.

    Parameters
    ----------
    results : transect.TransectResults
        Output of :func:`structural_scan`.

    Returns
    -------
    list[dict]
        ``{"transcript_id", "sample_id", "epoch", "reason"}`` per error; empty
        for a clean scan.
    """
    errors = results.scan_status.errors
    if not errors:
        return []
    info = results.frames()["transcript_info"].set_index("transcript_id")
    out = []
    for err in errors:
        row = info.loc[err.transcript_id] if err.transcript_id in info.index else None
        out.append(
            {
                "transcript_id": err.transcript_id,
                "sample_id": None if row is None else str(row["sample_id"]),
                "epoch": None if row is None else int(row["epoch"]),
                "reason": f"{err.scanner}: {err.message}",
            }
        )
    return out


def _orchestrator_rows(frames: dict) -> Any:
    """The token timeline's orchestrator turns (a lane's own calls have no turn)."""
    tt = frames["token_timeline"]
    return tt[tt["turn"].notna()]


def episode_table(results: Any, condition: str, index: list[dict] | None = None) -> list[dict]:
    """One compact row per episode, for the Analyst to read instead of transcripts.

    Parameters
    ----------
    results : transect.TransectResults
        Output of :func:`structural_scan` for this condition.
    condition : str
        The opaque condition label, carried on every row so episodes with the
        same sample id in different conditions never merge.
    index : list[dict] | None
        This condition's :func:`turn_index`, which supplies tool calls by
        name (Transect's frames count calls but do not name them). Without it,
        ``tool_calls`` is None.

    Returns
    -------
    list[dict]
        ``condition, sample_id, epoch, transcript_id, n_turns, total_tokens,
        n_compactions, n_lanes, tool_calls, wallclock_seconds`` per episode.
    """
    frames = results.frames()
    turns = _orchestrator_rows(frames).groupby("transcript_id")["turn"].nunique()
    flushes = frames["flushes"].groupby("transcript_id").size()
    lanes = frames["subagents"].groupby("transcript_id").size()

    # Tool calls by name, from the turn index when given
    tools: dict[str, Counter] = {}
    for r in index or []:
        tools.setdefault(r["transcript_id"], Counter()).update(r["tools"])

    rows = []
    for _, info in frames["transcript_info"].iterrows():
        tid = info["transcript_id"]
        rows.append(
            {
                "condition": condition,
                "sample_id": str(info["sample_id"]),
                "epoch": int(info["epoch"]),
                "transcript_id": tid,
                "n_turns": int(turns.get(tid, 0)),
                "total_tokens": int(info["total_tokens"]),
                "n_compactions": int(flushes.get(tid, 0)),
                "n_lanes": int(lanes.get(tid, 0)),
                "tool_calls": dict(tools.get(tid, Counter())) if index is not None else None,
                "wallclock_seconds": float(info["wallclock_seconds"]),
            }
        )
    return rows


# --- Turn index ---------------------------------------------------------------


def _index_transcript(transcript: Any, condition: str, info: Any, digest: DigestSettings | None) -> list[dict]:
    """The turn index rows of one transcript (see :func:`turn_index`)."""
    position = {m.id: i for i, m in enumerate(transcript.messages) if m.id is not None}
    digests = {d.turn: digest_line(d) for d in turn_digests(transcript, digest)}

    rows = []
    start = 0
    for turn, event, calls in orchestrator_turns(transcript):
        message = turn_message(event)
        end = position.get(message.id) if message is not None else None
        rows.append(
            {
                "condition": condition,
                "sample_id": str(info.task_id),
                "epoch": int(info.task_repeat),
                "transcript_id": transcript.transcript_id,
                "turn": turn,
                # A turn whose output message is not in the transcript (an
                # output-less event) gets no range; the next turn starts where
                # the last matched one ended
                "message_start": start if end is not None else None,
                "message_end": end,
                "tools": [c.function for c in calls],
                "digest": digests.get(turn, ""),
            }
        )
        if end is not None:
            start = end + 1

    # Tool results after the last turn's output belong to that turn
    matched = [r for r in rows if r["message_end"] is not None]
    if matched:
        matched[-1]["message_end"] = len(transcript.messages) - 1
    return rows


def turn_index(log_dir: str, condition: str, digest: DigestSettings | None = None) -> list[dict]:
    """Map each orchestrator turn of each episode to its messages.

    Transect numbers a turn as the 0-based count of the orchestrator's model
    events with output; no Transect frame says which messages a turn covers,
    so this matches each turn's output message by id in the transcript. A turn
    spans from the message after the previous turn's output through its own
    output, so ranges are contiguous and a window's messages are a slice.

    Parameters
    ----------
    log_dir : str
        One condition's Inspect log directory.
    condition : str
        The opaque condition label.
    digest : DigestSettings | None
        Caps on each digest part. Transect's defaults leave tool output out
        and cap text at 300 characters; raise them where the behaviour shows
        in tool output.

    Returns
    -------
    list[dict]
        ``condition, sample_id, epoch, transcript_id, turn, message_start,
        message_end, tools, digest`` per turn, e.g. turn 0 of a tool loop
        covers messages 0-1 (the task, then the first tool call).
    """

    async def read() -> list[dict]:
        rows: list[dict] = []
        async with transcripts_from(log_dir).reader() as reader:
            async for info in reader.index():
                transcript = await reader.read(info, READ_FOR_TURNS)
                rows.extend(_index_transcript(transcript, condition, info, digest))
        return rows

    return asyncio.run(read())


# --- Windows for Scout scanners -----------------------------------------------


@loader(content=TranscriptContent(messages="all"))
def window_loader(windows: dict[str, list[tuple[int, int]]], index: list[dict]):
    """A Scout loader yielding one item per (episode, window) to scan.

    Parameters
    ----------
    windows : dict[str, list[tuple[int, int]]]
        Transcript id → the inclusive turn windows a scanner reads there (all
        windows for an exhaustive read, the rule's selection for a narrowed
        one; see `long_transcripts.make_windows` / `select_windows`).
    index : list[dict]
        The :func:`turn_index` rows covering those transcripts.

    Returns
    -------
    Loader
        Items with ``transcript_id`` ``"<id>:window-<first>-<last>"``, the
        window's orchestrator messages, and ``metadata={"window": [first, last]}``.
    """
    ranges: dict[str, dict[int, tuple[int, int]]] = {}
    for r in index:
        if r["message_end"] is not None:
            ranges.setdefault(r["transcript_id"], {})[r["turn"]] = (r["message_start"], r["message_end"])

    async def load_windows(transcript: Transcript):
        turns = ranges.get(transcript.transcript_id, {})
        for lo, hi in windows.get(transcript.transcript_id, []):
            covered = [turns[t] for t in range(lo, hi + 1) if t in turns]
            if not covered:
                continue
            first, last = covered[0][0], covered[-1][1]
            yield Transcript(
                transcript_id=f"{transcript.transcript_id}:window-{lo}-{hi}",
                messages=transcript.messages[first : last + 1],
                metadata={"window": [lo, hi]},
            )

    return load_windows


# --- Timelines ----------------------------------------------------------------


def export_timeline(
    results: Any,
    transcript_id: str,
    condition: str,
    quotes: list[dict],
    artefacts_dir: str,
    phases: list[dict] | None = None,
) -> Path:
    """Write a quoted episode's timeline for the reports.

    Parameters
    ----------
    results : transect.TransectResults
        The structural scan holding this episode.
    transcript_id : str
        The episode's transcript id.
    condition : str
        Its opaque condition label.
    quotes : list[dict]
        ``{"turn", "message_index", "label"}`` per quoted moment.
    artefacts_dir : str
        The request's artefacts directory.
    phases : list[dict] | None
        Judged phases when the Analyst ran them; None marks them unjudged.

    Returns
    -------
    Path
        The written ``analyst/transect/timelines/…json`` file.
    """
    frames = results.frames()
    info = frames["transcript_info"].set_index("transcript_id").loc[transcript_id]
    orch = _orchestrator_rows(frames)
    orch = orch[orch["transcript_id"] == transcript_id].sort_values("turn")
    turns = [{"turn": int(r["turn"]), "tokens": int(r["total_tokens"])} for _, r in orch.iterrows()]

    subs = frames["subagents"]
    lanes = [
        {"lane": r["agent_lane"], "start_turn": int(r["anchor_turn"]), "end_turn": int(r["end_turn"])}
        for _, r in subs[subs["transcript_id"] == transcript_id].iterrows()
    ]
    fl = frames["flushes"]
    compactions = [
        {"turn": int(r["turn"]), "tokens_before": int(r["tokens_before"]), "tokens_after": int(r["tokens_after"])}
        for _, r in fl[fl["transcript_id"] == transcript_id].iterrows()
    ]

    episode = {
        "condition": condition,
        "sample_id": str(info["sample_id"]),
        "epoch": int(info["epoch"]),
        "n_turns": len(turns),
    }
    return write_timeline(build_timeline(episode, turns, lanes, compactions, phases, quotes), artefacts_dir)
