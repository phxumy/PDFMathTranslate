"""Validate group relationships while retaining the source publication data."""

from types import SimpleNamespace

import pytest
from test_cm_prose_and_region_recovery import run

from pdf2zh.converter import (
    _expand_subsection_title_bounds,
    _release_reference_opening_quotes,
    _source_list_markers,
)
from pdf2zh.journal_references import journal_work_title
from pdf2zh.translation_quality import normalize_formula_closers
from pdf2zh.translator import CodexTranslator as T


def test_numbered_code_triples_stay_bound_to_their_dimensions_and_figure():
    src = "The [[5,{v1} and [[8,{v2} codes in Fig.{v3}, and the [[9,{v4} in Fig.{v5}, are codes."
    dst = "图{v3}中的[[5,{v1}和[[8,{v2}码以及图{v5}中的[[9,{v4}编码均为编码。"
    values = ["1, 3]]", "3, 2]]", "2b", "1, 3]]", "7"]
    ctx = [
        {"placeholder": f"{{v{i}}}", "unicode_formula": v}
        for i, v in enumerate(values, 1)
    ]
    assert T._formula_order_preserves_labelled_relations(src, dst, ctx)
    assert not T._formula_order_preserves_labelled_relations(src, dst, ctx[:-1])
    for broken in (
        dst.replace("[[8", "[[3"),
        dst.replace("{v4}", "{v1}"),
        dst.replace("图{v3}", "表{v3}"),
        dst.replace("图{v5}", "图{v3}"),
    ):
        assert not T._formula_order_preserves_labelled_relations(src, broken, ctx)


def test_negative_magnitude_wrapped_to_left_margin_is_not_a_bullet():
    dash = run("–", x=42, size=8)
    offset = dash[0].x1 - 0.28
    body = run("127 dBm and an injected signal", x=offset, size=8)
    for ch in body:
        ch._pdf2zh_prose_word = ch.get_text().isalpha()
    assert not _source_list_markers(dash + body, set())
    bullet = run("–", x=38, size=8)
    assert _source_list_markers(bullet + body, set()) == {id(bullet[0])}


def test_mixed_reference_runs_release_only_the_quote_and_ordinary_articles():
    refs = [
        "25. A. Li, B. Cooper, {v0}Controlling physical signals,” AIP Adv. 9(11), 115309 (2019). "
        "26. C. Smith, D. Yun, {v1}, {v2} promising approach,” Phys. C 378-381, 1471–1474 (2002)."
    ]
    runs = [
        run("et al.", font="Times-Italic") + run(",“", x=53, font="Times-Roman"),
        run("et al.", font="Times-Italic"),
        run("“A", font="Times-Roman"),
    ]
    p = SimpleNamespace(region_kind="plain text", layout_class=4, break_offsets=[])
    _release_reference_opening_quotes(refs, runs, [0] * 3, [p], [[]])
    assert "{v0}, “Controlling" in refs[0] and "{v1}, “A promising" in refs[0]
    assert "".join(c.get_text() for c in runs[0]) == "etal."
    parts = refs[0].split(" 26. ")
    for ref in (parts[0], "26. " + parts[1]):
        (title,) = T._quoted_reference_title_spans(ref)
        assert T._reference_title_boundary_is_safe(ref, title)
        assert not T._reference_title_boundary_is_safe(ref, title.split()[0])


def test_taxonomic_title_requires_original_naming_authority_and_rank_order():
    src = "Revisiting the wasp genus myzinum latreille in north america (Hymenoptera, tiphiidae, myzininae)"
    dst = "重新考察北美的 Myzinum Latreille 属（Hymenoptera，Tiphiidae，Myzininae）"
    assert not T._reference_title_has_unsafe_residue(src, dst)
    assert T._reference_title_has_unsafe_residue(src, dst.replace("Myzinum", "Bombus"))
    assert T._reference_title_has_unsafe_residue(src, dst.replace("Tiphiidae，", ""))
    assert T._reference_title_has_unsafe_residue(src, dst.replace("Latreille", ""))


@pytest.mark.parametrize(
    "ref,title",
    [
        (
            "7. Cooper FR. An analysis of field data. Albany, NY: Academic Press; 2010.",
            "An analysis of field data",
        ),
        (
            "10. Wang J. Methods for counting city birds: Springer; 2016.",
            "Methods for counting city birds",
        ),
        (
            "4. Young S. Local diversity in urban parks. Ecology. 2010; 11(1): [[PDF2ZH_FLOW_37]]",
            "Local diversity in urban parks",
        ),
        (
            "2. Rao R. Response of bees to vegetation. CitiesAlive: 11th Annual Green Roof Conference. 2013:1–11.",
            "Response of bees to vegetation",
        ),
        (
            "9. Wright JT. A survey of animal distribution. In: Li R, Brown A, editors. Field manual: Proceedings of the regional meeting, Albany; 2012.",
            "A survey of animal distribution",
        ),
    ],
)
def test_short_bibliographic_imprint_remains_unchanged(ref, title):
    assert journal_work_title(ref) == title
    assert T._reference_title_boundary_is_safe(ref, title)
    assert not T._reference_title_boundary_is_safe(ref, title.split()[0])


def test_caption_prime_stays_inside_the_parentheses():
    source = "Primes({v3} in the axes indicate the rotating frame."
    target = "坐标轴中{v3}上的撇号表示旋转参考系。"
    assert (
        normalize_formula_closers(source, target, {"{v3}": "′)"})
        == "坐标轴上的撇号（{v3}表示旋转参考系。"
    )
    assert normalize_formula_closers(source, target, {"{v3}": "f)"}) == target


def test_expand_only_to_the_unused_width_of_the_following_paragraph():
    def item(region, x0, x1, y):
        return SimpleNamespace(region_kind=region, x0=x0, x1=x1, y0=y, y1=y + 9, size=9)

    ps = [
        item("title", 54, 62, 420),
        item("title", 72, 166, 420),
        item("plain text", 54, 297, 396),
    ]
    words = ["{v0}", "Circuit Design", "The circuit is ..."]
    _expand_subsection_title_bounds(
        words + ["aside"], ps + [item("title", 200, 270, 420)], 612
    )
    assert ps[1].x1 == 166
    _expand_subsection_title_bounds(words, ps, 612)
    assert ps[1].x1 == 297
