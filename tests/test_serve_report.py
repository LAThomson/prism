"""Tests for scripts/serve_report.py, the report hub (Popen stubbed unless noted)."""

from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import threading
from datetime import datetime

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


@pytest.fixture(autouse=True)
def hub(tmp_path, monkeypatch):
    """Every test gets its own hub folder, never the real one."""
    path = tmp_path / "hub"
    monkeypatch.setenv("PRISM_REPORT_HUB", str(path))
    return path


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


def _inv(tmp_path, target="demos", name="run_a", title="Run A", dates="27–28 Oct 2026", start=None):
    """An investigation folder with a built page and one log, as a run leaves it.

    ``start`` is the exact run start a newer page records on its Dates item.
    """
    start_attr = f' data-start="{start}"' if start else ""
    inv = tmp_path / target / "investigations" / name
    (inv / "iterations" / "01_round1" / "logs" / "c_bbbb").mkdir(parents=True, exist_ok=True)
    (inv / "iterations" / "01_round1" / "logs" / "c_bbbb" / "x.eval").write_bytes(b"log")
    (inv / "artefacts" / "report").mkdir(parents=True, exist_ok=True)
    (inv / "artefacts" / "report" / "scratch.eval").write_bytes(b"not a run log")
    (inv / "REPORT.html").write_text(
        f"<html><head><title>{title}</title></head><body><div class=\"run-facts\"><span><b>Model</b> m/x</span>"
        f'<span{start_attr}><b>Dates</b> {dates}</span><span><b>Cost</b> <details class="cost-breakdown">'
        "<summary>$9.50</summary></details></span></div></body></html>"
    )
    (inv / "FINDINGS-REPORT.md").write_text("# Findings")
    (inv / "CONDITION_LABEL_MAP_iter1.json").write_text("{}")
    return inv


# --- the list of runs and the shared logs ------------------------------------------


def test_serve_lists_the_run_copies_its_logs_and_starts_one_hub(tmp_path, stubbed, hub):
    inv = _inv(tmp_path)
    out = serve_report.serve(inv, start_port=_free_port())
    assert out["slug"] == "demos-run_a"
    assert out["page_url"] == f"http://localhost:{out['page_port']}/demos-run_a/"
    assert out["hub_url"] == f"http://localhost:{out['page_port']}/"
    assert out["inspect_url"] == f"http://localhost:{out['inspect_port']}"
    assert json.loads((hub / "reports.json").read_text()) == {"demos-run_a": str(inv.resolve())}
    # The run's logs keep their place in the run under the run's own folder; build scratch stays out.
    assert (hub / "logs" / "demos-run_a" / "iterations" / "01_round1" / "logs" / "c_bbbb" / "x.eval").read_bytes() == b"log"
    assert not (hub / "logs" / "demos-run_a" / "artefacts").exists()
    page_cmd, inspect_cmd = stubbed.calls
    assert "--hub-server" in page_cmd and str(out["inspect_port"]) in page_cmd
    assert "inspect_ai" in inspect_cmd and "127.0.0.1" in inspect_cmd and str(hub / "logs") in inspect_cmd


def test_a_second_run_joins_the_running_hub(tmp_path, stubbed, monkeypatch):
    first = serve_report.serve(_inv(tmp_path), start_port=_free_port())
    monkeypatch.setattr(serve_report, "_port_open", lambda port: True)  # fake servers never bind
    second = serve_report.serve(_inv(tmp_path, name="run_b"), start_port=_free_port())
    assert len(stubbed.calls) == 2  # no new servers
    assert second["page_port"] == first["page_port"] and second["slug"] == "demos-run_b"
    # Serving the same run again keeps its slug.
    assert serve_report.serve(_inv(tmp_path), start_port=_free_port())["slug"] == "demos-run_a"


