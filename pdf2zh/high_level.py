"""Functions that can be used for the most common use-cases for pdf2zh.six"""

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import sys
import tempfile
from asyncio import CancelledError
from dataclasses import dataclass
from pathlib import Path
from string import Template
from typing import Any, BinaryIO, Dict, List, Optional

import numpy as np
import requests
import tqdm
from babeldoc.assets.assets import get_font_and_metadata
from pdfminer.pdfdocument import PDFDocument
from pdfminer.pdfexceptions import PDFValueError
from pdfminer.pdfinterp import PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser
from pymupdf import Document, Font, Matrix

from pdf2zh.config import ConfigManager
from pdf2zh.converter import TranslateConverter
from pdf2zh.doclayout import OnnxModel
from pdf2zh.font_cmap import prepare_pdf_text_font
from pdf2zh.identity_layout import (
    author_directory_rows,
    description_table_cells,
    coordinate_table_cells,
    email_byline_rows,
    front_matter_rows,
    institutional_byline_rows,
    interval_table_headings,
    is_metric_table_caption,
    marked_byline_rects,
)
from pdf2zh.journal_references import (
    author_date_title_spans,
    hanging_author_date_rows,
    hanging_reference_rows,
)
from pdf2zh.code_blocks import source_listing_rects
from pdf2zh.source_font import (
    subset_preserving_encodings,
    restore_preserved_font_maps,
    restore_publisher_symbols,
    restore_scientific_symbol_maps,
    verified_math_mappings,
)
from pdf2zh.reflow_links import relocate_reflowed_links
from pdf2zh.fraction_reflow import relocate_fraction_artwork
from pdf2zh.link_annotations import (
    restore_imported_named_links,
    restore_imported_uri_links,
    restore_imported_transparency_groups,
    suppress_reflowed_link_borders,
)
from pdf2zh.pdfinterp import PDFPageInterpreterEx
from pdf2zh.scanned_pdf import prepare_scan_background, unsafe_ocr_overlay
from pdf2zh.ocr import _ocr_pages, translate_ocr_page
from time import perf_counter
from pdf2zh.source_spelling import (
    coalesce_source_uri_annotations,
    collect_source_spelling,
)
from pdf2zh.translation_progress import PagePreview, TranslationProgressTracker

NOTO_NAME = "noto"
LATIN_NAME = "pdf2zh_latin"
EXTENDED_LATIN_NAME = "pdf2zh_latin_ext"

logger = logging.getLogger(__name__)

_CAPTION_LAYOUT_CLASSES = frozenset(
    {"figure_caption", "table_caption", "table_footnote"}
)
_PRESERVED_LAYOUT_CLASSES = frozenset({"figure", "table"})
_FORMULA_LAYOUT_CLASSES = frozenset({"isolate_formula", "formula_caption"})
_NON_TEXT_LAYOUT_CLASSES = (
    frozenset({"abandon"}) | _PRESERVED_LAYOUT_CLASSES | _FORMULA_LAYOUT_CLASSES
)


@dataclass(frozen=True)
class _LayoutDetection:
    value: int
    class_name: str
    bounds: tuple[int, int, int, int]
    confidence: float


noto_list = [
    "am",  # Amharic
    "ar",  # Arabic
    "bn",  # Bengali
    "bg",  # Bulgarian
    "chr",  # Cherokee
    "el",  # Greek
    "gu",  # Gujarati
    "iw",  # Hebrew
    "hi",  # Hindi
    "kn",  # Kannada
    "ml",  # Malayalam
    "mr",  # Marathi
    "ru",  # Russian
    "sr",  # Serbian
    "ta",  # Tamil
    "te",  # Telugu
    "th",  # Thai
    "ur",  # Urdu
    "uk",  # Ukrainian
]


def check_files(files: List[str]) -> List[str]:
    files = [
        f for f in files if not f.startswith("http://")
    ]  # exclude online files, http
    files = [
        f for f in files if not f.startswith("https://")
    ]  # exclude online files, https
    missing_files = [file for file in files if not os.path.exists(file)]
    return missing_files


def _paint_layout_region(
    layout_box: np.ndarray,
    confidence_map: np.ndarray,
    bounds: tuple[int, int, int, int],
    value: float,
    confidence: float,
    *,
    force: bool = False,
) -> None:
    """Paint one detected region while retaining stronger overlapping labels."""
    x0, y0, x1, y1 = bounds
    box_region = layout_box[y0:y1, x0:x1]
    confidence_region = confidence_map[y0:y1, x0:x1]
    if not box_region.size:
        return
    if force:
        box_region[...] = value
        confidence_region[...] = confidence
        return
    stronger = confidence > confidence_region
    box_region[stronger] = value
    confidence_region[stronger] = confidence


def _box_iou(
    left: tuple[int, int, int, int],
    right: tuple[int, int, int, int],
) -> float:
    left_x0, left_y0, left_x1, left_y1 = left
    right_x0, right_y0, right_x1, right_y1 = right
    intersection_width = max(0, min(left_x1, right_x1) - max(left_x0, right_x0))
    intersection_height = max(0, min(left_y1, right_y1) - max(left_y0, right_y0))
    intersection = intersection_width * intersection_height
    left_area = max(0, left_x1 - left_x0) * max(0, left_y1 - left_y0)
    right_area = max(0, right_x1 - right_x0) * max(0, right_y1 - right_y0)
    union = left_area + right_area - intersection
    return intersection / union if union else 0.0


def _abandon_matches_stronger_text_region(
    bounds: tuple[int, int, int, int],
    confidence: float,
    text_regions: list[tuple[tuple[int, int, int, int], float]],
    minimum_iou: float = 0.9,
) -> bool:
    """Return true only for a near-duplicate, stronger text detection."""
    return any(
        text_confidence > confidence and _box_iou(bounds, text_bounds) >= minimum_iou
        for text_bounds, text_confidence in text_regions
    )


def _layout_detection_bounds(
    detection: Any,
    height: int,
    width: int,
) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = detection.xyxy.squeeze()
    return (
        int(np.clip(int(x0 - 1), 0, width - 1)),
        int(np.clip(int(height - y1 - 1), 0, height - 1)),
        int(np.clip(int(x1 + 1), 0, width - 1)),
        int(np.clip(int(height - y0 + 1), 0, height - 1)),
    )


def _layout_detections(
    page_layout: Any,
    height: int,
    width: int,
    source_page: Any = None,
) -> list[_LayoutDetection]:
    detections = [
        _LayoutDetection(
            value=index + 2,
            class_name=page_layout.names[int(detection.cls)],
            bounds=_layout_detection_bounds(detection, height, width),
            confidence=float(detection.conf.squeeze()),
        )
        for index, detection in enumerate(page_layout.boxes)
    ]
    if source_page is None:
        return detections
    detections = _recover_source_text_rows(detections, source_page, height, width)
    detections = _recover_publisher_contact_lines(
        detections, source_page, height, width
    )
    detections = _recover_supporting_information_link_rows(
        detections, source_page, height, width
    )
    detections = _recover_caption_line_bounds(detections, source_page, height, width)
    detections = _recover_abandoned_prose(detections, source_page, height, width)
    detections = _recover_table_note_lines(detections, source_page, height, width)
    return _recover_publisher_cover_lines(detections, source_page, height, width)


def _display_definition_rows(blocks, width):
    """Return full-width prose definitions at the edge of a display.

    Formula detectors may cover the paragraph below an equation or clip
    its left margin. Stacked fractions sometimes split the first word
    from the rest of the sentence into separate, overlapping PDF blocks.
    The outer block must include ordinary words on multiple baselines.
    """
    candidates = []
    for number, block in enumerate(blocks):
        lines = block.get("lines", ())
        if not lines or len(lines) > 14 or not block.get("bbox"):
            continue
        if any(line.get("dir", (1, 0)) != (1, 0) for line in lines):
            continue
        text = " ".join(
            "".join(s.get("text", "") for s in line["spans"]).strip() for line in lines
        ).strip()
        if (
            len(lines) == 1
            and number + 1 < len(blocks)
            and re.fullmatch(r"[A-Z][a-zA-Z, -]{10,135}\s+[^=<>{}:]{1,14}:", text)
            and len(re.findall(r"\b[a-z]{3,}\b", text)) >= 3
        ):
            # A short lead-in to a display may fall within the formula
            # detector box at a column break. Require a separate physical
            # baseline followed by an indented mathematical relation.
            nxt = blocks[number + 1]
            equation = "".join(
                span.get("text", "")
                for row in nxt.get("lines", ())
                for span in row["spans"]
            )
            a, b, c, d = block["bbox"]
            if (
                "bbox" in nxt
                and 0 < nxt["bbox"][0] - a < 0.23 * width
                and 0 < nxt["bbox"][1] - d < 1.6 * (d - b)
                and re.search(r"[=≈≃]", equation)
                and re.search(r"[∂∫Σ∑α-ω]", equation)
                and not re.search(r"[A-Za-z]{5,}", equation)
            ):
                yield "publisher_text", block["bbox"]
        if re.match(r"^(?:[Ww]here|Here)\s+", text):
            candidates.append((block["bbox"], text))
            # A long formula may be extracted in several superposed spans
            # on just one logical baseline. Keep the definition's first
            # letters and its integral, limits and trailing prose together.
            left, top, right, bottom = block["bbox"]
            if (
                right - left > 0.7 * width
                and bottom - top < 54
                and len(lines) >= 2
                and "=" in text
                and re.search(r"[α-ωΑ-ΩΩ]", text)
                and any(
                    "CMEX" in span.get("font", "").upper()
                    for row in lines
                    for span in row["spans"]
                )
                and len(re.findall(r"\b[a-z]{3,}\b", text)) >= 6
            ):
                yield "publisher_text", block["bbox"]
    if not candidates:
        return
    for block in blocks:
        lines = block.get("lines", ())
        if len(lines) < 2 or len(lines) > 14 or not block.get("bbox"):
            continue
        x0, top, x1, bottom = block["bbox"]
        if x1 - x0 < 0.65 * width or not 12 < bottom - top < 110:
            continue
        rows = [
            "".join(s.get("text", "") for s in line["spans"]).strip() for line in lines
        ]
        if sum(bool(re.search(r"\b[a-z]{3,}\b", row)) for row in rows) < 2 or any(
            line.get("dir", (1, 0)) != (1, 0) for line in lines
        ):
            continue
        for (left, y0, right, y1), head in candidates:
            if (
                abs(left - x0) > 1
                or abs(top - y0) > 3
                or right > x1 + 1
                or y1 > bottom + 1
            ):
                continue
            content = " ".join(rows)
            if head != content:
                if "=" not in head or len(head) > 60 or right - left > 0.4 * width:
                    continue
                content = head + " " + content
            if (
                not re.match(r"^(?:[Ww]here|Here)\s+", content)
                or not re.search(r"[=∆Σζ∈α-ω]", content)
                or not re.search(
                    r"\b(?:is the|are the|denotes?|represents?)\b", content
                )
                or len(re.findall(r"\b[a-z]{3,}\b", content)) < 7
            ):
                continue
            yield "publisher_text", (x0, min(top, y0), x1, bottom)
            break


def _numbered_heading_span(block, width, sx):
    """Join a section label and heading separated by a large horizontal gap.

    A PDF text block can expose the section label and the remainder as
    two lines on exactly the same baseline. Require centered typography
    and an isolated label, so two columns cannot enlarge one another.
    """
    lines = block.get("lines", ())
    if len(lines) != 2 or any(
        not row.get("spans") or tuple(row.get("dir", (1, 0))) != (1, 0) for row in lines
    ):
        return None
    label, text = (
        "".join(s.get("text", "") for s in row["spans"]).strip() for row in lines
    )
    if (
        not re.fullmatch(r"(?:[A-Z]|[IVXL]{2,6}|\d{1,2}(?:\.\d+){0,2})\.", label)
        or len(re.findall(r"\b[A-Za-z]{3,}\b", text)) < 3
        or not text[:1].isupper()
        or re.search(r"[=<>∫∑]", text)
    ):
        return None
    spans = [s for row in lines for s in row["spans"]]
    if len({s.get("font") for s in spans}) != 1:
        return None
    a, b, c, d = lines[0]["bbox"]
    x, y, r, t = lines[1]["bbox"]
    em = d - b
    if (
        em > 0
        and max(abs(b - y), abs(d - t)) < 0.13 * em
        and 0.35 * em < x - c < 3 * em
        and r - a > 12 * em
        and abs((a + r) * sx - width) < 2.5 * em * sx
    ):
        return a, min(b, y), r, max(d, t)
    return None


