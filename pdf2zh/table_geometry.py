"""Recover independent cell positions from repeated physical table rules."""

from __future__ import annotations
from collections import defaultdict
from itertools import pairwise
import re
import unicodedata

from pdf2zh.page_plan import _char_baseline


def _indexed_cell_symbols(chars, classes, kinds, excluded):
    """Keep the original glyphs of a label such as a subscripted observable.

    The table's text extractor may expose a printed comma as a semicolon.
    Protect the whole lowered run, including punctuation, without mapping
    an ambiguous glyph to a replacement character.
    """
    for pos, base in enumerate(chars[:-1]):
        owner = classes.get(id(base))
        if (
            kinds.get(owner) != "table_cell"
            or id(base) in excluded
            or not re.fullmatch("[A-Za-zΑ-ω]", base.get_text())
            or not re.search(r"\.I$|Italic|CMMI|MTMI|Math", str(base.fontname), re.I)
            or base.size <= 0
            or abs(base.matrix[1]) + abs(base.matrix[2]) > 0.01
        ):
            continue
        em = base.size
        script = []
        for c in chars[pos + 1 : pos + 19]:
            prev = script[-1] if script else base
            if not (
                -0.11 * em < c.x0 - prev.x1 < 0.15 * em
                and 0.46 * em < c.size < 0.85 * em
                and 0.1 * em < _char_baseline(base) - _char_baseline(c) < 0.48 * em
                and re.fullmatch(r"[a-zA-Z0-9Α-ω,;]", c.get_text())
            ):
                break
            script.append(c)
        if not 1 <= len(script) <= 16 or any(
            id(c) in excluded
            or classes.get(id(c)) != owner
            or abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
            or abs(_char_baseline(c) - _char_baseline(script[0])) > 0.075 * em
            for c in script
        ):
            continue
        if not re.fullmatch(
            r"(?:[A-Za-zΑ-ω]|\d{1,5})(?:[,;](?:[A-Za-zΑ-ω]{1,10}|\d{1,5}))*",
            "".join(c.get_text() for c in script),
        ):
            continue
        yield id(base)
        yield from map(id, script)


def scientific_value_columns(chars, classes, kinds, excluded):
    """Find repeated power-of-ten values joined to the preceding label.

    Use lowered and raised geometry instead of a textual replacement.
    Standalone headings with an exponent keep their original class.
    """
    rows = defaultdict(list)
    for c in chars:
        owner = classes.get(id(c))
        if kinds.get(owner) == "table_cell" and id(c) not in excluded:
            rows[owner].append(c)
    candidates = []
    for row in rows.values():
        text = "".join(c.get_text() for c in row)
        m = re.search(r"(\d+(?:\.\d+)?)\s*×\s*10([−+-]?\d+)\s*$", text)
        if not m or not m.start() or len(text) != len(row):
            continue
        label = [c for c in row[: m.start()] if c.get_text().strip()]
        body = row[m.start() : m.start(2)]
        power = row[m.start(2) : m.end(2)]
        em = body[0].size
        y = _char_baseline(body[0])
        if (
            len(label) < 4
            or not label[-1].get_text().isalpha()
            or em <= 0
            or body[0].x0 - label[-1].x1 < 0.48 * em
            or abs(_char_baseline(label[-1]) - y) > 0.25 * em
            or not all(
                abs(c.size - em) < 0.09 * em and abs(y - _char_baseline(c)) < 0.08 * em
                for c in body
            )
            or not all(
                0.43 * em < c.size < 0.86 * em
                and 0.1 * em < _char_baseline(c) - y < 0.64 * em
                for c in power
            )
            or any(abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01 for c in row)
            or any(
                not -0.11 * em <= b.x0 - a.x1 <= 0.42 * em
                for a, b in pairwise(body + power)
            )
        ):
            continue
        candidates.append(
            (label[0].x0, (body[0].x0 + power[-1].x1) / 2, y, em, body + power)
        )
    return {
        id(c)
        for x, center, y, em, group in candidates
        if any(
            abs(x - l) < 0.4 * em
            and abs(center - mid) < 0.6 * em
            and abs(em - h) < 0.12 * em
            and 0.77 * em < abs(y - baseline) < 3 * em
            for l, mid, baseline, h, _ in candidates
        )
        for c in group
    }


