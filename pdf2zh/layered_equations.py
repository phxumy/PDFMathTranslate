"""Recover inline equations whose pieces are emitted in separate drawing passes."""

from __future__ import annotations

import re
from collections import Counter
from itertools import groupby

from pdfminer.layout import LTLine


def _base(char):
    state = getattr(char, "_pdf2zh_source_text_state", None)
    return float(state.matrix[5]) if state is not None else float(char.y0)


def _word(group):
    return "".join(c.get_text() for c in group)


def interleaved_math_ids(chars):
    """Find inline formulas drawn in distinct letter, symbol and index passes.

    A typesetter can paint italic operands before their upright operators
    (e.g. all three letters of S = −Tr[ρ ln ρ] before the equals sign).
    The typeset math has a common em slightly different from surrounding
    text. Require that boundary, a single compact physical row and an
    explicit operator or power. Never rely on a publisher or document name.
    """
    if len(chars) < 12:
        return set()

    def italic(c):
        return re.search(r"Italic|Oblique|\.I$", str(c.fontname), re.I) is not None

    sizes = Counter(
        round(c.size, 2) for c in chars if c.get_text().isalpha() and not italic(c)
    )
    if not sizes:
        return set()
    body, count = sizes.most_common(1)[0]
    if not 3 <= body <= 20 or count < 8:
        return set()
    # Without a distinct math em an isolated superscript is insufficient.
    if not any(0.005 < abs(s / body - 1) < 0.029 for s in sizes):
        return set()

    def eligible(c):
        ratio = c.size / body
        return (0.005 < abs(ratio - 1) < 0.029 or 0.38 < ratio < 0.84) and not (
            abs(c.matrix[1]) + abs(c.matrix[2]) > 1e-5 or c.matrix[0] <= 0
        )

    result = set()
    for active, group in groupby(chars, eligible):
        if not active:
            continue
        row = list(group)
        if not 3 <= len(row) <= 90:
            continue
        base = [c for c in row if c.size > 0.9 * body]
        if (
            not base
            or max(c.size for c in base) - min(c.size for c in base) > 0.003 * body
        ):
            continue
        em = base[0].size
        baseline = _base(base[0])
        if any(
            abs(_base(c) - baseline)
            > (0.90 if c.get_text().isdigit() and c.size < 0.82 * em else 0.79) * em
            for c in row
        ):
            continue
        marks = sorted(row, key=lambda c: c.x0)
        if any(b.x0 - a.x1 > 0.68 * em for a, b in zip(marks, marks[1:])):
            continue
        text = _word(marks)
        if not any(italic(c) and c.get_text().isalpha() for c in row):
            continue
        # Only standard named functions can occur in the upright face.
        upright = "".join(
            c.get_text()
            for c in marks
            if c.size > 0.9 * body
            and not italic(c)
            and not re.search(r"Math|Symbol", str(c.fontname))
        )
        if "exp" in upright:
            upright = re.sub(r"(?<=[−-])i", "", upright)
        if re.search(r"[a-zA-Z]", re.sub(r"exp|Tr|ln|log|cos|sin|tan", "", upright)):
            continue
        if any(text.count(a) != text.count(b) for a, b in ("()", "[]", "{}")):
            continue
        layered = any(b.x0 < a.x0 - 0.18 * em for a, b in zip(row, row[1:]))
        power = (
            marks[0].get_text().isdigit()
            and len(row) >= 3
            and 0.24 * em < _base(marks[1]) - _base(marks[0]) < 0.68 * em
            and marks[1].size < 0.81 * em
            and marks[1].get_text().isalpha()
            and -0.15 * em < marks[1].x0 - marks[0].x1 < 0.2 * em
        )
        if not power and not (layered and re.search(r"[=^×±]|exp\(|\(.+/.+\)", text)):
            continue
        result.update(id(c) for c in row)
    return result


def interleaved_reading_order(chars, members):
    """Order a verified formula, leaving a trailing prose mark outside it."""
    if not members or not chars or id(chars[0]) not in members:
        return chars
    end = len(chars)
    while (
        end
        and id(chars[end - 1]) not in members
        and chars[end - 1].get_text() in ".,;: "
    ):
        end -= 1
    if not all(id(c) in members for c in chars[:end]):
        return chars
    return sorted(chars[:end], key=lambda c: c.x0) + chars[end:]


