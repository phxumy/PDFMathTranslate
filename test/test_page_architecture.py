"""Whole-pipeline invariants with deterministic responses and real PDF streams."""

from __future__ import annotations

from dataclasses import replace
from itertools import permutations
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pymupdf as fitz
import pytest
from pdfminer.layout import LTLine
from test_cm_prose_and_region_recovery import run
from test_code_blocks import page_with_lines
from test_formula_prose_pipeline import render_with_fixture_translation
from test_inline_formula_images import _stencil_line

from pdf2zh.formula_geometry import analyze_stacks, find_stacks, touches_formula
from pdf2zh.page_plan import RenderPlan
from pdf2zh.page_render import render_page
from pdf2zh.page_space import Box, PageSpace, fit_row_clearance, projected_rows
from pdf2zh.translation_progress import TranslationProgressTracker


def _fraction_page(doc, operations, fill):
    page = doc.new_page(width=270, height=110)
    page.insert_text((24, 51), "The result is", fontname="tiro", fontsize=10)
    for op in operations:
        if op == "bar":
            if fill:
                page.draw_rect(
                    (82, 47.8, 96, 48.2), width=0, fill=(0, 0, 0), color=None
                )
            else:
                page.draw_line((96, 48), (82, 48), width=0.4)
        elif op == "numerator":
            page.insert_text((83, 45), "1+2", fontname="tiro", fontsize=7)
        elif op == "denominator":
            page.insert_text((87, 55), "4", fontname="tiro", fontsize=7)
        else:
            page.insert_text((99, 51), "for this sample.", fontname="tiro", fontsize=10)
    return page


def _positions(page):
    return {
        chr(value): (x, y)
        for span in page.get_texttrace()
        for value, _, (x, y), _ in span["chars"]
        if chr(value) in "1+24"
    }


@pytest.mark.parametrize("fill", [False, True])
@pytest.mark.parametrize(
    "order",
    [
        ("numerator", "bar", "denominator", "suffix"),
        ("bar", "denominator", "suffix", "numerator"),
        ("suffix", "denominator", "numerator", "bar"),
    ],
)
def test_fraction_moves_as_one_object_in_all_paint_orders(order, fill):
    with fitz.open() as doc:
        source = _fraction_page(doc, order, fill)
        before = _positions(source)
        seen = render_with_fixture_translation(
            doc,
            lambda s: s.replace("The result is", "结果是").replace(
                "for this sample.", "适用于该样本。"
            ),
        )
        assert seen == [("The result is {v0} for this sample.", "plain text")]
        assert b"PDF2ZH_" not in doc[0].read_contents()
        with fitz.open(stream=doc.tobytes()) as reopened:
            page = reopened[0]
            after = _positions(page)
            assert set(before) == set(after) == set("1+24")
            (bar,) = page.get_drawings()
            dx = bar["rect"].x0 - 82
            assert dx < -10
            for c, (x, y) in before.items():
                assert after[c] == pytest.approx((x + dx, y), abs=0.02)
            assert "结果是" in page.get_text() and "该样本" in page.get_text()


@pytest.mark.parametrize("fill", [False, True])
@pytest.mark.parametrize(
    "bad", ["漏掉公式", "伪造{v8}", "重复{v0}{v0}", "损坏{v", "空白{v0}\U0010ffff"]
)
def test_failed_formula_restores_the_whole_original_once(fill, bad):
    with fitz.open() as doc:
        page = _fraction_page(doc, ("suffix", "denominator", "bar", "numerator"), fill)
        old = _positions(page)
        render_with_fixture_translation(doc, lambda _: bad)
        with fitz.open(stream=doc.tobytes()) as result:
            page = result[0]
            assert _positions(page) == old
            assert (
                "The result is" in page.get_text()
                and "for this sample." in page.get_text()
            )
            assert "PDF2ZH" not in page.get_text() and "{v" not in page.get_text()
            (drawing,) = page.get_drawings()
            assert drawing["rect"].x0 == pytest.approx(82)
            assert page.get_pixmap().samples


