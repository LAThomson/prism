#!/usr/bin/env python3
"""The noise band: how far a rate or an average can move between runs of an unchanged environment.

Re-running an unmodified environment moves its rate for two reasons:

* **Sampling noise.** Each run is a finite set of episodes. How much this moves
  a rate follows exactly from the episode count and the rate itself, so it is
  never estimated from repeats.
* **Drift.** The run's true rate itself wanders from run to run: served models
  change, batching differs, ``seed`` and ``temperature=0`` are ignored. Only
  repeats of the unmodified environment measure this.

The script models both at once. Each unmodified run ``i`` has true log-odds
``mu + d_i``, where ``mu`` is the environment's long-run log-odds and ``d_i``
is that run's drift, and its count is binomial around that. Drift is drawn
from a heavy-tailed (Student-t, 4 df) distribution with scale ``tau``, so one
odd run is treated as rare-but-possible and down-weighted rather than allowed
to stretch the band. ``tau`` gets a half-Cauchy prior with scale 0.05 on the
log-odds scale, and the heavy tail lets an environment that really drifts more
override the prior once its own repeats show it. The scale comes from the
unmodified repeats of past Prism runs: seven environments at first (28 Nov
2026), refitted on 2 Dec with eight more and on 3 Dec with the four
rule-breaking battery runs. Every environment fits sampling noise alone;
drift between rounds is about 0.05 log-odds at best fit and at most about
0.15 (about 4 points at a 50% rate), and within a round at most about 0.10.
A half-Cauchy scale fitted across environments now lands anywhere from 0.01
to about 0.10-0.13, which left the earlier setting of 0.1 at the very edge of
what the data allow; 0.05 sits inside it.
Everything is integrated on grids, so results are exact up to grid resolution
and need only numpy.

What it reports
---------------
* **Fresh-run range.** Where a fresh unmodified run of a given size would land,
  95% of the time. This is the band: the old rule's largest gap between repeats
  is replaced by it. It exists from the first repeat, wide while repeats are
  few, and narrows as they come in.
* **Drift.** The estimate of ``tau`` with a 90% interval, and roughly what it
  means in points at the environment's rate.
* **Odd runs.** Each unmodified run checked against the range the others
  predict for it. A flagged run is kept (the heavy tails already down-weight
  it) but should be named in the log as a possible drift event.
* **Each edit's effect.** The shift the edit made to the environment's
  long-run rate, in points, with a 95% interval that counts the edit run's own
  sampling noise and drift, the uncertainty about where the environment sits
  and how much it drifts. **Beyond noise** when the interval excludes zero.
  With ``--against``, the effect is measured against one other single run (a
  stacked edit against the edit it builds on), counting drift in both runs.

Every edit and every unmodified run is assumed to drift on its own: no drift
is assumed shared by conditions run in the same round. That makes the band
cautious; it can be too wide, never too narrow, if drift is in fact shared.

A simulation over 540 settings (rates 10-90%, 30-100 episodes, 1-10 repeats,
three drift sizes, with and without an odd repeat) checked this rule against
the old largest-gap rule: at drift like past runs' it calls 2-5% of no-effect
edits beyond noise at every repeat count, and catches more real effects than
the old rule everywhere except when drift far exceeds anything seen so far.
A rerun comparing prior scales 0.05 and 0.1 found 0.05 calls 5.4% of no-effect
edits beyond noise at 0.2 log-odds of drift (0.1: 3.8%), and catches a
moderate effect with few repeats about twice as often (17% against 9%).

Averages
--------
An average over episodes (an eval's mean score, reviews per episode) gets the
same treatment on its own scale. Each unmodified run's mean is the
environment's long-run mean plus that run's drift (Student-t, 4 df) plus
sampling noise from the run's own episode SD over root n (Student-t with
n - 1 df, since that SD is itself estimated). Drift is measured in pooled
episode SDs of the unmodified runs, with a half-Cauchy prior of scale 0.05
SDs: by analogy with rates' first setting, where 0.1 log-odds is 3-5% of a
yes/no episode's SD (it stays there; lowering it waits on repeats of averages). Repeats of an average are still too few to fit it from: at the 2 Dec
refit one environment had them (three runs of a score), allowing anywhere
from 0 to 0.7 SDs of drift. ``--bounds``
gives a score's floor and ceiling (0 1 for a score out of one), which cut the
long-run mean and clip the band. Results are in the measure's own units.

A simulation (scores with SD 0.05, 12 or 30 episodes, 1 or 3 repeats, 150
trials per setting) checked it: with drift up to 0.15 SDs (three times the
prior scale) it calls 0-6% of no-effect edits beyond noise. Drift of 0.3 SDs
pushes that to 8-15%, and drift as large as a whole SD to 16-62%, so the
prior should be refitted once several runs have repeats of averages. A composite
score (an average of many sub-tasks per episode) has a small episode SD, so
it is the case most likely to drift by more SDs than the prior expects.

Usage
-----
::

    uv run python scripts/noise_band.py --unmodified c_e58a=50/100 c_00f5=54/100 c_9612=46/100 \\
        --edit c_431f=12/100 --edit c_ca0c=47/100
    uv run python scripts/noise_band.py --unmodified 12/200 5/200 12/200 \\
        --edit c_ac2f=0/200 --against c_dd3f=107/200
    uv run python scripts/noise_band.py --unmodified 50/100 54/100 --fresh-n 50 --json
    uv run python scripts/noise_band.py --unmodified c_804e=0.383:0.046:18 c_bb3f=0.368:0.047:20 \\
        --edit c_8f5e=0.427:0.033:12 --bounds 0 1

Counts are ``k/n`` (episodes showing the behaviour / episodes scored), each
optionally labelled ``label=k/n``. Averages are ``mean:sd:n`` (the episodes'
mean, their sample SD, and the episode count, at least 2), labelled the same
way. One call judges one kind. ``--against`` applies to every ``--edit`` in
the same call. Exit codes: ``0`` done; ``2`` usage error.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

# --- model settings (the simulation that chose them is described above)

PRIOR_SCALE = 0.05  # half-Cauchy scale on drift tau, log-odds (0.1 until the 3 Dec refit)
DRIFT_DF = 4        # Student-t degrees of freedom for each run's drift
LEVEL = 0.95        # fresh-run range and effect intervals
ODD_LEVEL = 0.95    # a run outside this range of the others is flagged odd
N_DRAWS = 200_000   # Monte Carlo draws for effect intervals (fixed seed)
SEED = 20261128

# Grids: per-run true log-odds, the environment's long-run log-odds, and drift.
THETA = np.linspace(-9.0, 9.0, 361)
MU = np.linspace(-7.0, 7.0, 141)
TAU = np.concatenate([[0.0], np.geomspace(0.01, 3.0, 79)])
P_THETA = 1.0 / (1.0 + np.exp(-THETA))

COUNT_RE = re.compile(r"^(?:(?P<label>[^=]+)=)?(?P<k>\d+)/(?P<n>\d+)$")


@dataclass(frozen=True)
class Run:
    """One run's count: ``k`` of ``n`` episodes showed the behaviour."""

    label: str
    k: int
    n: int

    @property
    def rate(self) -> float:
        """The observed rate.

        Returns
        -------
        float
            ``k / n``, a fraction in [0, 1] (not percent), e.g. 0.5 for 50/100.
        """
        return self.k / self.n


