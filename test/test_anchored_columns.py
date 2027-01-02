"""Geometry checks for tables without borders and multi-entry PDF blocks."""

import pytest

from pdf2zh.converter import _merge_adjacent_reference_tail_lines
from pdf2zh.journal_references import numbered_column_entries, numbered_venue_rows
from pdf2zh.page_plan import Paragraph
from pdf2zh.table_geometry import bind_table_subscripts
from pdf2zh.display_math import dense_series_rows, matrix_display_rows
from pdf2zh.converter import _recover_author_information_affiliations
from pdf2zh.table_geometry import (
    aligned_measurements,
    caption_above_rules,
    grouped_figure_labels,
)
from pdf2zh.identity_layout import author_directory_rows
from pdf2zh.table_geometry import centered_table_headings, physical_table_rows
from pdf2zh.table_geometry import separate_column_headings, ruled_cells
from pdf2zh.high_level import (
    _LayoutDetection,
    _restore_clipped_text_edges,
    _numbered_prose_notes,
)
from pdf2zh.page_space import Box, PageSpace


def test_numeric_triplets_cannot_break_between_the_comma_and_following_digits():
    from pdf2zh.line_breaking import iter_render_atoms

    def latin(text):
        return [atom.text for atom in iter_render_atoms(text) if atom.kind == "latin"]

    assert latin("共 34,500 条") == ["34,500"]
    assert latin("1,200,000.05 mV") == ["1,200,000.05", "mV"]
    assert latin("a,b 12,34 5,1234") == ["a", "b", "12", "34", "5", "1234"]


def line(text, x, y, width=20):
    return {
        "spans": [{"text": text, "size": 9}],
        "bbox": (x, y, x + width, y + 9),
    }


@pytest.mark.parametrize(
    "change", ["none", "single", "missing", "prose", "large", "short", "offset"]
)
def test_multiglyph_delimiters_and_left_index_share_matrix_protection(change):
    def span(s, x, y, r, b, size=10):
        return dict(text=s, bbox=(x, y, r, b), size=size)

    opening = span("⎛", 100, 50, 107, 75)
    left = span("⎜" * 12 + "⎝", 100, 65, 107, 165)
    right = [
        span("⎞", 205, 50, 212, 75),
        span("⎟" * 6, 205, 66, 212, 120),
        span("⎟" * 6 + "⎠", 205, 109, 212, 165),
    ]
    if change == "missing":
        right.pop()
    if change == "offset":
        right[-1]["bbox"] = (205, 109, 212, 170)
    entries = [
        span("0", x, y, x + 4, y + 9)
        for y in (71, 89, 107, 125)
        for x in ([120] if change == "single" else [120, 147])
    ]
    if change == "short":
        entries = entries[:4]
    if change == "prose":
        entries.append(span("text", 151, 111, 181, 121))
    rows = [dict(bbox=s["bbox"], spans=[s]) for s in [opening, left, *right, *entries]]
    rows.append(line("where we set the basis", 88, 44, 115))
    lhs = [
        span("A", 60, 101, 66, 111),
        span("mode", 66, 104, 84, 111, 10 if change == "large" else 7),
        span("=", 86, 101, 91, 111),
    ]
    blocks = [
        dict(lines=rows),
        dict(bbox=(60, 101, 91, 111), lines=[dict(bbox=(60, 101, 91, 111), spans=lhs)]),
    ]
    result = [
        box for kind, box in matrix_display_rows(blocks) if kind == "source_matrix"
    ]
    if change in {"none", "large"}:
        assert result[0][1] > 53
        assert (len(result) == 2) == (change == "none")
    else:
        assert not result


