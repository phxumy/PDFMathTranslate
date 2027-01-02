"""Guarded typography fixes for the glyph streams written by Next 2.10.2."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

import pymupdf

from pdf2zh.identity_layout import is_marked_byline
from pdf2zh.precise_links import restore_precise_links


@dataclass(frozen=True)
class FastRepair:
    """Preservation notices follow only the Fast pages actually imported."""

    pdf: bytes
    preserved: tuple[tuple[int, int, str], ...]


def _canonical_cmap(data):
    """Normalize only the destination of a single-character ToUnicode entry."""

    def canonical(match):
        value = chr(int(match[2], 16))
        normalized = unicodedata.normalize("NFC", value)
        if normalized == value or len(normalized) != 1 or ord(normalized) > 0xFFFF:
            return match[0]
        return match[1] + f"<{ord(normalized):04x}>".encode()

    def block(match):
        return re.sub(
            rb"(?im)^([ \t]*<[0-9a-f]+>[ \t]+)<(f[9a][0-9a-f]{2})>(?=\s*$)",
            canonical,
            match[0],
        )

    return re.sub(rb"(?s)\bbeginbfchar\b.*?\bendbfchar\b", block, data)


def _fix_cjk_text(doc):
    """Leave outlines, source fonts and code-space ranges unchanged."""
    seen = set()
    for page in doc:
        for font, _, _, name, resource, encoding, *_ in page.get_fonts(full=True):
            if (
                encoding != "Identity-H"
                or not resource.startswith(("SourceHanSerifCN-", "SourceHanSansCN-"))
                or "Source Han " not in name
            ):
                continue
            kind, ref = doc.xref_get_key(font, "ToUnicode")
            if kind != "xref" or ref in seen:
                continue
            seen.add(ref)
            xref = int(ref.split()[0])
            old = doc.xref_stream(xref)
            if old:
                new = _canonical_cmap(old)
                if new != old:
                    doc.update_stream(xref, new)


def _key(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", text))


def _candidates(page, translations):
    """Find centred, multiline headings and short labels in dense tables."""
    for block in page.get_text("dict", flags=0)["blocks"]:
        lines = block["lines"]
        x0, top, x1, bottom = block["bbox"]
        if (
            page.number <= 1
            and len(lines) == 2
            and bottom < page.rect.height * 0.3
            and abs(sum(lines[0]["bbox"][::2]) - sum(lines[1]["bbox"][::2])) < 5
        ):
            key = _key("".join(s["text"] for line in lines for s in line["spans"]))
            if key in translations:
                yield translations[key], (x0, top, x1, bottom), None
        if len(lines) < 16:
            continue
        formulas = []
        for line in lines:
            text = "".join(s["text"] for s in line["spans"])
            if re.fullmatch(r"[A-Z]{2,5}\d{1,2}", text):
                formulas.append((text, line["spans"][0]["origin"]))
        for text, (x, y) in formulas:
            if sum(abs(x - other[0]) < 1 for _, other in formulas) >= 4:
                yield text, None, (x, y)
        # Never expand into the next column. Only a neighbouring column of
        # numeric cells establishes that this is a table rather than prose.
        for line in lines:
            spans = line["spans"]
            if len(spans) != 1 or not re.fullmatch(r"[a-zA-Z]{4,18}", spans[0]["text"]):
                continue
            target = translations.get(spans[0]["text"])
            if not target or not re.fullmatch(r"[\u3400-\u9fff]{4,12}", target):
                continue
            x, y = spans[0]["origin"]
            size = spans[0]["size"]
            neighbours = [
                other
                for other in lines
                if other["bbox"][0] > x
                and abs(other["spans"][0]["origin"][1] - y) < size * 0.75
            ]
            if not any(
                re.search(r"\d+\.\d+", s["text"])
                for other in neighbours
                for s in other["spans"]
            ):
                continue
            right = min(other["bbox"][0] for other in neighbours) - size
            yield target, (x, y - size, right, y + size), (size, y)


# Next emits a fresh text object per glyph. Only alter the three operands of
# this exact sequence, after matching every proposed glyph to a rendered origin.
_PLACEMENT = re.compile(
    rb"BT/(?:(?:SourceHan(?:Serif|Sans)CN|NotoSerif|NotoSans)-[\w.-]+|F\d+)\s+"
    rb"(?P<size>\d+(?:\.\d+)?) Tf (?P<x>\d+(?:\.\d+)?) (?P<y>\d+(?:\.\d+)?) TD "
)


def _position_key(x, y):
    return round(x * 10), round(y * 10)


def _align_formula(rows, origins, value, anchor, height):
    """Unmerge an unchanged group label pulled left into translated prose."""
    x, y = anchor
    candidates = []
    for row in rows:
        a, b, c, d = row["bbox"]
        if not (c < x - 3 and b <= y <= d):
            continue
        chars = [ch for span in row["spans"] for ch in span["chars"]]
        content = "".join(ch["c"] for ch in chars)
        if content.endswith(value) and re.search(
            r"[\u3400-\u9fff]\s*$", content[: -len(value)]
        ):
            candidates.append(chars[-len(value) :])
    if len(candidates) != 1:
        return []
    chars = candidates[0]
    u, v = chars[0]["origin"]
    width = chars[-1]["bbox"][2] - u
    if (
        abs(v - y) > 2
        or x - u > 120
        or any(
            pymupdf.Rect(x, y - 4, x + width, y + 1).intersects(row["bbox"])
            for row in rows
        )
    ):
        return []
    edits = []
    for char in chars:
        ox, oy = char["origin"]
        m = origins.get(_position_key(ox, oy))
        if m is None:
            return []
        edits.append(
            (m.start("x"), m.end("y"), f"{ox+x-u:.5f} {height-oy-y+v:.5f}".encode())
        )
    return edits


def _fit_lines(page, stream, candidates):
    """Reunite a final orphan or a shrunk table label if one line fits."""
    if not candidates:
        return stream
    origins = {}
    for m in _PLACEMENT.finditer(stream):
        key = _position_key(float(m["x"]), page.rect.height - float(m["y"]))
        origins[key] = m if key not in origins else None
    if not origins:
        return stream
    changes = []
    raw = page.get_text("rawdict", flags=0)
    rows = [line for b in raw["blocks"] for line in b["lines"]]
    for target, bounds, cell in candidates:
        if bounds is None:
            changes.extend(
                _align_formula(rows, origins, target, cell, page.rect.height)
            )
            continue
        left, top, right, bottom = bounds
        selected = []
        for line in rows:
            x0, y0, x1, y1 = line["bbox"]
            if left - 1 <= x0 and x1 <= right + 1 and top <= (y0 + y1) / 2 <= bottom:
                selected.append(line)
        if len(selected) != 2 or any(line["dir"] != (1, 0) for line in selected):
            continue
        chars = [ch for line in selected for s in line["spans"] for ch in s["chars"]]
        if not chars or _key("".join(c["c"] for c in chars)) != _key(target):
            continue
        sizes = [s["size"] for line in selected for s in line["spans"]]
        if max(sizes) > min(sizes) * 1.01:
            continue
        width = sum(ch["bbox"][2] - ch["bbox"][0] for ch in chars)
        if cell:
            size, y = cell
            if max(sizes) > 0.8 * size:
                continue
        else:
            last = selected[-1]["bbox"]
            if last[2] - last[0] > (right - left) * 0.22:
                continue
            size = max(sizes)
            y = sum(line["spans"][0]["origin"][1] for line in selected) / 2
        scale = size / max(sizes)
        if width * scale > right - left:
            continue
        x = left if cell else (left + right - width) / 2
        dest = pymupdf.Rect(x, y - size * 0.85, x + width * scale, y + size * 0.15)
        if any(dest.intersects(line["bbox"]) for line in rows if line not in selected):
            continue
        edits = []
        for ch in chars:
            m = origins.get(_position_key(*ch["origin"]))
            if m is None or abs(float(m["size"]) - max(sizes)) > 0.03:
                break
            value = f"{size:.5f} Tf {x:.5f} {page.rect.height-y:.5f}".encode()
            edits.append((m.start("size"), m.end("y"), value))
            x += (ch["bbox"][2] - ch["bbox"][0]) * scale
        else:
            changes.extend(edits)
    if not changes:
        return stream
    cursor, out = 0, bytearray()
    for start, end, value in sorted(changes):
        if start < cursor:
            return stream
        out.extend(stream[cursor:start])
        out.extend(value)
        cursor = end
    out.extend(stream[cursor:])
    return bytes(out)


def overlapping_prose(page):
    """Count distinct CJK glyphs painted on top of other CJK glyphs.

    PDF font ascent/descent boxes normally overlap. Use the actual baselines
    and glyph origins instead. Exclude repeated strokes of a bold character.
    """
    rows = {}
    overlaps = 0
    for run in page.get_texttrace():
        if run["type"] != 0 or run["size"] < 4:
            continue
        for code, _, (x, y), _ in run["chars"]:
            if not (0x3400 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF):
                continue
            bucket = int(y // 4)
            if any(
                other != code
                and abs(x - xx) < min(size, run["size"]) * 0.45
                and abs(y - yy) < min(size, run["size"]) * 0.38
                for i in (bucket - 1, bucket, bucket + 1)
                for xx, yy, other, size in rows.get(i, ())
            ):
                overlaps += 1
            rows.setdefault(bucket, []).append((x, y, code, run["size"]))
    return overlaps


def _caption_collision(page):
    """Detect a fixed figure number under the first translated caption line."""
    labels, prose = [], []
    for block in page.get_text("dict", flags=0)["blocks"]:
        for line in block.get("lines", ()):
            spans = line["spans"]
            if not spans or line.get("dir", (1, 0)) != (1, 0):
                continue
            text = "".join(s["text"] for s in spans).strip()
            if re.fullmatch(
                r"(?:FIG(?:URE)?|TABLE)\.?\s*(?:S?\d+|[IVX]+)[.:]?", text, re.I
            ):
                labels.append((line["bbox"], spans[0]["origin"][1], spans[0]["size"]))
            elif len(re.findall(r"[\u3400-\u9fff\uf900-\ufaff]", text)) >= 3:
                prose.append((line["bbox"], spans[0]["origin"][1]))
    return any(
        abs(baseline - y) < size * 0.35
        and min(box[2], row[2]) - max(box[0], row[0]) > size
        for box, baseline, size in labels
        for row, y in prose
    )


def _layout_problems(source, page):
    problems = set()
    if overlapping_prose(page) >= 5:
        problems.add("正文叠印")
    if _caption_collision(page):
        problems.add("图表编号与译文叠印")
    text = page.get_text()
    if source.number < 2:
        blocks = source.get_text("blocks", flags=0)
        for names, address in zip(blocks, blocks[1:]):
            if (
                is_marked_byline(names[4])
                and re.search(r"\d\s*$", names[4])
                and re.match(
                    r"\d+\s*(?:Department|Institute|School|University)", address[4]
                )
                and re.search(
                    re.escape(re.sub("[ \t]+", "", names[4].strip())) + r"\d",
                    re.sub("[ \t]+", "", text),
                )
            ):
                problems.add("作者与单位编号粘连")
    labels = re.findall(r"(?m)^\s*\[(\d+)\]\s*(?=[A-Z])", source.get_text())
    if len(labels) >= 6:
        # Compare occurrences of the actual source numbers, not arbitrary
        # bracketed citations in body paragraphs.
        starts = set(re.findall(r"(?m)^\s*\[(\d+)\]", text))
        all_labels = set(re.findall(r"\[(\d+)\]", text))
        if len(set(labels) & (all_labels - starts)) >= len(labels) * 0.5:
            problems.add("多条参考文献挤在同一行")
    return problems


def pages_to_repair(stream, mono, selected):
    with pymupdf.open(stream=stream) as source, pymupdf.open(stream=mono) as output:
        if len(source) != len(output):
            return {}
        return {
            n: problems
            for n in selected
            if not source[n].rotation
            and (problems := _layout_problems(source[n], output[n]))
        }


def _replace_overprints(source, mono, dual, alternative, issues):
    """Replace only demonstrably improved pages, keeping the side-by-side layout."""
    replaced = set()
    with pymupdf.open(stream=alternative) as fixed:
        if len(source) != len(fixed) or len(mono) != len(dual):
            raise ValueError("精细排版复核时，候选页数与源文件不一致。")
        for i, before in issues.items():
            page = fixed[i]
            remaining = _layout_problems(source[i], page)
            if remaining or not re.search(r"[\u3400-\u9fff]", page.get_text()):
                if "正文叠印" in before:
                    raise ValueError(f"第 {i + 1} 页重排后仍检测到排版错误。")
                continue
            single, pair = mono[i], dual[i]
            if (
                abs(single.rect.width - page.rect.width) > 1
                or abs(pair.rect.width - 2 * page.rect.width) > 1
            ):
                raise ValueError("精细排版复核时，页面尺寸不一致。")
            for destination in (single, pair):
                empty = destination.parent.get_new_xref()
                destination.parent.update_object(empty, "<<>>")
                destination.parent.update_stream(empty, b"")
                destination.set_contents(empty)
            single.show_pdf_page(single.rect, fixed, i)
            pair.show_pdf_page(single.rect, source, i)
            offset = single.rect.width
            pair.show_pdf_page(single.rect + (offset, 0, offset, 0), fixed, i)
            replaced.add(i)
    return replaced


def finish_precise_outputs(
    stream, outputs, translations, alternative=None, issues=None, *, on_preserve=None
):
    """Apply identical layout changes to the two matching translated streams."""
    with (
        pymupdf.open(stream=stream) as source,
        pymupdf.open(stream=outputs[0]) as mono,
        pymupdf.open(stream=outputs[1]) as dual,
    ):
        if len(mono) == len(dual) == len(source):
            for i, page in enumerate(mono):
                if page.rotation or len(page.get_contents()) != 1:
                    continue
                candidates = list(_candidates(source[i], translations))
                if not candidates:
                    continue
                ref = page.get_contents()[0]
                data = mono.xref_stream(ref)
                fitted = _fit_lines(page, data, candidates)
                if fitted == data:
                    continue
                copies = [
                    x
                    for x, name, *_ in dual[i].get_xobjects()
                    if name == "fullpage" and dual.xref_stream(x) == data
                ]
                if len(copies) == 1:
                    mono.update_stream(ref, fitted)
                    dual.update_stream(copies[0], fitted)
        if alternative and issues:
            repair = (
                alternative
                if isinstance(alternative, FastRepair)
                else FastRepair(alternative, ())
            )
            replaced = _replace_overprints(source, mono, dual, repair.pdf, issues)
            if on_preserve:
                for page, paragraph, reason in repair.preserved:
                    if page - 1 in replaced:
                        on_preserve(page, paragraph, reason)
        for doc in (mono, dual):
            _fix_cjk_text(doc)
        restore_precise_links(source, mono, dual)
        return tuple(
            doc.tobytes(deflate=True) if doc.is_dirty else data
            for doc, data in zip((mono, dual), outputs)
        )