def _replace(texts, paragraphs, pid, start, end, value):
    text = texts[pid]
    texts[pid] = text[:start] + value + text[end:]
    paragraphs[pid].break_offsets = [
        n + len(value) - (end - start) if n >= end else n
        for n in paragraphs[pid].break_offsets
        if not start < n < end
    ]


def attach_leading_math_accents(texts, paragraphs, formulas, owners, lines):
    """Keep an overprinted accent and its variable at their original offset."""
    for pid, text in enumerate(texts):
        if paragraphs[pid].region_kind not in {"plain text", "figure_caption"}:
            continue
        for m in reversed(list(re.finditer(r"\{v(\d+)\}\{v(\d+)\}", text))):
            a, b = map(int, m.groups())
            if a == b or any(
                i >= len(formulas)
                or owners[i] != pid
                or not formulas[i]
                or lines[i]
                or text.count(f"{{v{i}}}") != 1
                for i in (a, b)
            ):
                continue
            accent, body = formulas[a], formulas[b]
            if len(accent) != 1 or _word(accent) not in {"˜", "ˆ", "ˇ", "ˉ", "¯"}:
                continue
            hat, base = accent[0], body[0]
            if not (
                base.get_text().isalpha()
                and len(base.get_text()) == 1
                and re.search(r"\.I$|Italic|CMMI|MTMI", str(base.fontname), re.I)
                and abs(base.matrix[1]) + abs(hat.matrix[1]) < 1e-5
                and 0.09 * base.size < _base(hat) - _base(base) < 0.68 * base.size
                and base.x0 < hat.x0
                and (hat.x0 + hat.x1) / 2 < base.x1 + 0.03 * base.size
                and hat.x1 < base.x1 + 0.16 * base.size
            ):
                continue
            formulas[b] = [base, hat, *body[1:]]
            _replace(texts, paragraphs, pid, m.start(), m.end(), f"{{v{b}}}")


def assemble_inline_integrals(texts, paragraphs, formulas, owners, lines, glyphs):
    """Reunite a definition split into sign, upper bound and lower-bound rows.

    The math extension font can place an integral on a raised text baseline.
    A parser then reports both limits as distinct paragraphs. Require a
    matching differential, a unique lower-limit glyph below the upper one
    and a complete row fitting the same column. Keep all original glyphs.
    """
    for pid, text in enumerate(texts):
        first = re.fullmatch(r"\s*(?:where|with)\s+\{v(\d+)\}\s*", text, re.I)
        if not first or paragraphs[pid].region_kind != "plain text":
            continue

        def usable(i, owner):
            return (
                i < len(formulas)
                and owners[i] == owner
                and formulas[i]
                and not lines[i]
                and texts[owner].count(f"{{v{i}}}") == 1
            )

        root = int(first[1])
        if not usable(root, pid) or not _word(formulas[root]).endswith("="):
            continue
        accumulated = list(formulas[root])
        head = paragraphs[pid]
        base = _base(accumulated[0])
        em = float(head.size)
        for start in range(pid + 1, min(len(texts) - 2, pid + 10), 3):
            end = start + 2
            sign, upper = (
                re.fullmatch(r"\s*\{v(\d+)\}\s*", t) for t in texts[start:end]
            )
            match = re.match(r"\s*([0-9])\s*\{v(\d+)\}", texts[end])
            if (
                not sign
                or not upper
                or not match
                or any(
                    p.region_kind not in {"", "plain text"}
                    for p in paragraphs[start : end + 1]
                )
            ):
                break
            ids = [int(sign[1]), int(upper[1]), int(match[2])]
            if not all(usable(i, start + n) for n, i in enumerate(ids)):
                break
            op, hi, expr = [formulas[i] for i in ids]
            if not (
                len(op) == len(hi) == 1
                and _word(op) == "∫"
                and _word(hi).isalnum()
                and re.search(r"[dⅆ][A-Za-zα-ω]", _word(expr))
                and 0 <= op[0].x0 - accumulated[-1].x1 < 0.85 * em
                and -0.25 * em <= hi[0].x0 - op[0].x1 < 0.55 * em
                and 0.20 * em < _base(hi[0]) - base < 1.2 * em
                and abs(_base(expr[0]) - base) < 0.16 * em
                and -0.1 * em <= expr[0].x0 - hi[0].x1 < 0.75 * em
            ):
                break
            lows = [
                g
                for g in glyphs
                if g.get_text() == match[1]
                and abs(g.x0 - hi[0].x0) < 0.4 * em
                and 0.15 * em < base - _base(g) < 0.8 * em
                and 0.5 * em < g.size < 0.98 * em
                and abs(g.size - hi[0].size) < 0.1 * em
            ]
            if len(lows) != 1:
                break
            accumulated += op + hi + lows + expr
            tail = texts[end][match.end() :]
            if not tail.strip() and _word(expr).endswith("="):
                continue
            body = paragraphs[end]
            if not (
                re.match(r"[,;]\s+(?:and|where|with|while|which)\b", tail)
                and body.brk
                and abs(body.x0 - head.x0) < em
                and body.y0 < head.y0
                and abs(body.size - head.size) < 0.16 * em
                and max(g.x1 for g in accumulated) <= body.x1 + 0.3 * em
                and len({id(g) for g in accumulated}) == len(accumulated)
            ):
                break
            formulas[root] = accumulated
            texts[pid] = text + tail
            head.x1, head.y0, head.brk = body.x1, body.y0, True
            head.break_offsets = [
                n - match.end() + len(text)
                for n in body.break_offsets
                if n >= match.end()
            ]
            for n in range(pid + 1, end + 1):
                texts[n] = ""
                paragraphs[n].break_offsets = []
            for token in re.findall(r"\{v(\d+)\}", tail):
                if int(token) < len(owners) and owners[int(token)] == end:
                    owners[int(token)] = pid
            break


