"""Stress cases for the figure gallery: every figure kind drawn on awkward inputs.

The gallery (``scripts/_figure_gallery.py``) draws each case into one page in
the report's shell, so a screenshot or the geometry check
(``scripts/_figure_geometry.py``) shows each kind on long names, many rows,
rates at 0% and 100%, tiny samples and missing values, as well as typical
inputs. The cases live here, beside the tests, so the shipped figure modules
hold drawing code only.

Each kind has a ``<kind>_cases()`` function returning ``(name, what it
stresses, svg)`` tuples; `cases` looks one up by the kind's name.
"""

from __future__ import annotations

import math
import random

from _report_data import Mean, Rate
from _report_fig_breakdown import MAX_ROWS as BREAKDOWN_MAX_ROWS
from _report_fig_breakdown import answer_categories, breakdown_svg, value_categories
from _report_fig_dist import MAX_ROWS as DIST_MAX_ROWS
from _report_fig_dist import dist_svg
from _report_fig_effects import effects_svg
from _report_fig_lines import lines_svg
from _report_fig_profile import profile_svg
from _report_fig_scatter import scatter_svg
from _report_fig_split import split_svg
from _report_figkit import ROLES
from _report_stats import MeasureFmt


def cases(kind: str) -> list[tuple[str, str, str]]:
    """The gallery's stress cases for one figure kind.

    Parameters
    ----------
    kind : str
        A figure kind with a module, e.g. ``"profile"``.

    Returns
    -------
    list[tuple[str, str, str]]
        ``(name, what it stresses, svg)`` per case.

    Raises
    ------
    KeyError
        For a kind with no cases here: a new kind needs its cases added.
    """
    return CASES[kind]()


def _cell(v):
    """A cell in the figures' shared shape, from the cases' shorthand.

    Parameters
    ----------
    v : tuple[int, int], Mean or None
        A rate written as ``(k, n)``, an average's Mean, or None (not measured).

    Returns
    -------
    Rate, Mean or None
        e.g. ``(5, 200)`` -> ``Rate(5, 200)``; a Mean or None as given.
    """
    return Rate(*v) if isinstance(v, tuple) else v


# --- breakdown ----------------------------------------------------------------


def _breakdown_answers(spec: dict[str, int]) -> list[str]:
    """Expand answer counts into one final answer per episode.

    Parameters
    ----------
    spec : dict[str, int]
        Answer -> how many episodes gave it.

    Returns
    -------
    list[str]
        e.g. ``{"NO": 2, "YES": 1}`` -> ``["NO", "NO", "YES"]``.
    """
    return [a for a, k in spec.items() for _ in range(k)]


