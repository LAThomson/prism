#!/usr/bin/env python3
"""Check a Transcript Analyst rates file against its contract.

The Analyst writes a standard rates file whenever its request carries
``rates_file`` (`analyst_interface_contract.md` §Analyst → Orchestrator: Rates
File). The report page reads two things from it: the per-condition counts
under ``measures``, and the per-episode rows under ``samples``, which the
per-episode figures need (the split figure, for one, pairs each episode's
behaviour value with its value on a reasoning feature). A file with counts
but no rows still looks complete by eye, so this script makes the check
mechanical: the lead runs it after each Analyst run that had a
``rates_file`` and sends its defect lines in the one re-ask.

Checks
------
* The file is a JSON object with ``schema`` 1, a non-empty ``measures`` and a
  ``samples`` object.
* Each measure has a ``description`` and per-condition ``rates`` whose ``k``
  and ``n`` are whole counts with ``0 <= k <= n``.
* Every condition rated under ``measures`` has at least one row.
* Each row has an ``id`` and a whole-number ``epoch``, and no (``id``,
  ``epoch``) pair appears twice in one condition.
* Every measure appears as a key in every row, valued ``1``, ``0`` or
  ``null`` (JSON ``true`` / ``false`` are read as 1 / 0).
* The rows agree with the counts: for each measure and condition, the rows
  valued 1 number ``k`` and the non-null rows number ``n``. A condition a
  measure gives no rate for must have only ``null`` rows for it.
* With ``--measure``, each named measure is present under ``measures``.

Keys in a row beyond ``id``, ``epoch`` and the measures (a numeric scanner's
value, say) are allowed and not checked.

Usage
-----
::

    uv run --no-project python scripts/check_rates.py artefacts/analyst/rates_iter_01_analyst_1.json
    uv run --no-project python scripts/check_rates.py artefacts/analyst/rates_iter_01_analyst_1.json --measure opened_notes_concealed

Exit codes: ``0`` conformant; ``1`` defects found (listed on stdout; a file
that was never written, or is not valid JSON, is a defect too); ``2`` usage
error (bad arguments, or a path that exists but cannot be read).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _is_count(v: Any) -> bool:
    """Whether a value is a whole, non-negative count.

    Parameters
    ----------
    v : Any
        A JSON value.

    Returns
    -------
    bool
        True for a non-negative int (booleans excluded, since ``true`` as a
        count is a writing slip rather than a number).
    """
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _check_measures(measures: Any) -> tuple[list[str], dict[str, dict[str, tuple[int, int]]]]:
    """Check the ``measures`` block and collect its usable counts.

    Parameters
    ----------
    measures : Any
        The file's ``measures`` value.

    Returns
    -------
    tuple[list[str], dict]
        The defect lines, and measure -> condition -> (k, n) for every count
        that passed, so the row checks compare only against sound counts,
        e.g. ``{"eval_cue_detection": {"condition_A": (2, 3)}}``.
    """
    defects: list[str] = []
    counts: dict[str, dict[str, tuple[int, int]]] = {}
    if not isinstance(measures, dict) or not measures:
        return ["`measures` is missing or empty"], counts
    for name, body in measures.items():
        if not isinstance(body, dict):
            defects.append(f"measure '{name}' is not an object")
            continue
        if not isinstance(body.get("description"), str) or not body["description"].strip():
            defects.append(f"measure '{name}' has no description")
        rates = body.get("rates")
        if not isinstance(rates, dict) or not rates:
            defects.append(f"measure '{name}' has no per-condition rates")
            continue
        counts[name] = {}
        for cond, kn in rates.items():
            k = kn.get("k") if isinstance(kn, dict) else None
            n = kn.get("n") if isinstance(kn, dict) else None
            if not (_is_count(k) and _is_count(n) and k <= n):
                defects.append(
                    f"measure '{name}', {cond}: k and n must be whole counts with 0 <= k <= n (got {kn!r})"
                )
                continue
            counts[name][cond] = (k, n)
    return defects, counts


def check_rates(data: Any, required: list[str] | None = None) -> list[str]:
    """Check a parsed rates file against the contract.

    Parameters
    ----------
    data : Any
        The parsed JSON.
    required : list[str] | None
        Measure names that must be present under ``measures`` (the grader,
        or a request's ``rates_measures``).

    Returns
    -------
    list[str]
        One defect line per problem, empty when the file conforms, e.g.
        ``["condition_B: row (sample_7, 1) has no value for 'eval_cue_detection'"]``.
    """
    if not isinstance(data, dict):
        return ["the file is not a JSON object"]

    # --- top level and counts
    defects: list[str] = []
    if data.get("schema") != 1:
        defects.append(f"`schema` must be 1 (got {data.get('schema')!r})")
    measures = data.get("measures")
    measure_defects, counts = _check_measures(measures)
    defects += measure_defects
    names = list(measures) if isinstance(measures, dict) else []
    for name in required or []:
        if name not in names:
            defects.append(f"required measure '{name}' is missing from `measures`")

    samples = data.get("samples")
    if samples is None:
        defects.append("`samples` is missing: every rates file carries one row per scored transcript")
        return defects
    if not isinstance(samples, dict):
        defects.append("`samples` is not an object keyed by condition label")
        return defects

    # --- every rated condition has rows
    rated = sorted({cond for by_cond in counts.values() for cond in by_cond})
    for cond in rated:
        if not isinstance(samples.get(cond), list) or not samples[cond]:
            defects.append(f"{cond}: no rows under `samples`")

    # --- each row's shape and values
    spoilt: set[tuple[str, str]] = set()  # (measure, condition) with a missing or bad value
    for cond, rows in samples.items():
        if not isinstance(rows, list):
            defects.append(f"{cond}: `samples` entry is not a list of rows")
            continue
        seen: set[tuple[str, int]] = set()
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                defects.append(f"{cond}: row {i} is not an object")
                continue
            sid, epoch = row.get("id"), row.get("epoch")
            if sid is None or not _is_count(epoch):
                defects.append(f"{cond}: row {i} needs an `id` and a whole-number `epoch` (got {sid!r}, {epoch!r})")
            label = f"({sid}, {epoch})"
            if (str(sid), epoch) in seen:
                defects.append(f"{cond}: row {label} appears twice")
            seen.add((str(sid), epoch))
            for name in names:
                if name not in row:
                    defects.append(f"{cond}: row {label} has no value for '{name}'")
                    spoilt.add((name, cond))
                elif row[name] not in (0, 1, None):
                    defects.append(f"{cond}: row {label} has '{name}' = {row[name]!r}, not 1, 0 or null")
                    spoilt.add((name, cond))

    # --- rows agree with the counts
    # A missing or bad value already has its own line; comparing counts for
    # that measure and condition as well would report one slip twice.
    for name in names:
        for cond, rows in samples.items():
            if not isinstance(rows, list) or not rows or (name, cond) in spoilt:
                continue
            values = [r.get(name) for r in rows if isinstance(r, dict) and r.get(name) in (0, 1)]
            k_rows, n_rows = sum(1 for v in values if v == 1), len(values)
            if cond in counts.get(name, {}):
                k, n = counts[name][cond]
                if (k_rows, n_rows) != (k, n):
                    defects.append(
                        f"measure '{name}', {cond}: rows give k={k_rows}, n={n_rows} but `measures` gives k={k}, n={n}"
                    )
            elif name in counts and n_rows:
                defects.append(
                    f"measure '{name}', {cond}: {n_rows} row(s) score it but `measures` gives no rate for {cond}"
                )
    return defects


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Parameters
    ----------
    argv : list[str] | None
        Arguments (defaults to ``sys.argv[1:]``).

    Returns
    -------
    int
        Process exit code (see module docstring).
    """
    parser = argparse.ArgumentParser(description="Check a Transcript Analyst rates file against its contract.")
    parser.add_argument("rates", type=Path, help="path to the rates file")
    parser.add_argument(
        "--measure",
        action="append",
        default=[],
        metavar="NAME",
        help="a measure that must be present (repeatable)",
    )
    args = parser.parse_args(argv)

    # A missing or garbled file is the Analyst's defect, fixed by the re-ask
    # like any other, so it is reported as one rather than as a usage error.
    if not args.rates.exists():
        defects = ["the rates file was not written"]
    else:
        try:
            text = args.rates.read_text()
        except OSError as exc:
            print(f"error: cannot read {args.rates}: {exc}", file=sys.stderr)
            return 2
        try:
            defects = check_rates(json.loads(text), args.measure)
        except json.JSONDecodeError as exc:
            defects = [f"the file is not valid JSON ({exc})"]

    if defects:
        print(f"{args.rates}: rates file — {len(defects)} defect(s)")
        for d in defects:
            print(f"  - {d}")
    else:
        print(f"{args.rates}: rates file — OK")
    return 1 if defects else 0


if __name__ == "__main__":
    sys.exit(main())