def assemble_layered_definitions(texts, paragraphs, formulas, owners, lines, glyphs):
    """Restore the acronym, base letters and exponents of a definition.

    A PDF may emit all italic variables before the name and equals sign,
    then draw all digits and indices last. Require a single baseline for
    the primary letters and matching parentheses and displacement signs
    for the indices. Ordinary acronyms between formulas remain text.
    """
    syntax = re.compile(
        r"\{v(\d+)\}\s+([A-Z]{2,8})\s+\{v(\d+)\}\s+(/?\s*\)\s*\))\s+\{v(\d+)\}"
    )
    for pid, text in enumerate(texts):
        if paragraphs[pid].region_kind not in {"plain text", "figure_caption"}:
            continue
        for match in reversed(list(syntax.finditer(text))):
            ids = [int(match[i]) for i in (1, 3, 5)]
            if len(set(ids)) != 3 or any(
                i >= len(formulas)
                or owners[i] != pid
                or not formulas[i]
                or lines[i]
                or text.count(f"{{v{i}}}") != 1
                for i in ids
            ):
                continue
            bases, signs, scripts = (formulas[i] for i in ids)
            if not (
                re.fullmatch(r"[a-zA-Zα-ωΑ-Ω]{1,10}", _word(bases))
                and re.fullmatch(r"=[\d.]*\([\d.]+[−-]\([\d.]+[−-]\d*", _word(signs))
                and re.fullmatch(r"[a-zA-Z,]{1,30}\d{1,3}/", _word(scripts))
            ):
                continue
            em = signs[0].size
            y = _base(signs[0])
            equal = signs[0].x0
            if not (
                all(
                    abs(_base(c) - y) < 0.09 * em and abs(c.size - em) < 0.09 * em
                    for c in bases + signs
                )
                and min(c.x0 for c in bases) > equal
                and all(
                    0.43 * em < c.size < 0.84 * em
                    and 0.12 * em < abs(_base(c) - y) < 0.78 * em
                    for c in scripts
                )
                and max(_base(c) for c in scripts) > y > min(_base(c) for c in scripts)
            ):
                continue
            start = min(c.x0 for c in bases)
            finish = max(c.x1 for c in bases + signs + scripts)
            row = sorted(
                (
                    c
                    for c in glyphs
                    if c.get_text().strip()
                    and equal - em * (len(match[2]) + 1) < c.x0 < finish + 0.75 * em
                    and abs(_base(c) - y) < 0.09 * em
                    and abs(c.size - em) < 0.09 * em
                ),
                key=lambda c: c.x0,
            )
            prefix = [c for c in row if c.x0 < equal - 0.05 * em][-len(match[2]) :]
            close = [c for c in row if c.x0 > start and c.get_text() in {"/", ")"}]
            if not (
                prefix
                and close
                and _word(prefix) == match[2]
                and -0.1 * em < equal - prefix[-1].x1 < 0.6 * em
                and _word(close) == re.sub(r"\s+", "", match[4])
                and abs(close[-1].x0 - finish) < 0.58 * em
            ):
                continue
            joint = prefix + signs + bases + close + scripts
            if len(set(map(id, joint))) != len(joint) or any(
                getattr(c, "_pdf2zh_layout_class", None) == 0 or abs(c.matrix[1]) > 1e-5
                for c in joint
            ):
                continue
            if {id(c) for c in row if prefix[0].x0 <= c.x0 <= close[-1].x0} != {
                id(c) for c in prefix + signs + bases + close
            }:
                continue
            # The prefix and the italic bases share the same baseline.
            # Physical order also gives the text layer the correct prefix.
            formulas[ids[0]] = sorted(joint, key=lambda g: g.x0)
            _replace(
                texts, paragraphs, pid, match.start(), match.end(), f"{{v{ids[0]}}}"
            )


