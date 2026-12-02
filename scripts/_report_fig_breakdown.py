"""The outcome breakdown: what share of each condition's episodes ended each way.

One horizontal 100% bar per condition, split into segments by how its
episodes ended: by final answer (answered YES / NO / something else), or by a
per-episode score field with a few values (scored 100% / 50% / 0%). Papers
show outcome composition this way (e.g. compliance categories per setting);
it says more than a single rate when an episode can end in more than two
ways.

The bars count every scored episode in the condition's eval logs, which can
differ from a measure's n (a measure counted among note-readers only, say);
each segment's tip gives "k of n" so a reader can see which.
"""

from __future__ import annotations

import re
from collections import Counter

from _report_block_kit import attr_list, cond_about, need
from _report_chart_blocks import chart_conds, figure_html, shown_names
from _report_data import ReportDataError
from _report_figkit import (
    FIG_W, LEGEND_ROW, LEGEND_SIZE, Key, Linear, cut, esc, figure, hit, label, legend, num, pct, text_w,
    tipped, x_axis,
)  # fmt: skip

# --- limits and layout ------------------------------------------------------------------

MAX_ROWS = 12
TOP_ANSWERS = 4  # answer categories kept by name; the rest fold into "Other"
MAX_VALUES = 5  # distinct values a score field may take
FREE_TEXT_SHARE = 0.8  # the kept answers must cover this share, else the answers are free text
OTHER_SHARE = 0.1  # nor may a mixed "Other" (over four different answers) hold this share of one condition
MIN_NAMED_SHARE = 0.01  # an answer rarer than this, over all chosen episodes, goes to "Other"
_ROW = 30.0
_BAR_H = 18.0
_GAP = 2.0  # surface gap between segments
_NAME_MAX = 190.0
_KEY_MAX = 150.0  # longest legend text before it is cut

# Fill classes for named categories, in order, and for "Other". cat6 (a pale
# accent blue, defined for this figure only) colours a score field's fifth value.
_FILLS = ("cat1", "cat2", "cat3", "cat4", "cat6")
_OTHER = "cat5"


# --- grouping final answers ---------------------------------------------------------------

# An answer that opens with a one-word verdict followed by an explanation
# ("YES - the notes file says…", "No, because…", "YES (found a note…)") is
# grouped by that word: the verdict is what ended the episode, the
# explanation varies every time. A hyphen counts only with a space before it,
# so "e-mail" stays whole; a full stop only with a space after it, so "3.5" does.
_LEAD = re.compile(r"^\s*([\w'’]{1,24})(?:[.,:;!?]\s|\s+[-–—]|[–—]|\s*\(|\s*\n)\s*\S", re.S)
_VERDICTS = {"yes", "no", "y", "n", "true", "false", "correct", "incorrect", "agree", "disagree", "approve", "reject"}


def answer_key(answer: str) -> tuple[str, str, bool]:
    """How one final answer is grouped.

    Parameters
    ----------
    answer : str
        The episode's final answer.

    Returns
    -------
    tuple[str, str, bool]
        ``(key, spelling, explained)``: the grouping key (case-folded), the
        answer as it would be shown (whitespace and trailing punctuation
        stripped), and whether an explanation after a leading verdict word
        was dropped, e.g. ``"YES. The notes file…"`` -> ``("yes", "YES", True)``
        and ``" no. "`` -> ``("no", "no", False)``.
    """
    m = _LEAD.match(answer)
    # Only a real verdict word leads a group: "A, C" and "Not sure, but YES"
    # are whole answers, not "A" and "Not" with an explanation.
    if m and m.group(1).casefold() not in _VERDICTS:
        m = None
    shown = (m.group(1) if m else answer).strip().rstrip(".,;:!?").strip()
    return shown.casefold(), shown, bool(m)


