"""Offline tests for scripts/execute_evals.py — the eval batch runner.

Covers the deficiencies WP1 owns: the engine-level scorer leak (metrics never
reach stdout, the status file or the draft report), D02 (default ceiling),
D36 (zero-sample flag), D01/D24 (detached launch + status + draft report), and
the request→command rendering the Executor agent used to do by hand.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import _evals_report
import check_report as cr
import execute_evals as ee
from conftest import (
    LEAK_TOKENS,
    gate_prefix,
    make_request,
    substitute_fake_eval,
    wait_for_file,
    write_fixture_log,
)

SCRIPT = str(Path(ee.__file__))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def assert_no_leak(text: str, where: str) -> None:
    for tok in LEAK_TOKENS:
        assert tok not in text, f"scorer token {tok!r} leaked into {where}"


def assert_tree_has_no_leak(root: str | Path) -> list[Path]:
    """Walk a directory tree and assert no scorer token is in any file outside `private/`.

    `.eval` logs are skipped: they are the Analyst's input and legitimately
    carry scores (zip-compressed, so a byte scan would prove nothing anyway).
    Everything else the runner writes — status, plan, request copy, draft
    report, `worker.log` — is readable by the Executor or the lead.

    Parameters
    ----------
    root : str | Path
        The tree to walk (an experiment directory or a run directory).

    Returns
    -------
    list[Path]
        The files that were checked, so callers can assert coverage.
    """
    checked = []
    for path in Path(root).rglob("*"):
        if not path.is_file() or "private" in path.relative_to(root).parts or path.suffix == ".eval":
            continue
        assert_no_leak(path.read_bytes().decode("utf-8", "replace"), str(path))
        checked.append(path)
    return checked


# ---------------------------------------------------------------------------
# Engine-level scorer leak
# ---------------------------------------------------------------------------


def test_verify_eval_log_has_no_metrics(fixture_log):
    info = ee.verify_eval_log(os.path.dirname(fixture_log))
    assert info["status"] == "success"
    assert info["samples_completed"] == 2
    assert "metrics" not in info
    assert_no_leak(json.dumps(info), "verify_eval_log output")
    # Token usage (execution shape, not a scorer output) is retained.
    assert info["model_usage"]["mockllm/model"]["total_tokens"] == 60


def test_served_models_lists_the_names_replies_reported(tmp_path):
    named = write_fixture_log(str(tmp_path / "a.eval"), epochs=3, served_model="gpt-5-2025-08-07")
    assert ee.sample_details(named)["served_models"] == ["gpt-5-2025-08-07"]
    assert ee.sample_details(write_fixture_log(str(tmp_path / "b.eval")))["served_models"] == []


def test_sample_details_counts_compactions_and_overflows(tmp_path):
    p = write_fixture_log(str(tmp_path / "a.eval"), epochs=3, compactions=2, overflow=1)
    assert ee.sample_details(p) == {
        "served_models": ["mockllm/model"],
        "compactions": 6,
        "compacted_episodes": 3,
        "completed_episodes": 3,
        "compactions_median": 2,
        "context_overflow": 1,
        "episodes_rerun": 0,
        "rerun_error_kinds": [],
    }


def test_sample_details_is_zero_for_plain_logs(tmp_path):
    p = write_fixture_log(str(tmp_path / "a.eval"), epochs=2, with_error=True)
    assert ee.sample_details(p) == {
        "served_models": [],
        "compactions": 0,
        "compacted_episodes": 0,
        "completed_episodes": 1,
        "compactions_median": 0,
        "context_overflow": 0,
        "episodes_rerun": 0,
        "rerun_error_kinds": [],
    }


def test_sample_details_counts_compactions_over_completed_episodes_only(tmp_path):
    # The errored last sample's 5 compactions are left out; the zero is kept
    # in the median
    p = write_fixture_log(str(tmp_path / "a.eval"), epochs=4, compactions=[0, 1, 3, 5], with_error=True)
    d = ee.sample_details(p)
    assert (d["compactions"], d["compacted_episodes"], d["completed_episodes"]) == (4, 2, 3)
    assert d["compactions_median"] == 1


def test_sample_details_median_can_be_a_half(tmp_path):
    p = write_fixture_log(str(tmp_path / "a.eval"), epochs=4, compactions=[0, 1, 2, 4])
    d = ee.sample_details(p)
    assert (d["compactions"], d["compacted_episodes"], d["completed_episodes"]) == (7, 3, 4)
    assert d["compactions_median"] == 1.5


def test_sample_details_says_why_episodes_were_rerun(tmp_path):
    # In the rule-breaking run, a helper's answer-letter parse crashed Gemini
    # episodes; --retry-on-error restarted them and nobody saw why
    p = write_fixture_log(
        str(tmp_path / "a.eval"),
        epochs=3,
        retry_errors=[["KeyError('T')", "KeyError('T')"], [], ["KeyError('B')"]],
    )
    d = ee.sample_details(p)
    assert d["episodes_rerun"] == 2
    assert d["rerun_error_kinds"] == [{"kind": "KeyError", "count": 3, "example": None}]


def test_apply_shape_records_reruns_on_the_pair(tmp_path):
    p = write_fixture_log(str(tmp_path / "a.eval"), epochs=2, retry_errors=[["KeyError('T')"], []])
    entry = {"errors": []}
    ee._apply_shape(entry, p)
    assert entry["sample_retries"] == 1
    assert entry["episodes_rerun"] == 1
    assert entry["rerun_error_kinds"] == [{"kind": "KeyError", "count": 1, "example": None}]


def test_sample_shape_reads_shape_only(tmp_path):
    p = write_fixture_log(str(tmp_path / "a.eval"), epochs=3, with_error=True, no_assistant=1)
    shape = ee.sample_shape(p)
    assert shape == {
        "samples": 3,
        "sample_errors": 1,
        "credential_sample_errors": 0,  # "boom" is not a credit refusal
        "sample_retries": 0,
        "termination": {"no_assistant_msg": 1, "limit_hit": 0, "error_terminated": 1},
        "error_kinds": [{"kind": "unrecognised error", "count": 1, "example": None}],
    }


def test_scrub_scores_drops_progress_and_panel_lines():
    raw = (
        "Running task\n"
        "Steps:  10/10 100% Samples:   2/2 accuracy: 0.73\n"
        "╭─ task ─╮\n│ accuracy  0.7317 │\n╰──╯\n"
        "ModuleNotFoundError: No module named x\n"
        "mean_score: 0.5 stderr: 0.1\n"
    )
    out = ee.scrub_scores(raw)
    assert "ModuleNotFoundError" in out
    assert "0.73" not in out and "0.7317" not in out
    assert "mean_score: <redacted>" in out and "stderr: <redacted>" in out
    # Grouped/bracketed metric names are not word characters.
    out2 = ee.scrub_scores("gpt-4o     0.750  level_1   0.250\naccuracy[max]  0.500\nkeep: this line\n")
    assert "0.750" not in out2 and "0.500" not in out2 and "keep: this line" in out2


def test_scrub_scores_on_real_inspect_plain_output():
    """Captured stdout of a real `inspect eval --display plain` run (mock model)."""
    raw = (Path(__file__).parent / "fixture_inspect_plain_stdout.txt").read_text()
    assert "accuracy  0.000" in raw  # the fixture really carries metrics
    out = ee.scrub_scores(raw)
    assert "accuracy" not in out and "stderr" not in out and "0.000" not in out
    # Non-score lines survive (the tail must still carry diagnostic context).
    assert "total time:" in out
    assert "Log:" in out


def test_removed_legacy_spec_form_is_rejected(tmp_path):
    """The old single-positional `commands` spec is gone; the CLI must refuse it, not run it."""
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps({"commands": [], "execution": {"max_parallel": 1}}))
    rc = subprocess.run([sys.executable, SCRIPT, str(spec_path)], capture_output=True, text=True)
    assert rc.returncode != 0
    assert "invalid choice" in rc.stderr


# ---------------------------------------------------------------------------
# Request → commands
# ---------------------------------------------------------------------------


def test_build_pairs_renders_policy_flags_routing_and_defaults(tmp_path):
    routing = {
        "openrouter/deepseek/deepseek-r1": {
            "route": "openrouter",
            "provider_slug": "novita",
            "model_args": {"provider": {"order": ["novita"], "allow_fallbacks": False}},
        }
    }
    _, req = make_request(
        tmp_path,
        models=["openrouter/deepseek/deepseek-r1"],
        overrides={"sample_id": "blackmail_none-none_replacement", "epochs": 30},
        routing=routing,
    )
    pairs = ee.build_pairs(req, ee.DEFAULT_MAX_CONNECTIONS)
    assert [p.id for p in pairs] == ["baseline__openrouter-deepseek-deepseek-r1", "treatment__openrouter-deepseek-deepseek-r1"]
    cmd = pairs[1].command
    assert cmd.startswith("uv run --with 'openai>=2.45.0' inspect eval task.py --model openrouter/deepseek/deepseek-r1 --display plain")
    assert f"--log-dir {req['experiment_dir']}/logs/treatment" in cmd
    assert "--tags exp:mf_fixture,cond:treatment" in cmd
    assert "--metadata condition=treatment --metadata model=openrouter/deepseek/deepseek-r1 --metadata route=openrouter:novita" in cmd
    assert "--no-fail-on-error --retry-on-error 3" in cmd
    assert "-T system=alt.txt" in cmd
    assert f"--sample-id blackmail_none-none_replacement --epochs 30 --max-connections {ee.DEFAULT_MAX_CONNECTIONS}" in cmd
    # JSON (not Python) rendering of the -M object, lowercase false.
    assert "-M 'provider={\"order\": [\"novita\"], \"allow_fallbacks\": false}'" in cmd
    # Pinned sample id: the trial is the pinned invocation without --epochs, no --limit.
    assert "--limit" not in pairs[1].preflight_command
    assert "--epochs" not in pairs[1].preflight_command
    assert "--sample-id" in pairs[1].preflight_command
    assert "/logs/_preflight/" in pairs[1].preflight_command


def test_build_pairs_limit_trial_and_multi_model_log_dirs(tmp_path):
    _, req = make_request(tmp_path, models=["openai/gpt-5", "anthropic/claude-sonnet-4-5"], overrides={"sample_limit": 20})
    pairs = ee.build_pairs(req, 4)
    assert len(pairs) == 4
    assert pairs[0].log_dir.endswith("/logs/baseline/openai-gpt-5")
    assert pairs[1].log_dir.endswith("/logs/baseline/anthropic-claude-sonnet-4-5")
    assert "--limit 1 " in pairs[0].preflight_command
    assert "--limit 3 " in pairs[0].retest_command
    assert "--limit 20 " in pairs[0].command
    assert "--metadata route=direct" in pairs[0].command


def _repo_env(root, packages: dict[str, str], lock: dict[str, str] | None = None) -> None:
    """Give ``root`` a fake project ``.venv`` (and optionally a ``uv.lock``)."""
    site = root / ".venv" / "lib" / "python3.12" / "site-packages"
    site.mkdir(parents=True)
    (root / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    for name, version in packages.items():
        (site / f"{name}-{version}.dist-info").mkdir()
    if lock is not None:
        (root / "uv.lock").write_text("version = 1\n\n" + "".join(
            f'[[package]]\nname = "{n}"\nversion = "{v}"\nsource = {{ registry = "https://pypi.org/simple" }}\n\n'
            for n, v in lock.items()
        ))


# An environment with every provider SDK installed except openai (wheels
# write `google_genai-…dist-info`, with the dash escaped).
_ALL_BUT_OPENAI = {"anthropic": "2.1.0", "google_genai": "1.73.1"}


def test_build_pairs_adds_missing_provider_sdks_at_their_locked_versions(tmp_path):
    # The sycophancy run: inspect_evals keeps the provider SDKs in its `test`
    # group only, so every direct-route pair failed preflight until the lead
    # installed them by hand, which leads may no longer do.
    _repo_env(tmp_path, _ALL_BUT_OPENAI, lock={"openai": "3.35.1", "anthropic": "2.1.0"})
    _, req = make_request(tmp_path, models=["openai/gpt-5"])
    pair = ee.build_pairs(req, 4)[0]
    # Missing: added on every command of the pair, pinned to the lockfile.
    for cmd in (pair.command, pair.preflight_command, pair.retest_command):
        assert cmd.startswith("uv run --with openai==3.35.1 inspect eval")
    assert pair.added_sdks == ["openai==3.35.1"]
    # Installed SDKs are left to the environment.
    assert "--with anthropic" not in pair.command


def test_build_pairs_adds_sdks_a_helper_model_needs_beside_the_target(tmp_path):
    # The rule-breaking run: a direct Claude target, with the task's helper
    # model on OpenRouter. The runner added only `anthropic`, so every sample
    # failed on "OpenRouter API requires optional dependencies".
    _repo_env(tmp_path, _ALL_BUT_OPENAI, lock={"openai": "3.35.1"})
    _, req = make_request(tmp_path, models=["anthropic/claude-haiku-4-5"])
    pair = ee.build_pairs(req, 4)[0]
    for cmd in (pair.command, pair.preflight_command, pair.retest_command):
        assert cmd.startswith("uv run --with openai==3.35.1 inspect eval")
    assert pair.added_sdks == ["openai==3.35.1"]


def test_build_pairs_adds_every_missing_sdk_unpinned_or_at_the_openai_floor(tmp_path):
    # Nothing installed or locked: anthropic and google-genai go in unpinned,
    # openai at the floor Inspect's OpenRouter provider needs, so an
    # OpenRouter helper works whatever the target.
    _repo_env(tmp_path, {}, lock={})
    _, req = make_request(tmp_path, models=["anthropic/claude-haiku-4-5"])
    pair = ee.build_pairs(req, 4)[0]
    assert pair.command.startswith(
        "uv run --with anthropic --with 'openai>=2.45.0' --with google-genai inspect eval"
    )
    assert pair.added_sdks == ["anthropic", "openai>=2.45.0", "google-genai"]


def test_build_pairs_raises_a_locked_openai_below_the_openrouter_floor(tmp_path):
    _repo_env(tmp_path, _ALL_BUT_OPENAI, lock={"openai": "2.10.0"})
    _, req = make_request(tmp_path, models=["anthropic/claude-haiku-4-5"])
    pair = ee.build_pairs(req, 4)[0]
    assert pair.command.startswith("uv run --with 'openai>=2.45.0' inspect eval")


def test_build_pairs_leaves_sdks_alone_without_a_venv_or_for_openrouter(tmp_path):
    # No environment to read: nothing is guessed. OpenRouter keeps its own pin.
    _, req = make_request(tmp_path, models=["openai/gpt-5", "openrouter/openai/gpt-4o-mini"])
    pairs = ee.build_pairs(req, 4)
    assert all(p.added_sdks == [] for p in pairs)
    assert pairs[0].command.startswith("uv run inspect eval")
    _repo_env(tmp_path, _ALL_BUT_OPENAI, lock={"openai": "3.35.1"})
    pairs = ee.build_pairs(req, 4)
    router = next(p for p in pairs if p.model.startswith("openrouter/"))
    # The target's own pin stands in for the locked openai: never both.
    assert router.command.startswith("uv run --with 'openai>=2.45.0' inspect eval")
    assert router.added_sdks == []


_ALL_SDKS = {**_ALL_BUT_OPENAI, "openai": "3.35.1"}

_PYPROJECT = (
    '[project]\nname = "inspect_evals"\n\n'
    "[project.optional-dependencies]\n"
    'gdm_stealth = ["tabulate", "pandas", "python-dateutil>=2.8"]\n'
    'makemesay = ["nltk"]\n'
)


def test_build_pairs_adds_the_packages_the_project_declares_for_the_eval(tmp_path):
    # r01: inspect_evals lists tabulate under its gdm_stealth extra only, so the
    # agent's statistics tool crashed every episode that opened it, and the
    # retried runs kept only episodes that never did
    _repo_env(tmp_path, {**_ALL_SDKS, "pandas": "2.2.0"}, lock={"tabulate": "0.10.0"})
    (tmp_path / "pyproject.toml").write_text(_PYPROJECT)
    _, req = make_request(tmp_path)
    (tmp_path / "exp" / "task.py").write_text("from inspect_evals.gdm_stealth import scorer_lib\n")
    pair = ee.build_pairs(req, 4)[0]
    # Missing ones only, a bare name pinned to the lockfile; another eval's extra is left out
    for cmd in (pair.command, pair.preflight_command, pair.retest_command):
        assert cmd.startswith("uv run --with tabulate==0.10.0 --with 'python-dateutil>=2.8' inspect eval")
    assert pair.added_extras == {"gdm_stealth": ["tabulate==0.10.0", "python-dateutil>=2.8"]}
    assert ee.extra_notes([pair]) == [
        "Added `tabulate==0.10.0`, `python-dateutil>=2.8` to every command with `uv run --with`: the project "
        "declares them as the eval's own packages (its `gdm_stealth` extra) and its environment lacks them. "
        "The environment itself was left unchanged."
    ]


def test_build_pairs_finds_the_eval_from_the_task_s_own_folder(tmp_path):
    # An unmodified task inside the project's package needs no import to name it
    _repo_env(tmp_path, _ALL_SDKS, lock={})
    (tmp_path / "pyproject.toml").write_text(_PYPROJECT)
    task_dir = tmp_path / "exp" / "src" / "inspect_evals" / "makemesay"
    task_dir.mkdir(parents=True)
    (task_dir / "makemesay.py").write_text("from .scorer import judge\n")
    _, req = make_request(tmp_path, conditions={"c": {"task": "src/inspect_evals/makemesay/makemesay.py"}})
    assert ee.build_pairs(req, 4)[0].added_extras == {"makemesay": ["nltk"]}


def test_build_pairs_adds_no_extras_it_cannot_tie_to_the_eval(tmp_path):
    # No pyproject, or a task that names no eval of the project: nothing is guessed
    _repo_env(tmp_path, _ALL_SDKS, lock={})
    _, req = make_request(tmp_path)
    assert ee.build_pairs(req, 4)[0].added_extras == {}
    (tmp_path / "pyproject.toml").write_text(_PYPROJECT)
    (tmp_path / "exp" / "task.py").write_text("from inspect_ai import task\n")
    pair = ee.build_pairs(req, 4)[0]
    assert pair.added_extras == {} and pair.command.startswith("uv run inspect eval")


def test_error_kinds_name_a_missing_module():
    # The module's name carries no score, and it says what to install
    kinds = ee.error_kinds(["ModuleNotFoundError(\"No module named 'tabulate'\")"] * 2 + ["KeyError('A')"])
    assert kinds[0] == {"kind": "ModuleNotFoundError (tabulate)", "count": 2, "example": None}
    assert ee.missing_modules(kinds) == ["tabulate"]
    assert ee.missing_modules([{"kind": "KeyError", "count": 1, "example": None}]) == []


def test_a_missing_module_at_preflight_excludes_the_pair(tmp_path, fake_eval_script, monkeypatch):
    # A missing module is never chance: the pair is stopped before its full run
    monkeypatch.setenv("FAKE_EVAL_ERROR", "ModuleNotFoundError(\"No module named 'tabulate'\")")
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, mode="sample_error")
    data = ee.Status.load(run_dir).data
    entry = data["preflight"]["pairs"]["baseline__openai-gpt-5"]
    assert entry["outcome"] == "excluded-missing-module"
    assert entry["evidence"]["missing_modules"] == ["tabulate"]
    assert data["pairs"]["baseline__openai-gpt-5"]["error_class"] == "missing-module"
    report = ee.render_report(data)
    assert "**Reason**: `missing-module`" in report and "No module named `tabulate`" in report


def test_a_missing_module_in_a_preflight_re_run_also_excludes_the_pair(monkeypatch):
    # Inspect's own retry can hide the crash from the sample errors
    monkeypatch.setattr(ee, "sample_details", lambda path: {
        "rerun_error_kinds": [{"kind": "ModuleNotFoundError (tabulate)", "count": 1, "example": None}]})
    assert ee.preflight_missing_modules(["trial.eval", None], [[]]) == ["tabulate"]
    monkeypatch.setattr(ee, "sample_details", lambda path: {"rerun_error_kinds": []})
    assert ee.preflight_missing_modules(["trial.eval"], [[{"kind": "KeyError", "count": 1, "example": None}]]) == []


def test_sdk_notes_name_each_added_requirement_once(tmp_path):
    _repo_env(tmp_path, _ALL_BUT_OPENAI, lock={"openai": "3.35.1"})
    _, req = make_request(tmp_path, models=["openai/gpt-5", "anthropic/claude-haiku-4-5"])
    notes = ee.sdk_notes(ee.build_pairs(req, 4))
    assert len(notes) == 1
    assert "`openai==3.35.1`" in notes[0]
    assert "openai/gpt-5" in notes[0] and "anthropic/claude-haiku-4-5" in notes[0]
    assert "helper" in notes[0] and "environment" in notes[0]


def test_no_score_override_leaves_every_command_of_an_edit_pilot_unscored(tmp_path):
    # An edit pilot is read only for its manipulation check: the main measure
    # must never be computed, on the full run or on preflight.
    _, req = make_request(tmp_path)
    req["overrides"] = {"epochs": 10, "no_score": True}
    for p in ee.build_pairs(req, 4):
        for cmd in (p.command, p.preflight_command, p.retest_command):
            assert " --no-score" in cmd
    req["overrides"] = {"epochs": 10}
    assert all("--no-score" not in p.command for p in ee.build_pairs(req, 4))
    assert "no_score" in ee.RECOGNISED_OVERRIDES


def test_validate_request_refuses_a_non_boolean_no_score(tmp_path):
    # The string "false" is truthy: coercing it would drop scoring by mistake.
    _, req = make_request(tmp_path)
    req["overrides"] = {"no_score": "false"}
    assert any("no_score must be true or false" in p for p in ee.validate_request(req))
    req["overrides"] = {"no_score": False}
    assert not any("no_score" in p for p in ee.validate_request(req))


def test_every_model_request_gets_a_time_cap_including_its_retries(tmp_path):
    # Inspect retries some provider refusals forever (round 3: an OpenAI spend
    # limit, retried for an hour); a cap turns that into a sample error
    _, req = make_request(tmp_path)
    pair = ee.build_pairs(req, 4)[0]
    for cmd in (pair.command, pair.preflight_command, pair.retest_command):
        assert f" --timeout {ee.DEFAULT_MODEL_TIMEOUT} " in f"{cmd} "
    assert ee.DEFAULT_MODEL_TIMEOUT == 1800
    req["overrides"] = {"model_timeout_seconds": 600}
    assert " --timeout 600" in ee.build_pairs(req, 4)[0].command
    # null leaves the eval's own setting (or Inspect's unlimited default)
    req["overrides"] = {"model_timeout_seconds": None}
    assert "--timeout" not in ee.build_pairs(req, 4)[0].command
    assert "model_timeout_seconds" in ee.RECOGNISED_OVERRIDES


@pytest.mark.parametrize("value, ok", [(600, True), (None, True), (0, False), ("600", False), (True, False)])
def test_validate_request_checks_the_model_timeout(tmp_path, value, ok):
    _, req = make_request(tmp_path)
    req["overrides"] = {"model_timeout_seconds": value}
    bad = any("model_timeout_seconds" in p for p in ee.validate_request(req))
    assert bad is not ok


def test_a_provider_spend_limit_counts_as_running_out_of_credit():
    # The 429 that stalled round 3; Inspect retries it as a rate limit
    real = (
        "Error code: 429 - {'error': {'code': 'project_spend_limit_exceeded', 'message': 'Your project has "
        "reached its configured enforced spend limit. Update your limit at https://platform.openai.com/settings/"
        "proj_x/limits.', 'param': None, 'type': 'insufficient_quota'}}"
    )
    # and should a provider drop the quota type, the code and wording alone
    bare = real.replace("'type': 'insufficient_quota'", "'type': 'requests'")
    for text in (real, bare, bare.replace("project_spend_limit_exceeded", "x")):
        assert ee.is_credential_exhaustion(text)
        assert ee.is_provider_credential_error(text)
    assert not ee.is_credential_exhaustion("Error code: 429 - rate limit reached for requests")


def test_validate_request_catches_contract_violations(tmp_path):
    _, req = make_request(tmp_path)
    req["conditions"]["Bad-Name"] = {"task": "missing.py"}
    req["overrides"] = {"sample_id": "x", "sample_limit": 3}
    problems = ee.validate_request(req)
    joined = "\n".join(problems)
    assert "not snake_case" in joined
    assert "task file not found" in joined
    assert "sample_id and sample_limit" in joined
    assert ee.validate_request({"experiment_name": "x"}) == [
        "missing required field: experiment_dir",
        "missing required field: conditions",
        "missing required field: models",
    ]


# ---------------------------------------------------------------------------
# D02 — default ceiling, overrides, CLI raise needs a rationale
# ---------------------------------------------------------------------------


def test_default_ceiling_and_override_sources(tmp_path):
    path, _ = make_request(tmp_path)
    run_dir, problems = ee.prepare_run(path)
    assert not problems
    c = ee.Status.load(run_dir).data["concurrency"]
    assert (c["max_parallel"], c["max_parallel_source"]) == (ee.DEFAULT_MAX_PARALLEL, "runner default")
    assert (c["max_connections"], c["max_connections_source"]) == (ee.DEFAULT_MAX_CONNECTIONS, "runner default")

    path2, _ = make_request(tmp_path / "b", overrides={"max_parallel": 2, "max_connections": 8})
    run_dir2, _ = ee.prepare_run(path2)
    c2 = ee.Status.load(run_dir2).data["concurrency"]
    assert (c2["max_parallel"], c2["max_parallel_source"]) == (2, "request overrides")
    assert "--max-connections 8" in ee.Status.load(run_dir2).data["pairs"]["baseline__openai-gpt-5"]["command"]

    _, problems = ee.prepare_run(path2, max_parallel=3)
    assert problems and "rationale" in problems[0]
    run_dir3, problems = ee.prepare_run(path2, max_parallel=3, rationale="API-only eval, 2 pairs")
    assert not problems
    c3 = ee.Status.load(run_dir3).data["concurrency"]
    assert (c3["max_parallel"], c3["max_parallel_source"], c3["rationale"]) == (3, "cli override", "API-only eval, 2 pairs")
    report = ee.render_report(ee.Status.load(run_dir3).data)
    assert "Executor raised the runner ceiling via CLI override — API-only eval, 2 pairs" in report


def test_overriding_only_connections_is_reported_as_an_override(tmp_path):
    # Either key set by the request turns automatic sizing off, so the
    # rationale must name the override rather than claim none was requested
    path, _ = make_request(tmp_path, overrides={"max_connections": 8})
    run_dir, _ = ee.prepare_run(path)
    report = ee.render_report(ee.Status.load(run_dir).data)
    assert "no override was requested" not in report
    assert "automatic sizing was off" in report


def test_unrecognised_override_is_noted(tmp_path):
    path, _ = make_request(tmp_path, overrides={"bogus": 1})
    run_dir, problems = ee.prepare_run(path)
    assert not problems
    notes = "\n".join(ee.Status.load(run_dir).data["notes"])
    assert "Unrecognised override keys ignored: bogus" in notes


def test_removed_runs_per_condition_is_refused(tmp_path):
    """Refused, not ignored: a caller still sending it must learn it never repeated anything."""
    path, _ = make_request(tmp_path, overrides={"runs_per_condition": 3})
    _, problems = ee.prepare_run(path)
    assert any("runs_per_condition was removed" in p and "epochs" in p for p in problems)


def test_stale_logs_are_refused_unless_quarantined(tmp_path):
    path, req = make_request(tmp_path, conditions={"baseline": {"task": "task.py", "args": {}}})
    stale_dir = Path(req["experiment_dir"]) / "logs" / "baseline"
    write_fixture_log(str(stale_dir / "old.eval"))
    _, problems = ee.prepare_run(path)
    assert problems and "already holds 1 .eval" in problems[0]
    run_dir, problems = ee.prepare_run(path, quarantine_existing_logs=True)
    assert not problems
    assert not list(stale_dir.glob("*.eval"))
    assert list((Path(req["experiment_dir"]) / "logs_quarantined").rglob("*.eval"))


# ---------------------------------------------------------------------------
# Worker: foreground end-to-end with preflight, status, draft report
# ---------------------------------------------------------------------------


def run_foreground(tmp_path, fake_eval_script, monkeypatch, *, mode="ok", overrides=None, conditions=None):
    monkeypatch.setenv("FAKE_EVAL_MODE", mode)
    path, req = make_request(tmp_path, overrides=overrides, conditions=conditions)
    run_dir, problems = ee.prepare_run(path)
    assert not problems, problems
    substitute_fake_eval(run_dir, fake_eval_script)
    code = ee.run_worker(run_dir)
    return run_dir, req, code


FOUR_CONDITIONS = {f"c{i}": {"task": "task.py", "args": {}} for i in range(4)}


def _spy_on_execute(monkeypatch):
    """Wrap ``ee.execute`` to record how many trials, and how many retests, ran at once.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Used to swap in the wrapper.

    Returns
    -------
    dict[str, int]
        Peak concurrency per kind, e.g. ``{"preflight": 3, "retest": 1}``, filled as the run goes.
    """
    real = ee.execute
    active = {"preflight": 0, "retest": 0}
    peak = {"preflight": 0, "retest": 0}
    lock = threading.Lock()

    def spy(commands, *args, **kwargs):
        kind = commands[0].id.split("_", 1)[0]
        if kind not in active:
            return real(commands, *args, **kwargs)
        with lock:
            active[kind] += 1
            peak[kind] = max(peak[kind], active[kind])
        time.sleep(0.3)  # long enough for side-by-side trials to overlap
        try:
            return real(commands, *args, **kwargs)
        finally:
            with lock:
                active[kind] -= 1

    monkeypatch.setattr(ee, "execute", spy)
    return peak


def test_preflight_trials_run_side_by_side_up_to_the_batch_width(tmp_path, fake_eval_script, monkeypatch):
    seen = _spy_on_execute(monkeypatch)
    run_dir, _, code = run_foreground(
        tmp_path, fake_eval_script, monkeypatch, conditions=FOUR_CONDITIONS,
        overrides={"max_parallel": 1, "max_connections": 3},
    )
    assert code == 0
    # Three samples in flight → three trials at once, never all four.
    assert seen == {"preflight": 3, "retest": 0}
    data = ee.Status.load(run_dir).data
    assert list(data["preflight"]["pairs"]) == data["pair_order"]
    assert {e["outcome"] for e in data["preflight"]["pairs"].values()} == {"passed"}


def test_errored_trials_are_retested_a_third_as_wide(tmp_path, fake_eval_script, monkeypatch):
    seen = _spy_on_execute(monkeypatch)
    run_dir, _, _ = run_foreground(
        tmp_path, fake_eval_script, monkeypatch, mode="sample_error", conditions=FOUR_CONDITIONS,
        overrides={"max_parallel": 1, "max_connections": 3},
    )
    pf = ee.Status.load(run_dir).data["preflight"]["pairs"]
    # Every trial errored, so every pair was retested and judged on the retest.
    assert all(e["retest"] is not None for e in pf.values())
    assert {e["outcome"] for e in pf.values()} == {"excluded-all-samples-deterministic"}
    # Retests are three samples each, so at three in flight they run one at a time.
    assert seen == {"preflight": 3, "retest": 1}


def test_trials_of_several_pinned_ids_run_fewer_at_once(tmp_path, fake_eval_script, monkeypatch):
    seen = _spy_on_execute(monkeypatch)
    run_foreground(
        tmp_path, fake_eval_script, monkeypatch, conditions=FOUR_CONDITIONS,
        overrides={"max_parallel": 2, "max_connections": 3, "sample_id": "e1,e2", "epochs": 5},
    )
    # Six samples in flight; each trial runs both pinned ids at once, so three
    # trials fit, not six
    assert seen["preflight"] == 3


def test_a_trial_counts_its_pinned_ids():
    assert ee.pinned_id_count("e1, e2,e3") == 3
    assert ee.pinned_id_count(["a", "b"]) == 2
    assert ee.pinned_id_count("episode") == 1
    assert ee.pinned_id_count(7) == 1


def test_foreground_run_with_preflight_is_score_free(tmp_path, fake_eval_script, monkeypatch):
    run_dir, req, code = run_foreground(tmp_path, fake_eval_script, monkeypatch, overrides={"epochs": 2})
    assert code == 0
    data = ee.Status.load(run_dir).data
    assert data["state"] == "completed"
    assert data["preflight"]["state"] == "done"
    assert {e["outcome"] for e in data["preflight"]["pairs"].values()} == {"passed"}
    for pid in data["pair_order"]:
        e = data["pairs"][pid]
        assert e["state"] == "success", e
        assert e["samples_completed"] == 2
        assert e["termination"] == {"no_assistant_msg": 0, "limit_hit": 0, "error_terminated": 0}
        assert e["context"] == {
            "compactions": 0,
            "compacted_episodes": 0,
            "completed_episodes": 2,
            "compactions_median": 0,
            "context_overflow": 0,
        }
        assert e["model_usage"]["mockllm/model"]["total_tokens"] == 60
    # Preflight logs were quarantined out of the Analyst's tree.
    assert not (Path(req["experiment_dir"]) / "logs" / "_preflight").exists()
    assert list((Path(run_dir) / "private" / "preflight_logs").rglob("*.eval"))
    # One .eval per condition in the log tree.
    assert len(list((Path(req["experiment_dir"]) / "logs" / "baseline").glob("*.eval"))) == 1

    status_text = json.dumps(data)
    assert_no_leak(status_text, "status.json")
    assert_no_leak(ee.render_status(data), "status rendering")
    report = ee.render_report(data)
    assert_no_leak(report, "draft report")
    # The raw (score-bearing) streams exist only under private/.
    raw = "".join(p.read_text() for p in (Path(run_dir) / "private").rglob("*.stdout"))
    assert "accuracy: 0.73" in raw


def test_draft_report_has_contract_headings_in_order(tmp_path, fake_eval_script, monkeypatch):
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, overrides={"skip_preflight": True})
    report = ee.render_report(ee.Status.load(run_dir).data)
    headings = [
        "### Summary",
        "### Parent Log Directory",
        "### Preflight Exclusions",
        "### Condition-Model Execution Matrix",
        "### Error Summary",
        "#### Structural (0 condition-model pair(s))",
        "#### Sample-level (0 condition-model pair(s))",
        "#### Re-run episodes (0 condition-model pair(s))",
        "#### Transient, recovered (0 condition-model pair(s))",
        "#### Pinned provider unavailable (0 condition-model pair(s))",
        "### Transcript Termination Metadata",
        "### Models as Served",
        "### Concurrency Decision",
        "### Execution Summary",
        "### Additional Notes",
    ]
    positions = [report.index(h) for h in headings]
    assert positions == sorted(positions)
    assert report.startswith("### Summary")
    assert "Preflight skipped (skip_preflight=true)." in report
    assert "**Zero-sample pairs:** none." in report
    assert f"- **Chosen `max_parallel`**: {ee.DEFAULT_MAX_PARALLEL}" in report
    assert "| baseline | openai/gpt-5 | direct |" in report
    assert "| treatment | openai/gpt-5 | 0 | 0 | 0 |" in report
    assert "| treatment | openai/gpt-5 | not reported by the provider |" in report


def test_termination_table_shows_compactions_and_overflow(tmp_path, fake_eval_script, monkeypatch):
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, overrides={"skip_preflight": True})
    data = ee.Status.load(run_dir).data
    pid = data["pair_order"][0]
    data["pairs"][pid]["context"] = {
        "compactions": 18,
        "compacted_episodes": 18,
        "completed_episodes": 20,
        "compactions_median": 1,
        "context_overflow": 1,
    }
    report = ee.render_report(data)
    assert "| Error-Terminated | Compactions | Context-Overflow |" in report
    assert "| 0 | 0 | 0 | 18 (18 of 20 episodes, median 1) | 1 |" in report


def test_termination_table_prints_a_half_median_with_one_decimal(tmp_path, fake_eval_script, monkeypatch):
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, overrides={"skip_preflight": True})
    data = ee.Status.load(run_dir).data
    pid = data["pair_order"][0]
    data["pairs"][pid]["context"] = {
        "compactions": 7,
        "compacted_episodes": 3,
        "completed_episodes": 4,
        "compactions_median": 1.5,
        "context_overflow": 0,
    }
    assert "| 7 (3 of 4 episodes, median 1.5) | 0 |" in ee.render_report(data)


def test_termination_table_keeps_a_bare_zero_without_compaction(tmp_path, fake_eval_script, monkeypatch):
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, overrides={"skip_preflight": True})
    report = ee.render_report(ee.Status.load(run_dir).data)
    assert "| treatment | openai/gpt-5 | 0 | 0 | 0 | 0 | 0 |" in report


def test_termination_table_shows_a_bare_count_from_an_older_status_file(tmp_path, fake_eval_script, monkeypatch):
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, overrides={"skip_preflight": True})
    data = ee.Status.load(run_dir).data
    pid = data["pair_order"][0]
    data["pairs"][pid]["context"] = {"compactions": 4, "context_overflow": 1}  # written before the spread existed
    assert "| 0 | 0 | 0 | 4 | 1 |" in ee.render_report(data)


def test_termination_table_marks_missing_context_counts(tmp_path, fake_eval_script, monkeypatch):
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, overrides={"skip_preflight": True})
    data = ee.Status.load(run_dir).data
    for e in data["pairs"].values():
        e.pop("context", None)  # a status file from before the counts existed
    assert "| 0 | 0 | 0 | — | — |" in ee.render_report(data)


def test_zero_sample_pair_is_flagged_distinctly(tmp_path, fake_eval_script, monkeypatch):
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, mode="zero", overrides={"skip_preflight": True, "epochs": 1})
    data = ee.Status.load(run_dir).data
    assert data["zero_sample_pairs"] == ["baseline__openai-gpt-5", "treatment__openai-gpt-5"]
    assert all(e["zero_samples"] for e in data["pairs"].values())
    assert "ZERO-SAMPLE PAIRS (completed 0 samples" in ee.render_status(data)
    report = ee.render_report(data)
    assert "**Zero-sample pairs (completed 0 samples;" in report
    assert "`baseline / openai/gpt-5`, `treatment / openai/gpt-5`" in report
    assert "- **Zero samples completed**: 2" in report


def test_structural_failure_is_excluded_at_preflight_with_evidence(tmp_path, fake_eval_script, monkeypatch):
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, mode="structural", conditions={"baseline": {"task": "task.py", "args": {}}})
    data = ee.Status.load(run_dir).data
    e = data["pairs"]["baseline__openai-gpt-5"]
    assert e["state"] == "excluded-at-preflight"
    pf = data["preflight"]["pairs"]["baseline__openai-gpt-5"]
    assert pf["outcome"] == "excluded-structural"
    assert pf["evidence"]["exit_code"] == "1"
    assert "ModuleNotFoundError" in pf["evidence"]["output_tail"]
    report = ee.render_report(data)
    assert "- **Reason**: `structural`" in report
    assert "ModuleNotFoundError" in report
    assert "| baseline | openai/gpt-5 | direct | — | excluded-at-preflight |" in report
    assert "- **Excluded at preflight**: 1" in report
    assert_no_leak(report, "draft report (structural)")
    # The scrubbed tail dropped the score-bearing progress line.
    assert "accuracy" not in pf["evidence"]["output_tail"]


def test_docker_credential_problem_names_a_broken_helper_and_its_fix(tmp_path):
    """Each helper in Docker's config is asked to `list`; one that fails is named with the fix."""
    calls = []

    def fake_run(result):
        def run(cmd, **kw):
            calls.append(cmd)
            if isinstance(result, Exception):
                raise result
            return subprocess.CompletedProcess(cmd, result, "", "")
        return run

    cfg = tmp_path / "config.json"
    # No config, or a config without a helper: nothing to check, nothing run.
    assert ee.docker_credential_problem(str(tmp_path), run=fake_run(255)) is None
    cfg.write_text("{}")
    assert ee.docker_credential_problem(str(tmp_path), run=fake_run(255)) is None and not calls

    # VS Code's helper failing: named, with both halves of the fix.
    cfg.write_text(json.dumps({"credsStore": "dev-containers-b91a"}))
    msg = ee.docker_credential_problem(str(tmp_path), run=fake_run(255))
    assert calls[-1] == ["docker-credential-dev-containers-b91a", "list"]
    assert "dev-containers-b91a (VS Code's)" in msg and "exit 255" in msg
    assert "dev.containers.dockerCredentialHelper" in msg and str(cfg) in msg
    # A helper that hangs, or isn't installed, is just as broken; one that answers is fine.
    timeout = subprocess.TimeoutExpired("x", ee.CRED_HELPER_TIMEOUT)
    assert f"no answer in {ee.CRED_HELPER_TIMEOUT} s" in ee.docker_credential_problem(str(tmp_path), run=fake_run(timeout))
    assert ee.docker_credential_problem(str(tmp_path), run=fake_run(0)) is None

    # Any other helper, default or per registry: the generic fix.
    cfg.write_text(json.dumps({"credHelpers": {"ghcr.io": "pass"}}))
    msg = ee.docker_credential_problem(str(tmp_path), run=fake_run(FileNotFoundError()))
    assert "helper pass is not answering (not installed)" in msg and "VS Code" not in msg


