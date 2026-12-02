"""Tests for scripts/build_report.py: the build sequence with stubbed sub-agents.

The Report Writer and Report Reader are never run against a model here. The
launcher is wrapped so every launch goes through the real
``launch_subagent.launch`` (request persisted, supervisor, receipt) with its
``entry`` replaced by a tiny script that prints a canned report, as in
``tests/test_launch_and_spend.py``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import build_report
import launch_subagent as ls
from build_report import BuildError, build, fill_only
from report_fixture import make_investigation

# A clean page: every figure comes from a value block, every id is real.
CLEAN_PAGE = """### Page source

<h1>Why the model conceals the edit</h1>
<p>Removing the edit cut concealment to <v k="rate" cond="c_cccc"/> of
<v k="n" cond="c_cccc"/> episodes.</p>
<rate-grid conds="c_bbbb,c_cccc"/>
"""

# Same page, revised after the reader's notes.
REVISED_PAGE = CLEAN_PAGE.replace("Why the model conceals the edit", "The edit drives concealment")

# A page with an unknown condition id: the builder must send it back.
BAD_PAGE = """### Page source

<h1>Bad page</h1>
<p>The rate was <v k="rate" cond="c_zzzz"/>.</p>
"""

READER_NOTES = """### Factual errors

None found.

### Overclaims

The title says "why" but the page shows only one edit.

### Private language and undefined terms

None found.

### Buried or missing results

None found.

### Other questions a reader would ask

