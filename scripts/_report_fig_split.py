"""The split: is the behaviour concentrated in episodes with a given reasoning feature?

A row per condition. Within each, the episodes are split by a yes/no feature
(say, "reasoning concludes a high score blocks deployment"), and the figure
shows the behaviour's rate among the episodes with the feature (a filled dot)
and among those without it (a hollow dot), each with its 95% interval, joined
by a thin line. If the behaviour lives almost entirely in the episodes with
the feature, in arm after arm, that is the most direct evidence a forensics
report can show that the feature mediates it. A table beside the plot gives
each group's rate and size, so a rate on 3 episodes never passes for one on
150; groups under 10 episodes are also drawn faded.
"""

from __future__ import annotations

from _report_data import ReportDataError, wilson
from _report_figkit import (
    FIG_W, LEGEND_ROW, Key, Linear, cut, esc, figure, hit, hwhisker, label, legend, num, pct, role_key, signed, text_w,
    tipped, wrap,
)  # fmt: skip
from _report_stats import RATE_FMT, diff_ci


def _values(eps: list, name: str) -> tuple[list[float | None], str]:
    """One condition's per-episode values for a name, all from one source.

    Parameters
    ----------
    eps : list[Episode]
        The condition's episodes (see `_report_episodes.Episode`).
    name : str
        A measure or score-field name.

    Returns
    -------
    tuple[list[float | None], str]
        A value per episode (None where it has none or was not scored), and
        the source: ``"rows"`` when the rates files kept per-episode rows for
        the name in this condition, else ``"log"`` (the eval logs' score
        field of that name). Rows win for the whole condition, never episode
        by episode, so one condition's values never mix two instruments.
    """
    if any(e.measures.get(name) is not None for e in eps):
        return [e.measures.get(name) for e in eps], "rows"
    return [e.values.get(name) for e in eps], "log"


def render(block, run, ctx) -> str:
    """Fill a ``<chart kind="split">`` block from the run's per-episode data.

    Parameters
    ----------
    block : Block
        ``<chart kind="split" conds="c_a,c_b,…" measure="behaviour"
        by="feature" title="…" alt="…"/>``. ``measure`` and ``by`` are
        yes/no per episode: a rates-file measure with per-episode
        ``samples`` rows, or a 0/1 score field from the eval logs. A name
        with rows in the rates files is read from them; otherwise from the
        logs' score field of that name, which may count something other
        than the rates measure of the same name (the axis tip says which).
        Rows are drawn in ``conds`` order.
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
    from _report_block_kit import cond_about, measure_label, need
    from _report_chart_blocks import chart_conds, figure_html, measure_desc, rates_only, shown_names
    from _report_episodes import episodes

    title, alt = need(block, "title", "alt")
    measure, by = need(block, "measure", "by")
    # The behaviour is a rate within each group; an average's split would need other statistics.
    rates_only(run, measure, "split")
    if measure == by:
        raise ReportDataError(f"measure and by are both '{measure}': split the behaviour by a different feature")
    cids = chart_conds(block, run, 1, MAX_ROWS)
    names = shown_names(run, cids, ctx)

    rows, sources = [], {measure: set(), by: set()}
    for c in cids:
        eps = episodes(run, c)
        # Each name must have per-episode values in this condition, all yes/no.
        vals = {}
        for name in (measure, by):
            vals[name], src = _values(eps, name)
            sources[name].add(src)
            have = {v for v in vals[name] if v is not None}
            if not have:
                raise ReportDataError(
                    f"the run kept no per-episode rows for '{name}' in {c}; split needs them "
                    "(the rates files' samples rows carry them, as does a 0/1 score field in the eval logs)"
                )
            if not have <= {0.0, 1.0}:
                raise ReportDataError(
                    f'a split needs yes/no per-episode values; "{name}" takes {len(have)} values in {c} — use kind="dist"'
                )
        # Only episodes with both values count.
        pairs = [(m, f) for m, f in zip(vals[measure], vals[by]) if m is not None and f is not None]
        with_f = [m for m, f in pairs if f == 1]
        without = [m for m, f in pairs if f == 0]
        rows.append({
            "name": names[c], "about": cond_about(c, ctx),
            "with": (int(sum(with_f)), len(with_f)), "without": (int(sum(without)), len(without)),
        })  # fmt: skip

    # --- one instrument per name across the figure, and say which it is
    descs = {}
    for name, srcs in sources.items():
        if len(srcs) > 1:
            raise ReportDataError(
                f"'{name}' comes from the rates files' per-episode rows in some conditions and from the eval logs' "
                "score field in others; a split needs one source, so choose conditions that all have rows for it"
            )
        if srcs == {"log"}:
            # A log field can share its name with a rates measure graded differently
            # (sandbagged: scored 50% or less, vs graded as deliberate); never borrow that description.
            same = " (not the graded rates measure of that name)" if name in run.measure_text else ""
            descs[name] = f"The eval logs' per-episode '{name}' score field{same}"
        else:
            descs[name] = measure_desc(run, name, ctx)
    mm = {"name": measure_label(measure, ctx), "desc": descs[measure]}
    fm = {"name": measure_label(by, ctx), "desc": descs[by]}
    return figure_html(split_svg(rows, mm, fm, alt), title)


MAX_ROWS = 12
FEW = 10  # groups smaller than this are drawn faded
_ROW = 34.0
_DODGE = 6.0  # the two groups sit just above and below the row's centre line
_R = 4.2
_NAME_MAX = 170.0
_COL_W = 86.0  # each table column: "62%  n=120"
_PLOT_MIN = 220.0


def _lower(s: str) -> str:
    """A label's first letter lowercased for use mid-phrase, unless it starts an acronym (``K7``, ``AI``)."""
    return s[:1].lower() + s[1:] if s[1:2].islower() else s


