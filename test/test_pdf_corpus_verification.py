"""Exercise the offline regression checks using only small synthetic pages."""

import hashlib

import pymupdf
import pytest

from script.verify_pdf_corpus import _prose_collisions, _region_text, check_case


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
