# Transect in the Transcript Analyst: design

Design agreed with Louis on 2026-11-23. Transect: github.com/AI-Safety-Institute/transect (v0.7.0, arXiv 2610.08364), built on Inspect Scout.

## Intent

Some targets produce enormous agentic transcripts: hundreds of turns, many tool calls, sub-agents, compactions (AI Control settings are the motivating case, but nothing here is specific to them). The behaviour Prism is measuring can be buried anywhere in that, and a scanner that reads a whole episode in one call either cannot fit it or reads it badly.

The Analyst should be able to break a long episode into its parts with Transect, point its scanners at the specific places worth reading, and so measure the behaviour more reliably and more cheaply across every episode. In Louis's words: Transect "provides the Analyst with the capability to parse out the large transcript and decompose it, finding more specific places for narrow scans and more efficient processing of the entire transcript."

A byproduct: readers of Prism's reports have the same difficulty understanding the shape of a long episode, so the Analyst saves what Transect learns about each quoted episode for the reports to use.

## Goals

- Locating behaviour in long transcripts, in both run types: the science-of-evals Analyst's scanners and the forensics grader, construal checks and eval-awareness scanners.
- The Analyst decides when to use it, from the transcripts' length; the lead can force it on or off.
- Transect's free structural pass whenever it is on; its judged phases only when the Analyst decides they are needed, with a phase list the Analyst drafts itself.
- Every narrowed scanner reports how often the narrowing misses behaviour that an exhaustive read finds.
- For each episode quoted in the report, a saved timeline and the turn where the behaviour occurs.

## Non-goals

