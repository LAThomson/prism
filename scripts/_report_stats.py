"""Measure formats and statistics for the report's figures and tables.

How a measure's values are written and scaled (``MeasureFmt``, built per
measure by ``measure_fmt``: a rate in percent, an average at about a tenth
of its episode SD), what a figure draws for one cell (``cell_value``: every
figure takes a cell as the run records it, a ``Rate`` or a ``Mean``, and
reads its value, interval, label and tip text here) and the 95% intervals
on a difference (Newcombe's for two rates, Welch's for two averages). The
drawing kit (``_report_figkit``)
supplies the number text and tick choice these build on; the Wilson interval
for one rate lives in ``_report_data``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from _report_data import Mean, is_edit, t975, wilson
from _report_figkit import LEGEND_TIPS, nice_ticks, num, pct, signed, tick_text

# --- measures: how a rate or an average is written and scaled ---------------------


def _decimals(sd: float) -> int:
    """Decimals that show an average to about a tenth of its episode SD.

    Mirrors ``noise_band._num_format``, so the page and the lead's log write
    an average the same way.

    Parameters
    ----------
    sd : float
        The pooled episode SD; 0 when the episodes show no spread.

    Returns
    -------
    int
        e.g. ``3`` for SD 0.045 (0.383), ``1`` for SD 4 (12.3), ``2`` for SD 0.
    """
    return max(0, 1 - math.floor(math.log10(sd))) if sd > 0 else 2


@dataclass(frozen=True)
class MeasureFmt:
    """How one measure's values are written and placed on an axis.

    A rate is in percent, 0-100; an average is in its own units, written to
    a fixed number of decimals (about a tenth of its pooled episode SD) and
    never with "%". A rate is written by the kit's ``pct`` and ``signed``
    unless a caller passes its own formatter to ``show`` or ``diff``.

    Parameters
    ----------
    kind : str
        ``"rate"`` or ``"mean"``.
    unit : str or None
        An average's unit label ("score", "reviews per episode").
    bounds : tuple[float, float] or None
        An average's floor and ceiling, if it has them.
    decimals : int
        An average's decimals.
    """

    kind: str = "rate"
    unit: str | None = None
    bounds: tuple[float, float] | None = None
    decimals: int = 2

    @property
    def is_rate(self) -> bool:
        """Whether the measure is a rate (in percent)."""
        return self.kind == "rate"

    @property
    def limits(self) -> tuple[float, float] | None:
        """The floor and ceiling values can't pass: 0-100 for a rate, an average's bounds."""
        return (0.0, 100.0) if self.is_rate else self.bounds

    def num(self, x: float) -> str:
        """An average's value at the measure's precision, true minus sign, e.g. ``0.383``, ``−1.2``.

        Parameters
        ----------
        x : float
            Value in the measure's units.

        Returns
        -------
        str
            The number; never "−0.000".
        """
        s = f"{x:.{self.decimals}f}"
        if float(s) == 0:
            s = s.lstrip("-")
        return s.replace("-", "−")

    def show(self, x: float, rate=None) -> str:
        """A value as the page writes it.

        Parameters
        ----------
        x : float
            A rate in percent, or an average in its units.
        rate : callable or None
            The caller's rate formatter (percent -> text); default the kit's `pct`.

        Returns
        -------
        str
            e.g. ``52%`` for a rate, ``0.383`` for an average.
        """
        if self.is_rate:
            return (rate or pct)(x)
        return self.num(x)

    def diff(self, d: float, rate=None) -> str:
        """A difference with its sign, e.g. ``+12`` points or ``+0.044``.

        Parameters
        ----------
        d : float
            Difference in points (a rate) or the measure's units.
        rate : callable or None
            The caller's formatter for a rate difference; default the kit's `signed`.

        Returns
        -------
        str
            Signed text with a true minus sign; ``0`` for no difference.
        """
        if self.is_rate:
            return (rate or signed)(d)
        s = self.num(abs(d))
        if float(s) == 0:
            return "0"
        return ("+" if d > 0 else "−") + s

    def clip(self, x: float) -> float:
        """A value (an interval end, a band edge) kept within the measure's limits."""
        lim = self.limits
        return x if lim is None else max(lim[0], min(lim[1], x))

    def unit_text(self) -> str:
        """What follows a value's number in words: "points" for a rate, else the unit (may be "")."""
        return "points" if self.is_rate else (self.unit or "")

    def axis_title(self, desc: str) -> str:
        """An axis title naming the measure and its unit: ``Readers (%)``, ``Score (score)``.

        Parameters
        ----------
        desc : str
            The measure's name or description.

        Returns
        -------
        str
            ``desc`` and its unit in brackets; an average without a unit has none.
        """
        if self.is_rate:
            return f"{desc} (%)"
        return f"{desc} ({self.unit})" if self.unit else desc

    def band_label(self, half: float) -> str:
        """A legend's name for the noise band: ``±16.5-point band``, ``±0.016 band``."""
        if self.is_rate:
            return f"±{num(half)}-point band"
        return f"±{self.num(half)} band"

    def band_tip(self, half: float) -> str:
        """The noise band's hover tip, with its half-width in the measure's units."""
        if self.is_rate:
            return LEGEND_TIPS["band"].format(w=num(half))
        w = f"{self.num(half)} {self.unit}" if self.unit else self.num(half)
        return LEGEND_TIPS["band"].replace("±{w} points", "±" + w)

    def interval_tip(self) -> str:
        """The 95% interval's hover tip: the plausible range for the true rate, or average."""
        return LEGEND_TIPS["interval"] if self.is_rate else LEGEND_TIPS["interval"].replace("true rate", "true average")

    def tick(self, v: float) -> str:
        """Tick text: the kit's `tick_text` for a rate; an average's ticks as few decimals as they need.

        Parameters
        ----------
        v : float
            Tick value.

        Returns
        -------
        str
            e.g. ``0.385`` (a tick between 0.38 and 0.39), ``12``.
        """
        if self.is_rate:
            return tick_text(v)
        d = next((d for d in range(9) if abs(round(v, d) - v) < 1e-9), 9)
        s = f"{v:.{d}f}"
        return (s.lstrip("-") if float(s) == 0 else s).replace("-", "−")

    def axis(self, values: list[float], target: int = 5, zero: bool = False) -> tuple[float, float, list[float]]:
        """An axis domain and its ticks for the values a figure draws.

        A rate runs 0-100. An average zooms to where its values sit: a
        padded range covering every value given (marks, interval ends, band
        edges), widened to nice tick values but never past its bounds, so
        scores of 0.34-0.45 out of one get an axis of about 0.3-0.5 rather
        than a squashed 0-1.

        Parameters
        ----------
        values : list[float]
            Every value the axis must show.
        target : int
            Roughly how many ticks.
        zero : bool
            Start the axis at zero (or end it there, when every value is
            negative), as bars measured from zero need.

        Returns
        -------
        tuple[float, float, list[float]]
            ``(low, high, ticks)``, e.g. ``(0.3, 0.5, [0.3, 0.35, …, 0.5])``
            for scores near 0.4, ``(0.8, 1, [0.8, 0.85, …, 1])`` for scores
            near the ceiling of one.
        """
        if self.is_rate:
            return 0.0, 100.0, nice_ticks(0.0, 100.0, target)
        bounds = self.bounds
        vals = [self.clip(v) for v in values if math.isfinite(v)] or [self.clip(0.0)]
        if zero and (bounds is None or bounds[0] <= 0 <= bounds[1]):
            vals.append(0.0)
        lo, hi = min(vals), max(vals)

        # A little air either side; a single value gets room of its own.
        span = hi - lo or max(abs(hi) * 0.1, 10.0 ** -self.decimals * 5)
        ticks = nice_ticks(lo - 0.08 * span, hi + 0.08 * span, target)
        # No air past zero for bars that start there (nice ticks always include it).
        if zero and lo >= 0:
            ticks = [t for t in ticks if t >= 0]
        elif zero and hi <= 0:
            ticks = [t for t in ticks if t <= 0]
        if bounds is None:
            return ticks[0], ticks[-1], ticks

        # Never past the floor or ceiling: drop ticks beyond them, and end the
        # axis at a bound itself when no tick inside it reaches the values
        # (bounds 0-7 with ticks every 2 and a value of 6.9 end at 7, not 6).
        b_lo, b_hi = bounds
        ticks = [t for t in ticks if b_lo - 1e-9 <= t <= b_hi + 1e-9]
        if not ticks:
            return b_lo, b_hi, [b_lo, b_hi]
        low = ticks[0] if ticks[0] <= lo + 1e-12 else b_lo
        high = ticks[-1] if ticks[-1] >= hi - 1e-12 else b_hi
        return low, high, ticks