def bind_table_subscripts(chars, classes, kinds, excluded):
    """Attach a parenthesized material formula to its translated label.

    A lowered numeral can fall outside a baseline-derived cell. Verify
    the full group through the closing parenthesis. Every numeric index
    must be a physical subscript. Never borrow a glyph from another cell.
    """
    selected = set(_indexed_cell_symbols(chars, classes, kinds, excluded))
    for i, opening in enumerate(chars):
        owner = classes.get(id(opening))
        if (
            kinds.get(owner) != "table_cell"
            or opening.get_text() != "("
            or opening.size <= 0
        ):
            continue
        em = opening.size
        y = _char_baseline(opening)
        row = [opening]
        for c in chars[i + 1 : i + 22]:
            if (
                not -0.13 * em <= c.x0 - row[-1].x1 <= 0.13 * em
                or classes.get(id(c), owner) != owner
                or id(c) in excluded
                or abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
            ):
                break
            if c.get_text().isdigit():
                if not (
                    0.47 * em <= c.size < 0.86 * em
                    and 0.1 * em < y - _char_baseline(c) < 0.5 * em
                ):
                    break
            elif abs(c.size - em) > 0.09 * em or abs(y - _char_baseline(c)) > 0.12 * em:
                break
            row.append(c)
            if c.get_text() == ")":
                body = "".join(a.get_text() for a in row[1:-1])
                if (
                    re.fullmatch(r"(?:[A-Z][a-z]?\d{0,2}){1,7}", body)
                    and re.search(r"\d", body)
                    and id(opening) not in excluded
                    and abs(opening.matrix[1]) + abs(opening.matrix[2]) <= 0.01
                ):
                    selected.update(map(id, row))
                    classes.update({id(a): owner for a in row})
                break
    return selected


def attach_table_indices(chars, classes, kinds, excluded):
    """A superscript and subscript can begin at the same horizontal offset.

    A baseline-only table row often absorbs the raised letter and leaves
    the lower index among stationary cell values. Bind both to the base
    only when the lower row starts directly under its superscript.
    """
    for index, base in enumerate(chars[:-2]):
        owner = classes.get(id(base))
        if kinds.get(owner) != "table_cell" or not re.fullmatch(
            "[A-Za-zΑ-ω]", base.get_text()
        ):
            continue
        sup, sub = chars[index + 1 : index + 3]
        em, y = base.size, _char_baseline(base)
        if not (
            em > 0
            and classes.get(id(sup)) == owner
            and 0.48 * em < sup.size < 0.86 * em
            and abs(sup.size - sub.size) < 0.08 * em
            and 0.1 * em < _char_baseline(sup) - y < 0.67 * em
            and 0.1 * em < y - _char_baseline(sub) < 0.56 * em
            and abs(base.x1 - sup.x0) < 0.17 * em
            and abs(sup.x0 - sub.x0) < 0.14 * em
            and sub.get_text().isdigit()
            and sup.get_text().isalnum()
            and not any(
                id(c) in excluded or abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
                for c in (base, sup, sub)
            )
        ):
            continue
        lower = [sub]
        for c in chars[index + 3 : index + 12]:
            if (
                abs(c.size - sub.size) > 0.05 * em
                or not c.get_text().isalnum()
                or abs(_char_baseline(c) - _char_baseline(sub)) > 0.08 * em
                or not -0.1 * em < c.x0 - lower[-1].x1 < 0.13 * em
            ):
                break
            lower.append(c)
        if len(lower) <= 6 and all(
            id(c) not in classes
            and id(c) not in excluded
            and abs(c.matrix[1]) + abs(c.matrix[2]) < 0.01
            for c in lower
        ):
            classes.update({id(c): owner for c in lower})


def _covered_interval(segments, top, bottom):
    """A vertical rule may be drawn in several abutting pieces."""
    edge = top
    for y0, y1 in sorted(segments):
        if y0 > edge + 0.65:
            break
        edge = max(edge, y1)
        if edge >= bottom - 0.65:
            return True
    return False


