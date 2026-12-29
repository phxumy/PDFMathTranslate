"""Cross-page displays, mixed-font indices and adjacent bibliography entries."""

import pytest
from test_cm_prose_and_region_recovery import detection, recover, run

from pdf2zh.display_math import detect_display_math, matrix_display_rows
from pdf2zh.translation_policy import split_numbered_reference_region
from pdf2zh.translation_quality import normalize_formula_closers
from pdf2zh.translator import CodexTranslator


def test_preserve_baseline_shifted_word_in_display_even_when_drawn_in_text_font():
    atom = run("r", 20, 100, "Times-Italic", 10)
    sub = run("cycle", 24.6, 98.5, "Times-Roman", 7)
    equation = (
        atom
        + sub
        + run("=", 44, 100, size=10)
        + run("n-1", 53, 110, size=10)
        + run("n", 58, 90, size=10)
    )
    found = detect_display_math(equation, filled_rules=[(52, 103, 70, 103.5)])
    assert found.preserved_char_ids == {id(c) for c in equation}
    assert not found.annotation_groups
    label = run("effect", 24.6, 100, "Times-Roman", 7)
    found = detect_display_math(
        atom + label + equation[6:], filled_rules=[(52, 103, 70, 103.5)]
    )
    assert label in found.annotation_groups


@pytest.mark.parametrize("operator", ["−", "+", "×", "/"])
def test_inline_equation_after_literal_number_is_not_a_reference(operator):
    source = "from the equation (1 {v2} {v3}, where {v4} is the error."
    target = "由方程 (1){v2} {v3}，其中{v4}为误差。"
    values = {"{v2}": operator, "{v3}": "x)=(1−y)(1−z)", "{v4}": "x"}
    assert normalize_formula_closers(source, target, values) == target.replace(
        "(1)", "(1"
    )
    for invalid in [
        {},
        {"{v2}": "Eq."},
        {"{v3}": "x) and (y)"},
        {"{v3}": "x)=(1−y)(1−z"},
    ]:
        context = values | invalid if invalid else {}
        assert normalize_formula_closers(source, target, context) == target
    for text in [
        source.replace("(1", "(2"),
        source.replace("(1", "(1)"),
        source + "(",
        source.replace("{v2}", "{v4}"),
    ]:
        assert normalize_formula_closers(text, target, values) == target


def test_paired_matrix_shields_only_numeric_body_and_recovers_nearby_words():
    def row(txt, x, y, size=10, font="CMR10"):
        return {
            "dir": (1, 0),
            "bbox": (x, y - 7, x + len(txt) * 5, y + 3),
            "spans": [{"origin": (x, y), "text": txt, "size": size, "font": font}],
        }

    caps = [
        row(ch, x, y, font="CMEX10")
        for x, group in (
            (80, "\uf8eb\uf8ec\uf8ec\uf8ec\uf8ed"),
            (240, "\uf8f6\uf8f7\uf8f7\uf8f7\uf8f8"),
        )
        for ch, y in zip(group, [100, 117, 123, 129, 135])
    ]
    digits = [row("0", x, y) for x in [99, 128, 170] for y in [110, 124, 138]]
    prose = [
        row("the corresponding matrix in the rotating frame is", 50, 78),
        row("where the indices have the usual values.", 50, 169),
    ]
    head = row("where", 48, 167)
    equations = {
        "bbox": (48, 160, 270, 220),
        "lines": [head] + [row(f"φ{i} = ω + π", 100, 167 + 15 * i) for i in range(3)],
    }

    def recover_rows(parts, cells):
        return list(matrix_display_rows([{"lines": parts + cells + prose}, equations]))

    boxes = recover_rows(caps, digits)
    assert [k for k, _ in boxes] == [
        "source_matrix",
        "publisher_text",
        "publisher_text",
        "source_matrix",
        "publisher_text",
    ]
    assert boxes[-1][1] == head["bbox"]
    assert not recover_rows(caps[1:], digits)
    assert not recover_rows(caps, digits[:4])
    caps[-1]["spans"][0]["origin"] = (240, 142)
    assert not recover_rows(caps, digits)


def test_table_recovery_does_not_translate_a_matrix_subscript():
    text = run("idle", 90, 128, "CMR7", 7)
    table = detection("table", (40, 50, 220, 200))
    matrix = detection("source_matrix", (50, 60, 190, 174), 3)
    mapping, _ = recover(text, [table, matrix])
    assert not mapping


