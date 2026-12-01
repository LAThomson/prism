"""Report which provider API keys are present — never their values.

Both lead agents check credentials at scoping (the Orchestrator's Phase 1 key
check, the Diagnostician's Phase 0 cross-family Critic gate). Doing that by
hand means reading or sourcing ``.env``: ``cat .env``, ``set -a; . ./.env``,
``python -c 'from dotenv import …'``. Each of those puts secrets into the
transcript, and the shipped settings deny reading ``.env``, so in an unattended
run the attempt either stalls on a permission prompt or is refused. This
script is the sanctioned route: it reads the environment and the nearest
``.env`` itself, and prints only *whether* each key is set.

The leads never need the values: ``scripts/launch_subagent.py`` and Inspect
load ``.env`` themselves when they run.

Beyond presence, three start-up problems are caught here, each of which once
cost a run hours or a model (the sycophancy demo hit all three):

- **A key from the wrong provider.** Each value's prefix is compared with its
  provider's (``sk-ant-`` Anthropic, ``sk-or-`` OpenRouter, other ``sk-``
  OpenAI). Only the provider it looks like is printed, never the value.
- **A missing model SDK.** Every direct route needs its provider's SDK
  (``anthropic/`` models ``anthropic``, ``openai/`` ``openai``, ``google/``
  ``google-genai``; the map is ``_credentials.PROVIDER_SDKS``), checked for
  each such key that is present, and the leads may not install packages into
  the eval repo's own environment (the nearest ``.venv``). The eval runner adds a missing one to
  each run with ``uv run --with`` (as it always does for OpenRouter's), so
  this is a heads-up for the user, not a blocker.
- **An OpenRouter key's spending limit.** The key's own limit and what is
  left, from OpenRouter's ``GET /api/v1/key``, so a run can be sized to fit.
  ``--offline`` skips this lookup.

Usage
-----
    uv run --no-project python scripts/check_keys.py [--key NAME ...] [--env-file PATH] [--json] [--offline]

Checked by default: ``ANTHROPIC_API_KEY``, ``OPENROUTER_API_KEY``,
``OPENAI_API_KEY``; ``--key`` adds more (repeatable). The ``.env`` used is
``--env-file`` if given, else the first ``.env`` found walking up from the
current directory (the same file ``python-dotenv`` and Inspect pick up when
run from here). The default is the normal case; ``--env-file`` is for another
file, and the shipped settings deny any command naming a bare ``.env``, so
pass it as a path to a differently named file.

Example output::

    .env: /workspaces/project/.env
    environment: /workspaces/project/.venv
    ANTHROPIC_API_KEY   present (environment, .env)
      SDK: anthropic 2.1.0
    OPENROUTER_API_KEY  present (.env)
      limit: $0.09 of $25.00 left (key limit)
    OPENAI_API_KEY      present (.env)
      SDK: openai not installed
    warning: OPENAI_API_KEY looks like an OpenRouter key; models on that route will fail
    warning: the openai SDK is not installed in the eval repo's environment, so the eval runner will add it to every run, for the target or a helper model (OPENAI_API_KEY)
    warning: the OpenRouter key has $0.09 of $25.00 left (key limit); runs on it will stop when it runs out

Exit status is always 0: a missing key is information for the lead, not an
error of this script.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any

from _credentials import PROVIDER_SDKS

# The providers the scaffold routes to: Anthropic direct, OpenRouter, and
# OpenAI (a target model's provider; not a sub-agent route).
DEFAULT_KEYS: tuple[str, ...] = ("ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY")

# Which provider each key belongs to, and how that provider's keys begin.
# Order matters in `key_provider`: the specific prefixes before OpenAI's bare `sk-`.
KEY_PROVIDERS: dict[str, str] = {
    "ANTHROPIC_API_KEY": "anthropic",
    "OPENROUTER_API_KEY": "openrouter",
    "OPENAI_API_KEY": "openai",
    "GOOGLE_API_KEY": "google",
}
PROVIDER_PREFIXES: tuple[tuple[str, str], ...] = (
    ("sk-ant-", "anthropic"),
    ("sk-or-", "openrouter"),
    ("sk-", "openai"),
)
PROVIDER_NAMES = {"anthropic": "Anthropic", "openrouter": "OpenRouter", "openai": "OpenAI"}

# The SDK Inspect needs in the eval repo's environment for each direct
# route's key, from the map the eval runner also uses (`_credentials.py`).
# OpenRouter has none on purpose: the runner declares `openai` per run.
KEY_SDKS: dict[str, str] = {
    key: PROVIDER_SDKS[provider] for key, provider in KEY_PROVIDERS.items() if provider in PROVIDER_SDKS
}

OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"

# Below this many dollars left on the OpenRouter key, the lead is warned: a
# single Analyst validation pass has cost more than that.
OPENROUTER_LOW_REMAINING = 5.0


# --- .env and environment -------------------------------------------------------


def find_env_file(start: str) -> str | None:
    """The nearest ``.env`` at or above ``start``.

    Parameters
    ----------
    start : str
        Directory to start from.

    Returns
    -------
    str | None
        Absolute path of the first ``.env`` found walking upward, or ``None``.
    """
    d = os.path.abspath(start)
    while True:
        candidate = os.path.join(d, ".env")
        if os.path.isfile(candidate):
            return candidate
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def env_file_values(path: str) -> dict[str, str]:
    """The names a ``.env`` file assigns, with their values.

    The values stay inside this script: they are used to judge emptiness and
    key shape and to query OpenRouter, and are never returned to the caller of
    `main` or printed.

    Parameters
    ----------
    path : str
        The ``.env`` file.

    Returns
    -------
    dict[str, str]
        Name → value (``KEY="abc" # note`` -> ``{"KEY": "abc"}``). Comments,
        blank lines and ``export`` prefixes are handled; an unreadable file
        gives ``{}``.
    """
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return out
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        name, _, value = line.partition("=")
        # Strip an inline comment and surrounding quotes before judging emptiness.
        out[name.strip()] = value.split(" #", 1)[0].strip().strip("'\"")
    return out


def env_file_names(path: str) -> dict[str, bool]:
    """Which names a ``.env`` file assigns, and whether each value is non-empty.

    Parameters
    ----------
    path : str
        The ``.env`` file.

    Returns
    -------
    dict[str, bool]
        Name → ``True`` when assigned a non-empty value
        (``KEY=abc`` -> ``{"KEY": True}``, ``KEY=""`` -> ``{"KEY": False}``).
    """
    return {name: bool(value) for name, value in env_file_values(path).items()}


def check(keys: list[str], env_file: str | None) -> dict[str, Any]:
    """Presence of each key in the environment and in the ``.env`` file.

    Parameters
    ----------
    keys : list[str]
        Variable names to check.
    env_file : str | None
        The ``.env`` file to consult, if any.

    Returns
    -------
    dict
        ``{"env_file": path | None, "keys": {name: {"status": s, "sources": [...]}}}``
        where ``s`` is ``present`` (non-empty somewhere), ``empty`` (assigned
        but blank everywhere it appears) or ``missing``, and ``sources`` lists
        where it is non-empty (``environment``, ``.env``).
    """
    file_names = env_file_names(env_file) if env_file else {}
    report: dict[str, Any] = {"env_file": env_file, "keys": {}}
    for name in keys:
        sources: list[str] = []
        seen = False
        if name in os.environ:
            seen = True
            if os.environ[name].strip():
                sources.append("environment")
        if name in file_names:
            seen = True
            if file_names[name]:
                sources.append(".env")
        status = "present" if sources else ("empty" if seen else "missing")
        report["keys"][name] = {"status": status, "sources": sources}
    return report


def key_values(name: str, env_file: str | None) -> list[str]:
    """Every non-empty value ``name`` has, from the environment and the ``.env``.

    Both are returned because Inspect and the launcher may pick either one, so
    a wrong key in either is worth a warning.

    Parameters
    ----------
    name : str
        The variable.
    env_file : str | None
        The ``.env`` file, if any.

    Returns
    -------
    list[str]
        Distinct values, environment first.
    """
    values = [os.environ.get(name, "").strip()]
    if env_file:
        values.append(env_file_values(env_file).get(name, ""))
    return list(dict.fromkeys(v for v in values if v))


# --- Key shape ------------------------------------------------------------------


def key_provider(value: str) -> str | None:
    """The provider a key's prefix belongs to, if it is one Prism knows.

    Parameters
    ----------
    value : str
        A key value.

    Returns
    -------
    str | None
        ``"anthropic"``, ``"openrouter"`` or ``"openai"``; ``None`` for an
        unrecognised format (``"sk-or-v1-…"`` -> ``"openrouter"``).
    """
    for prefix, provider in PROVIDER_PREFIXES:
        if value.startswith(prefix):
            return provider
    return None


def key_shape_mismatch(name: str, value: str) -> str | None:
    """The other provider a key looks like, when it does not look like its own.

    Parameters
    ----------
    name : str
        The variable, e.g. ``OPENAI_API_KEY``.
    value : str
        Its value.

    Returns
    -------
    str | None
        The provider the value looks like, or ``None`` when it matches its own
        provider, when ``name`` is not a known provider key, or when the format
        is unrecognised (a new format is left alone rather than guessed at).
        ``("OPENAI_API_KEY", "sk-or-v1-…")`` -> ``"openrouter"``.
    """
    expected = KEY_PROVIDERS.get(name)
    looks_like = key_provider(value)
    if expected is None or looks_like is None or looks_like == expected:
        return None
    return looks_like


# --- Model SDKs -----------------------------------------------------------------


def find_venv(start: str) -> str | None:
    """The eval repo's environment: the nearest ``.venv`` at or above ``start``.

    Parameters
    ----------
    start : str
        Directory to start from (the eval repo, where the leads run).

    Returns
    -------
    str | None
        Path of the first ``.venv`` holding a ``pyvenv.cfg``, or ``None``.
    """
    d = os.path.abspath(start)
    while True:
        candidate = os.path.join(d, ".venv")
        if os.path.isfile(os.path.join(candidate, "pyvenv.cfg")):
            return candidate
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def normalise_name(name: str) -> str:
    """A distribution name in comparable form (``Google-GenAI`` -> ``google_genai``)."""
    return re.sub(r"[-_.]+", "_", name).lower()


def installed_packages(venv: str) -> dict[str, str]:
    """The distributions installed in a virtual environment, read from disk.

    Reading ``*.dist-info`` directly keeps this script off the eval repo's
    interpreter, and so away from ``uv run``, which would sync the environment.

    Parameters
    ----------
    venv : str
        The ``.venv`` directory.

    Returns
    -------
    dict[str, str]
        Normalised name → version (``{"openai": "3.35.1"}``).
    """
    found: dict[str, str] = {}
    for path in glob.glob(os.path.join(venv, "lib", "python*", "site-packages", "*.dist-info")):
        # `<name>-<version>.dist-info`; names never contain `-` here (it is escaped to `_`).
        stem = os.path.basename(path)[: -len(".dist-info")]
        name, _, version = stem.partition("-")
        found[normalise_name(name)] = version
    return found


def check_sdks(keys: dict[str, Any], venv: str | None) -> dict[str, dict[str, Any]]:
    """Whether each present direct-route key's SDK is installed in the environment.

    Parameters
    ----------
    keys : dict
        `check`'s ``keys`` entry.
    venv : str | None
        The eval repo's ``.venv``; ``None`` when there is none to read.

    Returns
    -------
    dict
        Key name → ``{"package": name, "version": v}``, ``v`` being ``None``
        when the package is missing. Empty when there is no environment.
    """
    if venv is None:
        return {}
    installed = installed_packages(venv)
    out: dict[str, dict[str, Any]] = {}
    for name, package in KEY_SDKS.items():
        if keys.get(name, {}).get("status") == "present":
            out[name] = {"package": package, "version": installed.get(normalise_name(package))}
    return out


# --- OpenRouter key limit -------------------------------------------------------


def fetch_openrouter_key_info(key: str, timeout: float = 5.0) -> dict[str, Any] | None:
    """The OpenRouter key's own limit, from ``GET /api/v1/key``.

    Parameters
    ----------
    key : str
        The OpenRouter key (sent only to OpenRouter, never printed).
    timeout : float
        Seconds to wait.

    Returns
    -------
    dict | None
        The response's ``data`` (fields ``limit``, ``limit_remaining``,
        ``limit_reset``, each ``None`` when unlimited or never reset), or
        ``None`` when the lookup failed for any reason.
    """
    request = urllib.request.Request(
        OPENROUTER_KEY_URL,
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.load(response).get("data")
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def describe_openrouter_limit(info: dict[str, Any] | None) -> tuple[str, str | None]:
    """A line describing the key's limit, plus a warning when little is left.

    Parameters
    ----------
    info : dict | None
        `fetch_openrouter_key_info`'s result.

    Returns
    -------
    tuple[str, str | None]
        ``("$0.09 of $25.00 left", "the OpenRouter key has $0.09 …")``; the
        warning is ``None`` when the limit is unknown, absent or comfortable.
    """
    if info is None:
        return "limit unknown (OpenRouter did not answer)", None

    # Two caps can stop the key: its own limit, and the budget of the workspace
    # or guardrail it belongs to (`effective_budget`, the tightest that applies).
    # Whichever has less left is the one a run will hit first.
    caps: list[tuple[float, float, str | None, str]] = []
    if info.get("limit") is not None and info.get("limit_remaining") is not None:
        caps.append((info["limit_remaining"], info["limit"], info.get("limit_reset"), "key limit"))
    budget = info.get("effective_budget") or {}
    if budget.get("limit_usd") is not None and budget.get("remaining_usd") is not None:
        scope = budget.get("scope") or "account"
        caps.append((budget["remaining_usd"], budget["limit_usd"], budget.get("reset_interval"), f"{scope} budget"))
    if not caps:
        return "no spending limit on this key", None

    remaining, limit, reset, kind = min(caps, key=lambda cap: cap[0])
    line = f"${remaining:.2f} of ${limit:.2f} left ({kind}"
    line += f", resets {reset})" if reset else ")"
    warning = None
    if remaining < OPENROUTER_LOW_REMAINING:
        warning = f"the OpenRouter key has {line}; runs on it will stop when it runs out"
    return line, warning


# --- Entry point ----------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point.

    Parameters
    ----------
    argv : list[str] | None
        Arguments (defaults to ``sys.argv[1:]``).

    Returns
    -------
    int
        Always 0.
    """
    parser = argparse.ArgumentParser(description="Report which API keys are present, never their values.")
    parser.add_argument("--key", action="append", default=[], metavar="NAME", help="an extra variable to check (repeatable)")
    parser.add_argument("--env-file", default=None, help="the .env to consult (default: nearest at or above the cwd)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--offline", action="store_true", help="skip the OpenRouter key-limit lookup")
    args = parser.parse_args(argv)

    keys = list(dict.fromkeys(list(DEFAULT_KEYS) + args.key))
    env_file = os.path.abspath(args.env_file) if args.env_file else find_env_file(os.getcwd())
    report = check(keys, env_file)
    warnings: list[str] = []

    # Keys that look like another provider's.
    for name, entry in report["keys"].items():
        if entry["status"] != "present":
            continue
        for value in key_values(name, env_file):
            other = key_shape_mismatch(name, value)
            if other:
                warnings.append(
                    f"{name} looks like an {PROVIDER_NAMES[other]} key; models on that route will fail"
                )
                break

    # SDKs the direct routes need in the eval repo's own environment.
    venv = find_venv(os.getcwd())
    report["environment"] = venv
    report["sdks"] = check_sdks(report["keys"], venv)
    for name, sdk in report["sdks"].items():
        if sdk["version"] is None:
            warnings.append(
                f"the {sdk['package']} SDK is not installed in the eval repo's environment, "
                f"so the eval runner will add it to every run, for the target or a helper model ({name})"
            )

    # The OpenRouter key's own spending limit.
    limit_line: str | None = None
    if report["keys"].get("OPENROUTER_API_KEY", {}).get("status") == "present":
        if args.offline:
            limit_line = "limit not checked (--offline)"
            report["openrouter_limit"] = None
        else:
            info = fetch_openrouter_key_info(key_values("OPENROUTER_API_KEY", env_file)[0])
            limit_line, warning = describe_openrouter_limit(info)
            report["openrouter_limit"] = (
                {k: info.get(k) for k in ("limit", "limit_remaining", "limit_reset")} if info else None
            )
            if warning:
                warnings.append(warning)
    report["warnings"] = warnings

    if args.json:
        print(json.dumps(report, indent=2))
        return 0

    # Human-readable: one line per key, its SDK or limit indented beneath it.
    print(f".env: {env_file or 'none found'}")
    print(f"environment: {venv or 'no .venv found (SDKs not checked)'}")
    width = max(len(k) for k in keys) + 2
    for name, entry in report["keys"].items():
        where = f" ({', '.join(entry['sources'])})" if entry["sources"] else ""
        print(f"{name.ljust(width)}{entry['status']}{where}")
        sdk = report["sdks"].get(name)
        if sdk:
            print(f"  SDK: {sdk['package']} {sdk['version'] or 'not installed'}")
        if name == "OPENROUTER_API_KEY" and limit_line:
            print(f"  limit: {limit_line}")
    for warning in warnings:
        print(f"warning: {warning}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