def ruled_cells(lines, drawings, words):
    """Keep numerical columns and restore separate text anchors.

    Require three successive rows with the same closed grid and an
    adjacent table caption. Only the top header may span multiple columns,
    and only above repeated, fully bounded subheadings.
    """
    horizontal = defaultdict(list)
    vertical = []
    for path in drawings:
        if path.get("type") != "s" or path.get("width", 0) > 2:
            continue
        for op in path.get("items", ()):
            if op[0] != "l":
                continue
            (x0, y0), (x1, y1) = op[1:3]
            if abs(y1 - y0) < 0.05 and abs(x1 - x0) > 65:
                key = tuple(sorted((round(x0, 1), round(x1, 1))))
                horizontal[key].append(round(y0, 1))
            elif abs(x1 - x0) < 0.05 and abs(y1 - y0) > 6:
                vertical.append((round(x0, 1), min(y0, y1), max(y0, y1)))
    if not vertical or len(vertical) > 10000:
        return
    for (left, right), rows in horizontal.items():
        if not 4 <= len(rows) <= 120:
            continue
        rows = sorted(set(rows))
        # A double rule separates rows and contains no cells. Never
        # allocate a cell or put a label inside its narrow white strip.
        bands = [(a, b) for a, b in pairwise(rows) if 7 <= b - a <= 48]
        if len(bands) < 3 or any(
            not (7 <= b - a <= 48 or 0.65 <= b - a <= 3.6) for a, b in pairwise(rows)
        ):
            continue
        if bands[0][0] != rows[0] or bands[-1][1] != rows[-1]:
            continue
        titles = [
            r for r in lines if 0 <= rows[0] - r[3] < 19 or 0 <= r[1] - rows[-1] < 19
        ]
        if len(titles) != 1:
            continue
        caption = titles[0]
        if not caption[0] < 0.5 * (left + right) < caption[2]:
            continue
        points = defaultdict(list)
        for x, top, bottom in vertical:
            if left - 0.5 <= x <= right + 0.5 and bottom > rows[0] and top < rows[-1]:
                points[x].append((top, bottom))
        if not 4 <= len(points) <= 24:
            continue
        cuts = sorted(points)
        if (
            abs(cuts[0] - left) > 0.55
            or abs(cuts[-1] - right) > 0.55
            or any(b - a < 12 for a, b in pairwise(cuts))
        ):
            continue
        if not all(
            _covered_interval(segments, top, bottom)
            for segments in points.values()
            for top, bottom in bands[1:]
        ):
            continue
        head = [x for x in cuts if _covered_interval(points[x], *bands[0])]
        if head != cuts:
            # Partial pen strokes are a broken grid, not a merged header.
            if (
                len(bands) < 4
                or len(head) < 3
                or head[0] != cuts[0]
                or head[-1] != cuts[-1]
                or any(
                    min(b, bands[0][1]) - max(a, bands[0][0]) > 0.65
                    for x in set(cuts) - set(head)
                    for a, b in points[x]
                )
            ):
                continue
        text = defaultdict(list)
        crossed = False
        for x0, y0, x1, y1, value, *_ in words:
            x, y = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
            if not left < x < right or not rows[0] < y < rows[-1]:
                continue
            idx = next((i for i, (a, b) in enumerate(bands) if a < y < b), None)
            bounds = head if idx == 0 else cuts
            col = next(
                (i for i, (l, r) in enumerate(pairwise(bounds)) if l < x < r), None
            )
            if (
                col is None
                or idx is None
                or x0 < bounds[col] - 0.8
                or x1 > bounds[col + 1] + 0.8
            ):
                crossed = True
                break
            text[idx, col].append(value)
        if crossed:
            continue
        values = {k: " ".join(v) for k, v in text.items()}
        if head != cuts:
            groups = [
                (i, tuple(range(cuts.index(a), cuts.index(b))))
                for i, (a, b) in enumerate(pairwise(head))
                if cuts.index(b) - cuts.index(a) > 1
            ]
            if len(groups) < 2 or any(
                not re.search("[A-Za-z]{2,}", values.get((0, i), ""))
                or not all(
                    re.search("[A-Za-z]{2,}", values.get((1, c), ""))
                    and all(
                        re.search(r"\d", values.get((r, c), ""))
                        for r in range(2, len(bands))
                    )
                    for c in columns
                )
                for i, columns in groups
            ):
                continue
        numeric = sum(1 for (r, _), v in values.items() if r and re.search(r"\d", v))
        # An instrument table may have several descriptive columns and
        # a single complete column of measured values.
        numeric_column = len(bands) >= 4 and any(
            all(re.search(r"\d", values.get((i, c), "")) for i in range(1, len(bands)))
            for c in range(1, len(cuts) - 1)
        )
        if numeric < 0.45 * (len(bands) - 1) * (len(cuts) - 1) and not numeric_column:
            continue
        labels = [key for key, v in values.items() if re.search("[A-Za-z]{4,}", v)]
        if not any(r == 0 for r, c in labels):
            continue
        yield "source_matrix", (left, rows[0], right, rows[-1])
        yield "source_table_caption", caption
        for r, c in labels:
            value = values[r, c]
            # Standard refrigerator stage names are equipment labels. Keep
            # "Still" with the other labels, irrespective of target language.
            if value == "Still":
                column = {v.replace(" ", "") for (i, j), v in values.items() if j == c}
                if {"CP", "MXC"} <= column and any(
                    re.fullmatch(r"\d+K", a) for a in column
                ):
                    continue
            if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9 (),/.\-]{2,78}", value):
                continue
            bounds = head if r == 0 else cuts
            yield "source_table_text", (
                bounds[c] + 0.65,
                bands[r][0] + 0.65,
                bounds[c + 1] - 0.65,
                bands[r][1] - 0.65,
            )


