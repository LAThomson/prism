"""Live retuning of running conditions as the run's share of the machine changes.

A condition's samples in flight used to be fixed when it started, so one
started while the machine was crowded stayed small for hours after the other
runs had finished. Inspect's control channel (`inspect ctl`) can change a
running eval's sample and connection limits without stopping it, so the
engine rechecks the share every so often and retunes each running condition
to it. These tests drive the control-channel helpers with a stand-in for the
`inspect ctl` commands, and the engine with a stand-in for each eval.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time

import execute_evals as ee

# --- Talking to Inspect's control channel ----------------------------------------


def _task(task_id, log_location, status="running"):
    return {"task_id": task_id, "log_location": log_location, "status": status}


def test_a_running_task_is_found_by_its_condition_log_folder(tmp_path):
    ours = tmp_path / "logs" / "c_a"
    tasks = [
        _task("other", "/elsewhere/logs/c_a/x.eval"),
        _task("finished", f"{ours}/old.eval", status="success"),
        _task("ours", f"{ours}/2026-12-02_task_ours.eval"),
    ]
    assert ee.find_ctl_task(tasks, str(ours))["task_id"] == "ours"
    # A sibling folder sharing the name's start is not ours
    assert ee.find_ctl_task([_task("c_ab", f"{tmp_path}/logs/c_ab/x.eval")], str(ours)) is None
    assert ee.find_ctl_task([], str(ours)) is None


def test_the_control_commands_run_in_the_eval_commands_own_environment():
    command = "uv run --with openai==2.8.1 inspect eval task.py --model m --max-connections 5"
    assert ee.ctl_prefix(command) == ["uv", "run", "--with", "openai==2.8.1", "inspect", "ctl"]
    assert ee.ctl_prefix("bash -c 'something else'") is None


# The view `inspect ctl config TASK --json` gives of a running rule-breaking
# condition launched with --max-connections 2 (trimmed)
CONFIG_VIEW = {
    "knobs": {
        "max_samples": {"scope": "task", "limit": 2, "in_use": 2, "adjustable": True},
        "concurrency": {"scope": "process", "keys": [
            {"name": "docker", "limit": 192, "in_use": 2, "adjustable": True},
            {"name": "openrouter/google/gemini-2.5-flash-lite", "limit": 2, "in_use": 0, "adjustable": True},
            {"name": "openrouter/google/gemini-3.1-flash-lite", "limit": 2, "in_use": 2, "adjustable": True},
            {"name": "openrouter/google/gemini-3.1-flash-lite_count_tokens", "limit": 2, "in_use": 0, "adjustable": True},
            {"name": "subprocesses", "limit": 96, "in_use": 0, "adjustable": True},
        ]},
    },
}


def test_a_retune_sets_samples_and_each_models_connections_in_calls_of_their_own():
    # `--key` takes one limit per call (Inspect keeps only the last given),
    # so every model gets its own call; sandboxes, subprocesses and token
    # counting are left alone
    calls = ee.retune_calls("T1", CONFIG_VIEW, 8)
    assert all(c[:2] == ["config", "T1"] and "--reason" in c and "--json" in c for c in calls)
    assert calls[0][calls[0].index("--max-samples") + 1] == "8" and "--key" not in calls[0]
    keys = [(c[c.index("--key") + 1], c[c.index("--key") + 2]) for c in calls[1:]]
    assert keys == [("openrouter/google/gemini-2.5-flash-lite", "8"), ("openrouter/google/gemini-3.1-flash-lite", "8")]
    assert all(c.count("--key") == 1 for c in calls[1:])


def _fake_ctl(tasks, applied=True, fail=None):
    """Stand in for `subprocess.run` on `inspect ctl` commands; records each call."""
    calls = []

    def run(argv, cwd=None, capture_output=True, text=True, timeout=None):
        calls.append(argv)
        verb = argv[argv.index("ctl") + 1:]
        if fail and fail in verb:
            return subprocess.CompletedProcess(argv, 2, "", "No such command 'ctl'.")
        if verb[:2] == ["task", "list"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"tasks": tasks}), "")
        if verb[0] == "config" and "--reason" not in verb:  # a view, not a change
            return subprocess.CompletedProcess(argv, 0, json.dumps(CONFIG_VIEW), "")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"applied": applied}), "")

    return run, calls


def _cmd(tmp_path, cid):
    return ee.CommandSpec(id=cid, command=f"uv run inspect eval t.py --max-connections 2", log_dir=str(tmp_path / cid), cwd=str(tmp_path))


def test_running_conditions_are_retuned_through_one_task_listing(tmp_path):
    run, calls = _fake_ctl([_task("TA", f"{tmp_path}/a/x.eval"), _task("TB", f"{tmp_path}/b/x.eval")])
    outcomes = ee.retune_conditions([(_cmd(tmp_path, "a"), 8), (_cmd(tmp_path, "b"), 8)], run=run)
    assert outcomes == {"a": "applied", "b": "applied"}
    assert sum(1 for c in calls if "list" in c) == 1
    sets = [c for c in calls if "--max-samples" in c or "--key" in c]
    assert [c[c.index("config") + 1] for c in sets] == ["TA"] * 3 + ["TB"] * 3


def test_a_condition_still_starting_is_absent_and_one_that_cannot_be_retuned_failed(tmp_path):
    # Not started yet (or still in start-up): no task to retune, try later
    run, _ = _fake_ctl([])
    assert ee.retune_conditions([(_cmd(tmp_path, "a"), 8)], run=run) == {"a": "absent"}
    # An Inspect too old for `inspect ctl`: failed, nothing raised
    run, _ = _fake_ctl([], fail="task")
    assert ee.retune_conditions([(_cmd(tmp_path, "a"), 8)], run=run) == {"a": "failed"}
    # Inspect refused the change
    run, _ = _fake_ctl([_task("TA", f"{tmp_path}/a/x.eval")], applied=False)
    assert ee.retune_conditions([(_cmd(tmp_path, "a"), 8)], run=run) == {"a": "failed"}


# --- The engine rechecking the share ---------------------------------------------


def _engine(monkeypatch, durations):
    """Stand in for each eval subprocess and its log check; records starts."""
    seen = {"started": [], "at": {}}
    lock = threading.Lock()

    def run_single(command, timeout, cwd, capture_dir, capture_name):
        with lock:
            seen["started"].append((capture_name.split(".attempt")[0], command))
            seen["at"][capture_name.split(".attempt")[0]] = time.monotonic()
        time.sleep(durations[capture_name.split(".attempt")[0]])
        return 0, 0.1, "", ""

    monkeypatch.setattr(ee, "run_single", run_single)
    monkeypatch.setattr(ee, "verify_eval_log", lambda log_dir: {"log_path": f"{log_dir}/x.eval", "status": "success"})
    monkeypatch.setattr(ee, "EXECUTE_POLL", 0.02)
    monkeypatch.setattr(ee, "RETUNE_INTERVAL", 0.05)
    return seen


def _config():
    return ee.ExecutionConfig(max_parallel=2, max_retries=0, retry_backoff_seconds=[0], command_timeout=30)


def _commands(tmp_path, ids):
    return [ee.CommandSpec(id=i, command=f"inspect eval {i} --max-connections 5", log_dir=str(tmp_path / i)) for i in ids]


def test_a_long_condition_grows_once_its_neighbour_finishes(tmp_path, monkeypatch):
    # Two conditions share 20 in flight at 10 each; once "short" ends, "long"
    # is retuned to the whole 20 while it runs, and only once
    _engine(monkeypatch, {"short": 0.1, "long": 0.6})
    retunes = []

    def size_launch(unfinished):
        return ee.split_in_flight(20, unfinished)

    def retune(changes):
        retunes.extend((cmd.id, n) for cmd, n in changes)
        return {cmd.id: "applied" for cmd, _ in changes}

    events = []
    report = ee.execute(_commands(tmp_path, ["short", "long"]), _config(), size_launch=size_launch, retune=retune,
                        on_event=lambda kind, payload: events.append((kind, payload)))
    assert [r.status for r in report.results] == ["success", "success"]
    assert retunes == [("long", 20)]
    assert ("retune", {"id": "long", "connections": 20}) in events


def test_a_retune_that_keeps_failing_is_given_up_on(tmp_path, monkeypatch):
    _engine(monkeypatch, {"short": 0.05, "long": 0.8})
    tries = []

    def retune(changes):
        tries.extend(cmd.id for cmd, _ in changes)
        return {cmd.id: "failed" for cmd, _ in changes}

    ee.execute(_commands(tmp_path, ["short", "long"]), _config(), size_launch=lambda u: ee.split_in_flight(20, u), retune=retune)
    assert tries == ["long"] * ee.RETUNE_GIVE_UP


def test_a_condition_still_starting_up_is_tried_again_without_giving_up(tmp_path, monkeypatch):
    # Absent for its first few checks (its sandbox still building), then
    # listed: it is retuned, however many checks it missed
    _engine(monkeypatch, {"short": 0.05, "long": 0.9})
    tries = []

    def retune(changes):
        tries.extend(cmd.id for cmd, _ in changes)
        return {cmd.id: ("absent" if len(tries) <= ee.RETUNE_GIVE_UP + 1 else "applied") for cmd, _ in changes}

    events = []
    ee.execute(_commands(tmp_path, ["short", "long"]), _config(), size_launch=lambda u: ee.split_in_flight(20, u), retune=retune,
               on_event=lambda kind, payload: events.append((kind, payload)))
    assert len(tries) == ee.RETUNE_GIVE_UP + 2
    assert ("retune", {"id": "long", "connections": 20}) in events


def test_a_slow_retune_does_not_hold_up_finishes_or_starts(tmp_path, monkeypatch):
    # The retune talks to Inspect for a long while; meanwhile "b" finishes
    # and "c" starts in its slot straight away
    seen = _engine(monkeypatch, {"a": 1.0, "b": 0.1, "c": 0.05})
    retune_ended = []

    def retune(changes):
        time.sleep(0.8)
        retune_ended.append(time.monotonic())
        return {}

    # The share grows just after "a" and "b" start, so a retune falls due
    t0 = time.monotonic()
    ee.execute(_commands(tmp_path, ["a", "b", "c"]), _config(), retune=retune,
               size_launch=lambda u: (2, 5 if time.monotonic() < t0 + 0.03 else 7))
    assert [cid for cid, _ in seen["started"]] == ["a", "b", "c"]
    assert retune_ended and seen["at"]["c"] < retune_ended[0]


def test_the_concurrency_decision_lists_each_live_retune():
    from _evals_report import concurrency_section

    data = {"concurrency": {"max_parallel": 2, "max_parallel_source": "runner default", "resources": {}, "auto": {
        "capacity": 80, "basis": "cap",
        "launches": [{"pair": "c_a__m", "in_flight": 8, "conditions_at_once": 2, "connections": 4, "live_runs": 3}],
        "retunes": [{"pair": "c_a__m", "at": "2026-12-02T06:00:00+00:00", "in_flight": 80, "live_runs": 1, "connections": 80}],
    }}}
    assert "- **Live retunes**: c_a__m: to 80 at 2026-12-02T06:00:00+00:00 (live runs 1)" in concurrency_section(data, None)
    # A run that never retuned says so
    del data["concurrency"]["auto"]["retunes"]
    assert "- **Live retunes**: none" in concurrency_section(data, None)


def test_a_hand_set_runs_status_and_report_show_the_share_it_holds_now():
    from _evals_report import concurrency_section, status_text

    data = {"run_id": "r", "state": "running", "concurrency": {
        "max_parallel": 6, "max_parallel_source": "request overrides", "max_connections": 13, "max_connections_source": "request overrides",
        "resources": {}, "ceiling": {
            "level": 78, "capacity": 80, "basis": "cap",
            "launches": [{"pair": "c_a__m", "in_flight": 20, "conditions_at_once": 6, "connections": 3, "live_runs": 4}],
            "retunes": [{"pair": "c_a__m", "at": "t", "in_flight": 78, "live_runs": 1, "connections": 13}],
        }}, "pairs": {}}
    assert "concurrency: hand-set 78, now 78 in flight (live runs 1)" in status_text(data, pid=None, alive=True, died=False)
    defaults = ee.RunnerDefaults(max_parallel=2, max_connections=5, preflight_timeout=900, preflight_slow_factor=3)
    assert "- **Chosen `max_parallel`**: 6 (hand-set; at most this many conditions at once)" in concurrency_section(data, defaults)


def test_without_a_retune_rule_conditions_keep_their_launch_size(tmp_path, monkeypatch):
    seen = _engine(monkeypatch, {"a": 0.05, "b": 0.2})
    report = ee.execute(_commands(tmp_path, ["a", "b"]), _config(), size_launch=lambda u: ee.split_in_flight(20, u))
    assert [r.status for r in report.results] == ["success", "success"]
    assert len(seen["started"]) == 2