@pytest.mark.parametrize(
    "change", ["none", "missing", "large", "top", "different", "split"]
)
def test_footnotes_keep_their_own_continuations(change):
    rows = []
    for i in range(3):
        y = 601 + 24 * i
        a = line("", 80, y, 402)
        a["spans"] = [
            dict(text=str(17 + i), size=7, bbox=(80, y, 89, y + 7)),
            dict(
                text=" Here are some relevant remarks about this subject",
                size=10,
                bbox=(89, y, 482, y + 10),
            ),
        ]
        rows.extend([a, line("and more notes.", 72, y + 12, 336)])
    block = dict(lines=rows, bbox=(72, 601, 482, 670))
    if change == "missing":
        rows[2]["spans"][0]["text"] = "20"
    elif change == "large":
        for row in rows[::2]:
            row["spans"][0]["size"] = 10
    elif change == "different":
        rows[2]["spans"][1]["bbox"] = (135, 625, 441, 635)
    elif change == "split":
        rows[1]["bbox"] = (72, 601, 112, 610)
    found = list(_numbered_prose_notes([block], 1200 if change == "top" else 792))
    if change == "none":
        assert len(found) == 3 and found[1] == (
            "source_prose_note",
            (72, 625, 482, 646),
        )
    else:
        assert not found


def matrix():
    rows = [
        ["Value", "3.14", "3.440 09", "3.8", "GHz"],
        ["σ", "0.1", "0.09", "0.7", "MHz"],
    ]
    return {
        "bbox": (50, 120, 230, 141),
        "lines": [
            line(text, 50 + 40 * j, 120 + 12 * i)
            for i, row in enumerate(rows)
            for j, text in enumerate(row)
        ],
    }


@pytest.mark.parametrize(
    "change",
    ["none", "column", "baseline", "separated", "missing", "blocked", "rotation"],
)
def test_parenthesized_material_belongs_to_one_table_label(change):
    from test_cm_prose_and_region_recovery import run

    group = run("(Si", 20, 100, "Body", 10) + run("3", 33.5, 98, "Body", 6)
    group += (
        run("N", 36.2, 100, "Body", 10)
        + run("4", 40.7, 98, "Body", 6)
        + run(")", 43.4, 100, "Body", 10)
    )
    classes = {id(c): 2 for c in group if c.size == 10}
    excluded = set()
    if change == "column":
        classes[id(group[-1])] = 3
    elif change == "baseline":
        group[3].y0 = 100
    elif change == "separated":
        group[4].x0 += 4
    elif change == "missing":
        group.pop()
    elif change == "blocked":
        excluded.add(id(group[3]))
    elif change == "rotation":
        group[3].matrix = (0, 1, -1, 0, 0, 0)
    before = classes.copy()
    selected = bind_table_subscripts(group, classes, {2: "table_cell"}, excluded)
    if change == "none":
        assert selected == set(map(id, group)) and classes == {id(c): 2 for c in group}
    else:
        assert not selected and classes == before


def test_only_row_label_is_translated_with_repeated_unit_columns():
    block = matrix()
    title = [(46, 62, 83, 72)]
    assert list(aligned_measurements([block], title)) == [
        ("source_matrix", block["bbox"]),
        ("source_table_text", block["lines"][0]["bbox"]),
    ]


def test_headers_keep_their_centers_only_above_two_matching_numeric_rows():
    heads = [
        line("Sample", 40, 50, 40),
        line("Frequency (GHz)", 110, 50, 76),
        line("Low power Q", 201, 50, 58),
    ]
    blocks = [{"bbox": (40, 50, 259, 59), "lines": heads}]
    for n, y in enumerate((71, 83)):
        blocks.append(
            {
                "lines": [
                    line(f"S{n}", 41, y),
                    line("4.12", 132, y),
                    line("(40 ± 5)", 217, y),
                ]
            }
        )
    caption = [(40, 12, 242, 39)]
    assert list(separate_column_headings(blocks, caption)) == [
        ("source_table_text", h["bbox"]) for h in heads
    ]
    assert not list(separate_column_headings(blocks, []))
    rule = {"type": 1, "bbox": (39, 63, 260, 64)}
    assert (
        len(list(separate_column_headings([blocks[0], rule, *blocks[1:]], caption)))
        == 3
    )
    rule["bbox"] = (39, 62, 260, 70)
    assert not list(separate_column_headings([blocks[0], rule, *blocks[1:]], caption))
    blocks[2]["lines"][2]["bbox"] = (130, 83, 144, 92)
    assert not list(separate_column_headings(blocks, caption))


