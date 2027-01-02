"""Regression coverage for multi-pass glyphs and filled operator paths."""

import pytest
from types import SimpleNamespace

from test_cm_prose_and_region_recovery import run

from pdf2zh.content_contract import ContentContract
from pdf2zh.layered_equations import attach_bitmap_overlines
from pdf2zh.formula_geometry import separate_panel_labels
from pdf2zh.identity_layout import is_running_banner
from pdfminer.layout import LTLine
from pdf2zh.formula_geometry import (
    piecewise_relations,
    layered_braced_relations,
    layered_kets,
    layered_equations,
    layered_runs,
    radical_outline,
)
from pdf2zh.page_render import _attached_script_spans
from pdf2zh.translation_quality import measurement_spans


@pytest.mark.parametrize(
    "amount", ["两倍", "二倍", "2 倍", "", "三倍", "十二倍", "1.2 倍"]
)
def test_threshold_multiplier_survives_translation(amount):
    contract = ContentContract.capture(
        "It must exceed twice the maximum frequency.", {}
    )
    actual = contract.violation(f"应高于最高频率的{amount}。", {})
    if amount in {"两倍", "二倍", "2 倍"}:
        assert actual is None
    else:
        assert actual == "number_mismatch"


def test_twofold_limit_cannot_hide_missing_measurement():
    contract = ContentContract.capture(
        "At 2 GHz it must exceed twice the maximum frequency.", {}
    )
    assert contract.violation("应高于最高频率的两倍。", {}) == "number_mismatch"
    assert (
        ContentContract.capture("Measure twice.", {}).violation("测量两次。", {})
        is None
    )


def test_conference_paper_number_precedes_an_article_not_amperes():
    src = (
        "25T. Patel, N. Zhang, “11.2 A 420mW converter,” in Circuit Conference (2018)."
    )
    contract = ContentContract.capture(src, {})
    good = src.replace("A 420mW converter", "一种 420mW 转换器")
    assert contract.violation(good, {}) is None
    assert contract.violation(good.replace("11.2", "11.3"), {}) == "number_mismatch"
    assert (
        contract.violation(good.replace("420mW", "420W"), {}) == "measurement_mismatch"
    )
    measurement = ContentContract.capture("The current was 11.2 A at 420mW.", {})
    assert (
        measurement.violation("电流为 11.2，功率为 420mW。", {})
        == "measurement_mismatch"
    )


@pytest.mark.parametrize("unit,word", [("nanoseconds", "纳秒"), ("kHz", "kHz")])
def test_approximate_decimal_count_does_not_change_unit_or_magnitude(unit, word):
    contract = ContentContract.capture(f"around 100s of {unit}", {})
    assert contract.violation("约数百" + word, {}) is None
    assert contract.violation("约数十" + word, {}) == "number_mismatch"
    assert contract.violation("约数百秒", {}) == "number_mismatch"
    assert (
        ContentContract.capture("100 s", {}).violation("数百秒", {})
        == "number_mismatch"
    )


def paragraph():
    return run("Here we derive the expression for the operator", 5, 130, "Body", 10)


@pytest.mark.parametrize(
    "change",
    [
        "plain",
        "opaque",
        "body",
        "shift",
        "wide",
        "thick",
        "fraction",
        "rotated",
        "double",
    ],
)
def test_vector_bar_belongs_to_an_isolated_math_base(change):
    base = run("φ", 31, 80, "MTMI", 10)[0]
    if change == "opaque":
        base.get_text = lambda: "(cid:37)"
    if change == "body":
        base.fontname = "Roman"
    if change == "rotated":
        base.matrix = (0, 1, -1, 0, 31, 80)
    group = [base] + run("k", 36, 78, "MTMI", 7)
    if change == "fraction":
        group.extend(run("3", 31, 91, "Roman", 7))
    if change == "double":
        group.extend(run("π", 31, 80, "MTMI", 10))
    rule = LTLine(
        1.2 if change == "thick" else 0.42,
        (32.1 if change == "shift" else 31.0, 88),
        (43.0 if change == "wide" else 35.9, 88),
    )
    stationary, lines = [rule], [[]]
    attach_bitmap_overlines(
        stationary, [group], lines, [0], ["mean {v0}"], vector_ids={id(rule)}
    )
    if change in {"plain", "opaque"}:
        assert not stationary and lines == [[rule]]
    else:
        assert stationary == [rule] and lines == [[]]


