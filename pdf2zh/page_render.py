"""Typeset an analyzed page. All objects use PDF lower-left coordinates."""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass
from enum import Enum
from typing import Callable

from pdfminer.layout import LTChar
from pdfminer.utils import Matrix

from pdf2zh.glyphs import TargetFonts, source_code
from pdf2zh.inline_images import stencil_ops
from pdf2zh.line_breaking import (
    CJK_PROHIBITED_LINE_END,
    CJK_PROHIBITED_LINE_START,
    LineBreakUnit,
    iter_line_break_units,
    keep_measurements_together,
)
from pdf2zh.page_plan import (
    _FORMULA_MARKER_RE,
    FLOW_TOKEN_PREFIX,
    ITALIC_SHEAR,
    ITALIC_TAG_PREFIX,
    ITALIC_TAG_RE,
    OriginalTextState,
    RenderPlan,
    RotatedTableCaption,
    _char_baseline,
)
from pdf2zh.page_space import (
    MIN_REFLOW_SCALE,
    PageSpace,
    fit_row_clearance,
    leading_exclusion,
    projected_rows,
    record_ink,
)
from pdf2zh.scanned_pdf import (
    horizontal_fit_scale,
    is_hidden_ocr,
    scan_line_mask_ops,
    scan_text_bounds,
)
from pdf2zh.text_spacing import add_cjk_latin_spacing
from pdf2zh.toc_layout import toc_leader_op
from pdf2zh.translation_quality import measurement_spans

log = logging.getLogger(__name__)


_PLAIN_NUMBER = re.compile(r"\d{1,}(?:[,–-]\d+)*")


def _mark_raised_references(source, target, chars, em):
    """Make flattened citation labels legible after Chinese reflow.

    Require small, raised digits immediately after a printed prose word.
    Exact sequence and occurrence counts must agree in all three views.
    An equation number, chemical subscript or ordinary number with the
    same digits in the paragraph disqualifies an ambiguous label.
    """
    if (
        em <= 0
        or not re.search(r"[a-z]{3}\d", source)
        or not re.search(r"[\u3400-\u9fff]", target)
    ):
        return target
    visible = [c for c in chars if c.get_text().strip()]
    candidates = Counter()
    for i in range(3, len(visible)):
        start = visible[i]
        if not (0.45 * em < start.size < 0.9 * em and start.get_text().isdigit()):
            continue
        prefix = visible[i - 3 : i]
        if not all(
            c.get_text().islower()
            and c.get_text().isascii()
            and 0.9 * em < c.size < 1.1 * em
            and 0.17 * em < _char_baseline(start) - _char_baseline(c) < 0.6 * em
            for c in prefix
        ):
            continue
        if not all(
            -0.08 * em < b.x0 - a.x1 < 0.22 * em
            for a, b in zip(prefix, visible[i - 2 : i + 1])
        ):
            continue
        digits = []
        for j in range(i, min(i + 28, len(visible))):
            c = visible[j]
            if (
                not re.fullmatch(r"[\d,–-]", c.get_text())
                or abs(c.size - start.size) > 0.06 * em
                or abs(_char_baseline(c) - _char_baseline(start)) > 0.08 * em
                or (j > i and not -0.08 * em < c.x0 - visible[j - 1].x1 < 0.25 * em)
            ):
                break
            digits.append(c.get_text())
        label = "".join(digits)
        if re.fullmatch(r"\d{1,3}(?:[,–-]\d{1,3})*", label) and (
            "".join(c.get_text() for c in prefix) + label in source
        ):
            candidates[label] += 1
    if not candidates:
        return target

    def positions(text):
        masked = _FORMULA_MARKER_RE.sub(lambda m: " " * len(m[0]), text)
        return list(_PLAIN_NUMBER.finditer(masked))

    expected = Counter(m[0] for m in positions(source))
    matches = positions(target)
    actual = Counter(m[0] for m in matches)
    for m in reversed(matches):
        value = m[0]
        if (
            candidates[value]
            and candidates[value] == expected[value] == actual[value]
            and not re.search(r"[\d.［\[]\s*$", target[: m.start()])
            and not re.match(r"(?:[.]\d|[%％A-Za-z])", target[m.end() :])
        ):
            target = target[: m.start()] + "[" + value + "]" + target[m.end() :]
    return target


def _table_label_right_limits(texts, paragraphs, formula_texts, rules, source_chars=()):
    """Allow left-aligned labels to share the actual width of their column.

    Require multiple rows followed by aligned arrays of preserved numbers.
    A short label's ink width is not the edge of a cell. Always stop before
    any vertical ruling or content on that baseline.
    """
    rows = []
    for i, (cell, following) in enumerate(zip(paragraphs, paragraphs[1:])):
        if (
            cell.region_kind != "table_cell"
            or cell.size <= 0
            or following.layout_class != 0
            or cell.y1 - cell.y0 > 1.25 * cell.size
            or not -3.0 * cell.size < following.y0 - cell.y0 <= 0.15 * cell.size
            or abs(following.y1 - cell.y1) > 0.15 * cell.size
            or following.x0 - cell.x1 < 0.8 * cell.size
            or following.x1 - following.x0 < 5 * cell.size
            or not re.fullmatch(r"[\w .%+/()-]{3,60}", texts[i].strip())
        ):
            continue
        marker = re.fullmatch(r"\{v(\d+)\}", texts[i + 1].strip())
        if not marker or int(marker[1]) >= len(formula_texts):
            continue
        data = formula_texts[int(marker[1])]
        if re.fullmatch(r"[\d .±%−+\-–]+", data) and len(re.findall(r"\d", data)) >= 4:
            rows.append((i, cell, following))
    result = {}
    for i, cell, data in rows:
        em = cell.size
        limits = [
            other_data.x0
            for j, other, other_data in rows
            if abs(cell.x0 - other.x0) < 0.25 * em
            and abs(data.x0 - other_data.x0) < em
            and abs(cell.size - other.size) < 0.1 * em
            and abs(cell.y0 - other.y0) < 12 * em
        ]
        if len(limits) < 3:
            continue
        edge = min(limits) - 0.65 * em
        for obj in rules:
            if (
                cell.x1 < obj.x0 < edge + 0.3 * em
                and obj.y0 < cell.y1 - 0.15 * em
                and obj.y1 > cell.y0 + 0.15 * em
            ):
                edge = min(edge, obj.x0 - 0.35 * em)
        if edge > cell.x1 + 0.2 * em:
            result[i] = edge
    # A single preserved run can contain the rest of this row *and*
    # several following rows, including cells under the label. Its union
    # box therefore has the wrong left edge. Use the actual source row
    # and require repeated columns of numeric data in the same run.
    for i, cell in enumerate(paragraphs[:-1]):
        em = cell.size
        if (
            i in result
            or em <= 0
            or cell.region_kind != "table_cell"
            or i + 1 >= len(source_chars)
            or paragraphs[i + 1].layout_class != 0
            or cell.y1 - cell.y0 > 1.3 * em
            or not re.fullmatch("[A-Za-z]{2,20}", texts[i].strip())
        ):
            continue
        neighbors = source_chars[i + 1]
        row = [
            c
            for c in neighbors
            if c.get_text().strip() and abs(_char_baseline(c) - cell.y) < 0.25 * em
        ]
        if (
            not row
            or any(c.x0 < cell.x1 + 0.55 * em for c in row)
            or sum(c.get_text().isdigit() for c in row) < 2
        ):
            continue
        start = min(c.x0 for c in row)
        if start - cell.x1 > 6 * em or not any(
            c.get_text().isdigit()
            and c.x0 > cell.x1 + 0.65 * em
            and 0.8 * em < cell.y - _char_baseline(c) < 3.5 * em
            for c in neighbors
        ):
            continue
        edge = min(start - 0.55 * em, cell.x1 + 1.6 * em)
        for obj in rules:
            if (
                cell.x1 < obj.x0 < edge + 0.3 * em
                and obj.y0 < cell.y1 - 0.15 * em
                and obj.y1 > cell.y0 + 0.15 * em
            ):
                edge = min(edge, obj.x0 - 0.35 * em)
        if edge > cell.x1 + 0.2 * em:
            result[i] = edge
    return result


