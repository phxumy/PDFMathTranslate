"""Flow, geometry and marker checks for mixed inline equations."""

from types import SimpleNamespace
import pytest
from pdfminer.layout import LTLine
from test_cm_prose_and_region_recovery import run

from pdf2zh.layered_equations import (
    assemble_indexed_expressions,
    assemble_split_roots,
    attach_bitmap_overlines,
    attach_variable_accents,
    attach_vector_state_bars,
    assemble_layered_definitions,
    assemble_inline_integrals,
    attach_leading_math_accents,
)
from pdf2zh.translation_quality import normalize_scientific_reflow
from pdf2zh.translation_policy import is_publication_catalogue
from pdf2zh.translator import CodexTranslator as T
from pdf2zh.converter import _right_modifier_advance
from pdf2zh.display_math import _annotation_groups


def glyph(t, x, y=80, em=10, font="Times-Roman"):
    c = run("A", x=x, y=y, size=em, font=font)[0]
    c.get_text = lambda: t
    return c


def controls():
    return [SimpleNamespace(region_kind="plain text", size=10, break_offsets=[])]


@pytest.mark.parametrize("offset", [0, 10])
def test_filled_vector_ket_requires_its_original_bar_and_closing_angle(offset):
    digit = glyph("0", 32)
    closer = glyph("⟩", 38 + offset)
    sub = glyph("L", 36, 78, 6)
    groups = [[closer, sub]]
    texts = ["in 0 {v0} before the gate"]
    lines = [[]]
    attach_vector_state_bars(
        [(9, (30, 78, 30.8, 88))],
        texts,
        controls(),
        groups,
        [0],
        lines,
        [digit, closer, sub],
    )
    if not offset:
        assert groups[0][0] is digit
        assert lines[0][0]._pdf2zh_fraction_marker == 9
        assert texts == ["in {v0} before the gate"]
    else:
        assert texts[0].startswith("in 0 ") and not lines[0]


def test_two_kets_share_one_anchor_if_first_index_was_emitted_in_the_second_run():
    a, b = glyph("0", 32), glyph("0", 55)
    x, y = glyph("⟩", 38), glyph("⟩", 61)
    extra = glyph("L", 36, 78, 6)
    groups = [[x, glyph("=", 44)], [y, extra]]
    lines = [[], []]
    texts = ["state 0{v0} 0{v1}"]
    attach_vector_state_bars(
        [(2, (30, 78, 30.8, 88)), (3, (53, 78, 53.8, 88))],
        texts,
        controls(),
        groups,
        [0, 0],
        lines,
        [a, b, x, y, extra],
    )
    assert texts == ["state {v0}"]
    assert [line._pdf2zh_fraction_marker for line in lines[0]] == [2, 3]
    assert "".join(c.get_text() for c in groups[0]) == "0L⟩=0⟩"


def test_matching_overline_moves_once_and_an_unrelated_rule_does_not():
    source = run("F", 50, 80, "MTMI", 10)
    lines = [[]]
    good = LTLine(0.36, (50, 88), (54.5, 88))
    good._pdf2zh_bitmap_rule = True
    bad = LTLine(0.36, (50, 60), (54.5, 60))
    bad._pdf2zh_bitmap_rule = True
    ordinary = LTLine(0.36, (50, 88), (54.5, 88))
    stationary = [good, ordinary, bad]
    for _ in range(2):
        attach_bitmap_overlines(stationary, [source], lines, [0], ["mean {v0}"])
    assert lines == [[good]] and stationary == [ordinary, bad]


def test_one_overline_can_cover_only_one_physical_variable():
    var = glyph("N", 50, font="Sample.I")
    lines = []
    offsets = []
    owners = []
    formulas = []
    text = ["where N is the average"]
    attach_variable_accents(
        [(4, (50, 88, 54.6, 88.3))],
        text,
        controls(),
        formulas,
        owners,
        offsets,
        lines,
        [[var]],
        [var],
    )
    assert text == ["where {v0} is the average"] and formulas == [[var]]
    assert lines[0][0]._pdf2zh_fraction_marker == 4
    ambiguous = ["N and N are different"]
    attach_variable_accents(
        [(4, (50, 88, 54.6, 88.3))],
        ambiguous,
        controls(),
        [],
        [],
        [],
        [],
        [[var]],
        [var],
    )
    assert ambiguous == ["N and N are different"]


