"""Regressions derived from real documents, with self-contained test inputs."""

from types import SimpleNamespace

import pymupdf
import pytest
from test_codex_formula_context import translator_stub

from pdf2zh.code_blocks import source_listing_rects
from pdf2zh.converter import (
    _abandoned_reference_entries,
    _algorithm_call_prose,
    _author_notes,
    _collect_reference_title_italic_runs,
    _formula_horizontal_geometry,
    _italic_prose_blocks,
    _join_reference_title_styles,
    _publisher_body_fonts,
    _recover_detector_boundary_text,
    _reordered_equation_chars,
    _release_formula_prose_suffixes,
    _release_inline_prose_closers,
    _release_reference_number_labels,
    _release_standalone_italic_headings,
    _should_extend_formula_run,
    _shallow_subscript_chars,
    _table_description_columns,
    _table_line_cells,
    _split_parenthetical_variable_definitions,
)
from pdf2zh.identity_layout import front_matter_rows, table_author_cells
from pdf2zh.reading_flow import (
    FlowSegment,
    SegmentRef,
    detect_cross_page_edge,
    detect_reference_continuation,
)
from pdf2zh.source_segmentation import scientific_sentence_parts
from pdf2zh.source_spelling import SourceSpellingIndex
from pdf2zh.translation_policy import (
    ROLE_PRESERVE,
    ROLE_TRANSLATE,
    DocumentTranslationPolicy,
    SourceSegment,
    is_correspondence_names,
    is_table_function_call,
)
from pdf2zh.translation_quality import (
    has_suspicious_english_residue,
    is_assay_measurement_label,
    is_scientific_data_cell,
    normalize_scientific_cross_reference_placement,
)


def test_regular_publisher_text_not_mistaken_for_equations():
    def glyphs(name, text):
        return [SimpleNamespace(fontname=name, get_text=lambda x=x: x) for x in text]

    prose = "We measured the response of the circuit and compared this result with the preceding experiment."
    candidates = (
        glyphs("ABCDEF+AdvP6975", prose)
        + glyphs("ABCDEF+AdvP4C4E74", prose)
        + glyphs("AdvPSMP13", prose)
        + glyphs("AdvP6976", "sin(x) = cos(y)" * 20)
    )
    assert _publisher_body_fonts(candidates) == {"AdvP6975"}


@pytest.mark.parametrize("learned", [True, False])
def test_journal_year_does_not_swallow_next_raised_label_in_body_font(learned):
    def glyph(value, x, y, size):
        return SimpleNamespace(
            get_text=lambda: value,
            fontname="ABCDEF+AdvP6975",
            x0=x,
            y0=y,
            size=size,
            matrix=(1, 0, 0, 1, x, y),
        )

    year = "1991,743–746."
    run = [glyph(ch, 60 + i * 4, 620, 8) for i, ch in enumerate(year)]
    run += [glyph(ch, 50 + i * 3, 613, 5.7) for i, ch in enumerate("10")]
    segment = "9W. Johnson and B. Taylor, Phys. Rev. A {v0}A. White, Phys. Lett. 61, 815 (2008)."
    segments = [segment]
    formulas = [run]
    paragraph = SimpleNamespace(x0=50, size=8, layout_class=2, region_kind="plain text")
    _release_reference_number_labels(
        segments,
        formulas,
        [[]],
        [0],
        [paragraph],
        [[]],
        {"AdvP6975"} if learned else set(),
    )
    assert ("{v0} 10A. White" in segments[0]) is learned
    assert "".join(c.get_text() for c in formulas[0]) == year + (
        "" if learned else "10"
    )


@pytest.mark.parametrize(
    "abbreviation", ["IEEE Microw. Wirel. Compon. Lett.", "J. Electrochem. Soc."]
)
def test_journal_abbreviation_has_no_embedded_title(abbreviation):
    translator = translator_stub()
    context = {"{v1}": "11,59(2001)."}
    entry = "12Y. Kim, A. Jones, and Y.-K. Smith, " + abbreviation + " {v1}"
    assert translator._reference_metadata_tail_is_safe(
        abbreviation + " {v1}", formula_context=context, require_complete=True
    )
    assert not translator._structured_reference_title_spans(
        entry, formula_context=context
    )
    with_title = entry.replace(abbreviation, "A compact waveguide. " + abbreviation)
    assert translator._structured_reference_title_spans(
        with_title, formula_context=context
    ) == ("A compact waveguide",)


