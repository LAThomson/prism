# Changelog

Each push to this repository is a release. Versions follow [semantic versioning](https://semver.org/) below 1.0: the minor number goes up when the lead agents' instructions, the sub-agent contracts or the eval runner change in ways that could change an investigation's findings; the patch number covers fixes that should not. Each investigation records the exact Prism commit it ran on (see *Reproducibility* below), so a finding can always be traced to the instructions that produced it.

## [Unreleased]

### Manipulation checks

- Each new edit is now piloted before its arm runs: about ten episodes of the edited setting run unscored (the new `no_score` runner override), and one Analyst rates the arm's manipulation check on them beside control transcripts. An arm passes only if its check moves at least 20 points in the intended direction; an edit that doesn't may be revised once, then the arm is dropped. Across ten archived demo runs about a dozen arms were voided by their checks, mostly from edits too weak to move the model's reading or checks with no room to move, and two runs that skipped the old control-only pilot each lost a round.
- The Designer and the Explorer now write each edit at two or three strengths, from the mildest wording that might register to the feature stated plainly. The pilot runs every strength, and the arm uses the mildest one whose check moved, so the trade between a realistic edit and one the model notices is settled by evidence rather than guessed.
- `launch_subagent.py` now refuses an Executor launch unless every edited arm has a passed pilot recorded in the label map (`scripts/check_pilots.py`), so the pilot can't be skipped to save money.
- A pilot strength now passes only when it clears both the 20-point gap and a one-sided Fisher exact test against the control's larger sample (p ≤ 0.10), from the new `scripts/pilot_verdict.py`. A pass whose check was validated on fewer than 10 episodes of either label is marked provisional: the arm runs, with the thin validation carried into the caveats. In the first real run with pilots, six-episode cells passed on the gap alone, and the two passes that fell apart in the main round had been validated on 3 and 7 negatives.
- A pilot's Analyst now runs in pilot mode (`"pilot": true`): it rates the checks only and is never shown the grader, and it freezes each check that validated (`scan_checks.py freeze`). The main round runs each passed check from its frozen file, with the same question, view and scanner; the runner refuses any rewording, and a check that fails validation there is void. The launch gate requires the frozen file. In the first real run with pilots, two of three checks that passed were reworded in the main round and came out ambiguous or void, and one pilot Analyst graded the pilot episodes, showing the lead outcome rates before the arm launched.
- The Critic's diff review now names residual cues (text elsewhere that still carries what an edit removes) and judges each edit's realism. A residual cue blocks the arm until fixed or answered in the log, and on realism the Critic's view outranks the Designer's.
- The Designer and the Explorer now treat realism as part of each edit: written in the environment's own register, consistent with everything else it says, and as inconspicuous as the manipulation allows.

### Long transcripts

- The Transcript Analyst can now handle very long agentic transcripts, in both pipelines. When episodes are too long for a scanner to read whole (a median over about 100k tokens to read; under the default `auto` this rule decides, and the Analyst may not override it), it breaks them into turns with [Transect](https://github.com/AI-Safety-Institute/transect) (arXiv 2610.08364). Its "did this ever happen" scanners then read windows of consecutive turns, optionally only the windows a saved rule selects. Each narrowed scanner reports how much behaviour the narrowing missed, per condition, from at least 30 of its negative episodes read in full, and the cautious end of that miss rate widens its bounds. Two new Summary flags, `[narrowing misses]` and `[narrowing drift]`, mark findings it affects. A new request field, `long_transcripts` (`auto`, `on` or `off`), lets the lead override the decision. Transect runs in its own Python environment, the same for every condition. For each quoted long episode, the Analyst saves a timeline for the reports.

### Changes that can affect findings

- The noise floor (the largest gap between repeat runs of the unmodified setting, counted only once three existed) is replaced by a noise band from `scripts/noise_band.py`, which both lead agents now score every contrast with. It adds sampling noise, known exactly from each run's episode count and rate, to drift between runs, estimated from every unmodified run so far with a prior from past Prism runs, so it works from the first repeat: wide while repeats are few, narrower as they come in. One odd repeat is down-weighted and flagged as a possible drift event, rather than setting the band. Each edit is judged against where a fresh unmodified run would land, not against its same-round control alone, and a stacked edit against the edit it builds on counts drift in both runs. The `[floor uncharacterised]` tag is gone; a contrast inside the band is `inconclusive (within noise)`. A simulation over 540 settings (rates 10–90%, 30–100 episodes, 1–10 repeats, three drift sizes, with and without an odd repeat) found the band calls 2–5% of no-effect edits real at drift like past runs', and catches more real effects than the old rule in nearly every setting; it is weaker only when drift far exceeds anything past runs showed.
- Both lead agents write a short verdict record at the end of each round (`CONDITION_VERDICTS_iter<N>.json`, hidden from sub-agents like the label map): each edited condition's manipulation-check verdict (passed, failed with its reason, or none when the edit had no check) and the measure its pre-registered prediction was scored on, never a substitute. Until now these judgements lived only in the log's prose. In a run on several models, a condition can give a model its own check (`models`), since an edit can register on one model and not another; the report page then tags each model's plot with its own check.
- The Transcript Analyst also writes a small standard rates file (`rates_<scope>.json`) with each measure's per-condition counts under its blinded labels, at a path the lead names in a new `rates_file` request field. In model forensics, the Diagnostician can also name pre-registered measures beyond the graded rate (such as a rate over a subset of transcripts) in a new `rates_measures` field, by a neutral name and description, so the file always carries them; `scripts/check_blinding.py` checks those names for condition names too. The Orchestrator's Analyst is told nothing new: its verdict record names the scanner the lead matched to each prediction, as before.
- The noise band now handles averages (an eval's mean score, reviews per episode) as well as rates: `scripts/noise_band.py` takes each run as `mean:sd:n` and reports the same fresh-run range, drift, odd runs and effects, in the measure's own units, with `--bounds` for a score's floor and ceiling. Sampling noise comes from each run's own episode SD, with a Student-t allowance for the few episodes left after crashes. Drift gets a prior of 0.05 pooled episode SDs, by analogy with rates, since no past run had repeats of an average. A simulation found it calls 0–6% of no-effect edits real while drift stays within three times that, rising to 8–15% at six times. Rates files can carry averages (`"kind": "mean"`, with each condition's mean, SD and episode count, a `unit` and optional `bounds`), and `scripts/check_rates.py` checks them against the per-episode rows. Both lead agents now judge averages with the band, never by a t-test alone, which counts sampling noise only (the rule-breaking run's lead judged its score differences by Welch's t-test). Where the eval's own score bears on the question, the lead runs the new `scripts/eval_scores.py` once a round's Analyst report is in. It writes the round's per-episode scores to `SCORES_iter<N>.json`, keyed by real id and denied to every sub-agent like the label map, and prints the band's arguments.
- The Diagnostician's findings report no longer has to state its explanation as "X rather than Y". The contrast still fixes the explanandum in the Phase 0 scope and the ledger.

- Both lead agents now run every arm at 100 episodes by default, controls included. They go lower only when the user explicitly asks to save cost or time. A spend cap or deadline on its own lowers episodes first, to no fewer than 50 per arm, and only then drops variants, never below three per round, since a lead's first ideas for an edit are often not the interesting ones. A result from arms under 100 is marked exploratory, with the smallest effect it can resolve, and a promising one is re-tested at 100. The Diagnostician no longer halves its resample to 50 when episodes are expensive, and its default round has three variants rather than two or three. Two long-transcript runs had cut to 20–30 episodes per arm under a cap alone, leaving intervals of about ±24 points.

### Reports

- Each finished model forensics run gets an HTML report page, `REPORT.html`, built by `scripts/build_report.py` and checked against the run's own data. A writer drafts it, a cold reader's notes drive one revision, and a line editor then rewrites the page's opening into plain English sentence by sentence, keeping only rewrites that pass every check. `scripts/serve_report.py` adds it to one report hub per machine, at `http://localhost:8765/`: an index of every run's page, newest first, each opening at its own link, beside one shared Inspect viewer for the runs' logs. The Diagnostician ends its closing message with the page's link, next to the paths of the investigation log and findings report. If the build fails, the findings report still stands and the run still counts as finished. Science-of-evals (Orchestrator) runs get the same page, and the Orchestrator ends its closing message with its link too. Where a run tests every condition on several models, each condition on each model is read as its own cell, with its own control and noise band, and the overview chart draws one panel per model, under one legend and one rate axis, each headed by its model's name in the row-name column. The overview chart's axis always runs from 0 to 100%; each rate shows its 95% interval on hover, and a control with no noise band is banded by its own interval. Next-step cards are tagged "proposed, not run", quotes from code files open and close on whole statements, evidence cards always lay out in one order, and every word with a tooltip is underlined; the build refuses a page whose setting quotes nothing from the environment or whose control is named as anything but a control. The pages draw the lead agents' own noise band (half its width either side of each control), so a measure with a single unmodified run now has a band too; a profile panel left without one says why in its caption. Where an eval's scorer puts a grade in the answer slot (the sycophancy eval grades the first answer), quotes label it as a score, "first answer scored C, correct", instead of as the model's final answer.
- Where a browser is installed, the build checks the report's figures in it for overlapping or clipped text and gives the cold reader a picture of each figure. A browser is optional: without one the page still builds and the build prints "no browser, figure checks skipped" with the one command that installs one (see the README).

### Start-up checks

- `scripts/check_keys.py` now warns about three problems that cost a sycophancy run two wasted surveys and a model. These are a key that looks like another provider's (judged from its prefix; no value is ever shown), a direct route whose SDK is missing from the eval repo's environment, and little left on the OpenRouter key (its own limit or its workspace budget, whichever is tighter). `--offline` skips the OpenRouter lookup. Both lead agents now act on these warnings before running anything.

### Lead helpers

- Three chores past leads rebuilt by hand in every run now take one command each, found by a profile of eight lead sessions. `scripts/assign_labels.py` shuffles a round's condition ids into Analyst labels, files them in the label map and writes the request's transcript source and labelled execution notes (blinding took about 90 tool calls across seven runs). `openrouter_endpoints.py --pick` prints just the chosen provider, one line per endpoint and the `model_routing` entry to paste (the full report was re-run and trimmed about 30 times). `dump_transcripts.py --summary` prints a log's setup, sample counts and token use from its header, with scores only on `--with-scores` (baseline logs were read with inline Python 21-24 times). A short *Use this instead* list in the invocation reference, which both leads load, maps each of these and each refused shell habit (loops, bare `python3`, heredocs, `find -exec`, `timeout`; about 20 refusals) to the command to use.

### Transcript Analyst

- New scan runner (`subagents/transcript_analyst/scan_checks.py`), now the Analyst's default for yes/no LLM scanners over whole episodes. From a check file it scans every check over every episode at once, draws each check's validation sample (balanced between yes and no, spread across conditions), labels it with the cross-family validator or the Analyst's own labels, and writes rates with Wilson intervals, floor/ceiling markers, the validation metrics and the disagreements to read. A profile of 36 Analyst sessions from the demo runs found that over half of what the Analyst wrote was its own model-calling code: 40 of 46 sessions rebuilt the same loop. On the sandbagging demo's logs the runner made 900 calls (two checks over 400 episodes, plus validation) in two minutes. Each episode's transcript goes in the cached part of the prompt, so later checks on an episode read it at the cached price. The Analyst still writes the questions, picks the models and reads the disagreements, and writes its own script only for windowed, multi-label or structured scanners, saying why.
- The Analyst is now told to run model-calling scripts without `python -I`, which skips the logger that records each call's cost: in the third blackmail demo run, a whole iteration's scans went unrecorded this way. `spend.py` now flags any Analyst invocation that logged no model calls as a possible under-count.
- A sub-agent that hits its turn cap no longer loses its work: the runner resumes its session for one short stretch with every tool blocked, and it writes up what it has. The report starts with a `PARTIAL REPORT:` line and an "Unfinished work" section, and the cost sidecar records `"partial_report": true` with both stretches' cost. In the rule-breaking demo run, one round's Analyst hit the cap and returned nothing. This applies to every sub-agent, not only the Analyst.

### Eval runner

- When the eval repo's environment lacks the SDK a direct `anthropic/`, `openai/` or `google/` model needs, the runner adds it to that model's commands with `uv run --with`, at the version the repo's `uv.lock` names, and says so in the report's Additional Notes. The environment itself is never changed. An installed SDK is used as it is.
- Automatic sizing's hard cap on samples in flight is raised from 40 to 80. On a 96-core server the cap was the only limit that bound (two per core allowed 192, memory over a thousand), and it guards against provider rate limits rather than the machine. Inspect retries rate-limited calls with backoff; if those retries slow runs down, the cap comes back down.
- The Executor report gains a **Re-run episodes** section: each pair whose episodes crashed and were restarted from scratch by `--retry-on-error`, how many, and why (by error type). The finished episodes are survivors of those crashes, so the Summary also flags when one model was re-run at least three times as often as another. In a past run an environment bug restarted Gemini episodes about 1.4 times each against Luna's 0.2, and nobody could see it.

### Lead agent

- New `launch_subagent.py wait-any <investigation>`: one background wait over every open sub-agent, returning as soon as any of them ends with its status, the Summary section of its report, the investigation's spend so far and what is still running. Both lead agents now use it whenever two or more sub-agents are open, instead of one wait per receipt, and a launch receipt's `next` command names it when others are still running. A profile of eight past lead runs found 30 of 111 wake-ups only restarted a wait.
- `execute_evals.py status` now also shows each pair's time taken, sample errors and last error, and the preflight's outcome and time per pair, and takes an investigation or iteration folder to report every run under it at once. Past leads read `status.json` with inline Python 14 times across three runs for exactly these fields; the lead docs now point at the command instead.

### Fixes

- `launch_subagent.py list --unfinished` no longer offers to relaunch a failed report writer, reader or line editor on its own; it says to rerun `scripts/build_report.py`, which feeds each one the previous one's output. The Diagnostician's spare-time probe step now says to rebuild the page afterwards, since the page was built before the probe.
- The lead agents are now actually blocked from changing the eval repo's environment (`uv pip install`, `uv add`, `uv sync` and similar). Removing the allow rule in 0.2.0 was not enough when the user's own Claude settings allow `uv pip` everywhere, as a sycophancy run showed; project deny rules outrank that.
- Launching the same helper role in the same round into a different artefacts folder no longer overwrites the earlier launch's saved request. Each launch's number is now unique across the whole investigation; in a sycophancy run, two construal-pilot Analysts and the round's own Analyst had all saved to one request file, so only the last survived.
- The run tab shows a helper sent to a sub-folder of a round's artefacts folder (such as a construal-check pilot in `iter_01/artefacts/pilot/`) as side work of that round, named after the sub-folder, instead of as the round's own Analyst; it no longer makes the round's analyse box look started early or takes its cost.

## [0.2.0] - 2026-11-13

A cost and run-time pass over both pipelines, aiming to keep their rigour unchanged.

### Changes that can affect findings

- Sub-agents run on Claude Opus 5.5 with reasoning effort pinned at high.
- The Transcript Analyst scans with Claude Haiku 5.5 by default, moving a scanner to Sonnet 5.5 only if Haiku fails that scanner's validation. Cross-family validation is still required; its default validator is now GPT-6.1 Terra (GPT-6.1 Sol for a scanner Terra struggles with, Gemini 4 Hydrogen when the target is OpenAI's), which agreed closely with the previous GPT-5.5 labels at about a quarter of the cost.
- In model forensics, one Analyst now covers rounds of up to about twelve conditions; larger rounds are split across Analysts as before.
- The Orchestrator's instructions now consistently cap autonomous work at three iterations before it checks in with the user, unless the agreed scope says otherwise.
- The Orchestrator surveys each candidate eval and model for headroom before designing experiments (`scripts/headroom.py`), and designs no iteration on a cell already at floor or ceiling.
- Both lead agents size each round (episodes, hours and dollars) before launching it.

### Eval runner

- Automatic concurrency: unless a request sets `max_parallel` or `max_connections`, the runner measures the sandboxes its start-up checks open and runs as many samples at once as memory and cores allow (two per core, at most 40). It splits the machine evenly with any other Prism runs and re-checks its share before each condition starts; runs set by hand keep their level and the automatic ones split what is left. Both lead agents now leave concurrency to this unless the user has agreed a constraint.
- Start-up checks run side by side, give up after fifteen minutes with a plain "provider not responding" reason, and keep each failed check's own log error.
- Conditions start as slots free rather than in fixed groups.
- A clean stop command; runs remove the sandbox containers and images their killed evals leave behind.
- The runner refuses to start when Inspect cannot be imported, instead of failing every check.
- Finished samples are counted while each eval runs.

### Reproducibility

- Each investigation records its Prism commit, any local edits, its Python package versions and the model names providers actually served.
- `install.sh <repo> --pin` freezes a copy of Prism inside the eval repo between runs, so editing or pulling Prism cannot change a running investigation. Local edits can be kept as `.prism-local.patch` and are reapplied to each new copy.
- `uninstall.sh` and `install.sh --pin` refuse while an investigation is running there.
- The lead agents may no longer install packages with `uv pip` unprompted, so they cannot change the eval repo's environment; evals declare their dependencies per run instead.

### Spend and monitoring

- `scripts/spend.py` totals the lead agent, the sub-agents, the evals and the Analyst's scanner calls, and can price offline from a cached price list.
- `scripts/run_status.py` gives a read-only summary of a running investigation: phase, round, active helper, timings and spend.
- The lead says what it is waiting for before each quiet wait.

### Cost

- The Executor and Analyst use a one-hour prompt cache, and the Executor waits longer between checks on a running eval.
- The lead waits for sub-agents in the background instead of polling, and loads reference documents only when it needs them.
- The lead agents' instructions were trimmed of repeats and old anecdotes.

## [0.1.0] - 2026-10-22

First public release: the Orchestrator (`/orchestrate`) for science-of-evals investigations and the Diagnostician (`/diagnose`) for model forensics, with their sub-agents, the eval runner, and the install and uninstall scripts.

[0.2.0]: https://github.com/LAThomson/prism/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/LAThomson/prism/releases/tag/v0.1.0