@pytest.mark.parametrize("change", ["none", "above", "separated", "other", "number"])
def test_numbered_address_recovers_an_overprinted_initial_accent(change):
    text = ["2 D´", "epartement de Physique, Université de Paris, France"]
    first = Paragraph(
        100,
        105,
        105,
        120,
        100,
        109,
        9,
        False,
        layout_class=6,
        region_kind="postal_affiliation",
    )
    second = Paragraph(
        100,
        116,
        116,
        380,
        100,
        109,
        9,
        False,
        layout_class=6,
        region_kind="postal_affiliation",
    )
    if change == "above":
        first.y1 += 12
    elif change == "separated":
        second.x0 = 122
    elif change == "other":
        second.layout_class = 7
    elif change == "number":
        text[0] = "D´"
    before = list(text)
    _recover_author_information_affiliations(text, [], [], [first, second])
    if change == "none":
        assert text[0] == "" and text[1].startswith("2 Département ")
        assert second.x0 == first.x0 and second.postal_row
    else:
        assert text == before


def test_split_vertical_segments_and_double_rules_never_join_adjacent_cells():
    limits = [40, 142, 186, 253]
    rows = [(31, 43), (45, 61), (61, 73), (73, 85)]
    items = [("l", (40, y), (253, y)) for y in (31, 43, 45, 61, 73, 85)]
    items.extend(
        ("l", (x, a), (x, b))
        for x in limits
        for a, b in [(31, 43), (45, 53), (53, 61), (61, 73), (73, 85)]
    )
    drawings = [dict(type="s", width=0.4, items=items)]
    words = [
        (x + 2, y + 1, x + 28, y + 9, word)
        for (y, _), row in zip(
            rows,
            [
                ("Subsystem", "Where", "Loss"),
                ("Cable", "Room", "0.38"),
                ("Cable", "Probe", "1.25"),
                ("Total", "Room", "1.63"),
            ],
        )
        for x, word in zip(limits, row)
    ]
    caption = [(40, 8, 240, 26)]
    result = list(ruled_cells(caption, drawings, words))
    assert result[0] == ("source_matrix", (40, 31, 253, 85))
    assert len(result) == 11
    assert ("source_table_text", (142.65, 45.65, 185.35, 60.35)) in result
    assert not list(
        ruled_cells(caption, drawings, words + [(130, 46, 147, 55, "crossed")])
    )
    items.remove(("l", (142, 53), (142, 61)))
    assert not list(ruled_cells(caption, drawings, words))


