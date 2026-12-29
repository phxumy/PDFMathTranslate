"""Compound bylines, symbols and repeated labels in real publication layouts."""

from types import SimpleNamespace

import pytest
from test_cm_prose_and_region_recovery import run

from pdf2zh.converter import (
    _release_caption_prose_delimiters,
    _release_standalone_italic_headings,
)
from pdf2zh.identity_layout import coordinate_table_cells
from pdf2zh.journal_references import journal_work_title
from pdf2zh.source_font import _merge_missing_tex_codes, _named_math_symbol
from pdf2zh.translation_quality import has_suspicious_physics_translation
from pdf2zh.translator import CodexTranslator


def test_partial_extension_font_repairs_absent_glyphs_but_preserves_known_text():
    original = (
        b"begincmap\n1 begincodespacerange <00> <FF> endcodespacerange\n"
        b"2 beginbfchar <33> <0065> <34> <FFFD> endbfchar\nendcmap"
    )
    complete = {51: ord("Σ"), 52: ord("√"), 53: ord("∫")}
    assert _merge_missing_tex_codes(original, complete) == {
        51: ord("e"),
        52: ord("√"),
        53: ord("∫"),
    }
    assert not _merge_missing_tex_codes(original, {51: ord("Σ")})
    assert not _merge_missing_tex_codes(original.replace(b"<00>", b"<0000>"), complete)
    assert not _merge_missing_tex_codes(original + b"\nusecmap", complete)
    assert not _merge_missing_tex_codes(
        original.replace(b"<0065>", b"<00650066>"), complete
    )
    assert _named_math_symbol("CMEX7", "angbracketrightBig") == "⟩"
    assert _named_math_symbol("CMEX10", "circlemultiplytext") == "⊗"


def test_coordinate_table_does_not_send_signed_coordinates_or_hemispheres_for_translation():
    def line(x, y, width, label):
        return {"bbox": (x, y, x + width, y + 7), "spans": [{"text": label}]}

    rows = [
        line(42, 60, 60, "Brain structure"),
        line(140, 60, 24, "Sphere"),
        line(176, 60, 20, "x y z"),
        line(176, 51, 29, "Maxima"),
    ]
    for i, label in enumerate(["Medial frontal gyrus", "Occipital Lobe", "Precuneus"]):
        y = 75 + 13 * i
        rows.extend(
            [
                line(42, y, 85, label),
                line(140, y, 4, "RL"[i % 2]),
                line(176, y, 36, "−5 14 −2"),
                line(224, y, 15, "4.56"),
            ]
        )
    found = list(coordinate_table_cells([{"lines": rows}]))
    assert len(found) == 6
    assert all(box[0] < 170 or box == rows[3]["bbox"] for _, box in found)
    assert not list(coordinate_table_cells([{"lines": rows[:-4]}]))
    rows[2]["spans"][0]["text"] = "control"
    assert not list(coordinate_table_cells([{"lines": rows}]))


def test_run_in_heading_cannot_cross_an_unrelated_column():
    for same in (True, False):
        ps = [
            SimpleNamespace(
                region_kind="plain text",
                layout_class=3,
                x0=65,
                x=65,
                x1=155,
                y=410,
                size=10,
                break_offsets=[],
            ),
            SimpleNamespace(
                region_kind="plain text",
                layout_class=3 if same else 4,
                x0=55,
                x=158,
                x1=320,
                y=410,
                size=10,
                break_offsets=[38],
            ),
        ]
        words = run("Capacitive coupling.", x=65, y=410, font="Times-Italic", size=10)
        texts = [
            "{v0}",
            "We first consider a configuration in which two circuits share a capacitor.",
        ]
        _release_standalone_italic_headings(texts, [words], [0], ps)
        if same:
            assert texts[0] == "" and texts[1].startswith("Capacitive coupling. We")
            assert ps[1].x == 65 and ps[1].break_offsets == [
                38 + len("Capacitive coupling. ")
            ]
        else:
            assert texts[0] == "{v0}" and ps[1].x == 158


@pytest.mark.parametrize("op", ["<", ">", "≤", "≥"])
def test_inequality_before_a_new_figure_panel_keeps_both_terms(op):
    paragraph = SimpleNamespace(region_kind="figure_caption", layout_class=3, size=9)
    segments = ["(a) Response when {v0} Calculated total energy."]
    glyphs = [run("ξ" + op + "0.(b)", size=9, font="Times-Roman")]
    _release_caption_prose_delimiters(segments, glyphs, [0], [paragraph])
    assert segments == ["(a) Response when {v0}. (b) Calculated total energy."]
    assert "".join(c.get_text() for c in glyphs[0]) == "ξ" + op + "0"


def test_last_mentioned_shift_owns_its_own_panel_citation():
    src = "Differential ac Stark shift. (a) A device for the ac Stark shift. (b) The ac Stark shift {v8}."
    assert not has_suspicious_physics_translation(
        src,
        "差分交流斯塔克频移。(a) 用于交流 Stark 频移的器件。(b) 交流 Stark 频移{v8}。",
    )
    assert has_suspicious_physics_translation(
        src,
        "差分交流斯塔克频移。(a) 用于交流 Stark 频移的器件。(b) 交流 Stark 频移。下一句{v8}。",
    )


def test_fixed_drive_amplitude_can_precede_rate_but_axes_and_units_must_match():
    src = "(e) Calculated total ZZ-interaction rate {v1} for a fixed drive amplitude ({v2} MHz)."
    dst = "(e) 固定驱动振幅（{v2} MHz）下计算得到的总 ZZ 相互作用速率 {v1}。"
    check = CodexTranslator._validate_formula_translation
    assert check(src, dst)
    assert not check(src, dst.replace("ZZ", "XY"))
    assert not check(src, dst.replace("MHz", "GHz"))
    assert not check(src, dst.replace("固定", "非固定"))


def test_mixed_initials_and_full_names_do_not_expand_a_work_title():
    title = "Designing gates with a tunable interaction"
    names = "A. White, J. Smith, B. Doe, Andrew Brown, Clair D. Jones, and Maria Lee"
    ref = f"[5] {names}, {title}, Phys. Rev. X 11, 012345 (2021)."
    assert journal_work_title(ref) == title
    assert not CodexTranslator._reference_title_boundary_is_safe(
        ref, names.split("Doe, ")[1] + ", " + title
    )


def test_split_title_boundary_is_not_an_untranslated_latin_word():
    tag = CodexTranslator.REFERENCE_BOUNDARY_TOKEN
    src = f"Controlling spontaneous emission{tag}of a transmon qubit"
    dst = f"对 transmon 量子比特自发辐射{tag}的调控"
    fn = CodexTranslator._reference_preserves_lowercase_qubit_family_name
    assert fn(src, dst)
    assert not fn(src, dst + tag)
    assert not fn(src, dst.replace(tag, ""))
    assert not fn(src, dst.replace(tag, tag + " emission"))


@pytest.mark.parametrize("text", ["et.al. [3]", "et al. [4, 8]", "[14–18]"])
def test_bare_citation_fragments_are_not_retried_as_sentences(text):
    assert CodexTranslator._is_passthrough_text(text)
    assert not CodexTranslator._is_passthrough_text(text + " proposed a circuit.")
