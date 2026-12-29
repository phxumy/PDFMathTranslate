"""Physical page ordering and text between state labels."""

from types import SimpleNamespace

import pytest
from test_cm_prose_and_region_recovery import run
from test_reading_flow import segment
from pdf2zh.converter import (
    _abandoned_reference_entries,
    _has_inline_prose_context,
    _join_column_label_endings,
    _release_formula_prose_suffixes,
    _release_inline_prose_closers,
    _release_tex_accented_prose_words,
    _reunite_short_column_leadins,
    _split_state_descriptions,
)
from pdf2zh.reading_flow import detect_cross_page_edge
from pdf2zh.source_segmentation import scientific_sentence_parts
from pdf2zh.translation_quality import normalize_formula_closers


def test_numbered_method_can_continue_on_following_page():
    unrelated = segment(8, 1, "Two approaches to reducing de-", column=0, y0=68, y1=80)
    tail = segment(
        8,
        4,
        "2. Reducing overlap: We can choose the geometry and reduce the effective",
        column=1,
        y0=68,
        y1=105,
    )
    head = segment(
        9, 1, "dipole moment and thus increase the lifetime.", column=0, y0=652, y1=719
    )
    edge = detect_cross_page_edge([unrelated, tail], [head])
    assert edge.left == tail.ref and edge.right == head.ref
    reference = segment(
        8,
        5,
        "2. A. Doe, Reducing overlap in a quantum circuit",
        column=1,
        y0=68,
        y1=105,
    )
    assert detect_cross_page_edge([reference], [head]) is None


def test_rejoin_lead_in_only_if_word_is_proven_and_list_follows():
    ps = [
        SimpleNamespace(region_kind="plain text", size=10, x1=292, y0=70),
        SimpleNamespace(region_kind="title", size=10, x0=314, y0=263),
    ]
    rows = [None, *ps, None]
    text = [
        "Evidence of depolarizing emerges.",
        "There are two approaches to limiting de-",
        "polarizing:",
        "1. First method: This method works.",
    ]
    for i, v in [
        (0, "Only unrelated words."),
        (2, "polarization:"),
        (3, "A sentence."),
    ]:
        work = text.copy()
        work[i] = v
        _join_column_label_endings(work, rows, 610)
        assert work[1].endswith("de-")
    _join_column_label_endings(text, rows, 610)
    assert text[1].endswith("depolarizing:") and not text[2]


@pytest.mark.parametrize("connector", [";", "(or"])
def test_prose_separator_cannot_become_part_of_a_ket(connector):
    paragraph = SimpleNamespace(region_kind="plain text", break_offsets=[72])
    text = "frequency between {v0} and {v1}(without a hyphen) indicates the level."
    left = [run("|i⟩", x=12, font="CMSY10")] if connector == ";" else []
    first = run("|j⟩", x=30, font="CMSY10")
    sep = run(connector, x=43, font="CMR10")
    second = run("ω", x=52, font="CMMI10") + run("ij", x=56, size=5, font="CMMI7")
    if connector == "(or":
        text = "The two-qubit state {v0} in the short form)."
        second = run("|ij⟩", x=57, font="CMSY10")
    runs = left + [first + sep + second]
    texts = [text]
    owners = [0] * len(runs)
    lines = [[] for _ in runs]
    offsets = [0] * len(runs)
    chars = [[]]
    _split_state_descriptions(texts, runs, owners, offsets, lines, [paragraph], chars)
    assert (
        runs == left + [first, second] and chars == [sep] and owners == [0] * len(runs)
    )
    assert ("{v0} and {v1}; {v2}" if connector == ";" else "{v0} (or {v1}") in texts[0]
    assert len(lines) == len(offsets) == len(left) + 2