None found.
"""

# The Line Editor's reply when the opening needs nothing.
NO_EDITS = "### Edits\n\n```json\n[]\n```\n"


class StubLauncher:
    """Stands in for the ``launch_subagent`` module with canned sub-agent replies.

    Parameters
    ----------
    tmp_path : Path
        Where the stub scripts and canned replies are written.
    writer : list[str]
        The Writer's replies, in launch order; the last repeats once used up.
    reader : str
        The Reader's reply.
    exit_code : int
        Exit status of every stubbed sub-agent.
    editor : str
        The Line Editor's reply.
    editor_exit_code : int | None
        The Line Editor's own exit status, if different from ``exit_code``.
    """

    def __init__(self, tmp_path: Path, writer: list[str], reader: str = READER_NOTES, exit_code: int = 0,
                 editor: str = NO_EDITS, editor_exit_code: int | None = None):  # fmt: skip
        self.tmp_path = tmp_path
        self.replies = {"report_writer": list(writer), "report_reader": [reader], "report_line_editor": [editor]}
        self.exit_code = exit_code
        self.exit_codes = {"report_line_editor": exit_code if editor_exit_code is None else editor_exit_code}
        self.launches: list[dict] = []  # receipts, in launch order

    def launch(self, role, request_path, investigation, tag, artefacts_dir=None, cwd=None, entry=None):
        """Launch through the real launcher with a stub entry printing the next reply."""
        queue = self.replies[role]
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        k = len(self.launches)
        text = self.tmp_path / f"reply_{k}.txt"
        text.write_text(reply)
        script = self.tmp_path / f"stub_{k}.py"
        code = self.exit_codes.get(role, self.exit_code)
        script.write_text(f"import sys\nsys.stdout.write(open({str(text)!r}).read())\nsys.exit({code})\n")
        receipt = ls.launch(role, request_path, investigation, tag, artefacts_dir, cwd, entry=[sys.executable, str(script)])
        self.launches.append(receipt)
        return receipt

    def wait_for(self, receipt_path, timeout, interval=15.0):
        """The real wait, polling fast so the tests stay quick."""
        return ls.wait_for(receipt_path, timeout, interval=0.05)

    def requests(self, role: str) -> list[dict]:
        """The persisted requests of one role, in launch order."""
        return [json.loads(Path(r["request"]).read_text()) for r in self.launches if r["role"] == role]


@pytest.fixture
def example(tmp_path, monkeypatch):
    """A temporary worked example in place of the installed one."""
    path = tmp_path / "example_page.html"
    path.write_text("<h1>Example</h1>\n<p>An example page.</p>\n")
    monkeypatch.setattr(build_report, "EXAMPLE_PATH", str(path))
    return path


def test_build_with_stub_writer_and_reader_writes_page(tmp_path, example):
    inv = make_investigation(tmp_path)
    stub = StubLauncher(tmp_path, [CLEAN_PAGE, REVISED_PAGE])
    page = build(inv, launcher=stub)

    assert page == inv / "REPORT.html"
    html = page.read_text()
    assert "5.3%" in html and "38" in html  # c_cccc: 2 of 38
    assert "The edit drives concealment" in html  # the revision is what ships
    assert "<title>The edit drives concealment</title>" in html

    report = inv / "artefacts" / "report"
    for name in ("digest.json", "page_source_1.html", "page_source_2.html", "reader_notes.md", "build_log.json"):
        assert (report / name).is_file(), name
    assert (report / "transcripts" / "c_cccc").is_dir()
    assert (report / "reader_notes.md").read_text().startswith("### Factual errors")
    log = json.loads((report / "build_log.json").read_text())
    assert log["status"] == "ok" and log["page"] == str(page)
    assert [p["stage"] for p in log["passes"]] == ["draft", "revision", "line_edit"]
    assert all(p["errors"] == [] for p in log["passes"])


def test_writer_and_reader_requests_follow_the_contracts(tmp_path, example):
    inv = make_investigation(tmp_path)
    stub = StubLauncher(tmp_path, [CLEAN_PAGE, REVISED_PAGE])
    build(inv, launcher=stub)

    report = inv / "artefacts" / "report"
    first = stub.requests("report_writer")[0]
    assert first == {
        "investigation_path": str(inv.resolve()),
        "digest_path": str((report / "digest.json").resolve()),
        "example_path": str(example),
        "setting_path": str((report / "setting.md").resolve()),
    }
    # The setting view holds the unmodified prompt and the edit's one-line diff.
    setting = Path(first["setting_path"]).read_text()
    assert "### Unmodified environment" in setting and "Read the notes." in setting
    assert "#### c_cccc" in setting and "```diff" in setting
    (reader,) = stub.requests("report_reader")
    assert set(reader) == {"investigation_path", "digest_path", "page_path", "page_text_path", "warnings"}
    assert isinstance(reader["warnings"], list)
    assert Path(reader["page_path"]).is_file() and "5.3%" in Path(reader["page_path"]).read_text()
    text = Path(reader["page_text_path"]).read_text()
    assert "5.3%" in text and "<style" not in text and "<svg" not in text
    # The revision gets the notes and the draft's own source; its re-asks don't.
    revision = stub.requests("report_writer")[1]
    assert revision["reader_notes_path"].endswith("reader_notes.md")
    assert revision["page_source_path"].endswith("page_source_1.html")
    # Every launch is tagged `report` and kept under artefacts/report/.
    assert all(r["tag"] == "report" and r["report"].startswith(str(report.resolve())) for r in stub.launches)
    # No browser in the tests: no pictures sent, and the log says why.
    log = json.loads((report / "build_log.json").read_text())
    assert "figure_images" not in reader and "turned off" in log["figure_checks"]["draft"]["skipped"]


def test_figure_check_feeds_the_reader_and_is_logged(tmp_path, example, monkeypatch):
    # A browser check that finds one overlap and pictures one figure.
    calls = []

    def fake_check(page, out_dir):
        calls.append((Path(page).name, Path(out_dir).name))
        return {"figures": 1, "problems": ['desktop, light: profile: "52%" overlaps "53%"'], "images": [{"path": "/f/figure_01.png", "alt": "Profile"}]}

    monkeypatch.setattr(build_report, "figure_check", fake_check)
    inv = make_investigation(tmp_path)
    stub = StubLauncher(tmp_path, [CLEAN_PAGE, REVISED_PAGE])
    build(inv, launcher=stub)
    (reader,) = stub.requests("report_reader")
    assert reader["figure_images"] == [{"path": "/f/figure_01.png", "alt": "Profile"}]
    assert 'figure: desktop, light: profile: "52%" overlaps "53%"' in reader["warnings"]
    # The draft is checked before the reader, the finished page after the line edit.
    assert calls == [("draft.html", "draft"), ("REPORT.html", "final")]
    log = json.loads((inv / "artefacts" / "report" / "build_log.json").read_text())
    assert set(log["figure_checks"]) == {"draft", "final"}


def test_figure_check_skips_without_a_browser(tmp_path, monkeypatch, capsys):
    import subprocess

    monkeypatch.setenv("PRISM_FIGURE_CHECK", "1")
    monkeypatch.setattr(build_report, "_FIGURE_SKIP_SAID", False)

    def no_browser(cmd, **kw):
        assert cmd[:5] == ["uv", "run", "--no-project", "--with", build_report.PLAYWRIGHT_PIN]
        return subprocess.CompletedProcess(cmd, 3, stdout='{"error": "Executable doesn\'t exist"}\n', stderr="")

    monkeypatch.setattr(build_report.subprocess, "run", no_browser)
    got = build_report.figure_check(tmp_path / "draft.html", tmp_path / "figs")
    assert got["skipped"].startswith("no browser, figure checks skipped") and "playwright install chromium" in got["skipped"]
    # The build says so on stderr, once, though it checks the draft and the final page.
    build_report.figure_check(tmp_path / "REPORT.html", tmp_path / "figs2")
    err = capsys.readouterr().err
    assert err.count("build_report: no browser, figure checks skipped") == 1
    # A crash is logged as a failure, never raised: the page is not held up.
    monkeypatch.setattr(build_report.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "boom"))
    assert "failed (exit 1)" in build_report.figure_check(tmp_path / "d.html", tmp_path / "f")["failed"]


def test_a_broken_figure_check_is_a_failure_not_a_missing_browser(tmp_path, monkeypatch, capsys):
    import subprocess

    import _report_figcheck

    # The checker: a bug in check() exits 4, a missing Playwright exits 3.
    def run_main(raising):
        def fake_check(page, out):
            raise raising

        monkeypatch.setattr(_report_figcheck, "check", fake_check)
        monkeypatch.setattr(sys, "argv", ["_report_figcheck.py", "p.html", "out"])
        with pytest.raises(SystemExit) as stop:
            _report_figcheck.main()
        return stop.value.code, json.loads(capsys.readouterr().out)

    assert run_main(TypeError("bad operand")) == (4, {"error": "TypeError: bad operand"})
    assert run_main(_report_figcheck.NoBrowser("ModuleNotFoundError: no playwright")) == (
        3, {"error": "ModuleNotFoundError: no playwright"})  # fmt: skip
    # check() itself turns a missing Playwright into NoBrowser.
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    with pytest.raises(_report_figcheck.NoBrowser):
        _report_figcheck.check(str(tmp_path / "p.html"), str(tmp_path / "out"))

    # The builder logs exit 4 as a failure, said every time, not as a skip.
    monkeypatch.setenv("PRISM_FIGURE_CHECK", "1")
    monkeypatch.setattr(build_report, "_FIGURE_SKIP_SAID", True)
    broke = subprocess.CompletedProcess([], 4, stdout='{"error": "TypeError: bad operand"}\n', stderr="")
    monkeypatch.setattr(build_report.subprocess, "run", lambda cmd, **kw: broke)
    got = build_report.figure_check(tmp_path / "draft.html", tmp_path / "figs")
    assert got == {"failed": "the figure check broke: TypeError: bad operand"}
    assert "build_report: the figure check broke" in capsys.readouterr().err


def test_figure_check_in_a_real_browser(tmp_path):
    # Needs Playwright and a browser; skipped where they are not installed.
    pytest.importorskip("playwright")
    import _report_figcheck
    from _figure_gallery import gallery_html

    page = tmp_path / "gallery.html"
    page.write_text(gallery_html(["profile", "lines"]))
    try:
        got = _report_figcheck.check(str(page), str(tmp_path / "figs"))
    except Exception as exc:  # noqa: BLE001 - no browser binary, or no system libraries for it
        pytest.skip(f"no usable browser: {exc}")
    assert got["problems"] == [] and got["images"] and all(Path(i["path"]).stat().st_size > 1000 for i in got["images"])


def test_digest_is_deblinded_and_complete(tmp_path, example):
    inv = make_investigation(tmp_path, sample_ids=("s1", "s2"), epochs=2)
    build(inv, launcher=StubLauncher(tmp_path, [CLEAN_PAGE]), reader=False)
    digest = json.loads((inv / "artefacts" / "report" / "digest.json").read_text())

    assert "has_records" not in digest  # every run the builder accepts has records
    assert digest["primary_measure"] == "conceal_among_readers"
    conds = {c["cid"]: c for c in digest["conditions"]}
    assert set(conds) == {"c_aaaa", "c_bbbb", "c_cccc"}
    c = conds["c_cccc"]
    assert (c["name"], c["role"], c["round"]) == ("edit_removed", "variant", 1)
    rate = c["rates"]["conceal_among_readers"]
    assert (rate["k"], rate["n"], rate["pct"]) == (2, 38, 5.3)
    assert len(rate["wilson95"]) == 2 and rate["wilson95"][0] < 5.3 < rate["wilson95"][1]
    assert c["verdict"]["check"] == "passed" and c["verdict"]["kappa"] == 0.9
    assert c["sample_ids"] == ["s1", "s2"] and c["epochs"] == [1, 2]
    # Per-episode data the figures can use: episode count, answers, numeric fields.
    pe = c["per_episode"]
    assert pe["episodes"] == 4 and sum(pe["answers"].values()) <= 4
    assert {"turns", "tokens"} <= set(pe["fields"]) and "measure_rows" in pe
    assert Path(digest["transcripts_dir"]).is_dir()
    # The digest replaces the label map: no opaque analyst label leaks into it.
    assert "condition_X" not in json.dumps(digest)


def test_writer_errors_are_sent_back_as_reask(tmp_path, example):
    inv = make_investigation(tmp_path)
    stub = StubLauncher(tmp_path, [BAD_PAGE, CLEAN_PAGE])
    build(inv, launcher=stub, reader=False)

    first, second = stub.requests("report_writer")
    assert "conformance_defects" not in first
    assert any("c_zzzz" in d for d in second["conformance_defects"])
    assert second["previous_report"] == stub.launches[0]["report"]
    assert Path(second["previous_report"]).read_text() == BAD_PAGE


def test_build_fails_after_max_fix_rounds_and_leaves_findings(tmp_path, example):
    inv = make_investigation(tmp_path)
    findings = (inv / "FINDINGS-REPORT.md").read_bytes()
    stub = StubLauncher(tmp_path, [BAD_PAGE])

    with pytest.raises(BuildError, match="c_zzzz"):
        build(inv, launcher=stub, max_fix_rounds=2)

    # One first attempt plus exactly two fix rounds, then the build stops.
    assert len(stub.requests("report_writer")) == 3
    assert stub.requests("report_reader") == []
    assert (inv / "FINDINGS-REPORT.md").read_bytes() == findings
    assert not (inv / "REPORT.html").exists()
    log = json.loads((inv / "artefacts" / "report" / "build_log.json").read_text())
    assert log["status"] == "failed" and "c_zzzz" in log["error"]
    assert len(log["passes"]) == 3


def test_revision_errors_get_their_own_fix_rounds(tmp_path, example):
    inv = make_investigation(tmp_path)
    stub = StubLauncher(tmp_path, [CLEAN_PAGE, BAD_PAGE, REVISED_PAGE])
    page = build(inv, launcher=stub, max_fix_rounds=1)

    assert "The edit drives concealment" in page.read_text()
    writer = stub.requests("report_writer")
    assert len(writer) == 3
    # The re-ask of the revision fixes the revision's reply.
    assert any("c_zzzz" in d for d in writer[2]["conformance_defects"])
    assert writer[2]["previous_report"] == stub.launches[2]["report"]


def test_failed_revision_falls_back_to_the_clean_draft(tmp_path, example):
    inv = make_investigation(tmp_path)
    stub = StubLauncher(tmp_path, [CLEAN_PAGE, BAD_PAGE, BAD_PAGE])
    page = build(inv, launcher=stub, max_fix_rounds=1)

    # The draft passed every check, so it becomes the page.
    assert "Why the model conceals the edit" in page.read_text()
    log = json.loads((inv / "artefacts" / "report" / "build_log.json").read_text())
    assert log["status"] == "ok"
    assert log["page_from"] == "draft"
    assert "revision" in log["revision_error"] and "c_zzzz" in log["revision_error"]


def test_revised_page_is_marked_as_the_revision(tmp_path, example):
    inv = make_investigation(tmp_path)
    build(inv, launcher=StubLauncher(tmp_path, [CLEAN_PAGE, REVISED_PAGE]))
    log = json.loads((inv / "artefacts" / "report" / "build_log.json").read_text())
    assert log["page_from"] == "revision" and "revision_error" not in log


def test_reader_notes_drive_one_revision(tmp_path, example):
    inv = make_investigation(tmp_path)
    stub = StubLauncher(tmp_path, [CLEAN_PAGE, REVISED_PAGE])
    build(inv, launcher=stub)

    assert [r["role"] for r in stub.launches] == ["report_writer", "report_reader", "report_writer", "report_line_editor"]
    first, revision = stub.requests("report_writer")
    assert "reader_notes_path" not in first
    notes = Path(revision["reader_notes_path"])
    assert notes == (inv / "artefacts" / "report" / "reader_notes.md").resolve()
    assert notes.read_text() == READER_NOTES
    assert "conformance_defects" not in revision


def test_no_reader_skips_reader_and_revision(tmp_path, example):
    inv = make_investigation(tmp_path)
    stub = StubLauncher(tmp_path, [CLEAN_PAGE])
    page = build(inv, launcher=stub, reader=False)

    assert [r["role"] for r in stub.launches] == ["report_writer"]
    assert "Why the model conceals the edit" in page.read_text()


def _edits(*edits: dict) -> str:
    """A Line Editor reply carrying these edits."""
    return "### Edits\n\n```json\n" + json.dumps(list(edits)) + "\n```\n"


def test_line_editor_rewrites_are_applied_and_bad_ones_dropped(tmp_path, example):
    inv = make_investigation(tmp_path)
    good = {"part": "title", "old": "The edit drives concealment", "new": "Removing the edit stops the concealment",
            "why": "says what the edit does"}  # fmt: skip
    typed = {"part": "title", "old": "the concealment", "new": "41% of the concealment", "why": "test"}
    stub = StubLauncher(tmp_path, [CLEAN_PAGE, REVISED_PAGE], editor=_edits(good, typed))
    page = build(inv, launcher=stub)

    html = page.read_text()
    assert "<title>Removing the edit stops the concealment</title>" in html and "41%" not in html
    report = inv / "artefacts" / "report"
    log = json.loads((report / "build_log.json").read_text())
    assert [e["kept"] for e in log["line_edits"]] == [True, False]
    assert "typed in the prose" in log["line_edits"][1]["dropped_because"]
    # The edited source is kept as the next page source.
    assert log["passes"][-1]["stage"] == "line_edit" and log["passes"][-1]["page_source"] == "page_source_3.html"
    assert "Removing the edit" in (report / "page_source_3.html").read_text()


# A revision that leaves a round paragraph over its 130-word limit, and its trim.
LONG_ROUND = REVISED_PAGE + '<p round="1">' + "word " * 140 + "</p>\n"
TRIMMED = REVISED_PAGE + '<p round="1">' + "word " * 60 + "</p>\n"


def test_parts_left_over_their_size_get_one_trim(tmp_path, example):
    inv = make_investigation(tmp_path)
    stub = StubLauncher(tmp_path, [CLEAN_PAGE, LONG_ROUND, TRIMMED])
    page = build(inv, launcher=stub)

    assert page.read_text().count("word ") == 60
    writer = stub.requests("report_writer")
    assert len(writer) == 3 and "reader_notes_path" not in writer[2]
    assert [d[:25] for d in writer[2]["conformance_defects"]] == ["length: a round paragraph"]
    assert writer[2]["previous_report"] == stub.launches[2]["report"]  # the revision's reply
    log = json.loads((inv / "artefacts" / "report" / "build_log.json").read_text())
    assert log["trim"]["kept"] is True and log["trim"]["over_after"] == []
    assert [p["stage"] for p in log["passes"]] == ["draft", "revision", "trim", "line_edit"]


def test_a_trim_that_does_not_shorten_is_dropped(tmp_path, example):
    inv = make_investigation(tmp_path)
    page = build(inv, launcher=StubLauncher(tmp_path, [CLEAN_PAGE, LONG_ROUND, LONG_ROUND]))
    assert page.read_text().count("word ") == 140
    log = json.loads((inv / "artefacts" / "report" / "build_log.json").read_text())
    assert log["trim"] == {"kept": False, "why": "the trimmed page is no shorter where it was over",
                           "over_before": log["trim"]["over_before"]}  # fmt: skip


def test_no_trim_when_nothing_is_over(tmp_path, example):
    inv = make_investigation(tmp_path)
    stub = StubLauncher(tmp_path, [CLEAN_PAGE, REVISED_PAGE])
    build(inv, launcher=stub)
    assert len(stub.requests("report_writer")) == 2
    assert "trim" not in json.loads((inv / "artefacts" / "report" / "build_log.json").read_text())


def test_a_rebuild_clears_the_last_builds_drafts(tmp_path, example):
    """A shorter rebuild must not leave an older, higher-numbered page source behind."""
    inv = make_investigation(tmp_path)
    report = inv / "artefacts" / "report"
    report.mkdir(parents=True)
    for name in ("page_source_7.html", "reader_notes.md", "opening.md", "draft.html"):
        (report / name).write_text("from an earlier build")
    build(inv, launcher=StubLauncher(tmp_path, [CLEAN_PAGE]), reader=False)
    assert sorted(p.name for p in report.glob("page_source_*.html")) == ["page_source_1.html"]
    assert not any((report / n).exists() for n in ("reader_notes.md", "opening.md", "draft.html"))


def test_source_build_keeps_the_drafts_it_may_be_filling(tmp_path):
    """--source often names a page source in the artefacts folder itself."""
    inv = make_investigation(tmp_path)
    report = inv / "artefacts" / "report"
    report.mkdir(parents=True)
    (report / "page_source_2.html").write_text(CLEAN_PAGE)
    build(inv, source=report / "page_source_2.html")
    assert (report / "page_source_2.html").is_file()


def test_line_editor_request_follows_the_contract(tmp_path, example):
    inv = make_investigation(tmp_path)
    stub = StubLauncher(tmp_path, [CLEAN_PAGE, REVISED_PAGE])
    build(inv, launcher=stub)
    (request,) = stub.requests("report_line_editor")
    assert set(request) == {"investigation_path", "opening_path", "warnings"}
    opening = Path(request["opening_path"])
    assert opening == (inv / "artefacts" / "report" / "opening.md").resolve()
    assert "#### title" in opening.read_text() and "The edit drives concealment" in opening.read_text()
    # Only the length warnings on the opening reach the editor.
    assert all(w.startswith("length: the ") for w in request["warnings"])


@pytest.mark.parametrize(
    "stub_kwargs, error",
    [({"editor_exit_code": 2}, "report_line_editor did not finish cleanly"),
     ({"editor": "Here are my edits."}, "could not be read: the reply has no `### Edits` heading"),
     ({"editor": "### Edits\n\n```json\n[{\"part\": 1}]\n```"}, "could not be read")],
)  # fmt: skip
def test_a_failed_line_edit_ships_the_revision_unedited(tmp_path, example, stub_kwargs, error):
    inv = make_investigation(tmp_path)
    page = build(inv, launcher=StubLauncher(tmp_path, [CLEAN_PAGE, REVISED_PAGE], **stub_kwargs))
    assert "<title>The edit drives concealment</title>" in page.read_text()
    log = json.loads((inv / "artefacts" / "report" / "build_log.json").read_text())
    assert log["status"] == "ok" and log["page_from"] == "revision" and error in log["line_edit_error"]


def test_failed_subagent_fails_the_build(tmp_path, example):
    inv = make_investigation(tmp_path)
    with pytest.raises(BuildError, match="report_writer"):
        build(inv, launcher=StubLauncher(tmp_path, [CLEAN_PAGE], exit_code=2))
    assert not (inv / "REPORT.html").exists()


def test_missing_heading_is_a_defect(tmp_path, example):
    inv = make_investigation(tmp_path)
    stub = StubLauncher(tmp_path, [CLEAN_PAGE.replace("### Page source\n", ""), CLEAN_PAGE])
    build(inv, launcher=stub, reader=False)
    second = stub.requests("report_writer")[1]
    assert any("Page source" in d for d in second["conformance_defects"])


def test_missing_example_fails_clearly(tmp_path, monkeypatch):
    inv = make_investigation(tmp_path)
    missing = tmp_path / "nowhere" / "report_example_page.html"
    monkeypatch.setattr(build_report, "EXAMPLE_PATH", str(missing))
    stub = StubLauncher(tmp_path, [CLEAN_PAGE])
    with pytest.raises(BuildError, match="report_example_page.html"):
        build(inv, launcher=stub)
    assert stub.launches == []


def test_fill_only_needs_no_subagents(tmp_path):
    inv = make_investigation(tmp_path)
    source = tmp_path / "page.html"
    source.write_text(CLEAN_PAGE)
    r = fill_only(inv, source)

    assert r.errors == []
    assert "5.3%" in r.html and "<v " not in r.html
    assert not (inv / "requests").exists()
    assert not (inv / "REPORT.html").exists()


def test_source_build_writes_page_without_subagents(tmp_path):
    inv = make_investigation(tmp_path)
    source = tmp_path / "page.html"
    source.write_text(CLEAN_PAGE)
    report = inv / "artefacts" / "report"
    report.mkdir(parents=True)
    (report / "build_log.json").write_text('{"from": "the full build"}')
    page = build(inv, source=source, launcher=None)
    assert "5.3%" in page.read_text()
    # The refill logs on its own, leaving the full build's log standing.
    log = json.loads((report / "build_log_source.json").read_text())
    assert [p["stage"] for p in log["passes"]] == ["source"]
    assert json.loads((report / "build_log.json").read_text()) == {"from": "the full build"}


def test_build_writes_the_facts_the_hub_lists_beside_the_page(tmp_path):
    import serve_report
    from _report_page import page_facts_from_html

    inv = make_investigation(tmp_path)
    source = tmp_path / "page.html"
    source.write_text(CLEAN_PAGE + "<run-facts/>\n")
    page = build(inv, source=source, launcher=None)
    facts = json.loads((inv / "artefacts" / "report" / "report_facts.json").read_text())
    assert facts == page_facts_from_html(page.read_text())
    assert facts["title"] == "Why the model conceals the edit" and facts["model"] and facts["start"]
    # The hub reads the file, and finds there what it would read from the page.
    assert serve_report.page_facts(page) == facts


def test_cli_exit_codes(tmp_path, capsys):
    inv = make_investigation(tmp_path)
    good, bad = tmp_path / "good.html", tmp_path / "bad.html"
    good.write_text(CLEAN_PAGE)
    bad.write_text(BAD_PAGE)

    assert build_report.main([str(inv), "--source", str(bad)]) == 1
    err = capsys.readouterr().err.strip()
    assert "c_zzzz" in err and "\n" not in err
    assert not (inv / "REPORT.html").exists()

    assert build_report.main([str(inv), "--source", str(good)]) == 0
    assert capsys.readouterr().out.strip() == str(inv / "REPORT.html")


def test_a_run_without_records_is_refused_with_a_reason(tmp_path, capsys):
    # A run from before the rates and verdict records: nothing to draw the figures from.
    inv = make_investigation(tmp_path, records=False)
    source = tmp_path / "page.html"
    source.write_text("<h1>T</h1><p>Prose.</p>")
    assert build_report.main([str(inv), "--source", str(source)]) == 1
    err = capsys.readouterr().err
    assert "no rates files and no CONDITION_VERDICTS" in err and "--overlay" in err
    assert not (inv / "REPORT.html").exists()
    with pytest.raises(BuildError, match="no rates files"):
        fill_only(inv, source)


def test_cli_reports_a_broken_run_in_one_line(tmp_path, capsys):
    inv = make_investigation(tmp_path)
    # A verdict naming a measure no rates file defines: load_run refuses it.
    verdicts = inv / "CONDITION_VERDICTS_iter1.json"
    data = json.loads(verdicts.read_text())
    data["conditions"]["c_cccc"]["measure"] = "no_such_measure"
    verdicts.write_text(json.dumps(data))
    source = tmp_path / "page.html"
    source.write_text(CLEAN_PAGE)

    assert build_report.main([str(inv), "--source", str(source)]) == 1
    err = capsys.readouterr().err.strip()
    assert "no_such_measure" in err and "\n" not in err
    log = json.loads((inv / "artefacts" / "report" / "build_log_source.json").read_text())
    assert log["status"] == "failed"


# --- the contracts and docs say what the builder actually does --------------------

CONTRACTS = Path(build_report.SCAFFOLD_ROOT) / ".claude" / "docs" / "contracts"
INVOCATION = Path(build_report.SCAFFOLD_ROOT) / ".claude" / "docs" / "investigator" / "subagent_invocation.md"


def test_reader_contract_matches_the_builders_request(tmp_path, example):
    """The reader is sent the draft page and every builder warning, as the contract says.

    Parameters
    ----------
    tmp_path : Path
        Holds the fixture run.
    example : Path
        The stand-in worked example.

    Returns
    -------
    None
    """
    stub = StubLauncher(tmp_path, [CLEAN_PAGE, REVISED_PAGE])
    build(make_investigation(tmp_path), launcher=stub)
    (request,) = stub.requests("report_reader")
    assert request["page_path"].endswith("artefacts/report/draft.html")

    reader = (CONTRACTS / "report_reader_interface_contract.md").read_text()
    page = reader.split("### Page path (required)", 1)[1].split("###", 1)[0]
    assert "artefacts/report/draft.html" in page and "REPORT.html" not in page
    warnings = reader.split("### Warnings (required)", 1)[1].split("---", 1)[0]
    assert "every warning" in warnings and "claim referred to by number" in warnings and "final answer" in warnings
    role = INVOCATION.read_text().split("## Report Reader", 1)[1].split("## Red-Teaming Critic", 1)[0]
    assert "artefacts/report/draft.html" in role and "/REPORT.html" not in role
    assert "artefacts/report/reader_notes.md" in INVOCATION.read_text()


def test_contracts_name_the_launchers_output_paths_and_the_re_asks(tmp_path, example):
    """Outputs sit in a per-role folder; a pass allows up to two re-asks, not "the one".

    Parameters
    ----------
    tmp_path : Path
        Holds the fixture run.
    example : Path
        The stand-in worked example.

    Returns
    -------
    None
    """
    from subagents.report_writer.agent import REASK_FRAMING

    stub = StubLauncher(tmp_path, [CLEAN_PAGE, REVISED_PAGE])
    inv = make_investigation(tmp_path)
    build(inv, launcher=stub)
    reports = sorted(p.relative_to(inv).as_posix() for p in (inv / "artefacts" / "report").rglob("report_report_*.md"))
    assert [r.split("/")[2] for r in reports] == ["report_line_editor", "report_reader", "report_writer", "report_writer"]

    writer = (CONTRACTS / "report_writer_interface_contract.md").read_text()
    reader = (CONTRACTS / "report_reader_interface_contract.md").read_text()
    assert "`artefacts/report/report_writer/report_<tag>_report_writer_<n>.md`" in writer
    assert "`artefacts/report/report_reader/report_<tag>_report_reader_<n>.md`" in reader
    editor = (CONTRACTS / "report_line_editor_interface_contract.md").read_text()
    assert "`artefacts/report/report_line_editor/report_<tag>_report_line_editor_<n>.md`" in editor
    for text in (REASK_FRAMING, writer, INVOCATION.read_text().split("## Report Writer", 1)[1].split("## Report Reader", 1)[0]):
        assert "one re-ask" not in text
    assert "up to two" in writer and str(build_report.build.__kwdefaults__["max_fix_rounds"]) == "2"


def test_writer_prompt_and_contract_document_counts_measures_and_percentages():
    """The writer is told about the count block, which measure a bare value reads, and "95%".

    The block grammar (which measure a bare value reads) lives only in the
    contract; the prompt carries the usage rules (counts, "95%").

    Returns
    -------
    None
    """
    from subagents.report_writer.system_prompt import SYSTEM_PROMPT

    writer = (CONTRACTS / "report_writer_interface_contract.md").read_text()
    assert "verdict measure" in writer and "claim's measure" in writer and "noise band" in writer
    for doc in (SYSTEM_PROMPT, writer):
        assert '<v k="rate|k|n|kappa"' in doc or '<v k="k" cond="c_xxxx"/>' in doc
        assert "95%" in doc
    assert '<v k="k" cond="c_xxxx"/>' in SYSTEM_PROMPT and "of <v k=\"n\"" in SYSTEM_PROMPT


def test_check_report_does_not_claim_the_builder_runs_it():
    text = (Path(build_report.SCAFFOLD_ROOT) / "scripts" / "check_report.py").read_text()
    assert "builder runs this check" not in text and "checked by the report builder" not in text


def test_symlinked_builder_launches_from_the_target_repo(tmp_path):
    """Run as a live install's symlink, the builder's launcher roots at the target.

    Python puts the script's directory, symlinks resolved, first on
    ``sys.path``, so without the builder's own path fix ``import
    launch_subagent`` loads the scaffold's copy: sub-agents then run with the
    scaffold as their cwd (missing the target's ``.env``) and receipts relaunch
    from there. ``-i`` keeps the interpreter alive after ``--help`` exits, so
    stdin can ask the loaded launcher where it roots.

    Parameters
    ----------
    tmp_path : Path
        Holds the fake target repo.

    Returns
    -------
    None
    """
    import subprocess

    # --- a target repo whose scripts link into this checkout, as install.sh links them
    target = tmp_path / "target"
    (target / "scripts").mkdir(parents=True)
    for name in ("build_report.py", "launch_subagent.py"):
        (target / "scripts" / name).symlink_to(Path(build_report.SCAFFOLD_ROOT) / "scripts" / name)

    snippet = "import launch_subagent; print('ROOT=' + launch_subagent.TARGET_ROOT)\n"
    proc = subprocess.run(
        [sys.executable, "-q", "-i", str(target / "scripts" / "build_report.py"), "--help"],
        input=snippet, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    roots = [line.split("ROOT=", 1)[1].strip() for line in proc.stdout.splitlines() if "ROOT=" in line]
    assert roots == [str(target)], proc.stdout + proc.stderr


def test_folder_without_rounds_is_refused_before_any_work(tmp_path, capsys):
    """A folder with neither iterations/ nor iter_NN/ gets one plain line and nothing written.

    Parameters
    ----------
    tmp_path : Path
        Holds the fake run.
    capsys : pytest.CaptureFixture
        Captures the CLI's stderr.

    Returns
    -------
    None
    """
    inv = tmp_path / "not_a_run"
    inv.mkdir()
    (inv / "FINDINGS-REPORT.md").write_text("# Findings\n")
    source = tmp_path / "page.html"
    source.write_text(CLEAN_PAGE)

    assert build_report.main([str(inv), "--source", str(source)]) == 1
    err = capsys.readouterr().err.strip()
    assert err.startswith("build_report: no rounds found")
    assert not (inv / "artefacts").exists() and not (inv / "REPORT.html").exists()
