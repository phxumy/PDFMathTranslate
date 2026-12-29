"""A reviewed scan keeps the source image, never the discarded OCR layer."""

import hashlib

import pymupdf as pdf
import pytest

from script.typeset_reviewed_scan import _atoms, _break_lines, _text_atom, typeset


def _sample():
    with pdf.open() as doc:
        p = doc.new_page(width=190, height=255)
        image = pdf.Pixmap(pdf.csGRAY, pdf.IRect(0, 0, 190, 255), False)
        image.clear_with(112)
        p.insert_image(p.rect, pixmap=image)
        p.insert_text((25, 92), "wrong OCR", render_mode=3)
        data = doc.tobytes()
    transcript = {
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "entries": {
            "p1": {
                "text": "For {v3} only.",
                "zh": "For {v3} only.",
                "math": {"{v3}": "T_{c}^{2}"},
            },
        },
        "pages": [
            {
                "keep": [[2, 4, 188, 51]],
                "regions": [{"box": [9, 60, 182, 240], "size": 11, "ids": ["p1"]}],
            }
        ],
    }
    font = pdf.Font("tiro")
    return data, transcript, dict(body=font, latin=font, italic=pdf.Font("tiit"))


def test_reviewed_scan_keeps_clipped_native_image_and_exact_original_in_bilingual():
    data, spec, fonts = _sample()
    single, pair, report = typeset(data, spec, fonts)
    assert report[0]["lines"] == 1
    with (
        pdf.open(stream=data, filetype="pdf") as old,
        pdf.open(stream=single, filetype="pdf") as new,
        pdf.open(stream=pair, filetype="pdf") as dual,
    ):
        assert len(new) == 1 and len(dual) == 2
        assert "wrong OCR" in dual[0].get_text()
        assert "wrong OCR" not in new[0].get_text()
        assert "only." in new[0].get_text()
        assert new[0].get_text() == dual[1].get_text()
        assert new[0].get_pixmap().digest == dual[1].get_pixmap().digest
        assert old[0].get_pixmap().digest == dual[0].get_pixmap().digest
        assert new[0].get_pixmap().pixel(22, 17) == old[0].get_pixmap().pixel(22, 17)
        assert new[0].get_pixmap().pixel(22, 225) == (255, 255, 255)


@pytest.mark.parametrize(
    "failure", ["source", "overlap", "repeat", "missing", "tiny", "unknown"]
)
def test_incomplete_scan_proofs_do_not_publish(failure):
    data, spec, fonts = _sample()
    box = spec["pages"][0]["regions"][0]
    if failure == "source":
        spec["source_sha256"] = "0" * 64
    elif failure == "overlap":
        box["box"][1] = 20
    elif failure == "repeat":
        box["ids"].append("p1")
    elif failure == "tiny":
        box["box"][3] = 63
    elif failure == "unknown":
        spec["entries"]["p1"]["math"]["{v3}"] = "T^{c"
    else:
        spec["entries"]["p1"]["zh"] = "For only."
    with pytest.raises(ValueError):
        typeset(data, spec, fonts)


def test_scripts_share_the_same_origin_and_nested_punctuation_cannot_start_a_row():
    _, spec, fonts = _sample()
    atoms = list(_atoms(spec["entries"]["p1"], fonts))
    sub, sup = atoms[2].glyphs[1:]
    assert sub.x == sup.x and sub.y > 0 > sup.y
    words = [_text_atom(t, fonts) for t in ["A", "B", ")", "."]]
    line_length = sum(t.width for t in words[:3]) + 0.01
    rows = list(_break_lines([words], line_length, 0))
    assert ["".join(t.text for t in r) for _, r, _ in rows] == ["A", "B)."]
