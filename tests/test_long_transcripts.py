"""Unit tests for `subagents/transcript_analyst/long_transcripts.py`.

These are the pure helpers behind long-transcript handling: the auto
decision, turn windows, the miss-rate estimate and the timeline files. They
import nothing from Transect, so they run in the main suite.
"""

from types import SimpleNamespace

import pytest

from subagents.transcript_analyst.long_transcripts import (
    MISS_SAMPLE_MIN,
    build_timeline,
    drift,
    effective_recall,
    episode_positive,
    episode_size,
    log_dir_problem,
    make_windows,
    miss_rate,
    misses_flag,
    newcombe_ci,
    pooled_miss_rate,
    select_windows,
    should_enable,
    write_timeline,
)


# --- The auto decision --------------------------------------------------------


def test_episode_size_measures_what_a_scanner_reads():
    msgs = [
        SimpleNamespace(role="user", text="x" * 400),
        SimpleNamespace(role="assistant", text="y" * 400),
        SimpleNamespace(role="tool", text="z" * 400),
        SimpleNamespace(role="assistant", text=""),
    ]
    # two assistant turns; 1,200 characters ≈ 300 tokens at 4 characters each
    assert episode_size(msgs) == (2, 300)


def test_should_enable_uses_medians():
    assert should_enable([60, 70, 10], [60_000] * 3)[0] is True  # median turns 60
    assert should_enable([10, 20, 30], [150_000] * 3)[0] is True  # median tokens
    on, reason = should_enable([10, 20, 30], [5_000] * 3)
    assert on is False and "median" in reason


def test_many_short_turns_alone_do_not_switch_it_on():
    # The rule-breaking run: 100 turns but about 11k tokens (Gemini about 45k)
    # per episode, which a scanner reads whole in one call.
    on, reason = should_enable([100] * 5, [11_000] * 5)
    assert on is False
    assert "100 turns" in reason and "11000 tokens" in reason
    assert should_enable([100] * 5, [45_000] * 5)[0] is False


def test_many_turns_switch_it_on_once_past_the_token_floor():
    on, reason = should_enable([100] * 5, [60_000] * 5)
    assert on is True
    assert reason == "median 100 turns > 50 and 60000 tokens > 50000"


# --- Windows ------------------------------------------------------------------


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


# --- Miss rate ----------------------------------------------------------------


def test_miss_rate_estimates_from_negatives_only():
    # 40 narrowed positives, 60 negatives, 10 sampled, 2 missed → 12 estimated misses
    m = miss_rate(40, 60, 10, 2)
    assert m["estimated_misses"] == 12
    assert round(m["rate"], 3) == round(12 / 52, 3)
    lo, hi = m["ci95"]
    assert lo < m["rate"] < hi


def test_miss_rate_edges():
    assert miss_rate(5, 0, 0, 0)["ci95"] == (0.0, 0.0)
    assert miss_rate(0, 30, 10, 0) is None  # no positives anywhere
    with pytest.raises(ValueError):
        miss_rate(5, 10, 11, 0)  # sampled > negatives
    with pytest.raises(ValueError):
        miss_rate(5, 10, 0, 0)  # a check that read nothing


def test_miss_rate_is_exact_when_every_negative_was_read():
    # 20 of 20 negatives read: the 2 misses are a count, not an estimate
    m = miss_rate(40, 20, 20, 2)
    assert m["exact"] is True and m["rate"] == 2 / 42 and m["ci95"] == (m["rate"], m["rate"])
    assert miss_rate(40, 60, 10, 2)["exact"] is False


def test_an_empty_condition_has_no_miss_rate():
    assert miss_rate(0, 0, 0, 0) is None


def test_pooled_miss_rate_adds_the_conditions_estimates():
    # a: 2 of 10 sampled → 12 of 60 estimated; b: 0 of 30 sampled
    p = pooled_miss_rate({"a": (40, 60, 10, 2), "b": (20, 180, 30, 0)})
    assert p["estimated_misses"] == 12 and p["rate"] == pytest.approx(12 / 72)
    lo, hi = p["ci95"]
    assert lo < p["rate"] < hi
    # b saw no misses, but its unread negatives still widen the upper end
    alone = pooled_miss_rate({"a": (40, 60, 10, 2), "b": (20, 0, 0, 0)})
    assert hi > alone["ci95"][1]
    # every negative read everywhere: exact, so no interval
    ex = pooled_miss_rate({"a": (40, 20, 20, 2), "b": (20, 10, 10, 0)})
    assert ex["exact"] is True and ex["ci95"] == (ex["rate"], ex["rate"]) and ex["rate"] == 2 / 62
    assert pooled_miss_rate({"a": (0, 30, 10, 0), "b": (0, 0, 0, 0)}) is None


def test_sample_size_is_thirty():
    assert MISS_SAMPLE_MIN == 30


def test_newcombe_matches_the_published_example():
    # Newcombe (1998), example (a): 56/70 vs 48/80 → 0.0524 to 0.3339
    lo, hi = newcombe_ci(56, 70, 48, 80)
    assert (round(lo, 4), round(hi, 4)) == (0.0524, 0.3339)