@pytest.mark.parametrize(
    "change",
    [
        "ok",
        "extension",
        "same_row",
        "no_condition",
        "offset",
        "nearby",
        "scan",
        "repeated",
    ],
)
def test_inline_cases_keep_labels_and_nested_rules_in_one_carrier(change):
    lead = run("Given", 15, 125, "Text", 10)
    lhs = run("Q=", 15, 100, "Math", 10)
    brace = run(")" if change == "extension" else "{", 26, 113, "MTEX", 10)
    upper = run("1", 31, 109, "Roman", 10)
    condition = run("if", 61, 109, "Roman", 10)
    test = run("x>2" if change != "no_condition" else "xyz", 74, 109, "Math", 10)
    lower = run("ab", 31, 100, "Math", 7) + run("t", 32, 91, "Math", 7)
    second = run(
        "else",
        68 if change == "offset" else 61,
        109 if change == "same_row" else 94,
        "Roman",
        10,
    )
    if change == "nearby":
        brace[0].fontname = "Body"
        brace[0].get_text = lambda: "("
    if change == "scan":
        lower[0]._pdf2zh_scan_fragment = True
    end = run("and", 91, 100, "Text", 10)
    expr = lhs + brace + upper + condition + test + lower + second
    group = {2: lead + expr + end}
    if change == "repeated":
        group[3] = expr
    rule = LTLine(0.38, (31, 97), (38, 97))
    other = LTLine(0.42, (30, 128), (55, 128))
    result = piecewise_relations(group, [rule, other], [(17, (32, 95, 35, 95.3))])
    if change in {"ok", "extension"}:
        (case,) = result
        assert case.anchor is lhs[0]
        assert case.members == frozenset(map(id, expr))
        assert len(case.rules) == 2 and case.rules[0] is rule
        assert case.rules[1]._pdf2zh_fraction_marker == 17
    else:
        assert not result


@pytest.mark.parametrize(
    "sentence", ["To measure the response we evaluate", "with the phase"]
)
def test_folded_display_caption_retains_connectors(sentence):
    from pdf2zh.display_math import _annotation_groups

    chars = run(sentence, 10, 130, "Text", 10)
    assert _annotation_groups(chars, []) == [chars]
    index = sentence.replace(" ", "").index("the")
    chars[index].fontname = "CMMI"
    assert chars[index] not in [c for row in _annotation_groups(chars, []) for c in row]


def test_relation_separates_labels_on_same_row():
    from pdf2zh.display_math import _annotation_groups

    left = run("length", 11, 100, "Text", 10)
    relation = run("=", 39, 100, "Symbol", 10)
    right = run("height", 44, 100, "Text", 10)
    assert _annotation_groups(left + relation + right, []) == [left, right]


@pytest.mark.parametrize("change", ["ok", "height", "offset", "prose", "lone"])
def test_nested_indices_with_high_tilde_and_late_operators(change):
    # The content stream paints six base letters, then the relation
    # operators, the letter indices and finally the numeric indices.
    marks = run(
        "∼",
        22 if change == "offset" else 20.2,
        110 if change == "height" else 106.8,
        "Symbol",
        10,
    )
    bases, operators, indices, digits = [], [], [], []
    for j in range(6):
        x = 20 + 17 * j
        bases += run("k", x, 100, "Text-Italic", 10)
        indices += run("q", x + 4.5, 97.7, "Text-Italic", 7)
        digits += run(str(j), x + 7.6, 96, "Text", 5)
        if j < 5:
            op = "=" if j == 0 and change != "lone" else "+"
            operators += run(op, x + 11, 100, "Text", 10)
    if change == "prose":
        bases += run("figure", 116, 100, "Text", 10)
    parts = marks + bases + operators + indices + digits
    group = {5: run(" ", 7, 100) + parts}
    group[5].insert(0, run(".", 7, 100)[0])
    group[5][0].get_text = lambda: " "
    result = layered_equations(group, set(), [], [])
    if change == "ok":
        assert len(result) == 1
        assert result[0].members == frozenset(map(id, parts))
    else:
        assert not result


