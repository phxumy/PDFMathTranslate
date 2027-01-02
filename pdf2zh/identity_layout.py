"""Preserve the source geometry of compact author identifier lists."""

from __future__ import annotations

import re
import unicodedata
from statistics import median

from pdfminer.layout import LTChar, LTFigure, LTImage, LTPage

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


def is_running_banner(chars, width, height):
    """Keep short, reverse-type mastheads intact across a detector edge."""
    if not 6 <= len(chars) <= 150 or width <= 0 or height <= 0:
        return False
    visible = [c for c in chars if c.get_text().strip()]
    if not visible or any(
        c.y0 < 0.92 * height
        or c.y1 > height + 1
        or c.size <= 0
        or abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
        for c in visible
    ):
        return False

    def white(c):
        color = getattr(getattr(c, "graphicstate", None), "ncolor", None)
        return (
            isinstance(color, (list, tuple))
            and len(color) in (1, 3)
            and all(isinstance(i, (int, float)) and 0.96 <= i <= 1 for i in color)
        )

    return (
        max(c.x1 for c in visible) - min(c.x0 for c in visible) > 0.62 * width
        and max(c.y1 for c in visible) - min(c.y0 for c in visible) < 0.045 * height
        and all(white(c) for c in visible)
        and not any(0.4 * width < c.x0 < 0.6 * width for c in visible)
    )


def is_plot_form(chars):
    """Detect a numerical axis and panel tags in a small vector form.

    PDF forms can also contain full articles. Require sparse labels and
    actual ticks on a common baseline, rejecting any line of prose.
    """
    if not 14 <= len(chars) <= 450:
        return False
    rows = [_spaced_text(row) for row in _lines(chars)]
    if len(rows) < 3 or not any(re.search(r"\([a-z]\)", r) for r in rows):
        return False
    if any(len(re.findall(r"[A-Za-z]{3,}", r)) >= 5 for r in rows):
        return False
    numeric = re.compile(r"(?<![\w.])[−-]?\d+(?:\.\d+)?(?![\w.])")
    return (
        any(len(numeric.findall(row)) >= 3 for row in rows)
        and sum(len(numeric.findall(row)) for row in rows) >= 6
        and any(re.search(r"\b[A-Za-z]\s*\([A-Za-zµμ]{1,5}\)", r) for r in rows)
    )


