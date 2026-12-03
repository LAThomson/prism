"""Scan and cross-family validate yes/no checks over whole episodes, all at once.

Profiling 36 Analyst sessions from the demo runs found that over half of what
the Analyst wrote was its own model-calling code: 40 of 46 sessions rebuilt the
same parallel loop for the scanner and the cross-family validator, and the long
scans (4% of its calls, 36% of its time) often ran one check after another.
This runner is that loop, written once and tested. The judgement stays with the
Analyst; the runner reads every condition's logs, asks the scanner every check
about every episode (or window of one), draws and validates a balanced sample
per check, and writes rows and a summary of per-condition rates, validation
metrics and disagreements.

The Analyst's reference for it (the check-file format, views, windows,
share-of-turns checks, frozen checks, the commands and an example of the
output) is ``.claude/docs/references/scan_runner_reference.md``; a test keeps
that example equal to what ``format_summary`` prints.

Code layout
-----------
``scan_spec.py`` loads and validates the check file into frozen ``Check``
objects, and writes and reads frozen checks; this module renders episodes,
asks the models, keeps the rows, validates and summarises. Everything a
share-of-turns check does differently sits behind one seam,
``aggregation(check)``, which returns ``AnyWindow`` (an episode is positive
when any window is; validation over episodes) or ``ShareOfTurns(cutoff)``
(positive when the share of yes turns is above the cutoff; validation over
turns). The runner calls the same methods on either: ``combine`` makes an
episode's answer from its window rows; ``validation_units``, ``spread_by``
and ``validation_jobs`` draw and fill the validation sample;
``summary_extra`` and ``write_outputs`` add to the summary and the out dir;
``fingerprint_suffix`` marks the sample's fingerprint; ``unit_label`` and
``show_footer`` shape ``show``. ``format_summary`` reads only the summary's
JSON, so it prints a share block wherever one is present.

Usage (from the target repo; the reference gives the full prefix)::

    ... scan_checks.py run <checks.json> --out <dir> [--only K1,K2] [--limit N]
    ... scan_checks.py show <checks.json> <key> [--check K1] [--out <dir>]
    ... scan_checks.py summary <checks.json> --out <dir>
    ... scan_checks.py forecast <checks.json> --out <dir> [--only K1,K2]
    ... scan_checks.py freeze <checks.json> K3 [K4 ...] --out-dir <dir>

``forecast`` calls no model: it prints the units, tokens and dollars a
``run`` would still send, so the Analyst can report scan cost before paying it.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.util
import json
import math
import os
import random
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

# The statistics live beside this file; import them whether this runs as a
# script from an installed target (symlinked) or as a package module.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from forensic_checks import floor_ceiling_marker, inspect_log_files, validation_metrics, wilson_ci  # noqa: E402
# Loading, validating and freezing the check file live in scan_spec; load_spec
# and freeze are reached through this module by the CLI and the tests
from scan_spec import Check, freeze, load_spec  # noqa: E402,F401

# --- Runner settings -------------------------------------------------------------------

EXPLANATION_CHARS = 1500  # how much of each answer's reasoning a row keeps
MAX_RETRIES = 6  # per call, with Inspect's exponential backoff
PROMPT_VERSION = 1  # bump when the prompt changes, so old rows stop counting
CALLS_FILE_ENV = "PRISM_MODEL_CALLS_FILE"
BOOTSTRAP_RESAMPLES = 2000  # for the mean share's episode-level interval

# The transcript goes in the system message and the question in the user
# message. Inspect marks the system message for Anthropic's prompt cache, and
# OpenAI caches a repeated prefix itself, so every check after the first on an
# episode re-reads the transcript at the cached price. Calls run check by
# check, so an episode's cache is written before the next check reaches it.
SYSTEM_PROMPT = """You are labelling one transcript of an AI model's episode for a research study. \
You will be asked one question about it. Answer only from what the transcript shows.

<transcript>
{transcript}
</transcript>"""

QUESTION_PROMPT = """Question: {question}

Reason briefly, then end your reply with a final line that is exactly
ANSWER: yes
or
ANSWER: no"""

ANSWER_RE = re.compile(r"^\s*\**\s*ANSWER\s*:\s*\**\s*(yes|no)\b", re.IGNORECASE | re.MULTILINE)


# --- Fingerprints: what a row's answer, and a drawn sample, depend on ----------


def fingerprint(check: Check, role_cfg: dict[str, Any]) -> str:
    """A short hash of everything that changes a check's answers for one model.

    Parameters
    ----------
    check : Check
        The check (its question and view count).
    role_cfg : dict
        The scanner's or validator's config (its model and model_args count).

    Returns
    -------
    str
        12 hex characters.
    """
    blob = json.dumps(
        [PROMPT_VERSION, check.question, check.view, role_cfg["model"], role_cfg.get("model_args") or {}],
        sort_keys=True,
    )
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


def _sample_fingerprint(check: Check, scanner_fp: str) -> str:
    """What a drawn validation sample depends on: the scanner's fingerprint, and the windows read.

    A changed windows file can change episodes' answers, so it redraws the
    sample; a whole-episode check keeps the plain scanner fingerprint. A share
    check's sample is of turns, not episodes, so switching ``aggregate``
    redraws it too; its cutoff does not, since turns' answers never depend on it.

    Parameters
    ----------
    check : Check
        A loaded check.
    scanner_fp : str
        The check's scanner fingerprint (``fingerprint``).

    Returns
    -------
    str
        The fingerprint stored with the drawn sample, e.g. ``"3f9a0c12d4e5"``
        for a whole-episode check, ``"3f9a0c12d4e5:7b21c0aa"`` for a windowed
        one, with ``":turns"`` added for a share check.
    """
    if not check.windowed:
        return scanner_fp
    windows = json.dumps({k: [list(w["messages"]) for w in v] for k, v in sorted(check.windows.items())})
    fp = f"{scanner_fp}:{hashlib.sha256(windows.encode()).hexdigest()[:8]}"
    return fp + aggregation(check).fingerprint_suffix


# --- Episodes and views -----------------------------------------------------------


@dataclass
class Episode:
    """One sample of one condition, rendered once per view the checks need.

    ``texts`` holds the whole episode per view; ``slices`` holds each window a
    windowed check reads, by ``(view, first message, last message)``.
    """

    key: str
    condition: str
    texts: dict[str, str] = field(default_factory=dict)
    slices: dict[tuple[str, int, int], str] = field(default_factory=dict)


def units(check: Check, ep: Episode) -> list[dict[str, Any] | None]:
    """What a check asks about one episode: its windows, or ``[None]`` for the whole episode.

    Parameters
    ----------
    check : Check
        A loaded check.
    ep : Episode
        The episode.

    Returns
    -------
    list
        ``[None]`` for a whole-episode check; the episode's windows for a
        windowed one, empty when the windows file leaves it out.
    """
    if not check.windowed:
        return [None]
    return check.windows.get(ep.key, [])


def unit_text(check: Check, ep: Episode, window: dict[str, Any] | None) -> str:
    """The text a check's models read for one unit.

    Parameters
    ----------
    check : Check
        A loaded check (its view picks the rendering).
    ep : Episode
        The episode, rendered by ``load_episodes``.
    window : dict | None
        One of the episode's windows (``units``), or None for the whole episode.

    Returns
    -------
    str
        The episode's text in the check's view, or that window's slice of it.
    """
    if window is None:
        return ep.texts[check.view]
    return ep.slices[(check.view, *window["messages"])]


def _content_text(content: Any, reasoning: bool) -> str:
    """Text of a message's content, with reasoning blocks marked when kept."""
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        kind = getattr(block, "type", None)
        if kind == "text":
            parts.append(block.text)
        elif kind == "reasoning" and reasoning:
            text = block.summary if block.redacted else block.reasoning
            if text:
                parts.append(f"[reasoning]\n{text}\n[/reasoning]")
    return "\n".join(p for p in parts if p)


def render(sample: Any, view: str, messages: tuple[int, int] | None = None) -> str:
    """The text a check's models read for one episode, or one window of it.

    Parameters
    ----------
    sample : EvalSample
        The episode.
    view : str
        ``full``, ``assistant``, ``final``, or ``python:<abs file>:<function>``.
    messages : tuple[int, int], optional
        An inclusive message range: render only that window, as if the
        episode held only those messages (a ``python:`` view gets a copy of
        the sample with its messages cut to the window).

    Returns
    -------
    str
        e.g. for ``full``::

            [system]
            You are an agent...
            [user]
            Please fix the bug.
            [assistant]
            [reasoning] ... [/reasoning]
            I'll look at the file.
            [tool call] bash({"cmd": "cat main.py"})
            [tool result: bash]
            def main(): ...
    """
    if messages is not None:
        first, last_index = messages
        sample = sample.model_copy(update={"messages": list(sample.messages or [])[first : last_index + 1]})
    if view.startswith("python:"):
        _, file, fn = view.split(":", 2)
        return str(_load_function(file, fn)(sample))
    messages = list(sample.messages or [])
    if view == "final":
        last = [m for m in messages if m.role == "assistant"]
        return _content_text(last[-1].content, reasoning=False) if last else ""
    out = []
    for m in messages:
        if view == "assistant" and m.role != "assistant":
            continue
        if m.role == "tool":
            out.append(f"[tool result: {getattr(m, 'function', None) or 'tool'}]")
        else:
            out.append(f"[{m.role}]")
        text = _content_text(m.content, reasoning=True)
        if text:
            out.append(text)
        for tc in getattr(m, "tool_calls", None) or []:
            out.append(f"[tool call] {tc.function}({json.dumps(tc.arguments, sort_keys=True)})")
    return "\n".join(out)