@pytest.mark.parametrize(
    "change", ["ok", "border", "split", "missing", "value", "crossed", "title"]
)
def test_two_level_header_above_closed_numeric_grid(change):
    from types import SimpleNamespace

    cuts = (10, 40, 90, 140, 190, 240)
    items = [("l", (10, y), (240, y)) for y in (30, 42, 54, 66, 78)]
    items += [
        ("l", (x, 42 if x in {90, 190} else 30), (x, 78))
        for x in cuts
        if change != "border" or x != 240
    ]
    if change == "split":
        items.append(("l", (90, 30), (90, 38)))
    values = [(63, 32, 109, 41, "First"), (165, 32, 210, 41, "Second")]
    values += [
        (x + 2, 44, x + 27, 53, label)
        for x, label in zip(cuts, ["Stage", "Active", "Temp", "Active", "Temp"])
        if not (x == 90 and change == "missing")
    ]
    values += [
        (x + 2, y, x + 20, y + 9, "3.2" if x != 190 or change != "value" else "xx")
        for y in [56, 68]
        for x in cuts[:-1]
    ]
    if change == "crossed":
        values.append((135, 56, 150, 65, "6"))
    caption = [
        line("Table A1.", 6, 88, 42),
        line("Losses", 100 if change == "title" else 53, 88, 140),
    ]
    page = SimpleNamespace(
        get_cdrawings=lambda: [dict(type="s", width=0.38, items=items)],
        get_text=lambda *args, **kwargs: values,
    )
    rows = list(
        physical_table_rows(page, caption, [dict(lines=caption, bbox=(6, 88, 193, 97))])
    )
    boxes = [rect for kind, rect in rows if kind == "source_table_text"]
    if change == "ok":
        assert len(boxes) == 7
        assert boxes[0] == (40.65, 30.65, 139.35, 41.35)
        assert boxes[-1] == (190.65, 42.65, 239.35, 53.35)
    else:
        assert not boxes


@pytest.mark.parametrize("change", ["column", "missing", "unit", "word", "caption"])
def test_ambiguous_rows_do_not_override_detector(change):
    block = matrix()
    title = [(46, 62, 83, 72)]
    if change == "column":
        block["lines"][6] = line("0.1", 111, 132, 10)
    elif change == "missing":
        block["lines"].pop()
    elif change == "unit":
        block["lines"][-1] = line("text", 210, 132)
    elif change == "word":
        block["lines"][3] = line("and", 170, 120)
    else:
        title = [(310, 62, 340, 72)]
    assert not list(aligned_measurements([block], title))


def column():
    rows = [line("Review A 10, 645 (1998).", 68, 10)]
    for i in range(5):
        rows.append(line(f"[{i+30}] J. Doe, A study", 50, 22 + 24 * i, 200))
        rows.append(line("of waves, Journal 32, 25 (1999).", 68, 34 + 24 * i))
    return {"bbox": (50, 10, 250, 139), "lines": rows}


@pytest.mark.parametrize("wrapped", [False, True])
def test_joined_bibliography_tail_restores_wrap_and_source_offsets(wrapped):
    first = Paragraph(100, 50, 50, 294, 100, 109, 9, False, region_kind="plain text")
    tail = Paragraph(89, 68, 68, 225, 89, 98, 9, wrapped, region_kind="plain text")
    head = "[11] C. A. Smith, D. Jones, and J. Black, Quantum sensing,"
    segments = [head + "  ", "   Rev. Mod. Phys. 89, 035002 (2017)."]
    if wrapped:
        tail.break_offsets = [len("   Rev. Mod. Phys.")]
    chars = [[1, 2], [3, 4]]
    assert _merge_adjacent_reference_tail_lines(segments, [], [], [first, tail], chars)
    assert first.brk and first.x1 == 294 and first.y0 == 89
    assert first.break_offsets == [len(head)] + (
        [len(head + " Rev. Mod. Phys.")] if wrapped else []
    )
    assert segments == [head + " Rev. Mod. Phys. 89, 035002 (2017).", ""]
    assert chars == [[1, 2, 3, 4], []]


def test_doi_and_next_superscript_number_are_not_one_reference():
    first = Paragraph(100, 50, 50, 294, 100, 109, 9, False, region_kind="plain text")
    tail = Paragraph(89, 50, 50, 225, 89, 98, 9, False, region_kind="plain text")
    segments = [
        "5A. G. Smith and B. Jones, Journal of Physics 86 (2012), 10.1016/j.2012.014.",
        "6V. von North and R. Green, Quantum systems, Journal 3, 021001 (2021).",
    ]
    assert not _merge_adjacent_reference_tail_lines(
        segments, [], [], [first, tail], [[], []]
    )
    assert segments[1].startswith("6V.") and not first.brk


