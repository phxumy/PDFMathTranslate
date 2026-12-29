"""Exercise the offline regression checks using only small synthetic pages."""

import hashlib
from types import SimpleNamespace

import pymupdf
import pytest

from script.verify_pdf_corpus import (
    _dotted_reference_numbers,
    _missing_math_functions,
    _prose_collisions,
    _region_text,
    check_case,
)
from script.verify_pdf_corpus import _unexpected_prose_count


def test_named_operators_and_repeated_exponentials_are_counted_separately():
    source = "S = −Tr[ρ ln ρ]. exp (x), exp{−y}, catalog (index)"
    assert _missing_math_functions(source, "exp{−y}, Tr [ρ ln ρ] and exp(x)") == {}
    assert _missing_math_functions(source, "ρ ρ, exp(x)") == {"Tr": 1, "exp": 1}
    assert _missing_math_functions("a catalog (index)", "目录（索引）") == {}


def test_mixed_page_foreign_prose_is_visible_even_amid_chinese_paragraphs():
    source = "Editors Иванов and Lee. An extended study."
    good = "编辑 Иванов 和 Lee。扩展研究。"
    assert not _unexpected_prose_count(source, good)
    assert _unexpected_prose_count(source, good + "Частота измерения сигнала") >= 18


def _case(tmp_path, *, label_x=50, text="Label 2.75", badge_x=50):
    for name in ("source", "mono", "dual"):
        with pymupdf.open() as doc:
            for copy in range(2 if name == "dual" else 1):
                translated = name == "mono" or copy == 1
                page = doc.new_page()
                page.insert_text(
                    (label_x if translated else 50, 120),
                    text if translated else "Label 2.75",
                )
                page.insert_text((badge_x if translated else 50, 80), "Anna Chen")
                page.insert_link(
                    {
                        "kind": pymupdf.LINK_URI,
                        "uri": "https://orcid.org/0000-0000-0000-0000",
                        "from": pymupdf.Rect(105, 69, 116, 80),
                    }
                )
            doc.save(tmp_path / (name + ".pdf"))
    return {
        "id": "example",
        "mode": "fast",
        "source": "source.pdf",
        "source_sha256": hashlib.sha256(
            (tmp_path / "source.pdf").read_bytes()
        ).hexdigest(),
        "mono": "mono.pdf",
        "dual": "dual.pdf",
        "badge_pages": [1],
        "link_pages": [1],
        "anchors": [
            {"name": "labels", "page": 1, "box": [10, 90, 320, 140], "pattern": "Label"}
        ],
        "tables": [{"page": 1, "box": [10, 90, 320, 140]}],
        "checks": [{"name": "numbers", "require": r"Label2\.75"}],
    }


@pytest.mark.parametrize(
    ("line", "passes"),
    [("1. Lee A.", True), ("1.2 Data", False), ("Text about 1. Brown.", False)],
)
def test_dotted_reference_labels_require_the_line_start(tmp_path, line, passes):
    case = _case(tmp_path, text=line)
    case["checks"] = [
        {"name": "references", "reference_range": [1, 1], "numbering": "dotted"}
    ]
    errors = check_case(case, tmp_path)["failures"]
    assert (not any("dotted references" in str(e) for e in errors)) == passes


def test_an_article_number_is_not_an_extra_label_before_a_doi():
    text = (
        "1. Lee A. A long title. Journal of Science. 2019; 16: \n"
        "3. https://doi.org/10.1234/one\n2. Doe J. A second article.\n"
        "3. https://doi.org/10.1234/three"
    )
    assert list(_dotted_reference_numbers(text)) == [1, 2, 3]
    assert list(_dotted_reference_numbers(text.replace("16: ", "16. "))) == [1, 3, 2, 3]
    assert list(_dotted_reference_numbers(text.replace("2. Doe", "3. Doe"))) == [
        1,
        3,
        3,
    ]


def test_bilingual_link_rectangles_cannot_drift_on_an_otherwise_identical_page(
    tmp_path,
):
    case = _case(tmp_path)
    case["check_link_pairs"] = True
    assert not check_case(case, tmp_path)["failures"]
    with pymupdf.open(tmp_path / "dual.pdf") as doc:
        link = doc[1].get_links()[0]
        doc.xref_set_key(link["xref"], "Rect", "[32 41 125 57]")
        doc.save(tmp_path / "moved.pdf")
    case["dual"] = "moved.pdf"
    result = check_case(case, tmp_path)
    assert any("dual link positions" in str(error) for error in result["failures"])


