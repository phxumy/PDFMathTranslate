"""Verify physical ownership of strokes, layers, text runs and later overlays."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pdfminer.layout import LTChar, LTFigure, LTImage, LTLine
from pdfminer.pdftypes import PDFStream
from test_cm_prose_and_region_recovery import run

from pdf2zh.converter import _release_formula_prose_suffixes
from pdf2zh.formula_geometry import (
    layered_runs,
    named_radicals,
    polygon_radicals,
    vector_radicals,
)
from pdf2zh.identity_layout import covered_date_placeholders
from pdf2zh.page_space import Box, PageSpace
from pdf2zh.translator import ScientificTranslator


def test_independently_drawn_square_root_keeps_both_scripts():
    root = run("√", x=10, y=62, font="MTEX", size=10)[0]
    body = run("g", x=14.5, y=50, font="Text", size=10)
    upper = run("2", x=19, y=54, font="Text", size=7)
    lower = run("3", x=19, y=48, font="Text", size=7)
    rest = run("(t)", x=22, y=50, font="RMTMI", size=10)
    roof = LTLine(0.45, (14.5, 62), (35.5, 62))
    chars = [root, *body, *upper, *lower, *rest]
    result = vector_radicals({3: chars}, [roof], set())
    assert len(result) == 1
    assert result[0].members == frozenset(map(id, chars))
    assert result[0].rules == (roof,)
    assert not vector_radicals({3: chars}, [roof], {id(lower[0])})
    assert not vector_radicals({3: chars}, [roof, roof], set())
    assert not vector_radicals(
        {3: chars}, [LTLine(0.45, (14.5, 68), (35.5, 68))], set()
    )


def test_vector_roof_binds_a_whole_operator_without_following_prose():
    root = run("√", 10, 60, "Math", 10)
    op = run("iSWAP", 14.5, 51, "Body", 10)
    rest = run("gate", 40, 51, "Body", 10)
    roof = LTLine(0.4, (14.5, 60), (37, 60))
    group = {2: root + op + rest}
    result = vector_radicals(group, [roof], set())
    assert len(result) == 1
    assert result[0].members == frozenset(map(id, root + op))
    assert result[0].rules == (roof,)
    assert not vector_radicals(group, [LTLine(0.4, (14.5, 60), (32.5, 60))], set())
    assert not vector_radicals(group, [roof], {id(op[2])})
    assert not vector_radicals({2: op + rest}, [roof], set())


def test_complete_polygon_radical_uses_all_four_source_paths_once():
    tip = ((10, 3.0), (10, 3.5), (11.5, 4), (11.5, 3.5))
    stem = ((11.5, 4), (13, 0), (13.3, 0), (11.8, 4))
    rise = ((15.5, 10), (13, 0), (13.3, 0), (15.8, 10))
    fills = [(11, (15.5, 9.5, 20.5, 10))]
    strokes = list(enumerate((tip, stem, rise), 1))
    base = run("v", x=15.8, y=1, font="Italic", size=10)
    results = polygon_radicals({7: base}, fills, strokes, set())
    assert len(results) == 1
    assert {line._pdf2zh_fraction_marker for line in results[0].rules} == {1, 2, 3, 11}
    assert all(len(rule._pdf2zh_polygon) == 4 for rule in results[0].rules)
    for i in range(3):
        assert not polygon_radicals(
            {7: base}, fills, strokes[:i] + strokes[i + 1 :], set()
        )
    assert not polygon_radicals({7: base}, fills, strokes, {id(base[0])})
    assert not polygon_radicals({7: base}, fills * 2, strokes, set())


def test_polygon_roof_and_full_operator_share_one_carrier():
    tip = ((10, 3.0), (10.4, 2.6), (11.2, 3.4), (10.8, 3.8))
    leg = ((10.8, 3.8), (13, 0), (13.4, 0), (11.2, 3.8))
    rise = ((15, 10), (13, 0), (13.4, 0), (15.4, 10))
    fills = [(18, (15, 9.6, 35, 10))]
    strokes = list(enumerate((tip, leg, rise), 1))
    operator = run("ABCD", 16.2, 1, "Body", 10)
    rest = run("gate", 38, 1, "Body", 10)
    (result,) = polygon_radicals({2: operator + rest}, fills, strokes, set())
    assert result.glyphs == tuple(operator) and len(result.rules) == 4
    # The typesetter can leave a bearing after a complete name.
    wider = [(18, (15, 9.6, 37, 10))]
    assert len(polygon_radicals({2: operator + rest}, wider, strokes, set())) == 1
    assert not polygon_radicals(
        {2: operator + rest}, [(18, (15, 9.6, 40, 10))], strokes, set()
    )
    assert not polygon_radicals({2: operator + rest}, fills, strokes[:2], set())
    assert not polygon_radicals({2: operator + rest}, fills, strokes, {id(operator[1])})
    assert not polygon_radicals(
        {2: operator + run("E", 34.2, 1, "Body", 10)}, fills, strokes, set()
    )
    assert not polygon_radicals(
        {2: operator[:2], 3: operator[2:]}, fills, strokes, set()
    )


def test_raised_operator_roof_may_cross_detector_boundary():
    radical = run("√", 10, 60, "Math", 10)
    bars = run("‾‾‾‾", 14.5, 60, "Math", 10)
    op = run("ABCD", 14.5, 51, "Body", 10)
    matches = named_radicals({2: bars + radical, 4: op}, set())
    assert len(matches) == 1 and matches[0].region == 4
    assert matches[0].anchor is op[0]
    assert not named_radicals({2: bars[:-1] + radical, 4: op}, set())
    assert not named_radicals({2: bars + radical, 4: op}, {id(op[-1])})
    assert not named_radicals({2: bars + radical, 4: op[:2], 7: op[2:]}, set())


def test_body_font_can_supply_scripts_inside_offset_equation():
    prose = run("This paragraph has a single equation in it", 30, 90, "Body", 10)
    base = run("C", 10, 60, "Italic", 9.9)
    sub = run("OUT", 14.5, 58, "Body", 6.8)
    relation = run("=", 24, 60, "Symbol", 9.9)
    digits = run("50", 29, 60, "Body", 9.9)
    result = layered_runs({2: prose + relation + base + digits + sub}, set(), [])
    assert len(result) == 1
    assert "".join(c.get_text() for c in result[0].glyphs) == "COUT=50"
    assert not layered_runs({2: prose + base + sub + relation + digits}, set(), [])


def test_vertical_clearance_precedes_excessive_scaling():
    space = PageSpace(Box(0, 0, 160, 160))
    space.reserve(0, Box(10, 106, 120, 121))
    original = [(10, 100, Box(0, -1, 100, 10)), (10, 100, Box(0, -12, 95, -2))]
    scale, shift = space.place_within(1, original, 1, 10, 70)
    assert (scale, shift) == (1, 4)
    assert not space.clear(2, Box(10, 97, 20, 104))
    assert space.clear(2, Box(10, 78, 20, 83))


@pytest.mark.parametrize(
    "kind", ["opaque", "transparent", "uncovered", "dated", "earlier"]
)
def test_published_stamp_hides_only_its_production_placeholder(kind):
    figure = LTFigure("stamp", (10, 20, 145, 11), (1, 0, 0, 1, 0, 0))
    attrs = dict(Width=1000, Height=90, BitsPerComponent=1)
    if kind == "transparent":
        attrs["SMask"] = object()
    figure.add(LTImage("i", PDFStream(attrs, b""), figure.bbox))
    row = []
    text = "Published: 17 May 2024" if kind == "dated" else "Published: xx xx xxxx"
    for ch in run(text, 10, 50 if kind == "uncovered" else 24, "Body", 9):
        c = MagicMock(spec=LTChar)
        for name in ("x0", "x1", "matrix", "size", "get_text"):
            setattr(c, name, getattr(ch, name))
        row.append(c)
    items = [figure, *row] if kind == "earlier" else [*row, figure]
    expected = set(map(id, row)) if kind == "opaque" else set()
    assert covered_date_placeholders(items) == expected


def test_ligature_inside_a_percentage_is_not_a_unit():
    reading = run("±3%", 20, 40, "Times-Roman", 10)
    letter = run("f", 37, 40, "Times-Roman", 10)[0]
    letter.get_text = lambda: "fi"
    formula = [reading + [letter]]
    paragraphs = [SimpleNamespace(size=10, region_kind="plain text", break_offsets=[])]
    prose = [[]]
    texts = ["achieved 96 {v0}delity"]
    _release_formula_prose_suffixes(texts, formula, [0], paragraphs, prose)
    assert formula == [reading] and prose == [[letter]]
    assert texts == ["achieved 96 {v0} fidelity"]


@pytest.mark.parametrize(
    "symbol,index,tail",
    [("CMMI10", "j", "’th"), ("Times-Italic", "n", "th"), ("Times-Italic", "k", "th-")],
)
def test_only_grammatical_ordinal_suffix_is_released(symbol, index, tail):
    label = run(index, 20, 60, symbol, 10)
    suffix = run(tail, 24.5, 60, "Times-Roman", 10)
    words = "order contribution" if tail.endswith("-") else " spectator"
    texts, formulas, prose = ["the {v0}" + words], [label + suffix], [[]]
    paragraphs = [SimpleNamespace(region_kind="plain text", size=10, break_offsets=[])]
    _release_formula_prose_suffixes(texts, formulas, [0], paragraphs, prose)
    assert formulas == [label] and prose == [suffix]
    assert texts == ["the {v0}" + tail.lstrip("’") + words]


def test_heading_prose_and_citations_share_terminology():
    for fn in (
        ScientificTranslator._scientific_fidelity_hint,
        ScientificTranslator._reference_semantic_context,
    ):
        assert "和乐" in fn(["Nonadiabatic holonomic gates"])
        assert "不保真度" in fn(["Gate infidelities"])
        assert "和乐" not in fn(["Geometric control"])


def test_multicharacter_upper_index_keeps_its_lower_index():
    from pdf2zh.converter import _should_bridge_formula_inline_script

    base = run("α", 10, 50, "RMTMI", 10)
    upper = run("(k)", 15, 54, "Times", 7)
    lower = run("2", 14.5, 48, "Times", 7)[0]

    def matches(tag, digit):
        return _should_bridge_formula_inline_script(
            base + tag, tag[-1], digit, 10, 2, 3, "plain text", "plain text"
        )

    assert matches(upper, lower)
    assert not matches(upper, run("2", 27, 48, "Times", 7)[0])
    assert not matches(upper, run("2", 14.5, 54, "Times", 7)[0])
    assert not matches(run("and", 15, 54, "Times", 7), lower)


def test_index_name_next_to_relation_is_not_an_ordinary_word():
    from pdf2zh.formula_geometry import named_subscripts

    base = run("F", 10, 50, "Times-Italic", 10)
    sub = run("Clifford", 14.5, 48, "Times", 7)
    end = run("=", sub[-1].x1 + 2, 50, "Symbol", 10)
    (result,) = named_subscripts({2: base + sub + end}, set())
    assert result.glyphs == tuple(base + sub)
    assert not named_subscripts({2: base + sub}, set())
    assert not named_subscripts({2: base + sub + end}, {id(sub[1])})


def test_three_raised_dots_move_with_variable_not_with_surrounding_prose():
    from pdf2zh.formula_geometry import separate_math_faces

    prose = run("A long set of ordinary source words", 15, 90, "Roman", 10)
    dots = run("...", 180, 98, "Roman", 10)
    for j, c in enumerate(dots):
        c.x0 = 180 + j * 1.6
        c.x1 = c.x0 + 1.6
    variable = run("Ω", 180, 90, "CMR10", 10)
    index = run("1", 185, 88, "CMR7", 7)
    sign = run("=", 192, 90, "CMR10", 10)
    end = run("0", 210, 90, "CMR10", 10)
    eqn = variable + index + sign + end
    assert separate_math_faces({2: prose + dots + eqn}) == set(map(id, dots + eqn))
    ordinary = run("...", 157, 90, "Roman", 10)
    assert separate_math_faces({2: prose + ordinary + eqn}) == set(map(id, eqn))
    assert not separate_math_faces({2: eqn})


def test_cross_column_bibliography_title_requires_both_neighbours():
    from pdf2zh.converter import _collect_reference_title_italic_runs

    title = "Measuring and suppressing an unwanted response"
    runs = [run("et al.", font="Times-Italic"), run(title, font="Times-Italic")]
    for seq in runs:
        for c in seq:
            c._pdf2zh_layout_class = 4
    rows = [SimpleNamespace(region_kind="plain text", size=8) for _ in range(3)]
    segments = [
        "[3] A. Dunn, V. Smith, J. Black,",
        "{v0}, {v1}",
        ", Phys. Rev. A 52, 1234 (2012).",
    ]
    assert _collect_reference_title_italic_runs(runs, [1, 1], rows, segments) == {
        1: title
    }
    for position in (0, 2):
        changed = segments.copy()
        changed[position] = "An ordinary sentence."
        assert not _collect_reference_title_italic_runs(runs, [1, 1], rows, changed)