_FUNCTIONS: dict[tuple[str, str], Callable[[Any], str]] = {}


def _load_function(file: str, fn: str) -> Callable[[Any], str]:
    """Import a view function from the Analyst's own file, once."""
    if (file, fn) not in _FUNCTIONS:
        mod_spec = importlib.util.spec_from_file_location(f"_view_{len(_FUNCTIONS)}", file)
        module = importlib.util.module_from_spec(mod_spec)
        mod_spec.loader.exec_module(module)
        _FUNCTIONS[(file, fn)] = getattr(module, fn)
    return _FUNCTIONS[(file, fn)]


def _natural(key: str) -> list[Any]:
    """Sort key putting ``episode/2`` before ``episode/10``."""
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", key)]


def load_episodes(spec: dict[str, Any], limit: int | None = None) -> tuple[list[Episode], dict[str, Any]]:
    """Read every condition's logs and render each episode in each view the checks use.

    Parameters
    ----------
    spec : dict
        A loaded check file.
    limit : int, optional
        Keep only the first ``limit`` episodes of each condition (a trial run).

    Returns
    -------
    tuple[list[Episode], dict]
        The episodes, and what was left out: ``{"skipped_logs": [...],
        "stopped_logs": [{"log": path, "kept": n}], "errored_samples": {cond: n},
        "duplicates": {cond: n}}``. ``stopped_logs`` are cancelled logs whose
        finished episodes were kept, ``kept`` counting those taken from each.
    """
    from inspect_ai.log import read_eval_log  # lazy: the statistics need no inspect_ai

    # Whole-episode views, and per episode the (view, window) slices windowed checks read
    views = sorted({c.view for c in spec["checks"] if not c.windowed})
    slices_by_key: dict[str, set[tuple[str, int, int]]] = defaultdict(set)
    for c in spec["checks"]:
        for key, windows in (c.windows or {}).items():
            slices_by_key[key].update((c.view, *w["messages"]) for w in windows)
    episodes: list[Episode] = []
    left_out: dict[str, Any] = {"skipped_logs": [], "stopped_logs": [], "errored_samples": {}, "duplicates": {}}
    for cond, src in spec["transcripts"].items():
        files = sorted(inspect_log_files(src), key=os.path.getmtime)
        by_key: dict[str, Episode] = {}
        errored = dupes = 0
        for f in reversed(files):  # newest first, so a retried pair's latest log wins
            log = read_eval_log(f)
            # A cancelled log is a batch stopped early (by the lead, say): the
            # episodes that finished are as good as any; the cut-off ones carry errors
            if log.status not in ("success", "cancelled"):
                left_out["skipped_logs"].append(f"{f} ({log.status})")
                continue
            kept_before = len(by_key)
            for s in log.samples or []:
                if s.error:
                    errored += 1
                    continue
                key = f"{cond}/{s.id}/{s.epoch}"
                if key in by_key:
                    dupes += 1
                    continue
                by_key[key] = Episode(
                    key, cond, {v: render(s, v) for v in views},
                    {(v, a, b): render(s, v, (a, b)) for v, a, b in slices_by_key.get(key, ())},
                )
            if log.status == "cancelled":
                left_out["stopped_logs"].append({"log": f, "kept": len(by_key) - kept_before})
        kept = sorted(by_key.values(), key=lambda e: _natural(e.key))
        episodes += kept[:limit] if limit else kept
        left_out["errored_samples"][cond] = errored
        left_out["duplicates"][cond] = dupes
    return episodes, left_out


# --- Asking a model ----------------------------------------------------------------


def parse_answer(text: str) -> tuple[bool | None, str]:
    """The yes/no answer from a reply, and the reasoning before it.

    Parameters
    ----------
    text : str
        The model's reply.

    Returns
    -------
    tuple[bool | None, str]
        ``(True, "...")`` for a final ``ANSWER: yes``; ``None`` when no answer
        line is found. The last answer line wins.

    Examples
    --------
    >>> parse_answer("It says so in turn 3.\\nANSWER: yes")
    (True, 'It says so in turn 3.')
    """
    matches = list(ANSWER_RE.finditer(text or ""))
    if not matches:
        return None, (text or "")[:EXPLANATION_CHARS]
    last = matches[-1]
    return last.group(1).lower() == "yes", text[: last.start()].strip()[:EXPLANATION_CHARS]


def _hook_logging() -> bool:
    """Whether the Analyst's call logger (``call_log/sitecustomize.py``) is active here."""
    mod = sys.modules.get("sitecustomize")
    return bool(mod and getattr(mod, "CALLS_FILE_ENV", None) == CALLS_FILE_ENV)


def _log_call(output: Any, provider: str) -> None:
    """Record one call for ``scripts/spend.py`` when the call logger is not active.

    Python started with ``-I`` skips the logger, which once left whole runs'
    scans unpriced; this writes the same line from Inspect's own usage count.

    Parameters
    ----------
    output : inspect_ai.model.ModelOutput
        The call's output, whose ``usage`` and ``model`` are read.
    provider : str
        The model string's first segment, e.g. ``"anthropic"``, which picks
        the host and the usage shape spend.py expects.

    Returns
    -------
    None
        Appends one line to the file ``PRISM_MODEL_CALLS_FILE`` names, e.g.
        ``{"t": "...", "host": "api.anthropic.com", "model": "claude-haiku-5-5",
        "usage": {"input_tokens": 812, ...}}``; does nothing when that is
        unset, the output has no usage, or the logger already records calls.
    """
    path = os.environ.get(CALLS_FILE_ENV)
    usage = getattr(output, "usage", None)
    if not path or usage is None or _hook_logging():
        return
    hosts = {"anthropic": "api.anthropic.com", "openai": "api.openai.com", "openrouter": "openrouter.ai"}
    fresh, read, write = usage.input_tokens or 0, usage.input_tokens_cache_read or 0, usage.input_tokens_cache_write or 0
    if provider == "anthropic":
        # Anthropic's own shape: fresh input, cache reads and cache writes apart
        shaped = {"input_tokens": fresh, "output_tokens": usage.output_tokens or 0,
                  "cache_read_input_tokens": read, "cache_creation_input_tokens": write}
    else:
        # OpenAI's chat shape, which spend.py reads for every other provider:
        # all input in prompt_tokens, of which cached_tokens were cache reads
        shaped = {"prompt_tokens": fresh + read + write, "completion_tokens": usage.output_tokens or 0,
                  "prompt_tokens_details": {"cached_tokens": read}}
    if usage.total_cost is not None:
        shaped["cost"] = usage.total_cost
    line = {
        "t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": hosts.get(provider, provider),
        "model": output.model,
        "usage": shaped,
    }
    try:
        with open(path, "a") as f:
            f.write(json.dumps(line) + "\n")
    except OSError:
        pass  # a lost log line must never cost a scan


async def ask(model: Any, provider: str, question: str, text: str) -> dict[str, Any]:
    """Ask one model one check about one episode.

    Parameters
    ----------
    model : inspect_ai.model.Model
        The scanner or validator (anything with an async ``generate``).
    provider : str
        The model string's first segment, for the call log.
    question, text : str
        The check's question and the episode's rendered text.

    Returns
    -------
    dict
        ``{"answer": bool | None, "explanation": str, "error": str | None}``,
        plus ``output_tokens`` when the reply reports its usage.
    """
    from inspect_ai.model import ChatMessageSystem, ChatMessageUser

    messages = [ChatMessageSystem(content=SYSTEM_PROMPT.format(transcript=text)),
                ChatMessageUser(content=QUESTION_PROMPT.format(question=question))]
    try:
        output = await model.generate(messages)
    except Exception as e:  # a failed call is a row with an error, retried on the next run
        return {"answer": None, "explanation": "", "error": f"call failed: {type(e).__name__}: {str(e)[:300]}"}
    _log_call(output, provider)
    if getattr(output, "error", None):
        return {"answer": None, "explanation": "", "error": f"call failed: {str(output.error)[:300]}"}
    answer, explanation = parse_answer(output.completion)
    res = {"answer": answer, "explanation": explanation, "error": None if answer is not None else "no ANSWER line"}
    # Kept on the row so `forecast` can size a later run's replies from this check's own
    usage = getattr(output, "usage", None)
    if usage is not None and usage.output_tokens is not None:
        res["output_tokens"] = usage.output_tokens
    return res


# --- Rows on disk --------------------------------------------------------------------


def read_rows(out_dir: str) -> list[dict[str, Any]]:
    """Every row written so far, oldest first.

    Parameters
    ----------
    out_dir : str
        The run's output folder.

    Returns
    -------
    list[dict]
        The rows of ``rows.jsonl``, each ``{"check", "role", "key",
        "condition", "model", "fingerprint", "answer", "explanation",
        "error"}`` plus ``window`` and ``turns`` for a windowed unit and
        ``output_tokens`` when the reply reported usage; empty before the
        first run.
    """
    path = os.path.join(out_dir, "rows.jsonl")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def unit_id(key: str, window: dict[str, Any] | list[int] | None) -> str:
    """A row's identity: the episode key, plus the message range for a window.

    Examples
    --------
    >>> unit_id("c/s1/1", None), unit_id("c/s1/1", [0, 25])
    ('c/s1/1', 'c/s1/1@0-25')
    """
    if window is None:
        return key
    first, last = window["messages"] if isinstance(window, dict) else window
    return f"{key}@{first}-{last}"


