"""Publisher-independent evidence at formula/prose boundaries and drawing layers."""

import re
from types import SimpleNamespace

import pymupdf as fitz
import pytest

from pdf2zh.content_contract import ContentContract
from pdf2zh import verified_ttf
from pdf2zh.converter import (
    _italic_prose_blocks,
    _release_standalone_italic_headings,
    _is_high_confidence_prose_italic,
    _complete_footnote_edges,
    _decode_formula_glyph,
    _is_scripted_table_symbol,
    _publisher_accent_word,
)
from pdf2zh.formula_geometry import (
    analyze_stacks,
    attach_overlines,
    division_fill,
    join_delimited_pairs,
    join_enclosed_operands,
    layered_runs,
)
from pdf2zh.glyphs import math_text
from pdf2zh.page_space import leading_exclusion
from pdf2zh.translation_policy import DocumentTranslationPolicy, SourceSegment
from pdf2zh.translator import CodexTranslator
from pdf2zh.translation_quality import measurement_spans, normalize_scientific_reflow
from test_caption_prose_delimiters import release
from test_cm_prose_and_region_recovery import run
from test_formula_prose_pipeline import render_with_fixture_translation
from test_table_scripted_symbols import cell


@pytest.mark.parametrize(
    "change", ["none", "ordinary", "owner", "baseline", "distant", "rotated", "word"]
)
def test_late_delimiters_protect_letters_that_spell_a_preposition(change):
    first = run("A=", 10, 100, "Body", 10) + run("x+", 24, 100, "Body", 10)
    word = run("in", 34, 100, "Italic", 10)
    second = (
        run("δω", 43, 100, "Italic", 10)
        + run("(", 19.5, 108, "Math", 10)
        + run(")", 52, 108, "Math", 10)
    )
    if change == "ordinary":
        second = run("(δω)", 43, 100, "Math", 10)
    elif change == "baseline":
        word[1].y0 += 8
    elif change == "distant":
        second[0].x0 += 2
    elif change == "rotated":
        word[1].matrix = (0, 1, -1, 0, 0, 0)
    elif change == "word":
        word[1].get_text = lambda: "s"
    text = ["Here {v0} in{v1}."]
    paragraphs = [SimpleNamespace(break_offsets=[4, len(text[0])])]
    formulas = [first, second]
    chars = [word[:]]
    rules = [[1], [2]]
    join_enclosed_operands(
        text, paragraphs, formulas, [0, int(change == "owner")], rules, chars
    )
    if change == "none":
        assert text == ["Here {v0}."]
        assert formulas[0] == first + word + second and not chars[0]
        assert rules[0] == [1, 2] and paragraphs[0].break_offsets == [4, len(text[0])]
    else:
        assert (
            text == ["Here {v0} in{v1}."] and chars[0] == word and rules == [[1], [2]]
        )


@pytest.mark.parametrize(
    "label", ["1) Dephasing:", "2) g Control:", "3) Signal (RF) Calibration:"]
)
def test_numbered_heading_with_label_gap_does_not_hide_prose(label):
    from test_italic_translation import fake_run

    chars = fake_run(label)
    for c in chars[2:]:
        c.x0 += 6
        c.x1 += 6
    assert _is_high_confidence_prose_italic(chars, 10) == label
    for c in chars[2:]:
        c.x0 += 20
        c.x1 += 20
    assert _is_high_confidence_prose_italic(chars, 10) is None


@pytest.mark.parametrize(
    "label", ["1) X:", "3) g = Y:", "1) I (x) + Z:", "3) Matrix (2,4):"]
)
def test_short_numbered_math_is_not_a_heading(label):
    from test_italic_translation import fake_run

    assert _is_high_confidence_prose_italic(fake_run(label), 10) is None


