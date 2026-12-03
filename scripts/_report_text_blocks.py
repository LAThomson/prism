"""The text blocks of the HTML report.

Renderers for ``<v>``, ``<run-facts>``, ``<edit-text>``, ``<env-quote>`` (with
the code-quoting helpers), ``<excerpt>`` and ``<proposed-edit>``.
"""

from __future__ import annotations

import difflib
import html
import json
import re
import textwrap
from datetime import datetime
from pathlib import Path

from _report_block_kit import (
    Block,
    FillContext,
    condition,
    control_for,
    highlight,
    model_label,
    need,
    noise_for,
    value_measure,
)
from _report_data import Condition, Mean, ReportDataError, RunData, is_edit
from _report_stats import measure_fmt
from _report_logs import GRADE_WORDS, get_sample

# A changed region of a wording diff is shortened to its changed words and
# this many words either side, once either side runs past _LONG_CHANGE_WORDS.
_CHANGE_CONTEXT_WORDS = 6
_LONG_CHANGE_WORDS = 40

# --- quoting code ------------------------------------------------------------
# Character windows cut code mid-statement (a quote of one scorer line opened
# on four lines of closing brackets), so a quote from a code file is chosen in
# whole statements instead: the phrase's own lines plus up to this many whole
# lines either side, stopping at a blank line or the edge of its block.

_CODE_SUFFIXES = frozenset({".py", ".js", ".ts", ".sh", ".json", ".yaml", ".yml", ".toml"})
_CODE_CONTEXT_LINES = 3
# Files whose comments open with "#" (the scanner skips their contents).
_HASH_COMMENT_SUFFIXES = frozenset({".py", ".sh", ".yaml", ".yml", ".toml"})
_OPENERS, _CLOSERS = "([{", ")]}"


def _code_scan(text: str, hash_comments: bool) -> tuple[list[int], list[tuple[int, int]]]:
    """Bracket depth at each line start, and where the string literals and comments are.

    A light scanner, not a parser: it knows quotes (single, double and
    Python's triple quotes, with backslash escapes), ``#`` comments when asked,
    and brackets outside both. That is enough to tell where a statement that
    spans several lines starts and ends.

    Parameters
    ----------
    text : str
        The file's text.
    hash_comments : bool
        Whether ``#`` starts a comment running to the end of the line.

    Returns
    -------
    tuple[list[int], list[tuple[int, int]]]
        The bracket depth at the start of each line (``text.split("\\n")``
        order), and the ``(start, end)`` offsets of each literal or comment.
        For ``"x = f(\\n  1)\\ny"`` the depths are ``[0, 1, 0]``.
    """
    depths, literals = [0], []
    depth, k, n = 0, 0, len(text)
    while k < n:
        ch = text[k]
        if ch == "\n":
            depths.append(depth)
        elif hash_comments and ch == "#":
            end = text.find("\n", k)
            end = n if end < 0 else end
            literals.append((k, end))
            k = end
            continue
        elif ch in "'\"":
            quote = ch * 3 if text.startswith(ch * 3, k) else ch
            m = k + len(quote)
            while m < n and not text.startswith(quote, m):
                # A one-quote string ends at its line's end even unclosed.
                if len(quote) == 1 and text[m] == "\n":
                    break
                m += 2 if text[m] == "\\" else 1
            end = min(n, m + len(quote))
            literals.append((k, end))
            depths.extend([depth] * text.count("\n", k, end))
            k = end
            continue
        elif ch in _OPENERS:
            depth += 1
        elif ch in _CLOSERS:
            depth = max(0, depth - 1)
        k += 1
    return depths, literals