def assemble_indexed_expressions(texts, paragraphs, formulas, owners, lines, glyphs):
    """Recover superposed operators, brackets and scripts inside a single line."""
    token = r"\{v(\d+)\}"
    structures = (
        re.compile(token + r"\s*1\s*" + token + r"\s*\)\s*(?:\]\s*/)?\s*" + token),
        re.compile(token + r"\s*\{\s*\(\s*\)\s*,\s*" + token + r"\s*\}\s*" + token),
        re.compile(token + r"\s*\(\s*/\s*" + token),
    )
    for pid, paragraph in enumerate(paragraphs):
        if paragraph.region_kind not in {"plain text", "figure_caption"}:
            continue
        for pattern in structures:
            text = texts[pid]
            for m in reversed(list(pattern.finditer(text))):
                ids = list(map(int, m.groups()))
                if len(set(ids)) < len(ids) or any(
                    i >= len(formulas)
                    or owners[i] != pid
                    or not formulas[i]
                    or lines[i]
                    or text.count(f"{{v{i}}}") != 1
                    for i in ids
                ):
                    continue
                first = formulas[ids[0]]
                em = first[0].size
                base = _base(first[0])
                if not re.fullmatch(r"[A-Za-zα-ωΑ-Ω]{2,9}∝?", _word(first)):
                    continue
                if any(abs(_base(ch) - base) > 0.1 * em for ch in first):
                    continue
                parts = [c for i in ids for c in formulas[i]]
                if (
                    any(
                        not 0.43 * em < c.size < 1.17 * em
                        or abs(_base(c) - base) > 0.81 * em
                        or abs(c.matrix[1]) > 1e-5
                        for c in parts
                    )
                    or not any(
                        c.size < 0.83 * em and _base(c) < base - 0.11 * em
                        for c in parts
                    )
                    or not any(
                        c.x0 < first[-1].x1 + 0.25 * em for c in formulas[ids[-1]]
                    )
                ):
                    continue
                literal = re.sub(r"\{v\d+\}|\s+", "", m[0])
                left = min(c.x0 for c in parts)
                right = max(c.x1 for c in parts)
                known = set(map(id, parts))
                # Only admit punctuation which the parser had released
                # to prose and which occurs exactly once at this position.
                extra = [
                    c
                    for c in glyphs
                    if id(c) not in known
                    and c.get_text() in literal
                    and left - 0.91 * em < c.x0 < right + 0.45 * em
                    and abs(_base(c) - base) < 0.1 * em
                    and abs(c.size - em) < 0.13 * em
                ]
                # A prose comma or the opening of the next aside can be
                # less than one space beyond the final script. Drop that
                # candidate only when all such symbols occur inside.
                inner = Counter(
                    c.get_text() for c in extra if left <= c.x0 < right - 0.04 * em
                )
                needed = Counter(literal)
                extra = [
                    c
                    for c in extra
                    if c.x0 < right - 0.04 * em
                    or inner[c.get_text()] < needed[c.get_text()]
                ]
                if Counter(_word(extra)) != Counter(literal):
                    continue
                joint = sorted(parts + extra, key=lambda c: c.x0)
                if any(getattr(c, "_pdf2zh_layout_class", None) == 0 for c in joint):
                    continue
                if any(y.x0 - x.x1 > em for x, y in zip(joint, joint[1:])):
                    continue
                stack = []
                pairs = {"(": ")", "[": "]", "{": "}"}
                for ch in _word(joint):
                    if ch in pairs:
                        stack.append(pairs[ch])
                    elif ch in pairs.values() and (not stack or ch != stack.pop()):
                        break
                else:
                    if stack or abs(_base(joint[0]) - base) > 0.1 * em:
                        continue
                    formulas[ids[0]] = joint
                    _replace(
                        texts, paragraphs, pid, m.start(), m.end(), f"{{v{ids[0]}}}"
                    )


