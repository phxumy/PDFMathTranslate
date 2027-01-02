"""Find exact work-title spans in numbered and unnumbered bibliographies."""

from __future__ import annotations

import re

from pdf2zh.line_breaking import iter_protected_literals

_NUMBER = re.compile(r"^\s*(?:\[\s*[Ss]?\d{1,4}\s*\]|\d{1,4}[.)])\s*")
_YEAR = r"(?:18|19|20)\d\d[a-z]?"
_PERSON = re.compile(
    r"(?:(?:[Vv]an|[Vv]on|v|[Dd]e|del|der|den|la|da|di|dos|du|le)\s+){0,3}"
    r"(?:[dD]['’])?[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿĀ-ž'’\-]{1,48}"
    r"(?:\s+[A-ZÀ-ÖØ-Þ][a-zÀ-öø-ÿ'’\-]{1,35}){0,2}\s+"
    r"(?:[A-Z](?:[ -]?[A-Z]){0,4}|[A-Z]d[eal]?[A-Z])(?: Jr| Sr)?"
)
_LINK = r"(?:\[\[PDF2ZH_FLOW_\d+\]\]|https?://\S+|doi:\s*10\.\d{4,9}/\S+)"
_LOCATOR = re.compile(
    rf"\s+(?:doi:\s*)?{_LINK}\.?"
    r"(?:\s+(?=[a-z\d.-]*\d)[a-z\d-]+(?:\.[a-z\d-]+){1,8}\.?)?"
    r"(?:\s+In press\.?)?$",
    re.I,
)
_PUBMED = re.compile(
    r"\s+(?:PubMed )?PMID:\s*\d{4,12}(?:;\s*(?:PubMed Central )?PMCID:\s*PMC\d{4,12})?\.?$",
    re.I,
)
_PAGES = r"[a-zA-Z]?\d{1,9}(?:\s*[-–−]\s*[a-zA-Z]?\d{1,9})?"
_JOURNAL = re.compile(
    rf"(?P<name>[A-Za-zÀ-ÖØ-öø-ÿ&'’(),:\- ]{{2,110}}?)\.?\s+"
    rf"(?:(?P<year>{_YEAR})\s*[;,]\s*)?\d{{1,5}}(?:\s*\([sS]?\d{{1,4}}(?:[-–n]\d{{1,4}})?\))?\s*:\s*{_PAGES}\.?"
)

_PAREN_DATE = re.compile(rf"\s+\({_YEAR}\)\.\s+")
_BOXED_DATE = re.compile(
    rf"\s+\({_YEAR}(?:,\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
    r"[a-z]*(?:\s+\d{1,2})?)?\)\.\s+"
)
_ISBN = re.compile(r"\bISBN:\s*[\dX-]{10,20}")
_GIVEN_INITIAL = re.compile(
    r"^(?:[A-ZÀ-Þ]\.\s*(?:-?[A-Z]\.?\s*){0,3}|[A-Z]\s+)"
    r"(?:(?:van|von|de|del|der)\s+){0,2}[A-ZÀ-Þ][a-zA-ZÀ-ÖØ-öø-ÿ'’\-]{1,55}"
)


def is_titleless_numbered_column(text: str) -> bool:
    """Require a full consecutive list of initialled bylines and journal data."""
    text = " ".join(text.split())
    if not re.match(r"^\d{1,3}\s+[A-Z]\.", text) or not text.endswith("."):
        return False
    marker = re.compile(r"(?:(?<=\.\s)|^)(\d{1,3})\s+(?=[A-Z]\.)")
    entries = list(marker.finditer(text))
    if len(entries) < 3:
        return False
    for n, m in enumerate(entries):
        if int(m[1]) != int(entries[0][1]) + n:
            return False
        end = entries[n + 1].start() if n + 1 < len(entries) else len(text)
        body = text[m.end() : end].strip()
        date = re.search(
            rf",\s*{_YEAR},\s*\d{{1,4}},\s*[a-zA-Z]{{0,5}}\d{{1,10}}"
            r"(?:\s*[-–−]\s*[A-Za-z]?\d{1,10})?\.$",
            body,
        )
        if not date:
            return False
        fields = body[: date.start()].split(", ")
        if len(fields) >= 3 and fields[-1] in {"Int. Ed.", "Int. Ed. Engl."}:
            fields[-2:] = [fields[-2] + " " + fields[-1]]
        if len(fields) < 2:
            return False
        journal = fields.pop()
        if not re.fullmatch(r"[A-Z][\w .:&-]{1,74}", journal) or re.search(
            r"\b[a-z]{3,}\b", journal
        ):
            return False
        for name in re.split(r",\s+|\s+and\s+", ", ".join(fields)):
            if not re.fullmatch(
                r"[A-ZÀ-Þ]\.\s*(?:-?\s*[A-Za-zÀ-Þ]\.\s*){0,5}"
                r"(?:(?:de|van|von|der)\s+){0,3}"
                r"[A-ZÀ-Þ][\w’'´¨\ue09a\ue09b\ue09d\ue103\ue104-]+"
                r"(?:\s+(?:(?:da|de|van|von|der)\s+)?[A-ZÀ-Þ][\w’'-]+){0,3}",
                name,
            ):
                return False
    return True


def hanging_author_date_rows(blocks):
    """Recognize dated records with a shared margin and hanging indent.

    The block, rather than the presence of a DOI, determines where a
    reference ends. This also separates a dated workshop or report without
    a locator from the next journal article.
    """
    candidates = []
    for block in blocks:
        rows = block.get("lines", ())
        if (
            len(rows) < 2
            or not rows[0]["spans"]
            or any(tuple(row.get("dir", (1, 0))) != (1, 0) for row in rows)
        ):
            continue
        text = " ".join(
            "".join(s.get("text", "") for s in row["spans"]) for row in rows
        ).strip()
        if "bbox" in block and is_titleless_numbered_column(text):
            yield "publisher_identity", block["bbox"]
            continue
        size = rows[0]["spans"][0].get("size", 0)
        left = rows[0]["bbox"][0]
        # A justified row can be divided into several pieces by a font
        # change or a wide interword gap. Look for the next baseline.
        continuation = next(
            (
                row
                for row in rows[1:]
                if 0.7 * size < row["bbox"][1] - rows[0]["bbox"][1] < 2 * size
            ),
            None,
        )
        if not size or not continuation:
            continue
        if len(text) > 2200 or _NUMBER.match(text):
            continue
        date = _BOXED_DATE.search(text)
        byline = text[: date.start()] if date else text
        initials_only = bool(re.fullmatch(r"(?:[A-Z]\.\s*){1,4}", byline))
        if not 0.72 * size < continuation["bbox"][0] - left < 2.05 * size:
            if not initials_only or abs(continuation["bbox"][0] - left) > 0.25 * size:
                continue
        initials = re.findall(r",\s+(?:[A-Z]\.\s*)+", byline)
        continued = not date and len(initials) >= 5 and byline.endswith(",")
        if not continued and not (
            date
            and (
                initials
                or initials_only
                or re.fullmatch(r"[A-Z][\w'’-]+,\s+[A-Z][a-z]+\.", byline)
                or re.fullmatch(
                    r"[A-Z][\w -]{2,75}(?:Team|Group|Office|Consortium)\.", byline
                )
            )
        ):
            continue
        link = bool(re.search(r"https?\s*:\s*//|doi:\s*10\.", text, re.I))
        bounds = (
            min(row["bbox"][0] for row in rows),
            rows[0]["bbox"][1],
            max(row["bbox"][2] for row in rows),
            rows[-1]["bbox"][3],
        )
        candidates.append((left, size, bounds, link, continued, initials_only))
    for left, size, bounds, link, continued, initials_only in candidates:
        peers = [
            r
            for r in candidates
            if abs(r[1] - size) < 0.12 * size
            and (
                abs(r[0] - left) < 0.33 * size
                or (initials_only and 0.72 * size < left - r[0] < 2.05 * size)
            )
        ]
        if len(peers) >= 2 and sum(p[3] for p in peers) >= 2:
            yield ("publisher_identity" if continued else "dated_reference"), bounds


def boxed_date_title(text: str):
    """Select only the cited work from a geometrically certified record."""
    date = _BOXED_DATE.search(text)
    if not date or len(_BOXED_DATE.findall(text)) != 1:
        return None
    start = date.end()
    body = text[start:]
    link = re.search(r"\s+(?:https?\s*:\s*//|doi:\s*10\.|\[\[PDF2ZH_FLOW_)", body, re.I)
    if link:
        body = body[: link.start()]
    body = body.rstrip()
    for stop in re.finditer(r"[.?!]\s+", body):
        tail = body[stop.end() :]
        if (
            re.search(
                r"^(?:In |U\.S\. |École |Office of )|"
                r"\b(?:Workshop|Conference|Symposium|Foundation|University|Laboratory|Press|"
                r"Institute|Review|Publisher|Books|Journal|Sons|Zenodo|Springer|Wiley)\b",
                tail,
            )
            or re.fullmatch(
                rf"(?:[A-ZÀ-Þ][\w &’.,:()/-]{{1,148}},\s+)?"
                rf"(?:\d+(?:\([\w -]+\))?,\s+)?{_PAGES}\.",
                tail,
            )
            or (link and re.fullmatch(r"[A-Z][A-Za-z &’\-]{3,80}\.", tail))
        ):
            if re.search(r"[A-Za-zÀ-öø-ÿ]{3,}", body[: stop.start()]):
                return start, start + stop.start()
    if link and body.endswith((".", "?", "!")) and len(body) > 3:
        return start, start + len(body) - 1
    return None


def split_terminal_column(text: str, formulas):
    """Find a continued citation and a single following bracketed label.

    A balanced final page can contain just the end of one paper, a second
    complete byline, and the start of its title in the other column. Require
    a full journal/volume/page/year tail and multiple personal initials.
    """
    # Continuations are translated before normal paragraph planning.
    # A completed title is now an opaque marker, not two more references.
    flow = re.compile(r"\[\[PDF2ZH_FLOW_\d+\]\]")
    if len(text) > 2500 or text.startswith("[") or flow.sub("", text).count("[") != 1:
        return []
    marker = re.search(r"\[(\d{1,3})\]\s+(?=[A-Z]\.)", text)
    if not marker or int(marker[1]) < 2:
        return []
    final_author = re.compile(
        r",\s+and\s+(?:[A-Z]\.\s*){1,4}(?:(?:de|van|von)\s+)*" r"[A-ZÀ-Þ][\w’'-]+,\s*"
    )
    journal = re.compile(
        rf",\s+[A-Z][\w.& -]{{2,60}}\s+(?P<volume>\d{{1,4}}|\{{v\d+\}}),\s*"
        rf"{_PAGES}\s+\({_YEAR}\)\.\s*$"
    )
    records = []
    for start, stop, offset in (
        (0, marker.start(), 0),
        (marker.start(), len(text), marker.end()),
    ):
        part = text[offset:stop]
        author = final_author.search(part)
        if start and not author:
            return []
        if author:
            if len(re.findall(r"\b[A-Z]\.\s+[A-Z]", part[: author.end()])) < 2:
                return []
            left = offset + author.end()
        else:
            if re.match(r"\s*[A-Z]\.", part):
                return []
            left = offset
        if start and author and not part[author.end() :].strip():
            records.append((start, stop, stop))
            continue
        tail = journal.search(part)
        if not tail:
            return []
        volume = tail["volume"]
        if volume.startswith("{"):
            idx = int(volume[2:-1])
            if idx >= len(formulas) or not re.fullmatch(r"\d{1,4}", formulas[idx]):
                return []
        right = offset + tail.start()
        title = text[left:right]
        if flow.fullmatch(title):
            records.append((start, stop, stop))
            continue
        if len(title.split()) < 3 or re.search(r"[;]|\.\s+[A-Z]\.", title):
            return []
        records.append((start, left, right))
    return records


