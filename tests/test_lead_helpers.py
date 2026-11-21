"""Tests for the lead agents' helper scripts and the shipped permission settings.

`check_keys.py` replaces reading `.env` by hand (the smoke-run lead read it via
`.venv/bin/python` + `dotenv`); `new_ids.py` replaces shell loops for minting
opaque condition ids. The settings tests pin the autonomy rule: no `ask` rules
ship (an `ask` stalls an unattended run on a prompt), and Bash routes to
`.env` are denied.
"""

from __future__ import annotations

import json
import re

import pytest

import check_keys as ck
import new_ids as ni
from conftest import REPO_ROOT

SECRET = "sk-ant-SHOULD-NEVER-BE-PRINTED"


# --- check_keys.py -------------------------------------------------------------


def _env(tmp_path, text: str) -> str:
    """Write a `.env` and return its path."""
    p = tmp_path / ".env"
    p.write_text(text)
    return str(p)


@pytest.mark.parametrize("as_json", [False, True])
def test_check_keys_reports_presence_never_values(tmp_path, monkeypatch, capsys, as_json):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", SECRET)
    env = _env(tmp_path, f"# comment\nexport ANTHROPIC_API_KEY={SECRET}\nOPENAI_API_KEY=\"\"\nEXTRA_KEY='{SECRET}'\n")
    args = ["--env-file", env, "--key", "EXTRA_KEY", "--key", "ABSENT_KEY"] + (["--json"] if as_json else [])
    assert ck.main(args) == 0
    out = capsys.readouterr().out
    assert SECRET not in out
    if as_json:
        keys = json.loads(out)["keys"]
        assert keys["ANTHROPIC_API_KEY"] == {"status": "present", "sources": [".env"]}
        assert keys["OPENROUTER_API_KEY"] == {"status": "present", "sources": ["environment"]}
        assert keys["OPENAI_API_KEY"]["status"] == "empty"
        assert keys["EXTRA_KEY"]["status"] == "present"
        assert keys["ABSENT_KEY"]["status"] == "missing"
    else:
        assert re.search(r"OPENAI_API_KEY\s+empty", out)
        assert re.search(r"ABSENT_KEY\s+missing", out)


def test_check_keys_finds_nearest_env_upward(tmp_path, monkeypatch):
    _env(tmp_path, "ANTHROPIC_API_KEY=x\n")
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    assert ck.find_env_file(str(sub)) == str(tmp_path / ".env")


def test_check_keys_exits_zero_without_env(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ck, "find_env_file", lambda start: None)
    assert ck.main([]) == 0
    assert ".env: none found" in capsys.readouterr().out


@pytest.fixture(autouse=True)
def _no_openrouter_network(monkeypatch):
    """Keep every test offline: the limit lookup is stubbed unless a test sets it."""
    monkeypatch.setattr(ck, "fetch_openrouter_key_info", lambda key, timeout=5.0: None)