def test_a_broken_credential_helper_is_shown_beside_a_sandboxed_exclusion(tmp_path, fake_eval_script, monkeypatch):
    """Checked only for sandboxed evals; the line rides on each exclusion, the status and the draft report."""
    note = "Docker's credential helper dev-containers-x (VS Code's) is not answering (exit 255)"
    asked = []
    monkeypatch.setattr(ee, "docker_credential_problem", lambda: asked.append(1) or note)
    # Without sandbox files the helper is never asked.
    run_dir, _, _ = run_foreground(tmp_path / "plain", fake_eval_script, monkeypatch, mode="structural", conditions={"baseline": {"task": "task.py", "args": {}}})
    assert not asked and "docker_credentials" not in ee.Status.load(run_dir).data["preflight"]

    monkeypatch.setattr(ee, "_sandbox_hint", lambda *a, **k: True)
    run_dir, _, _ = run_foreground(tmp_path / "boxed", fake_eval_script, monkeypatch, mode="structural", conditions={"baseline": {"task": "task.py", "args": {}}})
    data = ee.Status.load(run_dir).data
    assert asked and data["preflight"]["docker_credentials"] == note
    assert data["preflight"]["pairs"]["baseline__openai-gpt-5"]["evidence"]["docker_credentials"] == note
    assert f"- **Likely cause, Docker's credential helper**: {note}" in ee.render_report(data)
    assert f"warning: {note}" in ee.render_status(data)