def align_reviewed_work(sources, targets, paragraphs, formulas, reviewed):
    """Reuse a reviewed book's translated title only when independently delimited.

    A book review can repeat the very same title as a standalone italic
    run, a possessive plus a translated short title, and an editor-volume
    reference. Do not touch any other work or infer a name from a surname
    alone. The mapping lives for the lifetime of one source document.
    """
    for source, target, paragraph in zip(sources, targets, paragraphs, strict=True):
        if paragraph.region_kind != "title":
            continue
        name = re.search(
            r"\b(?:a |book )?review of\s+([^{}[\]\n]{15,155})$", source, re.I
        )
        title = re.findall(r"〈([^〈〉{}]{5,120})〉(?=书评)", target)
        if name and len(title) == 1 and len(name[1].split()) >= 4:
            key = " ".join(name[1].split())
            reviewed.setdefault(key, set()).add(title[0])
    if len(reviewed) != 1:
        return
    original, alternatives = next(iter(reviewed.items()))
    if len(alternatives) != 1:
        return
    translation = next(iter(alternatives))
    short_source = original.partition(":")[0]
    short_target = translation.partition("：")[0]
    for i, (source, paragraph) in enumerate(zip(sources, paragraphs, strict=True)):
        target = targets[i]
        if paragraph.region_kind == "hanging_reference":
            span = labelled_editor_volume(source)
            if span and source[slice(*span)] == original:
                left, right = source[: span[0]], source[span[1] :]
                if (
                    target.startswith(left)
                    and target.endswith(right)
                    and left
                    and right
                ):
                    targets[i] = left + "《" + translation + "》" + right
            continue
        if paragraph.region_kind != "plain text":
            continue
        only = re.fullmatch(r"\{v(\d+)\}", source.strip())
        if only and target.strip() == only[0] and int(only[1]) < len(formulas):
            if " ".join(formulas[int(only[1])].split()) != original:
                continue
            if i + 1 >= len(sources) or not re.match(r"\s+[a-z]{2,}", sources[i + 1]):
                continue
            following = paragraphs[i + 1]
            em = paragraph.size
            if (
                paragraph.layout_class > 1
                and following.layout_class == paragraph.layout_class
                and following.region_kind == "plain text"
                and abs(following.y - paragraph.y) <= 0.14 * em
                and abs(following.x - paragraph.x1) < em
                and abs(following.x0 - paragraph.x0) < em
                and abs(following.size - em) < 0.1 * em
                and re.search(r"[\u3400-\u9fff]", targets[i + 1])
            ):
                targets[i] = ""
                following.x = paragraph.x
                targets[i + 1] = "《" + translation + "》" + targets[i + 1].lstrip()
            continue
        if len(short_source.split()) < 4 or not re.search(r"['’]s\b", short_source):
            continue
        for m in re.finditer(r"\{v(\d+)\}\s+\{v(\d+)\}", source):
            first, second = map(int, m.groups())
            if max(first, second) >= len(formulas):
                continue
            if f"{formulas[first]} {formulas[second]}" != short_source:
                continue
            token = f"{{v{first}}}"
            pattern = re.escape(token) + r"\s*《[^《》{}\n]{2,64}》"
            if target.count(token) == 1 and f"{{v{second}}}" not in target:
                target = re.sub(pattern, lambda _: "《" + short_target + "》", target)
        targets[i] = target


def labelled_editor_volume(text):
    """An author/year key, repeated editor list, title and dated imprint."""
    if len(text) > 1000 or not re.search(r"\(eds?\.?\)\.", text, re.I):
        return None
    record = re.fullmatch(
        r"\s*(?P<surname>[A-ZÀ-Þ][\w’'-]{1,44})(?:\s+(?:and|&)\s+[A-ZÀ-Þ][\w’'-]{1,44})?"
        rf"\s+(?P<date>{_YEAR})\s+(?P=surname),\s+[A-Z]\.[^;()]{{0,320}}\s+\(eds?\.?\)\.\s+"
        r"(?P<title>[A-ZÀ-Þ][\wÀ-ÿ’:!?&’'“” ,.–-]{6,295}),\s+"
        r"[A-ZÀ-Þ][\wÀ-ÿ& '’.-]{1,70},\s+[A-ZÀ-Þ][\wÀ-ÿ '’.-]{1,45}\s+\((?P=date)\)\.\s*",
        text,
    )
    if record and len(record["title"].split()) >= 3:
        return record.span("title")
    return None


def _labelled_volumes(blocks):
    """Unify two lines separated by a detector cut inside the hanging indent."""
    for block, continuation in zip(blocks, blocks[1:]):
        first = block.get("lines", ())
        last = continuation.get("lines", ())
        if len(first) != 1 or len(last) != 1:
            continue
        a, b = first[0], last[0]
        if a.get("dir", (1, 0)) != (1, 0) or b.get("dir", (1, 0)) != (1, 0):
            continue
        head, tail = a.get("spans", ()), b.get("spans", ())
        if (
            len(head) < 3
            or len(tail) < 2
            or "bold" not in head[0].get("font", "").lower()
        ):
            continue
        em = head[0].get("size", 0)
        if not em or not all(
            "italic" in s.get("font", "").lower() for s in (head[-1], tail[0])
        ):
            continue
        x, top, right, bottom = a["bbox"]
        x2, y2, r2, b2 = b["bbox"]
        if not (
            0.4 * em < x2 - x < 2.5 * em
            and -0.3 * em <= y2 - bottom < 0.6 * em
            and r2 <= right + em
        ):
            continue
        text = " ".join("".join(s["text"] for s in row) for row in (head, tail))
        if labelled_editor_volume(text):
            yield "hanging_reference", (x, top, max(right, r2), b2)


def author_note_reference_rows(blocks):
    """Separate an author footnote, address list and first numbered entry.

    Publishers sometimes place the first entry inside a detected address
    block. Keep every raised marker and contact address at source positions.
    """
    for block in blocks:
        lines = block.get("lines", ())
        if len(lines) < 2 or any(line.get("dir", (1, 0)) != (1, 0) for line in lines):
            continue
        labels = [
            "".join(span.get("text", "") for span in line["spans"]).strip()
            for line in lines
        ]
        for index, label in enumerate(labels):
            if not re.fullmatch(
                r"[*∗†‡§#]\s*(?:These|Both|The first) (?:two |three )?authors "
                r"(?:have )?contributed equally(?: to this (?:work|study|article))?\.?",
                label,
                re.I,
            ):
                continue
            spans = lines[index]["spans"]
            if len(spans) > 1 and spans[0]["text"].strip() in {
                "*",
                "∗",
                "†",
                "‡",
                "§",
                "#",
            }:
                yield "publisher_text", (
                    spans[1]["bbox"][0],
                    lines[index]["bbox"][1],
                    *lines[index]["bbox"][2:],
                )
            else:
                yield "publisher_text", lines[index]["bbox"]
            start = index + 1
            while start < len(lines) and re.fullmatch(
                r"[*†‡§#]?\s*[^\s@]+@[^\s@]+\.[^\s@]+", labels[start]
            ):
                start += 1
            if (
                start == index + 1
                or start >= len(lines)
                or not re.match(r"^\[1\]\s+[A-Z]\.", labels[start])
            ):
                continue
            end = next(
                (
                    j
                    for j in range(start + 1, min(len(lines), start + 10))
                    if re.match(r"^\[2\]\s+[A-Z]\.", labels[j])
                ),
                None,
            )
            if end is None:
                continue
            body = " ".join(labels[start:end])
            x0, y0, x1, y1 = lines[start]["bbox"]
            if (
                not re.search(r"\b(?:19|20)\d{2}\b", body)
                or abs(lines[end]["bbox"][0] - x0) > 1
                or any(
                    row["bbox"][0] < x0 - 1 or row["bbox"][2] > x1 + 2
                    for row in lines[start:end]
                )
            ):
                continue
            yield "source_numbered_reference", (
                x0,
                y0,
                x1,
                max(row["bbox"][3] for row in lines[start:end]),
            )


def _wrapped_bibliography_start(blocks):
    """Recover a first citation split across two short, aligned columns."""
    candidates = []
    for block in blocks:
        rows = block.get("lines", ())
        if (
            not 2 <= len(rows) <= 9
            or "bbox" not in block
            or any(row.get("dir", (1, 0)) != (1, 0) for row in rows)
        ):
            continue
        text = "\n".join(
            "".join(s.get("text", "") for s in row.get("spans", ())).strip()
            for row in rows
        )
        if re.search(r"^\[[12]\]\s*[A-Z]\.\s*[A-Z]", text, re.M):
            candidates.append((text, block["bbox"]))
    for first, left in candidates:
        if not (
            first.startswith("[1]")
            and len(re.findall(r"\b[A-Z]\.", first)) >= 3
            and re.search(r"\b[A-Za-z]{3,}$", first)
            and not re.search(r"\((?:19|20)\d{2}\)", first)
        ):
            continue
        for continuation, right in candidates:
            if (
                0 < right[0] - left[2] < (left[2] - left[0]) * 0.4
                and abs(right[1] - left[1]) <= 2
                and abs(right[3] - left[3]) <= 12
                and re.search(
                    r"\b\d{2,8}\s*\((?:19|20)\d\d\)\.\s*\n\[2\]\s*[A-Z]\.", continuation
                )
                and not re.search(r"[=<>]", continuation)
            ):
                yield "source_numbered_reference", left
                yield "source_numbered_reference", right
                break


def _join_numbered_blocks(blocks):
    """Join physically adjacent parts of the same numbered column.

    PDF producers sometimes break immediately before a journal locator.
    A continuation must not be mistaken for the beginning of a new title.
    """
    pending = None
    final_number = None
    for block in blocks:
        lines = block.get("lines", ())
        entries = []
        if "bbox" in block and len(lines) >= 4:
            for line in lines:
                value = "".join(s.get("text", "") for s in line.get("spans", ()))
                if match := re.match(r"^\s*\[(\d{1,4})\]\s*[A-ZÀ-Þ]", value):
                    entries.append(int(match[1]))
        if len(entries) < 3:
            if pending is not None:
                yield pending
                pending = None
            yield block
            continue
        if pending is not None:
            a, b, c, d = pending["bbox"]
            x, y, u, v = block["bbox"]
            size = lines[0]["spans"][0].get("size", 0)
            if (
                entries[0] == final_number + 1
                and size > 0
                and abs(a - x) < 0.6 * size
                and abs(c - u) < 5 * size
                and -0.3 * size < y - d < 0.8 * size
                and len(pending["lines"]) + len(lines) <= 420
            ):
                pending = {
                    "bbox": (min(a, x), b, max(c, u), v),
                    "lines": [*pending["lines"], *lines],
                }
                final_number = entries[-1]
                continue
            yield pending
        pending = block
        final_number = entries[-1]
    if pending is not None:
        yield pending


def numbered_venue_rows(blocks):
    """Preserve numbered records that contain only names and publication data.

    Require both the typography of a citation and a run of complete records.
    A normal article title in roman type does not pass the byline check.
    """
    for block in blocks:
        rows = block.get("lines", ())
        if len(rows) < 5 or "bbox" not in block:
            continue
        labels = [
            "".join(s.get("text", "") for s in row.get("spans", ())).strip()
            for row in rows
        ]
        starts = [
            (i, int(m[1]))
            for i, text in enumerate(labels)
            if (m := re.match(r"^(\d{1,3})\.\s+[A-ZÀ-Þ]\.", text))
        ]
        if len(starts) < 5 or any(b[1] != a[1] + 1 for a, b in zip(starts, starts[1:])):
            continue
        first = starts[0][0]
        if first and labels[first - 1].casefold() not in {"references", "bibliography"}:
            continue
        if not first and starts[0][1] == 1 and len(starts) < 8:
            continue
        left = rows[first]["bbox"][0]
        if any(
            not row["spans"]
            or tuple(row.get("dir", (1, 0))) != (1, 0)
            or abs(row["bbox"][0] - left) > 1.5
            for row in rows[first:]
        ):
            continue
        entries = [i for i, _ in starts] + [len(rows)]
        for begin, end in zip(entries, entries[1:]):
            if end - begin > 4:
                break
            spans = [s for row in rows[begin:end] for s in row["spans"]]
            parts = [i for i, s in enumerate(spans) if s.get("flags", 0) & 2]
            if not parts or parts != list(range(parts[0], parts[-1] + 1)):
                break
            prefix = "".join(s["text"] for s in spans[: parts[0]]).strip()
            tail = "".join(s["text"] for s in spans[parts[-1] + 1 :]).strip()
            if not (
                re.search(r",\s*(?:in)?$", prefix)
                and not re.search(r"\b[a-z]{4,}\s+[a-z]{4,}\b", prefix)
                and re.fullmatch(
                    rf"[,.\s]+(?:[A-Za-z0-9–., \-]{{0,70}})\({_YEAR}\)\.", tail
                )
            ):
                break
        else:
            yield "publisher_identity", (
                left,
                rows[first]["bbox"][1],
                max(l["bbox"][2] for l in rows[first:]),
                rows[-1]["bbox"][3],
            )


