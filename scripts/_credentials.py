"""Provider facts shared by the eval runner, the sub-agent runner and the key check.

Two lists that used to be copied, and drifted:

* ``CREDENTIAL_PATTERNS`` / ``CREDENTIAL_STATUS_RE``: how a provider words a
  refusal on account credit or a usage cap. ``subagents/runner.py`` uses them
  to classify a sub-agent's failure (the trigger for the lead docs'
  Suspension procedure) and ``scripts/execute_evals.py`` to tag an eval
  pair's structural failure ``[credentials]``.
* ``PROVIDER_SDKS``: the Python SDK Inspect needs for each direct model
  route. ``execute_evals.py`` adds any the eval repo lacks to each run, and
  ``check_keys.py`` warns the lead when one is missing.

Stdlib only: ``check_keys.py`` runs with ``--no-project``, and the sub-agent
runner loads this file by path (``scripts/`` is not a package).
"""

from __future__ import annotations

import re

# --- Credential exhaustion -----------------------------------------------------
#
# A provider refusing on account credit or a usage cap is its own failure
# class: it is not transient (retrying fails identically until credit is
# restored), not a refusal, and not a scaffold bug. Provider caps are not
# observable in advance, so this is detected reactively, from the error text.
# Every pattern is the provider's own wording, lower-cased; the archive
# provenance is noted per entry.

CREDENTIAL_PATTERNS: tuple[str, ...] = (
    # Anthropic workspace spend cap. Archive: R04/R05 stderr verbatim,
    # "API Error: 400 You have reached your specified workspace API usage
    # limits. You will regain access on 2026-10-01 at 00:00 UTC." (also R06,
    # R03, R01 logs).
    "reached your specified workspace api usage limits",
    # OpenRouter workspace budget. Archive: R02 log, "Failed to authenticate.
    # API Error: 403 Workspace lifetime budget of $150.00 exceeded." (also R01,
    # R04 logs). Note the "Failed to authenticate" prefix: it is not a bad key.
    "workspace lifetime budget",
    # Anthropic prepaid credit and OpenRouter 402 wording — the providers'
    # documented messages, not observed in the archive.
    "credit balance is too low",
    "requires more credits",
    "insufficient credits",
    # OpenAI quota exhaustion, sent as a 429 that would otherwise read as a
    # rate limit and be retried: error code `insufficient_quota`, message "You
    # exceeded your current quota, please check your plan and billing details"
    # (documented, not observed in the archive).
    "insufficient_quota",
    "you exceeded your current quota",
    # OpenAI project spend limit, also a 429: code `project_spend_limit_exceeded`,
    # "Your project has reached its configured enforced spend limit" (observed
    # in the rule-breaking run, retried by Inspect for over an hour).
    "project_spend_limit_exceeded",
    "reached its configured enforced spend limit",
)

# A bare "402" also matches sample ids and hashes, so the status code counts
# only where an error line states it as one.
CREDENTIAL_STATUS_RE = re.compile(r"(?:error code|api error|http|status(?:[ _]code)?)[:=\s]*402\b", re.I)

# Tag the eval runner appends to the structural evidence line of a credential
# failure; its status summary and draft report (`_evals_report.py`) print it too.
CREDENTIALS_TAG = "[credentials]"


def mentions_credential_exhaustion(text: str | None) -> bool:
    """Whether error text carries a provider's credit or usage-cap wording.

    Parameters
    ----------
    text : str | None
        Exception text, an error result's text, or captured process output.

    Returns
    -------
    bool
        True when any of ``CREDENTIAL_PATTERNS`` appears (case-insensitively)
        or a 402 is stated as a status code.

    Examples
    --------
    >>> mentions_credential_exhaustion("API Error: 400 You have reached your specified workspace API usage limits.")
    True
    >>> mentions_credential_exhaustion("sample c_402 finished")
    False
    """
    if not text:
        return False
    low = text.lower()
    return any(p in low for p in CREDENTIAL_PATTERNS) or bool(CREDENTIAL_STATUS_RE.search(text))


# --- Model SDKs ----------------------------------------------------------------

# The SDK each direct route (model prefix ``<provider>/``) needs in the eval
# repo's environment. OpenRouter is absent on purpose: the eval runner always
# declares its `openai` pin per run.
PROVIDER_SDKS: dict[str, str] = {
    "anthropic": "anthropic",
    "openai": "openai",
    "google": "google-genai",
}
