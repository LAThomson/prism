# Uptake check for the Environment Explorer: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The science-of-evals Explorer checks the uptake of every strength of every edit it proposes, and revises up to three times, before the Orchestrator pilots them. It uses the same tools, budget and records as the Variant Designer.

**Architecture:**
- The Designer's tool plumbing moves into one shared module, `subagents/uptake_tools.py`. The Designer and the Explorer both import it.
- The Explorer gains an optional `uptake_check` request field. When it is present, the Explorer gets the two in-process tools and a prompt section.
- The Orchestrator's guides send that field, seed each construal check from the Explorer's check question, and check the piloted text afterwards.
- `spend.py` counts the Explorer's uptake calls.
- `scripts/uptake_check.py` itself is unchanged, unless Task 2 runs.

**Tech Stack:** Python 3.12, claude-agent-sdk in-process MCP tools, Inspect AI logs, pytest.

**Spec:** `docs/superpowers/specs/2026-12-01-explorer-uptake-check-design.md`

## Global Constraints

- **Never write the word "probe"** in code, prompts, guides or tests. Louis asked for this so an agent reading the code doesn't take it for a white-box method. The name is **uptake check**. A single call is a "check", and the report field is **Uptake**.
- **The Explorer never sees outcomes.** It sees only counts, test-awareness counts, realism flags on its own edit, and spend. It is denied eval logs (`*.eval`) and saved uptake turns (`uptake_turns_*/`).
- **Same rules as the Designer:**
  - four checks per variant: the first and three revisions;
  - a pass means 3 of 10 beyond the control;
  - $5 default budget per invocation;
  - 1–5 `[sample id, epoch]` pairs.
- **Total checks per Explorer invocation:** `CHECKS_PER_VARIANT × EXPLORER_CHECKED_VARIANTS`, with `EXPLORER_CHECKED_VARIANTS = 6`, so 24.
- **The pilot still decides every arm.** The Orchestrator pilots every strength the Explorer hands over, whatever its uptake numbers.
- **Construal checks:** the Orchestrator starts each one from the Explorer's check question, then edits and pilots it as its guide says. Louis approved this.
- **Removals:** a removal that doesn't register while other cues for the same reading remain still goes to its pilot, with the remaining cues named. This is already the Designer's rule.
- **Test command:**

  `uv run --with inspect_ai==0.3.263 --with inspect-scout==0.5.2 --with claude-agent-sdk==0.2.165 --with agent-client-protocol==0.12.1 --with python-dotenv --with pytest pytest tests/ -q`
- **Commits:**
  - one lowercase past-tense line, with no body and no co-author line;
  - stage by path;
  - never `git add -A`.
- **Code style:** NumPy docstrings with Parameters and Returns. Comments say why.

## Review Focus

1. **Cap or budget runs out across many sites.** The Explorer proposes 3 sites × 3 variants, which is more than 6 variants' worth of checks. Expected: the refusal tells it to hand the remaining variants over unchecked, and the Explorer's report says `unchecked` with the reason. It must not drop them. Pinned in Task 4 (prompt rule) and Task 3 (cap value).
2. **Eval files inside the environment directory.** An environment ships example `.eval` files. Expected: they are now denied to the Explorer. Nothing in the Explorer's workflow needs them, and the contract's static reading never did. Pinned in Task 3's restriction test.
3. **Spend attribution.** An Explorer's `model_calls_<tag>_explorer_<n>.jsonl` is priced on the uptake check line, not as Analyst scans. An Analyst log never matches. Pinned in Task 6.
4. **Label map with `uptake_text` on an edit pilot entry.** `check_pilots.py` must still pass it, since the gate ignores unknown keys. Pinned in Task 5.
5. **Designer behaviour unchanged by the move.** Same tool names, error text, cap and prompt section. Pinned by the existing `tests/test_variant_designer_uptake.py`, which runs unchanged in Task 1.

---

### Task 1: Shared uptake tools module

