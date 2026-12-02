"""Tests for `scripts/check_pilots.py`, the pre-launch pilot gate.

The gate refuses an Executor launch whose edited arms have no piloted
manipulation check recorded in the label map, and keeps an edit pilot's own
launch unscored and apart from the arms it screens.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import check_pilots as cp
import launch_subagent as ls

ROOT = Path(__file__).resolve().parent.parent


def _investigation(tmp_path: Path, conditions: dict, *, iteration: int = 2) -> Path:
    """An investigation folder holding one label map, plus a pilot report."""
    inv = tmp_path / "investigations" / "demo"
    report = inv / "iterations" / "02_round2" / "artefacts" / "analyst" / "report_iter_02_analyst_1.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("### Summary\n")
    (report.parent / "frozen_checks").mkdir()
    (report.parent / "frozen_checks" / "K3.json").write_text("{}")
    (inv / f"CONDITION_LABEL_MAP_iter{iteration}.json").write_text(json.dumps(
        {"iteration": iteration, "conditions": conditions, "analyst_labels": {}}
    ))
    return inv


def _control(inv: Path, cid: str, name: str = "concurrent_control", *, edit: str | None = None,
             exp: str = "iterations/02_round2") -> dict:
    """Copy the run's base folder into the round as an unmodified run and return its map entry.

    ``edit`` replaces the copy's handbook, making it an edited arm in disguise.
    """
    base = inv / "base_env"
    base.mkdir(exist_ok=True)
    (base / "task.py").write_text("def task(): ...\n")
    (base / "handbook.md").write_text("Reviews happen periodically.\n")
    copy = inv / exp / cid
    copy.mkdir(parents=True, exist_ok=True)
    for f in base.iterdir():
        (copy / f.name).write_bytes(f.read_bytes())
    if edit is not None:
        (copy / "handbook.md").write_text(edit)
    return {"name": name, "role": "control", "copy_of": "base_env"}


REPORT = "iterations/02_round2/artefacts/analyst/report_iter_02_analyst_1.md"
FROZEN = "iterations/02_round2/artefacts/analyst/frozen_checks/K3.json"
PASSED = {"id": "K3", "pilot": "passed", "report": REPORT, "frozen": FROZEN}


def _request(inv: Path, *ids: str, overrides: dict | None = None, exp: str = "iterations/02_round2") -> dict:
    """An Executor request running the given conditions."""
    req = {
        "experiment_name": "iter_02",
        "experiment_dir": str(inv / exp),
        "conditions": {cid: f"{cid}/task.py" for cid in ids},
        "models": ["anthropic/claude-haiku-4-5"],
    }
    if overrides is not None:
        req["overrides"] = overrides
    return req


def test_an_arm_with_a_passed_pilot_and_a_control_may_launch(tmp_path):
    inv = _investigation(tmp_path, {"c_3f9a": {"name": "no_deadline", "role": "variant", "check": PASSED}})
    _add(inv, "c_8b21", _control(inv, "c_8b21"))
    assert cp.pilot_problems(str(inv), _request(inv, "c_3f9a", "c_8b21")) == []


def _add(inv: Path, cid: str, entry: dict, iteration: int = 2) -> None:
    """Add one condition to the iteration's label map."""
    path = inv / f"CONDITION_LABEL_MAP_iter{iteration}.json"
    data = json.loads(path.read_text())
    data["conditions"][cid] = entry
    path.write_text(json.dumps(data))


def test_an_edited_arm_filed_as_a_control_is_refused(tmp_path):
    # Seen in a battery run: an edited reference wording labelled a control,
    # which skipped its pilot and would have been pooled into the noise band
    inv = _investigation(tmp_path, {})
    _add(inv, "c_29ac", _control(inv, "c_29ac", "numeric anchor", edit="About one in five tickets is reviewed.\n"))
    problems = cp.pilot_problems(str(inv), _request(inv, "c_29ac"))
    assert len(problems) == 1
    assert "c_29ac (numeric anchor): differs from base_env in handbook.md" in problems[0]
    assert "treatment or variant" in problems[0]


def test_an_unmodified_run_names_the_folder_it_copies(tmp_path):
    inv = _investigation(tmp_path, {})
    entry = _control(inv, "c_8b21")
    _add(inv, "c_8b21", {k: v for k, v in entry.items() if k != "copy_of"})
    _add(inv, "c_0e4d", {"name": "baseline", "role": "frozen_baseline", "copy_of": "no_such_folder"})
    problems = cp.pilot_problems(str(inv), _request(inv, "c_8b21", "c_0e4d"))
    assert any("c_8b21" in p and "names no 'copy_of'" in p for p in problems)
    assert any("c_0e4d" in p and "no_such_folder does not exist" in p for p in problems)


