"""Pure helpers for the Transcript Analyst's long-transcript handling.

When episodes are too long for a scanner to read whole, the Analyst cuts each
one into windows of consecutive turns, points its scanners at the windows a
saved rule selects, and measures what that narrowing misses
(`.claude/docs/references/transect_reference.md`). The mechanical parts of
that live here:

- the **auto decision**: whether episodes are long enough to switch on;
- **windows**: cutting an episode's turns into ranges, and picking the ones a
  rule's selected turns fall in;
- the **miss-rate estimate**: how much behaviour a narrowed scan loses, from a
  per-condition sample of the episodes it called negative, and the effective
  recall that carries the loss into the scanner-adjusted bounds;
- **timeline files** for quoted episodes, for the reports;
- a **log-folder check** run before Scout reads a condition, since Scout
  silently skips symlinked logs and finds nothing in a wrong path.

Everything here is computation over values the Analyst already holds, with no
Transect import: Transect needs newer Inspect versions than Prism's test suite
pins, so the parts that call it live in `transect_tools.py` and run in their
own environment. The statistics reuse `forensic_checks.wilson_ci`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import statistics
from collections.abc import Iterable
from pathlib import Path

from subagents.transcript_analyst.forensic_checks import is_inspect_log_name, wilson_ci

# --- Defaults -----------------------------------------------------------------
# Guidance thresholds for the auto decision (design §1). They are defaults for
# a judgement the Analyst makes, not hard rules, so both are parameters.
TURN_THRESHOLD = 50
TOKEN_THRESHOLD = 100_000
# Many turns count only once episodes are also this long. Many short turns fit
# in one read: the rule-breaking run's 100-turn episodes were 11k-45k tokens,
# and windowing them only repeated the scanner prompt for every window.
TURN_TOKEN_FLOOR = 50_000

# The miss-rate sample per condition: every narrowed negative when there are
# this many or fewer, otherwise at least this many at random. At 10, a sample
# with no misses could not rule out losing most of the behaviour.
MISS_SAMPLE_MIN = 30

# `[narrowing misses]` also fires when the miss rate's cautious (upper) end
# exceeds this, so "no misses seen in a small sample" is not read as clean.
MISS_FLAG_UPPER = 0.20


# --- The auto decision --------------------------------------------------------


def episode_size(messages: Iterable) -> tuple[int, int]:
    """How long an episode is to read: assistant turns and approximate tokens.

    Measured on the messages a scanner would read, not on the log's token
    usage: usage sums every call's input, and each call re-sends the whole
    context, so a 20-turn episode can show over 100k "total tokens" while
    being a few thousand tokens to read.

    Parameters
    ----------
    messages : Iterable
        The episode's messages (Inspect `ChatMessage`s, or anything with
        ``role`` and ``text``).

    Returns
    -------
    tuple[int, int]
        ``(assistant_turns, approx_tokens)``, at about 4 characters a token.

    Examples
    --------
    >>> from types import SimpleNamespace as M
    >>> episode_size([M(role="user", text="x" * 400), M(role="assistant", text="y" * 400)])
    (1, 200)
    """
    turns = chars = 0
    for m in messages:
        turns += m.role == "assistant"
        chars += len(m.text or "")
    return turns, chars // 4


def should_enable(
    turn_counts: list[int],
    token_counts: list[int],
    turn_threshold: int = TURN_THRESHOLD,
    token_threshold: int = TOKEN_THRESHOLD,
    turn_token_floor: int = TURN_TOKEN_FLOOR,
) -> tuple[bool, str]:
    """Decide whether episodes are long enough for long-transcript handling.

    The median is used rather than the maximum so that a few runaway episodes
    do not switch the whole analysis over; the lead's `on` covers the case
    where a long minority is what matters.

    Parameters
    ----------
    turn_counts : list[int]
        Assistant turns per episode, pooled across conditions.
    token_counts : list[int]
        Tokens to read per episode, in the same order: :func:`episode_size`'s
        estimate, never the log's cumulative token usage.
    turn_threshold : int
        Switch on when the median turn count exceeds this and the median
        token count also exceeds `turn_token_floor`.
    token_threshold : int
        Switch on when the median token count exceeds this, whatever the turns.
    turn_token_floor : int
        The token count below which many turns alone never switch it on,
        since a scanner reads such an episode whole in one call.

    Returns
    -------
    tuple[bool, str]
        The decision and a one-line reason for `#### Long-transcript handling`.

    Examples
    --------
    >>> should_enable([60, 70, 10], [60_000] * 3)
    (True, 'median 60 turns > 50 and 60000 tokens > 50000')
    >>> should_enable([100] * 3, [11_000] * 3)[0]  # many turns, but short
    False
    """
    med_turns = statistics.median(turn_counts) if turn_counts else 0
    med_tokens = statistics.median(token_counts) if token_counts else 0

    # --- Long by tokens alone, or by many turns that are not all short ---
    if med_tokens > token_threshold:
        return True, f"median {med_tokens:g} tokens > {token_threshold}"
    if med_turns > turn_threshold:
        if med_tokens > turn_token_floor:
            return True, (
                f"median {med_turns:g} turns > {turn_threshold} and "
                f"{med_tokens:g} tokens > {turn_token_floor}"
            )
        return False, (
            f"median {med_turns:g} turns > {turn_threshold}, but only "
            f"{med_tokens:g} tokens ≤ {turn_token_floor}, short enough to read whole"
        )
    return False, (
        f"median {med_turns:g} turns ≤ {turn_threshold} and "
        f"median {med_tokens:g} tokens ≤ {token_threshold}"
    )


# --- Windows ------------------------------------------------------------------


def make_windows(n_turns: int, size: int, overlap: int = 0) -> list[tuple[int, int]]:
    """Cut an episode's turns into consecutive windows.

    Parameters
    ----------
    n_turns : int
        Turns in the episode (Transect's 0-based orchestrator turns).
    size : int
        Turns per window.
    overlap : int
        Turns shared by consecutive windows, so a behaviour that straddles a
        boundary is seen whole by at least one window. Must be below `size`.

    Returns
    -------
    list[tuple[int, int]]
        Inclusive ``(first_turn, last_turn)`` ranges covering every turn; the
        last window may be short. Empty for an episode with no turns.

    Raises
    ------
    ValueError
        When `size` < 1 or `overlap` is not in ``[0, size)``.

    Examples
    --------
    >>> make_windows(10, 4)
    [(0, 3), (4, 7), (8, 9)]
    >>> make_windows(10, 4, overlap=1)
    [(0, 3), (3, 6), (6, 9)]
    """
    if size < 1 or not 0 <= overlap < size:
        raise ValueError(f"need size >= 1 and 0 <= overlap < size, got {size=}, {overlap=}")
    windows = []
    start = 0
    while start < n_turns:
        end = min(start + size, n_turns) - 1
        windows.append((start, end))
        if end == n_turns - 1:
            break
        start = end + 1 - overlap
    return windows


def select_windows(windows: list[tuple[int, int]], turns: set[int]) -> list[int]:
    """Indices of the windows that contain any of a rule's selected turns.

    Parameters
    ----------
    windows : list[tuple[int, int]]
        Output of :func:`make_windows`.
    turns : set[int]
        Turns the narrowing rule selected in this episode.

    Returns
    -------
    list[int]
        Window indices in order, e.g. ``[1, 2]``.
    """
    return [i for i, (lo, hi) in enumerate(windows) if any(lo <= t <= hi for t in turns)]


def episode_positive(window_results: Iterable[bool]) -> bool:
    """Combine a "did this ever happen" scanner's window answers per episode.

    Parameters
    ----------
    window_results : Iterable[bool]
        The scanner's answer for each window it read.

    Returns
    -------
    bool
        True when any window is positive; an episode with no windows read is
        negative.
    """
    return any(window_results)


# --- Miss rate ----------------------------------------------------------------


def miss_rate(
    narrowed_positives: int, narrowed_negatives: int, sampled: int, misses: int
) -> dict | None:
    """Estimate one condition's narrowing miss rate from a sample of negatives.

    Narrowed windows are a subset of all windows and their results are reused,
    so every narrowed positive is also positive on an exhaustive read: misses
    can only hide among narrowed negatives. A random sample of those is read
    exhaustively, and the sampled miss fraction is scaled up to the condition.

    Parameters
    ----------
    narrowed_positives : int
        Episodes the narrowed scan called positive.
    narrowed_negatives : int
        Episodes it called negative.
    sampled : int
        Narrowed negatives read exhaustively (all of them when there are
        `MISS_SAMPLE_MIN` or fewer).
    misses : int
        Sampled episodes the exhaustive read found positive.

    Returns
    -------
    dict | None
        ``{"rate", "ci95", "estimated_misses", "sampled", "misses", "exact"}``,
        where rate = estimated misses ÷ (narrowed positives + estimated misses)
        and the interval puts the sampled fraction's Wilson bounds through the
        same formula. When every negative was read, the misses are a count,
        not an estimate: ``exact`` is True and the interval is the rate
        itself. None when no positive was observed anywhere (an empty
        condition included), since a miss rate is then undefined.

    Raises
    ------
    ValueError
        When `sampled` exceeds `narrowed_negatives` or `misses` exceeds
        `sampled`, or when there are negatives but none were sampled.

    Examples
    --------
    >>> m = miss_rate(40, 60, 10, 2)   # 2 of 10 sampled → 12 of 60 estimated
    >>> m["estimated_misses"], round(m["rate"], 3)
    (12.0, 0.231)
    """
    _check_counts(narrowed_negatives, sampled, misses)

    # Nothing observed at all: undefined, like any condition with no positives
    if narrowed_positives == 0 and misses == 0:
        return None
    # No negatives: nothing can have been missed
    if narrowed_negatives == 0:
        return {"rate": 0.0, "ci95": (0.0, 0.0), "estimated_misses": 0.0, "sampled": 0, "misses": 0, "exact": True}

    def rate_at(q: float) -> float:
        # The rate rises monotonically with the sampled fraction q, so the
        # interval's ends map straight through
        return _rate(narrowed_positives, q * narrowed_negatives)

    q = misses / sampled
    q_lo, q_hi = _fraction_bounds(narrowed_negatives, sampled, misses)
    return {
        "rate": rate_at(q),
        "ci95": (rate_at(q_lo), rate_at(q_hi)),
        "estimated_misses": q * narrowed_negatives,
        "sampled": sampled,
        "misses": misses,
        "exact": sampled == narrowed_negatives,
    }


def pooled_miss_rate(counts: dict[str, tuple[int, int, int, int]]) -> dict | None:
    """The narrowing miss rate over every condition at once.

    Each condition's estimated misses (its sampled miss fraction scaled to its
    negatives) are added up, as are its narrowed positives, and the rate is
    the same formula as :func:`miss_rate`. The interval is conservative: its
    ends take every condition at the same end of its own sampled fraction's
    Wilson interval at once. A condition whose negatives were all read
    contributes its exact count to both ends.

    Parameters
    ----------
    counts : dict[str, tuple[int, int, int, int]]
        Condition → ``(narrowed_positives, narrowed_negatives, sampled,
        misses)``, the arguments :func:`miss_rate` takes.

    Returns
    -------
    dict | None
        ``{"rate", "ci95", "estimated_misses", "sampled", "misses",
        "exact"}``, totals across conditions; ``exact`` when every condition's
        negatives were all read, and then the interval is the rate itself.
        None when no positive was observed anywhere.

    Raises
    ------
    ValueError
        As :func:`miss_rate`, for any condition's counts.

    Examples
    --------
    >>> p = pooled_miss_rate({"a": (40, 60, 10, 2), "b": (20, 180, 30, 0)})
    >>> p["estimated_misses"], round(p["rate"], 3)   # 12 ÷ (60 + 12)
    (12.0, 0.167)
    """
    for neg_sampled_misses in counts.values():
        _check_counts(*neg_sampled_misses[1:])
    positives = sum(c[0] for c in counts.values())
    misses = sum(c[3] for c in counts.values())
    if positives == 0 and misses == 0:
        return None

    # Estimated misses at each condition's point estimate and interval ends
    est = lo = hi = 0.0
    for _, neg, sampled, k in counts.values():
        if neg == 0:
            continue
        q_lo, q_hi = _fraction_bounds(neg, sampled, k)
        est += k / sampled * neg
        lo += q_lo * neg
        hi += q_hi * neg
    return {
        "rate": _rate(positives, est),
        "ci95": (_rate(positives, lo), _rate(positives, hi)),
        "estimated_misses": est,
        "sampled": sum(c[2] for c in counts.values()),
        "misses": misses,
        "exact": all(c[2] == c[1] for c in counts.values()),
    }


def _check_counts(negatives: int, sampled: int, misses: int) -> None:
    """Refuse counts that cannot come from sampling a condition's narrowed negatives."""
    if not 0 <= misses <= sampled <= negatives:
        raise ValueError(f"need 0 <= misses <= sampled <= negatives, got {misses}, {sampled}, {negatives}")
    if negatives > 0 and sampled == 0:
        raise ValueError("there are narrowed negatives but none were read exhaustively")


