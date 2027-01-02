"""Offline checks for a private PDF corpus. Never upload a PDF or invoke a model.

Usage: python script/verify_pdf_corpus.py manifest.json --report results.json
Paths are relative to the manifest unless absolute. An optional source digest
prevents accidentally substituting a different edition with the same filename.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from functools import lru_cache
from io import BytesIO
from math import isfinite
from pathlib import Path

import pymupdf

_INTERNAL = re.compile(
    r"\[\[PDF2ZH_|\{\{?\s*v\s*\d+\s*\}\}?|\(cid:\d+\)", re.IGNORECASE
)
_CJK = re.compile(r"[\u3400-\u9fff]")
_OTHER_PROSE = re.compile(
    r"[Ѐ-ӿ]{2,}|[ぁ-ゖァ-ヺ]{2,}|[가-힣]{2,}|[א-ת]{2,}|[ء-ي]{2,}|[ก-๎]{2,}|[ऀ-ॿ]{2,}"
)


def _unexpected_prose_count(source, target):
    """Check mixed pages even if other paragraphs contain many Chinese glyphs."""
    original = {s.casefold() for s in _OTHER_PROSE.findall(source)}
    return sum(
        len(s) for s in _OTHER_PROSE.findall(target) if s.casefold() not in original
    )


_ENGLISH_RUN = re.compile(r"(?<![A-Za-z])(?:[a-z]{2,}[\s,;:.-]+){6,}[a-z]{2,}\b")
_MATH_FUNCTION = re.compile(
    r"(?<![A-Za-z])(Tr|exp|ln|log|sin|cos|tan)\s*(?=[(\[{（［])"
)

_INTERRUPTED_MATH = re.compile(
    r"[=≈≃≡≤≥≲≳](?:为|等于|约为|是)(?=[+\-−.]?\d)"
    r"|[=≈∼≃≡≤≥≲≳]\d+(?:\.\d+)?(?:为|是)(?=[fpnμµumckMGT]?(?:Hz|m|s|V|W|A|K|Pa|eV)(?![A-Za-z]))"
    r"|[∈∊][\[(［（][+−-]?\d+(?:\.\d+)?[\u3400-\u9fff]{2,}"
)


def _interrupted_math(source, target):
    """Report new prose inside a printed relation, unit or numeric interval."""

    def instances(text):
        return Counter(_INTERRUPTED_MATH.findall("".join(text.split())))

    return sum((instances(target) - instances(source)).values())


def _covered_graphics(source, target):
    """Flag new text across persistent compact artwork, including vector logos.

    A previously empty area must contain multiple translated glyph centers.
    Text already on a colored background is not evidence of an obstruction.
    """

    def graphics(page):
        return {
            tuple(round(x, 1) for x in bounds)
            for kind, bounds in page.get_bboxlog()
            if kind in {"fill-path", "fill-image"}
            and 12 <= bounds[2] - bounds[0] <= 120
            and 7 <= bounds[3] - bounds[1] <= 48
        }

    original = graphics(source)
    if not original:
        return 0
    common = original & graphics(target)
    if not common:
        return 0

    def centers(page, translated=False):
        cells = defaultdict(list)
        for run in page.get_texttrace():
            if run["type"] == 3:
                continue
            for code, _, _, (x0, y0, x1, y1) in run["chars"]:
                if code <= 32 or (translated and not 0x3400 <= code <= 0x9FFF):
                    continue
                x, y = (x0 + x1) / 2, (y0 + y1) / 2
                cells[int(y // 16)].append((x, y))
        return cells

    def inside(cells, left, top, right, bottom):
        return {
            (x, y)
            for band in range(int(top // 16), int(bottom // 16) + 1)
            for x, y in cells.get(band, ())
            if left < x < right and top < y < bottom
        }

    before, after = centers(source), centers(target, True)
    hits = set()
    for box in common:
        overlap = inside(after, *box)
        if len(overlap) >= 2 and not inside(before, *box):
            hits.update(overlap)
    return len(hits)


def _detached_slashes(source, target):
    """Detect a vector division sign left in place when its operands moved.

    Independent of text extraction order and of the translation engine's
    formula tags. Only flag a stationary four-sided slash with two close
    source operands that no longer has either operand beside it.
    """

    def candidates(page):
        return {
            tuple(round(n, 1) for n in rect)
            for kind, rect in page.get_bboxlog()
            if kind == "fill-path"
            and 4 < rect[3] - rect[1] < 22
            and 0.2 < (rect[2] - rect[0]) / (rect[3] - rect[1]) < 0.8
        }

    boxes = candidates(source)
    if not boxes:
        return 0
    stationary = boxes & candidates(target)
    if not stationary:
        return 0
    strokes = set()
    for draw in source.get_drawings():
        rect = tuple(round(v, 1) for v in draw["rect"])
        if rect not in stationary or draw["type"] != "f":
            continue
        path = draw["items"]
        if len(path) not in (3, 4) or any(item[0] != "l" for item in path):
            continue
        points = {(round(p.x, 1), round(p.y, 1)) for item in path for p in item[1:]}
        x0, y0, x1, y1 = rect
        ends = [sorted(x for x, v in points if v == y) for y in (y0, y1)]
        if (
            len(points) == 4
            and all(
                len(edge) == 2 and edge[1] - edge[0] < 0.19 * (y1 - y0) for edge in ends
            )
            and ends[0][0] > ends[1][1]
        ):
            strokes.add(rect)
    if not strokes:
        return 0

    def operands(page):
        rows = defaultdict(list)
        for run in page.get_texttrace():
            if run["type"] == 3:
                continue
            for code, _, (_, base), (left, _, right, _) in run["chars"]:
                if 0 < code < 128 and (chr(code).isalnum() or chr(code) in "()"):
                    rows[int(base // 12)].append((code, base, left, right))
        return rows

    def adjacent(rows, rect):
        x0, y0, x1, y1 = rect
        tolerance = (y1 - y0) * 0.21
        return {
            (side, code)
            for k in range(int(y0 // 12), int((y1 + tolerance) // 12) + 1)
            for code, base, left, right in rows.get(k, ())
            if y0 + tolerance < base < y1 + tolerance
            for side, gap in ((0, x0 - right), (1, left - x1))
            if abs(gap) < tolerance
        }

    before, after = operands(source), operands(target)
    hits = 0
    for rect in strokes:
        pair = adjacent(before, rect)
        if {side for side, _ in pair} == {0, 1} and not (pair & adjacent(after, rect)):
            hits += 1
    return hits


_RESTORE_MATRIX = re.compile(
    rb"(?<!\S)Q\s+((?:[-+.\dEe]+\s+){6})cm\s+(?=BT\b|q\b|Q\b|$)"
)


def _malformed_transforms(page, checked):
    """Inspect generated page and form matrices even when a viewer recovers."""
    errors = 0
    for ref in [*page.get_contents(), *(row[0] for row in page.get_xobjects())]:
        if not ref or ref in checked:
            continue
        checked.add(ref)
        stream = page.parent.xref_stream(ref) or b""
        errors += sum(
            bool(re.search(rb"[eE][+-]?\d", match[1]))
            for match in _RESTORE_MATRIX.finditer(stream)
        )
    return errors


def _painted_radicands(page):
    """Read the glyphs under a four-path radical in the *rendered* page.

    Counting paths or comparing text alone misses a root left behind after
    reflow. Check the joints of the tip, descending leg, rise and roof using
    the PDF paint log. This is independent of segmentation and of text order.
    """
    paints = page.get_bboxlog()
    roofs = []
    for i, (kind, box) in enumerate(paints):
        if i < 3 or kind != "fill-path" or not 0.035 < box[3] - box[1] < 2:
            continue
        if any(paints[j][0] != "fill-path" for j in range(i - 3, i)):
            continue
        tip, leg, rise = (paints[j][1] for j in range(i - 3, i))
        em = rise[3] - rise[1]
        if (
            2.1 < em < 24
            and 0.14 < (rise[2] - rise[0]) / em < 0.52
            and 0.01 < (box[3] - box[1]) / em < 0.12
            and 0.25 < (box[2] - box[0]) / em < 7.5
            and abs(box[1] - rise[1]) < 0.035 * em
            and -0.01 < (rise[2] - box[0]) / em < 0.14
            and abs(leg[3] - rise[3]) < 0.035 * em
            and -0.01 < (leg[2] - rise[0]) / em < 0.14
            and 0.18 < (leg[3] - leg[1]) / em < 0.65
            and abs(tip[1] - leg[1]) < 0.035 * em
            and abs(tip[2] - leg[0]) < 0.07 * em
            and 0.03 < (tip[3] - tip[1]) / em < 0.33
            and 0.04 < (tip[2] - tip[0]) / em < 0.35
        ):
            roofs.append((box[0], box[1], box[2], em))
    result = Counter()
    if not roofs:
        return result
    rows = defaultdict(list)
    for run in page.get_texttrace():
        if run["type"] == 3 or tuple(run["dir"]) != (1, 0):
            continue
        for code, _, (_, y), (x0, _, x1, _) in run["chars"]:
            if 0 < code < 0x110000 and not chr(code).isspace():
                rows[int(y // 12)].append(((x0 + x1) / 2, y, chr(code)))
    for left, top, right, em in roofs:
        covered = sorted(
            (x, y, ch)
            for k in range(int(top // 12), int((top + 1.3 * em) // 12) + 1)
            for x, y, ch in rows.get(k, ())
            if left < x < right and 0.18 * em < y - top < 1.28 * em
        )
        label = "".join(ch for _, _, ch in covered)
        if label and "\ufffd" not in label:
            result[unicodedata.normalize("NFKC", label)] += 1
    return result


def _missing_math_functions(source, target):
    """Report missing named operators, independent of paragraph reordering."""
    src = Counter(_MATH_FUNCTION.findall(source))
    dst = Counter(_MATH_FUNCTION.findall(target))
    return dict(src - dst)


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for data in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(data)
    return digest.hexdigest()


def _compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _dotted_reference_numbers(text):
    """Separate bibliography labels from a wrapped volume/page/DOI tail."""
    for candidate in re.finditer(r"(?m)^[ \t]*(\d{1,4})\.[ \t]+(?=[^\s\d])", text):
        # A line ending in "2018; 18:" can push the article number and
        # DOI to the next baseline. Keep the strict sequence requirement
        # for every other label, including entries consisting only of URLs.
        if re.match(
            r"https?://(?:dx\.)?doi\.org/10\.\d{4,9}/\S+",
            text[candidate.end() : candidate.end() + 180],
            re.I,
        ) and re.search(
            r"\b(?:19|20)\d\d;\s*\d{1,5}(?:\s*\(\d+\))?:[ \t]*\r?\n$",
            text[max(0, candidate.start() - 70) : candidate.start()],
        ):
            continue
        yield int(candidate[1])


def _decimal_positions(page, box):
    """Match values independently of text extraction order or attached notes."""
    result = []
    for x, y, _, _, word, *_ in page.get_text("words", clip=pymupdf.Rect(box)):
        for match in re.finditer(r"\d+\.\d+", word):
            result.append((match[0], x, y))
    return result


def _moved_decimals(source, target, box, tolerance):
    expected = _decimal_positions(source, box)
    actual = _decimal_positions(target, box)
    missing = _unmatched(expected, actual, tolerance, tolerance)
    return len(expected), missing, len(actual) - len(expected) + missing


def _page_image(page, *, clip=None, scale=1):
    # A right-hand page may start at a non-integral PDF coordinate. Render
    # both halves in their own coordinate system before comparing pixels.
    matrix = pymupdf.Matrix(scale, scale)
    if clip is not None:
        matrix.pretranslate(-clip.x0, -clip.y0)
    pix = page.get_pixmap(matrix=matrix, clip=clip, alpha=False)
    return (pix.width, pix.height, hashlib.sha256(pix.samples_mv).hexdigest())


def _identical_uncached_renders(first, second):
    """Check identical streams without color or tiling state from another page.

    MuPDF can reuse a pattern that was painted on the preceding original
    page. Do not use a pixel tolerance. Require exact hashes at two scales
    after independently clearing the local render cache for each image.
    """
    if first.read_contents() != second.read_contents():
        return False
    for scale in (1, 2):
        pymupdf.TOOLS.store_shrink(100)
        a = _page_image(first, scale=scale)
        pymupdf.TOOLS.store_shrink(100)
        b = _page_image(second, scale=scale)
        if a != b:
            return False
    return True


def _text(page, clip=None):
    return page.get_text("text", flags=pymupdf.TEXT_PRESERVE_WHITESPACE, clip=clip)


def _uri_count(page):
    return Counter(link["uri"] for link in page.get_links() if link.get("uri"))


def _link_index(link):
    """Explicit /FitR destinations can have one-based string page numbers."""
    index = link.get("page", -1)
    if isinstance(index, str):
        return int(index) - 1 if index.isdecimal() else -1
    return index if isinstance(index, int) else -1


def _link_shapes(page, expected_side=None):
    """Compare hit areas, URI actions, and the language of internal targets."""
    links = Counter()
    named = None
    for link in page.get_links():
        index = _link_index(link)
        name = link.get("nameddest")
        if index < 0 and name and link.get("kind") == pymupdf.LINK_NAMED:
            if named is None:
                named = page.parent.resolve_names()
            if name not in named:
                # MuPDF can expose the same UTF-8 name as Latin-1 in
                # get_links() and as Unicode in the document name tree.
                try:
                    decoded = name.encode("latin-1").decode("utf-8")
                except UnicodeError:
                    decoded = None
                if decoded in named:
                    name = decoded
            target = named.get(name, {}).get("page")
            if isinstance(target, int) and 0 <= target < len(page.parent):
                index = target
        if expected_side is not None and index >= 0:
            index = 2 * index + expected_side
        box = tuple(round(x, 2) for x in link["from"])
        action = link.get("uri")
        if action is None and link.get("file"):
            # Relative URI actions may be exposed as Launch by MuPDF.
            # Keep the actual destination in the check in either case.
            xref = link.get("xref")
            if xref and page.parent.xref_get_key(xref, "A/S") == ("name", "/URI"):
                action = page.parent.xref_get_key(xref, "A/URI")[1]
            else:
                action = ("file", link["file"])
        links[(action, index, box, name if index < 0 else None)] += 1
    return links


def _text_anchors(page, rule):
    """Chemical labels and page numbers must stay in their source cells."""
    region = pymupdf.Rect(rule["box"])
    pattern = re.compile(rule["pattern"])
    return [
        (word, x, y)
        for x, y, _, _, word, *_ in page.get_text("words")
        if (x, y) in region and pattern.fullmatch(word)
    ]


def _badge_glyphs(page, rects):
    """Sample the names on the same line as the original ORCID artwork."""
    result = []
    for block in page.get_text("rawdict", flags=0)["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                for char in span["chars"]:
                    text = char["c"]
                    x, y = char["origin"]
                    if text.isalpha() and any((x, y) in rect for rect in rects):
                        result.append((text, x, y))
    return result


def _unmatched(expected, actual, x_tolerance, y_tolerance):
    """Use each target glyph or word at most once."""
    other = list(actual)
    missing = 0
    for word, x, y in expected:
        for i, (text, u, v) in enumerate(other):
            if word == text and abs(x - u) <= x_tolerance and abs(y - v) <= y_tolerance:
                other.pop(i)
                break
        else:
            missing += 1
    return missing


def _check_positions(case, src, dst, detail, failed):
    number = detail["page"]
    for rule in case.get("anchors", ()):
        if rule["page"] != number:
            continue
        expected = _text_anchors(src, rule)
        missing = _unmatched(
            expected,
            _text_anchors(dst, rule),
            rule.get("x_tolerance", 1.5),
            rule.get("y_tolerance", 1.5),
        )
        detail.setdefault("anchors", {})[rule["name"]] = len(expected)
        if len(expected) < rule.get("minimum", 1) or missing:
            failed.append(
                [number, "misplaced text", rule["name"], len(expected), missing]
            )
    if number in case.get("badge_pages", ()):
        rects = [
            link["from"] + (-15, 0, 15, 2)
            for link in src.get_links()
            if re.match(r"https?://orcid\.org/\d", link.get("uri", ""), re.I)
            and link["from"].y1 < src.rect.height * 0.55
        ]
        expected = _badge_glyphs(src, rects)
        missing = _unmatched(expected, _badge_glyphs(dst, rects), 0.25, 0.25)
        detail["badge_glyphs"] = len(expected)
        if not expected or missing:
            failed.append([number, "shifted names near ORCID", len(expected), missing])


def _cff_ink_metrics(page, name, glyph_id):
    """Return outline bounds and advance in em units for an embedded CFF glyph.

    Some publishers encode a radical as a Latin letter and set its baseline
    above the radicand. A generic text box then extends into the previous
    line even though the actual outline sits almost entirely below the origin.
    """
    if glyph_id < 0 or not name:
        return None
    refs = {
        row[0]
        for row in page.get_fonts()
        if row[1] == "cff" and row[3].split("+")[-1] == name
    }
    if len(refs) != 1:
        return None
    try:
        from fontTools.cffLib import CFFFontSet
        from fontTools.pens.boundsPen import BoundsPen

        data = page.parent.extract_font(refs.pop())[3]
        cff = CFFFontSet()
        cff.decompile(BytesIO(data), None)
        font = cff[0]
        a, b, c, d, tx, ty = font.FontMatrix
        if b or c or tx or ty or a <= 0 or d <= 0 or hasattr(font, "ROS"):
            return None
        char = font.CharStrings[font.charset[glyph_id]]
        pen = BoundsPen(None)
        char.draw(pen)
        left, bottom, right, top = pen.bounds
        result = (left * a, -top * d, right * a, -bottom * d, char.width * a)
        if all(map(isfinite, result)) and left < right and bottom < top:
            return result
    except Exception:
        # Optional refinement only. Unreadable or unsupported fonts must
        # retain the original conservative collision test.
        return None
    return None


def _painted_box(box, glyph, metrics):
    if glyph is None:
        return box
    name, gid, size, (x, y) = glyph
    outline = metrics(name, gid)
    if outline is None:
        return box
    left, top, right, bottom, advance = outline
    if abs(advance * size - (box[2] - box[0])) > size * 0.04:
        return box
    return x + size * left, y + size * top, x + size * right, y + size * bottom


def _prose_collisions(page):
    """Check painted text, excluding ornament, math and bounding-box-only contacts."""

    @lru_cache(maxsize=256)
    def metrics(name, gid):
        return _cff_ink_metrics(page, name, gid)

    cells = defaultdict(list)
    count = 0
    for run in page.get_texttrace():
        if run["type"] not in {0, 1} or run["size"] < 4:
            continue
        horizontal = run["dir"] == (1, 0) and not run["wmode"] and run["type"] == 0
        for code, gid, origin, box in run["chars"]:
            cjk = 0x3400 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF
            if not (
                cjk
                or 0xFB00 <= code <= 0xFB06
                or (0 < code < 128 and chr(code).isalnum())
            ):
                continue
            x, top, right, bottom = box
            if x >= right or top >= bottom:
                continue
            glyph = (
                (run["font"], gid, run["size"], origin)
                if horizontal and not cjk
                else None
            )
            buckets = {
                (int(u // 10), int(v // 10)) for u in (x, right) for v in (top, bottom)
            }
            overlap = False
            for bucket in buckets:
                for asian, other_code, pt, other_box, other_glyph in cells[bucket]:
                    if not (asian or cjk) or (pt == origin and code == other_code):
                        continue
                    x1, y1, x2, y2 = other_box
                    if min(right, x2) - max(x, x1) > 0.46 * min(
                        right - x, x2 - x1
                    ) and min(bottom, y2) - max(top, y1) > 0.55 * min(
                        bottom - top, y2 - y1
                    ):
                        a = _painted_box(box, glyph, metrics)
                        b = _painted_box(other_box, other_glyph, metrics)
                        if min(a[2], b[2]) <= max(a[0], b[0]) or min(a[3], b[3]) <= max(
                            a[1], b[1]
                        ):
                            continue
                        overlap = True
                        break
                cells[bucket].append((cjk, code, origin, box, glyph))
            count += int(overlap)
    return count


def _region_text(page, box):
    """Read by baseline rather than clipping away overhanging font ascenders."""
    rect = pymupdf.Rect(box)
    text, sizes = [], []
    for block in page.get_text("rawdict", flags=0)["blocks"]:
        for line in block.get("lines", ()):
            for span in line["spans"]:
                for char in span["chars"]:
                    if char["origin"] in rect:
                        text.append(char["c"])
                        if _CJK.search(char["c"]):
                            sizes.append(span["size"])
    return _compact("".join(text)), min(sizes, default=0)


def check_case(case, folder):
    paths = {key: folder / case[key] for key in ("source", "mono", "dual")}
    digests = {kind: _digest(path) for kind, path in paths.items()}
    if case.get("source_sha256", digests["source"]) != digests["source"]:
        raise ValueError("Source SHA-256 differs from the approved edition")
    failed, review = [], []
    result = {
        "id": case["id"],
        "sha256": digests,
        "preserved": case.get("preserved"),
        "failures": failed,
        "review": review,
        "pages": [],
    }
    if case.get("preserved"):
        pages = Counter(item[0] for item in case["preserved"])
        review.extend(
            [page, "original text preserved", total] for page, total in pages.items()
        )
    if case["mode"] not in ("fast", "precise"):
        raise ValueError("Unsupported engine")
    source_text, translated_text, target_lines = [], [], []
    with (
        pymupdf.open(paths["source"]) as original,
        pymupdf.open(paths["mono"]) as mono,
        pymupdf.open(paths["dual"]) as dual,
    ):
        count = len(original)
        side_by_side = case["mode"] == "precise"
        if (
            not count
            or len(mono) != count
            or len(dual) != count * (1 if side_by_side else 2)
        ):
            raise ValueError(f"Page counts {count}, {len(mono)}, {len(dual)}")
        for key in ("link_pages", "prose_pages", "verbatim_pages", "badge_pages"):
            if any(not 1 <= n <= count for n in case.get(key, ())):
                raise ValueError(f"Invalid {key} selection")
        for key in ("anchors", "tables"):
            for rule in case.get(key, ()):
                if not 1 <= rule["page"] <= count or pymupdf.Rect(rule["box"]).is_empty:
                    raise ValueError(f"Invalid {key} page or box")
        checked_matrices = set()
        for index in range(count):
            number = index + 1
            src, dst = original[index], mono[index]
            malformed = _malformed_transforms(dst, checked_matrices)
            if malformed:
                failed.append(
                    [number, "non-PDF exponent in transformation matrix", malformed]
                )
            a, b = _text(src), _text(dst)
            source_text.append(_compact(a))
            translated_text.append(_compact(b))
            target_lines.append(unicodedata.normalize("NFKC", b))
            if not dst.rect.is_valid or dst.rect.is_empty:
                failed.append([number, "invalid page box"])
            if (
                abs(src.rect.width - dst.rect.width) > 1
                or abs(src.rect.height - dst.rect.height) > 1
            ):
                failed.append([number, "page size changed"])
            if side_by_side:
                sheet = dual[index]
                split = src.rect.width
                if (
                    abs(sheet.rect.width - split - dst.rect.width) > 1
                    or abs(sheet.rect.height - max(src.rect.height, dst.rect.height))
                    > 1
                ):
                    failed.append([number, "incorrect side-by-side size"])
                left_clip = pymupdf.Rect(0, 0, split, sheet.rect.height)
                right_clip = pymupdf.Rect(split, 0, sheet.rect.width, sheet.rect.height)
                pair = ((sheet, left_clip), (sheet, right_clip))
            else:
                pair = ((dual[index * 2], None), (dual[index * 2 + 1], None))
            text_match, pixel_match = [], []
            verified_uncached = []
            for side, ((page, clip), single, text) in enumerate(
                zip(pair, (src, dst), (a, b))
            ):
                if not side_by_side and case.get("check_link_pairs"):
                    expected = _link_shapes(single, side)
                    actual = _link_shapes(page)
                    if expected != actual:
                        failed.append(
                            [number, "dual link positions or destinations differ", side]
                        )
                equivalent = _compact(_text(page, clip)) == _compact(text)
                text_match.append(equivalent)
                same_image = _page_image(page, clip=clip) == _page_image(single)
                if (
                    not same_image
                    and equivalent
                    and clip is None
                    and _identical_uncached_renders(page, single)
                ):
                    same_image = True
                    verified_uncached.append(side)
                pixel_match.append(same_image)
                if not equivalent:
                    # Some source PDFs have unreadable character maps. A
                    # perfect rendered match still proves the correct page.
                    (review if same_image else failed).append(
                        [number, "dual text differs", side]
                    )
                if not same_image:
                    (failed if case.get("strict_render") else review).append(
                        [number, "dual rendering differs", side]
                    )
            leaked = Counter(_INTERNAL.findall(b)) - Counter(_INTERNAL.findall(a))
            if leaked:
                failed.append([number, "exposed tokens", dict(leaked)])
            if len(a.strip()) >= 200 and len(b.strip()) < 20:
                failed.append([number, "missing text layer"])
            if b.count("\ufffd") + b.count("\0") > a.count("\ufffd") + a.count("\0"):
                review.append([number, "check replacement characters"])
            if _uri_count(src).keys() - _uri_count(dst).keys():
                review.append([number, "check external links"])
            chinese = len(_CJK.findall(unicodedata.normalize("NFKC", b)))
            missing_functions = _missing_math_functions(a, b)
            if missing_functions:
                review.append(
                    [number, "check missing math functions", missing_functions]
                )
            english_runs = len(_ENGLISH_RUN.findall(b))
            if str(case.get("target", "zh")).lower().startswith("zh"):
                interrupted = _interrupted_math(a, b)
                if interrupted:
                    review.append([number, "check prose inside math", interrupted])
                unexpected = _unexpected_prose_count(a, b)
                if unexpected >= 18:
                    failed.append(
                        [number, "unexpected language in Chinese output", unexpected]
                    )
                elif unexpected >= 6:
                    review.append(
                        [number, "check script of translated words", unexpected]
                    )
            if case.get("target", "zh") == "zh" and english_runs:
                review.append([number, "long English passages", english_runs])
            if (
                case.get("target", "zh") == "zh"
                and not chinese
                and _ENGLISH_RUN.search(a)
            ):
                review.append([number, "source prose but no CJK"])
            if number in case.get("prose_pages", ()) and chinese < 10:
                failed.append([number, "known Chinese body text missing"])
            if number in case.get("verbatim_pages", ()) and a != b:
                failed.append([number, "protected page text differs"])
            if number in case.get("link_pages", ()):
                if _uri_count(src).keys() - _uri_count(dst).keys():
                    failed.append([number, "missing external link destinations"])

                def local_links(page):
                    return Counter(
                        index
                        for l in page.get_links()
                        if l.get("kind") in (pymupdf.LINK_GOTO, pymupdf.LINK_NAMED)
                        and (index := _link_index(l)) >= 0
                    )

                if local_links(src) - local_links(dst):
                    failed.append([number, "missing internal destinations"])
            detail = {
                "page": number,
                "characters": [len(a), len(b)],
                "cjk": chinese,
                "text_match": text_match,
                "pixel_match": pixel_match,
            }
            if verified_uncached:
                detail["matched_without_cache_at_72_and_144_dpi"] = verified_uncached
            _check_positions(case, src, dst, detail, failed)
            if case.get("check_overlaps"):
                hits = _prose_collisions(dst)
                detail["overlap_count"] = hits
                if hits:
                    failed.append([number, "overlapping prose glyphs", hits])
                covered = _covered_graphics(src, dst)
                detail["covered_artwork_glyphs"] = covered
                if covered:
                    review.append([number, "check text across artwork", covered])
                slashes = _detached_slashes(src, dst)
                detail["detached_slashes"] = slashes
                if slashes:
                    review.append([number, "check stationary division marks", slashes])
                roots = _painted_radicands(src)
                if roots:
                    lost = roots - _painted_radicands(dst)
                    detail["painted_radicals"] = sum(roots.values())
                    if lost:
                        failed.append(
                            [number, "changed content under a radical", dict(lost)]
                        )
            for table in case.get("tables", []):
                if table["page"] != number:
                    continue
                values, lost, extra = _moved_decimals(
                    src, dst, table["box"], table.get("tolerance", 1.5)
                )
                detail["decimal_cells"] = values
                if not values or lost or extra:
                    failed.append(
                        [number, "table values or positions", values, lost, extra]
                    )
                if table.get("all_decimals"):

                    def decimals(page):
                        return Counter(
                            m[0]
                            for word in page.get_text("words")
                            for m in re.finditer(r"\d+\.\d+", word[4])
                        )

                    all_source = decimals(src)
                    if all_source != decimals(dst):
                        failed.append([number, "page decimal values differ"])
                    detail["page_decimals"] = sum(all_source.values())
            result["pages"].append(detail)
    for rule in case.get("checks", []):
        if not any(key in rule for key in ("require", "forbid", "reference_range")):
            raise ValueError("A check must assert a target property")
        numbers = rule.get("pages", list(range(1, count + 1)))
        if not numbers or any(not 1 <= i <= count for i in numbers):
            raise ValueError("Invalid page selection in check")
        target = "".join(translated_text[i - 1] for i in numbers)
        if "box" in rule:
            if len(numbers) != 1 or pymupdf.Rect(rule["box"]).is_empty:
                raise ValueError("A text box must refer to one valid page")
            with pymupdf.open(paths["mono"]) as doc:
                target, size = _region_text(doc[numbers[0] - 1], rule["box"])
            if size < rule.get("min_cjk_size", 0):
                failed.append(
                    [numbers, "undersized text", rule["name"], round(size, 2)]
                )
        source = "".join(source_text[i - 1] for i in numbers)
        if rule.get("source") and not re.search(rule["source"], source):
            failed.append([numbers, "source anchor missing", rule["name"]])
        if rule.get("require") and not re.search(rule["require"], target):
            failed.append([numbers, "required text missing", rule["name"]])
        if rule.get("forbid") and re.search(rule["forbid"], target):
            failed.append([numbers, "unwanted text", rule["name"]])
        if "reference_range" in rule:
            first, last = rule["reference_range"]
            if not 1 <= first <= last <= 9999:
                raise ValueError("Invalid reference range")
            if rule.get("numbering") == "dotted":
                text = "\n".join(target_lines[i - 1] for i in numbers)
                labels = list(_dotted_reference_numbers(text))
                sequence = [int(n) for n in labels if first <= int(n) <= last]
                if sequence != list(range(first, last + 1)):
                    failed.append(
                        [numbers, "dotted references out of sequence", sequence]
                    )
            elif rule.get("numbering") == "leading":
                # Some publishers raise the unbracketed number before the
                # first author's name. A TeX accent may be unmapped.
                text = "\n".join(target_lines[i - 1] for i in numbers)
                labels = re.findall(
                    r"(?m)^[ \t]*(\d{1,4})(?=[ \t]*[A-ZÀ-ÞŁ\ufffd\u3400-\u9fff])", text
                )
            else:
                labels = re.findall(r"\[(\d{1,4})\]", target)
            missing = set(range(first, last + 1)) - {int(s) for s in labels}
            if missing:
                failed.append([numbers, "missing reference numbers", sorted(missing)])
    result["checks"] = len(case.get("checks", []))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    results = []
    if not manifest or len({row["id"] for row in manifest}) != len(manifest):
        parser.error("Expected a non-empty manifest with unique IDs")
    for case in manifest:
        try:
            result = check_case(case, args.manifest.parent)
        except (
            RuntimeError,
            ValueError,
            OSError,
            IndexError,
            KeyError,
            re.error,
        ) as exc:
            result = {
                "id": case["id"],
                "failures": [str(exc)],
                "review": [],
                "pages": [],
            }
        results.append(result)
        print(
            case["id"],
            len(result["pages"]),
            "pages,",
            len(result["failures"]),
            "failed,",
            len(result["review"]),
            "review",
            flush=True,
        )
    args.report.write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf8"
    )
    return int(any(r["failures"] for r in results))


if __name__ == "__main__":
    sys.exit(main())