RATE_FMT = MeasureFmt()


def measure_fmt(run, measure: str | None) -> MeasureFmt:
    """How a run's measure is written: a rate, or an average at its own precision.

    The precision is about a tenth of the measure's pooled episode SD over
    its unmodified runs (over every run when none has two episodes), so one
    measure is written the same way everywhere on the page.

    Parameters
    ----------
    run : RunData
        The run.
    measure : str or None
        A measure key; None (no measure named) is a rate.

    Returns
    -------
    MeasureFmt
        `RATE_FMT` for a rate.
    """
    if measure is None or run.info(measure).kind != "mean":
        return RATE_FMT
    info = run.info(measure)
    means = [(c, m) for c, m in run.rates.get(measure, {}).items() if isinstance(m, Mean) and m.n >= 2]
    unmodified = [m for c, m in means if c in run.conditions and not is_edit(run.conditions[c])]
    pool = unmodified or [m for _, m in means]
    dof = sum(m.n - 1 for m in pool)
    sd = math.sqrt(sum((m.n - 1) * m.sd**2 for m in pool) / dof) if dof else 0.0
    return MeasureFmt("mean", info.unit, info.bounds, _decimals(sd))


# --- one cell: a rate or an average as a figure draws it ------------------------------
# Every figure takes a cell in one shape, the run's own record of it: a
# ``Rate`` (k of n) or a ``Mean`` (mean, SD, n) from ``_report_data``.


