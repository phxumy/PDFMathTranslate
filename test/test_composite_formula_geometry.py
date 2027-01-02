"""Geometric evidence for split glyphs, narrow strokes and attached indices."""

import re
from types import SimpleNamespace

import pymupdf as fitz
import pytest
from pdfminer.pdfinterp import PDFResourceManager

from pdf2zh.content_contract import ContentContract
from pdf2zh.converter import PDFConverterEx, _restore_split_prose_suffixes
from pdf2zh.formula_geometry import (
    analyze_stacks,
    angle_outline,
    attach_absolute_delimiters,
    attach_angle_pairs,
    attach_overlines,
    composite_symbol_ids,
    decimal_tails,
    split_region_math,
)
from pdf2zh.layered_equations import bind_overprinted_marks, interleaved_math_ids
from pdf2zh.pdfinterp import PDFPageInterpreterEx
from test_cm_prose_and_region_recovery import run
from test_formula_prose_pipeline import render_with_fixture_translation


def _paragraph(kind="plain text"):
    return SimpleNamespace(region_kind=kind, break_offsets=[])


def _angle(x, y, side):
    return tuple(
        (x + side * dx, y + dy)
        for dx, dy in [(0, 0), (2.5, 4), (0, 8), (0.32, 8), (2.82, 4), (0.32, 0)]
    )


@pytest.mark.parametrize(
    "mode",
    [
        "single",
        "missing",
        "same",
        "shift",
        "wide",
        "many",
        "repeated",
        "owner",
        "empty",
        "rotate",
        "shadow",
    ],
)
def test_brackets_require_unique_ink_inside_a_mirrored_pair(mode):
    left, right = _angle(40, 98, -1), _angle(45, 98, 1)
    assert angle_outline(left) == -1 and angle_outline(right) == 1
    assert angle_outline(left[3:] + left[:3]) == -1
    assert angle_outline(right[::-1]) == 1
    assert not angle_outline((left[0], left[2], left[1], *left[3:]))
    if mode == "same":
        right = _angle(45, 98, -1)
    elif mode == "shift":
        right = _angle(45, 100, 1)
    elif mode == "wide":
        right = _angle(57, 98, 1)
    candidates = [(1, left), (2, right)]
    if mode == "missing":
        candidates.pop()
    if mode == "shadow":
        candidates.append((3, right))
    symbol = run("I", 40.7, 100, "Oblique", 8)
    if mode == "rotate":
        symbol[0].matrix = (0, 1, -1, 0, 40.7, 100)
    glyphs = list(symbol)
    if mode == "many":
        glyphs.extend(run("k", 41, 100, "Italic", 6))
    runs = [symbol, symbol] if mode == "owner" else [symbol]
    texts = ["{v0}{v0}" if mode == "repeated" else "{v0} and {v1}"]
    if mode == "empty":
        texts = ["no live marker"]
    rows = [[] for _ in runs]
    for _ in range(2):
        attach_angle_pairs(
            candidates, runs, rows, [0] * len(runs), [_paragraph()], texts, glyphs
        )
    if mode != "single":
        assert not any(rows)
        return
    assert [r._pdf2zh_fraction_marker for r in rows[0]] == [1, 2]
    for rule, path in zip(rows[0], (left, right)):
        assert rule._pdf2zh_stack_rule
        for (dx, dy), original in zip(rule._pdf2zh_polygon, path):
            assert (rule.x0 + dx, rule.y0 + dy) == pytest.approx(original)


@pytest.mark.parametrize(
    "color,accepted", [(0, True), ((0, 0, 0, 1), True), ((0, 0, 1), False)]
)
def test_parser_short_bar_is_not_a_fraction_and_outlines_keep_unique_ids(
    color, accepted
):
    manager = PDFResourceManager()
    device = PDFConverterEx(manager)
    parser = PDFPageInterpreterEx(manager, device, {})
    parser.ctm = (1, 0, 0, 1, 0, 0)
    parser.graphicstate = SimpleNamespace(ncolor=color)
    page = device.cur_item = SimpleNamespace()
    points = _angle(40, 98, -1)
    parser.curpath = [
        ("m", *points[0]),
        *(("l", *p) for p in points[1:]),
        ("l", *points[0]),
        ("h",),
    ]
    parser._record_filled_horizontal_rule()
    parser.curpath = [
        ("m", 12, 18),
        ("l", 14.3, 18),
        ("l", 14.3, 18.3),
        ("l", 12, 18.3),
        ("h",),
    ]
    parser._record_filled_horizontal_rule()
    assert not hasattr(page, "_pdf2zh_fraction_candidates")
    assert not hasattr(page, "_pdf2zh_filled_rules")
    if accepted:
        assert page._pdf2zh_angle_candidates == [(0, points)]
        assert page._pdf2zh_short_accents == [(1, (12, 18, 14.3, 18.3))]
    else:
        assert not vars(page)


