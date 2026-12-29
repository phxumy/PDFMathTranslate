"""Regression checks for extraction, scientific notation and layout boundaries."""

from types import SimpleNamespace

import numpy as np
import pytest

from test_cm_prose_and_region_recovery import run
from pdf2zh import source_font
from pdf2zh.converter import (
    _join_compound_math_subjects,
    _release_caption_prose_delimiters,
)
from pdf2zh.identity_layout import institutional_byline_rows, table_api_cells
from pdf2zh.journal_references import quoted_catalogue_records, split_terminal_column
from pdf2zh.scanned_pdf import protect_noisy_math, scan_text_bounds
from pdf2zh.translation_policy import (
    DocumentTranslationPolicy,
    SourceSegment,
    ROLE_PRESERVE,
    ROLE_TRANSLATE,
)
from pdf2zh.translation_quality import (
    has_omitted_scientific_content,
    has_suspicious_english_residue,
    is_measurement_gap,
)


def test_no_foreign_script_spliced_into_a_chinese_word():
    assert has_suspicious_english_residue("A motivating example", "一个प्रेर发性示例")
    assert has_suspicious_english_residue("Another result", "一个пример示例")
    assert not has_suspicious_english_residue(
        "The label उदाहरण is used", "使用उदाहरण标签"
    )
    assert not has_suspicious_english_residue("The angle ω changes", "角度ω发生变化")


def test_benefits_verb_does_not_cover_a_missing_derivation():
    text = "Many benefits can be derived from a new procedure."
    assert not has_omitted_scientific_content(text, "新流程可以带来诸多益处。")
    assert has_omitted_scientific_content(text, "新流程。")
    assert has_omitted_scientific_content(
        text + " Values can be derived from it.", "新流程可以带来诸多益处。"
    )


def test_raw_measurement_gaps_require_evidence_on_both_sides():
    assert is_measurement_gap("), ABC-AgNCs (15 ", "μM) +")
    assert is_measurement_gap("(ii) AB (12 mM);", "")
    assert is_measurement_gap(" ABC (1.4 U mL", "−1")
    assert not is_measurement_gap(" ABC (1.4 U mL", "~1")
    assert not is_measurement_gap("ABC (0.3 ", "unknown")
    assert not is_measurement_gap("Measure the solution (0.3 ", "μM)")


def test_embedded_tex_symbol_names_require_matching_vendor_and_font():
    math = (
        b"%!PS-AdobeFont-1.1: MTMI 1.1\n% The TeXplorators\n"
        b"/FontName /ABCDEF+MTMI def\n/Encoding 256 array\n"
        b"dup 50 /Theta1 put\ndup 15 /epsilon1 put\neexec\n"
    )
    assert source_font._math_time_codes("ABCDEF+MTMI", math) == {
        50: ord("Θ"),
        15: ord("ϵ"),
    }
    assert not source_font._math_time_codes("ABCDEF+RMTMI", math)
    assert not source_font._math_time_codes(
        "MTMI", math.replace(b"epsilon1", b"nonSymbol")
    )
    cm = (
        b"%!PS-AdobeFont-1.0: CMEX10 003.002\n/FontName /QWERTY+CMEX10 def\n"
        b"/Notice (American Mathematical Society)\n/Encoding 256 array\n"
        b"dup 0 /parenleftbig put\ndup 19 /parenrightbigg put\ndup 90 /integraldisplay put\n"
    )
    assert source_font._math_time_codes("CMEX10", cm) == {0: 40, 19: 41, 90: ord("∫")}
    assert not source_font._math_time_codes("CMEX10", cm.replace(b"American", b"Other"))
    assert not source_font._math_time_codes("CMEX10", cm + b"dup 0 /parenleft put\n")


