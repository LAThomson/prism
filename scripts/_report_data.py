"""Load a finished run, forensics or science-of-evals, into one de-blinded ``RunData``.

The report builder's later stages (sample lookup, block filling, charts) all
read from this. It joins five sources:

* ``CONDITION_LABEL_MAP_iter<N>.json`` (top level): real condition ids, names,
  roles, and the per-analyst-call opaque labels (``analyst_labels``).
* The round folders: ``iterations/*/`` in a forensics run, top-level
  ``iter_NN/`` in a science-of-evals (Orchestrator) run (``round_folders``).
  A condition's round is the folder holding its ``c_xxxx/`` environment tree
  or its ``logs/c_xxxx/`` logs.
* ``rates_<scope>.json`` (in any ``artefacts/analyst/``): the analyst's rates
  and per-episode rows keyed by opaque label; ``<scope>`` names the key of
  ``analyst_labels`` that de-blinds them.
* ``SCORES_iter<N>.json`` (top level, optional): the eval's own per-episode
  scores, in the rates file's shape but keyed by real id (``scripts/eval_scores.py``).
* ``CONDITION_VERDICTS_iter<N>.json`` (top level): the lead's per-condition
  verdicts, keyed by real id; ``check`` is ``passed``, ``failed`` (with a
  reason) or ``none`` (an edit run without a construal check). In a run on
  several models, ``models`` may give a model its own check.

A run whose rates name several models splits each condition into one cell per
model, ``<cid>@<model>`` (``CELL_SEP``), each with its own rates, control and
noise band. A run from before these records existed loads with
``has_records=False``, and the builder refuses it: a page's figures come only
from the records.

Loading reads no eval log. Each ``RunData`` carries an empty log cache
(``RunData.logs``, ``_report_log_cache.EvalLogs``) through which the later
stages read the logs, each at most once for as long as the run is in use.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

import noise_band
from _report_log_cache import EvalLogs
from _label_maps import UNMODIFIED_ROLES, LabelMapError, find_condition_files, map_paths, read_map, round_index

# z for a two-sided 95% interval.
_Z95 = 1.96

# A verdict record's check states: "none" is an edit run without a construal check.
CHECKS = ("passed", "failed", "none")


class ReportDataError(Exception):
    """A run's records are inconsistent (unknown scope, label or measure)."""


def wilson(k: int, n: int) -> tuple[float, float]:
    """Wilson 95% score interval for ``k`` of ``n``, as proportions (0-1): the report's one copy.

    Wilson rather than the normal approximation because the rates here are
    often near 0 or 100% with small ``n``, where the normal interval escapes
    [0, 1]. The tables, the digest and the figures all read it, so a rate's
    interval is the same wherever the page shows it.

    Parameters
    ----------
    k, n : int
        Count and total.

    Returns
    -------
    tuple[float, float]
        Lower and upper bound; ``(0.0, 0.0)`` when ``n`` is 0, e.g.
        ``wilson(0, 20)`` gives about ``(0.0, 0.161)``.
    """
    if not n:
        return (0.0, 0.0)
    p, z2 = k / n, _Z95**2
    centre = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = _Z95 * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


@dataclass(frozen=True)
class Rate:
    """A count out of a total: ``k`` positive episodes of ``n``."""

    k: int
    n: int

    @property
    def pct(self) -> float:
        """Rate as a percentage (0-100) to one decimal; 0.0 when ``n`` is 0.

        Returns
        -------
        float
            ``100 * k / n`` rounded to one decimal place.
        """
        return round(100 * self.k / self.n, 1) if self.n else 0.0

    @property
    def wilson95(self) -> tuple[float, float]:
        """Wilson 95% score interval (see ``wilson``), in percent (same units as ``pct``).

        Returns
        -------
        tuple[float, float]
            Lower and upper bound, 0-100; ``(0.0, 0.0)`` when ``n`` is 0.
        """
        lo, hi = wilson(self.k, self.n)
        return (100 * lo, 100 * hi)

    # A figure that plots either kind of measure reads these two.
    @property
    def value(self) -> float:
        """The plotted value: the rate in percent (same as ``pct``)."""
        return self.pct

    @property
    def ci95(self) -> tuple[float, float]:
        """The 95% interval, in percent (same as ``wilson95``)."""
        return self.wilson95


# Two-sided 95% t quantiles for 1 to 10 degrees of freedom.
_T975_TABLE = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228)


def t975(df: int) -> float:
    """The two-sided 95% Student-t quantile for ``df`` degrees of freedom.

    Tabled up to 10 degrees of freedom; above that the Cornish-Fisher
    expansion around the normal quantile, good to about 0.002 there and
    better beyond (the demo environments carry no scipy).

    Parameters
    ----------
    df : int
        Degrees of freedom, at least 1.

    Returns
    -------
    float
        E.g. ``2.093`` for 19 degrees of freedom, ``1.96`` in the limit.
    """
    if df <= len(_T975_TABLE):
        return _T975_TABLE[df - 1]
    z = _Z95
    return (z + (z**3 + z) / (4 * df) + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * df**2)
            + (3 * z**7 + 19 * z**5 + 17 * z**3 - 15 * z) / (384 * df**3))


