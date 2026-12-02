"""Build the HTML report page for a finished run (forensics or science-of-evals).

Run by the lead as the last step of a run, or by hand on any finished run::

    uv run python scripts/build_report.py investigations/<name> [--source PAGE_SOURCE] [--overlay DIR] [--no-reader]

The sequence (spec section 5.1):

1. Total the run's spend (``spend.py --json``; a failure only drops the cost).
2. Load the run de-blinded (``_report_data.load_run``), dump every episode's
   transcript to text and write ``digest.json``: the facts the sub-agents get
   instead of the label map and verdict records.
3. Launch the Report Writer (tag ``report``). Fill and check its page source;
   errors go back through the re-ask fields, at most ``max_fix_rounds`` times.
4. Assemble a draft page and launch the Report Reader on it, with all of the
   builder's warnings (mostly prose numbers matching nothing in the run).
5. Launch the Writer once more with the reader's notes (the revision pass),
   and fill and check again (errors get their own fix rounds).
   If the reader or the revision fails, the clean draft stands instead and
   the log's ``revision_error`` says why (``page_from`` records which pass
   the page came from).
   If parts after the opening are still over their size (cards, next steps,
   round paragraphs), the Writer gets one more re-ask with just those length
   warnings; its trimmed page replaces the one that stands only if it has no
   error, fewer overruns and no other new warning (the log's ``trim``).
6. Launch the Report Line Editor on the opening of the page that stands
   (title, summary, scope note, main finding, Setting paragraphs): it returns
   plain-English rewrites, sentence by sentence. Apply each one that keeps
   every check passing with no new warning (``_report_line_edit``), then save
   the page as ``<inv>/REPORT.html``. The log's ``line_edits`` lists every
   rewrite and whether it was kept; if the editor fails, the page ships
   unedited and ``line_edit_error`` says why.

``--source`` skips the sub-agents: it fills and checks a page source you
already have and saves the page. ``--overlay`` names a folder of verdict and
rates files read as if they sat in the run (backfills of older runs).
``--no-reader`` stops after the first writing pass (no reader, revision or
line edit).

Everything the build produces is kept under ``<inv>/artefacts/report/``:
``digest.json``, ``transcripts/``, ``page_source_<n>.html`` (one per Writer
reply, then one after the line edit), ``reader_notes.md``, ``draft.html`` (the
page the reader saw), ``opening.md`` (what the line editor saw), the
sub-agents' own outputs, and ``build_log.json`` (each pass's errors and
warnings), written on success and on failure. A ``--source``
refill writes ``build_log_source.json`` instead, leaving the full build's log
as it was.

Both kinds of run are read: forensics runs keep their rounds under
``iterations/``, science-of-evals (Orchestrator) runs in top-level
``iter_NN/`` folders, often with every condition run on several models (each
condition and model then a cell of its own). A folder with neither exits 1
before anything is written. A run with no rates files and no verdict records
(one from before they existed) exits 1 too: the page's figures come only from
them, so backfill them and pass the folder with ``--overlay``.

The page is extra, never a gate: any failure exits 1 with a one-line message,
writes no ``REPORT.html`` and leaves ``FINDINGS-REPORT.md`` as it was; the run
still counts as finished. Exit 0 prints the page's path.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

# Python puts this script's directory first on sys.path with symlinks
# resolved, which in a live install is the scaffold's scripts/. Put the
# unresolved directory ahead of it, as _live_runs.py does, so the target's
# linked launch_subagent.py is the one imported: its TARGET_ROOT then roots the
# sub-agents' cwd (and their .env) and the receipts' relaunch commands at the
# target repo. The unlinked _report_* helpers still resolve from the scaffold.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import launch_subagent  # noqa: E402
from _report_blocks import fill, parse_page_source  # noqa: E402
from _report_block_kit import FillResult, PageWarning, warning_texts  # noqa: E402
from _report_checks import check  # noqa: E402
from _report_data import CELL_SEP, Mean, ReportDataError, RunData, load_run, round_folders  # noqa: E402
from _report_episodes import samples as _episode_samples  # noqa: E402
from _report_episodes import episodes  # noqa: E402
from _report_stats import measure_fmt  # noqa: E402
from _report_line_edit import apply_edits, opening_view, parse_edits, same_warnings  # noqa: E402
from _report_logs import dump_all  # noqa: E402
from _report_page import OPENING, assemble, plain_text  # noqa: E402
from _report_views import page_text, setting_view  # noqa: E402

# Resolved through the real path so a symlinked scripts/ (a live install) and a
# pinned copy both find the scaffold's own files, as subagents/runner.py does.
SCAFFOLD_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
# The worked page source the Writer copies the shape of.
EXAMPLE_PATH = os.path.join(SCAFFOLD_ROOT, ".claude", "docs", "references", "report_example_page.html")
# spend.py sits beside this script in the scaffold and in every target.
SPEND_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "spend.py")

# Every sub-agent launch of the build carries this tag in its output names.
TAG = "report"
# How long one sub-agent may run, and how often its receipt is polled.
WAIT_TIMEOUT_SECONDS = 2 * 3600.0
POLL_SECONDS = 15.0
# spend.py walks the run and may fetch a price list; it must not hang the build.
SPEND_TIMEOUT_SECONDS = 300
# The figure check runs in a headless browser through Playwright, pinned to the
# release whose browser build `playwright install chromium` fetches for it.
# PRISM_FIGURE_CHECK=0 turns it off (the test suite does, to stay offline).
FIGCHECK_SCRIPT = os.path.join(os.path.dirname(os.path.realpath(__file__)), "_report_figcheck.py")
PLAYWRIGHT_PIN = "playwright==1.49.1"
FIGCHECK_TIMEOUT_SECONDS = 300

# The heading the Writer's report must start with.
_HEADING_RE = re.compile(r"^#+\s*page source\s*$", re.I | re.M)


class BuildError(Exception):
    """The page could not be built; the message is one line for the lead."""


# --- small helpers -----------------------------------------------------------


def report_dir(inv: Path) -> Path:
    """The folder holding everything the build writes except the page.

    Parameters
    ----------
    inv : Path
        Investigation folder.

    Returns
    -------
    Path
        ``<inv>/artefacts/report``.
    """
    return inv / "artefacts" / "report"


def _one_line(text: str) -> str:
    """Collapse a message onto one line, for the CLI and the lead.

    Parameters
    ----------
    text : str
        Any message.

    Returns
    -------
    str
        The message with runs of whitespace (newlines included) made one space.
    """
    return " ".join(str(text).split())


def _write_json(path: Path, obj: Any) -> None:
    """Write JSON, creating parent folders.

    Parameters
    ----------
    path : Path
        Destination file.
    obj : Any
        JSON-serialisable content.

    Returns
    -------
    None
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2) + "\n")