def test_piecewise_label_releases_connective_but_not_variables_or_numeric_values():
    parts = [
        run(word, x, 100, "Times-Italic", 10)
        for word, x in [
            ("if vertices", 34),
            ("v", 87),
            ("and", 96),
            ("w", 114),
            ("are connected", 123),
        ]
    ]
    first = run("1;", 12, 100, size=10)
    second = run("0;", 12, 83, size=10)
    other = run("Otherwise", 34, 83, "Times-Roman", 10)
    chars = first + sum(parts, []) + second + other
    regions = [detection("isolate_formula", (1, 40, 215, 150))]
    matched, _ = recover(chars, regions)
    assert {id(c) for c in parts[0] + parts[2] + parts[4] + other} == set(matched)
    assert not recover(second + other, regions)[0]


def test_drawn_repeated_author_dash_does_not_merge_an_ieee_erratum():
    entry = "[4] A. Smith, “Microwave devices,” {v1}., vol. 9, no. 2, p. 17, 2002. "
    correction = "[5] , “Corrections to ‘Microwave devices’,” {v1}., vol. 9, no. 7, p. 56, 2002. "
    last = "[6] B. Doe, “A new circuit,” {v2}., vol. 3, no. 8, p. 5, 2004."
    region = split_numbered_reference_region(
        entry + correction + last, expected_number=4
    )
    assert [v.number for v in region.markers] == [4, 5, 6]
    assert CodexTranslator._quoted_reference_title_spans(correction) == (
        "Corrections to ‘Microwave devices’",
    )
    note = "In Ref. [5], “Microwave devices,” is the original work. "
    region = split_numbered_reference_region(
        entry + note + correction + last, expected_number=4
    )
    assert region.markers[1].start == len(entry + note)


def test_split_italic_author_suffix_in_arxiv_reference_is_not_a_title():
    title = "Cancelling unwanted coupling between two circuits"
    ref = f"[17] A. Young, J. Wang, B. Jones, {{v8}} {{v9}}., {title}, arXiv:2207.01234v2."
    context = {"{v8}": "et", "{v9}": "al"}
    get = CodexTranslator._structured_reference_title_spans
    assert get(ref, formula_context=context) == (title,)
    assert CodexTranslator._reference_title_boundary_is_safe(
        ref, title, formula_context=context
    )
    assert not get(ref, formula_context={"{v8}": "et", "{v9}": "all"})
    assert not get(ref.replace("2207.01234v2.", "not-an-id"), formula_context=context)


def test_known_ornithology_catalogue_name_is_local_to_that_work():
    from pdf2zh.source_spelling import SourceSpellingIndex
    from pdf2zh.translator import CodexTranslator as T

    line = "Doe AB. Rock pigeon (columba livia), version 2.0. In: Smith B, editor."
    guide = "Birds of the region. Laboratory of Ornithology; 2018."
    index = SourceSpellingIndex.from_lines([line, guide])
    assert index.binomial_names == {"columba livia"}
    assert not SourceSpellingIndex.from_lines([line]).binomial_names
    source = "Rock pigeon (columba livia), version 2.0"
    target = "原鸽（columba livia），版本 2.0"
    assert not T._reference_title_has_unsafe_residue(
        source, target, binomial_names=index.binomial_names
    )
    assert T._reference_title_has_unsafe_residue(
        source, target.replace("livia", "wrong"), binomial_names=index.binomial_names
    )


def test_numbered_venue_subtitle_is_not_part_of_article_title():
    from pdf2zh.journal_references import journal_work_title

    names = "Foster, K., Rossi, L. & Żukowski, G."
    title = "Correlated noise in multi-qubit gates"
    venue = "J. Opt. B: Quantum Semiclass. Opt. 7, 347–352 (2005)."
    ref = f"8. {names} {title}. {venue}"
    assert journal_work_title(ref) == title
    assert CodexTranslator._reference_title_boundary_is_safe(ref, title)
    assert not CodexTranslator._reference_title_boundary_is_safe(
        ref, title + ". J. Opt. B"
    )
    assert not journal_work_title(ref.replace("Żukowski, G.", "see the following"))


