from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

ROLE_TRANSLATE = "translate"
ROLE_PRESERVE = "preserve"
ROLE_REFERENCE = "reference"
ROLE_AFFILIATION = "affiliation"
RUNNING_HEADER_REGION_KIND = "running_header"

_TRANSLATABLE_CAPTION_REGION_KINDS = frozenset(
    {"figure_caption", "table_caption", "table_footnote"}
)
_RUNNING_HEADER_SOURCE_REGION_KINDS = frozenset({"", "plain text"})


_PANEL_CREDIT = (
    r"[a-z]\s*,\s*[Rr]ef\.\s*\d+[a-z]?"
    r"(?:\s*,?\s*[©Ⓒ]\s*(?:19|20)\d{2}\s+[A-Z][A-Za-z0-9.-]*)?"
)
_PANEL_CREDITS = re.compile(
    rf"(?:^|(?<=:))\s*{_PANEL_CREDIT}(?:\s*;\s*{_PANEL_CREDIT})*[.;]?\s*$"
)


def split_panel_credits(text: str) -> tuple[str, str] | None:
    """Keep panel letters, reference numbers and copyright holders together."""
    if "©" not in text and "Ⓒ" not in text:
        return None
    match = _PANEL_CREDITS.search(text)
    if match and re.search(r"[©Ⓒ]", match[0]):
        return text[: match.start()], match[0]
    return None


def is_software_release_reference(text: str) -> bool:
    """A product/module/release citation has no translatable work title."""
    return bool(
        re.fullmatch(
            r"\s*(?:\[\d+\]|\d+[.)])\s*"
            r"[“\x22][A-Za-z0-9+.-]+(?: [A-Za-z0-9+.-]+){0,5},?[”\x22],?\s+"
            r"[A-Z0-9][a-zA-Z0-9+.-]*(?:\s+[A-Z0-9][a-zA-Z0-9+.-]*){0,3},\s*"
            r"(?i:release|version)\s*,?\s*[RrVv]?\d+(?:\.\d+)*,\s*"
            r"(?:19|20)\d{2}\.?\s*",
            text,
        )
    )


def is_correspondence_names(text: str) -> bool:
    """Stand-alone names following correspondence or contribution labels."""
    text = text.strip()
    name = r"(?:[A-Z]\.\s*){1,4}[A-ZÀ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+"
    word = r"[A-ZÀ-Þ][a-zà-öø-ÿ'’\-]+"
    full_name = rf"{word}\s+(?:[A-Z]\.\s+){{0,2}}{word}"
    return bool(
        re.fullmatch(rf"{name}\s+(?:or|and)\s+{name}\.?", text)
        or re.fullmatch(rf"\[\[PDF2ZH_FLOW_\d+\]\]\s*\({name}\)\.?", text)
        or (
            re.search(r"\s[A-Z]\.\s", text)
            and re.fullmatch(rf"{full_name},\s+{full_name}\.", text)
        )
    )


def is_quantum_gate_label(text: str) -> bool:
    """Preserve a standalone standard gate identifier, never surrounding prose."""
    if re.fullmatch(
        r"(?:Pauli[-–](?:[XYZ]|\{v\d+\})|Hadamard\s*\((?:H\)|\{v\d+\}\)?)|\(CNOT\))",
        text.strip(),
    ):
        return True
    return bool(
        re.fullmatch(
            r"(?:√\s*)?(?:iSWAP|SWAP|CNOT|CX|CY|CZ|CV|CCX|CCZ|QFT|ECP|fSim)"
            r"(?:†|[1-9]\d?/[1-9]\d?|\^(?:[1-9]\d?/[1-9]\d?|"
            r"\([1-9]\d?/[1-9]\d?\)|\{[1-9]\d?/[1-9]\d?\}))?",
            text.strip(),
        )
    )


def is_publication_catalogue(text: str) -> bool:
    """An entire publisher/year field contains no prose to translate."""
    publisher = (
        r"(?:Springer(?:[- ]Verlag)?|Wiley(?:[- ](?:VCH|IEEE))?|Elsevier|"
        r"Prentice[- ]Hall|Academic Press|(?:[A-Z][A-Za-z'-]+\s+){1,4}University Press|"
        r"Association for Computing Machinery|Institute of Electrical and Electronics Engineers)"
    )
    place = r"[A-Z][A-Za-z .'-]{1,50}"
    catalogue = rf"{publisher},\s*(?:{place},\s*){{0,2}}(?:19|20)\d{{2}}"
    return (
        re.fullmatch(rf"(?:\({catalogue}\)|{catalogue})[.,]?\s*", text.strip())
        is not None
    )


@dataclass(frozen=True)
class SourceSegment:
    index: int
    text: str
    x0: float = 0.0
    x1: float = 0.0
    y0: float = 0.0
    y1: float = 0.0
    size: float = 0.0
    page_width: float = 0.0
    break_offsets: tuple[int, ...] = ()
    region_kind: str = ""
    page_height: float = 0.0
    page_index: int = 0
    body_text_at_top: bool = False


def is_running_header_segment(segment: SourceSegment) -> bool:
    """Return whether an ordinary segment is a top-margin running header.

    Journal running heads are often split into several parser segments by page
    numbers, dates, or styled spans. Their stable signal is geometry: a single
    short line inside the page's very top margin. Semantic regions such as
    titles and captions are deliberately excluded even when a layout model
    places them near the top of a page.
    """

    if (
        segment.body_text_at_top
        or segment.region_kind not in _RUNNING_HEADER_SOURCE_REGION_KINDS
    ):
        return False
    page_height = float(segment.page_height)
    if page_height <= 0.0:
        return False
    if not segment.text.strip() or segment.size <= 0.0:
        return False
    line_height = float(segment.y1) - float(segment.y0)
    if line_height <= 0.0:
        return False
    if segment.y0 < page_height * 0.94:
        return False
    if segment.y1 > page_height * 1.01:
        return False
    if segment.size > page_height * 0.016:
        return False
    return line_height <= max(segment.size * 1.5, page_height * 0.015)


@dataclass(frozen=True)
class ReferenceMarker:
    start: int
    end: int
    label: str
    number: int | None
    prefix: str
    kind: str
    raw: str


@dataclass(frozen=True)
class ReferenceRegion:
    start: int
    end: int
    markers: tuple[ReferenceMarker, ...]


@dataclass(frozen=True)
class SegmentPart:
    role: str
    text: str
    break_before: bool = False


@dataclass(frozen=True)
class SegmentPlan:
    source: SourceSegment
    parts: tuple[SegmentPart, ...]


@dataclass(frozen=True)
class ExactReplacement:
    source: str
    translated: str


_FORMULA_RE = re.compile(r"\{\s*v([\d\s]+)\s*\}", re.IGNORECASE)


