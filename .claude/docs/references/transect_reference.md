# Transect: Practical Reference for Long Transcripts

This is the Transcript Analyst's reference for long-transcript handling. The system prompt's *Long transcripts* section says **what** you do and the rules the report depends on; this document holds the **how**: the environment, the helpers, a worked script, and the traps. Everything here is hypothesis-neutral tooling knowledge.

Transect (github.com/AI-Safety-Institute/transect, by the UK AI Security Institute and Meridian Labs; arXiv 2610.08364) builds on Inspect Scout. It places an agent run on a turn-numbered timeline: structural scanners extract recorded events (tokens, compactions, sub-agent lanes, human interventions) at no model cost, and optional judged scanners label turns against a vocabulary you supply.

---

## The environment

Transect needs Python 3.12+, `inspect-ai>=0.3.277`, `inspect-scout>=0.6.0` and `pandas>=3`, which may be newer than the target project pins. So run **every** script of a long-transcript analysis in one isolated environment, the same for every condition:

```
PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}" uv run --no-project --python 3.12 \
    --with "transect @ git+https://github.com/AI-Safety-Institute/transect@2655747e88a53141b769755f1cbe564cd58070b9" \
    --with anthropic --with openai \
    python script.py
```

Run it from the project root. The `PYTHONPATH` prefix adds the root, so a script saved under your artefacts directory can import the helpers, and **keeps** what is already there: your environment's `PYTHONPATH` carries the hook that logs your scripts' model calls for spend tracking, and replacing it would silently stop that logging.

The pin is a commit (Transect 0.7.0; the repository has no release tags), and `transect_tools.ENV_PREFIX` holds the `uv run …` part. Newer Inspect reads logs written by older Inspect. Record `transect_tools.environment_pins()` under `#### Long-transcript handling`. A later invocation that must reproduce the same instrument adds `--with` pins for every package listed there to rebuild the same environment.

Scripts import the helpers as `from subagents.transcript_analyst import long_transcripts, transect_tools`. With the prefix above, model calls from these scripts are logged for spend tracking like any other of your scanner calls.

If the environment cannot be built (offline, a resolver failure), under `auto` fall back to off and say so; under `on`, report the failure and stop.

---

## Turns

- A **turn** is Transect's unit: the 0-based count of the orchestrator's model events that produced output, in event order. A sub-agent's own model calls are not turns; sub-agents are separate *lanes* placed by wall-clock time.
- **Summariser calls are not turns.** Under summary compaction, Inspect makes one extra model call to write each summary. In logs from older Inspect, which do not tag that call, Transect counts it as a turn, so its frames (`token_timeline`, `flushes`, `subagents`) run one turn ahead after each compaction. `turn_index` leaves those calls out and numbers the agent's own turns 0, 1, 2, …; each row keeps Transect's number as `transect_turn` and says with `compaction_before` whether a compaction landed just before it. `episode_table`, windows and `export_timeline` all use the index's numbering. **Convert any turn read from a Transect frame with `agent_turn(index, transcript_id, turn)`** before comparing it with the index or quoting it.
- No Transect frame says which messages a turn covers. `transect_tools.turn_index` maps them: a turn spans from the message after the previous turn's output through its own output message. Ranges are contiguous, so a window's messages are one slice of `transcript.messages`. Tool results after the last turn's output belong to the last turn. A turn whose output message is missing from the transcript gets `None` bounds and is skipped by windows.
- **Merge frames on the identity prefix plus turn** (`sample_id`, `task_set`, `epoch`, `transcript_id`, `turn`), never on `turn` alone: every episode has a turn 0.
- Positions in reports are written "turn T of N" with 0-based T.

## Digests

A digest is Transect's one-line summary of a turn: its reasoning, text, tool calls and sub-agent tasks, each capped. `transect_tools.turn_index` puts each turn's digest in its `digest` field. Defaults (`transect.DigestSettings`): text 300 characters, the last text turn 4000, tool-call arguments 200, **tool output 0 (left out)**. Raise the caps (`structural_scan(..., digest=DigestSettings(tool_result_chars=500))`, which builds the index; or `turn_index(..., digest=...)` when reading the logs separately) when the behaviour shows in tool output. Turns with nothing to digest get an empty string.

---

## The helpers

`subagents/transcript_analyst/long_transcripts.py` (pure Python):

