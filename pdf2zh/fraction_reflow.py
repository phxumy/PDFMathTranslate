"""Reunite preserved glyphs with separately painted, stationary fraction artwork.

Source and reflowed pages must be paired. The drawing is eligible only when
the entire set of glyphs above and below it was translated rigidly to one
unambiguous new position. No text, annotation or source stream is rewritten.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

_NUMBER = rb"-?(?:\d{1,6}(?:\.\d{1,9})?|\.\d{1,9})"
_FILL = re.compile(
    rb"(?<!\S)" + (rb"(" + _NUMBER + rb")\s+") * 4 + rb"re\s+f\*?(?=\s|$)"
)
_ROOT_STROKE = (
    rb"q\s+1\s+0\s+0\s+1\s+"
    + (_NUMBER + rb"\s+") * 2
    + rb"cm\s+0\s+0\s+m\s+"
    + ((_NUMBER + rb"\s+") * 2 + rb"l\s+") * 3
    + rb"h\s+f\s+Q\s+"
)
_ROOT = re.compile(rb"(?<!\S)" + _ROOT_STROKE * 3 + rb"\Z")


@dataclass(frozen=True)
class _Glyph:
    key: tuple
    x: float
    y: float
    left: float
    right: float
    size: float


@dataclass(frozen=True)
class RuleShift:
    """Page coordinates are points measured from the upper left."""

    box: tuple[float, float, float, float]
    dx: float
    dy: float
    glyphs: int
    radical: bool


def _glyphs(page):
    for span in page.get_texttrace():
        if (
            span.get("dir") != (1, 0)
            or span["type"] != 0
            or not 2 <= span["size"] <= 24
        ):
            continue
        for value, glyph_id, (x, y), (l, _, r, _) in span["chars"]:
            if glyph_id <= 0 or value < 32 or not chr(value).strip() or not r > l:
                continue
            yield _Glyph((span["font"], value, glyph_id), x, y, l, r, span["size"])


def _group(source, box, radical):
    x, y, r, b = box
    center = (y + b) * 0.5
    near = [
        ch
        for ch in source
        if x <= (ch.left + ch.right) * 0.5 <= r
        and -0.7 * ch.size < ch.y - center < 1.52 * ch.size
    ]
    # The next full-sized line can sit below a small denominator. Keep
    # its subscripts, but do not include a new, distant prose baseline.
    first_below = min(
        (ch.y for ch in near if ch.y > center + 0.3 * ch.size), default=None
    )
    if first_below is not None:
        near = [ch for ch in near if ch.y - first_below <= 0.68 * ch.size]
    if not 2 <= len(near) <= 26:
        return []
    em = max(ch.size for ch in near)
    if not 0.38 * em <= r - x <= 5.5 * em or b - y > 0.11 * em:
        return []
    upper = [ch for ch in near if ch.y < center - 0.06 * em]
    lower = [ch for ch in near if ch.y > center + 0.3 * em]
    if not upper or not lower or len(upper) + len(lower) != len(near):
        return []
    if not any(chr(ch.key[1]).isdigit() for ch in near):
        return []
    if (
        not 0.81 * em
        <= max(ch.y for ch in lower) - min(ch.y for ch in upper)
        <= 1.86 * em
    ):
        return []
    widths = []
    for row in [upper, lower]:
        if max(c.y for c in row) - min(c.y for c in row) > 0.43 * em:
            return []
        l = min(c.left for c in row)
        h = max(c.right for c in row)
        if l < x - 0.12 * em or h > r + 0.12 * em:
            return []
        if row is lower and radical:
            if (
                not all(chr(c.key[1]).isdigit() for c in row)
                or l < (x + r) * 0.5 - 0.1 * em
            ):
                return []
        elif abs(h + l - x - r) > 0.29 * em:
            return []
        widths.append(h - l)
    if not radical and max(widths) < 0.70 * (r - x):
        return []
    return near


def _offset(group, index):
    anchor = min(group, key=lambda g: len(index[g.key]))
    matches = []
    for start in index[anchor.key]:
        dx, dy = start.x - anchor.x, start.y - anchor.y
        if all(
            any(
                abs(d.size - g.size) < 0.025
                and abs(d.x - g.x - dx) < 0.045
                and abs(d.y - g.y - dy) < 0.045
                for d in index[g.key]
            )
            for g in group
        ):
            matches.append((dx, dy))
    if len(matches) != 1:
        return None
    dx, dy = matches[0]
    return (dx, dy) if max(abs(dx), abs(dy)) > 0.5 else None


def _same(a, b):
    return all(abs(x - y) < 0.018 for x, y in zip(a, b))


def _boxes(page):
    boxes = []
    for drawing in page.get_drawings():
        box = drawing["rect"]
        fill = drawing.get("fill")
        if (
            drawing["type"] == "f"
            and len(drawing["items"]) == 1
            and drawing["items"][0][0] == "re"
            and drawing.get("fill_opacity") == 1
            and fill
            and max(fill) <= 0.20
            and max(fill) - min(fill) <= 0.04
            and 4 <= box.width <= 65
            and 0.05 <= box.height <= 1.2
        ):
            boxes.append(tuple(box))
    return boxes


def _scope(stream, matches, i, boxes, source_boxes, height):
    """Include a three-stroke vector radical only with its matching roof."""
    start, end, box = matches[i]
    if i:
        prev, stop, roof = matches[i - 1]
        x, y, r, b = box
        w = r - x
        if (
            0 < roof[1] - y < 0.42 * w
            and x < roof[0] < roof[2] <= r
            and not stream[stop:start].strip()
        ):
            if not (
                0.3 * w <= roof[0] - x < 0.6 * w
                and roof[2] - roof[0] > 0.33 * w
                and abs(roof[3] - roof[1] - b + y) < 0.03
                and any(_same(roof, q) for q in boxes)
                and any(_same(roof, q) for q in source_boxes)
            ):
                return None
            base = max(0, prev - 640)
            root = _ROOT.search(stream[base:prev])
            if not root:
                return None
            paths = re.findall(
                rb"q\s+1\s+0\s+0\s+1\s+(" + _NUMBER + rb")\s+(" + _NUMBER + rb")\s+cm",
                root[0],
            )
            if len(paths) != 3 or not all(
                x < float(a) < roof[0] and roof[1] < height - float(g) < y + w
                for a, g in paths
            ):
                return None
            return base + root.start(), end, True
    return start, end, False


def relocate_fraction_artwork(source, page):
    """Shift only the original fill operators, once, in a generated page stream."""
    if (
        source.rotation
        or page.rotation
        or page.rect != source.rect
        or tuple(page.transformation_matrix) != (1, 0, 0, -1, 0, page.rect.height)
        or len(page.get_contents()) != 1
    ):
        return []
    stream = page.read_contents()
    if b" re " not in stream or b"%PDF2ZH_MOVED_RULE" in stream:
        return []
    height = page.rect.height
    matches = []
    for m in _FILL.finditer(stream):
        x, y, w, h = map(float, m.groups())
        if 4 <= w <= 65 and 0.05 <= h <= 1.2:
            matches.append((m.start(), m.end(), (x, height - y - h, x + w, height - y)))
    if not matches or len(matches) > 400:
        return []
    boxes = _boxes(page)
    if not boxes:
        return []
    source_boxes = _boxes(source)
    shared = [
        i
        for i, (_, _, box) in enumerate(matches)
        if sum(_same(box, z) for z in boxes) == 1
        and sum(_same(box, z) for z in source_boxes) == 1
    ]
    if not shared:
        return []
    glyphs = list(_glyphs(source))
    index = defaultdict(list)
    for glyph in _glyphs(page):
        index[glyph.key].append(glyph)
    patches = []
    for i in shared:
        scope = _scope(stream, matches, i, boxes, source_boxes, height)
        if not scope:
            continue
        start, end, root = scope
        box = matches[i][2]
        group = _group(glyphs, box, root)
        offset = group and _offset(group, index)
        if not offset:
            continue
        dx, dy = offset
        if (
            box[0] + dx < 0
            or box[1] + dy < 0
            or box[2] + dx > page.rect.width
            or box[3] + dy > height
            or any(a < end and start < b for a, b, _ in patches)
        ):
            continue
        patches.append((start, end, RuleShift(box, dx, dy, len(group), root)))
    if not patches:
        return []
    for start, end, shift in reversed(patches):
        op = f"q 1 0 0 1 {shift.dx:.6f} {-shift.dy:.6f} cm ".encode("ascii")
        stream = stream[:start] + op + stream[start:end] + b" Q " + stream[end:]
    page.parent.update_stream(page.get_contents()[0], b"%PDF2ZH_MOVED_RULE\n" + stream)
    return [shift for _, _, shift in patches]