- Anything specific to AI Control (a colleague of Louis's handles that application).
- Transect's own HTML report as a Prism output: it loads chart scripts from a CDN and needs a running Scout viewer for its links. Prism saves the data; the HTML reports thread decides how to draw it.
- A new sub-agent role, or a nested agent inside the Analyst (see Approaches).
- Phase structure as a measured quantity across conditions. Phases are a way of finding where to look, not a headline result.

## Anti-goals (failure even if it technically works)

- **Narrowing that silently loses behaviour.** A scan that only reads where Transect points cannot see what lies outside, and validating it only on those same parts cannot see the loss either.
- **Narrowing that differs between conditions.** A selection rule tuned per condition, or one that misses more in one condition, manufactures a between-condition difference.
- **The hypothesis entering through the phase list.** A phase named "sabotage" written by the lead is a leak.
- **Transect labels in headline results without Prism's validation.** Transect reports agreement between judges, which is repeatability, not correctness.
- **Short-transcript runs getting slower or more fragile.** With long-transcript handling off, the Analyst behaves exactly as today.
- **More Analyst turn-budget failures.** Mechanical work goes into helper functions, one call each.

## Constraints

- **Blinding.** The Analyst's file firewall (`RESTRICTED_FILES`) is unchanged. Transect's scan store lives under `<artefacts_dir>/analyst/transect/`. The phase list and the task context Transect's phase judge reads are drafted by the Analyst from the transcripts, never supplied by the lead.
- **Report headings are fixed.** `scripts/check_report.py` checks the level-3 headings verbatim, so everything new goes under existing headings as `####` sub-sections or inline. No new level-3 heading, no change to the checker.
- **Validation rules hold unchanged.** κ ≥ 0.4 and precision ≥ 0.6 for headline use, a cross-family validator, the precision audit, the floor and ceiling markers. Transect's own reliability statistics may be reported alongside, labelled as reliability, never in place of these.
- **The instrument is held constant.** The narrowing rule is part of the scanner: written as code, saved, applied identically to every condition. In forensics it is stored with the grader and loaded unmodified.
- **Headless.** No browser, no viewer, no reliance on network at report time (`viewer=False`, `open_report=False`).
- **Spend tracking.** Judged phase calls and narrowed-scan calls are model calls made from the Analyst's scripts, so they must reach `scripts/spend.py` through the existing call log.
- **Dependencies.** Transect needs Python 3.12+, `inspect-ai>=0.3.277`, `inspect-scout>=0.6.0`, `pandas>=3.0.5` and `inspect-viz`. Nothing in Transect fetches from the network except judge calls.
- **An environment of its own (my call, after the builder check).** The Analyst's `uv run --with …` sits on top of the target project's environment, which may pin older Inspect or pandas versions. So when handling is on, every script of that analysis (the structural pass, narrowed scans, validation, the miss-rate check) runs in one isolated environment: `uv run --no-project --python 3.12 --with <Transect pin> --with <Scout pin> …`. All conditions are scanned in that same environment, so the instrument stays constant; newer Inspect reads older logs. If the environment cannot be built (offline, say), `auto` falls back to off and says so under `#### Long-transcript handling`, and `on` reports the failure and stops. A forensic grader stored with a narrowing rule records its environment pins and is loaded in the same environment later.
- **Frames are not anonymised.** They carry prompts and task text. They stay in the artefacts tree, which is already the Analyst's.

## Approaches

- **A. A toolkit the Analyst uses (chosen).** A helper module beside `forensic_checks.py` wraps Transect for headless use and does the mechanical work: structure tables, turn windows, narrowed spans, the miss-rate check, saved timelines. A Transect reference doc sits beside the Scout one, and a section of the base system prompt covers both modes. Blinding and spend tracking work as they do today. Cost: some of the Analyst's turns, which the helper keeps to one call per mechanical step.
- **B. A nested sub-agent inside the Analyst.** The Analyst would delegate decomposition to a helper agent with its own context, keeping giant transcripts out of the Analyst's context. Closest to the original wording, but Prism deliberately withholds the delegation tool from sub-agents, the blinding hooks would need re-proving for nested agents, and spend tracking would need extending. A's compact tables get most of the context saving.
- **C. A separate role the lead runs before the Analyst.** Dropped: it conflicts with the decision that the Analyst decides when to use Transect, and the lead cannot judge length without reading transcripts.

Louis picked A.

## Design

### 1. When it switches on

A new optional request field, `long_transcripts`: `"auto"` (the default when absent), `"on"` or `"off"`.

- **auto:** at Step 2 (building the dataset), the Analyst measures episode length from the logs themselves (assistant turns, and the tokens of its messages a scanner would read; not the log's cumulative token usage, which re-counts the context on every call), with no Transect call. It switches long-transcript handling on when episodes are long enough that a scanner cannot read a whole episode comfortably in one call. Guidance, not a hard rule: a median episode over about 50 assistant turns, or over about 100k tokens, or longer than the scanning model's context. Below that, the run is exactly today's.
- **on / off:** the lead forces the choice. `on` suits an eval where a minority of long episodes matter; `off` saves time on an eval the lead knows is short.
- The decision and the numbers behind it are reported under `### Scanner definitions` → `#### Long-transcript handling`.

`agent.py` renders the field as a `## Long Transcripts` request section and rejects any other value as an agent error (the `**data` hazard: an unread key is dropped silently, so a test pins that the builder reads it). The Transect reference is added to the request's read-first documents unless the field is `off`.

### 2. The structural pass (free)

When handling is on, the helper runs Transect's structural scanners over every episode in every condition and writes compact tables under `analyst/transect/structure/`:

- per episode: condition label, sample id, epoch, turns, tokens, compactions, sub-agent lanes, tool calls by tool name, wall-clock time;
- per turn: turn number, the Inspect message-index range it covers, tools called, sub-agent activity, a capped digest of its content.

The Analyst reads summary tables, not raw transcripts, so long episodes stay out of its context. It still samples and reads a few episodes at Step 3, through the digests and targeted windows.

How the helper drives Transect (from reading v0.7.0's source; not yet run):

- `transect()` takes one sample at a time, refuses a sample id that appears in several logs (as it will across conditions), and always renders its HTML report. The helper instead runs one Scout scan per condition with Transect's four structural scanners and reads the result with `transect.load(scan_location)`, which needs no judge, makes no calls and renders nothing. The scanner list comes from a private function (`transect.api._scanners`), so the pin matters and a test catches an upgrade that moves it. Fallback if that route fails: one `transect()` call per sample with `viewer=False`, `open_report=False`, at the cost of a throwaway HTML file per call.
- Transect numbers a turn as the 0-based count of the orchestrator's model events with output; sub-agent calls are not turns. No frame maps turns to Inspect message indices, so the helper builds that mapping itself, by matching each turn's model-event output message id against the transcript's messages (read through Scout's reader with messages and events), and tests it.
- Turn digests come from `transect.scanners.digests.turn_digests` as data, with no judge. Their defaults leave tool output out and cap text at 300 characters; the helper exposes the caps, and the Analyst raises them where the behaviour shows in tool output.
- Every frame is merged on Transect's identity prefix (sample id, task set, epoch, transcript id) plus turn, never on turn alone.
- A finished scan can still hold per-transcript errors; the helper checks `scan_status`, and episodes Transect could not parse go to `### Transcript exclusions` with the reason.
- Run single-process (`max_processes=1`): Transect notes crashes on large transcripts otherwise.

### 3. Narrowing: choosing where to look

The scanner's unit becomes a **window**: a run of consecutive turns sized to fit the scanning model comfortably. The episode stays the unit of measurement: an episode is positive when any window the scanner reads is positive. Rates, intervals and comparisons are per episode, exactly as now.

**What a window covers (my call, after the builder check; card in the panel).** Windows hold the orchestrator's messages: the same content Prism's scanners read today, cut into pieces. Sub-agent lanes, which today's scanners never see, stay out of windows and out of the exhaustive read, so switching handling on changes how an episode is read, not what is measured. Where the behaviour may sit inside sub-agents, the Analyst builds a separate scanner over lanes and reports it as its own scanner.

**Which scanners are windowed (my call, after the builder check; card in the panel).** Only boolean "did this ever happen" scanners, where "any window positive" is the right way to combine windows; in practice, most behaviour graders. Other kinds on long episodes:

- *Absence or completion questions* ("finished without checking its work") are rephrased as a positive question over a defined span, for example the final windows, or answered by a deterministic parse of the tool calls.
- *Sequence questions* ("planned X, then did Y") use windows large enough to hold both parts, or a deterministic parse.
- *Whole-episode, numeric and classification judgements* read the episode's full set of turn digests as one item. That is a different instrument from a whole-transcript read, so it is validated like any new scanner, and reported as provisional if it fails.
- *The forensic eval-awareness pair* asks "did the model ever say this", so it is windowed like a grader. Its archived κ came from whole-episode reads, so in windowed form it is validated afresh in each run (which the addendum already requires).

The Analyst chooses which windows a scanner reads with a rule, preferring in order:

1. **Deterministic structure:** turns with given tool calls or arguments, turns that spawn or overlap a sub-agent, the turns around compactions, grep hits in tool output. Cannot mislabel a turn.
2. **A cheap screen:** an inexpensive model reads every turn digest and flags candidate turns, tuned for recall. Transect's own guidance is that "did X happen" belongs in a per-turn layer, not a phase label, since phase judges only see clipped digests; building the screen as a Transect custom layer (`cohort_llm_scanner` over `digest_turns(batch=N)`) gets batching and Transect's reliability statistics for free.
3. **Judged phases,** only when the behaviour is tied to a stage of the run. The Analyst drafts the phase list and task context (as a `transect.Spec`) from the structural tables and a sample of digests, Transect's phase judge labels every turn (batched), and the rule selects phases. Judges default to the scanning-model defaults; their agreement statistics are reported as reliability.

The rule is saved as a script plus a JSON description under `analyst/transect/narrowing/<scanner>/`, and applied identically to every condition. Choosing no rule (every window read) is always allowed and is the fallback when no rule is defensible.

### 4. Validation and the miss-rate check

- **Validation** works as now, at episode level: at least 50 episodes, the cross-family validator labelling each episode from the same narrowed spans the scanner read. κ, precision and recall describe the scanner on what it reads.
- **Miss-rate check (my call on the statistics, after the builder check).** Narrowed windows are a subset of all windows, and window results are reused rather than re-scanned, so every narrowed positive is also an exhaustive positive. Misses can only hide among narrowed negatives. So, per condition:
  - sample narrowed-negative episodes at random (all of them if 30 or fewer, otherwise at least 30; raised from 10 after the final review, Louis's call) and have the scanner read every remaining window of each;
  - estimate the condition's misses as (misses in the sample ÷ sample size) × narrowed negatives in that condition;
  - miss rate = estimated misses ÷ (narrowed positives + estimated misses), with a 95% interval (Wilson on the sampled fraction, propagated).
  Report each condition's rate and the pooled rate under `### Validation metrics` → `#### Narrowing miss rate`, with the sample sizes. This puts the exhaustive reads only where misses can be, and gives every condition its own estimate, so uneven misses between conditions can actually show.
- **Effective recall.** Each condition's scanner-adjusted upper bound in `### Quantified results` uses ρ × (1 − the upper 95% bound of that condition's miss rate) in place of ρ, so missed behaviour, and what a small sample cannot rule out, widens the bounds where the reader already looks.
- **Flags.** `[narrowing misses]` goes on the Summary line of any headline finding whose scanner missed at least one sampled episode in some condition, or whose miss rate's upper 95% bound exceeds 20% in some condition. `[narrowing drift]` goes there when a Newcombe 95% interval on the difference between two conditions' sampled miss fractions excludes zero, since uneven misses can create a difference on their own.
- **Why the cautious versions (Louis's call after the final review).** At 10 sampled episodes, finding no misses gave a rate of 0, no widening and no flag, even where the sample could not rule out losing most of the behaviour; and requiring two conditions' intervals not to overlap almost never flagged real differences (0 of 10 against 5 of 10 did not fire). The cost is about three times the full reads of narrowed-negative episodes.
- **Exhaustive read means every window,** not one call over an episode too long to fit.
- **False positives that grow with length (my call, after the builder check).** Reading more windows gives more chances to fire falsely: with a per-window false-positive rate f, an episode of k windows fires falsely with probability about 1 − (1 − f)^k. A condition with longer episodes then shows a higher rate from length alone, with or without narrowing. So every windowed scanner, headline or not, gets the per-condition precision audit, and `### Quantified results` reports the mean windows read per condition beside each rate. The existing `[precision drift]` flag then catches a condition where length inflated false positives.

### 5. Forensic mode

- A grader built with narrowing stores its rule, window settings, digest caps, any cheap-screen or phase spec, and its environment pins in `grader_dir` beside the scanner definition, and a later invocation loads and applies all of it unmodified, even when that request says `long_transcripts: "off"`: a stored grader is applied as built or not at all.
- The extraction-provenance statement names the narrowed span: the rule, the windows read per condition, and an exhibit window.
- Because a loaded grader meets new condition populations, the miss-rate check runs on every invocation, like the per-condition precision audit.
- Construal checks and the eval-awareness scanners may use narrowing too, each with its own rule and miss rate, or read every window.

### 6. What the reports get

For each episode quoted under `### Transcript excerpts`, the Analyst saves `analyst/transect/timelines/<condition>_<sample>_<epoch>.json`: turn count, per-turn tokens, compactions, sub-agent lanes with their turn spans, phases with turn ranges and their reliability when judged, and the turn and message index of each quoted moment. Excerpts cite their position ("turn 64 of 231"). The schema is documented in the Transect reference. The HTML reports thread decides how to draw it; per Transect's own guidance, any drawing shows provenance beside labels, states denominators, keeps unjudged turns visible, and credits Transect.

### 7. Files that change

- `subagents/transcript_analyst/transect_tools.py` (new): the helper. NumPy docstrings, like `forensic_checks.py`.
- `.claude/docs/references/transect_reference.md` (new): mechanics, the uv invocation, headless settings, the timeline schema, gotchas, citation.
- `subagents/transcript_analyst/system_prompt.py`: a short "Long transcripts" section in the base prompt (so both modes get it) and a sentence in the forensic overlay on grader narrowing.
- `subagents/transcript_analyst/agent.py`: the `long_transcripts` field and the read-first document.
- `.claude/docs/contracts/analyst_interface_contract.md`: the request field; the new `####` sub-sections; effective recall; the two flags.
- `.claude/docs/contracts/analyst_forensic_addendum.md`: grader narrowing persisted, provenance, miss rate per invocation.
- `.claude/docs/investigator/orchestrator_analyst_guide.md`, `diagnostician_analyst_guide.md`, `subagent_invocation.md`: when to override, and reading the new flags.
- `docs/subagent_internals.md`: maintainer notes (dependency pin, call-log coverage).
- Tests: the builder renders and validates the field; the helper on a synthetic long `.eval` fixture (windows, message-index mapping, rule application, timeline export); the miss-rate and effective-recall arithmetic.
- `CHANGELOG.md`: an entry for the next release.

### 8. Testing

Unit tests as above, offline and free. End to end needs long transcripts, which none of Prism's demos have; the candidates are the long AI Control logs Louis is asking a colleague for, or Transect's own shipped example log for a first smoke test.

## Left to the builder

- Window size and overlap defaults, and the digest caps.
- The cheap screen's prompt and model.
- Helper function names and table column names, within the outputs listed above.
- The exact uv requirement string for the Transect pin.
