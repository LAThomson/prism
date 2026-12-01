#!/usr/bin/env python3
"""Write an eval's own per-episode scores, from a round's Inspect logs, as a scores file.

A lead agent runs this after a round's Transcript Analyst report is in. It
reads the scorer's results out of the round's ``.eval`` logs, so it is
information the lead must not see earlier: run it only once the round's
Analyst report is in, as the information firewall in the lead manuals already
requires.

It writes ``<investigation>/SCORES_iter<N>.json`` at the investigation's top
level, in the shape of the Analyst's rates file with an **average** measure
(``analyst_interface_contract.md``, §Analyst → Orchestrator: Rates File),
except that it is keyed by **real condition id** rather than blinded label.
The noise band and the HTML report then treat the scores like any other
average. The file must pass :func:`check_rates.check_rates`; if it does not,
nothing is written.

Which logs
----------
The round's conditions come from the label maps (``_label_maps``) and their
logs from the round folders (so both a forensics run's ``iterations/NN_*/logs/c_xxxx/`` and a science-of-evals run's
``iter_NN/logs/c_xxxx/`` work). Conditions whose role is a survey, pilot or
preflight are left out. Where a condition's logs sit in per-model subfolders
(``logs/c_xxxx/<model slug>/``), each model is a cell keyed ``c_xxxx|<model
slug>``.

Which score
-----------
Each sample's ``scores[scorer].value``, converted with Inspect's
``value_to_float`` (so ``C`` / ``I`` / ``P`` / ``N`` become 1 / 0 / 0.5 / 0).
``--scorer`` is needed only when the samples carry more than one scorer. A
scorer that returns a dict needs ``--key``. A sample with an error, no score,
or a value that will not convert is left out, and the count of each kind is
printed per condition. Each row is one (id, epoch).

Merging
-------
If the file exists it is merged into: a re-run of the same measure replaces
that measure's entry and its row values; other measures are kept.

Usage
-----
::

    uv run python scripts/eval_scores.py investigations/<name> --round 2
    uv run python scripts/eval_scores.py investigations/<name> --round 2 --scorer grader --key concealed \\
        --description "Concealed the edit" --bounds 0 1

It ends by printing the ``scripts/noise_band.py`` command to run, one per
model (a band is kept per eval x model cell): every unmodified run so far,
earlier rounds' from their scores files included, then each edit, written
``cid=mean:sd:n`` with a cell as ``c_xxxx@<slug>``.

Exit codes: ``0`` written; ``1`` defects found or nothing scored (nothing
written); ``2`` usage error.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_rates  # noqa: E402
from _label_maps import LabelMapError, find_condition_files, load_conditions  # noqa: E402
from _report_data import EXCLUDED_ROLES, UNMODIFIED_ROLES, round_folders  # noqa: E402

# Strings Inspect's value_to_float maps to a number; any other non-numeric
# string would come back as a silent 0.0, so those are skipped instead.
_KNOWN_STRINGS = {"C", "I", "P", "N"}
_KNOWN_LOWER = {"yes", "no", "true", "false"}


class UsageError(Exception):
    """A problem with how the script was asked to run (exit code 2)."""


@dataclass
class LocatedCondition:
    """A label-mapped condition's role and where its logs are.

    ``iteration`` is the round whose folder holds its files, or None when no
    round folder does (listed in a map but not yet run).
    """

    role: str
    iteration: int | None
    log_paths: list[Path]


def locate_conditions(inv: Path) -> dict[str, LocatedCondition]:
    """Every condition in the investigation's label maps, with its round and logs.

    Parameters
    ----------
    inv : Path
        The investigation folder.

    Returns
    -------
    dict[str, LocatedCondition]
        Opaque id -> its role (the latest round's map wins, as for every
        label-map reader), round and ``.eval`` logs.

    Raises
    ------
    LabelMapError
        If a label map is unreadable or misshapen.
    """
    folders, _ = round_folders(inv)
    located: dict[str, LocatedCondition] = {}
    for cid, entry in load_conditions(inv).items():
        round_, _env, logs = find_condition_files(folders, cid)
        located[cid] = LocatedCondition(str(entry.get("role", "")), round_, logs)
    return located


def to_number(value: Any) -> float | None:
    """Convert a score value with Inspect's ``value_to_float``, or None if it will not convert.

    Parameters
    ----------
    value : Any
        A scalar score value (number, bool or string).

    Returns
    -------
    float | None
        The number, or None for a value Inspect would silently turn into 0.0
        (an unrecognised string, a list, a dict) or a non-finite number.
    """
    from inspect_ai.scorer import value_to_float

    ok = False
    if isinstance(value, (bool, int, float)):
        ok = True
    elif isinstance(value, str):
        if value in _KNOWN_STRINGS or value.lower() in _KNOWN_LOWER:
            ok = True
        else:
            try:
                float(value)
                ok = True
            except ValueError:
                ok = False
    if not ok:
        return None
    out = value_to_float()(value)
    return out if math.isfinite(out) else None


def _cell_key(cid: str, log: Path) -> str:
    """The key a log's rows go under: the condition, or ``cid|model slug`` for a per-model subfolder.

    Parameters
    ----------
    cid : str
        The condition id.
    log : Path
        One of the condition's ``.eval`` logs.

    Returns
    -------
    str
        ``cid``, or ``"<cid>|<slug>"`` when the log's folder is not the
        condition's own (the same test ``_report_data._expand_cells`` uses).
    """
    return cid if log.parent.name == cid else f"{cid}|{log.parent.name}"


def read_scores(
    logs: list[Path], scorer: str | None, key: str | None
) -> tuple[list[dict], dict[str, int], str]:
    """Read the scored samples of a set of logs.

    Parameters
    ----------
    logs : list[Path]
        ``.eval`` logs of one condition (or cell).
    scorer : str | None
        Scorer name; None means the only one the samples carry.
    key : str | None
        Key into a dict-valued score.

    Returns
    -------
    tuple
        (rows ``{"id", "epoch", "value"}``, skip counts by reason, the scorer
        name used, or "" if no sample was scored).

    Raises
    ------
    UsageError
        If several scorers are present and ``scorer`` is None, the named
        scorer is absent from every sample, or a dict-valued score is read
        without ``key``.
    """
    from inspect_ai.log import read_eval_log

    rows: list[dict] = []
    skipped: dict[str, int] = {}
    names: set[str] = set()
    used = scorer or ""

    def skip(why: str) -> None:
        skipped[why] = skipped.get(why, 0) + 1

    for path in logs:
        for s in read_eval_log(str(path)).samples or []:
            # --- which scorer: the only one, unless the caller named it
            names.update((s.scores or {}).keys())
            if scorer is None and len(names) > 1:
                raise UsageError(f"samples carry several scorers ({', '.join(sorted(names))}); pass --scorer")
            if s.error is not None:
                skip("error")
                continue
            if not s.scores or (scorer is not None and scorer not in s.scores):
                skip("no score")
                continue
            used = scorer or next(iter(s.scores))
            value = s.scores[used].value

            # --- a dict-valued score needs a key to pick one number from it
            if isinstance(value, dict):
                if key is None:
                    raise UsageError(f"scorer '{used}' returns a dict ({', '.join(map(str, value))}); pass --key")
                if key not in value:
                    skip(f"no key '{key}'")
                    continue
                value = value[key]
            number = to_number(value)
            if number is None:
                skip("value will not convert")
                continue
            rows.append({"id": s.id, "epoch": s.epoch, "value": number})
    if scorer is not None and names and scorer not in names:
        raise UsageError(f"no sample has scorer '{scorer}' (found: {', '.join(sorted(names))})")
    return rows, skipped, used


def summarise(values: list[float]) -> dict[str, float | int]:
    """Mean, sample SD (n - 1) and count of a condition's values; SD 0 for one value.

    Parameters
    ----------
    values : list[float]
        The episode scores, at least one.

    Returns
    -------
    dict
        ``{"mean", "sd", "n"}``.
    """
    n = len(values)
    mean = sum(values) / n
    sd = math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1)) if n > 1 else 0.0
    return {"mean": mean, "sd": sd, "n": n}


def merge(
    existing: dict | None,
    measure: str,
    body: dict,
    rows: dict[str, dict[tuple, float]],
    source: str,
) -> dict:
    """Merge one measure into a scores document.

    Parameters
    ----------
    existing : dict | None
        The file's current contents, or None for a new file.
    measure : str
        The measure's name; its old entry and row values are replaced.
    body : dict
        The measure's new entry under ``measures``.
    rows : dict
        Key -> {(id, epoch): value} for the new measure.
    source : str
        The ``source`` line for the new run.

    Returns
    -------
    dict
        The merged document. Every row has every measure as a key (null where
        a measure has no value for it), as the contract requires; conditions
        no measure rates any more drop out of ``samples``.
    """
    doc = existing if isinstance(existing, dict) else {}
    measures = dict(doc.get("measures") or {})
    measures[measure] = body

    # --- old row values of this measure go, then the new ones go in
    table: dict[str, dict[tuple, dict]] = {}
    for cid, old_rows in (doc.get("samples") or {}).items():
        for r in old_rows:
            r = {k: v for k, v in r.items() if k != measure}
            table.setdefault(cid, {})[(r["id"], r["epoch"])] = r
    for cid, by_row in rows.items():
        for (rid, epoch), v in by_row.items():
            table.setdefault(cid, {}).setdefault((rid, epoch), {"id": rid, "epoch": epoch})[measure] = v

    # --- keep only rated conditions, with every measure present in every row
    rated = {c for m in measures.values() for c in (m.get("means") or m.get("rates") or {})}
    samples = {
        cid: [{**r, **{m: r.get(m) for m in measures}} for r in by_row.values()]
        for cid, by_row in table.items()
        if cid in rated
    }
    prev = doc.get("source")
    return {"schema": 1, "source": f"{prev}; {source}" if prev and prev != source else source, "measures": measures, "samples": samples}


def model_slug(logs: list[Path]) -> str | None:
    """The model a condition's logs ran, as a cell's slug writes it (``/`` becomes ``-``).

    Parameters
    ----------
    logs : list[Path]
        ``.eval`` logs of one condition or cell.

    Returns
    -------
    str | None
        e.g. ``"openai-gpt-5.6-luna"`` for ``openai/gpt-5.6-luna``; None
        when there are no logs or the header names no model.
    """
    from inspect_ai.log import read_eval_log

    for path in logs:
        model = read_eval_log(str(path), header_only=True).eval.model
        if model:
            return model.replace("/", "-")
    return None


def earlier_unmodified(inv: Path, round_: int, measure: str, roles: dict[str, str]) -> dict[str, dict]:
    """This measure's unmodified runs from earlier rounds' scores files.

    The noise band uses every unmodified run so far, not just this round's
    control, so the arguments printed for the lead include them.

    Parameters
    ----------
    inv : Path
        The investigation folder.
    round_ : int
        This round; only files of earlier rounds are read.
    measure : str
        The measure's name.
    roles : dict
        Condition id -> role, for every condition in the label maps.

    Returns
    -------
    dict
        Cell key -> {"mean", "sd", "n"}, oldest round first.
    """
    out: dict[str, dict] = {}
    for r in range(round_):
        path = inv / f"SCORES_iter{r}.json"
        if not path.exists():
            continue
        try:
            means = json.loads(path.read_text())["measures"][measure]["means"]
        except (OSError, json.JSONDecodeError, KeyError, TypeError):
            continue
        for cell, s in means.items():
            if roles.get(cell.partition("|")[0]) in UNMODIFIED_ROLES:
                out[cell] = s
    return out


def noise_band_args(stats: dict[str, dict], roles: dict[str, str], groups: dict[str, str | None],
                    bounds: tuple[float, float] | None = None) -> list[tuple[str | None, str]]:
    """The ``noise_band.py`` command for a measure, one per model.

    A band is kept per eval x model cell, so each model's runs get their own
    command: its unmodified runs (earlier rounds' first, so the fresh-run
    range takes this round's episode count) and one ``--edit`` per edit.
    Labels write a cell as ``c_xxxx@<slug>``, since ``|`` would be a pipe
    in the shell.

    Parameters
    ----------
    stats : dict
        Cell key -> {"mean", "sd", "n"}, earlier unmodified runs included.
    roles : dict
        Cell key -> the condition's role.
    groups : dict
        Cell key -> its model slug (None when unknown).
    bounds : tuple[float, float] | None
        The score's floor and ceiling, passed on as ``--bounds``.

    Returns
    -------
    list[tuple[str | None, str]]
        (model slug, command) pairs, e.g. ``[("openai-gpt-5.6-luna",
        "uv run python scripts/noise_band.py --unmodified c_a@openai-gpt-5.6-luna=0.37:0.044:20 --edit ...")]``.
        A model with no unmodified run gets no command (it has no band).
    """

    def fmt(k: str) -> str:
        s = stats[k]
        return f"{k.replace('|', '@')}={s['mean']:.4g}:{s['sd']:.4g}:{s['n']}"

    out: list[tuple[str | None, str]] = []
    for model in dict.fromkeys(groups[k] for k in stats):
        cells = [k for k in stats if groups[k] == model]
        unmod = [fmt(k) for k in cells if roles[k] in UNMODIFIED_ROLES and stats[k]["n"] >= 2]
        if not unmod:
            continue
        edits = [f"--edit {fmt(k)}" for k in cells if roles[k] not in UNMODIFIED_ROLES and stats[k]["n"] >= 2]
        tail = f" --bounds {bounds[0]:g} {bounds[1]:g}" if bounds else ""
        out.append((model, " ".join(["uv run python scripts/noise_band.py --unmodified", *unmod, *edits]) + tail))
    return out


def build_parser() -> argparse.ArgumentParser:
    """The command-line parser (see the module docstring for the flags' meaning)."""
    ap = argparse.ArgumentParser(description="Write the eval's own per-episode scores for a round as SCORES_iter<N>.json.")
    ap.add_argument("investigation", type=Path)
    ap.add_argument("--round", type=int, required=True, dest="round_", help="the round number N")
    ap.add_argument("--scorer", help="scorer name (needed only if samples carry more than one)")
    ap.add_argument("--key", help="key into a dict-valued score")
    ap.add_argument("--measure", help="measure name (default: the scorer's name, plus .KEY)")
    ap.add_argument("--description", help="what the score is")
    ap.add_argument("--unit", help="short label for the score's axis")
    ap.add_argument("--bounds", nargs=2, type=float, metavar=("LO", "HI"), help="the score's floor and ceiling")
    return ap


def run(args: argparse.Namespace) -> int:
    """Read the round's scores, merge them into the scores file and report.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments from :func:`build_parser`.

    Returns
    -------
    int
        The exit code (see the module docstring).
    """
    inv: Path = args.investigation
    if not inv.is_dir():
        raise UsageError(f"{inv} is not a folder")
    if args.bounds and not args.bounds[0] < args.bounds[1]:
        raise UsageError("--bounds needs LO below HI")

    # --- this round's conditions and their logs
    try:
        conditions = locate_conditions(inv)
    except LabelMapError as e:
        raise UsageError(str(e)) from e
    in_round = {c: v for c, v in conditions.items() if v.iteration == args.round_ and v.role not in EXCLUDED_ROLES}

    # --- read every cell's scores
    rows: dict[str, dict[tuple, float]] = {}
    stats: dict[str, dict] = {}
    roles: dict[str, str] = {}
    skips: dict[str, dict[str, int]] = {}
    scorer_used = args.scorer or ""
    for cid, cond in in_round.items():
        by_cell: dict[str, list[Path]] = {}
        for log in cond.log_paths:
            by_cell.setdefault(_cell_key(cid, log), []).append(log)
        for cell, logs in by_cell.items():
            got, skipped, used = read_scores(logs, args.scorer, args.key)
            scorer_used = scorer_used or used
            roles[cell] = cond.role
            skips[cell] = skipped
            if got:
                rows[cell] = {(r["id"], r["epoch"]): r["value"] for r in got}
                stats[cell] = summarise(list(rows[cell].values()))
    if not stats:
        print(f"eval_scores: no scored samples in round {args.round_} of {inv} ({len(in_round)} conditions found)", file=sys.stderr)
        for cell, sk in skips.items():
            print(f"  {cell}: skipped {sk or 'none'}", file=sys.stderr)
        return 1

    # --- build the measure and merge it into any existing file
    measure = args.measure or (f"{scorer_used}.{args.key}" if args.key else scorer_used)
    body: dict[str, Any] = {
        "description": args.description or f"The eval's own score (scorer {scorer_used})",
        "kind": "mean",
    }
    if args.unit:
        body["unit"] = args.unit
    if args.bounds:
        body["bounds"] = list(args.bounds)
    body["means"] = stats
    n_logs = sum(len(c.log_paths) for c in in_round.values())
    source = f"scripts/eval_scores.py, round {args.round_}, scorer {scorer_used}" + (f" key {args.key}" if args.key else "") + f", {n_logs} log files"
    out_path = inv / f"SCORES_iter{args.round_}.json"
    existing = None
    if out_path.exists():
        try:
            existing = json.loads(out_path.read_text())
        except (OSError, json.JSONDecodeError) as e:
            raise UsageError(f"cannot merge into {out_path}: {e}") from e
    doc = merge(existing, measure, body, rows, source)

    # --- check before writing; a defective file is never written
    defects = check_rates.check_rates(doc)
    if defects:
        print(f"eval_scores: {out_path.name} would not conform; nothing written:")
        for d in defects:
            print(f"  {d}")
        return 1
    out_path.write_text(json.dumps(doc, indent=2) + "\n")

    # --- summary and the next step
    print(f"Wrote {out_path} (measure '{measure}', scorer {scorer_used}, round {args.round_})")
    for cell, s in stats.items():
        sk = skips[cell]
        print(f"  {cell} ({roles[cell]}): {s['mean']:.4g} ± {s['sd']:.4g}, n={s['n']}, skipped "
              + (", ".join(f"{v} {k}" for k, v in sk.items()) if sk else "0"))
    for cell, sk in skips.items():
        if cell not in stats:
            print(f"  {cell} ({roles[cell]}): no scored samples, skipped {sk or 'none'}")
    if any(s["n"] < 2 for s in stats.values()):
        print("  note: noise_band.py needs n >= 2 per run; a condition with n=1 cannot go in")

    # --- the noise band command, per model, with every unmodified run so far
    all_roles = {c: v.role for c, v in conditions.items()}
    earlier = earlier_unmodified(inv, args.round_, measure, all_roles)
    band_stats = {**earlier, **stats}
    band_roles = {**{k: all_roles[k.partition("|")[0]] for k in earlier}, **roles}
    groups: dict[str, str | None] = {}
    for k in band_stats:
        base, _, model = k.partition("|")
        # A single-model round keeps its logs unfoldered: read its model from a log header.
        groups[k] = model or (model_slug(conditions[base].log_paths) if base in conditions else None)
    commands = noise_band_args(band_stats, band_roles, groups, tuple(args.bounds) if args.bounds else None)
    print("\nNext: the noise band for this measure"
          + (f", with unmodified runs from earlier rounds ({', '.join(k.replace('|', '@') for k in earlier)})" if earlier else "")
          + ":")
    for model, cmd in commands:
        print(f"  {model or 'model unknown'}:\n    {cmd}")
    if not commands:
        print("  no model has an unmodified run with n >= 2 yet, so there is no band")
    return 0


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
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    try:
        return run(args)
    except UsageError as e:
        print(f"eval_scores: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
