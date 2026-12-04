#!/usr/bin/env python3
"""Build the site into _build/site.

    pixi run build        # everything; downloads the four scanned volumes on first use
    pixi run serve        # then open the address it prints (port 8000, or the next free one)

The steps can also be run one by one (each skips what is up to date):

    python tools/build.py fetch [--from DIR]   # the scanned volumes, into book/
    python tools/build.py facsimiles           # typeset the page-by-page transcriptions
    python tools/build.py images               # page images of the scans and of the typeset pages
    python tools/build.py site                 # the HTML
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import facsimile  # noqa: E402
import mdhtml  # noqa: E402

BOOK = ROOT / "book"
TEXT = ROOT / "transcriptions"
WEB = ROOT / "web"
BUILD = ROOT / "_build"
CACHE = BUILD / "cache"
SITE = BUILD / "site"
PAGE_WIDTH = 1400          # pixels, both for the scans and for the typeset pages
SCAN_QUALITY = 68          # WebP quality of the scans
JOBS = max(1, (os.cpu_count() or 4) - 2)

KIND_LABEL = {
    "sun": "Sun", "moon": "Moon", "sun-moon": "Sun and Moon", "supplement": "Supplement",
    "figures": "Drawings", "editorial": "Corrigenda", "context": "Instrument note", "notes": "Readings to check",
}


def log(msg: str) -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------------------
# Volumes and documents
# ---------------------------------------------------------------------------

@dataclass
class Volume:
    number: int
    roman: str
    thesaurus: str
    year: int
    covers: str
    places: str
    contents: str
    identifier: str
    pdf_pages: int
    offset: int
    bytes: int
    md5: str
    sha1: str
    sha256: str
    scan_library: str
    scan_sponsor: str
    scan_date: str
    ppi: int

    @property
    def path(self) -> Path:
        return BOOK / f"{self.identifier}.pdf"

    @property
    def details_url(self) -> str:
        return f"https://archive.org/details/{self.identifier}"

    @property
    def download_url(self) -> str:
        return f"https://archive.org/download/{self.identifier}/{self.identifier}.pdf"

    def page_url(self, pdf_page: int) -> str:
        """The page in the Internet Archive's reader (its index counts from 0)."""
        return f"https://archive.org/details/{self.identifier}/page/n{pdf_page - 1}/mode/1up"

    def printed(self, pdf_page: int) -> int | None:
        p = pdf_page - self.offset
        return p if p > 0 else None


@dataclass
class Doc:
    file: str
    kind: str
    volume: Volume
    years: list[int]
    title: str
    summary: str = ""
    pages: tuple[int, int] | None = None
    facsimile: bool = False
    header_year: str = ""
    plain_first_page: bool = False
    rendered: mdhtml.Rendered | None = None
    typeset: dict[int, list[int]] = field(default_factory=dict)   # printed page -> typeset page indices (1-based)
    typeset_count: int = 0
    compare_pages: list[int] = field(default_factory=list)

    @property
    def stem(self) -> str:
        return Path(self.file).stem

    @property
    def src(self) -> Path:
        return TEXT / self.file

    @property
    def year(self) -> int:
        return self.years[0]

    @property
    def label(self) -> str:
        return KIND_LABEL[self.kind]

    @property
    def page_range(self) -> str:
        if self.pages:
            a, b = self.pages
            return f"Tomus {self.volume.roman}, p. {a}" if a == b else f"Tomus {self.volume.roman}, pp. {a}–{b}"
        if self.rendered and self.rendered.pages:
            nums = sorted({int(p.printed) for p in self.rendered.pages if p.printed and p.printed.isdigit()})
            if nums:
                return f"Tomus {self.volume.roman}, " + compress_ranges(nums)
        return f"Tomus {self.volume.roman}"


def compress_ranges(nums: list[int]) -> str:
    out, start, prev = [], None, None
    for n in nums + [None]:
        if start is None:
            start = prev = n
        elif n is not None and n == prev + 1:
            prev = n
        else:
            out.append(f"{start}" if start == prev else f"{start}–{prev}")
            start = prev = n
    return ("p. " if len(nums) == 1 else "pp. ") + ", ".join(out)


def mirror() -> dict:
    """The release of this repository that holds a copy of the volumes (sources/volumes.toml)."""
    return tomllib.loads((ROOT / "sources" / "volumes.toml").read_text()).get("mirror", {})


