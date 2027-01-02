from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from pdf2zh.journal_references import (
    author_date_title_spans,
    boxed_date_title,
    colon_reference_spans,
    comma_date_titles,
    journal_work_title,
    is_incomplete_author_list,
    is_resolved_vancouver_fragment,
    mixed_author_date_titles,
    split_terminal_column,
    hanging_work_title,
)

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
        or re.fullmatch(
            rf"(?:{name}|{full_name})\s+\((?:\[\[PDF2ZH_FLOW_\d+\]\]|[\w.+-]+@[\w.-]+\.\w+)\)\.?",
            text,
        )
        or re.fullmatch(rf"\[\[PDF2ZH_FLOW_\d+\]\]\s*\({name}\)\.?", text)
        or (
            re.search(r"\s[A-Z]\.\s", text)
            and re.fullmatch(rf"{full_name},\s+{full_name}\.", text)
        )
    )


def is_quantum_gate_label(text: str) -> bool:
    """Preserve a standalone standard gate identifier, never surrounding prose."""
    if re.fullmatch(
        r"(?:CPHASE|CPhase|Cphase|C?R[xyzXYZ]|fSim)\s*"
        r"\(\s*(?:\{v\d+\}|[−-]?(?:\d+)?[θϕφπ](?:/[1-9]\d*)?)"
        r"(?:\s*,\s*(?:\{v\d+\}|[θϕφ]))?\s*\)",
        text.strip(),
    ):
        return True
    if re.fullmatch(
        r"(?:Pauli[-–](?:[XYZ]|\{v\d+\})|Hadamard\s*\((?:H\)|\{v\d+\}\)?)|\(CNOT\))",
        text.strip(),
    ):
        return True
    return bool(
        re.fullmatch(
            r"(?:√\s*)?(?:iSWAP|SWAP|CNOT|CX|CY|CZ|CV|CCX|CCZ|QFT|ECP|fSim|CPHASE|CPhase)"
            r"(?:†|[1-9]\d?/[1-9]\d?|\^(?:[1-9]\d?/[1-9]\d?|"
            r"\([1-9]\d?/[1-9]\d?\)|\{[1-9]\d?/[1-9]\d?\}))?",
            text.strip(),
        )
    )


def is_publication_catalogue(text: str) -> bool:
    """An entire publisher/year field contains no prose to translate."""
    # A publisher's last-page citation may leave the article locator
    # blank. The issue and DOI still identify a complete metadata row.
    if re.fullmatch(
        r"[A-Z][a-zA-Z&-]{2,28}(?: [A-Z][A-Za-z&-]{1,27}){0,4}\s+"
        r"\d{1,5}\s*\(\d{1,5}\),\s*(?:[a-z]?\d+(?:[-–]\d+)?)?\.\s+"
        r"DOI:\s*10\.\d{4,9}/\S+",
        text.strip(),
    ):
        return True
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
    # Small-cap author running heads may sit just below the ordinary
    # margin cutoff. Only expand it for a list of bare surnames.
    surname = r"[A-ZÀ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{1,36}"
    author_header = (
        segment.page_index > 0
        and segment.y0 >= page_height * 0.91
        and re.fullmatch(
            rf"(?:{surname},\s+){{2,24}}{surname},?\s+(?:and|&)\s+{surname}",
            segment.text.strip(),
        )
    )
    if segment.y0 < page_height * 0.94 and not author_header:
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