def _sparse_measured_rows(rows):
    """A measurement matrix may have deliberately empty diagonal cells.

    Use aligned cell centres rather than ordinal positions in each row.
    Only claim wholly numeric tables whose labels are short symbols.
    """
    if len(rows) < 3:
        return False
    number = r"[+−-]?\d+(?:\.\d+)?"
    reading = re.compile(
        rf"{number}(?:\s*[–±]\s*{number})?\s*"
        r"[fpnumkMGTµμ]?(?:Hz|s|A|V|W|K|Ω|m|F|H|eV|J|rad)"
    )
    columns = []
    for row in rows:
        if not 5 <= len(row) <= 24:
            return False
        ordered = sorted(row, key=lambda item: item[0][0])
        if any(a[0][2] + 1 > b[0][0] for a, b in pairwise(ordered)):
            return False
        centers = []
        for (l, _, r, _), text in ordered:
            if reading.fullmatch(text):
                centers.append((l + r) / 2)
            elif (
                len(text) > 12
                or re.search(r"[a-zA-Z]{4,}", text)
                or not re.fullmatch(r"[\wΑ-ω�/π±^_\s.,()]+", text)
            ):
                return False
        if len(centers) < 4 or len(centers) < 0.6 * len(row):
            return False
        columns.append(centers)
    return all(
        sum(any(abs(x - other) <= 2.5 for other in below) for x in above) >= 3
        for above, below in pairwise(columns)
    )


def aligned_measurements(blocks, titles):
    """Protect measurements in a borderless table with aligned unit columns.

    Some PDF producers emit each physical cell as an independent line but
    put multiple rows into one text block. Reflowing the first row alone
    would change which heading a measurement belongs to.
    """
    for block in blocks:
        lines = block.get("lines", ())
        if "bbox" not in block or not 10 <= len(lines) <= 240:
            continue
        left, top, right, bottom = block["bbox"]
        if not any(
            (x0 <= (left + right) / 2 <= x1 or abs(left - x0) < 14)
            and 0 <= top - y1 < 95
            for x0, _, x1, y1 in titles
        ):
            continue
        rows = []
        for line in sorted(lines, key=lambda l: l["bbox"][1]):
            if tuple(line.get("dir", (1, 0))) != (1, 0):
                break
            box = line["bbox"]
            text = "".join(s.get("text", "") for s in line["spans"]).strip()
            if not rows or box[1] - rows[-1][0][0][1] > 1.5:
                rows.append([])
            rows[-1].append((box, text))
        else:
            if not 2 <= len(rows) <= 24 or not 5 <= len(rows[0]) <= 20:
                continue
            if _sparse_measured_rows(rows):
                yield "source_matrix", (left, top, right, bottom)
                continue
            if any(len(row) != len(rows[0]) for row in rows):
                continue
            for row in rows:
                row.sort(key=lambda cell: cell[0][0])
            if any(b[0][0] - a[0][2] < 2.0 for row in rows for a, b in pairwise(row)):
                continue
            if any(
                max(c[0][0] for c in col) >= min(c[0][2] for c in col)
                for col in zip(*rows)
            ):
                continue
            if any(
                not re.fullmatch(r"[+\-−]?\d+(?:\.\d+(?:\s\d+)*)?", value)
                for row in rows
                for _, value in row[1:-1]
            ):
                continue
            if any(
                not re.fullmatch(
                    r"[fpnumkMGTµμ]?(?:Hz|s|A|V|W|K|Ω|m|F|H|eV|J|rad)", row[-1][1]
                )
                or not re.fullmatch(r"[A-Za-zΑ-ω]{1,18}", row[0][1])
                for row in rows
            ):
                continue
            yield "source_matrix", (left, top, right, bottom)
            for row in rows:
                box, label = row[0]
                if re.fullmatch(r"[A-Za-z]{4,18}", label):
                    yield "source_table_text", box


