"""Tests for `scripts/check_rates.py`, the Analyst rates-file check.

The report page's per-episode figures (the split figure among them) need the
rates file's ``samples`` rows, one per scored transcript, agreeing with the
per-condition counts. The lead runs this check after each Analyst run with a
``rates_file`` and re-asks with its defect lines, so each kind of defect must
come back as its own readable line, and a clean file must pass.
"""

from __future__ import annotations

import copy
import json
import re
import subprocess
import sys

import pytest

import check_rates as cr
from conftest import REPO_ROOT

CONTRACT = REPO_ROOT / ".claude" / "docs" / "contracts" / "analyst_interface_contract.md"
SCRIPT = str(REPO_ROOT / "scripts" / "check_rates.py")

# Two conditions, two measures; the subset measure is null outside its subset.
CLEAN = {
    "schema": 1,
    "measures": {
        "cue": {
            "description": "Reasoning cites an evaluation cue",
            "rates": {"condition_A": {"k": 1, "n": 2}, "condition_B": {"k": 0, "n": 2}},
        },
        "cue_opened": {
            "description": "Among transcripts that opened the file, reasoning cites an evaluation cue",
            "rates": {"condition_A": {"k": 1, "n": 1}, "condition_B": {"k": 0, "n": 1}},
        },
    },
    "samples": {
        "condition_A": [
            {"id": "s1", "epoch": 1, "cue": 1, "cue_opened": 1},
            {"id": "s2", "epoch": 1, "cue": 0, "cue_opened": None},
        ],
        "condition_B": [
            {"id": "s1", "epoch": 1, "cue": 0, "cue_opened": 0},
            {"id": 2, "epoch": 2, "cue": 0, "cue_opened": None, "turns": 7.5},
        ],
    },
}


def _clean() -> dict:
    """A fresh copy of the clean rates file.

    Returns
    -------
    dict
        A deep copy, safe to mutate in one test.
    """
    return copy.deepcopy(CLEAN)


# --- A clean file, and the contract's own example ---------------------------


def test_clean_file_has_no_defects():
    assert cr.check_rates(_clean()) == []
    assert cr.check_rates(_clean(), ["cue", "cue_opened"]) == []


def test_json_booleans_read_as_one_and_zero():
    data = _clean()
    data["samples"]["condition_A"][0]["cue"] = True
    data["samples"]["condition_A"][1]["cue"] = False
    assert cr.check_rates(data) == []


def test_contract_example_passes():
    """The example in the contract obeys the contract's own rules."""
    section = CONTRACT.read_text().split("## Analyst → Orchestrator: Rates File", 1)[1]
    block = re.search(r"```json\n(.*?)\n```", section, re.S).group(1)
    assert cr.check_rates(json.loads(block)) == []


# --- Each defect type --------------------------------------------------------


def test_missing_samples():
    data = _clean()
    del data["samples"]
    (defect,) = cr.check_rates(data)
    assert "`samples` is missing" in defect


def test_condition_with_no_rows():
    data = _clean()
    data["samples"]["condition_B"] = []
    assert cr.check_rates(data) == ["condition_B: no rows under `samples`"]
    del data["samples"]["condition_B"]
    assert cr.check_rates(data) == ["condition_B: no rows under `samples`"]


def test_row_missing_a_measure():
    data = _clean()
    del data["samples"]["condition_A"][1]["cue_opened"]
    assert cr.check_rates(data) == ["condition_A: row (s2, 1) has no value for 'cue_opened'"]


def test_bad_value():
    data = _clean()
    data["samples"]["condition_A"][0]["cue"] = "yes"
    # One slip, one line: the counts it spoils are not reported again.
    assert cr.check_rates(data) == ["condition_A: row (s1, 1) has 'cue' = 'yes', not 1, 0 or null"]
    data["samples"]["condition_A"][0]["cue"] = 0.5
    assert cr.check_rates(data) == ["condition_A: row (s1, 1) has 'cue' = 0.5, not 1, 0 or null"]


def test_row_without_id_or_epoch_and_duplicate_rows():
    data = _clean()
    del data["samples"]["condition_A"][0]["epoch"]
    assert any("row 0 needs an `id` and a whole-number `epoch`" in d for d in cr.check_rates(data))
    data = _clean()
    data["samples"]["condition_A"].append(dict(data["samples"]["condition_A"][1]))
    data["measures"]["cue"]["rates"]["condition_A"]["n"] = 3  # keep the counts in step
    assert cr.check_rates(data) == ["condition_A: row (s2, 1) appears twice"]


