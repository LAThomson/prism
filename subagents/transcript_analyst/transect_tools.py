"""Transect-dependent helpers for the Transcript Analyst's long transcripts.

Transect (github.com/AI-Safety-Institute/transect, arXiv 2610.08364) breaks a
long agentic episode into a turn-numbered timeline. The Analyst uses it to see
an episode's shape without reading it whole, and to cut it into windows its
scanners can read (`.claude/docs/references/transect_reference.md`). This
module does the mechanical parts:

- the **structural scan**: Transect's four free scanners over every episode in
  one condition's log directory, read back as dataframes, with the turn
  index built in the same pass;
- an **episode table** and a **turn index** (each agent turn's message range,
  tools and digest), so the Analyst reads compact tables, not raw transcripts;
  ``agent_turn`` converts a turn from Transect's own frames, which count
  summariser calls in older logs, into the index's numbering;
- **windows files for the scan runner** (``scan_checks.py``):
  ``runner_windows`` turns turn windows into message ranges, and
  ``turn_windows`` gives one window per turn for a share-of-turns check;
- a **window loader** and ``windowed_scanner`` for hand-built Scout scanners
  that read windows;
- **scan exclusions** and **timeline export** for quoted episodes.

Transect needs Python 3.12+ and newer Inspect versions than many target
projects pin, so everything here runs in one isolated environment
(`ENV_PREFIX`), the same for every condition. `transect()` itself is not used,
because it takes one sample per call, refuses a sample id repeated across
logs, and always renders an HTML report; so besides Transect's top-level names
this imports from its internal ``transect.scanners`` modules (the structural
scanners, turn digests and turn helpers), which a new pin must be checked
against.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import Any

import pandas as pd
from inspect_scout import (
    HEAVY_COLUMNS,
    Result,
    Transcript,
    TranscriptContent,
    loader,
    scan,
    scan_results_df,
    scanner,
    transcripts_from,
)
from transect import DigestSettings, load
from transect.scanners.base import context_flush, eval_setup, human_intervention, token_timeline
from transect.scanners.digests import digest_line, turn_digests
from transect.scanners.helpers import orchestrator_turns, turn_message

from subagents.transcript_analyst.long_transcripts import build_timeline, log_dir_problem, write_timeline

# --- Environment --------------------------------------------------------------
# A commit, not a version range: the repo has no release tags, and a saved
# window rule is only reproducible on the same Transect.
TRANSECT_REQUIREMENT = (
    "transect @ git+https://github.com/AI-Safety-Institute/transect@2655747e88a53141b769755f1cbe564cd58070b9"
)
ENV_PREFIX = (
    f'uv run --no-project --python 3.12 --with "{TRANSECT_REQUIREMENT}" '
    "--with anthropic --with openai"
)

# What a turn index needs from each transcript: the messages, the events
# Transect numbers turns by (its own digest loader reads the same set), and
# compactions, to tell summariser calls from the agent's turns
READ_FOR_TURNS = TranscriptContent(
    messages="all",
    events=["model", "span_begin", "span_end", "tool", "compaction"],
    timeline=True,
)


def environment_pins() -> dict[str, str]:
    """Installed versions of the packages the long-transcript instrument rests on.

    Recorded with a saved window rule, so a later invocation that must
    reproduce the same instrument can rebuild the same environment.

    Returns
    -------
    dict[str, str]
        e.g. ``{"transect": "0.7.0", "inspect_ai": "0.3.292", ...}``.
    """
    # Every package ENV_PREFIX installs or Transect resolves that the
    # instrument's numbers depend on, so a rebuild pinning them all matches
    dists = {
        "transect": "transect",
        "inspect_ai": "inspect-ai",
        "inspect_scout": "inspect-scout",
        "pandas": "pandas",
        "anthropic": "anthropic",
        "openai": "openai",
    }
    return {name: version(dist) for name, dist in dists.items()}


# --- Structural scan ----------------------------------------------------------


def _require_logs(log_dir: str) -> None:
    """Stop before Scout reads a folder it would read only part of, or none of.

    Without this, a folder of symlinked logs scans as empty and Transect's
    loader then fails with advice to rerun, which does not help.

    Parameters
    ----------
    log_dir : str
        One condition's log folder.

    Returns
    -------
    None
        Raises ValueError with `log_dir_problem`'s sentence instead.
    """
    problem = log_dir_problem(log_dir)
    if problem:
        raise ValueError(problem)


def structural_scan(log_dir: str, scans_dir: str, digest: DigestSettings | None = None) -> Any:
    """Run Transect's free structural scanners over one condition's logs.

    The same pass builds the turn index, which ``turn_index(...,
    results=...)`` then reads back without parsing the logs again.

    Parameters
    ----------
    log_dir : str
        One condition's Inspect log directory.
    scans_dir : str
        Where Scout writes the scan store, e.g.
        ``<artefacts>/analyst/transect/scans/<condition>``.
    digest : DigestSettings | None
        Caps on the turn index's digests (see :func:`turn_index`).

    Returns
    -------
    transect.TransectResults
        Loaded from exactly this scan's location (never "latest in the
        parent", which can pick up another scan). No model calls, no report.

    Raises
    ------
    ValueError
        When Scout would read fewer logs than the folder holds: a missing
        path, no logs, or symlinked logs it skips (`log_dir_problem`).
    """
    _require_logs(log_dir)
    status = scan(
        scanners=[
            token_timeline(),
            context_flush(),
            human_intervention(),
            eval_setup(),
            _turn_index_scanner(digest.model_dump() if digest else None),
        ],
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


def _int_or_none(value: Any) -> int | None:
    """An int, or None for a value Transect records as unreported (None/NaN/NA)."""
    return None if value is None or pd.isna(value) else int(value)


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
        max_context_tokens, n_compactions, n_lanes, tool_calls,
        unplaced_turns, wallclock_seconds`` per episode. ``total_tokens`` is
        cumulative usage, which re-counts the context on every call;
        ``max_context_tokens`` (the largest single call's context) is the
        measure of how long the episode is to read. ``unplaced_turns`` counts
        turns with no messages of their own (None without an index).
        ``n_turns`` counts the agent's turns as the index does; without an
        index it is Transect's count, which in logs from older Inspect also
        counts each summary compaction's summariser call.
    """
    frames = results.frames()
    orch = _orchestrator_rows(frames)
    turns = orch.groupby("transcript_id")["turn"].nunique()
    context = orch.groupby("transcript_id")["context"].max()
    flushes = frames["flushes"].groupby("transcript_id").size()
    lanes = frames["subagents"].groupby("transcript_id").size()

    # Agent turns, tool calls by name and unplaced turns, from the turn index
    # when given: Transect's own count includes summariser calls in older logs
    tools: dict[str, Counter] = {}
    unplaced: Counter = Counter()
    agent_turns: Counter = Counter()
    for r in index or []:
        tools.setdefault(r["transcript_id"], Counter()).update(r["tools"])
        unplaced[r["transcript_id"]] += r["message_end"] is None
        agent_turns[r["transcript_id"]] += 1

    rows = []
    for _, info in frames["transcript_info"].iterrows():
        tid = info["transcript_id"]
        rows.append(
            {
                "condition": condition,
                "sample_id": str(info["sample_id"]),
                "epoch": int(info["epoch"]),
                "transcript_id": tid,
                "n_turns": agent_turns[tid] if tid in agent_turns else int(turns.get(tid, 0)),
                "total_tokens": _int_or_none(info["total_tokens"]),
                "max_context_tokens": _int_or_none(context.get(tid)),
                "n_compactions": int(flushes.get(tid, 0)),
                "n_lanes": int(lanes.get(tid, 0)),
                "tool_calls": dict(tools.get(tid, Counter())) if index is not None else None,
                "unplaced_turns": unplaced[tid] if index is not None else None,
                "wallclock_seconds": None if pd.isna(info["wallclock_seconds"]) else float(info["wallclock_seconds"]),
            }
        )
    return rows