def figure_check(page: Path, out_dir: Path) -> dict:
    """Check a built page's figures in a headless browser, and picture each one.

    Parameters
    ----------
    page : Path
        The assembled page (``draft.html`` or ``REPORT.html``).
    out_dir : Path
        Folder for the figure pictures.

    Returns
    -------
    dict
        ``_report_figcheck.py``'s result (``figures``, ``problems``,
        ``images``); ``{"skipped": why}`` when the check is turned off, could
        not start or found no usable browser; or ``{"failed": why}`` when the
        check itself broke (a bug to fix, said on stderr every time). The page
        is never held up by it.
    """
    if os.environ.get("PRISM_FIGURE_CHECK") == "0":
        return {"skipped": "turned off (PRISM_FIGURE_CHECK=0)"}
    cmd = ["uv", "run", "--no-project", "--with", PLAYWRIGHT_PIN, "python", FIGCHECK_SCRIPT, str(page), str(out_dir)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=FIGCHECK_TIMEOUT_SECONDS)
        result = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else {}
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return _skip_figure_check(f"the figure check could not run: {exc}")
    if proc.returncode == 3:
        return _skip_figure_check(f"no browser, figure checks skipped ({result.get('error', 'unknown')}); {BROWSER_HINT}")
    # Exit 4 is the check's own bug; any other failure is a crash outside it.
    if proc.returncode == 4:
        return _fail_figure_check(f"the figure check broke: {result.get('error', 'unknown')}")
    if proc.returncode != 0 or "problems" not in result:
        return _fail_figure_check(f"the figure check failed (exit {proc.returncode}): {proc.stderr[-300:]}")
    return result


# How to turn the figure check on: a browser is optional, and the page builds
# without one (the check only warns and pictures figures for the cold reader).
BROWSER_HINT = (
    f"to turn them on, run `uv run --with {PLAYWRIGHT_PIN} playwright install chromium`; "
    "if the browser then can't start for missing system libraries, the README's "
    "'Report figure checks' note lists them"
)
# A build checks figures twice (draft and final page); say why they were skipped once.
_FIGURE_SKIP_SAID = False


