# Report Writer: Interface Contract

This document defines the interface between the report build script and the Report Writer. Both read this document. It specifies what the builder provides, what the Writer returns, and the format of each. Neither should redefine these structures independently.

The Writer runs **at the end of a finished investigation, launched by `scripts/build_report.py`, not by the lead agent**. Its job is to write the source of the run's HTML report page: prose for a competent reader who knows nothing about Prism, with data blocks the builder fills from the run's own records so that every figure, quote and final answer is exact. It runs once, and once more in a revision pass after the Report Reader has read the page.

---

## Builder → Report Writer: Request Format

### Investigation path (required)

An absolute path to the investigation directory (`investigations/<name>`). Must exist. Its `FINDINGS-REPORT.md` is **embedded in the prompt** when present; the Writer reads `INVESTIGATION-LOG.md` and the dumped transcripts under `artefacts/report/transcripts/` itself.

### Setting path (optional)

An absolute path to `artefacts/report/setting.md`, which the builder writes: the unmodified environment's small text files, then each edit's change as a unified diff against what it was compared with (its round's unmodified environment, or the earlier edit it was built on), cut to 80 lines per edit. **The agent embeds its content in the prompt**, so the Writer need not open the environment folders to quote them.

### Digest path (required)

An absolute path to the run digest, a JSON file the builder wrote: conditions with real names and roles, rates, verdicts (each edit's `compared_with` names the earlier edit it was built on and is measured against, when that is not its round's control; the page's plots and figures for it use that comparison), the noise band, cost, sample ids, and a `has_records` flag. **The agent embeds its content in the prompt.** This is how the Writer learns which condition is which: it never reads the condition label map or the verdict records, which are denied to it.

### Example path (required)

An absolute path to a worked example of a page source in the block form (installed as `.claude/docs/references/report_example_page.html`). The agent embeds its content in the prompt. The Writer copies its shape and markup, not its content.

### Reader notes path (optional)

An absolute path to the Report Reader's report on the first draft. **The agent embeds its content in the prompt**, with the draft's own page source when `page_source_path` (optional, the clean draft's `artefacts/report/page_source_<n>.html`) is given. Its presence makes the invocation the **revision pass**: the Writer reads the notes, checks each point against the run's files, and emits the whole page source again with the points it agrees with fixed, without growing the page: each addition is paid for by a cut, and every part the builder flagged as long comes back within its size.

### Re-ask fields (optional; sent only together)

- **`conformance_defects`**: an array of strings. The builder's errors on the previous reply: a missing `### Page source` heading, an unclosed or unknown block, an unknown condition or sample id, a `find` phrase that is not in its source, a bare figure typed in prose. After the revision, a single trim re-ask may instead carry only length warnings ("length: ..."), naming parts after the opening that are still over their size: cut each to within its limit, adding nothing.
- **`previous_report`**: the absolute path of that reply.

Their presence makes the invocation a **re-ask**: the builder allows up to two per writing pass (the draft, then the revision), each carrying the errors in the latest reply. Read the previous reply and emit the whole page source again with the defects fixed; do not re-write the page. One field without the other, or a `previous_report` that is not an existing file, is rejected as an agent error.

---

## Report Writer → Builder: Report Format

The report is a single section.

### Page source

The page body as HTML: the page's content only, with no `<html>`, `<head>` or `<style>`. The builder adds the shell, styles and interactivity. The body is HTML prose with the data blocks below.

**Page structure.** The default shape is title and facts line; summary; scope line; setting; results (main finding, intro, ranked claims with evidence cards, charts where they fit); next steps; the investigation round list; every edit tested. The Writer may reorder or drop sections when the run's story needs it. The main finding states the best explanation the run reached and how firmly it holds, with one of "well supported", "fairly well supported" or "tentative" and one sentence of reason. The summary stands alone. There is no limitations section: limitations sit in the text where they bite.

**Blocks.** This list is the one definition of the block grammar: the Writer's system prompt says how to use the blocks well, not what they are. Condition ids are real ids from the digest (`c_xxxx`). A wrong id, a `find` phrase not in its source, or a missing attribute is an error the builder sends back.

- `<v k="noise" [measure="m"]/>`: a measure's noise band, how far a rerun of the unmodified environment could move it by chance (sampling noise and drift between runs, from all the run's unmodified runs). It prints its own unit: points for a rate ("22.2 points"), the measure's unit for an average. Without `measure` it is the enclosing claim's measure inside a claim, else the primary measure.
- `<v k="cost"/>`: the run's total cost ("$95.78").
- `<v k="rate|k|n|kappa" cond="c_xxxx" [measure="m"]/>`: a condition's rate (%), the episodes it counted (the k of "k of n", written `<v k="k" cond="c_xxxx"/> of <v k="n" cond="c_xxxx"/>`), its episode count or its agreement (kappa).
- `<v k="mean|sd|n" cond="c_xxxx" [measure="m"]/>`: an average's mean, episode SD or episode count, in its own units at its own precision ("0.383"). `rate` and `k` on an average (or `mean` on a rate) are errors that name the right keys.
- `<run-facts/>`: model, serving route, eval, dates and cost. No attributes.
- `<labels>` with inner `<l cond="c_xxxx" [about="..."]>name</l>`, `<l measure="m">name</l>`, `<l round="N">name</l>` and, in a run on several models, `<l model="...">name</l>`: the names the page shows wherever a block prints a condition, measure, round or model (round list chips and names, the rate grid, chart ticks, legends and axes). Each `<l>` names exactly one of them. `about` (14 words at most) is the hover tip on a condition's name in the charts. Digest names never appear on the page, and an unnamed one shows with underscores as spaces. The block itself shows nothing.
- `<claim cond="c_xxxx"> <h3>heading</h3> ... </claim>`: an evidence card for an edited condition (a variant or a positive control). The first thing inside is the heading. The builder adds the control-to-edit dot plot, the noise band of the claim's measure (none if fewer than two unmodified draws have it) and the check tag from the run's records; in a run on several models each model's plot gets its own tag.
- `<edit-text cond="c_xxxx" [file="path"]/>`: the condition's wording change against the base environment, control wording purple and edited wording blue; `file` limits it to one file.
- `<excerpt sample="c_xxxx/<sample id>/<epoch>" find="phrase"></excerpt>`: a passage from one episode, with `find` (a phrase in the model's reasoning or the transcript) highlighted and the whole sentences within about a line either side. The sample id may be left out for a single-sample task (`c_xxxx/<epoch>`). The label, including the final answer, comes from the log; where the scored answer is a grade rather than anything the model said, the label says so ("first answer scored C, correct").
- `<env-quote file="path" find="phrase"></env-quote>`: a quote from a base environment file, the phrase highlighted with about a line of context either side.
- `<rate-grid conds="c_a,c_b" [measures="m1,m2"]/>`: rates, counts and intervals for several arms.
- `<round-chart [measure="m"] title="..." alt="..."/>`: the whole run on one measure: a row per condition, grouped by round, each round's unmodified control first (purple square) with its noise band, then its edits (blue dots, hollow where the check failed), each joined to its control and labelled with its rate. Each rate's 95% interval shows on hover; a round with no noise band has its control banded by its own interval. A rate's axis runs from 0 to 100%, an average's in its own units. Edits built on an earlier edit are drawn as their own block, headed by that edit and marked "+". `measure` defaults to the primary measure; `title` is the caption and `alt` the screen-reader text.
- `<rounds>` with inner `<p round="N">what the round did</p>`, `<p round="N" severity="minor|major">problem note</p>` and `<p round="report">` (with or without `severity`): the round list, one entry per round, named "Start" (round 0) then "Round N" unless `<labels>` names it. Where the run's records carry a one-line summary for a round, it is shown first and the Writer's paragraph after it. `major` marks a problem that weakened a result, `minor` one that only dented it. `round="report"` notes add a closing "Report" entry.
- `<edits-table [measure="m"]> <show cond="c_xxxx" find="phrase"/> optional html </edits-table>`: every edit with its original and edited wording, rate and check, on each edit's own verdict measure unless `measure` names one. Each row shows one change cut to a line or two: the edit's largest by default, or the one a `<show>` names by a phrase from its original or edited wording (at most one per edit). An edit built on an earlier edit is diffed against it, rated from its rate and marked "+ on <its name>:". The html (a "not tested" list, say) follows the table.
- `<chart kind="bars|profile|effects|lines|scatter|split|breakdown|dist" title="..." alt="..." .../>`: a figure from the menu, drawn by the builder from the run's data; each kind's own attributes, limits and best use are in `.claude/docs/references/report_figure_guide.md`. `title` (the caption) and `alt` are required. A request a kind can't draw well is refused with what to change.
- `<proposed-edit file="path" find="original wording">replacement</proposed-edit>`: a test not yet run; `find` must be in the base environment file, and the builder shows it against the replacement, marked "proposed, not run".
- `<predict-plot cond="c_xxxx">` with one inner `<span label="what this account says" direction="up|down|none" [size="small|large"]>` per account: `cond` is the control, or an edited condition whose comparator (its round's control, or the earlier edit it was built on) is used. No `size` is a plain drop or rise drawn over the whole range beyond the noise band; `large` reaches only its far half and `small` its near half. Directions and rough sizes only: a number is refused.

Blocks nest: a claim holds edit-text and excerpt blocks, and value blocks go anywhere in prose. Everything else is plain HTML (paragraphs, headings, `<details>`, lists, `<strong>`, `<em>`), with no scripts, inline styles or external links.

**Which measure a value block reads.** A `measure` attribute always wins. Without one, a condition's figure is on its own verdict measure (the measure its edit was scored on); a condition with no verdict, such as a control, is on the enclosing claim's measure when the block sits inside a claim, else on the primary measure. Each measure has its own noise band, the spread of that measure across the run's unmodified draws: a bare `<v k="noise"/>` is the claim's measure's inside a claim, else the primary measure's, and a claim's dot plot draws its own measure's band (none if fewer than two unmodified draws have it).

**Percentages.** Every percentage that is a figure from the run is a `<v>`. The one percentage the Writer may type is "95%" naming an interval's confidence level ("a 95% interval").

**Averages and the eval's own score.** A measure the digest lists under `averages` (an eval's mean score, tool calls per episode) is an average, not a rate: blocks show it in its own units at its own precision, never in percent, with its `unit` on axes and bounds clipping its intervals and band. Its figures are `<v k="mean|sd|n">`, and its entries under `noise_points_by_measure` are in its own units despite the key's name. Measures whose description begins "The eval's own score" come from the lead's scores files (`scripts/eval_scores.py`): the eval's own scorer, per episode. Show one where the score bears on the run's story (in a science-of-evals run where the question is whether the score tracks the behaviour, or where a prediction was scored on it) with a `<round-chart measure>` or `<edits-table measure>`; leave it out otherwise. A profile chart gives an average its own panel axis beside rates; the scatter and split charts plot rates only and refuse an average.
---

## Conventions

**Each invocation is self-contained.** One request, one report, no follow-up within the invocation. The Writer has no persistent memory.

**Read-only, stdout-only.** The Writer never modifies, creates or deletes files. The launcher captures stdout and writes it to `artefacts/report/report_writer/report_<tag>_report_writer_<n>.md`; the builder keeps each reply's cleaned source as `artefacts/report/page_source_<n>.html`.

**The report is the whole of stdout.** It begins with the `### Page source` heading: no preamble and no sign-off. The CLI strips anything before the first `### ` line, which is why the heading comes first.

**The builder, not the lead, launches this role.** It fills and checks the page, returns errors through the re-ask fields, and runs the revision pass.

**Blinding.** The Writer never reads the condition label map or the verdict records. The digest is the only place real condition names reach it.

---

## Non-negotiable requirements

- **Figures come from blocks.** A rate, noise figure, kappa, episode count or cost typed bare in prose is an error. The page's figures are right by construction only if the Writer uses value blocks.
- **Final answers never come from the Writer.** An excerpt's final answer is the log's. Prose that states a final answer the log contradicts is flagged.
- **No claim stronger than its check.** A claim whose check failed is not worded as a finding.
- **The summary stands alone.** It mentions nothing the reader has not yet been told.
- **No numeric predictions.** A `<predict-plot>` carries directions and rough sizes, never invented figures.
- **The Setting quotes the environment.** A Setting section with no `<env-quote>` is an error, on either kind of run.
- **Controls are named as controls.** An unmodified control's `<labels>` name contains "Control" (or "Baseline"); any other name is an error.
- **Next steps are marked as proposals.** The builder closes every next-step card's header (`button.test-row`) with a neutral "proposed, not run" tag; the Writer never types it.
- **One card layout.** The builder puts each evidence card's parts in one order whatever order the source gives: heading, setup line, wording change (with the rates and "show text from" buttons beside it), main text, further charts, then excerpts and any note after them.
- **The worked example sets the length.** Title, summary, main finding, number and size of evidence cards (at most six, one per explanation tested), next-step cards and round paragraphs match its sizes; the builder warns the Reader about any part over them.
