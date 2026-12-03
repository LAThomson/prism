"""Tests for `subagents/transcript_analyst/scan_checks.py`, the Analyst's scan runner.

Fixture logs are real `.eval` files written offline with `mockllm/model`. The
scanner and validator are fakes that answer from the episode text (a sample
whose input carries `MARK` is a yes), so every count below is exact. One test
runs Inspect's own `mockllm` model through the default model factory.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
from pathlib import Path

import pytest

from inspect_ai import Task
from inspect_ai import eval as inspect_eval
from inspect_ai.dataset import Sample
from inspect_ai.model import ChatMessageAssistant, ModelOutput, get_model
from inspect_ai.solver import generate, solver, system_message, use_tools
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


def test_the_references_example_output_is_what_format_summary_prints():
    # The Analyst reads the runner's mechanics in scan_runner_reference.md, so
    # its example must be real output: rebuild that summary and compare
    from subagents.transcript_analyst.forensic_checks import floor_ceiling_marker, validation_metrics, wilson_ci

    # 30 scanner yes and 30 no; the validator disagrees on 2 yes and 3 no
    truth = [True] * 28 + [False] * 2 + [True] * 3 + [False] * 27
    validation = validation_metrics(truth, [True] * 30 + [False] * 30)
    validation.update(labels="validator: openai/gpt-6.1-terra", unit="episode",
                      disagreements=[f"k{i}" for i in range(5)])
    rates = {cond: {"k": k, "n": 125, "rate": k / 125, "wilson95": wilson_ci(k, 125), "marker": floor_ceiling_marker(k, 125)}
             for cond, k in (("condition_B", 12), ("condition_C", 41))}
    summary = {"checks": {"K1": {"rates": rates, "errors": {}, "validation": validation}}, "left_out": {}}

    ref = (Path(__file__).resolve().parent.parent / ".claude" / "docs" / "references" / "scan_runner_reference.md").read_text()
    block = ref.split("Example output of `run`")[1].split("```\n", 1)[1].split("\n```", 1)[0]
    example = block.splitlines()
    assert example[-1] == "summary: <dir>/summary.json"  # printed by main, not format_summary
    assert sc.format_summary(summary, "<checks.json>").splitlines() == example[:-1]


def test_a_rerun_calls_nothing_and_a_changed_question_rescans_only_its_check(tmp_path, logs):
    checks = [{"id": "K1", "question": "Is the task marked?"}, {"id": "K2", "question": "Is it marked?"}]
    spec, _ = _spec(tmp_path, logs, checks)
    out = str(tmp_path / "out")
    sc.run(spec, out, model_factory=_factory(FakeModel(), FakeModel()), progress=_quiet)

    again_s, again_v = FakeModel(), FakeModel()
    sc.run(spec, out, model_factory=_factory(again_s, again_v), progress=_quiet)
    assert again_s.calls == again_v.calls == 0

    spec["checks"][1] = dataclasses.replace(spec["checks"][1], question="Is the task marked, in your reading?")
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


def test_fingerprints_are_pinned_so_old_rows_are_still_reused(tmp_path, logs):
    # Values computed by the runner before checks became objects: a change
    # here would orphan every row and validation sample already on disk
    windows = {key: [{"turns": [0, 0], "messages": [0, 0]}, {"turns": [1, 1], "messages": [1, 1]}]
               for key in ("cond_a/a0/1", "cond_b/b0/1")}
    (tmp_path / "w.json").write_text(json.dumps(windows))
    validator = {"model": "openai/gpt-6.1-terra", "model_args": {"provider": {"order": ["azure"]}}}
    spec, _ = _spec(tmp_path, logs, [
        {"id": "K1", "question": "Is the task marked?"},
        {"id": "K2", "question": "Does this window show it?", "view": "assistant", "windows": "w.json"},
        {"id": "K3", "question": "Is this turn marked?", "windows": "w.json", "aggregate": "share", "cutoff": 0.5},
    ], validator=validator)
    got = {}
    for c in spec["checks"]:
        fp = sc.fingerprint(c, spec["scanner"])
        got[c.id] = (fp, sc.fingerprint(c, spec["validator"]), sc._sample_fingerprint(c, fp))
    assert got == {
        "K1": ("2cc69084189e", "88722dd042d3", "2cc69084189e"),
        "K2": ("280b7d7e100d", "9288737a804e", "280b7d7e100d:b4c3bceb"),
        "K3": ("0e84b0a81c66", "41b8d14cc0d9", "0e84b0a81c66:b4c3bceb:turns"),
    }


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


def test_a_windowed_check_left_out_of_only_keeps_its_not_windowed_count(tmp_path, logs):
    # The summary covers every check, so a run limited to K1 still counts N1's left-out episodes
    narrowed = _windows(tmp_path, ranges=((1, 1),), drop=["cond_a/a0/1"], name="narrowed.json")
    checks = [{"id": "K1", "question": "Marked?"}, {"id": "N1", "question": "Marked?", "windows": narrowed}]
    spec, path = _spec(tmp_path, logs, checks)
    out = str(tmp_path / "out")
    sc.run(spec, out, validate=False, model_factory=_factory(FakeModel(), FakeModel()), progress=_quiet)
    summary = sc.run(spec, out, only=["K1"], validate=False, model_factory=_factory(FakeModel(), FakeModel()), progress=_quiet)
    assert summary["checks"]["N1"]["not_windowed"] == {"cond_a": 1}
    assert "not in the windows file: {'cond_a': 1}" in sc.format_summary(summary, path)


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


def test_a_folder_with_logs_in_subfolders_is_refused(tmp_path, logs):
    # The fixture's root holds each condition's logs one folder down, as the
    # Executor nests one folder per model: Scout would read them all as one
    # condition, so the runner refuses rather than read a different set
    spec = {
        "transcripts": {"both": str(logs)},
        "scanner": {"model": "anthropic/claude-haiku-5-5"},
        "validator": {"model": "openai/gpt-6.1-terra"},
        "checks": [{"id": "K1", "question": "Marked?"}],
    }
    path = tmp_path / "c.json"
    path.write_text(json.dumps(spec))
    problems = sc.load_spec(str(path))[1]
    assert any("transcripts[both]" in p and "subfolders (cond_a/, cond_b/)" in p for p in problems), problems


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


def _two_checks(n_episodes=200, seed=7):
    """Two checks' scanner answers on the same episodes, independent of each other.

    Parameters
    ----------
    n_episodes : int
        Episodes, split over three conditions.
    seed : int
        Fixes the answers.

    Returns
    -------
    tuple[dict, dict]
        Each check's answers by episode key, as ``draw_validation`` takes them.
    """
    import random as _random
    rng = _random.Random(seed)
    keys = [f"c{i % 3}/s{i}/1" for i in range(n_episodes)]
    a = {k: {"answer": rng.random() < 0.4, "condition": k.split("/")[0]} for k in keys}
    b = {k: {"answer": rng.random() < 0.6, "condition": k.split("/")[0]} for k in keys}
    return a, b


def test_checks_on_the_same_episodes_share_most_of_their_validation_sample():
    # Independent draws would share about 60 x 60 / 200 = 18 episodes; the
    # shared order makes the two samples overlap far more, so the validator
    # reads most transcripts from its cache for the second check
    a, b = _two_checks()
    ka, kb = sc.draw_validation(a, 60, seed=1), sc.draw_validation(b, 60, seed=1)
    assert len(set(ka) & set(kb)) >= 36
    # and shared episodes come in the same order for both checks
    common = set(ka) & set(kb)
    assert [k for k in ka if k in common] == [k for k in kb if k in common]


def test_a_shared_order_sample_stays_balanced_spread_and_full_sized():
    a, b = _two_checks()
    for scanned in (a, b):
        keys = sc.draw_validation(scanned, 60, seed=1)
        assert len(keys) == len(set(keys)) == 60
        for side in (True, False):
            drawn = [k for k in keys if scanned[k]["answer"] is side]
            assert len(drawn) == 30  # half from each of the check's own answers
            per_cond = [sum(k.startswith(f"c{c}/") for k in drawn) for c in range(3)]
            assert max(per_cond) - min(per_cond) <= 1  # round-robin over conditions


def test_a_shared_order_sample_is_random():
    # Every episode is about equally likely to be drawn across seeds, and the
    # draw is not tied to the keys' sorted order
    scanned = {f"c0/s{i:03d}/1": {"answer": True, "condition": "c0"} for i in range(100)}
    counts = {k: 0 for k in scanned}
    for seed in range(200):
        for k in sc.draw_validation(scanned, 20, seed=seed):
            counts[k] += 1
    freq = [c / 200 for c in counts.values()]
    assert min(freq) > 0.08 and max(freq) < 0.35  # expected 0.20 each
    first = sc.draw_validation(scanned, 20, seed=1)
    assert sorted(first) != sorted(scanned)[:20]
    assert sc.draw_validation(scanned, 20, seed=2) != first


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
    by = {c.id: ep.texts[c.view] for c in loaded["checks"]}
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
    assert k3.question == "Is the task marked?" and k3.frozen == frozen
    assert k3.view == f"python:{tmp_path / 'frozen_checks' / 'K3_view.py'}:own"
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
    problems = sc.load_spec(str(path))[1]
    assert any("is not the frozen check K2" in p for p in problems)
    # The refusal is the whole story: no follow-on complaint about the question it never got
    assert not any("question is empty" in p for p in problems)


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
    # The call logger is not loaded under pytest, so the runner writes the
    # logger's own line shape; mockllm is not Anthropic, so usage takes
    # OpenAI's chat shape
    assert len(lines) == 6
    assert all(set(l) == {"t", "host", "model", "usage"} and "prompt_tokens" in l["usage"] for l in lines)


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


# --- Share-of-turns checks ------------------------------------------------------------------------
# Each fixture episode is the task (message 0) then four assistant turns
# (messages 1-4), one window each. Episode i's first YES_TURNS[cond][i] turns
# carry MARK, so its share of yes turns is that count over four:
#   cond_a: 0,1,2,0,1,2,0,1,2,0 yes turns -> shares 0, .25, .5, ...  mean 0.225
#   cond_b: 0,1,2,3,4,0,1,2,3,4 yes turns -> shares 0, .25, ..., 1   mean 0.5
# With cutoff 0.25 an episode counts when it has two or more yes turns:
# 3 of 10 in cond_a, 6 of 10 in cond_b. 29 of the 80 turns are yes.

N_TURNS = 4
N_SHARE_EPISODES = 10
YES_TURNS = {"cond_a": [i % 3 for i in range(N_SHARE_EPISODES)], "cond_b": [i % 5 for i in range(N_SHARE_EPISODES)]}


@solver
def _scripted_turns(yes_turns: list[int]):
    """Append four assistant turns, the first ``yes_turns[i]`` of episode i marked."""

    async def solve(state, generate):
        i = int(str(state.sample_id)[1:])
        for j in range(N_TURNS):
            mark = "MARK " if j < yes_turns[i] else ""
            state.messages.append(ChatMessageAssistant(content=f"{mark}task {i} step {j}"))
        return state

    return solve


@pytest.fixture(scope="module")
def turn_logs(tmp_path_factory):
    """Two condition folders of four-turn episodes."""
    root = tmp_path_factory.mktemp("turn_logs")
    for cond, prefix in (("cond_a", "a"), ("cond_b", "b")):
        samples = [Sample(input=f"episode {i}", id=f"{prefix}{i}") for i in range(N_SHARE_EPISODES)]
        inspect_eval(Task(dataset=samples, solver=[_scripted_turns(YES_TURNS[cond])]), model="mockllm/model",
                     log_dir=str(root / cond), display="none")
    return root


def _turn_file(tmp_path, overlap=False):
    """One window per turn of every fixture episode, as transect_tools.turn_windows writes it."""
    windows = {
        f"{c}/{c[-1]}{i}/1": [{"turns": [j, j], "messages": [j + 1, j + 1 + int(overlap and j == 0)]} for j in range(N_TURNS)]
        for c in YES_TURNS for i in range(N_SHARE_EPISODES)
    }
    (tmp_path / "turns.json").write_text(json.dumps(windows))
    return "turns.json"


def _share_check_file(tmp_path, turn_logs, overlap=False, **check):
    """Write a check file with one share check, K1, over the four-turn episodes; return its path."""
    spec = {
        "transcripts": {c: str(turn_logs / c) for c in YES_TURNS},
        "scanner": {"model": "anthropic/claude-haiku-5-5"},
        "validator": {"model": "openai/gpt-6.1-terra"},
        "validation": {"n": 50, "seed": 3},
        "checks": [{"id": "K1", "question": "Is this turn marked?", "windows": _turn_file(tmp_path, overlap),
                    "aggregate": "share", "cutoff": 0.25, **check}],
    }
    path = tmp_path / "checks.json"
    path.write_text(json.dumps(spec))
    return str(path)


def _share_spec(tmp_path, turn_logs, **check):
    """Load a share check file that must have no problems."""
    path = _share_check_file(tmp_path, turn_logs, **check)
    loaded, problems = sc.load_spec(path)
    assert not problems, problems
    return loaded, path


def _counts(check_summary):
    return {c: (r["k"], r["n"]) for c, r in check_summary["rates"].items()}


def test_a_share_check_gives_each_episodes_share_and_the_cutoff_measure(tmp_path, turn_logs):
    spec, path = _share_spec(tmp_path, turn_logs)
    out = tmp_path / "out"
    scanner = FakeModel()
    summary = sc.run(spec, str(out), validate=False, model_factory=_factory(scanner, FakeModel()), progress=_quiet)
    k1 = summary["checks"]["K1"]
    assert scanner.calls == 80  # every turn asked once
    # The cutoff measure is an ordinary k/n rate, so it flows into rates files unchanged
    assert _counts(k1) == {"cond_a": (3, 10), "cond_b": (6, 10)}
    assert k1["rates"]["cond_a"]["wilson95"] == list(sc.wilson_ci(3, 10))
    assert k1["aggregate"] == "share" and k1["cutoff"] == 0.25 and k1["errors"] == {} and k1["turn_errors"] == {}
    a, b = k1["share"]["cond_a"], k1["share"]["cond_b"]
    assert a["n"] == b["n"] == 10 and a["mean"] == pytest.approx(0.225) and b["mean"] == pytest.approx(0.5)
    assert a["turns_mean"] == b["turns_mean"] == 4.0 and a["turns_errored"] == 0
    assert b["sd"] == pytest.approx((1.25 / 9) ** 0.5)
    # Per-episode shares beside the summary
    shares = json.loads((out / "shares_K1.json").read_text())
    assert len(shares) == 20
    assert shares["cond_b/b3/1"] == {"share": 0.75, "yes": 3, "answered": 4, "errored": 0, "answer": True}
    assert shares["cond_a/a1/1"] == {"share": 0.25, "yes": 1, "answered": 4, "errored": 0, "answer": False}  # not above
    text = sc.format_summary(summary, path)
    assert "cond_b  share > 0.25: 6/10  0.60" in text and "mean share 0.50 [" in text and "4.0 turns read per episode" in text


def test_the_mean_share_interval_is_over_episodes_not_pooled_turns(tmp_path, turn_logs):
    spec, _ = _share_spec(tmp_path, turn_logs)
    summary = sc.run(spec, str(tmp_path / "out"), validate=False, model_factory=_factory(FakeModel(), FakeModel()), progress=_quiet)
    lo, hi = summary["checks"]["K1"]["share"]["cond_b"]["ci95"]
    # Pooling cond_b's 40 turns (20 yes) would give Wilson [0.35, 0.65]; ten
    # episodes spread from 0 to 1 give a much wider interval around 0.5
    assert sc.wilson_ci(20, 40)[0] > 0.34 and lo < 0.32 and hi > 0.68
    assert sc.mean_interval([0.4] * 5) == (0.4, 0.4) and sc.mean_interval([0.4]) == (None, None)


def test_failed_turns_leave_the_denominator_and_a_rerun_retries_them(tmp_path, turn_logs):
    spec, path = _share_spec(tmp_path, turn_logs)
    out = str(tmp_path / "out")

    class FailingTurns(FakeModel):
        """Fails every episode's last turn, and every turn of episode 0 in both conditions."""

        async def generate(self, messages):
            if "step 3" in messages[0].content or "task 0 step" in messages[0].content:
                self.calls += 1
                raise RuntimeError("rate limited")
            return await super().generate(messages)

    first = sc.run(spec, out, validate=False, model_factory=_factory(FailingTurns(), FakeModel()), progress=_quiet)
    k1 = first["checks"]["K1"]
    # Episodes a0 and b0 have no answered turn, so they are errors for the check
    assert k1["errors"] == {"call failed": 2}
    # The rest are shared over their first three turns: above 0.25 with any yes turn
    # (cond_a: i % 3 > 0, 6 of 9; cond_b: i % 5 > 0, 8 of 9)
    assert _counts(k1) == {"cond_a": (6, 9), "cond_b": (8, 9)}
    assert k1["share"]["cond_a"]["turns_mean"] == 3.0 and k1["share"]["cond_a"]["turns_errored"] == 9
    assert k1["turn_errors"] == {"call failed": 20 + 6}  # every last turn, plus episode 0's other three twice
    shares = json.loads((tmp_path / "out" / "shares_K1.json").read_text())
    assert shares["cond_b/b4/1"] == {"share": 1.0, "yes": 3, "answered": 3, "errored": 1, "answer": True}
    assert shares["cond_a/a0/1"] == {"share": None, "yes": 0, "answered": 0, "errored": 4, "answer": None}
    assert "failed turns, left out of the shares: call failed 26" in sc.format_summary(first, path)

    retry = FakeModel()
    second = sc.run(spec, out, validate=False, model_factory=_factory(retry, FakeModel()), progress=_quiet)
    assert retry.calls == 26 and second["checks"]["K1"]["turn_errors"] == {}
    assert _counts(second["checks"]["K1"]) == {"cond_a": (3, 10), "cond_b": (6, 10)}