def caption_above_rules(lines, drawings):
    """A full caption can extend past both ends of a centered double rule."""
    rules = []
    for path in drawings:
        if path.get("type") != "s" or path.get("width", 0) > 1.5:
            continue
        for op in path.get("items", ()):
            if op[0] == "l":
                (a, y), (b, z) = op[1:3]
                if abs(y - z) < 0.05 and abs(a - b) > 65:
                    rules.append((min(a, b), max(a, b), y))
    for line in lines:
        text = "".join(s.get("text", "") for s in line.get("spans", ())).strip()
        if not re.fullmatch(
            r"Table\s+(?:[A-Z]?\d+|[A-Z]?[IVX]+)\s*[.:]\s+.{10,155}\.", text, re.I
        ) or tuple(line.get("dir", (1, 0))) != (1, 0):
            continue
        left, top, right, bottom = line["bbox"]
        near = sorted(
            y
            for x0, x1, y in rules
            if 0 < y - bottom < bottom - top
            and abs(x0 + x1 - left - right) < 3
            and abs(x0 - left) < (right - left) * 0.12
        )
        if len(near) == 2 and 0.7 < near[1] - near[0] < 4:
            yield "source_table_caption", line["bbox"]


def grouped_figure_labels(blocks, titles):
    """Keep complete figure references on their own row in parameter tables."""
    for block in blocks:
        rows = block.get("lines", ())
        if "bbox" not in block or len(rows) < 8:
            continue
        left, top, right, bottom = block["bbox"]
        if not any(
            x < (left + right) / 2 < r and (0 < y - bottom < 20 or 0 < top - b < 20)
            for x, y, r, b in titles
        ):
            continue
        labels = []
        values = 0
        for row in rows:
            text = "".join(s.get("text", "") for s in row["spans"]).strip()
            if re.fullmatch(r"\d+(?:\.\d+)?", text):
                values += 1
            if (
                re.fullmatch(
                    r"Figs?\.\s*\d+[a-z]?\)?(?:,?\s+(?:and\s+)?\d+[a-z]?\)?)*", text
                )
                and abs(row["bbox"][0] - left) < 2
                and tuple(row.get("dir", (1, 0))) == (1, 0)
                and all(
                    not (
                        other is not row
                        and other["bbox"][0] > row["bbox"][2]
                        and abs(other["bbox"][1] - row["bbox"][1]) < 2
                    )
                    for other in rows
                )
            ):
                labels.append(row["bbox"])
        if len(labels) >= 2 and values >= 4:
            for box in labels:
                yield "source_table_text", box


def centered_table_headings(lines):
    """Recover the full width of a centered table label and small-caps title."""
    for label, title in pairwise(lines):
        if any(tuple(l.get("dir", (1, 0))) != (1, 0) for l in (label, title)):
            continue
        name = "".join(s.get("text", "") for s in label.get("spans", ())).strip()
        if not re.fullmatch(r"TABLE\s+(?:[IVXL]+|S?\d+)", name):
            continue
        text = "".join(s.get("text", "") for s in title.get("spans", ())).strip()
        if not text.isupper() or len(re.findall(r"\b[A-Z]{3,}\b", text)) < 5:
            continue
        x, y, r, b = label["bbox"]
        a, t, c, d = title["bbox"]
        em = b - y
        if (
            em > 0
            and 0 < t - b < em
            and 0.65 * em < d - t < 1.4 * em
            and abs(a + c - x - r) < 0.68 * em
            and c - a > max(3 * (r - x), 13 * em)
        ):
            yield "source_table_caption", (a, y, c, d)