def test_same_name_in_another_folder_gets_its_own_slug(tmp_path, stubbed):
    a = serve_report.register(_inv(tmp_path, target="x-y", name="z").resolve())
    b = serve_report.register(_inv(tmp_path, target="x", name="y-z").resolve())
    assert (a, b) == ("x-y-z", "x-y-z-2")


def test_logs_already_copied_are_skipped(tmp_path):
    inv = _inv(tmp_path)
    assert serve_report.mirror_logs(inv, "s") == 1
    assert serve_report.mirror_logs(inv, "s") == 0


def test_hub_restarts_when_a_recorded_process_died(tmp_path, stubbed, monkeypatch):
    serve_report.serve(_inv(tmp_path), start_port=_free_port())
    monkeypatch.setattr(serve_report, "_pid_alive", lambda pid, start=None: False)
    monkeypatch.setattr(serve_report, "_port_open", lambda port: True)
    serve_report.serve(_inv(tmp_path), start_port=_free_port())
    assert len(stubbed.calls) == 4


def test_hub_skips_a_taken_port(tmp_path, stubbed):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        taken = s.getsockname()[1]
        out = serve_report.serve(_inv(tmp_path), start_port=taken)
    assert out["page_port"] > taken and out["inspect_port"] > out["page_port"]


def test_stop_kills_the_hub_and_keeps_the_list(tmp_path, stubbed, monkeypatch, hub):
    out = serve_report.serve(_inv(tmp_path), start_port=_free_port())
    killed = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(os, "getpgid", lambda pid: pid)
    assert serve_report.stop()
    assert sorted(killed) == sorted(out["pids"])
    assert not (hub / "hub.json").exists() and (hub / "reports.json").exists()


# --- the hub's page server -----------------------------------------------------------


def _get(port: int, path: str, method: str = "GET") -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path)
    resp = conn.getresponse()
    body = resp.read()
    conn.close()
    return resp.status, {k.lower(): v for k, v in resp.getheaders()}, body


def test_hub_serves_the_index_and_each_runs_page_and_nothing_else(tmp_path):
    """Run folders hold the label map, verdicts and transcripts by real id: none of it is served."""
    old = _inv(tmp_path, name="old", title="Older run")
    new = _inv(tmp_path, name="new", title="Newer & better")
    os.utime(old / "REPORT.html", (1_000_000_000, 1_000_000_000))
    gone = _inv(tmp_path, name="gone")
    for inv in (old, new, gone):
        serve_report.register(inv.resolve())
    (gone / "REPORT.html").unlink()

    server = serve_report.make_hub_server(0, 4321)
    assert server.server_address[0] == "127.0.0.1"  # loopback only
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # Index: newest first, with model, dates and cost read from each page; a run without a page is left out.
        status, _, body = _get(port, "/")
        index = body.decode()
        assert status == 200 and index.index("Newer &amp; better") < index.index("Older run")
        assert "m/x · run 27–28 Oct 2026 · $9.50" in index and "demos-gone" not in index
        # Each run's page, findings and server record; the record places its logs in the shared viewer.
        assert _get(port, "/demos-new")[0] == 301 and _get(port, "/demos-new")[1]["location"] == "/demos-new/"
        assert b"Newer &amp; better" not in _get(port, "/demos-new/")[2] and b"<title>Newer & better" in _get(port, "/demos-new/")[2]
        assert _get(port, "/demos-new/FINDINGS-REPORT.md")[2] == b"# Findings"
        rec = json.loads(_get(port, "/demos-new/artefacts/report/servers.json?t=1")[2])
        assert rec == {"inspect_port": 4321, "log_prefix": "demos-new/"}
        assert _get(port, "/demos-new/", "HEAD")[0] == 200
        for path in ("/demos-new/CONDITION_LABEL_MAP_iter1.json", "/demos-new/artefacts/", "/demos-new/iterations/",
                     "/demos-new/../demos-old/", "/demos-gone/", "/nope/", "/demos-new/./FINDINGS-REPORT.md"):  # fmt: skip
            assert _get(port, path)[0] == 404, path
            assert _get(port, path, "HEAD")[0] == 404, path
        # A run listed while the hub is up appears without a restart.
        serve_report.register(_inv(tmp_path, name="later", title="Later").resolve())
        assert b"Later" in _get(port, "/")[2]
    finally:
        server.shutdown()
        server.server_close()