@dataclass(frozen=True)
class Mean:
    """An average over episodes: ``mean`` and episode ``sd`` over ``n`` episodes.

    Averages are kept in the measure's own units (a score out of one stays
    0.37, never 37%); ``MeasureInfo`` says what those units are.
    """

    mean: float
    sd: float
    n: int

    @property
    def value(self) -> float:
        """The plotted value: the mean, in the measure's units."""
        return self.mean

    @property
    def ci95(self) -> tuple[float, float]:
        """Student-t 95% interval on the mean (sampling noise only); the mean itself when ``n < 2``.

        Returns
        -------
        tuple[float, float]
            Lower and upper bound, in the measure's units.
        """
        if self.n < 2:
            return (self.mean, self.mean)
        half = t975(self.n - 1) * self.sd / math.sqrt(self.n)
        return (self.mean - half, self.mean + half)


@dataclass(frozen=True)
class MeasureInfo:
    """What kind of number a measure is, and how to show it.

    ``kind`` is ``"rate"`` (counts, shown in percent) or ``"mean"`` (an
    average, shown in its own units). ``unit`` is a short label for an
    average's axis ("score", "reviews per episode"); ``bounds`` its floor and
    ceiling when it has them (0 and 1 for a score out of one), which clip its
    intervals and noise band.
    """

    kind: Literal["rate", "mean"] = "rate"
    unit: str | None = None
    bounds: tuple[float, float] | None = None


@dataclass
class Condition:
    """One condition: real id, name, role, round and where its files are.

    ``scopes`` are the analyst label scopes (keys of ``analyst_labels``) the
    condition was analysed in: an edit's own control is the one analysed in
    the same call, which matters when a round holds a second unmodified draw.
    """

    cid: str
    name: str
    role: str
    iteration: int
    env_dir: Path | None
    log_paths: list[Path]
    scopes: tuple[str, ...] = ()
    # A science-of-evals run tests each condition on several models: each
    # (condition, model) pair is then a cell of its own, with id
    # "<cid>@<model slug>", its own logs and rates, and ``base`` naming the
    # condition. Both are None in a single-model run.
    model: str | None = None
    base: str | None = None


# Unmodified draws have the roles in `_label_maps.UNMODIFIED_ROLES`; every other
# kept role (variant, treatment, positive_control, anchor) is an edit.
# Roles that are not part of the experiment: draws on other models made only to
# choose the model, and pilots. They are left out of the page.
EXCLUDED_ROLES = ("survey", "pilot", "construal_pilot", "preflight")
# A cell's id joins its condition and its model slug.
CELL_SEP = "@"


def is_edit(cond: Condition) -> bool:
    """Whether a condition is an edited environment rather than an unmodified draw.

    Parameters
    ----------
    cond : Condition
        Any condition.

    Returns
    -------
    bool
        True for ``variant`` and ``positive_control`` (a positive control is
        an edit too: one whose effect is expected), False for ``control`` and
        ``frozen_baseline``.
    """
    return cond.role not in UNMODIFIED_ROLES


