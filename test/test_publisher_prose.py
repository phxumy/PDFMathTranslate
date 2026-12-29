"""Scientific text and citations interleaved with protected PDF glyphs."""

import numpy as np
import pytest
from test_cm_prose_and_region_recovery import run
from test_codex_formula_context import translator_stub

from pdf2zh.converter import _publisher_prose_glyphs
from pdf2zh.scanned_pdf import scan_prose_sizes
from pdf2zh.translation_policy import (
    ROLE_AFFILIATION,
    ROLE_PRESERVE,
    ROLE_REFERENCE,
    ROLE_TRANSLATE,
    DocumentTranslationPolicy,
    SourceSegment,
    is_explanatory_reference_note,
    split_numbered_reference_region,
)
from pdf2zh.translation_quality import has_suspicious_reference_title_residue


def _ids(chars):
    return {id(ch) for ch in chars}


@pytest.mark.parametrize("font", ["ABCDEF+AdvP6001", "AdvP412ABC"])
def test_coded_title_is_local_to_its_region(font):
    title = run("High Frequency Control of a Small Oscillator", font=font, y=730)
    author = run("Jo Smith", font=font, y=710)
    number = run("123", font=font, y=200)
    math = run("sin(x)", font="AdvPSMP12", y=730, x=350)
    layout = np.zeros((800, 600))
    layout[730] = 2
    layout[710] = 3
    layout[200] = 4
    kinds = {2: "title", 3: "title", 4: "plain text"}
    assert _publisher_prose_glyphs(
        title + author + number + math, layout, kinds, set()
    ) == _ids(title)
    assert not _publisher_prose_glyphs(title, layout, kinds, {font.split("+")[-1]})


def test_unknown_layout_rows_do_not_join_an_address_to_the_footer():
    number = run("1", x=15, y=700, font="AdvP4ABC12")
    address = run(
        "School of Applied Science, Lakeside University", y=700, font="AdvP413ABC"
    )
    footer = run("2", x=25, y=30, font="AdvP4ABC12")
    words = run("Journal of Applied Science", y=30, font="AdvP413ABC")
    selected = _publisher_prose_glyphs(
        number + address + footer + words, np.ones((800, 600)), {}, set()
    )
    assert selected == _ids(number + address)


def test_coded_run_in_heading_and_emphasis_leave_equations_protected():
    font = "AdvP6789"
    heading = run("Energy levels.—", y=525, font=font)
    emphasis = run("adiabatically", y=470, font=font)
    variable = run("f", y=410, font=font)
    other = run("Hamiltonian", y=389, font="AdvP6934")
    math = run("2λ=3", y=300, font=font)
    layout = np.zeros((800, 600))
    for index, y in enumerate((525, 470, 410, 389), 2):
        layout[y] = index
    kinds = {i: "plain text" for i in range(2, 6)}
    assert _publisher_prose_glyphs(
        heading + emphasis + variable + other + math, layout, kinds, set()
    ) == _ids(heading + emphasis)


def test_abstract_text_in_hexadecimal_face_but_not_equation_or_rotated_text():
    text = "We analyzed the first set of observations and compared the two groups."
    normal = run(text, font="AdvP412ABC", y=410)
    rotated = run(text, font="AdvP412ABC", y=530)
    for ch in rotated:
        ch.matrix = (0, 1, -1, 0, ch.x0, ch.y0)
    display = run(text, font="AdvP412ABC", y=240)
    layout = np.zeros((800, 600))
    layout[410] = layout[530] = 2
    layout[240] = 3
    assert _publisher_prose_glyphs(
        normal + rotated + display,
        layout,
        {2: "plain text", 3: "isolate_formula"},
        set(),
    ) == _ids(normal)


def test_citations_inside_one_paragraph_do_not_change_reference_state():
    policy = DocumentTranslationPolicy()
    text = (
        "In this quantum system [1], measurements [12,14] probe the spectrum, "
        "and the quantum signals [2], obtained at two energies [15,16], agree."
    )
    plan = policy.plan_segment(SourceSegment(0, text))
    assert [(p.role, p.text) for p in plan.parts] == [(ROLE_TRANSLATE, text)]
    assert policy.last_reference_number is None
    entries = (
        "[1] A. Smith, Nature 35, 145 (2017). See also [2], for details. "
        "[2] B. Green, Science 37, 186 (2019)."
    )
    region = split_numbered_reference_region(entries)
    assert [marker.start for marker in region.markers] == [0, entries.rindex("[2]")]


@pytest.mark.parametrize(
    "tail",
    [
        "EDAC, pp. 111-112, Feb.  2021.",
        "Proc. IEEE KLM, pp. 8–15, September 2020.",
        "ACM CSCW, p. 9, May 2022.",
    ],
)
def test_conference_acronym_pages_and_month_protect_the_complete_container(tail):
    tr = translator_stub()
    title = "Integrated Controllers for Low Power Sensors"
    entry = f"[12] A. Smith et al., “{title},” {tail}"
    assert tr._reference_title_boundary_is_safe(entry, title)
    assert not tr._reference_title_boundary_is_safe(entry, "Integrated Controllers")
    assert not tr._reference_title_boundary_is_safe(entry, "Low Power Sensors")
    assert not tr._reference_title_boundary_is_safe(entry, tail.split(",")[0])


