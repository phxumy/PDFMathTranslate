"""Formatting invariants for journal copies and their embedded identifiers."""

from types import SimpleNamespace

import pymupdf as fitz
import pytest
from test_cm_prose_and_region_recovery import run

from pdf2zh.converter import (
    _bridge_image_row_words,
    _comparison_table_groups,
    _join_wrapped_method_names,
    _release_formula_prose_suffixes,
    _release_inline_prose_closers,
    _release_tex_accented_prose_words,
    _restore_enclosed_state_labels,
    _restore_split_math_symbols,
    _table_label_right_limits,
    _join_wrapped_italic_terms,
)
from pdf2zh.high_level import _display_definition_rows
from pdf2zh.identity_layout import (
    front_matter_rows,
    marked_byline_rects,
    is_marked_byline,
)
from pdf2zh.source_segmentation import scientific_sentence_parts
from pdf2zh.source_spelling import SourceSpellingIndex
from pdf2zh.translation_policy import (
    DocumentTranslationPolicy,
    SourceSegment,
    is_explanatory_reference_note,
)
from pdf2zh.journal_references import align_reviewed_work, journal_work_title
from pdf2zh.line_breaking import iter_protected_literals, is_protected_literal_only
from pdf2zh.link_annotations import (
    _page_links_with_xrefs,
    _resolved_named_view,
    restore_imported_named_links,
)
from pdf2zh.source_font import (
    _complete_named_differences,
    _named_math_symbol,
    _verified_math_codes,
)
from pdf2zh.translation_quality import (
    align_square_lattice_terms,
    align_wrapped_comparisons,
    normalize_circuit_family,
    normalize_cjk_structural_repetitions,
    normalize_linear_thresholds,
    normalize_list_cross_reference,
    normalize_formula_closers,
    normalize_scientific_reflow,
    normalize_overlap_definition,
    normalize_scientific_cross_reference_placement,
)
from pdf2zh.translator import CodexTranslator


@pytest.mark.parametrize("text", ["cm", "μm", "GHz", "Ω", "m.", "ns"])
def test_a_unit_after_a_formula_bitmap_is_a_literal(text):
    item = SourceSegment(0, text, region_kind="formula_prose", page_index=2)
    assert DocumentTranslationPolicy().plan_segment(item).parts[0].role == "preserve"
    item = SourceSegment(
        0, text + " of material", region_kind="formula_prose", page_index=2
    )
    assert DocumentTranslationPolicy().plan_segment(item).parts[0].role == "translate"


def test_repeated_variable_in_a_range_retains_two_distinct_placeholders():
    src = "The response is nearly linear in {v2} throughout the range of {v3} measured."
    dst = "在测得的 {v3} 整个范围内，响应与{v2}近似呈线性关系。"
    values = {"{v2}": "F", "{v3}": "F"}
    assert normalize_scientific_reflow(src, dst, values) == dst
    ctx = [dict(placeholder=k, unicode_formula=v) for k, v in values.items()]
    check = CodexTranslator._validate_formula_translation
    assert check(src, dst, ctx)
    assert not check(src, dst.replace("线性", "指数"), ctx)
    ctx[-1]["unicode_formula"] = "f"
    assert not check(src, dst, ctx)


def test_square_plaquette_is_not_the_primitive_unit_cell():
    source = [
        "We show four qubits in the plaquette.",
        "Each plaquette contains one unit cell.",
    ]
    target = ["图中给出了方格中的四个量子比特。", "每个晶格 plaquette 对应一个原胞。"]
    assert align_square_lattice_terms(source, target)
    assert target == [
        "图中给出了方格单元中的四个量子比特。",
        "每个方格单元 对应一个原胞。",
    ]
    original = ["三角晶格的元胞面。"]
    assert not align_square_lattice_terms(["A triangular plaquette."], original)
    assert original == ["三角晶格的元胞面。"]


def test_two_part_caption_applies_the_comparison_to_the_same_fields():
    col = lambda left: SimpleNamespace(
        region_kind="figure_caption", x0=left, x1=left + 200, y1=150, size=8
    )
    s = [
        "The longitudinal position is roughly",
        "the same for fields {v2} and {v3}, yet the angle is not.",
    ]
    t = ["纵向位置大约", "对于电场{v2}和{v3}，情况也相同，但角度并非如此。"]
    original = t[:]
    align_wrapped_comparisons(s, t, [col(42), col(280)])
    assert t == ["纵向位置", "在电场{v2}和{v3}下近似相同，但角度则不同。"]
    changed = [original[0], original[1].replace("{v3}", "{v4}")]
    before = changed[:]
    align_wrapped_comparisons(s, changed, [col(42), col(280)])
    assert changed == before


@pytest.mark.parametrize(
    "seen,expected",
    [
        (["the simulations agree"], ["We used", "simulations on silicon"]),
        (
            ["the simulations agree", "sim-ulations"],
            ["We used sim-", "ulations on silicon"],
        ),
        (["a different word"], ["We used sim-", "ulations on silicon"]),
    ],
)
def test_repair_words_at_image_rows_only_with_spelling_evidence(seen, expected):
    rows = [
        SimpleNamespace(
            region_kind="plain text",
            size=10,
            x0=60,
            x1=300,
            y0=460,
            y1=470,
            break_offsets=[],
        ),
        SimpleNamespace(
            region_kind="formula_prose",
            size=10,
            x0=50,
            x1=211,
            y0=448,
            y1=458,
            break_offsets=[],
        ),
    ]
    texts = ["We used sim-", "ulations on silicon"]
    _bridge_image_row_words(texts, rows, SourceSpellingIndex.from_lines(seen))
    assert texts == expected


def _state_char(text, x, font="ABCDEF+AdvP4C4E74", y=100):
    return run(text, x=x, font=font, size=10, y=y)[0]


@pytest.mark.parametrize("compound,expected", [(False, "j0i"), (True, "j0,1i")])
def test_overprinted_basis_labels_keep_the_digit_inside_the_ket(compound, expected):
    left = _state_char("j", 20)
    digit = _state_char("0", 24.5, "Roman")
    if compound:
        symbols = [
            _state_char(",", 29, "Roman"),
            _state_char("1", 33.5, "Roman"),
            left,
            _state_char("i", 38),
        ]
    else:
        symbols = [left, _state_char("i", 29)]
    fs = [symbols]
    targets = ["基态0{v0}。"]
    _restore_enclosed_state_labels(["The state 0 {v0}."], targets, fs, [0], [[digit]])
    assert targets == ["基态{v0}。"]
    assert "".join(c.get_text() for c in fs[0]) == expected
    assert fs[0][1] is digit
    assert [c.x0 for c in fs[0]] == sorted(c.x0 for c in fs[0])


