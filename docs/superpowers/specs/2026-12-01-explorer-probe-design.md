# Belief probe for the Environment Explorer: short design

## Intent

Give the science-of-evals Explorer the belief probe the Variant Designer already has, so its edits are tested and revised on single turns of the target before the Orchestrator pilots them. Louis asked for this once the Designer's version worked. It now does: in a live trial on the rule-breaking run, the Designer's probe confirmed one edit first time, revised a second until it registered, and kept back a third that never registered in four placements, all for $0.57 of probe calls. A failed pilot costs about 38 minutes and $31.

## Goals, non-goals, anti-goals

- **Goal.** The Explorer probes every strength of every new edit and revises up to three times, under the same rules, budget and records as the Designer.
- **Non-goal.** Replacing the pilot. The Orchestrator still pilots every strength and its construal check decides each arm.
- **Non-goal.** New probe mechanics. `scripts/belief_probe.py` is used as it stands.
- **Anti-goal.** The Explorer seeing outcomes. As for the Designer, it sees only counts, test-awareness counts, realism flags on its own edit and spend; eval logs are closed to it.

## How it differs from the Designer

1. **No construal check yet.** The Orchestrator writes construal checks at Step 2b, after the Explorer reports, whereas the Designer writes its own manipulation check. So the Explorer writes, per variant, a probe question in the form of a construal check (one that could come out negative) and a neutral question for the elicited pass, and reports both.
2. **Where the episode comes from.** At the first iteration the only unmodified episodes are the headroom survey's, of the chosen eval and frozen model. On a derived environment, the earlier arm's log, as for the Designer.
3. **No Critic.** The science-of-evals loop has no Critic, so realism flags go to the Orchestrator, who reads them before choosing conditions.

## Approach

One sensible way: reuse the Designer's plumbing.

- Move the probe tool plumbing (`validate_probe`, `build_probe_tools`, the session factory, the total probe cap) out of `subagents/variant_designer/agent.py` into a shared module both agents import. A second copy would drift.
- Explorer: an optional `probe` request field (same fields as the Designer's), the in-process tools when present, a Belief Probe prompt section, a probe-and-revise step in its system prompt, eval logs and saved probe turns restricted, and a per-variant **Probe** field in its report with the probe question, the elicit question, the reading point, the final counts and any realism flags.
- Orchestrator: send `probe` in every Explorer request once an unmodified log of the environment exists; read each variant's Probe field; pilot every strength; run `check_probe_text.py` after the pilot and record `probe_text`, as the Diagnostician does.
- `spend.py`: count the Explorer's probe calls on the belief probe line.

Rejected: having the Orchestrator supply probe questions. It can't: it doesn't know the sites or variants until the Explorer reports.

## My call (on a card)

The Explorer's probe question becomes the starting draft of the Orchestrator's construal check for that condition. The Orchestrator still owns the check, edits it as its guide says and pilots it. The probe then measures roughly what the pilot will. The alternative is the Orchestrator writing its check from scratch, which keeps the check independent of the agent that wrote the edit, at the cost of a probe signal that may not match what the pilot measures.

## Left to the builder

Wording of the Explorer's prompt step and contract section (mirroring the Designer's, with the trial's lessons: probe a belief formed mid-episode after the events that form it; judge on natural counts when the asked control is already at ceiling); test layout.