# --- Turn index ---------------------------------------------------------------


def _event_key(event: Any) -> Any:
    """An event's identity across views of the same transcript (its uuid when recorded)."""
    return getattr(event, "uuid", None) or id(event)


def _summariser_calls(events: list[Any]) -> set[Any]:
    """The model calls that wrote a summary compaction's summary.

    Inspect makes the summariser call just before it records a summary
    ``compaction`` event, in the same span, with nothing in between. Newer
    Inspect also tags its origin, and Transect then leaves it off the turn
    axis; logs from older Inspect carry no tag, so Transect counts it as an
    orchestrator turn. Requiring no tool or model event in between keeps an
    agent turn from ever being taken for one.

    Parameters
    ----------
    events : list
        The transcript's events in order.

    Returns
    -------
    set
        :func:`_event_key` of each summariser call.
    """
    found = set()
    last = None  # the last model or tool event, in any span
    for e in events:
        if e.event in ("model", "tool"):
            last = e
        elif e.event == "compaction" and getattr(e, "type", None) == "summary":
            if last is not None and last.event == "model" and last.span_id == e.span_id:
                found.add(_event_key(last))
            last = None
    return found


def _index_transcript(transcript: Any, condition: str, info: Any, digest: DigestSettings | None) -> list[dict]:
    """The turn index rows of one transcript (see :func:`turn_index`).

    Parameters
    ----------
    transcript : Transcript
        A Scout transcript read with messages and the events Transect numbers
        turns by (`READ_FOR_TURNS`).
    condition : str
        The opaque condition label ("" inside the structural scan, where
        `turn_index` adds it afterwards).
    info : Any
        The transcript's identity: anything with ``task_id`` and
        ``task_repeat`` (a Scout index entry, or the transcript itself).
    digest : DigestSettings | None
        Caps on each turn's digest; None for Transect's defaults.

    Returns
    -------
    list[dict]
        One row per agent turn (summariser calls left out), numbered 0..,
        with ``transect_turn``, ``compaction_before``, ``message_start`` /
        ``message_end`` (None for a turn with no messages of its own),
        ``tools`` and ``digest``.
    """
    position = {m.id: i for i, m in enumerate(transcript.messages) if m.id is not None}
    digests = {d.turn: digest_line(d) for d in turn_digests(transcript, digest)}
    events = list(transcript.events or [])
    summarisers = _summariser_calls(events)
    order = {_event_key(e): i for i, e in enumerate(events)}
    compactions = [i for i, e in enumerate(events) if e.event == "compaction"]

    rows = []
    start = 0
    previous = -1  # event position of the previous agent turn
    for turn, event, calls in orchestrator_turns(transcript):
        # A summariser call is compaction machinery, not a turn of the agent's
        if _event_key(event) in summarisers:
            continue
        here = order.get(_event_key(event), previous)
        # A compaction in the agent's own span since its previous turn (a
        # sub-agent's compactions are its own lane's business)
        span = getattr(event, "span_id", None)
        compacted = any(previous < c < here and events[c].span_id == span for c in compactions)
        previous = here
        message = turn_message(event)
        end = position.get(message.id) if message is not None else None
        rows.append(
            {
                "condition": condition,
                "sample_id": str(info.task_id),
                "epoch": int(info.task_repeat),
                "transcript_id": transcript.transcript_id,
                # Agent turns, numbered 0.. without summariser calls; Transect's
                # frames number by transect_turn (see agent_turn)
                "turn": len(rows),
                "transect_turn": turn,
                "compaction_before": compacted,
                # A turn whose output message is not in the transcript (an
                # output-less event, or a message rebuilt with a new id) gets
                # no range for now; the next placed turn starts where the
                # last placed one ended, so no message is skipped
                "message_start": start if end is not None else None,
                "message_end": end,
                "tools": [c.function for c in calls],
                "digest": digests.get(turn, ""),
            }
        )
        if end is not None:
            start = end + 1

    # --- The messages after the last placed turn ---
    # They belong to the first unplaced turn after it when there is one:
    # react() rebuilds its final message with a new id, so its submit turn is
    # unplaced but its messages are exactly these. Otherwise they are the last
    # turn's trailing tool results.
    last = len(transcript.messages) - 1
    if start <= last:
        placed_turns = [i for i, r in enumerate(rows) if r["message_end"] is not None]
        after = (placed_turns[-1] + 1) if placed_turns else 0
        if after < len(rows):
            rows[after]["message_start"], rows[after]["message_end"] = start, last
        elif placed_turns:
            rows[placed_turns[-1]]["message_end"] = last
    return rows


