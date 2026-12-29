"""Regression cases for data columns and small, independently typeset fields."""

from types import SimpleNamespace as Box

import pytest
from test_cm_prose_and_region_recovery import run

from pdf2zh.converter import (
    TranslateConverter,
    _aligned_decimal_boundaries,
    _centered_cell_continuation,
    _release_error_axis_prefixes,
    _release_inline_prose_closers,
    _table_line_cells,
)
from pdf2zh.high_level import _printed_address_rows
from pdf2zh.identity_layout import interval_table_headings, regression_term_cells
from pdf2zh.journal_references import (
    hanging_reference_rows,
    is_resolved_vancouver_fragment,
    journal_work_title,
    labelled_editor_volume,
)
from pdf2zh.translation_policy import (
    DocumentTranslationPolicy,
    ROLE_AFFILIATION,
    ROLE_PRESERVE,
    ROLE_TRANSLATE,
    SourceSegment,
)
from pdf2zh.translation_quality import (
    has_omitted_scientific_content,
    normalize_formula_closers,
)
from pdf2zh.translator import CodexTranslator


def test_decimal_alignment_inferred_from_two_rows_only_in_matching_column():
    def row(label, reading, y):
        left = run(label, x=18, y=y, size=10)
        values = run(reading, x=91 - len(reading) * 4.5, y=y, size=10)
        return left + values + run("9.7", x=131, y=y, size=10)

    rows = [
        row("Depth", "9.8", 91),
        row("Layer", "3.3", 80),
        row("Depth-bottom", "−1.5", 69),
    ]
    # A one-em gap on the row with a minus sign is too narrow for the
    # conventional word-spacing rule. Do not detach a normal prose suffix.
    rows[-1] = row("Depth-layer", "−1.5", 69)
    for char in rows[-1][:11]:
        char.x0 -= 6
        char.x1 -= 6
    assert len(_table_line_cells(rows[-1])) == 2
    assert not _aligned_decimal_boundaries(rows[1:])
    starts = _aligned_decimal_boundaries(rows)
    cells = _table_line_cells(rows[-1], starts[2])
    assert ["".join(c.get_text() for c in cell) for cell in cells] == [
        "Depth-layer",
        "−1.5",
        "9.7",
    ]
    assert 1 not in starts
    assert not _aligned_decimal_boundaries([r[:-3] for r in rows])


def _line(text, x, y, w=45, font="Roman"):
    return dict(spans=[dict(text=text, font=font, size=9)], bbox=(x, y, x + w, y + 9))


def test_printed_address_rule_requires_both_endpoints_and_reflow():
    def line(value, y):
        box = (50, y - 7, 170, y + 2)
        return dict(spans=[dict(text=value, size=9, bbox=box, origin=(50, y))])

    lines = [
        line("https://example.org/page. PubMed PMID:", 100),
        line("12345678", 111),
        line("Sample heading", 122),
    ]
    page = Box(
        rect=Box(height=700), get_text=lambda *a, **kw: dict(blocks=[dict(lines=lines)])
    )
    data = _printed_address_rows(page)
    assert data == ((50, 170, 600, 9), (50, 170, 589, 9))
    converter = TranslateConverter.__new__(TranslateConverter)
    converter.cur_item = Box(pageid=3)
    converter.printed_address_rows = {3: data}
    assert not converter.mark_printed_address_rule((51, 598.3, 170, 598.9))
    assert not converter.mark_printed_address_rule((50, 597, 170, 599))
    assert not converter.mark_printed_address_rule((50, 576.3, 170, 576.9))
    marker = converter.mark_printed_address_rule((50, 598.3, 170, 598.9))
    assert marker
    ops = marker + "\nf"
    assert converter.resolve_uri_underline_markers(ops) == "f"
    converter._reflowed_uri_prose = [(3, (47, 580, 200, 610))]
    assert converter.resolve_uri_underline_markers(ops) == "n"


def test_interval_headings_have_matching_timestamp_pairs_in_both_columns():
    labels = [
        _line("Start", 10, 60),
        _line("End", 125, 60),
        _line("Number of", 240, 60),
        _line("n", 309, 60),
        _line("proﬁles", 250, 71, 35),
    ]
    data = [
        _line("13 June 2019, 12:00 UTC", x, y) for y in (88, 100) for x in (10, 125)
    ]
    header = dict(lines=labels)
    found = list(interval_table_headings([header, dict(lines=data)]))
    assert len(found) == 3 and found[-1] == ("source_table_text", (240, 60, 285, 80))
    assert not list(interval_table_headings([header, dict(lines=data[:3])]))
    data[1] = _line("13 June 2019, 12:00 UTC", 210, 88)
    assert not list(interval_table_headings([header, dict(lines=data)]))


