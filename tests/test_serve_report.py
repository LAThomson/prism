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
    assert out["page_url"].endswith("/") and not out["page_url"].endswith("REPORT.html")
    assert out["page_url"].startswith(f"http://localhost:{out['page_port']}/")
    assert out["inspect_url"] == f"http://localhost:{out['inspect_port']}"
    assert len(out["pids"]) == 2
    written = json.loads((inv / "artefacts" / "report" / "servers.json").read_text())
    assert written["inspect_port"] == out["inspect_port"]
    assert written["page_port"] == out["page_port"]
    cmds = stubbed.calls
    assert "--page-server" in cmds[0]  # bound to loopback inside make_page_server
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


# --- the page server serves the page and nothing else ---------------------------


def test_page_server_command_is_the_allow_list_server(tmp_path, stubbed):
    inv = tmp_path / "inv"
    inv.mkdir()
    out = serve_report.serve(inv, start_port=_free_port())
    page_cmd = stubbed.calls[0]
    assert "http.server" not in page_cmd and "--directory" not in page_cmd
    assert "--page-server" in page_cmd and str(out["page_port"]) in page_cmd and str(inv) in page_cmd


def test_page_server_command_line_starts_the_allow_list_server(tmp_path):
    """The command serve() spawns really runs the allow-list server (no stub)."""
    import sys
    import urllib.error
    import urllib.request

    inv = tmp_path / "inv"
    inv.mkdir()
    (inv / "REPORT.html").write_text("<h1>page</h1>")
    (inv / "CONDITION_LABEL_MAP_iter1.json").write_text("{}")
    port = _free_port()
    script = os.path.join(os.path.dirname(serve_report.__file__), "serve_report.py")
    proc = subprocess.Popen([sys.executable, script, str(inv), "--page-server", "--port", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    try:
        assert serve_report._wait_for_port(port, timeout=30)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/REPORT.html", timeout=5) as resp:
            assert resp.status == 200
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/CONDITION_LABEL_MAP_iter1.json", timeout=5)
        assert exc.value.code == 404
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_page_server_serves_only_the_page_its_record_and_the_findings(tmp_path):
    """The investigation folder holds the label map, verdicts and transcripts by real id.

    Only the page, the findings report it links to and the server record the
    page reads are served; everything else is a 404, with no directory listing.
    """
    import http.client
    import threading

    inv = tmp_path / "inv"
    (inv / "artefacts" / "report").mkdir(parents=True)
    (inv / "iterations" / "01_round1").mkdir(parents=True)
    files = {
        "REPORT.html": "<h1>page</h1>",
        "FINDINGS-REPORT.md": "# Findings",
        "artefacts/report/servers.json": '{"inspect_port": 1}',
        "artefacts/report/digest.json": "{}",
        "CONDITION_LABEL_MAP_iter1.json": "{}",
        "iterations/01_round1/notes.txt": "x",
    }
    for rel, text in files.items():
        (inv / rel).write_text(text)

    server = serve_report.make_page_server(inv, 0)
    assert server.server_address[0] == "127.0.0.1"  # loopback only
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:

        def get(path: str, method: str = "GET") -> tuple[int, str, bytes]:
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            conn.request(method, path)
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            return resp.status, resp.getheader("Content-Type") or "", body

        assert get("/REPORT.html")[0] == 200 and get("/REPORT.html")[2] == b"<h1>page</h1>"
        status, ctype, body = get("/FINDINGS-REPORT.md")
        assert status == 200 and body == b"# Findings" and ctype.startswith("text/plain")
        assert get("/artefacts/report/servers.json?t=1")[0] == 200  # a cache-busting query is fine
        assert get("/REPORT.html", "HEAD")[0] == 200
        # The bare root is the page, so a forwarded port opens it without a path.
        assert get("/")[2] == b"<h1>page</h1>" and get("/?x=1")[0] == 200 and get("/", "HEAD")[0] == 200
        for path in ("/artefacts/", "/artefacts/report/", "/artefacts/report/digest.json",
                     "/CONDITION_LABEL_MAP_iter1.json", "/iterations/01_round1/notes.txt",
                     "/./REPORT.html", "/artefacts/report/../../CONDITION_LABEL_MAP_iter1.json"):  # fmt: skip
            assert get(path)[0] == 404, path
            assert get(path, "HEAD")[0] == 404, path
    finally:
        server.shutdown()
        server.server_close()
