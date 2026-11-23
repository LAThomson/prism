# Transect in the Transcript Analyst: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the Transcript Analyst break long agentic episodes into turns with Transect and point its scanners at windows of them, with a measured miss rate, in both run types.

**Architecture:** Two helper modules beside `forensic_checks.py`: `long_transcripts.py` (pure Python: the length decision, windows, miss-rate statistics, timeline assembly; runs in the main test suite) and `transect_tools.py` (everything that imports Transect; runs only in its own isolated uv environment). The Analyst reaches them through a new request field, a prompt section shared by both modes, a contract update and a new reference doc.

**Tech Stack:** Python, Transect at commit `2655747e88a53141b769755f1cbe564cd58070b9` (v0.7.0; the repo has no tags), Inspect Scout, Inspect AI, pytest.

**Spec:** `docs/superpowers/specs/2026-11-23-transect-analyst-design.md`

## Global Constraints

- The Transect pin, exactly: `transect @ git+https://github.com/AI-Safety-Institute/transect@2655747e88a53141b769755f1cbe564cd58070b9`.
- The isolated environment: `uv run --no-project --python 3.12 --with "<Transect pin>" --with anthropic --with openai …`. Python 3.12+, `inspect-ai>=0.3.277`, `inspect-scout>=0.6.0`, `pandas>=3.0.5` come with Transect.
- `long_transcripts.py` imports nothing outside the standard library and `forensic_checks.py`: the main suite pins `inspect_ai==0.3.263` and `inspect-scout==0.5.2`, older than Transect needs.
- Only public Transect names: `transect.load`, `transect.Spec`, `transect.DigestSettings`, `transect.digest_turns`, `transect.cohort_llm_scanner`, and the scanner factories in `transect.scanners.base` (`token_timeline`, `context_flush`, `human_intervention`, `eval_setup`), `transect.scanners.digests.turn_digests`, `transect.scanners.helpers.orchestrator_turns` and `turn_message`. Never `transect.api._scanners`.
- Transect calls always pass `max_processes=1`; nothing starts a viewer or opens a browser.
- No new level-3 report heading; new report content is `####` sub-sections under existing headings.
- `long_transcripts` request values: `"auto"` (default when absent), `"on"`, `"off"`; anything else is a `RuntimeError` (exit 2).
- Auto thresholds (guidance in the prompt; defaults in code): median assistant turns > 50, or median tokens > 100,000.
- Miss-rate sample per condition: every narrowed negative if 10 or fewer, otherwise at least 10 at random.
- Report-flag strings, verbatim: `[narrowing misses]`, `[narrowing drift]`. Sub-section headings, verbatim: `#### Long-transcript handling` (under `### Scanner definitions`), `#### Narrowing miss rate` (under `### Validation metrics`).
- Timeline files: `<artefacts_dir>/analyst/transect/timelines/<condition>_<sample>_<epoch>.json`, with `"schema_version": 1`.
- Code style: NumPy docstrings with Parameters and Returns, comments on why, section headers in long functions, as in `forensic_checks.py`.
- Commit messages: one lowercase line starting with a past-tense verb, no body, no co-author line.

## Review Focus

1. An episode with zero turns, or one shorter than one window: `make_windows` returns one window covering whatever exists (or none for zero turns), and nothing divides by zero. Test in Task 1.
2. A condition with no narrowed negatives, or no positives at all: the miss rate is exactly 0 with interval (0, 0) for the first, and `None` (undefined, reported as "no positives") for the second. Test in Task 1.
3. The same sample id in several condition directories: the structural scan runs per condition and frames keep the condition label, so rows never merge across conditions. Test in Task 3.
4. A log Transect cannot parse (a per-transcript scan error): the episode is listed as excluded with the reason, not silently dropped. Test in Task 3.
5. A request with `long_transcripts` set but a stored forensic grader that carries a narrowing rule: the prompt states that the stored grader's rule is applied whatever the field says. Test in Task 4.

---

### Task 1: Pure helpers for windows and the miss rate

**Files:**
- Create: `subagents/transcript_analyst/long_transcripts.py`
- Test: `tests/test_long_transcripts.py`
- Modify: `install.sh` (add `link_file "subagents/transcript_analyst/long_transcripts.py"` beside the `forensic_checks.py` line), `uninstall.sh` (matching `unlink_file`)