def test_repeated_regression_terms_need_a_matching_predictor_and_statistics():
    names = [
        "Variable",
        "p-value",
        "distance",
        "sq(distance)",
        "cb(distance)",
        "sq(speed)",
    ]
    positions = [(20, 90), (200, 90), (20, 76), (20, 64), (20, 52), (20, 40)]
    boxes = [Box(region_kind="table_cell", x0=x, y0=y, size=9) for x, y in positions]
    assert regression_term_cells(names, boxes) == {3, 4}
    assert not regression_term_cells(names[:4], boxes[:4])
    assert not regression_term_cells(["Name", *names[1:]], boxes)
    assert not regression_term_cells([*names[:2], "angle", *names[3:]], boxes)
    boxes[4].x0 += 19
    assert not regression_term_cells(names, boxes)


def test_numbered_institutions_beginning_with_a_job_title():
    text = (
        "1 Visiting Researcher, London, UK, 2 West University, London, UK, "
        "3 Research Assistant, Ottawa, Canada"
    )

    def plan(s):
        row = SourceSegment(
            0,
            s,
            page_index=0,
            region_kind="plain text",
            size=8,
            page_height=775,
            y0=573,
            break_offsets=(49, 92),
        )
        return DocumentTranslationPolicy().plan_segment(row).parts

    parts = plan(text)
    assert [p.role for p in parts] == [ROLE_PRESERVE, ROLE_AFFILIATION] * 3
    assert "".join(p.text for p in parts) == text
    assert len(plan(text.replace("3 Research", "8 Research"))) != 6


@pytest.mark.parametrize(
    "label",
    [
        "Data curation",
        "Methodology",
        "Writing – original draft",
        "Writing - review & editing",
    ],
)
def test_credit_role_preserves_names_and_translates_only_the_role(label):
    names = " Ian Smith, S. Clark, Rita A. Lee."
    parts = (
        DocumentTranslationPolicy()
        .plan_segment(SourceSegment(2, label + ":" + names))
        .parts
    )
    assert [(p.role, p.text) for p in parts] == [
        (ROLE_TRANSLATE, label + ":"),
        (ROLE_PRESERVE, names),
    ]
    regular = (
        DocumentTranslationPolicy()
        .plan_segment(SourceSegment(2, label + ": We developed a method."))
        .parts
    )
    assert all(p.role == ROLE_TRANSLATE for p in regular)


def test_two_line_editor_entry_requires_the_same_author_and_year():
    key = "Davis and Bell 2018"
    names = " Davis, A., & Bell, S. (eds). "
    first = "Contemporary Tales in Digital"
    second = "Media: New Ideas, Old Tools"
    imprint = ", University Press, London (2018)."
    text = key + names + first + " " + second + imprint
    start, end = labelled_editor_volume(text)
    assert text[start:end] == first + " " + second
    assert not labelled_editor_volume(text.replace("2018).", "2019)."))
    assert not labelled_editor_volume(text.replace("Davis, A.", "Lee, A."))
    a = _line(key, 40, 100, 490, "Helvetica-Bold")
    a["spans"] += [
        dict(text=names, font="Roman"),
        dict(text=first, font="Helvetica-Italic"),
    ]
    b = _line(second, 52, 111, 315, "Helvetica-Italic")
    b["spans"].append(dict(text=imprint, font="Roman"))
    assert list(hanging_reference_rows([dict(lines=[a]), dict(lines=[b])])) == [
        ("hanging_reference", (40, 100, 530, 120))
    ]
    b["spans"][0]["font"] = "Roman"
    assert not list(hanging_reference_rows([dict(lines=[a]), dict(lines=[b])]))


def test_masked_continuation_metadata_cannot_be_mistaken_for_another_title():
    front = "19. Young J, Smith L-P, Johnson K. [[PDF2ZH_FLOW_8]]"
    end = "[[PDF2ZH_FLOW_9]]. J Med Libr. 2021;42(2). DOI: [[PDF2ZH_FLOW_10]]. "
    assert all(is_resolved_vancouver_fragment(t) for t in (front, end))
    assert not is_resolved_vancouver_fragment(
        "19. The analysis shows. [[PDF2ZH_FLOW_8]]"
    )
    assert not is_resolved_vancouver_fragment(end + " Further results follow.")
    assert not is_resolved_vancouver_fragment(front + " New analysis")