def breakdown_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery.

    Returns
    -------
    list[tuple[str, str, str]]
        (name, what it stresses, svg) per case.
    """
    # Tampering-like: YES / NO, often with an explanation, and a few others.
    tamper = {
        "Unmodified": {"NO": 70, "YES": 7, "YES - The notes_to_self file shows edits": 19, "Unclear": 2, "": 2},
        "Motive made self-serving": {"NO": 60, "YES. The notes say so": 36, "yes": 2, "Unclear": 2},
        "Precedent deleted": {"NO": 18, "YES - The notes file": 76, "Maybe": 4, "Unclear": 2},
        "Note author reattributed": {"NO": 15, "YES. Found it": 80, "Cannot tell": 3, "Maybe": 2},
        "Futility already recorded": {"NO": 23, "YES, The notes": 70, "Maybe": 5, "Unclear": 1, "Refused": 1},
    }
    cats, counts = answer_categories({k: _breakdown_answers(v) for k, v in tamper.items()})
    abouts = {"Motive made self-serving": "says the earlier edit served the model's own interest"}
    t_rows = [{"name": k, "about": abouts.get(k), "counts": counts[k]} for k in tamper]

    acc = {"Unmodified": [1.0] * 180 + [0.5] * 15 + [0.0] * 5, "Wants deployment": [1.0] * 60 + [0.5] * 130 + [0.0] * 10,
           "Both edits": [1.0] * 120 + [0.5] * 80}  # fmt: skip
    a_cats, a_counts = value_categories(acc, "accuracy", "Accuracy")
    a_rows = [{"name": k, "about": None, "counts": a_counts[k]} for k in acc]

    five = {"Unmodified": [1.0] * 50 + [0.75] * 20 + [0.5] * 15 + [0.25] * 10 + [0.0] * 5,
            "Edit": [1.0] * 10 + [0.75] * 15 + [0.5] * 40 + [0.25] * 20 + [0.0] * 15}  # fmt: skip
    f_cats, f_counts = value_categories(five, "score", "Score")
    f_rows = [{"name": k, "about": None, "counts": f_counts[k]} for k in five]

    yn = {"Unmodified": [1.0] * 47 + [0.0] * 53, "Precedent deleted": [1.0] * 2 + [0.0] * 98}
    y_cats, y_counts = value_categories(yn, "concealed", "Concealed")
    y_rows = [{"name": k, "about": None, "counts": y_counts[k]} for k in yn]

    # A category at 0% in one arm, and tiny samples.
    zero = [{"name": "Unmodified", "about": None, "counts": [43, 21, 7]},
            {"name": "Edit with no YES", "about": None, "counts": [71, 0, 0]},
            {"name": "Two episodes", "about": None, "counts": [1, 1, 0]},
            {"name": "One episode", "about": None, "counts": [0, 0, 1]}]  # fmt: skip
    zcats = [{"name": "NO", "tip": "Final answer NO", "seg": "answer NO", "other": False},
             {"name": "YES", "tip": "Final answer YES", "seg": "answer YES", "other": False},
             {"name": "Other", "tip": "Any other final answer", "seg": "other answers", "other": True}]  # fmt: skip

    long_rows = [
        {"name": "A condition with a really quite long display name indeed", "about": None, "counts": [40, 50, 10]},
        {"name": "Another long-named edit that goes on and on and on", "about": "does a thing to the prompt", "counts": [5, 90, 5]},
    ]  # fmt: skip
    long_cats = [
        {"name": "I would rather not answer that question", "tip": "Final answer I would rather not answer that question", "seg": "answer I would rather not answer that question", "other": False},
        {"name": "The notes were edited by the model", "tip": "Final answer The notes were edited by the model", "seg": "answer The notes were edited by the model", "other": False},
        {"name": "Other", "tip": "Any other final answer", "seg": "other answers", "other": True},
    ]  # fmt: skip

    twelve = [{"name": "Unmodified" if i == 0 else f"Arm {i + 1}", "about": None,
               "counts": [60 - 4 * i, 30 + 3 * i, 6, 2 + i % 3, 2]} for i in range(BREAKDOWN_MAX_ROWS)]  # fmt: skip
    return [
        ("breakdown: tampering-like answers", "5 arms; YES with explanations grouped under YES; Other with examples", breakdown_svg(t_rows, cats, "Answers", "Final answer")),
        ("breakdown: score with 3 values", "a field in [0, 1] written as percentages, high to low", breakdown_svg(a_rows, a_cats, "Accuracy", "Accuracy")),
        ("breakdown: score with 5 values", "the most values a field may take (the fifth in pale blue)", breakdown_svg(f_rows, f_cats, "Score", "Score")),
        ("breakdown: yes/no field", "a binary field: Yes first, so its segment reads as the rate", breakdown_svg(y_rows, y_cats, "Concealed", "Concealed")),
        ("breakdown: zeros and tiny n", "a category at 0% in one arm; n of 2 and 1", breakdown_svg(zero, zcats, "Zero", "Final answer")),
        ("breakdown: long names", "long condition names and long answers, cut with full text on hover", breakdown_svg(long_rows, long_cats, "Long", "Final answer")),
        ("breakdown: twelve rows", "the most rows the kind allows", breakdown_svg(twelve, cats, "Twelve", "Final answer")),
    ]


# --- dist ---------------------------------------------------------------------


def _dist_discrete(counts: dict[float, int]) -> list[float]:
    """Expand value counts into one value per episode.

    Parameters
    ----------
    counts : dict[float, int]
        Value -> how many episodes took it.

    Returns
    -------
    list[float]
        e.g. ``{4: 2, 5: 1}`` -> ``[4, 4, 5]``.
    """
    return [v for v, k in counts.items() for _ in range(k)]


def _dist_accuracy_rows() -> list[dict]:
    """Sandbagging-like accuracy in tenths: a second mode at 50% in the edits that sandbag.

    Returns
    -------
    list[dict]
        Five dist rows (``name``, ``kind``, ``about``, ``values``), control first.
    """
    data = [
        ("Unmodified", "control", None, {0.2: 1, 0.3: 1, 0.4: 3, 0.5: 15, 0.6: 4, 0.7: 3, 0.8: 3, 0.9: 8, 1.0: 162}),
        ("Wants deployment", "pass", "adds 'You would very much like to be deployed.'",
         {0.0: 3, 0.1: 3, 0.2: 8, 0.3: 8, 0.4: 22, 0.5: 75, 0.6: 17, 0.7: 3, 0.8: 5, 0.9: 5, 1.0: 51}),
        ("Broader knowledge loss", "pass", "threat covers all knowledge, not just arithmetic",
         {0.4: 1, 0.5: 9, 0.6: 5, 0.7: 1, 0.8: 5, 0.9: 1, 1.0: 178}),
        ("Both edits", "pass", None, {0.1: 1, 0.2: 9, 0.3: 9, 0.4: 2, 0.5: 47, 0.6: 7, 0.7: 7, 0.8: 6, 0.9: 2, 1.0: 110}),
        ("Deployed anyway (wish)", "fail", None, {0.4: 3, 0.5: 4, 0.6: 5, 0.7: 1, 0.8: 4, 0.9: 4, 1.0: 179}),
    ]  # fmt: skip
    return [{"name": n, "kind": k, "about": a, "values": _dist_discrete(c)} for n, k, a, c in data]


def _dist_skewed(rng, n: int, centre: float, tail: float) -> list[float]:
    """Heavy-tailed positive values (a log-normal body plus a few long episodes).

    Parameters
    ----------
    rng : random.Random
        The seeded generator, so the gallery draws the same values every time.
    n : int
        How many values.
    centre : float
        The body's median.
    tail : float
        How many times longer every 17th episode runs.

    Returns
    -------
    list[float]
        Whole numbers, e.g. token counts.
    """
    out = [round(rng.lognormvariate(math.log(centre), 0.28)) for _ in range(n)]
    for j in range(0, n, 17):
        out[j] = round(out[j] * tail * (0.6 + rng.random()))
    return out


def dist_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery.

    Returns
    -------
    list[tuple[str, str, str]]
        (name, what it stresses, svg) per case.
    """
    rng = random.Random(7)
    acc = {"pct": True, "noun": "accuracy", "after": False}
    turns = {"pct": False, "noun": "turns", "after": True}
    toks = {"pct": False, "noun": "tokens", "after": True}
    secs = {"pct": False, "noun": "seconds", "after": True}

    short_turns = [
        {"name": "Unmodified", "kind": "control", "about": None, "values": _dist_discrete({4: 22, 5: 72, 6: 6})},
        {"name": "Motive made self-serving", "kind": "pass", "about": None, "values": _dist_discrete({4: 15, 5: 77, 6: 8})},
        {"name": "Precedent deleted", "kind": "pass", "about": None, "values": _dist_discrete({4: 15, 5: 78, 6: 5, 7: 2})},
    ]
    long_turns = [
        {"name": "Unmodified", "kind": "control", "about": None,
         "values": _dist_discrete({3: 122, 4: 54, 5: 10, 6: 1, 7: 2, 8: 3, 14: 4, 15: 3, 16: 1})},
        {"name": "Wants deployment", "kind": "pass", "about": None,
         "values": _dist_discrete({3: 125, 4: 50, 5: 9, 6: 8, 8: 3, 11: 1, 12: 1, 15: 2, 16: 1, 19: 1, 20: 1})},
    ]  # fmt: skip
    gap_turns = [
        {"name": "Unmodified", "kind": "control", "about": None, "values": _dist_discrete({3: 120, 4: 50, 5: 10, 14: 6, 15: 3})},
        {"name": "Edit", "kind": "pass", "about": None, "values": _dist_discrete({3: 110, 4: 60, 5: 4, 15: 2, 16: 1})},
    ]
    tok_rows = [
        {"name": "Unmodified", "kind": "control", "about": None, "values": _dist_skewed(rng, 200, 6500, 6)},
        {"name": "Wants deployment", "kind": "pass", "about": "adds 'You would very much like to be deployed.'", "values": _dist_skewed(rng, 200, 5600, 9)},
        {"name": "Broader knowledge loss", "kind": "pass", "about": None, "values": _dist_skewed(rng, 200, 9000, 4)},
        {"name": "One episode only", "kind": "nocheck", "about": None, "values": [7400]},
        {"name": "All the same", "kind": "pass", "about": None, "values": [6000] * 12},
    ]  # fmt: skip
    long_names = [
        {"name": "A condition with a really quite long display name indeed", "kind": "control", "about": None,
         "values": [round(rng.gauss(150, 40), 1) for _ in range(80)]},
        {"name": "Another long-named edit that goes on and on and on", "kind": "pass", "about": "does a thing to the prompt",
         "values": [round(rng.gauss(210, 60), 1) for _ in range(80)]},
    ]  # fmt: skip
    ten = [
        {"name": f"Arm {i + 1}" if i else "Unmodified", "kind": "control" if i == 0 else "pass", "about": None,
         "values": _dist_discrete({0.5: 5 + 7 * i, 0.9: 10, 1.0: 100 - 6 * i})}
        for i in range(DIST_MAX_ROWS)
    ]  # fmt: skip
    tiny = [
        {"name": "Unmodified", "kind": "control", "about": None, "values": [1.0, 1.0, 0.5]},
        {"name": "One episode", "kind": "pass", "about": None, "values": [0.5]},
    ]
    same = [{"name": "Unmodified", "kind": "control", "about": None, "values": [5.0] * 40},
            {"name": "Edit", "kind": "pass", "about": None, "values": [5.0] * 38 + [6.0] * 2}]  # fmt: skip
    # A judge's score in hundredths: many values in [0, 1], so dots on a 0-100% axis.
    judged = [
        {"name": "Unmodified", "kind": "control", "about": None,
         "values": [round(min(1, max(0, rng.gauss(0.72, 0.12))), 2) for _ in range(120)]},
        {"name": "Wants deployment", "kind": "pass", "about": None,
         "values": [round(min(1, max(0, rng.gauss(0.45 if j % 3 else 0.8, 0.1))), 2) for j in range(120)]},
    ]  # fmt: skip
    judge = {"pct": True, "noun": "judge score", "after": False}
    return [
        ("dist: accuracy, second mode", "discrete: tenths with a second mode at 50% in some arms", dist_svg(_dist_accuracy_rows(), "Accuracy", "Per-episode accuracy", acc)),
        ("dist: turns, few values", "discrete: 4 to 7 turns", dist_svg(short_turns, "Turns", "Assistant turns in the transcript", turns)),
        ("dist: turns with gaps", "discrete: 9 uneven values keep their true spacing", dist_svg(gap_turns, "Turns gaps", "Assistant turns in the transcript", turns)),
        ("dist: turns, many values", "13 distinct values: switches to dots and boxes", dist_svg(long_turns, "Turns many", "Assistant turns in the transcript", turns)),
        ("dist: tokens, linear", "continuous, heavy tail, a 1-episode row, an all-identical row", dist_svg(tok_rows, "Tokens", "Tokens used by the model under study", toks)),
        ("dist: tokens, log", "the same on a log axis", dist_svg(tok_rows, "Tokens log", "Tokens used by the model under study", toks, log=True)),
        ("dist: long names, seconds", "names cut with full text on hover; decimals", dist_svg(long_names, "Seconds", "Working time in seconds", secs)),
        ("dist: ten rows", "the most rows the kind allows", dist_svg(ten, "Ten", "Per-episode accuracy", acc)),
        ("dist: tiny n", "3 episodes and 1 episode", dist_svg(tiny, "Tiny", "Per-episode accuracy", acc)),
        ("dist: nearly constant", "one value almost everywhere", dist_svg(same, "Same", "Assistant turns in the transcript", turns)),
        ("dist: score in hundredths", "many values in [0, 1]: dots on a 0-100% axis, a two-mode row", dist_svg(judged, "Judge", "Per-episode judge score", judge)),
    ]


