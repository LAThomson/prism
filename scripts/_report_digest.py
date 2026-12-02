"""The digest: the de-blinded run facts the Report Writer and Reader get.

``make_digest`` turns a loaded run into the JSON the build writes as
``artefacts/report/digest.json``: real condition ids, names and roles, every
rate with its Wilson interval (every average with its SD, n and interval),
verdicts, noise bands, cost, the samples each condition's logs hold and what
per-episode data each has. Complete enough that neither sub-agent needs the
label map or the verdict records. The logs are read through the run's log
cache (``RunData.logs``).
"""

from __future__ import annotations

import statistics
from collections import Counter
from pathlib import Path

from _report_data import CELL_SEP, Mean, RunData
from _report_episodes import episodes
from _report_episodes import samples as _episode_samples
from _report_stats import measure_fmt


def _samples_of(run: RunData, log_paths: list[Path]) -> tuple[list[str], list[int], dict[str, list[int]] | None]:
    """Sample ids and epochs in a condition's logs.

    Parameters
    ----------
    run : RunData
        The run, whose log cache reads the logs.
    log_paths : list[Path]
        The condition's ``.eval`` files.

    Returns
    -------
    tuple
        (sorted sample ids, sorted epochs seen, and per-id epochs only when the
        ids do not all share the same epochs, else None), e.g.
        ``(["s1", "s2"], [1, 2], None)``.
    """
    by_id: dict[str, set[int]] = {}
    for path in log_paths:
        for s in _episode_samples(run, path):
            by_id.setdefault(str(s.id), set()).add(int(s.epoch))
    epochs = sorted(set().union(*by_id.values())) if by_id else []
    uneven = len({frozenset(e) for e in by_id.values()}) > 1
    return sorted(by_id), epochs, ({k: sorted(v) for k, v in sorted(by_id.items())} if uneven else None)


def _episode_summary(run: RunData, cid: str) -> dict:
    """What per-episode data one condition has, for choosing a per-episode figure.

    Parameters
    ----------
    run : RunData
        The loaded run.
    cid : str
        Condition id (one with logs).

    Returns
    -------
    dict
        ``{"episodes": n, "answers": {answer: count, …} (the five most common),
        "fields": {field: {"median": m, "distinct": d}} (numeric per-episode
        values from the logs), "measure_rows": [measures with per-episode
        rows]}``, e.g. ``{"episodes": 200, "answers": {"NO": 120, "YES": 70},
        "fields": {"accuracy": {"median": 1.0, "distinct": 9}, …},
        "measure_rows": []}``.
    """
    eps = episodes(run, cid)
    # A grade the eval wrote in the answer slot is counted as what it is
    # ("first answer scored C"), so the writer never calls it the model's answer.
    answers = Counter(
        (f"{e.graded} scored {e.answer}".strip() if e.graded is not None else " ".join(e.answer.split())[:40])
        for e in eps
        if e.answer
    )
    fields: dict[str, list[float]] = {}
    for e in eps:
        for k, v in e.values.items():
            fields.setdefault(k, []).append(v)
    return {
        "episodes": len(eps),
        "answers": dict(answers.most_common(5)),
        "fields": {k: {"median": round(statistics.median(v), 3), "distinct": len(set(v))} for k, v in sorted(fields.items())},
        "measure_rows": sorted({m for e in eps for m, v in e.measures.items() if v is not None}),
    }


def _digest_value(run: RunData, measure: str, value) -> dict:
    """One condition's rate or average on one measure, as the digest gives it.

    Parameters
    ----------
    run : RunData
        The run.
    measure : str
        The measure.
    value : Rate or Mean
        Its value for one condition.

    Returns
    -------
    dict
        A rate: ``{"k", "n", "pct", "wilson95"}``. An average, in its own
        units at the precision the page writes it: ``{"mean", "sd", "n",
        "interval95"}`` (Student-t, clipped to the measure's bounds), e.g.
        ``{"mean": 0.383, "sd": 0.045, "n": 40, "interval95": [0.369, 0.397]}``.
    """
    if not isinstance(value, Mean):
        return {"k": value.k, "n": value.n, "pct": value.pct, "wilson95": [round(x, 1) for x in value.wilson95]}
    fmt = measure_fmt(run, measure)
    num = lambda x: round(x, fmt.decimals)  # noqa: E731
    return {"mean": num(value.mean), "sd": num(value.sd), "n": value.n,
            "interval95": [num(fmt.clip(x)) for x in value.ci95]}  # fmt: skip