def separate_column_headings(blocks, titles):
    """Confirm separate column headers with two aligned rows of measurements."""
    # A rasterized horizontal rule may occupy its own PDF image block.
    # Keep larger artwork as a hard boundary between unrelated text rows.
    blocks = [
        block
        for block in blocks
        if not (
            block.get("type") == 1
            and "bbox" in block
            and 0 < block["bbox"][3] - block["bbox"][1] <= 2.5
            and block["bbox"][2] - block["bbox"][0] > 65
        )
    ]
    for i, block in enumerate(blocks[:-2]):
        heads = block.get("lines", ())
        if not 3 <= len(heads) <= 12 or "bbox" not in block:
            continue
        x, y, r, b = block["bbox"]
        em = b - y
        if not (
            4 < em < 19
            and any(
                abs(l - x) < em
                and end > x + 0.5 * (r - x)
                and 0 < y - bottom < 2.5 * em
                for l, _, end, bottom in titles
            )
        ):
            continue

        def content(row):
            return "".join(s.get("text", "") for s in row.get("spans", ())).strip()

        if any(
            abs(l["bbox"][1] - y) > 0.14 * em
            or abs(l["bbox"][3] - b) > 0.14 * em
            or tuple(l.get("dir", (1, 0))) != (1, 0)
            or not re.search(r"[A-Za-z]{3}", content(l))
            for l in heads
        ) or any(v["bbox"][0] - u["bbox"][2] < 0.7 * em for u, v in pairwise(heads)):
            continue
        centers = [(l["bbox"][0] + l["bbox"][2]) / 2 for l in heads]
        edges = [x - em, *[(a + c) / 2 for a, c in pairwise(centers)], r + em]
        numeric = set(range(len(heads)))
        previous = y
        for data in blocks[i + 1 : i + 3]:
            row = data.get("lines", ())
            if len(row) != len(heads):
                break
            base = row[0]["bbox"][1]
            if not 0.8 * em < base - previous < 3.5 * em or any(
                not edges[j] < (l["bbox"][0] + l["bbox"][2]) / 2 < edges[j + 1]
                or abs(l["bbox"][1] - base) > 0.4 * em
                or tuple(l.get("dir", (1, 0))) != (1, 0)
                for j, l in enumerate(row)
            ):
                break
            numeric.intersection_update(
                j
                for j, l in enumerate(row)
                if re.match(r"^[<(>±+−\-\s]*\d", content(l))
            )
            previous = base
        else:
            if len(numeric) >= 2:
                for l in heads:
                    yield "source_table_text", l["bbox"]


