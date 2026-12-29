"""Keep scientific reference units intact while chunking source prose."""

from __future__ import annotations

import re

_FORMULA = r"(?:\{\{v\d+\}\}|\{v\d+\})"
_REFERENCE_IDENTIFIER = (
    rf"(?:{_FORMULA}|"
    r"[A-Za-z]\.\d+(?:\.\d+)*[A-Za-z]?|"
    r"[A-Za-z]?\d+(?:\.\d+)*[A-Za-z]?|(?-i:[IVXLCDM]+))"
    # A split-font suffix and a subfigure letter belong to the same reference.
    rf"(?:{_FORMULA})*(?:\([A-Za-z]\))?"
)
_ABBREVIATED_REFERENCE = re.compile(
    r"\b(?:figs?|eqs?|secs?|refs?|tbls?|рис|табл|ур)\.\s*"
    rf"(?:\[\s*\d+[^\]\r\n]{{0,80}}\]|［\s*\d+[^］\r\n]{{0,80}}］|"
    rf"(?:[（(]\s*)?{_REFERENCE_IDENTIFIER}(?![A-Za-z0-9])(?:[）)])?)",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[.!?;:](?:\s+|$)")
_INTERNAL_TOKEN = re.compile(r"\[\[PDF2ZH_(?:FLOW_\d+|ITALIC_\d+_(?:BEGIN|END))\]\]")
_CONTINUING_ABBREVIATION = re.compile(
    r"\b(?:w\.\s*r\.\s*t\.|i\.\s*e\.|e\.\s*g\.|[ad]\.\s*c\.|viz\.|cf\.|vs\.)"
    r"(?=\s*[,;:]?\s+\S)",
    re.IGNORECASE,
)
_CONTRIBUTOR_INITIALS = re.compile(
    r"(?<![A-Za-z])[A-ZÀ-Þ]\.(?:-?[A-ZÀ-Þ]{1,3}\.){1,3}(?=\s+[a-z])"
)
_PERSON_INITIALS = re.compile(
    r"(?<![A-Za-z])(?:[A-Z]\.(?:-[A-Z]\.)?\s+){1,4}(?=[A-Z][a-z]{2,})"
)
_CONTINUING_STATISTICAL_ABBREVIATION = re.compile(
    r"\b(?:w\.\s*h\.\s*p\.|i\.\s*i\.\s*d\.)"
    rf"(?=\s*,?\s+(?:{_FORMULA}|[a-z]|[A-Z]{{2,}}\s*{_FORMULA}))",
)
_DEFINED_TABLE_ABBREVIATION = re.compile(
    r"\b(?:n\.d\.|n\.a\.)(?=\s*[-–—:=]\s*"
    r"(?:not\s+(?:determined|detected|available|applicable)|no\s+data)\b)",
    re.IGNORECASE,
)
_CONTINUING_CHEMICAL_ABBREVIATION = re.compile(
    r"\b(?:[Aa]q|[Ss]at|[Cc]onc)\."
    # Lower-case reagent names, concentrations and formula tokens provide a
    # dependent operand. A new ordinary sentence such as ``conc. The ...``
    # must retain its stop; a calendar abbreviation such as ``Sat. Next ...``
    # must not be mistaken for saturated solution notation either.
    rf"(?=\s+(?P<operand>(?:[a-z0-9][A-Za-z0-9{{}}_\-]*|{_FORMULA}|"
    rf"(?:[A-Z][a-z]?\d*){{2,}}(?:{_FORMULA})*|"
    rf"[A-Z][a-z]?{_FORMULA})(?![A-Za-z0-9])))"
)
_CATALOG_COMPANY_ABBREVIATION = re.compile(
    r"\b(?:Labs?|Inc|Ltd|Corp|Co)\."
    r"(?=\s+(?P<catalog>\#\s*\d+(?:-\d+)*(?:[A-Za-z])?)(?![A-Za-z0-9]))",
    re.IGNORECASE,
)
_BIBLIOGRAPHIC_PARENTHETICAL = re.compile(
    r"\([^()\r\n]{0,900}\b(?:18|19|20)\d{2}\b[^()\r\n]{0,100}\)"
)
_MULTIPLE_CROSS_REFERENCES = re.compile(
    r"\((?:[^();\r\n]|\([a-zA-Z0-9]{1,5}\)){1,125};"
    r"(?:[^()\r\n]|\([a-zA-Z0-9]{1,5}\)){1,165}\)"
)
_SPACED_ELLIPSIS = re.compile(r"(?<!\.)\.[ \t]+\.[ \t]+\.(?=[ \t]+[a-z])")
_PER_CHANNEL = re.compile(
    r"\b(?:[kmunpμµ]?[WVAJ]|[kMG]?Hz|[kMGT]?b(?:it)?/s)\s*/\s*ch\."
    r"(?=\s+(?:at|with|under|for|during|when|in)\b)"
)
_CITED_AUTHOR = re.compile(
    r"\b[A-Z][A-Za-z'’\-]+,\s*(?:[A-Z]\.\s*){1,4}|\b[A-Z][A-Za-z'’\-]+\s+et\s+al\."
)


def internal_punctuation_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Keep reference groups, ellipses and qualified units within a sentence."""
    groups = (
        tuple(
            m.span()
            for m in _MULTIPLE_CROSS_REFERENCES.finditer(text)
            if len(_ABBREVIATED_REFERENCE.findall(m.group())) >= 2
        )
        if ";" in text
        else ()
    )
    return (
        groups
        + tuple(m.span() for m in _SPACED_ELLIPSIS.finditer(text))
        + tuple(m.span() for m in _PER_CHANNEL.finditer(text))
    )


def scientific_reference_spans(text: str) -> tuple[tuple[int, int], ...]:
    # An inline book/article citation is one contextual unit. Splitting at an
    # author's initials or a semicolon makes a surname/publisher look like an
    # untranslated prose fragment, although those names must be preserved.
    citations = tuple(
        match.span()
        for match in _BIBLIOGRAPHIC_PARENTHETICAL.finditer(text)
        if _CITED_AUTHOR.search(match.group())
    )
    # A semicolon inside "(Fig. 2b; see also Fig. 3a)" must not send
    # an unclosed reference to the placement validator.
    return (
        tuple(match.span() for match in _ABBREVIATED_REFERENCE.finditer(text))
        + citations
        + internal_punctuation_spans(text)
    )


def statistical_abbreviation_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Keep a statistical qualifier attached to prose or an acronym operand."""
    return tuple(
        match.span() for match in _CONTINUING_STATISTICAL_ABBREVIATION.finditer(text)
    )


def scientific_abbreviation_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Dependent prose abbreviations must stay with their following clause.

    Unlike terminal abbreviations such as ``etc.``, these introduce a relation
    or explanation. Internal spacing in PDF extraction must not create a false
    sentence boundary either (``w. r. t.``).
    """
    return (
        tuple(match.span() for match in _CONTINUING_ABBREVIATION.finditer(text))
        + tuple(
            match.span()
            for match in re.finditer(
                r"(?<![A-Za-z])(?:Univ|Dept|Inst)\.(?=\s+[A-ZÀ-Þ][a-zÀ-ÿ])", text
            )
        )
        + statistical_abbreviation_spans(text)
        + chemical_abbreviation_spans(text)
        + catalog_abbreviation_spans(text)
        + tuple(match.span() for match in _DEFINED_TABLE_ABBREVIATION.finditer(text))
        + tuple(match.span() for match in _CONTRIBUTOR_INITIALS.finditer(text))
        + tuple(match.span() for match in _PERSON_INITIALS.finditer(text))
        + tuple(
            match.span("name")
            for match in re.finditer(
                r"\b(?:fabricated|prepared|developed|proposed|reported|shown|demonstrated|built|designed|thesis|paper|work|study|book)\s+by\s+"
                r"(?P<name>(?:[A-Z]\.\s*){1,3}[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'’\-]{2,})",
                text,
            )
        )
    )


def chemical_abbreviation_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Keep an aqueous/saturated/concentrated qualifier with its reagent.

    The lookahead allows adjacent qualifiers (``sat. aq. NaCl``) to overlap,
    so hard chunk boundaries also retain the first following reagent token.
    """
    return tuple(
        (match.start(), match.end("operand"))
        for match in _CONTINUING_CHEMICAL_ABBREVIATION.finditer(text)
    )


def catalog_abbreviation_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Keep a supplier suffix with its explicit following catalog identifier."""
    return tuple(
        (match.start(), match.end("catalog"))
        for match in _CATALOG_COMPANY_ABBREVIATION.finditer(text)
    )


def scientific_sentence_parts(text: str) -> list[str]:
    references = scientific_reference_spans(text) + scientific_abbreviation_spans(text)
    cursor = 0
    parts = []
    for match in _SENTENCE_END.finditer(text):
        if any(start <= match.start() < end for start, end in references):
            continue
        if (
            text[match.start()] == "."
            and re.search(
                r"\b(?:with|by|from|to|and|thank)\s+(?:[A-Z]\.\s*){0,3}[A-Z]$",
                text[: match.start()],
            )
            and re.match(
                r"(?:[A-Z]\.\s*){0,3}[A-ZÀ-Þ][\w’'-]{1,48}(?:,|\.|\s+and\b)",
                text[match.end() :],
            )
        ):
            continue
        parts.append(text[cursor : match.end()])
        cursor = match.end()
    if cursor < len(text):
        parts.append(text[cursor:])
    return parts


def safe_chunk_boundary(
    text: str,
    limit: int,
    formula_atoms: tuple[tuple[int, int, bool], ...],
) -> int:
    """Keep source-reference units and opaque tokens intact at a size boundary.

    A single indivisible unit longer than the limit is returned whole. All other
    chunks fit the limit; no characters or source whitespace are changed.
    """
    spans = [*scientific_reference_spans(text), *scientific_abbreviation_spans(text)]
    spans.extend((start, end) for start, end, _ in formula_atoms)
    spans.extend(match.span() for match in _INTERNAL_TOKEN.finditer(text))
    spans.sort()
    merged = []
    for start, end in spans:
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    for match in reversed(tuple(re.finditer(r"\s+", text[:limit]))):
        cut = match.start()
        if cut > 0 and not any(start < cut < end for start, end in merged):
            return cut
    cut = limit
    for start, end in merged:
        if start < cut < end:
            return start if start > 0 else end
    return cut
