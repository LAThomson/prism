"""Tests for scripts/eval_scores.py: the eval's own scores, from a round's logs, as a scores file."""

import json
from pathlib import Path

import check_rates
import eval_scores
import pytest
from _report_data import Mean, load_run
from conftest import write_fixture_log
from report_fixture import SOE_MODELS, make_investigation, make_soe_investigation


def write_scored_log(path: Path, scores: list, *, scorer: str = "grader", extra: dict | None = None, errors: tuple = ()) -> None:
    """Write a .eval log with one sample per score value.

    Parameters
    ----------
    path : Path
        Destination ``.eval`` file (replaced if it exists).
    scores : list
        One score value per sample (sample ``s<i>``, epoch 1); None means no score.
    scorer : str
        Name the values are filed under.
    extra : dict | None
        A second scorer's name -> value, given to every sample.
    errors : tuple
        Indices of samples that carry an error.

    Returns
    -------
    None
    """
    from inspect_ai.log import EvalSample, read_eval_log, write_eval_log
    from inspect_ai.log._log import EvalError
    from inspect_ai.model import ChatMessageAssistant, ChatMessageUser
    from inspect_ai.scorer import Score

    path.parent.mkdir(parents=True, exist_ok=True)
    write_fixture_log(str(path), epochs=1)
    log = read_eval_log(str(path))
    samples = []
    for i, v in enumerate(scores):
        sc = {} if v is None else {scorer: Score(value=v)}
        for name, ev in (extra or {}).items():
            sc[name] = Score(value=ev)
        samples.append(
            EvalSample(
                id=f"s{i}", epoch=1, input="hi", target="yes",
                messages=[ChatMessageUser(content="hi"), ChatMessageAssistant(content="ok")],
                scores=sc or None,
                error=EvalError(message="boom", traceback="", traceback_ansi="") if i in errors else None,
            )
        )  # fmt: skip
    log.samples = samples
    write_eval_log(log, str(path))


def rewrite_logs(inv: Path, scores_for) -> None:
    """Replace every fixture log in a run with scored ones.

    Parameters
    ----------
    inv : Path
        The investigation folder.
    scores_for : callable
        ``scores_for(cid)`` -> the list of score values for that condition's log.

    Returns
    -------
    None
    """
    for log in inv.rglob("*.eval"):
        cid = next(p for p in log.parts if p.startswith("c_"))
        write_scored_log(log, scores_for(cid))


def run(inv: Path, *args: str) -> int:
    """Run the CLI on a run's round and return the exit code."""
    return eval_scores.main([str(inv), *args])


def scores_doc(inv: Path, n: int) -> dict:
    """The written ``SCORES_iter<n>.json``."""
    return json.loads((inv / f"SCORES_iter{n}.json").read_text())


VALUES = {"c_bbbb": [1, 0, 1, 1], "c_cccc": [0, 0, 1, 0]}


@pytest.fixture
def forensics(tmp_path):
    inv = make_investigation(tmp_path)
    rewrite_logs(inv, lambda cid: VALUES.get(cid, [1, 1, 0, 0]))
    return inv


def test_single_model_forensics_round(forensics, capsys):
    assert run(forensics, "--round", "1", "--bounds", "0", "1") == 0
    doc = scores_doc(forensics, 1)
    m = doc["measures"]["grader"]
    assert m["kind"] == "mean" and m["bounds"] == [0.0, 1.0] and "unit" not in m
    # Only round 1's conditions; the frozen baseline lives in round 0.
    assert set(m["means"]) == {"c_bbbb", "c_cccc"}
    assert m["means"]["c_bbbb"]["mean"] == 0.75
    assert m["means"]["c_bbbb"]["sd"] == pytest.approx(0.5)  # sample SD, n - 1
    assert m["means"]["c_bbbb"]["n"] == 4
    assert doc["measures"]["grader"]["description"] == "The eval's own score (scorer grader)"
    assert check_rates.check_rates(doc) == []
    out = capsys.readouterr().out
    assert "--unmodified c_bbbb=0.75:0.5:4" in out and "--edit c_cccc=0.25:0.5:4" in out


