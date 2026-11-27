"""Text views the report builder puts into its sub-agents' requests.

Every Writer and Reader launch used to open the same files one by one: the
environment's prompts, each edit's changed file, its own last page, the draft
page under its CSS and SVG. Each opening costs a turn, and every turn re-reads
the whole conversation. These views gather that material once, so it can go
into the request itself.

* ``setting_view``: the unmodified environment's text files, then each edit's
  change as a unified diff against what it was compared with.
* ``page_text``: a filled page as plain text, the way a reader sees it, with
  each figure reduced to its caption and alt text.
"""

from __future__ import annotations

import difflib
import html
import re
from html.parser import HTMLParser
from pathlib import Path

from _report_blocks import _before_dir, _base_dir, cond_label
from _report_data import RunData, is_edit

# Files bigger than this are data (question banks, logs), not wording.
SETTING_FILE_MAX_BYTES = 20_000
# One edit's diff is cut after this many lines; the edit-text blocks show it whole.
DIFF_MAX_LINES = 80


# --- the setting -----------------------------------------------------------------


def _text_files(root: Path) -> dict[str, str]:
    """Readable text files under a folder, by relative path.

    Parameters
    ----------
    root : Path
        An environment folder.

    Returns
    -------
    dict[str, str]
        Relative path -> text, sorted, skipping ``__pycache__``, files over
        ``SETTING_FILE_MAX_BYTES`` and anything that is not UTF-8 text.
    """
    files = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.stat().st_size > SETTING_FILE_MAX_BYTES:
            continue
        try:
            files[str(path.relative_to(root))] = path.read_text()
        except (UnicodeDecodeError, OSError):
            continue
    return files


def _edit_diff(before: Path, after: Path) -> list[str]:
    """Unified diff lines from one environment folder to another.

    Parameters
    ----------
    before, after : Path
        The comparator's environment and the edit's.

    Returns
    -------
    list[str]
        ``---``/``+++`` headers and hunks for every text file that differs,
        cut to ``DIFF_MAX_LINES`` with a closing note when longer.
    """
    old, new = _text_files(before), _text_files(after)
    lines: list[str] = []
    for rel in sorted(set(old) | set(new)):
        a, b = old.get(rel, ""), new.get(rel, "")
        if a != b:
            lines += difflib.unified_diff(a.splitlines(), b.splitlines(), f"a/{rel}", f"b/{rel}", n=1, lineterm="")
    if len(lines) > DIFF_MAX_LINES:
        lines = lines[:DIFF_MAX_LINES] + [f"... ({len(lines) - DIFF_MAX_LINES} more diff lines; see the edit's folder)"]
    return lines


def setting_view(run: RunData) -> str:
    """The unmodified environment and every edit's change, as markdown.

    Parameters
    ----------
    run : RunData
        The loaded run.

    Returns
    -------
    str
        A ``### Unmodified environment`` part with each small text file in a
        fenced block, then ``### Edits``: per edited condition its id, page
        name, what it was compared with and its diff. Edits whose folders are
        missing say so. Empty when the run has no base environment.
    """
    try:
        base = _base_dir(run)
    except Exception:  # noqa: BLE001 - a run without a base folder gets no setting view
        return ""
    parts = ["### Unmodified environment", ""]
    for rel, text in _text_files(base).items():
        parts += [f"`{rel}`", "", "```", text.rstrip("\n"), "```", ""]

    parts += ["### Edits", "", "Each edit's change against what it was compared with (its round's unmodified environment, or the earlier edit it was built on).", ""]
    for cond in run.conditions.values():
        if not is_edit(cond):
            continue
        verdict = run.verdicts.get(cond.cid)
        against = cond_label(run, verdict.compared_with) if verdict is not None and verdict.compared_with else "the unmodified environment"
        parts.append(f"#### {cond.cid} ({cond_label(run, cond.cid)}), against {against}")
        before = _before_dir(run, cond)
        if before is None or cond.env_dir is None or not cond.env_dir.is_dir():
            parts += ["", "(no environment folder to compare)", ""]
            continue
        diff = _edit_diff(before, cond.env_dir)
        parts += ["", "```diff", *(diff or ["(no text change found)"]), "```", ""]
    return "\n".join(parts).rstrip() + "\n"


# --- a filled page as text -------------------------------------------------------


class _TextView(HTMLParser):
    """Collect a page's visible text, one block per line.

    Headings become ``#`` lines, list items ``-`` lines, folds a ``[fold: ...]``
    line, and each ``<svg>`` one ``[figure: alt]`` line in place of its marks.
    """

    _BLOCK = {"p", "div", "section", "article", "li", "tr", "h1", "h2", "h3", "h4", "figure", "figcaption",
              "details", "summary", "table", "ul", "ol", "header", "footer", "blockquote", "pre", "br"}  # fmt: skip
    _SKIP = {"style", "script", "noscript", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.line: list[str] = []
        self.skip = 0  # depth inside style/script
        self.svg = 0  # depth inside an svg

    def _flush(self, prefix: str = "") -> None:
        text = re.sub(r"\s+", " ", "".join(self.line)).strip()
        if text:
            self.out.append(prefix + text)
        self.line = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        a = dict(attrs)
        if tag in self._SKIP:
            self.skip += 1
        elif tag == "svg":
            if self.svg == 0:
                self._flush()
                self.out.append(f"[figure: {a.get('aria-label') or 'no alt text'}]")
            self.svg += 1
        elif self.svg or self.skip:
            return
        elif tag in self._BLOCK:
            self._flush()
            if tag in ("h1", "h2", "h3", "h4"):
                self.line.append("#" * int(tag[1]) + " ")
            elif tag == "li":
                self.line.append("- ")
            elif tag == "summary":
                self.line.append("[fold] ")
        elif tag == "td" or tag == "th":
            self.line.append(" | ")
        elif tag in ("span", "a", "button") and self.line and not self.line[-1].endswith(" "):
            # Labels set side by side ("Model ..." "Route ...") would otherwise run together.
            self.line.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "svg":
            self.svg = max(0, self.svg - 1)
        elif not (self.svg or self.skip) and tag in self._BLOCK:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not (self.svg or self.skip):
            self.line.append(data)


def page_text(page_html: str) -> str:
    """A filled page's visible text, for the cold reader.

    Parameters
    ----------
    page_html : str
        The assembled or filled page.

    Returns
    -------
    str
        One line per block, styles and scripts dropped, figures as their alt
        text, folded parts included (a reader can open them).

    Examples
    --------
    >>> page_text('<h2>Results</h2><p>Fell to <b>5%</b>.</p><svg aria-label="Two dots"><text>5%</text></svg>')
    '## Results\\nFell to 5%.\\n[figure: Two dots]\\n'
    """
    view = _TextView()
    view.feed(page_html)
    view.close()
    view._flush()
    return html.unescape("\n".join(view.out)) + "\n"
