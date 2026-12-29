from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal
from pdf2zh.journal_references import (
    colon_reference_spans,
    comma_date_titles,
    has_vancouver_doi_tail,
)
from pdf2zh.source_segmentation import (
    scientific_abbreviation_spans,
    scientific_reference_spans,
)

from pdf2zh.translation_policy import (
    find_reference_markers,
    is_explanatory_reference_note,
    looks_like_affiliation,
    looks_like_author_list,
    reference_entry_score,
    split_numbered_reference_region,
)

_ENGLISH_WORD_RE = re.compile(r"[A-Za-z]{2,}")
_FIRST_ALPHA_RE = re.compile(r"[A-Za-zА-Яа-яЁё]")
_SENTENCE_END_RE = re.compile(r"[.!?](?=(?:[\"'\u2019\u201d)\]]|\s|$))")
_TERMINAL_RE = re.compile(
    r"[.!?](?:[\"'\u2019\u201d)\]]|\s|\{\s*v\d+\s*\})*$",
    re.IGNORECASE,
)
_DANGLING_CONTINUATION_CUE_RE = re.compile(
    r"(?:"
    r"\b(?:a|an|the|and|or|of|to|from|for|with|without|via|into|"
    r"through|using|including)"
    r"|\b(?:according|due|owing|referred)\s+to"
    r"|\b(?:based|dependent)\s+on"
    r"|\b(?:defined|determined|given|obtained|calculated|computed)\s+by"
    r"|\b(?:known|defined|denoted|referred)\s+as"
    r")\s*$",
    re.IGNORECASE,
)
_REFERENCE_INTERNAL_TOKEN_RE = re.compile(
    r"\{\s*v[\d\s]+\s*\}|" r"\[\[PDF2ZH_(?:FLOW|ITALIC|REF)(?:_[^\]]*)?\]\]",
    re.IGNORECASE,
)
_REFERENCE_YEAR_END_RE = re.compile(
    r"(?:\((?:19|20)\d{2}[a-z]?\)|(?:19|20)\d{2}[a-z]?)[.,;:]?\s*$",
    re.IGNORECASE,
)
_REFERENCE_VOLUME_PAGE_END_RE = re.compile(
    r"\b\d{1,4}(?:\s*\(\d{1,4}(?:[_\s-]*(?:Suppl(?:ement)?|Part|Pt)\.?[_\s-]*\d*)?\))?\s*[,;:]\s*"
    r"(?:[A-Za-z]?\d{2,}(?:\s*[-\u2013\u2014]\s*\d+)?|e\d+)\.?\s*$",
    re.IGNORECASE,
)
_REFERENCE_PUBLISHER_YEAR_END_RE = re.compile(
    r"\([^()\r\n]{0,160}\b(?:IEEE|ACM|Springer|Elsevier|Wiley|Press|Publishing|Publishers?)"
    r"\b[^()\r\n]{0,160}\b(?:19|20)\d{2}[a-z]?\)\s*[.,;:]?\s*$",
    re.IGNORECASE,
)
_REFERENCE_AUTHOR_NAME_RE = re.compile(
    r"(?<![A-Za-z])(?:[A-Z]\.(?:\s*)?){1,4}"
    r"[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+|"
    r"(?<![A-Za-z])[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{2,},\s*"
    r"(?:[A-Z]\.(?:\s*)?){1,4}"
)


@dataclass(frozen=True, order=True)
class SegmentRef:
    page_id: int
    segment_index: int