def test_dated_column_keeps_continuation_and_numbered_note_separate():
    block = column()
    block["lines"][5] = line("[32] An extended note on", 50, 70)
    boxes = list(numbered_column_entries([block]))
    assert len(boxes) == 6
    assert boxes[0] == ("source_numbered_reference", (50, 10, 250, 19))
    assert boxes[3] == ("source_numbered_reference", (50, 70, 250, 91))
    assert all(a[1][3] < b[1][1] for a, b in zip(boxes, boxes[1:]))


@pytest.mark.parametrize("change", ["number", "flat", "dates", "margin", "rotated"])
def test_ambiguous_numbered_lists_do_not_become_citations(change):
    block = column()
    rows = block["lines"]
    if change == "number":
        rows[3]["spans"][0]["text"] = "[36] P. Author"
    elif change == "flat":
        for i in range(2, len(rows), 2):
            rows[i] = line("Jones (1999)", 50, rows[i]["bbox"][1])
    elif change == "dates":
        for row in rows[2::2]:
            row["spans"][0]["text"] = "details."
    elif change == "margin":
        rows[3] = line("[31] J. Doe, A study", 83, 46)
    else:
        rows[4]["dir"] = (0, -1)
    assert not list(numbered_column_entries([block]))


def test_caption_can_extend_beyond_the_double_rule():
    label = line("TABLE S2. Parameters for the data in Fig. S3.", 145, 60, 330)
    rules = [
        {"type": "s", "width": 0.5, "items": [("l", (155, y), (465, y))]}
        for y in (72, 74)
    ]
    assert list(caption_above_rules([label], rules)) == [
        ("source_table_caption", label["bbox"])
    ]
    assert not list(caption_above_rules([label], rules[:1]))
    label["bbox"] = (45, 60, 375, 69)
    assert not list(caption_above_rules([label], rules))


def test_centered_label_wider_second_line_must_be_close_and_aligned():
    rows = [
        line("TABLE VI", 285, 57, 40),
        line("COMPARISON OF MEASURED POWER AND FREQUENCY LIMITS", 55, 69, 500),
    ]
    assert list(centered_table_headings(rows)) == [
        ("source_table_caption", (55, 57, 555, 78))
    ]
    assert list(physical_table_rows(None, rows)) == list(centered_table_headings(rows))
    rows[1]["bbox"] = (93, 69, 555, 78)
    assert not list(centered_table_headings(rows))
    rows[1]["bbox"] = (55, 91, 555, 100)
    assert not list(centered_table_headings(rows))
    rows[1] = line("An unrelated line of text about the measurements.", 55, 69, 500)
    assert not list(centered_table_headings(rows))


def test_clipped_prose_can_share_a_source_block_with_other_paragraphs():
    rows = [
        line("We can prove that the sum of every term has a", 54, 51, 508),
        line("trace that is a polynomial.", 54, 63, 182),
        line("Another paragraph begins here.", 65, 77, 290),
    ]
    blocks = [{"bbox": (54, 51, 562, 86), "lines": rows}]
    detected = [
        _LayoutDetection(2, "plain text", (66, 715, 562, 740), 0.68),
        _LayoutDetection(3, "isolate_formula", (66, 715, 562, 740), 0.95),
        _LayoutDetection(4, "plain text", (66, 670, 562, 703), 0.88),
    ]
    _restore_clipped_text_edges(blocks, detected, 612, 792, 1, 1)
    assert detected[0].bounds == (53, 715, 562, 740)
    assert detected[1].bounds == (66, 715, 562, 740)
    assert detected[2].bounds == (66, 670, 562, 703)


def test_a_label_uses_the_first_ink_after_a_stationary_icon():
    space = PageSpace(Box(0, 0, 600, 800))
    space.reserve(3, Box(53, 500, 114, 508))
    assert space.label_origin(3, 50.5, 8) == 50.5
    space.reserve(None, Box(40, 499, 50.65, 509))
    assert space.label_origin(3, 50.5, 8) == 53
    assert space.label_origin(3, 51, 8) == 51
    space.reserve(3, Box(53, 490, 114, 498))
    assert space.label_origin(3, 50.5, 8) == 50.5


