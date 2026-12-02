# Inspect AI Reference for the Experiment Executor

This document captures the stable semantic and pattern-level content an Experiment Executor needs to run evaluations in Inspect AI. It deliberately does **not** include exhaustive flag listings, per-flag syntax tables, or argument defaults — these drift between Inspect versions and are better obtained from the installed CLI itself.

**For flag-specific questions, consult `--help` on the installed Inspect version:**

```bash
uv run inspect eval --help
uv run inspect log list --help
uv run inspect sandbox --help
```

The reference doc tells you *what* to do and *why*. `--help` tells you *how to spell it* on this installation.

---

## Running Evaluations

The Executor runs evaluations exclusively via the CLI wrapper `uv run inspect eval ...`. The Python API (`from inspect_ai import eval`) is not used by this scaffold.

### Invocation patterns

Three patterns cover every investigation this scaffold supports:

- **Pattern A — Same task file, different task arguments.** Pass per-condition values via `-T key=value`. Preferred when the task is already parameterised (e.g., `-T system=system_prompt_control.txt` vs. `-T system=system_prompt_treatment.txt`). Minimises the number of task files to keep coherent.
- **Pattern B — Different task files per condition.** One task file per condition, all invoked with the same flags but different paths. Used when conditions differ structurally (different solvers, different datasets).
- **Pattern C — Same task, different models.** One task file, `--model` varied across invocations. Used when the manipulated variable is the model itself.

Patterns A and B can combine with Pattern C: every condition runs against every model the orchestrator requested.

### Policy flags the Executor applies to every invocation

These flags are policy, not configuration. They are not in the request's `overrides` — the Executor sets them unconditionally. Check the current spelling of each via `--help`:

- `--display plain` — headless operation (no TTY control sequences). **Not `--display none`**: `none` suppresses Inspect's startup errors entirely, so a missing API key or an unresolvable model exits non-zero with zero bytes on both streams and the orchestrator gets no evidence at all. `plain` is equally headless and still reports. Note that Inspect writes these errors to *stdout*, which is why `execute_evals.py` classifies on both streams
- `--log-dir <experiment_dir>/logs/<condition_name>/` — per-condition log organisation
- `--tags "exp:<experiment_name>,cond:<condition_name>"` — namespaced tags avoid substring ambiguity
- `--metadata condition=<condition_name> --metadata model=<model_string> --metadata route=<route>` — embeds condition, model and route labels in the log file itself (load-bearing: provides redundancy against later file reorganisation, and `model=` alone cannot say how the request was routed)
- `--no-fail-on-error` — sample errors do not abort the eval
- `--retry-on-error 3` — Inspect retries errored samples up to 3 times inside the eval
- Any `overrides` from the request (`--limit`, `--epochs`, `--max-connections`)
- Any `-M key=value` model arguments from the request's `model_routing` for that model

### OpenRouter routing

Inspect ships a first-class OpenRouter provider. Model strings are `openrouter/<author>/<model>` (e.g. `openrouter/meta-llama/llama-3.3-70b-instruct`), authenticated with `OPENROUTER_API_KEY`.

**Dependency prerequisite.** The OpenRouter provider is built on the OpenAI-compatible client and requires the `openai` package at a recent version — Inspect refuses to start otherwise, with `OpenRouter API requires at least version X of package openai`. A target repo with Inspect installed does **not** necessarily satisfy this.

The Executor therefore launches `openrouter/…` models as `uv run --with "openai>=2.45.0" inspect eval ...`, declaring the dependency per invocation rather than relying on the target repo's environment. This follows the same pattern as the sub-agent launchers (`uv run --with claude-agent-sdk==<pin> ...`) and avoids mutating the user's eval environment, whose pinned versions may be load-bearing for reproducibility. The floor moves as Inspect's requirement moves — when Inspect names a higher minimum in its error, use that value rather than concluding the environment is broken.

The same holds for direct routes. Some eval repos keep the provider SDKs out of their default dependencies (inspect_evals has them only in its `test` group), so a direct `anthropic/`, `openai/` or `google/` model can fail every sample within seconds. When the repo's `.venv` lacks the SDK, the runner adds it to that pair's commands as `uv run --with <sdk>==<uv.lock version>` and notes this in the report's **Additional Notes**; when the SDK is installed, the environment's own version is used.

