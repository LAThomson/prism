# Report Reader: Interface Contract

This document defines the interface between the report build script and the Report Reader. Both read this document. It specifies what the builder provides, what the Reader returns, and the format of each.

The Reader runs **once per report, after the builder has filled and checked the Writer's page, launched by `scripts/build_report.py`, not by the lead agent**. It is a cold reader: it reads the built page the way a competent stranger would, then checks it against the run's files. The builder passes its report to the Writer for one revision pass.

---

## Builder → Report Reader: Request Format

### Investigation path (required)

An absolute path to the investigation directory. Must exist. The Reader checks the page against its `FINDINGS-REPORT.md`, `INVESTIGATION-LOG.md` and the dumped transcripts under `artefacts/report/transcripts/`.

### Digest path (required)

An absolute path to the run digest (see `report_writer_interface_contract.md`). **The agent embeds its content in the prompt.** The Reader never reads the condition label map or the verdict records, which are denied to it.

### Page path (required)

An absolute path to the draft page the builder assembled from the Writer's first pass (`artefacts/report/draft.html`), with every block filled and the full page shell around it. The Reader reads it top to bottom first.

### Page text path (optional)

An absolute path to `artefacts/report/draft.txt`: the same page's visible text, one block per line, folded parts included and each figure as `[figure: its alt text]` before its caption. **The agent embeds its content in the prompt** as the page to read first; the Reader opens the HTML page only to check a figure or a hover note.

### Figure images (optional)

`figure_images`: an array of `{"path": ..., "alt": ...}`, one per figure on the draft, in page order: pictures the builder took in a headless browser at a desktop width, with every fold open, and each figure's alt text. Sent only when a browser was available. The Reader opens each picture and reports under Figures. The same browser check measures every figure's text for overlaps and clipping at a desktop and a phone width; each problem it finds arrives among the warnings, prefixed "figure:".

### Warnings (required)

An array of strings: every warning the builder's checks raised on the draft. Possibly empty. Most are figures in the page's prose that match nothing in the run; the others are a part of the page longer than the worked example's (prefixed "length:"), a claim referred to by number, and prose stating a final answer that an excerpt's log contradicts. Some figures are legitimately outside the data (a date, a pass mark); the Reader checks each warning against the run's files.

---

## Report Reader → Builder: Report Format

Each report contains the following sections, in order.

### Length

Every part of the page over the worked example's size (title, summary, main finding, number and size of evidence cards, quotes, next-step cards, round paragraphs), from the builder's length warnings and the Reader's own reading, each with what to cut or fold. Every other note keeps the page within those sizes: a request to add something says what to cut to make room.

### Factual errors

Anything the page says that the run's files contradict or do not support. Each item quotes the passage and says what the files show, with the file.

### Overclaims

Anything stated more strongly than the data allows: a heading stronger than its evidence, a rate change read as a finding where the edit's check failed, a main finding firmer than its reason, a summary and a main finding that disagree. Every claim in the title, summary, main finding and claim headings is checked against the arm that tested it: a joint or interaction claim needs arms that varied the factors in combination, and a rise, drop or effect needs the page to say whether it is beyond the run's noise band. Claim headings should be direct, naming the explanation the claim supports or dismisses.

### Private language and undefined terms

Every reference must resolve for a reader who knows nothing about Prism or how the experiment was set up: the behaviour named concretely before it is called "the behaviour", claims never numbered, excerpts referred to by their labels and not by role names, each check explained by what was looked for and why it passed or failed, and a summary that stands alone.

### Buried or missing results

A result the page needs but hides or omits; figures given vaguely where the exact figure was available; a limitation that matters but is absent from the text where it bites, or stated without how much it matters in plain words; a test left unrun with no reason given.

### Other questions a reader would ask

Anything a competent reader would question that the page does not answer, and passages that could go. The page should be short and direct; sentences that break the style rules (`.claude/docs/references/report_style.md`), such as contrast framing ("X rather than Y") or stilted phrasing, are flagged here.

### Figures *(only if applicable)*

Present when the request carries `figure_images` (figure pictures). Each figure with a problem, named by its caption: labels too small or cut to read, marks or text crowding each other, a figure that shows something other than its caption or the surrounding prose says, or one that makes no point the page needs. "None found." when every figure reads cleanly.

---

## Conventions

**Each invocation is self-contained.** One request, one report. The Reader has no persistent memory.

**Read-only, stdout-only.** The Reader never modifies files. The launcher captures stdout and writes it to `artefacts/report/report_reader/report_<tag>_report_reader_<n>.md`; the builder copies it to `artefacts/report/reader_notes.md` for the revision pass.

**Headings are verbatim and in order.** Each heading appears once at level 3. "None found." under a heading is a real answer.

**The report is the whole of stdout.** It begins with its first heading: no preamble, no sign-off.

**The builder, not the lead, launches this role.**

**Blinding.** The Reader never reads the condition label map or the verdict records.

---

## Non-negotiable requirements

- **The page is read before the run's files.** The cold reading is the point; a Reader that opens the findings report first cannot tell what the page leaves out.
- **Every item is specific.** It names the passage and what is wrong with it. A general remark about tone is not an item.
- **Nothing is rewritten.** The Reader reports; the Writer revises.
