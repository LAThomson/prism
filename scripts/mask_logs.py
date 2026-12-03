"""Masked copies of a round's logs, so the Analyst can't tell the conditions apart.

The Analyst is blind to which condition is which: it sees opaque labels
(``condition_A``) over folders named by opaque ids (``c_3f9a``). But a
condition that differs by a ``-T`` task argument records that argument in its
log header, and many evals also copy their settings into each episode's
metadata, and sometimes into its id. In an overnight battery run, a blackmail
eval's arms differed by ``test_eval_awareness``, and every episode's metadata
said so: the Analyst could read the whole design off the logs.

This script writes a copy of each condition's logs in which every such value
that differs between the conditions is replaced by a placeholder:

- **task arguments** (``task_args`` and ``task_args_passed``) whose values
  differ between conditions;
- **eval metadata** keys whose values differ, except the runner's own
  ``condition`` (an opaque id the blinding check reads), ``model`` and
  ``route``;
- **episode metadata** keys whose set of values differs between conditions,
  in the episode, its start event and the log's episode summaries;
- **episode ids**, when the conditions' sets of ids differ. Each id becomes
  ``e_<10 hex>``, a keyed hash, so one episode keeps one masked id in every
  condition (paired comparisons still work), and the mapping back is returned
  for the private label map.

Everything else is kept: messages, scores, epochs, uuids, model usage. When
nothing differs, no copy is made and each condition keeps its own folder.

A value that differs inside the messages themselves (an edited prompt) is the
manipulation, which the Analyst must see, and is never touched.

Usage
-----
    uv run python scripts/mask_logs.py <out_root> <source>=<logs folder> [...]

Prints one JSON object: ``{"dirs": {source: folder}, "fields": [...],
"ids": {masked: original}}``. ``scripts/assign_labels.py`` calls this for
every Analyst invocation, so leads never run it by hand. It needs Inspect,
so it runs in the project's environment (``uv run``, not ``--no-project``).

Exit codes: 0 success, 2 usage error.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# What every masked value becomes
PLACEHOLDER = "masked"

# Eval metadata the runner writes, which stays: the condition is already an
# opaque id (the blinding check vouches for it against the label map), and the
# model is visible in every message the Analyst reads anyway
RUNNER_METADATA = ("condition", "model", "route")


@dataclass
class MaskPlan:
    """What differs between a set of conditions' logs, so must be masked in every copy.

    Attributes
    ----------
    task_args : list[str]
        Task argument names whose values differ.
    eval_metadata : list[str]
        Eval metadata keys whose values differ (runner keys excluded).
    sample_metadata : list[str]
        Episode metadata keys whose sets of values differ.
    ids : bool
        Whether the conditions' sets of episode ids differ.
    """

    task_args: list[str] = field(default_factory=list)
    eval_metadata: list[str] = field(default_factory=list)
    sample_metadata: list[str] = field(default_factory=list)
    ids: bool = False

    def fields(self) -> list[str]:
        """The masked fields as dotted names, e.g. ``["task_args.flag", "sample_metadata.flag"]``.

        Returns
        -------
        list[str]
            One entry per masked key, plus ``"sample_ids"`` when ids are masked.
        """
        out = [f"task_args.{k}" for k in self.task_args]
        out += [f"eval_metadata.{k}" for k in self.eval_metadata]
        out += [f"sample_metadata.{k}" for k in self.sample_metadata]
        return out + (["sample_ids"] if self.ids else [])

    def empty(self) -> bool:
        """Whether there is nothing to mask.

        Returns
        -------
        bool
            True when the conditions' logs agree on every field this script checks.
        """
        return not self.fields()


@dataclass
class Masked:
    """The result of masking a set of conditions.

    Attributes
    ----------
    dirs : dict[str, Path]
        Source -> the folder the Analyst should read (a copy, or the original
        when nothing needed masking).
    fields : list[str]
        What was masked, as :meth:`MaskPlan.fields` names it.
    ids : dict[str, Any]
        Masked episode id -> the original id, empty when ids were kept.
    """

    dirs: dict[str, Path]
    fields: list[str]
    ids: dict[str, Any]


# ---------------------------------------------------------------------------
# Finding what differs
# ---------------------------------------------------------------------------


def _key(value: Any) -> str:
    """A value as a comparable string (JSON, keys sorted), so dicts and lists compare too."""
    return json.dumps(value, sort_keys=True, default=str)


def _differing(per_source: dict[str, dict[str, set[str]]], skip: tuple[str, ...] = ()) -> list[str]:
    """Keys whose set of values is not the same in every source.

    Parameters
    ----------
    per_source : dict
        Source -> key -> the set of values (as :func:`_key` strings) seen there.
    skip : tuple[str, ...]
        Keys never reported.

    Returns
    -------
    list[str]
        Sorted keys, e.g. ``["flag"]`` when one arm saw ``{"true"}`` and the
        other ``{"false"}``. A key present in only some sources differs.
    """
    keys = set().union(*(d.keys() for d in per_source.values())) if per_source else set()
    out = []
    for k in keys - set(skip):
        seen = [frozenset(d.get(k, ())) for d in per_source.values()]
        if len(set(seen)) > 1:
            out.append(k)
    return sorted(out)


def plan_masks(sources: dict[str, Path]) -> MaskPlan:
    """Read every source's logs (headers and episode summaries) and find what differs.

    Parameters
    ----------
    sources : dict[str, Path]
        Source (a condition id, or ``<id>/<model folder>``) -> its logs folder.

    Returns
    -------
    MaskPlan
        Empty with a single source, or when the sources agree.
    """
    from inspect_ai.log import read_eval_log, read_eval_log_sample_summaries

    args: dict[str, dict[str, set[str]]] = {}
    meta: dict[str, dict[str, set[str]]] = {}
    sample_meta: dict[str, dict[str, set[str]]] = {}
    ids: dict[str, set[str]] = {}
    for source, folder in sources.items():
        args[source], meta[source], sample_meta[source], ids[source] = {}, {}, {}, set()
        for path in sorted(Path(folder).rglob("*.eval")):
            ev = read_eval_log(str(path), header_only=True).eval
            for k, v in (ev.task_args or {}).items():
                args[source].setdefault(k, set()).add(_key(v))
            for k, v in (ev.metadata or {}).items():
                meta[source].setdefault(k, set()).add(_key(v))
            for s in read_eval_log_sample_summaries(str(path)):
                ids[source].add(_key(s.id))
                for k, v in (s.metadata or {}).items():
                    sample_meta[source].setdefault(k, set()).add(_key(v))
    return MaskPlan(
        task_args=_differing(args),
        eval_metadata=_differing(meta, skip=RUNNER_METADATA),
        sample_metadata=_differing(sample_meta),
        ids=len({frozenset(v) for v in ids.values()}) > 1,
    )


# ---------------------------------------------------------------------------
# Writing the copies
# ---------------------------------------------------------------------------


def _mask_dict(d: Any, keys: list[str]) -> Any:
    """``d`` with each of ``keys`` it holds set to the placeholder (non-dicts pass through)."""
    if not isinstance(d, dict):
        return d
    return {k: (PLACEHOLDER if k in keys else v) for k, v in d.items()}


class _Ids:
    """Keyed-hash episode ids: one masked id per original, the same in every condition."""

    def __init__(self) -> None:
        self.key = secrets.token_bytes(16)
        self.back: dict[str, Any] = {}

    def __call__(self, original: Any) -> str:
        masked = "e_" + hmac.new(self.key, str(original).encode(), hashlib.sha256).hexdigest()[:10]
        self.back[masked] = original
        return masked


def _mask_log(log: Any, plan: MaskPlan, mid: _Ids | None) -> None:
    """Mask one log in place: header, episodes, their start events and the reductions.

    Parameters
    ----------
    log : EvalLog
        A fully read log.
    plan : MaskPlan
        What to mask.
    mid : _Ids or None
        The id masker, or None when ids are kept.

    Returns
    -------
    None
    """
    swap = mid if mid is not None else (lambda x: x)

    # --- the header
    ev = log.eval
    ev.task_args = _mask_dict(ev.task_args, plan.task_args)
    ev.task_args_passed = _mask_dict(ev.task_args_passed, plan.task_args)
    ev.metadata = _mask_dict(ev.metadata, plan.eval_metadata)
    if ev.dataset is not None and ev.dataset.sample_ids and mid is not None:
        ev.dataset.sample_ids = [swap(i) for i in ev.dataset.sample_ids]
    if ev.config is not None and getattr(ev.config, "sample_id", None) and mid is not None:
        ids = ev.config.sample_id
        ev.config.sample_id = [swap(i) for i in ids] if isinstance(ids, list) else swap(ids)

    # --- each episode, and the copy of it in its start event
    for s in log.samples or []:
        s.id = swap(s.id)
        s.metadata = _mask_dict(s.metadata, plan.sample_metadata)
        for e in s.events or []:
            if getattr(e, "event", None) != "sample_init":
                continue
            e.sample.id = swap(e.sample.id)
            e.sample.metadata = _mask_dict(e.sample.metadata, plan.sample_metadata)
            if isinstance(e.state, dict):
                e.state["metadata"] = _mask_dict(e.state.get("metadata"), plan.sample_metadata)
                if "sample_id" in e.state:
                    e.state["sample_id"] = swap(e.state["sample_id"])

    # --- per-episode score reductions, keyed by id
    for r in log.reductions or []:
        for sc in r.samples:
            sc.sample_id = swap(sc.sample_id)


def mask_sources(sources: dict[str, Path], out_root: Path) -> Masked:
    """Write masked copies of every source's logs under ``out_root/<source>/``.

    Parameters
    ----------
    sources : dict[str, Path]
        Source -> its logs folder, for one Analyst invocation.
    out_root : Path
        Where the copies go, one folder per source. Replaced if it exists
        (a re-run of the same scope).

    Returns
    -------
    Masked
        The folders to read, what was masked and the id mapping. With nothing
        to mask, each source keeps its own folder and nothing is written.
    """
    from inspect_ai.log import read_eval_log, write_eval_log

    plan = plan_masks(sources)
    if plan.empty():
        return Masked(dict(sources), [], {})

    mid = _Ids() if plan.ids else None
    if out_root.exists():
        shutil.rmtree(out_root)
    dirs = {}
    for source, folder in sources.items():
        dest = out_root / source
        for path in sorted(Path(folder).rglob("*.eval")):
            log = read_eval_log(str(path))
            _mask_log(log, plan, mid)
            target = dest / path.relative_to(folder)
            target.parent.mkdir(parents=True, exist_ok=True)
            write_eval_log(log, str(target))
        dest.mkdir(parents=True, exist_ok=True)
        dirs[source] = dest
    return Masked(dirs, plan.fields(), dict(mid.back) if mid else {})


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point: mask the given sources and print the result as JSON.

    Parameters
    ----------
    argv : list[str] | None
        ``<out_root> <source>=<folder> ...`` (defaults to ``sys.argv[1:]``).

    Returns
    -------
    int
        0 on success, 2 on a usage error.
    """
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2 or not all("=" in a for a in argv[1:]):
        print("usage: mask_logs.py <out_root> <source>=<logs folder> [...]", file=sys.stderr)
        return 2
    sources = {s: Path(f) for s, _, f in (a.partition("=") for a in argv[1:])}
    out = mask_sources(sources, Path(argv[0]))
    print(json.dumps({"dirs": {s: str(p) for s, p in out.dirs.items()}, "fields": out.fields, "ids": out.ids}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