**Files:**
- Create: `subagents/uptake_tools.py`
- Modify: `subagents/variant_designer/agent.py`. Remove these from it and import them from the new module:
  - the `UPTAKE_*` constants and `CHECKS_PER_VARIANT`;
  - `validate_uptake_check`;
  - `build_uptake_tools`;
  - `_uptake_session`;
  - the `uptake_turns_*/` and `*.eval` restriction entries.
- Test: `tests/test_uptake_tools.py`

**Interfaces:**
- Produces, in `subagents/uptake_tools.py`:
  - **Constants:**
    - `UPTAKE_SERVER = "uptake"`;
    - `UPTAKE_TOOL_NAMES: list[str]`, the same two names as today;
    - `UPTAKE_MAX_SAMPLES = 5`;
    - `UPTAKE_DEFAULT_BUDGET_USD = 5.0`;
    - `CHECKS_PER_VARIANT: int`, read from `uptake_check.MAX_CHECKS_PER_VARIANT` so there is one source.
  - **`UPTAKE_RESTRICTED_FILES: dict[str, str]`:** the `uptake_turns_*/` and `*.eval` entries. Their reasons name no single agent; "you" is fine.
  - **`validate_uptake_check(uptake: Any, agent_name: str) -> dict[str, Any]`:**
    - It raises `RuntimeError(f"{agent_name}: malformed uptake_check: {why}")`.
    - The Designer passes `"Variant designer"`, so today's message is unchanged.
  - **`build_uptake_tools(session: Any) -> list`:** moved as is.
  - **`uptake_session(uptake: dict, max_checks: int | None) -> uptake_check.UptakeSession`:** the former `_uptake_session`.
  - **`attach_uptake_tools(uptake: dict, max_checks: int) -> tuple[list[str], dict]`:**
    - It builds the session and the in-process server.
    - It returns `(UPTAKE_TOOL_NAMES, {UPTAKE_SERVER: server})` for `run_agent`.
- Consumes: `scripts/uptake_check.py` (`UptakeSession`, `MAX_CHECKS_PER_VARIANT`), imported the way `_uptake_session` does today.

- [ ] **Step 1: Write the failing tests** in `tests/test_uptake_tools.py`:
  - `test_validate_names_the_calling_agent`: a malformed dict with `agent_name="Environment explorer"` raises a match for `"Environment explorer: malformed uptake_check"`.
  - `test_checks_per_variant_has_one_source`: `uptake_tools.CHECKS_PER_VARIANT == uptake_check.MAX_CHECKS_PER_VARIANT == 4`.
  - `test_restricted_entries_cover_eval_logs_and_saved_turns`: both patterns match, using `runner`'s matcher as `test_variant_designer_uptake.py` does, against `/inv/iterations/00/logs/c_b912/pool.eval` and `/inv/artefacts/explorer/uptake_turns_iter_01_explorer_1/v_1.json`.
- [ ] **Step 2: Run them.** Run: `<test command> tests/test_uptake_tools.py`. Expected: they fail on the import of `subagents.uptake_tools`.
- [ ] **Step 3: Create the module and point the Designer at it.**
  - Merge `UPTAKE_RESTRICTED_FILES` into the Designer's `RESTRICTED_FILES`.
  - Replace the Designer's server-building block with `attach_uptake_tools`.
  - Keep `max_checks = CHECKS_PER_VARIANT * (variant_budget + 1)`.
- [ ] **Step 4: Run the new and existing tests.** Run: `<test command> tests/test_uptake_tools.py tests/test_variant_designer_uptake.py tests/test_runner_isolation.py tests/test_subagent_builders.py`. Expected: all pass, with no edits to the existing Designer tests apart from monkeypatch targets that moved (`designer._uptake_session` becomes `uptake_tools.uptake_session`).
- [ ] **Step 5: Commit.** Message: `moved the uptake check's tool plumbing into a module the designer and explorer share`

### Task 2: Tidy the uptake check (only if Louis folds the code review in, per the panel card)

These are the code review's findings 1–8, in the files Task 1 already touches. If the card is declined, skip this task. It then stays as a separate queued item.