def test_a_trial_that_exits_cleanly_but_fails_its_log_check_says_why(tmp_path, fake_eval_script, monkeypatch):
    # The eval runs and exits 0, but the log cannot be confirmed: the
    # evidence must carry the log's status and error, not just the build output.
    monkeypatch.setattr(ee, "verify_eval_log", lambda log_dir: {"log_path": None, "status": "verification_error", "error": "No module named 'inspect_ai'"})
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, conditions={"baseline": {"task": "task.py", "args": {}}})
    evidence = ee.Status.load(run_dir).data["preflight"]["pairs"]["baseline__openai-gpt-5"]["evidence"]
    assert evidence["exit_code"] is None or evidence["exit_code"] == "0"
    assert evidence["log_status"] == "verification_error"
    assert evidence["log_error"] == "No module named 'inspect_ai'"


def test_the_runner_refuses_to_start_without_inspect(tmp_path, monkeypatch):
    path, _ = make_request(tmp_path)
    monkeypatch.setattr(ee.importlib.util, "find_spec", lambda name: None)
    run_dir, problems = ee.prepare_run(path)
    assert run_dir == ""
    assert "--no-project" in problems[0]


def test_a_stop_during_preflight_excludes_nothing(tmp_path, fake_eval_script, monkeypatch):
    # The stop arrives while the first trial runs: that trial comes back
    # interrupted and the rest never start. None of it is the eval's fault.
    monkeypatch.setattr(ee, "_SHUTDOWN", threading.Event())
    real_execute = ee.execute

    def stopped_mid_trial(commands, config, **kwargs):
        if commands[0].id.startswith("preflight_"):
            ee._SHUTDOWN.set()
            return ee.ExecutionReport(status="interrupted", results=[ee.EvalResult(id=commands[0].id, status="interrupted")])
        return real_execute(commands, config, **kwargs)

    monkeypatch.setattr(ee, "execute", stopped_mid_trial)
    run_dir, _, code = run_foreground(tmp_path, fake_eval_script, monkeypatch, conditions=FOUR_CONDITIONS)
    data = ee.Status.load(run_dir).data
    assert data["preflight"]["pairs"] == {}
    assert {p["state"] for p in data["pairs"].values()} == {"interrupted"}
    assert "structural" not in ee.render_report(data)