def _paragraph_first_line_origin(index, sources, paragraphs):
    """Do not shrink a source indent occupied by a separately preserved formula."""
    paragraph = paragraphs[index]
    em = paragraph.size
    if paragraph.layout_class <= 0 or paragraph.x <= paragraph.x0 or em <= 0:
        return paragraph.x0
    for prefix_index, prefix in enumerate(paragraphs):
        if prefix_index == index or not re.fullmatch(
            r"(?:\s*\{v\d+\})+\s*", sources[prefix_index]
        ):
            continue
        if (
            prefix.page_id == paragraph.page_id
            and prefix.layout_class == paragraph.layout_class
            and abs(prefix.y - paragraph.y) <= 0.15 * em
            and prefix.y1 - prefix.y0 <= 1.5 * em
            and paragraph.x0 - 0.1 * em <= prefix.x0 < prefix.x1
            and -0.1 * em <= paragraph.x - prefix.x1 <= em
        ):
            return paragraph.x
    return paragraph.x0


def _gen_target_text_op(
    font: str,
    size: float,
    x: float,
    y: float,
    rtxt: str,
    italic: bool = False,
) -> str:
    matrix = f"1 0 {ITALIC_SHEAR:f} 1" if italic else "1 0 0 1"
    return f"/{font} {size:f} Tf {matrix} " f"{x:f} {y:f} Tm [<{rtxt}>] TJ "


def _attached_script_spans(text, formulas, em):
    """A prefix printed as prose can own the first index of a math run."""
    if em <= 0 or not formulas:
        return
    for part in re.finditer(
        r"(?<![a-zA-Z0-9_])(?:[A-Z]{2,8}|[a-zA-Z]|\d+(?:\.\d+)?)\{v(\d+)\}", text
    ):
        idx = int(part[1])
        if idx >= len(formulas):
            continue
        term = formulas[idx]
        if not term.glyphs or term.hidden:
            continue
        first = min(term.glyphs, key=lambda c: c.x0)
        if (
            0.38 * em < first.size < 0.83 * em
            and first.get_text().isalnum()
            and abs(first.x0 - term.anchor) < 0.12 * em
            and not any(abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01 for c in term.glyphs)
        ):
            yield part.span()


def _should_pre_wrap_line_break_unit(
    unit: LineBreakUnit,
    *,
    current_x: float,
    unit_extent: float,
    right_limit: float,
    line_capacity: float,
) -> bool:
    """Return whether an atomic unit should move off a non-empty line.

    An over-wide paired unit cannot fit on any line, but leaving its opening
    punctuation in the small remainder of the current line violates Chinese
    line-ending rules.  Move that unit to a fresh line first, then let the
    renderer's ordinary character fallback split its contents there.  Other
    over-wide non-splittable units (notably formulas) retain their existing
    placement behaviour.
    """
    if current_x + unit_extent <= right_limit:
        return False
    first_visible = next(
        (atom for atom in unit.atoms if not atom.zero_width),
        None,
    )
    starts_with_opening_punctuation = (
        first_visible is not None
        and first_visible.kind == "char"
        and first_visible.text in CJK_PROHIBITED_LINE_END
    )
    return (
        unit_extent <= line_capacity
        or unit.fallback_splittable
        or starts_with_opening_punctuation
    )


def _is_cjk_ideograph(character: str) -> bool:
    return bool(character) and (
        "\u3400" <= character <= "\u4dbf"
        or "\u4e00" <= character <= "\u9fff"
        or "\uf900" <= character <= "\ufaff"
    )


def _centered_paper_title(chars, size, page_width, *, table=False):
    """Require two or more centered baselines with different source widths."""
    if size < (5 if table else 12) or page_width <= 0 or len(chars) < 15:
        return False
    rows = []
    for ch in sorted(chars, key=lambda item: -_char_baseline(item)):
        if not ch.get_text().strip():
            continue
        if not (
            0.74 if table else 0.9
        ) * size <= ch.size <= 1.1 * size or _is_non_horizontal_text_matrix(ch.matrix):
            return False
        if (
            not rows
            or abs(_char_baseline(rows[-1][0]) - _char_baseline(ch)) > 0.16 * size
        ):
            rows.append([])
        rows[-1].append(ch)
    if not 2 <= len(rows) <= 4:
        return False
    bounds = [(min(c.x0 for c in row), max(c.x1 for c in row)) for row in rows]
    centers = [(left + right) / 2 for left, right in bounds]
    return (
        max(centers) - min(centers) < 0.45 * size
        and abs(centers[0] - page_width / 2) < 0.065 * page_width
        and max(r - l for l, r in bounds) >= 0.5 * page_width
        and max(l for l, r in bounds) - min(l for l, r in bounds) > size
    )


def _rebalance_cjk_title_orphan(
    text: str,
    *,
    line_capacity: float,
    character_advance: Callable[[str], float],
    minimum_last_line: int = 4,
) -> str:
    """Move a short CJK suffix to avoid a one/two-character title line.

    This is deliberately limited to unmarked text; formula/style tokens and
    explicit author-supplied newlines retain their exact physical ownership.
    The caller applies it only to detector-confirmed title regions.
    """

    if (
        line_capacity <= 0
        or minimum_last_line < 2
        or "\n" in text
        or "\r" in text
        or _FORMULA_MARKER_RE.search(text)
        or ITALIC_TAG_PREFIX in text
        or FLOW_TOKEN_PREFIX in text
    ):
        return text

    lines: list[tuple[int, int, float]] = []
    line_start = 0
    line_width = 0.0
    for index, character in enumerate(text):
        advance = max(0.0, float(character_advance(character)))
        if index > line_start and line_width + advance > line_capacity:
            lines.append((line_start, index, line_width))
            line_start = index
            line_width = 0.0
        line_width += advance
    lines.append((line_start, len(text), line_width))
    if len(lines) < 2:
        return text

    previous_start, previous_end, _ = lines[-2]
    last_start, last_end, last_width = lines[-1]
    last_count = sum(
        _is_cjk_ideograph(character) for character in text[last_start:last_end]
    )
    if not 0 < last_count < minimum_last_line:
        return text

    move_start = previous_end
    moved = 0
    new_last_width = last_width
    while move_start > previous_start and last_count + moved < minimum_last_line:
        character = text[move_start - 1]
        if not _is_cjk_ideograph(character):
            break
        advance = max(0.0, float(character_advance(character)))
        if new_last_width + advance > line_capacity:
            break
        move_start -= 1
        moved += 1
        new_last_width += advance

    previous_remaining = sum(
        _is_cjk_ideograph(character) for character in text[previous_start:move_start]
    )
    if last_count + moved < minimum_last_line or previous_remaining < minimum_last_line:
        return text
    return text[:move_start].rstrip() + "\n" + text[move_start:].lstrip()