def test_one_stretched_interword_space_inside_numbered_heading():
    from test_italic_translation import fake_run

    chars = fake_run("1) Phase Control:")
    idx = next(i for i, c in enumerate(chars) if c.get_text() == "C")
    left = chars[idx - 1]
    for width in (9, 12):
        delta = left.x1 + width - chars[idx].x0
        for c in chars[idx:]:
            c.x0 += delta
            c.x1 += delta
        assert (_is_high_confidence_prose_italic(chars, 10) is not None) == (width == 9)


def test_extended_italic_paragraph_preserves_contractions_and_excludes_scripts():
    import numpy as np
    from test_italic_translation import fake_run

    text = (
        "I’ve updated the original article with my observations from this work and the other reports. "
        "The text was published with permission. Send questions to me@example.org."
    )
    body = fake_run(text, fontname="CMTI10")
    layout = np.full((1200, 1200), 2)
    assert _italic_prose_blocks(body, layout, {2: "plain text"}) == set(map(id, body))
    assert not _italic_prose_blocks(body[:52], layout, {2: "plain text"})
    assert not _italic_prose_blocks(body, layout, {2: "table_cell"})
    body[-1].size = 6
    assert id(body[-1]) not in _italic_prose_blocks(body, layout, {2: "plain text"})


@pytest.mark.parametrize(
    "label", ["1) Phase Noise: The", "2) Shot Noise: Photo-", "3) Amplifier’s Noise: A"]
)
def test_numbered_heading_can_include_one_prose_word_from_the_next_run(label):
    from test_italic_translation import paragraph, fake_run

    text = "detection at the output gives the measured response."
    a, b = paragraph(region_kind="plain text"), paragraph(region_kind="plain text")
    a.layout_class = b.layout_class = 7
    a.x1 = b.x = 175
    segments = ["{v0}", text]
    _release_standalone_italic_headings(segments, [fake_run(label)], [0], [a, b])
    assert segments == ["", label + ("" if label.endswith("-") else " ") + text]
    b.layout_class = 8
    segments = ["{v0}", text]
    _release_standalone_italic_headings(segments, [fake_run(label)], [0], [a, b])
    assert segments == ["{v0}", text]


def test_overline_under_word_gap_cannot_collect_previous_line_letters():
    # The outer limits of the covered area belong to the *lower* row.
    words = run("last", 27.2, 104, "Roman", 9) + run("the", 47, 104, "Roman", 9)
    x = run("X", 39.2, 93, "Italic", 9)
    index = run("q", 44, 91.7, "Roman", 6.3)
    rule = (18, (39.2, 100, 47.1, 100.3))
    assert not analyze_stacks({2: words + x + index}, fills=[rule]).movable
    lines = [[]]
    for _ in range(2):
        attach_overlines(
            [rule],
            [x + index],
            lines,
            [0],
            [SimpleNamespace(region_kind="plain text")],
            ["Mean {v0}."],
        )
    assert [q._pdf2zh_fraction_marker for q in lines[0]] == [18]


def test_indexed_overbar_requires_a_unique_live_owner():
    run1 = run("A", 40, 92, "Italic", 10) + run("x", 44.5, 90, "Roman", 7)
    rule = (6, (40, 100, 48.3, 100.33))
    lines = [[], []]
    p = SimpleNamespace(region_kind="plain text")
    attach_overlines([rule], [run1, run1], lines, [0, 0], [p], ["{v0} and {v1}"])
    assert not any(lines)
    attach_overlines([rule], [run1, run1], lines, [0, 0], [p], ["{v1}"])
    assert not lines[0] and len(lines[1]) == 1


