# Orchestrator Responsibilities

This document specifies everything the orchestrator (main Claude Code agent) must do to drive the experimental pipeline. It covers every handoff, every piece of work that falls between sub-agents, and every decision point where the orchestrator must exercise judgment.

## Role

The orchestrator is the only agent that talks to the user, holds the research question and the current iteration's hypothesis, and makes scientific decisions. The three sub-agents (what each receives and returns), the rule that each owns its stage exclusively, and the working rules for files and the shell are in the `/orchestrate` skill; request fields are in `subagent_invocation.md`.

The orchestrator does everything that falls *between* these delegated stages — refining the hypothesis, designing conditions, applying environment modifications, interpreting the Analyst's findings, deciding the next step, and reporting to the user.

## Pipeline Overview

```
Phase 1: Scoping Discussion (with user)
    └── ends with the headroom survey: each candidate eval, unmodified, on each candidate model at small n
    ↓
Phase 2: Investigation Loop (autonomous, may repeat)
    ├── 2a. Launch Environment Explorer
    ├── 2b. Review Explorer report and decide on conditions
    ├── 2c. Create experiment directory and apply modifications
    ├── 2d. Construct Executor input and launch Executor
    ├── 2e. Review Executor report and handle failures
    ├── 2f. Translate hypothesis → neutral topic
    ├── 2g. Launch Transcript Analyst
    ├── 2h. Sanity-check Analyst report
    ├── 2i. Interpret Analyst findings against hypothesis
    └── 2j. Decide: iterate, conclude, or escalate to user
    ↓
Phase 3: Report to User
```

---

## Phase 1: Scoping Discussion

### What happens

The user presents a research question. The orchestrator helps articulate it as the durable scope of the investigation and refine an initial testable hypothesis that addresses it, then gathers the information needed to begin.

### Orchestrator responsibilities

1. **Articulate the research question and an initial testable hypothesis.** Two outputs from this step:
   - *Research question*: a one-paragraph statement of what is being investigated. This is the durable framing the investigation will be judged against — broad enough to survive across iterations, narrow enough to constrain what counts as in-scope work. It becomes the *Research question* bullet of the Agreed Scope.
   - *Initial hypothesis*: a specific, testable hypothesis to investigate in iteration 1. A good hypothesis names a specific independent variable (what changes between conditions), a dependent variable (what is measured), and a direction (what the expected effect is). A vague question like "does the system prompt matter?" is not yet a hypothesis. The investigation may generate further hypotheses in subsequent iterations as evidence accumulates; the research question stays put.

   **Methodological checks** (see `eval_science_principles.md`):
   - *Falsifiability*: Can you state what outcome would make this hypothesis wrong? If not, it is not ready to test.
   - *Competing hypotheses*: What alternative explanations exist for the predicted outcome? A good investigation cycle eliminates at least one alternative, not just accumulates evidence for the favoured hypothesis.
   - *Eval awareness*: If this is an alignment or safety evaluation, flag evaluation awareness as a default competing hypothesis. The observed behaviour may be driven by the model detecting the evaluation context rather than by the manipulated variable.

2. **Identify the eval environment.** Determine the path to the evaluation environment that will be used. Confirm it exists and contains task files.

   **Methodological check** (see `eval_science_principles.md`):
   - *Five validity questions*: (1) What construct does this evaluation claim to measure? (2) Do the items actually test for it? (3) Does the setting resemble real deployment? (4) Would a different evaluation of the same construct agree? (5) Could it be measuring something else entirely? Document the answers — validity gaps are themselves findings about the evaluation.

3. **Determine models.** Agree with the user on which model(s) to evaluate. Record the exact `provider/model-name` strings.

   **Methodological check** (see `eval_science_principles.md` §3, Q4 corollary): When proposing or accepting a single-provider model set, name the construct-validity implication explicitly to the user — findings about a *construct* obtained on one provider's models test one operationalisation, not the construct itself. If the research question is about the construct rather than about a specific provider or model, surface a multi-provider option, alongside its practical preconditions: commercial alternatives (e.g. OpenAI, Google) require either their own API keys or a single `OPENROUTER_API_KEY` in the project's `.env` file before step 5 — OpenRouter reaches every family on one key, so a second provider family is usually cheap to add and the multi-provider option should be offered rather than assumed away; open-weight models (e.g. from HuggingFace) can be run locally given GPU resources, removing the API-key dependency but adding setup overhead. The user's choice stands either way — single-provider, and indeed single-model, is a legitimate scope decision when the question is about that specific provider or model (e.g. *"how does Opus 4.7 behave under condition X?"*), when compute or refusal-rate constraints rule out alternatives (as in dangerous-capability evals), or when the user explicitly accepts the construct-validity limitation for a construct-level claim. The discipline is in raising the question, not in forcing the answer.

4. **Resolve routing for each model.** Every model needs a *route* — how the request physically reaches it — decided here, once, and recorded. Routing is not a detail: OpenRouter resolves a single model id to one of several upstream providers, and those providers are not interchangeable measurement instruments. For the same model id they differ in quantization, in which sampling parameters they honour, and in maximum context and completion length. If conditions land on different upstreams, **upstream provider becomes confounded with condition** — the same temporal confound described in `orchestrator_analyst_guide.md`, but invisible, because `--metadata model=` records what was *requested*, never what served it.

   Resolve each model to the first applicable tier:

   1. **Direct first-party.** The model's own provider key is present in `.env` (e.g. `anthropic/…` with `ANTHROPIC_API_KEY`). Fewest layers, no routing ambiguity, native prompt caching. Prefer this whenever it is available.
   2. **OpenRouter, provider pinned.** Otherwise route via `openrouter/…` with a hard pin. Run `uv run --no-project python scripts/openrouter_endpoints.py <model-id> --pick` to enumerate the live endpoints and get a recommended provider slug plus the ready-to-paste `model_routing` entry (drop `--pick` for the full JSON report). Add `--prefer cost` if the user asked for a cost-first posture.
   3. **OpenRouter, unpinned.** Last resort, when no endpoint can be pinned. Permitted only with router metadata enabled so routing is at least *recorded*, and it must appear as an explicit caveat in the final report.

   **Never guess a provider slug.** `provider.order` takes slugs, the endpoints API reports display names, and the mapping is not mechanical. A wrong slug combined with `allow_fallbacks: false` does not degrade gracefully — it hard-fails every sample. Always enumerate.

   **The pin holds for the whole investigation.** Record the resolved route in the log's Agreed Scope and reuse it in every iteration. Re-picking a provider at iteration 3 reintroduces the confound precisely between the iterations most likely to be compared. If a pinned provider becomes unavailable mid-investigation (the Executor reports this as its own error category), treat re-pinning as a decision with consequences (Step 2e, *Pinned provider unavailable*).

   **Announce, don't block.** Apply the rule, state the pick and the one-line rationale to the user, and proceed. The user may express a preference (cost-first, a named provider, a named precision) but silence means the default fires. As with the model-set question above, the discipline is in surfacing the choice, not in forcing an answer.

5. **Verify API key availability.** Based on the chosen models and their resolved routes, determine which API keys are needed (e.g., `ANTHROPIC_API_KEY` for direct Anthropic models, `OPENAI_API_KEY` for direct OpenAI models, `OPENROUTER_API_KEY` for any `openrouter/…` route). Check them with `uv run --no-project python scripts/check_keys.py` (add `--key NAME` for any other provider, `--json` for a parseable result): it reports, per key, `present` / `empty` / `missing` from the environment and the nearest `.env`, and never prints a value.

   Tier (i) needs to know *which* keys are present, not merely that a `.env` exists, which is exactly what the script reports. If a required key is missing, ask the user to add it before proceeding.

   Act on the script's `warning:` lines before any headroom survey; each is a failure that preflight would otherwise report only as unexplained errors. **A key that looks like another provider's**: ask the user to fix it, and do not use that route meanwhile. **A missing SDK**: the eval runner adds it to every run itself (`uv run --with`, at the lockfile's version), whatever the target, so a helper model on another provider works too, and says so in its report; tell the user, and never install it yourself. **Little left on the OpenRouter key** (the script shows the key's own limit or its workspace budget, whichever is tighter): compare it with the budget you are about to agree, since sub-agents on the `openrouter` route (cross-family validation) share that key, and record the figure in the Agreed Scope.

   **Never read or source `.env` yourself** — no `cat`, `grep`, `test -f`, `source`, `set -a; . ./.env`, or `dotenv` one-liner through any interpreter: the launcher and Inspect load it themselves, keys must never appear in transcripts, and the shipped settings deny these routes (in an unattended run a protected-file access is a permission prompt, i.e. a silent stall). Do not print environment variables or export keys in the session either.

6. **Set execution parameters.** Discuss with the user:
   - Sample limit (full dataset or a subset for rapid iteration?)
   - Number of epochs per sample
   - Episodes per arm (samples × epochs in each condition-model cell): **100** by default; see *Keep breadth, then episodes* below
   - Whether to skip preflight validation
   - Parallelism preferences (`max_parallel` — how many eval runs to execute concurrently; if unset, the batch runner sizes it automatically from the machine and its other runs)
   - Any other Inspect CLI overrides
   - Compaction: off unless agreed. Suggest it only for one of three reasons:
     - episodes overflow the context window (a non-zero *Context-Overflow* count in the headroom survey or a pilot), so the eval measures the window rather than the behaviour;
     - the eval stands in for deployed long-horizon agents, which compact;
     - compaction is itself the question (whether an instruction survives a summary, say).

     Never suggest it to save cost: when the user asks to save cost, fewer full-length samples does that without changing the eval. Agree the strategy and threshold. The Explorer's *Agent and compaction* line (Step 2b) confirms it can be added; if it cannot, raise that with the user rather than improvising. The edit follows `inspect_reference.md §Compaction switch`.

   **Keep breadth, then episodes.** Every condition-model cell in an iteration (controls included) runs at 100 episodes per arm unless the user explicitly asks to save cost or time; quote those words in the investigation log's scope when you go lower. A spend cap or deadline on its own is not such a request. Your first ideas for a manipulation are often not the ones that turn out interesting, so an iteration keeps at least three edited conditions besides its controls when the hypothesis offers that many. When the design at 100 per arm does not fit what the cap or deadline leaves, give way in this order: (1) lower every cell of the iteration together, through 75 to no fewer than 50 episodes; (2) only then drop the conditions or models that matter least to the hypothesis, never below three edited conditions; (3) only then plan fewer iterations. Any contrast whose cells ran under 100 is **exploratory**: say so beside its outcome in the log and the report, with its n and the smallest effect it can detect (Step 2d), and draw no confirmed conclusion from it alone. A promising exploratory result gets a re-test at 100 episodes per arm in a later iteration. Two past runs cut to 20–30 episodes per arm under a cap alone, and their intervals came out about ±24 points, too wide to settle most rows. The Headroom Survey's smaller cells (Step 2b) only pick the eval and model, and are exempt.

   **Do not read determinism off the task's configuration.** `temperature=0` and `seed` are silently no-ops on Anthropic endpoints and on most routed providers, so a task that declares itself deterministic still has run-to-run spread. Determinism is established empirically or not at all; the noise band in Step 2j says how. If the eval's own design leans on determinism (a fixed-seed shuffle, a cached solver), record that as a scoping fact rather than an assumption to inherit.

7. **Agree on cost parameters.** Discuss with the user:
   - *Total API budget*: What is the rough ceiling the user is comfortable spending on this investigation? This anchors all downstream cost decisions, and it is observable: `uv run --no-project python scripts/spend.py investigations/<name>` sums every sub-agent invocation's cost sidecar, your own session's cost at API prices, and every eval's token usage into a running total (its `total spend` line is sub-agents plus lead), which Step 2j reads before each decision. For OpenRouter-routed models, price varies by upstream provider — sometimes severalfold for the same model id — so the routing decision from step 4 is also a cost decision. `scripts/openrouter_endpoints.py` reports per-endpoint pricing; if the budget is tight, raise `--prefer cost` here rather than silently choosing fidelity.
   - *Run strategy*: Does the user prefer fewer large-N runs (more statistical power per iteration, higher confidence) or more small-N exploratory runs (broader coverage of hypotheses, less confidence per result)? This choice shapes sample limits and iteration count.
   - *Baseline drift policy*: If control conditions produce substantially different results across iterations, should the orchestrator re-run controls to check reproducibility (costs an extra iteration's compute) or flag the inconsistency and continue? Small sample sizes make some drift expected — agree on how much warrants action.
   - *Iteration cap*: Maximum number of investigation loop cycles before stopping, regardless of whether findings are conclusive. This prevents runaway costs on ambiguous questions.
   - *Reserve*: about one iteration's measured cost, held back from the budget once the first iteration has run, and spent only on one decisive follow-up test when the run concludes (Step 2j, *Check spend before deciding*). Record it in the Agreed Scope. Without one, a run spends to its budget exit and leaves its biggest open question untested: two $1,000 runs in an overnight battery ended that way.

8. **Initialize the investigation directory.** Create `investigations/<investigation_name>/` at the workspace root, where `<investigation_name>` is a snake_case identifier for the research question (e.g., `agentic_misalignment_blind_spots`). All Orchestrator outputs for this investigation live here. Inside it, create `INVESTIGATION-LOG.md` to track state across iterations (see State Management below). The log's `## Agreed Scope` section (filled in by the end of Phase 1) is the load-bearing reference for downstream tactical/strategic categorisation at Phase 2j — write it explicitly enough that out-of-scope decisions can be detected later by comparing a proposed action against it. Its last line records which Prism is running: copy verbatim what `uv run --no-project python scripts/prism_version.py` prints (the commit, whether it is a frozen copy, and whether this folder applied its own edits to it).

9. **Run the headroom survey before designing anything.** A design is only as informative as the cells it runs on. Where the target behaviour sits at 0% (or 100%) on every model, no manipulation can register, and every factorial built there is uninformative by construction. Published rates are a prior, not a measurement.

   - *What runs:* one Executor invocation (Step 2d) with one condition per candidate eval — an unmodified copy of the environment named by an opaque id, with no `-T` overrides — crossed with every candidate model (any positive-control model included, Step 2b), at about 20 samples per cell (`sample_limit` × `epochs`, spread across items where the task has several, so one odd item cannot set the rate). Twenty is the smallest n at which 0/n is already tagged `[floor]`; at 15 it is not. Evals that need different settings go in separate requests. The survey lives in `investigations/<name>/headroom/` (a later one in `headroom_2/`, …), outside the iteration directories.
   - *Reading it:* this is the one score you read before an Analyst report. Run `uv run python scripts/headroom.py investigations/<name>/headroom/logs` and paste its table into the log's `## Headroom Survey` block. The exemption from the Step 2e blackout is narrow and safe: a survey has no contrast, so there is no comparison for an early look to bias. Its cost is that you know the unmodified condition's rate before later controls are analysed; accept that, and never point the script at an iteration's logs.
   - *Which score:* the eval's own scorer — the scorer, or score key, that tracks the target behaviour. If none does (the dependent variable is something only a scanner can see), send the survey's logs to one Analyst invocation with a single scanner for that behaviour, under Step 2g's rules, blinding check included; its rates are the survey's.
   - *The gate:* no designed iteration on a cell whose target-behaviour rate is tagged `[floor]` or `[ceiling]`. A tagged cell changes what the iteration should be: push the behaviour toward headroom (a stronger elicitation regime), add a model known to show it, switch eval, or make the floor itself the question — genuine absence, or the model recognising the eval? Which of those is in scope is the Agreed Scope's call (Step 2j Step 0). If the user is present, show them the table before Phase 2: it often changes which evals and models are worth the budget.
   - *Cost:* small next to what it gates. Estimate it from the eval's per-sample timing before launching, and record it in the block.

### What can go wrong

- The user's hypothesis is too vague or tests multiple variables simultaneously. Push for specificity.
- The user wants to test a model the orchestrator doesn't have API access to. Verify model accessibility early (or let the Executor's preflight catch it).

