"""Recover wrapped proper names only from unambiguous document-local evidence.

An ASCII hyphen at a line ending is not enough to distinguish a discretionary
hyphen from a real part of a name. Require an unbroken occurrence in an author
list with geometrically attached affiliation numbers and the same preceding
name component. Veto recovery if an unbroken hyphenated spelling also occurs.
Names without that evidence deliberately keep their source text.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Iterable

from pymupdf import TEXT_PRESERVE_IMAGES, TEXTFLAGS_DICT

_LETTER = r"[^\W\d_]"
_HYPHENS = "-\u2010\u2011"
_WORD_EDGE = rf"[\w'’{re.escape(_HYPHENS)}]"
_WORD = re.compile(
    rf"(?<!{_WORD_EDGE}){_LETTER}+(?:[{re.escape(_HYPHENS)}]{_LETTER}+)*"
    rf"(?!{_WORD_EDGE})"
)
_WRAP_LEFT = re.compile(
    rf"(?<!{_WORD_EDGE})(?P<context>{_LETTER}{{2,}})[ \t]+"
    rf"(?P<left>{_LETTER}{{2,}})-$"
)
_WRAP_RIGHT = re.compile(rf"[ \t]*(?P<right>{_LETTER}{{2,}})(?!{_WORD_EDGE}|[{{\[])")
_AFFILIATION = "\x01"
_GRAMMAR_WORDS = frozenset(
    "a an and are as at be been being but by for from has have in into is it its "
    "nor of on or our than that the their them then there these they this those "
    "to was we were which who with without you your".split()
)


def coalesce_source_uri_annotations(links):
    """Combine overlapping duplicate hit areas for one URI on one source row.

    Some publishers emit several nested annotations over a single visible URL
    row. They are geometry evidence for one row, not repeated source words.
    This only normalizes the read-only index; PDF annotation actions are never
    modified, and callers still require exact visible-glyph/URI agreement.
    """
    result = []
    for uri, bounds in links:
        merged = tuple(bounds)
        index = 0
        while index < len(result):
            other_uri, other = result[index]
            if uri != other_uri:
                index += 1
                continue
            height = min(merged[3] - merged[1], other[3] - other[1])
            if (
                height > 0
                and abs(merged[1] - other[1]) <= height * 0.08
                and abs(merged[3] - other[3]) <= height * 0.08
                and min(merged[2], other[2]) > max(merged[0], other[0])
            ):
                merged = (
                    min(merged[0], other[0]),
                    min(merged[1], other[1]),
                    max(merged[2], other[2]),
                    max(merged[3], other[3]),
                )
                result.pop(index)
                index = 0
                continue
            index += 1
        result.append((uri, merged))
    return result


def _touches_combining_mark(value: str, start: int, end: int) -> bool:
    return any(
        unicodedata.category(value[position]).startswith("M")
        for position in (start - 1, end)
        if 0 <= position < len(value)
    )


def _name_components(value: str) -> tuple[str, ...]:
    components = tuple(value.split())
    if not 2 <= len(components) <= 4:
        return ()
    for component in components:
        if component.casefold() in _GRAMMAR_WORDS:
            return ()
        parts = re.split(rf"['’{re.escape(_HYPHENS)}]", component)
        if not all(_proper_component(part) for part in parts):
            return ()
    return components


def _proper_component(value: str) -> bool:
    # This is a spelling safeguard, not a general named-entity recognizer.
    # Keeping lowercase prose out avoids semantic pairs such as re-cover/recover.
    return len(value) >= 2 and value.isalpha() and value[0].isupper()


def _canonical_hyphenated(value: str) -> str:
    return (
        unicodedata.normalize("NFC", value)
        .casefold()
        .translate(str.maketrans({"\u2010": "-", "\u2011": "-"}))
    )


@dataclass(frozen=True, slots=True)
class SourceSpellingIndex:
    contexts: frozenset[tuple[str, str]] = frozenset()
    hyphenated_words: frozenset[str] = frozenset()
    cited_identifiers: frozenset[tuple[str, str]] = frozenset()
    compound_names: frozenset[str] = frozenset()
    binomial_names: frozenset[str] = frozenset()
    book_review: bool = False
    ordinary_words: frozenset[str] = frozenset()

    def clarify_role(self, text: str) -> str:
        """Disambiguate a standalone reviewer credit in a published book review."""
        if self.book_review:
            return re.sub(r"^(\s*)Reviewer(?=\s*:)", r"\1Book reviewer", text)
        return text

    def identifies_quoted_product(self, entry: str) -> bool:
        """A one-word title needs the same citation and a branded spelling."""
        match = re.fullmatch(
            r'\s*\[(\d+)\]\s+[^“”"\n]+[“"]([A-Za-z][A-Za-z0-9]+)[”"]'
            r"\s*\((?:19|20)\d{2}\)[.,\s]*",
            entry,
        )
        return bool(match and (match[1], match[2].casefold()) in self.cited_identifiers)

    @classmethod
    def from_lines(
        cls,
        lines: Iterable[str],
        *,
        affiliation_names: Iterable[str] = (),
        isolated_pairs: Iterable[str] = (),
    ) -> SourceSpellingIndex:
        """Index veto spellings; names need separate byline geometry evidence."""

        contexts = set()
        hyphenated_words = set()
        identifiers = set()
        compounds = set()
        named_taxa = set()
        field_guide_taxa = set()
        recent = ""
        ordinary = set()
        review_heading = book_identifier = reviewer_label = False
        for line in lines:
            line = unicodedata.normalize("NFC", line)
            # A field-guide database entry can use sentence case for the
            # Latin genus. Only recognize a two-word name in a versioned,
            # edited ornithology citation with a publication year.
            recent = (recent + " " + line.strip())[-520:]
            if re.search(r"ornithology;\s*(?:19|20)\d\d", recent, re.I):
                for hit in re.finditer(
                    r"\.\s+[A-Z][a-zA-Z'-]+(?:\s+[a-zA-Z'-]+){1,5}\s+"
                    r"\(([A-Za-z][a-z]{3,24} [a-z]{3,24})\),\s+version\s+\d+\.\d+\.\s+"
                    r"In:\s+[^;\d]{1,52}\beditor\.\s+[^;]{3,162}\bornithology;\s*(?:19|20)\d\d",
                    recent,
                    re.I,
                ):
                    if not _GRAMMAR_WORDS.intersection(hit[1].lower().split()):
                        field_guide_taxa.add(hit[1])
            ordinary.update(re.findall(r"\b[a-z]{5,32}\b", line))
            if re.search(r"\bBook Reviews?\b", line) and len(line) <= 110:
                review_heading = True
            if re.search(r"\bISBN(?:-1[03])?[: ]+[\d-]{9,20}", line):
                book_identifier = True
            if re.match(r"^\s*Reviewer\s*:", line):
                reviewer_label = True
            # A capitalized two-word phrase alone is no evidence of a taxon.
            # Also require a botanical authority or a new-species designation
            # and independent typographic evidence in this same document.
            for pair in re.finditer(
                r"\b([A-Z][a-z]{3,} [a-z]{3,})\s+(?:L\.|Linn\.|sp\. nov\.)(?!\w)",
                line,
            ):
                if not _GRAMMAR_WORDS.intersection(pair[1].lower().split()):
                    named_taxa.add(pair[1])
            for mention in re.finditer(
                r"\b([A-Za-z][A-Za-z0-9]{3,})\s*\[(\d+)\]", line
            ):
                name = mention[1]
                if not name.isupper() and any(char.isupper() for char in name[1:]):
                    identifiers.add((mention[2], name.casefold()))
            for word in _WORD.finditer(line):
                value = word.group()
                if not _touches_combining_mark(line, word.start(), word.end()) and any(
                    hyphen in value for hyphen in _HYPHENS
                ):
                    hyphenated_words.add(_canonical_hyphenated(value))
                    parts = re.split(f"[{_HYPHENS}]", value)
                    if 3 <= len(parts) <= 5 and all(
                        _proper_component(component) for component in parts
                    ):
                        compounds.add(value)
        for name in affiliation_names:
            components = _name_components(unicodedata.normalize("NFC", name))
            for previous, value in zip(components, components[1:]):
                if _proper_component(previous) and _proper_component(value):
                    contexts.add((previous.casefold(), value.casefold()))
        return cls(
            frozenset(contexts),
            frozenset(hyphenated_words),
            frozenset(identifiers),
            frozenset(compounds),
            frozenset(
                pair
                for pair, count in Counter(isolated_pairs).items()
                if count >= 2 and pair in named_taxa
            )
            | field_guide_taxa,
            review_heading and book_identifier and reviewer_label,
            frozenset(ordinary),
        )


def _document_blocks(document, isolated_pairs: list[str]) -> Iterable[tuple[str, ...]]:
    for page in document:
        # The index needs text only; decoding embedded images here can add a
        # substantial memory and time cost when indexing scanned documents.
        flags = TEXTFLAGS_DICT & ~TEXT_PRESERVE_IMAGES
        for block in page.get_text("dict", flags=flags).get("blocks", ()):
            block_lines = []
            for line in block.get("lines", ()):
                if line.get("wmode", 0) or tuple(line.get("dir", (1, 0))) != (1, 0):
                    # Unsupported orientations can still veto a spelling, but
                    # must not contribute inferred author-list geometry.
                    block_lines.append(
                        "\x00".join(
                            span.get("text", "") for span in line.get("spans", ())
                        )
                    )
                    continue
                pieces = []
                previous = None
                spans = line.get("spans", ())
                for span in spans:
                    value = span.get("text", "")
                    if (
                        len(spans) > 1
                        and re.fullmatch(r"[A-Z][a-z]{3,} [a-z]{3,}", value.strip())
                        and any(s.get("font") != span.get("font") for s in spans)
                    ):
                        isolated_pairs.append(value.strip())
                    # Superscript affiliations end a word, but do not turn an
                    # ordinary identifier such as TANCREDI1 into spelling proof.
                    if span.get("flags", 0) & 1 and value.strip().isdigit():
                        attached = (
                            previous is not None
                            and span["size"] <= 0.85 * previous["size"]
                            and 0.15 * previous["size"]
                            <= previous["origin"][1] - span["origin"][1]
                            <= 0.8 * previous["size"]
                            and -0.3 * previous["size"]
                            <= span["bbox"][0] - previous["bbox"][2]
                            <= 0.8 * previous["size"]
                        )
                        pieces.append(_AFFILIATION if attached else "\x00")
                        previous = None
                        continue
                    if previous is not None:
                        size = min(previous["size"], span["size"])
                        gap = span["bbox"][0] - previous["bbox"][2]
                        baseline = abs(span["origin"][1] - previous["origin"][1])
                        if gap > 1.2 * size or baseline > 0.25 * size:
                            pieces.append("\x00")
                        elif gap > 0.2 * size:
                            pieces.append(" ")
                    pieces.append(value)
                    previous = span
                block_lines.append("".join(pieces))
            yield tuple(block_lines)


def _affiliation_names(line: str) -> tuple[str, ...]:
    """Accept independent comma-separated bylines ending in attached numbers.

    A sentence ending in a superscript citation is not a byline. Require every
    nonempty segment on the line to have name structure, and collect evidence
    only for the name immediately before an attached affiliation number.
    """

    line = unicodedata.normalize("NFC", line)
    if _AFFILIATION not in line or "\x00" in line:
        return ()
    if line.rsplit(_AFFILIATION, 1)[1].strip(" ,\t"):
        return ()
    for segment in line.replace(_AFFILIATION, ",").split(","):
        if segment.strip() and not _name_components(segment):
            return ()
    return tuple(
        prefix.rsplit(",", 1)[-1].strip()
        for prefix in line.split(_AFFILIATION)[:-1]
        if _name_components(prefix.rsplit(",", 1)[-1])
    )


def collect_source_spelling(document) -> SourceSpellingIndex:
    """Read the unchanged source PDF before page streams are replaced."""

    lines = []
    names = []
    isolated_pairs = []
    for block in _document_blocks(document, isolated_pairs):
        lines.extend(block)
        byline_rows = [(line, _affiliation_names(line)) for line in block]
        candidates = [name for _, row_names in byline_rows for name in row_names]
        # Repeated name/affiliation structure and list punctuation distinguish
        # author lists from isolated titles or sentences with footnote numbers.
        # Evidence must be local to one text block, never pooled across pages
        # or unrelated headings. Single-author bylines remain unchanged.
        if len({name.casefold() for name in candidates}) < 2:
            continue
        if not any("," in line and row_names for line, row_names in byline_rows):
            continue
        names.extend(candidates)
    return SourceSpellingIndex.from_lines(
        lines, affiliation_names=names, isolated_pairs=isolated_pairs
    )


def _restore_compound_names(text, offsets, compounds):
    """Resolve a collapsed eponym only at a proved discretionary line break."""

    def fold(value):
        return re.sub(f"[{_HYPHENS} ]", "", value.casefold()).translate(
            str.maketrans({"ä": "ae", "ü": "ue", "ö": "oe"})
        )

    for pos in sorted(set(offsets), reverse=True):
        if pos <= 0 or text[pos - 1 : pos] != "-":
            continue
        before = re.search(r"(?<![\w-])[A-ZÀ-Þ][a-zà-öø-ÿ]{7,}-$", text[:pos])
        after = re.match(
            r"[ \t]*[a-zà-öø-ÿ]{2,}(?=\s+(?i:interferometry|interference|"
            r"transitions?|models?|theorems?|inequalit(?:y|ies))\b)",
            text[pos:],
        )
        if not before or not after:
            continue
        left, right = before.start(), pos + after.end()
        key = fold(text[left:right])
        matches = [word for word in compounds if fold(word) == key]
        if len(matches) != 1:
            continue
        actual = matches[0]
        text = text[:left] + actual + text[right:]
        delta = len(actual) - (right - left)
        offsets = tuple(
            n + (delta if n >= right else 0) for n in offsets if not left < n < right
        )
    return text, offsets


def normalize_source_wraps(
    text: str,
    break_offsets: Iterable[int],
    index: SourceSpellingIndex | None,
) -> tuple[str, tuple[int, ...]]:
    """Remove only evidenced name hyphens at known source line boundaries.

    Call immediately after character reconstruction, before any transformation
    that changes string offsets.  Formula/style tokens remain opaque, same-line
    hyphens are untouched, and all offsets are shifted with their source text.
    """

    offsets = tuple(break_offsets)
    if index is not None and offsets and index.compound_names:
        text, offsets = _restore_compound_names(text, offsets, index.compound_names)
    if index is None or not index.contexts:
        return text, offsets
    removals = []
    for offset in sorted(set(offsets)):
        if not 0 < offset < len(text) or text[offset - 1] != "-":
            continue
        left = _WRAP_LEFT.search(text[:offset])
        right = _WRAP_RIGHT.match(text[offset:])
        if left is None or right is None:
            continue
        if _touches_combining_mark(text, left.start(), offset) or (
            _touches_combining_mark(
                text, offset + right.start("right"), offset + right.end("right")
            )
        ):
            continue
        context = left.group("context")
        prefix = left.group("left")
        suffix = right.group("right")
        if not _proper_component(context) or not _proper_component(prefix):
            continue
        # A second capitalized component is more likely a true compound surname.
        if not suffix.islower():
            continue
        combined = (prefix + suffix).casefold()
        if (context.casefold(), combined) not in index.contexts:
            continue
        if f"{prefix}-{suffix}".casefold() in index.hyphenated_words:
            continue
        removals.append((offset - 1, offset + right.start("right")))
    if not removals:
        return text, offsets
    result = text
    for start, end in reversed(removals):
        result = result[:start] + result[end:]
    shifted = tuple(
        offset - sum(max(0, min(offset, end) - start) for start, end in removals)
        for offset in offsets
    )
    return result, shifted
