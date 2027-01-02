"""Tables, code examples and labelled mathematical objects in source coordinates."""

from types import SimpleNamespace

import pytest

from pdf2zh.code_blocks import _isolated_program
from pdf2zh.formula_geometry import (
    integral_script_regions,
    layered_kets,
    layered_state_groups,
    named_radicals,
    paired_script_ids,
)
from pdf2zh.layered_equations import attach_vector_state_bars
from pdf2zh.table_geometry import (
    aligned_measurements,
    bulleted_descriptions,
    identifier_columns,
    scientific_value_columns,
)
from test_cm_prose_and_region_recovery import run


def line(s, x, y, width=32, font="Roman"):
    box = (x, y, x + width, y + 9)
    return {"spans": [{"text": s, "font": font, "bbox": box}], "bbox": box}


@pytest.mark.parametrize(
    "change", ["normal", "no_caption", "offset", "intruder", "overlap", "incomplete"]
)
def test_sparse_units_do_not_close_the_diagonal_gaps(change):
    lines = []
    for i in range(3):
        y = 60 + 13 * i
        lines.append(line("x" + str(i), 6, y, 16))
        for j in range(5):
            if i == j:
                continue
            x = 28 + 43 * j
            if change == "offset" and i == 2:
                x += 6
            lines.append(line(str(i + j + 1) + " GHz", x, y))
    if change == "intruder":
        lines[3]["spans"][0]["text"] = "maximum"
    if change == "incomplete":
        lines.pop()
    if change == "overlap":
        lines[-1]["bbox"] = lines[-2]["bbox"]
    block = {"lines": lines, "bbox": (6, 60, 242, 95)}
    titles = [] if change == "no_caption" else [(4, 27, 238, 36)]
    result = list(aligned_measurements([block], titles))
    assert result == ([("source_matrix", block["bbox"])] if change == "normal" else [])


@pytest.mark.parametrize(
    "change",
    [
        "normal",
        "one",
        "rotated",
        "header",
        "unraised",
        "drift",
        "excluded",
        "empty_gap",
    ],
)
def test_scientific_notation_column_requires_repeated_raised_powers(change):
    classes = {}
    all_chars = []
    numbers = []
    for i in range(2):
        y = 100 - 13 * i
        x = 80 if i and change == "drift" else 60
        label = run("Gain", 17, y, "Text", 10)
        if i and change == "empty_gap":
            label[-1].x1 = x - 0.5
        value = run("3×10", x, y, "Text", 10)
        power = run("−3", value[-1].x1, y + 4, "Text", 7)
        if change == "unraised" and i:
            power[-1].y0 = y
        if change == "rotated" and i:
            power[0].matrix = (0, 1, -1, 0, 0, 0)
        row = label + value + power
        classes.update({id(c): i + 1 for c in row})
        all_chars += row
        numbers += value + power
        if change == "one":
            break
    kinds = {1: "table_cell", 2: "plain text" if change == "header" else "table_cell"}
    excluded = {id(numbers[-1])} if change == "excluded" else set()
    before = classes.copy()
    found = scientific_value_columns(all_chars, classes, kinds, excluded)
    assert found == (set(map(id, numbers)) if change == "normal" else set())
    assert classes == before


@pytest.mark.parametrize(
    "change",
    ["normal", "missing", "mixed", "staggered", "double", "title", "no_labels"],
)
def test_bullets_stay_separate_from_translated_column_descriptions(change):
    data = []
    name_boxes = []
    for i in range(4):
        y = 70 + 22 * i
        desc = line("Set the default value", 131, y, 120)
        if change == "staggered" and i == 2:
            desc = line("Other format", 139, y, 90)
        if change == "mixed" and i == 1:
            desc["dir"] = (0, 1)
        if change != "no_labels":
            data.append(line("Category", 34, y, 50))
            name_boxes.append(data[-1]["bbox"])
        if i or change != "missing":
            data.append(line("•", 116, y, 4))
        data.append(desc)
        if i == 0:
            data.append(line("for this row only", 131, y + 10, 84))
        if not i and change == "double":
            data.append(line("Another paragraph", 133, y, 92))
    got = list(
        bulleted_descriptions(data, [] if change == "title" else [(28, 32, 240, 43)])
    )
    if change == "normal":
        assert got[0][0] == "source_matrix"
        assert got[1:5] == [("source_table_text", box) for box in name_boxes]
        assert got[5] == ("source_table_text", (131, 70, 251, 89))
        assert len(got) == 9
    else:
        assert not got