def test_radical_requires_a_matching_raised_origin_and_the_same_literal_magnitude():
    for delta, num in [(0, "2"), (15, "2"), (0, "5")]:
        top = [glyph("ffi", x, 88, 10, "AdvP4C4E46") for x in [45, 49, 53, 57]]
        letter = glyph("N", 50, 80)
        root = glyph("p", 40.5 + delta, 88, 10, "AdvP4C4E74")
        source = ["scale {v0}" + num + "{v1}"]
        groups = [[glyph("=", 31), *top], [letter, root]]
        two = glyph("2", 45, 80)
        assemble_split_roots(
            source, controls(), groups, [0, 0], [[], []], [*groups[0], *groups[1], two]
        )
        if not delta and num == "2":
            assert source == ["scale {v0}"] and two in groups[0] and root in groups[0]
        else:
            assert "{v1}" in source[0] and root not in groups[0]


def test_group_operators_and_subscripts_only_if_punctuation_is_physically_present():
    for missing in [False, True]:
        first = [glyph("p", 50), glyph("p", 60)]
        power = [
            glyph(")", 70),
            glyph("t", 64, 77, 7),
            glyph("h", 67, 77, 7),
            glyph("2", 74, 84, 7),
        ]
        extra = [glyph("(", 45), glyph("/", 56)]
        text = ["as {v0}( / {v1} across layers"]
        groups = [first, power]
        assemble_indexed_expressions(
            text,
            controls(),
            groups,
            [0, 0],
            [[], []],
            first + power + extra[int(missing) :],
        )
        assert (text[0] == "as {v0} across layers") == (not missing)
        if not missing:
            assert "".join(c.get_text() for c in groups[0]) == "(p/pth)2"


def test_opaque_acronym_and_exponent_must_stay_in_the_assignment():
    name = run("ERR", x=20, y=80, size=10)
    base = [glyph("p", 73)]
    signs = run("=0.5(1−(1−2", x=35, y=80, size=10)
    base[0].x0 = 89
    base[0].x1 = 93
    tails = [
        glyph("L", 93, 77, 7),
        glyph("r", 110, 84, 7),
        glyph("1", 104, 84, 7),
        glyph("/", 107, 84, 7),
    ]
    closes = [glyph(")", 98), glyph(")", 114)]
    groups = [base, signs, tails]
    texts = ["given by {v0} ERR {v1} ) ) {v2} in the limit"]
    assemble_layered_definitions(
        texts,
        controls(),
        groups,
        [0, 0, 0],
        [[], [], []],
        name + base + signs + closes + tails,
    )
    assert texts == ["given by {v0} in the limit"]
    assert "".join(c.get_text() for c in groups[0]) == "ERR=0.5(1−(1−2pL)1/r)"


def test_citation_locator_and_journal_issue_must_be_complete():
    record = "Science 355 (6328), .  DOI: 10.1126/science.aah6640"
    assert is_publication_catalogue(record)
    assert not is_publication_catalogue(record + " More details follow.")
    assert not is_publication_catalogue(record.split("DOI:")[0])


def test_ordered_junction_materials_can_retain_legacy_subscript_markup():
    a = "Sub-gap leakage in Nb/AlO/sub x//Nb and Al/AlO/ sub x//Al Josephson junctions"
    b = "Nb/AlO/sub x//Nb 和 Al/AlO/ sub x//Al 约瑟夫森结中的亚能隙漏电"
    assert not T._reference_title_has_unsafe_residue(a, b)
    assert T._reference_title_has_unsafe_residue(a, b.replace("Nb", "Ti"))
    result = normalize_scientific_reflow(a, b, {})
    assert "Nb/AlOₓ/Nb" in result and "Al/AlOₓ/Al" in result


def test_hyphenated_physical_model_requires_an_identical_name_and_translated_noun():
    source = "Suppressing dissipation in a Floquet–Hubbard system"
    assert not T._reference_title_has_unsafe_residue(
        source, "抑制 Floquet–Hubbard 系统中的耗散"
    )
    assert T._reference_title_has_unsafe_residue(
        source, "抑制 Floquet–Hubbard system 中的耗散"
    )


def test_localize_stranded_count_without_moving_an_unrelated_reference():
    text = "In this case, {v1} phys-ical errors on consecutive rounds are needed to generate a logical error."
    target = "在这种情况下，需要连续轮次中出现物理错误，才能产生逻辑错误。{v1}"
    assert "出现{v1}个物理错误" in normalize_scientific_reflow(
        text, target, {"{v1}": "d−12"}
    )
    assert normalize_scientific_reflow(text, target, {"{v1}": "12"}) == target