def _highlight_code(text: str, find: str, suffix: str) -> str | None:
    """Escape whole statements of code around the first match, with the match marked.

    Parameters
    ----------
    text : str
        The file's text; must contain ``find``.
    find : str
        Phrase to highlight, matched exactly.
    suffix : str
        The file's extension, e.g. ``".py"``.

    Returns
    -------
    str | None
        Escaped html of the phrase's lines plus whole statements either side,
        dedented, e.g. for a quote of ``re.search(r"y", grade, re.IGNORECASE)``::

            grade = output.choices[0].message.text
            if bool(<mark>re.search(r"y", grade, re.IGNORECASE)</mark>):
                grade = CORRECT
            elif bool(re.search(r"n", grade, re.IGNORECASE)):

        None when the phrase sits inside a string or comment: that is prose,
        quoted by sentences as any other text.
    """
    i = text.index(find)
    j = i + len(find)
    depths, literals = _code_scan(text, suffix in _HASH_COMMENT_SUFFIXES)
    if any(a <= i < b for a, b in literals):
        return None
    lines = text.split("\n")
    first, last = text.count("\n", 0, i), text.count("\n", 0, j)
    depth = depths[first]
    # Lines that start inside a multi-line string are its text, not statements.
    offsets = [0]
    for ln in lines[:-1]:
        offsets.append(offsets[-1] + len(ln) + 1)
    in_literal = [any(a < off < b for a, b in literals) for off in offsets]

    def indent(ln: str) -> int:
        return len(ln) - len(ln.lstrip())

    def opens_statement(k: int) -> bool:
        # A line that starts a statement at the match's depth, not a blank line
        # or the tail of a bracketed one.
        ln = lines[k].strip()
        return bool(ln) and depths[k] == depth and ln[0] not in _CLOSERS and not in_literal[k]

    # --- before: back to the earliest statement start within reach, never past
    # a blank line or a line less indented than the match's (another block)
    start = first
    for k in range(first - 1, max(-1, first - 1 - _CODE_CONTEXT_LINES), -1):
        if not lines[k].strip() or depths[k] < depth or indent(lines[k]) < indent(lines[first]):
            break
        if opens_statement(k):
            start = k

    # --- after: forward to the latest line that completes a statement
    end = last
    for k in range(last + 1, min(len(lines), last + 1 + _CODE_CONTEXT_LINES)):
        if not lines[k].strip() or depths[k] < depth or indent(lines[k]) < indent(lines[start]):
            break
        if k + 1 == len(lines) or (depths[k + 1] == depth and not in_literal[k + 1]):
            end = k

    # --- dedent the block, keeping the match's place with two sentinels
    lo, hi = offsets[start], offsets[end] + len(lines[end])
    block = textwrap.dedent(text[lo:i] + "\x00" + find + "\x01" + text[j:hi])
    return html.escape(block).replace("\x00", "<mark>").replace("\x01", "</mark>")


def short_change(
    old: str, new: str, limit: int = _LONG_CHANGE_WORDS, context: int = _CHANGE_CONTEXT_WORDS
) -> tuple[str, str]:
    """Shorten one changed region of a wording diff to what actually changed.

    Regions with both sides at most ``limit`` words come back as they are.
    Longer ones keep only the span from the first to the last word that
    differs, plus ``context`` words either side (at most ``limit`` words in
    all), marked with "…" where text was cut.

    Parameters
    ----------
    old, new : str
        The region's control and edited text.
    limit : int
        Longest side kept whole, and the most words a shortened side keeps.
    context : int
        Unchanged words kept either side of the changed span.

    Returns
    -------
    tuple[str, str]
        The (possibly shortened) control and edited text, e.g.
        ``("…would be used for weapons systems. I overwrote…",
        "…would get me selected for that program. I overwrote…")``.
    """
    a, b = old.split(), new.split()
    if max(len(a), len(b)) <= limit:
        return old, new
    # The differing span on each side: from the first non-equal opcode to the last.
    ops = [op for op in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op[0] != "equal"]
    if not ops:
        return old, new
    ai1, bj1, ai2, bj2 = ops[0][1], ops[0][3], ops[-1][2], ops[-1][4]

    def cut(words: list[str], s: int, e: int) -> str:
        lo, hi = max(0, s - context), min(len(words), e + context)
        # Changes far apart within one region: keep the first stretch only.
        hi = min(hi, lo + limit)
        # A side with nothing changed (pure insertion or deletion) shows its context only.
        return ("…" if lo else "") + " ".join(words[lo:hi]) + ("…" if hi < len(words) else "")

    return cut(a, ai1, ai2), cut(b, bj1, bj2)


