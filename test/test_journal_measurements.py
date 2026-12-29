"""Ensure that translated units stay attached to their original values."""

import pytest

from pdf2zh.line_breaking import iter_line_break_units, keep_measurements_together
from pdf2zh.source_font import _ligature_cmap
from pdf2zh.translation_quality import (
    measured_quantity_matches,
    normalize_measurement_closers,
    normalize_scientific_cross_reference_placement,
)
from pdf2zh.translator import CodexTranslator


@pytest.mark.parametrize(
    "unit, prefix",
    [
        ("μs", "5"),
        ("µL", "2.5"),
        ("μM)", "17"),
        ("−1", "0.5 U mL"),
        ("^{−1})", "10 g L"),
    ],
)
def test_number_and_protected_unit_must_stay_together(unit, prefix):
    source = f"Recorded after {prefix} {{v1}}."
    context = [{"placeholder": "{v1}", "unicode_formula": unit}]
    validate = CodexTranslator._validate_contextual_translation
    assert validate(source, f"在{prefix}{{v1}}后记录。", context)
    assert not validate(source, f"在{prefix}后{{v1}}记录。", context)
    assert not validate(source, "在9.7 {v1}后记录。", context)


def test_temporal_order_change_requires_complete_measured_groups():
    source = "Measure 7 g L{v1} ABC for 2 h after observing 13 {v2} DEF for 4 h."
    context = [
        {"placeholder": "{v1}", "unicode_formula": "−1"},
        {"placeholder": "{v2}", "unicode_formula": "μM"},
    ]
    validate = CodexTranslator._validate_contextual_translation
    good = "观察13 {v2} DEF 4 h后，再测量7 g L{v1} ABC 2 h。"
    assert validate(source, good, context)
    assert not validate(source, good, [])
    assert not validate(source, good.replace("DEF", "ABC"), context)
    assert not validate(source, good.replace("4 h", "2 h"), context)
    assert not validate(source, good.replace("后，再", "之前"), context)
    assert not validate(source, good.replace("7 g", "7 mg"), context)
    assert not validate(source.replace("after", "before"), good, context)
    assert not validate(
        source, "观察13 {v1} DEF 4 h后，再测量7 g L{v2} ABC 2 h。", context
    )
    tr = CodexTranslator.__new__(CodexTranslator)
    tr.lang_in, tr.lang_out = "en", "zh"
    assert tr._accepted_contextual_translation(source, good, context) == good


def test_nonmeasurement_math_may_follow_the_qualifying_noun():
    assert CodexTranslator._validate_contextual_translation(
        "In Figure 3 {v9} is plotted.",
        "图3绘出了{v9}。",
        [{"placeholder": "{v9}", "unicode_formula": "x+y"}],
    )


def test_wrap_whole_measurements_and_retain_hard_breaks():
    text = "存储5 {v1}后，测得0.5 U mL{v2}。图4 {v3}，第5\n{v1}。"
    values = {"{v1}": "μs", "{v2}": "−1", "{v3}": "a+b"}
    spans = (m.span() for m in measured_quantity_matches(text, values))
    units = [
        u.text for u in keep_measurements_together(iter_line_break_units(text), spans)
    ]
    assert "".join(units) == text
    assert "5 {v1}" in units
    assert any("0.5 U mL{v2}" in s for s in units)
    assert not any("4 {v3}" in s or "5\n{v1}" in s for s in units)


def test_reference_frame_and_reference_to_a_paper_are_distinct():
    normalize = normalize_scientific_cross_reference_placement
    source = "We realigned the images using the central frame as reference [17]."
    target = "我们以中间帧为参考重新配准了图像[17]。"
    assert normalize(source, target) == target
    assert normalize(source, target.replace("[17]", "")) is None
    assert normalize(source, target.replace("[17]", "[12]")) is None
    assert normalize("See reference [17].", target) is None


def test_only_a_proven_duplicate_temperature_closer_is_removed():
    values = {"{v0}": "^{◦}C)", "{v1}": "^{◦}C)"}
    source = "We measured the core (2 {v0} and the surface (5 {v1}."
    target = "我们测量了核心（2 {v0}）和表面（5 {v1}）。"
    expected = "我们测量了核心（2 {v0}和表面（5 {v1}。"
    assert normalize_measurement_closers(source, target, values) == expected
    nested = "测定温度（均值（2 {v0}）。"
    assert normalize_measurement_closers("The mean (2 {v0}.", nested, values) == nested
    assert normalize_measurement_closers(source, target, {"{v0}": "x)"}) == target
    tr = CodexTranslator.__new__(CodexTranslator)
    tr.lang_in, tr.lang_out = "en", "zh"
    context = [{"placeholder": k, "unicode_formula": v} for k, v in values.items()]
    assert tr._accepted_contextual_translation(source, target, context) == expected
    assert (
        tr._accepted_contextual_translation(source, target.replace("5", "4"), context)
        is None
    )


def test_copyable_ligatures_require_both_font_bank_and_encoding_evidence():
    data = b"1 beginbfchar\n<01> <E09A>\nendbfchar"
    name = "ABCDEF+AdvOT01234abc.I+e0"
    spec = "[1/uniE09A]"
    assert _ligature_cmap(name, spec, data) == data.replace(b"E09A", b"0066006A")
    assert _ligature_cmap(name, spec.replace("A]", "B]"), data) == data
    assert _ligature_cmap(name[:-1] + "1", spec, data) == data
    assert _ligature_cmap("OtherFont", spec, data) == data
    unknown = data.replace(b"bfchar", b"bfrange")
    assert _ligature_cmap(name, spec, unknown) == unknown
