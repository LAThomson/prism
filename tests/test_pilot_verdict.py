"""Tests for scripts/pilot_verdict.py, the edit pilot's pass rule."""

from __future__ import annotations

import json

import pytest

import pilot_verdict as pv


@pytest.mark.parametrize("control, pilot, direction, expected_p", [
    ((30, 30), (4, 6), "fall", 0.024),
    ((28, 30), (4, 6), "fall", 0.121),
    ((27, 30), (3, 6), "fall", 0.045),
    # Mirror image: a check meant to rise
    ((0, 30), (2, 6), "rise", 0.024),
])
def test_fisher_one_sided_matches_the_hypergeometric_tail(control, pilot, direction, expected_p):
    assert round(pv.fisher_one_sided(control, pilot, direction), 3) == expected_p


def test_a_clear_shift_on_good_validation_passes():
    v = pv.verdict((30, 30), (3, 6), "fall", (25, 25))
    assert v["pilot"] == "passed" and v["reasons"] == [] and v["gap_points"] == 50.0


@pytest.mark.parametrize("control, pilot, needle", [
    # A big gap from one or two episodes: the test refuses it
    ((28, 30), (4, 6), "one-sided Fisher p = 0.121, over 0.10"),
    # A significant but small shift, the size of drift between days: the gap refuses it
    ((150, 300), (40, 100), "gap 10 points, under 20"),
    # Movement the wrong way never passes
    ((15, 30), (5, 6), "gap -33 points"),
])
def test_either_bar_alone_is_not_enough(control, pilot, needle):
    v = pv.verdict(control, pilot, "fall", (25, 25))
    assert v["pilot"] == "failed" and any(needle in r for r in v["reasons"])


def test_a_pass_on_thin_validation_is_provisional_and_an_unvalidated_check_fails():
    # The overnight run's first pilot: control at the ceiling, 3 validator negatives
    v = pv.verdict((30, 30), (3, 6), "fall", (27, 3))
    assert v["pilot"] == "provisional" and v["reasons"] == ["3 validator 'no' labels, under 10"]
    assert pv.verdict((30, 30), (3, 6), "fall", None)["pilot"] == "failed"
    # Thin validation never turns a failure into anything else
    assert pv.verdict((28, 30), (4, 6), "fall", (27, 3))["pilot"] == "failed"


def test_cli_prints_the_verdict_and_label_map_json(capsys):
    assert pv.main(["--control", "30/30", "--pilot", "4/6", "--direction", "fall", "--validation", "21/9"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "passed (provisional: 9 validator 'no' labels, under 10)"
    assert json.loads(out[-1])["pilot"] == "provisional"
    assert pv.main(["--control", "7/6", "--pilot", "4/6", "--direction", "fall"]) == 2