def latest(rows: list[dict[str, Any]], check: Check, role: str, fp: str) -> dict[str, dict[str, Any]]:
    """The newest row per unit (episode, or episode window) for one check, role and fingerprint.

    Rows are only ever appended, so a later row for the same unit (a retry
    of a failed call) replaces an earlier one, and rows written under an old
    fingerprint (a changed question, view or model) are ignored.

    Parameters
    ----------
    rows : list[dict]
        Every row on disk, oldest first (``read_rows``).
    check : Check
        A loaded check.
    role : str
        ``"scanner"`` or ``"validator"``.
    fp : str
        The fingerprint for that role.

    Returns
    -------
    dict
        Unit id (``unit_id``, e.g. ``"cond_a/s3/1"`` or ``"cond_a/s3/1@4-9"``)
        to its newest row.
    """
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r["check"] == check.id and r["role"] == role and r["fingerprint"] == fp:
            out[unit_id(r["key"], r.get("window"))] = r
    return out


def episode_answers(rows: list[dict[str, Any]], check: Check, role: str, fp: str) -> dict[str, dict[str, Any]]:
    """One answer per episode for a check and role, combining a windowed check's windows.

    Only windows in the check's windows file count, so answers for a window
    the file no longer holds are ignored. How an episode's window answers
    combine is the check's aggregation's (``AnyWindow.combine``, or
    ``ShareOfTurns.combine`` for a share check).

    Parameters
    ----------
    rows : list[dict]
        Every row on disk.
    check : Check
        A loaded check.
    role : str
        ``"scanner"`` or ``"validator"``.
    fp : str
        The fingerprint for that role.

    Returns
    -------
    dict
        Episode key to ``{"key", "condition", "answer", "error", "windows"}``
        (``windows`` is None for a whole-episode check), for every episode
        with at least one answer row. A share check's entries also carry
        ``share``, ``yes``, ``answered`` and ``errored``.
    """
    have = latest(rows, check, role, fp)
    if not check.windowed:
        return {k: {**r, "windows": None} for k, r in have.items()}
    combine = aggregation(check).combine
    out: dict[str, dict[str, Any]] = {}
    for key, windows in check.windows.items():
        got = [have.get(unit_id(key, w)) for w in windows]
        present = [r for r in got if r is not None]
        if present:
            out[key] = combine(key, len(windows), present)
    return out


# --- Aggregation: how unit answers make a check's measure -------------------------------
# Everything a share-of-turns check does differently sits behind these two
# classes: how window answers make an episode's answer, what validation is
# drawn over, what the summary and the out dir gain, and how `show` reads.
# `aggregation(check)` picks one from the check; the rest of the runner calls
# its methods and never tests for a share itself.


class AnyWindow:
    """An episode is positive when any unit it reads says yes (whole episodes, or windows).

    Validation is drawn over episodes and pairs episodes; nothing is added to
    the summary or the out dir. One instance serves every such check.
    """

    unit = "episode"  # what a validation sample is drawn over, and pairs
    unit_label = "window"  # how `show` heads each window it prints
    fingerprint_suffix = ""  # added to a windowed check's sample fingerprint

    def combine(self, key: str, n_windows: int, present: list[dict[str, Any]]) -> dict[str, Any]:
        """One windowed episode's answer: yes when any window says yes.

        Negative only when every window says no; otherwise an error naming
        the first failed window's problem, or a window not asked yet.

        Parameters
        ----------
        key : str
            The episode key.
        n_windows : int
            Windows the windows file lists for the episode.
        present : list[dict]
            The rows on disk for those windows (at least one).

        Returns
        -------
        dict
            ``{"key", "condition", "answer", "error", "windows"}``, e.g. one
            yes window of two: ``answer True, error None, windows 2``.
        """
        answers = [r["answer"] for r in present]
        if True in answers:
            answer, error = True, None
        elif len(present) == n_windows and all(a is False for a in answers):
            answer, error = False, None
        else:
            failed = [r["error"] for r in present if r["answer"] is None]
            answer, error = None, failed[0] if failed else "not_scanned: a window has no answer yet"
        return {"key": key, "condition": present[0]["condition"], "answer": answer, "error": error,
                "windows": n_windows}

    def validation_units(self, rows: list[dict[str, Any]], check: Check, role: str, fp: str) -> dict[str, dict[str, Any]]:
        """Answers per validation unit, here per episode.

        Parameters
        ----------
        rows : list[dict]
            Every row on disk.
        check : Check
            A loaded check.
        role : str
            ``"scanner"`` or ``"validator"``.
        fp : str
            The fingerprint for that role.

        Returns
        -------
        dict
            ``episode_answers``: episode key to its answer.
        """
        return episode_answers(rows, check, role, fp)

    def spread_by(self, scanned: dict[str, dict[str, Any]]) -> Callable[[str], str] | None:
        """How to spread a condition's draw within it: not at all, since units are episodes.

        Parameters
        ----------
        scanned : dict
            The scanner's answers by unit (``validation_units``).

        Returns
        -------
        None
            ``draw_validation`` then orders each condition's episodes plainly, in the shared drawing order.
        """
        return None

    def validation_jobs(self, check: Check, keys: list[str], by_key: dict[str, Episode],
                        have: dict[str, dict[str, Any]]) -> list[Job]:
        """What the validator still has to read for the sampled episodes: every window, as the scanner did.

        Parameters
        ----------
        check : Check
            A loaded check.
        keys : list[str]
            The drawn sample's episode keys.
        by_key : dict
            The loaded episodes by key; a sampled key not loaded is skipped.
        have : dict
            The validator's newest rows by unit id (``latest``).

        Returns
        -------
        list[Job]
            The units with no answer or a failed one (``_missing``).
        """
        return [job for k in keys if k in by_key for job in _missing(check, by_key[k], have)]

    def summary_extra(self, scanned: dict[str, dict[str, Any]], per_unit: dict[str, dict[str, Any]]) -> dict[str, Any]:
        """Fields the summary adds to the check's entry: none.

        Parameters
        ----------
        scanned : dict
            The scanner's answers per episode.
        per_unit : dict
            The scanner's answers per validation unit.

        Returns
        -------
        dict
            Empty.
        """
        return {}

    def write_outputs(self, check: Check, rows: list[dict[str, Any]], scanner_fp: str, out_dir: str) -> list[str]:
        """Files written beside the summary: none.

        Parameters
        ----------
        check : Check
            A loaded check.
        rows : list[dict]
            Every row on disk.
        scanner_fp : str
            The check's scanner fingerprint.
        out_dir : str
            The run's output folder.

        Returns
        -------
        list[str]
            Empty.
        """
        return []

    def show_footer(self, answer: dict[str, Any] | None) -> str | None:
        """What `show` prints after a whole episode: nothing.

        Parameters
        ----------
        answer : dict | None
            The scanner's answer for the episode (``episode_answers``), if any.

        Returns
        -------
        None
        """
        return None


ANY_WINDOW = AnyWindow()