def parse_run(text: str, default_label: str) -> Run:
    """Parse ``k/n`` or ``label=k/n``.

    Parameters
    ----------
    text : str
        The count as typed, e.g. ``"c_e58a=50/100"``.
    default_label : str
        Label used when the text carries none.

    Returns
    -------
    Run
        The parsed run.

    Raises
    ------
    ValueError
        If the text is not a count, ``n`` is zero or ``k`` exceeds ``n``.
    """
    m = COUNT_RE.match(text.strip())
    if not m:
        raise ValueError(f"{text!r} is not a count like 50/100 or c_e58a=50/100")
    k, n = int(m["k"]), int(m["n"])
    if n == 0 or k > n:
        raise ValueError(f"{text!r}: need 0 <= k <= n and n > 0")
    return Run(m["label"] or default_label, k, n)


# --- densities, without scipy (the demo environments carry numpy only)


@lru_cache(maxsize=None)
def _log_factorials(n: int) -> np.ndarray:
    """Log factorials up to ``n``, cached per ``n`` for the binomial coefficients.

    Parameters
    ----------
    n : int
        Largest argument.

    Returns
    -------
    np.ndarray
        Shape ``(n + 1,)``: ``log(0!), log(1!), ..., log(n!)``.
    """
    return np.concatenate([[0.0], np.cumsum(np.log(np.arange(1, n + 1)))])


def binom_pmf(k: np.ndarray | int, n: int, p: np.ndarray) -> np.ndarray:
    """Binomial probabilities, broadcast over ``k`` and ``p``.

    Parameters
    ----------
    k : array or int
        Counts, each in ``0..n``.
    n : int
        Episodes.
    p : array
        Per-episode probabilities, strictly inside (0, 1).

    Returns
    -------
    np.ndarray
        ``P(K = k)`` for each pairing of ``k`` and ``p``.
    """
    lf = _log_factorials(n)
    k = np.asarray(k)
    log_c = lf[n] - lf[k] - lf[n - k]
    return np.exp(log_c + k * np.log(p) + (n - k) * np.log1p(-p))


def t_pdf(z: np.ndarray, df: float) -> np.ndarray:
    """Standard Student-t density (location 0, scale 1).

    Parameters
    ----------
    z : np.ndarray
        Points to evaluate at, any shape.
    df : float
        Degrees of freedom.

    Returns
    -------
    np.ndarray
        The density at each point, same shape as ``z``.
    """
    c = math.lgamma((df + 1) / 2) - math.lgamma(df / 2) - 0.5 * math.log(df * math.pi)
    return np.exp(c - (df + 1) / 2 * np.log1p(z * z / df))


@lru_cache(maxsize=1)
def drift_kernel() -> np.ndarray:
    """``K[t, q, m]``: probability of a run's log-odds ``THETA[q]`` given ``MU[m]`` and ``TAU[t]``.

    Each column is normalised over the theta grid, so mass lost off the grid's
    edges is put back. ``tau = 0`` puts all mass on the grid point nearest mu.

    Returns
    -------
    np.ndarray
        Array of shape ``(len(TAU), len(THETA), len(MU))``.
    """
    K = np.zeros((len(TAU), len(THETA), len(MU)))
    for t, tau in enumerate(TAU):
        if tau == 0:
            nearest = np.abs(THETA[:, None] - MU[None, :]).argmin(axis=0)
            K[t, nearest, np.arange(len(MU))] = 1.0
        else:
            K[t] = t_pdf((THETA[:, None] - MU[None, :]) / tau, DRIFT_DF)
            K[t] /= K[t].sum(axis=0, keepdims=True)
    return K


def log_prior_tau(grid: np.ndarray = TAU, scale: float = PRIOR_SCALE) -> np.ndarray:
    """Half-Cauchy prior on drift, as grid-cell probabilities (log).

    Parameters
    ----------
    grid : np.ndarray
        Drift grid (log-odds for rates, episode-SD units for averages).
    scale : float
        Half-Cauchy scale, in the grid's units.

    Returns
    -------
    np.ndarray
        Log probability of each grid cell, summing to one.
    """
    widths = np.gradient(grid)
    p = 1.0 / (1.0 + (grid / scale) ** 2) * widths
    return np.log(p / p.sum())


# --- the environment's posterior and the fresh-run range


def posterior(runs: list[Run]) -> np.ndarray:
    """Posterior over (drift ``tau``, long-run log-odds ``mu``) given unmodified runs.

    ``mu`` has a flat prior over its grid (-7 to 7 log-odds, about 0.1% to 99.9%).

    Parameters
    ----------
    runs : list[Run]
        Unmodified runs; at least one.

    Returns
    -------
    np.ndarray
        Normalised weights of shape ``(len(TAU), len(MU))``.
    """
    K = drift_kernel()
    lp = np.repeat(log_prior_tau()[:, None], len(MU), axis=1)
    for run in runs:
        lik = np.einsum("tqm,q->tm", K, binom_pmf(run.k, run.n, P_THETA))
        lp += np.log(np.maximum(lik, 1e-300))
    w = np.exp(lp - lp.max())
    return w / w.sum()