def _restore_clipped_text_edges(blocks, recovered, width, height, sx, sy):
    """Use the source block if the detector cut through one or both margins.

    Retain the original class and confidence. Only extend a matching
    paragraph horizontally, so a nearby displayed equation remains fixed.
    """
    for block in blocks:
        members = block.get("lines", ())
        bounds = _numbered_heading_span(block, width, sx)
        if bounds:
            left, top, right, bottom = bounds
            em = bottom - top
            for i, d in enumerate(recovered):
                a, b, c, e = d.bounds
                if (
                    d.class_name == "title"
                    and abs(e - height + top * sy) < 0.8 * em * sy
                    and abs(b - height + bottom * sy) < 0.8 * em * sy
                    and left * sx - em * sx <= a < c <= (right + em) * sx
                    and c - a >= 0.6 * (right - left) * sx
                    and (left * sx < a or right * sx > c)
                ):
                    recovered[i] = _LayoutDetection(
                        d.value,
                        d.class_name,
                        (
                            min(a, max(0, int(left * sx) - 1)),
                            b,
                            max(c, min(width - 1, int(right * sx) + 1)),
                            e,
                        ),
                        d.confidence,
                    )
                    break
        if len(members) != 1 or tuple(members[0].get("dir", (1, 0))) != (1, 0):
            continue
        line = members[0]
        left, top, right, bottom = line["bbox"]
        if top * sy > 0.32 * height or (right - left) * sx < 0.56 * width:
            continue
        heading = "".join(s.get("text", "") for s in line["spans"]).strip()
        if len(re.findall("[A-Za-z]{3,}", heading)) < 5:
            continue
        em = bottom - top
        for i, d in enumerate(recovered):
            a, b, c, e = d.bounds
            if (
                d.class_name == "title"
                and d.confidence >= 0.6
                and abs(e - height + top * sy) < 0.6 * em * sy
                and abs(b - height + bottom * sy) < 0.6 * em * sy
                and abs(a - left * sx) < 2 * em * sx
                and abs(c - right * sx) < 2 * em * sx
                and (left * sx < a or right * sx > c)
            ):
                recovered[i] = _LayoutDetection(
                    d.value,
                    d.class_name,
                    (
                        min(a, max(0, int(left * sx) - 1)),
                        b,
                        max(c, min(width - 1, int(right * sx) + 1)),
                        e,
                    ),
                    d.confidence,
                )
                break
    # A paragraph can span a PDF block boundary at an inline formula, or
    # two adjacent paragraphs can share a single PDF block. A long physical
    # line provides independent evidence for the left edge in either case.
    for i, detection in enumerate(recovered):
        a, b, c, e = detection.bounds
        if detection.class_name != "plain text" or c - a < width * 0.55:
            continue
        for block in blocks:
            for line in block.get("lines", ()):
                if tuple(line.get("dir", (1, 0))) != (1, 0):
                    continue
                x, y, right, bottom = line["bbox"]
                em = bottom - y
                if not (
                    0 < a - x * sx < 1.8 * em * sx
                    and a + (c - a) * 0.55 < right * sx < c + 0.5 * em * sx
                    and b <= height - bottom * sy + em * sy * 0.2
                    and e >= height - y * sy - em * sy * 0.2
                ):
                    continue
                text = "".join(s.get("text", "") for s in line["spans"]).strip()
                if (
                    not re.match(r"^[A-Za-z]{2,}\s+[a-z]", text)
                    or len(re.findall(r"\b[a-z]{2,}\b", text)) < 7
                ):
                    continue
                a = max(0, int(x * sx) - 1)
                recovered[i] = _LayoutDetection(
                    detection.value,
                    detection.class_name,
                    (a, b, c, e),
                    detection.confidence,
                )
    for block in blocks:
        lines = block.get("lines", ())
        if "bbox" not in block or not 1 <= len(lines) <= 6:
            continue
        x0, y0, x1, y1 = block["bbox"]
        narrow = (x1 - x0) * sx < 0.55 * width
        if (x1 - x0) * sx < 0.30 * width or y1 - y0 > 90:
            continue
        if any(
            tuple(l.get("dir", (1, 0))) != (1, 0) or not l.get("spans") for l in lines
        ):
            continue
        text = " ".join(
            "".join(s.get("text", "") for s in line["spans"]) for line in lines
        ).strip()
        if not re.match(r"^[A-Za-z]{2,}\b", text):
            continue
        if narrow:
            # A short lead-in to a display can end in the middle of a
            # word at a column boundary. Only use a prose-only line
            # with its own terminal punctuation and close matching box.
            if (
                len(lines) != 1
                or not re.search(r"[A-Za-z][.:!?]$", text)
                or len(re.findall(r"\b[a-z]{2,}\b", text)) < 6
                or re.search(r"[=<>∑∫]", text)
            ):
                continue
        elif len(re.findall(r"\b[a-z]{3,}\b", text)) < 7:
            continue
        em = lines[0]["bbox"][3] - lines[0]["bbox"][1]
        if em <= 0 or any(
            not 0.55 * em < b["bbox"][1] - a["bbox"][1] < 2 * em
            for a, b in zip(lines, lines[1:])
        ):
            continue
        left, right = x0 * sx, x1 * sx
        caption = re.match(
            r"^(?:Extended\s+Data\s+|Supplementary\s+)?(?:Fig(?:ure)?|Table)\.?\s+S?\d+\b",
            text,
            re.I,
        )
        for i, d in enumerate(recovered):
            a, b, c, e = d.bounds
            if (
                not (
                    d.class_name == "plain text"
                    or (caption and d.class_name in {"figure_caption", "table_caption"})
                )
                or abs(e - (height - y0 * sy)) > 0.6 * em * sy
                or abs(b - (height - y1 * sy)) > 0.6 * em * sy
                or (a <= left and c >= right)
            ):
                continue
            margin = em * sx
            close = -margin < a - left < 2 * margin and -margin < right - c < 2 * margin
            # An isolated text line between separate displayed equations
            # can be detected only in its middle. Do not extend short,
            # stacked formula fragments or ambiguous multi-line blocks.
            inside = (
                len(lines) == 1
                and d.class_name == "plain text"
                and c - a > 0.65 * (right - left)
                and left < a < c < right
                and d.confidence >= 0.5
                and not re.search(r"[=<>∑∫]", text)
            )
            if narrow and (not close or max(a - left, right - c) > 1.2 * margin):
                continue
            if close or inside:
                recovered[i] = _LayoutDetection(
                    d.value,
                    d.class_name,
                    (
                        min(a, max(0, int(left) - 1)),
                        b,
                        max(c, min(width - 1, int(right) + 1)),
                        e,
                    ),
                    d.confidence,
                )
                break


def _column_section_start(blocks, width, height):
    """Recognize a section at the top of a column from the next prose block."""
    for first, following in zip(blocks, blocks[1:]):
        head = first.get("lines", ())
        body = following.get("lines", ())
        if (
            not 1 <= len(head) <= 2
            or len(body) < 3
            or "bbox" not in first
            or "bbox" not in following
        ):
            continue
        left, top, right, bottom = first["bbox"]
        a, b, c, _ = following["bbox"]
        em = bottom - top
        if not (
            5 < em < 16
            and 0.05 * height < top < 0.22 * height
            and 0.32 * width < c - a < 0.49 * width
            and a - 1 <= left < right <= c + 1
            and 0.5 * em < b - bottom < 3 * em
            and all(tuple(x.get("dir", (1, 0))) == (1, 0) for x in (*head, *body[:2]))
            and all(abs(x["bbox"][1] - top) < 0.15 * em for x in head)
            and abs(a + c - left - right) < 1.8 * em
        ):
            continue
        text = " ".join(
            "".join(s.get("text", "") for s in x.get("spans", ())).strip() for x in head
        )
        prose = " ".join(
            s.get("text", "") for l in body[:3] for s in l.get("spans", ())
        )
        if (
            re.fullmatch(r"[IVXL]{1,6}\.\s+[A-Z][A-Z \-]{4,100}", text)
            and len(re.findall("[a-z]{3,}", prose)) >= 6
            and all(
                s.get("flags", 0) & 16
                or re.search(r"Bold|CMBX", s.get("font", ""), re.I)
                for l in head
                for s in l.get("spans", ())
            )
        ):
            yield "source_heading", first["bbox"]


def _numbered_prose_notes(blocks, page_height):
    """Split a bottom-of-page note block at aligned smaller numerals.

    Require a sequence of note numbers in a separate face or size and
    prose with ordinary line spacing. The layout detector may have
    excluded the top half of this block as page furniture.
    """
    for block in blocks:
        lines = block.get("lines", ())
        if len(lines) < 2 or "bbox" not in block:
            continue
        left, top, right, bottom = block["bbox"]
        if (
            top < 0.35 * page_height
            or bottom < 0.79 * page_height
            or any(
                not r.get("spans") or tuple(r.get("dir", (1, 0))) != (1, 0)
                for r in lines
            )
        ):
            continue
        starts = []
        for idx, line in enumerate(lines):
            spans = line["spans"]
            label = spans[0].get("text", "").strip()
            if len(spans) < 2 or not re.fullmatch("[1-9][0-9]{0,2}", label):
                continue
            em = spans[1].get("size", 0)
            if (
                6 <= em <= 13
                and 0.55 * em <= spans[0].get("size", 0) < 0.89 * em
                and spans[1].get("text", "")[:1].isspace()
                and "bbox" in spans[1]
                and 0 <= line["bbox"][0] - left < 2.4 * em
            ):
                starts.append((idx, int(label), spans[1]["bbox"][0], em))
        if len(starts) < 2 or starts[0][0] != 0:
            continue
        x, em = starts[0][2:]
        if any(
            n != starts[0][1] + j
            or abs(a - x) > 0.25 * em
            or abs(size - em) > 0.08 * em
            for j, (_, n, a, size) in enumerate(starts)
        ) or any(
            not 0.68 * em < b["bbox"][1] - a["bbox"][1] < 1.8 * em
            for a, b in zip(lines, lines[1:])
        ):
            continue
        words = " ".join(s.get("text", "") for l in lines for s in l["spans"])
        if len(re.findall(r"\b[a-z]{3,}\b", words)) < 7:
            continue
        cuts = [item[0] for item in starts] + [len(lines)]
        for i, j in zip(cuts, cuts[1:]):
            group = lines[i:j]
            # The underscores in a printed URI can be tiny images, with
            # no annotation supplying their text. Keep a standalone final
            # URL row in place with its artwork, apart from the translated
            # preceding sentence. Never freeze a paragraph containing a URL.
            if len(group) >= 2:
                last = "".join(s.get("text", "") for s in group[-1]["spans"]).strip()
                if (
                    re.fullmatch(
                        r"https?://[A-Za-z0-9.-]+/[\w .%+~/?&=:\-]+\.(?:pdf|html?|txt|ps)",
                        last,
                        re.I,
                    )
                    and group[-1]["bbox"][1] >= group[-2]["bbox"][3]
                ):
                    yield "publisher_identity", group[-1]["bbox"]
                    group = group[:-1]
            yield "source_prose_note", (
                min(row["bbox"][0] for row in group),
                group[0]["bbox"][1],
                max(row["bbox"][2] for row in group),
                group[-1]["bbox"][3],
            )


