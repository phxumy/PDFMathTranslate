"""Keep protected physical labels attached to the right unit and phrase."""

from dataclasses import replace

import pytest
from test_cm_prose_and_region_recovery import run
from pdf2zh.converter import (
    Paragraph,
    _release_inline_prose_closers,
    _join_split_affiliation_rows,
    _recover_numbered_institutions,
)
from pdf2zh.layered_equations import interleaved_math_ids, interleaved_reading_order
from pdf2zh.translation_policy import ROLE_AFFILIATION, SegmentPart
from pdf2zh.translation_quality import normalize_scientific_reflow

from pdf2zh.translation_policy import (
    DocumentTranslationPolicy,
    SourceSegment,
    ROLE_PRESERVE,
)
from pdf2zh.translation_quality import (
    normalize_scientific_cross_reference_placement as place,
)
from pdf2zh.translation_quality import normalize_panel_closers
from pdf2zh.translation_quality import normalize_formula_closers
from pdf2zh.translator import CodexTranslator as T


def test_protected_stop_after_aside_includes_its_reference():
    source = "The condition holds (i.e., {v3} As detailed below, it suffices."
    target = "满足条件（即，{v3}）。下面给出细节。"
    assert (
        normalize_formula_closers(source, target, {"{v3}": "ΘHΘ−1=H).3"})
        == "满足条件（即，{v3}下面给出细节。"
    )
    assert normalize_formula_closers(source, target, {"{v3}": "ΘHΘ−1=H"}) == target


@pytest.mark.parametrize(
    "body,token,after,face",
    [
        ("the fit (including data in Fig. S4 [26]", ")", " to Eq. (1)", "AdvP6F00"),
        ("the infidelity (1 ", "−F′)", " for the pulse", "Times-Roman"),
    ],
)
def test_a_citation_or_complement_does_not_own_the_prose_parenthesis(
    body, token, after, face
):
    par = Paragraph(30, 40, 40, 310, 30, 40, 10, False, region_kind="plain text")
    items = [body + "{v0}" + after]
    groups = [run(token, font=face)]
    _release_inline_prose_closers(items, groups, [0], [par], [[]])
    assert items == [body + ("{v0}" if len(token) > 1 else "") + ")" + after]


@pytest.mark.parametrize("latin", ["e.g.,", "i.e.,", "E.g.", "I.e."])
def test_abbreviation_inside_a_protected_parenthesis_stays_in_the_prose(latin):
    assert T._formula_atom_spans("{v1}" + latin + " the signal")[0][:2] == (0, 4)
    assert T._formula_atom_spans("{v1}e")[0][:2] == (0, 5)


def test_panel_comparison_is_not_a_range():
    source = "Comparing Figs. 3(a) and 3(b) to Figs. 3(c) and 3(d), we find agreement."
    target = "比较图3(a)和图3(b)与图3(c)和图3(d)，我们发现二者吻合。"
    assert place(source, target) == target
    assert place(source, target.replace("图3(b)", "图3(d)")) is None
    assert place(source, target.replace("图3(c)和", "")) is None
    assert place("See Fig. 2 to Fig. 6.", "见图2与图6。") is None


def test_drive_keeps_its_ordered_names_and_both_modes():
    a = "Bounds on the heating rate in Thue–Morse quasiperiodically and randomly driven systems"
    b = "Thue–Morse 准周期及随机驱动系统中的加热速率界限"
    assert not T._reference_title_has_unsafe_residue(a, b)
    assert T._reference_title_has_unsafe_residue(a, b.replace("及随机", ""))
    assert T._reference_title_has_unsafe_residue(a, b.replace("准周期", "周期"))


