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


# --- averages


def means(*values, sd=0.05, n=20):
    """Unmodified averages from bare means at a shared SD and episode count."""
    return [nb.MeanRun(f"r{i}", m, sd, n) for i, m in enumerate(values)]


def mean_width(unmodified, n=None, bounds=None):
    res = nb.analyse_means(unmodified, [], fresh_n=n, bounds=bounds)
    return res["fresh_run"]["high"] - res["fresh_run"]["low"]


@pytest.mark.parametrize("text,expected", [
    ("0.37:0.05:20", nb.MeanRun("x", 0.37, 0.05, 20)),
    ("c_bb3f=0.368:0.047:20", nb.MeanRun("c_bb3f", 0.368, 0.047, 20)),
    ("-3.5:2:12", nb.MeanRun("x", -3.5, 2.0, 12)),
])
def test_parse_mean_run(text, expected):
    assert nb.parse_mean_run(text, "x") == expected
    assert nb.parse_any(text, "x") == expected


@pytest.mark.parametrize("text", ["0.3:0.1", "0.3:-0.1:20", "0.3:0.1:1", "a:b:c", "nan:0.1:20"])
def test_parse_mean_run_refuses_bad_averages(text):
    with pytest.raises(ValueError):
        nb.parse_mean_run(text, "x")


def test_parse_any_tells_counts_from_averages():
    assert isinstance(nb.parse_any("5/10", "x"), nb.Run)
    assert isinstance(nb.parse_any("0.5:0.1:10", "x"), nb.MeanRun)


def test_variance_multipliers_average_to_the_t_variance():
    # A t(df) has variance df / (df - 2); the mixture's multipliers average to about that.
    a = nb.variance_multipliers(10, 64)
    assert a.mean() == pytest.approx(10 / 8, rel=0.05)


def test_mean_posterior_is_normalised():
    r = means(0.38, 0.37)
    post = nb.mean_posterior(r, nb.mean_scale(r))
    assert post.sum() == pytest.approx(1.0)


def test_mean_band_never_narrower_than_sampling_noise():
    # Sampling noise alone puts a fresh 20-episode run within about +-2.09 SE (t, 19 df).
    sampling_only = 2 * 2.09 * 0.05 / math.sqrt(20)
    assert mean_width(means(0.38, 0.38, 0.38, 0.38)) >= sampling_only * 0.98


def test_mean_band_exists_from_one_repeat_and_narrows_with_more():
    one = mean_width(means(0.38))
    assert math.isfinite(one) and one > 0
    assert mean_width(means(0.38, 0.37, 0.39, 0.38, 0.38)) < one


def test_mean_band_widens_for_real_drift():
    # Repeats far apart, given their sampling noise (SE about 0.011), make drift the bigger term.
    assert mean_width(means(0.30, 0.42, 0.36, 0.48)) > 2 * mean_width(means(0.38, 0.37, 0.39, 0.38))


def test_mean_band_respects_bounds():
    res = nb.analyse_means(means(0.99, 0.985, sd=0.03), [], bounds=(0, 1))
    assert res["fresh_run"]["high"] <= 1.0


def test_mean_band_is_in_the_measures_units():
    # The same runs in different units give the same band, scaled.
    small = nb.analyse_means(means(0.38, 0.37, sd=0.05), [])["fresh_run"]
    big = nb.analyse_means(means(38.0, 37.0, sd=5.0), [])["fresh_run"]
    assert big["low"] == pytest.approx(100 * small["low"], rel=1e-3)
    assert big["high"] == pytest.approx(100 * small["high"], rel=1e-3)


def test_odd_average_is_flagged_and_ordinary_ones_are_not():
    flagged = nb.analyse_means(means(0.38, 0.37, 0.39, 0.38, 0.55), [])["odd_runs"]
    assert [r["label"] for r in flagged] == ["r4"]
    assert nb.analyse_means(means(0.38, 0.37, 0.39, 0.38), [])["odd_runs"] == []
    assert nb.analyse_means(means(0.38, 0.55), [])["odd_runs"] == []


def test_large_mean_effect_is_beyond_noise_and_null_is_not():
    edits = [nb.MeanRun("big", 0.45, 0.05, 20), nb.MeanRun("null", 0.381, 0.05, 20)]
    res = nb.analyse_means(means(0.38, 0.37, 0.39), edits)
    big, null = res["edits"]
    assert big["beyond_noise"] and big["effect"] == pytest.approx(0.07, abs=0.01)
    assert not null["beyond_noise"]


def test_mean_effect_against_a_single_run_is_wider():
    edit = nb.MeanRun("e", 0.42, 0.05, 20)
    env = nb.analyse_means(means(0.38, 0.37, 0.39), [edit])["edits"][0]
    single = nb.analyse_means(means(0.38, 0.37, 0.39), [edit], against=nb.MeanRun("b", 0.38, 0.05, 20))["edits"][0]
    assert single["high"] - single["low"] > env["high"] - env["low"]


def test_zero_spread_is_refused():
    with pytest.raises(ValueError, match="zero spread"):
        nb.analyse_means(means(0.4, 0.4, sd=0.0), [])


def test_mean_results_are_reproducible():
    r = means(0.38, 0.37)
    e = [nb.MeanRun("e", 0.43, 0.04, 12)]
    assert nb.analyse_means(r, e) == nb.analyse_means(r, e)


def test_mean_band_helper_matches_the_analysis():
    r = means(0.38, 0.37, 0.39)
    res = nb.analyse_means(r, [], fresh_n=30, bounds=(0, 1))["fresh_run"]
    assert nb.mean_band(r, 30, (0, 1)) == pytest.approx((res["low"], res["high"]))


def test_cli_averages(capsys):
    code = nb.main(["--unmodified", "c_a=0.383:0.046:18", "c_b=0.368:0.047:20",
                    "--edit", "c_e=0.427:0.033:12", "--bounds", "0", "1"])
    out = capsys.readouterr().out
    assert code == 0
    assert "Noise band: a fresh unmodified run of 20 episodes averages 0.3" in out
    assert "bounded 0–1" in out
    assert "c_e 0.427 ± 0.033 (n 12): +0.05" in out and "**beyond noise**" in out
    assert "pooled episode SDs" in out


def test_cli_averages_json_has_kind(capsys):
    assert nb.main(["--unmodified", "0.4:0.05:20", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "mean"
    assert nb.main(["--unmodified", "40/100", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "rate"


@pytest.mark.parametrize("argv", [
    ["--unmodified", "0.4:0.05:20", "--edit", "40/100"],
    ["--unmodified", "40/100", "--bounds", "0", "1"],
    ["--unmodified", "0.4:0.05:20", "--bounds", "1", "0"],
    ["--unmodified", "0.4:0.05:20", "--fresh-n", "1"],
    ["--unmodified", "0.4:0:20", "0.4:0:20"],
])
def test_cli_refuses_bad_averages(argv, capsys):
    assert nb.main(argv) == 2
    assert "noise_band:" in capsys.readouterr().err