def test_physical_page_boundary_controls_only_an_added_closer():
    from pdf2zh.translation_quality import continued_note_fragment

    text = "（注："
    a = "各电路的频率不同。）"
    note = ("(Note:", "The frequencies are different.")
    assert (
        continued_note_fragment(*note, " There is another reason.)", text, a) == a[:-1]
    )
    assert continued_note_fragment(*note, " There is another reason.", text, a) == a
    assert continued_note_fragment(*note, " It was measured (again).", text, a) == a
    assert (
        continued_note_fragment(
            "See note.", note[1], " There is another reason.)", text, a
        )
        == a
    )


def test_same_baseline_run_in_abstract_moves_its_first_word_into_the_body():
    from types import SimpleNamespace
    from pdf2zh.converter import _release_standalone_italic_headings

    lead = run("Abstract—The", x=40, y=110, size=8, font="Times-Italic")
    p = SimpleNamespace(
        x0=40,
        x=40,
        x1=lead[-1].x1,
        y=110,
        region_kind="plain text",
        layout_class=7,
        size=8,
    )
    q = SimpleNamespace(
        x0=35,
        x=p.x1 + 2,
        x1=268,
        y=110,
        region_kind="plain text",
        layout_class=7,
        size=8,
        break_offsets=[26],
    )
    parts = ["{v0}", "coupling depends on the geometry of the device."]
    _release_standalone_italic_headings(parts, [lead], [0], [p, q])
    assert parts[0] == "" and parts[1].startswith("Abstract—The coupling")
    assert q.x == 40 and q.break_offsets == [26 + len("Abstract—The ")]


def test_author_contribution_and_book_reference_preserve_contact_line():
    from pdf2zh.journal_references import author_note_reference_rows

    def row(t, x, y, width):
        return {"spans": [{"text": t}], "bbox": (x, y, x + width, y + 9)}

    rows = [
        row("*These authors have contributed equally to this work.", 52, 504, 182),
        row("† a@example.org", 52, 515, 90),
        row("[1] A. Doe and B. Roe, Quantum Computing", 42, 526, 208),
        row("(University Press, 2017).", 54, 537, 110),
        row("[2] J. Li, Physical Review X 13, 77 (2018).", 42, 548, 209),
    ]
    assert list(author_note_reference_rows([{"lines": rows}])) == [
        ("publisher_text", rows[0]["bbox"]),
        ("source_numbered_reference", (42, 526, 250, 546)),
    ]
    rows[3]["spans"][0]["text"] = "a general introduction."
    assert len(list(author_note_reference_rows([{"lines": rows}]))) == 1


def test_precise_date_and_contact_breaks_only_apply_to_source_labels():
    from pdf2zh.translation_quality import normalize_scientific_reflow

    dates = "Received: 1 May 2018 Revised: 3 May 2018 Accepted: 5 May 2018"
    text = "收稿日期：2018年5月1日 修订日期：2018年5月3日 接收日期：2018年5月5日"
    assert normalize_scientific_reflow(dates, text, {}).count("；") == 2
    assert normalize_scientific_reflow("A history of this journal.", text, {}) == text
    info = "Physics department Correspondence: A Roe (a@example.org)"
    target = "物理系 通讯作者：A Roe (a@example.org)"
    assert "系\n通讯作者" in normalize_scientific_reflow(info, target, {})


def test_symbol_font_is_not_plain_text_or_an_ordinary_ligature():
    from pdf2zh.converter import _MATH_FONT_RE

    assert _MATH_FONT_RE.search("AdvMacMthSyN")
    assert not _MATH_FONT_RE.search("AdvOT1ef757c0")


def test_encoded_extension_font_requires_two_consistent_encodings():
    from pdf2zh.source_font import _encoded_cmex_codes

    program = (
        b"%!PS-AdobeFont-1.0: CMEX10\nAmerican Mathematical Society\n"
        b"/FontName /CMEX10 def\n/Encoding 256 array\n"
        b"dup 0 /parenleftbig put\ndup 1 /parenrightbig put\ndup 86 /logicalandtext put\neexec"
    )
    diff = "[0/parenleftbig/parenrightbig 86/logicalandtext]"
    assert _encoded_cmex_codes("CMEX10", program, diff) == {
        0: ord("("),
        1: ord(")"),
        86: ord("⋀"),
    }
    assert not _encoded_cmex_codes("CMEX10", program, diff.replace("86/", "88/"))
    assert not _encoded_cmex_codes("Other", program, diff)
    assert not _encoded_cmex_codes("CMEX10", program.replace(b"Society", b"Fake"), diff)