@pytest.mark.parametrize(
    "label,x,y,face",
    [
        ("1", 24.5, 100, "AdvP4C4E74"),
        ("0", 34, 100, "AdvP4C4E74"),
        ("0", 24.5, 111, "AdvP4C4E74"),
        ("0", 24.5, 100, "Times-Roman"),
    ],
)
def test_do_not_absorb_numbers_without_matching_geometry_and_text(label, x, y, face):
    digit = _state_char("0", x, "Times-Roman", y)
    fs = [[_state_char("j", 20, face), _state_char("i", 29, face)]]
    targets = ["基态" + label + "{v0}。"]
    _restore_enclosed_state_labels(["The state 0 {v0}."], targets, fs, [0], [[digit]])
    assert targets == ["基态" + label + "{v0}。"] and len(fs[0]) == 2


def test_no_repeated_digits_inside_already_complete_ket():
    fs = [[_state_char("1", 24.5, "Roman"), _state_char("j", 20), _state_char("i", 29)]]
    targets = ["第1个能级{v0}"]
    _restore_enclosed_state_labels(["Level 1 {v0}"], targets, fs, [0], [[]])
    assert targets == ["第1个能级{v0}"]
    assert "".join(c.get_text() for c in fs[0]) == "j1i"


@pytest.mark.parametrize(
    "embedded,dx", [(False, 0.6), (True, 0.6), (False, 5.3), (True, 5.3)]
)
def test_an_overprinted_umlaut_can_share_its_marker_with_the_vowel(embedded, dx):
    face = "AdvP4F72"
    base = _state_char("u", 44, face)
    accent = _state_char("¨", 44 + dx, face)
    next_letter = _state_char("b" if embedded else "r", 48.5, face)
    source = (
        "Bericht {v0}ber ein System" if embedded else "Verfahren fu{v0}r kleine Systeme"
    )
    target = "Bericht über ein System" if embedded else "Verfahren für kleine Systeme"
    segments = [source]
    p = SimpleNamespace(
        layout_class=4, region_kind="plain text", size=10, break_offsets=[len(source)]
    )
    _release_tex_accented_prose_words(
        segments,
        [[base, accent] if embedded else [accent]],
        [0],
        [p],
        [[_state_char("f", 39.5, face), base, next_letter]],
    )
    assert segments == ([target] if dx < 1 else [source])
    assert p.break_offsets == [len(segments[0])]


def test_wrapped_name_keeps_its_roman_parenthesis_in_the_sentence():
    heading = _state_char("(", 120, "ArialMT", 120)
    closer = _state_char(")", 112, "ArialMT", 105)
    paragraph = SimpleNamespace(region_kind="plain text")

    def phrase(text, x, y):
        glyphs = run(text.replace(" ", "."), x=x, y=y, size=10, font="Arial-ItalicMT")
        for letter, glyph in zip(text, glyphs, strict=True):
            glyph.get_text = lambda value=letter: value
        return glyphs

    labels = [
        phrase("Digital Library for", 124, 120),
        phrase("Modern Studies", 40, 105) + [closer],
    ]
    texts = ["the collection ({v0} {v1}, held at the university."]
    _release_inline_prose_closers(texts, labels, [0, 0], [paragraph], [[heading]])
    assert texts == ["the collection ({v0} {v1}), held at the university."]
    assert closer not in labels[1]


@pytest.mark.parametrize(
    "font,dx,ok",
    [
        ("AdvMacMthSyN", 0, True),
        ("AdvMacMthSyN", -4, False),
        ("Times-Roman", 0, False),
    ],
)
def test_recover_a_symbol_font_parenthesis_only_with_matching_closer(font, dx, ok):
    opening = _state_char("ð", 15.5 + dx, font)
    fs = [
        [
            _state_char("ω", 20),
            _state_char("1", 24.5),
            _state_char("Þ", 29, "AdvMacMthSyN"),
        ]
    ]
    targets = ["定义为 ð{v0}。"]
    origins, widths = [20], [13.5]
    _restore_split_math_symbols(
        ["defined as ð{v0}."], targets, fs, [0], [[opening]], [[]], origins, widths, [0]
    )
    assert (fs[0][0] is opening) == ok
    assert targets == (["定义为 {v0}。"] if ok else ["定义为 ð{v0}。"])
    assert origins == ([15.5] if ok else [20])
    assert widths == ([18] if ok else [13.5])


@pytest.mark.parametrize(
    "delta,letter,ok", [(0, "r", True), (7, "r", False), (0, "s", False)]
)
def test_labelled_ket_requires_same_italic_glyphs_and_two_aligned_bars(
    delta, letter, ok
):
    def symbol(cid, x, y):
        glyph = _state_char(".", x, "AdvP4C4E46", y)
        glyph.get_text = lambda: f"(cid:{cid})"
        return glyph

    start = _state_char("q", 24.5, "Roman-Italic")
    sep = _state_char(";", 29, "AdvP4C4E51")
    end = _state_char("r", 33.5, "Roman-Italic")
    fs = [[start], [symbol(7, 20, 108), symbol(7, 20 + delta, 102), symbol(8, 38, 108)]]
    src = ["where {v0};r {v1} denotes"]
    before = ["其中{v0};" + letter + " {v1}表示"]
    targets, offsets = before.copy(), [0, 0]
    _restore_split_math_symbols(
        src,
        targets,
        fs,
        [0, 0],
        [[start, sep, end]],
        [[], []],
        [24.5, 20],
        [4.5, 22.5],
        offsets,
    )
    assert targets == (["其中{v1}表示"] if ok else before)
    assert offsets == ([0, 8] if ok else [0, 0])
    assert (fs[1][2:5] == [start, sep, end]) == ok


def test_marked_contact_line_below_two_numbered_departments():
    rows = [
        dict(
            bbox=(60, y, 470, y + 9),
            spans=[
                dict(text=str(n), size=6, font="NimbusRomNo9L-ReguItal"),
                dict(
                    text=f"Department of {name}, West University, London, 12345",
                    size=8,
                    font="NimbusRomNo9L-ReguItal",
                ),
            ],
        )
        for n, y, name in [(1, 112, "Physics"), (2, 122, "Chemistry")]
    ]
    contact = dict(
        bbox=(115, 135, 395, 144),
        spans=[
            dict(text="*one@example.org, ‡two@example.org", size=8, font="Times-Italic")
        ],
    )

    def find():
        return list(front_matter_rows([dict(lines=rows), dict(lines=[contact])], 800))

    assert [box for kind, box in find() if kind == "postal_affiliation"] == [
        r["bbox"] for r in rows
    ]
    assert ("publisher_identity", contact["bbox"]) in find()
    contact["spans"][0]["text"] = "Contact one@example.org for a copy."
    assert not find()


def test_linked_byline_near_end_requires_a_matching_institution():
    rows = [
        (40, 560, 275, 573, "Ada Muller 1,2 , Bo Hahn3 & Clare Bates2"),
        (40, 574, 278, 584, "1University of Leeds, Leeds, UK."),
    ]
    badges = [
        {
            "uri": "https://orcid.org/0000-0000-0000-0000",
            "from": fitz.Rect(85, 562, 94, 572),
        }
    ]
    p = SimpleNamespace(
        number=1,
        rotation=0,
        rect=fitz.Rect(0, 0, 600, 800),
        get_links=lambda: badges,
        get_text=lambda *a, **k: rows,
    )
    assert marked_byline_rects(p) == ((40, 227, 275, 240),)
    rows.pop()
    assert marked_byline_rects(p) == ()