@pytest.mark.parametrize("delta,expected", [(-1, 0), (0, 0), (1, 1), (8, 4.5)])
def test_discount_only_accent_overhang(delta, expected):
    base = glyph("Q", 25)
    hat = glyph("ˆ", 25 + delta, 83)
    hat.width = hat.x1 - hat.x0
    assert _right_modifier_advance([base, hat]) == expected
    assert _right_modifier_advance([hat]) == hat.width
    assert _right_modifier_advance([hat, base]) == 0


@pytest.mark.parametrize("offset", [-3, 4, 0])
def test_superscript_and_subscript_names_stay_in_formula(offset):
    base = glyph("T", 10)
    label = run("Purcell", x=14.6, y=80 + offset, size=7, font="Times-Roman")
    assert _annotation_groups([base] + label, []) == ([] if offset else [label])


def test_distance_reordering_needs_the_same_variable_and_increase():
    source = "Theoretically, logi-cal errors can be exponentially suppressed as {v0} by increas-ing code distance {v1}."
    target = "理论上，通过增加编码距离{v1}，逻辑错误可按{v0}指数级地受到抑制。"
    ctx = [
        {"placeholder": "{v0}", "unicode_formula": "(p/pth)^((d+1)/2)"},
        {"placeholder": "{v1}", "unicode_formula": "d"},
    ]
    accepts = T._formula_order_preserves_labelled_relations
    assert accepts(source, target, ctx)
    assert not accepts(source, target.replace("增加", "减小"), ctx)
    assert not accepts(source, target.replace("编码距离", "样本数"), ctx)
    assert not accepts(source, target.replace("{v1}", "{v2}"), ctx)
    ctx[1]["unicode_formula"] = "d+1"
    assert not accepts(source, target, ctx)


@pytest.mark.parametrize(
    "fault", [None, "no lower", "ambiguous", "other column", "equation", "misaligned"]
)
def test_integral_limits_cannot_wrap_away_from_the_differential(fault):
    rows = ["where {v0}", "{v1}", "{v2}", "0 {v3}, and the noise is {v4}."]
    boxes = [
        SimpleNamespace(
            region_kind="plain text",
            x0=15,
            x1=95,
            y0=80,
            size=10,
            brk=False,
            break_offsets=[],
        )
        for _ in rows
    ]
    boxes[-1].y0 = 55
    boxes[-1].brk = True
    boxes[-1].break_offsets = [7]
    zero = glyph("0", 48, 77, 8)
    glyphs = [] if fault == "no lower" else [zero]
    if fault == "ambiguous":
        glyphs.append(glyph("0", 48, 77, 8))
    if fault == "other column":
        boxes[-1].x0 = 140
    if fault == "equation":
        boxes[2].region_kind = "title"
    groups = [
        run("N(t)=", x=17.5, y=80, size=10),
        [glyph("∫", 43, 87)],
        [glyph("t", 49, 85, 8)],
        run("n(t)dτ", x=54, y=70 if fault == "misaligned" else 80, size=10),
        [glyph("G", 80)],
    ]
    indices = [0, 1, 2, 3, 3]
    initial = rows.copy()
    assemble_inline_integrals(
        rows, boxes, groups, indices, [[] for _ in groups], glyphs
    )
    if fault:
        assert rows == initial
    else:
        assert rows == ["where {v0}, and the noise is {v4}.", "", "", ""]
        assert "".join(g.get_text() for g in groups[0]) == "N(t)=∫t0n(t)dτ"
        assert indices[-1] == 0 and boxes[0].brk
        assert boxes[0].break_offsets == [11]


@pytest.mark.parametrize("offset", [0, 6])
def test_accent_printed_first_preserves_its_horizontal_offset(offset):
    hat = glyph("˜", 32 + offset, 82, 6)
    variable = glyph("L", 30, 80, 10, "Times-Italic")
    groups = [[hat], [variable, glyph("1", 35, 78, 6)]]
    text = ["the estimate is {v0}{v1}."]
    attach_leading_math_accents(text, controls(), groups, [0, 0], [[], []])
    if offset:
        assert text == ["the estimate is {v0}{v1}."]
    else:
        assert text == ["the estimate is {v1}."]
        assert groups[1][:2] == [variable, hat]
        assert groups[1][1].x0 - groups[1][0].x0 == 2
