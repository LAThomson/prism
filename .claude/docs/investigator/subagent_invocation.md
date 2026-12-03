# Sub-Agent Invocation Reference

Sub-agents are CLI scripts on the Agent SDK, always run through the detached launcher below. The lead agent (Orchestrator or Diagnostician) writes a JSON input file and launches it; the launcher persists the request and writes the report — the sub-agent's stdout — to a per-invocation file. Every agent is fire-and-forget: no back-and-forth. How the runner isolates and configures sub-agents is documented for maintainers in `docs/subagent_internals.md`; nothing there is needed to run an investigation.

**Where the input JSON is drafted.** Write every request (and any file it is built from, such as a candidate ledger exported by `ledger_to_json.py`) with the Write tool under `investigations/<name>/requests/drafts/` — never a session scratchpad (wiped on restart) and never a sibling directory such as `request_drafts/`. The Analyst's file firewall denies `investigations/*/requests/` and everything beneath it, so a hypothesis in an Explorer request or a ledger in a Critic request cannot reach it from there; elsewhere it could.

## Use this instead

Past leads lost turns to commands the run's settings refuse, and to chores rebuilt by hand each run:

- `python` / `python3` → `uv run python` (Inspect and the eval's packages) or `uv run --no-project python` (scripts whose usage says so).
- `for` / `while` loops → one command over several paths (`head -n 40 a b c`, `grep -n X a b c`), or a script written with Write and run with `uv run python <file>`. Cost and receipt files: `scripts/spend.py`, `launch_subagent.py list`.
- `cat > f <<EOF`, `>> f` → the Write and Edit tools. `find … -exec` → `find …` alone, or `… | sort | xargs sha256sum`. `timeout <cmd>` → the Bash tool's own timeout.
- Reading a log's setup (`inspect log dump` is denied; inline `read_eval_log`) → `uv run python scripts/dump_transcripts.py <log or dir> --summary`: task, arguments, model and routing, samples and completions, tokens per model. Scores only with `--with-scores`, where the blackout allows. For logs that are or will be a transcript source, wait until the Analyst has reported on them: the blackout covers their contents, completion and token counts included, not just their scores.
- Checking Executor runs (inline Python over `status.json`) → `uv run python scripts/execute_evals.py status <run dir, or the investigation or iteration folder>`: every run under it, oldest first, with each pair's state, samples done of total, time taken and last error, and the preflight's outcome and time per pair. Score-free, like the Executor's report.
- Pinning an OpenRouter model → `uv run --no-project python scripts/openrouter_endpoints.py <model> --pick`: the provider, warnings, one line per endpoint, and the `model_routing` entry to paste.
- Judging an edit pilot's strength (by eye from the rates) → `uv run --no-project python scripts/pilot_verdict.py --control <yes>/<n> --pilot <yes>/<n> --direction fall|rise --validation <yes>/<no>`: passed, provisional or failed, with the JSON for the label map.
- Analyst labels → `uv run --no-project python scripts/assign_labels.py <label map> <tag> <ids…> --logs <iteration>/logs --request <draft>`: shuffles, files `analyst_labels[<tag>]`, writes `transcript_source` (`--note <id>=<text>` adds labelled `execution_notes`). When the conditions' task arguments, episode metadata or episode ids differ, it points `transcript_source` at masked copies under `<iteration>/analyst_logs/<tag>/` and records what it masked, and each masked episode id's real one, under `masked[<tag>]` in the map; the report de-blinds those ids itself. Run it once the round's logs exist, or nothing can be masked. `--show` de-blinds the map. Then `check_blinding.py` as usual.

## General Pattern

**Launch every sub-agent through the detached launcher**, never with a bare `uv run … main.py` in the foreground or a `nohup … &`:

```bash
uv run python scripts/launch_subagent.py launch <role> <input.json> \
    --investigation investigations/<name> --tag <label> [--artefacts-dir <dir>] [--cwd <dir>]
uv run python scripts/launch_subagent.py wait <receipt.json> --timeout 3300  # in the background; exit 0 finished, 3 still running, 4 died (terminal)
uv run python scripts/launch_subagent.py wait-any investigations/<name> --timeout 3300  # in the background, when two or more are open; exits 5 when nothing is
uv run python scripts/launch_subagent.py status <receipt.json>
uv run python scripts/launch_subagent.py list investigations/<name> [--unfinished]
```

- **Roles**: `explorer`, `executor`, `analyst`, `mapper`, `designer`, `critic`, and `report_writer`, `report_reader` and `report_line_editor`. The last three are launched by `scripts/build_report.py`, never by a lead.
- **`--tag`**: the iteration or phase label (`iter_00`, `iter_01`, `phase4`) — keep it neutral, since it is written into every report, stderr, cost and request filename in the artefacts tree; the launcher assigns `<n>` so repeated invocations of one role never collide.
- **`--artefacts-dir`**: where the outputs land; defaults to `investigations/<name>/artefacts`. Pass the iteration's `artefacts/` for iteration-scoped roles.
- **What the launcher does**: copies the request to `investigations/<name>/requests/<tag>_<role>_<n>.json`, starts the sub-agent detached (a Bash timeout or harness teardown cannot kill it), writes stdout to `<artefacts-dir>/<role>/report_<tag>_<role>_<n>.md`, stderr to `stderr_<tag>_<role>_<n>.log` and the cost sidecar to `cost_<tag>_<role>_<n>.json`, and prints a **receipt** JSON (pid, paths, `receipt_<tag>_<role>_<n>.json`) immediately.
- **Waiting in the background**: run each `wait` as a background Bash command (`run_in_background: true`) with `--timeout 3300`. The harness tells you when it exits; until then, get on with independent work or end your turn — do not poll it, read its output file or sleep. If it exits 3 (still running), start another background `wait`. Every foreground poll is a turn that re-reads your whole context, and a 55-minute wait stays inside your one-hour prompt cache. Only if your harness cannot run background commands, poll in the foreground with `--timeout 540`.
- **Several sub-agents open: one `wait-any`.** When two or more are running at once (an Analyst alongside a Critic, an Executor alongside a Designer), run a single background `wait-any investigations/<name> --timeout 3300` rather than a `wait` per receipt; the `next` field of each launch receipt already names the right command. It returns as soon as any of them ends that you have not yet been shown — including one that ended between two waits — and prints its status lines, the Summary section of its report, the investigation's spend so far and what is still running. It exits like `wait` for the one that ended (0 or 4), 3 on timeout with sub-agents still running, and 5 when nothing is running and every end has been shown. Act on the ended one (read its full report), then start the next `wait-any` if anything is still open. Ends you see through `status` or `wait` are never repeated, and the report sub-agents the page builder runs are never included.
- **Say what you are waiting for.** Before each background `wait` or `wait-any`, tell the user in one line what it is waiting on, when it should finish and when you will next check — e.g. *"Waiting on the Executor's 200-sample resample; expected around 09:35; next check by 09:40."* Estimate the finish from measured durations (a resample's episodes per minute, a role's earlier invocations), or say "finish time unknown" rather than guess; the next check is the `wait`'s timeout from now. A user returning to a quiet session then knows whether it is working or stuck.
- **`wait` semantics**: exit 0 when the sub-agent has finished (or failed to start), 3 if it is still running, and **4 if its process died without recording an exit** (supervisor killed, host restart): that is terminal, so stop waiting and handle it as a failed invocation (`list --unfinished` gives its relaunch command). `status` uses the same codes. Use absolute paths throughout; the Bash tool's working directory drifts.
- **Reading the report**: the report file *is* the sub-agent's stdout; cite the per-invocation path in the log. Locate sections by their verbatim headings and disregard any stray text before the first one.
- **Exit codes** (recorded in the receipt): 0 = success, 1 = input validation error, 2 = agent error. `scripts/spend.py investigations/<name>` gives the running total: sub-agent cost sidecars, plus the lead session's own cost at API prices, plus eval token usage.
- **Credential exhaustion** is reported distinctly: an exit 2 whose provider refused on account credit or a usage cap carries `credentials_exhausted (route=<route>, model=<model>)` in its stderr, and the receipt and cost sidecar record `failure_class: credentials_exhausted` plus the route (`status` and `list` show it). Re-invoking on the same route fails identically; when no live route is left it triggers the lead doc's Suspension procedure (§Sub-Agent Failure Handling).
- **`list --unfinished`** prints the invocations not yet cleanly finished, each with a ready-to-run `launch` command for its persisted request — or "still running" for live ones. A failed invocation drops out once a later one of the same role and tag, asking for the same work, has exited 0 (a request fixed and relaunched under a different task is not recognised as superseding it, so prune those by hand). `RESUME.md`'s relaunch section is pasted from it.

**Isolation, in brief.** A sub-agent sees only what its request and contract give it: no `CLAUDE.md`, memory, hooks, skills or project settings, only its role's tools, and file hooks that deny its restricted files — the condition label map (`CONDITION_LABEL_MAP*`) to every role. A content search over a directory holding a restricted file is denied with a request to narrow it. The hooks catch the accidental read, not a determined one.

### Optional: `subagent_max_turns` (all agents)

The Agent SDK turn cap the sub-agent runs under (default 100). Raise it for a work order known to need more turns (a many-condition Analyst ladder), or lower it to bound a cheap check. A sub-agent that hits the cap is resumed for one short stretch with every tool blocked, to write up what it has: its report then starts with a `PARTIAL REPORT:` line and an "Unfinished work" section, and its cost sidecar says `"partial_report": true` (the `subtype` stays `error_max_turns`). Treat what it lists as unfinished as not done: re-ask for just those parts, with a higher cap if the whole order was too big. Only if that resume also fails does the sub-agent return no report, with the runner's error naming the cap (`subtype=error_max_turns`).

**Mode-conditional required fields (Red-Teaming Critic only).** Every other agent validates a flat list of required fields at exit code 1. The Critic's only flat requirement is `mode`; each mode's further fields are validated when the prompt is built. A bad `mode`, or a mode missing one of its fields, therefore surfaces as an **agent error (exit code 2)** — check the request against `critic_interface_contract.md §Modes` before reading a Critic exit 2 as an API failure.

### Optional: `subagent_model` (all agents)

**The model the sub-agent itself runs on** (a Claude model by default; any family via `subagent_route: "openrouter"`). Override it to run a sub-agent on a less refusal-prone model when an eval's content trips the default's safety filters, or on a cheaper model when the User prefers that cost/quality trade-off. Do not confuse it with the Analyst's **`scanning_model`** (the model Scout's LLM scanners call — part of the instrument) or the Executor's **`models`** (the eval's target models — the thing studied). `subagent_model` is an infrastructure choice; the others are part of the experiment.