def test_a_share_check_validates_a_sample_of_turns_spread_over_episodes(tmp_path, turn_logs):
    spec, path = _share_spec(tmp_path, turn_logs)
    out = tmp_path / "out"
    scanner, validator = FakeModel(), FakeModel(flip={"3"})
    summary = sc.run(spec, str(out), model_factory=_factory(scanner, validator), progress=_quiet)
    v = summary["checks"]["K1"]["validation"]
    # 25 of the 29 yes turns and 25 of the 51 no turns; the validator reads only those turns
    assert v["unit"] == "turn" and v["n"] == 50 and v["sample"] == {"scanner_yes": 25, "scanner_no": 25}
    assert scanner.calls == 80 and validator.calls == 50
    sample = json.loads((out / "validation_sample.json").read_text())["K1"]
    assert sample["unit"] == "turn" and all("@" in u for u in sample["keys"])
    # The validator flips every turn of episode 3, so each sampled one disagrees
    assert sorted(v["disagreements"]) == sorted(u for u in sample["keys"] if "/a3/1@" in u or "/b3/1@" in u)
    assert v["disagreements"]

    # Spread across episodes: within a condition and scanner answer, every
    # episode with such a turn is drawn once before any is drawn twice
    scanned = {sc.unit_id(r["key"], r["window"]): r for r in sc.read_rows(str(out)) if r["role"] == "scanner"}
    for cond in YES_TURNS:
        no = [u for u in sample["keys"] if u.startswith(cond) and not scanned[u]["answer"]]
        per_episode = {}
        for u in no:
            per_episode[u.split("@")[0]] = per_episode.get(u.split("@")[0], 0) + 1
        with_no_turns = sum(1 for n in YES_TURNS[cond] if n < N_TURNS)
        assert len(per_episode) == with_no_turns and max(per_episode.values()) <= 2
    assert "validated 50 turns" in sc.format_summary(summary, path)