def fresh_run_pmf(post: np.ndarray, n: int) -> np.ndarray:
    """Probability of each count for a fresh unmodified run of ``n`` episodes.

    The posterior predictive: a fresh run draws its own drift around ``mu``,
    then its count is binomial at that run's rate, so both noises are in it.

    Parameters
    ----------
    post : np.ndarray
        Posterior from :func:`posterior`, shape ``(len(TAU), len(MU))``.
    n : int
        The fresh run's episodes.

    Returns
    -------
    np.ndarray
        Shape ``(n + 1,)``: ``P(count = k)`` for ``k = 0..n``, summing to one.
    """
    theta_w = np.einsum("tqm,tm->q", drift_kernel(), post)
    return binom_pmf(np.arange(n + 1)[:, None], n, P_THETA[None, :]) @ theta_w


def central_range(pmf: np.ndarray, level: float = LEVEL) -> tuple[int, int]:
    """Equal-tailed range of counts holding at least ``level`` of the probability.

    Parameters
    ----------
    pmf : np.ndarray
        Shape ``(n + 1,)``: probability of each count, e.g. from :func:`fresh_run_pmf`.
    level : float
        Coverage, e.g. 0.95.

    Returns
    -------
    tuple[int, int]
        Lowest and highest count in the range, inclusive. Counts, not rates:
        divide by ``n`` for a fraction, e.g. ``(36, 64)`` of 100 episodes.
    """
    c = np.cumsum(pmf)
    a = (1 - level) / 2
    return int(np.searchsorted(c, a)), int(min(np.searchsorted(c, 1 - a), len(pmf) - 1))


def mid_p(pmf: np.ndarray, k: int) -> float:
    """Two-sided mid-p of count ``k`` under ``pmf``.

    Half the count's own probability goes to each tail, which keeps a
    discrete p-value from being systematically too large.

    Parameters
    ----------
    pmf : np.ndarray
        Shape ``(n + 1,)``: probability of each count.
    k : int
        The observed count, in ``0..n``.

    Returns
    -------
    float
        Twice the smaller tail, capped at 1; small means ``k`` is unusual.
    """
    below = pmf[:k].sum() + pmf[k] / 2
    above = pmf[k + 1:].sum() + pmf[k] / 2
    return float(min(1.0, 2 * min(below, above)))


def odd_runs(runs: list[Run]) -> list[tuple[Run, float]]:
    """Unmodified runs outside the range the other runs predict for them.

    Parameters
    ----------
    runs : list[Run]
        Unmodified runs; with fewer than three, no run can be singled out.

    Returns
    -------
    list[tuple[Run, float]]
        Each flagged run with its mid-p against the others.
    """
    if len(runs) < 3:
        return []
    flagged = []
    for i, run in enumerate(runs):
        others = runs[:i] + runs[i + 1:]
        p = mid_p(fresh_run_pmf(posterior(others), run.n), run.k)
        if p < 1 - ODD_LEVEL:
            flagged.append((run, p))
    return flagged


# --- effects, by Monte Carlo over the grid posteriors


def _sample_grid(rng: np.random.Generator, weights: np.ndarray, size: int) -> np.ndarray:
    """Draw grid cells in proportion to their weights.

    Parameters
    ----------
    rng : np.random.Generator
        Random source.
    weights : np.ndarray
        Non-negative weights, any shape (a grid posterior).
    size : int
        Number of draws.

    Returns
    -------
    np.ndarray
        Shape ``(size,)``: indices into ``weights.ravel()``; use
        ``np.unravel_index`` to recover grid coordinates.
    """
    flat = weights.ravel()
    return rng.choice(flat.size, size=size, p=flat / flat.sum())


def _run_logodds(rng: np.random.Generator, run: Run, size: int) -> np.ndarray:
    """Draws of a single run's true log-odds from its count, under a Jeffreys prior.

    The Jeffreys prior (Beta(1/2, 1/2) on the rate) keeps 0/n and n/n finite.

    Parameters
    ----------
    rng : np.random.Generator
        Random source.
    run : Run
        The run's count.
    size : int
        Number of draws.

    Returns
    -------
    np.ndarray
        Shape ``(size,)``: log-odds of the run's true rate (that run's drift
        included, since only the one run is seen).
    """
    p = np.clip(rng.beta(run.k + 0.5, run.n - run.k + 0.5, size), 1e-12, 1 - 1e-12)
    return np.log(p) - np.log1p(-p)


def _environment_draws(rng: np.random.Generator, post: np.ndarray, size: int) -> tuple[np.ndarray, np.ndarray]:
    """Draws of (tau, mu) from the grid posterior, mu jittered within its grid cell.

    Parameters
    ----------
    rng : np.random.Generator
        Random source.
    post : np.ndarray
        Posterior from :func:`posterior`, shape ``(len(TAU), len(MU))``.
    size : int
        Number of draws.

    Returns
    -------
    tuple[np.ndarray, np.ndarray]
        ``(tau, mu)``, each shape ``(size,)``, both in log-odds. ``tau`` is
        left on its grid points (one is exactly 0, no drift).
    """
    idx = _sample_grid(rng, post, size)
    t, m = np.unravel_index(idx, post.shape)
    mu = MU[m] + rng.uniform(-0.5, 0.5, size) * (MU[1] - MU[0])
    return TAU[t], mu


def _expit(x: np.ndarray) -> np.ndarray:
    """Logistic function: log-odds to a rate.

    Parameters
    ----------
    x : np.ndarray
        Log-odds, any shape.

    Returns
    -------
    np.ndarray
        Rates as fractions in (0, 1), same shape as ``x``.
    """
    return 1.0 / (1.0 + np.exp(-x))