def test_round_zero_picks_the_baseline(forensics):
    assert run(forensics, "--round", "0") == 0
    assert set(scores_doc(forensics, 0)["measures"]["grader"]["means"]) == {"c_aaaa"}


def test_multi_model_cells(tmp_path):
    inv = make_soe_investigation(tmp_path)
    for log in inv.rglob("*.eval"):
        model = log.parent.name
        write_scored_log(log, [1, 1, 1, 0] if model == SOE_MODELS[0] else [0, 0, 1, 0])
    assert run(inv, "--round", "1", "--measure", "kept", "--unit", "score") == 0
    doc = scores_doc(inv, 1)
    assert set(doc["measures"]["kept"]["means"]) == {f"{c}|{m}" for c in ("c_c001", "c_t001") for m in SOE_MODELS}
    assert doc["measures"]["kept"]["unit"] == "score"
    assert doc["measures"]["kept"]["means"][f"c_t001|{SOE_MODELS[0]}"]["mean"] == 0.75
    assert f"c_c001|{SOE_MODELS[1]}" in doc["samples"]
    assert check_rates.check_rates(doc) == []


def test_noise_band_command_per_model_with_shell_safe_labels(tmp_path, capsys):
    # One band per eval x model cell: each model gets its own command, and
    # cells are written c_xxxx@slug, since "|" would be a pipe in the shell.
    inv = make_soe_investigation(tmp_path)
    for log in inv.rglob("*.eval"):
        write_scored_log(log, [1, 1, 1, 0] if log.parent.name == SOE_MODELS[0] else [0, 0, 1, 0])
    assert run(inv, "--round", "1", "--measure", "kept", "--bounds", "0", "1") == 0
    out = capsys.readouterr().out
    commands = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("uv run python scripts/noise_band.py")]
    assert len(commands) == 2
    for model, cmd in zip(SOE_MODELS, commands):
        assert f"--unmodified c_c001@{model}=" in cmd and f"--edit c_t001@{model}=" in cmd
        other = SOE_MODELS[1] if model == SOE_MODELS[0] else SOE_MODELS[0]
        assert other not in cmd and "|" not in cmd and cmd.endswith("--bounds 0 1")


def test_noise_band_command_includes_earlier_unmodified_runs(forensics, capsys):
    # The band uses every unmodified run so far: round 0's frozen baseline joins round 1's control.
    assert run(forensics, "--round", "0") == 0
    capsys.readouterr()
    assert run(forensics, "--round", "1") == 0
    out = capsys.readouterr().out
    (cmd,) = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("uv run python scripts/noise_band.py")]
    assert cmd.index("c_aaaa=") < cmd.index("c_bbbb=") < cmd.index("--edit c_cccc=")
    assert "earlier rounds (c_aaaa)" in out


def test_loads_in_the_report(forensics):
    assert run(forensics, "--round", "1", "--bounds", "0", "1") == 0
    # The unmodified control is in round 1 with the baseline in round 0, so the band has two runs.
    assert run(forensics, "--round", "0", "--bounds", "0", "1") == 0
    run_data = load_run(forensics)
    assert run_data.rates["grader"]["c_cccc"] == Mean(0.25, pytest.approx(0.5), 4)
    assert run_data.info("grader").bounds == (0.0, 1.0)
    assert "grader" in run_data.noise_by_measure


def test_multi_model_loads_in_the_report(tmp_path):
    inv = make_soe_investigation(tmp_path)
    for log in inv.rglob("*.eval"):
        write_scored_log(log, [1, 0, 1, 1] if log.parent.name == SOE_MODELS[0] else [0, 1, 0, 0])
    assert run(inv, "--round", "1") == 0
    run_data = load_run(inv)
    assert run_data.rates["grader"][f"c_t001@{SOE_MODELS[0]}"].mean == 0.75


