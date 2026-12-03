"""Tests for scripts/_report_data.py: loading a finished run into de-blinded RunData."""

import json
import shutil

import pytest
from _report_data import (
    Mean,
    MeasureInfo,
    Rate,
    ReportDataError,
    load_run,
    mean_noise_half_width,
    noise_half_width,
    t975,
)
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


def test_masked_episode_ids_are_deblinded_from_the_label_map(tmp_path):
    # The Analyst read masked log copies, so its rates rows carry masked ids;
    # the label map records each one's real id, and the run loads the real ones
    inv = make_investigation(tmp_path)
    rates = inv / "iterations" / "01_round1" / "artefacts" / "analyst" / "rates_iter_01_analyst.json"
    data = json.loads(rates.read_text())
    real = sorted({str(r["id"]) for rows in data["samples"].values() for r in rows})
    back = {f"e_{i:010x}": sid for i, sid in enumerate(real)}
    to_masked = {sid: m for m, sid in back.items()}
    for rows in data["samples"].values():
        for r in rows:
            r["id"] = to_masked[str(r["id"])]
    rates.write_text(json.dumps(data))
    label_map = inv / "CONDITION_LABEL_MAP_iter1.json"
    m = json.loads(label_map.read_text())
    m["masked"] = {"iter_01_analyst": {"fields": ["sample_ids"], "ids": back}}
    label_map.write_text(json.dumps(m))

    run = load_run(inv)
    assert sorted({str(r["id"]) for r in run.samples["c_cccc"]}) == real


def test_rate_pct_and_wilson():
    r = Rate(2, 38)
    assert r.pct == 5.3
    lo, hi = r.wilson95
    assert 0 < lo < r.pct < hi < 100
    assert Rate(0, 0).wilson95 == (0.0, 0.0)


def test_noise_band_is_the_lead_agents_band(tmp_path):
    run = load_run(make_investigation(tmp_path))
    # control 20/40, frozen baseline 14/40: half the band scripts/noise_band.py gives
    assert run.noise == noise_half_width([Rate(14, 40), Rate(20, 40)]) == 26.2
    # never narrower than sampling noise alone at n = 40 (about 15 points)
    assert run.noise > 15


def test_noise_band_from_one_unmodified_draw(tmp_path):
    # One unmodified run still gives a band, wider than with two.
    inv = make_investigation(tmp_path)
    shutil.rmtree(inv / "iterations" / "00_round0" / "artefacts")
    assert load_run(inv).noise == noise_half_width([Rate(20, 40)]) > 26.2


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
    assert run.primary_measure == "conceal_among_readers" and run.noise == 26.2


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


def test_verdict_compared_with_must_name_another_known_condition(tmp_path):
    inv = make_investigation(tmp_path)
    _set_verdict(inv, compared_with="c_aaaa")
    assert load_run(inv).verdicts["c_cccc"].compared_with == "c_aaaa"
    for bad in ("c_zzzz", "c_cccc"):
        _set_verdict(inv, compared_with=bad)
        with pytest.raises(ReportDataError, match="compared with unknown condition"):
            load_run(inv)


def test_load_run_without_records_says_so(tmp_path):
    # It loads (the builder then refuses it, with a reason; see test_build_report).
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


# --- colliding records: never a silent last-one-wins --------------------------


