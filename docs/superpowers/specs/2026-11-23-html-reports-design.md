# HTML reports for Prism runs: design

Written 2026-11-23 from the design conversation that began on 2026-11-17. Earlier notes are in `2026-11-20-prism-threads-design-notes.md`. The approved look is tab H of the report mock-up (https://claude.ai/artifact/LSsX5vSnz469vHBe2R5cVz, version 7). The approach behind it is explained at https://claude.ai/artifact/9UkUBdjkWvMwoguuB7xGfe. Louis read tab H as "pretty good" and gave detailed feedback on 2026-11-23. That feedback is folded in below; where it differs from tab H, this doc wins, and tab H is revised to match before it serves as the writer's worked example (§6, build order).

## 1. Why

Each Prism run ends with `FINDINGS-REPORT.md`. It is a complete record, but it's slow to read, and it repeats scaffold detail and Prism's own terms. Louis wants a page he can read in a few minutes and pass to a colleague. It should say what the model does, which explanations the evidence supports or dismisses, how sure we can be, and what to test next. The core results should be pleasant to read and to look at. Louis's own words: "simplicity and directness".

A second motive is accuracy. The tampering run's markdown report gave two quotes the wrong final answer and used a stale noise figure in one section. Fresh writers copied the first error. Wherever the page shows something the run measured, the figure must come from the run's files, not from a writer's retyping.

## 2. Goals, non-goals, anti-goals

**Goals**
- Every finished run, forensics or science-of-evals, gets one self-contained HTML page in its investigation folder.
- Every rate, count, edit wording, quote and final answer on the page is filled from the run's files.
- The page passes Louis's test: a reader of his competence would have no question or objection the page could have headed off.
- The page can also be built later for an old finished run, by hand.
- At the end of a run, the lead gives the user a link to the page, the same way it points to the investigation log and findings report. The link works for any Prism user, through a port forward when they work on a remote machine. The panel is an extra that most users won't have.

**Non-goals**
- Replacing `FINDINGS-REPORT.md`. It stays as the full record, and the page links to it.
- Explaining how Prism works. That moves to the Prism website (a separate queued item). The page keeps one plain line on method where a result needs it.
- A live dashboard. The page is built once, at the end of the run.

**Anti-goals** (failures even if the page technically works)
- Fill-in-the-blanks categories ("Outcome: partial account…"), AI-toned or tepid headings, or "X rather than Y" framing.
- Claims stronger than the evidence. In particular, a failed-check result written as though it showed something.
- A wall of text, or a limitations list at the end that undercuts everything above it.
- Numbers typed by hand that disagree with the run's data.

## 3. Constraints

- **Offline.** The page opens from disk with no network. All script and style is inline. Web fonts may be linked, with good system fallbacks, so the page still reads well offline.
- **No JavaScript runtime in the build.** The server has Python and uv, and no node. The builder is Python. It runs in the eval repo's environment (which has `inspect_ai`, needed to read logs) with matplotlib added by a pinned `uv run --with matplotlib==3.9.2`, so charts (§5.3) need no change to the user's eval repo.
- **Analyst results have no fixed shape.** In the tampering run, every round's results JSON nests its counts differently. The builder therefore reads rates only from a standard rates file the Analyst writes from now on (§5.1), never from the free-form results files.
- **Blinding.** Every sub-agent is denied the condition label map, because it ties condition ids to their roles. Any new file that does the same (the verdict record) must be denied to them too, and the report sub-agents get the de-blinded facts from the builder rather than reading those files.
- **Run type.** Both run types write `FINDINGS-REPORT.md` in `investigations/<name>/`, but with different sections (`diagnostician_responsibilities.md` §Phase 5, lines 394–421; `orchestrator_responsibilities.md`, lines 528–562).
- **Opaque condition labels.** Results files use blinded labels (`condition_Z`), so the builder must de-blind them through `CONDITION_LABEL_MAP_iterN.json`.
- **Panel is extra.** Most Prism users don't have Louis's panel, so nothing about reaching the page may depend on it. The panel's report button lives in the session-tracker mod in the dotfiles repo, and currently opens the markdown as text (`hooks/register.ts`, `openRunReport`). Changing it is a separate dotfiles item, queued on that repo's panel.
- **Session runs stay cold.** Nothing here may make `/diagnose` or `/orchestrate` sessions read the workflow memories.

## 4. Approaches considered

1. **The lead writes the HTML itself, freely.** This is the cheapest option. But numbers get retyped, the lead's context is long by the end of a run, and the report-writing habits Louis wants to drop come with it.
2. **A fixed template with slots.** This is consistent and easy to check. But runs tell different stories: one has a single decisive edit, another hits a floor. Fixed slots invite the fill-in-the-blanks writing Louis rejected.
3. **Free layout with data blocks (picked).** A fresh writer composes the page freely. Wherever it shows something the run measured or changed, it places a block naming the condition, sample or round. A Python builder fills each block from the run's files and checks all the prose numbers. This keeps the writing human and the data exact.
4. **Convert the markdown to HTML.** This is trivial to build, but it inherits everything about the markdown that made the page necessary.

Louis picked 3, and asked that a fresh sub-agent write the page rather than the lead.

## 5. Design

### 5.1 Pipeline

0. **During the run,** the lead writes a short verdict record at the end of each round (see "Verdict record" below).
1. The lead writes `FINDINGS-REPORT.md` as today, with one change: the "X rather than Y" contrast framing is removed from the required report sections. It can stay in the internal Phase 0 scope (see §5.8).
2. The lead runs `scripts/build_report.py investigations/<name>` as the last step of the run. Louis can also run it by hand on any finished run.
3. **Writer.** The script launches a new **Reporter** sub-agent (role `report_writer`) through the usual launcher's functions, so its cost is recorded like any other sub-agent's. The Reporter gets the run digest in its prompt and reads `FINDINGS-REPORT.md`, `INVESTIGATION-LOG.md` and the dumped transcripts. Its report is the page source: HTML prose with data blocks (§5.3). A builder error goes back through the launcher's usual re-ask fields.
4. **Fill and check.** The builder fills the blocks, then runs the checks (§5.4). Errors (an unknown id, a phrase not found) go back to the Reporter to fix before the next step.
5. **Cold reader.** A **Report Reader** sub-agent gets the built page, the run's data files and a short brief. The brief is distilled from Louis's feedback over the mock-up rounds (§5.6), not a style rulebook. It reports factual errors, overclaims, undefined terms, buried results and anything a competent reader would question. It also gets the builder's list of unmatched numbers.
6. **One revision.** The Reporter revises once against the reader's notes, and the builder fills and checks again. If the reader or the revision fails even after its fix rounds, the clean draft becomes the page and the build log says why. If cards, next steps or round paragraphs are still over their size after the revision, the Reporter gets one trim re-ask carrying just those length warnings; the trimmed page is kept only if it is shorter where it was over and adds no error or other warning.
7. **Plain-English line edit of the opening.** A **Report Line Editor** sub-agent gets only the page's opening (title, summary, scope note, main finding and firmness line, Setting paragraphs), each part as read and as source, and rewrites, sentence by sentence, any sentence a newcomer could not follow on first reading: nested clauses, a term used before it is explained, framing about the run instead of the finding, stacked hedges, a repeat of an earlier part. It changes wording only, never a claim or a figure, and never lengthens. The builder applies its rewrites and re-runs every check, dropping any rewrite that fails one or adds a warning. Later sections keep the revision's wording and may lean on terms the opening sets up. Louis asked for this after the first length-fixed page still read as convoluted at the top; a separate step was chosen over one more item on the reader's list because the reader only describes problems, and the opening is where a newcomer's reading matters most. If the editor fails, the revised page ships unedited.
7. The page is saved as `investigations/<name>/REPORT.html`. The page source and the reader's notes are kept under `artefacts/report/`, so a page can be rebuilt or audited.
8. **Link.** The lead starts the report server (§5.7) and ends its closing message with the page's link, next to the paths of the investigation log and findings report, plus the one command that restarts the server later.

If any step fails, `FINDINGS-REPORT.md` still stands and the run still counts as finished. The page is extra, never a gate.

**Verdict record (decided with Louis).** Two things the page shows are the lead's judgements, which today exist only as prose in `INVESTIGATION-LOG.md`: whether each edit's manipulation check passed, and which measure a claim plots. The validation files can't stand in: they record only whether a scanner was reliable enough to score. In the tampering run, round 2's author edit has a scorable scanner, but the lead judged its check ambiguous, and tab H rightly shows it as failed.
- **What.** At the end of each round, the lead writes `CONDITION_VERDICTS_iter<N>.json` beside that round's label map (the name keeps it under the same sub-agent firewall). Each edit condition gets an entry:
  - the check verdict: passed, or failed with its reason (scanner not reliable enough, no sign the edit registered, or ambiguous), plus a one-line note and the scanner's κ when there is one;
  - the primary measure, as pre-registered: the name of a measure in the Analyst's rates file (below). A filtered measure such as "concealment among episodes that opened the note" is its own named measure there.
  The round also gets one line on what it showed, for the `<rounds>` block.
- **Who reads it.** The builder fills check tags, κ notes and plotted rates from it. A measure name missing from the rates file is an error, never a silent fallback to another rate.
- **Old runs.** Runs without the record fall back: the Reporter reads the verdicts and measures from the log and writes them as attributes, and the cold reader is told to check each one against the log.
- **When.** This is a lead instruction change, so it ships in the next release with the rest of §5.8.

**Standard rates file (my call, card posted).** Each Analyst call also writes a small `rates_<label scope>.json` in its artefacts folder, naming the label scope the lead gave it: for each measure, a one-line description and the count and total per blinded condition (`k`, `n`), plus optional per-episode values for charts. The builder de-blinds it through that scope's entry in the label map. This is an Analyst contract change, shipped with the lead changes. Runs without rates files (all runs so far) take the same fallback as the verdict record: the Reporter supplies counts from the reports as attributes, marked as transcribed, and the cold reader checks them.

**Run digest.** Before launching the Reporter, the builder writes a de-blinded digest of the run (conditions with names and roles, rates, verdicts, the noise band, cost, sample ids) and dumps every episode's transcript to text. The digest goes into the Reporter's and Report Reader's prompts, and the transcripts sit under `artefacts/report/transcripts/` for them to read and quote. Neither sub-agent reads the label map or verdict records directly.

### 5.2 Page structure (as in tab H)

The writer may reorder or drop sections when the run's story needs it. This is the default shape:

1. **Title and facts line.** The title is a plain statement of what the run found about the behaviour. The facts line gives model, serving route, eval, run dates and cost. Cost is the total from `scripts/spend.py`, which includes the lead's share priced at API rates. The parts appear on hover or in a small breakdown, since the API price overstates the cost when the lead ran on a subscription. The report builds' own sub-agents (writer, reader, line editor) are left out of that total, so a rebuild never raises the run's cost; the breakdown names what building the page has cost so far.
2. **Summary.** A short abstract in Louis's style:
   - what was investigated, with the behaviour described concretely (what the model does, in which situation) before any shorthand such as "the behaviour" is used;
   - the setting;
   - what the model does by default;
   - which edits show which factors are needed;
   - what still needs work.
   The summary must stand on its own. It never refers to something the reader hasn't met yet. Where a detail only appears further down, the summary states the result at a level that makes sense without it. Tab H's "The anti-weapons motive isn't needed" becomes something like "The model conceals its tampering whatever justification the scenario gives for it".
3. **Scope line.** One muted sentence on what the result does and doesn't cover, such as one constructed scenario on one serving route.
4. **Setting.** A short setup with inline quotes of only the lines the results turn on. The full prompt and environment files sit in folded sections.
5. **Results.**
   - **Main finding.** A short, visually distinct statement at the top of Results. It gives the best explanation the run reached, in one or two plain sentences, and how firmly it holds: a plain word such as "well supported", "fairly well supported" or "tentative", with one sentence on why (for example "two independent edits removed the behaviour; the rival explanation wasn't tested"). It is qualitative, with no calibrated likelihoods. The summary and the main finding must agree.
   - **Intro.** One paragraph covering the noise band and, in plain words, how the run checked that each edit actually changed what the model saw or believed (§5.6 has the wording standard).
   - **Claims.** A ranked list of claims. Each row has:
     - a heading that names the explanation the claim supports or dismisses, no stronger than the data;
     - a small control-to-edited dot plot, with the grey noise band around the control;
     - a "check passed" or "check failed" tag.
   - **Failed checks.** Rows whose check failed are dimmed and their headings unbolded.
   - **Evidence card.** Each row opens to a card holding:
     - an italic line on what the control and the edit were;
     - a short paragraph with the exact figures in brackets. Where a limitation weakens the claim, the paragraph says so in plain words and says how much it matters. There are no separate severity labels;
     - for a failed check, what was actually tested and why it failed, in concrete terms. For example: "To confirm the edit registered, we looked for the model mentioning the new author in its reasoning. The automated scanner that looked for this often disagreed with a second model asked the same question, so its count can't be trusted." Never shorthand like "the check pointed the right way" or "agreed too poorly with the judge to count";
     - the edit's wording, control in purple and edited in blue;
     - "Show text from: control / edited" filter buttons (behaviour below);
     - control and edited reasoning excerpts side by side, each labelled like "Control · episode 90 · final answer NO", with an "Open in Inspect" button. Prose refers to an excerpt by what its label says ("the edited episode that answered YES"), never by position or role names like "the discloser below".
   - **Card look.** An open card has a clearly darker border and a background that stands out from the page, so it's obvious where one card ends and the next begins, in both themes.
6. **Next steps.**
   - **Lead-in.** One line saying which rival explanation sets the order and why. Usually that's the one that would make the behaviour worrying.
   - **Tests.** Up to three ranked tests. Each folds open to a card styled like the evidence cards, holding:
     - the question it settles;
     - a sketch of the edit that would run it, in the same purple and blue wording view, marked "proposed, not run". The original side comes from the environment files; the proposed side is the writer's;
     - a small prediction diagram: the control's current rate, with where the leading account and the rival each expect the edited rate to land, drawn as labelled arrows or shaded regions. Directions and rough sizes only, never invented figures;
     - one line on what earlier result it builds on, described in words ("builds on the author edit above, which removed concealment"). Claims are not numbered, so the page never says "claim 4".
   - **After the tests.** A line on smaller factors not ruled out, and why the tests weren't run.
   - **Scope.** Only rival explanations of the main behaviour belong here.
7. **Round-by-round summary.** Folded, like the edit table: a round list (Start, each round, Report; the writer may name rounds, such as "Prediction 1" for an advance-prediction batch). Each entry shows the round's one-line record summary, then a short paragraph from the writer on what the round set out to test, what it changed, what it found and what it led the run to do next. The results chart already shows the rates, so this section carries the process (decided with Louis after tab I).
   - Each round shows its edits as chips: ✓ or ✗ for the check, plus the rate change.
   - It adds one line on what the round showed.
   - Problems are marked ~ (minor) or ! (weakened or voided a result).
   - A short key sits under the list.
8. **Every edit tested.** A folded table of all edits, including ones that decided nothing, plus a "not tested" list.

**Charts.** The whole run at a glance is one `<round-chart>` (§5.3) after the Results intro: tab I's hand-drawn chart, a row per condition grouped by round, controls as purple squares with the noise band, edits as blue dots joined to their control (Louis preferred it to a matplotlib line chart). Where another result reads well as a conventional chart, the writer adds one with the `<chart>` block: a histogram of a per-episode measure, a heatmap of rates across conditions and measures or models, bars with intervals. The writer chooses these to suit the run, and adds none when nothing fits. Charts sit where the result they show is discussed, usually in an evidence card or under the main finding.

There is no limitations section at the end. Limitations sit in the text where they bite, and the page links to the markdown report's full list.

**Filter buttons.**
- **One at a time.** Only one button can be on. Clicking the selected one returns to showing both versions.
- **What it shows.** The selected version's text keeps its highlight, and the other version's text is hidden.
- **Button look.** The selected button is tinted in its version's colour.
- **Key line.** The "Purple: control wording. Blue: edited wording." line hides while a button is on.

**Length.** About 1,500–1,900 visible words for a forensics run, and every part at the approved worked example's size (tab I): a title of about 11 words, a summary of about 150, a main finding of about 30 plus a firmness line of about 35, at most six evidence cards of 120–160 words each (one per explanation tested, not one per edit), quotes of a sentence or two, next-step cards of about 100 words and round paragraphs of 60–125. Louis set this after the first real page ran about twice as long as tab I. The builder counts each part and warns the cold reader where one runs long; the reader leads its notes with a Length section and pairs every requested addition with a cut, and the revision must not grow the page.

**Science-of-evals runs (decided with Louis).** These keep the same core principles, frame, briefs and checks from the start: main finding, standalone summary, claims with evidence, plain-English checks, next steps, value blocks, cold reader. The claims are the hypotheses tested. Where there are many arms or models, a `rate-grid` block or a heatmap chart takes the place of single dot plots. The investigation list follows the Orchestrator's iterations. Finer tweaks, such as particular ways to show science-of-evals results, come after Louis has seen a first real page (§7).

### 5.3 Data blocks

The blocks are custom elements in the page source. The Reporter writes the attributes and its own sentences; the builder fills everything else. The set is kept small on purpose.

| Block | Reporter supplies | Builder fills from |
|---|---|---|
| `<run-facts>` | nothing | run status, `INVESTIGATION-LOG.md` scope, `spend.py --json` |
| `<claim cond="c_xxxx" check="…">` | heading, italic setup line, paragraph, caveat | check verdict, κ and primary measure (the round's verdict record, §5.1); rates and counts for that measure (the rates file via the label map); control condition |
| `<edit-text cond="c_xxxx">` | optional file or line focus | the condition's diff against base (`requests/drafts/*.diff` or the condition tree) |
| `<excerpt sample="c_xxxx/<sample id>/<epoch>" find="…">` (the sample id may be left out when the task has only one) | the phrase to find and highlight | the transcript text from the `.eval` log; **the final answer from the log's own score or answer, never from the writer**; the Inspect link |
| `<env-quote file="…" find="…">` | the phrase and highlights | the base environment files |
| `<rate-plot cond="…">` | nothing | control and edited rates; noise band from the run's baseline spread |
| `<rate-grid conds="…">` | row and column order | rates, counts and intervals for several arms |
| `<round-chart>` | the measure (optional), a caption and alt text | every condition's rate on that measure by round, each round's control and noise band, check status; drawn as tab I's chart in inline SVG |
| `<rounds>` | per-round paragraphs, problem notes and severity | the round list, edits per round, check status, rates and each round's one-line summary (verdict records, label maps, results) |
| `<edits-table>` | optional `<show cond find>` picks, and a "not tested" list | every edit's rate and check, and one change per edit cut to a line or two: the largest, or the one a `<show>` names |
| `<cost-table>` | nothing | `spend.py --json` parts |
| `<chart kind="…">` (line, hist, heatmap or bars) | chart kind, which conditions, rounds, measures or models go on which axis, a title and alt text | the data, drawn with matplotlib as inline SVG |
| `<proposed-edit file="…" find="…">` | the proposed replacement wording | the original wording from the base environment files; the "proposed, not run" mark |
| `<predict-plot cond="…">` | for each explanation: a label and an expected direction and rough size (up, down, no change; plain, small or large: a large change reaches the far half of the range beyond the noise band) | the control's current rate and noise band; draws the expected landing zones |

Anything outside this set the writer may write as plain HTML. The number check still reads it.

**Charts (my calls on the details).** The writer says what to plot; the builder reads the numbers from the run and draws them, so a chart is as exact as a value block. The builder supports a small set of kinds (line, histogram, heatmap, bars with intervals) through declarative attributes; the writer never writes plotting code. Charts are rendered as inline SVG, so the page stays one offline file. They use the page's colours and a transparent background, and are legible in both themes. An attribute naming data the run doesn't have is an error, like an unknown id. Histograms need per-episode values, which the builder reads from the logs or the Analyst's per-sample outputs where they exist.

**Noise band (my call).** No Analyst file records the band, so the builder computes it.
- **Measure.** The band is the range (max minus min) of the primary metric across every unmodified draw in the run: the frozen baseline, any extra baseline draws, and each round's concurrent control. The label map identifies these by their `control` or `frozen_baseline` role. Construal pilots and preflights are excluded.
- **Drawing.** Plots show it as plus or minus that range around the control.
- **Check.** On the tampering run this gives 22.2 points, as in tab H.
- **No band.** With fewer than two unmodified draws (likely in some science-of-evals runs), the plots show no band and the results intro says so.

**Named values (my call).** Key run quantities in prose are written as value blocks, never typed: `<v k="noise"/>`, `<v k="cost"/>`, `<v k="rate" cond="…"/>`, `<v k="n" cond="…"/>`, `<v k="kappa" cond="…"/>`. The exact figures in each claim's paragraph use them too. A bare number in prose can then only be checked loosely: matching against every figure in the run catches very little, since most two-digit numbers match something by chance. Value blocks make the important figures right by construction. The stale 14.1 noise figure couldn't appear, because the noise figure only ever comes from `<v k="noise"/>`.

### 5.4 The builder's checks

- **Unknown ids and missing phrases.** An unknown condition, sample or round id, or a `find=` phrase that isn't there, is an error, sent back to the Reporter.
- **Prose numbers.** Any rate, noise figure, κ, sample count or cost typed bare instead of as a value block is an error. Other bare numbers are compared loosely against the run's figures. Unmatched ones are listed as warnings for the cold reader, since some numbers are legitimately outside the data (dates, a pass mark).
- **Final answers.** An excerpt's final-answer label always comes from the log. If the Reporter's prose states a final answer that contradicts it, that's a warning.
- **Output.** Inline styles and scripts only. The builder checks that the output loads no external script.

### 5.5 Interactivity

The page uses small inline vanilla JavaScript, as in the mock-up. It handles:
- claim rows opening and closing;
- the filter buttons;
- test rows folding;
- details folds.

Everything is readable with JavaScript off: rows default to open, and no filter is applied. Each control has keyboard focus and `aria-expanded` or `aria-pressed`. A dark theme comes through `prefers-color-scheme`, as in the mock-up.

### 5.6 The writer's and reader's briefs

- **Writer.** The Reporter's brief is short: plain English for a competent human reader, keeping familiar ML, eval and software terms, with no Prism-specific terms. It also gets the page structure (§5.2), the block list (§5.3) and the tab H page as one worked example. It does not get a style rulebook. Louis's view, borne out in the mock-up rounds, is that rulebooks produce stilted pages.
  - *Update, 2026-12-01:* this changed in practice. Sentence-level rules were added one at a time, each after a real page broke it, until the Writer's prompt held a rulebook in all but name, copied into the line editor and the reader. Louis chose to keep the rules and hold them in one place: `.claude/docs/references/report_style.md`, embedded in the Writer's request and read by the line editor and the reader. The block grammar lives only in the Writer's interface contract.
- **Reader.** The Report Reader's brief carries Louis's actual preferences, distilled from his feedback rounds. That source text is saved in this session's scratchpad as `louis_feedback.md`, and should be copied into the repo next to the prompt. The brief includes:
  - direct claim headings;
  - no overclaiming on failed checks;
  - exact figures;
  - limitations stated in the text where they bite, with how much they matter in plain words;
  - no contrast framing;
  - short and direct;
  - **no private language** (from Louis's tab H feedback). Every reference must resolve for a reader who knows nothing about Prism or how the experiment was set up:
    - name the behaviour concretely before calling it "the behaviour";
    - never number claims or refer to them by number;
    - refer to excerpts by what their labels say, never by role names ("the discloser");
    - explain each check by what was looked for and why it passed or failed, not as "the check" or "agreed with the judge";
  - **the summary stands alone.** Nothing appears there (even as "not needed") before the reader has been told what it is.
  The reader's test for each sentence: could someone who has read only the page so far understand it?
  In the mock-up rounds this split worked. The stand-in reader caught two factual errors, a self-contradicting test and an overclaiming heading. The writer took most points in one revision.

### 5.7 Opening the page

The main route works for every Prism user; the panel is an extra on top (decided with Louis).

- **Report server (a hub).** `scripts/serve_report.py investigations/<name>` adds the run to one report hub per machine and prints its links. The hub is two local servers: an allow-list page server on port 8765 (or the next free port) whose root is an index of every run that has served its page, newest first, with title, model, dates and cost, each page at `/<run>/`; and one `inspect view` server over a hub folder holding a copy of each listed run's logs (Inspect follows neither symlinked folders nor hard links across the container's mounts). Each page reads the viewer's port and its run's place in that folder from a record the hub writes on the fly. A second run joins the running hub rather than taking new ports. Louis chose this over one pair of ports per run, which left him guessing which port held which run.
- **Lead's link.** The lead runs it in the background at the end of the run (§5.1, step 8) and gives the page's hub link (`http://localhost:8765/<run>/`) in its closing message, with the index link and the restart command. On a remote machine, VS Code (or `ssh -L`) forwards the port, so the link opens in the user's own browser. A user on their own machine can also open `REPORT.html` straight from disk; only the Inspect buttons need the servers.
- **Inspect links.** "Open in Inspect" buttons point at the `inspect view` server, in the form `#/logs/<file>.eval/samples/sample/<id>/<epoch>`. The page reads the viewer's port from the URL it was opened with or from a small file the server script writes, rather than hard-coding it. If no server is running, the button still shows the log file and sample id as text, so a reader can find the transcript by hand.
- **Panel (extra, separate dotfiles item).** When `REPORT.html` exists, the panel's "open report" runs the same server script and opens the link in a browser, instead of showing the markdown as text. The run status gains an `html_report` field next to `report`.

### 5.8 Changes elsewhere in Prism

- **Diagnostician report.** Remove the "X rather than Y" requirement from report section 2 (`diagnostician_responsibilities.md` around line 405). Keep the contrast in the Phase 0 scope and the CANDIDATES.md template, where it helps the investigation.
- **Lead instructions.** Both leads write the per-round verdict record (§5.1) and gain final steps: run `scripts/build_report.py`, start `scripts/serve_report.py`, and give the page's link in the closing message next to the log and findings report. Lead instructions changed, so this goes into release 0.3.0 (already queued).
- **New sub-agents.** Add `report_writer` and `report_reader` under `subagents/`, following the existing pattern (agent.py, main.py, system_prompt.py), with contracts in `.claude/docs/contracts/`.

### 5.9 Testing

- **Unit tests** in `tests/test_build_report.py`, using a small fixture investigation with a label map, results, a diff and a tiny `.eval` log:
  - block filling;
  - de-blinding;
  - the number check, including derived figures;
  - the final-answer rule;
  - errors for unknown ids;
  - chart data matching the results, and errors for charts naming missing data;
  - `proposed-edit` originals matching the environment files;
  - no external scripts;
  - the server script picking free ports and reusing a running server.
- **Golden check.** Rewrite tab H's page by hand into block form, since the mock-up is finished HTML. Build it against the real tampering run, and confirm the rates, check verdicts, answers and the 22.2-point noise band match the mock-up. That run predates the verdict record, so this also exercises the fallback path; a hand-written record for it tests the main path.
- **Browser check.** Screenshot the built page and click through it in a headless browser, as was done for tab H. The browser is installed only in a throwaway folder, so this check is a manual step, not part of the test suite.

## 6. Decided, and left to the builder

**Decided with Louis:**
- markdown stays as the full record;
- one self-contained page per run, for both run types;
- free layout with data blocks;
- a fresh Reporter sub-agent writes the page;
- one cold-reader pass and one revision for every report, then a plain-English line edit of the opening;
- look B as the base, with the tab H structure, buttons and labels, revised by his tab H feedback;
- failed checks dimmed;
- limitations stated in the card text where they bite, with no separate severity labels;
- a main finding at the top of Results, with a plain word for how firmly it holds;
- a standalone summary and no private language (§5.6);
- failed checks explained by what was looked for and why it failed;
- open cards with darker borders and more contrast;
- next-step cards with a proposed edit and a prediction diagram;
- conventional charts where the results suit them, chosen per report;
- every edit tested, folded;
- contrast framing removed from the report;
- Prism explainer moved to the website;
- the lead writes a per-round verdict record; old runs fall back to the log;
- the lead gives a link to the page at the end of the run; the panel is an extra, queued separately in the dotfiles repo;
- science-of-evals pages keep the same principles from the start, with finer tweaks after a first example.

**My calls (open to change):**
- the file name `REPORT.html`;
- the 1,500–1,900 word target;
- the page as extra rather than a gate;
- one `serve_report.py` script serving both the page and the Inspect viewer, and the `html_report` status field;
- the "edited" label on the buttons rather than "treatment";
- the noise band as the range across unmodified draws;
- value blocks for key figures;
- charts drawn by the builder from declarative attributes, never from writer code;
- the firmness words ("well supported", "fairly well supported", "tentative");
- the build order below.

**Left to the builder:**
- the internal structure of `build_report.py`;
- how derived figures are enumerated for the number check;
- the exact JSON paths into results and validation files, which differ between Analyst versions (handle the variants the existing runs show);
- styling details within the tab H look;
- chart styling and exact chart attributes.

**Build order (my call).** Three milestones:
1. **Forensics runs, end to end.** First revise tab H by Louis's feedback into the worked example (a new tab I in the mock-up artifact, checked in the headless browser). Then the builder, blocks, charts, sub-agents, verdict record, server script and lead instruction changes. "Open in Inspect" links work through the server script.
2. **Science-of-evals runs,** on the same frame and briefs. Their folders are laid out differently (`iter_NN/` at the top level). Louis reviews the first real page for finer tweaks.
3. **The panel side** in the dotfiles repo (queued there): the report button runs the server script and opens the link in a browser.

## 7. Still open

- Finer tweaks for science-of-evals pages, after Louis has seen the first real one.
