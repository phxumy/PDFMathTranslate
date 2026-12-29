"""Repeated stencil glyphs must follow reflow without losing their original ink."""

from collections import Counter
import re

import pymupdf as pdf
import pytest

from pdf2zh.inline_images import Stencil, resolve_stencils, stencil_ops
from test_formula_prose_pipeline import render_with_fixture_translation


def _stencil_line(*, color="0 g", repeats=3):
    doc = pdf.open()
    page = doc.new_page(width=600, height=200)
    page.insert_font(fontname="tiro")
    # Three invocations of the same resource must not share placement IDs.
    ref = doc.get_new_xref()
    doc.update_object(
        ref,
        "<< /Type /XObject /Subtype /Image /Width 8 /Height 8 "
        "/BitsPerComponent 1 /ImageMask true >>",
    )
    doc.update_stream(ref, bytes.fromhex("ffffe7c38100ffff"))
    resources = int(doc.xref_get_key(page.xref, "Resources")[1].split()[0])
    doc.xref_set_key(resources, "XObject", f"<< /Im12 {ref} 0 R >>")
    x = 20.0
    ops = []
    font = pdf.Font("tiro")
    for part in ["The measured value equals", "and the result is", "and the limit is"][
        :repeats
    ]:
        ops.append(f"BT /tiro 10 Tf 1 0 0 1 {x} 120 Tm ({part}) Tj ET")
        x += font.text_length(part, fontsize=10) + 3
        ops.append(f"q {color} 7 0 0 7 {x} 120 cm /Im12 Do Q")
        x += 10
    ops.append(f"BT /tiro 10 Tf 1 0 0 1 {x} 120 Tm (in all cases.) Tj ET")
    stream = doc.get_new_xref()
    doc.update_object(stream, "<<>>")
    doc.update_stream(stream, "\n".join(ops).encode())
    page.set_contents(stream)
    return doc


def test_separate_placements_survive_translation_with_their_source_pixels():
    with _stencil_line() as d:
        old = d[0].get_image_info(hashes=True)

        def translate(source):
            markers = re.findall(r"\{v\d+\}", source)
            if len(markers) != 3:
                return source
            return f"测量值为{markers[0]}，结果是{markers[1]}，极限为{markers[2]}。"

        seen = render_with_fixture_translation(d, translate, scientific=True)
        assert any(len(re.findall(r"\{v\d+\}", s)) == 3 for s, _ in seen)
        new = d[0].get_image_info(hashes=True)
        assert len(old) == len(new) == 3
        assert Counter(q["digest"] for q in new) == Counter(q["digest"] for q in old)
        assert new[0]["bbox"][0] < old[0]["bbox"][0] - 10
        assert all(a["bbox"][2] < b["bbox"][0] for a, b in zip(new, new[1:]))
        assert b"PDF2ZH_STENCIL_" not in d[0].read_contents()
        assert "极限" in d[0].get_text()


@pytest.mark.parametrize("color,repeats", [("1 0 0 rg", 3), ("0 g", 1)])
def test_decorative_or_isolated_images_stay_at_source_positions(color, repeats):
    with _stencil_line(color=color, repeats=repeats) as d:
        before = d[0].get_image_info(hashes=True)
        render_with_fixture_translation(d, lambda s: s, scientific=True)
        after = d[0].get_image_info(hashes=True)
        assert [(q["bbox"], q["digest"]) for q in before] == [
            (q["bbox"], q["digest"]) for q in after
        ]
        assert b"PDF2ZH_STENCIL_" not in d[0].read_contents()


def test_sizing_keeps_the_offset_between_two_pieces_of_the_same_expression():
    seen = set()
    cluster = [Stencil(0, "Im1", 100, 30, 8, 10), Stencil(1, "Im2", 108, 28, 3, 5)]
    ops = stencil_ops(cluster, 40, 50, 100, 30, 0.5, seen)
    assert "40.000000 50.000000 cm /Im1 Do" in ops
    assert "44.000000 49.000000 cm /Im2 Do" in ops
    with pytest.raises(ValueError):
        stencil_ops(cluster, 40, 50, 100, 30, 0.5, seen)
    assert resolve_stencils("%PDF2ZH_STENCIL_1%\n/Im2 Do ", seen) == "n "
    assert resolve_stencils("%PDF2ZH_STENCIL_2%\n/Im2 Do ", seen) == "/Im2 Do "