def _recover_source_text_rows(detections, page, height, width):
    """Recover exact institutional rows and explicitly labelled supplement titles."""
    from pdf2zh.display_math import (
        dense_series_rows,
        matrix_display_rows,
        outlined_equation_rows,
        inline_artwork_rows,
    )
    from pdf2zh.journal_references import author_note_reference_rows
    from pdf2zh.table_geometry import physical_table_rows
    from pdf2zh.translation_policy import looks_like_affiliation

    blocks = page.get_text("dict")["blocks"]
    lines = [line for block in blocks for line in block.get("lines", [])]
    recovered = list(detections)
    sx, sy = width / page.rect.width, height / page.rect.height
    coordinate_rows = set()
    if not getattr(page, "rotation", 0):
        _restore_clipped_text_edges(blocks, recovered, width, height, sx, sy)
        rows = list(hanging_reference_rows(blocks))
        rows.extend(physical_table_rows(page, lines, blocks))
        rows.extend(author_directory_rows(blocks))
        rows.extend(_column_section_start(blocks, page.rect.width, page.rect.height))
        # A one-pixel image used as a printed underscore splits the text
        # block in a dict extraction that includes images. Regroup text
        # only when such an image is present in the lower note area.
        note_blocks = blocks
        if any(
            block.get("type") == 1
            and block.get("width") == block.get("height") == 1
            and "bbox" in block
            and block["bbox"][1] > 0.35 * page.rect.height
            and 0.1 < block["bbox"][3] - block["bbox"][1] < 1.5
            and 0.8 < block["bbox"][2] - block["bbox"][0] < 8
            for block in blocks
        ):
            note_blocks = page.get_text("dict", flags=0)["blocks"]
        rows.extend(_numbered_prose_notes(note_blocks, page.rect.height))
        # A broad list box can be overlaid by a clipped detection on a
        # single short item. Two aligned consecutive markers show that
        # the entire visual row belongs to the same numbered item.
        for first, following in zip(blocks, blocks[1:]):
            group = first.get("lines", ())
            nxt = following.get("lines", ())
            if len(group) != 1 or not nxt or "bbox" not in first:
                continue
            line = group[0]
            if any(tuple(l.get("dir", (1, 0))) != (1, 0) for l in (line, nxt[0])):
                continue
            s, t = (
                "".join(span.get("text", "") for span in l["spans"]).strip()
                for l in (line, nxt[0])
            )
            number = re.match(r"^\(([ivx]+)\)\s*[A-Z]", s)
            if not number or not s.endswith(".") or len(re.findall("[a-z]{3,}", s)) < 4:
                continue
            series = ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x")
            left, top, right, bottom = line["bbox"]
            if (
                number[1] in series[:-1]
                and t.startswith(f"({series[series.index(number[1]) + 1]})")
                and abs(nxt[0]["bbox"][0] - left) < bottom - top
                and 0 < nxt[0]["bbox"][1] - bottom < 1.5 * (bottom - top)
                and any(
                    d.class_name == "plain text"
                    and left * sx < d.bounds[0]
                    and d.bounds[2] < right * sx
                    and d.bounds[1] < height - (top + bottom) * sy / 2 < d.bounds[3]
                    for d in detections
                )
            ):
                rows.append(("publisher_text", line["bbox"]))
        # A publisher badge can be a large symbol overprinted with two
        # smaller letters. Preserve both layers, leaving its label free to
        # translate. The letters alone do not establish an icon.
        if any("*" == s.get("text", "").strip() for l in lines for s in l["spans"]):
            icons = [
                line["bbox"]
                for line in lines
                if line["bbox"][1] < 0.92 * page.rect.height
                and len(line.get("spans", ())) == 1
                and line["spans"][0].get("text", "").strip() in {"*", "●", "■"}
                and 6 <= line["bbox"][2] - line["bbox"][0] <= 24
            ]
            for line in lines:
                spans = line.get("spans", ())
                if not spans or not re.fullmatch(
                    r"[A-Za-zı]{1,3}", spans[0].get("text", "").strip()
                ):
                    continue
                left, top, right, bottom = spans[0].get("bbox", line["bbox"])
                for x0, y0, x1, y1 in icons:
                    if x0 < left < right < x1 and y0 <= top < bottom <= y1:
                        rows.append(("publisher_identity", (x0, y0, x1, y1)))
                        break
        rows.extend(author_note_reference_rows(blocks))
        rows.extend(_display_definition_rows(blocks, page.rect.width))
        rows.extend(matrix_display_rows(blocks))
        rows.extend(outlined_equation_rows(blocks, page))
        rows.extend(inline_artwork_rows(blocks, page))
        # Isolated continuation lines along a page edge can straddle
        # the last pixel of a formula or column box. Keep a complete
        # prose lead-in together with its variables.
        for block in blocks:
            members = block.get("lines", ())
            if not members or len(members) > 40:
                continue
            for i, row in enumerate(members):
                if not row.get("bbox") or tuple(row.get("dir", (1, 0))) != (1, 0):
                    continue
                value = "".join(
                    span.get("text", "") for span in row.get("spans", ())
                ).strip()
                l, t, r, b = row["bbox"]
                if (
                    len(members) == 1
                    and t > 0.88 * page.rect.height
                    and re.match(r"^(?:where|with|and|for)\s", value)
                    and re.search(r"\s(?:is|are|has|can|the|of)$", value)
                    and len(re.findall("[a-z]{3,}", value)) >= 4
                    and r - l > 0.32 * page.rect.width
                ):
                    rows.append(("publisher_text", row["bbox"]))
                elif (
                    len(members) == 1
                    and r - l > page.rect.width * 0.45
                    and re.fullmatch(r"Table\s+[A-Z0-9]+\.\s+.{28,180}\.", value, re.I)
                    and len(re.findall(r"\b[a-z]{3,}\b", value)) >= 4
                    and any(
                        d.class_name == "table"
                        and d.bounds[0] < (l + r) * 0.5 * sx < d.bounds[2]
                        and -2 * (b - t) * sy
                        < d.bounds[1] - (height - t * sy)
                        < 4 * (b - t) * sy
                        for d in detections
                    )
                ):
                    rows.append(("source_table_caption", row["bbox"]))
                elif (
                    0 < i < len(members) - 1
                    and re.fullmatch("[a-zA-Z]{5,24}:", value)
                    and abs(l - members[i - 1]["bbox"][0]) < 1.5
                    and len(
                        re.findall(
                            "[a-z]{3,}",
                            "".join(
                                s.get("text", "")
                                for s in members[i - 1].get("spans", ())
                            ),
                        )
                    )
                    >= 4
                    and 0.1 * (b - t) < members[i + 1]["bbox"][1] - t < 2.5 * (b - t)
                    and members[i + 1]["bbox"][0] > l + 0.8 * (b - t)
                ):
                    # A short final word belongs to the paragraph even
                    # if a letter touches the following display box.
                    leading = members[: i + 1]
                    if all(
                        abs(a["bbox"][0] - l) < 2
                        and tuple(a.get("dir", (1, 0))) == (1, 0)
                        and 0.72 * (b - t) < n["bbox"][1] - a["bbox"][1] < 1.9 * (b - t)
                        for a, n in zip(leading, leading[1:])
                    ):
                        rows.append(
                            (
                                "publisher_text",
                                (
                                    l,
                                    leading[0]["bbox"][1],
                                    max(a["bbox"][2] for a in leading),
                                    b,
                                ),
                            )
                        )
        # An indented closing line can be swallowed by a display when
        # the mathematical notation begins directly underneath. Recover
        # only complete natural-language lead-ins in the same text block.
        for block in blocks:
            group = block.get("lines", ())
            if len(group) < 2 or "bbox" not in block:
                continue
            last = group[-1]
            x, t, r, b = last["bbox"]
            sentence = (
                "".join(s.get("text", "") for s in last.get("spans", ()))
                .strip()
                .replace("ﬁ", "fi")
            )
            if (
                re.fullmatch(
                    r"To [a-z]{3,}(?: [a-zA-Z-]+){3,14},? we [a-z]{3,}:?", sentence
                )
                and tuple(last.get("dir", (1, 0))) == (1, 0)
                and 0.35 * (b - t) < x - block["bbox"][0] < 2.5 * (b - t)
                and any(
                    0 < following["bbox"][1] - b < 2.4 * (b - t)
                    and x < following["bbox"][0] < r
                    and "="
                    in "".join(s.get("text", "") for s in following.get("spans", ()))
                    for following in lines
                    if "bbox" in following
                )
            ):
                rows.append(("publisher_text", last["bbox"]))
        rows.extend(dense_series_rows(blocks, page.rect.width, page.rect.height))
        # Some detectors cut a short strip off the left margin of a
        # full-width paragraph. Only extend the existing text detection
        # for a matching prose block, leaving adjacent equations untouched.
        for block in blocks:
            members = block.get("lines", ())
            if not 2 <= len(members) <= 6 or not block.get("bbox"):
                continue
            x0, y0, x1, y1 = block["bbox"]
            if x1 - x0 < page.rect.width * 0.68 or y1 - y0 > 90:
                continue
            if not all(
                line.get("dir", (1, 0)) == (1, 0) and line.get("spans")
                for line in members
            ):
                continue
            firsts = [line for line in members if abs(line["bbox"][0] - x0) < 1]
            if len(firsts) < 2:
                continue
            prose = " ".join(
                "".join(span.get("text", "") for span in line["spans"])
                for line in firsts
            )
            if len(re.findall(r"\b[a-z]{3,}\b", prose)) < 7 or not re.match(
                r"^(?:[A-Z]{2,5}\s+(?:is|are|can|has|was|were)\s|[a-z]{2,}\s+)", prose
            ):
                continue
            for i, d in enumerate(recovered):
                a, b, c, e = d.bounds
                if (
                    d.class_name == "plain text"
                    and 0 < a - x0 * sx < 2 * (firsts[0]["bbox"][3] - y0) * sx
                    and c >= x1 * sx - 3
                    and b <= height - y1 * sy + 4
                    and e >= height - y0 * sy - 4
                    and e - b < (y1 - y0) * sy + 16
                ):
                    recovered[i] = _LayoutDetection(
                        d.value, d.class_name, (int(x0 * sx) - 1, b, c, e), d.confidence
                    )
                    break
        rows.extend(hanging_author_date_rows(blocks))
        rows.extend(interval_table_headings(blocks))
        if any(d.class_name == "table" for d in detections):
            rows.extend(description_table_cells(blocks))
            rows.extend(coordinate_table_cells(blocks))
        for block in blocks:
            members = block.get("lines", ())
            if (
                1 <= len(members) <= 5
                and "bbox" in block
                and all(line.get("dir", (1, 0)) == (1, 0) for line in members)
            ):
                statement = " ".join(
                    "".join(s.get("text", "") for s in l["spans"]).strip()
                    for l in members
                )
                statement = statement.replace("ﬁ", "fi")
                left, top, right, bottom = block["bbox"]
                if (
                    re.fullmatch(
                        r"(?:[IVXLCDM]+|[A-Z]{1,3}\s+\d+)\.\s+[A-Z][A-Z \-]{4,109}",
                        statement,
                    )
                    and abs(left + right - page.rect.width) < page.rect.width * 0.05
                    and 0.08 < top / page.rect.height < 0.9
                    and all(abs(l["bbox"][1] - top) < 1.5 for l in members)
                    and any(
                        d.class_name == "title"
                        and abs(d.bounds[3] - (height - top * sy)) < 5
                        and abs(d.bounds[1] - (height - bottom * sy)) < 5
                        and abs(d.bounds[0] - left * sx) < 15
                        and abs(d.bounds[2] - right * sx) < 15
                        for d in detections
                    )
                ):
                    rows.append(("source_heading", block["bbox"]))
                elif (
                    len(members) == 2
                    and re.match(
                        r"^Supplement(?:ary|al) Material for [“\"]", statement, re.I
                    )
                    and all(
                        abs(l["bbox"][0] + l["bbox"][2] - page.rect.width)
                        < 0.05 * page.rect.width
                        for l in members
                    )
                    and members[1]["bbox"][1] > members[0]["bbox"][3]
                ):
                    rows.extend(("source_heading", l["bbox"]) for l in members)
                elif re.fullmatch(
                    r"Correction:\s+(?:The|This|In|An)\s+[^{}]{19,275}"
                    r"(?:corrected|fixed|updated|amended)\.",
                    statement,
                ):
                    rows.append(("publisher_text", block["bbox"]))
                elif (
                    statement.startswith("Published by ")
                    and "Creative Commons Attribution" in statement
                    and "distribution of this work" in statement
                    and not re.search(r"@|https?://", statement)
                ):
                    # An entirely italic legal block is already source
                    # artwork. Splitting off its last few glyphs can reflow
                    # just "and DOI" into the other column.
                    fixed = all(
                        re.search("Italic|Oblique", s.get("font", ""), re.I)
                        for row in members
                        for s in row.get("spans", ())
                        if s.get("text", "").strip()
                    )
                    rows.append(
                        (
                            "publisher_identity" if fixed else "publisher_text",
                            block["bbox"],
                        )
                    )
                elif (
                    statement.startswith("Copyright:")
                    and "This is an open-access article distributed" in statement
                    and "Creative Commons Attribution" in statement
                    and not re.search(r"@|https?://", statement)
                ):
                    rows.append(("publisher_text", block["bbox"]))
            if (
                len(members) < 2
                or "bbox" not in block
                or not callable(getattr(page, "search_for", None))
            ):
                continue
            first = "".join(span.get("text", "") for span in members[0]["spans"])
            label = re.match(r"^(Symmetry codes?:)\s*\(i\)", first, re.I)
            if not label:
                continue
            tail = " ".join(
                "".join(s.get("text", "") for s in row["spans"]) for row in members
            )[label.end(1) :]
            # Stacked fractions produce separate, overlapping PDF baselines.
            # Reflowing each as a sentence can split one coordinate in half.
            if (
                len(re.findall(r"\([ivxl]+\)", tail)) < 2
                or not all(re.search(rf"\b{axis}\b", tail) for axis in "xyz")
                or re.search(r"[A-Za-z]{4,}", re.sub(r"\([ivxl]+\)", "", tail))
                or not all(row.get("dir", (1, 0)) == (1, 0) for row in members)
            ):
                continue
            x0, y0, x1, y1 = block["bbox"]
            labels = [
                r
                for r in page.search_for(label[1])
                if abs(r[0] - x0) <= 1
                and y0 - 1 <= r[1] <= y0 + 4
                and r[2] < x1
                and r[3] <= y1 + 1
            ]
            if len(labels) == 1:
                rows.extend(
                    (
                        ("publisher_identity", block["bbox"]),
                        ("source_table_note", tuple(labels[0])),
                    )
                )
                coordinate_rows.update(id(row) for row in members)
        if getattr(page, "number", None) in (0, 1):
            from pdf2zh.identity_layout import italic_address_lines

            rows.extend(italic_address_lines(blocks, page.rect.height))
            rows.extend(email_byline_rows(blocks))
        if getattr(page, "number", None) == 1 and any(
            line["bbox"][1] < page.rect.height * 0.35
            and re.match(
                r"^\((?:Received\s+\d{1,2}\s+[A-Za-z]+\s+\d{4};.{0,100}published(?: online)?\s+"
                r"|Dated:\s+[A-Za-z]+\s+\d{1,2},\s+(?:19|20)\d{2}\)$)",
                "".join(span.get("text", "") for span in line["spans"]).strip(),
            )
            for line in lines
        ):
            # A publisher cover sheet can precede the real first page.
            rows.extend(front_matter_rows(blocks, page.rect.height))
        if getattr(page, "number", None) == 0:
            rows.extend(front_matter_rows(blocks, page.rect.height))
            # Long, justified abstracts sometimes lose just the last
            # character of the penultimate line to a detector margin.
            for block in blocks:
                body = block.get("lines", ())
                if not 7 <= len(body) <= 34 or "bbox" not in block:
                    continue
                left, top, right, bottom = block["bbox"]
                ending = "".join(
                    sp.get("text", "") for sp in body[-1].get("spans", ())
                ).strip()
                em = body[-1]["bbox"][3] - body[-1]["bbox"][1]
                if (
                    top < 0.15 * page.rect.height
                    or bottom > 0.85 * page.rect.height
                    or right - left < 0.46 * page.rect.width
                    or not all(tuple(row.get("dir", (1, 0))) == (1, 0) for row in body)
                    or not all(
                        abs(row["bbox"][0] - left) < 2
                        and row["bbox"][2] - left > 0.78 * (right - left)
                        and 0.7 * em < nxt["bbox"][1] - row["bbox"][1] < 1.65 * em
                        for row, nxt in zip(body, body[1:])
                    )
                    or body[-2]["bbox"][2] < right - 1.5
                    or abs(body[-1]["bbox"][0] - left) > 2
                    or not re.fullmatch(r"[a-zA-Z]+(?:\s+[a-z]+){1,5}\.", ending)
                    or len(ending) > 48
                ):
                    continue
                rows.append(("publisher_text", block["bbox"]))
            rows.extend(institutional_byline_rows(blocks, page.rect.height))
            rows.extend(_centered_title_endings(lines, detections, height, sx, sy))
            for block in blocks:
                members = block.get("lines", ())
                if not members or len(members) > 10 or "bbox" not in block:
                    continue
                note = " ".join(
                    "".join(span.get("text", "") for span in line["spans"])
                    for line in members
                )
                if (
                    block["bbox"][1] > 0.82 * page.rect.height
                    and re.match(
                        r"^https?://(?:dx\.)?doi\.org/10\.\d{4,9}/\S+\s+"
                        r"\d{4}-\d{3}[\dX]/[©ª]\s+(?:19|20)\d{2}\b",
                        note,
                    )
                    and "creativecommons.org/licenses/" in note
                    and all(line.get("dir", (1, 0)) == (1, 0) for line in members)
                ):
                    # The footer is a complete legal notice with its own
                    # identifiers. A detector can cut it mid-word at either
                    # margin. Keep all three fields and the active link.
                    rows.append(("publisher_identity", block["bbox"]))
                if (
                    re.match(
                        r"^(?:Funding|Competing interests|Conflicts? of interest):\s+",
                        note,
                        re.I,
                    )
                    and len(re.findall(r"\b[a-z]{3,}\b", note)) >= 4
                    and all(line.get("dir", (1, 0)) == (1, 0) for line in members)
                ):
                    rows.append(("publisher_text", block["bbox"]))
        for kind, (left, top, right, bottom) in rows:
            recovered.append(
                _LayoutDetection(
                    max((d.value for d in recovered), default=1) + 1,
                    kind,
                    (
                        max(0, int(left * sx) - 1),
                        max(0, int(height - bottom * sy) - 1),
                        min(width - 1, int(right * sx) + 1),
                        min(height - 1, int(height - top * sy) + 1),
                    ),
                    1.0,
                )
            )
    text_of = lambda line: "".join(
        span.get("text", "") for span in line["spans"]
    ).strip()
    for line in lines:
        if id(line) in coordinate_rows or line.get("dir", (1, 0)) != (1, 0):
            continue
        text = text_of(line)
        left, top, right, bottom = line["bbox"]
        kind = None
        if is_metric_table_caption(text):
            kind = "source_table_caption"
        elif (
            getattr(page, "number", None) == 0
            and top > page.rect.height * 0.7
            and re.fullmatch(
                r"[*∗†‡]\s*See (?:the )?acknowledg(?:e)?ments for (?:the )?(?:full )?author list\.",
                text,
                re.I,
            )
            and len(line["spans"]) >= 2
            and line["spans"][0].get("text", "").strip() in {"*", "∗", "†", "‡"}
            and "bbox" in line["spans"][1]
        ):
            left = line["spans"][1]["bbox"][0]
            kind = "publisher_text"
        elif (
            getattr(page, "number", None) == 0
            and top > page.rect.height * 0.8
            and re.fullmatch(
                r"(?:A |The )?(?:full )?list of authors (?:and (?:their )?affiliations )?"
                r"(?:appears|can be found|is given) at the end of (?:the |this )?(?:paper|article)\.",
                text,
                re.I,
            )
        ):
            kind = "publisher_text"
        elif (
            getattr(page, "number", None) == 0
            and top < page.rect.height * 0.48
            and right - left < 0.4 * page.rect.width
            and re.fullmatch(
                r"(?:Received|Accepted|Revised): \d{1,2} [A-Za-z]{3,12} (?:19|20)\d{2}",
                text,
            )
        ):
            # The individual dates may live on separate ruled rows.
            kind = "publisher_text"
        elif (
            getattr(page, "number", None) == 0
            and top > page.rect.height * 0.7
            and re.fullmatch(
                r"Received: \d{1,2} [A-Za-z]+ (?:19|20)\d{2}\s+"
                r"(?:Revised: \d{1,2} [A-Za-z]+ (?:19|20)\d{2}\s+)?"
                r"Accepted: \d{1,2} [A-Za-z]+ (?:19|20)\d{2}",
                text,
            )
        ):
            # This row may precede the affiliation in stream order and
            # have a bitmap publication date directly underneath.
            kind = "publisher_text"
        elif (
            getattr(page, "number", None) == 0
            and top > page.rect.height * 0.7
            and re.fullmatch(
                r"Correspondence(?: to)?:\s+[A-ZÀ-Þ][\w.’' -]{2,100}\s+"
                r"\([\w.+-]+@[\w.-]+\)",
                text,
            )
        ):
            # The dot in a printed domain may be missing from the text
            # layer. Preserve those glyphs and their clickable annotation.
            kind = "publisher_identity"
        elif re.fullmatch(
            r"(?:Extended data|Supplementary (?:information|material)) "
            r"(?:is|are) available for this (?:paper|article) at",
            text,
            re.I,
        ):
            kind = "publisher_text"
        elif top > page.rect.height * 0.87 and re.fullmatch(
            r"Authorized licensed use limited to:.{4,240}Restrictions apply\.", text
        ):
            # Use the original line, including any characters extending
            # beyond either side of a detector's footer box.
            kind = "publisher_identity"
        elif top > 0.90 * page.rect.height and any(
            s.get("font", "").startswith("NatureTitlepiece-") for s in line["spans"]
        ):
            kind = "publisher_identity"
        elif re.fullmatch(
            r"(?:e-?mail|correspondence)\s*:\s*[\w.+-]+@[\w.-]+\.[a-z]{2,20}",
            text,
            re.I,
        ):
            # Leave the contact with its envelope and clickable mailto area.
            kind = "publisher_identity"
        elif re.fullmatch(
            r"(?:The )?authors? declare(?:s)? (?:that (?:they|he|she) (?:have|has) )?"
            r"no (?:competing|conflicts? of) (?:financial )?interests?\.?",
            text,
            re.I,
        ):
            # This line may be 75% of the size of the adjacent heading.
            # A distinct region prevents classifying it as a subscript.
            kind = "publisher_text"
        elif (
            getattr(page, "number", None) == 0
            and top < 0.4 * page.rect.height
            and re.fullmatch(
                r"(?:[A-ZÀ-Þ][\w'’.–-]+\s+){1,5}[A-ZÀ-Þ][\w'’.–-]+ "
                r"<[\w.-]+_at_[\w.-]+_dot_[a-zA-Z]{2,12}>,\s+[A-Z][\w .,()&-]{2,92}",
                text,
            )
        ):
            # Humanities journals sometimes print the contact as a
            # bracketed name with literal _at_ and _dot_ substitutions.
            kind = "publisher_identity"
        elif getattr(page, "number", None) in (0, 1) and re.fullmatch(
            r"Correspondence(?: to)?:\s+[A-ZÀ-Þ][\w.’' -]{2,100}\s+"
            r"\([\w.+-]+@[\w.-]+\.[A-Za-z]{2,20}\)",
            text,
        ):
            # The entire contact row is a single identity: cropping just
            # the ends can detach both the label and the domain suffix.
            kind = "publisher_identity"
        elif (
            re.match(r"^Symmetry codes?:\s*\(i\)", text, re.I)
            and len(re.findall(r"\([ivxl]+\)", text)) >= 2
            and not re.search(r"[A-Za-z]{4,}", text.partition(":")[2])
            and all(re.search(rf"\b{letter}\b", text) for letter in "xyz")
        ):
            # On a single row the detected note may start inside (ii) and
            # stop before (vi). Keep all coordinate triplets with the label.
            kind = "source_table_note"
        elif getattr(page, "number", None) in (0, 1) and re.fullmatch(
            r"Received \d{1,2} [A-Za-z]{3,12} (?:19|20)\d\d;\s*"
            r"(?:received in revised form \d{1,2} [A-Za-z]{3,12} (?:19|20)\d\d;\s*)?"
            r"accepted \d{1,2} [A-Za-z]{3,12} (?:19|20)\d\d",
            text,
            re.I,
        ):
            kind = "publication_dates"
        elif (
            top >= page.rect.height * 0.9
            and re.match(r"^[A-ZÀ-Þ][\w’'-]+ et al\.\s+\((?:19|20)\d{2}\)\.", text)
            and re.search(
                r"(?:https?://(?:dx\.)?doi\.org/|doi:\s*)10\.\d{4,9}/\S+", text, re.I
            )
            and right - left > 0.5 * page.rect.width
        ):
            # A footer-sized bibliographic line sometimes starts a few
            # glyphs before the detector's box, splitting the first surname.
            kind = "publisher_identity"
        elif (
            len(line["spans"]) == 1
            and re.fullmatch(r"[A-Z]", text)
            and ((line["spans"][0].get("color") or 0) & 0xFFFFFF) == 0xFFFFFF
            and any(
                text_of(other) in {"*", "●"}
                and other["bbox"][0] <= left <= right <= other["bbox"][2]
                and other["bbox"][1] <= top <= bottom <= other["bbox"][3]
                for other in lines
            )
        ):
            # The white initial inside the inline publisher badge is artwork.
            # Its neighboring caption still belongs to the translator.
            kind = "publisher_identity"
        elif (
            getattr(page, "number", None) in (0, 1)
            and re.match(r"^Key\s*words\s*:", text, re.I)
            and text.count(",") >= 3
            and not text.endswith((",", ";", "-"))
        ):
            # A detector may see only the middle of a one-line keyword
            # list, splitting even a single word into separately painted
            # fragments. Keep the complete row at its original anchor.
            kind = "publisher_text"
        elif (
            top < page.rect.height * 0.2
            and re.fullmatch(r"(?:Here,? )?[Ww]e [A-Za-z][A-Za-z, '’\-]{14,134}:", text)
            and any(
                0 < other["bbox"][1] - bottom <= 4 * (bottom - top)
                and abs(other["bbox"][0] - left) < bottom - top
                and re.match(r"^\(?1[.)]", text_of(other))
                for other in lines
            )
        ):
            # A list introduction at the top margin is body text even if
            # the detector assigns the short sentence to a running header.
            kind = "publisher_text"
        elif (
            getattr(page, "number", None) == 0
            and top < page.rect.height * 0.45
            and re.match(
                r"^(?:\d{1,2}\)\s*[A-Z]|(?:Department|School|Institute|Faculty|Laboratory|Centre|Center|Physikalisches Institut)\b)",
                text,
            )
            and looks_like_affiliation(text)
            and "," in text
            # Hidden OCR lines may correspond to just one word in an
            # address. Let the page's text region keep the line intact.
            and any(s.get("char_flags", 8) & 24 for s in line["spans"])
        ):
            kind = "source_affiliation"
        elif re.fullmatch(
            r"Supplement(?:ary|al)\s+(?:Note|Section)\s+[A-Z0-9]+[.:]", text
        ):
            titles = [
                other
                for other in lines
                if other is not line
                and other.get("dir", (1, 0)) == (1, 0)
                and re.fullmatch(r"[A-Z][A-Z -]{5,}", text_of(other))
                and abs(other["bbox"][1] - top) < 1
                and 0 <= other["bbox"][0] - right <= 3 * (bottom - top)
            ]
            if len(titles) == 1:
                right = titles[0]["bbox"][2]
                bottom = max(bottom, titles[0]["bbox"][3])
                kind = "source_heading"
        if kind:
            recovered.append(
                _LayoutDetection(
                    max((d.value for d in recovered), default=1) + 1,
                    kind,
                    (
                        max(0, int(left * sx) - 1),
                        max(0, int(height - bottom * sy) - 1),
                        min(width - 1, int(right * sx) + 1),
                        min(height - 1, int(height - top * sy) + 1),
                    ),
                    1.0,
                )
            )
    return recovered