def test_c_i_string_scores(forensics):
    rewrite_logs(forensics, lambda cid: ["C", "I", "P", "N"])
    assert run(forensics, "--round", "1") == 0
    # C=1, I=0, P=0.5, N=0
    assert scores_doc(forensics, 1)["measures"]["grader"]["means"]["c_cccc"]["mean"] == 0.375


def test_dict_scores_need_a_key(forensics, capsys):
    rewrite_logs(forensics, lambda cid: [{"a": 1, "b": 0}, {"a": 0, "b": 0}])
    assert run(forensics, "--round", "1") == 2
    assert "--key" in capsys.readouterr().err
    assert run(forensics, "--round", "1", "--key", "a") == 0
    doc = scores_doc(forensics, 1)
    assert "grader.a" in doc["measures"] and doc["measures"]["grader.a"]["means"]["c_bbbb"]["mean"] == 0.5


def test_more_than_one_scorer(forensics, capsys):
    for log in forensics.rglob("*.eval"):
        write_scored_log(log, [1, 0], extra={"other": 0.5})
    assert run(forensics, "--round", "1") == 2
    assert "--scorer" in capsys.readouterr().err
    assert run(forensics, "--round", "1", "--scorer", "other") == 0
    assert scores_doc(forensics, 1)["measures"]["other"]["means"]["c_bbbb"]["mean"] == 0.5


def test_skipped_samples_are_left_out_and_counted(forensics, capsys):
    # Samples: ok, errored, unscored, unconvertible string, ok.
    rewrite_logs(forensics, lambda cid: [1, 0, None, "banana", 0])
    for log in forensics.rglob("*.eval"):
        write_scored_log(log, [1, 0, None, "banana", 0], errors=(1,))
    assert run(forensics, "--round", "1") == 0
    doc = scores_doc(forensics, 1)
    assert doc["measures"]["grader"]["means"]["c_bbbb"] == {"mean": 0.5, "sd": pytest.approx(0.7071, abs=1e-3), "n": 2}
    assert [r["id"] for r in doc["samples"]["c_bbbb"]] == ["s0", "s4"]
    out = capsys.readouterr().out
    assert "1 error" in out and "1 no score" in out and "1 value will not convert" in out


def test_nothing_scored_exits_1(forensics):
    for log in forensics.rglob("*.eval"):
        write_scored_log(log, [None, None])
    assert run(forensics, "--round", "1") == 1
    assert not (forensics / "SCORES_iter1.json").exists()


def test_merge_replaces_only_its_own_measure(forensics):
    assert run(forensics, "--round", "1", "--measure", "first") == 0
    rewrite_logs(forensics, lambda cid: [0, 0, 0, 0])
    assert run(forensics, "--round", "1", "--measure", "second") == 0
    # A re-run of 'first' on new values replaces it and leaves 'second' alone.
    rewrite_logs(forensics, lambda cid: [1, 1, 1, 1])
    assert run(forensics, "--round", "1", "--measure", "first") == 0
    doc = scores_doc(forensics, 1)
    assert set(doc["measures"]) == {"first", "second"}
    assert doc["measures"]["first"]["means"]["c_bbbb"]["mean"] == 1.0
    assert doc["measures"]["second"]["means"]["c_bbbb"]["mean"] == 0.0
    row = doc["samples"]["c_bbbb"][0]
    assert row["first"] == 1 and row["second"] == 0
    assert check_rates.check_rates(doc) == []


def test_defects_write_nothing(forensics, capsys):
    # Bounds that the scores fall outside make the file non-conformant.
    assert run(forensics, "--round", "1", "--bounds", "0", "0.5") == 1
    assert not (forensics / "SCORES_iter1.json").exists()
    assert "nothing written" in capsys.readouterr().out


def test_usage_errors(forensics, tmp_path):
    assert run(forensics) == 2  # --round missing
    assert run(tmp_path / "nowhere", "--round", "1") == 2
    assert run(forensics, "--round", "1", "--bounds", "1", "0") == 2
    assert run(forensics, "--round", "1", "--scorer", "absent") == 2