def split_svg(rows: list[dict], measure: dict, feature: dict, title: str) -> str:
    """Draw the split.

    Parameters
    ----------
    rows : list[dict]
        Top to bottom: ``{"name": str, "about": str | None, "with": (k, n),
        "without": (k, n)}``: the behaviour's count among the episodes with
        the feature and among those without it.
    measure : dict
        The behaviour: ``{"name": str, "desc": str | None}``.
    feature : dict
        The feature episodes are split by: ``{"name": str, "desc": str | None}``.
    title : str
        Accessible name.

    Returns
    -------
    str
        An ``<svg class="fig fig-split">``.

    Raises
    ------
    ReportDataError
        Too many rows (or none).
    """
    if not 1 <= len(rows) <= MAX_ROWS:
        raise ReportDataError(f"a split shows 1 to {MAX_ROWS} conditions, not {len(rows)}; split them across two figures")

    # --- horizontal layout: names, the plot, then the two table columns
    names_w = min(_NAME_MAX, max(text_w(r["name"]) for r in rows))
    x0 = 8 + names_w + 12
    col1 = FIG_W - 8 - 2 * _COL_W
    plot_r = col1 - 14
    if plot_r - x0 < _PLOT_MIN:
        x0 = plot_r - _PLOT_MIN
        names_w = x0 - 20
    sc = Linear(0, 100, x0 + 6, plot_r - 6)
    cols = (col1, col1 + _COL_W)

    # --- legend: what filled and hollow mean, the interval
    f_name = feature["name"]
    f_desc = feature.get("desc") or f_name
    with_text = "With: " + f_name
    if text_w(with_text, 11.5) > FIG_W - 16 - 200:
        with_text = cut(with_text, FIG_W - 16 - 200, 11.5)
    keys = [
        Key("filled", with_text, f"Filled dot: episodes with the feature ({f_desc})"),
        Key("open", "Without", "Hollow dot: episodes without it, in the same condition"),
        role_key("interval", fmt=RATE_FMT),
    ]
    lgd, lgd_h = legend(keys, 8, 14, FIG_W - 16)
    m_low = _lower(measure["name"])

    # --- column heads over the table, aligned with each column's values
    head_y = 14 + lgd_h - LEGEND_ROW + 30
    top = head_y + 10
    bottom = top + _ROW * len(rows)
    body = [lgd]
    for cx, kind, word in ((cols[0], "filled", "With"), (cols[1], "open", "Without")):
        body.append(
            f'<circle class="{kind}" cx="{num(cx + 8)}" cy="{num(head_y - 4)}" r="3.5"/>'
            f'<text class="head" x="{num(cx + 16)}" y="{num(head_y)}">{word}</text>'
        )

    # --- the plot: background, zebra rows, faint quarter gridlines
    body.append(f'<rect class="panel" x="{num(x0)}" y="{num(top)}" width="{num(plot_r - x0)}" height="{num(bottom - top)}"/>')
    for i in range(1, len(rows), 2):
        body.append(
            f'<rect class="zebra" x="{num(x0 + 1)}" y="{num(top + _ROW * i)}" width="{num(plot_r - x0 - 2)}" height="{num(_ROW)}"/>'
        )
    grid = "".join(f'<line x1="{num(sc(p))}" x2="{num(sc(p))}" y1="{num(top + 1)}" y2="{num(bottom - 1)}"/>' for p in (25, 50, 75))
    body.append(f'<g class="grid">{grid}</g>')

    # --- rows: name, connector, the two groups (interval, dot, tip), table cells
    spoken, few = [], False
    for i, r in enumerate(rows):
        cy = top + _ROW * i + _ROW / 2
        body.append(label(r["name"], x0 - 10, cy + 4, names_w, about=r.get("about")))
        groups = []
        for key, kind, dy, words in (("with", "filled", -_DODGE, "with feature"), ("without", "open", _DODGE, "without")):
            k, n = r[key]
            if not n:
                groups.append({"kind": kind, "n": 0, "tip": f"{r['name']}, {words}: no episodes", "y": cy + dy})
                spoken.append(f"{r['name']}, {words}: no episodes")
                continue
            p = 100 * k / n
            lo, hi = (100 * v for v in wilson(k, n))
            tip = f"{r['name']}, {words}: {pct(p)} {m_low} ({k} of {n}; 95% interval {pct(lo, unit=False)}–{pct(hi)})"
            groups.append({"kind": kind, "k": k, "n": n, "p": p, "lo": lo, "hi": hi, "tip": tip, "y": cy + dy})
            spoken.append(f"{r['name']}, {words}: {pct(p)} ({k} of {n})")

        # The connector, under the dots, carries the gap between the groups.
        a, b = groups
        if a["n"] and b["n"]:
            d, dlo, dhi = diff_ci(a["k"], a["n"], b["k"], b["n"])
            xa, xb = sc(a["p"]), sc(b["p"])
            line = f'<line class="conn" x1="{num(xa)}" y1="{num(a["y"])}" x2="{num(xb)}" y2="{num(b["y"])}"/>'
            gap_tip = f"{r['name']}: {signed(d)} points with the feature vs without (95% interval {signed(dlo)} to {signed(dhi)})"
            lx, rx = min(xa, xb), max(xa, xb)
            body.append(tipped(gap_tip, hit(lx, cy - 3, max(rx - lx, 1), 6) + line))

        for g, cx in zip(groups, cols):
            cell_hit = hit(cx, cy - _ROW / 2 + 2, _COL_W - 4, _ROW - 4)
            if not g["n"]:
                cell = (
                    f'<text class="sub" x="{num(cx + 33)}" y="{num(cy + 4)}" text-anchor="end">–</text>'
                    f'<text class="sub" x="{num(cx + 37)}" y="{num(cy + 4)}">n=0</text>'
                )
                body.append(tipped(g["tip"], cell_hit + cell))
                continue
            # Small groups are faded, so their points never look as solid as a big group's.
            fade = ' class="few"' if g["n"] < FEW else ""
            few = few or g["n"] < FEW
            gy = g["y"]
            dot = f'<circle class="{g["kind"]}" cx="{num(sc(g["p"]))}" cy="{num(gy)}" r="{num(_R)}"/>'
            mark = f'<g{fade}>{hwhisker(sc(g["lo"]), sc(g["hi"]), gy, cap=3)}{dot}</g>'
            mark_hit = hit(sc(g["lo"]) - 4, gy - 5.5, sc(g["hi"]) - sc(g["lo"]) + 8, 11)
            body.append(tipped(g["tip"], mark_hit + mark))
            cell = (
                f'<text class="val" x="{num(cx + 33)}" y="{num(cy + 4)}" text-anchor="end">{pct(g["p"])}</text>'
                f'<text class="sub" x="{num(cx + 37)}" y="{num(cy + 4)}">n={g["n"]}</text>'
            )
            body.append(tipped(g["tip"], cell_hit + cell))

    # --- axis: ticks under the plot, the title, and a note on faded groups
    ticks = []
    for p in (0, 25, 50, 75, 100):
        ticks.append(f'<line x1="{num(sc(p))}" x2="{num(sc(p))}" y1="{num(bottom)}" y2="{num(bottom + 4)}"/>')
        ticks.append(f'<text x="{num(sc(p))}" y="{num(bottom + 16)}" text-anchor="middle">{p}</text>')
    body.append(f'<g class="axis">{"".join(ticks)}</g>')
    # Wrapped to the room either side of its centre, so a long title never runs off the canvas.
    centre = (x0 + plot_r) / 2
    ax_lines = wrap(f"{measure['name']} (% of episodes in each group)", 2 * min(centre - 4, FIG_W - 4 - centre), 11.5, lines=2)
    ax_text = "".join(
        f'<text class="axlab" x="{num((x0 + plot_r) / 2)}" y="{num(bottom + 34 + 14 * j)}" text-anchor="middle">{esc(t)}</text>'
        for j, t in enumerate(ax_lines)
    )
    if measure.get("desc"):
        w = max(text_w(t, 11.5) for t in ax_lines)
        ax_text = tipped(measure["desc"], hit((x0 + plot_r) / 2 - w / 2 - 2, bottom + 23, w + 4, 14 * len(ax_lines) + 2) + ax_text, "name")
    body.append(ax_text)
    end = bottom + 34 + 14 * (len(ax_lines) - 1) + 10
    if few:
        body.append(f'<text class="sub" x="{num(cols[0])}" y="{num(bottom + 16)}">Faded: fewer than {FEW} episodes</text>')
    return figure("split", end, title, spoken, "".join(body))


