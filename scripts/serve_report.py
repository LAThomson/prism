"""Serve every finished run's report page from one hub, with one Inspect viewer.

One hub per machine: a page server on port 8765 (or the first free port above
it) whose root is an index of every run that has served its page, most
recent run first, with each report at ``/<run>/``; and one ``inspect view`` server next
to it for the "Open in Inspect" buttons on every page. Both are detached and
bound to loopback (like ``launch_subagent.py`` detaches its supervisor); a
user on a remote machine reaches them through port forwarding.

Running this script on an investigation adds the run to the hub's list,
copies its Inspect logs into the hub's log folder (the one folder the shared
viewer reads; Inspect neither follows symlinked folders nor can hard links
cross the container's mounts), starts the hub if it isn't running, and prints
the run's link, the index link and a restart command.

The page server hands out, for each listed run, three files only: the page
(``/<run>/``), its ``FINDINGS-REPORT.md`` (which the page's footer links to),
and ``/<run>/artefacts/report/servers.json``, written on the fly with the
viewer's port and the run's place in the shared log folder, which the page
reads at load time. Everything else (the label map, the verdict records,
transcripts filed by real condition id) is a 404, and no folder is listed.

Usage
-----
    uv run python scripts/serve_report.py investigations/<name>
    uv run python scripts/serve_report.py --stop

Re-running while both servers are alive reuses them. A record whose process
died or whose port closed (host restart, a killed server) is discarded and the
servers are started afresh, on whichever ports are free. ``--stop`` stops the
hub; the list of runs is kept for the next start.

Files, in the hub folder (``~/.prism/report-hub``, or ``$PRISM_REPORT_HUB``):
``reports.json`` (the runs), ``hub.json`` (the servers), ``logs/<run>/``
(the copied logs), and ``server_page.log`` / ``server_inspect.log``.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from _report_page import FACTS_PATH, RUN_KINDS, page_facts_from_html
from launch_subagent import _pid_alive, _pid_start_time

HOST = "127.0.0.1"
DEFAULT_PORT = 8765

# The files a run's page may fetch, relative to its investigation folder; the
# server record is written on the fly rather than read from disk.
RECORD_PATH = "artefacts/report/servers.json"
PAGE_FILES = ("FINDINGS-REPORT.md",)

# The report page's back link to the hub's list, as the page shell writes it
# (hidden) and as the hub serves it (shown)
HIDDEN_BACK_LINK = b'<nav class="hub-back" hidden>'
SHOWN_BACK_LINK = b'<nav class="hub-back">'


def hub_dir() -> Path:
    """The hub's folder: ``$PRISM_REPORT_HUB``, else ``~/.prism/report-hub``.

    Returns
    -------
    Path
        The folder (not created here).
    """
    return Path(os.environ.get("PRISM_REPORT_HUB") or Path.home() / ".prism" / "report-hub")


# --- the list of runs ------------------------------------------------------------


def _write_json(path: Path, data: Any) -> None:
    """Write JSON whole then rename, so a reader never sees half a file.

    Parameters
    ----------
    path : Path
        Destination.
    data : Any
        JSON-serialisable value.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


def read_registry() -> dict[str, str]:
    """The listed runs.

    Returns
    -------
    dict[str, str]
        Run slug to absolute investigation folder, e.g.
        ``{"mf-demos-tampering_concealment": "/workspaces/mf-demos/investigations/tampering_concealment"}``.
        Empty when the list is absent or unreadable.
    """
    try:
        data = json.loads((hub_dir() / "reports.json").read_text())
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def register(inv: Path) -> str:
    """Add a run to the hub's list (or find it there) and return its slug.

    The slug names the run in its link: the target folder and the
    investigation (``investigations/<name>`` inside ``<target>``), made URL
    safe, with ``-2``, ``-3``... when another folder already has it.

    Parameters
    ----------
    inv : Path
        The investigation folder, resolved.

    Returns
    -------
    str
        The run's slug, e.g. ``mf-demos-tampering_concealment``.
    """
    reg = read_registry()
    for slug, path in reg.items():
        if path == str(inv):
            return slug
    base = re.sub(r"[^A-Za-z0-9_.-]+", "-", f"{inv.parent.parent.name}-{inv.name}").strip("-.") or "run"
    slug, n = base, 1
    while slug in reg:
        n += 1
        slug = f"{base}-{n}"
    reg[slug] = str(inv)
    _write_json(hub_dir() / "reports.json", reg)
    return slug


