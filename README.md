# Tycho Brahe's observation notebooks

Latin transcriptions of Tycho Brahe's observation logs, the *Thesaurus observationum*, as printed in J. L. E. Dreyer's edition of Tycho's works (*Opera omnia*, vols. X–XIII, Copenhagen 1923–1926). The [published site](https://certik.github.io/tycho-notebooks/) built from this repository shows each transcription beside the printed page it comes from, and typesets the page-by-page sections with LaTeX so that each transcribed page can be checked against the scan at a glance.

So far: every Sun and Moon observation made at Hven, 1576–1597, and the Hven solar eclipse of 1598, in 76 documents (with 9 lists of readings to check). The rest of the logs (the planets, the fixed stars, the comets, and the years before and after Hven) is still to be transcribed.

## Build the site

You need [pixi](https://pixi.sh). It installs everything else (Python, Tectonic for LaTeX, PyMuPDF, …).

```sh
pixi run build      # first run: downloads the four scanned volumes (~126 MB) into book/
pixi run serve      # prints the address: http://127.0.0.1:8000, or the next free port
pixi run check      # links, anchors, page images; every figure of every table is in the HTML
```

A full build takes about a minute on a laptop; later builds redo only what changed. The output is a static site in `_build/site/` that can be served from anywhere (GitHub Pages, any web server, or opened from disk through `pixi run serve`).

Steps on their own: `pixi run fetch` (download and verify the volumes; `python tools/build.py fetch --from DIR` copies them from a directory instead), `pixi run facsimiles` (typeset), `pixi run site` (HTML only).

## What is where

| Path | Contents |
|---|---|
| `transcriptions/*.md` | the transcriptions, one Markdown file per section of the edition |
| `transcriptions/notes/` | per year, the readings that the scan does not settle |
| `transcriptions/figures/` | crops of the printed pages: eclipse drawings and other figures |
| `transcriptions/catalog.toml` | title, kind, volume, years and pages of every document |
| `sources/volumes.toml` | the four scanned volumes: archive.org identifiers, checksums, page offsets |
| `tools/build.py` | the build: fetch, typeset, page images, HTML |
| `tools/facsimile.py`, `tools/latex/preamble.tex` | Markdown → LaTeX → PDF, page for page |
| `tools/mdhtml.py` | Markdown → HTML for the reading view |
| `tools/check.py` | checks of the built site |
| `web/` | templates, styles, scripts, fonts, and the prose pages (about, conventions, inventory) |

The scans are not kept in Git. `pixi run fetch` downloads them from the release [`scans-v1`](https://github.com/certik/tycho-notebooks/releases/tag/scans-v1) of this repository, a byte-identical copy, or else from the Internet Archive, and checks each against the sha256 in `sources/volumes.toml`. While the repository is private, the release is reached through the GitHub CLI (`gh`) and your login; without it, the build falls back to the Internet Archive.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md): how to transcribe a new section, the Markdown conventions, and how to check a page against the scan.

## Sources and licence

- The text of the logs and of Dreyer's edition is in the public domain (Dreyer died in 1926). The scans are from the University of Toronto Libraries via the [Internet Archive](https://archive.org/details/operaomniaedidit10brahuoft).
- The transcriptions, the code and the site are released under the [MIT licence](LICENSE).
- The web fonts in `web/static/fonts/` (EB Garamond, Noto Serif, Noto Sans Symbols) are under the SIL Open Font License; their licences are beside them.
