"""Offline tests for the detached launcher (D04, D28), the cost sidecar (D12)
and the turn cap threading (D14), plus scripts/spend.py."""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

import launch_subagent as ls
import spend

ROOT = Path(__file__).resolve().parent.parent


def stub_entry(tmp_path, *, exit_code=0, gate=None, cost=True):
    """A stand-in for a sub-agent CLI: prints a report, writes a cost sidecar.

    Parameters
    ----------
    tmp_path : Path
        Where the stub script is written.
    exit_code : int
        The stub's exit status.
    gate : Path | None
        When given, the stub blocks until this file exists — a sentinel the
        test creates when it wants the "sub-agent" to finish (no fixed sleep).
    cost : bool
        Whether to write the cost sidecar.

    Returns
    -------
    list[str]
        argv for `launch(..., entry=...)`.
    """
    script = tmp_path / "stub_agent.py"
    script.write_text(
        "import os, sys, json, time\n"
        f"gate = {str(gate) if gate else ''!r}\n"
        "while gate and not os.path.exists(gate):\n"
        "    time.sleep(0.05)\n"
        "print('### Summary')\n"
        "print('stub report')\n"
        "p = os.environ.get('PRISM_COST_FILE')\n"
        f"if p and {cost}:\n"
        "    with open(p, 'w') as f:\n"
        "        json.dump({'prism_cost': 1, 'agent': 'Stub', 'total_cost_usd': 0.25, 'num_turns': 3, 'subtype': 'success'}, f)\n"
        "print('stderr line', file=sys.stderr)\n"
        f"sys.exit({exit_code})\n"
    )
    return [sys.executable, str(script)]


def launch_request(tmp_path):
    """A minimal request file for the launcher (its content is never interpreted here)."""
    p = tmp_path / "req.json"
    p.write_text(json.dumps({"experiment_name": "x"}))
    return str(p)


