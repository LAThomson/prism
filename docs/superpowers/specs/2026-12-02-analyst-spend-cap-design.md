# Cheaper Analyst scans by default, not a cap

Status: decided and built, 3 Dec 2026. This replaces a 2 Dec proposal for a
per-round scan budget with a gate. Louis turned that down: the problem was
that scans cost so much in the first place, not that the Analyst ran on.

## Why

On the rule-breaking demo run (26 Nov), the Analyst's scanner and validator
calls cost $196 of the run's $369. The 2 Dec battery repeated this on its
four rule-breaking runs, which have long transcripts:

| Run | Scans | Run total |
|---|---|---|
| r01 orchestrate | $170 | $739 |
| r02 orchestrate | $278 | $619 |
| r03 diagnose | $538 | $876 |
| r04 diagnose | $692 | $944 |

- **The six short-transcript runs** spent $6–23 each on scans.
- **Where the four runs' $1,678 went:**
  - Sonnet as scanner: $1,136.
  - Validators: $389.
  - Haiku as scanner: $152.
- **Why Sonnet ran at all:** the Analyst contract moved any scanner below `reliable` (κ < 0.6) to Sonnet, at 20 times Haiku's price per token.
- **What drives a call's cost:** writing the transcript into the prompt cache, 77–87% of each scanner call's cost. So the price per token is the lever.
- **The lead's projection missed:** r03's lead estimated scans at about a fifth of what they cost.

## What the scanner study found

These are the 385 validation disagreements from 79 weak checks in the battery. Helpers checked each one against the transcript.

- **Who was right:**
  - the validator: 45%;
  - neither, because the question didn't settle the case: 35%;
  - the scanner: 19%.
- **About two thirds** would likely have been prevented by a clearer question.
- **Sonnet as scanner** made the same kinds of mistakes as Haiku.
- **Validators** were wrong mostly by counting options the agent had rejected.
- **The common undecided cases:**
  - options listed and rejected;
  - steps merged into one message;
  - decisions later reversed;
  - status labels versus judgements;
  - stated plans versus actions.

A test on 12 weak long-transcript checks (about $35) measured the share of a true difference each variant keeps (Youden's J against the validator):

| Variant | Score |
|---|---|
| Original Haiku | 0.61 |
| Quote the evidence first | 0.58 |
| Higher effort | 0.61 |
| Both | 0.56 |
| Rewritten question | 0.67 (3 of 10 checks at 0.8 or above) |

Some rewrites changed what was measured and became near-universal. So a rewrite needs a yes-rate check and a fresh validation sample.

## What changed

- **Haiku is the only scanner** (`analyst_interface_contract.md` §Scanning model). A scanner below `reliable` gets a sharper question, never a larger model, and is reported at the κ it reaches.
- **Question rules and disagreement triage** (Analyst system prompt):
  - settle the common cases in the question;
  - one condition per question;
  - ask for what the text shows, not for a motive;
  - leave to code what code can decide;
  - sort each disagreement into missed evidence, unclear question or validator error;
  - check a rewrite's yes-rate before re-validating.
- **A free cost forecast:** `scan_checks.py forecast`. The lead's batch sizing and the Diagnostician's budget exit now count scan dollars, projected per episode and check.
- **Detectable effects scaled by κ:** a scanner at κ shows a true difference at about κ times its size. So the lead divides its detectable effect by κ, and a marginal scanner's null is reported as *too weak to tell*.

## Not done, and why

- **No budget gate, backstop or cap:** Louis chose cheaper defaults instead.
- **No batch API by default.**
  - Anthropic, OpenAI and Gemini give 50% off batch requests, and Inspect supports all three. OpenRouter's batch API isn't supported by Inspect.
  - **But the scan runner can't use it well as it stands:**
    - it caps requests at 20 in flight, so batches never fill;
    - for Anthropic, batching breaks the check-by-check cache ordering it relies on, and could cost more when few cache hits land;
    - batches take 20 minutes to 2 hours typically, and up to 24, past the Analyst's hour-long command limit.
  - At most it is worth an opt-in for validators or offline re-scans, after a runner change.
- **No bigger judge model for validation:** validators were wrong in only a fifth of disagreements.
- **Validator cost** ($389 across the four runs) is the next lever; a breakdown by cause is under way.