def test_verifier_checks_the_original_edition_and_both_sides(tmp_path):
    case = _case(tmp_path)
    result = check_case(case, tmp_path)
    assert not result["failures"]
    assert result["pages"][0]["badge_glyphs"] > 0
    assert result["pages"][0]["decimal_cells"] == 1
    assert result["pages"][0]["pixel_match"] == [True, True]
    with pytest.raises(ValueError, match="SHA-256"):
        check_case(dict(case, source_sha256="wrong"), tmp_path)
    with pytest.raises(ValueError, match="page|selection"):
        check_case(dict(case, prose_pages=[2]), tmp_path)


def test_baseline_checks_distinguish_visible_collisions_from_adjacent_rows():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 100), "电子科技", fontname="china-s", fontsize=10)
        page.insert_text((40, 112), "电子科技", fontname="china-s", fontsize=10)
        assert _prose_collisions(page) == 0
        assert _region_text(page, [35, 98, 81, 103]) == ("电子科技", 10)
        page.insert_text((50, 100), "ABC", fontsize=9)
        assert _prose_collisions(page) > 0


def test_cff_outline_disambiguates_a_raised_radical_from_a_real_collision():
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.t2CharStringPen import T2CharStringPen

    builder = FontBuilder(1000, isTTF=False)
    builder.setupGlyphOrder([".notdef", "p"])
    chars = {}
    for name in (".notdef", "p"):
        pen = T2CharStringPen(700, None)
        pen.moveTo((50, -350))
        pen.lineTo((250, -930))
        pen.lineTo((700, 40))
        pen.closePath()
        chars[name] = pen.getCharString()
    builder.setupCFF("Test", {}, chars, {})
    data = builder.font["CFF "].compile(builder.font)
    fonts = [(1, "cff", "Type1", "ABCDEF+Test")]
    common = dict(type=0, size=10, dir=(1, 0), wmode=0)
    han = dict(**common, font="Han", chars=[(ord("字"), 9, (10, 18), (10, 10, 20, 20))])
    radical = dict(**common, font="Test", chars=[(112, 1, (10, 21), (10, 13, 17, 23))])
    page = SimpleNamespace(
        get_texttrace=lambda: [han, radical],
        get_fonts=lambda: fonts,
        parent=SimpleNamespace(extract_font=lambda ref: ("Test", "cff", "Type1", data)),
    )
    assert _prose_collisions(page) == 0
    # Unknown subset, inconsistent advance, or an actual ink collision:
    # none may be silently accepted as a raised symbol.
    fonts.append((2, "cff", "Type1", "DEFABC+Test"))
    assert _prose_collisions(page) == 1
    fonts.pop()
    radical["chars"] = [(112, 1, (10, 21), (10, 13, 19, 23))]
    assert _prose_collisions(page) == 1
    radical["chars"] = [(112, 1, (10, 17), (10, 9, 17, 19))]
    assert _prose_collisions(page) == 1


def test_fractional_precise_width_matches_after_resetting_the_right_origin(tmp_path):
    case = _case(tmp_path)
    with pymupdf.open(tmp_path / "source.pdf") as src:
        with pymupdf.open() as one:
            page = one.new_page(width=607.536, height=810)
            page.show_pdf_page(page.rect, src, 0)
            one.save(tmp_path / "single.pdf")
        with pymupdf.open(tmp_path / "single.pdf") as single, pymupdf.open() as pair:
            rect = single[0].rect
            sheet = pair.new_page(width=2 * rect.width, height=rect.height)
            sheet.show_pdf_page(rect, single, 0)
            sheet.show_pdf_page(rect + (rect.width, 0, rect.width, 0), single, 0)
            pair.save(tmp_path / "spread.pdf")
    result = check_case(
        dict(
            id=case["id"],
            source="single.pdf",
            mono="single.pdf",
            dual="spread.pdf",
            mode="precise",
            strict_render=True,
        ),
        tmp_path,
    )
    assert not result["failures"]
    assert result["pages"][0]["pixel_match"] == [True, True]


@pytest.mark.parametrize(
    ("settings", "error"),
    [
        ({"text": "Label 2.57"}, "table values or positions"),
        ({"label_x": 57}, "misplaced text"),
        ({"badge_x": 63}, "shifted names near ORCID"),
        ({"text": "Label 2.75 {v3}"}, "exposed tokens"),
        ({"text": "Missing"}, "required text missing"),
    ],
)
def test_verifier_does_not_accept_matching_but_incorrect_outputs(
    tmp_path, settings, error
):
    result = check_case(_case(tmp_path, **settings), tmp_path)
    assert error in [item[1] for item in result["failures"]]
