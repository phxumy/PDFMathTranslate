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
from pathlib import Path

import pymupdf

_INTERNAL = re.compile(
    r"\[\[PDF2ZH_|\{\{?\s*v\s*\d+\s*\}\}?|\(cid:\d+\)", re.IGNORECASE
)
_CJK = re.compile(r"[\u3400-\u9fff]")
_ENGLISH_RUN = re.compile(r"(?<![A-Za-z])(?:[a-z]{2,}[\s,;:.-]+){6,}[a-z]{2,}\b")


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for data in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(data)
    return digest.hexdigest()


def _compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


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


def _prose_collisions(page):
    """Check painted text, excluding ornament, math and bounding-box-only contacts."""
    cells = defaultdict(list)
    count = 0
    for run in page.get_texttrace():
        if run["type"] not in {0, 1} or run["size"] < 4:
            continue
        for code, _, origin, box in run["chars"]:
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
            buckets = {
                (int(u // 10), int(v // 10)) for u in (x, right) for v in (top, bottom)
            }
            overlap = False
            for bucket in buckets:
                for asian, other_code, pt, (x1, y1, x2, y2) in cells[bucket]:
                    if not (asian or cjk) or (pt == origin and code == other_code):
                        continue
                    if min(right, x2) - max(x, x1) > 0.46 * min(
                        right - x, x2 - x1
                    ) and min(bottom, y2) - max(top, y1) > 0.55 * min(
                        bottom - top, y2 - y1
                    ):
                        overlap = True
                        break
                cells[bucket].append((cjk, code, origin, box))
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
            english_runs = len(_ENGLISH_RUN.findall(b))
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
            if rule.get("numbering") == "leading":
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