def test_publisher_coded_book_requires_a_complete_imprint():
    from test_cm_prose_and_region_recovery import run
    from test_italic_translation import paragraph

    p = paragraph(region_kind="plain text")
    p.size = 8
    title = "Coplanar Waveguide Circuits"
    runs = [
        run(title, x=20, y=100, size=8, font="AdvP696A"),
        run(")", x=180, y=100, size=8, font="AdvP6975"),
    ]
    for chars in runs:
        for char in chars:
            char._pdf2zh_layout_class = 3
    source = "7R. N. Jones, {v0} (Wiley, 2004{v1}, Vol. 165."
    assert _collect_reference_title_italic_runs(runs, [0, 0], [p], [source]) == {
        0: title
    }
    for unconfirmed in [source.replace("Wiley", "IEEE"), source.replace("v1", "v9")]:
        assert not _collect_reference_title_italic_runs(
            runs, [0, 0], [p], [unconfirmed]
        )


def test_symbol_inside_author_year_title_is_not_the_journal():
    tr = translator_stub()
    title = "Direct calculation of {v1} interaction rates in multimode circuits"
    entry = "[49] Solgun F and Srinivasan S 2022 " + title + " {v2}. {v3}"
    ctx = {"{v1}": "ZZ", "{v2}": "Phys", "{v3}": "Rev.Appl.18044025"}
    assert tr._structured_reference_title_spans(entry, formula_context=ctx) == (title,)
    assert tr._reference_title_boundary_is_safe(entry, title, formula_context=ctx)
    assert not tr._reference_title_boundary_is_safe(
        entry, "Direct calculation of", formula_context=ctx
    )


def test_short_top_line_can_finish_a_cross_page_word_only_with_evidence():
    from dataclasses import replace

    tail = FlowSegment(
        SegmentRef(3, 9),
        "where {v0} is a unitary operator and {v1} an arbitrary op-",
        317,
        562,
        112,
        124,
        10,
        612,
        792,
    )
    head = FlowSegment(
        SegmentRef(4, 1),
        "erator, it is easy to show that",
        54,
        183,
        730,
        740,
        10,
        612,
        792,
    )
    edge = detect_cross_page_edge([tail], [head])
    assert edge is not None and edge.join_mode == "line_hyphen_candidate"
    no_proof = replace(tail, text=tail.text.replace("operator", "matrix"))
    assert detect_cross_page_edge([no_proof], [head]) is None
    assert detect_cross_page_edge([tail], [replace(head, y1=540, y0=530)]) is None


def test_math_and_badges_do_not_absorb_the_email_label():
    from test_cm_prose_and_region_recovery import run

    icon, letter = run("✉e")
    assert not _should_extend_formula_run([icon], letter)
    tr = translator_stub()
    assert tr._validate_formula_translation("{v2}e-mail:", "{v2}电子邮箱：")
    assert not tr._validate_formula_translation("{v2}e-mail:", "电子邮箱：")
    assert not tr._validate_formula_translation("{v2}e-x", "{v2}-x")
    assert tr._accepted_translation("{v2}e-mail:", "{v2}e-邮箱：") == "{v2}电子邮箱："
    assert is_correspondence_names("Alex Brown, Mary A. Jones.  ")
    assert not is_correspondence_names("Field Strength, Phase Response.")
    assert not is_correspondence_names("Alex Brown, Mary A. Jones. Received in July.")


def test_funding_note_does_not_change_mail_or_license_notice():
    from test_cm_prose_and_region_recovery import run

    rows = [
        run("https://doi.org/10.0000/example", y=177),
        run("Funding: The first author was supported by", y=167),
        run("the research council under grant X-36101.", y=157),
        run("Email: author@example.org", y=147),
        run("These two authors contributed equally to this work", y=137),
        run("Copyright belongs to the authors.", y=127),
    ]
    assert list(_author_notes(rows, 800)) == [rows[1] + rows[2], rows[4]]
    assert list(_author_notes(rows[:2] + rows[3:4], 800)) == []


@pytest.mark.parametrize("label", ["Figure 2. ", "Abstract: ", "Table S1. "])
def test_whole_italic_captions_are_prose_but_subscripts_stay_protected(label):
    import numpy as np
    from test_cm_prose_and_region_recovery import run

    body = run(
        label + "The signal is sampled with a digital filter.", font="Arial-ItalicMT"
    )
    sub = run("S", x=225, y=98, font="Arial-ItalicMT", size=5)
    grid = np.full((800, 600), 2)
    selected = _italic_prose_blocks(body + sub, grid, {2: "figure_caption"})
    assert selected == {id(c) for c in body}
    assert not _italic_prose_blocks(body + sub, grid, {2: "figure"})
    assert not _italic_prose_blocks(body[-16:], grid, {2: "plain text"})


