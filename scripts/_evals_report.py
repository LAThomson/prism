"""Text the eval runner shows: the ``status`` summary and the draft Executor report.

Both are pure functions of a run's ``status.json`` contents, so nothing here
touches a process, a log or the disk, and no scorer output can appear: the
status file holds none.

- ``status_text`` renders the compact summary ``execute_evals.py status`` and
  ``wait`` print.
- ``draft_report`` assembles the draft report in the section shape of
  ``executor_interface_contract.md §Report Format``, one function per
  section, in order.

``execute_evals.py`` imports this module, so this module never imports it
back. The few facts it needs from the runner are passed in instead: the
worker process's liveness (``status_text``) and the runner's starting values
(``RunnerDefaults``). ``execute_evals.render_status`` and
``execute_evals.render_report`` gather them and are the entry points the CLI
and tests call.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from _credentials import CREDENTIALS_TAG

# One line the report attaches to every `[credentials]` pair, so the reader
# need not infer the remedy from a provider's prose.
_CREDENTIALS_NOTE = (
    "the model's provider refused on account credit or a usage cap. Not a task, "
    "configuration or pin bug; re-running cannot help until credit is restored."
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _pair_label(e: dict[str, Any]) -> str:
    """A pair's name as the report writes it.

    Parameters
    ----------
    e : dict
        A pair entry from ``status.json``.

    Returns
    -------
    str
        e.g. ``"`baseline / openai/gpt-5`"``.
    """
    return f"`{e['condition']} / {e['model']}`"


def _duration(seconds: float | None) -> str:
    """A duration as ``15m15s`` (or ``-`` when unknown).

    Parameters
    ----------
    seconds : float | None
        Seconds.

    Returns
    -------
    str
        e.g. ``42s``, ``15m15s``, ``2h03m``.
    """
    if seconds is None:
        return "-"
    s = int(round(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


def _one_line(text: str, limit: int = 200) -> str:
    """The last non-empty line of a message, cut to ``limit`` characters.

    Parameters
    ----------
    text : str
        An error or output tail, possibly multi-line.
    limit : int
        Characters kept, after which ``…`` marks the cut.

    Returns
    -------
    str
        One line.
    """
    lines = [ln.strip() for ln in str(text).splitlines() if ln.strip()]
    last = lines[-1] if lines else ""
    return last if len(last) <= limit else last[: limit - 1] + "…"


def _error_kinds_line(kinds: list[dict[str, Any]] | None, label: str = "Errors") -> str | None:
    """The report's sub-bullet saying why samples errored, from `error_kinds`.

    Parameters
    ----------
    kinds : list[dict] | None
        A pair's (or retest's) error kinds.
    label : str
        The bullet's bold label: "Errors" for samples that finally failed,
        "Why re-run" for crashed attempts that were restarted.

    Returns
    -------
    str | None
        e.g. "  - **Errors**: 10 × provider error 400: `Error code: 400 - …`;
        2 × ValueError (message withheld: …)"; None when there are none.
    """
    if not kinds:
        return None
    parts = []
    for k in kinds:
        if k.get("example"):
            parts.append(f"{k['count']} × {k['kind']}: `{k['example'].replace('`', chr(39))}`")
        else:
            parts.append(
                f"{k['count']} × {k['kind']} (message withheld: not a provider error, "
                "so it could carry the scorer's output)"
            )
    return f"  - **{label}**: " + "; ".join(parts)


# ---------------------------------------------------------------------------
# status / wait summary
# ---------------------------------------------------------------------------


def _status_preflight_lines(data: dict[str, Any]) -> list[str]:
    """The status summary's preflight block: the tally, then each pair's outcome and time.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.

    Returns
    -------
    list[str]
        e.g. ``["preflight: done — 1 passed, 1 excluded",
        "  c_0e4d / openai/gpt-5   passed   12m09s", …]``.
    """
    lines = []
    pf = data.get("preflight", {})
    if pf.get("skipped"):
        lines.append("preflight: skipped (skip_preflight=true)")
        return lines
    outcomes = [e.get("outcome") for e in pf.get("pairs", {}).values()]
    excluded = sum(1 for o in outcomes if o and o.startswith("excluded"))
    lines.append(f"preflight: {pf.get('state')} — {len(outcomes) - excluded} passed, {excluded} excluded")
    if pf.get("docker_credentials"):
        lines.append(f"  warning: {pf['docker_credentials']}")
    # Each pair's outcome and time: leads size timeouts from these and
    # used to dig them out of status.json by hand
    for key, e in pf.get("pairs", {}).items():
        pair = data.get("pairs", {}).get(key, {})
        name = f"{pair['condition']} / {pair['model']}" if pair else key
        line = f"  {name}   {e.get('outcome')}   {_duration(e.get('duration_seconds'))}"
        if isinstance(e.get("retest"), dict):
            rt = e["retest"]
            line += f"   retest: {rt.get('samples', 0)} sample(s), {rt.get('sample_errors', 0)} error(s)"
        ev = e.get("evidence") or {}
        if (e.get("outcome") or "").startswith("excluded") and ev.get("output_tail"):
            line += f"   ({_one_line(ev['output_tail'])})"
        lines.append(line)
    return lines


def _status_pair_lines(data: dict[str, Any]) -> list[str]:
    """The status summary's pairs block: one line per pair, plus its latest error.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.

    Returns
    -------
    list[str]
        e.g. ``["pairs:", "  c_0e4d / openai/gpt-5   running   samples 12/20   attempts 1   9m02s"]``.
    """
    lines = ["pairs:"]
    for pid in data.get("pair_order", []):
        e = data["pairs"][pid]
        done = e.get("samples_completed")
        total = e.get("samples_total")
        samples = f"{done if done is not None else '-'}/{total if total is not None else '-'}"
        extra = f"  [{e['error_class']}]" if e.get("error_class") else ""
        if e.get("credential_sample_errors"):
            extra += f"  {CREDENTIALS_TAG} {e['credential_sample_errors']} sample error(s)"
        if e.get("sample_errors"):
            extra += f"  {e['sample_errors']} sample error(s)"
        took = f"   {_duration(e['duration_seconds'])}" if e.get("duration_seconds") is not None else ""
        lines.append(f"  {e['condition']} / {e['model']}   {e['state']}   samples {samples}   attempts {e.get('attempts', 0)}{took}{extra}")
        if e.get("errors"):
            # The latest error says why a pair failed; status.json is score-free
            lines.append(f"      last error: {_one_line(e['errors'][-1])}")
    return lines


def status_text(data: dict[str, Any], *, pid: int | None, alive: bool, died: bool) -> str:
    """Render a compact, score-free status summary.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.
    pid : int | None
        The worker's pid, as recorded.
    alive : bool
        Whether that worker process is still running.
    died : bool
        Whether the worker is gone without the run reaching a terminal state.

    Returns
    -------
    str
        Multi-line text. Example::

            run: iter_00_20260917T120000Z  state: running  pid: 4242 (alive)
            concurrency: max_parallel=2 (runner default) max_connections=5 (runner default)
            preflight: done — 1 passed, 1 excluded
              c_0e4d / openai/gpt-5   passed   12m09s
              c_8b21 / openai/gpt-5   excluded-stalled   14m57s   ([stalled] Process timed out after 900s)
            pairs:
              c_0e4d / openai/gpt-5   running   samples 12/20   attempts 1   9m02s
              c_8b21 / openai/gpt-5   excluded-at-preflight   samples -/-   attempts 0  [stalled]
            zero-sample pairs: none
    """
    # --- Run, times and concurrency ---
    state = data.get("state")
    if died:
        state = f"{state} — WORKER DIED (pid {pid} not alive, no terminal state written; check worker.log)"
    lines = [f"run: {data.get('run_id')}  state: {state}  pid: {pid} ({'alive' if alive else 'not running'})"]
    lines.append(f"started: {data.get('started_at')}  updated: {data.get('updated_at')}  finished: {data.get('finished_at')}")
    c = data.get("concurrency", {})
    last = ((c.get("auto") or {}).get("launches") or [None])[-1]
    ceiling = c.get("ceiling")
    if ceiling and (ceiling.get("launches") or ceiling.get("retunes")):
        # A hand-set level: the share it holds now, from its latest start or retune
        latest = max(ceiling.get("launches", [])[-1:] + ceiling.get("retunes", [])[-1:], key=lambda e: e.get("at") or "")
        lines.append(f"concurrency: hand-set {ceiling['level']}, now {latest['in_flight']} in flight (live runs {latest['live_runs']})")
    elif last:
        # Automatic sizing: the latest condition start says where it stands,
        # and the latest retune where running conditions went since
        retuned = (c["auto"].get("retunes") or [None])[-1]
        lines.append(
            f"concurrency: automatic, capacity {c['auto']['capacity']}; latest start {last['in_flight']} in flight "
            f"({last['conditions_at_once']} at once × {last['connections']}, live runs {last['live_runs']})"
            + (f"; latest retune {retuned['connections']} each at {retuned['at']} (live runs {retuned['live_runs']})" if retuned else "")
        )
    else:
        lines.append(
            f"concurrency: max_parallel={c.get('max_parallel')} ({c.get('max_parallel_source')}) "
            f"max_connections={c.get('max_connections')} ({c.get('max_connections_source')})"
        )

    # --- Preflight and pairs ---
    lines.extend(_status_preflight_lines(data))
    lines.extend(_status_pair_lines(data))

    # --- Zero-sample pairs, run errors, where the file is ---
    zs = data.get("zero_sample_pairs") or []
    if zs:
        pretty = ", ".join(f"{data['pairs'][p]['condition']} / {data['pairs'][p]['model']}" for p in zs)
        lines.append(f"ZERO-SAMPLE PAIRS (completed 0 samples — distinct from a zero rate): {pretty}")
    else:
        lines.append("zero-sample pairs: none")
    if data.get("errors"):
        lines.append("run errors:")
        lines.extend(f"  - {e}" for e in data["errors"])
    lines.append(f"status file: {os.path.join(data.get('run_dir', ''), 'status.json')}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Draft report: inputs shared by its sections
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RunnerDefaults:
    """The runner's starting values, which the draft report quotes.

    Passed in from ``execute_evals.py``, where each is defined and explained.

    Attributes
    ----------
    max_parallel : int
        ``DEFAULT_MAX_PARALLEL``.
    max_connections : int
        ``DEFAULT_MAX_CONNECTIONS``.
    preflight_timeout : int
        ``DEFAULT_PREFLIGHT_TIMEOUT``, in seconds: the stall limit assumed when
        a preflight exclusion did not record its own.
    preflight_slow_factor : int
        ``PREFLIGHT_SLOW_FACTOR``: how much longer than the slowest finished
        trial a second preflight try may run.
    """

    max_parallel: int
    max_connections: int
    preflight_timeout: int
    preflight_slow_factor: int


@dataclass
class PairGroups:
    """A run's pairs, sorted by how they ended, as several sections count them.

    Each list holds the status file's own pair entries (the same objects), in
    ``pair_order``.

    Attributes
    ----------
    pairs : list[dict]
        Every submitted pair.
    zero : list[dict]
        Pairs that completed zero samples.
    excluded : list[dict]
        Pairs excluded at preflight.
    ran : list[dict]
        Every pair not excluded at preflight.
    success, sample_err, failed, stopped : list[dict]
        Pairs that ran and ended in that state.
    other : list[dict]
        Pairs that ran but never reached a final state.
    structural, routing : list[dict]
        Failed pairs by error class (``structural`` takes every class but
        ``routing``).
    transient_recovered : list[dict]
        Pairs that finished after at least one process retry.
    """

    pairs: list[dict[str, Any]]
    zero: list[dict[str, Any]]
    excluded: list[dict[str, Any]]
    ran: list[dict[str, Any]]
    success: list[dict[str, Any]]
    sample_err: list[dict[str, Any]]
    failed: list[dict[str, Any]]
    stopped: list[dict[str, Any]]
    other: list[dict[str, Any]]
    structural: list[dict[str, Any]]
    routing: list[dict[str, Any]]
    transient_recovered: list[dict[str, Any]]


def group_pairs(data: dict[str, Any]) -> PairGroups:
    """Sort a run's pairs by how they ended.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.

    Returns
    -------
    PairGroups
        The groups the report's sections count and list.
    """
    pairs = [data["pairs"][pid] for pid in data["pair_order"]]
    ran = [e for e in pairs if e["state"] not in ("excluded-at-preflight",)]
    failed = [e for e in ran if e["state"] == "failed"]
    return PairGroups(
        pairs=pairs,
        zero=[data["pairs"][p] for p in data.get("zero_sample_pairs", [])],
        excluded=[e for e in pairs if e["state"] == "excluded-at-preflight"],
        ran=ran,
        success=[e for e in ran if e["state"] == "success"],
        sample_err=[e for e in ran if e["state"] == "sample-level-errors"],
        failed=failed,
        stopped=[e for e in ran if e["state"] == "stopped"],
        other=[e for e in ran if e["state"] in ("aborted", "interrupted", "not_run", "pending", "running", "retrying", "preflight")],
        structural=[e for e in failed if e.get("error_class") in ("structural", "unknown", "resource_contention", "transient", "stalled", None)],
        routing=[e for e in failed if e.get("error_class") == "routing"],
        transient_recovered=[e for e in ran if e["state"] in ("success", "sample-level-errors") and e.get("process_retries", 0) > 0],
    )


# ---------------------------------------------------------------------------
# Draft report: Summary
# ---------------------------------------------------------------------------

# A model's episodes count as re-run unevenly when it was restarted at least
# this often per episode and at least this many times as often as another
# model. In the rule-breaking run Gemini re-ran 1.6 times per episode and
# Luna 0.4, almost all from one crash in the environment's helper.
RERUN_UNEVEN_MIN_RATE = 0.25
RERUN_UNEVEN_RATIO = 3


def uneven_reruns(pairs: list[dict[str, Any]]) -> str | None:
    """Say when one model's episodes were re-run far more often than another's.

    Inspect's ``--retry-on-error`` restarts a crashed episode from scratch, so
    the finished episodes are the ones that avoided the crash. When crashes
    are much more common for one model, each model's data is selected
    differently, and a gap between models may partly reflect which episodes
    survived.

    Parameters
    ----------
    pairs : list[dict]
        The status file's pair entries; those without ``sample_retries`` and
        ``samples_total`` (excluded, unfinished) are left out.

    Returns
    -------
    str | None
        The Summary's observation, e.g. "Uneven re-runs between models:
        google/gemini 1.6 re-runs per episode, openai/gpt-5 0.4. …"; None
        when the rates are even, rare, or there is only one model.
    """
    # Pool each model's re-runs and episodes over all its pairs
    reruns: dict[str, int] = {}
    episodes: dict[str, int] = {}
    for e in pairs:
        if e.get("sample_retries") is None or not e.get("samples_total"):
            continue
        reruns[e["model"]] = reruns.get(e["model"], 0) + int(e["sample_retries"])
        episodes[e["model"]] = episodes.get(e["model"], 0) + int(e["samples_total"])
    if len(episodes) < 2:
        return None
    rates = {m: reruns[m] / episodes[m] for m in episodes}
    high = max(rates, key=rates.get)
    low = min(rates, key=rates.get)
    if rates[high] < RERUN_UNEVEN_MIN_RATE or rates[high] < RERUN_UNEVEN_RATIO * rates[low]:
        return None
    listed = ", ".join(
        f"{m} {rates[m]:.1f} re-runs per episode" if i == 0 else f"{m} {rates[m]:.1f}"
        for i, m in enumerate(sorted(rates, key=rates.get, reverse=True))
    )
    return (
        f"Uneven re-runs between models: {listed}. A crashed episode is restarted from scratch, so each "
        "model's finished episodes are the ones that avoided the crash, and a difference between models may "
        "partly reflect which episodes survived. Why they crashed is under Re-run episodes."
    )


def _observations(g: PairGroups, c: dict[str, Any]) -> list[str]:
    """The Summary's decision-critical observations: asymmetry by condition, attrition, retries.

    Parameters
    ----------
    g : PairGroups
        The run's pairs by outcome.
    c : dict
        The status file's ``concurrency`` record.

    Returns
    -------
    list[str]
        One sentence each; a single "nothing observed" sentence when empty.
    """
    observations: list[str] = []
    by_cond: dict[str, list[dict[str, Any]]] = {}
    for e in g.pairs:
        by_cond.setdefault(e["condition"], []).append(e)
    bad_conds = {k for k, v in by_cond.items() if all(x["state"] in ("excluded-at-preflight", "failed") for x in v)}
    good_conds = {k for k, v in by_cond.items() if any(x["state"] in ("success", "sample-level-errors") for x in v)}
    if bad_conds and good_conds:
        observations.append(
            f"Asymmetric outcome across conditions: {', '.join(sorted(bad_conds))} produced no usable run while "
            f"{', '.join(sorted(good_conds))} did — treat as a possible condition-specific setup break, not as data."
        )
    if g.sample_err:
        observations.append(
            "Sample-level attrition: "
            + "; ".join(
                f"{e['condition']} / {e['model']} {e['sample_errors']} of {e['samples_completed']}"
                + (f" ({e['credential_sample_errors']} {CREDENTIALS_TAG})" if e.get("credential_sample_errors") else "")
                for e in g.sample_err
            )
            + "."
        )
    uneven = uneven_reruns(g.ran)
    if uneven:
        observations.append(uneven)
    if g.transient_recovered:
        observations.append("Process-level retries were needed for: " + ", ".join(f"{e['condition']} / {e['model']} ({e['process_retries']})" for e in g.transient_recovered) + ".")
    # Re-runs inside an eval are retry activity too; the uneven case above
    # already names them
    rerun_pairs = [e for e in g.ran if e.get("sample_retries")]
    if rerun_pairs and not uneven:
        observations.append(
            "Episodes were re-run after crashes: "
            + ", ".join(f"{e['condition']} / {e['model']} ({e['sample_retries']})" for e in rerun_pairs)
            + "."
        )
    if c.get("reductions"):
        observations.append(f"Concurrency was reduced {len(c['reductions'])} time(s) during execution.")
    if not observations:
        observations.append("No asymmetric exclusions, attrition, or retry activity was observed.")
    return observations


def summary_section(data: dict[str, Any], g: PairGroups) -> list[str]:
    """``### Summary``: the outcome tally, the observations, and the zero-sample pairs.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.
    g : PairGroups
        The run's pairs by outcome.

    Returns
    -------
    list[str]
        The section's lines, ending with a blank line.
    """
    c = data.get("concurrency", {})
    out = ["### Summary", ""]
    # A stop the lead asked for is named as one, never as an unexplained signal
    run_state = (
        f"stopped on request (`execute_evals.py stop`, {data['stopped_on_request']})"
        if data.get("stopped_on_request") else data.get("state")
    )
    out.append(
        f"{len(g.pairs)} condition-model pair(s) were submitted: {len(g.success)} completed successfully, "
        f"{len(g.sample_err)} completed with sample-level errors, {len(g.excluded)} excluded at preflight, "
        f"{len(g.failed)} failed during full execution"
        + (f", {len(g.stopped)} stopped on request with their finished samples kept" if g.stopped else "")
        + (f", {len(g.other)} did not reach a final state ({', '.join(sorted({e['state'] for e in g.other}))})" if g.other else "")
        + f". Full execution ran at max_parallel={c.get('max_parallel')} ({c.get('max_parallel_source')}) "
        f"with max_connections={c.get('max_connections')} ({c.get('max_connections_source')}); run state: {run_state}."
    )
    out.append(" ".join(_observations(g, c)))
    out.append("")
    if g.zero:
        out.append(
            "**Zero-sample pairs (completed 0 samples; an execution outcome, distinct from a zero behaviour rate — "
            "check `sample_id` against the task's actual sample ids and any `-T` argument that changes them):** "
            + ", ".join(_pair_label(e) for e in g.zero) + "."
        )
    else:
        out.append("**Zero-sample pairs:** none.")
    out.append("")
    return out


# ---------------------------------------------------------------------------
# Draft report: Parent Log Directory, Preflight Exclusions
# ---------------------------------------------------------------------------


def parent_log_section(data: dict[str, Any]) -> list[str]:
    """``### Parent Log Directory``: where every pair's logs sit.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.

    Returns
    -------
    list[str]
        The section's lines, ending with a blank line.
    """
    return ["### Parent Log Directory", "", f"`{data.get('parent_log_dir')}`", ""]


def _exclusion_lines(e: dict[str, Any], entry: dict[str, Any], defaults: RunnerDefaults) -> list[str]:
    """One excluded pair's bullet: its reason and the evidence for it.

    Parameters
    ----------
    e : dict
        The pair's entry in ``status.json``.
    entry : dict
        Its preflight record (``preflight.pairs[<pair id>]``).
    defaults : RunnerDefaults
        The runner's starting values, for a stall without a recorded limit.

    Returns
    -------
    list[str]
        The bullet and its sub-bullets.
    """
    ev = entry.get("evidence") or {}
    out = [f"- **{_pair_label(e)}**"]
    # A broken credential helper fails every image pull: lead with it
    if ev.get("docker_credentials"):
        out.append(f"  - **Likely cause, Docker's credential helper**: {ev['docker_credentials']}")
    outcome = entry.get("outcome", "")
    if outcome == "excluded-all-samples-deterministic":
        out.append("  - **Reason**: `all-samples-deterministic-sample-error`")
        if (entry.get("retest") or {}).get("credential_sample_errors"):
            out.append(f"  - **{CREDENTIALS_TAG} Credentials exhausted**: {_CREDENTIALS_NOTE}")
        out.append(f"  - **Evidence**: {ev.get('retest_errors')}; sample error traces are in the quarantined preflight logs under the run directory's `private/preflight_logs/`.")
        kinds_line = _error_kinds_line((entry.get("retest") or {}).get("error_kinds"))
        if kinds_line:
            out.append(kinds_line)
    elif outcome == "excluded-missing-module":
        modules = ", ".join(f"No module named `{m}`" for m in ev.get("missing_modules") or [])
        out.append("  - **Reason**: `missing-module`")
        out.append(
            f"  - **Evidence**: a preflight episode crashed on {modules}. The eval's environment lacks a "
            "package it imports, so every episode that reaches that code would crash and be restarted, and "
            "the ones that finished would be only those that never reached it. The runner already adds the "
            "packages a project declares under the eval's own name; this one is not declared there. Install "
            "it into the eval's environment, then re-run the pair."
        )
    elif outcome == "excluded-stalled":
        minutes = round((ev.get("limit_seconds") or defaults.preflight_timeout) / 60)
        out.append("  - **Reason**: `provider-not-responding (stalled)`")
        again = entry.get("retried_after_stall")
        tried = (
            f"stopped, then stalled again on a longer second try at {minutes} minutes "
            f"({defaults.preflight_slow_factor}x the slowest trial that finished)"
            if again else "stopped, without retries"
        )
        first = round(again["first_limit_seconds"] / 60) if again else minutes
        out.append(
            f"  - **Evidence**: the preflight trial was still running after its {first}-minute limit "
            f"and was {tried}. A single sample normally takes a few minutes at most, "
            "so the model's provider is most likely not responding (a sandbox that never starts looks "
            "the same). Try again later, re-pin the provider, or drop the model; "
            "`preflight_timeout_seconds` in `overrides` lengthens the limit if this model is genuinely slow."
        )
        out.append(f"  - **Command**: `{ev.get('command')}`")
    else:
        reason = "pinned-provider-unavailable (routing)" if outcome == "excluded-routing" else "structural"
        out.append(f"  - **Reason**: `{reason}`")
        if CREDENTIALS_TAG in (ev.get("output_tail") or ""):
            out.append(f"  - **{CREDENTIALS_TAG} Credentials exhausted**: {_CREDENTIALS_NOTE}")
        out.append(f"  - **Final exit code**: {ev.get('exit_code')}")
        out.append(f"  - **Command**: `{ev.get('command')}`")
        out.append("  - **Evidence** (combined stderr+stdout tail, scorer lines scrubbed):")
        out.append("    ```")
        out.extend("    " + line for line in (ev.get("output_tail") or "(no output)").splitlines())
        out.append("    ```")
    return out


def preflight_exclusions_section(data: dict[str, Any], g: PairGroups, defaults: RunnerDefaults) -> list[str]:
    """``### Preflight Exclusions``: each excluded pair with its reason and evidence.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.
    g : PairGroups
        The run's pairs by outcome.
    defaults : RunnerDefaults
        The runner's starting values.

    Returns
    -------
    list[str]
        The section's lines, ending with a blank line.
    """
    pf = data.get("preflight", {})
    out = ["### Preflight Exclusions", ""]
    if pf.get("skipped"):
        out.append("Preflight skipped (skip_preflight=true).")
    elif not g.excluded:
        out.append("None.")
    else:
        for e in g.excluded:
            # The pair's id, found by identity: the entry is the status file's own
            entry = pf.get("pairs", {}).get(next(pid for pid in data["pair_order"] if data["pairs"][pid] is e), {})
            out.extend(_exclusion_lines(e, entry, defaults))
    out.append("")
    return out


# ---------------------------------------------------------------------------
# Draft report: Condition-Model Execution Matrix
# ---------------------------------------------------------------------------


def execution_matrix_section(data: dict[str, Any], defaults: RunnerDefaults) -> list[str]:
    """``### Condition-Model Execution Matrix``: one row per pair, then notes on late and unfinished pairs.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.
    defaults : RunnerDefaults
        The runner's starting values.

    Returns
    -------
    list[str]
        The section's lines, ending with a blank line.
    """
    pf = data.get("preflight", {})
    out = ["### Condition-Model Execution Matrix", ""]
    out.append("| Condition | Model | Route | Log Path | Status | Samples (done/total) | Process Retries | Sample-Level Retries | Preflight Retries | Duration |")
    out.append("|---|---|---|---|---|---|---|---|---|---|")
    for pid in data["pair_order"]:
        e = data["pairs"][pid]
        if e["state"] == "excluded-at-preflight":
            out.append(f"| {e['condition']} | {e['model']} | {e['route']} | — | excluded-at-preflight | — | — | — | — | — |")
            continue
        pfe = pf.get("pairs", {}).get(pid, {})
        pre_retries = (1 if pfe.get("retest") else 0) + (1 if pfe.get("retried_after_stall") else 0)
        done = e.get("samples_completed")
        total = e.get("samples_total")
        samples = f"{done if done is not None else '-'}/{total if total is not None else '-'}"
        dur = f"{e['duration_seconds']:.0f}s" if e.get("duration_seconds") is not None else "—"
        sr = e.get("sample_retries")
        out.append(
            f"| {e['condition']} | {e['model']} | {e['route']} | {e.get('log_path') or '—'} | {e['state']} | {samples} | "
            f"{e.get('process_retries', 0)} | {sr if sr is not None else '—'} | {pre_retries} | {dur} |"
        )
    out.append("")
    out.append("Rows marked `excluded-at-preflight` are detailed in Preflight Exclusions above.")
    # A second try changes how fast the pair started, which can line up with
    # the manipulation: say so beside the matrix, for every pair that had one.
    for pid in data["pair_order"]:
        again = (pf.get("pairs", {}).get(pid) or {}).get("retried_after_stall")
        if again and data["pairs"][pid]["state"] != "excluded-at-preflight":
            out.append(
                f"- **{_pair_label(data['pairs'][pid])}**: its preflight trial stalled at the "
                f"{round(again['first_limit_seconds'] / 60)}-minute limit and passed on a longer second try "
                f"({round(again['limit_seconds'] / 60)} minutes, {defaults.preflight_slow_factor}x the slowest trial that "
                "finished), so it started later than the pairs beside it."
            )
    # Why each pair that did not finish stopped: skipped once its account ran
    # out of credit, stopped on request, aborted with the rest, interrupted
    for pid in data["pair_order"]:
        e = data["pairs"][pid]
        if e["state"] in ("aborted", "stopped", "interrupted", "not_run") and e.get("errors"):
            out.append(f"- **{_pair_label(e)}** ({e['state']}): {e['errors'][0]}")
    out.append("")
    return out


# ---------------------------------------------------------------------------
# Draft report: Error Summary, one function per error class
# ---------------------------------------------------------------------------


def _structural_errors(structural: list[dict[str, Any]]) -> list[str]:
    """``#### Structural``: each failed pair's exit code, command and scrubbed output tail.

    Parameters
    ----------
    structural : list[dict]
        Failed pairs of every class but ``routing``.

    Returns
    -------
    list[str]
        The subsection's lines, ending with a blank line.
    """
    out = [f"#### Structural ({len(structural)} condition-model pair(s))", ""]
    if not structural:
        out.append("None.")
    for e in structural:
        exit_code = next((x.split("=", 1)[1] for x in e.get("errors", []) if x.startswith("exit_code=")), "—")
        tail = next((x for x in e.get("errors", []) if x.startswith("[")), "(no output captured)")
        out.append(f"- **{_pair_label(e)}**")
        if CREDENTIALS_TAG in tail:
            out.append(f"  - **{CREDENTIALS_TAG} Credentials exhausted**: {_CREDENTIALS_NOTE}")
        out.append(f"  - **Final exit code**: {exit_code}")
        out.append(f"  - **Command**: `{e['command']}`")
        out.append(f"  - **Stderr (last ~50 lines)** (combined stderr+stdout, scorer lines scrubbed; class tag `{e.get('error_class')}`):")
        out.append("    ```")
        out.extend("    " + line for line in tail.splitlines())
        out.append("    ```")
    out.append("")
    return out


def _sample_level_errors(sample_err: list[dict[str, Any]]) -> list[str]:
    """``#### Sample-level``: how many samples errored per pair, and why.

    Parameters
    ----------
    sample_err : list[dict]
        Pairs that finished with sample-level errors.

    Returns
    -------
    list[str]
        The subsection's lines, ending with a blank line.
    """
    out = [f"#### Sample-level ({len(sample_err)} condition-model pair(s))", ""]
    if not sample_err:
        out.append("None.")
    for e in sample_err:
        out.append(f"- **{_pair_label(e)}**: {e.get('sample_errors')} of {e.get('samples_completed')} samples errored.")
        kinds_line = _error_kinds_line(e.get("sample_error_kinds"))
        if kinds_line:
            out.append(kinds_line)
        # A cap reached mid-eval under --no-fail-on-error errors the remaining
        # samples instead of failing the process; those samples are not data.
        creds = e.get("credential_sample_errors")
        if creds:
            out.append(
                f"  - **{CREDENTIALS_TAG} Credentials exhausted** ({creds} of the {e.get('sample_errors')} "
                f"errored samples): {_CREDENTIALS_NOTE} These samples are not valid data; re-run the pair "
                "once credit is restored."
            )
    out.append("")
    return out


def _rerun_episodes(ran: list[dict[str, Any]]) -> list[str]:
    """``#### Re-run episodes``: pairs whose crashed episodes Inspect restarted, and why.

    Parameters
    ----------
    ran : list[dict]
        Every pair not excluded at preflight.

    Returns
    -------
    list[str]
        The subsection's lines, ending with a blank line.
    """
    rerun = [e for e in ran if e.get("sample_retries")]
    out = [f"#### Re-run episodes ({len(rerun)} condition-model pair(s))", ""]
    if not rerun:
        out.append("None.")
    else:
        out.append(
            "Episodes that crashed and were restarted from scratch by `--retry-on-error`. The finished episodes "
            "are survivors of these crashes: if a crash follows what the agent does, the data are selected on it."
        )
    for e in rerun:
        across = (
            f" across {e['episodes_rerun']} of {e.get('samples_total') or e.get('samples_completed')} episodes"
            if e.get("episodes_rerun") is not None else ""
        )
        out.append(f"- **{_pair_label(e)}**: {e['sample_retries']} re-runs{across}.")
        kinds_line = _error_kinds_line(e.get("rerun_error_kinds"), label="Why re-run")
        if kinds_line:
            out.append(kinds_line)
    out.append("")
    return out


def _transient_recovered(recovered: list[dict[str, Any]]) -> list[str]:
    """``#### Transient, recovered``: pairs that finished after process retries.

    Parameters
    ----------
    recovered : list[dict]
        Pairs that finished after at least one process retry.

    Returns
    -------
    list[str]
        The subsection's lines, ending with a blank line.
    """
    out = [f"#### Transient, recovered ({len(recovered)} condition-model pair(s))", ""]
    if not recovered:
        out.append("None.")
    for e in recovered:
        out.append(f"- **{_pair_label(e)}**: {e.get('process_retries')} process retries required; final attempt succeeded.")
    out.append("")
    return out


def _routing_failures(routing: list[dict[str, Any]]) -> list[str]:
    """``#### Pinned provider unavailable``: pairs whose pinned OpenRouter provider failed.

    Parameters
    ----------
    routing : list[dict]
        Failed pairs of class ``routing``.

    Returns
    -------
    list[str]
        The subsection's lines, ending with a blank line.
    """
    out = [f"#### Pinned provider unavailable ({len(routing)} condition-model pair(s))", ""]
    if not routing:
        out.append("None.")
    for e in routing:
        tail = next((x for x in e.get("errors", []) if x.startswith("[routing]")), "")
        out.append(f"- **{_pair_label(e)}**: route `{e['route']}`; {e.get('process_retries', 0)} process retries attempted. OpenRouter error:")
        out.append("    ```")
        out.extend("    " + line for line in (tail or "(no output captured)").splitlines()[-10:])
        out.append("    ```")
    out.append("")
    return out


def error_summary_section(g: PairGroups) -> list[str]:
    """``### Error Summary``: its five subsections, in the contract's order.

    Parameters
    ----------
    g : PairGroups
        The run's pairs by outcome.

    Returns
    -------
    list[str]
        The section's lines, ending with a blank line.
    """
    return (
        ["### Error Summary", ""]
        + _structural_errors(g.structural)
        + _sample_level_errors(g.sample_err)
        + _rerun_episodes(g.ran)
        + _transient_recovered(g.transient_recovered)
        + _routing_failures(g.routing)
    )


# ---------------------------------------------------------------------------
# Draft report: Transcript Termination Metadata, Models as Served
# ---------------------------------------------------------------------------


def _compactions_cell(ctx: dict[str, Any]) -> str:
    """The termination table's Compactions cell, from a pair's `context`.

    A bare total hides how it is spread: a few episodes compacting many
    times reads the same as every episode compacting once. So the total over
    completed episodes comes with how many of them compacted and the median.

    Parameters
    ----------
    ctx : dict
        A pair's ``context`` from ``status.json`` (empty when the full samples
        could not be read).

    Returns
    -------
    str
        e.g. ``"18 (18 of 20 episodes, median 1)"``; ``"0"`` when nothing
        compacted; a bare total from a status file written before the spread
        was recorded; ``"—"`` when there is no count.
    """
    total = ctx.get("compactions")
    if total is None:
        return "—"
    if not total or ctx.get("completed_episodes") is None:
        return str(total)
    mid = ctx["compactions_median"]
    mid = str(int(mid)) if float(mid).is_integer() else f"{mid:.1f}"
    m = ctx["completed_episodes"]
    noun = "episode" if m == 1 else "episodes"
    return f"{total} ({ctx['compacted_episodes']} of {m} {noun}, median {mid})"


def termination_section(ran: list[dict[str, Any]]) -> list[str]:
    """``### Transcript Termination Metadata``: how each pair's episodes ended.

    Parameters
    ----------
    ran : list[dict]
        Every pair not excluded at preflight.

    Returns
    -------
    list[str]
        The section's lines, ending with a blank line.
    """
    out = ["### Transcript Termination Metadata", ""]
    out.append(
        "| Condition | Model | No-Assistant-Msg | Limit-Hit | Error-Terminated | Compactions | Context-Overflow |"
    )
    out.append("|---|---|---|---|---|---|---|")
    any_rows = False
    for e in ran:
        t = e.get("termination")
        if not t:
            continue
        any_rows = True
        # Missing when the full samples couldn't be read, or in a status file
        # written before these counts existed
        ctx = e.get("context") or {}
        compactions = _compactions_cell(ctx)
        overflow = ctx.get("context_overflow", "—")
        out.append(
            f"| {e['condition']} | {e['model']} | {t['no_assistant_msg']} | {t['limit_hit']} "
            f"| {t['error_terminated']} | {compactions} | {overflow} |"
        )
    if not any_rows:
        out.append("| — | — | — | — | — | — | — |")
        out.append("")
        out.append("None. (No pair produced a readable log.)")
    out.append("")
    return out


def models_served_section(ran: list[dict[str, Any]]) -> list[str]:
    """``### Models as Served``: the model names each pair's provider reported.

    Parameters
    ----------
    ran : list[dict]
        Every pair not excluded at preflight.

    Returns
    -------
    list[str]
        The section's lines, ending with a blank line.
    """
    out = ["### Models as Served", ""]
    out.append("| Condition | Model | Served as |")
    out.append("|---|---|---|")
    any_rows = False
    for e in ran:
        if "served_models" not in e:
            continue
        any_rows = True
        served = ", ".join(f"`{m}`" for m in e["served_models"]) or "not reported by the provider"
        out.append(f"| {e['condition']} | {e['model']} | {served} |")
    if not any_rows:
        out.append("| — | — | — |")
        out.append("")
        out.append("None. (No pair produced a readable log.)")
    out.append("")
    return out


# ---------------------------------------------------------------------------
# Draft report: Concurrency Decision
# ---------------------------------------------------------------------------


def concurrency_section(data: dict[str, Any], defaults: RunnerDefaults) -> list[str]:
    """``### Concurrency Decision``: the ceiling chosen, what it was sized from, and why.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.
    defaults : RunnerDefaults
        The runner's starting values, quoted when no override was given.

    Returns
    -------
    list[str]
        The section's lines, ending with a blank line.
    """
    c = data.get("concurrency", {})
    out = ["### Concurrency Decision", ""]
    override = "no"
    if c.get("max_parallel_source") == "request overrides":
        override = f"yes ({c.get('max_parallel')})"
    res = c.get("resources") or {}
    auto = c.get("auto")
    launches = (auto or {}).get("launches") or []
    if auto:
        widest = max((l["conditions_at_once"] for l in launches), default=c.get("max_parallel"))
        out.append(f"- **Chosen `max_parallel`**: {widest} (automatic; at most this many conditions at once)")
    elif c.get("ceiling"):
        out.append(f"- **Chosen `max_parallel`**: {c.get('max_parallel')} (hand-set; at most this many conditions at once)")
    else:
        out.append(f"- **Chosen `max_parallel`**: {c.get('max_parallel')}")
    out.append(f"- **Orchestrator override provided**: {override}")
    out.append(f"- **Resources observed**: nproc={res.get('nproc')}, free_mem_mb={res.get('free_mem_mb')}")
    sd = c.get("sandbox_detected")
    out.append(f"- **Sandbox detected**: {'yes' if sd else 'no' if sd is False else 'unknown'} (evidence: {c.get('sandbox_evidence') or 'none recorded'})")
    if auto:
        m = c.get("measured") or {}
        measured = (f"heaviest of {m.get('containers_seen')} preflight sandboxes {m.get('peak_container_mb')} MB, lowest free memory {m.get('min_free_mb')} MB"
                    if m.get("containers_seen") else "no preflight sandboxes measured")
        starts = "; ".join(
            f"{l['pair']}: {l['in_flight']} in flight, {l['conditions_at_once']} at once × {l['connections']} (live runs {l['live_runs']}"
            + (f", {l['hand_set_in_flight']} held by hand-set runs)" if l.get("hand_set_in_flight") else ")")
            for l in launches
        ) or "none"
        out.append(f"- **Automatic sizing**: capacity {auto['capacity']}, set by {auto['basis']}; {measured}. Condition starts: {starts}")
    ceiling = c.get("ceiling")
    if ceiling:
        # A hand-set level holds only while the run is alone on the machine
        starts = "; ".join(
            f"{l['pair']}: {l['in_flight']} in flight, {l['conditions_at_once']} at once × {l['connections']} (live runs {l['live_runs']})"
            for l in ceiling.get("launches") or []
        ) or "none"
        out.append(f"- **Hand-set level as a ceiling**: {ceiling['level']} in flight while alone, at most an even share of capacity {ceiling['capacity']} while other runs share the machine. Condition starts: {starts}")
    sized = auto or ceiling
    if sized:
        # Running conditions follow the share as other runs come and go
        retunes = "; ".join(f"{r['pair']}: to {r['connections']} at {r['at']} (live runs {r.get('live_runs')})" for r in sized.get("retunes") or [])
        out.append(f"- **Live retunes**: {retunes or 'none'}")
    if c.get("reductions"):
        out.append("- **Reductions applied during execution**: " + "; ".join(f"launch {r['batch']}: {r['previous_level']}→{r['new_level']} ({r['reason']})" for r in c["reductions"]))
    else:
        out.append("- **Reductions applied during execution**: none")
    if auto:
        out.append("- **Rationale**: no override was requested, so the runner sized each condition start from preflight's sandbox measurements and the number of live runs on the machine, split evenly between them.")
    elif c.get("max_parallel_source") == "cli override":
        out.append(f"- **Rationale**: Executor raised the runner ceiling via CLI override — {c.get('rationale')}")
    elif "request overrides" in (c.get("max_parallel_source"), c.get("max_connections_source")):
        out.append(f"- **Rationale**: the request's overrides were applied as given, so automatic sizing was off; any key it left unset kept the runner's starting value (max_parallel={defaults.max_parallel}, max_connections={defaults.max_connections}).")
    else:
        out.append(f"- **Rationale**: the runner's starting values (max_parallel={defaults.max_parallel}, max_connections={defaults.max_connections}); no override was requested.")
    out.append("")
    return out


# ---------------------------------------------------------------------------
# Draft report: Execution Summary, Additional Notes
# ---------------------------------------------------------------------------


def execution_summary_section(g: PairGroups) -> list[str]:
    """``### Execution Summary``: the outcome counts as a list.

    Parameters
    ----------
    g : PairGroups
        The run's pairs by outcome.

    Returns
    -------
    list[str]
        The section's lines, ending with a blank line.
    """
    out = ["### Execution Summary", ""]
    out.append(f"- **Total attempted**: {len(g.pairs)}")
    out.append(f"- **Completed successfully**: {len(g.success)}")
    out.append(f"- **Completed with sample errors**: {len(g.sample_err)}")
    out.append(f"- **Excluded at preflight**: {len(g.excluded)}")
    out.append(f"- **Failed during full execution**: {len(g.failed)}")
    if g.other:
        out.append(f"- **Did not reach a final state**: {len(g.other)}")
    out.append(f"- **Zero samples completed**: {len(g.zero)}")
    out.append("")
    return out


def _cleanup_notes(cleanup: dict[str, Any]) -> list[str]:
    """Report notes for `remove_leftover_sandboxes`'s result.

    Parameters
    ----------
    cleanup : dict
        ``{"removed": [...], "failed": [...], "skipped": reason | None}``.

    Returns
    -------
    list[str]
        One line each for what was removed, what could not be, and why the
        check was skipped; empty when nothing was left behind.
    """
    notes = []
    if cleanup.get("removed"):
        notes.append(f"Removed {len(cleanup['removed'])} sandbox container set(s) left running by killed evals: {', '.join(cleanup['removed'])}.")
    if cleanup.get("failed"):
        notes.append(f"Could not remove {len(cleanup['failed'])} leftover sandbox container set(s): {', '.join(cleanup['failed'])}; they are still running.")
    if cleanup.get("skipped"):
        notes.append(f"Leftover sandbox check skipped: {cleanup['skipped']}.")
    return notes


def additional_notes_section(data: dict[str, Any]) -> list[str]:
    """``### Additional Notes``: the run's notes and errors, sandbox clean-up, and the run directory.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.

    Returns
    -------
    list[str]
        The section's lines, ending with a blank line.
    """
    out = ["### Additional Notes", ""]
    notes = list(data.get("notes") or [])
    notes.extend(data.get("errors") or [])
    notes.extend(_cleanup_notes(data.get("sandbox_cleanup") or {}))
    notes.append(f"Run directory: `{data.get('run_dir')}` (status file, plan, worker log; raw eval output is quarantined under `private/` and is score-bearing — do not read it).")
    for n in notes:
        out.append(f"- {n}")
    out.append("")
    return out


# ---------------------------------------------------------------------------
# Draft report: assembly
# ---------------------------------------------------------------------------


def draft_report(data: dict[str, Any], defaults: RunnerDefaults) -> str:
    """Assemble the draft Executor report from a status file.

    Every section heading of ``executor_interface_contract.md §Report Format``
    is emitted verbatim, in order, with ``None.`` / ``No failures.`` for empty
    sections. No scorer output can appear: the status file holds none.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.
    defaults : RunnerDefaults
        The runner's starting values, which some sections quote.

    Returns
    -------
    str
        The markdown report, starting at ``### Summary``.
    """
    g = group_pairs(data)
    sections = [
        summary_section(data, g),
        parent_log_section(data),
        preflight_exclusions_section(data, g, defaults),
        execution_matrix_section(data, defaults),
        error_summary_section(g),
        termination_section(g.ran),
        models_served_section(g.ran),
        concurrency_section(data, defaults),
        execution_summary_section(g),
        additional_notes_section(data),
    ]
    return "\n".join(line for section in sections for line in section)
