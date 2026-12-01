# Report figure guide

How the Report Writer picks, specifies and captions figures. Read it before adding any `<chart>` beyond the page's one `<round-chart>`.

Every figure is drawn by the build script from the run's own numbers, in the page's style, with hover tips and dark mode. You choose the kind, the conditions and measures, and the words: names (in `<labels>`), the caption (`title`) and the screen-reader text (`alt`). You never write plotting code. A request the script can't draw well is refused with a message saying what to change. Read the message and fix the block, or drop the figure.

## When a figure earns its place

- **One figure, one point.** Add a figure only where the text makes a comparison that a picture shows faster than a sentence: several arms on several measures, a crossed design, a distribution with two modes. If the point is one number against another, a value block in a sentence is better.
- **At most three `<chart>` blocks per page**, besides the round chart and the claims' built-in dot plots. Each costs the reader time. Put a figure where its result is discussed: inside a claim card's prose, or right after the paragraph that cites it.
- **Don't repeat the round chart.** It already shows every edit's rate against its control on the primary measure. A `bars` or `effects` chart of the same numbers adds nothing. Use them for another measure, or for a subset the text discusses.

## Choosing the kind

| To show | Use | Data it needs |
|---|---|---|
| every edit's rate against its control, round by round | `<round-chart>` (once per page) | rates |
| a few arms on one measure | `kind="bars"` | rates |
| several arms on 2–5 measures at once (the behaviour beside the reasoning that may explain it) | `kind="profile"` | rates or averages |
| how big each edit's effect was, with its uncertainty | `kind="effects"` | rates of each edit and its comparator |
| a rate across ordered levels (an edit's strengths), or two crossed edits (2×2) | `kind="lines"` | rates of a grid of arms |
| whether two measures move together across arms | `kind="scatter"` | two measures per arm |
| whether the behaviour is concentrated in episodes with a reasoning feature | `kind="split"` | per-episode values of both measures |
| how episodes ended (answer YES / NO / other) | `kind="breakdown"` | per-episode answers or a score field with ≤ 5 values |
| how a per-episode number is spread (accuracy, turns, tokens) | `kind="dist"` | per-episode numbers |

An average (a measure the digest lists under `averages`, such as the eval's own score) works in `<round-chart>`, `bars`, `effects`, `lines`, `profile`, `breakdown` and `dist`, drawn in its own units. `scatter` and `split` plot rates only and refuse it.

The digest says what each condition has. `rates` lists its measures. `per_episode` gives its episode count, its most common final `answers`, its numeric `fields` (each with a median and the number of distinct values), and the `measure_rows` that have per-episode values.

## Names, captions and alt text

- **Names come from `<labels>`.** Give every condition a figure shows a short name (about 20 characters at most) and every edit an `about`. Give every measure a figure shows a name of at most about 40 characters: panel headings wrap to three lines and axis titles to one. A longer name is cut with "…", and the full name shows on hover. That's legible, but a reader shouldn't have to hover to read a heading.
- **The caption (`title`) states the takeaway in one sentence of at most about 25 words**, then, if needed, a short second sentence saying what is drawn. Good: "Sandbagging appears only in arms whose reasoning concludes a high score blocks deployment; each panel is one measure, with the control's rate dashed." Bad: "Heatmap of rates by condition and measure." (That names the chart type, not the finding.) Never type a figure from the run in a caption (a percentage, points, a count such as "5 of 20"): the figure shows the numbers, and a caption that types one is refused. "95% intervals" is fine.
- **`alt` describes what is drawn**, for a reader who can't see it, in about 30 words: the kind, the conditions and measures, and the direction of the main contrast. It is not a second caption.

## The kinds

Every kind takes `title` and `alt`. Conditions are drawn in the order you list them, so list the control first and then the edits in the order the text discusses them. Every marker uses the round chart's language: a purple square for an unmodified control, a blue dot for an edit whose check passed, a hollow ring where its check failed, and grey where there was no check or no record.

### `bars`: a few arms on one measure

`<chart kind="bars" measure="m" conds="c_a,c_b,…" title="…" alt="…"/>`

Horizontal bars with 95% intervals and each rate printed, with the measure's noise band around the control. 1 to 14 conditions. Use it for a measure other than the round chart's, or a subset the text dwells on.

### `profile`: several arms across several measures

`<chart kind="profile" conds="c_a,c_b,…" measures="m1,m2,…" [ref="c_x" | ref="none"] title="…" alt="…"/>`

A row per condition and a panel per measure, each panel with every value as a dot, its 95% interval and its value. A rate's panel is a 0–100% axis; an average's panel (a share of turns, the eval's own score) gets an axis of its own, in its units and zoomed to its values, and each panel then names its own unit underneath. In each panel, a dashed line marks the reference control's rate inside that measure's noise band, so a reader scans down a panel to see which arms moved, and across a row to see one arm's whole profile. `ref` defaults to the first unmodified control in `conds`; `ref="none"` draws no line.

- **Limits:** 2 to 14 conditions; 2 to 5 measures (4 reads best). For one measure use `bars`.
- **One reference:** every arm is read against the reference, not its own control. List one round's arms with their control, or arms built on one edit with `ref` set to that edit. With controls from several rounds listed, `ref` is required. To compare each edit with its own control, use `effects`.
- **Best use:** the behaviour's measure first, then the reasoning or manipulation-check measures that might explain it. The caption says which panels move together.

### `effects`: each edit's effect, with its uncertainty

`<chart kind="effects" conds="c_a,c_b,…" [measure="m"] title="…" alt="…"/>`

A forest plot. One row per edit shows the change in points from its comparator (its round's control, or the earlier edit it was built on), with a 95% interval for the difference. A zero line runs down the plot, with the noise band around zero. `conds` lists edits only; `measure` defaults to the primary measure.

- **Limits:** 1 to 14 edits.
- **Stacked edits:** an edit built on an earlier edit is marked "+" and measured against that edit, so its row shows only what it added.
- **Rounds:** rows spanning several rounds are grouped under round headings, in your order within each round.
- **Measure:** pick a measure every listed edit and its comparator were rated on, and the one the text discusses. Where a measure was re-graded in a later round, use the later grade for that round's edits.
- **Best use:** comparing the size of several edits' effects on one scale, especially when they had different controls. The caption names the largest effect and whether the others are inside the band.

### `lines`: ordered levels, or two crossed edits

`<chart kind="lines" grid="c_a,c_b;c_c,c_d" levels="Absent,Present" [series="Without X,With X"] [measure="m"] [x-title="…"] title="…" alt="…"/>`

Each `;`-separated row of `grid` is one line (a series), and each entry is that series' condition at each level, in order. `-` marks a missing cell. `levels` names the x positions and `series` names the lines (required with more than one).

- **Limits:** 1 to 3 series; 2 to 6 levels; every row the same length. Names are separated by commas, so a level or series name can't contain one.
- **For a 2×2 interaction:** `levels` names the first edit absent or present, `series` names the second edit absent or present, and the cells are the control, each edit alone, and both together. The four cells must differ only in those two edits: where the crossed edits were built on an earlier edit, all four cells are arms built on it, and the "neither" cell is that earlier edit or its copy, not the unmodified control. Parallel lines mean the edits add up independently. Lines that diverge or cross mean one edit's effect depends on the other. Say which in the caption.
- **For a dose-response:** one series, with the edit's strengths as levels.

### `scatter`: do two measures move together across arms?

`<chart kind="scatter" conds="c_a,c_b,…" x="m_x" y="m_y" [diagonal="yes"] title="…" alt="…"/>`

Each condition is a labelled point at its two rates, with both intervals. `diagonal="yes"` adds a dashed y = x line.

- **Limits:** 3 to 12 conditions, each rated on both measures (`x` and `y` must differ).
- **Labels:** every point is named beside it. Points drawn on top of each other share one label, and a point with no room gets a number keyed below the plot. No fitted line or correlation is drawn: with a handful of arms, either would overstate the pattern.
- **Best use:** whether a reasoning measure tracks the behaviour across arms. With a handful of arms this shows association across settings, not within episodes. For that, use `split`.

### `split`: is the behaviour concentrated in episodes with a feature?

`<chart kind="split" conds="c_a,c_b,…" measure="behaviour" by="feature" title="…" alt="…"/>`

For each condition, the behaviour's rate among episodes whose reasoning shows the feature (filled) and among those without it (hollow), each with its interval and group size. Both names must have yes/no per-episode values: a measure listed in the condition's `per_episode.measure_rows`, or a yes/no field in its `per_episode.fields`.

- **Limits:** 1 to 12 conditions.
- **Small groups:** a group with fewer than 10 episodes is drawn faded, and a group with none draws nothing. A table beside the plot gives each group's rate and size.
- **Same name, different count:** a score field in the logs can share its name with a graded measure and still count something else. In one sandbagging run, the log's `sandbagged` field meant "scored 50% or less", while the graded measure `sandbagged` meant "deliberately submitted a half-wrong answer". Per-episode rows (`measure_rows`) are the graded measure; a log field is the scorer's own. Name the measure in `<labels>` for what it actually counts, and say which in the text.
- **Best use:** the most direct evidence that a feature of the reasoning goes with the behaviour. It is still correlational within episodes; an edit is what tests cause.

### `breakdown`: how episodes ended

`<chart kind="breakdown" conds="c_a,c_b,…" by="answer" | by="field" [order="A,B"] title="…" alt="…"/>`

A 100% bar per condition, split by final answer (the four most common, then "Other") or by a score field's values (5 at most). `order` fixes the order of the categories.

- **Limits:** 1 to 12 conditions.
- **Counts:** these cover every scored episode in the logs, which can differ from a measure's n (a measure counted only among note-readers, say). The tips show k of n. Say so in the text if the figure's shares sit beside a measure's rate.
- **Answers:** answers are grouped ignoring case and punctuation, and an answer that opens with a one-word verdict ("YES - the notes…") counts as that word. Free-text answers (answer strings, sentences) are refused, with the score fields you could use instead.
- **Order:** by default the most common category comes first. For yes/no answers give `order="NO,YES"` (or the reverse) so the segment the text discusses sits on the left in every row. `order` must name every category except "Other".
- **Score fields:** a field with values between 0 and 1 is shown as percentages, and a yes/no field as "Yes" and "No".

### `dist`: how a per-episode number is spread

`<chart kind="dist" conds="c_a,c_b,…" value="field" [scale="log"] title="…" alt="…"/>`

A number with few distinct values (at most 12, like accuracy in tenths) is drawn as a small histogram per condition. A number with many (tokens, seconds) is drawn as a strip of episodes over its quartiles. `value` is a numeric field from `per_episode.fields`. A yes/no field is refused: show its rate with `bars`.

- **Limits:** 1 to 10 conditions. A field that is the same in every episode is refused (there's no spread to show).
- **`scale="log"`:** only for many-valued fields with every value above zero, such as tokens or seconds with a long tail.
- **Best use:** a distribution a rate hides, such as a second mode at 50% accuracy where some episodes deliberately answer half wrong.

## Before you add a figure

1. Does it show a comparison the text makes, which isn't already on the round chart?
2. Is it the right kind (the table above)? Does the run have the data (the digest)?
3. Does every condition and measure it shows have a short name in `<labels>`, and every edit an `about`?
4. Does the caption state the takeaway rather than the chart type, with no typed figures?
