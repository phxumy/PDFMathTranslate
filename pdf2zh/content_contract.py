"""Lossless spans at the translation boundary, independent of backend or cache.

A formula is a reference to page geometry, never a string to re-typeset.
Keep values available to a scientific translator, but compare their identities
and multiplicity after translation. Addresses and opaque names stay local.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import date
from enum import Enum

from pdf2zh.glyphs import MATH_LETTER
from pdf2zh.line_breaking import iter_protected_literals, normalize_protected_literals
from pdf2zh.page_plan import _FORMULA_MARKER_RE, ITALIC_TAG_RE
from pdf2zh.translation_quality import (
    edge_bindings,
    has_changed_numeric_citations,
    measurement_bindings,
    unit_after_value,
)


class Kind(Enum):
    PROSE = "prose"
    FORMULA = "formula"
    CITATION = "citation"
    IDENTIFIER = "identifier"
    LITERAL = "literal"
    NUMBER = "number"
    DATE = "date"
    CONTROL = "control"


@dataclass(frozen=True, slots=True)
class Span:
    kind: Kind
    start: int
    end: int
    text: str


_MONTHS = "January February March April May June July August September October November December".split()
_MONTH_INDEX = {
    form.lower(): i for i, name in enumerate(_MONTHS, 1) for form in (name, name[:3])
}
_MONTH_INDEX["sept"] = 9
_MONTH = "(?i:" + "|".join(_MONTH_INDEX) + r")\.?"
_DATE = (
    rf"(?:\d{{1,2}}\s+{_MONTH}\s+\d{{4}}|{_MONTH}\s+\d{{1,2}},?\s+\d{{4}}"
    r"|\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|\d{4}-\d{2}-\d{2})"
)

# A publication month is a date too. Only compare the precision actually
# supplied by the source. A fabricated day cannot match a (year, month) pair.
_MONTH_YEAR = rf"(?:{_MONTH}\s+\d{{4}}|\d{{4}}\s*年\s*\d{{1,2}}\s*月)"


def _date_key(text):
    fields = re.findall(r"\d+|[A-Za-z]+", text.lower())
    if len(fields) == 2:
        if fields[0] in _MONTH_INDEX:
            return int(fields[1]), _MONTH_INDEX[fields[0]]
        year, month = map(int, fields)
        return (year, month) if 1 <= month <= 12 else text
    if fields[0] in _MONTH_INDEX:
        month, day, year = fields
    elif fields[1] in _MONTH_INDEX:
        day, month, year = fields
    else:
        year, month, day = fields
    try:
        return date(int(year), int(_MONTH_INDEX.get(month, month)), int(day))
    except ValueError:
        return text


# Prefer complete objects over their component digits. Require distinctive case
# transitions or a machine-readable separator for names. Ordinary title words,
# abbreviations, units and chemical symbols need the surrounding prose.
_TOKEN = re.compile(
    r"(?P<control>\[\[PDF2ZH_(?:ITALIC_\d+_(?:BEGIN|END)|FLOW_\d+)\]\])"
    r"|(?P<formula>\{\s*[vV]\s*\d[\d\s]*\})"
    r"|(?P<citation>[\[［]\s*\d+(?:\s*[-–—,，]\s*\d+)*\s*[\]］])"
    rf"|(?P<date>(?<![\dA-Za-z])(?:{_DATE}|{_MONTH_YEAR})(?!\d))"
    rf"|(?P<identifier>{MATH_LETTER.pattern}|(?<![A-Za-z0-9_])(?:"
    r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+"
    r"|[A-Z][a-z]{2,}(?:[A-Z][a-z]{2,}|[A-Z]{2,})[A-Za-z0-9]*"
    r")(?![A-Za-z0-9_]))"
    r"|(?P<number>(?<![\d.])[+−-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
    r"(?:[Ee][+−-]?\d+)?(?:[ \t]*[%％‰])?)"
)


def _spans(text, start, end):
    pos = start
    for match in _TOKEN.finditer(text, start, end):
        if match.start() > pos:
            yield Span(Kind.PROSE, pos, match.start(), text[pos : match.start()])
        yield Span(Kind(match.lastgroup), match.start(), match.end(), match[0])
        pos = match.end()
    if pos < end:
        yield Span(Kind.PROSE, pos, end, text[pos:end])


def content_spans(text: str):
    """Return a non-overlapping partition in original character coordinates."""
    cursor = 0
    for literal in iter_protected_literals(text):
        yield from _spans(text, cursor, literal.start)
        yield Span(Kind.LITERAL, literal.start, literal.end, literal.text)
        cursor = literal.end
    yield from _spans(text, cursor, len(text))


def _number(text):
    value = unicodedata.normalize("NFKC", text).replace("−", "-").replace(",", "")
    return "".join(value.split()).replace("E", "e").lstrip("+")


_SCALES = {
    "thousand": 3,
    "million": 6,
    "billion": 9,
    "trillion": 12,
    "万": 4,
    "十万": 5,
    "百万": 6,
    "千万": 7,
    "亿": 8,
    "十亿": 9,
    "百亿": 10,
    "千亿": 11,
    "万亿": 12,
}
_SCALE_AFTER = re.compile(
    r"^(?:\s+(thousand|million|billion|trillion)\b|\s*(万亿|[十百千]?[万亿])(?![十百千万亿]))",
    re.I,
)


def _scaled_number(value, suffix):
    """Apply the written decimal scale exactly, without binary rounding."""
    if not re.fullmatch(r"-?\d+(?:\.\d+)?", value):
        return value
    scale = _SCALE_AFTER.match(suffix)
    if not scale:
        return value
    shift = _SCALES[(scale[1] or scale[2]).lower()]
    whole, _, fraction = value.lstrip("-").partition(".")
    digits = (whole + fraction[:shift].ljust(shift, "0")).lstrip("0") or "0"
    tail = fraction[shift:].rstrip("0")
    return (
        ("-" if value.startswith("-") else "") + digits + ("." + tail if tail else "")
    )


def _facts(text, values=None):
    numbers, names, markers, units = Counter(), Counter(), [], Counter()
    for span in content_spans(text):
        if span.kind == Kind.NUMBER:
            value = _number(span.text)
            left = text[max(0, span.start - 32) : span.start]
            right = text[span.end : span.end + 40]
            # The period in a compact label is punctuation. Do not confuse
            # it with a genuine fraction such as "gain .5".
            if value.startswith(".") and re.search(
                r"\b(?:Figs?|Eqs?|Refs?|Secs?|Nos?|pp?)$", left, re.I
            ):
                value = value[1:]
            # A temporal prefix attached to a year is not a numeric sign.
            if (
                re.fullmatch(r"-(?:1[5-9]|20)\d\d", span.text)
                and re.search(r"\b(?:mid|early|late)$", left, re.I)
                and re.match(r"(?:['’]?s)?(?![a-zA-Z\d])", right)
                and (
                    (span.text.endswith("0") and re.match(r"s\b", right))
                    or not unit_after_value(text, span.end)
                )
            ):
                value = value[1:]
            # An adjectival spin quantum number uses a hyphen, whereas
            # a signed projection such as "spin −1/2" keeps its sign.
            if (
                re.search(r"\bspin$", left, re.I)
                and re.fullmatch(r"-\d*[13579]", span.text)
                and re.match(
                    r"/2\s+(?:particles?|systems?|nuclei|spins?|atoms?|degrees?)\b",
                    right,
                    re.I,
                )
            ):
                value = value[1:]
            # A pair of panels is a range, not a negative measurement.
            if (
                value.startswith("-")
                and re.search(r"(?<![\d.])\d{1,3}\([a-z]\)$", left, re.I)
                and re.match(r"\([a-z]\)", right, re.I)
            ):
                value = value[1:]
            # A hyphen binds an unsigned count to its noun in attributive
            # compounds. Require a countable property and another word
            # after the integer, not a sign, decimal, range or SI value.
            if (
                re.fullmatch(r"-[1-9]\d*", span.text)
                and re.search(
                    r"\b(?:distance|length|rank|order|degree|dimension|pole)$",
                    left,
                    re.I,
                )
                and re.match(r"(?:\s+|-)[a-z]{3,}\b", right)
                and not unit_after_value(text, span.end)
            ):
                value = value[1:]
            # A prefix attached to a threshold ("sub-1 mW") uses a
            # hyphen as punctuation. An ordinary negative stays signed.
            suffix = (
                re.match(r"\s*[-‐‑]?\s*(\{v\d+\})", text[span.end : span.end + 32])
                if values
                else None
            )
            # A publisher can set a thin space as a protected glyph.
            # Look through that space for the unit, never through an
            # unknown symbol. Bind a signed power of ten to its marker.
            unit = unit_after_value(text, span.end)
            power = None
            if suffix and suffix[1] in values:
                value_text = values[suffix[1]]
                if (
                    value_text.isspace()
                    and "\n" not in value_text
                    and "\r" not in value_text
                ):
                    unit = unit_after_value(text, span.end + suffix.end())
                elif (
                    value.lstrip("-") == "10"
                    and re.fullmatch(r"[−+-]\d{1,3}", value_text.strip())
                    and suffix[0].lstrip() == suffix[1]
                ):
                    power = suffix[1]
            suffix_unit = suffix and unit_after_value(
                values.get(suffix[1], "").strip(), 0
            )
            # An en dash between values is a range. A leading, attached
            # dash in a measured quantity can instead be a printed minus.
            if (
                left.endswith("–")
                and span.text[:1].isdigit()
                and (
                    re.search(
                        r"(?:^|[\[(（]|\b(?:at|of|to|and|the|between|from)\s+)–$",
                        left,
                        re.I,
                    )
                    or (
                        values
                        and (relation := re.search(r"(\{v\d+\})\s*–$", left))
                        and re.search(
                            r"[=≈∼≃≡<>≤≥≲≳]$", values.get(relation[1], "").strip()
                        )
                    )
                )
                and (unit or suffix_unit or re.match(r"\s+to\s+[–−-]\d", right))
            ):
                value = "-" + value
            # Both hyphens in "2-to-20 GHz" join the range. Keep the
            # minus sign in "2 to -20", "2-to--20" and "to−20".
            range_end = (
                span.text.startswith("-")
                and re.search(r"(?:\d|\bd\.?c\.?)-to$", left, re.I)
                and (unit or suffix_unit)
            )
            if range_end:
                value = value[1:]
            prefixed = (
                span.text.startswith("-")
                and re.search(r"\b(?:sub|post|pre)$", left, re.I)
                and (unit or (power and left.lower().endswith("sub")) or suffix_unit)
            )
            if prefixed:
                value = value[1:]
            if power:
                units[value, power] += 1
            numbers[_scaled_number(value, right)] += 1
            # Names such as X1 and figure identifiers such as 2A are
            # not measurements. Require an explicit unit boundary.
            if (
                prefixed
                or range_end
                or (
                    re.search(r"\b(?:of|at|to|from)$", left, re.I)
                    and value.startswith("-")
                )
                or not (
                    span.start
                    and text[span.start - 1].isascii()
                    and text[span.start - 1].isalpha()
                )
            ):
                if (
                    unit == "A"
                    and re.fullmatch(r"\d{1,2}\.\d{1,2}", value)
                    and re.match(
                        r"\s+A\s+(?:\d+(?:[-. ]|[munp]?K|[nμµ]m\b|[munp]?W\b)|[a-z]{3,}[- ])",
                        right,
                    )
                    and (
                        (
                            re.search(r",\s*[“\"]$", left)
                            and re.match(
                                r"^\s*(?:\[\d+\]|\d{1,3}[A-Z]\.\s+[A-Z][\w-]+,)",
                                text,
                            )
                            and re.search(r",[”\"]\s+in\b", text[span.end :])
                        )
                        or (
                            re.search(r"\bet al\.\s+$", left)
                            and re.search(
                                r"\bIn (?:19|20)\d{2} [^\n]{3,70}\bConference\b",
                                text[span.end : span.end + 380],
                            )
                        )
                    )
                ):
                    # A numbered conference presentation beginning with
                    # an article. Keep the presentation number itself.
                    continue
                if (
                    unit == "A"
                    and not left.strip()
                    and re.fullmatch(r"\d{1,3}", value)
                    and re.match(
                        r"\s+A\s+(?:day|week|month|year)\s+(?:earlier|later|before|after)\b",
                        right,
                    )
                ):
                    # The preceding number labels a note whose first word
                    # is an article. It is not a measurement in amperes.
                    continue
                if (
                    unit == "A"
                    and re.fullmatch(r"(?:19|20)\d\d", value)
                    and re.match(
                        r"\s+A\s+(?:[A-Z]{2,8}\s+)?[a-z]{3,}\s+[a-z]{3,}", right
                    )
                    and re.search(r"(?:\b[A-Z]\s+|\bet al\.?\s+)$", left)
                    and re.search(r"\[\d{1,3}\]", text)
                ):
                    # In author-year bibliographies an initial title article
                    # is unrelated to amperes (e.g. "Miller R 2001 A new ...").
                    continue
                if unit and (
                    len(unit) > 1
                    or unit in {"Ω", "K"}
                    or text[span.end : span.end + 1].isspace()
                    or text[span.end : span.end + 1] in {"-", "‐", "‑"}
                    or not text[span.end : span.end + 1].isascii()
                ):
                    units[value, unit] += 1
        elif span.kind == Kind.DATE:
            numbers[_date_key(span.text)] += 1
        elif span.kind in (Kind.LITERAL, Kind.IDENTIFIER):
            names[span.text] += 1
        elif span.kind == Kind.FORMULA:
            markers.append("".join(span.text.split())[2:-1])
    return numbers, names, tuple(markers), units


_DOUBLE_LIMIT = re.compile(
    r"\b(?:greater than|larger than|more than|less than|smaller than|"
    r"above|below|at least|at most|exceeds?)\s+twice\s+(?:the|its|our|a)\b",
    re.I,
)
_TWOFOLD_ZH = re.compile(
    r"(?<![零一二两三四五六七八九十百千点\d.])[二两2]\s*倍|(?<![\d.])2\s*[×✕]"
)


def _numeric_word_equivalents(source, target):
    """Build a comparison copy for exact Chinese number phrases.

    Require a matching source phrase for every substitution. Ordinary
    measurements, extra occurrences, labels and manuscript text are left
    untouched, including the text ultimately passed to the renderer.
    """
    # In technical prose "10s of MHz" means tens of megahertz, whereas
    # "10 s" is a precise duration. Only restore the comparison copy when
    # both the grammatical construction and the physical unit agree.
    if "s of" in source:
        for match in re.finditer(
            r"(?<![\w.])(?P<n>10|100|1000)s of (?P<u>[kMG]?Hz|nanoseconds|microseconds|milliseconds)\b",
            source,
        ):
            magnitude = {"10": "十", "100": "百", "1000": "千"}[match["n"]]
            unit = {
                "nanoseconds": r"纳秒|ns",
                "microseconds": r"微秒|[μµ]s",
                "milliseconds": r"毫秒|ms",
            }.get(match["u"], match["u"])
            target = re.sub(
                rf"(?:数|几){magnitude}\s*(?:{unit})(?![a-zA-Z])",
                match[0],
                target,
                count=1,
            )
    # Some English pairs share a single percentage sign. Accept a repeated
    # sign only for the identical pair in the translated range or list.
    for pair in re.finditer(
        r"(?<![\w.+−-])(\d+(?:\.\d+)?)\s+(?:and|to)\s+(\d+(?:\.\d+)?)\s*%",
        source,
        re.I,
    ):
        a, b = map(re.escape, pair.groups())
        target = re.sub(
            rf"(?<![\d.+−-])({a})\s*[%％](?=\s*(?:和|与|及|、|至|到|降至|升至|降到|升到|–)\s*{b}\s*[%％])",
            r"\1",
            target,
            count=1,
        )
    if re.search(r"\b(?:thousand|million|billion|trillion)\b", source, re.I):
        # Chinese words are eligible only next to explicit decimal scales.
        # An unscaled numeral in running prose stays untouched.
        target = re.sub(
            r"(?<![〇零一二三四五六七八九十百千万亿两\d.])([一二三四五六七八九两])(?=[十百千]?[万亿])",
            lambda m: "2" if m[1] == "两" else str("〇一二三四五六七八九".index(m[1])),
            target,
        )
    # Compare a decade only against its exact century and decade in
    # the source. Keep distinct dates, durations and negative numbers.
    for decade in re.finditer(r"\b((?:1[5-9]|20)\d0)['’]?s\b", source):
        year = int(decade[1])
        if year % 100:
            target = re.sub(
                rf"(?<![\d+−-]){year//100+1}\s*世纪\s*{year%100}\s*年代",
                f"{year}年代",
                target,
                count=1,
            )
    for digit, name in enumerate("一二三四", 1):
        token = f"{digit}D"
        count = len(re.findall(rf"(?<![a-zA-Z0-9]){digit}[-‐‑]?D\b", source, re.I))
        if count:
            target = re.sub(
                rf"(?<![〇一二三四五六七八九十百千两]){name}维",
                token,
                target,
                count=count,
            )
    for denom, word in (
        (10, "十"),
        (100, "百"),
        (1000, "千"),
        (10000, "万"),
        (1000000, "百万"),
    ):
        count = len(
            re.findall(
                rf"\bone part in (?:{denom}|{denom:,})(?![0-9]|[.,]\d)", source, re.I
            )
        )
        if count:
            target = re.sub(
                rf"(?<![〇一二三四五六七八九十百千万两\d]){word}分之一(?![〇一二三四五六七八九十百千万两\d])"
                rf"|(?<![\d.])1\s*/\s*{denom}(?!\d|[.,]\d)",
                f"one part in {denom} ",
                target,
                count=count,
            )
    # Only replace an introduced numeral if the same comparison occurs
    # in the source. Do not excuse a missing or changed measured value.
    for english, chinese in (
        (r"\b(?:sub[- ]unity|below unity|less than unity)\b", r"低于|小于"),
        (r"\b(?:near[- ]unity|close to unity|nearly unity)\b", r"接近于?|近乎"),
        (r"\b(?:above unity|greater than unity)\b", r"大于|高于"),
    ):
        count = len(re.findall(english, source, re.I))
        if count:
            target = re.sub(
                rf"((?:{chinese})[ \t]*)1(?![A-Za-z0-9_.%％]|[ \t]*[A-Za-zμµ])",
                lambda m: m[0] if unit_after_value(target, m.end()) else m[1] + "一",
                target,
                count=count,
            )
    twice = len(_DOUBLE_LIMIT.findall(source))
    if twice:
        target = re.sub(r"(?<![\d.])2(?=\s*[倍×✕])", "两", target, count=twice)
    for n, name in enumerate(
        "one two three four five six seven eight nine ten".split(), 1
    ):
        count = len(re.findall(rf"(?<![\w-]){name}\s+times\b", source, re.I))
        if count:
            target = re.sub(rf"(?<![\d.]){n}(?=[ \t]*倍)", name, target, count=count)
    for base in re.findall(
        r"\b([1-9]\d{1,5}) times (?:lower|smaller|less)\b", source, re.I
    ):
        target = re.sub(
            rf"(?<![\d.])1[ \t]*/[ \t]*{base}(?!\d|[.,]\d)", base, target, count=1
        )
    for unit, forms in (
        ("nanoampere", r"nA|纳安"),
        ("nanosecond", r"ns|纳秒"),
        ("millisecond", r"ms|毫秒"),
    ):
        count = len(re.findall(rf"\bsub-?{unit}\b", source, re.I))
        if count:
            target = re.sub(
                rf"(?:低于|小于|不足|少于|不到|<)\s*1\s*(?:{forms})(?![A-Za-z])",
                "sub" + unit,
                target,
                count=count,
            )
    return target


def _shared_range_units(text):
    """Optional explicit unit on the first bound of a range.

    '200 down to 30 nm' and '200 nm 至 30 nm' express the same units.
    Require both a range construction and the unit at its other end.
    """
    optional = Counter()
    for m in re.finditer(
        r"(?<![\w.])([+−-]?\d+(?:\.\d+)?)\s+"
        r"(?:(?:down|up)\s+)?to\s+[+−-]?\d+(?:\.\d+)?(?![\d.])",
        text,
        re.I,
    ):
        unit = unit_after_value(text, m.end())
        if unit:
            optional[_number(m[1]), unit] += 1
    return optional


def _repeated_pair_units(source, target):
    """Prove a shared unit for a pair, including the order in the translation."""
    extra = Counter()
    quantity = r"([+−-]?\d+(?:\.\d+)?)"
    unit = r"([fpnμµumckMGT]?(?:Hz|s|V|W|A|J|K|Pa|mol|eV|F|Ω))"
    rendered = Counter()
    for m in re.finditer(
        rf"(?<![A-Za-z\d.]){quantity}\s*{unit}\s*(?:和|与|及|、|以及)\s*"
        rf"{quantity}\s*\2(?![A-Za-z\d])",
        target,
    ):
        rendered[_number(m[1]), _number(m[3]), m[2]] += 1
    for m in re.finditer(
        rf"(?<![\w.]){quantity}\s+and\s+{quantity}\s+{unit}(?![A-Za-z\d])", source
    ):
        first, last, suffix = _number(m[1]), _number(m[2]), m[3]
        key = (first, last, suffix)
        if not rendered[key]:
            continue
        # Require explicit pairing or a plural physical quantity. A list
        # mixing independent measurements does not establish a shared unit.
        if not (
            re.match(r"(?:\s+[a-z-]+){0,3},?\s+respec-?\s*tively\b", source[m.end() :])
            or re.search(
                r"\b(?:frequencies|durations|temperatures|voltages|currents|powers|times)"
                r"(?:\s+[a-z-]+){0,6}\s+(?:are|were|of|at)\s+$",
                source[max(0, m.start() - 100) : m.start()],
                re.I,
            )
        ):
            continue
        extra[first, suffix] += 1
        rendered[key] -= 1
    return extra


def _valid_controls(target, allowed_styles):
    active = None
    seen = set()
    for match in ITALIC_TAG_RE.finditer(target):
        if match[2] == "BEGIN" and active is None:
            if match[1] not in allowed_styles or match[1] in seen:
                return False
            seen.add(match[1])
            active = match[1]
        elif match[2] == "END" and active == match[1]:
            active = None
        else:
            return False
    residual = _FORMULA_MARKER_RE.sub("", ITALIC_TAG_RE.sub("", target))
    return (
        active is None
        and "[[pdf2zh_" not in residual.lower()
        and not re.search(r"\{\s*[vV](?:\d|\s|[}]|$)", residual)
    )


@dataclass(frozen=True, slots=True)
class ContentContract:
    """Capture facts before the backend sees this paragraph."""

    source: str
    numbers: Counter
    identifiers: Counter
    markers: tuple[str, ...]
    units: Counter
    measurements: Counter
    trailing: Counter

    @classmethod
    def capture(cls, text, values):
        text = normalize_protected_literals(text)
        return cls(
            text,
            *_facts(text, values),
            measurement_bindings(text, values),
            edge_bindings(text, values),
        )

    def violation(self, target, values, *, styles=None, allow_reorder=None):
        if self.source.strip() and not target.strip():
            return "empty_translation"
        allowed_styles = {
            key
            for key in self.markers
            if styles and len(key) <= 9 and int(key) in styles
        }
        if not _valid_controls(target, allowed_styles):
            return "invalid_control"
        if self.source == target:
            return None
        target = normalize_protected_literals(target)
        numbers, identifiers, markers, units = _facts(target, values)
        expected = self
        if styles and markers != self.markers:
            # A confirmed italic *word* may be exposed as translatable prose.
            # An actual formula may never be consumed by an italic tag.
            def expand(match):
                key = match[1]
                if key not in markers and key.isdecimal() and len(key) <= 9:
                    return styles.get(int(key), match[0])
                return match[0]

            expected = self.capture(_FORMULA_MARKER_RE.sub(expand, self.source), values)
        if expected.markers != markers:
            if (
                Counter(expected.markers) != Counter(markers)
                or allow_reorder is None
                or not allow_reorder(expected.source, target)
            ):
                return "formula_mismatch"
        if identifiers != expected.identifiers:
            return "identifier_mismatch"
        if (
            "twice" in expected.source.lower()
            and re.search(r"[\u3400-\u9fff]", target)
            and len(_DOUBLE_LIMIT.findall(expected.source))
            > len(_TWOFOLD_ZH.findall(target))
        ):
            return "number_mismatch"
        if (
            "[" in expected.source
            or "［" in expected.source
            or "[" in target
            or "［" in target
        ) and has_changed_numeric_citations(expected.source, target):
            return "citation_mismatch"
        if expected.numbers != numbers or (
            "分之一" in target and "one part in" in expected.source.lower()
        ):
            equivalent = _numeric_word_equivalents(expected.source, target)
            numbers, _, _, units = _facts(equivalent, values)
            if numbers != expected.numbers:
                return "number_mismatch"
        if expected.units and expected.units != units:
            if expected.units - units or not (
                units - expected.units
                <= (
                    _shared_range_units(expected.source)
                    + _repeated_pair_units(expected.source, target)
                )
            ):
                return "measurement_mismatch"
        if expected.measurements and expected.measurements != measurement_bindings(
            target, values
        ):
            return "measurement_mismatch"
        if expected.trailing and not expected.trailing <= edge_bindings(target, values):
            return "measurement_mismatch"
        return None
