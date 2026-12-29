"""Counterexamples for editorial metadata, bibliography, OCR and operators."""

from types import SimpleNamespace

import numpy as np
import pytest
from test_cm_prose_and_region_recovery import run

from pdf2zh.code_blocks import _r_console_listing, _r_numeric_output
from pdf2zh.converter import (
    _italic_prose_blocks,
    _join_inline_note_math,
    _numeric_column_headings,
    _release_formula_prose_suffixes,
    _release_inline_prose_closers,
    _split_trailing_prose_punctuation,
    _table_line_cells,
)
from pdf2zh.high_level import _centered_title_endings, _numbered_note_boxes
from pdf2zh.identity_layout import instrument_model_cells
from pdf2zh.journal_references import (
    colon_reference_spans,
    has_vancouver_doi_tail,
    hanging_reference_rows,
    journal_work_title,
)
from pdf2zh.reading_flow import (
    FlowSegment,
    SegmentRef,
    detect_colon_title_continuation,
    detect_reference_continuation,
)
from pdf2zh.source_segmentation import scientific_sentence_parts, safe_chunk_boundary
from pdf2zh.scanned_pdf import (
    protect_noisy_math,
    protect_scan_formulas,
    scan_text_bounds,
)
from pdf2zh.source_spelling import SourceSpellingIndex, normalize_source_wraps
from pdf2zh.translation_policy import (
    DocumentTranslationPolicy,
    ROLE_PRESERVE,
    ROLE_REFERENCE,
    ROLE_TRANSLATE,
    SourceSegment,
    find_reference_markers,
    restore_affiliation_breaks,
)
from pdf2zh.translation_quality import (
    has_suspicious_english_residue,
    has_suspicious_physics_translation,
    has_unexpected_script_in_chinese,
    is_measurement_unit_fragment,
    normalize_scientific_cross_reference_placement,
)
from pdf2zh.translator import CodexTranslator


@pytest.mark.parametrize(
    "foreign",
    [
        "Непрерывное измерение состояния",
        "中国語に翻訳します",
        "제어 신호를 인가한다",
        "تقدير متوسط الحرارة",
        "निरंतर मापन",
    ],
)
def test_unexpected_response_language_rejected_with_or_without_chinese(foreign):
    source = "Continuous measurement of a state"
    translator = CodexTranslator.__new__(CodexTranslator)
    translator.lang_in, translator.lang_out = "en", "zh"
    for target in (foreign, "连续测量。" + foreign):
        assert has_unexpected_script_in_chinese(source, target)
        assert translator._accepted_translation(source, target) is None
        assert translator._accepted_contextual_translation(source, target, []) is None
        assert translator._accepted_exact_reference_title(source, target) is None
    translator.lang_out = "ru"
    assert translator._accepted_translation(source, "Измерение состояния") is not None


def test_original_quotations_names_and_math_have_distinct_script_evidence():
    source = "A. Волков and M. Никитин study the symbol Δ."
    assert not has_unexpected_script_in_chinese(
        source, "A. Волков 和 M. Никитин 研究符号 Δ。"
    )
    assert not has_unexpected_script_in_chinese("A state", "态 Φ = α|0⟩ + β|1⟩")
    assert not has_unexpected_script_in_chinese("Term ことば", "术语 ことば")
    assert has_unexpected_script_in_chinese(
        source, "研究符号，получаем другие результаты"
    )


@pytest.mark.parametrize(
    "source,target",
    [
        ("Maps created using Google Earth", "使用 Google Earth 制作的地图"),
        ("Kraus, Lindblad and matrix representations", "Kraus、Lindblad 与矩阵表示"),
        ("The Black–White mechanism", "Black–White 机制"),
        ("Phase diagrams of Smith–Brown compounds", "Smith–Brown 化合物的相图"),
        ("On a toolkit: Quantum Python (QPY)", "工具包研究：Quantum Python (QPY)"),
    ],
)
def test_exact_named_terms_do_not_exempt_untranslated_prose(source, target):
    unsafe = CodexTranslator._reference_title_has_unsafe_residue
    assert not unsafe(source, target)
    assert unsafe(source, source)
    assert unsafe(source, target + " in another assembly of particles")


