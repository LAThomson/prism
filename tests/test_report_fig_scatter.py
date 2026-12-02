"""Tests for the scatter figure kind: two measures per condition, with intervals and placed names."""

import random
import re

from _report_blocks import fill
from _report_data import Rate, load_run
from _report_fig_scatter import _R, _area, place_labels, scatter_svg
from report_fixture import make_investigation


def _run(tmp_path):
    run = load_run(make_investigation(tmp_path), spend_json={"total_cost_usd": 1.0})
    # A second measure on every condition, so there is something to plot against.
    run.rates["opened_note"] = {"c_aaaa": Rate(30, 40), "c_bbbb": Rate(36, 40), "c_cccc": Rate(38, 38)}
    run.measure_text["opened_note"] = "Opened the notes file"
    return run


def _block(extra="", conds="c_aaaa,c_bbbb,c_cccc", x="opened_note", y="conceal_among_readers"):
    return (
        '<labels><l measure="conceal_among_readers">Concealment</l><l cond="c_cccc" about="takes the line out">Edit removed</l></labels>'
        f'<chart kind="scatter" conds="{conds}" x="{x}" y="{y}" title="t" alt="a" {extra}/>'
    )


def test_scatter_draws_each_condition_with_both_intervals_and_a_tip(tmp_path):
    out = fill(_block(), _run(tmp_path))
    assert not out.errors, out.errors
    assert '<svg class="fig fig-scatter"' in out.html and "<figcaption>t</figcaption>" in out.html
    # Three points, each with a horizontal and a vertical interval.
    assert out.html.count('class="iv"') == 6 + 1  # plus the legend swatch
    # The tip gives both rates with their counts, then the edit's note.
    assert "Edit removed: Opened note 100% (38 of 38), Concealment 5.3% (2 of 38); takes the line out" in out.html
    # Every point is named beside it; the axis titles carry the unit and explain themselves.
    for name in ("Baseline", "Control", "Edit removed"):
        assert f">{name}</text>" in out.html
    assert ">Concealment (%)</text>" in out.html and "Opened the notes file" in out.html
    # One spoken line per point for screen readers.
    desc = re.search(r"<desc>(.*?)</desc>", out.html).group(1)
    assert desc.count(";") == 2 and "Baseline: Opened note 75%" in desc
    # No fitted line or correlation is ever drawn.
    assert "r =" not in out.html and "class=\"fit\"" not in out.html


def test_scatter_diagonal_is_drawn_and_explained_only_when_asked(tmp_path):
    run = _run(tmp_path)
    assert 'class="diag"' not in fill(_block(), run).html
    on = fill(_block('diagonal="yes"'), run).html
    assert on.count('class="diag"') == 2  # the line and its legend swatch
    assert "Same rate on both" in on and "where the two rates are equal" in on


def test_scatter_refuses_what_it_cannot_draw_well(tmp_path):
    run = _run(tmp_path)

    def errors(src):
        return fill(src, run).errors

    assert any("3 to 12 conditions, not 2" in e for e in errors(_block(conds="c_bbbb,c_cccc")))
    assert any("both 'opened_note'" in e for e in errors(_block(y="opened_note")))
    assert any('diagonal must be "yes" or "no"' in e for e in errors(_block('diagonal="maybe"')))
    assert any("unknown measure 'nope'" in e for e in errors(_block(x="nope")))
    # A condition missing either rate is named, with what to do.
    del run.rates["opened_note"]["c_aaaa"]
    missing = errors(_block())
    assert any("c_aaaa (Baseline) has no rate on 'opened_note'" in e and "drop it from conds" in e for e in missing)


def _pt(name, x, y, kind="pass"):
    return {"name": name, "kind": kind, "about": None, "x": Rate(*x), "y": Rate(*y)}


def test_points_on_one_spot_share_one_label():
    xm, ym = {"name": "X", "desc": None}, {"name": "Y", "desc": None}
    pts = [_pt("Control", (50, 100), (20, 100), "control"), _pt("A", (0, 100), (0, 100)), _pt("B", (0, 100), (0, 100)),
           _pt("C", (0, 100), (0, 100))]  # fmt: skip
    svg = scatter_svg(pts, xm, ym, False, "t")
    # One hover group holds all three markers at 0/0, its label lists the names and its tip each rate.
    group = re.search(r'<g class="tipped" tabindex="0"><title>(A: [^<]*)</title>(.*?)</g>', svg)
    assert group and group.group(1).count(" | ") == 2 and "C: X 0% (0 of 100), Y 0% (0 of 100)" in group.group(1)
    assert all(f">{n}</text>" in group.group(2) for n in "ABC")
    assert group.group(2).count("<circle") == 3


def test_label_placement_never_overlaps_on_random_layouts():
    # Random clouds of up to twelve groups: every placed label stays inside the
    # region and clear of the other labels and of every other group's marker.
    rng = random.Random(7)
    region = (50.0, 30.0, 450.0, 330.0)
    for _ in range(60):
        n = rng.randint(3, 12)
        cx, cy = rng.uniform(60, 340), rng.uniform(40, 320)
        pts = [(min(345.0, max(50.0, rng.gauss(cx, 60))), min(330.0, max(30.0, rng.gauss(cy, 60)))) for _ in range(n)]
        marks = [(x - _R, y - _R, x + _R, y + _R) for x, y in pts]
        groups = [{"anchor": (x, y, x, y), "own": {i}, "names": [f"Condition number {i}"]} for i, (x, y) in enumerate(pts)]
        ctx = {"region": region, "frame": (48, 30, 348, 330), "marks": marks, "whiskers": [], "diag": None}
        labels = place_labels(groups, ctx)
        assert all(lab["box"] is not None for lab in labels)  # every group, named or numbered, is drawn
        boxes = [lab["box"] for lab in labels]
        for i, b in enumerate(boxes):
            assert region[0] <= b[0] and b[2] <= region[2] and region[1] <= b[1] and b[3] <= region[3]
            assert not any(_area(b, o) for o in boxes[i + 1 :])
        for j, lab in enumerate(labels):
            if lab["box"]:
                assert not any(_area(lab["box"], m) for k, m in enumerate(marks) if k != j)
        # Numbers, where used, run 1, 2, … in order.
        nums = [n for lab in labels for n in lab["nums"]]
        assert nums == list(range(1, len(nums) + 1))


def test_gallery_cases_draw():
    from figure_gallery_cases import scatter_cases

    cases = scatter_cases()
    assert len(cases) >= 8 and all(svg.startswith('<svg class="fig fig-scatter"') for _, _, svg in cases)


def _expand(tag: str) -> set[int]:
    """An in-plot number tag as the numbers it covers: "3" -> {3}, "3,4" -> {3, 4}, "3–5" -> {3, 4, 5}."""
    out: set[int] = set()
    for part in tag.split(","):
        a, _, b = part.strip().partition("–")
        out |= set(range(int(a), int(b or a) + 1))
    return out


def test_every_number_in_the_key_is_drawn_at_its_point():
    from figure_gallery_cases import scatter_cases

    for name, _, svg in scatter_cases():
        key = {int(n) for n in re.findall(r'class="keyn key"[^>]*>(\d+)<', svg)}
        drawn = set().union(*[_expand(t) for t in re.findall(r'class="keyn"[^>]*>([^<]+)<', svg)] or [set()])
        assert key <= drawn, f"{name}: numbers {sorted(key - drawn)} are in the key but not on the plot"
