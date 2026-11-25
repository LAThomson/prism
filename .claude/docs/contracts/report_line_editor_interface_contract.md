# Report Line Editor: Interface Contract

This document defines the interface between the report build script and the Report Line Editor. Both read this document. It specifies what the builder provides, what the Line Editor returns, and the format of each.

The Line Editor runs **once per report, after the Writer's revision pass (or after the draft, if the revision failed), launched by `scripts/build_report.py`, not by the lead agent**. It edits only the page's opening (title, summary, scope note, main finding and firmness line, and the Setting section's paragraphs) into plain English, sentence by sentence. The builder applies its rewrites and re-runs every check, dropping any rewrite that breaks one. Later sections are left as the Writer revised them.

---

## Builder → Report Line Editor: Request Format

### Investigation path (required)

An absolute path to the investigation directory. Must exist. The Line Editor does not read the run's files: it judges the opening as a newcomer who has seen nothing else.

### Opening path (required)

An absolute path to `artefacts/report/opening.md`, the builder's view of the page's opening. **The agent embeds its content in the prompt.** Each part appears under `#### <part id>` in page order (`title`, `summary`, `scope`, `finding`, `firmness`, then `setting-1`, `setting-2`, ... for the Setting section's paragraphs), first as a reader sees it (figures filled in), then, where it differs, as page source in an `html` fence: the text an edit's `old` must copy, with its value blocks. The Setting section's quotes from the run's files sit between its paragraphs, marked fixed. The firmness part excludes the line's strength label, which is not the editor's to change.

### Warnings (required)

An array of strings: the builder's length warnings on the opening's parts (prefixed "length:"). Possibly empty. Edits to a listed part must bring it within size.

---

## Report Line Editor → Builder: Report Format

The report contains one section.

### Edits

A fenced `json` block holding a list, in page order, of the sentences to rewrite. Each item is an object:

- `part`: the part id from the request (`summary`, `setting-2`, ...).
- `old`: one or more whole consecutive sentences, copied exactly from that part's source (or its text, where no source is shown). Line breaks and runs of spaces may differ; nothing else may.
- `new`: the rewrite, in the same source form: every value block kept exactly as in `old`, no figure typed bare, no markup added except `<code>`, `<strong>` or `<em>`. `""` deletes the sentences (for a repeat of something an earlier part said).
- `why`: a few words naming what was wrong ("nested clauses", "'check' used before it is explained", "repeats the summary").

An empty list (`[]`) means the opening already meets the standard.

---

## How the builder applies the edits

Each edit is dropped, and the original kept, when its `old` is not found exactly once in its part, when `new` adds or changes a value block or adds other markup, when `new` runs more than twelve words longer than `old`, or when the page would then fail a check or gain a warning it did not have. The builder applies every remaining edit together and checks the page once; if that page fails, it retries the edits one at a time. The build log records each edit with `kept` and, if dropped, why. The edited page source is saved as the next `page_source_<n>.html`.

If the Line Editor fails, or its reply cannot be parsed, the revised page ships unedited and the build log's `line_edit_error` says why.

---

## Conventions

**Each invocation is self-contained.** One request, one report. The Line Editor has no persistent memory.

**Read-only, stdout-only.** The Line Editor never modifies files. The launcher captures stdout and writes it to `artefacts/report/report_line_editor/report_<tag>_report_line_editor_<n>.md`.

**The report is the whole of stdout.** It begins with the `### Edits` heading: no preamble, no sign-off.

**The builder, not the lead, launches this role.**

**Blinding.** The Line Editor never reads the condition label map or the verdict records.

---

## Non-negotiable requirements

- **Wording only.** No edit adds, removes or changes a fact, figure or claim, or makes one stronger or weaker; a sentence that is wrong rather than unclear is left alone.
- **Every sentence is judged.** The Line Editor reads each sentence of the opening against the plain-English standard in its system prompt, as a reader who has read only what comes before it.
- **The opening does not grow.** Rewrites are about as long as their originals or shorter.