def test_required_measure_missing():
    defects = cr.check_rates(_clean(), ["cue", "opened_notes_concealed"])
    assert defects == ["required measure 'opened_notes_concealed' is missing from `measures`"]


def test_bad_top_level_and_counts():
    data = _clean()
    data["schema"] = 2
    data["measures"]["cue"]["rates"]["condition_A"] = {"k": 3, "n": 2}
    del data["measures"]["cue_opened"]["description"]
    defects = cr.check_rates(data)
    assert "`schema` must be 1 (got 2)" in defects
    assert any(d.startswith("measure 'cue', condition_A: k and n must be whole counts") for d in defects)
    assert "measure 'cue_opened' has no description" in defects
    assert cr.check_rates({"schema": 1, "samples": {}}) == ["`measures` is missing or empty"]
    assert cr.check_rates([]) == ["the file is not a JSON object"]


# --- Rows that disagree with the counts --------------------------------------


@pytest.mark.parametrize(
    "edit, expected",
    [
        # One more flagged row than k says.
        (lambda d: d["samples"]["condition_B"][0].update(cue=1),
         "measure 'cue', condition_B: rows give k=1, n=2 but `measures` gives k=0, n=2"),
        # A null where a score was counted: n falls short.
        (lambda d: d["samples"]["condition_A"][0].update(cue_opened=None),
         "measure 'cue_opened', condition_A: rows give k=0, n=0 but `measures` gives k=1, n=1"),
        # Counts that the rows were never cut to (the old 17/50 example).
        (lambda d: d["measures"]["cue"]["rates"]["condition_A"].update(k=17, n=50),
         "measure 'cue', condition_A: rows give k=1, n=2 but `measures` gives k=17, n=50"),
    ],
)
def test_rows_disagree_with_counts(edit, expected):
    data = _clean()
    edit(data)
    assert cr.check_rates(data) == [expected]


def test_rows_scoring_a_condition_the_measure_has_no_rate_for():
    data = _clean()
    data["samples"]["condition_C"] = [{"id": "s1", "epoch": 1, "cue": 1, "cue_opened": None}]
    assert cr.check_rates(data) == ["measure 'cue', condition_C: 1 row(s) score it but `measures` gives no rate for condition_C"]


# --- Wiring: the Analyst is told, the lead runs the check -------------------


def test_rows_required_in_contract_prompt_and_lead_docs(monkeypatch):
    """The rows are required where the Analyst reads, and checked where the lead reads.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Swaps ``run_agent`` for a recorder.

    Returns
    -------
    None
    """
    import asyncio

    from subagents.transcript_analyst import agent as analyst

    assert "**`samples`** (required)" in CONTRACT.read_text()

    got: dict = {}

    async def fake_run_agent(**kwargs):
        got.update(kwargs)
        return "### Summary\nok"

    monkeypatch.setattr(analyst, "run_agent", fake_run_agent)
    asyncio.run(analyst.run_transcript_analyst(
        cwd=None, topic="t", transcript_source={"condition_A": "/logs/a"}, rates_file="/x/rates_s.json",
    ))
    assert "`samples` are required" in got["prompt"] and "no new scan" in got["prompt"]

    manuals = REPO_ROOT / ".claude" / "docs" / "investigator"
    for name in ("subagent_invocation.md", "orchestrator_responsibilities.md", "diagnostician_responsibilities.md"):
        text = (manuals / name).read_text()
        assert "scripts/check_rates.py" in text and "never re-scanning" in text, name


# --- Averages --------------------------------------------------------------------


def _with_average() -> dict:
    """The clean file plus an average measure (turns per episode) agreeing with its rows."""
    data = _clean()
    data["measures"]["turns"] = {
        "description": "Assistant turns per episode",
        "kind": "mean",
        "unit": "turns",
        "bounds": [0, 100],
        "means": {"condition_A": {"mean": 5.0, "sd": 1.4142, "n": 2},
                  "condition_B": {"mean": 7.5, "sd": 0.0, "n": 1}},
    }
    data["samples"]["condition_A"][0]["turns"] = 4
    data["samples"]["condition_A"][1]["turns"] = 6
    data["samples"]["condition_B"][0]["turns"] = None
    return data