@pytest.mark.parametrize(
    "fault", [None, "missing", "heading", "same column", "extra body"]
)
def test_only_a_verified_column_continuation_moves_the_broken_word(fault):
    paragraphs = [
        SimpleNamespace(
            region_kind="plain text",
            size=10,
            x0=40,
            x1=288,
            y0=250,
            y1=309,
            break_offsets=[5, 32],
        ),
        SimpleNamespace(
            region_kind="plain text",
            size=10,
            x0=316,
            x1=564,
            y0=583,
            y1=694,
            break_offsets=[11],
        ),
    ]
    texts = ["We acknowledge all support. We ac-", "knowledge use of the facility."]
    if fault == "missing":
        texts[0] = "We appreciate all support. We ac-"
    elif fault == "heading":
        paragraphs[1].region_kind = "title"
    elif fault == "same column":
        paragraphs[1].x0, paragraphs[1].x1 = 40, 288
    elif fault == "extra body":
        texts.append("This is still part of the first column.")
        paragraphs.append(
            SimpleNamespace(region_kind="plain text", x0=42, x1=280, y1=198)
        )
    original = texts.copy()
    _reunite_short_column_leadins(texts, paragraphs, 600)
    if fault:
        assert texts == original
    else:
        assert texts == [
            "We acknowledge all support.",
            "We acknowledge use of the facility.",
        ]
        assert [p.break_offsets for p in paragraphs] == [[5], [16]]


def test_author_initial_is_not_a_sentence_break_in_acknowledgments():
    s = "We thank R. Smith and J. Jones. We received funding."
    parts = scientific_sentence_parts(s)
    assert "".join(parts) == s
    assert [part.strip() for part in parts] == [
        "We thank R. Smith and J. Jones.",
        "We received funding.",
    ]


def test_membership_definition_keeps_just_one_parenthesis():
    source = "where {v2} where {v3} is the identity operator) is coupled."
    target = "其中{v2}（其中{v3}为恒等算符）参与耦合。"
    fields = {"{v2}": "A(e)(∈{B(e),C(e)},", "{v3}": "I"}
    assert normalize_formula_closers(source, target, fields) == target.replace("（", "")
    assert (
        normalize_formula_closers(
            source.replace("where {v3}", "whether {v3}"), target, fields
        )
        == target
    )


def test_bit_flip_alternatives_are_closed_before_the_relative_clause():
    chars = run("|1⟩→|0⟩", font="CMSY10") + run(")", x=53, font="CMR10")
    before = run("(", x=10, font="CMR10")
    texts = ["a flip ({v0} or {v1} which is a conventional model."]
    runs = [run("|0⟩→|1⟩", font="CMSY10"), chars]
    _release_inline_prose_closers(
        texts, runs, [0, 0], [SimpleNamespace(region_kind="plain text")], [before]
    )
    assert texts == ["a flip ({v0} or {v1}) which is a conventional model."]
    assert runs[1] == chars[:-1]


def test_overprinted_l_stroke_belongs_to_author_not_reference_number():
    number = run("25", font="CMR6", size=6)
    slash = run("x", x=45, y=96, font="CMR8")
    slash[0].get_text = lambda: "(cid:32)"
    base = run("L", x=45, y=96, font="CMR8")
    lines = ["{v0}L. Kowalski, G. Smith, A short title."]
    glyphs = [number + slash]
    _release_tex_accented_prose_words(
        lines, glyphs, [0], [SimpleNamespace(layout_class=3)], [base]
    )
    assert lines[0].startswith("{v0}Ł. Kowalski")
    assert glyphs == [number]


def test_a_title_and_author_can_prove_a_web_reference_below_a_footnote_rule():
    row = run(
        "[3] J. Lee, A well defined operating point, https://example.org/article.",
        font="Times-Roman",
    )
    assert _abandoned_reference_entries([row]) == [row]
    email = run(
        "[3] J. Lee, Author e-mail address, contact@example.org.", font="Times-Roman"
    )
    assert not _abandoned_reference_entries([email])


def test_parenthesis_and_time_preposition_are_not_part_of_the_ket():
    ps = [SimpleNamespace(region_kind="plain text", size=8, break_offsets=[])]
    chars = run("ϵ(", font="Universal-GreekwithMathPi") + run("or", font="Times-Roman")
    ket = run("|2⟩)", font="Universal-GreekwithMathPi") + run(
        "during", font="Times-Italic"
    )
    texts = ["The error {v0} the maximum probability of state {v1} the pulse."]
    groups = [chars, ket]
    _release_formula_prose_suffixes(texts, groups, [0, 0], ps, [[]])
    assert texts == [
        "The error {v0} (or the maximum probability of state {v1}) during the pulse."
    ]
    assert groups == [chars[:1], ket[:3]]


def test_italic_direction_word_requires_a_matching_noun():
    assert _has_inline_prose_context("use a {v1} {v2}rotation", 1, "negative")
    assert not _has_inline_prose_context("use a {v1} {v2} + 2", 1, "negative")