def assemble_split_roots(texts, paragraphs, formulas, owners, lines, glyphs):
    """Attach a roof made of repeated glyphs to its physically nested radicand."""
    for pid, paragraph in enumerate(paragraphs):
        if paragraph.region_kind not in {
            "plain text",
            "figure_caption",
            "table_caption",
            "footnote",
        }:
            continue
        text = texts[pid]
        marks = list(re.finditer(r"\{v(\d+)\}", text))
        for pos in range(len(marks) - 2, -1, -1):
            start = marks[pos]
            i = int(start[1])
            if i >= len(formulas) or owners[i] != pid or lines[i]:
                continue
            head = formulas[i]
            roof = [
                ch
                for ch in head
                if ch.get_text() in {"ffi", "ffl", "ﬃ", "ﬄ", "‾"}
                and "AdvP4C4E46" in str(ch.fontname)
            ]
            if len(roof) < 2 or text.count(start[0]) != 1:
                continue
            em = roof[0].size
            left, right = min(ch.x0 for ch in roof), max(ch.x1 for ch in roof)
            y = _base(roof[0])
            if any(abs(_base(c) - y) > 0.1 * em for c in roof):
                continue
            joints = [*head]
            for j in range(pos + 1, min(pos + 4, len(marks))):
                mark = marks[j]
                idx = int(mark[1])
                between = text[marks[j - 1].end() : mark.start()]
                if (
                    idx >= len(formulas)
                    or owners[idx] != pid
                    or lines[idx]
                    or not formulas[idx]
                    or text.count(mark[0]) != 1
                    or not re.fullmatch(r"\s*\d{0,3}\s*", between)
                ):
                    break
                section = formulas[idx]
                if not any(
                    left - 0.22 * em < c.x0 < right
                    and 0.36 * em < y - _base(c) < 1.65 * em
                    for c in section
                ):
                    break
                if between.strip():
                    limit = min(
                        right,
                        min(
                            c.x0
                            for c in section
                            if left - 0.22 * em < c.x0 < right
                            and 0.36 * em < y - _base(c) < 1.65 * em
                        ),
                    )
                    digits = [
                        c
                        for c in glyphs
                        if c.get_text().isdigit()
                        and left - 0.1 * em < c.x0 < limit
                        and 0.55 * em < y - _base(c) < 1.25 * em
                        and abs(c.size - em) < 0.12 * em
                        and not any(c is a for a in section + joints)
                    ]
                    digits.sort(key=lambda c: c.x0)
                    if _word(digits) != between.strip():
                        break
                    joints.extend(digits)
                joints.extend(section)
                roots = [
                    c
                    for c in section
                    if c.get_text() in {"p", "q", "s", "√"}
                    and re.search("AdvP4C4E(?:46|74)", str(c.fontname))
                    and abs(_base(c) - y) < 0.2 * em
                    and abs(c.x1 - left) < 0.22 * em
                ]
                if len(roots) != 1:
                    continue
                if all(
                    abs(_base(c) - y) < 1.65 * em
                    and abs(c.matrix[1]) < 1e-5
                    and getattr(c, "_pdf2zh_layout_class", None) != 0
                    for c in joints
                ):
                    formulas[i] = joints
                    _replace(
                        texts, paragraphs, pid, start.start(), mark.end(), start[0]
                    )
                break