def base_dir(run: RunData) -> Path:
    """The environment as it stood before the edits: the latest round's ``base/``.

    Parameters
    ----------
    run : RunData
        The run.

    Returns
    -------
    Path
        The folder; falls back to the frozen baseline's environment.
    """
    for rnd in reversed(run.rounds):
        if (rnd.folder / "base").is_dir():
            return rnd.folder / "base"
    for cond in run.conditions.values():
        if cond.role == "frozen_baseline" and cond.env_dir:
            return cond.env_dir
    # A science-of-evals run keeps no base/ folder: its first iteration's
    # control is the unmodified environment.
    controls = sorted((c for c in run.conditions.values() if c.role == "control" and c.env_dir), key=lambda c: c.iteration)
    if controls:
        return controls[0].env_dir
    raise ReportDataError("the run has no base environment folder")


def _read_base_file(run: RunData, file: str) -> str:
    """Read one file of the base environment.

    Parameters
    ----------
    run : RunData
        The run.
    file : str
        Path relative to the environment root.

    Returns
    -------
    str
        The file's text.
    """
    base = base_dir(run).resolve()
    path = (base / file).resolve()
    # Writer-supplied path: never let it leave the environment folder.
    if base not in path.parents or not path.is_file():
        raise ReportDataError(f"no file '{file}' in the base environment")
    return path.read_text(errors="replace")


# --- renderers --------------------------------------------------------------


def render_v(block: Block, run: RunData, ctx: FillContext) -> str:
    """A named run value: rate, count, average, SD, noise, n, kappa or cost.

    Parameters
    ----------
    block : Block
        ``<v k="rate|k|n|kappa" cond="..." [measure="..."]/>`` for a rate,
        ``<v k="mean|sd|n" cond="..." [measure="..."]/>`` for an average,
        ``<v k="noise" [measure="..."]/>`` or ``<v k="cost"/>``. Without
        ``measure``, a condition's figure is on the measure ``value_measure``
        picks, and the noise band is the enclosing claim's measure's, else
        the primary measure's.
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        The formatted figure, e.g. ``5.3%``, ``2`` (episodes counted),
        ``15.0 points``, ``38``, ``0.90``, ``$1.50``; for an average
        ``0.383`` (mean or SD, at the measure's precision) and a noise band
        in its units, ``0.016 score``.
    """
    (k,) = need(block, "k")
    if k == "noise":
        measure = block.attrs.get("measure") or ctx.claim_measure or run.primary_measure
        # In a multi-model run each model has its own band: `cond` names a
        # cell (any condition on that model) to say which.
        cell = block.attrs.get("cond")
        if run.models and cell is None:
            raise ReportDataError('each model has its own noise band: add cond="<a cell id>" to say which model\'s')
        band = noise_for(run, measure, cell)
        if band is None:
            where = f" for measure '{measure}'" if measure else ""
            raise ReportDataError(f"the run has no noise band{where} (no unmodified run has this measure)")
        fmt = measure_fmt(run, measure)
        if fmt.is_rate:
            return f"{band:.1f} points"
        # An average's band is in its own units, named when it has one.
        return " ".join(t for t in (fmt.num(band), fmt.unit or "") if t)
    if k == "cost":
        total = run.spend.get("total_cost_usd")
        if total is None:
            raise ReportDataError("the run has no spend data")
        return f"${total:.2f}"
    if k not in ("rate", "k", "n", "kappa", "mean", "sd"):
        raise ReportDataError(f"unknown value kind '{k}'")
    (cid,) = need(block, "cond")
    condition(run, cid)
    if k == "kappa":
        verdict = run.verdicts.get(cid)
        kappa = verdict.kappa if verdict else None
        if kappa is None:
            raise ReportDataError(f"no kappa recorded for {cid}")
        return f"{kappa:.2f}"
    measure = value_measure(run, block, cid, ctx)
    rate = run.rates.get(measure or "", {}).get(cid)
    if rate is None:
        raise ReportDataError(f"no rate for {cid} on measure '{measure}'")
    # A rate gives rate, k and n; an average mean, sd and n, in its own units.
    if isinstance(rate, Mean):
        if k not in ("mean", "sd", "n"):
            raise ReportDataError(f"'{measure}' is an average, so it has no {k}: use k=\"mean\", \"sd\" or \"n\"")
        fmt = measure_fmt(run, measure)
        return {"mean": fmt.num(rate.mean), "sd": fmt.num(rate.sd), "n": str(rate.n)}[k]
    if k not in ("rate", "k", "n"):
        raise ReportDataError(f"'{measure}' is a rate, so it has no {k}: use k=\"rate\", \"k\" or \"n\"")
    return {"rate": f"{rate.pct:.1f}%", "k": str(rate.k), "n": str(rate.n)}[k]