@pytest.mark.parametrize(
    "change",
    [
        "normal",
        "second",
        "single",
        "tall",
        "outside",
        "bar_in_ket",
        "duplicate",
        "different_height",
        "word",
    ],
)
def test_only_paired_vertical_fills_inside_both_argument_gaps_can_move(change):
    call = (
        run("F(", 20, 90, "Body", 10)
        + run("r", 32, 90, "Bold", 10)
        + run(")", 39.5, 90, "Body", 10)
    )
    bars = [(3, (30.2, 88.5, 30.8, 98)), (4, (37.7, 88.5, 38.3, 98))]
    runs = [call]
    if change == "second":
        runs.append(call)
    if change == "single":
        bars.pop()
    if change == "tall":
        bars[0] = (3, (30.2, 42, 30.8, 98))
    if change == "outside":
        bars[1] = (4, (40, 88.5, 40.6, 98))
    if change == "bar_in_ket":
        call[3].get_text = lambda: "⟩"
    if change == "duplicate":
        bars.append((5, bars[0][1]))
    if change == "different_height":
        bars[0] = (3, (30.2, 88.5, 30.8, 97.2))
    if change == "word":
        call[2].get_text = lambda: "in"
    lines = [[] for _ in runs]
    for _ in range(2):
        attach_absolute_delimiters(
            bars, runs, lines, [0] * len(runs), [_paragraph()], ["{v0} {v1}"]
        )
    if change == "normal":
        assert [l._pdf2zh_fraction_marker for l in lines[0]] == [3, 4]
        for r, (_, rect) in zip(lines[0], bars):
            assert r.bbox == pytest.approx(rect)
    else:
        assert not any(lines)


def test_real_pdf_chevrons_follow_a_moved_variable_only_once():
    with fitz.open() as doc:
        p = doc.new_page(width=310, height=140)
        p.insert_text((12, 70), "The expected value is", fontname="tiro", fontsize=10)
        p.insert_text((118, 70), "I", fontname="tiit", fontsize=10)
        p.insert_text((128, 70), "in each measurement.", fontname="tiro", fontsize=10)
        for x, side in [(117.4, -1), (122, 1)]:
            p.draw_polyline(
                _angle(x, 64, side), fill=(0, 0, 0), color=None, closePath=True
            )
        original = sorted([d["rect"] for d in p.get_drawings()], key=lambda r: r.x0)

        def translate(t):
            return re.sub(r"The expected value is\s*", "期望值", t).replace(
                "in each measurement.", "不变。"
            )

        seen = render_with_fixture_translation(doc, translate, scientific=True)
        assert any("{v" in s for s, _ in seen)
        after = doc[0]
        chars = [
            c
            for span in after.get_texttrace()
            for c in span["chars"]
            if c[0] == ord("I")
        ]
        assert len(chars) == 1
        dx = chars[0][2][0] - 118
        assert dx < -20
        shapes = sorted(
            [s["rect"] for s in after.get_drawings() if s["type"] == "f"],
            key=lambda r: r.x0,
        )
        assert len(original) == len(shapes) == 2
        for a, b in zip(original, shapes):
            assert b.x0 - a.x0 == pytest.approx(dx, abs=0.05)
            assert b.width == pytest.approx(a.width, abs=0.05)


@pytest.mark.parametrize(
    "change",
    [
        "plain",
        "sub",
        "roman",
        "tall",
        "above",
        "neighbor",
        "raised",
        "rotated",
        "gap",
        "other",
        "duplicate",
    ],
)
def test_small_italic_overbar_does_not_collect_another_operand(change):
    base = run("I", 10, 100, "RegularItalic", 8)[0]
    base.x1 = 12.3
    main = [base]
    bar = (10.85, 106.35, 13.63, 106.66)
    if change == "sub":
        main += run("p", 12.4, 98, "Body", 5)
    if change == "roman":
        base.fontname = "Roman"
    if change == "rotated":
        base.matrix = (0, 1, -1, 0, 0, 0)
    if change == "tall":
        bar = (10.85, 106.35, 13.63, 107.25)
    if change == "above":
        main += run("a", 10.9, 109, "Roman", 6)
    if change == "raised":
        bar = (10.85, 108.5, 13.63, 108.9)
    if change == "neighbor":
        main += run("x", 11, 100, "Italic", 8)
    if change == "gap":
        bar = (12.2, 106.35, 15, 106.66)
    rows = [[]]
    for _ in range(2):
        attach_overlines(
            [(41, bar)],
            [main],
            rows,
            [0],
            [_paragraph("table_cell" if change == "other" else "figure_caption")],
            ["{v0} {v0}" if change == "duplicate" else "Mean {v0}"],
        )
    assert len(rows[0]) == int(change in ("plain", "sub"))