def is_stoichiometric_fragment(text: str, formula_texts: Sequence[str]) -> bool:
    """Identify a complete formula split at its first subscript by the PDF."""
    if not formula_texts or not re.fullmatch(
        r"\s*\(?[A-Z][a-z]?\{v\d{1,8}\}\.?\s*", text
    ):
        return False
    from pdf2zh.translation_quality import chemical_formula_elements

    index = int(_FORMULA_RE.search(text)[1])
    if index >= len(formula_texts) or not formula_texts[index]:
        return False
    resolved = _FORMULA_RE.sub(lambda m: formula_texts[index], text).strip().rstrip(".")
    if not re.fullmatch(r"[A-Za-z\d()+.−\-]+", resolved):
        return False
    if resolved.count("(") != resolved.count(")") or not re.search(r"\d", resolved):
        return False
    chains = re.findall(r"\(([^()]+)\)(?:\d+[−-])?[xyz]", resolved)
    if chains:
        remainder = re.sub(r"\([^()]+\)(?:\d+[−-])?[xyz]", "", resolved)
        return not remainder and all(
            len(chemical_formula_elements(c)) >= 2 for c in chains
        )
    return len(chemical_formula_elements(resolved)) >= 2


def is_table_function_call(text: str, formula_texts: Sequence[str]) -> bool:
    """Only preserve complete calls whose argument list is data, not prose."""
    if not re.match(r"^[a-z][\w.]*\(", text.strip()):
        return False
    expression = _FORMULA_RE.sub(
        lambda match: (
            formula_texts[int(match[1])]
            if match[1].isdecimal()
            and len(match[1]) <= 8
            and int(match[1]) < len(formula_texts)
            else match[0]
        ),
        text.strip(),
    )
    operand = r"(?:[a-zA-Z]|[-+]?\d+(?:\.\d+)?)"
    argument = r"(?:[A-Za-z_]\w*|[-+]?\d+(?:\.\d+)?)"
    if re.fullmatch(
        rf"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\(\s*(?:{argument}(?:\s*,\s*{argument})*)?\s*\)",
        expression,
    ):
        return True
    return bool(
        re.fullmatch(
            rf"[a-z][A-Za-z0-9_.]*\(\s*{operand}(?:\s*,\s*{operand})+\s*\)",
            expression,
        )
    )


_PLACEHOLDER_RE = re.compile(r"\{\s*v[\d\s]+\s*\}", re.IGNORECASE)
_REFERENCE_HEADING_RE = re.compile(
    r"\s*(?:references(?:\s+and\s+notes)?|methods\s+references|"
    r"bibliography|literature\s+cited)\s*[:.]?\s*",
    re.IGNORECASE,
)
_PUBLICATION_BADGE_PREFIX_RE = re.compile(
    r"^(\s*(?:(?:ARTICLE\s+OPEN(?:\s+ACCESS)?|OPEN\s+ACCESS|"
    r"RESEARCH\s+ARTICLE|ORIGINAL\s+ARTICLE|REVIEW\s+ARTICLE|"
    r"BRIEF\s+COMMUNICATION|PERSPECTIVE|EDITORIAL)\s+))(?=\S)",
    re.IGNORECASE,
)
_SECTION_STOP_RE = re.compile(
    r"\s*(?:methods|acknowledg(?:e)?ments?|author\s+contributions?|"
    r"competing\s+interests?|data\s+availability|code\s+availability|"
    r"additional\s+information|publisher[’']s\s+note|"
    r"supplementary\s+(?:information|materials))\b",
    re.IGNORECASE,
)
_INLINE_STOP_RE = re.compile(
    r"(?<=[.!?])\s+(?=(?:methods|acknowledg(?:e)?ments?|"
    r"author\s+contributions?|competing\s+interests?|data\s+availability|"
    r"code\s+availability|additional\s+information|publisher[’']s\s+note|"
    r"supplementary\s+(?:information|materials))\b)",
    re.IGNORECASE,
)
_BIOGRAPHY_RE = re.compile(
    r"\s+(?=[A-Z][A-Za-zÀ-ÖØ-öø-ÿ.'’\- ]{2,100}\breceived\s+the\b)",
    re.IGNORECASE,
)
_AFFILIATION_RE = re.compile(
    r"\b(?:Department|School|Faculty|Institute|Institut|Laboratory|"
    r"Laboratoire|Center|Centre|College|University|Universit[ée]|"
    r"Division|Research\s+Center|Research\s+Centre|National\s+Laboratory|"
    r"Google\s+Research|IBM\s+Quantum|Microsoft\s+Quantum|"
    r"Quantum\s+AI|Academy\s+of\s+Sciences)\b",
    re.IGNORECASE,
)
_AFFILIATION_NOTE_RE = re.compile(
    r"\b(?:These\s+authors\s+contributed\s+equally|Equal\s+contribution|"
    r"Corresponding\s+authors?|Correspondence|Present\s+address|"
    r"Current\s+address|Also\s+at|Electronic\s+mail|E-?mail)\b",
    re.IGNORECASE,
)
_AUTHOR_PROSE_RE = re.compile(
    r"\b(?:we|this|these|that|show|shows|report|reports|demonstrate|"
    r"demonstrates|thank|thanks|conceived|performed|wrote|contributed|"
    r"developed|measured|analysed|analyzed|investigated|received\s+the)\b",
    re.IGNORECASE,
)
_AUTHOR_NAME_PATTERNS = (
    re.compile(r"(?<![A-Za-z])(?:[A-Z]\.(?:\s*)?){1,4}" r"[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+"),
    re.compile(
        r"(?<![A-Za-z])[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{1,}"
        r"\s+[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{1,}"
    ),
    re.compile(
        r"(?<![A-Za-z])[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{1,},\s*" r"(?:[A-Z]\.(?:\s*)?){1,4}"
    ),
)


def _compact_digits(value: str) -> str:
    return re.sub(r"\s+", "", value)


def _formula_marker_number(
    match: re.Match[str], formula_texts: Sequence[str]
) -> int | None:
    try:
        formula_index = int(_compact_digits(match.group(1)))
        formula_text = formula_texts[formula_index]
    except (IndexError, TypeError, ValueError):
        return None
    normalized = _compact_digits(formula_text)
    # A superscript number and an overprinted, unmapped accent on the
    # following initial may occupy one run. Keep the run intact. Its number
    # must still satisfy the surrounding citation and sequence checks.
    decorated = re.fullmatch(r"(\d{1,3})\(cid:\d+\)", normalized)
    if decorated:
        normalized = decorated[1]
    wrapped = re.fullmatch(
        r"(?:\((\d{1,3})\)|\[(\d{1,3})\]|（(\d{1,3})）|［(\d{1,3})］)", normalized
    )
    if wrapped is not None:
        # Publishers may place an entire bibliography label in one protected
        # font run. Keep its token/glyphs intact while recovering the number for
        # sequence detection; author/volume exclusions and citation confidence
        # are still enforced by the caller.
        normalized = next(value for value in wrapped.groups() if value is not None)
    if not normalized.isdecimal():
        return None
    return int(normalized)


