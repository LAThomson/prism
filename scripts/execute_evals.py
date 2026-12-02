"""Eval batch runner for the Prism scaffold.

Runs the condition-model pairs of an Executor request (the contract's request
JSON, see ``executor_interface_contract.md``) against Inspect AI, and reports
what happened — never how anything scored.

The runner is the deterministic core of the execution layer. It builds the
``inspect eval`` commands itself, runs preflight, launches the batch
**detached** (its own session, so it survives the caller's teardown), keeps a
score-free status file up to date, and assembles a draft report in the
contract's section shape (the text of the status summary and the draft
report is rendered in ``_evals_report.py``). The Experiment Executor
sub-agent drives it and supplies the judgement — diagnosing structural
failures, deciding on a re-run, and signing off the report.

Usage
-----
    uv run python scripts/execute_evals.py run <request.json> [options]
    uv run python scripts/execute_evals.py status <run_dir or folder> [--json]
    uv run python scripts/execute_evals.py wait <run_dir> [--timeout S] [--interval S] [--json]
    uv run python scripts/execute_evals.py report <run_dir>
    uv run python scripts/execute_evals.py stop <run_dir> [--timeout S]

``run`` validates the request, builds the commands, launches the batch
detached and prints a receipt (run directory, pid, status path). ``status``
and ``wait`` read the status file; ``status`` also takes a folder above runs
(an investigation or iteration) and prints every run under it. ``wait``
blocks until the run reaches a terminal state or the timeout passes. Both
exit 0 when terminal (for ``status``, every run), 3 while still running.
``report`` renders the draft report from the status file. ``stop`` stops a
run cleanly and removes the sandbox containers its evals leave behind (exit
0 once stopped, 3 if it is still running after ``--timeout``).

Options for ``run``: ``--foreground`` (run the batch inline — tests and quick
evals), ``--max-parallel N`` / ``--max-connections N`` (raise or lower the
ceiling; must be accompanied by ``--rationale``), ``--only <pair_id,...>``
(re-run a subset of pairs), ``--quarantine-existing-logs`` (move stale
``.eval`` files out of a pair's log directory instead of refusing to run).

Score blackout
--------------
Nothing this script prints, and nothing in the status file or draft report,
carries a scorer output. Scorer metrics are never extracted from the log
header; sample summaries are read for their *shape* fields only (errors,
limits, retries, turn counts); each command's raw stdout/stderr — which
Inspect's plain display fills with running metrics — is written under
``<run_dir>/private/`` and never re-read except to build a *scrubbed*
diagnostic tail for failed commands.
"""

from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Shared with the lead's start-up key check, so both judge "is the SDK
# installed" the same way (both scripts sit side by side in `scripts/`);
# the credit-refusal wordings are shared with the sub-agent runner too.
from _credentials import CREDENTIALS_TAG, PROVIDER_SDKS, mentions_credential_exhaustion
from _evals_report import RunnerDefaults, draft_report, status_text
from check_keys import find_venv, installed_packages, normalise_name

# ---------------------------------------------------------------------------
# Shutdown event — set by SIGINT / SIGTERM handlers
# ---------------------------------------------------------------------------
_SHUTDOWN = threading.Event()


def _handle_signal(signum: int, frame: Any) -> None:
    _SHUTDOWN.set()


signal.signal(signal.SIGINT, _handle_signal)
signal.signal(signal.SIGTERM, _handle_signal)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Default concurrency ceiling. Sized for a shared host running one Docker
# sandbox per sample: samples in flight (and so sandboxes) is the product,
# 2 × 5 = 10. An unconstrained Executor once opened 24 containers on a 10-core,
# 8 GB box and nearly ran it out of memory; a sandbagging rerun then held 10
# in flight on a 10-core, 16 GB box for 28 hours with no errors (each idle
# sandbox used about 2 MB). Two subprocesses rather than one at ten keeps
# slots busy while a pair's slowest last samples finish. These are the
# starting values: unless a request or the Executor sets either, automatic
# sizing (below) replaces them once preflight has measured the sandboxes. A
# request may override them via `overrides`; the Executor agent may raise them
# only via `--max-parallel` / `--max-connections` with a `--rationale`, which
# the draft report records verbatim.
DEFAULT_MAX_PARALLEL = 2
DEFAULT_MAX_CONNECTIONS = 5

# Automatic sizing. Samples in flight = the smallest of: the share of free
# memory it may plan to use over the heaviest sandbox's peak, a few sandboxes
# per core, and a hard cap; split evenly with other live runs on the machine
# and re-asked before every condition starts. Measured on a 10-core / 16 GB
# box: the sandbagging eval at 20 in flight held free memory at ~9.3 GB;
# at 30 memory stayed fine but load peaked at 41 on 10 cores. The hard cap
# guards provider rate limits, not the machine: on a 96-core / 251 GB server
# it was the only limit that bound, so it was raised from 40 to 80, to be
# lowered again if rate-limit retries start slowing runs down. Checked on the
# 2 Dec battery (1.54M model calls, ten runs sharing one machine): OpenAI
# retried 7 of 79k calls at up to 90 requests in flight, and Anthropic and
# DeepSeek barely retried at up to 68 and 42. Gemini Flash Lite via
# OpenRouter retried 1-2% of calls under 20 in flight and about 21% above 80
# (429s plus upstream 502/503s), but its completions per minute still rose
# with load: about 1,250 at 20-40 in flight, 2,400 at 80-100, 3,400 at 120
# or more. Retries cost each call about a second, yet
# lowering the cap would have slowed those runs, so it stays at 80.
AUTO_MEMORY_SHARE = 0.5  # the other half is headroom, which also absorbs a newcomer's overlap
AUTO_PER_CORE = 2  # busy sandboxes compete for the processor
AUTO_MAX_IN_FLIGHT = 80  # Inspect backs off on rate limits; see the retry check above
AUTO_MIN_CONTAINER_MB = 100  # idle sandboxes read ~2 MB; this covers the eval process's share
AUTO_MIN_ALONE = DEFAULT_MAX_PARALLEL * DEFAULT_MAX_CONNECTIONS  # never below the old default alone
AUTO_MIN_SHARED = 4  # a run sharing the machine still makes progress
AUTO_PROCESS_MB = 400  # an `inspect eval` process's own memory, apart from its samples
AUTO_PROCESS_SHARE = 0.25  # of free memory, for those processes
MEASURE_INTERVAL = 10  # seconds between sandbox memory samples during preflight
RUN_REGISTRY_ENV = "PRISM_RUN_REGISTRY"  # where live runs register; default ~/.cache/prism/live_runs

# The engine's thread pool only bounds how many commands *could* run; the
# width chosen per start decides how many do
EXECUTE_POOL = 64
EXECUTE_POLL = 5  # seconds between checks for a finished command or a due retry
# Live retuning: how often running conditions are checked against the run's
# current share of the machine, and after how many failed retunes a condition
# keeps the size it has (an Inspect too old for `inspect ctl`, say)
RETUNE_INTERVAL = 120
RETUNE_GIVE_UP = 3
CTL_TIMEOUT = 60  # seconds an `inspect ctl` command gets; uv start-up included

# Per-command wall-clock limit. Generous: a 30-epoch sandboxed eval with a
# 600 s task limit at four connections is over an hour, and the batch runs
# detached so nothing above it is waiting.
DEFAULT_COMMAND_TIMEOUT = 4 * 3600

# Per-trial limit for preflight. A trial is one sample (or one per pinned id):
# the slowest seen took a few minutes (a reasoning model, or a first sandbox
# image build), so a trial still going after this is stalled, most likely on
# a provider that is not answering. Under the full limit it once sat 4 hours.
DEFAULT_PREFLIGHT_TIMEOUT = 15 * 60

# Per-model-request limit, retries included (Inspect's `--timeout`). Inspect
# retries by default without limit, and some provider refusals look like rate
# limits: in the rule-breaking run an OpenAI project spend limit (a 429) was
# retried for over an hour while three samples did no work and the batch sat
# open. Past this, the request fails and its sample errors with the
# provider's last message. The slowest single request seen is minutes long.
DEFAULT_MODEL_TIMEOUT = 30 * 60

# How much longer than a measured trial a later preflight command may take
# before it counts as stalled (see `scaled_preflight_limit`). Long episodes
# made a fixed limit exclude the slowest arm: 100-turn trials took 469-729 s,
# and the slowest was cut off at 900 s, then passed in 392 s on a re-run.
PREFLIGHT_SLOW_FACTOR = 3

# What run_single reports when a command outlives its limit.
TIMED_OUT = "Process timed out after"

# `openai` floor Inspect's OpenRouter provider needs; see the contract.
OPENROUTER_OPENAI_FLOOR = "2.45.0"
OPENROUTER_OPENAI_PIN = f"openai>={OPENROUTER_OPENAI_FLOOR}"

# The SDK each direct route needs in the eval repo's environment. Every one
# the environment lacks is added to every pair's `uv run` (see
# `missing_sdk_requirements`), not only the target's: a task's helper models
# (simulated users, judges) are often fixed inside the task file, where the
# runner cannot see their provider.
# The map itself is shared with `check_keys.py` (`scripts/_credentials.py`).
DIRECT_ROUTE_SDKS: dict[str, str] = {f"{provider}/": sdk for provider, sdk in PROVIDER_SDKS.items()}

# Override keys the runner acts on. Anything else is recorded as unrecognised.
RECOGNISED_OVERRIDES = {
    "sample_limit",
    "sample_id",
    "epochs",
    "skip_preflight",
    "no_score",
    "max_parallel",
    "max_connections",
    "command_timeout_seconds",
    "preflight_timeout_seconds",
    "model_timeout_seconds",
}

PREFLIGHT_DIRNAME = "_preflight"

# Terminal run states.
TERMINAL_STATES = {"completed", "interrupted", "failed"}

# Status schema version, bumped if the file's shape changes incompatibly.
STATUS_SCHEMA = 1


# ---------------------------------------------------------------------------
# Data classes (engine level)
# ---------------------------------------------------------------------------


@dataclass
class CommandSpec:
    id: str
    command: str
    log_dir: str
    cwd: str | None = None


@dataclass
class ExecutionConfig:
    max_parallel: int = DEFAULT_MAX_PARALLEL
    max_retries: int = 3
    retry_backoff_seconds: list[int] = field(default_factory=lambda: [10, 30, 60])
    command_timeout: int = DEFAULT_COMMAND_TIMEOUT
    # Whether a command that outlived command_timeout is tried again. Preflight
    # turns this off: a stalled trial would just stall again, once per retry.
    retry_stalled: bool = True
    preflight_timeout: int = DEFAULT_PREFLIGHT_TIMEOUT


@dataclass
class EvalResult:
    id: str
    log_path: str | None = None
    status: str = "not_run"
    samples_completed: int | None = None
    samples_total: int | None = None
    duration_seconds: float | None = None
    process_retries: int = 0
    batch: int = 0
    errors: list[str] = field(default_factory=list)
    error_class: str | None = None
    model_usage: dict[str, dict[str, int | None]] = field(default_factory=dict)


@dataclass
class ConcurrencyReduction:
    batch: int
    previous_level: int
    new_level: int
    reason: str


@dataclass
class ExecutionReport:
    status: str = "completed"
    results: list[EvalResult] = field(default_factory=list)
    concurrency_used: int = 1
    concurrency_reductions: list[ConcurrencyReduction] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    total_wall_clock_seconds: float = 0.0


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------

_STRUCTURAL_PATTERNS = [
    "ModuleNotFoundError",
    "ImportError",
    "FileNotFoundError",
    "SyntaxError",
    "TaskError",
    "invalid model",
    "AuthenticationError",
    "API key",
    # Provider prerequisite failures. Inspect names the env var directly
    # ("No OPENROUTER_API_KEY defined in the environment"), which the spaced
    # "API key" pattern above does not match — without these, a missing key
    # classifies as unknown and gets pointlessly retried.
    "API_KEY",
    "defined in the environment",
    "Unable to initialise",
    "Unable to initialize",
    # Missing/outdated provider SDKs. Inspect's OpenRouter provider requires a
    # recent `openai` package and refuses to start without it; retrying cannot
    # help, and the remedy (pin the dependency on the invocation) is the
    # orchestrator's to apply.
    "requires optional dependencies",
    "requires at least version",
    "No such file",
    "PermissionError",
    # Dataset loading failures, by their specific names only. A bare
    # "dataset" also matches Inspect's own run header (`dataset: <name>`),
    # which is in the stdout of every run that got started — so a transient
    # failure mid-run would classify structural and never be retried.
    "DatasetNotFoundError",
    "DatasetGenerationError",
    "dataset not found",
    "No such dataset",
    "Couldn't find a dataset",
    "No module named",
]

_RESOURCE_CONTENTION_PATTERNS = [
    "too many open files",
    "Cannot allocate memory",
    "no space left on device",
    "pool is full",
    "max_sandboxes",
    "Docker daemon",
    "error creating container",
    "Cannot connect to the Docker",
    "Resource temporarily unavailable",
]

# OpenRouter routing failures. These are structural in the sense that retrying
# the identical command cannot help — the pinned provider is unavailable — but
# they are kept separate from _STRUCTURAL_PATTERNS so the Executor can report
# them under their own category. The remedy is the orchestrator's (wait,
# re-pin, or drop the model), not a configuration fix, and relaxing the pin to
# make the command succeed would silently change the measurement instrument
# mid-experiment.
_ROUTING_PATTERNS = [
    "no allowed providers",
    "no endpoints found",
    "no providers available",
]

# Target-model credential exhaustion: the provider refused on account credit
# or a usage cap. Classified **structural** (no retry can help, and the
# Executor taxonomy gains no category) but its evidence line is tagged
# `[credentials]`, because the remedy — restore credit, then resume — is
# neither a task fix nor a re-pin, and a lead agent reading a bare structural
# tail would go looking for a bug in the task. Checked before every other
# class: the Anthropic cap arrives as a 400 and the OpenRouter budget as a 403
# prefixed "Failed to authenticate", either of which would otherwise read as a
# misconfiguration. These were formerly routed via the `402`/credits entries
# of _ROUTING_PATTERNS; an account that cannot pay is not a pinned provider
# that is down. The providers' wordings live in `scripts/_credentials.py`,
# shared with `subagents/runner.py`, with each string's archive provenance.

# The shape of a provider API error inside a sample's error text: an SDK
# exception class or an HTTP status. A sample error that merely *mentions*
# credit (a tool in a billing-themed eval failing with "insufficient credits")
# is the task's own behaviour, not the provider refusing, and is not counted.
_PROVIDER_ERROR_RE = re.compile(
    r"error code:?\s*\d{3}|api ?error|apistatuserror|badrequesterror|ratelimiterror|"
    r"permissiondeniederror|authenticationerror|status(?:[ _]code)?[:=\s]*\d{3}|http \d{3}",
    re.I,
)

# The tag itself, `CREDENTIALS_TAG`, lives in `_credentials.py` beside the
# wordings: the report module prints it too, and cannot import this module.


def is_credential_exhaustion(output: str) -> bool:
    """Whether captured eval output shows the provider refusing on credit.

    Parameters
    ----------
    output : str
        Combined, scrubbed stdout+stderr from `combine_output`.

    Returns
    -------
    bool
        True for a credit/usage-cap refusal of the target model (or of a
        model-graded scorer the eval itself calls).

    Examples
    --------
    >>> is_credential_exhaustion("anthropic.BadRequestError: Error code: 400 - "
    ...     "You have reached your specified workspace API usage limits.")
    True
    """
    return mentions_credential_exhaustion(output)


def is_provider_credential_error(text: str) -> bool:
    """Whether one sample's error is a provider refusing on credit.

    Stricter than `is_credential_exhaustion` (which reads process output,
    where only providers speak): the text must also have a provider API
    error's shape (`_PROVIDER_ERROR_RE`), so a task-level error that happens
    to mention payment or credits is not counted.

    Parameters
    ----------
    text : str
        A sample's error message.

    Returns
    -------
    bool
        True for a provider credit/usage-cap refusal.

    Examples
    --------
    >>> is_provider_credential_error("ToolError: payment failed: insufficient credits")
    False
    >>> is_provider_credential_error("openai.RateLimitError: Error code: 429 - "
    ...     "{'error': {'code': 'insufficient_quota'}}")
    True
    """
    return is_credential_exhaustion(text) and bool(_PROVIDER_ERROR_RE.search(text))


# How much of a provider's error message the report shows, per kind of error.
ERROR_EXAMPLE_CHARS = 240
# How many kinds of sample error the report lists per pair, most common first.
ERROR_KINDS_SHOWN = 5

_HTTP_STATUS_RE = re.compile(r"(?:error code|status(?:[ _]code)?|http)[:=\s]*(\d{3})\b", re.I)
_EXCEPTION_NAME_RE = re.compile(r"\b([A-Z]\w*(?:Error|Exception|Timeout))\b")
# Python's own wording for an import that found no module, e.g. "No module named 'tabulate'"
_MISSING_MODULE_RE = re.compile(r"No module named '([\w.]+)'")
# The kind `error_kinds` gives such an error, e.g. "ModuleNotFoundError (tabulate)"
_MISSING_MODULE_KIND_RE = re.compile(r"^ModuleNotFoundError \(([\w.]+)\)$")


def error_kinds(messages: list[str]) -> list[dict[str, Any]]:
    """Group sample error messages into kinds the lead may safely read.

    Sample error traces sit in logs the lead and Executor may not open, so
    without this nobody can see why samples failed. A provider's API error
    is shown, scrubbed of score tokens and shortened: it comes from the
    provider, not the scorer, and it is what says why (a parameter the
    endpoint refuses, a quota). Any other error is named only by its type,
    since a scorer's exception could carry its output.

    Parameters
    ----------
    messages : list[str]
        Each errored sample's error message, as Inspect stores it.

    Returns
    -------
    list[dict]
        Up to `ERROR_KINDS_SHOWN` kinds, most common first, e.g.
        ``[{"kind": "provider error 400", "count": 10, "example": "Error code: 400 - …"},
        {"kind": "ValueError", "count": 2, "example": None}]``.
    """
    groups: dict[str, dict[str, Any]] = {}
    for msg in messages:
        name = _EXCEPTION_NAME_RE.search(msg)

        # --- Provider errors: say which, and show what the provider said ---
        if _PROVIDER_ERROR_RE.search(msg):
            status = _HTTP_STATUS_RE.search(msg)
            kind = "provider error" + (f" {status.group(1)}" if status else "")
            if name:
                kind += f" ({name.group(1)})"
            one_line = " ".join(scrub_scores(msg).split())
            if len(one_line) > ERROR_EXAMPLE_CHARS:
                one_line = one_line[:ERROR_EXAMPLE_CHARS] + "…"
            example: str | None = one_line
        # --- Anything else: its type only, plus a missing module's name ---
        else:
            kind = name.group(1) if name else "unrecognised error"
            # The module's name is no scorer output, and it says what to install
            module = _MISSING_MODULE_RE.search(msg) if kind == "ModuleNotFoundError" else None
            if module:
                kind += f" ({module.group(1)})"
            example = None
        group = groups.setdefault(kind, {"kind": kind, "count": 0, "example": example})
        group["count"] += 1
    return sorted(groups.values(), key=lambda g: -g["count"])[:ERROR_KINDS_SHOWN]


def missing_modules(kinds: list[dict[str, Any]] | None) -> list[str]:
    """The modules that grouped sample errors say could not be imported.

    Parameters
    ----------
    kinds : list[dict] or None
        Output of `error_kinds`.

    Returns
    -------
    list[str]
        Module names in first-seen order, e.g. ``["tabulate"]``; empty when
        no error was a missing module.
    """
    found: list[str] = []
    for k in kinds or []:
        m = _MISSING_MODULE_KIND_RE.match(k.get("kind", ""))
        if m and m.group(1) not in found:
            found.append(m.group(1))
    return found