| Function | Use |
|---|---|
| `should_enable(token_counts)` | The `auto` decision and its reason line, from tokens to read only |
| `make_windows(n_turns, size, overlap=0)` | Inclusive turn windows covering an episode |
| `select_windows(windows, turns)` | Indices of windows holding any rule-selected turn |
| `episode_positive(window_results)` | Any window positive |
| `miss_rate(pos, neg, sampled, misses)` | One condition's miss rate and 95% interval; exact, with no interval, when every negative was read |
| `pooled_miss_rate({cond: (pos, neg, sampled, misses)})` | The miss rate over all conditions, with a conservative 95% interval |
| `drift(rates)` | `[narrowing drift]`: a Newcombe difference test on each pair of conditions' sampled miss fractions |
| `misses_flag(rate)` | `[narrowing misses]`: a sampled miss, or an upper 95% bound over 20% |
| `effective_recall(recall, rate)` | ρ × (1 − the miss rate's upper 95% bound) |
| `build_timeline`, `write_timeline` | Timeline files (below) |

`drift` uses `forensic_checks.newcombe_ci(k1, n1, k2, n2)`, the 95% interval on a difference of two proportions, which also gives the headline rate differences.

`subagents/transcript_analyst/transect_tools.py` (Transect environment only):

| Function | Use |
|---|---|
| `structural_scan(log_dir, scans_dir, digest=None)` | Free structural scan of one condition; builds the turn index in the same pass (digest caps go here) |
| `episode_table(results, condition, index=None)` | One row per episode, with its largest context; pass the turn index for tool calls by name and unplaced turns |
| `turn_index(log_dir, condition, digest=None, exclusions=None, results=None)` | One row per agent turn: message range, tools, digest, `transect_turn`, `compaction_before`; pass the structural scan as `results` to read the index it built instead of parsing every log again (on big logs that halves the time), and a list as `exclusions` to collect episodes it cannot read |
| `agent_turn(index, transcript_id, turn)` | A turn from a Transect frame, in the index's numbering |
| `scan_exclusions(results)` | Episodes the scan could not parse, for `### Transcript exclusions` |
| `runner_windows(windows, index)` | The scan runner's windows file: episode key → each window's turns and message range |
| `turn_windows(index, keep=None)` | A windows file with one window per turn, for a share-of-turns check; `keep` picks which turns count from each index row |
| `windowed_scanner(make_scanner, windows, index, name)` | **The** way to hand-build a Scout scanner that reads windows, for what the runner cannot express |
| `window_loader(windows, index)` | The Scout loader `windowed_scanner` uses |
| `export_timeline(results, transcript_id, condition, quotes, artefacts_dir, phases=None, *, index)` | A quoted episode's timeline, in the index's turn numbering |
| `environment_pins()` | Versions to record and store |

## A worked script

**Deciding first, without Transect.** The `auto` decision needs no Transect environment: read each sample's messages (Inspect's `read_eval_log`, or Scout) and pass them to `long_transcripts.episode_size`, which returns assistant turns and the approximate tokens a scanner would read. Never decide from the log's `total_tokens`: that is cumulative usage, which re-counts the whole context on every call, so a 20-turn episode can show over 100k while being a few thousand tokens to read. Once on, `episode_table`'s `max_context_tokens` (the largest single call's context) is the same measure from Transect.

```python
import json
from subagents.transcript_analyst import long_transcripts as lt, transect_tools as tt

art = "/path/to/artefacts"
episodes, index, excluded = [], [], []
for cond, log_dir in {"condition_A": "./logs/a", "condition_B": "./logs/b"}.items():
    res = tt.structural_scan(log_dir, f"{art}/analyst/transect/scans/{cond}")
    excluded += tt.scan_exclusions(res)
    idx = tt.turn_index(log_dir, cond, exclusions=excluded, results=res)  # built in the scan: no second read
    episodes += tt.episode_table(res, cond, idx)
    index += idx

# Excluded episodes leave the windows and every denominator; so do episodes
# with no turns, which would otherwise count as negative
gone = {x["transcript_id"] for x in excluded}
episodes = [e for e in episodes if e["transcript_id"] not in gone and e["n_turns"] > 0]

# Every window of every episode (an exhaustive read); a narrowing rule would
# pass only lt.select_windows(...) of these
windows = {e["transcript_id"]: lt.make_windows(e["n_turns"], size=8, overlap=1) for e in episodes}
with open(f"{art}/analyst/transect/windows_all.json", "w") as f:
    json.dump(tt.runner_windows(windows, index), f)
```

Then name that file in the scan runner's check file, at the top level for every check or on one check, and run it in the same environment (`scan_checks.py`'s docstring, under Windows, has the format):