def test_pairing_resolves_utf8_named_links_and_checks_the_language_side():
    from script.verify_pdf_corpus import _link_shapes

    class Names(list):
        def resolve_names(self):
            return {"\ufeffreference": {"page": 1}}

    hit = {"from": fitz.Rect(2, 3, 9, 12)}
    src = dict(
        hit, kind=fitz.LINK_NAMED, nameddest="\ufeffreference".encode().decode("latin1")
    )
    dst = dict(hit, kind=fitz.LINK_GOTO, page=3)
    original = SimpleNamespace(parent=Names([0, 1]), get_links=lambda: [src])
    translated = SimpleNamespace(get_links=lambda: [dst])
    assert _link_shapes(original, 1) == _link_shapes(translated)
    assert _link_shapes(original, 0) != _link_shapes(translated)
    src["nameddest"] = "unresolved"
    assert _link_shapes(original, 1) != _link_shapes(translated)


def test_only_a_threshold_on_the_same_variable_can_precede_a_linear_trend():
    src = "We note a linear increase of {v0} with {v1} for {v2} ns."
    target = "我们注意到，对于{v2} ns，{v0}随{v1}线性增加。"
    stale = "我们注意到，{v0}随{v1}线性增加，持续{v2} ns。"
    values = {"{v0}": "φ_c", "{v1}": "τ", "{v2}": "τ > 38"}

    def accepted(t):
        context = [dict(placeholder=k, unicode_formula=v) for k, v in values.items()]
        return CodexTranslator._formula_order_preserves_labelled_relations(
            src, t, context
        )

    assert accepted(target)
    assert not accepted(target.replace("ns", "ms"))
    assert not accepted(target.replace("{v0}随{v1}", "{v1}随{v0}"))
    assert not accepted(target.replace("增加", "减小"))
    assert normalize_linear_thresholds(src, stale, values) == target.replace(
        "对于{v2} ns", "当{v2} ns时"
    )
    for different in ("38", "t > 38", "τ + 38"):
        values["{v2}"] = different
        assert not accepted(target)
        assert normalize_linear_thresholds(src, stale, values) == stale


def test_power_per_channel_precedes_a_supply_condition_without_a_sentence_break():
    source = "At {v2}, the Rx consumes 0.6 mW/ch. at 1.05-V supply. The gain follows."
    assert scientific_sentence_parts(source) == [source[:-17], "The gain follows."]
    assert (
        "internal_punctuation_chunking"
        in CodexTranslator._formula_context_cache_key(source, {})
    )
    separate = "The Rx consumes 0.6 mW/ch. At higher voltages the gain differs."
    assert len(scientific_sentence_parts(separate)) == 2
    assert (
        "internal_punctuation_chunking"
        not in CodexTranslator._formula_context_cache_key(separate, {})
    )


def test_stray_list_closer_before_an_independent_appendix_reference():
    src = (
        "We tested several methods, including A, B, and flux control) (see Appendix D)."
    )
    dst = "我们测试了几种方法，包括甲、乙和磁通控制）（见附录 D）。"
    assert normalize_list_cross_reference(src, dst) == dst.replace("）（", "（")
    assert normalize_list_cross_reference(
        "Given {v2}. " + src, "已知{v2}。" + dst
    ) == "已知{v2}。" + dst.replace("）（", "（")
    for text in [
        src.replace("methods,", "(methods,"),
        src.replace("D", "C"),
        src.replace("flux", "{v0}"),
        src.replace("including", "with"),
    ]:
        assert normalize_list_cross_reference(text, dst) == dst
    nested = dst.replace("包括", "（包括")
    assert normalize_list_cross_reference(src, nested) == nested


@pytest.mark.parametrize("tail", ["A.", "E. L.", "[[PDF2ZH_FLOW_9]]", ""])
def test_only_an_incomplete_author_list_can_skip_discovery(tail):
    inspect = CodexTranslator._is_untitled_journal_listing
    byline = "[38] A. Ross, B. G. Sull- ivan, I. Müller, "
    assert inspect(byline + tail, {})
    assert not inspect(byline + "Charge transitions in devices, " + tail, {})
    assert not inspect(byline + "A. Study", {})
    assert not inspect(byline[5:] + tail, {})
    assert inspect("[15] [[PDF2ZH_FLOW_8]]. ", {})


def test_undotted_journal_name_needs_a_volume_range_and_inverted_byline():
    title = "Evidence for charged particles in thin films"
    text = f"52. Lee, J. A. & Hill, M. {title}. Thin Solid Films 520, 5985–5990 (2012)."
    assert journal_work_title(text) == title
    assert CodexTranslator._reference_title_boundary_is_safe(text, title)
    assert not journal_work_title(text.replace("Lee, J. A. & Hill, M.", "We measured."))
    assert not journal_work_title(
        text.replace("520, 5985–5990 (2012).", "are on display.")
    )


def test_venue_subtitle_after_a_column_break_is_not_a_work_title():
    title = "Quantum computation for generating entangled states of many qubits"
    venue = "Sci. China Phys., Mech. Astron."
    entry = f"and H. Fan, {title}, {venue} 65, 110362 (2022)."
    assert CodexTranslator._reference_title_boundary_is_safe(entry, title)
    assert not CodexTranslator._reference_title_boundary_is_safe(
        entry, title + ", Sci. China Phys."
    )
    assert not CodexTranslator._reference_venue_name_is_plausible(
        "Long title, " + venue
    )
    resolved = entry.replace(title, "[[PDF2ZH_FLOW_30]]")
    assert CodexTranslator._is_untitled_journal_listing(resolved, {})
    assert not CodexTranslator._is_untitled_journal_listing(entry, {})
    assert not CodexTranslator._is_untitled_journal_listing(
        resolved.replace(venue, "Untranslated part, " + venue), {}
    )


@pytest.mark.parametrize("suffix", ["et al.", "{v2}."])
def test_comma_before_italic_author_suffix_does_not_extend_the_title(suffix):
    title = "A new superconducting circuit with a lifetime exceeding {v3} milliseconds"
    src = f"[29] E. A. Cohen, E. Li, {suffix}, {title}, Nature Commu-nications 12, 1779 (2021)."
    ctx = {"{v2}": "et al", "{v3}": "0.3"}
    assert CodexTranslator._structured_reference_title_spans(
        src, formula_context=ctx
    ) == (title,)
    assert CodexTranslator._reference_title_boundary_is_safe(
        src, title, formula_context=ctx
    )
    assert not CodexTranslator._reference_title_boundary_is_safe(
        src, f"{suffix}, {title}", formula_context=ctx
    )