def _centered_title_endings(lines, detections, height, sx, sy):
    """Recover an isolated last word when both rows have title evidence."""
    boxes = [item.bounds for item in detections if item.class_name == "title"]
    if len(boxes) < 2:
        return

    def title_box(row):
        left, top, right, bottom = row["bbox"]
        x, y = sx * (left + right) / 2, height - sy * (top + bottom) / 2
        return next((b for b in boxes if b[0] <= x <= b[2] and b[1] <= y <= b[3]), None)

    for first, last in zip(lines, lines[1:]):
        if any(
            len(row["spans"]) != 1 or row.get("dir", (1, 0)) != (1, 0)
            for row in (first, last)
        ):
            continue
        a, b = first["spans"][0], last["spans"][0]
        em = a.get("size", 0)
        if (
            em < 13
            or abs(b.get("size", 0) - em) > 0.05
            or not a.get("font")
            or a["font"] != b.get("font")
            or len(a["text"].split()) < 4
            or not re.search(r"[a-z]$", a["text"].strip())
            or not re.fullmatch(r"[A-Za-z][a-z-]{2,25}", b["text"].strip())
        ):
            continue
        x0, y0, x1, y1 = first["bbox"]
        u0, v0, u1, v1 = last["bbox"]
        if (
            sy * v1 < height * 0.33
            and 0 <= v0 - y1 < 1.2 * em
            and x0 < u0 < u1 < x1
            and abs(x0 + x1 - u0 - u1) < em
            and title_box(first)
            and title_box(last)
            and title_box(first) != title_box(last)
        ):
            yield "source_heading", (x0, y0, x1, v1)


def _recover_publisher_contact_lines(detections, page, height, width):
    """Keep a publisher's contact lead-in separate from the preceding author list."""
    sx, sy = width / page.rect.width, height / page.rect.height
    recovered = list(detections)
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = "".join(span.get("text", "") for span in line["spans"]).strip()
            if line.get("dir", (1, 0)) != (1, 0) or not re.fullmatch(
                r"Complete contact information is available at:\s*", text
            ):
                continue
            left, top, right, bottom = line["bbox"]
            bounds = (
                max(0, int(left * sx) - 1),
                max(0, int(height - bottom * sy) - 1),
                min(width - 1, int(right * sx) + 1),
                min(height - 1, int(height - top * sy) + 1),
            )
            recovered.append(
                _LayoutDetection(
                    max((x.value for x in recovered), default=1) + 1,
                    "publisher_text",
                    bounds,
                    1.0,
                )
            )
    return recovered


def _recover_supporting_information_link_rows(detections, page, height, width):
    """Translate the availability sentence while retaining its linked URL row."""
    if not callable(getattr(page, "get_links", None)):
        return detections
    uris = {
        link["uri"].split("?", 1)[0].split("#", 1)[0]
        for link in page.get_links()
        if link.get("uri")
    }
    if not uris:
        return detections
    lines = [
        line
        for block in page.get_text("dict")["blocks"]
        for line in block.get("lines", [])
    ]
    text_of = lambda line: "".join(
        span.get("text", "") for span in line["spans"]
    ).strip()
    recovered = list(detections)
    sx, sy = width / page.rect.width, height / page.rect.height
    for prefix in lines:
        if not re.fullmatch(
            r"The Supporting Information is available free of charge at:?",
            text_of(prefix),
        ):
            continue
        x0, y0, x1, y1 = prefix["bbox"]
        following = [
            line
            for line in lines
            if text_of(line).rstrip(".").split("?", 1)[0].split("#", 1)[0] in uris
            and 0 <= line["bbox"][1] - y1 <= 2 * (y1 - y0)
            and abs(line["bbox"][0] - x0) <= y1 - y0
        ]
        if len(following) != 1:
            continue
        for line, kind in (
            (prefix, "publisher_text"),
            (following[0], "publisher_identity"),
        ):
            left, top, right, bottom = line["bbox"]
            bounds = (
                max(0, int(left * sx) - 1),
                max(0, int(height - bottom * sy) - 1),
                min(width - 1, int(right * sx) + 1),
                min(height - 1, int(height - top * sy) + 1),
            )
            recovered.append(
                _LayoutDetection(
                    max((d.value for d in recovered), default=1) + 1, kind, bounds, 1.0
                )
            )
    return recovered