@dataclass(frozen=True, slots=True)
class TargetVerticalFit:
    line_height: float
    render_scale: float
    contained: bool


_MIN_COMPACT_LINE_HEIGHT = 1.15


def _inline_script_offsets(ops, *, count, size, leading, height, scale):
    """Give deep limits and stacked fractions their own interline clearance.

    The limit of a sum may sit a full em below its baseline, much further
    than an ordinary subscript. Move the next row, never a single glyph
    within the formula. Keep the whole paragraph inside its source box.
    """
    step = size * leading
    gaps = [step] * count
    if count > 1 and height > 0 and size > 0:
        bars = {}
        for op in ops:
            if (
                op["type"] == OpType.LINE
                and 0 < op["linewidth"] <= 0.16 * size
                and abs(op["ylen"]) <= 0.02 * size
                and abs(op["xlen"]) >= 0.3 * size
                and abs(op["dy"]) < 0.7 * size
            ):
                left, right = sorted((op["x"], op["x"] + op["xlen"]))
                bars.setdefault(op["lidx"], []).append((left, right))
        above = [0.92 * size] * count
        below = [0.23 * size] * count
        for op in ops:
            index = op.get("lidx", 0)
            if op["type"] != OpType.TEXT or not 0 <= index < count:
                continue
            if (
                0.35 * size <= op["size"] < 0.92 * size
                and -1.8 * size < op["dy"] < -0.55 * size
            ):
                below[index] = max(below[index], -op["dy"] + 0.23 * op["size"])
            if (
                0.4 * size < abs(op["dy"]) < 1.8 * size
                and 0.45 * size <= op["size"] <= 1.1 * size
                and any(
                    left - 0.15 * size <= op["x"] <= right + 0.1 * size
                    for left, right in bars.get(index, ())
                )
            ):
                above[index] = max(above[index], op["dy"] + 0.95 * op["size"])
                below[index] = max(below[index], -op["dy"] + 0.27 * op["size"])
        for i in range(count - 1):
            if below[i] > 0.23 * size or above[i + 1] > 0.92 * size:
                gaps[i] = max(gaps[i], below[i] + above[i + 1])
    if not any(gap > step for gap in gaps):
        return None, scale
    offsets = [0.0]
    for gap in gaps[:-1]:
        offsets.append(offsets[-1] + gap)
    return offsets, min(scale, height / sum(gaps))


def _compact_reference_size(widths, *, size, width, height, default_line_height):
    """Fit short references by wrapping before applying uniform scaling.

    A final page number on a third line can force a two-line reference to
    64% size, leaving much of each line empty. Only reflow when a modest
    reduction saves a line and increases the final rendered font size.
    Widths are for the existing non-breaking units at the original size.
    """
    if not (size > 0 and width > 0 and 1.6 * size <= height <= 4.8 * size):
        return size
    if not widths or max(widths) > width:
        return size

    def fit(scale):
        count, x = 1, 0
        for advance in widths:
            if x and x + advance * scale > width:
                count += 1
                x = 0
            x += advance * scale
        layout = _fit_target_vertical_layout(
            line_count=count,
            font_size=size * scale,
            available_height=height,
            default_line_height=default_line_height,
        )
        return count, scale * layout.render_scale

    lines, original = fit(1)
    if original >= 0.82:
        return size
    for percent in range(99, 79, -1):
        scale = percent / 100
        count, rendered = fit(scale)
        if count < lines and rendered >= original + 0.04:
            return size * scale
    return size


def _fit_target_vertical_layout(
    *,
    line_count: int,
    font_size: float,
    available_height: float,
    default_line_height: float,
) -> TargetVerticalFit:
    """Choose readable leading, then uniformly shrink an overfull paragraph.

    CJK glyphs occupy nearly a full em. Leading below 1.15 makes dense lines
    touch or overlap, especially beside inline superscripts. Keep readable
    leading and uniformly scale the movable
    text/formula geometry so it remains inside the source paragraph box.
    """
    if (
        line_count <= 0
        or font_size <= 0
        or available_height <= 0
        or default_line_height <= 0
    ):
        return TargetVerticalFit(default_line_height, 1.0, False)

    line_height = default_line_height
    minimum_line_height = min(
        default_line_height, _MIN_COMPACT_LINE_HEIGHT if line_count > 1 else 0.95
    )
    while (
        line_count * font_size * line_height > available_height
        and line_height > minimum_line_height
    ):
        line_height = max(
            minimum_line_height,
            round(line_height - 0.05, 10),
        )

    occupied_height = line_count * font_size * line_height
    render_scale = min(1.0, available_height / occupied_height)
    return TargetVerticalFit(line_height, render_scale, True)


def _rotated_table_caption(run):
    """Accept one isolated straight caption, never axes or a numerical table."""
    if not 16 <= len(run) <= 280:
        return None
    first = getattr(run[0], "_pdf2zh_source_text_state", None)
    if not first:
        return None
    _, b, _, _, x, y = first.matrix
    em = abs(b) * first.fontsize
    direction = 1 if b > 0 else -1
    if not 5 <= em <= 18:
        return None
    words = []
    last = 0
    for glyph in run:
        state = getattr(glyph, "_pdf2zh_source_text_state", None)
        if not state:
            return None
        a, b, c, d, u, v = state.matrix
        start = (v - y) * direction
        if (
            max(abs(a), abs(d), abs(b + c)) > 0.001 * abs(b)
            or b * direction <= 0
            or abs(u - x) > 0.12 * em
            or abs(abs(b) * state.fontsize - em) > 0.06 * em
            or state.rise
            or abs(state.scaling - 1) > 0.01
            or not -0.12 * em <= start - last <= 0.8 * em
            or getattr(glyph, "_pdf2zh_source_render_mode", 0) != 0
        ):
            return None
        if start - last > 0.15 * em:
            words.append(" ")
        words.append(glyph.get_text())
        last = start + abs(glyph.y1 - glyph.y0)
    text = " ".join("".join(words).split())
    if not (
        re.fullmatch(
            r"Table\s+[Ss]?\d{1,3}[.:]\s+[A-Za-z][A-Za-z0-9 ,.'’-]{10,240}", text
        )
        and len(re.findall(r"\b[a-z]{3,}\b", text)) >= 3
    ):
        return None
    return RotatedTableCaption(text, x, y, direction, em, last)