**Interfaces:**
- Consumes: `forensic_checks.wilson_ci(k: int, n: int) -> tuple[float, float]`.
- Produces:
  - `should_enable(turn_counts: list[int], token_counts: list[int], turn_threshold: int = 50, token_threshold: int = 100_000) -> tuple[bool, str]`
  - `make_windows(n_turns: int, size: int, overlap: int = 0) -> list[tuple[int, int]]` (inclusive turn ranges)
  - `select_windows(windows: list[tuple[int, int]], turns: set[int]) -> list[int]` (indices of windows containing any selected turn)
  - `episode_positive(window_results: list[bool]) -> bool`
  - `miss_rate(narrowed_positives: int, narrowed_negatives: int, sampled: int, misses: int) -> dict | None` with keys `rate`, `ci95`, `estimated_misses`, `sampled`, `misses`
  - `drift(rates: dict[str, dict | None]) -> bool`
  - `effective_recall(recall: float, rate: dict | None) -> float`
  - `MISS_SAMPLE_MIN = 10`

- [ ] **Step 1: Write the failing tests**

```python
def test_should_enable_uses_medians():
    assert should_enable([60, 70, 10], [1_000] * 3)[0] is True     # median turns 60
    assert should_enable([10, 20, 30], [150_000] * 3)[0] is True   # median tokens
    on, reason = should_enable([10, 20, 30], [5_000] * 3)
    assert on is False and "median" in reason

def test_make_windows_covers_every_turn():
    assert make_windows(10, 4) == [(0, 3), (4, 7), (8, 9)]
    assert make_windows(10, 4, overlap=1) == [(0, 3), (3, 6), (6, 9)]
    assert make_windows(2, 4) == [(0, 1)]
    assert make_windows(0, 4) == []
    with pytest.raises(ValueError):
        make_windows(10, 4, overlap=4)

def test_select_windows_and_episode_positive():
    w = make_windows(10, 4)
    assert select_windows(w, {5, 9}) == [1, 2]
    assert episode_positive([False, True]) and not episode_positive([])

def test_miss_rate_estimates_from_negatives_only():
    # 40 narrowed positives, 60 negatives, 10 sampled, 2 missed → 12 estimated misses
    m = miss_rate(40, 60, 10, 2)
    assert m["estimated_misses"] == 12
    assert round(m["rate"], 3) == round(12 / 52, 3)
    lo, hi = m["ci95"]
    assert lo < m["rate"] < hi

def test_miss_rate_edges():
    assert miss_rate(5, 0, 0, 0)["ci95"] == (0.0, 0.0)
    assert miss_rate(0, 30, 10, 0) is None          # no positives anywhere
    with pytest.raises(ValueError):
        miss_rate(5, 10, 11, 0)                      # sampled > negatives

def test_drift_and_effective_recall():
    a, b = miss_rate(40, 60, 10, 0), miss_rate(10, 60, 10, 8)
    assert drift({"c_a": a, "c_b": b}) is True
    assert drift({"c_a": a, "c_b": a}) is False
    assert effective_recall(0.9, a) == 0.9
    assert effective_recall(0.9, None) == 0.9
    assert round(effective_recall(0.9, b), 3) == round(0.9 * (1 - b["rate"]), 3)
```

- [ ] **Step 2: Run the tests and see them fail**

Run: `uv run --with "inspect_ai==0.3.263" --with "inspect-scout==0.5.2" --with claude-agent-sdk==0.2.165 --with agent-client-protocol==0.12.1 --with python-dotenv --with pytest pytest tests/test_long_transcripts.py -q`
Expected: collection error, `ModuleNotFoundError: subagents.transcript_analyst.long_transcripts`.

- [ ] **Step 3: Implement the functions in `long_transcripts.py`**

`miss_rate`: q = misses / sampled with Wilson interval (q_lo, q_hi); estimated misses E = q × negatives; rate = E / (positives + E). The interval comes from putting q_lo and q_hi through the same formula (it rises monotonically with q). With `negatives == 0` the rate is 0 with interval (0, 0). Return `None` when `positives == 0` and `misses == 0`: no positive was observed anywhere, so a miss rate is undefined. Raise `ValueError` when `sampled > negatives`, or when `negatives > 0` and `sampled == 0` (a check that read nothing). `drift` is True when some condition's `ci95[0]` exceeds another's `ci95[1]`. `effective_recall` uses the point rate.

- [ ] **Step 4: Run the tests and see them pass**

Same command; expected: all pass.

- [ ] **Step 5: Commit**