def test_inverted_byline_and_chapter_number_do_not_expand_titles():
    from pdf2zh.journal_references import numbered_series_title

    for ref, title in [
        (
            "8. Fischer, E.A., Wang, B.: From many-body to many-time physics. arXiv:2107.13934 (2021).",
            "From many-body to many-time physics",
        ),
        (
            "12. Rao, R. 5. Optimization Methods, pp. 21–29. Springer, [[PDF2ZH_FLOW_1]] (2001).",
            "Optimization Methods",
        ),
    ]:
        assert numbered_series_title(ref) == title
        assert CodexTranslator._reference_title_boundary_is_safe(ref, title)
        assert not CodexTranslator._reference_title_boundary_is_safe(
            ref, title.split()[0]
        )
        assert not numbered_series_title(ref.replace(" (20", " (00"))


def test_mixed_font_inline_annotation_requires_recognized_following_prose():
    from types import SimpleNamespace
    from pdf2zh.converter import _release_formula_prose_suffixes

    for verb in ["choose", "choosey"]:
        paragraph = SimpleNamespace(
            region_kind="plain text", break_offsets=[26], size=8
        )
        text = ["the observable {v0} " + verb + " an axis)"]
        glyphs = [
            run("M", 40, 80, "Times-Italic", 8) + run("(we", 44, 80, "Times-Roman", 8)
        ]
        _release_formula_prose_suffixes(text, glyphs, [0], [paragraph], [[]])
        assert (" (we " in text[0]) == (verb == "choose")


def test_overprinted_subscripts_require_a_complete_set_of_operators():
    from types import SimpleNamespace
    from pdf2zh.converter import _group_layered_products

    def ch(t, x, y=90, size=10):
        return run(t, x, y, "Times-Italic", size)[0]

    for offset in [0, 5]:
        bases = [ch(c, x) for c, x in zip("XXYY", (44, 52, 70, 78))]
        indices = [ch(c, x, 88, 7) for c, x in zip("1212", (48, 56, 74, 82 + offset))]
        tail = [ch(")", 89), ch("1", 33, 96, 7), ch("2", 35, 85, 7)] + indices
        glyphs = [bases, [ch("+", 65)], tail]
        punct = [ch("(", 40), ch("…", 60), ch("…", 85)]
        rows = [SimpleNamespace(region_kind="plain text", break_offsets=[33])]
        texts = ["a {v0}( … {v1} …{v2}, a superposition"]
        _group_layered_products(texts, rows, glyphs, [0, 0, 0], [[], [], []], punct)
        if not offset:
            assert texts == ["a {v0}, a superposition"]
            assert {id(c) for c in indices + punct} <= set(map(id, glyphs[0]))
        else:
            assert "{v2}" in texts[0] and glyphs[0] == bases


def test_recover_only_a_touching_same_font_suffix_confirmed_elsewhere():
    from types import SimpleNamespace
    from pdf2zh.converter import _restore_split_prose_suffixes

    for shift in (0, 8):
        start = run("ope", 40, 80, size=8, font="Times-Roman")
        tail = run("rators", start[-1].x1 + shift, 80, size=8, font="Times-Roman")
        row = SimpleNamespace(region_kind="plain text", break_offsets=[24])
        texts = ["the ope{v0} spanning the code"]
        _restore_split_prose_suffixes(
            texts,
            [row],
            [tail],
            [0],
            [start],
            SimpleNamespace(ordinary_words={"operators"}),
        )
        assert ("operators" in texts[0]) == (shift == 0)


def test_split_enumeration_label_stays_attached_to_its_step():
    from pdf2zh.translation_quality import normalize_scientific_reflow

    source = "(2) Measure (on the first trial{v7}) Repeat the calculation."
    target = "（2）测量（在第一次试验中{v7}）。重复计算。"
    assert normalize_scientific_reflow(
        source, target, {"{v7}": ");(3"}
    ) == target.replace("{v7}）。", "）；（3）")
    for term in ["x", ");(4", ";(3"]:
        assert normalize_scientific_reflow(source, target, {"{v7}": term}) == target
