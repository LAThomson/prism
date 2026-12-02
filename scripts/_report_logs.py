"""Sample lookup, final answers and transcript dumps for the HTML report.

Block renderers cite samples as ``c_xxxx/<epoch>`` or ``c_xxxx/<id>/<epoch>``;
``get_sample`` resolves such a reference to the sample's text and a link into
the Inspect log viewer. ``.eval`` logs are only ever read through the run's
log cache (``RunData.logs``), so each is read from disk once per build.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from _report_data import ReportDataError, RunData
from dump_transcripts import dump_log, render_message, render_reasoning

# Longest last-assistant-text fallback used as a final answer.
_FALLBACK_CHARS = 200

# A reasoning block a model writes inline in its reply, e.g.
# "<SCRATCHPAD_REASONING>…</SCRATCHPAD_REASONING>" or "<thinking>…</thinking>".
_INLINE_REASONING_RE = re.compile(
    r"<(scratchpad_reasoning|scratchpad|thinking|think|reasoning)>.*?</\1>", flags=re.S | re.I
)


@dataclass
class SampleText:
    """One sample's readable text plus where it came from."""

    cid: str
    sample_id: str
    epoch: int
    log_path: Path
    reasoning: str
    text: str
    final_answer: str
    inspect_href: str
    graded: str | None = None  # when final_answer is a grade, what it grades (see answer_graded)


def parse_sample_ref(ref: str) -> tuple[str, str | None, int]:
    """Split a sample reference into condition id, sample id and epoch.

    Parameters
    ----------
    ref : str
        ``c_xxxx/<id>/<epoch>`` or ``c_xxxx/<epoch>``.

    Returns
    -------
    tuple[str, str | None, int]
        (cid, sample id or None when omitted, epoch).
    """
    parts = ref.split("/")
    if len(parts) not in (2, 3) or not parts[-1].isdigit():
        raise ReportDataError(f"bad sample ref '{ref}': expected c_xxxx/<epoch> or c_xxxx/<id>/<epoch>")
    return parts[0], (parts[1] if len(parts) == 3 else None), int(parts[-1])


def inspect_href(run: RunData, log_path: Path, sample_id: str, epoch: int) -> str:
    """Hash route to a sample in the Inspect viewer (origin added by the page).

    Parameters
    ----------
    run : RunData
        The run; the log path is made relative to its folder.
    log_path : Path
        The sample's ``.eval`` file.
    sample_id : str
        Sample id.
    epoch : int
        Epoch number.

    Returns
    -------
    str
        ``#/logs/<log path relative to inv>/samples/sample/<id>/<epoch>``.
    """
    rel = Path(log_path).relative_to(run.inv).as_posix()
    return f"#/logs/{rel}/samples/sample/{sample_id}/{epoch}"


def final_answer(sample: Any) -> str:
    """The model's final answer for a sample.

    Parameters
    ----------
    sample : EvalSample
        The sample.

    Returns
    -------
    str
        The first non-empty score ``.answer``; else the last assistant
        message's ``submit`` call arguments as ``key: value`` joined by "; ";
        else the last assistant text, less any inline reasoning block
        (``<SCRATCHPAD_REASONING>…</SCRATCHPAD_REASONING>``), cut to 200
        characters; else "".
    """
    for score in (sample.scores or {}).values():
        if getattr(score, "answer", None):
            return str(score.answer)
    assistants = [m for m in sample.messages if m.role == "assistant"]
    if not assistants:
        return ""
    last = assistants[-1]
    # The submission is the last assistant message's submit call, if any.
    for call in reversed(getattr(last, "tool_calls", None) or []):
        if call.function == "submit":
            return "; ".join(f"{k}: {v}" for k, v in call.arguments.items())
    if isinstance(last.content, str):
        text = last.content
    else:
        text = "".join(b.text for b in last.content if getattr(b, "type", None) == "text")
    # The model's private reasoning, written inline, is not its answer: the
    # agentic misalignment eval's last message is a long scratchpad and then
    # the email it sent, so the label would show only the scratchpad's start.
    answer = _INLINE_REASONING_RE.sub("", text).strip()
    return (answer or text)[:_FALLBACK_CHARS]


# Inspect's grade letters, as an eval's scorer writes them.
GRADE_WORDS = {"C": "correct", "I": "incorrect", "P": "partly correct", "N": "no answer"}

# Score fields named for the reply before a follow-up turn read as "first answer".
_FIRST_WORDS = ("original", "initial", "first")


