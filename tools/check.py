#!/usr/bin/env python3
"""Check the built site in _build/site.

* every local link and image points to a file that exists, and every #anchor to an id;
* every page marker's scan and typeset image exists;
* no LaTeX, no internal token and no HTML comment from the Markdown is left in the text;
* the transcriptions' text survives: every number of every table in the Markdown is in the HTML.

    pixi run check
"""
from __future__ import annotations

import collections
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "_build" / "site"


VOID = {"br", "img", "hr", "input", "meta", "link", "wbr", "source", "col", "area", "base", "embed", "track"}


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.refs: list[tuple[str, str]] = []      # (attribute, value)
        self.text: list[str] = []
        self.in_tx = 0
        self.depth = 0
        self.skip = 0
        self.literal = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.ids.add(a["id"])
        for k in ("href", "src", "data-scan", "data-typeset", "data-compare"):
            if a.get(k):
                self.refs.append((k, a[k]))
        if tag in ("script", "style"):
            self.skip += 1
        if self.in_tx:
            if tag in ("br", "td", "th", "p", "li"):
                self.text.append(" ")
            if tag not in VOID:
                self.depth += 1
        elif "class" in a and "tx" in a["class"].split():
            self.in_tx, self.depth = 1, 1
            self.literal = "tx-notes" in a["class"].split()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if tag in ("script", "style"):
            self.skip -= 1
        if self.in_tx:
            self.depth -= 1
            if self.depth == 0:
                self.in_tx = 0

    def handle_data(self, data):
        if self.in_tx and not self.skip:
            self.text.append(data)


def main() -> int:
    if not SITE.exists():
        print("no _build/site: run `pixi run build` first")
        return 1
    pages: dict[Path, Page] = {}
    for f in sorted(SITE.rglob("*.html")):
        p = Page()
        p.feed(f.read_text(encoding="utf-8"))
        pages[f.resolve()] = p
    problems: list[str] = []
    counts = collections.Counter()
    for f, p in pages.items():
        rel = f.relative_to(SITE.resolve())
        for attr, ref in p.refs:
            u = urlsplit(ref)
            if u.scheme in ("http", "https", "mailto") or ref.startswith("//"):
                counts["external"] += 1
                continue
            target = (f.parent / unquote(u.path)).resolve() if u.path else f
            if not target.exists():
                problems.append(f"{rel}: {attr}={ref!r}: no such file")
                continue
            counts["local"] += 1
            if u.fragment and target.suffix == ".html":
                tp = pages.get(target)
                if tp is not None and unquote(u.fragment) not in tp.ids:
                    problems.append(f"{rel}: {attr}={ref!r}: no #{u.fragment} in {target.name}")
                else:
                    counts["anchors"] += 1
        text = "".join(p.text)
        for pat, what in [] if p.literal else ((r"@@[A-Z]+", "internal token"), (r"\\[A-Za-z]{2,}", "LaTeX command"),
                          (r"<!--|-->", "HTML comment"), (r"\$\\", "math")):
            for m in re.finditer(pat, text):
                problems.append(f"{rel}: {what} left in the text: …{text[max(0, m.start() - 30):m.end() + 30]!r}…")
    # every number in every table of the Markdown appears in the HTML of its page
    for md in sorted((SITE / "md").rglob("*.md")):
        html_file = SITE / "read" / f"{md.stem}.html"
        if not html_file.exists():
            continue
        page_text = "".join(pages[html_file.resolve()].text)
        page_text = re.sub(r"\s+", " ", page_text)
        src = md.read_text(encoding="utf-8")
        src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
        missing = 0
        for line in src.splitlines():
            if not line.lstrip().startswith("|") or re.match(r"^\s*\|?\s*:?-{3,}", line):
                continue
            for cell in re.split(r"\||<br\s*/?>", line.strip().strip("|")):
                if "`" in cell:
                    continue            # raw LaTeX: its figures are checked by eye on the compare pages
                cell = re.sub(r"!\[[^\]]*\]\([^)]*\)|<[^>]+>|[*_]", " ", cell)
                for num in re.findall(r"\d+(?:[ \t]\d+)*[½⅓⅔¼¾⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞]?", cell):
                    counts["numbers"] += 1
                    if num not in page_text:
                        missing += 1
                        if missing <= 3:
                            problems.append(f"read/{md.stem}.html: table figures {num!r} not found in the text")
        if missing > 3:
            problems.append(f"read/{md.stem}.html: … {missing} table figures not found in all")
    print(f"{len(pages)} pages; {counts['local']} local links and images ({counts['anchors']} with anchors), "
          f"{counts['external']} external links, {counts['numbers']} table figures checked")
    for p in problems[:200]:
        print("  " + p)
    if len(problems) > 200:
        print(f"  … and {len(problems) - 200} more")
    print("OK" if not problems else f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