def _numbered_marker(
    match: re.Match[str], kind: str, prefix: str = ""
) -> ReferenceMarker:
    number = int(_compact_digits(match.group(1)))
    return ReferenceMarker(
        match.start(),
        match.end(),
        f"{prefix}{number}",
        number,
        prefix,
        kind,
        match.group(0),
    )


def find_reference_markers(
    text: str, formula_texts: Sequence[str] = ()
) -> tuple[ReferenceMarker, ...]:
    """Find common bibliography markers without deciding that text is a bibliography."""
    markers: list[ReferenceMarker] = []

    numbered_patterns = (
        (r"[\[［]\s*(\d(?:\s*\d){0,2})\s*[\]］]", "bracket"),
        (
            r"[\[［]\s*[Ss]\s*(\d(?:\s*\d){0,2})\s*[\]］]",
            "supplement-bracket",
        ),
        (
            r"(?<![\dA-Za-z])[(（]?\s*[Ss]\s*(\d(?:\s*\d){0,2})" r"\s*[.．。)）](?=\s)",
            "supplement",
        ),
        (
            r"(?<![\dA-Za-z])[(（]\s*(\d(?:\s*\d){0,2})\s*[)）]"
            r"(?=\s*(?:\([a-z]\)\s*)?[A-Z])",
            "parenthetical",
        ),
        (
            r"(?<![\dA-Za-z(（])(\d(?:\s*\d){0,2})\s*[)）]" r"(?=\s*[A-Z])",
            "closing",
        ),
        (
            r"(?<![\dA-Za-z/])(\d(?:\s*\d){0,2})\s*[.．。](?=\s)",
            "dotted",
        ),
        (
            r"(?<![\dA-Za-z])(\d(?:\s*\d){0,2})"
            r"(?=(?:[A-Z]\.(?:-?[A-Z]\.)?\s*){1,4}[A-Z])",
            "tight-initial",
        ),
        (
            r"(?<![\dA-Za-z])(\d(?:\s*\d){0,2})"
            r"(?=[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+[,\s])",
            "tight-surname",
        ),
        (
            r"(?<![\dA-Za-z])(\d(?:\s*\d){0,2})"
            r"(?=[A-Z][A-Za-z]{0,2}\s+[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+\b)",
            "tight-given-initial",
        ),
    )
    for pattern, kind in numbered_patterns:
        prefix = "S" if kind.startswith("supplement") else ""
        for match in re.finditer(pattern, text):
            if kind in {"bracket", "supplement-bracket"} and re.search(
                r"\bRefs?\.\s*$", text[: match.start()], re.IGNORECASE
            ):
                # A supplemental-material note can cite the next reference
                # before its actual bibliography entry.  Do not let that inline
                # ``Ref. [29]`` consume the next number in the entry sequence.
                continue
            markers.append(_numbered_marker(match, kind, prefix))

    for match in _FORMULA_RE.finditer(text):
        number = _formula_marker_number(match, formula_texts)
        if number is None:
            continue
        # A superscript affiliation marker follows an author name, whereas a
        # numbered bibliography marker starts a new entry.  Rejecting formula
        # placeholders attached to a word prevents author bylines such as
        # ``A. Smith{v1}, B. Jones{v2}`` from being split as references.
        prefix = text[: match.start()]
        # A font-isolated journal volume after "2019," is not the next
        # reference number, even when that volume happens to equal it.
        resolved_prefix = _FORMULA_RE.sub(
            lambda item: (
                formula_texts[int(_compact_digits(item[1]))]
                if int(_compact_digits(item[1])) < len(formula_texts)
                else item[0]
            ),
            prefix,
        )
        if re.search(r"(?<!\d)(?:19|20)\d{2}[a-z]?\s*,\s*$", resolved_prefix, re.I):
            continue
        if (
            re.search(
                r"[0-9A-Za-zÀ-ÖØ-öø-ÿ'’\-]\s*$",
                prefix,
            )
            and _REFERENCE_HEADING_RE.fullmatch(prefix) is None
        ):
            continue
        markers.append(
            ReferenceMarker(
                match.start(),
                match.end(),
                str(number),
                number,
                "",
                "formula",
                match.group(0),
            )
        )

    priority = {
        "bracket": 8,
        "supplement-bracket": 8,
        "supplement": 7,
        "dotted": 6,
        "parenthetical": 5,
        "closing": 4,
        "tight-initial": 3,
        "tight-surname": 2,
        "formula": 1,
    }
    selected: list[ReferenceMarker] = []
    for marker in sorted(
        markers, key=lambda item: (item.start, -priority.get(item.kind, 0), item.end)
    ):
        overlap_index = next(
            (
                index
                for index, existing in enumerate(selected)
                if marker.start < existing.end and existing.start < marker.end
            ),
            None,
        )
        if overlap_index is None:
            selected.append(marker)
            continue
        if priority.get(marker.kind, 0) > priority.get(selected[overlap_index].kind, 0):
            selected[overlap_index] = marker
    return tuple(sorted(selected, key=lambda item: (item.start, item.end)))


def is_explanatory_reference_note(text: str) -> bool:
    """Recognize prose notes which occupy a numbered bibliography entry."""
    return bool(
        re.match(
            r"^\s*(?:See|Consult)\s+(?:(?:the|our|online)\s+)?"
            r"(?:Supplemental|Supplementary)\s+(?:Materials?|Information)\b",
            text,
            re.IGNORECASE,
        )
    )


def reference_entry_score(text: str) -> int:
    """Return a conservative bibliography-likeness score for one source entry."""
    compact = re.sub(r"\s+", " ", text).strip()
    if not compact:
        return 0

    score = 0
    author_patterns = (
        r"(?:[A-Z]\.(?:\s*)?){1,4}[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+",
        r"[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{2,},\s*(?:[A-Z]\.(?:\s*)?){1,4}",
        r"[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{2,}\s+(?:[A-Z]\s*){1,3}"
        r"(?:et\s*(?:\{\s*v\d+\s*\})?\s*al\.?|and\b)",
    )
    if any(re.search(pattern, compact) for pattern in author_patterns):
        score += 2
    if re.search(r"(?:19|20)\d{2}", compact):
        score += 1
    if re.search(
        r"\b(?:doi|arxiv|preprint|vol\.?|no\.?|pp?\.?|"
        r"nature|science|physical\s+review|phys\.?\s*rev|"
        r"ieee|journal|proceedings|proc\.?|springer|wiley|elsevier|"
        r"university\s+press|rev\.?\s*mod|quantum|appl\.?\s*phys)\b",
        compact,
        re.IGNORECASE,
    ):
        score += 1
    if re.search(r"https?://|www\.|10\.\d{4,9}/", compact, re.IGNORECASE):
        score += 1
    if re.search(r"\b\d{1,4}\s*,\s*(?:[A-Za-z]?\d{2,}|\d+[-–]\d+)\b", compact):
        score += 1
    if compact.count(",") >= 2:
        score += 1
    return score