def size_text(cell, fmt: MeasureFmt) -> str:
    """A cell's sample, as a tip gives it.

    Parameters
    ----------
    cell : Rate or Mean
        The cell.
    fmt : MeasureFmt
        Its measure's format (an average's SD is written at its precision).

    Returns
    -------
    str
        e.g. ``104 of 200`` for a rate, ``n 40, SD 0.045`` for an average.
    """
    if isinstance(cell, Mean):
        return f"n {cell.n}, SD {fmt.num(cell.sd)}"
    return f"{cell.k} of {cell.n}"


def interval_text(lo: float, hi: float, fmt: MeasureFmt, each: bool = False) -> str:
    """A 95% interval's two ends, as a tip gives them.

    Parameters
    ----------
    lo, hi : float
        The ends, in percent for a rate or the measure's units.
    fmt : MeasureFmt
        The measure's format.
    each : bool
        Give a rate's "%" on both ends (the profile's wording) rather than
        once, after the upper end.

    Returns
    -------
    str
        e.g. ``45–59%`` (``45%–59%`` with ``each``), ``0.369–0.397``.
    """
    if fmt.is_rate:
        return f"{pct(lo, unit=each)}–{pct(hi)}"
    return f"{fmt.num(lo)}–{fmt.num(hi)}"


@dataclass(frozen=True)
class CellValue:
    """One cell as a figure draws it: its value, 95% interval and texts.

    Built by `cell_value`. Values are in percent for a rate (unrounded, so a
    mark sits at exactly k of n) and in the measure's units for an average.

    Parameters
    ----------
    value : float
        The plotted value.
    lo, hi : float
        Its 95% interval: Wilson's for a rate, Student's t for an average
        (clipped to the measure's bounds).
    label : str
        The value as drawn beside its mark, e.g. ``52%``, ``0.383``.
    size : str
        Its sample, e.g. ``104 of 200``, ``n 40, SD 0.045`` (`size_text`).
    count : str
        Its sample in brief, e.g. ``104 of 200``, ``n 40``.
    fmt : MeasureFmt
        The measure's format, for the interval's text.
    """

    value: float
    lo: float
    hi: float
    label: str
    size: str
    count: str
    fmt: MeasureFmt

    def detail(self, what: str = "", each: bool = False) -> str:
        """The value with its sample and interval, as a hover tip gives it.

        Parameters
        ----------
        what : str
            Words naming what the value counts, put after it (the split
            figure's behaviour, "52% sandbagged (…)").
        each : bool
            Give a rate's "%" on both interval ends (see `interval_text`).

        Returns
        -------
        str
            e.g. ``52% (104 of 200; 95% interval 45–59%)``, ``0.383 (n 40,
            SD 0.045; 95% interval 0.369–0.397)``.
        """
        named = f"{self.label} {what}" if what else self.label
        return f"{named} ({self.size}; 95% interval {interval_text(self.lo, self.hi, self.fmt, each)})"

    @property
    def spoken(self) -> str:
        """The value with its sample in brief, e.g. ``52% (104 of 200)``, ``0.383 (n 40)``."""
        return f"{self.label} ({self.count})"