def mirror_url(vol: "Volume") -> str | None:
    m = mirror()
    if not m:
        return None
    return f"https://github.com/{m['repository']}/releases/download/{m['release']}/{vol.identifier}.pdf"


def load() -> tuple[dict[int, Volume], list[Doc]]:
    vols = {v["number"]: Volume(**v) for v in tomllib.loads((ROOT / "sources" / "volumes.toml").read_text())["volume"]}
    docs = []
    for d in tomllib.loads((TEXT / "catalog.toml").read_text())["doc"]:
        d = dict(d)
        d["volume"] = vols[d["volume"]]
        if "pages" in d:
            d["pages"] = tuple(d["pages"])
        docs.append(Doc(**d))
    listed = {d.file for d in docs}
    on_disk = {str(p.relative_to(TEXT)) for p in TEXT.rglob("*.md")}
    if on_disk - listed:
        raise SystemExit(f"not in transcriptions/catalog.toml: {sorted(on_disk - listed)}")
    if listed - on_disk:
        raise SystemExit(f"listed in catalog.toml but missing: {sorted(listed - on_disk)}")
    return vols, docs


# ---------------------------------------------------------------------------
# fetch: the four scanned volumes
# ---------------------------------------------------------------------------

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verified(vol: Volume) -> bool:
    """True if book/ holds the right file (checked once, then remembered by size and mtime)."""
    p = vol.path
    if not p.exists() or p.stat().st_size != vol.bytes:
        return False
    stamp = BOOK / f".{vol.identifier}.verified"
    sig = f"{vol.sha256} {p.stat().st_size} {p.stat().st_mtime_ns}"
    if stamp.exists() and stamp.read_text() == sig:
        return True
    if sha256_file(p) != vol.sha256:
        return False
    stamp.write_text(sig)
    return True


