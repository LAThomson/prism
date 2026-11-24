"""Serve an investigation's REPORT.html and its Inspect log viewer.

The report's "Open in Inspect" buttons link to an ``inspect view`` server for
the run's logs; the page reads that server's port from
``artefacts/report/servers.json`` at load time. This script starts both
servers (detached, loopback only, like ``launch_subagent.py`` detaches its
supervisor), records them in ``servers.json`` and prints the links to hand to
the user. A user on a remote machine reaches them through port forwarding.

The page server hands out three files only: ``REPORT.html``,
``FINDINGS-REPORT.md`` (which the page's footer links to) and
``artefacts/report/servers.json``, with the bare root ``/`` serving the page
so a forwarded port opens it directly. Everything else in the investigation
folder (the label map, the verdict records, transcripts filed by real
condition id) is a 404, and no folder is ever listed.

Usage
-----
    uv run python scripts/serve_report.py investigations/<name>
    uv run python scripts/serve_report.py investigations/<name> --stop

Re-running while both servers are alive reuses them. A record whose process
died or whose port closed (host restart, a killed server) is discarded and the
servers are started afresh, on whichever ports are free.

Output files: ``<investigation>/artefacts/report/servers.json`` and
``server_page.log`` / ``server_inspect.log`` beside it.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import time
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from launch_subagent import _pid_alive, _pid_start_time

HOST = "127.0.0.1"
DEFAULT_PORT = 8765

# The only paths the page server serves, relative to the investigation folder:
# the page, the full markdown record its footer links to, and the server record
# the page reads for the Inspect port.
PAGE_FILES = ("REPORT.html", "FINDINGS-REPORT.md", "artefacts/report/servers.json")


class _PageHandler(SimpleHTTPRequestHandler):
    """Serves ``PAGE_FILES`` from the investigation folder; 404 for anything else.

    The folder also holds the label map, the verdict records and transcripts
    filed by real condition id, so the paths are matched exactly (no ``..``,
    no ``./``) and no folder is listed.
    """

    # Markdown as plain text, so the browser shows the findings report rather
    # than downloading it.
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".md": "text/plain; charset=utf-8"}

    def _allowed(self) -> bool:
        """Whether the request names one of ``PAGE_FILES`` exactly (a query string is ignored).

        The bare root is the page itself, so a forwarded port opens the
        report without a path: ``/`` is served as ``/REPORT.html``.
        """
        parts = urllib.parse.urlsplit(self.path)
        rel = urllib.parse.unquote(parts.path)
        if rel == "/":
            self.path = "/REPORT.html" + (f"?{parts.query}" if parts.query else "")
            return True
        return rel.startswith("/") and rel[1:] in PAGE_FILES

    def do_GET(self) -> None:  # noqa: N802 - the http.server method name
        if not self._allowed():
            self.send_error(404)
            return
        super().do_GET()

    def do_HEAD(self) -> None:  # noqa: N802 - the http.server method name
        if not self._allowed():
            self.send_error(404)
            return
        super().do_HEAD()

    def list_directory(self, path):
        """Never list a folder (unreachable while every allowed path is a file)."""
        self.send_error(404)
        return None


def make_page_server(inv: Path, port: int) -> ThreadingHTTPServer:
    """The allow-list page server for one investigation, bound to loopback.

    Parameters
    ----------
    inv : Path
        The investigation folder.
    port : int
        TCP port; 0 picks a free one (the tests).

    Returns
    -------
    ThreadingHTTPServer
        Bound but not yet serving; call ``serve_forever``.
    """
    handler = functools.partial(_PageHandler, directory=str(Path(inv).resolve()))
    return ThreadingHTTPServer((HOST, port), handler)


def _port_open(port: int) -> bool:
    """Whether something accepts connections on ``127.0.0.1:port``.

    Parameters
    ----------
    port : int
        TCP port.

    Returns
    -------
    bool
        True if a connection succeeds.
    """
    try:
        with socket.create_connection((HOST, port), timeout=0.5):
            return True
    except OSError:
        return False


def _port_free(port: int) -> bool:
    """Whether ``port`` can be bound on loopback right now.

    Parameters
    ----------
    port : int
        TCP port.

    Returns
    -------
    bool
        True if binding succeeds.
    """
    with socket.socket() as s:
        try:
            s.bind((HOST, port))
        except OSError:
            return False
        return True


def _next_free_port(start: int, avoid: set[int]) -> int:
    """First free port at or above ``start`` that is not in ``avoid``.

    Parameters
    ----------
    start : int
        Where to begin scanning.
    avoid : set[int]
        Ports already claimed by this call (so the two servers differ).

    Returns
    -------
    int
        A bindable port.
    """
    for port in range(start, start + 200):
        if port not in avoid and _port_free(port):
            return port
    raise SystemExit(f"No free port in {start}..{start + 199}")


def _wait_for_port(port: int, timeout: float = 30.0) -> bool:
    """Poll until ``port`` accepts connections or ``timeout`` seconds pass.

    Parameters
    ----------
    port : int
        TCP port.
    timeout : float
        Seconds to wait (Inspect imports slowly, hence the generous default).

    Returns
    -------
    bool
        Whether the port opened in time.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _port_open(port):
            return True
        time.sleep(0.2)
    return False


def _urls(page_port: int, inspect_port: int) -> dict[str, str]:
    """The two links handed to the user ("localhost" so forwarded ports work)."""
    return {
        "page_url": f"http://localhost:{page_port}/",
        "inspect_url": f"http://localhost:{inspect_port}",
    }


def _record_path(inv: Path) -> Path:
    """Where the server record lives, which the report page also reads."""
    return inv / "artefacts" / "report" / "servers.json"