def test_reversed_running_heading_requires_a_high_white_two_ended_banner():
    banner = run("Science", 30, 750, "Sans", 13) + run("News", 510, 750, "Sans", 13)
    for c in banner:
        c.graphicstate = SimpleNamespace(ncolor=(1, 1, 1))
    assert is_running_banner(banner, 595, 792)
    assert not is_running_banner(banner[:7], 595, 792)
    assert not is_running_banner(banner, 595, 925)
    banner[-1].graphicstate.ncolor = (0, 0, 0)
    assert not is_running_banner(banner, 595, 792)


@pytest.mark.parametrize(
    "change", ["none", "missing", "not-caption", "no-rule", "level", "ambiguous"]
)
def test_nearby_radical_cannot_steal_panel_on_line_above(change):
    labels = run("(b)", 25, 110, "Roman", 10)
    root = run("√", 20, 107.8, "Math", 10)
    base = run("X", 24.5, 100, "Math", 10) + run("2", 29, 99, "Roman", 7)
    formula = root + labels[:2] + base
    chars = [labels[2:]]
    texts = ["Caption. ) We used {v0} pulses."]
    rule = LTLine(0.35, (24.5, 108), (34.2, 108))
    if change == "missing":
        chars = [[]]
    if change == "level":
        labels[1].y0 = 100
    if change == "ambiguous":
        texts[0] = "Other. ) First. ) We used {v0}."
    p = SimpleNamespace(
        region_kind="plain text" if change == "not-caption" else "figure_caption",
        break_offsets=[15],
    )
    runs = [formula]
    separate_panel_labels(
        texts, [p], runs, [0], [[] if change == "no-rule" else [rule]], chars
    )
    if change == "none":
        assert runs[0] == root + base and chars == [labels]
        assert texts == ["Caption. (b) We used {v0} pulses."] and p.break_offsets == [
            17
        ]
    else:
        assert runs[0] == formula and p.break_offsets == [15]


def test_stroked_mean_over_a_roman_base_with_a_text_subscript():
    glyphs = (
        run("A=", 12, 100, "Roman", 10)
        + run("P", 22, 100, "Roman", 10)
        + run("Source", 26.5, 98.5, "Roman", 7)
    )
    rule = LTLine(0.4, (21.9, 108.2), (46, 108.2))
    lines = [[]]
    keep = [rule]
    attach_bitmap_overlines(keep, [glyphs], lines, [0], ["test {v0}"])
    assert keep == [rule] and lines == [[]]
    attach_bitmap_overlines(
        keep, [glyphs], lines, [0], ["test {v0}"], vector_ids={id(rule)}
    )
    assert not keep and lines == [[rule]]
    above = run("V", 27, 113, "Roman", 7)
    keep = [rule]
    attach_bitmap_overlines(
        keep, [glyphs + above], [[]], [0], ["test {v0}"], vector_ids={id(rule)}
    )
    assert keep == [rule]


@pytest.mark.parametrize(
    "change", ["none", "width", "font", "ordinary", "gap", "fraction", "second"]
)
def test_bitmap_mean_moves_with_power_and_subscript(change):
    base = run("I", 20, 100, "Times-Italic", 10)
    top = run("2", 25, 104, "Roman", 7)
    low = run("n,d1", 24.5, 97, "Italic", 7)
    glyphs = base + top + low
    rule = LTLine(0.48, (19.4, 110), (37.7 if change != "width" else 43, 110))
    rule._pdf2zh_bitmap_rule = True
    if change == "font":
        base[0].fontname = "Body"
    elif change == "ordinary":
        rule._pdf2zh_bitmap_rule = False
    elif change == "gap":
        low[1].x0 += 3
    elif change == "fraction":
        glyphs += run("x", 26, 114, "Italic", 7)
    elif change == "second":
        glyphs += run("A", 29, 100, "Italic", 10)
    stationary = [rule]
    attached = [[]]
    attach_bitmap_overlines(stationary, [glyphs], attached, [0], ["noise {v0}"])
    assert (attached == [[rule]]) == (change == "none")
    assert (stationary == []) == (change == "none")