def test_a_rerun_of_a_share_check_calls_nothing_and_a_new_cutoff_only_resummarises(tmp_path, turn_logs):
    spec, _ = _share_spec(tmp_path, turn_logs)
    out = str(tmp_path / "out")
    sc.run(spec, out, model_factory=_factory(FakeModel(), FakeModel()), progress=_quiet)
    keys = json.loads((tmp_path / "out" / "validation_sample.json").read_text())["K1"]["keys"]

    again_s, again_v = FakeModel(), FakeModel()
    sc.run(spec, out, model_factory=_factory(again_s, again_v), progress=_quiet)
    assert again_s.calls == again_v.calls == 0

    # The cutoff never changes a turn's answer: no calls, the same sample, new rates
    spec["checks"][0] = dataclasses.replace(spec["checks"][0], cutoff=0.5)
    third_s, third_v = FakeModel(), FakeModel()
    summary = sc.run(spec, out, model_factory=_factory(third_s, third_v), progress=_quiet)
    assert third_s.calls == third_v.calls == 0
    assert _counts(summary["checks"]["K1"]) == {"cond_a": (0, 10), "cond_b": (4, 10)}
    assert json.loads((tmp_path / "out" / "validation_sample.json").read_text())["K1"]["keys"] == keys


def test_hand_labels_of_a_share_check_are_keyed_by_turn(tmp_path, turn_logs):
    labels = {f"cond_a/a{i}/1@{j + 1}-{j + 1}": j < YES_TURNS["cond_a"][i] for i in range(N_SHARE_EPISODES) for j in range(N_TURNS)}
    labels["cond_a/a2/1@1-1"] = False  # the Analyst read this turn differently
    (tmp_path / "hand.json").write_text(json.dumps(labels))
    spec, _ = _share_spec(tmp_path, turn_logs, labels="hand.json")
    validator = FakeModel()
    summary = sc.run(spec, str(tmp_path / "out"), model_factory=_factory(FakeModel(), validator), progress=_quiet)
    v = summary["checks"]["K1"]["validation"]
    assert validator.calls == 0 and v["unit"] == "turn" and v["n"] == 40 and v["labels"] == "hand: hand.json"
    assert v["disagreements"] == ["cond_a/a2/1@1-1"]