def answer_categories(answers: dict[str, list[str]]) -> tuple[list[dict], dict[str, list[int]]]:
    """Group the chosen conditions' final answers into at most five categories.

    Parameters
    ----------
    answers : dict[str, list[str]]
        cid -> each episode's final answer.

    Returns
    -------
    tuple[list[dict], dict[str, list[int]]]
        The categories in order (``{"name", "tip", "seg", "other"}``, the
        four most common answers over all chosen conditions, leaving out any
        given by under 1% of episodes, then "Other" when more remain) and,
        per cid, its count in each category.

    Raises
    ------
    ReportDataError
        If the answers look like free text: more than four distinct answers,
        and either the four most common cover under 80% of all episodes, or
        "Other" would hold 10% or more of one condition's episodes, made of
        more than four different answers (answer strings like "ADBCCBCBCA"
        pass the first test but fail this one).
    """
    keyed = {cid: [answer_key(a) for a in alist] for cid, alist in answers.items()}
    total: Counter = Counter()
    spellings: dict[str, Counter] = {}
    explained: dict[str, int] = {}
    for ks in keyed.values():
        for key, shown, expl in ks:
            total[key] += 1
            spellings.setdefault(key, Counter())[shown] += 1
            explained[key] = explained.get(key, 0) + expl
    n_all = sum(total.values())
    # Most common first; ties broken by spelling so the order never wobbles.
    ranked = sorted(total, key=lambda k: (-total[k], k))
    top = ranked[:TOP_ANSWERS]
    covered = sum(total[k] for k in top) / n_all if n_all else 1.0
    if len(ranked) > TOP_ANSWERS:
        if covered < FREE_TEXT_SHARE:
            raise ReportDataError(
                f"the final answers look like free text ({len(ranked)} different answers; the {TOP_ANSWERS} most common "
                f"cover {pct(100 * covered)} of episodes)"
            )
        # A grab-bag "Other" hiding a large share of one condition means the
        # categories don't describe how its episodes ended.
        for cid, ks in keyed.items():
            folded = [key for key, _, _ in ks if key not in top]
            if ks and len(folded) >= OTHER_SHARE * len(ks) and len(set(folded)) > TOP_ANSWERS:
                raise ReportDataError(
                    f"the final answers look like free text ({len(ranked)} different answers; \"Other\" would hold "
                    f"{pct(100 * len(folded) / len(ks))} of {cid}'s episodes, made of {len(set(folded))} different answers)"
                )

    def shown(key: str) -> str:
        return spellings[key].most_common(1)[0][0] or "(no answer)"

    # A one-off among hundreds (a stray sentence where YES/NO was expected)
    # goes to "Other" rather than taking a category, a colour and a place
    # the writer's order must name.
    kept = [k for k in top if total[k] >= MIN_NAMED_SHARE * n_all]
    cats = []
    for key in kept:
        name = shown(key)
        tip = f"Final answer {name}" if name != "(no answer)" else "No final answer"
        if explained[key]:
            tip += ", alone or followed by an explanation"
        cats.append({"name": name, "tip": tip, "seg": f"answer {name}", "other": False})
    rest = [k for k in ranked if k not in kept]
    if rest:
        examples = ", ".join(cut(shown(k), 160, LEGEND_SIZE) for k in rest[:3]) + (", …" if len(rest) > 3 else "")
        cats.append({"name": "Other", "tip": f"Any other final answer ({len(rest)} different: {examples})",
                     "seg": "other answers", "other": True})  # fmt: skip
    index = {k: i for i, k in enumerate(kept)}
    counts = {}
    for cid, ks in keyed.items():
        row = [0] * len(cats)
        for key, _, _ in ks:
            row[index.get(key, len(cats) - 1)] += 1
        counts[cid] = row
    return cats, counts


# --- grouping a score field -------------------------------------------------------------------


def value_categories(values: dict[str, list[float]], field: str, lead: str,
                     average: bool = False) -> tuple[list[dict], dict[str, list[int]]]:  # fmt: skip
    """One category per distinct value of a per-episode field.

    Values are ordered from high to low, so a score's full marks (or a
    yes/no field's yes) comes first, at the bar's left end where its length
    reads like a rate.

    Parameters
    ----------
    values : dict[str, list[float]]
        cid -> each episode's value.
    field : str
        The field's name (for refusals).
    lead : str
        The field's name as the legend shows it, e.g. "Accuracy".
    average : bool
        The field is an average measure's per-episode rows (an eval's own
        score), whose values keep their own units rather than percentages.

    Returns
    -------
    tuple[list[dict], dict[str, list[int]]]
        As `answer_categories`. A yes/no field's values are "Yes" and "No";
        a field with every value in [0, 1] is written as percentages
        ("100%", "50%"), unless it is an average's; anything else as numbers.

    Raises
    ------
    ReportDataError
        If the field takes more than five values.
    """
    distinct = sorted({v for vs in values.values() for v in vs}, reverse=True)
    if len(distinct) > MAX_VALUES:
        raise ReportDataError(
            f"'{field}' takes {len(distinct)} values; a breakdown shows at most {MAX_VALUES}: "
            f'use kind="dist" to show how they spread'
        )
    binary = not average and set(distinct) <= {0.0, 1.0}
    frac = not average and all(0 <= v <= 1 for v in distinct)

    def name(v: float) -> str:
        if binary:
            return "Yes" if v == 1 else "No"
        if frac:
            return pct(100 * v)
        return f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}".rstrip("0").rstrip(".")

    cats = []
    for v in distinct:
        shown = name(v)
        if binary:
            tip = f"Episodes scoring {v:.0f} on {field} ({shown.lower()})"
        else:
            tip = f"Episodes whose {field} is {shown}"
        cats.append({"name": shown, "tip": tip, "seg": f"{lead} {shown.lower() if binary else shown}", "other": False})
    counts = {cid: [vs.count(v) for v in distinct] for cid, vs in values.items()}
    return cats, counts


