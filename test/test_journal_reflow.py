"""Controls for cross-disciplinary page reflow and bibliography parsing."""

from types import SimpleNamespace

import numpy as np
import pytest

from test_cm_prose_and_region_recovery import run
from pdf2zh.code_blocks import _structured_listing
from pdf2zh.converter import _join_wrapped_cell_text, _release_runin_labels
from pdf2zh.journal_references import (
    boxed_date_title,
    comma_date_titles,
    is_titleless_numbered_column,
    journal_work_title,
    mixed_author_date_titles,
    styled_publication_records,
)
from pdf2zh.scanned_pdf import recover_scan_word_edges
from pdf2zh.source_font import publisher_ligature
from pdf2zh.source_spelling import SourceSpellingIndex
from pdf2zh.translation_policy import (
    DocumentTranslationPolicy,
    ROLE_PRESERVE,
    ROLE_TRANSLATE,
    SourceSegment,
    find_reference_markers,
)
from pdf2zh.translation_quality import mask_reference_formulas
from pdf2zh.translator import CodexTranslator


def test_surname_first_report_needs_a_complete_tail_and_several_physical_rows():
    body = [
        "Brown, I., 2019. Testing the source. Energy 12 (4), 475e479.",
        "Lee, C., Huang, V., 2020. City and river. Oslo Press, Oslo.",
        "Richards, C., 2009b. City systems. In: Meeting report, pp. 101–127.",
    ]
    references = " ".join(body)
    breaks = [len(" ".join(body[:i])) for i in (1, 2)]
    spans = comma_date_titles(references, breaks)
    assert [references[l:r] for _, l, r in spans] == [
        "Testing the source",
        "City and river",
        "City systems",
    ]
    assert not comma_date_titles(references, [])
    assert not comma_date_titles(references + " The book continues.", breaks)


def test_titleless_numbered_list_requires_every_entry_to_be_metadata():
    citations = [
        "1 A. Lee and Q. Huang, Nat. Chem., 2021, 12, 112–121.",
        "2 X.-y. Liu and J. A. Jones, Chem. Sci., 2022, 5, 98– 112.",
        "3 J. Snow, Water, 2014, 17, eab7221.",
    ]
    text = " ".join(citations)
    assert is_titleless_numbered_column(text)
    assert not is_titleless_numbered_column(text.replace("2 X.", "4 X."))
    assert not is_titleless_numbered_column(
        text.replace("Water,", "Study of Clouds, Water,")
    )
    assert not is_titleless_numbered_column(" ".join(citations[:2]))


def test_hanging_work_ends_before_an_unlinked_proceedings_or_book():
    for date, tail in [
        ("2007, July", "Annual Imaging Conference."),
        ("2009", "Scientific Press."),
    ]:
        item = f"Lane, S., & Davis, F. ({date}). Measuring tides. {tail}"
        start, end = boxed_date_title(item)
        assert item[start:end] == "Measuring tides"
    assert not boxed_date_title("Last year (2019) the sea level was reported.")


def test_acronym_joined_to_a_unit_across_a_token_does_not_expand_a_variable():
    ctx = [
        {"placeholder": "{v4}", "unicode_formula": "= 2"},
        {"placeholder": "{v8}", "unicode_formula": "H"},
    ]
    source = "We use pulses of FWHM {v4} ns for gate {v8}."
    assert CodexTranslator._validate_contextual_translation(
        source, "我们使用 FWHM{v4}ns 的脉冲实现门{v8}。", ctx
    )
    assert not CodexTranslator._validate_contextual_translation(
        source, "我们使用 FWHM{v4}ns 的脉冲实现门H{v8}。", ctx
    )


@pytest.mark.parametrize(
    "bank,cp,text",
    [
        ("e1", 0xE103, "fi"),
        ("e1", 0xE104, "fl"),
        ("e0", 0xE09D, "ft"),
        ("e0", 0xE09A, "fj"),
        ("e0", 0xE09B, "fk"),
    ],
)
def test_private_ligature_needs_the_matching_font_bank(bank, cp, text):
    ch = chr(cp)
    assert publisher_ligature(ch, "ABCDEF+AdvOT001a23f4+" + bank) == text
    assert publisher_ligature(ch, "AdvOT001a23f4.I+" + bank) == text
    for other in (
        "Times-Roman",
        "ABCDEE+AdvOT001a23f4+fb",
        "AdvPS5ABC",
        "STIXNonUnicode-Regular",
        None,
    ):
        assert publisher_ligature(ch, other) == ch
    assert publisher_ligature("ff", "AdvOT001a23f4+e1") == "ff"