def test_multiple_scientific_references_and_spaced_ellipsis_are_inseparable():
    for middle in ("(Fig. 4c; see also Fig. 1b, d)", "(Eq. 7; cf. Eq. 8)"):
        text = "See " + middle + " first. Repeat."
        assert scientific_sentence_parts(text) == [
            "See " + middle + " first. ",
            "Repeat.",
        ]
        assert (
            not 4 < safe_chunk_boundary(text, text.index(";") + 1, ()) < 4 + len(middle)
        )
    quote = "The stations . . .  were located downstream. Next."
    assert scientific_sentence_parts(quote) == [quote[:-5], "Next."]
    assert CodexTranslator._prose_cache_key(quote) != quote
    assert CodexTranslator._prose_cache_key("List item. Next.") == "List item. Next."
    assert scientific_sentence_parts("First task; next task.") == [
        "First task; ",
        "next task.",
    ]


def test_closing_parenthesis_after_explanatory_angle_belongs_to_prose():
    original = "The angle decreases (i.e., to 6.64{v0} and stays fixed."
    for source, release in (
        (original, True),
        (original.replace("i.e., to ", "x + "), False),
    ):
        angle = run("◦", font="MTMI") + run(")", x=25, font="NimbusRomNo9L-Regu")
        text = [source]
        formulas, chars = [angle], [[]]
        _release_inline_prose_closers(
            text, formulas, [0], [SimpleNamespace(region_kind="plain text")], chars
        )
        assert text == [source.replace("{v0}", "{v0})") if release else source]
        assert formulas[0] == (angle[:1] if release else angle)
        assert chars == [[angle[1]] if release else []]


def test_numbered_affiliations_preserve_rows_and_allow_wrapped_lines():
    a = "1Coastal Research Institute, West University, Norway"
    b = " {v0}Climate Project, Polar Laboratory,"
    c = " North Campus, Canada"
    parts = (
        DocumentTranslationPolicy()
        .plan_segment(
            SourceSegment(
                0,
                a + b + c,
                page_height=800,
                page_index=0,
                y0=525,
                size=10,
                break_offsets=(len(a), len(a + b)),
                region_kind="plain text",
            ),
            ["2"],
        )
        .parts
    )
    assert [p.role for p in parts] == [
        ROLE_PRESERVE,
        "affiliation",
        ROLE_PRESERVE,
        "affiliation",
    ]
    assert [i for i, p in enumerate(parts) if p.break_before] == [2]
    assert "".join(p.text for p in parts) == a + b + c
    assert parts[-1].text.endswith(c)
    date1 = "Received: 10 June 2023 – Discussion started: 21 June 2023"
    date2 = " Revised: 22 July 2023 – Accepted: 1 August 2023"
    dates = SourceSegment(
        0,
        date1 + date2,
        page_height=800,
        page_index=0,
        y0=515,
        size=10,
        break_offsets=(len(date1),),
        region_kind="plain text",
    )
    assert [
        p.break_before for p in DocumentTranslationPolicy().plan_segment(dates).parts
    ] == [False, True]


def test_doi_after_wrapped_page_ranges_and_issue_only_metadata():
    title = "Are papers changing? A review of funding"
    entry = (
        "8. Wilson AT, Grey B. "
        + title
        + ". J Econ. 2015;9(3):140– 42. DOI: https://doi.org/10.1000/abc. PubMed PMID: 123456."
    )
    assert [m.number for m in find_reference_markers(entry)] == [8]
    assert has_vancouver_doi_tail(entry)
    assert journal_work_title(entry) == title
    assert journal_work_title(entry.replace(":140– 42", "")) == title
    assert not has_vancouver_doi_tail(entry.split("DOI:")[0])
    assert not has_vancouver_doi_tail("A web link. DOI: https://doi.org/10.1000/abc")
    assert (
        journal_work_title(
            "1. Brown LM, Smith R, eds. The hidden ocean. Austin, TX: North University Press; 2013."
        )
        == "The hidden ocean"
    )