def write_json(path: Path, data) -> None:
    """Write JSON through a closed handle, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


# ---------------------------------------------------------------------------
# D04 — persistent requests dir, detached, receipt + status; D28 — naming
# ---------------------------------------------------------------------------


def test_launch_persists_request_names_per_invocation_and_records_exit(tmp_path):
    inv = tmp_path / "investigations" / "demo"
    req = launch_request(tmp_path)
    r1 = ls.launch("critic", req, str(inv), "iter0", entry=stub_entry(tmp_path))
    r2 = ls.launch("critic", req, str(inv), "iter0", entry=stub_entry(tmp_path))

    # Requests persisted under investigations/<name>/requests/, absolute paths.
    assert r1["request"] == str(inv / "requests" / "iter0_critic_1.json")
    assert r2["request"] == str(inv / "requests" / "iter0_critic_2.json")
    assert os.path.isabs(r1["report"]) and os.path.isabs(r1["stderr"])
    # Per-invocation output names: the second Critic never overwrites the first.
    assert r1["report"].endswith("artefacts/critic/report_iter0_critic_1.md")
    assert r2["report"].endswith("artefacts/critic/report_iter0_critic_2.md")
    assert r1["cost"].endswith("cost_iter0_critic_1.json")

    # Detached: the supervisor runs in a different session from the test.
    assert os.getsid(r1["supervisor_pid"]) != os.getsid(os.getpid())

    for r in (r1, r2):
        final = ls.wait_for(r["receipt"], timeout=60, interval=0.2)
        assert final["state"] == "finished" and final["exit_code"] == 0, final
        assert Path(r["report"]).read_text().startswith("### Summary")
        assert "stderr line" in Path(r["stderr"]).read_text()
        assert json.loads(Path(r["cost"]).read_text())["total_cost_usd"] == 0.25

    listing = ls.list_receipts(str(inv))
    assert [(x["role"], x["n"]) for x in listing] == [("critic", 1), ("critic", 2)]
    text = ls.describe(final)
    assert "critic iter0 #2: finished exit=0" in text and "cost: $0.25" in text


def test_same_role_and_tag_in_different_artefacts_dirs_never_share_a_request(tmp_path):
    """The request copy lives in the one shared `requests/`, so `n` must be too.

    A lead that sent two construal-pilot Analysts to sub-folders of a round's
    `artefacts/` and then the round's own Analyst to `artefacts/` got n=1 in
    each role dir, and all three wrote `requests/iter_01_analyst_1.json`: only
    the last request survived.
    """
    inv = tmp_path / "investigations" / "demo"
    round_artefacts = inv / "iter_01" / "artefacts"
    launches = []
    for i, art in enumerate([round_artefacts / "pilot", round_artefacts / "pilot2", round_artefacts]):
        req = tmp_path / f"req_{i}.json"
        req.write_text(json.dumps({"which": i}))
        launches.append(ls.launch("analyst", str(req), str(inv), "iter_01", artefacts_dir=str(art), entry=stub_entry(tmp_path)))

    # Each invocation got its own n, so its own request copy, holding its own request.
    assert [r["n"] for r in launches] == [1, 2, 3]
    assert len({r["request"] for r in launches}) == 3
    assert [json.loads(Path(r["request"]).read_text())["which"] for r in launches] == [0, 1, 2]
    # Outputs still go to each invocation's own artefacts dir.
    assert launches[0]["report"].endswith("iter_01/artefacts/pilot/analyst/report_iter_01_analyst_1.md")
    assert launches[2]["report"].endswith("iter_01/artefacts/analyst/report_iter_01_analyst_3.md")
    for r in launches:
        assert ls.wait_for(r["receipt"], timeout=60, interval=0.2)["exit_code"] == 0

    # A relaunch from the persisted request takes the next free n, leaving the original intact.
    again = ls.launch("analyst", launches[0]["request"], str(inv), "iter_01", artefacts_dir=str(round_artefacts / "pilot"), entry=stub_entry(tmp_path))
    assert again["n"] == 4 and json.loads(Path(again["request"]).read_text())["which"] == 0
    assert json.loads(Path(launches[0]["request"]).read_text())["which"] == 0
    ls.wait_for(again["receipt"], timeout=60, interval=0.2)


def test_launch_cli_round_trip_and_wait_exit_codes(tmp_path):
    inv = tmp_path / "investigations" / "demo"
    req = launch_request(tmp_path)
    # The stub holds on a gate file until the "still running" wait has been
    # observed, so the exit-3 assertion cannot race a loaded host (it used to
    # rely on a 10 s sleep outlasting the first wait).
    gate = tmp_path / "gate"
    entry = stub_entry(tmp_path, gate=gate)
    r = ls.launch("executor", req, str(inv), "00_round0", artefacts_dir=str(inv / "iterations" / "00_round0" / "artefacts"), entry=entry)
    assert r["report"].endswith("iterations/00_round0/artefacts/executor/report_00_round0_executor_1.md")
    script = str(ROOT / "scripts" / "launch_subagent.py")
    rc = subprocess.run([sys.executable, script, "wait", r["receipt"], "--timeout", "0.5", "--interval", "0.2"], capture_output=True, text=True)
    assert rc.returncode == 3 and ("running" in rc.stdout or "launching" in rc.stdout)
    gate.touch()
    rc = subprocess.run([sys.executable, script, "wait", r["receipt"], "--timeout", "60", "--interval", "0.2"], capture_output=True, text=True)
    assert rc.returncode == 0 and "finished exit=0" in rc.stdout
    rc = subprocess.run([sys.executable, script, "status", r["receipt"], "--json"], capture_output=True, text=True)
    assert json.loads(rc.stdout)["exit_code"] == 0
    rc = subprocess.run([sys.executable, script, "list", str(inv)], capture_output=True, text=True)
    assert "executor 00_round0 #1" in rc.stdout


def test_launch_rejects_bad_role_and_missing_request(tmp_path):
    with pytest.raises(ValueError):
        ls.launch("nope", launch_request(tmp_path), str(tmp_path / "inv"), "t")
    with pytest.raises(ValueError):
        ls.launch("critic", str(tmp_path / "missing.json"), str(tmp_path / "inv"), "t")


def test_build_command_uses_unresolved_target_root():
    cmd = ls.build_command("analyst", "/abs/req.json", "/target")
    assert cmd[:2] == ["uv", "run"]
    assert "python-dotenv" in cmd and any(a.startswith("claude-agent-sdk") for a in cmd)
    i = cmd.index("python")
    assert cmd[i + 1].endswith("subagents/transcript_analyst/main.py")
    assert cmd[i + 2 :] == ["/abs/req.json", "--cwd", "/target"]


def test_nonzero_exit_is_recorded(tmp_path):
    inv = tmp_path / "inv"
    r = ls.launch("mapper", launch_request(tmp_path), str(inv), "phase1", entry=stub_entry(tmp_path, exit_code=2, cost=False))
    final = ls.wait_for(r["receipt"], timeout=60, interval=0.2)
    assert final["exit_code"] == 2
    assert "exit=2" in ls.describe(final)


# ---------------------------------------------------------------------------
# `list --unfinished`: the mechanical half of RESUME.md
# ---------------------------------------------------------------------------
#
# Receipts are written directly (no processes), so each case is exact and
# fast: which invocations are listed, in what order, alive or relaunchable.


def _receipt(inv: Path, tag: str, n: int, *, request: dict, state: str, exit_code=None, started: str, pid=None) -> dict:
    """Write one launcher-shaped receipt plus its persisted request.

    Parameters
    ----------
    inv : Path
        Investigation directory.
    tag : str
        Iteration/phase tag.
    n : int
        Invocation index.
    request : dict
        The persisted request's content (compared for "same work").
    state : str
        ``finished`` / ``failed`` / ``running`` / ``launching``.
    exit_code : int | None
        Recorded exit code.
    started : str
        ISO timestamp; `unfinished` orders and supersedes by it.
    pid : int | None
        Recorded sub-agent pid.

    Returns
    -------
    dict
        The receipt as written.
    """
    stem = f"{tag}_analyst_{n}"
    art = inv / "artefacts" / "analyst"
    req_path = inv / "requests" / f"{stem}.json"
    write_json(req_path, request)
    r = {
        "role": "analyst", "tag": tag, "n": n, "state": state, "exit_code": exit_code,
        "started_at": started, "finished_at": None, "pid": pid, "supervisor_pid": None,
        "request": str(req_path), "report": str(art / f"report_{stem}.md"),
        "stderr": str(art / f"stderr_{stem}.log"), "cost": str(art / f"cost_{stem}.json"),
        "receipt": str(art / f"receipt_{stem}.json"), "cwd": None,
    }
    write_json(art / f"receipt_{stem}.json", r)
    return r


def test_unfinished_respects_superseding_order(tmp_path):
    """Only a *later* clean run of the same work supersedes a failure.

    A success that started before the failure is an earlier attempt, not its
    recovery; dropping the order check would hide a failure that still needs a
    relaunch.
    """
    inv = tmp_path / "inv"
    work = {"topic": "t"}
    _receipt(inv, "iter2", 1, request=work, state="finished", exit_code=0, started="2026-10-01T10:00:00+00:00")
    failed = _receipt(inv, "iter2", 2, request=work, state="finished", exit_code=2, started="2026-10-01T11:00:00+00:00")
    assert [e["receipt"]["n"] for e in ls.unfinished(str(inv))] == [failed["n"]]

    # A later clean run of the same work (differing only in infrastructure keys) recovers it.
    _receipt(inv, "iter2", 3, request={**work, "subagent_route": "openrouter"}, state="finished", exit_code=0, started="2026-10-01T12:00:00+00:00")
    assert ls.unfinished(str(inv)) == []


def test_unfinished_alive_invocation_is_not_relaunched(tmp_path, monkeypatch, capsys):
    """A still-running invocation is listed as alive with no relaunch command."""
    inv = tmp_path / "inv"
    running = _receipt(inv, "iter2", 1, request={"topic": "t"}, state="running", started="2026-10-01T10:00:00+00:00", pid=os.getpid())
    dead = _receipt(inv, "iter2", 2, request={"topic": "u"}, state="finished", exit_code=2, started="2026-10-01T11:00:00+00:00")
    # Liveness is the launcher's own check; force it so the test does not
    # depend on how pid-reuse is guarded.
    monkeypatch.setattr(ls, "_pid_alive", lambda pid, *a, **k: pid == running["pid"])

    entries = ls.unfinished(str(inv))
    assert [(e["receipt"]["n"], e["alive"], e["relaunch"] is None) for e in entries] == [(1, True, True), (2, False, False)]

    # --- The CLI prints the same, one block per invocation, in order ---
    assert ls.main(["list", str(inv), "--unfinished"]) == 0
    out = capsys.readouterr().out
    assert "-> still running: let it finish; do not relaunch over it" in out
    relaunch = "  -> relaunch (from the target root): " + shlex.join(ls.relaunch_command(dead))
    assert relaunch in out
    assert out.index("analyst iter2 #1") < out.index("still running") < out.index("analyst iter2 #2") < out.index(relaunch)


def test_unfinished_report_subagent_points_at_the_page_build(tmp_path, capsys):
    """A failed report writer is listed, but rerun through the builder, never relaunched alone."""
    inv = tmp_path / "inv"
    r = _receipt(inv, "report", 1, request={"page": "p"}, state="finished", exit_code=2, started="2026-10-01T10:00:00+00:00")
    write_json(Path(r["receipt"]), {**r, "role": "report_writer"})

    [entry] = ls.unfinished(str(inv))
    assert entry["builder_only"] and entry["relaunch"] is None
    assert ls.main(["list", str(inv), "--unfinished"]) == 0
    out = capsys.readouterr().out
    assert "rerun scripts/build_report.py" in out and "relaunch (from the target root)" not in out


def test_unfinished_empty_prints_a_line(tmp_path, capsys):
    inv = tmp_path / "inv"
    _receipt(inv, "iter2", 1, request={"topic": "t"}, state="finished", exit_code=0, started="2026-10-01T10:00:00+00:00")
    assert ls.main(["list", str(inv), "--unfinished"]) == 0
    assert capsys.readouterr().out.strip() == "no unfinished invocations"


# ---------------------------------------------------------------------------
# `wait-any`: one background wait over every open sub-agent
# ---------------------------------------------------------------------------
#
# Mostly on hand-written receipts with liveness forced, so which invocation is
# returned, and when, is exact; one end-to-end case runs real processes.


def _finish(r: dict, *, exit_code: int = 0, finished: str, report: str = "### Summary\nok\n") -> dict:
    """Rewrite a `_receipt` receipt as finished, with its report on disk."""
    done = {**r, "state": "finished", "exit_code": exit_code, "finished_at": finished}
    write_json(Path(r["receipt"]), done)
    Path(r["report"]).write_text(report)
    return done


@pytest.fixture
def alive_pids(monkeypatch):
    """Force liveness: only pids in the returned set count as running."""
    pids: set[int] = set()
    monkeypatch.setattr(ls, "_pid_alive", lambda pid, *a, **k: pid in pids)
    return pids


def test_wait_any_returns_each_end_once_earliest_first(tmp_path, alive_pids):
    """Ends are shown in finishing order, each once, then 'nothing open'.

    Both end before the first wait: an end that lands between two waits must
    still be shown by the next one, not skipped as already over.
    """
    inv = tmp_path / "inv"
    a = _receipt(inv, "iter1", 1, request={"t": 1}, state="running", started="2026-10-01T10:00:00+00:00", pid=101)
    b = _receipt(inv, "iter1", 2, request={"t": 2}, state="running", started="2026-10-01T10:01:00+00:00", pid=102)
    alive_pids.update({101, 102})
    ls.seed_reported(str(inv))  # as `launch` does: nothing had ended yet
    assert ls.load_reported(str(inv)) == set()

    _finish(b, finished="2026-10-01T11:00:00+00:00")
    _finish(a, finished="2026-10-01T11:05:00+00:00")
    alive_pids.clear()

    first, running = ls.wait_any(str(inv), timeout=0)
    second, _ = ls.wait_any(str(inv), timeout=0)
    third, running3 = ls.wait_any(str(inv), timeout=0)
    assert (first["n"], second["n"], third, running, running3) == (2, 1, None, [], [])


def test_wait_any_times_out_listing_what_is_still_running(tmp_path, alive_pids, capsys):
    inv = tmp_path / "inv"
    _receipt(inv, "iter1", 1, request={"t": 1}, state="running", started="2026-10-01T10:00:00+00:00", pid=101)
    alive_pids.add(101)
    ls.seed_reported(str(inv))

    assert ls.main(["wait-any", str(inv), "--timeout", "0.2", "--interval", "0.1"]) == ls.EXIT_RUNNING
    out = capsys.readouterr().out
    assert "no invocation ended before the timeout" in out
    assert "still running (1): analyst iter1 #1" in out
    assert "next (run in the background): uv run python scripts/launch_subagent.py wait-any" in out


def test_wait_any_skips_ends_already_shown_by_wait_or_status(tmp_path, alive_pids, capsys):
    inv = tmp_path / "inv"
    a = _receipt(inv, "iter1", 1, request={"t": 1}, state="running", started="2026-10-01T10:00:00+00:00", pid=101)
    ls.seed_reported(str(inv))
    _finish(a, finished="2026-10-01T11:00:00+00:00")

    assert ls.main(["status", a["receipt"]]) == 0
    capsys.readouterr()
    assert ls.main(["wait-any", str(inv), "--timeout", "0"]) == ls.EXIT_NOTHING_OPEN
    assert "nothing running" in capsys.readouterr().out


def test_wait_any_does_not_replay_history_on_first_use(tmp_path, alive_pids):
    """An investigation resumed from before the record existed starts with its old ends shown."""
    inv = tmp_path / "inv"
    old = _receipt(inv, "iter1", 1, request={"t": 1}, state="running", started="2026-10-01T10:00:00+00:00")
    _finish(old, finished="2026-10-01T11:00:00+00:00")
    assert not Path(ls.reported_path(str(inv))).exists()
    assert ls.wait_any(str(inv), timeout=0) == (None, [])


def test_loading_the_record_never_writes_it(tmp_path, alive_pids):
    inv = tmp_path / "inv"
    old = _receipt(inv, "iter1", 1, request={"t": 1}, state="running", started="2026-10-01T10:00:00+00:00")
    _finish(old, finished="2026-10-01T11:00:00+00:00")
    assert ls.load_reported(str(inv)) == set()
    assert not Path(ls.reported_path(str(inv))).exists()
    ls.seed_reported(str(inv))
    assert ls.load_reported(str(inv)) == {old["receipt"]}


def test_wait_any_ignores_the_page_builders_sub_agents(tmp_path, alive_pids):
    inv = tmp_path / "inv"
    ls.seed_reported(str(inv))
    r = _receipt(inv, "report", 1, request={"page": "p"}, state="running", started="2026-10-01T10:00:00+00:00")
    write_json(Path(r["receipt"]), {**_finish(r, finished="2026-10-01T11:00:00+00:00"), "role": "report_writer"})
    assert ls.wait_any(str(inv), timeout=0) == (None, [])


def test_wait_any_reports_a_dead_invocation_with_exit_4(tmp_path, alive_pids, capsys):
    """A sub-agent that died without recording an exit is an end, shown once, exit 4."""
    inv = tmp_path / "inv"
    ls.seed_reported(str(inv))
    _receipt(inv, "iter1", 1, request={"t": 1}, state="running", started="2026-10-01T10:00:00+00:00", pid=101)
    assert ls.main(["wait-any", str(inv), "--timeout", "0", "--json"]) == ls.EXIT_DEAD
    assert json.loads(capsys.readouterr().out)["ended"]["n"] == 1
    assert ls.main(["wait-any", str(inv), "--timeout", "0"]) == ls.EXIT_NOTHING_OPEN


def test_wait_any_prints_status_summary_and_spend(tmp_path, alive_pids, monkeypatch):
    inv = tmp_path / "inv"
    ls.seed_reported(str(inv))
    a = _receipt(inv, "iter1", 1, request={"t": 1}, state="running", started="2026-10-01T10:00:00+00:00")
    _receipt(inv, "iter1", 2, request={"t": 2}, state="running", started="2026-10-01T10:01:00+00:00", pid=102)
    alive_pids.add(102)
    _finish(a, finished="2026-10-01T11:00:00+00:00", report="# Report\n### Summary\n\nRates rose in c_2.\n\n### Files\nx\n")
    monkeypatch.setattr(spend, "collect", lambda root, **k: {"total_cost_usd": 41.2})

    ended, running = ls.wait_any(str(inv), timeout=0)
    out = ls.render_wait_any(str(inv), ended, running)
    assert out.startswith("analyst iter1 #1: finished exit=0")
    assert "summary:\n  Rates rose in c_2.\ninvestigation spend so far: $41.20" in out
    assert "### Files" not in out
    assert "still running (1): analyst iter1 #2" in out


@pytest.mark.parametrize(
    "report, expected",
    [
        ("## Summary\nline one\nline two\n## Next\nno", "line one\nline two"),
        # A deeper heading inside the summary belongs to it
        ("### Summary\na\n#### Detail\nb\n### Files\nc", "a\n#### Detail\nb"),
        # No Summary heading: the opening non-empty lines
        ("first\n\nsecond\n", "first\nsecond"),
        ("", "(report is empty)"),
    ],
)
def test_report_summary_takes_the_summary_section(tmp_path, report, expected):
    p = tmp_path / "report.md"
    p.write_text(report)
    assert ls.report_summary(str(p)) == expected


def test_report_summary_caps_long_sections(tmp_path):
    p = tmp_path / "report.md"
    p.write_text("### Summary\n" + "\n".join(f"l{i}" for i in range(50)))
    lines = ls.report_summary(str(p), max_lines=3).splitlines()
    assert lines == ["l0", "l1", "l2", "…"]
    assert ls.report_summary(str(tmp_path / "missing.md")) == "(no report written)"


def test_wait_any_end_to_end_with_real_sub_agents(tmp_path, capsys, monkeypatch):
    """Two real launches: the hint switches to wait-any, and each end is returned in turn."""
    inv = tmp_path / "investigations" / "demo"
    gate_a, gate_b = tmp_path / "gate_a", tmp_path / "gate_b"
    req = launch_request(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()

    # The first launch's hint waits on that one invocation alone
    monkeypatch.setattr(ls, "build_command", lambda *a, **k: stub_entry(tmp_path / "a", gate=gate_a))
    assert ls.main(["launch", "analyst", req, "--investigation", str(inv), "--tag", "iter1"]) == 0
    a = json.loads(capsys.readouterr().out)
    assert a["next"].startswith("uv run python scripts/launch_subagent.py wait ")

    # The second launch's hint names wait-any, since the first is still open
    monkeypatch.setattr(ls, "build_command", lambda *a, **k: stub_entry(tmp_path / "b", gate=gate_b))
    assert ls.main(["launch", "mapper", req, "--investigation", str(inv), "--tag", "iter1"]) == 0
    b = json.loads(capsys.readouterr().out)
    assert b["next"] == ls.wait_any_command(str(inv))

    gate_b.touch()
    ended, running = ls.wait_any(str(inv), timeout=60, interval=0.2)
    assert ended["receipt"] == b["receipt"] and [r["receipt"] for r in running] == [a["receipt"]]
    gate_a.touch()
    ended, running = ls.wait_any(str(inv), timeout=60, interval=0.2)
    assert ended["receipt"] == a["receipt"] and running == []
    assert ended["exit_code"] == 0


# ---------------------------------------------------------------------------
# D12 — cost sidecar from the SDK result; D14 — max_turns threading
# ---------------------------------------------------------------------------


def _fake_result_message():
    from claude_agent_sdk import ResultMessage

    return ResultMessage(
        subtype="success",
        duration_ms=1234,
        duration_api_ms=1000,
        is_error=False,
        num_turns=7,
        session_id="s",
        stop_reason="end_turn",
        total_cost_usd=0.4321,
        usage={"input_tokens": 100, "output_tokens": 50},
        result="### Summary\nok",
    )


def test_cost_sidecar_written_from_result_message(tmp_path, monkeypatch, capsys):
    from subagents import runner

    path = tmp_path / "artefacts" / "executor" / "cost_iter1_executor_1.json"
    monkeypatch.setenv(runner.COST_FILE_ENV, str(path))
    runner._write_cost_sidecar("Experiment executor", "claude-opus-4-8", None, _fake_result_message())
    data = json.loads(path.read_text())
    assert data["prism_cost"] == 1
    assert data["agent"] == "Experiment executor"
    assert data["total_cost_usd"] == 0.4321 and data["num_turns"] == 7
    assert data["usage"]["input_tokens"] == 100
    assert data["route"] == "direct"
    assert "[cost] agent='Experiment executor' model=claude-opus-4-8 total_cost_usd=0.4321 turns=7" in capsys.readouterr().err

    monkeypatch.delenv(runner.COST_FILE_ENV)
    runner._write_cost_sidecar("X", "m", "openrouter", _fake_result_message())  # only logs


def test_max_turns_threaded_to_options(monkeypatch):
    """`subagent_max_turns` reaches ClaudeAgentOptions; default stays 100."""
    from subagents import runner

    captured = {}

    class FakeOptions:
        def __init__(self, **kw):
            captured.update(kw)
            self.max_turns = kw.get("max_turns")

    async def fake_query(prompt, options):
        yield _fake_result_message()

    monkeypatch.setattr(runner, "ClaudeAgentOptions", FakeOptions)
    monkeypatch.setattr(runner, "query", fake_query)

    out = asyncio.run(runner.run_agent("p", "s", ["Bash"], [], "Agent", max_turns=250))
    assert out == "### Summary\nok"
    assert captured["max_turns"] == 250
    asyncio.run(runner.run_agent("p", "s", ["Bash"], [], "Agent"))
    assert captured["max_turns"] == runner.DEFAULT_MAX_TURNS == 100


def test_no_output_error_names_the_subtype(monkeypatch):
    from subagents import runner
    from claude_agent_sdk import ResultMessage

    class FakeOptions:
        def __init__(self, **kw):
            self.max_turns = kw.get("max_turns")

    async def fake_query(prompt, options):
        yield ResultMessage(subtype="error_max_turns", duration_ms=1, duration_api_ms=1, is_error=True, num_turns=100, session_id="s", stop_reason=None, result=None)

    monkeypatch.setattr(runner, "ClaudeAgentOptions", FakeOptions)
    monkeypatch.setattr(runner, "query", fake_query)
    with pytest.raises(RuntimeError, match=r"subtype=error_max_turns.*num_turns=100.*max_turns=100.*No partial report"):
        asyncio.run(runner.run_agent("p", "s", ["Bash"], [], "Analyst"))


# --- partial reports after the turn cap ---------------------------------------------


def _capped(**kw):
    from claude_agent_sdk import ResultMessage

    base = dict(subtype="error_max_turns", duration_ms=10, duration_api_ms=8, is_error=True, num_turns=100,
                session_id="sess-1", stop_reason=None, result=None, total_cost_usd=2.0,
                usage={"input_tokens": 1000, "output_tokens": 100})  # fmt: skip
    return ResultMessage(**{**base, **kw})


def test_turn_cap_salvages_a_partial_report(tmp_path, monkeypatch, capsys):
    """A capped run is resumed in its own session, tools blocked, and its report comes back marked partial."""
    from subagents import runner

    calls = []

    async def fake_query(prompt, options):
        calls.append((prompt, options))
        if options.resume is None:
            yield _capped()
        else:
            yield _capped(subtype="success", is_error=False, num_turns=1, total_cost_usd=0.25, stop_reason="end_turn",
                          usage={"input_tokens": 10, "output_tokens": 50}, result="Unfinished work\n- condition B\n\n### Summary\nA is up.")  # fmt: skip

    cost = tmp_path / "cost_iter1_analyst_1.json"
    monkeypatch.setenv(runner.COST_FILE_ENV, str(cost))
    monkeypatch.setattr(runner, "query", fake_query)
    out = asyncio.run(runner.run_agent("p", "s", ["Bash", "Read"], [], "Transcript Analyst", max_turns=100))

    # The report says up front that it is partial and why, then the agent's own text.
    assert out.startswith("PARTIAL REPORT: Transcript Analyst reached its turn cap (100 turns)")
    assert out.endswith("Unfinished work\n- condition B\n\n### Summary\nA is up.")
    # The resume reuses the capped session, a short cap, and blocks every tool.
    (prompt, resumed) = calls[1]
    assert resumed.resume == "sess-1" and resumed.max_turns == runner.SALVAGE_MAX_TURNS
    assert "Unfinished work" in prompt and "cannot use any more tools" in prompt
    [matcher] = resumed.hooks["PreToolUse"]
    assert matcher.matcher is None
    verdict = asyncio.run(matcher.hooks[0]({"tool_name": "Read", "tool_input": {}}, "t1", {}))
    assert verdict["decision"] == "block" and "Turn limit reached" in verdict["reason"]
    # One sidecar holds both stretches, still saying the cap was hit.
    data = json.loads(cost.read_text())
    assert data["partial_report"] is True and data["subtype"] == "error_max_turns" and data["is_error"] is False
    assert data["num_turns"] == 101 and data["total_cost_usd"] == 2.25
    assert data["usage"] == {"input_tokens": 1010, "output_tokens": 150}
    assert "partial_report=yes" in capsys.readouterr().err


def test_failed_salvage_keeps_the_turn_cap_error_and_counts_its_cost(tmp_path, monkeypatch):
    from subagents import runner

    async def fake_query(prompt, options):
        yield _capped(num_turns=100 if options.resume is None else 3, total_cost_usd=2.0 if options.resume is None else 0.5)

    cost = tmp_path / "cost.json"
    monkeypatch.setenv(runner.COST_FILE_ENV, str(cost))
    monkeypatch.setattr(runner, "query", fake_query)
    with pytest.raises(RuntimeError, match=r"error_max_turns.*No partial report could be salvaged \(subtype=error_max_turns\)"):
        asyncio.run(runner.run_agent("p", "s", ["Bash"], [], "Analyst"))
    data = json.loads(cost.read_text())
    assert data["partial_report"] is False and data["num_turns"] == 103 and data["total_cost_usd"] == 2.5


def test_salvage_crash_leaves_the_original_error(monkeypatch):
    from subagents import runner

    async def fake_query(prompt, options):
        if options.resume is not None:
            raise ValueError("boom")
        yield _capped()

    monkeypatch.setattr(runner, "query", fake_query)
    with pytest.raises(RuntimeError, match=r"error_max_turns.*No partial report could be salvaged: ValueError: boom"):
        asyncio.run(runner.run_agent("p", "s", ["Bash"], [], "Analyst"))


def test_other_failures_are_not_salvaged(monkeypatch):
    """Only the turn cap is salvaged: an API error result is raised as before, with no resume."""
    from subagents import runner

    resumes = []

    async def fake_query(prompt, options):
        resumes.append(options.resume)
        yield _capped(subtype="error_during_execution", result="overloaded")

    monkeypatch.setattr(runner, "query", fake_query)
    with pytest.raises(RuntimeError, match="error_during_execution"):
        asyncio.run(runner.run_agent("p", "s", ["Bash"], [], "Analyst"))
    assert resumes == [None]


def test_executor_agent_reads_max_turns_and_persists_request(tmp_path, monkeypatch):
    """The `**data` hazard: the Executor's prompt builder must read the field."""
    from subagents.experiment_executor import agent

    seen = {}

    async def fake_run_agent(**kw):
        seen.update(kw)
        return "### Summary"

    monkeypatch.setattr(agent, "run_agent", fake_run_agent)
    exp = tmp_path / "exp"
    exp.mkdir()
    asyncio.run(agent.run_experiment_executor(cwd=None, experiment_name="x", experiment_dir=str(exp), conditions={"baseline": "task.py"}, models=["m"], subagent_max_turns=42))
    assert seen["max_turns"] == 42
    persisted = list((exp / "artefacts" / "executor").glob("request_*.json"))
    assert len(persisted) == 1
    assert json.loads(persisted[0].read_text())["subagent_max_turns"] == 42
    assert f"`{persisted[0]}`" in seen["prompt"]