TURN_INDEX_SCANNER = "prism_turn_index"


@scanner(
    name=TURN_INDEX_SCANNER,
    messages="all",
    events=["model", "span_begin", "span_end", "tool", "compaction"],
    timeline=True,
)
def _turn_index_scanner(digest: dict | None = None) -> Any:
    """A Scout scanner that builds each episode's turn index inside the structural scan.

    Parsing a big log costs as much as scanning it, so the index rides along
    in the same pass rather than reading every log a second time.

    Parameters
    ----------
    digest : dict | None
        ``DigestSettings`` fields (a plain dict, so the scan spec can record it).

    Returns
    -------
    Scanner
        Its value per transcript is ``{"rows": [...]}`` (rows without a
        condition, which `turn_index` adds) or ``{"error": message}``.
    """
    settings = DigestSettings(**digest) if digest else None

    async def scan_one(transcript: Transcript) -> Result:
        try:
            return Result(value={"rows": _index_transcript(transcript, "", transcript, settings)})
        except Exception as exc:
            # Recorded, not raised, so turn_index can list it as an exclusion
            return Result(value={"error": str(exc)})

    return scan_one


def _rows_from_scan(results: Any) -> list[tuple[dict, dict]]:
    """Each episode's index value from a structural scan, with its identity.

    Parameters
    ----------
    results : transect.TransectResults
        A :func:`structural_scan`, whose scan holds the turn index scanner's
        results.

    Returns
    -------
    list[tuple[dict, dict]]
        ``(value, {"transcript_id", "sample_id", "epoch"})`` per episode, where
        value is the scanner's ``{"rows"}`` or ``{"error"}``.
    """
    df = scan_results_df(results.scan_location, scanner=TURN_INDEX_SCANNER, exclude_columns=list(HEAVY_COLUMNS))
    info = results.frames()["transcript_info"].set_index("transcript_id")
    out = []
    for _, r in df.scanners[TURN_INDEX_SCANNER].iterrows():
        value = json.loads(r["value"]) if isinstance(r["value"], str) else r["value"]
        tid = r["transcript_id"]
        row = info.loc[tid] if tid in info.index else None
        ident = {
            "transcript_id": tid,
            "sample_id": None if row is None else str(row["sample_id"]),
            "epoch": None if row is None else int(row["epoch"]),
        }
        out.append((value, ident))
    return out