def test_aligned_group_column_stays_separate_from_a_long_chemical_name():
    from test_cm_prose_and_region_recovery import run

    rows = []
    for n, name in enumerate(["Water", "Ethanol", "Methanol", "Dimethoxyethane"]):
        y = 700 - n * 12
        rows.append(
            run(name, x=40, y=y)
            + run("CH3", x=100, y=y)
            + run("49.45", x=145, y=y)
            + run("71.84", x=195, y=y)
        )
    assert len(_table_line_cells(rows[-1])) == 3
    assert _table_description_columns(rows[:2]) == ()
    anchors = _table_description_columns(rows)
    assert anchors == (100,)
    cells = _table_line_cells(rows[-1], anchors)
    assert ["".join(ch.get_text() for ch in cell) for cell in cells] == [
        "Dimethoxyethane",
        "CH3",
        "49.45",
        "71.84",
    ]


def test_one_word_qualifier_leaves_the_closing_parenthesis_outside_equation():
    from test_cm_prose_and_region_recovery import run

    paragraph = SimpleNamespace(region_kind="plain text")
    texts = ["We count errors (stabilizer{v0} and report their covariance."]
    formulas = [run("=−1)")]
    _release_inline_prose_closers(texts, formulas, [0], [paragraph], [[]])
    assert "stabilizer{v0})" in texts[0]
    assert "".join(c.get_text() for c in formulas[0]) == "=−1"
    unchanged = ["The result is f(x{v0} here."]
    _release_inline_prose_closers(unchanged, [run("=−1)")], [0], [paragraph], [[]])
    assert unchanged == ["The result is f(x{v0} here."]


def test_overlapping_pdf_spaces_do_not_split_a_heading_at_the_edge():
    import numpy as np
    from test_cm_prose_and_region_recovery import run

    chars = run("xy", x=98, y=700, size=10) + run("QED", x=20, y=689, size=10)
    chars[1].x0 -= 1
    for char in chars[:2]:
        char.get_text = lambda: " "
    grid = np.ones((800, 600))
    grid[685:710, :100] = 3
    for kind in ("plain text", "title", "figure"):
        mapping = _recover_detector_boundary_text(
            chars, grid, {3: kind}, set(), lambda font, text: False
        )
        assert (mapping.get(id(chars[1])) == 3) == (kind != "figure")


def test_one_line_keyword_list_is_recovered_including_clipped_words():
    from pdf2zh.high_level import _recover_source_text_rows

    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text(
            (45, 120),
            "Keywords: transmon, superconducting qubit, design, gate fidelity",
            fontsize=9,
        )
        page.insert_text((45, 145), "Some text, not, a keyword, list.", fontsize=9)
        (row,) = _recover_source_text_rows([], page, 842, 595)
        assert row.class_name == "publisher_text"
        assert row.bounds[0] < 45 and row.bounds[2] > 252


def test_compact_roman_subscript_keeps_its_source_glyphs():
    from test_cm_prose_and_region_recovery import run

    base = run("V", x=30, y=100, font="ArialMT", size=9.75)
    suffix = run("OC", x=34.5, y=98.5, font="ArialMT", size=8.25)
    capitals = run("OC", x=34.5, y=100, font="ArialMT", size=8.25)
    assert _shallow_subscript_chars(base + suffix) == {id(c) for c in base + suffix}
    assert not _shallow_subscript_chars(base + capitals)
    assert not _shallow_subscript_chars(run("V", x=10, y=100, size=9.75) + suffix)
    tr = translator_stub()
    assert (
        tr._accepted_translation("where VOC is the amplitude.", "其中，Vₒ꜀是振幅。")
        is None
    )
    assert tr._accepted_translation(
        "where {v1} is the amplitude.", "其中，{v1}是振幅。"
    )


def test_zero_width_ff_ligature_does_not_disappear_from_formula_width():
    from test_cm_prose_and_region_recovery import run

    chars = run("ge", x=10, size=10)
    end = chars[-1].x1
    chars.append(SimpleNamespace(x0=end, x1=end, size=7, get_text=lambda: "ff"))
    origin, width = _formula_horizontal_geometry(chars)
    assert origin == 10 and width >= end - origin + 4
    chars[-1].get_text = lambda: "´"
    assert _formula_horizontal_geometry(chars) == (10, end - 10)


def test_out_of_order_inline_arithmetic_keeps_all_scripts_and_closers():
    from test_cm_prose_and_region_recovery import run

    formula = (
        run("ε")
        + run("p", x=80)
        + run("=0.5(1−(1−2))", x=27)
        + run("LN", x=100, y=102, size=6)
        + run("1/3", x=86, y=102, size=6)
    )
    assert _reordered_equation_chars(formula) == {id(c) for c in formula}
    assert not _reordered_equation_chars(run("εp=0.5(1−(1−2))LN1/3"))
    assert not _reordered_equation_chars(formula + run("words"))


