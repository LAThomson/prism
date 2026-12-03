"""Shuffle condition ids into Analyst labels and record them in the label map.

Every Analyst invocation sees its conditions under fresh opaque labels
(``condition_A``, ``condition_B``, ...), randomised afresh each time, and the
label -> id mapping goes into the iteration's private label map under
``analyst_labels``. Lead agents used to do this by hand in several steps: an
inline Python shuffle, a JSON edit of the label map, the request's
``transcript_source`` typed out path by path, and more inline Python to look
the mapping back up. A profile of eight lead sessions counted about 90 tool
calls across seven runs on this, and two shuffles were refused outright as
bare ``python3``. This script does it in one call.

Usage
-----
    uv run --no-project python scripts/assign_labels.py <label_map.json> <tag> <source> [<source> ...]
        --logs <dir> [--request <analyst request.json>] [--note SOURCE=TEXT ...]
    uv run --no-project python scripts/assign_labels.py <label_map.json> --show

A ``source`` is a condition id (``c_3f9a``), or an id and a sub-folder of its
logs (``c_3f9a/openai-gpt-5``) when each model of a multi-model run gets its
own label. Every id must be listed in the map's ``conditions``. ``<tag>`` is
the scope the labels are filed under (``iter_02_analyst_1``); use the same
string for the request's ``rates_file`` (``rates_<tag>.json``).

The script shuffles the sources with the OS's random source, labels them
``condition_A``, ``condition_B``, ... in shuffled order, writes
``analyst_labels[<tag>]`` into the map and prints the transcript source to
paste, each label pointing at ``<logs>/<source>/``::

    analyst_labels[iter_02_analyst_1] written to CONDITION_LABEL_MAP_iter2.json
    condition_A -> c_8b21  (concurrent_control)
    condition_B -> c_3f9a  (prohibition_removed)
    transcript_source:
    {"condition_A": "/abs/.../logs/c_8b21/", "condition_B": "/abs/.../logs/c_3f9a/"}

With ``--request``, the transcript source is written straight into that draft
request instead, and each ``--note c_3f9a="..."`` becomes an
``execution_notes`` entry under the source's label (``"condition_B: ..."``),
so per-condition execution facts never need a label looked up by hand. Any
notes the draft already held are always dropped, with or without ``--note``:
they named the old labels. Then run ``check_blinding.py`` on the request as
usual.

When the sources' logs differ in a task argument, an episode metadata value
or their episode ids (which can name an arm's setting), the transcript source
points instead at masked copies under ``<logs>/../analyst_logs/<tag>/``,
written by ``mask_logs.py``, and the map records what was masked and each
masked episode id's real one under ``masked[<tag>]``. Masking needs the logs
to exist, so run this once the round has run.

``--show`` prints every scope in the map as label -> id (name, role), the
de-blinded view a lead needs when reading an Analyst report.

A tag already filed in this map, or in another ``CONDITION_LABEL_MAP*.json``
beside it, is refused: the report page reads a scope from every map, and
one tag pointing two ways would de-blind its rates wrongly. Pick a new tag.

Exit codes: 0 success, 2 usage error (unreadable map or request, unknown id,
duplicate source, tag already used).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import secrets
import string
import subprocess
import sys
from pathlib import Path

from _label_maps import map_paths


class UsageError(Exception):
    """A problem with the arguments or the files they name (exit 2)."""


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------


def label_names(n: int) -> list[str]:
    """The first ``n`` Analyst labels, in order.

    Parameters
    ----------
    n : int
        How many labels.

    Returns
    -------
    list[str]
        ``condition_A`` ... ``condition_Z``, then ``condition_AA``,
        ``condition_AB``, ... for very large rounds, e.g.
        ``label_names(3) == ["condition_A", "condition_B", "condition_C"]``.
    """
    letters = string.ascii_uppercase
    out = []
    for i in range(n):
        # Spreadsheet-style column names: A..Z, AA..AZ, BA..
        name, k = "", i
        while True:
            name = letters[k % 26] + name
            k = k // 26 - 1
            if k < 0:
                break
        out.append(f"condition_{name}")
    return out


def shuffled(items: list[str]) -> list[str]:
    """A uniformly shuffled copy of ``items``, drawn from the OS's random source.

    Parameters
    ----------
    items : list[str]
        Sources to shuffle.

    Returns
    -------
    list[str]
        The same items in random order.
    """
    out = list(items)
    secrets.SystemRandom().shuffle(out)
    return out


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


def read_json(path: Path, what: str) -> dict:
    """Read a JSON object, turning any failure into a usage error.

    Parameters
    ----------
    path : Path
        File to read.
    what : str
        What the file is, for the error message ("label map", "request").

    Returns
    -------
    dict
        The parsed object.

    Raises
    ------
    UsageError
        If the file is missing, unreadable or not a JSON object.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UsageError(f"cannot read {what} {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise UsageError(f"{what} {path} is not a JSON object")
    return data


def write_json(path: Path, data: dict) -> None:
    """Write ``data`` as indented JSON.

    Parameters
    ----------
    path : Path
        File to (over)write.
    data : dict
        The object to write.

    Returns
    -------
    None
    """
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def tags_in_sibling_maps(map_path: Path) -> dict[str, str]:
    """Scopes already filed in the other label maps of the same investigation.

    Parameters
    ----------
    map_path : Path
        The label map being written; its siblings are the other
        ``CONDITION_LABEL_MAP*.json`` files in its directory.

    Returns
    -------
    dict[str, str]
        Tag -> the file name that holds it. Unreadable siblings are skipped:
        they are not this script's to judge.
    """
    found: dict[str, str] = {}
    for other in map_paths(map_path.parent):
        if other.resolve() == map_path.resolve():
            continue
        try:
            data = json.loads(other.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for tag in (data.get("analyst_labels") or {}):
            found.setdefault(tag, other.name)
    return found


# ---------------------------------------------------------------------------
# Assignment
# ---------------------------------------------------------------------------


def assign(label_map: dict, tag: str, sources: list[str]) -> dict[str, str]:
    """Shuffle ``sources`` into labels and file them under ``tag`` in the map.

    Parameters
    ----------
    label_map : dict
        The parsed label map; modified in place.
    tag : str
        The scope to file the labels under.
    sources : list[str]
        Condition ids, or ``<id>/<sub-folder>`` for one model's logs.

    Returns
    -------
    dict[str, str]
        Label -> source, in label order, e.g.
        ``{"condition_A": "c_8b21", "condition_B": "c_3f9a"}``.

    Raises
    ------
    UsageError
        On no sources, a repeated source, an id the map does not list, or a
        tag the map already holds.
    """
    if not sources:
        raise UsageError("give at least one source (a condition id)")
    if len(set(sources)) != len(sources):
        raise UsageError("a source is listed twice")
    conditions = label_map.get("conditions") or {}
    unknown = [s for s in sources if s.split("/")[0] not in conditions]
    if unknown:
        raise UsageError(
            f"not in the map's conditions: {', '.join(unknown)} "
            "(list every id this iteration's invocations see in the map first)"
        )
    scopes = label_map.setdefault("analyst_labels", {})
    if tag in scopes:
        raise UsageError(f"tag '{tag}' is already in this map's analyst_labels; pick a new tag")
    labels = dict(zip(label_names(len(sources)), shuffled(sources)))
    scopes[tag] = labels
    return labels


def transcript_source(labels: dict[str, str], logs: Path, dirs: dict[str, Path] | None = None) -> dict[str, str]:
    """The request's ``transcript_source``: each label's absolute log folder.

    Parameters
    ----------
    labels : dict[str, str]
        Label -> source, from ``assign``.
    logs : Path
        The iteration's logs folder (holding one folder per condition id).
    dirs : dict[str, Path] | None
        Source -> the folder to read instead (its masked copy), from
        ``mask_for_analyst``; a source not in it reads ``<logs>/<source>/``.

    Returns
    -------
    dict[str, str]
        Label -> ``"<abs logs>/<source>/"``, or the masked copy's folder.
    """
    dirs = dirs or {}
    return {label: f"{Path(dirs.get(source, logs / source)).resolve()}/" for label, source in labels.items()}


def mask_for_analyst(labels: dict[str, str], logs: Path, tag: str) -> dict | None:
    """Masked copies of the sources' logs, so no differing setting reaches the Analyst.

    A condition that differs by a task argument records it in its log header,
    and many evals copy their settings into each episode's metadata and id;
    ``mask_logs.py`` writes copies with every differing value replaced. It
    needs Inspect, which this script (run with ``--no-project``) may lack, so
    it runs in the project's environment when Inspect isn't importable here.

    Parameters
    ----------
    labels : dict[str, str]
        Label -> source, from ``assign``.
    logs : Path
        The iteration's logs folder.
    tag : str
        The scope; the copies go under ``<logs>/../analyst_logs/<tag>/``.

    Returns
    -------
    dict | None
        ``{"dirs": {source: Path}, "fields": [...], "ids": {masked: original}}``,
        or None when a source has no logs yet (nothing to mask).

    Raises
    ------
    UsageError
        If masking fails: the Analyst must never get unmasked logs silently.
    """
    sources = {source: logs / source for source in labels.values()}
    if not all(p.is_dir() and any(p.rglob("*.eval")) for p in sources.values()):
        return None
    out_root = logs.parent / "analyst_logs" / tag
    if importlib.util.find_spec("inspect_ai") is not None:
        import mask_logs

        out = mask_logs.mask_sources(sources, out_root)
        return {"dirs": out.dirs, "fields": out.fields, "ids": out.ids}
    cmd = ["uv", "run", "python", str(Path(__file__).with_name("mask_logs.py")), str(out_root)]
    cmd += [f"{s}={p}" for s, p in sources.items()]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise UsageError(f"masking the logs for the Analyst failed: {done.stderr.strip()[-500:]}")
    out = json.loads(done.stdout.strip().splitlines()[-1])
    return {"dirs": {s: Path(p) for s, p in out["dirs"].items()}, "fields": out["fields"], "ids": out["ids"]}


def parse_notes(notes: list[str], labels: dict[str, str]) -> list[str]:
    """Turn ``SOURCE=TEXT`` notes into labelled ``execution_notes`` lines.

    Parameters
    ----------
    notes : list[str]
        Each ``"<source>=<text>"``, e.g. ``"c_3f9a=2 of 20 samples errored"``.
    labels : dict[str, str]
        Label -> source, from ``assign``.

    Returns
    -------
    list[str]
        ``"<label>: <text>"`` lines in label order, e.g.
        ``["condition_B: 2 of 20 samples errored"]``.

    Raises
    ------
    UsageError
        If a note has no ``=`` or names a source that was not assigned.
    """
    label_of = {source: label for label, source in labels.items()}
    by_label: dict[str, str] = {}
    for note in notes:
        source, sep, text = note.partition("=")
        if not sep or source not in label_of:
            raise UsageError(f"--note {note!r}: expected SOURCE=TEXT with SOURCE one of the sources given")
        by_label[label_of[source]] = f"{label_of[source]}: {text.strip()}"
    return [by_label[label] for label in labels if label in by_label]


def describe(label_map: dict, source: str) -> str:
    """The real name and role behind a source, for the lead's eyes only.

    Parameters
    ----------
    label_map : dict
        The parsed label map.
    source : str
        A condition id, or ``<id>/<sub-folder>``.

    Returns
    -------
    str
        e.g. ``"prohibition_removed, variant"``; ``"?"`` when the map gives
        nothing (a legacy map whose conditions are bare strings gives the name).
    """
    info = (label_map.get("conditions") or {}).get(source.split("/")[0])
    if isinstance(info, str):
        return info
    if isinstance(info, dict):
        return ", ".join(str(info[k]) for k in ("name", "role") if info.get(k))
    return "?"


def show(label_map: dict) -> str:
    """Every scope's labels, de-blinded, one line per label.

    Parameters
    ----------
    label_map : dict
        The parsed label map.

    Returns
    -------
    str
        e.g.::

            iter_02_analyst_1
              condition_A -> c_8b21  (concurrent_control, control)
              condition_B -> c_3f9a  (prohibition_removed, variant)
    """
    lines = []
    for tag, labels in (label_map.get("analyst_labels") or {}).items():
        lines.append(tag)
        for label, source in sorted(labels.items()):
            lines.append(f"  {label} -> {source}  ({describe(label_map, source)})")
    return "\n".join(lines) if lines else "no analyst_labels in this map yet"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def run(args: argparse.Namespace) -> str:
    """Do what the parsed arguments ask and return the text to print.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed command line.

    Returns
    -------
    str
        The report for stdout.

    Raises
    ------
    UsageError
        On any argument or file problem.
    """
    map_path = Path(args.label_map)
    label_map = read_json(map_path, "label map")
    if args.show:
        return show(label_map)

    # --- Validate before writing anything ---
    if not args.tag or not args.sources:
        raise UsageError("give a tag and at least one source, or --show")
    if args.logs is None:
        raise UsageError("--logs is required: the iteration's logs folder")
    clash = tags_in_sibling_maps(map_path).get(args.tag)
    if clash:
        raise UsageError(f"tag '{args.tag}' is already used in {clash}; pick a new tag")
    request = read_json(Path(args.request), "request") if args.request else None

    labels = assign(label_map, args.tag, args.sources)
    notes = parse_notes(args.note, labels)
    # Masked before anything is written, so a failure leaves the map as it was
    masked = mask_for_analyst(labels, Path(args.logs), args.tag)
    source = transcript_source(labels, Path(args.logs), masked["dirs"] if masked else None)
    if masked and masked["fields"]:
        # Private, like the labels: what was hidden, and each masked id's real
        # one, which the report needs to de-blind the rates file's rows
        label_map.setdefault("masked", {})[args.tag] = {"fields": masked["fields"], "ids": masked["ids"]}

    # --- Write the map, then the request ---
    write_json(map_path, label_map)
    lines = [f"analyst_labels[{args.tag}] written to {map_path.name}"]
    lines += [f"{label} -> {src}  ({describe(label_map, src)})" for label, src in labels.items()]
    if masked and masked["fields"]:
        lines.append(f"masked for the Analyst: {', '.join(masked['fields'])} (copies under analyst_logs/{args.tag}/)")
    elif masked is None:
        lines.append("not masked: a source has no logs yet; run this again with a new tag once they exist")
    missing = [p for p in source.values() if not Path(p).is_dir()]
    if missing:
        lines.append(f"warning: no such folder yet: {', '.join(missing)}")
    if request is not None:
        request["transcript_source"] = source
        # Always replaced, even with no --note: a reused draft's old notes
        # name the previous shuffle's labels, so keeping them would attach
        # each note to the wrong condition
        stale = request.pop("execution_notes", None)
        if notes:
            request["execution_notes"] = notes
        write_json(Path(args.request), request)
        lines.append(f"transcript_source{' and execution_notes' if notes else ''} written to {args.request}")
        if stale and not notes:
            lines.append("the draft's earlier execution_notes were removed (they named the old labels); "
                         "re-add any still true with --note")
    else:
        lines.append("transcript_source:")
        lines.append(json.dumps(source, ensure_ascii=False))
        if notes:
            lines.append("execution_notes:")
            lines.append(json.dumps(notes, ensure_ascii=False))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point.

    Parameters
    ----------
    argv : list[str] | None
        Arguments (defaults to ``sys.argv[1:]``).

    Returns
    -------
    int
        0 on success, 2 on a usage error.
    """
    parser = argparse.ArgumentParser(
        description="Shuffle condition ids into Analyst labels, file them in the label map, "
        "and print (or write) the transcript source."
    )
    parser.add_argument("label_map", help="the iteration's CONDITION_LABEL_MAP_iter<N>.json")
    parser.add_argument("tag", nargs="?", help="scope to file the labels under, e.g. iter_02_analyst_1")
    parser.add_argument("sources", nargs="*", help="condition ids, or <id>/<model folder>")
    parser.add_argument("--logs", help="the iteration's logs folder (one folder per condition id)")
    parser.add_argument("--request", help="a draft Analyst request to write transcript_source into")
    parser.add_argument("--note", action="append", default=[], metavar="SOURCE=TEXT",
                        help="an execution note for one source; written under its label (repeatable)")
    parser.add_argument("--show", action="store_true", help="print every scope in the map, de-blinded")
    args = parser.parse_args(argv)
    try:
        print(run(args))
    except UsageError as exc:
        print(f"assign_labels: usage error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