def _is_grant_recipient_list(text: str) -> bool:
    """Names and grant IDs alone are metadata. Funding sentences are prose."""
    if len(text) > 1200 or text.count("(") < 2:
        return False
    body = re.sub(r"^[A-Z][A-Z0-9-]{1,15}:\s*", "", text.rstrip("."))
    records = re.split(r"(?<=\))(?:,\s*(?:and\s+)?|\s+and\s+)", body)
    if len(records) < 2:
        return False
    for record in records:
        match = re.fullmatch(
            r"[A-ZÀ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{1,45}\s*\(([^()]{3,160})\)", record
        )
        if not match or not re.search(r"\d", match[1]):
            return False
        # Permit identifiers with separators or capitalized funder names,
        # never lower-case explanatory words such as "fellowship" or "grant".
        if any(
            not re.fullmatch(r"[A-Z0-9][A-Za-z0-9._/+:-]*", word)
            for word in re.split(r"[, ]+", match[1])
        ):
            return False
    return True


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
    r"Laboratoire|Center|Centre|College|University|Universit[ée]|Univ(?=\.)|"
    r"Division|Research\s+Center|Research\s+Centre|National\s+Laboratory|"
    r"Google\s+Research|IBM\s+Quantum|Microsoft\s+Quantum|"
    r"Quantum\s+AI|Research\s+Unit|Academy\s+of\s+(?:[A-Z][\w-]*\s+){0,4}Sciences)\b",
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
            if (
                kind == "dotted"
                and re.search(
                    r"\b(?:18|19|20)\d{2};\s*\d{1,5}(?:\s*\(\d{1,4}\))?:\s*\d{1,7}\s*[-–−]\s*$",
                    text[max(0, match.start() - 75) : match.start()],
                )
                and re.match(
                    r"\s+(?:DOI:\s*)?(?:https?://(?:dx\.)?doi\.org/10\.\d{4,9}/|\[\[PDF2ZH_FLOW_\d+\]\])",
                    text[match.end() : match.end() + 95],
                    re.I,
                )
            ):
                # A wrapped page range ends before the record's own DOI.
                continue
            if (
                kind == "dotted"
                and (suffix := re.fullmatch(r"\d{1,2}\s+(\d{1,3})", match[1]))
                and re.search(
                    r"(?:\bdoi:\s*|https?://(?:dx\.)?doi\.org/)10\.\d{4,9}/"
                    r"[\w./;()-]{1,170}[.-]$",
                    text[max(0, match.start() - 220) : match.start()],
                    re.I,
                )
            ):
                # In /item.0 42. or /issue-8 16. the first digit belongs to the DOI, not to the
                # next label. Keep spaces inside genuinely spaced labels.
                actual = match.re.match(text, match.start(1) + suffix.start(1))
                if actual:
                    match = actual
            if (
                kind == "dotted"
                and re.search(
                    r"(?:(?:\bdoi:\s*|https?://(?:dx\.)?doi\.org/)10\.\d{4,9}/"
                    r"[\w./;()-]{1,170}\.|:\s*\d{1,6}\s*[-–−])\s*$",
                    text[max(0, match.start() - 220) : match.start()],
                    re.I,
                )
                and re.match(
                    r"\s+(?:(?:https?://(?:dx\.)?doi\.org/10\.\d{4,9}/\S+|"
                    r"\[\[PDF2ZH_FLOW_\d+\]\])\s+(?:PMID:\s*\d{4,12}\s+)?)?"
                    rf"0*{int(_compact_digits(match[1]))}\.\s+[A-ZÀ-Þ]",
                    text[match.end() :],
                )
            ):
                # Wrapped locators can end with the next entry's own label,
                # e.g. ".010. 10." in a DOI or ":547– 58. 58." in pagination.
                continue
            if kind == "dotted" and re.match(r"\s+[a-z]", text[match.end() :]):
                # A spurious inline number can precede the real entry with
                # the same label. Prefer the later label only if it starts
                # a surname/initials/year record. Never delete source text.
                duplicate = re.escape(match[0].strip())
                if re.search(
                    rf"(?<!\w){duplicate}\s+[A-ZÀ-Þ][\w'’\-]+\s+[A-Z]{{1,4}}"
                    r"(?:,\s*[^.?!]{1,220})?\s+\((?:19|20)\d\d\)",
                    text[match.end() : match.end() + 440],
                ):
                    continue
            if kind in {"bracket", "supplement-bracket"}:
                # A reference or ordinary prose can itself cite the next
                # number. An inline comma/semicolon closes that citation, it
                # cannot introduce an author. Keep looking for the real label.
                # In IEEE lists a drawn dash can stand for the previous
                # byline. The text layer then starts with a comma and a
                # quoted work title. Require its own publication fields.
                following = text[match.end() : match.end() + 620]
                repeated_byline = re.match(
                    r'\s*,\s*(?:“[^“”\[\]]{5,360},”|"[^"\[\]]{5,360},")'
                    r'\s+[^“”"\[\]]{1,170}?\bvol\.\s*\d+,\s*(?:no\.|pp?\.)\s*\d+',
                    following,
                    re.I,
                )
                if re.search(
                    r"\bRefs?\.\s*$", text[: match.start()], re.IGNORECASE
                ) or (re.match(r"\s*[,，;；]", following) and not repeated_byline):
                    continue
                # An explanatory note can cite the next label without
                # "Ref.". The actual entry must have a later byline.
                if re.match(
                    r"\s+(?:and|or|for|in|to|with|is|are)\b", text[match.end() :]
                ) and re.search(
                    re.escape(match[0]) + r"\s+(?:[A-Z]\.\s*){1,4}[A-Z][a-z]",
                    text[match.end() : match.end() + 900],
                ):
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
    ordered = sorted(selected, key=lambda item: (item.start, item.end))
    # A raised endnote label and its opening equation can be painted as
    # one object. Never split that object. Recover its role only when it
    # fills exactly one hole between two real references and introduces
    # a complete explanatory sentence.
    recovered = []
    for position, (left, right) in enumerate(zip(ordered, ordered[1:])):
        if (
            not formula_texts
            or left.prefix
            or right.prefix
            or left.number is None
            or right.number != left.number + 2
            or left.kind != right.kind
        ):
            continue
        for match in _FORMULA_RE.finditer(text, left.end, right.start):
            try:
                label = formula_texts[int(_compact_digits(match[1]))]
            except (ValueError, IndexError, TypeError):
                continue
            opening = re.match(r"^(\d{1,3})(?=[|√∑∫(〈⟨])", label.strip())
            if not opening or int(opening[1]) != left.number + 1:
                continue
            lead = text[left.start : match.start()].rstrip()
            end = (
                ordered[position + 2].start
                if position + 2 < len(ordered)
                else len(text)
            )
            if (
                lead.endswith(".")
                and reference_entry_score(lead) >= 3
                and reference_entry_score(text[right.start : end]) >= 3
                and is_explanatory_reference_note(text[match.start() : right.start])
            ):
                recovered.append(
                    ReferenceMarker(
                        match.start(),
                        match.end(),
                        opening[1],
                        left.number + 1,
                        "",
                        "formula-note",
                        match[0],
                    )
                )
                break
    return tuple(sorted(ordered + recovered, key=lambda item: item.start))