def test_separate_font_layers_with_equal_em_are_one_physical_run():
    before = run("These values represent the signal", 2, 100, "Body", 10)
    coeff = run("5", 168, 100, "Text", 10)
    times = run("×", 175, 100, "Math", 10)
    base = run("10", 182, 100, "Text", 10)
    minus = run("−", 191, 104, "Math", 7)
    power = run("6", 194.2, 104, "Text", 7)
    after = run("not prose", 202, 100, "Body", 10)
    raw = before + times + minus + coeff + base + power + after
    (block,) = layered_runs({2: raw}, set(), [])
    assert "".join(math_text(c) for c in block.glyphs) == "5×10−6"
    assert block.members == {id(c) for c in coeff + times + base + minus + power}
    assert not layered_runs({2: raw}, {id(c) for c in times + minus}, [])
    assert not layered_runs(
        {2: before + times + run("ordinary", 168, 100, "Text", 10) + after}, set(), []
    )


@pytest.mark.parametrize("character,expected", [("¼", "="), ("m", "μ"), (";", ",")])
def test_verified_outline_is_context_only(character, expected):
    c = run(character)[0]
    c.cid = 12
    c.font = SimpleNamespace(to_unichr=lambda cid: character)
    assert math_text(c) == character
    c.font._pdf2zh_verified_codes = {13: "another", 12: expected}
    assert math_text(c) == _decode_formula_glyph(c) == expected
    assert c.cid == 12 and c.get_text() == character


@pytest.mark.parametrize("valid", [True, False])
def test_delimiters_rejoin_only_across_a_certified_matching_comma(valid):
    left = run("a∈[0", 20, 100, "Math", 10)
    right = run("X]", 43, 100, "Math", 10)
    comma = run(";", 38, 100, "Math", 10)[0]
    if valid:
        comma.cid = 59
        comma.font = SimpleNamespace(_pdf2zh_verified_codes={59: ","})
    texts = ["data {v0}; {v1} in the interval"]
    p = SimpleNamespace(layout_class=2, size=10, break_offsets=[len(texts[0])])
    chars = [[comma]]
    formulas = [left, right]
    join_delimited_pairs(texts, [p], formulas, [0, 0], [[], []], chars)
    assert ("; {v1}" not in texts[0]) == valid
    assert (len(formulas[0]) == 7) == valid
    assert p.break_offsets == [len(texts[0])]
    assert (not chars[0]) == valid


@pytest.mark.parametrize(
    "suffix,allowed",
    [(".(b),(c)", True), (".(b),(d)", False), (".(c)", False), (".(b)", True)],
)
def test_caption_releases_panel_sequence_only_at_a_confirmed_boundary(suffix, allowed):
    source = "Fig. 2. (a) Response for {v0} Ex- tracted data."
    text, group, _ = release(source, "x2" + suffix)
    assert (text != source) == allowed
    if allowed:
        assert "".join(c.get_text() for c in group) == "x2"
        assert suffix[1:] in text


def test_unit_in_same_cell_does_not_turn_a_subscript_into_a_word():
    symbol = cell("Custom.I")
    tail = lambda t: run(t, symbol[-1].x1 + 2.3, 500, "Roman", 9.5)
    assert _is_scripted_table_symbol(symbol + tail("(ns)"))
    assert not _is_scripted_table_symbol(symbol + tail("(mean)"))
    assert not _is_scripted_table_symbol(symbol + tail("final"))


def test_relation_quantity_cannot_be_separated_by_added_chinese_or_rewrapped():
    source = "Typical {v1} 0.2–0.3 GHz and {v2} ns."
    values = {"{v1}": "f/2π=", "{v2}": "T∼3"}
    damaged = "通常{v1}为 0.2–0.3 GHz，{v2}为 ns。"
    repaired = normalize_scientific_reflow(source, damaged, values)
    assert repaired == "通常{v1} 0.2–0.3 GHz，{v2} ns。"
    assert [repaired[a:b] for a, b in measurement_spans(repaired, values)] == [
        "{v1} 0.2–0.3 GHz",
        "{v2} ns",
    ]
    facts = ContentContract.capture(source, values)
    assert facts.violation(repaired, values) is None
    assert facts.violation(damaged, values) == "measurement_mismatch"
    assert (
        facts.violation(repaired.replace(" ns", " ms"), values)
        == "measurement_mismatch"
    )
    changed = damaged.replace("0.2", "0.4")
    assert "{v1}为" in normalize_scientific_reflow(source, changed, values)
    assert facts.violation(changed, values) == "number_mismatch"