def effect_interval(post: np.ndarray, edit: Run, against: Run | None = None,
                    level: float = LEVEL, draws: int = N_DRAWS) -> tuple[float, float, float]:
    """The edit's effect in points, with an interval counting both noises.

    Against the environment: the edit run's true log-odds is ``mu + effect +
    d_edit``, so ``effect = theta_edit - d_edit - mu`` and the rate it implies
    is ``expit(theta_edit - d_edit)``, compared with ``expit(mu)``. Against
    another single run: both runs carry their own drift, and the comparison
    is between ``expit(theta_edit - d_edit)`` and ``expit(theta_base - d_base)``.

    Parameters
    ----------
    post : np.ndarray
        Posterior from :func:`posterior` on the unmodified runs.
    edit : Run
        The edited run.
    against : Run | None
        The single run to compare with instead of the environment.
    level : float
        Interval coverage.
    draws : int
        Monte Carlo draws.

    Returns
    -------
    tuple[float, float, float]
        Median, lower and upper ends of the effect, in percentage points.
    """
    rng = np.random.default_rng(SEED)
    tau, mu = _environment_draws(rng, post, draws)
    edit_rate = _expit(_run_logodds(rng, edit, draws) - tau * rng.standard_t(DRIFT_DF, draws))
    if against is None:
        base_rate = _expit(mu)
    else:
        base_rate = _expit(_run_logodds(rng, against, draws) - tau * rng.standard_t(DRIFT_DF, draws))
    diff = (edit_rate - base_rate) * 100
    a = (1 - level) / 2
    lo, med, hi = np.quantile(diff, [a, 0.5, 1 - a])
    return float(med), float(lo), float(hi)


# --- drift summary


def drift_summary(post: np.ndarray) -> dict:
    """Median and 90% interval of drift, and what the median means in points.

    The points figure is the drift's typical size at the environment's
    estimated rate: the slope of the rate in log-odds times ``tau``.

    Parameters
    ----------
    post : np.ndarray
        Posterior from :func:`posterior`, shape ``(len(TAU), len(MU))``.

    Returns
    -------
    dict
        ``tau_median`` and ``tau_90`` (``[low, high]``) in log-odds, read off
        the ``TAU`` grid; ``rate``, the posterior-mean ``mu`` as a fraction;
        ``points_per_run``, the median drift in percentage points at that
        rate. E.g. ``{"tau_median": 0.06, "tau_90": [0.0, 0.29],
        "rate": 0.5, "points_per_run": 1.4}`` (rounded) for runs 50/100,
        54/100 and 46/100.
    """
    w_tau = post.sum(axis=1)
    c = np.cumsum(w_tau)
    q = lambda x: float(TAU[min(int(np.searchsorted(c, x)), len(TAU) - 1)])
    mu_hat = float((post.sum(axis=0) * MU).sum())
    p_hat = 1 / (1 + math.exp(-mu_hat))
    med = q(0.5)
    return {"tau_median": med, "tau_90": [q(0.05), q(0.95)],
            "rate": p_hat, "points_per_run": 100 * p_hat * (1 - p_hat) * med}


# --- averages: the same model for a per-episode score's mean
#
# A run's mean score has the same two noises as a rate. Sampling noise comes
# from the run's own spread of episode values (its SD over root n, with a
# Student-t allowance for that SD being estimated from few episodes), and
# drift is again Student-t(4) with scale tau. Everything works in units of
# the pooled episode SD of the unmodified runs, so one prior fits any score:
# tau's half-Cauchy scale is PRIOR_SD_FRACTION of that SD, by analogy with
# rates' first setting, where 0.1 log-odds of drift is 3-5% of a yes/no episode's SD at
# rates between 10% and 50%. No past run had repeats of an average to fit it.
#
# Both t distributions are written as normals with a random variance
# multiplier (a scale mixture), so each run's likelihood is a weighted sum of
# normal densities over a few fixed multipliers and needs no theta grid.

PRIOR_SD_FRACTION = 0.05  # half-Cauchy scale on drift, in pooled episode SDs
TAU_SD = np.concatenate([[0.0], np.geomspace(0.002, 3.0, 79)])  # drift grid, pooled SDs
DRIFT_NODES = 32       # variance multipliers standing in for drift's t(4)
SAMPLING_NODES = 16    # variance multipliers standing in for sampling's t(n-1)
MAX_MU_POINTS = 801


@dataclass(frozen=True)
class MeanRun:
    """One run's average: ``mean`` and episode ``sd`` over ``n`` episodes."""

    label: str
    mean: float
    sd: float
    n: int

    @property
    def se(self) -> float:
        """Standard error of the run's mean.

        Returns
        -------
        float
            ``sd / sqrt(n)``, in the measure's own units.
        """
        return self.sd / math.sqrt(self.n)


def parse_mean_run(text: str, default_label: str) -> MeanRun:
    """Parse ``mean:sd:n`` or ``label=mean:sd:n``.

    Parameters
    ----------
    text : str
        The average as typed, e.g. ``"c_bb3f=0.368:0.047:20"``.
    default_label : str
        Label used when the text carries none.

    Returns
    -------
    MeanRun
        The parsed run.

    Raises
    ------
    ValueError
        If the text is not three numbers, ``sd`` is negative, or ``n`` is
        below 2 (one episode has no spread to measure sampling noise by).
    """
    label, _, body = text.strip().rpartition("=")
    parts = body.split(":")
    try:
        if len(parts) != 3:
            raise ValueError
        mean, sd, n = float(parts[0]), float(parts[1]), int(parts[2])
    except ValueError:
        raise ValueError(f"{text!r} is not an average like 0.37:0.05:20 or c_bb3f=0.37:0.05:20") from None
    if not (math.isfinite(mean) and math.isfinite(sd)) or sd < 0 or n < 2:
        raise ValueError(f"{text!r}: need a finite mean, sd >= 0 and n >= 2")
    return MeanRun(label or default_label, mean, sd, n)


def parse_any(text: str, default_label: str) -> Run | MeanRun:
    """Parse a count (``k/n``) or an average (``mean:sd:n``), told apart by the colon.

    Parameters
    ----------
    text : str
        The run as typed, optionally labelled (``label=...``).
    default_label : str
        Label used when the text carries none.

    Returns
    -------
    Run | MeanRun
        A :class:`MeanRun` when the text has a colon, else a :class:`Run`.

    Raises
    ------
    ValueError
        As :func:`parse_run` or :func:`parse_mean_run`.
    """
    return parse_mean_run(text, default_label) if ":" in text else parse_run(text, default_label)


