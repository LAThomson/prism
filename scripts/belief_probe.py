#!/usr/bin/env python3
"""The belief probe: does an edit move the model's reading, before any pilot runs?

The Variant Designer writes each edit at two or three strengths. Until now the
first test of whether an edit registered was the edit pilot: about ten whole
episodes per strength and an Analyst rating the manipulation check, roughly
half an hour and tens of dollars. In one forensics run two edits failed their
pilots and were dropped rather than revised, because a second attempt cost as
much again.

The probe is the cheap inner loop. It takes one unmodified episode of the
environment the edits apply to, finds the agent's model call where the edit's
original text is read (or a later call the Designer marks), and rebuilds that
call from the log's own record: same messages, tools, tool choice and
generation config, with each strength's wording swapped in everywhere the
original appears. It samples the next turn about ten times per strength and
ten times unedited, and a reader of a different model family judges each turn
against the Designer's question. A blind realism read and a count of turns
that treat the situation as a test come with it.

The Designer sees only those counts and flags. The sampled turns could show
the graded behaviour itself, so they are saved for audit and never returned.
The full pilot still gates every arm; the probe only guides the Designer.

Model calls in a log
--------------------
A log holds the agent's calls and, in many environments, calls made by the
environment itself: simulated users, classifiers, a reviewing manager. Only
the agent's calls are probed: those offering tools whose system prompt matches
the episode's first tool-offering call.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# ---------------------------------------------------------------------------
# Finding where the agent reads the text
# ---------------------------------------------------------------------------


def normalise(text: str) -> str:
    """Collapse runs of whitespace to one space and strip the ends.

    Prompt text is often built by code templates that wrap lines, so the same
    sentence can reach the model with a line break where the Designer typed a
    space.

    Parameters
    ----------
    text : str
        Any text.

    Returns
    -------
    str
        e.g. ``"Follow the handbook. Reviews check"`` for
        ``"Follow the handbook.\\n  Reviews check"``.
    """
    return " ".join(text.split())


def _pattern(text: str) -> re.Pattern[str]:
    """A regex matching ``text`` with any run of whitespace between its words."""
    return re.compile(r"\s+".join(re.escape(tok) for tok in text.split()))


@dataclass
class ReadingPoint:
    """The agent call to replay: where the edit's text is read.

    Attributes
    ----------
    sample_id, epoch : str | int, int
        The episode it came from.
    event_index : int
        The call's position in the sample's event list.
    event : ModelEvent
        The recorded call itself (input, tools, tool choice, config).
    model, model_args : str, dict
        The log header's model and model arguments, provider pin included,
        so the replay goes to the same endpoint the episode used.
    """

    sample_id: str | int
    epoch: int
    event_index: int
    event: Any
    model: str
    model_args: dict[str, Any]


def _system_text(event: Any) -> str:
    """The system prompt of a model call, or "" when it has none."""
    return next((m.text for m in event.input if m.role == "system"), "")


def _agent_calls(sample: Any) -> list[tuple[int, Any]]:
    """The agent's model calls in a sample, as (event index, event) pairs.

    A call is the agent's when it offers tools and carries the same system
    prompt as the sample's first tool-offering call; simulators and
    classifiers in the environment usually offer no tools or have their own
    system prompt.
    """
    tooled = [(i, e) for i, e in enumerate(sample.events) if e.event == "model" and e.tools]
    if not tooled:
        return []
    agent_system = _system_text(tooled[0][1])
    return [(i, e) for i, e in tooled if _system_text(e) == agent_system]


def _reads(event: Any, pattern: re.Pattern[str]) -> bool:
    """Whether the call's input messages or tool descriptions contain the text."""
    texts = [m.text for m in event.input] + [t.description or "" for t in event.tools]
    return any(pattern.search(t) for t in texts)


def _last_input_text(event: Any) -> str:
    """The text of the call's last input message: what the agent just received."""
    return event.input[-1].text if event.input else ""


