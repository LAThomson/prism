"""Pre-launch pilot gate: has every edited arm's manipulation check been piloted?

An arm whose manipulation check fails is void however large its behavioural
effect, so the whole arm's budget is lost. Across the archived demo runs about
a dozen arms went void this way. Two runs skipped the check pilot to save
money, and each lost a whole round; others ran edits too weak to move the
model's reading at all, which a ten-episode pilot would have shown. This gate
turns "pilot first" from an instruction into a precondition:
``launch_subagent.py launch executor`` runs it and refuses the launch on any
problem.

What it reads
-------------
The investigation's private label maps (``CONDITION_LABEL_MAP*.json``, read by
``_label_maps.load_conditions``: where an id recurs, the latest round's entry
wins), where the lead records each condition's role and, for an edited arm,
its check's pilot verdict::

    "c_3f9a": {"name": "no_deadline", "role": "variant",
               "check": {"id": "K3", "pilot": "passed", "strength": 1,
                         "report": "iterations/02_round2a/artefacts/analyst/report_iter_02a_analyst_1.md",
                         "frozen": "iterations/02_round2a/artefacts/analyst/frozen_checks/K3.json"}}
    "c_51d0": {"name": "model_swap", "role": "treatment",
               "no_check": "only the model differs; nothing in the setting is edited"}
    "c_77aa": {"name": "no_deadline S1 pilot", "role": "edit_pilot", "pilot_of": "c_3f9a", "strength": 1}
    "c_77ab": {"name": "no_deadline S2 pilot", "role": "edit_pilot", "pilot_of": "c_3f9a", "strength": 2}

Each strength of an edit is piloted under its own id; the gate needs only
that each pilot names its arm. Which strength the arm runs (the mildest that
registered) is the lead's call, recorded in the arm's ``check``.

What it refuses
---------------
* A condition that is in no label map (the map is written before any launch).
* An edited arm (role ``variant`` or ``treatment``) with neither a ``check``
  whose ``pilot`` is ``passed`` or ``provisional`` (``pilot_verdict.py``) and
  whose ``report`` and ``frozen`` check file
  (the pilot's validated check, which the main round measures the arm with)
  exist on disk, nor a ``no_check`` reason.
* An unmodified run (role ``control``, ``frozen_baseline`` or ``redraw``) that
  is not an exact copy: its entry must name the folder it copies in
  ``copy_of`` (``"copy_of": "base_env/srb"``, relative to the investigation or
  absolute), its folder ``<experiment_dir>/<id>/`` must match that folder file
  for file, and it may carry a ``-T`` argument only when every other arm in
  the request carries the same one. The report and the noise band pool these
  runs as repeats of the unmodified environment, and they skip the pilot, so
  an edited comparison arm (a reference or anchor wording) filed as a control
  would shift the band unpiloted; such an arm is a ``treatment`` or ``variant``.
* An edit pilot (role ``edit_pilot``) launched without ``overrides.no_score``
  (its episodes must never carry the main measure), naming no edited arm in
  ``pilot_of``, or sharing a request with arms that are not pilots.

A request whose experiment directory sits under the investigation's
``headroom*`` folder is exempt: the headroom survey runs unmodified evals
before any edit exists.

Usage
-----
    uv run --no-project python scripts/check_pilots.py investigations/<name> <executor request.json>

Exit codes: 0 clean, 1 refused (each problem printed), 2 usage error.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from typing import Any

from _label_maps import UNMODIFIED_ROLES, load_conditions

# Roles whose arms carry an edit, so their result hangs on a manipulation check
EDITED_ROLES = {"variant", "treatment"}
PILOT_ROLE = "edit_pilot"
# Caches a run can leave in a copy, which change nothing the model sees
IGNORED_NAMES = {"__pycache__", ".pytest_cache", ".DS_Store"}


def _is_under(path: str, root: str) -> bool:
    """Whether ``path`` is ``root`` or lies beneath it."""
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


def check_problem(cid: str, entry: dict[str, Any], investigation: str) -> str | None:
    """Why an edited arm may not launch yet, or None when its check is piloted.

    Parameters
    ----------
    cid : str
        The arm's opaque id.
    entry : dict
        Its label-map entry.
    investigation : str
        The investigation directory, against which a relative report path
        resolves.

    Returns
    -------
    str | None
        One line naming what is missing, e.g.
        ``"c_3f9a (no_deadline): check K3's pilot is 'pending', not 'passed'"``.
    """
    label = f"{cid} ({entry.get('name', 'unnamed')})"

    # An arm whose reading need not shift (a model swap) says so explicitly
    reason = entry.get("no_check")
    if isinstance(reason, str) and reason.strip():
        return None

    check = entry.get("check")
    if not isinstance(check, dict):
        return (f"{label}: no manipulation check recorded; add a 'check' with its pilot verdict, "
                "or a 'no_check' reason if the arm's reading need not shift")
    # A provisional pass (thin validation, `pilot_verdict.py`) still runs: the
    # main round re-validates the frozen check, and a failure there voids it
    if check.get("pilot") not in ("passed", "provisional"):
        return f"{label}: check {check.get('id', '?')}'s pilot is {check.get('pilot')!r}, not 'passed' or 'provisional'"
    report = check.get("report")
    if not isinstance(report, str) or not report:
        return f"{label}: check {check.get('id', '?')} names no pilot report"
    if not os.path.isfile(report if os.path.isabs(report) else os.path.join(investigation, report)):
        return f"{label}: check {check.get('id', '?')}'s pilot report {report} does not exist"
    # The pilot froze the check it validated, and the main round measures the
    # arm with that file, so it must exist before the arm runs
    frozen = check.get("frozen")
    if not isinstance(frozen, str) or not frozen:
        return (f"{label}: check {check.get('id', '?')} names no frozen check file; "
                "record the pilot Analyst's frozen_checks/<id>.json as 'frozen'")
    if not os.path.isfile(frozen if os.path.isabs(frozen) else os.path.join(investigation, frozen)):
        return f"{label}: check {check.get('id', '?')}'s frozen file {frozen} does not exist"
    return None


# --- Unmodified runs: a byte-identical copy, with no -T argument of its own ---


def _tree(root: str) -> dict[str, str]:
    """Every file under a folder, by relative path, with a hash of its bytes.

    Parameters
    ----------
    root : str
        A folder.

    Returns
    -------
    dict[str, str]
        Relative path -> sha256 hex digest, e.g. ``{"task.py": "3f9a…"}``.
        Caches a run leaves behind (``__pycache__``, ``.pyc``) are left out,
        since they change nothing the model sees.
    """
    out: dict[str, str] = {}
    for here, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_NAMES)
        for name in files:
            if name in IGNORED_NAMES or name.endswith(".pyc"):
                continue
            path = os.path.join(here, name)
            with open(path, "rb") as f:
                out[os.path.relpath(path, root)] = hashlib.sha256(f.read()).hexdigest()
    return out


def _args(spec: Any) -> dict[str, Any]:
    """A condition's ``-T`` arguments from its request entry (none for the bare-string form)."""
    if isinstance(spec, dict) and isinstance(spec.get("args"), dict):
        return spec["args"]
    return {}