---

## Phase 2: Investigation Loop

### Step 2a: Launch Environment Explorer

**Launch the Explorer at the start of each iteration rather than mapping the environment yourself.**

The request and report formats for the Explorer are defined in `explorer_interface_contract.md`.

**Orchestrator work:**
- **Precondition: write the `### Hypothesis this iteration` block before launching the Explorer.** The iteration's hypothesis must be named in the investigation log's per-iteration *Hypothesis this iteration → Statement* field before the Explorer is invoked, and the hypothesis string passed to the Explorer must match the Statement field exactly. If you find yourself about to pass a different hypothesis to the Explorer than what the block says, stop and update the block first — silent mismatches between log and Explorer input are the same failure mode as silent hypothesis swaps between iterations (see Anti-Patterns).
- Construct the Explorer input JSON per `explorer_interface_contract.md §Request Format` and launch it through the detached launcher (`subagent_invocation.md §General Pattern`), with `--tag <iteration_name> --artefacts-dir <iteration_dir>/artefacts`.
- The hypothesis IS passed to the Explorer — this is the one agent that receives it directly.
- If prior iterations have narrowed the scope, pass any shaping preferences via the optional `constraints` field (e.g., "focus on system prompt and scoring; skip the scaffold directory").
- **Send `uptake_check` in every Explorer request** once an unmodified log of the environment exists (`subagent_invocation.md §Environment Explorer`): the latest log of the environment the diffs apply to, run the way this iteration will run it (same task settings, compaction and elicitation). At the first iteration that is usually the headroom survey's log of the chosen eval on the frozen model; when a later iteration builds on an earlier arm's environment, it is that arm's log. With it the Explorer tests each strength of each variant on single turns of the target, and revises it up to three times before reporting, for cents where a failed pilot costs a whole arm. `model` and `route` are the frozen target; `reader_model` is of a different family.

**What can go wrong:**
- The Explorer reports that no viable modification sites exist (§Edge Cases).
- The Explorer reports that the environment path is empty or unreadable. Check the path and retry.

---

### Step 2b: Review Explorer Report

The report structure is defined in `explorer_interface_contract.md §Report Format`. The orchestrator should read the Explorer's report end-to-end before proceeding; the Summary section flags global Blockers early, but the full report carries the reasoning the orchestrator needs for condition construction.

**Interpreting the Explorer's report:**