@pytest.mark.parametrize("month", ["July", "Jul.", "JULY"])
def test_publication_month_compares_at_its_own_precision(month):
    check = ContentContract.capture(f"({month} 2023)", {})
    assert check.violation("（2023年7月）", {}) is None
    assert check.violation("（2023年6月）", {}) == "number_mismatch"
    assert check.violation("（2023年7月1日）", {}) == "number_mismatch"


def test_vector_slash_not_relocated_without_matching_operands():
    shape = [(49, 106), (49.5, 106), (45.5, 98), (45, 98)]
    assert division_fill(shape)
    assert not division_fill([shape[0], shape[2], shape[1], shape[3]])
    assert not division_fill([(49, 106), (49.5, 106), (49.5, 98), (49, 98)])
    letters = run("independent measurement", 120, 100, "Body", 10)
    right = run("Q", 50, 100, "Symbol", 10)
    left = run("1", 40, 100, "Times", 10)
    (only,) = layered_runs({3: letters + right + left}, set(), [(10, shape)])
    assert len(only.rules) == 1
    assert only.rules[0]._pdf2zh_fraction_marker == 10
    (missed,) = layered_runs(
        {3: letters + right + left}, set(), [(10, [(x, y - 16) for x, y in shape])]
    )
    assert not missed.rules


def test_real_slash_follows_its_operands_while_a_remote_shape_stays_fixed():
    with fitz.open() as doc:
        page = doc.new_page(width=340, height=130)
        page.insert_text(
            (10, 45), "The observed value is", fontname="helv", fontsize=10
        )
        # Inverse content order and distinct typefaces, one shared baseline.
        page.insert_text((134, 45), "Q", fontname="tiit", fontsize=10)
        page.insert_text((124, 45), "1", fontname="tiro", fontsize=10)
        page.insert_text((141.2, 47), "i", fontname="tiro", fontsize=7)
        for top in (38, 88):
            page.draw_polyline(
                [(133.1, top), (133.6, top), (129.6, top + 9), (129.1, top + 9)],
                closePath=True,
                color=None,
                fill=(0, 0, 0),
                width=0,
            )
        page.insert_text(
            (148, 45), "for this instrument.", fontname="helv", fontsize=10
        )
        seen = render_with_fixture_translation(
            doc,
            lambda s: s.replace("The observed value is", "观测值为").replace(
                "for this instrument.", "。"
            ),
        )
        assert len(seen) == 1 and re.findall(r"\{v\d+\}", seen[0][0]) == ["{v0}"]
        drawings = sorted(doc[0].get_drawings(), key=lambda x: x["rect"].y0)
        assert len(drawings) == 2 and drawings[1]["rect"].x0 == pytest.approx(
            129.1, abs=0.02
        )
        digit = next(
            c for q in doc[0].get_texttrace() for c in q["chars"] if c[0] == ord("1")
        )
        assert drawings[0]["rect"].x0 == pytest.approx(digit[2][0] + 5.1, abs=0.03)
        assert drawings[0]["rect"].x0 < 100
        assert b"PDF2ZH" not in doc[0].read_contents()


def test_index_below_a_fraction_with_a_denominator_overline():
    numerator = run("ab", 41.88, 102, "Text", 6)
    base = run("DF", 40, 93.7, "Math", 6)
    index = run("n", 47, 92, "Text", 4)
    group = numerator + base + index
    fraction = (31, (40, 99.85, 49.15, 100.15))
    accent = (32, (40, 98.8, 45.8, 99.1))
    # No proof of ownership on the first pass.
    assert not analyze_stacks({1: group}, fills=[fraction, accent]).movable
    layout = analyze_stacks({1: group}, fills=[fraction, accent], protected=True)
    (only,) = layout.movable
    assert id(index[0]) in only.members
    assert only.rule._pdf2zh_fraction_marker == 31
    lines = [[]]
    args = (
        [accent],
        [group],
        lines,
        [0],
        [SimpleNamespace(region_kind="plain text")],
        ["{v0} decreases."],
    )
    attach_overlines(*args)
    assert lines == [[]]
    only.rule._pdf2zh_stack_rule = True
    lines[0].append(only.rule)
    attach_overlines(*args)
    assert [r._pdf2zh_fraction_marker for r in lines[0]] == [31, 32]