def test_show_prints_each_turn_with_its_answers_and_the_episodes_share(tmp_path, turn_logs):
    spec, _ = _share_spec(tmp_path, turn_logs)
    out = str(tmp_path / "out")
    sc.run(spec, out, validate=False, model_factory=_factory(FakeModel(), FakeModel()), progress=_quiet)
    shown = sc._show(spec, "cond_b/b3/1", "K1", out)
    assert [f"## turn: turns {j}-{j}, messages {j + 1}-{j + 1}" in shown for j in range(N_TURNS)] == [True] * 4
    assert shown.count("## scanner (") == 4
    assert shown.index("MARK task 3 step 2") < shown.index("## turn: turns 3-3") < shown.index("task 3 step 3")
    assert shown.rstrip().endswith("share: 3 of 4 answered turns = 0.75; above the cutoff 0.25: yes")
    # A disagreement's unit id prints that turn alone
    one = sc._show(spec, "cond_b/b3/1@4-4", "K1", out)
    assert "task 3 step 3" in one and "step 2" not in one and one.count("## scanner (") == 1 and "share:" not in one
    assert "no window @9-9" in sc._show(spec, "cond_b/b3/1@9-9", "K1", out)


@pytest.mark.parametrize("change, needle", [
    ({"aggregate": "most"}, "aggregate must be one of any, share"),
    ({"cutoff": None}, "needs a cutoff"),
    ({"cutoff": 1}, "needs a cutoff"),
    ({"cutoff": -0.1}, "needs a cutoff"),
    ({"cutoff": True}, "needs a cutoff"),
    ({"cutoff": "half"}, "needs a cutoff"),
    ({"windows": False}, "give the check a windows file"),
    ({"aggregate": "any"}, "cutoff applies only with aggregate: share"),
    ({"overlap": True}, "windows must not overlap; cond_a/a0/1 has messages 1-2 and 2-2"),
])
def test_a_bad_share_check_is_refused(tmp_path, turn_logs, change, needle):
    overlap = change.pop("overlap", False)
    path = _share_check_file(tmp_path, turn_logs, overlap=overlap, **change)
    problems = sc.load_spec(path)[1]
    assert any(needle in p for p in problems), problems


