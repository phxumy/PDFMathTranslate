"""Regression examples for author rows, adjacent captions and inline limits."""

from types import SimpleNamespace

import pytest
from test_cm_prose_and_region_recovery import run

from pdf2zh.converter import (
    OpType,
    _compact_reference_size,
    _inline_script_offsets,
    _is_identifier_header,
    _join_group_membership,
    _metric_comparison_row,
    _numeric_column_headings,
    _should_bridge_formula_inline_script,
    _split_inline_formula_items,
    _table_description_columns,
    _table_line_cells,
    _wrapped_table_label_pairs,
)
from pdf2zh.high_level import _LayoutDetection, _recover_caption_line_bounds
from pdf2zh.identity_layout import (
    email_byline_rows,
    front_matter_rows,
    marked_byline_rects,
)
from pdf2zh.line_breaking import is_protected_literal_only
from pdf2zh.translation_policy import (
    ROLE_PRESERVE,
    ROLE_REFERENCE,
    ROLE_TRANSLATE,
    DocumentTranslationPolicy,
    SourceSegment,
    is_correspondence_names,
    is_running_header_segment,
)
from pdf2zh.translation_quality import has_suspicious_english_residue


def _line(text, x, y, width=160, size=10, font="Roman"):
    return dict(
        bbox=(x, y - size, x + width, y + 1),
        spans=[dict(text=text, size=size, origin=(x, y), font=font)],
    )


def test_repeated_name_and_email_columns_do_not_preserve_the_addresses():
    first = dict(
        lines=[
            _line("Alice F. Green", 25, 60),
            _line("a@example.org", 220, 60),
            _line("School of Mathematics", 25, 72, font="Times-Italic"),
            _line("North University, Nevada", 25, 84, font="Times-Italic"),
        ]
    )
    second = dict(
        lines=[
            _line("Andr´e Smith", 25, 114),
            _line("b@example.org", 220, 114),
        ]
    )
    assert not list(email_byline_rows([first]))
    rows = list(email_byline_rows([first, second]))
    assert [kind for kind, _ in rows] == [
        "publisher_identity",
        "publisher_identity",
        "contact_affiliation",
        "publisher_identity",
        "publisher_identity",
    ]
    assert rows[2][1] == (25, 62, 185, 85)
    second["lines"][1]["spans"][0]["origin"] = (220, 125)
    assert not list(email_byline_rows([first, second]))


def test_single_byline_needs_an_elevated_marker_and_matching_address():
    author = _line("Alice T. Wilson", 35, 85)
    author["spans"].append(dict(text="2", size=7, origin=(135, 81)))
    address = _line("2 Department of Engineering", 35, 101)
    blocks = [dict(lines=[author]), dict(lines=[address])]
    assert list(front_matter_rows(blocks, 750)) == [
        ("publisher_identity", author["bbox"])
    ]
    address["spans"][0]["text"] = "1 Department of Engineering"
    assert not list(front_matter_rows(blocks, 750))
    address["spans"][0]["text"] = "2 Results and discussion"
    assert not list(front_matter_rows(blocks, 750))


def test_single_centered_author_and_italic_address_share_a_marker_and_date():
    author = _line("Alice Lee", 275, 85, 50)
    author["spans"].append(dict(text="1", size=7, origin=(320, 81)))
    address = _line(
        "Department of Physics, West University, CA 92200",
        150,
        100,
        300,
        9,
        "NimbusRomNo9L-ReguItal",
    )
    address["spans"].insert(0, dict(text="1", size=6, origin=(150, 96)))
    date = _line("(Dated: October 4, 2018)", 230, 112, 140, 9)
    blocks = [dict(lines=[author]), dict(lines=[address, date])]
    rows = dict(front_matter_rows(blocks, 750))
    assert rows["publisher_identity"] == author["bbox"]
    assert rows["postal_affiliation"] == address["bbox"]
    assert rows["publication_dates"] == date["bbox"]
    author["bbox"] = (360, 75, 410, 86)
    assert "publisher_identity" not in dict(front_matter_rows(blocks, 750))
    author["bbox"] = (275, 75, 325, 86)
    address["spans"][0]["text"] = "2"
    assert "publisher_identity" not in dict(front_matter_rows(blocks, 750))