@pytest.mark.parametrize("power", ["0.5mW/qubit", "0.5mW/量子比特", "每量子比特0.5mW"])
def test_readout_power_is_per_qubit_and_bound_to_the_value(power):
    a = "13.4 A 1GS/s 0.5mW/qubit cryo-CMOS SAR ADC for quantum computing in 40nm CMOS"
    b = f"13.4 一种用于量子计算的1GS/s、{power}低温CMOS逐次逼近型模数转换器（SAR ADC），采用40nm CMOS工艺"
    assert not T._reference_title_has_unsafe_residue(a, b)
    for old, new in [
        (power, "0.5mW"),
        (power, "0.5mW/channel"),
        ("1GS/s", "1MS/s"),
        ("13.4", "13.5"),
    ]:
        assert T._reference_title_has_unsafe_residue(a, b.replace(old, new))
    entry = "[7] J. Doe et al., “" + a + ",” in Proc. IEEE ISSCC, 2021, pp. 214–216."
    assert T._reference_title_boundary_is_safe(entry, a, ())
    assert not T._reference_title_boundary_is_safe(
        entry.replace("13.4", "13."), a.replace("13.4", "13."), ()
    )


def test_centered_front_matter_collaboration_is_a_credit():
    group = SourceSegment(
        3,
        "(Example Quantum AI)",
        250,
        362,
        589,
        600,
        10.5,
        612,
        region_kind="plain text",
        page_height=792,
    )

    def protected(s):
        return (
            DocumentTranslationPolicy().plan_segment(s).parts[0].role == ROLE_PRESERVE
        )

    assert protected(group)
    assert not protected(replace(group, page_index=4))
    assert not protected(replace(group, text="(Optimization of Quantum Circuits)"))
    assert not protected(replace(group, x0=50, x1=162))


def test_time_clause_keeps_the_same_pulse_and_subsystem():
    src = "{v0} is in {v1} when the second {v2} pulse is applied."
    target = "施加第二个{v2}脉冲时，{v0}处于{v1}。"
    fields = [
        {"placeholder": f"{{v{i}}}", "unicode_formula": x}
        for i, x in enumerate(("q_{ctrl}", "|0⟩", "π"))
    ]
    check = T._formula_order_preserves_labelled_relations
    assert check(src, target, fields)
    assert not check(src, target.replace("第二", "第一"), fields)
    assert not check(src, target.replace("处于", "离开"), fields)
    assert not check(src, target.replace("v2", "v1"), fields)


def test_reordered_rotations_match_the_axis_and_sign_of_each_transition():
    fields = [
        {"placeholder": "{v0}", "unicode_formula": "xˆ"},
        {"placeholder": "{v1}", "unicode_formula": "|0⟩↔|1⟩"},
    ]
    src = "a negative {v0} rotation on the {v1} transition"
    target = "在{v1}跃迁上施加一次负向{v0}旋转"
    check = T._formula_order_preserves_labelled_relations
    assert check(src, target, fields)
    assert not check(src, target.replace("负向", ""), fields)
    assert not check(src.replace("negative ", ""), target, fields)


def test_visible_panel_closer_does_not_duplicate_an_encoded_one():
    src = "Compare the chip [Fig. 2{v1} with the control [Fig. 2{v2}."
    dest = "比较芯片[图2{v1}]和对照[图2{v2}]。"
    context = {"{v1}": "(a)]", "{v2}": "(b)]"}
    assert (
        normalize_panel_closers(src, dest, context)
        == "比较芯片[图2{v1}和对照[图2{v2}。"
    )
    assert normalize_panel_closers(src, dest, {"{v1}": "(a)", "{v2}": "(b)"}) == dest
    assert normalize_panel_closers(src, dest + "[", context) == dest + "["


def test_dissertation_is_not_a_title_suffix():
    title = "Controlling photons in superconducting electrical circuits"
    entry = f"[45] B. R. Johnson, {title}, Ph.D. Dissertation, Yale University, 2011."
    assert T._reference_title_boundary_is_safe(entry, title, ())
    assert not T._reference_title_boundary_is_safe(entry, title.split(" in ")[0], ())