@pytest.mark.parametrize("style", ["dot", "raised"])
def test_ordered_references_with_separate_number_spans(style):
    block = column()
    block["lines"][0] = line("References", 50, 10)
    for i, row in enumerate(block["lines"][1::2], 30):
        if style == "dot":
            row["spans"] = [{"text": f"{i}. Doe, J. A study", "size": 9}]
        else:
            row["spans"] = [
                {"text": str(i), "size": 6},
                {"text": "J. Doe, A study", "size": 9},
            ]
    assert len(list(numbered_column_entries([block]))) == 5
    block["lines"][1]["spans"][0]["text"] = "1.5"
    assert not list(numbered_column_entries([block]))


def test_dense_series_do_not_absorb_the_caption_or_next_section():
    rows = [line("Expansion coefficients:", 60, 100, 115)]
    rows.extend(line("+ 123456789012345", 70, 125 + 30 * i, 125) for i in range(13))
    rows.append(line("APPENDIX C", 102, 590, 90))
    series = list(dense_series_rows([dict(lines=rows)], 612, 792))
    assert series[0] == ("publisher_text", rows[0]["bbox"])
    assert series[1][0] == "source_matrix" and series[1][1] == (0, 110.5, 306, 588.5)
    assert len(series) == 2
    rows.insert(4, line("This is ordinary prose.", 70, 211, 150))
    assert not list(dense_series_rows([dict(lines=rows)], 612, 792))
    assert not list(dense_series_rows([dict(lines=rows[:4])], 612, 792))


def test_column_width_prose_ending_in_an_equation_lead_in():
    row = line("We give the result for the ratio in this form:", 42, 160, 251)
    d = _LayoutDetection(4, "plain text", (42, 621, 286, 633), 0.82)
    blocks = [{"bbox": row["bbox"], "lines": [row]}]
    detected = [d]
    _restore_clipped_text_edges(blocks, detected, 612, 792, 1, 1)
    assert detected[0].bounds == (41, 621, 294, 633)
    row["spans"][0]["text"] = "The value follows from this equation x = 4, as:"
    detected = [d]
    _restore_clipped_text_edges(blocks, detected, 612, 792, 1, 1)
    assert detected[0] == d


def test_isolated_prose_recovered_only_inside_matching_detection():
    row = line(
        "We use the perturbation theory and the expression for x is", 64, 324, 368
    )
    blocks = [{"bbox": row["bbox"], "lines": [row]}]
    detected = [
        _LayoutDetection(2, "plain text", (152, 455, 402, 470), 0.59),
        _LayoutDetection(3, "plain text", (145, 448, 401, 470), 0.80),
    ]
    _restore_clipped_text_edges(blocks, detected, 612, 792, 1, 1)
    assert detected[0].bounds == (63, 455, 433, 470)
    assert detected[1].bounds == (145, 448, 401, 470)


def test_caption_margin_repair_uses_both_edges_of_a_labelled_block():
    rows = [
        line(
            "Extended Data Fig. 1 | A detailed schematic of the output circuit in the setup.",
            40,
            216,
            507,
        ),
        line("High power output.", 40, 226, 74),
    ]
    blocks = [{"bbox": (40, 216, 547, 235), "lines": rows}]
    detected = [_LayoutDetection(5, "figure_caption", (44, 557, 538, 576), 0.88)]
    _restore_clipped_text_edges(blocks, detected, 612, 792, 1, 1)
    assert detected[0].bounds == (39, 557, 548, 576)
    detected = [_LayoutDetection(5, "figure_caption", (44, 557, 538, 576), 0.88)]
    rows[0]["spans"][0][
        "text"
    ] = "A detailed schematic of the output circuit in the setup."
    _restore_clipped_text_edges(blocks, detected, 612, 792, 1, 1)
    assert detected[0].bounds == (44, 557, 538, 576)