def cell_value(cell, fmt: MeasureFmt = RATE_FMT) -> CellValue | None:
    """What a figure draws for one cell, a rate or an average.

    Parameters
    ----------
    cell : Rate, Mean or None
        The cell; None where the condition was not measured.
    fmt : MeasureFmt
        The measure's format; an average's is needed for its precision and
        bounds, a rate is always in percent.

    Returns
    -------
    CellValue or None
        e.g. for ``Rate(104, 200)`` the value 52.0, interval about 45.1 to
        58.8 and label ``52%``; None for a missing cell or one with no episodes.
    """
    if cell is None or not cell.n:
        return None
    if isinstance(cell, Mean):
        lo, hi = (fmt.clip(v) for v in cell.ci95)
        return CellValue(cell.mean, lo, hi, fmt.num(cell.mean), size_text(cell, fmt), f"n {cell.n}", fmt)
    p = 100 * cell.k / cell.n
    lo, hi = (100 * v for v in wilson(cell.k, cell.n))
    # The kit's pct never rounds a rate short of the scale's ends to 0% or 100%.
    return CellValue(p, lo, hi, pct(p), size_text(cell, RATE_FMT), f"{cell.k} of {cell.n}", RATE_FMT)


def value_diff(a, b) -> tuple[float, float, float]:
    """Difference of two measurements (first minus second) with its 95% interval.

    Parameters
    ----------
    a, b : Rate or Mean
        The edit's and the comparator's measurement, both of one kind.

    Returns
    -------
    tuple[float, float, float]
        ``(difference, lower, upper)``: in points for rates (Newcombe's
        interval, `diff_ci`), in the measure's units for averages (Welch's
        t interval, `mean_diff_ci`).
    """
    if isinstance(a, Mean):
        return mean_diff_ci(a, b)
    return diff_ci(a.k, a.n, b.k, b.n)


def mean_diff_ci(a, b) -> tuple[float, float, float]:
    """Difference of two averages (first minus second) with Welch's 95% t interval.

    Sampling noise only, like the rates' Newcombe interval: Welch rather
    than a pooled t because an edit can change the episodes' spread too.

    Parameters
    ----------
    a, b : Mean
        The edit's and the comparator's averages.

    Returns
    -------
    tuple[float, float, float]
        ``(difference, lower, upper)`` in the measure's units; the interval
        collapses to the difference when neither average has spread (or two
        episodes) to estimate it from.
    """
    d = a.mean - b.mean
    # A side with fewer than two episodes has no SD to estimate, so it adds no variance.
    parts = [(m.sd**2 / m.n, m.n - 1) for m in (a, b) if m.n >= 2]
    var = sum(v for v, _ in parts)
    if var <= 0:
        return d, d, d
    df = var**2 / sum(v**2 / k for v, k in parts if v > 0)
    half = t975(max(1, math.floor(df))) * math.sqrt(var)
    return d, d - half, d + half


# --- statistics ------------------------------------------------------------------
# (``wilson``, the Wilson interval, lives in ``_report_data``, so the figures
# and the tables share one copy and one z.)


def diff_ci(k1: int, n1: int, k0: int, n0: int) -> tuple[float, float, float]:
    """Difference of two rates (first minus second) with Newcombe's 95% interval.

    Newcombe's hybrid score method (method 10 in Newcombe 1998) combines the
    two Wilson intervals; unlike the normal approximation it stays sensible
    near 0% and 100% and with small samples, which the report's rates often
    are.

    Parameters
    ----------
    k1, n1 : int
        The edit's count and total.
    k0, n0 : int
        The comparator's count and total.

    Returns
    -------
    tuple[float, float, float]
        ``(difference, lower, upper)`` in percentage points, e.g.
        ``(-61.6, -72.0, -48.9)``.
    """
    p1, p0 = k1 / n1, k0 / n0
    l1, u1 = wilson(k1, n1)
    l0, u0 = wilson(k0, n0)
    d = p1 - p0
    lo = d - math.sqrt((p1 - l1) ** 2 + (u0 - p0) ** 2)
    hi = d + math.sqrt((u1 - p1) ** 2 + (p0 - l0) ** 2)
    return (100 * d, 100 * lo, 100 * hi)