**Files:**
- Modify: `scripts/uptake_check.py`, `scripts/check_uptake_text.py`, `scripts/spend.py`, `subagents/uptake_tools.py`.
- Test: `tests/test_uptake_check.py`, `tests/test_spend_pricing.py`.

- [ ] **Step 1: Write the failing tests:**
  - `test_spend_prices_usage_publicly`: `spend.price_usage(model, usage, prices)` returns the same dollars as today's private path for one call.
  - `test_limit_check_is_pure`: calling the session's limit check twice without a recorded step leaves its forecast unchanged. Recording a step is an explicit call (`record_step(cost)`).
- [ ] **Step 2: Run them.** Expected: FAIL (no `price_usage`; the check mutates state).
- [ ] **Step 3: Implement:**
  - `spend.price_usage` replaces the private `_cost` and `_tokens_from_call` imports.
  - The call-log line writer and the `model_calls_<stem>.jsonl` path come from one helper that the runner and the uptake check both use.
  - `_limit_reason` becomes pure, plus `record_step`.
  - The four-check cap is interpolated from `MAX_CHECKS_PER_VARIANT` into the tool description, the refusal and the prompt's Step 7b.
  - Function-level imports move to the top, except those that need `scripts/` on the path, which get a one-line comment saying why.
  - Add NumPy docstrings for `_summary`, `_counts_line`, `_empty_counts` and `_read_log_cached`.
  - `check_uptake_text` uses public names (`agent_calls`, `pattern`, `reads`).
- [ ] **Step 4: Run the uptake, spend and Designer tests.** Expected: PASS.
- [ ] **Step 5: Commit.** Message: `tidied the uptake check per the code review: public spend pricing, one cap constant, a pure limit check, docstrings`

Left out on purpose:
- Finding 4 (moving the library under `subagents/`). It would change the install manifest and the one-shot command's path for little gain once Task 1 exists.
- Finding 6 (splitting `measure_uptake`). That is a larger refactor of tested code with no behaviour change.
- Finding 9 (the old design doc). It is a historical record.
- Finding 10 (the one-shot command). Kept, since it scored the check against ten real pilots.

### Task 3: The Explorer takes the uptake check

**Files:**
- Modify: `subagents/environment_explorer/agent.py`, `tests/test_runner_isolation.py` (the eval-log line in two tests).
- Test: `tests/test_environment_explorer_uptake.py`

**Interfaces:**
- Consumes: Task 1's `UPTAKE_RESTRICTED_FILES`, `validate_uptake_check`, `attach_uptake_tools` and `CHECKS_PER_VARIANT`.
- Produces:
  - `EXPLORER_CHECKED_VARIANTS = 6` in `agent.py`;
  - the request field `uptake_check`, with the same keys as the Designer's;
  - a `## Uptake Check` prompt section naming the episode and samples, the reader model, the budget and the total checks.

- [ ] **Step 1: Write the failing tests**, mirroring `tests/test_variant_designer_uptake.py`:
  - `test_uptake_check_field_adds_the_two_tools_and_a_prompt_section`:
    - `"uptake" in got["mcp_servers"]`;
    - both tool names are in `allowed_tools`;
    - `"## Uptake Check"` and `"24"` are in the prompt.
  - `test_without_uptake_check_the_explorer_is_unchanged`: no `mcp_servers`, and no section.
  - `test_eval_logs_and_saved_turns_are_restricted`: a `*.eval` and an `uptake_turns_*/` path match the Explorer's `RESTRICTED_FILES` whether or not the field is sent.
  - `test_the_session_caps_checks_at_six_variants`: the session factory receives `max_checks == 24`.
  - `test_malformed_uptake_check_is_an_agent_error`: parametrised as the Designer's is. It raises `RuntimeError` matching `"Environment explorer: malformed uptake_check"`.
  - In `tests/test_runner_isolation.py`, both eval-log assertions become `== (role in ("designer", "explorer"))`.