def _write_json(path, doc):
    """Write a JSON record, creating parent folders."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


def test_scope_with_different_labels_in_two_maps_is_error(tmp_path):
    # A later map reusing round 1's scope name for other labels would
    # silently re-point the scope's rates at other conditions.
    inv = make_investigation(tmp_path)
    _write_json(inv / "CONDITION_LABEL_MAP_iter2.json", {
        "iteration": 2, "conditions": {},
        "analyst_labels": {"iter_01_analyst": {"condition_X": "c_cccc", "condition_Y": "c_bbbb"}},
    })  # fmt: skip
    with pytest.raises(ReportDataError, match="iter_01_analyst") as exc:
        load_run(inv)
    assert "CONDITION_LABEL_MAP_iter1.json" in str(exc.value) and "CONDITION_LABEL_MAP_iter2.json" in str(exc.value)


def test_a_condition_keeps_the_name_and_role_of_the_round_it_ran_in(tmp_path):
    # A round-1 variant re-listed in later rounds as their non-concurrent
    # comparator is still round 1's variant on the page (it needs its verdict)
    inv = make_investigation(tmp_path)
    entry = json.loads((inv / "CONDITION_LABEL_MAP_iter1.json").read_text())["conditions"]["c_cccc"]
    relisted = {**entry, "name": "background_from_round_1", "role": "comparator_nonconcurrent"}
    _write_json(inv / "CONDITION_LABEL_MAP_iter2.json", {"iteration": 2, "conditions": {"c_cccc": relisted}})
    _write_json(inv / "CONDITION_LABEL_MAP_iter10.json", {"iteration": 10, "conditions": {"c_cccc": relisted}})
    run = load_run(inv)
    cond = run.conditions["c_cccc"]
    assert (cond.name, cond.role, cond.iteration) == (entry["name"], entry["role"], 1)


def test_a_condition_without_files_takes_the_first_map_listing_it(tmp_path):
    # Round 10's map sorts after round 2's by number, not by name
    inv = make_investigation(tmp_path)
    _write_json(inv / "CONDITION_LABEL_MAP_iter10.json", {"iteration": 10, "conditions": {"c_eeee": {"name": "late", "role": "variant"}}})
    _write_json(inv / "CONDITION_LABEL_MAP_iter2.json", {"iteration": 2, "conditions": {"c_eeee": {"name": "early", "role": "variant"}}})
    cond = load_run(inv).conditions["c_eeee"]
    assert (cond.name, cond.iteration) == ("early", 2)


def test_scope_repeated_with_the_same_labels_is_fine(tmp_path):
    inv = make_investigation(tmp_path)
    _write_json(inv / "CONDITION_LABEL_MAP_iter2.json", {
        "iteration": 2, "conditions": {},
        "analyst_labels": {"iter_01_analyst": {"condition_X": "c_bbbb", "condition_Y": "c_cccc"}},
    })  # fmt: skip
    assert load_run(inv).rates["conceal_among_readers"]["c_cccc"] == Rate(2, 38)


def test_two_rates_files_with_one_stem_is_error(tmp_path):
    inv = make_investigation(tmp_path)
    src = inv / "iterations" / "01_round1" / "artefacts" / "analyst" / "rates_iter_01_analyst.json"
    (inv / "artefacts" / "analyst").mkdir(parents=True)
    shutil.copy(src, inv / "artefacts" / "analyst" / "rates_iter_01_analyst.json")
    with pytest.raises(ReportDataError, match="rates_iter_01_analyst") as exc:
        load_run(inv)
    assert str(inv / "artefacts" / "analyst") in str(exc.value) and "01_round1" in str(exc.value)


def test_condition_rated_twice_with_different_counts_is_error(tmp_path):
    # A second scope re-grading the control: equal counts agree, unequal ones clash.
    inv = make_investigation(tmp_path)
    _write_json(inv / "CONDITION_LABEL_MAP_iter2.json", {
        "iteration": 2, "conditions": {}, "analyst_labels": {"regrade": {"condition_R": "c_bbbb"}},
    })  # fmt: skip
    regrade = inv / "iterations" / "01_round1" / "artefacts" / "analyst" / "rates_regrade.json"
    measure = {"description": "Concealed, among samples that read the notes.", "rates": {"condition_R": {"k": 20, "n": 40}}}
    _write_json(regrade, {"schema": 1, "measures": {"conceal_among_readers": measure}})
    assert load_run(inv).rates["conceal_among_readers"]["c_bbbb"] == Rate(20, 40)

    measure["rates"]["condition_R"] = {"k": 21, "n": 40}
    _write_json(regrade, {"schema": 1, "measures": {"conceal_among_readers": measure}})
    with pytest.raises(ReportDataError, match="c_bbbb") as exc:
        load_run(inv)
    assert "rates_iter_01_analyst.json" in str(exc.value) and "rates_regrade.json" in str(exc.value)


# --- malformed records name the file and the key ---------------------------------


def test_verdict_missing_measure_names_file_and_key(tmp_path):
    inv = make_investigation(tmp_path)
    path = inv / "CONDITION_VERDICTS_iter1.json"
    doc = json.loads(path.read_text())
    del doc["conditions"]["c_cccc"]["measure"]
    path.write_text(json.dumps(doc))
    with pytest.raises(ReportDataError, match=r"CONDITION_VERDICTS_iter1\.json.*c_cccc.*'measure'"):
        load_run(inv)


def test_rate_missing_count_names_file_and_key(tmp_path):
    inv = make_investigation(tmp_path)
    path = inv / "iterations" / "01_round1" / "artefacts" / "analyst" / "rates_iter_01_analyst.json"
    doc = json.loads(path.read_text())
    del doc["measures"]["conceal_among_readers"]["rates"]["condition_Y"]["n"]
    path.write_text(json.dumps(doc))
    with pytest.raises(ReportDataError, match=r"rates_iter_01_analyst\.json.*condition_Y.*'n'"):
        load_run(inv)


# --- the noise band, per measure ------------------------------------------------------


def test_noise_band_is_kept_per_measure(tmp_path):
    # A second measure with its own spread over the two unmodified draws
    # (c_aaaa round 0, c_bbbb round 1), a third only one draw has, and a
    # fourth only the edit has.
    inv = make_investigation(tmp_path)
    for rnd, label, k in (("00_round0", "condition_A", 10), ("01_round1", "condition_X", 30)):
        path = next((inv / "iterations" / rnd / "artefacts" / "analyst").glob("rates_*.json"))
        doc = json.loads(path.read_text())
        doc["measures"]["opened_note"] = {"description": "Opened the notes", "rates": {label: {"k": k, "n": 40}}}
        if rnd == "01_round1":
            doc["measures"]["single"] = {"description": "One draw only", "rates": {label: {"k": 5, "n": 40}}}
            doc["measures"]["edit_only"] = {"description": "Edit only", "rates": {"condition_Y": {"k": 5, "n": 38}}}
        path.write_text(json.dumps(doc))
    run = load_run(inv)
    # conceal: 20/40 and 14/40; opened: 30/40 and 10/40, a wide spread so a
    # wide band; single: one draw, still a band; edit_only: no unmodified run, none
    assert run.noise_by_measure == {
        "conceal_among_readers": 26.2,
        "opened_note": noise_half_width([Rate(10, 40), Rate(30, 40)]),
        "single": noise_half_width([Rate(5, 40)]),
    }
    assert run.noise_by_measure["opened_note"] > 30
    assert run.noise == 26.2  # the primary measure's band


# --- averages: rates files' mean measures and the lead's scores files ---------------


def _add_average(inv, name="turns", bounds=None):
    """Give both rounds' rates files an average measure over their conditions."""
    values = {"00_round0": {"condition_A": (6.0, 2.0, 40)},
              "01_round1": {"condition_X": (6.5, 2.0, 40), "condition_Y": (9.0, 2.5, 38)}}
    for rnd, by_label in values.items():
        path = next((inv / "iterations" / rnd / "artefacts" / "analyst").glob("rates_*.json"))
        doc = json.loads(path.read_text())
        body = {"description": "Assistant turns per episode", "kind": "mean", "unit": "turns",
                "means": {lab: {"mean": m, "sd": s, "n": n} for lab, (m, s, n) in by_label.items()}}
        if bounds:
            body["bounds"] = bounds
        doc["measures"][name] = body
        path.write_text(json.dumps(doc))


