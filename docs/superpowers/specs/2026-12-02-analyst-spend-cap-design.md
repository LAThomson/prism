# Forecasting and capping the Analyst's scan spend per round

Status: proposed, for Louis to review. Nothing here is built yet.

## Why

On the rule-breaking run (`long-demos`, 26 Nov), the Analyst's scanner and
validator calls cost **$196 of the run's $369**: more than the evals ($110),
and seven times the Analyst agents' own turns ($27). One round cost about
$150 of that. The lead had no way to see this coming, and no way to cap it:
a request's `constraints` field is best-effort free text, and the lead's batch
sizing (Step 4) projects eval dollars and sub-agent invocations but not scans.

Where the $196 went, from the run's call logs priced by `spend.py`:

| Model and role | Calls | Cost |
|---|---|---|
| Sonnet 5.5, as scanner | 6,008 | $107 |
| Gemini 4 Hydrogen, as validator | 1,858 | $49 |
| Grok 4.7, as validator | 469 | $21 |
| Haiku 5.5, as scanner | 18,772 | $13 |
| GPT-6.1 Terra, as validator | 463 | $7 |

Haiku did three times Sonnet's calls for an eighth of its cost. The spend
came from two choices the Analyst makes after it is launched:

- **Escalating a marginal Haiku scanner to Sonnet** on long transcripts (four
  checks in round 1, two of which failed validation even on Sonnet). Sonnet
  costs 20 times Haiku per token.
- **Re-validating revised scanners** against a pricier, cross-family
  validator, once per revision.

Neither is wrong in itself. What was missing is a number to weigh them
against.

The 2 Dec battery repeated the pattern on the four rule-breaking runs, which
have long transcripts. The six runs on short-transcript evals spent $6–23
each on scans.

| Run | Scans | Run total | Sonnet scanning | Costliest Analyst |
|---|---|---|---|---|
| r01 orchestrate | $170 | $739 | $122 | $127 |
| r02 orchestrate | $278 | $619 | $157 | $125 |
| r03 diagnose | $538 | $876 | $353 | $212 |
| r04 diagnose | $692 | $944 | $504 | $432 |

Across the four, Sonnet scanning was $1,136 of $1,678 in scans. Each Sonnet
call cost about 9 cents against Haiku's half a cent. On r04, scans were 73%
of the whole run. So the cap matters for long transcripts, and Sonnet
escalation is the decision it most needs to weigh.

## Design

Four pieces. The first three make the cost visible and bound it; the fourth
says what to give up when it doesn't fit.

### 1. A forecast the scan runner can print without calling a model

`scan_checks.py forecast <checks.json> --out <dir> [--only K1,K2]` lists,
per check and role, what a `run` would still send:

- **Input tokens, exact.** The runner already builds every unit's text
  (`units`, `unit_text`) and skips units it has answers for (fingerprints).
  Counting those texts gives the input volume of exactly what remains,
  windows and overlap included.
- **Output tokens, estimated.** The mean output per call from this check's
  own earlier rows, or else from the model's earlier rows in this
  invocation, or else a default of 700 (Haiku averaged about 650 with its
  thinking on the rule-breaking run).
- **Price**, from `spend.py`'s own tables, so the forecast and the spend
  total never disagree on a rate. A model with no price makes the forecast
  print `under-counts:`, as `spend.py` does.

It prints a total and a per-check line (dollars, units, model). It costs
nothing to run, so the Analyst runs it before every full `run`, and a lead
can point it at a check file too.

### 2. A per-round scan budget in the Analyst request

The request gets a structured field: `scan_budget_usd`, a number.

**The lead sets it at batch sizing (Step 4)**, beside the eval dollars it
already projects. The projected scan dollars come from one of two sources:

- **After the first round:** the last round's actual scan spend per episode
  (`spend.py --json` already splits the Analyst's calls by call log, one
  per round), times this
  round's episodes, adjusted if the check list grew.