def _download(url: str, dst: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "tycho-notebooks build"})
    with urllib.request.urlopen(req, timeout=60) as r, dst.open("wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)


def _gh_download(vol: Volume, dst: Path) -> None:
    """The release asset through the GitHub CLI: works while the repository is private."""
    m = mirror()
    gh = shutil.which("gh")
    if not m or gh is None:
        raise OSError("no GitHub CLI")
    r = subprocess.run([gh, "release", "download", m["release"], "--repo", m["repository"],
                        "--pattern", f"{vol.identifier}.pdf", "--output", str(dst), "--clobber"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise OSError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else f"gh exited {r.returncode}")


def sources(vol: Volume, from_dir: Path | None):
    """Where a volume can come from, in order: a local directory, our release, the Internet Archive."""
    if from_dir is not None:
        yield f"copying from {from_dir}", lambda dst: shutil.copyfile(from_dir / vol.path.name, dst)
    url = mirror_url(vol)
    if url:
        yield f"downloading {url}", lambda dst: _download(url, dst)
        yield f"downloading release {mirror()['release']} with the GitHub CLI", lambda dst: _gh_download(vol, dst)
    yield f"downloading {vol.download_url}", lambda dst: _download(vol.download_url, dst)


def fetch(vols: dict[int, Volume], from_dir: Path | None = None) -> None:
    BOOK.mkdir(exist_ok=True)
    for v in vols.values():
        if verified(v):
            log(f"book/{v.path.name}: ok")
            continue
        if v.path.is_symlink():
            v.path.unlink()
        part = v.path.with_suffix(".part")
        failures = []
        for what, get in sources(v, from_dir):
            log(f"book/{v.path.name}: {what} ({v.bytes / 1e6:.0f} MB)")
            try:
                get(part)
            except (OSError, ValueError) as e:      # unreachable, not found, no access
                failures.append(f"{what}: {e}")
                log(f"  failed: {e}")
                part.unlink(missing_ok=True)
                continue
            if sha256_file(part) == v.sha256:
                break
            failures.append(f"{what}: wrong sha256")
            log("  failed: the file does not match its sha256 in sources/volumes.toml")
            part.unlink()
        else:
            raise SystemExit(f"{v.path.name}: could not be fetched:\n  " + "\n  ".join(failures))
        part.replace(v.path)
        verified(v)
        log(f"book/{v.path.name}: ok")


def need_volumes(vols: dict[int, Volume]) -> None:
    missing = [v.path.name for v in vols.values() if not verified(v)]
    if missing:
        raise SystemExit(f"missing or wrong in book/: {missing}; run `pixi run fetch` first")


# ---------------------------------------------------------------------------
# facsimiles: typeset the page-by-page transcriptions
# ---------------------------------------------------------------------------

def facsimile_key(doc: Doc) -> str:
    h = hashlib.sha256()
    h.update(doc.src.read_bytes())
    h.update((ROOT / "tools" / "facsimile.py").read_bytes())
    h.update((ROOT / "tools" / "latex" / "preamble.tex").read_bytes())
    h.update(json.dumps([doc.pages, doc.header_year, doc.plain_first_page, doc.volume.offset]).encode())
    for m in re.finditer(r"!\[[^\]]*\]\(([^)]+)\)", doc.src.read_text(encoding="utf-8")):
        img = (doc.src.parent / m.group(1))
        if img.exists():
            h.update(img.read_bytes())
    return h.hexdigest()


def typeset_paths(doc: Doc) -> tuple[Path, Path, Path]:
    d = CACHE / "typeset"
    return d / f"{doc.stem}.pdf", d / f"{doc.stem}.tex", d / f"{doc.stem}.key"


def build_facsimile(doc: Doc) -> str:
    pdf, tex, keyfile = typeset_paths(doc)
    key = facsimile_key(doc)
    if pdf.exists() and keyfile.exists() and keyfile.read_text() == key:
        return f"{doc.stem}: up to date"
    t0 = time.time()
    try:
        facsimile.build(doc.src, pdf, start_page=doc.pages[0], year=doc.header_year,
                        plain_first_page=doc.plain_first_page, offset=doc.volume.offset, tex_out=tex)
    except SystemExit as e:
        raise RuntimeError(f"{doc.stem}: {e}") from None
    keyfile.write_text(key)
    return f"{doc.stem}: typeset in {time.time() - t0:.0f} s"


def facsimiles(docs: list[Doc]) -> None:
    (CACHE / "typeset").mkdir(parents=True, exist_ok=True)
    todo = [d for d in docs if d.facsimile]
    failed = []
    with cf.ThreadPoolExecutor(max_workers=JOBS) as ex:
        futs = {ex.submit(build_facsimile, d): d for d in todo}
        for f in cf.as_completed(futs):
            try:
                log("  " + f.result())
            except Exception as e:   # report all failures at the end
                failed.append(str(e))
    if failed:
        raise SystemExit("typesetting failed:\n" + "\n".join(failed))


def read_typeset(doc: Doc) -> None:
    """Which typeset pages carry which printed page (the /TychoPage key)."""
    import fitz
    pdf, _, _ = typeset_paths(doc)
    if not pdf.exists():
        return
    with fitz.open(pdf) as d:
        doc.typeset_count = d.page_count
        doc.typeset = {}
        for i in range(d.page_count):
            kind, val = d.xref_get_key(d[i].xref, "TychoPage")
            if kind == "string" and val.isdigit():
                doc.typeset.setdefault(int(val), []).append(i + 1)


# ---------------------------------------------------------------------------
# images: the scans and the typeset pages
# ---------------------------------------------------------------------------

def scan_image_rel(vol: int, pdf_page: int) -> str:
    return f"img/scan/{vol}/{pdf_page:04d}.webp"


def typeset_image_rel(doc: Doc, index: int) -> str:
    return f"img/typeset/{doc.stem}/{index:03d}.webp"


def _render_scans(volume_path: str, jobs: list[tuple[int, str]]) -> int:
    import fitz
    from PIL import Image
    n = 0
    with fitz.open(volume_path) as d:
        for pdf_page, out in jobs:
            page = d[pdf_page - 1]
            z = PAGE_WIDTH / page.rect.width
            pix = page.get_pixmap(matrix=fitz.Matrix(z, z), colorspace=fitz.csGRAY, alpha=False)
            im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
            Path(out).parent.mkdir(parents=True, exist_ok=True)
            tmp = out + ".tmp"
            im.save(tmp, "WEBP", quality=SCAN_QUALITY, method=6)
            os.replace(tmp, out)
            n += 1
    return n


def _render_typeset(pdf_path: str, outdir: str, key: str) -> int:
    import fitz
    from PIL import Image
    out = Path(outdir)
    if (out / ".key").exists() and (out / ".key").read_text() == key:
        return 0
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    with fitz.open(pdf_path) as d:
        for i in range(d.page_count):
            page = d[i]
            z = PAGE_WIDTH / page.rect.width
            pix = page.get_pixmap(matrix=fitz.Matrix(z, z), colorspace=fitz.csGRAY, alpha=False)
            im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
            im = im.quantize(colors=8, dither=Image.Dither.NONE).convert("L")
            im.save(out / f"{i + 1:03d}.webp", "WEBP", lossless=True, method=6)
    (out / ".key").write_text(key)
    return len(list(out.glob("*.webp")))


def scan_pages_needed(docs: list[Doc]) -> dict[int, set[int]]:
    need: dict[int, set[int]] = {}
    for doc in docs:
        s = need.setdefault(doc.volume.number, set())
        for p in doc.rendered.pages if doc.rendered else []:
            s.add(p.pdf_page)
        for printed in doc.compare_pages:
            s.add(printed + doc.volume.offset)
    return need


def images(vols: dict[int, Volume], docs: list[Doc]) -> None:
    need = scan_pages_needed(docs)
    jobs: list[tuple[str, list[tuple[int, str]]]] = []
    for vol, pages in sorted(need.items()):
        todo = []
        for p in sorted(pages):
            out = SITE / scan_image_rel(vol, p)
            if not out.exists():
                todo.append((p, str(out)))
        for k in range(0, len(todo), 12):
            jobs.append((str(vols[vol].path), todo[k:k + 12]))
    t0 = time.time()
    with cf.ProcessPoolExecutor(max_workers=JOBS) as ex:
        done = sum(f.result() for f in [ex.submit(_render_scans, *j) for j in jobs])
        total = sum(len(v) for v in need.values())
        log(f"  scans: {total} pages, {done} rendered now ({time.time() - t0:.0f} s)")
        t0 = time.time()
        futs = []
        for doc in docs:
            if doc.facsimile:
                pdf, _, keyfile = typeset_paths(doc)
                futs.append(ex.submit(_render_typeset, str(pdf), str(SITE / "img" / "typeset" / doc.stem),
                                      keyfile.read_text()))
        done = sum(f.result() for f in futs)
        log(f"  typeset pages: {done} rendered now ({time.time() - t0:.0f} s)")


def extract_original(doc: Doc) -> Path:
    """The scanned pages of a page-by-page transcription, as one PDF."""
    from pypdf import PdfReader, PdfWriter
    out = CACHE / "original" / f"{doc.stem}.pdf"
    if out.exists() and out.stat().st_mtime > doc.volume.path.stat().st_mtime:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    reader = PdfReader(str(doc.volume.path))
    writer = PdfWriter()
    for printed in doc.compare_pages:
        writer.add_page(reader.pages[printed + doc.volume.offset - 1])
    with out.open("wb") as f:
        writer.write(f)
    return out


# ---------------------------------------------------------------------------
# site
# ---------------------------------------------------------------------------

def render_markdown(docs: list[Doc]) -> None:
    by_file = {Path(d.file).name: d for d in docs}

    for doc in docs:
        vol = doc.volume
        typeset_first = {}

        def page_marker(page: mdhtml.Page, first: bool, doc=doc, vol=vol) -> str:
            printed = page.printed
            label = f"p. {printed}" if printed else f"PDF p. {page.pdf_page}"
            attrs = {
                "id": page.anchor,
                "data-scan": "../" + scan_image_rel(vol.number, page.pdf_page),
                "data-label": f"Tomus {vol.roman}, {label}" + (f" (PDF p. {page.pdf_page})" if printed else ""),
                "data-archive": vol.page_url(page.pdf_page),
            }
            if doc.facsimile and printed and printed.isdigit() and int(printed) in doc.typeset:
                attrs["data-typeset"] = "../" + typeset_image_rel(doc, doc.typeset[int(printed)][0])
                attrs["data-compare"] = f"../compare/{doc.stem}.html#p{printed}"
            a = " ".join(f'{k}="{html.escape(v)}"' for k, v in attrs.items())
            detail = f'<span class="pb-detail">{html.escape(page.detail)}</span>' if page.detail else ""
            return (f'<div class="pb{" pb-first" if first else ""}" {a}><span class="pb-line"></span>'
                    f'<button class="pb-label" type="button" title="Show the scan of this page">{html.escape(label)}</button>'
                    f'{detail}<span class="pb-line"></span></div>\n')

        def link(href: str) -> str:
            name = href.split("#")[0]
            if name.endswith(".md") and Path(name).name in by_file:
                frag = ("#" + href.split("#", 1)[1]) if "#" in href else ""
                return f"{by_file[Path(name).name].stem}.html{frag}"
            return href

        def image(src: str) -> str:
            return "../" + src if src.startswith("figures/") else src

        def link_doc(name: str) -> str | None:
            d = by_file.get(Path(name).name)
            return f"{d.stem}.html" if d else None

        doc.rendered = mdhtml.render(
            doc.src.read_text(encoding="utf-8"), volume=vol.number, offset=vol.offset,
            start_page=doc.pages[0] if doc.pages else None, facsimile=doc.facsimile,
            page_marker=page_marker, link=link, image=image, link_doc=link_doc,
            literal_code=doc.kind == "notes")


def compare_pages_of(doc: Doc) -> list[int]:
    pages = set(range(doc.pages[0], doc.pages[1] + 1)) if doc.pages else set()
    if doc.rendered:
        for p in doc.rendered.pages:
            if p.printed and p.printed.isdigit():
                pages.add(int(p.printed))
    pages |= set(doc.typeset)
    return sorted(pages)


def jinja_env():
    import jinja2
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(WEB / "templates"), autoescape=True,
                             trim_blocks=True, lstrip_blocks=True)
    env.filters["thousands"] = lambda n: f"{n:,}"
    return env


def content_page(name: str) -> tuple[str, str, list[tuple[int, str, str]]]:
    """A prose page of web/content: (title, html, toc)."""
    from markdown_it import MarkdownIt
    text = (WEB / "content" / f"{name}.md").read_text(encoding="utf-8")
    md = MarkdownIt("commonmark", {"html": True, "typographer": True}).enable(["table", "strikethrough"])
    tokens = md.parse(text)
    toc, title, used = [], "", set()
    for i, t in enumerate(tokens):
        if t.type == "heading_open":
            txt = tokens[i + 1].content
            if t.tag == "h1" and not title:
                title = txt
                t.hidden = tokens[i + 1].hidden = tokens[i + 2].hidden = True
                tokens[i + 1].children = []
                continue
            hid = mdhtml.slugify(txt)
            while hid in used:
                hid += "-x"
            used.add(hid)
            t.attrSet("id", hid)
            if t.tag == "h2":
                toc.append((2, hid, txt))
    body = md.renderer.render([t for t in tokens if not t.hidden], md.options, {})
    return title, body, toc


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def site(vols: dict[int, Volume], docs: list[Doc]) -> None:
    env = jinja_env()
    SITE.mkdir(parents=True, exist_ok=True)
    shutil.copytree(WEB / "static", SITE / "assets", dirs_exist_ok=True)
    shutil.copytree(TEXT / "figures", SITE / "figures", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("*.json"))
    for doc in docs:
        dst = SITE / "md" / doc.file
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(doc.src, dst)
    shutil.copyfile(TEXT / "catalog.toml", SITE / "md" / "catalog.toml")

    for doc in docs:
        if doc.facsimile:
            pdf, tex, _ = typeset_paths(doc)
            (SITE / "pdf").mkdir(parents=True, exist_ok=True)
            (SITE / "tex").mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pdf, SITE / "pdf" / f"{doc.stem}.pdf")
            shutil.copyfile(extract_original(doc), SITE / "pdf" / f"{doc.stem}.scan.pdf")
            shutil.copyfile(tex, SITE / "tex" / f"{doc.stem}.tex")

    years = sorted({d.year for d in docs})
    by_year = {y: [d for d in docs if d.year == y] for y in years}
    main_docs = [d for d in docs if d.kind != "notes"]
    notes_by_year = {d.year: d for d in docs if d.kind == "notes"}
    stats = {
        "documents": len(main_docs),
        "facsimiles": sum(1 for d in docs if d.facsimile),
        "printed_pages": sum(len(d.compare_pages) for d in docs if d.facsimile),
        "years": f"{min(d.year for d in main_docs)}–{max(d.year for d in main_docs)}",
        "scan_pages": sum(len(v) for v in scan_pages_needed(docs).values()),
    }
    common = {"vols": vols, "docs": docs, "by_year": by_year, "years": years, "stats": stats,
              "notes_by_year": notes_by_year, "KIND_LABEL": KIND_LABEL, "built": time.strftime("%Y-%m-%d")}

    def page(template: str, out: str, root: str = "", **ctx) -> None:
        write(SITE / out, env.get_template(template).render(root=root, page_id=out, **common, **ctx))

    page("index.html", "index.html")
    for name in ("about", "conventions", "inventory"):
        title, body, toc = content_page(name)
        page("prose.html", f"{name}.html", title=title, body=body, toc=toc, name=name)
    page("volumes.html", "volumes.html", page_map=page_map(vols, docs), mirror_url=mirror_url)
    page("search.html", "search.html")
    for doc in docs:
        page("source.html", f"source/{doc.stem}.html", root="../", doc=doc,
             source=doc.src.read_text(encoding="utf-8"))
    for doc in docs:
        siblings = [d for d in by_year[doc.year] if d is not doc and d.kind != "notes"]
        page("read.html", f"read/{doc.stem}.html", root="../", doc=doc, siblings=siblings,
             notes=notes_by_year.get(doc.year) if doc.kind != "notes" else None)
        if doc.facsimile:
            pairs = []
            for printed in doc.compare_pages:
                pdf = printed + doc.volume.offset
                pairs.append({
                    "printed": printed, "pdf": pdf,
                    "scan": "../" + scan_image_rel(doc.volume.number, pdf),
                    "archive": doc.volume.page_url(pdf),
                    "typeset": ["../" + typeset_image_rel(doc, i) for i in doc.typeset.get(printed, [])],
                })
            page("compare.html", f"compare/{doc.stem}.html", root="../", doc=doc, pairs=pairs)
    search_index(docs)
    (SITE / ".nojekyll").write_text("")