def test_vancouver_continuation_with_doi_and_hanging_indent():
    from dataclasses import replace

    tail = FlowSegment(
        SegmentRef(3, 20),
        "19. Green J, Clark F, Jones H, Ahmed L. Models of the oceans: a systematic ",
        330,
        552,
        58,
        86,
        8,
        612,
        792,
    )
    head = FlowSegment(
        SegmentRef(4, 3),
        "review of circulation. J Ocean Sci. 2019;34(4):323–9. DOI: https://doi.org/10.1000/xyz. ",
        72,
        275,
        676,
        704,
        8,
        612,
        792,
    )
    next_entry = FlowSegment(
        SegmentRef(4, 4),
        "20. Patel J. Wind. J Ocean Sci. 2018;12(1):1–9.",
        61,
        286,
        610,
        668,
        8,
        612,
        792,
    )
    group = detect_reference_continuation([tail], [head, next_entry])
    assert group and group.reference_number == 19
    assert not detect_reference_continuation(
        [tail], [head, replace(next_entry, text=next_entry.text.replace("20.", "21."))]
    )
    assert not detect_reference_continuation(
        [tail], [head, replace(next_entry, y1=623)]
    )


def test_names_and_separate_government_disclaimer_are_not_one_contributor_list():
    source = (
        "We thank Jane T. Walker and Lina M. Hill for reading the manuscript. "
        "These results are not the views of the U.S. Government. The U.S. Government "
        "retains the right to distribute the manuscript."
    )
    translated = (
        "感谢 Jane T. Walker 和 Lina M. Hill 阅读稿件。研究结果不代表美国政府的观点。"
        "美国政府保留分发稿件的权利。"
    )
    assert not has_suspicious_english_residue(source, translated)
    assert has_suspicious_english_residue(
        source, translated + source[source.index("These") :]
    )


def test_department_numbers_with_specialty_before_keyword_are_not_lost():
    source = (
        "1 Department of Physics, Milan, 2 Cardiac Imaging Department, Florence, "
        "3 School of Medicine, Rome, 4 Visual Cognition Research Unit, Turin, "
        "5 Institute of Health, Genoa"
    )
    parts = (
        DocumentTranslationPolicy()
        .plan_segment(SourceSegment(0, source, page_height=790, y0=650, size=8))
        .parts
    )
    assert [p.text[0] for p in parts] == list("12345")
    assert "".join(p.text for p in parts) == source
    assert (
        restore_affiliation_breaks("2 Department of Chemistry", "化学系") == "2 化学系"
    )
    assert (
        restore_affiliation_breaks("12 Road, College Park", "大学城 12 号")
        == "大学城 12 号"
    )


def test_editor_field_includes_entire_university_name():
    text = "Editor: Alice Lee, Scott Adams School of Engineering, UK"
    parts = DocumentTranslationPolicy().plan_segment(SourceSegment(1, text)).parts
    assert [(p.role, p.text) for p in parts] == [(ROLE_TRANSLATE, text)]


@pytest.mark.parametrize(
    "symbol, width, protected", [(".", 7.3, True), (".", 2.5, False)]
)
def test_operator_encoded_as_a_dot_retains_glyph_when_operator_width(
    symbol, width, protected
):
    group = run("Z", size=10) + run(symbol, font="AdvP1FA0", size=10)
    group[-1].x1 = group[-1].x0 + width
    atoms, suffix = _split_trailing_prose_punctuation(group)
    assert (len(atoms), suffix) == ((2, "") if protected else (1, "."))


def test_repeated_column_start_may_not_cut_a_word():
    header = run("Function Symbol", x=10, y=450)
    through_word = header[10].x0
    assert len(_table_line_cells(header, [through_word])) == 1
    assert len(_table_line_cells(header, [header[8].x0])) == 2