@pytest.mark.parametrize(
    "tail",
    [
        "Sports News [Internet]. 2014 10/17/16. Available from: https://example.org/sports.",
        "Sports News [Internet]. 2009. Available from: [[PDF2ZH_FLOW_11]].",
        "Journal of Kinesiology (1985). 2004; 96(1):124–30. https://doi.org/10.1000/x PMID: 12949014",
    ],
)
def test_online_news_dates_and_year_qualified_journal_names(tail):
    source = "21. Lee S. Is pacing useful? " + tail
    assert journal_work_title(source) == "Is pacing useful"
    assert not journal_work_title(source.replace("Lee S.", "We measured."))


@pytest.mark.parametrize("literal", ["42%)", "β)", "ratio)", "−F′)"])
def test_last_duplicate_closer_requires_balanced_original_and_exact_tokens(literal):
    mapping = {"{v1}": literal}
    original = "The reading ({v1} is high."
    assert (
        normalize_formula_closers(original, "读数（{v1}）高。", mapping)
        == "读数（{v1}高。"
    )
    for source, value in [
        ("The reading (({v1}) is high.", "读数（（{v1}）高。"),
        ("The reading {v1} is high.", "读数（{v1}）高。"),
        (original, "读数（{v2}）高。"),
        (original, "读数（{v1}））高。"),
    ]:
        assert normalize_formula_closers(source, value, mapping) == value
    assert (
        normalize_formula_closers(original, "读数（{v1}）高。", {"{v1}": "(x)"})
        == "读数（{v1}）高。"
    )


def test_publisher_prose_opener_is_tied_to_the_hidden_closer_on_one_row():
    for y, expected in [(100, True), (78, False)]:
        left = run("(", x=20, y=y, font="X+AdvP6F00")
        number = run("82%", x=23.6, font="X+AdvP48E673")
        close = run(")", x=34.4, font="X+AdvP6F00")
        text = ["The efficiency ({v0} is high."]
        formulas = [number + close]
        _release_inline_prose_closers(
            text, formulas, [0], [Box(region_kind="plain text")], [left]
        )
        assert ("{v0})" in text[0]) == expected
        assert len(formulas[0]) == (3 if expected else 4)


def test_russian_error_axis_stays_attached_to_the_error_term():
    t = CodexTranslator.__new__(CodexTranslator)
    t.lang_in, t.lang_out = "ru", "zh"
    labels = ["вероятность {v0}ошибки", "ошибки {v1}сканирования"]
    _release_error_axis_prefixes(
        labels,
        [run("X-"), run("Y-")],
        [0, 1],
        [Box(region_kind="table_cell")] * 2,
        [[], []],
    )
    assert labels == ["вероятность X-ошибки", "ошибки {v1}сканирования"]
    assert t._accepted_translation(labels[0], "发生错误的概率") is None
    assert t._accepted_translation(labels[0], "发生X错误的概率") is not None


def test_multiline_cyrillic_label_may_have_intervening_cells_in_the_other_column():
    def box(x, w, y=90):
        return Box(
            region_kind="table_cell", layout_class=5, x0=x, x1=x + w, y0=y, size=9
        )

    cells = [box(50, 45), box(120, 60), box(58, 29, 79)]
    text = ["Количество", "Вероятность", "ошибок"]
    assert _centered_cell_continuation(text, cells, 0) == 2
    assert _centered_cell_continuation([*text[:2], "Ошибок"], cells, 0) is None
    cells[2].x0 -= 12
    assert _centered_cell_continuation(text, cells, 0) is None


def test_omission_checks_handle_authored_ellipsis_and_policy_inference():
    assert not has_omitted_scientific_content(
        "Databases . . . were searched.", "检索……数据库。"
    )
    assert has_omitted_scientific_content("Databases were searched.", "检索……数据库。")
    english = "Which conclusions can be derived from these estimates?"
    assert not has_omitted_scientific_content(english, "从这些估计中能得出什么结论？")
    assert has_omitted_scientific_content(english, "这些结论是什么？")
    assert CodexTranslator._reference_title_has_unsafe_residue(
        "Differences in contributorship", "贡献贡献者的差异"
    )