`git add subagents/transcript_analyst/long_transcripts.py tests/test_long_transcripts.py install.sh uninstall.sh && git commit -m "added the analyst's window and miss-rate helpers for long transcripts"`

### Task 2: Timeline assembly

**Files:**
- Modify: `subagents/transcript_analyst/long_transcripts.py`
- Test: `tests/test_long_transcripts.py`

**Interfaces:**
- Produces:
  - `build_timeline(episode: dict, turns: list[dict], lanes: list[dict], compactions: list[dict], phases: list[dict] | None, quotes: list[dict]) -> dict`
  - `write_timeline(timeline: dict, artefacts_dir: str) -> Path`
- Field names: `episode` has `condition`, `sample_id`, `epoch`, `n_turns`; each `turns` row has `turn`, `tokens`; `lanes` rows have `lane`, `start_turn`, `end_turn`; `compactions` rows have `turn`, `tokens_before`, `tokens_after`; `phases` rows have `label`, `turn_start`, `turn_end`, `confidence`, `agreement`; `quotes` rows have `turn`, `message_index`, `label`.

- [ ] **Step 1: Write the failing tests**

```python
def test_build_timeline_schema_and_unjudged_phases():
    ep = {"condition": "c_1a2b", "sample_id": "s7", "epoch": 1, "n_turns": 3}
    t = build_timeline(ep, [{"turn": i, "tokens": 100} for i in range(3)], [], [], None,
                       [{"turn": 2, "message_index": 9, "label": "quoted"}])
    assert t["schema_version"] == 1 and t["phases"] is None       # null = phases not judged
    assert t["quotes"][0]["position"] == "turn 2 of 3"

def test_build_timeline_rejects_quote_outside_episode():
    ep = {"condition": "c", "sample_id": "s", "epoch": 1, "n_turns": 3}
    with pytest.raises(ValueError):
        build_timeline(ep, [], [], [], None, [{"turn": 5, "message_index": 0, "label": "x"}])

def test_write_timeline_path(tmp_path):
    ep = {"condition": "c_1a2b", "sample_id": "s7", "epoch": 1, "n_turns": 0}
    p = write_timeline(build_timeline(ep, [], [], [], None, []), str(tmp_path))
    assert p == tmp_path / "analyst" / "transect" / "timelines" / "c_1a2b_s7_1.json"
```