def numbered_column_entries(blocks):
    """Split a printed column into independently anchored citations.

    Require a run of consecutive, hanging, dated records in one column.
    Preserve text that continues from the preceding column as its own
    fragment. An occasional numbered equation note is a separate entry.
    """
    for block in _join_numbered_blocks(blocks):
        rows = block.get("lines", ())
        if not 10 <= len(rows) <= 420 or "bbox" not in block:
            continue
        if any(tuple(l.get("dir", (1, 0))) != (1, 0) for l in rows):
            continue
        labels = [
            "".join(s.get("text", "") for s in row["spans"]).strip() for row in rows
        ]
        starts = [
            (i, int(m[1]))
            for i, label in enumerate(labels)
            if (m := re.match(r"^\[(\d{1,4})\]", label))
        ]
        style = "brackets"
        if not starts:
            # The marker may be the only text in a PDF line. Use the
            # physical margin to reject volume numbers and page ranges in
            # the continuation lines, even when those begin with digits.
            style = "dot"
            starts = [
                (i, int(m[1]))
                for i, label in enumerate(labels)
                if (m := re.match(r"^(\d{1,4})\.(?:\s|$)", label))
                and abs(rows[i]["bbox"][0] - block["bbox"][0]) < 1.5
            ]
        if not starts:
            style = "raised"
            starts = [
                (i, int(m[1]))
                for i, label in enumerate(labels)
                if (
                    m := re.match(r"^(\d{1,3})(?=[A-ZÀ-Þ](?:\.|[\w’'-]{1,48},))", label)
                )
                and len(rows[i]["spans"]) >= 2
                and rows[i]["spans"][0].get("text", "").strip() == m[1]
                and 0
                < rows[i]["spans"][0].get("size", 0)
                < 0.85 * rows[i]["spans"][1].get("size", 0)
            ]
        if len(starts) < 5 or any(b[1] != a[1] + 1 for a, b in zip(starts, starts[1:])):
            continue
        # A raised citation number is smaller than the body. Measure
        # line spacing and hanging indents in the body font's em.
        face = 1 if style == "raised" else 0
        em = rows[starts[0][0]]["spans"][face].get("size", 0)
        left, _, right, _ = block["bbox"]
        if not em or not 13 * em < right - left < 70 * em:
            continue
        markers = [i for i, _ in starts]
        if any(
            abs(rows[i]["bbox"][0] - left) > 0.8 * em
            or abs(rows[i]["spans"][face].get("size", 0) - em) > 0.15 * em
            for i in markers
        ):
            continue
        ends = markers[1:] + [len(rows)]
        hanging = dated = 0
        bounds = []
        author = {
            "brackets": (
                r"^\[\d+\]\s*(?:[A-ZÀ-Þ]\.|[A-ZÀ-Þ][\w’'-]{1,48}\s+"
                r"[A-Z](?=[ ,.\-]))"
            ),
            "dot": r"^\d+\.\s+(?:[A-ZÀ-Þ][\w’' -]{1,42},\s*[A-ZÀ-Þ]\.|[A-ZÀ-Þ]\.)",
            "raised": r"^\d+[A-ZÀ-Þ](?:\.|[\w’'-]{1,48},)",
        }[style]
        for i, end in zip(markers, ends):
            section = " ".join(labels[i:end])
            if re.match(author, section) and re.search(rf"\b{_YEAR}\b", section):
                dated += 1
            head = rows[i]["bbox"]
            if any(
                0.7 * em < line["bbox"][1] - head[1] < 1.9 * em
                and (0.4 if style == "raised" else 0.7) * em
                < line["bbox"][0] - head[0]
                < 3.2 * em
                for line in rows[i + 1 : end]
            ):
                hanging += 1
            top = min(l["bbox"][1] for l in rows[i:end])
            bottom = max(l["bbox"][3] for l in rows[i:end])
            bounds.append((left, top, right, bottom))
        if min(dated, hanging) < 0.65 * len(starts):
            continue
        if markers[0] and not (
            markers[0] == 1 and labels[0].casefold() in {"references", "bibliography"}
        ):
            prefix = rows[: markers[0]]
            if (
                len(prefix) > 12
                or min(row["bbox"][0] for row in prefix) < left + 0.6 * em
            ):
                continue
            bounds.insert(
                0,
                (
                    left,
                    min(l["bbox"][1] for l in prefix),
                    right,
                    max(l["bbox"][3] for l in prefix),
                ),
            )
        if any(a[3] > b[1] + 0.22 * em for a, b in zip(bounds, bounds[1:])):
            continue
        # The descenders of one row and ascenders of the following row
        # can overlap slightly. Use a shared boundary, so an italic tag
        # or a superscript keeps its own citation's region.
        for i, (x, t, r, b) in enumerate(bounds):
            if i and bounds[i - 1][3] > t:
                t = (t + bounds[i - 1][3]) / 2
            if i + 1 < len(bounds) and b > bounds[i + 1][1]:
                b = (b + bounds[i + 1][1]) / 2
            yield "source_numbered_reference", (x, t, r, b)


def hanging_reference_rows(blocks):
    """Return separate boxes for repeated initials-first hanging entries."""
    yield from _labelled_volumes(blocks)
    yield from _wrapped_bibliography_start(blocks)
    yield from numbered_venue_rows(blocks)
    yield from numbered_column_entries(blocks)
    records = []
    for block in blocks:
        lines = block.get("lines", ())
        if not lines or any(line.get("dir", (1, 0)) != (1, 0) for line in lines):
            continue
        first = lines[0]
        if not first["spans"]:
            continue
        text = " ".join(
            "".join(s.get("text", "") for s in line["spans"]) for line in lines
        ).strip()
        if not _GIVEN_INITIAL.match(text) or not re.search(
            rf"\b{_YEAR}\b|\b(?:Journal|volume|Proceedings)\b", text
        ):
            continue
        size = first["spans"][0].get("size", 0)
        if not size or len(text) > 1400:
            continue
        left = first["bbox"][0]
        hanging = any(
            0.55 * size <= line["bbox"][0] - left <= 1.8 * size
            and line["bbox"][1] >= first["bbox"][1] + 0.6 * size
            for line in lines[1:]
        )
        bounds = (
            min(line["bbox"][0] for line in lines),
            min(line["bbox"][1] for line in lines),
            max(line["bbox"][2] for line in lines),
            max(line["bbox"][3] for line in lines),
        )
        records.append((left, size, hanging, bounds))
    for left, size, _, bounds in records:
        if (
            sum(
                indented
                and abs(x - left) <= 0.25 * size
                and abs(em - size) < 0.1 * size
                for x, em, indented, _ in records
            )
            >= 3
        ):
            yield "hanging_reference", bounds


def hanging_work_title(text: str) -> tuple[int, int] | None:
    """Find only the title in a verified, individually boxed reference."""
    if not _GIVEN_INITIAL.match(text.lstrip()):
        return None
    # A surname followed by a period terminates the byline. Do not stop at
    # a single initial, including a hyphenated or undotted middle initial.
    boundary = re.search(
        r"(?:[A-ZÀ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+|et al|editors?)\.\s+",
        text,
    )
    if not boundary:
        return None
    start = boundary.end()
    tail = text[start:]
    stop = re.search(rf"[.?!]\s+|,\s+(?={_YEAR}\.)|,\s+(?=volume\s+\d)", tail)
    if stop is None or not stop.start():
        return None
    title = tail[: stop.start()]
    if re.search(r"https?://|\bdoi\s*:", title, re.I):
        return None
    return start, start + stop.start()


_COLON_NAME = re.compile(
    r"^(?:(?:van|von|de|den|der|del|da|du|la)\s+){0,3}"
    r"[A-ZÀ-Þ][^,;:!?]{0,55},\s+[A-ZÀ-Þ]\."
)
_COLON_YEAR_END = re.compile(
    rf"(?<![\d./]){_YEAR}(?:\s+\((?:updated|revised)\s+{_YEAR}\))?\.(?=\s|$)"
)


def _colon_title_end(body: str) -> int:
    """Separate a terminal volume/pages/locator from a title with commas."""
    report = re.search(r"\.\s+(?:Scientific|Technical) Report No\. \d+,", body)
    if report:
        return report.start()
    editors = re.search(r",\s*edited by:\s*[^,]{2,50},\s*[A-Z]\.", body, re.I)
    if editors:
        # Both a chapter title and a collection title may precede the
        # named editors. Keep the editors and all later metadata intact.
        return editors.start()
    chapter = re.search(
        r",\s+(?:in:|Ph\.?D\.? thesis,|data set,|arXiv preprint,|vol\.\s+[IVX]+\b)",
        body,
        re.I,
    )
    if chapter:
        return chapter.start()
    edition = re.search(
        r",\s+[Vv]ersion\s+\d+(?:\.\d+)*,\s+[A-Z][^:]{1,60}:\s+[A-Z]", body
    )
    if edition:
        return edition.start()
    link = re.search(
        r",\s*(?:https?://|(?:doi:\s*)?10\.\d{4,9}/|available at:)", body, re.I
    )
    core = body[: link.start()] if link else body
    fields = list(re.finditer(r"(?:^|,\s+)([^,]+)", core))
    if (
        link
        and len(fields) > 1
        and re.fullmatch(r"(?:[A-Z][a-z]{1,14}\.\s*){2,6}", fields[-1][1].strip())
    ):
        return fields[-1].start()
    for pos, field in enumerate(fields):
        if pos and re.fullmatch(r"[A-Z][A-Za-z &'’-]{1,48} Press", field[1]):
            if pos > 1 and re.fullmatch(
                r"(?:[A-Z][a-z]{1,14}\.\s*){2,6}[A-Z][a-z]+", fields[pos - 1][1]
            ):
                return fields[pos - 1].start()
            return field.start()
    pos = len(fields) - 1
    while pos > 0 and re.fullmatch(
        r"(?:[A-Za-z]{0,5}\d[\dA-Za-z.() –−-]{0,24}|(?:V|v)ersion\s+[\d.]+)",
        fields[pos][1].strip(),
    ):
        pos -= 1
    if pos > 0:
        venue = fields[pos][1].strip()
        if (
            pos < len(fields) - 1 and re.fullmatch(r"[A-ZÀ-Þ][\w .&/’'–-]{1,90}", venue)
        ) or re.search(
            r"\b(?:[Pp]ress|[Pp]ublisher|[Pp]reprint|[Dd]ata set|[Aa]rchive)\b", venue
        ):
            return fields[pos].start()
    if pos < len(fields) - 1:
        return fields[pos + 1].start()
    return len(core.rstrip())


def colon_reference_spans(text: str, *, following_heading=False, formulas=()):
    """Recognize unnumbered lists with initials followed by a colon.

    A column may begin or end halfway through a title. Do not classify prose
    on the strength of a colon, date or DOI in isolation.
    """
    if ".:" not in text or _NUMBER.match(text):
        return []
    dates = [
        m
        for m in _COLON_YEAR_END.finditer(text)
        if not re.match(
            r"\s+(?:Scientific|Technical) Report No\. \d+,", text[m.end() :]
        )
    ]
    # A legacy DOI suffix and terminal year can share a symbolic font
    # run. Keep that run unchanged, but use the year to bound the record.
    for m in re.finditer(r"\{v(\d+)\}\.(?=\s|$)", text):
        idx = int(m[1])
        if (
            idx < len(formulas)
            and re.fullmatch(rf">[.\dA-Z;]+,\s*{_YEAR}", formulas[idx])
            and re.search(
                r"doi\.org/10\.[^\n]{1,130}$", text[max(0, m.start() - 145) : m.start()]
            )
        ):
            dates.append(m)
    dates.sort(key=lambda m: m.start())
    if not dates or (len(dates) < 2 and not following_heading):
        return []
    result = []
    start = 0
    for match in [*dates, None]:
        stop = match.start() if match else len(text)
        entry = text[start:stop].rstrip(" ,")
        if not entry.strip():
            break
        colon = re.search(r":\s+", entry)
        if (
            colon
            and _COLON_NAME.match(entry)
            and (
                entry[colon.start() - 1] == "."
                or re.search(r" and [A-Z]", entry[: colon.start()])
            )
        ):
            left = start + colon.end()
        elif colon and re.fullmatch(
            r"[A-Z][\w &/-]{2,60}(?:\s+\((?:Eds?\.|[A-Z][A-Za-z -]{3,78})\))?",
            entry[: colon.start()],
        ):
            left = start + colon.end()
        elif (
            not colon
            and _COLON_NAME.match(entry)
            and match
            and (
                byline := re.match(
                    r"[^:;]{3,600}, and [A-ZÀ-Þ][\w’'-]+,\s+(?:[A-Z]\.\s+){1,4}(?=[A-Z][a-z])",
                    entry,
                )
            )
            and re.search(r",\s+[A-Z][\w. ]{2,56},\s+\d+,\s+\d+[–-]\d+$", entry)
        ):
            left = start + byline.end()
        elif not result and len(dates) >= 2 and (not colon or "doi:" in entry):
            left = start
        else:
            return []
        body = text[left : start + len(entry)]
        if ".: " in body:
            return []
        right = left + (
            _colon_title_end(body)
            if match
            or re.search(
                r"https?://|, (?:Data Set|edited by:|arXiv preprint)", body, re.I
            )
            else len(body)
        )
        if right <= left or not (
            re.search(r"[a-z]{2,}", text[left:right])
            or re.fullmatch(r"\[\[PDF2ZH_FLOW_\d+\]\]", text[left:right])
        ):
            return []
        result.append((start, left, right))
        if not match:
            break
        start = match.end()
        while start < len(text) and text[start].isspace():
            start += 1
    return result


def _author_date_prefix(value: str) -> bool:
    """Require an inverted name with initials, or a credited project team."""
    return (
        len(value) <= 1800
        and not re.search(r"\d{4}|[?!;:]|https?://", value)
        and (
            re.match(
                r"^(?:[A-Z]\.\s+)?(?:[^\W\d_]['’‐‑\w-]*\s+){0,4}"
                r"[^\W\d_]['’‐‑\w-]*,\s+[A-ZÀ-Þ]\.",
                value,
            )
            is not None
            or re.match(r"^[A-Z][\w -]+ (?:Collaboration,|development team\.)", value)
            is not None
        )
    )


def _author_date_container(value: str, isbn: bool) -> bool:
    value = " ".join(value.split())
    if isbn:
        return re.fullmatch(r"[A-Z][\w’ &-]{2,60}\.", value) is not None
    return bool(
        re.fullmatch(
            rf"(?:[A-Z][\w &’,:‐‑–-]{{1,128}},\s+)?"
            rf"(?:\d{{1,5}}(?:\s*\([A-Za-z0-9-]+\))?,\s*)?{_PAGES}(?:\.e\d+)?\.",
            value,
        )
        or re.fullmatch(r"In .{3,220}\((?:No\.|Vol\.|pp?\.) .{1,60}\)\.", value)
        or re.fullmatch(
            r"(?:[A-Z][\w &’-]{2,85}, ascl:\d+\.\d+|[A-Z][\w-]{2,40})\.", value
        )
        or re.fullmatch(
            r"[A-Z][\w &’-]{1,40}(?:Lab|University|Institute|Center|Centre|Press)"
            r"[\w &’-]{0,50}, [A-Z][\w ,’-]{2,60}\.",
            value,
        )
    )