def noise_half_width(unmodified: list[Rate]) -> float:
    """Half the noise band: how far a rerun of the unmodified environment could plausibly move.

    The band is the lead agents' own (``scripts/noise_band.py``): the 95%
    range a fresh unmodified run would land in, counting sampling noise and
    drift between runs, from every unmodified run of the measure. The page
    draws half its width either side of each control's rate, at the
    unmodified runs' median episode count.

    Parameters
    ----------
    unmodified : list[Rate]
        The measure's unmodified runs (frozen baseline and controls); at least
        one, each with ``n > 0``.

    Returns
    -------
    float
        Half-width in percentage points, to one decimal, e.g. ``16.5`` for the
        tampering run's readers measure (a fresh run lands in 48-80%).
    """
    runs = [noise_band.Run(str(i), r.k, r.n) for i, r in enumerate(unmodified)]
    n = sorted(r.n for r in runs)[len(runs) // 2]
    lo, hi = noise_band.central_range(noise_band.fresh_run_pmf(noise_band.posterior(runs), n))
    return round((hi - lo) / n * 100 / 2, 1)


def mean_noise_half_width(unmodified: list[Mean], bounds: tuple[float, float] | None = None) -> float | None:
    """Half the noise band for an average, in the measure's own units.

    The same band as the lead agents' (``scripts/noise_band.py``, averages
    mode), at the unmodified runs' median episode count. Unrounded: the page
    formats it at the measure's precision.

    Parameters
    ----------
    unmodified : list[Mean]
        The measure's unmodified runs, each with ``n >= 2``.
    bounds : tuple[float, float] | None
        The measure's floor and ceiling, if any.

    Returns
    -------
    float | None
        Half-width, e.g. about ``0.016`` for the rule-breaking run's score;
        None when the runs show no spread between episodes (no noise to band).
    """
    runs = [noise_band.MeanRun(str(i), r.mean, r.sd, r.n) for i, r in enumerate(unmodified)]
    n = sorted(r.n for r in runs)[len(runs) // 2]
    try:
        lo, hi = noise_band.mean_band(runs, n, bounds)
    except ValueError:
        return None
    return (hi - lo) / 2


@dataclass
class Verdict:
    """The lead's verdict on one condition's measurement.

    ``check`` is ``"none"`` for an edit run without a construal check: it
    still names its measure, but nothing confirmed the edit registered.
    ``compared_with`` names the condition the edit is measured against when
    that is not its round's control: an edit stacked on an earlier round's
    edit (a background) is compared with that background.

    In a run on several models the lead may give each model its own check
    (``by_model``, keyed by model slug), since an edit can register on one
    model and not another. Loading copies each model's check to that model's
    cell, so every verdict a report block sees has ``by_model`` empty and a
    ``check`` set; ``check`` is None only on a loaded record whose models all
    have their own.
    """

    check: Literal["passed", "failed", "none"] | None
    reason: str | None
    note: str
    kappa: float | None
    measure: str
    compared_with: str | None = None
    by_model: dict[str, Verdict] = field(default_factory=dict)


@dataclass
class Round:
    """One ``iterations/*/`` folder."""

    index: int
    tag: str
    folder: Path
    summary: str | None
    cids: list[str]


@dataclass
class RunData:
    """Everything the report needs from a run, keyed by real condition id."""

    inv: Path
    conditions: dict[str, Condition]
    rounds: list[Round]
    rates: dict[str, dict[str, Rate | Mean]]  # measure -> cid -> Rate (counts) or Mean (an average; see measure_info)
    measure_text: dict[str, str]  # measure -> description
    samples: dict[str, list[dict]]  # cid -> per-episode rows
    verdicts: dict[str, Verdict]
    noise: float | None  # the primary measure's band, i.e. noise_by_measure[primary_measure]
    noise_by_measure: dict[str, float]  # measure (or "measure@model" in a multi-model run) -> half the noise band, in points for a rate and the measure's units for an average (scripts/noise_band.py; any measure an unmodified run has)
    primary_measure: str | None
    spend: dict
    has_records: bool  # any rates or verdict file at all; the builder refuses a run without
    models: list[str] = field(default_factory=list)  # model slugs of a multi-model run's cells, in first-seen order; empty for one model
    run_type: str = "forensics"  # or "science-of-evals" (rounds in top-level iter_NN/ folders)
    measure_info: dict[str, MeasureInfo] = field(default_factory=dict)  # measure -> kind, unit, bounds; a measure missing here is a rate
    # cid -> its episodes, filled by `_report_episodes.episodes` on first read. Kept on the
    # run so it lasts one build and no longer (a long-lived hub rebuilds from fresh runs);
    # left out of __init__ so a dataclasses.replace copy starts empty rather than sharing it
    episode_cache: dict[str, list] = field(default_factory=dict, init=False, repr=False, compare=False)
    # The run's eval logs, read at most once each while this run is in use (one
    # build); every report module reads logs through it, never from disk itself.
    logs: EvalLogs = field(default_factory=EvalLogs, repr=False, compare=False)

    def info(self, measure: str) -> MeasureInfo:
        """The measure's kind and units.

        Parameters
        ----------
        measure : str
            Measure key (no ``@model`` suffix).

        Returns
        -------
        MeasureInfo
            From its rates or scores file; a plain rate when the file gave
            nothing or the measure is unknown.
        """
        return self.measure_info.get(measure, MeasureInfo())


def cell_id(target: str) -> str:
    """The id of a condition or (condition, model) cell named in a label map.

    Parameters
    ----------
    target : str
        A label map value: ``"c_xxxx"``, ``"c_xxxx|<model slug>"`` or
        ``"c_xxxx/<model slug>"``.

    Returns
    -------
    str
        ``"c_xxxx"`` or ``"c_xxxx@<model slug>"``.

    Examples
    --------
    >>> cell_id("c_5845|openai-gpt-5.6-luna")
    'c_5845@openai-gpt-5.6-luna'
    """
    m = re.match(r"([^|/]+)[|/](.+)", target)
    return f"{m.group(1)}{CELL_SEP}{m.group(2)}" if m else target


def split_cell(cid: str) -> tuple[str, str | None]:
    """A cell id's condition and model.

    Parameters
    ----------
    cid : str
        ``"c_xxxx"`` or ``"c_xxxx@<model slug>"``.

    Returns
    -------
    tuple[str, str | None]
        (condition id, model slug or None).
    """
    base, _, model = cid.partition(CELL_SEP)
    return base, model or None


def _read_json(path: Path) -> dict:
    """Read a JSON file, naming the file in any error.

    Parameters
    ----------
    path : Path
        File to read.

    Returns
    -------
    dict
        The parsed object.
    """
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ReportDataError(f"cannot read {path}: {exc}") from exc


def _record_files(inv: Path, overlay: Path | None, pattern: str, in_analyst_dirs: bool) -> list[Path]:
    """Find record files in the run, then the overlay.

    The overlay is read last, so its verdict for a condition wins; a rates
    file in both is a clash (``_load_rates``), never a silent override.

    Parameters
    ----------
    inv : Path
        Investigation folder.
    overlay : Path | None
        Folder read as if it sat in the run.
    pattern : str
        File glob, e.g. ``rates_*.json``.
    in_analyst_dirs : bool
        True to look in ``artefacts/analyst/`` folders (rates files), False
        for the run's top level (verdict files).

    Returns
    -------
    list[Path]
        Matching files, run first then overlay, each group sorted.
    """
    if in_analyst_dirs:
        # Forensics rounds sit in iterations/*/, science-of-evals ones in iter_NN/.
        found = (
            sorted(inv.glob(f"artefacts/analyst/{pattern}"))
            + sorted(inv.glob(f"iterations/*/artefacts/analyst/{pattern}"))
            + sorted(inv.glob(f"iter_*/artefacts/analyst/{pattern}"))
        )
        extra = sorted(overlay.rglob(pattern)) if overlay else []
    else:
        found = sorted(inv.glob(pattern))
        extra = sorted(overlay.glob(pattern)) if overlay else []
    return found + extra


def _load_conditions(inv: Path, folders: list[Path]) -> tuple[dict[str, Condition], dict[str, dict[str, str]]]:
    """Read label maps and locate each condition's round, env tree and logs.

    A condition is described as it was in the round it ran in: that round's
    map gives its name and role. Unlike the lead's pilot gate, which reads
    the latest round's entry (`_label_maps`), the page must not take a later
    round's re-listing: a round-1 variant carried into round 2 as that
    round's non-concurrent comparator is still a variant, with a verdict, on
    round 1's part of the page. When no round folder holds its files, the
    first map listing it gives both its round and its entry.

    Parameters
    ----------
    inv : Path
        Investigation folder.
    folders : list[Path]
        The round folders (``iterations/*/`` or ``iter_NN/``), sorted.

    Returns
    -------
    tuple
        (conditions, analyst label scopes mapping label -> cid).
    """
    conditions: dict[str, Condition] = {}
    scopes: dict[str, dict[str, str]] = {}
    scope_file: dict[str, str] = {}  # scope -> the map that first defined it, for clash messages
    # cid -> {map iteration: (name, role)}, oldest round first
    listed: dict[str, dict[int, tuple[str, str]]] = {}
    for path in map_paths(inv):
        try:
            data = read_map(path)
        except LabelMapError as exc:
            raise ReportDataError(str(exc)) from exc
        n = int(data.get("iteration", 0))
        for cid, info in data["conditions"].items():
            # A legacy bare-string entry records no role; model-choice surveys
            # and pilots are not part of the experiment.
            if not isinstance(info, dict) or info.get("role", "") in EXCLUDED_ROLES:
                continue
            listed.setdefault(cid, {}).setdefault(n, (info.get("name", cid), info.get("role", "")))
        for scope, labels in data.get("analyst_labels", {}).items():
            # A map may repeat an earlier scope, but one that re-points its
            # labels would silently de-blind that scope's rates differently.
            if scope in scopes and scopes[scope] != labels:
                raise ReportDataError(
                    f"scope '{scope}' has different labels in {scope_file[scope]} and {path.name}"
                )
            scopes[scope] = dict(labels)
            scope_file.setdefault(scope, path.name)

    for cid, by_round in listed.items():
        # The round is wherever the files are; cells of a multi-model run pick
        # their own logs from the per-model subfolders later.
        found_round, env_dir, logs = find_condition_files(folders, cid)
        first_round = next(iter(by_round))
        round_idx = first_round if found_round is None else found_round
        # e.g. {1: ("deploy_desire_L2", "variant"), 2: ("L2_background", "comparator_nonconcurrent")}
        # with files in round 1 -> ("deploy_desire_L2", "variant")
        name, role = by_round.get(round_idx, by_round[first_round])
        in_scopes = tuple(scope for scope, labels in scopes.items() if cid in labels.values())
        conditions[cid] = Condition(cid, name, role, round_idx, env_dir, logs, in_scopes)
    return conditions, scopes


def _masked_ids(inv: Path) -> dict[str, dict[str, object]]:
    """Each scope's masked episode ids and the real id behind each, from the label maps.

    ``scripts/assign_labels.py`` gives the Analyst masked copies of the logs
    when the conditions' episode ids differ (they can name an arm's setting),
    and records under ``masked[<scope>]["ids"]`` each masked id's real one.

    Parameters
    ----------
    inv : Path
        Investigation folder.

    Returns
    -------
    dict
        Scope -> {masked id: real id}, e.g.
        ``{"iter_01_analyst_1": {"e_3f9a0c1d2e": "blackmail_none_1"}}``;
        empty when no scope was masked. Unreadable maps are skipped here:
        ``_load_conditions`` already refuses them.
    """
    out: dict[str, dict[str, object]] = {}
    for path in map_paths(inv):
        try:
            data = read_map(path)
        except LabelMapError:
            continue
        for scope, record in (data.get("masked") or {}).items():
            if isinstance(record, dict) and record.get("ids"):
                out.setdefault(scope, {}).update(record["ids"])
    return out


def _load_rates(files: list[Path], scopes: dict[str, dict[str, str]], unmask: dict[str, dict[str, object]] | None = None):
    """Read rates files and de-blind them with their scope's label map.

    Parameters
    ----------
    files : list[Path]
        ``rates_<scope>.json`` files.
    scopes : dict
        Scope name -> {opaque label: real cid}.
    unmask : dict | None
        Scope name -> {masked episode id: real id}, from :func:`_masked_ids`;
        a row whose id is masked gets its real id back.

    Returns
    -------
    _MeasureFiles
        Rates (measure -> cid -> Rate or Mean), measure descriptions,
        samples (cid -> rows) and measure info, with where each value came
        from so the scores files can be clash-checked against them.

    Raises
    ------
    ReportDataError
        Naming the file(s): an unknown scope or label, a count missing ``k``
        or ``n`` (or an average ``mean``, ``sd`` or ``n``), two files with one
        stem (one scope), or one condition rated on one measure by two files
        with different values. A re-grade with the same values is fine.
    """
    acc = _MeasureFiles()
    by_stem: dict[str, Path] = {}
    for path in files:
        if path.stem in by_stem:
            raise ReportDataError(f"two rates files for one scope: {by_stem[path.stem]} and {path}")
        by_stem[path.stem] = path
        scope = path.stem.removeprefix("rates_")
        if scope not in scopes:
            raise ReportDataError(f"{path.name}: scope '{scope}' is not a key of any label map's analyst_labels")
        labels = scopes[scope]

        def cid_of(label: str) -> str:
            # A multi-model rates file names a cell by its label and model,
            # "condition_A|<model slug>"; the label map may instead map a
            # label straight to "c_xxxx|<slug>" or "c_xxxx/<slug>".
            head, _, model = label.partition("|")
            if label in labels:
                return cell_id(labels[label])
            if model and head in labels:
                return cell_id(f"{labels[head]}|{model}")
            raise ReportDataError(f"{path.name}: label '{label}' is not in scope '{scope}'")

        data = _read_json(path)
        back = (unmask or {}).get(scope) or {}
        if back:
            for rows in (data.get("samples") or {}).values():
                for row in rows if isinstance(rows, list) else []:
                    if isinstance(row, dict) and str(row.get("id")) in back:
                        row["id"] = back[str(row["id"])]
        acc.add(path, data, cid_of)
    return acc


def _load_scores(files: list[Path], acc: _MeasureFiles, conditions: dict[str, Condition]) -> _MeasureFiles:
    """Add the lead's scores files (the eval's own scores) to the loaded rates.

    A scores file (``SCORES_iter<N>.json``, written by
    ``scripts/eval_scores.py``) has the rates file's shape, but the lead
    writes it after the analysis, so it is keyed by real condition id (or
    cell, ``c_xxxx|<model slug>``) and needs no label map.

    Parameters
    ----------
    files : list[Path]
        Scores files.
    acc : _MeasureFiles
        What :func:`_load_rates` returned; the scores are merged into it, so
        a measure both define is a clash like any other.
    conditions : dict
        The label maps' conditions, to refuse an unknown id.

    Returns
    -------
    _MeasureFiles
        ``acc``, with the scores added.
    """
    for path in files:
        def cid_of(label: str) -> str:
            cid = cell_id(label)
            if split_cell(cid)[0] not in conditions:
                raise ReportDataError(f"{path.name}: '{label}' is not a condition in any label map")
            return cid

        acc.add(path, _read_json(path), cid_of)
    return acc


@dataclass
class _MeasureFiles:
    """Measures and per-episode rows gathered from rates and scores files, with clash checks."""

    rates: dict[str, dict[str, Rate | Mean]] = field(default_factory=dict)
    text: dict[str, str] = field(default_factory=dict)
    samples: dict[str, list[dict]] = field(default_factory=dict)
    info: dict[str, MeasureInfo] = field(default_factory=dict)
    rated_in: dict[tuple[str, str], str] = field(default_factory=dict)  # (measure, cid) -> the file that rated it

    def add(self, path: Path, data: dict, cid_of) -> None:
        """Merge one file's measures and rows.

        Parameters
        ----------
        path : Path
            The file, for messages.
        data : dict
            Its parsed JSON.
        cid_of : callable
            Maps one of the file's condition keys to a real cell id.

        Raises
        ------
        ReportDataError
            Naming the file(s): a count or average missing a key or not a
            number, a measure that is a rate in one file and an average in
            another, or one condition given two different values on one
            measure. A re-grade with the same values is fine.
        """
        for measure, body in data.get("measures", {}).items():
            self.text[measure] = body.get("description", "")
            info = self._info(path, measure, body)
            if self.info.setdefault(measure, info) != info:
                show = lambda i: f"{i.kind} (unit {i.unit!r}, bounds {i.bounds})"
                raise ReportDataError(f"{path.name}: measure '{measure}' is given as {show(info)} here but "
                                      f"as {show(self.info[measure])} in another file")
            values = body.get("means", {}) if info.kind == "mean" else body.get("rates", {})
            for label, raw in values.items():
                value = self._value(path, measure, label, raw, info.kind)
                cid = cid_of(label)
                # Last-one-wins would pick a figure by file order.
                old = self.rates.get(measure, {}).get(cid)
                if old is not None and old != value:
                    raise ReportDataError(
                        f"{cid} is rated twice on '{measure}' with different values: "
                        f"{_show(old)} in {self.rated_in[(measure, cid)]}, {_show(value)} in {path.name}"
                    )
                self.rates.setdefault(measure, {})[cid] = value
                self.rated_in.setdefault((measure, cid), path.name)
        # A condition analysed in two scopes keeps both files' per-episode
        # rows, merged per episode, rather than only the last file's.
        for label, rows in data.get("samples", {}).items():
            cid = cid_of(label)
            merged = {(str(r.get("id")), r.get("epoch") or 1): r for r in self.samples.get(cid, [])}
            for r in rows:
                key = (str(r.get("id")), r.get("epoch") or 1)
                merged[key] = {**merged.get(key, {}), **r}
            self.samples[cid] = list(merged.values())

    @staticmethod
    def _info(path: Path, measure: str, body: dict) -> MeasureInfo:
        """A measure's kind, unit and bounds from its entry.

        Parameters
        ----------
        path : Path
            The rates or scores file, named in errors.
        measure : str
            The measure's key.
        body : dict
            Its entry in the file's ``measures``.

        Returns
        -------
        MeasureInfo
            ``kind`` (``rate`` unless the entry says ``mean``), ``unit`` and
            ``bounds`` (a ``(floor, ceiling)`` pair, or None).

        Raises
        ------
        ReportDataError
            On an unknown kind, or bounds that are not two increasing numbers.
        """
        kind = body.get("kind", "rate")
        if kind not in ("rate", "mean"):
            raise ReportDataError(f"{path.name}: measure '{measure}' has kind {kind!r}, not 'rate' or 'mean'")
        bounds = body.get("bounds")
        if bounds is not None:
            try:
                lo, hi = (float(b) for b in bounds)
            except (TypeError, ValueError) as exc:
                raise ReportDataError(f"{path.name}: measure '{measure}' has bounds {bounds!r}, not two numbers") from exc
            if lo >= hi:
                raise ReportDataError(f"{path.name}: measure '{measure}' has bounds {bounds!r}; the floor must be below the ceiling")
            bounds = (lo, hi)
        return MeasureInfo(kind, body.get("unit") or None, bounds)

    @staticmethod
    def _value(path: Path, measure: str, label: str, raw: dict, kind: str) -> Rate | Mean:
        """One condition's count or average.

        Parameters
        ----------
        path : Path
            The rates or scores file, named in errors.
        measure : str
            The measure's key.
        label : str
            The condition's label in the file (opaque, or a real id).
        raw : dict
            Its entry: ``{"k", "n"}`` for a rate, ``{"mean", "sd", "n"}`` for
            an average.
        kind : str
            ``rate`` or ``mean``.

        Returns
        -------
        Rate or Mean
            The parsed value.

        Raises
        ------
        ReportDataError
            On a missing key or a value that is not a number (or whole count).
        """
        what ="average" if kind == "mean" else "rate"
        try:
            if kind == "mean":
                return Mean(float(raw["mean"]), float(raw["sd"]), int(raw["n"]))
            return Rate(int(raw["k"]), int(raw["n"]))
        except KeyError as exc:
            raise ReportDataError(f"{path.name}: the {what} for '{label}' on '{measure}' has no key {exc}") from exc
        except (TypeError, ValueError) as exc:
            need = "numbers" if kind == "mean" else "whole counts"
            raise ReportDataError(f"{path.name}: the {what} for '{label}' on '{measure}' is not {need} ({exc})") from exc


def _show(v: Rate | Mean) -> str:
    """A count or average as an error message shows it.

    Parameters
    ----------
    v : Rate or Mean
        The value.

    Returns
    -------
    str
        ``3/10`` for a rate, ``0.37 ± 0.05 (n 20)`` for an average.
    """
    return f"{v.k}/{v.n}" if isinstance(v, Rate) else f"{v.mean:g} ± {v.sd:g} (n {v.n})"


def _load_verdicts(files: list[Path], conditions: dict[str, Condition]) -> tuple[dict[str, Verdict], dict[int, str]]:
    """Read verdict files.

    Parameters
    ----------
    files : list[Path]
        ``CONDITION_VERDICTS_iter<N>.json`` files.
    conditions : dict
        Known conditions; a verdict for an unknown id is an error.

    Returns
    -------
    tuple
        (verdicts by cid, round summaries by iteration number).
    """
    verdicts: dict[str, Verdict] = {}
    summaries: dict[int, str] = {}
    for path in files:
        data = _read_json(path)
        if "summary" in data:
            summaries[int(data.get("iteration", 0))] = data["summary"]
        for cid, v in data.get("conditions", {}).items():
            if cid not in conditions:
                raise ReportDataError(f"{path.name}: verdict for unknown condition '{cid}'")
            if not isinstance(v, dict):
                raise ReportDataError(f"{path.name}: the verdict for {cid} is not an object")
            if "measure" not in v:
                raise ReportDataError(f"{path.name}: the verdict for {cid} has no key 'measure'")
            base = v.get("compared_with")
            if base is not None and (base not in conditions or base == cid):
                raise ReportDataError(f"{path.name}: {cid} is compared with unknown condition '{base}'")

            # --- per-model checks: each replaces the condition's check for
            # that model's cell, whole (its reason, note and kappa too)
            models = v.get("models", {})
            if not isinstance(models, dict) or not all(isinstance(m, dict) for m in models.values()):
                raise ReportDataError(f'{path.name}: "models" for {cid} must map each model slug to its own check object')
            by_model = {
                slug: Verdict(*_check_fields(m, f"{path.name}: {cid} on {slug}"), v["measure"], base)
                for slug, m in models.items()
            }
            # The condition's own check may be left out when models carry theirs.
            own = _check_fields(v, f"{path.name}: {cid}") if "check" in v or not by_model else (None, None, v.get("note", ""), None)
            verdicts[cid] = Verdict(*own, v["measure"], base, by_model)
    return verdicts, summaries


def _check_fields(v: dict, where: str) -> tuple[str, str | None, str, float | None]:
    """Validate one check's fields, from a condition's verdict or one model's entry in it.

    Parameters
    ----------
    v : dict
        Holds ``check`` and optionally ``reason``, ``note`` and ``kappa``.
    where : str
        Names the file, condition and model in errors.

    Returns
    -------
    tuple
        (check, reason, note, kappa), with absent optional fields as None or "".

    Raises
    ------
    ReportDataError
        On an unknown check, a reason on a check that did not fail, or a
        kappa on an edit with no check.
    """
    if v.get("check") not in CHECKS:
        raise ReportDataError(f"{where}: check must be one of {', '.join(CHECKS)}, not '{v.get('check')}'")
    # Only a failed check has a reason; a reason elsewhere would be
    # shown beside a tag that contradicts it.
    if v["check"] != "failed" and v.get("reason") is not None:
        raise ReportDataError(f"{where}: a '{v['check']}' check takes no reason (got '{v['reason']}')")
    if v["check"] == "none" and v.get("kappa") is not None:
        raise ReportDataError(f"{where}: no check, so no check scanner kappa (got {v['kappa']})")
    return v["check"], v.get("reason"), v.get("note", ""), v.get("kappa")


def load_run(inv: Path, spend_json: dict | None = None, overlay: Path | None = None) -> RunData:
    """Load a finished run into a de-blinded ``RunData``.

    Parameters
    ----------
    inv : Path
        The investigation folder.
    spend_json : dict | None
        Output of ``spend.py --json``, stored as given.
    overlay : Path | None
        A folder whose verdict and rates files are read as if they sat in the
        run (used for backfills of runs that predate the records).

    Returns
    -------
    RunData
        The run, keyed by real condition id.

    Raises
    ------
    ReportDataError
        If a rates file's scope or label is unknown, a verdict names an
        unknown condition, or a verdict's measure is absent from the rates;
        if records collide (a scope with different labels in two maps, two
        rates files for one scope, a condition rated twice on one measure
        with different counts); or if a record lacks a key it needs.
    """
    inv = Path(inv)
    folders, run_type = round_folders(inv)

    # --- conditions and the label scopes that de-blind the rates files
    conditions, scopes = _load_conditions(inv, folders)

    # --- records
    acc = _load_rates(_record_files(inv, overlay, "rates_*.json", True), scopes, _masked_ids(inv))
    acc = _load_scores(_record_files(inv, overlay, "SCORES*.json", False), acc, conditions)
    rates, measure_text, samples, measure_info = acc.rates, acc.text, acc.samples, acc.info
    verdicts, summaries = _load_verdicts(_record_files(inv, overlay, "CONDITION_VERDICTS*.json", False), conditions)
    for cid, v in verdicts.items():
        if v.measure not in rates:
            raise ReportDataError(f"verdict for {cid} names measure '{v.measure}', which no rates file defines")

    # --- a multi-model run: each (condition, model) pair rated is a cell
    conditions, verdicts, models = _expand_cells(conditions, verdicts, rates, samples)

    # --- primary measure and noise band
    counts: dict[str, int] = {}
    for v in verdicts.values():
        counts[v.measure] = counts.get(v.measure, 0) + 1
    primary = max(counts, key=lambda m: counts[m]) if counts else None
    # The noise band, per measure, since a claim scored on another measure
    # needs that measure's spread: the lead agents' own band from
    # scripts/noise_band.py (sampling noise plus drift between runs, from
    # every unmodified run). A measure no unmodified run has gets no band.
    noise_by_measure: dict[str, float] = {}
    for measure, by_cid in rates.items():
        # Each model has its own baseline, so a multi-model run's bands are
        # per model ("measure@model"): pooling models would make the band
        # the gap between models.
        groups: dict[str, list[Rate | Mean]] = {}
        info = measure_info.get(measure, MeasureInfo())
        for cid, r in by_cid.items():
            if cid in conditions and not is_edit(conditions[cid]) and r.n > (1 if info.kind == "mean" else 0):
                model = conditions[cid].model
                groups.setdefault(f"{measure}{CELL_SEP}{model}" if model else measure, []).append(r)
        for key, unmodified in groups.items():
            half = (mean_noise_half_width(unmodified, info.bounds) if info.kind == "mean"
                    else noise_half_width(unmodified))
            if half is not None:
                noise_by_measure[key] = half
    noise = noise_by_measure.get(primary) if primary else None

    # --- rounds
    rounds = [
        Round(
            index=(idx := round_index(f, i)),
            tag=f.name,
            folder=f,
            summary=summaries.get(idx),
            cids=[c for c, cond in conditions.items() if cond.iteration == idx],
        )
        for i, f in enumerate(folders)
    ]

    return RunData(
        inv=inv,
        conditions=conditions,
        rounds=rounds,
        rates=rates,
        measure_text=measure_text,
        samples=samples,
        verdicts=verdicts,
        noise=noise,
        noise_by_measure=noise_by_measure,
        primary_measure=primary,
        spend=spend_json or {},
        has_records=bool(rates or verdicts),
        models=models,
        run_type=run_type,
        measure_info=measure_info,
    )


def round_folders(inv: Path) -> tuple[list[Path], str]:
    """A run's round folders and which kind of run it is.

    Parameters
    ----------
    inv : Path
        The investigation folder.

    Returns
    -------
    tuple[list[Path], str]
        (the sorted round folders, ``"forensics"`` or ``"science-of-evals"``).
        A forensics run keeps its rounds in ``iterations/*/``; a
        science-of-evals (Orchestrator) run in top-level ``iter_NN/``.
    """
    if (inv / "iterations").is_dir():
        return sorted(p for p in (inv / "iterations").glob("*") if p.is_dir()), "forensics"
    folders = sorted(p for p in inv.glob("iter_*") if p.is_dir() and re.fullmatch(r"iter_\d+", p.name))
    return folders, ("science-of-evals" if folders else "forensics")


def _expand_cells(
    conditions: dict[str, Condition],
    verdicts: dict[str, Verdict],
    rates: dict[str, dict[str, Rate | Mean]],
    samples: dict[str, list[dict]],
) -> tuple[dict[str, Condition], dict[str, Verdict], list[str]]:
    """Split each condition rated per model into one cell per model.

    Parameters
    ----------
    conditions : dict
        The label maps' conditions.
    verdicts : dict
        Verdicts by condition id: one per condition, optionally with a check
        per model (``by_model``).
    rates, samples : dict
        As loaded; their keys are cell ids where the rates file named models.

    Returns
    -------
    tuple
        (conditions with each per-model condition replaced by its cells,
        verdicts with each copied to its condition's cells, each cell taking
        its model's own check where the lead gave one and a ``compared_with``
        pointing at the same model's cell, the model slugs in first-seen order).
        Unchanged, with no models, when nothing was rated per model.

    Raises
    ------
    ReportDataError
        If a rates file names a cell of an unknown condition, a per-model
        check names a model the condition was not rated on, or a cell has no
        check (its model has none of its own and the condition gives none).
    """
    cells = list(dict.fromkeys(c for by in rates.values() for c in by if CELL_SEP in c))
    cells += [c for c in samples if CELL_SEP in c and c not in cells]

    # --- per-model checks must name models the condition was rated on
    for cid, v in verdicts.items():
        rated = {split_cell(c)[1] for c in cells if split_cell(c)[0] == cid}
        if unknown := sorted(set(v.by_model) - rated):
            where = f"rated on {', '.join(sorted(rated))}" if rated else "not rated per model"
            raise ReportDataError(f"the verdict for {cid} has a check for {', '.join(unknown)}, but the condition was {where}")

    if not cells:
        return conditions, verdicts, []
    models = list(dict.fromkeys(split_cell(c)[1] for c in cells))
    out: dict[str, Condition] = {cid: cond for cid, cond in conditions.items() if not any(split_cell(c)[0] == cid for c in cells)}
    new_verdicts = {cid: v for cid, v in verdicts.items() if cid in out}
    for cell in cells:
        base, model = split_cell(cell)
        if base not in conditions:
            raise ReportDataError(f"a rates file rates {cell}, but no label map lists condition '{base}'")
        cond = conditions[base]
        # A cell's logs are its model's subfolder of the condition's logs. A
        # condition run on one model only may keep its logs unfoldered.
        logs = [p for p in cond.log_paths if p.parent.name == model]
        if not logs and sum(split_cell(c)[0] == base for c in cells) == 1:
            logs = list(cond.log_paths)
        out[cell] = replace(cond, cid=cell, log_paths=logs, model=model, base=base)
        if base in verdicts:
            v = verdicts[base]
            against = f"{v.compared_with}{CELL_SEP}{model}" if v.compared_with else None
            # A model with its own check takes it; the rest share the condition's.
            own = v.by_model.get(model, v)
            if own.check is None:
                raise ReportDataError(f"the verdict for {base} gives no check for model '{model}': add it to \"models\", or give the condition a check")
            new_verdicts[cell] = replace(own, compared_with=against, by_model={})
    return out, new_verdicts, models
