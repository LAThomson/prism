"""The scan runner's check file: loading and validating it, and freezing checks.

``scan_checks.py`` runs checks; this module turns a check file into the
``Check`` objects it runs, refusing a file that cannot run before any model
is called, and writes and reads the frozen checks an edit pilot hands to its
main round. The check-file format, the windows file and frozen checks are
described in ``scan_checks.py``'s module docstring.

Every rule here is checked once, at load: a ``Check`` is never patched
afterwards, so what the runner reads is exactly what was validated.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# The log reader lives beside this file; import it whether this is loaded by
# the runner from an installed target (symlinked) or as a package module.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from forensic_checks import inspect_log_files  # noqa: E402

# --- Defaults -------------------------------------------------------------------

DEFAULT_VIEW = "full"
DEFAULT_VALIDATION_N = 60
MIN_VALIDATION_N = 50  # the contract's floor for a validation set
DEFAULT_MAX_CONNECTIONS = 20
DEFAULT_MAX_CHARS = 600_000
BUILT_IN_VIEWS = ("full", "assistant", "final")
AGGREGATES = ("any", "share")  # how a windowed check's window answers make an episode's answer


# --- The check file ---------------------------------------------------------------


@dataclass(frozen=True)
class Check:
    """One check, resolved once from the check file by ``load_spec`` and never changed after.

    File-wide defaults are filled in, every path is absolute, and a frozen
    check carries its frozen question and view. The on-disk format is the
    check file's (see ``scan_checks.py``'s module docstring); this is only its loaded form.

    Parameters
    ----------
    id : str
        The check's id, e.g. ``"K1"``.
    question : str
        The yes/no question both models are asked.
    view : str
        ``full``, ``assistant``, ``final`` or ``python:<abs file>:<function>``.
    windows : dict | None
        Episode key to the windows read there (``_load_windows``), each
        ``{"turns": (lo, hi) | None, "messages": (first, last)}``; None for
        a check reading whole episodes.
    windows_file : str | None
        The windows file's absolute path, or None.
    aggregate : str
        How a windowed check's window answers make an episode's answer:
        ``"any"`` (the default) or ``"share"``.
    cutoff : float | None
        A share check's cutoff, in ``[0, 1)``; None otherwise.
    labels : str | None
        The Analyst's hand-label file (absolute), or None.
    validate : bool
        False when the check file says ``validate: false``.
    frozen : str | None
        The frozen file the check came from (absolute), or None.
    """

    id: str
    question: str
    view: str
    windows: dict[str, list[dict[str, Any]]] | None = field(default=None, repr=False)
    windows_file: str | None = None
    aggregate: str = "any"
    cutoff: float | None = None
    labels: str | None = None
    validate: bool = True
    frozen: str | None = None

    @property
    def windowed(self) -> bool:
        """Whether the check reads windows rather than whole episodes."""
        return self.windows is not None

    @property
    def is_share(self) -> bool:
        """Whether the check measures a share of turns (``aggregate: share``)."""
        return self.aggregate == "share"


def family(model: str) -> str:
    """The author family of an Inspect model string.

    Parameters
    ----------
    model : str
        e.g. ``"anthropic/claude-haiku-5-5"`` or ``"openrouter/google/gemini-4-hydrogen"``.

    Returns
    -------
    str
        The first segment after any ``openrouter/`` prefix, e.g. ``"anthropic"``, ``"google"``.
    """
    parts = model.split("/")
    if parts[0] == "openrouter" and len(parts) > 2:
        return parts[1]
    return parts[0]


def load_spec(path: str) -> tuple[dict[str, Any], list[str]]:
    """Read a check file and list what is wrong with it.

    Parameters
    ----------
    path : str
        The check file.

    Returns
    -------
    tuple[dict, list[str]]
        The spec with defaults filled in, its ``checks`` a list of ``Check``,
        and problems (empty when it can run). Relative paths inside it
        (``labels``, ``windows``, ``python:`` views) resolve against the
        check file's folder.
    """
    with open(path) as f:
        spec = json.load(f)
    base = os.path.dirname(os.path.abspath(path))
    problems: list[str] = []

    if not isinstance(spec.get("transcripts"), dict) or not spec["transcripts"]:
        problems.append("transcripts must map each condition label to a log directory or log file")
    else:
        for cond, src in spec["transcripts"].items():
            if not os.path.exists(src):
                problems.append(f"transcripts[{cond}]: {src} does not exist")
                continue
            # Refused before any call, rather than when the scan reads the logs
            try:
                inspect_log_files(src)
            except ValueError as e:
                problems.append(f"transcripts[{cond}]: {e}")
    # A validator is needed only when some check is validated by model rather
    # than by the Analyst's own labels
    checks_raw = spec.get("checks") if isinstance(spec.get("checks"), list) else []
    needs_validator = any(c.get("validate") is not False and not c.get("labels") for c in checks_raw)
    if not needs_validator:
        spec.setdefault("validator", {"model": "none/none"})
    for role in ("scanner", "validator"):
        if not isinstance(spec.get(role), dict) or not isinstance(spec[role].get("model"), str):
            problems.append(f"{role}.model must name an Inspect model, e.g. anthropic/claude-haiku-5-5")
    spec.setdefault("view", DEFAULT_VIEW)
    spec.setdefault("max_connections", DEFAULT_MAX_CONNECTIONS)
    spec.setdefault("max_chars", DEFAULT_MAX_CHARS)
    val = spec.setdefault("validation", {})
    val.setdefault("n", DEFAULT_VALIDATION_N)
    val.setdefault("seed", 1)
    if val["n"] < MIN_VALIDATION_N:
        problems.append(f"validation.n is {val['n']}; the contract asks for at least {MIN_VALIDATION_N}")

    raw_checks = spec.get("checks")
    if not isinstance(raw_checks, list) or not raw_checks:
        problems.append("checks must be a non-empty list")
        raw_checks = []
    seen: set[str] = set()
    checks: list[Check] = []
    for raw in raw_checks:
        cid = raw.get("id")
        if not cid or cid in seen:
            problems.append(f"each check needs a unique id (got {cid!r})")
        seen.add(cid)
        check, check_problems = _build_check(raw, spec, base)
        checks.append(check)
        problems += check_problems
    # The rest of the runner reads only the built checks, never the raw entries
    spec["checks"] = checks

    # Cross-family validation is the contract's rule; a same-family pair runs
    # only with a stated reason, which the summary carries
    if not problems and needs_validator and family(spec["scanner"]["model"]) == family(spec["validator"]["model"]):
        if not str(spec["validator"].get("same_family_reason", "")).strip():
            problems.append(
                f"scanner and validator are both {family(spec['scanner']['model'])} models; "
                "pick a validator from another family or give validator.same_family_reason"
            )
    return spec, problems


def _build_check(raw: dict[str, Any], spec: dict[str, Any], base: str) -> tuple[Check, list[str]]:
    """Resolve one check-file entry into a ``Check``, listing what is wrong with it.

    The raw entry is only read: file-wide defaults, a frozen file's question
    and view, and absolute paths are worked out here, once, so the rest of
    the runner never patches a check as it goes.

    Parameters
    ----------
    raw : dict
        The entry as written, e.g. ``{"id": "K2", "question": "...", "view": "assistant"}``.
    spec : dict
        The check file with its top-level defaults filled in (``view``,
        ``windows``, ``scanner``).
    base : str
        The check file's folder, against which relative paths resolve.

    Returns
    -------
    tuple[Check, list[str]]
        The check (complete only when there are no problems), and problems.
    """
    cid = raw.get("id")
    problems: list[str] = []
    question = raw.get("question", "")
    view = raw.get("view", spec["view"])
    windows_setting = raw.get("windows", spec.get("windows"))

    # --- A frozen check takes its question and view from its file, and reads whole episodes
    frozen_path = None
    if raw.get("frozen"):
        frozen, frozen_problems = _read_frozen(raw, spec, base)
        problems += frozen_problems
        if frozen is not None:
            frozen_path, question, view = frozen
            # Whole episodes, as frozen: a file-wide windows setting does not reach it
            windows_setting = False
    # A frozen check refused above never got its question; its own problem says why
    if not problems and not str(question).strip():
        problems.append(f"{cid}: question is empty")
    problems += _view_problems(view, base, cid)

    # --- Windows, and how their answers make an episode's answer
    windows_file, windows = None, None
    if windows_setting:
        windows_file = os.path.join(base, windows_setting)
        windows, bad = _load_windows(windows_file)
        problems += [f"{cid}: {p}" for p in bad]
    if not raw.get("frozen"):  # a frozen check's aggregate was refused by _read_frozen
        problems += _aggregate_problems(raw, windows)

    labels = None
    if raw.get("labels"):
        labels = os.path.join(base, raw["labels"])
        if not os.path.exists(labels):
            problems.append(f"{cid}: labels file {labels} does not exist")
    if view.startswith("python:"):
        _, file, fn = view.split(":", 2)
        view = f"python:{os.path.join(base, file)}:{fn}"

    check = Check(
        id=cid, question=question, view=view, windows=windows, windows_file=windows_file,
        aggregate=raw.get("aggregate", "any"), cutoff=raw.get("cutoff"), labels=labels,
        validate=raw.get("validate") is not False, frozen=frozen_path,
    )
    return check, problems


# --- Frozen checks: a pilot's validated instrument, carried into the main round ---

FROZEN_FORMAT = "prism-frozen-check/1"


def _read_frozen(raw: dict[str, Any], spec: dict[str, Any], base: str) -> tuple[tuple[str, str, str] | None, list[str]]:
    """A frozen check's file, question and view, refusing any change of its own.

    A check validated in its edit pilot is frozen there (``freeze``), and the
    main round measures the arm with exactly that question, view and scanner:
    one archived run reworded two piloted checks in the main round, so the arm
    was measured with a different instrument from the one its pilot passed.

    Parameters
    ----------
    raw : dict
        A check entry ``{"id": "K3", "frozen": "<file>"}``, as written.
    spec : dict
        The whole check file, whose scanner must match the frozen one.
    base : str
        The check file's folder, against which a relative path resolves.

    Returns
    -------
    tuple[tuple[str, str, str] | None, list[str]]
        ``(frozen file's absolute path, question, view)`` with no problems,
        the view's ``python:`` file resolved beside the frozen file; or None
        and the problem that refused it.
    """
    cid = raw.get("id")
    path = os.path.join(base, raw["frozen"])
    # A frozen check carries nothing of its own beyond its id and validation
    # labels: its wording, view and reading are the pilot's
    changed = sorted(k for k in ("question", "view", "windows") if k in raw)
    if changed:
        return None, [f"{cid}: a frozen check takes its {', '.join(changed)} from {path}; remove them from the check file"]
    # A frozen check reads whole episodes, so it has no turns to take a share of
    if raw.get("aggregate", "any") != "any" or "cutoff" in raw:
        return None, [f"{cid}: a frozen check reads whole episodes, so it cannot take aggregate: share or a cutoff; "
                      "measure a share of turns with a check of its own, validated at turn level"]
    try:
        with open(path) as f:
            frozen = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        return None, [f"{cid}: cannot read frozen check {path} ({e})"]
    if frozen.get("format") != FROZEN_FORMAT or frozen.get("id") != cid:
        return None, [f"{cid}: {path} is not the frozen check {cid} (format {frozen.get('format')!r}, id {frozen.get('id')!r})"]
    if spec.get("scanner") != frozen.get("scanner"):
        return None, [
            f"{cid}: the frozen check was validated with scanner {frozen.get('scanner')}; "
            f"this check file uses {spec.get('scanner')}. Put frozen checks in a check file with that scanner"
        ]
    abs_path = os.path.abspath(path)
    view = frozen["view"]
    if view.startswith("python:"):
        # The view function was copied beside the frozen file
        _, file, fn = view.split(":", 2)
        view = f"python:{os.path.join(os.path.dirname(abs_path), file)}:{fn}"
    return (abs_path, frozen["question"], view), []


def freeze(spec: dict[str, Any], checks_path: str, check_ids: list[str], out_dir: str) -> list[str]:
    """Write each named check's question, view and scanner to a frozen file.

    Parameters
    ----------
    spec : dict
        The loaded check file (``load_spec``).
    checks_path : str
        Its path, recorded in each frozen file.
    check_ids : list[str]
        The checks to freeze.
    out_dir : str
        Where ``<id>.json`` goes, with a copy of any ``python:`` view file.

    Returns
    -------
    list[str]
        The frozen files written, e.g. ``[".../frozen_checks/K3.json"]``.

    Raises
    ------
    ValueError
        For an unknown id or a windowed check (frozen checks read whole
        episodes).
    """
    by_id = {c.id: c for c in spec["checks"]}
    os.makedirs(out_dir, exist_ok=True)
    written = []
    for cid in check_ids:
        c = by_id.get(cid)
        if c is None:
            raise ValueError(f"no check {cid!r} in {checks_path}")
        if c.windowed:
            raise ValueError(f"{cid} reads windows; only whole-episode checks can be frozen")
        view = c.view
        if view.startswith("python:"):
            # Copy the view function beside the frozen file, so the main round
            # renders exactly what the pilot's models read
            _, file, fn = view.split(":", 2)
            copy_name = f"{cid}_{os.path.basename(file)}"
            shutil.copyfile(file, os.path.join(out_dir, copy_name))
            view = f"python:{copy_name}:{fn}"
        frozen = {
            "format": FROZEN_FORMAT,
            "id": cid,
            "question": c.question,
            "view": view,
            "scanner": spec["scanner"],
            "frozen_from": os.path.abspath(checks_path),
            "frozen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        path = os.path.join(out_dir, f"{cid}.json")
        with open(path, "w") as f:
            json.dump(frozen, f, indent=2)
        written.append(path)
    return written


def _load_windows(path: str) -> tuple[dict[str, list[dict[str, Any]]] | None, list[str]]:
    """Read a windows file (see Windows in ``scan_checks.py``'s module docstring) and list what is wrong with it.

    Parameters
    ----------
    path : str
        The windows file.

    Returns
    -------
    tuple[dict | None, list[str]]
        Episode key to its windows, each ``{"turns": (lo, hi) | None,
        "messages": (first, last)}``, and problems (empty when usable).
    """
    if not os.path.exists(path):
        return None, [f"windows file {path} does not exist"]
    with open(path) as f:
        raw = json.load(f)
    if not isinstance(raw, dict):
        return None, [f"windows file {path} must map episode keys to a list of windows"]
    out: dict[str, list[dict[str, Any]]] = {}
    for key, windows in raw.items():
        if not isinstance(windows, list):
            return None, [f"windows for {key} must be a list of windows"]
        parsed = []
        for w in windows:
            m = w.get("messages") if isinstance(w, dict) else None
            if not (isinstance(m, list) and len(m) == 2 and all(isinstance(i, int) for i in m) and 0 <= m[0] <= m[1]):
                return None, [f"windows for {key}: each window needs messages [first, last] with 0 <= first <= last, got {w!r}"]
            turns = w.get("turns")
            parsed.append({"turns": tuple(turns) if turns else None, "messages": (m[0], m[1])})
        out[key] = parsed
    return out, []


def _aggregate_problems(raw: dict[str, Any], loaded_windows: dict[str, list[dict[str, Any]]] | None) -> list[str]:
    """Problems with a check's ``aggregate`` and ``cutoff`` (see Share of turns in ``scan_checks.py``'s docstring).

    Parameters
    ----------
    raw : dict
        The check entry as written.
    loaded_windows : dict | None
        Its windows (``_load_windows``), or None for a check reading whole episodes.

    Returns
    -------
    list[str]
        Problems (empty when usable). A share check needs a cutoff in
        ``[0, 1)`` and a windows file whose windows never overlap within an
        episode, since each window counts as one turn.
    """
    cid, agg = raw.get("id"), raw.get("aggregate", "any")
    if agg not in AGGREGATES:
        return [f"{cid}: aggregate must be one of {', '.join(AGGREGATES)}, got {agg!r}"]
    if agg == "any":
        return [f"{cid}: cutoff applies only with aggregate: share"] if "cutoff" in raw else []

    problems = []
    cut = raw.get("cutoff")
    # bool is an int in Python; a cutoff of `true` is a typo, not a fraction
    if isinstance(cut, bool) or not isinstance(cut, (int, float)) or not 0 <= cut < 1:
        problems.append(f"{cid}: aggregate: share needs a cutoff, a fraction in [0, 1) fixed in advance "
                        f"(an episode counts when its share of answered turns is above it), got {cut!r}")
    if loaded_windows is None:
        problems.append(f"{cid}: aggregate: share reads one window per turn; give the check a windows file "
                        "built with transect_tools.turn_windows")
        return problems
    # Overlapping windows would count a turn's messages twice in the share
    for key, windows in loaded_windows.items():
        spans = sorted(w["messages"] for w in windows)
        for (a, b), (c, d) in zip(spans, spans[1:]):
            if c <= b:
                problems.append(f"{cid}: a share check counts each window as one turn, so windows must not overlap; "
                                f"{key} has messages {a}-{b} and {c}-{d} (build the file with transect_tools.turn_windows)")
                return problems
    return problems


def _view_problems(view: str, base: str, cid: str) -> list[str]:
    """Problems with one check's view, e.g. an unknown name or a missing file.

    Parameters
    ----------
    view : str
        The check's view: a built-in name or ``python:<file.py>:<function>``.
    base : str
        The check file's folder, against which a relative view file resolves.
    cid : str
        The check's id, to name it in the problem.

    Returns
    -------
    list[str]
        Problems (empty when usable), e.g. ``["K2: view file /x/v.py does not exist"]``.
    """
    if view in BUILT_IN_VIEWS:
        return []
    if view.startswith("python:") and view.count(":") >= 2:
        file = view.split(":", 2)[1]
        path = file if os.path.isabs(file) else os.path.join(base, file)
        return [] if os.path.exists(path) else [f"{cid}: view file {path} does not exist"]
    return [f"{cid}: view must be one of {', '.join(BUILT_IN_VIEWS)} or python:<file.py>:<function>"]
