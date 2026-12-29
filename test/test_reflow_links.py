"""Exact link targets survive bibliography reflow without guessing a label."""

from types import SimpleNamespace

import pymupdf as fitz
import pytest

from pdf2zh.converter import TranslateConverter
from pdf2zh.link_annotations import restore_imported_named_links
from pdf2zh.reflow_links import relocate_reflowed_links


def _source(uri, lines, *, hidden=False):
    doc = fitz.open()
    page = doc.new_page()
    for i, text in enumerate(lines):
        page.insert_text((50, 50 + i * 18), text)
        rect = page.search_for(text)[-1]
        page.insert_link({"kind": fitz.LINK_URI, "uri": uri, "from": rect})
    page = doc.reload_page(page)
    if hidden:
        for link in page.get_links():
            doc.xref_set_key(link["xref"], "QuadPoints", "[0 0 1 0 1 1 0 1]")
    return doc


@pytest.mark.parametrize(
    "uri,lines",
    [
        ("https://doi.org/10.1000/abc.22", ["10.1000/abc.22"]),
        ("https://dx.doi.org/10.1000/abc.22", ["10.1000/", "abc.22"]),
        ("https://pubmed.ncbi.nlm.nih.gov/1234567/", ["1234567"]),
        ("https://example.org/a/b", ["https://example.org/a/b"]),
    ],
)
def test_unique_identifiers_move_without_changing_actions(uri, lines):
    with _source(uri, lines) as source, _source(uri, lines) as target:
        page = target[0]
        before = {l["xref"]: l["uri"] for l in page.get_links()}
        page.set_contents(page.get_contents()[0])
        target.update_stream(page.get_contents()[0], b"")
        page.insert_text((132, 181), "Citation. " + "".join(lines))
        page = target.reload_page(page)
        assert relocate_reflowed_links(source[0], page) == len(lines)
        page = target.reload_page(page)
        assert {l["xref"]: l["uri"] for l in page.get_links()} == before
        for link, label in zip(page.get_links(), lines, strict=True):
            assert label in page.get_textbox(link["from"])
        assert not relocate_reflowed_links(source[0], page)


@pytest.mark.parametrize(
    "text,custom",
    [
        ("10.1000/abc.22 repeated 10.1000/abc.22", False),
        ("10.1000/abc.23", False),
        ("10.1000/abc.22", True),
    ],
)
def test_ambiguous_or_custom_anchors_stay_where_they_were(text, custom):
    uri = "https://doi.org/10.1000/abc.22"
    with (
        _source(uri, ["10.1000/abc.22"]) as source,
        _source(uri, ["10.1000/abc.22"], hidden=custom) as target,
    ):
        page = target[0]
        target.update_stream(page.get_contents()[0], b"")
        page.insert_text((130, 220), text)
        assert not relocate_reflowed_links(source[0], page)


def test_filled_coloured_underline_only_disappears_inside_reflowed_link():
    device = TranslateConverter.__new__(TranslateConverter)
    device.cur_item = SimpleNamespace(pageid=2)
    device.source_uri_links = {2: [("https://example.org", (10, 20, 90, 31))]}
    state = SimpleNamespace(linewidth=0, ncolor=(0.8, 0.6, 0.1, 0))
    marker = device.mark_uri_underline((10, 21), (90, 21), state, filled=True)
    assert marker
    assert device.resolve_uri_underline_markers(marker + " f* ") == "f* "
    device._reflowed_uri_prose = [(2, (6, 17, 96, 44))]
    assert device.resolve_uri_underline_markers(marker + " f* ") == "n "
    assert not device.mark_uri_underline((10, 21), (89, 21), state, filled=True)
    state.ncolor = (0, 0, 0, 1)
    assert not device.mark_uri_underline((10, 21), (90, 21), state, filled=True)


def test_reflowed_final_reference_uses_current_rect_in_bilingual_document():
    with fitz.open() as source, fitz.open() as dual:
        page = source.new_page()
        page.insert_text((72, 120), "18. Brown, J. A study.")
        source.xref_set_key(
            source.pdf_catalog(),
            "Names",
            f"<< /Dests << /Names [(sample.ref018) [{page.xref} 0 R /Fit]] >> >>",
        )
        page.insert_link(
            {"kind": fitz.LINK_GOTO, "page": 0, "from": page.search_for("18.")[0]}
        )
        xref = page.annot_xrefs()[-1][0]
        source.xref_set_key(xref, "A", "null")
        source.xref_set_key(xref, "Dest", "(sample.ref018)")
        page = source.reload_page(page)
        with fitz.open(stream=source.tobytes(), filetype="pdf") as translated:
            target = translated[0]
            translated.update_stream(target.get_contents()[0], b"")
            target.insert_text((72, 240), "18. Brown, J. Test.")
            target = translated.reload_page(target)
            assert relocate_reflowed_links(page, target) == 1
            dual.insert_pdf(source)
            dual.insert_pdf(translated)
            restore_imported_named_links(translated, dual, start_at=1)
            copied = dual[1]
            links = copied.get_links()
            assert len(links) == 1
            assert links[0]["from"].y0 > 220
            assert "18" in copied.get_textbox(links[0]["from"])