def bulleted_descriptions(lines, titles):
    """Recover a two-column specification with a column of printed bullets.

    Require a table title, multiple category names, matching baselines
    for the descriptions and a consistent left edge for the bullets.
    Never infer a column break from a single list item.
    """
    columns = defaultdict(list)
    body = []
    for line in lines:
        if tuple(line.get("dir", (1, 0))) != (1, 0):
            continue
        text = "".join(s.get("text", "") for s in line.get("spans", ())).strip()
        x, y, r, b = line["bbox"]
        if text in {"•", "●"}:
            columns[round(x)].append((x, y, r, b))
        elif text:
            body.append((x, y, r, b, text))
    for marks in columns.values():
        marks.sort(key=lambda m: m[1])
        if not 4 <= len(marks) <= 100:
            continue
        left, top = marks[0][:2]
        if not any(x < left < r and 0 < top - b < 54 for x, _, r, b in titles):
            continue
        rows = []
        for _, y, right, _ in marks:
            hits = [
                v
                for v in body
                if right < v[0] <= right + 27
                and abs(v[1] - y) < 1.5
                and re.search(r"[A-Za-z]{4,}", v[-1])
            ]
            if len(hits) != 1:
                break
            rows.append(hits[0])
        if len(rows) != len(marks):
            continue
        x0 = rows[0][0]
        em = rows[0][3] - rows[0][1]
        if (
            not 4 < em < 21
            or any(abs(row[0] - x0) > 0.22 * em for row in rows)
            or any(not 0.8 * em < b[1] - a[1] < 5.0 * em for a, b in pairwise(rows))
        ):
            continue
        labels = [
            v
            for v in body
            if 0.3 * em < left - v[2] < 13 * em
            and any(abs(v[1] - row[1]) < 0.23 * em for row in rows)
            and re.search(r"[A-Za-z]{4,}", v[-1])
        ]
        if (
            len(labels) < 3
            or max(v[0] for v in labels) - min(v[0] for v in labels) > 0.35 * em
        ):
            continue
        boxes = []
        for i, row in enumerate(rows):
            stop = rows[i + 1][1] if i + 1 < len(rows) else row[1] + 4.2 * em
            parts = [
                v
                for v in body
                if row[1] - 1.5 <= v[1] < stop - 1.5
                and x0 - 1 <= v[0] <= x0 + 1.75 * em
                and v[2] > x0 + 2 * em
            ]
            if (
                not parts
                or row not in parts
                or any(v[3] > stop + 0.45 * em for v in parts)
            ):
                break
            boxes.append(
                (
                    x0,
                    min(v[1] for v in parts),
                    max(v[2] for v in parts),
                    max(v[3] for v in parts),
                )
            )
        if len(boxes) != len(rows) or any(
            a[3] > b[1] + 0.25 * em for a, b in pairwise(boxes)
        ):
            continue
        yield "source_matrix", (
            left - 0.22 * em,
            top - 1,
            max(r for _, _, r, _ in marks) + 1,
            marks[-1][3],
        )
        for label in labels:
            yield "source_table_text", label[:4]
        for box in boxes:
            yield "source_table_text", box


def identifier_columns(lines):
    """Separate literal function or instruction names from explanations.

    Repeated monospaced labels must line up on one edge, and their
    descriptions must start at a common position on the same baseline.
    A wrapped definition belongs to its own row up to the next label.
    """
    from pdf2zh.code_blocks import _CODE_FONT_RE

    labels = []
    descriptions = []
    for line in lines:
        spans = line.get("spans", ())
        if not spans or "bbox" not in line or tuple(line.get("dir", (1, 0))) != (1, 0):
            continue
        text = "".join(s.get("text", "") for s in spans).strip()
        if not text:
            continue
        if all(_CODE_FONT_RE.search(s.get("font", "")) for s in spans):
            if re.fullmatch(r"[A-Za-z_]\w*(?:\s*/\s*[A-Za-z_]\w*| [A-Z]+)?", text):
                labels.append((line["bbox"], text))
        elif re.search(r"[A-Za-z]{3,}", text):
            descriptions.append((line["bbox"], text))
    if len(labels) < 4 or len(labels) > 300 or len(descriptions) > 2000:
        return
    anchors = defaultdict(list)
    for box, key in labels:
        left, y, right, bottom = box
        em = bottom - y
        if em <= 0:
            continue
        possible = [
            (rect, desc)
            for rect, desc in descriptions
            if 0.32 * em < rect[0] - right < 21 * em
            and abs(rect[1] - y) < 0.3 * em
            and (
                len(re.findall(r"[a-zA-Z]{2,}", desc)) >= 2
                or re.match(r"^[Α-ω][+−-]\s+[a-z]{4,}$", desc)
            )
        ]
        if possible:
            desc = min(possible, key=lambda d: d[0][0])
            anchors[round(desc[0][0])].append((box, key, desc[0]))
    for x, pairs in anchors.items():
        if len(pairs) < 4:
            continue
        pairs.sort(key=lambda e: e[0][1])
        em = pairs[0][0][3] - pairs[0][0][1]
        if not any(
            max(a[edge] for a, _, _ in pairs) - min(a[edge] for a, _, _ in pairs)
            < 0.35 * em
            for edge in (0, 2)
        ):
            continue
        if not (
            any("_" in key or "/" in key for _, key, _ in pairs)
            or sum(key.isupper() for _, key, _ in pairs) >= 4
            or len(pairs) >= 6
            and all(key.isidentifier() for _, key, _ in pairs)
        ):
            continue
        # An italic subheading directly above the name column is text.
        # Braces on the far side often share a PDF line with a separate
        # category label, so address its text span alone.
        upper = pairs[0][0][1] - 1.55 * em
        lower = pairs[-1][0][3]
        aligned = min(box[0] for box, _, _ in pairs)
        edge = max(desc[2] for _, _, desc in pairs)
        spans = [
            s
            for line in lines
            for s in line.get("spans", ())
            if "bbox" in s and upper <= s["bbox"][1] < lower
        ]
        braces = [
            s
            for s in spans
            if re.search(r"CMEX|MathExt", s.get("font", ""))
            and edge < s["bbox"][0] < edge + 2 * em
        ]
        for span in spans:
            l, t, r, b = span["bbox"]
            if not re.fullmatch(
                r"[A-Za-z][A-Za-z ]{2,30}",
                unicodedata.normalize("NFKC", span.get("text", "")),
            ):
                continue
            if (
                abs(l - aligned) < 0.22 * em
                and r < x - em
                and re.search("Italic|Oblique", span.get("font", ""), re.I)
                and any(0.65 * em < box[1] - t < 1.65 * em for box, _, _ in pairs)
            ) or (
                len(braces) >= 3
                and any(
                    abs(s["bbox"][2] - l) < 0.3 * em
                    and abs(s["bbox"][1] - t) < 1.6 * em
                    for s in braces
                )
            ):
                yield "publisher_text", span["bbox"]
        for i, (box, key, desc) in enumerate(pairs):
            yield "source_matrix", box
            end = pairs[i + 1][0][1] if i + 1 < len(pairs) else desc[1] + 3.4 * em
            members = [desc]
            for rect, _ in sorted(descriptions, key=lambda item: item[0][1]):
                if (
                    abs(rect[0] - x) < 0.2 * em
                    and desc[1] + 0.55 * em < rect[1] < end - 0.4 * em
                    and 0.72 * em < rect[1] - members[-1][1] < 1.65 * em
                ):
                    members.append(rect)
            yield "source_table_text", (
                desc[0],
                desc[1],
                max(a[2] for a in members),
                members[-1][3],
            )


