from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pymupdf
import pytest
from test_codex_formula_context import translator_stub

from pdf2zh.identity_layout import is_marked_byline, marked_byline_rects
from pdf2zh.precise_source import PreciseSource
from pdf2zh.translation_policy import (
    ROLE_PRESERVE,
    ROLE_TRANSLATE,
    DocumentTranslationPolicy,
    ExactReplacement,
    SourceSegment,
    is_software_release_reference,
    split_panel_credits,
)
from pdf2zh.translation_quality import (
    has_suspicious_english_residue,
    is_scientific_data_cell,
    normalize_scientific_cross_reference_placement,
)


@pytest.mark.parametrize(
    "text",
    [
        "Hugo E. Gottlieb,* Vadim Kotlyar, and Abraham Nudelman*",
        "Alex Carter1,2,∗, Jamie Brown1 and Chris Johnson2",
        "Sarah Gray,{v1}David A. Ford,{v2}and J. B. Stone{v3}",
        "José Pérez¹, Marie Dupont² and J. Smith³",
        "Alice Jones; B. Brown; C. Brown; S. O'Malley; Chris Carter",
    ],
)
def test_precise_marked_author_list_is_not_translated_as_prose(text):
    service = Mock()
    assert is_marked_byline(text)
    assert PreciseSource([], []).translate(service, text) == text
    service.translate.assert_not_called()


@pytest.mark.parametrize(
    "text",
    [
        "Experimental Methods and Quantum Control",
        "John Smith and Mary Jones",
        "D. White1 and A. Smith2 measured the signal.",
        "1Department of Chemistry, 2University of Technology",
        "Table 2. {v1}C NMR Data{v2}",
        "Alice Brown1, Bob Jones2, Department of Physics",
    ],
)
def test_name_like_title_or_author_prose_does_not_bypass_translation(text):
    assert not is_marked_byline(text)
    service = Mock()
    service.translate.return_value = "译文"
    assert PreciseSource([], []).translate(service, text) == "译文"
    service.translate.assert_called_once_with(text)


def test_cover_page_does_not_disable_marked_author_rows():
    with pymupdf.open() as doc:
        doc.new_page()
        page = doc.new_page()
        page.insert_text((100, 120), "Experimental Methods and Quantum Control")
        page.insert_text((100, 160), "Claire Carter1, Jan Brown2 and Tim Smith3")
        page.insert_text((100, 201), "1Department of Physics, Example University")
        (rect,) = marked_byline_rects(page)
        assert rect[1] < page.rect.height - 160 < rect[3]
        assert rect[1] > page.rect.height - 201
        assert rect[3] < page.rect.height - 120
        page = doc.new_page()
        page.insert_text((100, 160), "Claire Carter1, Jan Brown2 and Tim Smith3")
        assert not marked_byline_rects(page)


def test_thesis_name_requires_adjacent_aligned_by_block():
    with pymupdf.open() as doc:
        page = doc.new_page()
        for y, x, value in [
            (70, 200, "Materials Research"),
            (110, 238, "by"),
            (142, 215, "Alice Carter"),
            (190, 215, "Quantum Methods"),
        ]:
            page.insert_text((x, y), value)
        (rect,) = marked_byline_rects(page)
        assert rect[1] < page.rect.height - 142 < rect[3]


@pytest.mark.parametrize(
    ("line", "preserved"),
    [
        ("Alice Gray, Senior Member, IEEE, and Jon van den Berg, Fellow, IEEE", True),
        ("ALICE GRAY1, BOB JONES2 (Student Member, IEEE), AND CARL DALE3", True),
        ("Our ORCID records, with New Research and Initial Results", False),
        ("Department of Chemistry, Sample University, London", False),
    ],
)
def test_author_block_must_contain_the_actual_orcid_badge(line, preserved):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 120), line)
        page.insert_text((50, 160), "Alice Brown, Member, IEEE and Jon van den Berg")
        page.insert_link(
            {
                "kind": pymupdf.LINK_URI,
                "uri": "https://orcid.org/0000-0000-0000-0000",
                "from": pymupdf.Rect(98, 110, 108, 120),
            }
        )
        page = doc.reload_page(page)
        rects = marked_byline_rects(page)
        assert len(rects) == int(preserved)
        if preserved:
            assert rects[0][1] < page.rect.height - 120 < rects[0][3]


def test_superscripts_do_not_merge_byline_and_address():
    translator = Mock()
    translator.translate.return_value = "物理系"
    names = "Alice Gray,{v1}John Black,{v2}and A. White{v3}"
    text = names + "{v4}Department of Physics"
    assert PreciseSource([], []).translate(translator, text) == names + "\n{v4} 物理系"
    translator.translate.assert_called_once_with("Department of Physics")