@lru_cache(maxsize=None)
def variance_multipliers(df: float, nodes: int) -> np.ndarray:
    """Equal-probability variance multipliers whose normal mixture is a Student-t.

    A t with ``df`` degrees of freedom is a normal whose variance is divided
    by ``w ~ Gamma(df/2, rate df/2)``. The multipliers are ``1/w`` at the
    midpoints of ``nodes`` equal-probability slices of ``w`` (from a fixed
    seed), so averaging normal densities over them approximates the t.

    Parameters
    ----------
    df : float
        Degrees of freedom.
    nodes : int
        Number of multipliers.

    Returns
    -------
    np.ndarray
        ``nodes`` multipliers, e.g. around 0.5 to 8 for ``df = 4``.
    """
    w = np.random.default_rng(SEED).gamma(df / 2, 2 / df, 400_000)
    return 1.0 / np.quantile(w, (np.arange(nodes) + 0.5) / nodes)


@dataclass(frozen=True)
class MeanScale:
    """The units averages are modelled in: centre ``c`` and pooled episode SD ``sd``.

    ``mu`` is the grid for the environment's long-run mean, in pooled SDs
    from ``c``, cut to the measure's bounds when it has them.
    """

    c: float
    sd: float
    mu: np.ndarray

    def z(self, x: float) -> float:
        """Convert a value in the measure's units to pooled SDs from the centre.

        Parameters
        ----------
        x : float
            A value in the measure's own units (e.g. a mean score of 0.38).

        Returns
        -------
        float
            ``(x - c) / sd``.
        """
        return (x - self.c) / self.sd

    def x(self, z):
        """Convert pooled SDs from the centre back to the measure's units (inverse of :meth:`z`).

        Parameters
        ----------
        z : float or np.ndarray
            Values in pooled SDs from ``c``; arrays convert elementwise.

        Returns
        -------
        float or np.ndarray
            ``c + sd * z``, same shape as ``z``.
        """
        return self.c + self.sd * z


def mean_scale(runs: list[MeanRun], bounds: tuple[float, float] | None = None) -> MeanScale:
    """Units and grid for a set of averages (every run in the analysis).

    Parameters
    ----------
    runs : list[MeanRun]
        Unmodified runs; the pooled SD comes from these.
    bounds : tuple[float, float] | None
        The score's floor and ceiling, if it has them (0 and 1 for a score
        out of one); the long-run mean cannot lie outside them.

    Returns
    -------
    MeanScale
        The centre, pooled SD and long-run-mean grid.

    Raises
    ------
    ValueError
        If every unmodified run has zero spread: with no episode variation
        there is no scale to measure noise in.
    """
    dof = sum(r.n - 1 for r in runs)
    sd = math.sqrt(sum((r.n - 1) * r.sd**2 for r in runs) / dof)
    if sd == 0:
        raise ValueError("every unmodified run has zero spread between episodes; there is no noise to band")
    c = sum(r.n * r.mean for r in runs) / sum(r.n for r in runs)
    zs = [(r.mean - c) / sd for r in runs]
    ses = [max(r.se / sd, 1e-3) for r in runs]
    # Room for the runs' spread, their sampling noise and drift as large as the grid allows.
    half = max(abs(z) for z in zs) + 6 * max(ses) + TAU_SD[-1]
    step = max(min(ses) / 4, 2 * half / (MAX_MU_POINTS - 1))
    mu = np.arange(-half, half + step / 2, step)
    if bounds is not None:
        lo, hi = (bounds[0] - c) / sd, (bounds[1] - c) / sd
        mu = mu[(mu >= lo) & (mu <= hi)]
        if mu.size < 2:
            raise ValueError(f"the runs' means lie outside the bounds {bounds}")
    return MeanScale(c, sd, mu)


def mean_posterior(runs: list[MeanRun], scale: MeanScale) -> np.ndarray:
    """Posterior over (drift ``tau``, long-run mean ``mu``) given unmodified averages.

    Run ``i``'s mean is ``mu + d_i + e_i``: drift ``d_i ~ tau * t(4)`` and
    sampling noise ``e_i ~ se_i * t(n_i - 1)``. With both written as normal
    mixtures, the likelihood is an average of normal densities with variance
    ``tau^2 * a + se_i^2 * b`` over the drift multipliers ``a`` and sampling
    multipliers ``b``. ``mu`` is flat over its grid.

    Parameters
    ----------
    runs : list[MeanRun]
        Unmodified runs; at least one.
    scale : MeanScale
        From :func:`mean_scale`.

    Returns
    -------
    np.ndarray
        Normalised weights of shape ``(len(TAU_SD), len(scale.mu))``.
    """
    a = variance_multipliers(DRIFT_DF, DRIFT_NODES)
    lp = np.repeat(log_prior_tau(TAU_SD, PRIOR_SD_FRACTION)[:, None], len(scale.mu), axis=1)
    for run in runs:
        b = variance_multipliers(run.n - 1, SAMPLING_NODES)
        resid2 = (scale.z(run.mean) - scale.mu) ** 2                        # (M,)
        se2 = max((run.se / scale.sd) ** 2, 1e-12)
        var = TAU_SD[:, None, None] ** 2 * a[None, :, None] + se2 * b[None, None, :]  # (T, A, B)
        var = var.reshape(len(TAU_SD), -1)                                  # (T, A*B)
        dens = np.exp(-resid2[None, :, None] / (2 * var[:, None, :])) / np.sqrt(2 * math.pi * var[:, None, :])
        lp += np.log(np.maximum(dens.mean(axis=2), 1e-300))
    w = np.exp(lp - lp.max())
    return w / w.sum()


def _mean_env_draws(rng: np.random.Generator, post: np.ndarray, scale: MeanScale,
                    size: int) -> tuple[np.ndarray, np.ndarray]:
    """Draws of (tau, mu) from the averages' grid posterior, mu jittered within its cell.

    Parameters
    ----------
    rng : np.random.Generator
        Random source.
    post : np.ndarray
        Posterior from :func:`mean_posterior`, shape ``(len(TAU_SD), len(scale.mu))``.
    scale : MeanScale
        From :func:`mean_scale`.
    size : int
        Number of draws.

    Returns
    -------
    tuple[np.ndarray, np.ndarray]
        ``(tau, mu)``, each shape ``(size,)``, both in pooled SDs (``mu``
        measured from ``scale.c``).
    """
    idx = _sample_grid(rng, post, size)
    t, m = np.unravel_index(idx, post.shape)
    step = scale.mu[1] - scale.mu[0]
    return TAU_SD[t], scale.mu[m] + rng.uniform(-0.5, 0.5, size) * step