@pytest.mark.parametrize(
    "fault", [None, "base em", "second row", "ordinary word", "missing bracket"]
)
def test_trace_and_logarithm_survive_interleaved_drawing_passes(fault):
    body = run(
        "An expression is shown here", x=10, y=30, font="Sample-Regular", size=10
    )
    em = 10 if fault == "base em" else 10.13
    formula = run("S=−Tr[ρlnρ]", x=139, y=30, font="Sample-Regular", size=em)
    operands = [formula[i] for i in (0, 6, 9)]
    for g in operands:
        g.fontname = "Sample-Italic"
    if fault == "second row":
        formula[2].y0 -= 12
    if fault == "ordinary word":
        formula[3].get_text = lambda: "F"
    if fault == "missing bracket":
        formula.pop()
    painted = operands + [c for c in formula if c not in operands]
    result = interleaved_math_ids(body + painted + body)
    if fault:
        assert not result
    else:
        assert result == {id(c) for c in formula}
        assert interleaved_reading_order(painted, result) == formula


def test_group_identifier_cannot_change_even_when_the_title_is_chinese():
    title = "Cartan decomposition of su(2n) and control of spin systems"
    out = "su(2n) 的 Cartan 分解与自旋系统的控制"
    assert not T._reference_title_has_unsafe_residue(title, out)
    assert T._reference_title_has_unsafe_residue(title, out.replace("2n", "3n"))
    assert T._reference_title_has_unsafe_residue(title, out.replace("su", "so"))


def test_solo_process_title_requires_a_complete_journal_reference():
    entry = "5. Doe, A. & Smith, B. Thermalization. {v6}. 22, 10293 (2023)."
    assert T._reference_title_boundary_is_safe(entry, "Thermalization", ())
    assert not T._reference_title_boundary_is_safe(
        entry.replace("Thermalization", "James"), "James", ()
    )
    assert not T._reference_title_boundary_is_safe(
        entry.replace(" (2023)", ""), "Thermalization", ()
    )


def test_rejoin_only_a_short_country_suffix_on_the_same_baseline():
    def row(x, y, width, size):
        p = Paragraph(
            y,
            x,
            x,
            x + width,
            y,
            y + size,
            size,
            False,
            region_kind="plain text",
            page_id=0,
        )
        p.affiliation_parts = (SegmentPart(ROLE_AFFILIATION, "address"),)
        return p

    ps = [row(20, 304, 4, 6.5), row(24, 300, 112, 9), row(136, 300, 8, 9)]
    texts = ["1", "Department of Physics, Example University, U", "SA"]
    original = texts.copy()
    ps[2].y -= 10
    _join_split_affiliation_rows(texts, ps)
    assert texts == original
    ps[2].y += 10
    _join_split_affiliation_rows(texts, ps)
    assert texts == ["", "1 Department of Physics, Example University, USA", ""]
    assert not ps[0].affiliation_parts and not ps[2].affiliation_parts


def test_equal_author_note_does_not_erase_the_first_laboratory():
    p = Paragraph(60, 42, 42, 534, 40, 80, 8, True, region_kind="footnote", page_id=0)
    text = [
        "1National Laboratory of Optics, City. {v0}University of Physics. {v1}Institut of Physics. {v2}These authors contributed equally. contact@example.org"
    ]
    groups = [
        run("2", size=5),
        run("3", size=5) + run("Max-", size=8),
        run("4", size=5),
    ]
    _recover_numbered_institutions(text, [p], groups, [0] * 3)
    assert len(p.affiliation_parts) == 4
    assert p.affiliation_parts[0].text.startswith("1National Laboratory")
    assert p.affiliation_parts[2].text.startswith("{v1}Max-Institut")
    assert "".join(c.get_text() for c in groups[1]) == "3"


def test_supplementary_locator_requires_a_stop_and_exact_section_code():
    s = "A transition occurs (Supplemen- tary Information section{v2}. A second transition follows."
    a = "发生跃迁（补充信息第{v2}节。随后发生第二次跃迁。"
    assert normalize_scientific_reflow(s, a, {"{v2}": " 7C"}) == a.replace(
        "节。", "节）。"
    )
    assert normalize_scientific_reflow(s, a, {"{v2}": " 7C)"}) == a