@pytest.mark.parametrize(
    "text",
    [
        "CDCl{v2}",
        "ArCH{v13}",
        "CH{v1}Ar",
        "(CD{v1}){v2}SO",
        "CH(o/p)",
        "CH{v1}(2)",
        "C{v1}D{v2}",
        "D{v1}O",
        "s{v1},{v2}",
        "q, {v2}",
        "sep, 6",
        "d, 9.5",
        "77.{v1}.06",
        "49.00 ± 0.01",
        "1.25–1.34",
    ],
)
def test_pure_data_is_unchanged_across_single_batch_and_context_paths(text):
    translator = translator_stub()
    assert is_scientific_data_cell(text)
    assert translator.translate(text) == text
    assert translator.translate_batch([text]) == [text]
    assert translator.translate_batch_with_formula_contexts([text], [{}]) == [text]
    assert translator._accepted_translation(text, text) == text
    assert translator._accepted_translation(text, text + "2") is None


@pytest.mark.parametrize(
    "text",
    [
        "In{v1}",
        "As{v1}",
        "A",
        "D{v1}O solutions",
        "1,2-dichloroethane",
        "tert-butyl methyl ether OCH{v1}",
        "d, 9.5 observed",
        "solvent signals",
        "Table 1. {v1}H NMR Data",
    ],
)
def test_single_words_and_scientific_prose_still_require_translation(text):
    assert not is_scientific_data_cell(text)
    assert not translator_stub()._is_passthrough_text(text)


def test_figure_credit_metadata_never_exempts_caption_or_following_prose():
    caption = "Figure 3.1. Sample preparation. Reproduced with permission from:"
    credits = " a, ref.41, Ⓒ 2019 NPG; b, ref.52 © 2022 AAAS"
    source = caption + credits
    segment = SourceSegment(0, source, region_kind="toc_entry")
    parts = DocumentTranslationPolicy().plan_segment(segment).parts
    assert [(p.role, p.text) for p in parts] == [
        (ROLE_TRANSLATE, caption),
        (ROLE_PRESERVE, credits),
    ]
    assert split_panel_credits(credits) == ("", credits)
    assert split_panel_credits(source + " shows a voltage sweep.") is None
    assert split_panel_credits("a, ref.41; b, ref.52") is None


def test_source_spaces_are_restored_only_from_unambiguous_pdf_words():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((80, 150), "Chemical Shifts of Common Solvents")
        page.insert_text((80, 190), "The notebook is a note book.")
        evidence = PreciseSource(doc, [0])
    assert evidence._restore("ChemicalShifts ofCommon Solvents") == (
        "Chemical Shifts of Common Solvents"
    )
    assert evidence._restore("notebook") == "notebook"


def test_columns_can_arrive_in_reverse_order_without_moving_formulas():
    left = "The residual signal is strongly temperature-"
    right = "dependent at low pressures in this sample."
    with pymupdf.open() as doc:
        page = doc.new_page(width=600, height=800)
        page.insert_text((45, 715), left, fontsize=10)
        page.insert_text((327, 90), right, fontsize=10)
        evidence = PreciseSource(doc, [0])
    evidence.plan([right, left])
    translator = Mock()
    translator.translate_continuation_fragments.return_value = [
        "残余信号在低压下",
        "对温度非常敏感。",
    ]
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(lambda t: evidence.translate(translator, t), [right, left])
        )
    assert results == ["对温度非常敏感。", "残余信号在低压下"]
    translator.translate_continuation_fragments.assert_called_once_with(
        [left, right], join_kind="column:line_hyphen_candidate"
    )
    translator.translate.assert_not_called()


@pytest.mark.parametrize(
    "text", ["{v1}A {v2}", "({v1})/{v2}t{v3}", "{v1}s {v2}A {v3}", "k{v1}"]
)
def test_next_keeps_formula_runs_with_single_letters(text):
    service = Mock()
    evidence = PreciseSource([], [])
    assert evidence.translate(service, text) == text
    service.translate.assert_not_called()
    evidence.translate(service, text + " is the coupling constant.")
    service.translate.assert_called_once()


def test_compound_table_reference_inside_a_larger_parenthetical():
    text = "Compare the data (see tables II & III in appendix A of reference [11])."
    translated = "比较数据（见文献[11]附录A中的表II和III）。"
    validate = normalize_scientific_cross_reference_placement
    assert validate(text, translated) == translated
    for bad in ("表II", "表II和IV", "表III和II", "表II和III）"):
        assert validate(text, translated.replace("表II和III", bad)) is None
    assert validate(text, translated.replace("（", "")) is None


