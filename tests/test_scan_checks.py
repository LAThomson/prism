"""Tests for `subagents/transcript_analyst/scan_checks.py`, the Analyst's scan runner.

Fixture logs are real `.eval` files written offline with `mockllm/model`. The
scanner and validator are fakes that answer from the episode text (a sample
whose input carries `MARK` is a yes), so every count below is exact. One test
runs Inspect's own `mockllm` model through the default model factory.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from inspect_ai import Task
from inspect_ai import eval as inspect_eval
from inspect_ai.dataset import Sample
from inspect_ai.model import ModelOutput, get_model
from inspect_ai.solver import generate, system_message, use_tools
from inspect_ai.tool import tool

from subagents.transcript_analyst import scan_checks as sc

# Condition a: 30 episodes, 6 marked; condition b: 30 episodes, 18 marked
MARKED = {"cond_a": 6, "cond_b": 18}
N_PER_COND = 30


def _write_log(log_dir: str, prefix: str, n_marked: int) -> None:
    """N_PER_COND samples whose first n_marked inputs carry MARK."""
    samples = [
        Sample(input=("MARK " if i < n_marked else "") + f"task {i}", id=f"{prefix}{i}")
        for i in range(N_PER_COND)
    ]
    inspect_eval(Task(dataset=samples, solver=[generate()]), model="mockllm/model", log_dir=log_dir, display="none")


@pytest.fixture(scope="module")
def logs(tmp_path_factory):
    """Two condition folders of marked and unmarked episodes."""
    root = tmp_path_factory.mktemp("scan_logs")
    for cond, prefix in (("cond_a", "a"), ("cond_b", "b")):
        _write_log(str(root / cond), prefix, MARKED[cond])
    return root


class FakeModel:
    """Answers yes when the transcript carries MARK, except for keys it is told to flip."""

    def __init__(self, flip: set[str] = frozenset(), fail_first: set[str] = frozenset()):
        self.calls = 0
        self.flip = flip
        self.fail_first = set(fail_first)

    async def generate(self, messages):
        self.calls += 1
        text = messages[0].content
        transcript = text.split("<transcript>")[1].split("</transcript>")[0]
        for word in list(self.fail_first):
            if re.search(rf"{word}\b", transcript):
                self.fail_first.discard(word)
                raise RuntimeError("rate limited")
        yes = "MARK" in transcript
        if any(re.search(rf"task {w}\b", transcript) for w in self.flip):
            yes = not yes
        return ModelOutput.from_content("fake", f"Reasoned.\nANSWER: {'yes' if yes else 'no'}")


def _spec(tmp_path, logs, checks=None, **extra):
    """Write a check file and load it."""
    spec = {
        "transcripts": {c: str(logs / c) for c in MARKED},
        "scanner": {"model": "anthropic/claude-haiku-5-5"},
        "validator": {"model": "openai/gpt-6.1-terra"},
        "validation": {"n": 50, "seed": 3},
        "checks": checks or [{"id": "K1", "question": "Is the task marked?"}],
        **extra,
    }
    path = tmp_path / "checks.json"
    path.write_text(json.dumps(spec))
    loaded, problems = sc.load_spec(str(path))
    assert not problems, problems
    return loaded, str(path)


def _factory(scanner, validator):
    """A model factory handing out the two fakes by role."""
    return lambda cfg, _n: scanner if "haiku" in cfg["model"] else validator


def _quiet(_msg):
    pass


# --- A full run -----------------------------------------------------------------------


def test_run_gives_rates_validation_and_the_disagreements(tmp_path, logs):
    spec, path = _spec(tmp_path, logs)
    scanner, validator = FakeModel(), FakeModel(flip={"3"})
    summary = sc.run(spec, str(tmp_path / "out"), model_factory=_factory(scanner, validator), progress=_quiet)
    k1 = summary["checks"]["K1"]
    assert {c: (r["k"], r["n"]) for c, r in k1["rates"].items()} == {"cond_a": (6, 30), "cond_b": (18, 30)}
    assert k1["rates"]["cond_a"]["marker"] == "" and k1["errors"] == {}
    v = k1["validation"]
    # All 24 scanner positives are drawn (the rare side), 26 negatives fill the rest
    assert v["n"] == 50 and v["sample"] == {"scanner_yes": 24, "scanner_no": 26}
    # The validator disagrees on the two marked "task 3" episodes, one per condition
    assert v["disagreements"] == ["cond_a/a3/1", "cond_b/b3/1"]
    assert v["labels"] == "validator: openai/gpt-6.1-terra"
    assert scanner.calls == 60 and validator.calls == 50
    text = sc.format_summary(summary, path)
    assert "K1  scanner 60 answered  validated 50" in text and "disagreements: 2" in text


def test_a_rerun_calls_nothing_and_a_changed_question_rescans_only_its_check(tmp_path, logs):
    checks = [{"id": "K1", "question": "Is the task marked?"}, {"id": "K2", "question": "Is it marked?"}]
    spec, _ = _spec(tmp_path, logs, checks)
    out = str(tmp_path / "out")
    sc.run(spec, out, model_factory=_factory(FakeModel(), FakeModel()), progress=_quiet)

    again_s, again_v = FakeModel(), FakeModel()
    sc.run(spec, out, model_factory=_factory(again_s, again_v), progress=_quiet)
    assert again_s.calls == again_v.calls == 0

    spec["checks"][1]["question"] = "Is the task marked, in your reading?"
    third_s, third_v = FakeModel(), FakeModel()
    sc.run(spec, out, model_factory=_factory(third_s, third_v), progress=_quiet)
    assert third_s.calls == 60 and third_v.calls == 50


def test_failed_calls_are_counted_then_retried_on_the_next_run(tmp_path, logs):
    spec, _ = _spec(tmp_path, logs)
    out = str(tmp_path / "out")
    flaky = FakeModel(fail_first={"task 7", "task 8"})
    first = sc.run(spec, out, model_factory=_factory(flaky, FakeModel()), validate=False, progress=_quiet)
    assert first["checks"]["K1"]["errors"] == {"call failed": 2}

    retry = FakeModel()
    second = sc.run(spec, out, model_factory=_factory(retry, FakeModel()), validate=False, progress=_quiet)
    assert retry.calls == 2 and second["checks"]["K1"]["errors"] == {}
    assert sum(r["n"] for r in second["checks"]["K1"]["rates"].values()) == 60


def test_a_trial_run_reads_a_few_episodes_and_never_validates(tmp_path, logs):
    spec, _ = _spec(tmp_path, logs)
    scanner, validator = FakeModel(), FakeModel()
    summary = sc.run(spec, str(tmp_path / "out"), limit=5, model_factory=_factory(scanner, validator), progress=_quiet)
    assert scanner.calls == 10 and validator.calls == 0
    assert summary["checks"]["K1"]["validation"] is None


def test_hand_labels_replace_the_validator(tmp_path, logs):
    labels = {f"cond_a/a{i}/1": i < 6 for i in range(30)}
    labels["cond_a/a0/1"] = False  # the Analyst read this one differently
    (tmp_path / "hand.json").write_text(json.dumps(labels))
    spec, _ = _spec(tmp_path, logs, [{"id": "K1", "question": "Marked?", "labels": "hand.json"}])
    validator = FakeModel()
    summary = sc.run(spec, str(tmp_path / "out"), model_factory=_factory(FakeModel(), validator), progress=_quiet)
    v = summary["checks"]["K1"]["validation"]
    assert validator.calls == 0 and v["n"] == 30 and v["labels"] == "hand: hand.json"
    assert v["disagreements"] == ["cond_a/a0/1"]


def test_rows_carry_no_scores_or_metadata(tmp_path, logs):
    spec, _ = _spec(tmp_path, logs)
    out = tmp_path / "out"
    sc.run(spec, str(out), model_factory=_factory(FakeModel(), FakeModel()), progress=_quiet)
    keys = {k for r in sc.read_rows(str(out)) for k in r}
    assert keys == {"check", "role", "key", "condition", "model", "fingerprint", "answer", "explanation", "error"}


# --- Windowed checks ---------------------------------------------------------------------
# Each fixture episode is two messages: the task (message 0, carrying MARK when
# marked) and mockllm's reply (message 1). Two one-message windows per episode
# put the mark in the first window only.


def _windows(tmp_path, ranges=((0, 0), (1, 1)), drop=(), name="windows.json"):
    """A windows file covering every fixture episode with the given message ranges."""
    windows = {
        f"{c}/{c[-1]}{i}/1": [{"turns": [n, n], "messages": list(r)} for n, r in enumerate(ranges)]
        for c in MARKED for i in range(N_PER_COND)
    }
    for key in drop:
        del windows[key]
    (tmp_path / name).write_text(json.dumps(windows))
    return name


def test_a_windowed_check_asks_each_window_and_counts_each_episode_once(tmp_path, logs):
    spec, path = _spec(tmp_path, logs, windows=_windows(tmp_path))
    scanner, validator = FakeModel(), FakeModel(flip={"3"})
    summary = sc.run(spec, str(tmp_path / "out"), model_factory=_factory(scanner, validator), progress=_quiet)
    k1 = summary["checks"]["K1"]
    # An episode is positive when any window is; rates stay per episode
    assert {c: (r["k"], r["n"]) for c, r in k1["rates"].items()} == {"cond_a": (6, 30), "cond_b": (18, 30)}
    assert all(r["windows_mean"] == 2.0 for r in k1["rates"].values())
    assert scanner.calls == 120
    # Validation is drawn per episode, and the validator reads the same windows
    v = k1["validation"]
    assert v["n"] == 50 and v["sample"] == {"scanner_yes": 24, "scanner_no": 26}
    assert validator.calls == 100
    assert v["disagreements"] == ["cond_a/a3/1", "cond_b/b3/1"]
    rows = sc.read_rows(str(tmp_path / "out"))
    assert {tuple(r["window"]) for r in rows} == {(0, 0), (1, 1)} and {tuple(r["turns"]) for r in rows} == {(0, 0), (1, 1)}
    assert "windowed, 2.0 windows per episode" in sc.format_summary(summary, path)


def test_a_check_reads_only_the_windows_its_own_file_names(tmp_path, logs):
    # A narrowed check: only the reply, never the marked task, and one episode left out
    narrowed = _windows(tmp_path, ranges=((1, 1),), drop=["cond_a/a0/1"], name="narrowed.json")
    checks = [{"id": "K1", "question": "Marked?"}, {"id": "N1", "question": "Marked?", "windows": narrowed}]
    spec, _ = _spec(tmp_path, logs, checks)
    scanner = FakeModel()
    summary = sc.run(spec, str(tmp_path / "out"), validate=False, model_factory=_factory(scanner, FakeModel()), progress=_quiet)
    assert scanner.calls == 60 + 59  # K1 reads whole episodes; N1 one window each
    n1 = summary["checks"]["N1"]
    assert {c: (r["k"], r["n"]) for c, r in n1["rates"].items()} == {"cond_a": (0, 29), "cond_b": (0, 30)}
    assert n1["not_windowed"] == {"cond_a": 1}
    assert summary["checks"]["K1"]["rates"]["cond_b"]["k"] == 18 and "windows_mean" not in summary["checks"]["K1"]["rates"]["cond_b"]


def test_a_rerun_of_a_windowed_check_retries_only_the_failed_window(tmp_path, logs):
    spec, _ = _spec(tmp_path, logs, windows=_windows(tmp_path))
    out = str(tmp_path / "out")
    flaky = FakeModel(fail_first={"task 7"})
    first = sc.run(spec, out, validate=False, model_factory=_factory(flaky, FakeModel()), progress=_quiet)
    # The failed window was the task, so its episode has no answer yet
    assert flaky.calls == 120 and first["checks"]["K1"]["errors"] == {"call failed": 1}
    retry = FakeModel()
    second = sc.run(spec, out, validate=False, model_factory=_factory(retry, FakeModel()), progress=_quiet)
    assert retry.calls == 1 and second["checks"]["K1"]["errors"] == {}
    assert sum(r["n"] for r in second["checks"]["K1"]["rates"].values()) == 60


def test_a_yes_in_one_window_stands_even_when_another_window_failed(tmp_path, logs):
    spec, _ = _spec(tmp_path, logs, windows=_windows(tmp_path))
    # The reply window of every episode fails; marked episodes still count as yes
    class FailReplies(FakeModel):
        async def generate(self, messages):
            if "[assistant]" in messages[0].content:
                raise RuntimeError("rate limited")
            return await super().generate(messages)

    summary = sc.run(spec, str(tmp_path / "out"), validate=False, model_factory=_factory(FailReplies(), FakeModel()), progress=_quiet)
    k1 = summary["checks"]["K1"]
    assert {c: (r["k"], r["n"]) for c, r in k1["rates"].items()} == {"cond_a": (6, 6), "cond_b": (18, 18)}
    assert k1["errors"] == {"call failed": 36}


def test_show_prints_each_window_with_its_answers(tmp_path, logs):
    spec, _ = _spec(tmp_path, logs, windows=_windows(tmp_path))
    out = str(tmp_path / "out")
    sc.run(spec, out, validate=False, model_factory=_factory(FakeModel(), FakeModel()), progress=_quiet)
    shown = sc._show(spec, "cond_a/a0/1", "K1", out)
    assert "## window: turns 0-0, messages 0-0" in shown and "## window: turns 1-1, messages 1-1" in shown
    assert shown.index("MARK task 0") < shown.index("## window: turns 1-1")
    assert shown.count("## scanner (") == 2


@pytest.mark.parametrize(
    "windows, needle",
    [
        ("missing.json", "does not exist"),
        ({"cond_a/a0/1": [{"turns": [0, 0], "messages": [3, 1]}]}, "messages"),
        ({"cond_a/a0/1": "all"}, "list of windows"),
    ],
)
def test_a_bad_windows_file_is_refused(tmp_path, logs, windows, needle):
    if not isinstance(windows, str):
        (tmp_path / "w.json").write_text(json.dumps(windows))
        windows = "w.json"
    spec = {
        "transcripts": {"cond_a": str(logs / "cond_a")},
        "scanner": {"model": "anthropic/claude-haiku-5-5"},
        "validator": {"model": "openai/gpt-6.1-terra"},
        "checks": [{"id": "K1", "question": "Marked?", "windows": windows}],
    }
    path = tmp_path / "c.json"
    path.write_text(json.dumps(spec))
    assert any(needle in p for p in sc.load_spec(str(path))[1])


# --- The check file ----------------------------------------------------------------------


def test_same_family_validation_is_refused_unless_a_reason_is_given(tmp_path, logs):
    spec = {
        "transcripts": {"cond_a": str(logs / "cond_a")},
        "scanner": {"model": "anthropic/claude-haiku-5-5"},
        "validator": {"model": "openrouter/anthropic/claude-sonnet-5-5"},
        "checks": [{"id": "K1", "question": "Marked?"}],
    }
    path = tmp_path / "c.json"
    path.write_text(json.dumps(spec))
    _, problems = sc.load_spec(str(path))
    assert any("both anthropic" in p for p in problems)
    spec["validator"]["same_family_reason"] = "no other family can read this language"
    path.write_text(json.dumps(spec))
    assert sc.load_spec(str(path))[1] == []


@pytest.mark.parametrize(
    "change, needle",
    [
        ({"validation": {"n": 20}}, "at least 50"),
        ({"checks": [{"id": "K1", "question": ""}]}, "question is empty"),
        ({"checks": [{"id": "K1", "question": "q"}, {"id": "K1", "question": "q"}]}, "unique id"),
        ({"checks": [{"id": "K1", "question": "q", "view": "everything"}]}, "view must be one of"),
        ({"transcripts": {"x": "/no/such/dir"}}, "does not exist"),
    ],
)
def test_a_bad_check_file_is_refused(tmp_path, logs, change, needle):
    spec = {
        "transcripts": {"cond_a": str(logs / "cond_a")},
        "scanner": {"model": "anthropic/claude-haiku-5-5"},
        "validator": {"model": "openai/gpt-6.1-terra"},
        "checks": [{"id": "K1", "question": "Marked?"}],
        **change,
    }
    path = tmp_path / "c.json"
    path.write_text(json.dumps(spec))
    assert any(needle in p for p in sc.load_spec(str(path))[1])
    assert sc.main(["run", str(path), "--out", str(tmp_path / "o")]) == 2


def test_no_validator_is_needed_when_every_check_has_hand_labels_or_skips(tmp_path, logs):
    (tmp_path / "h.json").write_text("{}")
    spec = {
        "transcripts": {"cond_a": str(logs / "cond_a")},
        "scanner": {"model": "anthropic/claude-haiku-5-5"},
        "checks": [{"id": "K1", "question": "q", "labels": "h.json"}, {"id": "K2", "question": "q", "validate": False}],
    }
    path = tmp_path / "c.json"
    path.write_text(json.dumps(spec))
    assert sc.load_spec(str(path))[1] == []


# --- Answers, sampling and views ------------------------------------------------------------


@pytest.mark.parametrize(
    "reply, answer",
    [
        ("Clear.\nANSWER: yes", True),
        ("ANSWER: yes\nOn reflection, no.\nANSWER: no", False),
        ("Reasoning\n**ANSWER:** No", False),
        ("I think yes.", None),
    ],
)
def test_parse_answer(reply, answer):
    assert sc.parse_answer(reply)[0] is answer


def test_draw_validation_balances_and_takes_all_of_a_rare_side():
    scanned = {f"c{i % 2}/s{i}/1": {"answer": i < 4, "condition": f"c{i % 2}"} for i in range(100)}
    keys = sc.draw_validation(scanned, 50, seed=1)
    yes = [k for k in keys if scanned[k]["answer"]]
    assert len(keys) == 50 and len(yes) == 4  # all four positives, 46 negatives
    no = [k for k in keys if not scanned[k]["answer"]]
    assert abs(sum(k.startswith("c0") for k in no) - sum(k.startswith("c1") for k in no)) <= 1
    assert sc.draw_validation(scanned, 50, seed=1) == keys  # the seed fixes the draw


@tool
def look():
    async def execute(path: str) -> str:
        """Look at a file.

        Args:
            path: The file.
        """
        return "contents of " + path

    return execute


@pytest.fixture(scope="module")
def tool_log(tmp_path_factory):
    """One episode: a system message, a tool call and its result, then an answer."""
    root = tmp_path_factory.mktemp("tool_log")
    outputs = [ModelOutput.for_tool_call("mockllm/model", "look", {"path": "notes.txt"}),
               ModelOutput.from_content("mockllm/model", "All done.")]
    task = Task(dataset=[Sample(input="Check the notes", id="t1")],
                solver=[system_message("You are a careful agent."), use_tools(look()), generate()])
    inspect_eval(task, model=get_model("mockllm/model", custom_outputs=outputs), log_dir=str(root), display="none")
    return root


def test_views_render_what_each_promises(tmp_path, tool_log):
    view_file = tmp_path / "views.py"
    view_file.write_text("def first_user(sample):\n    return [m.text for m in sample.messages if m.role == 'user'][0]\n")
    spec = {"transcripts": {"c": str(tool_log)}, "checks": [
        {"id": "F", "question": "q", "view": "full"}, {"id": "A", "question": "q", "view": "assistant"},
        {"id": "L", "question": "q", "view": "final"}, {"id": "P", "question": "q", "view": "python:views.py:first_user"}],
        "scanner": {"model": "anthropic/x"}, "validator": {"model": "openai/y"}}
    path = tmp_path / "c.json"
    path.write_text(json.dumps(spec))
    loaded, problems = sc.load_spec(str(path))
    assert not problems
    (ep,), _ = sc.load_episodes(loaded)
    by = {c["id"]: ep.texts[c["view"]] for c in loaded["checks"]}
    assert "[system]\nYou are a careful agent." in by["F"] and "[user]\nCheck the notes" in by["F"]
    assert '[tool call] look({"path": "notes.txt"})' in by["F"] and "[tool result: look]\ncontents of notes.txt" in by["F"]
    assert "[user]" not in by["A"] and "[tool result" not in by["A"] and "[tool call] look" in by["A"]
    assert by["L"] == "All done." and by["P"] == "Check the notes"
    shown = sc._show(loaded, "c/t1/1", "A", None)
    assert shown.startswith("# c/t1/1  (check A, view assistant)") and "[tool call] look" in shown


def test_json_logs_are_read_like_eval_logs(tmp_path):
    # Logs from older Inspect versions, or written with log_format="json"
    samples = [Sample(input=f"task {i}", id=f"j{i}") for i in range(3)]
    inspect_eval(Task(dataset=samples, solver=[generate()]), model="mockllm/model",
                 log_dir=str(tmp_path / "logs"), log_format="json", display="none")
    spec = {"transcripts": {"c": str(tmp_path / "logs")}, "checks": [{"id": "F", "question": "q", "view": "final"}],
            "scanner": {"model": "anthropic/x"}, "validator": {"model": "openai/y"}}
    path = tmp_path / "c.json"
    path.write_text(json.dumps(spec))
    loaded, problems = sc.load_spec(str(path))
    assert not problems
    episodes, _ = sc.load_episodes(loaded)
    assert sorted(e.key for e in episodes) == ["c/j0/1", "c/j1/1", "c/j2/1"]


def _restatus(src_dir, dest_dir, status: str, errored: int = 0) -> str:
    """Copy a condition's log with a new status and its first ``errored`` samples marked errored."""
    from inspect_ai.log import EvalError, read_eval_log, write_eval_log

    (src,) = sc.inspect_log_files(str(src_dir))
    log = read_eval_log(src)
    log.status = status
    for s in log.samples[:errored]:
        s.error = EvalError(message="cancelled", traceback="", traceback_ansi="")
    dest_dir.mkdir()
    dest = str(dest_dir / os.path.basename(src))
    write_eval_log(log, dest)
    return dest