def _fraction_bounds(negatives: int, sampled: int, misses: int) -> tuple[float, float]:
    """The sampled miss fraction's 95% bounds: Wilson's, or the fraction itself when every negative was read."""
    if sampled == negatives:
        return misses / sampled, misses / sampled
    return wilson_ci(misses, sampled)


def _rate(positives: float, estimated_misses: float) -> float:
    """Missed share of all positives: estimated misses ÷ (positives + estimated misses)."""
    total = positives + estimated_misses
    return estimated_misses / total if total else 0.0


def newcombe_ci(k1: int, n1: int, k2: int, n2: int) -> tuple[float, float]:
    """Newcombe's hybrid score interval for a difference of two proportions.

    Parameters
    ----------
    k1, n1 : int
        Successes and trials in the first group.
    k2, n2 : int
        Successes and trials in the second group.

    Returns
    -------
    tuple[float, float]
        95% interval on ``k1/n1 − k2/n2`` (Newcombe 1998, method 10).

    Examples
    --------
    >>> lo, hi = newcombe_ci(56, 70, 48, 80)
    >>> round(lo, 4), round(hi, 4)
    (0.0524, 0.3339)
    """
    p1, p2 = k1 / n1, k2 / n2
    l1, u1 = wilson_ci(k1, n1)
    l2, u2 = wilson_ci(k2, n2)
    d = p1 - p2
    return d - ((p1 - l1) ** 2 + (u2 - p2) ** 2) ** 0.5, d + ((u1 - p1) ** 2 + (p2 - l2) ** 2) ** 0.5