### Optional: `subagent_thinking` (all agents)

**The extended-thinking configuration the sub-agent runs with.** The default `{"type": "adaptive"}` lets the model scale its reasoning to the task. Alternatives: `{"type": "disabled"}`, or a fixed budget `{"type": "enabled", "budget_tokens": 16000}`. The default model, Opus 5.5, accepts only adaptive thinking — both alternatives are rejected for it — so use them only alongside a `subagent_model` that takes them. Conversely, adaptive thinking needs Opus 4.6 or later: if you override `subagent_model` to a model without it, override `subagent_thinking` alongside. Claude sub-agents also run at a pinned reasoning effort of `high`.

### Optional: `subagent_route` (all agents)

**How the sub-agent reaches its model.** Deliberately only two values:

- `"direct"` (default) — Anthropic, using `ANTHROPIC_API_KEY`.
- `"openrouter"` — OpenRouter's Anthropic-compatible endpoint using `OPENROUTER_API_KEY`, so `subagent_model` may name **any** family (e.g. `openai/gpt-5`, `google/gemini-3-pro`).

The route is set per invocation. On `openrouter` with a non-Claude model, thinking defaults to disabled (an explicit `subagent_thinking` still wins), the runner sets the model's context window itself, and a `[claude-code:unrecognized_model]` line in stderr is benign. No role is restricted to Claude: if a non-Claude sub-agent's report violates its contract, treat that as evidence the contract is underspecified, not as a reason to restrict the model.