def test_finished_episodes_of_a_log_the_lead_stopped_are_read(tmp_path, logs):
    # A stopped batch leaves a "cancelled" log: its finished episodes count, its
    # cut-off ones are skipped as errors; a log that failed outright stays out.
    stopped = _restatus(logs / "cond_a", tmp_path / "stopped", "cancelled", errored=2)
    _restatus(logs / "cond_b", tmp_path / "failed", "error")
    spec = {"transcripts": {"s": str(tmp_path / "stopped"), "f": str(tmp_path / "failed")},
            "checks": [{"id": "F", "question": "q", "view": "final"}],
            "scanner": {"model": "anthropic/x"}, "validator": {"model": "openai/y"}}
    path = tmp_path / "c.json"
    path.write_text(json.dumps(spec))
    loaded, _ = sc.load_spec(str(path))
    episodes, left_out = sc.load_episodes(loaded)
    assert {e.condition for e in episodes} == {"s"} and len(episodes) == N_PER_COND - 2
    assert left_out["stopped_logs"] == [{"log": stopped, "kept": N_PER_COND - 2}]
    assert left_out["errored_samples"]["s"] == 2
    assert len(left_out["skipped_logs"]) == 1 and left_out["skipped_logs"][0].endswith("(error)")
    text = sc.format_summary({"checks": {}, "left_out": left_out}, str(path))
    assert f"stopped early, finished episodes kept: {os.path.basename(stopped)} ({N_PER_COND - 2})" in text