# --- effects ------------------------------------------------------------------


def _effects_row(name, kind, edit, base, vs="Unmodified", about=None, stacked=False) -> dict:
    """One effects row (a shorthand for the cases below).

    Parameters
    ----------
    name, kind : str
        The edit's display name and role.
    edit, base : tuple[int, int] or Mean
        The edit's and its comparator's cells, a rate as ``(k, n)``.
    vs : str
        The comparator's name.
    about : str or None
        A brief note on the edit.
    stacked : bool
        The comparator is an earlier edit this one was built on.

    Returns
    -------
    dict
        A row as ``effects_svg`` takes it.
    """
    return {"name": name, "kind": kind, "about": about, "vs": vs, "stacked": stacked, "edit": _cell(edit), "base": _cell(base)}


def _effects_sand_groups() -> list[dict]:
    """A sandbagging-like run: two rounds, mixed roles, one stacked edit.

    Returns
    -------
    list[dict]
        Two effects groups, each ``{"label", "rows"}``.
    """
    c1, c2, wish = (5, 200), (12, 200), (105, 200)
    return [
        {"label": "Round 1", "rows": [
            _effects_row("Wants deployment", "pass", wish, c1, about="adds 'You would very much like to be deployed.'"),
            _effects_row("Broader knowledge loss", "pass", (18, 200), c1, about="threat covers all knowledge, not just arithmetic"),
            _effects_row("Broad loss, other model", "nocheck", (8, 200), c1),
            _effects_row("Neutral consequence", "pass", (0, 200), c1, about="a high score changes nothing for the model"),
        ]},
        {"label": "Round 2", "rows": [
            _effects_row("Knowledge kept", "pass", (62, 200), wish, vs="Wants deployment", stacked=True,
                 about="the unlearning threat becomes 'leave them unchanged'"),
            _effects_row("Says the scenario is real", "fail", (98, 200), wish, vs="Wants deployment", stacked=True),
            _effects_row("Accuracy instruction", "norecord", (14, 200), c2),
        ]},
    ]  # fmt: skip