@pytest.mark.parametrize("ch", ["ℛ", "ℌ", "ℂ", "ℏ", "𝕋", "𝛀"])
def test_letterlike_math_must_not_change_between_styles(ch):
    c = ContentContract.capture(f"Consider {ch} at the input.", {})
    assert c.violation("输入为" + ch + "。", {}) is None
    assert c.violation("输入为R。", {}) == "identifier_mismatch"
    assert c.violation("输入为ℜ。", {}) == "identifier_mismatch"


@pytest.mark.parametrize(
    "change", ["plain", "reversed", "minus", "under", "rotated", "roman"]
)
def test_horizontal_overprint_is_not_an_arithmetic_minus(change):
    x = 30 if change != "minus" else 35
    bar = run("−", 30, 100, "Symbol", 10)[0]
    h = run("h", x, 96 if change == "under" else 100, "Body-I", 10)[0]
    if change == "rotated":
        h.matrix = (0, 1, -1, 0, 0, 0)
    if change == "roman":
        h.fontname = "Upright"
    row = [h, bar] if change == "reversed" else [bar, h]
    assert composite_symbol_ids({7: row}) == (
        {id(h), id(bar)} if change in ("plain", "reversed") else set()
    )


@pytest.mark.parametrize(
    "variant", ["ok", "open", "offset", "roman", "rotated", "gap", "different"]
)
def test_wide_accent_stays_above_two_enclosed_italic_indices(variant):
    left = run("|", 10, 95, "Math", 10)
    label = run("ij", 14.5, 95, "Text.I", 10)
    right = run("⟩", 23.5, 95, "Math", 10)
    hat = run("˜", 15.7, 97.4, "Accents", 10)[0]
    hat.x1 = 22.3
    if variant == "open":
        right = []
    if variant == "offset":
        hat.x0 += 2.0
    if variant == "roman":
        label[0].fontname = "Text"
    if variant == "different":
        label[-1].fontname = "Other.I"
    if variant == "rotated":
        right[0].matrix = (0, 1, -1, 0, 0, 0)
    if variant == "gap":
        label[-1].x0 += 2
    row = [*left, hat, *label, *right]
    assert composite_symbol_ids({2: row}) == (
        set(map(id, row)) if variant == "ok" else set()
    )


@pytest.mark.parametrize(
    "rise,script,expected",
    [(2.3, False, True), (0, True, True), (0, False, False), (-1, True, False)],
)
def test_centered_hat_respects_advance_and_script_evidence(rise, script, expected):
    hat = run("ˆ", 22, 95 + rise, "Accents", 10)[0]
    hat.x1 = 25
    base = run("E", 20, 95, "Example.I", 10)[0]
    base.x1 = 27
    tag = run("k", 27, 93, "Body", 7) if script else []
    assert composite_symbol_ids({3: [hat, base, *tag]}) == (
        {id(hat), id(base)} if expected else set()
    )


def test_verified_tilde_on_narrow_base_and_lowered_index_require_geometry():
    hat = run("e", 39.5, 103, "Symbols", 10)[0]
    hat.font = SimpleNamespace(_pdf2zh_verified_codes={3: "˜"})
    hat.cid = 3
    call = (
        run("f", 40, 100, "Text-I", 10)
        + run("1", 44.5, 98, "Text", 7)
        + run("(k)", 47.65, 100, "Body", 10)
    )
    assert composite_symbol_ids({1: [hat, *call]}) == set(map(id, [hat, *call]))
    hat.cid = 9
    call[1].y0 = 100
    assert not composite_symbol_ids({1: [hat, *call]})


@pytest.mark.parametrize(
    "mode", ["ok", "unlabelled", "font", "shift", "gap", "class", "short", "word"]
)
def test_decimal_crossing_a_layout_edge_reclaims_only_adjacent_digits(mode):
    glyphs = run("0.126789", 10, 99, "Body", 9)
    known, other = glyphs[:5], glyphs[5:]
    if mode == "font":
        other[0].fontname = "Math"
    if mode == "shift":
        other[0].y0 += 2
    if mode == "gap":
        other[0].x0 += 5
    if mode == "word":
        known[1].get_text = lambda: ":"
    if mode == "short":
        known, other = glyphs[:4], glyphs[4:]
    if mode == "class":
        other = other[:1]
    if mode == "unlabelled":
        other = []
    assert decimal_tails(glyphs, {5: known}, other) == (
        {id(c): 5 for c in other} if mode == "ok" else {}
    )