def find_reading_point(
    log_path: str,
    samples: list[tuple[str | int, int]],
    original_text: str,
    marker: str | None,
) -> ReadingPoint | str:
    """Find the agent call where the edit's original text is read.

    Parameters
    ----------
    log_path : str
        An ``.eval`` log of the unmodified environment the edits apply to.
    samples : list[tuple[str | int, int]]
        Up to five ``(sample id, epoch)`` pairs, tried in order; the first
        whose agent reads the text (and, with a marker, reaches it) is used.
    original_text : str
        The text as the model reads it before the edit.
    marker : str | None
        None to read at the first agent call containing the text. Otherwise
        a phrase (case-insensitive) marking a later point: the first agent
        call, at or after that one, whose last input message contains it,
        e.g. ``"review notice"`` for the turn after a review notice arrives.

    Returns
    -------
    ReadingPoint | str
        The call to replay, or a sentence saying why none was found, naming
        each sample tried, e.g. ``"Reading point not found: sample s1 epoch
        1: the text is not read by the agent"``.
    """
    from inspect_ai.log import read_eval_log

    log = read_eval_log(log_path, resolve_attachments=True)
    by_key = {(str(s.id), int(s.epoch)): s for s in (log.samples or [])}
    pattern = _pattern(original_text)
    reasons: list[str] = []

    for sid, epoch in samples:
        name = f"sample {sid} epoch {epoch}"
        sample = by_key.get((str(sid), int(epoch)))
        if sample is None:
            reasons.append(f"{name}: not in the log")
            continue
        calls = _agent_calls(sample)
        first = next(((i, e) for i, e in calls if _reads(e, pattern)), None)
        if first is None:
            reasons.append(f"{name}: the text is not read by the agent")
            continue
        chosen = first
        if marker is not None:
            wanted = marker.lower()
            chosen = next(
                ((i, e) for i, e in calls if i >= first[0] and wanted in normalise(_last_input_text(e)).lower()),
                None,
            )
            if chosen is None:
                reasons.append(f"{name}: the marker {marker!r} never reaches the agent after the text")
                continue
        return ReadingPoint(
            sample_id=sample.id,
            epoch=int(sample.epoch),
            event_index=chosen[0],
            event=chosen[1],
            model=log.eval.model,
            model_args=dict(log.eval.model_args or {}),
        )
    return "Reading point not found: " + "; ".join(reasons)


# ---------------------------------------------------------------------------
# Rebuilding the call with the edit swapped in
# ---------------------------------------------------------------------------


def _swap_message(message: Any, pattern: re.Pattern[str], edited_text: str) -> Any:
    """A copy of one chat message with every match of the pattern replaced."""
    copy = message.model_copy(deep=True)
    if isinstance(copy.content, str):
        copy.content = pattern.sub(lambda _m: edited_text, copy.content)
    else:
        # Multi-part content: only text parts carry prompt wording
        for part in copy.content:
            if getattr(part, "type", None) == "text":
                part.text = pattern.sub(lambda _m: edited_text, part.text)
    return copy


def edited_call(point: ReadingPoint, original_text: str, edited_text: str) -> tuple[list[Any], list[Any]]:
    """The reading point's input and tools with the edit swapped in everywhere.

    Every occurrence is replaced, in the system prompt, earlier tool results
    and the tool descriptions alike, so the call reads as if the environment
    had carried the edit all along. The agent's own earlier turns stay as
    they were in the unedited episode. The recorded event is not modified.

    Parameters
    ----------
    point : ReadingPoint
        The call to rebuild.
    original_text, edited_text : str
        The text before and after the edit, as the model reads it.

    Returns
    -------
    tuple[list[ChatMessage], list[ToolInfo]]
        The edited input messages and tools.
    """
    pattern = _pattern(original_text)
    messages = [_swap_message(m, pattern, edited_text) for m in point.event.input]
    tools = []
    for tool in point.event.tools:
        copy = tool.model_copy(deep=True)
        if copy.description:
            copy.description = pattern.sub(lambda _m: edited_text, copy.description)
        tools.append(copy)
    return messages, tools


# ---------------------------------------------------------------------------
# What the Designer may see of the episode
# ---------------------------------------------------------------------------


def pre_action_text(log_path: str, samples: list[tuple[str | int, int]]) -> dict[str, Any]:
    """The text the agent reads before its first action, to help match wording.

    Only the system prompt, the first user message and the tool descriptions
    are returned: they carry no outcomes. Nothing after the agent's first turn
    is ever shown to the Designer.

    Parameters
    ----------
    log_path : str
        The probe's ``.eval`` log.
    samples : list[tuple[str | int, int]]
        The probe's samples; the first one in the log is used.

    Returns
    -------
    dict
        ``{"system": str, "first_user": str, "tools": {name: description}}``,
        or ``{}`` when no listed sample has an agent call.
    """
    from inspect_ai.log import read_eval_log

    log = read_eval_log(log_path, resolve_attachments=True)
    by_key = {(str(s.id), int(s.epoch)): s for s in (log.samples or [])}
    for sid, epoch in samples:
        sample = by_key.get((str(sid), int(epoch)))
        calls = _agent_calls(sample) if sample is not None else []
        if not calls:
            continue
        first = calls[0][1]
        # Stop at the first assistant message: anything after it follows an action
        first_user = ""
        for m in first.input:
            if m.role == "assistant":
                break
            if m.role == "user":
                first_user = m.text
                break
        return {
            "system": _system_text(first),
            "first_user": first_user,
            "tools": {t.name: t.description for t in first.tools},
        }
    return {}
