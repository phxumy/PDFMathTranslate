"""Relocate link rectangles only for unambiguous, unchanged printed anchors."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from html import unescape
from itertools import groupby
import re
import unicodedata

from pymupdf import LINK_NAMED, LINK_URI, Page, Rect


@dataclass(frozen=True)
class _Glyph:
    line: int
    rect: Rect


def _literal(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


class _PageText:
    """Non-space text in reading order with a box for each index."""

    def __init__(self, page: Page):
        pieces = []
        self.glyphs = []
        self.labels = defaultdict(list)
        row = 0
        for block in page.get_text("rawdict", flags=0).get("blocks", ()):
            for line in block.get("lines", ()):
                row += 1
                if line["dir"] != (1, 0):
                    continue
                start = len(self.glyphs)
                chars = []
                for span in line["spans"]:
                    for ch in span["chars"]:
                        word = _literal(ch["c"])
                        if word:
                            chars.append(word)
                            self.glyphs.extend(
                                [_Glyph(row, Rect(ch["bbox"]))] * len(word)
                            )
                text = "".join(chars)
                pieces.append(text)
                label = re.match(r"^(\d{1,4})\.(?=[^\d]|$)", text)
                if label:
                    self.labels[int(label[1])].append(
                        self.glyphs[start : start + label.end()]
                    )
        self.text = "".join(pieces)

    def unique(self, literal: str):
        index = self.text.find(literal)
        if index < 0 or self.text.find(literal, index + 1) >= 0:
            return []
        return self.glyphs[index : index + len(literal)]


def _anchor_literals(uri: str):
    """Never follow, decode or change a link. Its visible text is the proof."""
    if not uri or len(uri) > 2048:
        return
    if re.match(r"https?://", uri, re.I):
        yield uri
        if "&amp;" in uri:
            yield unescape(uri)
    doi = re.fullmatch(r"https?://(?:dx\.)?doi\.org/(10\.\d{4,9}/\S+)", uri, re.I)
    if doi:
        yield doi[1]
    pmid = re.fullmatch(
        r"https?://(?:www\.ncbi\.nlm\.nih\.gov/pubmed/|"
        r"pubmed\.ncbi\.nlm\.nih\.gov/)(\d{5,10})/?",
        uri,
        re.I,
    )
    if pmid:
        yield pmid[1]


def _inside(rect, glyph):
    b = glyph.rect
    return (
        rect.x0 - 0.3 <= (b.x0 + b.x1) / 2 <= rect.x1 + 0.3
        and rect.y0 - 0.3 <= (b.y0 + b.y1) / 2 <= rect.y1 + 0.3
    )


def _mapped_rect(original, src, dst):
    """Map just the part of the identifier covered by this annotation.

    A DOI often has one annotation per source line. Never span the whitespace
    between two target lines with a single clickable rectangle. Keep the
    longest contiguous part when the target introduces another wrap.
    """
    if not src or len(src) != len(dst):
        return None
    indices = [i for i, g in enumerate(src) if _inside(original, g)]
    if not indices or indices[-1] - indices[0] + 1 != len(indices):
        return None
    old = Rect(src[indices[0]].rect)
    old.include_rect(src[indices[-1]].rect)
    if old.width < 0.63 * original.width or old.height > 2.2 * original.height:
        return None
    target = [dst[i] for i in indices]
    if all(_inside(original, g) for g in target):
        return None
    runs = [list(group) for _, group in groupby(target, key=lambda g: g.line)]
    run = max(runs, key=len)
    rect = Rect(run[0].rect)
    for a, b in zip(run, run[1:]):
        if b.rect.x0 - a.rect.x1 > 1.25 * a.rect.height:
            return None
        rect.include_rect(b.rect)
    if rect.is_empty or rect.height > 2.2 * original.height:
        return None
    # Font ascenders and descenders can include part of both adjacent lines.
    height = min(rect.height * 0.84, original.height)
    mid = (rect.y0 + rect.y1) / 2
    return Rect(rect.x0, mid - height / 2, rect.x1, mid + height / 2)


def relocated_link_rectangles(source: Page, target: Page):
    """Yield (xref, target rectangle) pairs in unrotated MuPDF coordinates."""
    if source.rotation or target.rotation or source.rect != target.rect:
        return
    source_text = target_text = None
    for link in target.get_links():
        xref = link.get("xref", 0)
        rect = link["from"]
        if not xref or rect.is_empty or not 2 <= rect.height <= 28:
            continue
        if link["kind"] == LINK_URI:
            literals = tuple(_anchor_literals(link.get("uri", "")))
            if not literals:
                continue
            label = None
        elif link["kind"] == LINK_NAMED:
            label = re.search(
                r"(?:^|[._-])(?:ref|bib)[._-]?0*(\d{1,4})$",
                link.get("nameddest", ""),
                re.I,
            )
            if not label:
                continue
        else:
            continue
        if any(
            target.parent.xref_get_key(xref, key)[0] != "null"
            for key in ("AP", "QuadPoints")
        ):
            continue
        if source_text is None:
            source_text = _PageText(source)
            target_text = _PageText(target)
        if label:
            before = source_text.labels[int(label[1])]
            after = target_text.labels[int(label[1])]
            if len(before) != 1 or len(after) != 1:
                continue
            mapped = _mapped_rect(rect, before[0], after[0])
        else:
            mapped = None
            for literal in literals:
                compact = _literal(literal)
                mapped = _mapped_rect(
                    rect, source_text.unique(compact), target_text.unique(compact)
                )
                if mapped:
                    break
        if mapped and target.rect.contains(mapped):
            yield xref, mapped


def relocate_reflowed_links(source: Page, target: Page) -> int:
    """Retain every action, destination and annotation object on its page."""
    changes = list(relocated_link_rectangles(source, target))
    for xref, rect in changes:
        bounds = rect * ~target.transformation_matrix
        values = " ".join(f"{x:.6f}" for x in bounds)
        target.parent.xref_set_key(xref, "Rect", f"[{values}]")
    return len(changes)