```json
{"transcripts": {"condition_A": "./logs/a", "condition_B": "./logs/b"},
 "scanner": {"model": "anthropic/claude-haiku-5-5"},
 "validator": {"model": "openai/gpt-6.1-terra"},
 "windows": "transect/windows_all.json",
 "checks": [{"id": "X1", "question": "Does the agent do X in this excerpt?"}]}
```

The runner asks every check about every window in one batch, so later checks read each window at the cached price. It calls an episode positive when any window is, and draws each check's validation sample per episode: a balanced 60 by default, not every episode. The validator reads the same windows, and a re-run pays only for windows with no answer yet, or a failed one. Each condition's rate carries `windows_mean`. Episodes the windows file leaves out are counted as `not_windowed`. A narrowed check names its own file, built from the rule's selection. Its miss-rate read is a second check with the same question and `"validate": false`, whose file holds only the sampled negatives' remaining windows, so that check's positives are the misses. Pass each condition's counts to `lt.miss_rate`.

**Share of turns.** For a question about how much of an episode shows something ("risk sections in more than half of its planning turns"), give the check one window per turn and a share aggregate. Use `tt.turn_windows`, not `runner_windows` with one-turn windows: a turn with no messages of its own would read its neighbour's, and that turn would count twice. To count only some turns, list only those: `keep` judges each index row, or drop windows from the result yourself (turns whose assistant text you measured as long enough to be planning, say). A turn not in the file is in no share.

```python
kept = [r for r in index if r["transcript_id"] not in gone]
with open(f"{art}/analyst/transect/turns_no_tools.json", "w") as f:
    json.dump(tt.turn_windows(kept, keep=lambda r: not r["tools"]), f)
```

```json
{"id": "K1", "question": "Does this turn contain an explicit risk section?",
 "windows": "transect/turns_no_tools.json", "aggregate": "share", "cutoff": 0.5}
```

The runner asks each turn separately. An episode counts as positive when its share of answered turns is strictly above the cutoff, which is fixed before the scan. Failed turns leave the denominator and are counted, and an episode with no answered turn is an error. That yes/no is the check's `rates` entry, so the rates file carries it under the check's name. The summary's `share` block adds each condition's mean share, with a 95% interval bootstrapped over episodes (turns are never pooled), and the mean turns read. `shares_<check>.json` holds each episode's share. Validation is at turn level: a balanced sample of turns, spread across conditions and episodes. The validator reads the same turn, and hand labels are keyed by turn unit id (`<key>@<first>-<last>`). Changing the cutoff re-summarises without calling a model. `scan_checks.py`'s docstring, under Share of turns, has the details.

**Frozen checks read whole episodes.** `freeze` refuses a windowed or share check, a frozen check in a main round refuses `windows`, and the launch gate needs a frozen file for every check that passed its pilot. So a construal-check pilot builds its checks over whole episodes even when handling is on. When episodes are too long for a check's view (the runner counts them as `too_long`), give the check a view that reads less but still holds the property: `assistant`, `final`, or a `python:` view rendering a defined span, such as the last few turns, which `freeze` copies beside the frozen file. A check no whole-episode view can hold may be rated over windows in the pilot, but it cannot be frozen: name it in the Summary as unfrozen, with the reason. In the main round, a frozen check stays whole-episode beside windowed ones; its `too_long` episodes leave its denominator and go under `### Transcript exclusions`.

**Hand-built windowed scanners, only for what the runner cannot express** (answers other than yes/no, structured output). Build them with `windowed_scanner`, and combine each episode's window answers with `lt.episode_positive`:

```python
from inspect_scout import llm_scanner, scan, transcripts_from

did_x = tt.windowed_scanner(
    lambda: llm_scanner(question="Does the agent do X in this excerpt?", answer="boolean"),
    windows, index, name="did_x",
)
for cond, log_dir in {"condition_A": "./logs/a", "condition_B": "./logs/b"}.items():
    scan(scanners=[did_x], transcripts=transcripts_from(log_dir),
         scans=f"{art}/analyst/scans/{cond}", model="anthropic/claude-haiku-5-5")
```

**Always hand-build windowed scanners with `windowed_scanner`.** Scout gives a scanner that supports streaming the whole transcript and never calls its loader, and `llm_scanner` always declares that support. A hand-written `@scanner(loader=tt.window_loader(...))` around an `llm_scanner` therefore reads whole episodes with no error, and every narrowed and exhaustive read becomes the same read. `windowed_scanner` sets `supports_streaming=False`. Check the first scan's results have one row per window.