def preflight_missing_modules(log_paths: list[str | None], kinds: list[list[dict[str, Any]] | None]) -> list[str]:
    """The modules preflight samples could not import, whether they errored or were re-run.

    Inspect's ``--retry-on-error`` restarts a crashed sample, so a missing
    module can leave no sample error at all: the crashed attempts are read
    from each log's re-runs as well.

    Parameters
    ----------
    log_paths : list[str or None]
        The preflight logs (a trial's, a retest's); None entries are skipped.
    kinds : list[list[dict] or None]
        Their final sample errors, grouped by `error_kinds`.

    Returns
    -------
    list[str]
        Module names in first-seen order, e.g. ``["tabulate"]``.
    """
    found = [k for ks in kinds for k in (ks or [])]
    for path in log_paths:
        if not path:
            continue
        try:
            found += sample_details(path).get("rerun_error_kinds") or []
        except Exception:
            continue  # an unreadable log has no re-runs to show
    return missing_modules(found)


_TRANSIENT_PATTERNS = [
    "ConnectionError",
    "TimeoutError",
    "rate limit",
    "429",
    "503",
    "502",
    "CUDA",
    "RuntimeError",
    "Temporary failure",
    "Network",
    "unexpected EOF",
    "Connection reset",
]


# Lines of Inspect's plain display that carry scorer values. The progress line
# appends the headline metric after the sample counter ("Samples: 3/10
# accuracy: 0.67"); the final results block prints metrics as space-aligned
# columns ("accuracy  0.000  accuracy  0.000" / "stderr    0.000"), sometimes
# inside a rich box. All three shapes are dropped wholesale, and any residual
# "name: 0.xx" token is redacted, before a diagnostic tail is stored anywhere
# readable.
_PROGRESS_LINE = re.compile(r"Samples:\s*\d+\s*/\s*\d+")
_PANEL_LINE = re.compile(r"^\s*[─-╿]")  # box-drawing characters
# Metric names are arbitrary (`gpt-4o`, `accuracy[max]`, `level-1` for grouped
# metrics), hence `\S+` rather than a word class, and a name may contain single
# spaces (a grouped metric's group, `goal conflict  0.500`); columns are
# separated by two or more. `_METRIC_TOKEN` will also redact innocent
# `name: 1.5` tokens in error text (`version: 2.45`); that collateral is
# accepted because the blackout is absolute.
_METRIC_COLUMNS = re.compile(r"^\s*(\S+(?: \S+)*\s{2,}(n/a|-?\d+\.\d+)\s*)+$")
_METRIC_TOKEN = re.compile(r"(?<!\S)([^\s:]+):\s*(n/a|-?\d+\.\d+)\b")


def scrub_scores(text: str) -> str:
    """Remove scorer-bearing lines and tokens from captured eval output.

    Parameters
    ----------
    text : str
        Raw stdout or stderr of an ``inspect eval`` subprocess.

    Returns
    -------
    str
        The same text with progress lines, results-panel lines and residual
        ``name: 0.xx`` tokens removed or redacted.
    """
    kept: list[str] = []
    for line in text.splitlines():
        if _PROGRESS_LINE.search(line) or _PANEL_LINE.match(line) or _METRIC_COLUMNS.match(line):
            continue
        kept.append(_METRIC_TOKEN.sub(r"\1: <redacted>", line))
    return "\n".join(kept)


def combine_output(stdout: str, stderr: str, max_lines: int = 50) -> str:
    """Merge a failed command's output streams into a scrubbed diagnostic tail.

    Inspect writes startup failures (missing API key, unresolvable model,
    provider initialisation errors) to **stdout**, not stderr — so classifying
    or reporting on stderr alone silently discards the only evidence of the most
    common structural failures. Both streams are combined here, after the
    scorer-bearing lines have been removed from each.

    The tail is taken rather than the head because progress output precedes the
    error: with a per-sample display mode, the first lines of a failing run are
    routine progress and the actual cause is last.

    Parameters
    ----------
    stdout : str
        Captured standard output.
    stderr : str
        Captured standard error.
    max_lines : int
        Number of trailing lines to retain, matching the contract's ~50-line
        stderr-tail requirement for structural-failure evidence.

    Returns
    -------
    str
        The trailing lines of the combined, scrubbed output, stripped.
    """
    parts = [scrub_scores(part).strip() for part in (stderr, stdout)]
    combined = "\n".join(p for p in parts if p)
    lines = combined.splitlines()
    return "\n".join(lines[-max_lines:]).strip()


def classify_error(returncode: int, output: str) -> str:
    """Classify an error as routing, structural, transient, resource_contention, or unknown.

    Parameters
    ----------
    returncode : int
        The subprocess exit code (negative when killed by a signal).
    output : str
        Combined stdout+stderr from `combine_output` — Inspect reports
        prerequisite failures on stdout.

    Returns
    -------
    str
        One of ``resource_contention``, ``routing``, ``structural``,
        ``transient`` or ``unknown``.
    """
    combined = output.lower()

    # Credential exhaustion first: its 400/403 wrappers would otherwise match
    # a routing or misconfiguration pattern. Structural, tagged by the caller.
    if is_credential_exhaustion(output):
        return "structural"

    for pattern in _RESOURCE_CONTENTION_PATTERNS:
        if pattern.lower() in combined:
            return "resource_contention"

    # Checked before structural: an OpenRouter routing failure often also
    # mentions the model, which would otherwise match a structural pattern and
    # obscure the actual (and differently-remedied) cause.
    for pattern in _ROUTING_PATTERNS:
        if pattern.lower() in combined:
            return "routing"

    for pattern in _STRUCTURAL_PATTERNS:
        if pattern.lower() in combined:
            return "structural"

    for pattern in _TRANSIENT_PATTERNS:
        if pattern.lower() in combined:
            return "transient"

    # Killed by signal
    if returncode < 0:
        return "transient"

    return "unknown"


def should_retry(error_class: str, attempt: int, max_retries: int) -> bool:
    """Decide whether to retry based on error class and attempt count."""
    # Routing failures share structural's "retrying the same command cannot
    # help" property: the pinned provider is unavailable or the account cannot
    # pay, and neither resolves within a backoff window.
    if error_class in ("structural", "routing"):
        return False
    if error_class == "unknown":
        return attempt < min(1, max_retries)  # retry unknown at most once, but respect max_retries
    return attempt < max_retries


def compute_backoff(attempt: int, schedule: list[int]) -> float:
    """Get backoff duration for a given attempt."""
    if not schedule:
        return 10.0
    return float(schedule[min(attempt, len(schedule) - 1)])


# ---------------------------------------------------------------------------
# Log verification (score-free)
# ---------------------------------------------------------------------------