def _predictive_draws(rng: np.random.Generator, post: np.ndarray, scale: MeanScale, se: float, n: int,
                      size: int = N_DRAWS) -> np.ndarray:
    """Draws of a fresh unmodified run's mean: the environment, plus drift, plus sampling noise.

    Parameters
    ----------
    rng : np.random.Generator
        Random source.
    post : np.ndarray
        Posterior from :func:`mean_posterior`.
    scale : MeanScale
        From :func:`mean_scale`.
    se : float
        The fresh run's standard error, in the measure's units.
    n : int
        The fresh run's episodes (sets the t(n - 1) sampling noise's tails).
    size : int
        Number of draws.

    Returns
    -------
    np.ndarray
        Shape ``(size,)``: the fresh run's mean in pooled SDs from
        ``scale.c``; :meth:`MeanScale.x` turns them back into the measure's units.
    """
    tau, mu = _mean_env_draws(rng, post, scale, size)
    return mu + tau * rng.standard_t(DRIFT_DF, size) + se / scale.sd * rng.standard_t(n - 1, size)


def mean_fresh_range(post: np.ndarray, scale: MeanScale, n: int,
                     bounds: tuple[float, float] | None = None, level: float = LEVEL) -> tuple[float, float]:
    """Where a fresh unmodified run of ``n`` episodes would land, in measure units.

    The fresh run's sampling noise uses the pooled episode SD.

    Parameters
    ----------
    post, scale
        From :func:`mean_posterior` and :func:`mean_scale`.
    n : int
        The fresh run's episodes (at least 2).
    bounds : tuple[float, float] | None
        Floor and ceiling to clip the range to.
    level : float
        Coverage.

    Returns
    -------
    tuple[float, float]
        Low and high end, e.g. ``(0.34, 0.41)`` for a score out of one.
    """
    rng = np.random.default_rng(SEED)
    draws = scale.x(_predictive_draws(rng, post, scale, scale.sd / math.sqrt(n), n))
    a = (1 - level) / 2
    lo, hi = (float(v) for v in np.quantile(draws, [a, 1 - a]))
    if bounds is not None:
        lo, hi = max(lo, bounds[0]), min(hi, bounds[1])
    return lo, hi


def mean_odd_runs(runs: list[MeanRun], scale: MeanScale) -> list[tuple[MeanRun, float]]:
    """Unmodified averages outside the range the other runs predict for them.

    Parameters
    ----------
    runs : list[MeanRun]
        Unmodified runs; with fewer than three, no run can be singled out.
    scale : MeanScale
        From :func:`mean_scale` on all the runs.

    Returns
    -------
    list[tuple[MeanRun, float]]
        Each flagged run with its two-sided p against the others.
    """
    if len(runs) < 3:
        return []
    flagged = []
    for i, run in enumerate(runs):
        post = mean_posterior(runs[:i] + runs[i + 1:], scale)
        draws = _predictive_draws(np.random.default_rng(SEED), post, scale, run.se, run.n)
        z = scale.z(run.mean)
        p = float(min(1.0, 2 * min((draws <= z).mean(), (draws >= z).mean())))
        if p < 1 - ODD_LEVEL:
            flagged.append((run, p))
    return flagged


def mean_effect_interval(post: np.ndarray, scale: MeanScale, edit: MeanRun, against: MeanRun | None = None,
                         level: float = LEVEL, draws: int = N_DRAWS) -> tuple[float, float, float]:
    """The edit's effect on the long-run mean, in measure units, counting both noises.

    The edit run's true mean is its observed mean less its sampling noise
    (flat prior, so ``mean + se * t(n - 1)``), and its long-run mean is that
    less its own drift. The effect is that minus the environment's ``mu``,
    or minus the same quantity for ``against``.

    Parameters
    ----------
    post, scale
        From :func:`mean_posterior` and :func:`mean_scale`.
    edit : MeanRun
        The edited run.
    against : MeanRun | None
        The single run to compare with instead of the environment.
    level : float
        Interval coverage.
    draws : int
        Monte Carlo draws.

    Returns
    -------
    tuple[float, float, float]
        Median, lower and upper ends of the effect, in the measure's units.
    """
    rng = np.random.default_rng(SEED)
    tau, mu = _mean_env_draws(rng, post, scale, draws)

    def long_run(run: MeanRun) -> np.ndarray:
        true_mean = scale.z(run.mean) + run.se / scale.sd * rng.standard_t(run.n - 1, draws)
        return true_mean - tau * rng.standard_t(DRIFT_DF, draws)

    base = mu if against is None else long_run(against)
    diff = (long_run(edit) - base) * scale.sd
    a = (1 - level) / 2
    lo, med, hi = np.quantile(diff, [a, 0.5, 1 - a])
    return float(med), float(lo), float(hi)


def mean_band(unmodified: list[MeanRun], n: int | None = None,
              bounds: tuple[float, float] | None = None) -> tuple[float, float]:
    """The fresh-run range for averages, for callers that want only the band.

    Parameters
    ----------
    unmodified : list[MeanRun]
        Every unmodified run of the measure.
    n : int | None
        Episodes in the fresh run; defaults to the last unmodified run's.
    bounds : tuple[float, float] | None
        The score's floor and ceiling, if any.

    Returns
    -------
    tuple[float, float]
        Low and high end, in the measure's units.
    """
    scale = mean_scale(unmodified, bounds)
    return mean_fresh_range(mean_posterior(unmodified, scale), scale, n or unmodified[-1].n, bounds)