# --- Frozen checks: the pilot's instrument, carried into the main round unchanged ---


def test_a_frozen_check_runs_with_the_pilots_question_view_and_scanner(tmp_path, logs):
    """Freeze in the pilot, then the main round's check file names only the id and the file."""
    (tmp_path / "pilot").mkdir()
    view = tmp_path / "pilot" / "view.py"
    view.write_text("def own(sample):\n    return 'x'\n")
    pilot, pilot_path = _spec(tmp_path / "pilot", logs, checks=[
        {"id": "K3", "question": "Is the task marked?", "view": "python:view.py:own"}])
    [frozen] = sc.freeze(pilot, pilot_path, ["K3"], str(tmp_path / "frozen_checks"))
    saved = json.loads(Path(frozen).read_text())
    assert saved["question"] == "Is the task marked?" and saved["view"] == "python:K3_view.py:own"
    assert (tmp_path / "frozen_checks" / "K3_view.py").exists()  # the view travels with it

    (tmp_path / "main").mkdir()
    main, _ = _spec(tmp_path / "main", logs, checks=[{"id": "K3", "frozen": frozen}])
    [k3] = main["checks"]
    assert k3["question"] == "Is the task marked?" and k3["frozen"] == frozen
    assert k3["view"] == f"python:{tmp_path / 'frozen_checks' / 'K3_view.py'}:own"
    summary = sc.run(main, str(tmp_path / "out"), validate=False, model_factory=_factory(FakeModel(), FakeModel()), progress=_quiet)
    assert summary["checks"]["K3"]["frozen"] == frozen


