"""Exercise page geometry, data cells and copyable source glyphs."""

from types import SimpleNamespace

import pytest
from pdfminer.layout import LTPage

from test_cm_prose_and_region_recovery import run
from pdf2zh.code_blocks import _r_assignment_listing, _wrapped_schema_fields
from pdf2zh.converter import (
    PDFConverterEx,
    _inline_fraction_fills,
    _missing_script_digit,
    _release_inflected_symbols,
    _stacked_table_headings,
)
from pdf2zh.identity_layout import (
    is_metric_table_caption,
    scientific_name_cells,
    site_name_cells,
)
from pdf2zh.source_font import _verified_math_codes
from pdf2zh.translation_policy import (
    DocumentTranslationPolicy,
    ROLE_PRESERVE,
    ROLE_TRANSLATE,
    SourceSegment,
)


def test_filled_fraction_requires_two_centered_baselines():
    rule = [(3, (40, 99.8, 54, 100.2))]
    upper = run("1", x=45, y=104, size=9)
    lower = run("abc", x=41, y=92, font="CMMI9", size=9)
    result = list(_inline_fraction_fills(rule, {2: upper + lower}))
    assert len(result) == 1
    members, line = result[0]
    assert members == {id(ch) for ch in upper + lower}
    assert line._pdf2zh_fraction_marker == 3
    assert line.linewidth == pytest.approx(0.4)
    assert not list(_inline_fraction_fills(rule, {2: upper, 3: lower}))
    assert not list(_inline_fraction_fills(rule, {2: lower}))
    assert not list(_inline_fraction_fills(rule, {2: run("1", x=40, y=104) + lower}))
    assert not list(
        _inline_fraction_fills([(3, (0, 99.8, 54, 100.2))], {2: upper + lower})
    )


def test_only_relocated_fill_is_suppressed():
    dev = PDFConverterEx.__new__(PDFConverterEx)
    page = SimpleNamespace()
    rect = (0, 0, 11, 0.3)
    first = dev.mark_filled_rule(page, rect)
    second = dev.mark_filled_rule(page, rect)
    assert page._pdf2zh_fraction_candidates == [(0, rect), (1, rect)]
    dev._relocated_fraction_fills = {1}
    assert (
        dev.resolve_uri_underline_markers(first + "\nf* " + second + "\nf ") == "f* n "
    )


def test_nonzero_form_origin_is_not_added_twice():
    dev = PDFConverterEx.__new__(PDFConverterEx)
    dev._stack = []
    dev.cur_item = LTPage(17, (0, 0, 600, 900))
    dev.ctm = (1, 0, 0, 1, -3, -50)
    dev.begin_figure("plot", (170, 560, 490, 700), (1, 0, 0, 1, 0, 0))
    assert dev.cur_item.bbox == (167, 510, 487, 650)
    assert dev.cur_item.pageid == 17


def test_tounicode_replacement_requires_complete_verified_codes():
    glyphs = {"onequarter": "=", "C138": "]"}
    mapping = b"1 beginbfchar\n<bc> <00bc>\nendbfchar"
    enc = ("xref", "5 0 R")
    diff = "[3/C138 188/onequarter]"
    assert _verified_math_codes(enc, diff, glyphs, mapping) == {3: 93, 188: 61}
    assert not _verified_math_codes(enc, diff, {"onequarter": "="}, mapping)
    assert not _verified_math_codes(
        enc, diff, glyphs, mapping.replace(b"00bc", b"2264")
    )
    assert not _verified_math_codes(
        enc, diff, glyphs, mapping.replace(b"<bc>", b"<de>")
    )
    assert _verified_math_codes(
        ("name", "/WinAnsiEncoding"), "", {"equal": "/"}, None
    ) == {61: 47}


def test_digit_substitution_only_for_a_missing_script_glyph():
    blank = SimpleNamespace(has_glyph=lambda code: False)
    present = SimpleNamespace(has_glyph=lambda code: True)
    assert _missing_script_digit("₂", blank, blank) == ("2", 0.7, -0.18)
    assert _missing_script_digit("⁴", blank, None) == ("4", 0.7, 0.35)
    assert _missing_script_digit("₇", blank, present) is None
    assert _missing_script_digit("2", blank, blank) is None