def physical_table_rows(page, lines, blocks=()):
    titles = [
        line["bbox"]
        for line in lines
        if line.get("dir", (1, 0)) == (1, 0)
        and re.match(
            r"^Table\s+(?:[A-Z]?\d+|[A-Z]?[IVX]+)\s*[.:]",
            "".join(s.get("text", "") for s in line.get("spans", ())).strip(),
            re.I,
        )
    ]
    yield from centered_table_headings(lines)
    yield from identifier_columns(lines)
    if not titles:
        return
    # The bottom of the *whole* printed caption anchors the grid. A
    # first line several baselines above the top rule does not touch it.
    for block in blocks:
        group = block.get("lines", ())
        if not 2 <= len(group) <= 7 or "bbox" not in block:
            continue
        first = group[0]["bbox"]
        if first not in titles or not all(
            tuple(l.get("dir", (1, 0))) == (1, 0) for l in group
        ):
            continue
        em = first[3] - first[1]
        second = group[1]["bbox"]
        # Some exporters use an independent text operation for the
        # caption number and another for the first line of its text.
        if (
            abs(second[1] - first[1]) < 0.15 * em
            and abs(second[3] - first[3]) < 0.15 * em
            and 0 <= second[0] - first[2] <= 1.5 * em
            and first[2] - first[0] < 9 * em
            and second[2] - second[0] > 5 * em
        ):
            group = [group[0], *group[2:]]
        if len(group) > 6:
            continue
        if all(
            abs(b["bbox"][0] - first[0]) < em
            and 0.55 * em < b["bbox"][1] - a["bbox"][1] < 1.9 * em
            for a, b in pairwise(group)
        ):
            titles[titles.index(first)] = block["bbox"]
    yield from bulleted_descriptions(lines, titles)
    yield from separate_column_headings(blocks, titles)
    yield from aligned_measurements(blocks, titles)
    yield from grouped_figure_labels(blocks, titles)
    if not callable(getattr(page, "get_cdrawings", None)):
        return
    drawings = page.get_cdrawings()
    yield from caption_above_rules(lines, drawings)
    yield from ruled_cells(titles, drawings, page.get_text("words", flags=0))