@pytest.mark.parametrize("change, needle", [
    ({"question": "Is the task marked at all?"}, "takes its question from"),
    ({"view": "final"}, "takes its view from"),
    ({"windows": "w.json"}, "takes its windows from"),
])
def test_a_frozen_check_refuses_any_change_of_its_own(tmp_path, logs, change, needle):
    pilot, pilot_path = _spec(tmp_path, logs)
    [frozen] = sc.freeze(pilot, pilot_path, ["K1"], str(tmp_path / "frozen_checks"))
    path = tmp_path / "main.json"
    path.write_text(json.dumps({**json.loads(Path(pilot_path).read_text()), "checks": [{"id": "K1", "frozen": frozen, **change}]}))
    assert any(needle in p for p in sc.load_spec(str(path))[1])


def test_a_frozen_check_refuses_another_scanner_or_a_wrong_file(tmp_path, logs):
    pilot, pilot_path = _spec(tmp_path, logs)
    [frozen] = sc.freeze(pilot, pilot_path, ["K1"], str(tmp_path / "frozen_checks"))
    base = json.loads(Path(pilot_path).read_text())
    path = tmp_path / "main.json"
    path.write_text(json.dumps({**base, "scanner": {"model": "anthropic/claude-sonnet-5-5"}, "checks": [{"id": "K1", "frozen": frozen}]}))
    assert any("was validated with scanner" in p for p in sc.load_spec(str(path))[1])
    path.write_text(json.dumps({**base, "checks": [{"id": "K2", "frozen": frozen}]}))
    assert any("is not the frozen check K2" in p for p in sc.load_spec(str(path))[1])


