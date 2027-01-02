from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from pdfminer.cmapdb import IdentityCMap, IdentityCMapByte
from pdfminer.pdffont import PDFCIDFont

from pdf2zh.font_cmap import prepare_pdf_text_font
from pdf2zh.glyphs import source_code
from pdf2zh.source_font import subset_preserving_encodings


def _rectangle_glyph():
    pen = TTGlyphPen(None)
    pen.moveTo((50, 0))
    pen.lineTo((550, 0))
    pen.lineTo((550, 700))
    pen.lineTo((50, 700))
    pen.closePath()
    return pen.glyph()


def test_small_cids_in_both_identity_maps_round_trip_without_padding_glyphs():
    font = PDFCIDFont.__new__(PDFCIDFont)
    for cmap, expected in (
        (IdentityCMapByte(), "0102ff"),
        (IdentityCMap(), "0001000200ff"),
    ):
        font.cmap = cmap
        text = "".join(
            source_code(SimpleNamespace(font=font, cid=i)) for i in (1, 2, 255)
        )
        assert text == expected
        assert list(cmap.decode(bytes.fromhex(text))) == [1, 2, 255]


def _build_duplicate_cmap_font(path: Path, *, latin=False) -> None:
    glyph_names = [".notdef", "shared", "compatOnly"]
    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder(glyph_names)
    builder.setupCharacterMap(
        {code: "shared" for code in range(32, 127)}
        if latin
        else {
            0x91CF: "shared",
            0xF97E: "shared",
            0xFA0C: "compatOnly",
        }
    )
    builder.setupGlyf({name: _rectangle_glyph() for name in glyph_names})
    builder.setupHorizontalMetrics({name: (600, 0) for name in glyph_names})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable(
        {
            "familyName": "PDF2ZH cmap test",
            "styleName": "Regular",
            "uniqueFontIdentifier": "PDF2ZH cmap test Regular",
            "fullName": "PDF2ZH cmap test Regular",
            "psName": "PDF2ZH-cmap-test-Regular",
        }
    )
    builder.setupOS2(
        sTypoAscender=800,
        sTypoDescender=-200,
        usWinAscent=800,
        usWinDescent=200,
    )
    builder.setupPost()
    builder.setupMaxp()
    builder.save(path)


def test_distinct_programs_with_the_same_name_keep_their_own_glyph_map(
    tmp_path, monkeypatch
):
    first = tmp_path / "first.ttf"
    second = tmp_path / "second.ttf"
    _build_duplicate_cmap_font(first, latin=True)
    _build_duplicate_cmap_font(second)
    with pymupdf.open() as doc:
        page = doc.new_page()
        a = page.insert_font(fontname="Original", fontfile=str(first))
        b = page.insert_font(fontname="Translated", fontfile=str(second))
        assert a != b
        doc.xref_set_key(a, "BaseFont", "/PublisherAlias")
        orig = [doc.xref_object(i) for i in (a, b)]

        def ambiguous(document, *, fallback):
            document.update_object(b, orig[0])

        monkeypatch.setattr(pymupdf.Document, "subset_fonts", ambiguous)
        subset_preserving_encodings(doc)
        assert [doc.xref_object(i) for i in (a, b)] == orig


@pytest.mark.parametrize("raises", [False, True])
def test_incomplete_font_is_tagged_only_while_subsetting(tmp_path, monkeypatch, raises):
    incomplete = tmp_path / "embedded.ttf"
    complete = tmp_path / "complete.ttf"
    _build_duplicate_cmap_font(incomplete, latin=True)
    _build_duplicate_cmap_font(complete)
    with TTFont(incomplete) as face:
        del face["post"]
        face.save(incomplete)
    with pymupdf.open() as doc:
        page = doc.new_page()
        a = page.insert_font(fontname="Book", fontfile=str(incomplete))
        b = page.insert_font(fontname="Translation", fontfile=str(complete))
        doc.xref_set_key(a, "BaseFont", "/SourceFace")
        original = doc.xref_object(a)

        def check(document, *, fallback):
            assert fallback
            names = {f[0]: f[3] for f in document.get_page_fonts(0, full=True)}
            assert names[a].startswith("PDFZHO+")
            assert not names[b].startswith("PDFZHO+")
            if raises:
                raise RuntimeError("unexpected error in a different face")

        monkeypatch.setattr(pymupdf.Document, "subset_fonts", check)
        if raises:
            with pytest.raises(RuntimeError, match="different face"):
                subset_preserving_encodings(doc)
        else:
            subset_preserving_encodings(doc)
        assert doc.xref_object(a) == original
        assert doc.extract_font(a)[-1] == incomplete.read_bytes()