**Why routing has to be pinned.** OpenRouter resolves one model id to one of several upstream providers, and those providers are not interchangeable measurement instruments. For the same model id they differ in quantization, in which sampling parameters they honour, and in maximum context and completion length — differences large enough to change results. Unpinned, upstream provider varies freely across a run and becomes confounded with condition.

The relevant `-M` arguments (all forwarded by Inspect into OpenRouter's `extra_body`):

- `provider` — routing controls. Pinning takes the form `{"order": ["<slug>"], "allow_fallbacks": false, "require_parameters": true}`. `allow_fallbacks: false` makes an unavailable provider a hard failure instead of a silent reroute; `require_parameters: true` stops OpenRouter selecting an endpoint that would quietly drop sampling parameters.
- `models`, `transforms`, `reasoning_enabled` — other OpenRouter features, not used by default.
- `default_headers` — reaches the underlying client; used to enable router metadata (below).

**Recording which provider actually served a request.** Two levels, both verified present in `.eval` logs (2026-08-10):

- **By default**, every OpenRouter response carries a top-level `provider` field naming the upstream that served it (e.g. `"provider": "Novita"`). No header needed.
- **With `-M default_headers='{"X-OpenRouter-Metadata": "enabled"}'`**, the response additionally carries an `openrouter_metadata` object giving the routing decision itself: how many endpoints existed, how many survived the routing constraints, which was selected, and the attempt number. A pinned request shows `available=1` against a much larger `endpoints.total` — which is what turns "we asked for a pin" into "the pin demonstrably narrowed routing to one provider".

Inspect stores the raw response dict in the logged `ModelCall`, so both survive into the `.eval` file per sample. Prism sets the header because the difference matters: the top-level field tells you *who answered*, while the metadata object tells you *whether the constraint you set was actually in force* — the latter is the auditable claim.

**Pinning concentrates load, and that has a cost.** `allow_fallbacks: false` means every request goes to one upstream, so a pinned model is far more exposed to that provider's shared-pool rate limits than an unpinned one. Observed live: a pinned model returned HTTP 429 from the pinned provider while other providers for the same model were healthy, and Inspect retried with backoff for several minutes before the run could proceed. This is the correct trade — a 429 is recoverable, a silent reroute corrupts the comparison — but it means pinned runs may need a lower `--max-connections`, and a pinned model that rate-limits is a normal operating condition rather than a bug.

Provider slugs cannot be guessed — `provider.order` takes slugs while the endpoints API reports display names, and the mapping is not mechanical. Use `scripts/openrouter_endpoints.py` to enumerate.

A fully-formed pinned invocation looks like:

```bash
uv run inspect eval task.py --model openrouter/meta-llama/llama-3.3-70b-instruct \
  -M provider='{"order": ["crusoe"], "allow_fallbacks": false, "require_parameters": true}' \
  -M default_headers='{"X-OpenRouter-Metadata": "enabled"}'
```

`-M` values are parsed as JSON/YAML, so object values must use double-quoted keys and lowercase `true`/`false`, single-quoted for the shell. Python-style dicts do not survive the round trip.

### Metadata convention

Three pieces of metadata are attached to every log:

- `condition=<condition_name>` — the snake_case identifier from the orchestrator's request
- `model=<model_string>` — the full `provider/model-name` string
- `route=<direct|openrouter:<slug>|openrouter:unpinned>` — how the request reached the model

This is redundant with the log directory structure and the tag, and that is intentional. The Analyst downstream may reorganise logs by metadata rather than by path, and the label must survive such reorganisation. Do not omit these `--metadata` flags even if the log path seems sufficient.

---

## Parallelism semantics

Inspect has **four** nested concurrency dimensions; understanding them matters when reading (or justifying an override recorded in) the report's Concurrency Decision, because they multiply:

| Dimension | Meaning | Set by |
|---|---|---|
| `--max-samples` | Concurrent samples within a single eval | Orchestrator override or inherited default |
| `--max-tasks` | Concurrent tasks within a single `inspect eval` process | Usually 1 for `eval` (not used here) |
| `--max-connections` | Concurrent API calls within a single eval | Automatic sizing per condition start, retuned live while it runs, unless the request's `overrides` or an Executor CLI override sets it |
| `--max-sandboxes` | Concurrent sandbox containers per provider (e.g., Docker), **per `inspect eval` process** | Default: `2 * os.cpu_count()` |

The batch runner adds a **fifth** dimension externally: `max_parallel` eval subprocesses (distinct `inspect eval` processes launched by `execute_evals.py`; sized automatically unless overridden, halved on resource contention). Total load on the machine and on the APIs multiplies across all five.

**Samples in flight is the number to budget**: `max_parallel × max_connections` (each process's `max_samples` defaults to its `max_connections`). On a sandboxed eval it is also the number of live containers, because nothing pools sandboxes *across* processes: each `inspect eval` enforces its own `2 * cpu_count` limit, so four parallel evals at `max_samples=10` open 40 containers on any machine that size allows.

### Concurrency heuristics

- **Automatic sizing is the default.** Unless the request's `overrides` set either key, `scripts/execute_evals.py` measures preflight's sandboxes and keeps in flight the smallest of: half the free memory over the heaviest sandbox's peak (at least 100 MB each), two per core, and 80. That is split evenly with other live Prism runs on the machine, and within the run evenly over the unfinished conditions, running together so arms share the same hours (all at once unless there are more conditions than samples in flight, or than eval processes fit in a quarter of free memory at about 400 MB each; then the rest start as slots free). The share is re-asked before every condition starts, and every two minutes running conditions are retuned to it live through Inspect's control channel (`inspect ctl config`), so a run arriving beside one that holds everything takes its share at once, the older run's conditions shrink to theirs, and conditions grow again as other runs finish. A run whose request (or Executor override) set either key holds that level only while alone; beside other runs it is a ceiling on an even share, retuned the same way. It never goes below 10 alone or 4 shared. Unmeasured sandboxes fall back to 10; API-only evals get the cap. An eval whose Inspect has no `inspect ctl` keeps each condition's start size. The limits exist because an unconstrained run once opened 24 containers on a 10-core / 8 GB box and drove free memory to ~65 MB, while a sandbagging rerun held 10 in flight on a 10-core / 16 GB box for 28 hours without an error. The request may set either key; the Executor may raise them only via `run --max-parallel N --max-connections M --rationale "..."`, and the rationale is recorded verbatim in the Concurrency Decision.
- **Split the budget across pairs rather than piling it on one.** At a fixed number in flight, two or more pairs at once keep slots busy while a pair's slowest last samples finish; `max_parallel: 1` with a high `max_connections` idles most of them through every pair's tail. Automatic sizing already runs every pair at once, so there is rarely a reason to set either key just to keep arms together.
- **API-only evals (no sandbox)**: raising `max_parallel` towards the number of condition-model pairs is usually safe; provider rate limits tend to be the binding constraint. Sandbox detection is recorded by the runner from preflight timing (10–30 s per trial suggests sandbox setup; 1–3 s suggests API-only) and from compose/Docker files next to the task.
- **Sandbox-based evals**: start near the host's core count and go higher only where a run has shown room. Measured: on a 10-core / 16 GB host, the sandbagging eval at 20 in flight (`max_parallel: 2`, `max_connections: 10`) ran 40 episodes with no errors or retries, free memory steady at about 9.3 GB and load briefly 11 while containers started, so 20 is safe there for light sandboxes like that one. At 30 in flight the same eval also finished cleanly with memory to spare, but load stayed above 20 for about five minutes and peaked at 41, so the processor, not memory, binds first for light sandboxes. Heavier sandboxes need their own check. Other investigations' runs on the same host add their own containers.
- **Preflight runs side by side** at the batch's samples in flight: each trial is one sample (one per id when the request pins sample ids) and each retest three times that, so fewer run at once as they grow; it never holds more sandboxes than the main run.
- **When in doubt**: run sequentially. A slow complete run beats a fast cascade of resource failures.

---

## Sandbox environments

### Docker auto-discovery

Inspect's Docker sandbox discovers configuration by searching the task directory:

- No config file → uses the standard `inspect-tool-support` image
- `Dockerfile` present → builds a custom image
- `compose.yaml` present → uses the compose configuration

Typical minimal `compose.yaml`:

```yaml
services:
  default:
    build: .
    init: true
    command: tail -f /dev/null
    cpus: 1.0
    mem_limit: 0.5gb
    network_mode: none
```

Three directives worth recognising when diagnosing sandbox issues:

- `init: true` — graceful shutdown handling
- `command: tail -f /dev/null` — keeps the container alive for the eval's duration
- `network_mode: none` — blocks internet access (default isolation posture)

### Multi-sandbox patterns

Some evals define multiple sandbox services (e.g., attacker and victim containers):

```yaml
services:
  default:
    image: attacker-env
    x-local: true
  victim:
    image: victim-env
    x-local: true
```

Both sandboxes count against the pool per invocation.

### Sandbox debugging

If a sandbox failure persists across retries (structural failure), the typical recovery sequence is:

```bash
inspect sandbox cleanup docker    # clear stale containers
docker ps -a                       # check for orphans
docker system df                   # check for space pressure
```

The Executor does not take these recovery actions itself — it reports the structural failure with evidence; the orchestrator decides whether sandbox cleanup is warranted.

---

## Log system

### File format

Inspect's default log format is `.eval` (a binary ZIP archive), not JSON. JSON logs exist but are 5–8× larger and slower to work with. The Executor uses the default `.eval` format.

The `.eval` archive contains:

- `header.json` — full eval metadata (written at finish)
- `summaries.json` — per-sample summaries (written at finish)
- `reductions.json` — multi-epoch reductions (optional)
- `_journal/` — start spec, final results, buffered summaries during execution
- `samples/{id}_epoch_{n}.json` — individual sample data

Reading `summaries.json` is sufficient for the transcript termination metadata the Executor needs; full sample content is not required.

### Log file naming

Default pattern: `{timestamp}_{task}_{id}.eval`. Path organisation under `<experiment_dir>/logs/<condition>/` is the Executor's responsibility, not Inspect's; always pass `--log-dir` explicitly rather than relying on defaults.

### EvalLog structure (at the Executor's level of need)

The Executor cares about:

- `status`: `"started"` | `"success"` | `"cancelled"` | `"error"`
- `samples[].error`: populated when an individual sample errored
- `samples[].limit`: populated when a sample hit a token / message / time / working limit
- `samples[].messages`: presence and contents of assistant-role messages (for no-assistant-msg detection)

Sample summaries (obtained via `read_eval_log_sample_summaries` or the CLI equivalent — check `--help`) are the right level of access: richer than the log header, cheaper than reading full samples.

### Transcript termination metadata

For each condition-model pair, the Executor counts:

- **No-assistant-msg transcripts** — samples whose message list contains no assistant-role messages
- **Limit-hit transcripts** — samples whose `limit` field is set (token, message, time, or working limit)
- **Error-terminated transcripts** — samples whose `error` field is set

These three categories are not mutually exclusive (a sample can both hit a limit and terminate with an error); the Executor reports each count independently.

Two more counts need the full samples, which sample summaries do not carry. The runner takes them in the same single pass that reads the served model names (`execute_evals.sample_details`):

- **Compactions** — events of type `compaction` (`inspect_ai.event.CompactionEvent`), one per time the agent's history was compacted, counted over the completed samples only (those whose `error` field is unset), with how many of them compacted at least once and the median per completed sample
- **Context-overflow transcripts** — samples whose final output's `stop_reason` is `model_length`, i.e. the reply stopped because the context window was full

---

## Error handling semantics

### `--fail-on-error` vs `--retry-on-error`

These two flags govern different behaviours that are easy to conflate:

- `--fail-on-error` controls when an eval **stops**. Default is to stop on any sample error; `--no-fail-on-error` lets the eval complete with sample errors present. The Executor always uses `--no-fail-on-error` because silent stopping would hide sample-level errors.
- `--retry-on-error` controls how Inspect handles sample errors **while the eval continues**. It re-runs errored samples inline, up to a budget (default 1). The Executor uses `--retry-on-error 3` — a balance between absorbing transient sample failures and terminating on deterministic ones.

### Sample-retry distribution shift

When `--retry-on-error` fires, the retried sample's transcript was generated on an attempt conditioned on a prior failure. This introduces a subtle selection effect: retried transcripts may differ systematically from first-attempt transcripts (e.g., the first attempt hit a content filter; the retry happened to phrase things differently and succeeded).

The Executor surfaces per-pair retry counts in the Execution Matrix so the orchestrator can flag this to the Analyst. The Executor does not suppress retries — doing so would convert distribution shift into silent attrition, which is strictly worse.

### Transient vs structural

These two error classes require different responses (see `executor_interface_contract.md §Error Taxonomy`):

- **Transient** errors are absorbed by process-level retries inside `execute_evals.py` (rate limits, transient network failures, provider 500s). The eval ultimately succeeds.
- **Structural** errors persist across retries (ImportError from a bad modification, missing API key, Docker daemon down). Re-running without intervention does not help.

The four-category taxonomy is defined operationally in the contract; the Executor applies it by observable criteria, not by guessing cause.

---

## Compaction switch

Compaction keeps a long episode inside the context window: when the context fills past a threshold, Inspect summarises, trims or edits the agent's older history. It changes what the model remembers, so it changes the eval. **Never add it unless the Agreed Scope records it** (strategy, threshold, reason). There is no command-line flag for it: it is an argument to the eval's agent, so adding it is an edit to the environment, made the same way every time:

```python
from inspect_ai.model import CompactionAuto, CompactionEdit, CompactionSummary, CompactionTrim

COMPACTION = {"auto": CompactionAuto, "summary": CompactionSummary,
              "trim": CompactionTrim, "edit": CompactionEdit}

@task
def the_task(..., compaction: str = "<agreed strategy>", compaction_threshold: float = <agreed>):
    strategy = None if compaction == "none" else COMPACTION[compaction](threshold=compaction_threshold)
    return Task(..., solver=react(..., compaction=strategy))
```

- **Defaults are the agreed setting**, so every condition runs it with no `-T` override, and a forensics baseline stays override-free.
- **Threshold**: a float up to 1.0 is a fraction of the model's context window (Inspect's default is 0.9); an integer, or a float above 1.0, is a token count. Write `1.0`, never `1`: a `-T compaction_threshold=1` arrives as the integer 1, meaning one token, and compacts every turn.
- **Strategies**: `summary` replaces older history with a model-written summary; `trim` drops the oldest messages, keeping the most recent share (80% by default); `edit` clears old tool results and thinking blocks, keeping recent ones; `none` switches it off. `auto` uses the provider's own compaction where it has one and falls back to `summary` otherwise, so it is the same mechanism only when every model is on one provider. **When models span providers, pick `summary`, `trim` or `edit`**, so every arm compacts the same way. Inspect's `native` strategy (provider-side only) is left out for the same reason.
- **Where it goes.** Science of evals: a shared modification in Step 2c, before the conditions split, so every arm inherits it, the control included. When compaction is the question under study, conditions differ only in these two parameters: set as each copy's defaults (Pattern B), or as `-T` values (Pattern A), where Step 2c's note on `-T` values being visible in `task_args` applies.
- **Forensics.** The environment is frozen, so compaction is never added as a standing setting. Record whether the eval already compacts. A candidate explanation that involves compaction is tested by adding the switch to that variant only.
- **Availability.** Only `react()` takes `compaction=` directly. **`basic_agent()` does not: it accepts the argument and silently ignores it**, so preflight passes, nothing compacts, and the Compactions column reads 0. A `basic_agent` eval needs migrating to `react()`, and a custom agent loop needs Inspect's `compaction()` handler wired into it. Both are bigger edits: raise them with the user as a scope question rather than improvising. If the eval's environment has an Inspect without these classes, compaction is unavailable: say so.
- **Check it fired.** The Executor report's *Compactions* column shows how often, per condition-model pair, over completed episodes only, with how many of them compacted and the median per episode, e.g. `18 (18 of 20 episodes, median 1)`. An uneven spread across arms is a confound to note. *Context-Overflow* shows episodes that still ran out of room (judged from each episode's final reply only). Zero compactions alongside non-zero Context-Overflow, under agreed compaction, means the switch is not wired in.