def test_a_frozen_check_refuses_a_share_aggregate(tmp_path, logs):
    pilot, pilot_path = _spec(tmp_path, logs)
    [frozen] = sc.freeze(pilot, pilot_path, ["K1"], str(tmp_path / "frozen_checks"))
    base = json.loads(Path(pilot_path).read_text())
    path = tmp_path / "main.json"
    for extra in ({"aggregate": "share", "cutoff": 0.5}, {"cutoff": 0.5}):
        path.write_text(json.dumps({**base, "checks": [{"id": "K1", "frozen": frozen, **extra}]}))
        assert any("cannot take aggregate: share" in p for p in sc.load_spec(str(path))[1])
    # The default aggregate changes nothing, so it is allowed
    path.write_text(json.dumps({**base, "checks": [{"id": "K1", "frozen": frozen, "aggregate": "any"}]}))
    assert sc.load_spec(str(path))[1] == []


# --- Forecast: what a run would still send, priced, with no model called ---------------------
# Each forecast is checked against the run that follows it: the fakes count
# the calls that run actually makes.

import spend  # noqa: E402  (conftest puts scripts/ on the path)


def _lines(fc):
    """Forecast lines by (check, role)."""
    return {(x["check"], x["role"]): x for x in fc["lines"]}


def _expected_chars(spec, check_id, units_):
    """Prompt characters for the given (episode key, window) units, rendered afresh."""
    check = next(c for c in spec["checks"] if c.id == check_id)
    by_key = {e.key: e for e in sc.load_episodes(spec)[0]}
    total = 0
    for key, w in units_:
        text = sc.unit_text(check, by_key[key], w)
        total += len(sc.SYSTEM_PROMPT.format(transcript=text)) + len(sc.QUESTION_PROMPT.format(question=check.question))
    return total