- **First round:** the headroom survey's Analyst spend per episode, times
  the round's episodes, times the ratio of checks (the survey scans fewer).

The budget is that projection plus 30% headroom, and never more than what
the agreed spend leaves after this round's evals. The lead writes it into
the Pre-registered Predictions block, so batch size reads as episodes,
hours, eval dollars and scan dollars.

### 3. A gate in the scan runner

Every `run` (scans and validation alike) first works out:

> spent so far by this invocation + forecast for this run ≤ scan_budget_usd

Spent-so-far comes from the invocation's own `model_calls_*.jsonl`, priced by
`spend.py`. If the run fits, it goes ahead. If not, it refuses before
sending a single call. It prints the forecast, what is left, and the cheapest
check lines, so the Analyst can see what to cut.

Trial runs (`--limit`) are exempt: they are how the Analyst finds out whether
a question reads well, and they cost cents.

**Backstop:** the call logger every Analyst script loads (`call_log`) keeps a
running tally. Past 1.5 times the budget it refuses further model calls. This
catches spend outside the runner, such as an ad hoc script or a runaway
retry loop. It is a backstop, not the main control: stopping mid-scan leaves
an unbalanced round, which is why the gate refuses up front instead.

### 4. What the Analyst gives up, in order, when a run doesn't fit

This goes in the Analyst's prompt and the interface contract. It follows the
existing rule that stage 4 is thinned before stages 1 to 3:

1. **Thin the open-ended scan (stage 4)** to fewer episodes per condition,
   evenly across conditions.
2. **Stop re-validating a failing scanner** after its second revision, and
   report it as not reliable enough, with its last κ.
3. **Escalate to a pricier scanner only where the forecast fits.** If it
   doesn't, either deploy the marginal cheap scanner labelled as marginal,
   or drop the check. A dropped check is listed under "Behaviours not
   captured by the grader".
4. **Narrow long transcripts** (Transect narrowing) for checks whose
   behaviour sits in known turns.

Never on the list:

- shrinking a validation sample below the threshold's minimum;
- scanning some conditions and not others;
- swapping the validator for one in the scanner's own tier.

If the grader for the primary measure cannot fit even after steps 1 to 4,
the Analyst stops before the full scan. It returns a `PARTIAL REPORT:`
whose "Unfinished work" section carries the forecast, so the lead can raise
the budget (inside the agreed spend), cut conditions, or conclude.

## What changes where

- `subagents/transcript_analyst/scan_checks.py`: the `forecast` command,
  and the gate in `run`.
- `subagents/transcript_analyst/call_log/sitecustomize.py`: the running
  tally and the 1.5 times backstop, reading the budget from an environment
  variable that the launcher sets from the request.
- `scripts/spend.py`: expose its pricing as a function the runner imports.
  It already prices per model and per call log.
- Analyst request schema, `analyst_interface_contract.md` and the Analyst
  prompt: the field, the gate, and the give-up order.
- `orchestrator_responsibilities.md` Step 4 and the Pre-registered
  Predictions template: projected scan dollars and the budget sent.
  `diagnostician_responsibilities.md` gets the same.
- Tests:
  - the forecast's input count matches the rendered units;
  - the gate refuses over budget, passes under it, and exempts `--limit`;
  - the backstop refuses past 1.5 times;
  - a request without the field is rejected when the scope has a spend cap.

## Open choices (on panel cards)

- Whether to add the hard backstop in the call logger at all.
- Whether a request with no `scan_budget_usd` is rejected when the
  investigation has an agreed spend cap, or runs uncapped as now.
- Whether the Analyst degrades on its own (the order above) or stops and
  asks the lead at the first refusal.

## Not in scope

- Capping spend by who pays (parked as `cap-by-pot`).
- Cheaper scanning methods in general, such as caching a window across
  several questions. The call logs show cache reads, so some sharing already
  happens.
- Caps for the other sub-agents. They cost $40 together on this run.