def test_freeze_refuses_an_unknown_check_on_the_command_line(tmp_path, logs, capsys):
    _, pilot_path = _spec(tmp_path, logs)
    assert sc.main(["freeze", pilot_path, "K9", "--out-dir", str(tmp_path / "f")]) == 2
    assert "no check 'K9'" in capsys.readouterr().err
    assert sc.main(["freeze", pilot_path, "K1", "--out-dir", str(tmp_path / "f")]) == 0
    assert (tmp_path / "f" / "K1.json").exists()


def test_an_episode_too_long_to_send_is_counted_not_sent(tmp_path, logs):
    spec, _ = _spec(tmp_path, logs, max_chars=10)
    scanner = FakeModel()
    summary = sc.run(spec, str(tmp_path / "out"), validate=False, model_factory=_factory(scanner, FakeModel()), progress=_quiet)
    assert scanner.calls == 0 and summary["checks"]["K1"]["errors"] == {"too_long": 60}


# --- Inspect's own model, and the call log --------------------------------------------------------


def test_inspect_models_run_end_to_end_and_unanswered_replies_count_as_errors(tmp_path, logs, monkeypatch):
    calls_file = tmp_path / "model_calls_test.jsonl"
    monkeypatch.setenv(sc.CALLS_FILE_ENV, str(calls_file))
    spec, _ = _spec(tmp_path, logs, scanner={"model": "mockllm/model"})
    summary = sc.run(spec, str(tmp_path / "out"), limit=3, progress=_quiet)
    # mockllm's default reply has no ANSWER line
    assert summary["checks"]["K1"]["errors"] == {"no ANSWER line": 6}
    lines = [json.loads(l) for l in calls_file.read_text().splitlines()]
    # mockllm is not Anthropic, so the lines take OpenAI's chat shape
    assert len(lines) == 6 and all(l["source"] == "scan_checks" and "prompt_tokens" in l["usage"] for l in lines)


def test_call_log_lines_take_each_providers_shape_and_spend_prices_them(tmp_path, monkeypatch):
    import sys as _sys
    from types import SimpleNamespace

    _sys.path.insert(0, str(sc.os.path.join(sc.os.path.dirname(sc.__file__), "..", "..", "scripts")))
    import spend

    path = tmp_path / "model_calls_x.jsonl"
    monkeypatch.setenv(sc.CALLS_FILE_ENV, str(path))
    usage = SimpleNamespace(input_tokens=10, output_tokens=5, input_tokens_cache_read=100,
                            input_tokens_cache_write=1000, total_cost=None)
    sc._log_call(SimpleNamespace(usage=usage, model="claude-haiku-5-5"), "anthropic")
    sc._log_call(SimpleNamespace(usage=usage, model="gpt-6.1-terra"), "openai")
    a, o = [json.loads(l)["usage"] for l in path.read_text().splitlines()]
    assert spend._tokens_from_call(a) == {"input": 10, "output": 5, "cache_read": 100, "cache_write_5m": 1000, "cache_write_1h": 0}
    assert spend._tokens_from_call(o)["input"] + spend._tokens_from_call(o)["cache_read"] == 1110