def author_date_title_spans(
    text: str, *, following_heading: bool = False
) -> list[tuple[int, int, int]]:
    """Locate source offsets of unnumbered records and their titles.

    Each result is (record start, title start, title end). Only trust a
    complete block of dated bylines ending in persistent identifiers. The
    first record may finish a title continued from the previous page.
    """
    if not _PAREN_DATE.search(text) or _NUMBER.match(text):
        return []
    locators = [
        (match.start, match.end, False)
        for match in iter_protected_literals(text)
        if match.kind in {"doi", "url"}
    ] + [(m.start(), m.end(), True) for m in _ISBN.finditer(text)]
    if not locators and not following_heading:
        return []
    spans = []
    start = 0
    for left, right, isbn in sorted(locators):
        record = text[start:left]
        date = _PAREN_DATE.search(record)
        if date and _author_date_prefix(record[: date.start()].strip()):
            title_start = start + date.end()
        elif (
            not spans and not date and len(locators) >= 2 and re.match(r"[a-z]", record)
        ):
            title_start = start
        else:
            return []
        for punctuation in re.finditer(r"[.!?]\s+", text[title_start:left]):
            end = title_start + punctuation.start()
            if _author_date_container(text[end + 1 : left], isbn):
                break
        else:
            return []
        if not re.search(r"[a-z]{2,}", text[title_start:end]):
            return []
        spans.append((start, title_start, end))
        start = right
        while start < len(text) and text[start] in " \r\n\t.":
            start += 1
    # A trailing author/date and an unfinished title may end a column.
    # Never claim a complete final sentence as an unverified publication.
    if start < len(text):
        date = _PAREN_DATE.search(text, start)
        if not (
            following_heading
            and date
            and _author_date_prefix(text[start : date.start()].strip())
            and len(text[date.end() :].split()) >= 4
            and text.rstrip()[-1].isalpha()
        ):
            return []
        spans.append((start, date.end(), len(text)))
    return spans


def dated_line_records(text: str, breaks):
    """Locate bibliographies whose authors start at physical line breaks.

    A mixture of books, chapters and journal articles may have locators on
    only some records. Require repeated dated bylines and a complete match
    for every author block before using line geometry to separate records.
    """
    dates = list(_PAREN_DATE.finditer(text))
    if len(dates) < 3 or len(breaks) < len(dates) - 1 or _NUMBER.match(text):
        return []
    offsets = sorted(
        {
            0,
            *breaks,
            *(
                m.end()
                for m in re.finditer(r"\{v\d+\}\.\s+(?=[A-Z][\w’'-]+,\s+[A-Z]\.)", text)
            ),
        }
    )
    starts = []
    after = 0
    for date in dates:
        for start in offsets:
            if not after <= start < date.start():
                continue
            name = text[start : date.start()].strip()
            if not name or len(name) > 1600:
                continue
            # A capitalized organization may author a software release.
            organization = re.fullmatch(
                r"(?:[A-Z][A-Za-z-]*\s+){1,5}(?:Team|Group|Consortium)\.", name
            ) or (
                re.fullmatch(r"[A-Z][A-Za-z-]{3,}", name)
                and re.match(
                    r"\{v\d+\}\.\s+" + re.escape(name) + r"\s+", text[date.end() :]
                )
            )
            if not organization:
                if not _author_date_prefix(name):
                    continue
                if re.search(r"[a-zÀ-öø-ÿ]{4,}\s+[a-z]{4,}", name):
                    continue
                if not re.search(r"(?:\b[A-ZÀ-Þ]|& [A-ZÀ-Þ][\w-]+)\.$", name):
                    continue
            starts.append(start)
            break
        else:
            return []
        after = date.end()
    if starts[0] != 0:
        return []
    return [(a, d.end(), b) for a, d, b in zip(starts, dates, starts[1:] + [len(text)])]


def _full_name_list(value, formulas):
    """Certify given-name-first author lists without rewriting their accents."""

    def accent(match):
        i = int(match[1])
        if i < len(formulas) and formulas[i] in {"´", "ˇ", "¨", "˘", "\x60", "ˆ", "˜"}:
            return ""
        return match[0]

    value = re.sub(r"\{v(\d+)\}", accent, value)
    names = re.split(r",\s+(?:and\s+)?|\s+and\s+", value.strip())
    if not 1 <= len(names) <= 100:
        return False
    for name in names:
        words = name.split()
        if not 2 <= len(words) <= 7 or not all(
            word
            in {"de", "van", "von", "der", "del", "da", "di", "la", "dos", "den", "le"}
            or (word[:1].isupper() and re.fullmatch(r"[\w’'‒–.-]{1,50}", word))
            for word in words
        ):
            return False
    return True


def proceedings_records(text, formulas):
    """Separate year-delimited records with full bylines and protected venues.

    A box can contain multiple records after the PDF engine has combined a
    dangling journal or proceedings line with the previous entry. Keep
    author spelling, book imprints and conference locations out of prose.
    """
    if len(text) > 6000 or not re.search(rf"\.\s+{_YEAR}\.\s+", text):
        return []
    dates = list(re.finditer(rf"\.\s+{_YEAR}\.\s+", text))
    starts = []
    for i, date in enumerate(dates):
        offset = dates[i - 1].end() if i else 0
        prior = text[offset : date.start()]
        options = (
            [0]
            if not i
            else [m.end() for m in re.finditer(r"(?<!\b[A-Z])\.\s+(?=[A-ZÀ-Þ])", prior)]
        )
        names = [
            offset + pos
            for pos in options
            if (
                _full_name_list(prior[pos:], formulas)
                or re.fullmatch(r"[A-Z]{3,12}", prior[pos:])
            )
        ]
        if not names:
            return []
        starts.append(min(names))
    result = []
    for start, date, end in zip(starts, dates, [*starts[1:], len(text)]):
        body = text[date.end() : end].rstrip()
        mono = re.fullmatch(
            r"(?P<work>(?:\{v\d+\}\s*){1,5})(?:,\s*volume \d+, [\w .-]{3,90}|\.\s+Ph\.D\. thesis, .{3,110})\.",
            body,
        )
        if mono:
            result.append((start, date.end(), date.end() + mono.end("work"), end, True))
            continue
        stop = re.search(r"[.?!]\s+(?=(?:In\s+)?\{v\d+\})", body)
        if not stop:
            return []
        title = body[: stop.start()]
        if len(re.findall(r"\w{3,}", title)) < 2 or len(title) > 380:
            return []
        venue = body[stop.end() :]
        index = re.search(r"\{v(\d+)\}", venue)
        if not index or int(index[1]) >= len(formulas):
            return []
        label = formulas[int(index[1])]
        if not re.search(r"[A-Za-z]{3,}", label) or not re.fullmatch(
            r"(?:In\s+)?(?:\{v\d+\}[ ,]*){1,9}"
            r"(?:(?:pages\s+)?[\d(:–,). -]+(?:[^\n]{0,180})?)?",
            venue,
        ):
            return []
        result.append((start, date.end(), date.end() + stop.start(), end, False))
    return result


def proceedings_fragment(text, formulas, *, at_top, at_bottom):
    """Find an incomplete record on a page of independently verified records."""
    if re.fullmatch(
        r",?\s*pages \d+[-–]\d+(?:, [^.]{1,48})?\.(?: Association for [\w -]+\.)?", text
    ):
        return "metadata", 0, 0
    if (
        at_bottom
        and text.endswith(".")
        and text.count(",") >= 2
        and _full_name_list(text[:-1], formulas)
    ):
        return "metadata", 0, 0
    date = re.search(rf"\.\s+{_YEAR}\.\s+", text)
    if (
        at_bottom
        and date
        and _full_name_list(text[: date.start()], formulas)
        and re.fullmatch(r"[A-Z][\w :’'-]{16,290}", text[date.end() :])
    ):
        return "tail", date.end(), len(text)
    if at_top:
        continuation = re.fullmatch(
            r"([A-Z][a-zA-Z ’'-]{4,105})\. In \{v(\d+)\}.*\bpages \d+[-–]\d+.*", text
        )
        if (
            continuation
            and int(continuation[2]) < len(formulas)
            and re.search(
                r"(?:Proceedings|Conference|Workshop)", formulas[int(continuation[2])]
            )
        ):
            return "head", 0, continuation.end(1)
        year_first = re.fullmatch(
            rf"{_YEAR}\.\s+([^.;]{{12,340}})\.\s+\{{v(\d+)\}},\s+\d{{1,4}}:\d+[-–]\d+\.",
            text,
        )
        if (
            year_first
            and int(year_first[2]) < len(formulas)
            and "Journal" in formulas[int(year_first[2])]
        ):
            return "work", *year_first.span(1)
    return None


def _unboxed_catalogue(text):
    """Find quoted or italicized work titles after a full stop and a year.

    Line offsets can move after adjacent protected runs have been joined.
    Anchor each record independently to the year and a complete byline;
    a number embedded in a URL or a proceedings date is not a byline.
    """
    dates = list(re.finditer(rf"\.\s+{_YEAR}\.\s+(?=“|\{{v\d+\}})", text))
    if len(dates) < 3 or len(dates) != text.count("“") + len(
        re.findall(rf"\.\s+{_YEAR}\.\s+\{{v\d+\}}", text)
    ):
        return []
    starts = []
    previous = 0
    for i, date in enumerate(dates):
        span = text[previous : date.start()]
        starts_here = (
            [0]
            if i == 0
            else [
                m.end() for m in re.finditer(r"(?<!\b[A-ZÀ-Þ])\.\s+(?=[A-ZÀ-Þ])", span)
            ]
        )
        bylines = []
        for pos in starts_here:
            name = span[pos:].strip()
            if len(name) > 330 or not name:
                continue
            person = re.fullmatch(
                r"[A-ZÀ-Þ][\w’'-]{1,45},\s+[A-ZÀ-Þ][A-Za-zÀ-ÖØ-öø-ÿ’'., -]+", name
            ) and not re.search(
                r"\b(?!(?:and|van|von|de|del|der|da|la)\b)[a-z]{3,}\b", name
            )
            agency = re.fullmatch(r"[A-Z][A-Za-z ,&.-]{1,170}", name) and re.search(
                r"\b(?:Bureau|Council|Association|Core Team|Office|University)\b", name
            )
            if person or agency or (i == 0 and name in {"——", "—", "––"}):
                bylines.append(previous + pos)
        if len(bylines) != 1:
            return []
        starts.append(bylines[0])
        previous = date.end()
    out = []
    for start, date, end in zip(starts, dates, [*starts[1:], len(text)]):
        part = text[date.end() : end].rstrip()
        quote = re.match(r"“([^”]{4,420}?)(?:\.)?”(?=\s)", part)
        work = re.match(r"(\{v\d+\})\.", part)
        if not part.endswith("."):
            return []
        if quote:
            tail = part[quote.end() :]
            if not re.search(
                r"\{v\d+\}|https?://|\b(?:data cube|Journal Article|Press)\b",
                tail,
                re.I,
            ):
                return []
            out.append(
                (
                    start,
                    date.end() + quote.start(1),
                    date.end() + quote.end(1),
                    end,
                    False,
                )
            )
        elif work:
            out.append((start, date.end(), date.end() + work.end(1), end, True))
        else:
            return []
    return out


def quoted_catalogue_records(text: str):
    """Identify mixed quoted articles, italic books and software releases."""
    if text.count("“") < 2 or text.count("{v") < 2 or _NUMBER.match(text):
        return []
    dates = list(_PAREN_DATE.finditer(text))
    if len(dates) < 3:
        return _unboxed_catalogue(text)
    starts = []
    for date in dates:
        before = text.rfind(". ", 0, date.start())
        start = before + 2 if before >= 0 else 0
        names = re.sub(
            r"(?<=[a-z])-\s+(?=[a-z])", "", text[start : date.start()].strip()
        )
        if not (
            re.fullmatch(r"[A-Z][A-Za-z ]{0,30} (?:Core Team|Working Group)", names)
            or _byline(names, {})
        ):
            return []
        starts.append(start)
    if starts[0] != 0 or len(starts) != len(set(starts)):
        return []
    result = []
    for start, date, end in zip(starts, dates, starts[1:] + [len(text)]):
        part = text[date.end() : end].rstrip()
        quoted = re.match(r"“([^”]{3,450}?)(?:\.)?”(?=\s)", part)
        if quoted and ("{v" in part[quoted.end() :] or "doi:" in part[quoted.end() :]):
            result.append(
                (
                    start,
                    date.end() + quoted.start(1),
                    date.end() + quoted.end(1),
                    end,
                    False,
                )
            )
            continue
        version = re.fullmatch(
            r"[A-Za-z0-9*._-]{1,35}\.\s+Version [\d.-]+,\s+URL \{v\d+\}\.(?: \{v\d+\}\.)?",
            part,
        )
        if version:
            result.append((start, date.end(), date.end(), end, False))
            continue
        work = re.match(r"(?P<work>[^.]{1,175})\.\s+(?P<tail>.+)", part)
        if not work or "{v" not in work["work"]:
            return []
        if not re.search(
            r"(?:R package version|Press,|Wiley|Springer|Media,|Founda-?\s*tion for)",
            work["tail"],
        ):
            return []
        result.append((start, date.end(), date.end() + work.end("work"), end, True))
    return result