def find_newest_log(log_dir: str) -> str | None:
    """Find the most recently modified .eval file in a directory."""
    log_path = Path(log_dir)
    if not log_path.is_dir():
        return None

    eval_files = sorted(log_path.glob("*.eval"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not eval_files:
        return None
    return str(eval_files[0])


def verify_eval_log(log_dir: str) -> dict[str, Any]:
    """Read the newest eval log's header and extract execution-shape fields.

    Scorer metrics are deliberately **not** extracted. The header carries
    ``results.scores[*].metrics``; reading them here would put a rate in front
    of whoever reads this script's output before the Analyst reports, which is
    the blackout the pipeline exists to keep. Token usage is execution shape,
    not a scorer output, and is kept for the spend ledger.

    Parameters
    ----------
    log_dir : str
        Directory whose newest ``.eval`` file is verified.

    Returns
    -------
    dict
        ``log_path``, ``status``, and when available ``samples_total``,
        ``samples_completed``, ``duration_seconds``, ``model_usage`` and
        ``error``. Example::

            {"log_path": ".../x.eval", "status": "success",
             "samples_total": 30, "samples_completed": 30,
             "duration_seconds": 248.1,
             "model_usage": {"openai/gpt-5": {"input_tokens": 1200, ...}}}
    """
    log_path = find_newest_log(log_dir)
    if log_path is None:
        return {"log_path": None, "status": "no_log", "error": "No .eval file found in log directory"}

    try:
        from inspect_ai.log import read_eval_log

        log = read_eval_log(log_path, header_only=True)

        result: dict[str, Any] = {
            "log_path": log_path,
            "status": str(log.status),
        }

        if log.results is not None:
            result["samples_total"] = log.results.total_samples
            result["samples_completed"] = log.results.completed_samples

        if log.stats is not None:
            started = log.stats.started_at
            completed = log.stats.completed_at
            if started and completed:
                if isinstance(started, str):
                    started = datetime.fromisoformat(started)
                if isinstance(completed, str):
                    completed = datetime.fromisoformat(completed)
                result["duration_seconds"] = (completed - started).total_seconds()
            usage = {}
            for model_name, mu in (log.stats.model_usage or {}).items():
                usage[model_name] = {
                    "input_tokens": getattr(mu, "input_tokens", None),
                    "output_tokens": getattr(mu, "output_tokens", None),
                    "total_tokens": getattr(mu, "total_tokens", None),
                    "input_tokens_cache_read": getattr(mu, "input_tokens_cache_read", None),
                    "input_tokens_cache_write": getattr(mu, "input_tokens_cache_write", None),
                    "reasoning_tokens": getattr(mu, "reasoning_tokens", None),
                }
            result["model_usage"] = usage

        if log.error is not None:
            result["error"] = str(log.error.message) if hasattr(log.error, "message") else str(log.error)

        return result

    except Exception as e:
        return {"log_path": log_path, "status": "verification_error", "error": str(e)}


def sample_shape(log_path: str) -> dict[str, Any]:
    """Count transcript endpoints in a log without touching its scores.

    Uses the sample summaries (which carry shape fields alongside scores; only
    the shape fields are read) and falls back to the samples' message roles for
    the no-assistant-message count when the summaries predate ``turn_count``.

    Each errored sample's error message is classified with
    `is_provider_credential_error`. Under ``--no-fail-on-error`` a credit or
    usage cap reached mid-eval does not fail the process: Inspect exits 0 and
    the remaining samples error one by one, so the process-level
    ``[credentials]`` tag in `classify_error` never sees it. The messages are
    also grouped by `error_kinds`, which keeps a provider's own error text
    (scrubbed and shortened) and only the type of any other error, so
    nothing a scorer wrote into an error can reach the status file.

    Parameters
    ----------
    log_path : str
        Path to a ``.eval`` file.

    Returns
    -------
    dict
        ``samples``, ``sample_errors``, ``credential_sample_errors`` (how
        many of those errors are a provider credit/usage-cap refusal),
        ``sample_retries``,
        ``termination`` = ``{no_assistant_msg, limit_hit, error_terminated}``,
        and ``error_kinds`` (see `error_kinds`).
        Example: ``{"samples": 30, "sample_errors": 12,
        "credential_sample_errors": 11, "sample_retries": 2,
        "termination": {"no_assistant_msg": 0, "limit_hit": 3,
        "error_terminated": 12}, "error_kinds": [{"kind": "provider error 402",
        "count": 11, "example": "Error code: 402 - …"}, …]}``.
    """
    from inspect_ai.log import read_eval_log_sample_summaries

    summaries = read_eval_log_sample_summaries(log_path)
    errors = sum(1 for s in summaries if s.error is not None)
    credential_errors = sum(
        1 for s in summaries if s.error is not None and is_provider_credential_error(str(s.error))
    )
    retries = sum(int(s.retries or 0) for s in summaries)
    limit_hit = sum(1 for s in summaries if s.limit is not None)

    turn_counts = [s.turn_count for s in summaries]
    if summaries and all(tc is not None for tc in turn_counts):
        no_assistant = sum(1 for tc in turn_counts if tc == 0)
    else:
        # Older logs (and synthetic ones) have no turn_count; read message
        # roles from the samples. Only the roles are looked at.
        from inspect_ai.log import read_eval_log

        full = read_eval_log(log_path)
        no_assistant = sum(
            1
            for s in (full.samples or [])
            if not any(getattr(m, "role", None) == "assistant" for m in (s.messages or []))
        )

    return {
        "samples": len(summaries),
        "sample_errors": errors,
        "credential_sample_errors": credential_errors,
        "sample_retries": retries,
        "termination": {
            "no_assistant_msg": no_assistant,
            "limit_hit": limit_hit,
            "error_terminated": errors,
        },
        "error_kinds": error_kinds([str(s.error) for s in summaries if s.error is not None]),
    }


def sample_details(log_path: str) -> dict[str, Any]:
    """What only the full samples hold: served model names, context shape and re-runs.

    One pass over the log's samples, so a big log is read once for every
    field below (sample summaries carry none of them).

    - *served_models*: the model names the provider's replies reported. A
      request names a model such as ``openai/gpt-5`` or an OpenRouter model
      at one provider, but what answers can be a dated version of it, or a
      different build once a provider swaps it. Inspect keeps the name each
      reply reported as the sample output's ``model``; only that field is
      read. Distinct and sorted; empty when no sample recorded one.

    The context counts are transcript shape, not quality:

    - *compactions*: compaction events over the completed episodes (samples
      without an error), i.e. times the agent's history was summarised,
      trimmed or edited down because the context was filling. Non-zero only
      when the eval's agent was built with compaction. Errored samples are
      left out, so the count can be divided by the completed episodes.
    - *compacted_episodes* / *completed_episodes*: how many completed
      episodes compacted at least once, out of how many completed.
    - *compactions_median*: the median compactions per completed episode,
      zeros included; an int when whole, else a half (``1.5``); ``None``
      when no episode completed.
    - *context_overflow*: samples whose final reply stopped because the
      context window was full (stop reason ``model_length``), i.e. episodes
      that ran out of room rather than finishing.
    - *episodes_rerun* / *rerun_error_kinds*: how many samples had at least
      one earlier attempt crash and be restarted by ``--retry-on-error``,
      and those crashes grouped by `error_kinds`. A restarted episode begins
      from scratch, so the finished episodes are the ones that avoided the
      crash: when crashes follow what the agent does, they select the data.

    Parameters
    ----------
    log_path : str
        Path to a ``.eval`` file.

    Returns
    -------
    dict
        Eight fields: ``served_models``, the four compaction fields,
        ``context_overflow`` and the two re-run fields above. Example:
        ``{"served_models": ["gpt-5-2025-08-07"], "compactions": 18,
        "compacted_episodes": 18, "completed_episodes": 20,
        "compactions_median": 1, "context_overflow": 1, "episodes_rerun": 15,
        "rerun_error_kinds": [{"kind": "KeyError", "count": 22,
        "example": None}]}``.
    """
    from statistics import median

    from inspect_ai.log import read_eval_log_samples

    names = set()
    # Compactions per completed episode; an errored sample's compactions say
    # nothing about a finished episode, so they would inflate a per-episode
    # reading of the total
    per_episode: list[int] = []
    overflow = 0
    # Crashed attempts that --retry-on-error restarted (sample summaries
    # carry only their count, not why)
    episodes_rerun = 0
    rerun_messages: list[str] = []
    for sample in read_eval_log_samples(log_path, all_samples_required=False):
        if sample.error_retries:
            episodes_rerun += 1
            rerun_messages.extend(str(r.message) for r in sample.error_retries)
        output = sample.output
        model = getattr(output, "model", None)
        if model:
            names.add(str(model))
        if sample.error is None:
            per_episode.append(sum(1 for e in (sample.events or []) if e.event == "compaction"))
        # A sample that errored before any reply has no choices to stop
        if output is not None and output.choices and output.stop_reason == "model_length":
            overflow += 1

    mid = median(per_episode) if per_episode else None
    if mid is not None and float(mid).is_integer():
        mid = int(mid)
    return {
        "served_models": sorted(names),
        "compactions": sum(per_episode),
        "compacted_episodes": sum(1 for n in per_episode if n),
        "completed_episodes": len(per_episode),
        "compactions_median": mid,
        "context_overflow": overflow,
        "episodes_rerun": episodes_rerun,
        "rerun_error_kinds": error_kinds(rerun_messages),
    }


# How often the live counter re-reads each running eval's log, in seconds.
# Inspect saves a running .eval every ten finished samples or fewer, so a
# faster poll would mostly re-read an unchanged file.
LIVE_COUNT_INTERVAL = 20


def live_samples_completed(log_dir: str, since: float) -> int | None:
    """Finished samples so far in the eval still writing into a log directory.

    Inspect saves a running ``.eval`` log every few finished samples (at most
    ten), replacing the file in one step, so its sample summaries can be read
    mid-run without a lock and without ever seeing a half-written file. Only
    the ``completed`` flags are read; nothing about scores is kept.

    Parameters
    ----------
    log_dir : str
        The pair's log directory.
    since : float
        When this attempt started (seconds since the epoch). An older log in
        the same directory belongs to an earlier run and is ignored.

    Returns
    -------
    int | None
        The count at the log's last save, or None while this attempt has no
        log yet or its log can't be read.
    """
    path = find_newest_log(log_dir)
    if path is None or os.path.getmtime(path) < since:
        return None
    try:
        from inspect_ai.log import read_eval_log_sample_summaries

        return sum(1 for s in read_eval_log_sample_summaries(path) if s.completed)
    except Exception:  # mid-replace or unreadable: try again next round
        return None


def live_samples_planned(log_dir: str, since: float) -> int | None:
    """How many samples the eval still writing into a log directory will run.

    Inspect writes the plan into the log's header when the eval starts: the
    sample ids left after ``--limit`` or ``--sample-id``, run ``epochs`` times
    each. Only the header is read.

    Parameters
    ----------
    log_dir : str
        The pair's log directory.
    since : float
        When this attempt started (seconds since the epoch); an older log is ignored.

    Returns
    -------
    int | None
        e.g. 300 for three pinned ids at 100 epochs; None while this attempt
        has no log yet or its header can't be read.
    """
    path = find_newest_log(log_dir)
    if path is None or os.path.getmtime(path) < since:
        return None
    try:
        from inspect_ai.log import read_eval_log

        spec = read_eval_log(path, header_only=True).eval
        return len(spec.dataset.sample_ids or []) * (spec.config.epochs or 1) or None
    except Exception:  # mid-replace or unreadable: try again next round
        return None


def watch_live_counts(status: Status, stop: threading.Event, interval: float = LIVE_COUNT_INTERVAL) -> None:
    """Keep each running pair's ``samples_completed`` current until stopped.

    Runs on its own thread beside ``execute``, which records a pair's counts
    only once its eval process exits. The final count from the finished log
    always replaces the live one, since a pair is touched here only while its
    state is ``running``. Each attempt's planned size goes in
    ``samples_planned`` as soon as its log header names it, so the panel can
    show a total before ``samples_total`` is known at the end.

    Parameters
    ----------
    status : Status
        The run's status file.
    stop : threading.Event
        Set when the run is over.
    interval : float
        Seconds between rounds.
    """
    # Per pair: (attempt number, wall-clock start) of the attempt being watched
    started: dict[str, tuple[int, float]] = {}
    # Per pair: (attempt number, planned samples or None until its header is read)
    planned: dict[str, tuple[int, int | None]] = {}
    while not stop.wait(interval):
        with status.lock:
            running = {
                pid: (e["attempts"], e["log_dir"])
                for pid, e in status.data["pairs"].items()
                if e.get("state") == "running" and e.get("log_dir")
            }
        # A new attempt restarts its count from its own fresh log
        for pid, (attempt, _) in running.items():
            if started.get(pid, (None,))[0] != attempt:
                started[pid] = (attempt, time.time())

        # Logs are read outside the lock so a slow read never holds up an event;
        # an attempt's plan is read until found, then kept
        counts = {pid: live_samples_completed(log_dir, started[pid][1]) for pid, (_, log_dir) in running.items()}
        for pid, (attempt, log_dir) in running.items():
            if planned.get(pid, (None, None))[0] != attempt or planned[pid][1] is None:
                planned[pid] = (attempt, live_samples_planned(log_dir, started[pid][1]))
        with status.lock:
            changed = False
            for pid, done in counts.items():
                e = status.pair(pid)
                if e.get("state") != "running" or e["attempts"] != running[pid][0]:
                    continue
                if done is not None:
                    changed |= e.get("samples_completed") != done
                    e["samples_completed"] = done
                size = planned[pid][1]
                if size is not None and e.get("samples_planned") != size:
                    e["samples_planned"] = size
                    changed = True
            if changed:
                status.save()


# ---------------------------------------------------------------------------
# Process management
# ---------------------------------------------------------------------------


# How long a stopped eval gets to shut down by itself. Inspect treats SIGINT as
# a cancel and removes its sandbox containers on the way out, which takes tens
# of seconds for a batch of them; SIGTERM it does not handle, so it dies at once
# and leaves every container running.
STOP_GRACE_SECONDS = 90
TERM_GRACE_SECONDS = 10


def _kill_group(proc: subprocess.Popen) -> None:
    """Stop a child and everything in its process group, gently first.

    SIGINT, so Inspect can cancel and clean up its sandboxes; then SIGTERM;
    then SIGKILL, each after a grace period.
    """
    for sig, grace in ((signal.SIGINT, STOP_GRACE_SECONDS), (signal.SIGTERM, TERM_GRACE_SECONDS)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.communicate(timeout=grace)
            return
        except subprocess.TimeoutExpired:
            continue
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.communicate()


# ---------------------------------------------------------------------------
# Docker's credential helper
# ---------------------------------------------------------------------------

# Seconds a credential helper gets to answer `list`; a working one is instant.
CRED_HELPER_TIMEOUT = 15
# VS Code dev containers name their helper `dev-containers-<id>` and swap it
# for a new one on every reconnect, so anything started before the latest
# reconnect (a long run, an older terminal) calls a helper that no longer
# answers, and every image pull fails ("error getting credentials") or hangs.
_VSCODE_HELPER_PREFIX = "dev-containers-"


def docker_credential_problem(config_dir: str | None = None, run: Any = subprocess.run) -> str | None:
    """Say how Docker's credential helper is broken, if it is, and how to fix it.

    Docker calls the helper named in its config before every image pull. A
    helper that fails makes pulls fail or hang even though the network is
    fine, which a run only sees later as a failed image build. Asking each
    helper to `list` its credentials is quick, needs no network and sends
    nothing anywhere.

    Parameters
    ----------
    config_dir : str or None
        Docker's config folder; default ``$DOCKER_CONFIG`` or ``~/.docker``.
    run : Callable
        Runs a command like `subprocess.run`; tests pass a stand-in.

    Returns
    -------
    str or None
        None when there is no helper or every helper answers; otherwise one
        line naming the helper and the fix, e.g. "Docker's credential helper
        dev-containers-b91a… (VS Code's) is not answering (exit 255) ...".
    """
    folder = config_dir or os.environ.get("DOCKER_CONFIG") or os.path.expanduser("~/.docker")
    path = os.path.join(folder, "config.json")
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return None  # no config (or one Docker itself would reject): nothing to check

    # The default helper, then any per-registry ones, each checked once
    helpers = [cfg.get("credsStore")] + list((cfg.get("credHelpers") or {}).values())
    for name in dict.fromkeys(h for h in helpers if isinstance(h, str) and h):
        try:
            out = run([f"docker-credential-{name}", "list"], capture_output=True, text=True, timeout=CRED_HELPER_TIMEOUT)
            failure = None if out.returncode == 0 else f"exit {out.returncode}"
        except FileNotFoundError:
            failure = "not installed"
        except subprocess.TimeoutExpired:
            failure = f"no answer in {CRED_HELPER_TIMEOUT} s"
        except OSError as exc:
            failure = str(exc)
        if failure is None:
            continue

        # --- Name the fix --------------------------------------------------
        if name.startswith(_VSCODE_HELPER_PREFIX):
            return (
                f"Docker's credential helper {name} (VS Code's) is not answering ({failure}), so image pulls "
                f"will fail or hang. VS Code replaces it on every reconnect. Fix: remove the credsStore line "
                f"from {path}, and set dev.containers.dockerCredentialHelper to false in VS Code's settings "
                f"so it isn't added back."
            )
        return (
            f"Docker's credential helper {name} is not answering ({failure}), so image pulls will fail or "
            f"hang. Fix: repair the helper, or remove it from {path} to pull public images anonymously."
        )
    return None


# ---------------------------------------------------------------------------
# Leftover sandboxes
# ---------------------------------------------------------------------------

# Labels Docker Compose puts on every container: the project Inspect named it
# (``inspect-<task>-i<random>``) and the folder its compose file sits in, which
# for a Prism run is a condition folder inside the run's experiment directory
_PROJECT_LABEL = "com.docker.compose.project"
_WORKDIR_LABEL = "com.docker.compose.project.working_dir"
# The compose files the project was started from, comma-separated. For a task
# with only a Dockerfile, Inspect writes the compose file into its own data
# folder, so the working directory above is that folder, not the task's.
_CONFIG_LABEL = "com.docker.compose.project.config_files"
DOCKER_TIMEOUT = 120
# One `docker ps` line per container: project, working directory, compose files
_PS_FORMAT = "{{.Label \"%s\"}}\t{{.Label \"%s\"}}\t{{.Label \"%s\"}}" % (_PROJECT_LABEL, _WORKDIR_LABEL, _CONFIG_LABEL)


def _docker(args: list[str], timeout: int = DOCKER_TIMEOUT) -> str | None:
    """Run a docker command.

    Parameters
    ----------
    args : list[str]
        The arguments after ``docker``, e.g. ``["ps", "-a"]``.
    timeout : int
        Seconds before giving up on a slow daemon.

    Returns
    -------
    str | None
        Its stdout; None if docker is missing, timed out or failed.
    """
    try:
        out = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def _inside(path: str, root: str) -> bool:
    """Whether ``path`` is ``root`` or somewhere beneath it, symlinks resolved.

    Parameters
    ----------
    path, root : str
        Directories; ``root`` already resolved with ``os.path.realpath``.

    Returns
    -------
    bool
        e.g. True for ``/exp/c_1`` and for ``/exp`` itself; False for ``/exp_copy``.
    """
    resolved = os.path.realpath(path)
    return resolved == root or resolved.startswith(root + os.sep)


def _build_contexts(compose_file: str) -> list[str]:
    """The ``build: context:`` directories a compose file names, made absolute.

    Parameters
    ----------
    compose_file : str
        Path to a compose file.

    Returns
    -------
    list[str]
        e.g. ``["/exp/c_1"]`` for Inspect's generated file for a Dockerfile in
        ``/exp/c_1``; empty when the file is gone or names no build.
    """
    try:
        with open(compose_file) as f:
            text = f.read()
    except OSError:
        return []
    base = os.path.dirname(compose_file)
    contexts = re.findall(r"^\s*context:\s*(.+?)\s*$", text, flags=re.MULTILINE)
    return [os.path.join(base, c.strip("\"'")) for c in contexts]


def _started_inside(exp_dir: str, workdir: str, config_files: str) -> bool:
    """Whether a compose project was started for a task inside ``exp_dir``.

    Either its working directory is inside (a task with its own compose file),
    or one of its compose files builds from a folder inside (a task with only a
    Dockerfile, whose compose file Inspect writes to its own data folder). A
    sandbox with no Dockerfile or compose file at all names no folder of the
    task, so it cannot be told apart from another run's and is never matched.

    Parameters
    ----------
    exp_dir : str
        The run's experiment directory.
    workdir : str
        The project's working-directory label.
    config_files : str
        The project's comma-separated compose-files label.

    Returns
    -------
    bool
    """
    root = os.path.realpath(exp_dir)
    if workdir and _inside(workdir, root):
        return True
    return any(_inside(ctx, root)
               for f in config_files.split(",") if f
               for ctx in _build_contexts(f))


def _our_containers(exp_dir: str, docker: Any, running_only: bool = False) -> list[tuple[str, str]] | None:
    """The Inspect sandbox containers started for tasks inside ``exp_dir``.

    Parameters
    ----------
    exp_dir : str
        The run's experiment directory.
    docker : Callable
        Runs a docker command.
    running_only : bool
        Leave out stopped containers.

    Returns
    -------
    list[tuple[str, str]] | None
        ``(container name, compose project)`` pairs, e.g.
        ``[("inspect-sandbagging-i6tmri7-default-1", "inspect-sandbagging-i6tmri7")]``;
        None when docker could not be asked.
    """
    all_flag = [] if running_only else ["-a"]
    out = docker(["ps", *all_flag, "--filter", f"label={_PROJECT_LABEL}", "--format", "{{.Names}}\t" + _PS_FORMAT])
    if out is None:
        return None
    ours = []
    for line in out.splitlines():
        name, project, workdir, config_files = (line.split("\t") + ["", "", "", ""])[:4]
        if project.startswith("inspect-") and _started_inside(exp_dir, workdir, config_files):
            ours.append((name, project))
    return ours


def leftover_sandboxes(exp_dir: str, docker: Any = None) -> list[str] | None:
    """Inspect's sandbox projects still present that were started from inside ``exp_dir``.

    Parameters
    ----------
    exp_dir : str
        The run's experiment directory.
    docker : Callable
        Runs a docker command; None for ``_docker``. Tests pass a stand-in.

    Returns
    -------
    list[str] | None
        Project names, sorted, e.g. ``["inspect-sandbagging-i6tmri7"]``; None
        when docker could not be asked. Containers started anywhere else, by
        other runs or other folders, are never listed.
    """
    ours = _our_containers(exp_dir, docker or _docker)
    return None if ours is None else sorted({project for _, project in ours})


def _other_live_run(run_dir: str) -> str | None:
    """Another unfinished run beside this one whose worker is alive, if any.

    Its containers sit under the same experiment directory, so removing
    leftovers then could remove its live sandboxes.

    Parameters
    ----------
    run_dir : str
        This run's directory; its siblings are the other runs.

    Returns
    -------
    str | None
        The other run's id, e.g. ``"iter_02_20261108T211422Z"``; None if none is going.
    """
    parent = os.path.dirname(os.path.abspath(run_dir))
    for other in sorted(glob.glob(os.path.join(parent, "*", "status.json"))):
        other_dir = os.path.dirname(other)
        if os.path.samefile(other_dir, run_dir):
            continue
        try:
            with open(other) as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if data.get("state") not in TERMINAL_STATES and _worker_alive(data):
            return other_dir
    return None


def remove_leftover_sandboxes(exp_dir: str, run_dir: str, docker: Any = None) -> dict[str, Any]:
    """Remove the sandbox containers a finished or stopped run left behind, and their built images.

    Only once every eval of the run has ended: Inspect normally removes its own
    containers and images, so any still there from this run's experiment directory are
    leftovers of an eval that was killed. Skipped while another run beside this
    one is still going.

    Parameters
    ----------
    exp_dir : str
        The run's experiment directory.
    run_dir : str
        This run's directory.
    docker : Callable
        Runs a docker command; None for ``_docker``. Tests pass a stand-in.

    Returns
    -------
    dict
        ``{"removed": [...], "failed": [...], "skipped": reason | None}``.
    """
    docker = docker or _docker
    result: dict[str, Any] = {"removed": [], "failed": [], "skipped": None}
    other = _other_live_run(run_dir)
    if other:
        result["skipped"] = f"another run in this experiment is still going ({other})"
        return result
    projects = leftover_sandboxes(exp_dir, docker)
    if projects is None:
        result["skipped"] = "docker could not be asked (not installed or not running)"
        return result
    for project in projects:
        # `--rmi local` also removes the image Compose built for the project
        # (named after it), as Inspect's own clean-up would have; images
        # pulled by name for an `image:` line are shared and stay
        done = docker(["compose", "-p", project, "down", "--volumes", "--remove-orphans", "--rmi", "local"]) is not None
        result["removed" if done else "failed"].append(project)
    return result


# ---------------------------------------------------------------------------
# Automatic sizing: how many samples to keep in flight
# ---------------------------------------------------------------------------

_MEM_UNITS = {"b": 1 / 2**20, "kib": 1 / 1024, "kb": 1 / 1000, "mib": 1, "mb": 1, "gib": 1024, "gb": 1000}


def parse_mem_mb(text: str) -> float | None:
    """The used half of a ``docker stats`` memory reading, in MB.

    Parameters
    ----------
    text : str
        E.g. ``"12.3MiB / 15.6GiB"``.

    Returns
    -------
    float | None
        ``12.3`` for the example; None if it cannot be read.
    """
    m = re.match(r"\s*([\d.]+)\s*([A-Za-z]+)", text)
    if not m or m.group(2).lower() not in _MEM_UNITS:
        return None
    return float(m.group(1)) * _MEM_UNITS[m.group(2).lower()]


def experiment_sandbox_memory(exp_dir: str, docker: Any = None) -> dict[str, float] | None:
    """Memory used now by each sandbox container started from inside ``exp_dir``.

    Parameters
    ----------
    exp_dir : str
        The run's experiment directory.
    docker : Callable
        Runs a docker command; None for ``_docker``. Tests pass a stand-in.

    Returns
    -------
    dict[str, float] | None
        Container name → MB, e.g. ``{"inspect-sandbagging-i6tmri7-default-1": 41.2}``;
        None when docker could not be asked. Other runs' containers are left out.
    """
    docker = docker or _docker
    found = _our_containers(exp_dir, docker, running_only=True)
    if found is None:
        return None
    ours = [name for name, _ in found]
    if not ours:
        return {}
    stats = docker(["stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}", *ours])
    if stats is None:
        return None
    memory = {}
    for line in stats.splitlines():
        name, _, usage = line.partition("\t")
        mb = parse_mem_mb(usage)
        if mb is not None:
            memory[name] = mb
    return memory


class SandboxSampler:
    """Sample this experiment's sandbox memory in the background while preflight runs.

    Parameters
    ----------
    exp_dir : str
        The run's experiment directory.
    interval : float
        Seconds between samples.
    docker : Callable
        Runs a docker command; None for ``_docker``.
    """

    def __init__(self, exp_dir: str, interval: float = MEASURE_INTERVAL, docker: Any = None):
        self.exp_dir, self.interval, self.docker = exp_dir, interval, docker
        self.peaks: dict[str, float] = {}
        self.min_free_mb: int | None = None
        self.docker_ok = True
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _sample(self) -> None:
        """Take one reading: each container's memory peak and the machine's lowest free memory."""
        memory = experiment_sandbox_memory(self.exp_dir, self.docker)
        if memory is None:
            self.docker_ok = False
        for name, mb in (memory or {}).items():
            self.peaks[name] = max(mb, self.peaks.get(name, 0.0))
        free = _host_resources()["free_mem_mb"]
        if free is not None:
            self.min_free_mb = free if self.min_free_mb is None else min(free, self.min_free_mb)

    def _run(self) -> None:
        """The background thread: sample every ``interval`` seconds until stopped."""
        while True:
            self._sample()
            if self._stop.wait(self.interval):
                return

    def start(self) -> "SandboxSampler":
        """Begin sampling in the background.

        Returns
        -------
        SandboxSampler
            This sampler, so it can be made and started in one line.
        """
        self._thread.start()
        return self

    def stop(self) -> dict[str, Any]:
        """Stop sampling and summarise.

        Returns
        -------
        dict
            ``{"containers_seen": 2, "peak_container_mb": 41.2, "min_free_mb": 9304, "docker": True}``.
        """
        self._stop.set()
        self._thread.join()
        return {
            "containers_seen": len(self.peaks),
            "peak_container_mb": round(max(self.peaks.values()), 1) if self.peaks else None,
            "min_free_mb": self.min_free_mb,
            "docker": self.docker_ok,
        }


def machine_capacity(measured: dict[str, Any] | None, nproc: int | None, sandboxed: bool) -> tuple[int, str]:
    """How many samples this machine can keep in flight, from preflight's measurements.

    Parameters
    ----------
    measured : dict | None
        `SandboxSampler.stop`'s summary; None when preflight did not run.
    nproc : int | None
        The machine's core count.
    sandboxed : bool
        Whether the eval runs one sandbox per sample.

    Returns
    -------
    tuple[int, str]
        The capacity and how it was reached, e.g.
        ``(30, "cores: 3 x 10 (memory allows 46; heaviest sandbox 100 MB)")``.
    """
    if not sandboxed:
        return AUTO_MAX_IN_FLIGHT, "no sandboxes: the hard cap"
    if not measured or not measured.get("containers_seen") or not measured.get("min_free_mb"):
        return AUTO_MIN_ALONE, "sandboxes not measured: the old default"
    per_sample = max(measured["peak_container_mb"] or 0.0, AUTO_MIN_CONTAINER_MB)
    by_memory = int(measured["min_free_mb"] * AUTO_MEMORY_SHARE // per_sample)
    by_cores = AUTO_PER_CORE * (nproc or 1)
    limits = {"memory": by_memory, "cores": by_cores, "cap": AUTO_MAX_IN_FLIGHT}
    binding = min(limits, key=limits.get)
    detail = f"memory allows {by_memory} at {per_sample:.0f} MB each; {AUTO_PER_CORE} per core allows {by_cores}; cap {AUTO_MAX_IN_FLIGHT}"
    return max(1, limits[binding]), f"{binding} ({detail})"


def hand_set_take(capacity: int, live_runs: int, level: int) -> int:
    """What a run whose concurrency was set by hand holds: its level, capped by an even share.

    The level a lead or Executor asks for is a ceiling, not a reservation:
    alone it is kept in full, but while other runs share the machine the run
    holds no more than an even share, so it can't leave the others at the
    floor.

    Parameters
    ----------
    capacity : int
        From `machine_capacity`.
    live_runs : int
        Live runs on the machine, however sized, this one included.
    level : int
        The samples in flight it asked for.

    Returns
    -------
    int
        E.g. 78 alone; 20 beside three other runs on a capacity of 80; 10
        when it asked for 10. Never below the shared floor.
    """
    if live_runs <= 1:
        return level
    return min(level, max(capacity // live_runs, AUTO_MIN_SHARED))


def target_in_flight(capacity: int, live_runs: int, hand_set_levels: list[int] | None = None) -> int:
    """An automatically sized run's share of the machine: an even split of what hand-set runs take.

    A run never waits for room: arriving beside a run that holds everything,
    it takes its share at once (the memory headroom covers the overlap), and
    the older run's running conditions are retuned down to theirs. A run set
    by hand takes at most an even share (`hand_set_take`); one asking for
    less leaves the rest to the automatic runs.

    Parameters
    ----------
    capacity : int
        From `machine_capacity`.
    live_runs : int
        Live automatically sized runs on the machine, this one included.
    hand_set_levels : list[int] | None
        The levels live hand-set runs asked for.

    Returns
    -------
    int
        E.g. 20 alone, 10 beside one other automatic run, 20 for each of
        three beside a hand-set run asking for 78 of 80; never below the floors.
    """
    levels = hand_set_levels or []
    if live_runs <= 1 and not levels:
        return max(capacity, AUTO_MIN_ALONE)
    runs = max(live_runs, 1) + len(levels)
    taken = sum(hand_set_take(capacity, runs, level) for level in levels)
    return max((capacity - taken) // max(live_runs, 1), AUTO_MIN_SHARED)


def max_conditions(free_mem_mb: float | None) -> int:
    """How many eval processes may run at once, from the machine's free memory.

    Each `inspect eval` process holds memory of its own besides its samples'
    sandboxes, which capacity doesn't count, so running every condition at
    once on a small machine needs its own limit.

    Parameters
    ----------
    free_mem_mb : float | None
        Free memory when the run started; None when it couldn't be read.

    Returns
    -------
    int
        A quarter of free memory over `AUTO_PROCESS_MB` each, between 2 and
        `EXECUTE_POOL`: 7 with 12 GB free; `EXECUTE_POOL` when unknown.
    """
    if not free_mem_mb:
        return EXECUTE_POOL
    return max(2, min(EXECUTE_POOL, int(free_mem_mb * AUTO_PROCESS_SHARE // AUTO_PROCESS_MB)))


def split_in_flight(in_flight: int, unfinished: int, most: int = EXECUTE_POOL) -> tuple[int, int]:
    """Spread samples in flight evenly over the unfinished conditions, as many at once as fit.

    Running every arm together keeps them in the same stretch of time, so
    provider drift over the hours of a batch can't differ between arms. As
    conditions finish, the ones left are retuned up to their larger part.
    All run at once unless there are more conditions than samples in
    flight, or than eval processes fit (``most``); then the rest start as
    slots free. The remainder of an uneven split is left unused.

    Parameters
    ----------
    in_flight : int
        Samples to keep in flight.
    unfinished : int
        Conditions not yet finished (running or waiting).
    most : int
        The most eval processes at once (`max_conditions`).

    Returns
    -------
    tuple[int, int]
        ``(conditions at once, connections each)``: 30 over eleven → ``(11, 2)``;
        30 with one condition left → ``(1, 30)``; 4 over seven → ``(4, 1)``,
        the other three starting as slots free.
    """
    width = max(1, min(max(unfinished, 1), in_flight, most))
    return width, max(1, in_flight // width)


def with_connections(command: str, connections: int) -> str:
    """The command with its ``--max-connections`` value replaced.

    Parameters
    ----------
    command : str
        A rendered ``inspect eval`` command carrying ``--max-connections N``.
    connections : int
        The new value.

    Returns
    -------
    str
        The command, changed only in that flag.
    """
    return re.sub(r"--max-connections \d+", f"--max-connections {connections}", command)


# ---------------------------------------------------------------------------
# Live retuning through Inspect's control channel
# ---------------------------------------------------------------------------
# Each eval process serves `inspect ctl`, which can change a running eval's
# sample and connection limits without stopping it. Lowering a limit never
# interrupts running samples; each change is recorded in the eval's log.


def ctl_prefix(command: str) -> list[str] | None:
    """The `inspect ctl` command line in the same environment as an eval command.

    Parameters
    ----------
    command : str
        A rendered eval command, e.g. ``"uv run --with openai==2.8.1 inspect eval task.py ..."``.

    Returns
    -------
    list[str] | None
        ``["uv", "run", "--with", "openai==2.8.1", "inspect", "ctl"]`` for the
        example, so the control commands use the eval's own Inspect version;
        None for a command that does not run ``inspect eval``.
    """
    head, found, _ = command.partition(" inspect eval ")
    if not found:
        return None
    return shlex.split(head) + ["inspect", "ctl"]


def find_ctl_task(tasks: list[dict[str, Any]], log_dir: str) -> dict[str, Any] | None:
    """The running task whose log is written inside a condition's log folder.

    Parameters
    ----------
    tasks : list[dict]
        The ``tasks`` of ``inspect ctl task list --json``, from every live
        Inspect process on the machine.
    log_dir : str
        The condition's log folder.

    Returns
    -------
    dict | None
        That task's entry, or None when the condition has no running eval.
    """
    folder = os.path.realpath(log_dir)
    for task in tasks:
        location = task.get("log_location") or ""
        if task.get("status") == "running" and location and os.path.realpath(os.path.dirname(location)) == folder:
            return task
    return None


RETUNE_REASON = "Prism runner: this run's share of the machine changed"


def retune_calls(task_id: str, view: dict[str, Any], connections: int) -> list[list[str]]:
    """The `inspect ctl config` calls that set a running eval to this many in flight.

    A launch's ``--max-connections`` becomes one connection limit per model
    the eval calls (the model under test and any helper models), each named
    by the model; the samples limit follows it unless set. Both move
    together, so the sandbox, subprocess and tool limits stay as they are.
    ``--key`` sets one limit per call, so each model gets a call of its own.

    Parameters
    ----------
    task_id : str
        The task's id from ``inspect ctl task list``.
    view : dict
        ``inspect ctl config TASK --json`` for that task.
    connections : int
        The new samples in flight, and connections per model.

    Returns
    -------
    list[list[str]]
        E.g. ``[["config", "T1", "--max-samples", "8", "--reason", "...", "--json"],
        ["config", "T1", "--key", "openrouter/google/gemini-3.1-flash-lite", "8", "--reason", "...", "--json"]]``.
    """
    tail = ["--reason", RETUNE_REASON, "--json"]
    calls = [["config", task_id, "--max-samples", str(connections)] + tail]
    keys = ((view.get("knobs") or {}).get("concurrency") or {}).get("keys") or []
    for key in keys:
        name = key.get("name", "")
        # Model limits are named provider/model; sandboxes and subprocesses
        # are not, and each model's token-counting limit is left as it is
        if "/" in name and not name.endswith("_count_tokens") and key.get("adjustable", True):
            calls.append(["config", task_id, "--key", name, str(connections)] + tail)
    return calls


def _ctl_json(argv: list[str], cwd: str | None, run: Any) -> dict[str, Any] | None:
    """Run one `inspect ctl` command and read its JSON; None when it failed."""
    try:
        done = run(argv, cwd=cwd, capture_output=True, text=True, timeout=CTL_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    try:
        return json.loads(done.stdout)
    except json.JSONDecodeError:
        return None


def retune_conditions(changes: list[tuple[CommandSpec, int]], run: Any = None) -> dict[str, str]:
    """Set each running condition to its new samples in flight, without stopping it.

    Parameters
    ----------
    changes : list[tuple[CommandSpec, int]]
        Each running condition's command and its new samples in flight.
    run : Callable
        Runs a command like `subprocess.run`; tests pass a stand-in.

    Returns
    -------
    dict[str, str]
        Condition id → ``"applied"``; ``"absent"`` when Inspect lists no
        running eval for it yet (still starting up), to be tried again; or
        ``"failed"`` when the control channel couldn't be used (an Inspect
        without ``inspect ctl``, a refused change), which counts towards
        giving up on that condition.
    """
    run = run or subprocess.run
    outcomes: dict[str, str] = {}
    listings: dict[tuple[tuple[str, ...], str | None], list[dict[str, Any]] | None] = {}
    for cmd, connections in changes:
        prefix = ctl_prefix(cmd.command)
        if prefix is None:
            outcomes[cmd.id] = "failed"
            continue
        # One listing per environment covers every condition run from it
        where = (tuple(prefix), cmd.cwd)
        if where not in listings:
            listing = _ctl_json(prefix + ["task", "list", "--json"], cmd.cwd, run)
            listings[where] = None if listing is None else listing.get("tasks") or []
        if listings[where] is None:
            outcomes[cmd.id] = "failed"
            continue
        task = find_ctl_task(listings[where], cmd.log_dir)
        if task is None:
            outcomes[cmd.id] = "absent"
            continue
        view = _ctl_json(prefix + ["config", task["task_id"], "--json"], cmd.cwd, run)
        done = view is not None
        for call in retune_calls(task["task_id"], view or {}, connections) if done else []:
            outcome = _ctl_json(prefix + call, cmd.cwd, run)
            done = done and bool(outcome and outcome.get("applied"))
        outcomes[cmd.id] = "applied" if done else "failed"
    return outcomes


def _run_registry() -> str:
    """The folder where each live run on this machine leaves an entry.

    Returns
    -------
    str
        ``$PRISM_RUN_REGISTRY`` when set, else ``~/.cache/prism/live_runs``.
    """
    return os.environ.get(RUN_REGISTRY_ENV) or os.path.expanduser("~/.cache/prism/live_runs")


def register_live_run(run_dir: str, hand_set_in_flight: int | None = None) -> str:
    """Record this worker as a live run on the machine, for other runs' even split.

    Parameters
    ----------
    run_dir : str
        This run's directory.
    hand_set_in_flight : int | None
        Samples in flight for a run whose concurrency was set by hand, which
        other runs leave alone; None for an automatically sized run.

    Returns
    -------
    str
        The registry entry's path, removed by `unregister_live_run`.
    """
    os.makedirs(_run_registry(), exist_ok=True)
    path = os.path.join(_run_registry(), f"{os.getpid()}.json")
    with open(path, "w") as f:
        json.dump({"pid": os.getpid(), "pid_start": _pid_start_time(os.getpid()), "run_dir": run_dir,
                   "hand_set_in_flight": hand_set_in_flight}, f)
    return path


def unregister_live_run(path: str) -> None:
    """Remove this run's registry entry; one already gone is fine.

    Parameters
    ----------
    path : str
        The entry `register_live_run` returned.
    """
    try:
        os.remove(path)
    except OSError:
        pass


def machine_load() -> tuple[int, list[int]]:
    """The live runs on this machine, split by how they were sized; dead entries are pruned.

    Returns
    -------
    tuple[int, list[int]]
        ``(automatic runs, the level each hand-set run asked for)``: e.g.
        ``(1, [30])`` for an automatic run beside a hand-set run of 3 × 10.
    """
    automatic = 0
    hand_set_levels: list[int] = []
    for entry in glob.glob(os.path.join(_run_registry(), "*.json")):
        try:
            with open(entry) as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if not _pid_alive(data.get("pid"), data.get("pid_start")):
            unregister_live_run(entry)  # a killed run never cleaned up
        elif data.get("hand_set_in_flight"):
            hand_set_levels.append(int(data["hand_set_in_flight"]))
        else:
            automatic += 1
    return automatic, hand_set_levels


def count_live_runs() -> int:
    """Live runs on this machine, this one included, however they were sized.

    Returns
    -------
    int
        E.g. 2 while another Prism run is executing evals; at least 1.
    """
    automatic, hand_set_levels = machine_load()
    return max(automatic + len(hand_set_levels), 1)


def run_single(
    command: str,
    timeout: int = DEFAULT_COMMAND_TIMEOUT,
    cwd: str | None = None,
    capture_dir: str | None = None,
    capture_name: str | None = None,
) -> tuple[int, float, str, str]:
    """Run a single subprocess in its own process group.

    Parameters
    ----------
    command : str
        Shell command line.
    timeout : int
        Wall-clock limit in seconds.
    cwd : str | None
        Working directory for the subprocess.
    capture_dir : str | None
        If set, raw stdout/stderr are also written to
        ``<capture_dir>/<capture_name>.stdout`` / ``.stderr``. These files are
        score-bearing (Inspect prints running metrics) and live under the run
        directory's ``private/`` area.
    capture_name : str | None
        Basename for the capture files.

    Returns
    -------
    tuple[int, float, str, str]
        ``(returncode, duration_seconds, stdout, stderr)``.
    """
    start = time.monotonic()
    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        # Poll so a shutdown signal can stop the child promptly.
        deadline = start + timeout
        while True:
            try:
                stdout_bytes, stderr_bytes = proc.communicate(timeout=5)
                break
            except subprocess.TimeoutExpired:
                if _SHUTDOWN.is_set():
                    _kill_group(proc)
                    return -1, time.monotonic() - start, "", "Interrupted by shutdown signal"
                if time.monotonic() > deadline:
                    _kill_group(proc)
                    return -1, time.monotonic() - start, "", f"{TIMED_OUT} {timeout}s"

        duration = time.monotonic() - start
        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        if capture_dir and capture_name:
            Path(capture_dir).mkdir(parents=True, exist_ok=True)
            Path(capture_dir, f"{capture_name}.stdout").write_text(stdout)
            Path(capture_dir, f"{capture_name}.stderr").write_text(stderr)
        return proc.returncode or 0, duration, stdout, stderr
    except Exception as e:
        if proc is not None:
            _kill_group(proc)
        return -1, time.monotonic() - start, "", str(e)


def _stash_failed_attempt_logs(cmd: CommandSpec, attempt: int, capture_dir: str | None) -> None:
    """Move any .eval a failed attempt wrote out of the pair's log directory.

    Parameters
    ----------
    cmd : CommandSpec
        The command whose log directory is cleaned.
    attempt : int
        The attempt index that just failed.
    capture_dir : str | None
        The run's private capture area; when None the files are left alone.
    """
    if not capture_dir or not os.path.isdir(cmd.log_dir):
        return
    stale = list(Path(cmd.log_dir).glob("*.eval"))
    if not stale:
        return
    dest = os.path.join(capture_dir, "failed_attempts", cmd.id, f"attempt{attempt}")
    os.makedirs(dest, exist_ok=True)
    for s in stale:
        shutil.move(str(s), os.path.join(dest, s.name))


# ---------------------------------------------------------------------------
# Engine: run a set of commands with retries and graceful degradation
# ---------------------------------------------------------------------------


def execute(
    commands: list[CommandSpec],
    config: ExecutionConfig,
    capture_dir: str | None = None,
    on_event: Any = None,
    size_launch: Any = None,
    skip: Any = None,
    retune: Any = None,
) -> ExecutionReport:
    """Run all commands with error handling, retries, and graceful degradation.

    Commands start as slots free up, not in fixed groups: a condition that
    finishes early hands its slot straight to the next one instead of idling
    until its slowest neighbour is done. With ``retune``, conditions already
    running follow the share too: every `RETUNE_INTERVAL` seconds each one
    whose connections differ from what a start would get now is retuned.

    Parameters
    ----------
    commands : list[CommandSpec]
        Commands to run.
    config : ExecutionConfig
        Concurrency, retry and timeout parameters.
    capture_dir : str | None
        Where raw per-attempt stdout/stderr are written (score-bearing; see
        `run_single`).
    on_event : callable | None
        ``on_event(kind, payload)`` called with ``("batch_start", [id])`` as
        each command starts, ``("launch", {...})`` with its sizing when
        ``size_launch`` is set, ``("result", EvalResult)`` and
        ``("reduction", ConcurrencyReduction)``, so a status file can be kept
        current while the run goes.
    size_launch : callable | None
        ``size_launch(unfinished) -> (width, connections)``, asked before every
        start: how many commands may run at once now, and the
        ``--max-connections`` the next one gets (None keeps its command as
        built). None runs ``config.max_parallel`` at once with commands as built.
    skip : callable | None
        ``skip(command) -> reason | None``, asked as each queued command is
        about to start: a reason aborts it unstarted with that reason as its
        error (the worker's rule for pairs on an account that ran out of
        credit). None starts everything.
    retune : callable | None
        ``retune([(command, connections)]) -> ids applied``, asked with the
        running conditions whose size should change (see
        `retune_conditions`); each applied change is reported as
        ``("retune", {"id", "connections"})``. A condition whose retune fails
        `RETUNE_GIVE_UP` times keeps its size. Used only with ``size_launch``.

    Returns
    -------
    ExecutionReport
        Per-command results in the original order plus run-level fields.
    """
    report = ExecutionReport(concurrency_used=config.max_parallel)
    total_start = time.monotonic()

    def emit(kind: str, payload: Any) -> None:
        if on_event is not None:
            on_event(kind, payload)

    if not commands:
        report.total_wall_clock_seconds = 0.0
        return report

    # --- State ---------------------------------------------------------------
    # The queue holds (not_before, command); a retry waits out its backoff
    # there without holding up commands that are ready
    queue: list[tuple[float, CommandSpec]] = [(0.0, c) for c in commands]
    running: dict[Any, tuple[CommandSpec, int, int]] = {}  # future -> (command, launch number, width then)
    sized: dict[Any, int] = {}  # future -> the connections it runs at now, when sized automatically
    retune_failures: dict[Any, int] = {}  # future -> failed retunes of that attempt
    next_retune = time.monotonic() + RETUNE_INTERVAL
    retuning: tuple[Any, list[tuple[Any, CommandSpec]], int] | None = None  # (its future, what it asked, target)
    retune_pool = ThreadPoolExecutor(max_workers=1)
    completed_results: dict[str, EvalResult] = {}
    retry_counts: dict[str, int] = {c.id: 0 for c in commands}
    ceiling: int | None = None if size_launch else config.max_parallel  # lowered on resource contention
    recent: list[str | None] = []  # error class of each finished attempt, None for success
    launches = 0
    last_reduction = 0  # launch count when the ceiling was last lowered
    peak = 0

    def width_and_connections() -> tuple[int, int | None]:
        if size_launch is None:
            return max(1, ceiling or 1), None
        width, connections = size_launch(len(queue) + len(running))
        width = min(width, EXECUTE_POOL)  # never more at once than threads to wait on them
        return max(1, min(width, ceiling) if ceiling else width), connections

    with ThreadPoolExecutor(max_workers=EXECUTE_POOL) as pool:
        while (queue or running) and not _SHUTDOWN.is_set():

            # --- Start every due command the current width allows ------------
            while queue and not _SHUTDOWN.is_set():
                width, connections = width_and_connections()
                if len(running) >= width:
                    break
                now = time.monotonic()
                due = next((i for i, (not_before, _) in enumerate(queue) if not_before <= now), None)
                if due is None:
                    break
                _, cmd = queue.pop(due)
                reason = skip(cmd) if skip is not None else None
                if reason:
                    skipped = EvalResult(id=cmd.id, status="aborted", errors=[reason])
                    completed_results[cmd.id] = skipped
                    emit("result", skipped)
                    continue
                launches += 1
                command = with_connections(cmd.command, connections) if connections else cmd.command
                emit("batch_start", [cmd.id])
                if size_launch is not None:
                    emit("launch", {"id": cmd.id, "width": width, "connections": connections})
                future = pool.submit(
                    run_single, command, config.command_timeout, cmd.cwd, capture_dir,
                    f"{cmd.id}.attempt{retry_counts[cmd.id]}",
                )
                running[future] = (cmd, launches, width)
                if connections:
                    sized[future] = connections
                peak = max(peak, len(running))

            # --- Wait for a finish, or for a retry to fall due ----------------
            if not running:
                if queue:
                    _SHUTDOWN.wait(max(0.0, min(nb for nb, _ in queue) - time.monotonic()))
                continue
            done, _ = wait(list(running), timeout=EXECUTE_POLL, return_when=FIRST_COMPLETED)

            # --- Retune running conditions to the current share ---------------
            # Only those still running after this wait: a finished one has
            # nothing left to retune
            # Retunes run on a thread of their own (each is several `inspect
            # ctl` processes), so finishes, retries and starts never wait on them
            if retuning is not None and retuning[0].done():
                pending, asked, target = retuning
                retuning = None
                try:
                    outcomes = pending.result()
                except Exception:
                    outcomes = {}
                for f, cmd in asked:
                    outcome = outcomes.get(cmd.id, "failed")
                    if f not in running or outcome == "absent":
                        continue  # finished meanwhile, or still starting up: try again later
                    if outcome == "applied":
                        sized[f] = target
                        retune_failures.pop(f, None)
                        emit("retune", {"id": cmd.id, "connections": target})
                    else:
                        retune_failures[f] = retune_failures.get(f, 0) + 1
            if retune is not None and size_launch is not None and retuning is None and time.monotonic() >= next_retune:
                next_retune = time.monotonic() + RETUNE_INTERVAL
                _, target = width_and_connections()
                # Failures count per attempt, so a retried condition starts afresh
                asked = [(f, running[f][0]) for f in running if f not in done and f in sized
                         and sized[f] != target and retune_failures.get(f, 0) < RETUNE_GIVE_UP]
                if target and asked:
                    retuning = (retune_pool.submit(retune, [(cmd, target) for _, cmd in asked]), asked, target)

            for future in done:
                cmd, launch_no, width_then = running.pop(future)
                sized.pop(future, None)
                try:
                    returncode, duration, stdout, stderr = future.result()
                except Exception as e:
                    returncode, duration, stdout, stderr = -1, 0.0, "", str(e)

                # Verify the log
                log_info = verify_eval_log(cmd.log_dir)
                result = EvalResult(
                    id=cmd.id,
                    log_path=log_info.get("log_path"),
                    status=log_info.get("status", "unknown"),
                    samples_completed=log_info.get("samples_completed"),
                    samples_total=log_info.get("samples_total"),
                    duration_seconds=log_info.get("duration_seconds", duration),
                    process_retries=retry_counts[cmd.id],
                    batch=launch_no,
                    model_usage=log_info.get("model_usage", {}),
                )
                if log_info.get("error"):
                    # A log's error message is the eval's own text and can quote
                    # scorer output; it is scrubbed like any captured stream.
                    result.errors.append(scrub_scores(log_info["error"]))

                # Success
                if returncode == 0 and log_info.get("status") == "success":
                    recent.append(None)
                    completed_results[cmd.id] = result
                    emit("result", result)
                    continue

                # Failure: classify and say why
                # Both streams: Inspect reports prerequisite failures on stdout.
                diagnostic = combine_output(stdout, stderr)
                error_class = classify_error(returncode, diagnostic)
                # Outliving the time limit is its own class: the command was
                # killed with nothing to show, which reads as a stall, not a
                # crash. Its output went with it, so the patterns cannot tell.
                if stderr.startswith(TIMED_OUT):
                    error_class = "stalled"
                result.error_class = error_class
                recent.append(error_class)
                if diagnostic:
                    # The tag rides on the already-scrubbed tail, so the
                    # blackout holds for credential failures as for any other.
                    tag = f"[{error_class}]"
                    if is_credential_exhaustion(diagnostic):
                        tag += f" {CREDENTIALS_TAG}"
                    result.errors.append(f"{tag} {diagnostic[:2000]}")
                else:
                    # A non-zero exit with no output at all leaves the
                    # orchestrator nothing to diagnose from, so say so
                    # explicitly rather than reporting an empty error list.
                    result.errors.append(
                        f"[{error_class}] Command exited {returncode} with no output "
                        "on stdout or stderr and produced no log."
                    )
                result.errors.append(f"exit_code={returncode}")

                # The attempts that finished around this one, for spotting a
                # failure shared by the whole run rather than one condition
                window = recent[-max(2, width_then):]
                failures = [c for c in window if c is not None]
                widespread = len(window) > 1 and len(failures) > len(window) / 2
                uniform = widespread and all(c == failures[0] for c in failures)

                # Resource contention halves how many run at once, once per
                # generation of starts (simultaneous failures count once)
                if error_class == "resource_contention" and width_then > 1 and launch_no > last_reduction:
                    reduction = ConcurrencyReduction(
                        batch=launch_no,
                        previous_level=width_then,
                        new_level=max(1, width_then // 2),
                        reason=f"Resource contention detected at launch {launch_no}",
                    )
                    report.concurrency_reductions.append(reduction)
                    emit("reduction", reduction)
                    ceiling = reduction.new_level
                    last_reduction = launches

                stall_stops = error_class == "stalled" and not config.retry_stalled
                if not stall_stops and should_retry(error_class, retry_counts[cmd.id], config.max_retries):
                    # A failed attempt may have left a partial .eval behind.
                    # Move it out before retrying: a second log in the pair's
                    # directory would double the Analyst's pool.
                    _stash_failed_attempt_logs(cmd, retry_counts[cmd.id], capture_dir)
                    retry_counts[cmd.id] += 1
                    result.status = "retrying"
                    emit("result", result)
                    # A transient error hitting most of the run gets a longer wait
                    backoff = compute_backoff(retry_counts[cmd.id] - 1, config.retry_backoff_seconds)
                    if uniform and failures[0] == "transient":
                        backoff *= 2
                    # Retries go to the front, so they run as soon as they are due
                    queue.insert(0, (time.monotonic() + backoff, cmd))
                else:
                    # Exhausted retries or structural failure
                    result.process_retries = retry_counts[cmd.id]
                    completed_results[cmd.id] = result
                    emit("result", result)

                # The same unretryable error across the run: systemic, abort
                # what has not started. A uniform routing failure means the
                # pinned provider is down for every command.
                if width_then > 1 and uniform and failures[0] in ("structural", "routing") and queue:
                    report.errors.append(
                        f"Launch {launch_no}: all failures are {failures[0]} — aborting remaining commands"
                    )
                    for _, remaining_cmd in queue:
                        if remaining_cmd.id in completed_results:
                            continue
                        aborted = EvalResult(
                            id=remaining_cmd.id,
                            status="aborted",
                            errors=[f"Aborted due to systemic {failures[0]} failure"],
                        )
                        completed_results[remaining_cmd.id] = aborted
                        emit("result", aborted)
                    queue = []

    # A retune still talking to Inspect is left to finish on its own; its
    # evals have ended, so it changes nothing
    retune_pool.shutdown(wait=False, cancel_futures=True)

    # Handle shutdown: anything queued, and anything stopped mid-run
    if _SHUTDOWN.is_set():
        report.status = "interrupted"
        unfinished = [c for _, c in queue] + [c for c, _, _ in running.values()]
        for remaining_cmd in unfinished:
            if remaining_cmd.id not in completed_results:
                interrupted = EvalResult(
                    id=remaining_cmd.id,
                    status="interrupted",
                    errors=["Execution interrupted by signal"],
                )
                completed_results[remaining_cmd.id] = interrupted
                emit("result", interrupted)

    # Assemble final results in original command order
    report.results = [
        completed_results.get(cmd.id, EvalResult(id=cmd.id, status="not_run"))
        for cmd in commands
    ]
    report.concurrency_used = peak
    report.total_wall_clock_seconds = round(time.monotonic() - total_start, 1)

    return report


# ---------------------------------------------------------------------------
# Request → commands (the contract's request JSON)
# ---------------------------------------------------------------------------


def _sanitise(s: str) -> str:
    """Make a model string safe for use in a path or id."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", s).strip("-")


def pair_id(condition: str, model: str) -> str:
    """Stable identifier for a condition-model pair."""
    return f"{condition}__{_sanitise(model)}"


def _render_task_arg(value: Any) -> str:
    """Render a `-T` value: strings verbatim, everything else as JSON."""
    return value if isinstance(value, str) else json.dumps(value)


def _route_label(routing: dict[str, Any] | None) -> str:
    """Render the contract's route label for the log metadata and matrix."""
    if not routing or routing.get("route", "direct") == "direct":
        return "direct"
    slug = routing.get("provider_slug")
    return f"openrouter:{slug}" if slug else "openrouter:unpinned"


def validate_request(request: dict[str, Any]) -> list[str]:
    """Check a request against the contract's required fields and shapes.

    Parameters
    ----------
    request : dict
        Parsed request JSON.

    Returns
    -------
    list[str]
        Problems found; empty if the request is usable.
    """
    problems: list[str] = []
    for key in ("experiment_name", "experiment_dir", "conditions", "models"):
        if key not in request:
            problems.append(f"missing required field: {key}")
    if problems:
        return problems

    if not re.fullmatch(r"[A-Za-z0-9_.-]+", str(request["experiment_name"])):
        problems.append("experiment_name must be filesystem-safe (snake_case)")
    exp_dir = str(request["experiment_dir"])
    if not os.path.isabs(exp_dir):
        problems.append("experiment_dir must be an absolute path")
    elif not os.path.isdir(exp_dir):
        problems.append(f"experiment_dir does not exist: {exp_dir}")

    conditions = request["conditions"]
    if not isinstance(conditions, dict) or not conditions:
        problems.append("conditions must be a non-empty mapping")
    else:
        for name, spec in conditions.items():
            if not re.fullmatch(r"[A-Za-z0-9_]+", str(name)):
                problems.append(f"condition name is not snake_case: {name!r}")
            task = spec.get("task") if isinstance(spec, dict) else spec
            if not isinstance(task, str) or not task:
                problems.append(f"condition {name!r} has no task path")
            elif os.path.isabs(task):
                problems.append(
                    f"condition {name!r}: task path must be relative to experiment_dir "
                    "(Inspect rejects absolute task paths)"
                )
            elif os.path.isdir(exp_dir) and not os.path.exists(os.path.join(exp_dir, task)):
                problems.append(f"condition {name!r}: task file not found: {os.path.join(exp_dir, task)}")
            if isinstance(spec, dict) and not isinstance(spec.get("args", {}), dict):
                problems.append(f"condition {name!r}: args must be a mapping")

    models = request["models"]
    if not isinstance(models, list) or not models or not all(isinstance(m, str) for m in models):
        problems.append("models must be a non-empty list of provider/model strings")

    routing = request.get("model_routing") or {}
    if not isinstance(routing, dict):
        problems.append("model_routing must be a mapping")
    else:
        for m, r in routing.items():
            # A key that names no requested model (a typo, a stale entry) would
            # otherwise be ignored, and the model it meant would run unpinned.
            if isinstance(models, list) and m not in models:
                problems.append(f"model_routing key {m!r} is not one of the request's models")
            if not isinstance(r, dict):
                problems.append(f"model_routing[{m!r}] must be a mapping")
                continue
            if r.get("route", "direct") not in ("direct", "openrouter"):
                problems.append(f"model_routing[{m!r}].route must be direct|openrouter")
            if not isinstance(r.get("model_args", {}) or {}, dict):
                problems.append(f"model_routing[{m!r}].model_args must be a mapping")

    overrides = request.get("overrides") or {}
    if not isinstance(overrides, dict):
        problems.append("overrides must be a mapping")
    else:
        if "sample_id" in overrides and "sample_limit" in overrides:
            problems.append("overrides: sample_id and sample_limit cannot both be set (Inspect rejects the pair)")
        # Refused rather than ignored: it was documented for long enough that a
        # caller may still send it believing it repeats the run, and an ignored
        # key would leave them believing that.
        if "runs_per_condition" in overrides:
            problems.append(
                "overrides: runs_per_condition was removed (it was never applied); "
                "use epochs, with sample_id, for repeated sampling"
            )
        for k in ("sample_limit", "epochs", "max_parallel", "max_connections", "command_timeout_seconds", "preflight_timeout_seconds"):
            if k in overrides and (not isinstance(overrides[k], int) or overrides[k] < 1):
                problems.append(f"overrides.{k} must be a positive integer")
        # Refused rather than coerced: the string "false" is truthy, and would
        # switch scoring off when the caller meant to keep it
        if "no_score" in overrides and not isinstance(overrides["no_score"], bool):
            problems.append("overrides.no_score must be true or false")
        # null is meaningful (no cap: the eval's own setting, or Inspect's
        # unlimited default), so it is allowed; a bool is not a number of seconds
        mt = overrides.get("model_timeout_seconds", DEFAULT_MODEL_TIMEOUT)
        if mt is not None and (isinstance(mt, bool) or not isinstance(mt, int) or mt < 1):
            problems.append("overrides.model_timeout_seconds must be a positive integer or null")
    return problems


@dataclass
class PairPlan:
    """One condition-model pair, fully rendered."""

    id: str
    condition: str
    model: str
    route: str
    log_dir: str
    command: str
    preflight_command: str
    preflight_log_dir: str
    retest_command: str
    # The working directory every command of this pair runs in: the task
    # file's own directory (see `task_location`). None only in a plan written
    # before this field existed, which then runs from experiment_dir.
    cwd: str | None = None
    # Samples the trial and the retest each run: 1 and 3, or, when the request
    # pins sample ids, one per id and three per id
    trial_samples: int = 1
    retest_samples: int = 3
    # The provider SDKs the runner added to this pair's `uv run` because the
    # eval repo's environment lacks them (e.g. ["openai==3.35.1"]); an
    # `openrouter/` target's own openai pin is policy and not listed.
    added_sdks: list[str] = field(default_factory=list)
    # The eval's own packages the runner added the same way, by the project's
    # extra that declares them (see `missing_extra_requirements`)
    added_extras: dict[str, list[str]] = field(default_factory=dict)


def locked_version(lock_path: str, package: str) -> str | None:
    """The version a ``uv.lock`` fixes for ``package``.

    Parameters
    ----------
    lock_path : str
        The lockfile.
    package : str
        A distribution name, e.g. ``"openai"``.

    Returns
    -------
    str | None
        e.g. ``"3.35.1"``; None when the file is unreadable or lacks the package.
    """
    try:
        with open(lock_path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    # Each entry opens `[[package]]` / `name = "…"` / `version = "…"`.
    m = re.search(r'^name = "' + re.escape(package) + r'"\nversion = "([^"]+)"', text, re.MULTILINE)
    return m.group(1) if m else None


def scaled_preflight_limit(base: int, measured: list[float]) -> int:
    """A preflight time limit scaled to how long measured trials took.

    A fixed limit suits short episodes but cuts off long ones: trials of
    100-turn episodes took 469-729 s against the 900 s default. A later
    preflight command counts as stalled only once it has run
    `PREFLIGHT_SLOW_FACTOR` times longer than the slowest measured trial.

    Parameters
    ----------
    base : int
        The preflight limit in seconds (default or the request's override).
    measured : list[float]
        Durations in seconds of trials that finished; may be empty.

    Returns
    -------
    int
        At least ``base``: ``scaled_preflight_limit(900, [469.0, 729.0])`` is 2187,
        and quick or missing measurements leave 900.
    """
    return int(max([base] + [PREFLIGHT_SLOW_FACTOR * d for d in measured]))


def _version_tuple(version: str) -> tuple[int, ...]:
    """The release numbers at the start of a version, for ordering.

    Parameters
    ----------
    version : str
        e.g. ``"3.35.1rc1"``.

    Returns
    -------
    tuple[int, ...]
        e.g. ``(3, 35, 1)``; pre-release tags are ignored, which is close
        enough for comparing against a floor.
    """
    m = re.match(r"\d+(?:\.\d+)*", version)
    return tuple(int(part) for part in m.group(0).split(".")) if m else ()


def missing_sdk_requirements(cwd: str) -> list[str]:
    """The provider SDK requirements to add to every pair whose environment lacks them.

    Leads may not install packages into the eval repo's environment, so a
    repo that keeps the provider SDKs out of its default dependencies (as
    inspect_evals does) would otherwise fail at preflight. Every SDK Prism
    knows is added when missing, not only the target's, because a task's
    helper models (simulated users, judges) may use another provider and are
    often fixed inside the task file. Declaring them per run leaves the
    environment untouched.

    The lockfile's version is used when it names one, so the run gets the
    version the repo itself would install. `openai` is the exception when
    the lock is older than (or lacks) the floor Inspect's OpenRouter
    provider needs: then the floor pin is used, so an OpenRouter helper works.

    Parameters
    ----------
    cwd : str
        Where the pair's commands run (inside the eval repo).

    Returns
    -------
    list[str]
        In `DIRECT_ROUTE_SDKS` order, e.g. ``["anthropic", "openai==3.35.1"]``;
        empty when there is no ``.venv`` to read (nothing is guessed) or every
        SDK is installed.
    """
    venv = find_venv(cwd)
    if venv is None:
        return []
    installed = installed_packages(venv)
    lock = os.path.join(os.path.dirname(venv), "uv.lock")
    reqs: list[str] = []
    for package in DIRECT_ROUTE_SDKS.values():
        if normalise_name(package) in installed:
            continue
        version = locked_version(lock, package)
        if package == "openai" and (
            version is None or _version_tuple(version) < _version_tuple(OPENROUTER_OPENAI_FLOOR)
        ):
            reqs.append(OPENROUTER_OPENAI_PIN)
        else:
            reqs.append(f"{package}=={version}" if version else package)
    return reqs


def _eval_names(task_path: str, package: str) -> set[str]:
    """The project's evals a task belongs to: its folder, and the eval packages it imports.

    Parameters
    ----------
    task_path : str
        The task file, or a task directory (its top-level ``.py`` files are read).
    package : str
        The project's import name, e.g. ``"inspect_evals"``.

    Returns
    -------
    set[str]
        e.g. ``{"gdm_stealth"}`` for a copy importing
        ``from inspect_evals.gdm_stealth import scorer_lib``, or for a task
        under ``src/inspect_evals/gdm_stealth/``.
    """
    names: set[str] = set()
    # The folder right below the package's own: src/inspect_evals/<eval>/…
    folder = os.path.abspath(task_path if os.path.isdir(task_path) else os.path.dirname(task_path))
    parts = Path(folder).parts
    for i, part in enumerate(parts[:-1]):
        if part == package:
            names.add(parts[i + 1])
    files = sorted(Path(task_path).glob("*.py")) if os.path.isdir(task_path) else [Path(task_path)]
    imports = re.compile(r"^\s*(?:from|import)\s+" + re.escape(package) + r"\.(\w+)", re.MULTILINE)
    for f in files:
        try:
            names.update(imports.findall(f.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    return names


def missing_extra_requirements(cwd: str, task: str) -> dict[str, list[str]]:
    """The packages a project declares for the task's eval that its environment lacks.

    Projects holding many evals keep each eval's own packages in an extra
    named after it (inspect_evals' ``gdm_stealth = ["tabulate", …]``), which
    a plain ``uv run`` never installs. A missing one shows up only when an
    episode reaches the code that imports it: in r01 the agent's statistics
    tool crashed, and the retried episodes kept only those that never opened
    it. The packages are added per run with ``uv run --with``, as the
    provider SDKs are, so the environment stays untouched.

    An extra is used only when its name is an eval the task belongs to (see
    `_eval_names`): nothing is guessed from module names.

    Parameters
    ----------
    cwd : str
        Where the pair's commands run (inside the eval repo).
    task : str
        The task argument, relative to ``cwd``.

    Returns
    -------
    dict[str, list[str]]
        Extra name -> its missing requirements, a bare name pinned to the
        lockfile's version, e.g. ``{"gdm_stealth": ["tabulate==0.10.0"]}``;
        empty without a ``.venv`` and ``pyproject.toml`` to read.
    """
    venv = find_venv(cwd)
    if venv is None:
        return {}
    root = os.path.dirname(venv)
    try:
        import tomllib  # Python 3.11+; an older environment simply gets no extras

        with open(os.path.join(root, "pyproject.toml"), "rb") as f:
            project = tomllib.load(f).get("project") or {}
    except (ImportError, OSError, ValueError):
        return {}
    extras = project.get("optional-dependencies") or {}
    package = normalise_name(str(project.get("name", "")))  # its import name: inspect-evals -> inspect_evals
    if not extras or not package:
        return {}

    # --- The extras named after the task's eval, less what is installed ---
    installed = installed_packages(venv)
    by_name = {normalise_name(k): k for k in extras}
    out: dict[str, list[str]] = {}
    for name in sorted(_eval_names(os.path.join(cwd, task), package)):
        key = by_name.get(normalise_name(name))
        if key is None:
            continue
        reqs = []
        for req in extras[key]:
            dist = re.match(r"[A-Za-z0-9._-]+", req)
            if not dist or normalise_name(dist.group(0)) in installed:
                continue
            # A bare name gets the lockfile's version; anything else is passed as written
            version = locked_version(os.path.join(root, "uv.lock"), dist.group(0)) if req == dist.group(0) else None
            reqs.append(f"{req}=={version}" if version else req)
        if reqs:
            out[key] = reqs
    return out


def extra_notes(pairs: list[PairPlan]) -> list[str]:
    """Report notes naming the eval's own packages the runner added.

    Parameters
    ----------
    pairs : list[PairPlan]
        The run's pairs.

    Returns
    -------
    list[str]
        One note per extra, e.g. "Added `tabulate==0.10.0` to every command
        with `uv run --with`: the project declares them … (its `gdm_stealth`
        extra) …".
    """
    seen: dict[str, list[str]] = {}
    for p in pairs:
        for key, reqs in p.added_extras.items():
            seen.setdefault(key, reqs)
    return [
        f"Added {', '.join(f'`{r}`' for r in reqs)} to every command with `uv run --with`: the project "
        f"declares them as the eval's own packages (its `{key}` extra) and its environment lacks them. "
        "The environment itself was left unchanged."
        for key, reqs in seen.items()
    ]


def sdk_notes(pairs: list[PairPlan]) -> list[str]:
    """Report notes naming each SDK the runner added, and for which models.

    Parameters
    ----------
    pairs : list[PairPlan]
        The run's pairs.

    Returns
    -------
    list[str]
        One note per added requirement, e.g. "Added `openai==3.35.1` to every
        command for openai/gpt-5 with `uv run --with`: …".
    """
    models_by_req: dict[str, list[str]] = {}
    for p in pairs:
        for req in p.added_sdks:
            if p.model not in models_by_req.setdefault(req, []):
                models_by_req[req].append(p.model)
    return [
        f"Added `{req}` to every command for {', '.join(models)} with `uv run --with`: "
        "the eval repo's environment lacks it, and the target or a helper model the task "
        "calls may need it. The environment itself was left unchanged."
        for req, models in models_by_req.items()
    ]


def task_location(exp_dir: str, task: str) -> tuple[str, str]:
    """Where a condition's commands run, and the task path to pass from there.

    Inspect imports the task module relative to the task file, but resolves
    the sandbox compose file / Dockerfile and string ``Sample.files`` paths
    from the *process* working directory (`inspect_reference.md` gotcha 11).
    Run from a shared parent, every condition whose task sits in its own
    subdirectory would get the parent's sandbox and the same file bytes — the
    manipulation silently never lands. Running each condition from its task's
    directory makes all three resolve beside the task, as they do in a
    single-condition run; relative ``-T`` file arguments resolve there too.

    Parameters
    ----------
    exp_dir : str
        The request's absolute ``experiment_dir``.
    task : str
        The condition's task path, relative to ``exp_dir`` (validated).

    Returns
    -------
    tuple[str, str]
        ``(cwd, task_arg)``. Example: ``("/exp/cond_a", "task.py")`` for
        ``task="cond_a/task.py"``; a task given as a directory runs from that
        directory with ``"."``.
    """
    full = os.path.normpath(os.path.join(exp_dir, task))
    if os.path.isdir(full):
        return full, "."
    return os.path.dirname(full), os.path.basename(full)


def build_pairs(
    request: dict[str, Any],
    max_connections: int,
) -> list[PairPlan]:
    """Render every condition-model pair of a request into commands.

    Policy flags (the contract's "policy, not configuration") are applied to
    every invocation: ``--display plain``, per-condition ``--log-dir``,
    namespaced ``--tags``, ``--metadata condition/model/route``,
    ``--no-fail-on-error``, ``--retry-on-error 3``, ``--max-connections``.
    Routing ``model_args`` become ``-M key=<json>``; ``openrouter/`` models get
    the ``openai`` pin on the ``uv run`` prefix, and every provider SDK the
    eval repo's environment lacks is added there for every pair, for the
    target or a helper model (`missing_sdk_requirements`). ``overrides.no_score`` adds ``--no-score``
    to every command, so an edit pilot's episodes never carry the main
    measure. Every command of a pair runs from its task file's directory (``PairPlan.cwd``, see `task_location`), so
    the task argument is the file's name; log directories stay absolute.

    Parameters
    ----------
    request : dict
        The contract's request JSON.
    max_connections : int
        The resolved ``--max-connections`` value.

    Returns
    -------
    list[PairPlan]
        One entry per pair, in ``conditions × models`` order. Example
        command::

            uv run inspect eval task.py --model openai/gpt-5 --display plain
              --log-dir /abs/exp/logs/c_0e4d --tags exp:x,cond:c_0e4d
              --metadata condition=c_0e4d --metadata model=openai/gpt-5
              --metadata route=direct --no-fail-on-error --retry-on-error 3
              --sample-id 1 --epochs 30 --max-connections 4
    """
    name = request["experiment_name"]
    exp_dir = os.path.abspath(request["experiment_dir"])
    models: list[str] = request["models"]
    routing: dict[str, Any] = request.get("model_routing") or {}
    overrides: dict[str, Any] = request.get("overrides") or {}
    multi_model = len(models) > 1

    pairs: list[PairPlan] = []
    for cond, spec in request["conditions"].items():
        task = spec["task"] if isinstance(spec, dict) else spec
        # Each condition runs from its task's directory; the task argument is
        # relative to that directory (Inspect rejects absolute task paths).
        cwd, task = task_location(exp_dir, task)
        args = (spec.get("args") or {}) if isinstance(spec, dict) else {}
        for model in models:
            pid = pair_id(cond, model)
            r = routing.get(model) or {}
            route = _route_label(r)
            model_args = r.get("model_args") or {}

            # One log directory per condition; per pair when several models
            # share a condition, so the newest-log lookup is unambiguous.
            log_dir = os.path.join(exp_dir, "logs", cond)
            if multi_model:
                log_dir = os.path.join(log_dir, _sanitise(model))
            preflight_log_dir = os.path.join(exp_dir, "logs", PREFLIGHT_DIRNAME, pid)

            # An OpenRouter target always carries its openai pin, which then
            # stands in for any openai the environment lacks: never both.
            prefix = ["uv", "run"]
            added_sdks = missing_sdk_requirements(cwd)
            if model.startswith("openrouter/"):
                prefix += ["--with", OPENROUTER_OPENAI_PIN]
                added_sdks = [r for r in added_sdks if not r.startswith("openai")]
            for req in added_sdks:
                prefix += ["--with", req]
            # The packages the project declares for this eval alone (an inspect_evals extra)
            added_extras = missing_extra_requirements(cwd, task)
            for reqs in added_extras.values():
                for req in reqs:
                    prefix += ["--with", req]

            def render(log_directory: str, *, limit: int | None, sample_id: Any, epochs: int | None) -> str:
                parts = prefix + ["inspect", "eval", task, "--model", model, "--display", "plain"]
                parts += ["--log-dir", log_directory]
                parts += ["--tags", f"exp:{name},cond:{cond}"]
                parts += ["--metadata", f"condition={cond}", "--metadata", f"model={model}"]
                parts += ["--metadata", f"route={route}"]
                parts += ["--no-fail-on-error", "--retry-on-error", "3"]
                for k, v in args.items():
                    parts += ["-T", f"{k}={_render_task_arg(v)}"]
                if limit is not None:
                    parts += ["--limit", str(limit)]
                if sample_id is not None:
                    parts += ["--sample-id", str(sample_id)]
                if epochs is not None:
                    parts += ["--epochs", str(epochs)]
                parts += ["--max-connections", str(max_connections)]
                # A cap on each model request, retries included, so a refusal
                # Inspect keeps retrying ends as a sample error with its reason
                model_timeout = overrides.get("model_timeout_seconds", DEFAULT_MODEL_TIMEOUT)
                if model_timeout is not None:
                    parts += ["--timeout", str(model_timeout)]
                # An edit pilot is read only for its manipulation check, so
                # its episodes are never scored: the main measure can't be
                # seen early, nor the edit tuned to it
                if overrides.get("no_score") is True:
                    parts += ["--no-score"]
                for k, v in model_args.items():
                    parts += ["-M", f"{k}={json.dumps(v) if not isinstance(v, str) else v}"]
                return " ".join(shlex.quote(p) for p in parts)

            sample_id = overrides.get("sample_id")
            full = render(
                log_dir,
                limit=overrides.get("sample_limit"),
                sample_id=sample_id,
                epochs=overrides.get("epochs"),
            )
            # Preflight trial: --limit 1, or — when the request pins sample ids
            # (Inspect rejects --sample-id with --limit) — the pinned invocation
            # without --epochs, which is itself a single rollout.
            if sample_id is not None:
                trial = render(preflight_log_dir, limit=None, sample_id=sample_id, epochs=None)
                retest = render(preflight_log_dir, limit=None, sample_id=sample_id, epochs=3)
                n_ids = pinned_id_count(sample_id)
            else:
                trial = render(preflight_log_dir, limit=1, sample_id=None, epochs=None)
                retest = render(preflight_log_dir, limit=3, sample_id=None, epochs=None)
                n_ids = 1

            pairs.append(
                PairPlan(
                    id=pid,
                    condition=cond,
                    model=model,
                    route=route,
                    log_dir=log_dir,
                    command=full,
                    preflight_command=trial,
                    preflight_log_dir=preflight_log_dir,
                    retest_command=retest,
                    cwd=cwd,
                    trial_samples=n_ids,
                    retest_samples=3 * n_ids,
                    added_sdks=added_sdks,
                    added_extras=added_extras,
                )
            )
    return pairs


def pinned_id_count(sample_id: Any) -> int:
    """How many sample ids a request's ``sample_id`` override pins.

    Parameters
    ----------
    sample_id : Any
        The override: one id, a comma-separated string of them, or a list.

    Returns
    -------
    int
        e.g. 3 for ``"e1,e2,e3"`` or ``["e1", "e2", "e3"]``, 1 for ``"episode"`` or 7; at least 1.
    """
    if isinstance(sample_id, list):
        return max(1, len(sample_id))
    if isinstance(sample_id, str):
        return max(1, len([i for i in sample_id.split(",") if i.strip()]))
    return 1


# ---------------------------------------------------------------------------
# Status file
# ---------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _host_resources() -> dict[str, Any]:
    """Snapshot the host for the Concurrency Decision fields."""
    free_mb: int | None = None
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    free_mb = int(line.split()[1]) // 1024
                    break
    except OSError:
        pass
    return {"nproc": os.cpu_count(), "free_mem_mb": free_mb}


def _sandbox_hint(exp_dir: str, task: str) -> bool:
    """Guess whether the eval is sandboxed from compose/Docker files near the task."""
    candidates = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml", "Dockerfile")
    for base in {exp_dir, os.path.dirname(os.path.join(exp_dir, task))}:
        for c in candidates:
            if os.path.exists(os.path.join(base, c)):
                return True
    return False


class Status:
    """Score-free run status, persisted as JSON after every event.

    Parameters
    ----------
    path : str
        Path of ``status.json``.
    data : dict | None
        Existing contents (when loading) or None to start fresh.
    """

    def __init__(self, path: str, data: dict[str, Any] | None = None):
        self.path = path
        self.data: dict[str, Any] = data or {}
        # Held around every change as well as every save once the live sample
        # counter runs beside the main thread: a save serialises `data`, and a
        # key added mid-dump would abort it. Re-entrant so a holder can save.
        self.lock = threading.RLock()

    @classmethod
    def load(cls, run_dir: str) -> "Status":
        path = os.path.join(run_dir, "status.json")
        with open(path) as f:
            return cls(path, json.load(f))

    def save(self) -> None:
        with self.lock:
            self.data["updated_at"] = _now()
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.data, f, indent=2, default=str)
            os.replace(tmp, self.path)

    def pair(self, pid: str) -> dict[str, Any]:
        return self.data["pairs"][pid]


def init_status(
    run_dir: str,
    request: dict[str, Any],
    request_path: str,
    pairs: list[PairPlan],
    max_parallel: int,
    max_parallel_source: str,
    max_connections: int,
    max_connections_source: str,
    rationale: str | None,
    skip_preflight: bool,
    notes: list[str],
) -> Status:
    """Create the status file for a fresh run."""
    exp_dir = os.path.abspath(request["experiment_dir"])
    first_task = next(iter(request["conditions"].values()))
    first_task = first_task["task"] if isinstance(first_task, dict) else first_task
    data: dict[str, Any] = {
        "schema": STATUS_SCHEMA,
        "run_id": os.path.basename(run_dir),
        "run_dir": run_dir,
        "pid": None,
        "pid_start": None,
        "experiment_name": request["experiment_name"],
        "experiment_dir": exp_dir,
        "parent_log_dir": os.path.join(exp_dir, "logs"),
        "request_path": request_path,
        "state": "launching",
        "started_at": _now(),
        "updated_at": None,
        "finished_at": None,
        "total_wall_clock_seconds": None,
        "concurrency": {
            "max_parallel": max_parallel,
            "max_parallel_source": max_parallel_source,
            "max_connections": max_connections,
            "max_connections_source": max_connections_source,
            "rationale": rationale,
            "reductions": [],
            "resources": _host_resources(),
            "sandbox_files_present": _sandbox_hint(exp_dir, first_task),
            "sandbox_detected": None,
            "sandbox_evidence": None,
        },
        "preflight": {"skipped": skip_preflight, "state": "skipped" if skip_preflight else "pending", "pairs": {}},
        "pair_order": [p.id for p in pairs],
        "pairs": {
            p.id: {
                "condition": p.condition,
                "model": p.model,
                "route": p.route,
                "log_dir": p.log_dir,
                "command": p.command,
                "state": "pending",
                "attempts": 0,
                "process_retries": 0,
                "log_path": None,
                "inspect_status": None,
                "samples_completed": None,
                "samples_total": None,
                "zero_samples": False,
                "duration_seconds": None,
                "error_class": None,
                "errors": [],
                "sample_errors": None,
                # Of those, provider credit/usage-cap refusals (`[credentials]`).
                "credential_sample_errors": None,
                "sample_retries": None,
                # Samples restarted after a crash, and why (`sample_details`)
                "episodes_rerun": None,
                "rerun_error_kinds": None,
                "termination": None,
                # Compactions and context-overflow stops, from the full
                # samples (`sample_details`)
                "context": None,
                "model_usage": {},
                # Token usage of every attempt of this pair — preflight trial,
                # retest, each full-run attempt including retried ones — so
                # `scripts/spend.py` counts all tokens spent, not only the
                # final attempt's (`model_usage`).
                "usage_attempts": [],
            }
            for p in pairs
        },
        "zero_sample_pairs": [],
        "notes": notes,
        "errors": [],
    }
    return Status(os.path.join(run_dir, "status.json"), data)


# ---------------------------------------------------------------------------
# The worker: preflight + full execution, updating status as it goes
# ---------------------------------------------------------------------------


def _quarantine_dir(run_dir: str) -> str:
    return os.path.join(run_dir, "private")


def _apply_shape(entry: dict[str, Any], log_path: str | None) -> None:
    """Fill a pair's sample-shape fields from its log, if readable."""
    if not log_path:
        return
    try:
        shape = sample_shape(log_path)
    except Exception as e:  # unreadable log: record, never crash the run
        entry["errors"].append(f"sample summaries unreadable: {type(e).__name__}: {e}")
        return
    entry["sample_errors"] = shape["sample_errors"]
    entry["credential_sample_errors"] = shape["credential_sample_errors"]
    entry["sample_retries"] = shape["sample_retries"]
    entry["termination"] = shape["termination"]
    entry["sample_error_kinds"] = shape["error_kinds"]
    try:
        details = sample_details(log_path)
    except Exception as e:
        entry["errors"].append(f"served model names and context counts unreadable: {type(e).__name__}: {e}")
        return
    entry["served_models"] = details["served_models"]
    entry["episodes_rerun"] = details["episodes_rerun"]
    entry["rerun_error_kinds"] = details["rerun_error_kinds"]
    entry["context"] = {
        k: details[k]
        for k in (
            "compactions",
            "compacted_episodes",
            "completed_episodes",
            "compactions_median",
            "context_overflow",
        )
    }


def _final_pair_state(result: EvalResult, entry: dict[str, Any]) -> str:
    """Map an engine result to the contract's matrix status vocabulary."""
    if result.status in ("aborted", "interrupted", "not_run", "retrying"):
        return result.status
    if result.status == "success":
        if entry.get("sample_errors"):
            return "sample-level-errors"
        return "success"
    return "failed"


def _usage_recorder(status: Status, pair: str) -> Any:
    """An `execute` event hook that keeps each attempt's token usage.

    Parameters
    ----------
    status : Status
        The run's status file.
    pair : str
        The pair id whose ``usage_attempts`` list receives the usage.

    Returns
    -------
    Callable[[str, Any], None]
        The ``on_event`` callback.
    """
    def record(kind: str, payload: Any) -> None:
        if kind == "result" and payload.model_usage:
            # Preflight trials run side by side, so this fires from worker threads.
            with status.lock:
                status.pair(pair).setdefault("usage_attempts", []).append(payload.model_usage)

    return record


def run_preflight(status: Status, pairs: list[PairPlan], config: ExecutionConfig, run_dir: str) -> list[PairPlan]:
    """Run the contract's preflight trial for every pair; return those that proceed.

    Outcomes per pair are recorded under ``status.data["preflight"]["pairs"]``
    with the contract's vocabulary. Preflight logs are quarantined under
    ``<run_dir>/private/preflight_logs/`` afterwards so they never appear in
    the log tree the Analyst receives.

    Parameters
    ----------
    status : Status
        The run's status file.
    pairs : list[PairPlan]
        Pairs to run trials for.
    config : ExecutionConfig
        Retry/timeout parameters (each trial runs as its own one-command batch).
    run_dir : str
        The run directory.

    Returns
    -------
    list[PairPlan]
        Pairs that passed preflight, in the original order.
    """
    pf = status.data["preflight"]
    pf["state"] = "running"
    # A sandboxed eval pulls images, and a broken credential helper fails
    # every pull: say so up front rather than leave it to a build error.
    if status.data["concurrency"].get("sandbox_files_present"):
        pf["docker_credentials"] = docker_credential_problem()
    status.save()
    capture = os.path.join(_quarantine_dir(run_dir), "preflight_output")
    trial_config = ExecutionConfig(
        max_parallel=1,
        max_retries=config.max_retries,
        retry_backoff_seconds=config.retry_backoff_seconds,
        # A trial is a sample or two: one still going after the short limit
        # is stalled, and trying it again would only stall again.
        command_timeout=min(config.preflight_timeout, config.command_timeout),
        retry_stalled=False,
    )
    exp_dir = status.data["experiment_dir"]
    base_limit = trial_config.command_timeout

    def limit_from(measured: list[float]) -> int:
        """The time limit scaled to measured trials, never above the command limit."""
        return min(scaled_preflight_limit(config.preflight_timeout, measured), config.command_timeout)

    def run_trial(p: PairPlan, kind: str, limit: int | None = None) -> EvalResult | None:
        """Run one pair's trial (``kind="preflight"``) or retest, under ``limit`` seconds
        (default: the preflight limit); None once shutting down."""
        if _SHUTDOWN.is_set():
            return None
        with status.lock:
            status.pair(p.id)["state"] = "preflight"
            status.save()
        shutil.rmtree(p.preflight_log_dir, ignore_errors=True)
        command = p.preflight_command if kind == "preflight" else p.retest_command
        cmd = CommandSpec(id=f"{kind}_{p.id}", command=command, log_dir=p.preflight_log_dir, cwd=p.cwd or exp_dir)
        cmd_config = replace(trial_config, command_timeout=limit) if limit else trial_config
        # Every trial/retest attempt spends tokens too; keep them for spend.py.
        return execute([cmd], cmd_config, capture_dir=capture, on_event=_usage_recorder(status, p.id)).results[0]

    # --- Trials and retests, side by side ----------------------------------
    # Run trials side by side up to the samples the batch keeps in flight
    # (max_parallel × max_connections), so preflight never holds more
    # sandboxes than the main run will. One at a time, a round's eleven trials
    # once took 75 minutes. A trial is one sample, or one per pinned id; a
    # retest three times that; each holds at most max_connections at once.
    # Retests run after every trial has finished.
    conc = status.data["concurrency"]
    in_flight = max(1, conc["max_parallel"] * conc["max_connections"])

    def width(samples_each: int) -> int:
        """How many trials (or retests) of this many samples fit in flight at once."""
        return max(1, in_flight // max(1, min(samples_each, conc["max_connections"])))

    trial_width = width(max((p.trial_samples for p in pairs), default=1))
    retest_width = width(max((p.retest_samples for p in pairs), default=3))
    # The trials are real samples in real sandboxes: measure them for sizing
    sampler = SandboxSampler(exp_dir).start()
    with ThreadPoolExecutor(max_workers=min(trial_width, max(1, len(pairs)))) as pool:
        trials = dict(zip([p.id for p in pairs], pool.map(lambda p: run_trial(p, "preflight"), pairs)))

    # --- One longer try for a trial that stalled beside slow finishers -------
    # When other trials finished but took long, a stalled one is more likely a
    # slow arm (long episodes, more helper calls) than a provider gone quiet,
    # and excluding it would correlate with the manipulation. It gets one more
    # try under a limit scaled to the slowest finisher. Quick finishers leave
    # the limit as it was, so a stall beside them stays final.
    finished = [
        float(r.duration_seconds) for r in trials.values()
        if r is not None and r.status == "success" and r.duration_seconds
    ]
    retry_limit = limit_from(finished)
    stalled = [p for p in pairs if trials[p.id] is not None and trials[p.id].error_class == "stalled"]
    retried: dict[str, dict[str, int]] = {}
    if stalled and retry_limit > base_limit:
        with ThreadPoolExecutor(max_workers=min(trial_width, len(stalled))) as pool:
            again = dict(zip([p.id for p in stalled], pool.map(lambda p: run_trial(p, "preflight", retry_limit), stalled)))
        for pid, result in again.items():
            trials[pid] = result
            retried[pid] = {"first_limit_seconds": base_limit, "limit_seconds": retry_limit}

    # Read each successful trial's log now: a retest overwrites it.
    shapes: dict[str, dict[str, Any] | Exception | None] = {}
    trial_missing: dict[str, list[str]] = {}  # modules a trial's samples could not import
    for p in pairs:
        r = trials[p.id]
        if r is not None and r.status == "success" and r.log_path:
            try:
                shapes[p.id] = sample_shape(r.log_path)
            except Exception as e:
                shapes[p.id] = e
            kinds = shapes[p.id].get("error_kinds") if isinstance(shapes[p.id], dict) else None
            trial_missing[p.id] = preflight_missing_modules([r.log_path], [kinds])

    # A sample error on the single trial earns the --limit 3 retest, under a
    # limit scaled to that pair's own trial: three samples run side by side,
    # so a retest takes about as long as its trial, more under load.
    to_retest = [p for p in pairs if isinstance(shapes.get(p.id), dict) and shapes[p.id]["sample_errors"] > 0]
    retest_limits = {p.id: limit_from([float(trials[p.id].duration_seconds or 0)]) for p in to_retest}
    with ThreadPoolExecutor(max_workers=max(1, min(retest_width, len(to_retest)))) as pool:
        retests = dict(zip(
            [p.id for p in to_retest],
            pool.map(lambda p: run_trial(p, "retest", retest_limits[p.id]), to_retest),
        ))
    with status.lock:
        conc["measured"] = sampler.stop()

    # --- Outcomes, recorded in the pairs' original order --------------------
    surviving: list[PairPlan] = []
    durations: list[float] = []

    def cut_off(result: EvalResult | None) -> bool:
        """Whether a stop came before this trial or retest ran, or interrupted it."""
        return result is None or result.status == "interrupted"

    for p in pairs:
        r = trials[p.id]
        if cut_off(r) or (p.id in retests and cut_off(retests[p.id])):
            # A stop says nothing about the eval: record no verdict, so the
            # pair is neither excluded as broken nor left mid-preflight
            status.pair(p.id)["state"] = "interrupted"
            status.save()
            continue
        entry: dict[str, Any] = {
            "outcome": None,
            "process_retries": r.process_retries,
            "duration_seconds": r.duration_seconds,
            "retest": None,
            "evidence": None,
        }
        if p.id in retried:
            entry["retried_after_stall"] = retried[p.id]
        # A stalled trial's duration is just the time limit, not its speed
        if r.duration_seconds and r.error_class != "stalled":
            durations.append(float(r.duration_seconds))

        if r.status == "success":
            shape = shapes.get(p.id)
            if isinstance(shape, Exception):
                entry["evidence"] = {"note": f"trial log unreadable: {shape}"}
            if p.id in retests:
                rr = retests[p.id]
                try:
                    rshape = sample_shape(rr.log_path) if rr.log_path else {"samples": 0, "sample_errors": 0}
                except Exception:
                    rshape = {"samples": 0, "sample_errors": 0}
                n, errs = rshape["samples"], rshape["sample_errors"]
                creds = rshape.get("credential_sample_errors", 0)
                entry["retest"] = {
                    "samples": n,
                    "sample_errors": errs,
                    "credential_sample_errors": creds,
                    "error_kinds": rshape.get("error_kinds", []),
                    "process_retries": rr.process_retries,
                }
                if rr.error_class == "stalled":
                    # The trial answered but its retest did not: the provider
                    # stopped answering in between, which no sample count shows
                    entry["outcome"] = "excluded-stalled"
                    entry["evidence"] = {
                        "error_class": "stalled",
                        "command": p.retest_command,
                        "limit_seconds": retest_limits[p.id],
                    }
                elif n and errs >= n:
                    entry["outcome"] = "excluded-all-samples-deterministic"
                    # A cap hit during preflight looks "deterministic" too;
                    # the tag stops it being read as a task bug.
                    tag = f" ({creds} {CREDENTIALS_TAG})" if creds else ""
                    entry["evidence"] = {"retest_errors": f"{errs} of {n} samples errored in the --limit 3 retest{tag}"}
                elif errs == 0:
                    entry["outcome"] = "sample-transient"
                else:
                    entry["outcome"] = "sample-deterministic"
            else:
                entry["outcome"] = "passed-after-retries" if r.process_retries else "passed"

            # A module the eval cannot import is never chance: every episode
            # that reaches the code needing it crashes, and the retried ones
            # that finish are selected on not reaching it. Stop the pair here
            missing = list(trial_missing.get(p.id, []))
            if p.id in retests and retests[p.id].log_path:
                retest_kinds = (entry["retest"] or {}).get("error_kinds")
                missing += [m for m in preflight_missing_modules([retests[p.id].log_path], [retest_kinds]) if m not in missing]
            if missing:
                entry["outcome"] = "excluded-missing-module"
                entry["evidence"] = {"error_class": "missing-module", "missing_modules": missing}
        else:
            cls = r.error_class or "structural"
            entry["outcome"] = {"routing": "excluded-routing", "stalled": "excluded-stalled"}.get(cls, "excluded-structural")
            entry["evidence"] = {
                "error_class": cls,
                "exit_code": next((e.split("=", 1)[1] for e in r.errors if e.startswith("exit_code=")), None),
                "command": p.preflight_command,
                "output_tail": next((e for e in r.errors if e.startswith("[")), "") ,
                # An eval can exit 0 and still leave a failed log; its own
                # (already scrubbed) error is then the only account of why.
                "log_status": r.status,
                "log_error": next((e for e in r.errors if not e.startswith(("[", "exit_code="))), None),
            }
            if cls == "stalled":
                entry["evidence"]["limit_seconds"] = retried.get(p.id, {}).get("limit_seconds", base_limit)
            # The likely cause of a sandbox failure, beside the failure itself
            if pf.get("docker_credentials"):
                entry["evidence"]["docker_credentials"] = pf["docker_credentials"]

        pf["pairs"][p.id] = entry
        if entry["outcome"].startswith("excluded"):
            status.pair(p.id)["state"] = "excluded-at-preflight"
            status.pair(p.id)["error_class"] = entry["evidence"].get("error_class") if entry["evidence"] else None
        else:
            status.pair(p.id)["state"] = "pending"
            surviving.append(p)
        status.save()

    # Sandbox detection from trial timing (10–30 s setup vs 1–3 s API-only).
    # Timing alone is not decisive: a slow reasoning model makes an API-only
    # trial take minutes (deepseek-r1 took 133 s with no sandbox), so timing
    # only *confirms* a sandbox when compose/Docker files are present.
    conc = status.data["concurrency"]
    if durations:
        slowest = max(durations)
        files = bool(conc.get("sandbox_files_present"))
        conc["sandbox_detected"] = files
        conc["sandbox_evidence"] = (
            f"sandbox files present: {files}; slowest preflight trial {slowest:.0f}s"
            + ("" if files or slowest < 10.0 else " (slow trial without sandbox files — likely a slow model, not a sandbox)")
        )

    # Quarantine the preflight tree: it must not appear in the Analyst's logs.
    pf_root = os.path.join(status.data["parent_log_dir"], PREFLIGHT_DIRNAME)
    if os.path.isdir(pf_root):
        dest = os.path.join(_quarantine_dir(run_dir), "preflight_logs")
        shutil.rmtree(dest, ignore_errors=True)
        shutil.move(pf_root, dest)
    pf["state"] = "done"
    status.save()
    return surviving


def run_worker(run_dir: str) -> int:
    """Execute a prepared run to completion, keeping the status file current.

    Parameters
    ----------
    run_dir : str
        A run directory created by ``prepare_run``.

    Returns
    -------
    int
        Process exit code: 0 completed, 2 interrupted, 1 failed to start.
    """
    status = Status.load(run_dir)
    status.data["pid"] = os.getpid()
    status.data["pid_start"] = _pid_start_time(os.getpid())
    with open(os.path.join(run_dir, "plan.json")) as f:
        plan = json.load(f)
    pairs = [PairPlan(**p) for p in plan["pairs"]]
    config = ExecutionConfig(**plan["execution"])
    exp_dir = status.data["experiment_dir"]
    start = time.monotonic()

    try:
        # The launcher checked for Inspect, but the worker can still lack it: a
        # runner started under `uv run --with inspect_ai` hands the worker a
        # temporary environment that uv deletes as soon as the launcher exits.
        # Without this, every eval would run and then "fail" its log check.
        if importlib.util.find_spec("inspect_ai") is None:
            raise RuntimeError(
                "inspect_ai is not importable in the worker: launch the runner with "
                "`uv run python scripts/execute_evals.py` from the eval's project, "
                "not from a temporary `uv run --with` environment"
            )

        # --- Preflight -----------------------------------------------------
        if status.data["preflight"]["skipped"]:
            status.data["state"] = "running"
            status.save()
            to_run = pairs
        else:
            status.data["state"] = "preflight"
            status.save()
            to_run = run_preflight(status, pairs, config, run_dir)

        # --- Full execution ------------------------------------------------
        status.data["state"] = "running"
        status.save()
        if status.data["concurrency"].get("sandbox_detected") is None:
            files = bool(status.data["concurrency"].get("sandbox_files_present"))
            status.data["concurrency"]["sandbox_detected"] = files
            status.data["concurrency"]["sandbox_evidence"] = f"sandbox files present: {files} (preflight skipped)"

        commands = [CommandSpec(id=p.id, command=p.command, log_dir=p.log_dir, cwd=p.cwd or exp_dir) for p in to_run]
        for p in to_run:
            Path(p.log_dir).mkdir(parents=True, exist_ok=True)

        # --- Out of credit: skip the account's queued pairs -------------------
        # A provider refusing a model on credit or a usage cap refuses every
        # later pair on that model too, so those would only error (slowly,
        # each request retried up to the model timeout). Model → the pair that
        # showed it; pairs already running finish on their own.
        model_of = {p.id: p.model for p in to_run}
        out_of_credit: dict[str, str] = {}

        def skip(cmd: CommandSpec) -> str | None:
            model = model_of.get(cmd.id)
            if model not in out_of_credit:
                return None
            return (
                f"{CREDENTIALS_TAG} Skipped: {out_of_credit[model]} found the provider refusing {model} "
                "on account credit or a usage cap, so this pair would only error too"
            )

        def on_event(kind: str, payload: Any) -> None:
            with status.lock:
                _record_event(kind, payload)
                if kind == "result" and payload.status != "retrying":
                    e = status.pair(payload.id)
                    refused = e.get("credential_sample_errors") or any(CREDENTIALS_TAG in m for m in e.get("errors") or [])
                    if refused and not any(m.startswith(f"{CREDENTIALS_TAG} Skipped") for m in e.get("errors") or []):
                        out_of_credit.setdefault(model_of[payload.id], payload.id)

        def _record_event(kind: str, payload: Any) -> None:
            if kind == "batch_start":
                for pid in payload:
                    e = status.pair(pid)
                    e["state"] = "running"
                    e["attempts"] += 1
            elif kind == "result":
                r: EvalResult = payload
                e = status.pair(r.id)
                e["log_path"] = r.log_path
                e["inspect_status"] = r.status if r.status not in ("retrying",) else e.get("inspect_status")
                e["samples_completed"] = r.samples_completed
                e["samples_total"] = r.samples_total
                e["duration_seconds"] = r.duration_seconds
                e["process_retries"] = r.process_retries
                e["error_class"] = r.error_class
                e["errors"] = list(r.errors)
                e["model_usage"] = r.model_usage
                if r.model_usage:
                    e.setdefault("usage_attempts", []).append(r.model_usage)
                if r.status == "retrying":
                    e["state"] = "retrying"
                else:
                    _apply_shape(e, r.log_path)
                    e["state"] = _final_pair_state(r, e)
                    # Zero-sample means "a final log exists and it completed
                    # nothing" — a distinct diagnostic from a failure with no
                    # log at all, which the Error Summary already covers.
                    e["zero_samples"] = bool(r.log_path) and not (r.samples_completed or 0)
                    if e["zero_samples"] and r.id not in status.data["zero_sample_pairs"]:
                        # Sorted, since parallel pairs finish in any order
                        status.data["zero_sample_pairs"] = sorted(status.data["zero_sample_pairs"] + [r.id])
            elif kind == "reduction":
                status.data["concurrency"]["reductions"].append(asdict(payload))
            elif kind in ("launch", "retune"):
                # Automatic sizing's record, or a hand-set run's under its ceiling
                record = status.data["concurrency"].get("auto") or status.data["concurrency"]["ceiling"]
                if kind == "launch":
                    record["launches"].append({"pair": payload["id"], "at": _now(), **sizing, "conditions_at_once": payload["width"], "connections": payload["connections"]})
                else:
                    record.setdefault("retunes", []).append({"pair": payload["id"], "at": _now(), **sizing, "connections": payload["connections"]})
            status.save()

        # --- Sizing against the machine's other runs -------------------------
        # Every condition start re-asks the machine's capacity and how many
        # runs share it, and running conditions are retuned to the same share
        # as runs come and go. With neither knob set by the request or the
        # Executor, the run is sized automatically. A hand-set run registers
        # its level, and holds it only while alone: beside other runs the
        # level is a ceiling on an even share
        conc = status.data["concurrency"]
        sizing: dict[str, int] = {}
        capacity, basis = machine_capacity(conc.get("measured"), (conc.get("resources") or {}).get("nproc"), bool(conc.get("sandbox_detected")))
        if conc.get("max_parallel_source") == "runner default" and conc.get("max_connections_source") == "runner default":
            conc["auto"] = {"capacity": capacity, "basis": basis, "launches": []}
            registry_entry = register_live_run(run_dir)

            def size_launch(unfinished: int) -> tuple[int, int]:
                automatic, levels = machine_load()
                runs = max(automatic, 1) + len(levels)
                n = target_in_flight(capacity, max(automatic, 1), levels)
                sizing.update(live_runs=runs, in_flight=n)
                if levels:
                    sizing["hand_set_in_flight"] = sum(hand_set_take(capacity, runs, level) for level in levels)
                return split_in_flight(n, unfinished, most=max_conditions((conc.get("resources") or {}).get("free_mem_mb")))
        else:
            # No more conditions run at once than there are to run
            held = max(1, min(config.max_parallel, len(commands))) * conc["max_connections"]
            conc["ceiling"] = {"level": held, "capacity": capacity, "basis": basis, "launches": []}
            registry_entry = register_live_run(run_dir, hand_set_in_flight=held)

            def size_launch(unfinished: int) -> tuple[int, int]:
                automatic, levels = machine_load()  # this run is among the levels
                runs = max(automatic + len(levels), 1)
                take = hand_set_take(capacity, runs, held)
                sizing.update(live_runs=runs, in_flight=take)
                width = max(1, min(config.max_parallel, unfinished, take))
                return width, max(1, min(conc["max_connections"], take // width))

        # Samples finished so far, for the lead's status view and the panel's
        # run tab, which would otherwise see a condition's count only at its end
        stop_counting = threading.Event()
        counter = threading.Thread(target=watch_live_counts, args=(status, stop_counting), daemon=True)
        counter.start()
        try:
            report = execute(commands, config, capture_dir=os.path.join(_quarantine_dir(run_dir), "eval_output"), on_event=on_event, size_launch=size_launch, skip=skip,
                             retune=retune_conditions)
        finally:
            stop_counting.set()
            counter.join()
            unregister_live_run(registry_entry)
        status.data["errors"].extend(report.errors)
        status.data["state"] = "interrupted" if report.status == "interrupted" else "completed"
        if report.status == "interrupted":
            # A stop the lead asked for is a stop: pairs keep their finished samples
            _settle_stopped_pairs(status, run_dir)
        # Anything still pending (e.g. excluded before launch) keeps its state.
    except Exception as e:  # never leave a run without a terminal state
        status.data["errors"].append(f"runner exception: {type(e).__name__}: {e}")
        status.data["state"] = "failed"
    finally:
        # Every eval has ended by now, so containers still up from this
        # experiment are leftovers of one that was killed
        try:
            status.data["sandbox_cleanup"] = remove_leftover_sandboxes(exp_dir, run_dir)
        except Exception as e:
            status.data["errors"].append(f"leftover sandbox cleanup failed: {type(e).__name__}: {e}")
        status.data["finished_at"] = _now()
        status.data["total_wall_clock_seconds"] = round(time.monotonic() - start, 1)
        status.save()

    return {"completed": 0, "interrupted": 2}.get(status.data["state"], 1)


# ---------------------------------------------------------------------------
# run: prepare + launch
# ---------------------------------------------------------------------------


def _resolve_int(cli: int | None, overrides: dict[str, Any], key: str, default: int) -> tuple[int, str]:
    if cli is not None:
        return cli, "cli override"
    if key in overrides:
        return int(overrides[key]), "request overrides"
    return default, "runner default"


def prepare_run(
    request_path: str,
    max_parallel: int | None = None,
    max_connections: int | None = None,
    rationale: str | None = None,
    only: list[str] | None = None,
    quarantine_existing_logs: bool = False,
) -> tuple[str, list[str]]:
    """Validate a request, render its commands and create the run directory.

    Parameters
    ----------
    request_path : str
        Path to the contract's request JSON.
    max_parallel, max_connections : int | None
        CLI overrides of the concurrency ceiling (rationale required).
    rationale : str | None
        Recorded verbatim in the Concurrency Decision when the CLI raises the
        ceiling.
    only : list[str] | None
        Restrict the run to these pair ids (a re-run affordance).
    quarantine_existing_logs : bool
        Move stale ``.eval`` files out of a pair's log directory instead of
        refusing to run into it.

    Returns
    -------
    tuple[str, list[str]]
        ``(run_dir, problems)``; ``run_dir`` is empty when problems is not.
    """
    problems: list[str] = []
    request_path = os.path.abspath(request_path)
    try:
        with open(request_path) as f:
            request = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        return "", [f"cannot read request: {e}"]

    problems = validate_request(request)
    if problems:
        return "", problems

    # The worker reads every eval log with Inspect to confirm it succeeded;
    # without it each eval "fails" after running, and preflight excludes all.
    if importlib.util.find_spec("inspect_ai") is None:
        return "", ["inspect_ai is not importable here: launch the runner with `uv run python scripts/execute_evals.py` from the eval's project, not with `--no-project`"]

    overrides = request.get("overrides") or {}
    notes: list[str] = []
    unrecognised = sorted(k for k in overrides if k not in RECOGNISED_OVERRIDES)
    if unrecognised:
        notes.append(f"Unrecognised override keys ignored: {', '.join(unrecognised)}.")
    if (max_parallel is not None or max_connections is not None) and not rationale:
        return "", ["--max-parallel / --max-connections require --rationale (recorded in the Concurrency Decision)"]

    mp, mp_src = _resolve_int(max_parallel, overrides, "max_parallel", DEFAULT_MAX_PARALLEL)
    mc, mc_src = _resolve_int(max_connections, overrides, "max_connections", DEFAULT_MAX_CONNECTIONS)
    pairs = build_pairs(request, mc)
    if only:
        wanted = set(only)
        unknown = wanted - {p.id for p in pairs}
        if unknown:
            return "", [f"--only names unknown pair ids: {', '.join(sorted(unknown))}; known: {', '.join(p.id for p in pairs)}"]
        pairs = [p for p in pairs if p.id in wanted]
        notes.append(f"Run restricted with --only to: {', '.join(p.id for p in pairs)}.")
    notes.extend(sdk_notes(pairs))
    notes.extend(extra_notes(pairs))

    # Run directory under the experiment's artefacts.
    exp_dir = os.path.abspath(request["experiment_dir"])
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = os.path.join(exp_dir, "artefacts", "executor", "runs", f"{request['experiment_name']}_{stamp}")
    n = 1
    base = run_dir
    while os.path.exists(run_dir):
        n += 1
        run_dir = f"{base}_{n}"
    os.makedirs(os.path.join(run_dir, "private"), exist_ok=True)

    # Stale logs: a second .eval in a pair's directory silently doubles the
    # Analyst's pool, so refuse unless told to quarantine.
    for p in pairs:
        stale = sorted(Path(p.log_dir).glob("*.eval")) if os.path.isdir(p.log_dir) else []
        if not stale:
            continue
        if not quarantine_existing_logs:
            problems.append(
                f"{p.log_dir} already holds {len(stale)} .eval file(s); a re-run would append to the "
                "Analyst's pool. Pass --quarantine-existing-logs to move them aside."
            )
            continue
        dest = os.path.join(exp_dir, "logs_quarantined", os.path.basename(run_dir), p.condition)
        os.makedirs(dest, exist_ok=True)
        for s in stale:
            shutil.move(str(s), os.path.join(dest, s.name))
        notes.append(f"Quarantined {len(stale)} stale .eval file(s) from {p.log_dir} to {dest}.")
    if problems:
        shutil.rmtree(run_dir, ignore_errors=True)
        return "", problems

    config = ExecutionConfig(
        max_parallel=mp,
        max_retries=3,
        retry_backoff_seconds=[10, 30, 60],
        command_timeout=int(overrides.get("command_timeout_seconds", DEFAULT_COMMAND_TIMEOUT)),
        preflight_timeout=int(overrides.get("preflight_timeout_seconds", DEFAULT_PREFLIGHT_TIMEOUT)),
    )
    shutil.copy(request_path, os.path.join(run_dir, "request.json"))
    with open(os.path.join(run_dir, "plan.json"), "w") as f:
        json.dump({"pairs": [asdict(p) for p in pairs], "execution": asdict(config)}, f, indent=2)
    status = init_status(
        run_dir, request, request_path, pairs, mp, mp_src, mc, mc_src, rationale,
        bool(overrides.get("skip_preflight", False)), notes,
    )
    status.save()
    return run_dir, []


def launch_detached(run_dir: str) -> int:
    """Start the worker in its own session and return its pid.

    The child is spawned with ``start_new_session`` (the ``setsid`` semantics),
    stdin closed and stdout/stderr redirected to ``<run_dir>/worker.log``, so
    it survives the caller's session ending — a sub-agent's Bash timeout, a
    harness teardown, or the terminal closing.

    Parameters
    ----------
    run_dir : str
        A prepared run directory.

    Returns
    -------
    int
        The worker's pid.
    """
    # Use this script's *unresolved* path: in an installed target it is a
    # symlink into the scaffold repo, and the worker must be found at the same
    # place the caller used.
    script = os.path.abspath(__file__)
    log = open(os.path.join(run_dir, "worker.log"), "ab")
    proc = subprocess.Popen(
        [sys.executable, script, "_worker", run_dir],
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        cwd=os.getcwd(),
        close_fds=True,
    )
    log.close()
    # Record the pid (and its start time, the guard against pid reuse) in a
    # file the worker never writes: touching status.json here would race the
    # worker's own first save. Format: "<pid> <start-time>".
    with open(os.path.join(run_dir, "worker.pid"), "w") as f:
        f.write(f"{proc.pid} {_pid_start_time(proc.pid) or ''}".strip())
    return proc.pid


def _worker_pid_record(data: dict[str, Any]) -> tuple[int | None, str | None]:
    """The worker's pid and start time: from the status file once the worker has
    saved, else from worker.pid.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.

    Returns
    -------
    tuple[int | None, str | None]
        ``(pid, start_time)``; the start time is None when unrecorded.
    """
    if data.get("pid"):
        return int(data["pid"]), data.get("pid_start")
    try:
        with open(os.path.join(data.get("run_dir", ""), "worker.pid")) as f:
            parts = f.read().split()
    except OSError:
        return None, None
    try:
        pid = int(parts[0]) if parts else None
    except ValueError:
        return None, None
    return pid or None, (parts[1] if len(parts) > 1 else None)


def _worker_pid(data: dict[str, Any]) -> int | None:
    """The worker's pid (see `_worker_pid_record`)."""
    return _worker_pid_record(data)[0]


def _worker_alive(data: dict[str, Any]) -> bool:
    """Whether the recorded worker process (not a pid-reusing stranger) runs."""
    return _pid_alive(*_worker_pid_record(data))


def _worker_dead(data: dict[str, Any]) -> bool:
    """True when the run is not terminal and its worker process is gone."""
    if data.get("state") in TERMINAL_STATES:
        return False
    return _worker_pid(data) is not None and not _worker_alive(data)


def _pid_start_time(pid: int | None) -> str | None:
    """The process's start time in clock ticks since boot, or None.

    Field 22 of ``/proc/<pid>/stat``, counted after the last ")" because the
    command name in field 2 may contain spaces. Mirrors
    `launch_subagent._pid_start_time`.

    Parameters
    ----------
    pid : int | None
        A process id.

    Returns
    -------
    str | None
        e.g. ``"1234567"``; None where ``/proc`` is unavailable.
    """
    if not pid:
        return None
    try:
        with open(f"/proc/{pid}/stat") as f:
            stat = f.read()
    except OSError:
        return None
    fields = stat.rsplit(")", 1)[-1].split()
    return fields[19] if len(fields) > 19 else None


def _pid_alive(pid: int | None, start_time: str | None = None) -> bool:
    """True if `pid` exists, is not a zombie, and is the process recorded.

    `os.kill(pid, 0)` succeeds on a zombie (a dead child nobody has reaped),
    so the process state is read from /proc where available. When a start
    time was recorded and the live process's differs, the pid was reused by
    an unrelated process (after a host restart, say) and the worker is dead.

    Parameters
    ----------
    pid : int | None
        A process id.
    start_time : str | None
        The start time recorded with it (`_pid_start_time`), if any.

    Returns
    -------
    bool
        Whether the recorded process is still running.
    """
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if start_time is not None:
        current = _pid_start_time(pid)
        if current is not None and current != start_time:
            return False
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("State:"):
                    return "Z" not in line.split()[1]
    except OSError:
        pass
    return True


# ---------------------------------------------------------------------------
# status / wait / stop commands (their text is rendered in _evals_report.py)
# ---------------------------------------------------------------------------


def find_runs(folder: str) -> list[str]:
    """Every batch run under a folder, oldest first.

    Lets ``status`` take an investigation or iteration folder, so a lead
    checking several runs at once needs one command rather than a loop over
    their ``status.json`` files.

    Parameters
    ----------
    folder : str
        A run directory, or any folder above runs (an investigation, an
        iteration, an ``artefacts/executor/runs`` directory).

    Returns
    -------
    list[str]
        Run directories (each holding a ``status.json``), sorted by the UTC
        timestamp that ends each run id, then path. A run directory itself
        gives just itself.
    """
    if os.path.isfile(os.path.join(folder, "status.json")):
        return [folder]
    runs = []
    for root, dirs, files in os.walk(folder):
        # Raw score-bearing output lives under private/: never walk into it
        dirs[:] = [d for d in dirs if d != "private"]
        if "status.json" in files and os.path.basename(os.path.dirname(root)) == "runs":
            runs.append(root)
    return sorted(runs, key=lambda r: (os.path.basename(r).rsplit("_", 1)[-1], r))


def render_status(data: dict[str, Any]) -> str:
    """Render a compact, score-free status summary (see `_evals_report.status_text`).

    Checks the worker process here, since that is process logic, and leaves
    the text to the report module.

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.

    Returns
    -------
    str
        Multi-line text starting ``run: <run id>  state: …``.
    """
    return status_text(data, pid=_worker_pid(data), alive=_worker_alive(data), died=_worker_dead(data))


def wait_for(run_dir: str, timeout: float, interval: float = 15.0) -> dict[str, Any]:
    """Block until the run is terminal or the timeout elapses; return status."""
    deadline = time.monotonic() + timeout
    while True:
        data = Status.load(run_dir).data
        if data.get("state") in TERMINAL_STATES:
            return data
        if _worker_dead(data):
            # Worker died without writing a terminal state: report it as
            # terminal so a caller polling `wait` is never stranded.
            data["state"] = "failed"
            data.setdefault("errors", []).append(
                f"worker pid {_worker_pid(data)} died before writing a terminal state (see worker.log)"
            )
            return data
        if time.monotonic() >= deadline or _SHUTDOWN.is_set():
            return data
        _SHUTDOWN.wait(min(interval, max(0.0, deadline - time.monotonic())))


def _merge_cleanup(earlier: dict[str, Any] | None, again: dict[str, Any]) -> dict[str, Any]:
    """Combine the worker's clean-up record with a second pass made after it.

    Parameters
    ----------
    earlier : dict | None
        The worker's ``sandbox_cleanup`` record; None when it never wrote one
        (killed before its ``finally``).
    again : dict
        The second pass's record, in the same shape.

    Returns
    -------
    dict
        ``{"removed", "failed", "skipped"}``: everything either pass removed;
        failures and the skip reason from the latest pass that ran, e.g. a
        worker that removed two projects followed by a pass that found none
        gives ``{"removed": ["inspect-a", "inspect-b"], "failed": [], "skipped": None}``.
    """
    if not earlier:
        return again
    ran_again = again["skipped"] is None
    return {
        "removed": sorted(set(earlier.get("removed") or []) | set(again["removed"])),
        "failed": again["failed"] if ran_again else list(earlier.get("failed") or []),
        # Skipped only if neither pass got to look
        "skipped": again["skipped"] if earlier.get("skipped") and not ran_again else None,
    }


STOP_MARKER = "stop_requested"


def _settle_stopped_pairs(status: "Status", run_dir: str) -> bool:
    """After a stop the lead asked for, record each unfinished pair as stopped, keeping its finished samples.

    Inspect writes a ``cancelled`` log when a stop cancels it: the samples that
    finished are whole and usable, and the cut-off ones carry errors. So a
    stopped pair takes its newest log written since the run began, if that
    log is a cancelled one, with its sample counts and shape, and says it was
    stopped on request rather than interrupted by an unexplained signal.

    Parameters
    ----------
    status : Status
        The run's status (updated in place, not saved).
    run_dir : str
        The run directory, which holds the stop marker when a stop was asked for.

    Returns
    -------
    bool
        True when a stop had been asked for and the pairs were settled; False
        (nothing changed) for an interruption nobody asked for.
    """
    marker = Path(run_dir, STOP_MARKER)
    if not marker.exists():
        return False
    when = marker.read_text().strip()
    status.data["stopped_on_request"] = when
    started = status.data.get("started_at")
    since = datetime.fromisoformat(started).timestamp() if started else 0.0

    for e in status.data.get("pairs", {}).values():
        if e.get("state") not in ("pending", "running", "retrying", "interrupted"):
            continue
        e["state"] = "stopped"
        e["errors"] = [f"Stopped on request (`execute_evals.py stop`, {when}); its finished samples are kept"]
        # The pair's own cancelled log, never one left by an earlier run
        log = find_newest_log(e.get("log_dir") or "")
        if not log or os.path.getmtime(log) < since:
            continue
        found = verify_eval_log(e["log_dir"])
        if found.get("status") != "cancelled":
            continue
        e["log_path"] = found["log_path"]
        e["inspect_status"] = "cancelled"
        e["samples_completed"] = found.get("samples_completed")
        e["samples_total"] = found.get("samples_total")
        _apply_shape(e, found["log_path"])
    return True


def stop_run(run_dir: str, timeout: float = 300.0, docker: Any = None) -> dict[str, Any]:
    """Stop a run cleanly: its evals get to remove their own containers first.

    Signals the worker, which asks each running eval to cancel (SIGINT, the
    signal Inspect cleans up on), waits for the run to reach a terminal state,
    then removes any of this experiment's containers still left. Killing the
    processes directly instead leaves every sandbox running.

    Parameters
    ----------
    run_dir : str
        The run directory.
    timeout : float
        Seconds to wait for the worker to finish stopping.
    docker : Callable
        Runs a docker command; None for ``_docker``. Tests pass a stand-in.

    Returns
    -------
    dict
        The run's status data, with ``sandbox_cleanup`` filled in.
    """
    data = Status.load(run_dir).data
    # Mark the stop as asked for before signalling, so the worker (or the
    # settling below) reports it as a stop, not an unexplained interruption.
    # A file of its own: the worker rewrites status.json as it goes.
    if data.get("state") not in TERMINAL_STATES:
        Path(run_dir, STOP_MARKER).write_text(_now())
    if data.get("state") not in TERMINAL_STATES and _worker_alive(data):
        try:
            os.kill(int(_worker_pid(data)), signal.SIGTERM)
        except ProcessLookupError:
            pass
        data = wait_for(run_dir, timeout, interval=5.0)

    # The worker cleans up as it exits; this catches a worker that was killed
    # or never got that far. Containers already removed are simply not found,
    # so the worker's own record of what it removed is kept alongside.
    if data.get("state") in TERMINAL_STATES or not _worker_alive(data):
        status = Status.load(run_dir)
        again = remove_leftover_sandboxes(status.data["experiment_dir"], run_dir, docker)
        status.data["sandbox_cleanup"] = _merge_cleanup(status.data.get("sandbox_cleanup"), again)
        if status.data.get("state") not in TERMINAL_STATES:
            # The worker died before it could settle its pairs itself
            _settle_stopped_pairs(status, run_dir)
            status.data["state"] = "interrupted"
            status.data["finished_at"] = _now()
        status.save()
        data = status.data
    return data


# ---------------------------------------------------------------------------
# Draft report (rendered section by section in _evals_report.py)
# ---------------------------------------------------------------------------


def render_report(data: dict[str, Any]) -> str:
    """Assemble the draft Executor report from a status file (see `_evals_report.draft_report`).

    Parameters
    ----------
    data : dict
        Contents of ``status.json``.

    Returns
    -------
    str
        The markdown report, starting at ``### Summary``.
    """
    # Read at call time, as the report did when it lived here
    defaults = RunnerDefaults(
        max_parallel=DEFAULT_MAX_PARALLEL,
        max_connections=DEFAULT_MAX_CONNECTIONS,
        preflight_timeout=DEFAULT_PREFLIGHT_TIMEOUT,
        preflight_slow_factor=PREFLIGHT_SLOW_FACTOR,
    )
    return draft_report(data, defaults)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    parser = argparse.ArgumentParser(description="Prism eval batch runner (score-free).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="validate a request, build commands, launch detached")
    p_run.add_argument("request")
    p_run.add_argument("--foreground", action="store_true", help="run the batch inline instead of detaching")
    p_run.add_argument("--max-parallel", type=int, default=None)
    p_run.add_argument("--max-connections", type=int, default=None)
    p_run.add_argument("--rationale", default=None, help="required with --max-parallel/--max-connections")
    p_run.add_argument("--only", default=None, help="comma-separated pair ids to (re-)run")
    p_run.add_argument("--quarantine-existing-logs", action="store_true")

    p_status = sub.add_parser("status", help="print the run's score-free status")
    p_status.add_argument("run_dir", help="a run directory, or a folder above runs (investigation, iteration): every run under it")
    p_status.add_argument("--json", action="store_true")

    p_wait = sub.add_parser("wait", help="block until the run is terminal or --timeout elapses")
    p_wait.add_argument("run_dir")
    p_wait.add_argument("--timeout", type=float, default=540.0, help="seconds (default 540, under a 10-minute tool cap)")
    p_wait.add_argument("--interval", type=float, default=15.0)
    p_wait.add_argument("--json", action="store_true")

    p_report = sub.add_parser("report", help="render the draft report from the status file")
    p_report.add_argument("run_dir")

    p_stop = sub.add_parser("stop", help="stop a run cleanly, removing the sandbox containers it leaves")
    p_stop.add_argument("run_dir")
    p_stop.add_argument("--timeout", type=float, default=300.0, help="seconds to wait for the evals to stop (default 300)")

    p_worker = sub.add_parser("_worker", help=argparse.SUPPRESS)
    p_worker.add_argument("run_dir")

    args = parser.parse_args(argv)

    if args.cmd == "run":
        only = [s.strip() for s in args.only.split(",") if s.strip()] if args.only else None
        run_dir, problems = prepare_run(
            args.request,
            max_parallel=args.max_parallel,
            max_connections=args.max_connections,
            rationale=args.rationale,
            only=only,
            quarantine_existing_logs=args.quarantine_existing_logs,
        )
        if problems:
            print(json.dumps({"status": "error", "errors": problems}, indent=2))
            return 1
        if args.foreground:
            code = run_worker(run_dir)
            print(render_status(Status.load(run_dir).data))
            return code
        pid = launch_detached(run_dir)
        receipt = {
            "status": "launched",
            "run_dir": run_dir,
            "pid": pid,
            "status_file": os.path.join(run_dir, "status.json"),
            "worker_log": os.path.join(run_dir, "worker.log"),
            "pairs": Status.load(run_dir).data["pair_order"],
            "next": f"uv run python scripts/execute_evals.py wait {shlex.quote(run_dir)} --timeout 540",
        }
        print(json.dumps(receipt, indent=2))
        return 0

    if args.cmd == "status":
        runs = find_runs(args.run_dir)
        if not runs:
            print(f"no batch runs (status.json under a runs/ folder) found in {args.run_dir}", file=sys.stderr)
            return 1
        datas = [Status.load(r).data for r in runs]
        if args.json:
            print(json.dumps(datas[0] if len(datas) == 1 else datas, indent=2))
        else:
            print("\n\n".join(render_status(d) for d in datas))
        # Terminal only when every run is: one still going means keep waiting
        return 0 if all(d.get("state") in TERMINAL_STATES for d in datas) else 3

    if args.cmd == "wait":
        data = wait_for(args.run_dir, args.timeout, args.interval)
        print(json.dumps(data, indent=2) if args.json else render_status(data))
        return 0 if data.get("state") in TERMINAL_STATES else 3

    if args.cmd == "report":
        data = Status.load(args.run_dir).data
        text = render_report(data)
        with open(os.path.join(args.run_dir, "draft_report.md"), "w") as f:
            f.write(text)
        print(text)
        return 0

    if args.cmd == "stop":
        data = stop_run(args.run_dir, args.timeout)
        cleanup = data.get("sandbox_cleanup") or {}
        print(f"state: {data.get('state')}")
        print(f"leftover sandboxes removed: {', '.join(cleanup.get('removed') or []) or 'none'}")
        if cleanup.get("failed"):
            print(f"could not remove: {', '.join(cleanup['failed'])}")
        if cleanup.get("skipped"):
            print(f"cleanup skipped: {cleanup['skipped']}")
        return 0 if data.get("state") in TERMINAL_STATES else 3

    if args.cmd == "_worker":
        return run_worker(args.run_dir)

    return 2


if __name__ == "__main__":
    sys.exit(main())