def test_postal_addresses_keep_wrapped_lines_out_of_adjacent_organizations():
    def line(text, top, label=None):
        spans = [{"text": text, "size": 9.5, "font": "Times-Italic"}]
        if label is not None:
            spans.insert(0, {"text": str(label), "font": "Times", "size": 5.7})
        return {"spans": spans, "bbox": (90, top, 460, top + 10)}

    offices = [
        line("First Research Center, Cambridge,", 110, 1),
        line("MA 02139, USA", 121),
        line("Second Institute, CH-8093 Zurich, Switzerland", 133, 2),
    ]
    date = line("(Received 4 April 2025; published 25 June 2025)", 152)
    header = line("PHYSICAL REVIEW B 84, 184515 (2011)", 32)
    blocks = [{"lines": [header]}, {"lines": offices}, {"lines": [date]}]
    assert list(front_matter_rows(blocks, 800)) == [
        ("publisher_identity", header["bbox"]),
        ("publication_dates", date["bbox"]),
        ("postal_affiliation", (90, 110, 460, 131)),
        ("postal_affiliation", (90, 133, 460, 143)),
    ]
    assert not list(front_matter_rows([blocks[1]], 800))
    offices[2]["spans"][0]["text"] = "7"
    assert len(list(front_matter_rows(blocks, 800))) == 2


def test_locked_formula_retry_uses_each_columns_local_identifiers_and_cache():
    tr = translator_stub()
    tr.batch_output_schema = {"type": "object"}
    sources = [
        "We define the operator {v1} for a system with Hamiltonian {v2}, and its",
        "symmetry is characterized by {v1}.",
    ]
    swapped = ["先给定哈密顿量{v2}再定义算符{v1}，其", "对称性由{v1}表征。"]
    gaps = ["我们定义算符", "，系统的哈密顿量为", "，其", "对称性由", "表征。"]
    tr._run_continuation_request = lambda *args, **kwargs: swapped
    calls = []

    def reply(prompt, *_):
        calls.append(prompt)
        return gaps

    tr._execute_codex_request = reply
    expected = ["我们定义算符{v1}，系统的哈密顿量为{v2}，其", "对称性由{v1}表征。"]
    for _ in range(2):
        assert (
            tr.translate_continuation_fragments(sources, join_kind="column:normal")
            == expected
        )
    assert len(calls) == 1
    for broken in [gaps[:-1], [*gaps[:2], "{v1}", *gaps[3:]], ["...", *gaps[1:]]]:
        tr._execute_codex_request = lambda *args: broken
        assert (
            tr.translate_continuation_fragments(
                sources, join_kind="column:normal", ignore_cache=True
            )
            is None
        )


@pytest.mark.parametrize(
    "title",
    [
        "2.15. Western blotting",
        "2.13. NAE1 overexpression experiment",
        "3.4. A method with GC (Test) data",
        "2.3. CCK-8 assay",
    ],
)
def test_numbered_italic_subsection_can_have_a_wider_gap_after_the_label(title):
    from test_cm_prose_and_region_recovery import run

    label, words = title.split(" ", 1)
    chars = run(label, font="CharisSIL-Italic")
    chars += run(words, x=chars[-1].x1 + 5.1, font="CharisSIL-Italic")
    for ch in chars:
        ch._pdf2zh_layout_class = 5
    for kind in ("title", "plain text"):
        p = SimpleNamespace(region_kind=kind, size=8, brk=False)
        texts = ["{v0}"]
        _release_standalone_italic_headings(texts, [chars], [0], [p])
        assert texts == ([title] if kind == "title" else ["{v0}"])


def test_edited_book_in_abandoned_region_retains_its_title():
    from test_cm_prose_and_region_recovery import run

    lines = [
        run("[6] K. Jones, in Advances in Condensed Matter,", x=50, y=150),
        run("edited by L. D. Smith (Taylor, London, 2009).", x=60, y=140),
    ]
    assert _abandoned_reference_entries(lines) == [lines[0] + lines[1]]
    assert not _abandoned_reference_entries(lines[:1])


def test_algorithm_recovers_words_on_both_sides_of_an_immutable_function_call():
    from test_cm_prose_and_region_recovery import run

    command = run("Run mirror descent", x=20)
    proc = run("mirror", x=100, font="CMTT10")
    args = run("(x)", x=proc[-1].x1, font="CMMI10")
    condition = run("until it finds an", x=155)
    assert _algorithm_call_prose(command + proc + args + condition) == (
        command,
        condition,
    )
    assert not _algorithm_call_prose(command + proc + args)