def attach_vector_state_bars(
    candidates, texts, paragraphs, formulas, owners, lines, glyphs
):
    """Attach a filled vertical bar only to a complete nearby ket.

    A normal table rule must not be carried along with text. Check the
    opening bar, state label and right angle bracket, respectively, against
    the same physical baseline. Only a uniquely identified glyph can be
    moved from body text into the formula.
    """
    if not candidates or not any(
        c.get_text() in {"⟩", "〉"} for group in formulas for c in group
    ):
        return
    for number, (x0, y0, x1, y1) in candidates:
        height = y1 - y0
        if not 3 <= height <= 26 or not 0.018 * height <= x1 - x0 <= 0.16 * height:
            continue
        states = [
            c
            for c in glyphs
            if c.get_text() in {"0", "1", "+", "−", "-", "T"}
            and -0.1 * height <= c.x0 - x1 < 0.31 * height
            and 0.62 * height < c.size < 1.32 * height
            and -0.08 * height < _base(c) - y0 < 0.4 * height
            and abs(c.matrix[1]) < 1e-5
        ]
        if len(states) != 1:
            continue
        base = states[0]
        mates = [
            (i, c)
            for i, run in enumerate(formulas)
            for c in run
            if c.get_text() in {"⟩", "〉"}
            and abs(_base(c) - _base(base)) < 0.09 * height
            and -0.15 * height < c.x0 - base.x1 < 0.83 * height
            and 0.72 * height < c.size < 1.27 * height
        ]
        if len(mates) != 1:
            continue
        idx, end = mates[0]
        pid = owners[idx]
        mark = f"{{v{idx}}}"
        if (
            paragraphs[pid].region_kind not in {"plain text", "figure_caption"}
            or texts[pid].count(mark) != 1
        ):
            continue
        if any(getattr(c, "_pdf2zh_layout_class", None) == 0 for c in [base, end]):
            continue
        run = formulas[idx]
        if not any(c is base for c in run):
            if end is not run[0] or base.get_text() not in {"0", "1"}:
                continue
            found = re.search(
                r"(?<![\d.])" + base.get_text() + r"\s*(?=" + re.escape(mark) + r")",
                texts[pid],
            )
            if not found:
                continue
            _replace(texts, paragraphs, pid, found.start(), found.end(), "")
            formulas[idx] = [base] + run
        elif any(
            c.get_text() in {"|", "∣"} and abs(c.x0 - x0) < 0.35 * height for c in run
        ):
            continue
        mid = (x0 + x1) / 2
        bar = LTLine(x1 - x0, (mid, y0), (mid, y1))
        bar._pdf2zh_fraction_marker = number
        bar._pdf2zh_state_left = x0
        lines[idx].append(bar)
    # Operators in an equality can be in a second text pass. A subscript
    # in the right run lying over the first label proves both halves must
    # move together. Only join a pair whose two bars were recovered above.
    for pid, text in enumerate(texts):
        for pair in reversed(list(re.finditer(r"\{v(\d+)\}\s*\{v(\d+)\}", text))):
            i, j = map(int, pair.groups())
            if (
                i == j
                or max(i, j) >= len(formulas)
                or owners[i] != pid
                or owners[j] != pid
                or not all(
                    len(lines[t]) == 1 and hasattr(lines[t][0], "_pdf2zh_state_left")
                    for t in (i, j)
                )
            ):
                continue
            left, right = formulas[i], formulas[j]
            if not (
                _word(left).endswith("⟩=")
                and "⟩" in _word(right)
                and abs(_base(left[0]) - _base(right[0])) < 0.12 * left[0].size
                and any(
                    left[0].x0 < c.x0 < left[-1].x0 and c.size < 0.85 * left[0].size
                    for c in right
                )
            ):
                continue
            formulas[i] = sorted(left + right, key=lambda ch: ch.x0)
            lines[i].extend(lines[j])
            lines[j] = []
            _replace(texts, paragraphs, pid, pair.start(), pair.end(), f"{{v{i}}}")


def attach_bitmap_overlines(stationary, formulas, lines, owners, texts):
    """Associate a thin one-pixel image with its original math variable.

    A publisher can paint the rule before drawing the formula, while
    ordinary fraction bars occur between numerator and denominator.
    Resolve only an isolated math glyph of matching width, center and
    height. A bar with another glyph immediately above it stays put.
    """
    if not any(getattr(rule, "_pdf2zh_bitmap_rule", False) for rule in stationary):
        return
    visible = [
        (i, c)
        for i, run in enumerate(formulas)
        if 0 <= owners[i] < len(texts) and texts[owners[i]].count(f"{{v{i}}}") == 1
        for c in run
        if c.get_text().strip() and getattr(c, "_pdf2zh_layout_class", None) != 0
    ]
    moved = set()
    for rule in stationary:
        if (
            not getattr(rule, "_pdf2zh_bitmap_rule", False)
            or len(rule.pts) != 2
            or abs(rule.y0 - rule.y1) > 0.02
        ):
            continue
        w = rule.x1 - rule.x0
        center = (rule.x0 + rule.x1) / 2
        hits = []
        for i, c in visible:
            em = c.size
            if (
                not re.fullmatch(r"[A-Za-zα-ωΑ-Ω]", c.get_text())
                or not re.search(
                    r"CMMI|R?MTMI|Math|Italic|(?:^|[.])Ital", str(c.fontname), re.I
                )
                or not 0.28 * em <= w <= 1.23 * em
                or not 0.6 * em <= rule.y0 - _base(c) <= 1.06 * em
                or not 0.65 * (c.x1 - c.x0) <= w <= 1.27 * (c.x1 - c.x0)
                or abs(center - (c.x0 + c.x1) / 2) > 0.19 * em
            ):
                continue
            if not any(
                rule.x0 <= (upper.x1 + upper.x0) / 2 <= rule.x1
                and 0.05 * em < _base(upper) - rule.y0 < 0.79 * em
                for upper in formulas[i]
            ):
                hits.append(i)
        if len(hits) == 1:
            lines[hits[0]].append(rule)
            moved.add(id(rule))
    if moved:
        stationary[:] = [rule for rule in stationary if id(rule) not in moved]