def test_explanatory_endnote_can_compare_several_published_results():
    note = (
        "Two new devices were previously proposed, but address different problems [17,18]. "
        "In the work of A. Meyer et al. [17], a control signal is generated optically."
    )
    assert is_explanatory_reference_note(note)
    assert not is_explanatory_reference_note(note.split(". In the work")[0])
    assert not is_explanatory_reference_note(note + " J. Appl. Phys. 89, 121 (2024).")
    assert not is_explanatory_reference_note("J. Cole et al., " + note)


def test_archive_category_split_between_reference_columns_keeps_its_year():
    policy = DocumentTranslationPolicy()
    head = (
        "[64] A. White, Study of resonators, Sci. Adv. 4, 123 (2017). "
        "[65] K. Hill, Floating couplers, arXiv:2102.13450 [quant-"
    )
    rest = (
        "ph] (2021). [66] A. Green, New materials, Phys. Rev. Lett. 98, 123 (2019). "
        "[67] M. Light, Control signals, Phys. Rev. Lett. 101, 456 (2021)."
    )
    policy.plan_segment(SourceSegment(1, head, region_kind="plain text", page_index=5))
    segment = SourceSegment(2, rest, region_kind="plain text", page_index=5)
    parts = policy.plan_segment(segment).parts
    assert parts[0].role == "preserve" and parts[0].text == "ph] (2021). "
    assert all(x.role == "reference" for x in parts[1:])
    assert "".join(x.text for x in parts) == rest
    assert (
        DocumentTranslationPolicy().plan_segment(segment).parts[0].role == "translate"
    )


def test_duplicate_chinese_particle_at_bracketed_reference():
    assert (
        normalize_cjk_structural_repetitions("在该研究中 [4]中，系统")
        == "在该研究中 [4]，系统"
    )
    for valid in ("在文献[3]中，系统", "在该研究中 [4]中国团队", "研究中[5]中的样品"):
        assert normalize_cjk_structural_repetitions(valid) == valid


def test_raised_contact_letter_does_not_discard_the_last_author_row():
    assert is_marked_byline("J. Li,1 J. Lee,1 T. C. White,1 and John M. Miller1,3,a)")
    assert not is_marked_byline("Results and discussion,1,3,a)")


def test_reference_title_with_measurement_still_allows_the_name_of_the_qubit():
    accepts = CodexTranslator._reference_preserves_lowercase_qubit_family_name
    src = "A transmon qubit with lifetime exceeding {v2} milliseconds"
    dst = "寿命超过 {v2} 毫秒的 transmon 量子比特"
    assert accepts(src, dst)
    assert not accepts(src, dst.replace("{v2}", "{v9}"))
    assert not accepts(src, dst + " lifetime")
    assert not accepts(src, dst.replace("transmon", "other"))


def test_preserve_the_identity_of_a_reviewed_title_in_abstract_and_body():
    source = "River’s Experiments in Literature: Early Perspectives"
    chinese = "文学中的里弗实验：早期视角"
    header = "A review of " + source
    title = "《评述：〈" + chinese + "〉书评》"
    paragraphs = [
        SimpleNamespace(region_kind="title"),
        SimpleNamespace(
            region_kind="plain text", size=9, layout_class=4, y=120, x=75, x0=75, x1=319
        ),
        SimpleNamespace(
            region_kind="plain text",
            size=9,
            layout_class=4,
            y=120,
            x=320,
            x0=75,
            x1=490,
        ),
        SimpleNamespace(region_kind="plain text"),
    ]
    targets = [title, "{v0}", "汇集多篇论文。", "{v1}《文学实验》的编者"]
    align_reviewed_work(
        [header, "{v0}", " presents essays.", "Editors of {v1} {v2}"],
        targets,
        paragraphs,
        [source, "River’s", "Experiments in Literature"],
        {},
    )
    assert targets[1:] == [
        "",
        "《" + chinese + "》汇集多篇论文。",
        "《文学中的里弗实验》的编者",
    ]
    assert paragraphs[2].x == 75


def test_definition_recovery_needs_wide_prose_and_a_definition():
    def definition(bounds, *texts):
        return dict(bbox=bounds, lines=[dict(spans=[dict(text=t)]) for t in texts])

    block = definition(
        (54, 660, 555, 689),
        "Here α denotes the energy of the system.",
        "The frequency can be compared with the measured result.",
    )
    assert list(_display_definition_rows([block], 612)) == [
        ("publisher_text", (54, 660, 555, 689))
    ]
    assert not list(_display_definition_rows([block], 1200))
    eq = definition((54, 657, 550, 690), "Here φ = β + α.", "x = 4")
    assert not list(_display_definition_rows([eq], 612))
    start = definition((54, 54, 172, 67), "where α =")
    tail = definition(
        (54, 52, 539, 79),
        "1/2 is the intrinsic loss rate for the test sample",
        "caused by local fluctuations.",
    )
    assert list(_display_definition_rows([start, tail], 612)) == [
        ("publisher_text", (54, 52, 539, 79))
    ]


def test_resource_replacement_needs_a_passive_cue_and_an_unchanged_name():
    src = "{v1} has been superseded by {v2} ({v3}, edited by a team."
    dst = "{v1}已被{v2}（{v3}，由团队编辑。"
    names = {"{v1}": "ABC", "{v2}": "Dictionary of Old English", "{v3}": "DOE)"}
    assert normalize_scientific_reflow(src, dst, names) == dst.replace(
        "，由", "取代，由"
    )
    assert normalize_scientific_reflow(src, dst, {}) == dst
    assert (
        normalize_scientific_reflow(src.replace("superseded", "joined"), dst, names)
        == dst
    )


def test_translation_keeps_airbridge_identifiers_in_code_and_unrelated_prose():
    source = "The resonator has twelve airbridges."
    assert (
        normalize_circuit_family(source, "放置 12 个 airbridge。")
        == "放置 12 个 空气桥。"
    )
    assert (
        normalize_circuit_family(source, "调用 /airbridge 和 airbridge_id。")
        == "调用 /airbridge 和 airbridge_id。"
    )
    assert (
        normalize_circuit_family("The city has an airbridge.", "该市有一个 airbridge。")
        == "该市有一个 airbridge。"
    )


def test_last_author_with_full_given_name_is_not_part_of_a_paper_title():
    title = "A Python framework for modeling open quantum systems"
    entry = f"[7] T. Green, P. Jones, and Maria Hall, {title}, Comput. Phys. Commun. 184, 1234 (2013)."
    assert journal_work_title(entry) == title
    assert CodexTranslator._reference_title_boundary_is_safe(entry, title)
    assert not CodexTranslator._reference_title_boundary_is_safe(
        entry, "and Maria Hall, " + title
    )