@pytest.mark.parametrize(
    "change", ["none", "different-row", "equation", "other-column", "body", "font"]
)
def test_centered_heading_with_separate_label_can_recover_both_clipped_words(change):
    rows = [
        line("C.", 128, 654, 10),
        line("Local Phase and Frequency Stability Measurements", 152, 654, 336),
    ]
    if change == "different-row":
        rows[1]["bbox"] = (152, 643, 488, 652)
    elif change == "equation":
        rows[1]["spans"][0]["text"] = "Example with a formula x = 2"
    elif change == "other-column":
        rows[1]["bbox"] = (300, 654, 488, 663)
    elif change == "font":
        rows[1]["spans"][0]["font"] = "Another"
    kind = "plain text" if change == "body" else "title"
    block = {"bbox": (128, 654, 488, 663), "lines": rows}
    detected = [_LayoutDetection(3, kind, (186, 129, 440, 138), 0.88)]
    _restore_clipped_text_edges([block], detected, 612, 792, 1, 1)
    assert detected[0].bounds == (
        (127, 129, 489, 138) if change == "none" else (186, 129, 440, 138)
    )


@pytest.mark.parametrize(
    "change", ["none", "title", "number", "date", "italic", "rotation", "lead"]
)
def test_only_complete_columns_of_venue_records_keep_their_rows(change):
    rows = [line("References", 55, 10, 180)]
    for i in range(1, 7):
        row = line("", 50, 10 + 12 * i, 200)
        row["spans"] = [
            {"text": f"{i}. J. A. Smith, G. Jones, "},
            {"text": "Journal of Physics", "flags": 2},
            {"text": ", 7, 124 (2020)."},
        ]
        rows.append(row)
    mid = rows[3]["spans"]
    if change == "title":
        mid[0]["text"] += "An experimental study, "
    elif change == "number":
        mid[0]["text"] = "4. J. Smith, "
    elif change == "italic":
        mid[1]["flags"] = 0
    elif change == "date":
        mid[2]["text"] = ", forthcoming."
    elif change == "rotation":
        rows[3]["dir"] = (0, -1)
    elif change == "lead":
        rows[0]["spans"][0]["text"] = "The following names were recorded"
    result = list(numbered_venue_rows([{"bbox": (50, 10, 250, 91), "lines": rows}]))
    assert result == (
        [("publisher_identity", (50, 22, 250, 91))] if change == "none" else []
    )


def test_figure_group_heading_requires_a_table_and_unoccupied_baseline():
    rows = [line("Figs. 3a and 4b", 50, 30, 100), line("Fig. 6", 50, 66, 35)]
    rows.extend(line(str(i), 50 + 48 * (i % 3), 42 + 36 * (i // 3)) for i in range(6))
    block = {"bbox": (50, 30, 190, 87), "lines": rows}
    title = [(40, 10, 210, 22)]
    assert list(grouped_figure_labels([block], title)) == [
        ("source_table_text", row["bbox"]) for row in rows[:2]
    ]
    assert not list(grouped_figure_labels([block], []))
    rows.append(line("3", 145, 66))
    assert not list(grouped_figure_labels([block], title))


def test_centered_team_is_preserved_but_institution_is_eligible():
    team = line("Observatory Research Team", 60, 12, 150)
    address = line("National Center, York 12345, USA", 40, 24, 190)
    block = {"bbox": (40, 12, 230, 33), "lines": [team, address]}
    assert list(author_directory_rows([block])) == [
        ("publisher_identity", team["bbox"]),
        ("source_affiliation", address["bbox"]),
    ]
    address["bbox"] = (66, 24, 256, 33)
    assert not list(author_directory_rows([block]))