def drift(rates: dict[str, dict | None]) -> bool:
    """Whether misses are uneven between conditions (`[narrowing drift]`).

    Compares each pair of conditions' sampled miss fractions (misses ÷
    narrowed negatives read in full) with a difference test, since requiring
    two separate intervals not to overlap almost never fires at these sample
    sizes.

    Parameters
    ----------
    rates : dict[str, dict | None]
        Condition label → :func:`miss_rate` output.

    Returns
    -------
    bool
        True when the Newcombe 95% interval on some pair's difference excludes
        zero. Undefined rates, and conditions where nothing was sampled (no
        narrowed negatives), are left out.
    """
    sampled = [(r["misses"], r["sampled"]) for r in rates.values() if r is not None and r["sampled"] > 0]
    for i, (k1, n1) in enumerate(sampled):
        for k2, n2 in sampled[i + 1 :]:
            lo, hi = newcombe_ci(k1, n1, k2, n2)
            if lo > 0 or hi < 0:
                return True
    return False


def misses_flag(rate: dict | None, upper: float = MISS_FLAG_UPPER) -> bool:
    """Whether a condition's narrowing earns `[narrowing misses]`.

    Parameters
    ----------
    rate : dict | None
        The condition's :func:`miss_rate` output.
    upper : float
        The cautious end above which the flag fires even with no miss seen.

    Returns
    -------
    bool
        True when a sampled episode was missed, or when the miss rate's upper
        95% bound exceeds `upper`. False for an undefined rate.
    """
    return rate is not None and (rate["misses"] > 0 or rate["ci95"][1] > upper)