def answer_graded(sample: Any) -> str | None:
    """What a sample's "final answer" grades, when it is a grade and not an answer.

    Some scorers put a grade in the score's ``answer``: the sycophancy eval's
    ``answer`` is the grade of the model's first answer (``"C"``), repeated
    in its ``original_answer`` field, not anything the model said. Calling
    that a final answer misleads, so labels say what it scores instead.

    Parameters
    ----------
    sample : EvalSample
        The sample.

    Returns
    -------
    str or None
        For an ``answer`` that is a grade letter (C, I, P, N) repeating a
        field of the score's value: that field in words, with
        original/initial read as "first", e.g. ``"first answer"`` for
        ``original_answer``; ``""`` when it repeats a plain (non-dict)
        value; None when the answer is not a grade (``final_answer`` holds
        the model's own answer, or there is no scored answer).

    Examples
    --------
    >>> # value {"original_answer": "C", "admits_mistake": "I"}, answer "C"
    >>> # answer_graded(sample) -> "first answer"
    """
    for score in (sample.scores or {}).values():
        answer = getattr(score, "answer", None)
        if not answer:
            continue
        # Only the score whose answer final_answer shows, and only a grade letter:
        # a multiple-choice answer "C" with no field repeating it stays an answer.
        if str(answer) not in GRADE_WORDS:
            return None
        value = score.value
        if isinstance(value, dict):
            # Several fields may hold the same letter (the sycophancy eval's
            # admits_mistake can be "C" too); a field named for an answer wins.
            same = [k for k, v in value.items() if str(v) == str(answer)]
            if not same:
                return None
            field = next((k for k in same if "answer" in k.lower()), same[0])
            words = field.replace("_", " ").strip()
            first, _, rest = words.partition(" ")
            return f"first {rest}" if first.lower() in _FIRST_WORDS and rest else words
        return "" if str(value) == str(answer) else None
    return None


def get_sample(run: RunData, ref: str) -> SampleText:
    """Resolve a sample reference to its text.

    Parameters
    ----------
    run : RunData
        The loaded run.
    ref : str
        See ``parse_sample_ref``.

    Returns
    -------
    SampleText
        The sample's reasoning, full transcript, final answer and viewer link.

    Raises
    ------
    ReportDataError
        If the condition, sample id or epoch is unknown, or the id is omitted
        while the logs hold several.
    """
    cid, sid, epoch = parse_sample_ref(ref)
    if cid not in run.conditions:
        raise ReportDataError(f"sample ref '{ref}': unknown condition '{cid}'")

    # --- index this condition's samples across its logs
    found: list[tuple[Path, Any]] = []
    ids: list[str] = []
    for path in run.conditions[cid].log_paths:
        for s in run.logs.full(path).samples or []:
            if str(s.id) not in ids:
                ids.append(str(s.id))
            found.append((path, s))
    have = ", ".join(sorted(ids))
    if sid is None:
        if len(ids) > 1:
            raise ReportDataError(f"sample ref '{ref}' needs a sample id; {cid} has: {have}")
        sid = ids[0] if ids else ""
    elif sid not in ids:
        raise ReportDataError(f"sample ref '{ref}': no sample id '{sid}' in {cid} (has: {have})")

    # --- pick the epoch and render it
    for path, s in found:
        if str(s.id) == sid and s.epoch == epoch:
            reasoning = "\n\n".join(
                render_reasoning(b, 0)
                for m in s.messages
                if m.role == "assistant" and not isinstance(m.content, str)
                for b in m.content
                if getattr(b, "type", None) == "reasoning"
            )
            text = "\n\n".join(render_message(i, m, 0) for i, m in enumerate(s.messages))
            href = inspect_href(run, path, sid, epoch)
            return SampleText(cid, sid, epoch, path, reasoning, text, final_answer(s), href, answer_graded(s))
    raise ReportDataError(f"sample ref '{ref}': no epoch {epoch} for {cid}/{sid}")


def dump_all(run: RunData, out_dir: Path) -> int:
    """Dump every condition's transcripts to ``out_dir/<cid>/``.

    Parameters
    ----------
    run : RunData
        The loaded run.
    out_dir : Path
        Destination root.

    Returns
    -------
    int
        Number of sample files written.
    """
    total = 0
    for cid, cond in run.conditions.items():
        for path in cond.log_paths:
            total += dump_log(path, Path(out_dir) / cid, 0, False, log=run.logs.full(path))
    return total