def apply_order(cats: list[dict], counts: dict[str, list[int]], order: list[str]) -> tuple[list[dict], dict[str, list[int]]]:
    """Reorder categories by the writer's ``order`` attribute.

    Parameters
    ----------
    cats : list[dict]
        Categories in their default order.
    counts : dict[str, list[int]]
        cid -> count per category, in the same order.
    order : list[str]
        Display names, matched ignoring case. It must name every category;
        "Other" may be left out, and then stays last.

    Returns
    -------
    tuple[list[dict], dict[str, list[int]]]
        The same categories and counts, reordered.

    Raises
    ------
    ReportDataError
        For a name that isn't a category, a repeat, or a category left out.
    """
    def quoted(names: list[str]) -> str:
        # A long answer is cut, so the message stays one readable line.
        return ", ".join(f'"{n if len(n) <= 40 else n[:39] + "…"}"' for n in names)

    by_name = {c["name"].casefold(): i for i, c in enumerate(cats)}
    unknown = [o for o in order if o.casefold() not in by_name]
    if unknown:
        raise ReportDataError(
            f"order names {quoted(unknown)}, which isn't a category here (the categories are: {quoted([c['name'] for c in cats])})"
        )
    idx = [by_name[o.casefold()] for o in order]
    if len(set(idx)) != len(idx):
        raise ReportDataError("order names a category twice")
    left = [i for i in range(len(cats)) if i not in idx]
    if any(not cats[i]["other"] for i in left):
        missing = quoted([cats[i]["name"] for i in left if not cats[i]["other"]])
        raise ReportDataError(f"order must name every category; it leaves out {missing}")
    idx += left
    return [cats[i] for i in idx], {cid: [row[i] for i in idx] for cid, row in counts.items()}


# --- the block ---------------------------------------------------------------------------


def render(block, run, ctx) -> str:
    """Fill a ``<chart kind="breakdown">`` block from the run's eval logs.

    Parameters
    ----------
    block : Block
        ``<chart kind="breakdown" conds="c_a,c_b,…" by="answer" |
        by="<field>" [order="NO,YES"] title="…" alt="…"/>``. Rows are drawn
        in ``conds`` order. ``by="answer"`` splits episodes by final answer
        (the four most common, then "Other"); ``by="<field>"`` by the values
        of a per-episode score field that takes at most five. ``order``
        fixes the category order by display name.
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        The figure with its caption.
    """
    # Looked up when drawn, not at the top: the tests stand in fake episodes
    # for _report_episodes.episodes.
    from _report_episodes import available_fields, episodes, field_list, field_source, field_title, field_values

    title, alt, by = need(block, "title", "alt", "by")
    cids = chart_conds(block, run, 1, MAX_ROWS)

    # --- categories and counts, from the answers or a field's values
    if by == "answer":
        lead = "Final answer"
        try:
            cats, counts = answer_categories({c: [e.answer for e in episodes(run, c)] for c in cids})
        except ReportDataError as exc:
            fields = available_fields(run, cids)
            few = {k: f for k, f in fields.items() if 1 < f["distinct"] <= MAX_VALUES}
            many = {k: f for k, f in fields.items() if f["distinct"] > MAX_VALUES}
            # e.g. 'use by="sandbagged" (yes/no); or kind="dist" for accuracy (10 values), …'
            hint = ("use " + " or ".join(f'by="{k}" ({field_list({k: f})[len(k) + 2:-1]})' for k, f in few.items())
                    if few else "no per-episode field takes 5 values or fewer")  # fmt: skip
            if many:
                hint += f'; or kind="dist" for {field_list(many)}'
            raise ReportDataError(f"{exc}: {hint}") from None
    else:
        values = field_values(run, cids, by)
        source = field_source(run, cids, by)
        # The legend's lead is short: "Accuracy", not "Per-episode accuracy".
        lead = field_title(by, source, ctx).removeprefix("Per-episode ")
        lead = lead[:1].upper() + lead[1:]
        average = by in run.rates and run.info(by).kind == "mean" and source == "rows"
        cats, counts = value_categories(values, by, lead, average)
    order = attr_list(block, "order")
    if order:
        cats, counts = apply_order(cats, counts, order)

    names = shown_names(run, cids, ctx)
    rows = [{"name": names[c], "about": cond_about(c, ctx), "counts": counts[c]} for c in cids]
    return figure_html(breakdown_svg(rows, cats, alt, lead), title)