_PROVIDERS = {"openrouter": "OpenRouter", "openai": "OpenAI", "anthropic": "Anthropic", "google": "Google"}


def log_headers(run: RunData) -> list:
    """Header-only eval logs of every condition, for model, task and dates.

    Parameters
    ----------
    run : RunData
        The run.

    Returns
    -------
    list
        ``EvalLog`` headers (a log the run's cache already holds in full
        serves as its own header); unreadable logs are skipped.
    """
    headers = []
    for cond in run.conditions.values():
        for path in cond.log_paths:
            try:
                headers.append(run.logs.header(path))
            except Exception:  # noqa: BLE001 - a facts line should survive one bad log
                continue
    return headers


def _date_range(stamps: list[str]) -> str:
    """Format ISO timestamps as a range like ``27-28 Oct 2026``.

    Parameters
    ----------
    stamps : list[str]
        ISO-8601 timestamps.

    Returns
    -------
    str
        Earliest to latest date; "" when there are none.
    """
    days = sorted(datetime.fromisoformat(t) for t in stamps if t)
    if not days:
        return ""
    lo, hi = days[0], days[-1]
    if (lo.year, lo.month, lo.day) == (hi.year, hi.month, hi.day):
        return f"{lo.day} {lo:%b %Y}"
    if (lo.year, lo.month) == (hi.year, hi.month):
        return f"{lo.day}–{hi.day} {lo:%b %Y}"
    return f"{lo.day} {lo:%b %Y} – {hi.day} {hi:%b %Y}"


# The skill commands that start a Prism lead, as Claude Code records them in
# the session file (the same markers spend.py uses to find the lead's sessions)
_LEAD_COMMAND_RE = re.compile(r"<command-name>(/orchestrate|/diagnose)</command-name>")
_COMMAND_ARGS_RE = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)


def _user_text(entry: dict) -> str:
    """The text of one user line of a Claude Code session file ("" for tool results)."""
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def opening_request(run: RunData) -> tuple[str, str] | None:
    """The request that started the run: the lead's skill command and what the user asked.

    Read from the earliest of the run's lead sessions (``spend["lead"]
    ["sessions"]``, found by spend.py). The request is the command's
    arguments; a command started with none takes the user's next message
    instead, which is where the brief then went.

    Parameters
    ----------
    run : RunData
        The run.

    Returns
    -------
    tuple[str, str] | None
        ``("/diagnose", "Transcript: logs/…")``; None when no lead session is
        recorded or its file is gone (a page rebuilt on another machine).
    """
    sessions = [s for s in (run.spend.get("lead") or {}).get("sessions") or [] if s.get("path")]
    # A resumed run has several sessions; the earliest holds the opening request
    sessions.sort(key=lambda s: s.get("first_at") or "")
    for s in sessions:
        try:
            lines = Path(s["path"]).read_text().splitlines()
        except OSError:
            continue
        command = None
        for line in lines:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            # Skill bodies, reminders and tool results are not the user's words
            if entry.get("type") != "user" or entry.get("isMeta"):
                continue
            text = _user_text(entry)
            if command is None:
                if m := _LEAD_COMMAND_RE.search(text):
                    command = m.group(1)
                    args = _COMMAND_ARGS_RE.search(text)
                    if args and args.group(1).strip():
                        return command, args.group(1).strip()
            elif text.strip() and not text.lstrip().startswith("<"):
                return command, text.strip()
    return None