def covered_date_placeholders(page):
    """Ignore a dummy date only when a later opaque stamp covers the row.

    Publisher artwork often supplies the actual date on top of an earlier
    production placeholder. Moving the placeholder would expose stale text
    over the visible date. A real date or an uncovered label stays intact.
    """
    stamps = []
    for index, item in enumerate(page):
        if not isinstance(item, LTFigure) or not 5 <= item.height <= 24:
            continue
        if item.width < 5 * item.height or len(item) != 1:
            continue
        image = next(iter(item))
        if (
            isinstance(image, LTImage)
            and not image.imagemask
            and not any(image.stream.get(k) for k in ("Mask", "SMask"))
            and image.bits == 1
        ):
            stamps.append((index, item))
    omitted = set()
    for index, stamp in stamps:
        row = [
            c
            for j, c in enumerate(page)
            if j < index
            and isinstance(c, LTChar)
            and stamp.x0 - 0.1 <= c.x0 < c.x1 <= stamp.x1 + 0.1
            and stamp.y0 < c.matrix[5] < stamp.y1
            and 0.52 * stamp.height < c.size <= stamp.height
        ]
        if (
            row
            and abs(row[0].x0 - stamp.x0) <= 1
            and max(c.matrix[5] for c in row) - min(c.matrix[5] for c in row) < 0.5
            and re.fullmatch(
                r"Published(?: online)?\s*:\s*xx\s+xx\s+xxxx",
                _spaced_text(row),
                re.I,
            )
        ):
            omitted.update(map(id, row))
    return omitted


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
    # A raised letter after the last affiliation number links the author
    # to an e-mail footnote. Keep it in the source artwork.
    normalized = re.sub(r"(?<=\d),[a-z]\)(?=\s*$)", "", normalized)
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
    if re.fullmatch(
        r"\s*(?:[A-Z]\.\s*){1,4}[A-ZÀ-Þ][\w’'-]{1,40}\s*ID\s*[*†‡]?\s*",
        names,
    ):
        # A single initialled author can end in the white ID letters
        # inside an actual ORCID icon. The nearby target is essential.
        return True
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
    correspondents = set()
    for block in blocks:
        contact = re.fullmatch(
            r"Correspondence(?: to)?:\s*([^()@\n]{3,100})\s*"
            r"\([\w.+-]+@[\w.-]+\.\w+\)\.?",
            block[4].strip(),
            re.I,
        )
        if contact:
            correspondents.add(" ".join(contact[1].split()))
    for index, (x0, top, x1, bottom, text, *_) in enumerate(blocks):
        if top < height * 0.04:
            continue
        if bottom > height * 0.55:
            # News & Views can put a second byline below the final column.
            # Require its own ORCID link and the immediately following address.
            if (
                index + 1 < len(blocks)
                and -2 <= blocks[index + 1][1] - bottom <= 0.04 * height
                and abs(blocks[index + 1][0] - x0) <= 3
                and looks_like_affiliation(
                    re.sub(r"^\s*\d{1,2}(?=[A-Z])", "", blocks[index + 1][4])
                )
                and _linked_byline(text, (x0, top, x1, bottom), badges)
            ):
                result.append((x0, height - bottom, x1, height - top))
            continue
        if (
            is_marked_byline(text)
            or (
                0 < index < len(blocks) - 1
                and top < height * 0.37
                and 0 < bottom - top < height * 0.032
                and 0 <= top - blocks[index - 1][3] < height * 0.04
                and 0 <= blocks[index + 1][1] - bottom < height * 0.04
                and all(
                    abs(row[0] + row[2] - x0 - x1) < 5
                    and row[2] - row[0] > 1.4 * (x1 - x0)
                    for row in (blocks[index - 1], blocks[index + 1])
                )
                and re.fullmatch(
                    r"[A-ZÀ-Þ][\w'’\-]{1,35} (?:[A-Z]\. ){1,3}[A-ZÀ-Þ][\w'’\-]{1,40}",
                    text.strip(),
                )
                and looks_like_affiliation(blocks[index + 1][4])
            )
            or (
                0 < index < len(blocks) - 1
                and page.number == 0
                and top < height * 0.35
                and 0 < bottom - top <= 0.025 * height
                and 0 < top - blocks[index - 1][3] <= 0.07 * height
                and abs(blocks[index - 1][0] + blocks[index - 1][2] - x0 - x1) <= 4
                and blocks[index - 1][2] - blocks[index - 1][0] > 1.4 * (x1 - x0)
                and 0 <= blocks[index + 1][1] - bottom <= 0.07 * height
                and re.search(
                    r"\b(?:translation of|translated (?:by|from)|originally published)\b",
                    blocks[index + 1][4][:160],
                    re.I,
                )
                and 2 <= len(text.split()) <= 5
                and all(
                    _STRICT_BYLINE_NAME_TOKEN_RE.fullmatch(word)
                    for word in _byline_classification_text(text).split()
                )
            )
            or (
                index + 1 < len(blocks)
                and -2 <= blocks[index + 1][1] - bottom <= 0.04 * height
                and looks_like_affiliation(blocks[index + 1][4])
                and (
                    _initialled_author_row(text)
                    or " ".join(text.split()) in correspondents
                )
            )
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


def _initialled_author_row(text):
    """Unnumbered personal names immediately above an institution."""
    names = re.split(
        r",\s*(?:and\s+)?|\s+and\s+", _byline_classification_text(text.strip())
    )
    return (
        2 <= len(names) <= 20
        and len(re.findall(r"\b[A-Z]\.", text)) >= 2
        and all(
            re.fullmatch(
                r"[A-Z][A-Za-z'’-]+\s+(?:[A-Z]\.\s*){0,3}"
                r"(?:(?:de|del|van|von|der)\s+){0,2}[A-Z][A-Za-z'’-]+",
                name,
            )
            for name in names
        )
    )


def email_byline_rows(blocks):
    """Match author/email pairs across a publisher's front-matter directory.

    Require several independent, aligned pairs. Two title-case words alone
    cannot distinguish a name from a section heading or an institution.
    """
    pairs = []
    for block, contacts in zip(blocks, blocks[1:]):
        people = block.get("lines", ())
        after = contacts.get("lines", ())
        if not (3 <= len(people) <= 32 and 1 <= len(after) <= 5):
            continue
        mail = after[-1]
        address = "".join(s["text"] for s in mail["spans"]).strip()
        # TeX often groups the local parts of several addresses in
        # braces. The number of accounts must match the physical names.
        grouped = re.fullmatch(r"\{\s*([\w+., -]+)\s*\}@[\w.-]+\.[a-zA-Z]{2,}", address)
        if not grouped or len(grouped[1].split(",")) != len(people):
            continue
        names = [
            _byline_classification_text("".join(s["text"] for s in row["spans"]))
            for row in people
        ]
        if not all(
            2 <= len(n.split()) <= 5
            and not looks_like_affiliation(n)
            and all(_STRICT_BYLINE_NAME_TOKEN_RE.fullmatch(w) for w in n.split())
            for n in names
        ):
            continue
        if (
            all(row.get("dir", (1, 0)) == (1, 0) for row in (*people, mail))
            and len({round(row["bbox"][0]) for row in people}) >= 2
            and 0 <= mail["bbox"][1] - max(row["bbox"][3] for row in people) <= 82
        ):
            for person in people:
                yield "publisher_identity", person["bbox"]
            yield "publisher_identity", mail["bbox"]
    for block in blocks:
        lines = block.get("lines", ())
        for i, (left, right) in enumerate(zip(lines, lines[1:])):
            if not left["spans"] or not right["spans"]:
                continue
            email = "".join(s.get("text", "") for s in right["spans"]).strip()
            if not re.fullmatch(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", email):
                continue
            name = " ".join(
                _byline_classification_text(
                    "".join(s.get("text", "") for s in left["spans"])
                ).split()
            )
            words = name.split()
            if (
                not 2 <= len(words) <= 7
                or not all(_STRICT_BYLINE_NAME_TOKEN_RE.fullmatch(w) for w in words)
                or looks_like_affiliation(name)
            ):
                continue
            a, b = left["spans"][0], right["spans"][0]
            size = a.get("size", 0)
            if (
                not size
                or not a.get("origin")
                or not b.get("origin")
                or any(row.get("dir", (1, 0)) != (1, 0) for row in (left, right))
                or right["bbox"][0] < left["bbox"][2] + size
                or abs(a["origin"][1] - b["origin"][1]) > 0.25 * size
            ):
                continue
            pairs.append((left, right, lines[i + 2 :], size))
    for left, right, following, size in pairs:
        if not any(
            other is not left
            and abs(other["bbox"][0] - left["bbox"][0]) < size
            and abs(mail["bbox"][2] - right["bbox"][2]) < size
            and abs(other["bbox"][1] - left["bbox"][1]) > 0.8 * size
            for other, mail, _, _ in pairs
        ):
            continue
        yield "publisher_identity", left["bbox"]
        yield "publisher_identity", right["bbox"]
        address = []
        for line in following:
            if (
                abs(line["bbox"][0] - left["bbox"][0]) > size
                or line.get("dir", (1, 0)) != (1, 0)
                or not line["spans"]
                or not all(
                    re.search("italic|oblique", span.get("font", ""), re.I)
                    for span in line["spans"]
                )
            ):
                break
            address.append(line)
        if 2 <= len(address) <= 6:
            text = " ".join(s.get("text", "") for row in address for s in row["spans"])
            if not re.search(r"[=<>@]|https?://", text) and (
                looks_like_affiliation(text)
                or re.search(r"\b(?:\d{4,6}|\d{2} \d{3})\b", text)
            ):
                yield "contact_affiliation", (
                    min(row["bbox"][0] for row in address),
                    address[0]["bbox"][1],
                    max(row["bbox"][2] for row in address),
                    address[-1]["bbox"][3],
                )


def institutional_byline_rows(blocks, page_height):
    """Pair bold author names with centered institution lines across columns."""
    names = []
    affiliations = []
    for block in blocks:
        for row in block.get("lines", ()):
            if not row.get("spans") or row.get("dir", (1, 0)) != (1, 0):
                continue
            x0, top, x1, bottom = row["bbox"]
            if not (0.06 * page_height < top < 0.57 * page_height):
                continue
            text = "".join(s.get("text", "") for s in row["spans"]).strip()
            if "@" in text or len(text) > 90:
                continue
            first = row["spans"][0]
            size = first.get("size", 0)
            if not size:
                continue
            if re.search(r"\b(?:University|College|Polytechnic|Institute)\b", text):
                affiliations.append((row["bbox"], size))
            elif (
                (first.get("flags", 0) & 16 or "bold" in first.get("font", "").lower())
                and 2 <= len(text.split()) <= 6
                and all(
                    _STRICT_BYLINE_NAME_TOKEN_RE.fullmatch(w)
                    for w in _byline_classification_text(text).split()
                )
            ):
                names.append((row["bbox"], size))
    pairs = []
    for box, size in names:
        matches = [
            address
            for address, em in affiliations
            if 0.62 * size <= em < 0.98 * size
            and -0.2 * size <= address[1] - box[3] <= size
            and abs(address[0] + address[2] - box[0] - box[2]) <= 1.6 * size
        ]
        if len(matches) == 1:
            pairs.append((box, matches[0], size))
    for name, address, size in pairs:
        if any(
            abs(other[1] - name[1]) < 0.25 * size
            and (other[2] + size < name[0] or name[2] + size < other[0])
            for other, _, _ in pairs
        ):
            yield "publisher_identity", name
            yield "centered_affiliation", address


def _centered_cover_metadata(blocks, page_height):
    """Keep bylines and DOI lines intact on sparse manuscript covers.

    A wrapped title can end in the same extracted block as the byline.
    Confirm the title/body size change, shared axis, publication row and
    terminal DOI before separating the physical rows.
    """
    rows = [line for b in blocks for line in b.get("lines", ())]
    if not 4 <= len(rows) <= 20 or page_height <= 0:
        return
    rows.sort(key=lambda row: row["bbox"][1])

    def contents(row):
        return "".join(s.get("text", "") for s in row.get("spans", ())).strip()

    def size(row):
        return max((s.get("size", 0) for s in row.get("spans", ())), default=0)

    pub, doi = rows[-2:]
    if not (
        re.fullmatch(r"DOI\s*:\s*10\.\d{4,9}/\S+", contents(doi), re.I)
        and re.fullmatch(
            r"[A-Z][A-Za-z.\s&-]{2,70}\d{1,4},\s*[A-Z]?\d{3,10}\s*"
            r"[–—-]\s*Published(?: online)?\s+\d{1,2}\s+[A-Za-z]+\s+\d{4}",
            contents(pub),
        )
        and doi["bbox"][3] <= 0.8 * page_height
    ):
        return
    x0, y0, x1, _ = pub["bbox"]
    em = size(pub)
    if em <= 0:
        return
    byline = []
    for row in reversed(rows[:-2]):
        if size(row) > 1.2 * em:
            break
        if (
            not 0.85 * em <= size(row) <= 1.15 * em
            or not 0.85 * em < y0 - row["bbox"][1] < 2.1 * em
        ):
            return
        y0 = row["bbox"][1]
        byline.append(row)
    if not (byline and len(byline) <= min(6, len(rows) - 3)):
        return
    names = " ".join(contents(row) for row in reversed(byline))
    if (
        not re.search(r"\b[A-Z]\.\s*[A-ZÀ-Þ]", names)
        or not re.search(r",|\band\b", names)
        or re.search(r"\d{3}|[;:]", names)
    ):
        return
    group = [*byline, pub, doi]
    if any(
        row.get("dir", (1, 0)) != (1, 0)
        or abs(sum(row["bbox"][::2]) - x0 - x1) > 0.8 * em
        for row in group
    ):
        return
    for row in [*byline, doi]:
        yield "publisher_identity", row["bbox"]
    yield "publication_dates", pub["bbox"]


def front_matter_rows(blocks, page_height):
    """Recover centered publication information from source line geometry.

    A small raised digit can otherwise set the font size for several
    addresses. Group each address with its own wrapped postal line, before
    italics, links and commas can split it into independent formula runs.
    """
    yield from _centered_cover_metadata(blocks, page_height)
    dates = []
    contact_tops = set()
    for block in blocks:
        members = block.get("lines", ())
        if len(members) != 1 or members[0]["bbox"][1] >= page_height * 0.4:
            continue
        row = members[0]
        contact = "".join(s.get("text", "") for s in row["spans"]).strip()
        # A row of separately marked e-mail addresses provides the same
        # lower boundary for numbered affiliations as a receipt date.
        if row.get("dir", (1, 0)) == (1, 0) and re.fullmatch(
            r"(?:[*†‡]\s*[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,20}\s*[,;]\s*){1,7}"
            r"[*†‡]\s*[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,20}",
            contact,
        ):
            contact_tops.add(row["bbox"][1])
            yield "publisher_identity", row["bbox"]
    # A single author needs different evidence from a comma-separated
    # byline. Check the raised number against the next institution line.
    for index, (current, following) in enumerate(zip(blocks, blocks[1:])):
        lines = current.get("lines", ())
        addresses = following.get("lines", ())
        if len(lines) == 1 and addresses and index + 2 < len(blocks):
            # A two-author byline can lack initials, raised digits or a
            # corresponding-author star. A named contact immediately after
            # the institution identifies one of the two names independently.
            row = lines[0]
            byline = "".join(s["text"] for s in row["spans"]).strip()
            people = byline.split(" and ")
            if len(people) == 2 and row["bbox"][1] < 0.4 * page_height:
                address = "".join(s["text"] for s in addresses[0]["spans"])
                contact = "".join(
                    span["text"]
                    for line in blocks[index + 2].get("lines", ())
                    for span in line["spans"]
                )
                if (
                    looks_like_affiliation(address)
                    and abs(row["bbox"][0] - addresses[0]["bbox"][0]) <= 2
                    and all(
                        re.fullmatch(
                            r"[A-ZÀ-Þ][\w’'-]+(?:\s+(?:van|von|de|der|del|da|di|la)){0,3}"
                            r"\s+[A-ZÀ-Þ][\w’'-]+",
                            person,
                        )
                        for person in people
                    )
                    and any(
                        re.match(
                            r"^Correspondence(?: to)?:\s+"
                            + re.escape(person)
                            + r"\s+\(\S+@\S+\)$",
                            contact,
                        )
                        for person in people
                    )
                ):
                    yield "publisher_identity", row["bbox"]
                    continue
        if len(lines) == 2 and addresses:
            # An ORCID badge can separate the name from a raised affiliation
            # number and correspondence marker, producing two PDF lines.
            a, b = lines
            suffix = "".join(s["text"] for s in b["spans"]).strip()
            if (
                a["spans"]
                and b["spans"]
                and re.fullmatch(r"\d{1,2}[¶*†‡]", suffix)
                and 0 <= b["bbox"][0] - a["bbox"][2] <= 1.8 * a["spans"][0]["size"]
                and b["bbox"][3] > a["bbox"][1]
            ):
                marker = dict(b["spans"][0], text=suffix[:-1])
                lines = [
                    {
                        "spans": [*a["spans"], marker],
                        "bbox": (
                            a["bbox"][0],
                            min(a["bbox"][1], b["bbox"][1]),
                            b["bbox"][2],
                            a["bbox"][3],
                        ),
                    }
                ]
        if len(lines) != 1 or not addresses:
            continue
        line, address = lines[0], addresses[0]
        spans = line.get("spans", ())
        if (
            spans
            and line["bbox"][1] < 0.4 * page_height
            and abs(line["bbox"][0] - address["bbox"][0]) < 1.5
            and 0 <= address["bbox"][1] - line["bbox"][3] < 2 * spans[0].get("size", 0)
        ):
            name = "".join(s["text"] for s in spans).strip()
            follow = "".join(s["text"] for s in address["spans"]).strip()
            if re.fullmatch(
                r"(?:[A-ZÀ-Þ][\w’'.-]+ ){1,4}[A-ZÀ-Þ][\w’'-]+(?:,\s*[A-Z]{2,10}){1,4}",
                name,
            ) and re.fullmatch(
                r"See end of (?:the )?article for authors?[’']s? affiliations?\.",
                follow,
                re.I,
            ):
                yield "publisher_identity", line["bbox"]
                continue
        if len(spans) < 2 or line["bbox"][1] > page_height * 0.40:
            continue
        first, mark = spans[0], spans[-1]
        label, size = mark["text"].strip(), first.get("size", 0)
        if label in {"*", "†", "‡"} and size:
            name = _byline_classification_text("".join(s["text"] for s in spans[:-1]))
            affiliation = "".join(s.get("text", "") for s in address["spans"]).strip()
            if (
                2 <= len(name.split()) <= 5
                and all(_STRICT_BYLINE_NAME_TOKEN_RE.fullmatch(w) for w in name.split())
                and not looks_like_affiliation(name)
                and looks_like_affiliation(affiliation)
                and -0.2 * size <= address["bbox"][1] - line["bbox"][3] < 2 * size
                and abs(address["bbox"][0] - line["bbox"][0]) < size
                and address["spans"]
                and 0 < address["spans"][0].get("size", 0) < size
            ):
                yield "publisher_identity", line["bbox"]
            continue
        if (
            not re.fullmatch(r"\d{1,2}", label)
            or not size
            or not 0 < mark.get("size", 0) < 0.86 * size
            or not first.get("origin")
            or not mark.get("origin")
            or not 0.12 * size < first["origin"][1] - mark["origin"][1] < size
            or not -0.2 * size <= address["bbox"][1] - line["bbox"][3] < 2 * size
            or (
                abs(address["bbox"][0] - line["bbox"][0]) > 1.5 * size
                and abs(
                    address["bbox"][0]
                    + address["bbox"][2]
                    - line["bbox"][0]
                    - line["bbox"][2]
                )
                > 1.5 * size
            )
        ):
            continue
        name = _byline_classification_text("".join(s["text"] for s in spans[:-1]))
        institution = "".join(s["text"] for s in address["spans"]).strip()
        if (
            2 <= len(name.split()) <= 6
            and all(_STRICT_BYLINE_NAME_TOKEN_RE.fullmatch(w) for w in name.split())
            and not looks_like_affiliation(name)
            and re.match(rf"{label}(?!\d)", institution)
            and looks_like_affiliation(institution)
        ):
            yield "publisher_identity", line["bbox"]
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
                r"\((?:Received\s+\d{1,2}\s+[A-Za-z]+\s+(?:19|20)\d{2};"
                r".{0,160}published(?: online)?\s+\d{1,2}\s+[A-Za-z]+\s+(?:19|20)\d{2}"
                r"(?:;\s*corrected\s+\d{1,2}\s+[A-Za-z]+\s+(?:19|20)\d{2})?"
                r"|Dated:\s+[A-Za-z]+\s+\d{1,2},\s+(?:19|20)\d{2})\)",
                text,
            ):
                dates.append(line["bbox"][1])
                if len(block.get("lines", ())) == 1 or (
                    line is block["lines"][-1]
                    and looks_like_affiliation(
                        " ".join(
                            span.get("text", "")
                            for other in block["lines"][:-1]
                            for span in other["spans"]
                        )
                    )
                ):
                    yield "publication_dates", line["bbox"]
    for block in blocks:
        lines = block.get("lines", ())
        # One centered block may contain three independent rows. Sending
        # the byline with the address changes both name order and font size.
        if (
            len(lines) == 3
            and lines[-1]["bbox"][1] in dates
            and lines[0]["bbox"][1] < page_height * 0.35
            and all(row.get("dir", (1, 0)) == (1, 0) for row in lines)
        ):
            name, address, date = (row["bbox"] for row in lines)
            names, institution = (
                "".join(s.get("text", "") for s in row["spans"]).strip()
                for row in lines[:2]
            )
            if (
                all(
                    abs(a[0] + a[2] - b[0] - b[2]) < 5
                    and -2 <= b[1] - a[3] < page_height * 0.02
                    for a, b in ((name, address), (address, date))
                )
                and len(re.findall(r"\b[A-Z]\.", names)) >= 2
                and looks_like_author_list(names)
                and looks_like_affiliation(institution)
            ):
                yield "publisher_identity", name
                yield "centered_affiliation", address
                continue
        if (
            len(lines) > 1
            and lines[-1]["bbox"][1] in dates
            and (
                any(
                    re.fullmatch(
                        r"AdvP[0-9A-Fa-f]{4,6}|CMTI\d+|NimbusRom\w*-ReguItal",
                        s.get("font", ""),
                    )
                    for row in lines[:-1]
                    for s in row["spans"]
                )
                or (
                    len(lines) >= 3
                    and all(
                        len(row.get("spans", ())) > 1
                        and row["spans"][0].get("text", "").strip() == str(index)
                        and looks_like_affiliation(
                            "".join(s.get("text", "") for s in row["spans"][1:])
                        )
                        for index, row in enumerate(lines[:-1], 1)
                    )
                )
            )
        ):
            # Some typesetters place the receipt date in the same PDF
            # block as several numbered, publisher-coded addresses.
            lines = lines[:-1]
        if not lines:
            continue
        above_date = any(
            0 <= top - lines[-1]["bbox"][3] < 0.04 * page_height for top in dates
        )
        above_contacts = len(lines) >= 2 and any(
            -1 <= top - lines[-1]["bbox"][3] < 0.02 * page_height
            for top in contact_tops
        )
        if not (above_date or above_contacts):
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
                re.search(
                    r"Italic|Oblique|^AdvP[0-9a-f]{4,6}$|^AdvOT[0-9a-f]{8}\.I$|^CMTI\d+$|^NimbusRom\w*-ReguItal$",
                    s.get("font", ""),
                    re.I,
                )
                for s in spans
            ):
                break
            rows[-1].append(line)
        else:
            if not above_date and len(rows) < 2:
                continue
            for row in rows:
                text = " ".join("".join(s["text"] for s in l["spans"]) for l in row)
                # Numbered academic addresses in the same italic block can
                # follow different postal conventions. One institution may
                # omit the postal code, others omit the space inside it.
                institution = (
                    above_date
                    and len(rows) >= 3
                    and re.match(
                        r"\d{1,2}(?:[A-Z][a-z]+ ){0,3}(?:Institute|University|Department|Center|Centre)\b",
                        text,
                    )
                    and re.search(r",\s+[A-Z][A-Za-z -]{2,38}$", text)
                )
                if (
                    (
                        not institution
                        and not re.search(
                            r"\b(?:\d{4,6}|[A-Z]\d[A-Z] ?\d[A-Z]\d)\b", text
                        )
                    )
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


def italic_address_lines(blocks, height):
    """Recognize a numbered stack of italic institutional and email rows."""
    for index, block in enumerate(blocks):
        lines = block.get("lines", ())
        if (
            not 3 <= len(lines) <= 30
            or not block.get("bbox")
            or block["bbox"][1] > 0.52 * height
        ):
            continue
        addresses = []
        left = block["bbox"][0]
        for line in lines:
            spans = line.get("spans", ())
            if (
                not spans
                or line.get("dir", (1, 0)) != (1, 0)
                or abs(line["bbox"][0] - left) > 2
            ):
                break
            if any(
                not re.search("Italic|Ital$", s.get("font", ""))
                for s in spans
                if s.get("text", "").strip()
            ):
                break
            value = "".join(s.get("text", "") for s in spans).strip()
            label = spans[0].get("text", "").strip()
            if re.fullmatch(r"\d{1,2}", label) and len(spans) > 1:
                if (
                    int(label) != len(addresses) + 1
                    or spans[0].get("size", 0) <= 0
                    or spans[0]["size"] > 0.88 * spans[1].get("size", 0)
                ):
                    break
                addresses.append([value, line["bbox"]])
            elif addresses and not re.match(r"\d", value):
                previous, box = addresses[-1]
                x, y, r, b = line["bbox"]
                if y < box[1] or y > box[3] + 4:
                    break
                addresses[-1] = [
                    previous + " " + value,
                    (min(x, box[0]), box[1], max(r, box[2]), b),
                ]
            else:
                break
        else:
            contact = re.compile(r"\d{1,2}\s*[\w.+-]+@[\w.-]+\.[A-Za-z]{2,16}")
            if len(addresses) < 3 or not contact.fullmatch(addresses[-1][0]):
                continue
            if (
                sum(
                    bool(
                        re.search(
                            r"\b(?:University|Institute|Laboratory|College)\b", text
                        )
                    )
                    for text, _ in addresses
                )
                < 2
            ):
                continue
            if any(
                not contact.fullmatch(text)
                and (
                    text.count(",") < 2
                    or not re.search(r"\d{4,6}\b", text)
                    or re.search(r"[=<>@]", text)
                )
                for text, _ in addresses
            ):
                continue
            for text, box in addresses:
                yield (
                    "publisher_identity"
                    if contact.fullmatch(text)
                    else "postal_affiliation"
                ), box
            if not index:
                continue
            preceding = blocks[index - 1].get("lines", ())
            if len(preceding) == 1 and "bbox" in preceding[0]:
                prev = preceding[0]
                author = "".join(
                    s.get("text", "") for s in prev.get("spans", ())
                ).strip()
                if (
                    abs(prev["bbox"][0] - left) < 2
                    and 0 < block["bbox"][1] - prev["bbox"][3] < 18
                    and re.fullmatch(
                        r"AND\s+[A-Z][A-Z-]+(?:\s+[A-Z][A-Z-]+){1,4}\s*\d+(?:,\d+)+",
                        author,
                    )
                ):
                    yield "publisher_identity", prev["bbox"]


def interval_table_headings(blocks):
    """Locate field headings above two or more timestamped observation rows."""
    timestamp = re.compile(
        r"(?:\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{4}[-/]\d{1,2}[-/]\d{1,2})"
        r",?\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s+[A-Z]{2,5})?"
    )

    def content(row):
        return unicodedata.normalize(
            "NFKC", "".join(s.get("text", "") for s in row.get("spans", ()))
        ).strip()

    for block, data in zip(blocks, blocks[1:]):
        lines = block.get("lines", ())
        if not 3 <= len(lines) <= 14 or not all(
            row.get("dir", (1, 0)) == (1, 0) and row.get("spans") for row in lines
        ):
            continue
        if not (
            re.fullmatch(r"Start(?: time| date)?", content(lines[0]), re.I)
            and re.fullmatch(r"End(?: time| date)?", content(lines[1]), re.I)
        ):
            continue
        em = lines[0]["spans"][0].get("size", 0)
        if not em or lines[1]["bbox"][0] - lines[0]["bbox"][0] < 6 * em:
            continue
        bottom = max(r["bbox"][3] for r in lines)
        dates = [
            r
            for r in data.get("lines", ())
            if timestamp.fullmatch(content(r)) and r.get("dir", (1, 0)) == (1, 0)
        ]
        if len(dates) < 4 or not 0 <= dates[0]["bbox"][1] - bottom < 2 * em:
            continue
        # Both date columns must be supported on the very same rows.
        columns = [
            [r["bbox"][1] for r in dates if abs(r["bbox"][0] - h["bbox"][0]) < 0.5 * em]
            for h in lines[:2]
        ]
        if (
            sum(
                any(abs(y - other) < 0.25 * em for other in columns[1])
                for y in columns[0]
            )
            < 2
        ):
            continue
        top = lines[0]["bbox"][1]
        heads = [r for r in lines if abs(r["bbox"][1] - top) < 0.25 * em]
        for h in heads:
            if not re.fullmatch(r"[A-Z][a-z]+(?: [a-z]+){0,3}", content(h)):
                continue
            x0, y0, x1, y1 = h["bbox"]
            rest = [
                r
                for r in lines
                if 0.85 * em < r["bbox"][1] - y0 < 1.55 * em
                and re.fullmatch(r"[a-z]{3,30}", content(r))
                and (
                    abs(r["bbox"][0] - x0) < 0.35 * em
                    or abs(r["bbox"][2] - x1) < 0.35 * em
                )
            ]
            if len(rest) == 1:
                a, _, c, d = rest[0]["bbox"]
                x0, x1, y1 = min(x0, a), max(x1, c), d
            yield "source_table_text", (x0, y0, x1, y1)


def coordinate_table_cells(blocks):
    """Find anatomical labels in an x/y/z table without moving coordinates.

    Require a hemisphere header and at least three aligned rows with an
    explicit side and three numbers. Each translated label stays in its
    own cell. A neighboring coordinate, test statistic or p-value is never
    part of the text region.
    """
    rows = []
    for block in blocks:
        for line in block.get("lines", ()):
            if not line.get("bbox") or line.get("dir", (1, 0)) != (1, 0):
                continue
            text = "".join(span.get("text", "") for span in line["spans"]).strip()
            if text:
                rows.append((text, line["bbox"]))
    for text, xyz in rows:
        if not re.fullmatch(r"x\s+y\s+z", text, re.I):
            continue
        em = xyz[3] - xyz[1]
        if em <= 0:
            continue
        sides = [
            r
            for v, r in rows
            if v in ("Sphere", "Hemisphere")
            and r[2] < xyz[0]
            and xyz[0] - r[2] < 3 * em
            and abs(r[1] - xyz[1]) < 0.25 * em
        ]
        if len(sides) != 1:
            continue
        side = sides[0]
        coords = [
            r
            for v, r in rows
            if abs(r[0] - xyz[0]) < 0.35 * em
            and r[1] > xyz[3]
            and re.fullmatch(r"[−-]?\d{1,3}(?:,?\s+[−-]?\d{1,3}){2}", v)
        ]
        evidence = sorted(
            r[1]
            for v, r in rows
            if v in ("L", "R")
            and abs(r[0] - side[0]) < 0.3 * em
            and any(abs(r[1] - c[1]) <= 0.35 * em for c in coords)
        )
        end = xyz[1]
        used = 0
        for y in evidence:
            if y - end > 7.5 * em:
                break
            end = y
            used += 1
        if used < 3:
            continue
        labels = sorted(
            [
                (r[1], v, r)
                for v, r in rows
                if xyz[1] - 1.6 * em <= r[1] <= end + 0.3 * em
                and r[2] < side[0] - 0.15 * em
                and side[0] - r[0] < 24 * em
                and re.fullmatch(r"[A-Za-z][A-Za-z /()-]{2,67}(?: \d+(?:-\d+)?)?", v)
                and re.search("[a-z]{2}", v)
            ],
            key=lambda q: q[0],
        )
        if not any(v in ("Brain", "Brain structure") for _, v, _ in labels[:3]):
            continue
        yield "source_table_text", side
        for name, rect in rows:
            if (
                name == "Maxima"
                and abs(xyz[0] - rect[0]) < 0.2 * em
                and 0.8 * em < xyz[1] - rect[1] < 2 * em
            ):
                yield "source_table_text", rect
        pos = 0
        while pos < len(labels):
            _, value, rect = labels[pos]
            pos += 1
            if pos < len(labels):
                _, word, nxt = labels[pos]
                if (
                    word[0].islower()
                    and abs(nxt[0] - rect[0]) < 0.2 * em
                    and 0.85 * em < nxt[1] - rect[1] < 1.4 * em
                    and not any(abs(nxt[1] - y) < 0.3 * em for y in evidence)
                ):
                    rect = (rect[0], rect[1], max(rect[2], nxt[2]), nxt[3])
                    pos += 1
            yield "source_table_text", rect


def description_table_cells(blocks):
    """Recover wrapped prose under an explicit description/definition heading.

    Each PDF block must correspond to a whole row. The shared left edges
    and first baselines prove which wrapped lines belong to which column.
    Never merge a row of numerical measurements into its description.
    """

    def text(row):
        return "".join(span["text"] for span in row["spans"]).strip()

    for index, block in enumerate(blocks):
        header = block.get("lines", ())
        if not 2 <= len(header) <= 6 or not all(
            row["spans"] and row.get("dir", (1, 0)) == (1, 0) for row in header
        ):
            continue
        labels = [text(row) for row in header]
        if not any(
            re.fullmatch(r"(?:Description|Definition|Interpretation)\*?", label, re.I)
            for label in labels
        ) or not all(
            re.fullmatch(r"[A-Za-z][A-Za-z /-]{1,32}\*?", label) for label in labels
        ):
            continue
        em = header[0]["spans"][0].get("size", 0)
        starts = [row["bbox"][0] for row in header]
        if (
            not em
            or any(x2 - x1 < 6 * em for x1, x2 in zip(starts, starts[1:]))
            or any(
                abs(row["bbox"][1] - header[0]["bbox"][1]) > 0.4 * em for row in header
            )
        ):
            continue
        accepted = []
        previous = max(row["bbox"][3] for row in header)
        for candidate in blocks[index + 1 : index + 81]:
            row = candidate.get("lines", ())
            if not row or not -0.2 * em <= row[0]["bbox"][1] - previous <= 2 * em:
                break
            groups = [[] for _ in header]
            for line in row:
                x, top, right, bottom = line["bbox"]
                col = min(range(len(starts)), key=lambda i: abs(starts[i] - x))
                if (
                    abs(starts[col] - x) > 0.55 * em
                    or line.get("dir", (1, 0)) != (1, 0)
                    or not line["spans"]
                    or not re.search(r"[a-z]{2,}", text(line))
                    or (col + 1 < len(starts) and right > starts[col + 1] - 0.1 * em)
                    or abs(line["spans"][0].get("size", 0) - em) > 0.18 * em
                ):
                    break
                groups[col].append(line)
            if (
                sum(map(len, groups)) != len(row)
                or not all(groups)
                or any(
                    abs(group[0]["bbox"][1] - row[0]["bbox"][1]) > 0.35 * em
                    for group in groups
                )
                or sum(len(text(line).split()) for line in row) < 7
            ):
                break
            previous = max(line["bbox"][3] for line in row)
            accepted.append(groups)
        if len(accepted) < 2:
            continue
        for row in header:
            yield "source_table_text", row["bbox"]
        for groups in accepted:
            for group in groups:
                yield "source_table_text", (
                    min(r["bbox"][0] for r in group),
                    min(r["bbox"][1] for r in group),
                    max(r["bbox"][2] for r in group),
                    max(r["bbox"][3] for r in group),
                )


def is_metric_table_caption(text: str) -> bool:
    title = re.fullmatch(
        r"([A-Z][A-Za-z -]{5,160})\s*\(\s*Å(?:\s*[23²³]|\s*,\s*[º°])?\s*\)",
        text.strip(),
    )
    return bool(
        title
        and re.search(
            r"\b(?:coordinates?|parameters?|geometry|distances?|angles?)\b",
            title[1],
            re.I,
        )
    )


def site_name_cells(texts, paragraphs) -> set[int]:
    """Preserve original site names in an inventory of measured places."""
    cells = [
        (i, text.strip(), p)
        for i, (text, p) in enumerate(zip(texts, paragraphs))
        if p.region_kind == "table_cell"
    ]
    result = set()
    for index, heading, column in cells:
        if not re.fullmatch(
            r"(?:research object|property name|site name|study site)s?", heading, re.I
        ):
            continue
        headers = [
            label
            for _, label, row in cells
            if abs(row.y0 - column.y0) < column.size * 0.55
        ]
        if not (
            any(re.match(r"Area\s*\(", s, re.I) for s in headers)
            and any(re.search(r"\b(?:type|class|category)\b", s, re.I) for s in headers)
        ):
            continue
        proper = []
        for i, name, row in cells:
            if (
                i <= index
                or row.y0 >= column.y0
                or abs(row.x0 - column.x0) > column.size * 0.5
            ):
                continue
            if proper and paragraphs[proper[-1]].y0 - row.y0 > 3.5 * column.size:
                break
            if (
                re.fullmatch(r"[A-ZÀ-Þ][\w’'. -]{1,52}", name)
                and len(name.split()) <= 6
            ):
                proper.append(i)
            elif (
                proper
                and i == proper[-1] + 1
                and re.search(r"\b(?:former|original|and|of)$", texts[i - 1].strip())
                and re.fullmatch(r"[a-z]{2,25}", name)
            ):
                proper.append(i)
            else:
                break
        if len(proper) >= 6:
            result.update(proper)
    return result


def scientific_name_cells(texts, paragraphs) -> set[int]:
    """Protect binomials only beneath an explicit scientific-name heading."""
    cells = [
        (i, text.strip(), p)
        for i, (text, p) in enumerate(zip(texts, paragraphs))
        if p.region_kind == "table_cell"
    ]
    result = set()
    for index, heading, column in cells:
        if not re.fullmatch(r"(?:Scientific|Latin|Binomial) names?", heading, re.I):
            continue
        if not any(
            abs(row.y0 - column.y0) < column.size * 0.5
            and re.fullmatch(r"(?:Common|English|Vernacular) names?", label, re.I)
            for _, label, row in cells
        ):
            continue
        names = []
        for i, name, row in cells:
            if (
                i <= index
                or row.y0 >= column.y0
                or abs(row.x0 - column.x0) > column.size
            ):
                continue
            if not re.fullmatch(r"[A-Z][a-z]{2,34} [A-Za-z][a-z-]{2,35}", name):
                break
            names.append(i)
        if len(names) >= 3:
            result.update(names)
    return result


def regression_term_cells(texts, paragraphs) -> set[int]:
    """Protect function calls in one confirmed predictor column."""
    cells = {
        i: t.strip()
        for i, (t, p) in enumerate(zip(texts, paragraphs))
        if p.region_kind == "table_cell"
    }
    result = set()
    for i, label in cells.items():
        if not re.fullmatch(r"(?:Variable|Predictor|Covariate|Term)s?", label, re.I):
            continue
        head = paragraphs[i]
        if not any(
            j != i
            and abs(paragraphs[j].y0 - head.y0) < 0.4 * head.size
            and re.fullmatch(
                r"(?:p[- ]?value|estimate|coefficients?|(?:95%\s*)?confidence intervals?)",
                s,
                re.I,
            )
            for j, s in cells.items()
        ):
            continue
        column = {
            j: s
            for j, s in cells.items()
            if j > i
            and paragraphs[j].y0 < head.y0
            and abs(paragraphs[j].x0 - head.x0) < 0.35 * head.size
        }
        groups = {}
        for j, entry in column.items():
            term = re.fullmatch(
                r"([A-Za-z]{1,12})\(([a-zA-Z][a-zA-Z0-9_.]{1,35})\)", entry
            )
            if term:
                groups.setdefault(term[2], []).append((j, term[1]))
        for token, calls in groups.items():
            if token in column.values() and len({func for _, func in calls}) >= 2:
                result.update(j for j, _ in calls)
    return result


def benchmark_identifiers(texts, paragraphs, formulas) -> set[int]:
    """Preserve metric codes, translation directions and system identifiers."""
    cells = {
        i: t.strip()
        for i, (t, p) in enumerate(zip(texts, paragraphs))
        if p.region_kind == "table_cell"
    }
    language = re.compile(r"([a-z]?[A-Z]{2,8}) ([A-Z][a-z][A-Z][a-z])")
    pairs = {i: m.groups() for i, t in cells.items() if (m := language.fullmatch(t))}
    result = set()
    for i, value in cells.items():
        # Repeated comparisons against a shared baseline can label a
        # second header row under the names of evaluated systems.
        if not re.fullmatch(r"([A-Z]{2,8})(?:\s+\1\s+vs\.?\s+[A-Z]\.){3,10}", value):
            continue
        row = paragraphs[i]
        names = [
            j
            for j, name in cells.items()
            if j < i
            and 0.75 * row.size < paragraphs[j].y0 - row.y0 < 2.3 * row.size
            and row.x0 <= paragraphs[j].x0 < paragraphs[j].x1 <= row.x1 + row.size
            and re.fullmatch(r"[a-z]?[A-Z][\w.-]{2,29}", name)
        ]
        if len(names) >= 3 and any(re.search(r"[a-z][A-Z]", cells[j]) for j in names):
            result.update(names)
            result.add(i)
    if len(pairs) >= 3 and len({p[1] for p in pairs.values()}) >= 2:
        result.update(pairs)
        result.update(
            i for i, t in cells.items() if re.fullmatch(r"[a-z][A-Z]{2,8}", t)
        )
    for index, heading in cells.items():
        if heading != "System":
            continue
        head = paragraphs[index]
        metrics = []
        for i, value in cells.items():
            if i <= index or abs(paragraphs[i].y0 - head.y0) > 0.25 * head.size:
                continue
            if not re.fullmatch(
                r"(?:[a-z]?[A-Z]{2,8}(?: [A-Z]{2,8})?\{v\d+\}\s*)+", value
            ):
                continue
            ids = re.findall(r"\{v(\d+)\}", value)
            if all(
                int(n) < len(formulas) and formulas[int(n)] in {"↑", "↓"} for n in ids
            ):
                metrics.append(i)
        if len(metrics) < 2:
            continue
        result.update(metrics)
        for i, value in cells.items():
            if (
                i <= index
                or abs(paragraphs[i].x0 - head.x0) > head.size
                or i + 1 >= len(texts)
            ):
                continue
            adjacent = re.fullmatch(r"\{v(\d+)\}", texts[i + 1].strip())
            if (
                adjacent
                and int(adjacent[1]) < len(formulas)
                and len(re.findall(r"\d", formulas[int(adjacent[1])])) >= 5
                and abs(paragraphs[i + 1].y0 - paragraphs[i].y0) < 0.5 * head.size
                and re.fullmatch(r"[a-z]?[A-Z][\w.-]*(?: [A-Z][\w.-]*)?", value)
            ):
                result.add(i)
    return result


def table_api_cells(texts, paragraphs) -> set[int]:
    """Recognize a method inventory with package-qualified function calls."""
    cells = {
        i: t.strip()
        for i, (t, p) in enumerate(zip(texts, paragraphs))
        if p.region_kind == "table_cell"
    }
    namespace = re.compile(r"[A-Za-z][\w.]*::[A-Za-z][\w.]*")
    calls = [i for i, t in cells.items() if namespace.fullmatch(t)]
    headings = [
        i
        for i, t in cells.items()
        if re.search(r"\b(?:functions?|methods?)\b", t, re.I)
        and re.search(r"\bclass(?:es)?\b", t, re.I)
    ]
    if len(calls) < 2 or not headings:
        return set()
    first, last = min(headings), max(calls)
    literals = set()
    for i, value in cells.items():
        if not first < i <= last:
            continue
        code = re.sub(r'^["“][A-Za-z0-9._]+["”]\s+', "", value)
        if (
            namespace.fullmatch(value)
            or re.fullmatch(r"[a-z]{1,5}[A-Z]{2,8}", value)
            or re.fullmatch(r"[A-Za-z][\w.]*(?:,\s*[A-Za-z][\w.]*){2,},?", code)
            or (
                re.fullmatch(r"[a-z]{2,20}", value)
                and cells.get(i - 1, "").endswith(",")
            )
        ):
            literals.add(i)
    return literals


def instrument_model_cells(texts, paragraphs) -> set[int]:
    """Preserve a trade name plus model number next to its equipment label."""
    instruments = [
        p
        for t, p in zip(texts, paragraphs)
        if p.region_kind == "table_cell"
        and re.fullmatch(
            r"(?:diffractometer|spectrometer|microscope|detector|instrument|"
            r"analy[sz]er|camera)(?: model)?[:.]?",
            t.strip(),
            re.I,
        )
    ]
    if not instruments:
        return set()
    keep = set()
    for i, (text, p) in enumerate(zip(texts, paragraphs)):
        if p.region_kind != "table_cell" or not re.fullmatch(
            r"[A-Z][A-Za-z-]{2,32}\s+(?=[A-Z0-9-]*[0-9-])"
            r"[A-Z0-9][A-Z0-9-]{1,20}(?:\s+[A-Z0-9-]{2,20}){0,3}",
            text.strip(),
        ):
            continue
        for label in instruments:
            same_row = label.x1 < p.x0 and abs(label.y0 - p.y0) < 0.3 * p.size
            next_line = (
                0.8 * p.size < p.y0 - label.y0 < 1.6 * p.size
                and abs(label.x0 - p.x0) < 1.5 * p.size
            )
            if same_row or next_line:
                keep.add(i)
                break
    return keep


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


def author_directory_rows(blocks):
    """Keep wrapped identifiers and e-mails beside their static badges.

    Addresses can run together with the next name if they are typeset as
    prose. Require a directory heading, hanging entries, and either at
    least two ORCIDs or an ORCID accompanied by e-mail in the same block.
    """
    headings = []
    identifiers = []
    for block in blocks:
        lines = block.get("lines", ())
        if not lines or "bbox" not in block:
            continue
        text = "\n".join(
            "".join(s.get("text", "") for s in row.get("spans", ())).strip()
            for row in lines
        )
        x0, top, x1, bottom = block["bbox"]
        if (
            len(lines) == 2
            and len(lines[0].get("spans", ())) == 1
            and re.fullmatch(
                r"[A-Z][A-Za-z &.\-]{8,100} (?:Team|Collaboration|Consortium)",
                text.split("\n")[0],
            )
            and re.search(r"\b\d{4,6}\b", text.split("\n")[1])
            and text.split("\n")[1].count(",") >= 2
            and all(tuple(l.get("dir", (1, 0))) == (1, 0) for l in lines)
        ):
            first, second = (l["bbox"] for l in lines)
            if (
                abs(first[0] + first[2] - second[0] - second[2]) < 3
                and -1 < second[1] - first[3] < 6
            ):
                yield "publisher_identity", first
                yield "source_affiliation", second
                continue
        if re.fullmatch(r"ORCID\s*iDs?", text, re.I):
            identifiers.append((x0, bottom))
            continue
        if (
            3 <= len(lines) <= 8
            and re.fullmatch(
                r"e-?mail\s*:\s*[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}",
                text.split("\n")[-1],
                re.I,
            )
            and re.search(r"\b(University|Institute|Department|School|College)\b", text)
            and all(tuple(l.get("dir", (1, 0))) == (1, 0) for l in lines)
        ):
            # A short end of an affiliation and a mail link can appear
            # in separate runs beside a fixed vector icon. The preceding
            # full-width rows may reflow independently of this last row.
            address, mail = lines[-2]["bbox"], lines[-1]["bbox"]
            em = mail[3] - mail[1]
            if (
                abs(address[1] - mail[1]) < 0.2 * em
                and 0.7 * em < mail[0] - address[2] < 2.7 * em
                and all(row["bbox"][3] < mail[1] + 0.12 * em for row in lines[:-2])
                and _short_postal_suffix(text.split("\n")[-2])
            ):
                yield "source_affiliation", (
                    x0,
                    top,
                    x1,
                    max(row["bbox"][3] for row in lines[:-2]),
                )
                yield "publisher_identity", (
                    address[0],
                    min(address[1], mail[1]),
                    mail[2],
                    bottom,
                )
                continue
        if (
            len(lines) == 2
            and any(abs(x0 - x) < 3 and 0 < top - y < 28 for x, y in identifiers)
            and _ORCID.fullmatch(text.split("\n")[-1].rstrip("/"))
            and re.fullmatch(
                r"(?:[A-ZÀ-Þ][\w’'.-]* ){1,5}[A-ZÀ-Þ][\w’'-]+", text.split("\n")[0]
            )
            and all(tuple(l.get("dir", (1, 0))) == (1, 0) for l in lines)
            and abs(lines[0]["bbox"][1] - lines[1]["bbox"][1]) < 2
            and 2 < lines[1]["bbox"][0] - lines[0]["bbox"][2] < 26
        ):
            # The space between the two physical runs contains the badge.
            # Re-encoding the name and URL with a normal space covers it.
            yield "publisher_identity", block["bbox"]
            continue
        if re.fullmatch(r"(?:Corresponding )?Authors?", text, re.I):
            headings.append((x0, bottom))
            continue
        if len(lines) < 3 or not any(
            0 <= x0 - x < 24 and -1 <= top - y < 18 for x, y in headings
        ):
            continue
        codes = _ORCID.findall(re.sub(r"\s+", "", text))
        if (
            codes
            and (len(codes) >= 2 or "@" in text)
            and len(re.findall(r"[−–—-]\s*[A-Z]", text)) >= 2
            and all(row.get("dir", (1, 0)) == (1, 0) for row in lines)
            and any(3 < row["bbox"][0] - x0 < 18 for row in lines)
        ):
            yield "publisher_identity", (x0, top, x1, bottom)


def _short_postal_suffix(text):
    return bool(re.fullmatch(r"[A-ZÀ-Þ][\w ,.'’\-]{2,28}\.", text) and "," in text)


def orcid_list_chars(page: LTPage) -> set[LTChar]:
    """Keep author names, accent glyphs and identifier URLs with their icons.

    Require repeated short author/URL rows or one under an aligned ORCID
    heading. A link mentioned in an ordinary sentence must remain translatable.
    """
    rows = []
    lines = _lines([item for item in page if isinstance(item, LTChar)])
    tagged = []
    for index, line in enumerate(lines):
        text = _spaced_text(line)
        match = _ORCID.search(text)
        if match is None:
            continue
        prefix, suffix = text[: match.start()].strip(), text[match.end() :].strip()
        if len(prefix) > 75 or suffix or re.search(r"[,;:!?]", prefix):
            continue
        if len(prefix.split()) > 7:
            continue
        rows.append(line)
        if index and prefix:
            heading = lines[index - 1]
            size = median(ch.size for ch in line)
            # Some subset fonts encode the spaces as tiny positioning
            # advances. Infer boundaries only inside this tagged name row.
            name = _byline_classification_text(prefix)
            if re.fullmatch(r"[A-Z][a-z]+[A-Z]{0,3}(?:[A-Z][a-z]+){1,4}", name):
                name = re.sub(r"(?<!^)(?=[A-Z])", " ", name)
            if (
                re.fullmatch(r"ORCID\s*iDs?", _spaced_text(heading), re.I)
                and 2 <= len(name.split()) <= 6
                and abs(heading[0].x0 - line[0].x0) < size
                and 0.7 * size < heading[0].y0 - line[0].y0 < 4 * size
                and all(
                    _STRICT_BYLINE_NAME_TOKEN_RE.fullmatch(word)
                    or re.fullmatch(r"[A-Z]", word)
                    for word in name.split()
                )
            ):
                tagged.extend(heading + line)
    if len(rows) < 2:
        return set(tagged)
    return set(tagged).union(*rows)