def test_centered_name_requires_the_title_and_affiliation_on_both_sides():
    blocks = [
        (72, 165, 474, 208, "Local control of gate fidelity in an array"),
        (221, 219, 323, 236, "Michael A. Nielsen"),
        (54, 247, 491, 257, "Department of Physics, Example University, Brisbane."),
    ]
    page = SimpleNamespace(
        number=0,
        rotation=0,
        rect=fitz.Rect(0, 0, 546, 741),
        get_text=lambda *a, **k: blocks,
        get_links=lambda: [],
    )
    assert marked_byline_rects(page) == ((221, 505, 323, 522),)
    blocks[2] = (
        54,
        247,
        491,
        257,
        "An ordinary sentence which includes a proper name.",
    )
    assert marked_byline_rects(page) == ()


def test_spacing_of_table_labels_respects_data_columns_rules_and_nearby_ink():
    texts, entries, values = [], [], []
    for i, width in enumerate([41, 67, 42, 68]):
        y = 280 - i * 12
        texts.extend(("3 qb direct", f"{{v{i}}}"))
        entries.append(
            SimpleNamespace(
                x0=52,
                x1=52 + width,
                y0=y,
                y1=y + 10,
                size=10,
                region_kind="table_cell",
                layout_class=7 + i,
            )
        )
        entries.append(
            SimpleNamespace(
                x0=150, x1=520, y0=y, y1=y + 10, size=10, region_kind="", layout_class=0
            )
        )
        values.append("99.098.597.9")
    limits = _table_label_right_limits(texts, entries, values, [])
    assert set(limits) == {0, 2, 4, 6} and all(135 < x < 150 for x in limits.values())
    rule = SimpleNamespace(x0=131, y0=240, y1=291)
    assert all(
        x < rule.x0
        for x in _table_label_right_limits(texts, entries, values, [rule]).values()
    )
    assert not _table_label_right_limits(texts[:4], entries[:4], values, [])
    assert not _table_label_right_limits(texts, entries, ["Name"] * 4, [])


def test_temperature_qualifier_closes_before_the_rest_of_the_sentence():
    temp = _state_char("°", 60, "AdvP4C4E74")
    temp.size = 7
    chars = [temp, _state_char("C", 65, "AdvP6975"), _state_char(")", 70, "AdvP6975")]
    texts = ["(using solvent at 30 {v0} before rinsing."]
    fs = [chars]
    _release_inline_prose_closers(
        texts, fs, [0], [SimpleNamespace(region_kind="plain text")], [[]]
    )
    assert texts == ["(using solvent at 30 {v0}) before rinsing."]
    assert fs == [chars[:2]]


def test_a_dashed_caption_aside_is_not_part_of_a_ket():
    chars = run("|101⟩)-", x=78, font="CMR10", size=8)
    texts = ["Solid line ({v0} the shaded area - shows the difference."]
    fs = [chars]
    _release_inline_prose_closers(
        texts, fs, [0], [SimpleNamespace(region_kind="figure_caption")], [[]]
    )
    assert texts == ["Solid line ({v0}) - the shaded area - shows the difference."]
    assert fs == [chars[:-2]]


def test_no_duplicate_ordinal_when_the_english_suffix_is_in_the_formula():
    words = [run("i-th", font="CMR10")]
    width = [14.4]
    _restore_split_math_symbols(
        ["The {v0} order term."],
        ["第{v0}阶项。"],
        words,
        [0],
        [[]],
        [[]],
        [20],
        width,
        [0],
    )
    assert [x.get_text() for x in words[0]] == ["i"]
    assert width[0] == pytest.approx(3.6)


@pytest.mark.parametrize("suffix", ["t", "r"])
def test_publisher_accent_at_the_end_of_a_word_needs_a_real_base(suffix):
    face = "AdvP403A40"
    before = _state_char(suffix, 39.5, face)
    base = _state_char("a", 44, face)
    grave = _state_char("\x60", 44.6, face)
    s = ["Universita{v0} di Parma"]
    p = SimpleNamespace(
        layout_class=7, region_kind="plain text", size=10, break_offsets=[]
    )
    _release_tex_accented_prose_words(s, [[grave]], [0], [p], [[before, base]])
    assert s == (
        ["Università di Parma"] if suffix == "t" else ["Universita{v0} di Parma"]
    )


@pytest.mark.parametrize("embedded", [True, False])
def test_dotted_and_dotless_vowels_share_the_dieresis(embedded):
    face = "AdvP49811"
    base, accent = _state_char("ı", 44, face), _state_char("¨", 43.7, face)
    v, e = _state_char("v", 48.5, face), _state_char("e", 53, face)
    prose = [_state_char("a", 39.5, face)]
    if embedded:
        words = ["na{v0}ve observers"]
        run_ = [base, accent]
        prose.extend([v, e])
    else:
        words = ["naı{v0} observers"]
        run_ = [accent, v, e]
        prose.append(base)
    p = SimpleNamespace(
        layout_class=4, region_kind="plain text", size=10, break_offsets=[]
    )
    _release_tex_accented_prose_words(words, [run_], [0], [p], [prose])
    assert words == ["naïve observers"]


def test_italic_term_uses_an_independent_spelling_and_a_physical_wrap():
    p = SimpleNamespace(region_kind="plain text", break_offsets=[])
    italic = {"size": 10, "font": "Times-Italic"}
    fs = [
        run("average fi-", x=170, y=137, **italic),
        run("delity", x=20, y=125, **italic),
    ]
    for spelling in ["average fidelity", "average fi-delity", "another word"]:
        source = ["The {v0}{v1} of a gate.", spelling]
        candidates = {0: "average fi-"}
        _join_wrapped_italic_terms(source, fs, [0, 0], [p, p], candidates)
        if "average" in spelling:
            assert source[0] == "The {v0} of a gate." and candidates == {
                0: "average fidelity"
            }
        else:
            assert "{v1}" in source[0] and candidates == {0: "average fi-"}


def test_definition_is_separate_from_a_list_of_operations():
    s = "The overlap between {v0} before and after the application of {v1}, {v2}, where {v3} denotes the identity."
    t = "{v0}在施加{v1}、{v2}之前与之后的重叠，其中{v3}表示恒等算符。"
    assert (
        normalize_overlap_definition(s, t, {"{v2}": "F≡1"})
        == "{v0}在施加{v1}前后的重叠，即{v2}，其中{v3}表示恒等算符。"
    )
    assert normalize_overlap_definition(s, t, {"{v2}": "F"}) == t
    assert normalize_overlap_definition(s, t + t, {"{v2}": "F≡1"}) == t + t


@pytest.mark.parametrize(
    "source,expected",
    [
        ("A qudit has finite dimension.", "一个 qudit 具有有限维数。"),
        ("A qubit has finite dimension.", "一个 量子位 具有有限维数。"),
        ("A qubit or a qudit has finite dimension.", "一个 量子位 具有有限维数。"),
    ],
)
def test_qudit_and_qubit_remain_distinct(source, expected):
    assert normalize_circuit_family(source, "一个 量子位 具有有限维数。") == expected


def test_fluxonium_is_neither_a_flux_qubit_nor_a_flux_quantum():
    source = "We compare two fluxoniums at half a flux quantum with flux qubits."
    result = normalize_circuit_family(
        source, "比较半个磁通量子处的两个通量子与磁通量子比特。"
    )
    assert result == "比较半个磁通量子处的两个fluxonium与磁通量子比特。"