def page_map(vols: dict[int, Volume], docs: list[Doc]) -> dict[int, list[dict]]:
    """For every PDF page of each volume: which document (if any) transcribes it."""
    owner: dict[tuple[int, int], tuple[str, Doc, str]] = {}
    for doc in docs:
        if doc.kind == "notes":
            continue
        if doc.facsimile:
            for printed in doc.compare_pages:
                pdf = printed + doc.volume.offset
                owner.setdefault((doc.volume.number, pdf), ("t", doc, f"p{printed}"))
    for doc in docs:
        if doc.kind == "notes" or not doc.rendered:
            continue
        for p in doc.rendered.pages:
            owner.setdefault((doc.volume.number, p.pdf_page), ("s", doc, p.anchor))
    out = {}
    for n, v in vols.items():
        cells = []
        for pdf in range(1, v.pdf_pages + 1):
            printed = v.printed(pdf)
            o = owner.get((n, pdf))
            label = f"p. {printed}" if printed else "front matter"
            if o:
                kind, doc, anchor = o
                cells.append({"c": kind, "href": f"read/{doc.stem}.html#{anchor}",
                              "title": f"{label} (PDF p. {pdf}): {doc.title}"})
            else:
                cells.append({"c": "", "href": v.page_url(pdf), "title": f"{label} (PDF p. {pdf}): not transcribed; opens archive.org"})
        out[n] = cells
    return out