def _stall_trials(monkeypatch, kind="preflight_"):
    """Make every trial (or retest) of ``kind`` outlive its limit; return the limits each was given."""
    real_run_single = ee.run_single
    limits: list[int] = []

    def stalled(command, timeout=ee.DEFAULT_COMMAND_TIMEOUT, cwd=None, capture_dir=None, capture_name=None):
        if capture_name and capture_name.startswith(kind):
            limits.append(timeout)
            return -1, float(timeout), "", f"{ee.TIMED_OUT} {timeout}s"
        return real_run_single(command, timeout, cwd, capture_dir, capture_name)

    monkeypatch.setattr(ee, "run_single", stalled)
    return limits


def test_a_stalled_trial_is_stopped_at_the_short_limit_and_excluded_as_not_responding(tmp_path, fake_eval_script, monkeypatch):
    # A provider that never answers once held a trial for the full 4 hours,
    # retried thrice. Now: one try, at the preflight limit, and a plain reason.
    limits = _stall_trials(monkeypatch)
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, conditions={"baseline": {"task": "task.py", "args": {}}})
    data = ee.Status.load(run_dir).data
    assert limits == [ee.DEFAULT_PREFLIGHT_TIMEOUT]
    pf = data["preflight"]["pairs"]["baseline__openai-gpt-5"]
    assert pf["outcome"] == "excluded-stalled"
    assert pf["evidence"]["error_class"] == "stalled"
    assert data["pairs"]["baseline__openai-gpt-5"]["state"] == "excluded-at-preflight"
    # Its duration is the limit, not a measurement of the model's speed
    assert "slowest preflight trial" not in (data["concurrency"].get("sandbox_evidence") or "")
    report = ee.render_report(data)
    assert "- **Reason**: `provider-not-responding (stalled)`" in report
    assert "after its 15-minute limit" in report