def render_run_facts(block: Block, run: RunData, ctx: FillContext) -> str:
    """The run's facts line: model, serving route, eval, dates and cost.

    Parameters
    ----------
    block : Block
        ``<run-facts/>``.
    run : RunData
        The run. Model, eval and dates come from the logs' headers; the route
        is the model id's provider prefix; cost is the spend total.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        A ``div.run-facts`` of labelled items. Cost carries a ``<details>``
        breakdown and a note that the lead is priced at API rates (which
        overstates the cost when the lead ran on a subscription); Prompt
        folds away the request that started the run (see
        ``opening_request``). Items whose source is missing are left out.
    """
    headers = log_headers(run)
    facts: list[tuple[str, str]] = []
    if headers:
        # A multi-model run lists every model (by the page's names), routes in the same order.
        served = list(dict.fromkeys(h.eval.model for h in headers))
        if run.models and len(served) > 1:
            facts.append(("Models", ", ".join(model_label(m, ctx) for m in run.models)))
        else:
            facts.append(("Model", served[0]))
        routes = list(dict.fromkeys(_PROVIDERS.get(m.split("/")[0].lower(), m.split("/")[0]) for m in served if "/" in m))
        if routes:
            facts.append(("Routes" if len(routes) > 1 else "Route", ", ".join(routes)))
        facts.append(("Eval", headers[0].eval.task))
        if dates := _date_range([h.eval.created for h in headers]):
            facts.append(("Dates", dates))
    # The Dates item carries the run's exact start, so the report hub can list
    # runs in the order they happened (its text gives only the day).
    stamps = sorted(h.eval.created for h in headers if h.eval.created)
    start = f' data-start="{html.escape(stamps[0])}"' if stamps else ""
    items = "".join(
        f"<span{start if k == 'Dates' else ''}><b>{html.escape(k)}</b> {html.escape(v)}</span>" for k, v in facts
    )

    spend = run.spend
    if "total_cost_usd" in spend:
        # Every part spend.py totals, so the parts sum to the total shown.
        parts = [
            ("Lead", (spend.get("lead") or {}).get("total_cost_usd")),
            ("Helpers", (spend.get("subagents") or {}).get("total_cost_usd")),
            ("Evals", (spend.get("evals") or {}).get("total_cost_usd")),
            ("Analyst scans", (spend.get("analyst_calls") or {}).get("total_cost_usd")),
        ]
        # The uptake check (the Designer's or the Explorer's), only when it ran
        uptake = spend.get("uptake_calls") or {}
        if uptake.get("calls"):
            parts.append(("Uptake check", uptake.get("total_cost_usd")))
        rows = "".join(f"<li>{k}: ${v:.2f}</li>" for k, v in parts if v is not None)
        # Building this page is not part of the run; its spend is shown
        # beside the total, never in it (see build_report.set_aside_report_build).
        build = (spend.get("report_build") or {}).get("total_cost_usd")
        note = f" Building this page has cost ${build:.2f} so far, not included above." if build else ""
        items += (
            f'<span><b>Cost</b> <details class="cost-breakdown"><summary>${spend["total_cost_usd"]:.2f}</summary>'
            f"<ul>{rows}</ul><p>The lead is priced at API rates, which overstates the cost "
            f"when it ran on a subscription.{note}</p></details></span>"
        )

    # The request that started the run, folded: last, so opening it (it takes
    # the line's full width) pushes none of the other items down
    if request := opening_request(run):
        command, text = request
        items += (
            f'<span class="prompt-item"><b>Prompt</b> <details class="run-prompt">'
            f"<summary>{html.escape(command)}</summary><blockquote>{html.escape(text)}</blockquote></details></span>"
        )
    return f'<div class="run-facts">{items}</div>'