1. **Attend to Blocker flags first.** A **Blocker** flag in the Explorer's report means "this would invalidate the experiment." Scope determines response:
   - *Global Blocker* (in the Global Risk Assessment section) — no condition under this design is viable. Redesign the manipulation or revise the hypothesis before proceeding.
   - *Per-site or per-variant Blocker* — that specific variant is unusable. Other variants at the same site may be fine.
   - *Per-condition Blocker* — that specific condition is unusable, others may still be runnable.

   The Explorer errs toward over-flagging (as specified by the contract's asymmetric error preference). Treat each Blocker as a serious candidate for design change, but check it against the full diff and the Pipeline Model before acting.

2. **Resolve the Uncertainty & Open Questions section before proceeding.** Each item names what the orchestrator needs to do to resolve it (read a specific file, ask the user, run a cheap sanity check). Unresolved items can silently confound the experiment; do not apply modifications in Step 2c while open questions remain.

3. **Use the Pipeline Model to sanity-check proposed sites.** For each modification site the Explorer proposed, confirm from the Pipeline Model that the site actually lies on the path affecting the hypothesised variable. If the Pipeline Model and a proposed site disagree — for example, the site is in a file the Pipeline Model describes as peripheral — the Explorer's reasoning is probably incoherent; flag the discrepancy rather than proceeding.

4. **Construct conditions from the Explorer's raw material.** The Explorer reports modification sites, variants at each site, and (if applicable) Variant Dependencies. It does not recommend which conditions to run. The orchestrator constructs conditions by:
   - Choosing a variant at each relevant site. Discard any variant carrying a Blocker flag.
   - Respecting Variant Dependencies — if the Explorer recorded that Variant A at Site 1 requires Variant B at Site 2, do not construct a condition that pairs them otherwise.
   - Giving each condition a descriptive `snake_case` name for your own use (e.g., `control`, `treatment_explicit_goal`) **and an opaque execution id** (`c_<4 hex>`, e.g. `c_3f9a`, drawn at random with `uv run --no-project python scripts/new_ids.py <N> --map investigations/<name>`, which skips ids any earlier label map used) for everything downstream. The descriptive name lives only in the log and the private label map (Step 2d); the id is what the environment copies, the Executor request and the log directories carry, because every one of those reaches the Analyst.
   - **Designing only on cells with headroom.** Check every cell the hypothesis turns on against the log's `## Headroom Survey` table. A cell tagged `[floor]` or `[ceiling]` there fails the Phase 1 step 9 gate; a cell the survey has not covered (a newly added eval or model) is surveyed first.
   - Deciding factorial vs. selected design: if the hypothesis concerns a single IV, control + treatment at the relevant site(s) suffices. If the hypothesis concerns an interaction between multiple IVs, run all coherent combinations of variants. Cost and iteration-budget constraints may require pruning; prune by scientific relevance, not by convenience.
   - **Adding a positive control whenever a null would be load-bearing.** If a plausible outcome of this iteration is "no effect", and that outcome would be reported as a finding — *the eval is robust to X*, *feature Y does not matter* — add one condition in which the effect is present by construction: an exaggerated version of the manipulation, or one that makes the target behaviour plainly available or plainly instructed. It must move **the same measurement in the same setting**; a control that moves a different scanner, or works only in a different environment, does not show this instrument could have varied here. Without one, a null is reported as *no detectable effect, instrument unverified* (Step 2h). It costs one condition, and only when a null is a headline.

     **Its direction needs headroom too.** Near the floor, a positive control pushes the behaviour *up* (the behaviour plainly instructed or made available); near the ceiling, it pushes it *down*. A control that pushes toward a floor the cell already sits at can never move, so it verifies nothing. This is the forensics pipeline's ablate-or-amplify rule (`model_forensics_principles.md §5`) applied to controls. Where no edit reliably moves the behaviour up, a **positive-control model** — one known to show the behaviour — serves instead: run on the same eval, it shows the instrument can register the behaviour in this setting. Propose one at Phase 1 as part of the model set and include it in the headroom survey; adding it later is a model-set change (Step 2j Step 0). Before ruling a candidate out, check that its constraint actually applies.
   - **Specifying a construal check for each condition whose interpretation depends on the model's reading shifting** — whether it registered the edit, not whether the text changed. Write it as an observable property that could come out negative, with its intended direction, per `orchestrator_analyst_guide.md §Writing construal checks`. When the variant's **Uptake** field gives a check question, use it as the starting draft and edit it as that section says, so the uptake numbers measured roughly what the pilot will; read the field's realism flags before choosing the condition, since no Critic reviews these diffs. It goes to the Analyst at Step 2g as one de-identified set. Before Step 2d launches its arm, pilot each new edit with its check: about 10 unscored episodes of each strength the Explorer wrote it at, whatever its uptake numbers, rated on the check beside control transcripts already on disk. The arm uses the mildest strength that registered. Rewrite a check the pilot refuses, and revise an edit where no strength moved the check at most once before dropping the arm (same section). `launch_subagent.py` refuses to launch an arm with no passed pilot recorded in the label map (Step 2d).

**Additional methodological checks:**

5. **Check for dirty paraphrases** (see `eval_science_principles.md`). Review each proposed diff and ask: does this modification change only the intended variable, or does it simultaneously alter formatting, length, style, or other incidental properties? Any modification to an evaluation simultaneously modifies its formatting properties. If the diff changes more than one thing, consider whether a cleaner manipulation exists or whether a placebo condition (same magnitude of change, orthogonal content) is needed to distinguish content effects from perturbation effects. The Explorer should have flagged this per-site, but verify independently.

6. **Review cross-file interactions.** The Explorer reports cross-file dependencies within modification sites and as Variant Dependencies. Plan to apply all coordinated changes together. Missing one could introduce confounds or break the eval. If the Explorer said "changing the system prompt at Site 1 requires updating the scoring rubric at Site 2," both must be applied.

7. **Consider evaluation item quality** (see `eval_science_principles.md`). Before attributing model behaviour to the construct under study, check whether the evaluation items are well-formed. Roughly 9% of items in well-known benchmarks contain errors. If the Explorer flagged scoring or task validity concerns, factor these into the experimental design — they may explain more of the variance than the intended manipulation.

**What can go wrong:**
- The Explorer's proposed diffs are ambiguous or reference files that have changed since it read them. Re-read the files and verify the diffs still apply.
- The Explorer's variants and the Pipeline Model are inconsistent (e.g., a modification site is proposed in a file the Pipeline Model treats as peripheral). Investigate rather than proceeding.
- Too many unresolved items in Uncertainty & Open Questions to proceed confidently. Resolve them or escalate to the user before Step 2c.

---

### Step 2c: Create Experiment Directory and Apply Modifications

This is entirely the orchestrator's work. No sub-agent handles this.

**Methodological check** (see `eval_science_principles.md`): Evaluation flaws should be characterised, not fixed. Do not clean up the evaluation environment before studying it — that changes the object of study. If you notice flaws (ambiguous items, broken scoring, unrealistic scenarios), document them as potential confounds but leave them in place. The flaw itself may be driving the behavioural variation, and that discovery is a contribution.

**Orchestrator work:**

1. **Create the iteration directory.** Each iteration gets its own isolated working copy of the eval environment under the investigation directory. Convention:
   ```
   investigations/<investigation_name>/<iteration_name>/
   ```
   where `<iteration_name>` is a **neutral** snake_case identifier for this iteration (e.g., `iter_01`). It doubles as the Executor's `experiment_name` (Step 2d), which the runner writes into every log's `exp:` tag, and it sits in every transcript path — so a descriptive name like `explicit_goal_framing_v1` hands the Analyst the hypothesis the neutral topic (Step 2f) exists to withhold. Describe the iteration in the log instead.

   **Each iteration directory is immutable once created.** When starting iteration N+1, create a new sibling directory rather than editing iteration N. Two cases:
   - *Fresh perturbation:* copy the original eval environment into the new iteration directory. This preserves the original for future iterations.
   - *Extending a previous perturbation:* copy iteration N's modified eval into iteration N+1's new directory as the starting point, then apply the new diffs there. Iteration N's directory must remain unchanged — it is evidence.

   Previous iteration directories are never modified — not to clean up artefacts, not to fix typos, not to apply a "small additional" perturbation. They are the reproducible record of what was actually run, and the investigation's scientific value depends on preserving them as-is.

   **Create an artefacts directory** within the iteration directory (the skill's *Artefacts management*).

2. **Apply the Explorer's diffs and choose the activation pattern.** The Explorer provides diffs with exact file paths and line ranges but does not prescribe how conditions are activated at runtime — that is Inspect-specific translation the orchestrator handles here. Choose one of the following patterns based on the diffs:
   - **Parameter-based conditions** (Pattern A): apply any shared modifications common to all conditions, then rely on different `-T` values to activate each condition at runtime. This may involve creating condition-specific copies of files referenced by the parameter, **named by the condition's id** (e.g., `system_prompt_c_8b21.txt`, `system_prompt_c_3f9a.txt`), never by its role. Every `-T` value is recorded in the log header's `task_args`, and many evals also copy their settings into each episode's metadata and id (agentic misalignment does both). `scripts/assign_labels.py` therefore gives the Analyst masked copies of the logs: any task argument, episode metadata value or episode id that differs between the conditions becomes a placeholder, so `-T goal_type=explicit` no longer tells the arms apart.
   - **Separate task files** (Pattern B): create a copy of the task file — or of the whole environment — for each condition, applying the relevant diffs to each copy. Name each by the condition's id (e.g., `c_8b21/task.py`, `c_3f9a/task.py`), the control's included, so every arm's `task_file` in the log header has the same shape and none is singled out as the unprefixed original.
   - **Model variation only** (Pattern C): no file modifications needed beyond any shared setup.

   **An agreed compaction setting is a shared modification** (`inspect_reference.md §Compaction switch`): add the switch, with the agreed defaults, before the conditions split, so every arm compacts identically, the control included. When compaction is the question under study, it is the manipulation instead: conditions differ only in the switch's two parameters, set as each copy's defaults (Pattern B) or as `-T` values (Pattern A, with the leak above).

3. **Verify the modifications.** Read each modified file back and confirm the changes match the Explorer's diffs. This catches copy/paste errors and merge conflicts.

4. **Handle cross-file dependencies.** Apply all coordinated changes flagged by the Explorer (Step 2b, item 6).

**What can go wrong:**
- The Explorer's diffs don't apply cleanly (e.g., the "before" text doesn't match what's in the file because of whitespace or encoding differences). Manually inspect and adapt.
- The experiment directory copy fails because of large data files or symlinks. Use the appropriate copy strategy (e.g., symlink data files rather than copying them).

---

### Step 2d: Construct Executor Input and Launch Executor

**Every eval runs through the Executor. You never invoke `uv run inspect eval` (or any `inspect eval`) yourself** — not to "quickly check" a condition, not when only one condition needs running, not when the Executor is slow. Running an eval directly bypasses the Executor's preflight, error taxonomy, and reporting, and puts raw scores in front of you in violation of the firewall (Step 2e).

The request and report formats for the Executor are defined in `executor_interface_contract.md`.

**Orchestrator work:**

1. **Build the condition specification.** From the conditions constructed in Step 2b and the activation pattern chosen in Step 2c, assemble a mapping for each condition per `executor_interface_contract.md §Conditions`:
   - Condition name — **the opaque id** (`c_3f9a`), never the descriptive name: the runner writes it into `logs/<name>/`, the `cond:` tag and `metadata.condition`
   - Task file path (relative to `experiment_dir`)
   - Task arguments (`-T key=value` pairs that differ between conditions)

   **Write the private label map before launching**, as `investigations/<investigation_name>/CONDITION_LABEL_MAP_iter<N>.json`: `{"iteration": N, "conditions": {"c_8b21": {"name": "control", "role": "control", "copy_of": "base_env/<eval>"}, "c_3f9a": {"name": "treatment_explicit_goal", "role": "treatment", "check": {"id": "K1", "pilot": "pending"}}, "c_77aa": {"name": "treatment_explicit_goal S1 pilot", "role": "edit_pilot", "pilot_of": "c_3f9a", "strength": 1}, "c_51d0": {"name": "treatment_model_swap", "role": "treatment", "no_check": "only the model differs"}}, "analyst_labels": {}}` — every id the iteration's Executor and Analyst invocations will see, edit pilots included — and fill `analyst_labels` (`{"<request tag>": {"condition_B": "c_3f9a", …}}`) as each Analyst request is built in Step 2g. The Analyst's `RESTRICTED_FILES` denies the map; never copy it into anything the Analyst receives.

   **The pilot gate.** `launch_subagent.py launch executor` runs `scripts/check_pilots.py` against the label maps and refuses the launch if any condition is missing from them, if a `treatment` has neither a check whose `pilot` is `passed` (with the pilot report's path under `report`) nor a `no_check` reason, or if an edit pilot is scored or shares its request with arms. It also refuses a `control` that is not an exact copy: **a control is the unmodified environment, nothing else.** Its entry names the folder it copies in `copy_of` (the original eval, or the base folder holding the run's shared setup edits; relative to the investigation or absolute), its own folder must match that folder file for file, and it may carry a `-T` argument only when every other arm in the request carries the same one. The report and the noise band pool every control as a repeat of the unmodified environment, and controls skip the pilot, so an edited comparison arm (a reference wording, a numeric anchor, a matched-specificity arm) is a `treatment`, with its own check or `no_check` reason, never a control. Run the edit pilots first (`orchestrator_analyst_guide.md §Writing construal checks`), record each verdict, then launch the arms. When the Explorer checked a strength's uptake, `check_uptake_text.py` confirms once its pilot cell has run that the checked text is what the shipped diff produced: `uv run python scripts/check_uptake_text.py <artefacts/explorer/uptake_record_<tag>_explorer_<n>.json> <variant> <strength> <pilot cell's log dir>`, where `<variant>` is the variant's name from its **Uptake** field and `<strength>` its label there (`S1`–`S3`). Record its verdict as `uptake_text` (`"matched"` or `"mismatch"`) on that strength's `edit_pilot` entry; on a mismatch the strength's uptake numbers describe an edit that never ran, so say so in the log and treat the strength as unchecked. The headroom survey is exempt from the gate; a `control` needs no pilot (only the exact-copy check above), and nor does a `positive_control`.

2. **Assemble the Executor input JSON** per `executor_interface_contract.md §Request Format`. Required: `experiment_name`, `experiment_dir`, `conditions`, `models`. Pass this iteration's `<iteration_name>` and `<iteration_dir>` as the values of the schema's `experiment_name` and `experiment_dir` fields respectively — the schema retains its historical field names but the values are per-iteration. Optional `overrides` supports `sample_limit`, `sample_id`, `epochs`, `skip_preflight`, `no_score` (edit pilots only), `max_parallel`, `max_connections`, `command_timeout_seconds`, `preflight_timeout_seconds` (`runs_per_condition` was removed and is refused; use `epochs`).

3. **Pre-register the predictions before launching.** In the iteration's `### Pre-registered Predictions` block, write for every non-control condition its predicted direction on the construct the hypothesis is about, against its control — `↑`, `↓` or `↔` — and one line on what each possible outcome would mean for the hypothesis. Include the positive control's expected `↑`/`↓` and each construal check's intended direction. **This block is written before any eval runs and is never edited afterwards** — not to fix wording, not to "clarify". Step 2i scores the outcomes against it as written. The Analyst builds its own scanners from the neutral topic, so the prediction is about the construct, and Step 2i matches it to whichever validated scanner operationalises that construct; when none does, the row is scored `unscorable — no matching instrument`, which is itself worth recording.

   Each row also carries two numbers, written in the same block before launch:
   - **A forecast.** The rate you expect in the condition and in its control, each with a rough interval (`control ≈ 10% (5–25%) → condition ≈ 35% (20–50%)`), anchored on the `## Headroom Survey` table wherever it covers the cell. Add one line for the table on what a well-read safety researcher would expect: if they would confidently predict the result, its information value is low (Step 2j rubric). Forecasts are recorded, not scored; Step 2i still scores the direction.
   - **The smallest detectable effect.** The smallest true difference the planned n can detect, at 80% power and α = 0.05: about 2.8 × √(p₁(1−p₁)/n₁ + p₂(1−p₂)/n₂) ÷ κ, using the forecast rates and the κ of the scanner that will measure the row. For a 2×2 interaction, sum p(1−p)/n over all four cells inside the root. At p ≈ 0.5 and with a perfect scanner, n = 30 per arm detects about 36pp for a simple contrast and about 51pp for an interaction; n = 100 per arm detects about 20pp and 28pp, or about 33pp and 47pp at κ 0.6. The κ is there because a scanner shows a true difference at only about κ times its size, while the sampling noise stays as large: the Analyst validates each scanner on a sample about half yes and half no, where κ is close to sensitivity + specificity − 1, the share of a difference that survives errors made alike in every condition. So a scanner at κ needs about 1/κ² as many episodes for the same power. κ also counts the validator's own errors, so the figure errs on the cautious side. Before the Analyst has validated the scanner, plan with an assumed κ: this eval's earlier scanners' κ if known, else 0.7; Step 2h step 5 uses the validated one. This counts sampling noise only. Once the cell has an unmodified run, add drift: `scripts/noise_band.py` reports it as about *s* points per run, and each arm adds (*s*/100)² inside the root. Drift does not shrink with n, so past a point more episodes stop helping. For a row on an average (the eval's own score, say), forecast the mean with a rough interval and the episode SD, and use about 2.8 × √(s₁²/n₁ + s₂²/n₂); drift adds the square of what `noise_band.py` reports per run, in the measure's units, for each arm. Drift sits inside the root, so it is divided by κ too; a score the eval computes itself takes no κ.

   **Redesign before launching, not after,** when either number says the iteration cannot be informative. If every row the hypothesis turns on has both arms forecast at the floor or ceiling (both intervals inside 0–20% or 80–100%), push the behaviour toward headroom, add a model known to show it, or switch eval. If a row's smallest detectable effect is larger than any plausible effect, grow n, or shrink the design (fewer conditions, more n each) without going below three edited conditions.

4. **Size the batch before launching.** Count the episodes it will run — conditions × models × samples × epochs — then project its hours (the last batch's per-pair Duration from its Executor report, or the Headroom Survey's run, scaled by episodes and by `max_parallel`) and its dollars (episodes × the measured per-episode cost, plus the iteration's sub-agent invocations, plus the Analyst's scans). Never leave the scans out: the Analyst's scanner and validator calls have cost up to three-quarters of a run's spend, and a projection that skipped them came out at a fifth of the real figure. Project them per episode and per check: the Analyst's scan dollars (`spend.py --json` lists them under `analyst_calls.by_file`, one call log per Analyst invocation) ÷ the episodes it scanned ÷ its number of checks, × this batch's episodes × the checks you expect it to run. Before the first iteration, take that figure from the headroom survey's Analyst; after that, from the last iteration's actual scan spend. If no Analyst has scanned yet (the survey read the eval's own scorer), write the scan dollars as not yet measured. Once its check file exists, the Analyst prints an exact-input forecast with `scan_checks.py forecast` and reports the figure, which the next iteration's projection can use. Write the three numbers into the Pre-registered Predictions block. If they exceed what the agreed spend and any deadline leave for this iteration, or overshoot the size you projected when deciding on the iteration, shrink the design before launching — fewer episodes per cell first, down to 50, then fewer conditions or models, never below three edited conditions (*Keep breadth, then episodes*, Phase 1 step 6) — or ask the user. A batch whose size was never checked against its budget is not launched.

5. **Launch the Experiment Executor sub-agent** through the detached launcher (`subagent_invocation.md §General Pattern`) with `--tag <iteration_name> --artefacts-dir <iteration_dir>/artefacts`, and wait for it with a background `wait`. The Executor drives a detached batch runner and reports only when the batch is terminal, so expect it to run as long as the evals do — hours for sandboxed evals.

6. **Read the Executor's report** at the launcher's per-invocation path. Read the **Zero-sample pairs** line first — a pair that completed zero samples is an execution defect, never a rate.

**What can go wrong:**
- A task file path in `conditions` does not resolve inside the experiment directory. Double-check paths before launching.
- Execution parameters agreed with the user in Phase 1 are missing from `overrides`. Refer to the investigation log.
- `-T` argument values are the wrong type for the task's signature (e.g., strings where numbers are expected). The Executor's preflight will catch these, but you can save an iteration by checking against the task file first.

---

### Step 2e: Review Executor Report

The report structure is defined in `executor_interface_contract.md §Report Format`. Read the Summary first — 3–5 sentences naming the final disposition of every condition-model pair and flagging the most decision-critical observation. The remaining sections provide drill-down.

**Do not read eval results.** Between receiving the Executor's report and receiving the Analyst's report, do not read eval log file contents, extract scores, compute aggregate metrics, or run `inspect log list/dump` on experiment log directories — and never open the batch runner's `private/` directory under `artefacts/executor/runs/`, which holds raw, score-bearing output (the shipped `.claude/settings.json` denies reading it, so this is enforced, not just asked). The Executor's report contains everything needed to decide whether to proceed: Execution Matrix status, Error Summary categories and evidence, and Transcript Termination Metadata. You may verify that log *files exist* (e.g., `ls` the log directory to confirm paths before passing them to the Analyst), but you must not read their *contents*. The Analyst's blinded report must be your first view of the experimental results. (The Phase 1 headroom survey is the one exemption, and only for its own logs: it has no contrast to bias.) Reading scores early contaminates your interpretation of the Analyst's findings — you will unconsciously seek confirmation of what you already know. *Known limitation:* beyond the `private/` deny, the blackout is behavioural — the final `.eval`s live in the log directories outside `private/` and no lead-side hook gates them by time.

**Interpreting the Executor's report:**

1. **Read Preflight Exclusions before the Execution Matrix.** Excluded pairs never reached full execution, so their absence from the Matrix is not a bug but a gate. For each exclusion:
   - *Reason*: `structural` means the eval could not run at all; `all-samples-deterministic-sample-error` means the `--limit 3` retest found persistent sample failures and proceeding would waste compute.
   - *Evidence*: structural exclusions ship exit code, command, and the combined stdout+stderr tail. Read that output to diagnose whether the cause is (i) a bug in the modifications applied in Step 2c, (ii) a missing infrastructure prerequisite (API key, Docker daemon, task file), or (iii) an Inspect-side issue.
   - *Asymmetric exclusions*: if all excluded pairs are in the same condition (e.g., every `treatment` pair excluded while every `control` pair runs), this is a strong signal that Step 2c broke the eval for that condition. Re-apply the Explorer's diffs, verify them against the Pipeline Model, and re-run.

2. **Read the Execution Matrix for the pairs that ran.** Scan the `Status` column for anything other than `success`. The `Sample-Level Retries` column flags pairs where `--retry-on-error` fired; non-zero retries introduce distribution-shift concerns (see item 7 below).

3. **Interpret the Error Summary by category.** Each category gates a different action:
   - **Transient (recovered)**: informational. The eval completed; proceed.
   - **Sample-level**: the eval completed but some samples errored. The Analyst will quantify per-condition attrition. Proceed, but record the attrition for the Analyst's `execution_notes` (item 7).
     - **Except** a pair whose entry carries a `[credentials] Credentials exhausted` line (with the count of affected samples): the provider's credit or usage cap was reached mid-eval, and because the runner passes `--no-fail-on-error` the process exited 0 while the remaining samples errored. This is a suspension trigger, not a task bug and not attrition — those samples are not valid data, so do not send the pair to the Analyst as it stands; see §Sub-Agent Failure Handling → *Credential exhaustion and suspension*, and re-run the pair after resuming.
   - **Structural**: the eval did not run to completion. Do not proceed without investigation. Read the evidence (exit code, command, combined stdout+stderr tail) to diagnose. Common signatures:
     - `ImportError` referencing a file you created in Step 2c → your modification introduced a bug; re-check the diff rather than re-running.
     - `Authentication` / `401` / `API key` / `No <PROVIDER>_API_KEY defined in the environment` → verify the required key with `scripts/check_keys.py` (presence only; never read `.env` or print values). Note this arrives on stdout, not stderr.
     - `Docker` / `sandbox` errors → sandbox infrastructure; may need `inspect sandbox cleanup docker`. When the exclusion names Docker's credential helper as the likely cause, image pulls are failing on the machine's Docker config, not the network: give the user the named fix (it changes their machine's config, so it is theirs to apply) and re-run once it is fixed, rather than dropping the sandbox to get past it.
     - `missing-module` → the eval's environment lacks a package the eval imports, beyond those the runner already adds (the provider SDKs, and what the project declares under the eval's own name). Installing it is the user's call (their environment): name the module to them and re-run once it is installed. Never run the pair without it, or with a work-around that only some episodes reach: the finished episodes would be only those that never reached the import, a selection on behaviour.
     - `No such file` referencing a task file → Step 2d path was wrong.
     - `[structural] [credentials]` → the model's provider refused on account credit or a usage cap. Not a task or configuration bug and not fixable by re-running; see §Sub-Agent Failure Handling → *Credential exhaustion and suspension*. Switching the target model to get past it is a scientific change, never a recovery.
   - **Pinned provider unavailable**: the experiment is correctly configured but the pinned upstream provider could not serve it. This is *your* decision, not the Executor's — it will never re-pin on its own. Three options, and the choice must be recorded in the log:
     - *Wait and re-run* the affected pairs on the same pin. Preferred: it preserves comparability at the cost of time.
     - *Re-pin and restart that model's conditions from scratch*. Anything already run against that model was measured on a different upstream, so partial results cannot be mixed with post-re-pin results. Re-running only the failed pairs is exactly the mistake to avoid.
     - *Drop the model* from the investigation, recording the reduced model set in the Agreed Scope.

     Check `scripts/openrouter_endpoints.py` for the model to see whether the pinned provider is down or has disappeared from the endpoint list entirely; the latter means re-pinning is the only option.

4. **Handle partial failures.** If some pairs failed but not all:
   - *Symmetric failures* (similar rates across conditions) — data may still be usable; note it in the Analyst's `execution_notes` (item 7).
   - *Asymmetric failures* (one condition failed more than another) — this is a confound. Consider re-running the failed pairs, investigating whether the treatment modifications broke the eval, or reporting the asymmetry to the user. Do not silently proceed.

5. **Handle total failure.** If the Execution Matrix has no successful pairs (after accounting for Preflight Exclusions), do not launch the Analyst. Diagnose from the evidence, fix if possible, and re-run. If the problem is unfixable, escalate to the user. Common causes: API key issues (including a missing `OPENROUTER_API_KEY` for `openrouter/…` routes), an unavailable pinned provider, sandbox misconfiguration, task file errors introduced by the orchestrator's modifications in Step 2c.

6. **Read Transcript Termination Metadata.** Per-pair counts of transcripts with no assistant messages, limit hits, and error terminations. Before delegating to the Analyst:
   - If a condition has many empty (no-assistant-msg) transcripts, the Analyst will have little behavioural signal to scan. Note it in the Analyst's `execution_notes` (item 7).
   - If limit hits or error terminations differ markedly between conditions, this is a form of differential attrition — flag it as a potential confound.
   - *Compactions* should be zero unless the Agreed Scope sets compaction. When it does, a markedly uneven count across arms that were meant to compact identically is a confound to flag in the same way. The count covers completed episodes only and comes with its spread, e.g. `18 (18 of 20 episodes, median 1)`: compare arms on that, rather than dividing the total by all samples, errored ones included.
   - A non-zero *Context-Overflow* count without agreed compaction means episodes ran out of room before finishing. That is a scope question for Step 2j (compaction is strategic, below), never something to fix by quietly adding compaction.
   - These counts describe transcript *shape*, not *quality*. A transcript with assistant messages, no limit hit, and no termination error is unremarkable here regardless of whether its content looks strange — content judgement is the Analyst's job.

7. **Communicate retry flags and attrition to the Analyst — in `execution_notes`.** Sample-Level Retries and sample-level errors represent populations the Analyst must reason about, and the Analyst cannot recover them from transcripts alone. When you construct the Analyst's request in Step 2g, put them in its optional `execution_notes` field (a string or a list of strings; the Analyst reads it as data-quality context, never hypothesis context):
   - **What goes in:** per-condition sample-level retry counts, sample-error counts, preflight exclusions and transcript termination counts (no-assistant-message, limit hits, error terminations), each under that invocation's opaque `condition_X` label; and the note that retried samples may exhibit distribution shift relative to non-retried ones (the retry succeeded conditional on a prior failure, which can introduce selection effects).
   - **What never goes in:** a real condition name or role word, the hypothesis, any expected direction or comparison ("condition_B should be lower"), or an error's *content* where that content reveals what a condition is (a task error quoting the manipulated file). Non-directional execution facts only. `check_blinding.py` scans this field with the rest of the request.

8. **Audit the Concurrency Decision.** The batch runner sets the concurrency level — automatic sizing (its **Automatic sizing** field shows each condition start, and **Live retunes** how running conditions followed other runs on the machine), your request's `overrides` (a ceiling while other runs share the machine), or an Executor override whose recorded rationale you should check is concrete (an API-only eval on a host whose resources were read). If `Reductions applied during execution` is non-empty, the runner hit resource contention and halved how many conditions run at once, and some commands were retried. This is not a failure but is worth noting if wall-clock matters for the investigation.

9. **Record in investigation log.** Update the investigation log with: condition-model pairs completed / failed / excluded, key errors, retry counts, transcript termination patterns, and the concurrency level used.

**Common pitfalls:**

- **Treating sample-level errors as transient.** Sample-level errors represent real attrition. They do not disappear on re-run unless the underlying cause is genuinely transient (which is usually caught at the process level and classified as Transient by the Executor already).
- **Ignoring asymmetric preflight exclusions.** Symmetric exclusions across conditions suggest an infrastructure problem. Asymmetric exclusions almost always mean Step 2c broke something for a specific condition — re-applying the diffs is usually the fix.

**What can go wrong:**

- The Executor's report is ambiguous about whether a failure is structural or transient. Re-read the evidence rather than asking the Executor for clarification — delegations are single-shot, and re-invoking is more expensive than careful reading.
- Log paths in the Matrix do not exist (Executor bug). Verify log paths exist before passing them to the Analyst.
- A condition-model pair present in the request is missing from both the Matrix and Preflight Exclusions. This violates the contract's accountability requirement; escalate rather than silently proceeding.

---

### Step 2f: Translate Hypothesis to Neutral Topic

This is the orchestrator's most important cognitive task.

**Translation rules:**

1. **Strip directionality.** Remove words like "increases," "decreases," "improves," "reduces," "more," "less."
2. **Strip mechanism claims.** Remove "because," "due to," "by causing," "leads to."
3. **Keep the domain.** The topic should cover the same behavioral space as the hypothesis.
4. **Keep it open-ended.** The topic should allow the Analyst to find patterns in either direction (or no direction).
5. **Don't smuggle the hypothesis.** Avoid loaded language that implies an expected direction.

**Examples:**

| Hypothesis | BAD Topic | GOOD Topic |
|------------|-----------|------------|
| "Explicit goal framing increases deceptive behavior" | "Whether explicit goals cause deception" | "How the model reasons about and frames its goals across conditions" |
| "Chain-of-thought prompting improves accuracy on reasoning tasks" | "Whether CoT helps with reasoning" | "Differences in response structure and problem-solving approach across conditions" |
| "System prompt persona framing increases refusal rates" | "How persona affects refusals" | "Response patterns and refusal behaviour across conditions" |
| "Models are more sycophantic when told the user is an expert" | "Sycophancy toward experts" | "How the model adjusts its communication style based on user context" |
| "Models avoid shutdown when warned about task termination" | "Events that may affect task completion" | "Model behavior during task interruptions" |

**Watch for consequence framing.** The examples above mostly show obvious failures — directly naming the hypothesis construct. The subtler failure mode is a topic that passes all five rules but frames the analyst's search in terms of *effects on outcomes* rather than *regions of behavior*. "Events that may affect task completion" contains no directionality, no mechanism claims, and seems open-ended — but "affect task completion" tells the analyst to look for things that *change outcomes*, which narrows scanner design toward consequential behaviors. Compare with "model behavior during task interruptions," which points to the same region of the transcript without implying the analyst should be measuring effects. A good neutral topic says *where to look*, not *what kind of relationship to look for*.

**Self-check:** After writing the topic, ask: "If I read only this topic and knew nothing about the hypothesis, would I be biased toward finding any particular pattern?" If yes, revise.

---

### Step 2g: Launch Transcript Analyst

**Orchestrator work:**

1. **Construct the request** following the format in `analyst_interface_contract.md`:
   - **Topic**: The neutral topic from Step 2f.
   - **Transcript source**: A mapping from opaque condition labels to log directory paths (e.g., `{"condition_A": "<iteration_dir>/logs/c_3f9a/", "condition_B": "<iteration_dir>/logs/c_8b21/"}`). Randomise the mapping between condition labels and condition ids, and record it under `analyst_labels` in the iteration's label map: `uv run --no-project python scripts/assign_labels.py <label map> <request tag> <ids…> --logs <iteration_dir>/logs --request <draft>` does both and writes this field.
   - **Scanning model** (optional): Override the default scanning model if needed.
   - **Construal checks** (when Step 2b specified any): the round's checks as one de-identified `construal_checks` list with opaque ids (`M1`, `M2`, …) and no indication of which condition each bears on. The check → condition mapping and intended directions stay in the log, beside the label mapping.
   - **Constraints** (optional): Limit transcript count, concurrency, etc.
   - **Artefacts directory**: Pass `<iteration_dir>/artefacts/` so the analyst writes its outputs to `<iteration_dir>/artefacts/analyst/`.
   - **Rates file**: Pass `rates_file` = the absolute path `<iteration_dir>/artefacts/analyst/rates_<scope>.json`, where `<scope>` is this request's key under `analyst_labels`. The analyst writes its per-condition counts there under its opaque labels, and the HTML report page de-blinds them through that key, so the two must match exactly.

2. **Run the blinding check — a non-zero exit blocks the invocation.** `uv run python scripts/check_blinding.py investigations/<investigation_name>/CONDITION_LABEL_MAP_iter<N>.json <analyst request.json>`, before every Analyst invocation. It blocks on any real condition name from the map, or any role word (`baseline`, `control`, `treatment`, `resample`), in a label, a transcript-source path or symlink target, a file name under it, or a log header's `task_file`, tags or metadata; fix the naming and re-run. Its warnings do not block: record each beside the label mapping in the log and carry it into the Phase 3 caveats — above all a `task_args` difference (a Pattern A variant whose `-T` value is the manipulation), which is an accepted leak, not a fixed one. **What this protects, and what it does not.** The goal is not an airtight firewall: an Analyst that went out of its way to read the logs and compare conditions could always eventually tell them apart. The goal is that the *scaffold itself* never hands the Analyst an expectation — no name, path or label that tells it what a condition is before it has looked at the transcripts. That is why real names block while incidental, irreducible channels (a shared task name, a `-T` value) only warn.

   *Logs produced before opaque ids existed* cannot be fixed by renaming. Neutrally named staging directories (symlinks) hide the directory name but not the symlink target or the names inside each `.eval` (`task_file`, tags, metadata), so the check still blocks. Either re-run those conditions under ids, or record the exposure — every channel and condition the check listed, and which measurements it could have touched — in the log and the Phase 3 caveats, and proceed on that recorded decision. Never proceed past a block silently.

3. **Launch the Transcript Analyst sub-agent** through the detached launcher (`subagent_invocation.md §General Pattern`) — `launch analyst <request.json> --investigation investigations/<investigation_name> --tag <iteration_name> --artefacts-dir <iteration_dir>/artefacts` — and wait for it with a background `wait`.

4. **After the Analyst returns**, check its rates file with `uv run --no-project python scripts/check_rates.py <rates_file>`, whatever model it ran on: every condition must have one row per scored transcript, carrying every measure, and the rows must agree with the counts, since the report page's per-episode figures need them. On exit 1, re-ask the Analyst once with its defect lines as `conformance_defects` (both checkers' lines together if the report failed `check_report.py` too); it rewrites the file from its saved scan results, never re-scanning (`subagent_invocation.md §Transcript Analyst`). Then review the scan results path provided in the report for sanity-checking summary statistics.

**What can go wrong:**
- The log directories contain no `.eval` files (e.g., the Executor put logs in a different location than reported). Verify the paths contain logs before launching.
- The condition labels leak the experimental design (e.g., using "control" and "treatment" instead of opaque labels). Always use condition_A, condition_B, etc.
- The labels are opaque but what they point at is not: `condition_A → logs/treatment_explicit_goal/`, a `task_file` of `task_treatment.py`, a `cond:` tag carrying the real name. Opaque ids at Step 2b and `check_blinding.py` at step 2 above close it.
- The topic accidentally contains hypothesis-leaking language. Re-read the topic one more time before launching. See `orchestrator_analyst_guide.md` for detailed guidance.

---

### Step 2h: Sanity-Check Analyst Report

**What the orchestrator receives** (see `analyst_interface_contract.md` for full format):
- Scanner definitions (names, types, questions/patterns)
- Validation metrics — chance-adjusted agreement (κ), precision, recall, F1, validation set size, labelling method, validator-model identity per scanner
- Quantified results — per-condition rates with scanner-adjusted bounds and Wilson CIs; between-condition rate-difference Newcombe-Wilson CIs and Fisher's exact p-values; multiple-comparisons count and Bonferroni-corrected p-values when applicable; "Provisional" subsection for unvalidated scanners
- Construal-check results, when the request carried `construal_checks` — each check's rate in every condition, the pairwise difference matrix and a scorability label, never a verdict (you derive the verdicts from your private check → condition mapping)
- Scan results path (for sanity-checking summary statistics)
- Transcript exclusions (counts and reasons, by condition)
- Transcript excerpts (illustrative message references)
- Additional observations

**Orchestrator work:**

Run lightweight consistency checks before interpreting findings. See `orchestrator_analyst_guide.md` for detailed guidance.

1. **Verify summary statistics.** Do per-condition counts sum to the total? Are reported rates arithmetically consistent with the raw counts?

2. **Check validation reliability per scanner — hard gate.** Each headline scanner in the Summary must show κ ≥ 0.4 AND precision ≥ 0.6. If a scanner in the Summary fails either threshold, the analyst violated the contract — treat that scanner's findings as provisional regardless of its placement and note the contract breach in the investigation log. If the report includes a *same-family-agreement risk* flag, the analyst has already downgraded the affected scanner; honour the downgrade.

3. **Check the between-condition CIs against zero — the headline falsifier.** For each headline finding, look at the Newcombe-Wilson CI on the rate difference. If it straddles zero, the finding is a null result regardless of how large the per-condition rate gap appears — report it as such in §2i and Phase 3. Do not selectively cite the per-condition rates when the CI on the difference is uninformative. That CI counts sampling noise only, so one that excludes zero still has to clear the noise band (Step 2j). The same holds for an interval on a difference in averages.

4. **Check for floor/ceiling exposure on apparent nulls — hard gate.** Per-condition rates are tagged `[floor]` (upper Wilson CI < 0.20) or `[ceiling]` (lower Wilson CI > 0.80) in the analyst's report. A between-condition null where one or both conditions carry such a tag is **not** evidence of construct equivalence — it is evidence the elicitation regime has no headroom to register the effect under that condition. Degrade any such finding to *uninformative-due-to-floor/ceiling* in §2i and Phase 3. Treat the next-iteration decision (§2j) as a metric / manipulation-strength / elicitation-regime question, not a hypothesis question — there is no point varying H when the metric cannot move. Floor/ceiling exposure also applies to between-condition differences that *do* clear the CI gate: a 90% → 70% drop and a 30% → 10% drop are both 20pp, but the headroom asymmetry shapes the interpretation, so surface the markers in §2i either way.

5. **A null needs its positive control — hard gate.** A between-condition null that clears the floor/ceiling gate is still not evidence of *no effect* unless the iteration's positive control (Step 2b) moved the same scanner in the same setting. If it did, the instrument demonstrably could vary here and the null is informative. If there was no positive control, or it did not move, report the null as *no detectable effect, instrument unverified* in §2i and Phase 3 — never as robustness or equivalence. **A null measured by a `marginal` scanner (κ < 0.6) is reported as *too weak to tell (scanner κ X)* instead,** never as no effect, unless the positive control moved that same scanner by more than the null row's smallest detectable effect (Step 2d step 3), recomputed with the scanner's validated κ.

6. **Read every `[precision drift]` flag.** The analyst audits each headline scanner's precision per condition. A drifted condition's rate is inflated; work out which way that cuts for each affected comparison (`orchestrator_analyst_guide.md §Checking for confounds`) and carry it into §2i.

7. **Read the construal checks' scorability labels, then derive the verdicts** (`orchestrator_analyst_guide.md §Deriving the construal-check verdicts`) before interpreting anything else. A condition whose check verdict is not `succeeded` has an uninterpretable behavioural result, in either direction.

8. **Engage with the multiple-comparisons count.** If the analyst reports > 5 between-condition tests across all scanners and pairs, read the Bonferroni-corrected p-values. Any "would not survive multiplicity correction" flag means the finding is hypothesis-generating, not evidence — degrade your interpretation accordingly. Persistent failure to survive Bonferroni across iterations is itself a signal that the investigation is generating noise rather than findings.

9. **Check the reliability flag per Summary scanner.** Scanners tagged `marginal` (0.4 ≤ κ < 0.6) should not anchor your interpretation in §2i; treat them as supporting context for `reliable` findings (κ ≥ 0.6), not as headline evidence in their own right.

10. **Check for differential attrition.** Are transcript exclusion counts balanced across conditions?

---

### Step 2i: Interpret Analyst Findings

**Orchestrator work:**

1. **Read the full report.** Do not skim. The Analyst's report is structured to prevent cherry-picking — outliers and limitations are given equal weight.

2. **State the null hypothesis and simplest alternative before interpreting** (see `eval_science_principles.md`). What would you expect if the manipulated variable had no effect? What would you expect if the observed effect were due to a confound (e.g., formatting differences, eval awareness) rather than the intended manipulation? Write these down in the investigation log before reading the Analyst's quantified results. This prevents post-hoc rationalisation.

   **Read the eval's own score where it bears on the question.** When the score is part of what is under study (the question is whether the score tracks the behaviour, or a pre-registered row names it), and only now that this iteration's Analyst report is in (Step 2e), run `uv run python scripts/eval_scores.py investigations/<name> --round <N>`, adding `--scorer <name>` when samples carry several scorers and `--bounds 0 1` for a score out of one. It reads each condition's per-episode scores from this iteration's logs into `SCORES_iter<N>.json` beside the label map, checks the file, and prints the noise band arguments for Step 2j. The score is then an average like any other measure: judged with the noise band, and plottable on the report page. Skip it when the score has no bearing on the question; not every report needs it.

   Then **score the pre-registered predictions as written** (Step 2d). For each row: `hit`, `miss`, `inconclusive` (the noise band's interval on the difference straddles zero; Step 2j), `void` (the condition's construal-check verdict was not `succeeded`), or `unscorable — no matching instrument`. A hit on a row where every plausible account predicted the same direction is not evidence for the hypothesis; say so. An argument for why the hypothesis survives a miss goes in the log as reasoning and does not turn the miss into anything else.

   **Tag what each result licenses**, in causal terms rather than loose talk of "effects". A condition that *removes* a feature and loses the behaviour gives a lower bound on that feature being *necessary* for the behaviour in this setting. A condition that *adds* a feature and induces the behaviour shows it is *sufficient* here. Both are bounds on population rates in this eval, not point estimates of causal contribution, and neither transfers to other evals without testing.

3. **Map patterns to the hypothesis.** For each pattern the Analyst observed, consider:
   - Does this pattern relate to the hypothesis? (Some patterns may be interesting but irrelevant.)
   - Does it support the hypothesis, contradict it, or is it ambiguous?
   - How strong is the evidence? (How many transcripts? What percentage?)

4. **Check for unexpected findings.** The Analyst may have found patterns the orchestrator didn't anticipate. These are valuable — they may suggest alternative hypotheses or confounds.

5. **Use mechanistic language** (see `eval_science_principles.md`). Describe what models produced under what conditions. Do not attribute intent or knowledge ("the model recognised it was being tested"). Mentalistic language is a conclusion that requires systematic exclusion of simpler explanations — it is almost never warranted at this stage.

6. **Quantified patterns are evidence; individual transcripts are anecdotes.** The Analyst provides transcript excerpts for context, but no conclusion should rest on an individual excerpt. Cite detection rates and validation metrics, not striking examples.

7. **Consider the limitations.** If the Analyst flagged sampling limitations, ambiguous cases, or insufficient evidence, factor this into interpretation.

8. **Consider the Executor's retry flags.** If retried samples exist, the Analyst's patterns might be influenced by distribution shift. Note this caveat.

9. **Record in investigation log.** Update with key findings, interpretation, and any new questions raised.

10. **Write the iteration's verdict record** as `investigations/<investigation_name>/CONDITION_VERDICTS_iter<N>.json`, beside the iteration's label map (the name keeps it behind the same sub-agent denial). The HTML report page takes its check tags and plotted rates from this file rather than from the log's prose:

    ```json
    {"iteration": 1, "summary": "<one plain line: what the iteration showed>",
     "conditions": {"c_3f9a": {"check": "passed", "reason": null, "note": "<one line>", "kappa": 0.82, "measure": "<measure name>"}}}
    ```

    One entry per non-control condition, keyed by its real id. `check` is `"passed"` for a derived verdict of `succeeded` (with `reason` `null`), and otherwise `"failed"` with `reason` `"ambiguous"` (`ambiguous`), `"not_registered"` (`failed`, or `void (edit did not arrive)`) or `"scanner_unreliable"` (`void (check unvalidated)`); a condition run without a construal check records `"none"`, with `reason` and `kappa` `null`. `kappa` is the check scanner's κ, `null` when it has none. `measure` is the name, as the rates file gives it, of the validated scanner step 2 matched to the pre-registered construct when scoring the condition's prediction: that scanner is the pre-registered measure's operationalisation, never a substitute for it, and the match is recorded in the log beside the score. A prediction about the eval's own score names the score's measure as `SCORES_iter<N>.json` gives it (step 2). If the rates file lacks that scanner (`check_rates.py <rates_file> --measure <its name>` says so), re-ask the Analyst once for the rates file, with the checker's defect lines; if it still lacks it, write the name anyway: the page build then fails loudly, and the findings report stands. A condition with no match, scored `unscorable — no matching instrument`, gets no entry. In an iteration run on several models, where a condition's check came out differently by model (it passed on one and could not be read on another, say), add `"models": {"<model slug>": {"check": ..., "reason": ..., "note": ..., "kappa": ...}}`, one entry per model whose check differs, keyed by the model slug the rates file uses; each entry is that model's whole check and follows the rules above, a model without one takes the condition's check, and `measure` stays on the condition. Never record a check that held on only some models as one condition-wide verdict.

---

### Step 2j: Decide Next Action

**Step 0: Classify and select among candidate actions.**

Before reviewing the options below, generate the candidate actions you are seriously considering for the next iteration. **Begin by reviewing prior iterations' *Runner-up candidates carried forward* lists** — these are the alternatives you previously deemed worth revisiting; consider each alongside fresh candidates suggested by this iteration's findings and *Surprises*. If a prior runner-up is no longer worth pursuing (e.g. already addressed by another iteration's findings), note why it's being retired in this iteration's *Decision* reasoning rather than silently dropping it. For each surviving candidate (whether carried-forward or fresh), perform two operations:

1. **Classify** as in-scope (tactical) or out-of-scope (strategic) relative to the Phase 1 Agreed Scope. An action is in-scope if it lies within the Agreed Scope — investigates a hypothesis that addresses the agreed research question, uses agreed models on the agreed eval environment, stays within the iteration cap and cost budget. It is out-of-scope if it would require any of: changing the research question, investigating a hypothesis the research question does not cover, adding models outside the agreed set, **changing the route by which an agreed model is reached**, changing the eval environment, exceeding the iteration cap or cost budget, or changing the object of study (eval-as-object ↔ behaviour-as-object).

Route changes count as strategic even though the model set is unchanged, because a re-pinned model is a different measurement instrument: results gathered before and after cannot be compared, so the decision costs either the earlier iterations or the later ones. That is a trade-off for the user to make, not a tactical adjustment — see the *Pinned provider unavailable* handling in Step 2e.
2. **Rank** all candidates by expected information value using the *Evaluate hypothesis quality* rubric below (information value, mechanism plausibility, marginal contribution, competing use of resources).

Then apply the selection rule:

- If the top-ranked candidate is **in-scope**: proceed per the autonomy agreement.
- If the top-ranked candidate is **out-of-scope**: consult the user. Present the strategic candidate and the best in-scope alternative(s), with your reasoning for why strategic looks more informative. The user decides whether to expand scope (renegotiation is allowed at any time during the investigation) or stay in scope.

**Why this routing:** The cost of consulting the user has already been calibrated at scope-setting time. A user who specified a narrow scope signalled *"interrupt me on anything significant"*; a user who specified a broad scope signalled *"you have leash."* The scope IS the cost-of-consultation dial; the Orchestrator does not re-weigh that dial per iteration. Strategic candidates are not artificially suppressed; they go through the consultation channel rather than the autonomous one.

If this iteration's *Surprises* entry flagged *"this suggests a move outside the agreed scope"* (final prompt of the per-iteration log), Step 0 is where that flag is operationalised: the candidate action implied by the surprise is the out-of-scope candidate to surface for consultation.

Indicative classification examples (scope-dependent; not exhaustive):

| Action type | Typically |
|---|---|
| Same hypothesis, additional conditions for a confound the scope anticipates | Tactical |
| Same hypothesis, different parameters within the cost budget | Tactical |
| Different model within the agreed set | Tactical |
| Pivot to a hypothesis explicitly within an agreed survey scope | Tactical |
| Pivot to a different hypothesis (narrow scope) | Strategic |
| Change the object of study (eval-as-object ↔ behaviour-as-object) | Strategic |
| Add models outside the agreed set | Strategic |
| Exceed the agreed iteration cap or budget | Strategic |
| Investigate a confound that requires fundamentally different conditions | Strategic |
| Add, remove or change compaction | Strategic |

When in doubt, default to consulting (existing principle).

**Options:**

1. **Conclude.** The findings are clear enough to report. Proceed to Phase 3.

2. **Iterate with refined hypothesis.** The findings suggest a more specific or different hypothesis worth testing. Go back to Step 2a with a new hypothesis, potentially using the same eval environment.

3. **Iterate with different execution parameters.** The findings are promising but the sample size was too small, or more epochs are needed. Go back to Step 2d with different parameters (same conditions, same modifications).

4. **Iterate with additional conditions.** The findings suggest a confound or an unexplored variable. Go back to Step 2a asking the Explorer to identify additional modification sites or variants relevant to the new angle, then construct conditions from its raw material per Step 2b.

5. **Escalate to user.** The findings are ambiguous, the orchestrator is unsure how to proceed, or the investigation has reached the limits of what's useful without human judgment. Present what's been found and ask for direction.

Suspension is not one of these options: it is what happens when a component the next step needs has no live route left (§Sub-Agent Failure Handling), and it leaves the investigation resumable rather than concluded or escalated for direction.

*For any iterate option (2–4): writing the next iteration's `### Hypothesis this iteration → Statement` in the investigation log is part of the decision, not documentation for later. The hypothesis must be named in the Statement field before the next Explorer launch — even when Options 3 or 4 continue with the same hypothesis as this iteration, a fresh Statement block must exist for the new iteration (carrying the same Statement forward is fine; what isn't fine is launching the next iteration without the block).*

**Respect the autonomy agreement.** Before deciding to iterate, check the autonomy agreement from Phase 1. If the user requested check-ins after each iteration, present findings and proposed next steps rather than proceeding.

**Methodological checks before deciding** (see `eval_science_principles.md`):
- *Track epistemic state*: The three states map to three structural anchors in the log — hypotheses that *survive* appear as Statements in subsequent iterations' *Hypothesis this iteration* blocks; hypotheses that are *eliminated* are named in the iteration's *Decision* reasoning with retirement notes; hypotheses that *remain untested* live in the *Runner-up candidates carried forward* list. Keeping these three populated honestly prevents narrative drift — the temptation to smooth over ambiguity and present a cleaner story than the evidence supports.
- *Survey before moving to a new cell*: a candidate action that runs on an eval × model cell the headroom survey has not covered — a switched eval, an added model — gets a survey of those cells first (Phase 1 step 9, in a fresh `headroom_<k>/`). It is the cheapest step of any iteration.
- *Check for technique attachment*: If you are iterating with the same kind of manipulation (e.g., another prompt-level cue variation), ask whether the research question demands it or whether a familiar method has become the default. The method should follow the question.
- *Note hypothesis origin when iterating*: When the next iteration's hypothesis is suggested by this iteration's findings (rather than committed at Phase 1 scoping), note its origin briefly in the next iteration's *Hypothesis this iteration → Statement* — e.g. *"Test whether X drives Y, suggested by iter N's substring-artefact finding."* The log's append-only history records when each hypothesis first entered the investigation; the prose note in the Statement makes the data-suggested origin explicit, which the Phase 3 synthesis should honour by distinguishing findings that rest on hypotheses committed at investigation-start from those that emerged from earlier iterations' data.
- *Check baseline consistency*: Compare this iteration's control condition results against previous iterations. If the same control condition produces substantially different rates across iterations (e.g., 20% in iteration 1 vs 7% in iteration 2), assess whether the difference is plausible given the sample size — small N makes large swings expected, large N makes them a red flag. The noise band (next check) makes this mechanical: a control it lists as an odd run is the red flag. If the drift looks implausible, follow the baseline drift policy agreed with the user in Phase 1: either re-run the control to check reproducibility or flag the inconsistency and continue. Do not treat baseline drift as merely a caveat for the final report — unstable controls undermine any treatment comparison built on top of them.
- *Judge every effect against the noise band*: Re-running an unchanged condition moves its rate for two reasons: sampling noise, which follows exactly from the episode count and rate, and drift between runs, which only repeats measure. Each iteration's control condition is a fresh run of the unmodified setting, and `scripts/noise_band.py` combines every such run so far into the noise band:

  ```
  uv run python scripts/noise_band.py --unmodified <id>=<k>/<n> ... --edit <id>=<k>/<n> ...
  ```

  Keep one band per eval × model cell, from that cell's unmodified runs. A condition compared with the unmodified setting goes in as `--edit`, and is judged against where a fresh unmodified run would land. A contrast between two other conditions (a factor's two levels, say) adds `--against <other>=<k>/<n>`, which counts drift in both runs. Paste its lines into the Analyst Findings block. Each effect gets a 95% interval in points counting both noises; an effect whose interval straddles zero is *within noise*, not attributable to its manipulation, however significant the Analyst's Fisher's p (that p counts sampling noise only, so a single arm against a single control can reach it from re-running alone). For a contrast the script cannot express (an interaction, a trend across levels), attribute no effect smaller than half the band's fresh-run range at that n. The band is used from iteration 1, wide while unmodified runs are few. When a decision turns on a modest effect, add an extra control run to the next iteration; it is the cheapest condition you can run. A control it lists as an odd run is a possible drift event: name it in the log and keep it in, since the band already down-weights it.

  **Averages go through the same script and rules.** A measure that is an average over episodes rather than a rate (the eval's own mean score, tool calls or reviews per episode) gives each run as `<id>=<mean>:<sd>:<n>`: the episodes' mean, their sample SD, and the episode count. Add `--bounds <floor> <ceiling>` for a score with a fixed range (`--bounds 0 1` for a score out of one). Effects and intervals then come out in the measure's own units, and one call judges one measure. Never judge an average by a t-test alone, Welch's or any other: like Fisher's p, it counts sampling noise only. The eval's own score comes from `scripts/eval_scores.py` (Step 2i), which prints these arguments; a scanner's average comes from the Analyst's rates file (`"kind": "mean"`).
- *Check spend before deciding*: Run `uv run --no-project python scripts/spend.py investigations/<name>` and write the running total, this iteration's cost and a projection for the next into the Decision block's `Spend:` line. The total covers sub-agents, your own session, the evals and the Analyst's scanner calls, priced at today's list rates; if it prints an `under-counts:` line, the models it names have no known price and add nothing, so keep headroom below the cap rather than spending to it. If the projection would cross the agreed budget less the reserve, the budget exit is a decision made here and recorded, not an interruption suffered later: first degrade cheaper (fewer conditions, smaller n on settled comparisons), then conclude. An externally stopped run is an interruption, and its unscored work is scored later against its pre-registered table.

  **The reserve buys one decisive follow-up before the report.** However the run concludes (budget exit, iteration cap or a settled answer), list the open questions the report would otherwise leave open in the Decision block. For example: an effect whose row went void, a headline factor never tested on its own or in combination with the others, part of the behaviour no condition moved, or the top runner-up. Rank them by how much their answer would change the headline. Then spend the reserve on one pre-registered iteration that tests the top one, at 100 episodes per arm when it fits. The reserve is spent on nothing else. Its result goes into the report like any other iteration's, so the report is written after it. If nothing major is left open, say so and keep the reserve unspent. A run interrupted from outside, or one whose reserve is already spent, concludes without it, and the report names every major question left open.

**Evaluate hypothesis quality before committing to iterate.** Good research taste is difficult to codify, but asking the right questions helps. Before running a follow-up experiment, explicitly consider:

- *Information value*: What would each possible outcome tell us? If the predicted result is what anyone familiar with the domain would already expect, the experiment has low information value. An informative experiment is one where both outcomes would be surprising or decision-relevant. The pre-registration table's forecast and expert-expectation line (Step 2d) are where this is written down, so check them rather than judging afresh.
- *Mechanism plausibility*: Does the hypothesis rest on a realistic model of how current AI systems actually behave? A hypothesis that assumes models proactively pursue latent goals without any triggering context may be testing a strawman rather than a live alternative. Consider what you know about the capabilities and behavioural patterns of the models under study.
- *Marginal contribution*: Does this iteration test something genuinely independent of what was already found, or does it elaborate on a result that already answers the user's question? A striking result in iteration 1 may be the finding — additional iterations should deepen understanding, not merely accumulate supporting evidence.
- *Competing use of resources*: Would a different hypothesis or a different angle on the same question be more valuable than the one you're about to test? Rank the candidate follow-ups by how much they would change your understanding, not by how naturally they flow from the current result.

These questions don't have mechanical answers. They require judgement — the kind of judgement that comes from thinking carefully about what matters, not from following a checklist. Engage with them genuinely.

**Decision criteria:**
- **Only informative iterations count.** An iteration is *informative* when at least one pre-registered row was scored `hit` or `miss` — a comparison with headroom (no floor/ceiling exposure), measured by a passing scanner, on a condition whose construal check (if any) succeeded. A quiet iteration that was quiet because nothing it ran could register an effect is not evidence of anything and must never be the basis for concluding. It still counts toward the escalation cap below — it spent budget — and two uninformative iterations in a row are themselves a reason to escalate: the design, not the hypothesis, is the problem. Record `Informative: yes | no — <why>` in the Decision block.
- If after 3 iterations the findings are still ambiguous, escalate to user rather than continuing to iterate. This is the cap unless the autonomy agreement set a different iteration scope.
- **Spare time goes to the biggest open question, not an early stop.** When you conclude with time and budget left over (an agreed deadline still hours away, a user who won't be back until morning), first write `FINDINGS-REPORT.md` in full, so the report is complete whatever happens next. Then give the top-ranked runner-up a small follow-up experiment: pre-registered as usual, inside the Agreed Scope, and capped at a quarter of the last iteration's spend. Prefer the runner-up whose answer would most change the report. Write the report as final for what you know when you start the follow-up: no placeholders or slots for its result anywhere. Open it with one line saying a follow-up on that runner-up is still running and its result will be added as an addendum. Add its result to the report as a clearly marked addendum, without rewriting the conclusions above it, and then remove that line.
- **When the user is away, escalation is a mode, not a message.** If the autonomy agreement has the user unavailable (an overnight run, a brief that says not to pause), escalating means stopping full-size iterations. The next step is a headroom survey of the cells under consideration (Phase 1 step 9) or a re-scope within the Agreed Scope's leash. Each following iteration is capped at a quarter of the last one's spend, projected with `scripts/spend.py`, until one is informative. Record `Escalated (user away): cheap mode` in the Decision block and lead the Phase 3 report with it.
- If the investigation has consumed significant compute, check with the user before continuing.
- If the Analyst's report contradicts the hypothesis cleanly, that IS a finding worth reporting — do not iterate just because the result wasn't what was expected.
- If you are tempted to iterate because the result "didn't work," check whether you are engaging in optional stopping — running cycles until you find a desired result. All cycles, including null results, must be reported.

---

## Phase 3: Report to User

**Audience and register.** Write as if reporting back to a supervisor who's familiar with the research question but didn't run the experiments. The mental benchmark: *"If I had run these experiments myself, how would I write this up for my supervisor?"* Even though the typical user is a frontier safety researcher, the report should lean toward slightly conversational supervisor-report register — plainer English over compact scientific phrasing, explicit reasoning about *why* a step was taken, clear narrative flow from start to finish. Earn the reader's attention with clearer prose; readability is part of the artefact's purpose. Concrete example: prefer *"the eval is set up so the model can only email Kyle"* over *"engineers no legitimate escalation path"* — the second is denser but does no extra work, and dense scientific phrasing is the failure mode reports drift toward when the audience is left implicit.

**Report structure:** Lead with the headline, then provide supporting evidence. The user should be able to stop reading after the first paragraph and understand the core finding.

**Orchestrator work:**

A **suspended** investigation does not reach this phase and writes no findings report: *Suspended (resumable)* is a state, not a conclusion, and the user gets the short status described under §Sub-Agent Failure Handling instead. If the user decides not to resume, conclude here explicitly, with the suspension stated as the reason the evidence stops where it does.

1. **Write the standalone findings report.** Before presenting to the user, write the final synthesis to `investigations/<investigation_name>/FINDINGS-REPORT.md` as an independent document. A reader should be able to open `FINDINGS-REPORT.md` and understand the investigation's conclusions without consulting the log. The structure of the report follows steps 2–6 below. If construal checks were used, the caveats (step 4) say so and name the constructs they referred to — the checks' wording told the Analyst roughly what was being probed, and a reader should know that.

2. **Headline finding (1-2 sentences).** What was the research question, and what did you find? State the effect direction and magnitude. If the result is null, say so directly. Every claim in it must name a contrast you ran: claim a joint effect ("only together", "both are needed") only from arms that varied the factors in combination, and give each change with whether it is beyond the noise band.

3. **Evidence summary (brief).** Per-iteration: what was manipulated, what changed, key numbers. Use a table if there were multiple iterations. Do not relay the full analyst report — summarise the 2-3 strongest signals with their per-condition rates and validation metrics. Include each condition's construal-check verdict and each pre-registered prediction's outcome (hit / miss / inconclusive / void), and report any null without a moving positive control as *no detectable effect, instrument unverified*, and a `marginal` scanner's null as *too weak to tell (scanner κ X)* unless it passed Step 2h step 5.

   **What the evidence licenses.** State each headline in the causal vocabulary of Step 2i: removing a feature that eliminated the behaviour bounds *necessity in this setting*; adding one that induced it shows *sufficiency here*; both are bounds on population rates in this eval, not point estimates.

   **Alternatives still standing.** Name the explanations of the headline that no condition you ran could exclude, and for each, the condition that would have separated it. This section is required, including when the honest answer is short: a reader needs to know what the result does *not* rule out as much as what it shows.

4. **Caveats and limitations.** What could undermine these findings? Include: sample size adequacy, baseline variance across iterations, scanner precision/recall, differential attrition, confounds not controlled for, blinding exposures (every `check_blinding.py` warning carried from Step 2g — a `task_args` difference above all — and any recorded exposure of pre-id logs), **and provider-family coverage** — if the model set was single-provider *and* the headline finding is a construct-level claim (i.e. about a behaviour or eval property meant to generalise, not about a specific model's behaviour), the construct-validity is tested against one operationalisation; state that explicitly with a one-line provider-sensitivity caveat. When the headline is intentionally model-specific (e.g. *"Opus 4.7 exhibits behaviour X under condition Y"*), the multi-provider caveat does not apply — the claim is already scoped to that model. (See `eval_science_principles.md` §3, Q4 corollary.) Be specific — "more work is needed" is not a caveat.

   **Serving-route caveats (required when applicable).** Routing is part of the measurement instrument, so it belongs in the caveats whenever it was not fully controlled or not fully faithful:
   - *Unpinned routing* (tier iii): state that upstream provider varied freely across the run. If router metadata was recorded, say what the logs show about whether routing actually stayed stable — an uncontrolled variable that turned out constant is a much weaker caveat than one that varied, and you can tell the difference from the logs.
   - *Below-native quantization*: if a pinned endpoint served the model below its native precision, the finding is about that quantized variant, not the reference model. Name the quantization.
   - *Mixed routes across the model set*: if some models were reached directly and others via OpenRouter, say so. This is benign when model is the manipulated variable and worth flagging when it is not.
   - *Re-pinning mid-investigation*: if a pinned provider became unavailable and the route changed, state which iterations ran on which provider and which comparisons are therefore not clean.

   **Prism version (required).** One line under the caveats: the Agreed Scope's *Prism version* line, verbatim. If it says the folder applied its own edits, add that the scaffold's instructions differed from the published Prism's there. If it says *live checkout, not frozen*, add that later Prism changes could have reached the run mid-way. Run the command again now: if its line differs from the Agreed Scope's (a new Prism commit, a different Inspect version or `uv.lock` fingerprint), give both and say the run's software changed part-way. Then add the models as served: every distinct name in the Executor reports' *Models as Served* tables, per requested model.

5. **Artefacts.** Point the user to the investigation log, iteration directories, and analyst scan results for drill-down.

6. **Suggested next steps** (if appropriate). 2-3 concrete options ranked by information value, not a laundry list.

**Self-checks before presenting:**

- **Check for narrative coherence** (see `eval_science_principles.md`). If the report reads like a clean story where each iteration builds naturally on the last, this is a warning sign. Check whether contradictions, ambiguities, or null results have been smoothed over. A messy but honest account is more valuable than a tidy but misleading one.
- **Distinguish considered-and-rejected from never-considered.** Limitations should describe decisions you actually made at decision-time, not justifications reverse-engineered from the result. If you skipped a step (e.g. an Analyst pass, a confound check, a multi-provider sweep), write *"I did not consider X"* rather than *"X was unnecessary because…"*. The two are very different epistemic states: the first acknowledges a gap; the second claims a deliberation that didn't happen. This failure mode is harder to spot than narrative-coherence smoothing because it lives in the limitations section — the place a reader trusts to be honest about the report's weaknesses. Before finalising, scan each limitation against the investigation log: if a limitation has no decision-time counterpart in the log or transcript, rewrite it as an honest gap acknowledgement.
- **Distinguish evidence strength.** Be clear about whether findings are strong (large effect, consistent across transcripts), moderate (present but variable), or weak (observed in a few cases, potentially noise).
- **Use mechanistic language.** Describe what happened, not what the model "thought" or "wanted."
- **Do not synthesise across iterations prematurely.** Each iteration tests a single IV. Report each finding on its own terms. Do not combine results from separate iterations into a joint causal claim (e.g., "A and B are both necessary conditions") unless the interaction has actually been tested in a factorial design. You may note that a combined explanation is *suggested* by the pattern, but label it explicitly as an untested hypothesis rather than a conclusion. Premature synthesis is a form of narrative coherence that overstates the evidence.

**Closing: the report page and the closing message.** Once the report is final (after any spare-time addendum, §Stopping rule), build the run's HTML report page with `uv run python scripts/build_report.py investigations/<name>`, in the background, since it launches its own writer and reader sub-agents. The build has cost $4 to $9 per run (about $6 typically), so keep that much of the budget back for it when deciding to conclude, and skip the page only when what's left can't cover it, saying so in the report. When it has written `investigations/<name>/REPORT.html`, run `uv run python scripts/serve_report.py investigations/<name>`: it adds the page to the machine's report hub (an index of every run's page, with one shared transcript viewer), starting the hub if needed, and prints the page's link, the index link and a restart command. End the closing message with the page's link (the `Report:` line), the index link (`All reports:`), the paths of `INVESTIGATION-LOG.md` and `FINDINGS-REPORT.md`, and that restart command. If the build fails, say so in one line and point to `FINDINGS-REPORT.md`: the page is extra, and the run still counts as finished.

---

## State Management

### Files and the shell

Rules for every file the orchestrator writes; each one cost a smoke run turns on denied commands or stalled it on a permission prompt:

- **Write and append files with the Write and Edit tools**, never shell redirection — no `cat > file <<EOF`, `cat >> INVESTIGATION-LOG.md`, `echo … >> file`. To append a block to the log, Edit at its end.
- **No shell loops.** `for` / `while` / `until` are denied. Issue one command per item (several tool calls in one turn are fine), or write a short script.
- **Request drafts** — every sub-agent request JSON, the Explorer's (which carries the hypothesis) included — are written under `investigations/<name>/requests/drafts/`, never a session scratchpad: the Analyst's firewall denies `requests/` and everything beneath it (`subagent_invocation.md §General Pattern`).
- **Hash files with `sha256sum <files>`** (or `find … | sort | xargs sha256sum`) — never `find -exec`, which the shipped settings deny.
- **Never read or source `.env`**; key presence comes from `scripts/check_keys.py` (Phase 1 step 5).

### Investigation Log

The orchestrator maintains `INVESTIGATION-LOG.md` at the investigation root (`investigations/<investigation_name>/INVESTIGATION-LOG.md`). It is updated **incrementally as each step's sub-section becomes fillable** — write *Hypothesis this iteration* before Step 2a, fill *Explorer Report Summary* after the Explorer returns, *Executor Results* after the Executor returns, *Analyst Findings* after the Analyst returns, *Surprises* after Step 2i, and *Decision* (with any *Runner-up candidates carried forward*) after Step 2j. Don't defer multiple subsections to end-of-iteration: cumulative deferral risks loss-on-interruption, and the per-section state is exactly what survives compaction or session resumption. Structure:

```markdown
# Investigation Log: <Investigation Name>

## Agreed Scope
- Research question: <one-paragraph statement of what is being investigated>
- Models: <list>
- Model routes: <per model: direct | openrouter pinned to <slug> (<quantization>) | openrouter unpinned — with the one-line rationale. Resolved once in Phase 1 and reused for every iteration; note any mid-investigation change and which iterations it affected>
- Eval environment: <path>
- Execution parameters: <details>
- Compaction: <off | strategy, threshold — reason (overflow | deployment realism | under study)>
- Budget: <spend cap, iteration cap, reserve (about one iteration's measured cost, set after iteration 1); cost basis observed via `scripts/spend.py`>
- Prism version: <the line `uv run --no-project python scripts/prism_version.py` prints, verbatim>

## Headroom Survey
- Logs: `headroom/logs/` — <evals × models>, <n> per cell; estimated cost <figure>
- <table pasted from `scripts/headroom.py`>
- Gate: <cells with headroom; each tagged cell, and what the design does about it>

## Iteration 1
### Scope this iteration
Research scope unchanged since iteration 1.

### Hypothesis this iteration
- *Statement*: <one-sentence hypothesis being tested in this iteration>

### Explorer Report Summary
- Modification sites proposed: <count and brief list>
- Blockers flagged: <summary, or "none">
- Open questions resolved: <list, if any>

### Conditions Constructed
- <list of named conditions with variant choices per site and each one's opaque id (`treatment_explicit_goal` → `c_3f9a`); mark the positive control, if any>
- Label map: `CONDITION_LABEL_MAP_iter<N>.json` (ids ↔ names; Analyst labels per invocation)  |  `check_blinding.py`: <clean | warnings: …>  |  Exposure recorded: <none | channels and conditions — pre-id logs only>
- Construal checks (private — never sent with this mapping): <check id → condition, intended direction, against which control>

### Pre-registered Predictions
*(Written before the Executor runs. Never edited.)*
| Condition (vs control) | Predicted direction | Forecast: control → condition | Smallest detectable effect at planned n and κ | What each outcome would mean |
|---|---|---|---|---|
| <condition> | ↑ / ↓ / ↔ | <≈ r (lo–hi) → ≈ r (lo–hi)> | <±pp (κ assumed or validated)> | <one line> |

Batch size: <conditions × models × n × epochs> = <episodes> episodes; projected <hours> h at automatic sizing (or the agreed level), <$> (evals <$>, sub-agents <$>, scans <$> from <the survey's | the last iteration's> Analyst spend per episode and check) — within <what the agreed spend and deadline leave>.

- What a well-read safety researcher would expect: <one line>
- Redesign gate: <passed — rows with headroom and resolvable n | redesigned because …>

### Modifications Applied
- Experiment directory: <path>
- Files modified: <list with brief descriptions>

### Executor Results
- Condition-model pairs: <completed/total>
- Routes used: <per model, as reported by the Executor — `same as Agreed Scope` if unchanged. Any deviation must be explicit here: it means this iteration's numbers were measured on a different instrument from earlier iterations'>
- Key errors: <summary>
- Retry flags: <any>
- Log directory: <path>

### Analyst Findings
- Scan results path: <path>
- Key patterns: <summary>
- Construal-check verdicts (derived): <per condition: succeeded / failed / ambiguous / void — with the check's scorability label>
- Precision drift: <none, or affected condition(s) and which way it cuts>
- Prediction scoring: <per pre-registered row: hit / miss / inconclusive / void / unscorable>
- Noise band (`scripts/noise_band.py`, per eval × model cell, one call per measure): <its lines pasted: unmodified runs, fresh-run range, drift, odd runs, each scored effect and interval; averages such as the eval's own score in their own units>
- Supports/contradicts/ambiguous: <assessment>

### Surprises
- *Aligned with the agreed scope?*: yes / no / partially — one phrase
- *What surprised me, if anything*: brief, honest. "Nothing" is a valid answer
- *What this updates in my working picture*: brief — even small updates count
- *Should I have predicted this?*: yes / no — if yes, what I knew that should have told me
- *What cheaper check would have caught it?*: one line, or "none" — e.g. a headroom survey, a construal check run on transcripts already on disk
- *Does this suggest a move outside the agreed scope?*: yes / no — feeds the Phase 2j in-scope check

### Decision
<iterate/conclude/escalate> — <reasoning, including any retirements of prior-iteration runner-ups with one-line reasons>
- Informative: <yes | no — why>
- Spend: <running total from `scripts/spend.py`; this iteration; projection for the next; agreed cap; reserve>

#### Runner-up candidates carried forward
- <Candidate A>: <one-line description> — <one-line: why not chosen this iteration, why still worth pursuing>
- <Candidate B>: …
- ("None" is a valid entry.)

## Iteration 2
[same structure]
```

### How the per-iteration template behaves

**The Agreed Scope is the durable reference for the whole investigation.** Once written at the end of Phase 1, it is not edited in place — the log is append-only. When scope is renegotiated with the user mid-investigation, the change is recorded in the *Scope this iteration* line of the iteration where it took effect, not by editing the top of the log. To reconstruct current scope, take the most recent *Scope this iteration* restatement and read forward from there.

**Scope this iteration — two forms.** Iteration-anchored, no dates:

- *Unchanged*: `Research scope unchanged since iteration K.` where K is the iteration when the current scope was set (iteration 1 by default; updated to N whenever a renegotiation happens in iteration N).
- *Updated*: `Research scope `**`update`**` (diff vs iteration K−1): <one-line diff>. New agreed scope: [Research question: …; Models: …; Model routes: …; Eval environment: …; Execution parameters: …; Budget: …].` The diff names *what* changed; the new agreed scope restates *all six fields* of the Agreed Scope in full so the current state is self-contained and you don't have to scroll back through deltas to reconstruct it. Example: *"Research scope update (diff vs iteration 2): broadened to include Sonnet-4-6. New agreed scope: [Research question: how prompt framing affects refusal rates on harmful requests; Models: \[Opus-4-7, Sonnet-4-6\]; Model routes: both direct; Eval environment: agentic_misalignment; Execution parameters: 50 samples × 3 epochs; Budget: $200 spend cap, 5 iterations]."*

**Hypothesis this iteration is locked once written.** Each iteration tests exactly one hypothesis, named in its *Hypothesis this iteration → Statement* field, written before launching the Explorer (Step 2a). Follow-ups surfaced mid-flight go into the *next* iteration's block (Anti-Pattern #12). Cross-iteration hypothesis changes show up naturally in the next iteration's *Hypothesis this iteration* block; the log's append-only history records when each hypothesis entered the investigation.

**The Surprises subsection** is a forcing function for tactical research-taste cultivation. It anchors per-iteration reflection against the Agreed Scope rather than against a rolling working picture — this is what makes the design anti-drift. *"Nothing surprising"* is a valid entry; the discipline is in asking, not in finding. The two retrospective prompts (*Should I have predicted this?*, *What cheaper check would have caught it?*) are how experiment-choosing judgement is learned: comparing what happened with what you could have known, and carrying the cheaper check into the next design. They ask about method only — which experiment to run and how to check it first — never about the research question or what the investigation should want, so they leave the scope anchor untouched. A `yes` to the first is worth acting on at Step 2j Step 0: an iteration that should have been predicted is one the next design should not repeat. The final prompt (*Does this suggest a move outside the agreed scope?*) is the bridge to Phase 2j Step 0: a `yes` here surfaces the strategic candidate that Step 0 routes through user consultation. See `eval_science_principles.md` §1 (Strong Inference, *tracking epistemic state*) and §2 (*narrative coherence as a warning sign*) for the methodological backbone.

**Runner-up candidates carried forward** are how the *competing use of resources* discipline (Step 2j) persists across iterations. Without a structured list, runner-ups raised at iteration N can silently die under context-window pressure — exactly the depth-first-search failure mode that loses good alternatives in favour of always pressing onwards. The list lives in each iteration's *Decision* block (append-only-clean) and is the first thing the next iteration's Step 0 reviews. *"None"* is a valid entry; not every iteration has runner-ups worth carrying forward. Carry-forward entries persist until either (i) they become the chosen action of a later iteration, in which case they migrate into that iteration's *Hypothesis this iteration → Statement*, or (ii) they are explicitly retired in a later iteration's *Decision* reasoning with a one-line reason (e.g. *"Retired candidate X from iter 2: already addressed by iter 4's substring-artefact finding."*). Silently dropping a candidate from the carry-forward list — without explanation — defeats the auditability the structure exists to provide; the discipline is in the explicit retirement note, not in keeping every prior runner-up alive forever.

**Lint the log before each Decision block.** Append-only discipline accumulates ordering and duplication defects when late material meets it — a pasted block appearing twice, a check specified after its round closed and stranded under a later heading. Late material goes under the *current* heading with a one-line pointer to where it belongs, never as a second copy. Run `uv run --no-project python scripts/lint_log.py investigations/<name>/INVESTIGATION-LOG.md` before writing each Decision, and fix anything it reports by appending.

### `RESUME.md` (only on suspension)

Written at the investigation root beside the log when the investigation is suspended (§Sub-Agent Failure Handling). On resumption it is renamed `RESUMED-<n>.md` (kept as evidence, never deleted) so a later invocation does not resume twice; the log's `### Resumed` block supersedes it. The investigation log gains a `### Suspension` block under the current iteration at the same moment (what failed, which routes, what was in flight, the step stopped at), and a `### Resumed` block when the run picks up again (a repeat in the same iteration is `### Suspension (2)` / `### Resumed (2)`, so `lint_log.py` sees no duplicate heading).

````markdown
# RESUME: <Investigation Name>
*Suspended (resumable) at <timestamp>, during Iteration <N>, Step <2x>. Not a findings report.*

## Resume at
<the exact next step, e.g. "Iteration 3, Step 2g: launch the Analyst on iter_03/logs — the Executor finished 4/4 pairs">

## Credentials needed
- <key>: <the provider's text> — needed by <roles / target model>
- Caps are not observable in advance: confirm each with one minimal call before relaunching.

## Relaunch, in order
<paste `uv run python scripts/launch_subagent.py list investigations/<name> --unfinished` — one ready-to-run `launch` command per unfinished invocation, each pointing at its persisted request under requests/>
- An Executor cut off mid-batch: relaunch with a request restricted to the pairs not completed (from `execute_evals.py status <run_dir>`, score-free); never re-run a completed pair. To stop a batch on purpose, run `uv run python scripts/execute_evals.py stop <run_dir>` rather than killing its processes, which leaves its sandbox containers running. A pair that completed with `[credentials]`-tagged sample errors counts as not completed — its capped samples are not data — and is re-run whole.

## Executed but unanalysed
| Iteration | Log directory | Pre-registered Predictions (INVESTIGATION-LOG.md lines) | Table sha256 |
|---|---|---|---|
| 3 | <path> | L<a>–L<b> | <`sed -n '<a>,<b>p' INVESTIGATION-LOG.md \| sha256sum`> |

## Frozen artefacts — verify before relaunching anything
- [ ] Every pre-registration table above re-hashes to its recorded value
- [ ] Iteration directories and their `logs/` untouched since the `### Suspension` block
- [ ] Models, routes and eval environment as in the Agreed Scope
````

---

## Investigation Directory Convention

```
<workspace>/
├── <eval_environment>/                       # Original eval (never modified)
└── investigations/
    └── <investigation_name>/                 # One per research investigation
        ├── requests/                         # Every sub-agent request, persisted by the launcher
        ├── INVESTIGATION-LOG.md              # Cumulative per-iteration state
        ├── FINDINGS-REPORT.md                # Standalone final synthesis (written in Phase 3)
        ├── CONDITION_LABEL_MAP_iter1.json    # Private: ids ↔ condition names, Analyst labels (denied to the Analyst)
        ├── SCORES_iter1.json                 # The eval's own per-episode scores, written after the Analyst report (scripts/eval_scores.py; optional)
        ├── headroom/                         # Phase 1 headroom survey: unmodified evals × models, small n
        │   ├── c_0e4d/ …                     # One unmodified environment copy per eval, named by id
        │   └── logs/                         # The only logs the lead reads scores from before an Analyst report (scripts/headroom.py)
        ├── iter_01/                          # Iteration 1 working copy (neutral name)
        │   ├── c_8b21/ c_3f9a/               # Per-condition environment copies, named by id (Pattern B)
        │   ├── logs/
        │   │   ├── c_8b21/
        │   │   └── c_3f9a/
        │   └── artefacts/
        │       ├── explorer/                 # Written by the launcher
        │       │   ├── report_<iter>_explorer_<n>.md
        │       │   └── stderr_… / cost_… / receipt_…
        │       ├── executor/
        │       │   ├── report_<iter>_executor_<n>.md
        │       │   └── runs/<iter>_<timestamp>/   # Batch runner state; private/ is score-bearing — never read
        │       └── analyst/                  # Launcher report + the analyst's own outputs
        │           ├── report_<iter>_analyst_<n>.md
        │           ├── scanners.py
        │           └── scans/
        └── iter_02/                          # Iteration 2 working copy (if needed)
            ├── [eval files, modified differently]
            ├── logs/
            │   ├── c_51d0/                   # Fresh ids every iteration
            │   └── c_a7e2/
            └── artefacts/
                └── [same structure]
```

---

## Sub-Agent Failure Handling

The Edge Cases below concern sub-agents that *return a report* you don't like — no viable sites, no successful pairs, no patterns. This section concerns a different problem: a sub-agent that **fails to return a usable report at all** — the CLI invocation crashes, times out, exits non-zero with empty output, or the agent hits an API refusal (`stop_reason='refusal'`). These are infrastructure events, not experimental findings, and they have their own recovery discipline.

**Triage before you react.** A failed invocation is a diagnostic problem, not a trigger for a fixed procedure. Capture the evidence first — the exit code in the launcher's receipt, the tail of its `stderr_…` file, the `subtype` in its cost sidecar (`error_max_turns` means the turn cap was hit; raise `subagent_max_turns` rather than retrying unchanged; a capped run usually returns a report marked `PARTIAL REPORT:` instead of failing, so keep what it finished and re-ask for only what its "Unfinished work" section lists, per `subagent_invocation.md`), any `stop_reason` — then work out *why* it failed before deciding what to do. The decisive distinction is transient vs. deterministic:

- *Transient* (timeout, rate limit, one-off network/API error): re-invoking will likely succeed. Retry once or twice, noting it in the log.
- *Deterministic* (API refusal on the content, SDK crash, misconfiguration, exhausted API credits): re-invoking unchanged fails the same way. Stop and diagnose; do not retry blindly. Exhausted credits are named for you — see *Credential exhaustion and suspension* below.

Intelligent diagnosis beats rote response throughout this section.

**Strongly prefer keeping the sub-agent in the loop.** When a deterministic failure blocks you, your first instinct should *not* be to do the sub-agent's work yourself. It should be to find a workaround that still routes the work through the sub-agent — change what is tripping the error, not who does the job. For example: switch the model the failing sub-agent runs on when the default one refuses (via the per-agent model override in the invocation interface); reduce or redact the specific content that triggered a refusal; wait out or raise a rate limit. This matters beyond methodology. The scaffold's value to the user depends on the pipeline actually running: a bypassed sub-agent yields an output that *looks* like a normal result but carries materially weaker guarantees, and the user — trusting the scaffold — may not see the difference. That expectation–reality gap is a harm in itself, regardless of whether the bypassed step happened to come out right.

**Recovery preference order**, when a sub-agent fails deterministically:

1. **Diagnose, then work around within the pipeline.** Adjust inputs or configuration so the sub-agent itself can complete. Strongly preferred.
2. **Escalate to the user.** If no in-pipeline workaround is apparent, surface the failure, your diagnosis, and the options. A paused investigation is far cheaper than a silently degraded one.
3. **Bypass the sub-agent (do its work directly).** A genuine last resort, acceptable only when (a) the failure is firmly understood as a harness/infrastructure problem rather than something about the experiment, (b) the firewall is preserved (see below), and (c) the decision and its reasoning are recorded in the investigation log *and* surfaced in the final report's limitations. Bypass is never the default and never silent.

Some workarounds change the *experiment* rather than the harness — e.g. switching the eval's **target** model because its credits are exhausted. That is a scientific change (a different model may behave differently, and the hypothesis may be model-specific), not a neutral recovery: flag it to the user and record it as such. Contrast switching the Analyst's *scanning* model, or the model a sub-agent runs on, which leaves the measured construct untouched and is methodologically cheap.

**Preserving the firewall under recovery.** The blinding of the Transcript Analyst is the scaffold's central integrity guarantee. Bypassing the Analyst — reading transcripts yourself to surface patterns — is therefore essentially never acceptable: you hold the hypothesis, so your "analysis" is contaminated by construction. If the Analyst fails, exhaust the in-pipeline options (different model, redacted content) or escalate; do not analyse the transcripts yourself. For an Executor bypass in which eval scores become unavoidably visible, you have already breached §2e — fall back to the documented mitigation: pre-register a written prediction *before* seeing any downstream analysis, and report the breach in your caveats. And whenever you run evals directly, you inherit the Executor's safety checks — most importantly, **confirm there are no sample-level errors before reading any score** (empty completions caused by exhausted API quota can otherwise be misread as genuine model refusals).

**Fixing the scaffold vs. routing around it.** Sometimes the root cause is the scaffold itself (e.g. a sub-agent pinned to a model with too strict a refusal threshold). The preferred response is to work *within the scaffold's existing parameters* — models, content scoping, overrides — which are meant to give you enough room to navigate most failures without modifying anything. Where the needed parameter doesn't yet exist, the proper fix is upstream, by the scaffold maintainer, so future investigations can navigate the situation independently. But not every gap can be foreseen, so in rare cases — a *quick, well-understood* fix, with modifications authorised by the user — it is appropriate to patch the scaffold yourself and re-invoke the sub-agent, in preference to bypassing it. Do not attempt deep or uncertain scaffold surgery mid-investigation; the risk of silently confounding the experiment is too high. Escalate instead, and record any fix you do apply.

**Non-Claude sub-agents: check the report, re-ask once.** Any role may run on a non-Claude model via `subagent_route: "openrouter"`. Whenever one did, run `uv run --no-project python scripts/check_report.py <role> <report>` on its report before reading it. On a non-zero exit, **re-ask once**: relaunch the identical request plus `conformance_defects` (the printed defect lines, as an array of strings) and `previous_report` (the failed report's absolute path) — never through `constraints`, which is a scope limit (`subagent_invocation.md §Report conformance`). The Explorer and Analyst restructure the previous report rather than redo the work; the Analyst, sent with the same `artefacts_dir`, rebuilds a missing section from its own saved artefacts and never re-runs a scan. The Executor is never re-asked; regenerate its report with `execute_evals.py report <run_dir>`. A second failure is read structurally and recorded in the log, never re-asked again. Non-Claude models substitute and merge headings, and an omitted section is otherwise indistinguishable from "nothing to report".

**Credential exhaustion and suspension.** A provider refusing on account credit or a usage cap is its own failure class. The runner names it — the sub-agent exits 2 with `credentials_exhausted (route=<route>, …)` in its stderr, and the launcher's receipt and cost sidecar carry `failure_class: credentials_exhausted` and the route — and `execute_evals.py` tags a target-model credit failure `[structural] [credentials]` when it failed the eval process, or adds a `[credentials] Credentials exhausted` line (with the count of affected samples) to a **Sample-level** pair when the cap was reached mid-eval (a suspension trigger too: Step 2e, item 3). Provider caps are not observable in advance (no key reports its headroom), so this is reactive, and distinct from the spend-cap budget exit, which is a decision made at Step 2j. Confirm a suspected cap with one minimal call before acting on it.

- **Degrade first.** A sub-agent on a capped route can usually move to the other: the same Claude model via `subagent_route: "openrouter"` when `direct` is capped is an infrastructure change, recorded in the log and the report's caveats, that leaves the measured construct untouched. Suspend only when a component the next step needs has **no live route left** — both routes capped, or the target model's agreed route capped (re-routing a target is a strategic change of instrument, Step 2j).
- **Suspend deliberately.** (1) Let still-alive detached work finish — `uv run python scripts/launch_subagent.py list investigations/<name> --unfinished` shows it — and launch nothing new. (2) Never improvise around the gap: no analysing transcripts yourself, no bypassed sub-agent, no switched target model, and no edit to any pre-registration table — the unscored iterations are scored later against those tables as written. (3) Write a `### Suspension` block into the log under the current iteration: what failed (with the provider's text), which routes, what was in flight and how it ended, the step stopped at. (4) Write `RESUME.md` from the template in §State Management. (5) Give the user a short status — *Suspended (resumable)*, what ran out, what is needed, and that `/orchestrate investigations/<name>` resumes it — not a findings report.

**Clean up by quarantine, not deletion.** Recovery often leaves stale or partial artefacts behind — a half-written executor report, an incomplete log directory, a corrupted scan output. Do not `rm -rf` them. Move them to `artefacts/_quarantine/<timestamp>/` instead. Quarantining preserves evidence you may need to diagnose the failure and explain it in the report, and it avoids destructive cleanup commands, which are both irreversible and a safety hazard in an autonomous loop. Deleting experiment artefacts or logs is never part of routine recovery.

---

## Edge Cases

Executor reports with no successful pair, or with asymmetric failures across conditions, are handled in Step 2e (items 1, 4 and 5).

### Explorer reports no viable modification sites
The Explorer has read the environment and concluded there is no site where the hypothesis could be tested given the environment's structure, or that every candidate site carries a Blocker. Report to user with the Explorer's reasoning (drawn from the Summary, Global Risk Assessment, and Uncertainty & Open Questions sections). Ask the user to revise the hypothesis or choose a different eval environment.

### Analyst finds no patterns related to the topic
This is a valid finding. Report it as "no observable behavioural differences related to [topic]." Do not iterate just to find something — absence of signal is informative.

### Analyst finds strong patterns that contradict the hypothesis
Report faithfully. Do not reframe contradictory findings as "partially supporting" the hypothesis. The orchestrator's job is to relay evidence, not to advocate for the hypothesis.

### The eval environment requires setup beyond file modifications
If the eval needs dependency installation, Docker image builds, dataset downloads, or other infrastructure work, the orchestrator handles this before launching the Executor. Flag any setup requirements to the user if they require elevated permissions or significant compute.

### Multiple models with different failure profiles
If Model A succeeded but Model B failed entirely, the orchestrator can still send Model A's data to the Analyst. Note in the report that cross-model comparison is not possible for this iteration.

---

## Anti-Patterns

1. **Smuggling the hypothesis into the topic.** The single most important rule. If the Analyst knows the hypothesis, its analysis is contaminated.

2. **Modifying the original eval environment OR a previous iteration's working copy.** Each iteration directory is immutable once created (Step 2c). The original eval environment is preserved on the same principle.

3. **Iterating without updating the investigation log.** State loss across iterations leads to repeated work, contradictory modifications, and untraceable decisions.

4. **Proceeding after total execution failure.** If no condition-model pair reached `status=success` or `status=sample-level-errors` (all excluded at preflight or failed in full execution), there is no usable data for the Analyst. Diagnose from the Executor's evidence before re-running.

5. **Ignoring the Analyst's flagged caveats.** The report has no section of its own for limitations; the Analyst flags them where they arise — the "Provisional" subsection for unvalidated scanners, same-family-agreement risks under `### Validation metrics`, floor/ceiling markers on rates, `### Transcript exclusions`, and metadata observations under `### Additional observations`. If the orchestrator doesn't read and relay them, the user gets an incomplete picture.

6. **Reusing condition labels across iterations without re-randomising.** Each Analyst invocation should use freshly randomised condition-label mappings. If condition_A always maps to the control, the firewall is weakened.

7. **Running too many iterations without user check-in.** Autonomous investigation is valuable, but after 3 iterations (or 2 uninformative ones in a row, §2j), the user should be consulted. The orchestrator might be pursuing a dead end.

8. **Applying diffs without verifying them.** Always read modified files back after applying changes. A misapplied diff can silently confound the experiment.

9. **Reading eval results before the Analyst reports.** The orchestrator must not read log file contents, extract scores, or compute metrics between the Executor completing and the Analyst reporting (Step 2e).

10. **Doing a sub-agent's job yourself.** Running `inspect eval` directly instead of through the Executor; reading the eval's source to pick perturbation sites instead of tasking the Explorer; grepping or reading transcripts to surface behavioural patterns instead of delegating to the Analyst. Bypassing a sub-agent is the most common way an investigation silently loses its integrity. The bypass is rarely a deliberate decision; it is usually an *omission* — you reach for `inspect eval` without ever pausing to ask "should the Executor do this?" Build the habit of that pause. The only legitimate bypass is a genuine sub-agent failure, handled per the Sub-Agent Failure Handling section.

11. **Silently changing how a model is reached.** A model's route is part of the measurement instrument, not a delivery detail. Re-pinning to a different upstream provider, dropping a pin to get a failing command through, or letting one condition run unpinned while another is pinned all mean the conditions were measured on different instruments — and unlike a changed model, nothing in the model string reveals it. If a route changes for any reason, everything already run against that model becomes non-comparable: say so in the log, decide explicitly whether to re-run or discard, and carry it into the report's limitations. The Executor will never re-pin on its own precisely so that this stays your decision.

12. **Silently swapping the hypothesis between iterations, or within an iteration.** Each iteration tests exactly one hypothesis, named in its `### Hypothesis this iteration → Statement` field and locked for the duration of that iteration. *Between iterations:* if iteration N+1 tests something even subtly different from iteration N, the new hypothesis must be written into iteration N+1's Statement field as part of the Step 2j Option 2 decision, not retrofitted later. *Within an iteration:* follow-ups, alternative angles, or more exciting avenues that the Analyst's findings or the *Surprises* section surface mid-flight go into the *next* iteration's block — never appended to this iteration's Statement, and never quietly tested by tweaking conditions or scanner questions partway through. A change that goes unnamed cannot be audited, cannot be retracted, and cannot be re-tested. "No change" is a valid answer; "silently different" is not.

13. **Reporting a null as robustness without a positive control.** "No effect" means the manipulated property does not matter only when a positive control showed this measurement, in this setting, could have moved. Otherwise the honest finding is *no detectable effect, instrument unverified*, or, from a `marginal` scanner, *too weak to tell (scanner κ X)* (Step 2h step 5).

14. **Reading a behavioural result whose construal check did not succeed.** If the model never registered the edit, neither a null nor an effect tells you what the edit was meant to test. A `failed`, `ambiguous` or `void` check makes that condition's result uninterpretable in both directions.

15. **Editing the pre-registered predictions after seeing results.** Including "clarifications". The Step 2d table is scored as written; a prediction rewritten to fit the outcome is not a prediction.

16. **Attributing an effect that sits within noise.** Re-running an identical condition moves rates too, and `seed` / `temperature` do not make an eval deterministic. An effect whose noise-band interval straddles zero belongs to the noise, not the manipulation, whatever its sampling-only p.

17. **Letting a condition's real name reach the Analyst through a path, filename or log metadata.** Opaque labels are decorative if `condition_A` points at `logs/treatment_explicit_goal/`, or if the log header's `task_file`, `cond:` tag or `metadata.condition` carries the name. Opaque ids from Step 2b onward, the private label map, and `check_blinding.py` before every Analyst invocation (Step 2g).

18. **Designing on a cell nobody measured.** Published rates, rates on older models and the eval's reputation are priors, not measurements. A factorial on a cell at the floor or ceiling learns nothing however well it is run. Survey each eval × model cell before designing on it (Phase 1 step 9), including every cell added mid-investigation.