def _recover_caption_line_bounds(detections, page, height, width):
    """Extend clipped caption detections to complete, source-confirmed lines.

    A detector rectangle can end inside a word. Classifying its edge glyphs as
    unrelated text then sends fragments such as ``Ta`` / ``ble 4 ... t`` to the
    translator. Require an explicit numbered caption in the source block and
    substantial overlap with the detected caption; never expand to nearby body
    text, another column, or labels inside the figure/table.
    """
    sx, sy = width / page.rect.width, height / page.rect.height
    blocks = []
    starts = []
    caption = re.compile(
        r"^(Table|Figure|Fig\.?|FIG\.|Scheme|Таблица|Табл\.|Рис\.)\s+([A-Z]?\d+(?:\.\d+)*)[.:]?\s+"
    )
    for block in page.get_text("dict")["blocks"]:
        lines = block.get("lines", [])
        if not lines:
            continue
        first = "".join(s.get("text", "") for s in lines[0]["spans"]).strip()
        if (
            len(lines) >= 2
            and re.fullmatch(
                r"(?:Table|Figure|Fig\.?|FIG\.|Scheme|Таблица|Табл\.|Рис\.)\s+[A-Z]?\d+(?:\.\d+)*[.:]?",
                first,
            )
            and all(row.get("dir", (1, 0)) == (1, 0) for row in lines)
        ):
            a, b = [row["bbox"] for row in lines[:2]]
            em = max(a[3] - a[1], b[3] - b[1])
            if (
                0 <= b[0] - a[2] <= 2.5 * em
                and abs(a[1] - b[1]) <= 0.3 * em
                and abs(a[3] - b[3]) <= 0.3 * em
            ):
                # A typographic gap can make PyMuPDF report a caption
                # label and the remainder of its line as two separate rows.
                first += " " + "".join(s.get("text", "") for s in lines[1]["spans"])
                lines = [
                    {
                        "spans": [{"text": first}],
                        "bbox": (a[0], min(a[1], b[1]), b[2], max(a[3], b[3])),
                    },
                    *lines[2:],
                ]
        label = caption.match(first)
        if label:
            blocks.append((label[1], lines))
            for line in lines:
                text = "".join(s.get("text", "") for s in line["spans"]).strip()
                match = caption.match(text)
                if not match or line.get("dir", (1, 0)) != (1, 0):
                    continue
                left, top, right, bottom = line["bbox"]
                starts.append(
                    (
                        left * sx,
                        right * sx,
                        height - (top + bottom) * sy / 2,
                        match[1],
                        match[2],
                    )
                )
    recovered = []
    next_value = max((d.value for d in detections), default=1) + 1
    for detection in detections:
        if detection.class_name not in {"figure_caption", "table_caption"}:
            recovered.append(detection)
            continue
        x0, y0, x1, y1 = detection.bounds
        bounds = detection.bounds
        kind = detection.class_name
        for label, lines in blocks:
            for line in lines:
                if line.get("dir", (1, 0)) != (1, 0):
                    continue
                left, top, right, bottom = line["bbox"]
                left, right = left * sx, right * sx
                low, high = height - bottom * sy, height - top * sy
                if not (
                    min(x1, right) - max(x0, left) >= 0.5 * (right - left)
                    and min(y1, high) - max(y0, low) >= 0.5 * min(y1 - y0, high - low)
                    and max(x0 - left, right - x1) <= width * 0.25
                ):
                    continue
                bounds = (
                    max(0, min(bounds[0], int(left) - 1)),
                    max(0, min(bounds[1], int(low) - 1)),
                    min(width - 1, max(bounds[2], int(right) + 1)),
                    min(height - 1, max(bounds[3], int(high) + 1)),
                )
                kind = (
                    "table_caption"
                    if label in {"Table", "Таблица", "Табл."}
                    else "figure_caption"
                )
        # Side-by-side panels sometimes share one wide caption detection
        # and even a single PDF text block. Only split if their labelled
        # start lines occupy distinct, non-overlapping horizontal intervals.
        hits = sorted(
            start
            for start in starts
            if x0 - 2 <= start[0] < x1 and y0 - 2 <= start[2] <= y1 + 2
        )
        if len(hits) == 2:
            a, b = hits
            if (
                a[3] == b[3]
                and a[4] != b[4]
                and b[0] - a[0] > 0.22 * width
                and a[1] <= b[0]
                and b[1] <= x1 + 0.04 * width
                and abs(a[2] - b[2]) <= 0.018 * height
                and bounds[2] - b[0] > 0.1 * width
            ):
                cut = int(b[0])
                recovered.extend(
                    (
                        _LayoutDetection(
                            detection.value,
                            kind,
                            (bounds[0], bounds[1], cut - 1, bounds[3]),
                            detection.confidence,
                        ),
                        _LayoutDetection(
                            next_value,
                            kind,
                            (cut, bounds[1], bounds[2], bounds[3]),
                            detection.confidence,
                        ),
                    )
                )
                next_value += 1
                continue
        recovered.append(
            _LayoutDetection(detection.value, kind, bounds, detection.confidence)
        )
    return recovered


def _recover_publisher_cover_lines(detections, page, height, width):
    """Recover publisher citation lines and linked recommendation titles.

    Only a first-page publisher cover with an explicit recommendations heading
    qualifies. Source hyperlinks identify the title lines; author names and
    download notices outside those rectangles remain untouched.
    """
    if getattr(page, "number", None) != 0:
        return detections
    headings = page.search_for("You may also like")
    if not headings:
        return detections
    links = [link["from"] for link in page.get_links() if link.get("from")]
    recovered = list(detections)
    for block in page.get_text("dict")["blocks"]:
        selected = []
        for line in block.get("lines", []):
            text = "".join(span.get("text", "") for span in line["spans"]).strip()
            left, top, right, bottom = line["bbox"]
            is_citation = text.startswith("To cite this article:")
            recommended = (
                len(re.findall(r"[A-Za-z]+", text)) >= 1
                and any(
                    left >= head.x0
                    and top >= head.y1
                    and top - head.y1 < page.rect.height * 0.25
                    for head in headings
                )
                and any(
                    min(right, link.x1) - max(left, link.x0) >= 0.8 * (right - left)
                    and link.y0 <= (top + bottom) / 2 <= link.y1
                    for link in links
                )
            )
            if is_citation or recommended:
                selected.append(line["bbox"])
        if selected:
            sx, sy = width / page.rect.width, height / page.rect.height
            bounds = (
                max(0, int(min(b[0] for b in selected) * sx) - 1),
                max(0, int(height - max(b[3] for b in selected) * sy) - 1),
                min(width - 1, int(max(b[2] for b in selected) * sx) + 1),
                min(height - 1, int(height - min(b[1] for b in selected) * sy) + 1),
            )
            recovered.append(
                _LayoutDetection(
                    max((d.value for d in recovered), default=1) + 1,
                    "publisher_text",
                    bounds,
                    1.0,
                )
            )
            # Text following the linked title within the same source block is
            # the publisher's author list. Preserve its original glyphs, even
            # if PDF extraction omitted accents or initials punctuation.
            for line in block.get("lines", []):
                left, top, right, bottom = line["bbox"]
                if line["bbox"] in selected or not any(
                    left >= head.x0 for head in headings
                ):
                    continue
                if top < min(b[1] for b in selected):
                    continue
                bounds = (
                    max(0, int(left * sx) - 1),
                    max(0, int(height - bottom * sy) - 1),
                    min(width - 1, int(right * sx) + 1),
                    min(height - 1, int(height - top * sy) + 1),
                )
                recovered.append(
                    _LayoutDetection(
                        max(d.value for d in recovered) + 1,
                        "publisher_identity",
                        bounds,
                        1.0,
                    )
                )
    return recovered


def _numbered_note_boxes(lines):
    """Split a confirmed note block at aligned, raised consecutive labels."""
    starts = []
    for idx, line in enumerate(lines):
        spans = [s for s in line["spans"] if s.get("text", "").strip()]
        if len(spans) < 2 or line.get("dir", (1, 0)) != (1, 0):
            continue
        first, body = spans[0:2]
        size = body.get("size", 0)
        if (
            size > 0
            and re.fullmatch(r"\d{1,2}", first["text"].strip())
            and first.get("origin")
            and body.get("origin")
            and 0.4 * size <= first.get("size", 0) <= 0.85 * size
            and 0.15 * size <= body["origin"][1] - first["origin"][1] <= 0.75 * size
            and len(re.findall(r"[A-Za-z]{2,}", body["text"])) >= 3
        ):
            starts.append((idx, int(first["text"]), first["origin"][0], size))
    if len(starts) < 2 or starts[0][0] != 0:
        return []
    if not all(
        n == i + starts[0][1] and abs(x - starts[0][2]) <= 0.45 * em
        for i, (_, n, x, em) in enumerate(starts)
    ):
        return []
    end = len(lines)
    if lines[-1]["spans"] and re.match(
        r"^\s*(?:doi:|https?://)", lines[-1]["spans"][0].get("text", ""), re.I
    ):
        end -= 1
    boxes = []
    cuts = [item[0] for item in starts] + [end]
    for begin, finish in zip(cuts, cuts[1:]):
        section = lines[begin:finish]
        if not section:
            return []
        boxes.append(
            (
                min(row["bbox"][0] for row in section),
                section[0]["bbox"][1],
                max(row["bbox"][2] for row in section),
                section[-1]["bbox"][3],
            )
        )
    return boxes


def _recover_table_note_lines(detections, source_page, height: int, width: int):
    """Recover source-confirmed statistical footnotes inside a figure container.

    A table and the figure below it can share one detector box. Require a
    detected table caption, a genuinely raised smaller footnote marker and a
    complete statistical note; ordinary table cells and plot labels stay intact.
    """
    captions = [item for item in detections if item.class_name == "table_caption"]
    if not captions:
        return detections
    recovered = list(detections)
    scale_x = width / source_page.rect.width
    scale_y = height / source_page.rect.height
    blocks = source_page.get_text("dict")["blocks"]
    # A single table note can run past both edges of its detected box.
    # Match the source baseline and the lower edge of the same table.
    for block in blocks:
        rows = block.get("lines", ())
        if len(rows) != 1 or tuple(rows[0].get("dir", (1, 0))) != (1, 0):
            continue
        row = rows[0]
        text = "".join(s.get("text", "") for s in row["spans"]).strip()
        if not text.endswith(".") or len(re.findall(r"\b[a-z]{3,}\b", text)) < 8:
            continue
        x, top, right, bottom = row["bbox"]
        left, end = x * scale_x, right * scale_x
        low, high = height - bottom * scale_y, height - top * scale_y
        em = high - low
        if not any(
            d.class_name == "table"
            and 0 < d.bounds[1] - high < 1.8 * em
            and abs(d.bounds[0] - left) < em
            for d in detections
        ):
            continue
        for i, d in enumerate(recovered):
            a, b, c, e = d.bounds
            if (
                d.class_name == "table_footnote"
                and left < a < c < end
                and c - a > 0.50 * (end - left)
                and abs(b - low) < 0.4 * em
                and abs(e - high) < 0.4 * em
            ):
                recovered[i] = _LayoutDetection(
                    d.value,
                    d.class_name,
                    (max(0, int(left) - 1), b, min(width - 1, int(end) + 1), e),
                    d.confidence,
                )
                break
    # Two nearly coincident boxes can cut the continuation of a note
    # halfway through a sentence. Use complete physical lines when the
    # label, indent and terminal punctuation confirm one continuous note.
    for i, block in enumerate(blocks):
        rows = block.get("lines", [])
        if len(rows) != 1 or not rows[0]["spans"]:
            continue
        line = rows[0]
        text = "".join(span.get("text", "") for span in line["spans"]).strip()
        if not re.match(r"^Notes?[.:]\s+[A-Z]", text) or re.search(r"[.!?]$", text):
            continue
        left, top, right, bottom = line["bbox"]
        size = line["spans"][0].get("size", 0)
        if not size or not any(
            item.class_name == "table_footnote"
            and item.bounds[0] - 1 <= left * scale_x < item.bounds[2]
            and item.bounds[1]
            <= height - (top + bottom) * scale_y / 2
            <= item.bounds[3]
            for item in detections
        ):
            continue
        for companion in blocks[i + 1 : i + 6]:
            following = companion.get("lines", ())
            if len(following) != 1 or not following[0]["spans"]:
                break
            other = following[0]
            a, b, c, d = other["bbox"]
            tail = "".join(span.get("text", "") for span in other["spans"]).strip()
            if (
                abs(a - left) > 0.28 * size
                or c > right + size
                or not -0.2 * size <= b - bottom <= 0.9 * size
                or abs(other["spans"][0].get("size", 0) - size) > 0.1 * size
                or not re.match(r"^[a-z]", tail)
                or re.search(r"https?://", tail)
            ):
                break
            bottom = d
            if re.search(r"[.!?]$", tail):
                bounds = (
                    max(0, int(left * scale_x) - 1),
                    max(0, int(height - bottom * scale_y) - 1),
                    min(width - 1, int(right * scale_x) + 1),
                    min(height - 1, int(height - top * scale_y) + 1),
                )
                recovered.append(
                    _LayoutDetection(
                        max(d.value for d in recovered) + 1,
                        "source_table_note",
                        bounds,
                        1.0,
                    )
                )
                break
    for block in blocks:
        boxes = _numbered_note_boxes(block.get("lines", []))
        if boxes:
            # Use the full source row only inside a detected note region.
            # A nested weak detection can otherwise split the last word
            # from the line and leave a superscript on the preceding row.
            x, y = boxes[0][0] * scale_x, height - boxes[0][3] * scale_y
            if any(
                d.class_name == "table_footnote"
                and d.bounds[0] - 2 <= x <= d.bounds[2] + 2
                and d.bounds[1] - 2 <= y <= d.bounds[3] + 2
                and d.bounds[1] - 3 <= height - boxes[-1][3] * scale_y
                for d in detections
            ):
                for left, top, right, bottom in boxes:
                    bounds = (
                        max(0, int(left * scale_x) - 1),
                        max(0, int(height - bottom * scale_y)),
                        min(width - 1, int(right * scale_x) + 1),
                        min(height - 1, int(height - top * scale_y)),
                    )
                    recovered.append(
                        _LayoutDetection(
                            max(item.value for item in recovered) + 1,
                            "source_table_note",
                            bounds,
                            1.0,
                        )
                    )
                continue
        for line in block.get("lines", []):
            spans = [span for span in line["spans"] if span.get("text", "").strip()]
            if len(spans) < 2 or line.get("dir", (1, 0)) != (1, 0):
                continue
            marker, body = spans[0], spans[1:]
            text = "".join(span["text"] for span in body).strip()
            if not (
                re.fullmatch(r"[a-z*†‡]", marker["text"].strip())
                and marker["size"] <= 0.85 * body[0]["size"]
                and marker["origin"][1] <= body[0]["origin"][1] - body[0]["size"] * 0.15
                and re.match(
                    r"(?:Data|Values|Results)\s+(?:represent|are|were)\b", text
                )
                and re.search(
                    r"\b(?:mean|median|replicates?|experiments?|deviation|error)\b",
                    text,
                    re.I,
                )
                and len(re.findall(r"[A-Za-z]+", text)) >= 6
            ):
                continue
            left, top, right, bottom = line["bbox"]
            bounds = (
                max(0, int(left * scale_x) - 1),
                max(0, int(height - bottom * scale_y) - 1),
                min(width - 1, int(right * scale_x) + 1),
                min(height - 1, int(height - top * scale_y) + 1),
            )
            x0, y0, x1, y1 = bounds
            if not any(
                0 <= caption.bounds[1] - y1 <= height * 0.16
                and min(x1, caption.bounds[2]) - max(x0, caption.bounds[0])
                >= (x1 - x0) * 0.8
                for caption in captions
            ):
                continue
            if any(
                item.class_name == "table_footnote"
                and _box_iou(bounds, item.bounds) > 0.5
                for item in recovered
            ):
                continue
            recovered.append(
                _LayoutDetection(
                    max(item.value for item in recovered) + 1,
                    "table_footnote",
                    bounds,
                    1.0,
                )
            )
    return recovered