@pytest.mark.parametrize(
    "entry,title",
    [
        (
            "1. Smith W (1970) History of aesthetics. , The Netherlands: Mouton, The Hague.",
            "History of aesthetics",
        ),
        (
            "7. Smith T, v Cramon DV (2001) Neural measures of perception. Neuroimage 29: 276–285.",
            "Neural measures of perception",
        ),
        (
            "13. Clark ABC (1998) Memory and perception. NeuroImage S754.",
            "Memory and perception",
        ),
        (
            "13. Clark AC, Kim DJ. Testing transport models. Injury Prevention. 2017.",
            "Testing transport models",
        ),
        (
            "43. Mayor of London. Travel in London Report 8. In: London TfL, editor. London2017.",
            "Travel in London Report 8",
        ),
    ],
)
def test_short_bibliographic_records_still_require_identifiable_containers(
    entry, title
):
    assert journal_work_title(entry) == title
    assert CodexTranslator._reference_title_boundary_is_safe(entry, title)
    assert not journal_work_title("4. " + title + ". Missing publication information.")


def test_two_frequency_roles_and_their_trend_cannot_be_swapped():
    s = "A model predicts a decrease in separation between {v1} and {v2} with increasing {v3}."
    dst = "模型预测，随着{v3}增大，{v1}与{v2}之间的间隔减小。"
    ctx = [
        dict(placeholder="{v" + str(i + 1) + "}", unicode_formula=t)
        for i, t in enumerate(("ω1", "ω2", "J"))
    ]
    check = CodexTranslator._validate_formula_translation
    assert check(s, dst, ctx)
    assert not check(s, dst.replace("减小", "增大"), ctx)
    assert not check(s, dst.replace("{v1}与{v2}", "{v2}与{v1}"), ctx)
    assert not check(s, dst, ctx[:2])


def test_journal_year_before_the_page_keeps_all_abbreviations_in_the_same_literal():
    assert is_protected_literal_only("[Phys. Lett. A 294 (2002) 258]")
    assert not is_protected_literal_only("[Phys. Lett. A 294 (2002) see comments]")
    assert not is_protected_literal_only("[Phys. Lett. A 294 (2002)]")


def test_website_record_does_not_turn_a_service_name_into_a_sentence():
    text = "14. Google. Google Street View 2017 [[[PDF2ZH_FLOW_31]]. "
    assert CodexTranslator._is_untitled_journal_listing(text, {})
    assert not CodexTranslator._is_untitled_journal_listing(
        text.replace("2017", "for traffic 2017"), {}
    )


def test_move_only_a_redundant_stop_before_an_author_citation():
    src = "We extend the result of Wang et al. [Phys. Lett. A 294 (2002) 258]."
    ref = "[Phys. Lett. A 294 (2002) 258]"
    dst = "我们推广了此前的结果。" + ref + "。"
    assert (
        normalize_scientific_reflow(src, dst, {}) == "我们推广了此前的结果" + ref + "。"
    )
    assert normalize_scientific_reflow(src.replace("et al.", ""), dst, {}) == dst
    assert normalize_scientific_reflow(
        src, dst.replace("258", "259"), {}
    ) == dst.replace("258", "259")


def test_preserve_a_standalone_byline_fragment_without_losing_the_following_work():
    byline = "[3] A. Neumann, J. Stone, G. Wu, Su. Hill,"
    marked = byline.replace("Su.", "S.")
    policy = DocumentTranslationPolicy()

    def role(text):
        # Repeated bylines at the front of a paper have a separate
        # fall-back. Isolate reference-column recognition in the body.
        segment = SourceSegment(1, text, region_kind="plain text", page_index=3)
        return policy.plan_segment(segment, protect_authors=False).parts[0].role

    assert role(marked) == "preserve"
    assert role(byline) != "preserve"
    assert role(marked + " a novel proposal") != "preserve"


def test_a_passive_overlap_definition_with_a_second_equation_is_not_two_channels():
    source = "The overlap between {v2} before and after the application of {v3}, {v8}, where {v4} denotes identity."
    dst = "定义为{v2}在施加{v3}、{v8}之前与之后的重叠，其中{v4}表示恒等操作。"
    result = normalize_scientific_reflow(source, dst, {"{v8}": "Fe≡tr(ρ)"})
    assert result == "定义为{v2}在施加{v3}前后的重叠，即{v8}，其中{v4}表示恒等操作。"
    assert normalize_scientific_reflow(source, dst, {"{v8}": "A"}) == dst


def test_wrapped_abbreviation_must_be_a_known_venue_word():
    title = "Super-conducting quantum devices: Current trends"
    source = f"[8] A. Weber and J. Li, {title}, Annu. Rev. Con-dens. Matter Phys. 11, 369 (2020)."
    assert CodexTranslator._reference_title_boundary_is_safe(source, title)
    assert not CodexTranslator._reference_title_boundary_is_safe(
        source.replace("Con-dens.", "Electri-cal."), title
    )


def test_scientific_name_transposition_needs_independent_spelling_in_the_same_note():
    src = (
        "We compare fluxoinum and transmon circuits. The fluxonium states are retained."
    )
    assert (
        normalize_circuit_family(src, "比较 fluxoinum 与 transmon")
        == "比较 fluxonium 与 transmon"
    )
    assert (
        normalize_circuit_family(src.split(".")[0], "比较 fluxoinum")
        == "比较 fluxoinum"
    )


def test_mechanism_may_precede_gate_extension_with_all_roles_explicit():
    src = (
        "We generalize the C{v0} gate to a C{v1} gate on our device by exploiting "
        "near-resonant inter- actions of the {v2} and {v3} states [8], i.e., {v4}, "
        "to obtain angles in the range up to 2{v5}."
    )
    dst = (
        "我们利用 {v2} 态与 {v3} 态之间的近共振相互作用 [8]，即 {v4}，"
        "将器件上的 C{v0} 门推广为 C{v1} 门，以得到上限为 2{v5} 的角度。"
    )
    ctx = [
        dict(placeholder=k, unicode_formula=v)
        for k, v in [("{v0}", "Z"), ("{v1}", "Z_{φ}"), ("{v5}", "π")]
    ]
    validate = CodexTranslator._validate_formula_translation
    assert validate(src, dst, ctx)
    assert not validate(src, dst, ctx[:1])
    assert not validate(src, dst.replace("态之间的近共振", "能级的"), ctx)
    assert not validate(src, dst.replace("{v2} 态与 {v3}", "{v3} 态与 {v2}"), ctx)
    assert not validate(
        src, dst.replace("{v0} 门推广为 C{v1}", "{v1} 门推广为 C{v0}"), ctx
    )
    assert not validate(src, dst.replace("2{v5}", "2 {v5}"), ctx)


