"""Typeset a corrected transcript over single-image scientific scans.

This module is an opt-in finishing step for pages whose OCR is not safe
enough to reflow. The caller supplies a hash-bound transcript, the parts
of each scan to retain and a layout in PDF points. All formulas are data,
never executable markup. Authors, figures and bibliography can remain at
native resolution without retaining the erroneous invisible OCR layer.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from math import isfinite

import pymupdf as pdf

_TOKEN = re.compile(r"\{v\d+\}")
_SCRIPT = re.compile(r"([_^])\{([^{}]+)\}")
_WORDS = re.compile(
    r"\{v\d+\}|\[\d+(?:[\s,\-–]+\d+)*\]|"
    r"[A-Za-z0-9À-ÖØ-öø-ÿ]+(?:[./’-][A-Za-z0-9À-ÖØ-öø-ÿ]+)*[%²]?|\s+|."
)
_OPENING = "（【“‘《〈(["
_CLOSING = "）】”’》〉，。？！：；、,.?!:;)]％%"


@dataclass(frozen=True)
class _Ink:
    x: float
    y: float
    font: str
    scale: float
    text: str


@dataclass(frozen=True)
class _Atom:
    text: str
    width: float
    glyphs: tuple[_Ink, ...]


def _text_atom(text, fonts, math=False):
    """Measure in ems. Place adjacent sub- and superscripts on the same base."""
    pos = 0.0
    glyphs = []

    def paint(x, fragment, scale=1.0, y=0.0):
        for i, char in enumerate(fragment):
            face = "latin" if ord(char) < 0x3000 else "body"
            roman = fragment in {
                "tot",
                "ph",
                "el",
                "ref",
                "total",
                "bs",
                "LT",
                "MI",
                "SW",
            } or (char == "n" and i and fragment[i - 1] == "Z")
            if math and not roman and (char in "xygnkTStJ" or "α" <= char <= "ω"):
                face = "italic"
            if not fonts[face].has_glyph(ord(char)):
                face = next((k for k in fonts if fonts[k].has_glyph(ord(char))), None)
            if face is None:
                raise ValueError(f"no glyph for U+{ord(char):04X}")
            glyphs.append(_Ink(x, y, face, scale, char))
            x += fonts[face].text_length(char, fontsize=scale)
        return x

    if math:
        cursor = 0
        seen = set()
        base = 0
        for match in _SCRIPT.finditer(text):
            head = text[cursor : match.start()]
            if "{" in head or "}" in head or "_" in head or "^" in head:
                raise ValueError("unsupported math script")
            if head or match[1] in seen:
                base = paint(pos, head)
                seen.clear()
            seen.add(match[1])
            pos = max(
                pos, paint(base, match[2], 0.68, -0.43 if match[1] == "^" else 0.23)
            )
            cursor = match.end()
        if re.search(r"[{}_^]", text[cursor:]):
            raise ValueError("unfinished math script")
        pos = paint(pos, text[cursor:])
    else:
        pos = paint(0.0, text)
    return _Atom(text, pos, tuple(glyphs))


def _atoms(entry, fonts):
    source, target, mapping = entry["text"], entry["zh"], entry["math"]
    expected = Counter(_TOKEN.findall(source))
    if (
        expected != Counter(_TOKEN.findall(target))
        or expected != Counter(mapping.keys())
        or not target.strip()
        or re.search(r"[{}$]|\[\[PDF2ZH_", _TOKEN.sub("", target))
    ):
        raise ValueError("incomplete formula mapping or untranslated markers")
    for word in _WORDS.findall(target):
        if word in mapping:
            value = mapping[word]
            if not value or re.search(r"[\r\n$]", value):
                raise ValueError("empty or multiline math")
            # Long lists in captions can wrap after a comma, never in
            # the middle of a decimal, script, interval or chemical group.
            pieces = (
                re.split(r"(?<=,)(?= \d)", value) if value.count(",") > 3 else [value]
            )
            for piece in pieces:
                yield _text_atom(piece.strip(), fonts, math=True)
        else:
            yield _text_atom(" " if word.isspace() else word, fonts)


def _break_lines(paragraphs, limit, indent):
    for paragraph in paragraphs:
        line, current, offset = [], indent, indent
        for atom in paragraph:
            if atom.text == " " and not line:
                continue
            if current + atom.width > limit and line:
                carry = []
                while line and line[-1].text == " ":
                    line.pop()
                if line and atom.text[0] in _CLOSING:
                    while line and line[-1].text[0] in _CLOSING:
                        carry.insert(0, line.pop())
                    if line:
                        carry.insert(0, line.pop())
                while line and line[-1].text[-1] in _OPENING:
                    carry.insert(0, line.pop())
                if line:
                    yield offset, line, False
                    offset = 0.0
                line = carry
                current = offset + sum(t.width for t in carry)
                if atom.text == " ":
                    continue
            if current + atom.width > limit + 1e-5:
                raise ValueError("indivisible word wider than its column")
            line.append(atom)
            current += atom.width
        if line:
            yield offset, line, True


def _compose(writer, rect, style, paragraphs, fonts):
    size = float(style["size"])
    smallest = float(style.get("min_size", size))
    leading = float(style.get("leading", 1.39))
    indent = float(style.get("indent", 0))
    align = style.get("align", "justify")
    if not (4 <= smallest <= size <= 120 and 1.1 <= leading <= 3 and 0 <= indent <= 8):
        raise ValueError("invalid text metrics")
    while size >= smallest - 1e-5:
        lines = list(_break_lines(paragraphs, rect.width / size, indent))
        height = (len(lines) - 1) * leading * size + 1.39 * size
        if lines and height <= rect.height + 0.01:
            break
        size -= 0.05
    else:
        raise ValueError(f"text does not fit region {style['ids']}")
    baseline = rect.y0 + size
    for offset, words, last in lines:
        x = rect.x0 + offset * size
        free = rect.x1 - x - sum(item.width for item in words) * size
        if align == "center":
            x += free / 2
        gap = 0.0
        if align == "justify" and not last and len(words) > 1:
            gap = min(0.16 * size, max(0, free / (len(words) - 1)))
        for item in words:
            for glyph in item.glyphs:
                writer.append(
                    (x + glyph.x * size, baseline + glyph.y * size),
                    glyph.text,
                    font=fonts[glyph.font],
                    fontsize=size * glyph.scale,
                )
            x += item.width * size + gap
        baseline += leading * size
    return dict(
        ids=style["ids"],
        points=round(size, 2),
        lines=len(lines),
        spare=round(rect.height - height, 2),
    )


def _retain_original_scan(page, keep):
    images = page.get_images()
    if page.rotation or len(images) != 1 or page.get_links() or page.get_drawings():
        raise ValueError(
            "expected an unrotated scan with one image and no vector objects or links"
        )
    xref, name = images[0][0], images[0][7]
    rects = page.get_image_rects(xref, transform=True)
    if len(rects) != 1 or not re.fullmatch(r"[a-zA-Z0-9_]+", name):
        raise ValueError("unrecognized scan resource")
    bounds, transform = rects[0]
    if (
        bounds.get_area() < 0.9 * page.rect.get_area()
        or transform.a <= 0
        or transform.d <= 0
        or transform.b
        or transform.c
        or page.cropbox != page.mediabox
    ):
        raise ValueError("unsupported image transform")

    def region(rect):
        r = rect * ~page.transformation_matrix
        return f"{r.x0:.5f} {r.y0:.5f} {r.width:.5f} {r.height:.5f}"

    clip = "\n".join(f"{region(r)} re" for r in keep)
    left, bottom, width, height = region(bounds).split()
    stream = f"q\n{clip}\nW n\n{width} 0 0 {height} {left} {bottom} cm /{name} Do\nQ\n"
    doc = page.parent
    ref = doc.get_new_xref()
    doc.update_object(ref, "<<>>")
    doc.update_stream(ref, stream.encode("ascii"))
    page.set_contents(ref)


def typeset(source: bytes, spec: dict, fonts: dict):
    """Return standalone Chinese and interleaved bilingual PDFs and fit statistics."""
    if hashlib.sha256(source).hexdigest() != spec["source_sha256"]:
        raise ValueError("wrong source for this transcript")
    with pdf.open(stream=source, filetype="pdf") as original, pdf.open() as dest:
        if len(original) != len(spec["pages"]):
            raise ValueError("missing page plan")
        wanted = Counter(spec["entries"].keys())
        used = Counter()
        stats = []
        dest.insert_pdf(original)
        for page, plan in zip(dest, spec["pages"], strict=True):
            keep = [pdf.Rect(row) for row in plan["keep"]]
            panels = [pdf.Rect(row["box"]) for row in plan["regions"]]
            checked = []
            if not keep or not panels:
                raise ValueError("each page needs text and a retained scan region")
            for r in keep + panels:
                if (
                    not all(isfinite(x) for x in r)
                    or r.is_empty
                    or not page.rect.contains(r)
                    or any(r.intersects(other) for other in checked)
                ):
                    raise ValueError("invalid or overlapping regions")
                checked.append(r)
            _retain_original_scan(page, keep)
            writer = pdf.TextWriter(page.rect)
            for rect, region in zip(panels, plan["regions"], strict=True):
                used.update(region["ids"])
                paragraphs = [
                    list(_atoms(spec["entries"][id_], fonts)) for id_ in region["ids"]
                ]
                stats.append(_compose(writer, rect, region, paragraphs, fonts))
            writer.write_text(page, color=(0, 0, 0))
        if used != wanted:
            raise ValueError("each transcript block must occur exactly once")
        dest.set_metadata({"title": spec.get("title", ""), "subject": "中文译文"})
        dest.subset_fonts(fallback=True)
        mono = dest.tobytes(garbage=4, deflate=True)
        with pdf.open(stream=mono, filetype="pdf") as tr, pdf.open() as bilingual:
            bilingual.insert_pdf(original)
            bilingual.insert_pdf(tr)
            bilingual.select(
                [n for i in range(len(original)) for n in (i, len(original) + i)]
            )
            dual = bilingual.tobytes(garbage=4, deflate=True)
    return mono, dual, stats