def _recover_abandoned_prose(
    detections: list[_LayoutDetection],
    source_page: Any,
    height: int,
    width: int,
) -> list[_LayoutDetection]:
    """Recover narrowly identifiable prose misclassified as page furniture.

    The layout model can label a supplementary-section heading or the short
    continuation before a displayed equation as ``abandon``.  Confidence alone
    cannot distinguish those from real running heads.  Require visible source
    words below the running-head margin and, for an equation lead-in, a nearby
    displayed formula in the same column.  Figure/table labels remain protected.
    """
    words = source_page.get_text("words")
    scale_x = width / source_page.rect.width
    scale_y = height / source_page.rect.height
    recovered = []
    for detection in detections:
        x0, y0, x1, y1 = detection.bounds
        if detection.class_name != "abandon" or y1 > height * 0.94:
            recovered.append(detection)
            continue
        selected = [
            word
            for word in words
            if x0 <= (word[0] + word[2]) * scale_x / 2 <= x1
            and y0 <= height - (word[1] + word[3]) * scale_y / 2 <= y1
        ]
        text = " ".join(word[4] for word in selected).strip()
        section_heading = re.fullmatch(
            r"(?:Supplementary|Supplemental|Supporting)\s+"
            r"(?:Information|Materials?|Figures?|Tables?|Methods|Notes|"
            r"Results|Discussion|References)(?:\s+[A-Z]?\d+)?\s*[:.]?",
            text,
            re.IGNORECASE,
        )
        equation_lead_in = (
            3 <= len(selected) <= 18
            and (
                re.search(
                    r"\b(?:is|are|can\s+be|may\s+be)\s+"
                    r"(?:given|defined|written|expressed|obtained)\s+"
                    r"(?:by|as|in\s+the\s+form)\s*[:.]?$",
                    text,
                    re.IGNORECASE,
                )
                or (
                    re.fullmatch(
                        r"(?:by|with|from|using) the (?:[A-Za-z-]+ ){0,3}[A-Za-z]{4,}:?",
                        text,
                    )
                    and any(
                        other.class_name == "plain text"
                        and max(
                            abs(a - b) for a, b in zip(other.bounds, detection.bounds)
                        )
                        < 4
                        for other in detections
                    )
                )
            )
            and any(
                other.class_name == "isolate_formula"
                and 0 <= y0 - other.bounds[3] <= height * 0.045
                and min(x1, other.bounds[2]) > max(x0, other.bounds[0])
                for other in detections
            )
        )
        overlaps_figure = any(
            other.class_name in _PRESERVED_LAYOUT_CLASSES
            and min(x1, other.bounds[2]) > max(x0, other.bounds[0])
            and min(y1, other.bounds[3]) > max(y0, other.bounds[1])
            for other in detections
        )
        final_reference = (
            y0 > 0.15 * height
            and y1 - y0 > 0.018 * height
            and "doi.org/" in text
            and author_date_title_spans(text)
        )
        if (
            section_heading or equation_lead_in or final_reference
        ) and not overlaps_figure:
            recovered.append(
                _LayoutDetection(
                    detection.value,
                    "title" if section_heading else "plain text",
                    detection.bounds,
                    detection.confidence,
                )
            )
        else:
            recovered.append(detection)
    return recovered


def _build_layout_mask(
    page_layout: Any,
    height: int,
    width: int,
    source_page: Any = None,
) -> tuple[np.ndarray, dict[int, str]]:
    """Build a mask without letting figure/table boxes erase exact captions."""
    layout_box = np.ones((height, width))
    confidence_map = np.full(layout_box.shape, -np.inf, dtype=np.float32)
    detections = _layout_detections(page_layout, height, width, source_page)
    region_types = {
        detection.value: {
            "source_heading": "title",
            "source_numbered_reference": "plain text",
            "source_table_caption": "table_caption",
            "source_table_text": "table_cell",
            "source_table_note": "table_footnote",
            "source_prose_note": "footnote",
        }.get(detection.class_name, detection.class_name)
        for detection in detections
    }
    text_regions: list[tuple[tuple[int, int, int, int], float]] = []
    semantic_text_regions: list[tuple[tuple[int, int, int, int], float]] = []

    for detection in detections:
        if detection.class_name in _NON_TEXT_LAYOUT_CLASSES:
            continue
        text_regions.append((detection.bounds, detection.confidence))
        if detection.class_name == "title" or detection.class_name in (
            _CAPTION_LAYOUT_CLASSES
        ):
            semantic_text_regions.append((detection.bounds, detection.confidence))
        _paint_layout_region(
            layout_box,
            confidence_map,
            detection.bounds,
            detection.value,
            detection.confidence,
        )

    for detection in detections:
        if detection.class_name not in {"abandon"} | _PRESERVED_LAYOUT_CLASSES:
            continue
        defer_abandon = (
            detection.class_name == "abandon"
            and _abandon_matches_stronger_text_region(
                detection.bounds,
                detection.confidence,
                text_regions,
            )
        )
        _paint_layout_region(
            layout_box,
            confidence_map,
            detection.bounds,
            0,
            detection.confidence,
            force=detection.class_name != "abandon" or not defer_abandon,
        )

    # Captions are semantically translatable even when their detector box overlaps
    # the surrounding figure/table.  Repaint only the exact detected caption box;
    # ordinary text inside figures remains protected.
    for detection in detections:
        if detection.class_name in _CAPTION_LAYOUT_CLASSES:
            _paint_layout_region(
                layout_box,
                confidence_map,
                detection.bounds,
                detection.value,
                detection.confidence,
                force=True,
            )

    # Formula boxes take final precedence inside a caption so their original PDF
    # glyphs and equation numbers are never sent through translation.  A weak
    # formula box that is a near-exact duplicate of a stronger semantic title or
    # caption is a detector conflict, however, rather than an inline formula;
    # retain the stronger semantic label in that narrow case.
    for detection in detections:
        if detection.class_name in _FORMULA_LAYOUT_CLASSES:
            defer_formula = _abandon_matches_stronger_text_region(
                detection.bounds,
                detection.confidence,
                semantic_text_regions,
            )
            _paint_layout_region(
                layout_box,
                confidence_map,
                detection.bounds,
                0,
                detection.confidence,
                force=not defer_formula,
            )

    for detection in detections:
        if detection.class_name in {"publisher_identity", "source_matrix"}:
            _paint_layout_region(
                layout_box,
                confidence_map,
                detection.bounds,
                0,
                detection.confidence,
                force=True,
            )
    # Source font ascenders/descenders overlap adjacent rows. Verified linked
    # title glyphs take priority over the neighbouring author-row rectangle.
    # Numbered address rows include the tops of raised affiliation numbers.
    # With overlapping rectangles, the glyph origin belongs to the higher
    # row. Paint only the postal slots from bottom to top to preserve that
    # ownership without changing precedence for unrelated detections.
    postal = iter(
        sorted(
            (d for d in detections if d.class_name == "postal_affiliation"),
            key=lambda d: d.bounds[3],
        )
    )
    for entry in detections:
        detection = next(postal) if entry.class_name == "postal_affiliation" else entry
        if detection.class_name in {
            "publisher_text",
            "publication_dates",
            "source_affiliation",
            "postal_affiliation",
            "contact_affiliation",
            "centered_affiliation",
            "hanging_reference",
            "dated_reference",
            "source_heading",
            "source_numbered_reference",
            "source_table_caption",
            "source_table_text",
            "source_table_note",
            "source_prose_note",
        }:
            _paint_layout_region(
                layout_box,
                confidence_map,
                detection.bounds,
                detection.value,
                detection.confidence,
                force=True,
            )
    return layout_box, region_types


def _chatgpt_document_task_id(
    stream: bytes,
    *,
    pages=None,
    lang_in="",
    lang_out="",
    prompt=None,
    vfont="",
    vchar="",
    model=None,
    compatible=False,
) -> str:
    """Identify original document/settings, independently of temporary PDF paths."""
    layout_model = None
    if model is not None:
        layout_model = {"type": f"{type(model).__module__}.{type(model).__qualname__}"}
        model_path = getattr(model, "model_path", None)
        if model_path and Path(model_path).is_file():
            digest = hashlib.sha256()
            with Path(model_path).open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            layout_model["sha256"] = digest.hexdigest()
    identity = {
        "version": 1,
        "source_sha256": hashlib.sha256(stream).hexdigest(),
        "pages": sorted(set(pages)) if pages else None,
        "lang_in": lang_in.lower(),
        "lang_out": lang_out.lower(),
        "prompt": getattr(prompt, "template", prompt),
        "vfont": vfont or "",
        "vchar": vchar or "",
        "layout_model": layout_model,
        "compatible": bool(compatible),
    }
    return hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _collect_orcid_badge_bounds(page):
    """Identify only small ORCID-green artwork inside an actual ORCID link."""
    links = [
        link["from"]
        for link in page.get_links()
        if link.get("from") is not None
        and re.match(r"https?://orcid\.org/", link.get("uri") or "", re.I)
    ]
    if not links:
        return ()
    result = []
    for drawing in page.get_drawings():
        rect, color = drawing["rect"], drawing.get("fill")
        if (
            color
            and len(color) == 3
            and max(
                abs(c - expected) for c, expected in zip(color, (0.651, 0.808, 0.224))
            )
            < 0.06
            and 4 <= rect.width <= 10
            and 4 <= rect.height <= 10
            and 0.75 <= rect.width / rect.height <= 1.25
            and any(link.contains(rect) for link in links)
        ):
            result.append(
                (
                    rect.x0,
                    page.rect.height - rect.y1,
                    rect.x1,
                    page.rect.height - rect.y0,
                )
            )
    return tuple(result)


def _collect_source_uri_links(document):
    """Read URI actions directly, including relative URIs reported as Launch."""
    return {
        page.number: coalesce_source_uri_annotations(
            [
                (
                    document.xref_get_key(link["xref"], "A/URI")[1],
                    (
                        link["from"].x0,
                        page.rect.height - link["from"].y1,
                        link["from"].x1,
                        page.rect.height - link["from"].y0,
                    ),
                )
                for link in page.get_links()
                if link.get("xref")
                and link.get("from")
                and document.xref_get_key(link["xref"], "A/S") == ("name", "/URI")
                and document.xref_get_key(link["xref"], "A/URI")[0] == "string"
            ]
        )
        for page in document
    }


def _printed_address_rows(page):
    """Locate printed URI fields even in PDFs with no clickable annotation.

    Some journals paint the underline as a filled rectangle independent of
    both the text and the link. Return only text geometry here. A separate
    path check requires matching endpoints before marking any decoration.
    """
    if getattr(page, "rotation", 0):
        return ()
    height = page.rect.height
    found = []
    for block in page.get_text("dict", flags=0)["blocks"]:
        previous = None
        pending_pmid = False
        for row in block.get("lines", ()):
            if row.get("dir", (1, 0)) != (1, 0):
                previous = None
                continue
            prefix = ""
            for span in row.get("spans", ()):
                value = span.get("text", "")
                text = value.strip()
                if not text:
                    continue
                size = span.get("size", 0)
                if not 4 <= size <= 18 or "origin" not in span or "bbox" not in span:
                    previous = None
                    continue
                x0, _, x1, _ = span["bbox"]
                baseline = height - span["origin"][1]
                address = bool(
                    re.fullmatch(
                        r"(?:https?://|www\.)[^\s]+(?:\s+PubMed\s+PMID:)?|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}",
                        text,
                    )
                )
                wrapped = (
                    previous is not None
                    and span.get("color") == previous[2]
                    and size == previous[3]
                    and 0.8 * size < previous[1] - baseline < 1.8 * size
                    and abs(x0 - previous[0]) < 4 * size
                    and re.fullmatch(r"[\w./%#?&=:+~-]{4,190}", text)
                    and (
                        re.search(r"[./-]", text)
                        or pending_pmid
                        and re.fullmatch(r"\d{5,10}", text)
                    )
                )
                pubmed = re.fullmatch(r"\d{5,10}", text) and re.search(
                    r"\bPMID:\s*$", prefix
                )
                if address or wrapped or pubmed:
                    found.append((x0, x1, baseline, size))
                previous = (
                    (x0, baseline, span.get("color"), size)
                    if address or wrapped
                    else None
                )
                pending_pmid = address and text.endswith("PMID:")
                prefix += value
    return tuple(found)