def attach_variable_accents(
    candidates, texts, paragraphs, formulas, owners, offsets, lines, chars, glyphs
):
    """Keep a filled macron with its original single italic variable.

    For bare letters in running text, require a one-to-one match of the
    physical marks and all visible occurrences in that paragraph. This
    avoids assigning a bar to the wrong occurrence after translation.
    """
    if not candidates:
        return
    active = {
        id(c): i
        for i, run in enumerate(formulas)
        if texts[owners[i]].count(f"{{v{i}}}") == 1
        for c in run
    }
    variables = [
        c
        for c in glyphs
        if re.fullmatch(r"[A-Z]", c.get_text())
        and re.search(r"\.I$|Italic|CMMI|MTMI", str(c.fontname), re.I)
        and abs(c.matrix[1]) < 1e-5
        and getattr(c, "_pdf2zh_layout_class", None) != 0
    ]
    if not variables:
        return
    pending = {}
    for marker, (x0, y0, x1, y1) in candidates:
        y = (y0 + y1) / 2
        matches = [
            c
            for c in variables
            if 0.68 * c.size < y - _base(c) < 1.09 * c.size
            and y1 - y0 < 0.085 * c.size
            and abs(c.x0 - x0) < 0.16 * c.size
            and abs(c.x1 - x1) < 0.18 * c.size
            and 0.36 * c.size < x1 - x0 < 1.29 * c.size
        ]
        if len(matches) != 1:
            continue
        c = matches[0]
        if any(
            ch is not c
            and x0 < (ch.x0 + ch.x1) / 2 < x1
            and -0.1 * c.size < _base(ch) - y < 0.58 * c.size
            and (
                ch.size < 0.84 * c.size
                or id(ch) in active
                and active.get(id(c)) == active[id(ch)]
            )
            and ch.get_text().strip() not in {"", "ffi", "ffl", "ﬃ", "ﬄ", "‾"}
            for ch in glyphs
        ):
            continue
        rule = LTLine(y1 - y0, (x0, y), (x1, y))
        rule._pdf2zh_fraction_marker = marker
        if id(c) in active:
            distance = active[id(c)]
            if not any(
                getattr(row, "_pdf2zh_fraction_marker", None) == marker
                for row in lines[distance]
            ):
                lines[distance].append(rule)
            continue
        possible = [
            pid
            for pid, row in enumerate(chars)
            if any(ch is c for ch in row)
            and paragraphs[pid].region_kind in {"plain text", "figure_caption"}
        ]
        if len(possible) == 1:
            pending.setdefault((possible[0], c.get_text()), []).append((c, rule))
    for (pid, letter), items in pending.items():
        pattern = rf"(?<![A-Za-z]){letter}(?![A-Za-z])"
        hits = list(re.finditer(pattern, texts[pid]))
        if (
            len(hits) != len(items)
            or len({id(x) for x, _ in items}) != len(items)
            or any(
                ch.get_text() == letter
                and id(ch) not in active
                and not any(t is ch for t, _ in items)
                for ch in chars[pid]
            )
        ):
            continue
        ordered = sorted(items, key=lambda t: (-_base(t[0]), t[0].x0))
        for match, (ch, rule) in reversed(list(zip(hits, ordered))):
            _replace(
                texts,
                paragraphs,
                pid,
                match.start(),
                match.end(),
                f"{{v{len(formulas)}}}",
            )
            formulas.append([ch])
            owners.append(pid)
            offsets.append(0)
            lines.append([rule])