def test_edge_completion_keeps_the_entire_word_but_not_its_neighbours():
    chars = run("ATOMIC", 20, 100, "Text", 8)
    others = run("Z", 12, 100, "Text", 8) + run("CHIP", 47, 100, "Text", 8)
    cell = chars[2:4]
    _complete_footnote_edges(cell, others + chars, set())
    assert cell == chars
    cell = chars[2:4]
    _complete_footnote_edges(cell, chars, {id(chars[1]), id(chars[4])})
    assert cell == chars[2:4]


def test_verified_spacing_mark_can_be_painted_before_or_after_its_base():
    text = run("Nara", 20, 100, "Times", 8)
    ring = run("˚", text[-1].x0 + 0.1, 100, "Times", 8)
    end = run("rd", text[-1].x1, 100, "Times", 8)
    assert _publisher_accent_word(ring + end, "Nara", ",", text)[0] == "Narård,"
    body = run("Muller", 20, 100, "Times", 8)
    accent = run("€", body[1].x0, 100, "Symbol", 8)[0]
    accent.cid = 33
    assert _publisher_accent_word([accent], "Name M", "uller", body) is None
    accent.font = SimpleNamespace(_pdf2zh_verified_codes={33: "¨"})
    # The cross-font path requires a real prefix on the same baseline.
    assert _publisher_accent_word([accent], "M", "uller", body) is None
    body = run("Mueller", 20, 100, "Times", 8)
    accent.x0 = body[2].x0
    assert _publisher_accent_word([accent], "Mu", "eller", body)[0] == "Muëller"
    accent.y0 -= 6
    assert _publisher_accent_word([accent], "Mu", "eller", body) is None


def test_quantity_unit_power_and_ordinary_reference_are_distinct():
    text = "范围为 200–1200 GHz{v0}，另有 0.3 eÅ 和 8 h{v1}，结果为 99.93 {v2}。"
    values = {"{v0}": "−1μm−3", "{v1}": "17", "{v2}": "±0.24%"}
    assert [text[a:b] for a, b in measurement_spans(text, values)] == [
        "200–1200 GHz{v0}",
        "0.3 eÅ",
        "8 h",
        "99.93 {v2}",
    ]


def test_equivalent_angstrom_encodings_with_and_without_a_formula_token():
    atoms = {"{v7}": "p=0.4"}
    facts = ContentContract.capture("Take 0.3 eÅ and {v7} eÅ.", atoms)
    assert facts.violation("取 0.3 eÅ 和 {v7} eÅ。", atoms) is None
    assert facts.violation("取 0.3 Å 和 {v7} eÅ。", atoms) == "measurement_mismatch"
    assert facts.violation("取 0.3 eÅ 和 {v7} eV。", atoms) == "measurement_mismatch"


def test_reserved_gap_needs_two_inset_lines_and_a_return_to_the_margin():
    p = SimpleNamespace(
        region_kind="plain text", size=10, brk=True, x0=20, x=60, x1=200, y0=60, y1=120
    )

    def rows(xs):
        return [
            c
            for i, x in enumerate(xs)
            for c in run("a" * int((200 - x) / 4.5), x, 110 - i * 12, "Text", 10)
        ]

    n, box = leading_exclusion(p, rows([60, 60, 20, 20]))
    assert n == 2 and box.right < 60 and box.left == 20
    assert leading_exclusion(p, rows([60, 20, 20, 20])) is None
    assert leading_exclusion(p, rows([60, 59, 20, 59])) is None
    assert leading_exclusion(p, rows([60, 60, 60, 60])) is None


