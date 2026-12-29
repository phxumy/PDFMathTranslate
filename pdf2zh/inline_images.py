"""Keep small, separately painted bitmap operators with their owning formula.

Some older journal PDFs put each mathematical sign in an individual image
XObject between two runs of text. Only monochrome, horizontal, in-line
stencils with a demonstrated gap in the same paragraph are eligible.
All other images retain the source graphics path.
"""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass
import math
import re

from pdfminer.layout import LTChar, LTFigure, LTPage


@dataclass(frozen=True)
class Stencil:
    number: int
    name: str
    x: float
    y: float
    width: float
    height: float


def register_stencil(device, page, name, image, ctm, color):
    if (
        not isinstance(page, LTPage)
        or not len(page)
        or not isinstance(page._objs[-1], LTFigure)
        or not isinstance(name, str)
        or not re.fullmatch(r"Im(?:age)?\d{1,8}", name)
        or not image.get("ImageMask")
        or image.get("BitsPerComponent", 1) != 1
        or not all(isinstance(image.get(k), int) for k in ("Width", "Height"))
        or any(image.get(key) is not None for key in ("SMask", "Mask", "OC"))
        or not (
            color in (None, 0)
            or isinstance(color, (list, tuple))
            and tuple(color) in ((0,), (0, 0, 0), (0, 0, 0, 1))
        )
    ):
        return None
    a, b, c, d, x, y = ctm
    if not (
        all(math.isfinite(q) for q in ctm)
        and b == c == 0
        and 0.25 <= a <= 30
        and 0.25 <= d <= 22
        and 0 <= x < x + a <= page.width
        and 0 <= y < y + d <= page.height
        and image.get("Width", 0) >= 2
        and image.get("Height", 0) >= 2
    ):
        return None
    fig = page._objs[-1]
    if fig.name != name or tuple(fig.matrix) != tuple(ctm):
        return None
    number = getattr(device, "_stencil_count", 0)
    device._stencil_count = number + 1
    fig._pdf2zh_stencil = Stencil(number, name, x, y, a, d)
    return f"%PDF2ZH_STENCIL_{number}%"


def _row_for_group(left, right, group):
    """Find the text baseline on either side, including one line-wrap."""
    em = left.size
    if (
        em < 6
        or abs(right.size - em) > 0.15 * em
        or any(
            abs(c.matrix[1]) > 0.01 or abs(c.matrix[2]) > 0.01 for c in (left, right)
        )
        or not 1 <= len(group) <= 70
        or any(c.get_text().isspace() for c in (left, right))
    ):
        return None
    x0 = min(i.x for i in group)
    x1 = max(i.x + i.width for i in group)
    bottom = min(i.y for i in group)
    top = max(i.y + i.height for i in group)
    if not (
        0.1 * em < x1 - x0 < 16 * em
        and 0.16 * em < top - bottom < 1.8 * em
        and all(
            -0.6 * em < b.x - a.x - a.width < 1.05 * em
            for a, b in zip(group, group[1:])
        )
    ):
        return None
    beside_left = -0.09 * em <= x0 - left.x1 < 1.2 * em
    beside_right = -0.09 * em <= right.x0 - x1 < 1.2 * em
    wrapped = 0.8 * em < left.y0 - right.y0 < 1.8 * em and left.x0 - right.x0 > 4 * em
    if abs(left.y0 - right.y0) < 0.12 * em and beside_left and beside_right:
        anchor = left
    elif wrapped and beside_left != beside_right:
        anchor = left if beside_left else right
    else:
        return None
    if not (anchor.y0 - 0.55 * em < bottom and top < anchor.y0 + 1.56 * em):
        return None
    return anchor, x0, x1


def inline_stencil_slots(page, text_groups):
    """Return formula carriers only for images surrounded by source prose."""
    if not isinstance(page, LTPage):
        return {}, set(), {}
    items = list(page)
    if sum(hasattr(q, "_pdf2zh_stencil") for q in items) < 3:
        return {}, set(), {}
    owners = {}
    for kind, letters in text_groups.items():
        if len(letters) < 16:
            continue
        words = "".join(c.get_text() for c in letters)
        if (
            len(re.findall(r"[a-z]{3,}", words)) < 2
            and len(re.findall("[a-z]", words)) < 16
        ):
            continue
        owners.update((id(c), kind) for c in letters)
    slots, moved, classes = {}, set(), {}
    index = 1
    while index < len(items) - 1:
        start = index
        if not hasattr(items[start], "_pdf2zh_stencil"):
            index += 1
            continue
        while index < len(items) and hasattr(items[index], "_pdf2zh_stencil"):
            index += 1
        if index == len(items):
            break
        left, right = items[start - 1], items[index]
        owner = owners.get(id(left))
        if (
            not isinstance(left, LTChar)
            or not isinstance(right, LTChar)
            or owner is None
            or owners.get(id(right)) != owner
        ):
            continue
        group = [item._pdf2zh_stencil for item in items[start:index]]
        row = _row_for_group(left, right, group)
        if row is None:
            continue
        anchor, x0, x1 = row
        if any(
            c is not left
            and c is not right
            and abs(c.y0 - anchor.y0) < 0.18 * anchor.size
            and x0 < (c.x0 + c.x1) / 2 < x1
            and c.get_text().strip()
            for c in text_groups[owner]
        ):
            continue
        # The carrier contributes geometry and a protected formula token.
        # Its copied font is never emitted. Draw the original images instead.
        carrier = copy(anchor)
        carrier._text = "\ufffc"
        carrier._pdf2zh_inline_stencils = tuple(group)
        carrier.set_bbox((x0, anchor.y0, x1, anchor.y1))
        carrier.adv = x1 - x0
        slots[id(items[start])] = carrier
        classes[id(carrier)] = owner
        moved.update(id(item) for item in items[start:index])
    if len(slots) < 2:
        return {}, set(), {}
    return slots, moved, classes


def stencil_ops(stencils, x, y, origin_x, origin_y, scale, used):
    out = ["ET "]
    for item in stencils:
        if item.number in used:
            raise ValueError("inline formula image emitted more than once")
        used.add(item.number)
        px = x + (item.x - origin_x) * scale
        py = y + (item.y - origin_y) * scale
        out.append(
            f"q 0 g {item.width*scale:.6f} 0 0 {item.height*scale:.6f} "
            f"{px:.6f} {py:.6f} cm /{item.name} Do Q "
        )
    out.append("BT ")
    return "".join(out)


def resolve_stencils(operations, used):
    if "%PDF2ZH_STENCIL_" not in operations:
        return operations
    return re.sub(
        r"%PDF2ZH_STENCIL_(\d+)%\s*(/Im(?:age)?\d{1,8}\s+Do)(?=\s|$)",
        lambda m: "n" if int(m[1]) in used else m[2],
        operations,
    )