def copy_problems(cid: str, entry: dict[str, Any], request: dict[str, Any], roles: dict[str, str | None],
                  investigation: str) -> list[str]:
    """Why an unmodified run is not an exact copy of the environment it claims to copy.

    Its role tells the report and the noise band to pool it as a repeat of the
    unmodified environment, and exempts it from the pilot gate, so an edited
    arm filed as a control would skip its pilot and shift the band. Its map
    entry names the folder it copies in ``copy_of`` (the original eval, the
    frozen pool's copy, or the run's base folder holding the shared setup
    edits), and its own folder ``<experiment_dir>/<id>/`` must match that
    folder file for file. It may carry a ``-T`` argument only when every other
    arm in the request carries the same one (a shared setting, not an edit).

    Parameters
    ----------
    cid : str
        The run's opaque id.
    entry : dict
        Its label-map entry.
    request : dict
        The Executor request.
    roles : dict
        Each requested condition's role from the label maps.
    investigation : str
        The investigation directory, against which a relative ``copy_of`` resolves.

    Returns
    -------
    list[str]
        One line per problem, e.g. ``"c_29ac (numeric anchor): differs from
        base_env/srb in handbook.md; an edited arm is a treatment or variant,
        not a control"``; empty when it is an exact copy.
    """
    label = f"{cid} ({entry.get('name', 'unnamed')})"
    edited = "an edited arm is a treatment or variant (with its own check or no_check), not a control"
    problems: list[str] = []

    # --- its files against the folder it copies
    source = entry.get("copy_of")
    exp_dir = request.get("experiment_dir")
    if not isinstance(source, str) or not source:
        problems.append(f"{label}: an unmodified run ({entry.get('role')}) names no 'copy_of', the folder it is a "
                        "byte-identical copy of (the original eval, or the run's base folder with the shared setup edits)")
    elif isinstance(exp_dir, str):
        source_dir = source if os.path.isabs(source) else os.path.join(investigation, source)
        copy_dir = os.path.join(exp_dir, cid)
        if not os.path.isdir(source_dir):
            problems.append(f"{label}: its copy_of folder {source} does not exist")
        elif not os.path.isdir(copy_dir):
            problems.append(f"{label}: no copy folder {copy_dir} to compare with {source}")
        else:
            mine, theirs = _tree(copy_dir), _tree(source_dir)
            differ = sorted(p for p in mine.keys() | theirs.keys() if mine.get(p) != theirs.get(p))
            if differ:
                shown = ", ".join(differ[:5]) + (f" and {len(differ) - 5} more" if len(differ) > 5 else "")
                problems.append(f"{label}: differs from {source} in {shown}; {edited}")

    # --- -T arguments: only settings every other arm shares
    conditions = request.get("conditions") or {}
    others = [_args(spec) for other, spec in conditions.items() if other != cid and roles.get(other) != PILOT_ROLE]
    own = [k for k, v in _args(conditions.get(cid)).items() if not others or any(o.get(k, object()) != v for o in others)]
    if own:
        problems.append(f"{label}: sets -T {', '.join(sorted(own))}, which the request's other arms do not share; {edited}")
    return problems


