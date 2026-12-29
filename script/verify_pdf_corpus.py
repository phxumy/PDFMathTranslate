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


def _page_image(page, *, clip=None):
    # A right-hand page may start at a non-integral PDF coordinate. Render
    # both halves in their own coordinate system before comparing pixels.
    matrix = pymupdf.Matrix(1, 1)
    if clip is not None:
        matrix.pretranslate(-clip.x0, -clip.y0)
    pix = page.get_pixmap(matrix=matrix, clip=clip, alpha=False)
    return (pix.width, pix.height, hashlib.sha256(pix.samples_mv).hexdigest())


def _text(page, clip=None):
    return page.get_text("text", flags=pymupdf.TEXT_PRESERVE_WHITESPACE, clip=clip)


def _uri_count(page):
    return Counter(link["uri"] for link in page.get_links() if link.get("uri"))


def _link_shapes(page, expected_side=None):
    """Compare hit areas, URI actions, and the language of internal targets."""
    links = Counter()
    named = None
    for link in page.get_links():
        index = link.get("page", -1)
        # Explicit /FitR destinations may be reported as one-based strings.
        if isinstance(index, str):
            index = int(index) - 1 if index.isdecimal() else -1
        if not isinstance(index, int):
            index = -1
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
        links[(link.get("uri"), index, box, name if index < 0 else None)] += 1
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
        "failures": failed,
        "review": review,
        "pages": [],
    }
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
        for index in range(count):
            number = index + 1
            src, dst = original[index], mono[index]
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
                        l["page"]
                        for l in page.get_links()
                        if l.get("kind") in (pymupdf.LINK_GOTO, pymupdf.LINK_NAMED)
                        and l.get("page", -1) >= 0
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
            _check_positions(case, src, dst, detail, failed)
            if case.get("check_overlaps"):
                hits = _prose_collisions(dst)
                detail["overlap_count"] = hits
                if hits:
                    failed.append([number, "overlapping prose glyphs", hits])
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