def test_et_al_and_italic_venue_do_not_become_part_of_the_title():
    translator = translator_stub()
    title = "Parametrically activated entangling gates  using transmon qubits"
    entry = f"4.  Smith, S. A. et al. {title}. {{v13}}. 10, 034050 (2018). "
    context = {"{v13}": "Phys. Rev. Appl"}
    assert translator._structured_reference_title_spans(
        entry, formula_context=context
    ) == (title,)
    target, valid = translator._apply_reference_title_replacements(
        entry,
        [ExactReplacement(title, "利用 transmon 量子比特实现参数激活纠缠门")],
        formula_context=context,
    )
    assert valid and "S. A. et al. 利用" in target and "{v13}. 10," in target
    for bad in ("et al. " + title, title + ". {v13}", "Parametrically activated"):
        assert not translator._reference_title_boundary_is_safe(
            entry, bad, formula_context=context
        )


def test_numbered_straight_quoted_title_but_not_quotes_within_a_title():
    t = translator_stub()
    title = "Materials in superconducting quantum bits"
    entry = f'[13] A. Smith, "{title}," {{v23}} vol. 38, p. 816–825, 2013.'
    assert t._quoted_reference_title_spans(entry) == (title,)
    assert not t._quoted_reference_title_spans('[3] A. Smith, A "novel" technique.')
    assert not t._quoted_reference_title_spans(
        '[3] A. Smith, "A," and "B," two methods.'
    )


def test_two_records_sharing_one_number_without_work_titles():
    t = translator_stub()
    entry = "[7] Smith D N and Gray Z Y 1997 {v4} Smith D N and Gray Z Y 1998 {v5} "
    context = {"{v4}": "Phys. Rev. Lett. 78 318", "{v5}": "Phys. Rev. Lett. 80 580"}
    assert t._is_compound_journal_listing(entry, context)
    assert not t._structured_reference_title_spans(entry, formula_context=context)
    assert not t._is_compound_journal_listing(
        entry.replace("1997", "1997 A new method"), context
    )


def test_release_fields_keep_product_names_while_quoted_papers_translate():
    t = translator_stub()
    for module in ("HFSS", "2D Extractor"):
        entry = f"[11] “Ansys electronic desktop,” {module}, Release, R1, 2020. "
        assert is_software_release_reference(entry)
        assert t.translate_reference_entries([entry]) == [entry]
    assert not is_software_release_reference(
        "[11] J. Doe, “Simulation of an electronic device,” Phys. Rev. 12, 34 (2020)."
    )


@pytest.mark.parametrize(
    "name,abbreviation",
    [
        ("Chalmers Centre for Computational Science and Engineering", "C3SE"),
        ("IEEE TRANSACTIONS ON AUDIO, SPEECH AND LANGUAGE PROCESSING", "TASLP"),
    ],
)
def test_exact_name_with_acronym_is_not_an_untranslated_sentence(name, abbreviation):
    text = f"We acknowledge support from {name} ({abbreviation})."
    translation = f"感谢 {name}（{abbreviation}）提供的支持。"
    assert not has_suspicious_english_residue(text, translation)
    assert has_suspicious_english_residue(text, text)
    extra = " The results demonstrate that the rate is independent of temperature."
    assert has_suspicious_english_residue(text + extra, translation + extra)


def test_preserving_order_alone_does_not_preserve_solvent_identity():
    t = translator_stub()
    text = "We measured CHCl{v1}in CDCl{v2}."
    assert t._accepted_translation(text, "我们测量了CHCl{v1}中的CDCl{v2}。") is None
    assert t._accepted_translation(text, "我们测量了CHCl{v1}在CDCl{v2}中的信号。")
    assert t._accepted_translation(text, "我们测量了CHCl{v1}的信号。") is None


def test_rejects_leaked_json_and_silent_truncation_in_non_chinese_output():
    t = translator_stub()
    t.lang_in, t.lang_out = "zh", "en"
    assert t._accepted_translation("参考文献", 'References "}') is None
    text = "他写道：“这个困难可以克服”[117]。这意味着后续研究仍然应该把生产方式的变化同社会发展联系起来。"
    clipped = 'He wrote, "This difficulty can be overcome"[117].'
    assert t._accepted_translation(text, clipped) is None
    assert t._accepted_translation(
        text, clipped + " This connects production and society."
    )
    assert t._accepted_translation("这是代码 {}", 'This is code {"key":"value"}')