def styled_publication_records(text: str, breaks):
    """Return records encoded as author, date and italic publication fields.

    Some journals list no article titles. Only a verified city and publisher
    may expose italic book names. Keep journal names, software identifiers,
    report numbers, page ranges and author spelling in the original glyphs.
    Reject an entire ambiguous block before changing the translation plan.
    """
    if text.count("{v") < 3:
        return []
    records = dated_line_records(text, breaks)
    result = []
    for start, left, end in records:
        work = re.match(r"\{v\d+\}(?:\.?\s*\{v\d+\}){0,7}", text[left:end])
        if not work:
            return []
        right = left + work.end()
        tail = " ".join(text[right:end].split())
        book = re.fullmatch(
            rf"(?:\.|,\s+Vols?\.\s+{_PAGES}\.)\s+"
            r"[A-ZÀ-Þ][\w’'-]+(?:\s+[A-ZÀ-Þ][\w’'-]+){0,3}:\s+"
            r"[A-Z][A-Za-z ,&’.-]{2,65}\.",
            tail,
        )
        if not book and not (
            re.fullmatch(
                rf"[.,](?:\s+(?:[A-Z]?\d{{1,5}},\s+|pp?\.\s+)?{_PAGES}\.)?", tail
            )
            or re.fullmatch(r"\.\s+Report [A-Z]+-\d+\.\s+[\w ,.-]{4,90}\.", tail)
            or re.fullmatch(r"\.\s+[A-Z][\w& -]+ Corporation, [\w ,.-]{2,80}\.", tail)
            or re.fullmatch(
                r"\.\s+University of [\w ,-]{2,55}\.\s+https?://\s*\S+", tail
            )
        ):
            return []
        result.append((start, left, right, end, bool(book)))
    return result


_COMMA_DATE = re.compile(
    r"\s*(?:"
    r"(?:[A-ZÀ-Þ][\w’'-]{1,44}(?:\s+[A-ZÀ-Þ][\w’'-]{1,24})?"
    r"(?:\{v\d+\}[A-ZÀ-Þ][\w’'-]{1,35})?,\s+"
    r"(?:(?:[A-Z]\.-?\s*){1,4}|[A-ZÀ-Þ][a-zà-ÿ]{2,24}),\s+){1,30}"
    r"|[A-ZÀ-Þ][\w’'-]{2,28}\{v\d+\}[A-Z]\.,\s+"
    r"|[A-Z][\w -]{1,48} (?:Department|Institute|Office|Academy) of [A-Z][\w -]{1,42},\s+"
    r")(?:1\d{3}|20\d{2})[a-z]?\.\s+"
)


def _comma_date_container(value):
    return bool(
        re.fullmatch(
            r"[A-ZÀ-Þ][\w .&:’'-]{1,108}\s+\d{1,4}(?:\s*\(\d{1,4}(?:[-–]\d+)?\))?"
            r",\s*[eE]?\d{1,8}(?:\s*[-–e]\s*\d{1,6})?\.",
            value,
        )
        or re.fullmatch(
            r"[A-ZÀ-Þ][\w .&’'-]{1,70}(?: \d{1,4} \(\d{1,4}\)|, \d{5,8}| \d{1,5}[-–]\d{1,5})\.",
            value,
        )
        or re.fullmatch(r"In:\s+.{3,350},\s+pp?\.\s*\d+[-–e]\d+\.", value)
        or re.fullmatch(r"[A-ZÀ-Þ][\w .&’'-]{1,94}, [A-ZÀ-Þ][\w ’'-]{1,60}\.", value)
        or re.fullmatch(
            r"(?:University of [\w ,’'()-]+|[A-ZÀ-Þ][\w ’'-]+ (?:Institute of [\w ’'-]+|University))\.",
            value,
        )
        or re.fullmatch(
            r"(?:Routledge|Taylor & Francis|Springer|Wiley|Elsevier|Pion London|"
            r"Society|[A-Z][A-Za-z &'’-]{2,65} (?:Books|Publishing|Press))\.",
            value,
        )
    )


def comma_date_titles(text: str, breaks, formula_texts=()):
    """Use repeated source-line author/year prefixes for unnumbered records."""
    if len(breaks) < 2 or text.count("., ") < 2:
        return []
    matches = []
    flow = re.compile(r"\[\[PDF2ZH_FLOW_\d+\]\]")
    offsets = (0, *breaks)
    if flow.match(text):
        # A translated leading fragment is now shorter than the original,
        # so recover subsequent starts only at complete field boundaries.
        offsets = (
            0,
            *(m.start() for m in re.finditer(r"(?<=\.)\s+(?=[A-ZÀ-Þ])", text)),
        )
    for offset in offsets:
        # A long byline may occupy several rows. The name at the start
        # of the second row must not begin a second copy of that record.
        if matches and offset < matches[-1].end():
            continue
        match = _COMMA_DATE.match(text, offset)
        if match and all(
            int(i) < len(formula_texts)
            and re.fullmatch(r"[´˘ˇ¨¸][a-z,-]{0,5}_?", formula_texts[int(i)])
            for i in re.findall(r"\{v(\d+)\}", match[0])
        ):
            matches.append(match)
    if len(matches) < 3:
        return []
    found = []
    if matches[0].start():
        leading = text[: matches[0].start()].strip()
        stop = re.search(r"[.?!]\s+", leading)
        if not (
            stop
            and (
                (leading[:1].islower() and len(leading[: stop.start()].split()) >= 4)
                or flow.fullmatch(leading[: stop.start()])
            )
            and _comma_date_container(leading[stop.end() :])
            and text.startswith(leading)
        ):
            return []
        found.append((0, 0, stop.start()))
    for i, match in enumerate(matches):
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        # A source text layer can encode a page-range dash as "e". Match
        # it for classification only. Leave all printed locators intact.
        stop = next(
            (
                pos
                for pos in re.finditer(r"[.?!]\s+", body)
                if _comma_date_container(body[pos.end() :])
            ),
            None,
        )
        if not stop and (
            re.fullmatch(r"[^.;]{8,180}\s+(?:for|in) (?:19|20)\d\d\.", body)
            and re.match(r"\s*(?:Commission|Council|Committee|Office),", match[0])
        ):
            found.append((match.start(), start, start + len(body) - 1))
            continue
        if not stop and (
            i == len(matches) - 1
            and len(matches) >= 4
            and (
                (
                    re.fullmatch(r"[A-Z][A-Za-z ,’'-]{25,160}[a-z]", body)
                    and len(body.split()) >= 6
                )
                or flow.fullmatch(body)
            )
        ):
            found.append((match.start(), start, start + len(body)))
            continue
        if (
            not stop
            or stop.start() < 5
            or not re.search("[a-z]{2,}", body[: stop.start()])
            or re.search(r",\s+(?:1\d{3}|20\d{2})[a-z]?\.\s+", body[: stop.start()])
        ):
            return []
        right = stop.start()
        volume = re.search(r", vol\. \d{1,3}$", body[:right])
        if volume:
            right = volume.start()
        found.append((match.start(), start, start + right))
    return found


def mixed_author_date_titles(text: str, breaks):
    """Find work titles in an unnumbered list with mixed publication tails."""
    records = dated_line_records(text, breaks)
    if not records:
        return []
    collected = []
    for start, left, end in records:
        part = text[left:end].rstrip()
        link = re.search(r"\s+(?:https?://|doi:\s*10\.|\[\[PDF2ZH_FLOW_)", part, re.I)
        body = part[: link.start()].rstrip() if link else part
        if not body.endswith((".", "?", "!")) or not re.search(r"[A-Za-z]{3,}", body):
            return []
        right = None
        for stop in re.finditer(r"[.?!]\s+", body):
            tail = body[stop.end() :]
            venue = re.fullmatch(
                rf"[A-ZÀ-Þ][\w &(),:’.’‐‑–-]{{2,136}},\s+(?:\d{{1,5}}"
                rf"(?:\([\w -]{{1,25}}\))?,\s+)?{_PAGES}\.",
                tail,
            )
            chapter = tail.startswith("In ") and re.search(
                r"\((?:Eds?\.|pp?\.\s+\d+)", tail
            )
            publisher = len(tail) <= 100 and re.search(
                r"^(?:École|University|Institute)\b|\b(?:Press|Publishing|"
                r"Publishers?|Springer|Foundation|Sons|Elsevier|Wiley)\b",
                tail,
            )
            if venue or chapter or publisher:
                right = stop.start()
                break
        if right is None:
            # Standalone datasets and software titles can end directly
            # before their DOI or package URL.
            if not link or not re.search(
                r"(?:zenodo|package|software|archive|dataset)", part, re.I
            ):
                return []
            right = len(body) - 1
        if right < 4 or len(body[:right].split()) < 2:
            return []
        collected.append((start, left, left + right))
    return collected


def has_vancouver_doi_tail(text):
    """Require a journal, date, volume, and DOI after a title boundary."""
    return bool(
        re.search(
            r"[.?!]\s+[A-Z][A-Za-z &()'-]{1,100}\.\s+"
            rf"{_YEAR};\s*\d{{1,5}}(?:\(\d{{1,4}}\))?(?::\s*{_PAGES})?\.\s+"
            r"DOI:\s+https?://(?:dx\.)?doi\.org/10\.\d{4,9}/\S+\s*$",
            _PUBMED.sub("", " ".join(text.split())),
        )
    )


def _byline(text: str, context: dict[str, str]) -> bool:
    # Preserve the actual accent and placeholder in the PDF. Only the
    # temporary classification copy can elide a proven diacritic.
    # An accent run sometimes also contains the author's first initial.
    # Require that it terminates the name and keep the displayed glyphs.
    # The PDF can draw a caron above the initial on a separate text
    # matrix and leave a spurious gap before the rest of the surname.
    text = re.sub(
        r"(?<!\w)([A-Z])(\{v\d+\})\s+(?=[a-z]{2,}\s+[A-Z]{1,4}(?:,|$))",
        lambda m: m[1] if context.get(m[2]) in {"ˇ", "´", "˘", "ˆ"} else m[0],
        text,
    )
    text = re.sub(
        r"\{v\d+\}(?=,|$)",
        lambda m: (
            " " + context[m[0]][1:]
            if re.fullmatch(r"[´ˇ˘¨ˆ~˜\x60][A-Z]{1,3}", context.get(m[0], ""))
            else m[0]
        ),
        text,
    )
    text = re.sub(
        r"\{v\d+\}",
        lambda m: (
            ""
            if re.fullmatch(
                r"[´ˇ˘¨ˆ~˜\x60](?:[a-z]{1,3}[´ˇ˘¨ˆ~˜\x60]){0,3}[a-zà-öø-ÿĀ-ž]{0,3}-?",
                context.get(m[0], ""),
            )
            else m[0]
        ),
        text,
    )
    text = re.sub(
        r",\s+(?:The )?(?:Task Force|Working Group) on [A-Za-z -]{4,90}$", "", text
    )
    text = re.sub(
        r",\s+(?:Coalition|Alliance|Consortium) (?:Against|for|on) (?:[A-Z][a-z]+ ){1,5}[A-Z][a-z]+$",
        "",
        text,
    )
    text = text.replace("ı", "i")
    names = re.split(r",\s*(?:and\s+)?|\s+and\s+", text.rstrip(" ,"))
    if names[-1] in {"et al.", "et al", "editor", "editors", "eds", "ed"}:
        names.pop()
    if not names or not _PERSON.fullmatch(names[0]):
        return False
    return all(
        _PERSON.fullmatch(name)
        or re.fullmatch(
            r"(?:de|da|do|dos)\s+[A-Z][a-z]{2,25}\s+[A-Z][a-z]{2,25}\s+"
            r"(?:de|da|do|dos)\s+[A-Z][a-z]{2,33}\s+[A-Z]{1,4}",
            name,
        )
        for name in names[1:]
    )


def is_incomplete_author_list(text: str) -> bool:
    """Recognize only a numbered list of initials cut at the next column."""
    label = re.match(r"^\s*\[S?\d{1,4}\]\s*", text)
    if not label or len(text) > 1600:
        return False
    head, sep, tail = text[label.end() :].strip().rpartition(",")
    if not sep or (
        tail.strip()
        and not re.fullmatch(
            r"(?:[A-ZÀ-Þ]\.\s*){1,3}|\[\[PDF2ZH_FLOW_\d+\]\]", tail.strip()
        )
    ):
        return False
    names = re.split(r",\s*(?:and\s+)?", head.strip())
    return len(names) >= 3 and all(
        re.fullmatch(
            r"(?:[A-ZÀ-Þ]\.\s*-?\s*){1,4}(?:(?:van|von|de|del|der)\s+){0,3}"
            r"[A-ZÀ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{1,48}",
            re.sub(r"(?<=[a-z])-\s+(?=[a-z])", "", name),
        )
        for name in names
    )