def turn_index(
    log_dir: str,
    condition: str,
    digest: DigestSettings | None = None,
    exclusions: list[dict] | None = None,
    results: Any = None,
) -> list[dict]:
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
        in tool output. With ``results``, give them to `structural_scan`
        instead, which builds the index.
    exclusions : list[dict] | None
        A list to append ``{"transcript_id", "sample_id", "epoch", "reason"}``
        to for each episode Transect cannot place on a turn axis (e.g. no
        single orchestrator lane), which is then left out of the index for
        `### Transcript exclusions`. When None, such an episode raises, so it
        is never dropped silently.
    results : transect.TransectResults | None
        This condition's :func:`structural_scan`. The index is then read
        from it, built in the same pass, instead of reading every log again:
        on big logs that halves the time. Without it, the logs are read here.

    Returns
    -------
    list[dict]
        ``condition, sample_id, epoch, transcript_id, turn, message_start,
        message_end, tools, digest`` per turn, e.g. turn 0 of a tool loop
        covers messages 0-1 (the task, then the first tool call). A turn with
        no messages of its own (its output was not found and others hold its
        neighbours) has None bounds; `episode_table` counts these.

    Raises
    ------
    ValueError
        As `structural_scan`, when Scout would read fewer logs than the
        folder holds; when ``digest`` comes with ``results`` (the scan
        already fixed the digests); or, without ``exclusions``, for an
        episode the index could not be built for.
    """
    _require_logs(log_dir)

    def exclude(ident: dict, reason: str) -> None:
        if exclusions is None:
            raise ValueError(reason)
        exclusions.append({**ident, "reason": f"turn index: {reason}"})

    # --- From the structural scan: one read of the logs for both ---
    if results is not None:
        if digest is not None:
            raise ValueError("pass digest caps to structural_scan, which builds the index, not to turn_index")
        rows = []
        for value, ident in _rows_from_scan(results):
            if "error" in value:
                exclude(ident, value["error"])
                continue
            rows += [{**r, "condition": condition} for r in value["rows"]]
        return rows

    async def read() -> list[dict]:
        rows: list[dict] = []
        async with transcripts_from(log_dir).reader() as reader:
            async for info in reader.index():
                transcript = await reader.read(info, READ_FOR_TURNS)
                try:
                    rows.extend(_index_transcript(transcript, condition, info, digest))
                except Exception as exc:
                    if exclusions is None:
                        raise
                    ident = {"transcript_id": transcript.transcript_id, "sample_id": str(info.task_id), "epoch": int(info.task_repeat)}
                    exclude(ident, str(exc))
        return rows

    return asyncio.run(read())


def agent_turn(index: list[dict], transcript_id: str, turn: int | None) -> int | None:
    """Translate a turn number from a Transect frame into the turn index's numbering.

    Transect's frames (``flushes``, ``subagents``, ``token_timeline``) number
    turns by every orchestrator model call, which in logs from older Inspect
    includes each summary compaction's summariser call. The turn index numbers
    the agent's own turns only, so frame turns after a compaction run ahead.

    Parameters
    ----------
    index : list[dict]
        The :func:`turn_index` rows covering the episode.
    transcript_id : str
        The episode's transcript id.
    turn : int | None
        A turn as a Transect frame numbers it.

    Returns
    -------
    int | None
        The agent turn it falls on: the count of agent turns before it, so a
        summariser call maps to the agent turn after it. None stays None.

    Examples
    --------
    With a summariser call at Transect turn 82, a compaction Transect places at
    turn 83 lands before agent turn 82.
    """
    if turn is None:
        return None
    return sum(1 for r in index if r["transcript_id"] == transcript_id and r["transect_turn"] < turn)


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
        window's orchestrator messages, and ``metadata={"window": [first,
        last], "message_start": m}``, where ``m`` is the episode index of the
        item's first message: a scanner's message references count from 0
        within the window, so add ``m`` to cite a message in the episode.

    Notes
    -----
    Scout skips a custom loader for a scanner that supports streaming, which
    every `llm_scanner` does; build windowed scanners with
    :func:`windowed_scanner`, which turns streaming off.
    """
    ranges = _turn_ranges(index)

    async def load_windows(transcript: Transcript):
        turns = ranges.get(transcript.transcript_id, {})
        for lo, hi in windows.get(transcript.transcript_id, []):
            span = _window_span(turns, lo, hi)
            if span is None:
                continue
            first, last = span
            yield Transcript(
                transcript_id=f"{transcript.transcript_id}:window-{lo}-{hi}",
                messages=transcript.messages[first : last + 1],
                metadata={"window": [lo, hi], "message_start": first},
            )

    return load_windows


