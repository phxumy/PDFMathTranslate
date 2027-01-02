from collections import Counter

import pymupdf
import pytest

from pdf2zh.precise_links import _matched_identifier, restore_precise_links
from pdf2zh.precise_output import (
    _canonical_cmap,
    _caption_collision,
    finish_precise_outputs,
    overlapping_prose,
    pages_to_repair,
)


@pytest.mark.parametrize("x,collides", [(55, True), (90, False)])
def test_caption_text_must_clear_retained_figure_labels(x, collides):
    with pymupdf.open() as doc:
        p = doc.new_page()
        p.insert_text((50, 100), "FIG. 1.", fontsize=10)
        p.insert_text(
            (x, 100), "（网络版彩色）光子晶格", fontname="china-s", fontsize=10
        )
        assert _caption_collision(p) is collides


def test_generated_text_maps_only_change_destination_codepoints():
    data = b"""1 begincodespacerange
<0000> <FFFF>
endcodespacerange
1 beginbfrange
<f900> <f901> <fa10>
endbfrange
3 beginbfchar
<0052> <f97e>
<f97e> <91cf>
<fcff> <fb00>
endbfchar"""
    assert _canonical_cmap(data) == data.replace(b"<0052> <f97e>", b"<0052> <91cf>")


def test_repeated_equations_and_roman_numbered_tables_use_occurrence_order():
    original = "see(5)and(5)"
    translated = "见式(5)及式(5)"
    assert _matched_identifier(original, translated, 10, 11) == (
        translated.rindex("5"),
        translated.rindex("5") + 1,
    )
    assert _matched_identifier(original, "见式(5)", 10, 11) is None
    assert _matched_identifier("tableii.tableii.", "表ii中。表ii。", 5, 7) == (1, 3)


def _make_doc(text, count=2, *, dual=False):
    doc = pymupdf.open()
    for _ in range(count):
        page = doc.new_page(width=660 if dual else 330, height=320)
        page.insert_text((30, 50), text)
        if dual:
            page.insert_text((360, 50), text)
    return doc


def test_precise_reanchors_links_and_does_not_copy_file_actions():
    with (
        _make_doc("Before XYZ123") as source,
        _make_doc("After       XYZ123") as mono,
        _make_doc("Before XYZ123", dual=True) as dual,
    ):
        p = source[0]
        p.insert_link(
            {
                "kind": pymupdf.LINK_URI,
                "uri": "https://example.org/article",
                "from": p.search_for("XYZ123")[0],
            }
        )
        p.insert_link(
            {
                "kind": pymupdf.LINK_GOTO,
                "page": 1,
                "to": pymupdf.Point(23, 58),
                "from": p.search_for("Before")[0],
            }
        )
        p.insert_link(
            {
                "kind": pymupdf.LINK_LAUNCH,
                "from": pymupdf.Rect(30, 70, 105, 85),
                "file": "unrelated.txt",
            }
        )
        with pymupdf.open(stream=source.tobytes()) as src:
            restore_precise_links(src, mono, dual)
        with pymupdf.open(stream=mono.tobytes()) as result:
            links = result[0].get_links()
            assert len(links) == 1 and links[0]["uri"] == "https://example.org/article"
            assert links[0]["from"].intersects(result[0].search_for("XYZ123")[0])
        with pymupdf.open(stream=dual.tobytes()) as result:
            links = result[0].get_links()
            assert Counter(x["kind"] for x in links) == {
                pymupdf.LINK_URI: 2,
                pymupdf.LINK_GOTO: 1,
            }
            assert next(x for x in links if x["kind"] == pymupdf.LINK_GOTO)["page"] == 1
            assert any(x["from"].x0 > 330 for x in links)


def test_overprint_check_ignores_touching_line_boxes_and_repeated_strokes():
    with _make_doc("Original") as doc:
        page = doc[0]
        page.insert_text(
            (30, 110), "一种简单的测量方法", fontname="china-s", fontsize=10
        )
        page.insert_text(
            (30, 110), "一种简单的测量方法", fontname="china-s", fontsize=10
        )
        page.insert_text(
            (30, 121), "另一行是正常的文字", fontname="china-s", fontsize=10
        )
        assert not overlapping_prose(page)
        page.insert_text(
            (31, 112), "电路谐振频率随之变化", fontname="china-s", fontsize=10
        )
        assert overlapping_prose(page) >= 5


def test_repairs_only_a_flagged_page_and_preserves_bilingual_order():
    with (
        _make_doc("Original") as src,
        _make_doc("Next") as bad,
        _make_doc("Next", dual=True) as dual,
        _make_doc("New") as replacement,
    ):
        bad[0].insert_text((35, 105), "电压幅值发生了显著变化", fontname="china-s")
        bad[0].insert_text((35, 107), "实验过程和结果分析如下", fontname="china-s")
        replacement[0].insert_text((35, 105), "修复后的文字", fontname="china-s")
        source = src.tobytes()
        old = bad.tobytes(), dual.tobytes()
        issues = pages_to_repair(source, old[0], [0, 1])
        assert set(issues) == {0}
        assert not pages_to_repair(source, old[0], [1])
        with pytest.raises(ValueError, match="重排后"):
            finish_precise_outputs(source, old, {}, old[0], issues)
        from pdf2zh.precise_output import FastRepair

        notices = []
        repair = FastRepair(
            replacement.tobytes(),
            ((1, 4, "formula_mismatch"), (2, 2, "layout_collision")),
        )
        new = finish_precise_outputs(
            source,
            old,
            {},
            repair,
            issues,
            on_preserve=lambda *notice: notices.append(notice),
        )
        assert notices == [(1, 4, "formula_mismatch")]
        with pymupdf.open(stream=new[0]) as doc, pymupdf.open(stream=new[1]) as pair:
            assert "修复后的文字" in doc[0].get_text()
            assert "Next" in doc[1].get_text()
            assert (
                pair[0].get_text(clip=pymupdf.Rect(0, 0, 330, 320)).strip()
                == "Original"
            )
            assert "修复后的文字" in pair[0].get_text(
                clip=pymupdf.Rect(330, 0, 660, 320)
            )
            assert not overlapping_prose(doc[0])