def is_resolved_vancouver_fragment(text):
    """Only author/locator fields remain after the split work title is translated."""
    if "[[PDF2ZH_FLOW_" not in text or len(text) > 1200:
        return False
    marker = r"\[\[PDF2ZH_FLOW_\d+\]\]"
    authors = re.fullmatch(
        rf"\s*\d{{1,4}}\.\s+([^.;:?!]{{3,800}})\.\s+{marker}\s*",
        text,
    )
    if authors:
        return _byline(authors[1], {})
    return bool(
        re.fullmatch(
            rf"\s*{marker}[.?!]\s+[A-Z][A-Za-z &()'-]{{1,95}}\.\s+"
            rf"{_YEAR};\s*\d{{1,5}}(?:\(\d{{1,4}}\))?(?::\s*{_PAGES})?\.\s+"
            rf"DOI:\s*(?:{_LINK})\.?\s*",
            text,
        )
    )


def _container(text: str, has_year: bool) -> bool:
    text = " ".join(text.split())
    if has_year:
        # Numbered author-date citations may give an abbreviated supplement
        # page or a country, publisher and city in place of a journal volume.
        if re.fullmatch(r"[A-Z][a-z]{2,18}[A-Z][A-Za-z]{2,18} S\d{2,6}\.", text):
            return True
        if re.fullmatch(
            r",\s*(?:The )?[A-Z][a-z]{2,24}: [A-Z][A-Za-z&-]{2,30}, "
            r"(?:The )?[A-Z][A-Za-z-]{2,25}\.",
            text,
        ):
            return True
    elif (
        re.fullmatch(
            rf"[A-Z][a-z]{{2,32}}(?: (?:[A-Z][A-Za-z-]{{1,32}}|of|the|and|for)){{1,6}}"
            rf"\. {_YEAR}\.",
            text,
        )
        and len(re.findall(r"\b[A-Z]", text)) >= 2
    ):
        return True
    elif re.fullmatch(
        rf"[A-Z][A-Za-z ]{{4,64}}: a publication of the [A-Z][A-Za-z ]{{5,68}}\. "
        rf"{_YEAR};\s*\d{{1,4}}\(Suppl \d{{1,3}}\):\s*{_PAGES}\.",
        text,
    ):
        return True
    elif re.fullmatch(
        rf"[A-Z][A-Za-z ]{{5,86}}\. {_YEAR} [A-Z][a-z]{{2}} \d{{1,2}}:[a-z]{{2,10}}-\d{{4,10}}\.",
        text,
    ):
        return True
    if not has_year and re.fullmatch(
        rf"[A-Z][A-Za-z &'’-]{{1,59}} \[Internet\]\. {_YEAR}"
        rf"(?: \d{{1,2}}/\d{{1,2}}/\d{{2,4}})?\. Available from: {_LINK}\.?",
        text,
    ):
        # Check the optional access date before merging spaces in digits.
        return True
    # Fully justified narrow columns can space individual letters in a DOI.
    # Do not repair the printed string or change any title indices.
    text = re.sub(
        r"\bd\s+o\s+i\s*:\s*1\s*0\s*\.\s*[\d\s]+/\s*[\w./-]+$", "", text
    ).strip()
    text = re.sub(r"(?<=\d) +(?=\d)", "", text)
    text = re.sub(
        r"\b[A-Z](?: [a-z]){2,}(?= \d)", lambda m: m[0].replace(" ", ""), text
    )
    text = re.sub(r"(?<=\d) \.$", ".", text)
    without_link = _LOCATOR.sub("", _PUBMED.sub("", text))
    if not has_year:
        if re.fullmatch(
            rf"[A-Z][A-Za-z &'’.-]{{2,89}} \({_YEAR}\)\. {_YEAR};\s*"
            rf"\d{{1,5}}(?:\(\d{{1,3}}\))?:{_PAGES}\.?",
            without_link,
        ):
            return True
        # Some electronic articles identify the issue and DOI but have no
        # page range. A bare number or a prose date is insufficient.
        if re.fullmatch(
            rf"[A-Z][A-Za-z &'()-]{{2,90}}\. {_YEAR};\d{{1,5}}\(\d{{1,4}}\)\.",
            without_link,
        ) and has_vancouver_doi_tail(". " + text):
            return True
        # Page-only Vancouver records can omit both volume and issue.
        # Require the printed "pp." or a real locator after a full year.
        paged = re.fullmatch(
            rf"([A-Z][A-Za-z&' -]{{2,90}})\.\s+{_YEAR}\.(?: pp?\.\s+({_PAGES})\.)?",
            without_link,
        )
        if (
            paged
            and (paged[2] or text != without_link)
            and all(
                w[0].isupper() or w in {"of", "the", "and", "for", "on", "in", "&"}
                for w in paged[1].split()
            )
        ):
            return True
    if has_year:
        # Some source text layers map the opening issue parenthesis to
        # a semicolon. Never edit the displayed volume or issue.
        without_link = re.sub(r"(?<=\d);(?=\d{1,3}\):)", "(", without_link)
    elif re.fullmatch(
        rf"[A-Z][A-Za-z ,:’&\-]{{3,125}}\. {_YEAR}:\s*{_PAGES}\.?",
        without_link,
    ):
        return True
    journal = _JOURNAL.fullmatch(without_link)
    if journal:
        # Journal names are not necessarily in title case. Confirm the
        # complete volume:pages plus a year on one side of the work title.
        return bool(
            (has_year or journal["year"])
            and re.match(r"[A-ZÀ-Þ]", journal["name"])
            and journal["name"].count("(") == journal["name"].count(")")
        )
    if not has_year:
        # Book or chapter citations following a surname/initials byline.
        # A colon in the title alone cannot supply a publisher and a year.
        publication = re.sub(rf"\s+Available from:\s+{_LINK}\.?$", "", text)
        publication = re.sub(
            r"(?<=\.) Volumes [IVXLCDM]{1,7} (?:and|to) [IVXLCDM]{1,7}\.$",
            "",
            publication,
        )
        # Early online publication can provide a page range without a
        # volume. A single number is ambiguous with a report or an issue.
        if re.fullmatch(
            rf"[A-Z][A-Za-z &-]{{2,88}}\. {_YEAR}; \d{{1,6}}\s*[-–−]\s*\d{{1,6}}\.",
            text,
        ) and re.search(r"\b(?:Journal|Review|Proceedings|Letters)\b", text):
            return True
        chapter = re.fullmatch(
            r"In:?\s+([^.:;]{3,150}), editors?\.\s+[^.;]{4,200}\.\s+"
            r"[A-Z][A-Za-z ,'-]{1,50}:\s+[A-Z][A-Za-z &'-]{1,90};\s+"
            rf"(?:{_YEAR}|in press)\.(?:\s+pp?\.?\s+{_PAGES}\.)?",
            text,
        )
        if chapter and _byline(chapter[1], {}):
            return True
        if re.fullmatch(
            rf"(?:[A-Z][A-Za-z ,.-]{{1,45}}:\s+)?[A-Z][A-Za-z ,&’–-]{{2,96}};\s+{_YEAR}\.",
            publication,
        ) and re.search(
            r"\b(?:[Pp]ress|Institute|University|Publishing|Publishers?|Books|Nations)\b",
            publication,
        ):
            return True
        if re.fullmatch(
            rf"In: [^;]{{8,280}};\s*{_YEAR}\. pp?\. {_PAGES}\.", text
        ) and re.search(
            r"\b(?:Pro-?ceedings|Conference|Congress|Workshop)\b|,\s+editors?\.\s+[A-Z]",
            text,
        ):
            return True
        if re.fullmatch(
            rf"[A-Z][A-Za-z &-]{{1,40}} (?:Univ\.|University), "
            rf"[A-Z][A-Za-z &.,-]{{3,110}};\s+[A-Z][A-Za-z &,.-]{{3,90}};\s+{_YEAR}\.",
            text,
        ):
            return True
        return bool(
            re.fullmatch(
                rf"(?:[A-Z][A-Za-z ,:’&\-]{{3,100}}\. )?"
                rf"[A-Z][A-Za-z ,.;’\-]{{1,45}}: [A-Z][A-Za-z ,&’\-]{{1,64}}; "
                rf"{_YEAR}\.(?: pp?\. {_PAGES}\.)?",
                without_link,
            )
            or re.fullmatch(
                rf"[A-Z][A-Za-z ,.-]{{1,45}}: [A-Z][A-Za-z &-]{{1,65}}, {_YEAR}\.",
                without_link,
            )
        )
    if without_link != text and re.fullmatch(r"[A-Z][A-Za-z& -]{2,55}\.", without_link):
        return True
    if re.fullmatch(rf"[A-Z][A-Za-z &'’-]{{1,95}}\.\s+pp?\.?\s+{_PAGES}\.", text):
        name = text.partition(".")[0]
        if re.search(r"\b(?:Journal|journal|Review|Studies)\b", name) or all(
            w[:1].isupper() and len(w) > 2 for w in name.split()
        ):
            return True
    if re.fullmatch(
        rf"[A-Z][\w &-]{{2,65}}\s+(?:Forum|Conference|Congress|Symposium)\s+{_YEAR}\s+Paper\s+{_PAGES}\.",
        text,
    ):
        return True
    if re.fullmatch(
        r"(?:[A-Z][A-Za-z &-]{0,30} )?Journal of [A-Z][A-Za-z &-]{1,60} "
        r"\d{1,4}:\s*\d{1,6}\.\d{1,4}\s*[-–−]\s*\d{1,8}\.",
        text,
    ):
        return True
    if re.fullmatch(r"[A-Z][A-Za-z &-]{2,86}\.", text) and re.search(
        r"\b(?:Studies|Review|Journal|Transactions) of (?:the )?[A-Z]", text
    ):
        return True
    if re.fullmatch(
        r"[A-Z][a-zA-Z ,.-]{2,45}:\s+[A-Z][A-Za-z &-]{1,48} [A-Z]\. [A-Z][a-z-]{2,30}\.",
        text,
    ):
        return True
    if re.fullmatch(
        r"In [A-Z][\w ,.‘’'-]{3,100}, eds?\.\s+[^.;]{5,150}\. "
        r"\d+(?:st|nd|rd|th) Edition\. [A-Z][A-Za-z -]{2,38} \([A-Z]{2}\): "
        r"[A-Z][A-Za-z &-]{2,60} Press\.",
        text,
    ):
        return True
    if re.fullmatch(rf"[A-Z][\w &'’,-]{{2,130}}:\s*{_PAGES}\.?", text) and (
        re.search(r"\b(?:Proc(?:eedings)?|Conference|Congress)\b", text)
        or all(
            w[0].isupper() or w in {"of", "and", "the", "in", "on"}
            for w in text.partition(":")[0].split()
        )
    ):
        return True
    if re.fullmatch(
        r"[A-Z][a-zA-Z -]{1,38}, [A-Z][a-zA-Z -]{1,38}\. \d{1,5} p\.", text
    ):
        return True
    if re.fullmatch(r"In: [^:;]{2,180}, editors?[.;:] [^{}\[\]]{3,350}\.", text):
        return True
    if re.fullmatch(
        r"(?:[A-Z][\w -]{1,55}, )?[A-Z][A-Za-z .,;-]{1,48}: "
        r"[A-Z][A-Za-z&, -]{1,100}\.(?: \d{1,5}(?: p)?\.)?",
        text,
    ):
        return True
    if re.fullmatch(
        r"(?:[A-Z][A-Za-z &-]{1,90}(?:Press|Organi[sz]ation|Programme|Group|"
        r"Statistics|Indicators|Institute|International|Publishers?)|"
        r"Elsevier|Springer|Wiley|(?:[A-Z][A-Za-z -]+ )?Journal of [A-Z][\w &-]+)"
        r"\.(?: \d{1,6}(?:[-–]\d{1,6})?(?: p)?\.)?",
        text,
    ):
        return True
    if re.fullmatch(
        r"(?:[A-Z][a-zA-Z&-]+(?: [a-zA-Z&-]+){0,7}|[a-z][A-Z][a-z]+) \d{1,4}\.",
        text,
    ) and re.search(
        r"(?i:\b(?:journal|scientist|reviews?|reports?|proceedings|communication[s]?|"
        r"procedia|plos|mbio|science|nature|medicine|biology|research)\b)",
        text,
    ):
        return True
    if re.fullmatch(
        r"Proc(?:eedings)?\.? [A-Za-z0-9, &-]{5,120}, pp?\. " + _PAGES + r"\.?",
        without_link,
    ):
        return True
    if re.fullmatch(
        r"[A-Z][A-Za-z -]{1,45}: [A-Z][A-Za-z& -]{1,55}\.(?: \d{1,5} p\.)?", text
    ):
        return True
    if re.fullmatch(
        rf"[A-Z][A-Za-z &-]{{2,60}}(?:White Paper|Report)\. Available: {_LINK}\.?"
        r"(?: Accessed [A-Z][a-z]+ \d{4}\.)?",
        text,
    ):
        return True
    return bool(
        re.fullmatch(
            r"In: .{3,220}?, eds?\. .{5,260}\. pp?\.? " + _PAGES + r"\.?", text
        )
    )