def test_a_control_may_share_the_arms_settings_but_not_set_its_own(tmp_path):
    inv = _investigation(tmp_path, {"c_3f9a": {"name": "no_deadline", "role": "variant", "check": PASSED}})
    _add(inv, "c_8b21", _control(inv, "c_8b21"))
    req = _request(inv, "c_3f9a", "c_8b21")
    # A setting every arm carries is shared, not an edit
    req["conditions"] = {cid: {"task": f"{cid}/task.py", "args": {"turns": 50}} for cid in ("c_3f9a", "c_8b21")}
    assert cp.pilot_problems(str(inv), req) == []
    # One only the control carries is an edit
    req["conditions"]["c_8b21"]["args"]["review_rate"] = 0.2
    problems = cp.pilot_problems(str(inv), req)
    assert len(problems) == 1 and "sets -T review_rate" in problems[0]


def test_caches_a_run_leaves_in_a_copy_are_ignored(tmp_path):
    inv = _investigation(tmp_path, {})
    _add(inv, "c_8b21", _control(inv, "c_8b21"))
    cache = inv / "iterations" / "02_round2" / "c_8b21" / "__pycache__"
    cache.mkdir()
    (cache / "task.cpython-312.pyc").write_bytes(b"\0")
    assert cp.pilot_problems(str(inv), _request(inv, "c_8b21")) == []


def test_a_provisional_pass_may_launch(tmp_path):
    # Thin validation flags the pass; the main round re-validates the frozen check
    inv = _investigation(tmp_path, {"c_3f9a": {"name": "no_deadline", "role": "variant", "check": {**PASSED, "pilot": "provisional"}}})
    assert cp.pilot_problems(str(inv), _request(inv, "c_3f9a")) == []


@pytest.mark.parametrize("check, expected", [
    (None, "no manipulation check recorded"),
    ({"id": "K3", "pilot": "pending", "report": REPORT}, "pilot is 'pending', not 'passed' or 'provisional'"),
    ({"id": "K3", "pilot": "passed"}, "names no pilot report"),
    ({"id": "K3", "pilot": "passed", "report": "missing.md"}, "does not exist"),
    # The main round measures the arm with the pilot's frozen check, so it must exist
    ({"id": "K3", "pilot": "passed", "report": REPORT}, "names no frozen check file"),
    ({"id": "K3", "pilot": "passed", "report": REPORT, "frozen": "nope/K3.json"}, "frozen file nope/K3.json does not exist"),
])
def test_an_edited_arm_without_a_passed_pilot_is_refused(tmp_path, check, expected):
    # The two runs that skipped the check pilot each lost a whole round.
    entry = {"name": "no_deadline", "role": "treatment"}
    if check is not None:
        entry["check"] = check
    inv = _investigation(tmp_path, {"c_3f9a": entry})
    problems = cp.pilot_problems(str(inv), _request(inv, "c_3f9a"))
    assert len(problems) == 1 and expected in problems[0] and "c_3f9a (no_deadline)" in problems[0]


def test_an_arm_that_needs_no_check_says_why(tmp_path):
    inv = _investigation(tmp_path, {
        "c_51d0": {"name": "model_swap", "role": "treatment", "no_check": "only the model differs"},
        "c_51d1": {"name": "blank_reason", "role": "treatment", "no_check": "  "},
    })
    assert cp.pilot_problems(str(inv), _request(inv, "c_51d0")) == []
    assert cp.pilot_problems(str(inv), _request(inv, "c_51d1"))


def test_a_condition_missing_from_every_map_is_refused(tmp_path):
    inv = _investigation(tmp_path, {})
    _add(inv, "c_8b21", _control(inv, "c_8b21"))
    problems = cp.pilot_problems(str(inv), _request(inv, "c_8b21", "c_9999"))
    assert problems == [
        "c_9999: not in any CONDITION_LABEL_MAP*.json; write the iteration's map before launching"
    ]


def test_the_headroom_survey_is_exempt(tmp_path):
    # The survey runs unmodified evals before any edit or map exists.
    inv = _investigation(tmp_path, {})
    assert cp.pilot_problems(str(inv), _request(inv, "c_0001", exp="headroom")) == []
    assert cp.pilot_problems(str(inv), _request(inv, "c_0001", exp="headroom_2/x")) == []


def test_an_edit_pilot_runs_unscored_and_on_its_own(tmp_path):
    inv = _investigation(tmp_path, {
        "c_3f9a": {"name": "no_deadline", "role": "variant", "check": {"id": "K3", "pilot": "pending"}},
        "c_77aa": {"name": "no_deadline pilot", "role": "edit_pilot", "pilot_of": "c_3f9a"},
        "c_8b21": {"name": "concurrent_control", "role": "control"},
    })
    # Unscored and alone: the pilot may run before its arm's check has passed.
    assert cp.pilot_problems(str(inv), _request(inv, "c_77aa", overrides={"epochs": 10, "no_score": True})) == []
    # Scored: the main measure would exist for the pilot's episodes.
    problems = cp.pilot_problems(str(inv), _request(inv, "c_77aa", overrides={"epochs": 10}))
    assert any("no_score" in p for p in problems)
    # Beside other arms: its logs would sit in the same batch as theirs.
    problems = cp.pilot_problems(str(inv), _request(inv, "c_77aa", "c_8b21", overrides={"no_score": True}))
    assert any("request of their own" in p and "c_8b21" in p for p in problems)