def _caption_text_op(caption, translation, font, resource):
    """Align translated glyphs to the same baseline and measured endpoints."""
    text = " ".join(translation.split())
    source = caption.text
    # A two-way interaction is conventionally written 双因素交互作用.
    # Remove only the explicitly matched factor count from this check.
    if re.search(r"(?:双|雙|两|兩|二)因素交互", text):
        source = re.sub(
            r"\b2[- ]ways?(?=\s+interactions?\b)",
            "two-way",
            source,
            count=1,
            flags=re.I,
        )
    label = re.match(r"Table\s+([Ss]?\d{1,3})[.:]", source)
    if (
        not label
        or not re.match(r"表\s*" + re.escape(label[1]) + r"(?!\d)", text)
        or re.findall(r"\d+", text) != re.findall(r"\d+", source)
        or not all(font.has_glyph(ord(c)) for c in text)
    ):
        return None
    width = sum(font.char_lengths(text, caption.size))
    if not 0 < width <= caption.capacity / 0.76:
        return None
    size = caption.size * min(1, caption.capacity / width)
    sign = caption.direction
    state = OriginalTextState(
        matrix=(0, sign, -sign, 0, caption.x, caption.y),
        fontsize=size,
        scaling=1.0,
        rise=0.0,
    )
    raw = "".join(f"{font.has_glyph(ord(c)):04x}" for c in text)
    return _gen_preserved_text_op(resource, state, raw)


def _is_non_horizontal_text_matrix(
    matrix: Matrix,
    tolerance: float = 1e-6,
) -> bool:
    """Return whether the text baseline is meaningfully non-horizontal."""
    a, b, _, _, _, _ = matrix
    baseline_scale = max(abs(a), abs(b))
    return baseline_scale > tolerance and abs(b) > baseline_scale * tolerance


def _has_reversed_text_matrix(matrix: Matrix) -> bool:
    """Detect reflected glyph axes, including horizontal mirrored symbols."""
    a, _, _, d, _, _ = matrix
    return a < 0 or d < 0


def _requires_source_text_transform(
    state: OriginalTextState,
    tolerance: float = 1e-6,
) -> bool:
    """Keep transforms that one horizontal font size cannot reproduce.

    This is a rendering decision for glyphs already protected by layout.  A
    stretched or sheared prose font alone must not prevent its translation.
    """
    a, b, c, d, _, _ = state.matrix
    scale = max(abs(a), abs(b), abs(c), abs(d), tolerance)
    return (
        _has_reversed_text_matrix(state.matrix)
        or abs(b) > scale * tolerance
        or abs(c) > scale * tolerance
        or abs(a - d) > scale * tolerance
        or abs(state.scaling - 1.0) > tolerance
    )


def _gen_preserved_text_op(
    font: str,
    state: OriginalTextState,
    rtxt: str,
) -> str:
    """Rebuild protected transformed text without losing its source matrix."""
    a, b, c, d, e, f = state.matrix
    return (
        f"/{font} {state.fontsize:f} Tf "
        f"{state.scaling * 100:f} Tz {state.rise:f} Ts "
        f"{a:f} {b:f} {c:f} {d:f} {e:f} {f:f} Tm "
        f"[<{rtxt}>] TJ 100 Tz 0 Ts "
    )


def _source_fill_color_op(char: LTChar) -> str:
    """Keep the device or named fill color of an original protected glyph."""
    color = getattr(getattr(char, "graphicstate", None), "ncolor", None)
    colorspace = getattr(char, "ncs", None)
    name = getattr(colorspace, "name", None)
    expected = {"DeviceGray": (1, "g"), "DeviceRGB": (3, "rg"), "DeviceCMYK": (4, "k")}
    resource_name = getattr(colorspace, "_pdf2zh_resource_name", None)
    prefix = ""
    if name in ("ICCBased", "DeviceN") and isinstance(resource_name, str):
        # PDF names escape delimiters and arbitrary bytes using #XX, not string
        # quoting.  The page or figure retains this source resource dictionary.
        encoded_name = "".join(
            (
                chr(value)
                if 33 <= value <= 126 and chr(value) not in "()<>[]{}/%#"
                else f"#{value:02X}"
            )
            for value in resource_name.encode("utf-8")
        )
        prefix = f"/{encoded_name} cs "
        expected[name] = (colorspace.ncomponents, "scn")
    if name not in expected or color is None:
        return ""
    count, operator = expected[name]
    components = color if isinstance(color, (tuple, list)) else (color,)
    if len(components) != count:
        return ""
    try:
        return (
            prefix
            + " ".join(f"{float(value):f}" for value in components)
            + f" {operator} "
        )
    except (TypeError, ValueError):
        return ""


def _with_source_fill_color(ops: str, fill_color: str) -> str:
    # Color belongs to this source glyph, not the following translated text.
    return f"q {fill_color}{ops}Q " if fill_color else ops


class OpType(Enum):
    TEXT = "text"
    INLINE_STENCIL = "inline_stencil"
    PRESERVED_TEXT = "preserved_text"
    SCANNED_FRAGMENT = "scanned_fragment"
    LINE = "line"


def gen_op_line(x, y, xlen, ylen, linewidth, ink=""):
    if ink and not ylen:
        return f"ET q {ink} {x:f} {y-linewidth/2:f} {xlen:f} {linewidth:f} re f Q BT "
    return f"ET q 1 0 0 1 {x:f} {y:f} cm [] 0 d 0 J {linewidth:f} w 0 0 m {xlen:f} {ylen:f} l S Q BT "


def _paint(ops_vals, render_x, render_y, render_scale, drawn_stencils, scan_background):
    """Convert approved positions into PDF operators. This never changes placement."""
    for vals in ops_vals:
        if vals["type"] == OpType.TEXT:
            yield (
                _with_source_fill_color(
                    _gen_target_text_op(
                        vals["font"],
                        vals["size"] * render_scale,
                        render_x(vals),
                        render_y(vals),
                        vals["rtxt"],
                        vals.get("italic", False),
                    ),
                    vals.get("fill_color", ""),
                )
            )
        elif vals["type"] == OpType.PRESERVED_TEXT:
            yield (
                _with_source_fill_color(
                    _gen_preserved_text_op(vals["font"], vals["state"], vals["rtxt"]),
                    vals.get("fill_color", ""),
                )
            )
        elif vals["type"] == OpType.INLINE_STENCIL:
            glyph = vals["glyph"]
            yield (
                stencil_ops(
                    glyph._pdf2zh_inline_stencils,
                    render_x(vals),
                    render_y(vals),
                    glyph.x0,
                    glyph.y0,
                    render_scale,
                    drawn_stencils,
                )
            )
        elif vals["type"] == OpType.SCANNED_FRAGMENT:
            yield (
                scan_background.fragment_ops(
                    vals["bounds"],
                    render_x(vals),
                    render_y(vals),
                    render_scale,
                )
            )
        elif vals["type"] == OpType.LINE:
            if polygon := vals.get("polygon"):
                x, y = render_x(vals), render_y(vals)
                vertices = " ".join(
                    f"{x + a * render_scale:f} {y + b * render_scale:f} {'l' if j else 'm'}"
                    for j, (a, b) in enumerate(polygon)
                )
                yield f"ET q 0 g {vertices} h f Q BT "
                continue
            yield (
                gen_op_line(
                    render_x(vals),
                    render_y(vals),
                    vals["xlen"] * render_scale,
                    vals["ylen"] * render_scale,
                    vals["linewidth"] * render_scale,
                    vals.get("ink", ""),
                )
            )


