"""Preserve the source geometry of compact author identifier lists."""

from __future__ import annotations

import re
import unicodedata
from statistics import median

from pdfminer.layout import LTChar, LTPage

from pdf2zh.toc_layout import _lines
from pdf2zh.translation_policy import (
    _STRICT_BYLINE_NAME_TOKEN_RE,
    looks_like_affiliation,
    looks_like_author_list,
)

_ORCID = re.compile(r"(?:https?://)?orcid\.org/\d{4}-\d{4}-\d{4}-\d{3}[\dX]", re.I)


def _spaced_text(line: list[LTChar]) -> str:
    pieces = []
    for index, char in enumerate(line):
        if index and char.x0 - line[index - 1].x1 > char.size * 0.18:
            pieces.append(" ")
        pieces.append(char.get_text())
    return "".join(pieces).strip()


def _byline_classification_text(text: str) -> str:
    # Classify a copy: PDF overprinted accents and ligatures must keep their
    # original glyphs and positions in the selected source rows.
    text = text.translate(str.maketrans("", "", "˘ˇ˙˚´`¨ˆ˜"))
    return "".join(
        char
        for char in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(char)
    )


def is_marked_byline(text: str) -> bool:
    """Identify a complete marked name list, never just a title-case phrase."""
    if len(text) > 4000:
        return False
    normalized = _byline_classification_text(text)
    # Publisher badges may be unencoded private-use glyphs between an
    # affiliation number and "and". Classify a copy and keep the source art.
    normalized = re.sub(r"[\ue000-\uf8ff]", " ", normalized)
    normalized = re.sub(r"(?<=\d),\s*[a-z]\)(?=\s+[A-Z])", ", ", normalized)
    marks = re.findall(r"\{v\d+\}|\d{1,2}|[*∗†‡§#]", normalized)
    initialled_list = (
        normalized.count(";") >= 2 and len(re.findall(r"\b[A-Z]\.", normalized)) >= 2
    )
    if not initialled_list and (
        not marks
        or (
            len(marks) < 2
            and not re.search(r"\b[A-Z]\.", normalized)
            and not (normalized.count(",") >= 2 and re.search(r" [A-Z] ", normalized))
        )
    ):
        return False
    names = re.sub(r"\{v\d+\}|\d+|[*∗†‡§#]", " ", normalized).replace(";", ",")
    if looks_like_affiliation(names):
        return False
    entries = [name.split() for name in re.split(r",|\band\b|&", names) if name.strip()]
    if not looks_like_author_list(names) and not (
        (len(marks) >= 2 or normalized.count(",") >= 2)
        and len(entries) >= 2
        and all(any(len(t) > 1 for t in entry) for entry in entries)
        and ("∗" in normalized or re.search(r"\b[A-Z]\b", names))
    ):
        return False
    return len(entries) >= 2 and all(
        2 <= len(words) <= 6
        and all(
            _STRICT_BYLINE_NAME_TOKEN_RE.fullmatch(word)
            or re.fullmatch(r"[A-Z]|(?:[A-Z]\.){2,4}", word)
            for word in words
        )
        for words in entries
    )


def is_byline_after_by(previous: str, text: str) -> bool:
    """A thesis title page often uses three blocks: title, 'by', name."""
    if previous.strip().casefold() != "by" or looks_like_affiliation(text):
        return False
    tokens = _byline_classification_text(text).split()
    return 2 <= len(tokens) <= 6 and all(
        _STRICT_BYLINE_NAME_TOKEN_RE.fullmatch(token) for token in tokens
    )


def _linked_byline(text, bounds, badges):
    """Keep a badge and the corresponding typeset name block together.

    IEEE membership labels, particles in surnames and multiple affiliation
    suffixes do not follow the grammar of an unadorned author list. Require
    a real ORCID target inside the block. Merely mentioning ORCID, or touching
    the bottom edge of a link in the preceding row, is insufficient.
    """
    x0, top, x1, bottom = bounds
    if not any(x0 <= x <= x1 and top <= y <= bottom for x, y in badges):
        return False
    if len(text) > 4000 or looks_like_affiliation(text):
        return False
    names = _byline_classification_text(text)
    if not re.search(r"[,;&]|\band\b", names) or len(re.findall(r"\b[A-Z]", names)) < 3:
        return False
    particles = {"and", "van", "von", "der", "den", "del", "dos", "das", "the"}
    return all(word in particles for word in re.findall(r"\b[a-z]{3,}\b", names))