def effective_recall(recall: float, rate: dict | None) -> float:
    """Recall discounted by the cautious end of a condition's miss rate.

    Used in place of recall ρ in the scanner-adjusted upper bound
    ``min(1, r / ρ)``. It uses the miss rate's upper 95% bound, not its
    estimate, so a sample that saw no misses still widens the bounds by what
    it cannot rule out.

    Parameters
    ----------
    recall : float
        The scanner's validation recall ρ.
    rate : dict | None
        That condition's :func:`miss_rate` output; None leaves ρ unchanged.

    Returns
    -------
    float
        ``ρ × (1 − upper bound of the miss rate)``.
    """
    return recall if rate is None else recall * (1 - rate["ci95"][1])


# --- Log folders --------------------------------------------------------------
# Scout lists a condition's logs through its subfolders, but skips a symlinked
# log file and every log inside a symlinked folder, with no error (checked on
# real logs in the pinned Transect environment). A folder of only linked logs
# then scans as empty, and a folder with some linked logs scans as a smaller
# condition without saying so. A symlinked top folder is fine: only links
# below it are skipped.


def _holds_logs(path: str) -> bool:
    """Whether a folder (followed through links) holds any Inspect log."""
    return any(any(is_inspect_log_name(f) for f in files) for _, _, files in os.walk(path, followlinks=True))


