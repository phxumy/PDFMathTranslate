"""Replace OCR-backed scan text while retaining the original page artwork."""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass, field
import re
from typing import Any

import numpy as np
from pdfminer.layout import LTChar


@dataclass(frozen=True)
class ScanBackground:
    image_name: str
    image_matrix: tuple[float, float, float, float, float, float]
    width: float
    height: float
    preview: np.ndarray | None = field(default=None, repr=False, compare=False)
    blend_state: str | None = None

    def fragment_ops(
        self,
        bounds: tuple[float, float, float, float],
        target_x: float,
        target_y: float,
        scale: float,
    ) -> str:
        """Replay a clipped piece of the existing image, without resampling it."""
        x0, y0, x1, y1 = bounds
        matrix = " ".join(f"{value:f}" for value in self.image_matrix)
        blend = f"/{self.blend_state} gs " if self.blend_state else ""
        return (
            f"ET q {blend}{scale:f} 0 0 {scale:f} "
            f"{target_x - x0 * scale:f} {target_y - y0 * scale:f} cm "
            f"{x0:f} {y0:f} {x1 - x0:f} {y1 - y0:f} re W n "
            f"{matrix} cm /{self.image_name} Do Q BT "
        )


def _dense_ocr_on_white_paper(page, traces, image):
    """Measure paper and ink at OCR letters, independently of photographs."""
    points = [
        ((l + r) / 2, (t + b) / 2)
        for trace in traces
        if trace["type"] == 3
        for code, _, _, (l, t, r, b) in trace["chars"]
        if 0 < code < 128 and chr(code).isalpha()
    ]
    if len(points) < 300:
        return False
    height, width = image.shape[:2]
    sx, sy = width / page.rect.width, height / page.rect.height
    points = np.asarray(points[:: max(1, len(points) // 400)][:512])
    x, y = (points * (sx, sy)).astype(int).T
    valid = (x >= 4) & (y >= 4) & (x < width - 4) & (y < height - 4)
    if valid.sum() < len(points) * 0.94:
        return False
    delta = np.arange(-4, 5)
    pixels = image[
        y[valid, None, None] + delta[None, :, None],
        x[valid, None, None] + delta[None, None, :],
        :3,
    ].min(axis=3)
    paper = (pixels >= 245).mean(axis=(1, 2))
    ink = (pixels < 155).mean(axis=(1, 2))
    return bool(((paper >= 0.26) & (ink > 0.02)).mean() >= 0.74)


def unsafe_ocr_overlay(page):
    """Never print visible target text over an unmasked page-sized scan."""
    if not page.get_images():
        return False
    if not any(
        (x1 - x0) * (y1 - y0) >= 0.85 * page.rect.width * page.rect.height
        for image in page.get_image_info()
        for x0, y0, x1, y1 in [image["bbox"]]
    ):
        return False
    traces = page.get_texttrace()
    hidden = sum(len(t["chars"]) for t in traces if t["type"] == 3)
    return hidden >= 10 and hidden >= 0.9 * sum(len(t["chars"]) for t in traces)


def detect_scan_background(page: Any, rgb_image: np.ndarray) -> ScanBackground | None:
    """Accept only white-paper, axis-aligned scans with a hidden OCR layer.

    A normal PDF with a photograph, visible text, a coloured background, or an
    image nested inside a Form is deliberately left on the existing path.
    """
    traces = page.get_texttrace()
    hidden = sum(len(trace["chars"]) for trace in traces if trace["type"] == 3)
    total = sum(len(trace["chars"]) for trace in traces)
    if hidden < 10 or hidden < 0.9 * total or page.rotation:
        return None
    samples = rgb_image[::4, ::4, :3].astype(np.int16)
    if np.mean(samples.max(axis=2) - samples.min(axis=2) > 12) > 0.01:
        return None
    white = np.mean(samples.min(axis=2) >= 245)
    if white < 0.70 and (
        white < 0.48 or not _dense_ocr_on_white_paper(page, traces, rgb_image)
    ):
        return None
    direct_images = {
        image[0]: image[7] for image in page.get_images(full=True) if image[9] == 0
    }
    for image in page.get_image_info(xrefs=True):
        if image["xref"] not in direct_images:
            continue
        x0, y0, x1, y1 = image["bbox"]
        a, b, c, d, e, f = image["transform"]
        if (
            (x1 - x0) * (y1 - y0) < 0.85 * page.rect.width * page.rect.height
            or abs(b) > 1e-5
            or abs(c) > 1e-5
            or a <= 0
            or d <= 0
        ):
            continue
        return ScanBackground(
            direct_images[image["xref"]],
            (a, 0.0, 0.0, d, e, page.rect.height - f - d),
            page.rect.width,
            page.rect.height,
            # samples_mv is borrowed from a PyMuPDF Pixmap. Reading flow
            # renders this scan only after the next page has replaced that
            # pixmap. Own just the detected scan's pixels until then.
            rgb_image.copy(),
        )
    return None


def prepare_scan_background(page: Any, rgb_image: np.ndarray) -> ScanBackground | None:
    """Register fragment-only Multiply blending after scan detection succeeds."""
    background = detect_scan_background(page, rgb_image)
    if background is None:
        return None
    doc = page.parent
    resource_xref = page.xref
    prefix = "Resources/"
    kind, value = doc.xref_get_key(page.xref, "Resources")
    if kind == "null":
        # Resources are inheritable. A new local dictionary containing only our
        # ExtGState would hide the parent's fonts and images, so first copy the
        # effective dictionary onto this page, preserving all existing entries.
        ancestor = page.xref
        visited = {ancestor}
        while kind == "null":
            parent_kind, parent_value = doc.xref_get_key(ancestor, "Parent")
            if parent_kind != "xref":
                break
            ancestor = int(parent_value.split()[0])
            if ancestor in visited:
                break
            visited.add(ancestor)
            kind, value = doc.xref_get_key(ancestor, "Resources")
        if kind in {"xref", "dict"}:
            effective = (
                doc.xref_object(int(value.split()[0])) if kind == "xref" else value
            )
            doc.xref_set_key(page.xref, "Resources", effective)
            kind, value = doc.xref_get_key(page.xref, "Resources")
    if kind == "xref":
        resource_xref = int(value.split()[0])
        prefix = ""
    kind, value = doc.xref_get_key(resource_xref, prefix + "ExtGState")
    if kind == "xref":
        resource_xref = int(value.split()[0])
        prefix = ""
    else:
        prefix += "ExtGState/"
    name = "PDF2ZHScanMultiply"
    suffix = 0
    while doc.xref_get_key(resource_xref, prefix + name)[0] != "null":
        suffix += 1
        name = f"PDF2ZHScanMultiply{suffix}"
    doc.xref_set_key(resource_xref, prefix + name, "<< /BM /Multiply >>")
    return ScanBackground(
        background.image_name,
        background.image_matrix,
        background.width,
        background.height,
        background.preview,
        name,
    )


def is_hidden_ocr(char: Any) -> bool:
    return getattr(char, "_pdf2zh_source_render_mode", 0) == 3


def scan_prose_sizes(
    chars: list[Any], layout: np.ndarray, region_types: dict[int, str]
) -> dict[int, float]:
    """Estimate body size in regions with independently fitted OCR words.

    A hidden OCR layer can stretch a single letter to fit its word box.
    Using that maximum as paragraph size turns the following normal words
    into subscripts. Use the local median only for noisy text regions.
    Keep actual glyph bounds for masking and copying the original scan.
    """
    samples: dict[int, list[float]] = {}
    height, width = layout.shape
    for char in chars:
        if not is_hidden_ocr(char) or not re.fullmatch(
            r"[A-Za-zÀ-ÖØ-öø-ÿ]", char.get_text()
        ):
            continue
        x, y = int(char.x0), int(char.y0)
        if not (0 <= x < width and 0 <= y < height):
            continue
        region = int(layout[y, x])
        if region_types.get(region) in {
            "plain text",
            "title",
            "figure_caption",
            "table_caption",
            "footnote",
        }:
            samples.setdefault(region, []).append(round(float(char.size), 2))
    result = {}
    for region, sizes in samples.items():
        if len(sizes) < 20 or len(set(sizes)) < 6:
            continue
        median = float(np.median(sizes))
        if median > 0 and sum(
            0.8 * median <= s <= 1.2 * median for s in sizes
        ) >= 0.75 * len(sizes):
            result[region] = median
    return result


def recover_scan_word_edges(
    chars: list[Any], layout: np.ndarray, sizes: dict[int, float]
) -> None:
    """Reconnect the end of a word cut by the edge of a scan's text box."""
    if not sizes:
        return
    height, width = layout.shape
    word = []

    def finish():
        if 2 <= len(word) <= 35:
            regions = {item[1] for item in word}
            supported = regions.intersection(sizes)
            if len(supported) == 1 and regions - supported == {1}:
                selected = next(iter(supported))
                outside = [i for i, t in enumerate(word) if t[1] == 1]
                if outside in (
                    [0],
                    [len(word) - 1],
                    [len(word) - 2, len(word) - 1],
                ) and (len(outside) <= len(word) // 2):
                    for index in outside:
                        _, _, x, y = word[index]
                        layout[y, x] = selected
        word.clear()

    for char in chars:
        x, y = int(char.x0), int(char.y0)
        if not (
            is_hidden_ocr(char)
            and 0 <= x < width
            and 0 <= y < height
            and re.fullmatch("[A-Za-z]", char.get_text())
        ):
            finish()
            continue
        if word:
            last = word[-1][0]
            em = min(last.size, char.size)
            if (
                abs(char.y0 - last.y0) > 0.15 * em
                or not -0.08 * em <= char.x0 - last.x1 <= 0.07 * em
            ):
                finish()
        word.append((char, int(layout[y, x]), x, y))
    finish()


def protect_scan_formulas(
    chars: list[Any], layout: np.ndarray, background: ScanBackground
) -> None:
    """Retain the printed stoichiometry when a hidden OCR layer loses scripts.

    OCR can turn oxygen O into 0 or mistake subscript plus/minus signs for
    punctuation. Use a complete multi-element run as evidence. The renderer
    will copy its image, never the OCR spelling, into the translated text.
    """
    from pdf2zh.translation_quality import chemical_formula_elements

    height, width = layout.shape
    group = []

    def finish(next_char=None):
        if not group:
            return
        text = "".join(ch.get_text() for ch in group)
        match = re.fullmatch(
            r"(?P<chain>(?:[A-Z][a-z]?\d*){2,20})(?:[+−~±-][xyzδ„]?|[xyz])?", text
        )
        if not match or not re.search(r"\d", text):
            return
        elements = chemical_formula_elements(match["chain"])
        if len(set(elements)) < 2:
            return
        for ch in group:
            ch._pdf2zh_scan_fragment = True
        last = group[-1]
        # A low, unrecognized variable may lie between the final OCR sign
        # and the next word. Extend only as far as the last visible ink
        # before the word gap; do not infer or insert a variable.
        if (
            next_char is None
            or background.preview is None
            or text[-1] not in "+−~±-"
            or abs(next_char.y0 - last.y0) > last.size * 0.25
            or not 0.65 * last.size < next_char.x0 - last.x1 < 1.5 * last.size
        ):
            return
        image = background.preview
        sx, sy = image.shape[1] / background.width, image.shape[0] / background.height
        x0 = max(0, int(last.x1 * sx))
        x1 = int((next_char.x0 - 0.24 * last.size) * sx)
        y0 = max(0, int((background.height - last.y0 - 0.60 * last.size) * sy))
        y1 = int((background.height - last.y0 + 0.23 * last.size) * sy)
        ink = np.flatnonzero((image[y0:y1, x0:x1, :3] < 170).any(axis=(0, 2)))
        if len(ink) and ink[-1] < x1 - x0 - 1:
            last.x1 = max(last.x1, (x0 + int(ink[-1]) + 1) / sx)

    region = None
    for ch in chars:
        x, y = int(ch.x0), int(ch.y0)
        cls = int(layout[y, x]) if 0 <= x < width and 0 <= y < height else 0
        eligible = (
            cls > 1
            and is_hidden_ocr(ch)
            and re.fullmatch(r"[a-zA-Z0-9+−~±δ„-]", ch.get_text())
        )
        if group and (
            not eligible
            or cls != region
            or abs(ch.y0 - group[-1].y0) > group[-1].size * 0.28
            or not -0.15 * group[-1].size
            <= ch.x0 - group[-1].x1
            <= 0.16 * group[-1].size
        ):
            finish(ch if cls == region else None)
            group.clear()
        if eligible:
            group.append(ch)
            region = cls
    finish()


def protect_noisy_math(
    chars: list[Any], layout: np.ndarray, sizes: dict[int, float]
) -> None:
    """Keep short OCR-damaged expressions as image fragments between words.

    Old hidden text layers often use quotes for superscripts and tildes
    for relation signs. Reconstruct a local run of math atoms only in a
    noisy region. A normal word, even a short conjunction, ends the run.
    """
    if not sizes:
        return
    _protect_grouped_scan_formulas(chars, layout, sizes)
    height, width = layout.shape
    phrase = []
    word = []
    possible_scripts: dict[str, list[tuple[list[Any], float]]] = {}
    region = None
    short_words = {
        "as",
        "at",
        "an",
        "be",
        "by",
        "do",
        "if",
        "in",
        "is",
        "it",
        "no",
        "of",
        "on",
        "or",
        "so",
        "to",
        "up",
        "we",
        "vs",
    }

    def finish_phrase():
        if not phrase:
            return
        value = "".join(ch.get_text() for ch in phrase)
        if re.fullmatch(r"[A-Z],", value):
            # OCR often decodes a lowered letter as a comma. Keep the exact
            # printed glyphs only when the same isolated variable recurs
            # in noisy math on this page. Never guess a replacement letter.
            possible_scripts.setdefault(value, []).append(
                (phrase.copy(), sizes[region])
            )
        if (
            2 <= len(value) <= 55
            and re.search(r"[A-Za-z]", value)
            and (
                re.search(r'[~±=<>∝/]|["\x27]{2}', value)
                or re.fullmatch(r"[a-zA-Z]{1,3}\([a-zA-Z0-9,]+[)]\.?", value)
            )
            and not re.search(r"[a-z]{4,}|(?i:https?:|www\.)", value)
        ):
            for ch in phrase:
                ch._pdf2zh_scan_fragment = True
                ch._pdf2zh_math_em = sizes[region]
        phrase.clear()

    def finish_word():
        if not word:
            return
        token = "".join(ch.get_text() for ch in word)
        plain = token.strip(".,:;?!()[]-–—").lower()
        if (
            plain in short_words
            or re.search(r"[a-z]{3,}", token)
            or not re.fullmatch(r"""[a-zA-Z0-9.,:()\[\]/'"~±=<>∝+−–—-]+""", token)
        ):
            finish_phrase()
        else:
            phrase.extend(word)
        word.clear()

    previous = None
    for ch in chars:
        x, y = int(ch.x0), int(ch.y0)
        cls = int(layout[y, x]) if 0 <= x < width and 0 <= y < height else 0
        if not is_hidden_ocr(ch) or cls not in sizes:
            finish_word()
            finish_phrase()
            previous = None
            continue
        em = sizes[cls]
        # Record the local prose size even for isolated digits or symbols
        # which the ordinary formula classifier may group at a later stage.
        ch._pdf2zh_noisy_scan_em = em
        if previous is not None:
            gap = ch.x0 - previous.x1
            if (
                region != cls
                or not -0.35 * em <= gap <= 1.15 * em
                or abs(ch.y0 - previous.y0) > 0.50 * em
            ):
                finish_word()
                finish_phrase()
            elif gap > 0.14 * em:
                finish_word()
        region = cls
        if ch.get_text().strip():
            word.append(ch)
        else:
            finish_word()
        previous = ch
    finish_word()
    finish_phrase()
    for occurrences in possible_scripts.values():
        if len(occurrences) >= 2:
            for glyphs, em in occurrences:
                for ch in glyphs:
                    ch._pdf2zh_scan_fragment = True
                    ch._pdf2zh_math_em = em


def _protect_grouped_scan_formulas(chars, layout, sizes):
    """Copy the scan of parenthesized chemical notation, including a wrap.

    Tiny subscript digits and decimal points can be recognized as letters.
    Require repeated element symbols, a count and a continuation in the same
    body region. Never turn OCR guesses into new chemical subscripts.
    """
    from pdf2zh.translation_quality import chemical_formula_elements

    text = "".join(
        ch.get_text() if is_hidden_ocr(ch) and len(ch.get_text()) == 1 else "\0"
        for ch in chars
    )
    # In justified scan captions, OCR may split a single chain into
    # several word boxes, or wrap it after a hyphen. Match only complete
    # element sequences with a terminal count. Preserve the original pixels.
    for match in re.finditer(
        r"(?P<core>(?:[A-Z][a-z]?\d{0,3}-?){2,8}[A-Z][a-z]?\d{1,4})"
        r"(?:\.\d{1,3}|[+−~][xyzδ„]?|o(?![a-z]))?",
        text,
    ):
        core = match["core"].replace("-", "")
        if len(set(chemical_formula_elements(core))) < 3:
            continue
        run = chars[match.start() : match.end()]
        _mark_scan_chain(run, layout, sizes)
    for match in re.finditer(
        r"(?P<prefix>(?:[A-Z][a-z]?\d{0,3}){2,6})-?"
        r"\((?P<group>(?:[A-Z][a-z]?[a-z0-9.~+±−-]{0,8}){2,6})\)"
        r"\d{1,6}(?:[sδxyz](?![a-z]))?",
        text,
    ):
        if (
            not re.search(r"\d", match["prefix"])
            or len(set(chemical_formula_elements(match["prefix"]))) < 2
        ):
            continue
        atoms = re.findall(r"[A-Z][a-z]?", match["group"])
        if len(set(atoms)) < 2 or any(not chemical_formula_elements(x) for x in atoms):
            continue
        _mark_scan_chain(chars[match.start() : match.end()], layout, sizes)


def _mark_scan_chain(run, layout, sizes):
    regions = {
        (
            int(layout[int(ch.y0), int(ch.x0)])
            if 0 <= ch.y0 < layout.shape[0] and 0 <= ch.x0 < layout.shape[1]
            else -1
        )
        for ch in run
    }
    if len(regions) != 1 or not regions.issubset(sizes):
        return
    em = sizes[next(iter(regions))]
    wraps = 0
    for a, b in zip(run, run[1:]):
        if (
            a.get_text() == "-"
            and a.x0 - b.x0 > 4 * em
            and 0.65 * em < a.y0 - b.y0 < 1.8 * em
        ):
            wraps += 1
            if wraps > 1:
                return
        elif abs(a.y0 - b.y0) > 0.48 * em or not -0.3 * em <= b.x0 - a.x1 <= 1.65 * em:
            return
    for ch in run:
        ch._pdf2zh_scan_fragment = True
        ch._pdf2zh_math_em = em


def recover_scan_gap_fragments(
    ltpage: Any, background: ScanBackground, layout: np.ndarray
) -> None:
    """Retain tiny superscripts omitted entirely from a scan's OCR layer.

    Only an ink island high in a short gap between two same-region OCR glyphs
    qualifies. Ordinary spaces, column gaps, and image regions are untouched.
    The island becomes an opaque inline formula, retaining its exact pixels.
    """
    if background.preview is None or getattr(
        ltpage, "_pdf2zh_scan_gaps_checked", False
    ):
        return
    ltpage._pdf2zh_scan_gaps_checked = True
    preview = background.preview
    scale_x = preview.shape[1] / background.width
    scale_y = preview.shape[0] / background.height
    previous = None
    output = []
    for child in ltpage:
        if (
            not isinstance(child, LTChar)
            or not is_hidden_ocr(child)
            or not child.get_text().strip()
        ):
            output.append(child)
            continue
        if previous is not None:
            em = max(float(previous.size), float(child.size))
            gap = float(child.x0) - float(previous.x1)
            px, py = int(previous.x0), int(previous.y0)
            cx, cy = int(child.x0), int(child.y0)
            same_region = (
                0 <= px < layout.shape[1]
                and 0 <= cx < layout.shape[1]
                and 0 <= py < layout.shape[0]
                and 0 <= cy < layout.shape[0]
                and layout[py, px] != 0
                and layout[py, px] == layout[cy, cx]
            )
            if (
                same_region
                and 1.5 * em < gap < 5 * em
                and abs(child.y0 - previous.y0) < 0.2 * em
            ):
                left = max(0, int((previous.x1 + 0.2 * em) * scale_x))
                right = min(preview.shape[1], int((child.x0 - 0.2 * em) * scale_x))
                top = max(0, int((background.height - child.y0 - 1.1 * em) * scale_y))
                bottom = min(
                    preview.shape[0],
                    int((background.height - child.y0 + 0.1 * em) * scale_y),
                )
                ys, xs = np.where(preview[top:bottom, left:right, :3].min(axis=2) < 170)
                if len(xs) >= 4:
                    x0, x1 = (left + xs.min()) / scale_x, (
                        left + xs.max() + 1
                    ) / scale_x
                    y0 = background.height - (top + ys.max() + 1) / scale_y
                    y1 = background.height - (top + ys.min()) / scale_y
                    if (
                        y0 >= child.y0 + 0.35 * em
                        and y1 - y0 <= 0.65 * em
                        and x1 - x0 >= 0.4 * em
                    ):
                        fragment = copy(previous)
                        fragment.set_bbox((x0, y0, x1, y1))
                        fragment.size = y1 - y0
                        fragment.adv = x1 - x0
                        fragment._text = "†"
                        fragment._pdf2zh_scan_fragment = True
                        output.append(fragment)
        output.append(child)
        previous = child
    ltpage._objs = output


def scan_text_bounds(
    chars: list[Any], background: ScanBackground, *, fragment=False
) -> tuple[float, float, float, float]:
    """Pad OCR boxes just enough to cover scan ink outside the font metrics."""
    em = max(float(char.size) for char in chars)
    math_row = all(hasattr(ch, "_pdf2zh_math_em") for ch in chars)
    noisy_row = (
        fragment
        and len(chars) <= 60
        and all(hasattr(ch, "_pdf2zh_noisy_scan_em") for ch in chars)
        and max(ch.y0 for ch in chars) - min(ch.y0 for ch in chars)
        <= 0.58 * chars[0]._pdf2zh_noisy_scan_em
    )
    if math_row or noisy_row:
        typical = float(
            chars[0]._pdf2zh_math_em if math_row else chars[0]._pdf2zh_noisy_scan_em
        )
        baseline = float(np.median([ch.y0 for ch in chars]))
        # An oversized OCR tilde can otherwise copy a complete word from
        # the line above. Restrict the clip to this row's script area.
        return (
            max(0.0, min(ch.x0 for ch in chars) - 0.14 * typical),
            max(0.0, baseline - 0.23 * typical),
            min(background.width, max(ch.x1 for ch in chars) + 0.14 * typical),
            min(background.height, baseline + (0.99 if noisy_row else 1.06) * typical),
        )
    pad = max(0.75, 0.18 * em)
    return (
        max(0.0, min(float(char.x0) for char in chars) - pad),
        max(0.0, min(float(char.y0) for char in chars) - pad),
        min(background.width, max(float(char.x1) for char in chars) + pad),
        min(background.height, max(float(char.y1) for char in chars) + pad),
    )


def scan_line_mask_ops(chars: list[Any], background: ScanBackground) -> str:
    """Mask compact OCR lines, not the whole paragraph or its surrounding art."""
    lines: list[list[Any]] = []
    for char in sorted(chars, key=lambda item: (-float(item.y0), float(item.x0))):
        if not is_hidden_ocr(char) or not char.get_text().strip():
            continue
        for line in lines:
            em = max(float(char.size), float(line[0].size))
            if abs(float(char.y0) - float(line[0].y0)) <= 0.45 * em:
                line.append(char)
                break
        else:
            lines.append([char])
    # On a noisy OCR layer individual word boxes can drift into the ink
    # of the word itself. Neighbouring justified rows bound the correction.
    # Keep the old compact masks for short labels, regular scans and art.
    noisy = (
        len(lines) >= 4
        and len(chars) >= 65
        and len({round(float(ch.size), 2) for ch in chars}) >= 8
    )
    bounds = []
    if noisy:
        typical = float(np.median([ch.size for ch in chars]))
        column_left = float(np.median([min(ch.x0 for ch in line) for line in lines]))
        column_right = float(
            np.percentile([max(ch.x1 for ch in line) for line in lines], 75)
        )

    def add_mask(run):
        x0, y0, x1, y1 = scan_text_bounds(run, background)
        if noisy and len(run) >= 10 and x1 - x0 > 5 * typical:
            if 0 < x0 - column_left < 0.8 * typical:
                x0 = column_left
            if 0 < column_right - x1 < 0.8 * typical:
                x1 = column_right
            x0 = max(0, x0 - 0.18 * typical)
            x1 = min(background.width, x1 + 0.18 * typical)
        bounds.append((x0, y0, x1, y1))

    for line in lines:
        run: list[Any] = []
        for char in sorted(line, key=lambda item: float(item.x0)):
            if run and float(char.x0) - max(float(item.x1) for item in run) > (
                max(
                    1.5 * max(float(char.size), float(run[-1].size)),
                    2.6 * typical if noisy else 0,
                )
            ):
                add_mask(run)
                run = []
            run.append(char)
        if run:
            add_mask(run)
    # LTChar deliberately has no font descent in pdf2zh. Follow connected ink
    # below each compact line until paper resumes, without sweeping across the
    # whitespace separating it from a caption rule or the following line.
    if background.preview is not None:
        image = background.preview
        sx, sy = image.shape[1] / background.width, image.shape[0] / background.height
        em = max((float(char.size) for char in chars), default=0.0)
        expanded = []
        for x0, y0, x1, y1 in bounds:
            left, right = max(0, int(x0 * sx)), min(
                image.shape[1], int(np.ceil(x1 * sx))
            )
            top = max(0, int((background.height - y1) * sy))
            bottom = min(image.shape[0], int(np.ceil((background.height - y0) * sy)))
            limit = min(
                image.shape[0], int(np.ceil((background.height - y0 + 0.5 * em) * sy))
            )
            dark = (image[top:limit, left:right, :3].min(axis=2) < 170).any(axis=1)
            initial_ink = np.flatnonzero(dark[: bottom - top])
            if len(initial_ink):
                last = int(initial_ink[-1])
                gap = 0
                for row in range(last + 1, len(dark)):
                    if dark[row]:
                        last, gap = row, 0
                    else:
                        gap += 1
                        if gap == 2:
                            break
                y0 = min(y0, background.height - (top + last + 1.5) / sy)
            expanded.append((x0, max(0.0, y0), x1, y1))
        bounds = expanded
    rectangles = " ".join(
        f"{x0:f} {y0:f} {x1 - x0:f} {y1 - y0:f} re f" for x0, y0, x1, y1 in bounds
    )
    return f"q 1 g {rectangles} Q " if rectangles else ""


def horizontal_fit_scale(
    *, source_left: float, source_right: float, target_right: float
) -> float:
    """Keep an expanded single-line translation inside its source width."""
    width = source_right - source_left
    extent = target_right - source_left
    return min(1.0, width / extent) if width > 0 and extent > 0 else 1.0


def english_scan_sections_to_preserve(
    texts: list[str],
    *,
    scanned: bool,
    source_language: str,
    target_language: str,
) -> set[int]:
    """Preserve an explicitly labelled English abstract in a Chinese scan.

    This is a narrow bilingual-journal rule, not general language detection.
    Keywords qualify only beside a positively identified English abstract on
    the same page; unlabelled Latin text still follows normal translation.
    """
    if (
        not scanned
        or source_language.lower().replace("_", "-").split("-")[0] != "zh"
        or target_language.lower().replace("_", "-").split("-")[0] != "en"
    ):
        return set()

    def ascii_letters_only(value: str) -> bool:
        letters = [char for char in value if char.isalpha()]
        return len(letters) >= 20 and all(char.isascii() for char in letters)

    english_function_words = {
        "the",
        "of",
        "and",
        "in",
        "to",
        "we",
        "this",
        "is",
        "with",
    }
    abstracts = {
        index
        for index, text in enumerate(texts)
        if re.match(r"\s*Abstract\s*[:：]", text, re.IGNORECASE)
        and ascii_letters_only(text)
        and len(set(re.findall(r"[a-z]+", text.lower())) & english_function_words) >= 3
    }
    if not abstracts:
        return set()
    return abstracts | {
        index
        for index, text in enumerate(texts)
        if re.match(r"\s*Key\s*words\s*[:：]", text, re.IGNORECASE)
        and ascii_letters_only(text)
    }
