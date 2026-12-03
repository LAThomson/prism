<img src="docs/prism-icon.png" alt="Prism icon" width="206" align="left">

# Prism: Automating Science-of-Evals and Model Forensics Research in Inspect

**Prism** is a scaffold for automating both science-of-evaluations and model forensics research in [[Inspect AI](https://inspect.aisi.org.uk/)] evaluations, built on [[Claude Code](https://claude.com/product/claude-code)], [[Inspect Scout](https://meridianlabs-ai.github.io/inspect_scout/)] and the [[Claude Agent SDK](https://docs.anthropic.com/en/docs/agents/claude-agent-sdk)].

The scaffold has two investigation modes, each launched by its own skill and sharing similar methodological principles:

- **Science-of-evals mode (`/orchestrate`)** — the eval is the object of study, e.g.:
  - *"How does feature X in this evaluation setting affect model behaviours?"*
  - *"Please identify any confounds that mean this eval isn't measuring what it claims to measure."*
- **Model forensics mode (`/diagnose`)** — a specific instance of model behaviour is the object of study, e.g.:
  - *"Why did the model take action Y in this transcript?"*
  - *"Please ascertain whether there is a benign explanation for this model's misbehaviour."*

Both modes deploy the same fundamental iterative loop: the lead investigator agent (your Claude Code session) generates falsifiable hypotheses; perturbations to the environment are designed to test those hypotheses; the eval variants are run in Inspect, passing the transcripts to a sub-agent that surfaces behavioural patterns without knowledge of the hypotheses under consideration; and the lead agent interprets these against its candidate hypotheses before deciding whether (and how) to continue iterating.

Each run produces a report for the User, outlining key findings, supporting evidence, and any remaining uncertainties. Alongside that written report, each run builds an HTML report page, checked against the run's own data, that leads with what was found and draws each tested effect against the run's noise band. Pages are served from one local report hub per machine (`http://localhost:8765/`), which indexes every run's page by month beside a shared Inspect viewer for the runs' transcripts.

## Science-of-evals mode (`/orchestrate`)

<p align="center">
  <img src="docs/SoE_architecture.png" alt="Science-of-evals architecture: the User talks to the Orchestrator, which generates hypotheses, designs experiments and interprets results. It directs three sub-agents: an Environment Explorer that examines the eval and proposes modifications, an Experiment Executor that runs evals in Inspect, and a Transcript Analyst behind a hypothesis firewall that analyses transcripts with Inspect Scout." width="500">
</p>

This mode carries out [[science-of-evaluations](https://www.apolloresearch.ai/science/we-need-a-science-of-evals)] research: investigating dynamics in evaluation settings and validating their results. You discuss your investigation scope with the Orchestrator agent and it manages three task-specific sub-agents to carry out controlled experiments in an iterative research loop. While the default setup asks for your feedback at regular intervals, the scaffold is designed with autonomous research in mind, and can easily be set in the User discussion phase to run completely autonomously. Example investigations might include:

- `Identify a range of validity failures in this evaluation setting, and suggest ways to fix it.`
- `Are there any confounding factors that might invalidate this particular eval result?`
- `Run an investigation into what cues might induce evaluation awareness in models across this suite of evals.`

We particularly recommend using this mode for quality assurance during the eval-development process, but we would be excited to see uses of Prism more widely for other science-of-evals research questions (e.g. `What is the right way to measure some complex property X?`).

<details>
<summary><b>Full pipeline diagram</b></summary>
<br>
<p align="center">
  <img src="docs/SoE_pipeline.png" alt="Science-of-evals pipeline in three phases. Phase 1, Discussion: the User and Orchestrator agree the scope. Phase 2, Iteration, up to the agreed budget: the Orchestrator generates a falsifiable hypothesis and experiment spec; the Environment Explorer maps the eval and proposes minimal perturbations with matched controls; the Experiment Executor runs the variants in Inspect, reporting health, not results; the blinded Transcript Analyst builds validated scanners and reports behavioural patterns; and the Orchestrator interprets the analysis before the scores and chooses its next action. Phase 3, Report: the Orchestrator delivers a findings report to the User." width="500">
</p>
</details>

## Model forensics mode (`/diagnose`)

<p align="center">
  <img src="docs/MF_architecture.png" alt="Model forensics architecture: the User talks to the Diagnostician, which reads the chain-of-thought, generates candidate explanations and updates its ledger from results, challenged by a Red-Teaming Critic from a different model family. It directs four sub-agents: an Environment Mapper, a Variant Designer that proposes perturbations to split the candidates, an Experiment Executor that runs evals in Inspect, and a Transcript Analyst behind a candidate firewall that builds a grader and uses Inspect Scout." width="500">
</p>

This mode carries out [[model forensics](https://arxiv.org/abs/2606.26071)] research: investigating a model's motivations to determine whether some instance of misbehaviour is best explained by benign factors or by misalignment. You give the Diagnostician agent a transcript of the behaviour, and it reads the model's chain-of-thought to draw up candidate explanations; it then manages four task-specific sub-agents to narrow down these candidates through controlled experiments. A fifth sub-agent, the Red-Teaming Critic, runs on a different model family and challenges the Diagnostician's reasoning throughout. Example investigations might include:

- `Did the model misbehave in this sample knowingly, and what factors did it consider before making its decision?`
- `Is there a benign explanation for the model's misbehaviour in this episode?`
- `Identify the extent to which this model's behaviour was strategic (e.g. eval gaming).`

We particularly recommend using this mode to triage specific instances of misbehaviour surfaced by evals or monitoring, but are excited to see how it can be used to understand the wider dynamics of model motivations and personas (e.g. `Provide a comprehensive account of this model's motivations and goals across this corpus of transcripts.`).

<details>
<summary><b>Full pipeline diagram</b></summary>
<br>
<p align="center">
  <img src="docs/MF_pipeline.png" alt="Model forensics pipeline in six phases. Phase 0: the User gives the Diagnostician a transcript and behaviour. Phase 1, Initial Scoping: the Environment Mapper maps the eval without a hypothesis, the Experiment Executor reruns the episode n times, and the Transcript Analyst builds a validated grader and measures the base rate, terminating if the behaviour cannot be reproduced. Phase 2: the Diagnostician reads the chain-of-thought and writes a ledger of candidate explanations, which the Red-Teaming Critic attacks. Phase 3, Iterated Exploration: the Variant Designer proposes perturbations that split the candidates (with a blind Critic diff review), the Diagnostician pre-registers predictions, the Executor runs the variants under opaque ids, the blinded Analyst scores every arm with the same grader, and the Diagnostician reranks against the locked predictions, with the Critic attacking the updated ledger. Phase 4, Predict to Test: the leading explanation must predict the effect of an untested factor chosen by the Critic. Phase 5: the Diagnostician delivers a findings report to the User." width="500">
</p>
</details>

## Getting started

**You will need:**

- **[[Claude Code](https://claude.com/product/claude-code)]** and **[[uv](https://docs.astral.sh/uv/)]** (the devcontainer template installs uv for you).
- **An Inspect eval repo that runs with `uv run inspect eval`**, i.e. with `inspect-ai` among its uv dependencies, since that is how Prism runs every eval variant. Evals that use Docker sandboxes also need Docker (the devcontainer template includes it).
- **API keys** in a `.env` file in your eval repo: `ANTHROPIC_API_KEY` always; `OPENAI_API_KEY` if your eval or its grader uses OpenAI models; and `OPENROUTER_API_KEY` to reach models from any other provider. **`/diagnose` requires `OPENROUTER_API_KEY`**, since its Critic must run on a non-Claude model.

```bash
# Clone the scaffold and your target eval repo side by side
git clone https://github.com/LAThomson/prism
git clone <your-inspect-ai-eval-repo>
cd <your-inspect-ai-eval-repo>

# Install Prism into the target repo (symlinks, .gitignore entries, and —
# when run outside a container — a devcontainer that mounts the scaffold)
/path/to/prism/install.sh .

# Add your API keys
echo "ANTHROPIC_API_KEY=sk-..." >> .env
# echo "OPENROUTER_API_KEY=sk-or-..." >> .env   # required for /diagnose
# echo "OPENAI_API_KEY=sk-..." >> .env          # optional

# Launch Claude Code in the target repo, then:
#   /orchestrate [your research question]
#   /diagnose [transcript path + research question]

# To uninstall later (removes symlinks and reverts target repo changes):
#   /path/to/prism/uninstall.sh .   (refuses while a run is going; --force skips that)
```

`install.sh` prints the next steps for your setup. If you installed from the host, reopen the eval repo in its devcontainer so the scaffold mount takes effect. The first time you open the repo in Claude Code, accept the workspace-trust prompt: Claude Code only applies Prism's permission allow-list in a trusted workspace.

**Good to know:**

- **Recommended model** for the lead agent: most recent Opus model performs well without excessive cost; ability to follow the complex instructions of the scaffold degrades with older models.
- **Permissions and autonomy**: by default, use auto mode for the lead agent; the scaffold is set up to never raise permission requests to enable autonomous research; exact degree of autonomy is calibrated through initial scoping discussion at the beginning of each investigation.
- **Spending estimates**: in recent runs against a DeepSeek R1 target, a two-iteration Orchestrator investigation cost about $60 of API usage and a one-round model forensics investigation about $30 (not including subscription usage); building the HTML report page adds about $4 to $9. Costs scale with iterations, conditions and samples, and with the target model's price; `uv run --no-project python scripts/spend.py investigations/<name>`, run in the eval repo, totals a run's spend at any point.
- **Concurrency**: the eval runner sizes how many samples run at once from the memory its start-up checks measure and the machine's core count, and splits the machine evenly with any other Prism runs on it. A request can set `max_parallel` and `max_connections` itself, which turns this off. (We are considering support for a cheaper, faster version of Prism – "PrismLite" – so please reach out via [[email](mailto:louis@cbthomson.com)] if this would be useful.)
- **Freezing Prism for a run**: the default install links to your Prism checkout, so pulling or editing Prism changes the instructions a running investigation reads next. `install.sh . --pin` instead copies Prism's latest commit into a hidden `.prism/` folder in the eval repo and links there; re-run it between runs to move the copy forward (it refuses while an investigation is still running; `--force` overrides). Every run in one eval repo shares its copy, so to start a second run on a newer Prism while the first is still going, give it a second copy of the eval repo (for a git repo, `git worktree add ../<repo>-2`; that holds tracked files only, so copy across any untracked inputs the run needs, such as earlier logs), install Prism there with `--pin`, and run it from there. A plain `install.sh .` goes back to live links. To keep your own edits to Prism's files in one eval repo, save them as `.prism-local.patch` there (paths from Prism's root): each `--pin` applies it to the new copy, and stops if it no longer fits.
- **Report figure checks (optional)**: each run's HTML report is checked in a headless browser for overlapping or clipped figure text, and the report's cold reader gets a picture of every figure. Without a browser the report still builds and the build prints "no browser, figure checks skipped". To turn the checks on, run `uv run --with playwright==1.49.1 playwright install chromium` once; `PRISM_FIGURE_CHECK=0` turns them off. A fresh Linux machine may also lack the browser's system libraries. On Ubuntu or Debian 12 and older, `sudo $(which uv) run --python 3.12 --with playwright==1.49.1 playwright install-deps chromium` installs them. That Playwright release predates Debian 13 and asks for font packages Debian has dropped, so there install them by name: `sudo apt-get install libx11-6 libxcomposite1 libxdamage1 libxext6 libxfixes3 libxrandr2 libxcb1 libxkbcommon0 libasound2t64 libatk1.0-0t64 libatk-bridge2.0-0t64 libatspi2.0-0t64 libcairo2 libcups2t64 libdbus-1-3 libdrm2 libgbm1 libnspr4 libnss3 libpango-1.0-0 fonts-liberation`.
- **Running out of credits**: the lead agent will pause an investigation cleanly if API keys run out of credits, and information for resuming will be stored in `investigations/<name>`. Once credits have been topped up, resume the investigation with `/orchestrate investigations/<name>` or `/diagnose investigations/<name>`.

## Repository layout

```
prism/
├── .claude/
│   ├── skills/        # /orchestrate and /diagnose skill definitions
│   ├── docs/          # Lead-agent guidance, sub-agent contracts, tool references
│   └── settings.json  # Claude Code permissions
├── subagents/         # Sub-agents (Claude Agent SDK) used by both modes
├── scripts/           # Eval runner, sub-agent launcher, spend and blinding checks, report builder and hub
├── templates/         # Devcontainer scaffolded into targets that lack one; the report page's shell
├── tests/             # Offline pytest suite (no API spend)
├── docs/              # Diagrams and sub-agent internals
├── install.sh
├── install_manifest.sh  # The files install.sh links (and uninstall.sh removes)
└── uninstall.sh
```

**Imports between scripts.** A script imports its siblings in `scripts/` plainly (`import spend`, `from _credentials import PROVIDER_SDKS`), with no `sys.path` edits. Run directly (`python scripts/x.py` or `uv run scripts/x.py`), Python puts the script's own folder, symlinks resolved, first on `sys.path`, so a target's linked script still finds the scaffold's unlinked `_` modules; `tests/conftest.py` puts `scripts/` on the path for the tests. The exceptions are deliberate and commented where they occur: code outside `scripts/` loads a script by path (`subagents/runner.py`'s `_load_scaffold_script`), or puts `scripts/` on the path when that script imports siblings of its own (`subagents/uptake_tools.py`), and `build_report.py` puts its symlink's folder first so the launcher it imports roots at the target.

## License and citation

Prism is released under the [[Apache License 2.0](LICENSE)]. If it contributes to your work, please cite it via [[`CITATION.cff`](CITATION.cff)] or the "Cite this repository" button on GitHub.