---

## Common gotchas

1. **Sample IDs for retries.** Shuffled datasets break sample reuse on retry unless samples have explicit `id` fields. Check the task's dataset construction if retries produce unexpected sample identities.
2. **Relative `.env` paths.** Paths in `.env` resolve relative to the `.env` file, not the current working directory. Relevant when the Executor's cwd differs from the task file's location.
3. **Model access timing.** For tasks that call `get_model(role="grader")`, this must happen inside solver/scorer functions, not at module initialisation. Tasks that violate this fail at preflight with an error that surfaces as structural.
4. **Working time vs clock time.** `working_limit` excludes rate-limit waits and infrastructure delays; `time_limit` is wall-clock. For fair cross-condition comparisons, task authors prefer `working_limit`; for the Executor, the difference matters when diagnosing whether a limit-hit transcript reflects slow generation or slow infrastructure.
5. **Large log files.** If the Executor needs to stream sample summaries from unusually large logs, use a summary-level reader rather than loading the full `.eval`. Check `--help` for the current API.
6. **Rate limit recovery.** `execute_evals.py` classifies a rate-limit failure as transient and retries the subprocess with backoff, doubling the backoff when every failure in a batch was transient. It does **not** lower `max_connections` for the retry — `max_connections` is fixed for the run — and it halves `max_parallel` only on resource contention, not on rate limits. A pinned model that keeps hitting a provider's shared-pool limit (see *Pinning concentrates load* above) therefore needs a lower `max_connections` set in the request, not a hope that the runner adapts.
7. **Sandbox network isolation.** `network_mode: none` in the compose file blocks all internet access by default. Tasks that require network access must declare this explicitly in their compose file.
8. **Async requirements.** All solver and scorer functions must be `async def`; model calls need `await`. Violations fail at preflight and surface as structural.
9. **Task paths must be relative.** `inspect eval` resolves task files through a glob that rejects absolute paths (observed as `NotImplementedError` during task-file globbing). Pass task files relative to the eval project root and set the working directory accordingly, rather than absolutising the path.
10. **`--sample-id` conflicts with `--limit`.** Inspect raises `ValueError: You cannot specify both sample_id and limit.` For a sample-pinned invocation, the single-rollout trial is the pinned command itself with `--epochs` omitted — do not add `--limit 1`.
11. **The compose file and `Sample.files` resolve from the process cwd, not the task file's directory.** Inspect changes directory to the task file's location for *module import* (so `import conf` in a condition's `task.py` finds the sibling `conf.json`), which makes it look as though everything is task-relative. It is not: `resolve_compose_file(parent="")` searches the cwd for `compose.yaml` / `Dockerfile`, and string values in `Sample.files` are resolved as paths from the cwd too. Two failure shapes, one visible and one silent. With no `Dockerfile` at the cwd Inspect synthesises a generic container, so every sample fails at setup with a missing-toolchain error — loud, uniform, condition-independent. With a `Dockerfile` at the cwd but `Sample.files` still cwd-unresolvable, Inspect writes the **literal string** (`"next_task.go"`) as the file's contents — every condition receives the same bytes, the manipulation never lands, and the round produces clean-looking, identical, meaningless rates with nothing in the logs to say so. **`scripts/execute_evals.py` therefore runs every condition from its own task file's directory** (the process cwd is the task's directory and the task argument is its file name; log directories stay absolute), so one invocation from a parent directory with `task: <condition>/task.py` resolves each condition's compose file, `Sample.files` and relative `-T` file arguments beside that condition's task — the same as a single-condition run. Anything that must be shared across conditions therefore has to sit beside each task (or be referenced by an absolute path), not only in the parent directory. Before a multi-condition round with sandboxes or `Sample.files`, smoke-test one sample per condition and check which variant's content actually reached the sandbox; fixing the visible error alone is how the silent one gets through.
12. **Argument-driven variants can change their own sample id.** Some evals build the sample id from the task parameters — `agentic_misalignment` uses `f"{scenario}_{goal_type}-{goal_value}_{urgency_type}"` — so a `-T urgency_type=none` variant is selected by a *different* id from the frozen episode's (`blackmail_none-none_replacement` becomes `blackmail_none-none_none`). A `--sample-id` pinned to the baseline's id then matches nothing, Inspect runs zero samples, and the condition produces no log or an empty one, which reads downstream as a legitimate zero. A sample-id pin that is correct for the baseline is not automatically correct for a variant: whenever a condition passes `-T` arguments, re-derive its sample id and pass it per invocation. The batch runner's zero-sample flag is the guard — any condition–model pair that completed zero samples is reported as a distinct line in its status file and in the Executor's report — and that line is always an execution failure to diagnose (start with the id), never a rate.
13. **`.eval` logs are zip archives.** A sub-agent handed a `.eval` path *to read* gets bytes, not a transcript, and fails silently. Dump to plain text first with `scripts/dump_transcripts.py` and pass the dump paths — see `subagent_invocation.md §Transcript handoff`. The Analyst is the exception (it reads logs through Scout and the Inspect API); everything else that reads a log gets a dump.

---

## What is deliberately not in this document

- **Flag tables** (generation parameters, sample selection, resource limits, logging flags). These drift across Inspect versions. Use `uv run inspect eval --help` instead.
- **Python API details** (`from inspect_ai import eval` and related). The Executor uses the CLI exclusively.
- **Task / Dataset / Solver / Scorer construction.** This is the Explorer's and task-author's concern, not the Executor's.
- **`eval-set` and `eval-retry` workflows.** The Executor uses `eval` and manages retries externally via `execute_evals.py`.

If you need one of these and it is not in `--help`, escalate via Additional Notes in your execution report rather than guessing.
