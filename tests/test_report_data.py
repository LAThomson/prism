"""Tests for scripts/_report_data.py: loading a finished run into de-blinded RunData."""

import json
import shutil

import pytest

from _report_data import Rate, ReportDataError, load_run
from report_fixture import make_investigation


def test_load_run_deblinds_rates(tmp_path):
    run = load_run(make_investigation(tmp_path))
    assert run.rates["conceal_among_readers"]["c_cccc"] == Rate(2, 38)
    assert run.conditions["c_bbbb"].role == "control"


def test_conditions_rounds_and_logs(tmp_path):
    run = load_run(make_investigation(tmp_path))
    # The frozen baseline is in both maps but only lives in round 0.
    assert run.conditions["c_aaaa"].iteration == 0
    assert run.conditions["c_cccc"].iteration == 1
    assert run.conditions["c_cccc"].env_dir.name == "c_cccc"
    assert [p.suffix for p in run.conditions["c_bbbb"].log_paths] == [".eval"]
    assert [r.tag for r in run.rounds] == ["00_round0", "01_round1"]
    assert run.rounds[1].cids == ["c_bbbb", "c_cccc"]
    assert run.rounds[1].summary == "Removing the edit cut concealment."
    assert run.verdicts["c_cccc"].check == "passed"
    assert run.primary_measure == "conceal_among_readers"
    assert run.measure_text["conceal_among_readers"].startswith("Concealed")
    assert set(run.samples) == {"c_aaaa", "c_bbbb", "c_cccc"}
    assert run.transcribed == []  # filled later, when claims use the no-records fallback


def test_rate_pct_and_wilson():
    r = Rate(2, 38)
    assert r.pct == 5.3
    lo, hi = r.wilson95
    assert 0 < lo < r.pct < hi < 100
    assert Rate(0, 0).wilson95 == (0.0, 0.0)


def test_noise_band_is_range_over_unmodified_draws(tmp_path):
    run = load_run(make_investigation(tmp_path))
    # control 50.0%, frozen baseline 35.0% -> range 15.0
    assert run.noise == 15.0


def test_noise_band_none_with_one_unmodified_draw(tmp_path):
    inv = make_investigation(tmp_path)
    shutil.rmtree(inv / "iterations" / "00_round0" / "artefacts")
    assert load_run(inv).noise is None


def _set_verdict(inv, **fields):
    """Overwrite fields of the fixture's verdict for the round-1 edit ``c_cccc``."""
    path = inv / "CONDITION_VERDICTS_iter1.json"
    doc = json.loads(path.read_text())
    doc["conditions"]["c_cccc"].update(fields)
    path.write_text(json.dumps(doc))


def test_no_check_verdict_keeps_primary_measure_and_noise(tmp_path):
    # An edit run without a construal check still names its measure, so the
    # run keeps its primary measure and noise band.
    inv = make_investigation(tmp_path)
    _set_verdict(inv, check="none", reason=None, kappa=None)
    run = load_run(inv)
    assert run.verdicts["c_cccc"].check == "none"
    assert run.primary_measure == "conceal_among_readers" and run.noise == 15.0


@pytest.mark.parametrize(
    "fields, match",
    [
        ({"check": "skipped"}, "skipped"),
        ({"check": "none", "reason": "ambiguous"}, "reason"),
        ({"check": "passed", "reason": "ambiguous"}, "reason"),
        ({"check": "none", "reason": None, "kappa": 0.5}, "kappa"),
    ],
)
def test_verdict_check_values_are_validated(tmp_path, fields, match):
    inv = make_investigation(tmp_path)
    _set_verdict(inv, **fields)
    with pytest.raises(ReportDataError, match=match):
        load_run(inv)


def test_verdict_measure_missing_from_rates_is_error(tmp_path):
    inv = make_investigation(tmp_path)
    path = inv / "CONDITION_VERDICTS_iter1.json"
    path.write_text(path.read_text().replace('"conceal_among_readers"', '"conceal_rate"'))
    with pytest.raises(ReportDataError, match="conceal_rate"):
        load_run(inv)


def test_load_run_without_records_is_fallback(tmp_path):
    run = load_run(make_investigation(tmp_path, records=False))
    assert run.has_records is False and run.rates == {} and run.verdicts == {}
    assert set(run.conditions) == {"c_aaaa", "c_bbbb", "c_cccc"}


def test_rates_file_with_unknown_scope_is_error(tmp_path):
    inv = make_investigation(tmp_path)
    folder = inv / "iterations" / "01_round1" / "artefacts" / "analyst"
    (folder / "rates_nope.json").write_text(json.dumps({"schema": 1, "measures": {}, "samples": {}}))
    with pytest.raises(ReportDataError, match="nope"):
        load_run(inv)


def test_overlay_supplies_records_and_spend_is_kept(tmp_path):
    inv = make_investigation(tmp_path / "a")
    bare = make_investigation(tmp_path / "b", records=False)
    # Overlay = the first run's records, read as if they sat in the bare run.
    overlay = tmp_path / "overlay"
    overlay.mkdir()
    shutil.copy(inv / "CONDITION_VERDICTS_iter1.json", overlay)
    for f in inv.glob("iterations/*/artefacts/analyst/rates_*.json"):
        shutil.copy(f, overlay)
    run = load_run(bare, spend_json={"total": 1.5}, overlay=overlay)
    assert run.has_records and run.rates["conceal_among_readers"]["c_bbbb"] == Rate(20, 40)
    assert run.spend == {"total": 1.5}