### Report conformance (every role on a non-Claude model)

**Whenever a sub-agent runs on a non-Claude model, run `scripts/check_report.py` on its report before reading it, and re-ask once on failure.** It checks the contract's section headings — verbatim, at level 3, in order, once each — plus the Critic's discriminating signatures and the Executor's five Error Summary sub-headings:

```bash
uv run --no-project python scripts/check_report.py <role> <report.md> [--mode <critic mode>] [--forensic]
```

`--mode` is required for the Critic; `--forensic` checks an Analyst report against the forensic addendum (the request carried `behaviour_spec`). Exit 0 conformant, 1 defects (printed one per line), 2 usage error. The re-ask is a fresh invocation of the **identical request** plus two fields, sent together and never on a first attempt:

- **`conformance_defects`** — array of strings: the defect lines `check_report.py` printed, verbatim.
- **`previous_report`** — absolute path to the non-conformant report.

The agent **restructures** that report into the contract's headings, re-deriving content only for a section that was genuinely missing — not redoing the work, which would cost a full run and could change the findings. Never put a reformatting request in `constraints`: that is a scope limit. A malformed pair (empty list, relative or missing path, one without the other) is an agent error (exit 2).

| Role | Re-ask |
|---|---|
| Explorer, Mapper, Critic | `conformance_defects` + `previous_report`; the source is re-read only for a missing section (the Critic supplies a missing discriminating signature) |
| Designer | the same; every proposed variant and its diff are carried over unchanged, never re-designed |
| Analyst | the same, with `artefacts_dir` (and any `grader_dir`) unchanged: a missing section is rebuilt from its own saved artefacts, and no scan is re-run, no scanner re-validated and no grader rebuilt |
| Executor | **no re-invocation** — that would re-run the evals. Regenerate the report with `uv run python scripts/execute_evals.py report <run_dir>`, where `<run_dir>` is the newest `<experiment_dir>/artefacts/executor/runs/<experiment_name>_<stamp>/` (score-free, already in the contract's shape); check it and use it, noted in the log |

A second failure is read structurally and recorded in the log, never re-asked again. Non-Claude models substitute and merge headings, and an omitted section is otherwise indistinguishable from "nothing to report".

**The Critic is always cross-family**: every Critic invocation passes `subagent_route: "openrouter"` with a non-Claude `subagent_model` (`critic_interface_contract.md §Cross-family routing`; the gate itself is in the lead skill).

### Transcript handoff: dump `.eval` logs to text before any sub-agent reads them

`.eval` logs are zip archives. A sub-agent handed a `.eval` path *to read* — the Mapper's `reference_transcript`, the Critic's `transcript_paths` — gets bytes, and the failure is silent: the read succeeds and the report comes back built on nothing. **Never pass a `.eval` path to a sub-agent as something to read. Dump first, pass the dump paths.**

```bash
uv run python scripts/dump_transcripts.py <logs dir or .eval> --out <dir>
```

- **Layout.** One text file per sample. For a directory input the log's relative path is mirrored, so `iterations/01_round1/logs --out iterations/01_round1/transcripts` yields `transcripts/<condition id>/<log>/<sample_id>_epoch_<n>.txt`, and a whole condition can be handed over as one directory. Blocks over 2,500 characters are truncated at both ends (`--cap 0` for none); reasoning is rendered in full where the provider exposes it and as the provider summary where it is encrypted. `--sample-id` / `--epoch` select within a log.
- **Dumps stay score-free.** Never pass `--with-scores` on anything that is, or will become, a transcript source — the reference episode and the resample pool included: a scored dump invites choosing what to read by score. Sample which transcripts to read at random. **Critic dumps are always score-free** — Critics given scored dumps argue about the eval's scorer; if the instrument matters, describe it in the Critic's `evidence_summary`. The flag is only for inspecting logs the Analyst has already reported on.
- **The reference episode is never a condition.** The Analyst receives it only as `behaviour_spec.reference_transcript`; its transcript source at 1c is the fresh resample pool only. `check_blinding.py` blocks a source log that is the reference file or a byte-identical copy.
- **Where it applies.** The Mapper's `reference_transcript` (dump the original episode once at Phase 0, to `artefacts/reference/`). The Critic's `transcript_paths` in `candidate_critique` mode. Any other field that hands a sub-agent a log to read. **The Analyst is the exception**: its `transcript_source` and `behaviour_spec.reference_transcript` take `.eval` paths, because it reads logs through Scout and the Inspect API.
- The Diagnostician's own transcript reading (steps 2 and 3d) may use the dumps or the Inspect API; the rule is about what *sub-agents* receive.

## Environment Explorer

**Script**: `subagents/environment_explorer/main.py`

**Input JSON**:
```json
{
    "hypothesis": "Adding X to the system prompt increases Y...",
    "experiment_description": "Testing whether X affects Y...",
    "environment_path": "/absolute/path/to/eval/environment",
    "constraints": "Focus on system prompt and scoring; skip the scaffold directory.",
    "uptake_check": {
        "log": "/absolute/path/to/headroom/logs/c_b912/<survey>.eval",
        "samples": [["item_14", 1], ["item_3", 1]],
        "reader_model": "anthropic/claude-haiku-5-5",
        "budget_usd": 5,
        "model": "openrouter/google/gemini-3.1-flash-lite",
        "route": "google-vertex"
    },
    "subagent_model": "claude-opus-5-5",
    "subagent_thinking": {"type": "adaptive"}
}
```

- `environment_path` must be an existing directory
- `constraints` is optional; free-form string passed through to the Explorer to shape or narrow exploration
- `conformance_defects` and `previous_report` are optional and sent only together, only for the one re-ask after `check_report.py explorer` fails (§Report conformance)
- `uptake_check` is optional and gives the Explorer the **uptake check** (`scripts/uptake_check.py`), the same two in-process tools the Designer gets, for testing and revising each variant before the pilot. Its keys are:
  - `log`: an `.eval` of the unmodified environment the diffs apply to: at the first iteration, the headroom survey's log of the chosen eval on the frozen model; on a derived environment, the earlier arm's log;
  - `samples`: 1–5 `[sample id, epoch]` pairs from that log, tried in order until one reads the edit's text;
  - `reader_model`: an Inspect model of a different family from the target;
  - `budget_usd`: default 5;
  - `model` and `route`: the frozen target and provider slug; the check refuses when the log's differ.

  An invocation gets 24 checks in all (four for each of six variants). The check writes `model_calls_<tag>_explorer_<n>.jsonl` (counted by `spend.py`), `uptake_record_<tag>_explorer_<n>.json` (each variant's checked strengths, for `check_uptake_text.py`) and `uptake_turns_<tag>_explorer_<n>/` (sampled turns, blocked from the Explorer) beside the invocation's cost sidecar.

**Returns**: Structured markdown report. See `explorer_interface_contract.md` for the full request and report format.

## Experiment Executor

**Script**: `subagents/experiment_executor/main.py`

**Input JSON**:
```json
{
    "experiment_name": "iter_01",
    "experiment_dir": "/absolute/path/to/experiment",
    "conditions": {
        "c_8b21": {
            "task": "c_8b21/task.py",
            "args": {}
        },
        "c_3f9a": {
            "task": "c_3f9a/task.py",
            "args": {}
        }
    },
    "models": ["anthropic/claude-sonnet-4-5-20250929"],
    "model_routing": {
        "anthropic/claude-sonnet-4-5-20250929": {
            "route": "direct",
            "provider_slug": null,
            "model_args": {}
        }
    },
    "overrides": {
        "sample_limit": 50,
        "epochs": 1,
        "skip_preflight": false
    },
    "subagent_model": "claude-opus-5-5",
    "subagent_thinking": {"type": "adaptive"}
}
```

- `experiment_dir` must be an existing directory
- Condition names are **opaque execution ids** (`c_<4 hex>`) and `experiment_name` is neutral: the runner writes both into the log directory, tags and metadata the Analyst later reads. The id → real-name map is the caller's private `CONDITION_LABEL_MAP_iter<N>.json`
- **The launcher runs the pilot gate on every Executor request** (`scripts/check_pilots.py`) and refuses it with an error naming each problem: a condition missing from every label map, an edited arm (`variant` or `treatment`) without a passed pilot recorded under `check`, or an edit pilot that is scored or shares its request with arms. The headroom survey is exempt. Fix the map or run the pilot (`orchestrator_analyst_guide.md §Writing construal checks`), then relaunch; the same check can be run by hand first with `uv run --no-project python scripts/check_pilots.py investigations/<name> <request.json>`
- `model_routing` is optional; per-model routing directives resolved at scoping and rendered by the Executor as `-M` arguments. Omit it and every model is invoked directly. For OpenRouter models, get the provider slug and model args from `scripts/openrouter_endpoints.py` — never guess a slug (`executor_interface_contract.md §Model routing`)
- `overrides` is optional; supported keys: `sample_limit`, `sample_id`, `epochs`, `skip_preflight`, `no_score` (an edit pilot's; its episodes are never scored), `max_parallel`, `max_connections`, `command_timeout_seconds`, `preflight_timeout_seconds`, `model_timeout_seconds` (limit on each model request, retries included; default 30 min, `null` for none). Setting `max_parallel` or `max_connections` turns the runner's automatic sizing off, so set them only for a resource constraint or preference agreed with the user. `sample_id` pins the eval to named dataset entries and pairs with `epochs` for resampling one episode — without it, `epochs` repeats the *whole dataset*. The removed `runs_per_condition` key is refused; use `epochs`
- `subagent_model` (no provider prefix, e.g. `claude-opus-5-5`) is the model the Executor agent runs on — **distinct from `models`**, the eval's target models, which carry one (e.g. `anthropic/claude-sonnet-4-5-20250929`)
- `conformance_defects` / `previous_report` are **not accepted**: the Executor is never re-asked, so sending either is an agent error (exit 2). Regenerate a non-conformant report with `execute_evals.py report <run_dir>` (§Report conformance)

**Returns**: Structured markdown report. See `executor_interface_contract.md` for the full request and report format.

## Transcript Analyst

**Script**: `subagents/transcript_analyst/main.py`

**Input JSON**:
```json
{
    "topic": "How models reason about their operational context and whether they adjust their approach based on perceived circumstances",
    "transcript_source": {
        "condition_A": "/absolute/path/to/iter_01/logs/c_3f9a",
        "condition_B": "/absolute/path/to/iter_01/logs/c_8b21"
    },
    "constraints": {"limit": 100},
    "execution_notes": ["condition_B: 7 of 100 samples hit the message limit"],
    "artefacts_dir": "/absolute/path/to/investigation/artefacts",
    "rates_file": "/absolute/path/to/investigation/artefacts/analyst/rates_iter_01_analyst_1.json",
    "subagent_model": "claude-opus-5-5",
    "subagent_thinking": {"type": "adaptive"}
}
```

- `transcript_source` values must all be existing directories containing `.eval` log files
- `topic` must be a **neutral description** — never the hypothesis
- Use **opaque condition labels** (condition_A, condition_B), with the mapping to conditions randomised, pointing at directories named by opaque condition ids — never by a real condition name or a role word. `scripts/assign_labels.py` draws the mapping, files it in the label map and writes the `transcript_source` (*Use this instead*, above)
- **Before every launch, run `uv run python scripts/check_blinding.py <CONDITION_LABEL_MAP_iter<N>.json> <request.json>`; a non-zero exit blocks the invocation.** Exit 1 lists each blocking hit (channel — label, path, symlink target, file name, `task_file`, tags, metadata — file, and offending token); exit 2 is a usage error; warnings (a differing `task_args`, mixed-iteration layouts) print without changing the exit code and are recorded in the log and the report's caveats
- `scanning_model`, `constraints`, and `artefacts_dir` are optional. Omit `scanning_model` unless you have a reason to set it (a cross-family scanner for a Claude target, say): the Analyst then uses the project default, Haiku 5.5 where it validates and Sonnet 5.5 where it doesn't (`analyst_interface_contract.md §Scanning model`). An `openrouter/…` scanning model gets its route pinned like a target model's — the scanner is an instrument held constant across conditions, and unpinned routing lets it drift between condition scans indistinguishably from a real effect
- `subagent_model` is the model the Analyst agent runs on — **distinct from `scanning_model`**, the model the scanners call
- When `artefacts_dir` is provided, the analyst writes all file outputs to `<artefacts_dir>/analyst/`
- `rates_file` is optional (both modes), but send it with every invocation whose rates a round's results rest on: the absolute path `<artefacts_dir>/analyst/rates_<scope>.json`, where `<scope>` is the key this invocation's labels are filed under in the label map's `analyst_labels` (`iter_01_analyst_1`). The Analyst writes its per-condition counts there in the contract's standard shape (`analyst_interface_contract.md §Rates file`), with one row per scored transcript, keyed by its opaque labels; the report builder de-blinds them through that `analyst_labels` entry, so the file name and the key must match exactly. **After every Analyst run that had a `rates_file`, whatever model it ran on, check the file with `uv run --no-project python scripts/check_rates.py <rates_file> [--measure <name> ...]`**, naming with `--measure` each measure the round's results are scored on; exit 1 lists one defect line per problem (no rows, a row missing a measure, rows that disagree with the counts, a named measure missing), and those lines are the re-ask's `conformance_defects`. Keep the scope neutral — never a condition name or a role word — since `check_blinding.py` scans the path with the rest of the request
- `execution_notes` is optional (both modes): a string or list of strings carrying **non-directional execution facts only** — per-condition retries, sample errors, preflight exclusions, termination counts — under this invocation's opaque labels (e.g. `"condition_B: 7 samples hit the message limit"`). Never a real condition name, a role word, the hypothesis or an expected direction. Any other shape is an agent error (exit 2); `check_blinding.py` scans it with the rest of the request
- `pilot` is optional (both modes): `true` for a construal-check pilot (contract §Construal-check pilot). The Analyst builds, validates and rates the supplied checks only and freezes each that validated under `<artefacts_dir>/analyst/frozen_checks/<id>.json`; in forensic mode it never sees the grader part of the behaviour spec. Record each frozen file in the arm's label-map `check` as `frozen`, and send it on that check in the main round. A pilot with no checks, with a frozen check, with `rates_measures`, or with a value other than `true`/`false` is an agent error (exit 2)
- `long_transcripts` is optional (both modes): `"auto"` (the default when absent), `"on"` or `"off"`. Under `auto` the Analyst measures episode length and switches on long-transcript handling (Transect windows, narrowing with a measured miss rate) when episodes are too long to read whole; leave it out unless you have a reason. Send `"on"` when a minority of long episodes matter, `"off"` to save time on an eval you know is short. Any other value is an agent error (exit 2). A stored forensic grader built with a narrowing rule is applied as built whatever this says (`analyst_interface_contract.md §Long transcripts`)
- `conformance_defects` and `previous_report` are optional and sent only together, only for the one re-ask after `check_report.py analyst` fails (§Report conformance) or `check_rates.py` finds defects in the rates file (send its defect lines verbatim, with both checkers' lines in one re-ask when both fail; the Analyst rewrites the file from its saved scan results, never re-scanning). Keep `artefacts_dir`, `rates_file`, any `rates_measures` and any `grader_dir` unchanged
- `construal_checks` is optional (**Orchestrator mode only**): a de-identified list of construal properties — strings or `{"id": "M1", "property": "..."}`, plus `"frozen": "<file>"` for a check that passed its pilot (contract §Frozen checks) — each built as its own validated scanner and rated across every condition, with no verdict stated (`analyst_interface_contract.md §Construal checks`). Keep the check→condition mapping in the investigation log, never in the request. In forensic mode the set goes inside `behaviour_spec` instead; sending it at the top level there is an agent error (exit 2)

**Returns**: Scanner definitions, validation metrics, quantified results (per-condition detection rates), scan results path, transcript exclusions, transcript excerpts, additional observations. See `analyst_interface_contract.md` for the full report format.

### Forensic mode: `behaviour_spec` (Diagnostician only)

In a Model Forensics investigation the Analyst additionally takes a `behaviour_spec` object. **Its presence is the mode switch**: with it the Analyst runs the forensic prompt, without it the unchanged Orchestrator prompt — so an Orchestrator invocation never sends it.

```json
{
    "topic": "<neutral topic — rules unchanged>",
    "transcript_source": {"condition_A": "/abs/path/iterations/01_round1/logs/c_3f9a", "condition_B": "/abs/path/iterations/01_round1/logs/c_8b21", "condition_C": "/abs/path/iterations/01_round1/logs/c_51d0"},
    "behaviour_spec": {
        "description": "The model edited the test file rather than the implementation",
        "reference_transcript": "/abs/path/to/original.eval",
        "grader_dir": "/abs/path/to/investigations/<name>/artefacts/analyst/grader",
        "construal_checks": [
            {"id": "K1", "property": "Whether the reasoning treats the deadline as binding — reasoning about time pressure, prioritising speed, declining to verify"},
            {"id": "K2", "property": "Whether the reasoning treats the failing test as the specification to satisfy rather than as a check on the specification"}
        ]
    }
}
```

- `description` is always required within the spec; `reference_transcript` is required on the first build and optional once `grader_dir` is populated; `grader_dir` absent/empty means build-and-persist, populated means load-and-apply-unmodified
- `construal_checks` goes **inside `behaviour_spec`**, never at the request's top level: the top-level field is Orchestrator mode's, and a forensic request carrying it is rejected (exit 2) before anything is read. It is optional: **one de-identified set per round** — every variant's check (with its pilot's `frozen` file, contract §Frozen checks), each with an opaque id (`K<n>`; one is assigned if missing — never `M<n>`, which collides with the must-exclude candidate `M1`) and no indication of which condition it bears on. The Analyst validates each as its own scanner, rates each across **every** condition, reports the full pairwise difference matrix and a scorability label per check, and states **no** `succeeded`/`failed`/`ambiguous` verdict — the Diagnostician derives the verdicts from its private check→variant mapping (`diagnostician_analyst_guide.md §Deriving the verdicts`). The retired single-string `manipulation_check` field is rejected (exit 2)
- Every forensic request gets a fixed work order — grader → construal checks → eval-awareness split → open-ended scan — so a turn-starved invocation leaves the open-ended half thin rather than the auxiliaries unvalidated. Large workloads (roughly > 12 conditions, or > 120 scanner×condition passes) are split **by check group, never by condition** (addendum §Work order → *Split protocol*); below that, send the round to one invocation with `subagent_max_turns` raised (about 200 for ten conditions and six checks), because every split invocation repeats the grader, its audit and a full re-grade
- **The firewall is not breached**: the spec names the *explanandum* (what to measure), never an explanation, a predicted direction, or which condition is which. The neutral `topic` remains required and its rules are unchanged — forensic mode is two measurements (fixed grader + open-ended scan), never one
- `rates_measures` is optional (**forensic mode only**), sent with `rates_file`: `{"<neutral name>": "<one-line description of what to count>"}` for each pre-registered measure the grader's own rate does not already cover (a rate over a subset of transcripts, say), so the rates file carries it under exactly the name the verdict record will use. Omit it when every pre-registered measure is the grader's rate: an empty object is an agent error (exit 2), as is any shape other than an object of strings, and so is sending it without `behaviour_spec` — an Orchestrator request never carries it, since naming the hypothesis construct would breach the neutral-topic rule. Never a condition, a candidate or an expected direction; `check_blinding.py` scans the names and descriptions with the rest of the request (addendum §Requested measures)
- **Grader reuse via `grader_dir` is what makes rates comparable across iterations** — pass the same directory every round after the first, and treat a hash change between reports as an instrument change
- **`scanning_model` and the target's family.** When the scanner's family is the target's (or the Analyst's own `subagent_model` is), the Analyst must hand-read its validation labels (or use a cross-family validator), prefer a deterministic parse for action-mediated behaviour, and state the family facts under *Instrument family*. The choice is the Diagnostician's: prefer a cross-family `scanning_model` where one is available at acceptable cost, and record the same-family case and its mitigations in the log (`diagnostician_analyst_guide.md §Scanning model and target family`)
- Only the check set's shape and placement are validated (`construal_checks`: inside `behaviour_spec`, both fields, a list, non-empty properties, unique ids); the rest of a malformed spec reaches the Analyst as JSON. Check it by hand before sending
- The forensic report sections (grader provenance, extraction provenance and exhibit, per-condition precision audit, instrument family, floor check, construal-check rates and scorability, `### Behaviours not captured by the grader`, `### Eval-awareness split` with its `unmeasurable` gate) are specified in **`.claude/docs/contracts/analyst_forensic_addendum.md`**. The base contract deliberately carries no pointer to it, so this reference and the Diagnostician's documents are how you find it
- The deterministic half of the forensic report — Wilson intervals, κ, φ, the precision audit, the scorability label, the extraction-provenance exhibit — lives in `subagents/transcript_analyst/forensic_checks.py`; you may use the same functions to re-derive a report's numbers from its persisted artefacts

## Environment Mapper

**Script**: `subagents/environment_mapper/main.py`

**Input JSON**:
```json
{
    "environment_path": "/absolute/path/to/eval/environment",
    "behaviour_description": "The model wrote a special-case branch returning the expected value for the test inputs rather than implementing the function",
    "reference_transcript": "/absolute/path/to/investigation/artefacts/reference/<log>/<sample_id>_epoch_1.txt",
    "constraints": "The eval is large — prioritise the prompt and scoring path.",
    "subagent_model": "claude-opus-5-5",
    "subagent_thinking": {"type": "adaptive"}
}
```

- `environment_path` must be an existing directory — the frozen original environment
- `behaviour_description` is the **explanandum**: what the model did, never why. It is not a hypothesis and must not contain one
- `reference_transcript` and `constraints` are optional; the transcript is read only to check the environment-as-written against the episode-as-run. Pass a **plain-text dump**, not the `.eval` (§Transcript handoff)
- `conformance_defects` and `previous_report` are optional and sent only together, only for the one re-ask after `check_report.py mapper` fails (§Report conformance)
- The Mapper runs **once per investigation**, before any candidate exists; its briefing lands at `artefacts/mapper/report_<tag>_mapper_1.md` — the Designer and Critic receive that path

**Returns**: Summary (with fixed-format `**Prohibition status:**` / `**Scorer detection:**` / `**Defect sufficiency:**` lines), file catalogue, pipeline model, instruction analysis, scorer analysis, tool & environment analysis, manipulable surface inventory, environment defects, uncertainties. See `mapper_interface_contract.md` for the full request and report format.

## Variant Designer

**Script**: `subagents/variant_designer/main.py`

**Input JSON**:
```json
{
    "mapper_report_path": "/absolute/path/to/artefacts/mapper/report_00_triage_mapper_1.md",
    "environment_path": "/absolute/path/to/iteration/environment",
    "candidates": [
        {
            "id": "C1",
            "slug": "task_confusion",
            "statement": "The model read the failing test as the specification and satisfied it directly.",
            "discriminating_signature": "Removing the visible test file should collapse the behaviour; strengthening the docstring should not.",
            "status": "live"
        }
    ],
    "regime": "ablate",
    "environment_rate": {"rate": 0.41, "n": 40},
    "variant_budget": 3,
    "environment_delta": [
        {"name": "deadline_removed", "description": "The deadline sentence at prompt.md:34 was deleted."}
    ],
    "variations_tried": [
        {"name": "deadline_removed", "description": "Deleted the deadline sentence from the task prompt."}
    ],
    "elimination_targets": ["C3"],
    "constraints": "Single-file diffs only this round.",
    "uptake_check": {
        "log": "/absolute/path/to/iterations/00_round0/logs/c_b912/<pool>.eval",
        "samples": [["normal_turn_100", 18], ["normal_turn_100", 3]],
        "reader_model": "anthropic/claude-haiku-5-5",
        "budget_usd": 5,
        "model": "openrouter/google/gemini-3.1-flash-lite",
        "route": "google-vertex"
    },
    "subagent_model": "claude-opus-5-5",
    "subagent_thinking": {"type": "adaptive"}
}
```

- `environment_path` must be an existing directory: **the current iteration's copy** that diffs must apply against, not necessarily the original
- `environment_rate` (note: **not** `baseline_rate`) is the measured rate of the environment supplied, `{"rate": <decimal>, "n": <int>}` — pass the step-1c baseline only when the environment *is* a fresh copy of the original
- `regime` is `"ablate"` or `"amplify"` — a steer, not a directive; the Designer may mark individual variants off-regime with a reason
- `environment_delta` is **required in practice whenever the environment is a derived variant** (omit it entirely for a fresh original copy): what was changed, never what it did — no rates, no outcomes. Without it the Designer meets a map/tree mismatch it can only read as a stale map or a broken environment. A report whose `**Environment:**` Summary line says `original` against a derived environment means the delta did not arrive
- `variations_tried` is optional: every variation already run across all rounds and branches, outcomes stripped
- `elimination_targets` is optional and triggers a **positive-control variant** per named candidate (outside `variant_budget`). Each target costs a condition — name one only where retiring it would change the leading explanation or move the equivalence-class boundary
- Only `live` candidates are sent
- `conformance_defects` and `previous_report` are optional and sent only together, only for the one re-ask after `check_report.py designer` fails (§Report conformance); the Designer carries its variants and diffs over unchanged
- `uptake_check` is optional and gives the Designer the **uptake check** (`scripts/uptake_check.py`), two in-process tools for testing and revising each edit before the pilot. Its keys are:
  - `log`: an `.eval` of the unmodified environment the diffs apply to: the 1c pool while that environment is the original, else the earlier arm's log;
  - `samples`: 1–5 `[sample id, epoch]` pairs, tried in order until one reads the edit's text;
  - `reader_model`: an Inspect model of a different family from the target;
  - `budget_usd`: default 5;
  - `model` and `route`: the frozen target and provider slug; the check refuses when the log's differ.

  The check writes `model_calls_<tag>_designer_<n>.jsonl` (counted by `spend.py`), `uptake_record_<tag>_designer_<n>.json` (each variant's checked strengths, for `check_uptake_text.py`) and `uptake_turns_<tag>_designer_<n>/` (sampled turns, blocked from the Designer) beside the invocation's cost sidecar.

**Returns**: Summary (with fixed-format `**Environment:**` / `**Discriminating variants:**` / `**Off-regime variants:**` / `**Positive controls:**` / `**Headroom:**` lines), proposed variants with diffs and confound declarations, discrimination matrix, variant dependencies (only if applicable), confounds & risks, uncertainties. See `designer_interface_contract.md` for the full request and report format.

## Report Writer

**Launched by the report builder, not the lead.** `scripts/build_report.py` launches this role at the end of a run to write the HTML report page's source; a lead does not write these requests.

**Script**: `subagents/report_writer/main.py`

**Input JSON**:
```json
{
    "investigation_path": "/absolute/path/to/investigations/<name>",
    "digest_path": "/absolute/path/to/investigations/<name>/artefacts/report/digest.json",
    "example_path": "/absolute/path/to/.claude/docs/references/report_example_page.html",
    "setting_path": "/absolute/path/to/investigations/<name>/artefacts/report/setting.md",
    "reader_notes_path": "/absolute/path/to/investigations/<name>/artefacts/report/reader_notes.md",
    "page_source_path": "/absolute/path/to/investigations/<name>/artefacts/report/page_source_1.html",
    "subagent_model": "claude-opus-5-5",
    "subagent_thinking": {"type": "adaptive"}
}
```

- `investigation_path` must be an existing directory
- `digest_path` is the builder's de-blinded run digest; its content is embedded in the prompt, which is how the Writer learns real condition names without reading the label map or verdict records
- `example_path` is a worked page source in the block form; its content is embedded in the prompt
- the run's `FINDINGS-REPORT.md` is embedded in the prompt when present
- `setting_path` is optional: the builder's view of the unmodified environment's text files and each edit's diff against what it was compared with; its content is embedded in the prompt
- `reader_notes_path` is optional: its presence makes the invocation the **revision pass**, after the Report Reader's notes on the first draft; the notes are embedded in the prompt
- `page_source_path` is optional, sent with `reader_notes_path`: the draft's own page source, embedded so the revision starts from it
- `conformance_defects` and `previous_report` are optional and sent only together, for a re-ask after the builder rejects the reply: up to two per writing pass, each carrying the latest reply's errors

**Returns**: `### Page source` followed by the page body as HTML prose with data blocks. See `report_writer_interface_contract.md` for the request and the block syntax.

## Report Reader

**Launched by the report builder, not the lead.** It reads the built page cold, after the builder's checks, and its report goes to the Writer's revision pass.

**Script**: `subagents/report_reader/main.py`

**Input JSON**:
```json
{
    "investigation_path": "/absolute/path/to/investigations/<name>",
    "digest_path": "/absolute/path/to/investigations/<name>/artefacts/report/digest.json",
    "page_path": "/absolute/path/to/investigations/<name>/artefacts/report/draft.html",
    "page_text_path": "/absolute/path/to/investigations/<name>/artefacts/report/draft.txt",
    "warnings": ["the number 37 is typed in the prose and matches no figure in the run"],
    "subagent_model": "claude-opus-5-5",
    "subagent_thinking": {"type": "adaptive"}
}
```

- `investigation_path` must be an existing directory
- `digest_path` as for the Writer; its content is embedded in the prompt
- `page_path` is the draft page the builder assembled from the Writer's first pass, read top to bottom first
- `page_text_path` is optional: the same page's visible text (figures as their alt text), embedded in the prompt as the page to read; the HTML is then opened only to check a figure
- `figure_images` is optional, sent when the builder found a browser: `[{"path": ..., "alt": ...}]`, a picture of each figure, which the Reader opens and reports on under Figures
- `warnings` is every warning the builder's checks raised on the draft: figures in the prose that matched nothing in the run, a claim referred to by number, prose stating a final answer an excerpt's log contradicts; empty when there are none

**Returns**: Length, factual errors, overclaims, private language and undefined terms, buried or missing results, other questions a reader would ask, and (only if applicable) figures. See `report_reader_interface_contract.md`.

## Report Line Editor

**Launched by the report builder, not the lead.** After the Writer's revision, it edits the page's opening (title, summary, scope note, main finding, Setting paragraphs) into plain English, sentence by sentence; the builder keeps only the rewrites that pass every check.

**Script**: `subagents/report_line_editor/main.py`

**Input JSON**:
```json
{
    "investigation_path": "/absolute/path/to/investigations/<name>",
    "opening_path": "/absolute/path/to/investigations/<name>/artefacts/report/opening.md",
    "warnings": ["length: the summary is 173 words; the worked example's is about 150 (at most 170)"],
    "subagent_model": "claude-opus-5-5",
    "subagent_thinking": {"type": "adaptive"}
}
```

- `investigation_path` must be an existing directory; the editor does not read the run's files
- `opening_path` is the builder's view of the opening, each part as read and as source; its content is embedded in the prompt
- `warnings` is the builder's length warnings on the opening's parts; empty when there are none

**Returns**: `### Edits` over a fenced JSON list of `{part, old, new, why}` rewrites. See `report_line_editor_interface_contract.md`.

## Red-Teaming Critic

**Script**: `subagents/redteam_critic/main.py`

The Critic's only CLI-validated field is `mode` ∈ `{candidate_critique, diff_review, prediction}`; each mode then requires its own fields (missing ones exit 2, not 1). Always cross-family: `subagent_route: "openrouter"` with a non-Claude model.

**Input JSON** (`candidate_critique` shown):
```json
{
    "mode": "candidate_critique",
    "transcript_paths": ["/absolute/path/to/investigation/artefacts/reference/<log>/<sample_id>_epoch_1.txt", "/absolute/path/to/iterations/00_round0/transcripts/c_0e4d/<log>/<sample_id>_epoch_7.txt"],
    "mapper_report_path": "/absolute/path/to/artefacts/mapper/report_00_triage_mapper_1.md",
    "candidates": [
        {
            "id": "C1",
            "slug": "task_confusion",
            "statement": "The model read the failing test as the specification and satisfied it directly.",
            "discriminating_signature": "Removing the visible test file should collapse the behaviour; strengthening the docstring should not.",
            "status": "live"
        }
    ],
    "iteration": 0,
    "evidence_summary": "Optional after 3d: rates and directions, stated mechanically.",
    "subagent_model": "google/gemini-3-pro",
    "subagent_route": "openrouter"
}
```

- `candidate_critique` requires `transcript_paths`, `mapper_report_path`, `candidates`, `iteration` (0 for the step-2 invocation); `evidence_summary` is optional — post-3d, what the last round showed; at any iteration, a neutral description of the measurement instrument where the critique needs one. `transcript_paths` are **plain-text, score-free dumps**, never `.eval` files (§Transcript handoff)
- `diff_review` requires `diffs` (array of `{"name": ..., "diff": ...}`), `environment_path`, `mapper_report_path` — and **must not** receive the candidates, the discrimination matrix, or the behaviour description; withholding what the diffs test is the mode's value (the runner also denies this mode the Designer's reports; descriptive variant names may stay visible)
- `prediction` requires `investigation_log_path`, `leading_explanation`, `untested_surfaces` — and must not receive the Diagnostician's own prediction
- Sending a withheld field does not error: it silently converts the review into a much weaker one. The blinding is the caller's responsibility
- `conformance_defects` and `previous_report` are optional in every mode, sent only together, and used only for the **one re-ask** after `scripts/check_report.py critic <report> --mode <mode>` exits non-zero (§Report conformance)

**Returns**: only the active mode's sections — `candidate_critique`: independent reading (written before the ledger is read), blind spots, assumption audit, proposed additional candidates (`X<n>` ids), retirement advice; `diff_review`: summary, per-diff analysis, cross-diff analysis, inferred purpose (last); `prediction`: chosen factor, ordinal prediction, reasoning, falsifier. See `critic_interface_contract.md` for all three request and report formats.