def test_dated_block_can_mix_book_chapter_software_and_journal():
    rows = [
        "Wong, B., & Liu, C. (2012). A guide to building design. In W. Li (Ed.), Green Homes (pp. 8–12). House Press.",
        "Lee, A. (2001). Coastal change. Climate Studies, 7, 1–12. https://doi.org/10.1000/site.3",
        "R Core Team. (2025). R: An Environment for Computing. R Foundation for Computing. https://example.org/",
        "Clark, P. (2024). Analysis tools. https://doi.org/10.1234/package.tools",
    ]
    text = " ".join(rows)
    breaks = [len(" ".join(rows[:i])) for i in range(1, len(rows))]
    found = mixed_author_date_titles(text, breaks)
    assert [text[a:b] for _, a, b in found] == [
        "A guide to building design",
        "Coastal change",
        "R: An Environment for Computing",
        "Analysis tools",
    ]
    assert not mixed_author_date_titles(text, ())
    assert not mixed_author_date_titles(
        text.replace("Climate Studies, 7, 1–12", "The author will explain this"), breaks
    )


def test_coded_reference_fields_distinguish_books_and_untitled_papers():
    entries = [
        "Yu, M. (1998). {v0}. E54, o142.",
        "Bell, X., Stein, J. & Hart, B. (2018). {v1} {v2}. London: Archive Press.",
        "Martin, C. (2020). {v3}. pp. 994–999.",
    ]
    text = " ".join(entries)
    starts = [len(entries[0]), len(entries[0]) + len(entries[1]) + 1]
    rec = styled_publication_records(text, starts)
    assert [book for *_, book in rec] == [False, True, False]
    assert text[rec[1][1] : rec[1][2]] == "{v1} {v2}"
    assert not styled_publication_records(text + " The text continues.", starts)


def test_carried_doi_tail_does_not_become_a_spaced_label():
    text = "51. Jones RT. Paper name. Forum. 2019; 4:10. https://doi.org/10.1234/data.0 52. Marshall J. Next."
    assert [m.start for m in find_reference_markers(text) if m.number == 52] == [
        text.index("52.")
    ]
    plain = "5 2. Wang, B. Title."
    assert any(m.start == 0 and m.number == 52 for m in find_reference_markers(plain))
    pages = "21. Li CB. A new theory. Science. 2019; 22:1– 22. https://doi.org/10.1234/abc.05 22. Davis JT."
    assert [m.start for m in find_reference_markers(pages) if m.number == 22] == [
        pages.rindex("22.")
    ]


def test_software_citation_can_stand_alone_in_a_table():
    source = "(TOOL-7; Scientific, 2021)"
    plan = DocumentTranslationPolicy().plan_segment(
        SourceSegment(2, source, region_kind="table_cell")
    )
    assert plan.parts[0].role == ROLE_PRESERVE
    mixed = source + " new results"
    plan = DocumentTranslationPolicy().plan_segment(
        SourceSegment(2, mixed, region_kind="table_cell")
    )
    assert plan.parts[0].role == ROLE_TRANSLATE


@pytest.mark.parametrize(
    "locator",
    ["J. Arch. Sci. 46, 10–21", "J. Arch. Sci. https://doi.org/10.1000/test.12"],
)
def test_abbreviated_venue_accepts_only_the_complete_work_title(locator):
    entry = f"12. Brown, J. F. et al. Studies of ancient travel. {locator} (2021)."
    title = "Studies of ancient travel"
    assert journal_work_title(entry) == title
    assert CodexTranslator._reference_title_boundary_is_safe(entry, title)
    assert not CodexTranslator._reference_title_boundary_is_safe(
        entry, "Studies of ancient"
    )
    assert not journal_work_title(entry.replace("(2021).", ""))


def test_material_interface_requires_an_unchanged_separator_and_both_materials():
    source = "Defects in GaAs{v5}AlAs layers"
    assert mask_reference_formulas(source, "GaAs{v5}AlAs 层中的缺陷") is not None
    assert mask_reference_formulas(source, "GaAs{v5}AlGaAs 层中的缺陷") is None
    assert mask_reference_formulas(source, "GaAs{v7}AlAs 层中的缺陷") is None
    assert mask_reference_formulas("Data{v2}Science", "数据科学") == (
        "Data{v2}Science",
        "数据科学",
    )