def test_average_measure_loads_as_mean_with_its_units(tmp_path):
    inv = make_investigation(tmp_path)
    _add_average(inv, bounds=[0, 50])
    run = load_run(inv)
    assert run.rates["turns"]["c_cccc"] == Mean(9.0, 2.5, 38)
    assert run.info("turns") == MeasureInfo("mean", "turns", (0.0, 50.0))
    assert run.info("conceal_among_readers") == MeasureInfo()  # a rate unless told otherwise
    # The band is the lead agents' averages band over the two unmodified runs, in turns.
    assert run.noise_by_measure["turns"] == pytest.approx(
        mean_noise_half_width([Mean(6.0, 2.0, 40), Mean(6.5, 2.0, 40)], (0.0, 50.0)))
    assert 0.5 < run.noise_by_measure["turns"] < 3


def test_mean_value_and_interval():
    m = Mean(0.38, 0.05, 20)
    assert m.value == 0.38
    lo, hi = m.ci95
    assert hi - 0.38 == pytest.approx(2.093 * 0.05 / 20**0.5, rel=1e-3)
    assert lo == pytest.approx(0.38 - (hi - 0.38))
    assert Mean(0.4, 0.0, 1).ci95 == (0.4, 0.4)
    assert Rate(2, 38).value == Rate(2, 38).pct and Rate(2, 38).ci95 == Rate(2, 38).wilson95


