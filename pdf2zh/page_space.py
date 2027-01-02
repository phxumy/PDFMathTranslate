"""Page-space constraints for native PDF reflow (points, lower-left origin).

Reserve physical source rows, not entire detector rectangles. A later row may
always need its original ink back. Committed target rows also occupy space, so
two paragraphs cannot both claim the same area of whitespace.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import floor, isfinite

from pdfminer.layout import LTFigure, LTImage

from pdf2zh.page_plan import _char_baseline

MIN_REFLOW_SCALE = 0.55


@dataclass(frozen=True, slots=True)
class Box:
    left: float
    bottom: float
    right: float
    top: float

    @property
    def valid(self):
        return (
            self.left < self.right
            and self.bottom < self.top
            and all(isfinite(v) for v in (self.left, self.bottom, self.right, self.top))
        )

    def overlaps(self, other, tolerance=0.0):
        return (
            min(self.right, other.right) - max(self.left, other.left) > tolerance
            and min(self.top, other.top) - max(self.bottom, other.bottom) > tolerance
        )

    def intersection_area(self, other):
        return max(
            0.0, min(self.right, other.right) - max(self.left, other.left)
        ) * max(0.0, min(self.top, other.top) - max(self.bottom, other.bottom))

    def union(self, other):
        return Box(
            min(self.left, other.left),
            min(self.bottom, other.bottom),
            max(self.right, other.right),
            max(self.top, other.top),
        )

    def transform(self, x, y, scale):
        return Box(
            x + self.left * scale,
            y + self.bottom * scale,
            x + self.right * scale,
            y + self.top * scale,
        )


def _source_boxes(chars):
    """Coalesce adjacent ink while keeping holes between columns and figures."""
    current = None
    for ch in chars:
        if not ch.get_text().strip():
            continue
        # Compare like with like. LTChar.y0 is a font-dependent descent,
        # whereas translated rows use a baseline and an estimated ink band.
        if abs(ch.matrix[1]) > 0.01 or abs(ch.matrix[2]) > 0.01:
            box = Box(ch.x0, ch.y0, ch.x1, ch.y1)
        else:
            baseline = _char_baseline(ch)
            box = Box(
                ch.x0, baseline - 0.18 * ch.size, ch.x1, baseline + 0.82 * ch.size
            )
        if not box.valid:
            continue
        if (
            current
            and abs(current.bottom - box.bottom) < 0.12 * ch.size
            and abs(current.top - box.top) < 0.12 * ch.size
            and -0.4 * ch.size <= box.left - current.right < 0.5 * ch.size
        ):
            current = current.union(box)
        else:
            if current:
                yield current
            current = box
    if current:
        yield current


def leading_exclusion(paragraph, chars):
    """Find a multi-line cutout at the start of a block of justified prose.

    Some artwork is a set of painted paths, with no image or text object
    to reserve. Its shape is still evident from two aligned inset rows
    followed by a return to the left margin. A first-line indent, caption
    or centered title is insufficient evidence.
    """
    p = paragraph
    em = p.size
    if (
        p.region_kind != "plain text"
        or em <= 0
        or not p.brk
        or p.x - p.x0 < 2 * em
        or p.x1 - p.x < 8 * em
        or p.y1 - p.y0 < 3 * em
    ):
        return None
    rows = []
    for c in sorted(chars, key=_char_baseline, reverse=True):
        if not c.get_text().strip() or c.size < 0.8 * em:
            continue
        if abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01:
            return None
        y = _char_baseline(c)
        if not rows or rows[-1][0] - y > 0.25 * em:
            rows.append([y, c.x0, c.x1])
        else:
            rows[-1][1] = min(rows[-1][1], c.x0)
            rows[-1][2] = max(rows[-1][2], c.x1)
    for index, (baseline, left, right) in enumerate(rows):
        if index and not 0.85 * em <= rows[index - 1][0] - baseline <= 2 * em:
            return None
        if abs(left - p.x0) < 0.25 * em:
            if (
                index < 2
                or index + 1 >= len(rows)
                or abs(rows[index + 1][1] - p.x0) > 0.25 * em
            ):
                return None
            return index, Box(
                p.x0, rows[index - 1][0] - 0.18 * em, p.x - 0.25 * em, p.y1
            )
        if abs(left - p.x) > 0.25 * em or p.x1 - right > 2.5 * em:
            return None
    return None


class PageSpace:
    """A small interval index with fixed source reservations and target ink."""

    BAND = 24

    def __init__(self, bounds: Box):
        self.bounds = bounds
        self.bands = defaultdict(list)
        self.source = defaultdict(list)

    @classmethod
    def from_plan(cls, plan):
        page = plan.page
        space = cls(Box(*page.bbox))
        for index, chars in enumerate(plan.source_chars):
            if not plan.sources[index].strip():
                continue
            for box in _source_boxes(chars):
                space.reserve(index, box)
        # Leave embedded images and stationery in place. A relocated stencil
        # already belongs to a formula and no longer occupies its former slot.
        moving = {
            item.number
            for carrier in plan.assets.image_slots.values()
            for item in carrier._pdf2zh_inline_stencils
        }
        for obj in page:
            if not isinstance(obj, LTFigure) or not any(
                isinstance(child, LTImage) for child in obj
            ):
                continue
            if getattr(getattr(obj, "_pdf2zh_stencil", None), "number", None) in moving:
                continue
            space.reserve(None, Box(*obj.bbox))
        for line in plan.lines:
            # Hairlines have zero area in LTLine but visible width in the PDF.
            half = max(0.12, line.linewidth / 2)
            space.reserve(
                None,
                Box(line.x0 - half, line.y0 - half, line.x1 + half, line.y1 + half),
            )
        return space

    def _bands(self, box):
        lo = floor(max(box.bottom, self.bounds.bottom) / self.BAND)
        hi = floor(min(box.top, self.bounds.top) / self.BAND)
        return range(lo, hi + 1)

    def reserve(self, owner, box, *, original=True):
        if not box.valid:
            return
        if original and owner is not None:
            self.source[owner].append(box)
        for band in self._bands(box):
            self.bands[band].append((owner, box, original))

    def label_origin(self, owner, origin, size):
        """Restore an omitted leading space when an icon occupies its edge."""
        source = self.source.get(owner, ())
        if len(source) != 1 or size <= 0:
            return origin
        ink = source[0]
        if not 0 < ink.left - origin < size:
            return origin
        for band in self._bands(ink):
            for other, obstacle, original in self.bands.get(band, ()):
                if (
                    other is None
                    and original
                    and 0.5 * size < obstacle.top - obstacle.bottom < 2.5 * size
                    and 0.5 * size < obstacle.right - obstacle.left < 2.5 * size
                    and min(ink.top, obstacle.top) - max(ink.bottom, obstacle.bottom)
                    > 0.5 * size
                    and obstacle.left < origin <= obstacle.right <= ink.left
                ):
                    return ink.left
        return origin

    def clear(self, owner, box):
        if not box.valid:
            return False
        page = self.bounds
        # Allow sub-pixel rounding at the CropBox.
        if (
            box.left < page.left - 0.1
            or box.right > page.right + 0.1
            or box.bottom < page.bottom - 0.1
            or box.top > page.top + 0.1
        ):
            return False
        for band in self._bands(box):
            for other, obstacle, original in self.bands.get(band, ()):
                if other == owner:
                    continue
                if not box.overlaps(obstacle, 0.10):
                    # Avoid fusing a lengthened label with the value in the
                    # next column. A deliberate tight source gap stays valid.
                    gap = obstacle.left - box.right
                    em = min(box.top - box.bottom, obstacle.top - obstacle.bottom)
                    if (
                        other is not None
                        and 0 <= gap < 0.45 * em
                        and min(box.top, obstacle.top)
                        - max(box.bottom, obstacle.bottom)
                        > 0.5 * em
                        and not any(
                            old.right >= box.right - 0.1
                            and old.left < obstacle.left
                            and old.bottom < obstacle.top
                            and old.top > obstacle.bottom
                            for old in self.source[owner]
                        )
                    ):
                        return False
                    continue
                if original and any(
                    old.overlaps(obstacle, 0.10)
                    and (
                        other is None
                        or old.intersection_area(obstacle)
                        >= box.intersection_area(obstacle)
                    )
                    for old in self.source[owner]
                ):
                    # Allow an original backdrop or intentional overlap.
                    # A small overhang must not open the neighboring column.
                    continue
                return False
        return True

    def place(self, owner, rows, scale, *, minimum=MIN_REFLOW_SCALE):
        """Try one uniform transform for all rows, including math and images.

        Each row is an (origin_x, origin_y, relative ink box) triple. Shrinking
        can move a line *into* another obstacle. Verify every actual candidate
        rather than assuming a monotone fit. Failed attempts reserve nothing.
        """
        if not rows or not (0 < scale <= 1.0):
            return None
        candidate = scale
        while True:
            placed = [box.transform(x, y, candidate) for x, y, box in rows]
            if all(self.clear(owner, ink) for ink in placed):
                for ink in placed:
                    self.reserve(owner, ink, original=False)
                return candidate
            if candidate <= minimum:
                return None
            candidate = max(minimum, candidate * 0.975)

    def place_within(self, owner, rows, scale, size, bottom):
        """Prefer readable type when the paragraph has spare vertical room."""
        # First keep the baseline. Before making the paragraph markedly
        # smaller, compare offsets inside the source slot at readable sizes.
        threshold = min(scale, max(MIN_REFLOW_SCALE, 0.88))
        anchored = self.place(owner, rows, scale, minimum=threshold)
        if anchored is not None:
            return anchored, 0.0
        for minimum in (threshold, MIN_REFLOW_SCALE):
            if minimum < threshold:
                anchored = self.place(owner, rows, threshold)
                if anchored is not None:
                    return anchored, 0.0
            shifted = self.place_lower(
                owner, rows, scale, size, bottom, minimum=minimum
            )
            if shifted is not None:
                return shifted
            if threshold <= MIN_REFLOW_SCALE:
                break
        return None

    def place_lower(
        self, owner, rows, scale, size, bottom, *, minimum=MIN_REFLOW_SCALE
    ):
        """Try spare space inside the same paragraph below its first baseline.

        An unusually tall initial symbol can touch the preceding row even
        after shrinking about a fixed origin. Try a lower baseline only
        when all ink fits above the source paragraph's lower margin.
        Preserve the same transform for every glyph and graphic.
        """
        if not rows or size <= 0 or not MIN_REFLOW_SCALE <= scale <= 1:
            return None
        candidate = scale
        while True:
            available = min(y + box.bottom * candidate for _, y, box in rows) - bottom
            limits = min(int(available * 10 / size), 12)
            for step in range(1, limits + 1):
                shift = size * step / 10
                shifted = [(x, y - shift, box) for x, y, box in rows]
                if self.place(owner, shifted, candidate, minimum=candidate) is not None:
                    return candidate, shift
            if candidate <= minimum:
                return None
            candidate = max(minimum, candidate * 0.95)


def record_ink(ink, row, x, right, size, *, formula=None, offset=0):
    """Accumulate actual post-wrap advances and vertical overhangs in row space."""
    if formula is None:
        box = Box(x, -0.18 * size, right, 0.82 * size)
    else:
        origin = formula.glyphs[0].y0
        below = min(c.y0 - origin - 0.18 * c.size for c in formula.glyphs)
        above = max(c.y0 - origin + 0.82 * c.size for c in formula.glyphs)
        box = Box(x, below + offset, right, above + offset)
        for rule in formula.rules:
            half = max(0.1, rule.linewidth / 2)
            box = box.union(
                Box(
                    x + rule.x0 - formula.anchor,
                    offset + rule.y0 - origin - half,
                    x + rule.x1 - formula.anchor,
                    offset + rule.y1 - origin + half,
                )
            )
        for c in formula.glyphs:
            for image in getattr(c, "_pdf2zh_inline_stencils", ()):
                a = x + image.x - formula.anchor
                b = offset + image.y - origin
                box = box.union(Box(a, b, a + image.width, b + image.height))
    if box.valid:
        ink[row] = ink[row].union(box) if row in ink else box


def projected_rows(
    ink, first_origin, x0, y, line_step, offsets, center=None, *, inset_rows=1
):
    """Use the same anchors and leading as the final text / rule matrices."""
    for i, bounds in ink.items():
        origin = first_origin if i < inset_rows else x0
        if center is not None:
            origin, anchor = center
        else:
            anchor = origin
        dy = offsets[i] if offsets is not None else i * line_step
        yield (
            origin,
            y,
            Box(
                bounds.left - anchor,
                bounds.bottom - dy,
                bounds.right - anchor,
                bounds.top - dy,
            ),
        )


def fit_row_clearance(ink, count, step, offsets, scale, height):
    """Keep neighboring rows apart using their actual formula / image extents.

    Increasing an individual gap needs a matching height adjustment. Uniform
    scaling alone cannot separate objects that already overlap in local space.
    """
    if count < 2 or step <= 0 or height <= 0:
        return offsets, scale
    previous = offsets if offsets is not None else [i * step for i in range(count)]
    result = [0.0]
    for i in range(1, count):
        gap = previous[i] - previous[i - 1]
        a, b = ink.get(i - 1), ink.get(i)
        if a and b and min(a.right, b.right) > max(a.left, b.left):
            gap = max(gap, b.top - a.bottom + 0.03 * step)
        result.append(result[-1] + gap)
    if result[-1] <= previous[-1] + 0.001:
        return offsets, scale
    top = max((b.top - result[i] for i, b in ink.items()), default=0)
    bottom = min((b.bottom - result[i] for i, b in ink.items()), default=0)
    return result, min(scale, height / max(top - bottom, result[-1] + step))