def test_spectrum_note_can_wrap_without_editing_shifts():
    from test_cm_prose_and_region_recovery import run

    p = SimpleNamespace(region_kind="plain text")
    source = ["2.54 - 2.63 (4H, m, {v0} {v1}, 7.46 - 7.53 (4H, m)"]
    runs = [
        run("partially", font="Times-Italic"),
        run("obscured by DMSO peak)", font="Times-Italic"),
    ]
    _release_formula_prose_suffixes(source, runs, [0, 0], [p], [[]])
    assert source == [
        "2.54 - 2.63 (4H, m, partially obscured by DMSO peak), 7.46 - 7.53 (4H, m)"
    ]


def test_continued_bibliography_certifies_titles_only_with_complete_fields():
    tr = translator_stub()
    first = "A new analytical method"
    second = "Assessing the full reference"
    entry = (
        f"Clark, J. A.; White, B. J {first}. J. Phys. 2008, 18 (4), 1274{{v0}} "
        f"(c) Green, B.; Jones, L. {second}. PLoS ONE 2010, 5 (9), e12913."
    )
    context = {"{v0}": "−1279."}
    assert tr._structured_reference_title_spans(entry, formula_context=context) == (
        first,
        second,
    )
    assert not tr._reference_title_boundary_is_safe(
        entry, "J. Phys.", formula_context=context
    )
    assert not tr._reference_title_boundary_is_safe(
        entry, "A new analytical", formula_context=context
    )
    assert not tr._catalogue_title_spans(entry.split(" J. Phys.")[0], context)
    assert tr._catalogue_title_spans(
        "3. MAX1234 data sheet, Example Products, Inc.", {}
    ) == ("data sheet",)
    assert not tr._catalogue_title_spans("3. Blank data sheet, missing title.", {})


def test_translated_eponym_preserves_surnames_and_requires_the_noun():
    tr = translator_stub()
    title = "Schrieffer–Wolff transformation for quantum many-body systems"
    assert not tr._reference_title_has_unsafe_residue(
        title, "量子多体系统的 Schrieffer–Wolff 变换"
    )
    assert tr._reference_title_has_unsafe_residue(title, title)


def test_variable_before_a_display_is_the_iterate_not_its_condition():
    tr = translator_stub()
    src = "iterate {v39} satisfying"
    assert tr._accepted_translation(src, "迭代满足{v39}的") is None
    assert tr._accepted_translation(src, "迭代满足条件的{v39}") is None
    assert tr._accepted_translation(src, "满足下列条件的迭代点{v39}")


def test_cross_column_code_without_a_monospace_font():
    with pymupdf.open() as doc:
        page = doc.new_page(width=640, height=800)
        page.insert_text((32, 75), "The following code illustrates the algorithm.")
        page.insert_text(
            (32, 710), "model = lib.Stack(\nlib.Layer(x, y),\nlib.Scale(),"
        )
        page.insert_text((330, 80), "lib.Activation(),\nlib.Output(4),\n)")
        page.insert_text((330, 174), "We measured the error after training.")
        rects = source_listing_rects(page)
        assert len(rects) == 2
        assert not any(y0 < 800 - 174 < y1 for _, y0, _, y1 in rects)


def test_prose_with_a_code_example_is_not_a_listing():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((35, 100), "Test set\nx = f(x)\ny = g(x)\nz = h(x)")
        assert not source_listing_rects(page)


def test_only_validated_stoichiometry_can_use_the_formula_route():
    policy = DocumentTranslationPolicy()
    source = SourceSegment(1, "(Cs{v0}.", region_kind="plain text")
    for formula, result in [
        ("3Bi2I9)1-x(Cs3Bi2Br9)x", ROLE_PRESERVE),
        ("3Bi2I9) with zero band gap", ROLE_TRANSLATE),
        ("3Bi2I9)1-x(Cs3Bi2Br9", ROLE_TRANSLATE),
        ("", ROLE_TRANSLATE),
    ]:
        assert policy.plan_segment(source, [formula]).parts[0].role == result


@pytest.mark.parametrize(
    "text,hidden",
    [("ellipj({v0}", "x,y)"), ("lpmv(2{v0}", ",x,y)"), ("other(2, x, y)", "")],
)
def test_table_function_names_are_identifiers_only_in_complete_calls(text, hidden):
    assert is_table_function_call(text, [hidden])
    assert not is_table_function_call(text + " is the integral", [hidden])
    assert not is_table_function_call("integral({v0}", ["over x and y)"])
    policy = DocumentTranslationPolicy()
    for role, expected in [
        ("table_cell", ROLE_PRESERVE),
        ("plain text", ROLE_TRANSLATE),
    ]:
        segment = SourceSegment(0, text, region_kind=role)
        assert policy.plan_segment(segment, [hidden]).parts[0].role == expected