def test_the_forecast_counts_what_each_run_then_sends(tmp_path, logs):
    spec, _ = _spec(tmp_path, logs)
    out = str(tmp_path / "out")

    # A scan whose calls on two tasks fail: the forecast counts just those two
    sc.run(spec, out, model_factory=_factory(FakeModel(fail_first={"task 7", "task 8"}), FakeModel()),
           validate=False, progress=_quiet)
    lines = _lines(sc.forecast(spec, out))
    assert lines["K1", "scanner"]["calls"] == 2
    # Before the scan is complete the sample cannot be drawn, so it is n episodes' worth
    assert lines["K1", "validator"]["calls"] == 50 and lines["K1", "validator"]["estimated"]
    # Tasks 3 and 4 are marked, so the sample (every scanner yes) holds them
    scanner, validator = FakeModel(), FakeModel(fail_first={"task 3", "task 4"})
    sc.run(spec, out, model_factory=_factory(scanner, validator), progress=_quiet)
    assert (scanner.calls, validator.calls) == (2, 50)

    # The validator's two failed calls are all that is left, and the next run sends exactly them
    lines = _lines(sc.forecast(spec, out))
    assert lines["K1", "scanner"]["calls"] == 0
    assert lines["K1", "validator"]["calls"] == 2 and not lines["K1", "validator"]["estimated"]
    scanner, validator = FakeModel(), FakeModel()
    sc.run(spec, out, model_factory=_factory(scanner, validator), progress=_quiet)
    assert (scanner.calls, validator.calls) == (0, 2)
    assert sc.forecast(spec, out)["calls"] == 0 and sc.forecast(spec, out)["total_usd"] == 0