def test_stroke_fill_bitmap_share_geometry_and_refuse_ambiguous_ownership():
    upper = run("x+y", x=40, y=104, size=8)
    lower = run("n", x=43.6, y=94, size=8)
    bar = LTLine(0.4, (40, 100), (50.8, 100))
    groups = {5: lower + upper}
    fill = [(4, (40, 99.8, 50.8, 100.2))]
    for order in permutations(upper + lower):
        (stack,) = find_stacks({5: order}, [bar])
        assert stack.glyphs == tuple(upper + lower)
    bar._pdf2zh_bitmap_rule = True
    assert find_stacks(groups, [bar])[0].rule is bar
    assert find_stacks(groups, fills=fill)[0].rule._pdf2zh_fraction_marker == 4
    assert not find_stacks({2: upper, 3: lower}, [bar])
    assert not find_stacks(groups, [bar], fill)
    assert not find_stacks({5: upper}, [bar])
    assert not find_stacks({5: run("text", x=40, y=104) + lower}, [bar])
    assert not find_stacks(groups, [LTLine(0.4, (40, 100), (50.8, 101))])


def test_failed_image_translation_leaves_all_original_stencils_in_place():
    with _stencil_line() as doc:
        before = doc[0].get_image_info(hashes=True)
        render_with_fixture_translation(
            doc, lambda _: "missing stencils", scientific=True
        )
        after = doc[0].get_image_info(hashes=True)
        assert [(i["digest"], i["bbox"]) for i in before] == [
            (i["digest"], i["bbox"]) for i in after
        ]
        assert "The measured value equals" in doc[0].get_text()
        assert b"PDF2ZH_" not in doc[0].read_contents()


def test_missing_artwork_after_analysis_rolls_back_even_if_marker_matches():
    converter, page = page_with_lines(["Value x"], "Times-Roman")
    char = list(page)[-1]
    char.fontname = "CMMI10"
    line = LTLine(0.35, (char.x0, 747), (char.x1, 747))
    page.add(line)
    draft = converter.receive_layout(page, preview_only=True)
    assert draft.source_formulas[0].rules == (line,)
    # Simulate a faulty later pass losing the rule but retaining the marker.
    draft.varl[0].clear()
    plan = RenderPlan.build(draft, draft.sstk, ["New {v0}"])
    rejected = {}
    ops = render_page(converter, plan, rejected)
    assert rejected == {0: "detached_artwork"}
    assert ops.count("0.350000 w") == 1 and "4e6577" not in ops


def test_ambiguous_stacks_and_distant_rulings_are_never_claimed():
    upper = run("x+y", x=40, y=104, size=8)
    lower = run("n", x=43.6, y=94, size=8)
    bar = LTLine(0.4, (40, 100), (50.8, 100))
    layout = analyze_stacks({1: upper, 2: lower}, [bar])
    assert not layout.movable and layout.stationary[0].rule is bar
    assert not touches_formula(LTLine(0.3, (160, 110), (190, 110)), upper)
    assert not touches_formula(LTLine(0.3, (41, 350), (50, 350)), upper)


def test_small_existing_overlap_never_grants_the_other_column():
    space = PageSpace(Box(0, 0, 300, 800))
    space.reserve(0, Box(20, 30, 61, 40))
    space.reserve(1, Box(60, 30, 155, 40))
    assert space.clear(0, Box(20, 30, 61, 40))
    assert not space.clear(0, Box(20, 30, 92, 40))


def test_lookahead_analyzes_once_even_when_draft_is_deferred():
    converter, page = page_with_lines(["A simple sentence."], "Times-Roman")
    converter._pending_page = None
    converter._reading_flow_enabled = lambda: True
    converter._prepare_continuation_overrides = Mock()
    converter._analyze_page = Mock(wraps=converter._analyze_page)
    converter._translate_planned_segments = Mock(return_value=["Translated."])
    assert converter.end_page(SimpleNamespace(page_xref=77)) == {}
    draft = converter._pending_page
    assert draft.assets.original_rows[0] == list(page)
    assert "TJ" in converter.flush_deferred_pages()[77]
    converter._analyze_page.assert_called_once_with(page, 77)
    converter._translate_planned_segments.assert_called_once()
    assert converter.flush_deferred_pages() == {}