def analyse_means(unmodified: list[MeanRun], edits: list[MeanRun], against: MeanRun | None = None,
                  fresh_n: int | None = None, bounds: tuple[float, float] | None = None) -> dict:
    """Band, drift, odd runs and each edit's effect, for averages.

    Parameters
    ----------
    unmodified : list[MeanRun]
        Every unmodified run so far.
    edits : list[MeanRun]
        Edited runs to judge.
    against : MeanRun | None
        Compare edits with this single run instead of the environment.
    fresh_n : int | None
        Episodes for the fresh-run range; defaults to the last unmodified run's.
    bounds : tuple[float, float] | None
        The score's floor and ceiling, if any.

    Returns
    -------
    dict
        JSON-ready result, in the measure's units (see :func:`format_markdown`).
    """
    scale = mean_scale(unmodified, bounds)
    post = mean_posterior(unmodified, scale)
    n = fresh_n or unmodified[-1].n
    lo, hi = mean_fresh_range(post, scale, n, bounds)
    w_tau = post.sum(axis=1)
    c = np.cumsum(w_tau)
    q = lambda x: float(TAU_SD[min(int(np.searchsorted(c, x)), len(TAU_SD) - 1)])
    as_dict = lambda r: {"label": r.label, "mean": r.mean, "sd": r.sd, "n": r.n}
    out = {
        "kind": "mean",
        "unmodified": [as_dict(r) for r in unmodified],
        "pooled_sd": scale.sd,
        "bounds": list(bounds) if bounds else None,
        "fresh_run": {"n": n, "low": lo, "high": hi, "level": LEVEL},
        "drift": {"tau_median_sd": q(0.5), "tau_90_sd": [q(0.05), q(0.95)], "per_run": q(0.5) * scale.sd},
        "odd_runs": [{**as_dict(r), "p": p} for r, p in mean_odd_runs(unmodified, scale)],
        "prior": (f"half-Cauchy drift prior, scale {PRIOR_SD_FRACTION} pooled episode SDs; "
                  f"Student-t({DRIFT_DF}) drift per run; t(n-1) sampling noise"),
        "against": None if against is None else as_dict(against),
        "edits": [],
    }
    for e in edits:
        med, elo, ehi = mean_effect_interval(post, scale, e, against)
        out["edits"].append({**as_dict(e), "effect": med, "low": elo, "high": ehi,
                             "beyond_noise": bool(elo > 0 or ehi < 0)})
    return out


# --- the whole analysis


def analyse(unmodified: list[Run], edits: list[Run], against: Run | None = None,
            fresh_n: int | None = None) -> dict:
    """Band, drift, odd runs and each edit's effect.

    Parameters
    ----------
    unmodified : list[Run]
        Every unmodified run so far (frozen baseline and each concurrent control).
    edits : list[Run]
        Edited runs to judge.
    against : Run | None
        Compare edits with this single run instead of the environment.
    fresh_n : int | None
        Episodes for the fresh-run range; defaults to the last unmodified run's.

    Returns
    -------
    dict
        JSON-ready result (see :func:`format_markdown` for how it reads).
    """
    post = posterior(unmodified)
    n = fresh_n or unmodified[-1].n
    lo, hi = central_range(fresh_run_pmf(post, n))
    out = {
        "kind": "rate",
        "unmodified": [{"label": r.label, "k": r.k, "n": r.n} for r in unmodified],
        "fresh_run": {"n": n, "low": lo / n * 100, "high": hi / n * 100, "level": LEVEL},
        "drift": drift_summary(post),
        "odd_runs": [{"label": r.label, "k": r.k, "n": r.n, "p": p} for r, p in odd_runs(unmodified)],
        "prior": f"half-Cauchy drift prior, scale {PRIOR_SCALE} log-odds; Student-t({DRIFT_DF}) drift per run",
        "against": None if against is None else {"label": against.label, "k": against.k, "n": against.n},
        "edits": [],
    }
    for e in edits:
        med, elo, ehi = effect_interval(post, e, against)
        out["edits"].append({"label": e.label, "k": e.k, "n": e.n, "effect": med, "low": elo, "high": ehi,
                             "beyond_noise": bool(elo > 0 or ehi < 0)})
    return out


def _pct(x: float) -> str:
    """Format a percentage to one decimal.

    Parameters
    ----------
    x : float
        Already in percent (50.0 for half), not a fraction.

    Returns
    -------
    str
        e.g. ``"50.0%"``.
    """
    return f"{x:.1f}%"


def _num_format(sd: float):
    """A formatter for averages, to about a tenth of the episode SD.

    Parameters
    ----------
    sd : float
        The pooled episode SD, in the measure's units.

    Returns
    -------
    Callable[[float], str]
        Formats a value with enough decimals to show a tenth of ``sd``:
        ``0.383`` for SD 0.045, ``12.3`` for SD 4; two decimals when ``sd`` is 0.
    """
    decimals = max(0, 1 - math.floor(math.log10(sd))) if sd > 0 else 2
    return lambda x: f"{x:.{decimals}f}"


def _format_means(res: dict) -> str:
    """Log lines for averages, in the measure's own units.

    Parameters
    ----------
    res : dict
        A result from :func:`analyse_means` (``kind`` ``"mean"``).

    Returns
    -------
    str
        Markdown bullets: unmodified runs, noise band, drift, odd runs, each
        edit's effect and the model used, one per line.
    """
    f = _num_format(res["pooled_sd"])
    signed = lambda x: ("+" if x >= 0 else "") + f(x)
    run = lambda r: f"{r['label']} {f(r['mean'])} ± {f(r['sd'])} (n {r['n']})"
    fr, d = res["fresh_run"], res["drift"]
    bounds = f", bounded {res['bounds'][0]:g}–{res['bounds'][1]:g}" if res["bounds"] else ""
    lines = [
        f"- Unmodified runs ({len(res['unmodified'])}), mean ± episode SD: "
        + ", ".join(run(r) for r in res["unmodified"]),
        f"- Noise band: a fresh unmodified run of {fr['n']} episodes averages "
        f"{f(fr['low'])}–{f(fr['high'])} ({int(fr['level'] * 100)}%{bounds})",
        f"- Drift: {d['tau_median_sd']:.3f} episode SDs (90%: {d['tau_90_sd'][0]:.3f}–{d['tau_90_sd'][1]:.3f}), "
        f"about {f(d['per_run'])} per run (pooled episode SD {f(res['pooled_sd'])})",
    ]
    if res["odd_runs"]:
        odd = "; ".join(f"{run(r)} (p = {r['p']:.3f})" for r in res["odd_runs"])
        lines.append(f"- Odd runs (possible drift events, kept and down-weighted): {odd}")
    elif len(res["unmodified"]) >= 3:
        lines.append("- Odd runs: none")
    if res["edits"]:
        base = "the environment" if res["against"] is None else run(res["against"])
        lines.append(f"- Effects against {base} (95% interval, both runs' drift counted):")
        for e in res["edits"]:
            verdict = "**beyond noise**" if e["beyond_noise"] else "within noise"
            lines.append(f"  - {run(e)}: {signed(e['effect'])} [{signed(e['low'])}, {signed(e['high'])}], {verdict}")
    lines.append(f"- Model: {res['prior']} (`scripts/noise_band.py`)")
    return "\n".join(lines)