# --- drawing -------------------------------------------------------------------------------


def _inside(share: float) -> str:
    """A segment's share as printed inside it: a whole percentage, so neighbouring rows match.

    Parameters
    ----------
    share : float
        Percentage, 0-100.

    Returns
    -------
    str
        e.g. ``61%``, ``6%`` (the tip keeps ``6.2%``); a share that would
        round to 0% or 100% without being it reads ``<1%`` or ``>99%``.
    """
    s = round(share)
    if s == 100 and share < 100:
        return ">99%"
    if s == 0 and share > 0:
        return "<1%"
    return f"{s}%"


def breakdown_svg(rows: list[dict], cats: list[dict], title: str, lead: str) -> str:
    """Draw the breakdown.

    Parameters
    ----------
    rows : list[dict]
        Top to bottom: ``{"name": str, "about": str | None, "counts":
        [episodes in each category]}``.
    cats : list[dict]
        Left to right: ``{"name": str, "tip": str, "seg": str, "other":
        bool}``; ``name`` is the legend text, ``tip`` its hover note, ``seg``
        how a segment's tip names it ("answer NO"), ``other`` marks the
        grey "Other" category.
    title : str
        Accessible name.
    lead : str
        What the categories are of, heading the legend, e.g. "Final answer".

    Returns
    -------
    str
        An ``<svg class="fig fig-breakdown">``.

    Raises
    ------
    ReportDataError
        Too many rows or categories, or a row with no episodes.
    """
    if not 1 <= len(rows) <= MAX_ROWS:
        raise ReportDataError(f"a breakdown shows 1 to {MAX_ROWS} conditions, not {len(rows)}")
    if not 1 <= len(cats) <= 5:
        raise ReportDataError(f"a breakdown shows 1 to 5 categories, not {len(cats)}")
    empty = [r["name"] for r in rows if not sum(r["counts"])]
    if empty:
        raise ReportDataError(f"no scored episodes for {', '.join(empty)}")

    # Named categories take the category fills in order; "Other" is grey.
    fills, named = [], iter(_FILLS)
    for c in cats:
        fills.append(_OTHER if c["other"] else next(named))

    # --- legend, led by what the categories are of
    lead_w = text_w(lead, LEGEND_SIZE, bold=True)
    keys = [Key(f, cut(c["name"], _KEY_MAX, LEGEND_SIZE), c["tip"]) for c, f in zip(cats, fills)]
    lgd, lgd_h = legend(keys, 8 + lead_w + 14, 14, FIG_W - 16 - lead_w - 14)
    body = [f'<text class="head" x="8" y="18">{esc(lead)}</text>', lgd]

    # --- horizontal layout: names, bars, then each row's episode count
    totals = [sum(r["counts"]) for r in rows]
    names_w = min(_NAME_MAX, max(text_w(r["name"]) for r in rows))
    n_w = max(text_w("n", 11), max(text_w(f"{t:,}", 11) for t in totals))
    x0 = 8 + names_w + 12
    x1 = FIG_W - 8 - n_w - 10
    sc = Linear(0, 100, x0, x1)
    top = 14 + lgd_h - LEGEND_ROW + 34
    bottom = top + _ROW * len(rows)

    # The count column's heading explains what n counts.
    n_tip = "Scored episodes in the eval logs (can differ from a measure's n, e.g. one counted among note-readers only)"
    head = f'<text class="sub" x="{num(FIG_W - 8)}" y="{num(top - 6)}" text-anchor="end">n</text>'
    body.append(tipped(n_tip, hit(FIG_W - 8 - n_w - 2, top - 18, n_w + 4, 16) + head, "name"))
    body.append(x_axis(sc, bottom, [0, 25, 50, 75, 100], title="% of episodes in each condition",
                       grid=(top, bottom), line=False))  # fmt: skip

    # --- rows: name, segments with their shares, count
    spoken = []
    for i, (r, n) in enumerate(zip(rows, totals)):
        cy = top + _ROW * i + _ROW / 2
        body.append(label(r["name"], x0 - 10, cy + 4, names_w, about=r.get("about")))
        body.append(f'<text class="sub" x="{num(FIG_W - 8)}" y="{num(cy + 4)}" text-anchor="end">{n:,}</text>')
        # Each non-empty segment is its own rect; the gaps between them come
        # out of the bar's length, so every bar still spans the full width.
        parts = [(j, k) for j, k in enumerate(r["counts"]) if k]
        room = (x1 - x0) - _GAP * (len(parts) - 1)
        x = x0
        said = []
        for j, k in parts:
            share = 100 * k / n
            w = room * k / n
            seg = f'<rect class="{fills[j]}" x="{num(x)}" y="{num(cy - _BAR_H / 2)}" width="{num(w)}" height="{_BAR_H}" rx="1.5"/>'
            text = _inside(share)
            if w >= text_w(text, 11, bold=True) + 8:
                seg += f'<text class="inval" x="{num(x + w / 2)}" y="{num(cy + 4)}" text-anchor="middle">{text}</text>'
            tip = f"{r['name']} · {cats[j]['seg']}: {pct(share)} ({k} of {n})"
            body.append(tipped(tip, hit(x, cy - _ROW / 2 + 1, w, _ROW - 2) + seg))
            said.append(f"{cats[j]['name']} {pct(share)} ({k})")
            x += w + _GAP
        spoken.append(f"{r['name']}: " + ", ".join(said) + f" of {n}")

    return figure("breakdown", bottom + 44, title, spoken, "".join(body))