@pytest.mark.parametrize("prefix", ["", "(%) (%) ", "(%)(%)"])
def test_numeric_baseline_comparison_headers_are_not_reflowed(prefix):
    shorthand = "ABC " + "ABC vs H. " * 4
    assert _metric_comparison_row(prefix + shorthand)
    assert not _metric_comparison_row(prefix + "ABC ABC vs H.")
    assert not _metric_comparison_row("We compare " + shorthand)
    assert not _metric_comparison_row(shorthand + "is reported")
    assert not _metric_comparison_row(shorthand.replace("ABC vs", "XYZ vs", 1))


@pytest.mark.parametrize(
    "math,prose,split",
    [
        ("ΔH. ΔH", "The rise of {v0} is significant here.", True),
        ("ΔH. ΔT", "The rise of {v0} is significant here.", False),
        ("ΔH.ΔH", "The rise of {v0} is significant here.", False),
        ("ΔH. ΔH", "First author {v0} Miller.", False),
        ("3. 3", "The value of {v0} is significant here.", False),
        ("[Q. Q]", "The notation for {v0} is defined here.", False),
    ],
)
def test_sentence_period_between_repeated_variables_requires_prose_and_a_gap(
    math, prose, split
):
    chars = run(math, size=10, font="MTMI")
    period = next(c for c in chars if c.get_text() == ".")
    period.fontname = "NimbusRomNo9L-Regu"
    props = SimpleNamespace(size=10, layout_class=5, region_kind="plain text")
    segments, formulas, lines, offsets, ids, glyphs = (
        [prose],
        [chars],
        [[]],
        [3],
        [0],
        [[]],
    )
    _split_inline_formula_items(
        segments, formulas, lines, offsets, ids, [props], glyphs
    )
    assert segments == [prose.replace("{v0}", "{v0}. {v1}") if split else prose]
    assert len(formulas) == len(lines) == len(offsets) == len(ids) == 1 + split
    if split:
        assert formulas == [chars[:2], chars[3:]]
        assert glyphs == [[period]]
        assert offsets == [3, 3]
    else:
        assert formulas == [chars] and glyphs == [[]]


def test_unmarked_author_row_must_be_anchored_to_an_institution():
    rows = [
        (40, 151, 421, 164, "Albert Q. Smith, Maria A. Clark, and Elena R. Long"),
        (40, 170, 470, 180, "Department of Physics, University of New York"),
    ]
    page = SimpleNamespace(
        number=0,
        rotation=0,
        rect=SimpleNamespace(width=550, height=750),
        get_links=lambda: [],
        get_text=lambda *args, **kwargs: rows,
    )
    assert marked_byline_rects(page) == ((40, 586, 421, 599),)
    rows[0] = (*rows[0][:4], "Climate Models")
    assert not marked_byline_rects(page)
    rows[0] = (*rows[0][:4], "Alice Green")
    rows.append((40, 191, 480, 202, "Correspondence: Alice Green (a@example.org)"))
    assert marked_byline_rects(page) == ((40, 586, 421, 599),)


def test_bare_handles_and_recipient_records_exclude_narrative_sentences():
    assert is_protected_literal_only("@alpha-team_3")
    assert not is_protected_literal_only("@alpha-team wrote the manuscript")
    assert is_correspondence_names("J. Smith ([[PDF2ZH_FLOW_1]])")
    assert is_correspondence_names("Olivia White (o@example.org)")
    assert not is_correspondence_names("Read all related studies ([[PDF2ZH_FLOW_2]])")
    policy = DocumentTranslationPolicy()
    record = "FUND: Alice (A2/22/AB.C), Bob (RE-2022_10) and Teresa (Project-2021)"
    assert policy.plan_segment(SourceSegment(2, record)).parts[0].role == ROLE_PRESERVE
    text = record.replace("A2/22/AB.C", "fellowship A2/22/AB.C")
    assert policy.plan_segment(SourceSegment(3, text)).parts[0].role == ROLE_TRANSLATE


def test_compatible_names_do_not_exempt_untranslated_acknowledgement_prose():
    names = "A. Li, I. Zhang, T. Do{v1}ring, F. Wilson, and C. Baker"
    src = (
        "Many thanks to " + names + " for their help with the design of our new system."
    )
    dst = "感谢 " + names.replace(", and", " 和") + " 协助设计我们的新系统。"
    assert not has_suspicious_english_residue(src, dst)
    assert has_suspicious_english_residue(src, dst.replace("I. Zhang, ", ""))
    assert has_suspicious_english_residue(
        src, "感谢 " + names + " for their help with the design of our new system."
    )


