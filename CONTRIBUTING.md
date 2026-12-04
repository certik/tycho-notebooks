# Contributing

The aim is a complete, faithful Latin transcription of Tycho Brahe's observation logs as Dreyer printed them, each page checkable against the scan. Corrections to existing pages are as welcome as new sections.

## The rules of transcription

- **Transcribe what is printed.** Keep the long ſ, æ, œ, u for v, *j* (*Januarij*), the abbreviations, superscript letters (☉ˡⁱˢ) and the fractions as they stand. Do not modernize, expand or correct. An error of the print stays; say so in a note if it matters.
- **Read the scan, not the OCR.** The text layer of the scans is too poor for figures and symbols. Render the page (`pixi run python -c "import fitz; fitz.open('book/operaomniaedidit12brahuoft.pdf')[379].get_pixmap(dpi=300).save('p.png')"`) and read the image.
- **Never fill in a figure.** A figure that cannot be read is written `?`. A figure that can be read in more than one way is written as it looks most likely, and the alternatives go into the year's `transcriptions/notes/*_uncertain_readings.md`. Never use a calculation or a modern position to decide a reading.
- **Keep observations and reductions apart.** If a section is transcribed without Tycho's reductions (*Loca*, *Supputatio*, *Calculus* …), say what was left out in a note at that place.

## Markdown conventions

The documents are [CommonMark](https://commonmark.org/) with pipe tables, plus a few conventions that both the site and the typesetter understand:

| Markup | Meaning |
|---|---|
| `<!-- source: book/operaomniaedidit12brahuoft.pdf; printed page 380; PDF page 394 -->` | the text that follows is on this page of the scan (needed in documents that do not follow the pages one by one) |
| `<!-- page -->` | the next printed page begins (page-by-page documents); leave a blank line before and after |
| `<!-- column -->`, `<!-- onecol -->`, `<!-- twocol -->`, `<!-- small -->` … `<!-- /small -->` | layout of the typeset page only |
| any other `<!-- … -->` | a note by the transcriber; the site shows it on request |
| `### DIE 12 FEBRUARIJ.` | a dated heading |
| `**I.**`, `**Viceverſa**` | a centred heading in bold |
| `*…*` | italic, as printed |
| `\| … \|` | a table; `<br>` splits a cell into two printed lines; a table may start without a header row |
| `` `\fig` `` | an empty circle in place of a drawing; put the drawing itself, cropped from the scan, into `transcriptions/figures/` and the year's figures document |
| `` `\quad{}` `` and other code spans | raw LaTeX for the typeset page (spacing, stacked headings, braces); keep it to what the page needs |
| `¹ …` at the start of a paragraph | a footnote of the edition, with the same mark in the text |
| `<u>…</u>` | an underlined figure |

Fractions ½ ¼ ¾ ⅓ ⅔ ⅙ ⅚ ⅛ ⅜ ⅝ ⅕ ⅞ ⅒ are written as Unicode characters; others as ³⁄₅ or ¹⁄₁₂. Markdown footnotes (`[^1]`) are not used.

## Adding a section

1. Write `transcriptions/<name>.md`. Name it after the volume, body, year and printed pages, e.g. `bookXII_venus_1595_pp474-489.md`.
2. Add an entry to `transcriptions/catalog.toml`: title, kind, volume, years, and for a page-by-page section `pages`, `facsimile = true` and the running-head year.
3. `pixi run build`, then open the section's **compare** page: every typeset page should look like its scan. A page that runs long, or a table that does not line up, usually points to a misread or missing line.
4. `pixi run check` must pass.
5. Mark the pages as done on the volumes page (it does this by itself from the catalogue) and open a pull request.

## The scans

`sources/volumes.toml` pins each volume by its archive.org identifier and sha256. If a better scan of a volume becomes available (Tomus XIII loses many small fractions in this one), add it as a new source, attached to a new release, rather than replacing the file, so that existing page references stay valid.