def _formula_ops(device, formula, x, fix, lidx, scan_background, moved_fills):
    """Emit all children from one anchor using the same coordinate transform."""
    if scan_background is not None and all(
        is_hidden_ocr(char) for char in formula.glyphs
    ):
        # OCR fonts are often unembedded or have unusable glyph
        # codes. Move the exact original scan fragment instead.
        bounds = scan_text_bounds(formula.glyphs, scan_background, fragment=True)
        yield {
            "type": OpType.SCANNED_FRAGMENT,
            "bounds": bounds,
            "x": x + bounds[0] - formula.anchor,
            "dy": fix + bounds[1] - formula.glyphs[0].y0,
            "lidx": lidx,
        }
    for vch in formula.glyphs:  # 排版公式字符
        if getattr(vch, "_pdf2zh_inline_stencils", None):
            yield {
                "type": OpType.INLINE_STENCIL,
                "glyph": vch,
                "x": x + vch.x0 - formula.anchor,
                "dy": fix + vch.y0 - formula.glyphs[0].y0,
                "lidx": lidx,
            }
            continue
        if scan_background is not None and is_hidden_ocr(vch):
            continue
        source_state = getattr(
            vch,
            "_pdf2zh_source_text_state",
            None,
        )
        preserve_source_transform = source_state is not None and (
            _is_non_horizontal_text_matrix(source_state.matrix)
            or _has_reversed_text_matrix(source_state.matrix)
            or (
                getattr(vch, "_pdf2zh_layout_class", None) == 0
                and (
                    _requires_source_text_transform(source_state)
                    or getattr(vch, "_pdf2zh_preserved_code", False)
                    or getattr(vch, "_pdf2zh_preserved_identity", False)
                )
            )
        )
        if preserve_source_transform:
            source_font = device.fontid[vch.font]
            yield {
                "type": OpType.PRESERVED_TEXT,
                "font": source_font,
                "state": source_state,
                "rtxt": source_code(vch),
                "fill_color": _source_fill_color_op(vch),
            }
            continue
        yield {
            "type": OpType.TEXT,
            "font": device.fontid[vch.font],
            "size": vch.size,
            "x": x + vch.x0 - formula.anchor,
            "dy": fix + vch.y0 - formula.glyphs[0].y0,
            "rtxt": source_code(vch),
            "lidx": lidx,
            "italic": False,
            "fill_color": _source_fill_color_op(vch),
        }
    for l in formula.rules:  # 排版公式线条
        if l.linewidth < 5:  # hack 有的文档会用粗线条当图片背景
            if hasattr(l, "_pdf2zh_fraction_marker"):
                moved_fills.add(l._pdf2zh_fraction_marker)
            yield {
                "type": OpType.LINE,
                "ink": getattr(l, "_pdf2zh_fraction_ink", ""),
                "polygon": getattr(l, "_pdf2zh_polygon", None),
                "x": l.pts[0][0] + x - formula.anchor,
                "dy": l.pts[0][1] + fix - formula.glyphs[0].y0,
                "linewidth": l.linewidth,
                "xlen": l.pts[1][0] - l.pts[0][0],
                "ylen": l.pts[1][1] - l.pts[0][1],
                "lidx": lidx,
            }


def _original_text(device, chars):
    """Replay the original font codes, matrices, rise and color, even for PUA."""
    for char in chars:
        # An untouched image is still in the source graphics stream.
        if hasattr(char, "_pdf2zh_inline_stencils"):
            continue
        state = char._pdf2zh_source_text_state
        op = _gen_preserved_text_op(device.fontid[char.font], state, source_code(char))
        mode = getattr(char, "_pdf2zh_source_render_mode", 0)
        if mode:
            op = f"{mode} Tr {op}0 Tr "
        yield _with_source_fill_color(op, _source_fill_color_op(char))


def _preflight(plan, fonts, rejected):
    """Verify bindings before a single mask, image, rule or text op is committed."""
    active = {}
    artwork = {}
    for i, target in enumerate(plan.targets):
        if i in rejected or i in plan.assets.side_captions:
            continue
        for match in _FORMULA_MARKER_RE.finditer(target):
            number = "".join(match[1].split())
            if not number or len(number) > 9 or int(number) >= len(plan.formulas):
                rejected[i] = "unknown_formula"
                break
            token = int(number)
            if token in active:
                rejected[i] = rejected[active[token]] = "duplicate_formula"
            elif not plan.formulas[token].glyphs:
                rejected[i] = "empty_formula"
            for key in plan.formulas[token].artwork():
                if key in artwork:
                    rejected[i] = rejected[artwork[key]] = "duplicate_artwork"
                artwork[key] = i
            active[token] = i
        plain = ITALIC_TAG_RE.sub(
            "", _FORMULA_MARKER_RE.sub("", add_cjk_latin_spacing(target))
        )
        if any(fonts.lookup(c) is None for c in set(plain) - {"\n", "\r"}):
            rejected.setdefault(i, "unavailable_glyph")
    # Unlike a styled word, a composite formula may never be released as
    # prose. A valid placeholder alone does not prove its artwork survived.
    for token, original in enumerate(plan.source_formulas):
        if original.hidden or not original.attached:
            continue
        owner = original.owner
        if (
            not 0 <= owner < len(plan.sources)
            or f"{{v{token}}}" not in plan.sources[owner]
        ):
            continue  # retired slot
        current = plan.formulas[token]
        if (
            active.get(token) != owner
            or original.rules != current.rules
            or original.glyphs != current.glyphs
        ):
            rejected.setdefault(owner, "detached_artwork")
    for i, row in enumerate(plan.assets.original_rows):
        for char in row:
            for image in getattr(char, "_pdf2zh_inline_stencils", ()):
                if artwork.get(("stencil", image.number)) != i:
                    rejected.setdefault(i, "detached_artwork")
    if not rejected:
        return
    # A legacy join can have transferred a formula or text to another row.
    # Restore both sides of such a join so the same glyph is never painted twice.
    rows = plan.assets.original_rows
    original = {id(c): i for i, row in enumerate(rows) for c in row}
    links = set()
    for i, chars in enumerate(plan.source_chars):
        for c in chars:
            owner = original.get(id(c), i)
            if i != owner:
                links.add((i, owner))
    for token, index in active.items():
        owner = plan.formulas[token].owner
        if 0 <= owner < len(rows) and owner != index:
            links.add((index, owner))
    while True:
        before = len(rejected)
        for a, b in links:
            if a in rejected or b in rejected:
                rejected.setdefault(a, "linked_source")
                rejected.setdefault(b, "linked_source")
        if len(rejected) == before:
            break


def render_page(device, plan: RenderPlan, rejected: dict[int, str]) -> str:
    """Discard an unsafe placement before committing any source suppression."""
    fonts = TargetFonts(device)
    while True:
        device._check_cancelled()
        _preflight(plan, fonts, rejected)
        # Recompose only if a new row has switched to its original geometry.
        # Each retry strictly increases the set of protected rows.
        result = _compose_page(device, plan, fonts, rejected)
        if result is not None:
            return result