def test_short_italic_labels_leave_variable_and_colon_styling_intact():
    layout = np.full((800, 600), 2)

    def classify(label):
        glyphs = run(label, font="Times-Italic")
        return _italic_prose_blocks(glyphs, layout, {2: "plain text"})

    assert classify("Data availability.")
    assert not classify("x.")
    assert not classify("Homo sapiens.")
    assert not classify("Derivation of bounds:")


def test_numbered_table_footnotes_keep_original_rows_and_wrapped_text():
    def line(n, top):
        return dict(
            bbox=(30, top, 420, top + 8),
            spans=([dict(text=str(n), size=5, origin=(30, top + 4))] if n else [])
            + [
                dict(
                    text="Annual values in columns are estimated.",
                    size=8,
                    origin=(33, top + 7),
                )
            ],
        )

    lines = [line(1, 320), line(None, 328), line(2, 336), line(3, 344)]
    assert _numbered_note_boxes(lines) == [
        (30, 320, 420, 336),
        (30, 336, 420, 344),
        (30, 344, 420, 352),
    ]
    lines[2]["spans"][0]["text"] = "4"
    assert not _numbered_note_boxes(lines)


def _hidden(text, x, y=100, size=10):
    glyphs = run(text, x=x, y=y, size=size)
    for char in glyphs:
        char._pdf2zh_source_render_mode = 3
    return glyphs


def test_ocr_chemical_run_protects_pixels_but_not_other_codes_or_native_words():
    background = SimpleNamespace(width=600, height=800, preview=None)
    formula = _hidden("Ba2Cu306~", 20)
    item = _hidden("Table3", 125)
    ordinary = run("H2O", x=215)
    chars = formula + item + ordinary
    protect_scan_formulas(chars, np.full((800, 600), 2), background)
    assert all(getattr(c, "_pdf2zh_scan_fragment", False) for c in formula)
    assert not any(getattr(c, "_pdf2zh_scan_fragment", False) for c in item + ordinary)


def test_ocr_equation_crop_excludes_the_previous_line_and_neighbouring_prose():
    expr = _hidden('T"~', 45) + _hidden("X", 61) + _hidden("/BC", 70)
    expr[1].size = 17
    expr[1].y1 = 117
    words = _hidden("and", 88)
    limit = _hidden("T~0", 113)
    chars = expr + words + limit
    protect_noisy_math(chars, np.full((800, 600), 3), {3: 10})
    assert all(getattr(c, "_pdf2zh_scan_fragment", False) for c in expr + limit)
    assert not any(getattr(c, "_pdf2zh_scan_fragment", False) for c in words)
    bounds = scan_text_bounds(expr, SimpleNamespace(width=600, height=800))
    assert bounds[3] < 112
    assert bounds[2] < words[0].x0


def test_scan_may_misread_a_recurring_subscript_as_a_comma():
    first = _hidden("V,", 25)
    second = _hidden("V,", 95)
    prose = _hidden("varies", 42)
    other = _hidden("L,", 140)
    chars = first + prose + second + other
    protect_noisy_math(chars, np.full((800, 600), 3), {3: 10})
    assert all(getattr(c, "_pdf2zh_scan_fragment", False) for c in first + second)
    assert not any(getattr(c, "_pdf2zh_scan_fragment", False) for c in prose + other)


def test_initials_first_references_keep_editors_and_identifiers_outside_title():
    def record(y):
        return dict(
            lines=[
                dict(
                    bbox=(20, y, 210, y + 10),
                    spans=[dict(text="A. Young. Wind data. ", size=10)],
                ),
                dict(
                    bbox=(30, y + 12, 186, y + 22),
                    spans=[dict(text="J. Weather, 2013.", size=10)],
                ),
            ]
        )

    blocks = [record(i) for i in (41, 75, 106)]
    assert len(list(hanging_reference_rows(blocks))) == 3
    assert not list(hanging_reference_rows(blocks[:2]))
    for title, role in (("Wind data", ROLE_TRANSLATE), ("AirTrack", ROLE_PRESERVE)):
        text = f"A. Young and M. Brown. {title}. J. Weather, 2013."
        plan = DocumentTranslationPolicy().plan_segment(
            SourceSegment(0, text, region_kind="hanging_reference")
        )
        assert [p.role for p in plan.parts] == [ROLE_PRESERVE, role, ROLE_PRESERVE]
        assert (
            plan.parts[1].text == title and "".join(p.text for p in plan.parts) == text
        )