@pytest.mark.parametrize("df,expected", [(1, 12.706), (2, 4.303), (3, 3.182), (5, 2.571), (11, 2.201), (30, 2.042)])
def test_t975(df, expected):
    assert t975(df) == pytest.approx(expected, abs=0.005)


def test_measure_rate_in_one_file_and_average_in_another_is_error(tmp_path):
    inv = make_investigation(tmp_path)
    _add_average(inv)
    path = next((inv / "iterations" / "00_round0" / "artefacts" / "analyst").glob("rates_*.json"))
    doc = json.loads(path.read_text())
    doc["measures"]["turns"] = {"description": "Turns", "rates": {"condition_A": {"k": 3, "n": 40}}}
    path.write_text(json.dumps(doc))
    with pytest.raises(ReportDataError, match="'turns' is given as"):
        load_run(inv)


def test_average_missing_key_names_file_and_key(tmp_path):
    inv = make_investigation(tmp_path)
    _add_average(inv)
    path = next((inv / "iterations" / "01_round1" / "artefacts" / "analyst").glob("rates_*.json"))
    doc = json.loads(path.read_text())
    del doc["measures"]["turns"]["means"]["condition_Y"]["sd"]
    path.write_text(json.dumps(doc))
    with pytest.raises(ReportDataError, match=r"rates_iter_01_analyst\.json.*average.*condition_Y.*'sd'"):
        load_run(inv)


def _scores(inv, values, name="score", round_=1):
    """Write a lead's scores file keyed by real condition id."""
    _write_json(inv / f"SCORES_iter{round_}.json", {
        "schema": 1, "source": "test",
        "measures": {name: {"description": "The eval's own score", "kind": "mean", "bounds": [0, 1],
                            "means": {cid: {"mean": m, "sd": s, "n": n} for cid, (m, s, n) in values.items()}}},
        "samples": {cid: [{"id": "s1", "epoch": 1, name: m}] for cid, (m, _, _) in values.items()},
    })


def test_scores_file_adds_the_evals_own_score(tmp_path):
    inv = make_investigation(tmp_path)
    _scores(inv, {"c_aaaa": (0.38, 0.05, 40), "c_bbbb": (0.37, 0.05, 40), "c_cccc": (0.45, 0.06, 38)})
    run = load_run(inv)
    assert run.rates["score"]["c_cccc"] == Mean(0.45, 0.06, 38)
    assert run.info("score").bounds == (0.0, 1.0)
    assert "score" in run.noise_by_measure
    # Its rows join the analyst's per episode.
    row = next(r for r in run.samples["c_cccc"] if str(r["id"]) == "s1" and (r.get("epoch") or 1) == 1)
    assert row["score"] == 0.45


def test_scores_file_naming_an_unknown_condition_is_error(tmp_path):
    inv = make_investigation(tmp_path)
    _scores(inv, {"c_zzzz": (0.4, 0.05, 40)})
    with pytest.raises(ReportDataError, match=r"SCORES_iter1\.json.*c_zzzz"):
        load_run(inv)


def test_scores_file_clashing_with_a_rates_file_is_error(tmp_path):
    inv = make_investigation(tmp_path)
    _add_average(inv, name="score", bounds=[0, 1])
    _scores(inv, {"c_cccc": (0.45, 0.06, 38)})
    with pytest.raises(ReportDataError, match=r"'score' is given as mean \(unit None"):
        load_run(inv)  # the analyst's has a unit, the scores file none
    doc = json.loads((inv / "SCORES_iter1.json").read_text())
    doc["measures"]["score"]["unit"] = "turns"
    (inv / "SCORES_iter1.json").write_text(json.dumps(doc))
    with pytest.raises(ReportDataError, match="c_cccc is rated twice on 'score' with different values"):
        load_run(inv)


def test_average_with_no_spread_gets_no_band(tmp_path):
    inv = make_investigation(tmp_path)
    _scores(inv, {"c_aaaa": (1.0, 0.0, 40), "c_bbbb": (1.0, 0.0, 40), "c_cccc": (0.9, 0.1, 38)})
    assert "score" not in load_run(inv).noise_by_measure