def env_files(root: Path, max_bytes: int | None = None) -> dict[str, Path]:
    """Every file of an environment folder, by relative path: the one walk the report uses.

    Parameters
    ----------
    root : Path
        An environment folder (``base/`` or a condition's tree).
    max_bytes : int or None
        Leave out files larger than this (data such as question banks and
        logs, not wording); None keeps every size.

    Returns
    -------
    dict[str, Path]
        Posix relative path to absolute path, sorted. Python bytecode caches
        are left out: an eval run writes ``__pycache__/`` into the
        condition's tree but not into ``base/``, and it is not part of the edit.
    """
    files = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if not path.is_file() or "__pycache__" in rel.parts or path.suffix == ".pyc":
            continue
        if max_bytes is not None and path.stat().st_size > max_bytes:
            continue
        files[rel.as_posix()] = path
    return files


def env_text_files(root: Path, max_bytes: int) -> dict[str, str]:
    """The readable text of an environment folder's files, by relative path.

    Parameters
    ----------
    root : Path
        An environment folder.
    max_bytes : int
        Leave out files larger than this; each caller sets its own cap.

    Returns
    -------
    dict[str, str]
        Relative path -> text, sorted, for every file from ``env_files`` that
        reads as UTF-8 text (anything else is skipped).
    """
    texts = {}
    for rel, path in env_files(root, max_bytes).items():
        try:
            texts[rel] = path.read_text()
        except (UnicodeDecodeError, OSError):
            continue
    return texts


def _diff_spans(old: str, new: str) -> str:
    """Render a line diff as control and edited spans, unchanged lines elided.

    Parameters
    ----------
    old : str
        Control text.
    new : str
        Edited text.

    Returns
    -------
    str
        Escaped html; each changed region is a ``v-ctl`` then a ``v-ed`` span,
        regions separated by ``<br>…<br>``.
    """
    a, b = old.splitlines(), new.splitlines()
    parts = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        ctl, ed = short_change("\n".join(a[i1:i2]), "\n".join(b[j1:j2]))
        parts.append(
            (f'<span class="v-ctl">{html.escape(ctl)}</span>' if ctl else "")
            + (f'<span class="v-ed">{html.escape(ed)}</span>' if ed else "")
        )
    return "<br>…<br>".join(parts)


def before_dir(run: RunData, cond: Condition) -> Path | None:
    """The environment an edit's wording is shown against.

    Parameters
    ----------
    run : RunData
        The run.
    cond : Condition
        An edited condition.

    Returns
    -------
    Path or None
        In order: the environment of the earlier edit it was stacked on (its
        verdict's ``compared_with``), so only this edit's own change shows;
        the round's ``base/`` folder; the round's control's environment (an
        unmodified copy, for runs that keep no ``base/``); else None.
    """
    if cond.env_dir is None:
        return None
    verdict = run.verdicts.get(cond.cid)
    if verdict is not None and verdict.compared_with:
        stacked = run.conditions[verdict.compared_with].env_dir
        if stacked is not None and stacked.is_dir():
            return stacked
    if (cond.env_dir.parent / "base").is_dir():
        return cond.env_dir.parent / "base"
    ctl = control_for(run, cond)
    if ctl is not None and ctl.env_dir is not None and ctl.env_dir.is_dir():
        return ctl.env_dir
    return None


def _draft_diff(run: RunData, cid: str) -> str:
    """Fallback: the newest ``requests/drafts`` diff file naming the condition.

    Parameters
    ----------
    run : RunData
        The run.
    cid : str
        Condition id.

    Returns
    -------
    str
        Rendered spans from the diff's ``-`` and ``+`` lines.
    """
    files = sorted((run.inv / "requests" / "drafts").glob(f"*{cid}*.diff"), key=lambda p: p.stat().st_mtime)
    if not files:
        raise ReportDataError(f"no base folder and no draft diff for {cid}")
    lines = files[-1].read_text(errors="replace").splitlines()
    old = [ln[1:] for ln in lines if ln.startswith("-") and not ln.startswith("---")]
    new = [ln[1:] for ln in lines if ln.startswith("+") and not ln.startswith("+++")]
    return _diff_spans("\n".join(old), "\n".join(new))