def test_author_colon_date_ends_before_next_record_even_with_update_or_editors():
    text = (
        "Ng, A.: A survey of lakes, in: Water, edited by: Green, L., 9–10, Press, 2005. "
        "Brown, C. and Li, J.: Local measurements, Earth Sci., 3, 14–17, "
        "https://doi.org/10.1000/data, 2015 (updated 2022)."
    )
    spans = colon_reference_spans(text)
    assert [text[a:b] for _, a, b in spans] == [
        "A survey of lakes, in: Water",
        "Local measurements",
    ]
    assert not colon_reference_spans(
        "Example: We measured the water in 2011. The next year was 2012."
    )


def test_footnote_citing_next_item_does_not_take_its_byline():
    text = (
        "[21] T. Roberts, Phys. Rev. A 34, 492 (2007). "
        "[22] The measured delay is primarily due to noise [23] and drift [24]. "
        "[23] S. Wells, Science 76, 887 (2022)."
    )
    parts = DocumentTranslationPolicy().plan_segment(SourceSegment(0, text)).parts
    assert [p.role for p in parts] == [
        ROLE_REFERENCE,
        ROLE_PRESERVE,
        ROLE_TRANSLATE,
        ROLE_REFERENCE,
    ]
    assert "[23] and drift [24]" in parts[2].text
    assert parts[-1].text.startswith("[23] S. Wells")
    assert "".join(p.text for p in parts) == text


def test_numbered_doi_suffix_is_not_a_duplicate_label():
    text = "9. Yang J. Title. J Water. 2013; 1:12. doi: 10.1234/abc.2013. 010. 10. Brown C. Next title."
    tens = [m.start for m in find_reference_markers(text) if m.number == 10]
    assert tens == [text.rindex("10.")]


def test_compound_journal_listing_must_not_translate_the_journal_as_a_title():
    first = "[7] E. Wilson {v1}., Phys. Rev. A 22, 201 (2011)"
    rest = "N. Lee and R. Lu, ibid. 23, 113 (2012)."
    ctx = {"{v1}": "etal"}
    entry = first + "; " + rest
    assert CodexTranslator._is_compound_journal_listing(entry, ctx)
    assert not CodexTranslator._structured_reference_title_spans(
        entry, formula_context=ctx
    )
    assert not CodexTranslator._is_compound_journal_listing(
        entry.replace("ibid.", "Control of light, ibid."), ctx
    )


def test_compound_eponym_needs_an_exact_unambiguous_source_spelling():
    index = SourceSpellingIndex.from_lines(["Green-White-Mueller transitions occur."])
    text = "Example Greenwhitemül-ler interferometry."
    cut = text.index("-ler") + 1
    fixed = "Example Green-White-Mueller interferometry."
    assert normalize_source_wraps(text, (cut, len(text)), index) == (
        fixed,
        (len(fixed),),
    )
    assert normalize_source_wraps(text, (), index) == (text, ())
    other = text.replace("interferometry", "framework")
    assert normalize_source_wraps(other, (cut,), index) == (other, (cut,))
    ambiguous = SourceSpellingIndex.from_lines(
        ["Green-White-Mueller Green-White-Müller"]
    )
    assert normalize_source_wraps(text, (cut,), ambiguous) == (text, (cut,))
    assert CodexTranslator._reference_preserves_single_eponym_name(
        "Green-White-Mueller Interferometry", "Green-White-Mueller 干涉测量"
    )
    assert not CodexTranslator._reference_preserves_single_eponym_name(
        "Green-White-Mueller Interferometry", "Green-Black-Mueller 干涉测量"
    )