def format_markdown(res: dict) -> str:
    """The result as lines to paste into the investigation log.

    Parameters
    ----------
    res : dict
        A result from :func:`analyse` (rates, in percentage points) or
        :func:`analyse_means` (averages, in the measure's units).

    Returns
    -------
    str
        Markdown bullets, e.g.::

            - Unmodified runs (3): c_e58a 50/100, c_00f5 54/100, c_9612 46/100
            - Noise band: a fresh unmodified run of 100 episodes lands in 36.0%–64.0% (95%)
            - Drift: 0.06 log-odds (90%: 0.00–0.29), about 1.4 points per run at 50.0%
            - Odd runs: none
            - Effects against the environment (95% interval, both runs' drift counted):
              - c_431f 12/100 (12.0%): -37.7 points [-47.2, -26.5], **beyond noise**
            - Model: half-Cauchy drift prior, ... (`scripts/noise_band.py`)
    """
    if res.get("kind") == "mean":
        return _format_means(res)
    fr, d = res["fresh_run"], res["drift"]
    runs = ", ".join(f"{r['label']} {r['k']}/{r['n']}" for r in res["unmodified"])
    lines = [
        f"- Unmodified runs ({len(res['unmodified'])}): {runs}",
        f"- Noise band: a fresh unmodified run of {fr['n']} episodes lands in "
        f"{_pct(fr['low'])}–{_pct(fr['high'])} ({int(fr['level'] * 100)}%)",
        f"- Drift: {d['tau_median']:.2f} log-odds (90%: {d['tau_90'][0]:.2f}–{d['tau_90'][1]:.2f}), "
        f"about {d['points_per_run']:.1f} points per run at {_pct(100 * d['rate'])}",
    ]
    if res["odd_runs"]:
        odd = "; ".join(f"{r['label']} {r['k']}/{r['n']} (p = {r['p']:.3f})" for r in res["odd_runs"])
        lines.append(f"- Odd runs (possible drift events, kept and down-weighted): {odd}")
    elif len(res["unmodified"]) >= 3:
        lines.append("- Odd runs: none")
    if res["edits"]:
        base = "the environment" if res["against"] is None else (
            f"{res['against']['label']} {res['against']['k']}/{res['against']['n']}")
        lines.append(f"- Effects against {base} (95% interval, both runs' drift counted):")
        for e in res["edits"]:
            verdict = "**beyond noise**" if e["beyond_noise"] else "within noise"
            lines.append(f"  - {e['label']} {e['k']}/{e['n']} ({_pct(100 * e['k'] / e['n'])}): "
                         f"{e['effect']:+.1f} points [{e['low']:+.1f}, {e['high']:+.1f}], {verdict}")
    lines.append(f"- Model: {res['prior']} (`scripts/noise_band.py`)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Parameters
    ----------
    argv : list[str] | None
        Arguments (defaults to ``sys.argv[1:]``).

    Returns
    -------
    int
        Process exit code (see module docstring).
    """
    ap = argparse.ArgumentParser(description="Noise band from unmodified runs, and each edit's effect against it.")
    ap.add_argument("--unmodified", nargs="+", required=True, metavar="RUN",
                    help="every unmodified run so far, as counts (k/n, label=k/n) or averages (mean:sd:n, label=mean:sd:n)")
    ap.add_argument("--edit", action="append", default=[], metavar="RUN", help="an edited run (repeatable)")
    ap.add_argument("--against", metavar="RUN",
                    help="compare edits with this single run instead of the environment (stacked edits)")
    ap.add_argument("--fresh-n", type=int, help="episodes for the fresh-run range (default: the last unmodified run's)")
    ap.add_argument("--bounds", nargs=2, type=float, metavar=("LOW", "HIGH"),
                    help="averages only: the score's floor and ceiling, e.g. 0 1 for a score out of one")
    ap.add_argument("--json", action="store_true", help="print JSON instead of log lines")
    args = ap.parse_args(argv)

    def fail(msg: str) -> int:
        print(f"noise_band: {msg}", file=sys.stderr)
        return 2

    try:
        unmodified = [parse_any(t, f"run {i + 1}") for i, t in enumerate(args.unmodified)]
        edits = [parse_any(t, f"edit {i + 1}") for i, t in enumerate(args.edit)]
        against = parse_any(args.against, "base") if args.against else None
    except ValueError as exc:
        return fail(str(exc))
    every = unmodified + edits + ([against] if against else [])
    kinds = {type(r) for r in every}
    if len(kinds) > 1:
        return fail("mix of counts (k/n) and averages (mean:sd:n); one call judges one kind of measure")
    means = kinds == {MeanRun}
    if args.fresh_n is not None and args.fresh_n < (2 if means else 1):
        return fail(f"--fresh-n must be at least {2 if means else 1}")
    if args.bounds and not means:
        return fail("--bounds applies to averages only; a rate's bounds are 0% and 100% already")
    if args.bounds and args.bounds[0] >= args.bounds[1]:
        return fail("--bounds needs LOW below HIGH")

    if means:
        try:
            res = analyse_means(unmodified, edits, against, args.fresh_n, tuple(args.bounds) if args.bounds else None)
        except ValueError as exc:
            return fail(str(exc))
    else:
        res = analyse(unmodified, edits, against, args.fresh_n)
    print(json.dumps(res, indent=2) if args.json else format_markdown(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
