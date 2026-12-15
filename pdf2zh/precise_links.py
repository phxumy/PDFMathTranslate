"""Restore navigation lost when Next embeds both pages as PDF forms."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from urllib.parse import urlsplit

import pymupdf


def _characters(page):
    """Index visible glyphs in reading order, preserving row ownership."""
    letters, boxes, raised = [], [], set()
    lines = (
        line
        for block in page.get_text("rawdict", flags=0)["blocks"]
        for line in block["lines"]
    )
    for number, line in enumerate(lines):
        for span in line["spans"]:
            for glyph in span["chars"]:
                for char in unicodedata.normalize("NFKC", glyph["c"]).casefold():
                    if char.isspace():
                        continue
                    if span["flags"] & pymupdf.TEXT_FONT_SUPERSCRIPT:
                        raised.add(len(letters))
                    letters.append("-" if char in "−–—" else char)
                    boxes.append((number, pymupdf.Rect(glyph["bbox"])))
    return "".join(letters), boxes, raised


def _overlap_context(first, second):
    for i, (a, b) in enumerate(zip(first, second)):
        if a != b:
            return i
    return min(len(first), len(second))


def _matched_identifier(original, target, start, stop):
    """Use matching counts and order for repeated citations and equation labels."""
    literal = original[start:stop]
    if len(literal) > 8:
        return None
    token = re.escape(literal)
    patterns = []
    if re.fullmatch(r"[a-z]?\d+[a-z]?", literal):
        patterns.extend(
            [
                (rf"\(({token})\)", rf"\(({token})\)"),
                (rf"fig(?:ure)?\.?({token})(?!\d)", rf"图({token})(?!\d)"),
                (
                    rf"\[[\d,–-]*?(?<!\d)({token})(?!\d)[\d,–-]*\]",
                    rf"\[[\d,、–-]*?(?<!\d)({token})(?!\d)[\d,、–-]*\]",
                ),
            ]
        )
    if re.fullmatch(r"[ivx]+", literal):
        numerals = {"i": "一", "ii": "二", "iii": "三", "iv": "四", "v": "五"}
        localized = numerals.get(literal, literal)
        patterns.append(
            (
                rf"table({token})(?![ivx])",
                rf"表({token}|{localized})(?![ivx])",
            )
        )
        patterns.append(
            (
                rf"(?:secs?\.?|sections?|and)({token})(?![ivx])",
                rf"(?:第|和|及)({token}|{localized})(?=节|和|及)",
            )
        )
    if re.fullmatch(r"[a-z]", literal):
        patterns.append((rf"appendix({token})", rf"附录({token})"))
    for left, right in patterns:
        occurrences = list(re.finditer(left, original))
        idx = next(
            (i for i, m in enumerate(occurrences) if m.span(1) == (start, stop)), None
        )
        if idx is None:
            continue
        matches = list(re.finditer(right, target))
        if len(matches) == len(occurrences):
            return matches[idx].span(1)
    return None


def _anchor(source, translated, rect):
    original, boxes, source_raised = source
    target, positions, target_raised = translated
    hit = [
        i
        for i, (_, b) in enumerate(boxes)
        if rect.x0 <= (b.x0 + b.x1) / 2 <= rect.x1
        and rect.y0 <= (b.y0 + b.y1) / 2 <= rect.y1
    ]
    if not hit or hit[-1] - hit[0] + 1 != len(hit):
        return []
    start, stop = hit[0], hit[-1] + 1
    literal = original[start:stop]
    if not literal or len(literal) > 512:
        return []
    before, after = original[max(0, start - 22) : start], original[stop : stop + 22]
    candidates = []
    preferred = _matched_identifier(original, target, start, stop)
    if preferred:
        candidates.append((100, 0, *preferred))
    if literal == "viewpoint" and rect.y1 < 100 and target[:120].count("观点") == 1:
        pos = target.index("观点")
        candidates.append((100, 0, pos, pos + 2))
    for match in re.finditer(re.escape(literal), target):
        a, b = match.span()
        prior, following = target[max(0, a - 22) : a], target[b : b + 22]
        support = _overlap_context(before[::-1], prior[::-1]) + _overlap_context(
            after, following
        )
        if start in source_raised and len(literal) <= 2:
            if a not in target_raised:
                continue
            if abs(positions[a][1].y0 - rect.y0) < rect.height * 3:
                support += 8
        if support < 4 and (
            (literal[0].isdigit() and a and target[a - 1].isdigit())
            or (literal[-1].isdigit() and b < len(target) and target[b].isdigit())
        ):
            continue
        if re.search(r"(?:fig|figure)\.?$", before) and prior.endswith("图"):
            support += 4
        if re.search(r"(?:eq|equation)\.?\(?$", before) and re.search(r"式\(?$", prior):
            support += 4
        if re.search(r"(?:sec|section)\.?$", before) and following.startswith("节"):
            support += 4
        if before.endswith("appendix") and prior.endswith("附录"):
            support += 4
        box = positions[a][1]
        distance = abs(rect.y0 - box.y0) + 0.5 * abs(rect.x0 - box.x0)
        if support < 1 and len(literal) < 4 and distance > 15:
            continue
        candidates.append((support, -distance, a, b))
    if not candidates:
        return []
    candidates.sort(reverse=True)
    best = candidates[0]
    if (
        len(candidates) > 1
        and best[0] == candidates[1][0]
        and (best[1] < -72 or best[1] - candidates[1][1] < 4)
    ):
        return []
    rows = defaultdict(pymupdf.Rect)
    for line, box in positions[best[2] : best[3]]:
        rows[line] |= box
    return [r for r in rows.values() if not r.is_empty]


def _action(link, source, shift):
    """Rebuild only web/mail and resolved local page actions. Never run them."""
    kind = link.get("kind")
    if kind == pymupdf.LINK_URI:
        uri = link.get("uri", "")
        if not re.match(r"(?i)^(?:https?://|mailto:)", uri):
            return None
        try:
            parsed = urlsplit(uri)
        except ValueError:
            return None
        if parsed.netloc or (parsed.scheme == "mailto" and parsed.path):
            return {"kind": kind, "uri": uri}
    elif kind in (pymupdf.LINK_GOTO, pymupdf.LINK_NAMED):
        number = link.get("page", -1)
        if not isinstance(number, int) or not 0 <= number < len(source):
            return None
        page = source[number]
        pos = link.get("to")
        if not isinstance(pos, pymupdf.Point):
            pos = pymupdf.Point()
        elif kind == pymupdf.LINK_NAMED:
            pos = pos * page.transformation_matrix
        pos = pymupdf.Point(pos.x + (page.rect.width if shift else 0), pos.y)
        return {"kind": pymupdf.LINK_GOTO, "page": number, "to": pos}
    return None


def restore_precise_links(source, mono, dual):
    """Keep original-side rectangles, only use confirmed text on reflowed pages."""
    if len(source) != len(mono) or len(source) != len(dual):
        return
    for index, original in enumerate(source):
        links = original.get_links()
        if not links or original.rotation:
            continue
        single, sheet = mono[index], dual[index]
        width, height = original.rect.width, original.rect.height
        if (
            abs(single.rect.width - width) > 0.1
            or abs(single.rect.height - height) > 0.1
            or abs(sheet.rect.width - width * 2) > 0.1
            or abs(sheet.rect.height - height) > 0.1
        ):
            continue
        needs_mono = not single.get_links()
        needs_dual = not sheet.get_links()
        if not needs_mono and not needs_dual:
            continue
        text, translated = _characters(original), _characters(single)
        seen = set()
        for link in links:
            action = _action(link, source, False)
            rect = link["from"] & original.rect
            if not action or rect.is_empty:
                continue
            if needs_dual:
                sheet.insert_link({**action, "from": rect})
            for area in _anchor(text, translated, rect):
                area &= single.rect
                if area.is_empty or tuple(area) in seen:
                    continue
                seen.add(tuple(area))
                if needs_mono:
                    single.insert_link({**action, "from": area})
                if needs_dual:
                    right = pymupdf.Rect(area) + (width, 0, width, 0)
                    sheet.insert_link({**_action(link, source, True), "from": right})