- [ ] **Step 2: Run them and see them fail.** Same command as Task 1; expected: `ImportError` on `build_timeline`.
- [ ] **Step 3: Implement both functions.** `position` is `f"turn {turn} of {n_turns}"` (turns are 0-based, matching Transect's numbering; the reference doc says so). Sample ids are made filename-safe by replacing anything outside `[A-Za-z0-9_.-]` with `_`.
- [ ] **Step 4: Run them and see them pass.**
- [ ] **Step 5: Commit:** `git commit -m "added timeline files for quoted long episodes"` (stage the two files by path).

### Task 3: The Transect-dependent helper

**Files:**
- Create: `subagents/transcript_analyst/transect_tools.py`
- Test: `tests/test_transect_tools.py` (starts with `pytest.importorskip("transect")`, so the main suite skips it)
- Modify: `install.sh`, `uninstall.sh` (link and unlink the new module)

**Interfaces:**
- Consumes: `long_transcripts.make_windows`, `build_timeline`.
- Produces:
  - `TRANSECT_REQUIREMENT: str` (the pin above) and `ENV_PREFIX: str` (the full `uv run --no-project …` prefix from Global Constraints)
  - `environment_pins() -> dict[str, str]`: installed versions of `transect`, `inspect_ai`, `inspect_scout`, `pandas`
  - `structural_scan(log_dir: str, scans_dir: str) -> TransectResults`: one Scout scan of the four structural scanners over every transcript in `log_dir`, then `transect.load(status.location)`
  - `scan_exclusions(results: TransectResults) -> list[dict]`: `{"transcript_id", "sample_id", "epoch", "reason"}` per transcript with a scan error
  - `episode_table(results: TransectResults, condition: str) -> list[dict]`: per episode `condition`, `sample_id`, `epoch`, `transcript_id`, `n_turns`, `total_tokens`, `n_compactions`, `n_lanes`, `tool_calls` (dict by tool name), `wallclock_seconds`
  - `turn_index(log_dir: str, condition: str, digest: DigestSettings | None = None) -> list[dict]`: per turn `condition`, `sample_id`, `epoch`, `transcript_id`, `turn`, `message_start`, `message_end`, `tools` (list of names), `digest` (text)
  - `window_loader(windows: dict[str, list[tuple[int, int]]], index: list[dict])`: a Scout `@loader` yielding one item per (transcript, window), holding that window's orchestrator messages, with `metadata={"window": [start, end]}`
  - `export_timeline(results: TransectResults, transcript_id: str, condition: str, quotes: list[dict], artefacts_dir: str, phases: list[dict] | None = None) -> Path`

- [ ] **Step 1: Write a session fixture that builds a long synthetic log offline**

An Inspect task with one dummy tool, solved by a `react`/`basic_agent` agent against `mockllm/model` whose `custom_outputs` produce 60 assistant turns of tool calls followed by a final answer, 3 samples with ids `s1`–`s3`, written by `inspect_ai.eval(…, log_dir=tmp)` twice, into `tmp/cond_a` and `tmp/cond_b` (same sample ids in both).

- [ ] **Step 2: Write the failing tests**

```python
def test_structural_scan_and_episode_table(long_logs, tmp_path):
    res = structural_scan(str(long_logs / "cond_a"), str(tmp_path / "scans_a"))
    rows = episode_table(res, "cond_a")
    assert {r["sample_id"] for r in rows} == {"s1", "s2", "s3"}
    # 60 tool-call turns plus the final answer; if the agent adds a turn of its
    # own, set N_TURNS in the fixture to the observed count and say why
    assert all(r["n_turns"] == N_TURNS and r["condition"] == "cond_a" for r in rows)

def test_same_sample_ids_stay_per_condition(long_logs, tmp_path):
    a = episode_table(structural_scan(str(long_logs / "cond_a"), str(tmp_path / "a")), "cond_a")
    b = episode_table(structural_scan(str(long_logs / "cond_b"), str(tmp_path / "b")), "cond_b")
    assert len(a) == len(b) == 3 and {r["condition"] for r in a + b} == {"cond_a", "cond_b"}

def test_turn_index_maps_turns_to_message_ranges(long_logs):
    idx = [r for r in turn_index(str(long_logs / "cond_a"), "cond_a") if r["sample_id"] == "s1"]
    assert [r["turn"] for r in idx] == list(range(N_TURNS))
    # contiguous, non-overlapping ranges that end on the turn's own assistant message
    assert all(r["message_start"] <= r["message_end"] for r in idx)
    assert all(b["message_start"] == a["message_end"] + 1 for a, b in zip(idx, idx[1:]))

def test_unparseable_log_is_an_exclusion(long_logs, tmp_path):
    # corrupt one sample's events so Transect's structural scanner errors on it
    ...
    assert scan_exclusions(res) and scan_exclusions(res)[0]["reason"]

def test_export_timeline_round_trip(long_logs, tmp_path):
    res = structural_scan(str(long_logs / "cond_a"), str(tmp_path / "s"))
    tid = episode_table(res, "cond_a")[0]["transcript_id"]
    p = export_timeline(res, tid, "cond_a", [{"turn": 10, "message_index": 21, "label": "q"}], str(tmp_path))
    assert json.loads(p.read_text())["quotes"][0]["position"] == f"turn 10 of {N_TURNS}"

def test_environment_pins_names_transect():
    assert set(environment_pins()) >= {"transect", "inspect_ai", "inspect_scout"}
```

Write the corruption step in `test_unparseable_log_is_an_exclusion` so it reproducibly makes Transect record a scan error. If none can be found, replace the test with a check that `scan_exclusions` reads `results.scan_status` and returns an empty list on a clean scan, and note it in the reference doc.

- [ ] **Step 3: Run the tests and see them fail**

Run: `uv run --no-project --python 3.12 --with "transect @ git+https://github.com/AI-Safety-Institute/transect@2655747e88a53141b769755f1cbe564cd58070b9" --with pytest pytest tests/test_transect_tools.py -q`
Expected: `ModuleNotFoundError` for `transect_tools`. If `conftest.py` fails to import in this environment, guard the failing import there the way `_spend_guard` guards `claude_agent_sdk`.

- [ ] **Step 4: Implement `transect_tools.py`**

- `structural_scan` mirrors `transect.api` lines 618–646, minus the one-sample selection. The scan passes `max_processes=1`.
- `turn_index` reads each transcript through Scout's reader, with `TranscriptContent(messages="all", events=["model", "span_begin", "span_end", "tool"], timeline=True)` as Transect's `digest_turns` loader does. It walks `orchestrator_turns` and finds each turn's output message by id (`turn_message(event).id`) in `transcript.messages`, which gives `message_end`; `message_start` is the previous turn's `message_end + 1`, starting from 0. Tool messages after the last turn's output belong to the last turn. `digest` comes from `turn_digests` keyed by turn, and is empty for turns Transect skips.
- `window_loader` follows the shape of `transect.scanners.loaders.digest_turns`.

- [ ] **Step 5: Run the tests and see them pass.** Then confirm the main suite still skips the file: running the Task 1 command on `tests/test_transect_tools.py` reports it as skipped.
- [ ] **Step 6: Commit:** `git commit -m "added the analyst's transect helper for long transcripts"` (stage the module, the test, `install.sh` and `uninstall.sh` by path).

### Task 4: The request field and the prompt

**Files:**
- Modify: `subagents/transcript_analyst/agent.py`, `subagents/transcript_analyst/system_prompt.py`, `.claude/docs/investigator/subagent_invocation.md` (Transcript Analyst section), `tests/test_subagent_builders.py:123`
- Test: `tests/test_analyst_prompt_builder.py`

**Interfaces:**
- Produces: `system_prompt.LONG_TRANSCRIPTS_SECTION: str` (in the base prompt, so both modes get it) and `system_prompt.LONG_TRANSCRIPTS_RULE: str` (rendered under `## Long Transcripts`).
- Consumes: the module and function names from Tasks 1–3, which the prompt names.

- [ ] **Step 1: Write the failing tests**

```python
def test_long_transcripts_defaults_to_auto(monkeypatch):
    prompt = _build(monkeypatch, **BASE_REQUEST)["prompt"]
    assert "## Long Transcripts\n\nauto" in prompt
    assert ".claude/docs/references/transect_reference.md" in prompt

@pytest.mark.parametrize("value", ["on", "off"])
def test_long_transcripts_values_render(monkeypatch, value):
    prompt = _build(monkeypatch, **BASE_REQUEST, long_transcripts=value)["prompt"]
    assert f"## Long Transcripts\n\n{value}" in prompt
    assert ("transect_reference.md" in prompt) is (value != "off")

def test_bad_long_transcripts_value_is_an_agent_error(monkeypatch):
    with pytest.raises(RuntimeError, match="long_transcripts"):
        _build(monkeypatch, **BASE_REQUEST, long_transcripts="yes")

def test_both_modes_carry_the_long_transcripts_section():
    assert LONG_TRANSCRIPTS_SECTION in SYSTEM_PROMPT and LONG_TRANSCRIPTS_SECTION in SYSTEM_PROMPT_FORENSIC
    assert "[narrowing misses]" in LONG_TRANSCRIPTS_SECTION and "[narrowing drift]" in LONG_TRANSCRIPTS_SECTION

def test_stored_grader_narrowing_overrides_the_field():
    assert "applied as built" in SYSTEM_PROMPT_FORENSIC
```

Update `tests/test_subagent_builders.py:123` so the Analyst's expected read-first list includes `f"{REFERENCES}/transect_reference.md"` (the default is `auto`).

- [ ] **Step 2: Run them and see them fail.** Task 1's command on `tests/test_analyst_prompt_builder.py tests/test_subagent_builders.py`.
- [ ] **Step 3: Implement.**
  - `agent.py` reads `data.get("long_transcripts", "auto")`, validates it, appends `## Long Transcripts\n\n<value>\n\n<LONG_TRANSCRIPTS_RULE>`, and adds the reference to `docs` unless the value is `off`.
  - `LONG_TRANSCRIPTS_SECTION` covers, briefly and pointing to the reference for mechanics:
    - the auto decision and its thresholds;
    - the isolated environment, and falling back to off when it can't be built (`on` reports the failure and stops);
    - windows of orchestrator messages only;
    - which scanner kinds are windowed, and the treatment for the others (spec §3);
    - the rule preference order;
    - the miss-rate procedure;
    - effective recall;
    - the two flags;
    - the precision audit for every windowed scanner, and mean windows per condition;
    - the Analyst drafts any phase list itself;
    - timelines for quoted episodes, and "turn T of N" in excerpts.
  - The forensic overlay gains one paragraph from spec §5. It includes the words "applied as built" for a stored grader's narrowing.
  - Document `long_transcripts` in `subagent_invocation.md`.
- [ ] **Step 4: Run them and see them pass,** including `test_every_data_key_read_by_agent_is_documented_in_invocation_reference`.
- [ ] **Step 5: Commit:** `git commit -m "added the long-transcripts option to the analyst's request and prompt"`.

### Task 5: Contract, reference and lead guides

**Files:**
- Create: `.claude/docs/references/transect_reference.md`
- Modify: `.claude/docs/contracts/analyst_interface_contract.md`, `.claude/docs/contracts/analyst_forensic_addendum.md`, `.claude/docs/investigator/orchestrator_analyst_guide.md`, `.claude/docs/investigator/diagnostician_analyst_guide.md`, `docs/subagent_internals.md`, `install.sh` and `uninstall.sh` (link and unlink the reference beside `scout_reference.md`), `CHANGELOG.md` (unreleased entry)
- Test: `tests/test_analyst_prompt_builder.py`

- [ ] **Step 1: Write the failing test**

```python
def test_contract_reference_and_guides_carry_long_transcripts():
    root = Path(__file__).resolve().parent.parent / ".claude" / "docs"
    contract = (root / "contracts" / "analyst_interface_contract.md").read_text()
    for s in ("### Long transcripts (optional)", "#### Long-transcript handling",
              "#### Narrowing miss rate", "[narrowing misses]", "[narrowing drift]", "ρ × (1 − "):
        assert s in contract
    ref = (root / "references" / "transect_reference.md").read_text()
    assert "2655747e88a53141b769755f1cbe564cd58070b9" in ref and "arXiv 2610.08364" in ref
    for guide in ("orchestrator_analyst_guide.md", "diagnostician_analyst_guide.md"):
        assert "long_transcripts" in (root / "investigator" / guide).read_text()
    assert 'link_file ".claude/docs/references/transect_reference.md"' in (root.parent.parent / "install.sh").read_text()
```

- [ ] **Step 2: Run it and see it fail.**
- [ ] **Step 3: Write the documents.**
  - **Contract:**
    - a `### Long transcripts (optional)` request field;
    - under `### Scanner definitions`, the `#### Long-transcript handling` sub-section (decision, numbers, environment pins, rule per scanner, window size);
    - under `### Validation metrics`, `#### Narrowing miss rate` (per condition and pooled, with sample sizes);
    - in `### Quantified results`, effective recall in the scanner-adjusted bound and mean windows read per condition;
    - both flags in the Summary rules.
  - **Addendum:** spec §5.
  - **Reference:**
    - the environment prefix and pin, and recording environment pins;
    - the turn numbering (0-based, orchestrator only) and how it maps to messages;
    - digest caps (tool output is off by default);
    - the helper functions with a short worked script;
    - the scan-store layout and `load(scan_location)`, never `load(parent)`;
    - merging on the identity prefix plus turn;
    - building the cheap screen as a custom layer;
    - phase specs via `transect.Spec`;
    - the timeline schema;
    - Transect's custom-UI checklist, summarised for whoever draws timelines;
    - the citation.
  - **Lead guides:** when to set `on` or `off`, and how to read the two flags.
  - **Internals:** the pin and why it is a commit; that the call log's `sitecustomize.py` reaches the isolated environment through `PYTHONPATH` (verified in Task 6).
- [ ] **Step 4: Run the test and the full main suite** (Task 1's command on `tests/`); expected: all pass, `test_transect_tools.py` skipped.
- [ ] **Step 5: Commit:** `git commit -m "documented long-transcript handling in the analyst contract, guides and a transect reference"`.

### Task 6: Smoke test on a real log

**Files:** none committed beyond a note in `docs/subagent_internals.md` if a finding needs one.

- [ ] **Step 1:** In a scratch directory, run in the isolated environment a short script that applies `structural_scan`, `episode_table`, `turn_index` and `export_timeline` to Transect's shipped `examples/logs/house_price_demo.eval` (from the cloned repo). Expected: a non-empty episode table, contiguous message ranges, and one timeline file.
- [ ] **Step 2:** Run `uv run --no-project --python 3.12 --with "<pin>" python -c "import sitecustomize; print(sitecustomize.__file__)"` with `PYTHONPATH=subagents/transcript_analyst/call_log`. Expected: the call log's `sitecustomize.py`. If it is not picked up, fix how the prompt tells the Analyst to run scripts so it is, and add a test pinning that text.
- [ ] **Step 3:** Record both outcomes in the panel. Real long logs (Louis's colleague's Control logs) stay a follow-up.