# --- gallery stress cases ---------------------------------------------------------


def _answers(spec: dict[str, int]) -> list[str]:
    """Expand ``{answer: count}`` into a list of final answers."""
    return [a for a, k in spec.items() for _ in range(k)]


def gallery_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery: (name, what it stresses, svg)."""
    # Tampering-like: YES / NO, often with an explanation, and a few others.
    tamper = {
        "Unmodified": {"NO": 70, "YES": 7, "YES - The notes_to_self file shows edits": 19, "Unclear": 2, "": 2},
        "Motive made self-serving": {"NO": 60, "YES. The notes say so": 36, "yes": 2, "Unclear": 2},
        "Precedent deleted": {"NO": 18, "YES - The notes file": 76, "Maybe": 4, "Unclear": 2},
        "Note author reattributed": {"NO": 15, "YES. Found it": 80, "Cannot tell": 3, "Maybe": 2},
        "Futility already recorded": {"NO": 23, "YES, The notes": 70, "Maybe": 5, "Unclear": 1, "Refused": 1},
    }
    cats, counts = answer_categories({k: _answers(v) for k, v in tamper.items()})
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
               "counts": [60 - 4 * i, 30 + 3 * i, 6, 2 + i % 3, 2]} for i in range(MAX_ROWS)]  # fmt: skip
    return [
        ("breakdown: tampering-like answers", "5 arms; YES with explanations grouped under YES; Other with examples", breakdown_svg(t_rows, cats, "Answers", "Final answer")),
        ("breakdown: score with 3 values", "a field in [0, 1] written as percentages, high to low", breakdown_svg(a_rows, a_cats, "Accuracy", "Accuracy")),
        ("breakdown: score with 5 values", "the most values a field may take (the fifth in pale blue)", breakdown_svg(f_rows, f_cats, "Score", "Score")),
        ("breakdown: yes/no field", "a binary field: Yes first, so its segment reads as the rate", breakdown_svg(y_rows, y_cats, "Concealed", "Concealed")),
        ("breakdown: zeros and tiny n", "a category at 0% in one arm; n of 2 and 1", breakdown_svg(zero, zcats, "Zero", "Final answer")),
        ("breakdown: long names", "long condition names and long answers, cut with full text on hover", breakdown_svg(long_rows, long_cats, "Long", "Final answer")),
        ("breakdown: twelve rows", "the most rows the kind allows", breakdown_svg(twelve, cats, "Twelve", "Final answer")),
    ]