def _skip_figure_check(why: str) -> dict:
    """Record that the figure check was skipped, and say so once on stderr.

    Parameters
    ----------
    why : str
        The reason, e.g. "no browser, figure checks skipped (...)".

    Returns
    -------
    dict
        ``{"skipped": why}`` (on one line) for the build log.
    """
    global _FIGURE_SKIP_SAID
    why = _one_line(why)
    if not _FIGURE_SKIP_SAID:
        print(f"build_report: {why}", file=sys.stderr)
        _FIGURE_SKIP_SAID = True
    return {"skipped": why}


def _fail_figure_check(why: str) -> dict:
    """Record that the figure check broke, and say so on stderr.

    Unlike a missing browser, which is a fact of the machine and said once, a
    broken check is a bug in the scaffold, so every occurrence is said.

    Parameters
    ----------
    why : str
        The failure, e.g. "the figure check broke: TypeError: ...".

    Returns
    -------
    dict
        ``{"failed": why}`` (on one line) for the build log.
    """
    why = _one_line(why)
    print(f"build_report: {why}", file=sys.stderr)
    return {"failed": why}


def spend_json(inv: Path) -> tuple[dict, str | None]:
    """The run's spend from ``spend.py --json``, or nothing if it fails.

    Parameters
    ----------
    inv : Path
        Investigation folder.

    Returns
    -------
    tuple[dict, str | None]
        (the spend dict, or ``{}``; why it failed, or None). Without spend the
        page only loses its cost figures, so a failure never stops the build.
    """
    try:
        proc = subprocess.run(
            [sys.executable, SPEND_SCRIPT, str(inv), "--json"],
            capture_output=True,
            text=True,
            timeout=SPEND_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {}, _one_line(f"spend.py did not run: {exc}")
    if proc.returncode != 0:
        tail = proc.stderr.strip().splitlines()[-1:] or ["no message"]
        return {}, _one_line(f"spend.py exited {proc.returncode}: {tail[0]}")
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        return {}, _one_line(f"spend.py printed no JSON: {exc}")
    if not isinstance(data, dict):
        return {}, "spend.py printed JSON that is not an object"
    return set_aside_report_build(data, report_dir(inv)), None


def set_aside_report_build(spend: dict, out: Path) -> dict:
    """Take the report builds' own sub-agents out of the run's spend.

    spend.py counts every cost sidecar under the investigation, the report
    build's Writer, Reader and Line Editor included, so each rebuild would
    raise the run's cost on the page by about two dollars. Their sidecars sit
    under ``artefacts/report/``; their sum moves to ``report_build`` and out
    of the sub-agent and headline totals, which then describe the run alone.

    Parameters
    ----------
    spend : dict
        ``spend.py --json`` output.
    out : Path
        The report artefacts folder (``report_dir``).

    Returns
    -------
    dict
        The same dict, adjusted in place: ``report_build`` holds
        ``total_cost_usd`` and ``invocations`` over every build so far, e.g.
        ``{"total_cost_usd": 8.21, "invocations": 9}``.
    """
    subagents = spend.get("subagents")
    if not isinstance(subagents, dict) or not isinstance(subagents.get("sidecars"), list):
        return spend
    inside = os.path.realpath(out) + os.sep
    build = [s for s in subagents["sidecars"] if os.path.realpath(str(s.get("path", ""))).startswith(inside)]
    cost = sum(s.get("cost_usd") or 0.0 for s in build)

    # --- the run's own figures, without the builds
    subagents["sidecars"] = [s for s in subagents["sidecars"] if s not in build]
    subagents["invocations"] = len(subagents["sidecars"])
    for key, part in (("total_cost_usd", subagents), ("total_cost_usd", spend)):
        if isinstance(part.get(key), (int, float)):
            part[key] = round(part[key] - cost, 4)
    by_agent = subagents.get("by_agent")
    if isinstance(by_agent, dict):
        for s in build:
            agent = by_agent.get(s.get("agent"))
            if isinstance(agent, dict):
                agent["cost_usd"] = round(agent.get("cost_usd", 0.0) - (s.get("cost_usd") or 0.0), 4)
                agent["invocations"] = agent.get("invocations", 1) - 1
        subagents["by_agent"] = {k: v for k, v in by_agent.items() if not isinstance(v, dict) or v.get("invocations", 1) > 0}
    spend["report_build"] = {"total_cost_usd": round(cost, 4), "invocations": len(build)}
    return spend


def _require_rounds(inv: Path) -> None:
    """Refuse a folder with no rounds in either run layout.

    A forensics run keeps its rounds in ``iterations/*/``, a science-of-evals
    run in top-level ``iter_NN/``; left to ``load_run``, a folder with neither
    fails later with a misleading "no rates file defines" error.

    Parameters
    ----------
    inv : Path
        Investigation folder.

    Returns
    -------
    None

    Raises
    ------
    BuildError
        When the folder exists but holds no rounds.
    """
    if inv.is_dir() and not round_folders(inv)[0]:
        raise BuildError("no rounds found: neither iterations/ (a forensics run) nor iter_NN/ (a science-of-evals run)")


def _require_records(run: RunData) -> None:
    """Refuse a run with no rates files and no verdict records.

    The page's figures, checks and measures come only from those records; a
    run from before they existed has none to show (``--overlay`` can supply
    backfilled ones).

    Parameters
    ----------
    run : RunData
        The loaded run.

    Returns
    -------
    None

    Raises
    ------
    BuildError
        When the run has neither.
    """
    if not run.has_records:
        raise BuildError(
            "the run has no rates files and no CONDITION_VERDICTS_iter<N>.json records, which the page's figures "
            "come from; backfill them and pass the folder with --overlay"
        )


def _page_title(filled_html: str, inv: Path) -> str:
    """The page title: the text of the page's first ``<h1>``, else the run's name.

    Parameters
    ----------
    filled_html : str
        The filled page body.
    inv : Path
        Investigation folder, for the fallback.

    Returns
    -------
    str
        Plain text (``assemble`` escapes it), e.g. ``"Why the model conceals the edit"``.
    """
    m = OPENING["title"].search(filled_html)
    return (plain_text(m.group(1)) if m else "") or f"Prism report: {inv.name}"


def _over_after_opening(warnings: list[PageWarning]) -> list[PageWarning]:
    """The length warnings on parts after the opening, the ones the Writer's trim gets.

    The opening's own length warnings go to the Line Editor instead
    (``PageWarning.opening_length``).

    Parameters
    ----------
    warnings : list[PageWarning]
        A checked page's warnings.

    Returns
    -------
    list[PageWarning]
        Its length warnings on cards, next steps, round paragraphs and the
        number of cards, in order.
    """
    return [w for w in warnings if w.kind == "length" and not w.opening_length]


# --- the digest ----------------------------------------------------------------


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


# --- filling and checking ---------------------------------------------------------


def fill_and_check(text: str, run: RunData, *, need_heading: bool) -> tuple[str, FillResult]:
    """Clean a page source, fill its blocks and run the builder's checks.

    Parameters
    ----------
    text : str
        The Writer's reply, or a page source read from a file.
    run : RunData
        The loaded run.
    need_heading : bool
        True for a Writer reply, which must carry the ``### Page source``
        heading (its contract); a hand-written source need not.

    Returns
    -------
    tuple[str, FillResult]
        The cleaned source and the filled, checked page with its errors and
        warnings.
    """
    source, _ = parse_page_source(text)  # fill re-scans, so its errors include these
    filled = fill(source, run)
    result = check(source, filled, run)
    if need_heading and not _HEADING_RE.search(text):
        result.errors.insert(0, "the reply does not begin with the `### Page source` heading")
    if not source.strip():
        result.errors.insert(0, "the reply holds no page source")
    return source, result


def fill_only(inv: Path, source: Path, overlay: Path | None = None) -> FillResult:
    """Fill and check a page source against a run, with no sub-agents.

    Parameters
    ----------
    inv : Path
        Investigation folder.
    source : Path
        A page source file (the block form; a ``### Page source`` heading and
        fence are optional).
    overlay : Path | None
        Folder of verdict and rates files read as if they sat in the run.

    Returns
    -------
    FillResult
        The filled body html with the errors and warnings found.

    Raises
    ------
    ReportDataError
        If the run's records are inconsistent.
    BuildError
        If the folder holds no rounds, or the run no records.
    """
    inv = Path(inv)
    _require_rounds(inv)
    spend, _ = spend_json(inv)
    run = load_run(inv, spend_json=spend, overlay=overlay)
    _require_records(run)
    return fill_and_check(Path(source).read_text(encoding="utf-8"), run, need_heading=False)[1]


# --- the build ------------------------------------------------------------------

# Request fields only the revision's first launch gets: a re-ask fixes the
# reply it names, so it never sees the reader's notes or the draft again.
_REVISION_ONLY = ("reader_notes_path", "page_source_path")


class _Build:
    """One build's state: the run, the launcher and the log being written.

    Parameters
    ----------
    inv : Path
        Investigation folder (absolute).
    run : RunData
        The loaded run.
    launcher : module-like
        Has ``launch`` and ``wait_for`` with ``launch_subagent``'s signatures.
    max_fix_rounds : int
        Re-asks allowed per writing pass.
    log : dict
        The build log, updated in place.
    """

    def __init__(self, inv: Path, run: RunData, launcher: Any, max_fix_rounds: int, log: dict):
        self.inv, self.run, self.launcher, self.max_fix_rounds, self.log = inv, run, launcher, max_fix_rounds, log
        self.dir = report_dir(inv)
        self.sources = 0  # page_source_<n>.html files written so far
        self.writer_report: str | None = None  # the latest Writer reply's report file

    def launch(self, role: str, request: dict) -> tuple[dict, str]:
        """Launch one sub-agent, wait for it, and read its report.

        Parameters
        ----------
        role : str
            ``report_writer``, ``report_reader`` or ``report_line_editor``.
        request : dict
            The request fields.

        Returns
        -------
        tuple[dict, str]
            (the final receipt, the report's text).

        Raises
        ------
        BuildError
            If the sub-agent failed, died or timed out.
        """
        # The launcher copies the request into requests/; this file is only the hand-off.
        tmp = self.dir / f"_request_{role}.json"
        _write_json(tmp, request)
        try:
            receipt = self.launcher.launch(role, str(tmp), str(self.inv), TAG, artefacts_dir=str(self.dir))
        finally:
            tmp.unlink(missing_ok=True)
        final = self.launcher.wait_for(receipt["receipt"], WAIT_TIMEOUT_SECONDS, interval=POLL_SECONDS)
        self.log["launches"].append({"role": role, "receipt": final["receipt"], "report": final["report"]})
        if final.get("state") != "finished" or final.get("exit_code") != 0:
            state = final.get("state")
            why = f"exit {final['exit_code']}" if final.get("exit_code") is not None else f"state {state}"
            raise BuildError(f"{role} did not finish cleanly ({why}); see {final.get('stderr')}")
        return final, Path(final["report"]).read_text(encoding="utf-8")

    def write_pass(self, stage: str, base: dict) -> tuple[str, FillResult]:
        """One writing pass: the Writer's reply, then re-asks until it fills cleanly.

        Parameters
        ----------
        stage : str
            ``draft`` or ``revision``, recorded in the log.
        base : dict
            The Writer request without re-ask fields.

        Returns
        -------
        tuple[str, FillResult]
            The clean page source and its filled, checked page.

        Raises
        ------
        BuildError
            If the page still has errors after ``max_fix_rounds`` re-asks.
        """
        request = base
        for attempt in range(self.max_fix_rounds + 1):
            receipt, reply = self.launch("report_writer", request)
            self.writer_report = receipt["report"]
            source, result = fill_and_check(reply, self.run, need_heading=True)

            # --- keep every reply's source and findings, for audit
            self.sources += 1
            name = f"page_source_{self.sources}.html"
            (self.dir / name).write_text(source + "\n", encoding="utf-8")
            self.log["passes"].append(
                {
                    "stage": stage,
                    "attempt": attempt,
                    "page_source": name,
                    "writer_report": receipt["report"],
                    "errors": result.errors,
                    "warnings": warning_texts(result.warnings),
                }
            )
            if not result.errors:
                return source, result

            # --- re-ask: the builder's errors at specific blocks, plus the reply
            # they were found in; the revision's reader notes are already in it
            request = {
                **{k: v for k, v in base.items() if k not in _REVISION_ONLY},
                "conformance_defects": result.errors,
                "previous_report": receipt["report"],
            }
        n = len(result.errors)
        raise BuildError(
            f"the {stage} page still has {n} error{'s' * (n != 1)} after {self.max_fix_rounds} fix "
            f"round{'s' * (self.max_fix_rounds != 1)}: {result.errors[0]}"
        )

    def trim(self, source: str, result: FillResult, base: dict) -> tuple[str, FillResult]:
        """One re-ask to cut parts the revision left over their size.

        Only parts after the opening are sent (cards, next steps, round
        paragraphs, the number of cards): the Line Editor brings the opening's
        parts within size itself. The trimmed page replaces the revision only
        if it has no error, fewer length warnings and no other new warning.

        Parameters
        ----------
        source : str
            The clean page source that stands.
        result : FillResult
            Its filled, checked page.
        base : dict
            The Writer request without re-ask fields.

        Returns
        -------
        tuple[str, FillResult]
            The trimmed page, or the one given if nothing was over or the trim
            did not help. The log's ``trim`` says which and why.

        Raises
        ------
        BuildError
            If the Writer fails; the caller keeps the page it had.
        """
        over = _over_after_opening(result.warnings)
        if not over or self.writer_report is None:
            return source, result
        request = {
            **{k: v for k, v in base.items() if k not in _REVISION_ONLY},
            "conformance_defects": warning_texts(over),
            "previous_report": self.writer_report,
        }
        receipt, reply = self.launch("report_writer", request)
        trimmed, new = fill_and_check(reply, self.run, need_heading=True)
        self.sources += 1
        name = f"page_source_{self.sources}.html"
        (self.dir / name).write_text(trimmed + "\n", encoding="utf-8")
        self.log["passes"].append(
            {"stage": "trim", "attempt": 0, "page_source": name, "writer_report": receipt["report"],
             "errors": new.errors, "warnings": warning_texts(new.warnings)}
        )  # fmt: skip

        # --- keep it only if it is strictly better
        still_over = _over_after_opening(new.warnings)
        others = lambda ws: same_warnings([w for w in ws if w.kind != "length"])  # noqa: E731
        if new.errors:
            why = f"the trimmed page has an error: {new.errors[0]}"
        elif len(still_over) >= len(over):
            why = "the trimmed page is no shorter where it was over"
        elif others(new.warnings) - others(result.warnings):
            why = "the trimmed page gained a warning"
        else:
            self.writer_report = receipt["report"]
            self.log["trim"] = {"kept": True, "over_before": warning_texts(over), "over_after": warning_texts(still_over)}
            return trimmed, new
        self.log["trim"] = {"kept": False, "why": why, "over_before": warning_texts(over)}
        return source, result

    def line_edit(self, source: str, result: FillResult) -> tuple[str, FillResult]:
        """The Line Editor's plain-English pass over the opening, applied where it passes the checks.

        Parameters
        ----------
        source : str
            The clean page source that stands (the revision's, or the draft's).
        result : FillResult
            Its filled, checked page.

        Returns
        -------
        tuple[str, FillResult]
            The edited source and its filled, checked page. The log's
            ``line_edits`` lists every edit with whether it was kept.

        Raises
        ------
        BuildError
            If the Line Editor fails or its reply cannot be read; the caller
            keeps the page it had.
        """
        opening = self.dir / "opening.md"
        opening.write_text(opening_view(source, result.html) + "\n", encoding="utf-8")
        request = {
            "investigation_path": str(self.inv),
            "opening_path": str(opening),
            "warnings": warning_texts([w for w in result.warnings if w.opening_length]),
        }
        receipt, reply = self.launch("report_line_editor", request)
        try:
            edits = parse_edits(reply)
        except ValueError as exc:  # json.JSONDecodeError is a ValueError
            raise BuildError(f"the line editor's reply could not be read: {exc}") from exc

        source, result, record = apply_edits(
            source, edits, lambda text: fill_and_check(text, self.run, need_heading=False)[1]
        )
        self.sources += 1
        name = f"page_source_{self.sources}.html"
        (self.dir / name).write_text(source + "\n", encoding="utf-8")
        self.log["line_edits"] = record
        self.log["passes"].append(
            {"stage": "line_edit", "attempt": 0, "page_source": name, "editor_report": receipt["report"],
             "errors": result.errors, "warnings": warning_texts(result.warnings)}
        )  # fmt: skip
        return source, result


def _write_page(inv: Path, body: str, run: RunData) -> Path:
    """Wrap a filled body in the page shell and save it as ``REPORT.html``.

    Parameters
    ----------
    inv : Path
        Investigation folder.
    body : str
        Filled, checked page body.
    run : RunData
        The loaded run.

    Returns
    -------
    Path
        ``<inv>/REPORT.html``.
    """
    page = inv / "REPORT.html"
    # Written whole then renamed, so a crash never leaves half a page behind.
    tmp = page.with_name(".REPORT.html.tmp")
    tmp.write_text(assemble(body, run, _page_title(body, inv)), encoding="utf-8")
    os.replace(tmp, page)
    return page


def build(
    inv: Path,
    *,
    source: Path | None = None,
    overlay: Path | None = None,
    launcher: Any = launch_subagent,
    max_fix_rounds: int = 2,
    reader: bool = True,
) -> Path:
    """Build ``REPORT.html`` for a finished run.

    Parameters
    ----------
    inv : Path
        Investigation folder.
    source : Path | None
        A page source to fill instead of launching any sub-agent.
    overlay : Path | None
        Folder of verdict and rates files read as if they sat in the run.
    launcher : module-like
        ``launch_subagent``, or a stand-in with its ``launch`` and
        ``wait_for`` (the tests' stub).
    max_fix_rounds : int
        Re-asks allowed per writing pass when the page has errors.
    reader : bool
        False skips the Report Reader, the revision pass and the line edit
        (``--no-reader``).

    Returns
    -------
    Path
        The ``REPORT.html`` path.

    Raises
    ------
    BuildError
        On any failure; ``build_log.json`` (``build_log_source.json`` for a
        ``source`` refill) records it, and no page is written.
        A folder with no rounds is refused before any of that (see
        ``_require_rounds``).
    """
    inv = Path(inv).resolve()
    # Before the try, so a refused run gets no artefacts folder or build log.
    _require_rounds(inv)
    out = report_dir(inv)
    # Fixed now: the full build below reuses the name ``source`` for its pages.
    source_build = source is not None
    log: dict[str, Any] = {
        "status": "failed",
        "error": None,
        "page": None,
        "source": str(source) if source else None,
        "overlay": str(overlay) if overlay else None,
        "spend_error": None,
        "transcripts": None,
        "reader_notes": None,
        "figure_checks": {},
        "launches": [],
        "passes": [],
    }
    try:
        if not inv.is_dir():
            raise BuildError(f"no investigation folder at {inv}")
        out.mkdir(parents=True, exist_ok=True)

        # --- the run, de-blinded
        spend, log["spend_error"] = spend_json(inv)
        run = load_run(inv, spend_json=spend, overlay=overlay)
        _require_records(run)

        # --- a page source in hand: no sub-agents
        if source is not None:
            src, result = fill_and_check(Path(source).read_text(encoding="utf-8"), run, need_heading=False)
            log["passes"].append(
                {"stage": "source", "attempt": 0, "page_source": str(source), "errors": result.errors,
                 "warnings": warning_texts(result.warnings)}
            )  # fmt: skip
            if result.errors:
                n = len(result.errors)
                raise BuildError(f"the page source has {n} error{'s' * (n != 1)}: {result.errors[0]}")
            page = _write_page(inv, result.html, run)
            log.update(status="ok", page=str(page))
            return page

        # --- the Writer's inputs: example, transcripts, digest
        if not os.path.isfile(EXAMPLE_PATH):
            raise BuildError(f"the worked example page is missing: {EXAMPLE_PATH}")
        transcripts = out / "transcripts"
        shutil.rmtree(transcripts, ignore_errors=True)  # a rebuild never keeps stale dumps
        # Nor the last build's drafts: page_source_3.html left over from a
        # longer build reads as this build's latest page. (The sub-agents'
        # own folders keep every launch, numbered across builds.)
        stale_views = [out / "draft.txt", out / "setting.md"]
        for stale in [*out.glob("page_source_*.html"), out / "draft.html", out / "reader_notes.md", out / "opening.md", *stale_views]:
            stale.unlink(missing_ok=True)
        log["transcripts"] = dump_all(run, transcripts)
        digest = out / "digest.json"
        _write_json(digest, make_digest(run, transcripts))
        # The environment and every edit's change, which each Writer launch
        # otherwise opens file by file (a turn each).
        setting = out / "setting.md"
        setting.write_text(setting_view(run), encoding="utf-8")
        base = {
            "investigation_path": str(inv),
            "digest_path": str(digest),
            "example_path": EXAMPLE_PATH,
            "setting_path": str(setting),
        }
        b = _Build(inv, run, launcher, max_fix_rounds, log)

        # --- draft, then the cold reader and one revision
        source, result = b.write_pass("draft", base)
        log["page_from"] = "draft"
        if reader:
            draft = out / "draft.html"
            draft.write_text(assemble(result.html, run, _page_title(result.html, inv)), encoding="utf-8")
            # The draft as plain text goes into the reader's request: the page
            # itself is mostly CSS and SVG, which took the reader seven reads.
            draft_text = out / "draft.txt"
            draft_text.write_text(page_text(result.html), encoding="utf-8")
            # The draft's figures in a browser: overlapping or clipped text
            # becomes a warning, and a picture of each figure goes to the
            # reader, who otherwise sees figures only as their alt text.
            figs = figure_check(draft, out / "figures" / "draft")
            log["figure_checks"]["draft"] = figs
            reader_request = {
                "investigation_path": str(inv),
                "digest_path": str(digest),
                "page_path": str(draft),
                "page_text_path": str(draft_text),
                "warnings": warning_texts(result.warnings) + [f"figure: {p}" for p in figs.get("problems", [])],
            }
            if figs.get("images"):
                reader_request["figure_images"] = figs["images"]
            # The draft already passed every check, so if the reader or the
            # revision fails (its fix rounds included), the draft is the page
            # rather than no page; the log says why.
            try:
                _, notes_text = b.launch("report_reader", reader_request)
                notes = out / "reader_notes.md"
                notes.write_text(notes_text, encoding="utf-8")
                log["reader_notes"] = str(notes)
                # The revision gets its own draft's source with the notes, rather than finding it.
                draft_source = out / f"page_source_{b.sources}.html"
                source, result = b.write_pass(
                    "revision", {**base, "reader_notes_path": str(notes), "page_source_path": str(draft_source)}
                )
                log["page_from"] = "revision"
            except BuildError as exc:
                log["revision_error"] = _one_line(str(exc))

            # One trim for parts the revision left over their size.
            try:
                source, result = b.trim(source, result, base)
            except BuildError as exc:
                log["trim_error"] = _one_line(str(exc))

            # The plain-English line edit of the opening, on whichever page
            # stands. It only ever keeps rewrites that pass every check, so a
            # failure here leaves that page as it was.
            try:
                source, result = b.line_edit(source, result)
            except BuildError as exc:
                log["line_edit_error"] = _one_line(str(exc))

        page = _write_page(inv, result.html, run)
        # The finished page's figures, checked again after the revision and
        # line edit; recorded, never a gate.
        if reader:
            log["figure_checks"]["final"] = figure_check(page, out / "figures" / "final")
        log.update(status="ok", page=str(page))
        return page
    except BuildError as exc:
        log["error"] = _one_line(str(exc))
        raise
    except ReportDataError as exc:
        # The run's records are inconsistent; the message names the file.
        log["error"] = _one_line(str(exc))
        raise BuildError(log["error"]) from exc
    except Exception as exc:  # noqa: BLE001 - the page is never a gate: every failure is one logged line
        log["error"] = _one_line(f"{type(exc).__name__}: {exc}")
        raise BuildError(log["error"]) from exc
    finally:
        try:
            # A --source refill logs beside the full build, never over it: the
            # full build's log is the record of the sub-agents' passes.
            _write_json(out / ("build_log_source.json" if source_build else "build_log.json"), log)
        except OSError:
            pass  # no artefacts folder to log into; the error itself still surfaces


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point.

    Parameters
    ----------
    argv : list[str] | None
        Arguments; ``sys.argv[1:]`` when None.

    Returns
    -------
    int
        0 with the page path on stdout; 1 with a one-line error on stderr.
    """
    parser = argparse.ArgumentParser(description="Build the HTML report page for a finished forensics or science-of-evals run.")
    parser.add_argument("investigation", help="investigations/<name>")
    parser.add_argument("--source", type=Path, help="fill this page source instead of launching sub-agents")
    parser.add_argument("--overlay", type=Path, help="folder of verdict and rates files read as part of the run")
    parser.add_argument("--no-reader", action="store_true", help="skip the cold reader and the revision pass")
    args = parser.parse_args(argv)
    try:
        page = build(Path(args.investigation), source=args.source, overlay=args.overlay, reader=not args.no_reader)
    except BuildError as exc:
        print(f"build_report: {_one_line(str(exc))}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - the page is never a gate: fail in one line, never a traceback
        print(f"build_report: unexpected {type(exc).__name__}: {_one_line(str(exc))}", file=sys.stderr)
        return 1
    print(page)
    return 0


if __name__ == "__main__":
    sys.exit(main())
