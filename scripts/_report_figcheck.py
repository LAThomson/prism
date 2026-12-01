"""Check a built report page's figures in a headless browser, and picture each one.

Run by ``build_report.py`` as a subprocess, under Playwright, on the draft page
and on the final page::

    uv run --no-project --with playwright==1.49.1 python scripts/_report_figcheck.py PAGE OUT_DIR

It unfolds every claim card and fold first (figures often sit inside folded
cards, where the browser lays out nothing), then:

- runs the overlap check of ``_figure_geometry.py`` on every figure, at a
  desktop width in the light theme and at a phone width in the dark theme;
- saves a picture of each figure, at the desktop width, as
  ``OUT_DIR/figure_<n>.png``, for the cold reader to look at.

It prints one JSON object: ``{"figures": n, "problems": [...], "images":
[{"path": ..., "alt": ...}]}``. Exit 3 means no usable browser (Playwright
missing, no browser binary, or no system libraries for it); the builder then
skips the figure checks and says so in its log. Exit 4 means the check itself
broke (a bug here, in ``_figure_geometry.py`` or in its page scripts); it
prints ``{"error": ...}`` and the builder logs a failed check, not a missing
browser.
"""

from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _figure_geometry import _JS, problems  # noqa: E402



class NoBrowser(Exception):
    """Playwright, or the browser it drives, cannot be started on this machine."""


DESKTOP_WIDTH = 900
PHONE_WIDTH = 480
# The figures the page draws: the kinds' SVGs, the round chart, the dot plots.
FIGURE_SELECTOR = "svg.fig, svg.rc, figure.chart svg"

# Unfold the page as a reader who opened everything would see it.
_OPEN_ALL = """
() => {
  document.querySelectorAll('details').forEach(d => d.open = true);
  document.querySelectorAll('.claim-row[aria-expanded="false"], .test-row[aria-expanded="false"]').forEach(b => b.click());
}
"""


# Words that show a tip on hover but carry no dotted underline: a chart word
# whose group has a tip and no drawn cue, or HTML text whose title the page
# script did not turn into an underlined tip. Bare numbers by a mark are
# part of the mark and need no cue.
_TIP_JS = """
() => {
  const out = [];
  document.querySelectorAll('svg .lg[aria-label], svg .tipped[aria-label]').forEach(el => {
    // Every piece of text with a tip, numbers included, carries its own cue
    // line, of some length (one measured inside a folded card has none).
    const words = [...el.querySelectorAll('text')].filter(t => t.textContent.trim());
    const cues = [...el.querySelectorAll(':scope > line.cue')].filter(c => +c.getAttribute('x2') - +c.getAttribute('x1') > 1);
    if (words.length > cues.length) out.push(words[0].textContent.trim());
  });
  document.querySelectorAll('#report [title], #report .has-tip').forEach(el => {
    if (el.closest('svg') || !el.textContent.trim()) return;
    if (!/dotted|dashed/.test(getComputedStyle(el).textDecorationStyle)) out.push(el.textContent.trim());
  });
  return out.map(t => t.slice(0, 40));
}
"""


def tip_problems(page) -> list[str]:
    """Words on an open page that have a hover tip but no dotted underline.

    Parameters
    ----------
    page : playwright.sync_api.Page
        The page, fonts loaded.

    Returns
    -------
    list[str]
        One line per such word, e.g. ``"tip without a dotted underline: 'check passed'"``.
    """
    page.wait_for_timeout(150)  # the cues are drawn just after the fonts load
    return [f"tip without a dotted underline: {w!r}" for w in dict.fromkeys(page.evaluate(_TIP_JS))]


def _open(pw, url: str, width: int, dark: bool):
    """A browser page at ``url``, fonts loaded and every fold open.

    Parameters
    ----------
    pw : playwright.sync_api.Playwright
        The running Playwright.
    url : str
        The page's file or http URL.
    width : int
        Viewport width in pixels.
    dark : bool
        Use the dark colour scheme.

    Returns
    -------
    tuple
        (browser, page); the caller closes the browser.

    Raises
    ------
    NoBrowser
        The browser binary, or the system libraries it needs, are missing.
    """
    try:
        browser = pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001 - Playwright raises its own Error for every launch failure
        raise NoBrowser(_first_line(exc)) from exc
    page = browser.new_page(viewport={"width": width, "height": 900}, color_scheme="dark" if dark else "light")
    page.goto(url, wait_until="networkidle")
    page.evaluate("document.fonts.ready")
    page.evaluate(_OPEN_ALL)
    return browser, page


def check(page_path: str, out_dir: str) -> dict:
    """Measure and picture every figure on a page.

    Parameters
    ----------
    page_path : str
        The assembled html page.
    out_dir : str
        Folder for the figure pictures (created; old pictures removed).

    Returns
    -------
    dict
        ``figures`` (how many), ``problems`` (one line each, prefixed with the
        width and theme they showed at) and ``images`` (``path`` and ``alt``
        per figure, in page order).

    Raises
    ------
    NoBrowser
        Playwright is not installed or cannot start a browser. Any other
        exception is a bug in the check itself.
    """
    # Playwright is an optional extra, imported here so that its absence can
    # be told apart from a bug in the check.
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise NoBrowser(_first_line(exc)) from exc

    url = pathlib.Path(page_path).resolve().as_uri()
    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("figure_*.png"):
        old.unlink()

    found: list[str] = []
    images: list[dict] = []
    with sync_playwright() as pw:
        # --- desktop, light: overlap check and one picture per figure
        browser, page = _open(pw, url, DESKTOP_WIDTH, dark=False)
        figs = page.evaluate(_JS)
        found += [f"desktop, light: {line}" for line in problems(figs)]
        found += [f"desktop, light: {line}" for line in tip_problems(page)]
        for i, el in enumerate(page.locator(FIGURE_SELECTOR).all(), start=1):
            if not el.is_visible():
                continue
            path = out / f"figure_{i:02d}.png"
            el.scroll_into_view_if_needed()
            el.screenshot(path=str(path))
            images.append({"path": str(path.resolve()), "alt": el.get_attribute("aria-label") or ""})
        browser.close()

        # --- phone, dark: the overlap check only
        browser, page = _open(pw, url, PHONE_WIDTH, dark=True)
        found += [f"phone, dark: {line}" for line in problems(page.evaluate(_JS))]
        browser.close()
    return {"figures": len(figs), "problems": found, "images": images}


def _first_line(exc: BaseException) -> str:
    """An exception as one short line, e.g. ``"Error: Executable doesn't exist"``.

    Parameters
    ----------
    exc : BaseException
        The exception.

    Returns
    -------
    str
        Its type name and the first line of its message.
    """
    text = str(exc).splitlines()[0] if str(exc) else ""
    return f"{type(exc).__name__}: {text}"


def main() -> None:
    """Check the page named on the command line and print the result as JSON.

    Returns
    -------
    None
        Exits 3 when no browser is usable and 4 when the check itself broke,
        printing ``{"error": ...}`` either way.
    """
    if len(sys.argv) != 3:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        sys.exit(2)
    try:
        result = check(sys.argv[1], sys.argv[2])
    except NoBrowser as exc:
        print(json.dumps({"error": str(exc)}))
        sys.exit(3)
    except Exception as exc:  # noqa: BLE001 - a bug in the check: report it as one, never as a missing browser
        print(json.dumps({"error": _first_line(exc)}))
        sys.exit(4)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