def _read_record(inv: Path) -> dict[str, Any] | None:
    """The recorded servers, or None when absent or unreadable."""
    try:
        rec = json.loads(_record_path(inv).read_text())
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def _record_live(rec: dict[str, Any]) -> bool:
    """Whether both recorded processes are the originals and both ports answer."""
    try:
        pids, starts = rec["pids"], rec.get("pid_starts") or [None, None]
        ports = (rec["page_port"], rec["inspect_port"])
        return (
            len(pids) == 2
            and all(_pid_alive(p, s) for p, s in zip(pids, starts))
            and all(_port_open(p) for p in ports)
        )
    except (KeyError, TypeError):
        return False


def _kill_recorded(rec: dict[str, Any]) -> None:
    """SIGTERM each recorded process group that is still the original process.

    Each server is its own session leader (``start_new_session``), so its pid
    is its group id and killing the group also takes any children. The start
    time guards against signalling an unrelated process that reused the pid.

    Parameters
    ----------
    rec : dict
        A ``servers.json`` record.

    Returns
    -------
    None
    """
    starts = rec.get("pid_starts") or [None] * len(rec.get("pids", []))
    for pid, start in zip(rec.get("pids", []), starts):
        if not _pid_alive(pid, start):
            continue
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass


def _spawn(cmd: list[str], log: Path) -> subprocess.Popen:
    """Start a server detached from this process, output to ``log``.

    Parameters
    ----------
    cmd : list[str]
        Command line.
    log : Path
        File receiving stdout and stderr.

    Returns
    -------
    subprocess.Popen
        The child handle (only its pid is used).
    """
    with open(log, "ab") as out:
        return subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # survives the caller's teardown
        )


def serve(inv: Path, *, start_port: int = DEFAULT_PORT) -> dict[str, Any]:
    """Start (or reuse) the report and Inspect servers for an investigation.

    Parameters
    ----------
    inv : Path
        The investigation folder (contains ``REPORT.html`` and the logs).
    start_port : int
        First port tried; the page server takes the first free port at or
        above it and the Inspect viewer the next free one after that.

    Returns
    -------
    dict
        ``page_url``, ``inspect_url``, ``page_port``, ``inspect_port``,
        ``pids`` (also written, with start times, to ``servers.json``).
    """
    inv = Path(inv).resolve()
    rec = _read_record(inv)
    if rec is not None:
        if _record_live(rec):
            return {k: rec[k] for k in ("page_url", "inspect_url", "page_port", "inspect_port", "pids")}
        # Stale: stop any half-alive survivor so its port frees up.
        _kill_recorded(rec)

    report_dir = inv / "artefacts" / "report"
    report_dir.mkdir(parents=True, exist_ok=True)
    page_port = _next_free_port(start_port, set())
    inspect_port = _next_free_port(page_port + 1, {page_port})

    # Loopback only: the report and raw transcripts must not be exposed on the
    # network; remote users reach them through port forwarding. The page
    # server is this script's own allow-list server (see make_page_server),
    # never a plain file server over the whole investigation folder.
    page_cmd = [sys.executable, os.path.abspath(__file__), str(inv), "--page-server", "--port", str(page_port)]
    inspect_cmd = [
        sys.executable, "-m", "inspect_ai", "view", "start",
        "--log-dir", str(inv), "--recursive",  # logs sit in iterations/*/logs/*
        "--host", HOST, "--port", str(inspect_port),
    ]  # fmt: skip
    procs = [
        _spawn(page_cmd, report_dir / "server_page.log"),
        _spawn(inspect_cmd, report_dir / "server_inspect.log"),
    ]
    pids = [p.pid for p in procs]

    for port, name in ((page_port, "page"), (inspect_port, "inspect")):
        if not _wait_for_port(port):
            _kill_recorded({"pids": pids, "pid_starts": [_pid_start_time(p) for p in pids]})
            raise SystemExit(f"{name} server did not open port {port}; see {report_dir}/server_{name}.log")

    out = {**_urls(page_port, inspect_port), "page_port": page_port, "inspect_port": inspect_port, "pids": pids}
    _record_path(inv).write_text(json.dumps({**out, "pid_starts": [_pid_start_time(p) for p in pids]}, indent=2))
    return out


def stop(inv: Path) -> bool:
    """Stop the recorded servers and delete ``servers.json``.

    Parameters
    ----------
    inv : Path
        The investigation folder.

    Returns
    -------
    bool
        Whether a record existed.
    """
    inv = Path(inv).resolve()
    rec = _read_record(inv)
    if rec is None:
        return False
    _kill_recorded(rec)
    _record_path(inv).unlink(missing_ok=True)
    return True


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Parameters
    ----------
    argv : list[str] | None
        Arguments; defaults to ``sys.argv[1:]``.

    Returns
    -------
    int
        Process exit code.
    """
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("investigation", type=Path)
    ap.add_argument("--stop", action="store_true", help="stop the recorded servers")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="first port to try")
    # Internal: how serve() starts the detached page server on --port.
    ap.add_argument("--page-server", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.page_server:
        make_page_server(args.investigation, args.port).serve_forever()
        return 0
    if args.stop:
        print("Stopped." if stop(args.investigation) else "No servers recorded.")
        return 0
    if not (args.investigation / "REPORT.html").exists():
        print(f"Note: {args.investigation}/REPORT.html does not exist yet.", file=sys.stderr)
    out = serve(args.investigation, start_port=args.port)
    print(f"Report: {out['page_url']}")
    print(f"Transcripts: {out['inspect_url']}")
    print(f"Restart or stop: uv run python scripts/serve_report.py {shlex.quote(str(args.investigation))} [--stop]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