def _reference_scoring_text(
    text: str,
    formula_texts: Sequence[str],
) -> str:
    """Expose protected bibliography metadata only to the structure scorer.

    PDF reference lists frequently typeset the journal, volume, pages, and year
    in italic faces.  The converter correctly protects those glyphs as ``{vN}``,
    but scoring the opaque marker alone can make a later reference page look like
    ordinary numbered prose.  Reconstructing the value here is read-only: the
    original entry and formula placeholders still flow unchanged to translation
    and rendering.
    """

    def replace(match: re.Match[str]) -> str:
        try:
            index = int(_compact_digits(match.group(1)))
            value = formula_texts[index]
        except (IndexError, TypeError, ValueError):
            return match.group(0)
        return f" {value} "

    return _FORMULA_RE.sub(replace, text)


def _sequence_from(
    markers: Sequence[ReferenceMarker], start_index: int
) -> tuple[ReferenceMarker, ...]:
    first = markers[start_index]
    if first.number is None:
        return ()
    sequence = [first]
    expected = first.number + 1
    for marker in markers[start_index + 1 :]:
        if marker.prefix != first.prefix or marker.number is None:
            continue
        if marker.number == expected:
            sequence.append(marker)
            expected += 1
    return tuple(sequence)


def _entry_texts(
    text: str, markers: Sequence[ReferenceMarker], end: int
) -> tuple[str, ...]:
    entries = []
    for index, marker in enumerate(markers):
        next_start = markers[index + 1].start if index + 1 < len(markers) else end
        entries.append(text[marker.start : next_start])
    return tuple(entries)


def _reference_sequence_is_confident(
    text: str,
    markers: Sequence[ReferenceMarker],
    heading_hint: bool,
    expected_number: int | None,
    expected_prefix: str,
    end: int,
    scores: Sequence[int] | None = None,
) -> bool:
    if not markers:
        return False
    entries = _entry_texts(text, markers, end)
    if scores is None:
        scores = [reference_entry_score(entry) for entry in entries]
    strong_entries = sum(score >= 3 for score in scores)
    first = markers[0]
    expected_match = (
        expected_number is not None
        and first.number == expected_number
        and first.prefix == expected_prefix
    )
    starts_entry = not text[: first.start].strip()

    if first.kind in {"parenthetical", "closing"}:
        if len(markers) >= 3:
            return strong_entries >= 2
        if len(markers) == 2:
            return strong_entries == 2 and (heading_hint or expected_match)
        if expected_match and starts_entry:
            # A bibliography can finish with unpublished observations or a
            # software catalogue rather than a journal/year/volume record.
            # Require the exact next number established by real references,
            # plus substantial author or version/publisher evidence.
            if scores[0] >= 4 and _count_author_names(entries[0]) >= 3:
                return True
            if scores[0] >= 3 and re.search(
                r"\bv\d+\.\d+(?:\.\d+)?\s*;\s*[^:\n]{3,100}:",
                entries[0],
                re.I,
            ):
                return True
        return scores[0] >= 5 and (heading_hint or expected_match)
    if first.kind == "formula":
        if len(markers) >= 3:
            return strong_entries >= 2
        if len(markers) == 2:
            return strong_entries == 2
        return scores[0] >= 5 and (heading_hint or expected_match or starts_entry)
    if len(markers) >= 3 and strong_entries >= 2:
        return True
    if len(markers) == 2 and strong_entries == 2:
        return True
    if len(markers) == 1:
        return scores[0] >= 4 and (heading_hint or expected_match or starts_entry)
    return heading_hint and strong_entries >= 1


def _reference_region_end(text: str, last_marker: ReferenceMarker) -> int:
    candidates = []
    for pattern in (_INLINE_STOP_RE, _BIOGRAPHY_RE):
        match = pattern.search(text, last_marker.end)
        if match:
            candidates.append(match.start())
    return min(candidates) if candidates else len(text)


def split_numbered_reference_region(
    text: str,
    formula_texts: Sequence[str] = (),
    expected_number: int | None = None,
    heading_hint: bool = False,
    expected_prefix: str = "",
) -> ReferenceRegion | None:
    markers = find_reference_markers(text, formula_texts)
    if not markers:
        return None

    best: tuple[ReferenceMarker, ...] = ()
    best_end = len(text)
    best_score: tuple[int, int, int, int] = (-1, -1, -1, -1)
    for index in range(len(markers)):
        sequence = _sequence_from(markers, index)
        if not sequence:
            continue
        end = _reference_region_end(text, sequence[-1])
        entries = _entry_texts(text, sequence, end)
        entry_scores = [
            reference_entry_score(_reference_scoring_text(entry, formula_texts))
            for entry in entries
        ]
        citation_score = sum(entry_scores)
        strong_entries = sum(score >= 3 for score in entry_scores)
        expected_bonus = int(
            expected_number is not None
            and sequence[0].number == expected_number
            and sequence[0].prefix == expected_prefix
        )
        if not _reference_sequence_is_confident(
            text,
            sequence,
            heading_hint=heading_hint,
            expected_number=expected_number,
            expected_prefix=expected_prefix,
            end=end,
            scores=entry_scores,
        ):
            continue
        # Prefer the expected continuation, then actual citation evidence.  A
        # longer but weak numbered Methods list must not hide a shorter real
        # bibliography sequence later in the same layout block.
        score = (expected_bonus, strong_entries, len(sequence), citation_score)
        if score > best_score:
            best = sequence
            best_end = end
            best_score = score

    if not best:
        return None
    return ReferenceRegion(best[0].start, best_end, best)


def _count_author_names(text: str) -> int:
    spans: set[tuple[int, int]] = set()
    for pattern in _AUTHOR_NAME_PATTERNS:
        for match in pattern.finditer(text):
            spans.add((match.start(), match.end()))
    return len(spans)


def _author_name_coverage(text: str) -> float:
    """Return the fraction of alphabetic text covered by author-name patterns.

    Capitalized prose pairs such as ``The Hamiltonian`` or ``Supplementary
    Section`` also resemble names.  Requiring names to occupy most of a candidate
    byline keeps long captions and continued body paragraphs out of the front-
    matter preservation path without imposing an arbitrary maximum author count.
    """

    spans = [
        (match.start(), match.end())
        for pattern in _AUTHOR_NAME_PATTERNS
        for match in pattern.finditer(text)
    ]
    alphabetic = {index for index, char in enumerate(text) if char.isalpha()}
    if not alphabetic or not spans:
        return 0.0
    covered = {
        index
        for start, end in spans
        for index in range(start, end)
        if index in alphabetic
    }
    return len(covered) / len(alphabetic)