def _collect_closed_box_strokes(page):
    """Find small outlines made of four strokes, such as a proof-end box.

    TeX emits these four sides separately. Extracting just their horizontal
    sides as fraction rules detaches them from the vertical sides on reflow.
    Require a complete outline with matching stroke style and touching painted
    endpoints; two fraction bars alone are never sufficient evidence.
    """
    horizontal = []
    vertical = []
    for drawing in page.get_drawings():
        items = drawing["items"]
        width = drawing.get("width") or 0
        if (
            drawing.get("type") != "s"
            or len(items) != 1
            or items[0][0] != "l"
            or not 0 < width <= 1.5
            or drawing.get("dashes") != "[] 0"
        ):
            continue
        _, start, end = items[0]
        # PyMuPDF drawings use unrotated page coordinates; layout and pdfminer
        # use the displayed page with a bottom-left origin.
        start = start * page.rotation_matrix
        end = end * page.rotation_matrix
        points = sorted(
            (
                (float(start.x), float(page.rect.height - start.y)),
                (float(end.x), float(page.rect.height - end.y)),
            )
        )
        (x0, y0), (x1, y1) = points
        style = (
            width,
            drawing.get("color"),
            drawing.get("stroke_opacity"),
            drawing.get("lineCap"),
        )
        if abs(y0 - y1) <= 0.005 and 2 <= x1 - x0 <= 14:
            horizontal.append((x0, y0, x1, y1, style))
        elif abs(x0 - x1) <= 0.005 and 2 <= abs(y1 - y0) <= 14:
            vertical.append((x0, min(y0, y1), x1, max(y0, y1), style))

    protected = set()
    for index, top in enumerate(horizontal):
        x0, y0, x1, _, style = top
        for bottom in horizontal[index + 1 :]:
            a, y1, b, _, other_style = bottom
            height = abs(y1 - y0)
            if (
                style != other_style
                or abs(a - x0) > 0.01
                or abs(b - x1) > 0.01
                or not 2 <= height <= 14
                or not 0.4 <= (x1 - x0) / height <= 2.5
            ):
                continue
            low, high = sorted((y0, y1))
            tolerance = style[0] / 2 + 0.02

            def has_side(x):
                return any(
                    vstyle == style
                    and abs(vx - x) <= tolerance
                    and abs(vlow - low) <= tolerance
                    and abs(vhigh - high) <= tolerance
                    for vx, vlow, _, vhigh, vstyle in vertical
                )

            if has_side(x0) and has_side(x1):
                protected.add(tuple(top[:4]))
                protected.add(tuple(bottom[:4]))
    return tuple(sorted(protected))


class _PagePreviewRenderer:
    """Patch a private PDF copy and render one page without full-document saves.

    The source used for layout detection must never see partially translated
    shared XObjects. This private document retains the original xref numbering
    and is created once; only new/changed streams are applied for each snapshot.
    """

    def __init__(self, document: Document, max_dimension: int):
        self.max_dimension = max(256, min(int(max_dimension), 2400))
        self.document = Document(stream=document.tobytes())
        self.applied: dict[int, str] = {}

    def render(self, page_number: int, page_xref: int, patches, resolve_markers):
        for xref, operations in patches.items():
            if self.applied.get(xref) == operations:
                continue
            while self.document.xref_length() <= xref:
                new_xref = self.document.get_new_xref()
                self.document.update_object(new_xref, "<<>>")
            self.document.update_stream(xref, resolve_markers(operations).encode())
            self.applied[xref] = operations
        page = self.document[page_number - 1]
        page.set_contents(page_xref)
        suppress_reflowed_link_borders(page)
        page = self.document.reload_page(page)
        scale = self.max_dimension / max(page.rect.width, page.rect.height)
        return page.get_pixmap(matrix=Matrix(scale, scale), alpha=False).tobytes("png")

    def close(self):
        self.document.close()


def _check_translation_cancelled(cancellation_event):
    if cancellation_event is not None and cancellation_event.is_set():
        raise CancelledError("task cancelled")


def _selected_page_numbers(document: Document, pages):
    selected = set(pages) if pages else None
    return [
        page_number
        for page_number in range(document.page_count)
        if selected is None or page_number in selected
    ]


def translate_patch(
    inf: BinaryIO,
    pages: Optional[list[int]] = None,
    vfont: str = "",
    vchar: str = "",
    thread: int = 0,
    doc_zh: Document = None,
    lang_in: str = "",
    lang_out: str = "",
    service: str = "",
    noto_name: str = "",
    noto: Font = None,
    callback: object = None,
    cancellation_event: asyncio.Event = None,
    model: OnnxModel = None,
    envs: Dict = None,
    prompt: Template = None,
    ignore_cache: bool = False,
    latin: Font = None,
    latin_name: str = LATIN_NAME,
    extended_latin: Font = None,
    extended_latin_name: str = EXTENDED_LATIN_NAME,
    chatgpt_task_id: str = None,
    progress_callback: object = None,
    preview_callback: object = None,
    preview_max_dimension: int = 1400,
    _progress_tracker: TranslationProgressTracker = None,
    ocr_pages=None,
    text_items=None,
    perf=None,
    ultrafast: bool = False,
    **kwarg: Any,
) -> None:
    rsrcmgr = PDFResourceManager()
    layout = {}
    layout_region_types: dict[int, dict[int, str]] = {}
    device = TranslateConverter(
        rsrcmgr,
        vfont,
        vchar,
        thread,
        layout,
        lang_in,
        lang_out,
        service,
        noto_name,
        noto,
        envs,
        prompt,
        ignore_cache,
        chatgpt_task_id=chatgpt_task_id,
    )
    device.layout_region_types = layout_region_types
    device.latin = latin
    device.latin_name = latin_name
    device.extended_latin = extended_latin
    device.extended_latin_name = extended_latin_name
    device.scan_backgrounds = {}
    device.source_spelling = collect_source_spelling(doc_zh)
    if device.source_spelling.binomial_names:
        device.translator.binomial_names = device.source_spelling.binomial_names
    device.source_uri_links = _collect_source_uri_links(doc_zh)
    device.source_closed_box_strokes = {}
    device.printed_address_rows = {}
    device.source_orcid_badges = {}
    device.source_listings = {}
    device.source_bylines = {
        n: marked_byline_rects(doc_zh[n]) for n in range(min(2, len(doc_zh)))
    }
    device.cancellation_event = cancellation_event
    device.translator.cancellation_event = cancellation_event

    assert device is not None
    obj_patch = {}
    interpreter = PDFPageInterpreterEx(rsrcmgr, device, obj_patch)
    selected_pages = set(_selected_page_numbers(doc_zh, pages))
    device.verified_math_codes = verified_math_mappings(doc_zh, selected_pages)
    total_pages = len(selected_pages)
    tracker = _progress_tracker or TranslationProgressTracker(
        total_pages, progress_callback
    )
    device.page_translation_callback = lambda number: tracker.emit(
        "translating", number
    )
    device.preservation_callback = tracker.preserve
    preview_renderer = None
    page_numbers_by_xref: dict[int, int] = {}

    pool = None
    pending_pages = []
    if ultrafast:
        from pdf2zh.ultrafast import ParagraphPool, extract_layout, layout_mask

        if text_items is None:
            inf.seek(0)
            text_items = extract_layout(inf.read(), pages)
            inf.seek(0)
        pool = ParagraphPool(thread or 16)
        device.ultrafast_pool = pool
        device.translator.no_cache = ignore_cache
        if ignore_cache and hasattr(device.translator, "cache"):
            device.translator.cache.enabled = False
    try:
        if preview_callback:
            preview_renderer = _PagePreviewRenderer(doc_zh, preview_max_dimension)
        parser = PDFParser(inf)
        doc = PDFDocument(parser)
        with tqdm.tqdm(total=total_pages) as progress:

            def publish_completed_pages():
                for page_xref in device.take_completed_page_xrefs():
                    _check_translation_cancelled(cancellation_event)
                    page_number = page_numbers_by_xref[page_xref]
                    device.scan_backgrounds.pop(page_number - 1, None)
                    tracker.page_completed(page_number)
                    progress.update()
                    if callback:
                        callback(progress)
                    if preview_renderer is not None:
                        png = preview_renderer.render(
                            page_number,
                            page_xref,
                            obj_patch,
                            device.resolve_uri_underline_markers,
                        )
                        _check_translation_cancelled(cancellation_event)
                        preview_callback(
                            PagePreview(
                                page_number=page_number,
                                completed_pages=tracker.completed_pages,
                                total_pages=total_pages,
                                png_bytes=png,
                            )
                        )

            def direct_page_completed(number, source_page):
                tracker.page_completed(number)
                progress.update()
                if callback:
                    callback(progress)
                if preview_callback:
                    scale = preview_renderer.max_dimension / max(
                        source_page.rect.width, source_page.rect.height
                    )
                    png = source_page.get_pixmap(
                        matrix=Matrix(scale, scale), alpha=False
                    ).tobytes("png")
                    preview_callback(
                        PagePreview(
                            page_number=number,
                            completed_pages=tracker.completed_pages,
                            total_pages=total_pages,
                            png_bytes=png,
                        )
                    )

            for pageno, page in enumerate(PDFPage.create_pages(doc)):
                _check_translation_cancelled(cancellation_event)
                if pageno not in selected_pages:
                    continue
                tracker.emit("analyzing", pageno + 1)
                page.pageno = pageno
                if ultrafast:
                    if unsafe_ocr_overlay(doc_zh[pageno]):
                        tracker.preserve(pageno + 1, 1, "unmasked_scan")
                        direct_page_completed(pageno + 1, doc_zh[pageno])
                        continue
                    if not text_items.get(pageno):
                        direct_page_completed(pageno + 1, doc_zh[pageno])
                        continue
                    page.rotate = 0
                    mask_started = perf_counter()
                    layout[pageno] = layout_mask(page, text_items[pageno])
                    if perf:
                        perf.add("layout_mask", perf_counter() - mask_started)
                else:
                    pix = doc_zh[page.pageno].get_pixmap()
                    image = np.frombuffer(pix.samples_mv, np.uint8).reshape(
                        pix.height, pix.width, 3
                    )[:, :, ::-1]
                    scan_background = prepare_scan_background(
                        doc_zh[page.pageno], image
                    )
                    if scan_background is not None:
                        device.scan_backgrounds[page.pageno] = scan_background
                    elif not (ocr_pages and pageno in ocr_pages) and unsafe_ocr_overlay(
                        doc_zh[pageno]
                    ):
                        tracker.preserve(pageno + 1, 1, "unmasked_scan")
                        direct_page_completed(pageno + 1, doc_zh[pageno])
                        continue
                    page_layout = model.predict(image, imgsz=int(pix.height / 32) * 32)[
                        0
                    ]
                    if ocr_pages and pageno in ocr_pages:
                        tracker.emit("translating", pageno + 1)
                        translate_ocr_page(
                            doc_zh[pageno],
                            page_layout,
                            device.translator,
                            noto,
                            thread,
                            cancellation_event,
                            on_preserve=tracker.preserve,
                        )
                        direct_page_completed(pageno + 1, doc_zh[pageno])
                        continue
                    # kdtree 是不可能 kdtree 的，不如直接渲染成图片，用空间换时间
                    box, page_region_types = _build_layout_mask(
                        page_layout,
                        pix.height,
                        pix.width,
                        doc_zh[page.pageno],
                    )
                    if not hasattr(device, "layout_detections"):
                        device.layout_detections = {}
                    device.layout_detections[page.pageno] = _layout_detections(
                        page_layout, pix.height, pix.width, doc_zh[page.pageno]
                    )
                    layout_region_types[page.pageno] = page_region_types
                    layout[page.pageno] = box
                    device.source_closed_box_strokes[page.pageno] = (
                        _collect_closed_box_strokes(doc_zh[page.pageno])
                    )
                    device.printed_address_rows[page.pageno] = _printed_address_rows(
                        doc_zh[page.pageno]
                    )
                    device.source_orcid_badges[page.pageno] = (
                        _collect_orcid_badge_bounds(doc_zh[page.pageno])
                    )
                    device.source_listings[page.pageno] = source_listing_rects(
                        doc_zh[page.pageno]
                    )
                # 新建一个 xref 存放新指令流
                page.page_xref = doc_zh.get_new_xref()
                doc_zh.update_object(page.page_xref, "<<>>")
                doc_zh.update_stream(page.page_xref, b"")
                doc_zh[page.pageno].set_contents(page.page_xref)
                page_numbers_by_xref[page.page_xref] = pageno + 1
                _check_translation_cancelled(cancellation_event)
                tracker.emit("translating", pageno + 1)
                started = perf_counter()
                interpreter.process_page(page)
                if pool is None:
                    publish_completed_pages()
                else:
                    pending_pages.append(page)
                    device.take_completed_page_xrefs()
                    if perf:
                        perf.add("paragraph_parse", perf_counter() - started)

            if pool is not None:
                started = perf_counter()
                pool.begin_render(
                    lambda: _check_translation_cancelled(cancellation_event)
                )
                if perf:
                    perf.add("translation", perf_counter() - started)
                logger.info(
                    "[ultrafast perf] translating with %d workers", thread or 16
                )
                for page in pending_pages:
                    _check_translation_cancelled(cancellation_event)
                    started = perf_counter()
                    interpreter.process_page(page)
                    publish_completed_pages()
                    if perf:
                        perf.add("typesetting", perf_counter() - started)
                if pool.pending:
                    raise ValueError(
                        "Ultrafast did not render all translated paragraphs"
                    )

            _check_translation_cancelled(cancellation_event)
            for page_xref, translated_ops in device.flush_deferred_pages().items():
                if page_xref not in obj_patch:
                    raise ValueError(
                        f"deferred translation refers to unknown page xref {page_xref}"
                    )
                obj_patch[page_xref] += translated_ops
            publish_completed_pages()
        for xref, operations in obj_patch.items():
            obj_patch[xref] = device.resolve_uri_underline_markers(operations)
        return obj_patch
    finally:
        if pool is not None:
            pool.close()
        if preview_renderer is not None:
            preview_renderer.close()
        device.close()