@pytest.mark.parametrize(
    "tail",
    [
        "Future Work, pp. 8-15, February 2020.",
        "EDAC, pp. 8-15, Maybe 2020.",
        "EDAC, pp. 8-15, Jan. 2020. Another title",
        "EDAC, pp. 8-15, Feb.",
    ],
)
def test_incomplete_or_prose_tail_is_not_conference_metadata(tail):
    assert not translator_stub()._reference_metadata_tail_is_safe(
        tail, require_complete=True
    )


@pytest.mark.parametrize(
    "wording",
    [
        "Note that the control term {v0} is equivalent to the series in [2].",
        "At this low speed, the steady state approximation is no longer valid.",
        "We use the full result from the previous section for comparison.",
    ],
)
def test_numbered_explanations_are_prose_with_an_immutable_label(wording):
    text = (
        "[4] S. Green, Phys. Rev. 21, 112 (2019). [5] "
        + wording
        + " [6] K. Brown, Science 55, 123 (2022)."
    )
    plan = DocumentTranslationPolicy().plan_segment(SourceSegment(0, text))
    assert [p.role for p in plan.parts] == [
        ROLE_REFERENCE,
        ROLE_PRESERVE,
        ROLE_TRANSLATE,
        ROLE_REFERENCE,
    ]
    assert plan.parts[1].text == "[5]" and plan.parts[1].break_before
    assert plan.parts[2].text.strip() == wording
    assert "".join(p.text for p in plan.parts) == text
    assert not is_explanatory_reference_note(wording + " J. Chem. 9, 123 (2019).")


def test_numbered_academy_is_an_affiliation_but_a_byline_is_not():
    policy = DocumentTranslationPolicy()
    source = SourceSegment(
        2,
        "3Northern Academy of Applied Earth Sciences, Leeds, UK",
        y0=612,
        page_height=792,
        size=8,
        region_kind="plain text",
    )
    assert policy.plan_segment(source).parts[0].role == ROLE_AFFILIATION
    assert (
        policy.plan_segment(SourceSegment(3, "J. Brown, R. Clark, and A. Smith"))
        .parts[0]
        .role
        == ROLE_PRESERVE
    )


def test_reordered_quantities_and_range_endpoints_in_a_reference_title():
    source = "A 2-to-6GHz 0.25mW/Qubit CMOS Amplifier Fabricated in 28-nm Silicon"
    target = "采用 28 纳米硅工艺的 2–6 GHz、0.25 mW/量子比特 CMOS 放大器"
    for valid in (target, target.replace("2–6 GHz", "2 至 6 吉赫兹")):
        assert not has_suspicious_reference_title_residue(source, valid)
    for original, wrong in (
        ("0.25", "0.26"),
        ("0.25", "0.25 mW、0.25"),
        ("2–6", "6"),
        ("2–6", "6–2"),
        ("GHz", "MHz"),
        ("mW", "MW"),
        ("mW", "μW"),
        ("放大器", "Amplifier Fabricated"),
    ):
        assert has_suspicious_reference_title_residue(
            source, target.replace(original, wrong)
        )


def test_title_discovery_only_skips_unambiguous_journal_records():
    tr = translator_stub()
    listed = "[2] J. Zhang and K. Green, Phys. Rev. A 73, 002345 (2018)."
    protected = "[3] J. Zhang {v1}., Phys. Rev. A {v2}."
    ctx = {"{v1}": "etal", "{v2}": "73,002345(2018)"}
    assert tr._is_untitled_journal_listing(listed, {})
    assert tr._is_untitled_journal_listing(protected, ctx)
    assert not tr._is_untitled_journal_listing(protected, {})
    assert not tr._is_untitled_journal_listing(
        listed.replace("Phys.", "Energy transfer, Phys."), {}
    )
    assert not tr._is_untitled_journal_listing(listed.replace("(2018)", ""), {})
    assert tr._run_reference_title_batch(
        [listed, protected], formula_contexts=[{}, ctx]
    ) == [[], []]


def test_noisy_hidden_ocr_size_estimate_is_local_and_keeps_glyphs_intact():
    text = run("The normal size of these words should be used.", y=300, size=9)
    other = run("No change on an ordinary native text line.", y=260, size=9)
    for index, ch in enumerate(text + other):
        ch.size = 8.8 + (index % 10) / 20
    for ch in text:
        ch._pdf2zh_source_render_mode = 3
    text[-2].size = 16.4
    layout = np.zeros((800, 600))
    layout[300] = 2
    layout[260] = 3
    kinds = {2: "plain text", 3: "plain text"}
    result = scan_prose_sizes(text + other, layout, kinds)
    assert set(result) == {2} and 8.8 <= result[2] <= 9.3
    assert text[-2].size == 16.4
    kinds[2] = "isolate_formula"
    assert scan_prose_sizes(text + other, layout, kinds) == {}
