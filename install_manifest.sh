# The one list of scaffold files linked into a target repository.
#
# Sourced (not run) by install.sh and uninstall.sh, so a new script, doc or
# sub-agent file is added here once and is then linked, gitignored and
# unlinked alike. Paths are relative to the scaffold root and to the target.
#
# Underscored scripts (`_report_data.py`, `_live_runs.py`, ...) are not
# listed: they are only imported by the linked scripts, or run by the install
# scripts from the scaffold checkout, and Python finds an imported sibling
# beside a linked script's real path, so they need no link of their own.
#
# Adding a lead-facing script also needs a `settings.json` allow rule in the
# form its Usage documents; tests/test_install_wiring.py checks all of this.

LINKED_FILES=(
    # scripts
    "scripts/dump_transcripts.py"
    "scripts/execute_evals.py"
    "scripts/launch_subagent.py"
    "scripts/spend.py"
    "scripts/lint_log.py"
    "scripts/openrouter_endpoints.py"
    "scripts/ledger_to_json.py"
    "scripts/check_report.py"
    "scripts/check_blinding.py"
    "scripts/check_pilots.py"
    "scripts/check_rates.py"
    "scripts/eval_scores.py"
    "scripts/check_keys.py"
    "scripts/new_ids.py"
    "scripts/assign_labels.py"
    "scripts/mask_logs.py"
    "scripts/pilot_verdict.py"
    "scripts/headroom.py"
    "scripts/noise_band.py"
    "scripts/uptake_check.py"
    "scripts/check_uptake_text.py"
    "scripts/run_status.py"
    "scripts/prism_version.py"
    "scripts/serve_report.py"
    "scripts/build_report.py"

    # subagents
    "subagents/__init__.py"
    "subagents/cli.py"
    "subagents/runner.py"
    "subagents/uptake_tools.py"

    "subagents/environment_explorer/__init__.py"
    "subagents/environment_explorer/agent.py"
    "subagents/environment_explorer/main.py"
    "subagents/environment_explorer/system_prompt.py"

    "subagents/experiment_executor/__init__.py"
    "subagents/experiment_executor/agent.py"
    "subagents/experiment_executor/main.py"
    "subagents/experiment_executor/system_prompt.py"

    "subagents/transcript_analyst/__init__.py"
    "subagents/transcript_analyst/agent.py"
    "subagents/transcript_analyst/call_log/sitecustomize.py"
    "subagents/transcript_analyst/forensic_checks.py"
    "subagents/transcript_analyst/long_transcripts.py"
    "subagents/transcript_analyst/scan_checks.py"
    "subagents/transcript_analyst/scan_spec.py"
    "subagents/transcript_analyst/transect_tools.py"
    "subagents/transcript_analyst/main.py"
    "subagents/transcript_analyst/system_prompt.py"

    "subagents/environment_mapper/__init__.py"
    "subagents/environment_mapper/agent.py"
    "subagents/environment_mapper/main.py"
    "subagents/environment_mapper/system_prompt.py"

    "subagents/variant_designer/__init__.py"
    "subagents/variant_designer/agent.py"
    "subagents/variant_designer/main.py"
    "subagents/variant_designer/system_prompt.py"

    "subagents/redteam_critic/__init__.py"
    "subagents/redteam_critic/agent.py"
    "subagents/redteam_critic/main.py"
    "subagents/redteam_critic/system_prompt.py"

    "subagents/report_writer/__init__.py"
    "subagents/report_writer/agent.py"
    "subagents/report_writer/main.py"
    "subagents/report_writer/system_prompt.py"

    "subagents/report_reader/__init__.py"
    "subagents/report_reader/agent.py"
    "subagents/report_reader/main.py"
    "subagents/report_reader/system_prompt.py"

    "subagents/report_line_editor/__init__.py"
    "subagents/report_line_editor/agent.py"
    "subagents/report_line_editor/main.py"
    "subagents/report_line_editor/system_prompt.py"

    # .claude/docs
    ".claude/docs/investigator/orchestrator_analyst_guide.md"
    ".claude/docs/contracts/analyst_forensic_addendum.md"
    ".claude/docs/contracts/analyst_interface_contract.md"
    ".claude/docs/contracts/critic_interface_contract.md"
    ".claude/docs/contracts/designer_interface_contract.md"
    ".claude/docs/investigator/diagnostician_analyst_guide.md"
    ".claude/docs/investigator/diagnostician_responsibilities.md"
    ".claude/docs/investigator/eval_science_principles.md"
    ".claude/docs/contracts/executor_interface_contract.md"
    ".claude/docs/contracts/explorer_interface_contract.md"
    ".claude/docs/references/inspect_reference.md"
    ".claude/docs/contracts/mapper_interface_contract.md"
    ".claude/docs/contracts/report_line_editor_interface_contract.md"
    ".claude/docs/contracts/report_reader_interface_contract.md"
    ".claude/docs/contracts/report_writer_interface_contract.md"
    ".claude/docs/references/report_example_page.html"
    ".claude/docs/references/report_reader_feedback.md"
    ".claude/docs/investigator/model_forensics_principles.md"
    ".claude/docs/investigator/orchestrator_responsibilities.md"
    ".claude/docs/references/scan_runner_reference.md"
    ".claude/docs/references/scout_reference.md"
    ".claude/docs/references/transect_reference.md"
    ".claude/docs/investigator/subagent_invocation.md"
    ".claude/docs/pipelines.json"

    # .claude/skills
    ".claude/skills/orchestrate/SKILL.md"
    ".claude/skills/orchestrate/experimental-design-patterns.md"
    ".claude/skills/orchestrate/hypothesis-methodology.md"
    ".claude/skills/diagnose/SKILL.md"
    ".claude/skills/diagnose/candidate-methodology.md"
    ".claude/skills/diagnose/perturbation-design-patterns.md"

    # .claude/settings.json
    ".claude/settings.json"
)

