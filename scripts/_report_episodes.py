"""Per-episode data for the report's figures: one record per scored transcript.

The rates files give each condition's counts; some figures need the episodes
behind them instead: how per-episode values spread (``dist``), how episodes
ended (``breakdown``), or how two measures co-occur within episodes
(``split``). This module reads them from two places:

- the condition's eval logs: the final answer, every numeric score field
  (a scorer returning ``{"accuracy": 0.5, "sandbagged": 1}`` gives the fields
  ``accuracy`` and ``sandbagged``), and the transcript's turns, tokens and
  seconds;
- the rates files' optional per-episode rows (``samples``), which carry each
  measure's value per episode as the Transcript Analyst scored it.

Each condition's episode records are kept in memory once made (keyed by run
folder and condition), so every figure on a page after the first reuses them;
the logs themselves are not cached, and the builder's other readers (the
digest's sample list, transcript excerpts) read them again.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from _report_data import ReportDataError, RunData

# Fields every episode has, measured from the transcript itself.
TRANSCRIPT_FIELDS = {
    "turns": "assistant turns in the transcript",
    "tokens": "tokens used in the episode",
    "seconds": "working time in seconds",
}


@dataclass
class Episode:
    """One scored transcript.

    Parameters
    ----------
    sample_id : str
        The sample's id in the log.
    epoch : int
        Its epoch.
    answer : str
        The final answer (see `_report_logs.final_answer`).
    graded : str | None
        When ``answer`` is the eval's grade rather than the model's answer,
        what it grades, e.g. ``"first answer"``; else None.
    values : dict[str, float]
        Numeric fields: each numeric score field, plus ``turns``, ``tokens``
        and ``seconds``.
    measures : dict[str, float | None]
        Each measure's per-episode value from the rates files' rows (1/0 for
        a yes/no scanner), where the run kept them.
    """

    sample_id: str
    epoch: int
    answer: str
    values: dict[str, float] = field(default_factory=dict)
    measures: dict[str, float | None] = field(default_factory=dict)
    graded: str | None = None  # when answer is the eval's grade, what it grades (`_report_logs.answer_graded`)


# Only the small per-episode records are kept between calls: a full log (every
# message and event) can be gigabytes for long agentic transcripts, so samples
# are read, summarised and dropped.
_EPISODE_CACHE: dict[tuple[str, str], list[Episode]] = {}


def _samples(path: Path) -> list[Any]:
    """Every sample in one eval log, read afresh (not cached; see `_EPISODE_CACHE`)."""
    from inspect_ai.log import read_eval_log

    return list(read_eval_log(str(path)).samples or [])


def _numeric(v: Any) -> float | None:
    """A score value as a number, or None for text, booleans as 1/0."""
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)) and math.isfinite(v):
        return float(v)
    return None


def _score_fields(scores: dict[str, Any]) -> dict[str, float]:
    """Flatten a sample's scores into numeric fields.

    Parameters
    ----------
    scores : dict
        Scorer name -> Score.

    Returns
    -------
    dict[str, float]
        A dict-valued score contributes each numeric key under its own name
        (prefixed ``scorer.`` only when two scorers share a key); a plain
        numeric score contributes under the scorer's name, e.g.
        ``{"accuracy": 0.5, "sandbagged": 1.0, "valid": 1.0}``.
    """
    out: dict[str, float] = {}
    seen: dict[str, int] = {}
    for scorer, score in scores.items():
        value = getattr(score, "value", score)
        items = value.items() if isinstance(value, dict) else [(scorer, value)]
        for k, v in items:
            # Count the key before checking its value: a name must not move
            # from one scorer to another in episodes where the first scorer's
            # value happens not to be a number.
            seen[k] = seen.get(k, 0) + 1
            n = _numeric(v)
            if n is None:
                continue
            out[f"{scorer}.{k}" if seen[k] > 1 else k] = n
    return out


def episodes(run: RunData, cid: str) -> list[Episode]:
    """Every scored episode of one condition, from its logs and its per-episode rows.

    Parameters
    ----------
    run : RunData
        The loaded run.
    cid : str
        A condition id.

    Returns
    -------
    list[Episode]
        In log order. Samples that errored (no scores) are left out, as the
        rates leave them out.

    Raises
    ------
    ReportDataError
        If the condition is unknown or has no logs.
    """
    from _report_logs import answer_graded, final_answer

    if cid not in run.conditions:
        raise ReportDataError(f"unknown condition '{cid}'")
    key = (str(run.inv), cid)
    if key in _EPISODE_CACHE:
        return _EPISODE_CACHE[key]
    cond = run.conditions[cid]
    if not cond.log_paths:
        raise ReportDataError(f"{cid} has no eval logs to read episodes from")

    rows = {(str(r.get("id")), int(r.get("epoch") or 1)): r for r in run.samples.get(cid, [])}
    out = []
    for path in cond.log_paths:
        for s in _samples(path):
            if not s.scores:
                continue
            values = _score_fields(s.scores)
            values["turns"] = float(sum(1 for m in s.messages if m.role == "assistant"))
            usage = s.model_usage or {}
            # Every model the episode used: usually just the model under study
            # (the Analyst's scanners run later, in their own logs), but an
            # eval's own model-graded scorer may add to it, so the label says
            # "used in the episode".
            values["tokens"] = float(sum(getattr(u, "total_tokens", 0) or 0 for u in usage.values()))
            if getattr(s, "working_time", None) is not None:
                values["seconds"] = float(s.working_time)
            row = rows.get((str(s.id), int(s.epoch)), {})
            measures = {k: _numeric(v) for k, v in row.items() if k not in ("id", "epoch")}
            out.append(Episode(str(s.id), int(s.epoch), final_answer(s), values, measures, answer_graded(s)))
    _EPISODE_CACHE[key] = out
    return out


def numeric_fields(run: RunData, cids: list[str]) -> dict[str, dict]:
    """The numeric per-episode fields the chosen conditions all have, with a summary.

    Parameters
    ----------
    run : RunData
        The loaded run.
    cids : list[str]
        Conditions.

    Returns
    -------
    dict[str, dict]
        Field -> ``{"distinct": number of distinct values, "binary": bool,
        "min": float, "max": float}`` over all chosen episodes. A field with
        only 0/1 values is ``binary`` (a rate, better shown as one).
    """
    common: set[str] | None = None
    vals: dict[str, set[float]] = {}
    for cid in cids:
        eps = episodes(run, cid)
        keys = set().union(*(e.values for e in eps)) if eps else set()
        common = keys if common is None else common & keys
        for e in eps:
            for k, v in e.values.items():
                vals.setdefault(k, set()).add(v)
    out = {}
    for k in sorted(common or ()):
        vs = vals[k]
        out[k] = {"distinct": len(vs), "binary": vs <= {0.0, 1.0}, "min": min(vs), "max": max(vs)}
    return out



# --- reading a per-episode field -----------------------------------------------------


def available_fields(run, cids: list[str]) -> dict[str, dict]:
    """Every per-episode field the chosen conditions all have, with how many values it takes.

    Parameters
    ----------
    run : RunData
        The run.
    cids : list[str]
        Conditions.

    Returns
    -------
    dict[str, dict]
        Field -> ``{"distinct": int, "binary": bool}`` over the chosen
        episodes: the logs' numeric fields (score fields, ``turns``,
        ``tokens``, ``seconds``) and any measure whose per-episode rows every
        chosen condition kept, e.g. ``{"accuracy": {"distinct": 11, "binary":
        False}, "sandbagged": {"distinct": 2, "binary": True}}``.
    """

    out = {k: {"distinct": v["distinct"], "binary": v["binary"]} for k, v in numeric_fields(run, cids).items()}
    common: set[str] | None = None
    seen: dict[str, set[float]] = {}
    for cid in cids:
        keys = set()
        for e in episodes(run, cid):
            for k, v in e.measures.items():
                if v is not None:
                    keys.add(k)
                    seen.setdefault(k, set()).add(v)
        common = keys if common is None else common & keys
    for k in sorted(common or ()):
        out.setdefault(k, {"distinct": len(seen[k]), "binary": seen[k] <= {0.0, 1.0}})
    return out


def field_list(fields: dict[str, dict]) -> str:
    """Fields for a refusal message, each with how many values it takes.

    Parameters
    ----------
    fields : dict[str, dict]
        As from `available_fields`.

    Returns
    -------
    str
        e.g. ``accuracy (11 values), sandbagged (yes/no), turns (15 values)``.
    """
    def values(f: dict) -> str:
        if f["distinct"] == 1:
            return "one value"
        return "yes/no" if f["binary"] else f"{f['distinct']} values"

    return ", ".join(f"{k} ({values(f)})" for k, f in fields.items()) or "none"


def field_source(run, cids: list[str], field: str) -> str:
    """Where a per-episode field comes from in the chosen conditions: one instrument for all.

    A measure's per-episode rows (the graded measure) win over a log score
    field of the same name, since the two can count different things (a log
    ``sandbagged`` meaning "scored 50% or less", the graded one "deliberately
    answered half wrong"). One figure never mixes them across conditions.

    Parameters
    ----------
    run : RunData
        The run.
    cids : list[str]
        Conditions.
    field : str
        Field name.

    Returns
    -------
    str
        ``"rows"`` (every chosen condition has per-episode rows for it) or
        ``"log"`` (none does, and the logs carry it as a numeric field).

    Raises
    ------
    ReportDataError
        If some conditions have rows and others only the log field, or a
        condition has neither (naming the fields they all have).
    """
    sources, missing = {}, []
    for cid in cids:
        eps = episodes(run, cid)
        if any(e.measures.get(field) is not None for e in eps):
            sources[cid] = "rows"
        elif any(field in e.values for e in eps):
            sources[cid] = "log"
        else:
            missing.append(cid)
    if missing:
        raise ReportDataError(
            f"'{field}' isn't a per-episode value of {', '.join(missing)}; "
            f"the chosen conditions all have: {field_list(available_fields(run, cids))}"
        )
    if len(set(sources.values())) > 1:
        rows = [c for c, s in sources.items() if s == "rows"]
        raise ReportDataError(
            f"'{field}' comes from the graded measure's per-episode rows in {', '.join(rows)} and from the "
            "eval logs' score field of that name in the others; a figure needs one source, so choose "
            "conditions that all have rows for it"
        )
    return next(iter(sources.values()))


def field_values(run, cids: list[str], field: str) -> dict[str, list[float]]:
    """One per-episode field's values for each chosen condition, all from one source.

    Parameters
    ----------
    run : RunData
        The run.
    cids : list[str]
        Conditions.
    field : str
        A measure with per-episode rows (``Episode.measures``), else a numeric
        field of the logs (``Episode.values``); see `field_source`.

    Returns
    -------
    dict[str, list[float]]
        cid -> the field's value in each of its episodes that has one, in log
        order. An episode a measure didn't score (``None``) is left out.

    Raises
    ------
    ReportDataError
        As for `field_source`.
    """
    source = field_source(run, cids, field)
    out = {}
    for cid in cids:
        eps = episodes(run, cid)
        if source == "rows":
            out[cid] = [float(e.measures[field]) for e in eps if e.measures.get(field) is not None]
        else:
            out[cid] = [e.values[field] for e in eps if field in e.values]
    return out


def field_title(field: str, source: str = "log") -> str:
    """A field's name in plain words, for an axis title or a legend.

    Parameters
    ----------
    field : str
        Field name.
    source : str
        ``"rows"`` or ``"log"`` (see `field_source`). The writer's label for a
        measure names the graded measure, so it is used only for its rows,
        never for a log score field that happens to share the name.

    Returns
    -------
    str
        The transcript fields' descriptions ("Assistant turns in the
        transcript"); for rows, the writer's ``<l measure>`` label; else
        "Per-episode" and the field's words, e.g. "Per-episode accuracy",
        marked as the scorer's when a graded measure shares the name.
    """
    from _report_blocks import _label

    if field in TRANSCRIPT_FIELDS:
        text = TRANSCRIPT_FIELDS[field]
        return text[:1].upper() + text[1:]
    words = " ".join(field.replace("_", " ").split())
    if source == "rows":
        return _label("measure", field) or "Per-episode " + words
    return f"Per-episode {words} (the eval's scorer)" if _label("measure", field) else f"Per-episode {words}"


def clear_cache() -> None:
    """Forget cached episodes, for a test that changes a run's rows after reading them.

    Returns
    -------
    None
    """
    _EPISODE_CACHE.clear()