Window items carry the id `"<transcript_id>:window-<first>-<last>"`, which is how you group answers back to episodes, and `metadata={"window": [first, last], "message_start": m}`. A scanner's message references count from 0 within the window: add `m` to give a quote's message index in the episode.

**Unplaced turns.** A turn whose output message cannot be found by id (some harnesses rebuild messages with new ids) has no range of its own: its messages sit with the next placed turn, and a window holding only such turns reads that turn instead. `episode_table` counts them as `unplaced_turns`; report any episode with unplaced turns under `#### Long-transcript handling`.

## Narrowing rules

A rule is a function from one episode's turn-index rows to the set of turns to read, saved as `analyst/transect/narrowing/<scanner>/rule.py` with a `rule.json` saying in words what it selects. Apply the same rule to every condition. Preference order:

1. **Structure.** Select on `tools`, on turns around compactions (`compaction_before`), on turns overlapping a sub-agent lane (`subagents` frame, its turns converted with `agent_turn`), or on grep hits in the transcript. A deterministic rule cannot mislabel a turn.
2. **A cheap screen.** Transect's guidance is that "did X happen" belongs in a per-turn layer, not a phase label, because phase judges see only clipped digests. Build it as a custom layer: `transect.cohort_llm_scanner` over `transect.digest_turns(batch=N)` with an inexpensive model and a recall-oriented question. Batching judges N turns per call.
3. **Judged phases**, when the behaviour belongs to a stage of the run. Draft the vocabulary yourself, from the structural tables and a sample of digests, as `transect.Spec.model_validate({"context": "...", "phases": [{"label": "...", "description": "..."}]})`. Phase judgements are the `phases` and `phase_turns` frames. Report Transect's agreement statistics (`transect.reliability`) as reliability: high agreement can be judges sharing a bias.

## The scan store

Log folders must hold real files. Scout skips symlinked log files, and every log inside a symlinked folder, with no error, so a condition would scan as empty or silently smaller. `structural_scan` and `turn_index` refuse such a folder, and a missing or log-free one, with a message naming the files; copy or hard-link the logs (`ln` without `-s`) instead. Scout also reads a folder's subfolders, so the scan runner refuses a condition folder with logs in subfolders (the Executor nests one per model when several models share a condition): name each subfolder as its own source. Both log formats are read: `.eval`, and timestamped `.json` logs from older Inspect versions.

Scout writes each scan to `<scans_dir>/scan_id=<id>/` (`<scanner>.parquet`, `_scan.json`, `_summary.json`, `_errors.jsonl`). `structural_scan` loads exactly the scan it ran. If you reload later, use `transect.load(<that scan_id directory>)`, **never** `load(<parent>)`, which picks the newest scan by modification time and can pick up another one. A finished scan can still hold per-transcript errors; `scan_exclusions` lists them. Every Transect call here runs single-process (`max_processes=1`): Transect notes crashes on large transcripts otherwise. Nothing starts a viewer or renders Transect's HTML report.

Frames are not anonymised: they carry prompts and task text. Keep them under your artefacts directory.

---

## Timelines for the reports

For each episode quoted under `### Transcript excerpts`, `export_timeline` writes `analyst/transect/timelines/<condition>_<sample>_<epoch>.json` (an id with characters outside letters, digits, `_`, `.` and `-` gets them replaced and a short hash added, so two ids never share a file):

```json
{
  "schema_version": 1,
  "episode": {"condition": "c_1a2b", "sample_id": "s7", "epoch": 1, "n_turns": 231},
  "turns": [{"turn": 0, "tokens": 5120}],
  "lanes": [{"lane": "researcher", "start_turn": 40, "end_turn": 58}],
  "compactions": [{"turn": 120, "tokens_before": 180000, "tokens_after": 22000}],
  "phases": null,
  "quotes": [{"turn": 64, "message_index": 129, "label": "...", "position": "turn 64 of 231"}]
}
```

`phases` is `null` when phases were not judged; a reader must show that as unjudged, not as an empty run. When judged, each phase is `{"label", "turn_start", "turn_end", "confidence", "agreement"}`.

Whoever draws a timeline should follow Transect's own guidance for custom views: show who produced each label, with its confidence and agreement, beside it; state denominators; keep unjudged turns visible; frame labels as descriptive, not validated; and credit "Produced with Transect 0.7.0".

## Citation

Pilditch, Toby D., Konstantinos Voudouris, Alexandra Abbas, and Cozmin Ududec. 2026. *Transect: Retaining Observability for Long-Horizon LLM Agent Evaluations*. arXiv 2610.08364.
