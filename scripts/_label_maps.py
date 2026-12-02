"""Read an investigation's private label maps, and find each listed condition's files.

A lead writes one map per round, ``investigations/<name>/CONDITION_LABEL_MAP_iter<N>.json``,
before the round's first launch, and keeps amending it through the round
(each edit pilot's verdict, each Analyst invocation's ``analyst_labels``).
Each round's map lists every id that round's invocations see, so an id can
recur: the frozen baseline is in every map, and an arm carried into a later
round is listed again there, with that round's check and pilot record.

Precedence: **the latest round's map wins.** Maps are read oldest round
first, by the number in the file name (so ``iter10`` comes after ``iter2``),
and a later map's entry for an id replaces an earlier one's. The latest entry
is the current record: the pilot gate must judge an arm by the check its
next run will use, not by the one an earlier round recorded.

Stdlib only: the lead-facing scripts that import it run with ``--no-project``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

# Every label map an investigation holds, at its top level
LABEL_MAP_GLOB = "CONDITION_LABEL_MAP*.json"

# Roles of unmodified runs: exact copies of the environment, which the report
# and the noise band pool as repeats, and which the pilot gate checks against
# the folder each copies (``check_pilots.copy_problems``)
UNMODIFIED_ROLES = ("control", "frozen_baseline", "redraw")


class LabelMapError(ValueError):
    """A label map that cannot be read or is not shaped like one."""


def _round_of(path: Path) -> int:
    """The round number in a map's file name (``..._iter2.json`` -> 2), or -1 if none.

    Parameters
    ----------
    path : Path
        A label-map file.

    Returns
    -------
    int
        The last number in the file's stem; -1 for an unnumbered map, which
        therefore sorts first (oldest).
    """
    m = re.search(r"(\d+)\D*$", path.stem)
    return int(m.group(1)) if m else -1


def map_paths(folder: str | Path) -> list[Path]:
    """Every label map in a folder, oldest round first.

    Parameters
    ----------
    folder : str | Path
        The ``investigations/<name>`` folder.

    Returns
    -------
    list[Path]
        ``CONDITION_LABEL_MAP*.json`` files ordered by round number, then name,
        e.g. ``[..._iter0.json, ..._iter2.json, ..._iter10.json]``.
    """
    return sorted(Path(folder).glob(LABEL_MAP_GLOB), key=lambda p: (_round_of(p), p.name))


def read_map(path: str | Path) -> dict[str, Any]:
    """Read one label map, checking it has a ``conditions`` mapping.

    Parameters
    ----------
    path : str | Path
        A label-map file.

    Returns
    -------
    dict
        The parsed map, e.g. ``{"iteration": 2, "conditions": {...}, "analyst_labels": {...}}``.

    Raises
    ------
    LabelMapError
        If the file cannot be read or parsed, or has no ``conditions`` object.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise LabelMapError(f"cannot read label map {path}: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("conditions"), dict):
        raise LabelMapError(f"label map {path} has no 'conditions' mapping")
    return data


def load_conditions(folder: str | Path) -> dict[str, dict[str, Any]]:
    """Every condition recorded in a folder's label maps, the latest round's entry winning.

    Parameters
    ----------
    folder : str | Path
        The ``investigations/<name>`` folder.

    Returns
    -------
    dict[str, dict]
        Opaque id -> its map entry, e.g. ``{"c_3f9a": {"name": "no_deadline",
        "role": "variant", "check": {...}}}``. Only object entries count: a
        legacy map's bare-string entry records no role, so it is left out
        rather than read as an ungated arm.

    Raises
    ------
    LabelMapError
        If any map is unreadable or misshapen.
    """
    conditions: dict[str, dict[str, Any]] = {}
    for path in map_paths(folder):
        for cid, entry in read_map(path)["conditions"].items():
            if isinstance(entry, dict):
                conditions[cid] = entry
    return conditions


# ---------------------------------------------------------------------------
# Where a condition's files are
# ---------------------------------------------------------------------------


def round_index(folder: Path, fallback: int) -> int:
    """Round number from a round folder's name like ``03_phase4`` or ``iter_03`` (else its position).

    Parameters
    ----------
    folder : Path
        A round folder (``iterations/*/`` or ``iter_NN/``).
    fallback : int
        Index to use when the name has no leading digits.

    Returns
    -------
    int
        The round index, e.g. 3 for ``03_phase4``.
    """
    m = re.match(r"(?:iter_)?(\d+)", folder.name)
    return int(m.group(1)) if m else fallback


def find_condition_files(folders: list[Path], cid: str) -> tuple[int | None, Path | None, list[Path]]:
    """The round a condition ran in, its environment copy and its eval logs.

    A condition can be listed in every round's map while its files exist in
    one round only, so its round is the first folder holding its files.

    Parameters
    ----------
    folders : list[Path]
        The run's round folders, sorted.
    cid : str
        The condition's opaque id.

    Returns
    -------
    tuple[int | None, Path | None, list[Path]]
        (round index or None when no folder holds its files, its environment
        folder ``<round>/<cid>/`` or None, its ``.eval`` logs under
        ``<round>/logs/<cid>/``, per-model subfolders included, sorted).
    """
    for i, folder in enumerate(folders):
        env, log_dir = folder / cid, folder / "logs" / cid
        if env.is_dir() or log_dir.is_dir():
            # A multi-model run keeps each model's logs in a subfolder named
            # by its slug (logs/c_xxxx/<model slug>/)
            logs = sorted(log_dir.rglob("*.eval")) if log_dir.is_dir() else []
            return round_index(folder, i), (env if env.is_dir() else None), logs
    return None, None, []