def test_table_names_require_repeated_rows_next_to_years_and_citations():
    def row(x, y, kind="table_cell"):
        return SimpleNamespace(region_kind=kind, x0=x, x1=x + 70, y0=y, size=10)

    texts = [
        "Lead Author",
        "Smith",
        "{v0}",
        "Jones",
        "{v1}",
        "Adams",
        "{v2}",
        "Discussion",
    ]
    rows = [
        row(120, 550),
        row(120, 530),
        row(200, 530, ""),
        row(120, 510),
        row(200, 510, ""),
        row(120, 490),
        row(200, 490, ""),
        row(10, 485),
    ]
    assert table_author_cells(texts, rows, ["2005[1]", "2006[2]", "2007[3]"]) == {
        1,
        3,
        5,
    }
    assert not table_author_cells(texts, rows, ["2005", "2006", "2007"])


def test_only_complete_initialled_correspondence_names_are_preserved():
    assert is_correspondence_names("T. Smith or R. W. Jones.")
    assert is_correspondence_names("[[PDF2ZH_FLOW_17]] (A. Smith).")
    assert not is_correspondence_names("Contact T. Smith or R. W. Jones.")
    assert not is_correspondence_names("Flux Noise or Quantum Error.")


def test_initials_do_not_split_a_contributor_statement():
    s = "A.V. and J.HE. designed the project. D.J., C.F.C., and A.V. took measurements."
    assert len(scientific_sentence_parts(s)) == 2
    assert not has_suspicious_english_residue(
        s, "A.V.和J.HE.设计了项目。D.J.、C.F.C.和A.V.进行了测量。"
    )
    assert has_suspicious_english_residue(s, s)


def test_source_evidence_is_required_for_a_quoted_product():
    names = SourceSpellingIndex.from_lines(["The design uses KeyCircuits [23]."])
    assert names.identifies_quoted_product("[23] A. Smith, “Keycircuits” (2021),.")
    assert not names.identifies_quoted_product("[24] A. Smith, “Keycircuits” (2021).")
    assert not names.identifies_quoted_product(
        "[23] A. Smith, “Superconductivity” (2021)."
    )


@pytest.mark.parametrize(
    "text",
    [
        "Transmon 10–30 50–100",
        "Fluxonium 1–10",
        "0{v6}atan(0{v7} 0{v8}",
        "{v46} Hz.",
        "MHz)",
        "MeOH (0.1% DEA);",
        "BLM ADP Glo IC{v18} [{v19}",
        "Pauli-{v38}",
        "Hadamard ({v42}",
        "(CNOT)",
    ],
)
def test_structured_table_labels_never_authorize_extra_words(text):
    t = translator_stub()
    assert t._is_passthrough_text(text)
    assert not t._is_passthrough_text(text + " shows a measured increase.")


def test_serial_list_keeps_all_codes_and_labels_in_place():
    data = "A1: 5’-ABCDEFGHIJKLM-3’; A2: 5’-XYZXYZXYZXYZ-3’."
    assert is_scientific_data_cell(data)
    assert not is_scientific_data_cell(data + " Controls are shown in the plot.")
    assert translator_stub()._accepted_translation(data, data[:-4] + "Q-3’.") is None
    assert not is_assay_measurement_label("ADP Glo inhibition was measured")


def test_split_author_abbreviation_cannot_become_a_title_prefix():
    t = translator_stub()
    entry = "3. Smith, J. et{v1}. A complete work on spectra. {v2}. 3, 696–699 (2007)."
    context = {"{v1}": "al", "{v2}": "Nat.Phys"}
    assert t._structured_reference_title_spans(entry, formula_context=context) == (
        "A complete work on spectra",
    )
    assert t._reference_title_boundary_is_safe(
        entry, "A complete work on spectra", formula_context=context
    )


def test_signed_conference_suffix_and_date_stay_outside_title():
    t = translator_stub()
    title = "Locating and editing factual associations in gpt"
    entry = f"[3] Henry Smith and Laura Green. {title}. {{v1}}, 2022."
    context = {"{v1}": "AdvancesinNeuralInformationProcessingSystems,35:17359–17372"}
    assert t._structured_reference_title_spans(entry, formula_context=context) == (
        title,
    )
    assert not t._reference_title_has_unsafe_residue(
        title, "在 gpt 中定位和编辑事实关联"
    )
    assert t._reference_title_has_unsafe_residue(title, title)