def test_symbol_private_use_replacement_needs_outline_and_destination(monkeypatch):
    from contextlib import nullcontext
    from hashlib import sha256

    glyph = b"synthetic-test-outline"
    evidence = sha256(glyph).hexdigest()[:24]

    class Font(dict):
        def getTableData(self, table):
            assert table == "glyf"
            return glyph

    font = Font(
        head=SimpleNamespace(unitsPerEm=2048),
        loca=SimpleNamespace(locations=[0, 0, len(glyph)]),
    )
    monkeypatch.setattr(source_font, "TTFont", lambda *a, **kw: nullcontext(font))
    monkeypatch.setattr(source_font, "_SYMBOL_MT_OUTLINES", {(0xF077, evidence): "ω"})
    data = b"\x00\x01\x00\x00"
    raw = b"2 beginbfchar\n<0001> <F077>\n<0002> <F077>\nendbfchar"
    assert source_font._symbol_mt_cmap(data, raw) == raw.replace(
        b"<F077>", b"<03C9>", 1
    )
    for unchanged in (raw.replace(b"F077", b"F044"), raw + b" beginbfrange", raw + raw):
        assert source_font._symbol_mt_cmap(data, unchanged) == unchanged
    font["loca"].locations[-1] -= 1
    assert source_font._symbol_mt_cmap(data, raw) == raw


def test_formula_and_next_panel_label_have_separate_ownership():
    for previous, expected in (("a", True), ("c", False)):
        prefix = run("ω01", font="CMMI10")
        suffix = run(".(b)", x=34, font="NimbusRomNo9L-Regu")
        text = f"Fig. 2. ({previous}) Variation in " + "{v0} Ratio of signals."
        segments, formulas = [text], [prefix + suffix]
        _release_caption_prose_delimiters(
            segments,
            formulas,
            [0],
            [SimpleNamespace(region_kind="figure_caption", layout_class=2, size=8)],
        )
        assert formulas == [prefix if expected else prefix + suffix]
        assert segments == [text.replace("{v0}", "{v0}. (b)") if expected else text]


@pytest.mark.parametrize(
    "gap,other,join", [(2, 3, True), (20, 3, False), (2, 4, False)]
)
def test_first_variable_of_compound_subject_must_touch_prose(gap, other, join):
    left = SimpleNamespace(
        x=20,
        x1=24,
        x0=20,
        y=100,
        layout_class=3,
        region_kind="plain text",
        size=8,
        break_offsets=[],
    )
    right = SimpleNamespace(
        x=24 + gap,
        x0=20,
        y=100,
        layout_class=other,
        region_kind="plain text",
        size=8,
        break_offsets=[20],
    )
    texts = ["{v0}", "and {v1} are optimized together."]
    formulas = [run("ω", font="CMMI8"), run("Ax", x=42, font="CMMI8")]
    owners = [0, 1]
    _join_compound_math_subjects(
        texts, formulas, [[], []], [0, 0], owners, [left, right]
    )
    assert owners == ([1, 1] if join else [0, 1])
    assert texts[0] == ("" if join else "{v0}")
    assert texts[1].startswith("{v0} and ") == join
    assert right.break_offsets == ([25] if join else [20])


def test_journal_symbol_repair_needs_evidence_and_leaves_explicit_maps(monkeypatch):
    calls = []

    class Doc:
        def __getitem__(self, index):
            return SimpleNamespace(
                get_fonts=lambda: [
                    (1, "cff", "Type1", "ABCDEF+AdvPS01ABCD"),
                    (2, "cff", "Type1", "ABCDEF+AdvPS02BAEF"),
                    (3, "cff", "Type1", "Times-Roman"),
                    (4, "cff", "Type1", "ABCDEF+AdvPS010201"),
                ]
            )

        def xref_get_key(self, ref, k):
            if k == "Encoding":
                return ("name", "/WinAnsiEncoding")
            if k == "ToUnicode" and ref == 2:
                return ("xref", "28 0 R")
            return ("null", "null")

        def extract_font(self, ref):
            return (None, b"matched" if ref == 1 else b"unrecognized")

        def get_new_xref(self):
            return 30

        def update_object(self, *args):
            pass

        def update_stream(self, n, data):
            assert b"<6D> <03BC>" in data

        def xref_set_key(self, *args):
            calls.append(args)

    monkeypatch.setattr(
        source_font,
        "_verified_publisher_letters",
        lambda data: {109: 956} if data == b"matched" else {},
    )
    source_font.restore_publisher_symbols(Doc(), [0, 1])
    assert calls == [(1, "ToUnicode", "30 0 R")]


def test_an_unrelated_cff_outline_is_not_a_micro_prefix():
    import pymupdf

    font = pymupdf.Font("tiro")
    assert not source_font._verified_publisher_letters(font.buffer)


