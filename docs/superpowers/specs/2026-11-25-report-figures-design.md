# Report figures: a curated set of figure kinds — design

Louis asked, 2026-11-25, as an overnight job run without check-ins: "come up with five or six (or more!) different types of useful figures (spanning a range of datatypes and visualisation purposes, things you'd find in highly rated academic and scientific AI safety papers) and then curate some specific instructions that mean the report builder can generate figures of these kinds reliably to the same quality as the barbell plots."

The trigger: a rebuilt sandbagging report swapped the hand-drawn bar chart for a matplotlib heatmap. The heatmap had no tooltips on its row or column labels, and its title overlapped the labels, so none of them could be read. Trusting the writer to ask for a conventional chart and matplotlib to lay it out doesn't reliably give good figures.

## Answers Louis gave before the run

- Budget: up to $150 of test report builds.
- Writer room: "Fixed menu is a sensible default, but surely we can just create a really high-quality resource for how to use matplotlib well? Or there must be a sub-agent plugin specifically designed for generating figures? If not, fixed menu makes plenty of sense." (Ruling below.)
- Land the earlier report work first, then do this in a fresh worktree. (Done: landed at dde11e9.)
- Design for both forensics and science-of-evals runs; test on forensics runs.

## Goals

- Seven or more figure kinds beyond the two that already work well (the round chart and the interval bars), covering different data types and purposes: comparing rates across measures, effect sizes, factorial interactions, ordered levels (dose-response), per-episode distributions, outcome composition, conditional rates (mediator evidence), and the relation between two measures across arms.
- Every figure is as good as the round chart: the page's font and colours in light and dark mode, a legend whose keys explain themselves on hover, a hover tip on every mark and every cut label, no overlapping text, readable on a phone (sideways scroll rather than shrinking), and a full text description for screen readers.
- The writer can only ask for figures the build can draw well. A request it can't draw well (too many rows, a binary measure in a distribution, labels too long) is refused with a message that tells the writer what to change, which the build's fix rounds already route back to it.
- Instructions the writer follows reliably: for each kind, the question it answers, when to use it and when not, its exact syntax and limits, and how to caption it.

## Non-goals

- Episode timelines from Transect: queued separately (report-transect-timelines).
- Science-of-evals report pages: milestone 2. The kinds are designed for their data (several models or factors), but tested here on forensics runs.
- Changing what the Analyst saves. Where a kind needs per-episode data the runs don't keep yet, it reads what exists (the eval logs, or the rates files' optional per-episode rows) and the gap is queued.

## Anti-goals

- A figure that looks fine on one run and breaks on the next. Every kind is tested on stress inputs (long names, many rows, 0% and 100%, tiny n, one row) as well as real runs.
- A figure that silently hides uncertainty (a heatmap with no intervals) where an interval matters.

## Approaches considered

1. **A matplotlib style guide for the writer.** The writer doesn't write code; it names a chart kind, and matplotlib lays it out. Its SVG output has no hover tips, uses its own text layout (the source of the overlap), ignores the page's dark mode and font, and the writer can't see the result to fix it.
2. **A figure-making sub-agent with a picture-reading critic.** Such plugins exist (PaperOrchestra's plotting agent, the scientific-visualization skills): the agent writes matplotlib code, renders a PNG, has a vision model critique it and redraws up to three times. That's flexible, but it adds model calls and minutes per figure to every build, gives different results each build, and still yields static images without hover tips or dark mode. It's worth keeping as a later fallback for a figure nothing on the menu fits (queued with the quality gates), not as the main path.
3. **A fixed menu of figure kinds drawn by Prism's own code** (chosen, as Louis's default). Each kind is a Python function that lays out an SVG from the run's numbers in the page's style. The writer picks a kind, names conditions and measures, and writes the caption. Layout is deterministic and tested, so a kind that works once works every time, and costs nothing per build.

**Ruling:** approach 3. matplotlib leaves the writer's options entirely: `line`, `hist` and `heatmap` are replaced by hand-drawn kinds that do their jobs better (the heatmap's job goes to the measure profile, which also shows intervals). If wrong, the cost is a missing escape hatch for an unusual figure; the fallback in approach 2 can be added later without changing the menu.

## The menu

All rate figures use the run's existing rates (k of n per condition per measure) with Wilson 95% intervals; each condition keeps the round chart's marker language (purple square for an unmodified control, blue dot for an edit, hollow where its check failed, grey where it had no check or record) so a reader learns it once.

| Kind | Question it answers | Data | Typical use |
|---|---|---|---|
| `round-chart` (exists) | What did every edit do, round by round? | rates | the run at a glance |
| `bars` (exists) | How do a few arms compare on one measure? | rates | a handful of arms |
| `profile` | How do several arms compare across several measures at once? | rates on 2–5 measures | behaviour beside the reasoning measures that might explain it; replaces the heatmap |
| `effects` | How big is each edit's effect, with its uncertainty? | rates of each edit and its comparator | a forest plot of differences in points, with the noise band around zero |
| `lines` | How does the rate change across ordered levels, or across two crossed factors? | rates of a grid of arms | dose-response (edit strengths), or a 2×2 interaction plot |
| `scatter` | Do two measures move together across arms? | two measures per arm | a mediator's rate against the behaviour's rate |
| `breakdown` | What share of episodes ended each way? | per-episode final answers or score values from the eval logs | outcome composition (answered YES / NO / other) |
| `dist` | How are per-episode values spread? | per-episode numbers from the eval logs or the rates files | per-episode score, turns or tokens, showing bimodality a rate hides |
| `split` | Is the behaviour concentrated in episodes with a given reasoning feature? | per-episode rows carrying both measures | behaviour rate among episodes with and without the mediator, per arm |

## Quality system

- **Shared kit** (`scripts/_report_figkit.py`): text widths measured from the page's UI font (IBM Plex Sans) rather than one flat constant, cutting and wrapping by width with the full text on hover, scales and ticks, axes, legend rows whose keys carry tips, interval whiskers, value labels placed clear of marks, the hover-tip wrapper, and the SVG shell with its accessible description. Every kind is built from these, so a fix lands everywhere.
- **Refusals with directions:** each kind checks its inputs and raises a writer-facing error naming the limit and the alternative ("dist needs a numeric per-episode value; 'sandbagged' is yes/no — use bars").
- **A gallery** (`scripts/_figure_gallery.py`): renders every kind on real runs and stress inputs into one page, in light and dark.
- **A geometry check** run on the gallery in a headless browser: no two text boxes overlap, no text leaves the figure, no text sits over a mark it isn't labelling. Tests run it when the browser is installed.
- **Writer instructions:** a figure guide (`.claude/docs/references/report_figure_guide.md`) the writer reads, with a "to show X, use Y" table, each kind's syntax and limits, caption rules (state the takeaway, not the chart type) and a good and a bad example. The contract and system prompt point to it, and the digest tells the writer which per-episode data the run has.

## Left to the builder

Exact layouts, limits and tip wording, decided by looking at the gallery and the test builds.