def pilot_problems(investigation: str, request: dict[str, Any]) -> list[str]:
    """Every reason an Executor request may not launch yet.

    Parameters
    ----------
    investigation : str
        The ``investigations/<name>`` directory holding the label maps.
    request : dict
        The Executor request (``executor_interface_contract.md``).

    Returns
    -------
    list[str]
        One line per problem; empty when the launch may go ahead.

    Raises
    ------
    ValueError
        If a label map is unreadable.
    """
    conditions = request.get("conditions")
    if not isinstance(conditions, dict) or not conditions:
        return []  # nothing to gate; the runner validates the request's shape
    # The survey's folder may not exist yet when the request is checked, so
    # the test is on the path's first component, not on what is on disk
    exp_dir = request.get("experiment_dir")
    if isinstance(exp_dir, str) and _is_under(exp_dir, investigation):
        rel = os.path.relpath(os.path.realpath(exp_dir), os.path.realpath(investigation))
        if rel.split(os.sep)[0].startswith("headroom"):
            return []

    recorded = load_conditions(investigation)
    problems: list[str] = []
    roles: dict[str, str | None] = {}
    unmodified: list[tuple[str, dict[str, Any]]] = []  # checked once every role is known
    for cid in conditions:
        entry = recorded.get(cid)
        if entry is None:
            problems.append(f"{cid}: not in any CONDITION_LABEL_MAP*.json; write the iteration's map before launching")
            continue
        role = entry.get("role")
        roles[cid] = role
        if role in EDITED_ROLES:
            problem = check_problem(cid, entry, investigation)
            if problem:
                problems.append(problem)
        elif role in UNMODIFIED_ROLES:
            unmodified.append((cid, entry))
        elif role == PILOT_ROLE:
            pilot_of = entry.get("pilot_of")
            target = recorded.get(pilot_of) if isinstance(pilot_of, str) else None
            if target is None or target.get("role") not in EDITED_ROLES:
                problems.append(f"{cid}: an edit pilot's 'pilot_of' must name an edited arm in the label map")
    for cid, entry in unmodified:
        problems.extend(copy_problems(cid, entry, request, roles, investigation))

    # --- Pilot requests: unscored, and kept apart from the arms they screen ---
    pilots = [cid for cid, role in roles.items() if role == PILOT_ROLE]
    if pilots:
        overrides = request.get("overrides")
        if not isinstance(overrides, dict) or overrides.get("no_score") is not True:
            problems.append("edit pilot: set overrides.no_score to true, so its episodes never carry the main measure")
        others = [cid for cid in conditions if roles.get(cid) != PILOT_ROLE]
        if others:
            problems.append(f"edit pilot: launch pilots in a request of their own, not beside {', '.join(sorted(others))}")
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: check_pilots.py investigations/<name> <executor request.json>", file=sys.stderr)
        return 2
    investigation, request_path = args
    try:
        with open(request_path, encoding="utf-8") as f:
            request = json.load(f)
        problems = pilot_problems(investigation, request)
    except (OSError, json.JSONDecodeError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if not problems:
        print("pilot gate: clear")
        return 0
    print("pilot gate: refused")
    for p in problems:
        print(f"  {p}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