def test_only_verified_changes_reach_readonly_math_context(monkeypatch):
    font = SimpleNamespace(
        xref_get_key=lambda *a: ("xref", "9 0 R"), extract_font=lambda x: [b"font"]
    )
    monkeypatch.setattr(verified_ttf, "_encoding", lambda *args: 2)
    monkeypatch.setattr(verified_ttf, "_cid_map", lambda *args: [0, 1, 2])
    monkeypatch.setattr(verified_ttf, "_stream", lambda *args: b"stream")
    monkeypatch.setattr(verified_ttf, "_existing", lambda *args: {1: "m", 2: "K"})
    monkeypatch.setattr(verified_ttf, "_lookup", lambda *args: {1: "μ"})
    face = "SUBSET+EuclidSymbol-Italic"
    assert verified_ttf.verified_ttf_map(font, 1, face, changes_only=True) == {1: "μ"}
    result = verified_ttf.verified_ttf_map(font, 1, face)
    assert b"<0001> <03BC>" in result and b"<0002> <004B>" in result


@pytest.mark.parametrize(
    "value,note", [("12|r|w", True), ("13|r|w", False), ("12GHz", False)]
)
def test_endnote_number_attached_to_formula_stays_opaque(value, note):
    text = (
        "11M. Kim, Phys. Rev. A 37, 10 (2002). "
        "{v0} can be smaller under the stated boundary conditions. "
        "13A. Hall, Phys. Rev. B 12, 3301 (2003)."
    )
    plan = DocumentTranslationPolicy().plan_segment(
        SourceSegment(index=0, text=text, page_width=612.0), formula_texts=[value]
    )
    bound = any(
        p.text.strip() == "{v0}" and p.role == "preserve" and p.break_before
        for p in plan.parts
    )
    assert bound == note
    if note:
        assert [p.role for p in plan.parts] == [
            "reference",
            "preserve",
            "translate",
            "reference",
        ]
        assert "".join(p.text for p in plan.parts) == text


def test_abbreviated_venue_after_title_requires_complete_locator():
    metadata = CodexTranslator._reference_complete_metadata_tail_is_safe
    assert metadata("Planet. Res. 56, 30–42 (1993).")
    assert not metadata("Planet. Res. 56, 42–30 (1993).")
    assert not metadata("Planet. Res. 56, 30–42")
    assert not metadata("a residual title. Planet. Res. 56, 30–42 (1993).")


def test_two_line_cutout_in_a_real_paragraph_remains_free_after_reflow():
    with fitz.open() as doc:
        page = doc.new_page(width=285, height=160)
        page.draw_rect((20, 29, 58, 55), color=None, fill=(0.1, 0.2, 0.4), width=0)
        for i, line in enumerate(
            [
                "The first line is adjacent to a small illustration.",
                "The next line is also next to this illustration.",
                "After this the full width of the column is available.",
                "The last lines use the full width of this paragraph.",
                "The final sentence completes this paragraph.",
            ]
        ):
            page.insert_text(
                (65 if i < 2 else 20, 40 + 14 * i), line, fontname="tiro", fontsize=10
            )
        seen = render_with_fixture_translation(
            doc, lambda s: "译文需要避开左侧预留的空间并在下方恢复原有栏宽。" * 3
        )
        assert len(seen) == 1
        chars = [
            c
            for span in doc[0].get_texttrace()
            for c in span["chars"]
            if 0x3400 <= c[0] <= 0x9FFF
        ]
        rows = sorted({c[2][1] for c in chars})
        assert len(rows) >= 3
        lefts = [min(c[2][0] for c in chars if c[2][1] == y) for y in rows]
        assert lefts[:3] == pytest.approx([65, 65, 20], abs=0.2)