def looks_like_author_list(text: str) -> bool:
    compact = re.sub(r"\{\s*v[\d\s]+\s*\}", "", text, flags=re.IGNORECASE)
    compact = re.sub(r"\s+", " ", compact).strip()
    if len(compact) < 8 or _AUTHOR_PROSE_RE.search(compact):
        return False
    if re.search(r"(?:19|20)\d{2}|https?://|\bdoi\b", compact, re.IGNORECASE):
        return False
    return (
        _count_author_names(compact) >= 2
        and _author_name_coverage(compact) >= 0.55
        and bool(re.search(r",|\band\b|&", compact, re.IGNORECASE))
    )


def _inverted_reference_authors(text: str) -> bool:
    """Recognize Surname, Initials lists without swallowing subsequent prose."""
    text = re.sub(r"(?:[,;]\s*)?\bet\s+al\.?\s*$", "", text).rstrip(" ;,")
    surname = r"(?:(?:de|del|da|dos|van|von)(?=[A-ZÀ-ÖØ-Þ])|d['’](?=[A-ZÀ-ÖØ-Þ]))?[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+(?:\s+(?:de|van|von|[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+))*"
    initials = r"(?:[A-Z]\.(?:-?[A-Z]\.)?\s*){1,5}"
    name = rf"{surname},\s*{initials}(?:,\s*(?:Jr|Sr)\.)?"
    return bool(
        re.fullmatch(
            rf"{name}(?:(?:\s*[,;]\s*(?:and\s+)?|\s*&\s*){name})*",
            text.rstrip(". ") + ".",
        )
    )


def looks_like_reference_author_block(text: str) -> bool:
    """Recognize a complete author prefix before a bibliography work title.

    ``looks_like_author_list`` deliberately requires multiple people because it
    is also used on unconstrained page prose.  At the start of an already
    numbered reference entry, a single author such as ``P. Petersen`` or
    ``Simon Haykin`` is equally valid.  This helper keeps that broader rule
    scoped to the reference-title boundary checks.
    """

    compact = _FORMULA_RE.sub("", text)
    compact = re.sub(
        r"^\s*(?:[\[［]\s*[Ss]?\d+\s*[\]］]|[（(]\s*[Ss]?\d+\s*[)）]|[Ss]?\d+[.)．）]|\d{1,3}(?=[A-ZÀ-ÖØ-Þ]))\s*",
        "",
        compact,
    )
    compact = re.sub(r"\s+", " ", compact).strip()
    compact = compact.rstrip(". ")
    # ACS and other chemistry journals use Surname, Initials; Surname,
    # Initials. Semicolons are author separators only in this strict grammar.
    if _inverted_reference_authors(compact):
        return True
    if not compact or re.search(r"[:：;；!?！？]", compact):
        return False
    if re.search(r"(?:[A-Z]\.)\s+[A-Z]", compact) and re.search(
        r",\s+[A-Z][A-Za-z\-]+\s+(?:of|for|in|to|at|with)\b", compact
    ):
        # A long author list can dominate a coverage score even after a work
        # title and journal have been appended. Never certify that prose as
        # the prefix of a later journal-name 'title'.
        return False
    if looks_like_author_list(compact):
        return True
    words = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ]+", compact)
    if bool(
        1 <= _count_author_names(compact) <= 2
        and 1 <= len(words) <= 8
        and _author_name_coverage(compact) >= 0.60
        and not re.search(r"\b(?:19|20)\d{2}\b", compact)
    ):
        return True

    # Many machine-learning bibliographies omit dots from middle initials
    # (``David A Sprecher``) or join them (``JH Pixley``).  Accept that syntax
    # only inside this already-numbered reference boundary.
    particles = {
        "al",
        "da",
        "de",
        "del",
        "der",
        "di",
        "dos",
        "du",
        "et",
        "la",
        "le",
        "van",
        "von",
    }

    def name_token(token: str) -> bool:
        stripped = token.strip(".()[]{}")
        if not stripped:
            return False
        if stripped.casefold() in particles:
            return True
        letters = "".join(char for char in stripped if char.isalpha())
        if not letters or any(
            not (char.isalpha() or char in "-'’.") for char in stripped
        ):
            return False
        if letters.isupper() and len(letters) <= 4:
            return True
        return stripped[0].isupper()

    names = [
        value.strip()
        for value in re.split(r"\s*(?:,|\band\b|&)\s*", compact)
        if value.strip()
    ]
    if not 1 <= len(names) <= 40:
        return False
    proper_names = 0
    for name in names:
        tokens = name.split()
        if (
            name.casefold() == "et al"
            or not 2 <= len(tokens) <= 7
            or any(not name_token(token) for token in tokens)
        ):
            if name.casefold() == "et al":
                continue
            return False
        if any(token.strip(".()[]{}").casefold() not in particles for token in tokens):
            proper_names += 1
    return proper_names >= 1


def looks_like_reference_title_prefix(text: str) -> bool:
    """Recognize a complete author delimiter, including author/year styles.

    An initials-only prefix (``[17] S. M.``) is not complete: accepting it
    would select the surname as the beginning of the work title.
    """
    compact = _FORMULA_RE.sub("", text).strip()
    compact = re.sub(r",\s+in\s*$", ",", compact, flags=re.IGNORECASE)
    year = re.search(r"\s+(?:19|20)\d{2}[a-z]?\s*$", compact)
    if year:
        compact = compact[: year.start()].rstrip()
        if re.fullmatch(
            r"\[\d+\]\s+[A-Z][A-Z0-9&.-]{2,},\s*(?:Inc|Corp|Ltd)\.", compact
        ):
            return True
        # In author-year lists a single lower-case initial is occasionally
        # present in the source. Require a list of other undotted initials.
        if len(re.findall(r"\b[A-Z][a-z'-]+\s+[A-Z](?=,| and |$)", compact)) >= 3:
            compact = re.sub(
                r"\b([A-Z][a-z'-]+) ([a-z])(?=, [A-Z])",
                lambda m: m[1] + " " + m[2].upper(),
                compact,
            )
    elif not compact.endswith((".", ",")):
        return False
    author = compact.rstrip("., ")
    author_without_label = re.sub(
        r"^\s*(?:[\[［]\s*[Ss]?\d+\s*[\]］]|[（(]\s*[Ss]?\d+\s*[)）]|[Ss]?\d+[.)．）]|\d{1,3}(?=[A-ZÀ-ÖØ-Þ]))\s*",
        "",
        author,
    )
    if re.search(r"\d", author_without_label):
        return False
    if _inverted_reference_authors(author_without_label):
        return True
    # A period after a surname means a title has already started.  A long
    # byline must not make the author coverage heuristic swallow that title.
    if re.search(r"\bet\s+al\.\s+\S", author_without_label, re.IGNORECASE):
        return False
    if any(
        m.group(1).casefold() not in {"al", "jr", "sr"}
        for m in re.finditer(r"\b([^\W\d_]{2,})\.", author_without_label)
    ):
        return False
    words = re.findall(r"[^\W\d_]+", author, flags=re.UNICODE)
    if not words or (not year and len(words[-1]) < 2):
        return False
    if words[-1][:1].islower() and words[-1].casefold() != "al":
        return False
    return looks_like_reference_author_block(author)