def test_ungrouped_equation_table_headings_are_distinct_even_without_numbers():
    header = sum(
        (
            run(label, x=10 + 50 * i, y=350)
            for i, label in enumerate(("Name", "Function", "Symbol", "Matrix"))
        ),
        [],
    )
    data = [run("X", x=10, y=330), run("Y", x=10, y=310)]
    assert len(_numeric_column_headings([header, *data])) == 4


def test_single_citation_fragment_only_keeps_author_and_year():
    assert CodexTranslator._is_passthrough_text("Taylor et al., 2023; ")
    assert not CodexTranslator._is_passthrough_text("Taylor et al., 2023; see the text")
    assert CodexTranslator._is_passthrough_text("publisher.li/earth-sciences")
    assert not CodexTranslator._is_passthrough_text("Visit publisher.li/earth-sciences")
    assert not CodexTranslator._is_passthrough_text("The conclusion follows")


def test_botanical_names_need_an_authority_and_repeated_separate_type():
    name = "Solanum tuberosum"
    lines = ["Field study of Solanum tuberosum L.", "Solanum tuberosum is a crop."]
    assert not SourceSpellingIndex.from_lines(
        lines, isolated_pairs=[name]
    ).binomial_names
    assert not SourceSpellingIndex.from_lines(
        lines[1:], isolated_pairs=[name, name]
    ).binomial_names
    names = SourceSpellingIndex.from_lines(
        lines, isolated_pairs=[name, name]
    ).binomial_names
    assert names == {name}
    source = "A field study of Solanum tuberosum"
    target = "Solanum tuberosum 的田野研究"
    unsafe = CodexTranslator._reference_title_has_unsafe_residue
    assert unsafe(source, target)
    assert not unsafe(source, target, binomial_names=names)
    for bad in (
        "田野研究",
        "Solanum tuberosus 的田野研究",
        target + name,
        "Solanum tuberosum 的 field study",
    ):
        assert unsafe(source, bad, binomial_names=names)


def test_numbered_model_section_must_contain_only_a_mixed_case_name():
    for heading, role in [
        ("4.1 FastSim", ROLE_PRESERVE),
        ("3 Analysis", ROLE_TRANSLATE),
        ("4.1 FastSim applications", ROLE_TRANSLATE),
    ]:
        plan = DocumentTranslationPolicy().plan_segment(
            SourceSegment(0, heading, region_kind="title")
        )
        assert plan.parts[0].role == role


def test_context_disambiguates_measurements_and_manual_table_steps():
    wrong = has_suspicious_physics_translation
    for q in ["Q's", "Qʼs", "Q{v7}s"]:
        text = f"Resonator {q} reach 2 million."
        assert wrong(text, "谐振器数量达到 200 万。")
        assert not wrong(text, "谐振器品质因数达到 200 万。")
    assert not wrong("The number of qubits was five.", "量子比特数为 5。")
    step = "Algorithm man (step 3) {v2} auto"
    assert wrong(step, "算法 男性（步骤 3）{v2} 自动")
    assert not wrong(step, "算法 手动（步骤 3）{v2} 自动")
    assert not wrong("The man was walking.", "那名男子在走路。")


def test_page_range_before_the_same_label_belongs_to_previous_record():
    text = (
        "27. Ng Y. Climate in a coastal region. Earth Studies. 2011:126– "
        "28. 28. City Board. Coastal Cities Annual Report. Paris: 2012."
    )
    marker = [m for m in find_reference_markers(text) if m.number == 28]
    assert [m.start for m in marker] == [text.rindex("28.")]
    assert journal_work_title(text[: marker[0].start]) == "Climate in a coastal region"
    assert journal_work_title(text[marker[0].start :]) == "Coastal Cities Annual Report"


