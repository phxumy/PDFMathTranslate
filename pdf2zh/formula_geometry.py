"""Assemble two-dimensional inline math before the prose stream is segmented.

All input coordinates are pdfminer page points. A stroke, a one-pixel stencil
stroke and a marked rectangle provide exactly the same geometric evidence.
The source objects stay intact until an unambiguous owner has been selected.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from copy import copy
from dataclasses import dataclass
from itertools import groupby, pairwise
from statistics import median

from pdfminer.layout import LTChar, LTLine

from pdf2zh.glyphs import math_text
from pdf2zh.page_plan import _char_baseline


@dataclass(frozen=True, slots=True)
class Stack:
    region: int
    glyphs: tuple[LTChar, ...]
    rule: LTLine

    @property
    def rules(self):
        return (self.rule,)

    @property
    def members(self):
        return frozenset(map(id, self.glyphs))


def _rules(lines, fills):
    for line in lines:
        if len(line.pts) != 2 or abs(line.pts[1][1] - line.pts[0][1]) > 0.02:
            continue
        yield line
    for marker, (left, bottom, right, top) in fills:
        y = (bottom + top) / 2
        rule = LTLine(top - bottom, (left, y), (right, y))
        rule._pdf2zh_fraction_marker = marker
        yield rule


def _math_row(row):
    # A two-line word, a table heading and its underline are not a fraction.
    # Accept short variable names without assuming a particular font encoding.
    text = "".join(ch.get_text() for ch in row)
    return bool(
        re.fullmatch(r"[\w+\-−±×÷/∂∇∞√∑∏∫().,′″=<>≤≥]+", text)
        and not re.search("[a-zA-Z]{4,}", text)
    )


def _match(line, nearby, *, protected=False):
    left, right = line.x0, line.x1
    center = (line.y0 + line.y1) / 2
    width = right - left
    if not 2 <= len(nearby) <= 26:
        return ()
    em = max(ch.size for ch in nearby)
    if not 0.38 * em <= width <= 6.5 * em or not 0 <= line.linewidth <= 0.12 * em:
        return ()
    upper = [c for c in nearby if _char_baseline(c) > center + 0.04 * em]
    lower = [c for c in nearby if _char_baseline(c) < center - 0.30 * em]
    if not upper or not lower or len(upper) + len(lower) != len(nearby):
        return ()
    if (
        not 0.76 * em
        <= min(map(_char_baseline, upper)) - max(map(_char_baseline, lower))
        <= 1.90 * em
    ):
        return ()
    widest = 0
    for row in (upper, lower):
        row.sort(key=lambda c: c.x0)
        a, b = row[0].x0, max(ch.x1 for ch in row)
        # A typesetter may use a larger optical size for the exponent
        # of a script-style fraction than for a full-size superscript.
        scripted = protected and any(
            c.size < 0.80 * em
            or (
                c.size < 0.87 * em
                and c.get_text().isdigit()
                and any(
                    base.size == em
                    and 0.22 * em < _char_baseline(c) - _char_baseline(base) < 0.62 * em
                    and -0.15 * em < c.x0 - base.x1 < 0.34 * em
                    for base in row
                )
            )
            for c in row
        )
        if (
            a < left - 0.12 * em
            or b > right + 0.12 * em
            or abs(a + b - left - right) > 0.36 * em
            or max(map(_char_baseline, row)) - min(map(_char_baseline, row))
            > (0.8 if scripted else 0.42) * em
            or any(r.x0 - l.x1 > 0.55 * em for l, r in zip(row, row[1:]))
            or (not protected and not _math_row(row))
        ):
            return ()
        widest = max(widest, b - a)
    single_digits = (
        len(upper) == len(lower) == 1
        and all(c.get_text().isdigit() and c.size >= 0.92 * em for c in nearby)
        and width <= 1.04 * em
    )
    if widest < (0.84 if protected and not single_digits else 0.62) * width:
        return ()
    return tuple(upper + lower)


def _cuts_word(members, group):
    """Reject a rule whose endpoints slice a same-baseline alphanumeric run."""
    ids = {id(ch) for ch in members}
    # An overbar can be directly below a complete, one-letter word on
    # the preceding line. A short word flanked by normal running text
    # must never become a numerator.
    for c in members:
        if not c.get_text().isascii() or not c.get_text().isalpha():
            continue
        neighbors = [
            other
            for other in group
            if id(other) not in ids
            and other.fontname == c.fontname
            and other.get_text().isalpha()
            and abs(other.size - c.size) < 0.06 * c.size
            and abs(_char_baseline(other) - _char_baseline(c)) < 0.1 * c.size
            and 0.12 * c.size < max(c.x0 - other.x1, other.x0 - c.x1) < 0.48 * c.size
        ]
        if any(n.x1 < c.x0 for n in neighbors) and any(n.x0 > c.x1 for n in neighbors):
            return True
    # The numerator can be narrower than the denominator. Checking only
    # the two outermost glyphs of the union then misses a cut on its row.
    for edge in members:
        for other in group:
            if id(other) in ids or not other.get_text().isalnum():
                continue
            em = min(edge.size, other.size)
            if (
                abs(_char_baseline(other) - _char_baseline(edge)) <= 0.12 * em
                and abs(edge.size - other.size) <= 0.18 * em
                and -0.12 * em
                <= max(edge.x0 - other.x1, other.x0 - edge.x1)
                <= 0.16 * em
            ):
                return True
    return False


@dataclass(frozen=True, slots=True)
class StackLayout:
    movable: tuple[Stack, ...] = ()
    stationary: tuple[Stack, ...] = ()


def analyze_stacks(groups, lines=(), fills=(), *, protected=False):
    """Do not move one side of a shared glyph, repeated bar or split region."""
    rules = tuple(_rules(lines, fills))
    if not rules or not groups:
        return StackLayout()
    # Short rules are local. Avoid a full page scan per line of a ruled table.
    bins = defaultdict(list)
    for region, group in groups.items():
        for ch in group:
            if (
                ch.size > 0
                and ch.get_text().strip()
                and abs(ch.matrix[1]) < 0.01
                and abs(ch.matrix[2]) < 0.01
                and not getattr(ch, "_pdf2zh_scan_fragment", False)
            ):
                mid = (ch.x0 + ch.x1) / 2
                bins[math.floor(mid / 32)].append((mid, region, ch))
    matches = []
    claims = Counter()
    for line in rules:
        left, right = line.x0 - 0.25, line.x1 + 0.25
        center = (line.y0 + line.y1) / 2
        if not 1 < right - left <= 81 or not 0 <= line.linewidth <= 2:
            continue
        # An index on a denominator has both a lower baseline and a
        # smaller em than its parent. Only the second pass (where every
        # candidate is already part of a math run) can admit such an index.
        depth = 2.1 if protected else 1.65
        rise = 1.24 if protected else 0.95
        candidates = [
            (region, ch)
            for bucket in range(math.floor(left / 32), math.floor(right / 32) + 1)
            for mid, region, ch in bins[bucket]
            if left <= mid <= right
            and -depth * ch.size < _char_baseline(ch) - center < rise * ch.size
        ]
        if protected:
            candidates = [
                (region, ch)
                for region, ch in candidates
                if _char_baseline(ch) - center > -1.65 * ch.size
                or any(
                    other_region == region
                    and 0.5 * base.size <= ch.size <= 0.84 * base.size
                    and 0.08 * base.size
                    < _char_baseline(base) - _char_baseline(ch)
                    < 0.43 * base.size
                    and -0.15 * base.size < ch.x0 - base.x1 < 0.46 * base.size
                    for other_region, base in candidates
                )
            ]
        members = _match(line, [c for _, c in candidates], protected=protected)
        if not members:
            continue
        regions = {region for region, _ in candidates}
        if any(_cuts_word(members, groups[r]) for r in regions):
            continue
        stack = Stack(candidates[0][0], members, line)
        claims.update(stack.members)
        if len(regions) > 1:
            claims.update(stack.members)
        matches.append(stack)
    movable, stationary = [], []
    for stack in matches:
        destination = (
            movable if all(claims[i] == 1 for i in stack.members) else stationary
        )
        destination.append(stack)
    return StackLayout(tuple(movable), tuple(stationary))


def find_stacks(groups, lines=(), fills=()):
    return analyze_stacks(groups, lines, fills).movable


def _live_inline_runs(formulas, owners, paragraphs, texts):
    return [
        i
        for i, run in enumerate(formulas)
        if run
        and 0 <= owners[i] < len(paragraphs)
        and paragraphs[owners[i]].region_kind
        in {"plain text", "figure_caption", "table_caption", "footnote"}
        and texts[owners[i]].count(f"{{v{i}}}") == 1
    ]


def _italic_accent(first, x0, y0, x1, y1):
    # In italic math a centred accent follows the slant of the ink. On
    # narrow stems the ink and the advance box can overlap only partially.
    em = first.size
    if not em > 0 or not 0.04 * em <= x0 - first.x0 <= 0.18 * em:
        return False
    width = x1 - x0
    return (
        0 < y1 - y0 < 0.07 * em
        and 0.26 * em <= width <= 1.2 * em
        and 0.75 * (first.x1 - first.x0) <= width <= 1.34 * (first.x1 - first.x0)
        and -0.1 * em < x1 - first.x1 < 0.21 * em
        and (0.58 if math_text(first).islower() else 0.69) * em
        < (y0 + y1) / 2 - _char_baseline(first)
        < 0.96 * em
        and re.search(r"italic|oblique", str(first.fontname), re.I) is not None
    )


def attach_overlines(candidates, formulas, lines, owners, paragraphs, texts):
    """Bind an overline to the base of a symbol, including indexed quantities.

    The bar can end just before a subscript or span it. Competing numerator
    glyphs in the same run, multiple owners and wide text rules are vetoes.
    """
    if not candidates:
        return
    occupied = {
        getattr(rule, "_pdf2zh_fraction_marker", None)
        for group in lines
        for rule in group
    }
    active = _live_inline_runs(formulas, owners, paragraphs, texts)
    for marker, (x0, y0, x1, y1) in candidates:
        if marker in occupied:
            continue
        y = (y0 + y1) / 2
        matches = []
        for i in active:
            run = formulas[i]
            for first in run:
                em = first.size
                if em <= 0 or abs(first.x0 - x0) > 0.18 * em:
                    continue
                ordinary = (
                    abs(first.x0 - x0) < 0.1 * em
                    and (0.52 if math_text(first).islower() else 0.68) * em
                    < y - _char_baseline(first)
                    < 1.10 * em
                    and 0 < y1 - y0 < 0.09 * em
                    and 0.36 * em < x1 - x0 < 3.3 * em
                )
                if not (
                    (ordinary or _italic_accent(first, x0, y0, x1, y1))
                    and math_text(first).isalpha()
                    and abs(first.matrix[1]) + abs(first.matrix[2]) < 0.01
                ):
                    continue
                covered = [
                    c
                    for c in run
                    if x0 <= (c.x0 + c.x1) / 2 <= x1 and c.get_text().strip()
                ]
                # A shorter bar beneath an already owned fraction rule
                # can denote a mean in the denominator. In that case the
                # numerator is separated by a certified horizontal stroke.
                separators = [
                    line
                    for line in lines[i]
                    if getattr(line, "_pdf2zh_stack_rule", False)
                    and 0.08 * em < line.y0 - y < 0.38 * em
                    and line.x0 <= x0 + 0.04 * em
                    and line.x1 >= x1 - 0.04 * em
                    and line.x1 - line.x0 > x1 - x0 + 0.18 * em
                ]
                if len(separators) == 1:
                    covered = [
                        c for c in covered if _char_baseline(c) < separators[0].y0
                    ]
                if not covered or not all(
                    math_text(c).isalnum()
                    and -0.48 * em
                    <= _char_baseline(c) - _char_baseline(first)
                    <= 0.11 * em
                    for c in covered
                ):
                    continue
                edge = max(c.x1 for c in covered)
                if (
                    abs(edge - x1) < 0.2 * em
                    and len(covered) <= 6
                    and (
                        ordinary
                        or all(c is first or c.size <= 0.82 * em for c in covered)
                    )
                ):
                    matches.append(i)
        if len(matches) == 1:
            line = LTLine(y1 - y0, (x0, y), (x1, y))
            line._pdf2zh_fraction_marker = marker
            lines[matches[0]].append(line)
            occupied.add(marker)


def angle_outline(points):
    """Recognise a single thin filled chevron. Return -1 for an opening angle."""
    if len(points) != 6 or not all(math.isfinite(v) for p in points for v in p):
        return 0
    levels = sorted(points, key=lambda p: p[1])
    height = levels[-1][1] - levels[0][1]
    if not 3 <= height <= 24:
        return 0
    edges = [sorted(levels[i : i + 2]) for i in (0, 2, 4)]
    for a, b in edges:
        if (
            abs(a[1] - b[1]) > 0.01 * height
            or not 0.018 * height <= b[0] - a[0] <= 0.11 * height
        ):
            return 0
    bottom, middle, top = edges
    if any(
        abs(b[0] - t[0]) > 0.025 * height
        or abs(m[1] - (b[1] + t[1]) / 2) > 0.04 * height
        for b, m, t in zip(bottom, middle, top)
    ):
        return 0
    shifts = [m[0] - b[0] for b, m in zip(bottom, middle)]
    if (
        abs(shifts[1] - shifts[0]) > 0.02 * height
        or not 0.2 * height < abs(shifts[0]) < 0.45 * height
    ):
        return 0
    # Verify the contour order too, rejecting crossed paths and arrows.
    ordered = (bottom[0], middle[0], top[0], top[1], middle[1], bottom[1])
    offset = ordered.index(points[0])
    if not any(
        all(ordered[(offset + step * i) % 6] == p for i, p in enumerate(points))
        for step in (1, -1)
    ):
        return 0
    return -1 if shifts[0] < 0 else 1


def attach_angle_pairs(candidates, formulas, lines, owners, paragraphs, texts, glyphs):
    """Carry matched vector brackets with a single enclosed inline symbol."""
    if not candidates:
        return
    occupied = {
        getattr(r, "_pdf2zh_fraction_marker", None) for row in lines for r in row
    }
    angles = [
        (side, _path_rule(n, pts))
        for n, pts in candidates
        if n not in occupied and (side := angle_outline(pts))
    ]
    if len(angles) < 2:
        return
    active = _live_inline_runs(formulas, owners, paragraphs, texts)
    matches = []
    claims = Counter()
    for side, left in angles:
        if side != -1:
            continue
        h = left.height
        for direction, right in angles:
            if not (
                direction == 1
                and 0.16 * h < right.x0 - left.x1 < 1.45 * h
                and abs(right.y1 - left.y1) < 0.03 * h
                and abs(right.y0 - left.y0) < 0.03 * h
                and abs(right.width - left.width) < 0.025 * h
            ):
                continue
            inside = [
                c
                for c in glyphs
                if left.x1 <= (c.x0 + c.x1) / 2 <= right.x0
                and left.y0 < (c.y0 + c.y1) / 2 < left.y1
                and c.get_text().strip()
            ]
            if len(inside) != 1:
                continue
            c = inside[0]
            if not (
                math_text(c).isalnum()
                and 0.75 * c.size < h < 1.25 * c.size
                and 0.02 * h < _char_baseline(c) - left.y0 < 0.32 * h
                and -0.06 * h <= c.x0 - left.x1 < 0.24 * h
                and -0.06 * h <= right.x0 - c.x1 < 0.24 * h
                and abs(c.matrix[1]) + abs(c.matrix[2]) < 0.01
            ):
                continue
            for i in active:
                if any(g is c for g in formulas[i]):
                    keys = (
                        ("glyph", id(c)),
                        left._pdf2zh_fraction_marker,
                        right._pdf2zh_fraction_marker,
                    )
                    matches.append((keys, i, left, right))
                    claims.update(keys)
    for keys, i, left, right in matches:
        if all(claims[k] == 1 for k in keys):
            left._pdf2zh_stack_rule = right._pdf2zh_stack_rule = True
            lines[i].extend((left, right))


def attach_absolute_delimiters(candidates, formulas, lines, owners, paragraphs, texts):
    """Find two printed bars in the spaces around a parenthesised argument.

    Long rules, unpaired bars, bars belonging to a ket and a neighbouring
    table column do not establish an absolute value. Both unobstructed
    gaps, the enclosed operand and the two outer glyphs must agree.
    """
    if len(candidates) < 2:
        return
    occupied = {
        getattr(line, "_pdf2zh_fraction_marker", None)
        for rules in lines
        for line in rules
    }
    free = [(key, rect) for key, rect in candidates if key not in occupied]
    claims = Counter()
    proposals = []
    for i in _live_inline_runs(formulas, owners, paragraphs, texts):
        run = formulas[i]
        for a, c, b in zip(run, run[1:], run[2:]):
            em = c.size
            if not (
                em > 0
                and (math_text(a), math_text(b)) in {("(", ")"), ("[", "]")}
                and len(math_text(c)) == 1
                and math_text(c).isalnum()
                and all(
                    abs(g.size - em) < 0.10 * em
                    and abs(_char_baseline(g) - _char_baseline(c)) < 0.08 * em
                    and abs(g.matrix[1]) + abs(g.matrix[2]) < 0.01
                    for g in (a, c, b)
                )
                and all(
                    0.11 * em < end - start < 0.51 * em
                    for start, end in ((a.x1, c.x0), (c.x1, b.x0))
                )
            ):
                continue
            selected = []
            for start, end in ((a.x1, c.x0), (c.x1, b.x0)):
                choices = [
                    (key, (l, y0, r, y1))
                    for key, (l, y0, r, y1) in free
                    if 0.018 * em < r - l < 0.12 * em
                    and 0.74 * em < y1 - y0 < 1.16 * em
                    and 0.035 * em < _char_baseline(c) - y0 < 0.33 * em
                    and -0.025 * em < l - start < 0.22 * em
                    and -0.025 * em < end - r < 0.22 * em
                ]
                if len(choices) != 1:
                    break
                selected.append(choices[0])
            if len(selected) != 2:
                continue
            (_, left), (_, right) = selected
            if (
                any(abs(left[j] - right[j]) > 0.028 * em for j in (1, 3))
                or abs((left[2] - left[0]) - (right[2] - right[0])) > 0.016 * em
            ):
                continue
            keys = tuple(key for key, _ in selected)
            proposals.append((i, keys, selected))
            claims.update(keys)
    for i, keys, selected in proposals:
        if all(claims[key] == 1 for key in keys):
            for key, (l, y0, r, y1) in selected:
                lines[i].append(_path_rule(key, [(l, y0), (r, y0), (r, y1), (l, y1)]))


def separate_panel_labels(texts, paragraphs, formulas, owners, lines, text_chars):
    """Return an overprinted panel marker to its own caption baseline.

    A radical protruding into the row above can pick up the opening
    parenthesis and letter of a panel marker. Require an exact adjacent
    closing glyph on the upper row and a matching roof on the lower row.
    """
    for i, run in enumerate(formulas):
        if len(run) < 4 or math_text(run[0]) != "√" or len(lines[i]) != 1:
            continue
        pid = owners[i]
        if paragraphs[pid].region_kind != "figure_caption":
            continue
        opening, label, base = run[1:4]
        roof = lines[i][0]
        em = base.size
        if (
            em <= 0
            or opening.get_text() != "("
            or not re.fullmatch("[a-zA-Z]", label.get_text())
            or not 0.85 * em < _char_baseline(label) - _char_baseline(base) < 1.7 * em
            or abs(_char_baseline(label) - _char_baseline(opening)) > 0.08 * em
            or abs(opening.x1 - label.x0) > 0.08 * em
            or abs(roof.x0 - base.x0) > 0.15 * em
            or abs(roof.x0 - run[0].x1) > 0.15 * em
            or not _char_baseline(base) + 0.45 * em < roof.y0 < _char_baseline(label)
            or not roof.x0 <= opening.x0 < label.x1 <= roof.x1 + 0.1 * em
            or opening.fontname != label.fontname
            or any(abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01 for c in run)
        ):
            continue
        matches = [
            (j, c)
            for j, c in enumerate(text_chars[pid])
            if c.get_text() == ")"
            and c.fontname == label.fontname
            and abs(_char_baseline(c) - _char_baseline(label)) <= 0.08 * em
            and abs(c.x0 - label.x1) < 0.12 * em
        ]
        before, sep, _ = texts[pid].partition(f"{{v{i}}}")
        stops = list(re.finditer(r"(?<=[.:;])\s+\)(?=\s+[A-Za-z])", before))
        if len(matches) != 1 or len(stops) != 1 or not sep:
            continue
        pos = stops[0].end() - 1
        idx, _ = matches[0]
        text_chars[pid][idx:idx] = [opening, label]
        formulas[i] = [run[0], *run[3:]]
        texts[pid] = texts[pid][:pos] + "(" + label.get_text() + texts[pid][pos:]
        paragraphs[pid].break_offsets = [
            n + (2 if n > pos else 0) for n in paragraphs[pid].break_offsets
        ]


def join_enclosed_operands(texts, paragraphs, formulas, owners, lines, text_chars):
    """Keep short products inside a pair of late-painted delimiters.

    Adjacent variables can spell a word. Require an arithmetic operator,
    geometric contact with the following operand, and both brackets in
    the *second* drawing pass enclosing the operator as well as the gap.
    A genuine preposition between two independent formulas stays prose.
    """
    gaps = re.compile(r"\{v(\d+)\}[ \t]*([A-Za-z]{1,3})[ \t]*\{v(\d+)\}")
    for pid, text in enumerate(texts):
        for match in reversed(list(gaps.finditer(text))):
            a, b = int(match[1]), int(match[3])
            if (
                a == b
                or max(a, b) >= len(formulas)
                or owners[a] != pid
                or owners[b] != pid
                or not formulas[a]
                or len(formulas[b]) < 3
            ):
                continue
            first, second = formulas[a], formulas[b]
            op = first[-1]
            if math_text(op) not in {"+", "−", "±", "×", "⋅", "="} or op.size <= 0:
                continue
            em = op.size
            y = _char_baseline(op)
            left, *inside, right = sorted(second, key=lambda c: c.x0)
            if (
                (math_text(left), math_text(right))
                not in {("(", ")"), ("[", "]"), ("{", "}")}
                or not min(c.x0 for c in first) - 0.1 * em <= left.x0 < left.x1 <= op.x0
                or abs(_char_baseline(left) - _char_baseline(right)) > 0.13 * em
                or abs(_char_baseline(left) - y) > 1.2 * em
                or not 0.1 * em < inside[0].x0 - op.x1 < 3.1 * em
                or abs(_char_baseline(inside[0]) - y) > 0.16 * em
                or abs(max(c.x1 for c in inside) - right.x0) > 0.34 * em
                or not all(
                    abs(_char_baseline(c) - y) < 0.8 * em for c in first + inside
                )
                or not any(c.get_text().isalnum() for c in inside)
            ):
                continue
            bridge = sorted(
                (
                    c
                    for c in text_chars[pid]
                    if op.x1 <= (c.x0 + c.x1) / 2 <= inside[0].x0
                    and abs(_char_baseline(c) - y) < 0.14 * em
                    and c.get_text().strip()
                ),
                key=lambda c: c.x0,
            )
            if (
                "".join(c.get_text() for c in bridge) != match[2]
                or not -0.09 * em < bridge[0].x0 - op.x1 < 0.36 * em
                or any(abs(c.size - em) > 0.12 * em for c in bridge)
                or any(
                    abs(c.x1 - n.x0) > 0.12 * em
                    for c, n in zip(bridge, [*bridge[1:], inside[0]])
                )
                or any(
                    abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
                    for c in first + bridge + second
                )
            ):
                continue
            formulas[a] = first + bridge + second
            lines[a].extend(lines[b])
            ids = {id(c) for c in bridge}
            text_chars[pid] = [c for c in text_chars[pid] if id(c) not in ids]
            token = f"{{v{a}}}"
            texts[pid] = texts[pid][: match.start()] + token + texts[pid][match.end() :]
            paragraphs[pid].break_offsets = [
                off if off <= match.start() else off + len(token) - len(match[0])
                for off in paragraphs[pid].break_offsets
                if not match.start() < off < match.end()
            ]


def join_delimited_pairs(texts, paragraphs, formulas, owners, lines, text_chars):
    """Join two fragments of a tuple or interval through their printed separator.

    The bracket shapes and separator must be verified at the same baseline.
    Never synthesize punctuation, guess a missing operand or join two rows.
    """
    gaps = re.compile(r"\{v(\d+)\}[ \t]*([,;])[ \t]*\{v(\d+)\}")
    for pid, text in enumerate(texts):
        if paragraphs[pid].layout_class <= 0:
            continue
        for match in reversed(list(gaps.finditer(text))):
            a, b = int(match[1]), int(match[3])
            if (
                a == b
                or max(a, b) >= len(formulas)
                or owners[a] != pid
                or owners[b] != pid
                or lines[a]
                or lines[b]
                or not formulas[a]
                or not formulas[b]
            ):
                continue
            left, right = formulas[a], formulas[b]
            em = paragraphs[pid].size
            # Parse delimiters on the base row, keeping scripts attached
            # to the operands. The closing token may include a following
            # relation when a two-argument function defines an expression.
            head, tail = (
                "".join(math_text(c) for c in part if c.size >= 0.88 * em)
                for part in (left, right)
            )
            opening = re.fullmatch(
                r"(?:[A-Za-zα-ωΑ-Ω][∈=∊]?)?([\[(])([+\-−]?(?:\d+(?:\.\d+)?|[A-Za-zα-ωΑ-Ω]))",
                head,
            )
            closing = re.fullmatch(
                r"[+\-−]?(?:\d+(?:\.\d+)?|[A-Za-zα-ωΑ-Ω])([\])])(?:[=≈≡][\wα-ωΑ-Ω+−⋅×/.]*)?",
                tail,
            )
            if (
                not opening
                or not closing
                or (opening[1], closing[1]) not in {("(", ")"), ("[", "]")}
            ):
                continue
            baseline = _char_baseline(left[0])
            if not all(
                abs(_char_baseline(c) - baseline)
                < (0.14 if c.size >= 0.88 * em else 0.6) * em
                and abs(c.matrix[1]) + abs(c.matrix[2]) < 0.01
                for c in left + right
            ):
                continue
            end, start = max(c.x1 for c in left), min(c.x0 for c in right)
            if not 0 < start - end < 0.9 * em:
                continue
            bridge = [
                c
                for c in text_chars[pid]
                if end - 0.08 * em <= c.x0
                and c.x1 <= start + 0.08 * em
                and abs(_char_baseline(c) - baseline) < 0.14 * em
                and c.get_text().strip()
            ]
            if (
                len(bridge) != 1
                or bridge[0].get_text() != match[2]
                or math_text(bridge[0]) != ","
                or abs(bridge[0].matrix[1]) + abs(bridge[0].matrix[2]) >= 0.01
            ):
                continue
            formulas[a] = left + bridge + right
            text_chars[pid].remove(bridge[0])
            token = f"{{v{a}}}"
            texts[pid] = texts[pid][: match.start()] + token + texts[pid][match.end() :]
            paragraphs[pid].break_offsets = [
                off if off <= match.start() else off + len(token) - len(match[0])
                for off in paragraphs[pid].break_offsets
                if not match.start() < off < match.end()
            ]


def join_leading_relations(
    texts, paragraphs, formulas, owners, lines, offsets, text_chars
):
    """Bind an opening relation and its number across a run boundary.

    A new column may start with a variable and an equals sign in an
    independent font, then a digit and the rest of the sentence. If the
    digit starts on the same baseline, keep the original glyphs together
    as a single object. Do not rebuild numbers from the extracted text.
    """
    for i, left in enumerate(paragraphs[:-1]):
        token = re.fullmatch(r"\s*\{v(\d+)\}\s*", texts[i])
        if not token or left.region_kind != "plain text" or left.layout_class <= 1:
            continue
        right = paragraphs[i + 1]
        em = right.size
        k = int(token[1])
        amount = re.match(r"^\s*([+−-]?\d+(?:\.\d+)?)\s+(?=[a-z]{2,}\b)", texts[i + 1])
        if (
            not amount
            or em <= 0
            or k >= len(formulas)
            or owners[k] != i
            or lines[k]
            or left.break_offsets
            or left.layout_class != right.layout_class
            or right.region_kind != "plain text"
            or abs(left.size - em) > 0.12 * em
            or abs(left.y - right.y) > 0.12 * em
            or not -0.05 * em <= right.x - left.x1 <= 0.7 * em
        ):
            continue
        group = formulas[k]
        if not re.fullmatch(
            r"[A-Za-zΑ-Ωα-ω][=≈≃<>≤≥]", "".join(math_text(c) for c in group)
        ):
            continue
        digits = sorted(
            (
                c
                for c in text_chars[i + 1]
                if c.get_text().strip()
                and abs(_char_baseline(c) - right.y) < 0.12 * em
                and c.x0 >= right.x - 0.08 * em
            ),
            key=lambda c: c.x0,
        )[: len(amount[1])]
        if (
            not digits
            or "".join(math_text(c) for c in digits) != amount[1]
            or abs(digits[0].x0 - right.x) > 0.08 * em
            or any(
                abs(c.size - em) > 0.11 * em
                or abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
                or abs(_char_baseline(c) - right.y) > 0.12 * em
                for c in group + digits
            )
            or any(
                not -0.12 * em <= b.x0 - a.x1 <= 0.14 * em
                for a, b in zip(digits, digits[1:])
            )
        ):
            continue
        prefix = token[0].strip() + " "
        texts[i] = ""
        texts[i + 1] = prefix + texts[i + 1][amount.end() :]
        formulas[k] = group + digits
        owners[k] = i + 1
        offsets[k] = group[0].y0 - right.y
        used = set(map(id, digits))
        text_chars[i + 1] = [c for c in text_chars[i + 1] if id(c) not in used]
        right.break_offsets = [
            n - amount.end() + len(prefix)
            for n in right.break_offsets
            if n >= amount.end()
        ]
        right.x = left.x
        right.x0 = min(left.x0, right.x0)


def touches_formula(line, glyphs):
    """Content order by itself cannot make a distant table rule movable."""
    em = max(c.size for c in glyphs)
    return (
        em > 0
        and line.linewidth <= 0.25 * em
        and line.x0 >= min(c.x0 for c in glyphs) - em
        and line.x1 <= max(c.x1 for c in glyphs) + 6.5 * em
        and any(
            ch.x0 - 0.25 * em <= line.x1
            and ch.x1 + 0.25 * em >= line.x0
            and ch.y0 - em < line.y1
            and ch.y1 + 0.5 * em > line.y0
            for ch in glyphs
        )
    )


def _inline_anchor(group, stack, excluded):
    """Find an adjacent physical baseline even if bars or scripts were painted last."""
    rule = stack.rule
    neighbors = []
    for ch in group:
        if id(ch) in excluded or ch.size <= 0 or not ch.get_text().strip():
            continue
        gap = max(rule.x0 - ch.x1, ch.x0 - rule.x1)
        if (
            -0.05 * ch.size <= gap < 1.1 * ch.size
            and -0.08 * ch.size < rule.y0 - _char_baseline(ch) < 0.65 * ch.size
            and abs(ch.matrix[1]) < 0.01
            and abs(ch.matrix[2]) < 0.01
        ):
            neighbors.append((gap, ch))
    if not neighbors:
        return None
    return min(neighbors, key=lambda pair: pair[0])[1]


def compact_stacks(items, groups, stacks, classes):
    """Replace each stack with a single non-text carrier for the segmentation pass.

    Splice at a neighboring baseline when content order interleaves prose with
    the fraction. The original LTPage is never reordered or edited.
    """
    if not stacks:
        return items
    index = {id(obj): i for i, obj in enumerate(items)}
    omitted = {key for stack in stacks for key in stack.members}
    omitted.update(id(line) for stack in stacks for line in stack.rules)
    inserts = defaultdict(list)
    for stack in stacks:
        # A contiguous layered run stays in stream order. A fraction may
        # have been interleaved with the prose and needs a baseline anchor.
        anchor = (
            _inline_anchor(groups[stack.region], stack, omitted)
            if isinstance(stack, Stack)
            else None
        )
        if anchor is None:
            position = min(index[key] for key in stack.members)
            anchor = (
                stack.anchor or max(stack.glyphs, key=lambda c: c.size)
                if isinstance(stack, LayeredRun)
                else stack.glyphs[0]
            )
        else:
            position = index[id(anchor)] + int(anchor.x0 < stack.rule.x0)
        carrier = copy(anchor)
        carrier._text = "\ufffc"
        carrier._pdf2zh_stack = stack
        left = min(ch.x0 for ch in (*stack.glyphs, *stack.rules))
        right = max(ch.x1 for ch in (*stack.glyphs, *stack.rules))
        carrier.set_bbox((left, anchor.y0, right, anchor.y1))
        carrier.adv = right - left
        classes[id(carrier)] = stack.region
        inserts[position].append(carrier)
    output = []
    for i, item in enumerate(items):
        if i in inserts:
            output.extend(sorted(inserts[i], key=lambda c: c.x0))
        if id(item) not in omitted:
            output.append(item)
    output.extend(sorted(inserts.get(len(index), ()), key=lambda c: c.x0))
    return output


def expand_stacks(formulas, lines, offsets, owners, paragraphs):
    """Transfer every carrier to one formula with the original relative offsets."""
    for i, run in enumerate(formulas):
        if not any(hasattr(c, "_pdf2zh_stack") for c in run):
            continue
        expanded = []
        for char in run:
            stack = getattr(char, "_pdf2zh_stack", None)
            if stack is None:
                expanded.append(char)
                continue
            for glyph in stack.glyphs:
                glyph._pdf2zh_layout_class = stack.region
            expanded.extend(stack.glyphs)
            for rule in stack.rules:
                rule._pdf2zh_stack_rule = True
                lines[i].append(rule)
            p = paragraphs[owners[i]]
            p.y0 = min(p.y0, *(ch.y0 for ch in stack.glyphs))
            p.y1 = max(p.y1, *(ch.y1 for ch in stack.glyphs))
        offsets[i] += expanded[0].y0 - run[0].y0
        formulas[i] = expanded


def division_fill(points):
    """Identify a thin, rising filled slash with two flat, parallel ends.

    Retain all four page-space vertices. A plausible outline is not enough
    for relocation: both adjacent operands must belong to the same run.
    """
    if len(points) != 4 or not all(math.isfinite(v) for p in points for v in p):
        return False
    vertices = sorted(points, key=lambda p: (p[1], p[0]))
    bottom, top = (sorted(v) for v in (vertices[:2], vertices[2:]))
    height = top[0][1] - bottom[0][1]
    if not 3 <= height <= 22:
        return False
    a, b = bottom[1][0] - bottom[0][0], top[1][0] - top[0][0]
    if not (
        abs(a - b) < 0.01
        and 0.018 * height <= a <= 0.14 * height
        and 0.22 * height < top[0][0] - bottom[0][0] < 0.75 * height
        and all(abs(row[0][1] - row[1][1]) < 0.01 for row in (bottom, top))
    ):
        return False
    # Reject self-crossing paths with the same four corner coordinates.
    return all(
        abs(p[1] - q[1]) < 0.01
        or abs(abs(p[0] - q[0]) - (top[0][0] - bottom[0][0])) < 0.01
        for p, q in zip(points, points[1:] + points[:1])
    )


def radical_outline(points):
    """Recognise a closed, straight-sided radical with a built-in roof.

    Verify both edges of each stroke in the original path. The returned
    bounds describe the roof only. No artwork moves on this evidence alone.
    """
    if len(points) != 11 or not all(math.isfinite(v) for p in points for v in p):
        return None
    left = min(x for x, _ in points)
    right = max(x for x, _ in points)
    bottom = min(y for _, y in points)
    top = max(y for _, y in points)
    em = top - bottom
    if not (3 < em < 28 and 0.85 * em < right - left < 8 * em):
        return None
    for path in (list(points), list(reversed(points))):
        index = path.index((right, top)) if (right, top) in path else None
        if index is None:
            continue
        path = path[index:] + path[:index]
        a, b, c, d, e, f, g, h, i, j, k = path
        if (
            abs(a[0] - b[0]) < 0.01
            and abs(b[1] - c[1]) < 0.01
            and abs(k[1] - top) < 0.01
            and 0.015 * em < top - b[1] < 0.12 * em
            and abs(c[0] - k[0]) < 0.08 * em
            and 0.35 * em < k[0] - left < 1.0 * em
            and right - k[0] > 0.3 * em
            and abs(d[1] - bottom) < 0.02 * em
            and abs(e[1] - bottom) < 0.02 * em
            and 0 < d[0] - e[0] < 0.12 * em
            and 0.10 * em < k[0] - d[0] < 0.5 * em
            and e[0] - 0.01 * em < j[0] < k[0]
            and 0 < j[1] - bottom < 0.24 * em
            and abs(j[0] - d[0]) < 0.16 * em
            and left <= h[0] < i[0] < j[0]
            and left <= g[0] < f[0] < e[0]
            and abs(h[0] - g[0]) < 0.1 * em
            and abs(f[0] - i[0]) < 0.1 * em
            and i[1] > h[1]
            and f[1] > g[1]
            and all(0.16 * em < p[1] - bottom < 0.7 * em for p in (f, g, h, i))
        ):
            return k[0], right, bottom, top
    return None


def _radical_divisors(chars, divisions, roots):
    """Match a slash, radical outline and denominator across a glyph gap."""
    if not roots or not divisions:
        return []
    row = sorted(chars, key=lambda c: c.x0)
    found = []
    for marker, root in roots:
        roof = radical_outline(root)
        if not roof:
            continue
        start, end, bottom, top = roof
        left = min(x for x, _ in root)
        for first, second in zip(row, row[1:]):
            em = second.size
            if not (
                0.8 * em < top - bottom < 1.5 * em
                and abs(_char_baseline(second) - bottom) < 0.23 * em
                and abs(_char_baseline(first) - _char_baseline(second)) < 0.12 * em
                and abs(first.size - em) < 0.1 * em
                and 0 < second.x0 - start < 0.18 * em
                and 0 < end - second.x1 < 0.18 * em
                and math_text(second).isalnum()
                and 0.32 * em < left - first.x1 < 1.1 * em
            ):
                continue
            for key, points in divisions:
                xs, ys = zip(*points)
                if (
                    0 <= min(xs) - first.x1 < 0.2 * em
                    and 0 <= left - max(xs) < 0.2 * em
                    and abs(min(ys) - bottom) < 0.2 * em
                    and abs(max(ys) - top) < 0.2 * em
                ):
                    found.append(((first, second), ((marker, root), (key, points))))
    return found


def _between_glyphs(points, ordered):
    left = min(x for x, _ in points)
    right = max(x for x, _ in points)
    bottom = min(y for _, y in points)
    top = max(y for _, y in points)
    for first, second in zip(ordered, ordered[1:]):
        em = max(first.size, second.size)
        if (
            min(first.size, second.size) >= 0.68 * em
            and abs(_char_baseline(first) - _char_baseline(second)) < 0.35 * em
            and -0.10 * em < left - first.x1 < 0.20 * em
            and -0.10 * em < second.x0 - right < 0.20 * em
            and 0.64 * em < top - bottom < 1.45 * em
            and bottom - 0.12 * em < _char_baseline(first) < top - 0.3 * em
        ):
            return True
    return False


def _font_family(ch):
    name = re.sub(r"^[A-Z]{6}\+", "", str(ch.fontname))
    return re.sub(r"\+[0-9a-fA-F]{2}$", "", name)


def decimal_tails(chars, groups, unlabelled):
    """Carry digits beyond a detection edge with the same printed decimal.

    Require a visible decimal point and a continuous row of digits.
    Do not cross into another labelled region or bridge a column gap.
    """
    loose = {id(c) for c in unlabelled if c.get_text().isdigit()}
    if not loose:
        return {}
    owners = {id(c): region for region, row in groups.items() for c in row}
    recovered = {}
    for i, c in enumerate(chars):
        if i < 5 or id(c) not in loose or id(chars[i - 1]) not in owners:
            continue
        owner = owners[id(chars[i - 1])]
        em = c.size
        if em <= 0:
            continue

        def compatible(a, b):
            return abs(a.x1 - b.x0) < 0.065 * em and all(
                abs(q.size - em) < 0.04 * em
                and abs(_char_baseline(q) - _char_baseline(c)) < 0.05 * em
                and abs(q.matrix[1]) + abs(q.matrix[2]) < 0.01
                for q in (a, b)
            )

        start = i
        while (
            start > 0
            and i - start < 64
            and owners.get(id(chars[start - 1])) == owner
            and chars[start - 1].get_text().isdigit()
            and chars[start - 1].fontname == c.fontname
            and compatible(chars[start - 1], chars[start])
        ):
            start -= 1
        if not (
            start >= 2
            and i - start >= 3
            and math_text(chars[start - 1]) == "."
            and chars[start - 2].get_text().isdigit()
            and chars[start - 2].fontname == c.fontname
            and all(
                owners.get(id(chars[j])) == owner and compatible(chars[j], chars[j + 1])
                for j in (start - 2, start - 1)
            )
        ):
            continue
        end = i
        while (
            end < len(chars)
            and end - start < 64
            and id(chars[end]) in loose
            and chars[end].fontname == c.fontname
            and compatible(chars[end - 1], chars[end])
        ):
            end += 1
        if (
            end < len(chars)
            and chars[end].get_text().isdigit()
            and compatible(chars[end - 1], chars[end])
        ):
            continue
        recovered.update((id(q), owner) for q in chars[i:end])
    return recovered


def _accented_operand(row, i, italic):
    """Match a raised accent with the complete width of its operand."""
    hat, first = row[i : i + 2]
    em = hat.size
    if (
        math_text(hat) not in {"˜", "ˆ", "ˇ", "ˉ", "¯"}
        or not re.fullmatch("[A-Za-zΑ-ω]", math_text(first))
        or not italic.search(str(first.fontname))
        or abs(first.size - em) >= 0.1 * em
        or not 0.15 * em < hat.x1 - hat.x0 < 1.1 * em
        or abs(hat.matrix[1])
        + abs(hat.matrix[2])
        + abs(first.matrix[1])
        + abs(first.matrix[2])
        >= 0.01
    ):
        return ()
    rise = _char_baseline(hat) - _char_baseline(first)
    # Some accents use a raised glyph on the same font baseline.
    # Only accept this with a lowered or raised script at the right edge.
    if not 0.06 * em < rise < 0.53 * em:
        if not (
            -0.025 * em < rise <= 0.06 * em
            and i + 2 < len(row)
            and 0.42 * em < row[i + 2].size < 0.84 * em
            and 0.11 * em
            < abs(_char_baseline(row[i + 2]) - _char_baseline(first))
            < 0.64 * em
            and abs(row[i + 2].x0 - first.x1) < 0.18 * em
        ):
            return ()
    if (
        -0.14 * em < hat.x0 - first.x0 < 0.31 * em
        and abs(hat.x0 + hat.x1 - first.x0 - first.x1) < 0.26 * em
    ):
        return hat, first
    # A wide tilde may mark a pair of indices between ket delimiters.
    if i < 1 or i + 3 >= len(row):
        return ()
    left, second, right = row[i - 1], row[i + 2], row[i + 3]
    if (
        math_text(left) in {"|", "∣"}
        and math_text(right) in {"⟩", "〉"}
        and re.fullmatch("[A-Za-zΑ-ω]", math_text(second))
        and second.fontname == first.fontname
        and all(
            abs(c.size - em) < 0.1 * em
            and abs(_char_baseline(c) - _char_baseline(first)) < 0.12 * em
            and abs(c.matrix[1]) + abs(c.matrix[2]) < 0.01
            for c in (left, second, right)
        )
        and all(
            abs(a.x1 - b.x0) < 0.14 * em
            for a, b in pairwise((left, first, second, right))
        )
        and abs(hat.x0 + hat.x1 - first.x0 - second.x1) < 0.12 * em
        and 0.6 * (second.x1 - first.x0)
        < hat.x1 - hat.x0
        < 1.15 * (second.x1 - first.x0)
    ):
        return left, hat, first, second, right
    return ()


def composite_symbol_ids(groups):
    """Keep overstruck symbols and indexed function calls together from the start.

    Waiting for the paragraph font size to stabilise loses a lowered index
    on the very first operand of a line. Likewise, treating a printed bar
    over an italic glyph as an independent minus changes the expression.
    """
    result = set()
    italic = re.compile(r"italic|oblique|[.-]I$|CMMI", re.I)
    for row in groups.values():
        for i, (a, b) in enumerate(pairwise(row)):
            em = a.size
            if em <= 0:
                continue
            # An accent may be encoded as an ordinary letter in the raw
            # stream. Use its verified glyph value and centred ink on the
            # raised baseline. A neighbouring prose tilde cannot qualify.
            if abs(a.x0 - b.x0) < 0.31 * em:
                operand = _accented_operand(row, i, italic)
                if operand:
                    result.update(map(id, operand))
                    continue
            if (
                abs(a.x0 - b.x0) < 0.035 * em
                and abs(_char_baseline(a) - _char_baseline(b)) < 0.04 * em
            ):
                if (
                    abs(a.size - b.size) < 0.05 * em
                    and 0.20 * em < a.x1 - a.x0 < 0.9 * em
                    and abs(a.x1 - b.x1) < 0.14 * em
                    and a.fontname != b.fontname
                    and abs(a.matrix[1])
                    + abs(a.matrix[2])
                    + abs(b.matrix[1])
                    + abs(b.matrix[2])
                    < 0.01
                    and any(
                        math_text(bar) in {"−", "¯", "‾"}
                        and re.fullmatch("[a-zA-Z]", math_text(base))
                        and italic.search(str(base.fontname))
                        for bar, base in ((a, b), (b, a))
                    )
                ):
                    result.update((id(a), id(b)))
                continue
            if not (
                0.47 * em < b.size < 0.81 * em
                and 0.1 * em < _char_baseline(a) - _char_baseline(b) < 0.42 * em
                and b.get_text().isdigit()
                and re.fullmatch("[A-Za-zΑ-ω]", math_text(a))
                and italic.search(str(a.fontname))
                and i + 5 <= len(row)
            ):
                continue
            call = row[i : i + 5]
            if (
                math_text(call[2]) == "("
                and math_text(call[4]) == ")"
                and re.fullmatch("[A-Za-zΑ-ω]", math_text(call[3]))
                and all(
                    -0.12 * em < right.x0 - left.x1 < 0.16 * em
                    for left, right in pairwise(call)
                )
                and all(
                    abs(_char_baseline(c) - _char_baseline(a)) < 0.1 * em
                    and abs(c.size - em) < 0.13 * em
                    for c in call[2:]
                )
                and all(abs(c.matrix[1]) + abs(c.matrix[2]) < 0.01 for c in call)
            ):
                result.update(map(id, call))
    return result


def separate_math_faces(groups):
    """Identify equations composed in TeX faces inside a different body font.

    In a mixed document a roman operator, numeral or Greek variable can
    otherwise be interpreted as prose. Require a continuous mathematical
    run, not just a change of font. Keep dots raised over the next variable
    as part of the derivative, never as a baseline ellipsis.
    """
    found = set()
    family = re.compile(r"^CM(?:R|MI|EX|SY|B|BX|SL|TI)\d+$", re.I)
    for chars in groups.values():
        if not chars or not any(family.match(_font_family(c)) for c in chars):
            continue
        counts = Counter(
            _font_family(c)
            for c in chars
            if c.get_text().isascii() and c.get_text().isalpha()
        )
        if not counts:
            continue
        main, count = counts.most_common(1)[0]
        if count < 18 or count < 0.60 * sum(counts.values()) or family.match(main):
            continue
        marks = set()
        for i, c in enumerate(chars):
            if i < 3 or not family.match(_font_family(c)) or not math_text(c).isalpha():
                continue
            dots = chars[i - 3 : i]
            if (
                all(
                    ch.get_text() == "."
                    and _font_family(ch) == main
                    and 0.87 * c.size < ch.size < 1.12 * c.size
                    and 0.52 * c.size < _char_baseline(ch) - _char_baseline(c) < c.size
                    for ch in dots
                )
                and abs(c.x0 - dots[0].x0) < 0.2 * c.size
                and abs(c.x1 - dots[-1].x1) < 0.25 * c.size
                and all(
                    abs(a.x1 - b.x0) < 0.08 * c.size for a, b in zip(dots, dots[1:])
                )
            ):
                marks.update(map(id, dots))

        def eligible(ch):
            return (bool(family.match(_font_family(ch))) or id(ch) in marks) and abs(
                ch.matrix[1]
            ) + abs(ch.matrix[2]) < 0.01

        for ok, stream in groupby(chars, eligible):
            if not ok:
                continue
            for row in _split_layer_rows(list(stream)):
                if not 2 <= len(row) <= 144:
                    continue
                em = max(c.size for c in row)
                if em <= 0 or any(
                    getattr(c, "_pdf2zh_scan_fragment", False)
                    or not c.get_text().strip()
                    for c in row
                ):
                    continue
                raw = "".join(math_text(c) for c in row)
                if re.search(r"[A-Za-z]{5,}", raw) or not (
                    re.search(r"[Α-ωΩ=≡→≈∂∇∝]", raw)
                    or (
                        re.search(r"\b(?:lim|cos|sin|tan|log|exp)", raw)
                        and any(c.size < 0.84 * em for c in row)
                    )
                ):
                    continue
                ordered = sorted(row, key=lambda c: c.x0)
                if (
                    max(map(_char_baseline, row)) - min(map(_char_baseline, row))
                    > 1.55 * em
                    # Justification can stretch the blank beside an
                    # operator far more than the spacing between operands.
                    or any(
                        b.x0 - a.x1
                        > (
                            2.7
                            if math_text(a) in "=±+−≤≥∝" or math_text(b) in "=±+−≤≥∝"
                            else 0.7
                        )
                        * em
                        for a, b in zip(ordered, ordered[1:])
                    )
                ):
                    continue
                found.update(map(id, row))
    return found


def slanted_fill(points):
    """Keep the vertices of small filled, sloping parallelograms."""
    if len(points) != 4 or not all(math.isfinite(v) for p in points for v in p):
        return False
    xs, ys = zip(*points)
    if not (0.2 < max(xs) - min(xs) <= 10 and 0.2 < max(ys) - min(ys) <= 24):
        return False
    a, b, c, d = points
    return (
        all(abs(a[i] + c[i] - b[i] - d[i]) < 0.005 for i in (0, 1))
        and any(
            abs(u[0] - v[0]) > 0.08 and abs(u[1] - v[1]) > 0.08
            for u, v in ((a, b), (b, c))
        )
        and (
            any(
                abs(u[0] - v[0]) < 0.005 or abs(u[1] - v[1]) < 0.005
                for u, v in ((a, b), (b, c))
            )
            or (
                max(xs) - min(xs) < 1.8
                and max(ys) - min(ys) < 1.8
                and abs((a[0] - b[0]) * (c[0] - b[0]) + (a[1] - b[1]) * (c[1] - b[1]))
                < 0.005
            )
        )
    )


def _path_rule(marker, points):
    x0, y0 = map(min, zip(*points))
    x1, y1 = map(max, zip(*points))
    line = LTLine(0, (x0, y0), (x1, y1))
    line._pdf2zh_polygon = tuple((x - x0, y - y0) for x, y in points)
    line._pdf2zh_fraction_marker = marker
    return line


@dataclass(frozen=True, slots=True)
class LayeredRun:
    region: int
    glyphs: tuple[LTChar, ...]
    rules: tuple[LTLine, ...]
    anchor: LTChar | None = None

    @property
    def members(self):
        return frozenset(map(id, self.glyphs))


def split_region_math(chars, groups, fills):
    """Unify misplaced small indices of bounded inline expressions.

    A detector's lower edge can bisect a denominator or an operator's
    index. The other text box may supply a script, never a second
    full-size operand. Require a closed matrix element or a terminal
    integral with a uniquely positioned fraction rule.
    """
    if not groups:
        return ()
    owners = {id(c): region for region, row in groups.items() for c in row}
    found = []
    occupied = set()
    # A different face may label a mathematical comparison with a dash
    # in its text map. Copy the three original glyphs without guessing
    # the code point of the relation or rewriting it as punctuation.
    for i in range(1, len(chars) - 1):
        sign = chars[i]
        if sign.get_text() not in {"–", "−", "≠"} or id(sign) not in owners:
            continue
        a, b = chars[i - 1], chars[i + 1]
        em = sign.size
        if (
            em > 0
            and re.fullmatch("[a-zA-ZΑ-ω]", a.get_text())
            and b.get_text() == "0"
            and _font_family(sign) not in {_font_family(a), _font_family(b)}
            and re.search("Math|Symbol|Pi|SY", _font_family(sign), re.I)
            and all(
                owners.get(id(t)) == owners[id(sign)]
                and id(t) not in occupied
                and abs(t.size - em) < 0.12 * em
                and abs(_char_baseline(t) - _char_baseline(sign)) < 0.15 * em
                and abs(t.matrix[1]) + abs(t.matrix[2]) < 0.01
                for t in (a, sign, b)
            )
            and max(abs(a.x1 - sign.x0), abs(sign.x1 - b.x0)) < 0.2 * em
            and not _cuts_word((a, sign, b), groups[owners[id(sign)]])
        ):
            found.append(LayeredRun(owners[id(sign)], (a, sign, b), (), a))
            occupied.update(map(id, (a, sign, b)))
    if len(groups) < 2:
        return tuple(found)
    for pos, c in enumerate(chars):
        if id(c) not in owners or id(c) in occupied or c.size <= 0:
            continue
        op = math_text(c)
        if op not in {"∑", "∫"}:
            continue
        is_sum = op == "∑"
        if not is_sum and (not pos or math_text(chars[pos - 1]) != ":"):
            continue
        em = c.size
        region = owners[id(c)]
        y = _char_baseline(c) - 0.75 * em
        run = [c]
        for b in chars[pos + 1 : pos + 77]:
            if (
                id(b) not in owners
                or not b.get_text().strip()
                or b.x0 < c.x0 - 0.12 * em
                or b.x0 - run[-1].x1 > 0.8 * em
                or abs(_char_baseline(b) - y) > 0.82 * em
                or not 0.40 * em < b.size < 1.22 * em
                or (owners[id(b)] != region and b.size >= 0.84 * em)
            ):
                break
            run.append(b)
            if math_text(b) == ("⟩" if is_sum else "."):
                break
        if len(run) < 12 or all(owners[id(ch)] == region for ch in run):
            continue
        text = "".join(math_text(ch) for ch in run)
        if re.search(
            "[a-zA-Z]{5,}", "".join(math_text(ch) for ch in run if ch.size >= 0.85 * em)
        ) or any(
            id(ch) in occupied
            or abs(ch.matrix[1]) + abs(ch.matrix[2]) > 0.01
            or getattr(ch, "_pdf2zh_scan_fragment", False)
            for ch in run
        ):
            continue
        if is_sum:
            if not (
                text.endswith("⟩") and text.count("⟨") == 1 and text.count("|") >= 2
            ):
                continue
        elif not (
            text.endswith(".")
            and "=" in text
            and text.count("(") >= 2
            and text.count("(") == text.count(")")
        ):
            continue
        # Do not detach other artwork or move a competing bar. For
        # an integral require both operands and the precise rule edges.
        nearby = [
            line
            for line in _rules((), fills)
            if c.x0 <= line.x0 < line.x1 <= run[-1].x1 and abs(line.y0 - y) < 0.9 * em
        ]
        if is_sum and nearby:
            continue
        if not is_sum:
            if len(nearby) != 1:
                continue
            bar = nearby[0]
            if not (abs(bar.x0 - c.x1) < 0.32 * em and 0 < bar.linewidth < 0.12 * em):
                continue
            operands = [ch for ch in run if bar.x0 < (ch.x0 + ch.x1) / 2 < bar.x1]
            if not (
                len(operands) >= 2
                and max(ch.size for ch in operands) < 0.85 * em
                and min(_char_baseline(ch) for ch in operands) < bar.y0 - 0.12 * em
                and max(_char_baseline(ch) for ch in operands) > bar.y0 + 0.06 * em
                and abs(min(ch.x0 for ch in operands) - bar.x0) < 0.19 * em
                and abs(max(ch.x1 for ch in operands) - bar.x1) < 0.19 * em
            ):
                continue
            run.pop()  # sentence punctuation is prose
        anchor = next(
            (
                t
                for t in run
                if 0.87 * em < t.size < 1.13 * em
                and abs(_char_baseline(t) - y) < 0.16 * em
            ),
            None,
        )
        if anchor is not None:
            found.append(LayeredRun(region, tuple(run), tuple(nearby), anchor))
            occupied.update(map(id, run))
    return tuple(found)


def piecewise_relations(groups, lines, fills=()):
    """Bind both branches of an inline cases expression before fraction layout.

    The two condition labels must start in the same column, on opposite
    sides of a relation baseline. A large delimiter can have a misleading
    character code in an extension font. Keep its actual source glyph.
    """
    found = []
    for region, chars in groups.items():
        if not any(c.get_text() == "=" for c in chars):
            continue
        visible = [c for c in chars if c.get_text().strip()]
        for j, brace in enumerate(visible):
            if not (
                j >= 2
                and visible[j - 1].get_text() == "="
                and (
                    brace.get_text() in {"{", "⎨"}
                    or re.search(r"(?:MTEX|CMEX|MathExt)", str(brace.fontname), re.I)
                )
            ):
                continue
            eq = visible[j - 1]
            em, y = eq.size, _char_baseline(eq)
            if em <= 0 or not -0.05 * em <= brace.x0 - eq.x1 < 0.7 * em:
                continue
            # Find the left operand on the relation baseline. Stop before
            # the preceding line even if it ends with another equation.
            a = j - 1
            while a > 0:
                c = visible[a - 1]
                if not (
                    abs(_char_baseline(c) - y) < 0.55 * em
                    and -0.12 * em < visible[a].x0 - c.x1 < 0.55 * em
                    and re.fullmatch(r"[\w,()[\]′]|\(cid:\d+\)", c.get_text())
                ):
                    break
                a -= 1
            if (
                a == j - 1
                or j - a > 14
                or abs(_char_baseline(visible[a]) - y) > 0.12 * em
            ):
                continue
            tail = visible[j + 1 : j + 100]
            labels = {}
            for pos, c in enumerate(tail):
                if not (
                    eq.x1 < c.x0 < eq.x1 + 20 * em
                    and abs(_char_baseline(c) - y) < 1.85 * em
                ):
                    break
                for token in ("if", "else", "otherwise"):
                    if c.get_text() != token[0]:
                        continue
                    word = tail[pos : pos + len(token)]
                    if "".join(t.get_text() for t in word) == token and all(
                        abs(_char_baseline(t) - _char_baseline(c)) < 0.09 * em
                        and abs(t.size - em) < 0.1 * em
                        and t.fontname == c.fontname
                        and (not q or abs(t.x0 - word[q - 1].x1) < 0.15 * em)
                        for q, t in enumerate(word)
                    ):
                        labels[token] = (pos, word)
                if len(labels) == 2:
                    break
            if len(labels) != 2 or "if" not in labels:
                continue
            top, condition = labels.pop("if")
            bottom, fallback = next(iter(labels.values()))
            first, second = condition[0], fallback[0]
            if not (
                0 < top < bottom - len(condition)
                and first.fontname == second.fontname
                and abs(first.x0 - second.x0) < 0.2 * em
                and 0.32 * em < _char_baseline(first) - y < 1.34 * em
                and 0.32 * em < y - _char_baseline(second) < 1.34 * em
            ):
                continue
            branches = tail[: bottom + len(fallback)]
            lower = [
                c for c in branches[top + len(condition) : bottom] if c.x0 < first.x0
            ]
            upper = tail[:top]
            if not (
                lower
                and max(c.x1 for c in upper + lower) < first.x0 - 0.15 * em
                and abs(min(c.x0 for c in upper) - min(c.x0 for c in lower)) < 1.2 * em
                and all(_char_baseline(c) > y + 0.15 * em for c in upper)
                and min(_char_baseline(c) for c in lower) < y - 0.28 * em
                and any(
                    c.get_text() in {"=", ">", "<", "≥", "≤", "≠", "∈"}
                    and c.x0 > condition[-1].x1
                    and abs(_char_baseline(c) - _char_baseline(first)) < 0.15 * em
                    for c in branches
                )
            ):
                continue
            glyphs = tuple(visible[a : j + 1] + branches)
            if any(
                abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
                or getattr(c, "_pdf2zh_scan_fragment", False)
                for c in glyphs
            ):
                continue
            # Include nested rules. Claims on the same strokes or glyphs
            # are ambiguous and must not create duplicate paint operations.
            left = min(c.x0 for c in branches) - 0.1 * em
            right = max(c.x1 for c in branches) + 0.1 * em
            bars = tuple(
                line
                for line in _rules(lines, fills)
                if left <= line.x0 < line.x1 <= right
                and y - 1.14 * em <= line.y0 < y + 1.12 * em
                and 0 <= line.linewidth <= 0.095 * em
            )
            found.append(LayeredRun(region, glyphs, bars, visible[a]))

    def claims(run):
        return run.members | {
            ("rule", getattr(line, "_pdf2zh_fraction_marker", id(line)))
            for line in run.rules
        }

    counts = Counter(key for run in found for key in claims(run))
    return tuple(run for run in found if all(counts[key] == 1 for key in claims(run)))


def _radicand_row(chars):
    """Ignore verified overprinted derivative marks only for word detection.

    The original mark remains part of the radicand. A dot in a gap, a
    second mark on a single operand or a displaced letter is ambiguous.
    """
    if _math_row(chars):
        return True
    marks = [c for c in chars if math_text(c) in {"˙", "̇", "¨"}]
    if not marks:
        return False
    claimed = set()
    for mark in marks:
        center = (mark.x0 + mark.x1) / 2
        matches = [
            c
            for c in chars
            if c is not mark
            and math_text(c).isalpha()
            and c.x0 < center < c.x1
            and abs(c.size - mark.size) < 0.15 * c.size
            and -0.08 * c.size
            <= _char_baseline(mark) - _char_baseline(c)
            < 0.4 * c.size
        ]
        if len(matches) != 1 or id(matches[0]) in claimed:
            return False
        claimed.add(id(matches[0]))
    return _math_row([c for c in chars if c not in marks])


def polygon_radicals(groups, fills, polygons, excluded):
    """Bind the three strokes of a check-shaped radical and its top bar.

    These four independent paths have no font or Unicode representation.
    Require the short rising tip, descending leg, long rising leg, and
    roof to meet at the joints of one radical enclosing real operands.
    """
    if not polygons or not fills:
        return ()
    parts = {}
    for marker, path in polygons:
        if not slanted_fill(path):
            continue
        left, right = min(path), max(path)
        bottom, top = min(y for _, y in path), max(y for _, y in path)
        parts[marker] = (left[0], bottom, right[0], top, right[1] > left[1])
    if len(parts) < 3:
        return ()
    # Bound the join work even on a page with dense vector plots.
    by_end = defaultdict(list)
    for i, (x0, y0, x1, y1, up) in parts.items():
        by_end[round(x1), round(y1)].append(i)

    def near(x, y):
        for u in range(round(x) - 1, round(x) + 2):
            for v in range(round(y) - 1, round(y) + 2):
                yield from by_end[u, v]

    paths = dict(polygons)
    proposals, occupied = [], Counter()
    for marker, (a, b, c, d) in fills:
        for high in near(a, d):
            x, y, right, top, up = parts[high]
            em = top - y
            if not (
                up
                and 4 <= em <= 22
                and 0.16 * em < right - x < 0.5 * em
                and abs(d - top) < 0.02 * em
                and 0 <= right - a < 0.12 * em
                and 0.01 * em < d - b < 0.11 * em
                and 0.3 * em < c - a < 7 * em
            ):
                continue
            low = [
                i
                for i, (l, base, r, h, rising) in parts.items()
                if not rising
                and abs(base - y) < 0.02 * em
                and 0 <= r - x < 0.12 * em
                and 0.19 * em < h - y < 0.62 * em
            ]
            if len(low) != 1:
                continue
            leg = low[0]
            l, _, _, h, _ = parts[leg]
            tips = [
                i
                for i in near(l, h)
                for p, q, end, peak, rising in [parts[i]]
                if rising
                and abs(peak - h) < 0.02 * em
                and abs(end - l) < 0.05 * em
                and 0.05 * em < end - p < 0.32 * em
                and 0.03 * em < peak - q < 0.3 * em
            ]
            if len(tips) != 1:
                continue
            covered = [
                (region, ch)
                for region, group in groups.items()
                for ch in group
                if a < (ch.x0 + ch.x1) / 2 < c
                and y - 0.28 * em < _char_baseline(ch) < d - 0.25 * em
                and ch.get_text().strip()
            ]
            chars = tuple(ch for _, ch in covered)
            if (
                not chars
                or len({region for region, _ in covered}) != 1
                or not (
                    (
                        _radicand_row(chars)
                        and abs(max(ch.x1 for ch in chars) - c) <= 0.19 * em
                    )
                    or _complete_operator(
                        sorted(chars, key=lambda ch: ch.x0),
                        groups[covered[0][0]],
                        em,
                        a,
                        c,
                        # The four matched paths establish both ends,
                        # including side bearings on the typeset word.
                        margin=0.32,
                    )
                )
                or not any(ch.get_text().isalnum() for ch in chars)
                or abs(min(ch.x0 for ch in chars) - a) > 0.19 * em
                or max(ch.x1 for ch in chars) - c > 0.19 * em
                or any(
                    id(ch) in excluded
                    or not 0.44 * em <= ch.size <= 1.32 * em
                    or abs(ch.matrix[1]) + abs(ch.matrix[2]) > 0.01
                    for ch in chars
                )
            ):
                continue
            members = [tips[0], leg, high, marker]
            paths[marker] = ((a, b), (a, d), (c, d), (c, b))
            rules = tuple(_path_rule(i, paths[i]) for i in members)
            run = LayeredRun(covered[0][0], chars, rules)
            claims = set(members) | run.members
            occupied.update(claims)
            proposals.append((run, claims))
    return tuple(
        run for run, claims in proposals if all(occupied[i] == 1 for i in claims)
    )


def _complete_operator(body, neighbours, em, left, right, *, margin=0.10):
    """Require one contiguous operator and a roof that covers it exactly."""
    if not 2 <= len(body) <= 15 or right - left > 8 * em:
        return False
    end = body[-1]
    return bool(
        re.fullmatch(r"[A-Za-zΑ-ω][A-Za-zΑ-ω0-9]+", "".join(math_text(c) for c in body))
        and abs(body[0].x0 - left) <= margin * em
        and abs(end.x1 - right) <= max(margin, 0.12) * em
        and all(abs(a.x1 - b.x0) <= 0.13 * em for a, b in zip(body, body[1:]))
        and all(
            abs(_char_baseline(c) - _char_baseline(body[0])) <= 0.08 * em
            and abs(c.size - em) <= 0.16 * em
            for c in body
        )
        and not any(
            abs(c.x0 - end.x1) < 0.05 * em
            and c.get_text().isalnum()
            and c.fontname == end.fontname
            and abs(_char_baseline(c) - _char_baseline(end)) < 0.04 * em
            for c in neighbours
        )
    )


def paired_script_ids(chars, classes, kinds):
    """Keep textual upper/lower indices on an otherwise fixed variable.

    A matching pair of short, reduced rows must start to the right of
    the same large symbol. Neither row can be a normal sentence.
    """
    members = defaultdict(list)
    for c in chars:
        key = classes.get(id(c))
        if kinds.get(key) in {"table_cell", "formula_annotation"}:
            members[key].append(c)
    if not members:
        return set()
    fixed = set()
    for group in members.values():
        if not 3 <= len(group) <= 18 or not all(
            re.fullmatch("[a-zA-Z ]", c.get_text()) for c in group
        ):
            continue
        first = min(group, key=lambda c: c.x0)
        em, y = first.size, _char_baseline(first)
        if em <= 0 or any(
            abs(_char_baseline(c) - y) > 0.1 * em or abs(c.size - em) > 0.09 * em
            for c in group
        ):
            continue
        possible = [
            c
            for c in chars
            if 1.24 * em < c.size < 1.84 * em
            and -0.13 * em <= first.x0 - c.x1 <= 1.92 * em
            and 0.16 * em < abs(_char_baseline(c) - y) < 0.8 * em
            and re.fullmatch(r"[A-Za-zΑ-ω]", math_text(c))
            and (
                not c.get_text().isascii()
                or re.search(r"\.I(?:\+|$)|Italic|Math|CMMI", str(c.fontname))
            )
            and (
                classes.get(id(c)) is None
                or kinds.get(classes.get(id(c))) == "table_cell"
            )
        ]
        if len(possible) != 1:
            continue
        base = possible[0]
        mid = _char_baseline(base)
        other = sorted(
            (
                c
                for c in chars
                if base.x1 - 0.12 * em < c.x0 < base.x1 + 5 * em
                and abs(c.size - em) < 0.09 * em
                and 0.16 * em < abs(_char_baseline(c) - mid) < 0.8 * em
                and (_char_baseline(c) - mid) * (y - mid) < 0
                and c.get_text().isascii()
                and c.get_text().isalpha()
            ),
            key=lambda c: c.x0,
        )
        # Do not convert normal words from a neighbouring labelled
        # paragraph, or rotated table headings, into stationary indices.
        if any(
            abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
            or getattr(c, "_pdf2zh_scan_fragment", False)
            for c in (*group, base, *other)
        ) or any(
            id(c) in classes
            and kinds.get(classes[id(c)]) not in {"table_cell", "formula_annotation"}
            for c in other
        ):
            continue
        if (
            len(other) >= 3
            and abs(other[0].x0 - base.x1) < 0.38 * em
            and all(
                abs(_char_baseline(c) - _char_baseline(other[0])) < 0.1 * em
                for c in other
            )
            and max(c.x1 for c in group) <= other[-1].x1 + 1.6 * em
        ):
            same_cell = members.get(classes.get(id(base)), ())
            siblings = {id(base), *map(id, other)}
            if not same_cell or all(id(c) in siblings for c in same_cell):
                fixed.update(map(id, group))
                fixed.update(siblings)
    return fixed


def named_subscripts(groups, excluded):
    """Bind a word-sized lower index to an italic variable before a relation."""
    matches = []
    for region, chars in groups.items():
        for i, base in enumerate(chars[:-4]):
            em = base.size
            if (
                em <= 0
                or id(base) in excluded
                or not re.fullmatch("[A-Za-zΑ-ω]", math_text(base))
                or not re.search(
                    r"(?:CMMI|Italic|Oblique|\.I$|Math)", _font_family(base), re.I
                )
            ):
                continue
            sub = []
            for c in chars[i + 1 : i + 20]:
                prev = sub[-1] if sub else base
                if (
                    id(c) in excluded
                    or not 0.50 * em < c.size < 0.82 * em
                    or not 0.13 * em
                    < _char_baseline(base) - _char_baseline(c)
                    < 0.45 * em
                    or not -0.11 * em < c.x0 - prev.x1 < 0.14 * em
                    or not re.fullmatch("[a-zA-Z]", c.get_text())
                    or (
                        sub
                        and (
                            c.fontname != prev.fontname
                            or abs(_char_baseline(c) - _char_baseline(prev)) > 0.06 * em
                        )
                    )
                ):
                    break
                sub.append(c)
            if not 3 <= len(sub) <= 16 or i + len(sub) + 1 >= len(chars):
                continue
            following = chars[i + len(sub) + 1]
            if (
                math_text(following) not in {"=", "∝", "≈", "≡", "<", ">"}
                or not 0.85 * em < following.size < 1.15 * em
                or abs(_char_baseline(following) - _char_baseline(base)) > 0.16 * em
                or not -0.08 * em < following.x0 - sub[-1].x1 < 0.65 * em
                or any(
                    abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
                    for c in (base, *sub, following)
                )
            ):
                continue
            matches.append(LayeredRun(region, (base, *sub), (), base))
    return tuple(matches)


def named_radicals(groups, excluded):
    """Keep a named operator with the matching glyph roof and root.

    Typesetters may clip the raised root into a different detector box.
    Only the operands supply the reading baseline and paragraph membership.
    Never infer mathematical meaning from the Latin spelling alone.
    """
    roots, bars = [], []
    for group in groups.values():
        for c in group:
            if id(c) in excluded or c.size <= 0:
                continue
            token = math_text(c)
            if token == "√":
                roots.append(c)
            elif token == "‾":
                bars.append(c)
    if not roots or len(bars) < 2:
        return ()
    matches, claimed = [], Counter()
    chars = [
        (r, c) for r, group in groups.items() for c in group if c.get_text().strip()
    ]
    for root in roots:
        em, y = root.size, _char_baseline(root)
        left = right = root.x1
        roof = []
        for bar in sorted(bars, key=lambda c: c.x0):
            if (
                # The last tile may overlap its neighbour so that the
                # roof ends exactly on the operand's right edge.
                -min(0.19 * em, 0.90 * (bar.x1 - bar.x0)) < bar.x0 - right < 0.045 * em
                and (roof or abs(bar.x0 - left) < 0.045 * em)
                and abs(_char_baseline(bar) - y) < 0.06 * em
                and abs(bar.size - em) < 0.12 * em
                and bar.x1 > right
            ):
                roof.append(bar)
                right = bar.x1
        if len(roof) < 2 or right - left > 8 * em:
            continue
        row = sorted(
            (
                (region, c)
                for region, c in chars
                if left < (c.x0 + c.x1) / 2 < right
                and 0.3 * em < y - _char_baseline(c) < 1.45 * em
            ),
            key=lambda pair: pair[1].x0,
        )
        if not 2 <= len(row) <= 15 or len({r for r, _ in row}) != 1:
            continue
        body = [c for _, c in row]
        if not (
            _complete_operator(body, (c for _, c in chars), em, left, right)
            or (
                _math_row_signed_product(body, em, left, right)
                and not _cuts_word(body, groups[row[0][0]])
            )
        ) or any(
            id(c) in excluded or abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
            for c in (root, *roof, *body)
        ):
            continue
        run = LayeredRun(row[0][0], (root, *roof, *body), (), body[0])
        matches.append(run)
        claimed.update(run.members)
    return tuple(run for run in matches if all(claimed[i] == 1 for i in run.members))


def _math_row_signed_product(body, em, left, right):
    """An unbroken signed product with optional trailing lowered index."""
    if not (
        len(body) >= 2
        and math_text(body[0]) in {"−", "+", "-"}
        and all(math_text(c).isalnum() for c in body[1:])
        and abs(body[0].x0 - left) < 0.12 * em
        and abs(body[-1].x1 - right) < 0.14 * em
        and all(abs(a.x1 - b.x0) < 0.14 * em for a, b in pairwise(body))
    ):
        return False
    baseline = _char_baseline(body[0])
    return all(
        (
            0.84 * em <= c.size <= 1.16 * em
            and abs(_char_baseline(c) - baseline) < 0.12 * em
        )
        or (
            c is body[-1]
            and len(body) >= 3
            and 0.45 * em < c.size < 0.81 * em
            and 0.1 * em < baseline - _char_baseline(c) < 0.46 * em
        )
        for c in body
    )


def vector_radicals(groups, lines, excluded):
    """Use a vector roof to bind the radical, operands and offset scripts.

    The extension glyph can have an unencoded CID. Its advance must meet
    the stroke at the raised baseline and the operands must span the roof.
    Preserve source paint order. Never absorb a neighbouring row or share
    an operand with another construct.
    """
    roofs = [
        rule
        for rule in _rules(lines, ())
        if 2 <= rule.x1 - rule.x0 <= 120 and 0 <= rule.linewidth <= 1.5
    ]
    if not roofs:
        return ()
    result, claims = [], Counter()
    for region, chars in groups.items():
        for root in chars:
            if (
                id(root) in excluded
                or root.size <= 0
                or not (
                    math_text(root) == "√"
                    or (
                        re.match(
                            r"(?:MTEX|CMEX|LucidaMath-Extension)", _font_family(root)
                        )
                        and re.fullmatch(r"\(cid:\d+\)", root.get_text())
                    )
                )
            ):
                continue
            em = root.size
            for rule in roofs:
                if (
                    abs(rule.x0 - root.x1) > 0.08 * em
                    or abs(rule.y0 - _char_baseline(root)) > 0.09 * em
                    or rule.linewidth > 0.10 * em
                ):
                    continue
                operands = [
                    c
                    for c in chars
                    if rule.x0 <= (c.x0 + c.x1) / 2 <= rule.x1
                    and 0.32 * em < rule.y0 - _char_baseline(c) < 1.84 * em
                    and c.get_text().strip()
                ]
                if (
                    not operands
                    or abs(min(c.x0 for c in operands) - rule.x0) > 0.18 * em
                    or abs(max(c.x1 for c in operands) - rule.x1) > 0.18 * em
                    or not (
                        _math_row(operands)
                        or (
                            math_text(root) == "√"
                            and _complete_operator(
                                sorted(operands, key=lambda c: c.x0),
                                chars,
                                em,
                                rule.x0,
                                rule.x1,
                            )
                        )
                    )
                ):
                    continue
                anchor = max(operands, key=lambda c: c.size)
                if not (
                    0.81 * em <= anchor.size <= 1.18 * em
                    and 0.70 * em < rule.y0 - _char_baseline(anchor) < 1.48 * em
                ):
                    continue
                glyphs = (root, *operands)
                if any(
                    id(c) in excluded
                    or abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
                    or getattr(c, "_pdf2zh_scan_fragment", False)
                    or (
                        c is not root
                        and (
                            c.size < 0.45 * em
                            or abs(_char_baseline(c) - _char_baseline(anchor))
                            > (0.16 if c.size >= 0.86 * em else 0.55) * em
                        )
                    )
                    for c in glyphs
                ):
                    continue
                run = LayeredRun(region, glyphs, (rule,), anchor)
                claims.update(run.members)
                claims[id(rule)] += 1
                result.append(run)
    return tuple(
        run
        for run in result
        if claims[id(run.rules[0])] == 1 and all(claims[i] == 1 for i in run.members)
    )


def accented_states(groups, excluded):
    """Keep the accent and both delimiters of a composite state together.

    A raised wide glyph is sometimes painted *before* the digits it
    decorates. Reading the stream linearly then exposes the indices to
    translation, or leaves the accent behind. Use the original opaque
    glyph even for an extension font without a Unicode mapping.
    """
    result = []
    for region, group in groups.items():
        for i, mark in enumerate(group):
            em = mark.size
            if (
                not i
                or em <= 0
                or mark.x1 - mark.x0 < 1.2 * em
                or not (
                    math_text(mark) in {"˜", "ˆ", "‾", "¯"}
                    or (
                        _font_family(mark).startswith(("MTEX", "CMEX", "MSBM"))
                        and re.fullmatch(r"\(cid:\d+\)", mark.get_text())
                    )
                )
            ):
                continue
            first = group[i - 1]
            start = _char_baseline(first)
            if not 0.08 * em < _char_baseline(mark) - start < 0.52 * em:
                continue
            body = []
            for c in group[i + 1 : i + 18]:
                if re.fullmatch(r"[a-zA-Z0-9,;]", math_text(c)):
                    body.append(c)
                else:
                    break
            else:
                continue
            last = c
            if not body or not re.fullmatch(
                r"(?:[a-zA-Z]|\d+)(?:[;,](?:[a-zA-Z]|\d+))+",
                "".join(math_text(c) for c in body),
            ):
                continue
            a, b = math_text(first), math_text(last)
            if not (
                (a in {"|", "∣"} and (b == "⟩" or b.startswith("(cid:")))
                or (b in {"|", "∣"} and (a == "⟨" or a.startswith("(cid:")))
            ):
                continue
            run = (first, mark, *body, last)
            visible = (first, *body, last)
            width = body[-1].x1 - body[0].x0
            if (
                abs(body[0].x0 + body[-1].x1 - mark.x0 - mark.x1) > 0.2 * em
                or not 0.56 * width < mark.x1 - mark.x0 < 1.24 * width
                or any(
                    abs(c.size - em) > 0.12 * em
                    or abs(_char_baseline(c) - start) > 0.09 * em
                    for c in visible
                )
                or any(
                    not -0.10 * em < y.x0 - x.x1 < 0.38 * em
                    for x, y in zip(visible, visible[1:])
                )
                or any(
                    id(c) in excluded
                    or abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
                    or getattr(c, "_pdf2zh_scan_fragment", False)
                    for c in run
                )
            ):
                continue
            result.append(LayeredRun(region, run, (), first))
    claims = Counter(k for r in result for k in r.members)
    return tuple(r for r in result if all(claims[k] == 1 for k in r.members))


def stacked_functions(groups, excluded):
    """Recognize an order in superscript and a text index on the same base."""
    proposals = []
    for region, group in groups.items():
        for i, base in enumerate(group):
            if i + 9 > len(group) or not re.fullmatch("[A-Za-z]", math_text(base)):
                continue
            em = base.size
            if (
                em <= 0
                or math_text(group[i + 1]) != "("
                or math_text(group[i + 3]) != ")"
            ):
                continue
            upper = group[i + 1 : i + 4]
            y = _char_baseline(base)
            if (
                not re.fullmatch("[A-Za-z0-9]", math_text(upper[1]))
                or not -0.1 * em < upper[0].x0 - base.x1 < 0.26 * em
                or any(
                    not (
                        0.49 * em < c.size < 0.82 * em
                        and 0.23 * em < _char_baseline(c) - y < 0.75 * em
                    )
                    for c in upper
                )
            ):
                continue
            lower = []
            for c in group[i + 4 : i + 15]:
                if not (
                    0.49 * em < c.size < 0.82 * em
                    and 0.1 * em < y - _char_baseline(c) < 0.55 * em
                    and re.fullmatch("[a-zA-Z]", math_text(c))
                ):
                    break
                lower.append(c)
            j = i + 4 + len(lower)
            arg = group[j : j + 3]
            if (
                len(lower) < 2
                or abs(lower[0].x0 - base.x1) > 0.16 * em
                or len(arg) != 3
                or not re.fullmatch(r"\([a-zA-Z]\)", "".join(math_text(c) for c in arg))
                or abs(arg[0].x0 - max(upper[-1].x1, lower[-1].x1)) > 0.22 * em
                or any(
                    abs(c.size - em) > 0.09 * em
                    or abs(_char_baseline(c) - y) > 0.1 * em
                    for c in arg
                )
                or any(
                    abs(a.x1 - b.x0) > 0.18 * em
                    for line in (upper, lower, arg)
                    for a, b in zip(line, line[1:])
                )
            ):
                continue
            glyphs = tuple(group[i : j + 3])
            if all(
                id(c) not in excluded
                and abs(c.matrix[1]) + abs(c.matrix[2]) < 0.01
                and not getattr(c, "_pdf2zh_scan_fragment", False)
                for c in glyphs
            ):
                proposals.append(LayeredRun(region, glyphs, (), base))
    claims = Counter(k for r in proposals for k in r.members)
    return tuple(r for r in proposals if all(claims[k] == 1 for k in r.members))


def layered_braced_relations(groups, excluded, divisions=()):
    """Recover braced math painted by face, including a wrapped second row.

    The first set delimiter may follow several operands in stream order.
    Keep one carrier per baseline so a continuation can still wrap. Require
    a compact mathematical run, two actual delimiters and a reverse jump.
    """
    result = []
    used = set(excluded)
    for region, group in groups.items():
        ends = [i for i, c in enumerate(group) if math_text(c) in ("{", "}")]
        for i, j in zip(ends, ends[1:]):
            opening, closing = group[i], group[j]
            em = opening.size
            if (
                math_text(opening) != "{"
                or math_text(closing) != "}"
                or j - i > 110
                or em <= 0
                or abs(closing.size - em) > 0.12 * em
            ):
                continue
            y, z = _char_baseline(opening), _char_baseline(closing)
            wrapped = 0.92 * em <= y - z <= 1.9 * em
            if not wrapped and abs(y - z) > 0.08 * em:
                continue
            start, stop = i, j + 1
            # An entire set of operands can precede the equality sign
            # and opening brace. Its leading relation shares their row.
            relation = (
                group[i - 1]
                if i
                and math_text(group[i - 1]) in ("=", "∈", "≈")
                and abs(_char_baseline(group[i - 1]) - y) <= 0.10 * em
                and -0.08 * em < opening.x0 - group[i - 1].x1 < 0.45 * em
                else None
            )
            if relation is not None:
                start -= 1
            while start and start > i - 40:
                c = group[start - 1]
                if (
                    abs(_char_baseline(c) - y) > 0.48 * em
                    or c.x0 < opening.x1 - 0.12 * em
                    or (not wrapped and c.x1 > closing.x0 + 0.12 * em)
                ):
                    break
                start -= 1
            while stop < min(len(group), j + 16):
                c = group[stop]
                if (
                    abs(_char_baseline(c) - z) > 0.48 * em
                    or c.x1 > closing.x0 + 0.12 * em
                    or (not wrapped and c.x0 < opening.x1 - 0.12 * em)
                ):
                    break
                stop += 1
            members = group[start:stop]
            if len(members) < 5 or any(
                id(c) in used
                or abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
                or not 0.48 * em <= c.size <= 1.14 * em
                or min(abs(_char_baseline(c) - base) for base in (y, z))
                > (0.14 if c.size > 0.86 * em else 0.46) * em
                for c in members
            ):
                continue
            split = next(
                (k for k, c in enumerate(members) if _char_baseline(c) < y - 0.5 * em),
                len(members),
            )
            if split <= i - start or any(
                _char_baseline(c) >= y - 0.5 * em for c in members[split:]
            ):
                continue
            rows = [members[:split], members[split:]] if wrapped else [members]
            if not all(rows) or not any(
                b.x0 < a.x0 - 0.3 * em for row in rows for a, b in zip(row, row[1:])
            ):
                continue
            ordered = [tuple(sorted(row, key=lambda c: c.x0)) for row in rows]
            if (
                ordered[0][int(relation is not None)] is not opening
                or ordered[-1][-1] is not closing
            ):
                continue
            if wrapped and (
                ordered[0][0].x0 < ordered[-1][0].x0 + em
                or ordered[0][-1].x1 < ordered[-1][-1].x1 - em
            ):
                continue
            if any(
                not -0.18 * em < b.x0 - a.x1 < 0.59 * em
                for row in ordered
                for a, b in zip(row, row[1:])
            ):
                continue
            if any(
                _between_glyphs(points, row)
                for _, points in divisions
                for row in ordered
            ):
                continue
            value = "".join(
                math_text(c) for row in ordered for c in row if c.get_text().strip()
            )
            if (
                not re.fullmatch(
                    r"[=∈≈]?\{[A-Za-z0-9Α-ω±+−=≈<>≤≥,∣|⟩⟨↑↓./×∂∑∞⋅∈∝\-]+\}", value
                )
                or re.search(r"[A-Za-z]{3,}", value)
                or not re.search(r"[=≈≤≥∈∝]", value)
                or not re.search(r"[0-9Α-ω∣|]", value)
                or value.count("∣") + value.count("|")
                != value.count("⟩") + value.count("⟨")
            ):
                continue
            for row in ordered:
                run = LayeredRun(region, row, (), max(row, key=lambda c: c.size))
                result.append(run)
                used.update(run.members)
    return tuple(result)


def _state_bars(row, bars):
    """Match a vector stroke to each bra and ket in one layered expression."""
    angles = [c for c in row if math_text(c) in {"⟨", "⟩"}]
    if not angles:
        return ()
    em = angles[0].size
    y = _char_baseline(angles[0])
    if em <= 0 or any(
        abs(_char_baseline(c) - y) > (0.64 if c.size < 0.86 * em else 0.2) * em
        or not 0.4 * em < c.size < 1.42 * em
        or abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
        or getattr(c, "_pdf2zh_scan_fragment", False)
        for c in row
    ):
        return ()
    main = [c for c in row if c.size > 0.86 * em]
    surface = "".join(math_text(c) for c in main)
    if not (
        ("{" in surface and "}" in surface and "⟩" in surface)
        or ("⟨" in surface and "⟩" in surface and "=" in surface)
    ):
        return ()
    if re.search("[a-zA-Z]{4,}", surface) or any(
        b.x0 - a.x1 > 0.68 * em for a, b in pairwise(row)
    ):
        return ()
    rules = []
    for marker, (x0, y0, x1, y1) in bars:
        if not (
            row[0].x0 - 0.25 * em <= x0 < row[-1].x1 + 0.36 * em
            and 0.018 * em < x1 - x0 < 0.15 * em
            and 0.74 * em < y1 - y0 < 1.18 * em
            and -0.07 * em < y - y0 < 0.4 * em
        ):
            continue
        matches = []
        for c in angles:
            a, b = (x1, c.x0) if math_text(c) == "⟩" else (c.x1, x0)
            if not 0.16 * em < b - a < 1.55 * em:
                continue
            body = [t for t in main if a < (t.x0 + t.x1) / 2 < b]
            if (
                len(body) == 1
                and math_text(body[0]).isalnum()
                and abs(body[0].x0 - a) < 0.26 * em
                and abs(body[0].x1 - b) < 0.26 * em
            ):
                matches.append(c)
        if len(matches) != 1:
            return ()
        angles.remove(matches[0])
        mid = (x0 + x1) / 2
        line = LTLine(x1 - x0, (mid, y0), (mid, y1))
        line._pdf2zh_fraction_marker = marker
        line._pdf2zh_state_left = x0
        rules.append(line)
    return () if angles else tuple(rules)


def layered_state_groups(groups, bars, excluded):
    """Keep source paths, braces, state labels and indices in one object.

    Some editors draw the braces of a set or the angles of a matrix
    element only after painting all operands. Multiple owners of a
    single vertical stroke invalidate the whole proposed group.
    """
    if not bars:
        return ()
    proposed = []
    owners = Counter()
    for region, chars in groups.items():
        if not any(c.get_text() in {"⟩", "⟨"} for c in chars):
            continue
        for visible, chunk in groupby(chars, lambda c: bool(c.get_text().strip())):
            if not visible:
                continue
            row = list(chunk)
            if not 4 <= len(row) <= 84 or any(id(c) in excluded for c in row):
                continue
            if not any(b.x0 < a.x0 - 0.15 * a.size for a, b in pairwise(row)):
                continue
            ordered = sorted(row, key=lambda c: c.x0)
            while ordered and math_text(ordered[-1]) in {".", ",", ";", ":"}:
                ordered.pop()
            rules = _state_bars(ordered, bars)
            if rules:
                proposed.append(LayeredRun(region, tuple(ordered), rules, ordered[0]))
                owners.update(line._pdf2zh_fraction_marker for line in rules)
    return tuple(
        run
        for run in proposed
        if all(owners[line._pdf2zh_fraction_marker] == 1 for line in run.rules)
    )


def layered_kets(groups, excluded):
    """Pair both sides of a ket with the glyphs physically between them.

    Some compositors write delimiters last. Tall variants draw the left
    stroke twice, at two heights, and raise the origin of the right angle.
    Match full-size operands on their own baseline. No guessed delimiters
    or synthesized text are allowed.
    """
    proposals = []
    claims = Counter()
    for region, group in groups.items():
        bars = [c for c in group if math_text(c) in ("|", "∣") and c.size > 0]
        if not bars:
            continue
        for end in group:
            if math_text(end) == "⟨" and end.size > 0:
                # A bra may have been emitted after its contents, just
                # like the ket on the other side of a matrix element.
                em = end.size
                close = min(
                    (
                        c
                        for c in bars
                        if end.x1 < c.x0 < end.x1 + 1.5 * em
                        and abs(c.size - em) < 0.1 * em
                        and abs(_char_baseline(c) - _char_baseline(end)) < 0.1 * em
                    ),
                    key=lambda c: c.x0,
                    default=None,
                )
                if close:
                    mid = [
                        c
                        for c in group
                        if c.get_text().strip()
                        and end.x1 < (c.x0 + c.x1) / 2 < close.x0
                        and abs(_char_baseline(c) - _char_baseline(end)) < 0.5 * em
                    ]
                    if (
                        len(mid) == 1
                        and re.fullmatch(r"\w", math_text(mid[0]))
                        and abs(mid[0].size - em) < 0.1 * em
                        and abs(mid[0].x0 - end.x1) < 0.12 * em
                        and abs(mid[0].x1 - close.x0) < 0.12 * em
                        and all(
                            id(c) not in excluded
                            and abs(c.matrix[1]) + abs(c.matrix[2]) < 0.01
                            for c in (end, *mid, close)
                        )
                    ):
                        bra = LayeredRun(region, (end, *mid, close), (), mid[0])
                        claims.update(bra.members)
                        proposals.append(bra)
            if math_text(end) != "⟩" or end.size <= 0:
                continue
            em = end.size
            aligned = [
                b
                for b in bars
                if 0.12 * em < end.x0 - b.x1 < 4.5 * em
                and abs(b.size - em) < 0.1 * em
                and abs(_char_baseline(b) - _char_baseline(end)) < 0.1 * em
            ]
            if not aligned:
                continue
            left = max(aligned, key=lambda b: b.x0)
            extra = [
                c
                for c in bars
                if c is not left
                and abs(c.x0 - left.x0) < 0.04 * em
                and 0.38 * em < _char_baseline(left) - _char_baseline(c) < 0.78 * em
                and c.fontname == left.fontname
                and abs(c.size - em) < 0.05 * em
            ]
            if len(extra) > 1:
                continue
            baseline = _char_baseline(left)
            body = sorted(
                (
                    c
                    for c in group
                    if left.x1 - 0.10 * em < (c.x0 + c.x1) / 2 < end.x0 + 0.04 * em
                    and c.get_text().strip()
                    and (
                        (0.56 * em < baseline - _char_baseline(c) < 0.98 * em)
                        if extra
                        else abs(baseline - _char_baseline(c)) < 0.17 * em
                    )
                ),
                key=lambda c: c.x0,
            )
            if (
                not body
                or len(body) > 12
                or any(abs(c.size - em) > 0.14 * em for c in body)
            ):
                continue
            value = "".join(math_text(c) for c in body)
            if not re.fullmatch(
                r"(?:[01]{2,8}|[a-zA-ZΑ-ω0-9↑↓±+−-](?:,[a-zA-ZΑ-ω0-9↑↓]+(?:[+−-]\d+)?)?)",
                value,
            ):
                continue
            sub = [
                c
                for chars in groups.values()
                for c in chars
                if 0.53 * em <= c.size <= 0.81 * em
                and (math_text(c).isdigit() or math_text(c) in ("−", "-", "+", "±"))
                and body[-1].x1 - 0.05 * em <= c.x0
                and c.x1 <= end.x0 + 0.04 * em
                and 0.12 * em < _char_baseline(body[-1]) - _char_baseline(c) < 0.46 * em
            ]
            if len(sub) > 1:
                continue
            body += sub
            shapes = [left, *extra, *body, end]
            if any(
                id(c) in excluded or abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
                for c in shapes
            ) or any(
                not -0.14 * em <= b.x0 - a.x1 <= 0.45 * em
                for a, b in zip([left, *body], [*body, end])
            ):
                continue
            # Do not claim a second layer of unaccounted-for indices.
            ids = {id(c) for c in shapes}
            if any(
                id(c) not in ids
                and c.get_text().strip()
                and left.x1 < (c.x0 + c.x1) / 2 < end.x0
                and abs(_char_baseline(c) - _char_baseline(body[0])) < 0.62 * em
                for c in group
            ):
                continue
            proposals.append(LayeredRun(region, tuple(shapes), (), body[0]))
            claims.update(ids)
    return tuple(p for p in proposals if all(claims[i] == 1 for i in p.members))


def integral_script_regions(groups):
    """Recover a lower limit assigned to the adjacent line's detection.

    Require one upper limit of the same size and a unique lower digit
    immediately below it. Never borrow from an ordinary row of numbers.
    """
    anchors = [
        (region, c)
        for region, row in groups.items()
        for c in row
        if c.get_text() == "∫"
    ]
    if not anchors or len(anchors) > 80:
        return {}
    proposals = defaultdict(list)
    for region, sign in anchors:
        em, y = sign.size, _char_baseline(sign)
        if em <= 0 or abs(sign.matrix[1]) + abs(sign.matrix[2]) > 0.01:
            continue
        upper = [
            c
            for c in groups[region]
            if 0.4 * em < c.size < 0.78 * em
            and math_text(c).isalnum()
            and abs(c.x0 - sign.x1) < 0.36 * em
            and 0.45 * em < _char_baseline(c) - y < 0.91 * em
        ]
        if (
            len(upper) != 1
            or abs(upper[0].matrix[1]) + abs(upper[0].matrix[2]) > 0.01
            or getattr(upper[0], "_pdf2zh_scan_fragment", False)
            or getattr(sign, "_pdf2zh_scan_fragment", False)
        ):
            continue
        lower = [
            (r, c)
            for r, row in groups.items()
            for c in row
            if c.get_text().isdigit()
            and abs(c.size - upper[0].size) < 0.09 * em
            and abs(c.x0 - upper[0].x0) < 0.17 * em
            and 0.17 * em < y - _char_baseline(c) < 0.58 * em
        ]
        if len(lower) != 1 or lower[0][0] == region:
            continue
        rid, digit = lower[0]
        if (
            abs(digit.matrix[1]) + abs(digit.matrix[2]) > 0.01
            or getattr(digit, "_pdf2zh_scan_fragment", False)
            or any(
                c is not digit
                and c.get_text().strip()
                and abs(_char_baseline(c) - _char_baseline(digit)) < 0.12 * em
                and max(c.x0 - digit.x1, digit.x0 - c.x1) < 0.52 * em
                for c in groups[rid]
            )
        ):
            continue
        proposals[id(digit)].append(region)
    return {i: owners[0] for i, owners in proposals.items() if len(owners) == 1}


def denominator_script_regions(groups, fills):
    """Identify a small trailing index assigned to the following text box.

    Require a real fraction rule, a nearby base on the denominator side,
    a numerator in that base's region and no competing base. Merely small
    isolated text, including citations beside an equation, stays untouched.
    """
    integrals = integral_script_regions(groups)
    if not fills:
        return integrals
    fixes = {key: {owner} for key, owner in integrals.items()}
    candidates = defaultdict(list)
    for region, group in groups.items():
        for c in group:
            if (
                c.size > 0
                and c.get_text().strip()
                and max(abs(c.matrix[1]), abs(c.matrix[2])) < 0.01
            ):
                candidates[math.floor(c.x0 / 24)].append((region, c))
    for _, (x0, y0, x1, y1) in fills:
        if not 2 < x1 - x0 < 42 or not 0 < y1 - y0 < 1.1:
            continue
        y = (y0 + y1) / 2
        near = [
            (r, c)
            for j in range(math.floor((x0 - 0.3) / 24), math.floor(x1 / 24) + 1)
            for r, c in candidates[j]
            if x0 - 0.3 <= c.x0 < x1
            and c.x1 <= x1 + 0.3
            and abs(_char_baseline(c) - y) < 2.2 * c.size
        ]
        for rid, small in near:
            if not (
                math_text(small).isalnum()
                and abs(small.x1 - x1) < 0.2 * small.size
                and 0.85 * small.size < y - _char_baseline(small) < 2.1 * small.size
            ):
                continue
            bases = [
                r
                for r, base in near
                if r != rid
                and _font_family(base) == _font_family(small)
                and 0.55 * base.size < small.size < 0.83 * base.size
                and abs(base.x1 - small.x0) < 0.13 * base.size
                and 0.1 * base.size
                < _char_baseline(base) - _char_baseline(small)
                < 0.45 * base.size
                and any(
                    a == r and 0 < _char_baseline(b) - y < 0.65 * base.size
                    for a, b in near
                )
            ]
            if len(bases) == 1:
                fixes.setdefault(id(small), set()).update(bases)
    return {i: next(iter(s)) for i, s in fixes.items() if len(s) == 1}


def _layered_operator(chars):
    """Independent math terms can be drawn by face without a leading '='.

    A sum sign with indices, a ratio of indexed variables, or a function
    with a separately drawn base provide evidence beyond a font switch.
    The caller still verifies backwards paint order and compact geometry.
    """
    em = max((c.size for c in chars), default=0)
    if not em:
        return False
    main = sorted((c for c in chars if c.size > 0.88 * em), key=lambda c: c.x0)
    scripts = [c for c in chars if c.size < 0.82 * em]
    if not main or len(scripts) < 2:
        return False
    surface = "".join(math_text(c) for c in main).strip(".,;:")
    if "∑" in surface and any(c in surface for c in "+−-()"):
        return any(math_text(c).isalpha() for c in scripts)
    if re.fullmatch(r"([a-zA-ZΑ-ω]),\1", surface) and len(scripts) >= 4:
        # A pair of variables with both upper and lower indices in
        # separate drawing passes needs a common anchor.
        return all(
            any(
                0.06 * em < c.x0 - base.x0 < 1.5 * em
                and 0.16 * em
                < sign * (_char_baseline(c) - _char_baseline(base))
                < 0.67 * em
                for c in scripts
            )
            for base in main
            if math_text(base).isalpha()
            for sign in (-1, 1)
        )
    if re.fullmatch(r"[A-Za-zΑ-ωϵ]/[A-Za-zΑ-ωϵ]", surface.strip("()[]")):
        bar = next(c for c in main if math_text(c) == "/")
        return min(c.x0 for c in scripts) < bar.x0 < max(c.x0 for c in scripts)
    return bool(
        re.search(r"[+−-](?:log|ln|exp)[A-Za-zΑ-ω]", surface)
        and any(math_text(c).isdigit() for c in scripts)
        and any(math_text(c).isalpha() for c in scripts)
    )


def _ordered_layers(chars, divisions, bridges=()):
    """A different set of fonts paints one local mathematical expression.

    An independent math typesetter may use the *same* em as the paragraph
    and emit letters, digits and indices in separate passes. Geometry must
    establish a single compact row with at least one backwards jump.
    """
    if not 2 <= len(chars) <= 120:
        return ()
    em = max(c.size for c in chars)
    if em <= 0:
        return ()
    if len({_font_family(c) for c in chars}) < 2:
        return ()
    # A taller integral sign is not the text baseline. Require a full
    # row of normal-size operands plus both limits next to the large sign
    # before choosing the smaller size as the nominal em.
    ordinary = median(c.size for c in chars)
    large = [c for c in chars if c.size > 1.12 * ordinary]
    integral_limits = set()
    if (
        1.12 * ordinary < em <= 1.35 * ordinary
        and len(large) == 1
        and len(chars) >= 8
        and any(c.get_text() == "=" for c in chars)
    ):
        sign = large[0]
        limits = [
            c
            for c in chars
            if 0.4 * ordinary < c.size < 0.82 * ordinary
            and abs(c.x0 - sign.x1) < 0.42 * ordinary
        ]
        if any(
            _char_baseline(c) > _char_baseline(sign) + 0.5 * ordinary for c in limits
        ) and any(
            _char_baseline(c) < _char_baseline(sign) - 0.13 * ordinary for c in limits
        ):
            em = ordinary
            if math_text(sign) == "∫":
                integral_limits.update(map(id, limits))
    base = [c for c in chars if c.size >= 0.9 * em]
    baseline = median(_char_baseline(c) for c in base)

    def max_offset(c):
        if c.size < 0.90 * em:
            return (0.86 if id(c) in integral_limits else 0.70) * em
        if c.size > 1.12 * em:
            return 0.3 * em
        # Some formula editors draw a full-size similarity sign above
        # a variable in a separate pass. Only treat it as an accent
        # when one base is centered beneath it on a relation baseline.
        if (
            math_text(c) in {"∼", "˜", "~", "̃"}
            and 0.28 * em < _char_baseline(c) - baseline <= 0.84 * em
            and any(math_text(t) in {"=", "≈", "≤", "≥"} for t in base)
            and sum(
                math_text(t).isalpha()
                and abs(_char_baseline(t) - baseline) <= 0.08 * em
                and t.x0 <= (c.x0 + c.x1) / 2 <= t.x1
                and abs((c.x0 + c.x1) - (t.x0 + t.x1)) < 0.39 * em
                for t in base
            )
            == 1
        ):
            return 0.84 * em
        if math_text(c) in {"˜", "~", "ˆ", "̂", "̃", "¯"} and any(
            other is not c
            and other.x0 <= (c.x0 + c.x1) / 2 <= other.x1
            and abs(_char_baseline(other) - baseline) < 0.08 * em
            for other in base
        ):
            return 0.32 * em
        return 0.13 * em

    if any(
        abs(_char_baseline(c) - baseline) > max_offset(c)
        or c.size < 0.38 * em
        or not c.get_text().strip()
        or abs(c.matrix[1]) + abs(c.matrix[2]) > 1e-5
        or c.matrix[0] <= 0
        for c in chars
    ):
        return ()
    ordered = sorted(chars, key=lambda c: c.x0)
    if any(
        b.x0 - a.x1 > 0.79 * em and (a, b) not in bridges
        for a, b in zip(ordered, ordered[1:])
    ):
        return ()
    if not any(b.x0 < a.x0 - 0.16 * em for a, b in zip(chars, chars[1:])) and not any(
        _between_glyphs(points, ordered) for _, points in divisions
    ):
        return ()
    surface = "".join(c.get_text() for c in ordered if c.size >= 0.9 * em)
    if not any(c.isalnum() for c in surface):
        return ()
    if (
        len(ordered) == 2
        and ordered[0].get_text() in {"°", "◦"}
        and ordered[1].get_text() in {"C", "F"}
        and 0.5 * em < ordered[0].size < 0.82 * em
        and 0.18 * em < _char_baseline(ordered[0]) - baseline < 0.6 * em
        and abs(ordered[0].x1 - ordered[1].x0) < 0.1 * em
    ):
        return tuple(ordered)
    # The function name and angular unit can both be ordinary roman
    # words. The power in between is a separate layer containing a
    # physical slash; never release its base or exponent to prose.
    evaluated_function = re.fullmatch(
        r"(?:arc)?(?:sin|cos|tan)\(\d+(?:\.\d+)?\)"
        r"(?:=|≈)[−-]?\d+(?:\.\d+)?(?:degrees?|radians?|rad|°)",
        surface,
    ) and any(_between_glyphs(points, ordered) for _, points in divisions)
    if not evaluated_function and any(
        re.search(
            "[a-zA-Z]{5,}",
            "".join(c.get_text() for c in same_face if c.size >= 0.9 * em),
        )
        for _, same_face in groupby(ordered, _font_family)
    ):
        return ()
    if (
        not any(
            re.search(r"Math|Symbol", _font_family(c), re.I)
            or re.search("[=≈∼≳≲∝≤≥≪≫±×]", c.get_text())
            for c in chars
        )
        and not (len(base) < len(chars) and any(c.get_text().isdigit() for c in base))
        and not _layered_operator(chars)
        and not re.fullmatch(r"[a-zA-Z]\([a-zA-Z]\)", surface)
        and not (
            len(ordered) == 3
            and re.fullmatch(r"[a-zA-Z]\*", surface)
            and any(
                c.size < 0.84 * em
                and c.get_text().isdigit()
                and abs(c.x0 - base[0].x0) < 0.2 * em
                and _char_baseline(c) < baseline - 0.1 * em
                for c in ordered
                if base[0].get_text() == "*"
            )
        )
    ):
        return ()
    # Preserve the order within each script. Sorting every glyph by x alone
    # interleaves the letters of an upper and lower index on a shared base.
    result = []
    for main, row in groupby(ordered, lambda c: c.size >= 0.9 * em):
        row = list(row)
        if (
            not main
            and max(map(_char_baseline, row)) - min(map(_char_baseline, row))
            > 0.35 * em
        ):
            row.sort(key=lambda c: (_char_baseline(c) > baseline, c.x0))
        result.extend(row)
    return tuple(result)


def _split_layer_rows(group):
    """Separate a physical line wrap from backwards jumps between layers."""
    if not group:
        return
    em = max(c.size for c in group)
    start = 0
    for index, (first, second) in enumerate(zip(group, group[1:]), 1):
        if first.size < 0.88 * em and second.size > 0.88 * em:
            first = next(
                (
                    c
                    for c in reversed(group[max(start, index - 12) : index])
                    if c.size > 0.88 * em and abs(c.x1 - first.x0) < 2.0 * em
                ),
                first,
            )
        if (
            min(first.size, second.size) > 0.88 * em
            and second.x0 < first.x0 - 4 * em
            and 0.9 * em < _char_baseline(first) - _char_baseline(second) < 2 * em
        ):
            yield group[start:index]
            start = index
    yield group[start:]


def _function_prefix(row):
    """Keep f(t) in its original font if both symbols use math faces.

    Legacy mathematical fonts may expose a Latin code for a Greek letter.
    Parentheses painted in a third face delimit a complete inline term.
    """
    if len(row) < 4 or not re.fullmatch(
        r"[a-zA-ZΑ-ω]\([a-zA-ZΑ-ω]\)", "".join(math_text(c) for c in row[:4])
    ):
        return ()
    a, left, b, right = row[:4]
    em = a.size
    if (
        em <= 0
        or _font_family(left) != _font_family(right)
        or _font_family(left) in {_font_family(a), _font_family(b)}
        or any(
            abs(c.size - em) > 0.09 * em
            or abs(_char_baseline(c) - _char_baseline(a)) > 0.12 * em
            or abs(c.matrix[1]) + abs(c.matrix[2]) > 0.01
            or c.matrix[0] <= 0
            for c in row[:4]
        )
        or any(abs(u.x1 - v.x0) > 0.12 * em for u, v in zip(row, row[1:4]))
        or (len(row) > 4 and math_text(row[4]).isalnum())
    ):
        return ()
    return tuple(row[:4])


def _covered_expression(row, points):
    """Check the height and both ends of a radical containing several terms."""
    bounds = radical_outline(points)
    if not bounds:
        return None
    start, end, bottom, top = bounds
    em = top - bottom
    left = min(x for x, _ in points)
    inside = [ch for ch in row if start <= (ch.x0 + ch.x1) / 2 <= end]
    if (
        len(inside) < 2
        or not any(math_text(ch).isalnum() for ch in inside)
        or abs(min(c.x0 for c in inside) - start) > 0.16 * em
        or abs(max(c.x1 for c in inside) - end) > 0.16 * em
        or not all(
            0.28 * em < c.size < 1.24 * em
            and bottom - 0.15 * em < _char_baseline(c) < top - 0.12 * em
            for c in inside
        )
    ):
        return None
    before = [c for c in row if c.x1 < left + 0.08 * em]
    if not before:
        return None
    preceding = max(before, key=lambda c: c.x0)
    if abs(preceding.x1 - left) > 0.28 * em:
        return None
    return preceding, min(inside, key=lambda c: c.x0)


def layered_equations(groups, excluded, radicals, outlines, divisions=()):
    """Join repeated baselines even when an equation reuses the body font.

    Require a compact, space-delimited sequence with a relation, offset
    scripts and backwards paint order. Bind any contained radical in the
    same pass, preventing its individual glyphs from being moved twice.
    """
    proposals = []
    claims = Counter()
    for region, chars in groups.items():
        if not any(c.get_text().isspace() for c in chars):
            continue
        for visible, members in groupby(chars, lambda c: bool(c.get_text().strip())):
            if not visible:
                continue
            for row in _split_layer_rows(list(members)):
                if not 6 <= len(row) <= 100 or not (
                    any(
                        math_text(c) in {"=", "≈", "∈", "≤", "≥", "∝", "≪", "≫"}
                        for c in row
                    )
                    or (
                        any(c.get_text() in {"∑", "/", "+", "−", "-", ","} for c in row)
                        and _layered_operator(row)
                    )
                ):
                    continue
                em = max(c.size for c in row)
                if (
                    em <= 0
                    or min(c.size for c in row) >= 0.83 * em
                    or any(id(c) in excluded for c in row)
                    or not any(b.x0 < a.x0 - em * 0.3 for a, b in zip(row, row[1:]))
                    or re.search(
                        r"[a-zA-Z]{5,}",
                        # Test words in physical order. An editor can draw
                        # all six variable bases before their operators.
                        "".join(
                            c.get_text()
                            for c in sorted(row, key=lambda t: t.x0)
                            if c.size >= 0.9 * em
                        ),
                    )
                ):
                    continue
                ids = set(map(id, row))
                attached = [
                    r for r in radicals if r.region == region and r.members & ids
                ]
                if any(not r.members <= ids for r in attached):
                    continue
                if row[-1].get_text() in {",", ".", ";"} and not any(
                    id(row[-1]) in r.members for r in attached
                ):
                    row = row[:-1]
                shapes = [
                    (marker, path, bridge)
                    for marker, path in outlines
                    if (bridge := _covered_expression(row, path))
                ]
                if len({(id(a), id(b)) for _, _, (a, b) in shapes}) < len(shapes):
                    continue
                bridges = [gap for _, _, gap in shapes]
                for radical in attached:
                    start = min(c.x0 for c in radical.glyphs)
                    near = [
                        c for c in row if c.x0 < start and id(c) not in radical.members
                    ]
                    if near and radical.rules:
                        prev = max(near, key=lambda c: c.x0)
                        tip = min(rule.x0 for rule in radical.rules)
                        if abs(tip - prev.x1) < 0.4 * em:
                            bridges.append(
                                (prev, min(radical.glyphs, key=lambda c: c.x0))
                            )
                ordered = _ordered_layers(row, divisions, bridges)
                if not ordered:
                    continue
                rules = [line for run in attached for line in run.rules]
                owned = {
                    line._pdf2zh_fraction_marker
                    for run in radicals
                    for line in run.rules
                }
                rules.extend(
                    _path_rule(key, points)
                    for key, points in divisions
                    if key not in owned and _between_glyphs(points, ordered)
                )
                rules.extend(_path_rule(marker, path) for marker, path, _ in shapes)
                run = LayeredRun(region, ordered, tuple(rules))
                claims.update(line._pdf2zh_fraction_marker for line in rules)
                proposals.append(run)
    unique = [
        run
        for run in proposals
        if all(claims[line._pdf2zh_fraction_marker] == 1 for line in run.rules)
    ]
    used = {key for run in unique for key in run.members}
    return tuple(unique) + tuple(r for r in radicals if not r.members & used)


def layered_runs(groups, excluded, divisions, roots=()):
    """Propose disjoint objects, refusing ambiguous ownership of vector slashes."""
    candidates = []
    owners = Counter()
    for region, chars in groups.items():
        families = Counter(
            _font_family(c)
            for c in chars
            if c.get_text().isascii() and c.get_text().isalpha()
        )
        if not families:
            continue
        body, count = families.most_common(1)[0]
        if count < max(20, 0.55 * sum(families.values())):
            continue
        body_em = Counter(
            round(float(c.size), 2)
            for c in chars
            if _font_family(c) == body and c.get_text().isalpha()
        ).most_common(1)[0][0]

        def candidate(c):
            if id(c) in excluded:
                return False
            if _font_family(c) != body:
                return True
            # Some math engines reuse the body font at an independently
            # scaled size for divisors, digits and multi-letter indices.
            # Restoring a continuous run still requires a geometric reversal
            # and the expression checks in _ordered_layers.
            return abs(c.size - body_em) > 0.003 * body_em and (
                c.get_text() in "()/0123456789"
                or (
                    0.43 * body_em <= c.size <= 0.82 * body_em
                    and re.fullmatch("[A-Z]", c.get_text()) is not None
                )
            )

        for eligible, group in groupby(chars, candidate):
            if not eligible:
                continue
            for row in _split_layer_rows(list(group)):
                # The left bracket of a following citation can have a
                # different font from the prose, just like a math glyph.
                if row[-1].get_text() == "[" and len(row) > 1:
                    row = row[:-1]
                gaps = _radical_divisors(row, divisions, roots)
                bridges = [pair for pair, _ in gaps]
                if len({(id(a), id(b)) for a, b in bridges}) < len(bridges):
                    continue
                ordered = _ordered_layers(row, divisions, bridges)
                if not ordered:
                    prefix = _function_prefix(row) if not gaps else ()
                    if prefix:
                        candidates.append(LayeredRun(region, prefix, (), prefix[0]))
                    continue
                paths = [path for _, pair in gaps for path in pair]
                paths.extend(
                    (marker, points)
                    for marker, points in divisions
                    if _between_glyphs(points, ordered)
                )
                rules = tuple(_path_rule(marker, points) for marker, points in paths)
                owners.update(marker for marker, _ in paths)
                candidates.append(LayeredRun(region, ordered, rules))
    return tuple(
        row
        for row in candidates
        if all(owners[rule._pdf2zh_fraction_marker] == 1 for rule in row.rules)
    )
