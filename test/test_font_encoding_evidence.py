"""Preserve publisher text where a font subset is unambiguous."""

from types import SimpleNamespace
import re

import pymupdf as fitz
import pytest

from pdf2zh.converter import _MATH_FONT_RE, _is_non_math_text_font
from pdf2zh.identity_layout import italic_address_lines
from pdf2zh.source_font import (
    _bitmap_tex_symbols,
    _embedded_math_extensions,
    _install_symbol_map,
    _merge_missing_tex_codes,
    _restore_outline_aliases,
    _recover_embedded_symbol_encoding,
)
from pdf2zh import verified_ttf


@pytest.mark.parametrize(
    "family",
    [
        "TeXGyreTermes-Regular",
        "TeXGyreTermes-Italic",
        "TeXGyreHeros-Bold",
        "TeX Gyre Pagella",
    ],
)
def test_body_fonts_named_tex_gyre_are_not_math(family):
    assert not _MATH_FONT_RE.search(family)
    assert _is_non_math_text_font(family)
    assert _MATH_FONT_RE.search("TeXGyreTermes-Math")
    assert _MATH_FONT_RE.search("TeX_CM_Maths_Symbols")


def test_italic_affiliations_need_consistent_numbering_and_independent_addresses():
    def row(label, body, y):
        return {
            "bbox": (60, y, 408, y + 10),
            "spans": [
                {"text": label, "size": 7, "font": "TeXGyreTermes-Italic"},
                {"text": body, "size": 9, "font": "TeXGyreTermes-Italic"},
            ],
        }

    def group(lines):
        return {
            "bbox": (60, lines[0]["bbox"][1], 408, lines[-1]["bbox"][3]),
            "lines": lines,
        }

    name = group([row("", "AND ALEX BROWN1,2", 175)])
    data = group(
        [
            row("1", "Physics Institute, City One, 78532, Country", 193),
            row("2", "Central University, City Two, 11342, Country", 205),
            row("3", "contact@example.org", 217),
        ]
    )
    matches = list(italic_address_lines([name, data], 800))
    assert [r[0] for r in matches] == ["postal_affiliation"] * 2 + [
        "publisher_identity"
    ] * 2
    data["lines"][1]["spans"][0]["text"] = "4"
    assert not list(italic_address_lines([name, data], 800))
    data["lines"][1]["spans"][0]["text"] = "2"
    data["lines"][2]["spans"][1]["text"] = "A third ordinary line"
    assert not list(italic_address_lines([name, data], 800))


def test_text_maps_encode_multi_character_ligatures_and_only_100_rows_per_block():
    with fitz.open() as doc:
        ref = doc.get_new_xref()
        doc.update_object(ref, "<<>>")
        values = {**{i: 0x100 + i for i in range(207)}, 15: "ffi", 48: "=="}
        _install_symbol_map(doc, ref, values)
        data = doc.xref_stream(int(doc.xref_get_key(ref, "ToUnicode")[1].split()[0]))
        assert re.findall(rb"(\d+) beginbfchar", data) == [b"100", b"100", b"7"]
        mapped = verified_ttf._existing(data, 1)
        assert mapped[15] == "ffi" and mapped[48] == "==" and mapped[131] == chr(0x183)
        assert not verified_ttf._existing(data, 2)
        assert not verified_ttf._existing(data + b"\nusecmap", 1)


def test_verified_alias_needs_both_an_approved_face_and_a_confirmed_glyph():
    original = (
        b"begincmap 1 begincodespacerange <00> <ff> endcodespacerange "
        b"2 beginbfchar <69> <00f0> <6a> <007c> endbfchar endcmap"
    )
    diff = "[105/angbracketright/bar]"
    known = {"angbracketright": "⟩", "bar": "|"}
    assert _restore_outline_aliases("CMSY10", diff, known, original) == {
        105: "⟩",
        106: "|",
    }
    assert not _restore_outline_aliases("Times-Roman", diff, known, original)
    assert not _restore_outline_aliases("CMSY10", diff, {"bar": "|"}, original)
    assert not _restore_outline_aliases(
        "CMSY10", diff, known, original.replace(b"00f0", b"0051")
    )
    assert not _restore_outline_aliases("CMSY10", diff, known, original + b"\nusecmap")


def test_fill_missing_tex_slot_does_not_replace_a_readable_name():
    original = (
        b"begincmap 1 begincodespacerange <00> <FF> endcodespacerange "
        b"2 beginbfchar <30> <f8eb> <31> <0041> endbfchar endcmap"
    )
    assert _merge_missing_tex_codes(original, {48: ord("⎛"), 49: ord("⎞")}) == {
        48: ord("⎛"),
        49: ord("A"),
    }
    assert not _merge_missing_tex_codes(original, {48: ord("Z")})


def test_type3_named_slot_is_not_sufficient_without_the_glyph_program():
    class Fake:
        def xref_get_key(self, ref, field):
            if field == "ToUnicode":
                return "null", "null"
            if field == "Encoding/Differences":
                return "array", "[21/a21 22/22 61/61]"
            return "xref", "2 0 R"

        def xref_stream(self, ref):
            return b"arbitrary unverified artwork"

    assert not _bitmap_tex_symbols(Fake(), 1)


def test_a_reassigned_type1_code_needs_an_explicit_matching_glyph_and_vendor():
    ps = b"%!PS-AdobeFont-1.0: BLEX\n% Copyright Richard J. Kinch\ndup 195 /parenleftBigg put\n"
    assert _embedded_math_extensions("BLEX", ps, "[32/parenleftBigg]") == {32: 40}
    assert not _embedded_math_extensions("BLEX", ps, "[32/parenrightBigg]")
    assert not _embedded_math_extensions(
        "BLEX", ps.replace(b"Kinch", b"Smith"), "[32/parenleftBigg]"
    )


def test_composite_font_alignment_rejects_conflicting_cid_encodings():
    def key(x, field):
        return {
            "DescendantFonts": ("array", "[5 0 R]"),
            "Subtype": ("name", "/CIDFontType2"),
            "Encoding": ("name", "/Identity-V"),
            "CIDToGIDMap": ("xref", "6 0 R"),
        }[field]

    dummy = SimpleNamespace(xref_get_key=key, xref_stream=lambda x: b"\x00\x03\x00")
    assert not verified_ttf._encoding(dummy, 3)
    assert verified_ttf._cid_map(dummy, 3, 2) is None
    dummy.xref_stream = lambda x: b"\x00\x03\x00\x14"
    assert verified_ttf._cid_map(dummy, 3, 2) == [3, 20]
    assert not verified_ttf._complete_math_surrogates(b"bad", b"<D835>", [3])


@pytest.mark.parametrize("condition", ["unknown", "existing", "base", "malformed"])
def test_embedded_symbol_face_needs_an_unambiguous_encoding(condition):
    face = "XYZZYX+MathematicalPi-One" if condition != "unknown" else "Helvetica"

    def key(x, field):
        if field == "ToUnicode" and condition == "existing":
            return "xref", "2 0 R"
        if field == "Encoding/BaseEncoding" and condition == "base":
            return "name", "/WinAnsiEncoding"
        return {
            "Encoding": ("xref", "4 0 R"),
            "Encoding/Differences": ("array", "[]"),
        }.get(field, ("null", "null"))

    def extract(x):
        assert condition == "malformed"
        return face, "cff", "Type1", b""

    doc = SimpleNamespace(xref_get_key=key, extract_font=extract)
    assert not _recover_embedded_symbol_encoding(doc, 1, face)
