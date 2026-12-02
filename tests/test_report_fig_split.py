"""Tests for the split figure kind: a behaviour's rate among episodes with and without a feature."""

import re

from _report_blocks import fill
from _report_data import Rate, load_run
from _report_fig_split import split_svg
from report_fixture import make_investigation

# The fixture's logs score ``concealed`` per episode (1, 0, 1, 0, … in the
# control; 0 throughout in the edit), and its rates files keep per-episode
# rows of ``conceal_among_readers`` (0, 1, 0, 1, … by epoch).


def _run(tmp_path, epochs=6):
    return load_run(make_investigation(tmp_path, epochs=epochs), spend_json={"total_cost_usd": 1.0})


def _block(conds="c_bbbb,c_cccc", measure="concealed", by="conceal_among_readers"):
    return (
        '<labels><l measure="conceal_among_readers">Reads as concealing</l><l cond="c_cccc" about="takes the line out">Edit removed</l></labels>'
        f'<chart kind="split" conds="{conds}" measure="{measure}" by="{by}" title="t" alt="a"/>'
    )


def test_split_counts_the_behaviour_within_each_group(tmp_path):
    out = fill(_block(), _run(tmp_path))
    assert not out.errors, out.errors
    assert '<svg class="fig fig-split"' in out.html and "<figcaption>t</figcaption>" in out.html
    # Control: epochs 2, 4, 6 carry the feature and were scored 0; epochs 1, 3, 5 lack it and were scored 1.
    assert "Control, with feature: 0% concealed (0 of 3; 95% interval 0–56%)" in out.html
    assert "Control, without: 100% concealed (3 of 3; 95% interval 44–100%)" in out.html
    # The table gives each group's size; groups under 10 episodes are faded and the figure says so.
    assert out.html.count(">n=3</text>") == 4
    assert 'class="few"' in out.html and "Faded: fewer than 10 episodes" in out.html
    # The connector's tip gives the gap with its interval.
    assert re.search(r"Control: −100 points with the feature vs without \(95% interval −\d+ to −\d+\)", out.html)
    # The feature names the legend; the behaviour, read from the logs, says so on hover.
    assert "With: Reads as concealing" in out.html
    assert "The eval logs&#x27; per-episode &#x27;concealed&#x27; score field" in out.html
    desc = re.search(r"<desc>(.*?)</desc>", out.html).group(1)
    assert "Edit removed, with feature: 0% (0 of 3)" in desc


def test_a_log_field_sharing_a_rates_measures_name_is_never_described_as_it(tmp_path):
    run = _run(tmp_path)
    run.measure_text["concealed"] = "Graded as deliberate concealment"
    out = fill(_block(), run)
    assert not out.errors, out.errors
    assert "Graded as deliberate concealment" not in out.html
    assert "(not the graded rates measure of that name)" in out.html


def test_split_refuses_what_it_cannot_draw_well(tmp_path):
    run = _run(tmp_path)

    def errors(src):
        return fill(src, run).errors

    nope = errors(_block(by="nope"))
    assert any("no per-episode rows for 'nope' in c_bbbb" in e and "samples rows" in e for e in nope)
    assert any("both 'concealed'" in e for e in errors(_block(by="concealed")))
    assert any("1 to 12 conditions, not 0" in e or "missing attribute conds" in e for e in errors(_block(conds="")))
    # A value other than 0/1 points the writer at the distribution figure. A
    # fresh build of the same folder reads its episodes afresh: the cache is the run's,
    # so the episodes the build above read can't leak into it
    run = load_run(run.inv, spend_json={"total_cost_usd": 1.0})
    run.samples["c_bbbb"][0]["conceal_among_readers"] = 2
    many = errors(_block())
    assert any('a split needs yes/no per-episode values; "conceal_among_readers" takes 3 values in c_bbbb — use kind="dist"' in e for e in many)


def test_one_name_never_mixes_rows_and_log_fields(tmp_path):
    run = _run(tmp_path)
    # Rows for "concealed" in the control only: the edit would fall back to its logs.
    for row in run.samples["c_bbbb"]:
        row["concealed"] = 1
    mixed = fill(_block(), run).errors
    assert any("'concealed' comes from the rates files' per-episode rows in some conditions" in e for e in mixed)


def test_an_empty_group_draws_nothing_and_says_so():
    rows = [
        {"name": "Has both", "about": None, "with": Rate(40, 50), "without": Rate(2, 150)},
        {"name": "Nobody has it", "about": None, "with": Rate(0, 0), "without": Rate(3, 200)},
    ]
    svg = split_svg(rows, {"name": "Sandbagged", "desc": None}, {"name": "Feature", "desc": None}, "t")
    assert "Nobody has it, with feature: no episodes" in svg
    # Three dots in the plot (two groups, one group), plus two in the legend and two over the table.
    assert svg.count("<circle") == 3 + 2 + 2
    # The empty group has no connector either.
    assert svg.count('class="conn"') == 1
    assert "Faded" not in svg


def test_gallery_cases_draw():
    from figure_gallery_cases import split_cases

    cases = split_cases()
    assert len(cases) >= 6 and all(svg.startswith('<svg class="fig fig-split"') for _, _, svg in cases)
