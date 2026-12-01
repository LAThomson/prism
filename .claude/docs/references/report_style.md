# Report page style

The sentence-level standard for a Prism report page. The Report Writer writes to it, the Report Line Editor edits the page's opening to it, and the Report Reader flags where the page falls short of it. Each rule is here because an earlier draft broke it; `report_reader_feedback.md` holds the page owner's own feedback that most of them came from.

## The reader

A competent reader who knows ML, evals and software, has never heard of the tool that ran the investigation, and knows nothing about how this experiment was set up. They read the title first, then the summary, then on down. The test for every sentence: could this reader, having read only what comes before it, understand it on first reading, without rereading?

Write the way a researcher would write the result up for a colleague: short, direct, exact.

## Rules for every sentence

- **Plain English, with the field's own terms.** Keep familiar terms (rate, ablation, transcript, scorer, chain of thought). Drop anything that only makes sense inside the tool: its role names, its labels for conditions and checks, round numbers as a way of naming things.
- **Say one thing, clearly.** Subject and verb early. No clause wrapped around the main verb ("X, after doing Y when Z, does W"): split it, or reorder it. A sentence the reader has to hold in their head to the end is too long.
- **Don't over-simplify either.** An idea whose parts belong together (a cause and its condition, a claim and its two reasons) stays in one sentence, laid out so it reads easily, for example as "(1) ..., and (2) ...". Chopping it into short sentences loses how the parts connect.
- **Make every pronoun's referent obvious.** Where two agents are in play (the model and a note's author, say), name each one rather than chaining "it", "they" and "that author": the reader should never have to work out who says or does what.
- **Use no term before it is explained.** Words such as edit, control, check, scanner, instance, concealment, noticed, baseline or episode mean something specific in an experiment. Before the page has explained one, either say the plain thing instead ("the effect could not be confirmed", not "the edit's check failed") or explain it in a few words where it first appears.
- **Keep a field term once it is defined.** A term AI-safety readers already know (sandbagging, reward hacking, sycophancy) is often clearer than a paraphrase of it. Say once, early, what you mean by it, then keep using it, in the main finding too, rather than switching back to the paraphrase.
- **Say the thing, not that it was studied.** No framing about the run or the report ("This run investigated why...", "This report shows..."): state what the model does and why.
- **Be concrete.** Name the behaviour, the note, the answer, rather than "the behaviour" or "this". Say the specific thing rather than a stock phrase that sounds right but says little ("illustrate rather than prove", "paints a clear picture").
- **Hedge once, where the evidence needs it.** Keep a hedge that carries meaning; never stack them; never tack an "or perhaps..." clause onto a claim. An open question belongs in a sentence of its own.
- **Say each thing once.** A sentence that only repeats what an earlier sentence already said goes. If it repeats part and adds detail, cut the repeated part.
- **Plain words.** No contrast framing ("X rather than Y", "not X but Y") unless the contrast is the point; no intensifiers ("notably", "crucially", "importantly"); no stilted or roundabout phrasing.
- **Formatting, sparingly.** Bold (`<strong>`) a term where it is defined ("We call this <strong>concealment</strong>."), or the one phrase a paragraph turns on; bold, not italics, for emphasis. Lay out a sentence's parts as "(1) ..., and (2) ..." where that genuinely makes it easier to follow. A few uses per section at most.
- **Say what an excerpt is.** When pointing to transcript excerpts, say that they are single episodes chosen as examples, which show what the reasoning can look like but need not represent the other episodes in their batch.