def test_spend_guard_is_active():
    """The conftest guard: provider keys are unset and an unstubbed `query` raises."""
    import claude_agent_sdk

    from subagents import runner

    assert not any(os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY"))
    for query in (claude_agent_sdk.query, runner.query):
        with pytest.raises(RuntimeError, match="spend guard"):
            query(prompt="p", options=None)


# ---------------------------------------------------------------------------
# spend.py
# ---------------------------------------------------------------------------


@pytest.fixture
def no_price_list(monkeypatch):
    """Keep spend tests off the network: OpenRouter's price list finds nothing."""
    monkeypatch.setattr(spend, "_fetch_json", lambda url: None)


def test_spend_sums_sidecars_and_eval_usage(tmp_path, no_price_list):
    inv = tmp_path / "investigations" / "demo"
    analyst = inv / "iterations" / "01" / "artefacts" / "analyst"
    write_json(inv / "artefacts" / "critic" / "cost_iter0_critic_1.json", {"prism_cost": 1, "agent": "Critic", "total_cost_usd": 1.5, "num_turns": 4})
    write_json(analyst / "cost_iter1_analyst_1.json", {"prism_cost": 1, "agent": "Analyst", "total_cost_usd": 2.25, "num_turns": 60})
    write_json(analyst / "cost_iter1_analyst_2.json", {"prism_cost": 1, "agent": "Analyst", "total_cost_usd": None, "num_turns": 1})
    # A JSON file that is not a sidecar (no `prism_cost` marker) is not summed.
    write_json(analyst / "cost_notes.json", {"agent": "Analyst", "total_cost_usd": 99.0})
    run = inv / "iterations" / "01" / "artefacts" / "executor" / "runs" / "r1"
    write_json(
        run / "status.json",
        {
            "schema": 1,
            "run_id": "r1",
            "state": "completed",
            "pairs": {
                "a": {"model_usage": {"openai/gpt-5": {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110}}},
                "b": {"model_usage": {"openai/gpt-5": {"input_tokens": 50, "output_tokens": 5, "total_tokens": 55}, "anthropic/x": {"total_tokens": 7}}},
            },
        },
    )
    # A `status.json` that is not a runner status file (no `schema`) is not an eval run.
    write_json(inv / "elsewhere" / "status.json", {"pairs": {"z": {"model_usage": {"openai/gpt-5": {"total_tokens": 10_000}}}}})
    s = spend.collect(str(inv), projects_dir=str(tmp_path / "no-projects"))
    assert s["subagents"]["total_cost_usd"] == 3.75
    assert s["subagents"]["invocations"] == 3
    assert s["subagents"]["by_agent"]["Analyst"] == {"cost_usd": 2.25, "invocations": 2, "turns": 61}
    assert s["evals"]["tokens_by_model"]["openai/gpt-5"] == {"input_tokens": 150, "output_tokens": 15, "total_tokens": 165}
    assert s["evals"]["pairs"] == 2
    assert [r["total_tokens"] for r in s["evals"]["run_summaries"]] == [172]  # 110 + 55 + 7
    text = spend.render(s)
    assert "sub-agent spend: $3.75 over 3 invocation(s)" in text
    assert "openai/gpt-5" in text


def _session_line(**fields) -> str:
    return json.dumps(fields) + "\n"


def _assistant(msg_id, model, usage, content=(), entrypoint="cli"):
    return _session_line(type="assistant", entrypoint=entrypoint, message={"id": msg_id, "model": model, "usage": usage, "content": list(content)})


def _lead_folder(tmp_path):
    """A repo with two investigations and the Claude Code project folder its sessions go in."""
    repo = tmp_path / "repo"
    for name in ("demo", "other"):
        (repo / "investigations" / name).mkdir(parents=True)
    folder = tmp_path / "projects" / spend._project_slug(str(repo))
    folder.mkdir(parents=True)
    return repo / "investigations", folder


SKILL = _session_line(type="user", message={"content": "<command-name>/diagnose</command-name>"})
# Opus 5.5 at $4 per million input tokens: each call costs $4
ONE_DOLLAR_FOUR = {"input_tokens": 1_000_000}


def _write_into(path):
    return {"type": "tool_use", "name": "Write", "input": {"file_path": str(path)}}


def test_a_resumed_lead_session_is_counted_once(tmp_path, no_price_list):
    invs, folder = _lead_folder(tmp_path)
    first = SKILL + _assistant("m1", "claude-opus-5-5", ONE_DOLLAR_FOUR, [_write_into(invs / "demo" / "LOG.md")])
    (folder / "a.jsonl").write_text(first)
    # The resumed session's file repeats m1, then adds m2
    (folder / "b.jsonl").write_text(first + _assistant("m2", "claude-opus-5-5", ONE_DOLLAR_FOUR))
    os.utime(folder / "a.jsonl", (1, 1))
    lead = spend.collect_lead(str(invs / "demo"), str(tmp_path / "projects"))
    assert lead["total_cost_usd"] == 8.0
    assert [(s["session"], s["calls"]) for s in lead["sessions"]] == [("a", 1), ("b", 1)]


def test_a_lead_session_on_two_investigations_is_split_between_them(tmp_path, no_price_list):
    invs, folder = _lead_folder(tmp_path)
    (folder / "s.jsonl").write_text(
        SKILL
        # Scoping before the first write goes to the first investigation written into
        + _assistant("m1", "claude-opus-5-5", ONE_DOLLAR_FOUR)
        + _assistant("m2", "claude-opus-5-5", ONE_DOLLAR_FOUR, [_write_into(invs / "demo" / "LOG.md")])
        + _assistant("m3", "claude-opus-5-5", ONE_DOLLAR_FOUR, [_write_into(invs / "other" / "LOG.md")])
        + _assistant("m4", "claude-opus-5-5", ONE_DOLLAR_FOUR)
    )
    projects = str(tmp_path / "projects")
    assert spend.collect_lead(str(invs / "demo"), projects)["total_cost_usd"] == 8.0
    assert spend.collect_lead(str(invs / "other"), projects)["total_cost_usd"] == 8.0


def test_a_lead_run_from_an_editor_counts_and_placeholders_do_not(tmp_path, no_price_list):
    invs, folder = _lead_folder(tmp_path)
    (folder / "ide.jsonl").write_text(
        SKILL
        + _assistant("m1", "claude-opus-5-5-20261101", ONE_DOLLAR_FOUR, [_write_into(invs / "demo" / "LOG.md")], entrypoint="claude-vscode")
        # Claude Code's own stand-in reply after an error: never an API call
        + _assistant("m2", "<synthetic>", {"input_tokens": 0, "output_tokens": 0}, entrypoint="claude-vscode")
    )
    # A helper's Agent SDK session that wrote here is still not the lead
    (folder / "helper.jsonl").write_text(SKILL + _assistant("h1", "claude-opus-5-5", ONE_DOLLAR_FOUR, [_write_into(invs / "demo" / "x.md")], entrypoint="sdk-py"))
    lead = spend.collect_lead(str(invs / "demo"), str(tmp_path / "projects"))
    assert [s["session"] for s in lead["sessions"]] == ["ide"]
    assert lead["total_cost_usd"] == 4.0
    assert lead["unpriced_models"] == []


def test_spend_prices_the_lead_session_that_wrote_into_the_investigation(tmp_path, no_price_list):
    """Only the lead that started with the skill and wrote here is counted, each call once."""
    repo = tmp_path / "repo"
    inv = repo / "investigations" / "demo"
    inv.mkdir(parents=True)
    projects = tmp_path / "projects"
    folder = projects / spend._project_slug(str(repo))
    folder.mkdir(parents=True)
    write = {"type": "tool_use", "name": "Write", "input": {"file_path": str(inv / "INVESTIGATION-LOG.md")}}
    usage = {
        "input_tokens": 1_000_000, "output_tokens": 100_000, "cache_read_input_tokens": 10_000_000,
        "cache_creation_input_tokens": 500_000, "cache_creation": {"ephemeral_1h_input_tokens": 500_000, "ephemeral_5m_input_tokens": 0},
    }
    (folder / "lead.jsonl").write_text(
        _session_line(type="user", message={"content": "<command-name>/diagnose</command-name>"})
        # The same message on two lines (one per content block) is one call
        + _assistant("m1", "claude-opus-5-5", usage, [write])
        + _assistant("m1", "claude-opus-5-5", usage)
        + _assistant("m2", "claude-mystery-9", {"input_tokens": 5, "output_tokens": 5})
    )
    # Started with the skill but only read this investigation: not its lead
    (folder / "reader.jsonl").write_text(
        _session_line(type="user", message={"content": "<command-name>/diagnose</command-name>"})
        + _assistant("r1", "claude-opus-5-5", usage, [{"type": "tool_use", "name": "Read", "input": {"file_path": str(inv / "FINDINGS-REPORT.md")}}])
    )
    # Wrote here but was never a lead session (e.g. a tidy-up session)
    (folder / "other.jsonl").write_text(_assistant("o1", "claude-opus-5-5", usage, [write]))

    s = spend.collect(str(inv), projects_dir=str(projects))
    lead = s["lead"]
    assert [x["session"] for x in lead["sessions"]] == ["lead"]
    # Opus 5.5: 1M in x $4 + 0.1M out x $20 + 10M reads x $0.20 + 0.5M 1-hour writes x $8
    assert lead["total_cost_usd"] == 4.0 + 2.0 + 2.0 + 4.0
    assert lead["sessions"][0]["calls"] == 2
    assert lead["sessions"][0]["unpriced_calls"] == 1
    assert lead["unpriced_models"] == ["claude-mystery-9"]
    assert s["total_cost_usd"] == 12.0
    text = spend.render(s)
    assert "total spend: $12.00 (sub-agents $0.00 + lead $12.00" in text
    assert "no price for: claude-mystery-9" in text


def test_lead_pricing_handles_unsplit_writes_and_fast_mode():
    """An unsplit cache write is priced as 5-minute; fast mode doubles the call."""
    usage = {"cache_creation_input_tokens": 1_000_000}
    assert spend._price_call("claude-opus-5-5", usage) == 4.0 * 1.25
    assert spend._price_call("claude-opus-5-5", {**usage, "speed": "fast"}) == 4.0 * 1.25 * 2
    assert spend._price_call("claude-unknown", usage) is None