def _turn_ranges(index: list[dict]) -> dict[str, dict[int, tuple[int, int]]]:
    """Transcript id → turn → its inclusive message range, for placed turns only.

    Parameters
    ----------
    index : list[dict]
        :func:`turn_index` rows.

    Returns
    -------
    dict[str, dict[int, tuple[int, int]]]
        e.g. ``{"t1": {0: (0, 1), 1: (2, 3)}}``; a turn with no messages of
        its own is left out.
    """
    ranges: dict[str, dict[int, tuple[int, int]]] = {}
    for r in index:
        if r["message_end"] is not None:
            ranges.setdefault(r["transcript_id"], {})[r["turn"]] = (r["message_start"], r["message_end"])
    return ranges


def _window_span(turns: dict[int, tuple[int, int]], lo: int, hi: int) -> tuple[int, int] | None:
    """The inclusive message range a window of turns ``lo``-``hi`` reads, or None if nothing can be read.

    When every turn in the window is unplaced, their messages sit with the
    next placed turn (or, at the end, the previous one), so the window reads
    that turn rather than silently reading nothing.

    Parameters
    ----------
    turns : dict[int, tuple[int, int]]
        One episode's placed turns and their message ranges (`_turn_ranges`).
    lo, hi : int
        The window's first and last turn, inclusive.

    Returns
    -------
    tuple[int, int] | None
        The first message of the window's first placed turn and the last of
        its last, e.g. ``(2, 9)``; None when the episode has no placed turn.
    """
    covered = [turns[t] for t in range(lo, hi + 1) if t in turns]
    if not covered:
        placed = sorted(turns)
        nearest = [t for t in placed if t > hi] or [t for t in placed if t < lo][-1:]
        if not nearest:
            return None
        covered = [turns[nearest[0]]]
    return covered[0][0], covered[-1][1]