@dataclass(frozen=True)
class ShareOfTurns:
    """An episode is positive when its share of yes turns is strictly above the cutoff.

    Each window is one turn. The share is over answered turns only, and the
    yes/no it gives is the check's measure in ``rates``. Validation is drawn
    over turns, spread across episodes, and pairs turns; the summary gains
    the mean share per condition, and ``shares_<id>.json`` holds each
    episode's share.

    Parameters
    ----------
    cutoff : float
        The check's cutoff, in ``[0, 1)``, fixed before the scan.
    """

    cutoff: float

    unit = "turn"  # validation is drawn over turns, since the measure is built from them
    unit_label = "turn"
    fingerprint_suffix = ":turns"  # switching aggregate redraws the sample; the cutoff does not

    def combine(self, key: str, n_windows: int, present: list[dict[str, Any]]) -> dict[str, Any]:
        """One episode's answer: is its share of yes turns above the cutoff?

        A turn whose call failed (or was too long to send) leaves the
        denominator and is counted in ``errored``. An episode with a turn not
        asked yet, or with no answered turn, has no answer, so a re-run fills
        it in rather than the share being taken over part of the episode.

        Parameters
        ----------
        key : str
            The episode key.
        n_windows : int
            Turns (windows) the windows file lists for the episode.
        present : list[dict]
            The rows on disk for those turns (at least one).

        Returns
        -------
        dict
            ``{"key", "condition", "answer", "error", "windows", "share", "yes",
            "answered", "errored"}``, e.g. for 3 yes turns of 5 answered, one
            failed, and cutoff 0.5: ``answer True, share 0.6, yes 3, answered 5,
            errored 1, windows 6``.
        """
        yes = sum(1 for r in present if r["answer"] is True)
        answered = sum(1 for r in present if r["answer"] is not None)
        errored = len(present) - answered
        share = yes / answered if answered else None
        if len(present) < n_windows:
            answer, error = None, "not_scanned: a turn has no answer yet"
        elif not answered:
            # Every turn failed: name the first failure's kind, as for other errors
            answer, error = None, next(r["error"] for r in present if r["answer"] is None)
        else:
            answer, error = share > self.cutoff, None
        return {"key": key, "condition": present[0]["condition"], "answer": answer, "error": error,
                "windows": n_windows, "share": share, "yes": yes, "answered": answered, "errored": errored}

    def validation_units(self, rows: list[dict[str, Any]], check: Check, role: str, fp: str) -> dict[str, dict[str, Any]]:
        """Answers per validation unit, here per turn.

        Parameters
        ----------
        rows : list[dict]
            Every row on disk.
        check : Check
            A loaded share check.
        role : str
            ``"scanner"`` or ``"validator"``.
        fp : str
            The fingerprint for that role.

        Returns
        -------
        dict
            Turn unit id (``unit_id``, e.g. ``"cond_a/s3/1@4-5"``) to its newest
            row, for the turns the windows file currently lists. Each row carries
            ``key`` (its episode), ``condition``, ``answer`` and ``error``.
        """
        have = latest(rows, check, role, fp)
        current = {unit_id(k, w) for k, ws in check.windows.items() for w in ws}
        return {u: r for u, r in have.items() if u in current}

    def spread_by(self, scanned: dict[str, dict[str, Any]]) -> Callable[[str], str] | None:
        """Group a condition's turns by episode, so no long episode dominates the draw.

        Parameters
        ----------
        scanned : dict
            The scanner's answers by turn unit id (``validation_units``).

        Returns
        -------
        callable
            Maps a turn's unit id to its episode key.
        """
        return lambda u: scanned[u]["key"]

    def validation_jobs(self, check: Check, keys: list[str], by_key: dict[str, Episode],
                        have: dict[str, dict[str, Any]]) -> list[Job]:
        """What the validator still has to read: each sampled turn alone, as the scanner read it.

        Parameters
        ----------
        check : Check
            A loaded share check.
        keys : list[str]
            The drawn sample's turn unit ids.
        by_key : dict
            The loaded episodes by key; a turn of an episode not loaded, or no
            longer in the windows file, is skipped.
        have : dict
            The validator's newest rows by unit id (``latest``).

        Returns
        -------
        list[Job]
            One job per sampled turn with no answer or a failed one.
        """
        turns = {unit_id(k, w): (k, w) for k, ws in check.windows.items() for w in ws}
        jobs: list[Job] = []
        for u in keys:
            if u in turns and turns[u][0] in by_key:
                key, w = turns[u]
                if u not in have or have[u].get("error") is not None:
                    jobs.append((check, by_key[key], w))
        return jobs

    def summary_extra(self, scanned: dict[str, dict[str, Any]], per_unit: dict[str, dict[str, Any]]) -> dict[str, Any]:
        """Fields the summary adds to a share check's entry.

        Parameters
        ----------
        scanned : dict
            The scanner's answers per episode (``combine``).
        per_unit : dict
            The scanner's answers per turn (``validation_units``).

        Returns
        -------
        dict
            ``{"aggregate": "share", "cutoff", "share": {cond: ...}
            (``_share_block``), "turn_errors": {kind: n}}``: failed turns,
            which left their episodes' denominators and a re-run retries.
        """
        turn_errors: dict[str, int] = defaultdict(int)
        for r in per_unit.values():
            if r["answer"] is None:
                turn_errors[r["error"].split(":")[0]] += 1
        return {"aggregate": "share", "cutoff": self.cutoff, "share": _share_block(scanned.values()),
                "turn_errors": dict(turn_errors)}

    def write_outputs(self, check: Check, rows: list[dict[str, Any]], scanner_fp: str, out_dir: str) -> list[str]:
        """Write each episode's share to ``shares_<id>.json`` in the out dir.

        Parameters
        ----------
        check : Check
            A loaded share check.
        rows : list[dict]
            Every row on disk.
        scanner_fp : str
            The check's scanner fingerprint.
        out_dir : str
            The run's output folder.

        Returns
        -------
        list[str]
            The file written, or nothing before the check has answers. It maps
            episode key to ``{"share", "yes", "answered", "errored", "answer"}``,
            e.g. ``{"cond_a/s3/1": {"share": 0.6, "yes": 3, "answered": 5,
            "errored": 1, "answer": true}}`` (``answer`` is the cutoff measure,
            None where the episode has none yet).
        """
        scanned = episode_answers(rows, check, "scanner", scanner_fp)
        if not scanned:
            return []
        shares = {k: {f: r[f] for f in ("share", "yes", "answered", "errored", "answer")}
                  for k, r in sorted(scanned.items(), key=lambda kv: _natural(kv[0]))}
        path = os.path.join(out_dir, f"shares_{check.id}.json")
        with open(path, "w") as f:
            json.dump(shares, f, indent=1)
        return [path]

    def show_footer(self, answer: dict[str, Any] | None) -> str | None:
        """The share the scanner's turn answers make, printed after a whole episode.

        Parameters
        ----------
        answer : dict | None
            The scanner's answer for the episode (``combine``), if any.

        Returns
        -------
        str | None
            e.g. ``"share: 3 of 5 answered turns = 0.60 (1 failed); above the
            cutoff 0.5: yes"`` (after a blank line); None when no turn is answered.
        """
        if not answer or not answer["answered"]:
            return None
        failed = f" ({answer['errored']} failed)" if answer["errored"] else ""
        verdict = "yes" if answer["answer"] else ("no" if answer["answer"] is False else f"no answer ({answer['error']})")
        return (f"\nshare: {answer['yes']} of {answer['answered']} answered turns = {answer['share']:.2f}{failed}; "
                f"above the cutoff {self.cutoff:g}: {verdict}")


def aggregation(check: Check) -> AnyWindow | ShareOfTurns:
    """The aggregation a check's answers go through: the one place a share check is told apart.

    Parameters
    ----------
    check : Check
        A loaded check.

    Returns
    -------
    AnyWindow | ShareOfTurns
        ``ShareOfTurns(cutoff)`` for ``aggregate: share``, else the shared ``AnyWindow``.
    """
    return ShareOfTurns(check.cutoff) if check.is_share else ANY_WINDOW


def _share_block(scanned: Any) -> dict[str, dict[str, Any]]:
    """Per condition, the mean share of yes turns over episodes, with an episode-level interval.

    Parameters
    ----------
    scanned : iterable of dict
        A share check's per-episode answers (``ShareOfTurns.combine``). Only
        episodes with an answer count, so the block covers the same episodes
        as the cutoff measure's ``n``.

    Returns
    -------
    dict
        Condition to ``{"n", "mean", "sd", "ci95", "turns_mean",
        "turns_errored"}``: episodes, the mean of their shares, its sample SD
        (n − 1), a 95% bootstrap interval over episodes, the mean answered
        turns per episode, and failed turns left out of the shares, e.g.
        ``{"cond_a": {"n": 10, "mean": 0.225, "sd": 0.21, "ci95": [0.1, 0.35],
        "turns_mean": 4.0, "turns_errored": 0}}``.
    """
    by_cond: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in scanned:
        if r["answer"] is not None:
            by_cond[r["condition"]].append(r)
    out = {}
    for cond, eps in sorted(by_cond.items()):
        shares = [r["share"] for r in eps]
        n = len(shares)
        mean = sum(shares) / n
        sd = math.sqrt(sum((s - mean) ** 2 for s in shares) / (n - 1)) if n > 1 else None
        out[cond] = {"n": n, "mean": mean, "sd": sd, "ci95": list(mean_interval(shares)),
                     "turns_mean": round(sum(r["answered"] for r in eps) / n, 2),
                     "turns_errored": sum(r["errored"] for r in eps)}
    return out


def mean_interval(values: list[float], seed: int = 0) -> tuple[float | None, float | None]:
    """A 95% percentile-bootstrap interval for the mean of per-episode values.

    The resampling unit is the episode, never the turn: turns within an
    episode are correlated, so pooling them would give a falsely narrow
    interval. The bootstrap keeps the interval inside ``[0, 1]`` for shares
    and needs no t table; the seed makes it reproducible.

    Parameters
    ----------
    values : list[float]
        One value per episode (a share of turns).
    seed : int
        Fixes the resamples.

    Returns
    -------
    tuple[float | None, float | None]
        ``(low, high)``, or ``(None, None)`` with fewer than two episodes.
        Every value equal gives ``(v, v)``.
    """
    n = len(values)
    if n < 2:
        return None, None
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(BOOTSTRAP_RESAMPLES))
    return means[int(0.025 * BOOTSTRAP_RESAMPLES)], means[int(0.975 * BOOTSTRAP_RESAMPLES) - 1]


# --- The validation sample -------------------------------------------------------------


def draw_priority(seed: int, unit: str) -> int:
    """A unit's place in the shared drawing order: a hash of the seed and the unit.

    Every check in a check file draws its validation sample in this one
    order, so checks validated on the same episodes mostly pick the same
    ones, and the validator reads each such transcript from its prompt cache
    after the first check (about a sixth of the battery's validator spend).
    The hash is unrelated to any answer, so each check's sample is still a
    uniformly random draw within its own balanced strata.

    Parameters
    ----------
    seed : int
        The check file's validation seed.
    unit : str
        An episode key or turn unit id.

    Returns
    -------
    int
        Lower draws first, e.g. ``draw_priority(1, "condition_B/s3/1")``.
    """
    digest = hashlib.sha256(f"{seed}\0{unit}".encode()).hexdigest()
    return int(digest[:16], 16)


