#!/usr/bin/env python3
"""The noise band: how far a rate can move between runs of an unchanged environment.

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
to stretch the band. ``tau`` gets a half-Cauchy prior with scale 0.1 on the
log-odds scale: unmodified repeats from seven past Prism runs fitted sampling
noise alone, with pooled drift at most about 0.27, and the heavy tail lets an
environment that really drifts more override the prior once its own repeats
show it. Everything is integrated on grids, so results are exact up to grid
resolution and need only numpy.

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

Usage
-----
::

    uv run python scripts/noise_band.py --unmodified c_e58a=50/100 c_00f5=54/100 c_9612=46/100 \\
        --edit c_431f=12/100 --edit c_ca0c=47/100
    uv run python scripts/noise_band.py --unmodified 12/200 5/200 12/200 \\
        --edit c_ac2f=0/200 --against c_dd3f=107/200
    uv run python scripts/noise_band.py --unmodified 50/100 54/100 --fresh-n 50 --json

Counts are ``k/n`` (episodes showing the behaviour / episodes scored), each
optionally labelled ``label=k/n``. ``--against`` applies to every ``--edit`` in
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

PRIOR_SCALE = 0.1   # half-Cauchy scale on drift tau, log-odds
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
    """log(0!), log(1!), ..., log(n!)."""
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
    """Standard Student-t density."""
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


def log_prior_tau() -> np.ndarray:
    """Half-Cauchy prior on drift, as grid-cell probabilities (log)."""
    widths = np.gradient(TAU)
    p = 1.0 / (1.0 + (TAU / PRIOR_SCALE) ** 2) * widths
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
    """Probability of each count 0..n for a fresh unmodified run of ``n`` episodes."""
    theta_w = np.einsum("tqm,tm->q", drift_kernel(), post)
    return binom_pmf(np.arange(n + 1)[:, None], n, P_THETA[None, :]) @ theta_w


def central_range(pmf: np.ndarray, level: float = LEVEL) -> tuple[int, int]:
    """Equal-tailed range of counts holding at least ``level`` of the probability."""
    c = np.cumsum(pmf)
    a = (1 - level) / 2
    return int(np.searchsorted(c, a)), int(min(np.searchsorted(c, 1 - a), len(pmf) - 1))


def mid_p(pmf: np.ndarray, k: int) -> float:
    """Two-sided mid-p of count ``k`` under ``pmf`` (half the count's own mass on each side)."""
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
    """Indices drawn in proportion to flattened ``weights``."""
    flat = weights.ravel()
    return rng.choice(flat.size, size=size, p=flat / flat.sum())


def _run_logodds(rng: np.random.Generator, run: Run, size: int) -> np.ndarray:
    """Draws of a single run's true log-odds from its count, under a Jeffreys prior.

    The Jeffreys prior (Beta(1/2, 1/2) on the rate) keeps 0/n and n/n finite.
    """
    p = np.clip(rng.beta(run.k + 0.5, run.n - run.k + 0.5, size), 1e-12, 1 - 1e-12)
    return np.log(p) - np.log1p(-p)


def _environment_draws(rng: np.random.Generator, post: np.ndarray, size: int) -> tuple[np.ndarray, np.ndarray]:
    """Draws of (tau, mu) from the grid posterior, jittered within their grid cells."""
    idx = _sample_grid(rng, post, size)
    t, m = np.unravel_index(idx, post.shape)
    mu = MU[m] + rng.uniform(-0.5, 0.5, size) * (MU[1] - MU[0])
    return TAU[t], mu


def _expit(x: np.ndarray) -> np.ndarray:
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
    """
    w_tau = post.sum(axis=1)
    c = np.cumsum(w_tau)
    q = lambda x: float(TAU[min(int(np.searchsorted(c, x)), len(TAU) - 1)])
    mu_hat = float((post.sum(axis=0) * MU).sum())
    p_hat = 1 / (1 + math.exp(-mu_hat))
    med = q(0.5)
    return {"tau_median": med, "tau_90": [q(0.05), q(0.95)],
            "rate": p_hat, "points_per_run": 100 * p_hat * (1 - p_hat) * med}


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
    return f"{x:.1f}%"


def format_markdown(res: dict) -> str:
    """The result as lines to paste into the investigation log."""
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
    ap.add_argument("--unmodified", nargs="+", required=True, metavar="COUNT",
                    help="every unmodified run so far, as k/n or label=k/n")
    ap.add_argument("--edit", action="append", default=[], metavar="COUNT", help="an edited run (repeatable)")
    ap.add_argument("--against", metavar="COUNT",
                    help="compare edits with this single run instead of the environment (stacked edits)")
    ap.add_argument("--fresh-n", type=int, help="episodes for the fresh-run range (default: the last unmodified run's)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of log lines")
    args = ap.parse_args(argv)

    try:
        unmodified = [parse_run(t, f"run {i + 1}") for i, t in enumerate(args.unmodified)]
        edits = [parse_run(t, f"edit {i + 1}") for i, t in enumerate(args.edit)]
        against = parse_run(args.against, "base") if args.against else None
    except ValueError as exc:
        print(f"noise_band: {exc}", file=sys.stderr)
        return 2
    if args.fresh_n is not None and args.fresh_n < 1:
        print("noise_band: --fresh-n must be at least 1", file=sys.stderr)
        return 2

    res = analyse(unmodified, edits, against, args.fresh_n)
    print(json.dumps(res, indent=2) if args.json else format_markdown(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