@pytest.mark.parametrize(
    "change",
    ["none", "gap", "excluded", "rotated", "same_order", "words", "unbalanced", "far"],
)
def test_late_opening_delimiter_spans_two_physical_rows(change):
    a = run("{∣↑⟩=∣A=5/2,", 150, 100, "Math", 10)
    b = run("m=3/2⟩,∣↓⟩=∣A=5/2,m=1/2⟩}", 20, 88, "Math", 10)
    if change == "gap":
        a[4].x0 += 10
    elif change == "far":
        for c in b:
            c.y0 -= 15
    elif change == "rotated":
        a[3].matrix = (0, 1, -1, 0, 12, 20)
    elif change == "words":
        b = run("word=7⟩}", 20, 88, "Body", 10)
    elif change == "unbalanced":
        b = run("m=3/2}", 20, 88, "Math", 10)
    painted = [a[1], a[5], a[6], a[0], *a[2:5], *a[7:]]
    if change == "same_order":
        painted = a
    skip = {id(a[4])} if change == "excluded" else set()
    result = layered_braced_relations({1: paragraph() + painted + b}, skip)
    if change == "none":
        assert [r.glyphs for r in result] == [tuple(a), tuple(b)]
        assert not result[0].members & result[1].members
    else:
        assert not result


def test_single_baseline_with_delimiters_painted_last():
    a = run("{x=3,y=7}", 20, 100, "Math", 10)
    stream = a[1:-1] + [a[0], a[-1]]
    (r,) = layered_braced_relations({1: stream}, set())
    assert r.glyphs == tuple(a)
    assert not layered_braced_relations({1: a}, set())


def test_sign_belongs_to_a_ket_only_inside_the_right_delimiter():
    left = run("∣D", 20, 100, "Math", 10)
    sign = run("−", 29, 98, "Math", 7)
    end = run("⟩", 32.15, 100, "Math", 10)
    stream = left[1:] + end + sign + left[:1]
    (r,) = layered_kets({1: stream}, set())
    assert r.glyphs == tuple(left + sign + end)
    assert not layered_kets({1: stream}, {id(sign[0])})
    sign[0].x0, sign[0].x1 = 38, 41.15
    assert all(id(sign[0]) not in x.members for x in layered_kets({1: stream}, set()))


def test_leading_relation_comes_after_vertical_bars_in_paint_order():
    row = run("={∣↑⟩,∣↓⟩}", 110, 103, "Math", 10)
    bars = [c for c in row if c.get_text() == "∣"]
    stream = bars + [c for c in row if c not in bars]
    (found,) = layered_braced_relations({1: stream}, set())
    assert found.glyphs == tuple(row)
    assert not layered_braced_relations({1: stream}, {id(bars[0])})


def test_solid_radical_and_division_move_only_with_their_operands():
    root = [
        (40, 104),
        (41, 105),
        (43, 102),
        (46, 110),
        (52, 110),
        (52, 109.5),
        (46.1, 109.5),
        (43, 100),
        (42.7, 100),
        (40.9, 104.6),
        (40.1, 103.7),
    ]
    slash = [(38.5, 109), (39, 109), (34.5, 100), (34, 100)]
    end = run("2", 47, 101, "Text", 10)
    start = run("X", 28.5, 101, "Math", 10)
    chars = {2: paragraph() + end + start}
    assert radical_outline(root) == (46, 52, 100, 110)
    assert radical_outline(tuple(reversed(root))) == (46, 52, 100, 110)
    assert radical_outline(root[2:] + root[:2]) == (46, 52, 100, 110)
    assert not radical_outline(root[:-1])
    assert not radical_outline(root[:4] + [(55, 112)] + root[5:])
    (term,) = layered_runs(chars, set(), [(1, slash)], [(2, root)])
    assert term.glyphs == tuple(start + end)
    assert {r._pdf2zh_fraction_marker for r in term.rules} == {1, 2}
    assert sorted(len(r._pdf2zh_polygon) for r in term.rules) == [4, 11]
    assert not layered_runs(chars, set(), [(1, slash)])
    assert not layered_runs(chars, set(), [], [(2, root)])
    assert not layered_runs(chars, {id(start[0])}, [(1, slash)], [(2, root)])
    assert not layered_runs(chars, set(), [(1, slash)], [(2, root), (3, root)])


def test_limits_above_and_below_larger_operator_keep_one_anchor():
    full = run("F(t)=", 100, 100, "BodyItalic", 10)
    integral = run("∫", 124, 98, "Symbol", 12)
    low = run("0", 129, 95, "Roman", 7)
    high = run("t", 130, 106, "Roman", 7)
    term = integral + full + run("g(x)dx", 134, 100, "Italic", 10) + low + high
    (result,) = layered_runs({2: paragraph() + term}, set(), [])
    assert result.members == frozenset(map(id, term))
    assert not layered_runs({2: paragraph() + term[:-1]}, set(), [])


