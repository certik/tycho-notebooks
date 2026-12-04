#!/usr/bin/env python3
"""Typeset a Markdown transcription as a PDF that resembles the printed
edition page for page (Tectonic/XeLaTeX).

Pipeline:

    md_text
      → mistletoe.Document          (library Markdown parser)
      → IR blocks                   (classify Paragraph variants:
                                     SpanningTitle / DateHeading /
                                     ItalicHeading / ColumnBreak /
                                     Footnote / Paragraph / Table)
      → resolve_footnotes           (turn ¹²³ glyphs into FootnoteMark
                                     IR nodes bound to footnote bodies)
      → render_latex                (dispatch-table walk over the IR,
                                     carrying a RenderContext so
                                     footnote emission is aware of the
                                     enclosing tabular)

The LaTeX preamble and the block-level macros live in
``templates/preamble.tex``.

Pages: ``<!-- page -->`` starts the next printed page, and a source
locator (``<!-- source: book/operaomniaeditidNNbrahuoft.pdf; ...; PDF page
N -->``) moves to that page if it is a later one.  Every page gets the
printed page number of the original and a named PDF destination ``pN``, so
that each typeset page can be paired with its scan.  All other HTML comments
are editorial and are not typeset.

Usage:
    python tools/facsimile.py transcriptions/bookXI_moon_1586_pp19-29.md out.pdf \\
        --start-page 19 --year 1586 --offset 14
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from mistletoe import Document
from mistletoe import block_token, span_token


# ---------------------------------------------------------------------------
# LaTeX escaping
# ---------------------------------------------------------------------------

_LATEX_SPECIALS = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    "ᵍ": r"\textsuperscript{g}",
    "ᴹ": r"\textsuperscript{M}",
}


def _is_greek(ch: str) -> bool:
    return "\u0370" <= ch <= "\u03ff" or "\u1f00" <= ch <= "\u1fff"


def latex_escape(text: str) -> str:
    """Escape LaTeX specials.  Runs of Greek letters are wrapped in
    ``\\greekfont`` because the main font has no polytonic Greek."""
    out: list[str] = []
    in_greek = False
    for ch in text:
        g = _is_greek(ch)
        if g and not in_greek:
            out.append(r"{\greekfont ")
        elif in_greek and not g:
            out.append("}")
        in_greek = g
        out.append(_LATEX_SPECIALS.get(ch, ch))
    if in_greek:
        out.append("}")
    return "".join(out)


# ---------------------------------------------------------------------------
# Intermediate representation
# ---------------------------------------------------------------------------
#
# Inline nodes live inside blocks.  They are trees (Bold/Italic hold
# children) but deliberately simple: Markdown emphasis carries no
# attributes beyond its contents.


@dataclass
class Text:
    value: str


@dataclass
class Bold:
    children: list["Inline"]


@dataclass
class Italic:
    children: list["Inline"]


@dataclass
class Underline:
    children: list["Inline"]


@dataclass
class RawTeX:
    """A Markdown code span ``(`...`)`` is passed through as raw LaTeX."""
    value: str


@dataclass
class ImageRef:
    """A Markdown image (a crop of the original page)."""
    src: str
    alt: str


@dataclass
class LineBreak:
    """Explicit hard break: rendered as ``\\\\`` in paragraphs."""


@dataclass
class FootnoteMark:
    n: int
    body: list["Inline"]


Inline = "Text | Bold | Italic | Underline | RawTeX | LineBreak | FootnoteMark"


# Blocks ---------------------------------------------------------------------


@dataclass
class SpanningTitle:
    text: list[Inline]
    level: int = 1


@dataclass
class DateHeading:
    text: list[Inline]


@dataclass
class ItalicHeading:
    text: list[Inline]


@dataclass
class ColumnBreak:
    pass


@dataclass
class PageBreak:
    """``<!-- page -->``: the next printed page."""


@dataclass
class PageMark:
    """A source locator: the content that follows is on this PDF page."""
    pdf_page: int


@dataclass
class LayoutBreak:
    """Switches the column layout.  mode ∈ {"onecol","twocol"}.

    - onecol: end the current multicols and disable auto-open so
      subsequent blocks render full-width until the next twocol.
    - twocol: re-enable multicols; a fresh multicols is started at
      the next content block.
    """
    mode: str


@dataclass
class RawTeXBlock:
    """Block that inserts literal LaTeX into the output stream."""
    code: str


@dataclass
class Paragraph:
    inlines: list[Inline]
    italic: bool = False


@dataclass
class FootnoteBlock:
    """Unresolved footnote paragraph, consumed by resolve_footnotes."""
    mark: str
    inlines: list[Inline]


@dataclass
class Cell:
    """A parsed table cell keeps both the inline tree (for rendering
    free-text content) and the reconstructed Markdown source (for
    layout analysis: numeric-token splitting, fraction alignment,
    italic-wrapping detection)."""
    inlines: list[Inline]
    raw: str


@dataclass
class Table:
    header: list[Cell] | None      # None if the markdown header was all-empty
    rows: list[list[Cell]]
    ncols: int


Block = (
    "SpanningTitle | DateHeading | ItalicHeading | ColumnBreak | "
    "Paragraph | FootnoteBlock | Table"
)


# ---------------------------------------------------------------------------
# Stage 1: mistletoe AST → IR blocks
# ---------------------------------------------------------------------------

_FOOTNOTE_MARKS = "¹²³⁴⁵⁶⁷⁸⁹"
_FOOTNOTE_START_RE = re.compile(rf"^([{_FOOTNOTE_MARKS}])\s+(.*)$", re.S)
_MARK_TO_N = {m: i + 1 for i, m in enumerate(_FOOTNOTE_MARKS)}


def _span_to_inlines(node, *, in_paragraph: bool = True) -> list[Inline]:
    """Convert a mistletoe span-token subtree to a list of IR inlines."""
    out: list[Inline] = []
    for child in getattr(node, "children", None) or []:
        out.extend(_span_to_inlines_single(child, in_paragraph=in_paragraph))
    return out


_INLINE_HTML_RE = re.compile(r"<br\s*/?>|<u>(.*?)</u>", re.I | re.S)


def _split_br(s: str) -> list[Inline]:
    """Split raw text on inline HTML helpers used in pipe-table cells.

    ``mistletoe`` leaves ``<br>`` and ``<u>...</u>`` as raw text in table
    cells, so we recognize those tiny Markdown-HTML helpers here instead
    of requiring raw LaTeX in the transcription.
    """
    out: list[Inline] = []
    pos = 0
    for m in _INLINE_HTML_RE.finditer(s):
        if m.start() > pos:
            out.append(Text(s[pos:m.start()]))
        tag = m.group(0)
        if tag.lower().startswith("<br"):
            out.append(LineBreak())
        else:
            out.append(Underline([Text(m.group(1) or "")]))
        pos = m.end()
    if pos < len(s):
        out.append(Text(s[pos:]))
    return out


def _span_to_inlines_single(child, *, in_paragraph: bool) -> list[Inline]:
    if isinstance(child, span_token.RawText):
        return _split_br(child.content)
    if isinstance(child, span_token.Strong):
        return [Bold(_span_to_inlines(child, in_paragraph=in_paragraph))]
    if isinstance(child, span_token.Emphasis):
        return [Italic(_span_to_inlines(child, in_paragraph=in_paragraph))]
    if isinstance(child, span_token.InlineCode):
        raw = "".join(
            c.content for c in child.children
            if isinstance(c, span_token.RawText)
        )
        # Code spans carry raw LaTeX for layout; a span without a
        # backslash or a brace (a file name, "corr.", "?") is plain text.
        if re.search(r"[\\{}]", raw):
            return [RawTeX(raw)]
        return [Text(raw)]
    if isinstance(child, span_token.Image):
        alt = "".join(
            c.content for c in getattr(child, "children", []) or []
            if isinstance(c, span_token.RawText)
        )
        return [ImageRef(src=child.src, alt=alt)]
    if isinstance(child, span_token.LineBreak):
        # soft=True (no trailing spaces) collapses to a plain space in
        # running prose; soft=False is a real ``  `` hard break.
        if getattr(child, "soft", True) and in_paragraph:
            return [Text(" ")]
        return [LineBreak()]
    if isinstance(child, span_token.EscapeSequence):
        return [Text(child.children[0].content)]
    if isinstance(child, span_token.HTMLSpan):
        # ``<br>`` and ``<u>`` are the only inline HTML helpers used in
        # the corpus.
        if re.fullmatch(r"<br\s*/?>", child.content.strip(), flags=re.I):
            return [LineBreak()]
        m = re.fullmatch(r"<u>(.*?)</u>", child.content.strip(), flags=re.I | re.S)
        if m:
            return [Underline([Text(m.group(1) or "")])]
        return [Text(child.content)]
    # Fallback: flatten children if any, else drop.
    return _span_to_inlines(child, in_paragraph=in_paragraph)


def _inlines_to_markdown(inlines: list[Inline]) -> str:
    """Reconstruct Markdown source of an inline subtree.  Used for
    table-cell layout analysis (numeric tokenisation, fraction splits)
    where we reason about cell text rather than its final LaTeX form."""
    parts: list[str] = []
    for n in inlines:
        if isinstance(n, Text):
            parts.append(n.value)
        elif isinstance(n, Bold):
            parts.append("**" + _inlines_to_markdown(n.children) + "**")
        elif isinstance(n, Italic):
            parts.append("*" + _inlines_to_markdown(n.children) + "*")
        elif isinstance(n, Underline):
            parts.append("<u>" + _inlines_to_markdown(n.children) + "</u>")
        elif isinstance(n, RawTeX):
            parts.append("`" + n.value + "`")
        elif isinstance(n, ImageRef):
            parts.append(f"![{n.alt}]({n.src})")
        elif isinstance(n, LineBreak):
            parts.append("<br>")
        elif isinstance(n, FootnoteMark):
            # FootnoteMarks are dropped from reconstructed source so that
            # table-cell layout analysis (numeric tokens, fraction
            # splitting) ignores them — the mark is emitted by the
            # renderer separately.
            pass
    return "".join(parts)


_DATE_HEADING_RE = re.compile(r"^(?:DIE|EODEM\s+DIE)\b", re.I)


def _paragraph_classify(inlines: list[Inline]) -> Block:
    """Inspect a Markdown paragraph and map it to the right IR block.

    Non-standard constructs recognised here (they do not exist in
    plain Markdown):

      - ``<!-- column -->``   -> ColumnBreak
      - Bold-only paragraph   -> DateHeading
      - Leading superscript   -> FootnoteBlock
      - Wholly ``*...*``      -> italic Paragraph
    """
    # Strip leading/trailing whitespace-only Text for inspection.
    trimmed = [n for n in inlines if not (isinstance(n, Text) and not n.value.strip())]

    # <!-- column --> marker (mistletoe leaves raw HTML comments as text
    # at paragraph level, or as HTMLBlock — handled separately).
    if (
        len(trimmed) == 1
        and isinstance(trimmed[0], Text)
        and trimmed[0].value.strip() == "<!-- column -->"
    ):
        return ColumnBreak()

    # Bold-only paragraph → dated heading.
    if len(trimmed) == 1 and isinstance(trimmed[0], Bold):
        return DateHeading(trimmed[0].children)

    # Footnote paragraph: text starts with a superscript marker + space.
    if inlines and isinstance(inlines[0], Text):
        m = _FOOTNOTE_START_RE.match(inlines[0].value)
        if m:
            mark = m.group(1)
            # Replace the first Text with the post-marker remainder.
            rest: list[Inline] = []
            remainder = m.group(2)
            if remainder:
                rest.append(Text(remainder))
            rest.extend(inlines[1:])
            return FootnoteBlock(mark=mark, inlines=rest)

    # Whole paragraph wrapped in a single *...* emphasis.
    if len(trimmed) == 1 and isinstance(trimmed[0], Italic):
        return Paragraph(inlines=trimmed[0].children, italic=True)

    return Paragraph(inlines=inlines)


def _table_from_mistletoe(tok: block_token.Table) -> Table:
    def cells_of(row) -> list[Cell]:
        cells: list[Cell] = []
        for tc in row.children:
            inlines = _span_to_inlines(tc, in_paragraph=False)
            cells.append(Cell(inlines=inlines, raw=_inlines_to_markdown(inlines).strip()))
        return cells

    header_cells = cells_of(tok.header) if getattr(tok, "header", None) else []
    body_rows = [cells_of(r) for r in tok.children]
    ncols = max(
        [len(header_cells)] + [len(r) for r in body_rows],
        default=0,
    )
    # Pad every row to ncols.
    def pad(row: list[Cell]) -> list[Cell]:
        while len(row) < ncols:
            row.append(Cell(inlines=[], raw=""))
        return row

    header_cells = pad(header_cells)
    body_rows = [pad(r) for r in body_rows]

    has_header = any(c.raw for c in header_cells)
    return Table(
        header=header_cells if has_header else None,
        rows=body_rows,
        ncols=ncols,
    )


_PIPE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
_PIPE_SEP_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$")


def _inject_missing_table_headers(md_text: str) -> str:
    """mistletoe only recognises a pipe table when a ``| --- |`` line
    separates the header from the body.  The corpus uses header-less
    tables where rows simply appear consecutively.  For any such run,
    synthesise an empty header plus separator so mistletoe parses it
    as a table."""
    lines = md_text.splitlines(keepends=False)
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        if _PIPE_ROW_RE.match(lines[i]):
            # Collect the run of consecutive pipe rows.
            j = i
            while j < n and _PIPE_ROW_RE.match(lines[j]):
                j += 1
            run = lines[i:j]
            has_sep = any(_PIPE_SEP_RE.match(r) for r in run)
            if not has_sep:
                ncols = run[0].strip().strip("|").count("|") + 1
                sep = "| " + " | ".join(["---"] * ncols) + " |"
                if len(run) >= 2:
                    # Promote the first row to be the header.
                    out.append(run[0])
                    out.append(sep)
                    out.extend(run[1:])
                else:
                    # Single-row table: empty header so the sole row
                    # stays as body data.
                    empty_header = "| " + " | ".join([""] * ncols) + " |"
                    out.append(empty_header)
                    out.append(sep)
                    out.extend(run)
            else:
                out.extend(run)
            i = j
        else:
            out.append(lines[i])
            i += 1
    return "\n".join(out) + ("\n" if md_text.endswith("\n") else "")


_COMMENT_RE = re.compile(r"<!--(.*?)-->", re.S)
_LAYOUT_COMMENTS = {"column", "onecol", "twocol", "small", "/small"}
_PAGE_TOKEN = "@@PAGE@@"
_PDFPAGE_TOKEN_RE = re.compile(r"^@@PDFPAGE:(\d+)@@$")


def locator_pdf_page(comment: str) -> int | None:
    """The PDF page of a source-locator comment, or None.

    Locators name the volume file and a PDF page, in several spellings:
    ``PDF page 96``, ``PDF p. 400``, ``PDF-page: 259``, ``pdf-pages: 33-36``,
    ``PDF=331``.  A comment that only mentions a page in passing is not a
    locator."""
    if not re.search(r"operaomniaedidit\d+brahuoft\.pdf", comment):
        return None
    m = re.search(r"(?:PDF|pdf)(?:[- ]pages?|\s+p\.|\s+page)?\s*[:=]?\s*(\d+)", comment)
    return int(m.group(1)) if m else None


def normalize_comments(md_text: str) -> str:
    """Replace the structural HTML comments by tokens on lines of their
    own and drop all other (editorial) comments, so that the Markdown
    parser never sees a comment."""
    def sub(m: re.Match) -> str:
        body = m.group(1).strip()
        if body == "page":
            return f"\n\n{_PAGE_TOKEN}\n\n"
        if body in _LAYOUT_COMMENTS:
            return f"\n\n<!-- {body} -->\n\n"
        pdf = locator_pdf_page(body)
        if pdf is not None:
            return f"\n\n@@PDFPAGE:{pdf}@@\n\n"
        return ""
    return _COMMENT_RE.sub(sub, md_text)


def md_to_ir(md_text: str) -> list[Block]:
    md_text = normalize_comments(md_text)
    md_text = _inject_missing_table_headers(md_text)
    doc = Document(md_text)
    blocks: list[Block] = []
    for tok in doc.children:
        if isinstance(tok, block_token.Heading):
            inlines = _span_to_inlines(tok, in_paragraph=False)
            if tok.level == 1:
                blocks.append(SpanningTitle(inlines, level=1))
            elif tok.level == 2:
                blocks.append(SpanningTitle(inlines, level=2))
            elif tok.level == 3:
                heading_text = _inlines_to_markdown(inlines).strip()
                if _DATE_HEADING_RE.match(heading_text):
                    blocks.append(DateHeading(inlines))
                else:
                    blocks.append(ItalicHeading(inlines))
            else:  # any deeper level → dated heading
                blocks.append(DateHeading(inlines))
        elif isinstance(tok, block_token.Paragraph):
            inlines = _span_to_inlines(tok)
            # Mistletoe does not enable HTMLBlock by default, so a bare
            # HTML comment sitting on its own line is parsed as a
            # Paragraph.  Recognise such paragraphs here so they can
            # drive ColumnBreak / PageBreak the same way explicit
            # HTMLBlock tokens would.
            _plain = "".join(
                t.value for t in inlines if isinstance(t, Text)
            ).strip()
            if (
                _plain.startswith("<!--")
                and _plain.endswith("-->")
                and len(inlines) >= 1
                and all(isinstance(t, Text) for t in inlines)
            ):
                _lower = _plain.lower()
                if _plain == "<!-- column -->":
                    blocks.append(ColumnBreak())
                    continue
                if _plain == "<!-- onecol -->":
                    blocks.append(LayoutBreak(mode="onecol"))
                    continue
                if _plain == "<!-- twocol -->":
                    blocks.append(LayoutBreak(mode="twocol"))
                    continue
                if _plain == "<!-- small -->":
                    blocks.append(RawTeXBlock(code=r"\begingroup\small"))
                    continue
                if _plain == "<!-- /small -->":
                    blocks.append(RawTeXBlock(code=r"\endgroup"))
                    continue
                # Drop other comment-only paragraphs entirely.
                continue
            if _plain == _PAGE_TOKEN:
                blocks.append(PageBreak())
                continue
            _m = _PDFPAGE_TOKEN_RE.match(_plain)
            if _m:
                blocks.append(PageMark(int(_m.group(1))))
                continue
            blocks.append(_paragraph_classify(inlines))
        elif isinstance(tok, block_token.Table):
            blocks.append(_table_from_mistletoe(tok))
        elif isinstance(tok, block_token.HTMLBlock):
            raw = tok.content.strip()
            if raw == "<!-- column -->":
                blocks.append(ColumnBreak())
            elif raw == "<!-- onecol -->":
                blocks.append(LayoutBreak(mode="onecol"))
            elif raw == "<!-- twocol -->":
                blocks.append(LayoutBreak(mode="twocol"))
            elif raw == "<!-- small -->":
                blocks.append(RawTeXBlock(code=r"\begingroup\small"))
            elif raw == "<!-- /small -->":
                blocks.append(RawTeXBlock(code=r"\endgroup"))
            # All other HTML comments are silently dropped.
        elif isinstance(tok, block_token.ThematicBreak):
            continue
        # Other block kinds (BlockCode, List, Quote) are not used in
        # the corpus; silently ignored.
    return blocks


# ---------------------------------------------------------------------------
# Stage 2: footnote resolution
# ---------------------------------------------------------------------------


def resolve_footnotes(blocks: list[Block]) -> list[Block]:
    """Extract FootnoteBlock bodies, queue them by marker, then walk
    the remaining blocks and replace literal superscript marker
    glyphs in Text nodes with FootnoteMark IR nodes bound to the
    next queued body for that marker."""
    queues: dict[str, list[list[Inline]]] = {}
    rest: list[Block] = []
    for b in blocks:
        if isinstance(b, FootnoteBlock):
            queues.setdefault(b.mark, []).append(b.inlines)
        else:
            rest.append(b)

    # In-place inline walker.  Splits Text nodes when a marker char is
    # encountered; consumes one queued body per occurrence.
    def walk(inlines: list[Inline]) -> list[Inline]:
        out: list[Inline] = []
        for n in inlines:
            if isinstance(n, Text):
                out.extend(_split_text_for_marks(n, queues))
            elif isinstance(n, (Bold, Italic, Underline)):
                n.children = walk(n.children)
                out.append(n)
            else:
                out.append(n)
        return out

    for b in rest:
        if isinstance(b, (SpanningTitle, DateHeading, ItalicHeading)):
            b.text = walk(b.text)
        elif isinstance(b, Paragraph):
            b.inlines = walk(b.inlines)
        elif isinstance(b, Table):
            if b.header:
                for c in b.header:
                    c.inlines = walk(c.inlines)
                    c.raw = _inlines_to_markdown(c.inlines).strip()
            for row in b.rows:
                for c in row:
                    c.inlines = walk(c.inlines)
                    c.raw = _inlines_to_markdown(c.inlines).strip()
    return rest


_MARK_CLASS = re.compile(rf"[{_FOOTNOTE_MARKS}]")


def _split_text_for_marks(
    node: Text,
    queues: dict[str, list[list[Inline]]],
) -> list[Inline]:
    """Find all marker glyphs in a Text node.  For each one that still
    has a queued body, split the Text and emit a FootnoteMark.  Markers
    with no body are left as literal text.  Superscript digits that are
    part of a ``¹⁄₁₂``-style vulgar fraction (preceded by a digit and
    followed by ``/`` or ``⁄`` then a subscript digit) are skipped."""
    s = node.value
    out: list[Inline] = []
    i = 0
    while True:
        m = _MARK_CLASS.search(s, i)
        if not m:
            break
        mark = m.group(0)
        start, end = m.start(), m.end()
        prev_ch = s[start - 1] if start > 0 else ""
        next_ch = s[end] if end < len(s) else ""
        nextnext_ch = s[end + 1] if end + 1 < len(s) else ""
        in_fraction = (
            prev_ch.isdigit()
            and next_ch in ("/", "\u2044")
            and (nextnext_ch.isdigit() or nextnext_ch in "₀₁₂₃₄₅₆₇₈₉")
        )
        if in_fraction:
            i = end
            continue
        if queues.get(mark):
            before = s[i:start]
            if before:
                out.append(Text(before))
            body = queues[mark].pop(0)
            out.append(FootnoteMark(n=_MARK_TO_N[mark], body=body))
            i = end
        else:
            i = end
    tail = s[i:] if out else s
    if tail or not out:
        # Only emit trailing Text if it's non-empty (or if we didn't
        # emit anything — preserves an all-text node as a single Text).
        if out:
            if tail:
                out.append(Text(tail))
        else:
            out.append(node)
    return out


# ---------------------------------------------------------------------------
# Stage 3: rendering
# ---------------------------------------------------------------------------


@dataclass
class RenderContext:
    in_tabular: bool = False
    image_base: Path | None = None
    pending_footnotes: list[tuple[int, list[Inline]]] = field(default_factory=list)


# Inline rendering -----------------------------------------------------------


def render_inlines(inlines: list[Inline], ctx: RenderContext) -> str:
    return "".join(_INLINE_RENDERERS[type(n)](n, ctx) for n in inlines)


def _render_text(n: Text, ctx: RenderContext) -> str:
    return latex_escape(n.value)


def _render_bold(n: Bold, ctx: RenderContext) -> str:
    return r"\textbf{" + render_inlines(n.children, ctx) + "}"


def _render_italic(n: Italic, ctx: RenderContext) -> str:
    return r"\textit{" + render_inlines(n.children, ctx) + "}"


def _render_underline(n: Underline, ctx: RenderContext) -> str:
    return r"\underline{" + render_inlines(n.children, ctx) + "}"


def _render_rawtex(n: RawTeX, ctx: RenderContext) -> str:
    return n.value


def _render_linebreak(n: LineBreak, ctx: RenderContext) -> str:
    # In running prose we pad with spaces so adjacent words don't
    # collide visually in the .tex source; inside a tabular cell (where
    # ``\\`` only appears via ``\shortstack`` headers) the bare form
    # matches the original's tight output.
    return r"\\" if ctx.in_tabular else r" \\ "


def _render_footnote_mark(n: FootnoteMark, ctx: RenderContext) -> str:
    # Inside a tabular, \footnote silently vanishes.  Emit a
    # \footnotemark[N] here and queue the body for emission after
    # \end{tabular}.
    if ctx.in_tabular:
        ctx.pending_footnotes.append((n.n, n.body))
        return rf"\footnotemark[{n.n}]"
    inner_ctx = RenderContext(in_tabular=False)
    body = render_inlines(n.body, inner_ctx)
    return rf"\footnote[{n.n}]{{{body}}}"


def _render_image(n: ImageRef, ctx: RenderContext) -> str:
    """A crop of the original page, at most a column wide and 4.5 cm high.

    The path stays relative to the Markdown file: the build makes its
    directory visible to TeX (see ``build``)."""
    path = Path(n.src)
    full = (ctx.image_base / path) if ctx.image_base is not None and not path.is_absolute() else path
    if not full.exists():
        return ""
    spec = r"\detokenize{" + path.as_posix() + "}"
    if ctx.in_tabular:
        return r"\includegraphics[height=1.4cm,keepaspectratio]{" + spec + "}"
    return (r"\par{\centering\includegraphics[width=0.95\linewidth,height=4.5cm,"
            r"keepaspectratio]{" + spec + r"}\par}")


_INLINE_RENDERERS: dict[type, Callable] = {
    Text: _render_text,
    ImageRef: _render_image,
    Bold: _render_bold,
    Italic: _render_italic,
    Underline: _render_underline,
    RawTeX: _render_rawtex,
    LineBreak: _render_linebreak,
    FootnoteMark: _render_footnote_mark,
}


# Block rendering ------------------------------------------------------------


def _render_title(b: SpanningTitle, ctx: RenderContext) -> str:
    cmd = r"\spanningtitle" if b.level == 1 else r"\spanningsubtitle"
    return cmd + "{" + render_inlines(b.text, ctx) + "}"


def _render_dateheading(b: DateHeading, ctx: RenderContext) -> str:
    return r"\dateheading{" + render_inlines(b.text, ctx) + "}"


def _render_italicheading(b: ItalicHeading, ctx: RenderContext) -> str:
    return r"\italicheading{" + render_inlines(b.text, ctx) + "}"


def _render_columnbreak(b: ColumnBreak, ctx: RenderContext) -> str:
    return r"\columnbreak"


def _render_pagebreak(b: PageBreak, ctx: RenderContext) -> str:
    # End the current multicols environment cleanly and start a new
    # page + multicols so column balancing restarts.
    return r"\end{multicols}\newpage\begin{multicols}{2}"


def _render_paragraph(b: Paragraph, ctx: RenderContext) -> str:
    body = render_inlines(b.inlines, ctx)
    if b.italic:
        body = r"\textit{" + body + "}"
    return body + r"\par"


def _render_footnote_block(b: FootnoteBlock, ctx: RenderContext) -> str:
    # Any FootnoteBlock still here wasn't paired with an in-text mark;
    # render it as a bare footpara so the text isn't lost.
    return r"\footpara{" + render_inlines(b.inlines, ctx) + "}"


_BLOCK_RENDERERS: dict[type, Callable] = {
    SpanningTitle: _render_title,
    DateHeading: _render_dateheading,
    ItalicHeading: _render_italicheading,
    ColumnBreak: _render_columnbreak,
    PageBreak: _render_pagebreak,
    Paragraph: _render_paragraph,
    FootnoteBlock: _render_footnote_block,
    # Table handled separately — it needs layout analysis.
}


# ---------------------------------------------------------------------------
# Table layout + rendering
# ---------------------------------------------------------------------------

_FRACTIONS = set("¼½¾⅓⅔⅕⅙⅚⅛⅜⅝⅞")
# A fraction suffix is a Unicode vulgar-fraction glyph or a typographic
# ``¹/₁₂``-style form built from superscript digits + fraction slash +
# subscript digits.  We also allow the suffix to start directly with a
# superscript digit when it follows plain digits (e.g. ``27 39¹`` where
# the ¹ is a footnote marker rendered the same way as a fraction tail).
_FRAC_SPLIT_RE = re.compile(
    r"^(.*?\d)([¼½¾⅓⅔⅕⅙⅚⅛⅜⅝⅞⁰¹²³⁴⁵⁶⁷⁸⁹].*)$"
)


def _has_digit(s: str) -> bool:
    return any(ch.isdigit() or ch in _FRACTIONS for ch in s)


def _strip_italic(raw: str) -> tuple[str, bool]:
    """Return (content, is_italic).  A cell is italic-wrapped when its
    raw Markdown source is ``*...*`` (but not ``**...**``)."""
    s = raw.strip()
    if len(s) >= 2 and s.startswith("*") and s.endswith("*") and not s.startswith("**"):
        return s[1:-1].strip(), True
    return s, False


def _tokens(raw: str) -> list[str]:
    s, _ = _strip_italic(raw)
    return s.split()


def _column_is_numeric(raws: list[str]) -> bool:
    nonempty = [c for c in raws if c.strip()]
    return bool(nonempty) and all(_has_digit(c) for c in nonempty)


def _token_is_numeric(tok: str) -> bool:
    """A token counts as numeric if it contains a digit or fraction
    glyph and is not a word that happens to have a digit stuck to it.
    Plain words like ``vet.``, ``pin.``, ``nouo`` or brace glyphs ``{``
    return False."""
    if not tok:
        return False
    if tok in ("{", "}", "[", "]"):
        return False
    return _has_digit(tok)


def _column_is_purely_numeric(raws: list[str]) -> bool:
    """Stricter than ``_column_is_numeric``: every whitespace-separated
    token in every non-empty cell must itself be numeric-looking.
    Used to decide whether per-token column-splitting should kick in."""
    nonempty = [c for c in raws if c.strip()]
    if not nonempty:
        return False
    for c in nonempty:
        toks = _tokens(c)
        if not toks or not all(_token_is_numeric(t) for t in toks):
            return False
    return True


def _col_max_tokens(raws: list[str]) -> int:
    return max((len(_tokens(c)) for c in raws if c.strip()), default=1)


def _split_int_frac(tok: str) -> tuple[str, str]:
    m = _FRAC_SPLIT_RE.match(tok)
    if m:
        return m.group(1), m.group(2)
    return tok, ""


def _col_box_widths_em(raws: list[str], max_tokens: int) -> list[tuple[float, float]]:
    """Per-position (int_em, frac_em) box widths for ``\\obsrow`` numeric
    rendering.  Tokens are split into integer/fraction parts so that
    ``46`` aligns with the integer of ``46¼`` across rows."""
    iw = [1] * max_tokens
    fw = [0] * max_tokens
    for c in raws:
        for i, t in enumerate(_tokens(c)):
            if i >= max_tokens or t == "_":
                continue
            ip, fp = _split_int_frac(t)
            iw[i] = max(iw[i], len(ip))
            fw[i] = max(fw[i], len(fp))
    return [
        (max(1.3, iw[i] * 0.55 + 0.65), (fw[i] * 0.55 + 0.15) if fw[i] else 0.0)
        for i in range(max_tokens)
    ]


@dataclass
class _NumericColSpec:
    """Per-position (int_width, frac_width) in characters for a
    numeric logical column with token-splitting."""
    positions: list[tuple[int, int]]      # (int_w, frac_w), len == max_tokens

    @property
    def physical_cols(self) -> int:
        return len(self.positions) + sum(1 for _, f in self.positions if f > 0)


def _analyze_numeric_col(raws: list[str]) -> _NumericColSpec:
    mtok = _col_max_tokens(raws)
    iw = [0] * mtok
    fw = [0] * mtok
    for c in raws:
        for i, t in enumerate(_tokens(c)):
            if t == "_":
                continue
            ip, fp = _split_int_frac(t)
            iw[i] = max(iw[i], len(ip))
            fw[i] = max(fw[i], len(fp))
    return _NumericColSpec(positions=list(zip(iw, fw)))


# --- Rendering strategies --------------------------------------------------


@dataclass
class _CellMarks:
    # Per-token attachments: each entry (token_index, rendered_tex)
    # attaches after ``token_index`` (or prepends if token_index == -1).
    items: list[tuple[int, str]] = field(default_factory=list)


def _classify_cell_marks(cell: Cell, ctx: RenderContext) -> _CellMarks:
    """Walk the cell's inlines, keeping a running text left of the
    current position.  When a FootnoteMark is encountered, associate it
    with the token index immediately to its left (``-1`` means the mark
    precedes all tokens).  Each mark's body is queued in
    ``ctx.pending_footnotes`` for emission after ``\\end{tabular}``.
    """
    out = _CellMarks()

    def flatten(nodes: list[Inline]) -> list[Inline]:
        flat: list[Inline] = []
        for n in nodes:
            if isinstance(n, (Bold, Italic, Underline)):
                flat.extend(flatten(n.children))
            else:
                flat.append(n)
        return flat

    left_text = ""
    for n in flatten(cell.inlines):
        if isinstance(n, FootnoteMark):
            # Number of whitespace-separated tokens to the left; the
            # mark attaches after token ``n_tokens - 1`` (or before all
            # tokens when n_tokens == 0).
            n_tokens = len(left_text.split())
            # Special case: if left_text ends without a trailing space,
            # the mark belongs *with* the last token, not after it;
            # that's what we want anyway since we append it.
            ctx.pending_footnotes.append((n.n, n.body))
            out.items.append((n_tokens - 1, rf"\footnotemark[{n.n}]"))
        elif isinstance(n, Text):
            left_text += n.value
        elif isinstance(n, RawTeX):
            left_text += n.value
        elif isinstance(n, LineBreak):
            left_text += " "
    return out


def _apply_marks_to_slots(
    slots: list[str], marks: _CellMarks, positions_per_token: list[int],
) -> list[str]:
    """Insert rendered footnote marks into ``slots`` at the physical
    position that corresponds to the logical token they attach to.

    ``positions_per_token[t]`` gives the index in ``slots`` of the last
    physical slot belonging to logical token ``t``.
    """
    if not marks.items:
        return slots
    for tok_idx, tex in marks.items:
        if tok_idx < 0 or not positions_per_token:
            # Prepend to the first non-empty slot, else slot 0.
            for i in range(len(slots)):
                if slots[i]:
                    slots[i] = tex + slots[i]
                    break
            else:
                slots[0] = tex
            continue
        tok_idx = min(tok_idx, len(positions_per_token) - 1)
        slot_i = positions_per_token[tok_idx]
        slots[slot_i] = slots[slot_i] + tex
    return slots


def _is_italic_cell(raw: str) -> bool:
    t = raw.strip()
    return len(t) >= 2 and t.startswith("*") and t.endswith("*") and not t.startswith("**")


def _render_italic_tabular(rows: list[list[Cell]], ctx: RenderContext) -> str:
    """2-col all-italic block (Alt./Declin): label column + per-position
    right-aligned numeric columns with optional fraction tails.  Tokens
    LEFT-align from the first slot."""
    right_raw = [r[1].raw for r in rows]
    spec_num = _analyze_numeric_col(right_raw)
    max_tok = len(spec_num.positions)

    parts = ["@{}b{0.55\\linewidth}@{\\hskip 1em}"]
    for i, (_iw, fw) in enumerate(spec_num.positions):
        if i > 0:
            parts.append("@{\\hskip 0.8em}")
        parts.append("r")
        if fw > 0:
            parts.append("@{}l")
    parts.append("@{}")

    out = [r"\par\noindent\begin{tabular}{" + "".join(parts) + "}"]
    for r in rows:
        left_raw, _ = _strip_italic(r[0].raw)
        left = r"\textit{" + latex_escape(left_raw) + "}" if left_raw else ""
        slots: list[str] = [left]
        toks = _tokens(r[1].raw)
        for i, (_iw, fw) in enumerate(spec_num.positions):
            if i < len(toks) and toks[i] != "_":
                ip, fp = _split_int_frac(toks[i])
                slots.append(r"\textit{" + latex_escape(ip) + "}")
                if fw > 0:
                    slots.append(r"\textit{" + latex_escape(fp) + "}" if fp else "")
            else:
                slots.append("")
                if fw > 0:
                    slots.append("")
        # Append footnote marks from the right-hand cell at the tail of
        # the last non-empty slot so they render next to the final token.
        marks_tail = "".join(
            _render_footnote_mark(n, ctx)
            for n in _extract_footnote_marks(r[1].inlines)
        )
        if marks_tail:
            for k in range(len(slots) - 1, 0, -1):
                if slots[k]:
                    slots[k] = slots[k] + marks_tail
                    break
            else:
                slots[-1] = marks_tail
        out.append(" & ".join(slots) + r" \\")
    out.append(r"\end{tabular}\par")
    return "\n".join(out)


def _render_obsrow_table(rows: list[list[Cell]], ctx: RenderContext) -> str:
    """2-col non-italic block: each row → \\obsrow.  Numeric right-hand
    cells get per-position right-aligned makeboxes so short rows push
    their last token to the column edge.  If a left cell contains
    ``<br>`` it is expanded into multiple \\obsrow lines with the value
    placed on the first sub-row and subsequent label continuations on
    empty-value rows."""
    def expand(r: list[Cell]) -> list[tuple[Cell, Cell]]:
        left_subs = _split_cell_on_br(r[0]) if "<br>" in r[0].raw.lower() else [r[0]]
        if len(left_subs) == 1:
            return [(r[0], r[1])]
        # Multi-line label: render each label line with empty value,
        # then emit a final row with empty label carrying the value.
        pairs: list[tuple[Cell, Cell]] = [
            (sub, _empty_cell()) for sub in left_subs
        ]
        if r[1].raw.strip():
            pairs.append((_empty_cell(), r[1]))
        return pairs

    expanded: list[tuple[Cell, Cell]] = []
    for r in rows:
        expanded.extend(expand(r))

    right_raw = [p[1].raw for p in expanded]
    if _column_is_numeric(right_raw):
        max_tok = _col_max_tokens(right_raw)
        box_ws = _col_box_widths_em(right_raw, max_tok)
        lines: list[str] = []
        for lc, rc in expanded:
            left = render_inlines(lc.inlines, ctx)
            right = _render_numeric_tokens_box(rc, max_tok, box_ws, ctx)
            lines.append(rf"\obsrow{{{left}}}{{{right}}}")
        return "\n".join(lines)

    lines = []
    for lc, rc in expanded:
        left = render_inlines(lc.inlines, ctx)
        right = render_inlines(rc.inlines, ctx)
        lines.append(rf"\obsrow{{{left}}}{{{right}}}")
    return "\n".join(lines)


def _extract_footnote_marks(inlines: list[Inline]) -> list[FootnoteMark]:
    """Collect FootnoteMark nodes from an inline subtree in document order,
    descending into Bold/Italic wrappers (the marker can be nested inside
    an italic cell like ``*27 39¹*``)."""
    out: list[FootnoteMark] = []
    for n in inlines:
        if isinstance(n, FootnoteMark):
            out.append(n)
        elif isinstance(n, (Bold, Italic, Underline)):
            out.extend(_extract_footnote_marks(n.children))
    return out


def _split_inlines_on_br(inlines: list[Inline]) -> list[list[Inline]]:
    """Split an inline list on ``LineBreak`` nodes (or literal ``<br>``
    inside plain text, which mistletoe leaves as raw text when the
    break sits inside an italic/bold wrapper), recursing into
    ``Italic``/``Bold`` wrappers so that a ``<br>`` inside e.g. an
    italic cell still splits the cell while preserving the italic
    wrapper on each resulting segment.  Returns a list of segments
    (each a list of Inline); always at least one element."""
    segments: list[list[Inline]] = [[]]
    for n in inlines:
        if isinstance(n, LineBreak):
            segments.append([])
        elif isinstance(n, Text) and "<br>" in n.value.lower():
            # Split the text on <br>; each piece becomes a Text node
            # in its own segment.
            parts = re.split(r"<br\s*/?>", n.value, flags=re.IGNORECASE)
            if parts[0]:
                segments[-1].append(Text(parts[0]))
            for p in parts[1:]:
                segments.append([Text(p)] if p else [])
        elif isinstance(n, (Italic, Bold, Underline)):
            sub_segments = _split_inlines_on_br(n.children)
            cls = type(n)
            # Reattach the wrapper around each sub-segment, merging
            # the first into the current segment.
            if sub_segments[0]:
                segments[-1].append(cls(sub_segments[0]))
            for ss in sub_segments[1:]:
                segments.append([cls(ss)] if ss else [])
        else:
            segments[-1].append(n)
    return segments


def _split_cell_on_br(cell: Cell) -> list[Cell]:
    """If cell.raw contains ``<br>``, split into one Cell per segment.
    Wrappers (italic/bold) are preserved on each side via recursive
    splitting of the inline tree; raw is re-synthesised from each
    inline segment so layout helpers see balanced markdown."""
    if "<br>" not in cell.raw.lower():
        return [cell]
    inline_parts = _split_inlines_on_br(cell.inlines)
    if len(inline_parts) < 2:
        return [cell]
    return [
        Cell(inlines=ip, raw=_inlines_to_markdown(ip).strip())
        for ip in inline_parts
    ]


def _empty_cell() -> Cell:
    return Cell(inlines=[], raw="")


def _render_numeric_tokens_box(
    cell: Cell, max_tokens: int, box_ws: list[tuple[float, float]], ctx: RenderContext,
) -> str:
    content, italic = _strip_italic(cell.raw)
    tokens = content.split()
    marks_tail = "".join(
        _render_footnote_mark(n, ctx) for n in _extract_footnote_marks(cell.inlines)
    )
    # Find the index of the last non-empty token so we can attach any
    # footnote mark to its frac-overflow slot (keeping numeric alignment).
    last_tok = max((i for i, t in enumerate(tokens) if t != "_"), default=-1)
    boxes: list[str] = []
    for i in range(max_tokens):
        iw, fw = box_ws[i]
        if i < len(tokens) and tokens[i] != "_":
            ip, fp = _split_int_frac(tokens[i])
            int_body = latex_escape(ip)
            frac_body = latex_escape(fp)
        else:
            int_body = ""
            frac_body = ""
        boxes.append(rf"\makebox[{iw:.2f}em][r]{{{int_body}}}")
        tail = marks_tail if (marks_tail and i == last_tok) else ""
        if fw > 0:
            boxes.append(rf"\makebox[{fw:.2f}em][l]{{{frac_body}{tail}}}")
        elif tail:
            boxes.append(tail)
    out = "".join(boxes)
    if italic:
        out = r"\textit{" + out + "}"
    return out


def _render_general_table(
    header: list[Cell] | None,
    body: list[list[Cell]],
    ncols: int,
    ctx: RenderContext,
) -> str:
    """Multi-column tables: each numeric logical column with >1 token
    expands into per-token (int, frac?) physical columns, so that
    ``43½`` aligns under ``41`` while ``½`` extends past the column."""
    # Per-column analysis.
    col_specs: list[_NumericColSpec | None] = []
    logical_widths: list[int] = []
    for k in range(ncols):
        col_raws = [r[k].raw for r in body]
        if _column_is_purely_numeric(col_raws) and _col_max_tokens(col_raws) > 1:
            spec = _analyze_numeric_col(col_raws)
            col_specs.append(spec)
            logical_widths.append(spec.physical_cols)
        else:
            col_specs.append(None)
            logical_widths.append(1)

    INTER_TOK = r"@{\hskip 0.35em}"
    INTER_COL = r"@{\hskip 0.8em}"
    parts: list[str] = ["@{}"]
    for k in range(ncols):
        if k > 0:
            parts.append(INTER_COL)
        spec = col_specs[k]
        col_raws = [r[k].raw for r in body]
        if spec is not None:
            for i, (_iw, fw) in enumerate(spec.positions):
                if i > 0:
                    parts.append(INTER_TOK)
                parts.append("r")
                if fw > 0:
                    parts.append("@{}l")
        else:
            parts.append("r" if _column_is_numeric(col_raws) else "l")
    parts.append("@{}")
    colspec = "".join(parts)

    total_phys = sum(logical_widths)

    def cell_slots(cell: Cell, k: int) -> list[str]:
        spec = col_specs[k]
        marks = _classify_cell_marks(cell, ctx)
        if spec is None:
            body = "" if not cell.raw.strip() else render_inlines(cell.inlines, ctx)
            # Non-numeric cells render their inlines directly, which
            # already includes \footnotemark via _render_footnote_mark;
            # so the marks returned from _classify_cell_marks are
            # duplicates here — ignore them.
            ctx.pending_footnotes = ctx.pending_footnotes[: len(ctx.pending_footnotes) - len(marks.items)]
            return [body]
        content, italic = _strip_italic(cell.raw)
        tokens = content.split() if content else []
        slots: list[str] = []
        positions_per_token: list[int] = []
        for i, (_iw, fw) in enumerate(spec.positions):
            int_slot = len(slots)
            if i < len(tokens) and tokens[i] != "_":
                ip, fp = _split_int_frac(tokens[i])
                slots.append(latex_escape(ip) if ip else "")
                if fw > 0:
                    slots.append(latex_escape(fp) if fp else "")
            else:
                ip, fp = "", ""
                slots.append("")
                if fw > 0:
                    slots.append("")
            # Prefer the frac slot if non-empty, else the int slot —
            # this places marks next to actual data rather than padding.
            if fw > 0 and fp:
                positions_per_token.append(int_slot + 1)
            else:
                positions_per_token.append(int_slot)
        if italic:
            slots = [r"\textit{" + s + "}" if s else "" for s in slots]
        _apply_marks_to_slots(slots, marks, positions_per_token)
        return slots

    def header_cell(cell: Cell, k: int) -> str:
        w = logical_widths[k]
        raw_text = cell.raw.strip()
        rendered = render_inlines(cell.inlines, ctx) if raw_text else ""
        if "<br>" in cell.raw:
            rendered = r"\shortstack[c]{" + rendered + "}"
        if rendered:
            rendered = r"\footnotesize " + rendered
        if w == 1 and col_specs[k] is None:
            return rendered
        return rf"\multicolumn{{{w}}}{{c}}{{{rendered}}}"

    out = [r"\par\noindent\begin{tabular}{" + colspec + "}"]
    if header is not None:
        out.append(
            " & ".join(header_cell(c, k) for k, c in enumerate(header)) + r" \\[0.2ex]"
        )
    for r in body:
        br_cols = [k for k, c in enumerate(r) if "<br>" in c.raw.lower()]
        if not br_cols:
            # General overflow handling: any cell whose content is followed
            # by only empty cells on the same row is rendered as an \rlap
            # multicolumn spanning the trailing columns, so its length
            # does not widen the tabular column specs.
            slots: list[str] = []
            emitted_spanning = False
            for k, c in enumerate(r):
                if emitted_spanning:
                    break
                if c.raw.strip() and all(
                    not r[k2].raw.strip() for k2 in range(k + 1, ncols)
                ) and k + 1 < ncols:
                    # Render with \rlap so length doesn't widen columns.
                    body_tex = render_inlines(c.inlines, ctx)
                    left_phys = sum(logical_widths[:k])
                    span_phys = total_phys - left_phys
                    slots.append(
                        rf"\multicolumn{{{span_phys}}}{{@{{}}l@{{}}}}{{\rlap{{{body_tex}}}}}"
                    )
                    emitted_spanning = True
                else:
                    slots.extend(cell_slots(c, k))
            if not emitted_spanning:
                while len(slots) < total_phys:
                    slots.append("")
            out.append(" & ".join(slots) + r" \\")
            continue

        # Split every cell that contains <br>.  Cells without <br>
        # become a 1-element list containing themselves (their content
        # appears only on the first sub-row).
        per_cell_subs: list[list[Cell]] = []
        for k, c in enumerate(r):
            if "<br>" in c.raw.lower():
                per_cell_subs.append(_split_cell_on_br(c))
            else:
                per_cell_subs.append([c])
        n_sub = max(len(s) for s in per_cell_subs)

        # When only one cell has <br> AND that cell contains more text
        # than the column can reasonably hold, use the "spanning
        # overflow" trick so the long first-line label extends into the
        # empty right-hand columns.  We detect this case by requiring
        # that every column to the right of the split column is empty
        # in all its sub-rows — otherwise the spanning trick would
        # overwrite real data.
        if len(br_cols) == 1:
            split_k = br_cols[0]
            right_all_empty = all(
                not r[k].raw.strip() for k in range(split_k + 1, ncols)
            )
        else:
            split_k = None
            right_all_empty = False

        for i in range(n_sub):
            slots = []
            used_multicol = False
            for k, c in enumerate(r):
                subs = per_cell_subs[k]
                if i < len(subs):
                    sub = subs[i]
                else:
                    sub = _empty_cell()
                if (
                    split_k == k
                    and right_all_empty
                ):
                    # Continuation of the split cell: span across empty
                    # right-hand columns, using \rlap so the overflow
                    # doesn't widen the table.  Applies to all sub-rows
                    # when right-hand cells are empty.
                    left_phys = sum(logical_widths[:k])
                    span_phys = total_phys - left_phys
                    body_tex = (
                        render_inlines(sub.inlines, ctx) if sub.raw.strip() else ""
                    )
                    if body_tex:
                        body_tex = rf"\rlap{{{body_tex}}}"
                    slots.append(
                        rf"\multicolumn{{{span_phys}}}{{@{{}}l@{{}}}}{{{body_tex}}}"
                    )
                    used_multicol = True
                    break
                slots.extend(cell_slots(sub, k))
            if not used_multicol:
                while len(slots) < total_phys:
                    slots.append("")
            out.append(" & ".join(slots) + r" \\")
    out.append(r"\end{tabular}\par")
    return "\n".join(out)


def render_table(tbl: Table, ctx: RenderContext) -> str:
    """Entry point: pick one of three rendering strategies.  Emits
    \\footnotetext[N]{…} calls after \\end{tabular} for any footnote
    marks that occurred inside cells."""
    saved_pending = ctx.pending_footnotes
    ctx.pending_footnotes = []
    ctx.in_tabular = True
    try:
        header = tbl.header
        body = tbl.rows
        # Skip fully-blank rows when there is no header (matches the
        # old behaviour for ``no header | ---`` tables).
        if header is None:
            body = [r for r in body if any(c.raw.strip() for c in r)]
        if not body:
            return ""

        if tbl.ncols == 2 and header is None:
            right_raws = [r[1].raw for r in body]
            left_italic_ok = all(
                (not r[0].raw.strip() or _is_italic_cell(r[0].raw))
                and _is_italic_cell(r[1].raw)
                for r in body
            )
            if left_italic_ok and _column_is_numeric(right_raws):
                out = _render_italic_tabular(body, ctx)
            else:
                out = _render_obsrow_table(body, ctx)
        else:
            out = _render_general_table(header, body, tbl.ncols, ctx)

        if ctx.pending_footnotes:
            tail = "".join(
                rf"\footnotetext[{n}]{{{render_inlines(body_, RenderContext())}}}"
                for n, body_ in ctx.pending_footnotes
            )
            if r"\end{tabular}" in out:
                # Append after the final \end{tabular} (the only one we emit).
                out = re.sub(
                    r"\\end\{tabular\}", lambda m, t=tail: m.group(0) + t, out, count=1
                )
            else:
                # obsrow path has no \end{tabular}; append at end.
                out = out + tail
        return out
    finally:
        ctx.in_tabular = False
        ctx.pending_footnotes = saved_pending


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------


def render_document(
    blocks: list[Block],
    start_page: int = 1,
    offset: int | None = None,
    image_base: Path | None = None,
) -> str:
    """Walk the IR, opening/closing the two-column ``multicols``
    environment around runs of non-title blocks.

    ``start_page`` is the printed page of the first page; ``offset`` is
    PDF page minus printed page in the scanned volume, used to read the
    source locators (without it locators are ignored).

    A change of page takes effect only when content follows, so a page
    that has nothing transcribed (a page of calculations, say) is not
    typeset as an empty page; the next typeset page still carries its own
    printed number."""
    ctx = RenderContext(image_base=image_base)
    out: list[str] = []
    page = start_page
    pending: int | None = None
    multicol_open = False
    multicol_enabled = True

    def open_mc() -> None:
        nonlocal multicol_open
        if multicol_enabled and not multicol_open:
            out.append(r"\begin{multicols}{2}")
            multicol_open = True

    def close_mc() -> None:
        nonlocal multicol_open
        if multicol_open:
            out.append(r"\end{multicols}")
            multicol_open = False

    def flush_page() -> None:
        nonlocal pending
        if pending is not None:
            close_mc()
            out.append(rf"\newpage\setcounter{{page}}{{{pending}}}")
            pending = None

    for b in blocks:
        if not isinstance(b, (PageBreak, PageMark)) and not (
            isinstance(b, LayoutBreak) and b.mode == "twocol"
        ) and not (isinstance(b, RawTeXBlock) and b.code.startswith(r"\endgroup")):
            flush_page()
        if isinstance(b, SpanningTitle):
            close_mc()
            out.append(_render_title(b, ctx))
            continue
        if isinstance(b, (PageBreak, PageMark)):
            if isinstance(b, PageBreak):
                new_page = page + 1
            elif offset is not None and b.pdf_page - offset > page:
                new_page = b.pdf_page - offset
            else:
                continue
            page = new_page
            pending = new_page
            continue
        if isinstance(b, LayoutBreak):
            if b.mode == "onecol":
                close_mc()
                multicol_enabled = False
                out.append(r"\begingroup\footnotesize\setlength{\tabcolsep}{1pt}\noindent\hspace*{-0.4cm}\begin{minipage}{\dimexpr\textwidth+0.8cm\relax}")
            elif b.mode == "twocol":
                if not multicol_enabled:
                    out.append(r"\end{minipage}\endgroup")
                multicol_enabled = True
            continue
        if isinstance(b, RawTeXBlock):
            # Small/endgroup markers must sit inside multicols so the
            # \begingroup scope doesn't straddle the multicols env.
            open_mc()
            out.append(b.code)
            continue
        open_mc()
        if isinstance(b, Table):
            out.append(render_table(b, ctx))
        else:
            renderer = _BLOCK_RENDERERS.get(type(b))
            if renderer is None:
                continue
            out.append(renderer(b, ctx))
    close_mc()
    return "\n\n".join(out)


def md_to_latex(
    md_text: str,
    start_page: int = 1,
    offset: int | None = None,
    image_base: Path | None = None,
) -> str:
    blocks = md_to_ir(md_text)
    blocks = resolve_footnotes(blocks)
    return render_document(blocks, start_page=start_page, offset=offset, image_base=image_base)


# Preamble loading -----------------------------------------------------------


def _preamble(
    start_page: int = 1,
    year: str = "1586",
    plain_first_page: bool | None = None,
    hoefler: bool = False,
) -> str:
    raw = (Path(__file__).parent / "latex" / "preamble.tex").read_text(
        encoding="utf-8"
    )
    if hoefler:
        raw = r"\def\tychohoefler{}" + "\n" + raw
    # Suppress the centred "1586" header on a chapter-opening page (the
    # original facsimile prints only the page number on such pages).
    if plain_first_page is None:
        plain_first_page = start_page == 1
    first_page_style = r"\thispagestyle{firstpage}" if plain_first_page else ""
    return (
        raw
        .replace("__START_PAGE__", str(start_page))
        .replace("__FIRST_PAGE_STYLE__", first_page_style)
        .replace("__YEAR__", year)
    )


_POSTAMBLE = "\n\\end{document}\n"


def build(
    src: Path,
    dst: Path,
    keep_tex: bool = False,
    start_page: int = 1,
    year: str = "1586",
    plain_first_page: bool | None = None,
    offset: int | None = None,
    hoefler: bool = False,
    tex_out: Path | None = None,
) -> None:
    md = src.read_text(encoding="utf-8")
    body = md_to_latex(md, start_page=start_page, offset=offset, image_base=src.parent.resolve())
    tex_source = _preamble(start_page, year, plain_first_page, hoefler) + body + _POSTAMBLE
    if tex_out is not None:
        tex_out.parent.mkdir(parents=True, exist_ok=True)
        tex_out.write_text(tex_source, encoding="utf-8")

    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        # images are referenced relative to the Markdown file
        for child in src.parent.resolve().iterdir():
            if child.is_dir():
                (tdir / child.name).symlink_to(child, target_is_directory=True)
        tex_path = tdir / "facsimile.tex"
        tex_path.write_text(tex_source, encoding="utf-8")
        if keep_tex:
            debug = dst.with_suffix(".tex")
            debug.write_text(tex_source, encoding="utf-8")
            print(f"Wrote debug TeX to {debug}")
        proc = subprocess.run(
            ["tectonic", "-X", "compile", "--keep-logs", str(tex_path)],
            cwd=tdir,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout)
            sys.stderr.write(proc.stderr)
            raise SystemExit(f"tectonic failed (exit {proc.returncode})")
        pdf_out = tdir / "facsimile.pdf"
        if not pdf_out.exists():
            raise SystemExit("tectonic produced no PDF")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(pdf_out.read_bytes())
        print(f"Wrote {dst}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("src", type=Path, help="Markdown transcript")
    p.add_argument("dst", type=Path, help="Output PDF path")
    p.add_argument("--keep-tex", action="store_true", help="Also write the .tex next to dst")
    p.add_argument("--start-page", type=int, default=1, help="Initial page number for the document")
    p.add_argument("--year", default="1586", help="Year printed in the running header")
    p.add_argument("--offset", type=int, default=None,
                   help="PDF page minus printed page in the scanned volume (to read source locators)")
    p.add_argument("--hoefler", action="store_true",
                   help="Set the text in Hoefler Text (macOS) instead of EB Garamond")
    p.add_argument(
        "--plain-first-page",
        action="store_true",
        default=None,
        help="Chapter-opening first page: page number only, no year in the header "
        "(default: only when --start-page is 1)",
    )
    args = p.parse_args(argv)
    build(
        args.src,
        args.dst,
        keep_tex=args.keep_tex,
        start_page=args.start_page,
        year=args.year,
        plain_first_page=args.plain_first_page,
        offset=args.offset,
        hoefler=args.hoefler,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
