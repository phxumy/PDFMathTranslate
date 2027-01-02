"""Recover fixed display fractions from source geometry, without layout inference.

Filled rules remain in the source graphics stream.  Their rectangles are only
evidence for recovering the surrounding glyphs; this module never redraws them.
Coordinates use pdfminer's page space (origin at the lower left).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class DisplayMathLayout:
    preserved_char_ids: set[int] = field(default_factory=set)
    annotation_groups: list[list] = field(default_factory=list)
    line_ids: set[int] = field(default_factory=set)
    regions: list[tuple[float, float, float, float]] = field(default_factory=list)


def inline_artwork_rows(blocks, page):
    """Split a line of running text around compact filled vector diagrams.

    Some mathematical notation consists entirely of outlines and has no
    Unicode characters or image box. Look for two real prose fragments
    separated by ink, not for a particular symbol or publisher. Neither
    the paths nor their source coordinates are changed here.
    """
    if not callable(getattr(page, "get_cdrawings", None)):
        return
    pairs = []
    for block in blocks:
        lines = block.get("lines", ())
        for left, right in zip(lines, lines[1:]):
            if (
                not left.get("bbox")
                or not right.get("bbox")
                or any(tuple(x.get("dir", (1, 0))) != (1, 0) for x in (left, right))
            ):
                continue
            x, t, r, b = left["bbox"]
            u, top, v, bottom = right["bbox"]
            em = min(b - t, bottom - top)
            if (
                not 4 < em < 24
                or abs((top + bottom) - (t + b)) > 0.55 * em
                or not 0.78 * em < u - r < 11 * em
                or r - x < 1.2 * em
                or v - u < 1.2 * em
            ):
                continue
            fragments = [
                "".join(s.get("text", "") for s in m.get("spans", ()))
                for m in (left, right)
            ]
            if all(re.search(r"[a-zA-Z]{3,}", text) for text in fragments):
                pairs.append((r, u, (top + bottom + t + b) / 4, em, lines))
    if not pairs:
        return
    drawings = page.get_cdrawings()
    if not 2 <= len(drawings) <= 18000:
        return
    for left, right, center, em, lines in pairs:
        paths = [
            d
            for d in drawings
            if d.get("type") in {"f", "fs"}
            and "rect" in d
            and left - 0.19 * em <= d["rect"][0] < d["rect"][2] <= right + 0.19 * em
            and center - 1.17 * em < d["rect"][1] < d["rect"][3] < center + 1.17 * em
        ]
        if (
            len(paths) < 2
            or min(d["rect"][0] for d in paths) > left + 0.38 * em
            or max(d["rect"][2] for d in paths) < right - 0.38 * em
            or max(d["rect"][3] - d["rect"][1] for d in paths) < 0.5 * em
            or (
                len(paths) < 5
                and not any(
                    d.get("fill") and max(d["fill"]) - min(d["fill"]) > 0.22
                    for d in paths
                )
            )
        ):
            continue
        row = [
            line["bbox"]
            for line in lines
            if "bbox" in line
            and abs((line["bbox"][1] + line["bbox"][3]) / 2 - center) < 0.36 * em
        ]
        for side in (
            [box for box in row if box[2] <= left + 0.1 * em],
            [box for box in row if box[0] >= right - 0.1 * em],
        ):
            if not side:
                continue
            a, t, r, b = map(list, zip(*side))
            if max(r) - min(a) <= 34 * em:
                yield "publisher_text", (min(a), min(t), max(r), max(b))


def outlined_equation_rows(blocks, page):
    """Reserve prose on either side of formulas painted entirely as paths.

    A line of paths can appear to the text extractor as just a comma, a
    sentence stop, or a conjunction. Use the ink to validate the gap, then
    keep the neighboring text blocks out of the line of artwork.
    """

    def content(line):
        return "".join(s.get("text", "") for s in line.get("spans", ())).strip()

    rows = [
        line
        for b in blocks
        for line in b.get("lines", ())
        if line.get("bbox")
        and tuple(line.get("dir", (1, 0))) == (1, 0)
        and line.get("spans")
    ]
    fragments = [
        line
        for line in rows
        if re.fullmatch(r"[.,;:]|[,;]\s+[a-z]{2,6}\s+[a-z]{3,16}", content(line))
    ]
    if not fragments or not callable(getattr(page, "get_cdrawings", None)):
        return
    paths = [
        (x, y, r, b)
        for path in page.get_cdrawings()
        if path.get("type") in {"f", "fs"} and "rect" in path
        for x, y, r, b in [path["rect"]]
        if 0.1 < r - x < 25 and 0.1 < b - y < 25
    ]
    if not 6 <= len(paths) <= 12000:
        return
    hits = []
    for line in fragments:
        x, y, r, b = line["bbox"]
        em = b - y
        if not 4 <= em <= 19:
            continue
        group = [
            (l, t, u, d)
            for l, t, u, d in paths
            if x - 25 * em < l < u <= x + 0.18 * em
            and y - 0.14 * em < (t + d) / 2 < b + 0.32 * em
        ]
        if len(group) < 6 or x - max(u for l, t, u, d in group) > 0.5 * em:
            continue
        # Trace the connected band from the end of the equation. A
        # remote figure on the same baseline is not part of this island.
        left = x
        count = 0
        for l, t, u, d in sorted(group, reverse=True):
            if u < left - 0.87 * em:
                break
            left = min(l, left)
            count += 1
        if count < 6 or x - left < 3 * em:
            continue
        if any(
            abs(other["bbox"][1] - y) < 0.32 * em
            and other["bbox"][0] < x - 0.5 * em
            and other["bbox"][2] > left + 0.5 * em
            and re.search("[A-Za-z]{3}", content(other))
            for other in rows
        ):
            continue
        hits.append((line, left, em))
    emitted = set()
    for line, left, em in hits:
        x, y, r, b = line["bbox"]
        for part in rows:
            a, t, u, d = part["bbox"]
            if (
                id(part) in emitted
                or abs(t - y) > 0.32 * em
                or u < left - 27 * em
                or a > r + 19 * em
            ):
                continue
            label = content(part)
            if part is line and len(label) > 2:
                yield "publisher_text", part["bbox"]
            elif re.fullmatch(r"[.,;:]|and|or", label) and (
                part is line
                or any(
                    abs(y - other["bbox"][1]) < 0.32 * em
                    and a > other["bbox"][2]
                    and a - other["bbox"][2] < 10 * em
                    for other, _, _ in hits
                )
            ):
                yield "source_matrix", part["bbox"]
            elif (
                0 < left - u + 0.13 * em < 1.4 * em
                and re.search(r"[a-zA-Z]{4}", label)
                and any(c in label for c in "⟩〉=∈")
            ):
                yield "publisher_text", part["bbox"]
            else:
                continue
            emitted.add(id(part))
        for block in blocks:
            if not block.get("bbox") or id(block) in emitted:
                continue
            a, t, u, d = block["bbox"]
            members = block.get("lines", ())
            if (
                not (0.05 * em < y - d < 1.45 * em or 0.05 * em < t - b < 1.55 * em)
                or u - a < 10 * em
                or left < a - em
                or left > u + em
                or not 1 <= len(members) <= 12
                or any(tuple(m.get("dir", (1, 0))) != (1, 0) for m in members)
                or any(
                    id(m) in emitted or any(m is hit for hit, _, _ in hits)
                    for m in members
                )
                or len(re.findall(r"[a-z]{3,}", " ".join(map(content, members)))) < 6
            ):
                continue
            yield "publisher_text", block["bbox"]
            emitted.add(id(block))


def dense_series_rows(blocks, width, height):
    """Protect aligned long coefficient expansions on either side of a gutter.

    A two-column page can contain dozens of fractions with 20-digit
    numerators. Do not reflow those as prose or as a table. Retain whole
    source bands between the independently anchored explanatory lines.
    """
    if width <= 0 or height <= 0:
        return
    for left, right in ((0, width / 2), (width / 2, width)):
        rows = []
        for block in blocks:
            for line in block.get("lines", ()):
                if "bbox" not in line or tuple(line.get("dir", (1, 0))) != (1, 0):
                    continue
                x, y, r, b = line["bbox"]
                if (
                    left <= x < r <= right
                    and y >= 0.075 * height
                    and b < 0.945 * height
                ):
                    text = "".join(
                        s.get("text", "") for s in line.get("spans", ())
                    ).strip()
                    if text:
                        rows.append((x, y, r, b, text))
        nums = [v for v in rows if re.search(r"\+\s*\d{8,}", v[-1])]
        if (
            len(nums) < 10
            or max(n[1] for n in nums) - min(n[1] for n in nums) < 0.38 * height
        ):
            continue
        repeated = max(sum(abs(u[0] - v[0]) < 2 for u in nums) for v in nums[:12])
        if repeated < 8:
            continue
        labels = [v for v in rows if re.search(r"[A-Za-z]{3}", v[-1])]
        notes = [v for v in labels if v[-1].endswith(":") and len(v[-1].split()) >= 2]
        if not notes or any(
            l not in notes and l[1] < max(r[3] for r in nums) for l in labels
        ):
            continue
        start = 0.075 * height
        for x, y, r, b, text in sorted(labels, key=lambda row: row[1]):
            if y > start + 5 and any(start <= row[1] < y for row in rows):
                yield "source_matrix", (left, start, right, y - 1.5)
            if not text.endswith(":"):
                break
            yield "publisher_text", (x, y, r, b)
            start = b + 1.5
        else:
            if start < 0.945 * height - 5:
                yield "source_matrix", (left, start, right, 0.945 * height)


def _assembled_matrix_regions(rows, blocks):
    """Recognize columns of repeated delimiter parts within a single span.

    A tall parenthesis can be split into several text calls, potentially
    differently on each side. Match complete columns by their physical
    extents and their counts of repeaters, then check the enclosed entries.
    """
    columns = {}
    for line in rows:
        for span in line["spans"]:
            s = span.get("text", "").strip()
            if not (
                re.fullmatch(r"[⎛⎜⎝⎞⎟⎠]+", s)
                and "bbox" in span
                and span.get("size", 0) > 0
            ):
                continue
            x, y, right, base = span["bbox"]
            if 0 < right - x <= 1.4 * span["size"] and y < base:
                columns.setdefault(round(x, 1), []).append((y, base, s, span["size"]))
    if len(columns) < 2:
        return
    sides = []
    for x, parts in columns.items():
        current = []
        for top, bottom, s, size in sorted(parts):
            if s[0] in "⎛⎞":
                current = []
                start, em = top, size
            elif (
                not current
                or abs(size - em) > 0.1 * em
                or top > current[-1][0] + 0.5 * em
            ):
                current = []
                continue
            current.append((bottom, s))
            if s[-1] not in "⎝⎠":
                continue
            sequence = "".join(piece for _, piece in current)
            if (
                re.fullmatch(r"⎛⎜{6,}⎝|⎞⎟{6,}⎠", sequence)
                and any(len(piece) > 1 for _, piece in current)
                and bottom - start > 7 * em
            ):
                sides.append((x, start, bottom, sequence, em))
            current = []
    for x, top, bottom, seq, em in sides:
        if seq[0] != "⎛":
            continue
        pairs = [
            r
            for r, y0, y1, closing, h in sides
            if closing[0] == "⎞"
            and len(closing) == len(seq)
            and r - x > 5 * em
            and abs(h - em) < 0.1 * em
            and max(abs(top - y0), abs(bottom - y1)) < 0.22 * em
        ]
        if len(pairs) != 1:
            continue
        right = pairs[0]
        entries = [
            line
            for line in rows
            if x < line["bbox"][0] < right and top <= line["bbox"][1] <= bottom
        ]
        zeros = [
            line["bbox"]
            for line in entries
            if "".join(s.get("text", "") for s in line["spans"]).strip() == "0"
        ]
        if (
            len(zeros) < 6
            or len({round(box[1] / em) for box in zeros}) < 3
            or len({round(box[0] / em) for box in zeros}) < 2
            or any(
                re.search("[A-Za-z]{4,}", span.get("text", ""))
                and span.get("size", em) >= 0.85 * em
                for line in entries
                for span in line["spans"]
            )
        ):
            continue
        # The tall delimiter's font box can overlap the preceding row.
        # The first piece is painted at its origin, below the box top.
        # Clip the protection to leave a complete prose baseline free.
        preceding = [
            line["bbox"][3]
            for line in rows
            if line["bbox"][0] < right
            and line["bbox"][2] > x
            and line["bbox"][1] < top
            and top - 0.1 * em <= line["bbox"][3] < top + 0.45 * em
            and len(
                re.findall(
                    r"[a-zA-Z]{3,}", "".join(s.get("text", "") for s in line["spans"])
                )
            )
            >= 3
        ]
        body_top = max(preceding) + 0.26 * em if preceding else top
        yield "source_matrix", (x - 0.2 * em, body_top, right + em, bottom)
        # A nearby symbol with a reduced subscript can otherwise be sent
        # for translation as an independent table heading. Constrain this
        # second box to the operator rather than the whole column.
        for block in blocks:
            if "bbox" not in block:
                continue
            left, y0, r, y1 = block["bbox"]
            if not (
                x - 11 * em < left < r <= x + 0.15 * em
                and x - r < 2.3 * em
                and y1 - y0 < 4 * em
                and abs((y1 + y0 - top - bottom) / 2) < 1.4 * em
            ):
                continue
            spans = [
                s for line in block.get("lines", ()) for s in line.get("spans", ())
            ]
            if not any(s.get("text", "").strip() == "=" for s in spans):
                continue
            if any(
                s.get("size", em) >= 0.85 * em
                and re.search("[A-Za-z]{2,}", s.get("text", ""))
                for s in spans
            ):
                continue
            yield "source_matrix", (left - 0.2 * em, y0, x, y1)


def matrix_display_rows(blocks):
    """Separate a large TeX matrix and its explanatory lines in page space.

    The source dictionary uses top-left coordinates. A table detector can
    mistake aligned zeros and exponent subscripts for ordinary table cells.
    Require paired, assembled delimiters and three rows of numeric entries.
    """
    rows = [
        line
        for block in blocks
        for line in block.get("lines", ())
        if line.get("dir", (1, 0)) == (1, 0) and line.get("spans") and "bbox" in line
    ]
    yield from _assembled_matrix_regions(rows, blocks)
    delimiters = {"\uf8eb\uf8ec\uf8ed": "\uf8f6\uf8f7\uf8f8", "⎛⎜⎝": "⎞⎟⎠"}
    pieces = "".join(delimiters) + "".join(delimiters.values())
    columns = {}
    for line in rows:
        for span in line["spans"]:
            glyph = span.get("text", "").strip()
            if len(glyph) != 1 or glyph not in pieces or not span.get("size"):
                continue
            if ord(glyph) >= 0xF800 and "CMEX" not in span.get("font", "").upper():
                continue
            x, y = span.get("origin", line["bbox"][:2])
            columns.setdefault(round(x, 1), []).append((y, glyph, span))
    if len(columns) < 2:
        return

    def text(line):
        return "".join(s.get("text", "") for s in line["spans"]).strip()

    sides = {}
    for x, column in columns.items():
        column.sort(key=lambda part: part[0])
        sequence = "".join(part[1] for part in column)
        for key in (*delimiters, *delimiters.values()):
            for match in re.finditer(key[0] + key[1] + "{3,}" + key[2], sequence):
                sides.setdefault(key, []).append(
                    (x, column[match.start() : match.end()])
                )
    for left_key, right_key in delimiters.items():
        for x, left in sides.get(left_key, ()):
            em = left[0][2]["size"]
            ys = [row[0] for row in left]
            if not 3 * em <= ys[-1] - ys[0] <= 40 * em:
                continue
            if any(not 0.25 * em <= b - a <= 2 * em for a, b in zip(ys, ys[1:])):
                continue
            pairs = [
                (r, right)
                for r, right in sides.get(right_key, ())
                if r - x >= 5 * em
                and len(right) == len(left)
                and all(
                    abs(y - row[0]) < 0.2 * em and abs(em - row[2]["size"]) < 0.1 * em
                    for y, row in zip(ys, right)
                )
            ]
            if len(pairs) != 1:
                continue
            r, right = pairs[0]
            top, bottom = ys[0] - 0.5 * em, ys[-1] + 1.8 * em
            zeros = [
                line["bbox"]
                for line in rows
                if x < line["bbox"][0] < r
                and top <= line["bbox"][1] < bottom
                and text(line) == "0"
            ]
            if len(zeros) < 6 or len({round(box[1] / em) for box in zeros}) < 3:
                continue
            yield "source_matrix", (x, top, r + em, bottom)
            for line in rows:
                _, y0, _, y1 = line["bbox"]
                label = text(line)
                if len(re.findall(r"\b[a-z]{3,}\b", label)) < 4:
                    continue
                if (
                    0 < top - y1 < 3.5 * em
                    and re.search(r"\b(?:is|are|by|as|gives?)\s*:?$", label)
                ) or (
                    -0.4 * em <= y0 - bottom <= 2 * em
                    and re.match(r"(?:[Ww]here|[Hh]ere)\s", label)
                ):
                    yield "publisher_text", line["bbox"]
            # A one-word lead-in can precede a stack of definitions. Keep
            # the right-hand sides in place, including long numeric indices.
            for block in blocks:
                lines = block.get("lines", ())
                if not lines or "bbox" not in block or "bbox" not in lines[0]:
                    continue
                if not (
                    -0.3 * em <= block["bbox"][1] - bottom <= 2 * em
                    and text(lines[0]).lower() == "where"
                    and all(row.get("dir", (1, 0)) == (1, 0) for row in lines)
                ):
                    continue
                definitions = " ".join(
                    span.get("text", "")
                    for line in lines[1:]
                    for span in line["spans"]
                    if span.get("size", em) >= 0.85 * em
                )
                if (
                    definitions.count("=") >= 3
                    and re.search(r"[α-ωΑ-Ω]", definitions)
                    and not re.search(r"\b[a-zA-Z]{4,}\b", definitions)
                ):
                    yield "source_matrix", block["bbox"]
                    yield "publisher_text", lines[0]["bbox"]


def _text(char):
    return char.get_text().strip()


def _rows(chars):
    rows = []
    for char in sorted(chars, key=lambda c: (-c.y0, c.x0)):
        row = next(
            (
                r
                for r in reversed(rows[-3:])
                if abs(r[0].y0 - char.y0) <= 0.19 * min(r[0].size, char.size)
            ),
            None,
        )
        if row is None:
            rows.append([char])
        else:
            row.append(char)
    return [sorted(row, key=lambda c: c.x0) for row in rows]


def _words(chars):
    """Tokenize physical rows, respecting PDF word gaps and font size changes."""
    words = []
    for row in _rows(chars):
        word = []
        for char in row:
            if not _text(char).isalpha():
                if word:
                    words.append(word)
                    word = []
                continue
            if word and (
                char.x0 - word[-1].x1 > 0.2 * min(char.size, word[-1].size)
                or min(char.size, word[-1].size) < 0.85 * max(char.size, word[-1].size)
            ):
                words.append(word)
                word = []
            word.append(char)
        if word:
            words.append(word)
    return words


def _word_text(word):
    return "".join(_text(c) for c in word)


def _is_label(word):
    text = _word_text(word)
    return (
        len(text) >= 4
        and text.isascii()
        and not text.isupper()
        and not re.fullmatch(r"(?:arcsin|arccos|arctan|sinh|cosh|tanh|sqrt)", text)
        and not any(
            re.search(r"(?:CMMI|CMSY|CMEX|Math|Symbol)", str(c.fontname)) for c in word
        )
    )


def _is_script_word(word, words, chars=()):
    """A reduced subscript or superscript beside a variable labels that variable."""
    first = word[0]
    # A comma-separated subscript such as C_(n,high) is one mathematical
    # identifier. The final word does not touch the main variable directly.
    # Check the intervening subscript and punctuation on the same baseline.
    prefixes = [
        ch
        for ch in chars
        if _text(ch) == ","
        and abs(ch.x1 - first.x0) < 0.12 * first.size
        and abs(ch.matrix[5] - first.matrix[5]) < 0.08 * first.size
        and abs(ch.size - first.size) < 0.1 * first.size
    ]
    if len(prefixes) == 1:
        stems = [
            part
            for part in words
            if len(part) <= 3
            and abs(part[-1].x1 - prefixes[0].x0) < 0.12 * first.size
            and all(
                abs(c.size - first.size) < 0.1 * first.size
                and abs(c.matrix[5] - first.matrix[5]) < 0.08 * first.size
                for c in part
            )
        ]
        if len(stems) == 1 and _is_script_word(stems[0], words):
            return True
    for base in words:
        if len(base) != 1 or not _text(base[0]).isalpha():
            continue
        atom = base[0]
        em = float(atom.size)
        if (
            0 < first.size <= 0.82 * em
            and -0.1 * em <= first.x0 - atom.x1 <= 0.25 * em
            and 0.12 * em <= abs(atom.matrix[5] - first.matrix[5]) <= 0.65 * em
        ):
            return True
    return False


def _fraction_side(chars):
    if any(re.search(r"[0-9%α-ωΑ-Ω∑∏√]", _text(c)) for c in chars):
        return True
    words = _words(chars)
    return bool(words) and all(len(_word_text(word)) <= 3 for word in words)


def _on_fraction_row(word, fraction_rules):
    em = float(word[0].size)
    return any(
        x0 - 0.1 * em <= word[0].x0 <= word[-1].x1 <= x1 + 0.1 * em
        and (
            y + 0.1 <= word[0].y0 <= y + 1.6 * em
            or y - 1.6 * em <= word[0].y1 <= y - 0.1
        )
        for x0, y, x1, _, _ in fraction_rules
    )


def _annotation_groups(chars, fraction_rules):
    words = _words(chars)
    labels = [
        word
        for word in words
        if _is_label(word) and not _is_script_word(word, words, chars)
    ]
    # A long word inside a fraction can be one mathematical identifier
    # ("proteinconc"), even when drawn in an ordinary italic text font. Release
    # only multiword explanatory phrases there; a standalone relation label
    # such as "Inhibition" remains eligible outside the fraction rows.
    labels = [
        word
        for word in labels
        if not _on_fraction_row(word, fraction_rules)
        or any(
            other is not word
            and _on_fraction_row(other, fraction_rules)
            and abs(other[0].y0 - word[0].y0) <= 0.2 * min(other[0].size, word[0].size)
            and -0.1
            <= max(word[0].x0 - other[-1].x1, other[0].x0 - word[-1].x1)
            <= min(other[0].size, word[0].size)
            for other in labels
        )
    ]
    # The leading sentence can share a detection with a display. Retain
    # short function words between two labels, or before the first one,
    # without releasing variables or crossing a relation or a script.
    label_ids = {id(w) for w in labels}

    def adjacent(left, right):
        a, b = left[-1], right[0]
        em = min(a.size, b.size)
        return (
            a.fontname == b.fontname
            and abs(a.size - b.size) < 0.08 * em
            and abs(a.matrix[5] - b.matrix[5]) < 0.12 * em
            and 0.10 * em <= b.x0 - a.x1 <= 0.86 * em
            and not any(
                _text(c)
                and a.x1 < (c.x0 + c.x1) / 2 < b.x0
                and abs(c.matrix[5] - a.matrix[5]) < 0.6 * em
                for c in chars
            )
        )

    for i, word in enumerate(words[:-1]):
        token = _word_text(word)
        if (
            token not in {"To", "We", "The", "the", "we", "an", "is"}
            or id(words[i + 1]) not in label_ids
            or not adjacent(word, words[i + 1])
            or _on_fraction_row(word, fraction_rules)
            or _is_script_word(word, words, chars)
        ):
            continue
        if token[0].isupper() or (
            i and id(words[i - 1]) in label_ids and adjacent(words[i - 1], word)
        ):
            labels.append(word)

    # Keep short connecting prose ("No", "of", "in") with an adjacent label.
    for word in words:
        text = _word_text(word)
        if text not in {"No", "no", "of", "in", "on", "to", "and", "or"}:
            continue
        if any(
            abs(word[0].y0 - label[0].y0) <= 0.2 * word[0].size
            and -0.1 <= word[0].x0 - label[-1].x1 <= word[0].size
            for label in labels
        ):
            labels.append(word)
    # A fraction condition such as "control activity No NADPH" must reach the
    # translator as one phrase: separating "No" from its abbreviation loses
    # what is absent. Require a long, same-font abbreviation on a fraction row;
    # one-letter mathematical variables and intervening operators stay fixed.
    for word in words:
        if re.fullmatch(r"[A-Z]{4,}", _word_text(word)) is None:
            continue
        em = float(word[0].size)
        if not _on_fraction_row(word, fraction_rules):
            continue
        for label in labels:
            previous = label[-1]
            if not (
                abs(word[0].y0 - previous.y0) <= 0.1 * em
                and -0.1 <= word[0].x0 - previous.x1 <= 0.8 * em
                and all(
                    abs(c.size - previous.size) <= 0.05 * em
                    and c.fontname == previous.fontname
                    for c in word
                )
            ):
                continue
            if any(
                _text(c)
                and previous.x1 < (c.x0 + c.x1) / 2 < word[0].x0
                and abs(c.y0 - previous.y0) <= 0.2 * em
                for c in chars
            ):
                continue
            labels.append(word)
            break
    groups = []
    label_ids = {id(w) for w in labels}
    for word in words:
        if id(word) not in label_ids:
            continue
        if groups and (
            abs(word[0].y0 - groups[-1][0].y0) <= 0.2 * word[0].size
            and -0.1 <= word[0].x0 - groups[-1][-1].x1 <= word[0].size
            and not any(
                _text(c)
                and groups[-1][-1].x1 < (c.x0 + c.x1) / 2 < word[0].x0
                and abs(c.y0 - word[0].y0) <= 0.2 * word[0].size
                for c in chars
            )
        ):
            groups[-1].extend(word)
        else:
            groups.append(list(word))
    # Add actual source spaces in a label, where present, rather than making
    # the converter join adjacent words without their physical gap.
    for group in groups:
        left, right, baseline = group[0].x0, group[-1].x1, group[0].y0
        group.extend(
            c
            for c in chars
            if not _text(c)
            and left < (c.x0 + c.x1) / 2 < right
            and abs(c.y0 - baseline) <= 0.2 * c.size
        )
        group.sort(key=lambda c: c.x0)
    return groups


def detect_display_math(chars, lines=(), filled_rules=(), *, detections=()):
    """Return class overrides for isolated fractions with a relation baseline.

    ``filled_rules`` contains page-space ``(x0, y0, x1, y1)`` rectangles recorded
    by the interpreter.  ``line_ids`` identifies extracted LTLines that must
    remain at source coordinates instead of joining a movable formula run.
    Annotation groups should receive separate ``formula_annotation`` classes;
    all ``preserved_char_ids`` should receive class zero after other overrides.
    """
    chars = list(chars)
    visible = [c for c in chars if _text(c) and abs(c.matrix[1]) <= 1e-6]
    rules = []
    for line in lines:
        if len(line.pts) != 2 or abs(line.pts[0][1] - line.pts[1][1]) > 0.02:
            continue
        x0, x1 = sorted((line.pts[0][0], line.pts[1][0]))
        rules.append((x0, line.pts[0][1], x1, float(line.linewidth), id(line)))
    for x0, y0, x1, y1 in filled_rules:
        rules.append((x0, (y0 + y1) / 2, x1, y1 - y0, None))
    found = []
    for x0, y, x1, width, line_id in rules:
        if not (0 <= width <= 2 and x1 - x0 >= max(4, 4 * width)):
            continue
        if any(
            d.class_name == "table"
            and d.bounds[0] <= x0 <= x1 <= d.bounds[2]
            and d.bounds[1] <= y <= d.bounds[3]
            for d in detections
        ):
            continue
        near = [c for c in visible if c.x1 > x0 and c.x0 < x1 and abs(c.y0 - y) <= 24]
        if not near:
            continue
        em = max(c.size for c in near)
        above = [c for c in near if y + 0.1 <= c.y0 <= y + 1.6 * em]
        below = [c for c in near if y - 1.6 * em <= c.y1 <= y - 0.1]
        if not (above and below and _fraction_side(above) and _fraction_side(below)):
            continue
        bottom, top = min(c.y0 for c in below), max(c.y1 for c in above)
        band = [
            c for c in visible if c.y1 > bottom - 0.15 * em and c.y0 < top + 0.15 * em
        ]
        left, right = x0, x1
        group = []
        while True:
            expanded = [
                c for c in band if c.x1 >= left - 2 * em and c.x0 <= right + 2 * em
            ]
            if len(expanded) == len(group):
                break
            group = expanded
            left = min(x0, *(c.x0 for c in group))
            right = max(x1, *(c.x1 for c in group))
        relations = [
            c
            for c in group
            if _text(c) in {"=", "≈", "≃", "≤", "≥", "<", ">", ":="}
            and abs((c.y0 + c.y1) / 2 - y) < 0.8 * em
        ]
        if not relations:
            continue
        first_relation = min(c.x0 for c in relations)
        words = _words(group)
        labels = [
            word
            for word in words
            if _is_label(word) and not _is_script_word(word, words, group)
        ]
        # Ordinary running text beside an inline fraction is not a display.
        # Explanatory labels may occupy either fraction row or the left side
        # of its relation, but never trail the mathematical right-hand side.
        if any(
            word[0].x0 > first_relation
            and not (
                word[0].x0 >= x0 - em
                and word[-1].x1 <= x1 + em
                and (word[0].y0 > y or word[0].y1 < y)
            )
            for word in labels
        ):
            continue
        lhs_words = [word for word in _words(group) if word[-1].x1 < first_relation]
        if (
            len([word for word in lhs_words if _is_label(word)]) > 4
            or lhs_words
            and _word_text(lhs_words[0]).casefold()
            in {"the", "this", "these", "we", "using"}
        ):
            continue
        bottom = min(c.y0 for c in group)
        top = max(c.y1 for c in group)
        group += [
            c
            for c in chars
            if not _text(c)
            and left - 0.2 * em <= c.x0 <= right + 0.2 * em
            and c.y1 > bottom
            and c.y0 < top
        ]
        ids = {id(c) for c in group}
        previous = next((item for item in found if item[0] & ids), None)
        if previous is not None:
            previous[0].update(ids)
            previous[1].update({line_id} if line_id is not None else set())
        else:
            found.append((ids, {line_id} if line_id is not None else set()))
    result = DisplayMathLayout()
    for ids, line_ids in found:
        group = [c for c in chars if id(c) in ids]
        annotations = _annotation_groups(group, rules)
        annotation_ids = {id(c) for annotation in annotations for c in annotation}
        result.preserved_char_ids.update(ids - annotation_ids)
        result.annotation_groups.extend(annotations)
        result.line_ids.update(line_ids)
        result.regions.append(
            (
                min(c.x0 for c in group),
                min(c.y0 for c in group),
                max(c.x1 for c in group),
                max(c.y1 for c in group),
            )
        )
    return result