def marked_byline_rects(page):
    """Find bylines split by badges, also after a publisher cover sheet.

    Work from the source text block before the layout detector clips out
    names. Sidebars at the same height are outside these rectangles.
    """
    if page.number not in (0, 1) or page.rotation:
        return ()
    height = page.rect.height
    result = []
    badges = []
    for link in page.get_links():
        if not _ORCID.fullmatch((link.get("uri") or "").rstrip("/")):
            continue
        rect = link.get("from")
        if rect is not None and 0 < rect.width <= 24 and 0 < rect.height <= 24:
            badges.append(((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2))
    blocks = page.get_text("blocks", flags=0)
    for index, (x0, top, x1, bottom, text, *_) in enumerate(blocks):
        if top < height * 0.04 or bottom > height * 0.55:
            continue
        if (
            is_marked_byline(text)
            or _linked_byline(text, (x0, top, x1, bottom), badges)
            or (
                index
                and abs(sum(blocks[index - 1][0:3:2]) - (x0 + x1))
                < page.rect.width * 0.1
                and 0 <= top - blocks[index - 1][3] <= height * 0.05
                and is_byline_after_by(blocks[index - 1][4], text)
            )
        ):
            result.append((x0, height - bottom, x1, height - top))
        elif looks_like_affiliation(text) and "\n" in text.strip():
            # A single publisher block can also include the address. Request
            # the actual row geometry so the address still reaches translation.
            prefix = []
            for line in text.splitlines():
                if looks_like_affiliation(line):
                    break
                prefix.append(line)
            if prefix and is_marked_byline(" ".join(prefix)):
                for block in page.get_text("dict", flags=0)["blocks"]:
                    if tuple(block["bbox"]) != (x0, top, x1, bottom):
                        continue
                    for line in block["lines"][: len(prefix)]:
                        a, b, c, d = line["bbox"]
                        result.append((a, height - d, c, height - b))
    return tuple(result)


def front_matter_rows(blocks, page_height):
    """Recover centered publication information from source line geometry.

    A small raised digit can otherwise set the font size for several
    addresses. Group each address with its own wrapped postal line, before
    italics, links and commas can split it into independent formula runs.
    """
    dates = []
    for block in blocks:
        for line in block.get("lines", ()):
            if (
                line.get("dir", (1, 0)) != (1, 0)
                or line["bbox"][1] > page_height * 0.45
            ):
                continue
            text = "".join(span.get("text", "") for span in line["spans"]).strip()
            if line["bbox"][1] < page_height * 0.1 and re.fullmatch(
                r"[A-Z][A-Z. \-]{5,}\d{1,4},\s*\d{4,8}\s*\((?:19|20)\d{2}\)", text
            ):
                yield "publisher_identity", line["bbox"]
            if re.fullmatch(
                r"\(Received\s+\d{1,2}\s+[A-Za-z]+\s+(?:19|20)\d{2};"
                r".{0,160}published\s+\d{1,2}\s+[A-Za-z]+\s+(?:19|20)\d{2}\)",
                text,
            ):
                dates.append(line["bbox"][1])
                if len(block.get("lines", ())) == 1:
                    yield "publication_dates", line["bbox"]
    for block in blocks:
        lines = block.get("lines", ())
        if not lines or not any(
            0 <= top - lines[-1]["bbox"][3] < 0.04 * page_height for top in dates
        ):
            continue
        rows = []
        for line in lines:
            spans = [s for s in line["spans"] if s.get("text", "").strip()]
            if not spans or line.get("dir", (1, 0)) != (1, 0):
                break
            first = spans[0]
            if (
                len(spans) > 1
                and re.fullmatch(r"\d{1,2}", first["text"].strip())
                and first.get("size", 0) < spans[1].get("size", 0) * 0.85
                and int(first["text"]) == len(rows) + 1
            ):
                rows.append([])
                spans = spans[1:]
            elif not rows and len(lines) == 1:
                rows.append([])
            if not rows or not all(
                re.search(r"Italic|Oblique", s.get("font", ""), re.I) for s in spans
            ):
                break
            rows[-1].append(line)
        else:
            for row in rows:
                text = " ".join("".join(s["text"] for s in l["spans"]) for l in row)
                if (
                    not re.search(r"\b\d{4,6}\b", text)
                    or text.count(",") < 2
                    or re.search(r"[=<>@]|https?://", text)
                    or (
                        len(rows) == 1
                        and not re.search(
                            r"\b(?:Computing|Institute|Laboratory|University|Corporation|Ltd|Inc)\b",
                            text,
                        )
                    )
                ):
                    break
            else:
                for row in rows:
                    yield "postal_affiliation", (
                        min(l["bbox"][0] for l in row),
                        row[0]["bbox"][1],
                        max(l["bbox"][2] for l in row),
                        row[-1]["bbox"][3],
                    )


def table_author_cells(texts, paragraphs, formulas) -> set[int]:
    """Recognize the author column of a reference table and its continued pages."""
    headers = [
        p
        for text, p in zip(texts, paragraphs)
        if p.region_kind == "table_cell"
        and re.fullmatch(r"(?:lead |first )?authors?", text.strip(), re.I)
    ]
    continued = any(
        p.region_kind == "table_caption" and re.search(r"\bcontinued\b", text, re.I)
        for text, p in zip(texts, paragraphs)
    )
    if not headers and not continued:
        return set()
    cells = []
    for i, (text, paragraph) in enumerate(zip(texts, paragraphs)):
        if paragraph.region_kind != "table_cell" or not re.fullmatch(
            r"[A-ZÀ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’.-]+(?:\{v\d+\})?", text.strip()
        ):
            continue
        if headers and not any(
            abs(paragraph.x0 - h.x0) < h.size and paragraph.y0 < h.y0 for h in headers
        ):
            continue
        # Also require a tightly aligned year and bracketed citation to the
        # right. Many one-word topic labels look just like surnames.
        for j in range(i + 1, min(len(texts), i + 4)):
            other = paragraphs[j]
            if (
                other.x0 <= paragraph.x1
                or abs(other.y0 - paragraph.y0) > paragraph.size
            ):
                continue
            match = re.fullmatch(r"\{v(\d+)\}", texts[j].strip())
            if (
                match
                and int(match[1]) < len(formulas)
                and re.match(r"^(?:19|20)\d{2}\s*\[\d+", formulas[int(match[1])])
            ):
                cells.append(i)
                break
    if len(cells) < 3:
        return set()
    columns = [paragraphs[i].x0 for i in cells]
    # Some rows have short adjacent labels hidden in the same year run.
    # Only admit additional cells in a confirmed, repeated author column.
    return {
        i
        for i, (text, p) in enumerate(zip(texts, paragraphs))
        if p.region_kind == "table_cell"
        and sum(abs(p.x0 - x) < p.size for x in columns) >= 3
        and re.fullmatch(r"[A-ZÀ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’.-]+(?:\{v\d+\})?", text.strip())
        and p not in headers
    }


def author_byline_chars(page: LTPage) -> set[LTChar]:
    """Anchor a strict first-page byline beside publisher identity artwork.

    A preserved author string can still reflow while ORCID icons stay fixed.
    Recover whole physical name rows immediately above an affiliation, including
    their affiliation markers, and let the existing source-transform path emit
    them. Institutions remain translatable. Initials or raised author markers
    distinguish short Title Case headings from an unambiguous name list.
    """
    if page.pageid != 0:
        return set()
    lines = _lines([item for item in page if isinstance(item, LTChar)])
    # Large publisher bylines may use superscripts nearly as large as body
    # text. The general line grouper then gives those markers their own row.
    # Attach only a row made entirely of author markers to its nearby name row.
    markers = []
    for index, line in enumerate(lines):
        value = _spaced_text(line)
        if value and re.fullmatch(r"[\d*†‡§#,\s]+", value):
            neighbors = [
                other
                for other in lines[max(0, index - 1) : index + 2]
                if other is not line
                and re.search(r"[A-Za-z]", _spaced_text(other))
                and max(ch.size for ch in line) < median(ch.size for ch in other) * 0.86
                and abs(median(ch.y0 for ch in line) - median(ch.y0 for ch in other))
                < median(ch.size for ch in other) * 0.8
            ]
            if neighbors:
                target = min(
                    neighbors,
                    key=lambda row: abs(
                        median(ch.y0 for ch in row) - median(ch.y0 for ch in line)
                    ),
                )
                target.extend(line)
                target.sort(key=lambda ch: ch.x0)
                markers.append(index)
    lines = [line for index, line in enumerate(lines) if index not in markers]
    selected: set[LTChar] = set()
    for index, affiliation in enumerate(lines):
        affiliation_text = re.sub(
            r"^\s*\d{1,2}(?=[A-Z])", "", _spaced_text(affiliation)
        )
        corporate_address = bool(
            re.match(
                r"[A-Z][A-Za-z'’\- ]+\s+(?:Oy|Ltd\.?|Inc\.?|GmbH|LLC),",
                affiliation_text,
            )
            and re.search(r",\s*\d{4,6}\b", affiliation_text)
        )
        if not (looks_like_affiliation(affiliation_text) or corporate_address):
            continue
        rows = []
        following = affiliation
        for line in reversed(lines[max(0, index - 4) : index]):
            size = median(char.size for char in line)
            if (
                min(char.y0 for char in line) < page.height * 0.48
                or size > page.height * 0.019
                or not -0.3 * size
                <= min(char.y0 for char in line) - max(char.y1 for char in following)
                <= 1.8 * size
                or (
                    rows
                    and abs(size - median(ch.size for ch in rows[-1])) > size * 0.12
                )
            ):
                break
            text = _byline_classification_text(_spaced_text(line))
            names = re.sub(r"[\d*†‡§#]+", "", text)
            entries = [
                entry.strip()
                for entry in re.split(r"\s*(?:,|\band\b|&)\s*", names, flags=re.I)
                if entry.strip()
            ]
            if not entries or any(
                not 2 <= len(entry.split()) <= 5
                or any(
                    _STRICT_BYLINE_NAME_TOKEN_RE.fullmatch(word) is None
                    for word in entry.split()
                )
                for entry in entries
            ):
                break
            rows.append(line)
            following = line
        chars = [char for row in reversed(rows) for char in row]
        text = " ".join(
            _byline_classification_text(_spaced_text(row)) for row in reversed(rows)
        )
        if (
            chars
            and looks_like_author_list(text)
            and (
                re.search(r"\b[A-Z]\.", text)
                or any(
                    char.get_text().strip("0123456789*†‡§#,") == ""
                    and char.size < median(ch.size for ch in chars) * 0.83
                    for char in chars
                )
            )
        ):
            selected.update(chars)

    # Some publishers put affiliations in footnotes instead of immediately
    # below the byline. Require multiple initialled names, author markers and
    # matching adjacent upper-page rows, never merely a Title Case heading.
    pending = []

    def flush():
        if pending:
            chars = [char for row in pending for char in row]
            text = " ".join(
                _byline_classification_text(_spaced_text(row)) for row in pending
            )
            if (
                len(re.findall(r"\b[A-Z]\.", text)) >= 3
                and len(re.findall(r"[\d*†‡§#]", text)) >= 2
                and looks_like_author_list(text)
            ):
                selected.update(chars)
        pending.clear()

    for line in lines:
        size = median(ch.size for ch in line)
        text = _byline_classification_text(_spaced_text(line))
        names = re.sub(r"[\d*†‡§#]+", "", text)
        entries = [
            part.strip()
            for part in re.split(r"\s*(?:,|\band\b|&)\s*", names)
            if part.strip()
        ]
        strict_names = bool(entries) and all(
            2 <= len(entry.split()) <= 5
            and all(
                _STRICT_BYLINE_NAME_TOKEN_RE.fullmatch(word) for word in entry.split()
            )
            for entry in entries
        )
        if (
            not strict_names
            or min(ch.y0 for ch in line) < page.height * 0.55
            or size > page.height * 0.019
        ):
            flush()
            continue
        if pending and (
            abs(size - median(ch.size for ch in pending[-1])) > 0.12 * size
            or not 0.7 * size
            <= median(ch.y0 for ch in pending[-1]) - median(ch.y0 for ch in line)
            <= 2.0 * size
        ):
            flush()
        pending.append(line)
    flush()
    return selected


def orcid_list_chars(page: LTPage) -> set[LTChar]:
    """Keep author names, accent glyphs and identifier URLs with their icons.

    Require at least two short author/URL rows. An ORCID link mentioned in an
    ordinary sentence must remain translatable. Glyph positions are retained,
    rather than reflowing the text while publisher artwork stays in place.
    """
    rows = []
    for line in _lines([item for item in page if isinstance(item, LTChar)]):
        pieces = []
        for index, char in enumerate(line):
            if index and char.x0 - line[index - 1].x1 > char.size * 0.18:
                pieces.append(" ")
            pieces.append(char.get_text())
        text = "".join(pieces).strip()
        match = _ORCID.search(text)
        if match is None:
            continue
        prefix, suffix = text[: match.start()].strip(), text[match.end() :].strip()
        if len(prefix) > 75 or suffix or re.search(r"[,;:!?]", prefix):
            continue
        if len(prefix.split()) > 7:
            continue
        rows.append(line)
    if len(rows) < 2:
        return set()
    return {char for row in rows for char in row}