# Folders the target's .gitignore covers whole, in place of one line per
# linked file inside them: they hold nothing but scaffold files.
GITIGNORED_DIRS=(
    "subagents/"
    ".claude/skills/diagnose/"
    ".claude/skills/orchestrate/"
)

# Gitignored but never linked: files install.sh or a run writes in the
# target (backups, the pinned copy, local notes, autopilot state).
# Uses $SCAFFOLD_NAME, which the sourcing script sets first.
GITIGNORED_EXTRAS=(
    ".claude/autopilot/"
    "CLAUDE.local.md"
    ".devcontainer/devcontainer.json.pre-scaffold"
    ".gitignore.pre-scaffold"
    ".scaffold-localizations"
    "/.$SCAFFOLD_NAME/"
)

# --- Derived lists ---

# Print the lines install.sh appends to the target's .gitignore: a header,
# the whole-folder entries, each linked file outside those folders, then the
# extras. Every linked file is therefore covered by exactly one entry.
gitignore_entries() {
    local f d covered
    echo ""
    echo "# $SCAFFOLD_NAME scaffold (symlinks managed by $SCAFFOLD_NAME/install.sh)"
    printf '%s\n' "${GITIGNORED_DIRS[@]}"
    for f in "${LINKED_FILES[@]}"; do
        covered=0
        for d in "${GITIGNORED_DIRS[@]}"; do
            if [ "${f#"$d"}" != "$f" ]; then covered=1; fi
        done
        if [ "$covered" = "0" ]; then echo "$f"; fi
    done
    printf '%s\n' "${GITIGNORED_EXTRAS[@]}"
}

# Print the folders uninstall.sh may remove once emptied, deepest first so a
# child goes before its parent: every folder holding a linked file, except
# the top-level `scripts/` and `.claude/`, which targets often own.
linked_dirs_deepest_first() {
    local f d
    for f in "${LINKED_FILES[@]}"; do
        d="$(dirname "$f")"
        while [ "$d" != "." ] && [ "$d" != "scripts" ] && [ "$d" != ".claude" ]; do
            echo "$d"
            d="$(dirname "$d")"
        done
    done | awk -F/ '!seen[$0]++ { print NF "\t" $0 }' | sort -t$'\t' -k1,1nr -k2 | cut -f2
}