@pytest.mark.parametrize(
    "change", ["normal", "roman", "few", "noun", "column", "rotated"]
)
def test_monospace_names_do_not_move_with_wrapped_explanations(change):
    data = [line("Operator", 24, 45, font="Italic")]
    for i, key in enumerate(["read_out", "prepare", "apply", "store"]):
        if i == 3 and change == "few":
            break
        if i == 0 and change == "noun":
            key = "read"
        y = 55 + 22 * i
        identifier = line(
            key, 24, y, 60, font="Roman" if change == "roman" else "Courier"
        )
        if i and change == "rotated":
            identifier["dir"] = (0, 1)
        data.extend(
            (
                identifier,
                line(
                    "Select this entry",
                    118 if i and change == "column" else 110,
                    y,
                    100,
                ),
            )
        )
    data.append(line("and then continue", 110, 65, 110))
    got = list(identifier_columns(data))
    if change == "normal":
        assert got[0] == ("publisher_text", data[0]["bbox"])
        assert got[1] == ("source_matrix", data[1]["bbox"])
        assert got[2] == ("source_table_text", (110, 55, 220, 74))
        assert len(got) == 9
    else:
        assert not got


@pytest.mark.parametrize(
    "s,protect",
    [
        ("t = lib.transform(x)", True),
        ("out = solve(data, grid)", True),
        ("s =\nlib.phase(\nxs, ys)", True),
        ("x = f(z)", False),
        ("x = cos(y)", False),
        ("x = max(a, b)", False),
        ("x = temperature", False),
        ("The result is t = solve(data, grid).", False),
        ("quantity = an ordinary English sentence", False),
        ("x = solve(a, b", False),
    ],
)
def test_code_block_needs_both_program_evidence_and_a_listing_face(s, protect):
    rows = [
        line(t, 10, 28 + i * 10, font="Courier") for i, t in enumerate(s.splitlines())
    ]
    assert _isolated_program({"lines": rows}) is protect
    rows[0]["spans"][0]["font"] = "Body"
    assert not _isolated_program({"lines": rows})


@pytest.mark.parametrize(
    "variant", ["normal", "missing", "second", "rotation", "regular", "table_neighbor"]
)
def test_paired_text_indices_require_one_math_base_and_an_opposite_row(variant):
    base = run("A", 19, 100, "Text-Italic", 10)
    high = run("inr", 23.5, 103, "Body", 7)
    low = run("out", 23.5, 97.5, "Body", 7)
    if variant == "missing":
        low = []
    if variant == "regular":
        base[0].fontname = "Roman"
    if variant == "second":
        base += run("Q", 18, 100, "Italic", 10)
    if variant == "rotation":
        low[0].matrix = (0, 1, -1, 0, 0, 0)
    rows = base + high + low
    classes = {id(c): 2 for c in high}
    if variant == "table_neighbor":
        classes.update({id(c): 4 for c in low})
    result = paired_script_ids(
        rows, classes, {2: "formula_annotation", 4: "plain text"}
    )
    assert result == (set(map(id, rows)) if variant == "normal" else set())


@pytest.mark.parametrize(
    "mode", ["plain", "twin", "rotate", "baseline", "neighbor", "other", "occluded"]
)
def test_integral_limit_across_detector_edge_requires_isolated_matching_digit(mode):
    integral = run("∫", 20, 100, "Math", 10)
    high = run("T", 24.5, 106, "Body", 6)
    low = run("0", 24.5, 96, "Body", 6)
    if mode == "twin":
        high += run("1", 25, 106, "Body", 6)
    if mode == "rotate":
        high[0].matrix = (0, 1, -1, 0, 0, 0)
    if mode == "baseline":
        low[0].y0 = 100
    if mode == "neighbor":
        low += run("2", 27.2, 96, "Body", 6)
    if mode == "occluded":
        low[0]._pdf2zh_scan_fragment = True
    if mode == "other":
        low[0].x0 += 3
    expected = {id(low[0]): 3} if mode == "plain" else {}
    assert integral_script_regions({3: integral + high, 5: low}) == expected


@pytest.mark.parametrize("label", ["01", "10", "000101", "00011111", "17", "42", "ab"])
def test_layered_ket_only_accepts_multi_digit_binary_states(label):
    row = run("|" + label + "⟩", 10, 90, "Math", 10)
    result = layered_kets({4: [*row[1:-1], row[0], row[-1]]}, set())
    if set(label) <= {"0", "1"}:
        assert len(result) == 1 and result[0].glyphs == tuple(row)
    else:
        assert not result