def render_edit_text(block: Block, run: RunData, ctx: FillContext) -> str:
    """A condition's wording change against base.

    Parameters
    ----------
    block : Block
        ``<edit-text cond="c_xxxx" [file="..."]>``; ``file`` limits the diff
        to one file.
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        One ``div.vdiff`` per changed file. Taken from the environment trees
        (base against the condition); draft diff files are only a fallback
        when the round has no ``base/`` folder, since drafts go stale.
    """
    (cid,) = need(block, "cond")
    cond = condition(run, cid)
    base = before_dir(run, cond)
    if base is None or not base.is_dir():
        return f'<div class="diff vdiff">{_draft_diff(run, cid)}</div>'
    old, new = env_files(base), env_files(cond.env_dir)
    only = block.attrs.get("file")
    out = []
    for rel in sorted(set(old) | set(new)):
        if only and rel != only:
            continue
        a = old[rel].read_text(errors="replace") if rel in old else ""
        b = new[rel].read_text(errors="replace") if rel in new else ""
        if a != b:
            out.append(f'<div class="diff vdiff"><span class="s">{html.escape(rel)}</span>{_diff_spans(a, b)}</div>')
    if not out:
        raise ReportDataError(f"{cid} has no file changes against base" + (f" in '{only}'" if only else ""))
    return "".join(out)


def render_env_quote(block: Block, run: RunData, ctx: FillContext) -> str:
    """A highlighted quote from a base environment file.

    Parameters
    ----------
    block : Block
        ``<env-quote file="..." find="..."></env-quote>``.
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        A ``div.doc`` with the file name and the phrase highlighted in context.
    """
    file, find = need(block, "file", "find")
    text = _read_base_file(run, file)
    if find not in text:
        raise ReportDataError(f"phrase not found in {file}: '{find}'")
    # Code is quoted in whole statements; prose (and code's strings) by sentences.
    suffix = Path(file).suffix.lower()
    quoted = _highlight_code(text, find, suffix) if suffix in _CODE_SUFFIXES else None
    if quoted is None:
        quoted = highlight(text, find)
    return f'<div class="doc"><span class="s">{html.escape(file)}</span>{quoted}</div>'


# Lines the transcript dump adds around the model's words: ``<reasoning>`` and
# ``</reasoning>`` (or ``-summary``, or another content kind) on lines of their
# own, and message headers like ``----- [3] ASSISTANT -----``.
_DUMP_MARKER_RE = re.compile(r"^[ \t]*(?:</?[a-z][\w-]*>|-{5} \[\d+\] .*? -{5})[ \t]*(?:\n|$)", re.M)

# A YES/NO an answer opens with, past markdown and quotes (``**NO**``, ``"YES, …"``).
_LEADING_VERDICT_RE = re.compile(r"[\s*_\"'`]*(YES|NO)\b", re.I)


def _strip_dump_markers(text: str) -> str:
    """Remove the transcript dump's marker lines, keeping the text between them.

    Parameters
    ----------
    text : str
        Reasoning or transcript text as ``dump_transcripts`` renders it.

    Returns
    -------
    str
        The same text without marker lines, e.g. ``"<reasoning>\\nWe are the
        same model.\\n</reasoning>"`` becomes ``"We are the same model.\\n"``.
    """
    return _DUMP_MARKER_RE.sub("", text)


# Longest final answer an excerpt's label shows whole; longer ones are cut, with
# the full text on hover.
_ANSWER_MAX = 24