def translate_stream(
    stream: bytes,
    pages: Optional[list[int]] = None,
    lang_in: str = "",
    lang_out: str = "",
    service: str = "",
    thread: int = 0,
    vfont: str = "",
    vchar: str = "",
    callback: object = None,
    cancellation_event: asyncio.Event = None,
    model: OnnxModel = None,
    envs: Dict = None,
    prompt: Template = None,
    skip_subset_fonts: bool = False,
    ignore_cache: bool = False,
    chatgpt_task_id: str = None,
    progress_callback: object = None,
    preview_callback: object = None,
    preview_max_dimension: int = 1400,
    ultrafast: bool = False,
    mode: str = "fast",
    **kwarg: Any,
):
    _check_translation_cancelled(cancellation_event)
    if mode == "precise":
        if ultrafast:
            raise ValueError("--ultrafast requires fast mode")
        from pdf2zh.precise import translate_precise
        from pdf2zh.precise_output import FastRepair

        def repair_pages(numbers):
            # Retain the user's provider, model, cache, concurrency and
            # cancellation event. Only the flagged pages need a second layout.
            preserved = []

            def record_repairs(event):
                if event.phase == "complete":
                    preserved.extend(event.preserved)

            candidate = translate_stream(
                stream,
                pages=numbers,
                lang_in=lang_in,
                lang_out=lang_out,
                service=service,
                thread=thread,
                vfont=vfont,
                vchar=vchar,
                cancellation_event=cancellation_event,
                model=model if model is not None else OnnxModel.from_pretrained(),
                envs=envs,
                prompt=prompt,
                skip_subset_fonts=skip_subset_fonts,
                ignore_cache=ignore_cache,
                mode="fast",
                progress_callback=record_repairs,
                **kwarg,
            )[0]
            return FastRepair(candidate, tuple(preserved))

        return translate_precise(
            stream,
            pages,
            lang_in,
            lang_out,
            service,
            thread,
            envs,
            prompt,
            ignore_cache,
            vfont,
            vchar,
            skip_subset_fonts,
            cancellation_event,
            progress_callback,
            repair_pages,
        )
    if mode != "fast":
        raise ValueError(f"Unknown translation mode: {mode}")
    text_items = perf = None
    if ultrafast:
        from pdf2zh.ultrafast import PerfTimer, extract_layout

        thread = thread or 16
        perf = PerfTimer()
        text_items = extract_layout(stream, pages)
        perf.step("layout_extract")
    doc_en = doc_zh = None
    try:
        doc_en = Document(stream=stream)
        restore_scientific_symbol_maps(doc_en, _selected_page_numbers(doc_en, pages))
        _progress_tracker = TranslationProgressTracker(
            len(_selected_page_numbers(doc_en, pages)), progress_callback
        )
        _progress_tracker.emit("preparing")
        if service.split(":", 1)[0] == "chatgpt-browser" and chatgpt_task_id is None:
            # Compute before MuPDF rewrites bytes or injects fonts/object IDs.
            chatgpt_task_id = _chatgpt_document_task_id(
                stream,
                pages=pages,
                lang_in=lang_in,
                lang_out=lang_out,
                prompt=prompt,
                vfont=vfont,
                vchar=vchar,
                model=model,
                compatible=kwarg.get("compatible", False),
            )
        font_list = [("tiro", None, None)]

        font_path = prepare_pdf_text_font(download_remote_fonts(lang_out.lower()))
        noto_name = NOTO_NAME
        noto = Font(noto_name, font_path)
        font_list.append((noto_name, font_path, None))
        # CJK target fonts do not cover every author-name character (e.g. Ł/ł).
        # Embed the bundled Roman font as Unicode rather than writing glyph zero.
        latin_name = LATIN_NAME
        latin = Font("tiro")
        font_list.append((latin_name, None, latin.buffer))
        # MuPDF's built-in Latin-script serif covers extended diacritics
        # and Unicode script digits absent from the base 14 Roman font.
        # Keep the original Roman face for math characters it already has.
        extended_latin_name = EXTENDED_LATIN_NAME
        extended_latin = Font(script=1, is_serif=1)
        font_list.append((extended_latin_name, None, extended_latin.buffer))

        stream = io.BytesIO()
        doc_en.save(stream)
        doc_zh = Document(stream=stream)
        restore_publisher_symbols(doc_zh, _selected_page_numbers(doc_zh, pages))
        ocr_pages = (
            set()
            if ultrafast
            else _ocr_pages(doc_zh, pages, lang_in, cancellation_event)
        )
        page_count = doc_zh.page_count
        # font_list = [("GoNotoKurrent-Regular.ttf", font_path), ("tiro", None)]
        font_id = {}
        for page in doc_zh:
            for font in font_list:
                font_id[font[0]] = page.insert_font(
                    font[0], font[1], fontbuffer=font[2]
                )
        xreflen = doc_zh.xref_length()
        for xref in range(1, xreflen):
            for label in ["Resources/", ""]:  # 可能是基于 xobj 的 res
                try:  # xref 读写可能出错
                    font_res = doc_zh.xref_get_key(xref, f"{label}Font")
                    target_key_prefix = f"{label}Font/"
                    if font_res[0] == "xref":
                        resource_xref_id = re.search("(\\d+) 0 R", font_res[1]).group(1)
                        xref = int(resource_xref_id)
                        font_res = ("dict", doc_zh.xref_object(xref))
                        target_key_prefix = ""

                    if font_res[0] == "dict":
                        for font in font_list:
                            target_key = f"{target_key_prefix}{font[0]}"
                            font_exist = doc_zh.xref_get_key(xref, target_key)
                            if font_exist[0] == "null":
                                doc_zh.xref_set_key(
                                    xref,
                                    target_key,
                                    f"{font_id[font[0]]} 0 R",
                                )
                except Exception:
                    pass

        fp = io.BytesIO()

        doc_zh.save(fp)
        obj_patch: dict = translate_patch(fp, **locals())
        _check_translation_cancelled(cancellation_event)
        _progress_tracker.emit("finalizing")

        for obj_id, ops_new in obj_patch.items():
            # ops_old=doc_en.xref_stream(obj_id)
            # print(obj_id)
            # print(ops_old)
            # print(ops_new.encode())
            doc_zh.update_stream(obj_id, ops_new.encode())

        for page in doc_zh:
            if any(xref in obj_patch for xref in page.get_contents()):
                relocate_fraction_artwork(doc_en[page.number], page)
                relocate_reflowed_links(doc_en[page.number], page)
                suppress_reflowed_link_borders(page)

        restore_preserved_font_maps(doc_zh, _selected_page_numbers(doc_zh, pages))
        doc_en.insert_file(doc_zh)
        restore_imported_transparency_groups(doc_zh, doc_en, start_at=page_count)
        restore_imported_named_links(doc_zh, doc_en, start_at=page_count)
        restore_imported_uri_links(doc_zh, doc_en, start_at=page_count)
        for id in range(page_count):
            doc_en.move_page(page_count + id, id * 2 + 1)
        if not (skip_subset_fonts or ultrafast):
            # Rebuild MuPDF's document/font state after replacing content streams
            # and grafting pages. Subsetting those live edited objects can leave
            # stale native font references and crash during tracing or final save.
            # Snapshot both documents before either one's fonts are mutated.
            serialized_zh, serialized_en = doc_zh.write(), doc_en.write()
            doc_zh.close()
            doc_en.close()
            doc_zh = Document(stream=serialized_zh)
            doc_en = Document(stream=serialized_en)
            try:
                subset_preserving_encodings(doc_zh)
                subset_preserving_encodings(doc_en)
            except MemoryError:
                # Font subsetting is an optional space optimization. A
                # failing subsetter may have mutated either document, so
                # discard both and use the already translated snapshots.
                doc_zh.close()
                doc_en.close()
                logger.warning(
                    "Font subsetting ran out of memory; retaining embedded fonts"
                )
            if doc_zh.is_closed:
                # Reopen after the exception traceback and the subsetter's
                # temporary font data are no longer referenced.
                _check_translation_cancelled(cancellation_event)
                doc_zh = Document(stream=serialized_zh)
                doc_en = Document(stream=serialized_en)
            del serialized_zh, serialized_en
        _check_translation_cancelled(cancellation_event)
        serialized_at = perf_counter()
        results = (
            doc_zh.write(deflate=True, garbage=3, use_objstms=1),
            doc_en.write(deflate=True, garbage=3, use_objstms=1),
        )
        if perf:
            perf.add("pdf_serialize", perf_counter() - serialized_at)
            perf.report()
        _progress_tracker.emit("complete")
        return results
    finally:
        for document in (doc_zh, doc_en):
            if document is not None and not document.is_closed:
                document.close()


def convert_to_pdfa(input_path, output_path):
    """
    Convert PDF to PDF/A format

    Args:
        input_path: Path to source PDF file
        output_path: Path to save PDF/A file
    """
    from pikepdf import Dictionary, Name, Pdf

    # Open the PDF file
    pdf = Pdf.open(input_path)

    # Add PDF/A conformance metadata
    metadata = {
        "pdfa_part": "2",
        "pdfa_conformance": "B",
        "title": pdf.docinfo.get("/Title", ""),
        "author": pdf.docinfo.get("/Author", ""),
        "creator": "PDF Math Translate",
    }

    with pdf.open_metadata() as meta:
        meta.load_from_docinfo(pdf.docinfo)
        meta["pdfaid:part"] = metadata["pdfa_part"]
        meta["pdfaid:conformance"] = metadata["pdfa_conformance"]

    # Create OutputIntent dictionary
    output_intent = Dictionary(
        {
            "/Type": Name("/OutputIntent"),
            "/S": Name("/GTS_PDFA1"),
            "/OutputConditionIdentifier": "sRGB IEC61966-2.1",
            "/RegistryName": "http://www.color.org",
            "/Info": "sRGB IEC61966-2.1",
        }
    )

    # Add output intent to PDF root
    if "/OutputIntents" not in pdf.Root:
        pdf.Root.OutputIntents = [output_intent]
    else:
        pdf.Root.OutputIntents.append(output_intent)

    # Save as PDF/A
    pdf.save(output_path, linearize=True)
    pdf.close()


def translate(
    files: list[str],
    output: str = "",
    pages: Optional[list[int]] = None,
    lang_in: str = "",
    lang_out: str = "",
    service: str = "",
    thread: int = 0,
    vfont: str = "",
    vchar: str = "",
    callback: object = None,
    compatible: bool = False,
    cancellation_event: asyncio.Event = None,
    model: OnnxModel = None,
    envs: Dict = None,
    prompt: Template = None,
    skip_subset_fonts: bool = False,
    ignore_cache: bool = False,
    progress_callback: object = None,
    preview_callback: object = None,
    preview_max_dimension: int = 1400,
    ultrafast: bool = False,
    mode: str = "fast",
    **kwarg: Any,
):
    if not files:
        raise PDFValueError("No files to process.")

    missing_files = check_files(files)

    if missing_files:
        print("The following files do not exist:", file=sys.stderr)
        for file in missing_files:
            print(f"  {file}", file=sys.stderr)
        raise PDFValueError("Some files do not exist.")

    output_dir = Path(output or ".")
    output_dir.mkdir(parents=True, exist_ok=True)
    result_files = []

    for file in files:
        downloaded = False
        if type(file) is str and (
            file.startswith("http://") or file.startswith("https://")
        ):
            print("Online files detected, downloading...")
            try:
                r = requests.get(file, allow_redirects=True)
                if r.status_code == 200:
                    with tempfile.NamedTemporaryFile(
                        suffix=".pdf", delete=False
                    ) as tmp_file:
                        print(f"Writing the file: {file}...")
                        tmp_file.write(r.content)
                        file = tmp_file.name
                        downloaded = True
                else:
                    r.raise_for_status()
            except Exception as e:
                raise PDFValueError(
                    f"Errors occur in downloading the PDF file. Please check the link(s).\nError:\n{e}"
                )
        filename = os.path.splitext(os.path.basename(file))[0]

        # PDF/A conversion can rewrite metadata. Preserve the original identity
        # across reruns even when that optional conversion is enabled.
        chatgpt_task_id = None
        if compatible and service.split(":", 1)[0] == "chatgpt-browser":
            chatgpt_task_id = _chatgpt_document_task_id(
                Path(file).read_bytes(),
                pages=pages,
                lang_in=lang_in,
                lang_out=lang_out,
                prompt=prompt,
                vfont=vfont,
                vchar=vchar,
                model=model,
                compatible=True,
            )

        try:
            if compatible:
                with tempfile.TemporaryDirectory(prefix="pdf2zh-pdfa-") as folder:
                    converted = Path(folder) / "input.pdf"
                    convert_to_pdfa(file, str(converted))
                    s_raw = converted.read_bytes()
            else:
                s_raw = Path(file).read_bytes()
        finally:
            if downloaded:
                Path(file).unlink(missing_ok=True)

        s_mono, s_dual = translate_stream(
            s_raw,
            **locals(),
        )
        file_mono = output_dir / f"{filename}-mono.pdf"
        file_dual = output_dir / f"{filename}-dual.pdf"
        doc_mono = open(file_mono, "wb")
        doc_dual = open(file_dual, "wb")
        doc_mono.write(s_mono)
        doc_dual.write(s_dual)
        doc_mono.close()
        doc_dual.close()
        result_files.append((str(file_mono), str(file_dual)))

    return result_files


def download_remote_fonts(lang: str):
    lang = lang.lower()
    LANG_NAME_MAP = {
        **{la: "GoNotoKurrent-Regular.ttf" for la in noto_list},
        **{
            la: f"SourceHanSerif{region}-Regular.ttf"
            for region, langs in {
                "CN": ["zh-cn", "zh-hans", "zh"],
                "TW": ["zh-tw", "zh-hant"],
                "JP": ["ja"],
                "KR": ["ko"],
            }.items()
            for la in langs
        },
    }
    font_name = LANG_NAME_MAP.get(lang, "GoNotoKurrent-Regular.ttf")

    # docker
    font_path = ConfigManager.get("NOTO_FONT_PATH", Path("/app", font_name).as_posix())
    if not Path(font_path).exists():
        font_path, _ = get_font_and_metadata(font_name)
        font_path = font_path.as_posix()

    logger.info(f"use font: {font_path}")

    return font_path