def test_index_marks_each_run_as_science_of_evals_or_model_forensics(tmp_path):
    """A stripe class per run from its folder layout; a layout that shows neither gets none."""
    mf = _inv(tmp_path, name="mf_run", title="MF run")  # rounds under iterations/
    soe = _inv(tmp_path, name="soe_run", title="SoE run")
    (soe / "iterations").rename(soe / "iter_01")  # a science-of-evals round
    odd = _inv(tmp_path, name="odd_run", title="Odd run")
    (odd / "iterations").rename(odd / "rounds")

    assert [serve_report.run_kind(p) for p in (mf, soe, odd)] == ["mf", "soe", None]
    index = serve_report._index_html({p.name: str(p) for p in (mf, soe, odd)})
    # Named as the report page's own label names each kind.
    assert '<li class="mf" title="Model Forensics"><a href="/mf_run/">MF run</a>' in index
    assert '<li class="soe" title="Science of Evals"><a href="/soe_run/">SoE run</a>' in index
    assert '<span class="soe">Science of Evals</span><span class="mf">Model Forensics</span>' in index
    assert '<li><a href="/odd_run/">Odd run</a>' in index


def test_index_orders_runs_by_when_they_started_not_when_their_page_was_built(tmp_path):
    """Exact starts where the page records them, the Dates text's first day otherwise, build time last."""
    # Built most recently, but the oldest run: a backfilled page must not jump to the top.
    backfill = _inv(tmp_path, name="backfill", title="Backfilled", dates="2 Sep 2026", start="2026-09-02T09:00:00+00:00")
    # Two runs on one day, told apart by their exact start.
    morning = _inv(tmp_path, name="morning", title="Morning", dates="10 Nov 2026", start="2026-11-10T08:00:00+00:00")
    evening = _inv(tmp_path, name="evening", title="Evening", dates="10 Nov 2026", start="2026-11-10T19:30:00+00:00")
    # An older page with only the Dates text, spanning months: ordered by its first day.
    span = _inv(tmp_path, name="span", title="Spanning", dates="28 Oct 2026 – 2 Nov 2026")
    for i, inv in enumerate((morning, evening, span)):
        os.utime(inv / "REPORT.html", (1_000_000_000 + i, 1_000_000_000 + i))

    assert serve_report.run_started(serve_report.page_facts(span / "REPORT.html")) == pytest.approx(
        datetime(2026, 10, 28).timestamp()
    )
    assert serve_report.run_started({"dates": "8–9 Nov 2026"}) == datetime(2026, 11, 8).timestamp()
    assert serve_report.run_started({"dates": "", "start": ""}) is None
    index = serve_report._index_html({p.name: str(p) for p in (backfill, morning, evening, span)})
    order = [index.index(f">{t}</a>") for t in ("Evening", "Morning", "Spanning", "Backfilled")]
    assert order == sorted(order)
    assert "most recent run first" in index


def test_index_heads_each_month_of_runs(tmp_path):
    """One header per month a run started in, newest first, each over its own runs."""
    runs = [
        _inv(tmp_path, name="dec", title="December run", dates="1 Dec 2026"),
        _inv(tmp_path, name="nov_late", title="Late November", dates="30 Nov 2026"),
        _inv(tmp_path, name="nov_early", title="Early November", dates="8–9 Nov 2026"),
        _inv(tmp_path, name="oct", title="October run", dates="28 Oct 2026 – 2 Nov 2026"),
    ]
    index = serve_report._index_html({p.name: str(p) for p in runs})
    marks = [index.index(s) for s in (
        ">December 2026</h2>", ">December run</a>",
        ">November 2026</h2>", ">Late November</a>", ">Early November</a>",
        ">October 2026</h2>", ">October run</a>",
    )]
    assert marks == sorted(marks)
    assert index.count("</h2>") == 3 and index.count('<ol class="runs">') == 3