def search_index(docs: list[Doc]) -> None:
    entries = []
    for i, doc in enumerate(docs):
        for anchor, heading, text in doc.rendered.sections:
            entries.append([i, anchor, heading, text])
    data = {"docs": [{"t": d.title, "u": f"read/{d.stem}.html", "k": d.label, "y": d.year} for d in docs],
            "s": entries}
    write(SITE / "assets" / "search-index.js",
          "window.TYCHO_INDEX=" + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n")


# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", nargs="?", default="all", choices=["all", "fetch", "facsimiles", "images", "site"])
    ap.add_argument("--from", dest="from_dir", type=Path, help="copy the volumes from this directory instead of downloading")
    args = ap.parse_args(argv)
    vols, docs = load()
    t0 = time.time()
    if args.step in ("all", "fetch"):
        log("Fetching the scanned volumes")
        fetch(vols, args.from_dir)
        if args.step == "fetch":
            return 0
    need_volumes(vols)
    if args.step in ("all", "facsimiles"):
        log("Typesetting the page-by-page transcriptions")
        facsimiles(docs)
        if args.step == "facsimiles":
            return 0
    for doc in docs:
        read_typeset(doc)
    render_markdown(docs)
    for doc in docs:
        doc.compare_pages = compare_pages_of(doc) if doc.facsimile else []
    if args.step in ("all", "images"):
        log("Rendering the page images")
        images(vols, docs)
    if args.step in ("all", "site"):
        log("Writing the site")
        site(vols, docs)
        log(f"  {sum(1 for _ in SITE.rglob('*.html'))} pages in {SITE.relative_to(ROOT)}")
    log(f"Done in {time.time() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