def _unicode_cmap(path: Path) -> dict[int, str]:
    font = TTFont(path)
    try:
        result: dict[int, str] = {}
        for table in font["cmap"].tables:
            if table.isUnicode():
                result.update(table.cmap)
        return result
    finally:
        font.close()


def test_simple_font_in_repeated_footer_retains_single_byte_codes(
    tmp_path, monkeypatch
):
    path = tmp_path / "footer.ttf"
    _build_duplicate_cmap_font(path, latin=True)
    with pymupdf.open() as footer, pymupdf.open() as doc:
        page = footer.new_page(width=230, height=30)
        page.insert_text(
            (5, 20),
            "REPORT AB12",
            fontname="ReportFont",
            fontfile=str(path),
            fontsize=10,
            set_simple=True,
        )
        for _ in range(2):
            page = doc.new_page(width=300, height=200)
            page.show_pdf_page(pymupdf.Rect(10, 150, 240, 180), footer, 0)
        data = doc.tobytes()
    with pymupdf.open(stream=data) as doc:
        ref, ext, subtype, _, _, encoding, form = doc[0].get_fonts(full=True)[0]
        assert form and subtype == "TrueType" and encoding == "WinAnsiEncoding"
        original = doc.xref_object(ref)
        pixels = [page.get_pixmap().samples for page in doc]
        text = [page.get_text() for page in doc]
        assert all("REPORT AB12" in s for s in text)

        # Reproduce the unsafe dictionary replacement even on builds
        # where the tiny fixture font is skipped by the optimizer.
        def incompatible(document, *, fallback):
            assert fallback
            document.update_object(
                ref, "<< /Type /Font /Subtype /Type0 /Encoding /Identity-H >>"
            )

        monkeypatch.setattr(pymupdf.Document, "subset_fonts", incompatible)
        subset_preserving_encodings(doc)
        assert doc.xref_object(ref) == original
        with pymupdf.open(stream=doc.tobytes(garbage=3)) as saved:
            assert [p.get_text() for p in saved] == text
            assert [p.get_pixmap().samples for p in saved] == pixels


def _pdf_text_for(font_path: Path, text: str, output: Path) -> str:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text(
        (72, 72),
        text,
        fontfile=str(font_path),
        fontname="target",
        fontsize=14,
    )
    document.subset_fonts(fallback=True)
    document.save(output)
    document.close()
    rendered = pymupdf.open(output)
    try:
        return rendered[0].get_text().strip()
    finally:
        rendered.close()


def test_duplicate_compatibility_mapping_is_removed_but_unique_one_is_kept(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.ttf"
    _build_duplicate_cmap_font(source)

    prepared = Path(prepare_pdf_text_font(source, cache_dir=tmp_path / "cache"))
    cmap = _unicode_cmap(prepared)

    assert prepared != source
    assert cmap[0x91CF] == "shared"
    assert 0xF97E not in cmap
    assert cmap[0xFA0C] == "compatOnly"


def test_prepared_font_produces_canonical_pdf_text_after_subsetting(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.ttf"
    _build_duplicate_cmap_font(source)
    prepared = Path(prepare_pdf_text_font(source, cache_dir=tmp_path / "cache"))

    assert _pdf_text_for(source, "量", tmp_path / "source.pdf") == "\uf97e"
    assert _pdf_text_for(prepared, "量", tmp_path / "prepared.pdf") == "量"


def test_prepared_font_is_content_addressed_and_reused(tmp_path: Path) -> None:
    source = tmp_path / "source.ttf"
    _build_duplicate_cmap_font(source)
    cache = tmp_path / "cache"

    first = prepare_pdf_text_font(source, cache_dir=cache)
    second = prepare_pdf_text_font(source, cache_dir=cache)

    assert first == second
    assert len(list(cache.glob("*.ttf"))) == 1