_STRICT_BYLINE_NAME_TOKEN_RE = re.compile(
    r"(?:[A-Z]\.)|"
    r"(?:[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+)|"
    r"(?:de|del|der|di|du|la|le|van|von)",
)


def _looks_like_detector_title_byline(segment: SourceSegment) -> bool:
    """Preserve only a compact, upper-page author line mislabeled as a title.

    Layout models occasionally assign the paper byline to the broad ``title``
    class.  Text alone cannot reliably distinguish ``John Smith and Jane Doe``
    from a short Title Case paper title, so require both strict name-list syntax
    and byline-like page geometry.  Real paper titles remain translatable even
    when the older broad author heuristic happens to match them.
    """

    page_height = float(segment.page_height)
    if (
        segment.page_index != 0
        or page_height <= 0.0
        or segment.size <= 0.0
        or segment.size > page_height * 0.019
        or segment.y0 < page_height * 0.48
    ):
        return False
    compact = _FORMULA_RE.sub(" ", segment.text)
    compact = re.sub(r"\s+", " ", compact).strip()
    if (
        not compact
        or len(compact) > 240
        or re.search(r"[:：;；!?！？]", compact)
        or not looks_like_author_list(compact)
        or _count_author_names(compact) < 2
        or _author_name_coverage(compact) < 0.72
    ):
        return False
    entries = [
        entry.strip()
        for entry in re.split(r"\s*(?:,|\band\b|&)\s*", compact)
        if entry.strip()
    ]
    if not 2 <= len(entries) <= 20:
        return False
    for entry in entries:
        tokens = entry.split()
        if not 2 <= len(tokens) <= 5:
            return False
        if any(
            _STRICT_BYLINE_NAME_TOKEN_RE.fullmatch(token) is None for token in tokens
        ):
            return False
    return True


def _affiliation_boundary(text: str, keyword_start: int) -> int:
    prefix = text[:keyword_start]
    marker = re.search(
        r"(?:\{\s*v[\d\s]+\s*\}|(?<!\w)\d{1,2}|(?<!\w)[a-z]\))\s*$",
        prefix,
        re.IGNORECASE,
    )
    return marker.start() if marker else keyword_start


def split_author_affiliation(text: str) -> tuple[str, str] | None:
    # A numbered institution can contain many capitalized phrases. It must not
    # become an apparent author list ending at a later institution keyword.
    if (
        re.match(r"^\s*(?:\d{1,2}|\{\s*v[\d\s]+\s*\})", text)
        and _AFFILIATION_RE.search(text.partition(",")[0])
        and looks_like_affiliation(text)
    ):
        return None
    for match in _AFFILIATION_RE.finditer(text):
        boundary = _affiliation_boundary(text, match.start())
        author_text = text[:boundary]
        affiliation_text = text[boundary:]
        if looks_like_author_list(author_text) and affiliation_text:
            return author_text, affiliation_text
    return None


def split_named_affiliation_sentence(text: str) -> tuple[str, str] | None:
    match = re.match(r"^(?P<names>.+?)(?P<rest>\s+(?:is|are)\s+with\b.+)$", text)
    if not match:
        return None
    names = match.group("names")
    if _count_author_names(names) < 1:
        return None
    return names, match.group("rest")


def looks_like_affiliation(text: str) -> bool:
    return bool(_AFFILIATION_RE.search(text)) and not _AUTHOR_PROSE_RE.search(text)