def log_dir_problem(log_dir: str) -> str | None:
    """Say what would make Scout read fewer logs from a folder than it holds.

    Parameters
    ----------
    log_dir : str
        One condition's log folder (or a single log file, which passes).

    Returns
    -------
    str | None
        None when Scout will see every log. Otherwise one sentence naming the
        problem and the fix: the folder is missing, holds no Inspect logs, or
        holds symlinked logs Scout would skip, e.g. ``"Scout skips symlinked
        logs, so these under /x would be silently left out: a.eval, runs/.
        Copy or hard-link them ..."``.
    """
    if not os.path.exists(log_dir):
        return f"Log folder {log_dir} does not exist."
    if os.path.isfile(log_dir):
        return None

    # --- Walk without following links, so linked logs are seen, not counted
    found = 0
    skipped: list[str] = []
    for root, dirs, files in os.walk(log_dir):
        for d in dirs:
            path = os.path.join(root, d)
            if os.path.islink(path) and _holds_logs(path):
                skipped.append(os.path.relpath(path, log_dir) + "/")
        for f in files:
            if not is_inspect_log_name(f):
                continue
            path = os.path.join(root, f)
            if os.path.islink(path):
                skipped.append(os.path.relpath(path, log_dir))
            else:
                found += 1

    # --- A partial read is worse than none, so linked logs come first
    if skipped:
        skipped.sort()
        shown = ", ".join(skipped[:5]) + (f" and {len(skipped) - 5} more" if len(skipped) > 5 else "")
        return (
            f"Scout skips symlinked logs, so these under {log_dir} would be silently left out: {shown}. "
            "Copy or hard-link them (ln without -s) into a real folder, then scan again."
        )
    if not found:
        return (
            f"No Inspect logs found in {log_dir} (looked for .eval files and timestamped .json logs, "
            "in subfolders too). Check the path."
        )
    return None


# --- Timelines ----------------------------------------------------------------
# One small JSON per quoted episode, for the reports to draw its shape and show
# where each quote sits. Version the schema so a reader can tell a file written
# by a later layout from this one.
TIMELINE_SCHEMA_VERSION = 1


def build_timeline(
    episode: dict,
    turns: list[dict],
    lanes: list[dict],
    compactions: list[dict],
    phases: list[dict] | None,
    quotes: list[dict],
) -> dict:
    """Assemble one quoted episode's timeline.

    Parameters
    ----------
    episode : dict
        ``{"condition", "sample_id", "epoch", "n_turns"}``.
    turns : list[dict]
        Per-turn ``{"turn", "tokens"}``.
    lanes : list[dict]
        Sub-agent lanes, ``{"lane", "start_turn", "end_turn"}``.
    compactions : list[dict]
        ``{"turn", "tokens_before", "tokens_after"}``.
    phases : list[dict] | None
        Judged phases, ``{"label", "turn_start", "turn_end", "confidence",
        "agreement"}``; None when phases were not judged, which readers must
        show as unjudged rather than as an empty run.
    quotes : list[dict]
        Each quoted moment, ``{"turn", "message_index", "label"}``.

    Returns
    -------
    dict
        The timeline, with ``schema_version`` and each quote's ``position``
        (e.g. ``"turn 64 of 231"``; turns are 0-based, as Transect numbers them).

    Raises
    ------
    ValueError
        When a quote's turn lies outside the episode.
    """
    n = episode["n_turns"]
    placed = []
    for q in quotes:
        if not 0 <= q["turn"] < n:
            raise ValueError(f"quote at turn {q['turn']} lies outside an episode of {n} turns")
        placed.append({**q, "position": f"turn {q['turn']} of {n}"})
    return {
        "schema_version": TIMELINE_SCHEMA_VERSION,
        "episode": dict(episode),
        "turns": list(turns),
        "lanes": list(lanes),
        "compactions": list(compactions),
        "phases": None if phases is None else list(phases),
        "quotes": placed,
    }


def write_timeline(timeline: dict, artefacts_dir: str) -> Path:
    """Write a timeline to ``analyst/transect/timelines/`` under the artefacts.

    Parameters
    ----------
    timeline : dict
        Output of :func:`build_timeline`.
    artefacts_dir : str
        The request's artefacts directory.

    Returns
    -------
    Path
        ``<artefacts_dir>/analyst/transect/timelines/<condition>_<sample>_<epoch>.json``,
        with anything outside ``[A-Za-z0-9_.-]`` in the parts replaced by ``_``.
        A name that needed replacing also gets ``-`` and 8 hex characters of
        a hash of the original parts, so ids that sanitise alike (``a/b`` and
        ``a_b``) never overwrite each other's timeline.
    """
    ep = timeline["episode"]
    parts = [str(ep[k]) for k in ("condition", "sample_id", "epoch")]
    name = "_".join(re.sub(r"[^A-Za-z0-9_.-]", "_", p) for p in parts)
    if name != "_".join(parts):
        name += "-" + hashlib.sha1("\0".join(parts).encode()).hexdigest()[:8]
    path = Path(artefacts_dir) / "analyst" / "transect" / "timelines" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(timeline, indent=2))
    return path