def test_bare_surnames_are_a_header_only_on_continuation_pages_in_the_margin():
    values = dict(
        index=0,
        text="Smith, Jones, Hart and Taylor",
        page_index=3,
        y0=744.02,
        y1=754.02,
        page_height=792,
        size=10,
    )
    assert is_running_header_segment(SourceSegment(**values))
    for change in (
        dict(page_index=0),
        dict(y0=450, y1=460),
        dict(text="Sources, methods and results"),
    ):
        assert not is_running_header_segment(SourceSegment(**(values | change)))


def test_publisher_name_does_not_turn_a_reference_list_into_a_postal_address():
    text = (
        "[1] A. Dean and C. Jones, Modelling Climate (North University Press, York, 2005). "
        "[2] B. Taylor, Nature 54, 112 (2020). [3] A. Smith, Science 45, 162 (2001)."
    )
    parts = (
        DocumentTranslationPolicy()
        .plan_segment(SourceSegment(0, text, page_index=4))
        .parts
    )
    assert [p.role for p in parts] == [ROLE_REFERENCE] * 3
    assert "".join(p.text for p in parts) == text


def test_adjacent_numbered_captions_split_without_dividing_a_single_caption():
    a = _line("Figure 3.4.1: Energy versus time.", 10, 310, width=255)
    b = _line("Figure 3.4.2: Pulse width.", 280, 310, width=212)
    page = SimpleNamespace(
        rect=SimpleNamespace(height=700, width=550),
        get_text=lambda *args: {"blocks": [{"lines": [a, b]}]},
    )
    boxes = [_LayoutDetection(3, "figure_caption", (9, 388, 540, 401), 0.95)]
    left, right = _recover_caption_line_bounds(boxes, page, 700, 550)
    assert left.bounds[2] < right.bounds[0] == 280
    assert left.value != right.value and left.class_name == right.class_name
    b["spans"][0]["text"] = "compared to Figure 3.4.2."
    assert len(_recover_caption_line_bounds(boxes, page, 700, 550)) == 1


def test_identifier_header_requires_alignment_and_an_independent_mention():
    labels = ["lib-x", "mlpack", "simkit", "plotter"]
    header = sum(
        (run(label, x=10 + 55 * i, y=300) for i, label in enumerate(labels)), []
    )
    rows = [header]
    for y in (280, 260):
        rows.append(sum((run("1.25", x=12 + i * 55, y=y) for i in range(4)), []))
    assert not _is_identifier_header(header, rows, header)
    mentions = run(" ".join(labels), x=12, y=220)
    assert _is_identifier_header(header, rows, header + mentions)
    assert not _is_identifier_header(header, [header, [], []], header + mentions)


def test_pre_wrap_short_reference_reflows_only_to_improve_final_font_size():
    def fit(widths):
        return _compact_reference_size(
            widths, size=8, width=100, height=17.6, default_line_height=1.4
        )

    assert 7.1 < fit([21] * 10) < 8
    assert fit([20] * 10) == 8
    assert fit([120, 30, 20]) == 8


def test_deep_sum_limits_get_extra_leading_but_ordinary_scripts_do_not():
    ops = [dict(type=OpType.TEXT, lidx=0, dy=-8.3, size=5.6)]
    opts = dict(count=3, size=8, leading=1.4, scale=1.0)
    offsets, scale = _inline_script_offsets(ops, height=50, **opts)
    assert scale == 1 and offsets[1] >= 16
    assert offsets[2] - offsets[1] == pytest.approx(11.2)
    offsets, scale = _inline_script_offsets(ops, height=33, **opts)
    assert (offsets[-1] + 11.2) * scale <= 33.001
    ops[0]["dy"] = -2.2
    assert _inline_script_offsets(ops, height=33, **opts) == (None, 1)


