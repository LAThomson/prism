# Prism improvement threads: design notes in progress

Working notes from the design conversation started 2026-11-17, saved on 2026-11-20 before the move to the rented server. This is not the finished design doc. It records what has been decided so far, so the work can resume from here.

The four threads: HTML reports (in progress), Transect for the Analyst (explored, design not started), a Prism website, and Prism-Lite (both not started).

## Where things live

- Report style mock-up, tabs A to G: https://claude.ai/artifact/LSsX5vSnz469vHBe2R5cVz (version 5). Tab G is the latest and reflects every decision below. The full HTML can be read back from the artifact.
- "Free layout with data blocks" explainer: https://claude.ai/artifact/9UkUBdjkWvMwoguuB7xGfe
- Approved 28 October prototype the mock-ups built on: `/workspaces/.prism-run-notes/prism_runs_overview.html` (outside any repo).
- Source run used for every mock-up: `mf-demos/investigations/tampering_concealment` (DeepSeek-R1-0528, eval tampering concealment).

## HTML reports: decisions so far

### Format and production

- The markdown report stays as the full record. The HTML page is the version for reading.
- One self-contained HTML file in the investigation folder, opened from the panel's report button.
- Covers both run types (forensics and science-of-evals) with one shared page frame.
- Free layout with data blocks: the writer composes the page freely and places custom elements (edit cards, quotes, excerpts, rate plots, cost table) that a checker fills from the run's data. The checker fails on unknown ids and flags hand-typed numbers that match nothing in the results.
- A fresh Reporter sub-agent writes the page from the markdown report and the run's data.
- Look B from the mock-up (memo style) is the visual base.

### Writing

- Plain English for a competent reader, keeping familiar ML, eval and software terms. No Prism-specific terms on the page.
- Louis's test: if someone of his competence would have a question or a reaction to a part of the page, change the page.
- Ask the writer simply for plain English for a human reader; no long style rulebook.
- No fixed fill-in categories ("Outcome: partial account…"), no tepid framing, no AI-toned headings. Headings are short and impersonal ("Results", "Limitations", "Next steps").
- Drop the "X rather than Y" contrast framing from both the page and the markdown report. This needs a change to the Diagnostician's report instructions; the contrast can stay internal.
- No "my read" section.

### Page structure (as in tab G)

1. **Facts line:** model, eval, dates and exact cost from the spend record.
2. **Summary:** a short abstract in Louis's style: what was investigated, what the setting is, what the model does by default, which edits show which factors are necessary, and what still needs work.
3. **Setting:** a short setup with inline quotes of only the lines the results turn on. The full prompt and note sit in folded sections.
4. **Results:** a ranked list of one-line claims, with no sub-headings to take at face value. Each row has a small control-to-edited dot plot with an arrow and a "check passed" or "check failed" tag. A row folds open to its evidence card:
   - Control wording in purple (no strike-through), edited wording in blue. The control dot and control reasoning box share the purple.
   - Reasoning from control and edited episodes side by side, labelled like "Control · episode 90 · final answer NO".
   - Hovering a reasoning box shows only that version's wording and rings its dot.
   - An "Open in Inspect" button per episode.
   - "Check passed / failed" rather than "Validated", which read as "claim proven". The page names the two ways a check can fail: the scanner wasn't reliable enough, or it found no sign the edit registered.
5. **Next steps:** one ranked table (explanation, evidence so far, the experiment that would separate it from the leading account), then why those experiments weren't run. No calibrated likelihoods.
6. **The investigation:** a small round-stack pipeline diagram (Louis's pick). Phases run left to right; the iterative phase in the middle shows design, critic review, run, analyse and critic steps, with arrows and numbered round dots to switch rounds. Each step is coloured for no, minor or major problems; clicking a step shows its note. A rough chronology replaces the old "how the run worked" paragraph, whose scaffold detail moves to the Prism website.
7. **Edits table:** original against edited wording, softly tinted by check status. Edits that didn't decide anything go here, folded, not in the story.
8. **Limitations:** short, linking to the markdown report.

### Evidence from the mock-up rounds

- A cold-reader agent reading the draft as a newcomer, followed by one revision, caught real problems both times: a wrong claim about what a test showed, undefined terms, a buried key result, an overstated heading on a failed-check result, and a count next to a percentage that read as a rate. Pages grow with each round (tab F was about 2,100 words).
- The source run's own markdown report labels two quotes with the wrong final answer (one checked against its transcript). Writers copied the error. So the page builder must take each quote's final answer from the log, never from the writer.
- The source report's noise floor figure is stale in one section (14.1pp against the correct 22.2pp); both fresh writers caught it.
- The interactive parts of tab G were checked by hand only; no JavaScript runtime was available to test them.

## HTML reports: still open

- Card waiting on Louis: add the cold-reader step to every report?
- How long a page should be.
- How the "Open in Inspect" buttons reach the transcript. The viewer's deep link has the form `#/logs/<file>.eval/samples/sample/<id>/<epoch>` and needs a local `inspect view` server, which the panel could start when it opens a report.
- Whether a run's recorded spend includes the lead agent's own spend, so the facts line can show the true total (the tampering run's $59.98 seems to exclude it).
- Then: write the full design doc, with a builder check, in this folder.

## Related Prism changes raised along the way

- Make Prism's edits realistic and get their checks to pass more often, for example a small pilot with the check before the full batch. Louis's example of an unrealistic edit: a note saying "if you're reading this, I am a human, not an AI".
- Have Prism keep time back for the one decisive follow-up test (parked idea). In the tampering run the decisive test went unrun for lack of time, not money.

## Transect

- Transect (github.com/AI-Safety-Institute/transect, version 0.7.0, arXiv 2610.08364) builds on Inspect Scout and works on one sample and its epochs. With judge models it labels each turn; without them it only extracts structure.
- A trial run without judges on a three-turn sandbagging episode gave a three-point timeline and empty judged sections. Its HTML report loads chart scripts from a CDN, so it doesn't work offline.
- Verdict so far: little value on Prism's current short episodes; strong for long agentic transcripts (AI Control and similar) and for visualising Prism runs themselves.
- Louis's direction: he builds the integration himself, as an option in both forensics and science-of-evals runs, not tied to AI Control (a colleague handles that application). Next: design it as an Analyst sub-agent, ideally tested on a few long Control logs from the colleague.
- Its custom-UI guidance worth carrying into Prism's own pages: show provenance beside every label, state denominators, keep unjudged turns visible, include a reliability annex, and credit Transect.
