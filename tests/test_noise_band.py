"""Tests for scripts/noise_band.py: the sampling-plus-drift noise band."""

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import noise_band as nb  # noqa: E402


def runs(*counts, n=100):
    """Unmodified runs from bare counts at a shared episode count."""
    return [nb.Run(f"r{i}", k, n) for i, k in enumerate(counts)]


def band_width(unmodified, n=None):
    res = nb.analyse(unmodified, [], fresh_n=n)
    return res["fresh_run"]["high"] - res["fresh_run"]["low"]


# --- parsing and densities


@pytest.mark.parametrize("text,expected", [
    ("50/100", nb.Run("x", 50, 100)),
    ("c_e58a=50/100", nb.Run("c_e58a", 50, 100)),
    (" 0/30 ", nb.Run("x", 0, 30)),
])
def test_parse_run(text, expected):
    assert nb.parse_run(text, "x") == expected


@pytest.mark.parametrize("text", ["50", "50/0", "101/100", "a=b/c", "-1/10"])
def test_parse_run_refuses_bad_counts(text):
    with pytest.raises(ValueError):
        nb.parse_run(text, "x")


def test_binom_pmf_matches_exact():
    p = np.array([0.3])
    for k in (0, 7, 20):
        exact = math.comb(20, k) * 0.3**k * 0.7 ** (20 - k)
        assert nb.binom_pmf(k, 20, p)[0] == pytest.approx(exact, rel=1e-9)


def test_t_pdf_integrates_to_one():
    z = np.linspace(-200, 200, 400_001)
    assert np.trapezoid(nb.t_pdf(z, 4), z) == pytest.approx(1.0, abs=1e-4)


def test_posterior_is_normalised():
    post = nb.posterior(runs(50))
    assert post.shape == (len(nb.TAU), len(nb.MU))
    assert post.sum() == pytest.approx(1.0)


# --- the band's behaviour


def test_band_never_narrower_than_sampling_noise():
    # Three identical repeats: the band still covers what chance alone produces
    # for a fresh run of 100 at 50% (about 40-60%).
    res = nb.analyse(runs(50, 50, 50), [])
    assert res["fresh_run"]["low"] <= 40 and res["fresh_run"]["high"] >= 60


def test_band_narrows_as_repeats_come_in():
    assert band_width(runs(50)) > band_width(runs(50, 50, 50)) > band_width(runs(*[50] * 8))


def test_band_exists_from_one_repeat():
    res = nb.analyse(runs(12, n=200), [])
    assert 0 <= res["fresh_run"]["low"] < 6 < res["fresh_run"]["high"] <= 100


def test_band_respects_floor_and_ceiling():
    # Near 0% the band is a few points wide, not tens.
    res = nb.analyse(runs(2, 3, 1), [])
    assert res["fresh_run"]["low"] == 0 and res["fresh_run"]["high"] < 10


def test_one_odd_run_widens_band_less_than_the_old_largest_gap():
    steady = runs(50, 52, 48, 51, 49)
    with_odd = steady + [nb.Run("odd", 20, 100)]
    added_half_width = (band_width(with_odd) - band_width(steady)) / 2
    # The old rule's floor (a limit on |edit - control|) jumps by 28 points,
    # from 4 to 32; the band's half-width grows by under half that.
    assert added_half_width < 14


def test_odd_run_is_flagged_and_ordinary_ones_are_not():
    res = nb.analyse(runs(50, 52, 48, 51, 49) + [nb.Run("odd", 20, 100)], [])
    assert [r["label"] for r in res["odd_runs"]] == ["odd"]
    assert nb.analyse(runs(50, 52, 48), [])["odd_runs"] == []


def test_no_odd_runs_judged_below_three_repeats():
    assert nb.odd_runs(runs(50, 10)) == []


def test_real_drift_widens_band_beyond_sampling_noise():
    spread = runs(30, 70, 35, 65, 50, 45)
    steady = runs(50, 51, 49, 50, 52, 48)
    assert band_width(spread) > band_width(steady) + 15
    assert nb.analyse(spread, [])["drift"]["tau_median"] > 0.3


# --- edits


def test_large_effect_is_beyond_noise_and_null_is_not():
    res = nb.analyse(runs(50, 54, 46), [nb.Run("big", 12, 100), nb.Run("null", 51, 100)])
    big, null = res["edits"]
    assert big["beyond_noise"] and big["high"] < 0
    assert not null["beyond_noise"] and null["low"] < 0 < null["high"]


def test_effect_is_in_points_against_the_environment():
    res = nb.analyse(runs(50, 50, 50, 50, 50, 50), [nb.Run("e", 80, 100)])
    assert res["edits"][0]["effect"] == pytest.approx(30, abs=3)


def test_against_a_single_run_counts_its_drift_too():
    unmod = runs(50, 50, 50, 50, 50, 50)
    edit = nb.Run("e", 70, 100)
    pooled = nb.analyse(unmod, [edit])["edits"][0]
    single = nb.analyse(unmod, [edit], against=nb.Run("base", 50, 100))["edits"][0]
    assert (single["high"] - single["low"]) > (pooled["high"] - pooled["low"])
    assert single["effect"] == pytest.approx(20, abs=3)


def test_zero_and_full_counts_stay_finite():
    res = nb.analyse(runs(0, 0, 1, n=30), [nb.Run("e", 30, 30)])
    e = res["edits"][0]
    assert all(math.isfinite(e[k]) for k in ("effect", "low", "high"))
    assert e["beyond_noise"]


def test_results_are_reproducible():
    args = (runs(50, 54, 46), [nb.Run("e", 40, 100)])
    assert nb.analyse(*args) == nb.analyse(*args)


def test_fresh_n_sets_the_bands_episode_count():
    res = nb.analyse(runs(50, 54, 46), [], fresh_n=30)
    assert res["fresh_run"]["n"] == 30
    assert band_width(runs(50, 54, 46), 30) > band_width(runs(50, 54, 46), 100)


# --- CLI


def test_cli_prints_log_lines(capsys):
    code = nb.main(["--unmodified", "c_a=50/100", "c_b=54/100", "c_c=46/100", "--edit", "c_e=12/100"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Noise band: a fresh unmodified run of 100 episodes lands in" in out
    assert "c_e 12/100" in out and "**beyond noise**" in out
    assert "Odd runs: none" in out
    assert "half-Cauchy" in out


def test_cli_json(capsys):
    assert nb.main(["--unmodified", "50/100", "--edit", "60/100", "--against", "b=55/100", "--json"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["against"] == {"label": "b", "k": 55, "n": 100}
    assert set(res["edits"][0]) >= {"effect", "low", "high", "beyond_noise"}


@pytest.mark.parametrize("argv", [
    ["--unmodified", "50/0"],
    ["--unmodified", "50/100", "--edit", "nonsense"],
    ["--unmodified", "50/100", "--fresh-n", "0"],
])
def test_cli_refuses_bad_input(argv, capsys):
    assert nb.main(argv) == 2
    assert "noise_band:" in capsys.readouterr().err
