"""Check a report page's figures for overlapping, clipped or mark-covering text.

Opens the page in headless Chromium (Playwright), waits for the web fonts,
and for every figure SVG (``svg.fig``, ``svg.rc``, ``svg.bc``) measures each
drawn text's box as the browser laid it out. It reports:

- two texts whose boxes overlap (more than a 1-unit sliver);
- a text that runs outside its figure;
- a text drawn over a data marker (dot or square) that isn't its own row's.

The gallery (`_figure_gallery.py`) is checked this way in the tests when
Playwright and a browser are installed, and a built report can be checked
the same way by hand.

Usage::

    python scripts/_figure_geometry.py PAGE.html [--width 900] [--dark]

Exit status 1 when anything is found, with one line per problem.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

# Measured in the page: for each figure, every visible text's box and every
# marker's box, in CSS pixels relative to the figure.
_JS = """
() => {
  const out = [];
  // Boxes in the figure's own units (so a phone-width page, which shrinks the
  // figure, is judged the same as a wide one). A text's box is trimmed to its
  // glyphs: the browser's box spans the font's full ascent and descent, so
  // stacked lines at a normal line height would otherwise always "overlap".
  let s = 1;
  const box = (el, o, isText) => { const r = el.getBoundingClientRect();
    let b = {x: (r.left - o.left) / s, y: (r.top - o.top) / s, w: r.width / s, h: r.height / s};
    if (isText) b = {x: b.x, y: b.y + 0.18 * b.h, w: b.w, h: 0.70 * b.h};
    return b; };
  document.querySelectorAll('svg.fig, svg.rc, svg.bc, figure.chart svg').forEach((svg, i) => {
    const o = svg.getBoundingClientRect();
    s = o.width / (svg.viewBox.baseVal.width || o.width);
    const sect = svg.closest('[data-case]');
    const name = sect ? sect.dataset.case : (svg.getAttribute('aria-label') || `figure ${i + 1}`);
    const texts = [], marks = [];
    svg.querySelectorAll('text').forEach(t => {
      if (!t.textContent.trim()) return;
      const b = box(t, o, true);
      if (b.w === 0 || b.h === 0) return;
      // The row group a text belongs to, so a value can sit on its own marker.
      const g = t.closest('.tipped, .lg');
      texts.push({...b, s: t.textContent.trim().slice(0, 40), g: g ? [...svg.querySelectorAll('.tipped, .lg')].indexOf(g) : -1,
                  lg: !!t.closest('.lgd, .legend')});
    });
    svg.querySelectorAll('circle, rect.ctl').forEach(m => {
      if (m.closest('.lgd, .legend') || m.classList.contains('hit')) return;
      const g = m.closest('.tipped, .lg');
      marks.push({...box(m, o, false), g: g ? [...svg.querySelectorAll('.tipped, .lg')].indexOf(g) : -1});
    });
    out.push({name, w: o.width / s, h: o.height / s, texts, marks});
  });
  return out;
}
"""


def _overlap(a: dict, b: dict, slack: float = 1.0) -> bool:
    """Whether two boxes overlap by more than ``slack`` pixels each way."""
    return (
        min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"]) > slack
        and min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"]) > slack
    )


def problems(figs: list[dict]) -> list[str]:
    """Turn measured boxes into problem lines.

    Parameters
    ----------
    figs : list[dict]
        As returned by the page script: per figure, its size, texts and marks.

    Returns
    -------
    list[str]
        One line per problem, e.g. ``profile: extremes: "100%" overlaps "0%"``.
    """
    out = []
    for f in figs:
        ts = f["texts"]
        for i, a in enumerate(ts):
            if a["x"] < -1 or a["y"] < -1 or a["x"] + a["w"] > f["w"] + 1 or a["y"] + a["h"] > f["h"] + 1:
                out.append(f'{f["name"]}: "{a["s"]}" runs outside the figure')
            for b in ts[i + 1 :]:
                if _overlap(a, b):
                    out.append(f'{f["name"]}: "{a["s"]}" overlaps "{b["s"]}"')
            if a["lg"]:
                continue
            for m in f["marks"]:
                # A text may touch its own group's marker (a value beside its dot).
                if m["g"] != -1 and m["g"] == a["g"]:
                    continue
                if _overlap(a, m, slack=1.5):
                    out.append(f'{f["name"]}: "{a["s"]}" covers a marker')
                    break
    return out


def measure(page: str, width: int = 900, dark: bool = False) -> list[dict]:
    """Open the page and measure every figure.

    Parameters
    ----------
    page : str
        Path or URL of the html page.
    width : int
        Viewport width in pixels.
    dark : bool
        Use the dark colour scheme.

    Returns
    -------
    list[dict]
        Per figure: ``name``, ``w``, ``h``, ``texts`` and ``marks``.
    """
    from playwright.sync_api import sync_playwright

    url = page if page.startswith("http") else pathlib.Path(page).resolve().as_uri()
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page(viewport={"width": width, "height": 900}, color_scheme="dark" if dark else "light")
        pg.goto(url, wait_until="networkidle")
        pg.evaluate("document.fonts.ready")
        figs = pg.evaluate(_JS)
        b.close()
    return figs


def main() -> None:
    """Measure a page and print its figures' problems."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("page")
    ap.add_argument("--width", type=int, default=900)
    ap.add_argument("--dark", action="store_true")
    ap.add_argument("--json", action="store_true", help="print the raw measurements")
    a = ap.parse_args()
    figs = measure(a.page, a.width, a.dark)
    if a.json:
        print(json.dumps(figs, indent=1))
        return
    found = problems(figs)
    print(f"{len(figs)} figures checked, {len(found)} problems")
    for line in found:
        print(" ", line)
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