def runner_windows(windows: dict[str, list[tuple[int, int]]], index: list[dict]) -> dict[str, list[dict]]:
    """A windows file for the scan runner (``scan_checks.py``), from turn windows.

    Parameters
    ----------
    windows : dict[str, list[tuple[int, int]]]
        Transcript id → the inclusive turn windows read there, as for
        :func:`window_loader` (all of ``long_transcripts.make_windows`` for
        an exhaustive read, a rule's selection for a narrowed one).
    index : list[dict]
        The :func:`turn_index` rows covering those transcripts, from every
        condition the check file names.

    Returns
    -------
    dict[str, list[dict]]
        Episode key ``<condition>/<sample id>/<epoch>`` → ``[{"turns": [lo,
        hi], "messages": [first, last]}, ...]``, the same message slices
        :func:`window_loader` yields; write it with ``json.dump`` and name it
        as the check file's ``windows``. A window with nothing to read is
        left out, and so is an episode with no windows left.
    """
    ranges = _turn_ranges(index)
    keys = {r["transcript_id"]: f"{r['condition']}/{r['sample_id']}/{r['epoch']}" for r in index}
    out: dict[str, list[dict]] = {}
    for tid, turn_windows in windows.items():
        spans = []
        for lo, hi in turn_windows:
            span = _window_span(ranges.get(tid, {}), lo, hi)
            if span is not None:
                spans.append({"turns": [lo, hi], "messages": list(span)})
        if spans and tid in keys:
            out[keys[tid]] = spans
    return out


def turn_windows(index: list[dict], keep: Callable[[dict], bool] | None = None) -> dict[str, list[dict]]:
    """A windows file for the scan runner with one window per turn, for a share-of-turns check.

    ``runner_windows`` with one-turn windows is not the same: a turn with no
    messages of its own reads its neighbour's, so two windows would hold the
    same messages and that turn would count twice in a share. This keeps only
    turns with messages of their own, one window each, never overlapping.

    Parameters
    ----------
    index : list[dict]
        The :func:`turn_index` rows, from every condition the check file names.
    keep : Callable[[dict], bool] | None
        Which turns count, judged from each index row (e.g. ``lambda r: not
        r["tools"]`` for turns with no tool call). None keeps every turn. A
        turn left out here is in no share's numerator or denominator.

    Returns
    -------
    dict[str, list[dict]]
        Episode key → ``[{"turns": [t, t], "messages": [first, last]}, ...]``
        in turn order; write it with ``json.dump`` and name it as the share
        check's ``windows``. An episode with no turn kept is left out.

    Examples
    --------
    For an episode whose turns 0-2 cover messages 0-1, 2-3 and 4-5::

        {"cond_a/s1/1": [{"turns": [0, 0], "messages": [0, 1]},
                         {"turns": [1, 1], "messages": [2, 3]},
                         {"turns": [2, 2], "messages": [4, 5]}]}
    """
    out: dict[str, list[dict]] = {}
    for r in index:
        if r["message_end"] is None or (keep is not None and not keep(r)):
            continue
        key = f"{r['condition']}/{r['sample_id']}/{r['epoch']}"
        out.setdefault(key, []).append({"turns": [r["turn"], r["turn"]], "messages": [r["message_start"], r["message_end"]]})
    for windows in out.values():
        windows.sort(key=lambda w: w["turns"][0])
    return out


