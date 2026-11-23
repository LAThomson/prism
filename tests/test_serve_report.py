"""Tests for scripts/serve_report.py (Popen stubbed; no real servers start)."""

from __future__ import annotations

import json
import os
import socket
import subprocess

import pytest

import serve_report


class FakePopen:
    """Stands in for subprocess.Popen; records commands and hands out fake pids."""

    calls: list[list[str]] = []
    next_pid = 40000

    def __init__(self, cmd, **kwargs):
        type(self).calls.append(list(cmd))
        assert kwargs.get("start_new_session") is True
        self.pid = type(self).next_pid
        type(self).next_pid += 1


@pytest.fixture
def stubbed(monkeypatch):
    """Stub Popen, pretend spawned pids and ports are live, skip the ready wait."""
    FakePopen.calls = []
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setattr(serve_report, "_pid_alive", lambda pid, start=None: True)
    monkeypatch.setattr(serve_report, "_wait_for_port", lambda port, timeout=15.0: True)
    return FakePopen


def _free_port() -> int:
    """A currently free port, so tests do not depend on 8765 being free."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_serve_writes_servers_json_and_urls(tmp_path, stubbed):
    inv = tmp_path / "inv"
    inv.mkdir()
    out = serve_report.serve(inv, start_port=_free_port())
    assert out["page_url"].endswith("/REPORT.html")
    assert out["page_url"].startswith(f"http://localhost:{out['page_port']}/")
    assert out["inspect_url"] == f"http://localhost:{out['inspect_port']}"
    assert len(out["pids"]) == 2
    written = json.loads((inv / "artefacts" / "report" / "servers.json").read_text())
    assert written["inspect_port"] == out["inspect_port"]
    assert written["page_port"] == out["page_port"]
    cmds = stubbed.calls
    assert "http.server" in cmds[0] and "127.0.0.1" in cmds[0]
    assert "inspect_ai" in cmds[1] and "127.0.0.1" in cmds[1]


def test_serve_reuses_live_servers(tmp_path, stubbed, monkeypatch):
    inv = tmp_path / "inv"
    inv.mkdir()
    first = serve_report.serve(inv, start_port=_free_port())
    n = len(stubbed.calls)
    # The fake servers never bind, so pretend their ports are open.
    monkeypatch.setattr(serve_report, "_port_open", lambda port: True)
    second = serve_report.serve(inv, start_port=_free_port())
    assert len(stubbed.calls) == n
    assert second["page_url"] == first["page_url"]


def test_serve_restarts_when_recorded_pid_dead(tmp_path, stubbed, monkeypatch):
    inv = tmp_path / "inv"
    inv.mkdir()
    serve_report.serve(inv, start_port=_free_port())
    n = len(stubbed.calls)
    monkeypatch.setattr(serve_report, "_pid_alive", lambda pid, start=None: False)
    monkeypatch.setattr(serve_report, "_port_open", lambda port: True)
    serve_report.serve(inv, start_port=_free_port())
    assert len(stubbed.calls) == n + 2


def test_serve_restarts_when_recorded_port_closed(tmp_path, stubbed):
    inv = tmp_path / "inv"
    inv.mkdir()
    serve_report.serve(inv, start_port=_free_port())
    n = len(stubbed.calls)
    # Fake servers never bound, so the recorded ports are genuinely closed.
    serve_report.serve(inv, start_port=_free_port())
    assert len(stubbed.calls) == n + 2


def test_serve_skips_taken_port(tmp_path, stubbed):
    inv = tmp_path / "inv"
    inv.mkdir()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        taken = s.getsockname()[1]
        out = serve_report.serve(inv, start_port=taken)
    assert out["page_port"] > taken
    assert out["inspect_port"] > out["page_port"]


def test_stop_kills_recorded_pids(tmp_path, stubbed, monkeypatch):
    inv = tmp_path / "inv"
    inv.mkdir()
    out = serve_report.serve(inv, start_port=_free_port())
    killed = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(os, "getpgid", lambda pid: pid)
    serve_report.stop(inv)
    assert sorted(killed) == sorted(out["pids"])
    assert not (inv / "artefacts" / "report" / "servers.json").exists()
