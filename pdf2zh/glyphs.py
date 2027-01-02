"""Single font decision for measurement and output. Never substitute glyph zero."""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

from pdfminer.cmapdb import IdentityCMapByte
from pdfminer.pdffont import PDFCIDFont, PDFUnicodeNotDefined

# Script, blackboard-bold and italic math letters are ordinary letters
# to Unicode case tests. Compatibility normalisation can change their
# meaning. Keep the original operand and compare any literal exactly.
_LETTERLIKE = "".join(
    chr(n)
    for n in range(0x2100, 0x2150)
    if unicodedata.decomposition(chr(n)).startswith("<font>")
)
MATH_LETTER = re.compile(f"[{_LETTERLIKE}\U0001d400-\U0001d7ff]")


def unreliable_unicode(value: str) -> bool:
    """Reject missing mappings and PDF-private codes as translatable Unicode."""
    return (
        not value
        or "\ufffd" in value
        or "\ufffc" in value
        or re.search(r"\(cid\s*:", value, re.IGNORECASE) is not None
        or any(
            unicodedata.category(c) in {"Cc", "Cs", "Co", "Cn", "Zl", "Zp"}
            for c in value
        )
    )


def source_code(char):
    """Replay the byte width of the source encoding, including one-byte Type0."""
    # Some PDF producers embed a one-byte identity CMap in a composite
    # font. A zero pad would draw a second glyph before every symbol.
    wide = isinstance(char.font, PDFCIDFont) and not isinstance(
        getattr(char.font, "cmap", None), IdentityCMapByte
    )
    return format(char.cid, "04x" if wide else "02x")


def math_text(char):
    """Read a certified symbol, retaining the source code and visible object."""
    codes = getattr(getattr(char, "font", None), "_pdf2zh_verified_codes", {})
    return codes.get(getattr(char, "cid", None), char.get_text())


@dataclass(frozen=True, slots=True)
class Glyph:
    resource: str
    code: str
    advance: float
    scale: float = 1.0
    rise: float = 0.0


class TargetFonts:
    """Resolve once per character per page. No cache is shared across PDFs."""

    def __init__(self, device):
        self.roman = getattr(device, "fontmap", {}).get("tiro")
        self.faces = [
            (getattr(device, key + "_name"), getattr(device, key))
            for key in ("noto", "latin", "extended_latin")
            if getattr(device, key, None) is not None
        ]
        self.cache: dict[str, Glyph | None] = {}

    def lookup(self, char):
        if char not in self.cache:
            self.cache[char] = self._resolve(char)
        return self.cache[char]

    def _resolve(self, char):
        if unreliable_unicode(char):
            return None
        code = ord(char)
        if code < 256 and self.roman is not None:
            try:
                if self.roman.to_unichr(code) == char:
                    width = self.roman.char_width(code)
                    if math.isfinite(width) and width > 0:
                        return Glyph("tiro", f"{code:02x}", width)
            except (PDFUnicodeNotDefined, KeyError, TypeError, ValueError):
                pass
        for name, face in self.faces:
            gid = face.has_glyph(code)
            if gid and 0 < gid <= 65535:
                width = face.char_lengths(char, 1.0)[0]
                if math.isfinite(width) and width >= 0:
                    return Glyph(name, f"{gid:04x}", width)
        script = _missing_script_digit(char, None, None)
        if script:
            base, factor, rise = script
            glyph = self.lookup(base)
            if glyph:
                return Glyph(
                    glyph.resource, glyph.code, glyph.advance * factor, factor, rise
                )
        return None

    def measure(self, char, size):
        glyph = self.lookup(char)
        if not glyph:
            raise ValueError("Unverified glyph reached measurement")
        return glyph.resource, glyph.advance * size

    def encode(self, resource, text):
        result = []
        for char in text:
            glyph = self.lookup(char)
            if not glyph or glyph.resource != resource:
                raise ValueError("Target font changed after measurement")
            result.append(glyph.code)
        return "".join(result)


def _missing_script_digit(character, primary, fallback, extended=None):
    """Return a shifted glyph only if all selected fonts lack the script form."""
    if character not in "₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹ₓ":
        return None
    code = ord(character)
    if any(
        face is not None and face.has_glyph(code)
        for face in (primary, fallback, extended)
    ):
        return None
    return (
        "x" if character == "ₓ" else str(unicodedata.digit(character)),
        0.7,
        -0.18 if 0x2080 <= code <= 0x2089 or character == "ₓ" else 0.35,
    )