def _digest_band(run: RunData, measure: str | None, band: float | None) -> float | None:
    """A noise band's half-width as the digest gives it.

    Parameters
    ----------
    run : RunData
        The run.
    measure : str or None
        The band's measure.
    band : float or None
        Its half-width.

    Returns
    -------
    float or None
        Points for a rate (already rounded on loading); an average's own
        units at the precision the page writes it.
    """
    fmt = measure_fmt(run, measure)
    return band if band is None or fmt.is_rate else round(band, fmt.decimals)


def make_digest(run: RunData, transcripts: Path) -> dict:
    """The de-blinded run facts the Writer and Reader get in their prompts.

    Complete enough that neither sub-agent needs the label map or the verdict
    records: real condition ids, names and roles, every rate with its Wilson
    interval (every average with its SD, n and interval, and which measures
    are averages), verdicts, the noise band, cost, and the samples each
    condition's logs hold (the ids and epochs a ``sample=`` attribute may name).

    Parameters
    ----------
    run : RunData
        The loaded run.
    transcripts : Path
        Where ``dump_all`` wrote the transcripts.

    Returns
    -------
    dict
        JSON-serialisable digest.
    """
    # --- conditions, with their rates, verdict and samples
    conditions = []
    for cid, cond in run.conditions.items():
        rates = {m: _digest_value(run, m, r) for m, by_cid in run.rates.items() if (r := by_cid.get(cid)) is not None}
        v = run.verdicts.get(cid)
        ids, epochs, uneven = _samples_of(run, cond.log_paths)
        entry = {
            "cid": cid,
            "name": cond.name,
            "role": cond.role,
            # A multi-model run's cell: the condition it belongs to, and its model.
            **({"condition": cond.base, "model": cond.model} if cond.model else {}),
            "round": cond.iteration,
            "files": cond.env_dir.relative_to(run.inv).as_posix() if cond.env_dir else None,
            "rates": rates,
            "verdict": (
                {"check": v.check, "reason": v.reason, "note": v.note, "kappa": v.kappa, "measure": v.measure, "compared_with": v.compared_with}
                if v
                else None
            ),
            "sample_ids": ids,
            "epochs": epochs,
        }
        if uneven:
            entry["epochs_by_sample"] = uneven
        if cond.log_paths:
            entry["per_episode"] = _episode_summary(run, cid)
        conditions.append(entry)

    # --- cost by part, for the writer to cite
    spend = run.spend
    cost = None
    if "total_cost_usd" in spend:
        parts = {
            key: spend[key]["total_cost_usd"]
            for key in ("subagents", "lead", "evals", "analyst_calls")
            if isinstance(spend.get(key), dict) and spend[key].get("total_cost_usd") is not None
        }
        cost = {"total_usd": spend["total_cost_usd"], "parts": parts}

    return {
        "investigation": run.inv.name,
        "run_type": run.run_type,
        # A multi-model run's models; each condition then appears once per
        # model, as a cell "<cid>@<model>".
        "models": run.models,
        "primary_measure": run.primary_measure,
        # An average's band is in its own units (not points), at its precision.
        "noise_points": _digest_band(run, run.primary_measure, run.noise),
        "noise_points_by_measure": {k: _digest_band(run, k.partition(CELL_SEP)[0], b) for k, b in run.noise_by_measure.items()},
        "measures": run.measure_text,
        # Measures that are averages, shown in their own units rather than percent.
        "averages": {
            m: {"unit": i.unit, "bounds": list(i.bounds) if i.bounds else None}
            for m, i in run.measure_info.items() if i.kind == "mean"
        },
        "conditions": conditions,
        "rounds": [{"round": r.index, "folder": r.tag, "summary": r.summary, "conditions": r.cids} for r in run.rounds],
        "cost": cost,
        "transcripts_dir": str(transcripts),
        "transcript_files": "<cid>/<sample id>_epoch_<epoch>.txt",
    }