@pytest.mark.parametrize("label", ["1001", "01", "10", "2", "3", "4", "7", "62", "19"])
def test_printed_bar_moves_with_binary_register_or_single_digit_only(label):
    letters = run(label, 10.6, 100, "Body", 10)
    end = run("⟩", letters[-1].x1 + 0.1, 100, "Math", 10)
    text = ["Measure " + label + "{v0} here."]
    runs = [end]
    rules = [[]]
    anchor = SimpleNamespace(region_kind="plain text", break_offsets=[])
    attach_vector_state_bars(
        [(7, (10, 98, 10.4, 108))], text, [anchor], runs, [0], rules, letters + end
    )
    if len(label) == 1 or set(label) <= {"0", "1"}:
        assert text == ["Measure {v0} here."] and runs == [letters + end]
        assert len(rules[0]) == 1 and rules[0][0]._pdf2zh_fraction_marker == 7
    else:
        assert not rules[0] and text[0].startswith("Measure " + label)


@pytest.mark.parametrize(
    "defect", ["duplicate", "skewed", "scan", "masked", "wrong_owner", "in_word"]
)
def test_ambiguous_vector_state_does_not_consume_the_previous_digit(defect):
    state = run("01", 10.6, 90, "Body", 10)
    end = run("⟩", 19.8, 90, "Math", 10)
    bars = [(1, (10, 88, 10.4, 98))]
    if defect == "duplicate":
        bars.append((2, (10.1, 88, 10.5, 98)))
    if defect == "skewed":
        end[0].matrix = (1, 0, 0.13, 1, 0, 0)
    if defect == "scan":
        state[0]._pdf2zh_scan_fragment = True
    if defect == "masked":
        state[-1]._pdf2zh_layout_class = 0
    original = "v01{v0} was assigned" if defect == "in_word" else "State 01{v0}."
    text = [original]
    runs = [list(end)]
    lines = [[]]
    kind = "table_cell" if defect == "wrong_owner" else "plain text"
    attach_vector_state_bars(
        bars,
        text,
        [SimpleNamespace(region_kind=kind, break_offsets=[])],
        runs,
        [0],
        lines,
        state + end,
    )
    assert text == [original] and lines == [[]] and runs == [end]


@pytest.mark.parametrize(
    "change", ["normal", "short", "incomplete", "shared", "duplicate", "excluded"]
)
def test_braced_state_group_has_one_owner_per_vertical_path(change):
    row = run("{a⟩,b⟩}", 10, 90, "Math", 10)
    for j, c in enumerate(row):
        delta = 1 if 1 <= j <= 3 else 2 if j > 3 else 0
        c.x0 += delta
        c.x1 += delta
    painted = [row[1], row[4], row[0], *row[2:4], *row[5:]]
    bars = [(4, (15, 88, 15.3, 98)), (9, (29.5, 88, 29.8, 98))]
    if change == "short":
        bars[0] = (4, (15, 88, 15.3, 90))
    if change == "incomplete":
        bars.pop()
    if change == "duplicate":
        bars.append((8, bars[-1][1]))
    groups = {2: painted}
    if change == "shared":
        groups[3] = painted
    removed = {id(row[3])} if change == "excluded" else set()
    result = layered_state_groups(groups, bars, removed)
    if change == "normal":
        assert len(result) == 1 and result[0].glyphs == tuple(row)
        assert [r._pdf2zh_fraction_marker for r in result[0].rules] == [4, 9]
    else:
        assert not result


@pytest.mark.parametrize(
    "change", ["normal", "gap", "clipped", "shared", "rotated", "prose", "exclude"]
)
def test_signed_radicand_and_tiled_overline_share_an_anchor(change):
    root = run("√", 10, 108, "Math", 10)
    bars = run("‾‾‾", 14.5, 108, "Math", 10)
    body = run("−mE", 14.5, 100, "Italic", 10)
    if change == "gap":
        bars[1].x0 += 2
    if change == "clipped":
        bars.pop()
    if change == "shared":
        root += run("√", 10, 108, "Math", 10)
    if change == "rotated":
        body[-1].matrix = (0, 1, -1, 0, 0, 0)
    if change == "prose":
        body = run("time", 14.5, 100, "Body", 10)
    result = named_radicals(
        {1: root + bars, 2: body}, {id(body[0])} if change == "exclude" else set()
    )
    if change == "normal":
        assert (
            len(result) == 1
            and result[0].anchor is body[0]
            and result[0].members == set(map(id, root + bars + body))
        )
    else:
        assert not result