@dataclass(frozen=True)
class FlowSegment:
    ref: SegmentRef
    text: str
    x0: float
    x1: float
    y0: float
    y1: float
    size: float
    page_width: float
    page_height: float
    region_kind: str = "plain text"
    formula_texts: tuple[str, ...] = ()
    break_offsets: tuple[int, ...] = ()
    proceedings_edge: tuple[str, int, int] | None = None

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def center_x(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass(frozen=True)
class ContinuationEdge:
    left: SegmentRef
    right: SegmentRef
    kind: Literal["column", "page"]
    join_mode: Literal["normal", "line_hyphen_candidate"]
    confidence: float
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class FragmentSpan:
    ref: SegmentRef
    start: int
    end: int


@dataclass(frozen=True)
class ContinuationGroup:
    edge: ContinuationEdge
    fragments: tuple[FragmentSpan, FragmentSpan]


@dataclass(frozen=True)
class ReferenceContinuationGroup:
    """One bibliography entry split across a physical page boundary.

    ``fragments[0]`` includes the source reference marker so the structured
    reference translator can see the complete entry.  ``left_marker_end`` lets
    the converter preserve that marker outside a later layout override, keeping
    the document-level reference-number state intact.  The right fragment stops
    immediately before the following entry marker.
    """

    reference_number: int
    reference_prefix: str
    fragments: tuple[FragmentSpan, FragmentSpan]
    left_marker_end: int
    next_marker_start: int


@dataclass(frozen=True)
class _ReferenceTail:
    segment: FlowSegment
    span: FragmentSpan
    marker_end: int
    number: int
    prefix: str


@dataclass(frozen=True)
class _ReferenceHead:
    segment: FlowSegment
    span: FragmentSpan
    number: int
    prefix: str


def _looks_like_body_prose(segment: FlowSegment) -> bool:
    text = segment.text.strip()
    if segment.region_kind != "plain text" or len(text) < 8:
        return False
    if (
        re.match(r"^(?:Received|Accepted|Published(?:\s+online)?)\s*:", text, re.I)
        or text == "Check for updates"
    ):
        return False
    if (
        len(_ENGLISH_WORD_RE.findall(text)) < 2
        and len(re.findall(r"\b[А-Яа-яЁё]{3,}\b", text)) < 4
    ):
        return False
    if _looks_like_reference_segment(text):
        return False
    if looks_like_author_list(text) or looks_like_affiliation(text):
        # A paragraph can name an institution in a later sentence. A
        # lower-case, verb-bearing first clause can still finish the body
        # sentence at the bottom of the preceding column. Do not skip it
        # and silently join the left column to the next heading instead.
        first, separator, rest = text.partition(". ")
        if not (
            separator
            and rest[:1].isupper()
            and text[:1].islower()
            and "@" not in text
            and len(_ENGLISH_WORD_RE.findall(first)) >= 7
            and re.search(
                r"\b(?:were|was|is|are|gave|had|has|have|did|[a-z]{3,}ed)\b", first
            )
            and not looks_like_affiliation(first)
            and not looks_like_author_list(first)
        ):
            return False
    return True


def _looks_like_reference_segment(text: str) -> bool:
    """Reject bibliography prose only when its structure supports the score.

    ``reference_entry_score`` deliberately combines several weak signals.  That
    is useful for bibliography routing, but a score of three is not sufficient
    by itself at a reading-flow boundary.  Ordinary prose can contain both
    several commas and a section reference followed by a capitalized sentence
    (for example, ``Section V-B. When ...``); the latter resembles an author
    initial and surname to the scoring regex.

    Keep the conservative exclusion for a leading numbered reference or a
    scored fragment with bibliography structure. Acronyms followed by a new
    sentence ("TLS. Moreover") can mimic initials even at a score of four. This
    preserves the independent reference-continuation path while allowing
    ordinary multi-sentence body text to participate in column/page flow.
    """

    compact = text.strip()
    # A numbered method with a run-in label can continue across a page.
    # Skipping it can join text from the previous column to an unrelated
    # sentence on the following page. Require a complete prose subject.
    if (
        re.match(
            r"^\d{1,2}\.\s+[A-Z][a-z-]+(?:\s+[a-z-]+){1,6}:\s+"
            r"(?:We\s+(?:can|may|use|choose|consider)|This\s+(?:method|approach|procedure))\b",
            compact,
        )
        and not _has_reference_terminal(compact)
        and len(_ENGLISH_WORD_RE.findall(compact)) >= 9
    ):
        return False
    markers = find_reference_markers(compact)
    if any(not compact[: marker.start].strip() for marker in markers):
        return True
    score = reference_entry_score(compact)
    return score >= 3 and (
        _has_reference_terminal(compact)
        or _has_incomplete_reference_author_structure(compact)
    )


def _has_incomplete_reference_author_structure(text: str) -> bool:
    """Recognize an unnumbered citation tail without mistaking body prose.

    A reference marker can be emitted as its own PDF segment, leaving the
    following author/title fragment apparently unnumbered and unfinished.  Two
    author-name shapes are strong evidence; one is accepted only at the start
    of a comma-rich fragment.  The latter deliberately does not match the
    ``Section V-B. When ...`` body case that motivated the score-three
    relaxation because its lone initial/surname-like token is embedded later.
    """

    # Vancouver bylines use unpunctuated initials after each surname.
    # Require the entire initial sequence and a capitalized title onset.
    if re.match(
        r"^\s*(?:[A-ZÀ-Þ][\w'’-]{1,48}\s+[A-Z](?:-?[A-Z]){0,3},\s+){2,20}"
        r"[A-ZÀ-Þ][\w'’-]{1,48}\s+[A-Z](?:-?[A-Z]){0,3}\.\s+[A-ZÀ-Þ][a-zà-ÿ]",
        text,
    ):
        return True
    matches = list(_REFERENCE_AUTHOR_NAME_RE.finditer(text))
    if len(matches) >= 2:
        return True
    return bool(
        matches and not text[: matches[0].start()].strip() and text.count(",") >= 2
    )


def _column_index(segment: FlowSegment) -> int | None:
    if (
        segment.page_width <= 0
        or segment.width >= segment.page_width * 0.58
        or (
            segment.width >= segment.page_width * 0.50
            and segment.x0 < segment.page_width * 0.45
            and segment.x1 > segment.page_width * 0.55
        )
    ):
        return None
    return 0 if segment.center_x < segment.page_width / 2 else 1


def _resolved_reference_text(text: str, formula_texts: Sequence[str] = ()) -> str:
    resolved = (
        re.sub(
            r"\{v(\d+)\}",
            lambda m: (
                formula_texts[int(m[1])] if int(m[1]) < len(formula_texts) else m[0]
            ),
            text,
        )
        .rstrip()
        .replace("−", "-")
    )
    # Italic runs can have no explicit space glyph between the journal name
    # and the volume. Restore the field boundary on the scoring copy only.
    resolved = re.sub(r"\betal\.", "et al.", resolved)
    return re.sub(
        r"(?<=[A-Za-z.])(?=\d{1,4},\s*\d+(?:[-–]\d+)?\s*\((?:19|20)\d{2}\))",
        " ",
        resolved,
    )


def _has_reference_terminal(text: str, formula_texts: Sequence[str] = ()) -> bool:
    compact = _resolved_reference_text(text, formula_texts)
    return bool(
        _REFERENCE_YEAR_END_RE.search(compact)
        or _REFERENCE_VOLUME_PAGE_END_RE.search(compact)
        or _REFERENCE_PUBLISHER_YEAR_END_RE.search(compact)
        or has_vancouver_doi_tail(compact)
    )


def _has_unsafe_reference_token(text: str, *, allow_formulas: bool = False) -> bool:
    if allow_formulas:
        text = re.sub(r"\{v\d+\}", "", text)
    return _REFERENCE_INTERNAL_TOKEN_RE.search(text) is not None


def _reference_tail(
    segment: FlowSegment, *, allow_formulas: bool = False
) -> _ReferenceTail | None:
    if segment.region_kind != "plain text":
        return None
    region = split_numbered_reference_region(
        segment.text, formula_texts=segment.formula_texts
    )
    if region is None:
        markers = find_reference_markers(segment.text)
        resolved = _resolved_reference_text(segment.text, segment.formula_texts)
        explicit_author = re.match(
            r"^\s*(?:\d+\.|\[\d+\])\s+[A-Z][A-Za-z'’-]+,\s*"
            r"(?:[A-Z]\.\s*|-){1,8}et al\.\s+[A-Z]",
            resolved,
        )
        if (
            len(markers) != 1
            or segment.text[: markers[0].start].strip()
            or (
                not explicit_author
                and (
                    not _has_incomplete_reference_author_structure(
                        segment.text[markers[0].end :]
                    )
                    or reference_entry_score(segment.text) < 3
                )
            )
        ):
            return None
        marker = markers[0]
        region_end = len(segment.text)
    else:
        if segment.text[region.end :].strip():
            return None
        marker = region.markers[-1]
        region_end = region.end
    if marker.number is None:
        return None
    span = FragmentSpan(segment.ref, marker.start, region_end)
    candidate = segment.text[span.start : span.end]
    if _has_unsafe_reference_token(
        candidate, allow_formulas=allow_formulas
    ) or _has_reference_terminal(candidate, segment.formula_texts):
        return None
    return _ReferenceTail(
        segment=segment,
        span=span,
        marker_end=marker.end,
        number=marker.number,
        prefix=marker.prefix,
    )


def _reference_head(
    segment: FlowSegment, *, allow_formulas: bool = False
) -> _ReferenceHead | None:
    if segment.region_kind != "plain text":
        return None
    markers = find_reference_markers(segment.text)
    if not markers:
        return None
    marker = markers[0]
    if marker.number is None or marker.start <= 0:
        return None
    span = FragmentSpan(segment.ref, 0, marker.start)
    candidate = segment.text[span.start : span.end]
    if (
        not candidate.strip()
        or _has_unsafe_reference_token(candidate, allow_formulas=allow_formulas)
        or not _has_reference_terminal(candidate, segment.formula_texts)
    ):
        return None
    return _ReferenceHead(
        segment=segment,
        span=span,
        number=marker.number,
        prefix=marker.prefix,
    )


def _reference_geometry_is_compatible(
    left: FlowSegment,
    right: FlowSegment,
    *,
    same_page: bool = False,
    dated_columns: bool = False,
) -> bool:
    left_column = _column_index(left)
    right_column = _column_index(right)
    if same_page:
        if left_column != 0 or right_column != 1:
            return False
    elif left_column not in {1, None} or right_column not in {0, None}:
        return False
    largest_size = max(abs(left.size), abs(right.size), 0.01)
    if abs(left.size - right.size) / largest_size > 0.15:
        return False
    largest_width = max(left.width, right.width, 0.01)
    if min(left.width, right.width) / largest_width < 0.72:
        return False
    if left.y0 > left.page_height * 0.28:
        # On the last page publishers balance both columns. The transition
        # can be well above the footer. Require multiple reference labels in
        # each block and matching top and bottom baselines.
        if not (
            same_page
            and (
                abs(left.y0 - right.y0) < largest_size * 1.45
                or (
                    not dated_columns
                    and 0 < right.y0 - left.y0 < largest_size * 5
                    and len(find_reference_markers(left.text)) >= 4
                    and len(find_reference_markers(right.text)) >= 4
                    and _first_alpha_is_lower(right.text)
                    and re.search(r",\s+[A-Z][a-zA-Z-]+\s+[a-z]{3,}\s*$", left.text)
                    and min(left.y1 - left.y0, right.y1 - right.y0) > 18 * largest_size
                )
            )
            and abs(left.y1 - right.y1) < largest_size * 0.55
            and min(left.y1 - left.y0, right.y1 - right.y0) >= 4 * largest_size
            and (
                dated_columns
                or (
                    len(find_reference_markers(left.text)) >= 2
                    and len(find_reference_markers(right.text)) >= 2
                )
            )
        ):
            return False
    return right.y1 >= right.page_height * 0.72


def _span_overlaps(
    candidate: FragmentSpan,
    occupied: Sequence[FragmentSpan],
) -> bool:
    return any(
        candidate.ref == existing.ref
        and candidate.start < existing.end
        and existing.start < candidate.end
        for existing in occupied
    )


def _first_alpha_is_lower(text: str) -> bool:
    match = _FIRST_ALPHA_RE.search(text)
    return bool(match and match.group(0).islower())


def _after_leading_balanced_parenthetical(text: str) -> str | None:
    """Return prose following one complete leading parenthetical.

    A physical page may begin with a parenthetical qualifier whose first word is
    a proper name or model identifier, while the sentence itself resumes with a
    lower-case word after the closing delimiter.  Treat only a balanced leading
    ``(...)``/``[...]`` group as skippable; an unmatched delimiter must keep the
    conservative cross-boundary rejection behaviour.
    """

    compact = text.lstrip()
    pairs = {"(": ")", "[": "]", "（": "）", "［": "］"}
    expected = pairs.get(compact[:1])
    if expected is None:
        return None
    stack = [expected]
    for index, character in enumerate(compact[1:], start=1):
        nested = pairs.get(character)
        if nested is not None:
            stack.append(nested)
            continue
        if character != stack[-1]:
            continue
        stack.pop()
        if not stack:
            return compact[index + 1 :]
    return None


def _continuation_start_reason(text: str) -> str | None:
    remainder = _after_leading_balanced_parenthetical(text)
    if remainder is not None:
        if _first_alpha_is_lower(remainder):
            return "lowercase-after-leading-parenthetical"
        return None
    if _first_alpha_is_lower(text):
        return "lowercase-right"
    return None


def _left_has_dangling_continuation_cue(text: str) -> bool:
    """Return whether a page-end fragment grammatically requires a complement.

    Lower-case continuation is normally the safest cross-page signal.  It is
    insufficient when the next fragment starts with an eponym or other proper
    name (for example, ``from the`` + ``Ambegaokar--Baratoff relation``).  A
    narrowly scoped dangling determiner/preposition/verb phrase is independent
    evidence that the following capitalized phrase belongs to the same sentence.
    """

    compact = text.rstrip()
    return bool(compact and _DANGLING_CONTINUATION_CUE_RE.search(compact))


def _ends_sentence(text: str) -> bool:
    return bool(_TERMINAL_RE.search(text.rstrip()))


def _repeated_term_after_dangling_modifier(left: str, right: str) -> bool:
    """Require both a missing noun and a previously introduced capitalized term."""
    if not re.search(
        r"\b(?:in|of|with|on|from|to|for|by)\s+(?:the|an?)\s+[a-z][a-z-]{2,}\s*$",
        left,
    ):
        return False
    term = re.match(
        r"\s*([A-Z][A-Za-z-]{2,})\s+(?:in|of|with|on|from|to|for|by)\b", right
    )
    return bool(term and re.search(r"\b" + re.escape(term[1]) + r"\b", left))


def _body_follows_column_figure(
    right: FlowSegment, segments: Sequence[FlowSegment]
) -> bool:
    """Prove a low column start follows a figure caption or a full-width table note."""
    caption_refs = {tail.ref for _, tail in _caption_column_pairs(segments)}
    above = [
        (
            replace(item, region_kind="figure_caption")
            if item.ref in caption_refs
            else item
        )
        for item in segments
        if item.ref != right.ref
        and item.ref.page_id == right.ref.page_id
        and item.y0 >= right.y1
        and min(item.x1, right.x1) - max(item.x0, right.x0)
        >= 0.5 * min(item.width, right.width)
    ]
    # Never skip an earlier body block even when a prose heuristic excluded it.
    if not above or any(item.region_kind in {"plain text", "title"} for item in above):
        return False
    caption = min(above, key=lambda item: item.y0)
    em = max(right.size, caption.size, 0.01)
    if caption.region_kind not in {"figure_caption", "table_footnote"}:
        return False
    if caption.region_kind == "table_footnote" and not any(
        item.region_kind == "table_caption"
        and item.ref.page_id == caption.ref.page_id
        and item.y0 > caption.y1
        and abs(item.x0 - caption.x0) <= 2 * em
        for item in segments
    ):
        return False
    spanning_figure = bool(
        caption.width >= right.page_width * 0.58
        and caption.x0 <= right.x0 + em
        and caption.x1 >= right.x1 - em
        and caption.y0 - right.y1 <= 6 * em
    )
    return spanning_figure or bool(
        _column_index(caption) == _column_index(right)
        and caption.y0 - right.y1 <= 4 * em
        and abs(caption.x0 - right.x0) <= 2 * em
        and min(caption.width, right.width) >= 0.72 * max(caption.width, right.width)
    )


def _body_below_front_matter(right, segments):
    """Two aligned body columns may start below a wide opening abstract."""
    left = _ordered_column_segments(segments, 0)
    if not left or abs(left[0].y1 - right.y1) > 2 * right.size:
        return False
    above = [
        item
        for item in segments
        if item.ref.page_id == right.ref.page_id
        and item.region_kind == "plain text"
        and item.y0 > right.y1
        and min(item.x1, right.x1) - max(item.x0, right.x0) > right.width * 0.5
    ]
    return (
        bool(above)
        and all(_column_index(item) is None for item in above)
        and any(
            len(item.text) > 250
            and _ends_sentence(item.text)
            and item.width >= right.width * 1.25
            and item.y0 - right.y1 <= 0.2 * right.page_height
            for item in above
        )
    )


def _compatible_boundary(
    left: FlowSegment,
    right: FlowSegment,
    kind: Literal["column", "page"],
    *,
    below_column_figure: bool = False,
    above_bottom_figure: bool = False,
) -> tuple[bool, tuple[str, ...]]:
    if not (_looks_like_body_prose(left) and _looks_like_body_prose(right)):
        return False, ()
    if re.search(r"[А-Яа-яЁё]{4,}", left.text + right.text) and not (
        re.search(r"[а-яё]{2,}-\s*$", left.text)
        and re.match(r"\s*[а-яё]{3,}", right.text)
    ):
        return False, ()
    continuation_start = _continuation_start_reason(right.text)
    if (
        continuation_start is None
        and re.search(r"\b(?:Supporting|Supplementary|Supplemental)\s*$", left.text)
        and re.match(r"\s*(?:Information|Materials?)\b", right.text)
    ):
        continuation_start = "split-supplementary-material-label"
    if continuation_start is None and _left_has_dangling_continuation_cue(left.text):
        continuation_start = "capitalized-after-dangling-cue"
    if (
        continuation_start is None
        and below_column_figure
        and _repeated_term_after_dangling_modifier(left.text, right.text)
    ):
        continuation_start = "repeated-term-after-dangling-modifier"
    if _ends_sentence(left.text) or continuation_start is None:
        return False, ()
    largest_size = max(abs(left.size), abs(right.size), 0.01)
    if abs(left.size - right.size) / largest_size > 0.15:
        return False, ()
    largest_width = max(left.width, right.width, 0.01)
    short_word_tail = (
        kind == "column"
        and left.text.rstrip().endswith("-")
        and _first_alpha_is_lower(right.text)
        and len(_ENGLISH_WORD_RE.findall(right.text)) <= 4
    )
    if kind == "page" and right.y1 >= right.page_height * 0.8:
        # A display can follow just a few words on the new page. Allow a
        # narrower continuation when the broken word is also printed in
        # full in the preceding paragraph. Otherwise retain the width gate.
        prefix = re.search(r"\b([a-z]{2,})-\s*$", left.text)
        suffix = re.match(r"\s*([a-z]{2,})\b", right.text)
        short_word_tail = bool(
            prefix
            and suffix
            and right.width < left.width
            and re.search(
                rf"\b{prefix[1]}{suffix[1]}\b", left.text[: prefix.start()], re.I
            )
        )
    if min(left.width, right.width) / largest_width < 0.72 and not short_word_tail:
        return False, ()
    if left.y0 > left.page_height * 0.28 and not above_bottom_figure:
        return False, ()
    reasons = ["unfinished-left", continuation_start, "matching-body-style"]
    if kind == "column":
        if _column_index(left) != 0 or _column_index(right) != 1:
            return False, ()
        if right.y1 < right.page_height * 0.55 and not below_column_figure:
            return False, ()
        reasons.append("column-boundary")
        if below_column_figure:
            reasons.append("body-below-column-figure")
    else:
        reasons.append("physical-page-boundary")
    return True, tuple(reasons)


def _caption_column_pairs(segments):
    """Recognize a two-column legend even if only its first half is labelled."""
    pairs = []
    for left in segments:
        if (
            left.region_kind != "figure_caption"
            or _column_index(left) != 0
            or _ends_sentence(left.text)
        ):
            continue
        candidates = [
            right
            for right in segments
            if right.ref.page_id == left.ref.page_id
            and right.region_kind in {"plain text", "figure_caption"}
            and _column_index(right) == 1
            and _continuation_start_reason(right.text) is not None
            and abs(left.size - right.size) <= 0.1 * left.size
            and abs(left.y1 - right.y1) <= left.size
            and abs(left.y0 - right.y0) <= 3 * left.size
            and min(left.width, right.width) >= 0.9 * max(left.width, right.width)
        ]
        if len(candidates) == 1:
            pairs.append((left, candidates[0]))
    return pairs


def _body_precedes_bottom_figure(left, segments):
    """A bottom float can terminate the body columns well above the page foot."""
    below = [
        item
        for item in segments
        if item.ref != left.ref
        and item.ref.page_id == left.ref.page_id
        and item.y1 <= left.y0 + left.size
        and min(item.x1, left.x1) - max(item.x0, left.x0) >= 0.5 * left.width
    ]
    caption_refs = {right.ref for _, right in _caption_column_pairs(segments)}
    return any(
        item.region_kind in {"figure_caption", "table_caption"}
        or item.ref in caption_refs
        for item in below
    ) and not any(
        item.region_kind in {"plain text", "title"} and item.ref not in caption_refs
        for item in below
    )


def _ordered_column_segments(
    segments: Sequence[FlowSegment],
    column: int,
) -> list[FlowSegment]:
    caption_refs = {right.ref for _, right in _caption_column_pairs(segments)}
    selected = [
        segment
        for segment in segments
        if _looks_like_body_prose(segment)
        and _column_index(segment) == column
        and segment.ref not in caption_refs
    ]
    return sorted(
        selected, key=lambda item: (-item.y1, item.x0, item.ref.segment_index)
    )


def _ordered_spanning_segments(
    segments: Sequence[FlowSegment],
) -> list[FlowSegment]:
    selected = [
        segment
        for segment in segments
        if _looks_like_body_prose(segment) and _column_index(segment) is None
    ]
    return sorted(
        selected,
        key=lambda item: (-item.y1, item.x0, item.ref.segment_index),
    )


def _page_boundary_body_segment(
    segments: Sequence[FlowSegment],
    *,
    boundary: Literal["head", "tail"],
) -> FlowSegment | None:
    """Return the first/last body segment in visual reading order.

    Two-column pages normally start in the left column and finish in the right.
    A wide prose block is selected only when it physically precedes the first
    column or follows the last one.  This also covers ordinary single-column
    journal pages without weakening the cross-column detector.
    """
    left = _ordered_column_segments(segments, 0)
    right = _ordered_column_segments(segments, 1)
    spanning = _ordered_spanning_segments(segments)
    if boundary == "head":
        candidate = left[0] if left else (right[0] if right else None)
        wide = spanning[0] if spanning else None
        if candidate is None:
            return wide
        if wide is not None and wide.y1 >= candidate.y1:
            return wide
        return candidate
    candidate = right[-1] if right else (left[-1] if left else None)
    wide = spanning[-1] if spanning else None
    if candidate is None:
        return wide
    if wide is not None and wide.y0 <= candidate.y0:
        return wide
    return candidate


def detect_page_edges(segments: Sequence[FlowSegment]) -> list[ContinuationEdge]:
    """Detect only high-confidence left-column to right-column continuations."""
    caption_edges = [
        ContinuationEdge(
            left.ref,
            right.ref,
            "column",
            "normal",
            0.95,
            ("unfinished-caption", "matching-caption-columns"),
        )
        for left, right in _caption_column_pairs(segments)
    ]
    left_column = _ordered_column_segments(segments, 0)
    right_column = _ordered_column_segments(segments, 1)
    if not left_column or not right_column:
        return caption_edges
    left = left_column[-1]
    right = right_column[0]
    above_float = _body_precedes_bottom_figure(left, segments) or (
        left.text.rstrip().endswith("-")
        and len(left_column) == len(right_column) == 1
        and abs(left.y1 - right.y1) <= 2 * left.size
    )
    accepted, reasons = _compatible_boundary(
        left, right, "column", above_bottom_figure=above_float
    )
    if not accepted and (
        _body_follows_column_figure(right, segments)
        or _body_below_front_matter(right, segments)
    ):
        accepted, reasons = _compatible_boundary(
            left,
            right,
            "column",
            below_column_figure=True,
            above_bottom_figure=above_float,
        )
    if not accepted:
        return caption_edges
    hyphenated = left.text.rstrip().endswith("-")
    return caption_edges + [
        ContinuationEdge(
            left.ref,
            right.ref,
            "column",
            "line_hyphen_candidate" if hyphenated else "normal",
            0.96 if hyphenated else 0.93,
            reasons,
        )
    ]


def detect_cross_page_edge(
    previous: Sequence[FlowSegment],
    following: Sequence[FlowSegment],
) -> ContinuationEdge | None:
    """Detect a continuation across consecutive physical pages.

    Floats and captions are absent because only ``plain text`` regions enter the
    candidate columns.  This lets a body paragraph resume below a top-of-page
    figure, as in the Yan regression document.
    """
    if not previous or not following:
        return None
    previous_page = previous[0].ref.page_id
    following_page = following[0].ref.page_id
    if following_page != previous_page + 1:
        return None

    tail = _page_boundary_body_segment(previous, boundary="tail")
    head = _page_boundary_body_segment(following, boundary="head")
    if tail is None or head is None:
        return None
    accepted, reasons = _compatible_boundary(
        tail,
        head,
        "page",
        above_bottom_figure=_body_precedes_bottom_figure(tail, previous),
    )
    if not accepted:
        return None
    hyphenated = tail.text.rstrip().endswith("-")
    return ContinuationEdge(
        tail.ref,
        head.ref,
        "page",
        "line_hyphen_candidate" if hyphenated else "normal",
        0.97 if hyphenated else 0.94,
        reasons,
    )


def detect_colon_title_continuation(
    previous: Sequence[FlowSegment],
    following: Sequence[FlowSegment],
    *,
    occupied: Sequence[FragmentSpan] = (),
) -> ContinuationGroup | None:
    """Join only verified title fragments across unnumbered bibliography columns."""
    tails = []
    heads = []
    for segments, output, leading in (
        (previous, tails, False),
        (following, heads, True),
    ):
        for segment in segments:
            if segment.region_kind != "plain text":
                continue
            if segment.proceedings_edge:
                role, left, right = segment.proceedings_edge
                span = FragmentSpan(segment.ref, left, right)
                if role == ("head" if leading else "tail") and not _span_overlaps(
                    span, occupied
                ):
                    output.append((segment, span, "proceedings"))
                continue
            dated = ".:" not in segment.text
            if dated:
                entries = comma_date_titles(
                    segment.text, segment.break_offsets, segment.formula_texts
                )
            else:
                entries = colon_reference_spans(
                    segment.text, formulas=segment.formula_texts
                )
            if len(entries) < 2:
                continue
            start, left, right = entries[0 if leading else -1]
            if leading:
                if left or right >= entries[1][0]:
                    continue
            elif (
                left <= start
                or right != len(segment.text.rstrip())
                or _TERMINAL_RE.search(segment.text)
            ):
                continue
            text = segment.text[left:right]
            if _has_unsafe_reference_token(text) or len(text) > 1200:
                continue
            span = FragmentSpan(segment.ref, left, right)
            if not _span_overlaps(span, occupied):
                output.append((segment, span, dated))
    matches = []
    for left, tail, dated in tails:
        for right, head, same_style in heads:
            if dated != same_style:
                continue
            delta = right.ref.page_id - left.ref.page_id
            if delta not in (0, 1) or not _reference_geometry_is_compatible(
                left, right, same_page=not delta, dated_columns=dated
            ):
                continue
            edge = ContinuationEdge(
                left.ref,
                right.ref,
                "page" if delta else "column",
                (
                    "line_hyphen_candidate"
                    if left.text.rstrip().endswith("-")
                    else "normal"
                ),
                0.98,
                (
                    "author-year-title" if dated else "author-colon-title",
                    "dated-reference-list",
                ),
            )
            matches.append(ContinuationGroup(edge, (tail, head)))
    return matches[0] if len(matches) == 1 else None


def detect_reference_note_continuations(
    segments: Sequence[FlowSegment],
    *,
    occupied: Sequence[FragmentSpan] = (),
) -> list[ContinuationGroup]:
    """Join supplemental-material prose notes split across bibliography columns.

    Unlike a title continuation, this note has no authors or publication year.
    Require consecutive entry numbers and matching column geometry; only the
    note text is translated jointly, keeping both reference markers untouched.
    """
    groups = []
    used = list(occupied)
    for left in segments:
        if left.region_kind != "plain text" or _column_index(left) != 0:
            continue
        markers = find_reference_markers(left.text)
        if not markers:
            continue
        marker = markers[-1]
        note = left.text[marker.end :]
        if (
            marker.number is None
            or not is_explanatory_reference_note(note)
            or _TERMINAL_RE.search(note)
            or _has_unsafe_reference_token(note)
        ):
            continue
        for right in segments:
            if (
                right.ref.page_id != left.ref.page_id
                or right.region_kind != "plain text"
                or _column_index(right) != 1
                or abs(left.size - right.size) > 0.15 * max(left.size, right.size)
                or min(left.width, right.width) < 0.72 * max(left.width, right.width)
                or abs(left.y1 - right.y1) > 2 * max(left.size, right.size)
            ):
                continue
            following = find_reference_markers(right.text)
            if not following:
                continue
            next_marker = following[0]
            prefix = right.text[: next_marker.start]
            if (
                next_marker.number != marker.number + 1
                or next_marker.prefix != marker.prefix
                or not _first_alpha_is_lower(prefix)
                or not _TERMINAL_RE.search(prefix)
                or _has_unsafe_reference_token(prefix)
                or reference_entry_score(
                    right.text[
                        next_marker.start : (
                            following[1].start
                            if len(following) > 1
                            else len(right.text)
                        )
                    ]
                )
                < 5
                or max(len(note), len(prefix)) > 1600
            ):
                continue
            fragments = (
                FragmentSpan(left.ref, marker.end, len(left.text)),
                FragmentSpan(right.ref, 0, next_marker.start),
            )
            if any(_span_overlaps(span, used) for span in fragments):
                continue
            edge = ContinuationEdge(
                left.ref,
                right.ref,
                "column",
                "line_hyphen_candidate" if note.rstrip().endswith("-") else "normal",
                0.98,
                ("supplemental-note", "consecutive-reference-numbers"),
            )
            groups.append(ContinuationGroup(edge, fragments))
            used.extend(fragments)
            break
    return groups


def detect_reference_continuation(
    previous: Sequence[FlowSegment],
    following: Sequence[FlowSegment],
    *,
    occupied: Sequence[FragmentSpan] = (),
    allow_formulas: bool = False,
) -> ReferenceContinuationGroup | None:
    """Detect a high-confidence bibliography entry split across two pages.

    This detector is intentionally separate from body-prose continuation.  It
    requires both a consecutive-number signal and bibliography evidence from
    the recombined entry, and fails closed for page-local formula placeholders
    or internal layout tokens.
    """

    if not previous or not following:
        return None
    previous_pages = {segment.ref.page_id for segment in previous}
    following_pages = {segment.ref.page_id for segment in following}
    if len(previous_pages) != 1 or len(following_pages) != 1:
        return None
    previous_page = next(iter(previous_pages))
    following_page = next(iter(following_pages))
    same_page = following_page == previous_page
    if not same_page and following_page != previous_page + 1:
        return None

    tails = [
        candidate
        for segment in previous
        if (candidate := _reference_tail(segment, allow_formulas=allow_formulas))
    ]
    heads = [
        candidate
        for segment in following
        if (candidate := _reference_head(segment, allow_formulas=allow_formulas))
    ]
    # Detectors may isolate a complete continuation prefix into its own block,
    # immediately above the next numbered entry. Keep offsets in the original
    # prefix block while using that adjacent entry only as numbering evidence.
    meaningful = [
        s for s in following if s.region_kind == "plain text" and s.text.strip()
    ]
    for head_segment in meaningful:
        if find_reference_markers(head_segment.text) or not _has_reference_terminal(
            head_segment.text, head_segment.formula_texts
        ):
            continue
        for next_segment in meaningful:
            markers = find_reference_markers(next_segment.text)
            if not markers or next_segment.text[: markers[0].start].strip():
                continue
            # A hanging indent can leave a short, individually detected
            # continuation above the following full-width numbered entry.
            # Use that entry's column only when a complete venue/year suffix
            # and a small positive indent confirm the continuation.
            hanging = (
                head_segment.size
                < head_segment.x0 - next_segment.x0
                <= 2.5 * head_segment.size
                and head_segment.x1 <= next_segment.x1 + head_segment.size
                and (
                    has_vancouver_doi_tail(head_segment.text)
                    or (
                        not same_page
                        and re.search(
                            r"\d+\s*,\s*\d+(?:[-–]\d+)?\s*\((?:19|20)\d{2}\)\.?\s*$",
                            _resolved_reference_text(
                                head_segment.text, head_segment.formula_texts
                            ),
                        )
                    )
                )
            )
            if (
                (
                    not hanging
                    and (
                        _column_index(head_segment) != _column_index(next_segment)
                        or abs(head_segment.x0 - next_segment.x0) > head_segment.size
                    )
                )
                or not -0.2 * head_segment.size
                <= head_segment.y0 - next_segment.y1
                <= 2.5 * head_segment.size
            ):
                continue
            if _has_unsafe_reference_token(
                head_segment.text, allow_formulas=allow_formulas
            ):
                continue
            marker = markers[0]
            heads.append(
                _ReferenceHead(
                    (
                        replace(head_segment, x0=next_segment.x0, x1=next_segment.x1)
                        if hanging
                        else head_segment
                    ),
                    FragmentSpan(head_segment.ref, 0, len(head_segment.text)),
                    marker.number,
                    marker.prefix,
                )
            )
            break
    tails.sort(
        key=lambda item: (
            item.segment.y0,
            0 if _column_index(item.segment) == 1 else 1,
            item.segment.ref.segment_index,
        )
    )
    heads.sort(
        key=lambda item: (
            -item.segment.y1,
            0 if _column_index(item.segment) == 0 else 1,
            item.segment.ref.segment_index,
        )
    )

    for tail in tails:
        left_text = tail.segment.text[tail.span.start : tail.span.end]
        left_score = reference_entry_score(
            _resolved_reference_text(left_text, tail.segment.formula_texts)
        )
        for head in heads:
            if head.prefix != tail.prefix or head.number != tail.number + 1:
                continue
            if not _reference_geometry_is_compatible(
                tail.segment, head.segment, same_page=same_page
            ):
                continue
            if _span_overlaps(tail.span, occupied) or _span_overlaps(
                head.span, occupied
            ):
                continue
            right_text = head.segment.text[head.span.start : head.span.end]
            combined_score = reference_entry_score(
                _resolved_reference_text(left_text, tail.segment.formula_texts)
                + " "
                + _resolved_reference_text(right_text, head.segment.formula_texts)
            )
            if combined_score < 5 or combined_score <= left_score:
                continue
            return ReferenceContinuationGroup(
                reference_number=tail.number,
                reference_prefix=tail.prefix,
                fragments=(tail.span, head.span),
                left_marker_end=tail.marker_end,
                next_marker_start=head.span.end,
            )
    return None


def _sentence_endings(text: str):
    protected = scientific_abbreviation_spans(text) + scientific_reference_spans(text)
    for match in _SENTENCE_END_RE.finditer(text):
        if any(start <= match.start() < end for start, end in protected):
            continue
        # A figure/equation abbreviation belongs to the following number, not
        # the preceding sentence. Splitting at ``Fig.`` strands its panel label
        # outside the jointly translated continuation fragment.
        if (
            match.group() == "."
            and re.search(r"\b(?:Figs?|Eqs?)\.$", text[: match.end()], re.IGNORECASE)
            and re.match(r"\s*[(\[]?\s*[A-Za-z]?\d", text[match.end() :])
        ):
            continue
        yield match


def _tail_span(text: str, maximum_chars: int) -> tuple[int, int] | None:
    matches = list(_sentence_endings(text))
    start = matches[-1].end() if matches else 0
    while start < len(text) and text[start].isspace():
        start += 1
    if start >= len(text) or len(text) - start > maximum_chars:
        return None
    return start, len(text)


def _head_span(text: str, maximum_chars: int) -> tuple[int, int] | None:
    match = next(_sentence_endings(text), None)
    end = match.end() if match else len(text)
    while end < len(text) and text[end] in "\"'\u2019\u201d)]":
        end += 1
    if end <= 0 or end > maximum_chars:
        return None
    return 0, end


def build_continuation_groups(
    edges: Sequence[ContinuationEdge],
    texts: Mapping[SegmentRef, str],
    *,
    occupied: Sequence[FragmentSpan] = (),
    maximum_fragment_chars: int = 1600,
) -> list[ContinuationGroup]:
    """Turn edges into non-overlapping boundary-sentence translation groups.

    If an unusual document makes two boundary sentences overlap inside one layout
    block, the later edge is deliberately skipped.  This is the safe alternative
    to translating the same source span twice.
    """
    used = list(occupied)
    groups: list[ContinuationGroup] = []
    for edge in edges:
        left_text = texts.get(edge.left)
        right_text = texts.get(edge.right)
        if left_text is None or right_text is None:
            continue
        left_range = _tail_span(left_text, maximum_fragment_chars)
        right_range = _head_span(right_text, maximum_fragment_chars)
        if left_range is None or right_range is None:
            continue
        fragments = (
            FragmentSpan(edge.left, *left_range),
            FragmentSpan(edge.right, *right_range),
        )
        if any(
            candidate.ref == existing.ref
            and candidate.start < existing.end
            and existing.start < candidate.end
            for candidate in fragments
            for existing in used
        ):
            continue
        used.extend(fragments)
        groups.append(ContinuationGroup(edge, fragments))
    return groups