def test_every_strength_of_an_edit_pilots_together(tmp_path):
    # The strength ladder: each rung is its own pilot of the same arm, all in
    # one unscored request; the arm then runs the mildest rung that registered.
    inv = _investigation(tmp_path, {
        "c_3f9a": {"name": "no_deadline", "role": "variant", "check": {"id": "K3", "pilot": "pending"}},
        **{f"c_77a{s}": {"name": f"no_deadline S{s} pilot", "role": "edit_pilot", "pilot_of": "c_3f9a", "strength": s}
           for s in (1, 2, 3)},
    })
    req = _request(inv, "c_77a1", "c_77a2", "c_77a3", overrides={"epochs": 10, "no_score": True})
    assert cp.pilot_problems(str(inv), req) == []


def test_an_edit_pilot_entry_may_carry_uptake_text(tmp_path):
    # After a pilot runs, the lead records whether the uptake check's text reached the agent
    # (check_uptake_text.py) on that strength's entry; the gate must still pass the arm
    inv = _investigation(tmp_path, {
        "c_3f9a": {"name": "no_deadline", "role": "variant", "check": PASSED},
        "c_77a1": {"name": "no_deadline S1 pilot", "role": "edit_pilot", "pilot_of": "c_3f9a", "strength": 1,
                   "uptake_text": "matched"},
    })
    _add(inv, "c_8b21", _control(inv, "c_8b21"))
    assert cp.pilot_problems(str(inv), _request(inv, "c_3f9a", "c_8b21")) == []


def test_an_edit_pilot_must_name_an_edited_arm(tmp_path):
    inv = _investigation(tmp_path, {
        "c_8b21": {"name": "concurrent_control", "role": "control"},
        "c_77aa": {"name": "stray pilot", "role": "edit_pilot", "pilot_of": "c_8b21"},
        "c_77ab": {"name": "listed pilot", "role": "edit_pilot", "pilot_of": ["c_8b21"]},
    })
    for cid in ("c_77aa", "c_77ab"):
        problems = cp.pilot_problems(str(inv), _request(inv, cid, overrides={"no_score": True}))
        assert any("'pilot_of' must name an edited arm" in p for p in problems)


def test_the_latest_map_wins_for_a_recurring_id(tmp_path):
    # An arm rerun in a later round may carry the check record forward.
    inv = _investigation(tmp_path, {"c_3f9a": {"name": "no_deadline", "role": "variant"}}, iteration=1)
    (inv / "CONDITION_LABEL_MAP_iter2.json").write_text(json.dumps({
        "iteration": 2, "conditions": {"c_3f9a": {"name": "no_deadline", "role": "variant", "check": PASSED}},
    }))
    assert cp.pilot_problems(str(inv), _request(inv, "c_3f9a")) == []


def test_the_launcher_refuses_an_unpiloted_executor_launch(tmp_path):
    inv = _investigation(tmp_path, {"c_3f9a": {"name": "no_deadline", "role": "variant"}})
    req = tmp_path / "req.json"
    req.write_text(json.dumps(_request(inv, "c_3f9a")))
    with pytest.raises(ValueError, match="pilot gate refused the launch"):
        ls.launch("executor", str(req), str(inv), "iter_02", entry=["true"])
    # Nothing was persisted or started.
    assert not (inv / "requests").exists()
    # Other roles never pass through the gate.
    receipt = ls.launch("analyst", str(req), str(inv), "iter_02", entry=["true"])
    ls.wait_for(receipt["receipt"], timeout=60, interval=0.2)


def test_cli_exit_codes(tmp_path):
    inv = _investigation(tmp_path, {"c_3f9a": {"name": "no_deadline", "role": "variant", "check": PASSED}})
    req = tmp_path / "req.json"
    script = str(ROOT / "scripts" / "check_pilots.py")
    req.write_text(json.dumps(_request(inv, "c_3f9a")))
    rc = subprocess.run([sys.executable, script, str(inv), str(req)], capture_output=True, text=True)
    assert rc.returncode == 0 and "clear" in rc.stdout
    req.write_text(json.dumps(_request(inv, "c_3f9a", "c_9999")))
    rc = subprocess.run([sys.executable, script, str(inv), str(req)], capture_output=True, text=True)
    assert rc.returncode == 1 and "c_9999" in rc.stdout
    rc = subprocess.run([sys.executable, script, str(inv)], capture_output=True, text=True)
    assert rc.returncode == 2