def is_subscript_venue(venue, tail):
    """Verify the full locator when only a subscript should stay in a title."""
    field = re.fullmatch(
        rf"(?P<name>[A-Z][A-Za-z .&-]{{2,80}}?){_YEAR}"
        rf"(?:,\s*(?P<volume>\d{{1,5}})(?:,\s*(?P<pages>{_PAGES}))?)?",
        venue,
    )
    if not field or not re.search("[a-z]{2,}", field["name"]):
        return False
    if field["pages"]:
        return bool(re.match(r"\.\s*\[CrossRef\]", tail))
    if field["volume"]:
        return bool(re.match(rf",\s*{_PAGES}\.", tail))
    return bool(re.match(r",\s*\{v\d+\}\.\s*\[CrossRef\]", tail))


def _semicolon_byline_title(body, context):
    """Title between inverted initials and a complete publisher locator."""
    name = r"[A-ZÀ-Þ][\w’'-]{1,46},\s*(?:[A-Z]\.){1,4}(?:,\s*(?:Jr|III|II))?"
    authors = re.match(rf"(?:{name};\s*){{0,36}}(?:{name}|et al\.)\s+", body)
    if not authors:
        return None
    publication = body[authors.end() :]
    book = re.fullmatch(
        rf"(?P<title>[A-Z][A-Za-z ,&:'’-]{{10,210}}),\s*\d+(?:st|nd|rd|th) ed\.; "
        rf"[A-Z][\w &-]{{1,50}} Press:\s+[^.;]{{3,110}},\s+{_YEAR}\.(?: \[CrossRef\])?",
        publication,
    )
    if book:
        return book["title"]
    material = re.fullmatch(
        r"(?P<title>[^.;!]{8,240}\b(?:[A-Z][a-z]?){2,8}(?P<index>\{v\d+\}))\.\s+"
        rf"(?P<venue>\{{v\d+\}})(?P<tail>(?:,\s*(?:{_PAGES}|\{{v\d+\}}))?"
        r"\.\s*(?:\[CrossRef\])?(?: \[PubMed\])?)",
        publication,
    )
    if (
        material
        and context.get(material["index"], "").isdecimal()
        and is_subscript_venue(context.get(material["venue"], ""), material["tail"])
    ):
        return material["title"]
    dated = re.fullmatch(
        r"(?P<title>[^.;!?]{9,310})\.\s+"
        r"(?P<venue>[A-Z][A-Za-z &-]{1,85})\s+"
        rf"{_YEAR},\s*(?P<fields>\{{v\d+\}})\.",
        publication,
    )
    if (
        dated
        and re.fullmatch(
            rf"\d{{1,5}},{_PAGES}\.https?://(?:dx\.)?doi\.org/10\.\d{{4,9}}/\S+",
            context.get(dated["fields"], ""),
            re.I,
        )
        and re.search(
            r"\b(?:journal|reviews?|science|technology|physics|chemistry|letters)\b",
            dated["venue"],
            re.I,
        )
    ):
        return dated["title"]
    site = re.fullmatch(
        rf"(?P<title>[A-Z][^.;,]{{6,190}}),\s+{_YEAR}\.\s+(?i:available at):\s+"
        r"(?P<link>(?:\{v\d+\}\s*){1,4})\.",
        publication,
    )
    if site:
        link = "".join(context.get(token, token) for token in site["link"].split())
        if re.fullmatch(r"https?://[\w.-]+\.[a-z]{2,14}/[^\s{}]*", link, re.I):
            return site["title"]
    return None


def _initialled_publication_title(body):
    """Separate locations, edition fields and proceedings from a work title."""
    person = (
        r"(?:[A-Z][a-z]{2,26}\s+)?(?:[A-Z]\.\s*){1,4}(?:(?:van|von|der|de|del|da)\s+){0,3}"
        r"[A-ZÀ-Þ][\w'’\-]{1,56}(?:\s+[A-Z]\.)?"
    )
    author = re.match(
        rf"{person}(?:(?:,\s+(?:and\s+)?|\s+and\s+){person}){{0,44}}"
        r"(?:,?\s+and\s+[A-ZÀ-Þ][a-zà-ÿ'’\-]{1,35}\s+[A-ZÀ-Þ][\w'’\-]{1,40})?"
        r"(?: et al\.)?,\s+",
        body,
    )
    if not author:
        return None
    rest = body[author.end() :]
    # Bibliography exports occasionally switch from initials to unabbreviated
    # given names in the middle of a long author list. Consume the remaining
    # names only when they end with a conjunction and an unambiguous author.
    if body[: author.end()].count(",") >= 2:
        full_name = (
            r"[A-ZÀ-Þ][a-zà-ÿ'’\-]{1,38}\s+(?:[A-Z]\.\s+){0,3}"
            r"[A-ZÀ-Þ][\w'’\-]{1,48}"
        )
        more = re.match(
            rf"(?:{full_name},\s+){{1,36}}and\s+{full_name},\s+(?=[A-Z][a-z]{{2,}})",
            rest,
        )
        if more:
            rest = rest[more.end() :]
    publication = re.fullmatch(
        r"(?P<title>[^;]{5,332}?),\s+(?:"
        # Place-qualified journals, including an embedded comma in the city.
        r"[A-Z][a-zA-Z &-]{2,39} \([A-Z][a-zA-Z -]{1,39}(?:, (?:[A-Z]\.){1,4})?\) "
        rf"\d{{1,4}}, {_PAGES} \({_YEAR}\)"
        # Lecture notes with no printed volume and article-number journals.
        rf"|[A-Z][A-Za-z .&-]{{1,45}} Lect\. Notes, \d{{1,5}} \({_YEAR}\)"
        rf"|(?:[A-Z][a-z]{{0,9}}\. ){{2,6}}\({_YEAR}\) [A-Z]\d{{4,10}}"
        # Some publisher records put the series volume after the edition.
        rf"|\d{{1,2}}(?:st|nd|rd|th) ed\., [A-Z][A-Za-z &'’-]{{3,95}} Vol\. \d{{1,3}} "
        rf"\([A-Z][A-Za-z &.-]{{1,59}}, [A-Z][A-Za-z .-]{{1,49}}, {_YEAR}\)"
        rf"|in [A-Z0-9][\w &'’-]{{4,120}} \([A-Z][A-Za-z &.-]{{1,59}}, "
        rf"[A-Z][A-Za-z .-]{{1,49}}, {_YEAR}\), Chap\. \d{{1,3}}, pp\. {_PAGES}"
        rf"|(?:[A-Z][a-z]{{0,9}}\. ){{2,5}}\d{{1,4}}, {_PAGES} \({_YEAR}\)"
        rf"|(?:[A-Z][a-z]{{1,9}}\. ){{2,5}}[A-Z] \d{{1,4}}, {_PAGES} \({_YEAR}\)"
        r")\.",
        rest,
    )
    if not publication:
        return None
    title = publication["title"]
    if (
        len(re.findall(r"[a-z]{2,}", title)) < 2
        or re.search(r"\b(?:doi|arXiv)\b|https?://|, [A-Z]\. |[.;]\s+[A-Z]", title)
        or body.count(title) != 1
        or title.count("(") != title.count(")")
    ):
        return None
    return title


def _compact_vancouver_title(body, context):
    """Handle compact online, proceedings and issue-only publication tails."""
    author, stop, rest = body.partition(". ")
    if not stop or not (
        _byline(author, context) or re.fullmatch("[A-Z]{3,12}", author)
    ):
        return None
    site = re.fullmatch(
        rf"(?P<title>[A-Z][^.!?;]{{5,198}})\s+{_YEAR}\.\s+Available(?: from)?:\s+{_LINK}\.?",
        rest,
    )
    if site and len(site["title"].split()) >= 2:
        return site["title"]
    book = re.fullmatch(
        rf"(?P<title>[A-Z][^:;.!?]{{9,149}}):\s+(?:McGraw-Hill|Elsevier|Springer|"
        rf"John Wiley & Sons|Oxford University Press|Cambridge University Press);\s*{_YEAR}\.",
        rest,
    )
    if book and len(book["title"].split()) >= 3:
        return book["title"]
    title, dot, fields = rest.partition(". ")
    if (
        dot
        and re.fullmatch(r"[A-Z][A-Za-z-]{1,32}\s+[Mm]anual", title)
        and re.fullmatch(
            rf"[A-Z][A-Za-z -]{{2,55}}, [A-Z]{{2}}: (?:The )?(?:Institute|Society|Center) for [A-Za-z -]{{3,90}}\. {_YEAR}\.",
            fields,
        )
    ):
        return title
    if not dot or not 10 <= len(title) <= 285 or len(title.split()) < 3:
        return None
    if re.search(r"[\[\];]|https?://|\b(?:PMID|doi|arXiv):", title):
        return None
    if re.fullmatch(
        rf"(?:[A-Z][A-Za-z-]+ ){{1,9}}(?:General )?Technical Report [A-Z]{{2,6}}(?:-[A-Z]{{2,6}})?-\d{{1,6}}\s+{_YEAR}\.",
        fields,
    ):
        return title
    if re.fullmatch(
        rf"[A-Z][A-Za-z .&-]{{2,80}}\.\s+{_YEAR};\s*Special Issue No\.\s*\d{{1,3}}:\s*{_PAGES}\.",
        fields,
    ):
        return title
    accented = re.fullmatch(
        rf"[A-Z][a-z]{{2,24}}(\{{v\d+\}})[a-z]{{2,24}}\.\s+{_YEAR};\s*\d{{1,4}}\(\d{{1,3}}\):\s*{_PAGES}\.",
        fields,
    )
    if accented and context.get(accented[1], "").strip() in {"´", "ˇ", "˘", "¨", "ˆ"}:
        return title
    if re.fullmatch(
        rf"[A-Z][A-Za-z &.'-]{{3,80}}\.\s+{_YEAR};\s*\d{{1,4}}\(\d{{1,3}}\):\s*{_LINK}\.?",
        fields,
    ):
        return title
    if re.fullmatch(
        rf"[A-Z][A-Za-z -]{{1,38}},\s+[A-Z]{{2}}:\s+[A-Z][A-Za-z &/'-]{{4,84}};\s*{_YEAR}\.",
        fields,
    ):
        return title
    if re.fullmatch(
        rf"[A-Z][A-Za-z]{{3,30}}:\s+\d{{1,3}}(?:st|nd|rd|th) Annual "
        rf"[A-Za-z &\-]{{5,90}}Conference\.\s*{_YEAR}:\d+[–-]\d+\.",
        fields,
    ):
        return title
    chapter = re.fullmatch(
        rf"In:\s+(?P<editors>[^.;]{{3,126}}),\s+editors?\.\s+[^;]{{8,300}}"
        rf"Proceedings of[^;]{{5,275}};\s*{_YEAR}\.",
        fields,
    )
    if chapter and _byline(chapter["editors"], context):
        return title
    if author.endswith((", editors", ", editor")) and re.fullmatch(
        rf"(?:[A-Z]{{3,12}}|[A-Z][A-Za-z -]{{5,60}} \([A-Z]{{2,12}}\) "
        rf"\d{{1,3}}(?:st|nd|rd|th) Confer-?\s*ence: [A-Z][A-Za-z &-]{{8,115}}); {_YEAR}\.",
        fields,
    ):
        return title
    if re.fullmatch(
        r"[A-Z][A-Za-z -]{2,70}(?:: (?:Journal of (?:the )?)?[A-Z][A-Za-z -]{4,90})?\. "
        rf"{_YEAR}\(\d{{1,6}}:\s*\)(?::{_PAGES})?\.",
        fields,
    ):
        return title
    if re.fullmatch(
        rf"[A-Z][A-Za-z ]{{3,65}} Part [A-Z]: (?:[A-Z][a-z]+ ){{1,5}}[A-Z][a-z]+\. {_YEAR}\.",
        fields,
    ):
        return title
    return None


def numbered_series_title(entry):
    """Identify a complete preprint or numbered chapter, including its tail."""
    if len(entry) > 1100 or not re.match(r"^\s*\d{1,4}\.\s+", entry):
        return None
    person = r"[A-ZÀ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{1,40},\s*(?:[A-Z]\.\s*){1,4}"
    lead = rf"\s*\d{{1,4}}\.\s+(?:{person},\s+){{0,15}}{person}"
    title = r"(?P<title>[A-Z][A-Za-z0-9 '’\-]{5,166})"
    hit = re.fullmatch(
        lead
        + rf":\s+{title}\.\s+arXiv:\d{{4}}\.\d{{4,5}}(?:v\d+)?\s+\(20\d{{2}}\)\.?\s*",
        entry,
    ) or re.fullmatch(
        lead + rf"\d{{1,3}}\.\s+{title},\s+pp\.\s*\d{{1,4}}[–-]\d{{1,4}}\.\s+"
        r"(?:John Wiley & Sons(?:, Ltd)?|Springer(?: Nature)?|Elsevier|(?:Oxford|Cambridge) University Press),\s+"
        r"(?:\[\[PDF2ZH_FLOW_\d+\]\]|https://doi\.org/10\.\d{4,9}/\S+)\s+\((?:19|20)\d{2}\)\.?\s*",
        entry,
    )
    if hit and len(hit["title"].split()) >= 2 and entry.count(hit["title"]) == 1:
        return hit["title"]
    return None