def mirror_logs(inv: Path, slug: str) -> int:
    """Copy a run's Inspect logs into the shared viewer's folder.

    Logs keep their path relative to the investigation, under ``logs/<slug>/``,
    so a page's link (``#/logs/<path in the run>/...``) only needs the slug
    put in front. A log already copied with the same size and time is skipped.

    Parameters
    ----------
    inv : Path
        The investigation folder.
    slug : str
        The run's slug.

    Returns
    -------
    int
        How many logs were copied this time.
    """
    dest_root = hub_dir() / "logs" / slug
    copied = 0
    for src in sorted(inv.rglob("*.eval")):
        rel = src.relative_to(inv)
        if rel.parts[0] == "artefacts":  # the build's own scratch, never a run log
            continue
        dest = dest_root / rel
        st = src.stat()
        if dest.exists() and dest.stat().st_size == st.st_size and int(dest.stat().st_mtime) == int(st.st_mtime):
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        copied += 1
    return copied


# --- what the index shows for each run ---------------------------------------------


def page_facts(page: Path) -> dict[str, str]:
    """Title, model, dates and cost of a built page, from the facts file the build wrote.

    Parameters
    ----------
    page : Path
        A ``REPORT.html``.

    Returns
    -------
    dict[str, str]
        ``title``, ``model``, ``dates``, ``cost`` and ``start`` (the run's
        first log's ISO timestamp, written by pages built since it was added)
        (each ``""`` when absent).
    """
    facts_file = page.parent / FACTS_PATH
    try:
        # The build writes the facts just after the page, so a facts file
        # older than the page belongs to an earlier build (the page was then
        # rebuilt by a scaffold from before the file existed) and is not used.
        if facts_file.stat().st_mtime >= page.stat().st_mtime:
            facts = json.loads(facts_file.read_text(encoding="utf-8"))
            if isinstance(facts, dict):
                return {k: str(facts.get(k) or "") for k in ("title", "model", "dates", "cost", "start")}
    except (OSError, ValueError):
        pass  # no facts file (or a damaged one): read the page instead
    # Fallback for a page built before the facts file existed: the same facts,
    # read from the page's <title> and its run-facts line.
    return page_facts_from_html(page.read_text(encoding="utf-8", errors="replace"))


def run_started(facts: dict[str, str]) -> float | None:
    """When a run started, as a POSIX timestamp, for ordering the index.

    Uses the page's exact start when it has one; an older page gives only the
    day, read from the start of its Dates text ("27–28 Oct 2026" -> 27 Oct).

    Parameters
    ----------
    facts : dict[str, str]
        `page_facts` of the run's page.

    Returns
    -------
    float | None
        Seconds since the epoch; None when the page has no dates.
    """
    if facts.get("start"):
        try:
            return datetime.fromisoformat(facts["start"]).timestamp()
        except ValueError:
            pass
    # "27 Oct 2026", "27–28 Oct 2026" or "27 Oct 2026 – 2 Nov 2026": the first
    # day number, with the first month and year after it.
    m = re.match(r"(\d{1,2})[^A-Za-z]*?([A-Z][a-z]{2}) (\d{4})", facts.get("dates", ""))
    if not m:
        return None
    try:
        return datetime.strptime(" ".join(m.groups()), "%d %b %Y").timestamp()
    except ValueError:
        return None


