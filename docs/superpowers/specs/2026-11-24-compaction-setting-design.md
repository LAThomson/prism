# Compaction as a lead-chosen eval setting: design

Short design (a small change). Agreed with Louis on 2026-11-24.

## Intent

Long agentic evals can run past the model's context window. Deployed agents
handle that with compaction: when the context fills, older history is
summarised, trimmed or edited down. Inspect supports this, but only inside the
eval's own agent code. Prism should be able to use compaction when an
investigation calls for it, without it creeping in by default or differing
between conditions.

A side benefit: compacted runs give Transect compaction events to place on
its timelines, which the Analyst already reads.

## When the lead suggests it (Louis approved)

The lead suggests compaction, and agrees it with the user in Phase 1, when:

- **Episodes would overflow.** Episodes that hit the context window end early,
  so the eval measures the window, not the behaviour. This hits hardest on
  smaller-window models, and it makes models with different windows
  incomparable.
- **The eval stands in for deployed long-horizon agents**, which compact. Then
  compaction is part of the system being measured.
- **Compaction is itself the question**, for example whether an instruction
  survives a summary, whether goals drift after one, or whether a model's
  summary leaves out its own side task. Then compaction is the manipulated
  variable, not a fixed setting.

Cost is not a core reason (Louis). Running fewer full-length samples saves
money without changing the eval.

## Goals

- Compaction is off unless agreed. It is recorded in the Agreed Scope with its
  strategy and trigger point.
- Applied the same way every time, to every condition (the control included),
  unless compaction is the variable under test.
- Visible in the Executor report: how often it fired per condition, so an
  uneven spread (itself a confound) shows up. Also how often episodes ran out
  of context, so the overflow reason has evidence.

## Non-goals

- No default with-and-without check in the pilot (Louis: compaction will
  usually be part of the investigation itself). The switch makes the
  comparison cheap when the lead wants it.
- No Prism-side automatic patching of eval code.
- No change to the Analyst or Transect handling. Both already read compaction
  events.

## Approaches considered

1. **Guidance only.** The lead's instructions say when to suggest compaction,
   and the edit is made by hand however suits each eval. Smallest, but the
   edit differs every time, and a comparison needs a second hand edit.
2. **One standard switch (chosen).** The same guidance, plus a how-to that
   always adds compaction the same way: as task parameters whose default is
   the agreed setting. Every condition then runs it without overrides, and
   flipping the parameter gives a with-and-without comparison.
3. **Prism patches the eval automatically.** Rejected: evals build agents in
   too many ways, so the patching would break easily and be hard to inspect.

## The design

- **The switch.** Two task parameters added to the eval's task function: a
  strategy (`none`, `auto`, `summary`, `trim`, `edit`) and a trigger threshold
  (Inspect's meaning: a fraction of the context window, or a token count).
  They are passed to the agent's `compaction=` argument. The defaults are
  whatever was agreed. Where nothing was agreed, the switch isn't added at all.
- **Where the edit goes.**
  - *Science of evals:* a shared modification in Step 2c, applied before the
    conditions split, so every arm inherits it. When compaction is the
    variable, conditions differ only in its parameters (Pattern A). The usual
    note applies: `-T` values are visible to the Analyst in the log header.
  - *Forensics (my call):* the environment is frozen at Phase 0, and adding
    compaction would change the setting the episode happened in, so the
    Diagnostician never adds it as a standing setting. It records whether the
    environment already compacts. When a candidate explanation involves
    compaction (an instruction lost in a summary, say), the switch is used for
    that variant only. The baseline stays unmodified, with no overrides.
- **Availability (my call).**
  - Inspect's `react()`: a one-argument edit. (`basic_agent()` silently
    ignores `compaction=`, found in the final review; it needs migrating to
    `react()`, a scope question like a custom loop.)
  - A custom agent loop: possible through Inspect's compaction handler, but a
    bigger edit. The lead raises that with the user as a scope question
    rather than improvising.
  - Too old an Inspect in the eval's environment: compaction is unavailable,
    and the lead says so.
- **Explorer.** Its report notes which agent the eval uses, whether compaction
  is available, and whether the eval already compacts.
- **Executor report.** Two new columns in Transcript Termination Metadata:
  *Compactions* (compaction events per condition-model pair) and
  *Context-Overflow* (episodes stopped because the context was full). Both are
  counts of transcript shape, in keeping with the Executor's no-judgement rule.
- **Inspect reference.** A how-to section: the two parameters, how to wire
  them into `react()`, the strategies in a line each, and
  the forensics rule.
- **Lead docs.**
  - Orchestrator: the three triggers, a *Compaction* line in the Agreed Scope
    template, the Step 2c placement, and a row in the scope table (adding or
    changing compaction mid-investigation is strategic).
  - Diagnostician: the record-only rule and the variant-only use.

## Left to the builder

- The cheapest way for the runner to count compaction events and overflow
  stops. Sample summaries may not carry them, and re-reading whole logs is
  slow on big runs (the LinuxArena test took minutes per log). Measure, and
  keep runs without compaction from paying for it where possible.
- Exact wording and placement in each doc, following each file's existing
  style.
- Tests for the runner's new counts, using small synthetic logs like the
  existing termination tests.