def journal_work_title(
    entry: str, formula_context: dict[str, str] | None = None
) -> str | None:
    """Recognize a full title between a verified byline and publication tail.

    Supports parenthesized publication years and Vancouver-style years
    following the journal. A question inside a two-sentence title is kept.
    Return only original substrings; ambiguous or unnumbered entries fall
    through to the other reference handlers.
    """
    if len(entry) > 2400 or not (label := _NUMBER.match(entry)):
        return None
    series_title = numbered_series_title(entry)
    if series_title:
        return series_title
    body = entry[label.end() :].strip()
    # Numbered surname-first references may cite an abbreviated journal
    # followed by its named series (e.g. "J. Opt. B: Quantum Semiclass.
    # Opt."). The colon is internal to the venue. Include Latin Extended
    # letters in surnames and keep every author/initial in the prefix.
    name = r"[A-ZÀ-Þ\u0100-\u024F][A-Za-zÀ-ÖØ-öø-ÿ\u0100-\u024F’'-]{1,45},\s*(?:[A-Z]\.\s*){1,4}"
    series = re.fullmatch(
        rf"(?:{name},\s*){{0,14}}{name}&\s+{name}"
        r"(?P<title>[A-Z][A-Za-z0-9’' ,\-]{10,180})\.\s+"
        r"J\.\s+(?:[A-Z][a-z]{1,14}\.\s+){1,4}[A-Z]:\s+"
        r"(?:[A-Z][A-Za-z]{1,20}\.?\s+){2,6}\d{1,4},\s*"
        r"\d{2,7}(?:[–-]\d+)?\s*\((?:19|20)\d{2}\)\.?",
        body,
    )
    if (
        series
        and len(series["title"].split()) >= 3
        and entry.count(series["title"]) == 1
    ):
        return series["title"]
    if entry.lstrip()[0].isdigit() and (
        compact := _compact_vancouver_title(body, formula_context or {})
    ):
        if entry.count(compact) == 1:
            return compact
    # Report series can put an editor's agency after the report number
    # and concatenate the city and year at the end of the entry.
    civic = re.fullmatch(
        r"(?:Mayor|City|Council|Department) of [A-Z][A-Za-z-]{2,30}\. "
        r"(?P<title>[A-Z][^.;]{4,126} Report \d{1,4})\. In: "
        rf"[A-Z][A-Za-z .-]{{1,40}}, editor\. [A-Z][A-Za-z -]{{2,34}}{_YEAR}\.",
        body,
    )
    if civic and entry.count(civic["title"]) == 1:
        return civic["title"]
    if entry.lstrip().startswith("[") and (
        title := _initialled_publication_title(body)
    ):
        return title
    context = formula_context or {}
    if (context or " ed.;" in body) and (
        title := _semicolon_byline_title(body, context)
    ):
        if len(title.split()) >= 2 and entry.count(title) == 1:
            return title

    # A date or its closing parenthesis may be in the same protected
    # run as an accent on the final author's name. Expand only this
    # classification copy and only return a literal span of the input.
    def date_field(match):
        value = context.get(match[0], "")
        if value == ")" and re.search(rf"\({_YEAR}$", body[: match.start()]):
            return value
        suffix = re.fullmatch(rf"[´¨]([A-Z]{{1,3}})\(({_YEAR})\)", value)
        if suffix:
            return f" {suffix[1]} ({suffix[2]})"
        return match[0]

    classified = re.sub(r"\{v\d+\}", date_field, body)
    if classified != body:
        title = journal_work_title(label[0] + classified)
        if title and entry.count(title) == 1:
            return title
    inverted = re.match(
        r"^(?:[A-ZÀ-Þ][\w’'-]{1,50},\s+(?:[A-Z]\.\s*){1,4}\s*(?:&\s*)?){1,5}",
        body,
    )
    if inverted:
        publication = body[inverted.end() :]
        # Two compact journal formats omit all full stops in the venue.
        # Require the complete final volume, range and year in addition
        # to inverted names. A subtitle cannot supply that evidence.
        plain_venue = re.fullmatch(
            r"(?P<title>[A-Z][^.;!?]{8,295})\.\s+"
            r"(?P<venue>(?:[A-Z][A-Za-z-]{1,26}\s+){1,5}[A-Z][A-Za-z-]{1,26})"
            rf"\s+\d{{1,4}},\s*\d{{1,7}}\s*[–−-]\s*\d{{1,7}}\s+\({_YEAR}\)\.",
            publication,
        )
        if (
            plain_venue
            and len(plain_venue["title"].split()) >= 3
            and re.search(r"\b[a-z]{2,}\b", plain_venue["title"])
            and entry.count(plain_venue["title"]) == 1
        ):
            return plain_venue["title"]
        chapter = re.fullmatch(
            rf"([^.;]{{8,260}})\s+Ch\.\s+\d{{1,3}}\s+"
            rf"\([A-Z][A-Za-z .&-]{{2,68}} Press,\s+{_YEAR}\)\.",
            publication,
        )
        if chapter and len(chapter[1].split()) >= 3:
            return chapter[1]
        # Tightly justified publisher text may provide no word space
        # before the journal or volume number. Keep the byline and all
        # locators outside the title irrespective of that missing space.
        compact = re.fullmatch(
            rf"([^.;]{{8,260}})\.(?:[A-Z][a-z]{{0,12}}\.\s*){{2,8}}"
            rf"\d{{1,5}},\s*{_PAGES}\s+\({_YEAR}\)\.",
            publication,
        )
        if compact and len(compact[1].split()) >= 3:
            return compact[1]
    # Compact references can omit volume and pages when the DOI is present.
    # Confirm both the initials and et al. before accepting the abbreviated
    # journal, and anchor the final year to the end of this entry.
    abbreviated = re.fullmatch(
        r"[A-ZÀ-Þ][A-Za-zÀ-öø-ÿ’'-]{1,55},\s+(?:[A-Z]\.\s*){1,4}et al\.\s+"
        r"(?P<title>[A-Z][^.;?!]{8,290})\.\s+"
        r"(?P<venue>(?:[A-Z][a-z]{0,15}\.\s+){2,7})"
        rf"(?:{_LINK}|\d{{1,4}},\s+{_PAGES})\s+\({_YEAR}\)\.",
        body,
    )
    if (
        abbreviated
        and len(abbreviated["title"].split()) >= 3
        and re.search(r"[a-z]{2,}\.", abbreviated["venue"])
        and entry.count(abbreviated["title"]) == 1
    ):
        return abbreviated["title"]
    dated = re.search(rf"\s+\({_YEAR}(?:/{_YEAR})?\)\.?\s+", body)
    if dated and re.match(rf"{_YEAR};\s*\d", body[dated.end() :]):
        # A second date before a volume/issue identifies a journal title
        # qualified by its founding year rather than an author/date byline.
        dated = None
    if not dated and body.endswith(("In press.", "Under review.")):
        # The period after the last initial can touch the title directly.
        # Certify the entire byline, venue and publication status.
        pending = re.fullmatch(
            r"(?P<names>[^.;:?!]{3,260})\.\s*(?P<title>[A-Z][^.;?!]{5,300})\.\s+"
            r"(?P<journal>[A-Z][A-Za-z, &-]{3,100})\. (?:In press|Under review)\.",
            body,
        )
        if (
            pending
            and _byline(pending["names"], formula_context or {})
            and re.search(r"\s", pending["title"])
            and all(
                w[0].isupper() or w in {"of", "the", "and", "in", "on", "&"}
                for w in pending["journal"].split()
            )
        ):
            return pending["title"]
        return None
    if dated:
        prefix = body[: dated.start()]
        tail = body[dated.end() :]
    else:
        if not re.search(
            rf"(?:\b{_YEAR}\s*[;:,]|[;,:]\s*{_YEAR}\.|; in press\.$|"
            rf"\[Internet\]\.\s+{_YEAR}(?:\s+\d{{1,2}}/\d{{1,2}}/\d{{2,4}})?\.\s+Available from:|"
            rf"\.\s+{_YEAR}(?:\.| [A-Z][a-z]{{2}} \d{{1,2}}:[a-z]{{2,10}}-\d{{4,10}}\.)$|"
            rf"\.\s+{_YEAR}\.\s+(?:pp?\.\s+\d|https?://|\[\[PDF2ZH_FLOW_)|"
            rf"[A-Z][a-z]{{2,}}{_YEAR}(?:\.|\s+\[cited ))",
            body,
        ):
            return None
        stop = re.search(r"\.\s+", body)
        if not stop:
            return None
        prefix = body[: stop.start()]
        tail = body[stop.end() :]
    organization = re.fullmatch(
        r"(?:[A-Z]{2,12}|[A-Z][\w.& -]{1,68} (?:Bank|Office|Congress|Bureau|"
        r"Department|Agency|Council|Division|Institute|Foundation|Secretariat|"
        r"Nations|Board|Consulting)|"
        r"[A-Z][a-z]{2,}[A-Z]{3,}\s+[A-Z][a-z]{2,})",
        prefix,
    )
    agency = re.fullmatch(
        r"of [A-Z][a-z]+ [A-Z]{2,5}, [A-Z][a-z]+ [A-Z]", prefix
    ) and re.search(rf"\.\s+[A-Z][A-Za-z ]+;\s*{_YEAR}\. Available from:", tail)
    if not (organization or agency or _byline(prefix, formula_context or {})):
        return None
    if dated:
        report = re.fullmatch(
            r"([A-Z][^.;]{12,240}): [A-Z]{2,8} [A-Z][A-Za-z -]{2,40} "
            r"(?:Technical Paper|Research Report|Working Paper)\.",
            tail,
        )
        if report:
            return report[1]
        # Missing title-final periods can be recovered only for a full
        # volume/pages tail with a recognizable, qualified journal name.
        journal = re.fullmatch(
            rf"(.{{12,255}}?) ((?:(?:North|South|East|West|Central) )?"
            rf"[A-Z][a-z]{{2,}}(?:an|ese|ish) Journal of [A-Z][A-Za-z &-]{{2,66}} "
            rf"\d{{1,4}}:\s*{_PAGES}\.)",
            tail,
        )
        if journal and not re.search(r"[.;] |https?://", journal[1]):
            return journal[1]
    else:
        # Inverted catalogues can omit a venue entirely, leaving just
        # the year and the semicolon where the volume normally begins.
        title_only = re.fullmatch(rf"([A-Z][A-Za-z’' -]{{8,186}})\. {_YEAR};\.", tail)
        if title_only and re.search(r"\b(?:in|of|for|on)\b", title_only[1]):
            return title_only[1]
        parenthesized = re.fullmatch(
            rf"([A-Z][a-z]{{4,32}})\s+\(\s*[A-Z][A-Za-z ,.-]{{1,45}}:\s+"
            rf"[A-Z][A-Za-z &,-]{{2,70}}\);\s*{_YEAR}\.",
            tail,
        )
        if parenthesized:
            return parenthesized[1]
    if organization and not dated:
        # Agency reports may list only the city and date. Some PDF text
        # layers concatenate the city with the year. Never edit either.
        department = re.fullmatch(
            rf"(?P<title>[A-Z][^.;]{{8,220}})\.\s+(?:Department|Ministry|Office) of "
            rf"[A-Z][A-Za-z &-]{{2,90}},\s+[A-Z][A-Za-z &-]{{2,60}} (?:Division|Office|Unit):\s*{_YEAR}\.",
            tail,
        )
        if department and len(department["title"].split()) >= 3:
            return department["title"]
        report = re.fullmatch(
            rf"(?P<title>[A-Za-z0-9][^.;]{{6,215}})\.\s+"
            rf"[A-Z][a-z]+(?: [A-Z][a-z]+){{0,2}}(?:\s*:\s*|(?=\d)){_YEAR}\.",
            tail,
        )
        site = re.fullmatch(
            rf"(?P<title>[A-Z][^.;]{{6,215}})\s+[A-Z][a-z]{{2,}}{_YEAR}\s+"
            rf"\[cited [^\]]{{4,40}}\]\.\s+Available from:\s*{_LINK}\.?",
            tail,
        )
        if report or site:
            title = (report or site)["title"]
            if len(title.split()) >= 3 and entry.count(title) == 1:
                return title
    if not organization and not dated:
        single = re.fullmatch(
            rf"([A-Z][a-z]{{5,36}})\.\s+[A-Z][A-Za-z ,.-]{{1,45}}:\s+"
            rf"[A-Z][A-Za-z &-]{{2,65}} Press;\s*{_YEAR}\.",
            tail,
        )
        if single and entry.count(single[1]) == 1:
            return single[1]
    # A book's final colon may introduce a publisher after an earlier
    # subtitle. A semicolon before a named editor is a second common form.
    book = re.fullmatch(rf"(.{{8,290}}): [A-Z][A-Za-z &-]{{2,58}};\s*{_YEAR}\.", tail)
    if book and "." not in book[1] and book[1].count(":") == 1:
        return book[1]
    editor = re.fullmatch(
        r"([^;]{8,290}); [A-Z][a-zA-Z’'-]+ [A-Z]{1,4}, editors?: "
        r"[^.!?]{3,110}\. \d{1,5} p\.",
        tail,
    )
    if dated and editor:
        return editor[1]
    for boundary in re.finditer(r"[.?!]\s+", tail):
        title = tail[: boundary.start()].strip()
        if (
            len(re.findall(r"[A-Za-z]{2,}", title)) < 2
            or re.search(r"\[\[PDF2ZH_|https?://|\bdoi:|\bPMID:|\d{4}\s*;", title)
            or entry.count(title) != 1
        ):
            continue
        if _container(tail[boundary.end() :], bool(dated)):
            return title
    return None