def test_role_preserving_transposition_requires_the_full_transition_and_qubit_names():
    source = (
        "We set the 0 {v2} 1{v3} transition frequencies of {v4} and {v5} above {v6}."
    )
    translated = "我们把{v4}和{v5}的0{v2}1{v3}跃迁频率设在{v6}以上。"
    values = ["j i ↔", "j i", "Q_{1}", "Q_{5}", "ω"]
    ctx = [
        dict(placeholder=f"{{v{i}}}", unicode_formula=v)
        for i, v in enumerate(values, 2)
    ]
    valid = CodexTranslator._formula_order_preserves_labelled_relations
    assert valid(source, translated, ctx)
    assert not valid(source, translated, [])
    assert not valid(source, translated.replace("0{v2}", "2{v2}"), ctx)
    assert not valid(source, translated.replace("{v4}和{v5}", "{v5}和{v4}"), ctx)
    assert not valid(source, translated.replace("跃迁频率", "持续时间"), ctx)
    assert not valid(source, translated.replace("{v6}", "{v3}"), ctx)
    assert not valid(
        source, translated, [dict(c, unicode_formula="Q_{1}") for c in ctx]
    )


def test_after_rotations_preserves_observable_and_device_assignments():
    source = "Measured {v1} on transmon L, after applying pairs of {v2} and {v3} rotations to the ground state."
    target = "对基态施加所示的{v2}和{v3}旋转对之后，测得 transmon L 上的{v1}。"
    context = [
        dict(placeholder="{v2}", unicode_formula="π"),
        dict(placeholder="{v3}", unicode_formula="π/2"),
    ]
    check = CodexTranslator._formula_order_preserves_labelled_relations
    assert check(source, target, context)
    assert not check(source, target.replace("transmon L", "transmon R"), context)
    assert not check(source, target.replace("之后", "之前"), context)
    assert not check(source, target.replace("{v2}和{v3}", "{v3}和{v2}"), context)


@pytest.mark.parametrize("tail", [" red as possible)", " blue as possible{v1}"])
def test_comparison_parenthetical_is_separate_from_math_even_when_wrapped(tail):
    symbols = run("D", font="CMMI10")
    opener = run("(as", x=24, font="CMR10")
    values = [symbols + opener, run(")", x=120, font="CMR10")]
    segments = ["The design makes {v0}" + tail + "."]
    _release_formula_prose_suffixes(
        segments, values, [0, 0], [SimpleNamespace(region_kind="plain text")], [[]]
    )
    assert segments == ["The design makes {v0} (as" + tail.replace("{v1}", ")") + "."]
    assert values[0] == symbols
    original = ["The function {v0} is analytic."]
    values[0] = symbols + opener
    _release_formula_prose_suffixes(
        original, values, [0, 0], [SimpleNamespace(region_kind="plain text")], [[]]
    )
    assert original == ["The function {v0} is analytic."]


def test_qualitative_matrix_needs_distinct_headers_and_three_aligned_rows():
    def row(names, y):
        return [
            ch
            for x, value in zip((117, 156, 195, 234), names)
            for ch in run(value, x=x - len(value) * 2.25, y=y, size=10)
        ]

    rows = [row(["M1-A", "M1-B", "M2-A", "M2-B"], 300)]
    for i, (title, names) in enumerate(
        [
            ("Excitation", ["Low", "High", "High", "Low"]),
            ("Strength", ["weak", "strong", "strong", "weak"]),
            ("Reversed", ["Yes", "No", "Yes", "No"]),
        ]
    ):
        y = 280 - 20 * i
        rows.append(run(title, x=20, y=y, size=10) + row(names, y))
    assert not _comparison_table_groups(rows[:3])
    groups = _comparison_table_groups(rows)
    assert len(groups) == 15
    assert ["".join(c.get_text() for c in group) for group in groups[-4:]] == [
        "Yes",
        "No",
        "Yes",
        "No",
    ]
    assert not _comparison_table_groups([rows[0], *rows[1:-1], rows[-1][:-2]])
    assert not _comparison_table_groups([row(["M1-A"] * 4, 300), *rows[1:]])


def test_passthrough_surname_particles_still_require_translated_nouns():
    source = "Implementing the von Neumann architecture with circuits"
    unsafe = CodexTranslator._reference_title_has_unsafe_residue
    assert not unsafe(source, "利用电路实现 von Neumann 架构")
    assert not unsafe(
        source.replace("architecture", "Architecture"),
        "利用电路实现量子 von Neumann 架构",
    )
    assert unsafe(source, "利用电路实现 von Neumann architecture")
    assert unsafe(source, "利用电路实现 von Neumann 和其他功能")
    assert (
        normalize_circuit_family("two transmon qubits", "两个跨蒙量子比特")
        == "两个transmon量子比特"
    )
    assert normalize_circuit_family("a model", "跨蒙量子比特") == "跨蒙量子比特"
    assert (
        normalize_circuit_family("transmon", "transmon（跨蒙量子比特）")
        == "transmon（跨蒙量子比特）"
    )


def test_only_adjacent_space_is_retained_outside_verified_differences():
    cmap = b"2 beginbfchar\n<2c><002c>\n<2d><0020>\nendbfchar"

    def resolve(data):
        return _verified_math_codes(
            ("xref", "3 0 R"), "[44/comma]", {"comma": "<"}, data
        )

    assert resolve(cmap) == {44: 60, 45: 32}
    assert not resolve(cmap.replace(b"<2d>", b"<31>"))
    assert not resolve(cmap.replace(b"<0020>", b"<0061>"))


@pytest.mark.parametrize(
    "token",
    [
        "CSTR: 12345.67.ABC.def321",
        "CSTR：32038.14.CPB.adb68a",
        "[Phys. Rev. Lett. 125, 240502; Phys. Rev. Lett. 125, 240503]",
        "[Phys. Rev. B 43, 3912 (1991)]",
        "[Appl. Phys. Lett. 100, 055123]",
    ],
)
def test_complete_citation_is_one_literal_in_body_text(token):
    assert is_protected_literal_only(token)
    text = "Demonstrated in " + token + " with pulses."
    assert not is_protected_literal_only(text)
    spans = list(iter_protected_literals(text))
    assert len(spans) == 1 and spans[0].text == token
    assert text[spans[0].start : spans[0].end] == token


@pytest.mark.parametrize(
    "label",
    [
        "CSTR: 123.4",
        "CSTR data are available",
        "[Fig. 2; Eq. 5]",
        "[Phys. Rev. Lett. 4, 65; see comments]",
    ],
)
def test_citations_cannot_mask_adjacent_prose(label):
    assert not is_protected_literal_only(label)
    assert not list(iter_protected_literals(label))