def run_kind(inv: Path) -> str | None:
    """Which pipeline produced a run, from its folder layout.

    The same rule the report builder uses (``_report_data.round_folders``),
    kept here so the hub never imports the builder's numerical stack.

    Parameters
    ----------
    inv : Path
        The investigation folder.

    Returns
    -------
    str | None
        The kind's colour class from ``RUN_KINDS``: ``"mf"`` (model
        forensics: rounds under ``iterations/``), ``"soe"`` (science of
        evals: top-level ``iter_NN/`` rounds), or None when the layout shows
        neither.
    """
    if (inv / "iterations").is_dir():
        return RUN_KINDS["forensics"][0]
    if any(p.is_dir() and re.fullmatch(r"iter_\d+", p.name) for p in inv.glob("iter_*")):
        return RUN_KINDS["science-of-evals"][0]
    return None


# Each kind's name by its colour class, as the report page's label names it
# (the colours are the architecture diagrams'), e.g. "mf" -> "Model Forensics".
KIND_NAMES = dict(RUN_KINDS.values())


def _index_html(reg: dict[str, str]) -> str:
    """The hub's front page: every listed run with a page, most recent run first.

    Runs are ordered by when they started (from their logs, as the page
    records it), not when their page was built, so rebuilding an old run's
    page doesn't lift it to the top. A page with no dates falls back to
    its build time. A header for each month splits up a long list.

    Parameters
    ----------
    reg : dict[str, str]
        Slug to investigation folder.

    Returns
    -------
    str
        A whole HTML page. Runs whose page is missing (deleted, or not built
        yet) are left out.
    """
    rows = []
    for slug, inv in reg.items():
        page = Path(inv) / "REPORT.html"
        if page.is_file():
            facts = page_facts(page)
            mtime = page.stat().st_mtime
            started = run_started(facts)
            rows.append((mtime if started is None else started, mtime, slug, Path(inv), facts))
    rows.sort(key=lambda r: r[:3], reverse=True)

    # --- One list per month the runs started in, under its own header ---
    # Rows are already newest first, so each month's runs arrive together
    months: list[tuple[str, list[str]]] = []
    for when, mtime, slug, inv, f in rows:
        month = datetime.fromtimestamp(when).strftime("%B %Y")  # e.g. "November 2026"
        if not months or months[-1][0] != month:
            months.append((month, []))
        items = months[-1][1]
        built = datetime.fromtimestamp(mtime).strftime("%-d %b %Y")
        meta = " · ".join(x for x in (f["model"], f["dates"] and f"run {f['dates']}", f["cost"]) if x)
        kind = run_kind(inv)
        # The stripe gives the kind at a glance; the title attribute names it on hover
        attrs = f' class="{kind}" title="{KIND_NAMES[kind]}"' if kind else ""
        items.append(
            f'<li{attrs}><a href="/{urllib.parse.quote(slug)}/">{html.escape(f["title"] or inv.name)}</a>'
            f'<span class="meta">{html.escape(meta)}</span>'
            f'<span class="where">{html.escape(f"{inv.parent.parent.name}/investigations/{inv.name}")} · page built {built}</span></li>'
        )
    body = "".join(
        f'<h2>{html.escape(month)}</h2><ol class="runs">{"".join(items)}</ol>' for month, items in months
    ) or '<p class="empty">No report pages yet.</p>'
    legend = "".join(f'<span class="{c}">{html.escape(KIND_NAMES[c])}</span>' for c in ("soe", "mf"))
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Prism reports</title>
<style>
:root {{ --paper: #fafbfc; --card: #ffffff; --ink: #1a1e26; --ink-3: #7a8191; --rule: #e1e4ea; --accent: #2563c9;
  --soe: #c4ad80; --mf: #8297cf; color-scheme: light; }}
@media (prefers-color-scheme: dark) {{ :root {{ --paper: #14171c; --card: #1b1f26; --ink: #e9ecf1; --ink-3: #848c9a; --rule: #2c323c; --accent: #6aa3f0;
  --soe: #b39c6e; --mf: #7489c4; color-scheme: dark; }} }}
body {{ margin: 0; background: var(--paper); color: var(--ink); font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }}
main {{ max-width: 900px; margin: 0 auto; padding: 28px 16px 64px; }}
h1 {{ font-size: 1.5rem; margin: 0 0 4px; }}
.sub {{ color: var(--ink-3); font-size: 0.9rem; margin: 0 0 20px; }}
h2 {{ font-size: 0.95rem; font-weight: 600; color: var(--ink-3); margin: 26px 0 10px; padding-bottom: 4px; border-bottom: 1px solid var(--rule); }}
h2:first-of-type {{ margin-top: 0; }}
.runs {{ list-style: none; margin: 0; padding: 0; display: grid; gap: 10px; }}
.runs li {{ background: var(--card); border: 1px solid var(--rule); border-radius: 8px; padding: 12px 16px; display: grid; gap: 2px; }}
/* A stripe down the left in the run's colour: sand for science of evals, blue for model forensics */
.runs li.soe {{ border-left: 6px solid var(--soe); }}
.runs li.mf {{ border-left: 6px solid var(--mf); }}
.legend {{ display: inline-flex; gap: 14px; margin-left: 6px; }}
.legend span::before {{ content: ""; display: inline-block; width: 5px; height: 0.9em; margin-right: 5px; vertical-align: -0.1em; border-radius: 1px; }}
.legend .soe::before {{ background: var(--soe); }}
.legend .mf::before {{ background: var(--mf); }}
.runs a {{ color: var(--ink); font-weight: 600; text-decoration: none; }}
.runs a:hover {{ color: var(--accent); text-decoration: underline; }}
.meta {{ font-size: 0.88rem; }}
.where, .empty {{ font-size: 0.8rem; color: var(--ink-3); overflow-wrap: anywhere; }}
</style></head>
<body><main><h1>Prism reports</h1><p class="sub">Every run that has served its report page on this machine, most recent run first.<span class="legend">{legend}</span></p>{body}</main></body></html>
"""


# --- the hub's page server ----------------------------------------------------------


class _HubHandler(BaseHTTPRequestHandler):
    """The index, and each listed run's page, findings and server record; 404 otherwise.

    The list is re-read on every request, so a run served while the hub is up
    appears without a restart. Paths are matched exactly against the list and
    ``PAGE_FILES`` (no ``..``, no ``./``), and no folder is ever listed.
    """

    inspect_port = 0  # set on the server's handler class at start

    def _route(self) -> tuple[int, bytes, str, dict[str, str]]:
        """Resolve the request to what the server sends back.

        Only the index, each listed run's page, its ``FINDINGS-REPORT.md``
        and its on-the-fly server record are served; everything else is 404.

        Returns
        -------
        tuple[int, bytes, str, dict[str, str]]
            (status, body, content type, extra headers), e.g. a 301 with a
            ``Location`` header for ``/<run>`` without its slash.
        """
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        reg = read_registry()
        if path == "/":
            return 200, _index_html(reg).encode(), "text/html; charset=utf-8", {}
        slug, _, rest = path[1:].partition("/")
        inv = reg.get(slug)
        if inv is None:
            return 404, b"Not found", "text/plain; charset=utf-8", {}
        inv_path = Path(inv)
        # "/<run>" -> "/<run>/", so the page's relative links resolve inside it.
        if not path[1:].count("/"):
            return 301, b"", "text/plain; charset=utf-8", {"Location": f"/{urllib.parse.quote(slug)}/"}
        if rest == "" and (inv_path / "REPORT.html").is_file():
            # The back link starts hidden (opened as a file, "../" leads
            # nowhere); served here, under the list it leads back to, it is
            # shown. This is the only place it is revealed.
            page = (inv_path / "REPORT.html").read_bytes().replace(HIDDEN_BACK_LINK, SHOWN_BACK_LINK, 1)
            return 200, page, "text/html; charset=utf-8", {}
        if rest == RECORD_PATH:
            # Where this run's logs sit in the shared viewer's folder.
            rec = {"inspect_port": type(self).inspect_port, "log_prefix": f"{slug}/"}
            return 200, json.dumps(rec).encode(), "application/json", {}
        if rest in PAGE_FILES and (inv_path / rest).is_file():
            # Markdown as plain text, so the browser shows it rather than downloading it.
            return 200, (inv_path / rest).read_bytes(), "text/plain; charset=utf-8", {}
        return 404, b"Not found", "text/plain; charset=utf-8", {}

    def _respond(self, with_body: bool) -> None:
        """Send the routed response, never cached by the browser.

        Parameters
        ----------
        with_body : bool
            False for a HEAD request: headers only.

        Returns
        -------
        None
        """
        status, body, ctype, headers = self._route()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if with_body:
            self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - the http.server method name
        self._respond(True)

    def do_HEAD(self) -> None:  # noqa: N802 - the http.server method name
        self._respond(False)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - http.server's name
        """Requests go to the server log file, one line each."""
        sys.stderr.write(f"{self.address_string()} {format % args}\n")


def make_hub_server(port: int, inspect_port: int) -> ThreadingHTTPServer:
    """The hub's page server, bound to loopback.

    Parameters
    ----------
    port : int
        TCP port; 0 picks a free one (the tests).
    inspect_port : int
        The shared Inspect viewer's port, handed to every page.

    Returns
    -------
    ThreadingHTTPServer
        Bound but not yet serving; call ``serve_forever``.
    """
    handler = type("HubHandler", (_HubHandler,), {"inspect_port": inspect_port})
    return ThreadingHTTPServer((HOST, port), handler)


# --- ports and processes ------------------------------------------------------------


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


def _read_record() -> dict[str, Any] | None:
    """The recorded hub servers.

    Returns
    -------
    dict or None
        ``hub.json``'s record (``pids``, ``pid_starts``, ``page_port``,
        ``inspect_port``), or None when it is absent, unreadable or not an
        object.
    """
    try:
        rec = json.loads((hub_dir() / "hub.json").read_text())
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def _record_live(rec: dict[str, Any]) -> bool:
    """Whether the recorded hub can be reused.

    Parameters
    ----------
    rec : dict
        A ``hub.json`` record.

    Returns
    -------
    bool
        True when both recorded processes are still the originals (pid and
        start time) and both ports answer; False otherwise, a malformed
        record included.
    """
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
        A ``hub.json`` record.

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


def _urls(page_port: int, inspect_port: int) -> dict[str, str]:
    """The hub's links, on "localhost" so forwarded ports work.

    Parameters
    ----------
    page_port, inspect_port : int
        The page server's and the Inspect viewer's ports.

    Returns
    -------
    dict[str, str]
        ``hub_url`` and ``inspect_url``, e.g. ``{"hub_url":
        "http://localhost:8765/", "inspect_url": "http://localhost:7575"}``.
    """
    return {"hub_url": f"http://localhost:{page_port}/", "inspect_url": f"http://localhost:{inspect_port}"}


def ensure_hub(start_port: int = DEFAULT_PORT) -> dict[str, Any]:
    """Start the hub's two servers, or reuse them while both are alive.

    Parameters
    ----------
    start_port : int
        First port tried; the page server takes the first free port at or
        above it and the Inspect viewer the next free one after that.

    Returns
    -------
    dict
        ``hub_url``, ``inspect_url``, ``page_port``, ``inspect_port``,
        ``pids`` (also written, with start times, to ``hub.json``).
    """
    hub = hub_dir()
    rec = _read_record()
    if rec is not None:
        if _record_live(rec):
            return {k: rec[k] for k in ("hub_url", "inspect_url", "page_port", "inspect_port", "pids")}
        # Stale: stop any half-alive survivor so its port frees up.
        _kill_recorded(rec)

    (hub / "logs").mkdir(parents=True, exist_ok=True)
    page_port = _next_free_port(start_port, set())
    inspect_port = _next_free_port(page_port + 1, {page_port})

    # Loopback only: the reports and raw transcripts must not be exposed on
    # the network; remote users reach them through port forwarding. The page
    # server is this script's own allow-list server (make_hub_server), never
    # a plain file server.
    page_cmd = [
        sys.executable, os.path.abspath(__file__), "--hub-server",
        "--port", str(page_port), "--inspect-port", str(inspect_port),
    ]  # fmt: skip
    inspect_cmd = [
        sys.executable, "-m", "inspect_ai", "view", "start",
        "--log-dir", str(hub / "logs"), "--recursive",  # logs/<run>/iterations/*/logs/*
        "--host", HOST, "--port", str(inspect_port),
    ]  # fmt: skip
    procs = [_spawn(page_cmd, hub / "server_page.log"), _spawn(inspect_cmd, hub / "server_inspect.log")]
    pids = [p.pid for p in procs]

    for port, name in ((page_port, "page"), (inspect_port, "inspect")):
        if not _wait_for_port(port):
            _kill_recorded({"pids": pids, "pid_starts": [_pid_start_time(p) for p in pids]})
            raise SystemExit(f"{name} server did not open port {port}; see {hub}/server_{name}.log")

    out = {**_urls(page_port, inspect_port), "page_port": page_port, "inspect_port": inspect_port, "pids": pids}
    _write_json(hub / "hub.json", {**out, "pid_starts": [_pid_start_time(p) for p in pids]})
    return out


def serve(inv: Path, *, start_port: int = DEFAULT_PORT) -> dict[str, Any]:
    """List a run on the hub, copy its logs over, and make sure the hub is up.

    Parameters
    ----------
    inv : Path
        The investigation folder (contains ``REPORT.html`` and the logs).
    start_port : int
        First port tried if the hub has to start.

    Returns
    -------
    dict
        ``page_url`` (the run's page), ``slug``, and everything
        ``ensure_hub`` returns.
    """
    inv = Path(inv).resolve()
    slug = register(inv)
    mirror_logs(inv, slug)
    out = ensure_hub(start_port)
    return {**out, "slug": slug, "page_url": f"{out['hub_url']}{urllib.parse.quote(slug)}/"}


def stop() -> bool:
    """Stop the hub's servers and delete ``hub.json`` (the list of runs is kept).

    Returns
    -------
    bool
        Whether a record existed.
    """
    rec = _read_record()
    if rec is None:
        return False
    _kill_recorded(rec)
    (hub_dir() / "hub.json").unlink(missing_ok=True)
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
    ap.add_argument("investigation", type=Path, nargs="?", help="investigations/<name> to add to the hub")
    ap.add_argument("--stop", action="store_true", help="stop the hub's servers")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="first port to try")
    # Internal: how ensure_hub() starts the detached page server.
    ap.add_argument("--hub-server", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--inspect-port", type=int, default=0, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.hub_server:
        make_hub_server(args.port, args.inspect_port).serve_forever()
        return 0
    if args.stop:
        print("Stopped." if stop() else "No hub running.")
        return 0
    if args.investigation is None:
        ap.error("name an investigation folder, or pass --stop")
    if not (args.investigation / "REPORT.html").exists():
        print(f"Note: {args.investigation}/REPORT.html does not exist yet.", file=sys.stderr)
    out = serve(args.investigation, start_port=args.port)
    print(f"Report: {out['page_url']}")
    print(f"All reports: {out['hub_url']}")
    print(f"Transcripts: {out['inspect_url']}")
    print(f"Restart: uv run python scripts/serve_report.py {shlex.quote(str(args.investigation))}  (stop: --stop)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
