#!/usr/bin/env python3
"""Make the web fonts in web/static/fonts/ (run once; the results are committed).

The site sets the Latin text in EB Garamond.  The glyphs it lacks come from
Noto Serif (the fractions ⅙ ⅚ ⅕ ⅗ ⅒ and ᵆ) and from Noto Sans Symbols and
Symbols 2 (the Sun, Moon, planets, signs of the zodiac and aspects).  All four
are under the SIL Open Font License.  This script downloads them from the
Google Fonts repository at a pinned commit, checks their sha256, and writes
WOFF2 subsets with the licences beside them.

    pixi run fonts
"""
from __future__ import annotations

import hashlib
import io
import shutil
import urllib.request
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "web" / "static" / "fonts"
COMMIT = "4662aa00aa3cbe69de11428b65ead922c2ab9683"   # google/fonts, 4 December 2026
BASE = f"https://raw.githubusercontent.com/google/fonts/{COMMIT}/ofl/"

SOURCES = {
    "ebgaramond/EBGaramond[wght].ttf": "ef9512f92f6d579e5dc75af59a5a4b1b8b47d2eda89e00b954d44520e5369027",
    "ebgaramond/EBGaramond-Italic[wght].ttf": "bba2c4499c93c9612b90b9825d32b07da52fce2fe57562a1eb6b833553f93c4e",
    "ebgaramond/OFL.txt": "0985066662eb755ed3683ae5482a81a9195b49ce3f7e165cc2388b3dbece7dd7",
    "notoserif/NotoSerif[wdth,wght].ttf": "4d8e6761424656867019081a1a01336f3cb086982682698714054fc33f782713",
    "notoserif/OFL.txt": "cee9892f9f0cc8fe882c9e9537ee6a89621d86ee7ceaf70b02e2b2b1c25c061a",
    "notosanssymbols/NotoSansSymbols[wght].ttf": "f7e7e04b4a24b6c78893d50cbfd2b2f6cae49617ab047bfef668d252adb128f7",
    "notosanssymbols/OFL.txt": "b118dd41337806a5d4797052c77caf3bd096aed783e5eb21b4d11154351e1ac0",
    "notosanssymbols2/NotoSansSymbols2-Regular.ttf": "7d5fb73b7ca67a6798101741f5d280a3d016a56a197afcd4199dbb57b4b82a21",
}

# Text: Latin (with ſ, æ, œ and the modifier letters used for abbreviations), Greek with
# polytonic accents, punctuation, super- and subscripts and the fractions EB Garamond has.
TEXT_RANGES = [
    (0x0020, 0x007E), (0x00A0, 0x017F), (0x0180, 0x024F), (0x02B0, 0x02FF), (0x0300, 0x036F),
    (0x0370, 0x03FF), (0x1D00, 0x1DBF), (0x1E00, 0x1EFF), (0x1F00, 0x1FFF), (0x2000, 0x206F),
    (0x2070, 0x209F), (0x20AC, 0x20AC), (0x2100, 0x214F), (0x2150, 0x218F), (0x2190, 0x21FF),
    (0x2212, 0x2212), (0x2215, 0x2215), (0x25A1, 0x25A1), (0x25B3, 0x25B3), (0xFB00, 0xFB06),
]
FRACTIONS = "⅐⅑⅒⅓⅔⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞ᵆ"
ASTRO = "☉☊☋☌☍☽☾☿♀♁♂♃♄♅♆♇♈♉♊♋♌♍♎♏♐♑♒♓⚳⚴⚵⚶⚷⚸⚹⚺⚻⚼✶□△"


def fetch(name: str) -> bytes:
    with urllib.request.urlopen(BASE + name.replace("[", "%5B").replace("]", "%5D").replace(",", "%2C")) as r:
        data = r.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != SOURCES[name]:
        raise SystemExit(f"{name}: sha256 {digest} is not the pinned {SOURCES[name]}")
    return data


def codepoints(ranges=(), chars="") -> list[int]:
    cps = {c for a, b in ranges for c in range(a, b + 1)}
    cps |= {ord(c) for c in chars}
    return sorted(cps)


def write_subset(data: bytes, unicodes: list[int], out: Path, instance: dict | None = None) -> None:
    font = TTFont(io.BytesIO(data))
    if instance:
        font = instancer.instantiateVariableFont(font, instance)
    opts = subset.Options()
    opts.flavor = "woff2"
    # No "locl": EB Garamond's Latin forms would print every u as v in text marked lang="la".
    opts.layout_features = ["kern", "liga", "clig", "calt", "lnum", "onum", "tnum", "pnum",
                            "frac", "numr", "dnom", "sups", "subs", "smcp", "c2sc", "mark", "mkmk"]
    opts.name_IDs = ["*"]
    opts.notdef_outline = True
    sub = subset.Subsetter(opts)
    sub.populate(unicodes=unicodes)
    sub.subset(font)
    font.flavor = "woff2"
    font.save(out)
    print(f"{out.relative_to(ROOT)}: {out.stat().st_size // 1024} KB")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    text = codepoints(TEXT_RANGES)
    write_subset(fetch("ebgaramond/EBGaramond[wght].ttf"), text, OUT / "EBGaramond-wght.woff2")
    write_subset(fetch("ebgaramond/EBGaramond-Italic[wght].ttf"), text, OUT / "EBGaramond-Italic-wght.woff2")
    write_subset(fetch("notoserif/NotoSerif[wdth,wght].ttf"), codepoints(chars=FRACTIONS),
                 OUT / "NotoSerif-fractions.woff2", instance={"wdth": 100, "wght": 400})
    write_subset(fetch("notosanssymbols/NotoSansSymbols[wght].ttf"), codepoints(chars=ASTRO),
                 OUT / "NotoSansSymbols-astro.woff2", instance={"wght": 400})
    write_subset(fetch("notosanssymbols2/NotoSansSymbols2-Regular.ttf"), codepoints(chars=ASTRO),
                 OUT / "NotoSansSymbols2-astro.woff2")
    for lic, name in [("ebgaramond/OFL.txt", "OFL-EBGaramond.txt"), ("notoserif/OFL.txt", "OFL-NotoSerif.txt"),
                      ("notosanssymbols/OFL.txt", "OFL-NotoSansSymbols.txt")]:
        (OUT / name).write_bytes(fetch(lic))
    print("licences written")


if __name__ == "__main__":
    main()