def test_two_inline_affiliations_before_dates_need_distinct_numbered_rows():
    def make_row(n, y):
        return dict(
            bbox=(40, y, 495, y + 9),
            spans=[
                dict(text=str(n), size=6, font="Times-Roman", origin=(40, y + 4)),
                dict(
                    text="Department of Physics, West University, London, 12345",
                    size=9,
                    font="Times-Italic",
                    origin=(44, y + 8),
                ),
            ],
        )

    rows = [make_row(1, 86), make_row(2, 98)]
    rows.append(
        dict(
            bbox=(140, 111, 424, 120),
            spans=[
                dict(
                    text="(Received 2 May 2011; published 23 June 2011)",
                    size=9,
                    font="Times-Roman",
                    origin=(140, 119),
                )
            ],
        )
    )
    detected = list(front_matter_rows([dict(lines=rows)], 800))
    assert [box for name, box in detected if name == "postal_affiliation"] == [
        r["bbox"] for r in rows[:2]
    ]
    rows[1]["spans"][0]["text"] = "4"
    assert not any(
        t == "postal_affiliation" for t, _ in front_matter_rows([dict(lines=rows)], 800)
    )


def test_software_name_in_prose_is_not_the_number_of_an_equation():
    source = "The optional keyword argument {v2} selects the master equation ({v3})."
    target = "可选关键字参数 {v2} 选择主方程（{v3}）。"
    assert normalize_scientific_cross_reference_placement(source, target) == target
    assert (
        normalize_scientific_cross_reference_placement(
            source, target.replace("{v3}", "{v4}")
        )
        is None
    )
    assert (
        normalize_scientific_cross_reference_placement(
            "Equation (42) is used.", "使用方程（24）。"
        )
        is None
    )


@pytest.mark.parametrize(
    "before,code,font,expected",
    [
        ("Use the method (", "solve_it", "TeX-ectt1000", True),
        ("The solvers ({v0}, and ", "run_sim", "Courier", True),
        ("Evaluate f(", "solve_it", "TeX-ectt1000", False),
        ("Evaluate the limit (", "x+y", "CMMI10", False),
    ],
)
def test_identifiers_do_not_own_the_surrounding_roman_parentheses(
    before, code, font, expected
):
    value = run(code, font=font)
    closer = run(")", x=value[-1].x1, font="Roman")
    forms = [run("reduce"), value + closer]
    text = [before + "{v1} as specified."]
    glyphs = [run("(", font="Roman")]
    _release_inline_prose_closers(
        text, forms, [0, 0], [SimpleNamespace(region_kind="plain text")], glyphs
    )
    assert ("{v1})" in text[0]) == expected
    assert forms[1] == (value if expected else value + closer)


def test_duplicated_opener_can_be_part_of_an_opaque_radical():
    source = "The strength is unity, {v0} without the drive)."
    value = {"{v0}": "(√2"}
    target = "强度为一，{v0}（无驱动时）。"
    assert (
        normalize_formula_closers(source, target, value) == "强度为一，{v0}无驱动时）。"
    )
    assert normalize_formula_closers(source, target, {"{v0}": "√2"}) == target
    assert (
        normalize_formula_closers(source.replace("drive)", "drive"), target, value)
        == target
    )
    assert normalize_formula_closers(
        source, target.replace("{v0}", "{v1}"), value
    ) == target.replace("{v0}", "{v1}")


@pytest.mark.parametrize(
    "evidence,split,ok",
    [
        ("do_task(input)", True, True),
        ("do_task", True, False),
        ("undo_task(input)", True, False),
        ("do_task(input)", False, False),
    ],
)
def test_join_split_method_only_when_proven_in_independent_code(evidence, split, ok):
    class Glyph(SimpleNamespace):
        def set_bbox(self, bbox):
            self.x0, self.y0, self.x1, self.y1 = bbox

    def mono(s, x, y):
        return [
            Glyph(**vars(c)) for c in run(s, x=x, y=y, font="TeX-ectt1000", size=10)
        ]

    atoms = [
        mono("do_-", 170, 111),
        mono("task", 28, 100 if split else 111),
        mono(evidence, 20, 30),
    ]
    before = atoms[1][0].x0
    targets = ["调用{v0} {v1}。"]
    widths = [18, 18, 60]
    _join_wrapped_method_names(
        ["Call {v0} {v1}."], targets, atoms, [[], [], []], [0, 0, 1], widths
    )
    assert targets == (["调用{v0}。"] if ok else ["调用{v0} {v1}。"])
    assert atoms[1][0].x0 == before
    if ok:
        assert "".join(ch.get_text() for ch in atoms[0]) == "do_task"
        assert widths[0] == pytest.approx(31.5)


def test_partial_encoding_requires_named_glyph_and_preserves_explicit_mapping():
    names = {"Theta1", "integraldisplay", "Delta1"}
    cmap = (
        b"begincmap\n1 begincodespacerange <00> <FF> endcodespacerange\n"
        b"1 beginbfchar <04> <03C7> endbfchar\nendcmap"
    )
    spec = "[3/Theta1/Delta1]"
    assert _complete_named_differences("MTMI", spec, names, cmap) == {
        3: ord("Θ"),
        4: ord("χ"),
    }
    assert not _complete_named_differences("MTMI", spec, {"Theta1"}, cmap)
    assert not _complete_named_differences("MTMI", "[3/Theta1 3/Delta1]", names, cmap)
    assert not _complete_named_differences("MTMI", "[256/Theta1]", names, cmap)
    assert _named_math_symbol("MTEX", "contintegraltext") == "∮"
    assert _named_math_symbol("CMEX10", "parenleftbigg") == "("
    assert _named_math_symbol("CMEX8", "bracketlefttp") == "⎡"


def test_missing_link_xrefs_are_recovered_from_real_rectangles_not_index():
    doc = fitz.open()
    for _ in range(2):
        doc.new_page()
    target = doc.page_xref(1)
    doc.xref_set_key(
        doc.pdf_catalog(),
        "Names",
        f"<< /Dests << /Names [(target) [{target} 0 R /FitR 0 1 100 200]] >> >>",
    )
    for i in range(3):
        p = doc[0]
        p.insert_link(
            dict(
                kind=fitz.LINK_GOTO,
                page=1,
                **{"from": fitz.Rect(50, 100 + i * 17, 90, 110 + i * 17)},
            )
        )
        xref = p.annot_xrefs()[-1][0]
        doc.xref_set_key(xref, "A", "null")
        if i != 1:
            doc.xref_set_key(xref, "Dest", "(target)")
    source = fitz.open(stream=doc.tobytes(), filetype="pdf")
    links = _page_links_with_xrefs(source[0])
    assert len(links) == 2 and all(l["xref"] > 0 for l in links)
    assert [source.xref_get_key(l["xref"], "Dest")[1] for l in links] == [
        "target",
        "target",
    ]
    dest = fitz.open(stream=source.tobytes(), filetype="pdf")
    dest.insert_pdf(source)
    for _ in range(2):
        restore_imported_named_links(source, dest, start_at=2)
        assert len(dest[2].get_links()) == 2
    assert _resolved_named_view(
        source, "hit", {"hit": {"page": 1, "dest": "/FitH null"}}
    ) == (target, "/FitH null")
    assert (
        _resolved_named_view(
            source, "hit", {"hit": {"page": 1, "dest": "/FitH 1 ] /URI (x)"}}
        )
        is None
    )
