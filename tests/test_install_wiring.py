"""Every scaffold file is wired into each mechanical surface.

`install_manifest.sh` is the one list of files linked into a target;
`install.sh` links them and derives the target's `.gitignore` lines from it,
and `uninstall.sh` unlinks them, so those three cannot drift apart. What
remains to check: every lead-facing script is in the list, every listed file
exists, every linked file is gitignored and unlinked (shown by running the
installer for real), and each script has a `settings.json` allow rule in the
exact form its own Usage documents. A miss on any of them is silent until a
target repo cannot run (or commits) the file.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from conftest import REPO_ROOT

# Underscored scripts (`_patch_devcontainer.py`, `_live_runs.py`, `_report_*`)
# are install-time plumbing or modules the linked scripts import from beside
# their real path; never linked into a target.
SCRIPTS = sorted(p.name for p in (REPO_ROOT / "scripts").glob("*.py") if not p.name.startswith("_"))

# Linked into targets (other scripts import them) but deliberately given no
# allow rule: the uptake check's one-shot command calls paid models outside
# the Designer, whose tool is the uptake check's intended route, so a lead running it
# should meet a permission prompt. The log masker is run by assign_labels.py
# itself; a lead has no reason to run it by hand.
NOT_FOR_LEADS = {"uptake_check.py", "mask_logs.py"}

# install.sh reads its mode override from an env var named after the scaffold
# folder (PRISM_INSTALL_MODE for "prism"); in_container keeps the run from
# touching any devcontainer.
MODE_VAR = REPO_ROOT.name.upper().replace("-", "_") + "_INSTALL_MODE"


def _manifest(command: str) -> list[str]:
    """Source install_manifest.sh in bash and return one command's output lines.

    Parameters
    ----------
    command : str
        Bash run after sourcing, e.g. ``printf '%s\\n' "${LINKED_FILES[@]}"``.

    Returns
    -------
    list[str]
        The command's stdout, one entry per line (blank lines kept).
    """
    script = f'SCAFFOLD_NAME={REPO_ROOT.name}; source "{REPO_ROOT / "install_manifest.sh"}"; {command}'
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout
    return out.splitlines()


LINKED = _manifest("printf '%s\\n' \"${LINKED_FILES[@]}\"")


def _documented_invocation(script: str) -> str:
    """The `uv run … python scripts/<script>` prefix the script's docstring documents.

    Parameters
    ----------
    script : str
        Script file name under scripts/, e.g. ``"spend.py"``.

    Returns
    -------
    str
        The documented invocation prefix, e.g. ``"uv run --no-project python scripts/spend.py"``.
    """
    text = (REPO_ROOT / "scripts" / script).read_text()
    # `--with <pin>` flags, where a script documents any, are part of the documented form.
    m = re.search(rf"(uv run (?:--no-project )?(?:--with \S+ )*python scripts/{re.escape(script)})", text)
    assert m, f"{script} documents no `uv run … python scripts/{script}` invocation"
    return m.group(1)


def _is_ignored(rel: str, entries: list[str]) -> bool:
    """Whether a gitignore line names this file, or a folder it sits in.

    Parameters
    ----------
    rel : str
        Path relative to the target root.
    entries : list[str]
        The target's .gitignore lines.

    Returns
    -------
    bool
        True when an exact entry or a ``folder/`` entry covers ``rel``.
    """
    return any(rel == e or (e.endswith("/") and rel.startswith(e)) for e in entries)


# ---------------------------------------------------------------------------
# The manifest and the scripts that read it
# ---------------------------------------------------------------------------


def test_script_list_is_not_empty():
    assert "execute_evals.py" in SCRIPTS and "launch_subagent.py" in SCRIPTS


def test_install_and_uninstall_both_read_the_manifest():
    for script, call in (("install.sh", "link_file"), ("uninstall.sh", "unlink_file")):
        text = (REPO_ROOT / script).read_text()
        assert 'source "$SCAFFOLD_DIR/install_manifest.sh"' in text, script
        assert re.search(rf'for rel_path in "\$\{{LINKED_FILES\[@\]\}}"; do\n\s+{call} "\$rel_path"', text), script
        # No file is listed by hand any more
        assert not re.search(rf'^{call} "', text, re.M), f"{script} still lists a file by hand"
    assert "< <(gitignore_entries)" in (REPO_ROOT / "install.sh").read_text()


def test_every_subagent_module_is_linked():
    # A target's subagents/ is a real folder of per-file links, so the agents
    # import a module there only if it is linked; r01's Explorer died on a
    # missing `subagents.uptake_tools`
    tracked = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "subagents/*.py"], capture_output=True, text=True, check=True
    ).stdout.split()
    assert "subagents/uptake_tools.py" in tracked
    missing = [rel for rel in tracked if rel not in LINKED]
    assert not missing, f"install_manifest.sh does not link {missing}"


def test_every_linked_file_exists_and_is_listed_once():
    assert len(LINKED) == len(set(LINKED)), "a file is listed twice"
    for rel in LINKED:
        assert (REPO_ROOT / rel).is_file(), f"install_manifest.sh lists {rel}, which does not exist"


def test_every_subagent_module_is_linked():
    # A sub-agent module left out of the manifest is missing from every
    # installed repo, so the helper importing it fails on launch (the uptake
    # check's shared module did this to every run of an overnight battery)
    modules = sorted(str(p.relative_to(REPO_ROOT)) for p in (REPO_ROOT / "subagents").rglob("*.py")
                     if "__pycache__" not in p.parts)
    missing = [m for m in modules if m not in LINKED]
    assert not missing, f"install_manifest.sh does not link {missing}"


def test_every_linked_file_is_gitignored():
    entries = _manifest("gitignore_entries")
    for rel in LINKED:
        assert _is_ignored(rel, entries), f"install_manifest.sh links {rel} but no gitignore entry covers it"
    # The doc whose omission prompted the shared list
    assert ".claude/docs/references/transect_reference.md" in entries


@pytest.mark.parametrize("script", SCRIPTS)
def test_script_is_linked_and_allowed(script):
    rel = f"scripts/{script}"
    allow = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())["permissions"]["allow"]

    assert rel in LINKED, f"install_manifest.sh does not list {rel}"
    rule = f"Bash({_documented_invocation(script)} *)"
    if script in NOT_FOR_LEADS:
        assert rule not in allow, f"{rule} is for the Designer's tool and by-hand checks, not for leads to run unprompted"
        return
    assert rule in allow, f"settings.json lacks the documented form {rule}"


# ---------------------------------------------------------------------------
# A real install and uninstall
# ---------------------------------------------------------------------------


def _run(script: str, target: Path) -> subprocess.CompletedProcess:
    """Run install.sh or uninstall.sh from the checkout in in-container mode.

    Parameters
    ----------
    script : str
        ``"install.sh"`` or ``"uninstall.sh"``.
    target : Path
        The target repository folder.

    Returns
    -------
    subprocess.CompletedProcess
        The finished run, with stdout and stderr captured as text.
    """
    env = {**os.environ, MODE_VAR: "in_container"}
    return subprocess.run(["bash", str(REPO_ROOT / script), str(target)], capture_output=True, text=True, env=env)


def test_install_links_and_ignores_every_file_and_uninstall_removes_them(tmp_path):
    target = tmp_path / "target"
    (target / "scripts").mkdir(parents=True)
    (target / "scripts" / "own.py").write_text("# the target's own\n")

    result = _run("install.sh", target)
    assert result.returncode == 0, result.stdout + result.stderr
    ignored = (target / ".gitignore").read_text().splitlines()
    for rel in LINKED:
        assert os.readlink(target / rel) == str(REPO_ROOT / rel), rel
        assert _is_ignored(rel, ignored), f"{rel} is linked but not gitignored"

    result = _run("uninstall.sh", target)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not any(p.is_symlink() for p in target.rglob("*")), "a link survived uninstall"
    # Emptied scaffold folders go; the target's own files and folders stay
    assert not (target / "subagents").exists() and not (target / ".claude" / "docs").exists()
    assert (target / "scripts" / "own.py").is_file()