def test_script_then_line_wrap_is_not_a_reverse_layer():
    eq = run("=", 205, 100, "Math", 10)
    var = run("P", 194, 100, "It", 10)
    sub = run("1", 199, 98, "Roman", 7)
    value = run("99.4%", 20, 88, "Roman", 10)
    (match,) = layered_runs({2: paragraph() + eq + var + sub + value}, set(), [])
    assert match.members == frozenset(map(id, eq + var + sub))


def test_distinct_brackets_in_a_symbol_font_preserve_function_glyph():
    x = run("f", 10, 100, "Symbol", 10)
    l = run("(", 14.5, 100, "Delimiter", 10)
    arg = run("t", 19, 100, "Variable", 10)
    r = run(")", 23.5, 100, "Delimiter", 10)
    term = x + l + arg + r
    (match,) = layered_runs({2: paragraph() + term}, set(), [])
    assert match.glyphs == tuple(term)
    assert not layered_runs(
        {2: paragraph() + run("f(t)", 10, 100, "It", 10)}, set(), []
    )
    assert not layered_runs({2: paragraph() + term[:-1]}, set(), [])


@pytest.mark.parametrize(
    "source,target,valid",
    [
        ("a spin-1/2 particle", "自旋为 1/2 的粒子", True),
        ("spin-3/2 systems", "自旋为 1/2 的系统", False),
        ("spin −1/2 projection", "自旋投影为 1/2", False),
        ("spin-1/2 particle", "自旋为 −1/2 的粒子", False),
        ("spin-1/2 particle", "自旋为 1/3 的粒子", False),
    ],
)
def test_spin_compound_preserves_sign_and_value(source, target, valid):
    assert (ContentContract.capture(source, {}).violation(target, {}) is None) == valid


def test_legacy_spaced_relations_preserve_number_and_external_unit():
    values = {"{v0}": "π\uf0a0=\uf0a020", "{v1}": "n=\uf04520"}
    label = "振幅为 A/2{v0} MHz，其他值 {v1} GHz"
    assert [label[a:b] for a, b in measurement_spans(label, values)] == ["A/2{v0} MHz"]
    source = "A/2{v0} MHz"
    contract = ContentContract.capture(source, values)
    assert contract.violation(source.replace("MHz", "GHz"), values)
    assert label.endswith("GHz") and values["{v0}"] == "π\uf0a0=\uf0a020"


def test_prefix_and_script_share_one_line_break_unit():
    text = "因此 RSD{v0}，预测{v1}。"
    terms = [
        SimpleNamespace(glyphs=run("A", 40, 98, "It", s), anchor=40, hidden=False)
        for s in (6, 10)
    ]
    assert list(_attached_script_spans(text, terms, 10)) == [(3, 10)]
    assert not list(_attached_script_spans("the{v0} or total{v1}", terms, 10))


def test_unit_after_protected_thin_space_keeps_its_power():
    text = "约为34{v4}GHz{v5}（见图）"
    values = {"{v4}": "\u2009", "{v5}": "−1"}
    assert [text[a:b] for a, b in measurement_spans(text, values)] == ["34{v4}GHz{v5}"]
    assert not measurement_spans(text, {**values, "{v4}": "[9]"})


def test_one_equation_with_body_font_and_a_multiterm_filled_radical():
    root = [
        (40, 104),
        (41, 105),
        (43, 102),
        (46, 110),
        (62, 110),
        (62, 109.5),
        (46.1, 109.5),
        (43, 100),
        (42.7, 100),
        (40.9, 104.6),
        (40.1, 103.7),
    ]
    a = run("A", 28, 101, "Italic", 10)
    relation = run("=", 34, 101, "Body", 10)
    operand = run("x+y", 47, 101, "Body", 10)
    sub = run("1", 32, 99, "Body", 6)
    space = run("X", 23, 101, "Body", 10)[0]
    space.get_text = lambda: " "
    chars = [space] + a + relation + operand + sub
    (result,) = layered_equations({2: chars}, set(), [], [(7, root)])
    assert result.rules[0]._pdf2zh_fraction_marker == 7
    assert result.members == frozenset(map(id, chars[1:]))
    assert not layered_equations({2: chars}, set(), [], [])
    assert not layered_equations({2: chars}, {id(a[0])}, [], [(7, root)])