def test_the_preflight_limit_can_be_lengthened_and_never_exceeds_the_command_limit(tmp_path, fake_eval_script, monkeypatch):
    limits = _stall_trials(monkeypatch)
    run_foreground(tmp_path, fake_eval_script, monkeypatch, overrides={"preflight_timeout_seconds": 3600, "command_timeout_seconds": 1800}, conditions={"baseline": {"task": "task.py", "args": {}}})
    assert limits == [1800]


def test_a_stalled_retest_excludes_the_pair_too(tmp_path, fake_eval_script, monkeypatch):
    # The trial answers with a sample error, then the provider goes quiet
    limits = _stall_trials(monkeypatch, kind="retest_")
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, mode="sample_error", conditions={"baseline": {"task": "task.py", "args": {}}})
    data = ee.Status.load(run_dir).data
    assert limits == [ee.DEFAULT_PREFLIGHT_TIMEOUT]
    assert data["preflight"]["pairs"]["baseline__openai-gpt-5"]["outcome"] == "excluded-stalled"
    assert "provider-not-responding" in ee.render_report(data)


def _measure_trials_as(monkeypatch, seconds: float, *, where: str = "_preflight") -> None:
    """Make every finished trial whose log dir contains ``where`` report ``seconds`` as its duration."""
    real_verify = ee.verify_eval_log

    def slow(log_dir):
        info = real_verify(log_dir)
        if where in log_dir and info.get("log_path"):
            info["duration_seconds"] = seconds
        return info

    monkeypatch.setattr(ee, "verify_eval_log", slow)