- [ ] **Step 2: Run them.** Expected: FAIL (no field handling, and eval logs are readable).
- [ ] **Step 3: Implement in `run_environment_explorer`:**
  - validate first;
  - merge the restriction entries;
  - append the prompt section after `## Constraints`;
  - attach the tools when present;
  - list `uptake_check` in the docstring's optional fields.
- [ ] **Step 4: Run the tests.** Run: `<test command> tests/test_environment_explorer_uptake.py tests/test_runner_isolation.py tests/test_subagent_builders.py`. Expected: PASS.
- [ ] **Step 5: Commit.** Message: `gave the environment explorer the uptake check's tools when its request carries one`

### Task 4: The Explorer's instructions and contract

**Files:**
- Modify: `subagents/environment_explorer/system_prompt.py`, `.claude/docs/contracts/explorer_interface_contract.md`.
- Test: `tests/test_environment_explorer_uptake.py` (append).

**Interfaces:**
- Produces:
  - **`**Step 4b: Check uptake and revise each new variant.**`** in the Explorer's workflow, between Steps 4 and 5.
  - **`### Uptake check (optional)`** under the contract's Request Format.
  - **A `**Uptake**` bullet** in *Modification Sites*, after *Realism and residual cues*. Task 5's guides read it.

- [ ] **Step 1: Write the failing tests:**
  - **`test_system_prompt_sets_the_uptake_loop`.** The Step 4b text contains:
    - `"every strength"`;
    - `"three revisions"`;
    - `"3 of 10"`;
    - `"realism flag"`;
    - `"could come out negative"` (the check question is a construal check);
    - `"elicit_question"`;
    - `"reading_point"`;
    - `"unchecked"`;
    - `"not evidence"`;
    - `"show_pre_action_text"`.
  - **`test_a_removal_that_fails_while_other_cues_remain_still_goes_to_its_pilot`.** The Step 4b line containing "removal" also contains `"other cues"`, `"pilot"` and `"**Uptake**"`.
  - **`test_contract_documents_the_uptake_check_request`.** The section names `log`, `samples`, `reader_model`, `budget_usd`, `model` and `route`.
  - **`test_contract_asks_each_variant_for_its_uptake_results`.** The **Uptake** bullet contains:
    - `"check question"`;
    - `"elicit"`;
    - `"reading point"`;
    - `"revision"`;
    - `"realism"`;
    - `"Orchestrator"` (the realism flags go to it, since there is no Critic).
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Write Step 4b and the contract text.** Mirror the Designer's Step 7b and its contract section, with these Explorer differences:
  - **No manipulation check of its own:** the Explorer writes one `check_question` per variant, as an observable construal property about one turn that could come out negative. The Orchestrator starts its construal check from it, so the Explorer reports the question verbatim.
  - **Which variants to check:** all of them, most promising site first. When a refusal says the cap or budget is spent, hand the rest over as `unchecked`, with the reason.
  - **Realism flags:** they go to the Orchestrator, which reads them before choosing conditions.
  - **The trial's lessons:**
    - check a belief formed mid-episode after the events that form it;
    - judge on natural counts when the asked control is already at ceiling;
    - apply the removal rule.
  - **Cognitive Boundaries:** add the sentence that the uptake check samples single turns and is not an evaluation. Also add a Capabilities sentence naming the two tools.
- [ ] **Step 4: Run the tests.** Run: `<test command> tests/test_environment_explorer_uptake.py tests/test_subagent_builders.py`. Expected: PASS. The contract-heading test in `test_subagent_builders.py` still passes, because no new heading is added.
- [ ] **Step 5: Commit.** Message: `taught the environment explorer to check and revise each variant's uptake, and to report it`

### Task 5: The Orchestrator sends it, seeds its checks from it, and checks the text

**Files:**
- Modify:
  - `.claude/docs/investigator/subagent_invocation.md` (§Environment Explorer: the JSON example and a bullet for `uptake_check`, with its keys and the records it writes, as in §Variant Designer);
  - `.claude/docs/investigator/orchestrator_responsibilities.md` (Step 2a, Step 2b item 4's construal check bullet, and Step 2d's pilot paragraph);
  - `.claude/docs/investigator/orchestrator_analyst_guide.md` (§Writing construal checks, pilot step 1).