def _looks_like_standalone_address(text: str) -> bool:
    """Disambiguate an institution/address from capitalized personal names."""
    first, separator, address = text.partition(",")
    return bool(
        separator
        and _AFFILIATION_RE.search(first)
        and not re.search(r"\b(?:is|are)\s+with\b", first, re.IGNORECASE)
        and looks_like_affiliation(text)
        and (
            re.search(r"\b\d{4,6}(?:-\d{4})?\b", address)
            or re.search(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", address)
        )
    )


def _publication_metadata_parts(segment: SourceSegment) -> tuple[SegmentPart, ...]:
    """Keep publication fields on their actual PDF lines, not a joined URL."""
    if segment.region_kind not in {"", "plain text"}:
        return ()
    text = segment.text
    boundaries = sorted(
        {0, len(text)}
        | {offset for offset in segment.break_offsets if 0 < offset < len(text)}
        | {match.end() for match in re.finditer(r"\r?\n", text)}
    )
    if len(boundaries) < 3:
        return ()
    month = (
        r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
        r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    )
    date = (
        rf"(?:\d{{1,2}}\s+{month}\s+\d{{4}}|{month}\s+\d{{1,2}},?\s+\d{{4}}|"
        r"\d{4}[-/]\d{1,2}[-/]\d{1,2})"
    )
    parts = []
    labels = set()
    has_date = False
    for start, end in zip(boundaries, boundaries[1:]):
        source = text[start:end]
        value = source.strip()
        dated = re.fullmatch(
            rf"(Received|Revised|Accepted|Published(?:\s+online)?)\s*:?\s*{date}[.;]?",
            value,
            re.IGNORECASE,
        )
        if dated:
            has_date = True
            labels.add(dated[1].casefold())
            role = ROLE_TRANSLATE
        elif re.fullmatch(
            r"(?:Online\s+at|Available\s+online(?:\s+at)?)\s*:?\s*https?://\S+",
            value,
            re.IGNORECASE,
        ):
            labels.add("url")
            role = ROLE_TRANSLATE
        elif re.fullmatch(r"doi\s*:\s*10\.\d{4,9}/\S+", value, re.IGNORECASE):
            labels.add("doi")
            role = ROLE_PRESERVE
        else:
            return ()
        parts.append(SegmentPart(role, source, break_before=bool(parts)))
    return tuple(parts) if has_date and len(labels) >= 2 else ()


def _affiliation_markers(
    text: str, formula_texts: Sequence[str]
) -> tuple[tuple[int, int, str], ...]:
    markers: list[tuple[int, int, str]] = []
    for match in _FORMULA_RE.finditer(text):
        number = _formula_marker_number(match, formula_texts)
        if number is None:
            continue
        following = text[match.end() : match.end() + 80]
        if _AFFILIATION_RE.search(following) or _AFFILIATION_NOTE_RE.search(following):
            markers.append((match.start(), match.end(), match.group(0)))
    plain_pattern = re.compile(
        r"(?<![\w.])(\d{1,2}|[a-z]\))(?=\s*(?:Department|School|Faculty|"
        r"Institute|Institut|Laboratory|Laboratoire|Center|Centre|College|"
        r"University|Universit[ée]|Division|Google\s+Research|"
        r"These\s+authors\s+contributed\s+equally|Equal\s+contribution|"
        r"Corresponding\s+authors?|Correspondence|Present\s+address|"
        r"Current\s+address|Also\s+at|Electronic\s+mail|E-?mail))",
        re.IGNORECASE,
    )
    for match in plain_pattern.finditer(text):
        markers.append((match.start(), match.end(), match.group(0)))
    markers.sort(key=lambda item: item[0])
    return tuple(markers)


def _affiliation_parts(
    text: str, formula_texts: Sequence[str], *, break_before: bool = False
) -> tuple[SegmentPart, ...]:
    """Send separately numbered institutions as complete translation units.

    Waiting until rendering to restore these boundaries lets the backend's
    length splitter cut through a later institution's name. Only an affiliation
    block beginning with a confirmed marker can supply these semantic breaks;
    a lone institution and incidental numbered expressions remain one unit.
    """
    markers = []
    for start, end, raw in _affiliation_markers(text, formula_texts):
        following = text[end : end + 80]
        institution = _AFFILIATION_RE.search(following) or _AFFILIATION_NOTE_RE.search(
            following
        )
        # A room/postal number can see the *next* institution inside the broad
        # marker lookahead. Its intervening comma or marker rules out a start.
        if institution and not re.search(r"[,;{}\d]", following[: institution.start()]):
            markers.append((start, end, raw))
    if len(markers) < 2 or markers[0][0] != len(text) - len(text.lstrip()):
        return (SegmentPart(ROLE_AFFILIATION, text, break_before=break_before),)
    boundaries = [0, *(start for start, _, _ in markers[1:]), len(text)]
    return tuple(
        SegmentPart(
            ROLE_AFFILIATION, text[start:end], break_before=break_before or index > 0
        )
        for index, (start, end) in enumerate(zip(boundaries, boundaries[1:]))
    )


def restore_affiliation_breaks(
    source_text: str, translated_text: str, formula_texts: Sequence[str] = ()
) -> str:
    source_markers = _affiliation_markers(source_text, formula_texts)
    if len(source_markers) < 2:
        return translated_text
    positions: list[int] = []
    search_from = 0
    for _, _, raw in source_markers:
        position = translated_text.find(raw, search_from)
        if position < 0:
            return translated_text
        positions.append(position)
        search_from = position + len(raw)
    result = translated_text
    for position in reversed(positions[1:]):
        before = result[:position].rstrip(" \t\u00a0")
        after = result[position:].lstrip(" \t\u00a0")
        result = before + "\n" + after
    return result


def formula_cache_signature(text: str, formula_texts: Sequence[str]) -> str:
    values = []
    for match in _FORMULA_RE.finditer(text):
        try:
            index = int(_compact_digits(match.group(1)))
            value = formula_texts[index]
        except (IndexError, TypeError, ValueError):
            value = "<missing>"
        values.append(f"{match.group(0)}={value}")
    return "|".join(values)


def apply_exact_replacements(
    source: str, replacements: Sequence[ExactReplacement]
) -> str | None:
    """Apply verified, non-overlapping exact replacements or fail safely."""
    located: list[tuple[int, int, str]] = []
    for replacement in replacements:
        old = replacement.source
        new = replacement.translated
        if not old.strip() or not new.strip() or source.count(old) != 1:
            return None
        if not re.search(r"[A-Za-z]", old):
            return None
        if re.search(r"https?://|\bdoi\b|10\.\d{4,9}/", old, re.IGNORECASE):
            return None
        if sorted(_PLACEHOLDER_RE.findall(old)) != sorted(_PLACEHOLDER_RE.findall(new)):
            return None
        start = source.index(old)
        located.append((start, start + len(old), new))
    located.sort(key=lambda item: item[0])
    if any(left[1] > right[0] for left, right in zip(located, located[1:])):
        return None
    result = source
    for start, end, translated in reversed(located):
        result = result[:start] + translated + result[end:]
    return result


class DocumentTranslationPolicy:
    """Plan translation roles without treating a whole page as references."""

    def __init__(self) -> None:
        self.last_reference_number: int | None = None
        self.last_reference_prefix = ""
        self.pending_reference_heading = 0
        self.pending_named_prose_segments = 0

    @property
    def expected_reference_number(self) -> int | None:
        if self.last_reference_number is None:
            return None
        return self.last_reference_number + 1

    def plan_segment(
        self,
        segment: SourceSegment,
        formula_texts: Sequence[str] = (),
        protect_authors: bool = True,
    ) -> SegmentPlan:
        text = segment.text
        stripped = text.strip()
        if (
            not stripped
            or is_stoichiometric_fragment(text, formula_texts)
            or (
                segment.region_kind == "table_cell"
                and is_table_function_call(text, formula_texts)
            )
        ):
            return SegmentPlan(segment, (SegmentPart(ROLE_PRESERVE, text),))

        credits = split_panel_credits(text)
        if credits:
            prefix, names = credits
            parts = (SegmentPart(ROLE_TRANSLATE, prefix),) if prefix else ()
            return SegmentPlan(segment, parts + (SegmentPart(ROLE_PRESERVE, names),))

        if segment.region_kind == "publisher_text":
            citation = re.match(r"\s*To cite this article:\s*", text)
            if citation:
                return SegmentPlan(
                    segment,
                    (
                        SegmentPart(ROLE_TRANSLATE, citation.group()),
                        SegmentPart(ROLE_PRESERVE, text[citation.end() :]),
                    ),
                )
            return SegmentPlan(segment, (SegmentPart(ROLE_TRANSLATE, text),))

        if (
            segment.region_kind == RUNNING_HEADER_REGION_KIND
            or is_running_header_segment(segment)
        ):
            return SegmentPlan(segment, (SegmentPart(ROLE_PRESERVE, text),))

        # Captions, table notes and recovered contents entries are semantic
        # prose.  Incidental Title Case phrases must not trigger author-name
        # heuristics; "References" in a contents row is not a bibliography.
        if (
            segment.region_kind in _TRANSLATABLE_CAPTION_REGION_KINDS
            or segment.region_kind == "toc_entry"
        ):
            return SegmentPlan(segment, (SegmentPart(ROLE_TRANSLATE, text),))

        if segment.region_kind == "title":
            badge = _PUBLICATION_BADGE_PREFIX_RE.match(text)
            badge_text_end = len(badge.group(0).rstrip()) if badge is not None else -1
            badge_has_source_break = badge_text_end in segment.break_offsets or (
                0 <= badge_text_end < len(text) and text[badge_text_end] in "\r\n"
            )
            if badge is not None and badge.end() < len(text) and badge_has_source_break:
                return SegmentPlan(
                    segment,
                    (
                        SegmentPart(ROLE_PRESERVE, badge.group(0)),
                        SegmentPart(
                            ROLE_TRANSLATE,
                            text[badge.end() :],
                            break_before=True,
                        ),
                    ),
                )

            if protect_authors and _looks_like_detector_title_byline(segment):
                return SegmentPlan(
                    segment,
                    (SegmentPart(ROLE_PRESERVE, text),),
                )

            # A layout-model-confirmed title is semantic prose.  Do not let
            # the deliberately broad author-list heuristic reinterpret a
            # long Title Case paper title (especially one containing “and”)
            # as a byline.
            return SegmentPlan(segment, (SegmentPart(ROLE_TRANSLATE, text),))

        metadata_parts = _publication_metadata_parts(segment)
        if metadata_parts:
            return SegmentPlan(segment, metadata_parts)

        if is_publication_catalogue(text):
            return SegmentPlan(segment, (SegmentPart(ROLE_PRESERVE, text),))

        heading = _REFERENCE_HEADING_RE.fullmatch(stripped)
        if heading:
            self.pending_reference_heading = 3
            return SegmentPlan(segment, (SegmentPart(ROLE_TRANSLATE, text),))

        heading_prefix = _REFERENCE_HEADING_RE.match(text)
        heading_hint = self.pending_reference_heading > 0 or heading_prefix is not None

        in_named_prose_section = self.pending_named_prose_segments > 0
        if _SECTION_STOP_RE.match(stripped):
            self.pending_reference_heading = 0
            self.pending_named_prose_segments = 4
            in_named_prose_section = True
        elif self.pending_named_prose_segments:
            self.pending_named_prose_segments -= 1

        # Once a byline is anchored separately, its address can start directly
        # with a superscript number: ``1Center ... Institute ... University``.
        # Title Case institution names also resemble a list of people. Keep a
        # numbered institution or standalone postal/contact address intact
        # before author splitting, so all words and affiliation boundaries
        # reach the address route.
        affiliation_markers = _affiliation_markers(text, formula_texts)
        if (
            protect_authors
            and not in_named_prose_section
            and not heading_hint
            and self.last_reference_number is None
            and segment.page_height > 0
            and segment.y0 >= segment.page_height * 0.48
            and 0 < segment.size <= segment.page_height * 0.019
            and (
                (
                    affiliation_markers
                    and affiliation_markers[0][0] == len(text) - len(text.lstrip())
                )
                or _looks_like_standalone_address(text)
            )
            and looks_like_affiliation(text)
        ):
            return SegmentPlan(segment, _affiliation_parts(text, formula_texts))

        # An upper-page byline can put its affiliation superscripts after
        # commas (``Y. Xu ,{v1} Z. Hua ,{v2}``).  Their repeated 1/2 sequence
        # plus institution names resembles a bibliography, so establish a
        # complete author/affiliation block before considering those markers.
        # Existing reference context and named prose sections retain priority.
        front_matter = (
            protect_authors
            and not in_named_prose_section
            and not heading_hint
            and self.last_reference_number is None
            and (
                split_author_affiliation(text) is not None
                or looks_like_author_list(text)
            )
        )
        region = (
            None
            if front_matter
            else split_numbered_reference_region(
                text,
                formula_texts=formula_texts,
                expected_number=self.expected_reference_number,
                expected_prefix=self.last_reference_prefix,
                heading_hint=heading_hint,
            )
        )
        if region is not None:
            preceding_reference_number = self.last_reference_number
            preceding_reference_prefix = self.last_reference_prefix
            self.pending_reference_heading = 0
            numbers = [
                marker.number for marker in region.markers if marker.number is not None
            ]
            if numbers:
                maximum = max(numbers)
                prefix = region.markers[0].prefix
                starts_new_numbering = (
                    heading_hint
                    and self.last_reference_number is not None
                    and numbers[0] <= self.last_reference_number
                )
                if prefix == self.last_reference_prefix and not starts_new_numbering:
                    self.last_reference_number = max(
                        maximum, self.last_reference_number or maximum
                    )
                else:
                    self.last_reference_prefix = prefix
                    self.last_reference_number = maximum
            parts: list[SegmentPart] = []
            prefix = text[: region.start]
            if prefix:
                # A column may start with the remaining authors and the whole
                # title of the preceding entry.  Keep it in the title-only
                # channel when consecutive numbering corroborates that layout.
                # An unrelated introductory paragraph must not inherit this
                # role merely because it mentions a journal and a year.
                is_author_continuation = (
                    not heading_hint
                    and preceding_reference_number is not None
                    and region.markers[0].number == preceding_reference_number + 1
                    and region.markers[0].prefix == preceding_reference_prefix
                    and reference_entry_score(
                        _reference_scoring_text(prefix, formula_texts)
                    )
                    >= 3
                    and any(
                        looks_like_reference_title_prefix(prefix[: match.end()])
                        for match in re.finditer(r"[,.;]", prefix)
                    )
                )
                prefix_role = (
                    ROLE_REFERENCE
                    if is_author_continuation
                    else (
                        ROLE_PRESERVE
                        if reference_entry_score(prefix) >= 3
                        or is_publication_catalogue(prefix)
                        else ROLE_TRANSLATE
                    )
                )
                parts.append(SegmentPart(prefix_role, prefix))
            for index, marker in enumerate(region.markers):
                next_start = (
                    region.markers[index + 1].start
                    if index + 1 < len(region.markers)
                    else region.end
                )
                entry = text[marker.start : next_start]
                if is_explanatory_reference_note(text[marker.end : next_start]):
                    parts.extend(
                        (
                            SegmentPart(
                                ROLE_PRESERVE,
                                text[marker.start : marker.end],
                                break_before=index > 0 or bool(prefix.strip()),
                            ),
                            SegmentPart(ROLE_TRANSLATE, text[marker.end : next_start]),
                        )
                    )
                    continue
                parts.append(
                    SegmentPart(
                        ROLE_REFERENCE,
                        entry,
                        break_before=index > 0 or bool(prefix.strip()),
                    )
                )
            suffix = text[region.end :]
            if suffix:
                parts.append(SegmentPart(ROLE_TRANSLATE, suffix, break_before=True))
            return SegmentPlan(segment, tuple(parts))

        if self.pending_reference_heading:
            self.pending_reference_heading -= 1

        if protect_authors and not in_named_prose_section:
            combined = split_author_affiliation(text)
            if combined:
                author_text, affiliation_text = combined
                return SegmentPlan(
                    segment,
                    (
                        SegmentPart(ROLE_PRESERVE, author_text),
                        *_affiliation_parts(
                            affiliation_text, formula_texts, break_before=True
                        ),
                    ),
                )
            named_affiliation = split_named_affiliation_sentence(text)
            if named_affiliation:
                names, affiliation_sentence = named_affiliation
                return SegmentPlan(
                    segment,
                    (
                        SegmentPart(ROLE_PRESERVE, names),
                        SegmentPart(
                            ROLE_TRANSLATE,
                            affiliation_sentence,
                            break_before=True,
                        ),
                    ),
                )
            if looks_like_affiliation(text):
                return SegmentPlan(segment, _affiliation_parts(text, formula_texts))
            if looks_like_author_list(text):
                return SegmentPlan(segment, (SegmentPart(ROLE_PRESERVE, text),))
        return SegmentPlan(segment, (SegmentPart(ROLE_TRANSLATE, text),))