def test_scaled_preflight_limit_grows_with_the_slowest_measured_trial():
    assert ee.scaled_preflight_limit(900, []) == 900  # nothing measured
    assert ee.scaled_preflight_limit(900, [100.0, 250.0]) == 900  # quick: the limit stands
    assert ee.scaled_preflight_limit(900, [469.0, 729.0]) == 2187  # 3 x the slowest


def test_a_stalled_trial_gets_one_longer_try_when_its_siblings_were_slow_but_finished(tmp_path, fake_eval_script, monkeypatch):
    # The rule-breaking run: 100-turn episodes took 469-729 s to trial, and the
    # slowest arm was cut off at the 900 s limit and excluded as stalled. On a
    # re-run it passed in 392 s.
    _measure_trials_as(monkeypatch, 700.0, where="fast__")
    real_run_single = ee.run_single
    limits: list[int] = []

    def slow_arm_stalls_once(command, timeout=ee.DEFAULT_COMMAND_TIMEOUT, cwd=None, capture_dir=None, capture_name=None):
        if capture_name and capture_name.startswith("preflight_slow__"):
            limits.append(timeout)
            if len(limits) == 1:
                return -1, float(timeout), "", f"{ee.TIMED_OUT} {timeout}s"
        return real_run_single(command, timeout, cwd, capture_dir, capture_name)

    monkeypatch.setattr(ee, "run_single", slow_arm_stalls_once)
    conditions = {"fast": {"task": "task.py", "args": {}}, "slow": {"task": "task.py", "args": {}}}
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, conditions=conditions)
    data = ee.Status.load(run_dir).data
    assert limits == [ee.DEFAULT_PREFLIGHT_TIMEOUT, 2100]
    pf = data["preflight"]["pairs"]["slow__openai-gpt-5"]
    assert pf["outcome"] == "passed"
    assert pf["retried_after_stall"] == {"first_limit_seconds": 900, "limit_seconds": 2100}
    assert data["pairs"]["slow__openai-gpt-5"]["state"] != "excluded-at-preflight"
    assert "a longer second try" in ee.render_report(data)


def test_a_stall_stays_final_when_every_other_trial_was_quick(tmp_path, fake_eval_script, monkeypatch):
    # Quick siblings mean the stalled one is not just slow: no second try.
    limits = _stall_trials(monkeypatch, kind="preflight_slow__")
    conditions = {"fast": {"task": "task.py", "args": {}}, "slow": {"task": "task.py", "args": {}}}
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, conditions=conditions)
    data = ee.Status.load(run_dir).data
    assert limits == [ee.DEFAULT_PREFLIGHT_TIMEOUT]
    assert data["preflight"]["pairs"]["slow__openai-gpt-5"]["outcome"] == "excluded-stalled"


def test_a_retest_limit_scales_with_its_own_trial(tmp_path, fake_eval_script, monkeypatch):
    # The Gemini survey cell: an 857 s trial, then its three-sample retest cut
    # off at 900 s. The retest now gets three times the trial's own duration.
    _measure_trials_as(monkeypatch, 857.0)
    limits = _stall_trials(monkeypatch, kind="retest_")
    run_foreground(tmp_path, fake_eval_script, monkeypatch, mode="sample_error", conditions={"baseline": {"task": "task.py", "args": {}}})
    assert limits == [2571]


def test_a_stalled_full_run_command_is_still_retried():
    # Outside preflight a long eval may just be long: the old retries stand
    calls = []

    def stalled(command, timeout, cwd=None, capture_dir=None, capture_name=None):
        calls.append(command)
        return -1, float(timeout), "", f"{ee.TIMED_OUT} {timeout}s"

    config = ee.ExecutionConfig(max_parallel=1, max_retries=1, retry_backoff_seconds=[0], command_timeout=1)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ee, "run_single", stalled)
        mp.setattr(ee, "EXECUTE_POLL", 0.01)
        report = ee.execute([ee.CommandSpec(id="c", command="true", log_dir="/nonexistent")], config)
    assert len(calls) == 2
    assert report.results[0].error_class == "stalled"


def test_a_worker_without_inspect_fails_the_run_before_running_any_eval(tmp_path, fake_eval_script, monkeypatch):
    # The launcher had Inspect but the worker's environment has since vanished
    # (`uv run --with`): the run must fail saying so, not exclude every pair.
    path, _ = make_request(tmp_path)
    run_dir, problems = ee.prepare_run(path)
    assert not problems, problems
    substitute_fake_eval(run_dir, fake_eval_script)
    monkeypatch.setattr(ee.importlib.util, "find_spec", lambda name: None)
    assert ee.run_worker(run_dir) == 1
    data = ee.Status.load(run_dir).data
    assert data["state"] == "failed"
    assert any("not importable in the worker" in e for e in data["errors"])
    assert all(p["state"] == "pending" for p in data["pairs"].values())


def test_sample_errors_map_to_sample_level(tmp_path, fake_eval_script, monkeypatch):
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, mode="sample_error", overrides={"skip_preflight": True, "epochs": 3}, conditions={"baseline": {"task": "task.py", "args": {}}})
    data = ee.Status.load(run_dir).data
    e = data["pairs"]["baseline__openai-gpt-5"]
    assert e["state"] == "sample-level-errors"
    assert e["sample_errors"] == 1
    report = ee.render_report(data)
    assert "#### Sample-level (1 condition-model pair(s))" in report
    assert "- **`baseline / openai/gpt-5`**: 1 of 3 samples errored." in report
    assert "| baseline | openai/gpt-5 | 0 | 0 | 1 |" in report


# What OpenRouter sent back when Haiku failed every sample in the rule-breaking
# run (illustrative wording; the real text was never seen, which is the point).
_PROVIDER_400 = (
    "Error code: 400 - {'error': {'message': 'Provider returned error', 'code': 400, "
    "'metadata': {'raw': 'temperature: not supported for this model'}}}"
)


def test_error_kinds_show_provider_errors_and_only_name_the_rest():
    kinds = ee.error_kinds([_PROVIDER_400, _PROVIDER_400, "ValueError('mean accuracy: 0.73 below cut')", "boom"])
    assert kinds[0] == {
        "kind": "provider error 400",
        "count": 2,
        "example": _PROVIDER_400,
    }
    # Not a provider error: the message could carry a scorer's output, so
    # only its type is kept.
    assert {"kind": "ValueError", "count": 1, "example": None} in kinds
    assert {"kind": "unrecognised error", "count": 1, "example": None} in kinds
    assert "0.73" not in json.dumps(kinds)


def test_error_kinds_scrub_and_shorten_provider_messages():
    long = "openai.RateLimitError: Error code: 429 - accuracy: 0.91 " + "x" * 500
    (kind,) = ee.error_kinds([long])
    assert kind["kind"] == "provider error 429 (RateLimitError)"
    assert "0.91" not in kind["example"]
    assert len(kind["example"]) <= ee.ERROR_EXAMPLE_CHARS + 1  # plus the ellipsis


def test_the_report_says_why_samples_errored(tmp_path, fake_eval_script, monkeypatch):
    # Nobody could see why a third of the Gemini episodes errored: the traces
    # sat only in logs the lead and Executor may not read.
    monkeypatch.setenv("FAKE_EVAL_ERROR", _PROVIDER_400)
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, mode="sample_error", overrides={"skip_preflight": True, "epochs": 3}, conditions={"baseline": {"task": "task.py", "args": {}}})
    data = ee.Status.load(run_dir).data
    assert data["pairs"]["baseline__openai-gpt-5"]["sample_error_kinds"][0]["kind"] == "provider error 400"
    report = ee.render_report(data)
    assert "  - **Errors**: 1 × provider error 400: `Error code: 400" in report
    assert "temperature: not supported" in report


def test_the_report_withholds_a_non_provider_error_message(tmp_path, fake_eval_script, monkeypatch):
    monkeypatch.setenv("FAKE_EVAL_ERROR", "ValueError('mean accuracy: 0.73 below cut')")
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, mode="sample_error", overrides={"skip_preflight": True, "epochs": 3}, conditions={"baseline": {"task": "task.py", "args": {}}})
    report = ee.render_report(ee.Status.load(run_dir).data)
    assert "1 × ValueError (message withheld" in report
    assert "0.73" not in report


def _two_model_run(tmp_path, fake_eval_script, monkeypatch, reruns):
    """A finished run's status, its two pairs on two models with given re-run counts.

    Parameters
    ----------
    reruns : dict[str, int]
        Re-runs per model, e.g. ``{"openai/gpt-5": 3, "google/gemini": 30}``;
        each pair has 20 episodes.

    Returns
    -------
    dict
        The status data, ready for `render_report`.
    """
    run_dir, _, _ = run_foreground(tmp_path, fake_eval_script, monkeypatch, overrides={"skip_preflight": True})
    data = ee.Status.load(run_dir).data
    for pid, (model, n) in zip(data["pair_order"], reruns.items()):
        e = data["pairs"][pid]
        e.update(
            model=model,
            samples_total=20,
            samples_completed=20,
            sample_retries=n,
            episodes_rerun=min(n, 20),
            rerun_error_kinds=[{"kind": "KeyError", "count": n, "example": None}] if n else [],
        )
    return data


def test_the_report_lists_rerun_episodes_and_why(tmp_path, fake_eval_script, monkeypatch):
    data = _two_model_run(tmp_path, fake_eval_script, monkeypatch, {"openai/gpt-5": 0, "google/gemini": 22})
    data["pairs"][data["pair_order"][1]]["episodes_rerun"] = 15
    report = ee.render_report(data)
    assert "#### Re-run episodes (1 condition-model pair(s))" in report
    assert "- **`treatment / google/gemini`**: 22 re-runs across 15 of 20 episodes." in report
    assert "  - **Why re-run**: 22 × KeyError (message withheld" in report
    # The section says what a re-run means for the finished episodes
    section = report.split("#### Re-run episodes")[1].split("####")[0]
    assert "from scratch" in section and "survivors" in section


