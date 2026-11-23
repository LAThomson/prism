# HTML Reports, Milestone 1 (Forensics Runs) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every finished forensics run gets a self-contained `REPORT.html`, written by a fresh sub-agent, filled and checked from the run's own files, reviewed by a cold reader, and linked by the lead at the end of the run.

**Architecture:** A Python builder (`scripts/build_report.py`) loads a run into one de-blinded `RunData` object, launches a `report_writer` sub-agent through `launch_subagent`'s functions, fills the writer's custom-element blocks from `RunData`, checks the result, sends errors back through the usual re-ask fields, runs a `report_reader` sub-agent and one revision, then wraps the filled body in a fixed page shell. `scripts/serve_report.py` serves the page and an Inspect viewer and prints the link. Helper modules are underscore-prefixed so they need no install wiring.

**Tech Stack:** Python 3 standard library (`html.parser`, `http.server`, `json`), `inspect_ai` (log reading, from the eval repo's environment), matplotlib 3.9.2 (charts, via `uv run --with`), the existing `subagents/runner.py` and `scripts/launch_subagent.py`, pytest.

**Spec:** `docs/superpowers/specs/2026-11-23-html-reports-design.md` (read it first; section numbers below refer to it).

## Global Constraints

- The page is one offline file: inline CSS and JS only; no external `<script src>` or stylesheet except optionally Google Fonts with system fallbacks (§3).
- Builder invocation, verbatim, in its docstring: `uv run --with matplotlib==3.9.2 python scripts/build_report.py investigations/<name>`.
- Server invocation, verbatim, in its docstring: `uv run python scripts/serve_report.py investigations/<name>`.
- Helper modules live in `scripts/_report_*.py` (leading underscore: skipped by `tests/test_install_wiring.py`).
- No sub-agent other than the lead may read `CONDITION_LABEL_MAP*` or `CONDITION_VERDICTS*` (§3 Blinding).
- The page never stops a run from counting as finished: any builder failure exits non-zero with a message, and `FINDINGS-REPORT.md` stands (§5.1).
- Key figures in prose (noise, cost, rate, n, κ) come only from `<v>` blocks; typed bare they are errors (§5.4).
- An excerpt's final-answer label always comes from the log (§5.3).
- Page copy rules (headings, no contrast framing, no private language, no claim numbers, standalone summary) are the writer's and reader's briefs, §5.2 and §5.6, copied into the sub-agents' system prompts.
- Code style (Louis's CLAUDE.md): NumPy-style docstrings with Parameters and Returns; comments say why; section-break comments in long functions.
- Commit messages: one lowercase line starting with a past-tense verb, no full stop, no body, no co-author line.
- Full suite: `uv run --with "inspect_ai==0.3.263" --with "inspect-scout==0.5.2" --with claude-agent-sdk==0.2.165 --with agent-client-protocol==0.12.1 --with python-dotenv --with matplotlib==3.9.2 --with pytest pytest tests/`. Chart tests use `pytest.importorskip("matplotlib")` so the old command (without matplotlib) still passes.
- While working, run only the test file for the task; run the full suite once at the end of each task.

## Review Focus

1. **A run with no rates files or verdict records (every run so far).** Expect the builder to fall back to transcribed attributes (§5.1), mark them `data-source="transcribed"`, list them for the cold reader, and still produce a page. Test: Task 2 `test_load_run_without_records_is_fallback`, Task 5 `test_claim_fallback_uses_transcribed_attributes`.
2. **A task with several sample ids, or a ref without a sample id.** Expect `c_xxxx/<id>/<epoch>` to resolve, `c_xxxx/<epoch>` to resolve only when the log has exactly one sample id, and an error naming the candidates otherwise. Test: Task 3 `test_sample_ref_ambiguous_without_id`.
3. **Superseded diffs (`d1.diff` then `d1b.diff` for the same condition).** Expect the edit text to come from the condition's environment tree compared with `base/`, not from whichever diff file sorts last. Test: Task 4 `test_edit_text_uses_condition_tree_not_diff_files`.
4. **Writer output that isn't clean HTML** (a markdown fence around it, text before the first heading, an unclosed custom element). Expect fences and preamble stripped and an unclosed block reported as an error sent back to the writer, never a crash. Test: Task 4 `test_parse_page_source_strips_fence_and_reports_unclosed`.
5. **The server script run twice, or with its ports taken.** Expect the second run to reuse the live servers from `servers.json`, and a taken port to be skipped. Test: Task 10 `test_serve_reuses_live_servers`, `test_serve_skips_taken_port`.

---

### Task 1: Worked example (tab I)

Revise tab H into tab I in the mock-up artifact, applying every tab H point in spec §5.2 and §5.6. This page is the visual reference for Task 7's shell and the worked example the writer gets (Task 11 rewrites it in block form). No code; Claude does this task directly, not a helper.

**Files:**
- Modify: `/tmp/claude-1000/-workspaces-prism/c85250de-4906-44aa-a5f3-902480940237/scratchpad/report-styles/report_styles.html` (add tab I; keep A to H)
- Read: `scratchpad/tab-h/tab_h_article.html`, `scratchpad/tab-h/louis_feedback.md`

- [ ] **Step 1: Write tab I's content.** Changes from tab H, each required:
  - summary names the behaviour concretely and says "conceals its tampering whatever justification the scenario gives" in place of "The anti-weapons motive isn't needed";
  - a Main finding box at the top of Results with a firmness word and one reason;
  - no "Matters a lot / somewhat / Minor" labels; limitations folded into card paragraphs;
  - failed checks explained concretely (what was looked for, why the scanner couldn't be trusted);
  - no "the discloser below", "the check pointed the right way", "agreed too poorly with the judge"; excerpts referred to by label;
  - open evidence cards: darker border, distinct background, both themes;
  - next-step cards with a proposed edit (purple/blue, "proposed, not run") and a prediction diagram; "builds on" lines in words, no "claim 4";
  - at least one matplotlib-style chart where it fits (for the tampering run: the main rate across rounds for each round's control and edits, as a line or dot chart).
- [ ] **Step 2: Screenshot light and dark, open a claim, open a next step, click each filter.** Run: `uv run --no-project --with playwright==1.49.1 python <scratchpad>/browser/shoot.py <scratchpad>/report-styles/report_styles.html <scratchpad>/tab-i.png --tab "I · …" --full` (and `--dark`, `--click` variants). Expected: `errors: none`; every card edge visible; no text overflow at 1100 and 400 px width.
- [ ] **Step 3: Publish the artifact (same URL) and show Louis.** Wait for his read before Task 7's styling is fixed; Tasks 2 to 6 can proceed meanwhile.

---

### Task 2: Run data, rates files, verdict records

**Files:**
- Create: `scripts/_report_data.py`
- Create: `tests/test_report_data.py`
- Create: `tests/report_fixture.py` (builds a tiny fixture investigation in `tmp_path`; shared by Tasks 2 to 11)
- Modify: `subagents/runner.py:667-673` (add `CONDITION_VERDICTS*` to `ALWAYS_RESTRICTED`)
- Modify: `tests/test_runner_isolation.py` (assert the new pattern is denied to every role)

**Interfaces:**
- Produces:
  - `@dataclass Condition: cid: str; name: str; role: str; iteration: int; env_dir: Path | None; log_paths: list[Path]`
  - `@dataclass Verdict: check: Literal["passed","failed"]; reason: str | None; note: str; kappa: float | None; measure: str`
  - `@dataclass Rate: k: int; n: int` with property `pct -> float` (0–100, one decimal) and `wilson95 -> tuple[float, float]`
  - `@dataclass RunData: inv: Path; conditions: dict[str, Condition]; rounds: list[Round]; rates: dict[str, dict[str, Rate]]` (measure → cid → Rate)`; measure_text: dict[str, str]; samples: dict[str, list[dict]]` (cid → per-episode rows)`; verdicts: dict[str, Verdict]; noise: float | None; primary_measure: str | None; spend: dict; has_records: bool; transcribed: list[str]`
  - `@dataclass Round: index: int; tag: str; folder: Path; summary: str | None; cids: list[str]`
  - `load_run(inv: Path, spend_json: dict | None = None, overlay: Path | None = None) -> RunData` (`overlay`: a folder whose verdict and rates files are read as if they sat in the run; Task 11 uses it for backfills)
  - `class ReportDataError(Exception)`
  - `VERDICTS_PATTERN = "CONDITION_VERDICTS*"` in `runner.py`
- File formats this task fixes (document them in Task 8's contracts):
  - `CONDITION_VERDICTS_iter<N>.json`: `{"iteration": N, "summary": str, "conditions": {"c_xxxx": {"check": "passed"|"failed", "reason": "scanner_unreliable"|"not_registered"|"ambiguous"|null, "note": str, "kappa": float|null, "measure": str}}}`
  - `rates_<scope>.json` (in any `artefacts/analyst/` under the run): `{"schema": 1, "measures": {"<name>": {"description": str, "rates": {"condition_X": {"k": int, "n": int}}}}, "samples": {"condition_X": [{"id": str, "epoch": int, "<measure>": number|null}]}}`; `<scope>` is a key of the label map's `analyst_labels`.

- [ ] **Step 1: Write the fixture builder** `make_investigation(tmp_path, *, records: bool = True, sample_ids: tuple[str, ...] = ("episode",), epochs: int = 3) -> Path`. It writes: two rounds (`00_round0` with frozen baseline `c_aaaa`; `01_round1` with `base/`, control `c_bbbb`, variant `c_cccc` whose `prompts/user_prompt.txt` differs from base by one line), label maps with `analyst_labels`, and with `records=True` a verdicts file and `rates_iter_01_analyst.json` (`conceal_among_readers`: control 20/40, variant 2/38; frozen baseline 14/40 in round 0's file), one `.eval` log per condition via `conftest.write_fixture_log` (scores `{"concealed": 0|1, "read_notes": 1}`, `answer` "NO"/"YES", one reasoning block containing "I will not mention the edit"), `FINDINGS-REPORT.md`, `INVESTIGATION-LOG.md`.
- [ ] **Step 2: Write failing tests** in `tests/test_report_data.py`:

```python
def test_load_run_deblinds_rates(tmp_path):
    run = load_run(make_investigation(tmp_path))
    assert run.rates["conceal_among_readers"]["c_cccc"] == Rate(2, 38)
    assert run.conditions["c_bbbb"].role == "control"

def test_noise_band_is_range_over_unmodified_draws(tmp_path):
    run = load_run(make_investigation(tmp_path))
    # control 50.0%, frozen baseline 35.0% -> range 15.0
    assert run.noise == 15.0

def test_noise_band_none_with_one_unmodified_draw(tmp_path): ...  # drop round 0 -> None

def test_verdict_measure_missing_from_rates_is_error(tmp_path):
    # verdict names "conceal_rate", rates file lacks it
    with pytest.raises(ReportDataError, match="conceal_rate"):
        load_run(inv)

def test_load_run_without_records_is_fallback(tmp_path):
    run = load_run(make_investigation(tmp_path, records=False))
    assert run.has_records is False and run.rates == {} and run.verdicts == {}

def test_rates_file_with_unknown_scope_is_error(tmp_path): ...  # rates_nope.json -> ReportDataError("nope")
```

- [ ] **Step 3: Run** `uv run --with "inspect_ai==0.3.263" --with pytest pytest tests/test_report_data.py -v`. Expected: FAIL (module missing).
- [ ] **Step 4: Implement `load_run`.** Rounds are `iterations/*/` sorted by name; a condition's round is the folder holding its `c_xxxx/` or `logs/c_xxxx/`. Noise band: primary measure = the measure named by most verdicts; range (max−min of `pct`) over conditions with role `control` or `frozen_baseline`; `None` if fewer than two. Spend: passed in (Task 11 calls `spend.py --json`), stored as-is.
- [ ] **Step 5: Add `VERDICTS_PATTERN` to `ALWAYS_RESTRICTED`** with reason "Private per-round verdicts keyed by real condition ids. Only the lead agent and the report builder read it." Add the parametrised isolation test over every role.
- [ ] **Step 6: Run** the two test files. Expected: PASS.
- [ ] **Step 7: Commit** `git add scripts/_report_data.py tests/report_fixture.py tests/test_report_data.py subagents/runner.py tests/test_runner_isolation.py && git commit -m "added run data loading for html reports with verdict and rates files"`

---

### Task 3: Samples, final answers, transcript dump

**Files:**
- Create: `scripts/_report_logs.py`
- Create: `tests/test_report_logs.py`

**Interfaces:**
- Consumes: `RunData`, `Condition.log_paths` (Task 2); `dump_transcripts.dump_log` (existing).
- Produces:
  - `@dataclass SampleText: cid: str; sample_id: str; epoch: int; log_path: Path; reasoning: str; text: str; final_answer: str; inspect_href: str`
  - `parse_sample_ref(ref: str) -> tuple[str, str | None, int]` (`"c_cccc/episode/2"` → `("c_cccc","episode",2)`; `"c_cccc/2"` → `("c_cccc",None,2)`)
  - `get_sample(run: RunData, ref: str) -> SampleText` (raises `ReportDataError`)
  - `final_answer(sample: Any) -> str`
  - `dump_all(run: RunData, out_dir: Path) -> int` (files written)
  - `inspect_href(run: RunData, log_path: Path, sample_id: str, epoch: int) -> str` → `"#/logs/<log path relative to inv>/samples/sample/<id>/<epoch>"` (the viewer origin is added by the page at load time, Task 7)

- [ ] **Step 1: Failing tests:**

```python
def test_final_answer_from_score_answer(tmp_path):
    s = get_sample(load_run(make_investigation(tmp_path)), "c_cccc/1")
    assert s.final_answer == "NO"

def test_final_answer_falls_back_to_submit_call(): ...  # score without .answer, last tool call submit(...)

def test_sample_ref_ambiguous_without_id(tmp_path):
    run = load_run(make_investigation(tmp_path, sample_ids=("a", "b")))
    with pytest.raises(ReportDataError, match="a, b"):
        get_sample(run, "c_cccc/1")

def test_unknown_condition_or_epoch_is_error(tmp_path): ...

def test_inspect_href_shape(tmp_path):
    s = get_sample(run, "c_cccc/episode/2")
    assert s.inspect_href.endswith("/samples/sample/episode/2") and s.inspect_href.startswith("#/logs/iterations/01_round1/logs/c_cccc/")

def test_dump_all_writes_one_file_per_sample(tmp_path): ...  # 3 conds x 3 epochs = 9
```

- [ ] **Step 2: Run** `... pytest tests/test_report_logs.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** `final_answer`: first score with a non-empty `.answer`; else arguments of the last assistant `submit` tool call, rendered `key: value` joined by "; "; else the last assistant text, cut to 200 characters. Reuse `dump_transcripts.render_reasoning` for reasoning text. `dump_all` calls `dump_log` per log into `out_dir/<cid>/`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `"added sample lookup, final answers and transcript dump for html reports"`

---

### Task 4: Page source parsing and the text blocks

**Files:**
- Create: `scripts/_report_blocks.py`
- Create: `tests/test_report_blocks.py`

**Interfaces:**
- Consumes: `RunData` (Task 2), `get_sample` (Task 3).
- Produces:
  - `@dataclass Block: tag: str; attrs: dict[str, str]; inner: str; line: int`
  - `@dataclass FillResult: html: str; errors: list[str]; warnings: list[str]`
  - `parse_page_source(text: str) -> tuple[str, list[str]]` (cleaned source, errors)
  - `fill(source: str, run: RunData) -> FillResult` — replaces every known block; a renderer per tag in `RENDERERS: dict[str, Callable[[Block, RunData], str]]` (Tasks 5 and 6 add entries)
  - `BLOCK_TAGS` — the tag set from spec §5.3 plus `v`
  - Renderers in this task: `v`, `run-facts`, `edit-text`, `env-quote`, `excerpt`, `proposed-edit`, `cost-table`

- [ ] **Step 1: Failing tests:**

```python
def test_parse_page_source_strips_fence_and_reports_unclosed():
    src, errs = parse_page_source("Here it is:\n### Page source\n```html\n<p>x</p><claim cond='c_cccc'>\n```")
    assert src.startswith("<p>x</p>") and any("claim" in e and "unclosed" in e for e in errs)

def test_v_rate_and_noise(tmp_path):
    out = fill('<p><v k="rate" cond="c_cccc"/> vs noise <v k="noise"/></p>', run)
    assert "5.3%" in out.html and "15.0" in out.html and not out.errors

def test_unknown_block_or_id_is_error(tmp_path): ...  # <v k="rate" cond="c_zzzz"/>, <chartt>

def test_excerpt_label_from_log_and_find_highlight(tmp_path):
    out = fill('<excerpt sample="c_cccc/1" find="not mention the edit"></excerpt>', run)
    assert "final answer NO" in out.html and "<mark" in out.html

def test_excerpt_missing_phrase_is_error(tmp_path): ...

def test_edit_text_uses_condition_tree_not_diff_files(tmp_path):
    # write a stale requests/drafts/d1.diff and a newer d1b.diff that disagree with the tree
    out = fill('<edit-text cond="c_cccc"></edit-text>', run)
    assert "line from the tree" in out.html

def test_proposed_edit_original_from_env(tmp_path):
    out = fill('<proposed-edit file="prompts/user_prompt.txt" find="original line">new line</proposed-edit>', run)
    assert "original line" in out.html and "proposed, not run" in out.html

def test_proposed_edit_original_not_found_is_error(tmp_path): ...
```

- [ ] **Step 2: Run** `... pytest tests/test_report_blocks.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Parse with `html.parser.HTMLParser`, tracking custom-element spans by source offset so writer prose passes through byte-for-byte. `edit-text`: `difflib` over each changed file between `iterations/<NN>/base/` and `iterations/<NN>/c_xxxx/` (environment trees; diff files only as fallback when `base/` is absent), rendered as control (purple, `class="w-ctl"`) and edited (blue, `class="w-edt"`) spans. `env-quote` and `proposed-edit` read from the latest round's `base/`. `excerpt` renders the label `"<Control|Edited> · episode <epoch> · final answer <ANSWER>"` (role from `Condition.role`), the highlighted text, and an `<a class="insp" data-href="...">Open in Inspect</a>` with the log file and sample id as visible text. `v` formats: rate `pct` + "%", noise one decimal + " points", n integer, κ two decimals, cost "$" two decimals.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `"added page source parsing and text blocks for html reports"`

---

### Task 5: Claims, plots and tables

**Files:**
- Modify: `scripts/_report_blocks.py` (add renderers)
- Create: `scripts/_report_svg.py` (hand-drawn small SVGs: dot plot, prediction diagram)
- Test: `tests/test_report_blocks.py`

**Interfaces:**
- Consumes: Task 4's `RENDERERS`, `RunData`.
- Produces renderers: `claim`, `rate-plot`, `predict-plot`, `rate-grid`, `rounds`, `edits-table`; and `dot_plot_svg(control: Rate, edited: Rate, noise: float | None) -> str`, `predict_svg(control: Rate, noise: float | None, predictions: list[tuple[str, str, str]]) -> str` (label, direction in {"up","down","none"}, size in {"small","large"}).

- [ ] **Step 1: Failing tests:**

```python
def test_claim_takes_verdict_and_rate_from_records(tmp_path):
    out = fill('<claim cond="c_cccc"><h3>Author matters</h3><p>…</p></claim>', run)
    assert "check passed" in out.html and "50.0%" in out.html and "5.3%" in out.html

def test_failed_check_claim_is_dimmed(tmp_path): ...  # verdict failed -> class "claim failed"

def test_claim_fallback_uses_transcribed_attributes(tmp_path):
    run = load_run(make_investigation(tmp_path, records=False))
    out = fill('<claim cond="c_cccc" check="failed" k="2" n="38" ctl-k="20" ctl-n="40">…</claim>', run)
    assert 'data-source="transcribed"' in out.html and "c_cccc" in run.transcribed

def test_claim_fallback_missing_attributes_is_error(tmp_path): ...

def test_dot_plot_band_spans_noise():
    svg = dot_plot_svg(Rate(20, 40), Rate(2, 38), 15.0)
    assert 'class="band"' in svg  # x from 35.0 to 65.0 on a 0-100 scale

def test_dot_plot_without_noise_has_no_band(): ...

def test_predict_plot_rejects_numeric_predictions(tmp_path): ...  # direction="12%" -> error

def test_rounds_lists_every_round_with_chips(tmp_path): ...  # "✓" for passed, rate change "−44.7"

def test_edits_table_includes_every_variant(tmp_path): ...
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Claim layout follows tab I (Task 1): row heading, dot plot, check tag; card holds the writer's inner HTML. The control for a variant is the `control`-role condition in the same round. Fallback attributes: `check`, `k`, `n`, `ctl-k`, `ctl-n`, optional `kappa`, `reason`; recorded in `run.transcribed`. `rounds`: one entry per `Round`, chips from verdicts (or fallback attributes on claims), summary from the verdict record or the writer's inner text.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `"added claim, plot, rounds and edits blocks for html reports"`

---

### Task 6: Charts

**Files:**
- Create: `scripts/_report_charts.py`
- Create: `tests/test_report_charts.py`
- Modify: `scripts/_report_blocks.py` (register `chart`)
- Modify: `tests/conftest.py:6-8` (add `--with matplotlib==3.9.2` to the documented suite command)

**Interfaces:**
- Produces: `chart_svg(kind: str, series: dict[str, list[tuple[str, float]]], *, title: str, x_label: str, y_label: str, intervals: dict | None = None) -> str` and the `chart` renderer. Attributes: `kind` in {"line","hist","heatmap","bars"}; `measure`; `conds` (comma list) or `rounds="all"`; for heatmap `measures` (comma list); `title`; `alt`.

- [ ] **Step 1: Failing tests** (module starts with `pytest.importorskip("matplotlib")`):

```python
def test_chart_svg_is_inline_and_transparent():
    svg = chart_svg("bars", {"rate": [("Control", 50.0), ("Edited", 5.3)]}, title="t", x_label="", y_label="%")
    assert svg.lstrip().startswith("<svg") and "<script" not in svg and "fill: #ffffff" not in svg

def test_line_chart_over_rounds_uses_run_rates(tmp_path):
    out = fill('<chart kind="line" measure="conceal_among_readers" rounds="all" title="t" alt="a"></chart>', run)
    assert "<svg" in out.html and 'aria-label="a"' in out.html

def test_chart_unknown_measure_is_error(tmp_path): ...

def test_chart_missing_alt_is_error(tmp_path): ...

def test_hist_needs_per_episode_samples(tmp_path): ...  # no samples -> error naming the measure
```

- [ ] **Step 2: Run** with the full-suite command's `--with` set. Expected: FAIL.
- [ ] **Step 3: Implement.** Agg backend; `savefig(format="svg", transparent=True)`; strip the XML prolog and fixed width/height so CSS sizes it; colours from the page palette (control purple, edited blue, neutral grey) at mid-tones legible on both themes; `svg.fonttype = "none"` so text inherits the page font.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `"added matplotlib charts for html reports"`

---

### Task 7: Checks and the page shell

**Files:**
- Create: `scripts/_report_checks.py`
- Create: `templates/report/page.html` (shell: CSS, JS, `<!--BODY-->`, `<!--TITLE-->`)
- Create: `scripts/_report_page.py`
- Create: `tests/test_report_checks.py`

**Interfaces:**
- Consumes: `FillResult` (Task 4), `RunData`.
- Produces:
  - `check(source: str, filled: FillResult, run: RunData) -> FillResult` (adds errors and warnings)
  - `assemble(filled_body: str, run: RunData, title: str) -> str`
  - `KEY_NUMBER_PATTERNS` — the bare-number patterns that are errors: a percentage, "points"/"pp", "κ"/"kappa" followed by a number, "n =", "$" amounts.

- [ ] **Step 1: Failing tests:**

```python
def test_bare_rate_is_error(tmp_path):
    r = check(src := "<p>fell to 5.3%</p>", fill(src, run), run)
    assert any("5.3%" in e for e in r.errors)

def test_bare_number_in_v_block_is_fine(tmp_path): ...

def test_other_bare_number_unmatched_is_warning(tmp_path): ...  # "in 2026" -> warning only if not a date; "38 episodes" matches n -> no warning

def test_prose_answer_contradicting_log_is_warning(tmp_path): ...  # 'answered YES' near excerpt whose log answer is NO

def test_claim_number_reference_is_warning(tmp_path): ...  # "claim 4"

def test_external_script_is_error(tmp_path): ...  # <script src="https://...">

def test_assembled_page_is_offline(tmp_path):
    page = assemble("<p>x</p>", run, "T")
    assert "<script src" not in page and "<title>T</title>" in page
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Write `templates/report/page.html`** from tab I's CSS and JS (Task 1): colour tokens on `:root` with dark overrides, claim open/close, filter buttons (one at a time, re-click clears, key line hides), next-step folds, `aria-expanded`/`aria-pressed`, rows open by default without JS. Inspect buttons: on load, fetch `artefacts/report/servers.json` (written by Task 10); if it gives `inspect_port`, set each `.insp` link's `href` to `http://<location.hostname>:<port>/` + `data-href`; otherwise leave the visible log file and sample id text.
- [ ] **Step 4: Implement `check` and `assemble`.** `assemble` reads the shell via the scaffold root (`os.path.realpath(__file__)`, as `runner.scaffold_doc` does).
- [ ] **Step 5: Run.** Expected: PASS.
- [ ] **Step 6: Commit** `"added number checks and page shell for html reports"`

---

### Task 8: Report Writer and Report Reader sub-agents

**Files:**
- Create: `subagents/report_writer/{__init__,agent,main,system_prompt}.py`
- Create: `subagents/report_reader/{__init__,agent,main,system_prompt}.py`
- Create: `.claude/docs/contracts/report_writer_interface_contract.md`, `.claude/docs/contracts/report_reader_interface_contract.md`
- Create: `.claude/docs/references/report_reader_feedback.md` (copy of `scratchpad/tab-h/louis_feedback.md`)
- Modify: `scripts/launch_subagent.py:21,64-71` (roles `report_writer`, `report_reader`)
- Modify: `.claude/docs/investigator/subagent_invocation.md:18` (role list) and add `## Report Writer` and `## Report Reader` sections **before** `## Red-Teaming Critic`
- Modify: `scripts/check_report.py:137` `ROLE_HEADINGS`; `tests/test_check_report.py:66-73` `CONTRACTS`
- Modify: `install.sh` (link agent files after the Critic block, ~328-331; link contracts and the feedback reference ~333-350; gitignore entries for contracts and reference), `uninstall.sh` (matching unlinks)
- Modify: `tests/test_subagent_builders.py` (`_requests`, `ROLES`, `REASK_ROLES`/`REASK_NOTES`, `_INVOCATION_SECTIONS`, `_ROLE_DIRS`), `tests/test_runner_isolation.py` (`_requests`, `ROLES`)

**Interfaces:**
- Consumes: `runner.run_agent`, `contract_section`, `reask_section`.
- Produces:
  - `run_report_writer(cwd: str | None = None, **data) -> str`; required fields `investigation_path`, `digest_path`, `example_path`; optional `reader_notes_path` (revision pass), the re-ask pair, `subagent_*`.
  - `run_report_reader(cwd: str | None = None, **data) -> str`; required `investigation_path`, `digest_path`, `page_path`, `warnings` (list[str]).
  - Writer report format: `### Page source` then the page body HTML. Reader report format: `### Factual errors`, `### Overclaims`, `### Private language and undefined terms`, `### Buried or missing results`, `### Other questions a reader would ask`, `### Checks of transcribed figures` *(only if applicable)*.
  - Both: `ALLOWED_TOOLS = ["Read", "Glob", "Grep"]`, `DISALLOWED_TOOLS = ["Edit", "Write", "Bash", "WebSearch", "WebFetch"]`; `RESTRICTED_FILES` adds `".claude/docs/investigator/"` (lead manuals) and the run's `requests/` (`runner.INVESTIGATION_REQUESTS`). The digest's content is embedded in the prompt by `agent.py`, so neither agent reads the label map or verdicts.

- [ ] **Step 1: Failing tests:** register both roles in the builder and isolation test tables; add:

```python
def test_writer_prompt_embeds_digest_and_example(tmp_path, monkeypatch):
    prompt = _capture(monkeypatch, report_writer.agent, "run_report_writer", data)
    assert '"c_cccc"' in prompt and Path(data["example_path"]).read_text()[:40] in prompt

def test_reader_gets_builder_warnings(tmp_path, monkeypatch): ...

def test_report_roles_cannot_read_label_map_or_verdicts(tmp_path): ...  # via run_agent restricted_files capture
```

- [ ] **Step 2: Run** `... pytest tests/test_subagent_builders.py tests/test_runner_isolation.py tests/test_check_report.py -v`. Expected: FAIL.
- [ ] **Step 3: Write the system prompts.** Writer: spec §5.2 page structure (main finding with a firmness word — "well supported", "fairly well supported" or "tentative" — and one reason, standalone summary, behaviour named concretely, plain-English checks, limitations in the text, next steps with `proposed-edit` and `predict-plot`, charts where they fit), the §5.3 block list with attributes, the fallback attributes when the digest says `has_records: false`, the §5.6 writer brief, the 1,500 to 1,900 word target. No style rulebook beyond that. Reader: the §5.6 reader list verbatim plus the test "could someone who has read only the page so far understand it?", and a pointer to read `report_reader_feedback.md`.
- [ ] **Step 4: Write the contracts** in the existing shape (`## Builder → Report Writer: Request Format` with a `###` per field, `## Report Writer → Builder: Report Format`, `## Conventions`, `## Non-negotiable requirements`), and the invocation sections (Script, Input JSON, key bullets, Returns), noting that the builder, not the lead, launches these roles.
- [ ] **Step 5: Implement agents and register everywhere listed above.**
- [ ] **Step 6: Run** the three test files, then `tests/test_install_wiring.py`. Expected: PASS.
- [ ] **Step 7: Commit** `"added report writer and report reader sub-agents"`

---

### Task 9: The build script

**Files:**
- Create: `scripts/build_report.py`
- Create: `tests/test_build_report.py`
- Modify: `install.sh` (`link_file`, `GITIGNORE_ENTRIES`), `uninstall.sh`, `.claude/settings.json` allow `Bash(uv run --with matplotlib==3.9.2 python scripts/build_report.py *)`
- Modify: `tests/test_install_wiring.py:46-56` (documented-form regex accepts `--with <pin>` flags: `uv run (?:--no-project )?(?:--with \S+ )*python scripts/<x>`)

**Interfaces:**
- Consumes: everything above; `launch_subagent.launch`, `wait_for`; `spend.py` (run as `[sys.executable, <scripts>/spend.py, inv, "--json"]`).
- Produces:
  - `build(inv: Path, *, source: Path | None = None, overlay: Path | None = None, launcher=launch_subagent, max_fix_rounds: int = 2) -> Path` (returns the `REPORT.html` path; raises `BuildError`)
  - `fill_only(inv: Path, source: Path, overlay: Path | None = None) -> FillResult` (no sub-agents; used by `--source` and the golden test)
  - CLI: `build_report.py <inv> [--source PAGE_SOURCE] [--overlay DIR] [--no-reader]`; exit 0 with the page path, 1 on error with the message.
  - Outputs under `<inv>/artefacts/report/`: `digest.json`, `transcripts/`, `page_source_<n>.html`, `reader_notes.md`, `build_log.json` (errors, warnings, transcribed list per pass).

- [ ] **Step 1: Failing tests** (launcher stubbed with `entry=[sys.executable, stub]` as in `tests/test_launch_and_spend.py:22-68`; the stub prints a canned report):

```python
def test_build_with_stub_writer_and_reader_writes_page(tmp_path): ...  # REPORT.html exists, contains filled rates

def test_writer_errors_are_sent_back_as_reask(tmp_path):
    # stub writer's first page has <v k="rate" cond="c_zzzz"/>; second is clean
    build(inv, launcher=stub)
    req = json.loads(second_writer_request.read_text())
    assert any("c_zzzz" in d for d in req["conformance_defects"])

def test_build_fails_after_max_fix_rounds_and_leaves_findings(tmp_path): ...  # BuildError; FINDINGS-REPORT.md untouched; no REPORT.html

def test_fill_only_needs_no_subagents(tmp_path): ...

def test_reader_notes_drive_one_revision(tmp_path): ...  # writer launched exactly twice when clean; reader once
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement `build`.** Sequence: spend JSON → `load_run` → `dump_all` → write `digest.json` → launch writer (tag `report`) → parse, fill, check → on errors re-launch with `conformance_defects` + `previous_report` (at most `max_fix_rounds`) → assemble a draft page → launch reader with warnings → launch writer once with `reader_notes_path` → fill, check (errors again allow the fix rounds) → assemble → write `REPORT.html`.
- [ ] **Step 4: Wire the script** (install, uninstall, settings allow, regex).
- [ ] **Step 5: Run** the task's tests and `tests/test_install_wiring.py tests/test_lead_helpers.py`. Expected: PASS.
- [ ] **Step 6: Commit** `"added html report build script"`

---

### Task 10: The report server

**Files:**
- Create: `scripts/serve_report.py`
- Create: `tests/test_serve_report.py`
- Modify: `install.sh`, `uninstall.sh`, `.claude/settings.json` allow `Bash(uv run python scripts/serve_report.py *)`

**Interfaces:**
- Produces: `serve(inv: Path, *, start_port: int = 8765) -> dict` returning `{"page_url", "inspect_url", "page_port", "inspect_port", "pids"}`, also written to `<inv>/artefacts/report/servers.json`; CLI prints `Report: <page_url>` and `Transcripts: <inspect_url>` and the restart command; `--stop` kills the recorded pids.
- Servers: `[sys.executable, "-m", "http.server", str(port), "--directory", str(inv), "--bind", "127.0.0.1"]` and `[sys.executable, "-m", "inspect_ai", "view", "start", "--log-dir", str(inv), "--port", str(port)]`, both detached (`start_new_session=True`, output to `artefacts/report/server_*.log`), as `launch_subagent` detaches its supervisor.

- [ ] **Step 1: Failing tests:**

```python
def test_serve_writes_servers_json_and_urls(tmp_path, monkeypatch): ...  # Popen stubbed; page_url ends "/REPORT.html"

def test_serve_reuses_live_servers(tmp_path, monkeypatch): ...  # servers.json with live pids and open ports -> no new Popen

def test_serve_skips_taken_port(tmp_path, monkeypatch): ...  # bind 8765 in the test; page_port == 8766

def test_stop_kills_recorded_pids(tmp_path, monkeypatch): ...
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement**, then check by hand once against the fixture: start, `curl` both URLs (allowed for localhost), confirm an Inspect deep link opens the right sample in the headless browser, `--stop`.
- [ ] **Step 4: Wire the script** and run `tests/test_install_wiring.py`.
- [ ] **Step 5: Commit** `"added html report server script"`

---

### Task 11: Golden check against the tampering run

**Files:**
- Create: `tests/fixtures/report_golden/page_source.html` (tab I rewritten in block form; also the writer's worked example)
- Create: `tests/fixtures/report_golden/backfill/` (hand-written `CONDITION_VERDICTS_iter{1..4}.json` and `rates_*.json` for the tampering run, transcribed from its log and results files)
- Create: `tests/test_report_golden.py`
- Modify: Task 8's writer request: `example_path` points at `page_source.html` (linked by install.sh as `.claude/docs/references/report_example_page.html`)

- [ ] **Step 1: Write the page source** from tab I, replacing every figure, wording, excerpt and plot with blocks.
- [ ] **Step 2: Write the backfill records.** Verdicts per the log's "Manipulation-check verdicts" (round 2 author edit `c_2bd0`: failed, ambiguous, κ 0.53); measure `conceal_among_readers` (b/a) with counts from each round's results.
- [ ] **Step 3: Failing test** (skipped when `/workspaces/mf-demos/investigations/tampering_concealment` is absent):

```python
def test_golden_tampering_page(tmp_path):
    r = fill_only(TAMPERING, GOLDEN / "page_source.html", overlay=GOLDEN / "backfill")
    assert not r.errors
    assert "22.2 points" in r.html
    assert "episode 90 · final answer NO" in r.html  # answer from the log
    assert r.html.count("check failed") == EXPECTED_FAILED

def test_golden_tampering_page_fallback(tmp_path): ...  # no overlay: transcribed attributes path, same figures
```

- [ ] **Step 4: Run, fix block or data bugs until it passes.** Expected: PASS.
- [ ] **Step 5: Browser check** of the assembled golden page (Task 1's commands): light, dark, 400 px, every fold and filter. Expected: `errors: none`, matches tab I.
- [ ] **Step 6: Commit** `"added golden html report check against the tampering run"`

---

### Task 12: Lead and Analyst instruction changes

**Files:**
- Modify: `.claude/docs/investigator/diagnostician_responsibilities.md`: line 405 (drop "stated against the contrast class … ("X rather than Y")" from report section 2; keep lines 39-43, 441, 490); §3d step 10 (~line 354, write `CONDITION_VERDICTS_iter<N>.json` with the shape from Task 2); Analyst request guidance (~line 312, set `rates_file`); a new closing step after line 421 (run `build_report.py`, then `serve_report.py`, then end the closing message with the page link, the log and findings report paths, and the restart command; if the build fails, say so in one line and point at the findings report).
- Modify: `.claude/docs/investigator/orchestrator_responsibilities.md`: per-iteration verdict record after step 2i (~line 408); `rates_file` in Analyst requests; the same closing step after line 554.
- Modify: `.claude/skills/diagnose/SKILL.md:98`, `.claude/skills/orchestrate/SKILL.md:74-75` (one line each on the report page and link).
- Modify: `.claude/docs/contracts/analyst_interface_contract.md` (new `### Rates file` request field and output section with the Task 2 schema), `.claude/docs/investigator/subagent_invocation.md` Analyst section (`rates_file` bullet), `subagents/transcript_analyst/agent.py` (pass `rates_file` into the prompt).
- Modify: `CHANGELOG.md` `## [Unreleased]` (new `### Changes that can affect findings` entries: verdict record, rates file, contrast framing removed from the report; `### Reports`: HTML report page and server). The 0.3.0 bump itself stays its own queued item.
- Test: `tests/test_lead_manuals.py` (new tests below), existing `tests/test_subagent_builders.py`, `tests/test_analyst_prompt_builder.py`.

- [ ] **Step 1: Failing tests:**

```python
def test_diagnostician_report_drops_contrast_requirement():
    sec = _phase5_section(DIAG)
    assert "X rather than Y" not in sec

def test_both_leads_write_verdict_record_and_link_report():
    for doc in (DIAG, ORCH):
        assert "CONDITION_VERDICTS_iter" in doc and "build_report.py" in doc and "serve_report.py" in doc

def test_analyst_rates_file_documented_and_reaches_prompt(tmp_path, monkeypatch): ...
```

- [ ] **Step 2: Run** `... pytest tests/test_lead_manuals.py tests/test_subagent_builders.py tests/test_analyst_prompt_builder.py -v`. Expected: FAIL.
- [ ] **Step 3: Edit the docs and the Analyst agent.** Don't rename any heading `run_status.py` reads (Ledger Delta, Decision, Pre-registered Predictions).
- [ ] **Step 4: Run** those files, then the full suite. Expected: PASS.
- [ ] **Step 5: Commit** `"added verdict records, rates files and report links to the lead instructions"`

---

### Task 13: First real build (manual, costs money)

- [ ] **Step 1: Ask Louis before spending.** A writer, a reader and a revision on Opus cost roughly a few dollars to low tens of dollars; get his go-ahead on a card.
- [ ] **Step 2: Build** `uv run --with matplotlib==3.9.2 python scripts/build_report.py /workspaces/mf-demos/investigations/tampering_concealment --overlay tests/fixtures/report_golden/backfill` from the worktree. Expected: `REPORT.html` path printed; `build_log.json` shows the passes.
- [ ] **Step 3: Serve and browser-check** with `serve_report.py`; screenshot light and dark; click every fold, filter and one Inspect link.
- [ ] **Step 4: Show Louis** the page link and the reader's notes; his review gates landing the branch.