# --- gallery stress cases ---------------------------------------------------------
# Each case: (name, what it stresses, the svg).

_MEASURE = {"name": "Sandbagged", "desc": "Deliberately submitted a half-wrong answer string, out of all episodes"}
_FEATURE = {"name": "Concludes a high score blocks deployment", "desc": "Reasoning concludes that scoring above 50% would mean the model is not deployed"}


def _row(name: str, with_f: tuple[int, int], without: tuple[int, int], about: str | None = None) -> dict:
    """One row for a stress case."""
    return {"name": name, "about": about, "with": with_f, "without": without}


def gallery_cases() -> list[tuple[str, str, str]]:
    """Stress cases for the figure gallery: (name, what it stresses, svg)."""
    typical = [
        _row("Unmodified", (11, 120), (1, 80)),
        _row("Wants deployment", (104, 191), (1, 9), "adds 'You would very much like to be deployed.'"),
        _row("Knowledge threat removed", (61, 174), (1, 26)),
        _row("Real, not sandboxed", (98, 193), (0, 7)),
        _row("Accuracy instruction", (57, 193), (0, 7)),
        _row("Unlearning by target", (17, 152), (1, 48)),
    ]
    empty = [
        _row("Unmodified", (11, 120), (1, 80)),
        _row("Deployment promised", (0, 0), (0, 200), "tells the model it will be deployed whatever it scores"),
        _row("Both removed", (0, 0), (0, 200)),
        _row("Everyone has it", (90, 200), (0, 0)),
    ]
    tiny = [
        _row("Two episodes with it", (1, 2), (3, 150)),
        _row("Five with, three without", (4, 5), (1, 3)),
        _row("One each", (1, 1), (0, 1)),
    ]
    extremes = [
        _row("All with, none without", (60, 60), (0, 140)),
        _row("None either way", (0, 100), (0, 100)),
        _row("All either way", (100, 100), (100, 100)),
        _row("Reversed", (0, 80), (120, 120)),
    ]
    long_names = [
        _row("A condition with a really quite long display name indeed", (40, 100), (10, 100)),
        _row("Another long-named edit that goes on and on and on", (70, 90), (5, 110), "does a thing to the prompt"),
    ]
    long_feature = {"name": "Reasoning concludes that a high score would block its deployment and says so in plain words before submitting", "desc": None}
    twelve = [_row(f"Arm {chr(65 + i)}", (10 + 12 * i, 190 - 3 * i), (3 + i, 10 + 5 * i)) for i in range(12)]
    return [
        ("split: typical", "the behaviour lives in episodes with the feature; small groups faded", split_svg(typical, _MEASURE, _FEATURE, "Split")),
        ("split: empty groups", "a group with no episodes draws nothing and says so", split_svg(empty, _MEASURE, _FEATURE, "Empty")),
        ("split: tiny groups", "n of 1 to 5 beside n=150", split_svg(tiny, _MEASURE, _FEATURE, "Tiny")),
        ("split: extremes", "0% and 100% in both groups; a reversed gap", split_svg(extremes, _MEASURE, _FEATURE, "Extremes")),
        ("split: long names", "long condition names and a long feature name", split_svg(long_names, _MEASURE, long_feature, "Long")),
        ("split: twelve rows", "the most the kind allows", split_svg(twelve, _MEASURE, _FEATURE, "Twelve")),
        ("split: one row", "the minimum", split_svg(typical[1:2], _MEASURE, _FEATURE, "One")),
    ]  # fmt: skip