def test_image_crop_uses_typical_size_for_a_single_noisy_row():
    chars = run("CaMg2(Cup93Znpp7)307", x=40, y=160, size=10)
    for ch in chars:
        ch._pdf2zh_source_render_mode = 3
    chars[4].size = 20
    chars[4].y1 = 180
    protect_noisy_math(chars, np.full((300, 320), 2), {2: 10})
    assert all(getattr(ch, "_pdf2zh_scan_fragment", False) for ch in chars)
    background = SimpleNamespace(width=320, height=300)
    clip = scan_text_bounds(chars, background, fragment=True)
    assert clip[3] - clip[1] < 13
    normal = run("CaMg2(Cup93Znpp7)307", x=40, y=160, size=10)
    protect_noisy_math(normal, np.full((300, 320), 2), {2: 10})
    assert not any(getattr(ch, "_pdf2zh_scan_fragment", False) for ch in normal)


def test_only_names_with_independent_affiliation_rows_are_anchored():
    def row(t, x, y, bold=False):
        return {
            "bbox": (x, y, x + 78, y + 10),
            "spans": [
                {"text": t, "size": 12 if bold else 10, "flags": 16 if bold else 0}
            ],
        }

    rows = [
        row("Lin Wei", 54, 172, True),
        row("Qin Wang", 229, 172, True),
        row("Sample College", 54, 186),
        row("Test University", 229, 186),
    ]
    assert [kind for kind, _ in institutional_byline_rows([{"lines": rows}], 780)] == [
        "publisher_identity",
        "centered_affiliation",
    ] * 2
    assert not list(institutional_byline_rows([{"lines": rows[:3]}], 780))


def test_package_method_columns_keep_names_but_not_headings():
    texts = [
        "Function Class",
        "Methods",
        "abOLS",
        '"abOLS" fit, plot, print,',
        "summary",
        "pkg::lm",
        "abVAR",
        "pkg::var",
        "Notes",
    ]
    ps = [SimpleNamespace(region_kind="table_cell") for _ in texts]
    assert table_api_cells(texts, ps) == {2, 3, 4, 5, 6, 7}
    assert not table_api_cells(texts[:7], ps[:7])


def test_coordinate_note_translates_label_only_with_three_values_per_item():
    text = "Symmetry codes: (i) {v1}, {v2}, {v3}; (ii) {v4}, {v5}, {v6}."
    plan = DocumentTranslationPolicy().plan_segment(
        SourceSegment(2, text, region_kind="table_footnote")
    )
    assert [x.role for x in plan.parts] == [ROLE_TRANSLATE, ROLE_PRESERVE]
    assert "".join(x.text for x in plan.parts) == text
    bad = DocumentTranslationPolicy().plan_segment(
        SourceSegment(2, text + " See the note.", region_kind="table_footnote")
    )
    assert len(bad.parts) == 1 and bad.parts[0].role == ROLE_TRANSLATE


def test_short_final_column_can_start_mid_byline_and_end_before_a_title():
    text = (
        "A. Gray, C. Liu, and R. Feng, Data in practice, Science {v0}, 101 (2018). "
        "[9] P. White, R. Hu, and A. Brown,"
    )
    spans = split_terminal_column(text, ["13"])
    assert [text[x:y] for _, x, y in spans] == ["Data in practice", ""]
    assert not split_terminal_column(text, ["unknown"])
    assert not split_terminal_column(text.replace(" (2018)", ""), ["13"])


def test_quoted_papers_and_software_need_a_complete_dated_author_list():
    text = (
        "Bishop JT (2010). “Small lakes.” {v1}, 6, 100–101. {v2}. "
        "Olsen P (2021). graphs{v3}. R package version 2.1, URL {v4}. "
        "Jones A, Lee P (2014). “Large rivers.” {v5}, 5, 50–52. {v6}."
    )
    spans = quoted_catalogue_records(text)
    assert [text[l:r] for _, l, r, _, _ in spans] == [
        "Small lakes",
        "graphs{v3}",
        "Large rivers",
    ]
    assert not quoted_catalogue_records(text.replace("Olsen P", "In our experiment"))