def is_explanatory_reference_note(text: str) -> bool:
    """Recognize prose notes which occupy a numbered bibliography entry."""
    if re.match(
        r"^\s*(?:See|Consult)\s+(?:(?:the|our|online)\s+)?"
        r"(?:Supplemental|Supplementary)\s+(?:Materials?|Information)\b",
        text,
        re.IGNORECASE,
    ):
        return True
    # A numbered endnote can explain a derivation and cite other entries.
    # Require a sentence opening and a predicate, not just a long title.
    compact = " ".join(text.split())
    # Literature comparisons inside an endnote can include explicit
    # citations with "et al." and several explanatory sentences. Keep
    # an isolated paper title or a full bibliographic listing protected.
    if (
        re.match(
            r"(?:Two|Three|Several|Multiple|Both|Other|Similar|Previous) "
            r"[^.!?]{5,145}\b(?:were|have been|had been) (?:previously |recently )?"
            r"(?:proposed|reported|demonstrated|studied|observed|considered)\b",
            compact,
        )
        and re.search(
            r"\[\d+(?:\s*[,–-]\s*\d+)*\]\.\s+"
            r"(?:In (?:the )?(?:work|study|case|analysis) of |In Ref\.|These |However, )",
            compact,
        )
        and len(re.findall(r"\[\d+(?:\s*[,–-]\s*\d+)*\]", compact)) >= 2
        and not re.search(
            r"\b(?:doi|arXiv|ISBN)\b|https?://|\((?:19|20)\d\d[a-z]?\)", compact, re.I
        )
    ):
        return True
    if re.fullmatch(
        r"(?:These data|This dataset|The data) can be (?:downloaded|obtained) "
        r"from (?:https?://\S+|\[\[PDF2ZH_FLOW_\d+\]\]|\{v\d+\})"
        r"(?: \(accessed [A-Za-z0-9 ,/-]{4,38}\))?\.?",
        compact,
        re.I,
    ):
        return True
    return bool(
        re.match(
            r"(?:Note (?:that|this|the|also)|(?:At|In|For|Under) (?:this|these)|"
            r"This (?:is|can|follows|means|approximation|result|expression)|"
            r"We (?:use|assume|have|neglect|define|take|find|obtain|note|emphasize)|"
            r"(?:A|An) (?=[^.!?]{5,90}\b(?:is|can be|has been)\s+"
            r"(?:parametri[sz]ed|specified|defined|obtained|constructed|determined)\b)|"
            r"\{v\d+\} (?:is|was|can be|represents|denotes|corresponds to)|"
            r"The (?=[^.!?]{3,110}\b(?:is|was|can|are|has)\b))\b",
            compact,
        )
        and len(re.findall(r"\b[a-z]{2,}\b", compact)) >= 4
        and re.search(
            r"\b(?:is|was|are|can|does|has|would|will|follows|means|we|We|"
            r"represents|denotes|corresponds)\b",
            compact,
        )
        and not re.search(
            r"\b(?:doi|arXiv|et al\.|ISBN|https?://)|[“”\"]|"
            r"\((?:19|20)\d\d[a-z]?\)|\b(?:19|20)\d\d\.?$",
            compact,
            re.I,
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
    elif re.match(
        r"^\d+\.\s+(?:(?:van|de|von|der)\s+)?[A-ZÀ-Þ][\w'’\-]+"
        r"(?:\s+[A-Z][a-z]+)?\s+[A-Z]{1,4}(?:,|\s+\()",
        compact,
    ) and re.search(r"\((?:19|20)\d\d[a-z]?\)\s+[A-Za-z]", compact):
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
        for match in pattern.finditer(text, last_marker.end):
            if pattern is _INLINE_STOP_RE:
                # A paper title may begin with "Methods" or "Data
                # availability". Require its full byline and publication
                # tail before ignoring an apparent section boundary.
                title = journal_work_title(text[last_marker.start :])
                if title and text.startswith(title, match.end()):
                    continue
            candidates.append(match.start())
            break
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
    if re.match(
        r"^(?:made|fabricated|produced|prepared|developed|carried out|performed) "
        r"(?:at|in|by|with|using)\b",
        compact,
    ):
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
    if _count_author_names(names) < 1 or _author_name_coverage(names) < 0.62:
        return None
    # The words "are with" can follow an entire paragraph ending in a
    # figure label. A sentence, a percentage or a figure reference cannot
    # be the byline of an affiliation.
    if re.search(
        r"\b(?:Figures?|Figs?\.|Tables?)\s*\d|\d\s*%|[a-z]{3,}\.\s+[A-Z][a-z]",
        names,
    ) and not _AFFILIATION_RE.search(match["rest"]):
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
        r"University|Universit[ée]|Univ\.|Division|Google\s+Research|"
        r"These\s+authors\s+contributed\s+equally|Equal\s+contribution|"
        r"Corresponding\s+authors?|Correspondence|Present\s+address|"
        r"Current\s+address|Also\s+at|Electronic\s+mail|E-?mail))",
        re.IGNORECASE,
    )
    for match in plain_pattern.finditer(text):
        markers.append((match.start(), match.end(), match.group(0)))
    # Numbered address lists also put department names before the keyword.
    # Complete a *confirmed* series without treating room/postal numbers
    # or individual numbered headings as new institutions.
    if len(markers) >= 2:
        numbers = {int(raw) for _, _, raw in markers if raw.isdecimal()}
        for match in re.finditer(
            r"(?<![\w.])(\d{1,2})\s+(?=(?:[A-ZÀ-Þ][\w'’-]+\s+){1,4}"
            r"(?:Department|School|Faculty|Institute|Laboratory|Research Unit|"
            r"Center|Centre|University|Hospital|College|Academy)\b)",
            text,
        ):
            n = int(match[1])
            if n not in numbers and n - 1 in numbers and n + 1 in numbers:
                markers.append((match.start(1), match.end(1), match[1]))
                numbers.add(n)
    markers.sort(key=lambda item: item[0])
    return tuple(markers)


def _footnote_imprints(text):
    """Keep only complete book citations within numbered prose footnotes."""
    if (
        not re.match(r"^\d{1,3}\s+[A-ZÀ-Þ]", text)
        or not re.search(r"\{v\d+\}", text)
        or not re.search(r",\s+(?:1[5-9]|20)\d{2}\)", text)
    ):
        return ()
    record = re.compile(
        r"(?:^|(?<=[:;]))\s*(?:\d{1,3}\s+)?"
        r"(?:[A-ZÀ-Þ][\w’'.-]+(?:\s+(?:[A-ZÀ-Þ][\w’'.-]+|van|von|de|der|and)){1,7}"
        r"(?:,\s*(?:eds?\.|and\s+)?\s*)?){1,4}"
        r"\s*(?:,\s*)?(?:\{v\d+\}[\w’'.,\s-]{0,65}?){1,6}"
        r"\(\s*[A-ZÀ-Þ][\w, .'-]{1,55}:\s*[^();]{2,150},\s*(?:1[5-9]|20)\d{2}\)"
        r"(?:,\s*pp?\.\s*\d+(?:[-–]\d+)?)?[.;]?"
    )
    if len(text) > 3600:
        return ()
    parts = []
    last = 0
    for match in record.finditer(text):
        if match.start() > last:
            parts.append(SegmentPart(ROLE_TRANSLATE, text[last : match.start()]))
        parts.append(SegmentPart(ROLE_PRESERVE, match[0]))
        last = match.end()
    if not parts:
        return ()
    if last < len(text):
        remainder = text[last:]
        parts.append(
            SegmentPart(
                ROLE_TRANSLATE if remainder.strip() else ROLE_PRESERVE, remainder
            )
        )
    return tuple(parts)


def _numbered_cyrillic_addresses(text, formula_texts):
    """Split an address block with raised numbers and a terminal e-mail."""
    if not re.match(r"^1\s+[А-ЯЁ]", text) or not re.search(
        r"\b(?:университет|институт|академия|центр)\b", text, re.I
    ):
        return ()
    contact = re.search(r"\s+E-?mail:\s+\S+@\S+\s*$", text, re.I)
    if not contact:
        return ()
    markers = list(
        re.finditer(
            r"(?:^|(?<=\s))(\d{1,2}|\{v(\d+)\})\s+(?=[А-ЯЁ])", text[: contact.start()]
        )
    )
    if len(markers) < 2:
        return ()
    parts = []
    for n, marker in enumerate(markers):
        label = marker[1]
        if marker[2]:
            if int(marker[2]) >= len(formula_texts):
                return ()
            label = formula_texts[int(marker[2])]
        if label != str(n + 1):
            return ()
        end = markers[n + 1].start() if n + 1 < len(markers) else contact.start()
        phrase = text[marker.end() : end]
        if "," not in phrase or len(re.findall(r"[а-яё]{3,}", phrase)) < 2:
            return ()
        parts.extend(
            (
                SegmentPart(ROLE_PRESERVE, marker[0], break_before=n > 0),
                SegmentPart(ROLE_TRANSLATE, phrase),
            )
        )
    parts.append(SegmentPart(ROLE_PRESERVE, text[contact.start() :], break_before=True))
    return tuple(parts)


def _credit_role_parts(text):
    """Keep names verbatim after an explicit CRediT role, even for a single name."""
    label = re.match(
        r"^\s*(?:Conceptualization|Data curation|Formal analysis|Funding acquisition|"
        r"Investigation|Methodology|Project administration|Resources|Software|"
        r"Supervision|Validation|Visualization|Writing\s*[–—-]\s*(?:original draft|review (?:&|and) editing))\s*:",
        text,
        re.I,
    )
    if not label or len(text) > 1000:
        return ()
    names = text[label.end() :].strip().rstrip(".")
    people = re.split(r",\s*|\s+and\s+", names)
    if not people or any(
        not 2 <= len(person.split()) <= 7
        or not all(
            re.fullmatch(r"(?:[A-ZÀ-Þ][\w'’.-]*|de|del|van|der|von|da)", word)
            for word in person.split()
        )
        for person in people
    ):
        return ()
    return (
        SegmentPart(ROLE_TRANSLATE, label[0]),
        SegmentPart(ROLE_PRESERVE, text[label.end() :]),
    )


def _inline_postal_roles(text):
    """Recognize consecutively numbered affiliations starting with a job title."""
    if not re.match(r"^\s*1\s+[A-Z]", text) or not re.search(
        r"\b(?:Consultant|Assistant|Analyst|Researcher)\b", text
    ):
        return ()
    markers = list(re.finditer(r"(?:^|(?<=,))\s*(\d{1,2})\s+(?=[A-Z])", text))
    if not 2 <= len(markers) <= 12 or any(
        int(m[1]) != i for i, m in enumerate(markers, 1)
    ):
        return ()
    parts = []
    institutions = 0
    for i, m in enumerate(markers):
        body = text[
            m.end() : markers[i + 1].start() if i + 1 < len(markers) else len(text)
        ]
        first = body.partition(",")[0]
        if body.count(",") < 2 or not (
            _AFFILIATION_RE.search(first)
            or re.fullmatch(
                r"(?:[A-Z][a-z]+\s+){0,4}(?:Consultant|Assistant|Analyst|Researcher)",
                first,
            )
        ):
            return ()
        institutions += bool(_AFFILIATION_RE.search(first))
        parts.extend(
            (SegmentPart(ROLE_PRESERVE, m[0]), SegmentPart(ROLE_AFFILIATION, body))
        )
    return tuple(parts) if institutions else ()


def _physical_front_matter_rows(segment: SourceSegment, formula_texts: Sequence[str]):
    """Keep journal dates and consecutive numbered addresses on their own rows."""
    text = segment.text
    if not (
        segment.page_index == 0
        and segment.region_kind == "plain text"
        and segment.page_height > 0
        and segment.y0 > 0.48 * segment.page_height
        and 0 < segment.size <= 0.019 * segment.page_height
        and 0 < len(segment.break_offsets) <= 30
        and len(text) <= 3000
    ):
        return ()
    mixed = _inline_postal_roles(text)
    if mixed:
        return mixed
    starts = [0, *(p for p in segment.break_offsets if 0 < p < len(text))]
    if len(starts) < 2 or starts != sorted(set(starts)):
        return ()
    if text.lstrip().startswith("Received:"):
        date = r"\d{1,2}\s+[A-Z][a-z]{2,9}\s+(?:19|20)\d{2}"
        event = rf"(?:Received|Discussion started|Revised|Accepted|Published):\s*{date}"
        rows = [text[i:j] for i, j in zip(starts, [*starts[1:], len(text)])]
        if all(
            re.fullmatch(rf"\s*{event}(?:\s*[–-]\s*{event})*\s*", row) for row in rows
        ):
            return tuple(
                SegmentPart(ROLE_TRANSLATE, row, break_before=i > 0)
                for i, row in enumerate(rows)
            )
        return ()
    if not re.match(r"\s*(?:1(?!\d)|\{v\d+\})", text) or not looks_like_affiliation(
        text
    ):
        return ()
    boundaries = []
    for start in starts:
        pos = start + len(text[start:]) - len(text[start:].lstrip())
        marker = _FORMULA_RE.match(text, pos)
        if marker:
            number = _formula_marker_number(marker, formula_texts)
        else:
            marker = re.compile(r"\d{1,2}(?!\d)").match(text, pos)
            number = int(marker[0]) if marker else None
        if (
            not marker
            or number is None
            or not re.match(r"\s*[A-ZÀ-Þ]", text[marker.end() :])
        ):
            continue
        if number != len(boundaries) + 1:
            return ()
        boundaries.append((start, marker.end()))
    if len(boundaries) < 2 or boundaries[0][0] != 0:
        return ()
    parts = []
    evidence = 0
    for i, (start, end) in enumerate(boundaries):
        stop = boundaries[i + 1][0] if i + 1 < len(boundaries) else len(text)
        body = text[end:stop]
        if len(body) < 12 or "," not in body or _AUTHOR_PROSE_RE.search(body):
            return ()
        evidence += bool(_AFFILIATION_RE.search(body))
        parts.append(SegmentPart(ROLE_PRESERVE, text[start:end], break_before=i > 0))
        parts.append(SegmentPart(ROLE_AFFILIATION, body))
    return tuple(parts) if evidence >= max(2, len(boundaries) // 2) else ()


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
    if len(source_markers) == 1:
        start, _, raw = source_markers[0]
        if (
            raw.isdecimal()
            and not source_text[:start].strip()
            and re.match(r"^\s*[\u3400-\u9fffA-Za-z]", translated_text)
            and not translated_text.lstrip().startswith(raw)
        ):
            return raw + " " + translated_text.lstrip()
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
        # Some collaborations are credited on a short, centered line
        # between a multi-line byline and the numbered affiliations.
        # Keep the original spelling in the author block only.
        if (
            protect_authors
            and segment.page_index == 0
            and segment.region_kind in {"", "plain text"}
            and 0 < segment.size < segment.page_height * 0.018
            and segment.y0 >= segment.page_height * 0.64
            and segment.y1 - segment.y0 <= 1.35 * segment.size
            and 0 < segment.x1 - segment.x0 < 0.52 * segment.page_width
            and abs(segment.x0 + segment.x1 - segment.page_width) <= 1.5 * segment.size
            and re.fullmatch(
                r"\((?:[A-Z][a-zA-Z0-9-]{1,24}\s+){1,3}"
                r"(?:Collaboration|Consortium|AI Quantum|Quantum AI)\)",
                stripped,
            )
        ):
            return SegmentPlan(segment, (SegmentPart(ROLE_PRESERVE, text),))
        if segment.region_kind == "formula_prose" and re.fullmatch(
            r"(?:cm|mm|nm|µm|μm|m|km|ms|µs|μs|ns|ps|Hz|kHz|MHz|GHz|dB|dBm|Ω)[.,]?",
            stripped,
        ):
            # A small inline image can contain the first half of a unit
            # (e.g. the ohm and product dot before cm). Never respell the
            # remaining unit as a separate word or translated sentence.
            return SegmentPlan(segment, (SegmentPart(ROLE_PRESERVE, text),))
        if segment.region_kind in {"plain text", ""}:
            if is_incomplete_author_list(text):
                return SegmentPlan(segment, (SegmentPart(ROLE_PRESERVE, text),))
            if is_resolved_vancouver_fragment(text):
                return SegmentPlan(segment, (SegmentPart(ROLE_PRESERVE, text),))
            if role_parts := _credit_role_parts(text):
                return SegmentPlan(segment, role_parts)
        if (
            not stripped
            or re.fullmatch(
                r"PACS(?: numbers?)?:\s*\d{2}\.\d{2}\.[A-Za-z+-]{2}"
                r"(?:\s*[,;]\s*\d{2}\.\d{2}\.[A-Za-z+-]{2})*\.?",
                stripped,
            )
            or re.fullmatch(
                r"https?://(?:dx\.)?doi\.org/10\.\d{4,9}/[^\s\[\]]{2,200}"
                r"\.?\s+\[pp?\.?\s*\d{1,4}(?:[-–]\d{1,4})?\]",
                stripped,
                re.I,
            )
            or is_stoichiometric_fragment(text, formula_texts)
            or _is_grant_recipient_list(stripped)
            or (
                segment.page_height > 0
                and segment.y1 < segment.page_height * 0.1
                and re.match(
                    r"Authorized\s+licensed\s+use\s+limited\s+to:", stripped, re.I
                )
                and re.search(
                    r"\bDownloaded\s+on\b.*\bRestrictions\s+apply\b", stripped, re.I
                )
            )
            or (
                segment.region_kind == "table_cell"
                and (
                    is_table_function_call(text, formula_texts)
                    or re.fullmatch(
                        r"[A-Z]{2,6}(?:core|top|base)[–-][A-Z]{2,6}", stripped
                    )
                    or re.fullmatch(
                        r"\([A-Z][A-Z0-9-]{2,24};\s+[A-Z][A-Za-z-]{2,35},"
                        r"\s+(?:19|20)\d{2}[a-z]?\)",
                        stripped,
                    )
                    # A model or material acronym with a mixed-case suffix
                    # is a sample identifier, e.g. ligand-coated metal clusters.
                    or re.fullmatch(r"[A-Z]{2,9}-[A-Z][a-z][A-Z]{2,6}s?", stripped)
                    # Preserve a complete romanization/Chinese label pair.
                    # A description, separate phrase or unit must still translate.
                    or re.fullmatch(r"[a-z]{3,26}[\u3400-\u9fff]{2,8}", stripped)
                )
            )
        ):
            return SegmentPlan(segment, (SegmentPart(ROLE_PRESERVE, text),))

        if segment.region_kind in {"plain text", "footnote"} and (
            segment.page_height > 0
            and segment.y0 < 0.43 * segment.page_height
            and 0 < segment.size < 0.012 * segment.page_height
        ):
            citations = _footnote_imprints(text)
            if citations:
                return SegmentPlan(segment, citations)
        if segment.page_index in (0, 1) and re.match(r"^Citation:\s+", text):
            record = re.fullmatch(
                r"(Citation:\s+[A-ZÀ-Þ][^:;]{3,360}\s+\((?:19|20)\d\d\)\s+)"
                r"(.{7,300}?)"
                r"([.?!]\s+PLoS\s+ONE\s+\d{1,3}\(\d{1,2}\):\s*e\d{5,9}\.\s+"
                r"https?://doi\.org/10\.1371/journal\.\s*pone\.\d{5,9})"
                r"(\s+(?:Academic )?Editor:\s+.*)?\s*",
                text,
                re.I,
            )
            if record:
                parts = [
                    SegmentPart(ROLE_PRESERVE, record[1]),
                    SegmentPart(ROLE_TRANSLATE, record[2]),
                    SegmentPart(
                        ROLE_PRESERVE,
                        text[
                            record.end(2) : record.start(4) if record[4] else len(text)
                        ],
                    ),
                ]
                if record[4]:
                    parts.append(
                        SegmentPart(ROLE_TRANSLATE, record[4], break_before=True)
                    )
                return SegmentPlan(segment, tuple(parts))
        if segment.region_kind in {"", "plain text"}:
            addresses = _numbered_cyrillic_addresses(text, formula_texts)
            if addresses:
                return SegmentPlan(segment, addresses)
        credits = split_panel_credits(text)
        if credits:
            prefix, names = credits
            parts = (SegmentPart(ROLE_TRANSLATE, prefix),) if prefix else ()
            return SegmentPlan(segment, parts + (SegmentPart(ROLE_PRESERVE, names),))

        if segment.region_kind == "footnote":
            # A quoted bibliographic aside can contain abbreviated journals
            # and individual initials. Translate the surrounding note and
            # quoted work title without splitting a German journal at "d.".
            citation = re.fullmatch(
                r"(?P<note>.{12,2000}?[.?!][”\x22]?)(?P<open>\s*\(\s*[“\x22]\s*)"
                r"(?P<title>[^“”\x22]{6,260}?)(?P<meta>,?[”\x22],?\s+"
                r"(?:[A-Za-zÀ-öø-ÿ]{1,24}\.\s+){2,10}\d{1,4}\s+"
                r"\((?:18|19|20)\d{2}\),\s+pp?\.\s+\d+(?:[-–]\d+)?)"
                r"(?P<extra>,\s+(?:reprinted|translated|published)\s+in\s+[^()]{3,140})?"
                r"(?P<end>[.]?\)\s*)",
                text,
            )
            if citation:
                parts = tuple(
                    SegmentPart(
                        (
                            ROLE_TRANSLATE
                            if key in {"note", "title", "extra"}
                            else ROLE_PRESERVE
                        ),
                        value,
                    )
                    for key, value in citation.groupdict().items()
                    if value
                )
                return SegmentPlan(segment, parts)
            # A narrative note may open with a short list of bibliographic
            # pointers before a discussion. Never route the entire discussion
            # through the title-only reference handler.
            if (
                re.match(r"^\s*\d{1,3}[A-Z]", text)
                and "@" not in text
                and not _AFFILIATION_NOTE_RE.search(text)
                and not looks_like_affiliation(text)
                and len(
                    re.findall(
                        r"\b(?:the|this|these|that|which|not|with|from|as|will|by|whereas|for|of)\b",
                        text,
                        re.I,
                    )
                )
                >= 6
            ):
                prose = re.search(
                    r"\b(?:18|19|20)\d{2}\.\s+(?=(?:For|The|This|These|Here|See)\s+)",
                    text,
                )
                if prose and len(text) - prose.end() >= 80:
                    return SegmentPlan(
                        segment,
                        (
                            SegmentPart(ROLE_PRESERVE, text[: prose.end()]),
                            SegmentPart(ROLE_TRANSLATE, text[prose.end() :]),
                        ),
                    )
                return SegmentPlan(segment, (SegmentPart(ROLE_TRANSLATE, text),))

        if protect_authors and self.last_reference_number is None:
            journal_rows = _physical_front_matter_rows(segment, formula_texts)
            if journal_rows:
                return SegmentPlan(segment, journal_rows)

        if segment.region_kind == "publication_dates":
            event = re.fullmatch(
                r"(.+\d{1,4},\s*[A-Z]?\d{3,10}\s*[—–-]\s*)"
                r"(Published(?: online)?\s+\d{1,2}\s+[A-Za-z]+\s+\d{4})\s*",
                text,
            )
            if event:
                return SegmentPlan(
                    segment,
                    (
                        SegmentPart(ROLE_PRESERVE, event[1]),
                        SegmentPart(ROLE_TRANSLATE, event[2]),
                    ),
                )
        if segment.region_kind == "centered_affiliation":
            return SegmentPlan(segment, (SegmentPart(ROLE_AFFILIATION, text),))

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
            segment.page_index == 0
            and re.match(r"^(?:Academic |Handling )?Editor:\s+\S", stripped, re.I)
            and looks_like_affiliation(stripped)
        ):
            # A person followed by their institution is a single editorial
            # field. The byline heuristic can otherwise split a university
            # name in half and force two rows into one line of space.
            return SegmentPlan(segment, (SegmentPart(ROLE_TRANSLATE, text),))

        if segment.region_kind == "dated_reference":
            span = boxed_date_title(text)
            if span:
                start, end = span
                title = text[start:end]
                software = (
                    re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{2,38}", title)
                    and re.search(r"github\.com/|pypi\.org/|cran\.", text[end:], re.I)
                ) or (
                    re.fullmatch(
                        r"[A-Za-z0-9][\w.-]{1,43}/[A-Za-z0-9][\w.-]{1,78}", title
                    )
                    and re.search(r"Zenodo|github\.com/|gitlab\.com/", text[end:], re.I)
                    and re.search(r"[_\d-]", title)
                )
                return SegmentPlan(
                    segment,
                    (
                        SegmentPart(ROLE_PRESERVE, text[:start]),
                        SegmentPart(
                            ROLE_PRESERVE if software else ROLE_TRANSLATE, title
                        ),
                        SegmentPart(ROLE_PRESERVE, text[end:]),
                    ),
                )
        if segment.region_kind == "hanging_reference":
            span = hanging_work_title(text)
            if span:
                start, end = span
                title = text[start:end]
                # A title consisting solely of a mixed-case package ID
                # has no translatable words. Keep explanations after a
                # colon or any surrounding prose on the translation path.
                identifier = re.fullmatch(r"[A-Za-z]+[a-z][A-Z][A-Za-z0-9]+", title)
                return SegmentPlan(
                    segment,
                    (
                        SegmentPart(ROLE_PRESERVE, text[:start]),
                        SegmentPart(
                            ROLE_PRESERVE if identifier else ROLE_TRANSLATE, title
                        ),
                        SegmentPart(ROLE_PRESERVE, text[end:]),
                    ),
                )

        if (
            segment.region_kind == RUNNING_HEADER_REGION_KIND
            or is_running_header_segment(segment)
        ):
            return SegmentPlan(segment, (SegmentPart(ROLE_PRESERVE, text),))

        # Captions, table notes and recovered contents entries are semantic
        # prose.  Incidental Title Case phrases must not trigger author-name
        # heuristics; "References" in a contents row is not a bibliography.
        if segment.region_kind == "table_cell" and formula_texts:
            # Tabulated area/volume bins can have a raised exponent and
            # their closing parenthesis in a single separate font run.
            area = re.fullmatch(
                r"\s*\(\s*[<>≤≥]?\s*\d+(?:\.\d+)?(?:\s*[-–−]\s*\d+(?:\.\d+)?)?"
                r"\s*[cmk]?m\{v(\d+)\}\s*",
                text,
            )
            if (
                area
                and int(area[1]) < len(formula_texts)
                and re.fullmatch(r"[23]\)", formula_texts[int(area[1])])
            ):
                return SegmentPlan(segment, (SegmentPart(ROLE_PRESERVE, text),))
        if segment.region_kind == "table_footnote":
            label = re.match(r"^\s*Symmetry codes?:\s*", text, re.I)
            if label and re.fullmatch(
                r"(?:\([ivxl]{1,6}\)\s*\{v\d+\}\s*,\s*\{v\d+\}\s*,\s*"
                r"\{v\d+\}[.;]?\s*){2,}",
                text[label.end() :],
            ):
                return SegmentPlan(
                    segment,
                    (
                        SegmentPart(ROLE_TRANSLATE, label[0]),
                        SegmentPart(ROLE_PRESERVE, text[label.end() :]),
                    ),
                )
            software = re.match(r"^(?:Computer programs|Software used):\s*", text, re.I)
            if software:
                tail = text[software.end() :]
                if (
                    len(_FORMULA_RE.findall(tail)) >= 3
                    and len(re.findall(r"\b(?:19|20)\d{2}\b", tail)) >= 2
                    and not re.search(r"\b[a-z]{5,}\b", tail)
                ):
                    return SegmentPlan(
                        segment,
                        (
                            SegmentPart(ROLE_TRANSLATE, software[0]),
                            SegmentPart(ROLE_PRESERVE, tail),
                        ),
                    )
        if (
            segment.region_kind in _TRANSLATABLE_CAPTION_REGION_KINDS
            or segment.region_kind == "toc_entry"
        ):
            return SegmentPlan(segment, (SegmentPart(ROLE_TRANSLATE, text),))

        if segment.region_kind == "title":
            if _REFERENCE_HEADING_RE.fullmatch(stripped):
                # A detected section title still identifies the following
                # records, including short lists led by an agency report.
                self.pending_reference_heading = 3
                return SegmentPlan(segment, (SegmentPart(ROLE_TRANSLATE, text),))
            # A numbered section can be just the name of a software model.
            # Never pass through an ordinary heading or an explanation after it.
            if re.fullmatch(
                r"\d{1,2}(?:\.\d{1,2}){0,3}\.?\s+[A-Za-z]+[a-z][A-Z][A-Za-z0-9]+",
                stripped,
            ):
                return SegmentPlan(segment, (SegmentPart(ROLE_PRESERVE, text),))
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

        if segment.region_kind in {"", "plain text"}:
            if (
                segment.page_height > 0
                and segment.y0 > 0.60 * segment.page_height
                and re.match(r"^[A-Z]\.\s*(?:[A-Z]\.\s*)?[A-Z]", stripped)
                and "[[PDF2ZH_FLOW_" not in text
                and len(re.findall(r"\b[A-Z]\.\s+[A-Z][a-z]", text)) >= 3
            ):
                # A continued author list can fill the first block on the
                # final page, with the next numbered item in another column.
                # Require both a final named author and a complete locator.
                tail = re.fullmatch(
                    r"[^;!?]{8,900},\s+and\s+(?:[A-Z]\.\s*){1,4}"
                    r"[A-Z][\w’'-]+,\s+(?P<title>[A-Z][^;!?]{10,400}),\s+"
                    r"arXiv:\d{4}\.\d{4,5}(?:v\d+)?\.?\s*",
                    text,
                )
                if tail:
                    start, end = tail.span("title")
                    return SegmentPlan(
                        segment,
                        (
                            SegmentPart(ROLE_PRESERVE, text[:start]),
                            SegmentPart(ROLE_TRANSLATE, text[start:end]),
                            SegmentPart(ROLE_PRESERVE, text[end:]),
                        ),
                    )
            if segment.page_height > 0 and segment.y0 > 0.6 * segment.page_height:
                divided = split_terminal_column(text, formula_texts)
                if divided:
                    parts = []
                    for idx, (start, left, right) in enumerate(divided):
                        end = (
                            divided[idx + 1][0] if idx + 1 < len(divided) else len(text)
                        )
                        if left > start:
                            parts.append(
                                SegmentPart(
                                    ROLE_PRESERVE,
                                    text[start:left],
                                    break_before=idx > 0,
                                )
                            )
                        if right > left:
                            parts.append(SegmentPart(ROLE_TRANSLATE, text[left:right]))
                        if end > right:
                            parts.append(SegmentPart(ROLE_PRESERVE, text[right:end]))
                    return SegmentPlan(segment, tuple(parts))
            spans = author_date_title_spans(text, following_heading=heading_hint)
            if any(
                re.search(r"\s+\((?:18|19|20)\d{2}[a-z]?\)\.\s+", text[left:right])
                for _, left, right in spans
            ):
                spans = []
            if not spans:
                spans = mixed_author_date_titles(text, segment.break_offsets)
            if not spans:
                spans = comma_date_titles(text, segment.break_offsets, formula_texts)
            if not spans:
                spans = colon_reference_spans(
                    text, following_heading=heading_hint, formulas=formula_texts
                )
            if spans:
                parts = []
                for index, (start, left, right) in enumerate(spans):
                    end = spans[index + 1][0] if index + 1 < len(spans) else len(text)
                    if start < left:
                        parts.append(
                            SegmentPart(
                                ROLE_PRESERVE, text[start:left], break_before=index > 0
                            )
                        )
                    title = text[left:right]
                    role = (
                        ROLE_PRESERVE
                        if re.fullmatch(r"\[\[PDF2ZH_FLOW_\d+\]\]", title)
                        else ROLE_TRANSLATE
                    )
                    parts.append(SegmentPart(role, title))
                    if right < end:
                        parts.append(SegmentPart(ROLE_PRESERVE, text[right:end]))
                self.pending_reference_heading = 2
                return SegmentPlan(segment, tuple(parts))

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
            # A book publisher can contain "University" after an initials
            # byline. Let an explicit opening citation label reach the
            # sequence and publication checks before assuming an address.
            and not re.match(r"^\s*[\[［]\s*[Ss]?\d{1,4}\s*[\]］]", text)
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
                        or (
                            preceding_reference_number is not None
                            and region.markers[0].number
                            == preceding_reference_number + 1
                            and region.markers[0].prefix == preceding_reference_prefix
                            and re.fullmatch(
                                r"\s*(?:ph|mat|ex|th|lat|dyn|qc|sci|ao|dis-nn)\]"
                                r"\s*\((?:19|20)\d\d[a-z]?\)\.\s*",
                                prefix,
                            )
                        )
                        or (
                            preceding_reference_number is not None
                            and region.markers[0].number
                            == preceding_reference_number + 1
                            and re.fullmatch(
                                r"\s*[a-z]{2,18}\s+\d{1,5},\s+\d{1,9}\s+"
                                r"\((?:19|20)\d\d\)\.\s*",
                                prefix,
                            )
                        )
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
                if marker.kind == "formula-note" or is_explanatory_reference_note(
                    text[marker.end : next_start]
                ):
                    body_start = marker.end
                    if marker.kind == "formula-note" or re.fullmatch(
                        r"\d{1,4}\.", text[marker.start : marker.end]
                    ):
                        # Translators strip a leading blank. Keep the source
                        # separator with the numbered label, as in an ordinary
                        # reference, so the first translated word stays clear.
                        while body_start < next_start and text[body_start] in " \t":
                            body_start += 1
                    parts.extend(
                        (
                            SegmentPart(
                                ROLE_PRESERVE,
                                text[marker.start : body_start],
                                break_before=index > 0 or bool(prefix.strip()),
                            ),
                            SegmentPart(ROLE_TRANSLATE, text[body_start:next_start]),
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