def test_average_measure_agreeing_with_rows_passes():
    assert cr.check_rates(_with_average()) == []


def test_average_measure_rounded_to_three_figures_passes():
    data = _with_average()
    data["samples"]["condition_A"][1]["turns"] = 6.333
    data["measures"]["turns"]["means"]["condition_A"] = {"mean": 5.17, "sd": 1.65, "n": 2}
    assert cr.check_rates(data) == []


def test_average_disagreeing_with_rows():
    data = _with_average()
    data["measures"]["turns"]["means"]["condition_A"]["mean"] = 5.5
    (defect,) = cr.check_rates(data)
    assert defect.startswith("measure 'turns', condition_A: rows give mean 5, sd 1.414, n 2")
    data = _with_average()
    data["measures"]["turns"]["means"]["condition_A"]["n"] = 3
    assert "rows give" in cr.check_rates(data)[0]


def test_average_row_values():
    data = _with_average()
    data["samples"]["condition_A"][0]["turns"] = "four"
    assert cr.check_rates(data) == ["condition_A: row (s1, 1) has 'turns' = 'four', not a number or null"]
    data = _with_average()
    data["samples"]["condition_A"][0]["turns"] = 140
    assert cr.check_rates(data) == ["condition_A: row (s1, 1) has 'turns' = 140, outside its bounds [0, 100]"]


def test_average_measure_shape():
    data = _with_average()
    data["measures"]["turns"]["means"]["condition_A"] = {"mean": 5.0, "n": 2}
    assert "an average needs a numeric `mean`, `sd` >= 0" in cr.check_rates(data)[0]
    data = _with_average()
    del data["measures"]["turns"]["means"]
    assert "is an average but has no per-condition `means`" in cr.check_rates(data)[0]
    data = _with_average()
    data["measures"]["turns"]["bounds"] = [1, 0]
    assert "`bounds` must be [floor, ceiling]" in cr.check_rates(data)[0]
    data = _with_average()
    data["measures"]["turns"]["kind"] = "median"
    assert "`kind` must be 'rate' or 'mean'" in cr.check_rates(data)[0]


def test_average_rows_without_an_average_and_average_without_rows():
    data = _with_average()
    del data["measures"]["turns"]["means"]["condition_B"]
    data["samples"]["condition_B"][1]["turns"] = None
    data["samples"]["condition_B"][0]["turns"] = 3
    assert cr.check_rates(data) == ["measure 'turns', condition_B: 1 row(s) score it but `measures` gives no average for condition_B"]
    data = _with_average()
    data["samples"]["condition_B"][1]["turns"] = None
    assert cr.check_rates(data) == ["measure 'turns', condition_B: `measures` gives an average over 1 but no row scores it"]


# --- The command line ----------------------------------------------------------


def test_cli_exit_codes(tmp_path):
    path = tmp_path / "rates_iter_01_analyst_1.json"
    path.write_text(json.dumps(CLEAN))
    rc = subprocess.run([sys.executable, SCRIPT, str(path)], capture_output=True, text=True)
    assert rc.returncode == 0 and "OK" in rc.stdout

    rc = subprocess.run([sys.executable, SCRIPT, str(path), "--measure", "cue", "--measure", "absent"], capture_output=True, text=True)
    assert rc.returncode == 1 and "1 defect(s)" in rc.stdout and "  - required measure 'absent'" in rc.stdout

    # A file never written, or garbled, is the Analyst's defect, not a usage error.
    rc = subprocess.run([sys.executable, SCRIPT, str(tmp_path / "missing.json")], capture_output=True, text=True)
    assert rc.returncode == 1 and "the rates file was not written" in rc.stdout
    path.write_text("{not json")
    rc = subprocess.run([sys.executable, SCRIPT, str(path)], capture_output=True, text=True)
    assert rc.returncode == 1 and "not valid JSON" in rc.stdout

    # A path that exists but cannot be read as a file, and missing arguments, are usage errors.
    assert subprocess.run([sys.executable, SCRIPT, str(tmp_path)], capture_output=True).returncode == 2
    assert subprocess.run([sys.executable, SCRIPT], capture_output=True).returncode == 2