def _compose_page(device, plan, fonts, rejected):
    previous_count = len(rejected)
    space = PageSpace.from_plan(plan)
    ltpage = plan.page
    source_sstk, news, pstk = plan.sources, plan.targets, plan.paragraphs
    formulas, lstk = plan.formulas, list(plan.lines)
    assets = plan.assets
    toc_layout, toc_class_start = assets.toc, assets.toc_class_start
    side_captions, image_slots = assets.side_captions, assets.image_slots
    measurement_values = plan.values
    drawn_stencils = set()
    original_stencils = set()
    moved_fills = set()
    raw_string = fonts.encode
    text_font_and_advance = fonts.measure

    def formula_advance(marker: str) -> float:
        match = _FORMULA_MARKER_RE.search(marker)
        if match is None:
            raise ValueError("Invalid formula in line-break unit")
        return formulas[int("".join(match[1].split()))].advance

    def measure_line_break_unit(
        unit: LineBreakUnit,
        font_size: float,
        initial_italic: bool,
    ) -> float:
        cursor = 0.0
        visual_extent = 0.0
        measured_italic = initial_italic
        for atom in unit.atoms:
            if atom.kind == "style":
                style_match = ITALIC_TAG_RE.fullmatch(atom.text)
                if style_match is not None:
                    measured_italic = style_match.group(2) == "BEGIN"
                continue
            if atom.kind == "newline":
                break
            if atom.kind == "formula":
                cursor += formula_advance(atom.text)
                visual_extent = max(visual_extent, cursor)
                continue
            for character in atom.text:
                _, advance = text_font_and_advance(character, font_size)
                cursor += advance
                visual_extent = max(
                    visual_extent,
                    cursor + (ITALIC_SHEAR * font_size if measured_italic else 0.0),
                )
        return visual_extent

    # 根据目标语言获取默认行距
    LANG_LINEHEIGHT_MAP = {
        "zh-cn": 1.4,
        "zh-tw": 1.4,
        "zh-hans": 1.4,
        "zh-hant": 1.4,
        "zh": 1.4,
        "ja": 1.1,
        "ko": 1.2,
        "en": 1.2,
        "ar": 1.0,
        "ru": 0.8,
        "uk": 0.8,
        "ta": 0.8,
    }
    default_line_height = LANG_LINEHEIGHT_MAP.get(
        device.translator.lang_out.lower(), 1.1
    )  # 小语种默认1.1
    ops_list = []
    scan_background = getattr(device, "scan_backgrounds", {}).get(ltpage.pageid)
    scan_masks: list[str] = []

    table_limits = _table_label_right_limits(
        source_sstk, pstk, list(plan.values.values()), ltpage, plan.source_chars
    )
    for id, new in enumerate(news):
        device._check_cancelled()
        if id in rejected:
            chars = assets.original_rows[id]
            ops_list.extend(_original_text(device, chars))
            if pstk[id].region_kind == "toc_entry":
                entry = toc_layout.entries[pstk[id].layout_class - toc_class_start]
                ops_list.extend(_original_text(device, entry.leaders))
            original_stencils.update(
                st.number
                for c in chars
                for st in getattr(c, "_pdf2zh_inline_stencils", ())
            )
            # Filled rectangles are still present in the PDF graphics stream.
            # Extracted strokes (including one-pixel rules) need replay.
            for formula in plan.source_formulas:
                if formula.owner == id:
                    lstk.extend(
                        line
                        for line in formula.rules
                        if not hasattr(line, "_pdf2zh_fraction_marker")
                        and line not in lstk
                    )
            continue
        if id in side_captions:
            caption, original_marker = side_captions[id]
            rotated = _caption_text_op(caption, new, device.noto, device.noto_name)
            if rotated:
                ops_list.append(rotated)
                continue
            new = original_marker
        source_chars = plan.source_chars[id]
        scanned_paragraph = (
            scan_background is not None
            and bool(source_chars)
            and all(is_hidden_ocr(char) for char in source_chars)
        )
        if scanned_paragraph:
            if "".join(new.split()) == "".join(source_sstk[id].split()):
                # The scan already contains protected headers, page numbers,
                # and untranslated text. Its hidden OCR must stay hidden.
                continue
            scan_masks.append(scan_line_mask_ops(source_chars, scan_background))
        if (
            pstk[id].region_kind in {"plain text", "figure_caption", "table_caption"}
            and not scanned_paragraph
        ):
            new = _mark_raised_references(
                source_sstk[id], new, source_chars, pstk[id].size
            )
        new = add_cjk_latin_spacing(new)
        ink = {}
        x: float = pstk[id].x  # 段落初始横坐标
        y: float = pstk[id].y  # 段落初始纵坐标
        x0: float = pstk[id].x0  # 段落左边界
        x1: float = pstk[id].x1  # 段落右边界
        height: float = pstk[id].y1 - pstk[id].y0  # 段落高度
        size: float = pstk[id].size  # 段落字体大小
        if (
            pstk[id].region_kind == "table_cell"
            and source_sstk[id].strip() == "Ref."
            and new.strip() == "参考文献"
            and 0 < x1 - x0 < 3.5 * size
        ):
            new = "文献"
        brk: bool = pstk[id].brk  # 段落换行标记
        if (
            not brk
            and pstk[id].region_kind == "plain text"
            and not scanned_paragraph
            and source_sstk[id][:1].isspace()
            and not new[:1].isspace()
            and "{v" not in new
        ):
            x = space.label_origin(id, x, size)
        postal = getattr(pstk[id], "postal_row", False)
        centered_line = pstk[id].region_kind in {
            "publication_dates",
            "centered_affiliation",
        }
        comparison = (
            getattr(source_chars[0], "_pdf2zh_comparison_cell", None)
            if source_chars
            else None
        )
        if (
            comparison
            and pstk[id].region_kind == "table_cell"
            and re.search(r"[\u3400-\u9fff]", new)
            and all(
                getattr(c, "_pdf2zh_comparison_cell", None) == comparison
                for c in source_chars
            )
            and not any(t in new for t in ("{v", "[[PDF2ZH_", "\r", "\n"))
        ):
            left, right, baseline = comparison
            length = sum(text_font_and_advance(c, size)[1] for c in new)
            if length <= (right - left) * 1.08:
                x = x0 = left
                x1 = right
                y = baseline
                centered_line = True
        table_heading = (
            pstk[id].region_kind == "table_caption"
            and re.match(r"^TABLE\s+(?:[IVXL]+|S?\d+)\s+[A-Z]", source_sstk[id].strip())
            and source_sstk[id].isupper()
        )
        if (
            (
                table_heading
                or (
                    pstk[id].region_kind == "title"
                    and ltpage.pageid == 0
                    and y > 0.62 * ltpage.height
                )
            )
            and x - x0 > size
            and device.translator.lang_out.lower().startswith("zh")
            and not any(t in new for t in ("{v", "[[PDF2ZH_", "\r", "\n"))
            and _centered_paper_title(
                source_chars, size, float(ltpage.width), table=table_heading
            )
            and sum(text_font_and_advance(c, size)[1] for c in new) <= x1 - x0
        ):
            # A short first row is centered, not a paragraph indent.
            # A single translated line may occupy the full source span.
            x = x0
            centered_line = True
        if postal:
            # A centered two-line address can become a single line in
            # Chinese. Allow the width of the verified address block
            # before scaling an individual short row.
            peers = [p for p in pstk if getattr(p, "postal_row", False)]
            x0 = x = min(p.x0 for p in peers)
            x1 = max(p.x1 for p in peers)
            brk = height >= 1.8 * size
        elif centered_line:
            brk = False
        base_left = x0
        exclusion = (
            leading_exclusion(pstk[id], source_chars)
            if brk and not scanned_paragraph
            else None
        )
        if exclusion:
            inset_rows, obstacle = exclusion
            space.reserve(None, obstacle)
            x0 = x
        else:
            inset_rows = 1

        def next_left(row):
            return pstk[id].x if exclusion and row < inset_rows else base_left

        cstk: str = ""  # 当前文字栈
        fcur: str = None  # 当前字体 ID
        lidx = 0  # 记录换行次数
        tx = x
        fcur_ = fcur
        ptr = 0
        italic_active = False
        target_right = x0
        log.debug(f"< {y} {x} {x0} {x1} {size} {brk} > {source_sstk[id]} | {new}")

        if pstk[id].region_kind == "title" and device.translator.lang_out.lower() in {
            "zh",
            "zh-cn",
            "zh-tw",
            "zh-hans",
            "zh-hant",
        }:
            new = _rebalance_cjk_title_orphan(
                new,
                line_capacity=x1 - x0 + 0.1 * size,
                character_advance=lambda character: text_font_and_advance(
                    character,
                    size,
                )[1],
            )

        ops_vals: list[dict] = []
        units = iter_line_break_units(new)
        if any(c.isdigit() for c in new):
            units = keep_measurements_together(
                units,
                measurement_spans(
                    new,
                    measurement_values,
                    attached=_attached_script_spans(new, formulas, size),
                ),
            )
        line_break_units = {unit.start: unit for unit in units}
        if (
            brk
            and abs(x - x0) < 0.1
            and 1.6 * size <= height <= 4.8 * size
            and re.match(r"^\s*(?:\[S?\d+\]|\d+\.)\s+", new)
            and re.search(r"\b(?:19|20)\d{2}\b", new)
            and re.search(r"[\u3400-\u9fff]", new)
            and not any(
                atom.kind in {"style", "formula", "newline"}
                for unit in line_break_units.values()
                for atom in unit.atoms
            )
        ):
            size = _compact_reference_size(
                [
                    measure_line_break_unit(u, size, False)
                    for u in line_break_units.values()
                ],
                size=size,
                width=x1 - x0,
                height=height,
                default_line_height=default_line_height,
            )

        def flush_text():
            nonlocal cstk
            if not cstk:
                return
            ops_vals.append(
                {
                    "type": OpType.TEXT,
                    "font": fcur,
                    "size": size,
                    "x": tx,
                    "dy": 0,
                    "rtxt": raw_string(fcur, cstk),
                    "lidx": lidx,
                    "italic": italic_active,
                }
            )
            cstk = ""

        while ptr < len(new):
            break_unit = line_break_units.get(ptr)
            if (
                brk
                and break_unit is not None
                and not any(atom.kind == "newline" for atom in break_unit.atoms)
                and x > x0 + 0.01
            ):
                unit_extent = measure_line_break_unit(
                    break_unit,
                    size,
                    italic_active,
                )
                line_capacity = x1 - x0 + 0.1 * size
                if _should_pre_wrap_line_break_unit(
                    break_unit,
                    current_x=x,
                    unit_extent=unit_extent,
                    right_limit=x1 + 0.1 * size,
                    line_capacity=line_capacity,
                ):
                    flush_text()
                    lidx += 1
                    x = x0 = next_left(lidx)
                    fcur = None
            italic_tag = ITALIC_TAG_RE.match(new, ptr)
            if italic_tag is not None:
                flush_text()
                italic_active = italic_tag.group(2) == "BEGIN"
                ptr = italic_tag.end()
                fcur = None
                continue
            if new.startswith(ITALIC_TAG_PREFIX, ptr):
                # Internal markup must never leak into the rendered PDF.
                flush_text()
                marker_end = new.find("]]", ptr)
                ptr = len(new) if marker_end < 0 else marker_end + 2
                italic_active = False
                fcur = None
                continue
            if new[ptr] in "\r\n":
                flush_text()
                if new[ptr] == "\r" and ptr + 1 < len(new) and new[ptr + 1] == "\n":
                    ptr += 1
                ptr += 1
                lidx += 1
                x = x0 = next_left(lidx)
                fcur = None
                continue
            vy_regex = _FORMULA_MARKER_RE.match(new, ptr)
            mod = 0
            script = None
            if vy_regex:
                ptr = vy_regex.end()
                vid = int("".join(vy_regex[1].split()))
                formula = formulas[vid]
                if formula.hidden:
                    continue
                adv = formula.width
                mod = adv - formula.advance
            else:  # 加载文字
                ch = new[ptr]
                glyph = fonts.lookup(ch)
                script = glyph if glyph.rise else None
                fcur_, adv = text_font_and_advance(ch, size)
                ptr += 1
            visual_end = (
                x
                + adv
                + (ITALIC_SHEAR * size if italic_active and not vy_regex else 0.0)
            )
            right_limit = x1 + (
                size if not vy_regex and ch in CJK_PROHIBITED_LINE_START else 0.1 * size
            )
            if (  # 输出文字缓冲区
                fcur_ != fcur  # 1. 字体更新
                or script is not None
                or vy_regex  # 2. 插入公式
                or visual_end > right_limit  # 3. 到达右边界（含斜体右悬伸）
            ):
                flush_text()
            if brk and visual_end > right_limit and x > x0 + 0.01:
                lidx += 1
                x0 = next_left(lidx)
                visual_end += x0 - x
                x = x0
            target_right = max(target_right, visual_end)
            if not vy_regex and not ch.isspace():
                record_ink(ink, lidx, x, visual_end, size)
            if vy_regex:  # 插入公式
                # A wrapped inline formula may begin a new target line after
                # ``fcur`` has been reset.  Its source baseline correction is
                # still required; otherwise a subscript becomes a detached
                # baseline glyph merely because translation changed wrapping.
                fix = formula.offset
                if (
                    pstk[id].region_kind == "table_footnote"
                    and new.strip() == f"{{v{vid}}}"
                    and all(ch.get_text().isdigit() for ch in formula.glyphs)
                ):
                    # The label is a standalone paragraph with its own
                    # raised baseline. Do not apply the rise twice.
                    fix = 0
                record_ink(ink, lidx, x, visual_end, size, formula=formula, offset=fix)
                ops_vals.extend(
                    _formula_ops(
                        device,
                        formula,
                        x,
                        fix,
                        lidx,
                        scan_background if scanned_paragraph else None,
                        moved_fills,
                    )
                )
            elif script:
                # The model can emit a Unicode subscript in place of a
                # plain digit. Never encode a missing glyph as CID zero.
                ops_vals.append(
                    {
                        "type": OpType.TEXT,
                        "font": fcur_,
                        "size": size * script.scale,
                        "x": x,
                        "dy": size * script.rise,
                        "rtxt": script.code,
                        "lidx": lidx,
                        "italic": italic_active,
                    }
                )
            else:  # 插入文字缓冲区
                if not cstk:  # 单行开头
                    tx = x
                    if x == x0 and ch == " ":  # 消除段落换行空格
                        adv = 0
                    else:
                        cstk += ch
                else:
                    cstk += ch
            adv -= mod  # 文字修饰符
            fcur = fcur_
            x += adv
        # 处理结尾
        flush_text()
        x0 = base_left

        vertical_fit = _fit_target_vertical_layout(
            line_count=lidx + 1,
            font_size=size,
            available_height=height,
            default_line_height=default_line_height,
        )
        line_height = vertical_fit.line_height
        render_scale = vertical_fit.render_scale
        row_offsets = None
        if (
            brk
            and lidx
            and pstk[id].layout_class > 0
            and pstk[id].region_kind != "toc_entry"
        ):
            row_offsets, render_scale = _inline_script_offsets(
                ops_vals,
                count=lidx + 1,
                size=size,
                leading=line_height,
                height=height,
                scale=render_scale,
            )
            row_offsets, render_scale = fit_row_clearance(
                ink, lidx + 1, size * line_height, row_offsets, render_scale, height
            )
        if (
            not lidx
            and pstk[id].region_kind == "table_cell"
            and re.search(r"[\u3400-\u9fff]", new)
            and height <= 1.45 * size
        ):
            # Even a one-line label can cross a vertical rule and touch
            # a preserved formula. Scale every operator in the cell,
            # including its embedded symbols, around the same origin.
            render_scale = min(
                render_scale,
                horizontal_fit_scale(
                    source_left=x0,
                    source_right=table_limits.get(id, x1),
                    target_right=target_right,
                ),
            )
        if not brk and (
            scanned_paragraph
            or postal
            or centered_line
            or pstk[id].inline_addresses
            or pstk[id].region_kind
            in {"formula_annotation", "formula_prose", "formula_definition"}
        ):
            render_scale = min(
                render_scale,
                horizontal_fit_scale(
                    source_left=x0,
                    source_right=x1,
                    target_right=target_right,
                ),
            )
        toc_entry = None
        if pstk[id].region_kind == "toc_entry":
            toc_entry = toc_layout.entries[pstk[id].layout_class - toc_class_start]
            # Align the final translated line with the preserved destination
            # page, including entries whose source title spans several lines.
            y = (
                sum(char.y0 for char in toc_entry.page_number)
                / len(toc_entry.page_number)
                + lidx * size * render_scale * line_height
            )
        if not vertical_fit.contained:
            log.warning(
                "Unable to fit target paragraph %s: invalid geometry "
                "(lines=%s, size=%s, height=%s)",
                id,
                lidx + 1,
                size,
                height,
            )
        elif render_scale < 0.65:
            log.warning(
                "Target paragraph %s required strong uniform scaling: %.3f",
                id,
                render_scale,
            )

        first_line_origin = (
            pstk[id].x
            if exclusion
            else _paragraph_first_line_origin(id, source_sstk, pstk)
        )
        # Existing specialized layouts supply an initial scale. Check the
        # resulting physical rows against the same page reservations.
        if ink and pstk[id].layout_class > 0 and new.strip() != source_sstk[id].strip():
            if not scanned_paragraph and render_scale < MIN_REFLOW_SCALE:
                rejected[id] = "excessive_shrink"
                continue
            center = None
            if (postal or centered_line) and lidx == 0:
                center = ((x0 + x1) / 2, (target_right + x0) / 2)
            row_y = y
            offsets = row_offsets
            if toc_entry is not None:
                # The last line, not the first one, has a fixed baseline.
                row_y -= lidx * size * render_scale * line_height
                offsets = [(i - lidx) * size * line_height for i in range(lidx + 1)]
            rows = tuple(
                projected_rows(
                    ink,
                    first_line_origin,
                    x0,
                    row_y,
                    size * line_height,
                    offsets,
                    center,
                    inset_rows=inset_rows,
                )
            )
            fitted = None
            if (
                vertical_fit.contained
                and brk
                and pstk[id].region_kind == "plain text"
                and not scanned_paragraph
                and not centered_line
                and not postal
                and not exclusion
                and height >= 2 * size
                and _FORMULA_MARKER_RE.search(new)
            ):
                alternative = space.place_within(
                    id, rows, render_scale, size, pstk[id].y0 - 0.18 * size
                )
                if alternative:
                    fitted, shift = alternative
                    y -= shift
            elif vertical_fit.contained:
                fitted = space.place(id, rows, render_scale)
            if fitted is None:
                rejected[id] = (
                    "layout_collision" if vertical_fit.contained else "invalid_geometry"
                )
                continue
            render_scale = fitted
            if toc_entry is not None:
                y = row_y + lidx * size * render_scale * line_height

        def render_y(vals):
            i = vals["lidx"]
            offset = (
                row_offsets[i] * render_scale
                if row_offsets is not None
                else i * size * render_scale * line_height
            )
            return vals["dy"] * render_scale + y - offset

        def render_x(vals):
            if (postal or centered_line) and lidx == 0:
                margin = max(0, x1 - x0 - (target_right - x0) * render_scale) / 2
                return x0 + margin + (vals["x"] - x0) * render_scale
            origin = first_line_origin if vals["lidx"] < inset_rows else x0
            return origin + (vals["x"] - origin) * render_scale

        ops_list.extend(
            _paint(
                ops_vals,
                render_x,
                render_y,
                render_scale,
                drawn_stencils,
                scan_background,
            )
        )

        if toc_entry is not None:
            ops_list.append(
                toc_leader_op(
                    toc_entry,
                    x0 + (x - x0) * render_scale,
                    y - lidx * size * render_scale * line_height,
                    size * render_scale,
                )
            )

    if len(rejected) != previous_count:
        return None
    for l in lstk:  # 排版全局线条
        if l.linewidth < 5:  # hack 有的文档会用粗线条当图片背景
            ops_list.append(
                gen_op_line(
                    l.pts[0][0],
                    l.pts[0][1],
                    l.pts[1][0] - l.pts[0][0],
                    l.pts[1][1] - l.pts[0][1],
                    l.linewidth,
                )
            )

    if image_slots:
        expected = {
            st.number for c in image_slots.values() for st in c._pdf2zh_inline_stencils
        }
        if (
            expected != drawn_stencils | original_stencils
            or drawn_stencils & original_stencils
        ):
            raise ValueError("inline formula image missing after reflow")
        if not hasattr(device, "_relocated_stencils"):
            device._relocated_stencils = set()
        device._relocated_stencils.update(drawn_stencils)
    if moved_fills:
        if not hasattr(device, "_relocated_fraction_fills"):
            device._relocated_fraction_fills = set()
        device._relocated_fraction_fills.update(moved_fills)
    ops = f"{''.join(scan_masks)}BT {''.join(ops_list)}ET "
    return ops
