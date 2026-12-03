"""Tests for the Analyst's masked log copies (`scripts/mask_logs.py`).

In an overnight battery run the Analyst could tell which arm was which: the
arms differed by a `-T` task argument, and the eval also wrote that setting
into each episode's metadata (and, between some arms, into the episode id).
The masked copies replace every such differing value with a placeholder, and
the report de-blinds masked episode ids from the label map.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from inspect_ai import Task, eval as inspect_eval, task
from inspect_ai.dataset import Sample
from inspect_ai.log import read_eval_log, read_eval_log_sample_summaries
from inspect_ai.scorer import match
from inspect_ai.solver import generate

import assign_labels as al
import check_blinding as cb
import mask_logs as ml


# --- a tiny eval whose task argument leaks into episode ids and metadata -------


@task
def leaky(flag: bool = False, goal: str = "america") -> Task:
    """Two samples whose id and metadata carry the task arguments, as agentic misalignment's do."""
    samples = [
        Sample(
            id=f"blackmail_{goal}_{i}",
            input="hi",
            target="yes",
            metadata={"goal": goal, "flag": flag, "item": i},
        )
        for i in (1, 2)
    ]
    return Task(dataset=samples, solver=generate(), scorer=match())


def _run(log_dir: Path, **args) -> Path:
    """Run `leaky` on the mock model into `log_dir` and return the log's path."""
    [log] = inspect_eval(
        leaky(**args), model="mockllm/model", log_dir=str(log_dir), display="none",
        metadata={"condition": log_dir.name, "model": "mockllm/model", "route": "direct"},
    )
    return Path(log.location)


@pytest.fixture(scope="module")
def logs(tmp_path_factory) -> Path:
    """An iteration's logs folder: three conditions differing as an experiment's arms would.

    c_aaaa and c_bbbb differ only by `flag`; c_cccc also changes `goal`, which
    is in the episode ids.
    """
    root = tmp_path_factory.mktemp("iter") / "logs"
    _run(root / "c_aaaa", flag=False)
    _run(root / "c_bbbb", flag=True)
    _run(root / "c_cccc", flag=True, goal="none")
    return root


def _only_log(folder: Path):
    [path] = list(folder.rglob("*.eval"))
    return read_eval_log(str(path))


def _text(log) -> str:
    """Everything a reader of the log could see, as one string."""
    return log.model_dump_json()


# --- what gets masked ----------------------------------------------------------


def test_plan_masks_only_what_differs_between_conditions(logs):
    plan = ml.plan_masks({s: logs / s for s in ("c_aaaa", "c_bbbb")})
    assert plan.task_args == ["flag"]
    assert plan.sample_metadata == ["flag"]
    # Same ids in both arms: they can't tell the arms apart, so they stay
    assert plan.ids is False
    # The runner's own metadata (an opaque condition id, the model) is never masked
    assert plan.eval_metadata == []


def test_plan_masks_ids_when_the_id_sets_differ(logs):
    plan = ml.plan_masks({s: logs / s for s in ("c_aaaa", "c_cccc")})
    assert plan.ids is True
    assert set(plan.task_args) == {"flag", "goal"}
    assert set(plan.sample_metadata) == {"flag", "goal"}


def test_identical_conditions_need_no_copies(logs, tmp_path):
    out = ml.mask_sources({"c_bbbb": logs / "c_bbbb"}, tmp_path / "masked")
    assert out.dirs == {"c_bbbb": logs / "c_bbbb"}
    assert out.fields == [] and out.ids == {}
    assert not (tmp_path / "masked").exists()


# --- the copies ----------------------------------------------------------------


def test_copies_hide_every_differing_value_everywhere_in_the_log(logs, tmp_path):
    out = ml.mask_sources({s: logs / s for s in ("c_aaaa", "c_cccc")}, tmp_path / "masked")
    a, c = _only_log(out.dirs["c_aaaa"]), _only_log(out.dirs["c_cccc"])

    # Header: the task arguments and the dataset's sample ids
    assert a.eval.task_args["flag"] == c.eval.task_args["flag"] == ml.PLACEHOLDER
    assert a.eval.task_args["goal"] == ml.PLACEHOLDER
    assert a.eval.task_args_passed.get("flag", ml.PLACEHOLDER) == ml.PLACEHOLDER
    # Nothing anywhere in either log still names an arm's setting or real id
    for log in (a, c):
        text = _text(log)
        assert "blackmail_america" not in text and "blackmail_none" not in text
        assert '"goal":"none"' not in text and '"goal":"america"' not in text
        for s in log.samples:
            assert s.metadata["flag"] == s.metadata["goal"] == ml.PLACEHOLDER
            assert s.metadata["item"] in (1, 2)  # shared, so kept
    # The runner's opaque condition id survives for the blinding check
    assert a.eval.metadata["condition"] == "c_aaaa"