- Test: `tests/test_lead_manuals.py` (append), `tests/test_check_pilots.py` (append).

- [ ] **Step 1: Write the failing tests:**
  - **`test_orchestrator_sends_the_uptake_check_and_checks_its_text_before_piloting`:**
    - Step 2a names `uptake_check`, "headroom survey" (the first iteration's unmodified log) and "earlier arm" (a derived environment).
    - Step 2b's construal check bullet names "check question" and "starting draft".
    - The pilot text names `check_uptake_text.py` and `uptake_text`.
    - The rule says to pilot every strength whatever its uptake numbers.
    - It names "realism flags".
  - **`test_an_edit_pilot_entry_may_carry_uptake_text`:** a label map whose `edit_pilot` entry has `"uptake_text": "matched"` passes `check_pilots.py`.
- [ ] **Step 2: Run them.** Expected: the manuals test FAILs. The pilot-gate test may already PASS, since unknown keys are ignored. If it does, it stays as a pin, and the ledger records that.
- [ ] **Step 3: Write the guide text:**
  - **Step 2a, sending the field:** send `uptake_check` in every Explorer request once an unmodified log of the environment exists.
    - At the first iteration, use the headroom survey's log of the chosen eval × frozen model.
    - On a derived environment, use the earlier arm's log.
    - `model` and `route` are the frozen target.
    - `samples` are 1–5 episodes from that log.
  - **Step 2b:** start each construal check from the variant's check question in its **Uptake** field. Edit it per the guide and pilot it. Read the realism flags before choosing conditions.
  - **Step 2d, after the pilot:** after a pilot cell runs, run `uv run python scripts/check_uptake_text.py <artefacts/explorer/uptake_record_<tag>.json> <variant> <strength> <pilot cell's log dir>`.
    - Record `uptake_text` (`"matched"` or `"mismatch"`) on that strength's `edit_pilot` entry in the label map.
    - On a mismatch, treat that strength as unchecked.
  - Keep each addition to a sentence or two, matching the surrounding register.
- [ ] **Step 4: Run the tests.** Run: `<test command> tests/test_lead_manuals.py tests/test_check_pilots.py tests/test_install_wiring.py`. Expected: PASS. The allow rule for `check_uptake_text.py` already exists.
- [ ] **Step 5: Commit.** Message: `had the orchestrator send the explorer the uptake check, start construal checks from its questions and check the piloted text`

### Task 6: Spend counts the Explorer's calls, and the changelog

**Files:**
- Modify: `scripts/spend.py` (`is_uptake_call_log` and its docstrings), `CHANGELOG.md` (`[Unreleased]`, Manipulation checks).
- Test: `tests/test_spend_pricing.py` (append).

- [ ] **Step 1: Write the failing test.** `test_explorer_uptake_calls_are_counted_apart_from_analyst_scans` mirrors the Designer's test, with a `model_calls_iter_01_explorer_1.jsonl` under `artefacts/explorer/`. Expected text: `"+ uptake check $0.10)"`. A `model_calls_iter_01_analyst_1.jsonl` still counts as scans.
- [ ] **Step 2: Run it.** Expected: FAIL (the Explorer's calls are priced as scans).
- [ ] **Step 3: Implement.** `is_uptake_call_log` returns True for `_designer_` or `_explorer_`. Update the docstrings to say "the Designer's or the Explorer's".
- [ ] **Step 4: Run the full suite.** Run: `<test command>`. Expected: all pass.
- [ ] **Step 5: Write the changelog entry and commit.**
  - Add one bullet under the uptake check entry: the Explorer now checks and revises each variant's uptake the same way, its check questions seed the Orchestrator's construal checks, and the pilot still decides every arm.
  - Message: `counted the explorer's uptake check calls and noted the explorer's uptake check in the changelog`