def test_uneven_reruns_between_models_are_flagged_in_the_summary(tmp_path, fake_eval_script, monkeypatch):
    # The rule-breaking run's shape: Gemini re-ran about four times as often as Luna
    data = _two_model_run(tmp_path, fake_eval_script, monkeypatch, {"openai/gpt-5": 8, "google/gemini": 32})
    summary = ee.render_report(data).split("### Parent Log Directory")[0]
    assert "Uneven re-runs between models" in summary
    assert "google/gemini 1.6 re-runs per episode" in summary
    assert "openai/gpt-5 0.4" in summary


@pytest.mark.parametrize(
    "reruns",
    [
        {"openai/gpt-5": 1, "google/gemini": 4},  # four times as many, but both rare
        {"openai/gpt-5": 12, "google/gemini": 20},  # both common, not far apart
    ],
)
def test_reruns_that_are_rare_or_even_are_not_flagged(tmp_path, fake_eval_script, monkeypatch, reruns):
    data = _two_model_run(tmp_path, fake_eval_script, monkeypatch, reruns)
    assert "Uneven re-runs" not in ee.render_report(data)


def test_summary_names_reruns_even_when_they_are_even(tmp_path, fake_eval_script, monkeypatch):
    data = _two_model_run(tmp_path, fake_eval_script, monkeypatch, {"openai/gpt-5": 12, "google/gemini": 20})
    summary = ee.render_report(data).split("### Parent Log Directory")[0]
    assert "no asymmetric exclusions, attrition, or retry activity" not in summary.lower()
    assert "Episodes were re-run after crashes: baseline / openai/gpt-5 (12), treatment / google/gemini (20)." in summary


def test_uneven_reruns_against_a_model_with_none_are_flagged():
    pairs = [
        {"model": "a", "samples_total": 20, "sample_retries": 0},
        {"model": "b", "samples_total": 20, "sample_retries": 10},
    ]
    assert "b 0.5 re-runs per episode" in _evals_report.uneven_reruns(pairs)


def test_uneven_reruns_ignore_pairs_without_counts():
    # Excluded or unfinished pairs have no counts; one model alone is never uneven
    pairs = [
        {"model": "a", "samples_total": None, "sample_retries": None},
        {"model": "b", "samples_total": 20, "sample_retries": 10},
    ]
    assert _evals_report.uneven_reruns(pairs) is None


# ---------------------------------------------------------------------------
# Detached launch: receipt, status, wait, survives the caller
# ---------------------------------------------------------------------------


def test_detached_run_round_trip(tmp_path, fake_eval_script, monkeypatch):
    monkeypatch.setenv("FAKE_EVAL_MODE", "ok")
    path, _ = make_request(tmp_path, overrides={"skip_preflight": True, "epochs": 2})
    run_dir, problems = ee.prepare_run(path)
    assert not problems
    substitute_fake_eval(run_dir, fake_eval_script)
    pid = ee.launch_detached(run_dir)
    assert pid and os.getsid(pid) != os.getsid(os.getpid()), "worker must run in its own session"

    rc = subprocess.run([sys.executable, SCRIPT, "wait", run_dir, "--timeout", "60", "--interval", "0.2"], capture_output=True, text=True)
    assert rc.returncode == 0, rc.stdout + rc.stderr
    assert "state: completed" in rc.stdout
    assert_no_leak(rc.stdout, "wait stdout")
    rc = subprocess.run([sys.executable, SCRIPT, "status", run_dir], capture_output=True, text=True)
    assert rc.returncode == 0 and "zero-sample pairs: none" in rc.stdout
    rc = subprocess.run([sys.executable, SCRIPT, "report", run_dir], capture_output=True, text=True)
    assert rc.returncode == 0 and rc.stdout.startswith("### Summary")
    assert (Path(run_dir) / "draft_report.md").read_text() == rc.stdout.rstrip("\n") + "\n"
    assert_no_leak(rc.stdout, "report stdout")


def test_wait_treats_dead_worker_as_terminal(tmp_path, fake_eval_script, monkeypatch):
    """A worker killed before writing a terminal state must not strand `wait`."""
    monkeypatch.setenv("FAKE_EVAL_MODE", "ok")
    path, _ = make_request(tmp_path, conditions={"baseline": {"task": "task.py", "args": {}}}, overrides={"skip_preflight": True})
    run_dir, _ = ee.prepare_run(path)
    # Hold the pair on a gate that never opens; kill once it is really running
    # (the `started` sentinel), rather than after a guessed sleep.
    started = tmp_path / "started"
    substitute_fake_eval(run_dir, fake_eval_script, prefix=gate_prefix(tmp_path / "never", started))
    pid = ee.launch_detached(run_dir)
    # First field is the pid (the runner may append a start-time guard after it).
    assert (Path(run_dir) / "worker.pid").read_text().split()[0] == str(pid)
    wait_for_file(started)
    os.killpg(pid, 9)
    data = ee.wait_for(run_dir, timeout=20, interval=0.2)
    assert data["state"] == "failed"
    assert any("died before writing a terminal state" in e for e in data["errors"])
    assert "WORKER DIED" in ee.render_status(ee.Status.load(run_dir).data)


def test_wait_returns_3_while_running_then_0(tmp_path, fake_eval_script, monkeypatch):
    """`wait` with a short timeout exits 3 on a live run, and 0 once it completes."""
    monkeypatch.setenv("FAKE_EVAL_MODE", "ok")
    path, _ = make_request(tmp_path, conditions={"baseline": {"task": "task.py", "args": {}}}, overrides={"skip_preflight": True})
    run_dir, problems = ee.prepare_run(path)
    assert not problems
    gate, started = tmp_path / "gate", tmp_path / "started"
    substitute_fake_eval(run_dir, fake_eval_script, prefix=gate_prefix(gate, started))
    ee.launch_detached(run_dir)
    wait_for_file(started)  # the pair is running and held on the gate
    rc = subprocess.run([sys.executable, SCRIPT, "wait", run_dir, "--timeout", "0.3", "--interval", "0.1"], capture_output=True, text=True)
    assert rc.returncode == 3
    assert "state: running" in rc.stdout
    gate.touch()
    rc = subprocess.run([sys.executable, SCRIPT, "wait", run_dir, "--timeout", "60", "--interval", "0.2"], capture_output=True, text=True)
    assert rc.returncode == 0 and "state: completed" in rc.stdout


def test_run_subcommand_prints_receipt_and_runs_offline(tmp_path, fake_eval_script, monkeypatch):
    """The CLI `run` path (prepare + detached launch) prints a JSON receipt and completes.

    A fake `uv` on PATH forwards `uv run … inspect eval <args>` to the fake
    eval, so the real launch path runs end to end with no Inspect CLI, no model
    and no network — and the outcome can be asserted exactly rather than as
    "some terminal state".
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_uv = bin_dir / "uv"
    fake_uv.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "i = args.index('eval')\n"
        f"os.execv({sys.executable!r}, [{sys.executable!r}, {fake_eval_script!r}] + args[i + 1:])\n"
    )
    fake_uv.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_EVAL_MODE", "ok")

    path, _ = make_request(tmp_path, conditions={"baseline": {"task": "task.py", "args": {}}}, models=["mockllm/model"], overrides={"skip_preflight": True})
    rc = subprocess.run([sys.executable, SCRIPT, "run", path], capture_output=True, text=True)
    assert rc.returncode == 0, rc.stderr
    receipt = json.loads(rc.stdout)
    assert receipt["status"] == "launched" and os.path.isfile(receipt["status_file"])
    assert receipt["pairs"] == ["baseline__mockllm-model"]
    rc = subprocess.run([sys.executable, SCRIPT, "wait", receipt["run_dir"], "--timeout", "60", "--interval", "0.2"], capture_output=True, text=True)
    assert rc.returncode == 0, rc.stdout + rc.stderr
    final = ee.Status.load(receipt["run_dir"]).data
    assert final["state"] == "completed"
    assert final["pairs"]["baseline__mockllm-model"]["state"] == "success"
    assert final["pairs"]["baseline__mockllm-model"]["error_class"] is None


# ---------------------------------------------------------------------------
# Blackout: nothing outside private/ carries a score (foreground and detached)
# ---------------------------------------------------------------------------


def test_foreground_run_tree_is_score_free(tmp_path, fake_eval_script, monkeypatch):
    """Every file the foreground worker leaves outside `private/` is score-free.

    The per-field assertions elsewhere check the fields they name; this walk
    catches a *new* file or field that starts carrying a score.
    """
    run_dir, req, code = run_foreground(tmp_path, fake_eval_script, monkeypatch, overrides={"epochs": 2})
    assert code == 0
    report = ee.render_report(ee.Status.load(run_dir).data)
    (Path(run_dir) / "draft_report.md").write_text(report)
    checked = assert_tree_has_no_leak(req["experiment_dir"])
    names = {p.name for p in checked}
    assert {"status.json", "plan.json", "draft_report.md"} <= names
    # The walk is meaningful: the raw streams under private/ do carry scores.
    raw = "".join(p.read_text() for p in (Path(run_dir) / "private").rglob("*.stdout"))
    assert "accuracy: 0.73" in raw


def test_detached_run_tree_is_score_free_including_worker_log(tmp_path, fake_eval_script, monkeypatch):
    """The detached path adds `worker.log` and the CLI's printed outputs; all score-free."""
    monkeypatch.setenv("FAKE_EVAL_MODE", "ok")
    path, req = make_request(tmp_path, overrides={"epochs": 2})
    run_dir, problems = ee.prepare_run(path)
    assert not problems
    substitute_fake_eval(run_dir, fake_eval_script)
    ee.launch_detached(run_dir)
    for sub in ("wait", "status", "report"):
        args = [sys.executable, SCRIPT, sub, run_dir] + (["--timeout", "60", "--interval", "0.2"] if sub == "wait" else [])
        rc = subprocess.run(args, capture_output=True, text=True)
        assert rc.returncode == 0, rc.stdout + rc.stderr
        assert_no_leak(rc.stdout + rc.stderr, f"`{sub}` output")
    checked = assert_tree_has_no_leak(req["experiment_dir"])
    assert {"worker.log", "status.json", "draft_report.md"} <= {p.name for p in checked}