def test_inline_fraction_requires_clearance_on_both_sides_of_its_baseline():
    bars = [dict(type=OpType.LINE, lidx=1, x=40, xlen=12, dy=2, ylen=0, linewidth=0.5)]
    glyphs = [dict(type=OpType.TEXT, lidx=1, x=43, dy=y, size=10) for y in (7, -7)]
    opts = dict(count=3, size=10, leading=1.3, height=56, scale=1.0)
    offsets, scale = _inline_script_offsets(bars + glyphs, **opts)
    assert scale == 1.0 and offsets[1] > 18 and offsets[2] - offsets[1] > 18
    bars[0]["x"] = 84
    assert _inline_script_offsets(bars + glyphs, **opts) == (None, 1.0)


@pytest.mark.parametrize(
    "symbol, font, accepted",
    [
        ("∈", "Symbol", True),
        ("g", "AdvP00AC12", True),
        ("g", "Times", False),
    ],
)
def test_group_operand_must_remain_after_membership(symbol, font, accepted):
    opening = run("{", x=10, y=120, size=10)
    left = run("Ai}", x=14.5, y=120, size=10)
    sign = run(symbol, font=font, x=28.4, y=120, size=10)
    right = run("SO(4)", x=33.5, y=120, size=10)
    texts = ["The operators {{v0} SO(4) have a symmetry."]
    boxes = [left + sign]
    others = [opening + right]
    _join_group_membership(texts, boxes, [0], [SimpleNamespace(size=10)], others)
    assert ("SO(4)" not in texts[0]) == accepted
    if accepted:
        assert texts == ["The operators {v0} have a symmetry."]
        assert boxes[0] == opening + left + sign + right and not others[0]


def test_stacked_power_and_index_need_a_shared_base_and_horizontal_overlap():
    base = run("σ", x=80, y=200, font="MTMI", size=10)[0]
    power = run("2", x=85.6, y=203.5, size=7.5)[0]

    def check(index, kind="plain text"):
        return _should_bridge_formula_inline_script(
            [base, power], power, index, 10, 4, 2, "plain text", kind
        )

    lowered = run("j", x=84.6, y=197.3, size=7.5)[0]
    assert check(lowered)
    assert not check(lowered, "figure_caption")
    assert not check(run("s", x=91, y=197.3, size=7.5)[0])
    assert not check(run("s", x=85, y=203.5, size=7.5)[0])
    assert not check(run("s", x=85, y=187, size=7.5)[0])


def test_table_parameter_values_have_their_own_repeated_columns():
    rows = []
    for i, label in enumerate(["Cref", "A", "B", "D"]):
        y = 600 - 12 * i
        rows.append(
            run(label, x=40, y=y)
            + run("280 ppmv", x=65, y=y)
            + run("Sample concentration", x=124, y=y)
            + run("T", x=218, y=y, font="MTMI")
            + run("3", x=224, y=y - 1, size=6)
        )
    anchors = _table_description_columns(rows)
    assert 65 in anchors
    assert [
        "".join(c.get_text() for c in cell)
        for cell in _table_line_cells(rows[0], anchors)
    ][:2] == ["Cref", "280ppmv"]


def test_short_column_headings_keep_their_positions_only_with_repeated_values():
    header = sum(
        (
            run(label, x=15 + i * 34, y=300)
            for i, label in enumerate(("Parameter", "Sites", "Pairs", "Mean", "Median"))
        ),
        [],
    )
    values = [
        sum((run("3.2", x=16 + i * 34, y=y) for i in range(1, 5)), [])
        for y in (280, 260)
    ]
    assert not _numeric_column_headings([header, values[0]])
    assert not _numeric_column_headings([header, [], []])
    # The first label must also be separated from the next by a real gap.
    header = sum(
        (
            run(label, x=15 + i * 42, y=300)
            for i, label in enumerate(("Name", "Sites", "Pairs", "Mean", "Median"))
        ),
        [],
    )
    values = [
        sum((run("3.2", x=16 + i * 42, y=y) for i in range(1, 5)), [])
        for y in (280, 260)
    ]
    assert len(_numeric_column_headings([header, *values])) == 5


def test_broken_parenthesis_in_table_requires_position_and_closure():
    before = run("(North Point–", x=40, y=640)
    after = run("South Point)", x=40, y=630)
    assert _wrapped_table_label_pairs([before, after]) == {id(after[0]): id(before[0])}
    assert not _wrapped_table_label_pairs([before, after[:-1]])
    assert not _wrapped_table_label_pairs([before, run("West)", x=130, y=630)])