def _venv(root, packages: dict[str, str]):
    """A fake project `.venv` holding the given ``{name: version}`` distributions."""
    site = root / ".venv" / "lib" / "python3.12" / "site-packages"
    site.mkdir(parents=True)
    (root / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    for name, version in packages.items():
        (site / f"{name}-{version}.dist-info").mkdir()
    return root / ".venv"


def _clear_keys(monkeypatch):
    for name in ck.DEFAULT_KEYS:
        monkeypatch.delenv(name, raising=False)


def test_check_keys_flags_a_key_from_the_wrong_provider(tmp_path, monkeypatch, capsys):
    # The sycophancy run: OPENAI_API_KEY held an OpenRouter key, so every direct
    # OpenAI model failed at preflight with nothing pointing at the key.
    _clear_keys(monkeypatch)
    wrong = "sk-or-v1-SHOULD-NEVER-BE-PRINTED"
    env = _env(tmp_path, f"OPENAI_API_KEY={wrong}\nANTHROPIC_API_KEY={SECRET}\n")
    monkeypatch.chdir(tmp_path)
    assert ck.main(["--env-file", env, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    warnings = report["warnings"]
    assert any("OPENAI_API_KEY" in w and "OpenRouter" in w for w in warnings)
    # A correctly shaped key raises nothing, and no value is ever echoed.
    assert not any("ANTHROPIC_API_KEY" in w and "looks like" in w for w in warnings)
    assert wrong not in json.dumps(report) and SECRET not in json.dumps(report)


@pytest.mark.parametrize("name, value, expected", [
    ("OPENAI_API_KEY", "sk-proj-abc", None),
    ("OPENAI_API_KEY", "sk-abc", None),
    ("OPENAI_API_KEY", "sk-ant-api03-abc", "anthropic"),
    ("ANTHROPIC_API_KEY", "sk-or-v1-abc", "openrouter"),
    ("OPENROUTER_API_KEY", "sk-proj-abc", "openai"),
    ("OPENROUTER_API_KEY", "sk-or-v1-abc", None),
    # Formats Prism does not recognise are left alone rather than guessed at.
    ("ANTHROPIC_API_KEY", "some-new-format", None),
])
def test_key_shape_mismatch(name, value, expected):
    assert ck.key_shape_mismatch(name, value) == expected


def test_check_keys_reports_missing_model_sdks(tmp_path, monkeypatch, capsys):
    # The sycophancy run: inspect_evals keeps the provider SDKs in its `test`
    # group only, so the project environment had neither.
    _clear_keys(monkeypatch)
    env = _env(tmp_path, f"ANTHROPIC_API_KEY={SECRET}\nOPENAI_API_KEY=sk-proj-x\nOPENROUTER_API_KEY=sk-or-v1-x\n")
    _venv(tmp_path, {"anthropic": "2.1.0", "inspect_ai": "0.3.285"})
    monkeypatch.chdir(tmp_path)
    assert ck.main(["--env-file", env, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    sdks = report["sdks"]
    assert sdks["ANTHROPIC_API_KEY"] == {"package": "anthropic", "version": "2.1.0"}
    assert sdks["OPENAI_API_KEY"] == {"package": "openai", "version": None}
    # OpenRouter runs get their SDK from the runner (`uv run --with openai`), so
    # a missing package there is not a problem worth a warning.
    assert "OPENROUTER_API_KEY" not in sdks
    assert any("openai" in w and "OPENAI_API_KEY" in w for w in report["warnings"])
    assert not any("anthropic SDK" in w for w in report["warnings"])


def test_check_keys_without_a_venv_says_it_cannot_tell(tmp_path, monkeypatch, capsys):
    _clear_keys(monkeypatch)
    env = _env(tmp_path, f"ANTHROPIC_API_KEY={SECRET}\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ck, "find_venv", lambda start: None)
    assert ck.main(["--env-file", env]) == 0
    out = capsys.readouterr().out
    assert "environment: no .venv found (SDKs not checked)" in out
    assert "SDK:" not in out and "warning:" not in out


def test_installed_packages_normalises_names(tmp_path):
    venv = _venv(tmp_path, {"Google_GenAI": "1.2.0", "openai": "3.35.1"})
    assert ck.installed_packages(str(venv)) == {"google_genai": "1.2.0", "openai": "3.35.1"}


@pytest.mark.parametrize("info, fragment, warns", [
    ({"limit": 25.0, "limit_remaining": 0.09, "limit_reset": None}, "$0.09 of $25.00 left (key limit)", True),
    ({"limit": 100.0, "limit_remaining": 80.0, "limit_reset": "monthly"},
     "$80.00 of $100.00 left (key limit, resets monthly)", False),
    ({"limit": None, "limit_remaining": None, "limit_reset": None}, "no spending limit on this key", False),
    # No key limit, but a workspace budget (the shape the demo folders' key has).
    ({"limit": None, "limit_remaining": None,
      "effective_budget": {"scope": "workspace", "limit_usd": 650, "remaining_usd": 351.48, "reset_interval": None}},
     "$351.48 of $650.00 left (workspace budget)", False),
    # Both caps: the one with less left is the one a run hits first.
    ({"limit": 25.0, "limit_remaining": 20.0,
      "effective_budget": {"scope": "workspace", "limit_usd": 650, "remaining_usd": 3.0, "reset_interval": "monthly"}},
     "$3.00 of $650.00 left (workspace budget, resets monthly)", True),
    (None, "limit unknown", False),
])
def test_check_keys_reports_the_openrouter_key_limit(tmp_path, monkeypatch, capsys, info, fragment, warns):
    # The sycophancy run's OpenRouter key hit its $25 limit mid-run and cost the
    # run a model; the lead had no way to see the limit at scoping.
    _clear_keys(monkeypatch)
    env = _env(tmp_path, "OPENROUTER_API_KEY=sk-or-v1-SHOULD-NEVER-BE-PRINTED\n")
    monkeypatch.chdir(tmp_path)
    seen = {}

    def fake_fetch(key, timeout=5.0):
        seen["key"] = key
        return info

    monkeypatch.setattr(ck, "fetch_openrouter_key_info", fake_fetch)
    assert ck.main(["--env-file", env]) == 0
    out = capsys.readouterr().out
    assert seen["key"] == "sk-or-v1-SHOULD-NEVER-BE-PRINTED"  # read from .env, used, not shown
    assert "SHOULD-NEVER" not in out
    assert fragment in out
    assert ("warning:" in out and "OpenRouter key" in out) == warns


def test_check_keys_offline_skips_the_limit_lookup(tmp_path, monkeypatch, capsys):
    _clear_keys(monkeypatch)
    env = _env(tmp_path, "OPENROUTER_API_KEY=sk-or-v1-x\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ck, "fetch_openrouter_key_info", lambda key, timeout=5.0: pytest.fail("network used"))
    assert ck.main(["--env-file", env, "--offline"]) == 0
    assert "limit not checked (--offline)" in capsys.readouterr().out


# --- new_ids.py ----------------------------------------------------------------


def test_new_ids_are_opaque_distinct_and_avoid_the_map(tmp_path, monkeypatch, capsys):
    label_map = tmp_path / "CONDITION_LABEL_MAP_iter1.json"
    label_map.write_text(json.dumps({"conditions": {"c_0000": {"name": "x"}}, "notes": "staged as iter_c_0001_x"}))
    # Force the first draws onto the taken ids, so avoidance is exercised.
    draws = iter([0, 1, 0, 2, 3])
    monkeypatch.setattr(ni.secrets, "randbelow", lambda n: next(draws))
    assert ni.main(["2", "--map", str(tmp_path)]) == 0
    assert capsys.readouterr().out.split() == ["c_0002", "c_0003"]


def test_new_ids_default_and_shape(capsys):
    assert ni.main([]) == 0
    out = capsys.readouterr().out.split()
    assert len(out) == 1 and re.fullmatch(r"c_[0-9a-f]{4}", out[0])


def test_new_ids_usage_errors(tmp_path, capsys):
    assert ni.main(["0"]) == 2
    assert ni.main(["1", "--map", str(tmp_path / "missing.json")]) == 2


# --- Shipped settings ----------------------------------------------------------


def _permissions() -> dict:
    return json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())["permissions"]


def test_settings_ship_no_ask_rules():
    # An `ask` rule prompts even in auto mode: a silent stall for an unattended run.
    assert not _permissions().get("ask")


def test_settings_deny_find_exec_and_bash_env_routes():
    deny = set(_permissions()["deny"])
    assert {"Bash(find * -exec *)", "Bash(find * -execdir *)"} <= deny
    # The smoke-run bypass: `.venv/bin/python -c "from dotenv import load_dotenv ..."` —
    # closed by the dotenv patterns, which match through any interpreter path.
    assert {"Bash(*python*load_dotenv*)", "Bash(*python*dotenv_values*)", "Bash(* .env)", "Bash(*/.env)"} <= deny
    # The venv's interpreter itself stays usable: leads legitimately use it to verify
    # an environment copy (e.g. regenerate each arm's prompts and diff them).
    assert not any(rule.startswith("Bash(.venv/bin/python") or "/.venv/bin/python" in rule for rule in deny)
    # The sanctioned replacement is allowed in its documented form.
    allow = set(_permissions()["allow"])
    assert "Bash(uv run --no-project python scripts/check_keys.py)" in allow
    # The sub-agent launch line carries `python-dotenv` and must stay allowed:
    # the deny patterns are on the function names, not the package.
    launch = "Bash(uv run --with claude-agent-sdk==0.2.165 --with python-dotenv python subagents/*)"
    assert launch in allow and "Bash(*dotenv*)" not in deny


def test_settings_deny_changes_to_the_eval_environment():
    # Leads declare dependencies per run (`uv run --with ...`) and never change the
    # eval repo's environment. Dropping an allow rule is not enough: a user's global
    # settings may allow `uv pip *` everywhere (one run installed SDKs that way), and
    # only a deny rule outranks an allow from another scope.
    deny = set(_permissions()["deny"])
    installs = {
        "Bash(uv pip install *)", "Bash(uv pip sync *)", "Bash(uv pip uninstall *)",
        "Bash(uv add *)", "Bash(uv remove *)", "Bash(uv sync)", "Bash(uv sync *)",
        "Bash(uv run pip *)", "Bash(uv run python -m pip *)",
    }
    assert installs <= deny
    # Read-only inspection of the environment stays open: `uv pip list` is how a
    # lead checks which SDK versions are installed.
    assert "Bash(uv pip *)" not in deny and "Bash(uv pip list *)" not in deny