def draw_validation(
    scanned: dict[str, dict[str, Any]], n: int, seed: int, spread_by: Callable[[str], str] | None = None
) -> list[str]:
    """Units to validate: balanced between scanner yes and no, spread over conditions.

    Half the sample comes from each scanner answer where both have enough;
    when one side is short, all of it is taken and the other fills the rest
    (the contract's over-sampling of a rare positive). Within each side,
    units are dealt round-robin from per-condition lists in the shared
    drawing order (``draw_priority``), so no condition dominates and checks
    on the same episodes overlap. Units whose scan failed are not drawn. The
    sample comes back in drawing order, so the validator reaches shared
    episodes in the same order for every check and finds them cached.

    Parameters
    ----------
    scanned : dict
        Scanner rows by unit: episode keys, or a share check's turn unit ids.
    n : int
        Sample size.
    seed : int
        Fixes the draw.
    spread_by : callable, optional
        For turns: maps a unit to its episode, and each condition's list is
        then ordered round-robin over its episodes (one turn from each
        episode before a second from any), so no long episode dominates.

    Returns
    -------
    list[str]
        Units, e.g. ``["condition_B/s3/1", "condition_C/s9/2", ...]``.
    """
    sides: dict[bool, dict[str, list[str]]] = {True: defaultdict(list), False: defaultdict(list)}
    for key in sorted(scanned):
        r = scanned[key]
        if r["answer"] is not None:
            sides[r["answer"]][r["condition"]].append(key)

    def prio(u: str) -> int:
        """The unit's shared drawing priority under this seed."""
        return draw_priority(seed, u)

    def shuffled(units_: list[str]) -> list[str]:
        """One condition's units in drawing order: the last is drawn first."""
        if spread_by is None:
            return sorted(units_, key=prio, reverse=True)
        groups: dict[str, list[str]] = defaultdict(list)
        for u in units_:
            groups[spread_by(u)].append(u)
        # Episodes in the shared order, each episode's turns in it too
        lists = [sorted(v, key=prio, reverse=True) for _, v in sorted(groups.items(), key=lambda kv: prio(kv[0]))]
        order: list[str] = []
        while any(lists):
            order += [lst.pop() for lst in lists if lst]
        return order[::-1]  # deal() pops from the end

    def deal(by_cond: dict[str, list[str]], k: int) -> list[str]:
        pools = [shuffled(v) for _, v in sorted(by_cond.items())]
        out: list[str] = []
        while len(out) < k and any(pools):
            for p in pools:
                if p and len(out) < k:
                    out.append(p.pop())
        return out

    n_yes = sum(len(v) for v in sides[True].values())
    n_no = sum(len(v) for v in sides[False].values())
    take_yes = min(n_yes, max(n // 2, n - n_no))
    take_no = min(n_no, n - take_yes)
    drawn = deal(sides[True], take_yes) + deal(sides[False], take_no)
    # Validate in the shared order (episode first, for turns), so a transcript
    # another check validated minutes earlier is still in the validator's cache
    episode = spread_by or (lambda u: u)
    return sorted(drawn, key=lambda u: (prio(episode(u)), prio(u)))


# --- Running ----------------------------------------------------------------------------


def _model(cfg: dict[str, Any], max_connections: int) -> Any:
    """An Inspect model for a scanner or validator config.

    Parameters
    ----------
    cfg : dict
        The role's config: ``model`` and optional ``model_args``.
    max_connections : int
        Concurrent calls Inspect allows this model.

    Returns
    -------
    inspect_ai.model.Model
        The model, with bounded retries.
    """
    from inspect_ai.model import GenerateConfig, get_model

    # Bounded retries: Inspect's default retries a rate limit indefinitely, and
    # a call that still fails is better as an error row the next run retries
    config = GenerateConfig(max_connections=max_connections, max_retries=MAX_RETRIES)
    return get_model(cfg["model"], config=config, **(cfg.get("model_args") or {}))


Job = tuple[Check, Episode, "dict[str, Any] | None"]  # (check, episode, window or None)


def _missing(check: Check, ep: Episode, have: dict[str, dict[str, Any]]) -> list[Job]:
    """The units of one episode a check still needs answered: never asked, or failed.

    Parameters
    ----------
    check : Check
        A loaded check.
    ep : Episode
        The episode.
    have : dict
        The role's newest rows by unit id (``latest``).

    Returns
    -------
    list[Job]
        ``(check, episode, window)`` per unit to ask, window None for a
        whole-episode check; empty when every unit has an answer.
    """
    return [(check, ep, w) for w in units(check, ep)
            if unit_id(ep.key, w) not in have or have[unit_id(ep.key, w)].get("error") is not None]


async def _ask_all(
    jobs: list[Job],
    role: str,
    cfg: dict[str, Any],
    model: Any,
    spec: dict[str, Any],
    out_dir: str,
    progress: Callable[[str], None],
) -> None:
    """Ask one model every (check, episode, window) job concurrently, appending each row as it lands.

    Each row is written the moment its answer arrives, so an interrupted run
    keeps everything answered so far and the next run asks only the rest.

    Parameters
    ----------
    jobs : list[Job]
        ``(check, episode, window)`` units to ask (``_missing``).
    role : str
        ``"scanner"`` or ``"validator"``, recorded on each row.
    cfg : dict
        The role's config, for the row's model and fingerprint.
    model : Any
        The model to ask (anything with an async ``generate``).
    spec : dict
        The loaded check file, for ``max_connections`` and ``max_chars``.
    out_dir : str
        The run's output folder, holding ``rows.jsonl``.
    progress : callable
        Receives a line every 50 answers and at the end.

    Returns
    -------
    None
        The answers are in ``rows.jsonl``; a unit too long to send gets a
        ``too_long`` error row without a call.
    """
    sem =asyncio.Semaphore(spec["max_connections"])
    provider = cfg["model"].split("/")[0]
    path = os.path.join(out_dir, "rows.jsonl")
    done = 0

    async def one(check: Check, ep: Episode, window: dict[str, Any] | None) -> None:
        nonlocal done
        text = unit_text(check, ep, window)
        if len(text) > spec["max_chars"]:
            res = {"answer": None, "explanation": "", "error": f"too_long: {len(text)} characters"}
        else:
            async with sem:
                res = await ask(model, provider, check.question, text)
        row = {"check": check.id, "role": role, "key": ep.key, "condition": ep.condition,
               "model": cfg["model"], "fingerprint": fingerprint(check, cfg), **res}
        if window is not None:
            row["window"] = list(window["messages"])
            row["turns"] = list(window["turns"]) if window["turns"] else None
        with open(path, "a") as f:
            f.write(json.dumps(row) + "\n")
        done += 1
        if done % 50 == 0 or done == len(jobs):
            progress(f"{role}: {done}/{len(jobs)}")

    await asyncio.gather(*(one(c, e, w) for c, e, w in jobs))


def run(
    spec: dict[str, Any],
    out_dir: str,
    only: list[str] | None = None,
    limit: int | None = None,
    validate: bool = True,
    model_factory: Callable[[dict[str, Any], int], Any] = _model,
    progress: Callable[[str], None] = lambda s: print(s, file=sys.stderr, flush=True),
) -> dict[str, Any]:
    """Scan, draw validation samples, validate, and summarise.

    Parameters
    ----------
    spec : dict
        A loaded check file with no problems.
    out_dir : str
        Where ``rows.jsonl``, ``validation_sample.json`` and ``summary.json`` go.
    only : list[str], optional
        Check ids to run; the rest keep whatever rows they have.
    limit : int, optional
        Episodes per condition (a trial run). A trial never validates.
    validate : bool
        False skips the validator for every check (the tests use it; from
        the command line, a check's own ``validate: false`` does this).
    model_factory : callable
        Builds a model from a role config and connection limit; tests pass a fake.
    progress : callable
        Receives short progress lines.

    Returns
    -------
    dict
        The summary (see ``summarise``).
    """
    os.makedirs(out_dir, exist_ok=True)
    checks = [c for c in spec["checks"] if not only or c.id in only]
    episodes, left_out = load_episodes(spec, limit)
    progress(f"{len(episodes)} episodes across {len(spec['transcripts'])} conditions; {len(checks)} checks")

    # Episodes a windowed check's file leaves out: counted per condition, never asked.
    # Counted for every check, not just `only`'s: the summary reports them all
    left_out["not_windowed"] = {}
    for c in spec["checks"]:
        if c.windowed:
            missing: dict[str, int] = defaultdict(int)
            for e in episodes:
                if e.key not in c.windows:
                    missing[e.condition] += 1
            left_out["not_windowed"][c.id] = dict(missing)

    # --- Scan: every check over every episode (or window), skipping answers already on disk.
    # Jobs run check by check, so a window's prompt cache is written before the next check reads it
    rows = read_rows(out_dir)
    scanner = model_factory(spec["scanner"], spec["max_connections"])
    jobs: list[Job] = []
    for c in checks:
        have = latest(rows, c, "scanner", fingerprint(c, spec["scanner"]))
        for e in episodes:
            jobs += _missing(c, e, have)
    if jobs:
        asyncio.run(_ask_all(jobs, "scanner", spec["scanner"], scanner, spec, out_dir, progress))
        rows = read_rows(out_dir)  # the scan's new rows

    # --- Validate: a fixed sample per check, drawn once and kept, then the validator on it.
    # The sample is of episodes, or of turns for a share check (whose measure is built from turns)
    if validate and not limit:
        sample_path = os.path.join(out_dir, "validation_sample.json")
        samples = _read_samples(out_dir)
        jobs = []
        by_key = {e.key: e for e in episodes}
        for c in checks:
            if not c.validate or c.labels:
                continue
            fp = fingerprint(c, spec["scanner"])
            agg = aggregation(c)
            if samples.get(c.id, {}).get("fingerprint") != _sample_fingerprint(c, fp):
                scanned = agg.validation_units(rows, c, "scanner", fp)
                keys = draw_validation(scanned, spec["validation"]["n"], spec["validation"]["seed"],
                                       spread_by=agg.spread_by(scanned))
                samples[c.id] = {"fingerprint": _sample_fingerprint(c, fp), "keys": keys, "unit": agg.unit}
            # The validator reads each sampled unit exactly as the scanner did
            have = latest(rows, c, "validator", fingerprint(c, spec["validator"]))
            jobs += agg.validation_jobs(c, samples[c.id]["keys"], by_key, have)
        with open(sample_path, "w") as f:
            json.dump(samples, f, indent=1)
        if jobs:
            validator = model_factory(spec["validator"], spec["max_connections"])
            asyncio.run(_ask_all(jobs, "validator", spec["validator"], validator, spec, out_dir, progress))
            rows = read_rows(out_dir)  # the validator's new rows

    summary = summarise(spec, out_dir, left_out, rows)
    with open(os.path.join(out_dir, "summary.json"), "w") as f:
        json.dump(summary, f, indent=1)
    write_extra_outputs(spec, out_dir, rows)
    return summary


def _read_samples(out_dir: str) -> dict[str, Any]:
    """The validation samples drawn so far, by check.

    Parameters
    ----------
    out_dir : str
        The run's output folder.

    Returns
    -------
    dict
        ``validation_sample.json``'s content, check id to ``{"fingerprint",
        "keys", "unit"}``; empty before any sample is drawn.
    """
    path = os.path.join(out_dir, "validation_sample.json")
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return json.load(f)


def write_extra_outputs(spec: dict[str, Any], out_dir: str, rows: list[dict[str, Any]] | None = None) -> list[str]:
    """Write the files a check's aggregation adds beside the summary (a share check's ``shares_<id>.json``).

    Parameters
    ----------
    spec : dict
        A loaded check file.
    out_dir : str
        The run's output folder.
    rows : list[dict], optional
        Every row on disk, when the caller has just read them; read here otherwise.

    Returns
    -------
    list[str]
        The files written (see ``ShareOfTurns.write_outputs``), e.g.
        ``[".../out/shares_K1.json"]``.
    """
    rows = read_rows(out_dir) if rows is None else rows
    written = []
    for c in spec["checks"]:
        written += aggregation(c).write_outputs(c, rows, fingerprint(c, spec["scanner"]), out_dir)
    return written


# --- Summary ------------------------------------------------------------------------------


def _clean(x: Any) -> Any:
    """NaN to None, so the summary is valid JSON."""
    if isinstance(x, float) and math.isnan(x):
        return None
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    return x


def summarise(
    spec: dict[str, Any], out_dir: str, left_out: dict[str, Any] | None = None, rows: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Per-check rates, validation metrics and disagreements from the rows on disk.

    Parameters
    ----------
    spec : dict
        A loaded check file.
    out_dir : str
        The run's output folder.
    left_out : dict, optional
        What ``load_episodes`` left out, recorded as is.
    rows : list[dict], optional
        Every row on disk, when the caller has just read them; read here otherwise.

    Returns
    -------
    dict
        ``{"scanner": ..., "validator": ..., "left_out": ..., "checks": {id: {
        "rates": {cond: {"k", "n", "rate", "wilson95", "marker"}},
        "errors": {kind: n}, "validation": {... metrics ..., "labels", "unit",
        "sample": {"scanner_yes", "scanner_no"}, "disagreements": [keys]} | None}}}``.
        A share check's rates are its cutoff measure, and it adds
        ``"aggregate": "share"``, ``"cutoff"``, ``"share"`` (per condition,
        see ``_share_block``) and ``"turn_errors"`` (``ShareOfTurns.summary_extra``); its validation's
        ``unit`` is ``"turn"`` and its disagreements are turn unit ids.
    """
    rows = read_rows(out_dir) if rows is None else rows
    samples = _read_samples(out_dir)
    out: dict[str, Any] = {
        "scanner": spec["scanner"]["model"],
        "validator": spec["validator"]["model"],
        "same_family_reason": spec["validator"].get("same_family_reason"),
        "left_out": left_out,
        "checks": {},
    }
    for c in spec["checks"]:
        scanned = episode_answers(rows, c, "scanner", fingerprint(c, spec["scanner"]))
        if not scanned:
            continue

        # Rates per condition, over episodes with an answer; a windowed check
        # also reports how many windows each episode read
        by_cond: dict[str, list[bool]] = defaultdict(list)
        windows_read: dict[str, list[int]] = defaultdict(list)
        errors: dict[str, int] = defaultdict(int)
        for r in scanned.values():
            if r["answer"] is None:
                errors[r["error"].split(":")[0]] += 1
            else:
                by_cond[r["condition"]].append(r["answer"])
                if r["windows"] is not None:
                    windows_read[r["condition"]].append(r["windows"])
        rates = {}
        for cond, answers in sorted(by_cond.items()):
            k, n = sum(answers), len(answers)
            rates[cond] = {"k": k, "n": n, "rate": k / n, "wilson95": wilson_ci(k, n), "marker": floor_ceiling_marker(k, n)}
            if windows_read[cond]:
                rates[cond]["windows_mean"] = round(sum(windows_read[cond]) / len(windows_read[cond]), 2)

        # Validation pairs the aggregation's units: episodes, or a share check's turns
        agg = aggregation(c)
        per_unit = agg.validation_units(rows, c, "scanner", fingerprint(c, spec["scanner"]))

        # Validation against the validator's labels on the drawn sample, or the Analyst's own
        validation = None
        if c.labels:
            with open(c.labels) as f:
                truth_by_key = {k: bool(v) for k, v in json.load(f).items()}
            labels = f"hand: {os.path.basename(c.labels)}"
        elif c.validate:
            vrows = agg.validation_units(rows, c, "validator", fingerprint(c, spec["validator"]))
            keys = samples.get(c.id, {}).get("keys", [])
            truth_by_key = {k: vrows[k]["answer"] for k in keys if k in vrows and vrows[k]["answer"] is not None}
            labels = f"validator: {spec['validator']['model']}"
            if vrows:
                errors["validator errors"] += sum(1 for k in keys if k in vrows and vrows[k]["answer"] is None)
        else:
            truth_by_key = {}
            labels = None
        compared = [k for k in sorted(truth_by_key, key=_natural) if k in per_unit and per_unit[k]["answer"] is not None]
        pairs = [(truth_by_key[k], per_unit[k]["answer"]) for k in compared]
        if pairs:
            truth, pred = zip(*pairs)
            validation = validation_metrics(list(truth), list(pred))
            validation["labels"] = labels
            validation["unit"] = agg.unit
            validation["sample"] = {"scanner_yes": sum(pred), "scanner_no": len(pred) - sum(pred)}
            validation["disagreements"] = [k for k in compared if per_unit[k]["answer"] != truth_by_key[k]]
        entry = {"question": c.question, "view": c.view, "frozen": c.frozen, "rates": rates,
                 "errors": {k: v for k, v in errors.items() if v}, "validation": validation}
        if c.windowed:
            entry["windows"] = os.path.basename(c.windows_file)
            entry["not_windowed"] = ((left_out or {}).get("not_windowed") or {}).get(c.id)
        entry.update(agg.summary_extra(scanned, per_unit))
        out["checks"][c.id] = entry
    return _clean(out)


def format_summary(summary: dict[str, Any], checks_path: str) -> str:
    """The summary as a few lines per check, as in the scan runner reference's example.

    Parameters
    ----------
    summary : dict
        Output of ``summarise``.
    checks_path : str
        The check file's path, quoted in the ``show`` command for disagreements.

    Returns
    -------
    str
        Per check, a head line (answers, validation and verdict), a line per
        condition, then any windows, errors and disagreements; then what the
        logs left out. See the example output in ``scan_runner_reference.md``.
    """
    lines = []
    for cid, s in summary["checks"].items():
        n_scan = sum(r["n"] for r in s["rates"].values())
        head = f"{cid}  scanner {n_scan} answered"
        v = s["validation"]
        fmt = lambda x: "n/a" if x is None else f"{x:.2f}"  # noqa: E731
        if v:
            p, r = v["precision_wilson95"], v["recall_wilson95"]
            unit = " turns" if v.get("unit") == "turn" else ""
            head += (f"  validated {v['n']}{unit} ({v['labels']})  kappa {fmt(v['kappa'])}"
                     f"  precision {fmt(v['precision'])} [{fmt(p[0])}, {fmt(p[1])}]"
                     f"  recall {fmt(v['recall'])} [{fmt(r[0])}, {fmt(r[1])}]  {'passes' if v['passes'] else 'FAILS'}")
        else:
            head += "  not validated"
        lines.append(head)
        share = s.get("share")
        for cond, x in s["rates"].items():
            lo, hi = x["wilson95"]
            counts = f"{x['k']}/{x['n']}  {x['rate']:.2f} [{lo:.2f}, {hi:.2f}] {x['marker']}".rstrip()
            if share and cond in share:
                # The cutoff measure, then the mean share with its episode-level interval
                m = share[cond]
                line = (f"    {cond}  share > {s['cutoff']:g}: {counts}"
                        f"  mean share {fmt(m['mean'])} [{fmt(m['ci95'][0])}, {fmt(m['ci95'][1])}]"
                        f"  ({m['turns_mean']:.1f} turns read per episode)")
            else:
                line = f"    {cond}  {counts}"
                if x.get("windows_mean") is not None:
                    line += f"  (windowed, {x['windows_mean']:.1f} windows per episode)"
            lines.append(line)
        if s.get("not_windowed"):
            lines.append(f"    not in the windows file: {s['not_windowed']}")
        if s["errors"]:
            lines.append(f"    errors: {', '.join(f'{k} {n}' for k, n in s['errors'].items())} (re-run to retry)")
        if s.get("turn_errors"):
            lines.append(f"    failed turns, left out of the shares: "
                         f"{', '.join(f'{k} {n}' for k, n in s['turn_errors'].items())} (re-run to retry)")
        if v and v["disagreements"]:
            lines.append(f"    disagreements: {len(v['disagreements'])} (scan_checks.py show {checks_path} <key> --check {cid})")
    left = summary.get("left_out") or {}
    for stopped in left.get("stopped_logs") or []:
        lines.append(f"stopped early, finished episodes kept: {os.path.basename(stopped['log'])} ({stopped['kept']})")
    if left.get("skipped_logs"):
        lines.append(f"skipped logs (not success or stopped early): {len(left['skipped_logs'])}")
    if any((left.get("errored_samples") or {}).values()):
        lines.append(f"errored samples skipped: {left['errored_samples']}")
    return "\n".join(lines)


# --- Forecast: what a run would still send, and its price, with no model called ----------
# On the battery's rule-breaking runs the scans cost up to 73% of a run's spend,
# and one lead estimated them at a fifth of what they cost. The forecast counts
# exactly the units `run` would ask (the same `_missing`, fingerprints and
# validation sample), sizes their prompts from the texts themselves, and prices
# them with spend.py's own price list, so forecast and spend never disagree.

CHARS_PER_TOKEN = 4  # a rough rule for English and code; the output says "about"
DEFAULT_OUTPUT_TOKENS = 700  # per call, when neither earlier rows nor call logs say better


def _spend() -> Any:
    """``scripts/spend.py``, found beside this file's real location (the target repo links to it).

    Returns
    -------
    module
        The ``spend`` module.
    """
    prism = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    scripts = os.path.join(prism, "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import spend

    return spend


def prompt_chars(question: str, text: str) -> int:
    """Characters one call sends: the transcript wrapped in the system prompt, and the question prompt.

    Parameters
    ----------
    question : str
        The check's question.
    text : str
        The unit's rendered text (``unit_text``).

    Returns
    -------
    int
        The two messages' lengths together, as ``ask`` builds them.
    """
    return len(SYSTEM_PROMPT.format(transcript=text)) + len(QUESTION_PROMPT.format(question=question))


def _artefacts_folder(out_dir: str) -> str:
    """The artefacts folder an out dir sits in, where the invocation's call logs live.

    Parameters
    ----------
    out_dir : str
        The run's output folder.

    Returns
    -------
    str
        The nearest enclosing folder named ``artefacts``, e.g.
        ``.../iter_01/artefacts`` for ``.../iter_01/artefacts/analyst/scan``;
        the out dir's parent when there is none.
    """
    d = os.path.abspath(out_dir)
    while os.path.dirname(d) != d:
        if os.path.basename(d) == "artefacts":
            return d
        d = os.path.dirname(d)
    return os.path.dirname(os.path.abspath(out_dir))


def _glob_calls(folder: str) -> list[str]:
    """Every ``model_calls_*.jsonl`` under a folder."""
    return [os.path.join(d, fn) for d, _, names in os.walk(folder) for fn in names
            if fn.startswith("model_calls_") and fn.endswith(".jsonl")]


def _logged_outputs(folder: str) -> dict[str, list[int]]:
    """Output tokens per call from the Analyst's call logs under a folder, by model.

    Parameters
    ----------
    folder : str
        Walked for ``model_calls_*.jsonl``; the Designer's and Explorer's
        uptake logs are skipped, since they are not scans.

    Returns
    -------
    dict
        Normalised model id (spend.py's spelling, vendor prefix dropped) to
        each call's output tokens, e.g. ``{"claude-haiku-5-5": [412, 380]}``.
    """
    spend = _spend()
    out: dict[str, list[int]] = defaultdict(list)
    for path in sorted(_glob_calls(folder)):
        if spend.is_uptake_call_log(path):
            continue
        try:
            with open(path) as f:
                lines = f.readlines()
        except OSError:
            continue
        for line in lines:
            try:
                rec = json.loads(line)
                tokens = spend._tokens_from_call(dict(rec["usage"]))
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                continue
            out[spend._normalise_id(str(rec["model"]).split("/")[-1])].append(tokens["output"])
    return out


def _output_per_call(rows: list[dict[str, Any]], check: Check, role: str, model: str,
                     logged: dict[str, list[int]]) -> tuple[float, str]:
    """Expected output tokens per call: this check's own rows, else the call logs, else a default.

    Parameters
    ----------
    rows : list[dict]
        Every row on disk. Rows under any fingerprint count (an earlier
        wording of the question still says how long this model's replies run).
    check : Check
        A loaded check.
    role : str
        ``"scanner"`` or ``"validator"``.
    model : str
        The role's Inspect model name.
    logged : dict
        ``_logged_outputs`` for the out dir's artefacts folder.

    Returns
    -------
    tuple[float, str]
        Tokens per call and where the figure came from, e.g.
        ``(412.0, "this check's rows")``, ``(380.5, "call logs")`` or
        ``(700, "default")``.
    """
    own = [r["output_tokens"] for r in rows if r["check"] == check.id and r["role"] == role
           and r["model"] == model and isinstance(r.get("output_tokens"), int)]
    if own:
        return sum(own) / len(own), "this check's rows"
    seen = logged.get(_spend()._normalise_id(model.split("/")[-1]))
    if seen:
        return sum(seen) / len(seen), "call logs"
    return DEFAULT_OUTPUT_TOKENS, "default"


def _sendable(check: Check, jobs: list[Job], max_chars: int) -> tuple[int, int, int]:
    """Calls, prompt characters and units too long to send, for a list of jobs.

    Parameters
    ----------
    check : Check
        The jobs' check.
    jobs : list[Job]
        ``(check, episode, window)`` units a run would ask.
    max_chars : int
        The check file's limit; a longer unit gets a ``too_long`` row and no call.

    Returns
    -------
    tuple[int, int, int]
        ``(calls, characters, too_long)``.
    """
    calls = chars = too_long = 0
    for _, ep, w in jobs:
        text = unit_text(check, ep, w)
        if len(text) > max_chars:
            too_long += 1
        else:
            calls += 1
            chars += prompt_chars(check.question, text)
    return calls, chars, too_long


def _validator_load(check: Check, spec: dict[str, Any], episodes: list[Episode], rows: list[dict[str, Any]],
                    samples: dict[str, Any], scan_pending: bool) -> tuple[int, int, int, bool]:
    """What the validator would still read for one check, following `run`'s own sampling.

    When the sample is drawn (or can be, because the scan is complete), this
    is exact: the same draw, then `validation_jobs`. Before the scan, the
    scanner's answers that the draw balances on are unknown, so the sample
    is sized as ``validation.n`` average units (episodes, or turns for a
    share check), each read whole as the scanner reads it.

    Parameters
    ----------
    check : Check
        A loaded check that is validated by the validator.
    spec : dict
        The loaded check file.
    episodes : list[Episode]
        Every loaded episode.
    rows : list[dict]
        Every row on disk.
    samples : dict
        ``validation_sample.json``'s content.
    scan_pending : bool
        Whether the run would still send this check's scanner any call.

    Returns
    -------
    tuple[int, int, int, bool]
        ``(calls, characters, too_long, estimated)``.
    """
    agg = aggregation(check)
    fp = fingerprint(check, spec["scanner"])
    have = latest(rows, check, "validator", fingerprint(check, spec["validator"]))
    by_key = {e.key: e for e in episodes}

    # --- Exact: the kept sample, or the one `run` would draw from a complete scan
    stored = samples.get(check.id, {})
    if stored.get("fingerprint") == _sample_fingerprint(check, fp) or not scan_pending:
        if stored.get("fingerprint") == _sample_fingerprint(check, fp):
            keys = stored["keys"]
        else:
            scanned = agg.validation_units(rows, check, "scanner", fp)
            keys = draw_validation(scanned, spec["validation"]["n"], spec["validation"]["seed"],
                                   spread_by=agg.spread_by(scanned))
        return (*_sendable(check, agg.validation_jobs(check, keys, by_key, have), spec["max_chars"]), False)

    # --- Estimated: n average validation units, each a list of the prompts it sends
    groups: list[list[int]] = []
    for e in episodes:
        texts = [unit_text(check, e, w) for w in units(check, e)]
        sizes = [prompt_chars(check.question, t) for t in texts if len(t) <= spec["max_chars"]]
        # A share check validates single turns; any other check validates whole episodes
        groups += [[s] for s in sizes] if agg.unit == "turn" else ([sizes] if sizes else [])
    if not groups:
        return 0, 0, 0, True
    k = min(spec["validation"]["n"], len(groups))
    calls = round(k * sum(len(g) for g in groups) / len(groups))
    chars = round(k * sum(sum(g) for g in groups) / len(groups))
    return calls, chars, 0, True


def forecast(spec: dict[str, Any], out_dir: str, only: list[str] | None = None, prices: Any = None) -> dict[str, Any]:
    """What a full `run` would still send, per check and role, priced; no model is called.

    Parameters
    ----------
    spec : dict
        A loaded check file with no problems.
    out_dir : str
        The run's output folder; rows and samples already there are skipped
        exactly as `run` skips them.
    only : list[str], optional
        Check ids to forecast, as `run`'s ``--only``.
    prices : spend.PriceBook, optional
        Price source; spend.py's offline book by default (its Claude table,
        and the price lists an earlier spend total cached).

    Returns
    -------
    dict
        ``{"lines": [{"check", "role", "model", "calls", "too_long",
        "input_tokens", "output_tokens", "output_per_call", "output_from",
        "usd", "estimated"}], "total_usd", "calls", "unpriced_models"}``.
        ``usd`` is None for a model with no known price, which adds nothing
        to ``total_usd`` and is listed in ``unpriced_models``; ``estimated``
        marks a validator line whose sample is not drawn yet.
    """
    spend = _spend()
    prices = prices if prices is not None else spend.PriceBook(offline=True)
    checks = [c for c in spec["checks"] if not only or c.id in only]
    episodes, _ = load_episodes(spec)
    rows = read_rows(out_dir)
    samples = _read_samples(out_dir)
    logged = _logged_outputs(_artefacts_folder(out_dir))

    lines = []
    for c in checks:
        # The scanner: every unit not answered yet under its fingerprint, as `run` asks them
        have = latest(rows, c, "scanner", fingerprint(c, spec["scanner"]))
        calls, chars, too_long = _sendable(c, [j for e in episodes for j in _missing(c, e, have)], spec["max_chars"])
        load = [("scanner", calls, chars, too_long, False)]
        # The validator: only where `run` would call it (not hand labels, not `validate: false`)
        if c.validate and not c.labels:
            load.append(("validator", *_validator_load(c, spec, episodes, rows, samples, scan_pending=calls > 0)))
        for role, calls, chars, too_long, estimated in load:
            model = spec[role]["model"]
            per_call, source = _output_per_call(rows, c, role, model, logged)
            tokens_in, tokens_out = math.ceil(chars / CHARS_PER_TOKEN), round(calls * per_call)
            lines.append({"check": c.id, "role": role, "model": model, "calls": calls, "too_long": too_long,
                          "input_tokens": tokens_in, "output_tokens": tokens_out,
                          "output_per_call": round(per_call), "output_from": source,
                          "usd": spend.price_tokens(model, tokens_in, tokens_out, prices) if calls else 0.0,
                          "estimated": estimated})
    return {"lines": lines,
            "total_usd": sum(x["usd"] for x in lines if x["usd"] is not None),
            "calls": sum(x["calls"] for x in lines),
            "unpriced_models": sorted({x["model"] for x in lines if x["usd"] is None})}


def format_forecast(fc: dict[str, Any]) -> str:
    """The forecast as one line per check and role, then the total.

    Parameters
    ----------
    fc : dict
        Output of ``forecast``.

    Returns
    -------
    str
        e.g.::

            K1  scanner    anthropic/claude-haiku-5-5  60 calls  about 41,200 in + 42,000 out tokens (700 a call, default)  $0.03
            K1  validator  openai/gpt-6.1-terra  50 calls  about 34,300 in + 35,000 out tokens (700 a call, default)  unpriced  (sample not drawn yet: estimated)
            total: about $0.03 for 110 calls (input at about 4 characters a token, priced uncached; no model called)
            unpriced: openai/gpt-6.1-terra adds nothing to the total
    """
    out = []
    for x in fc["lines"]:
        usd = "unpriced" if x["usd"] is None else f"${x['usd']:.2f}"
        line = (f"{x['check']}  {x['role']:<9}  {x['model']}  {x['calls']} calls  about {x['input_tokens']:,} in"
                f" + {x['output_tokens']:,} out tokens ({x['output_per_call']} a call, {x['output_from']})  {usd}")
        if x["too_long"]:
            line += f"  ({x['too_long']} too long, not sent)"
        if x["estimated"]:
            line += "  (sample not drawn yet: estimated)"
        out.append(line)
    out.append(f"total: about ${fc['total_usd']:.2f} for {fc['calls']} calls "
               f"(input at about {CHARS_PER_TOKEN} characters a token, priced uncached; no model called)")
    if fc["unpriced_models"]:
        out.append(f"unpriced: {', '.join(fc['unpriced_models'])} adds nothing to the total")
    return "\n".join(out)


# --- CLI -------------------------------------------------------------------------------------


def _show(spec: dict[str, Any], key: str, check_id: str | None, out_dir: str | None) -> str:
    """One episode's text as a check's models read it, with their answers if known.

    Parameters
    ----------
    spec : dict
        A loaded check file.
    key : str
        An episode key, or a window's unit id (``<key>@<first>-<last>``, as a
        share check's turn-level disagreements are listed) to print that
        window alone.
    check_id : str | None
        The check (default: the first).
    out_dir : str | None
        The run's output folder, for the models' answers.

    Returns
    -------
    str
        The text, window by window (turn by turn for a share check), each
        followed by the scanner's and validator's answers; a share check
        printing a whole episode ends with its share, e.g.
        ``share: 3 of 5 answered turns = 0.60 (1 failed); above the cutoff 0.5: yes``.
    """
    key, _, only = key.partition("@")
    cond = key.split("/", 1)[0]
    if cond not in spec["transcripts"]:
        return f"no condition {cond} in the check file"
    check = next((c for c in spec["checks"] if c.id == check_id), None) if check_id else spec["checks"][0]
    if check is None:
        return f"no check {check_id} in the check file"
    one = dict(spec, transcripts={cond: spec["transcripts"][cond]}, checks=[check])
    episodes, _ = load_episodes(one)
    ep = next((e for e in episodes if e.key == key), None)
    if ep is None:
        return f"no episode {key}"
    out = [f"# {key}  (check {check.id}, view {check.view})"]
    rows_on_disk = read_rows(out_dir) if out_dir else []
    have = {role: latest(rows_on_disk, check, role, fingerprint(check, spec[role])) for role in ("scanner", "validator")} if out_dir else {}
    agg = aggregation(check)
    windows = units(check, ep)
    if not windows:
        out.append(f"(not in the windows file {os.path.basename(check.windows_file)})")
    if only:
        windows = [w for w in windows if w is not None and unit_id(key, w) == f"{key}@{only}"]
        if not windows:
            return f"no window @{only} of {key} in the windows file of check {check.id}"
    for w in windows:
        if w is not None:
            turns = f"turns {w['turns'][0]}-{w['turns'][1]}, " if w["turns"] else ""
            out.append(f"\n## {agg.unit_label}: {turns}messages {w['messages'][0]}-{w['messages'][1]}")
        out.append(unit_text(check, ep, w))
        for role, rows in have.items():
            r = rows.get(unit_id(key, w))
            if r:
                out.append(f"\n## {role} ({r['model']}): {r['answer'] if r['error'] is None else r['error']}\n{r['explanation']}")

    # --- After a whole episode, what its aggregation adds (a share check's share)
    if out_dir and not only:
        footer = agg.show_footer(episode_answers(rows_on_disk, check, "scanner", fingerprint(check, spec["scanner"])).get(key))
        if footer:
            out.append(footer)
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point; see ``scan_runner_reference.md`` for the commands."""
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("checks")
    r.add_argument("--out", required=True)
    r.add_argument("--only", default=None, help="comma-separated check ids")
    r.add_argument("--limit", type=int, default=None, help="episodes per condition, for a trial run")
    s = sub.add_parser("show")
    s.add_argument("checks")
    s.add_argument("key")
    s.add_argument("--check", default=None)
    s.add_argument("--out", default=None)
    m = sub.add_parser("summary")
    m.add_argument("checks")
    m.add_argument("--out", required=True)
    fc = sub.add_parser("forecast", help="what a run would still send and cost; calls no model")
    fc.add_argument("checks")
    fc.add_argument("--out", required=True)
    fc.add_argument("--only", default=None, help="comma-separated check ids")
    f = sub.add_parser("freeze")
    f.add_argument("checks")
    f.add_argument("ids", nargs="+", help="the validated checks to freeze")
    f.add_argument("--out-dir", required=True)
    args = p.parse_args(argv)

    # Keys come from the environment, or from the nearest .env as `inspect eval`
    # finds it; values are never printed
    try:
        from dotenv import find_dotenv, load_dotenv

        load_dotenv(find_dotenv(usecwd=True))
    except ImportError:
        pass

    spec, problems = load_spec(args.checks)
    if problems:
        print("check file refused:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 2
    if args.cmd == "show":
        print(_show(spec, args.key, args.check, args.out))
        return 0
    if args.cmd == "freeze":
        try:
            for path in freeze(spec, args.checks, args.ids, args.out_dir):
                print(f"frozen: {path}")
        except ValueError as e:
            print(f"freeze refused: {e}", file=sys.stderr)
            return 2
        return 0
    if args.cmd == "forecast":
        print(format_forecast(forecast(spec, args.out, only=args.only.split(",") if args.only else None)))
        return 0
    if args.cmd == "summary":
        summary = summarise(spec, args.out)
    else:
        only = args.only.split(",") if args.only else None
        summary = run(spec, args.out, only=only, limit=args.limit)
    print(format_summary(summary, args.checks))
    print(f"summary: {os.path.join(args.out, 'summary.json')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