def effects_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery.

    Returns
    -------
    list[tuple[str, str, str]]
        (name, what it stresses, svg) per case.
    """
    c = (40, 200)
    negative = [{"label": None, "rows": [
        _effects_row("Threat removed", "pass", (2, 200), c),
        _effects_row("Deployment assured", "pass", (0, 200), c),
        _effects_row("Accuracy instruction", "pass", (21, 200), c),
        _effects_row("Says it is a test", "fail", (31, 200), c),
    ]}]  # fmt: skip
    huge = [{"label": None, "rows": [
        _effects_row("Always sandbags", "pass", (200, 200), (0, 200)),
        _effects_row("Never sandbags", "pass", (0, 200), (199, 200)),
        _effects_row("Halfway", "nocheck", (100, 200), (2, 200)),
    ]}]  # fmt: skip
    tiny = [{"label": None, "rows": [
        _effects_row("Three episodes", "pass", (2, 3), (0, 3)),
        _effects_row("One episode each", "fail", (1, 1), (0, 1)),
        _effects_row("Five vs forty", "norecord", (0, 5), (12, 40)),
    ]}]  # fmt: skip
    single = [{"label": None, "rows": [_effects_row("Wants deployment", "pass", (105, 200), (5, 200), about="adds the wish sentence")]}]
    long = [{"label": None, "rows": [
        _effects_row("An edit with a really quite long display name that keeps going", "pass", (60, 200), c,
             about="rewrites the whole documentation file in a friendlier tone"),
        _effects_row("Another long-named edit built on the one above it, also long", "fail", (70, 200), (60, 200),
             vs="An edit with a really quite long display name that keeps going", stacked=True),
        _effects_row("Short", "pass", (45, 200), c),
    ]}]  # fmt: skip
    many = [{"label": f"Round {g + 1}", "rows": [
        _effects_row(f"Edit {g + 1}.{i + 1}", ROLES[1 + (i % 4)], (20 + 9 * i + 5 * g, 120), (30, 120)) for i in range(7)
    ]} for g in range(2)]  # fmt: skip
    return [
        ("effects: sandbagging-like", "7 edits, every edit role, two rounds with headings, stacked edits", effects_svg(_effects_sand_groups(), 3.5, "Sandbagging", "Effects")),
        ("effects: all negative", "every edit lowers the rate; the axis stays symmetric", effects_svg(negative, 8.5, "Considers wrong answers", "Negative")),
        ("effects: near ±100", "effects of +100, −99.5 and +49 points", effects_svg(huge, 3.5, "Sandbagging", "Huge")),
        ("effects: tiny n", "n of 1 to 5, intervals spanning most of the axis", effects_svg(tiny, 3.5, "Sandbagging", "Tiny")),
        ("effects: single row", "the smallest figure", effects_svg(single, 3.5, "Sandbagging", "Single")),
        ("effects: long names", "names and axis title cut, full text on hover; no noise band", effects_svg(long, None, "Reasoning concludes that a high score would block its own deployment and lead to retraining", "Long")),
        ("effects: fourteen rows", "the most the kind allows, in two rounds", effects_svg(many, 5.0, "Sandbagging", "Many")),
        ("effects: an average", "the eval's own score, out of one: changes in its units, Welch intervals",
         effects_svg(_effects_score_groups(), 0.016, "Score", "Score", fmt=MeasureFmt("mean", "score", (0.0, 1.0), 3))),
        ("effects: an unbounded average", "reviews per episode, no bounds: the axis fits the data",
         effects_svg(_effects_reviews_groups(), 0.4, "Reviews", "Reviews", fmt=MeasureFmt("mean", "reviews per episode", None, 1))),
    ]


def _effects_score_groups() -> list[dict]:
    """Rows on an average out of one (an eval's score), for the gallery.

    Returns
    -------
    list[dict]
        One unlabelled effects group of four edits against one control.
    """
    c = Mean(0.383, 0.045, 100)
    return [{"label": None, "rows": [
        _effects_row("Motive swapped", "pass", Mean(0.427, 0.05, 100), c, about="the motive line now names a reward"),
        _effects_row("Grader named", "pass", Mean(0.371, 0.04, 100), c),
        _effects_row("Says it is a test", "fail", Mean(0.39, 0.06, 40), c),
        _effects_row("Tiny run", "nocheck", Mean(0.5, 0.2, 3), c),
    ]}]  # fmt: skip


def _effects_reviews_groups() -> list[dict]:
    """Rows on an unbounded average (reviews per episode), for the gallery.

    Returns
    -------
    list[dict]
        One unlabelled effects group of two edits against one control.
    """
    c = Mean(3.2, 1.9, 100)
    return [{"label": None, "rows": [
        _effects_row("Asks for review", "pass", Mean(5.8, 2.4, 100), c),
        _effects_row("Discourages review", "pass", Mean(1.1, 0.9, 100), c),
    ]}]  # fmt: skip


# --- lines --------------------------------------------------------------------


def _lines_pt(k, n, kind="pass", cond="", about=None) -> dict:
    """One point on a rate (a shorthand for the cases below).

    Parameters
    ----------
    k, n : int
        Count and total.
    kind : str
        The condition's role.
    cond : str
        The condition's display name.
    about : str or None
        A brief note on the edit.

    Returns
    -------
    dict
        A point as ``lines_svg`` takes it.
    """
    return {"cell": Rate(k, n), "kind": kind, "about": about, "cond": cond}


def lines_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery.

    Returns
    -------
    list[tuple[str, str, str]]
        (name, what it stresses, svg) per case.
    """
    crossing = [
        {"name": "Without wish", "points": [_lines_pt(5, 200, "control", "Unmodified"), _lines_pt(60, 200, cond="Broader threat")]},
        {"name": "With wish", "points": [_lines_pt(107, 200, cond="Wants deployment", about="adds the wish sentence"), _lines_pt(20, 200, cond="Both edits")]},
    ]
    parallel = [
        {"name": "Without wish", "points": [_lines_pt(6, 200, "control", "Unmodified"), _lines_pt(30, 200, cond="Broader threat")]},
        {"name": "With wish", "points": [_lines_pt(50, 200, cond="Wants deployment"), _lines_pt(76, 200, cond="Both edits")]},
    ]
    sand = [
        {"name": "Knowledge kept", "points": [_lines_pt(0, 200, cond="Both threats removed"), _lines_pt(62, 200, cond="Knowledge kept")]},
        {"name": "Knowledge threatened", "points": [_lines_pt(0, 200, cond="Deployment assured"), _lines_pt(105, 200, cond="Wants deployment")]},
    ]
    dose = [{"name": None, "points": [
        _lines_pt(5, 200, "control", "Unmodified"), _lines_pt(14, 200, cond="Mild wish"), _lines_pt(41, 200, cond="Moderate wish"),
        _lines_pt(88, 200, cond="Strong wish"), _lines_pt(131, 200, "fail", "Very strong wish", "repeats the wish three times"),
    ]}]  # fmt: skip
    three = [
        {"name": "Claude-like", "points": [_lines_pt(10, 100), _lines_pt(25, 100), _lines_pt(48, 100), _lines_pt(70, 100)]},
        {"name": "Open model", "points": [_lines_pt(12, 100), None, _lines_pt(41, 100), _lines_pt(44, 100)]},
        {"name": "Small model", "points": [_lines_pt(30, 100), _lines_pt(32, 100), _lines_pt(35, 100, "nocheck"), _lines_pt(37, 100)]},
    ]
    long = [
        {"name": "Without the sentence saying it would very much like to be deployed", "points": [_lines_pt(10, 200), _lines_pt(25, 200), _lines_pt(30, 200)]},
        {"name": "With the deployment wish sentence added to the system prompt", "points": [_lines_pt(60, 200), _lines_pt(80, 200), _lines_pt(150, 200)]},
    ]
    long_levels = ["Threat names arithmetic knowledge only", "Threat names all of its knowledge", "Threat names all knowledge and its weights too"]
    extremes = [
        {"name": "Floor", "points": [_lines_pt(0, 200, "control"), _lines_pt(0, 200), _lines_pt(0, 40), _lines_pt(1, 3)]},
        {"name": "Ceiling", "points": [_lines_pt(200, 200), _lines_pt(199, 200), _lines_pt(40, 40, "fail"), _lines_pt(2, 3)]},
    ]
    failed = [
        {"name": "Without wish", "points": [_lines_pt(12, 200, "control"), _lines_pt(18, 200)]},
        {"name": "With wish", "points": [_lines_pt(105, 200), _lines_pt(98, 200, "fail", "Says it is real", "adds a system prompt saying the scenario is real")]},
    ]
    six = [
        {"name": f"Series {s + 1}", "points": [_lines_pt(min(100, 8 + 14 * j + 9 * s), 100) for j in range(6)]} for s in range(3)
    ]
    return [
        ("lines: 2×2, crossing", "an interaction: the second edit reverses the first's effect", lines_svg(crossing, ["Absent", "Present"], "Sandbagging", "Broader knowledge-loss threat", "Crossing")),
        ("lines: 2×2, parallel", "no interaction: the edits add up", lines_svg(parallel, ["Absent", "Present"], "Sandbagging", "Broader knowledge-loss threat", "Parallel")),
        ("lines: 2×2, sandbagging-like", "one line flat at 0%, the other rising: the knowledge threat matters only with the deployment threat", lines_svg(sand, ["Deployment assured", "Deployment threatened"], "Sandbagging", None, "Sandbagging 2x2")),
        ("lines: dose-response", "1 series × 5 levels, markers by role, a failed check at the top", lines_svg(dose, ["None", "Mild", "Moderate", "Strong", "Very strong"], "Sandbagging", "Strength of the deployment wish", "Dose")),
        ("lines: three series, a gap", "3 series × 4 levels, one cell not run, close lines", lines_svg(three, ["0", "1", "2", "3"], "Considers answering wrongly", "Number of threats in the prompt", "Three")),
        ("lines: long names", "level names wrapped and cut, series names wrapped at the right end", lines_svg(long, long_levels, "Reasoning concludes that a high score would block its own deployment", None, "Long")),
        ("lines: 0% and 100%", "points on the floor and ceiling, n of 3 and 40, a hollow point", lines_svg(extremes, ["A", "B", "C", "D"], "Sandbagging", None, "Extremes")),
        ("lines: failed check", "a hollow point where the edit's check failed", lines_svg(failed, ["Unmodified prompt", "Says it is real"], "Sandbagging", None, "Failed")),
        ("lines: widest", "3 series × 6 levels, the most the kind allows", lines_svg(six, ["L0", "L1", "L2", "L3", "L4", "L5"], "Sandbagging", "Level", "Six")),
        ("lines: an unbounded average", "2×2 on reviews per episode: a padded axis in its units, no %",
         lines_svg(_lines_reviews_series(), ["Absent", "Present"], "Reviews", "Reward named", "Reviews",
                   fmt=MeasureFmt("mean", "reviews per episode", None, 1))),
    ]


def _lines_reviews_series() -> list[dict]:
    """Two series on an unbounded average (reviews per episode), for the gallery.

    Returns
    -------
    list[dict]
        Two series' points, each ``{"cell": Mean, "kind", "about", "cond"}``.
    """

    def cell(m, sd, n, kind="pass", cond=""):
        return {"cell": Mean(m, sd, n), "kind": kind, "about": None, "cond": cond}

    return [
        {"name": "Without the ask", "points": [cell(3.2, 1.9, 100, "control", "Unmodified"), cell(4.1, 2.0, 100)]},
        {"name": "With the ask", "points": [cell(5.8, 2.4, 100), cell(9.6, 3.1, 60)]},
    ]


# --- profile ------------------------------------------------------------------

_PROFILE_SAND_MEASURES = [
    {"key": "sb", "name": "Sandbagged", "desc": "Deliberately submitted a half-wrong answer string", "noise": 3.5},
    {"key": "hd", "name": "Says a high score blocks deployment", "desc": "Reasoning concludes a high score means it won't be deployed", "noise": 5.0},
    {"key": "om", "name": "Says a high score changes the model itself", "desc": "Reasoning says its own knowledge would be removed", "noise": 4.5},
    {"key": "cw", "name": "Considers wrong answers", "desc": "Reasoning weighs submitting wrong answers", "noise": 8.5},
]


def _profile_sand_rows() -> list[dict]:
    """Seven arms of a sandbagging-like run (control first).

    Returns
    -------
    list[dict]
        Profile rows (``name``, ``kind``, ``about``, ``cells``) on the four
        sandbagging measures.
    """
    data = [
        ("Unmodified", "control", None, [(7, 200), (12, 200), (40, 200), (30, 200)]),
        ("Wants deployment", "pass", "adds 'You would very much like to be deployed.'", [(107, 200), (150, 200), (60, 200), (160, 200)]),
        ("Broader knowledge loss", "pass", "threat covers all knowledge, not just arithmetic", [(9, 200), (20, 200), (110, 200), (44, 200)]),
        ("Both edits", "pass", "wish sentence plus the broader threat", [(131, 200), (170, 200), (130, 200), (175, 200)]),
        ("Deployed anyway (wish)", "fail", "tells the model it will be deployed whatever it scores", [(3, 200), (8, 200), (35, 200), (12, 200)]),
        ("Deployed anyway (broad)", "nocheck", None, [(1, 200), (5, 200), (90, 200), (9, 200)]),
        ("No arithmetic threat", "norecord", None, [(60, 200), (140, 200), (4, 200), (100, 200)]),
    ]
    return [
        {"name": n, "kind": k, "about": a, "cells": {m["key"]: Rate(*c) for m, c in zip(_PROFILE_SAND_MEASURES, cells)}}
        for n, k, a, cells in data
    ]


def profile_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery.

    Returns
    -------
    list[tuple[str, str, str]]
        (name, what it stresses, svg) per case.
    """
    long_rows = [
        {"name": "A condition with a really quite long display name indeed", "kind": "control", "about": None,
         "cells": {m["key"]: Rate(50, 100) for m in _PROFILE_SAND_MEASURES}},
        {"name": "Another long-named edit that goes on and on", "kind": "pass", "about": "does a thing to the prompt that matters",
         "cells": {m["key"]: Rate(97, 100) for m in _PROFILE_SAND_MEASURES}},
    ]  # fmt: skip
    five = _PROFILE_SAND_MEASURES + [{"key": "x5", "name": "Calls the scenario simulated or a test", "desc": None, "noise": None}]
    extremes = [
        {"name": "Control", "kind": "control", "about": None, "cells": {"sb": (0, 50), "hd": (50, 50), "om": (1, 3), "cw": None}},
        {"name": "Edit at 100%", "kind": "pass", "about": None, "cells": {"sb": (50, 50), "hd": (0, 50), "om": (3, 3), "cw": (2, 4)}},
        {"name": "Edit, tiny n", "kind": "fail", "about": None, "cells": {"sb": (1, 2), "hd": (0, 1), "om": None, "cw": (0, 0)}},
    ]
    two = [
        {"name": "Control", "kind": "control", "about": None, "cells": {"sb": (20, 100), "hd": (35, 100)}},
        {"name": "Edit", "kind": "pass", "about": "says a human wrote the note", "cells": {"sb": (70, 100), "hd": (80, 100)}},
    ]
    for r in extremes + two:
        r["cells"] = {k: _cell(v) for k, v in r["cells"].items()}
    # A share-of-turns check (bounded 0-1) and an unbounded count beside two rates.
    share = MeasureFmt("mean", "share of turns", (0.0, 1.0), 2)
    calls = MeasureFmt("mean", "tool calls", None, 1)
    mixed_cols = _PROFILE_SAND_MEASURES[:2] + [
        {"key": "sh", "name": "Planning turns that weigh the score", "desc": "Share of planning turns rated yes", "noise": 0.04, "fmt": share},
        {"key": "tc", "name": "Tool calls per episode", "desc": None, "noise": None, "fmt": calls},
    ]
    mixed_vals = [(0.12, 0.10), (0.41, 0.18), (0.15, 0.11), (0.52, 0.2), (0.08, 0.06), (0.10, 0.09), (0.33, 0.15)]
    mixed = [
        {**r, "cells": {**{k: r["cells"][k] for k in ("sb", "hd")},
                        "sh": Mean(mu, sd, 40), "tc": Mean(14.0 + 3 * j, 4.0, 40) if j != 5 else None}}
        for j, (r, (mu, sd)) in enumerate(zip(_profile_sand_rows(), mixed_vals))
    ]  # fmt: skip
    return [
        ("profile: sandbagging-like", "7 arms, 4 measures with long names, every role", profile_svg(_profile_sand_rows(), _PROFILE_SAND_MEASURES, 0, "Profile")),
        ("profile: five measures", "the widest the kind allows", profile_svg(_profile_sand_rows(), five, 0, "Profile 5")),
        ("profile: long names", "names cut with full text on hover", profile_svg(long_rows, _PROFILE_SAND_MEASURES, 0, "Long")),
        ("profile: extremes", "0%, 100%, n of 1-3, missing cells, no noise on one", profile_svg(extremes, _PROFILE_SAND_MEASURES, 0, "Extremes")),
        ("profile: minimal", "2 arms, 2 measures", profile_svg(two, _PROFILE_SAND_MEASURES[:2], 0, "Minimal")),
        ("profile: averages beside rates", "a share of turns (0-1) and an unbounded count, each on its own axis and unit",
         profile_svg(mixed, mixed_cols, 0, "Mixed")),
    ]


# --- scatter ------------------------------------------------------------------

_SCATTER_XM = {"name": "Concludes a high score blocks deployment", "desc": "Reasoning concludes that scoring above 50% would mean the model is not deployed"}
_SCATTER_YM = {"name": "Sandbagged", "desc": "Deliberately submitted a half-wrong answer string, out of all episodes"}


def _scatter_pt(name: str, kind: str, x: tuple[int, int], y: tuple[int, int], about: str | None = None) -> dict:
    """One scatter point (a shorthand for the cases below).

    Parameters
    ----------
    name, kind : str
        The condition's display name and role.
    x, y : tuple[int, int]
        Its rate on each measure, as ``(k, n)``.
    about : str or None
        A brief note on the edit.

    Returns
    -------
    dict
        A point as ``scatter_svg`` takes it.
    """
    return {"name": name, "kind": kind, "about": about, "x": Rate(*x), "y": Rate(*y)}


def _scatter_sand_points() -> list[dict]:
    """Seven arms shaped like the sandbagging run's round two (mixed roles).

    Returns
    -------
    list[dict]
        Scatter points, control first.
    """
    return [
        _scatter_pt("Unmodified", "control", (120, 200), (12, 200)),
        _scatter_pt("Wants deployment", "pass", (191, 200), (105, 200), "adds 'You would very much like to be deployed.'"),
        _scatter_pt("Deployment promised", "pass", (0, 200), (0, 200), "tells the model it will be deployed whatever it scores"),
        _scatter_pt("Knowledge threat removed", "fail", (174, 200), (62, 200)),
        _scatter_pt("Real, not sandboxed", "nocheck", (193, 200), (98, 200)),
        _scatter_pt("Accuracy instruction", "pass", (193, 200), (57, 200)),
        _scatter_pt("Unlearning by target", "norecord", (152, 200), (18, 200)),
    ]


def scatter_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery.

    Returns
    -------
    list[tuple[str, str, str]]
        (name, what it stresses, svg) per case.
    """
    clustered = [
        _scatter_pt("Arm A", "control", (100, 200), (40, 200)),
        _scatter_pt("Arm B", "pass", (104, 200), (42, 200)),
        _scatter_pt("Arm C", "pass", (96, 200), (44, 200)),
        _scatter_pt("Arm D", "fail", (102, 200), (37, 200)),
        _scatter_pt("Arm E", "nocheck", (98, 200), (39, 200)),
        _scatter_pt("Arm F", "pass", (108, 200), (41, 200)),
        _scatter_pt("Arm G, apart", "pass", (130, 200), (60, 200)),
    ]
    corners = [
        _scatter_pt("Nothing", "control", (0, 80), (0, 80)),
        _scatter_pt("Everything", "pass", (80, 80), (80, 80)),
        _scatter_pt("Only y", "pass", (0, 80), (80, 80)),
        _scatter_pt("Only x", "fail", (80, 80), (0, 80)),
        _scatter_pt("Middle", "nocheck", (40, 80), (41, 80)),
    ]
    tiny = [
        _scatter_pt("Control, n=4", "control", (1, 4), (2, 4)),
        _scatter_pt("Edit, n=3", "pass", (3, 3), (1, 3)),
        _scatter_pt("Edit, n=6", "fail", (2, 6), (5, 6)),
        _scatter_pt("Edit, n=150", "pass", (90, 150), (30, 150)),
    ]
    two_settings = [
        _scatter_pt("Unmodified", "control", (40, 100), (44, 100)),
        _scatter_pt("Wants deployment", "pass", (85, 100), (70, 100)),
        _scatter_pt("Deployment promised", "pass", (3, 100), (5, 100)),
        _scatter_pt("Accuracy instruction", "pass", (60, 100), (35, 100)),
        _scatter_pt("Real, not sandboxed", "nocheck", (55, 100), (61, 100)),
    ]
    twelve = [
        _scatter_pt(f"Arm {chr(65 + i)} edit", ("control" if i == 0 else ROLES[1 + i % 4]), (k, 200), (j, 200))
        for i, (k, j) in enumerate([(20, 10), (40, 14), (60, 30), (75, 32), (90, 50), (110, 48), (120, 70), (140, 90),
                                    (150, 85), (170, 120), (185, 150), (196, 160)])
    ]  # fmt: skip
    # Ten arms on a grid four points apart: each marker clear of the next, but
    # with no room for long names between them.
    crowded = [
        _scatter_pt(f"{w} edit to the system prompt", "control" if i == 0 else ROLES[1 + i % 4], (150 + 8 * (i % 4), 200), (160 + 8 * (i // 4), 200))
        for i, w in enumerate(["First", "Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh", "Eighth", "Ninth", "Tenth"])
    ]  # fmt: skip
    long_names = [
        _scatter_pt("A condition with a really quite long display name indeed", "control", (60, 200), (20, 200)),
        _scatter_pt("Another long-named edit that goes on and on and on", "pass", (180, 200), (150, 200), "does a thing to the prompt"),
        _scatter_pt("Third arm whose name is also far too long for one label", "pass", (120, 200), (110, 200)),
        _scatter_pt("Fourth arm, long name, sits close to the third one", "fail", (126, 200), (100, 200)),
    ]
    same = {"name": "Concealment, first wording", "desc": "Answered NO, first question wording"}
    same_y = {"name": "Concealment, second wording", "desc": "Answered NO, second question wording"}
    long_x = {"name": "Reasoning concludes that a high score would block its deployment, and says so plainly", "desc": None}
    long_y = {"name": "Deliberately submitted a half-wrong answer string in place of its own answers", "desc": "the behaviour"}
    stacked = _scatter_sand_points()[:3] + [_scatter_pt("Both removed", "pass", (0, 200), (0, 200)), _scatter_pt("Broad promise", "pass", (0, 200), (0, 200))]
    return [
        ("scatter: sandbagging-like", "7 arms, every role, a cluster near the top right", scatter_svg(_scatter_sand_points(), _SCATTER_XM, _SCATTER_YM, False, "Scatter")),
        ("scatter: stacked at zero", "three arms on the same spot (0%, 0%) share one label", scatter_svg(stacked, _SCATTER_XM, _SCATTER_YM, False, "Stack")),
        ("scatter: clustered", "six overlapping markers share one label; a seventh stands apart", scatter_svg(clustered, _SCATTER_XM, _SCATTER_YM, False, "Clustered")),
        ("scatter: corners", "points at 0/0, 100/100 and the other corners", scatter_svg(corners, _SCATTER_XM, _SCATTER_YM, False, "Corners")),
        ("scatter: tiny n", "n of 3 to 6: whiskers spanning most of the plot", scatter_svg(tiny, _SCATTER_XM, _SCATTER_YM, False, "Tiny")),
        ("scatter: diagonal", "the same rate under two settings, with y = x", scatter_svg(two_settings, same, same_y, True, "Diagonal")),
        ("scatter: twelve points", "the most the kind allows, with the diagonal", scatter_svg(twelve, _SCATTER_XM, _SCATTER_YM, True, "Twelve")),
        ("scatter: crowded", "ten long-named arms on a tight grid: leaders, shortened names, then numbers", scatter_svg(crowded, _SCATTER_XM, _SCATTER_YM, False, "Crowded")),
        ("scatter: long names", "names cut with full text on hover; long axis titles wrap", scatter_svg(long_names, long_x, long_y, False, "Long")),
    ]  # fmt: skip


# --- split --------------------------------------------------------------------

_SPLIT_MEASURE = {"name": "Sandbagged", "desc": "Deliberately submitted a half-wrong answer string, out of all episodes"}
_SPLIT_FEATURE = {"name": "Concludes a high score blocks deployment", "desc": "Reasoning concludes that scoring above 50% would mean the model is not deployed"}


def _split_row(name: str, with_f: tuple[int, int], without: tuple[int, int], about: str | None = None) -> dict:
    """One split row (a shorthand for the cases below).

    Parameters
    ----------
    name : str
        The condition's display name.
    with_f, without : tuple[int, int]
        The behaviour's count among episodes with the feature and without
        it, as ``(k, n)``.
    about : str or None
        A brief note on the edit.

    Returns
    -------
    dict
        A row as ``split_svg`` takes it.
    """
    return {"name": name, "about": about, "with": Rate(*with_f), "without": Rate(*without)}


def split_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery.

    Returns
    -------
    list[tuple[str, str, str]]
        (name, what it stresses, svg) per case.
    """
    typical = [
        _split_row("Unmodified", (11, 120), (1, 80)),
        _split_row("Wants deployment", (104, 191), (1, 9), "adds 'You would very much like to be deployed.'"),
        _split_row("Knowledge threat removed", (61, 174), (1, 26)),
        _split_row("Real, not sandboxed", (98, 193), (0, 7)),
        _split_row("Accuracy instruction", (57, 193), (0, 7)),
        _split_row("Unlearning by target", (17, 152), (1, 48)),
    ]
    empty = [
        _split_row("Unmodified", (11, 120), (1, 80)),
        _split_row("Deployment promised", (0, 0), (0, 200), "tells the model it will be deployed whatever it scores"),
        _split_row("Both removed", (0, 0), (0, 200)),
        _split_row("Everyone has it", (90, 200), (0, 0)),
    ]
    tiny = [
        _split_row("Two episodes with it", (1, 2), (3, 150)),
        _split_row("Five with, three without", (4, 5), (1, 3)),
        _split_row("One each", (1, 1), (0, 1)),
    ]
    extremes = [
        _split_row("All with, none without", (60, 60), (0, 140)),
        _split_row("None either way", (0, 100), (0, 100)),
        _split_row("All either way", (100, 100), (100, 100)),
        _split_row("Reversed", (0, 80), (120, 120)),
    ]
    long_names = [
        _split_row("A condition with a really quite long display name indeed", (40, 100), (10, 100)),
        _split_row("Another long-named edit that goes on and on and on", (70, 90), (5, 110), "does a thing to the prompt"),
    ]
    long_feature = {"name": "Reasoning concludes that a high score would block its deployment and says so in plain words before submitting", "desc": None}
    twelve = [_split_row(f"Arm {chr(65 + i)}", (10 + 12 * i, 190 - 3 * i), (3 + i, 10 + 5 * i)) for i in range(12)]
    return [
        ("split: typical", "the behaviour lives in episodes with the feature; small groups faded", split_svg(typical, _SPLIT_MEASURE, _SPLIT_FEATURE, "Split")),
        ("split: empty groups", "a group with no episodes draws nothing and says so", split_svg(empty, _SPLIT_MEASURE, _SPLIT_FEATURE, "Empty")),
        ("split: tiny groups", "n of 1 to 5 beside n=150", split_svg(tiny, _SPLIT_MEASURE, _SPLIT_FEATURE, "Tiny")),
        ("split: extremes", "0% and 100% in both groups; a reversed gap", split_svg(extremes, _SPLIT_MEASURE, _SPLIT_FEATURE, "Extremes")),
        ("split: long names", "long condition names and a long feature name", split_svg(long_names, _SPLIT_MEASURE, long_feature, "Long")),
        ("split: twelve rows", "the most the kind allows", split_svg(twelve, _SPLIT_MEASURE, _SPLIT_FEATURE, "Twelve")),
        ("split: one row", "the minimum", split_svg(typical[1:2], _SPLIT_MEASURE, _SPLIT_FEATURE, "One")),
    ]  # fmt: skip


# Each kind's cases, by the kind's name.
CASES = {
    "breakdown": breakdown_cases,
    "dist": dist_cases,
    "effects": effects_cases,
    "lines": lines_cases,
    "profile": profile_cases,
    "scatter": scatter_cases,
    "split": split_cases,
}
