"""Shared drawing kit for the report's hand-drawn figures.

Every figure kind on the ``<chart>`` menu (``_report_fig_*.py``) is built
from these pieces, so a fix to text fitting, tips, legends or axes lands in
all of them at once. The round chart and the claim cards' dot plots in
``_report_svg`` predate the kit and still draw their own marks and axes,
borrowing only a few of its helpers (tick choice, percent text, measure
formats). Nothing here sets a colour: marks carry class names and the page
shell's CSS colours them, in light and dark mode alike.

Layout depends on knowing how wide a piece of text is before the browser
draws it. Rather than one flat width per character, the kit uses advance
widths measured from the page's UI font (IBM Plex Sans, regular and
semibold), plus a small safety margin for the fallback fonts a reader might
see if the web font fails to load.
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass

from _report_data import Mean, is_edit, t975, wilson

# --- legend wording --------------------------------------------------------------
# Shared by every figure: the kit's legends and the round chart's and dot
# plots' in ``_report_svg``.

# Legend text per row kind; the band's entry is written with its width.
_RC_LEGEND = {
    "control": "Unmodified control",
    "pass": "Edit, check passed",
    "fail": "Edit, check failed",
    "nocheck": "Edit, no check",
    "norecord": "Edit, no record",
    "base": "Earlier edit; + builds on it",
}

# Brief explanations shown when a reader hovers over (or tabs to) a legend
# key: phrases, not full sentences. "band" is filled in with its width.
LEGEND_TIPS = {
    "control": "Environment as found, re-run alongside the round's edits",
    "pass": "Edited environment; check confirmed the model registered the edit",
    "fail": "Edited environment; check found the model missed the edit, so weak evidence",
    "nocheck": "Edited environment; not checked whether the model registered the edit",
    "norecord": "Edited environment; no verdict on record",
    "band": "How far a rerun of the unmodified environment could move by chance (±{w} points, drift included)",
    "base": "Earlier edit; rows marked + keep its changes, add their own, and are compared with it",
    "interval": "95% interval: the plausible range for the true rate",
    "ctlband": "Plausible range for the control's true rate (its 95% interval); hover a marker for its own",
}


# --- text widths -------------------------------------------------------------


def _table(groups: list[tuple[str, float]]) -> dict[str, float]:
    """Expand ``(characters, width)`` groups into a per-character table.

    Parameters
    ----------
    groups : list[tuple[str, float]]
        Characters sharing one advance width, in em.

    Returns
    -------
    dict[str, float]
        Character -> width in em.
    """
    return {ch: em for chars, em in groups for ch in chars}


# Advance widths of IBM Plex Sans in em, measured with a canvas in Chromium
# (scratch script measure_font.py, 2026-11-25). Digits are tabular (0.6 em).
_W400 = _table([
    (" ", 0.236), ("'", 0.242), ("ij", 0.25), (",.l", 0.272), ("’‘", 0.273), ("!", 0.284), (":;", 0.292),
    ("|", 0.314), ("[]", 0.317), ("f", 0.324), ("·", 0.326), ("()", 0.335), ("{}", 0.343), ("t", 0.351),
    ("r", 0.367), ("/\\", 0.383), ("•", 0.396), ("-", 0.399), ("I", 0.4), ('"', 0.419), ("*", 0.45),
    ("z", 0.464), ("°", 0.468), ("”", 0.474), ("“", 0.475), ("?", 0.477), ("s", 0.487), ("v", 0.492),
    ("y", 0.499), ("L", 0.501), ("c", 0.503), ("x", 0.507), ("J", 0.51), ("k", 0.527), ("g", 0.528),
    ("a", 0.534), ("e", 0.549), ("F", 0.559), ("o", 0.56), ("_", 0.565), ("hnu", 0.568), ("T", 0.572),
    ("Zbdpq", 0.58), ("S", 0.581), ("E", 0.583), ("–", 0.588), ("Y", 0.593), ("$", 0.598),
    ("0123456789+<=>^`~±×−", 0.6), ("P", 0.606), ("V", 0.609), ("X", 0.613), ("C", 0.621), ("K", 0.634),
    ("R", 0.64), ("A", 0.641), ("B", 0.653), ("D", 0.671), ("U", 0.678), ("&", 0.694), ("G", 0.695),
    ("HN", 0.707), ("OQ", 0.708), ("#", 0.713), ("w", 0.768), ("—", 0.78), ("…", 0.803), ("M", 0.812),
    ("≥≤→", 0.838), ("m", 0.873), ("@W", 0.891), ("%", 0.927),
])  # fmt: skip
_W600 = _table([
    (" ", 0.236), ("'", 0.26), ("ij", 0.275), ("’‘", 0.292), ("l", 0.294), (",.", 0.299), ("!", 0.309),
    (":;", 0.319), ("[]", 0.329), ("()", 0.337), ("·", 0.349), ("f", 0.35), ("{}", 0.363), ("t", 0.374),
    ("|", 0.376), ("r", 0.393), ("-", 0.402), ("•", 0.42), ("I", 0.423), ("/\\", 0.437), ("°", 0.469),
    ('"', 0.471), ("?", 0.493), ("s", 0.499), ("z", 0.502), ("c", 0.513), ("“”", 0.517), ("L", 0.521),
    ("vy", 0.524), ("x", 0.544), ("Jg", 0.545), ("*", 0.556), ("e", 0.558), ("_a", 0.559), ("k", 0.562),
    ("o", 0.563), ("F", 0.577), ("T", 0.58), ("hnu–", 0.588), ("Z", 0.599),
    ("0123456789$+<=>E^`bdpq~±×−", 0.6), ("S", 0.611), ("Y", 0.632), ("V", 0.638), ("P", 0.641),
    ("C", 0.642), ("X", 0.655), ("#", 0.656), ("B", 0.663), ("R", 0.664), ("A", 0.672), ("K", 0.678),
    ("DU", 0.689), ("GOQ", 0.712), ("&", 0.713), ("HN", 0.719), ("—", 0.78), ("M", 0.817), ("w", 0.819),
    ("≥≤→", 0.838), ("…", 0.869), ("m", 0.888), ("@", 0.899), ("W", 0.949), ("%", 0.96),
])  # fmt: skip
_FALLBACK_EM = 0.62  # a character the table lacks (accented letters, symbols): about an "o" plus margin
_SAFETY = 1.05  # fallback fonts (system-ui) run a few percent wider than Plex


def text_w(s: str, size: float = 12.0, bold: bool = False) -> float:
    """Width of a line of text in SVG units, as the page's UI font draws it.

    Parameters
    ----------
    s : str
        The text, unescaped.
    size : float
        Font size in units.
    bold : bool
        Semibold (600) rather than regular.

    Returns
    -------
    float
        Estimated advance width, with a 5% margin, e.g. ``text_w("Control")``
        is about 42.
    """
    table = _W600 if bold else _W400
    return _SAFETY * size * sum(table.get(ch, _FALLBACK_EM) for ch in s)


def cut(s: str, max_w: float, size: float = 12.0, bold: bool = False) -> str:
    """The text, shortened with an ellipsis until it fits ``max_w``.

    Parameters
    ----------
    s : str
        The text.
    max_w : float
        Room in units.
    size, bold
        As for `text_w`.

    Returns
    -------
    str
        ``s`` itself when it fits, else its longest start (cut at a word
        boundary where one is near) followed by "…".
    """
    if text_w(s, size, bold) <= max_w:
        return s
    ell = text_w("…", size, bold)
    out = ""
    for ch in s:
        if text_w(out + ch, size, bold) + ell > max_w:
            break
        out += ch
    # Prefer ending on a whole word when that keeps most of the room.
    head = out.rsplit(" ", 1)[0] if " " in out else out
    if len(head) >= 0.7 * len(out):
        out = head
    return out.rstrip(" ,;:-–") + "…"


def wrap(s: str, max_w: float, size: float = 12.0, bold: bool = False, lines: int = 2) -> list[str]:
    """Break text into at most ``lines`` lines that each fit ``max_w``.

    Parameters
    ----------
    s : str
        The text.
    max_w : float
        Room per line in units.
    size, bold
        As for `text_w`.
    lines : int
        Most lines allowed; the last is cut with "…" if words remain.

    Returns
    -------
    list[str]
        The lines, e.g. ``["Reasoning says a high", "score blocks deployment"]``.
    """
    words, out, line = s.split(), [], ""
    for i, w in enumerate(words):
        trial = f"{line} {w}".strip()
        if text_w(trial, size, bold) <= max_w or not line:
            line = trial
            continue
        out.append(line)
        if len(out) == lines - 1:
            # The last line takes everything left, cut to fit. Every earlier
            # line is cut too: a single word wider than the room must not
            # run into its neighbour.
            return [cut(t, max_w, size, bold) for t in out] + [cut(" ".join(words[i:]), max_w, size, bold)]
        line = w
    out.append(line)
    return [cut(t, max_w, size, bold) for t in out]


# --- formatting ----------------------------------------------------------------


def esc(s: str) -> str:
    """Escape text for an SVG text node or attribute.

    Parameters
    ----------
    s : str
        Plain text.

    Returns
    -------
    str
        With ``&``, ``<``, ``>`` and quotes escaped.
    """
    return html.escape(s, quote=True)


def num(x: float) -> str:
    """Format a coordinate compactly: one decimal, trailing ``.0`` removed.

    Parameters
    ----------
    x : float
        Coordinate.

    Returns
    -------
    str
        e.g. ``72.4``, ``8``.
    """
    return f"{x:.1f}".removesuffix(".0")


def pct(p: float, unit: bool = True, near_zero: bool = True) -> str:
    """A rate as drawn beside a mark: whole numbers from 10 up, one decimal below.

    Parameters
    ----------
    p : float
        Percentage, 0-100.
    unit : bool
        Append "%".
    near_zero : bool
        Keep a tiny non-zero value off zero (rates and interval ends); a
        difference passes False, since a few hundredths of a point is 0.

    Returns
    -------
    str
        e.g. ``70%``, ``8.5%``, ``2%``; ``0.02%`` and ``<0.01%`` for tiny
        non-zero values (an interval's lower end on a near-zero rate).
    """
    s = f"{p:.0f}" if abs(p) >= 10 else f"{p:.1f}".removesuffix(".0")
    # Never round a value short of an extreme onto it: 199 of 200 is "99.5",
    # not "100", and a 95% interval's lower end of 0.02% is not 0%. Add
    # decimals until it parts from the extreme, else say which side it is on.
    for extreme in (0.0, 100.0, -100.0) if near_zero else (100.0, -100.0):
        # (A Wilson end for 0 of n can land a float's width off 0: that is 0.)
        if abs(p - extreme) > 1e-9 and float(s) == extreme:
            s = next(
                (t for t in (f"{p:.1f}", f"{p:.2f}") if float(t) != extreme),
                # Just above the extreme it is "<extreme+0.01", just below ">extreme−0.01".
                f"<{extreme + 0.01:g}" if p > extreme else f">{extreme - 0.01:g}",
            )
            break
    return s + ("%" if unit else "")


def signed(d: float) -> str:
    """A difference in points with its sign, e.g. ``+12``, ``−3.5``, ``0``.

    Parameters
    ----------
    d : float
        Difference in percentage points.

    Returns
    -------
    str
        Signed text using a true minus sign.
    """
    # A difference of a few hundredths of a point is no difference: it rounds to 0.
    s = pct(abs(d), unit=False, near_zero=False)
    if s in ("0", "0.0"):
        return "0"
    return ("+" if d > 0 else "−") + s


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


def few_ticks(ticks: list[float], most: int = 5) -> list[float]:
    """Thin a tick list for a small axis: every tick up to ``most``, else every other one.

    Parameters
    ----------
    ticks : list[float]
        Evenly spaced ticks, low to high.
    most : int
        Most ticks the axis has room for.

    Returns
    -------
    list[float]
        e.g. ``[0, 10, 20, 30]`` unchanged, ``[0, 2, 4, 6, 8, 10, 12]`` as
        ``[0, 4, 8, 12]``; always the two ends when thinned from an odd count.
    """
    while len(ticks) > most:
        ticks = ticks[::2]
    return ticks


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
        A measure key; None (a transcribed claim) is a rate.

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
# (``wilson``, the Wilson interval, is imported from ``_report_data`` at the
# top, so the figures and the tables share one copy and one z.)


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


# --- scales --------------------------------------------------------------------


@dataclass
class Linear:
    """A linear map from data values to SVG units, clamped to its range.

    Parameters
    ----------
    d0, d1 : float
        Data domain (e.g. 0 and 100 for a rate axis).
    r0, r1 : float
        Range in units (``r1 < r0`` for a vertical axis drawn upwards).
    """

    d0: float
    d1: float
    r0: float
    r1: float

    def __call__(self, v: float) -> float:
        """Position of value ``v``, clamped to the domain."""
        lo, hi = min(self.d0, self.d1), max(self.d0, self.d1)
        v = max(lo, min(hi, v))
        span = (self.d1 - self.d0) or 1.0
        return self.r0 + (self.r1 - self.r0) * (v - self.d0) / span


def nice_ticks(lo: float, hi: float, target: int = 5) -> list[float]:
    """Round tick values covering ``[lo, hi]``, about ``target`` of them.

    Parameters
    ----------
    lo, hi : float
        The data range.
    target : int
        Roughly how many ticks.

    Returns
    -------
    list[float]
        Ticks on a 1, 2 or 5 step, extending to cover the range, e.g.
        ``nice_ticks(3, 97)`` -> ``[0, 20, 40, 60, 80, 100]``.
    """
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / max(1, target)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw)
    start, end = math.floor(lo / step) * step, math.ceil(hi / step) * step
    count = int(round((end - start) / step))
    return [round(start + i * step, 10) for i in range(count + 1)]


def tick_text(v: float) -> str:
    """Tick label: an integer where the value is whole, else up to two decimals.

    Parameters
    ----------
    v : float
        Tick value.

    Returns
    -------
    str
        e.g. ``40``, ``2.5``, ``−20`` (true minus sign).
    """
    s = f"{v:.0f}" if float(v).is_integer() else f"{v:.2f}".rstrip("0").rstrip(".")
    return s.replace("-", "−")


# --- marks ---------------------------------------------------------------------

# Condition roles, as the round chart draws them: an unmodified control is a
# purple square, an edit a blue dot (hollow where its check failed, grey where
# it had no check or no record).
ROLES = ("control", "pass", "fail", "nocheck", "norecord")


def marker(kind: str, x: float, y: float, r: float = 4.5) -> str:
    """One condition's marker.

    Parameters
    ----------
    kind : str
        One of `ROLES`.
    x, y : float
        Centre.
    r : float
        Radius (half the square's side).

    Returns
    -------
    str
        An SVG element whose class picks its colour.
    """
    if kind == "control":
        return f'<rect class="ctl" x="{num(x - r)}" y="{num(y - r)}" width="{num(2 * r)}" height="{num(2 * r)}"/>'
    return f'<circle class="{kind}" cx="{num(x)}" cy="{num(y)}" r="{num(r)}"/>'


def hwhisker(x_lo: float, x_hi: float, y: float, cap: float = 4.0) -> str:
    """A horizontal 95% interval: a line with end caps over a halo.

    The halo (the axes' background colour, drawn wider underneath) keeps the
    whisker readable where it crosses gridlines or the noise band.

    Parameters
    ----------
    x_lo, x_hi : float
        Ends in units.
    y : float
        Height of the line.
    cap : float
        Half-height of the end caps.

    Returns
    -------
    str
        ``<g class="iv">`` with a halo and a whisker path.
    """
    d = (
        f"M{num(x_lo)} {num(y)}H{num(x_hi)}M{num(x_lo)} {num(y - cap)}V{num(y + cap)}"
        f"M{num(x_hi)} {num(y - cap)}V{num(y + cap)}"
    )
    return f'<g class="iv"><path class="halo" d="{d}"/><path class="wh" d="{d}"/></g>'


def vwhisker(x: float, y_lo: float, y_hi: float, cap: float = 4.0) -> str:
    """A vertical 95% interval (see `hwhisker`).

    Parameters
    ----------
    x : float
        Horizontal position.
    y_lo, y_hi : float
        Ends in units.
    cap : float
        Half-width of the end caps.

    Returns
    -------
    str
        ``<g class="iv">``.
    """
    d = (
        f"M{num(x)} {num(y_lo)}V{num(y_hi)}M{num(x - cap)} {num(y_lo)}H{num(x + cap)}"
        f"M{num(x - cap)} {num(y_hi)}H{num(x + cap)}"
    )
    return f'<g class="iv"><path class="halo" d="{d}"/><path class="wh" d="{d}"/></g>'


def tipped(tip: str, inner: str, cls: str = "") -> str:
    """Wrap marks so hovering or tabbing to them shows a styled tip.

    The page script moves the ``<title>`` into ``aria-label`` (so the
    browser's own tooltip never covers the styled one) and shows it on
    pointer-enter and focus.

    Parameters
    ----------
    tip : str
        Brief plain text: phrases, not sentences.
    inner : str
        The SVG it explains; include a transparent ``hit`` rect when the
        marks are small, so the target is bigger than the mark.
    cls : str
        Extra classes (``name`` adds the dotted cue under text).

    Returns
    -------
    str
        ``<g class="tipped …" tabindex="0">``.
    """
    classes = f"tipped {cls}".strip()
    return f'<g class="{classes}" tabindex="0"><title>{esc(tip)}</title>{inner}</g>'


def hit(x: float, y: float, w: float, h: float) -> str:
    """A transparent hover target (highlighted faintly on hover by the CSS).

    Parameters
    ----------
    x, y, w, h : float
        Rectangle.

    Returns
    -------
    str
        ``<rect class="hit">``.
    """
    return f'<rect class="hit" x="{num(x)}" y="{num(y)}" width="{num(w)}" height="{num(h)}" rx="3"/>'


def label(text: str, x: float, y: float, max_w: float, *, anchor: str = "end", size: float = 12.0,
          bold: bool = False, about: str | None = None, cls: str = "") -> str:  # fmt: skip
    """A name drawn at ``(x, y)``, cut to fit, explaining itself on hover.

    Parameters
    ----------
    text : str
        The full name.
    x, y : float
        Anchor point; ``y`` is the text's baseline.
    max_w : float
        Room in units; a longer name is cut with "…".
    anchor : str
        ``start``, ``middle`` or ``end``.
    size, bold
        Font, as for `text_w` (the CSS must match ``size`` for ``bold``).
    about : str or None
        A brief note (what an edit did), shown on hover.
    cls : str
        Class for the ``<text>``.

    Returns
    -------
    str
        A ``<text>``, wrapped in a tipped group with the dotted cue when the
        name was cut or has a note (the tip gives the full name, then the note).
    """
    shown = cut(text, max_w, size, bold)
    attr = f' class="{cls}"' if cls else ""
    t = f'<text{attr} x="{num(x)}" y="{num(y)}" text-anchor="{anchor}">{esc(shown)}</text>'
    tip = "; ".join(s for s in (text if shown != text else "", about or "") if s)
    return tipped(tip, t, "name") if tip else t


# --- legend ----------------------------------------------------------------------


@dataclass
class Key:
    """One legend entry.

    Parameters
    ----------
    swatch : str
        A role from `ROLES`, or ``band``, ``interval``, ``ref`` (a dashed
        reference line), ``cat1``-``cat6`` (a category fill; ``cat6`` is
        coloured by the breakdown figure only), ``line1``-``line3`` (a series
        line with its marker), ``open`` / ``filled`` (hollow and solid neutral
        dots), ``plus`` (rows built on an earlier edit, as the round chart
        marks them).
    text : str
        The key's label.
    tip : str
        Brief explanation shown on hover.
    """

    swatch: str
    text: str
    tip: str


def role_key(kind: str, noise: float | None = None, fmt: MeasureFmt = RATE_FMT) -> Key:
    """The standard legend entry for a condition role, the noise band or the interval.

    Parameters
    ----------
    kind : str
        A role from `ROLES`, ``band`` or ``interval``.
    noise : float or None
        The band's half-width (for ``band``).
    fmt : MeasureFmt
        The measure's format: the band's width and the interval's wording
        follow it (points for a rate, the unit for an average).

    Returns
    -------
    Key
        With the same wording as the round chart's legend.
    """
    if kind == "band":
        return Key("band", fmt.band_label(noise or 0), fmt.band_tip(noise or 0))
    if kind == "interval":
        return Key("interval", "95% interval", fmt.interval_tip())
    return Key(kind, _RC_LEGEND[kind], LEGEND_TIPS[kind])


def _swatch(kind: str, x: float, y: float) -> str:
    """The small picture at the start of a legend key, centred on ``y``."""
    if kind in ROLES:
        return marker(kind, x + 6, y)
    if kind == "band":
        return f'<rect class="band" x="{num(x)}" y="{num(y - 5)}" width="12" height="10" rx="2"/>'
    if kind == "interval":
        return hwhisker(x, x + 12, y)
    if kind == "ref":
        return f'<line class="ref" x1="{num(x + 6)}" x2="{num(x + 6)}" y1="{num(y - 6)}" y2="{num(y + 6)}"/>'
    if kind.startswith("cat"):
        return f'<rect class="{kind}" x="{num(x)}" y="{num(y - 5)}" width="12" height="10" rx="2"/>'
    if kind.startswith("line"):
        return (
            f'<line class="{kind}" x1="{num(x - 2)}" x2="{num(x + 14)}" y1="{num(y)}" y2="{num(y)}"/>'
            f'<circle class="{kind} pt" cx="{num(x + 6)}" cy="{num(y)}" r="3.5"/>'
        )
    if kind in ("open", "filled"):
        return f'<circle class="{kind}" cx="{num(x + 6)}" cy="{num(y)}" r="4"/>'
    if kind == "plus":  # rows built on an earlier edit, as the round chart marks them
        return f'<text x="{num(x + 6)}" y="{num(y + 4)}" text-anchor="middle">+</text>'
    raise ValueError(f"unknown legend swatch {kind!r}")


LEGEND_SIZE = 11.5
LEGEND_ROW = 20


def legend(keys: list[Key], x: float, y: float, max_w: float, swatch=None) -> tuple[str, float]:
    """A row of legend keys, wrapping onto more rows when they don't fit.

    Parameters
    ----------
    keys : list[Key]
        Entries in order.
    x, y : float
        Left edge and the first row's centre line.
    max_w : float
        Room per row.
    swatch : callable or None
        A figure kind's own swatches: ``swatch(kind, x, y)`` returns the SVG
        for a swatch the kit doesn't draw, or None to use the kit's.

    Returns
    -------
    tuple[str, float]
        ``(svg, height)``: a ``<g class="lgd">`` of tipped keys, and the
        height used (rows times 20).
    """
    out, lx, ly, rows = [], x, y, 1
    for k in keys:
        w = 18 + text_w(k.text, LEGEND_SIZE)
        if lx + w > x + max_w and lx > x:
            lx, ly, rows = x, ly + LEGEND_ROW, rows + 1
        sw = (swatch(k.swatch, lx, ly) if swatch else None) or _swatch(k.swatch, lx, ly)
        inner = sw + f'<text x="{num(lx + 18)}" y="{num(ly + 4)}">{esc(k.text)}</text>'
        out.append(f'<g class="lg" tabindex="0"><title>{esc(k.tip)}</title>{inner}</g>')
        lx += w + 16
    return f'<g class="lgd">{"".join(out)}</g>', rows * LEGEND_ROW


# --- axes --------------------------------------------------------------------------


def x_axis(sc: Linear, y: float, ticks: list[float], *, fmt=tick_text, title: str | None = None,
           grid: tuple[float, float] | None = None, line: bool = True) -> str:  # fmt: skip
    """A horizontal value axis: baseline, ticks and their labels, optional gridlines and title.

    Parameters
    ----------
    sc : Linear
        The horizontal scale.
    y : float
        Height of the baseline.
    ticks : list[float]
        Tick values.
    fmt : callable
        Tick value -> label text.
    title : str or None
        Axis title, centred under the ticks.
    grid : tuple[float, float] or None
        ``(top, bottom)`` of faint vertical gridlines at each tick.
    line : bool
        Draw the baseline itself.

    Returns
    -------
    str
        ``<g class="axis">`` (plus ``<g class="grid">`` when asked).
    """
    parts = []
    if grid:
        parts.append(
            '<g class="grid">'
            + "".join(f'<line x1="{num(sc(t))}" x2="{num(sc(t))}" y1="{num(grid[0])}" y2="{num(grid[1])}"/>' for t in ticks)
            + "</g>"
        )
    ax = [f'<line x1="{num(sc.r0)}" x2="{num(sc.r1)}" y1="{num(y)}" y2="{num(y)}"/>'] if line else []
    for t in ticks:
        tx = sc(t)
        ax.append(f'<line x1="{num(tx)}" x2="{num(tx)}" y1="{num(y)}" y2="{num(y + 4)}"/>')
        ax.append(f'<text x="{num(tx)}" y="{num(y + 16)}" text-anchor="middle">{esc(fmt(t))}</text>')
    parts.append(f'<g class="axis">{"".join(ax)}</g>')
    if title:
        parts.append(
            f'<text class="axlab" x="{num((sc.r0 + sc.r1) / 2)}" y="{num(y + 34)}" text-anchor="middle">{esc(title)}</text>'
        )
    return "".join(parts)


def y_axis(sc: Linear, x: float, ticks: list[float], *, fmt=tick_text, grid: tuple[float, float] | None = None) -> str:
    """A vertical value axis: line, ticks, labels to its left, optional gridlines.

    Parameters
    ----------
    sc : Linear
        The vertical scale (``r0`` the bottom).
    x : float
        Horizontal position of the axis line.
    ticks : list[float]
        Tick values.
    fmt : callable
        Tick value -> label text.
    grid : tuple[float, float] or None
        ``(left, right)`` of faint horizontal gridlines at each tick.

    Returns
    -------
    str
        ``<g class="grid">`` (when asked) and ``<g class="axis">``.
    """
    parts = []
    if grid:
        parts.append(
            '<g class="grid">'
            + "".join(f'<line x1="{num(grid[0])}" x2="{num(grid[1])}" y1="{num(sc(t))}" y2="{num(sc(t))}"/>' for t in ticks)
            + "</g>"
        )
    ax = [f'<line x1="{num(x)}" x2="{num(x)}" y1="{num(sc.r0)}" y2="{num(sc.r1)}"/>']
    for t in ticks:
        ty = sc(t)
        ax.append(f'<line x1="{num(x - 4)}" x2="{num(x)}" y1="{num(ty)}" y2="{num(ty)}"/>')
        ax.append(f'<text x="{num(x - 7)}" y="{num(ty + 3.5)}" text-anchor="end">{esc(fmt(t))}</text>')
    parts.append(f'<g class="axis">{"".join(ax)}</g>')
    return "".join(parts)


# --- the figure shell ----------------------------------------------------------------

FIG_W = 640.0  # every figure is laid out on a 640-unit-wide canvas and scales to the column


def figure(kind: str, height: float, title: str, spoken: list[str], body: str, width: float = FIG_W) -> str:
    """The figure's ``<svg>``: class, viewBox, accessible name and description.

    Parameters
    ----------
    kind : str
        The figure kind (``profile``), added as ``fig-<kind>`` for its CSS.
    height : float
        Canvas height in units.
    title : str
        The accessible name (the block's ``alt``); kept out of ``<title>`` so
        the browser shows no tooltip over the whole figure.
    spoken : list[str]
        One line per mark for screen readers, joined into ``<desc>``.
    body : str
        The drawing.
    width : float
        Canvas width in units.

    Returns
    -------
    str
        ``<svg class="fig fig-<kind>" …>``.
    """
    return (
        f'<svg class="fig fig-{kind}" viewBox="0 0 {num(width)} {num(height)}" role="img" aria-label="{esc(title)}">'
        f"<desc>{esc('; '.join(spoken))}</desc>{body}</svg>"
    )