def test_index_reads_the_facts_file_the_build_wrote_and_the_page_only_without_one(tmp_path):
    """The build's facts file wins; a page with none, or a newer page than its facts, is read itself."""
    inv = _inv(tmp_path, title="From the page")
    page, facts_file = inv / "REPORT.html", inv / "artefacts" / "report" / "report_facts.json"
    from_page = serve_report.page_facts(page)
    assert from_page == {"title": "From the page", "model": "m/x", "dates": "27–28 Oct 2026", "cost": "$9.50", "start": ""}

    # Written after the page, as the build writes it: read instead of the page.
    facts = {"title": "From the file", "model": "m/y", "dates": "1 Nov 2026", "cost": "$1.00",
             "start": "2026-11-01T09:00:00+00:00"}  # fmt: skip
    facts_file.write_text(json.dumps(facts))
    os.utime(page, (1_000_000_000, 1_000_000_000))
    assert serve_report.page_facts(page) == facts
    assert ">From the file</a>" in serve_report._index_html({inv.name: str(inv)})

    # A facts file older than its page was left by an earlier build: the page is read.
    os.utime(facts_file, (900_000_000, 900_000_000))
    assert serve_report.page_facts(page) == from_page
    # So is a damaged one.
    facts_file.write_text("{not json")
    assert serve_report.page_facts(page) == from_page


def test_report_page_links_back_to_the_hub_only_when_the_hub_serves_it():
    """The page's back link starts hidden; only the hub, serving the page, shows it.

    Under the hub the page sits at /<slug>/, so "../" is the list of reports; opened as a
    file, "../" would be a bare folder, so the link must stay hidden there.
    """
    page = os.path.join(os.path.dirname(serve_report.__file__), "..", "templates", "report", "page.html")
    with open(page, encoding="utf-8") as f:
        html = f.read()
    assert '<nav class="hub-back" hidden><a href="../">' in html
    # No second way to reveal it: the page's script leaves it alone.
    assert 'removeAttribute("hidden")' not in html
    # The hub's markers match the shell, so the hub can serve the link already shown
    assert serve_report.HIDDEN_BACK_LINK.decode() in html


def test_hub_serves_the_page_with_its_back_link_already_shown(tmp_path):
    """No wait for the page's script: the link arrives visible, with everything else."""
    inv = _inv(tmp_path, name="run_a")
    page = (inv / "REPORT.html").read_text()
    (inv / "REPORT.html").write_text(page.replace("<body>", '<body><nav class="hub-back" hidden><a href="../">&larr; All reports</a></nav>'))
    serve_report.register(inv.resolve())
    server = serve_report.make_hub_server(0, 4321)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        body = _get(server.server_address[1], "/demos-run_a/")[2].decode()
        assert '<nav class="hub-back"><a href="../">' in body and "hub-back\" hidden" not in body
    finally:
        server.shutdown()
        server.server_close()


def test_hub_command_line_starts_the_allow_list_server(tmp_path):
    """The command ensure_hub() spawns really runs the hub server (no stub)."""
    import sys

    serve_report.register(_inv(tmp_path).resolve())
    port = _free_port()
    script = os.path.join(os.path.dirname(serve_report.__file__), "serve_report.py")
    proc = subprocess.Popen([sys.executable, script, "--hub-server", "--port", str(port), "--inspect-port", "1"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    try:
        assert serve_report._wait_for_port(port, timeout=30)
        assert _get(port, "/demos-run_a/")[0] == 200
        assert _get(port, "/demos-run_a/CONDITION_LABEL_MAP_iter1.json")[0] == 404
    finally:
        proc.terminate()
        proc.wait(timeout=10)