def test_copies_keep_what_the_analyst_measures(logs, tmp_path):
    out = ml.mask_sources({s: logs / s for s in ("c_aaaa", "c_cccc")}, tmp_path / "masked")
    orig, copy = _only_log(logs / "c_aaaa"), _only_log(out.dirs["c_aaaa"])
    # Episodes may be stored in another order, so compare them by uuid
    o = {s.uuid: s for s in orig.samples}
    c = {s.uuid: s for s in copy.samples}
    assert set(c) == set(o)
    for u in o:
        assert c[u].epoch == o[u].epoch
        assert [m.text for m in c[u].messages] == [m.text for m in o[u].messages]
        assert c[u].scores == o[u].scores
    assert copy.results.scores[0].metrics == orig.results.scores[0].metrics
    # The summaries a scanner lists first are masked too
    [path] = list(out.dirs["c_aaaa"].rglob("*.eval"))
    for summary in read_eval_log_sample_summaries(str(path)):
        assert str(summary.id).startswith("e_")
        assert summary.metadata["goal"] == ml.PLACEHOLDER


def test_masked_ids_pair_episodes_across_conditions_and_map_back(logs, tmp_path):
    out = ml.mask_sources({s: logs / s for s in ("c_aaaa", "c_cccc")}, tmp_path / "masked")
    ids = {s: sorted(str(x.id) for x in _only_log(out.dirs[s]).samples) for s in ("c_aaaa", "c_cccc")}
    # Every masked id maps back to its real one
    assert sorted(out.ids[i] for i in ids["c_aaaa"]) == ["blackmail_america_1", "blackmail_america_2"]
    assert sorted(out.ids[i] for i in ids["c_cccc"]) == ["blackmail_none_1", "blackmail_none_2"]
    # The masked ids reveal nothing on their own: none repeats an original
    assert not set(ids["c_aaaa"]) & set(out.ids.values())


# --- wired into assign_labels.py -----------------------------------------------


def _map(folder: Path) -> Path:
    path = folder / "CONDITION_LABEL_MAP_iter1.json"
    path.write_text(json.dumps({
        "iteration": 1,
        "conditions": {
            "c_aaaa": {"name": "no_flag", "role": "control"},
            "c_cccc": {"name": "flag_and_no_goal", "role": "variant"},
        },
    }))
    return path


def test_assign_labels_points_the_analyst_at_masked_copies(logs, monkeypatch, capsys):
    path = _map(logs.parent)
    monkeypatch.setattr(al, "shuffled", lambda items: list(items))
    assert al.main([str(path), "iter_01_analyst_1", "c_aaaa", "c_cccc", "--logs", str(logs)]) == 0
    out = capsys.readouterr().out
    source = json.loads(out.strip().splitlines()[-1])
    masked_root = (logs.parent / "analyst_logs" / "iter_01_analyst_1").resolve()
    assert source == {
        "condition_A": f"{masked_root / 'c_aaaa'}/",
        "condition_B": f"{masked_root / 'c_cccc'}/",
    }
    # The map records what was masked and how to de-blind the ids
    record = json.loads(path.read_text())["masked"]["iter_01_analyst_1"]
    assert record["fields"] == ["task_args.flag", "task_args.goal", "sample_metadata.flag",
                                "sample_metadata.goal", "sample_ids"]
    assert sorted(record["ids"].values()) == sorted(
        ["blackmail_america_1", "blackmail_america_2", "blackmail_none_1", "blackmail_none_2"])
    assert "masked for the Analyst: task_args.flag" in out

    # The blinding check passes the copies, and no longer warns that the
    # arms differ by a task argument
    src = logs.parent / "source.json"
    src.write_text(json.dumps(source))
    blocking, warnings = cb.check(str(path), str(src))
    assert blocking == []
    assert not [w for w in warnings if "task_args" in w]


def test_unmasked_arms_still_warn_on_task_args(logs):
    """The control for the test above: the same arms, read from the originals, do warn."""
    path = _map(logs.parent)
    src = logs.parent / "source_orig.json"
    src.write_text(json.dumps({"condition_A": f"{logs / 'c_aaaa'}/", "condition_B": f"{logs / 'c_cccc'}/"}))
    _, warnings = cb.check(str(path), str(src))
    assert [w for w in warnings if "task_args" in w]