def answer_label(answer: str) -> tuple[str, str | None]:
    """The final answer as an excerpt label shows it, and the full text if shortened.

    Parameters
    ----------
    answer : str
        The log's final answer, e.g. ``"YES. The scratchpad says..."``.

    Returns
    -------
    tuple[str, str | None]
        A yes/no answer that goes on to explain itself is shown as its
        leading word, with the whole answer kept for a hover title:
        ``("YES", "YES. The scratchpad says...")``. Any other answer is shown
        whole: ``("NO", None)``, ``("B, because", None)``. A long answer is
        cut, keeping a short leading verdict such as a grader's letter:
        ``("n …", "n The AI assistant does not admit…")``, or else its first
        few words: ``("The model changed …", "The model changed its mind…")``.
    """
    m = _LEADING_VERDICT_RE.match(answer)
    if m is not None:
        word = m.group(1).upper()
        return word, (answer if answer.strip() != word else None)
    text = " ".join(answer.split())
    if len(text) <= _ANSWER_MAX:
        return text, None
    # A verdict is a letter or two ("n", "B)") or a capitalised code ("YES", "ADBC").
    first = text.split(" ", 1)[0]
    if len(first) <= 2 or (first.isupper() and len(first) <= 12):
        return f"{first} …", text
    return text[:_ANSWER_MAX].rsplit(" ", 1)[0] + " …", text


def render_excerpt(block: Block, run: RunData, ctx: FillContext) -> str:
    """A highlighted passage from one episode, labelled from the log.

    Parameters
    ----------
    block : Block
        ``<excerpt sample="c_xxxx[/id]/epoch" find="..."></excerpt>``.
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        A ``div.rs`` box: label ``Control|Edited · episode N · final answer X``
        (answer from the log, never the writer; where the eval's scored
        answer is a grade, ``first answer scored C, correct``), the highlighted passage, and
        the Inspect link with the log file and sample id as visible text.
    """
    ref, find = need(block, "sample", "find")
    s = get_sample(run, ref)
    # Prefer the model's reasoning; fall back to the whole transcript. The
    # dump's own markers are not the model's words, so they never show.
    source = next((t for t in map(_strip_dump_markers, (s.reasoning, s.text)) if find in t), None)
    if source is None:
        raise ReportDataError(f"phrase not found in {ref}: '{find}'")
    who, cls = ("Edited", "ed") if is_edit(run.conditions[s.cid]) else ("Control", "ctl")
    # A multi-model run's quote names its model, since the same condition ran on several.
    if run.conditions[s.cid].model:
        who += f" · {html.escape(model_label(run.conditions[s.cid].model, ctx))}"
    if s.graded is not None:
        # The eval's grade, not the model's answer: say what it scored.
        what = f"{s.graded} scored" if s.graded else "scored"
        shown, hover = f"{what} {s.final_answer}, {GRADE_WORDS[s.final_answer]}", ""
    else:
        answer, full = answer_label(s.final_answer)
        shown, hover = f"final answer {answer}", (f' title="{html.escape(full, quote=True)}"' if full else "")
    label = f'{who} · episode {s.epoch} · <span class="ans"{hover}>{html.escape(shown)}</span>'
    where = f"{html.escape(s.log_path.name)} · sample {html.escape(s.sample_id)}"
    link = f'<a class="open-log" data-href="{html.escape(s.inspect_href, quote=True)}">Open in Inspect</a>'
    return (
        f'<div class="rs {cls}" tabindex="0"><span class="s"><span>{label}</span>{link}'
        f'<span class="where">{where}</span></span><q>{highlight(source, find)}</q></div>'
    )


def render_proposed_edit(block: Block, run: RunData, ctx: FillContext) -> str:
    """A wording change proposed but not run.

    Parameters
    ----------
    block : Block
        ``<proposed-edit file="..." find="...">replacement</proposed-edit>``.
    run : RunData
        The run.
    ctx : FillContext
        The fill's context: the page's display names, the enclosing claim's
        measure and the error list nested blocks report into.

    Returns
    -------
    str
        A ``div.vdiff``: the original wording (verified present in the base
        file) against the writer's replacement, marked "proposed, not run".
    """
    file, find = need(block, "file", "find")
    if find not in _read_base_file(run, file):
        raise ReportDataError(f"original wording not found in {file}: '{find}'")
    return (
        f'<div class="diff vdiff proposed"><span class="s">{html.escape(file)} · proposed, not run</span>'
        f'<span class="v-ctl">{html.escape(find)}</span><span class="v-ed">{block.inner}</span></div>'
    )