def test_source_anchored_product_and_acronym_do_not_hide_title_residue():
    t = translator_stub()
    title = "QuantumPro: an integrated workflow for simulation using pathwave advanced design system (ADS)"
    assert not t._reference_title_has_unsafe_residue(
        title,
        "QuantumPro：使用 pathwave advanced design system (ADS) 进行仿真的集成工作流程",
    )
    assert t._reference_title_has_unsafe_residue(
        title,
        "QuantumPro：an integrated workflow for simulation using pathwave advanced design system (ADS)",
    )


@pytest.mark.parametrize("symbol", ["Cs2SnI6", "Sn–Ge", "Ge/Si", "Cs3Bi2I9{v17}xBrx"])
def test_chemical_title_keeps_the_identical_element_and_occupancy(symbol):
    t = translator_stub()
    title = f"Efficient solar cells made from {symbol}"
    translation = f"用{symbol}制备的高效太阳能电池"
    assert not t._reference_title_has_unsafe_residue(title, translation)
    assert t._reference_title_has_unsafe_residue(
        title, translation.replace(symbol, "PbI2")
    )
    assert t._reference_title_has_unsafe_residue(title, title)


def test_italic_edition_suffix_is_metadata_and_volume_subtitle_is_translated():
    def styled(number, label):
        return f"[[PDF2ZH_ITALIC_{number}_BEGIN]]{label}[[PDF2ZH_ITALIC_{number}_END]]"

    entry = (
        "[1] J. Smith, " + styled(1, "Quantum Mechanics, 3rd") + " ed. (Wiley, 1997)."
    )
    assert _join_reference_title_styles(entry).endswith(
        styled(1, "Quantum Mechanics") + ", 3rd ed. (Wiley, 1997)."
    )
    title = (
        styled(3, "Field Theory")
        + ", "
        + styled(5, "Volume 1: Foun-")
        + styled(7, "dations")
    )
    assert _join_reference_title_styles(title) == styled(
        3, "Field Theory, Volume 1: Foundations"
    )


def test_caption_reference_does_not_swallow_the_next_item():
    text = "(a) the first pulse as in Fig. 1(g), (b) a second pulse."
    translated = "(a) 第一个脉冲如图1(g)所示；(b) 第二个脉冲。"
    check = normalize_scientific_cross_reference_placement
    assert check(text, translated) == translated
    assert check(text, translated.replace("1(g)", "1(d)")) is None
    assert check("Figs. 1(a) and (b) show the result.", "结果见图1(a)。") is None


def test_hanging_reference_head_needs_an_immediately_following_number():
    def item(page, idx, text, x, right, bottom, formula):
        return FlowSegment(
            SegmentRef(page, idx),
            text,
            x,
            right,
            bottom,
            bottom + 12,
            12,
            612,
            792,
            formula_texts=(formula,),
        )

    tail = item(1, 0, "9. Smith, G. {v0}. Charge transport in", 72, 536, 93, "etal")
    head = item(
        2, 0, "layered materials. {v0}.", 92, 395, 708, "Science342,344–347(2013)"
    )
    following = item(
        2, 1, "10. Jones, J. A separate work. Nature 8, 1 (2015).", 72, 531, 680, ""
    )
    joint = detect_reference_continuation(
        [tail], [head, following], allow_formulas=True
    )
    assert joint and joint.reference_number == 9
    assert detect_reference_continuation([tail], [head], allow_formulas=True) is None


def test_formula_definition_keeps_variables_but_exposes_explanation_bracket():
    def glyph(char):
        return SimpleNamespace(
            get_text=lambda: char,
            fontname="Times-Roman",
            y0=20,
            matrix=(1, 0, 0, 1, 0, 0),
        )

    segments = ["Order {v0} 1 for the linear case{v1}."]
    runs = [[glyph(c) for c in "k(k="], [glyph(")")]]
    rules, offsets, owners, chars = [[], []], [0, 0], [0, 0], [[]]
    _split_parenthetical_variable_definitions(
        segments, runs, rules, offsets, owners, [SimpleNamespace(layout_class=3)], chars
    )
    assert segments == ["Order {v0} ({v2} 1 for the linear case{v1}."]
    assert ["".join(c.get_text() for c in run) for run in runs] == ["k", ")", "k="]
    assert len(owners) == len(offsets) == len(rules) == len(runs)