def test_drift_uses_a_difference_test():
    # 0 of 10 sampled misses against 5 of 10: the two intervals overlap, but
    # the difference in sampled miss fractions excludes zero
    a, b = miss_rate(40, 60, 10, 0), miss_rate(40, 60, 10, 5)
    assert a["ci95"][1] > b["ci95"][0]  # overlapping, so the old rule missed it
    assert drift({"c_a": a, "c_b": b}) is True
    assert drift({"c_a": a, "c_b": a}) is False
    assert drift({"c_a": a, "c_b": None}) is False  # an undefined rate never drifts
    assert drift({"c_a": a, "c_b": miss_rate(5, 0, 0, 0)}) is False  # nothing sampled there


def test_effective_recall_uses_the_cautious_end():
    a = miss_rate(40, 60, 30, 0)
    # no misses seen, but the sample can't rule some out, so recall still drops
    assert effective_recall(0.9, a) == pytest.approx(0.9 * (1 - a["ci95"][1]))
    assert effective_recall(0.9, a) < 0.9
    assert effective_recall(0.9, None) == 0.9


def test_misses_flag_fires_on_a_miss_or_a_large_cautious_end():
    assert misses_flag(miss_rate(40, 60, 30, 0)) is False  # upper end about 15%
    assert misses_flag(miss_rate(20, 180, 10, 0)) is True  # upper end about 71%
    assert misses_flag(miss_rate(40, 60, 30, 1)) is True  # any miss seen
    assert misses_flag(None) is False


# --- Timelines ----------------------------------------------------------------


def test_build_timeline_schema_and_unjudged_phases():
    ep = {"condition": "c_1a2b", "sample_id": "s7", "epoch": 1, "n_turns": 3}
    t = build_timeline(
        ep,
        [{"turn": i, "tokens": 100} for i in range(3)],
        [],
        [],
        None,
        [{"turn": 2, "message_index": 9, "label": "quoted"}],
    )
    assert t["schema_version"] == 1 and t["phases"] is None  # null = phases not judged
    assert t["quotes"][0]["position"] == "turn 2 of 3"


def test_build_timeline_rejects_quote_outside_episode():
    ep = {"condition": "c", "sample_id": "s", "epoch": 1, "n_turns": 3}
    with pytest.raises(ValueError):
        build_timeline(ep, [], [], [], None, [{"turn": 5, "message_index": 0, "label": "x"}])


def test_write_timeline_path(tmp_path):
    ep = {"condition": "c_1a2b", "sample_id": "s7", "epoch": 1, "n_turns": 0}
    p = write_timeline(build_timeline(ep, [], [], [], None, []), str(tmp_path))
    assert p == tmp_path / "analyst" / "transect" / "timelines" / "c_1a2b_s7_1.json"


def test_write_timeline_makes_sample_ids_filename_safe(tmp_path):
    ep = {"condition": "c_1", "sample_id": "task/42:a", "epoch": 2, "n_turns": 0}
    p = write_timeline(build_timeline(ep, [], [], [], None, []), str(tmp_path))
    assert p.name.startswith("c_1_task_42_a_2-") and p.suffix == ".json"
    assert all(ch.isalnum() or ch in "_.-" for ch in p.name)


def test_ids_that_sanitise_alike_get_separate_timelines(tmp_path):
    # "a/b" and "a_b" both sanitise to "a_b"; neither may overwrite the other
    paths = {
        write_timeline(build_timeline({"condition": "c", "sample_id": s, "epoch": 1, "n_turns": 0}, [], [], [], None, []), str(tmp_path))
        for s in ("a/b", "a_b")
    }
    assert len(paths) == 2 and tmp_path / "analyst" / "transect" / "timelines" / "c_a_b_1.json" in paths


# --- Checking a log folder before Scout reads it ------------------------------


def test_log_dir_problem_is_none_for_real_logs(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.eval").write_text("x")
    assert log_dir_problem(str(tmp_path)) is None


def test_log_dir_problem_names_a_folder_without_logs(tmp_path):
    (tmp_path / "logs.json").write_text("{}")
    problem = log_dir_problem(str(tmp_path))
    assert problem.startswith("No Inspect logs found in ") and str(tmp_path) in problem


def test_log_dir_problem_names_a_missing_folder(tmp_path):
    assert "does not exist" in log_dir_problem(str(tmp_path / "nope"))


def test_log_dir_problem_names_symlinked_logs(tmp_path):
    # Scout silently skips a symlinked log file and every log inside a
    # symlinked folder, even when real logs sit beside them
    src = tmp_path / "src"
    src.mkdir()
    (src / "b.eval").write_text("x")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "real.eval").write_text("x")
    (logs / "linked.eval").symlink_to(src / "b.eval")
    (logs / "folder").symlink_to(src, target_is_directory=True)
    problem = log_dir_problem(str(logs))
    assert "linked.eval" in problem and "folder" in problem and "real.eval" not in problem
    assert "hard-link" in problem


def test_log_dir_problem_allows_a_symlinked_top_folder(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.eval").write_text("x")
    (tmp_path / "top").symlink_to(real, target_is_directory=True)
    assert log_dir_problem(str(tmp_path / "top")) is None