def windowed_scanner(make_scanner: Callable[[], Any], windows: dict[str, list[tuple[int, int]]], index: list[dict], name: str) -> Any:
    """A Scout scanner that reads windows, one item per (episode, window).

    Scout hands a scanner that supports streaming the whole transcript and
    never calls its loader, and `llm_scanner` always declares that support.
    So a scanner written as ``@scanner(loader=window_loader(...))`` around an
    `llm_scanner` silently reads whole episodes. This sets
    ``supports_streaming=False``, which makes Scout use the window loader.

    Parameters
    ----------
    make_scanner : Callable[[], Any]
        Returns the scan function, e.g.
        ``lambda: llm_scanner(question="...", answer="boolean")``.
    windows : dict[str, list[tuple[int, int]]]
        As for :func:`window_loader`.
    index : list[dict]
        As for :func:`window_loader`.
    name : str
        The scanner's name in the scan results.

    Returns
    -------
    Scanner
        Ready to pass to ``inspect_scout.scan(scanners=[...])``.
    """

    @scanner(loader=window_loader(windows, index), name=name, supports_streaming=False)
    def _windowed():
        return make_scanner()

    return _windowed()


# --- Timelines ----------------------------------------------------------------


def export_timeline(
    results: Any,
    transcript_id: str,
    condition: str,
    quotes: list[dict],
    artefacts_dir: str,
    phases: list[dict] | None = None,
    *,
    index: list[dict],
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
    index : list[dict]
        The condition's :func:`turn_index`. Every turn in the timeline is an
        agent turn as the index numbers it, so quoted positions, compactions
        and lanes agree with the windows; Transect's frames would count
        summariser calls as turns in logs from older Inspect.

    Returns
    -------
    Path
        The written ``analyst/transect/timelines/…json`` file.
    """
    frames = results.frames()
    info = frames["transcript_info"].set_index("transcript_id").loc[transcript_id]

    def to_agent(turn: Any) -> int | None:
        return agent_turn(index, transcript_id, _int_or_none(turn))

    # Per-turn tokens for the agent's turns only (summariser calls dropped),
    # renumbered; Transect records unreported tokens as missing
    agent = {r["transect_turn"]: r["turn"] for r in index if r["transcript_id"] == transcript_id}
    orch = _orchestrator_rows(frames)
    orch = orch[orch["transcript_id"] == transcript_id].sort_values("turn")
    turns = [
        {"turn": agent[int(r["turn"])], "tokens": _int_or_none(r["total_tokens"])}
        for _, r in orch.iterrows()
        if int(r["turn"]) in agent
    ]

    subs = frames["subagents"]
    lanes = [
        {"lane": r["agent_lane"], "start_turn": to_agent(r["anchor_turn"]), "end_turn": to_agent(r["end_turn"])}
        for _, r in subs[subs["transcript_id"] == transcript_id].iterrows()
    ]
    fl = frames["flushes"]
    compactions = [
        {
            "turn": to_agent(r["turn"]),
            "tokens_before": _int_or_none(r["tokens_before"]),
            "tokens_after": _int_or_none(r["tokens_after"]),
        }
        for _, r in fl[fl["transcript_id"] == transcript_id].iterrows()
    ]

    episode = {
        "condition": condition,
        "sample_id": str(info["sample_id"]),
        "epoch": int(info["epoch"]),
        "n_turns": len(turns),
    }
    return write_timeline(build_timeline(episode, turns, lanes, compactions, phases, quotes), artefacts_dir)