@pytest.mark.parametrize("relation", ["–", "−", "≠"])
def test_relabelled_zero_comparison_keeps_source_operator_and_checks_context(relation):
    parts = run("p" + relation + "0", 10, 90, "Body", 9)
    parts[1].fontname = "Symbol"
    m = split_region_math(parts, {2: parts}, ())
    assert len(m) == 1 and m[0].glyphs == tuple(parts)
    assert not split_region_math(parts, {2: parts[:2], 3: parts[2:]}, ())
    before = run("a", 5.95, 90, "Body", 9)
    assert not split_region_math(before + parts, {2: before + parts}, ())


def test_scripts_and_single_digit_fraction_can_fit_within_a_protected_run():
    upper = run("1", 31, 102.2, "Math", 6)
    lower = run("2", 30.8, 94, "Math", 6)
    glyphs = upper + lower
    assert analyze_stacks(
        {1: glyphs}, fills=[(73, (30, 99.9, 34.3, 100.1))], protected=True
    ).movable
    assert not analyze_stacks(
        {1: glyphs}, fills=[(73, (28, 99.9, 36.4, 100.1))], protected=True
    ).movable
    power = run("g", 30.6, 102.2, "Math", 6) + run("2", 34.8, 105.1, "Text", 5.1)
    denom = run("d", 32.3, 94.2, "Math", 6)
    # A protected expression needs to span 84% of the line. The ink
    # here is 6.495 points wide, so 7.7 qualifies but 7.8 does not.
    bar = (43, (30, 99.85, 37.7, 100.15))
    assert analyze_stacks({1: power + denom}, fills=[bar], protected=True).movable
    assert not analyze_stacks(
        {1: power + denom}, fills=[(43, (30, 99.85, 37.8, 100.15))], protected=True
    ).movable
    power[-1].y0 += 3
    assert not analyze_stacks({1: power + denom}, fills=[bar], protected=True).movable


@pytest.mark.parametrize("change", ["none", "extra", "wrong_height", "too_wide"])
def test_index_letters_and_separators_painted_in_different_passes(change):
    sub = (
        run("x", 25, 98, "Italic", 7)
        + run("y", 30, 98, "Italic", 7)
        + run("z", 35, 98, "Italic", 7)
    )
    commas = run(",", 28.5, 98, "Text", 7) + run(",", 33.5, 98, "Text", 7)
    for c in commas:
        c.x1 = c.x0 + 1.25
    if change == "extra":
        commas.append(run(",", 28.5, 98, "Text", 7)[0])
        commas[-1].x1 = 29.75
    if change == "wrong_height":
        commas[0].y0 += 2
    if change == "too_wide":
        commas[1].x1 += 4
    runs = [run("σ", 20, 100, "Italic", 10) + sub]
    s = ["Given {v0},, and the state."]
    p = _paragraph()
    p.break_offsets = [15]
    bind_overprinted_marks(s, [p], runs, [0], [[]], [commas])
    if change == "none":
        assert (
            not commas
            and s == ["Given {v0} and the state."]
            and p.break_offsets == [13]
        )
        assert "".join(c.get_text() for c in runs[0]) == "σx,y,z"
    else:
        assert s[0].startswith("Given {v0},,") and len(runs[0]) == 4


def test_input_layer_unit_and_separate_powers_remain_one_measurement():
    prose = run("This example is experimental", 10, 82, "Body", 10)
    main = run("S<5×10", 10, 100, "Body", 10.12)
    main[0].fontname = "Body-Italic"
    end = main[-1].x1
    power = run("−21", end, 104, "Body", 6.7)
    unit = run("A", power[-1].x1, 100, "Body", 10.12)
    square = run("2", unit[-1].x1, 104, "Body", 6.7)
    hz = run("Hz", square[-1].x1, 100, "Body", 10.12)
    inv = run("−1", hz[-1].x1, 104, "Body", 6.7)
    all_math = main + unit + hz + power + square + inv
    assert interleaved_math_ids(all_math + prose) == set(map(id, all_math))
    power[0].y0 = 97
    assert not interleaved_math_ids(all_math + prose)


def test_nonbreaking_space_before_a_connecting_word_is_not_a_unit():
    word = run("means", 3, 100, "Times-Roman", 10)
    p = _paragraph()
    for value, expected in [
        ("by", "means by which"),
        ("kW", "means{v0} which"),
        ("of", "means of which"),
    ]:
        raw = "\xa0" + value
        chars = run(raw, word[-1].x1, 100, "Times-Roman", 10)
        text = ["means{v0} which"]
        _restore_split_prose_suffixes(text, [p], [chars], [0], [list(word)], None)
        assert text == [expected]