def test_italic_journal_is_not_itself_the_work_title():
    t = translator_stub()
    title = "Methods for Correcting Quantum Errors"
    venue = "[[PDF2ZH_ITALIC_4_BEGIN]]Phys. Rev. Lett[[PDF2ZH_ITALIC_4_END]]"
    entry = f"89. Smith, J. & Lane, D. {title}. {venue}. 94, 180501 (2005)."
    assert t._styled_reference_title_spans(entry) == ()
    assert t._structured_reference_title_spans(
        entry, formula_context={"{v4}": "Phys. Rev. Lett"}
    ) == (title,)
    assert not t._reference_title_boundary_is_safe(entry, "Phys. Rev. Lett")
    assert t._reference_title_boundary_is_safe(entry, title)


def test_inner_quotation_is_not_a_title():
    t = translator_stub()
    title = "Optical “switching” and dynamic response"
    entry = f"5. Gray, D. {title}. {{v1}} {{v2}}. 123, 12 (2017)."
    assert not t._quoted_reference_title_spans(entry)
    context = {"{v1}": "Appl. Phys. B Lasers", "{v2}": "Opt"}
    assert t._structured_reference_title_spans(entry, formula_context=context) == (
        title,
    )
    assert not t._reference_title_boundary_is_safe(
        entry, "switching", formula_context=context
    )


@pytest.mark.parametrize(
    "text", ["model.train(dataset)", "model.plot()", "lib.fn(i,j,fun)"]
)
def test_method_column_retains_calls_but_its_explanation_is_translated(text):
    assert is_table_function_call(text, [])
    assert not is_table_function_call(text + " trains a model", [])
    assert not is_table_function_call("model.train(the full dataset)", [])


def test_repeated_acronym_does_not_count_as_a_new_standalone_variable():
    t = translator_stub()
    context = [{"placeholder": "{v1}", "unicode_formula": "B"}]
    source = "Standard RB and its variant are offset by {v1}."
    assert t._validate_contextual_translation(
        source, "标准 RB 和交错 RB 的偏移为{v1}。", context
    )
    assert not t._validate_contextual_translation(
        source, "标准 RB 的偏移为B{v1}。", context
    )
    assert not t._validate_contextual_translation(
        source, "标准 RB 的偏移为AB{v1}。", context
    )


def test_conference_pages_never_enter_the_reference_title():
    t = translator_stub()
    title = "A new approach to network analysis"
    entry = (
        f"[6] Adam Smith. {title}. In {{v1}}, {{v2}} {{v3}}, pages 20–42. IEEE, 2023."
    )
    context = {
        "{v1}": "2023IEEEInternationalConferenceonData",
        "{v2}": "Signals",
        "{v3}": "Processing",
    }
    assert t._structured_reference_title_spans(entry, formula_context=context) == (
        title,
    )
    assert not t._reference_title_boundary_is_safe(
        entry, title + ". In {v1}", formula_context=context
    )


def test_title_with_series_and_journal_continuations():
    t = translator_stub()
    for source in (
        "Lett. 93, 020502 (2004).",
        "[[PDF2ZH_FLOW_7]], Sci. Adv. 6, eaay3050 (2020).",
    ):
        assert t._is_passthrough_text(source)
        assert not t._is_passthrough_text("See the data in " + source)
    title = "Atomic control and measurement"
    for metadata in (
        "Phys. Rev. A 8, 100 (2002).",
        "Proc. Jpn. Acad., Ser. B 86, 275 (2010).",
    ):
        entry = f"14J.-S. Jones, {title}, {metadata}"
        assert t._structured_reference_title_spans(entry) == (title,)


def test_author_year_qualifiers_alone_cannot_exempt_title_prose():
    t = translator_stub()
    source = "1. Young, S. {v2}. [[PDF2ZH_FLOW_8]]"
    assert t.translate_batch_with_formula_contexts([source], [{"{v2}": "etal"}]) == [
        source
    ]
    assert not t._is_passthrough_text("A new work on imaging. [[PDF2ZH_FLOW_8]]")


def test_acronyms_and_named_methods_still_require_ordinary_title_words():
    t = translator_stub()
    title = "Measurement-induced transmon ionization"
    assert not t._reference_title_has_unsafe_residue(title, "测量诱导的 transmon 电离")
    assert t._reference_title_has_unsafe_residue(
        title, "测量诱导的 transmon ionization"
    )
    names = "Young{v1}Smith{v2}Harris"
    title = "Modified " + names + " sequence for imaging"
    assert not t._reference_title_has_unsafe_residue(
        title, "用于成像的改进型" + names + "序列"
    )
    assert not t._validate_formula_translation(
        title, "用于成像的Young{v2}Smith{v1}Harris序列"
    )