def test_changed_measurement_rolls_back_one_paragraph_not_the_page():
    converter, page = page_with_lines(
        ["Original 2.5 ms.", "Other paragraph."], "Times-Roman"
    )
    converter.layout[0][730:] = 2
    converter.layout[0][:730] = 3
    converter.layout_region_types = {0: {2: "plain text", 3: "plain text"}}
    tracker = TranslationProgressTracker(1)
    converter.preservation_callback = tracker.preserve
    converter._translate_planned_segments = lambda *a, **kw: ["Bad 3.5 ms.", "Correct."]
    ops = converter.receive_layout(page)
    assert tracker.page_completed(1).preserved == ((1, 1, "number_mismatch"),)
    assert "Correct.".encode().hex() in ops and "Bad".encode().hex() not in ops
    for ch in list(page)[: len("Original 2.5 ms.")]:
        matrix = " ".join(f"{value:f}" for value in ch.matrix)
        assert ops.count(f"{matrix} Tm [<{ch.cid:02x}>] TJ") == 1


def test_space_reserves_both_future_source_and_accepted_target():
    space = PageSpace(Box(0, 0, 200, 120))
    space.reserve(0, Box(10, 50, 40, 60))
    space.reserve(1, Box(95, 50, 125, 60))
    row = ((10, 52, Box(0, -2, 112, 8)),)
    scale = space.place(0, row, 1)
    assert 0.70 < scale and 10 + (112 + 4.5) * scale <= 95
    assert not space.clear(2, Box(75, 52, 90, 60))
    assert space.clear(2, Box(10, 65, 170, 77))
    assert space.place(1, ((95, 52, Box(0, -2, 500, 8)),), 1) is None
    assert space.clear(2, Box(140, 50, 190, 60))


def test_wrapped_row_and_centered_block_share_projection_with_renderer():
    rows = tuple(
        projected_rows(
            {0: Box(20, -2, 40, 8), 1: Box(10, -2, 90, 8)}, 20, 10, 72, 12, [0, 18]
        )
    )
    assert rows[1][2].transform(*rows[1][:2], 0.5) == Box(10, 62, 50, 67)
    (centered,) = projected_rows(
        {0: Box(10, -2, 90, 8)}, 10, 10, 70, 12, None, (70, 50)
    )
    assert centered[2].transform(*centered[:2], 0.5) == Box(50, 69, 90, 74)


def test_two_tall_inline_objects_get_clearance_before_scaling():
    ink = {0: Box(10, -9, 60, 8), 1: Box(10, -2, 65, 13)}
    offsets, scale = fit_row_clearance(ink, 2, 12, None, 1.0, 26)
    assert offsets[1] > 22
    assert scale * (offsets[1] + 12) <= 26.001
    boxes = [
        box.transform(x, y, scale)
        for x, y, box in projected_rows(ink, 10, 10, 80, 12, offsets)
    ]
    assert not boxes[0].overlaps(boxes[1])


@pytest.mark.parametrize("length, expected", [(21, True), (80, False)])
def test_neighboring_column_constrains_translation_before_paint(length, expected):
    converter, page = page_with_lines(["Original.", "Fixed."], "Times-Roman")
    for ch in list(page)[9:]:
        ch.set_bbox((ch.x0 + 80, ch.y0 + 16, ch.x1 + 80, ch.y1 + 16))
        ch.matrix = (*ch.matrix[:4], ch.x0, ch.y0)
        ch._pdf2zh_source_text_state = replace(
            ch._pdf2zh_source_text_state, matrix=ch.matrix
        )
    converter.layout[0] = np.full((800, 600), 2)
    converter.layout[0][:, 125:] = 0
    converter.layout_region_types = {0: {2: "plain text"}}
    converter._translate_planned_segments = lambda sources, *a, **kw: [
        "X" * length,
        sources[1],
    ]
    notes = []
    converter.preservation_callback = lambda *args: notes.append(args)
    ops = converter.receive_layout(page)
    if expected:
        assert not notes
        size = float(ops.split("/tiro ")[1].split()[0])
        assert 50 + (length * 0.5 + 0.45) * size <= 130.1 and size > 5
    else:
        assert notes == [(1, 1, "layout_collision")]
        assert "/tiro" not in ops and "[<4f>]" in ops