def test_only_verified_data_keys_with_rows_are_kept():
    keys = "AREA_ID\nBuildin-\ngAge\nWindow-\nWidth\nEnerg-\nyType\n"
    values = "1 2020 2 5\n2 2016 1 4"
    assert _wrapped_schema_fields(keys, values)
    assert not _wrapped_schema_fields(keys, "This is not a data table.")
    assert not _wrapped_schema_fields(keys.replace("AREA_ID", "Site"), values)


def test_r_assignment_requires_complete_named_arguments():
    code = 'obj <- make_grid(\n  frame = d %>% filter(name == "A"),\n  # choose a buffer\n  width = 10)'
    assert _r_assignment_listing(code)
    assert not _r_assignment_listing(code[:-1])
    assert not _r_assignment_listing(code + "\nMore prose")
    assert not _r_assignment_listing("y <- sin(x)")


def test_three_aligned_headers_are_independent_despite_repeated_words():
    def cells(names, y):
        return sum((run(text, x=10 + n * 70, y=y) for n, text in enumerate(names)), [])

    lines = [
        cells(["Site", "Average", "Average", "Average"], 90),
        cells(["", "depth of", "width of", "area of"], 80),
        cells(["", "rooms", "rooms", "rooms"], 70),
        cells(["East", "3", "4", "12"], 55),
    ]
    mapping, starts = _stacked_table_headings(lines)
    assert len(mapping) == 6 and len(starts) == 3
    assert len(set(mapping.values())) == 3
    assert not _stacked_table_headings(lines[1:])[0]


def test_name_columns_require_headers_and_repeated_matches():
    def cell(x, y):
        return SimpleNamespace(region_kind="table_cell", size=8, x0=x, y0=y)

    data = ["Common name", "Scientific name", "Parus major", "Pica pica", "Larus canus"]
    rows = [cell(10, 90), cell(80, 90)] + [cell(81, y) for y in (80, 70, 60)]
    assert scientific_name_cells(data, rows) == {2, 3, 4}
    assert not scientific_name_cells(["Title"] + data[1:], rows)
    assert not scientific_name_cells(data[:-1], rows[:-1])
    sites = ["Space type", "Research object", "Area (m²)"] + ["Red House"] * 6
    rows = [cell(x, 90) for x in (10, 80, 150)] + [
        cell(80, 80 - i * 10) for i in range(6)
    ]
    assert site_name_cells(sites, rows) == set(range(3, 9))
    assert not site_name_cells(["Variable"] + sites[1:], rows)


def test_crystal_caption_and_area_unit_require_physical_evidence():
    assert is_metric_table_caption("Atomic displacement parameters (Å2)")
    assert is_metric_table_caption("Hydrogen-bond geometry (Å, º)")
    assert not is_metric_table_caption("Measured values for x and z (m)")
    plan = DocumentTranslationPolicy().plan_segment
    area = SourceSegment(0, "(100–300 m{v0}", region_kind="table_cell")
    assert plan(area, ["2)"]).parts[0].role == ROLE_PRESERVE
    assert plan(area, ["text)"]).parts[0].role != ROLE_PRESERVE


@pytest.mark.parametrize(
    "text",
    [
        "PACS: 03.67.Lx",
        "PACS numbers: 03.67.Lx, 03.65.Yz",
        "https://doi.org/10.1234/123.456. [p93]",
    ],
)
def test_publisher_locators_only_preserve_closed_fields(text):
    plan = DocumentTranslationPolicy().plan_segment
    assert plan(SourceSegment(0, text)).parts[0].role == ROLE_PRESERVE
    assert (
        plan(SourceSegment(0, text + " Next we discuss the experiment.")).parts[-1].role
        == ROLE_TRANSLATE
    )


def test_cyrillic_affiliations_and_inflections():
    text = "1 Центральный институт, Москва, Россия {v1} Научный центр, Москва, Россия E-mail: author@example.org"
    parts = (
        DocumentTranslationPolicy()
        .plan_segment(SourceSegment(0, text), ["", "2"])
        .parts
    )
    assert "".join(p.text for p in parts) == text
    assert sum(p.role == ROLE_TRANSLATE for p in parts) == 2
    assert parts[-1].role == ROLE_PRESERVE
    texts = ["После {v0} цикла исправлены {v1}ошибки. Рассмотрим {v2}."]
    _release_inflected_symbols(
        texts,
        [run("i-го"), run("L-иR-"), run("i-j")],
        [0, 0, 0],
        [SimpleNamespace(region_kind="plain text")],
    )
    assert texts == ["После i-го цикла исправлены L- и R-ошибки. Рассмотрим {v2}."]