def test_city_and_publication_date_are_not_part_of_an_agency_title():
    site = (
        "19. Municipal Parks Board. Wildlife in Berlin Berlin2020 "
        "[cited 2021 8 July]. Available from: https://example.org/wildlife."
    )
    assert journal_work_title(site) == "Wildlife in Berlin"
    assert not journal_work_title(site.split(" [cited")[0])
    book = "16. Smith AB. Wilderness. London: Academic Press; 1998."
    assert journal_work_title(book) == "Wilderness"
    assert CodexTranslator._reference_title_boundary_is_safe(book, "Wilderness")
    assert not CodexTranslator._reference_title_boundary_is_safe(book, "London")
    assert not journal_work_title(book.replace("Academic Press", "Science"))


def test_author_colon_across_pages_joins_just_the_title():
    from dataclasses import replace

    prefix = "Lee, A.: Rain measurement, Water, 2, 17, 2005. "
    left = FlowSegment(
        SegmentRef(9, 3),
        prefix * 2 + "Wong, C.: Estimation of",
        321,
        560,
        60,
        710,
        9,
        600,
        800,
    )
    right = FlowSegment(
        SegmentRef(10, 0),
        "urban rainfall in Asia, Water, 3, 18, 2008. " + prefix * 2,
        40,
        279,
        540,
        720,
        9,
        600,
        800,
    )
    group = detect_colon_title_continuation([left], [right])
    assert group and group.edge.kind == "page"
    for segment, span, title in zip(
        [left, right], group.fragments, ["Estimation of", "urban rainfall in Asia"]
    ):
        assert segment.text[span.start : span.end] == title
        token = "[[PDF2ZH_FLOW_93]]"
        masked = segment.text[: span.start] + token + segment.text[span.end :]
        plan = DocumentTranslationPolicy().plan_segment(SourceSegment(0, masked))
        assert "".join(p.text for p in plan.parts) == masked
        assert any(p.text == token and p.role == ROLE_PRESERVE for p in plan.parts)
    assert not detect_colon_title_continuation(
        [left], [right], occupied=group.fragments
    )
    assert not detect_colon_title_continuation([left], [replace(right, y1=200)])
    assert not detect_colon_title_continuation(
        [left], [replace(right, text=prefix * 3)]
    )


def test_supplement_chapter_identifiers_and_reciprocal_concentration_units():
    source = "Following Table 5.SI.3, emissions increased."
    target = "根据表 5.SI.3，排放量增加。"
    normalize = normalize_scientific_cross_reference_placement
    assert normalize(source, target) == target
    for wrong in ("5", "5.SI.4", "5.SI.30", "5.A.3"):
        assert normalize(source, target.replace("5.SI.3", wrong)) is None
    for value in ("ppm GtC{v7}", "(ppb MtC−1)", "ppmv kg⁻¹"):
        assert is_measurement_unit_fragment(value)
        assert CodexTranslator._is_passthrough_text(value)
    assert not is_measurement_unit_fragment("Concentration in ppm GtC{v7}")
    assert not is_measurement_unit_fragment("ppm GtC")


def test_publication_update_year_is_not_a_citation_but_is_required():
    normalize = normalize_scientific_cross_reference_placement
    text = "Design software technical reference 2022 update"
    target = "设计软件技术参考（2022 年更新）"
    assert normalize(text, target) == target
    assert normalize(text, target.replace("2022", "2021")) is None
    assert normalize("See reference 2022 for details.", "详见2022。") is None


def test_instrument_model_requires_a_nearby_table_label():
    def cell(x, y):
        return SimpleNamespace(region_kind="table_cell", size=9, x0=x, x1=x + 40, y0=y)

    words = ["Diffractometer", "Example D-AXIS PRO", "Example X-200", "Detector"]
    geometry = [cell(10, 50), cell(110, 50), cell(10, 36), cell(20, 25)]
    assert instrument_model_cells(words, geometry) == {1, 2}
    assert not instrument_model_cells(words[1:3], geometry[1:3])
    assert not instrument_model_cells(
        ["Detector", "Example X-200 description"], geometry[:2]
    )