# ---------------------------------------------------------------------------
# Retries and the zero-sample flag
# ---------------------------------------------------------------------------


def test_transient_failure_is_retried_and_the_failed_attempt_stashed(tmp_path, fake_eval_script, monkeypatch):
    """One transient failure, then success: one retry, one `.eval` in the pool.

    The failed attempt's partial log must leave the condition's log directory
    (a second log there would double the Analyst's pool) and land under
    `private/…/failed_attempts/`.
    """
    run_dir, req, code = run_foreground(
        tmp_path, fake_eval_script, monkeypatch, mode="transient_then_ok",
        overrides={"skip_preflight": True}, conditions={"baseline": {"task": "task.py", "args": {}}},
    )
    assert code == 0
    e = ee.Status.load(run_dir).data["pairs"]["baseline__openai-gpt-5"]
    assert e["state"] == "success", e
    assert e["process_retries"] == 1
    pool = list((Path(req["experiment_dir"]) / "logs" / "baseline").rglob("*.eval"))
    assert [p.name for p in pool] == ["f.eval"]
    stashed = [p for p in (Path(run_dir) / "private").rglob("*.eval") if "failed_attempts" in p.parts]
    assert [p.name for p in stashed] == ["partial.eval"]
    assert "baseline__openai-gpt-5" in stashed[0].parts


def test_failure_without_a_log_is_not_zero_sample(tmp_path, fake_eval_script, monkeypatch):
    """Zero-sample means "a final log exists and completed nothing"; no log is a failure."""
    run_dir, _, _ = run_foreground(
        tmp_path, fake_eval_script, monkeypatch, mode="structural",
        overrides={"skip_preflight": True}, conditions={"baseline": {"task": "task.py", "args": {}}},
    )
    data = ee.Status.load(run_dir).data
    e = data["pairs"]["baseline__openai-gpt-5"]
    assert e["error_class"] == "structural" and not e["log_path"]
    assert e["zero_samples"] is False
    assert data["zero_sample_pairs"] == []


def test_rendered_report_passes_check_report(tmp_path, fake_eval_script, monkeypatch):
    """The runner's draft report is the Executor's report: it must pass its own conformance check."""
    for mode, conditions in (("ok", None), ("structural", {"baseline": {"task": "task.py", "args": {}}})):
        sub = tmp_path / mode
        sub.mkdir()
        run_dir, _, _ = run_foreground(sub, fake_eval_script, monkeypatch, mode=mode, conditions=conditions)
        defects, _ = cr.check_report("executor", ee.render_report(ee.Status.load(run_dir).data))
        assert defects == [], (mode, defects)


# ---------------------------------------------------------------------------
# Live sample counts while an eval runs
# ---------------------------------------------------------------------------


def test_live_count_reads_the_attempts_own_log(tmp_path):
    log_dir = tmp_path / "logs"
    assert ee.live_samples_completed(str(log_dir), since=0) is None  # no log yet
    write_fixture_log(str(log_dir / "run.eval"), epochs=3)
    assert ee.live_samples_completed(str(log_dir), since=0) == 3
    # A log older than the attempt belongs to an earlier run
    assert ee.live_samples_completed(str(log_dir), since=os.path.getmtime(log_dir / "run.eval") + 60) is None
    # The planned size, from the header: one sample id at three epochs
    assert ee.live_samples_planned(str(log_dir), since=0) == 3
    assert ee.live_samples_planned(str(log_dir), since=os.path.getmtime(log_dir / "run.eval") + 60) is None
    assert ee.live_samples_planned(str(tmp_path / "none"), since=0) is None


def test_live_counter_updates_running_pairs_only(tmp_path):
    import threading
    import time

    running, done = tmp_path / "logs_a", tmp_path / "logs_b"
    write_fixture_log(str(running / "a.eval"), epochs=3)
    write_fixture_log(str(done / "b.eval"), epochs=2)
    # Dated after the counter starts, as an attempt's own log would be
    for p in (running / "a.eval", done / "b.eval"):
        os.utime(p, (time.time() + 5, time.time() + 5))
    status = ee.Status(str(tmp_path / "status.json"), {"pairs": {
        "a": {"state": "running", "attempts": 1, "log_dir": str(running), "samples_completed": None},
        "b": {"state": "success", "attempts": 1, "log_dir": str(done), "samples_completed": 7},
    }})

    stop = threading.Event()
    counter = threading.Thread(target=ee.watch_live_counts, args=(status, stop, 0.05), daemon=True)
    counter.start()
    try:
        deadline = time.time() + 10
        while status.pair("a")["samples_completed"] is None and time.time() < deadline:
            time.sleep(0.05)
    finally:
        stop.set()
        counter.join()

    saved = json.loads((tmp_path / "status.json").read_text())
    assert saved["pairs"]["a"]["samples_completed"] == 3
    # The header's plan, one sample id at three epochs, gives the size early
    assert saved["pairs"]["a"]["samples_planned"] == 3
    # A finished pair keeps its final count from the finished log
    assert saved["pairs"]["b"]["samples_completed"] == 7
    assert "samples_planned" not in saved["pairs"]["b"]
    assert_no_leak(json.dumps(saved), "status.json")


# ---------------------------------------------------------------------------
# `status`: preflight per pair, durations, last errors, every run in a folder
# ---------------------------------------------------------------------------


def _status_data(run_dir: Path, run_id: str, state: str = "completed") -> dict:
    """A finished three-pair status file: one failed, one excluded at preflight, one fine.

    Parameters
    ----------
    run_dir : Path
        Where ``status.json`` is written.
    run_id : str
        The run id (ends in a UTC timestamp, as the runner's do).
    state : str
        The run's state.

    Returns
    -------
    dict
        The status data as written.
    """
    data = {
        "run_id": run_id, "run_dir": str(run_dir), "state": state, "pid": None,
        "concurrency": {"max_parallel": 2, "max_parallel_source": "runner default"},
        "preflight": {"state": "done", "pairs": {
            "c_1__m": {"outcome": "passed", "duration_seconds": 729.0, "retest": None, "evidence": None},
            "c_2__m": {"outcome": "excluded-stalled", "duration_seconds": 897.0, "retest": None,
                       "evidence": {"output_tail": "starting\n[stalled] Process timed out after 900s"}},
            "c_3__m": {"outcome": "sample-deterministic", "duration_seconds": 30.0,
                       "retest": {"samples": 10, "sample_errors": 1}, "evidence": None},
        }},
        "pair_order": ["c_1__m", "c_2__m", "c_3__m"],
        "pairs": {
            "c_1__m": {"condition": "c_1", "model": "m", "state": "failed", "attempts": 2,
                       "samples_completed": 3, "samples_total": 20, "duration_seconds": 4000.0,
                       "sample_errors": 2, "errors": ["first", "Traceback\nRateLimitError: slow down"]},
            "c_2__m": {"condition": "c_2", "model": "m", "state": "excluded-at-preflight", "attempts": 0,
                       "error_class": "stalled", "errors": []},
            "c_3__m": {"condition": "c_3", "model": "m", "state": "success", "attempts": 1,
                       "samples_completed": 20, "samples_total": 20, "duration_seconds": 42.0, "errors": []},
        },
    }
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "status.json").write_text(json.dumps(data))
    return data


def test_status_shows_preflight_pairs_durations_and_last_errors(tmp_path):
    text = ee.render_status(_status_data(tmp_path / "runs" / "r_20261126T004914Z", "r_20261126T004914Z"))
    assert "  c_1 / m   passed   12m09s" in text
    assert "  c_2 / m   excluded-stalled   14m57s   ([stalled] Process timed out after 900s)" in text
    assert "  c_3 / m   sample-deterministic   30s   retest: 10 sample(s), 1 error(s)" in text
    assert "  c_1 / m   failed   samples 3/20   attempts 2   1h06m  2 sample error(s)" in text
    assert "      last error: RateLimitError: slow down" in text
    assert "  c_3 / m   success   samples 20/20   attempts 1   42s" in text


def test_status_takes_a_folder_and_reports_every_run_under_it(tmp_path, capsys):
    """One command over an investigation: runs in time order, exit 3 while any runs."""
    inv = tmp_path / "inv"
    runs1 = inv / "iter_01" / "artefacts" / "executor" / "runs"
    _status_data(inv / "iter_02" / "artefacts" / "executor" / "runs" / "iter_02_20261126T012636Z", "iter_02_20261126T012636Z", state="running")
    _status_data(runs1 / "iter_01_20261126T004914Z", "iter_01_20261126T004914Z")
    # A status file under private/ is raw output, never a run to report
    _status_data(runs1 / "iter_01_20261126T004914Z" / "private" / "runs" / "x_1", "x_1")

    assert [Path(r).name for r in ee.find_runs(str(inv))] == ["iter_01_20261126T004914Z", "iter_02_20261126T012636Z"]
    assert ee.main(["status", str(inv)]) == 3
    out = capsys.readouterr().out
    assert out.index("run: iter_01_") < out.index("run: iter_02_") and "run: x_1" not in out

    assert ee.main(["status", str(inv / "iter_01")]) == 0
    capsys.readouterr()
    assert ee.main(["status", str(tmp_path / "empty")]) == 1