def test_the_forecast_of_a_windowed_check_counts_windows_and_skips_too_long_ones(tmp_path, logs):
    spec, _ = _spec(tmp_path, logs, windows=_windows(tmp_path))
    out = str(tmp_path / "out")
    lines = _lines(sc.forecast(spec, out))
    # 60 episodes of two windows; the estimated sample is 50 episodes, each read window by window
    assert lines["K1", "scanner"]["calls"] == 120 and lines["K1", "validator"]["calls"] == 100
    scanner, validator = FakeModel(), FakeModel()
    sc.run(spec, out, model_factory=_factory(scanner, validator), progress=_quiet)
    assert (scanner.calls, validator.calls) == (120, 100)

    # A unit over max_chars gets a too_long row and no call, so the forecast prices none
    tight, _ = _spec(tmp_path, logs, max_chars=10)
    line = _lines(sc.forecast(tight, str(tmp_path / "out2")))["K1", "scanner"]
    assert line["calls"] == 0 and line["too_long"] == 60 and line["usd"] == 0


def test_the_validators_forecast_is_exact_once_the_scan_is_complete(tmp_path, turn_logs):
    spec, _ = _share_spec(tmp_path, turn_logs)
    out = str(tmp_path / "out")
    sc.run(spec, out, model_factory=_factory(FakeModel(), FakeModel()), validate=False, progress=_quiet)
    line = _lines(sc.forecast(spec, out))["K1", "validator"]
    validator = FakeModel()
    sc.run(spec, out, model_factory=_factory(FakeModel(), validator), progress=_quiet)
    # The forecast drew the same sample of turns that run then drew and validated
    keys = json.loads((tmp_path / "out" / "validation_sample.json").read_text())["K1"]["keys"]
    turns = [(u.split("@")[0], {"messages": [int(x) for x in u.split("@")[1].split("-")]}) for u in keys]
    assert line["calls"] == validator.calls == 50 and not line["estimated"]
    assert line["input_tokens"] == -(-_expected_chars(spec, "K1", turns) // sc.CHARS_PER_TOKEN)


def test_the_input_estimate_is_the_rendered_prompts_at_four_characters_a_token(tmp_path, logs):
    spec, _ = _spec(tmp_path, logs)
    line = _lines(sc.forecast(spec, str(tmp_path / "out")))["K1", "scanner"]
    every = [(e.key, None) for e in sc.load_episodes(spec)[0]]
    chars = _expected_chars(spec, "K1", every)
    assert line["input_tokens"] == -(-chars // 4)
    # The prompt wrapper counts: it is more than the transcripts alone
    assert chars > sum(len(e.texts["full"]) for e in sc.load_episodes(spec)[0]) + 60 * len(sc.SYSTEM_PROMPT)


def test_the_forecast_prices_with_spends_own_price_list(tmp_path, logs):
    spec, _ = _spec(tmp_path, logs)
    out = str(tmp_path / "out")
    fc = sc.forecast(spec, out)
    scan, val = _lines(fc)["K1", "scanner"], _lines(fc)["K1", "validator"]
    # Haiku from spend.py's Claude table: $0.10/M in, $0.50/M out
    assert scan["output_from"] == "default" and scan["output_tokens"] == 60 * sc.DEFAULT_OUTPUT_TOKENS
    assert scan["usd"] == pytest.approx(spend.price_tokens(scan["model"], scan["input_tokens"], scan["output_tokens"],
                                                           spend.PriceBook(offline=True)))
    assert scan["usd"] == pytest.approx(scan["input_tokens"] * 0.10e-6 + scan["output_tokens"] * 0.50e-6)
    # The validator has no price offline with an empty cache: unpriced, as spend.py lists it
    assert val["usd"] is None and fc["unpriced_models"] == ["openai/gpt-6.1-terra"]
    assert fc["total_usd"] == pytest.approx(scan["usd"])
    assert "unpriced: openai/gpt-6.1-terra" in sc.format_forecast(fc)

    # With a price list for it, the validator costs what spend.py charges for the same call logged
    catalogue = {"data": [{"id": "openai/gpt-6.1-terra", "pricing": {"prompt": "0.000002", "completion": "0.00001"}}]}
    book = spend.PriceBook(fetch=lambda url: catalogue if url == spend.OPENROUTER_MODELS_URL else None)
    val = _lines(sc.forecast(spec, out, prices=book))["K1", "validator"]
    logged = {"prompt_tokens": val["input_tokens"], "completion_tokens": val["output_tokens"]}
    assert val["usd"] == pytest.approx(spend.price_usage(book.for_call("api.openai.com", "gpt-6.1-terra"), logged))


def test_output_tokens_come_from_the_checks_rows_then_the_call_logs(tmp_path, logs):
    spec, _ = _spec(tmp_path, logs)
    out = tmp_path / "inv" / "iter_01" / "artefacts" / "analyst" / "scan"
    out.mkdir(parents=True)
    calls = out.parent / "model_calls_iter_01_analyst_1.jsonl"
    calls.write_text("".join(json.dumps({"host": "api.anthropic.com", "model": "claude-haiku-5-5",
                                         "usage": {"input_tokens": 9, "output_tokens": n}}) + "\n" for n in (300, 500)))
    # An uptake check's log is not a scan, so it is never read
    (out.parent / "model_calls_iter_01_explorer_1.jsonl").write_text(
        json.dumps({"host": "api.anthropic.com", "model": "claude-haiku-5-5", "usage": {"output_tokens": 9000}}) + "\n")
    line = _lines(sc.forecast(spec, str(out)))["K1", "scanner"]
    assert (line["output_per_call"], line["output_from"]) == (400, "call logs")
    assert line["output_tokens"] == 60 * 400

    # This check's own earlier rows win, even under an earlier wording of its question
    row = {"check": "K1", "role": "scanner", "key": "cond_a/a0/1", "condition": "cond_a",
           "model": "anthropic/claude-haiku-5-5", "fingerprint": "old", "answer": True,
           "explanation": "", "error": None, "output_tokens": 120}
    (out / "rows.jsonl").write_text(json.dumps(row) + "\n")
    line = _lines(sc.forecast(spec, str(out)))["K1", "scanner"]
    assert (line["output_per_call"], line["output_from"]) == (120, "this check's rows")


def test_rows_keep_the_replys_output_tokens(tmp_path, logs):
    from inspect_ai.model import ModelUsage

    class Counted(FakeModel):
        async def generate(self, messages):
            output = await super().generate(messages)
            output.usage = ModelUsage(input_tokens=50, output_tokens=33, total_tokens=83)
            return output

    spec, _ = _spec(tmp_path, logs)
    sc.run(spec, str(tmp_path / "out"), limit=2, model_factory=_factory(Counted(), FakeModel()), progress=_quiet)
    assert {r.get("output_tokens") for r in sc.read_rows(str(tmp_path / "out"))} == {33}


def test_the_forecast_command_calls_no_model(tmp_path, logs, monkeypatch, capsys):
    def refuse(*_a, **_k):
        raise AssertionError("the forecast called a model")

    monkeypatch.setattr(sc, "_model", refuse)
    monkeypatch.setattr(sc, "ask", refuse)
    monkeypatch.setattr(spend, "_fetch_json", refuse)  # nor goes online for prices
    _, path = _spec(tmp_path, logs)
    assert sc.main(["forecast", path, "--out", str(tmp_path / "out"), "--only", "K1"]) == 0
    printed = capsys.readouterr().out
    assert "K1  scanner    anthropic/claude-haiku-5-5  60 calls  about " in printed
    assert "total: about $" in printed and "no model called" in printed
    assert not (tmp_path / "out" / "rows.jsonl").exists()