def test_formula_ends_before_the_preposition_in_a_panel_reference():
    prefix = run("tc", x=10, y=100)
    suffix = run("(in", x=26, y=100)
    for ch in suffix:
        ch.fontname = "Times-Roman"
    note = SimpleNamespace(region_kind="plain text")
    for after, release in [(" Fig. 2a)", True), (" the equation)", False)]:
        texts = ["Value {v0}" + after]
        formulas = [prefix + suffix]
        _release_formula_prose_suffixes(texts, formulas, [0], [note], [[]])
        assert (texts[0] == "Value {v0} (in Fig. 2a)") == release
        assert formulas[0] == (prefix if release else prefix + suffix)


@pytest.mark.parametrize("gap,join", [(0, True), (20, False)])
def test_inline_math_can_bridge_a_single_footnote_line_only(gap, join):
    def row(a, b, y, kind):
        return SimpleNamespace(
            x=a,
            x0=a,
            x1=b,
            y=y,
            y0=y,
            y1=y + 10,
            size=10,
            layout_class=kind,
            region_kind="footnote" if kind else "",
            break_offsets=[],
        )

    paragraphs = [
        row(20, 75, 100, 4),
        row(77, 83, 106, 0),
        row(85, 100, 100, 4),
        row(103, 180, 100 - gap, 4),
    ]
    texts = ["8In the presence of", "{v0}", "{v1}", "a solution exists."]
    formulas = [run("R", x=77, y=106), run("fdx", x=85, y=100)]
    rows = [[], []]
    fix = [0, 0]
    owners = [1, 2]
    _join_inline_note_math(
        texts, formulas, rows, fix, owners, paragraphs, [[], [], [], []]
    )
    if join:
        assert texts == ["", "", "", "8In the presence of {v0} a solution exists."]
        assert (owners[0], fix[0], paragraphs[-1].x) == (3, 6, 20)
        assert "".join(c.get_text() for c in formulas[0]) == "Rfdx"
    else:
        assert texts[1] == "{v0}" and texts[-1] == "a solution exists."


def test_source_title_can_end_with_one_centered_word():
    def row(text, box, font="Roman"):
        return dict(spans=[dict(size=16, font=font, text=text)], bbox=box)

    first = row("A new estimate of the magnetic", (90, 80, 510, 96))
    last = row("Field", (276, 109, 324, 125))
    detections = [
        SimpleNamespace(class_name="title", bounds=(89, 700, 511, 721)),
        SimpleNamespace(class_name="title", bounds=(274, 670, 326, 695)),
    ]

    def combine(rows, boxes):
        return list(_centered_title_endings(rows, boxes, 800, 1, 1))

    assert combine([first, last], detections) == [
        ("source_heading", (90, 80, 510, 125))
    ]
    assert not combine([first, last], detections[:1])
    assert not combine([first, row("Miller", last["bbox"], "Italic")], detections)
    assert not combine([first, row("Field", (90, 109, 140, 125))], detections)


def test_console_blocks_are_not_split_into_translatable_english():
    assert _r_console_listing(
        '> data("test")\n> fit <- lm(y ~ x + z, data = d)\n> plot(fit)'
    )
    assert _r_console_listing("> fit <-\nmodel(x,\ndata = my.data)\n> print(fit)")
    assert _r_console_listing("> y <- c(1,\n+\n2)\n> summary(y)")
    assert not _r_console_listing("> x + 2 > 7\n> from the figure")
    assert not _r_console_listing("> plot(x)\nThen repeat the analysis.")
    assert _r_numeric_output("[1] 2.0e-03 1.1e-03")
    assert _r_numeric_output("a b\n[1,] 3.1 4\n[2,] 7 8\n")
    assert not _r_numeric_output("a b\n[1,] 3.1 4\n[3,] 7 8\n")
    assert not _r_numeric_output("[1] This is a paper title.")