def test_role_and_equipment_terms_need_context():
    index = SourceSpellingIndex.from_lines(
        ["Book Review 1.", "ISBN 978-0-123-45678-0", "Reviewer: Martin"]
    )
    assert index.clarify_role("Reviewer: Martin") == "Book reviewer: Martin"
    assert index.clarify_role("A Reviewer: Martin") == "A Reviewer: Martin"
    assert (
        SourceSpellingIndex.from_lines(["Book Review", "Reviewer:"]).clarify_role(
            "Reviewer:"
        )
        == "Reviewer:"
    )
    ctx = [{"placeholder": "{v4}", "unicode_formula": "µs)"}]
    assert not CodexTranslator._validate_contextual_translation(
        "echo ({v4}", "回显 ({v4}", ctx
    )
    assert CodexTranslator._validate_contextual_translation(
        "echo ({v4}", "回波 ({v4}", ctx
    )


@pytest.mark.parametrize("s", ["ABC-AgNCs", "yangzhu样柱"])
def test_paired_or_scientific_label_must_occupy_a_complete_cell(s):
    def role(t):
        return (
            DocumentTranslationPolicy()
            .plan_segment(SourceSegment(0, t, region_kind="table_cell"))
            .parts[0]
            .role
        )

    assert role(s) == ROLE_PRESERVE
    assert role(s + " was measured in the lab.") == ROLE_TRANSLATE


def test_unfinished_value_and_hanging_lines_are_one_logical_cell():
    def row(x, y, right):
        return SimpleNamespace(
            region_kind="table_cell",
            x0=x,
            x1=right,
            y0=y,
            size=10,
            break_offsets=[],
            brk=False,
        )

    boxes = [row(10, 200, 125), row(20, 188, 118), row(20, 176, 71), row(10, 164, 113)]
    text = ["The beam is made of", "iron and reinforced", "concrete", "other results"]
    _join_wrapped_cell_text(text, [], boxes, [[], [], [], []])
    assert text == [
        "The beam is made of iron and reinforced concrete",
        "",
        "",
        "other results",
    ]
    assert boxes[0].brk and boxes[0].y0 == 176


def test_runin_label_must_share_the_body_baseline_and_region():
    for y, expected in [(100, "City gates."), (83, "{v0}")]:
        glyphs = run("City gates.", x=20, y=100, font="AdvP00120")
        left = SimpleNamespace(
            region_kind="plain text",
            layout_class=3,
            x0=20,
            x1=70,
            y0=100,
            y1=108,
            y=100,
            size=8,
        )
        right = SimpleNamespace(
            region_kind="plain text", layout_class=3, x0=15, x=77, y=y, size=8
        )
        text = ["{v0}", "The choice of street is determined by travel time."]
        _release_runin_labels(text, [glyphs], [0], [left, right], [[], []])
        assert text[0] == expected


def test_ocr_edge_is_extended_only_for_touching_letters_and_never_into_art():
    glyphs = run("of", x=10, y=100)
    for ch in glyphs:
        ch._pdf2zh_source_render_mode = 3
    layout = np.full((200, 120), 2)
    x = int(glyphs[-1].x0)
    for cls, expected in [(1, 2), (0, 0), (3, 3)]:
        layout[100, x] = cls
        recover_scan_word_edges(glyphs, layout, {2: 8})
        assert layout[100, x] == expected


def test_book_titles_and_journal_abbreviations_in_an_explanatory_footnote():
    text = (
        "12This is an explanation. (“A new cartographic method,” "
        "J. Geogr. Soc. 10 (1975), p. 89, reprinted in the Science Review.)"
    )
    plan = DocumentTranslationPolicy().plan_segment(
        SourceSegment(0, text, region_kind="footnote")
    )
    assert "".join(p.text for p in plan.parts) == text
    assert any(p.role == ROLE_PRESERVE and "J. Geogr." in p.text for p in plan.parts)
    assert any(
        p.role == ROLE_TRANSLATE and p.text == "A new cartographic method"
        for p in plan.parts
    )


def test_code_evidence_ignores_smart_quotes_but_not_following_prose():
    config = "PROJECT:\nFILE_PATH: ”test.csv”\nDATA_TYPE: ”data”\nENABLED: True"
    imports = "import charts.grid\nfrom charts.grid import load"
    main = "if __name__ == ”__main__”:\nchart = Chart()\nchart.render()"
    assert all(_structured_listing(s) for s in (imports, main, config))
    assert not _structured_listing(config + "\nIt is important to keep this note.")
    assert not _structured_listing("From Paris to London\nimport levels fell")
