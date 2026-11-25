# Compaction as a Lead-Chosen Eval Setting: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Prism's leads add Inspect compaction to an eval as one standard, recorded switch, and have the Executor report how often compaction fired and how often episodes ran out of context.

**Architecture:** One code change: the runner's existing per-sample pass (today it collects served model names) also counts compaction events and context-overflow stops, and the report's termination table gains two columns. Everything else is guidance: a how-to in the Inspect reference, one Explorer report item, and lead rules in the Orchestrator and Diagnostician docs.

**Tech Stack:** Python, Inspect AI (test pin 0.3.263, which already has `react(compaction=)` and `CompactionEvent`), pytest.

**Spec:** `docs/superpowers/specs/2026-11-24-compaction-setting-design.md`

## Global Constraints

- Compaction is off unless agreed with the user. Cost is not a reason to suggest it.
- The switch is two task parameters, `compaction` (one of `none`, `auto`, `summary`, `trim`, `edit`) and `compaction_threshold` (Inspect's meaning: a fraction of the context window if ≤ 1, else a token count). Defaults are the agreed setting.
- Forensics never adds compaction as a standing setting; the baseline runs with no `-T` overrides.
- The Executor reports shape, never scores or judgement: the new columns are counts.
- Test command: `uv run --with "inspect_ai==0.3.263" --with "inspect-scout==0.5.2" --with claude-agent-sdk==0.2.165 --with agent-client-protocol==0.12.1 --with python-dotenv --with pytest pytest tests/`
- Commits: one lowercase line starting with a past-tense verb, staged by path.

## Review Focus

1. **Logs with no events** (stripped or synthetic logs): counts are 0, no crash.
2. **A sample with no output or no choices** (errored before any reply): it is not counted as an overflow, and reading it doesn't raise.
3. **A log that can't be read for details:** the two columns show `—`, an error line is recorded, and the run carries on, as served models do today.
4. **A status file from before this change** (a resumed run, or a pair whose log never arrived): no `context` field, so the columns show `—`.
5. **Big logs:** the counts come from the same single pass as served models, so there is no second read of every sample.

---

### Task 1: Runner counts compactions and context overflows

**Files:**
- Modify: `tests/conftest.py` (`write_fixture_log`, around lines 223–360)
- Modify: `scripts/execute_evals.py`: `served_models` (around line 721), `_apply_shape` (around line 2392), the per-pair status defaults (around line 2366), and the Transcript Termination Metadata block of `render_report` (around line 3512)
- Modify: `.claude/docs/contracts/executor_interface_contract.md` (§Transcript Termination Metadata, around line 255)
- Modify: `.claude/docs/references/inspect_reference.md` (§Transcript termination metadata, around line 211)
- Modify: `subagents/experiment_executor/system_prompt.py` (line 63, "Report shape, not quality")
- Test: `tests/test_execute_evals.py`

**Interfaces:**
- Produces: `sample_details(log_path: str) -> dict` returning `{"served_models": list[str], "compactions": int, "context_overflow": int}`. `served_models(log_path)` stays and returns `sample_details(log_path)["served_models"]`.
- Produces: per-pair status field `context`, `{"compactions": int, "context_overflow": int}` or `None`.
- Produces: table header `| Condition | Model | No-Assistant-Msg | Limit-Hit | Error-Terminated | Compactions | Context-Overflow |`.

- [ ] **Step 1: Extend the fixture.** Add two keyword parameters to `write_fixture_log`, documented in its docstring: `compactions: int = 0` (each sample gets this many `CompactionEvent(tokens_before=100, tokens_after=10)` in `events`) and `overflow: int = 0` (the first `overflow` samples get an `output` whose single choice has `stop_reason="model_length"`). When `served_model` is also set, the output carries both.

- [ ] **Step 2: Write the failing tests.**

```python
def test_sample_details_counts_compactions_and_overflows(tmp_path):
    p = write_fixture_log(str(tmp_path / "a.eval"), epochs=3, compactions=2, overflow=1)
    assert ee.sample_details(p) == {"served_models": [], "compactions": 6, "context_overflow": 1}

def test_sample_details_is_zero_for_plain_logs(tmp_path):
    p = write_fixture_log(str(tmp_path / "a.eval"), epochs=2, with_error=True)
    assert ee.sample_details(p) == {"served_models": [], "compactions": 0, "context_overflow": 0}

def test_termination_table_shows_compactions_and_overflow(tmp_path, fake_eval_script, monkeypatch):
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch)
    data = ee.Status.load(run_dir).data
    pid = data["pair_order"][0]
    data["pairs"][pid]["context"] = {"compactions": 4, "context_overflow": 1}
    report = ee.render_report(data)
    assert "| Compactions | Context-Overflow |" in report
    assert "| 4 | 1 |" in report

def test_termination_table_marks_missing_context_counts(tmp_path, fake_eval_script, monkeypatch):
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch)
    data = ee.Status.load(run_dir).data
    for e in data["pairs"].values():
        e.pop("context", None)          # a status file from before this change
    assert "| — | — |" in ee.render_report(data)
```

Also extend `test_foreground_run_with_preflight_is_score_free` (around line 469) with `assert e["context"] == {"compactions": 0, "context_overflow": 0}`.

- [ ] **Step 3: Run them and watch them fail.**
Run: the test command with `tests/test_execute_evals.py -k "sample_details or termination_table or score_free"`
Expected: FAIL (`sample_details` not defined; no `Compactions` column; no `context` key).

- [ ] **Step 4: Implement.**
  - `sample_details`: in the one `read_eval_log_samples(..., all_samples_required=False)` loop `served_models` already runs, also add `sum(1 for e in sample.events if e.event == "compaction")` and count the sample as an overflow when `sample.output` has choices and `sample.output.stop_reason == "model_length"`. NumPy docstring with an example return.
  - `served_models` becomes a thin wrapper with its docstring kept.
  - Add `"context": None` to the per-pair defaults.
  - `_apply_shape` calls `sample_details` once, setting `served_models` and `context` from it. Keep the existing `try`/`except` that records an error line instead of crashing.
  - `render_report` adds the two columns. If `context` is missing or `None`, show `—` in both. The empty-table row gains two more `—` cells.

- [ ] **Step 5: Run them and watch them pass.** Same command. Expected: PASS.

- [ ] **Step 6: Update the docs for the new columns.**
  - Executor contract: add the two columns to the table header, plus a bullet each.
    - **Compactions**: compaction events across the pair's transcripts. Non-zero only when the eval compacts.
    - **Context-Overflow**: transcripts whose last reply stopped because the context window was full.
  - Inspect reference termination section: one line each on where the counts come from (compaction events, and the `model_length` stop reason).
  - Executor system prompt line 63: list the two new counts among the objective endpoints.

- [ ] **Step 7: Run the whole suite.** Test command. Expected: all pass (check `tests/test_check_report.py` too, since it checks report sections).

- [ ] **Step 8: Commit.** Message: `added compaction and context-overflow counts to the executor report`.

---

### Task 2: How-to for the compaction switch, and the Explorer's report item

**Files:**
- Modify: `.claude/docs/references/inspect_reference.md`: new section `## Compaction switch`, placed before `## Common gotchas`
- Modify: `.claude/docs/contracts/explorer_interface_contract.md`: §Environment Summary & File Catalogue (around line 48)

**Interfaces:**
- Consumes: the parameter names and values from Global Constraints. The column names from Task 1.

- [ ] **Step 1: Write the how-to section.** Contents, in the reference's existing terse style:
  - What compaction is in one line.
  - It is never added unless the Agreed Scope records it.
  - The two task parameters, with their defaults set to the agreed values.
  - The mapping from names to Inspect classes (`auto` → `CompactionAuto`, `summary` → `CompactionSummary`, `trim` → `CompactionTrim`, `edit` → `CompactionEdit`, `none` → `None`), each built with `threshold=compaction_threshold`, each strategy in a line.
  - Wiring for `react(compaction=...)` and `basic_agent(compaction=...)`.
  - A custom agent loop needs Inspect's `compaction()` handler: a bigger edit that goes back to the user as a scope question.
  - Unavailable when the eval's environment has an Inspect without these classes: say so, don't improvise.
  - Where it goes: shared modification before conditions split; compaction as the variable means conditions differ only in these parameters (the `-T` leak note in Orchestrator Step 2c applies).
  - The forensics rule: never a standing setting, switch used for a variant only, baseline untouched.
  - The Executor's two columns show whether it fired evenly.

  A short code block is fine here: it's reference material for sub-agents.

- [ ] **Step 2: Add the Explorer item.** Under Environment Summary, one bullet asking the Explorer to report:
  - which agent the eval runs (`react`, `basic_agent`, or a custom loop, with file and line);
  - whether it already sets `compaction=`, and with what;
  - the installed Inspect version in the eval's environment.

- [ ] **Step 3: Verify.** Run `grep -n "Compaction switch" .claude/docs/references/inspect_reference.md` and `grep -n -i "compaction" .claude/docs/contracts/explorer_interface_contract.md`. Expected: one hit for the heading, at least one in the Explorer contract. Then the full test command. Expected: all pass.

- [ ] **Step 4: Commit.** Message: `added a how-to for the compaction switch and an explorer report item for it`.

---

### Task 3: Lead rules for compaction

**Files:**
- Modify: `.claude/docs/investigator/orchestrator_responsibilities.md`: Phase 1 item 6 "Set execution parameters" (around line 82), the Agreed Scope template (around line 589), Step 2c item 2 (around line 199), Step 2e (around line 254), and the scope table (around line 466)
- Modify: `.claude/docs/investigator/diagnostician_responsibilities.md`: the frozen-environment paragraph (around line 47) and the Agreed Scope template (around line 493)

**Interfaces:**
- Consumes: the how-to section name `Compaction switch` (Task 2), and the column names `Compactions` and `Context-Overflow` (Task 1).

- [ ] **Step 1: Orchestrator.**
  - Phase 1 item 6 gets a sub-bullet. Suggest compaction only for one of three reasons: episodes overflowing (seen as Context-Overflow in the headroom survey or a pilot), an eval standing in for deployed long-horizon agents, or compaction being the question. Not for cost: fewer samples does that without changing the eval. Agree the strategy and threshold, and point to the how-to.
  - Agreed Scope template gets the line `- Compaction: <off | strategy, threshold — reason>`.
  - Step 2c item 2: the switch is a shared modification applied before conditions split, or the manipulated parameter when compaction is the question.
  - Step 2e: one line. Compactions uneven across arms is a confound to note. Context-Overflow non-zero without agreed compaction is a scope question for Step 2j, not a fix.
  - Scope table gets the row `| Add, remove or change compaction | Strategic |`.

- [ ] **Step 2: Diagnostician.**
  - The frozen-environment paragraph gets two sentences. Compaction is part of the environment: record whether it already compacts, and never add it as a standing setting. A candidate involving compaction is tested with the switch on that variant alone, and the baseline stays unmodified with no overrides.
  - Agreed Scope gets `- Compaction: <none | already in environment: strategy, threshold>`.

- [ ] **Step 3: Verify.** Run `grep -n -i "compaction" .claude/docs/investigator/orchestrator_responsibilities.md .claude/docs/investigator/diagnostician_responsibilities.md`. Expected: hits in each place listed above. Then the full test command. Expected: all pass.

- [ ] **Step 4: Commit.** Message: `added lead rules for when and how to use compaction`.
