import concurrent.futures
from contextvars import copy_context
from copy import copy
import logging
import math
import re
import unicodedata
from asyncio import CancelledError
from builtins import id as object_id
from dataclasses import dataclass
from itertools import chain
from enum import Enum
from string import Template
from typing import Callable, Dict

import numpy as np
from pdfminer.converter import PDFConverter
from pdfminer.layout import LTChar, LTFigure, LTImage, LTLine, LTPage
from pdfminer.pdffont import PDFCIDFont, PDFUnicodeNotDefined
from pdfminer.pdfinterp import PDFGraphicState, PDFResourceManager
from pdfminer.utils import Matrix, apply_matrix_pt, mult_matrix
from pymupdf import Font
from tenacity import retry, retry_if_exception, wait_fixed, stop_after_attempt

from pdf2zh.openai_access import OpenAIServiceError
from pdf2zh.text_spacing import add_cjk_latin_spacing
from pdf2zh.toc_layout import detect_toc_layout, toc_leader_op
from pdf2zh.code_blocks import code_block_chars
from pdf2zh.identity_layout import (
    benchmark_identifiers,
    regression_term_cells,
    author_byline_chars,
    instrument_model_cells,
    is_metric_table_caption,
    scientific_name_cells,
    site_name_cells,
    orcid_list_chars,
    table_author_cells,
    table_api_cells,
)
from pdf2zh.codex_errors import CodexPermanentError, CodexTranslationValidationError
from pdf2zh.display_math import detect_display_math
from pdf2zh.layered_equations import (
    assemble_layered_definitions,
    assemble_inline_integrals,
    attach_leading_math_accents,
    interleaved_math_ids,
    interleaved_reading_order,
    attach_vector_state_bars,
    attach_bitmap_overlines,
    assemble_indexed_expressions,
    assemble_split_roots,
    attach_variable_accents,
)
from pdf2zh.formula_prose import definition_rows, image_adjacent_prose, image_clusters
from pdf2zh.source_spelling import normalize_source_wraps
from pdf2zh.inline_images import (
    inline_stencil_slots,
    register_stencil,
    resolve_stencils,
    stencil_ops,
)
from pdf2zh.source_font import publisher_ligature
from pdf2zh.translation_quality import (
    chemical_formula_elements,
    measured_quantity_matches,
    normalize_scientific_reflow,
    align_square_lattice_terms,
    align_wrapped_comparisons,
)
from pdf2zh.line_breaking import (
    CJK_PROHIBITED_LINE_END,
    CJK_PROHIBITED_LINE_START,
    LineBreakUnit,
    iter_line_break_units,
    keep_measurements_together,
    iter_protected_literals,
    normalize_protected_literals,
)
from pdf2zh.scanned_pdf import (
    english_scan_sections_to_preserve,
    horizontal_fit_scale,
    is_hidden_ocr,
    protect_noisy_math,
    protect_scan_formulas,
    recover_scan_gap_fragments,
    recover_scan_word_edges,
    scan_line_mask_ops,
    scan_prose_sizes,
    scan_text_bounds,
)
from pdf2zh.journal_references import (
    align_reviewed_work,
    hanging_work_title,
    labelled_editor_volume,
    is_subscript_venue,
    proceedings_records,
    proceedings_fragment,
    quoted_catalogue_records,
    styled_publication_records,
)
from pdf2zh.translator import (
    AnythingLLMTranslator,
    ArgosTranslator,
    AzureOpenAITranslator,
    AzureTranslator,
    BaseTranslator,
    BingTranslator,
    CodexTranslator,
    DeepLTranslator,
    DeepLXTranslator,
    DeepseekTranslator,
    DifyTranslator,
    GeminiTranslator,
    GoogleTranslator,
    GrokTranslator,
    GroqTranslator,
    ModelScopeTranslator,
    OllamaTranslator,
    OpenAIlikedTranslator,
    OpenAITranslator,
    QwenMtTranslator,
    SiliconTranslator,
    TencentTranslator,
    TranslationAbortedError,
    XinferenceTranslator,
    ZhipuTranslator,
)
from pdf2zh.translation_policy import (
    ROLE_AFFILIATION,
    ROLE_PRESERVE,
    ROLE_REFERENCE,
    ROLE_TRANSLATE,
    RUNNING_HEADER_REGION_KIND,
    DocumentTranslationPolicy,
    SourceSegment,
    SegmentPart,
    SegmentPlan,
    formula_cache_signature,
    find_reference_markers,
    is_running_header_segment,
    looks_like_affiliation,
    looks_like_reference_author_block,
    looks_like_reference_title_prefix,
    reference_entry_score,
    restore_affiliation_breaks,
    split_numbered_reference_region,
)
from pdf2zh.reading_flow import (
    ContinuationGroup,
    FlowSegment,
    FragmentSpan,
    ReferenceContinuationGroup,
    SegmentRef,
    build_continuation_groups,
    detect_colon_title_continuation,
    detect_cross_page_edge,
    detect_page_edges,
    detect_reference_continuation,
    detect_reference_note_continuations,
)

log = logging.getLogger(__name__)


def _retryable_translation_error(error: BaseException) -> bool:
    return isinstance(error, Exception) and not isinstance(
        error,
        (
            CodexPermanentError,
            CodexTranslationValidationError,
            TranslationAbortedError,
            OpenAIServiceError,
        ),
    )


def _supports_scientific_translation(translator: BaseTranslator) -> bool:
    """Use backend capabilities, retaining compatibility with older Codex adapters."""
    return bool(
        getattr(
            translator,
            "scientific_translation",
            getattr(translator, "name", "") == "codex",
        )
    )


ITALIC_TAG_PREFIX = "[[PDF2ZH_ITALIC_"
ITALIC_TAG_RE = re.compile(r"\[\[PDF2ZH_ITALIC_(\d+)_(BEGIN|END)\]\]")
ITALIC_SHEAR = math.tan(math.radians(12.0))
_FORMULA_MARKER_RE = re.compile(r"\{\s*v([\d\s]+)\s*\}", re.IGNORECASE)
FLOW_TOKEN_PREFIX = "[[PDF2ZH_FLOW_"
FLOW_TOKEN_RE = re.compile(r"\[\[PDF2ZH_FLOW_(\d+)\]\]")
_MAX_READONLY_FORMULA_GLYPHS = 24
_MAX_READONLY_FORMULA_CODEPOINTS = 48
_FORCED_STYLED_PROSE_ATTR = "_pdf2zh_forced_styled_prose"
_PROSE_ITALIC_FONT_RE = re.compile(
    r"(?:italic|oblique|slanted|ital$|^CM(?:TI|SL|ITT)\d)",
    re.IGNORECASE,
)
_PROSE_BOLD_FONT_RE = re.compile(r"(?:bold|demi|semibold)", re.IGNORECASE)
_CM_PROSE_STYLE_RE = re.compile(r"^CM(?:TI|SL|SSBX)\d")
_MATH_FONT_RE = re.compile(
    r"(?:^CM(?:I(?!TT)|MI|SY|EX)|RMTMI|MTSY|MTEX|Math|Symbol|Sym$|TeX(?!t|[ -]?Gyre)|Euler|"
    r"AdvP[0-9A-Fa-f]+|AdvPSMP\d+|^AdvMacMthSyN$|^AdvTTcd7bcd39$)",
    re.IGNORECASE,
)
_MATH_WORDS = {
    "arg",
    "argmin",
    "argmax",
    "arccos",
    "arcsin",
    "arctan",
    "atan2",
    "cot",
    "coth",
    "csc",
    "sec",
    "sech",
    "dist",
    "sign",
    "supp",
    "prox",
    "proj",
    "cos",
    "cosh",
    "det",
    "diag",
    "dim",
    "exp",
    "gcd",
    "inf",
    "ker",
    "lim",
    "ln",
    "log",
    "max",
    "min",
    "mod",
    "rank",
    "re",
    "im",
    "sgn",
    "sin",
    "sinh",
    "sup",
    "tan",
    "tanh",
    "tr",
}
_NON_TRANSLATABLE_ITALIC_PHRASES = {
    "etal",
    "eg",
    "ie",
    "ibid",
}
_PROTECTED_ITALIC_MEMBERSHIP_RE = re.compile(
    r"(?:(?:graduate)?student|associate|senior|life|fellow)?memberieee|"
    r"ieee(?:fellow|member)",
    re.IGNORECASE,
)
_STRUCTURAL_ITALIC_LABEL_RE = re.compile(
    r"^(?:abstract|index\s*terms?)\b",
    re.IGNORECASE,
)
_SUBSECTION_ITALIC_LABEL_RE = re.compile(
    r"^(?:(?:[A-Z]|\d+(?:\.\d+){0,4})\.\s*[A-Z][A-Za-z-]*"
    r"(?:\s+[A-Za-z][A-Za-z-]*){0,15}|"
    r"\d+(?:\.\d+){1,4}\.\s*(?=[^=<>]{0,180}[a-z]{3})"
    r"[A-Z][A-Za-z0-9&,()/'’‐‑– \-]{3,180}|"
    r"(?P<method>(?i:Determination\s+of\s+(?:logD|pKa|aqueous\s+solubility|"
    r"metabolic\s+stability\s+in\s+liver\s+microsomes|"
    r"compound\s+activity\s+on\s+hERG|"
    r"CYPs\s+Inhibition\s+using\s+Human\s+Recombinant\s+Cytochrome\s+P450s)|"
    r"Automated\s+Method\s+for\s+Cytochrome\s+P450\s+Reaction\s+Phenotyping\s+"
    r"Using\s+Six\s+Isoforms\s+of\s+Human\s+Recombinant\s+Enzymes|"
    r"Automated\s+TDI\s+assay\s+in\s+Human\s+Liver\s+Microsomes\s+with\s+LC-MS\s+analysis)))$"
)
_RUNIN_ITALIC_HEADING_RE = re.compile(
    r"^(?:\d+\)\s*)?[A-Z][A-Za-z-]*" r"(?:\s+[A-Za-z][A-Za-z-]*){1,16}:$"
)
_RUNIN_CONNECTOR_RE = re.compile(r"^(?:Both|Finally|For|In|Table|The|We),?$")
_PARENTHETICAL_ITALIC_CONNECTOR_RE = re.compile(
    r"^[\(\[（［]\s*(?:and|or|versus|vs\.?)\s*$",
    re.IGNORECASE,
)
_QUOTED_ITALIC_PROSE_RE = re.compile(
    r"^[“\"][A-Za-z][A-Za-z'-]*[”\"]" r"(?:\s+[A-Za-z][A-Za-z'-]*){1,5}$"
)


def _is_structural_styled_text(text: str) -> bool:
    return bool(
        _STRUCTURAL_ITALIC_LABEL_RE.match(text)
        or _SUBSECTION_ITALIC_LABEL_RE.fullmatch(text)
        or _RUNIN_ITALIC_HEADING_RE.fullmatch(text)
    )


def _split_trailing_prose_openers(
    chars: list[LTChar],
) -> tuple[list[LTChar], str]:
    """Detach unmatched opening punctuation from a formula before prose.

    Math fonts often contain the opening parenthesis of a following explanatory
    phrase. Keeping it inside an opaque formula placeholder prevents Chinese
    word order from moving that parenthesis to the translated phrase boundary.
    Only unmatched opening marks at the very end are detached; balanced formula
    parentheses and all closing marks remain untouched.
    """
    pairs = {"(": ")", "[": "]", "（": "）", "［": "］"}
    joined = "".join(char.get_text() for char in chars)
    parenthetical = re.search(
        r"([\(\[（［])(see|cf|where|with|for|agreeing)$",
        joined,
        re.IGNORECASE,
    )
    if parenthetical is not None and all(len(char.get_text()) == 1 for char in chars):
        opener = parenthetical.group(1)
        if joined.count(opener) > joined.count(pairs[opener]):
            split_at = parenthetical.start()
            return chars[:split_at], joined[split_at:]
    split_at = len(chars)
    while split_at:
        marker = chars[split_at - 1].get_text()
        if marker not in pairs:
            break
        candidate = "".join(char.get_text() for char in chars[:split_at])
        if candidate.count(marker) <= candidate.count(pairs[marker]):
            break
        split_at -= 1
    if split_at == len(chars):
        return chars, ""
    return (
        chars[:split_at],
        "".join(char.get_text() for char in chars[split_at:]),
    )


def _release_chemical_direction_qualifiers(
    texts: list[str],
    formulas: list[list[LTChar]],
    formula_paragraphs: list[int],
    paragraph_text_chars: list[list[LTChar]],
) -> None:
    """Return a chemical formula's spaced ``(upper left, ...)`` to prose.

    The generic bracket continuation can swallow the first ordinary word after
    a chemical subscript.  Release only a known positional phrase proven by the
    surrounding paragraph, a subscripted chemical-shaped prefix, and a visible
    word-space before its ordinary-font parenthesis.  Mathematical function
    arguments, adjacent parentheses and protected diagram labels stay opaque.
    """
    pattern = re.compile(
        r"^(?P<formula>\d*(?:[A-Z][a-z]?\d*){2,})"
        r"(?P<suffix>\((?:upper|lower|top|bottom))$"
    )
    for index, chars in enumerate(formulas):
        match = pattern.fullmatch("".join(char.get_text() for char in chars))
        if match is None or any(len(char.get_text()) != 1 for char in chars):
            continue
        paragraph_id = formula_paragraphs[index]
        marker = f"{{v{index}}}"
        source = texts[paragraph_id]
        if source.count(marker) != 1:
            continue
        marker_end = source.index(marker) + len(marker)
        following = re.sub(
            r"\{v(\d+)\}",
            lambda item: (
                "".join(char.get_text() for char in formulas[int(item.group(1))])
                if int(item.group(1)) < len(formulas)
                else item.group(0)
            ),
            source[marker_end:],
        )
        if re.match(r"\s+(?:left|right)\b[^()\r\n]{0,160}\)", following) is None:
            continue
        split_at = match.start("suffix")
        prefix, suffix = chars[:split_at], chars[split_at:]
        em = float(suffix[0].size)
        if em <= 0 or not any(float(char.size) < em * 0.8 for char in prefix):
            continue
        if any(
            getattr(char, "_pdf2zh_layout_class", None) == 0
            or _is_non_horizontal_text_matrix(char.matrix)
            for char in chars
        ):
            continue
        if any(
            _MATH_FONT_RE.search(_formula_font_name(char))
            or _PROSE_ITALIC_FONT_RE.search(_formula_font_name(char))
            or abs(float(char.size) - em) > em * 0.1
            for char in suffix
        ):
            continue
        baseline_chars = [char for char in prefix if float(char.size) >= em * 0.9]
        if not baseline_chars:
            continue
        baseline = float(np.median([_char_baseline(char) for char in baseline_chars]))
        if any(abs(_char_baseline(char) - baseline) > em * 0.15 for char in suffix):
            continue
        gap = float(suffix[0].x0) - max(float(char.x1) for char in prefix)
        if not em * 0.12 < gap <= em * 0.5:
            continue
        formulas[index] = prefix
        texts[paragraph_id] = source.replace(
            marker, marker + " " + match.group("suffix"), 1
        )
        paragraph_text_chars[paragraph_id].extend(suffix)


def _release_private_punctuation_articles(
    texts, formulas, owners, paragraphs, text_chars
):
    """Keep an unknown punctuation glyph but release a following prose article."""
    for index, chars in enumerate(formulas):
        if any(len(char.get_text()) != 1 for char in chars):
            continue
        match = re.search(r"(?:An|an|A|a)$", "".join(c.get_text() for c in chars))
        if match is None or match.start() == 0:
            continue
        prefix, article = chars[: match.start()], chars[match.start() :]
        if not all(unicodedata.category(c.get_text()) == "Co" for c in prefix):
            continue
        pid = owners[index]
        if paragraphs[pid].region_kind not in {
            "plain text",
            "title",
            "figure_caption",
            "table_caption",
        }:
            continue
        marker = f"{{v{index}}}"
        if texts[pid].count(marker) != 1:
            continue
        _, following = texts[pid].split(marker)
        if re.match(r"\s+[a-z]{3,}\b", following) is None:
            continue
        em = max(float(c.size) for c in article)
        if em <= 0 or any(
            getattr(c, "_pdf2zh_layout_class", None) == 0
            or _is_non_horizontal_text_matrix(c.matrix)
            or abs(_char_baseline(c) - _char_baseline(prefix[-1])) > 0.15 * em
            for c in chars
        ):
            continue
        if any(
            not _is_non_math_text_font(c.fontname)
            or _is_prose_italic_font(c.fontname)
            or abs(float(c.size) - em) > 0.1 * em
            for c in article
        ):
            continue
        formulas[index] = prefix
        texts[pid] = texts[pid].replace(marker, marker + " " + match[0], 1)
        text_chars[pid].extend(article)


def _release_parenthetical_prose_articles(
    texts: list[str],
    formulas: list[list[LTChar]],
    formula_paragraphs: list[int],
    paragraph_text_chars: list[list[LTChar]],
) -> None:
    """Release a spaced ordinary-font ``(a relative offset ...)`` explanation.

    A single-letter article can follow a symbol so closely that it enters the
    formula atom. Require the complete descriptive noun-phrase framing in the
    surrounding prose, ordinary glyphs, an unmatched opener, and a word gap.
    Function arguments, italic variables, and phrases such as ``a relative to``
    remain protected.
    """
    phrase = re.compile(
        r"\s+(?:(?:proxy|measure|estimate|indicator)\s+(?:of|for)\s+|"
        r"(?:relative|absolute|small|large|positive|negative|constant|"
        r"uniform|random|finite|infinitesimal|additional|effective|average)"
        r"\s+[a-z]{3,}\b)[^()\r\n=+<>]{0,180}\)"
    )
    for index, chars in enumerate(formulas):
        joined = "".join(char.get_text() for char in chars)
        match = re.search(r"\(an?$", joined)
        if (
            match is None
            or match.start() == 0
            or joined.count("(") <= joined.count(")")
            or any(len(char.get_text()) != 1 for char in chars)
        ):
            continue
        paragraph_id = formula_paragraphs[index]
        source = texts[paragraph_id]
        marker = f"{{v{index}}}"
        if source.count(marker) != 1:
            continue
        following = source[source.index(marker) + len(marker) :]
        expanded_following = _FORMULA_MARKER_RE.sub(
            lambda m: (
                "".join(ch.get_text() for ch in formulas[int(m[1])])
                if int(m[1]) < len(formulas)
                else m[0]
            ),
            following,
        )
        if phrase.match(expanded_following) is None:
            continue
        prefix, suffix = chars[: match.start()], chars[match.start() :]
        em = float(suffix[0].size)
        if em <= 0 or any(
            getattr(char, "_pdf2zh_layout_class", None) == 0
            or _is_non_horizontal_text_matrix(char.matrix)
            for char in chars
        ):
            continue
        if any(
            not _is_non_math_text_font(char.fontname)
            or _PROSE_ITALIC_FONT_RE.search(_formula_font_name(char))
            or abs(float(char.size) - em) > em * 0.1
            for char in suffix
        ):
            continue
        if any(
            abs(
                _char_baseline(char)
                - _char_baseline(max(prefix, key=lambda ch: ch.size))
            )
            > em * 0.15
            for char in suffix
        ):
            continue
        gap = float(suffix[0].x0) - max(float(char.x1) for char in prefix)
        if not em * 0.12 < gap <= em * 0.8:
            continue
        formulas[index] = prefix
        texts[paragraph_id] = source.replace(marker, marker + " " + match.group(), 1)
        paragraph_text_chars[paragraph_id].extend(suffix)


_PROSE_SENTENCE_PUNCTUATION = frozenset(".,;:!?，。；：！？")


def _release_formula_prose_suffixes(texts, formulas, owners, paragraphs, text_chars):
    """Keep axis labels and explicit parenthetical cross-references in prose."""
    for index, chars in enumerate(formulas):
        pid = owners[index]
        if paragraphs[pid].region_kind not in _INLINE_SCRIPT_REGION_KINDS:
            continue
        if any(len(ch.get_text()) != 1 for ch in chars):
            continue
        value = "".join(ch.get_text() for ch in chars)
        marker = f"{{v{index}}}"
        if texts[pid].count(marker) != 1:
            continue
        before, after = texts[pid].split(marker)
        # A legacy symbol font may print both Greek variables and prose
        # delimiters. Recover a grammatical word only when its glyphs are
        # in a text face and the following words prove its function.
        if (
            paragraphs[pid].region_kind == "figure_caption"
            and re.match(r"^\):\([a-z]\)", value)
            and re.search(r"\([A-Za-z]+,\s*(?:[a-z]+\s+){0,2}[a-z]+$", before)
            and _font_name(chars[0].fontname)
            in {"Universal-GreekwithMathPi", "MathematicalPi-Three"}
            and all(not _is_non_horizontal_text_matrix(c.matrix) for c in chars[:3])
        ):
            # The colour key ends in the same font run that begins
            # the series of panel values. Give the prose its own close.
            formulas[index] = chars[2:]
            text_chars[pid].extend(chars[:2])
            texts[pid] = before + "): " + marker + after
            paragraphs[pid].break_offsets = [
                n + 3 if n >= len(before) + len(marker) else n
                for n in paragraphs[pid].break_offsets
            ]
            continue
        suffix = None
        if (
            re.fullmatch(r"[Α-Ωα-ωϵϕ]as", value)
            and re.match(r"\s+a\s+function\s+of\b", after, re.I)
            and all(_is_non_math_text_font(c.fontname) for c in chars[-2:])
        ):
            suffix = (1, " as")
        elif (
            value.endswith("(or")
            and len(chars) > 3
            and value.count("(") == value.count(")") + 1
            and re.match(r"\s+the\s+[-a-z]{3,}(?:\s+[-a-z]{3,}\b|\))", after, re.I)
            and all(_is_non_math_text_font(c.fontname) for c in chars[-2:])
        ):
            suffix = (len(chars) - 3, " (or")
        elif (
            re.fullmatch(r"[|∣][0-9]{1,4}[⟩〉]\)during", value)
            and re.search(r"\((?:or|i\.e\.,?) [^()]{2,94}\bstate\s+$", before, re.I)
            and re.match(r"\s+(?:the|an?)\s+", after)
            and all(_is_non_math_text_font(c.fontname) for c in chars[-6:])
        ):
            suffix = (len(chars) - 7, ") during")
        elif (
            value in {"(Sec.", "(Fig.", "(Eq."}
            and re.match(
                r"\s+(?:[IVX]{1,6}|\d{1,3})(?:\s*[A-Z])?(?:\{v\d+\}|\))", after
            )
            and all(_is_non_math_text_font(c.fontname) for c in chars[1:])
        ):
            suffix = (0, value)
        if (
            suffix is not None
            and all(not _is_non_horizontal_text_matrix(c.matrix) for c in chars)
            and max(c.size for c in chars[-2:])
            <= 1.15 * getattr(paragraphs[pid], "size", chars[-1].size)
        ):
            keep, literal = suffix
            text_chars[pid].extend(chars[keep:])
            if keep:
                formulas[index] = chars[:keep]
            replacement = (marker if keep else "") + literal
            texts[pid] = before + replacement + after
            paragraphs[pid].break_offsets = [
                (
                    n + len(replacement) - len(marker)
                    if n >= len(before) + len(marker)
                    else n
                )
                for n in paragraphs[pid].break_offsets
            ]
            continue
        if (
            len(chars) > 3
            and value.endswith("(we")
            and value.count("(") == value.count(")") + 1
            and re.match(r"\s+(?:choose|use|take|set|assume|apply)\s+", after)
            and all(_is_non_math_text_font(c.fontname) for c in chars[-2:])
        ):
            formulas[index] = chars[:-3]
            text_chars[pid].extend(chars[-3:])
            texts[pid] = before + marker + " (we" + after
            paragraphs[pid].break_offsets = [
                n + 4 if n >= len(before) + len(marker) else n
                for n in paragraphs[pid].break_offsets
            ]
            continue
        if (
            value in {"ZZ-", "XX-", "YY-"}
            and re.search(r"\bgates?\b|\bcz\b", before[-110:], re.I)
            and re.match(r"free\s+(?:iswap|swap|cz|cnot)\s+gates?\b", after, re.I)
            and all(not _is_non_horizontal_text_matrix(c.matrix) for c in chars)
            and max(ch.size for ch in chars) <= 1.15 * min(ch.size for ch in chars)
        ):
            # This is a modifier of a gate name. Hiding the hyphen in a
            # formula makes "free" look unrelated to the interaction.
            texts[pid] = before + value + after
            delta = len(value) - len(marker)
            paragraphs[pid].break_offsets = [
                n + delta if n >= len(before) + len(marker) else n
                for n in paragraphs[pid].break_offsets
            ]
            text_chars[pid].extend(chars)
            continue
        # A short comparison opener may be part of the preceding symbol
        # run. Require the matching second "as" and a prose ending.
        if (
            len(chars) > 3
            and value.endswith("(as")
            and value.count("(") == value.count(")") + 1
        ):
            note = re.match(
                r"\s+[a-z]+(?:\s+[a-z]+){0,2}\s+as\s+possible(?P<end>\)|\{v(\d+)\})",
                after,
            )
            if not note or not all(
                _is_non_math_text_font(c.fontname)
                and not _is_non_horizontal_text_matrix(c.matrix)
                for c in chars[-3:]
            ):
                continue
            if note[2]:
                last = int(note[2])
                if (
                    last >= len(formulas)
                    or owners[last] != pid
                    or len(formulas[last]) != 1
                    or formulas[last][0].get_text() != ")"
                    or formulas[last][0].fontname != chars[-3].fontname
                ):
                    continue
                after = after[: note.start("end")] + ")" + after[note.end() :]
                text_chars[pid].extend(formulas[last])
            formulas[index] = chars[:-3]
            text_chars[pid].extend(chars[-3:])
            texts[pid] = before + marker + " (as" + after
            continue
        # In peak lists an ordinary italic qualification may wrap across
        # two runs. Expose only the note and its closing punctuation. None
        # of the shifts, multiplicities or units is inferred from the note.
        if re.search(r"\(\s*\d+H,\s*[a-z]{1,4},\s*$", before) and re.search(
            r"\d+\.\d+\s*[-–−]\s*\d+\.\d+", before
        ):
            following = re.match(r"\s*\{v(\d+)\}", after)
            other = int(following[1]) if following else -1
            groups = [chars]
            if following and 0 <= other < len(formulas) and owners[other] == pid:
                groups.append(formulas[other])
            note = " ".join(_reconstruct_italic_run(group) for group in groups)
            if re.fullmatch(
                r"(?:(?:partially|partly|completely) )?(?:obscured|masked|overlapped) "
                r"by (?:the )?[A-Z][A-Za-z0-9-]{1,12} (?:peak|signal)\)",
                note,
            ) and all(
                _is_prose_italic_font(c.fontname)
                for group in groups
                for c in group
                if c.get_text().isalpha()
            ):
                texts[pid] = (
                    before
                    + note
                    + (after[following.end() :] if len(groups) == 2 else after)
                )
                for group in groups:
                    text_chars[pid].extend(group)
                continue
        if (
            re.fullmatch(r"[A-Z][A-Za-z]{2,}-", value)
            and re.match(r"(?:design|type|architecture)\b", after)
            and all(
                _is_non_math_text_font(ch.fontname)
                and not _is_non_horizontal_text_matrix(ch.matrix)
                for ch in chars
            )
        ):
            # A named circuit design is ordinary prose, not a mathematical
            # atom whose order must be locked relative to an author citation.
            texts[pid] = before + value + after
            text_chars[pid].extend(chars)
            continue
        quantity = re.fullmatch(
            r"(?P<prefix>instantaneous|average|mean)?(?P<symbol>[A-Z][a-z]?\d)(?P<suffix>gain|time|rate)",
            value,
        )
        if quantity:
            start, end = quantity.span("symbol")
            noun = chars[end:]
            symbol = chars[start:end]
            em = max(ch.size for ch in symbol)
            gap = noun[0].x0 - max(ch.x1 for ch in symbol)
            if not (0.12 * em < gap < 0.8 * em) or any(
                not _is_non_math_text_font(ch.fontname)
                or _is_non_horizontal_text_matrix(ch.matrix)
                for ch in chars[:start] + noun
            ):
                continue
            prefix = quantity["prefix"] or ""
            # An emphasized adjective can end the previous physical line,
            # leaving two adjacent placeholders for one ordinary noun phrase.
            previous = re.search(r"\{v(\d+)\}\s*$", before)
            if not prefix and previous:
                previous_id = int(previous[1])
                previous_chars = formulas[previous_id]
                previous_text = "".join(ch.get_text() for ch in previous_chars)
                if (
                    owners[previous_id] == pid
                    and previous_text in {"instantaneous", "average", "mean"}
                    and all(
                        _is_non_math_text_font(ch.fontname) for ch in previous_chars
                    )
                ):
                    before = before[: previous.start()] + previous_text + " "
                    text_chars[pid].extend(previous_chars)
            formulas[index] = chars[start:end]
            texts[pid] = (
                before
                + (prefix + " " if prefix else "")
                + marker
                + " "
                + quantity["suffix"]
                + after
            )
            text_chars[pid].extend(chars[:start] + chars[end:])
            continue
        expanded_after = _FORMULA_MARKER_RE.sub(
            lambda m: "".join(ch.get_text() for ch in formulas[int(m[1])]), after
        )
        # An italic subscript can absorb "(in" at the beginning of an
        # ordinary cross-reference. Expose the opener with its matching
        # parenthesis and leave the scientific variable in the original font.
        intro = re.search(r"\((?:in|see|from|cf\.)$", value)
        if (
            intro
            and intro.start()
            and re.match(
                r"\s*(?:Figs?\.?|Figures?|Eqs?\.?|Tables?|Refs?\.?|Secs?\.?)"
                r"\s+[A-Za-z]?\d+(?:\.\d+)*[a-z]?\)",
                expanded_after,
            )
            and all(
                _is_non_math_text_font(ch.fontname)
                and not _is_non_horizontal_text_matrix(ch.matrix)
                for ch in chars[intro.start() :]
            )
        ):
            text_chars[pid].extend(chars[intro.start() :])
            formulas[index] = chars[: intro.start()]
            texts[pid] = before + marker + " " + intro[0] + " " + after.lstrip()
            continue
        axis = re.search(r"\([xyz]-$", value)
        reference = re.search(r"\((?:Eq|Fig|Ref|Sec)\.?\d+[a-z]?[),]?$", value)
        match = axis if axis and re.match(r"axis\)", expanded_after) else reference
        if match is None or match.start() == 0:
            continue
        prefix, suffix = chars[: match.start()], chars[match.start() :]
        if any(_is_non_horizontal_text_matrix(ch.matrix) for ch in chars):
            continue
        if reference and any(not _is_non_math_text_font(ch.fontname) for ch in suffix):
            continue
        prose = _reconstruct_italic_run(suffix)
        if reference:
            prose = re.sub(r"(Eq|Fig|Ref|Sec)\.?(?=\d)", r"\1. ", prose)
        formulas[index] = prefix
        texts[pid] = before + marker + " " + prose + after
        text_chars[pid].extend(suffix)


def _split_state_descriptions(
    texts, formulas, owners, offsets, lines, paragraphs, text_chars
):
    """Unpack sentence boundaries hidden between two complete math atoms."""
    ket_end = {"⟩", "〉", "(cid:105)"}
    for index, run in enumerate(list(formulas)):
        pid = owners[index]
        marker = f"{{v{index}}}"
        if (
            paragraphs[pid].region_kind != "plain text"
            or not 5 <= len(run) <= 70
            or lines[index]
            or texts[pid].count(marker) != 1
        ):
            continue
        before, after = texts[pid].split(marker)
        cut = None
        for j in range(2, len(run) - 1):
            prev, cur = run[j - 1], run[j]
            if prev.get_text() not in ket_end or not _is_non_math_text_font(
                cur.fontname
            ):
                continue
            if cur.get_text() == ";" and (
                re.match(
                    r"\s*\((?:with|without)\s+[^()]+\)\s+(?:is|means|denotes|indicates)\b",
                    after,
                )
                and re.search(r"\bbetween\s+\{v\d+\}\s+and\s*$", before)
                and re.fullmatch(r"[a-zA-Zα-ωΑ-Ω]", run[j + 1].get_text())
                and any(c.size < 0.85 * cur.size for c in run[j + 2 :])
            ):
                cut = (j, j + 1, "; ")
            elif j + 3 < len(run) and (
                "".join(c.get_text() for c in run[j : j + 3]) == "(or"
                and all(_is_non_math_text_font(c.fontname) for c in run[j : j + 3])
                and run[j + 3].get_text() in {"|", "∣"}
                and run[-1].get_text() in ket_end
                and re.match(
                    r"\s+in\s+(?:the\s+)?(?:short|compact|abbreviated)\s+(?:form|notation)\)",
                    after,
                )
            ):
                cut = (j, j + 3, " (or ")
            if cut:
                break
        if not cut:
            continue
        l, r, separator = cut
        if any(_is_non_horizontal_text_matrix(ch.matrix) for ch in run):
            continue
        translated = marker + separator + f"{{v{len(formulas)}}}"
        formulas[index] = run[:l]
        formulas.append(run[r:])
        owners.append(pid)
        offsets.append(offsets[index] + run[r].y0 - run[0].y0)
        lines.append([])
        text_chars[pid].extend(run[l:r])
        texts[pid] = before + translated + after
        paragraphs[pid].break_offsets = [
            n + len(translated) - len(marker) if n >= len(before) + len(marker) else n
            for n in paragraphs[pid].break_offsets
        ]


def _release_inline_prose_closers(texts, formulas, owners, paragraphs, text_chars):
    """Return a prose explanation's closing mark from an opaque math atom.

    Track literal and formula-owned openers separately. Only a visible opener
    followed by several prose words proves that an unmatched closing glyph
    belongs to the sentence. Balanced functions and cross-atom math stay intact.
    """
    for index, chars in enumerate(formulas):
        pid = owners[index]
        if paragraphs[pid].region_kind not in _INLINE_SCRIPT_REGION_KINDS or not chars:
            continue
        value = "".join(ch.get_text() for ch in chars)
        if (
            paragraphs[pid].region_kind == "figure_caption"
            and len(chars) >= 5
            and value.endswith(")-")
            and re.fullmatch(r"[|∣][01]{1,8}(?:⟩|〉|\(cid:105\))\)-", value)
            and chars[-2].get_text() == ")"
            and chars[-1].get_text() == "-"
            and chars[-1].fontname == chars[-2].fontname
            and _is_non_math_text_font(chars[-1].fontname)
        ):
            marker = f"{{v{index}}}"
            before, _, after = texts[pid].partition(marker)
            if (
                texts[pid].count(marker) == 1
                and before.endswith("(")
                and re.match(r"\s+[a-z]{2,}(?:\s+[a-z]{2,}){1,7}\s+-\s+", after)
            ):
                # The parenthesis belongs to the prose, and the two
                # dashes delimit an explanation rather than subtraction.
                formulas[index] = chars[:-2]
                texts[pid] = before + marker + ") -" + after
                text_chars[pid].extend(chars[-2:])
                continue
        if not value.endswith(")") or value.count(")") <= value.count("("):
            continue
        closer = chars[-1]
        publisher = _font_name(closer.fontname) in {
            "AdvP6F00",
            "Universal-GreekwithMathPi",
            "MathematicalPi-Three",
        }
        temperature = (
            len(chars) == 3
            and _font_name(closer.fontname) == "AdvP6975"
            and chars[1].fontname == closer.fontname
            and chars[1].get_text() in {"C", "F"}
            and _font_name(chars[0].fontname) == "AdvP4C4E74"
            and chars[0].get_text() in {"(cid:4)", "°", "∘"}
            and chars[0].size < 0.85 * closer.size
        )
        if not (
            publisher or temperature or _is_non_math_text_font(closer.fontname)
        ) or _is_non_horizontal_text_matrix(closer.matrix):
            continue
        if len(chars) == 1 and not publisher:
            continue
        marker = f"{{v{index}}}"
        source = texts[pid]
        if source.count(marker) != 1:
            continue
        before, after = source.split(marker)
        stack = []
        cursor = 0

        def consume(text, offset=None):
            for pos, char in enumerate(text):
                if char == "(":
                    stack.append(None if offset is None else offset + pos)
                elif char == ")" and stack:
                    stack.pop()

        for match in _FORMULA_MARKER_RE.finditer(before):
            consume(before[cursor : match.start()], cursor)
            consume("".join(ch.get_text() for ch in formulas[int(match[1])]))
            cursor = match.end()
        consume(before[cursor:], cursor)
        if not stack or stack[-1] is None:
            continue
        explanation = _FORMULA_MARKER_RE.sub(" ", before[stack[-1] + 1 :])
        # A line break after the literal 1 may put the remainder of a
        # complement (1 - F') and its prose close in a single math run.
        if (
            explanation.strip() == "1"
            and re.fullmatch(r"[−-][A-Za-z](?:′|'|\(cid:48\))?\)", value)
            and re.match(r"\s+(?:for|with|as|of)\s+", after, re.I)
            and _is_non_math_text_font(closer.fontname)
        ):
            formulas[index] = chars[:-1]
            texts[pid] = before + marker + ")" + after
            text_chars[pid].append(closer)
            paragraphs[pid].break_offsets = [
                n + 1 if n >= len(before) + len(marker) else n
                for n in getattr(paragraphs[pid], "break_offsets", [])
            ]
            continue
        if temperature and not re.search(
            r"\b(?:at|to|of|from)\s*[+−-]?\d+(?:\.\d+)?\s*$", explanation
        ):
            continue
        # The final method name in a prose list can be monospace, with
        # its closing parenthesis typeset in the surrounding roman face.
        # Retain the entire identifier, including any dotted qualifier.
        same_opener = any(
            ch.get_text() == "("
            and ch.fontname == closer.fontname
            and abs(ch.size - closer.size) <= 0.12 * closer.size
            for ch in text_chars[pid]
        )
        # An italic expansion of a project acronym can wrap before its
        # roman closing parenthesis. A glyph owned by an identifier would
        # otherwise close the Chinese aside in the middle of its name.
        wrapped_name = False
        name_part = re.fullmatch(r"\s*\{v(\d+)\}\s+", before[stack[-1] + 1 :])
        if name_part and same_opener and int(name_part[1]) < len(formulas):
            prev = int(name_part[1])
            lead = formulas[prev]
            words = "".join(ch.get_text() for ch in lead) + " " + value[:-1]
            wrapped_name = (
                owners[prev] == pid
                and prev != index
                and bool(lead)
                and 0.75 * closer.size < lead[-1].y0 - chars[0].y0 < 2.2 * closer.size
                and lead[0].x0 > chars[0].x0
                and _is_prose_italic_font(lead[0].fontname)
                and lead[0].fontname != closer.fontname
                and all(ch.fontname == lead[0].fontname for ch in lead + chars[:-1])
                and re.fullmatch(
                    r"[A-Z][A-Za-z-]+(?: +[A-Za-z-]+){2,14}", words.strip()
                )
                and len(re.findall(r"\b[A-Z][a-z]+", words)) >= 2
            )
        method_name = (
            same_opener
            and len(chars) > 1
            and re.fullmatch(r"[a-zA-Z_][\w.]{2,61}\)", value)
            and all(
                re.search(
                    r"(?:ectt\d+|CMTT\d+|Courier(?:New)?|Mono)",
                    _font_name(ch.fontname),
                    re.I,
                )
                and ch.fontname != closer.fontname
                for ch in chars[:-1]
            )
            and re.search(r"\b[A-Za-z]{3,}\s+\($", before[: stack[-1] + 1])
            and re.fullmatch(r"(?:\s*,\s*)*(?:(?:and|or)\s+)?", explanation)
        )
        explicit_prose = False
        if publisher:
            # The journal's prose font is normally classified as opaque.
            # It may share a run with an intervening variable or stand by
            # itself at the end of an otherwise translatable figure key.
            if len(chars) == 1:
                phrase = explanation.strip()
                if not (
                    re.fullmatch(r"[A-Za-z]{3,}(?:\s+[a-z]{2,}){0,5}", phrase)
                    or (
                        re.search(
                            r"(?:Refs?\.|Fig\.\s*[A-Z]?\d+)\s*\[\d+(?:\s*[,–-]\s*\d+)*\]$",
                            phrase,
                        )
                        and len(re.findall(r"\b[a-z]{3,}\b", phrase)) >= 2
                        and not re.search(r"[();!?=+]", phrase)
                    )
                    or re.fullmatch(
                        r"[a-z]{3,}(?: [a-z]{2,}){0,3} [a-z]{2,}-[a-z]{2,}", phrase
                    )
                    or re.fullmatch(r"[A-Z]{2,10}[a-z]?[0-9]?", phrase)
                    or re.fullmatch(
                        r"[a-z]{3,},\s*(?:[a-z]{2,}\s+){0,2}[a-z]{3,}", phrase
                    )
                    or re.fullmatch(
                        r"(?:Sec\.|Fig\.|Eq\.)\s+(?:[IVX]{1,6}|\d{1,3})(?:\s*[A-Z])?",
                        phrase,
                    )
                    or (
                        re.search(r"\b[A-Z]{2,12}\s+\($", before[: stack[-1] + 1])
                        and re.fullmatch(
                            r"[a-z]{2,}(?:-[a-z]{2,})+(?:,\s*[a-z]{2,}(?:-[a-z]{2,})+){1,5}",
                            phrase,
                        )
                    )
                ):
                    continue
                texts[pid] = before + ")" + after
                text_chars[pid].append(closer)
                paragraphs[pid].break_offsets = [
                    n + 1 - len(marker) if n >= len(before) + len(marker) else n
                    for n in getattr(paragraphs[pid], "break_offsets", [])
                ]
                continue
            direct = (
                not explanation.strip()
                and re.search(r"\b[a-z]{3,}\s+\($", before)
                and any(
                    ch.get_text() == "("
                    and ch.fontname == closer.fontname
                    and abs(_char_baseline(ch) - _char_baseline(closer))
                    < 0.15 * closer.size
                    and -0.15 * closer.size <= chars[0].x0 - ch.x1 < 0.5 * closer.size
                    for ch in text_chars[pid]
                )
            )
            introduced = (
                same_opener
                and len(explanation) < 240
                and not re.search(r"[();!?]", explanation)
                and (
                    re.fullmatch(
                        r"\s*(?:when|if|for|after|before|with|at|where)\s+", explanation
                    )
                    or len(re.findall(r"\b[a-z]{3,}\b", explanation)) >= 2
                )
            )
            example = bool(
                re.fullmatch(
                    r"(?:e\.g\.|i\.e\.),\s+[a-z][a-z -]{6,90}\s+(?:at|of|with)\s*",
                    explanation,
                    re.I,
                )
                and re.fullmatch(r"[a-zA-Zα-ωΑ-Ω]{1,3}[0-9]?\)", value)
            )
            explicit_prose = example or bool(
                (direct or introduced or re.fullmatch(r"respectively,\s*", explanation))
                and all(ch.fontname != closer.fontname for ch in chars[:-1])
            )
            if not explicit_prose:
                continue
        percentage_qualifier = (
            not explanation.strip()
            and re.search(r"\b[A-Za-z]{2,}\s+\($", before)
            and re.fullmatch(r"[≈~<>≤≥]?\s*\d+(?:\.\d+)?\s*%\)", value)
        )
        qualifier_word = re.search(r"\b([A-Za-z]{3,})\s+\($", before)
        numeric_qualifier = (
            (
                not explanation.strip()
                and qualifier_word is not None
                and qualifier_word[1].lower() not in _MATH_WORDS
            )
            or re.fullmatch(r"\s*(?:c?[Ll]og[PD]|pKa|pH)\s*", explanation) is not None
            or (
                re.fullmatch(r"\s*[a-z]{4,}\s*", explanation)
                and explanation.strip() not in _MATH_WORDS
                and re.fullmatch(r"\s*=\s*[−+-]?\s*\d+(?:\.\d+)?\s*\)", value)
                and re.search(r"\b[a-z]{3,}\s+\($", before[: stack[-1] + 1])
            )
        ) and re.search(r"\d", value) is not None
        operator_list = (
            re.fullmatch(r"[+×−÷*/]\)", value)
            and re.fullmatch(r"\s*(?:and|or)\s*", explanation)
            and re.search(
                r"\b(?:unary|binary|operations?|operators?)\s+\($",
                before[: stack[-1] + 1],
            )
        )
        angle_qualifier = value in {"°)", "◦)"} and re.fullmatch(
            r"\s*(?:i\.\s*e\.|e\.\s*g\.)\s*,?\s*(?:(?:to|at|about|from)\s+)?[−+-]?\d+(?:\.\d+)?\s*",
            explanation,
            re.I,
        )
        transition_pair = (
            same_opener
            and re.fullmatch(r"\s*or\s*", explanation)
            and re.search(r"\(\s*\{v\d+\}\s+or\s*$", before)
            and "→" in value
            and re.match(r"\s+which\s+(?:is|are)\b", after)
        )
        if (
            len(re.findall(r"[A-Za-z]{2,}", explanation)) < 2
            and not percentage_qualifier
            and not numeric_qualifier
            and not operator_list
            and not transition_pair
            and not angle_qualifier
            and not explicit_prose
            and not method_name
            and not wrapped_name
        ):
            continue
        formulas[index] = chars[:-1]
        texts[pid] = before + marker + ")" + after
        text_chars[pid].append(closer)


def _join_group_membership(texts, formulas, owners, paragraphs, text_chars):
    """Keep a set, its membership sign and a named group in one math run.

    A publisher symbol font may encode the membership glyph as a Latin
    letter. Do not infer the operator from that letter alone. Require the
    enclosing set braces, a symbol face and a tightly aligned group label.
    """

    pattern = re.compile(r"\{\s*\{v(\d+)\}\s*((?:SU|U|SO|O|Sp|SL|GL|Spin)\(\d{1,3}\))")
    for pid, source in enumerate(texts):
        for m in reversed(list(pattern.finditer(source))):
            idx = int(m[1])
            if idx >= len(formulas) or owners[idx] != pid:
                continue
            run = formulas[idx]
            if (
                len(run) < 3
                or run[-2].get_text() != "}"
                or getattr(run[-1], "_pdf2zh_layout_class", None) == 0
                or not (
                    run[-1].get_text() in {"∈", "∉"}
                    or (
                        run[-1].get_text() == "g"
                        and _MATH_FONT_RE.search(_font_name(run[-1].fontname))
                    )
                )
            ):
                continue
            em = paragraphs[pid].size
            baseline = _char_baseline(run[-1])
            row = sorted(
                (
                    ch
                    for ch in text_chars[pid]
                    if abs(_char_baseline(ch) - baseline) <= 0.15 * em
                    and not _is_non_horizontal_text_matrix(ch.matrix)
                    and ch.get_text().strip()
                ),
                key=lambda ch: ch.x0,
            )
            left = [
                ch
                for ch in row
                if ch.get_text() == "{" and -0.1 * em <= run[0].x0 - ch.x1 <= 0.35 * em
            ]
            right = [ch for ch in row if ch.x0 >= run[-1].x1 - 0.1 * em][: len(m[2])]
            if (
                len(left) != 1
                or "".join(ch.get_text() for ch in right) != m[2]
                or any(
                    not -0.1 * em <= b.x0 - a.x1 <= 0.45 * em
                    for a, b in zip([run[-1], *right], right)
                )
            ):
                continue
            formulas[idx] = left + run + right
            moved = {object_id(ch) for ch in left + right}
            text_chars[pid] = [
                ch for ch in text_chars[pid] if object_id(ch) not in moved
            ]
            texts[pid] = texts[pid][: m.start()] + f"{{v{idx}}}" + texts[pid][m.end() :]


def _merge_encoded_formula_gaps(texts, formulas, owners, paragraphs, text_chars, lines):
    """Preserve source glyphs for a misencoded delimiter between math atoms."""
    pattern = re.compile(r"\{v(\d+)\}(?P<gap>\s*ð\d+\s*)\{v(\d+)\}")
    for pid, source in enumerate(texts):
        for match in reversed(list(pattern.finditer(source))):
            a, b = int(match[1]), int(match[3])
            if (
                owners[a] != pid
                or owners[b] != pid
                or not formulas[a]
                or not formulas[b]
            ):
                continue
            left, right = formulas[a], formulas[b]
            if not any(ch.get_text() == "=" for ch in left) or not "".join(
                ch.get_text() for ch in right
            ).startswith("+expð"):
                continue
            em = paragraphs[pid].size
            baseline = _char_baseline(max(left, key=lambda ch: ch.size))
            x0, x1 = max(ch.x1 for ch in left), min(ch.x0 for ch in right)
            gap_chars = sorted(
                [
                    ch
                    for ch in text_chars[pid]
                    if x0 - 0.1 * em <= ch.x0
                    and ch.x1 <= x1 + 0.1 * em
                    and abs(_char_baseline(ch) - baseline) <= 0.15 * em
                    and not _is_non_horizontal_text_matrix(ch.matrix)
                ],
                key=lambda ch: ch.x0,
            )
            if (
                "".join(ch.get_text() for ch in gap_chars).replace(" ", "")
                != match["gap"].strip()
            ):
                continue
            if x1 - x0 > 3 * em or not all(
                abs(_char_baseline(ch) - baseline) < em for ch in right
            ):
                continue
            formulas[a] = left + gap_chars + right
            lines[a].extend(lines[b])
            texts[pid] = (
                texts[pid][: match.start()] + f"{{v{a}}}" + texts[pid][match.end() :]
            )


_FORMULA_TRAILING_PROSE_WORDS = frozenset(
    {
        "and",
        "are",
        "be",
        "been",
        "being",
        "called",
        "correspond",
        "corresponds",
        "corresponded",
        "denote",
        "denotes",
        "denoted",
        "in",
        "indicates",
        "is",
        "represent",
        "represents",
        "represented",
        "respectively",
        "to",
        "where",
        "which",
        "was",
        "were",
    }
)


def _split_trailing_formula_prose_word(
    chars: list[LTChar],
    *,
    has_prose_context: bool = False,
    paragraph_layout_class: int | None = None,
) -> tuple[list[LTChar], str, list[LTChar]]:
    """Detach a high-confidence grammar word swallowed after a math glyph.

    The suffix must be an explicit connective/verb, use only ordinary text fonts,
    and immediately follow a mathematical-font glyph.  This intentionally does
    not classify arbitrary English labels or mathematical function names.
    """
    if paragraph_layout_class == 0 or any(
        getattr(char, "_pdf2zh_layout_class", None) == 0 for char in chars
    ):
        return chars, "", []
    split_at = len(chars)
    while split_at and chars[split_at - 1].get_text().isalpha():
        split_at -= 1
    if split_at in {0, len(chars)}:
        return chars, "", []
    suffix = chars[split_at:]
    word = "".join(char.get_text() for char in suffix)
    if word.lower() not in _FORMULA_TRAILING_PROSE_WORDS:
        return chars, "", []
    if any(_MATH_FONT_RE.search(_formula_font_name(char)) for char in suffix):
        return chars, "", []
    preceding = chars[split_at - 1]
    preceding_text = preceding.get_text()
    # A publisher can leave a grammar connector glued to the closing ket,
    # e.g. ``|01>—to realize``. The em dash and connector belong to prose;
    # keep only the closed mathematical expression immutable.
    prose_dash = (
        has_prose_context
        and preceding_text in {"—", "–"}
        and split_at >= 2
        and chars[split_at - 2].get_text() in _FORMULA_CLOSING | {"⟩", "〉"}
        and not _MATH_FONT_RE.search(_formula_font_name(preceding))
    )
    mathematical_preceding = chars[split_at - 2] if prose_dash else preceding
    mathematical_split_at = split_at - 1 if prose_dash else split_at
    preceding_is_formula_closer = (
        mathematical_preceding.get_text() in _FORMULA_CLOSING | {"⟩", "〉"}
        and mathematical_split_at >= 2
        and any(
            _MATH_FONT_RE.search(_formula_font_name(char))
            or (
                char.get_text()
                and unicodedata.category(char.get_text()[0]) in {"Lm", "Mn", "Sk", "Sm"}
            )
            for char in chars[
                max(0, mathematical_split_at - 4) : mathematical_split_at - 1
            ]
        )
    )
    lowered_word = word.lower()
    if lowered_word in {"and", "in", "to"} and not (
        has_prose_context and preceding_is_formula_closer
    ):
        # Do not turn a mixed-font mathematical function such as ``sin`` into
        # the formula ``s`` plus the English preposition ``in``.  These short
        # connectives are admitted only after a proven formula-closing mark.
        return chars, "", []
    boundary_chars = (preceding, suffix[0])
    if any(
        _is_non_horizontal_text_matrix(
            getattr(char, "_pdf2zh_source_text_state", None).matrix
            if getattr(char, "_pdf2zh_source_text_state", None) is not None
            else char.matrix
        )
        for char in boundary_chars
    ):
        return chars, "", []
    preceding_size = float(preceding.size)
    suffix_size = float(suffix[0].size)
    em = max(preceding_size, suffix_size, 1.0)
    if (
        min(preceding_size, suffix_size) <= 0
        or max(preceding_size, suffix_size) / min(preceding_size, suffix_size) > 1.10
        or abs(_char_baseline(preceding) - _char_baseline(suffix[0])) > 0.15 * em
    ):
        return chars, "", []
    gap = float(suffix[0].x0) - float(preceding.x1)
    if not -0.10 * em <= gap <= 0.45 * em:
        return chars, "", []
    if lowered_word == "indicates" and not (
        preceding_text
        and not preceding_text.isalnum()
        and (
            _MATH_FONT_RE.search(_formula_font_name(preceding))
            or unicodedata.category(preceding_text[0]) in {"Lm", "Mn", "Sk", "Sm"}
        )
    ):
        # Legend arrows are symbols followed by ordinary-font ``indicates``;
        # an alphabetic formula identifier with that suffix is not this shape.
        return chars, "", []
    if not (
        _MATH_FONT_RE.search(_formula_font_name(preceding))
        or (
            preceding_text
            and unicodedata.category(preceding_text[0]) in {"Lm", "Mn", "Sk", "Sm"}
        )
        or preceding_is_formula_closer
    ):
        return chars, "", []
    spacer = " " if gap > 0.12 * em else ""
    if prose_dash:
        return (
            chars[: split_at - 1],
            preceding_text + spacer + word,
            chars[split_at - 1 :],
        )
    return chars[:split_at], spacer + word, suffix


def _split_trailing_formula_prose_clause(
    chars: list[LTChar],
    *,
    paragraph_layout_class: int | None = None,
) -> tuple[list[LTChar], str, list[LTChar]]:
    """Detach one closed-form sentence tail swallowed by an italic run.

    IEEE sometimes emits the italic noun immediately before a sentence boundary
    and the following ordinary-font explanatory clause as one formula run.  Only
    the narrow ``word. “Term” refers`` shape is released here.  The leading
    italic word remains a separate style candidate; the sentence punctuation and
    ordinary-font clause return to normal prose.  Mathematical fonts, protected
    layout class 0, unbalanced quotes, and arbitrary clauses fail closed.
    """

    if (
        len(chars) < 8
        or paragraph_layout_class == 0
        or any(getattr(char, "_pdf2zh_layout_class", None) == 0 for char in chars)
    ):
        return chars, "", []
    for split_at, char in enumerate(chars):
        if char.get_text() not in ".!?":
            continue
        prefix = chars[:split_at]
        suffix = chars[split_at:]
        prefix_text = _reconstruct_italic_run(prefix)
        suffix_text = _reconstruct_italic_run(suffix)
        if (
            re.fullmatch(r"[a-z][a-z'-]{3,}", prefix_text) is None
            or not all(_is_prose_italic_font(item.fontname) for item in prefix)
            or any(_MATH_FONT_RE.search(_formula_font_name(item)) for item in suffix)
            or re.fullmatch(
                r"[.!?]\s*[“\"][A-Z][A-Za-z'-]{2,}[”\"]\s+" r"(?:refers|means|denotes)",
                suffix_text,
            )
            is None
        ):
            continue
        visible = [item for item in chars if item.get_text()]
        if any(
            _is_non_horizontal_text_matrix(
                getattr(item, "_pdf2zh_source_text_state", None).matrix
                if getattr(item, "_pdf2zh_source_text_state", None) is not None
                else item.matrix
            )
            for item in visible
        ):
            continue
        sizes = [float(item.size) for item in visible]
        typical_size = float(np.median(sizes))
        baselines = [_char_baseline(item) for item in visible]
        boundary_gap = float(suffix[0].x0) - float(prefix[-1].x1)
        if (
            typical_size <= 0
            or min(sizes) <= 0
            or max(sizes) / min(sizes) > 1.10
            or max(baselines) - min(baselines) > 0.15 * typical_size
            or not -0.10 * typical_size <= boundary_gap <= 0.45 * typical_size
        ):
            continue
        return prefix, suffix_text, suffix
    return chars, "", []


def _split_trailing_runin_connector(
    chars: list[LTChar],
    *,
    paragraph_layout_class: int | None = None,
) -> tuple[list[LTChar], str, list[LTChar]]:
    """Return a Roman connector swallowed by an italic run-in heading.

    IEEE content streams often encode ``Heading: The`` as one formula-like run:
    the heading is italic while the first prose word is Roman.  Leaving the
    connector inside the styled atom creates a separate anchored paragraph and
    can duplicate translated prepositions.  Only a small grammatical connector
    set after a complete italic heading is released, with conservative font and
    geometry checks.
    """

    if (
        len(chars) < 6
        or paragraph_layout_class == 0
        or any(getattr(char, "_pdf2zh_layout_class", None) == 0 for char in chars)
    ):
        return chars, "", []
    for split_at in range(1, len(chars)):
        heading_chars = chars[:split_at]
        connector_chars = chars[split_at:]
        heading = _reconstruct_italic_run(heading_chars)
        connector = _reconstruct_italic_run(connector_chars)
        if (
            _RUNIN_ITALIC_HEADING_RE.fullmatch(heading) is None
            or _RUNIN_CONNECTOR_RE.fullmatch(connector) is None
            or not all(_is_prose_italic_font(char.fontname) for char in heading_chars)
            or any(
                _is_prose_italic_font(char.fontname)
                or not _is_non_math_text_font(char.fontname)
                for char in connector_chars
            )
        ):
            continue
        visible = [char for char in chars if char.get_text()]
        if any(
            _is_non_horizontal_text_matrix(
                getattr(char, "_pdf2zh_source_text_state", None).matrix
                if getattr(char, "_pdf2zh_source_text_state", None) is not None
                else char.matrix
            )
            for char in visible
        ):
            continue
        sizes = [float(char.size) for char in visible]
        typical_size = float(np.median(sizes))
        baselines = [_char_baseline(char) for char in visible]
        gap = float(connector_chars[0].x0) - float(heading_chars[-1].x1)
        if (
            typical_size <= 0
            or min(sizes) <= 0
            or max(sizes) / min(sizes) > 1.10
            or max(baselines) - min(baselines) > 0.15 * typical_size
            or not -0.10 * typical_size <= gap <= 0.45 * typical_size
        ):
            continue
        separator = " " if gap > 0.12 * typical_size else ""
        return heading_chars, separator + connector, connector_chars
    return chars, "", []


def _publisher_accent_word(run, before, tail, prose):
    """Compose an overprinted text accent without consuming an adjacent expression."""
    if not 1 <= len(run) <= 5:
        return None
    accents = {"¨": "\u0308", "\x60": "\u0300", "´": "\u0301"}
    embedded = len(run) > 1 and run[1].get_text() in accents
    accent = run[int(embedded)]
    if (
        accent.get_text() not in accents
        or not re.fullmatch(r"AdvP[0-9A-Fa-f]{4,8}", _font_name(accent.fontname))
        or any(_is_non_horizontal_text_matrix(ch.matrix) for ch in run)
    ):
        return None
    letter = run[0].get_text() if embedded else before[-1:]
    extra = run[int(embedded) + 1 :]
    if not re.fullmatch(r"[aeiouAEIOUı]", letter):
        return None
    if any(not re.fullmatch("[a-z]", ch.get_text()) for ch in extra):
        return None
    prefix = before if embedded else before[:-1]
    right = "".join(c.get_text() for c in extra) + tail
    lead = re.search(r"[A-Za-z]+$", prefix)
    suffix = re.match(r"[a-z]+", right)
    if not suffix and not (
        lead and len(lead[0]) >= 3 and re.match(r"(?:\s|[,.;:]|$)", right)
    ):
        return None
    if not lead and (not suffix or len(suffix[0]) < 2):
        return None
    em = accent.size
    nearby = [
        ch
        for ch in prose
        if ch.fontname == accent.fontname
        and abs(ch.x0 - accent.x0) < 1.2 * em
        and abs(ch.size - em) < 0.06 * em
        and abs(ch.y0 - accent.y0) < 0.12 * em
        and not _is_non_horizontal_text_matrix(ch.matrix)
    ]
    bases = [
        ch
        for ch in (run[:1] if embedded else nearby)
        if ch.get_text() == letter
        and ch.fontname == accent.fontname
        and ch.x0 - 0.08 * em <= accent.x0 < ch.x1 - 0.10 * em
        and abs(ch.y0 - accent.y0) < 0.12 * em
        and abs(ch.size - em) < 0.06 * em
    ]
    if len(bases) != 1:
        return None
    base = bases[0]
    if lead and not any(
        ch.get_text() == prefix[-1] and abs(ch.x1 - base.x0) < 0.12 * em
        for ch in nearby
    ):
        return None
    if suffix and not any(
        ch.get_text() == right[0] and abs(ch.x0 - base.x1) < 0.12 * em
        for ch in (extra[:1] or nearby)
    ):
        return None
    if any(
        ch.fontname != accent.fontname
        or abs(ch.y0 - base.y0) > 0.12 * em
        or abs(ch.x0 - prev.x1) > 0.14 * em
        for prev, ch in zip([base, *extra], extra)
    ):
        return None
    composed = unicodedata.normalize(
        "NFC", letter.replace("ı", "i") + accents[accent.get_text()]
    )
    if len(composed) != 1 or not composed.isalpha():
        return None
    return prefix + composed + right, [accent, *extra]


def _release_tex_accented_prose_words(
    segments, formulas, formula_paragraphs, paragraphs, paragraph_text_chars
):
    """Expose a complete text word split by an overprinted TeX accent.

    A text accent can look like a control sequence and start a formula island
    halfway through a surname. Require a touching ordinary-font word prefix,
    an overprinted accent/base pair, and at least two following letters. Math
    accents, isolated variables, code and preserved areas stay as source glyphs.
    """
    literal_accents = {
        "´": "\u0301",
        "`": "\u0300",
        "¨": "\u0308",
        "ˆ": "\u0302",
        "˜": "\u0303",
        "¯": "\u0304",
        "ˇ": "\u030c",
        "˘": "\u0306",
        "˚": "\u030a",
        "˙": "\u0307",
        "¸": "\u0327",
    }
    for formula_id, chars in enumerate(formulas):
        # TeX CMR emits a superimposed 'suppress' stroke (slot 32)
        # immediately before the L. It can be attached to the preceding
        # superscript bibliography number, which must remain a separate run.
        if (
            2 <= len(chars) <= 5
            and chars[-1].get_text() == "(cid:32)"
            and re.fullmatch(r"CMR\d+", _font_name(chars[-1].fontname))
            and all(c.get_text().isdigit() for c in chars[:-1])
        ):
            pid = formula_paragraphs[formula_id]
            marker = f"{{v{formula_id}}}"
            head, _, rest = segments[pid].partition(marker)
            slash = chars[-1]
            if (
                segments[pid].count(marker) == 1
                and re.match(r"L\.\s+[A-ZÀ-Þ][\w’'-]{2,}", rest)
                and any(
                    c.get_text() == "L"
                    and c.fontname == slash.fontname
                    and abs(c.x0 - slash.x0) < 0.14 * c.size
                    and abs(_char_baseline(c) - _char_baseline(slash)) < 0.05 * c.size
                    for c in paragraph_text_chars[pid]
                )
            ):
                formulas[formula_id] = chars[:-1]
                segments[pid] = head + marker + "Ł" + rest[1:]
                continue
        if 1 <= len(chars) <= 5 and any(
            ch.get_text() in {"¨", "´", "\x60"} for ch in chars[:2]
        ):
            pid = formula_paragraphs[formula_id]
            marker = f"{{v{formula_id}}}"
            text = segments[pid]
            if paragraphs[pid].layout_class > 1 and text.count(marker) == 1:
                before, tail = text.split(marker)
                result = _publisher_accent_word(
                    chars, before, tail, paragraph_text_chars[pid]
                )
                if result is not None:
                    replacement, released = result
                    segments[pid] = replacement
                    delta = len(replacement) - len(text)
                    paragraphs[pid].break_offsets = [
                        n + delta if n >= len(before) + len(marker) else n
                        for n in paragraphs[pid].break_offsets
                    ]
                    paragraph_text_chars[pid].extend(released)
                    continue
        if 4 <= len(chars) <= 18:
            # A legacy overprinted macron can pull the complete first
            # syllable of a hyphenated romanization into a math run.
            raw = "".join(ch.get_text() for ch in chars)
            marked = re.fullmatch(r"([A-Za-z]{1,5})¯([aeiouAEIOU])([a-z]{1,8}-)", raw)
            if marked and len(chars) == len(raw):
                pos = marked.start(2)
                accent, base = chars[pos - 1], chars[pos]
                pid = formula_paragraphs[formula_id]
                marker = f"{{v{formula_id}}}"
                before, _, tail = segments[pid].partition(marker)
                second = re.match(r"[a-zÀ-ɏ]{2,14}\b", tail)
                if (
                    paragraphs[pid].layout_class > 1
                    and second
                    and any(
                        unicodedata.combining(c)
                        for c in unicodedata.normalize("NFD", second[0])
                    )
                    and abs(accent.x0 - base.x0) <= 0.3 * base.size
                    and 0 <= accent.y0 - base.y0 <= 0.4 * base.size
                    and segments[pid].count(marker) == 1
                ):
                    word = (
                        marked[1]
                        + unicodedata.normalize("NFC", marked[2] + "\u0304")
                        + marked[3]
                    )
                    segments[pid] = segments[pid].replace(marker, word)
                    delta = len(word) - len(marker)
                    paragraphs[pid].break_offsets = [
                        n + delta if n >= len(before) + len(marker) else n
                        for n in paragraphs[pid].break_offsets
                    ]
                    paragraph_text_chars[pid].extend(chars)
                    continue
        if len(chars) != 1 or chars[0].get_text() not in literal_accents:
            continue
        accent = chars[0]
        paragraph_id = formula_paragraphs[formula_id]
        paragraph = paragraphs[paragraph_id]
        marker = f"{{v{formula_id}}}"
        if paragraph.layout_class <= 1 or segments[paragraph_id].count(marker) != 1:
            continue
        left, right = segments[paragraph_id].split(marker)
        prefix = re.search(r"([A-Za-z]{1,})\s*$", left)
        suffix = re.match(r"([A-Za-z]+)", right)
        # In some PDFs the base is drawn before the accent. Require their
        # boxes to overlap and the next lowercase letters to belong to the
        # same word. A detached mark on a mathematical variable stays intact.
        if (
            re.search(r"(?:^|[\s“\"])[A-Za-z]$", left)
            and re.match(r"[a-z]{2,}\b", right)
            and _is_non_math_text_font(accent.fontname)
            and not _is_non_horizontal_text_matrix(accent.matrix)
        ):
            em = float(paragraph.size)
            neighbors = [
                ch
                for ch in paragraph_text_chars[paragraph_id]
                if ch.fontname == accent.fontname
                and abs(_char_baseline(ch) - _char_baseline(accent)) <= 0.2 * em
                and abs(ch.x0 - accent.x0) <= 1.15 * em
            ]
            pairs = [
                (base, following)
                for base in neighbors
                for following in neighbors
                if base.get_text() == left[-1]
                and following.get_text() == right[0]
                and base.x0 - 0.1 * em <= accent.x0 < base.x1 - 0.15 * em
                and -0.1 * em <= following.x0 - base.x1 <= 0.12 * em
            ]
            letter = unicodedata.normalize(
                "NFC", left[-1] + literal_accents[accent.get_text()]
            )
            if len(pairs) == 1 and len(letter) == 1 and letter.isalpha():
                segments[paragraph_id] = left[:-1] + letter + right
                paragraph_text_chars[paragraph_id].append(accent)
                continue
        quoted_initial = (
            not prefix
            and re.search(r'["“«]\s*$', left)
            and re.match(r"[A-Z][a-z]{3,}\b", right)
        )
        if not suffix or not (
            quoted_initial
            or (prefix and len(prefix[1]) + len(suffix[1]) >= 4)
            or (
                prefix
                and len(prefix[1]) == 1
                and len(suffix[1]) >= 2
                and paragraph.region_kind == "footnote"
            )
        ):
            continue
        em = float(paragraph.size)
        if not _is_non_math_text_font(
            accent.fontname
        ) or _is_non_horizontal_text_matrix(accent.matrix):
            continue
        bases = [
            char
            for char in paragraph_text_chars[paragraph_id]
            if char.get_text() == suffix[1][0]
            and char.fontname == accent.fontname
            and abs(char.x0 - accent.x0) <= 0.35 * em
            and char.x0 < accent.x1 - 0.15 * em
            and abs(_char_baseline(char) - _char_baseline(accent))
            <= (0.32 if quoted_initial else 0.20) * em
            and 0.9 * em <= char.size <= 1.1 * em
        ]
        if len(bases) != 1:
            continue
        previous = bases[0]
        matched = []
        preceding = prefix[1] if prefix else ""
        for letter in reversed(preceding):
            choices = [
                char
                for char in paragraph_text_chars[paragraph_id]
                if char.get_text() == letter
                and char.fontname == previous.fontname
                and abs(_char_baseline(char) - _char_baseline(previous)) <= 0.15 * em
                and -0.12 * em <= previous.x0 - char.x1 <= 0.16 * em
            ]
            if len(choices) != 1:
                break
            previous = choices[0]
            matched.append(previous)
        if len(matched) != len(preceding):
            continue
        combined = unicodedata.normalize(
            "NFC", suffix[1][0] + literal_accents[accent.get_text()]
        )
        segments[paragraph_id] = left.rstrip() + combined + right[1:]
        paragraph_text_chars[paragraph_id].append(accent)
    accents = {
        "`": "\u0300",
        "'": "\u0301",
        '"': "\u0308",
        "^": "\u0302",
        "~": "\u0303",
        "=": "\u0304",
    }
    for formula_id, chars in enumerate(formulas):
        if not chars or chars[0].get_text() not in {"\\" + key for key in accents}:
            continue
        paragraph_id = formula_paragraphs[formula_id]
        paragraph = paragraphs[paragraph_id]
        if (
            paragraph.layout_class <= 1
            or paragraph.region_kind not in _INLINE_SCRIPT_REGION_KINDS
        ):
            continue
        marker = f"{{v{formula_id}}}"
        source = segments[paragraph_id]
        if source.count(marker) != 1:
            continue
        left, right = source.split(marker)
        prefix = re.search(r"(?<![A-Za-z])([A-Z][a-z]*|[a-z]{2,})$", left)
        if prefix is None or re.match(r"[A-Za-z]", right):
            continue
        em = float(paragraph.size)
        # CM small caps can encode dotless i as one multi-character ToUnicode
        # glyph in prose, leaving only the overprinted accent in the island.
        # Recover it only with the same touching source-glyph evidence.
        dotless = re.match(r"\{\\i\}([a-z]{2,})(?![A-Za-z])", right)
        if prefix.group(1).islower() and (
            len(chars) != 1
            or dotless is None
            or len(prefix.group(1)) + 1 + len(dotless.group(1)) < 5
        ):
            continue
        if len(chars) == 1 and dotless is not None:
            accent = chars[0]
            candidates = [
                char
                for char in paragraph_text_chars[paragraph_id]
                if (
                    char.get_text() == r"{\i}"
                    and abs(char.x0 - accent.x0) <= 0.25 * em
                    and abs(_char_baseline(char) - _char_baseline(accent)) <= 0.15 * em
                )
            ]
            if len(candidates) != 1:
                continue
            expanded = [accent, candidates[0]]
            for value in dotless.group(1):
                previous = expanded[-1]
                candidates = [
                    char
                    for char in paragraph_text_chars[paragraph_id]
                    if (
                        char.get_text() == value
                        and -0.12 * em <= char.x0 - previous.x1 <= 0.16 * em
                        and abs(_char_baseline(char) - _char_baseline(previous))
                        <= 0.15 * em
                    )
                ]
                if len(candidates) != 1:
                    break
                expanded.append(candidates[0])
            if len(expanded) != len(dotless.group(1)) + 2:
                continue
            chars = expanded
            right = right[dotless.end() :]
        if len(chars) < 3:
            continue
        tail = "".join(
            "i" if char.get_text() == r"{\i}" else char.get_text() for char in chars[1:]
        )
        if re.fullmatch(r"[a-z]{2,}", tail) is None:
            continue
        accent, base = chars[:2]
        if em <= 0 or any(
            getattr(char, "_pdf2zh_layout_class", None) == 0
            or re.match(r"^CM(?:R|TI|SL|BX|CSC)\d", _font_name(char.fontname)) is None
            or char.fontname != base.fontname
            or not 0.9 * em <= float(char.size) <= 1.1 * em
            or _is_non_horizontal_text_matrix(char.matrix)
            or abs(_char_baseline(char) - _char_baseline(base)) > 0.15 * em
            for char in chars
        ):
            continue
        if abs(accent.x0 - base.x0) > 0.25 * em or base.x0 >= accent.x1 - 0.2 * em:
            continue
        if any(
            not -0.12 * em <= b.x0 - a.x1 <= 0.16 * em
            for a, b in zip(chars[1:], chars[2:])
        ):
            continue
        previous = base
        matched = []
        for value in reversed(prefix.group(1)):
            candidates = [
                char
                for char in paragraph_text_chars[paragraph_id]
                if (
                    char.get_text() == value
                    and char.fontname == base.fontname
                    and not _is_non_horizontal_text_matrix(char.matrix)
                    and 0.9 * em <= char.size <= 1.1 * em
                    and abs(_char_baseline(char) - _char_baseline(base)) <= 0.15 * em
                    and -0.12 * em <= previous.x0 - char.x1 <= 0.16 * em
                )
            ]
            if len(candidates) != 1:
                break
            previous = candidates[0]
            matched.append(previous)
        if len(matched) != len(prefix.group(1)):
            continue
        decoded = unicodedata.normalize("NFC", tail[0] + accents[accent.get_text()[1]])
        if len(decoded) != 1 or not decoded.isalpha():
            continue
        segments[paragraph_id] = left + decoded + tail[1:] + right
        known = {id(char) for char in paragraph_text_chars[paragraph_id]}
        paragraph_text_chars[paragraph_id].extend(
            char for char in chars if id(char) not in known
        )


def _release_reference_number_labels(
    segments, formulas, lines, formula_paragraphs, paragraphs, text_chars, body_fonts=()
):
    """Restore citation labels and subtitle articles hidden as inline math."""
    author = re.compile(
        r"^\s*[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+,\s*[A-Z](?:\.|[.\-][A-Z])"
    )

    def text_font(char):
        return (
            _is_non_math_text_font(char.fontname)
            or _font_name(char.fontname) in body_fonts
        )

    def expand(value):
        return unicodedata.normalize(
            "NFC",
            _FORMULA_MARKER_RE.sub(
                lambda m: "".join(c.get_text() for c in formulas[int(m.group(1))]),
                value,
            ),
        )

    expanded = [expand(s) for s in segments]
    for index, chars in enumerate(formulas):
        label = "".join(ch.get_text() for ch in chars)
        paragraph_id = formula_paragraphs[index]
        paragraph = paragraphs[paragraph_id]
        marker = f"{{v{index}}}"
        if (
            label == "]"
            and not lines[index]
            and paragraph.region_kind == "plain text"
            and segments[paragraph_id].count(marker) == 1
            and re.search(r"\((?:19|20)\d{2}\)", expanded[paragraph_id])
            and len(re.findall(r"\b[A-Z]\.\s+[A-Z][a-z]", expanded[paragraph_id])) >= 2
        ):
            prefix, suffix = segments[paragraph_id].split(marker)
            if re.search(r"(?:^|[.]\s+)\[\d{1,3}$", prefix) and re.match(
                r"\s+(?:[A-Z]\.|See (?:the )?Supplemental Material\b)", suffix
            ):
                # A font switch can isolate only the closing bracket,
                # preventing the entire list from being recognized.
                segments[paragraph_id] = prefix + "]" + suffix
                paragraph.break_offsets = [
                    n + 1 - len(marker) if n >= len(prefix) + len(marker) else n
                    for n in paragraph.break_offsets
                ]
                text_chars[paragraph_id].extend(chars)
                continue
        # A page range may share a glyph run with a following (b) author
        # list. Expose only the list marker; retain the exact range glyphs.
        subentry = re.fullmatch(r"([−–-]\d{1,6}\.|[)])(\([a-z]\))", label)
        if (
            subentry
            and not lines[index]
            and paragraph.region_kind == "plain text"
            and segments[paragraph_id].count(marker) == 1
            and reference_entry_score(expanded[paragraph_id]) >= 5
            and all(len(c.get_text()) == 1 for c in chars)
        ):
            left, right = segments[paragraph_id].split(marker)
            if re.match(r"\s*[A-Z][A-Za-z'’-]+,\s*[A-Z]\.", right):
                prefix = subentry[1]
                if (
                    prefix == ")"
                    and re.search(r"\(\d{1,3}$", left)
                    and subentry[2] == "(a)"
                ):
                    segments[paragraph_id] = left + ") (a) " + right.lstrip()
                    text_chars[paragraph_id].extend(chars)
                    continue
                if prefix != ")" and re.search(r"\d$", left.rstrip()):
                    formulas[index] = chars[:-3]
                    text_chars[paragraph_id].extend(chars[-3:])
                    segments[paragraph_id] = (
                        left + marker + " " + subentry[2] + " " + right.lstrip()
                    )
                    continue
        # Superscript labels can absorb the first author's initial, or attach
        # to the preceding italic venue/year across a physical line break.
        # Require bibliography evidence and a small numeral at the column's
        # left edge; ordinary years, volumes, powers and bylines do not qualify.
        leading = re.fullmatch(
            r"(?P<number>\d{1,3})[A-Z](?:[A-Za-z]{0,2}|(?:\.-?[A-Z]){1,3})",
            label,
        )
        trailing = re.search(r"(?<=[.,])(?P<number>\d{1,3})$", label)
        candidate = leading or trailing
        if (
            candidate
            and not lines[index]
            and paragraph.region_kind == "plain text"
            and paragraph.layout_class > 1
            and segments[paragraph_id].count(marker) == 1
            and reference_entry_score(expanded[paragraph_id]) >= 5
            and all(len(ch.get_text()) == 1 for ch in chars)
        ):
            start, end = candidate.span("number")
            digits = chars[start:end]
            em = float(paragraph.size)
            left, right = segments[paragraph_id].split(marker)
            if (
                digits
                and all(0.5 * em <= ch.size <= 0.85 * em for ch in digits)
                and paragraph.x0 - 0.5 * em <= digits[0].x0 <= paragraph.x0 + 1.2 * em
                and all(
                    text_font(ch) and not _is_non_horizontal_text_matrix(ch.matrix)
                    for ch in digits
                )
            ):
                if leading and re.match(r"\s*(?:[.,]\s*)?[A-ZÀ-ÖØ-Þ]", right):
                    initial = chars[end:]
                    if all(
                        0.9 * em <= ch.size <= 1.1 * em
                        and 0.15 * em
                        <= _char_baseline(digits[0]) - _char_baseline(ch)
                        <= 0.7 * em
                        and text_font(ch)
                        for ch in initial
                    ):
                        segments[paragraph_id] = left + label + right
                        text_chars[paragraph_id].extend(chars)
                        continue
                if (
                    trailing
                    and re.search(
                        r"(?:19|20)\d{2}(?:\)|,\s*\d+[–-]\d+)?\.\s*$",
                        expand(left) + label[:start],
                    )
                    and re.match(
                        r"\s*(?:[A-Z]\.(?:-[A-Z]\.)?\s*){0,4}"
                        r"[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+\b",
                        right,
                    )
                    and digits[0].x0 < chars[start - 1].x0 - em
                    and _char_baseline(digits[0]) < _char_baseline(chars[start - 1])
                ):
                    formulas[index] = chars[:start]
                    segments[paragraph_id] = (
                        left + marker + " " + candidate["number"] + right.lstrip()
                    )
                    text_chars[paragraph_id].extend(digits)
                    continue
        article = re.fullmatch(r"\):\s*(A|An|The)", label)
        if article and not lines[index]:
            paragraph_id = formula_paragraphs[index]
            paragraph = paragraphs[paragraph_id]
            marker = f"{{v{index}}}"
            if (
                paragraph.region_kind == "plain text"
                and paragraph.layout_class > 1
                and segments[paragraph_id].count(marker) == 1
                and reference_entry_score(expanded[paragraph_id]) >= 5
                and all(
                    _is_non_math_text_font(char.fontname)
                    for char in chars[-len(article[1]) :]
                )
            ):
                left, right = segments[paragraph_id].split(marker)
                if re.match(r"\s+[A-Z][A-Za-z-]{2,}\b", right):
                    formulas[index] = chars[: -len(article[1])]
                    segments[paragraph_id] = (
                        left + marker + article[1] + " " + right.lstrip()
                    )
                    text_chars[paragraph_id].extend(chars[-len(article[1]) :])
        if chars and re.search(r"\d[.,;]\s*\($", label) and not lines[index]:
            paragraph_id = formula_paragraphs[index]
            paragraph = paragraphs[paragraph_id]
            marker = f"{{v{index}}}"
            if (
                paragraph.region_kind == "plain text"
                and paragraph.layout_class > 1
                and segments[paragraph_id].count(marker) == 1
                and _is_non_math_text_font(chars[-1].fontname)
                and reference_entry_score(expanded[paragraph_id]) >= 5
            ):
                left, right = segments[paragraph_id].split(marker)
                if re.match(r"\s*\d{1,3}\)\s+[A-Z]", right):
                    # The preceding venue/page glyph island swallowed only the
                    # next label's opener, e.g. "),6393.(" + "26) ...".
                    formulas[index] = chars[:-1]
                    segments[paragraph_id] = left + marker + " (" + right.lstrip()
                    text_chars[paragraph_id].append(chars[-1])
        if not re.fullmatch(r"\(\d{1,3}\)(?:\([a-z]\))?", label) or lines[index]:
            continue
        paragraph_id = formula_paragraphs[index]
        paragraph = paragraphs[paragraph_id]
        marker = f"{{v{index}}}"
        if (
            paragraph.region_kind != "plain text"
            or paragraph.layout_class <= 1
            or segments[paragraph_id].count(marker) != 1
        ):
            continue
        if any(
            not _is_non_math_text_font(ch.fontname)
            or _is_non_horizontal_text_matrix(ch.matrix)
            for ch in chars
        ):
            continue
        left, right = segments[paragraph_id].split(marker)
        if not left.strip() and not right.strip() and paragraph_id + 1 < len(segments):
            next_id = paragraph_id + 1
            following = paragraphs[next_id]
            if (
                following.region_kind == "plain text"
                and author.match(expand(segments[next_id]))
                and abs(following.y - paragraph.y) <= 0.25 * paragraph.size
                and -0.1 * paragraph.size
                <= following.x - paragraph.x1
                <= 1.5 * paragraph.size
            ):
                segments[next_id] = label + " " + segments[next_id]
                segments[paragraph_id] = ""
                following.x = paragraph.x
                following.x0 = min(following.x0, paragraph.x0)
                text_chars[next_id].extend(chars)
            continue
        if (
            author.match(expand(right))
            and reference_entry_score(expanded[paragraph_id]) >= 5
        ):
            separator = " " if left and not left[-1].isspace() else ""
            segments[paragraph_id] = left + separator + label + " " + right.lstrip()
            text_chars[paragraph_id].extend(chars)


def _merge_adjacent_reference_tail_lines(
    segments, formulas, formula_paragraphs, paragraphs, text_chars
):
    """Rejoin a bibliography entry split by a detector into adjacent lines."""
    from pdf2zh.reading_flow import _has_reference_terminal
    from pdf2zh.translation_policy import find_reference_markers

    expanded = lambda text: _FORMULA_MARKER_RE.sub(
        lambda m: _reconstruct_italic_run(formulas[int(m[1])]), text
    )
    for pid, source in enumerate(segments):
        before = paragraphs[pid]
        if (
            before.region_kind != "plain text"
            or reference_entry_score(expanded(source)) < 3
            or _has_reference_terminal(expanded(source))
        ):
            continue
        nxt = next(
            (j for j in range(pid + 1, len(segments)) if segments[j].strip()), None
        )
        if nxt is None:
            continue
        following = segments[nxt]
        after = paragraphs[nxt]
        markers = find_reference_markers(following)
        prefix = following[: markers[0].start] if markers else following
        if (
            after.region_kind != "plain text"
            or re.match(r"\s*(?:\[\d+\]|\(\d+\)|\d+[.)])", following)
            or not _has_reference_terminal(expanded(prefix))
            or len(prefix) > 700
            or abs(before.size - after.size) > 0.1 * before.size
            or not -0.2 * before.size <= before.y0 - after.y1 <= 2 * before.size
            or not -before.size <= after.x0 - before.x0 <= 3 * before.size
        ):
            continue
        segments[pid] = source.rstrip() + " " + following.lstrip()
        segments[nxt] = ""
        before.y0 = min(before.y0, after.y0)
        before.x1 = max(before.x1, after.x1)
        before.break_offsets.extend(len(source) + 1 + o for o in after.break_offsets)
        text_chars[pid].extend(text_chars[nxt])
        text_chars[nxt] = []
        for i, owner in enumerate(formula_paragraphs):
            if owner == nxt:
                formula_paragraphs[i] = pid
        return True
    return False


def _release_bold_chemical_names(
    segments, formulas, formula_paragraphs, paragraphs, text_chars
):
    """Recover systematic names in bold compound headings, not spectral data.

    Chemistry publishers style the whole IUPAC name in a bold text font. A
    closing parenthesis can start a protected run and swallow its suffix. Only
    the name before its compound-number label (or an entire bold name line)
    qualifies; mixed-font NMR units and actual equations remain protected.
    """
    stems = re.compile(
        r"amino|methyl|ethyl|chloro|bromo|fluoro|hydroxy|pyrrolo|pyrimidi|pyrazino|carboxylate|thiazol|phenyl|butyl|benz",
        re.I,
    )
    allowed = re.compile(r"[A-Za-z0-9\s(),.\[\]:/'’′″−–\-]+")

    def bold_text(index):
        chars = formulas[index]
        visible = [char for char in chars if char.get_text().strip()]
        if not visible or any(
            getattr(char, "_pdf2zh_layout_class", 0) == 0
            or not _PROSE_BOLD_FONT_RE.search(_font_name(char.fontname))
            or _is_non_horizontal_text_matrix(char.matrix)
            for char in visible
        ):
            return None
        value = _reconstruct_italic_run(chars)
        return value if allowed.fullmatch(value) else None

    def expand_bold(text):
        return _FORMULA_MARKER_RE.sub(
            lambda match: bold_text(int(match[1])) or match[0], text
        )

    def merge_heading(before_id, after_id, leading_text):
        before, after = paragraphs[before_id], paragraphs[after_id]
        tail = segments[after_id]
        leading = leading_text.rstrip()
        separator = "" if leading.endswith("-") else " "
        prefix = leading + separator
        stripped = len(tail) - len(tail.lstrip())
        segments[after_id] = prefix + tail.lstrip()
        segments[before_id] = ""
        after.x, after.y = before.x, before.y
        after.x0 = min(before.x0, after.x0)
        after.x1 = max(before.x1, after.x1)
        after.y0 = min(before.y0, after.y0)
        after.y1 = max(before.y1, after.y1)
        after.break_offsets = [
            len(prefix) + offset - stripped for offset in after.break_offsets
        ]
        text_chars[after_id].extend(text_chars[before_id])
        text_chars[before_id] = []
        for index, owner in enumerate(formula_paragraphs):
            if owner == before_id:
                formula_paragraphs[index] = after_id
                text_chars[after_id].extend(formulas[index])

    # Some Word PDFs split a bold-italic alkyl prefix into a separate formula
    # paragraph even though the compound name starts on the very same baseline.
    # Recover only a closed prefix vocabulary beside a numbered chemical name,
    # never a structure/diagram glyph or an unrelated next line.
    for pid in range(len(segments) - 1):
        marker = _FORMULA_MARKER_RE.fullmatch(segments[pid].strip())
        if marker is None:
            continue
        index = int(marker[1])
        prefix = bold_text(index)
        before, after = paragraphs[pid], paragraphs[pid + 1]
        next_name = expand_bold(segments[pid + 1]).strip()
        label = re.search(r"\(\d{1,3}[a-z]?\)\.", next_name[:350])
        chemical_name = next_name[: label.end()] if label else next_name
        if (
            prefix is None
            or re.fullmatch(r"(?:tert|sec)-butyl", prefix, re.I) is None
            or formula_paragraphs[index] != pid
            or before.layout_class <= 1
            or after.layout_class != before.layout_class
            or before.region_kind not in {"plain text", "title", "running_header"}
            or after.region_kind not in {"plain text", "title"}
            or before.page_id != after.page_id
            or abs(before.size - after.size) > 0.1 * before.size
            or abs(before.y - after.y) > 0.15 * before.size
            or not -0.1 * before.size <= after.x - before.x1 <= 0.6 * before.size
            or re.match(r"(?:\d|[NOS]-)", chemical_name) is None
            or len(stems.findall(chemical_name)) < 2
            or not allowed.fullmatch(chemical_name)
        ):
            continue
        merge_heading(pid, pid + 1, prefix)

    for pid, source in enumerate(segments):
        if paragraphs[pid].region_kind not in {"plain text", "title", ""}:
            continue
        candidates = {}
        for match in _FORMULA_MARKER_RE.finditer(source):
            index = int(match[1])
            chars = formulas[index]
            if not chars or formula_paragraphs[index] != pid:
                continue
            if any(
                not _PROSE_BOLD_FONT_RE.search(_font_name(c.fontname))
                or _is_non_horizontal_text_matrix(c.matrix)
                for c in chars
            ):
                continue
            value = _reconstruct_italic_run(chars)
            if allowed.fullmatch(value):
                candidates[index] = value
        if not candidates:
            continue
        expanded = _FORMULA_MARKER_RE.sub(
            lambda m: candidates.get(int(m[1]), m[0]), source
        )
        label = re.search(r"\(\d{1,3}[a-z]?\)\.", expanded)
        if label is None and candidates:
            # A title detector can end a chemical name one line before its
            # compound number, assigning the continuation to body text. The
            # number and same-column geometry prove the heading's boundary.
            next_id = pid + 1
            while (
                next_id < min(len(segments), pid + 4) and not segments[next_id].strip()
            ):
                next_id += 1
            if next_id < len(segments):
                before, after = paragraphs[pid], paragraphs[next_id]
                continuation = segments[next_id].lstrip()
                following_label = re.match(
                    r"(?:(?:carboxylic\s+acid|carboxylate|carbamate)\s+)?"
                    r"\(\d{1,3}[a-z]?\)\.",
                    continuation,
                    re.I,
                )
                if (
                    following_label
                    and before.layout_class > 1
                    and after.layout_class > 1
                    and before.region_kind in {"plain text", "title"}
                    and after.region_kind in {"plain text", "title"}
                    and before.page_id == after.page_id
                    and abs(before.size - after.size) <= 0.1 * before.size
                    and 0.8 * before.size <= before.y - after.y <= 1.8 * before.size
                    and abs(before.x0 - after.x0) <= 0.5 * before.size
                    and re.match(r"\s*(?:(?:tert|sec)-butyl\s+|\d[-(])", expanded, re.I)
                    and len(stems.findall(expanded)) >= 2
                    and allowed.fullmatch(expanded)
                    and all(bold_text(index) is not None for index in candidates)
                ):
                    merge_heading(pid, next_id, expanded)
                    continue
        name = expanded[: label.end()] if label else expanded
        if (
            len(stems.findall(name)) < 2
            or not re.search(r"\d", name)
            or not allowed.fullmatch(name)
            or (label is None and not _FORMULA_MARKER_RE.fullmatch(source.strip()))
        ):
            continue
        cursor = 0
        pieces = []
        for match in _FORMULA_MARKER_RE.finditer(source):
            index = int(match[1])
            before = _FORMULA_MARKER_RE.sub(
                lambda m: candidates.get(int(m[1]), m[0]), source[: match.start()]
            )
            value = candidates.get(index)
            pieces.append(source[cursor : match.start()])
            if value is not None and (label is None or len(before) < label.end()):
                pieces.append(value)
                text_chars[pid].extend(formulas[index])
            else:
                pieces.append(match[0])
            cursor = match.end()
        pieces.append(source[cursor:])
        segments[pid] = "".join(pieces)
    for pid in range(len(segments) - 1):
        first, second = segments[pid], segments[pid + 1]
        before, after = paragraphs[pid], paragraphs[pid + 1]
        if (
            not first.rstrip().endswith("-")
            or len(stems.findall(first)) < 2
            or not allowed.fullmatch(first)
            or not re.match(
                r"(?:pyrrolo|pyrimidi|pyrazino|thiazol|phenyl|benz)", second, re.I
            )
            or not re.search(r"\(\d{1,3}[a-z]?\)\.", second[:300])
            or before.page_id != after.page_id
            or before.layout_class != after.layout_class
            or abs(before.size - after.size) > 0.1 * before.size
            or not -0.2 * before.size <= before.y0 - after.y1 <= before.size
            or min(before.x1, after.x1) - max(before.x0, after.x0)
            < 0.8 * min(before.x1 - before.x0, after.x1 - after.x0)
        ):
            continue
        segments[pid + 1] = first.rstrip() + second.lstrip()
        segments[pid] = ""
        after.x, after.y = before.x, before.y
        after.x0 = min(before.x0, after.x0)
        after.x1 = max(before.x1, after.x1)
        after.y1 = max(before.y1, after.y1)
        after.break_offsets = [len(first) + o for o in after.break_offsets]
        text_chars[pid + 1].extend(text_chars[pid])
        text_chars[pid] = []
        for index, owner in enumerate(formula_paragraphs):
            if owner == pid:
                formula_paragraphs[index] = pid + 1


def _styled_bibliography_parts(text, paragraph, formulas, proceedings=()):
    if paragraph.region_kind != "plain text":
        return ()
    # The italic work can occupy a pair of protected rows between a
    # numbered byline and a complete journal/volume/page/year locator.
    divided = re.fullmatch(
        r"(\[\d{1,3}\]\s+(?:[A-Z]\.\s*){1,4}[A-ZÀ-Þ][\w’'-]{1,47},\s+"
        r"(?:(?:(?:and\s+)?(?:[A-Z]\.\s*){1,4}[A-ZÀ-Þ][\w’'-]{1,47}),\s+){0,30})"
        r"(?P<title>\{v\d+\}(?:\s*\{v\d+\}){1,4})"
        r"(?P<tail>,\s+(?:[A-Z][a-z]{0,10}\.\s+){2,7}(?:[A-Z]\s+)?\{v\d+\}[^;]{0,38}\.)\s*",
        text,
    )
    if divided:
        ids = [int(m[1]) for m in _FORMULA_MARKER_RE.finditer(divided["title"])]
        volume = re.search(r"\{v(\d+)\}", divided["tail"])
        if (
            volume
            and int(volume[1]) < len(formulas)
            and all(
                i < len(formulas)
                and formulas[i]
                and all(
                    not _is_non_horizontal_text_matrix(c.matrix) for c in formulas[i]
                )
                for i in ids
            )
        ):
            fields = divided["tail"][volume.start() :].replace(
                volume[0], "".join(c.get_text() for c in formulas[int(volume[1])]), 1
            )
            title = " ".join(_reconstruct_italic_run(formulas[i]).strip() for i in ids)
            if (
                re.fullmatch(r"\d{1,5},\s*\d{1,9}\s*\((?:19|20)\d\d\)\.", fields)
                and re.fullmatch(r"[A-Z][A-Za-zÀ-öø-ÿ ,:’'-]{10,220}", title)
                and len(re.findall(r"\b[a-zA-Z]{3,}\b", title)) >= 4
            ):
                return (
                    SegmentPart(ROLE_PRESERVE, divided[1]),
                    SegmentPart(ROLE_TRANSLATE, title),
                    SegmentPart(ROLE_PRESERVE, text[divided.start("tail") :]),
                )
    quoted = proceedings or quoted_catalogue_records(text)
    if quoted:
        result = []
        for start, left, right, end, expand in quoted:
            if left == right:
                result.append(
                    SegmentPart(ROLE_PRESERVE, text[start:end], break_before=start > 0)
                )
                continue
            title = text[left:right]
            if expand:
                ids = [int(m[1]) for m in _FORMULA_MARKER_RE.finditer(title)]
                if any(i >= len(formulas) or not formulas[i] for i in ids):
                    return ()
                title = _FORMULA_MARKER_RE.sub(
                    lambda m: _reconstruct_italic_run(formulas[int(m[1])]), title
                )
                if not re.search(r"[a-z]{3,}\s+[A-Za-z]{2,}", title):
                    return ()
            result.extend(
                (
                    SegmentPart(
                        ROLE_PRESERVE, text[start:left], break_before=start > 0
                    ),
                    SegmentPart(ROLE_TRANSLATE, title),
                    SegmentPart(ROLE_PRESERVE, text[right:end]),
                )
            )
        return tuple(result)
    records = styled_publication_records(text, paragraph.break_offsets)
    parts = []
    for start, left, right, end, book in records:
        if not book:
            parts.append(
                SegmentPart(ROLE_PRESERVE, text[start:end], break_before=start > 0)
            )
            continue
        title = ""
        for match in _FORMULA_MARKER_RE.finditer(text, left, right):
            index = int(match[1])
            if index >= len(formulas) or not formulas[index]:
                return ()
            words = _reconstruct_italic_run(formulas[index])
            if title.endswith("-") and words[:1].islower():
                title = title[:-1] + words
            else:
                title = (title + " " + words).strip()
        if len(re.findall(r"[a-z]{3,}", title)) < 2:
            return ()
        parts.extend(
            (
                SegmentPart(ROLE_PRESERVE, text[start:left], break_before=start > 0),
                SegmentPart(ROLE_TRANSLATE, title),
                SegmentPart(ROLE_PRESERVE, text[right:end]),
            )
        )
    return tuple(parts)


def _release_runin_labels(texts, formulas, owners, paragraphs, chars):
    """Expose a short sentence-case label preceding prose on the same row."""
    for pid in range(len(paragraphs) - 1):
        heading, body = paragraphs[pid : pid + 2]
        if (
            heading.region_kind != "plain text"
            or body.region_kind != "plain text"
            or heading.layout_class != body.layout_class
            or heading.layout_class <= 1
            or not (match := _FORMULA_MARKER_RE.fullmatch(texts[pid].strip()))
            or len(re.findall(r"\b[a-z]{3,}\b", texts[pid + 1])) < 4
            or not re.match(r"^\s*[A-Z]", texts[pid + 1])
        ):
            continue
        em = body.size
        fid = int(match[1])
        if (
            fid >= len(formulas)
            or owners[fid] != pid
            or not 0.75 * em <= heading.size <= 1.25 * em
            or not 0.35 * em <= body.x - heading.x1 <= 1.8 * em
            or not -0.2 * em <= heading.x0 - body.x0 <= 2.5 * em
            or abs(heading.y - body.y) > 0.15 * em
            or heading.y1 - heading.y0 > 1.25 * em
        ):
            continue
        glyphs = formulas[fid]
        if not all(
            (
                _is_non_math_text_font(ch.fontname)
                or re.fullmatch(r"AdvP[0-9A-F]{4,6}", _font_name(ch.fontname), re.I)
            )
            and not _is_non_horizontal_text_matrix(ch.matrix)
            for ch in glyphs
        ):
            continue
        text = _reconstruct_italic_run(glyphs)
        if not re.fullmatch(
            r"[A-Z][a-z]{2,24}(?:,?\s+[a-z-]{2,24}){0,6}\.", text
        ) or re.search(r"\bet al\.$", text):
            continue
        texts[pid] = text
        heading.region_kind = "formula_prose"
        heading.brk = False
        chars[pid].extend(glyphs)


def _centered_cell_continuation(texts, paragraphs, first):
    """Identify a second line of a centered noun phrase or count heading."""
    head = texts[first].strip()
    count_header = bool(
        re.fullmatch(r"(?:Number|Count|Total|Fraction|Percentage) of", head)
    )
    if not count_header and not (
        re.fullmatch(r"[А-ЯЁа-яё]{3,}(?:\s+[а-яё]{1,32}){0,5}", head)
        and (head[0].isupper() or re.search(r"(?:ость|ение|ство|ция)$", head))
    ):
        return None
    cell = paragraphs[first]
    em = cell.size
    # A definition can start with an equation and an em dash, carried by
    # one or more separate atoms. Measure the full row for alignment only.
    left = cell.x0
    for i in range(first - 1, max(-1, first - 6), -1):
        part = paragraphs[i]
        if (
            not re.fullmatch(r"(?:\{v\d+\}[ ,]*)+", texts[i].strip())
            or abs(part.y0 - cell.y0) > 0.33 * em
            or not -0.2 * em <= left - part.x1 <= 0.9 * em
            or part.layout_class not in (0, cell.layout_class)
        ):
            break
        left = part.x0
    for j in range(first + 1, min(first + 8, len(texts))):
        other = paragraphs[j]
        if not texts[j].strip() or other.x0 > cell.x1 + em or other.x1 < cell.x0 - em:
            continue
        if (
            count_header
            and other.layout_class == cell.layout_class
            and other.region_kind == "table_cell"
            and abs(other.x1 - cell.x1) < 0.25 * em
            and 0.92 * em < cell.y0 - other.y0 < 1.5 * em
            and re.fullmatch(r"[a-z]{3,28}", texts[j].strip())
        ):
            return j
        if (
            other.region_kind == "table_cell"
            and abs(cell.size - other.size) < 0.1 * em
            and 0.92 * em < cell.y0 - other.y0 < 1.45 * em
            and abs(other.x1 + other.x0 - cell.x1 - left) < 0.6 * em
            and left <= other.x0
            and other.x1 <= cell.x1
            and re.fullmatch(
                r"[а-яё]{4,35}(?:\s+(?:[а-яё]+|\d+\{v\d+\}[а-яё]+)){0,3}",
                texts[j].strip(),
            )
        ):
            return j
        break
    return None


def _restore_split_prose_suffixes(texts, paragraphs, formulas, owners, chars, spelling):
    """Reattach a body-font word ending mistaken for an inline math run."""
    words = getattr(spelling, "ordinary_words", ())
    if not words:
        return
    for i, run in enumerate(formulas):
        if not 3 <= len(run) <= 20:
            continue
        suffix = "".join(c.get_text() for c in run)
        if not re.fullmatch(r"[a-z]{3,20}", suffix):
            continue
        pid = owners[i]
        mark = f"{{v{i}}}"
        if paragraphs[pid].region_kind != "plain text" or texts[pid].count(mark) != 1:
            continue
        before, after = texts[pid].split(mark)
        stem = re.search(r"\b[a-z]{3,20}$", before)
        if (
            not stem
            or stem[0] + suffix not in words
            or not re.match(r"\s+[a-z]{2,}", after)
        ):
            continue
        first = run[0]
        if not _is_non_math_text_font(first.fontname) or _is_prose_italic_font(
            first.fontname
        ):
            continue
        adjacent = [
            ch
            for ch in chars[pid]
            if ch.get_text() == stem[0][-1]
            and abs(ch.x1 - first.x0) < 0.12 * first.size
            and abs(_char_baseline(ch) - _char_baseline(first)) < 0.08 * first.size
        ]
        if len(adjacent) != 1 or not all(
            c.fontname == first.fontname
            and abs(c.size - first.size) < 0.05 * first.size
            and abs(_char_baseline(c) - _char_baseline(first)) < 0.08 * first.size
            and not _is_non_horizontal_text_matrix(c.matrix)
            for c in [*adjacent, *run]
        ):
            continue
        texts[pid] = before + suffix + after
        chars[pid].extend(run)
        paragraphs[pid].break_offsets = [
            n + len(suffix) - len(mark) if n >= len(before) + len(mark) else n
            for n in paragraphs[pid].break_offsets
        ]


def _group_layered_products(texts, paragraphs, formulas, owners, lines, all_chars):
    """Keep overprinted operator products and their numeric indices together.

    Some publishers paint all letters first, then punctuation and finally
    the numbers, including a stacked coefficient to the left. Verify the
    pairing by position. The original glyphs remain in source coordinates.
    """
    pattern = re.compile(r"\{v(\d+)\}\(\s*…\s*\{v(\d+)\}\s*…\{v(\d+)\}")
    for pid, text in enumerate(texts):
        if "…" not in text or paragraphs[pid].region_kind != "plain text":
            continue
        for match in reversed(list(pattern.finditer(text))):
            ids = [int(n) for n in match.groups()]
            if len(set(ids)) != 3 or any(
                i >= len(formulas)
                or owners[i] != pid
                or lines[i]
                or text.count(f"{{v{i}}}") != 1
                for i in ids
            ):
                continue
            bases, sign, tail = (formulas[i] for i in ids)
            if not (
                4 <= len(bases) <= 16
                and all(re.fullmatch("[A-Z]", c.get_text()) for c in bases)
                and len(sign) == 1
                and sign[0].get_text() in {"+", "−", "-"}
                and len(tail) == len(bases) + 3
                and tail[0].get_text() == ")"
                and all(c.get_text().isdigit() for c in tail[1:])
            ):
                continue
            start = bases[0].x0
            em = bases[0].size
            base = _char_baseline(bases[0])
            if not em or not all(
                abs(_char_baseline(c) - base) < 0.14 * em
                and abs(c.size - em) < 0.14 * em
                for c in [*bases, *sign, tail[0]]
            ):
                continue
            # Exactly one lowered digit per letter, plus a separate
            # centered numerator and denominator before the left bracket.
            if not all(
                -0.22 * em < d.x0 - c.x1 < 0.24 * em
                and 0.1 * em < base - _char_baseline(d) < 0.58 * em
                and d.size < 0.84 * em
                for c, d in zip(bases, tail[3:], strict=True)
            ):
                continue
            num, den = tail[1:3]
            if not (
                start - 2.5 * em < num.x0 < start
                and start - 2.5 * em < den.x0 < start
                and 0.24 * em < _char_baseline(num) - base < em
                and 0.2 * em < base - _char_baseline(den) < em
            ):
                continue
            punctuation = sorted(
                (
                    ch
                    for ch in all_chars
                    if ch.get_text() in {"(", "…"}
                    and start - 0.85 * em < ch.x0 < tail[0].x0
                    and abs(_char_baseline(ch) - base) < 0.1 * em
                ),
                key=lambda ch: ch.x0,
            )
            if (
                len(punctuation) != 3
                or "".join(ch.get_text() for ch in punctuation) != "(……"
            ):
                continue
            if (
                not punctuation[0].x0
                < start
                < punctuation[1].x0
                < sign[0].x0
                < bases[-1].x0
                < punctuation[2].x0
            ):
                continue
            joint = [*bases, *punctuation, *sign, *tail]
            if any(
                _is_non_horizontal_text_matrix(ch.matrix)
                or getattr(ch, "_pdf2zh_layout_class", None) == 0
                for ch in joint
            ):
                continue
            formulas[ids[0]] = joint
            token = f"{{v{ids[0]}}}"
            texts[pid] = texts[pid][: match.start()] + token + texts[pid][match.end() :]
            paragraphs[pid].break_offsets = [
                n + len(token) - len(match[0]) if n >= match.end() else n
                for n in paragraphs[pid].break_offsets
                if not match.start() < n < match.end()
            ]


def _reunite_short_column_leadins(texts, paragraphs, width):
    """Move a truncated sentence opening to its second-column continuation.

    On a shortened final page, a sentence can start far above the bottom
    margin. Require a repeated complete word, matching body columns and
    only a short grammatical subject before its hyphenated prefix.
    """
    for i in range(len(texts) - 1):
        left, right = texts[i], texts[i + 1]
        prefix = re.search(r"(?<=[.!?])\s+(We|They|It|This)\s+([a-z]{2,8})-\s*$", left)
        suffix = re.match(r"^\s*([a-z]{3,18})\s+[a-z]", right)
        if not prefix or not suffix:
            continue
        word = prefix[2] + suffix[1]
        if not re.search(r"\b" + re.escape(word) + r"\b", left[: prefix.start()], re.I):
            continue
        p, q = paragraphs[i : i + 2]
        if not (
            p.region_kind == q.region_kind == "plain text"
            and 0 < p.size
            and p.x1 < width * 0.5 < q.x0
            and q.x0 - p.x1 < 5 * p.size
            and p.x1 - p.x0 > width * 0.3
            and abs(p.x1 - p.x0 - q.x1 + q.x0) < 3 * p.size
            and abs(q.size - p.size) < 0.12 * p.size
            and q.y1 - p.y1 > 4 * p.size
            and not any(
                k not in {i, i + 1}
                and s.region_kind == "plain text"
                and s.x0 < p.x1
                and s.x1 > p.x0
                and s.y1 < p.y0
                and texts[k].strip()
                for k, s in enumerate(paragraphs)
            )
        ):
            continue
        head = prefix[1] + " " + prefix[2]
        texts[i] = left[: prefix.start()].rstrip()
        texts[i + 1] = head + right.lstrip()
        p.break_offsets = [n for n in p.break_offsets if n < len(texts[i])]
        q.break_offsets = [
            n + len(head) - (len(right) - len(right.lstrip())) for n in q.break_offsets
        ]


def _join_column_label_endings(texts, paragraphs, width):
    """Reunite a hyphenated lead-in and a detached end before a numbered list."""
    for i in range(1, len(texts) - 1):
        tail = re.fullmatch(r"([a-z]{4,22}):", texts[i].strip())
        if not tail:
            continue
        start = re.search(r"\b([a-z]{2,12})-\s*$", texts[i - 1])
        if not start or not re.match(r"^\s*1\.\s+[A-Z]", texts[i + 1]):
            continue
        left, right = paragraphs[i - 1], paragraphs[i]
        size = left.size
        if (
            left.region_kind != "plain text"
            or right.region_kind not in {"title", "plain text"}
            or not left.x1 < width * 0.51 < right.x0
            or abs(right.size - size) > 0.13 * size
            or right.y0 - left.y0 < 3 * size
            or len(texts[i - 1].split()) < 5
        ):
            continue
        word = start[1] + tail[1]
        if not any(
            re.search(r"\b" + re.escape(word) + r"\b", item, re.I)
            for item in texts[: i - 1]
            if item
        ):
            continue
        texts[i - 1] = texts[i - 1][: start.start()] + word + ":"
        texts[i] = ""


def _bridge_image_row_words(texts, paragraphs, spelling):
    """Keep a word whole across a line ending beside a bitmap formula.

    The bitmap and each adjacent text box retain their positions. Never
    move numbers or units across an opaque prefix such as a scanned μ.
    """
    if spelling is None:
        return
    for i, (left, right) in enumerate(zip(paragraphs, paragraphs[1:])):
        kinds = {left.region_kind, right.region_kind}
        if "formula_prose" not in kinds or not kinds <= {"plain text", "formula_prose"}:
            continue
        head = re.search(r"(?<![\w-])([a-z]{2,17})-\s*$", texts[i])
        tail = re.match(r"\s*([a-z]{3,18})\b", texts[i + 1])
        if not head or not tail:
            continue
        em = left.size
        if (
            em <= 0
            or abs(right.size - em) > 0.08 * em
            or not 0.75 * em < left.y0 - right.y1 + right.size < 1.65 * em
            or left.x1 - right.x0 < 5 * em
            or left.x1 - right.x0 > 52 * em
            or right.x0 > left.x0 + 0.2 * em
        ):
            continue
        word = head[1] + tail[1]
        if f"{head[1]}-{tail[1]}" in spelling.hyphenated_words or (
            word not in spelling.ordinary_words
            and not (
                len(head[1]) >= 4
                and head[1].endswith("a")
                and tail[1] in {"tion", "tions"}
            )
        ):
            continue
        old_size = len(texts[i + 1])
        texts[i] = texts[i][: head.start()].rstrip()
        texts[i + 1] = head[1] + texts[i + 1].lstrip()
        left.break_offsets = [x for x in left.break_offsets if x < len(texts[i])]
        delta = len(texts[i + 1]) - old_size
        right.break_offsets = [x + delta for x in right.break_offsets]


def _table_label_right_limits(texts, paragraphs, formula_texts, rules):
    """Allow left-aligned labels to share the actual width of their column.

    Require multiple rows followed by aligned arrays of preserved numbers.
    A short label's ink width is not the edge of a cell. Always stop before
    any vertical ruling or content on that baseline.
    """
    rows = []
    for i, (cell, following) in enumerate(zip(paragraphs, paragraphs[1:])):
        if (
            cell.region_kind != "table_cell"
            or cell.size <= 0
            or following.layout_class != 0
            or cell.y1 - cell.y0 > 1.25 * cell.size
            or not -3.0 * cell.size < following.y0 - cell.y0 <= 0.15 * cell.size
            or abs(following.y1 - cell.y1) > 0.15 * cell.size
            or following.x0 - cell.x1 < 0.8 * cell.size
            or following.x1 - following.x0 < 5 * cell.size
            or not re.fullmatch(r"[\w .%+/()-]{3,60}", texts[i].strip())
        ):
            continue
        marker = re.fullmatch(r"\{v(\d+)\}", texts[i + 1].strip())
        if not marker or int(marker[1]) >= len(formula_texts):
            continue
        data = formula_texts[int(marker[1])]
        if re.fullmatch(r"[\d .±%−+\-–]+", data) and len(re.findall(r"\d", data)) >= 4:
            rows.append((i, cell, following))
    result = {}
    for i, cell, data in rows:
        em = cell.size
        limits = [
            other_data.x0
            for j, other, other_data in rows
            if abs(cell.x0 - other.x0) < 0.25 * em
            and abs(data.x0 - other_data.x0) < em
            and abs(cell.size - other.size) < 0.1 * em
            and abs(cell.y0 - other.y0) < 12 * em
        ]
        if len(limits) < 3:
            continue
        edge = min(limits) - 0.65 * em
        for obj in rules:
            if (
                cell.x1 < obj.x0 < edge + 0.3 * em
                and obj.y0 < cell.y1 - 0.15 * em
                and obj.y1 > cell.y0 + 0.15 * em
            ):
                edge = min(edge, obj.x0 - 0.35 * em)
        if edge > cell.x1 + 0.2 * em:
            result[i] = edge
    return result


def _join_wrapped_cell_text(texts, owners, paragraphs, chars):
    """Keep a hanging continuation attached to an unfinished table label."""
    for first, cell in enumerate(paragraphs):
        if (
            cell.region_kind != "table_cell"
            or not texts[first].strip()
            or cell.size <= 0
        ):
            continue
        # Require an incomplete grammatical phrase, a matching type size,
        # a small hanging indent, and no intervening cell in reading order.
        second = _centered_cell_continuation(texts, paragraphs, first)
        for index in (
            [second]
            if second is not None
            else range(first + 1, min(first + 5, len(texts)))
        ):
            other = paragraphs[index]
            em = cell.size
            connector = re.search(
                r"\b(?:of|and|or|with|to|by|the|for|in)\s*$", texts[first]
            ) or re.match(r"^\s*(?:and|or|with|for|from)\s+[a-z]", texts[index])
            hanging = (
                index > first + 1
                and abs(other.x0 - paragraphs[first + 1].x0) < 0.2 * em
                and re.search(r"\b(?:and|or)\s+[a-z]+\s*$", texts[first])
                and re.fullmatch(r"[a-z]{4,28}\s*", texts[index])
            )
            # In a centered definition column the continuation may be
            # indented by a few more ems than a left-aligned hanging cell.
            cyrillic = (
                index == first + 1
                and re.search(r"[а-яё]{3,}", texts[first])
                and re.search(
                    r"\b(?:к|из|с|при|для|по|от|в|на|измерении)\s*$", texts[first]
                )
                and re.match(r"\s*[а-яё]{3,}", texts[index])
                and 0 <= other.x0 - cell.x0 <= 3.1 * em
                and other.x1 <= cell.x1 + 0.2 * em
                and 0.85 * em <= cell.y0 - other.y0 <= 1.7 * em
            )
            if (
                (
                    second is None
                    and (
                        not cyrillic
                        and not (
                            (connector or hanging)
                            and re.match(r"^\s*[a-z]{3,}", texts[index])
                            and 0.5 * em <= other.x0 - cell.x0 <= 1.55 * em
                            and 0.8 * em <= cell.y0 - other.y0 <= 1.5 * em
                        )
                        or cell.x1 - cell.x0 < 6 * em
                    )
                )
                or other.region_kind != "table_cell"
                or abs(other.size - em) > 0.13 * em
                or other.x1 > cell.x1 + 2 * em
            ):
                break
            prefix = texts[first].rstrip() + " "
            texts[first] = prefix + texts[index].lstrip()
            texts[index] = ""
            cell.break_offsets.append(len(prefix))
            cell.y0 = min(cell.y0, other.y0)
            cell.x1 = max(cell.x1, other.x1)
            cell.brk = True
            chars[first].extend(chars[index])
            chars[index] = []
            for i, owner in enumerate(owners):
                if owner == index:
                    owners[i] = first


def _release_error_axis_prefixes(texts, formulas, owners, paragraphs, chars):
    """Expose the axis of a hyphenated error term instead of a free token."""
    for i, run in enumerate(formulas):
        if (
            len(run) != 2
            or run[0].get_text() not in {"X", "Y", "Z"}
            or run[1].get_text() != "-"
        ):
            continue
        pid = owners[i]
        if paragraphs[pid].region_kind not in {
            "table_cell",
            "figure_caption",
            "plain text",
        }:
            continue
        marker = f"{{v{i}}}"
        if texts[pid].count(marker) != 1:
            continue
        left, right = texts[pid].split(marker)
        if not re.match(r"ошиб(?:к[а-я]*|ок)\b", right) or any(
            _is_non_horizontal_text_matrix(ch.matrix) for ch in run
        ):
            continue
        texts[pid] = left + run[0].get_text() + "-" + right
        chars[pid].extend(run)


def _join_compound_math_subjects(texts, formulas, rules, offsets, owners, paragraphs):
    """Reattach a leading variable to 'and <variable> are …' on the same line."""
    for i, left in enumerate(paragraphs[:-1]):
        match = _FORMULA_MARKER_RE.fullmatch(texts[i].strip())
        if not match or left.region_kind != "plain text" or left.layout_class <= 1:
            continue
        right = paragraphs[i + 1]
        rest = re.match(
            r"^\s*(?:and|or)\s+\{v(\d+)\}\s+(?:are|were|can|have|will|must|should)\s+[A-Za-z]{3,}",
            texts[i + 1],
        )
        em = right.size
        if (
            not rest
            or right.region_kind != left.region_kind
            or em <= 0
            or left.layout_class != right.layout_class
            or left.break_offsets
            or abs(left.size - em) > 0.12 * em
            or abs(left.y - right.y) > 0.15 * em
            or not 0 <= right.x - left.x1 <= 0.7 * em
        ):
            continue
        first, second = int(match[1]), int(rest[1])
        if (
            max(first, second) >= len(formulas)
            or owners[first] != i
            or owners[second] != i + 1
            or rules[first]
            or rules[second]
            or not 1 <= len(formulas[first]) <= 6
            or not 1 <= len(formulas[second]) <= 6
        ):
            continue
        if any(
            not run[0].get_text().isalpha()
            or not all(
                ch.get_text().isalnum()
                and not _is_non_horizontal_text_matrix(ch.matrix)
                for ch in run
            )
            for run in (formulas[first], formulas[second])
        ):
            continue
        prefix = match[0] + " "
        owners[first] = i + 1
        offsets[first] = formulas[first][0].y0 - right.y
        right.x = left.x
        right.x0 = min(left.x0, right.x0)
        right.break_offsets = [k + len(prefix) for k in right.break_offsets]
        texts[i + 1] = prefix + texts[i + 1]
        texts[i] = ""


def _restore_split_math_symbols(
    sources, targets, formulas, owners, chars, rules, origins, widths, offsets
):
    """Restore overprinted symbols split between prose and formula fragments.

    Some symbol fonts encode a left parenthesis as an eth, or paint a
    stretchable ket around an earlier run of italic letters. Use the actual
    glyphs only when the source, translated token order and geometry agree.
    Keep formula indices stable for all the other references on the page.
    """
    for i, run in enumerate(formulas):
        if not run or rules[i]:
            continue
        pid = owners[i]
        token = f"{{v{i}}}"
        source, target = sources[pid], targets[pid]
        if source.count(token) != 1 or target.count(token) != 1:
            continue
        first = run[0]
        em = first.size
        if em <= 0 or _is_non_horizontal_text_matrix(first.matrix):
            continue
        if (
            len(run) == 2
            and re.fullmatch(r"[a-zA-Z]", first.get_text())
            and run[1].get_text() == "-"
            and re.search(re.escape(token) + r"dimensional\b", source)
            and re.search(re.escape(token) + r"\s*维", target)
            and abs(run[1].y0 - first.y0) < 0.12 * em
        ):
            formulas[i] = run[:1]
            origins[i], widths[i] = _formula_horizontal_geometry(formulas[i])
            continue
        if (
            len(run) == 4
            and re.fullmatch(r"[a-z]-th", "".join(ch.get_text() for ch in run))
            and re.search(
                re.escape(token) + r"\s+(?:order|term|component|element)\b", source
            )
            and re.search(r"第\s*" + re.escape(token) + r"\s*[阶項项个個]", target)
            and all(abs(ch.y0 - first.y0) < 0.14 * em for ch in run)
        ):
            formulas[i] = run[:1]
            origins[i], widths[i] = _formula_horizontal_geometry(formulas[i])
            continue
        if "ð" + token in source and "ð" + token in target:
            close = [
                ch
                for ch in run
                if ch.get_text() == "Þ"
                and _font_name(ch.fontname) == "AdvMacMthSyN"
                and abs(ch.y0 - first.y0) < 0.12 * em
                and ch.x0 > first.x1
            ]
            if len(close) != 1:
                continue
            opening = [
                ch
                for ch in chars[pid]
                if ch.get_text() == "ð"
                and ch.fontname == close[0].fontname
                and abs(ch.size - em) < 0.05 * em
                and abs(ch.y0 - close[0].y0) < 0.08 * em
                and abs(ch.x1 - origins[i]) < 0.10 * em
                and not _is_non_horizontal_text_matrix(ch.matrix)
            ]
            if len(opening) != 1:
                continue
            formulas[i] = opening + run
            origins[i], widths[i] = _formula_horizontal_geometry(formulas[i])
            offsets[i] += opening[0].y0 - first.y0
            targets[pid] = target.replace("ð" + token, token, 1)
            continue
        if (
            len(run) != 3
            or i == 0
            or owners[i - 1] != pid
            or rules[i - 1]
            or len(formulas[i - 1]) != 1
            or _font_name(first.fontname) != "AdvP4C4E46"
            or [ch.get_text() for ch in run] != ["(cid:7)", "(cid:7)", "(cid:8)"]
            or any(ch.fontname != first.fontname for ch in run)
        ):
            continue
        left, lower, right = run
        start = formulas[i - 1][0]
        if (
            not re.fullmatch("[A-Za-z]", start.get_text())
            or abs(lower.x0 - left.x0) > 0.05 * em
            or not 0.3 * em < left.y0 - lower.y0 < 0.8 * em
            or abs(left.y0 - right.y0) > 0.12 * em
            or not 0.5 * em < left.y0 - start.y0 < 1.15 * em
            or abs(start.x0 - left.x1) > 0.10 * em
            or not 0.8 * em < right.x0 - left.x1 < 2.8 * em
        ):
            continue
        middle = sorted(
            [
                ch
                for ch in chars[pid]
                if start.x1 - 0.08 * em <= ch.x0
                and ch.x1 <= right.x0 + 0.08 * em
                and abs(ch.y0 - start.y0) < 0.13 * em
            ],
            key=lambda ch: ch.x0,
        )
        if len(middle) != 2:
            continue
        sep, end = middle
        if (
            _font_name(sep.fontname) != "AdvP4C4E51"
            or sep.get_text() != ";"
            or end.fontname != start.fontname
            or not re.fullmatch("[A-Za-z]", end.get_text())
            or abs(end.x1 - right.x0) > 0.16 * em
            or any(
                abs(ch.size - em) > 0.06 * em
                or _is_non_horizontal_text_matrix(ch.matrix)
                for ch in [start, *middle, lower, right]
            )
            or any(abs(b.x0 - a.x1) > 0.3 * em for a, b in [(start, sep), (sep, end)])
        ):
            continue
        prev = f"{{v{i-1}}}"
        prefix = (
            re.escape(prev + ";" + end.get_text())
            + r"[ \t]*(?="
            + re.escape(token)
            + ")"
        )
        if not all(
            t.count(prev) == 1 and re.search(prefix, t) for t in (source, target)
        ):
            continue
        formulas[i] = [left, lower, start, sep, end, right]
        offsets[i] = offsets[i - 1] + left.y0 - start.y0
        origins[i], widths[i] = _formula_horizontal_geometry(formulas[i])
        targets[pid] = re.sub(prefix, "", target, count=1)


def _restore_enclosed_state_labels(sources, targets, formulas, owners, chars):
    """Keep a basis state number inside its Dirac brackets after reflow.

    A publisher may draw the number in the body font, then overlay both
    delimiters with one symbol font. The geometric gap is an exact slot,
    not an invitation to guess a missing digit. Only move the source glyph
    if the same numeral immediately precedes the same token on both sides.
    """
    for index, run in enumerate(formulas):
        if len(run) < 2:
            continue
        pid = owners[index]
        marker = f"{{v{index}}}"
        if sources[pid].count(marker) != 1 or targets[pid].count(marker) != 1:
            continue
        pair = None
        for pos, (left, right) in enumerate(zip(run, run[1:])):
            if left.fontname != right.fontname or left.size <= 0:
                continue
            delimiters = left.get_text() + right.get_text()
            if not (
                delimiters in {"|⟩", "|〉", "⟨|", "〈|"}
                or (
                    delimiters in {"ji", "hj"}
                    and _font_name(left.fontname)
                    in {"AdvP4C4E74", "AdvP40271B", "AdvMacMthSyN"}
                )
            ):
                continue
            em = left.size
            if not (
                abs(_char_baseline(left) - _char_baseline(right)) < 0.15 * em
                and 0.18 * em < right.x0 - left.x1 < 2.6 * em
                and not any(
                    _is_non_horizontal_text_matrix(c.matrix) for c in (left, right)
                )
            ):
                continue
            inner = sorted(
                [
                    c
                    for c in chars[pid]
                    if abs(_char_baseline(c) - _char_baseline(left)) < 0.16 * em
                    and left.x1 - 0.10 * em <= c.x0
                    and c.x1 <= right.x0 + 0.10 * em
                    and 0.85 * em <= c.size <= 1.15 * em
                ],
                key=lambda c: c.x0,
            )
            if not all(
                c.get_text() in "0123456789" and len(c.get_text()) == 1 for c in inner
            ):
                continue
            other = [
                (j, ch)
                for j, ch in enumerate(run)
                if j not in (pos, pos + 1)
                and left.x1 <= (ch.x0 + ch.x1) / 2 <= right.x0
                and abs(_char_baseline(ch) - _char_baseline(left)) < 0.16 * em
            ]
            complete = sorted(inner + [ch for _, ch in other], key=lambda ch: ch.x0)
            if not 1 <= len(complete) <= 6 or not re.fullmatch(
                r"\d{1,4}(?:[,;]\d{1,3})?", "".join(c.get_text() for c in complete)
            ):
                continue
            if (
                abs(complete[0].x0 - left.x1) > 0.14 * em
                or abs(right.x0 - complete[-1].x1) > 0.18 * em
                or any(
                    not -0.1 * em <= b.x0 - a.x1 <= 0.29 * em
                    for a, b in zip(complete, complete[1:])
                )
            ):
                continue
            if not inner:
                # The digit was painted first inside a superscripted
                # expression. Ordering by x only within this isolated
                # group also corrects extraction without moving ink.
                indexes = [pos, pos + 1] + [j for j, _ in other]
                if max(indexes) - min(indexes) + 1 == len(indexes):
                    run[min(indexes) : max(indexes) + 1] = [left, *complete, right]
                continue
            if other and (
                complete[0] is not inner[0]
                or not all(
                    abs(_char_baseline(c) - _char_baseline(left)) < 0.14 * em
                    for c in run
                )
            ):
                continue
            digits = "".join(c.get_text() for c in inner)
            prefix = r"(?<![\d.])" + digits + r"[ \t]*(?=" + re.escape(marker) + ")"
            if not (
                re.search(prefix, sources[pid]) and re.search(prefix, targets[pid])
            ):
                continue
            if pair is not None:
                pair = None
                break
            pair = (pos, inner, prefix)
        if pair is None:
            continue
        pos, inner, prefix = pair
        joined = run[: pos + 1] + inner + run[pos + 1 :]
        if all(
            abs(_char_baseline(c) - _char_baseline(joined[0])) < 0.14 * joined[0].size
            for c in joined
        ):
            joined.sort(key=lambda c: c.x0)
        formulas[index] = joined
        targets[pid] = re.sub(prefix, "", targets[pid], count=1)


def _join_wrapped_method_names(sources, targets, formulas, rules, owners, widths):
    """Reassemble a line-wrapped monospace name proven by a separate call.

    Never join a math subtraction or remove a hyphen just because the two
    pieces look alphabetic. The independent function call must agree with
    the full name, and both atoms must still be neighbours in the result.
    """
    pair = re.compile(r"\{v(\d+)\}\s+\{v(\d+)\}")
    names = None
    for pid, source in enumerate(sources):
        for match in pair.finditer(source):
            a, b = map(int, match.groups())
            if (
                a == b
                or max(a, b) >= len(formulas)
                or owners[a] != pid
                or owners[b] != pid
                or rules[a]
                or rules[b]
                or len(formulas[a]) < 4
                or len(formulas[b]) < 2
                or formulas[a][-1].get_text() not in {"-", "‐"}
            ):
                continue
            left, right = formulas[a], formulas[b]
            head, tail = left[0], right[0]
            em = head.size
            if (
                not re.search(
                    r"(?:ectt\d+|CMTT\d+|Courier(?:New)?|Mono)",
                    _font_name(head.fontname),
                    re.I,
                )
                or not 0.8 * em <= head.y0 - tail.y0 <= 1.9 * em
                or tail.x0 >= head.x0 - em
                or any(
                    ch.fontname != head.fontname
                    or abs(ch.size - em) > 0.05 * em
                    or _is_non_horizontal_text_matrix(ch.matrix)
                    or getattr(ch, "_pdf2zh_preserved_code", False)
                    for ch in left + right
                )
            ):
                continue
            name = "".join(c.get_text() for c in left[:-1] + right)
            if not re.fullmatch(r"[a-zA-Z_]\w{4,63}", name):
                continue
            if names is None:
                names = set()
                for run in formulas:
                    if any(c.get_text() == "(" for c in run):
                        names.update(
                            re.findall(
                                r"(?<!\w)([A-Za-z_]\w{4,63})\(",
                                "".join(c.get_text() for c in run),
                            )
                        )
            if name not in names:
                continue
            t1, t2 = f"{{v{a}}}", f"{{v{b}}}"
            target = targets[pid]
            pattern = re.escape(t1) + r"[ \t]*" + re.escape(t2)
            if (
                target.count(t1) != 1
                or target.count(t2) != 1
                or not re.search(pattern, target)
            ):
                continue
            dx = left[-1].x0 - tail.x0
            dy = head.y0 - tail.y0
            joined = left[:-1]
            for old in right:
                ch = copy(old)
                ch.set_bbox((old.x0 + dx, old.y0 + dy, old.x1 + dx, old.y1 + dy))
                joined.append(ch)
            formulas[a] = joined
            widths[a] = joined[-1].x1 - head.x0
            targets[pid] = re.sub(pattern, t1, target, count=1)


def _join_inline_note_math(texts, formulas, rules, offsets, owners, paragraphs, chars):
    """Reconnect an inline operator chain cut out of a numbered footnote.

    TeX large operators may sit in the mask for the display above the note.
    Require two pieces of the same physical note and a tightly spaced row of
    intervening math fragments. Never merge across rows or note boundaries.
    """
    for first, left in enumerate(paragraphs):
        if (
            left.region_kind != "footnote"
            or left.layout_class <= 1
            or not re.match(r"^\s*\d{1,3}\s*(?:[A-Z]|\{v\d+\})", texts[first])
            or not re.search(r"(?:\b[a-z]+|\{v\d+\})\s*$", texts[first])
        ):
            continue
        ids = []
        end = first + 1
        while end < len(texts) and len(ids) < 8:
            match = _FORMULA_MARKER_RE.fullmatch(texts[end].strip())
            if not match:
                break
            idx = int(match[1])
            if idx >= len(formulas) or owners[idx] != end or not formulas[idx]:
                break
            ids.append(idx)
            end += 1
        if len(ids) < 2 or end == len(texts):
            continue
        right = paragraphs[end]
        em = right.size
        if (
            em <= 0
            or right.layout_class != left.layout_class
            or right.region_kind != "footnote"
            or abs((left.y0 if left.break_offsets else left.y) - right.y) > 0.35 * em
            or abs(left.size - em) > 0.15 * em
            or not re.match(r"^\s*(?:[a-z]{2,}|a\s+[a-z]{3,})\b", texts[end])
        ):
            continue
        pieces = paragraphs[first + 1 : end]
        if any(
            p.layout_class not in {0, left.layout_class}
            or abs(p.y - right.y) > 0.9 * em
            or p.y1 - p.y0 > 1.9 * em
            for p in pieces
        ) or not any(p.layout_class == 0 for p in pieces):
            continue
        prior_edge = left.x1
        if left.break_offsets:
            # The paragraph's full width can come from an earlier line.
            # Measure the row immediately to the left of the split operator.
            prior = list(chars[first])
            for idx, owner in enumerate(owners):
                if owner == first:
                    prior.extend(formulas[idx])
            row = [ch for ch in prior if abs(ch.y0 - right.y) < 0.45 * em]
            if not row:
                continue
            prior_edge = max(ch.x1 for ch in row)
        edges = [prior_edge] + [p.x1 for p in pieces]
        starts = [p.x0 for p in pieces] + [right.x]
        if any(not -0.2 * em <= a - b <= 0.85 * em for a, b in zip(starts, edges)):
            continue
        combined = [ch for idx in ids for ch in formulas[idx]]
        if any(
            _is_non_horizontal_text_matrix(ch.matrix)
            or getattr(ch, "_pdf2zh_preserved_identity", False)
            for ch in combined
        ):
            continue
        anchor = ids[0]
        punctuation = ""
        if combined[-1].get_text() in {",", ";"} and _is_non_math_text_font(
            combined[-1].fontname
        ):
            final = combined.pop()
            chars[end].append(final)
            punctuation = final.get_text()
        formulas[anchor] = combined
        rules[anchor] = [line for idx in ids for line in rules[idx]]
        offsets[anchor] = combined[0].y0 - right.y
        owners[anchor] = end
        prefix = texts[first].rstrip() + f" {{v{anchor}}}" + punctuation + " "
        texts[end] = prefix + texts[end]
        right.break_offsets = list(left.break_offsets) + [
            len(prefix) + i for i in right.break_offsets
        ]
        right.x = left.x
        right.y = left.y
        right.x0 = min(left.x0, right.x0)
        right.x1 = max(left.x1, right.x1)
        right.brk = bool(right.break_offsets)
        right.y1 = max(right.y1, left.y1)
        for i in range(first, end):
            texts[i] = ""
            chars[end].extend(chars[i])
            chars[i] = []
            for idx, owner in enumerate(owners):
                if owner == i and idx not in ids:
                    owners[idx] = end


def _join_split_affiliation_rows(texts, paragraphs):
    """Keep a detached number, institution and country in the same line."""
    for i in range(1, len(texts) - 1):
        p, q, r = paragraphs[i - 1 : i + 2]
        if not q.affiliation_parts or not re.fullmatch(
            r"\d{1,2}", texts[i - 1].strip()
        ):
            continue
        country = re.search(r"\b([A-Z]{1,2})$", texts[i].rstrip())
        suffix = texts[i + 1].strip()
        if (
            not country
            or not re.fullmatch(r"[A-Z]{1,2}", suffix)
            or country[1] + suffix not in {"USA", "UK", "UAE", "PRC"}
            or not re.search(
                r"\b(?:University|Institute|Departments?|Laboratory)\b", texts[i]
            )
            or not all(t.region_kind == "plain text" for t in (p, q, r))
            or not 0 < p.size < 0.87 * q.size
            or abs(q.size - r.size) > 0.07 * q.size
            or abs(q.y - r.y) > 0.12 * q.size
            or abs(p.y1 - q.y1) > 0.55 * q.size
            or max(abs(q.x0 - p.x1), abs(r.x0 - q.x1)) > 0.18 * q.size
        ):
            continue
        texts[i] = texts[i - 1].strip() + " " + texts[i].rstrip() + suffix
        texts[i - 1] = texts[i + 1] = ""
        p.affiliation_parts = r.affiliation_parts = ()
        q.affiliation_parts = (SegmentPart(ROLE_AFFILIATION, texts[i]),)
        q.x = q.x0 = p.x0
        q.x1 = r.x1
        q.break_offsets = []


def _recover_numbered_institutions(texts, paragraphs, formulas, owners):
    """Recognize an entire numbered address block before author heuristics.

    A trailing equal-contribution note does not turn the first laboratory
    into a personal name. Keep a name prefix attached to the institution
    when its first letters were embedded in the raised number's run.
    """
    for pid, (p, source) in enumerate(zip(paragraphs, texts)):
        if (
            p.page_id != 0
            or p.region_kind not in {"footnote", "plain text"}
            or p.affiliation_parts
        ):
            continue
        if not (
            re.match(r"^\s*1(?=[A-Z])", source)
            and re.search(
                r"\b(?:Laboratory|University|Department|College|Institute)\b",
                source.partition(",")[0],
            )
            and re.search(
                r"\b(?:These authors contributed equally|Corresponding authors?)\b",
                source,
                re.I,
            )
            and source.count("@") >= 1
        ):
            continue
        boundaries = [0]
        split = []
        for m in _FORMULA_MARKER_RE.finditer(source):
            i = int(m[1])
            if i >= len(formulas) or owners[i] != pid:
                continue
            run = formulas[i]
            label = re.fullmatch(
                r"(\d{1,2})([A-Z][a-z]+-)?", "".join(g.get_text() for g in run)
            )
            if not label or int(label[1]) != len(boundaries) + 1:
                continue
            if not re.search(r"\.\s*$", source[: m.start()]) or not re.match(
                r"\s*[A-Z]", source[m.end() :]
            ):
                continue
            if label[2]:
                length = len(label[1])
                if (
                    len(run) != len(label[0])
                    or source.count(m[0]) != 1
                    or max(g.size for g in run[:length])
                    >= 0.89 * min(g.size for g in run[length:])
                ):
                    break
                split.append((i, length, label[2], m[0]))
            boundaries.append(m.start())
        else:
            if len(boundaries) < 4:
                continue
            boundaries.append(len(source))
            rows = [source[a:b] for a, b in zip(boundaries, boundaries[1:])]
            for i, length, prefix, marker in split:
                formulas[i] = formulas[i][:length]
                rows = [s.replace(marker, marker + prefix) for s in rows]
            texts[pid] = "".join(rows)
            p.affiliation_parts = tuple(
                SegmentPart(ROLE_AFFILIATION, t, break_before=i > 0)
                for i, t in enumerate(rows)
            )


def _recover_author_information_affiliations(
    segments, formulas, formula_paragraphs, paragraphs
):
    """Translate publisher contact affiliations while keeping each author name.

    These are address lists, proved by institution vocabulary plus postal or
    contact metadata. No general italic prose or mathematical run is released.
    """
    affiliation_rows = [p for p in paragraphs if p.region_kind == "source_affiliation"]
    for pid, paragraph in enumerate(paragraphs):
        if paragraph.region_kind == "hanging_reference":
            # A themed issue's title and the journal may both be italic.
            # Release only a complete title before a volume designation.
            text = segments[pid]
            if re.search(r"\(eds?\.?\)\.", text, re.I):
                expanded = _FORMULA_MARKER_RE.sub(
                    lambda m: _reconstruct_italic_run(formulas[int(m[1])]), text
                )
                edited = labelled_editor_volume(expanded)
                if edited:
                    start, end = edited
                    segments[pid] = expanded
                    paragraph.bibliography_parts = (
                        SegmentPart(ROLE_PRESERVE, expanded[:start]),
                        SegmentPart(ROLE_TRANSLATE, expanded[start:end]),
                        SegmentPart(ROLE_PRESERVE, expanded[end:]),
                    )
                    continue
            span = hanging_work_title(text)
            if span:
                start, end = span
                raw = text[start:end]
                # Some hanging entries use italic type for a whole book or
                # software title, including the terminal publication year.
                # The same font is used for many venues on the page. Insist
                # on both a known title span and an independent locator.
                if re.fullmatch(r"(?:\{v\d+\}\s*){1,4}", raw) and re.search(
                    r"(?:URL\s+https?://|,\s*(?:19|20)\d{2}\.\s*(?:\[p\d+\])?\s*$)",
                    text[end:],
                ):
                    indexes = [int(k) for k in re.findall(r"\{v(\d+)\}", raw)]
                    if all(
                        k < len(formulas)
                        and formula_paragraphs[k] == pid
                        and formulas[k]
                        and all(
                            (
                                _is_prose_italic_font(ch.fontname)
                                or (
                                    ch.get_text() in ",0123456789"
                                    and _is_non_math_text_font(ch.fontname)
                                )
                            )
                            and not _is_non_horizontal_text_matrix(ch.matrix)
                            and 0.85 * paragraph.size
                            <= ch.size
                            <= 1.15 * paragraph.size
                            for ch in formulas[k]
                            if ch.get_text().strip()
                        )
                        for k in indexes
                    ):
                        title = ""
                        for k in indexes:
                            piece = _reconstruct_italic_run(formulas[k]).strip()
                            title += (
                                "" if not title or title.endswith("-") else " "
                            ) + piece
                        if (
                            re.fullmatch(
                                r"[A-Za-zÀ-Þ][A-Za-zÀ-ÖØ-öø-ÿ :&’'-]{5,230}(?:,\s*(?:19|20)\d\d)?",
                                title,
                            )
                            and len(title.split()) >= 3
                        ):
                            text = text[:start] + title + text[end:]
                            segments[pid] = text
            match = re.search(
                r",\s*editors?\.\s+(\{v(\d+)\})(?=,\s*volume\s+\d+\s+of\b)",
                text,
                re.I,
            )
            if match and hanging_work_title(text) == match.span(1):
                idx = int(match[2])
                if idx < len(formulas) and formula_paragraphs[idx] == pid:
                    title = _reconstruct_italic_run(formulas[idx])
                    if (
                        re.fullmatch(r"[a-zA-Z][a-zA-Z :&’'-]{4,140}", title)
                        and " " in title
                    ):
                        segments[pid] = (
                            text[: match.start(1)] + title + text[match.end(1) :]
                        )
            continue
        postal = paragraph.region_kind == "postal_affiliation"
        contact = paragraph.region_kind == "contact_affiliation"
        if not (postal or contact) and paragraph.region_kind != "source_affiliation":
            continue
        if postal and pid + 1 < len(paragraphs):
            following = paragraphs[pid + 1]
            marker = _FORMULA_MARKER_RE.sub(
                lambda m: _reconstruct_italic_run(formulas[int(m[1])]), segments[pid]
            ).strip()
            if (
                following.region_kind == "postal_affiliation"
                and paragraph.layout_class == following.layout_class
                and re.fullmatch(r"\d{1,2}", marker)
                and 0 < paragraph.size <= 0.86 * following.size
                and -0.2 * following.size
                <= following.x0 - paragraph.x1
                <= following.size
                and abs(paragraph.y1 - following.y1) <= 0.55 * following.size
            ):
                # A TeX superscript may be isolated from its italic address.
                # Centering these two pieces independently puts the number in
                # the middle of the text. Reunite them before labeling the row.
                segments[pid + 1] = marker + " " + segments[pid + 1]
                segments[pid] = ""
                following.x0 = paragraph.x0
                continue
        if not (postal or contact):
            paragraph.x1 = max(
                p.x1
                for p in affiliation_rows
                if abs(p.x0 - paragraph.x0) <= paragraph.size
            )
        source = segments[pid]
        runs = [formulas[int(m[1])] for m in _FORMULA_MARKER_RE.finditer(source)]
        expanded = _FORMULA_MARKER_RE.sub(
            lambda m: _reconstruct_italic_run(formulas[int(m[1])]), source
        )
        if not (postal or contact) and not looks_like_affiliation(expanded):
            continue
        segments[pid] = expanded
        paragraph.region_kind = "plain text"
        paragraph.affiliation_parts = (SegmentPart(ROLE_AFFILIATION, expanded),)
        paragraph.postal_row = postal
        label = re.match(r"^(\d{1,2})\s*(?=[A-Z])", expanded) if postal else None
        if label:
            paragraph.affiliation_parts = (
                SegmentPart(ROLE_PRESERVE, label[1] + " "),
                SegmentPart(ROLE_AFFILIATION, expanded[label.end() :]),
            )
        letters = [char for run in runs for char in run if char.get_text().isalpha()]
        if letters:
            paragraph.size = float(np.median([char.size for char in letters]))
            paragraph.y = (
                float(letters[0].y0)
                if postal or contact
                else float(np.median([char.y0 for char in letters]))
            )
        paragraph.brk = True
    name_pattern = re.compile(
        r"(?P<name>[A-Z][A-Za-z.'’\-]+(?:\s+[A-Z][A-Za-z.'’\-]+){1,4})"
        r"\s*[−—–]\s*(?=(?:Department|Institute|State|International|Laboratory|"
        r"[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]*){0,2}\s+"
        r"(?:Center|Therapeutics|University|GmbH|Ltd|Inc|Limited))\b)"
    )
    for paragraph_id, source in enumerate(segments):
        paragraph = paragraphs[paragraph_id]
        if (
            paragraph.affiliation_parts
            or paragraph.region_kind != "plain text"
            or paragraph.layout_class <= 1
        ):
            continue
        expanded = source
        expanded_ranges = []
        expanded_breaks = list(paragraph.break_offsets)
        for match in reversed(list(_FORMULA_MARKER_RE.finditer(source))):
            index = int(match.group(1))
            chars = formulas[index]
            if formula_paragraphs[index] != paragraph_id or not chars:
                continue
            value = _reconstruct_italic_run(chars)
            if not re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ0-9\s,.;:&()/'’@_+−—–\-]+", value):
                continue
            if any(_is_non_horizontal_text_matrix(ch.matrix) for ch in chars):
                continue
            delta = len(value) - (match.end() - match.start())
            expanded_ranges = [
                (a + delta, b + delta) if a >= match.end() else (a, b)
                for a, b in expanded_ranges
            ]
            expanded_ranges.append((match.start(), match.start() + len(value)))
            expanded_breaks = [
                offset + delta if offset >= match.end() else offset
                for offset in expanded_breaks
            ]
            expanded = expanded[: match.start()] + value + expanded[match.end() :]
        if (
            _FORMULA_MARKER_RE.search(expanded)
            or len(
                re.findall(
                    r"\b(?:Department|University|Institute|Laboratory|Hospital|Center|Therapeutics|GmbH|Ltd|Inc)\b",
                    expanded,
                )
            )
            < 1
            or (
                not re.search(r"\b\d{5,6}\b|\bEmail:|orcid\.org/", expanded)
                and not (
                    name_pattern.match(expanded)
                    and len(
                        re.findall(
                            r"\b(?:Institute|Laboratory|University|Academy)\b", expanded
                        )
                    )
                    >= 3
                )
            )
        ):
            continue
        # The detector can put several italic addresses, their small letter
        # labels and the receipt date into one block. Require a consecutive
        # label sequence and a postal affiliation in *every* address.
        if paragraph.page_id in (0, 1) and expanded_ranges:
            dated = re.search(r"\s+\(Received\s+\d", expanded)
            end = dated.start() if dated else len(expanded)
            labels = list(
                re.finditer(r"(?:^|(?<=\s))([a-z]|\d{1,2})\s*(?=[A-Z])", expanded[:end])
            )
            sequence = [m[1] for m in labels]
            if (
                len(labels) >= 2
                and labels[0].start() == 0
                and (
                    sequence == [str(i + 1) for i in range(len(sequence))]
                    or sequence == list("abcdefghijklmnopqrstuvwxyz"[: len(sequence)])
                )
            ):
                addresses = [
                    expanded[m.end() : n.start() if n else end].strip()
                    for m, n in zip(labels, labels[1:] + [None])
                ]
                if all(
                    looks_like_affiliation(address)
                    and re.search(r"\b\d{5,6}\b", address)
                    and "," in address
                    for address in addresses
                ):
                    lines = [
                        SegmentPart(
                            ROLE_AFFILIATION, f"{number} {address}", break_before=i > 0
                        )
                        for i, (number, address) in enumerate(zip(sequence, addresses))
                    ]
                    if dated:
                        lines.append(
                            SegmentPart(
                                ROLE_TRANSLATE,
                                expanded[end:].strip(),
                                break_before=True,
                            )
                        )
                    segments[paragraph_id] = expanded
                    paragraph.break_offsets = expanded_breaks
                    paragraph.affiliation_parts = tuple(lines)
                    paragraph.brk = True
                    letters = [
                        char
                        for m in _FORMULA_MARKER_RE.finditer(source)
                        for char in formulas[int(m[1])]
                        if char.get_text().isalpha()
                    ]
                    if letters:
                        paragraph.size = float(
                            np.median([char.size for char in letters])
                        )
                        paragraph.y = max(char.y0 for char in letters)
                    continue
        names = []
        for match in name_pattern.finditer(expanded):
            start = match.start()
            # Country/address words expanded from an italic source run are not
            # part of the following Roman author name ("Germany Florian ...").
            for a, b in expanded_ranges:
                if a <= start < b <= match.end("name"):
                    start = b
                    break
            # Present-address tails can be Roman too. Only an actual source
            # line break after a country label establishes the new name.
            for boundary in expanded_breaks:
                if start < boundary < match.end("name") and re.fullmatch(
                    r"\s*(?:UK|U\.K\.|United States|United Kingdom|Germany|China)\s*",
                    expanded[start:boundary],
                ):
                    start = boundary
            country = re.match(r"(?:UK|U\.K\.)\s+", expanded[start:])
            if country and re.search(
                r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2},\s*$",
                expanded[max(0, start - 30) : start],
            ):
                start += country.end()
            while start < match.end("name") and (
                expanded[start].isspace() or expanded[start] in ",.;"
            ):
                start += 1
            precise = name_pattern.match(expanded, start)
            if precise and precise.end() == match.end():
                names.append(precise)
        if not names:
            if (
                re.search(r"\b\d{5,6}\b", expanded)
                and "orcid.org/" in expanded
                and re.search(r"\bEmail:\s*\S+@", expanded)
            ):
                segments[paragraph_id] = expanded
                paragraph.affiliation_parts = (SegmentPart(ROLE_AFFILIATION, expanded),)
            continue
        if expanded[: names[0].start()].strip():
            continue
        parts = []
        cursor = 0
        for match in names:
            if match.start() > cursor:
                parts.append(
                    SegmentPart(ROLE_AFFILIATION, expanded[cursor : match.start()])
                )
            parts.append(
                SegmentPart(
                    ROLE_PRESERVE,
                    expanded[match.start() : match.end()],
                    break_before=bool(parts),
                )
            )
            cursor = match.end()
        if expanded[cursor:]:
            parts.append(SegmentPart(ROLE_AFFILIATION, expanded[cursor:]))
        segments[paragraph_id] = expanded
        paragraph.break_offsets = expanded_breaks
        paragraph.affiliation_parts = tuple(parts)


def _release_reference_opening_quotes(
    segments, formulas, formula_paragraphs, paragraphs, text_chars
):
    """Detach title punctuation only in a certified reference list."""
    regions = {
        i: split_numbered_reference_region(source)
        for i, source in enumerate(segments)
        if "”" in source and "{v" in source
    }
    # A roman opening quote can be attached to an italic author suffix,
    # or to the first article of a quoted work. Recover only the quote
    # and ordinary text. The original italic suffix remains protected.
    for pid, region in regions.items():
        if (
            region is None
            or paragraphs[pid].region_kind != "plain text"
            or paragraphs[pid].layout_class <= 1
        ):
            continue
        source = segments[pid]
        for match in reversed(
            list(re.finditer(r"\{v(\d+)\}", source[region.start : region.end]))
        ):
            i = int(match[1])
            if (
                i >= len(formulas)
                or formula_paragraphs[i] != pid
                or source.count(match[0]) != 1
            ):
                continue
            group = formulas[i]
            start = region.start + match.start()
            end = region.start + match.end()
            body = source[end:]
            if (
                not group
                or not re.search(r",\s*$", source[:start])
                or not re.match(r"\s*[A-Za-z0-9][^“”\n]{3,340},”\s+[\w{(]", body)
                or any(
                    _is_non_horizontal_text_matrix(ch.matrix)
                    or not _is_non_math_text_font(ch.fontname)
                    for ch in group
                )
            ):
                continue
            value = "".join(ch.get_text() for ch in group)
            if (
                re.fullmatch(r"et\s*al\.,“", value, re.I)
                and len(group) > 4
                and group[-2].get_text() == ","
                and group[-1].get_text() == "“"
            ):
                formulas[i] = group[:-2]
                replacement = match[0] + ", “"
                text_chars[pid].extend(group[-2:])
            elif (
                value in {"“A", "“An", "“The"}
                and re.match(r"\s+[A-Za-z]", body)
                and re.search(r"\{v\d+\},\s*$", source[:start])
            ):
                replacement = value
                text_chars[pid].extend(group)
            else:
                continue
            segments[pid] = segments[pid][:start] + replacement + segments[pid][end:]
            paragraphs[pid].break_offsets = [
                n + len(replacement) - len(match[0]) if n >= end else n
                for n in paragraphs[pid].break_offsets
            ]


def _release_reference_prose_fragments(
    segments, formulas, formula_paragraphs, paragraphs, text_chars
):
    """Expose ordinary italic title words accidentally treated as math macros.

    Require a certified numbered bibliography, unchanged text-font geometry,
    and a complete prose compound. Operators such as rank(A), code fonts and
    actual mathematical symbols remain opaque.
    """
    regions = {
        i: split_numbered_reference_region(source) for i, source in enumerate(segments)
    }
    for index, chars in enumerate(formulas):
        if not chars:
            continue
        paragraph_id = formula_paragraphs[index]
        paragraph = paragraphs[paragraph_id]
        region = regions[paragraph_id]
        source = segments[paragraph_id]
        marker = f"{{v{index}}}"
        if (
            region is None
            or paragraph.layout_class <= 1
            or paragraph.region_kind != "plain text"
            or source.count(marker) != 1
        ):
            continue
        position = source.index(marker)
        if not region.start <= position < region.end:
            continue
        em = float(paragraph.size)
        if any(
            getattr(char, "_pdf2zh_layout_class", None) == 0
            or not _is_prose_italic_font(char.fontname)
            or char.fontname != chars[0].fontname
            or not 0.9 * em <= char.size <= 1.1 * em
            or _is_non_horizontal_text_matrix(char.matrix)
            or abs(_char_baseline(char) - _char_baseline(chars[0])) > 0.15 * em
            for char in chars
        ):
            continue
        word = "".join(char.get_text() for char in chars)
        left, right = source.split(marker)
        replacement = None
        consumed = 0
        if word == "rank" and (
            re.search(r"\b(?:low|minimum)-$", left, re.I)
            or re.match(r"(?:-|\s+)one\b", right)
        ):
            replacement = word
        elif (
            word == "up"
            and re.search(r"\bspeeding\s+$", left, re.I)
            and re.match(r"\s+first[- ]", right)
        ):
            replacement = word
        elif (
            word == "mod-"
            and re.search(r"\bsemi-algebraic\s+$", left, re.I)
            and re.match(r"els\b", right)
        ):
            replacement, consumed = "models", 3
        else:
            accent = re.fullmatch(r"([A-Z])\\([\"\'`])([a-z])", word)
            suffix = re.match(r"([a-z]{3,})(?![A-Za-z])", right)
            if accent and suffix and len(chars) == 3:
                combining = {'"': "\u0308", "'": "\u0301", "`": "\u0300"}[accent[2]]
                if abs(chars[1].x0 - chars[2].x0) <= 0.25 * em:
                    replacement = (
                        accent[1]
                        + unicodedata.normalize("NFC", accent[3] + combining)
                        + suffix[1]
                    )
                    consumed = len(suffix[1])
        if replacement is None:
            continue
        # All ordinary letters in the island must touch, allowing italic
        # overhang and the accent overprint checked separately above.
        baseline_chars = [
            char for char in chars if not char.get_text().startswith("\\")
        ]
        if any(
            not -0.25 * em <= b.x0 - a.x1 <= 0.20 * em
            for a, b in zip(baseline_chars, baseline_chars[1:])
        ):
            continue
        if consumed:
            previous = chars[-1]
            suffix_chars = []
            for offset, value in enumerate(right[:consumed]):
                following = [
                    char
                    for char in text_chars[paragraph_id]
                    if (
                        char.get_text() == value
                        and char.fontname == previous.fontname
                        and 0.9 * em <= char.size <= 1.1 * em
                        and not _is_non_horizontal_text_matrix(char.matrix)
                        and (
                            (
                                abs(_char_baseline(char) - _char_baseline(previous))
                                <= 0.15 * em
                                and -0.2 * em <= char.x0 - previous.x1 <= 0.2 * em
                            )
                            or (
                                word == "mod-"
                                and offset == 0
                                and 0.8 * em
                                <= _char_baseline(previous) - _char_baseline(char)
                                <= 1.8 * em
                                and paragraph.x0 <= char.x0 < paragraph.x0 + 5 * em
                            )
                        )
                    )
                ]
                if len(following) != 1:
                    break
                previous = following[0]
                suffix_chars.append(previous)
            if len(suffix_chars) != consumed:
                continue
        segments[paragraph_id] = left + replacement + right[consumed:]
        known = {id(char) for char in text_chars[paragraph_id]}
        text_chars[paragraph_id].extend(char for char in chars if id(char) not in known)


def _release_formula_case_explanations(
    segments, formulas, formula_paragraphs, paragraphs, text_chars
):
    """Return an ordinary-font '(in the ... case)' suffix to translated prose."""
    for index, chars in enumerate(formulas):
        if len(chars) < 4 or "".join(ch.get_text() for ch in chars[-3:]) != "(in":
            continue
        paragraph_id = formula_paragraphs[index]
        paragraph = paragraphs[paragraph_id]
        if (
            paragraph.layout_class <= 1
            or paragraph.region_kind not in _INLINE_SCRIPT_REGION_KINDS
        ):
            continue
        source, marker = segments[paragraph_id], f"{{v{index}}}"
        if source.count(marker) != 1:
            continue
        following = source[source.index(marker) + len(marker) :]
        phrase = re.match(
            r"\s+the\s+(?:[A-Za-z-]+\s+){0,4}(?:case|setting|regime|limit)(?:\)|\{v(?P<closer>\d+)\})",
            following,
        )
        if phrase is None:
            continue
        prefix, suffix = chars[:-3], chars[-3:]
        joined = "".join(ch.get_text() for ch in chars)
        em = float(paragraph.size)
        if joined.count("(") <= joined.count(")") or em <= 0:
            continue
        if any(
            getattr(ch, "_pdf2zh_layout_class", None) == 0
            or not _is_non_math_text_font(ch.fontname)
            or re.search(r"(?:Mono|Code|^CMTT|^CMITT)", _font_name(ch.fontname), re.I)
            or not 0.9 * em <= ch.size <= 1.1 * em
            or _is_non_horizontal_text_matrix(ch.matrix)
            or abs(_char_baseline(ch) - _char_baseline(suffix[0])) > 0.15 * em
            for ch in suffix
        ):
            continue
        base = [ch for ch in prefix if 0.9 * em <= ch.size <= 1.1 * em]
        if not base or not any(
            abs(_char_baseline(ch) - _char_baseline(suffix[0])) < 0.15 * em
            for ch in base
        ):
            continue
        gap = suffix[0].x0 - max(ch.x1 for ch in prefix)
        if not 0.12 * em < gap <= 0.7 * em:
            continue
        if any(
            not -0.1 * em <= b.x0 - a.x1 <= 0.2 * em for a, b in zip(suffix, suffix[1:])
        ):
            continue
        closer_id = int(phrase["closer"]) if phrase["closer"] is not None else None
        if closer_id is not None:
            if (
                closer_id >= len(formulas)
                or formula_paragraphs[closer_id] != paragraph_id
            ):
                continue
            closer = formulas[closer_id]
            if (
                len(closer) != 1
                or closer[0].get_text() != ")"
                or closer[0].fontname != suffix[0].fontname
                or abs(closer[0].size - em) > 0.1 * em
                or _is_non_horizontal_text_matrix(closer[0].matrix)
                or source.count(f"{{v{closer_id}}}") != 1
            ):
                continue
            source = source.replace(f"{{v{closer_id}}}", ")", 1)
            text_chars[paragraph_id].extend(closer)
        formulas[index] = prefix
        segments[paragraph_id] = source.replace(marker, marker + " (in", 1)
        text_chars[paragraph_id].extend(suffix)


def _restore_drawn_uri_underscores(segments, paragraphs, text_chars, lines, links):
    """Recover vector-drawn URI underscores using the source link and glyphs.

    Only a complete same-line URI whose visible characters exactly match the
    annotation is eligible. Each absent underscore also needs its own short
    source line between the adjacent glyphs. The consumed lines are removed
    because the reconstructed URI will draw the underscores with the text.
    """
    for uri, bounds in links:
        if "_" not in uri or re.fullmatch(r"https?://[^\s<>]+", uri) is None:
            continue
        x0, y0, x1, y1 = bounds
        for index, paragraph in enumerate(paragraphs):
            if (
                paragraph.layout_class <= 1
                or paragraph.region_kind not in _INLINE_SCRIPT_REGION_KINDS
            ):
                continue
            if not (
                paragraph.x0 <= x0 + 2
                and paragraph.x1 >= x1 - 2
                and paragraph.y0 <= y0 + 2
                and paragraph.y1 >= y1 - 2
            ):
                continue
            chars = [
                char
                for char in text_chars[index]
                if (
                    x0 <= (char.x0 + char.x1) / 2 <= x1
                    and y0 <= (char.y0 + char.y1) / 2 <= y1
                    and not char.get_text().isspace()
                )
            ]
            if not chars or "".join(char.get_text() for char in chars) != uri.replace(
                "_", ""
            ):
                continue
            em = float(paragraph.size)
            if any(
                len(char.get_text()) != 1 or _is_non_horizontal_text_matrix(char.matrix)
                for char in chars
            ):
                continue
            if (
                max(_char_baseline(char) for char in chars)
                - min(_char_baseline(char) for char in chars)
                > 0.15 * em
            ):
                continue
            used_lines = []
            offset = 0
            for value in uri:
                if value != "_":
                    offset += 1
                    continue
                if not 0 < offset < len(chars):
                    break
                before, after = chars[offset - 1 : offset + 1]
                candidates = [
                    line
                    for line in lines
                    if (
                        len(line.pts) == 2
                        and abs(line.pts[0][1] - line.pts[1][1]) < 0.05 * em
                        and 0.1 * em
                        <= abs(line.pts[1][0] - line.pts[0][0])
                        <= 0.75 * em
                        and abs(min(line.pts[0][0], line.pts[1][0]) - before.x1)
                        <= 0.15 * em
                        and abs(max(line.pts[0][0], line.pts[1][0]) - after.x0)
                        <= 0.15 * em
                        and abs(line.pts[0][1] - _char_baseline(before)) <= 0.25 * em
                    )
                ]
                if len(candidates) != 1 or candidates[0] in used_lines:
                    break
                used_lines.append(candidates[0])
            if len(used_lines) != uri.count("_"):
                continue
            pattern = re.compile(
                r"(?<![A-Za-z0-9])"
                + re.escape(uri).replace("_", r"\s+")
                + r"(?![A-Za-z0-9_/])"
            )
            matches = list(pattern.finditer(segments[index]))
            if len(matches) != 1:
                continue
            match = matches[0]
            segments[index] = (
                segments[index][: match.start()] + uri + segments[index][match.end() :]
            )
            for line in used_lines:
                lines.remove(line)


def _restore_wrapped_source_uris(segments, paragraphs, text_chars, links):
    """Remove extraction spaces only at annotation-proven URI line wraps.

    Every linked row must have contiguous source glyphs, and concatenating the
    rows must exactly equal their common URI action. No visible character or
    actual whitespace glyph is removed, and the original actions stay intact.
    """
    by_uri = {}
    for uri, bounds in links:
        if re.fullmatch(r"https?://[^\s<>]+", uri):
            by_uri.setdefault(uri, []).append(bounds)
    for uri, rectangles in by_uri.items():
        if len(rectangles) < 2:
            continue
        for index, paragraph in enumerate(paragraphs):
            if (
                paragraph.layout_class <= 1
                or paragraph.region_kind not in _INLINE_SCRIPT_REGION_KINDS
            ):
                continue
            em = float(paragraph.size)
            rows = []
            for x0, y0, x1, y1 in rectangles:
                chars = sorted(
                    (
                        char
                        for char in text_chars[index]
                        if (
                            x0 <= (char.x0 + char.x1) / 2 <= x1
                            and y0 <= (char.y0 + char.y1) / 2 <= y1
                        )
                    ),
                    key=lambda char: char.x0,
                )
                if not chars or any(
                    len(char.get_text()) != 1
                    or char.get_text().isspace()
                    or getattr(char, "_pdf2zh_layout_class", None) == 0
                    or _is_non_horizontal_text_matrix(char.matrix)
                    or not 0.9 * em <= char.size <= 1.1 * em
                    for char in chars
                ):
                    break
                baseline = _char_baseline(chars[0])
                if (
                    any(
                        abs(_char_baseline(char) - baseline) > 0.15 * em
                        for char in chars
                    )
                    or any(
                        not -0.15 * em <= b.x0 - a.x1 <= 0.2 * em
                        for a, b in zip(chars, chars[1:])
                    )
                    or abs(chars[0].x0 - x0) > 0.3 * em
                    or abs(chars[-1].x1 - x1) > 0.3 * em
                ):
                    break
                rows.append((baseline, "".join(char.get_text() for char in chars)))
            if len(rows) != len(rectangles):
                continue
            rows.sort(reverse=True)
            if (
                any(
                    not 0.7 * em <= a[0] - b[0] <= 2 * em
                    for a, b in zip(rows, rows[1:])
                )
                or "".join(row[1] for row in rows) != uri
            ):
                continue
            pattern = re.compile(
                r"(?<![A-Za-z0-9_/])"
                + r"\s+".join(re.escape(row[1]) for row in rows)
                + r"(?![A-Za-z0-9_/%?#=&+\-]|\.[A-Za-z0-9])"
            )
            matches = list(pattern.finditer(segments[index]))
            if len(matches) != 1:
                continue
            match = matches[0]
            removed = [
                match.start() + offset
                for offset, value in enumerate(match[0])
                if value.isspace()
            ]
            if hasattr(paragraph, "break_offsets"):
                paragraph.break_offsets = [
                    offset - sum(position < offset for position in removed)
                    for offset in paragraph.break_offsets
                ]
            segments[index] = (
                segments[index][: match.start()] + uri + segments[index][match.end() :]
            )


def _release_standalone_prose_periods(
    segments, formulas, formula_paragraphs, paragraphs, paragraph_text_chars
):
    """Expose a text-font sentence period that was classified as mathematics.

    Text-italic captions sometimes switch to roman digits for a citation and
    back to italic for the period. Require established prose, a touching text
    glyph on the left, and a sentence end or a new capitalized word on the right.
    Decimal points, abbreviations, code and mathematical punctuation stay opaque.
    """
    for index, chars in enumerate(formulas):
        if len(chars) != 1 or chars[0].get_text() != ".":
            continue
        paragraph_id = formula_paragraphs[index]
        paragraph = paragraphs[paragraph_id]
        if (
            paragraph.layout_class <= 1
            or paragraph.region_kind not in _INLINE_SCRIPT_REGION_KINDS
        ):
            continue
        char = chars[0]
        em = float(paragraph.size)
        if (
            em <= 0
            or getattr(char, "_pdf2zh_layout_class", None) == 0
            or not _is_non_math_text_font(char.fontname)
            or re.search(r"(?:Mono|Code|^CMTT|^CMITT)", _font_name(char.fontname), re.I)
            or not 0.9 * em <= char.size <= 1.1 * em
            or _is_non_horizontal_text_matrix(char.matrix)
        ):
            continue
        marker = f"{{v{index}}}"
        source = segments[paragraph_id]
        if source.count(marker) != 1:
            continue
        left, right = source.split(marker)
        if right.strip() and re.match(r"\s+[A-Z][a-z]{1,}\b", right) is None:
            continue
        if re.search(
            r"\b(?:e\.g|i\.e|w\.r\.t|w\.h\.p|i\.i\.d|cf|viz|vs|Dr|Prof|Mr|Mrs)$",
            left,
            re.I,
        ):
            continue
        prose = re.sub(r"\{v\d+\}", " ", source)
        if len(re.findall(r"\b[A-Za-z]{3,}\b", prose)) < 3:
            continue
        neighbors = [
            previous
            for previous in paragraph_text_chars[paragraph_id]
            if (
                previous.get_text()
                and previous.get_text()[-1]
                in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789)]"
                and getattr(previous, "_pdf2zh_layout_class", None) != 0
                and _is_non_math_text_font(previous.fontname)
                and not re.search(
                    r"(?:Mono|Code|^CMTT|^CMITT)", _font_name(previous.fontname), re.I
                )
                and 0.9 * em <= previous.size <= 1.1 * em
                and not _is_non_horizontal_text_matrix(previous.matrix)
                and abs(_char_baseline(previous) - _char_baseline(char)) <= 0.15 * em
                and -0.20 * em <= char.x0 - previous.x1 <= 0.35 * em
            )
        ]
        neighbors.sort(key=lambda previous: abs(char.x0 - previous.x1))
        if not neighbors or (
            len(neighbors) > 1
            and abs(abs(char.x0 - neighbors[0].x1) - abs(char.x0 - neighbors[1].x1))
            < 0.05 * em
        ):
            continue
        segments[paragraph_id] = left + "." + right
        paragraph_text_chars[paragraph_id].append(char)


def _release_caption_prose_delimiters(
    segments, formulas, formula_paragraphs, paragraphs
):
    """Expose caption punctuation hidden after a subscripted variable.

    Only full-size, horizontal text-font delimiters that close an opening mark
    already visible in caption prose are eligible. A panel transition additionally
    needs consecutive panel labels and an ordinary sentence on its right.
    Mathematical delimiters and glyph coordinates remain untouched.
    """
    for formula_id, chars in enumerate(formulas):
        if not chars:
            continue
        paragraph_id = formula_paragraphs[formula_id]
        paragraph = paragraphs[paragraph_id]
        if paragraph.region_kind != "figure_caption" or paragraph.layout_class <= 1:
            continue
        marker = f"{{v{formula_id}}}"
        source = segments[paragraph_id]
        if source.count(marker) != 1:
            continue
        left, right = source.split(marker)

        def prose_glyph(char):
            return (
                getattr(char, "_pdf2zh_layout_class", None) != 0
                and _MATH_FONT_RE.search(_formula_font_name(char)) is None
                and _is_non_math_text_font(char.fontname)
                and 0.9 * paragraph.size <= char.size <= 1.1 * paragraph.size
                and not _is_non_horizontal_text_matrix(char.matrix)
            )

        joined = "".join(char.get_text() for char in chars)
        panel = re.fullmatch(r"\)\.\(([b-z])\)", joined)
        previous_panels = re.findall(r"\(([a-z])\)", left)
        # Sometimes the period and following label are attached directly
        # to the preceding variable (with no prose parentheses to close).
        if (
            len(chars) > 4
            and previous_panels
            and (
                suffix := re.fullmatch(
                    r"\.\(([b-z])\)", "".join(ch.get_text() for ch in chars[-4:])
                )
            )
            and ord(previous_panels[-1]) + 1 == ord(suffix[1])
            and re.match(r"\s*[A-Z][a-z]{2,}\b", right)
            and all(
                prose_glyph(ch)
                or (
                    _font_name(ch.fontname) == "AdvP6F00"
                    and 0.9 * paragraph.size <= ch.size <= 1.1 * paragraph.size
                    and getattr(ch, "_pdf2zh_layout_class", None) != 0
                    and not _is_non_horizontal_text_matrix(ch.matrix)
                )
                for ch in chars[-4:]
            )
            and all(
                ch.get_text().isalnum()
                or re.fullmatch(r"\(cid:\d+\)|[=:¼<>≤≥]", ch.get_text())
                for ch in chars[:-4]
            )
            and any(ch.get_text().isalpha() for ch in chars[:-4])
            and max(_char_baseline(ch) for ch in chars[-4:])
            - min(_char_baseline(ch) for ch in chars[-4:])
            < 0.2 * paragraph.size
        ):
            formulas[formula_id] = chars[:-4]
            segments[paragraph_id] = left + marker + f". ({suffix[1]})" + right
            continue
        if left.count("(") <= left.count(")"):
            continue
        if (
            panel is not None
            and previous_panels
            and ord(previous_panels[-1]) + 1 == ord(panel.group(1))
            and re.match(r"\s*[A-Z][a-z]{2,}\b", right)
            and all(prose_glyph(char) for char in chars)
            and max(_char_baseline(char) for char in chars)
            - min(_char_baseline(char) for char in chars)
            < 0.2 * paragraph.size
        ):
            segments[paragraph_id] = left + f"). ({panel.group(1)})" + right
        elif (
            len(chars) > 1
            and chars[-1].get_text() == ")"
            and "(" not in joined
            and joined.count(")") > joined.count("(")
            and prose_glyph(chars[-1])
            and any(char.get_text().isalnum() for char in chars[:-1])
        ):
            formulas[formula_id] = chars[:-1]
            segments[paragraph_id] = left + marker + ")" + right


def _release_caption_title_words(
    segments, formulas, formula_paragraphs, paragraphs, text_chars
):
    """Expose a publisher's ``Figure 1 | Caption`` separator and first word.

    A vertical bar is a math symbol, so a following bold caption word can be
    absorbed into its formula run. Only the introductory caption boundary is
    eligible; absolute values and inline formula bars remain protected.
    """
    for index, chars in enumerate(formulas):
        if not chars:
            continue
        paragraph_id = formula_paragraphs[index]
        paragraph = paragraphs[paragraph_id]
        if paragraph.region_kind not in {"figure_caption", "table_caption"}:
            continue
        marker = f"{{v{index}}}"
        source = segments[paragraph_id]
        if source.count(marker) != 1:
            continue
        left, right = source.split(marker)
        if not re.fullmatch(
            r"\s*(?:Figure|Fig\.?|Table)\s+\d+[A-Za-z]?\s*", left, re.I
        ):
            continue
        value = "".join(char.get_text() for char in chars)
        if not re.fullmatch(r"\|(?:[A-Za-z]+(?:-[A-Za-z]+)*)?", value):
            continue
        if not all(
            getattr(char, "_pdf2zh_layout_class", 0) > 0
            and _is_non_math_text_font(char.fontname)
            and not _is_non_horizontal_text_matrix(char.matrix)
            and 0.88 * paragraph.size <= char.size <= 1.12 * paragraph.size
            for char in chars
        ):
            continue
        segments[paragraph_id] = left + "| " + value[1:] + right
        text_chars[paragraph_id].extend(chars)


def _restore_caption_footnote_anchors(
    sources, targets, paragraphs, formulas, formula_paragraphs, text_chars
):
    """Keep a source-confirmed title footnote after the complete translation.

    Require a raised, smaller source glyph and a matching footnote below the
    caption at its left margin. This avoids treating a variable exponent or a
    compound suffix as a caption note. Only move the opaque token, never its
    original PDF glyph or other formula tokens.
    """
    for paragraph_id, (source, target, paragraph) in enumerate(
        zip(sources, targets, paragraphs)
    ):
        if paragraph.region_kind not in {"table_caption", "figure_caption"}:
            continue
        if not re.match(r"^(?:Table|Figure|Fig\.|Scheme)\s+\d+", source.strip()):
            continue
        match = re.search(r"(\{v(\d+)\})\s*$", source)
        if match is None or target.count(match[1]) != 1:
            continue
        token, formula_id = match[1], int(match[2])
        if (
            formula_id >= len(formulas)
            or formula_paragraphs[formula_id] != paragraph_id
        ):
            continue
        chars = formulas[formula_id]
        if len(chars) != 1 or re.fullmatch(r"[a-z*†‡]", chars[0].get_text()) is None:
            continue
        mark = chars[0]
        if not (
            _is_non_math_text_font(mark.fontname)
            and not _is_non_horizontal_text_matrix(mark.matrix)
            and mark.size <= paragraph.size * 0.8
        ):
            continue
        preceding = [
            char
            for char in text_chars[paragraph_id]
            if -0.08 * paragraph.size <= mark.x0 - char.x1 <= paragraph.size * 0.5
            and 0.15 * paragraph.size
            <= _char_baseline(mark) - _char_baseline(char)
            <= paragraph.size
            and char.size >= paragraph.size * 0.85
        ]
        if not preceding:
            continue
        # A one-letter mathematical base must remain attached to its exponent.
        prefix = source[: match.start()].rstrip()
        if re.search(r"(?:^|\s)[A-Za-z]$", prefix):
            continue
        has_note = False
        for note_id, note_chars in enumerate(formulas):
            if note_id == formula_id or len(note_chars) != 1:
                continue
            note = note_chars[0]
            note_paragraph_id = formula_paragraphs[note_id]
            if note_paragraph_id == paragraph_id or note.get_text() != mark.get_text():
                continue
            note_paragraph = paragraphs[note_paragraph_id]
            if (
                note_paragraph.page_id == paragraph.page_id
                and note_paragraph.region_kind
                in {"table_footnote", "table_cell", "figure_caption", "table_caption"}
                and sources[note_paragraph_id].lstrip().startswith(f"{{v{note_id}}}")
                and abs(note.x0 - paragraph.x0) <= paragraph.size
                and note.y0 < paragraph.y0
                and note.size <= paragraph.size * 0.8
            ):
                has_note = True
                break
        if has_note and not target.rstrip().endswith(token):
            targets[paragraph_id] = target.replace(token, "", 1).rstrip() + token


def _paragraph_first_line_origin(index, sources, paragraphs):
    """Do not shrink a source indent occupied by a separately preserved formula."""
    paragraph = paragraphs[index]
    em = paragraph.size
    if paragraph.layout_class <= 0 or paragraph.x <= paragraph.x0 or em <= 0:
        return paragraph.x0
    for prefix_index, prefix in enumerate(paragraphs):
        if prefix_index == index or not re.fullmatch(
            r"(?:\s*\{v\d+\})+\s*", sources[prefix_index]
        ):
            continue
        if (
            prefix.page_id == paragraph.page_id
            and prefix.layout_class == paragraph.layout_class
            and abs(prefix.y - paragraph.y) <= 0.15 * em
            and prefix.y1 - prefix.y0 <= 1.5 * em
            and paragraph.x0 - 0.1 * em <= prefix.x0 < prefix.x1
            and -0.1 * em <= paragraph.x - prefix.x1 <= em
        ):
            return paragraph.x
    return paragraph.x0


def _repair_leading_whitespace_anchors(sources, paragraphs, formulas, text_chars):
    """Do not let an earlier invisible space anchor a following prose block."""
    for source, paragraph, prose_chars in zip(sources, paragraphs, text_chars):
        if (
            paragraph.region_kind
            not in {"plain text", "formula_prose", "formula_definition"}
            or not source[:1].isspace()
            or source.lstrip().startswith("{v")
        ):
            continue
        visible = [char for char in prose_chars if char.get_text().strip()]
        if not visible or not source.lstrip().startswith(visible[0].get_text()):
            continue
        first = visible[0]
        em = max(first.size, paragraph.size)
        definition_indent = (
            paragraph.region_kind == "formula_definition"
            and first.x0 - paragraph.x > 0.5 * em
        )
        if abs(first.y0 - paragraph.y) <= 0.4 * em and not definition_indent:
            continue
        for formula_id in _formula_ids_in_text(source):
            visible.extend(
                char for char in formulas[formula_id] if char.get_text().strip()
            )
        paragraph.x, paragraph.y = first.x0, first.y0
        paragraph.x0 = min(char.x0 for char in visible)
        paragraph.x1 = max(char.x1 for char in visible)
        paragraph.y0 = min(char.y0 for char in visible)
        paragraph.y1 = max(char.y1 for char in visible)


def _split_parenthetical_variable_definitions(
    segments, formulas, lines, offsets, formula_paragraphs, paragraphs, text_chars
):
    """Keep the opening parenthesis of ``(a is the lattice constant)`` in prose.

    The variable itself stays an immutable source-glyph token. When an inline
    expression and the definition share a run, split their tokens so the model
    can see which clause the parenthesis encloses.
    """
    for index in range(len(formulas)):
        chars = formulas[index]
        paragraph_id = formula_paragraphs[index]
        if len(chars) < 2 or lines[index] or paragraphs[paragraph_id].layout_class <= 1:
            continue
        # A parameter value embedded in a prose explanation, e.g.
        # "order k (k = 1 for ReLU)", is not a function application.
        # Retain both occurrences of k and the equality at their own anchors.
        if (
            len(chars) == 4
            and chars[0].get_text() == chars[2].get_text()
            and re.fullmatch(r"[A-Za-z]", chars[0].get_text())
            and chars[1].get_text() == "("
            and chars[3].get_text() == "="
            and _is_non_math_text_font(chars[1].fontname)
        ):
            marker = f"{{v{index}}}"
            source = segments[paragraph_id]
            before, found, after = source.partition(marker)
            clause = re.match(
                r"\s*\d+(?:\.\d+)?\s+(?:for|when|in|if)\s+[^(){}]{1,80}"
                r"(?P<end>\)|\{v(?P<close>\d+)\})",
                after,
            )
            if (
                found
                and marker not in after
                and clause
                and (
                    clause["end"] == ")"
                    or (
                        int(clause["close"]) < len(formulas)
                        and "".join(
                            c.get_text() for c in formulas[int(clause["close"])]
                        )
                        == ")"
                    )
                )
                and not any(_is_non_horizontal_text_matrix(ch.matrix) for ch in chars)
            ):
                formulas[index] = chars[:1]
                new_index = len(formulas)
                formulas.append(chars[2:])
                lines.append([])
                offsets.append(offsets[index] + chars[2].y0 - chars[0].y0)
                formula_paragraphs.append(paragraph_id)
                segments[paragraph_id] = before + marker + f" ({{v{new_index}}}" + after
                text_chars[paragraph_id].append(chars[1])
                continue
        opener, variable = chars[-2:]
        if (
            opener.get_text() != "("
            or re.fullmatch(r"[A-Za-z]", variable.get_text()) is None
            or not _is_non_math_text_font(opener.fontname)
            or not _is_non_math_text_font(variable.fontname)
        ):
            continue
        marker = f"{{v{index}}}"
        source = segments[paragraph_id]
        if source.count(marker) != 1:
            continue
        left, right = source.split(marker)
        if not re.match(r"\s+(?:is|are|denotes?|represents?)\b", right):
            continue
        if ")" not in right or any(
            getattr(char, "_pdf2zh_layout_class", 0) == 0
            or _is_non_horizontal_text_matrix(char.matrix)
            for char in (opener, variable)
        ):
            continue
        if len(chars) == 2:
            formulas[index] = [variable]
            offsets[index] += variable.y0 - chars[0].y0
            replacement = "(" + marker
        else:
            if chars[-3].get_text() not in ")]}":
                continue
            formulas[index] = chars[:-2]
            new_index = len(formulas)
            formulas.append([variable])
            lines.append([])
            offsets.append(offsets[index] + variable.y0 - chars[0].y0)
            formula_paragraphs.append(paragraph_id)
            replacement = marker + f" ({{v{new_index}}}"
        segments[paragraph_id] = left + replacement + right
        text_chars[paragraph_id].append(opener)


def _repeated_symbol_sentence(chars, position, source, marker):
    """Detect a formula ending a sentence and repeated as the next subject."""
    if position < 1 or len(chars) != 2 * position + 1 or position > 12:
        return False
    left, right = source.split(marker)
    if not (
        re.search(r"\b[a-z]{2,}\s*$", left)
        and re.match(
            r"\s+(?:is|was|are|were|has|had|can|will|would|represents|denotes|measures|varies)\b",
            right,
        )
        and len(re.findall(r"\b[A-Za-z]{3,}\b", source)) >= 3
    ):
        return False
    first = chars[:position]
    second = chars[position + 1 :]
    return (
        any(c.get_text().isalpha() for c in first)
        and not any(c.get_text() in ".,;:!?" for c in first)
        and all(
            a.get_text() == b.get_text()
            and a.fontname == b.fontname
            and abs(a.size - b.size) <= 0.05 * a.size
            for a, b in zip(first, second)
        )
        and any(c.fontname != chars[position].fontname for c in first)
    )


def _split_inline_formula_items(
    segments, formulas, lines, offsets, formula_paragraphs, paragraphs, text_chars
):
    """Expose top-level prose punctuation between independent inline items.

    An ordinary-font comma followed by a visible word-sized gap separates
    ``Q_j, n=a†a``. Commas in a bracket, vector, or commutator and formula-font
    punctuation stay inside the original mathematical atom.
    """
    for index in range(len(formulas)):
        chars = formulas[index]
        paragraph_id = formula_paragraphs[index]
        paragraph = paragraphs[paragraph_id]
        marker = f"{{v{index}}}"
        if (
            lines[index]
            or paragraph.layout_class <= 1
            or segments[paragraph_id].count(marker) != 1
        ):
            continue
        split = None
        depth = 0
        for position, char in enumerate(chars):
            value = char.get_text()
            if value in "([{":
                depth += 1
            elif value in ")]}":
                depth = max(0, depth - 1)
            elif (
                value in {",", "."}
                and depth == 0
                and 0 < position < len(chars) - 1
                and _is_non_math_text_font(char.fontname)
                and not _MATH_FONT_RE.search(_formula_font_name(char))
                and chars[position + 1].x0 - char.x1
                >= (0.25 if value == "," else 0.18) * paragraph.size
                and abs(_char_baseline(chars[position + 1]) - _char_baseline(char))
                <= 0.25 * paragraph.size
                and (
                    value == ","
                    or (
                        paragraph.region_kind in _INLINE_SCRIPT_REGION_KINDS
                        and _repeated_symbol_sentence(
                            chars, position, segments[paragraph_id], marker
                        )
                    )
                )
            ):
                split = position
                break
        if split is None:
            continue
        prefix, suffix = chars[:split], chars[split + 1 :]
        if not any(ch.get_text().isalpha() for ch in prefix) or not any(
            ch.get_text().isalpha() for ch in suffix
        ):
            continue
        new_index = len(formulas)
        formulas[index] = prefix
        formulas.append(suffix)
        lines.append([])
        offsets.append(offsets[index] + suffix[0].y0 - chars[0].y0)
        formula_paragraphs.append(paragraph_id)
        text_chars[paragraph_id].append(chars[split])
        segments[paragraph_id] = segments[paragraph_id].replace(
            marker, marker + chars[split].get_text() + f" {{v{new_index}}}", 1
        )


def _release_prose_slash_connectives(
    segments, formulas, formula_paragraphs, paragraphs
):
    """Release the ordinary /or suffix of and/or from a spurious formula run."""
    for index, chars in enumerate(formulas):
        paragraph_id = formula_paragraphs[index]
        paragraph = paragraphs[paragraph_id]
        if (
            paragraph.layout_class <= 1
            or paragraph.region_kind not in _INLINE_SCRIPT_REGION_KINDS
        ):
            continue
        if len(chars) != 3 or "".join(char.get_text() for char in chars) != "/or":
            continue
        if any(
            getattr(char, "_pdf2zh_layout_class", None) == 0
            or not 0.9 * paragraph.size <= char.size <= 1.1 * paragraph.size
            or _is_non_horizontal_text_matrix(char.matrix)
            for char in chars
        ):
            continue
        # Some publishers use a math-font slash even in ordinary and/or prose.
        # The two letters must still be text glyphs on the same baseline and
        # touching the slash; do not release mathematical o/r expressions.
        if any(
            not _is_non_math_text_font(char.fontname)
            or re.search(r"(?:Mono|Code|^CMTT|^CMITT)", _font_name(char.fontname), re.I)
            for char in chars[1:]
        ):
            continue
        if (
            max(_char_baseline(char) for char in chars)
            - min(_char_baseline(char) for char in chars)
            > 0.15 * paragraph.size
        ):
            continue
        if any(
            not -0.12 * paragraph.size <= b.x0 - a.x1 <= 0.20 * paragraph.size
            for a, b in zip(chars, chars[1:])
        ):
            continue
        marker = f"{{v{index}}}"
        source = segments[paragraph_id]
        if source.count(marker) != 1:
            continue
        left, right = source.split(marker)
        if re.search(r"\band\s*$", left, re.I) and re.match(
            r"\s+[A-Za-z]{2,}\b", right
        ):
            segments[paragraph_id] = left.rstrip() + "/or" + right


def _split_trailing_prose_punctuation(
    chars: list[LTChar],
) -> tuple[list[LTChar], str]:
    """Detach only terminal sentence punctuation swallowed by a formula run.

    Citation separators and punctuation inside an expression remain part of the
    formula.  Requiring a non-punctuation glyph to remain also avoids turning a
    punctuation-only preserved/display run into prose.
    """
    split_at = len(chars)
    while split_at:
        value = chars[split_at - 1].get_text()
        if len(value) != 1 or value not in _PROSE_SENTENCE_PUNCTUATION:
            break
        char = chars[split_at - 1]
        if (
            value in ".,;:"
            and _MATH_FONT_RE.search(_font_name(getattr(char, "fontname", "")))
            and getattr(char, "size", 0) > 0
            and getattr(char, "x1", 0) - getattr(char, "x0", 0) >= 0.56 * char.size
        ):
            # A relational sign may decode as a period in a symbol subset.
            # A full-width operator must retain its original painted glyph.
            break
        split_at -= 1
    if split_at in {0, len(chars)}:
        return chars, ""
    prefix = "".join(char.get_text() for char in chars[:split_at])
    if any(
        prefix.count(left) > prefix.count(right)
        for left, right in (("[", "]"), ("(", ")"), ("{", "}"))
    ):
        return chars, ""
    return (
        chars[:split_at],
        "".join(char.get_text() for char in chars[split_at:]),
    )


def _split_punctuation_only_formula_run(
    chars: list[LTChar],
    *,
    has_prose_context: bool,
    paragraph_layout_class: int | None,
) -> tuple[list[LTChar], str, list[LTChar]]:
    """Release a closing delimiter that was isolated as a formula run.

    A PDF can emit the closing parenthesis of ``Eq. (2.1)`` in a separate font
    run.  Treating that one glyph as ``{vN}`` hides the balanced scientific
    reference from the translation validator.  Only punctuation-only closing
    runs beside established prose are released; display formulas, mathematical
    glyphs, class-0 regions, and opening delimiters remain protected.
    """

    if (
        not chars
        or not has_prose_context
        or paragraph_layout_class == 0
        or any(
            getattr(char, "_pdf2zh_layout_class", None) == 0
            or _MATH_FONT_RE.search(_formula_font_name(char)) is not None
            for char in chars
        )
    ):
        return chars, "", []
    text = "".join(char.get_text() for char in chars)
    if re.fullmatch(r"[\)\]\}）］】]+", text) is None:
        return chars, "", []
    if any(
        _is_non_horizontal_text_matrix(
            getattr(char, "_pdf2zh_source_text_state", None).matrix
            if getattr(char, "_pdf2zh_source_text_state", None) is not None
            else char.matrix
        )
        for char in chars
    ):
        return chars, "", []
    return [], text, chars


def _segment_contains_prose(text: str) -> bool:
    """Return whether a segment contains more than formula markers/spacing."""
    return bool(_FORMULA_MARKER_RE.sub("", text).strip())


_INLINE_SCRIPT_REGION_KINDS = frozenset(
    {
        "plain text",
        "title",
        "figure_caption",
        "table_caption",
        "table_footnote",
        "footnote",
        "table_cell",
        "algorithm",
    }
)


def _should_attach_unlabelled_closing_punctuation(
    previous, current, previous_class, current_class, previous_region
) -> bool:
    """Keep a touching line-final mark with text just outside a detected box."""
    if (
        previous is None
        or current_class != 1
        or previous_class <= 1
        or previous_region
        not in {
            "plain text",
            "title",
            "figure_caption",
            "table_caption",
            "table_footnote",
        }
        or current.get_text() not in {".", ",", ";", ":", "!", "?", ")", "]", "}"}
        or previous.fontname != current.fontname
    ):
        return False
    size = float(previous.size)
    if size <= 0 or abs(float(current.size) - size) > size * 0.05:
        return False
    if any(
        abs(float(char.matrix[i])) > 1e-5
        for char in (previous, current)
        for i in (1, 2)
    ):
        return False
    return (
        abs(float(current.y0) - float(previous.y0)) <= size * 0.1
        and -size * 0.05 <= float(current.x0) - float(previous.x1) <= size * 0.15
    )


def _touching_text_glyphs(
    left: LTChar, right: LTChar, *, max_gap: float = 0.12
) -> bool:
    """Recognize horizontal glyphs from one continuous, same-font text run."""

    size = float(left.size)
    return (
        size > 0
        and left.fontname == right.fontname
        and abs(float(right.size) - size) <= 0.05 * size
        and abs(float(right.y0) - float(left.y0)) <= 0.10 * size
        and all(
            not _is_non_horizontal_text_matrix(char.matrix) for char in (left, right)
        )
        and -0.05 * size <= float(right.x0) - float(left.x1) <= max_gap * size
    )


def _attach_overlapping_region_punctuation(
    previous, current, previous_class, current_class, previous_kind, current_kind
):
    if (
        previous is None
        or previous_class <= 1
        or current_class <= 1
        or previous_class == current_class
        or previous_kind != "plain text"
        or current_kind != "plain text"
        or current.get_text().strip()
        not in {"", ",", ".", ";", ":", '"', "'", "”", "’"}
    ):
        return False
    em = max(float(previous.size), float(current.size), 1.0)
    return bool(
        previous.fontname == current.fontname
        and abs(previous.size - current.size) <= 0.05 * em
        and abs(previous.y0 - current.y0) <= 0.10 * em
        and -0.20 * em <= current.x0 - previous.x1 <= 0.25 * em
        and not _is_non_horizontal_text_matrix(current.matrix)
    )


def _recover_detector_boundary_text(
    chars: list[LTChar],
    layout: np.ndarray,
    region_types: dict[int, str],
    protected_ids: set[int],
    is_formula: Callable[[str, str], bool],
) -> dict[int, int]:
    """Recover complete words and reference labels clipped by text-box edges.

    Detector edges are not linguistic boundaries. Only bridge touching source
    glyphs between plain-text/background regions; never move protected glyphs,
    formulas, other region types, or text across a real source space.
    """

    height, width = layout.shape
    classes = [
        int(
            layout[
                min(max(int(c.y0), 0), height - 1), min(max(int(c.x0), 0), width - 1)
            ]
        )
        for c in chars
    ]

    def eligible(index: int) -> bool:
        char = chars[index]
        cls = classes[index]
        return (
            object_id(char) not in protected_ids
            and (
                cls == 1
                or (
                    cls > 1
                    and region_types.get(cls)
                    in {
                        "plain text",
                        "title",
                        "figure_caption",
                        "table_caption",
                        "table_footnote",
                    }
                )
            )
            and not is_formula(char.fontname, char.get_text())
            and not getattr(char, "_pdf2zh_scan_fragment", False)
        )

    recovered: dict[int, int] = {}
    for index, char in enumerate(chars):
        # A long link can overhang a column and wrap just before the
        # double slash. Recover only the literal scheme on that row when
        # the full host resumes in the same paragraph on the next one.
        if (
            index >= 4
            and index + 2 < len(chars)
            and char.get_text() == ":"
            and classes[index] == 1
            and chars[index + 1].get_text() == chars[index + 2].get_text() == "/"
            and region_types.get(classes[index + 1]) == "plain text"
            and 0.7 * char.size < char.y0 - chars[index + 1].y0 < 1.7 * char.size
        ):
            start = next(
                (
                    pos
                    for pos in (index - 5, index - 4)
                    if pos >= 0
                    and "".join(c.get_text() for c in chars[pos : index + 1])
                    in {"http:", "https:"}
                ),
                None,
            )
            if (
                start is not None
                and classes[start] == classes[index + 1]
                and all(
                    classes[j] in {classes[start], 1}
                    and eligible(j)
                    and _touching_text_glyphs(chars[j - 1], chars[j], max_gap=0.15)
                    for j in range(start + 1, index + 1)
                )
            ):
                for glyph in chars[start + 1 : index + 1]:
                    recovered[object_id(glyph)] = classes[start]
        # A hyphen that just misses the text box at the end of a physical
        # line still belongs to its word, including at a page boundary.
        if (
            index >= 2
            and char.get_text() == "-"
            and (
                classes[index] == 1
                or (
                    index + 1 < len(chars)
                    and region_types.get(classes[index]) == "plain text"
                    and classes[index] != classes[index - 1] == classes[index + 1]
                    and chars[index + 1].get_text().islower()
                    and eligible(index + 1)
                )
            )
            and region_types.get(classes[index - 1]) == "plain text"
            and classes[index - 2] == classes[index - 1]
            and all(eligible(i) for i in (index - 2, index - 1, index))
            and all(c.get_text().islower() for c in chars[index - 2 : index])
            and _touching_text_glyphs(chars[index - 1], char, max_gap=0.08)
            and (
                index == len(chars) - 1
                or abs(_char_baseline(chars[index + 1]) - _char_baseline(char))
                > 0.7 * char.size
            )
        ):
            recovered[object_id(char)] = classes[index - 1]
        if (
            6 <= index < len(chars) - 1
            and char.get_text() == "/"
            and chars[index - 1].get_text() == "/"
            and classes[index] != classes[index - 1] == classes[index + 1]
            and region_types.get(classes[index - 1]) == "plain text"
            and eligible(index)
            and _touching_text_glyphs(chars[index - 1], char, max_gap=0.1)
            and 0.6 * char.size < char.y0 - chars[index + 1].y0 < 1.9 * char.size
            and re.search(
                r"https?://$",
                "".join(c.get_text() for c in chars[max(0, index - 7) : index + 1]),
                re.I,
            )
        ):
            recovered[object_id(char)] = classes[index - 1]
        # A trailing PDF space just outside a box can strand a title or
        # split a sentence. Some publishers overlap two trailing spaces
        # slightly. Bridge only into the next line of the same detection.
        if (
            0 < index < len(chars) - 1
            and char.get_text() == " "
            and classes[index] <= 1
            and classes[index - 1] == classes[index + 1]
            and region_types.get(classes[index - 1])
            in {"figure_caption", "table_caption"}
            and object_id(char) not in protected_ids
            and 0.6 * char.size < char.y0 - chars[index + 1].y0 < 1.8 * char.size
            and chars[index + 1].x0 < char.x0
            and _touching_text_glyphs(chars[index - 1], char, max_gap=0.2)
        ):
            recovered[object_id(char)] = classes[index - 1]
        if (
            0 < index < len(chars) - 1
            and classes[index] == 1
            and char.get_text() == " "
            and region_types.get(classes[index - 1]) in {"title", "plain text"}
            and eligible(index)
        ):
            end = index + 1
            while (
                end < len(chars)
                and end - index < 3
                and classes[end] == 1
                and chars[end].get_text() == " "
                and eligible(end)
                and abs(char.y0 - chars[end].y0) < 0.1 * char.size
                and abs(char.x0 - chars[end].x0) < 0.4 * char.size
            ):
                end += 1
            previous = chars[index - 1]
            if (
                end < len(chars)
                and classes[index - 1] == classes[end]
                and 0.6 * char.size <= char.y0 - chars[end].y0 <= 1.8 * char.size
                and (
                    _touching_text_glyphs(previous, char, max_gap=0.2)
                    or (
                        previous.get_text() == " "
                        and eligible(index - 1)
                        and previous.fontname == char.fontname
                        and abs(previous.y0 - char.y0) < 0.1 * char.size
                        and -0.2 * char.size <= char.x0 - previous.x1 <= 0
                    )
                )
            ):
                for space in chars[index:end]:
                    recovered[object_id(space)] = classes[index - 1]
        if char.get_text() != "[" or classes[index] != 1 or not eligible(index):
            continue
        # A full numbered marker followed by an author-like capital is required;
        # arbitrary parentheses and mathematical bracket expressions stay put.
        cursor = index + 1
        digits = 0
        target_class = classes[cursor] if cursor < len(chars) else 1
        while cursor < len(chars) and digits < 4:
            candidate = chars[cursor]
            if (
                re.fullmatch(r"[0-9]", candidate.get_text()) is None
                or classes[cursor] != target_class
                or not eligible(cursor)
                or not _touching_text_glyphs(chars[cursor - 1], candidate)
            ):
                break
            digits += 1
            cursor += 1
        if (
            digits == 0
            or target_class <= 1
            or cursor + 1 >= len(chars)
            or chars[cursor].get_text() != "]"
            or classes[cursor] != target_class
            or not eligible(cursor)
            or not _touching_text_glyphs(chars[cursor - 1], chars[cursor])
        ):
            continue
        following = cursor + 1
        while following < len(chars) and chars[following].get_text() == " ":
            following += 1
        if (
            following < len(chars)
            and re.fullmatch(r"[A-Z]", chars[following].get_text())
            and classes[following] == target_class
            and eligible(following)
            and _touching_text_glyphs(chars[cursor], chars[following], max_gap=0.8)
            and float(chars[following].x0) - float(chars[cursor].x1)
            >= 0.15 * chars[cursor].size
        ):
            recovered[object_id(char)] = target_class

    clipped_words: list[tuple[int, int, int]] = []
    index = 0
    while index < len(chars):
        start = index
        if (
            not eligible(index)
            or re.fullmatch(r"[A-Za-z]", chars[index].get_text()) is None
        ):
            index += 1
            continue
        index += 1
        while (
            index < len(chars)
            and eligible(index)
            and re.fullmatch(r"[A-Za-z]", chars[index].get_text()) is not None
            and _touching_text_glyphs(chars[index - 1], chars[index])
        ):
            index += 1
        run_classes = classes[start:index]
        word = "".join(char.get_text() for char in chars[start:index])
        if (
            len(word) < 3
            or not any(c.islower() for c in word)
            or len(set(run_classes)) < 2
        ):
            continue
        target_class = next((cls for cls in run_classes if cls > 1), None)
        if target_class is None:
            continue
        if any(region_types.get(cls) == "title" for cls in run_classes):
            # A centred second title line can begin a few pixels to the
            # left of its detection. Reattach only the touching word edge.
            if (
                set(run_classes) == {1, target_class}
                and run_classes.count(1) == 1
                and 1 in (run_classes[0], run_classes[-1])
                and len(word) >= 4
            ):
                recovered.update(
                    (object_id(ch), target_class) for ch in chars[start:index]
                )
            continue
        caption_kinds = {"figure_caption", "table_caption", "table_footnote"}
        if all(
            cls > 1 and region_types.get(cls) in caption_kinds for cls in run_classes
        ):
            # A detector can bisect a caption word across two positive text
            # boxes ("dat" / "a is"). Reunite its continuous same-line caption
            # component, stopping at real column gaps and protected content.
            em = float(chars[start].size)
            baseline = _char_baseline(chars[start])
            row = sorted(
                (
                    i
                    for i, candidate in enumerate(chars)
                    if eligible(i)
                    and region_types.get(classes[i]) in caption_kinds
                    and abs(_char_baseline(candidate) - baseline) <= 0.2 * em
                ),
                key=lambda i: chars[i].x0,
            )
            component = []
            for position in row:
                if (
                    component
                    and chars[position].x0 - chars[component[-1]].x1 > 0.8 * em
                ):
                    if start in component:
                        break
                    component = []
                component.append(position)
            if start in component:
                recovered.update((object_id(chars[i]), target_class) for i in component)
            continue
        if set(run_classes) == {1, target_class}:
            clipped_words.append((start, index, target_class))
        # Require preceding prose on the same source line. An isolated Roman
        # mathematical label must not become prose merely by touching a box.
        previous = start - 1
        while previous >= 0 and chars[previous].get_text() == " ":
            previous -= 1
        if (
            previous < 1
            or not eligible(previous)
            or not eligible(previous - 1)
            or classes[previous] != target_class
            or classes[previous - 1] != target_class
            or any(
                re.fullmatch(r"[A-Za-z]", chars[pos].get_text()) is None
                for pos in (previous - 1, previous)
            )
            or not _touching_text_glyphs(chars[previous - 1], chars[previous])
            or not _touching_text_glyphs(chars[previous], chars[start], max_gap=0.8)
            or float(chars[start].x0) - float(chars[previous].x1)
            < 0.15 * chars[start].size
        ):
            continue
        recovered.update((object_id(char), target_class) for char in chars[start:index])
    # A narrow detector box can clip *both* ends of one ordinary source line.
    # Two bisected words prove that neither box edge is a linguistic boundary,
    # even when a formula or sentence punctuation precedes those words. Restore
    # that continuous line as one paragraph; protected layout classes are never
    # released, and mathematical fonts still use the original formula path.
    for left, right in zip(clipped_words, clipped_words[1:]):
        start, left_end, target_class = left
        right_start, end, right_class = right
        if (
            target_class != right_class
            or classes[start] != 1
            or classes[left_end - 1] != target_class
            or classes[right_start] != target_class
            or classes[end - 1] != 1
        ):
            continue
        anchor = chars[start]
        em = float(anchor.size)
        baseline = _char_baseline(anchor)

        def on_line(pos: int) -> bool:
            candidate = chars[pos]
            return (
                object_id(candidate) not in protected_ids
                and classes[pos] in {1, target_class}
                and not getattr(candidate, "_pdf2zh_scan_fragment", False)
                and not _is_non_horizontal_text_matrix(candidate.matrix)
                and 0.65 * em <= float(candidate.size) <= 1.05 * em
                and abs(_char_baseline(candidate) - baseline) <= 0.25 * em
            )

        def connected(a: int, b: int) -> bool:
            return (
                on_line(a)
                and on_line(b)
                and -0.25 * em <= float(chars[b].x0) - float(chars[a].x1) <= 0.8 * em
            )

        if not all(connected(pos, pos + 1) for pos in range(start, end - 1)):
            continue
        # Several full prose words between the two cut words distinguish a
        # sentence from an isolated Roman label or names beside an equation.
        interior = [
            ch
            for ch in chars[left_end:right_start]
            if not is_formula(ch.fontname, ch.get_text())
        ]
        if len(re.findall(r"[A-Za-z]{3,}", _reconstruct_italic_run(interior))) < 3:
            continue
        while start > 0 and connected(start - 1, start):
            start -= 1
        while end < len(chars) and connected(end - 1, end):
            end += 1
        recovered.update(
            (object_id(chars[pos]), target_class)
            for pos in range(start, end)
            if classes[pos] == 1
        )
    # A box can begin after a short grammatical prefix on each source line,
    # e.g. "The | wafer ..." and "is e|xposed ...". Recover that prefix only
    # with several same-line body words to its right. Source gaps, other boxes,
    # mathematical labels, and protected/rotated glyphs remain boundaries.
    for boundary in range(1, len(chars)):
        target_class = classes[boundary]
        if target_class <= 1 or classes[boundary - 1] != 1 or not eligible(boundary):
            continue

        def adjacent(a, b):
            return (
                eligible(a)
                and eligible(b)
                and classes[a] in {1, target_class}
                and classes[b] in {1, target_class}
                and _touching_text_glyphs(chars[a], chars[b], max_gap=0.8)
            )

        start, end = boundary - 1, boundary + 1
        while start > 0 and classes[start - 1] == 1 and adjacent(start - 1, start):
            start -= 1
        while (
            end < len(chars) and classes[end] == target_class and adjacent(end - 1, end)
        ):
            end += 1
        prefix = _reconstruct_italic_run(chars[start:boundary]).strip()
        body = _reconstruct_italic_run(chars[boundary:end])
        if (
            adjacent(boundary - 1, boundary)
            and re.fullmatch(
                r"(?:The|the|An|an|A|a|It|it|is|are|was|were)(?:\s+[a-z]{1,6})?", prefix
            )
            and len(re.findall(r"[A-Za-z]{3,}", body)) >= 3
        ):
            recovered.update(
                (object_id(char), target_class) for char in chars[start:boundary]
            )
    return recovered


def _should_bridge_cross_class_inline_script(
    previous: LTChar | None,
    candidate: LTChar,
    paragraph_text: str,
    paragraph_size: float,
    previous_class: int,
    candidate_class: int,
    previous_region_kind: str,
    candidate_region_kind: str,
) -> bool:
    """Recognize a script split from its base by overlapping detector boxes."""
    if (
        previous is None
        or previous_class == 0
        or candidate_class == 0
        or previous_class == candidate_class
        or previous_region_kind != candidate_region_kind
        or previous_region_kind not in _INLINE_SCRIPT_REGION_KINDS
        or paragraph_size <= 0
        or re.search(r"(?:^|[^A-Za-z])([A-Za-z])$", paragraph_text.rstrip()) is None
        or re.fullmatch(r"[A-Za-z0-9]", previous.get_text()) is None
        or re.fullmatch(r"[A-Za-z0-9]", candidate.get_text()) is None
        or float(previous.size) < 0.90 * paragraph_size
        or float(candidate.size) >= 0.79 * paragraph_size
    ):
        return False
    gap = float(candidate.x0) - float(previous.x1)
    if gap < -0.25 * paragraph_size or gap > 0.30 * paragraph_size:
        return False
    previous_center = (float(previous.y0) + float(previous.y1)) / 2
    candidate_center = (float(candidate.y0) + float(candidate.y1)) / 2
    offset = abs(candidate_center - previous_center)
    if offset < 0.10 * paragraph_size or offset > 0.70 * paragraph_size:
        return False
    vertical_overlap = min(float(previous.y1), float(candidate.y1)) - max(
        float(previous.y0),
        float(candidate.y0),
    )
    return vertical_overlap > 0


def _should_continue_cross_class_inline_script(
    chars: list[LTChar],
    previous: LTChar | None,
    candidate: LTChar,
    paragraph_size: float,
    previous_actual_class: int,
    candidate_class: int,
    logical_region_kind: str,
    candidate_region_kind: str,
) -> bool:
    """Continue a cross-class script after its first glyph was bridged."""
    if (
        not chars
        or previous is None
        or previous_actual_class != candidate_class
        or candidate_class == 0
        or logical_region_kind != candidate_region_kind
        or logical_region_kind not in _INLINE_SCRIPT_REGION_KINDS
        or paragraph_size <= 0
        or float(candidate.size) >= 0.79 * paragraph_size
        or re.fullmatch(r"[A-Za-z0-9]", candidate.get_text()) is None
        or not _should_extend_formula_run(chars, candidate)
    ):
        return False
    previous_center = (float(previous.y0) + float(previous.y1)) / 2
    candidate_center = (float(candidate.y0) + float(candidate.y1)) / 2
    return abs(candidate_center - previous_center) <= 0.12 * paragraph_size


def _should_bridge_formula_inline_script(
    chars: list[LTChar],
    previous: LTChar | None,
    candidate: LTChar,
    paragraph_size: float,
    previous_actual_class: int,
    candidate_class: int,
    logical_region_kind: str,
    candidate_region_kind: str,
) -> bool:
    """Keep a detector-split subscript attached to its formula base.

    A layout detector can assign the full-size mathematical base to the prose
    box while assigning its smaller Latin subscript to a neighbouring box.  In
    that case the base has already started ``chars``, but the ordinary-font
    script would otherwise become its own translatable paragraph (for example,
    ``phi`` followed by ``mj``).  Join only an adjacent, vertically displaced,
    reduced-size alphanumeric run in the same semantic region.  The following
    script glyphs are handled by ``_should_continue_cross_class_inline_script``.
    """

    if (
        not chars
        or previous is None
        or chars[-1] is not previous
        or previous_actual_class == 0
        or candidate_class == 0
        or previous_actual_class == candidate_class
        or logical_region_kind != candidate_region_kind
        or logical_region_kind not in _INLINE_SCRIPT_REGION_KINDS
        or paragraph_size <= 0
        or re.fullmatch(r"[A-Za-z0-9]", candidate.get_text()) is None
        or float(candidate.size) >= 0.79 * paragraph_size
    ):
        return False

    if float(previous.size) < 0.90 * paragraph_size:
        # A power and a lower index can be emitted one after the other.
        # The lower index can fall inside the next paragraph's detection.
        # Require the same full-size base, opposite baseline shifts and
        # overlapping script columns, not merely another small letter.
        if len(chars) < 2 or re.fullmatch(r"[A-Za-z0-9]", previous.get_text()) is None:
            return False
        base = chars[-2]
        overlap = min(previous.x1, candidate.x1) - max(previous.x0, candidate.x0)
        offsets = [
            (_char_baseline(ch) - _char_baseline(base)) / paragraph_size
            for ch in (previous, candidate)
        ]
        return (
            0.9 * paragraph_size <= base.size <= 1.15 * paragraph_size
            and 0.4 * paragraph_size <= previous.size < 0.79 * paragraph_size
            and 0.4 * paragraph_size <= candidate.size
            and abs(previous.size - candidate.size) <= 0.13 * paragraph_size
            and -0.7 <= min(offsets) <= -0.12
            and 0.12 <= max(offsets) <= 0.7
            and overlap > 0.08 * paragraph_size
            and all(
                -0.2 * paragraph_size <= ch.x0 - base.x1 <= 0.35 * paragraph_size
                for ch in (previous, candidate)
            )
        )

    right_edge = max(float(char.x1) for char in chars)
    gap = float(candidate.x0) - right_edge
    if gap < -0.25 * paragraph_size or gap > 0.30 * paragraph_size:
        return False

    previous_center = (float(previous.y0) + float(previous.y1)) / 2
    candidate_center = (float(candidate.y0) + float(candidate.y1)) / 2
    offset = abs(candidate_center - previous_center)
    if offset < 0.10 * paragraph_size or offset > 0.70 * paragraph_size:
        return False

    vertical_overlap = min(float(previous.y1), float(candidate.y1)) - max(
        float(previous.y0),
        float(candidate.y0),
    )
    return vertical_overlap > 0


def _formula_font_name(char: LTChar) -> str:
    name = char.fontname
    if isinstance(name, bytes):
        try:
            name = name.decode("utf-8")
        except UnicodeDecodeError:
            return ""
    return str(name).split("+")[-1]


def _should_absorb_trailing_formula_base(
    previous: LTChar | None,
    candidate: LTChar,
    paragraph_text: str,
    paragraph_size: float,
    previous_formula: list[LTChar] | None = None,
) -> bool:
    """Pull a split one-letter base into its following formula glyph run.

    Publisher PDFs sometimes emit an ordinary-font base first and its accent,
    script, or delimiters afterwards in content order.  Keeping the base as prose
    makes the accent render after it instead of over it.  This predicate accepts
    only a trailing standalone Latin base with strongly formula-like geometry.
    """
    if (
        previous is None
        or paragraph_size <= 0
        or re.search(r"(?:^|[^A-Za-z])([A-Za-z])$", paragraph_text.rstrip()) is None
        or re.fullmatch(r"[A-Za-z]", previous.get_text()) is None
    ):
        return False
    gap = float(candidate.x0) - float(previous.x1)
    vertical_overlap = min(float(previous.y1), float(candidate.y1)) - max(
        float(previous.y0),
        float(candidate.y0),
    )
    if vertical_overlap <= 0:
        return False

    font_name = _formula_font_name(candidate)
    if (
        candidate.get_text() in {"=", "≡", "≈", "≤", "≥", "<", ">", "∝"}
        and _is_prose_emphasis_font(previous.fontname)
        and -0.1 * paragraph_size <= gap <= 0.85 * paragraph_size
        and abs(_char_baseline(previous) - _char_baseline(candidate))
        < 0.2 * paragraph_size
    ):
        return True
    if re.fullmatch(r"AdvP[0-9A-Fa-f]+", font_name, re.IGNORECASE):
        # Vector accents and out-of-order delimiters overlap (or nearly overlap)
        # the ordinary base they visually decorate.
        return (
            gap <= 0.18 * paragraph_size
            and float(candidate.x1) >= float(previous.x0) - 0.10 * paragraph_size
        )

    previous_center = (float(previous.y0) + float(previous.y1)) / 2
    candidate_center = (float(candidate.y0) + float(candidate.y1)) / 2
    if (
        float(candidate.size) < 0.79 * paragraph_size
        and _is_non_math_text_font(previous.fontname)
        and -0.20 * paragraph_size <= gap <= 0.25 * paragraph_size
        and 0.10 * paragraph_size
        <= previous_center - candidate_center
        <= 0.70 * paragraph_size
    ):
        return True
    if (
        float(candidate.size) < 0.79 * paragraph_size
        and previous_formula
        and re.search(r"\{v\d+\}[ \t]+[A-Za-z]$", paragraph_text) is not None
        and -0.20 * paragraph_size <= gap <= 0.20 * paragraph_size
        and 0.10 * paragraph_size
        <= abs(candidate_center - previous_center)
        <= 0.70 * paragraph_size
    ):
        return True

    # Differential notation is the only full-size ordinary base admitted here.
    # It must bridge an existing formula island directly to a following math glyph.
    if previous.get_text() != "d" or not previous_formula:
        return False
    previous_formula_right = max(float(char.x1) for char in previous_formula)
    candidate_text = candidate.get_text()
    candidate_is_math = _MATH_FONT_RE.search(font_name) is not None or (
        bool(candidate_text)
        and (
            unicodedata.category(candidate_text[0]) in {"Lm", "Mn", "Sk", "Sm"}
            or ord(candidate_text[0]) in range(0x370, 0x400)
        )
    )
    return (
        -0.10 * paragraph_size
        <= float(previous.x0) - previous_formula_right
        <= 0.45 * paragraph_size
        and -0.10 * paragraph_size <= gap <= 0.12 * paragraph_size
        and candidate_is_math
    )


def _remove_absorbed_formula_base(
    paragraph_text: str,
    base: str,
    previous_formula: list[LTChar] | None,
    base_char: LTChar,
    paragraph_size: float,
    candidate: LTChar | None = None,
) -> str:
    """Remove an absorbed base and only a geometry-confirmed formula-island gap."""
    if not paragraph_text.endswith(base):
        return paragraph_text
    result = paragraph_text[: -len(base)]
    if not previous_formula or paragraph_size <= 0:
        return result
    marker_space = re.search(r"(\{v\d+\})([ \t]+)$", result)
    if marker_space is None:
        return result
    previous_right = max(float(char.x1) for char in previous_formula)
    base_gap = float(base_char.x0) - previous_right
    candidate_gap = (
        float(candidate.x0) - previous_right if candidate is not None else float("inf")
    )
    # An overprint accent/delimiter can start to the left of its ordinary-font
    # base.  In that case the base itself may appear slightly too far from the
    # preceding formula atom even though the current glyph visibly bridges the
    # island.  Accept either measurement, but only after the source text proved
    # this was a direct ``{vN} <single-letter>`` boundary above.
    if (
        -0.20 * paragraph_size <= base_gap <= 0.60 * paragraph_size
        or -0.20 * paragraph_size <= candidate_gap <= 0.60 * paragraph_size
    ):
        return result[: marker_space.start(2)]
    return result


_FORMULA_TRAILING_BOUNDARY = frozenset(",.;，。；")
_FORMULA_OPENING_OR_OPERATOR = frozenset("([{（［{=:+-−×·/∫∑∏√")
_FORMULA_CLOSING = frozenset(")] }）］}".replace(" ", ""))


_SPLIT_MATH_ISLAND_RE = re.compile(
    r"(?P<prefix>[A-Za-z]\s+)"
    r"\{v(?P<a>\d+)\}\s*\{v(?P<b>\d+)\}"
    r"(?P<middle>\s*[,;:]\s*[A-Za-z]\s*)"
    r"\{v(?P<c>\d+)\}"
)

_ENCLOSING_SPLIT_MATH_RE = re.compile(
    r"(?<![A-Za-z])(?P<left>[A-Za-z])\s*"
    r"\{v(?P<a>\d+)\}"
    r"(?P<middle>(?:\s*[,;:]\s*|\s+))"
    r"(?P<right>[A-Za-z])\s*"
    r"\{v(?P<b>\d+)\}"
)


def _merge_split_radical_numbers(
    segments: list[str],
    formulas: list[list[LTChar]],
    formula_lines: list[list[LTLine]],
    formula_paragraphs: list[int],
    paragraph_text_chars: list[list[LTChar]],
) -> None:
    """Keep a number under an out-of-order radical in its original formula.

    Some math fonts draw the overbar before the ordinary-font radicand and
    the radical sign afterwards. Serializing these as two placeholders with
    a prose number between them duplicates their overlapping horizontal span.
    Rejoin only numbers visibly enclosed by matching raised math glyphs.
    """
    pattern = re.compile(r"\{v(\d+)\}([0-9]+)\{v(\d+)\}")
    for paragraph_id, text in enumerate(segments):
        for match in list(pattern.finditer(text))[::-1]:
            left_id, right_id = int(match[1]), int(match[3])
            if max(left_id, right_id) >= len(formulas) or left_id == right_id:
                continue
            if any(formula_paragraphs[i] != paragraph_id for i in (left_id, right_id)):
                continue
            left, right = formulas[left_id], formulas[right_id]
            if (
                not left
                or not right
                or any(
                    getattr(char, "_pdf2zh_layout_class", None) == 0
                    for char in left + right
                )
            ):
                continue
            em = max(float(char.size) for char in left + right)
            if em <= 0:
                continue
            overlap_left = min(float(char.x0) for char in right)
            overlap_right = max(float(char.x1) for char in left)
            if not 0.3 * em <= overlap_right - overlap_left <= 5 * em:
                continue
            candidates = [
                char
                for char in paragraph_text_chars[paragraph_id]
                if char.get_text().isdigit()
                and overlap_left <= float(char.x0) < overlap_right
                and float(char.x1) <= overlap_right + 0.15 * em
                and 0.9 * em <= float(char.size) <= 1.1 * em
                and any(
                    abs(float(other.y0) - float(char.y0)) <= 0.15 * em
                    for other in right
                )
            ]
            candidates.sort(key=lambda char: float(char.x0))
            if "".join(char.get_text() for char in candidates) != match[2]:
                continue
            number_left = float(candidates[0].x0)
            number_right = float(candidates[-1].x1)
            baseline = float(candidates[0].y0)
            bars = [
                char
                for char in left
                if _MATH_FONT_RE.search(_formula_font_name(char))
                and 0.4 * em <= float(char.y0) - baseline <= 1.1 * em
                and float(char.x0) >= number_left - 0.15 * em
                and float(char.x1) <= number_right + 0.15 * em
            ]
            if not bars or not any(
                _MATH_FONT_RE.search(_formula_font_name(char))
                and float(char.x0) < number_left
                and abs(float(char.x1) - number_left) <= 0.20 * em
                and abs(float(char.y0) - float(bars[0].y0)) <= 0.15 * em
                for char in right
            ):
                continue
            formulas[left_id] = left + candidates + right
            formula_lines[left_id].extend(formula_lines[right_id])
            text = text[: match.start()] + f"{{v{left_id}}}" + text[match.end() :]
        segments[paragraph_id] = text


def _merge_overlapping_split_math_islands(
    segments: list[str],
    formulas: list[list[LTChar]],
    formula_paragraphs: list[int],
    paragraph_text_chars: list[list[LTChar]],
) -> None:
    """Reunite a short formula whose enclosing glyphs occur late in PDF order.

    Some publishers emit ``m ∈ {c,q}`` as the membership glyph, ``c``, the
    comma/``q`` text, and finally both braces.  Independent placeholders then
    serialize the braces after their contents.  Merge only when the late group
    geometrically overlaps the preceding variable and encloses the intervening
    one-letter syntax on the same baseline.  Normal prose and merely adjacent
    independent formulas therefore remain untouched.
    """
    for paragraph_id, text in enumerate(segments):
        for match in list(_SPLIT_MATH_ISLAND_RE.finditer(text))[::-1]:
            a, b, c = (int(match.group(name)) for name in ("a", "b", "c"))
            if max(a, b, c) >= len(formulas):
                continue
            if any(formula_paragraphs[index] != paragraph_id for index in (a, b, c)):
                continue
            groups = (formulas[a], formulas[b], formulas[c])
            if any(not group or len(group) > 3 for group in groups):
                continue
            if any("\n" in "".join(ch.get_text() for ch in group) for group in groups):
                continue
            baseline = sum(float(ch.y0) for ch in groups[1]) / len(groups[1])
            size = max(float(ch.size) for group in groups for ch in group)
            if size <= 0 or any(
                abs(float(ch.y0) - baseline) > 0.30 * size
                for group in groups
                for ch in group
            ):
                continue
            a_right = max(float(ch.x1) for ch in groups[0])
            b_left = min(float(ch.x0) for ch in groups[1])
            b_right = max(float(ch.x1) for ch in groups[1])
            c_left = min(float(ch.x0) for ch in groups[2])
            c_right = max(float(ch.x1) for ch in groups[2])
            if not (
                -0.20 * size <= b_left - a_right <= 1.20 * size
                and c_left <= b_right + 0.10 * size
                and c_right > b_right
            ):
                continue
            middle_letters = re.findall(r"[A-Za-z]", match.group("middle"))
            if len(middle_letters) != 1:
                continue
            candidates = [
                ch
                for ch in paragraph_text_chars[paragraph_id]
                if ch.get_text() in ",;:" + middle_letters[0]
                and abs(float(ch.y0) - baseline) <= 0.30 * size
                and b_right - 0.15 * size <= float(ch.x0) <= c_right + 0.15 * size
            ]
            if not any(ch.get_text() == middle_letters[0] for ch in candidates):
                continue
            formulas[a] = groups[0] + groups[1] + candidates + groups[2]
            segments[paragraph_id] = (
                text[: match.start()]
                + match.group("prefix")
                + f"{{v{a}}}"
                + text[match.end() :]
            )

        text = segments[paragraph_id]
        for match in list(_ENCLOSING_SPLIT_MATH_RE.finditer(text))[::-1]:
            a, b = (int(match.group(name)) for name in ("a", "b"))
            if max(a, b) >= len(formulas):
                continue
            if any(formula_paragraphs[index] != paragraph_id for index in (a, b)):
                continue
            operator_group, enclosing_group = formulas[a], formulas[b]
            if (
                not operator_group
                or not enclosing_group
                or len(operator_group) > 3
                or len(enclosing_group) > 8
                or not any(
                    _MATH_FONT_RE.search(_formula_font_name(char))
                    for char in operator_group
                )
            ):
                continue
            size = max(
                float(char.size)
                for group in (operator_group, enclosing_group)
                for char in group
            )
            if size <= 0:
                continue
            baseline = sum(float(char.y0) for char in operator_group) / len(
                operator_group
            )
            if any(
                abs(float(char.y0) - baseline) > 0.30 * size
                for group in (operator_group, enclosing_group)
                for char in group
            ):
                continue
            operator_left = min(float(char.x0) for char in operator_group)
            operator_right = max(float(char.x1) for char in operator_group)
            enclosure_left = min(float(char.x0) for char in enclosing_group)
            enclosure_right = max(float(char.x1) for char in enclosing_group)
            if not (
                enclosure_left < operator_left - 0.10 * size
                and enclosure_right > operator_right + 0.50 * size
            ):
                continue

            text_chars = paragraph_text_chars[paragraph_id]
            left_candidates = [
                char
                for char in text_chars
                if char.get_text() == match.group("left")
                and abs(float(char.y0) - baseline) <= 0.30 * size
                and enclosure_left - 0.10 * size <= float(char.x0)
                and float(char.x1) <= operator_left + 0.20 * size
                and -0.10 * size <= float(char.x0) - enclosure_left <= 0.80 * size
            ]
            right_candidates = [
                char
                for char in text_chars
                if char.get_text() == match.group("right")
                and abs(float(char.y0) - baseline) <= 0.30 * size
                and operator_right - 0.20 * size <= float(char.x0)
                and float(char.x1) <= enclosure_right + 0.10 * size
                and -0.10 * size <= enclosure_right - float(char.x1) <= 2.00 * size
            ]
            if not left_candidates or not right_candidates:
                continue
            left_char = max(left_candidates, key=lambda char: float(char.x1))
            right_char = min(right_candidates, key=lambda char: float(char.x0))
            if left_char is right_char:
                continue
            middle_markers = [
                value for value in match.group("middle") if value in ",;:"
            ]
            middle_chars: list[LTChar] = []
            for marker in middle_markers:
                choices = [
                    char
                    for char in text_chars
                    if char.get_text() == marker
                    and char not in middle_chars
                    and abs(float(char.y0) - baseline) <= 0.30 * size
                    and operator_right - 0.10 * size
                    <= float(char.x0)
                    <= float(right_char.x0) + 0.10 * size
                ]
                if not choices:
                    break
                middle_chars.append(
                    min(
                        choices,
                        key=lambda char: abs(float(char.x0) - operator_right),
                    )
                )
            if len(middle_chars) != len(middle_markers):
                continue
            if not (
                enclosure_left
                <= float(left_char.x0)
                < float(left_char.x1)
                <= operator_left + 0.20 * size
                and operator_right - 0.20 * size
                <= float(right_char.x0)
                < float(right_char.x1)
                <= enclosure_right + 0.10 * size
                and any(
                    float(char.x1) <= float(left_char.x0) + 0.10 * size
                    for char in enclosing_group
                )
                and any(
                    float(char.x0) >= float(right_char.x1) - 0.10 * size
                    for char in enclosing_group
                )
            ):
                continue
            formulas[a] = (
                operator_group
                + [left_char]
                + middle_chars
                + [right_char]
                + enclosing_group
            )
            segments[paragraph_id] = (
                text[: match.start()] + f"{{v{a}}}" + text[match.end() :]
            )


def _split_formula_prose_boundaries(
    segments: list[str],
    formulas: list[list[LTChar]],
    formula_lines: list[list[LTLine]],
    formula_offsets: list[float],
    formula_paragraphs: list[int],
    paragraphs: list["Paragraph"],
    *,
    theorem_only: bool = False,
) -> None:
    """Split only closed-form prose/math mixtures into independent atoms.

    Some IEEE inline emphasis runs swallow a terminal mathematical variable,
    while others start with one variable and continue with a quoted prose label.
    Translating the complete run would allow the model to rewrite the variable;
    preserving it as one formula leaves the prose in English.  This pass keeps
    the one-glyph math atom in its original formula and creates a separate styled
    run for the natural-language side.

    The accepted shapes are deliberately narrow:

    * three-or-more-word italic prose, comma, one upper-case math variable;
    * one upper-case math variable followed by a short balanced-quote italic
      phrase.
    * one italic prose word followed by a reduced-size numeric footnote marker;
    * one math variable followed by the prose suffix ``-dimensional`` or an
      English ordinal suffix such as ``-th`` in an explicit ordinal context.

    Display formulas, vector-line formulas, class-0 content, non-horizontal or
    mixed-size prose, lower-case identifiers, and multi-glyph math tails fail
    closed through the checks below and ``_is_high_confidence_prose_italic``.
    """

    # Theorem prose is released as ordinary text and is backend independent.
    # Other branches prepare style runs for the Codex styled-text protocol.
    original_formula_count = len(formulas)

    def marker_for(formula_id: int) -> re.Pattern[str]:
        return re.compile(
            rf"\{{\s*v\s*{formula_id}\s*\}}",
            re.IGNORECASE,
        )

    def append_formula(
        chars: list[LTChar],
        paragraph_id: int,
        offset: float,
    ) -> int:
        formula_id = len(formulas)
        formulas.append(chars)
        formula_lines.append([])
        formula_offsets.append(offset)
        formula_paragraphs.append(paragraph_id)
        return formula_id

    def safe_boundary(
        left: LTChar,
        right: LTChar,
        paragraph_size: float,
    ) -> bool:
        """Accept only adjacent, same-line, full-size horizontal atoms."""

        if paragraph_size <= 0:
            return False
        for char in (left, right):
            state = getattr(char, "_pdf2zh_source_text_state", None)
            matrix = state.matrix if state is not None else char.matrix
            if _is_non_horizontal_text_matrix(matrix):
                return False
        left_size = float(left.size)
        right_size = float(right.size)
        if (
            left_size <= 0
            or right_size <= 0
            or not 0.90 <= left_size / paragraph_size <= 1.10
            or not 0.90 <= right_size / paragraph_size <= 1.10
            or max(left_size, right_size) / min(left_size, right_size) > 1.10
        ):
            return False
        em = max(left_size, right_size, 1.0)
        gap = float(right.x0) - float(left.x1)
        return (
            -0.10 * em <= gap <= 0.45 * em
            and abs(_char_baseline(left) - _char_baseline(right)) <= 0.15 * em
        )

    formula_text_by_paragraph: dict[int, list[str]] = {}
    for value, paragraph_id in zip(formulas, formula_paragraphs, strict=True):
        formula_text_by_paragraph.setdefault(paragraph_id, []).append(
            "".join(char.get_text() for char in value)
        )
    theorem_paragraph_ids: set[int] = set()
    in_theorem = False
    theorem_segments = 0
    theorem_cue = re.compile(
        r"^\s*(?:Theorem|Lemma|Proposition|Corollary|Definition|Assumption)"
        r"(?:\s+(?:[A-Z]?\d+(?:\.\d+)*\b|"
        r"(?:[A-Z](?:\.\d+)*|[IVXLCDM]+)(?=\s*[.:(]))|\s*[.:(])",
        re.IGNORECASE,
    )
    for paragraph_id, segment in enumerate(segments):
        opaque_text = " ".join(formula_text_by_paragraph.get(paragraph_id, ()))
        if theorem_cue.search(segment):
            in_theorem = True
            theorem_segments = 0
        if not in_theorem:
            continue
        if theorem_segments and paragraphs[paragraph_id].region_kind == "title":
            in_theorem = False
            continue
        theorem_paragraph_ids.add(paragraph_id)
        theorem_segments += 1
        if re.search(r"\bProof\s*[.:]", segment + " " + opaque_text, re.IGNORECASE):
            in_theorem = False
        elif theorem_segments >= 16:
            in_theorem = False

    def split_theorem_run(
        chars: list[LTChar],
        paragraph_id: int,
    ) -> list[tuple[bool, list[LTChar], str]] | None:
        """Split theorem-statement italic prose from protected math atoms."""

        if paragraph_id not in theorem_paragraph_ids or not chars:
            return None
        if any(
            getattr(char, "_pdf2zh_layout_class", 0) == 0
            or _is_non_horizontal_text_matrix(
                getattr(char, "_pdf2zh_source_text_state", None).matrix
                if getattr(char, "_pdf2zh_source_text_state", None) is not None
                else char.matrix
            )
            for char in chars
        ):
            return None
        groups: list[tuple[bool, list[LTChar]]] = []
        for char in chars:
            is_prose = _is_prose_italic_font(char.fontname)
            if groups and groups[-1][0] == is_prose:
                groups[-1][1].append(char)
            else:
                groups.append((is_prose, [char]))
        if not any(is_prose for is_prose, _ in groups):
            return None
        if len(groups) > 1 and not any(
            _MATH_FONT_RE.search(_formula_font_name(char)) is not None
            for is_prose, group in groups
            if not is_prose
            for char in group
        ):
            return None
        prose_text = " ".join(
            _reconstruct_italic_run(group) for is_prose, group in groups if is_prose
        )
        words = re.findall(r"[^\W\d_]+(?:[-‐‑–—][^\W\d_]+)*", prose_text)
        if not words or not any(len(word) >= 3 for word in words):
            return None
        # An ordinary italic face can also encode mathematical identifiers.
        # Do not expose isolated variables merely because a theorem precedes them.
        if any(len(word) == 1 and word not in {"a", "A", "I"} for word in words):
            return None
        atoms: list[tuple[bool, list[LTChar], str]] = []
        for is_prose, group in groups:
            text = _reconstruct_italic_run(group) if is_prose else ""
            if is_prose and text and any(char.isalpha() for char in text):
                if any(
                    not (
                        char.isalpha() or char.isspace() or char in "-‐‑–—'’.,;:!?()[]"
                    )
                    for char in text
                ):
                    return None
                atoms.append((True, group, text))
            else:
                atoms.append((False, group, text))
        return atoms

    def boundary_separator(
        left: list[LTChar],
        right: list[LTChar],
        paragraph_size: float,
    ) -> str:
        if not left or not right:
            return ""
        right_text = right[0].get_text()
        if right_text and right_text[0] in ".,;:!?)]}）］】":
            return ""
        gap = float(right[0].x0) - float(left[-1].x1)
        em = max(float(left[-1].size), float(right[0].size), paragraph_size, 1.0)
        left_text = left[-1].get_text()
        if gap > 0.12 * em or (
            left_text
            and right_text
            and (left_text[-1].isalnum() or left_text[-1] in ")]）］")
            and right_text[0].isalnum()
        ):
            return " "
        return ""

    def has_natural_word_after_quote(text: str) -> bool:
        match = re.fullmatch(
            r"[\u201c\"](?:[A-Za-z][A-Za-z'-]*)[\u201d\"]\s+(.+)",
            text,
        )
        if match is None:
            return False
        return any(
            len(word) >= 3 and any(char.islower() for char in word)
            for word in re.findall(r"[A-Za-z][A-Za-z'-]*", match.group(1))
        )

    def split_superscript_footnote(
        chars: list[LTChar],
        paragraph_size: float,
    ) -> tuple[list[LTChar], list[LTChar]] | None:
        """Split ``samples²`` without treating mathematical powers as prose."""

        split_at = len(chars)
        while split_at and chars[split_at - 1].get_text().isdigit():
            split_at -= 1
        if split_at in {0, len(chars)}:
            return None
        prose = chars[:split_at]
        script = chars[split_at:]
        prose_text = _is_high_confidence_prose_italic(prose, paragraph_size)
        if (
            prose_text is None
            or re.fullmatch(r"[a-z][a-z'-]{3,}", prose_text) is None
            or not 1 <= len(script) <= 3
            or any(
                _MATH_FONT_RE.search(_formula_font_name(char)) is not None
                or not _is_non_math_text_font(char.fontname)
                for char in script
            )
        ):
            return None
        for char in (*prose[-1:], *script):
            state = getattr(char, "_pdf2zh_source_text_state", None)
            matrix = state.matrix if state is not None else char.matrix
            if _is_non_horizontal_text_matrix(matrix):
                return None
        if paragraph_size <= 0 or float(prose[-1].size) < 0.90 * paragraph_size:
            return None
        script_sizes = [float(char.size) for char in script]
        if (
            min(script_sizes) <= 0
            or max(script_sizes) >= 0.79 * paragraph_size
            or min(script_sizes) < 0.50 * paragraph_size
            or max(script_sizes) / min(script_sizes) > 1.08
        ):
            return None
        gap = float(script[0].x0) - float(prose[-1].x1)
        if not -0.25 * paragraph_size <= gap <= 0.30 * paragraph_size:
            return None
        prose_center = (float(prose[-1].y0) + float(prose[-1].y1)) / 2
        script_center = (float(script[0].y0) + float(script[0].y1)) / 2
        center_offset = abs(script_center - prose_center)
        vertical_overlap = min(float(prose[-1].y1), float(script[0].y1)) - max(
            float(prose[-1].y0), float(script[0].y0)
        )
        if (
            not 0.10 * paragraph_size <= center_offset <= 0.70 * paragraph_size
            or vertical_overlap <= 0
        ):
            return None
        for previous, current in zip(script, script[1:], strict=False):
            em = max(float(previous.size), float(current.size), 1.0)
            if (
                not -0.10 * em <= float(current.x0) - float(previous.x1) <= 0.45 * em
                or abs(_char_baseline(previous) - _char_baseline(current))
                > 0.12 * paragraph_size
            ):
                return None
        return prose, script

    def safe_plain_suffix(
        variable: LTChar,
        suffix: list[LTChar],
        paragraph_size: float,
    ) -> bool:
        if (
            not suffix
            or _MATH_FONT_RE.search(_formula_font_name(variable)) is None
            or any(
                _MATH_FONT_RE.search(_formula_font_name(char)) is not None
                or not _is_non_math_text_font(char.fontname)
                for char in suffix
            )
        ):
            return False
        return all(
            safe_boundary(left, right, paragraph_size)
            for left, right in zip(
                [variable, *suffix[:-1]],
                suffix,
                strict=True,
            )
        )

    for formula_id in range(original_formula_count):
        if formula_id >= len(formula_lines) or formula_lines[formula_id]:
            continue
        paragraph_id = formula_paragraphs[formula_id]
        if not 0 <= paragraph_id < len(paragraphs):
            continue
        paragraph = paragraphs[paragraph_id]
        if (
            paragraph.region_kind not in _INLINE_SCRIPT_REGION_KINDS
            or int(getattr(paragraph, "layout_class", 0)) == 0
        ):
            continue
        chars = formulas[formula_id]
        marker = marker_for(formula_id)
        if len(marker.findall(segments[paragraph_id])) != 1:
            continue
        _, closing_delimiters, _ = _split_punctuation_only_formula_run(
            chars,
            has_prose_context=_segment_contains_prose(segments[paragraph_id]),
            paragraph_layout_class=int(paragraph.layout_class),
        )
        if closing_delimiters and not theorem_only:
            segments[paragraph_id] = marker.sub(
                closing_delimiters,
                segments[paragraph_id],
                count=1,
            )
            continue
        if len(chars) < 4 or any(
            getattr(char, "_pdf2zh_layout_class", None) == 0 for char in chars
        ):
            continue
        offset = formula_offsets[formula_id]
        paragraph_size = float(paragraph.size)
        marker_match = marker.search(segments[paragraph_id])
        if marker_match is None:
            continue
        left_context = segments[paragraph_id][: marker_match.start()].rstrip()
        right_context = segments[paragraph_id][marker_match.end() :].lstrip()

        if (
            not theorem_only
            and paragraph.region_kind == "plain text"
            and re.search(
                r"(?:^|\s)\d{1,3}\.\s+[A-ZÀ-Þ][\w'’-]+,\s*[A-Z]\.", left_context
            )
        ):
            # A title-final chemical subscript can share its run with
            # punctuation, an italic journal name and the publication year.
            formula = re.search(r"\b((?:[A-Z][a-z]?){2,8})$", left_context)
            if (
                formula
                and len(chemical_formula_elements(formula[1])) >= 2
                and chars[0].get_text().isdigit()
                and chars[1].get_text() == "."
                and 0.45 * paragraph_size < chars[0].size < 0.9 * paragraph_size
                and _char_baseline(chars[0])
                < _char_baseline(chars[1]) - 0.08 * paragraph_size
                and is_subscript_venue(
                    "".join(ch.get_text() for ch in chars[2:]).strip(), right_context
                )
                and any(_is_prose_italic_font(c.fontname) for c in chars[2:])
            ):
                journal = chars[2:]
                index = append_formula(
                    journal, paragraph_id, offset + journal[0].y0 - chars[0].y0
                )
                formulas[formula_id] = chars[:1]
                segments[paragraph_id] = marker.sub(
                    f"{{v{formula_id}}}. {{v{index}}}", segments[paragraph_id], count=1
                )
                continue
            if re.match(
                r"ed\.;\s+[A-Z][\w &-]{1,50} Press:\s+[^;]{3,110},\s+(?:19|20)\d\d\.",
                right_context,
            ):
                title = _reconstruct_italic_run(chars)
                if (
                    re.fullmatch(
                        r"[A-Z][A-Za-z ,&:'’-]{10,210},\s*\d+(?:st|nd|rd|th)", title
                    )
                    and len(title.split()) >= 4
                    and _is_prose_italic_font(chars[0].fontname)
                ):
                    segments[paragraph_id] = marker.sub(
                        title, segments[paragraph_id], count=1
                    )
                    continue
        theorem_atoms = split_theorem_run(chars, paragraph_id)
        if theorem_atoms is not None:
            if len(theorem_atoms) == 1 and theorem_atoms[0][0]:
                segments[paragraph_id] = marker.sub(
                    theorem_atoms[0][2],
                    segments[paragraph_id],
                    count=1,
                )
                continue
            paragraph.brk = True
            replacement_parts: list[str] = []
            previous_group: list[LTChar] | None = None
            previous_is_prose = False
            used_original_formula = False
            for is_prose, group, prose_text in theorem_atoms:
                if previous_group is not None and (
                    previous_is_prose or is_prose or bool(prose_text)
                ):
                    replacement_parts.append(
                        boundary_separator(
                            previous_group,
                            group,
                            paragraph_size,
                        )
                    )
                if is_prose:
                    replacement_parts.append(prose_text)
                elif prose_text:
                    replacement_parts.append(prose_text)
                else:
                    if used_original_formula:
                        math_id = append_formula(group, paragraph_id, offset)
                    else:
                        formulas[formula_id] = group
                        math_id = formula_id
                        used_original_formula = True
                    replacement_parts.append(f"{{v{math_id}}}")
                previous_group = group
                previous_is_prose = is_prose or bool(prose_text)
            segments[paragraph_id] = marker.sub(
                "".join(replacement_parts),
                segments[paragraph_id],
                count=1,
            )
            continue

        if theorem_only:
            continue

        footnote_split = split_superscript_footnote(chars, paragraph_size)
        if footnote_split is not None and _segment_contains_prose(
            segments[paragraph_id]
        ):
            prose_chars, script_chars = footnote_split
            formulas[formula_id] = prose_chars
            setattr(prose_chars[0], _FORCED_STYLED_PROSE_ATTR, True)
            script_offset = (
                offset + float(script_chars[0].y0) - float(prose_chars[0].y0)
            )
            script_id = append_formula(
                script_chars,
                paragraph_id,
                script_offset,
            )
            replacement = f"{{v{formula_id}}}{{v{script_id}}}"
            segments[paragraph_id] = marker.sub(
                replacement,
                segments[paragraph_id],
                count=1,
            )
            continue

        joined = "".join(char.get_text() for char in chars)
        variable = chars[0]
        plain_suffix = chars[1:]
        if (
            re.fullmatch(r"[A-Z]-dimensional", joined) is not None
            and re.search(r"\b(?:a|an|the)\s*$", left_context, re.IGNORECASE)
            is not None
            and re.match(r"[A-Za-z]", right_context) is not None
            and safe_plain_suffix(variable, plain_suffix, paragraph_size)
        ):
            formulas[formula_id] = [variable]
            replacement = f"{{v{formula_id}}}-dimensional"
            segments[paragraph_id] = marker.sub(
                replacement,
                segments[paragraph_id],
                count=1,
            )
            continue

        ordinal_match = re.fullmatch(r"([A-Za-z])-(st|nd|rd|th)", joined)
        if (
            ordinal_match is not None
            and re.search(r"\bthe\s*$", left_context, re.IGNORECASE) is not None
            and re.match(r"[A-Za-z]", right_context) is not None
            and safe_plain_suffix(variable, plain_suffix, paragraph_size)
        ):
            ordinal_suffix = ordinal_match.group(2)
            formulas[formula_id] = [variable]
            replacement = f"{{v{formula_id}}}-{ordinal_suffix}"
            segments[paragraph_id] = marker.sub(
                replacement,
                segments[paragraph_id],
                count=1,
            )
            continue

        # ``of possible SE classes, N`` / ``sources in a mixture, M``.
        variable = chars[-1]
        comma = chars[-2]
        prose_prefix = chars[:-2]
        variable_text = variable.get_text()
        prefix_text = _is_high_confidence_prose_italic(
            prose_prefix,
            float(paragraph.size),
        )
        if (
            re.fullmatch(r"[A-Z]", variable_text) is not None
            and _MATH_FONT_RE.search(_formula_font_name(variable)) is not None
            and comma.get_text() == ","
            and prefix_text is not None
            and len(re.findall(r"[^\W\d_]+", prefix_text)) >= 3
            and safe_boundary(prose_prefix[-1], comma, float(paragraph.size))
            and safe_boundary(comma, variable, float(paragraph.size))
        ):
            gap = float(variable.x0) - float(comma.x1)
            em = max(float(variable.size), float(comma.size), 1.0)
            separator = ", " if gap > 0.12 * em else ","
            formulas[formula_id] = prose_prefix
            variable_id = append_formula([variable], paragraph_id, offset)
            replacement = f"{{v{formula_id}}}{separator}{{v{variable_id}}}"
            segments[paragraph_id] = marker.sub(
                replacement,
                segments[paragraph_id],
                count=1,
            )
            continue

        # ``N “seen” SE classes``: preserve N, translate only the phrase.
        variable = chars[0]
        prose_suffix = chars[1:]
        suffix_text = _is_high_confidence_prose_italic(
            prose_suffix,
            float(paragraph.size),
        )
        if (
            re.fullmatch(r"[A-Z]", variable.get_text()) is not None
            and _MATH_FONT_RE.search(_formula_font_name(variable)) is not None
            and suffix_text is not None
            and _QUOTED_ITALIC_PROSE_RE.fullmatch(suffix_text) is not None
            and has_natural_word_after_quote(suffix_text)
            and safe_boundary(variable, prose_suffix[0], float(paragraph.size))
        ):
            gap = float(prose_suffix[0].x0) - float(variable.x1)
            em = max(float(variable.size), float(prose_suffix[0].size), 1.0)
            separator = " " if gap > 0.12 * em else ""
            formulas[formula_id] = [variable]
            prose_id = append_formula(prose_suffix, paragraph_id, offset)
            replacement = f"{{v{formula_id}}}{separator}{{v{prose_id}}}"
            segments[paragraph_id] = marker.sub(
                replacement,
                segments[paragraph_id],
                count=1,
            )
    # A theorem sentence can be physically split immediately before its
    # quantified range: ``... such that for any`` + ``0 <= m <= k ...``.  Merge
    # the narrow numeric fragment back into the preceding prose paragraph.  The
    # original one-line geometry is too small for a translated CJK sentence and
    # otherwise forces unreadable uniform scaling.
    trailing_quantifier = re.compile(r"\b(such\s+that\s+for\s+any)\s*$", re.IGNORECASE)
    for paragraph_id in sorted(theorem_paragraph_ids):
        next_id = paragraph_id + 1
        if next_id not in theorem_paragraph_ids or next_id >= len(segments):
            continue
        match = trailing_quantifier.search(segments[paragraph_id])
        if (
            match is None
            or re.match(
                r"\s*(?:\d|\{\s*v\d+\s*\})",
                segments[next_id],
                re.IGNORECASE,
            )
            is None
        ):
            continue
        segments[paragraph_id] = (
            segments[paragraph_id].rstrip() + " " + segments[next_id].lstrip()
        )
        segments[next_id] = ""
        paragraphs[paragraph_id].brk = True


def _should_extend_formula_run(chars: list[LTChar], candidate: LTChar) -> bool:
    """Keep visually contiguous ordinary-font glyphs inside an inline formula.

    Scientific PDFs commonly typeset one expression with several fonts.  A Greek
    base glyph may be recognized as mathematics while its parentheses, Latin
    variable, differential, or operator uses the document's ordinary text font.
    Splitting at every font transition exposes the pieces as independently movable
    translation tokens and can scramble the expression.  This predicate extends an
    already-established formula only across the same visual line and a typesetting-
    sized gap.  It deliberately stops before normal prose after terminal punctuation.
    """

    if not chars:
        return False
    value = candidate.get_text()
    if not value or value.isspace() or getattr(candidate, "_pdf2zh_prose_quote", False):
        return False

    previous = chars[-1]
    previous_value = previous.get_text()
    if previous_value == "✉":
        # The envelope is source artwork. Keep the entire adjacent e-mail
        # label available to translation, even when the icon touches the e.
        return False
    em = max(float(getattr(candidate, "size", 0.0)), float(previous.size), 1.0)
    right_edge = max(float(char.x1) for char in chars)
    gap = float(candidate.x0) - right_edge
    # A reduced roman word below a mathematical base remains its subscript,
    # even when the word is marked as ordinary prose by the lexical detector.
    anchors = [
        ch
        for ch in chars
        if _MATH_FONT_RE.search(_formula_font_name(ch))
        or _is_prose_emphasis_font(ch.fontname)
        or re.search(r"-It$", _formula_font_name(ch))
    ]
    if anchors and len(value) == 1 and value.isalpha():
        anchor = max(anchors, key=lambda ch: float(ch.size))
        anchor_em = float(anchor.size)
        if (
            0.45 * anchor_em <= float(candidate.size) <= 1.02 * anchor_em
            and 0.10 * anchor_em
            <= _char_baseline(anchor) - _char_baseline(candidate)
            <= 0.80 * anchor_em
            and -0.20 * anchor_em <= gap <= 0.30 * anchor_em
            and not _is_non_horizontal_text_matrix(candidate.matrix)
            and (
                float(candidate.size) < 0.90 * anchor_em
                or (
                    _char_baseline(anchor) - _char_baseline(candidate)
                    >= 0.24 * anchor_em
                    and gap <= 0.12 * anchor_em
                )
            )
        ):
            return True
    if (
        previous_value in {"ˆ", "^", "¯", "~"}
        and _MATH_FONT_RE.search(_formula_font_name(previous))
        and len(value) == 1
        and value.isalpha()
        and abs(float(candidate.x0) - float(previous.x0)) <= 0.35 * em
        and abs(_char_baseline(candidate) - _char_baseline(previous)) <= 0.25 * em
    ):
        return True
    # TeX text accents are overprinted glyphs: their following base moves back
    # underneath the accent (Cand\`es, H\"older). Preserve both glyphs as one
    # atom instead of charging the accent's nominal advance as a separate word.
    # Ordinary apostrophes and mathematical prime symbols are not accent codes.
    if (
        re.fullmatch(r"\\[`'\"^~=]", previous_value)
        and len(value) == 1
        and value.isalpha()
        and candidate.fontname == previous.fontname
        and not _is_non_horizontal_text_matrix(candidate.matrix)
        and 0.9 <= float(candidate.size) / float(previous.size) <= 1.1
        and abs(_char_baseline(candidate) - _char_baseline(previous)) <= 0.15 * em
        and abs(float(candidate.x0) - float(previous.x0)) <= 0.25 * em
        and float(candidate.x0) < float(previous.x1) - 0.2 * em
    ):
        return True
    if (
        getattr(candidate, "_pdf2zh_prose_word_start", False)
        and not _is_prose_emphasis_font(candidate.fontname)
        and (
            getattr(candidate, "_pdf2zh_prose_word_length", 0) >= 3
            or gap > 0.12 * em
            or previous_value.startswith("\\")
        )
        and not (
            previous_value == ":"
            and all(_is_prose_emphasis_font(ch.fontname) for ch in chars)
        )
    ):
        return False
    if getattr(candidate, "_pdf2zh_cm_prose", False):
        return False
    if gap < -0.15 * em or gap > 0.40 * em:
        return False

    formula_bottom = min(float(char.y0) for char in chars)
    formula_top = max(float(char.y1) for char in chars)
    if (
        float(candidate.y1) < formula_bottom - 0.30 * em
        or float(candidate.y0) > formula_top + 0.30 * em
    ):
        return False

    first = value[0]
    last = previous_value[-1] if previous_value else ""
    formula_text = "".join(char.get_text() for char in chars)
    if (
        len(value) == 1
        and value.isalpha()
        and any(
            formula_text.count(left) > formula_text.count(right)
            for left, right in (("[", "]"), ("(", ")"))
        )
    ):
        return True
    if first in "([（［" and re.fullmatch(r"[\d\s,;\-–—.]+", formula_text) is not None:
        return False
    if last.isalnum() and first in "([（［":
        return gap <= 0.12 * em
    if last in _FORMULA_TRAILING_BOUNDARY and first.isalpha():
        return gap <= 0.12 * em
    if last in _FORMULA_CLOSING and first.isalpha():
        return gap <= 0.20 * em
    if last.isalnum() and first.isalpha():
        return gap <= 0.12 * em
    if last in _FORMULA_OPENING_OR_OPERATOR:
        return True
    return True


def _tex_prose_quote(char: LTChar, layout_class: int) -> str | None:
    """Decode one TeX quote glyph only in an established prose region.

    Computer Modern maps a single opening/closing quote glyph to two ASCII
    characters. Treating the opening backticks as modifier symbols protects
    them with the following formula while the translator sees only the closing
    pair. Expose balanced Unicode punctuation without touching primes or code.
    """
    if (
        layout_class == 0
        or re.match(r"^CM(?:R|TI|SL|BX|CSC)\d", _font_name(char.fontname)) is None
    ):
        return None
    return {"``": "“", "''": "”", '""': "”"}.get(char.get_text())


def _publisher_body_fonts(chars):
    """Find publisher-coded text fonts using repeated lowercase prose evidence.

    Some AdvP fonts contain entire articles. A hexadecimal name alone does
    not distinguish them from the publisher's symbol fonts. Never learn
    from isolated operators, or override the dedicated symbol families.
    """
    samples = {}
    for ch in chars:
        font = _font_name(ch.fontname)
        if not re.fullmatch(r"AdvP[0-9A-Fa-f]{4,5}", font):
            continue
        samples.setdefault(font, []).append(ch.get_text())
    result = set()
    for font, pieces in samples.items():
        text = "".join(pieces)
        if len(text) < 80:
            continue
        connectors = re.findall(r"(?:the|and|with|from|that|for|this)", text)
        if len(set(connectors)) >= 3 and len(re.findall(r"[a-z]{4,}", text)) >= 6:
            result.add(font)
    return result


def _publisher_prose_glyphs(chars, layout, region_types, body_fonts):
    """Recover short text runs in otherwise ambiguous publisher fonts.

    The same PDF may use AdvP faces for the title, a short italic
    subheading, volume numbers, and mathematical operators. Page-wide
    frequency cannot classify a face used for a single line. Use word
    spacing and the local layout instead, without unlocking the entire font.
    """
    height, width = layout.shape
    groups = {}
    for ch in chars:
        font = _font_name(ch.fontname)
        if font in body_fonts or not re.fullmatch(r"AdvP[0-9A-Fa-f]{4,6}", font):
            continue
        x, y = int(ch.x0), int(ch.y0)
        if not (0 <= x < width and 0 <= y < height):
            continue
        cls = int(layout[y, x])
        if cls == 0 or _is_non_horizontal_text_matrix(ch.matrix):
            continue
        kind = region_types.get(cls, "")
        if cls == 1 or kind in {
            "title",
            "plain text",
            "figure_caption",
            "table_caption",
            "table_cell",
            "footnote",
            "table_footnote",
            "publisher_text",
        }:
            # All unassigned text shares class 1, even rows at opposite
            # page margins. Keep those rows separate.
            row = round(_char_baseline(ch)) if cls == 1 else None
            groups.setdefault((font, cls, row), []).append(ch)

    result = set()
    text_faces = set()
    addresses = set()
    heading_evidence = {}
    for (font, cls, _), group in groups.items():
        if region_types.get(cls) == "title":
            heading_evidence.setdefault(font, set()).add(cls)
    prose_regions = {}
    if groups and body_fonts:
        for ch in chars:
            x, y = int(ch.x0), int(ch.y0)
            if (
                0 <= x < width
                and 0 <= y < height
                and _font_name(ch.fontname) in body_fonts
                and ch.get_text().islower()
            ):
                key = int(layout[y, x])
                prose_regions[key] = prose_regions.get(key, 0) + 1
    for (font, cls, row), group in groups.items():
        text = _reconstruct_italic_run(group)
        words = re.findall(r"\b[A-Za-z][a-z]{2,}\b", text)
        kind = region_types.get(cls)
        if (
            kind == "table_cell"
            and words
            and re.fullmatch(r"[A-Za-z][A-Za-z .'’*/,:;()?!-]{2,520}", text.strip())
        ):
            result.update(object_id(ch) for ch in group)
            continue
        numbered_heading = bool(
            kind == "title"
            and re.fullmatch(
                r"(?:[IVXL]{1,6}|[A-Z])\.\s*(?:[A-Z][A-Za-z-]*\s+){0,9}"
                r"[A-Za-z][A-Za-z-]{3,40}",
                text.strip(),
            )
            and not re.search(r"\b[A-Z]\.\s*[A-Z][a-z]+\s*$", text.strip())
        )
        # Short subheadings may be the only text in their regions. Look
        # for a repeated heading face on a page of publisher-coded prose.
        short_title = (
            kind == "title"
            and body_fonts
            and len(heading_evidence.get(font, ())) >= 2
            and re.fullmatch(r"[A-Za-z][A-Za-z -]{3,69}", text.strip())
            and (re.search(r"[a-z]{3,}", text) or " AND " in text)
            and not re.search(r"\b[A-Z][a-z]+\s+[A-Z][a-z]+\b", text)
            and text.lower() not in _MATH_WORDS
        )
        # A few emphasized words in a body paragraph can use a second
        # synthetic font name with no italic flag. A prose baseline and
        # lowercase lexical form distinguish these from operators, formula
        # variables and identifiers. Never expose arbitrary math-font runs.
        inline_emphasis = (
            kind in {"plain text", "table_caption", "figure_caption"}
            and prose_regions.get(cls, 0) >= 28
            and re.fullmatch(
                r"(?:[a-z]{4,22}|vs\.?)(?:\s+(?:[a-z]{4,22}|vs\.?)){0,6}\.?",
                text.strip(),
            )
            and not any(word.lower() in _MATH_WORDS for word in text.split())
            and max(ch.size for ch in group) <= 1.12 * min(ch.size for ch in group)
        )
        heading = kind == "title" and (
            len(words) >= 3
            or re.fullmatch(
                r"Abstract|Introduction|Background|Methods|Materials and Methods|"
                r"Results|Discussion|Conclusions?|Acknowledge?ments?|References|"
                r"Supporting Information|Author Contributions",
                text,
                re.I,
            )
        )
        run_in = kind == "plain text" and re.fullmatch(
            r"(?:[A-Z][a-zA-Z ()'’,-]{3,75}\.\s*[—–]|Note added(?: in proof)?\.)", text
        )
        address = (
            min(ch.y0 for ch in group) > height * 0.48
            and len(words) >= 4
            and re.search(
                r"\b(?:Universit[yé]|Department|Institute|Cent(?:er|re)|"
                r"School|Laboratory|College|Hospital)\b",
                text,
            )
        )
        prose = (
            cls > 1
            and len(words) >= 5
            # Periods can be separate font runs. Repeated "et al." in
            # this face signals a bibliography, not a prose paragraph.
            and len(re.findall(r"\bet\s*al\b", text, re.I)) < 2
            and re.search(
                r"\b(?:the|and|with|from|that|for|this|of|in|to)\b", text, re.I
            )
        )
        label = kind in {"plain text", "footnote", "publisher_text"} and re.fullmatch(
            r"(?:Funding|Competing Interests|Copyright|Citation|Editor|Data Availability):",
            text,
            re.I,
        )
        if not (
            heading
            or run_in
            or address
            or prose
            or label
            or short_title
            or inline_emphasis
            or numbered_heading
        ):
            continue
        if address:
            addresses.add((cls, row))
        if address or run_in or prose:
            text_faces.add(font)
        em = float(np.median([ch.size for ch in group]))
        result.update(
            object_id(ch)
            for ch in group
            if 0.85 * em <= ch.size <= 1.15 * em
            and re.fullmatch(r"[a-zA-ZÀ-ÖØ-öø-ÿ0-9 .,;:!?%()'’\"/‐‑–—-]", ch.get_text())
        )
    for (font, cls, row), group in groups.items():
        # A heavier face may be used exclusively for institution numbers.
        # Never free bare numbers elsewhere, or variables in a math face.
        if (cls, row) in addresses and all(ch.get_text().isdigit() for ch in group):
            result.update(object_id(ch) for ch in group)
        elif font in text_faces and region_types.get(cls) == "plain text":
            text = _reconstruct_italic_run(group)
            if (
                re.fullmatch(r"[a-z]{7,}(?: [a-z]{3,}){0,3}", text)
                and text not in _MATH_WORDS
            ):
                result.update(object_id(ch) for ch in group)
    return result


def _mark_prose_words(chars: list[LTChar], body_fonts=()) -> None:
    """Keep complete text words out of adjacent mathematical glyph islands.

    Computer Modern text italic and sans bold are also used for prose.
    The historical CM catch-all protected whole theorem statements and captions.
    Identify words geometrically before segmentation; isolated italic variables,
    math operators, scripts, and symbol fonts remain on the original glyph path.
    Ordinary roman words also stop a formula from swallowing its following prose.
    """
    short_words = {
        "a",
        "an",
        "as",
        "at",
        "be",
        "by",
        "do",
        "if",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "so",
        "to",
        "we",
        "no",
        "vs",
    }
    run: list[LTChar] = []

    def flush() -> None:
        if not run:
            return
        word = "".join(char.get_text() for char in run)
        lowered = word.casefold()
        cm_prose = all(_CM_PROSE_STYLE_RE.match(_font_name(ch.fontname)) for ch in run)
        if (
            len(word) >= 3 or (lowered in short_words and (cm_prose or len(word) > 1))
        ) and lowered not in _MATH_WORDS:
            run[0]._pdf2zh_prose_word_start = True
            run[0]._pdf2zh_prose_word_length = len(word)
            for char in run:
                char._pdf2zh_prose_word = True
                if cm_prose:
                    char._pdf2zh_cm_prose = True
        run.clear()

    for char in chars:
        value = char.get_text()
        font = _font_name(char.fontname)
        if (
            not value.isalpha()
            or (_MATH_FONT_RE.search(font) and font not in body_fonts)
            or _is_non_horizontal_text_matrix(char.matrix)
            or re.search(r"(?:Mono|Code|^CMTT|^CMITT)", font, re.IGNORECASE)
        ):
            flush()
            continue
        if run:
            previous = run[-1]
            em = max(float(char.size), float(previous.size), 1.0)
            if (
                char.fontname != previous.fontname
                or not -0.12 * em <= float(char.x0) - float(previous.x1) <= 0.16 * em
                or abs(_char_baseline(char) - _char_baseline(previous)) > 0.15 * em
                or min(float(char.size), float(previous.size)) < 0.9 * em
            ):
                flush()
        run.append(char)
    flush()
    # Release punctuation only when it touches proven prose. An isolated
    # italic ``(x)`` must remain one protected formula, including its brackets.
    for ordered in (range(len(chars)), range(len(chars) - 1, -1, -1)):
        for index in ordered:
            char = chars[index]
            if not _CM_PROSE_STYLE_RE.match(
                _font_name(char.fontname)
            ) or char.get_text() not in ".,;:!?-()[]/_" + chr(39) + chr(34) + chr(96):
                continue
            for neighbor_id in (index - 1, index + 1):
                if not 0 <= neighbor_id < len(chars):
                    continue
                neighbor = chars[neighbor_id]
                gap = max(char.x0, neighbor.x0) - min(char.x1, neighbor.x1)
                if (
                    getattr(neighbor, "_pdf2zh_cm_prose", False)
                    and char.fontname == neighbor.fontname
                    and -0.12 * char.size <= gap <= 0.16 * char.size
                    and abs(_char_baseline(char) - _char_baseline(neighbor))
                    <= 0.15 * char.size
                ):
                    char._pdf2zh_cm_prose = True
                    break
    # Prose abbreviations use single-letter groups, even in text italic. Keep
    # the entire dotted unit (including its final period) out of math islands.
    prose_abbreviations = {"w.r.t.", "w.h.p.", "i.i.d.", "i.e.", "e.g."}
    for index in range(len(chars)):
        abbreviation = next(
            (
                chars[index : index + length]
                for length in (4, 6)
                if "".join(
                    ch.get_text() for ch in chars[index : index + length]
                ).lower()
                in prose_abbreviations
            ),
            None,
        )
        if abbreviation is None:
            continue
        em = max(ch.size for ch in abbreviation)
        if (
            all(_is_non_math_text_font(ch.fontname) for ch in abbreviation)
            and min(ch.size for ch in abbreviation) >= 0.9 * em
            and max(_char_baseline(ch) for ch in abbreviation)
            - min(_char_baseline(ch) for ch in abbreviation)
            < 0.2 * em
            and all(
                -0.12 * em <= right.x0 - left.x1 <= 0.5 * em
                for left, right in zip(abbreviation, abbreviation[1:])
            )
        ):
            abbreviation[0]._pdf2zh_prose_word_start = True
            abbreviation[0]._pdf2zh_prose_word_length = len(abbreviation)
            for char in abbreviation:
                char._pdf2zh_prose_word = True
                if _CM_PROSE_STYLE_RE.match(_font_name(char.fontname)):
                    char._pdf2zh_cm_prose = True


def _reordered_equation_chars(chars):
    """Keep a complete inline equation together when font runs are out of order.

    Scientific typesetting sometimes paints variables first and an exponent
    last. The repeated reverse jumps and balanced arithmetic distinguish
    this from prose after an isolated Greek letter.
    """
    selected = set()
    current = []
    for char in chain(chars, (None,)):
        if char is not None and re.fullmatch(
            r"[A-Za-z0-9α-ωΑ-Ω=−+()/.*\-]", char.get_text()
        ):
            current.append(char)
            continue
        if 9 <= len(current) <= 64:
            value = "".join(c.get_text() for c in current)
            if (
                value.count("=") == 1
                and value.count("(") >= 1
                and value.count("(") == value.count(")")
                and re.search(r"\d\.\d", value)
                and not re.search(r"[A-Za-z]{3,}", value)
                and re.search(r"[α-ωΑ-Ω]", value)
            ):
                em = max(c.size for c in current)
                ys = [_char_baseline(c) for c in current]
                if (
                    em > 0
                    and max(ys) - min(ys) <= em
                    and sum(a.x0 - b.x0 > em for a, b in zip(current, current[1:])) >= 2
                    and all(
                        not _is_non_horizontal_text_matrix(c.matrix) for c in current
                    )
                ):
                    selected.update(object_id(c) for c in current)
        current.clear()
    return selected


def _shallow_subscript_chars(chars):
    """Preserve a one-letter base and its slightly reduced capital subscript.

    Some technical notes use 8.25 pt below a 9.75 pt baseline. Size alone
    would also select small caps. Require a baseline drop, a touching
    uppercase suffix and a base which is not part of a longer prose word.
    """
    result = set()
    for i in range(1, len(chars)):
        first = chars[i]
        if not re.fullmatch(r"[A-Z]", first.get_text()):
            continue
        base = chars[i - 1]
        em = float(base.size)
        if not (
            em > 0
            and 0.79 * em <= first.size <= 0.90 * em
            and re.fullmatch(r"[A-Za-z]", base.get_text())
            and -0.1 * em <= first.x0 - base.x1 <= 0.15 * em
            and 0.1 * em <= _char_baseline(base) - _char_baseline(first) <= 0.45 * em
            and not _is_non_horizontal_text_matrix(base.matrix)
            and not _is_non_horizontal_text_matrix(first.matrix)
        ):
            continue
        if (
            i >= 2
            and chars[i - 2].get_text().isalpha()
            and _touching_text_glyphs(chars[i - 2], base, max_gap=0.15)
        ):
            continue
        result.update([object_id(base), object_id(first)])
        for j in range(i + 1, len(chars)):
            if not (
                re.fullmatch(r"[A-Z0-9]", chars[j].get_text())
                and _touching_text_glyphs(chars[j - 1], chars[j], max_gap=0.15)
            ):
                break
            result.add(object_id(chars[j]))
    return result


def _italic_prose_blocks(chars, layout, region_types):
    """Identify full italic abstracts/captions before grouping inline math.

    A whole multi-line caption styled like an italic variable can become a
    single protected formula. Require a semantic label, multiple prose words
    and one consistent text region. Scripts and math glyphs stay protected.
    """
    groups = {}
    starts = {}
    height, width = layout.shape
    for char in chars:
        x, y = int(char.x0), int(char.y0)
        if not (0 <= x < width and 0 <= y < height):
            continue
        cls = int(layout[y, x])
        if char.get_text().strip():
            starts.setdefault(cls, char)
        if not _is_prose_italic_font(char.fontname):
            continue
        if region_types.get(cls) in {"plain text", "figure_caption", "table_caption"}:
            groups.setdefault(cls, []).append(char)
    result = set()
    for cls, group in groups.items():
        # Short italic run-in headings can occupy one formula marker at
        # the beginning of an otherwise ordinary paragraph. Require an
        # explicit label and a terminal stop in the same physical line.
        if region_types.get(cls) == "plain text" and group[0] is starts.get(cls):
            lead = []
            for ch in group[:70]:
                if (
                    abs(_char_baseline(ch) - _char_baseline(group[0]))
                    > 0.2 * group[0].size
                    or _is_non_horizontal_text_matrix(ch.matrix)
                    or (lead and ch.x0 - lead[-1].x1 > 0.9 * group[0].size)
                ):
                    break
                lead.append(ch)
                if ch.get_text() in {".", ":"}:
                    label = _reconstruct_italic_run(lead)
                    if re.fullmatch(
                        r"(?:Data availability|Code availability|Code and data availability|"
                        r"Supplement|Author contributions|Competing interests|Disclaimer|"
                        r"Acknowledge?ments?|Financial support|Funding|Review statement|"
                        r"Documentation|[A-Z][a-zA-Z‐-]{1,26} (?:quality|licensing|design|"
                        r"development|availability|analysis|collection|implementation)"
                        r"(?: and [A-Z]{2,6})?|[A-Z][a-z]{2,}(?: [a-z]+){2,5},"
                        r" (?:not|but|and) [a-z ]{3,35})\.",
                        label,
                    ):
                        result.update(object_id(ch) for ch in lead)
                    break
        text = _reconstruct_italic_run(group)
        if region_types.get(cls) in {"table_caption", "table_cell"}:
            if is_metric_table_caption(text):
                # Translate the caption, preserve the Ångström unit and
                # raised power together in their original font positions.
                for ch in group:
                    if ch.get_text() == "(":
                        break
                    if not _is_non_horizontal_text_matrix(ch.matrix):
                        result.add(object_id(ch))
                continue
        if len(group) < 28:
            continue
        if (
            not re.match(
                r"^(?:Abstract\s*[:.―—–]|(?:Fig(?:ure)?\.?|Table)\s*(?:S?\d+|[IVX]+)\s*[.:])",
                text,
                re.IGNORECASE,
            )
            or len(re.findall(r"\b[a-z]{3,}\b", text)) < 3
        ):
            continue
        em = float(np.median([ch.size for ch in group]))
        result.update(
            object_id(ch)
            for ch in group
            if 0.85 * em <= ch.size <= 1.15 * em
            and re.fullmatch(r"[a-zA-Z0-9 .,;:!?%()'’/‐‑–—-]", ch.get_text())
            and not _is_non_horizontal_text_matrix(ch.matrix)
        )
    return result


def _clipped_figure_word_chars(chars, layout, detections):
    """Keep a chart word intact when its last glyph falls outside the figure box."""
    figures = [d.bounds for d in detections if d.class_name == "figure"]
    if not figures:
        return set()
    preserved = set()
    run = []

    def flush():
        if len(run) >= 4:
            classes = [
                int(
                    layout[
                        min(max(int(ch.y0), 0), layout.shape[0] - 1),
                        min(max(int(ch.x0), 0), layout.shape[1] - 1),
                    ]
                )
                for ch in run
            ]
            if set(classes) <= {0, 1} and classes.count(0) >= len(run) * 0.75:
                if any(
                    x0 <= run[0].x0 <= x1 and y0 <= run[0].y0 <= y1
                    for x0, y0, x1, y1 in figures
                ):
                    preserved.update(object_id(ch) for ch in run)
        run.clear()

    for ch in chars:
        if not ch.get_text().isalpha() or not _is_non_math_text_font(ch.fontname):
            flush()
            continue
        if run and not _touching_text_glyphs(run[-1], ch, max_gap=0.20):
            flush()
        run.append(ch)
    flush()
    return preserved


def _split_running_header_chars(chars, layout, page_height):
    """Preserve a top-margin word split by the detector's abandoned border.

    Only uppercase words already mostly preserved by the detector qualify.
    This reunites the first ``A`` of ``ARTICLES`` with its source glyphs,
    without classifying an ordinary first-page article title as a header.
    """
    result = set()
    run = []

    def flush():
        if len(run) >= 4:
            value = "".join(char.get_text() for char in run)
            classes = [
                layout[
                    min(max(0, int(char.y0)), layout.shape[0] - 1),
                    min(max(0, int(char.x0)), layout.shape[1] - 1),
                ]
                for char in run
            ]
            if value.isalpha() and value.isupper() and classes.count(0) >= len(run) / 2:
                result.update(object_id(char) for char in run)
        run.clear()

    for char in chars:
        if (
            char.y0 < page_height * 0.94
            or char.size > page_height * 0.03
            or not char.get_text().isalpha()
            or not char.get_text().isupper()
            or not _is_non_math_text_font(char.fontname)
        ):
            flush()
            continue
        if run:
            previous = run[-1]
            em = max(float(previous.size), float(char.size), 1.0)
            if not (
                char.fontname == previous.fontname
                and abs(char.size - previous.size) < 0.05 * em
                and abs(char.y0 - previous.y0) < 0.10 * em
                and -0.15 * em <= char.x0 - previous.x1 <= 0.20 * em
            ):
                flush()
        run.append(char)
    flush()
    return result


def _abandoned_reference_entries(lines: list[list[LTChar]]) -> list[list[LTChar]]:
    """Identify complete bibliographic entries inside an abandoned text box.

    A detector can merge the first references with author email footnotes. Use
    bracketed numbering, author names, a publication year and bibliography
    evidence, rather than treating every line in that box as body prose.
    """
    cells: list[list[LTChar]] = []
    for line in lines:
        cell: list[LTChar] = []
        for char in sorted(line, key=lambda ch: ch.x0):
            if cell and char.x0 - cell[-1].x1 > 2 * max(char.size, cell[-1].size):
                cells.append(cell)
                cell = []
            cell.append(char)
        if cell:
            cells.append(cell)
    entries = []
    used: set[int] = set()
    for index, first in enumerate(cells):
        text = _reconstruct_italic_run(first)
        if index in used or not re.match(r"^\[\s*(?:S\s*)?\d{1,3}\s*\]", text):
            continue
        candidate = list(first)
        indices = [index]
        previous = first
        em = max(ch.size for ch in first)
        for next_index in range(index + 1, len(cells)):
            if re.search(r"\((?:19|20)\d{2}[a-z]?\)[.,;:]?\s*$", text):
                break
            cell = cells[next_index]
            if abs(cell[0].x0 - first[0].x0) > 2.5 * em:
                continue
            baseline_gap = _char_baseline(previous[0]) - _char_baseline(cell[0])
            continuation = _reconstruct_italic_run(cell)
            if (
                next_index in used
                or not 0.7 * em <= baseline_gap <= 1.8 * em
                or abs(max(ch.size for ch in cell) - em) > 0.15 * em
                or re.match(r"^\[\s*(?:S\s*)?\d{1,3}\s*\]", continuation)
                or "@" in continuation
                or re.search(
                    r"copyright|unauthorized|downloaded|redistribution|"
                    r"terms-privacy|all\s+rights\s+reserved",
                    continuation,
                    re.IGNORECASE,
                )
            ):
                break
            candidate.extend(cell)
            indices.append(next_index)
            previous = cell
            text += " " + continuation
        edited_book = re.search(
            r",\s+in\s+[^,]{3,156},\s+edited by\s+[^()]{3,96}"
            r"\([^()]{2,96},\s*(?:19|20)\d{2}\)\.?\s*$",
            text,
        )
        # Numbered web references can be placed under a short rule
        # beside author footnotes. Require an author, a separate title
        # with several words and one complete URL in the source.
        named_web_page = re.fullmatch(
            r"\[\s*(?:S\s*)?\d{1,3}\s*\]\s*(?:[A-Z]\.\s*){1,4}[A-Z][A-Za-z’-]{1,32},\s+"
            r"(?=[^:\[\]]{12,164},\s*https?://)"
            r"(?:[\w,’'()-]+\s+){2,22}[\w’'()-]+,\s*"
            r"https?://(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,12}/[A-Za-z0-9_./\-#?&=% ]{3,320}\.",
            text.strip(),
        )
        complete = "@" not in text and (
            named_web_page is not None
            or (
                re.search(r"\((?:19|20)\d{2}[a-z]?\)", text)
                and reference_entry_score(text) >= 5
            )
            or (
                edited_book
                and looks_like_reference_title_prefix(text[: edited_book.start() + 1])
            )
        )
        previous_entry = entries[-1] if entries else []
        marker = re.match(r"^\[\s*(S\s*)?(\d{1,3})\s*\]", text)
        previous_marker = re.match(
            r"^\[\s*(S\s*)?(\d{1,3})\s*\]",
            _reconstruct_italic_run(previous_entry),
        )
        continued_reference = bool(
            previous_entry
            and previous_marker
            and marker
            and marker[1] == previous_marker[1]
            and int(marker[2]) == int(previous_marker[2]) + 1
            and abs(first[0].x0 - previous_entry[0].x0) <= em
            and 0.7 * em
            <= _char_baseline(previous_entry[-1]) - _char_baseline(first[0])
            <= 2.5 * em
            and abs(max(ch.size for ch in previous_entry) - em) <= 0.15 * em
            and reference_entry_score(text) >= 3
            and len(re.findall(r"[A-Za-z]{3,}", text)) >= 5
            and "@" not in text
        )
        if complete or continued_reference:
            entries.append(candidate)
            used.update(indices)
    return entries


def _formula_annotation_islands(chars: list[LTChar]) -> list[list[LTChar]]:
    """Find independent prose labels without releasing the surrounding equation.

    Only geometrically separated words in text fonts qualify. Symbols, operators,
    brackets and underbraces retain their original protected glyphs and anchors.
    A one-word qualifier needs an explicit mathematical grammar around it.
    """
    lines: list[list[LTChar]] = []
    for char in sorted(chars, key=lambda ch: (-_char_baseline(ch), ch.x0)):
        line = next(
            (
                line
                for line in reversed(lines[-5:])
                if abs(_char_baseline(line[0]) - _char_baseline(char))
                <= 0.18 * min(float(line[0].size), float(char.size))
            ),
            None,
        )
        if line is None:
            lines.append([char])
        else:
            line.append(char)
    islands = []
    relation = re.compile(r"[=<>≤≥∼≈∈]|\\(?:sim|in|leq|geq|equiv|approx)\b")
    for line in lines:
        line.sort(key=lambda ch: ch.x0)
        runs: list[list[LTChar]] = []
        run: list[LTChar] = []
        for char in line:
            if (
                getattr(char, "_pdf2zh_prose_word", False)
                and char.get_text().isalpha()
                and _is_non_math_text_font(char.fontname)
            ):
                if run and (
                    char.x0 - run[-1].x1 > 0.8 * min(char.size, run[-1].size)
                    or min(char.size, run[-1].size) < 0.9 * max(char.size, run[-1].size)
                ):
                    runs.append(run)
                    run = []
                run.append(char)
            else:
                if run:
                    runs.append(run)
                    run = []
        if run:
            runs.append(run)
        for run in runs:
            text = _reconstruct_italic_run(run)
            words = re.findall(r"[A-Za-z]+", text)
            if len(words) >= 2 and any(len(word) >= 3 for word in words):
                islands.append(run)
                continue
            # ``A(x) = y, where z ~ N(...)`` is an explanatory clause;
            # ``where(x)`` is not. Keep both mathematical sides in place.
            left = [ch for ch in line if ch.x1 <= run[0].x0]
            right = [ch for ch in line if ch.x0 >= run[-1].x1]
            before = "".join(ch.get_text() for ch in left)
            after = "".join(ch.get_text() for ch in right)
            em = max(ch.size for ch in run)

            def math_neighbor(on_left):
                # Extensible matrix delimiters have raised font baselines.
                # Include just those tall delimiters alongside same-row glyphs.
                candidates = []
                for char in chars:
                    gap = run[0].x0 - char.x1 if on_left else char.x0 - run[-1].x1
                    if not 0 <= gap <= 2.5 * em:
                        continue
                    same_row = (
                        abs(_char_baseline(char) - _char_baseline(run[0])) <= 0.2 * em
                    )
                    tall_delimiter = (
                        re.match(r"\\(?:bigg?|Bigg?)[lr]?[()[\]]", char.get_text())
                        and abs(char.y0 - run[0].y0) <= 2 * em
                    )
                    if same_row or tall_delimiter:
                        candidates.append((gap, char))
                if not candidates:
                    return False
                nearest = min(candidates, key=lambda item: item[0])[1]
                math_script = (
                    nearest.get_text().isdigit()
                    and nearest.size < 0.9 * em
                    and any(
                        _MATH_FONT_RE.search(_font_name(ch.fontname))
                        and -0.1 * em <= nearest.x0 - ch.x1 <= 0.3 * em
                        and abs(_char_baseline(ch) - _char_baseline(nearest))
                        < 0.65 * em
                        for ch in chars
                    )
                )
                return bool(
                    math_script
                    or _MATH_FONT_RE.search(_font_name(nearest.fontname))
                    or re.match(r"\\[A-Za-z]+", nearest.get_text())
                )

            if text.casefold() in {"and", "or"} and (
                (math_neighbor(True) and math_neighbor(False))
                # In cases expressions an italic typeface may be shared
                # by the condition and both isolated variable letters.
                or (
                    len(left) > 2
                    and len(right) > 1
                    and re.search(r"(?:^|[^a-z])if[a-z]{3,}[a-zA-Z]$", before, re.I)
                    and re.match(r"[a-zA-Z][a-z]{3,}", after, re.I)
                    and all(
                        0.15 * em < gap < em
                        for gap in (
                            left[-1].x0 - left[-2].x1,
                            run[0].x0 - left[-1].x1,
                            right[0].x0 - run[-1].x1,
                            right[1].x0 - right[0].x1,
                        )
                    )
                )
            ):
                islands.append(run)
            elif (
                text.casefold() == "otherwise"
                and re.search(r"\d[,;]\s*$", before)
                and any(
                    0.7 * em
                    < _char_baseline(group[0]) - _char_baseline(run[0])
                    < 2.5 * em
                    and abs(group[0].x0 - run[0].x0) < 0.3 * em
                    and re.match(r"if\s", _reconstruct_italic_run(group), re.I)
                    for group in islands
                )
            ):
                islands.append(run)
            elif (
                text.casefold() == "where"
                and left
                and right
                and before.rstrip().endswith(",")
                and relation.search(before)
                and relation.search(after)
                and run[0].x0 - left[-1].x1 >= 0.2 * em
                and right[0].x0 - run[-1].x1 >= 0.2 * em
                and any(_MATH_FONT_RE.search(_font_name(ch.fontname)) for ch in left)
                and any(_MATH_FONT_RE.search(_font_name(ch.fontname)) for ch in right)
            ):
                islands.append(run)
            elif (
                text.casefold() in {"small", "large"}
                and left
                and re.search(
                    r"(?:∀|\\forall\s*)\s*(?:\\[A-Za-z]+\s*|[A-Za-z\u0370-\u03ff])$",
                    before,
                )
                and run[0].x0 - left[-1].x1 >= 0.2 * em
                and _MATH_FONT_RE.search(_font_name(left[-1].fontname))
                and not re.search(r"[^\s.,;:)]", after)
            ):
                islands.append(run)
    return islands


def _is_scripted_table_symbol(chars: list[LTChar]) -> bool:
    """Keep a mathematical base and its textual script in a protected cell."""
    visible = [char for char in chars if char.get_text().strip()]
    if len(visible) < 2:
        return False
    base, *script = visible
    em = float(base.size)
    if (
        em <= 0
        or re.fullmatch(r"[A-Za-z\u0370-\u03ff]", base.get_text()) is None
        or not (
            _MATH_FONT_RE.search(_font_name(base.fontname))
            or _is_prose_italic_font(base.fontname)
        )
        or any(
            re.fullmatch(r"[a-z0-9]", char.get_text()) is None
            or float(char.size) >= 0.79 * em
            for char in script
        )
    ):
        return False
    base_center = (float(base.y0) + float(base.y1)) / 2
    script_center = (float(script[0].y0) + float(script[0].y1)) / 2
    if not 0.10 * em <= abs(script_center - base_center) <= 0.70 * em:
        return False
    if min(base.y1, script[0].y1) <= max(base.y0, script[0].y0):
        return False
    previous = base
    for char in script:
        if (
            not -0.25 * em <= char.x0 - previous.x1 <= 0.30 * em
            or abs((float(char.y0) + float(char.y1)) / 2 - script_center) > 0.12 * em
        ):
            return False
        previous = char
    return True


def _table_line_cells(
    line: list[LTChar], column_starts=(), *, gap_em=1.8
) -> list[list[LTChar]]:
    cells: list[list[LTChar]] = []
    for char in sorted(line, key=lambda ch: (ch.x0, -ch.y0)):
        if (
            not cells
            or char.x0 - cells[-1][-1].x1 > gap_em * max(char.size, cells[-1][-1].size)
            or (
                not (
                    cells[-1][-1].get_text().isalpha()
                    and char.get_text().isalpha()
                    and cells[-1][-1].fontname == char.fontname
                    and char.x0 - cells[-1][-1].x1 < 0.12 * char.size
                )
                and any(
                    cells[-1][-1].x1 <= x <= char.x0 + 0.1 * char.size
                    for x in column_starts
                )
            )
        ):
            cells.append([])
        cells[-1].append(char)
    return cells


def _numeric_column_headings(lines):
    """Use repeated data underneath a tightly spaced header to locate cells."""
    if len(lines) < 3:
        return []
    header = _table_line_cells(lines[0], gap_em=0.8)
    if len(header) < 3 or not all(
        re.search(r"[A-Za-z]{2,}", _reconstruct_italic_run(cell)) for cell in header
    ):
        return []
    if (
        len(header) >= 4
        and all(
            b[0].x0 - a[-1].x1 > 1.2 * max(a[-1].size, b[0].size)
            for a, b in zip(header, header[1:])
        )
        and all(
            re.fullmatch(r"[A-Z][A-Za-z-]{2,30}", _reconstruct_italic_run(cell))
            for cell in header
        )
    ):
        # A table of matrices or diagrams has no plain numeric rows to
        # sample. Four widely separated headings are independent evidence.
        return header
    centers = [
        [
            (cell[0].x0 + cell[-1].x1) / 2
            for cell in _table_line_cells(line, gap_em=0.8)
            if re.fullmatch(r"[+−-]?\d+(?:\.\d+)?", _reconstruct_italic_run(cell))
        ]
        for line in lines[1:13]
    ]
    matched = sum(
        sum(
            any(
                cell[0].x0 - cell[0].size * 0.5
                <= x
                <= cell[-1].x1 + cell[-1].size * 0.5
                for x in row
            )
            for row in centers
        )
        >= 2
        for cell in header
    )
    return header if matched >= max(3, len(header) - 1) else []


def _aligned_decimal_boundaries(rows):
    """Find right-aligned values following a variable-width row label.

    A negative sign can narrow a column gap enough for the detector to
    attach the number to a translated label. Infer the cut only for that
    row, with two independent matching right edges and a numeric neighbour.
    """
    decimal = re.compile(r"[+−-]?\d+\.\d+")
    edges = []
    for row, line in enumerate(rows):
        fields = _table_line_cells(line, gap_em=0.85)
        if len(fields) < 3:
            continue
        labels = [_reconstruct_italic_run(cell).strip() for cell in fields]
        for i in range(1, len(fields) - 1):
            if not (
                decimal.fullmatch(labels[i])
                and re.search(r"[A-Za-z]{2,}", labels[i - 1])
                and any(decimal.fullmatch(label) for label in labels[i + 1 :])
            ):
                continue
            target = fields[i]
            em = target[0].size
            if em <= 0:
                continue
            edges.append(
                (
                    row,
                    target[0].x0,
                    target[-1].x1,
                    em,
                    target[0].x0 - fields[i - 1][-1].x1,
                )
            )
    result = {}
    for row, x, right, em, gap in edges:
        if gap > 1.8 * em:
            continue
        matches = {
            j
            for j, _, end, size, _ in edges
            if j != row and abs(right - end) < 0.22 * em and abs(size - em) < 0.15 * em
        }
        if len(matches) >= 2:
            result.setdefault(row, []).append(x)
    return {row: tuple(xs) for row, xs in result.items()}


def _metric_comparison_row(text):
    """A baseline followed by repeated metric and contrast subcolumns."""
    return re.fullmatch(
        r"(?:\(\s*%\s*\)\s*){0,4}([A-Z]{2,8})(?:\s*\1\s*vs\.?\s*[A-Z]\.){3,10}",
        text.strip(),
    )


def _is_identifier_header(line, rows, page_chars):
    """Keep short product names anchored over the numeric columns they label.

    Narrow column spacing can merge all the labels into an apparent sentence.
    Require independent number columns and matching identifiers elsewhere on
    the same page. Ordinary row descriptions must still be translated.
    """
    if len(rows) < 3 or not line:
        return False

    def fields(row):
        cells = []
        for ch in sorted(row, key=lambda c: c.x0):
            if not ch.get_text().strip():
                continue
            if not cells or ch.x0 - cells[-1][-1].x1 > 0.65 * ch.size:
                cells.append([])
            cells[-1].append(ch)
        return [
            ("".join(c.get_text() for c in cell), (cell[0].x0 + cell[-1].x1) / 2)
            for cell in cells
        ]

    labels = fields(line)
    # A sample CSV can be printed as a table. The uppercase identifiers
    # are literal input keys, including an occasional plain key in the same
    # header. Require a consistent sequence of numeric rows underneath.
    if (
        len(labels) >= 3
        and all(re.fullmatch(r"[A-Z][A-Z0-9_]{1,31}", name) for name, _ in labels)
        and sum("_" in name for name, _ in labels) >= 2
    ):
        centers = [x for _, x in labels]
        aligned = 0
        for row in rows[1:5]:
            values = fields(row)
            if len(values) == len(labels) and all(
                re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value)
                and min(range(len(centers)), key=lambda k: abs(centers[k] - x)) == i
                for i, (value, x) in enumerate(values)
            ):
                aligned += 1
        if aligned >= 2:
            return True
    if len(labels) < 4 or not all(
        re.fullmatch(r"[a-z][a-z0-9_-]{1,26}", name) for name, _ in labels
    ):
        return False
    if not any(re.search(r"[0-9_-]", name) for name, _ in labels):
        return False
    centers = [
        x
        for row in rows[1:5]
        for token, x in fields(row)
        if re.fullmatch(r"\d+(?:\.\d+)?", token)
    ]
    if not all(any(abs(x - cx) <= line[0].size for cx in centers) for _, x in labels):
        return False
    label_ids = {object_id(ch) for ch in line}
    outside = _reconstruct_italic_run(
        [ch for ch in page_chars if object_id(ch) not in label_ids]
    ).casefold()
    return (
        sum(
            bool(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", outside))
            for name, _ in labels
        )
        >= len(labels) - 1
    )


def _table_description_columns(lines):
    """Infer repeated value/description boundaries, not arbitrary word gaps."""
    candidates = []
    parameter_edges = []
    narrow_edges = []
    for row, line in enumerate(lines):
        ordered = sorted(line, key=lambda ch: ch.x0)
        # Long compound names can leave less than one em before a fixed
        # atom/group label. Learn that column from the short rows where
        # the group is clearly separated and followed by decimal readings.
        cells = _table_line_cells(ordered)
        if row < 4:
            # In multi-line headers, adjacent textual labels can have only
            # a one-em gap. Confirm the same column start in at least two
            # other rows before separating two multi-word fields.
            headings = _table_line_cells(ordered, gap_em=0.8)
            if len(headings) >= 4 and all(
                re.fullmatch(
                    r"[A-Za-z][A-Za-z0-9 ]{1,29}", _reconstruct_italic_run(cell)
                )
                for cell in headings
            ):
                for cell in headings[1:]:
                    x, em = cell[0].x0, cell[0].size
                    candidates.append((row, x, em))
                    narrow_edges.append(x)
        if len(cells) >= 3:
            values = [_reconstruct_italic_run(cell) for cell in cells]
            for n, cell in enumerate(cells[:-2]):
                if (
                    re.fullmatch(r"[A-Z][CHODNS]*(?:\s*\d{1,2})?", values[n])
                    and sum(bool(re.search(r"\d+\.\d+", v)) for v in values[n + 1 :])
                    >= 2
                ):
                    candidates.append((row, cell[0].x0, cell[0].size))
        for index in range(1, len(ordered)):
            left, right = ordered[index - 1], ordered[index]
            em = max(left.size, right.size)
            if right.x0 - left.x1 < 0.8 * em:
                continue
            if right.get_text().isdigit() or (
                (
                    _MATH_FONT_RE.search(_font_name(right.fontname))
                    or re.match(r"^MT(?:MI|SY)", _font_name(right.fontname))
                    or re.fullmatch(r"[Α-Ωα-ω]", right.get_text())
                )
                and re.fullmatch(r"[A-Za-zΑ-Ωα-ω]", right.get_text())
            ):
                # A compact parameter, its value and a following description
                # may repeat twice on one physical row. Keep the script with
                # the symbol. Only repeated x positions qualify below.
                parameter_edges.append((row, right.x0, em))
                if right.x0 - left.x1 <= 1.8 * em:
                    narrow_edges.append(right.x0)
                continue
            prefix = _reconstruct_italic_run(ordered[:index])
            suffix = _reconstruct_italic_run(ordered[index:])
            if (
                re.search(r"\d", prefix)
                and re.match(r"[A-Za-z]{3,}\b", suffix)
                and len(re.findall(r"[A-Za-z]{2,}", suffix)) >= 2
            ):
                candidates.append((row, right.x0, em))
    # A well-separated number is evidence for the same cut on a nearby
    # tight row, but not itself a reason to add a new column boundary.
    candidates.extend(
        (row, x, em)
        for row, x, em in parameter_edges
        if any(abs(x - position) < 0.2 * em for position in narrow_edges)
    )
    return tuple(
        sorted(
            {
                x
                for row, x, em in candidates
                if len({r for r, y, _ in candidates if abs(x - y) < 0.2 * em}) >= 3
            }
        )
    )


def _stacked_table_headings(lines):
    """Keep multi-row headings in their own columns above the data."""
    if len(lines) < 4:
        return {}, ()
    rows = [_table_line_cells(line, gap_em=0.8) for line in lines[:3]]
    if len(rows[0]) < 4:
        return {}, ()
    headers = [_reconstruct_italic_run(cell).strip() for cell in rows[0]]
    repeated = {
        word
        for word in headers
        if re.fullmatch(r"[A-Z][a-z]{2,25}", word) and headers.count(word) >= 3
    }
    repeat_tail = {}
    for root in rows[0]:
        if not re.fullmatch(
            r"[A-Z][A-Za-z]{2,23}", _reconstruct_italic_run(root).strip()
        ):
            continue
        matches = []
        for row in rows[1:]:
            aligned = [
                cell
                for cell in row
                if abs(cell[0].x0 - root[0].x0) < 0.22 * root[0].size
            ]
            if len(aligned) != 1:
                break
            matches.append(aligned[0])
        if len(matches) != 2:
            continue
        parts = [_reconstruct_italic_run(c).strip() for c in matches]
        if (
            re.fullmatch(r"[A-Z][a-z]{3,19}", parts[0])
            and re.fullmatch(r"[a-z]{3,20}", parts[1])
            and all(
                0.8 * root[0].size
                <= _char_baseline(a[0]) - _char_baseline(b[0])
                <= 1.6 * root[0].size
                for a, b in ((root, matches[0]), tuple(matches))
            )
        ):
            repeat_tail.setdefault(tuple(parts), []).append([root, *matches])
    for group in repeat_tail.values():
        if len(group) >= 3:
            return (
                {
                    object_id(c[0]): object_id(column[0][0])
                    for column in group
                    for c in column[1:]
                },
                tuple(column[0][0].x0 for column in group),
            )
    if not repeated:
        return {}, ()
    columns = []
    for head, title in zip(rows[0], headers):
        if not re.fullmatch(r"[A-Z][a-z]{2,25}", title):
            continue
        x = head[0].x0
        group = [head]
        for row in rows[1:]:
            matching = [
                cell
                for cell in row
                if abs(cell[0].x0 - x) <= 0.25 * head[0].size
                and 0.8 * head[0].size
                <= _char_baseline(group[-1][0]) - _char_baseline(cell[0])
                <= 1.65 * head[0].size
                and re.fullmatch(
                    r"[a-z][a-z -]{1,32}", _reconstruct_italic_run(cell).strip()
                )
            ]
            if len(matching) != 1:
                break
            group.extend(matching)
        if len(group) > 1:
            columns.append((title, group))
    if sum(title in repeated and len(group) == 3 for title, group in columns) < 3:
        return {}, ()
    return (
        {
            object_id(row[0]): object_id(group[0][0])
            for _, group in columns
            for row in group[1:]
        },
        tuple(group[0][0].x0 for _, group in columns),
    )


def _wrapped_table_label_pairs(lines: list[list[LTChar]]) -> dict[int, int]:
    """Join an indented label continuation with values on its final line.

    A row label can wrap above its numeric columns.  Releasing each physical
    line as an independent table cell loses the noun phrase's context.  Require
    both the hanging indent and two numeric value cells before sharing a class;
    aligned neighboring rows and separate prose columns remain independent.
    """
    pairs: dict[int, int] = {}
    rows = [_table_line_cells(line) for line in lines]
    for previous, current in zip(rows, rows[1:]):
        if len(previous) == len(current) == 1:
            a, b = previous[0], current[0]
            before, after = _reconstruct_italic_run(a), _reconstruct_italic_run(b)
            em = max(a[0].size, b[0].size)
            if (
                before.startswith("(")
                and before.count("(") == before.count(")") + 1
                and before.endswith(("-", "–", "—"))
                and re.fullmatch(r"[A-ZÀ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’ .-]{2,50}\)", after)
                and abs(a[0].x0 - b[0].x0) < 0.45 * em
                and 0.85 * em
                <= _char_baseline(a[0]) - _char_baseline(b[0])
                <= 1.65 * em
            ):
                pairs[object_id(b[0])] = object_id(a[0])
            continue
        if len(previous) != 1 or len(current) < 3:
            continue
        left, right = previous[0], current[0]
        before = _reconstruct_italic_run(left).strip()
        after = _reconstruct_italic_run(right).strip()
        if (
            len(re.findall(r"[A-Za-z]{2,}", before)) < 3
            or re.search(r"[A-Za-z]$", before) is None
            or re.match(r"[a-z]{2,}\b", after) is None
            or any(
                re.match(r"^[+\-−]?\d", _reconstruct_italic_run(cell).strip()) is None
                or re.search(r"[A-Za-z]{2,}", _reconstruct_italic_run(cell))
                for cell in current[1:]
            )
        ):
            continue
        left_size = max(float(ch.size) for ch in left)
        right_size = max(float(ch.size) for ch in right)
        if min(left_size, right_size) <= 0:
            continue
        em = max(left_size, right_size)
        indent = right[0].x0 - left[0].x0
        baseline_gap = _char_baseline(left[0]) - _char_baseline(right[0])
        if (
            min(left_size, right_size) < 0.9 * em
            or not 0.35 * em <= indent <= 2 * em
            or not 0.85 * em <= baseline_gap <= 1.5 * em
            or max(ch.x1 for ch in right) > max(ch.x1 for ch in left) + 2 * em
            or any(_is_non_horizontal_text_matrix(ch.matrix) for ch in left + right)
        ):
            continue
        pairs[object_id(right[0])] = object_id(left[0])
    return pairs


def _source_list_markers(chars: list[LTChar], excluded: set[int]) -> set[int]:
    """Recognize physical list prefixes, including TeX-mapped glyphs.

    A marker is separate from the reflowed text, so each item keeps its source
    baseline and hanging indent.  An inline product/minus/asterisk has preceding
    text on the same line and must remain part of its formula instead.
    """
    horizontal = [
        ch
        for ch in chars
        if object_id(ch) not in excluded
        and not _is_non_horizontal_text_matrix(ch.matrix)
        and ch.get_text().strip()
    ]
    prefixes = {"•", "\\bullet", "--", "–", "—", "*", "\\ast"}
    markers: set[int] = set()
    for char in horizontal:
        if char.get_text().strip() not in prefixes:
            continue
        em = float(char.size)
        baseline = _char_baseline(char)
        row = [
            ch
            for ch in horizontal
            if ch is not char and abs(_char_baseline(ch) - baseline) <= 0.25 * em
        ]
        # Other columns can occupy the same baseline; inspect the local gap.
        if any(0 <= char.x0 - ch.x1 < 3 * em for ch in row):
            continue
        # A minus sign can wrap onto a new physical line immediately
        # before the magnitude of a measurement (e.g. −127 dBm).
        # Negative kerning can put the first digit just inside the dash.
        adjacent = sorted(
            (ch for ch in row if ch.x0 >= char.x1 - 0.12 * em), key=lambda ch: ch.x0
        )
        if (
            char.get_text().strip() in {"–", "—"}
            and adjacent
            and adjacent[0].get_text().isdigit()
            and adjacent[0].x0 - char.x1 <= 0.18 * em
            and re.match(
                r"^\d{1,5}(?:\.\d+)?(?:dBm|dB|[kMG]?Hz|[µmunp]?s|[µnm]?V|[µnm]?A|°C)",
                "".join(
                    c.get_text().strip()
                    for c in adjacent[:12]
                    if c.x0 - char.x1 < 7 * em
                ),
            )
        ):
            continue
        following = [ch for ch in adjacent if ch.x0 >= char.x1]
        if not following or not 0 <= following[0].x0 - char.x1 <= 1.2 * em:
            continue
        # Word evidence prevents a standalone mathematical bullet/minus from
        # being mistaken for a list.  The item may begin with an inline formula.
        if not any(
            getattr(ch, "_pdf2zh_prose_word", False)
            for ch in following
            if ch.x0 - char.x1 < 14 * em
        ):
            continue
        markers.add(object_id(char))
    return markers


def _algorithm_display_math_chars(
    chars: list[LTChar], recovered: dict[int, int], region_types: dict[int, str]
) -> set[int]:
    """Keep a displayed equation below an algorithm instruction at its anchor.

    Formula detection sometimes wraps an instruction and the following display
    in one box.  Recovering its prose must not pull that display into the line.
    Require a separated relation baseline, not merely a low subscript or a
    fraction denominator, before identifying a display band.
    """
    grouped: dict[int, list[LTChar]] = {}
    for char in chars:
        cls = recovered.get(object_id(char))
        if region_types.get(cls) == "algorithm":
            grouped.setdefault(cls, []).append(char)
    preserved: set[int] = set()
    for group in grouped.values():
        prose = [ch for ch in group if getattr(ch, "_pdf2zh_prose_word", False)]
        if not prose:
            continue
        em = float(np.median([ch.size for ch in prose]))
        baselines = sorted({_char_baseline(ch) for ch in prose})
        for char in group:
            if char.get_text().strip() not in {"=", ":=", "←", "\\leftarrow"}:
                continue
            baseline = _char_baseline(char)
            if min(abs(baseline - y) for y in baselines) <= 0.85 * em:
                continue
            above = [y for y in baselines if y > baseline]
            if not above:
                continue
            below = [y for y in baselines if y < baseline]
            top = (min(above) + baseline) / 2
            bottom = (max(below) + baseline) / 2 if below else -float("inf")
            preserved.update(
                object_id(ch) for ch in group if bottom < _char_baseline(ch) < top
            )
    return preserved


def _recover_supplementary_caption_lines(chars, region_types, excluded):
    """Reunite explicit supplementary captions split or hidden by detections.

    Only complete, numbered caption labels followed by explanatory prose are
    released. Ordinary figure labels and a bare supplementary running head do
    not provide that evidence.
    """
    rows = []
    for char in sorted(chars, key=lambda ch: (-_char_baseline(ch), ch.x0)):
        if object_id(char) in excluded or _is_non_horizontal_text_matrix(char.matrix):
            continue
        row = next(
            (
                r
                for r in reversed(rows[-3:])
                if abs(_char_baseline(r[0]) - _char_baseline(char))
                <= 0.25 * max(r[0].size, char.size)
            ),
            None,
        )
        if row is None:
            rows.append([char])
        else:
            row.append(char)
    recovered = {}
    next_class = max(region_types, default=1) + 1
    cells = []
    for row in rows:
        row.sort(key=lambda ch: ch.x0)
        cell = []
        for char in row:
            if cell and char.x0 - cell[-1].x1 > 2 * max(char.size, cell[-1].size):
                cells.append(cell)
                cell = []
            cell.append(char)
        if cell:
            cells.append(cell)
    for row in cells:
        text = _reconstruct_italic_run(row).strip()
        match = re.match(
            r"^(?:Supplementary|Supplemental|Supporting)\s+(Scheme|Figure|Table)\s+[A-Z]?\d+[A-Za-z]?\s*[.:]\s+",
            text,
            re.I,
        )
        if match is None or len(re.findall(r"[A-Za-z]{3,}", text[match.end() :])) < 2:
            continue
        region_types[next_class] = (
            "table_caption" if match[1].lower() == "table" else "figure_caption"
        )
        for char in row:
            recovered[object_id(char)] = next_class
        next_class += 1
    return recovered


def _algorithm_call_prose(chars):
    """Return command and termination text around a typeset function call."""
    procedure = [
        c
        for c in chars
        if re.search(r"^CMTT|Mono|Courier", _font_name(c.fontname))
        and c.get_text().isalpha()
    ]
    if len(procedure) < 3:
        return ()
    em = procedure[0].size
    if em <= 0 or any(
        abs(_char_baseline(ch) - _char_baseline(procedure[0])) > 0.25 * em
        for ch in procedure
    ):
        return ()
    left, right = min(ch.x0 for ch in procedure), max(ch.x1 for ch in procedure)
    row = sorted(
        (
            c
            for c in chars
            if abs(_char_baseline(c) - _char_baseline(procedure[0])) <= 0.25 * em
        ),
        key=lambda c: c.x0,
    )
    opening = next(
        (c for c in row if c.get_text() == "(" and abs(c.x0 - right) <= 0.3 * em), None
    )
    closing = next(
        (c for c in reversed(row) if c.get_text() == ")" and c.x0 > right), None
    )
    if not opening or not closing:
        return ()
    before = [c for c in row if c.x0 < left - 0.1 * em]
    after = [c for c in row if c.x0 >= closing.x1 - 0.1 * em]
    while before and not before[0].get_text().isalpha():
        before.pop(0)
    if not (
        re.fullmatch(
            r"(?:Run|Apply|Execute|Call) [A-Za-z -]{4,70}",
            _reconstruct_italic_run(before),
        )
        and re.fullmatch(
            r"(?:until|while|unless) [a-z -]{3,65}", _reconstruct_italic_run(after)
        )
    ):
        return ()
    return before, after


def _author_notes(lines, height):
    """Recover complete author statements, leaving contact details and notices alone."""
    rows = [sorted(line, key=lambda ch: ch.x0) for line in lines if line]
    texts = [_reconstruct_italic_run(line) for line in rows]
    for index, text in enumerate(texts):
        if max(ch.y1 for ch in rows[index]) > 0.32 * height:
            continue
        if re.fullmatch(
            r"[*†‡§#]?\s*(?:These|Both|The first) (?:two |three )?authors "
            r"contributed equally(?: to this (?:work|study|article))?\.?",
            text,
            re.I,
        ):
            yield rows[index]
            continue
        funding = re.match(r"^Funding\s*:\s*[A-Z]", text)
        manuscript = re.match(r"^Manuscript received \d", text)
        if not funding and not manuscript:
            continue
        # Restrict the run to adjacent, aligned rows in a single column.
        # A complete terminal sentence is required before exposing any row.
        group = []
        for j in range(index, min(len(rows), index + 9)):
            if re.search(
                r"@|https?://|copyright|redistribution|©|\\(?:dagger|ast)",
                texts[j],
                re.I,
            ):
                break
            line = rows[j]
            em = rows[index][0].size
            if j > index and (
                abs(line[0].x0 - rows[index][0].x0) > 3 * em
                or not 0.6 * em
                <= _char_baseline(rows[j - 1][0]) - _char_baseline(line[0])
                <= 1.65 * em
            ):
                break
            group.extend(line)
            if not texts[j].endswith("."):
                continue
            note = " ".join(texts[index : j + 1])
            if (
                funding and re.search(r"\b(?:support\w*|funded|grants?)\b", note, re.I)
            ) or (
                manuscript
                and re.search(
                    r"\b(?:associate editor|editor coordinating)\b", note, re.I
                )
            ):
                yield group
                break


def _comparison_table_groups(lines):
    """Recover small qualitative entries under a repeated grid of method codes.

    Several diagram-like tables have no numeric rows. Require a row of
    distinct paired identifiers, at least three complete rows underneath
    them and matching centers. Keep the code row on the original glyph path.
    """
    if len(lines) < 4:
        return ()
    header = _table_line_cells(lines[0], gap_em=0.3)
    if not 3 <= len(header) <= 12:
        return ()
    codes = [_reconstruct_italic_run(c).strip() for c in header]
    if len(set(codes)) != len(codes) or not all(
        re.fullmatch(r"[A-Z][A-Z0-9]{1,6}[-–][A-Z0-9]{1,4}", name) for name in codes
    ):
        return ()
    centers = [(c[0].x0 + c[-1].x1) / 2 for c in header]
    em = header[0][0].size
    if em <= 0 or any(b - a < 2.5 * em for a, b in zip(centers, centers[1:])):
        return ()
    left = header[0][0].x0 - 0.24 * em
    qualifiers = re.compile(
        r"(?:yes|no|good|bad|poor|fair|weak|strong|large|small|low|high|"
        r"medium|moderate|less|more|none|limited|partial|full|true|false)",
        re.I,
    )
    rows = []
    labels = []
    for line in lines[1:]:
        data = [c for c in line if c.x0 >= left]
        label = [c for c in line if c.x0 < left]
        if label:
            labels.append(label)
        if not data:
            continue
        fields = _table_line_cells(data, gap_em=0.65)
        if len(fields) != len(header) or not all(
            abs((c[0].x0 + c[-1].x1) / 2 - x) <= 0.35 * em
            and qualifiers.fullmatch(_reconstruct_italic_run(c).strip())
            for c, x in zip(fields, centers)
        ):
            return ()
        rows.append(fields)
    if len(rows) < 3 or len(labels) < len(rows):
        return ()
    groups = []
    for fields in rows:
        y = _char_baseline(fields[0][0])
        pieces = [a for a in labels if abs(_char_baseline(a[0]) - y) < 0.77 * em]
        if not 1 <= len(pieces) <= 2:
            return ()
        if not all(
            re.fullmatch(
                r"[A-Za-z][A-Za-z -]{1,49}", _reconstruct_italic_run(p).strip()
            )
            for p in pieces
        ):
            return ()
        groups.append([c for p in pieces for c in p])
        groups.extend(fields)
    if sum(map(len, groups)) != sum(map(len, lines[1:])):
        return ()
    # A two-row label often becomes one short line in Chinese. Use the
    # common label column and the numeric rows' actual baselines, keeping
    # the header and the vertical rules at their original coordinates.
    label_left = min(ch.x0 for row in labels for ch in row)
    label_right = max(ch.x1 for row in labels for ch in row)
    if all(
        abs(row[0].x0 + row[-1].x1 - label_left - label_right) <= 0.6 * em
        for row in labels
    ):
        for row_index, fields in enumerate(rows):
            label = groups[row_index * (len(header) + 1)]
            for ch in label:
                ch._pdf2zh_comparison_cell = (label_left, label_right, fields[0][0].y0)
            for field, center in zip(fields, centers):
                for ch in field:
                    ch._pdf2zh_comparison_cell = (
                        center - 1.15 * em,
                        center + 1.15 * em,
                        field[0].y0,
                    )
    return groups


def _recover_preserved_region_prose(
    chars: list[LTChar],
    layout,
    detections,
    region_types: dict[int, str],
    excluded: set[int],
) -> dict[int, int]:
    """Recover footnote, table-cell and algorithm prose with original anchors.

    The detector deliberately protects figures and equations. Only independently
    identifiable text lines inside table/footnote/algorithm boxes are released;
    numeric cells, figure labels, equations and page furniture remain protected.
    Each recovered cell/line gets a separate paragraph to prevent column mixing.
    """
    if not detections:
        return {}
    height, width = layout.shape
    matrices = [d.bounds for d in detections if d.class_name == "source_matrix"]
    regions = [
        d
        for d in detections
        if d.class_name in {"table", "abandon", "isolate_formula", "figure"}
    ]
    relevant = []
    for char in chars:
        if object_id(char) in excluded or _is_non_horizontal_text_matrix(char.matrix):
            continue
        x, y = float(char.x0), float(char.y0)
        if matrices and any(
            left <= x <= right and bottom <= y <= top
            for left, bottom, right, top in matrices
        ):
            continue
        if (
            int(layout[int(np.clip(y, 0, height - 1)), int(np.clip(x, 0, width - 1))])
            != 0
        ):
            continue
        matches = [
            d
            for d in regions
            if d.bounds[0] <= x <= d.bounds[2] and d.bounds[1] <= y <= d.bounds[3]
        ]
        if matches:
            # A detected table provides stronger structural context than a
            # duplicate equation or abandon box over the same table contents.
            region = next((d for d in matches if d.class_name == "table"), matches[0])
            relevant.append((char, region))
    grouped: dict[int, list[LTChar]] = {}
    by_id = {d.value: d for d in regions}
    for char, region in relevant:
        grouped.setdefault(region.value, []).append(char)
    recovered: dict[int, int] = {}
    new_class = max(region_types, default=1) + 1
    for region_id, region_chars in grouped.items():
        region = by_id[region_id]
        if region.class_name == "abandon" and region.bounds[1] > height * 0.8:
            # A short continuation directly above a display often resembles
            # a running header. Require lower-case sentence grammar and a
            # display immediately below, in the same column.
            prose = _reconstruct_italic_run(region_chars)
            a, bottom, c, _ = region.bounds
            if (
                re.fullmatch(r"[a-z][a-z ,'-]{12,100}", prose)
                and re.search(
                    r"\b(?:it|we|this|one)\b.+\b(?:that|as|to|by|is|be)$", prose
                )
                and any(
                    eq.class_name == "isolate_formula"
                    and 0 <= bottom - eq.bounds[3] <= 1.5 * region_chars[0].size
                    and eq.bounds[0] < c
                    and eq.bounds[2] > a
                    for eq in regions
                )
            ):
                region_types[new_class] = "plain text"
                for char in region_chars:
                    recovered[object_id(char)] = new_class
                new_class += 1
                continue
        if region.class_name == "figure":
            # A displayed comparison with underbraces can be detected as a
            # figure. Require a brace directly beneath each label and a math
            # relation on its baseline; ordinary chart labels stay protected.
            for island in _formula_annotation_islands(region_chars):
                em = max(ch.size for ch in island)
                baseline = _char_baseline(island[0])
                braces = [
                    ch
                    for ch in region_chars
                    if ("\\underbrace" in ch.get_text() or ch.get_text() == "⏟")
                    and _MATH_FONT_RE.search(_font_name(ch.fontname))
                    and 0 < baseline - _char_baseline(ch) < 1.2 * em
                    and ch.x1 > island[0].x0
                    and ch.x0 < island[-1].x1
                ]
                if not braces or not any(
                    re.search(r"[=<>≤≥]|\\(?:leq|geq|equiv)\b", ch.get_text())
                    and abs(_char_baseline(ch) - baseline) < 0.2 * em
                    for ch in region_chars
                ):
                    continue
                # TeX's extensible braces include glyph pieces mapped to a
                # space. Include only matching-font pieces on the brace row.
                braces += [
                    ch
                    for ch in region_chars
                    if not ch.get_text().strip()
                    and ch.x1 > island[0].x0
                    and ch.x0 < island[-1].x1
                    and any(
                        ch.fontname == brace.fontname
                        and abs(_char_baseline(ch) - _char_baseline(brace)) < 0.05 * em
                        for brace in braces
                    )
                ]
                if max(ch.x1 for ch in braces) - min(ch.x0 for ch in braces) < (
                    0.8 * (island[-1].x1 - island[0].x0)
                ):
                    continue
                region_types[new_class] = "formula_annotation"
                for char in island:
                    recovered[object_id(char)] = new_class
                new_class += 1
            continue
        if region.class_name == "isolate_formula":
            prose = _reconstruct_italic_run(region_chars)
            algorithm = re.search(
                r"^\s*(?:(?:\\bullet|•)\s*)?(?:[-–—]{1,2}\s*)?"
                r"(?:Initialize|Let|For|Run|Set|Output|Given|Return|Update|Repeat|Until|While)\s+(?=[A-Za-z\\])",
                prose,
            )
            # A displayed recovery task is prose around protected mathematical
            # objects, e.g. ``recover X from (b, A), where b = A(X)``. Require
            # the complete task framing and actual math fonts; function names
            # or arbitrary explanatory words inside an equation do not qualify.
            task_words = _reconstruct_italic_run(
                [ch for ch in region_chars if getattr(ch, "_pdf2zh_prose_word", False)]
            )
            recovery_task = (
                re.search(r"^\s*recover\s+.+?\s+from\s+.+?\s+where\s+", prose, re.I)
                and re.search(r"\brecover\b.*\bfrom\b.*\bwhere\b", task_words, re.I)
                and any(
                    _MATH_FONT_RE.search(_font_name(ch.fontname)) for ch in region_chars
                )
            )
            if algorithm or recovery_task:
                region_types[new_class] = "algorithm" if algorithm else "plain text"
                for char in region_chars:
                    recovered[object_id(char)] = new_class
                new_class += 1
            else:
                for island in _formula_annotation_islands(region_chars):
                    region_types[new_class] = "formula_annotation"
                    for char in island:
                        recovered[object_id(char)] = new_class
                    new_class += 1
            # Retain other rows of a multi-line algorithm, and protect
            # only the function call itself on a command/condition row.
            for part in _algorithm_call_prose(region_chars):
                region_types[new_class] = "formula_prose"
                for ch in part:
                    recovered[object_id(ch)] = new_class
                new_class += 1
            continue
        if region.class_name == "table":
            for island in _formula_annotation_islands(region_chars):
                if _reconstruct_italic_run(island).casefold() not in {"and", "or"}:
                    continue
                region_types[new_class] = "formula_annotation"
                for char in island:
                    recovered[object_id(char)] = new_class
                new_class += 1
        lines: list[list[LTChar]] = []
        for char in sorted(region_chars, key=lambda ch: (-_char_baseline(ch), ch.x0)):
            if object_id(char) in recovered:
                continue
            line = next(
                (
                    line
                    for line in reversed(lines[-3:])
                    if abs(_char_baseline(line[0]) - _char_baseline(char))
                    <= 0.65 * max(float(line[0].size), float(char.size))
                ),
                None,
            )
            if line is None:
                lines.append([char])
            else:
                line.append(char)
        if region.class_name == "abandon":
            for note in _author_notes(lines, height):
                region_types[new_class] = "footnote"
                for char in note:
                    recovered[object_id(char)] = new_class
                new_class += 1
            for entry in _abandoned_reference_entries(lines):
                region_types[new_class] = "plain text"
                for char in entry:
                    recovered[object_id(char)] = new_class
                new_class += 1
            lines = [
                remaining
                for line in lines
                if (remaining := [ch for ch in line if object_id(ch) not in recovered])
            ]
        if region.class_name == "table" and (
            comparison := _comparison_table_groups(lines)
        ):
            for cell in comparison:
                region_types[new_class] = "table_cell"
                for ch in cell:
                    recovered[object_id(ch)] = new_class
                    if ch.get_text().isalpha():
                        ch._pdf2zh_prose_word = True
                new_class += 1
            continue
        table_continuations = (
            _wrapped_table_label_pairs(lines) if region.class_name == "table" else {}
        )
        description_columns = (
            _table_description_columns(lines) if region.class_name == "table" else ()
        )
        heading_starts = set()
        if region.class_name == "table":
            decimal_starts = _aligned_decimal_boundaries(lines)
            # Translate both cohort labels or neither. A small label such
            # as "Men" is otherwise indistinguishable from a product code.
            paired = {"men": "women", "yes": "no", "no": "yes", "low": "high"}
            cohort_rows = {}
            for row in lines:
                label = "".join(ch.get_text() for ch in row).strip()
                if label.isalpha() and len(label) <= 6 and not label.isupper():
                    cohort_rows.setdefault(label.casefold(), []).append(row)
            for key, partner in paired.items():
                for row in cohort_rows.get(key, ()):
                    if any(
                        abs(row[0].x0 - other[0].x0) < 0.35 * row[0].size
                        and abs(row[0].size - other[0].size) < 0.1 * row[0].size
                        for other in cohort_rows.get(partner, ())
                    ):
                        heading_starts.add(object_id(row[0]))
            header_pairs, starts_from_header = _stacked_table_headings(lines)
            table_continuations.update(header_pairs)
            description_columns += starts_from_header
            heading_starts.update(header_pairs.values())
        starts = set()
        if region.class_name == "abandon":
            # A raised note number can be grouped with the upper limit of
            # an inline operator instead of its own text baseline. Reattach
            # only when the next row starts just to its right.
            for i in range(len(lines) - 1):
                row = lines[i]
                following = lines[i + 1]
                if not row or not following or len(row) > 10:
                    continue
                lead = min(row, key=lambda c: c.x0)
                base = min(following, key=lambda c: c.x0)
                if (
                    lead.get_text().isdigit()
                    and 0.45 * base.size <= lead.size < 0.86 * base.size
                    and 0.15 * base.size
                    <= _char_baseline(lead) - _char_baseline(base)
                    <= 0.68 * base.size
                    and 0.25 * base.size < base.x0 - lead.x0 < 2.2 * base.size
                    and max(c.x1 for c in row) < base.x0 + 10 * base.size
                    and sum(
                        bool(getattr(c, "_pdf2zh_prose_word", False)) for c in following
                    )
                    >= 10
                    and lead.y1 <= height * 0.30
                ):
                    following.extend(row)
                    lines[i] = []
            lines = [row for row in lines if row]
            # Footnotes may start with a parenthesized equation number, a
            # variable or another symbol. A raised, smaller number followed
            # by full-sized prose provides independent geometric evidence.
            for i, row in enumerate(lines):
                ordered = sorted(row, key=lambda ch: ch.x0)
                if not ordered or not ordered[0].get_text().isdigit():
                    continue
                lead = ordered[0]
                prose = [
                    ch
                    for ch in ordered
                    if ch.get_text().isalpha()
                    and getattr(ch, "_pdf2zh_prose_word", False)
                ]
                if len(prose) < 10 or lead.y1 > height * 0.30:
                    continue
                base = prose[0]
                if (
                    0.45 * base.size <= lead.size < 0.86 * base.size
                    and 0.15 * base.size
                    <= _char_baseline(lead) - _char_baseline(base)
                    <= 0.68 * base.size
                    and 0 < base.x0 - lead.x0 < 10 * base.size
                ):
                    starts.add(i)
        previous_footnote = None
        footnote_history = []
        for row_number, line in enumerate(lines):
            line.sort(key=lambda ch: (ch.x0, -ch.y0))
            text = _reconstruct_italic_run(line)
            words = re.findall(r"[A-Za-z]{3,}", text)
            if re.search(
                r"copyright|unauthorized|downloaded|redistribution|terms-privacy",
                text,
                re.I,
            ):
                previous_footnote = None
                continue
            cells = [line]
            kind = "plain text"
            if region.class_name == "table":
                if _metric_comparison_row(text):
                    # A row of repeated metric/contrast codes is aligned
                    # independently to each score column in the original.
                    continue
                if line is lines[0] and _is_identifier_header(line, lines, chars):
                    continue
                cells = _table_line_cells(
                    line, description_columns + decimal_starts.get(row_number, ())
                )
                if line is lines[0]:
                    cells = _numeric_column_headings(lines) or cells
                elif row_number < 3 and len(cells) >= 4:
                    # A spanning subtable title may precede the actual
                    # column labels. Require numerical column support.
                    narrow = _numeric_column_headings(lines[row_number:])
                    if len(narrow) > len(cells):
                        cells = narrow
                if row_number + 1 < len(lines) and len(cells) >= 4:
                    subhead = _reconstruct_italic_run(lines[row_number + 1])
                    if _metric_comparison_row(subhead):
                        # A sequence of named systems above repeated scores
                        # may include an aggregate column before the names.
                        n = subhead.count("vs")
                        names = [
                            _reconstruct_italic_run(c).strip() for c in cells[1 - n :]
                        ]
                        if (
                            len(names) >= 3
                            and all(
                                re.fullmatch(r"[a-z]?[A-Z][\w.-]{2,29}", name)
                                for name in names
                            )
                            and any(re.search(r"[a-z][A-Z]", name) for name in names)
                        ):
                            cells = cells[: 1 - n]
                kind = "table_cell"
            elif region.class_name == "abandon":
                if max(ch.y1 for ch in line) > height * 0.30 or (
                    len(words) < 3 and previous_footnote is None
                ):
                    continue
                if (
                    not re.match(r"^(?:\d+|\(\d{1,3}\))\s*[A-Z]", text)
                    and previous_footnote is None
                    and row_number not in starts
                    and not (
                        starts
                        and row_number < min(starts)
                        and len(words) >= 6
                        and re.match(r"^[a-z]{2,}\s+", text)
                        and abs(line[0].x0 - min(c.x0 for c in lines[min(starts)]))
                        < 2 * line[0].size
                        and abs(line[0].size - max(c.size for c in lines[min(starts)]))
                        < 0.18 * line[0].size
                    )
                ):
                    # Publication/author notes use symbols; numeric scientific
                    # footnotes are the target of this recovery path.
                    number = [
                        ch
                        for ch in chars
                        if ch.get_text().isdigit()
                        and 0 <= line[0].x0 - ch.x1 <= line[0].size
                        and abs(_char_baseline(ch) - _char_baseline(line[0]))
                        < line[0].size
                    ]
                    if not number:
                        continue
                    line = sorted(number + line, key=lambda ch: ch.x0)
                    cells = [line]
                kind = "footnote"
                cells = [[]]
                for char in line:
                    if cells[-1] and char.x0 - cells[-1][-1].x1 > 2 * max(
                        char.size, cells[-1][-1].size
                    ):
                        cells.append([])
                    cells[-1].append(char)
            else:
                if not re.search(
                    r"(?:^|\s)(?:Initialize|Let|For|Run|Set|Output|Given|Return|Update|Repeat|Until|While)\b",
                    text,
                ):
                    continue
                kind = "algorithm"
            for cell in cells:
                cell_words = [
                    ch for ch in cell if getattr(ch, "_pdf2zh_prose_word", False)
                ]
                if not cell_words:
                    continue
                if kind == "table_cell":
                    prose = "".join(ch.get_text() for ch in cell_words)
                    if re.fullmatch(
                        r"[A-Z][A-Za-z_-]{1,20}\d{1,5}\s+[A-Z]{1,4}\d{1,5}",
                        _reconstruct_italic_run(cell),
                    ):
                        # Equipment and sample identifiers already printed
                        # in adjacent columns must retain separate anchors.
                        continue
                    if re.fullmatch(
                        r"\s*[+−-]?\d+(?:\.\d+)?\s*(?:pp[mbt]v?|[μµnm]?mol)\s*",
                        _reconstruct_italic_run(cell),
                    ):
                        continue
                    if (
                        len(prose) < 4 and object_id(cell[0]) not in heading_starts
                    ) or _is_scripted_table_symbol(cell):
                        continue
                if kind == "footnote":
                    baseline = float(np.median([_char_baseline(ch) for ch in cell]))
                    extra = [
                        ch
                        for ch in chars
                        if object_id(ch) not in excluded
                        and abs(_char_baseline(ch) - baseline)
                        <= 0.6 * max(c.size for c in cell)
                        and min(c.x0 for c in cell) - 2
                        <= ch.x0
                        <= max(c.x1 for c in cell)
                        and not _is_non_horizontal_text_matrix(ch.matrix)
                    ]
                    cell = sorted(
                        {object_id(ch): ch for ch in cell + extra}.values(),
                        key=lambda ch: ch.x0,
                    )
                    # Continue only a touching word clipped by the detector,
                    # never a neighboring text column across a whitespace gap.
                    for candidate in sorted(chars, key=lambda ch: ch.x0):
                        previous = cell[-1]
                        if (
                            candidate.x0 >= previous.x1 - 0.1 * previous.size
                            and candidate.x0 - previous.x1 <= 0.16 * previous.size
                            and candidate.fontname == previous.fontname
                            and abs(
                                _char_baseline(candidate) - _char_baseline(previous)
                            )
                            <= 0.15 * previous.size
                            and object_id(candidate) not in excluded
                            and object_id(candidate)
                            not in {object_id(ch) for ch in cell}
                        ):
                            cell.append(candidate)
                class_id = new_class
                if kind == "table_cell":
                    prior_id = table_continuations.get(object_id(cell[0]))
                    if prior_id in recovered:
                        class_id = recovered[prior_id]
                if kind == "footnote":
                    previous_footnote = next(
                        (
                            item
                            for item in reversed(footnote_history)
                            if abs(
                                min(ch.x0 for ch in item[0]) - min(ch.x0 for ch in cell)
                            )
                            <= 2 * max(ch.size for ch in cell)
                        ),
                        None,
                    )
                if kind == "footnote" and previous_footnote is not None:
                    prior, prior_class = previous_footnote
                    gap = min(ch.y0 for ch in prior) - max(ch.y1 for ch in cell)
                    starts_number = row_number in starts or bool(
                        re.match(
                            r"^(?:\d+|\(\d{1,3}\))\s*[A-Z]",
                            _reconstruct_italic_run(cell),
                        )
                    )
                    if not starts_number and -3 <= gap <= 1.2 * max(
                        ch.size for ch in cell
                    ):
                        class_id = prior_class
                if class_id == new_class:
                    region_types[class_id] = kind
                    new_class += 1
                for char in cell:
                    recovered[object_id(char)] = class_id
                if kind == "footnote":
                    previous_footnote = (cell, class_id)
                    footnote_history.append(previous_footnote)
    return recovered


def _bridge_recovered_footnote_math(chars, recovered, region_types, excluded):
    """Keep a footnote's operator, small domain and objective in one run.

    An abandon box may stop before the domain subscript and resume at the
    objective, breaking continuous footnote prose into independent classes.
    Join only a touching min/max-domain-objective with membership evidence.
    """
    operators = set()
    horizontal = [
        char
        for char in chars
        if object_id(char) not in excluded
        and not _is_non_horizontal_text_matrix(char.matrix)
    ]
    for first in horizontal:
        cls = recovered.get(object_id(first))
        if first.get_text() != "m" or region_types.get(cls) != "footnote":
            continue
        em = float(first.size)
        run = [first]
        for choices in ("ia", "nx"):
            found = [
                char
                for char in horizontal
                if char.get_text() in choices
                and char.fontname == first.fontname
                and abs(char.size - em) <= 0.05 * em
                and abs(_char_baseline(char) - _char_baseline(first)) <= 0.1 * em
                and -0.1 * em <= char.x0 - run[-1].x1 <= 0.1 * em
            ]
            if len(found) != 1:
                break
            run.append(found[0])
        if "".join(char.get_text() for char in run) not in {"min", "max"}:
            continue
        domain = sorted(
            [
                char
                for char in horizontal
                if (
                    run[-1].x1 - 0.1 * em <= char.x0 <= run[-1].x1 + 2.2 * em
                    and 0.5 * em <= char.size <= 0.85 * em
                    and abs(_char_baseline(char) - _char_baseline(first)) <= 0.8 * em
                    and _MATH_FONT_RE.search(_font_name(char.fontname))
                )
            ],
            key=lambda char: char.x0,
        )
        if not domain or not any(
            char.get_text().strip() in {"\\in", "∈"} for char in domain
        ):
            continue
        if domain[0].x0 - run[-1].x1 > 0.2 * em:
            continue
        objective = [
            char
            for char in horizontal
            if (
                -0.1 * em <= char.x0 - domain[-1].x1 <= 0.7 * em
                and 0.9 * em <= char.size <= 1.1 * em
                and abs(_char_baseline(char) - _char_baseline(first)) <= 0.15 * em
                and _MATH_FONT_RE.search(_font_name(char.fontname))
                and region_types.get(recovered.get(object_id(char))) == "footnote"
            )
        ]
        if len(objective) != 1:
            continue
        other_class = recovered[object_id(objective[0])]
        for key in list(recovered):
            if recovered[key] == other_class:
                recovered[key] = cls
        for char in domain:
            recovered[object_id(char)] = cls
        operators.update(object_id(char) for char in run)
    return operators


def _is_hidden_glyph_repertoire_probe(
    chars: list[LTChar],
    page_width: float,
) -> bool:
    """Detect a clipped vertical font-glyph probe at the extreme page edge.

    Some publisher PDFs contain a rotated 0-9/punctuation repertoire just outside
    the visible crop.  Re-emitting it with reconstructed text operators can move it
    one point into view.  Requiring every digit, several punctuation characters,
    ASCII-only content, a narrow edge box, and non-horizontal transforms avoids
    suppressing legitimate vertical labels and page numbers.
    """

    if len(chars) < 12 or page_width <= 0:
        return False
    text = "".join(char.get_text() for char in chars)
    if not text or any(ord(char) > 0x7F for char in text):
        return False
    if not set("0123456789").issubset(text):
        return False
    if len(set(text) & set("():,;.!?")) < 3:
        return False
    if any(
        not _is_non_horizontal_text_matrix(
            getattr(
                char,
                "_pdf2zh_source_text_state",
                None,
            ).matrix
            if getattr(char, "_pdf2zh_source_text_state", None) is not None
            else char.matrix
        )
        for char in chars
    ):
        return False
    x0 = min(float(char.x0) for char in chars)
    x1 = max(float(char.x1) for char in chars)
    edge_limit = max(8.0, 0.015 * page_width)
    return x0 <= edge_limit and x1 <= edge_limit and x1 - x0 <= edge_limit


def _formula_horizontal_geometry(chars: list[LTChar]) -> tuple[float, float]:
    """Return the visual left anchor and width of a formula glyph run.

    PDF content order is not guaranteed to start with the leftmost glyph: scripts,
    accents, and diagram labels are often emitted first.  Anchoring reconstruction
    to ``chars[0].x0`` therefore creates negative offsets and can push later glyphs
    into the page margin.  Translatable inline formulas must therefore use their
    visual bounds.  Layout-class-0 runs are preserved page content rather than
    inline formulas, however, and can intentionally contain distant glyphs in PDF
    content order.  Those runs must retain the original first-glyph anchor so their
    existing relative offsets are reproduced instead of shifting the whole group.
    """

    if not chars:
        return 0.0, 0.0
    if any(getattr(char, "_pdf2zh_layout_class", None) == 0 for char in chars):
        anchor_x = float(chars[0].x0)
        x1 = max(float(char.x1) for char in chars)
        return anchor_x, max(0.0, x1 - anchor_x)
    x0 = min(float(char.x0) for char in chars)
    x1 = max(float(char.x1) for char in chars)
    # A subset font can declare zero width for the ff ligature in a
    # subscript while the PDF renderer uses the real outline's advance.
    # Reserve space for the painted glyph without moving it or its base.
    for char in chars:
        if char.x1 > char.x0 or not hasattr(char, "get_text"):
            continue
        text = char.get_text()
        if text in {"ff", "fi", "fl", "ffi", "ffl"}:
            x1 = max(x1, float(char.x0) + 0.34 * len(text) * float(char.size))
    return x0, max(0.0, x1 - x0)


def _right_modifier_advance(run):
    """Discount only the part of an accent beyond the preceding glyphs.

    A circumflex printed on Q already lies inside the bounding box of
    Q. Subtracting its whole width would move the next word over Q.
    """
    modifier = run[-1]
    if not modifier.get_text() or unicodedata.category(modifier.get_text()[0]) not in {
        "Lm",
        "Mn",
        "Sk",
    }:
        return 0.0
    if len(run) == 1:
        return modifier.width
    end = max(ch.x1 for ch in run[:-1])
    return min(modifier.width, max(0.0, modifier.x1 - end))


def _font_name(value) -> str:
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return ""
    return str(value or "").split("+")[-1]


def _is_prose_italic_font(value) -> bool:
    font = _font_name(value)
    return bool(_PROSE_ITALIC_FONT_RE.search(font)) and not bool(
        _MATH_FONT_RE.search(font)
    )


def _is_prose_emphasis_font(value) -> bool:
    """Recognize ordinary bold/italic faces, excluding mathematical fonts."""

    font = _font_name(value)
    return bool(
        _PROSE_ITALIC_FONT_RE.search(font) or _PROSE_BOLD_FONT_RE.search(font)
    ) and not bool(_MATH_FONT_RE.search(font))


def _is_non_math_text_font(value) -> bool:
    font = _font_name(value)
    return bool(font) and not bool(_MATH_FONT_RE.search(font))


def _char_baseline(char: LTChar) -> float:
    state = getattr(char, "_pdf2zh_source_text_state", None)
    if state is not None:
        return float(state.matrix[5])
    return float(char.y0)


def _reconstruct_italic_run(chars: list[LTChar]) -> str:
    """Recover omitted word spaces from horizontal PDF glyph geometry."""
    pieces: list[str] = []
    previous: LTChar | None = None
    for char in chars:
        value = char.get_text()
        if not value:
            continue
        if previous is not None and not value.isspace():
            previous_value = previous.get_text()
            if previous_value and not previous_value.isspace():
                gap = float(char.x0) - float(previous.x1)
                em = max(float(char.size), float(previous.size), 1.0)
                line_reset = (
                    abs(_char_baseline(char) - _char_baseline(previous)) > 0.30 * em
                    or float(char.x0) < float(previous.x0) - 0.50 * em
                )
                if gap > 0.12 * em or (
                    line_reset
                    and previous_value[-1] not in "-‐‑–—"
                    and value[0].isalnum()
                ):
                    pieces.append(" ")
        pieces.append(value)
        previous = char
    return re.sub(r"\s+", " ", "".join(pieces)).strip()


def _is_high_confidence_prose_italic(
    chars: list[LTChar],
    paragraph_size: float,
    *,
    allow_heading_wrap: bool = False,
    allow_method_heading: bool = False,
) -> str | None:
    """Return reconstructed prose only when an italic formula run is clearly text."""
    visible = [
        char for char in chars if char.get_text() and not char.get_text().isspace()
    ]
    if not visible:
        return None
    method_match = _SUBSECTION_ITALIC_LABEL_RE.fullmatch(_reconstruct_italic_run(chars))
    method_heading = bool(
        allow_method_heading and method_match and method_match.group("method")
    )
    if not method_heading and any(
        getattr(char, "_pdf2zh_layout_class", 0) == 0 for char in visible
    ):
        return None
    for char in visible:
        state = getattr(char, "_pdf2zh_source_text_state", None)
        matrix = state.matrix if state is not None else char.matrix
        if _is_non_horizontal_text_matrix(matrix):
            return None

    sizes = [float(char.size) for char in visible]
    typical_size = float(np.median(sizes))
    if typical_size <= 0:
        return None
    if max(sizes) / min(sizes) > 1.05:
        return None
    if paragraph_size > 0 and not (0.90 <= typical_size / paragraph_size <= 1.10):
        return None
    baselines = [_char_baseline(char) for char in visible]
    baseline_tolerance = max(0.8, 0.08 * typical_size)
    if not allow_heading_wrap and max(baselines) - min(baselines) > baseline_tolerance:
        return None
    line_start = visible[0]
    line_count = 1
    for position, (previous, current) in enumerate(zip(visible, visible[1:]), 1):
        baseline_change = _char_baseline(previous) - _char_baseline(current)
        if abs(baseline_change) > baseline_tolerance:
            if (
                not allow_heading_wrap
                or not 0.9 * typical_size
                <= baseline_change
                <= (2.5 if method_heading else 1.8) * typical_size
                or abs(float(current.x0) - float(line_start.x0)) > 0.5 * typical_size
            ):
                return None
            line_count += 1
            if line_count > 3:
                return None
            continue
        gap = float(current.x0) - float(previous.x1)
        if gap > 0.60 * typical_size:
            if (
                allow_heading_wrap
                and method_match
                and gap <= 1.25 * typical_size
                and re.fullmatch(
                    r"\d+(?:\.\d+){1,4}\.",
                    "".join(c.get_text() for c in visible[:position]),
                )
            ):
                continue
            return None

    text = _reconstruct_italic_run(chars)
    parenthetical_connector = bool(_PARENTHETICAL_ITALIC_CONNECTOR_RE.fullmatch(text))
    quoted_prose = bool(_QUOTED_ITALIC_PROSE_RE.fullmatch(text))
    front_matter_label = bool(_STRUCTURAL_ITALIC_LABEL_RE.match(text))
    subsection_label = bool(_SUBSECTION_ITALIC_LABEL_RE.fullmatch(text))
    runin_heading = bool(_RUNIN_ITALIC_HEADING_RE.fullmatch(text))
    structural_label = front_matter_label or subsection_label or runin_heading
    alkyl_prefix = re.fullmatch(r"(?:tert|sec)[-‐‑–—]", text, re.IGNORECASE)
    all_italic = all(_is_prose_italic_font(char.fontname) for char in visible)
    if not all_italic and not (
        (
            (front_matter_label or parenthetical_connector)
            and all(_is_prose_emphasis_font(char.fontname) for char in visible)
        )
        or (
            runin_heading
            and any(_is_prose_italic_font(char.fontname) for char in visible)
            and all(_is_non_math_text_font(char.fontname) for char in visible)
        )
        or (
            alkyl_prefix
            and all(_is_prose_italic_font(char.fontname) for char in visible[:-1])
            and visible[-1].get_text() in "-‐‑–—"
            and _is_non_math_text_font(visible[-1].fontname)
        )
    ):
        # Ordinary bold text is not generally interchangeable with prose:
        # variables, diagram labels, headings, and author metadata often use it.
        # Only the closed front-matter/connector forms above may bridge the mixed
        # BoldItalic -> Bold runs emitted by IEEE PDFs.
        return None
    if (
        not text
        or any(
            not (char.isalpha() or char.isspace() or char in "-‐‑–—'’.")
            for char in text
        )
        and not (
            parenthetical_connector or runin_heading or quoted_prose or subsection_label
        )
    ):
        return None
    letters = [char for char in text if char.isalpha()]
    forced_short_prose = bool(
        len(letters) >= 2
        and any(getattr(char, _FORCED_STYLED_PROSE_ATTR, False) for char in visible)
    )
    if len(letters) < (2 if parenthetical_connector else 4) and not (
        forced_short_prose or alkyl_prefix
    ):
        return None
    words = re.findall(r"[^\W\d_]+", text, flags=re.UNICODE)
    if not words:
        return None

    compact = "".join(letters).casefold()
    if (
        compact in _NON_TRANSLATABLE_ITALIC_PHRASES
        or _PROTECTED_ITALIC_MEMBERSHIP_RE.fullmatch(compact) is not None
    ):
        return None
    if parenthetical_connector:
        return text
    if not structural_label and not alkyl_prefix and words[0].casefold() in _MATH_WORDS:
        return None
    if not structural_label and len(words) >= 2 and len(words[0]) == 1:
        # A one-letter leading atom is much more likely to be a variable label
        # (``Q factor``, ``p value``) than translatable emphasized prose.
        return None
    if not structural_label and any(
        word != word.lower() and word != word.upper() and word != word.capitalize()
        for word in words
    ):
        # Preserve camel/mixed-case model and product identifiers such as
        # SoundBeam, WavLM, and iSWAP.
        return None
    if (
        not structural_label
        and len(words) >= 2
        and all(word.isupper() for word in words)
    ):
        return None
    if (
        not structural_label
        and len(words) >= 2
        and all(word == word.capitalize() for word in words)
    ):
        # Italic author names and personal titles are common in IEEE front
        # matter.  Structural labels are the deliberate exception.
        return None
    if len(words) == 1:
        word = words[0]
        lowered = word.casefold()
        if (lowered in _MATH_WORDS and not alkyl_prefix) or word.isupper():
            return None
        if word != word.lower() and word != word.capitalize():
            return None
    if (
        not structural_label
        and len(words) == 2
        and words[0][:1].isupper()
        and words[0][1:].islower()
        and words[1].islower()
    ):
        # Conservative handling of binomial taxonomic names.
        return None
    return text


def _release_standalone_italic_headings(
    segments: list[str],
    formula_runs: list[list[LTChar]],
    formula_paragraphs: list[int],
    paragraphs: list["Paragraph"],
) -> None:
    """Expose complete subsection headings to every translation backend.

    A wrapped all-italic heading can become one opaque formula even though the
    layout model correctly identified its title region. Only a complete numbered
    or closed methodology heading in that region may cross baselines; math retains the
    stricter single-line classifier.
    """
    for formula_id, (chars, paragraph_id) in enumerate(
        zip(formula_runs, formula_paragraphs, strict=True)
    ):
        if not 0 <= paragraph_id < len(paragraphs):
            continue
        paragraph = paragraphs[paragraph_id]
        marker = f"{{v{formula_id}}}"
        if (
            paragraph.region_kind == "plain text"
            and chars
            and segments[paragraph_id].rstrip().endswith("(" + marker + ":")
            and _reconstruct_italic_run(chars).strip() == "Note"
            and all(_is_prose_italic_font(ch.fontname) for ch in chars)
        ):
            segments[paragraph_id] = segments[paragraph_id].replace(marker, "Note")
            continue
        if segments[paragraph_id].strip() != marker:
            continue
        # A short italic lead-in often ends at a full stop halfway across
        # the first line. Only join with the continuation in the very same
        # text box, on the same baseline, with no gap for another column.
        if (
            paragraph.region_kind == "plain text"
            and paragraph_id + 1 < len(segments)
            and chars
        ):
            nxt = paragraphs[paragraph_id + 1]
            label = _reconstruct_italic_run(chars).strip()
            rest = segments[paragraph_id + 1]
            front = bool(
                re.fullmatch(
                    r"(?:Abstract|Index\s*Terms?)\s*[—–]\s*[A-Za-z]{1,28}", label, re.I
                )
            )
            heading = (
                re.fullmatch(r"[A-Z][a-z-]{2,32}(?: +[a-z-]{2,30}){1,7}\.", label)
                and all(_is_prose_italic_font(ch.fontname) for ch in chars)
                and re.match(r"\s*[A-Z][a-z]{1,}\b", rest)
                and len(rest) > 40
            )
            if (
                (
                    heading
                    or (front and re.match(r"\s*[a-z]{2,}\b", rest) and len(rest) > 15)
                )
                and nxt.region_kind == "plain text"
                and paragraph.layout_class > 1
                and paragraph.layout_class == nxt.layout_class
                and abs(nxt.size - paragraph.size) < 0.12 * paragraph.size
                and abs(nxt.y - paragraph.y) < 0.18 * paragraph.size
                and -0.1 * paragraph.size <= nxt.x - paragraph.x1 <= paragraph.size
                and paragraph.x0 >= nxt.x0 - 0.15 * paragraph.size
                and paragraph.x0 < nxt.x0 + 2.5 * paragraph.size
                and all(not _is_non_horizontal_text_matrix(ch.matrix) for ch in chars)
            ):
                prefix = label + ("" if rest[:1].isspace() else " ")
                segments[paragraph_id] = ""
                segments[paragraph_id + 1] = prefix + rest
                nxt.break_offsets = [n + len(prefix) for n in nxt.break_offsets]
                nxt.x = paragraph.x
                continue
        method_match = _SUBSECTION_ITALIC_LABEL_RE.fullmatch(
            _reconstruct_italic_run(chars)
        )
        method_heading = bool(method_match and method_match.group("method"))
        if paragraph.region_kind != "title" and not (
            method_heading and paragraph.region_kind in {"", "plain text"}
        ):
            continue
        text = _is_high_confidence_prose_italic(
            chars,
            paragraph.size,
            allow_heading_wrap=True,
            allow_method_heading=method_heading,
        )
        if text is not None and _SUBSECTION_ITALIC_LABEL_RE.fullmatch(text):
            segments[paragraph_id] = text
            paragraph.brk = True
            if method_heading:
                paragraph.region_kind = "title"


def _has_inline_prose_context(
    segment: str,
    formula_id: int,
    styled_text: str | None = None,
) -> bool:
    marker = re.compile(rf"\{{\s*v\s*{formula_id}\s*\}}", re.IGNORECASE)
    match = marker.search(segment)
    if match is None:
        return False
    left = segment[: match.start()].rstrip()
    right = segment[match.end() :].lstrip()
    chemical_prefix = bool(
        styled_text and re.fullmatch(r"(?:tert|sec)[-‐‑–—]", styled_text, re.IGNORECASE)
    )
    chemical_tail = re.match(
        r"(?:(?:prop|but|pent|hex|hept|oct|non|dec)(?:yl|oxy)|amyl)\b",
        segment[match.end() :],
        re.IGNORECASE,
    )
    blocked = "=+−-*/×÷<>[]_"
    if (
        left
        and left[-1] in blocked
        and not (
            chemical_prefix
            and chemical_tail
            and re.search(r"\b(?:di|tri|tetra|bis|tris)-$", left, re.IGNORECASE)
        )
    ):
        return False
    if right and right[0] in blocked:
        return False
    # "a negative x-rotation" can have its emphasized adjective and
    # the hatted axis in separate styles at the end of a line.
    if (
        styled_text in {"positive", "negative"}
        and re.search(r"\b(?:a|an|the)\s*$", left)
        and re.match(
            r"\{v\d+\}\s*[-‐‑]?\s*(?:rotation|displacement|pulse|bias|offset)\b", right
        )
    ):
        return True
    if chemical_prefix:
        # Italic chemical prefixes belong to the following alkyl name even
        # at the start of an enumerated reagent list, e.g. ``(iv) tert-butyl``.
        # Site labels and stereochemical descriptors are deliberately excluded.
        return chemical_tail is not None
    prose_boundary_punctuation = r"[\s,;:.!?“”\"'‘’]*"
    left_is_prose = (
        re.search(rf"[A-Za-z]{{2,}}{prose_boundary_punctuation}$", left) is not None
    )
    right_is_prose = (
        re.match(rf"{prose_boundary_punctuation}[A-Za-z]{{2,}}", right) is not None
    )
    if left_is_prose and right_is_prose:
        return True
    if (
        styled_text
        and _is_structural_styled_text(styled_text)
        and marker.fullmatch(segment.strip()) is not None
    ):
        # IEEE emits ``Abstract—In`` and ``Index Terms—Deep`` as their own
        # formula-only paragraph immediately before the remainder of the prose.
        # This closed label form is self-describing, so it does not need ordinary
        # text on either side inside the same parser segment.
        return True
    if not styled_text or not (left_is_prose or right_is_prose):
        words = re.findall(r"[^\W\d_]+", styled_text, flags=re.UNICODE)
        surrounding_prose = _FORMULA_MARKER_RE.sub(" ", segment)
        if len(words) < 3 or len(re.findall(r"[A-Za-z]{2,}", surrounding_prose)) < 2:
            return False
    words = re.findall(r"[^\W\d_]+", styled_text, flags=re.UNICODE)
    # A strong multiword style run can sit at a paragraph boundary or directly
    # beside another style run.  Requiring prose on both immediate sides caused
    # IEEE Abstract/Index Terms labels and adjacent emphasized noun phrases to
    # remain opaque formula placeholders.  Short one-word emphasis retains the
    # stricter two-sided requirement.
    return len(words) >= 2 or bool(
        _PARENTHETICAL_ITALIC_CONNECTOR_RE.fullmatch(styled_text)
    )


def _standalone_italic_affiliation(
    chars: list[LTChar], segment: str, paragraph: "Paragraph"
) -> str | None:
    """Recover a typeset institution line beside its affiliation superscript.

    The paragraph font size can come from the superscript rather than the
    address.  Institution syntax and a formula-only numbered block provide
    stronger evidence here than the inline-prose font-size heuristic.
    """
    if paragraph.region_kind not in {"", "plain text"}:
        return None
    surrounding = _FORMULA_MARKER_RE.sub("", segment)
    if re.search(r"[^\d\s,;*†‡]", surrounding):
        return None
    visible = [char for char in chars if char.get_text().strip()]
    if not visible or any(
        getattr(char, "_pdf2zh_layout_class", 0) == 0
        or not _is_prose_italic_font(char.fontname)
        or _is_non_horizontal_text_matrix(char.matrix)
        for char in visible
    ):
        return None
    sizes = [float(char.size) for char in visible]
    if min(sizes) <= 0 or max(sizes) / min(sizes) > 1.08:
        return None
    baselines = [_char_baseline(char) for char in visible]
    if max(baselines) - min(baselines) > max(0.8, 0.10 * min(sizes)):
        return None
    text = _reconstruct_italic_run(chars)
    if (
        not looks_like_affiliation(text)
        or "," not in text
        or len(re.findall(r"[A-Za-z]{2,}", text)) < 3
        or re.search(r"[=+×÷∑∫<>]", text)
    ):
        return None
    return text


def _join_wrapped_italic_terms(segments, runs, owners, paragraphs, candidates):
    """Join italic text divided by a physical line break, not a subtraction.

    The leading run must already be classified as prose. Require the
    rejoined final word or word pair elsewhere in the same source page.
    This keeps isolated formula letters and unfamiliar names untouched.
    """
    if not candidates:
        return
    evidence = None
    for pid, source in enumerate(segments):
        if (
            paragraphs[pid].region_kind != "plain text"
            or getattr(paragraphs[pid], "bibliography_parts", ())
            or getattr(paragraphs[pid], "affiliation_parts", ())
        ):
            continue
        for match in reversed(list(re.finditer(r"\{v(\d+)\}[ \t]*\{v(\d+)\}", source))):
            first, second = map(int, match.groups())
            if (
                first not in candidates
                or first == second
                or max(first, second) >= len(runs)
                or owners[first] != pid
                or owners[second] != pid
                or not runs[first]
                or not runs[second]
                or any(source.count(f"{{v{i}}}") != 1 for i in (first, second))
            ):
                continue
            a, b = runs[first], runs[second]
            left = candidates[first].strip()
            right = _reconstruct_italic_run(b).strip()
            em = a[-1].size
            if (
                not re.fullmatch(r"(?:[a-z]{2,24} ){1,5}[a-z]{2,24}-?", left)
                or not re.fullmatch("[a-z]{3,24}", right)
                or not 0.8 * em < a[-1].y0 - b[0].y0 < 1.9 * em
                or a[0].x0 - b[0].x0 < 2 * em
                or not _is_prose_italic_font(a[0].fontname)
                or any(
                    ch.fontname != a[0].fontname
                    or abs(ch.size - em) > 0.08 * em
                    or _is_non_horizontal_text_matrix(ch.matrix)
                    or getattr(ch, "_pdf2zh_preserved_code", False)
                    for ch in a + b
                )
            ):
                continue
            joined = left[:-1] + right if left.endswith("-") else left + " " + right
            phrase = (
                joined.split()[-1]
                if left.endswith("-")
                else " ".join(joined.split()[-2:])
            )
            if evidence is None:
                evidence = re.sub(r"(?<=[a-z])-\s*(?=[a-z])", "", " ".join(segments))
                evidence = " ".join(evidence.split()).casefold()
            if not re.search(r"\b" + re.escape(phrase) + r"\b", evidence):
                continue
            candidates[first] = joined
            candidates.pop(second, None)
            marker = f"{{v{first}}}"
            segments[pid] = (
                segments[pid][: match.start()] + marker + segments[pid][match.end() :]
            )
            delta = len(marker) - len(match[0])
            paragraphs[pid].break_offsets = [
                n + delta if n >= match.end() else n
                for n in paragraphs[pid].break_offsets
                if not match.start() < n < match.end()
            ]


def _collect_translatable_italic_runs(
    formula_runs: list[list[LTChar]],
    formula_paragraphs: list[int],
    paragraphs: list["Paragraph"],
    segments: list[str],
) -> dict[int, str]:
    candidates: dict[int, str] = {}
    for formula_id, (chars, paragraph_id) in enumerate(
        zip(formula_runs, formula_paragraphs, strict=True)
    ):
        if not 0 <= paragraph_id < len(paragraphs):
            continue
        affiliation = _standalone_italic_affiliation(
            chars, segments[paragraph_id], paragraphs[paragraph_id]
        )
        if affiliation is not None:
            candidates[formula_id] = affiliation
            continue
        text = _is_high_confidence_prose_italic(
            chars,
            paragraphs[paragraph_id].size,
        )
        if (
            text is not None
            and _SUBSECTION_ITALIC_LABEL_RE.fullmatch(text) is not None
            and paragraphs[paragraph_id].region_kind != "title"
        ):
            text = None
        forced_styled_prose = any(
            bool(getattr(char, _FORCED_STYLED_PROSE_ATTR, False)) for char in chars
        )
        if text is not None and (
            forced_styled_prose
            or _has_inline_prose_context(segments[paragraph_id], formula_id, text)
        ):
            candidates[formula_id] = text
    return candidates


def _restore_italic_affiliation_layout(
    segments, formulas, paragraphs, candidates, page_height
):
    """Recover body size and separate rows for numbered italic institutions.

    These blocks otherwise contain only small superscript digits in prose;
    the actual 9–10 point addresses live inside recovered italic runs.
    """
    for source, paragraph in zip(segments, paragraphs):
        if paragraph.page_id != 0 or paragraph.y0 < page_height * 0.5:
            continue
        matches = list(re.finditer(r"(\d{1,2})\s*\{v(\d+)\}\s*", source))
        if (
            len(matches) < 2
            or matches[0].start() != 0
            or "".join(match.group() for match in matches) != source
            or [int(match[1]) for match in matches] != list(range(1, len(matches) + 1))
        ):
            continue
        runs = []
        for match in matches:
            index = int(match[2])
            if index not in candidates or index >= len(formulas):
                break
            chars = formulas[index]
            if _standalone_italic_affiliation(chars, source, paragraph) is None:
                break
            runs.append(chars)
        if len(runs) != len(matches):
            continue
        size = float(np.median([char.size for run in runs for char in run]))
        baselines = [_char_baseline(run[0]) for run in runs]
        if any(
            not 0.8 * size <= a - b <= 2.2 * size
            for a, b in zip(baselines, baselines[1:])
        ):
            continue
        paragraph.size = size
        paragraph.y = runs[0][0].y0
        paragraph.x = paragraph.x0
        paragraph.brk = True
        paragraph.affiliation_parts = tuple(
            SegmentPart(ROLE_AFFILIATION, match.group().strip(), break_before=index > 0)
            for index, match in enumerate(matches)
        )


def _collect_reference_title_italic_runs(
    formula_runs: list[list[LTChar]],
    formula_paragraphs: list[int],
    paragraphs: list["Paragraph"],
    segments: list[str],
) -> dict[int, str]:
    """Recover italic book/report titles hidden behind formula placeholders.

    Bibliographies often italicize both work titles and journal metadata.  Only
    release a run when it immediately follows a complete numbered-reference
    author block.  Venue runs follow an already visible title and therefore do
    not satisfy that boundary.  Numeric/identifier-bearing runs remain protected.
    """

    candidates: dict[int, str] = {}
    formula_texts = ["".join(ch.get_text() for ch in run) for run in formula_runs]
    for formula_id, (chars, paragraph_id) in enumerate(
        zip(formula_runs, formula_paragraphs, strict=True)
    ):
        if not 0 <= paragraph_id < len(paragraphs):
            continue
        segment = segments[paragraph_id]
        marker = re.compile(rf"\{{\s*v\s*{formula_id}\s*\}}", re.IGNORECASE)
        match = marker.search(segment)
        if match is None or len(marker.findall(segment)) != 1:
            continue
        preceding_labels = find_reference_markers(
            segment[: match.start()], formula_texts
        )
        if not preceding_labels:
            continue
        entry_start = preceding_labels[-1].start
        entry_prefix = segment[entry_start : match.start()]
        # The same italic title may be split into multiple PDF font runs at a
        # source line break.  Previously accepted runs still belong to this title.
        author_prefix = _FORMULA_MARKER_RE.sub(
            lambda m: (
                "" if int(re.sub(r"\s+", "", m.group(1))) in candidates else m.group(0)
            ),
            entry_prefix,
        )
        year_before_title = re.search(r"\d[a-z]?\s*$", author_prefix)
        publisher_after_title = re.match(
            r"\s*\([^()\r\n]{1,100}:\s*"
            r"[^()\r\n]*(?:Wiley|Springer|Elsevier|Press|Publishers?|Publishing)"
            r"[^()\r\n]*\)",
            segment[match.end() :],
            re.IGNORECASE,
        )
        if not looks_like_reference_title_prefix(author_prefix) or (
            year_before_title and publisher_after_title is None
        ):
            continue
        visible = [char for char in chars if char.get_text()]
        if not visible or any(
            getattr(char, "_pdf2zh_layout_class", 0) == 0 for char in visible
        ):
            continue
        # A roman series/publisher parenthesis can share the final formula run
        # with an italic book title.  Expose it for boundary detection, while
        # the title extractor leaves that suffix verbatim.
        first_roman = next(
            (
                i
                for i, char in enumerate(visible)
                if not _is_prose_italic_font(char.fontname)
            ),
            len(visible),
        )
        # Some publishers use an opaque font name for the entire italic
        # book title. A complete publisher/year imprint after the only
        # run following a numbered byline corroborates its role. Never
        # expose an isolated variable, journal volume or conference name.
        if first_roman == 0 and all(
            re.fullmatch(r"AdvP[0-9A-Fa-f]{4,5}", _font_name(ch.fontname))
            for ch in visible
        ):
            # Include a wrapped title's immediate neighbours in the same
            # text face, without treating a separate venue as a title.
            preceding = re.search(r"(?:\{v\d+\}\s*){1,3}$", entry_prefix)
            start = entry_start + preceding.start() if preceding else match.start()
            imprint = re.match(
                r"(?P<runs>(?:\{v\d+\}\s*){1,4})"
                r"\((?:Wiley|Springer|Elsevier|[A-Z][A-Za-z ]+Press),\s*"
                r"(?:[A-Z][A-Za-z .'-]+,\s*){0,2}"
                r"(?:19|20)\d{2}(?:\)|\{v(?P<close>\d{1,6})\})(?:,\s*Vol\.\s*\d+)?\.",
                segment[start:],
            )
            adjacent = _formula_ids_in_text(imprint["runs"]) if imprint else ()
            if (
                imprint
                and formula_id in adjacent
                and all(
                    i < len(formula_runs)
                    and formula_paragraphs[i] == paragraph_id
                    and formula_runs[i]
                    and all(
                        _font_name(ch.fontname) == _font_name(visible[0].fontname)
                        for ch in formula_runs[i]
                    )
                    for i in adjacent
                )
                and (
                    imprint["close"] is None
                    or (
                        int(imprint["close"]) < len(formula_texts)
                        and formula_texts[int(imprint["close"])] == ")"
                    )
                )
                and sum(
                    len(
                        re.findall(
                            r"[A-Za-z]{3,}", _reconstruct_italic_run(formula_runs[i])
                        )
                    )
                    for i in adjacent
                )
                >= 3
            ):
                first_roman = len(visible)
        if first_roman < len(visible):
            suffix = _reconstruct_italic_run(visible[first_roman:]).lstrip()
            edition = re.fullmatch(r",\s*\d+(?:st|nd|rd|th)", suffix) and re.match(
                r"\s+ed\.", segment[match.end() :]
            )
            if first_roman == 0 or not (suffix.startswith("(") or edition):
                continue
        text = _reconstruct_italic_run(chars)
        # An italic author abbreviation is metadata, not the work's title.
        # Releasing it here makes the title extractor choose "et al" and leave
        # the actual title untranslated, particularly with tight/superscript labels.
        if re.fullmatch(r"et\s*al\.?", text.strip(), re.IGNORECASE):
            continue
        # The two words of an author suffix can be separate font runs,
        # especially across a line break. Keep both markers opaque here.
        if text.strip().casefold() == "et":
            second = re.match(r"\s*\{v(\d+)\}\.?,", segment[match.end() :])
            if (
                second
                and int(second[1]) < len(formula_texts)
                and re.fullmatch(r"al\.?", formula_texts[int(second[1])].strip(), re.I)
            ):
                continue
        if text.strip().rstrip(".").casefold() == "al":
            first = re.search(r"\{v(\d+)\}\s*$", segment[: match.start()])
            if (
                first
                and int(first[1]) < len(formula_texts)
                and (formula_texts[int(first[1])].strip().casefold() == "et")
            ):
                continue
        # A title-cased work title may itself resemble a list of names.
        # A following italic venue and complete volume/page/year fields
        # take precedence over the heuristic author prefix.
        rest = segment[match.end() :]
        fields = re.match(r"\.?\s+\d{1,4},\s*\d+(?:[–-]\d+)?\s*\(\d{4}\)", rest)
        if fields and CodexTranslator._reference_complete_metadata_tail_is_safe(
            text + fields[0]
        ):
            continue
        words = re.findall(r"[^\W\d_]+", text, flags=re.UNICODE)
        volume_subtitle = re.match(r"Volume\s+\d+\s*:\s*[A-Za-z]", text)
        if (
            not words
            or len(text) > 240
            or (
                not volume_subtitle
                and re.search(
                    r"\b(?:doi|isbn|issn|arxiv|vol(?:ume)?|pages?)\b|"
                    r"(?:19|20)\d{2}|10\.\d{4,9}/",
                    text,
                    re.IGNORECASE,
                )
            )
        ):
            continue
        if any(
            _is_non_horizontal_text_matrix(
                getattr(char, "_pdf2zh_source_text_state", None).matrix
                if getattr(char, "_pdf2zh_source_text_state", None) is not None
                else char.matrix
            )
            for char in visible
        ):
            continue
        sizes = [float(char.size) for char in visible]
        paragraph_size = float(paragraphs[paragraph_id].size)
        if (
            min(sizes) <= 0
            or max(sizes) / min(sizes) > 1.08
            or paragraph_size <= 0
            or not 0.88 <= float(np.median(sizes)) / paragraph_size <= 1.12
        ):
            continue
        candidates[formula_id] = text
    return candidates


def _formula_ids_in_text(text: str) -> tuple[int, ...]:
    ids: list[int] = []
    for match in _FORMULA_MARKER_RE.finditer(text):
        try:
            ids.append(int(re.sub(r"\s+", "", match.group(1))))
        except ValueError:
            continue
    return tuple(ids)


def _safe_formula_unicode_char(value: str) -> bool:
    if not value or "\r" in value or "\n" in value or "\ufffd" in value:
        return False
    for char in value:
        category = unicodedata.category(char)
        if category.startswith("C") or category in {"Zl", "Zp"}:
            return False
    return True


def _decode_formula_glyph(char: LTChar) -> str | None:
    """Return a glyph only when the PDF font's Unicode map is fully trustworthy."""
    try:
        decoded = char.font.to_unichr(char.cid)
    except (PDFUnicodeNotDefined, KeyError, TypeError, ValueError):
        return None
    visible = char.get_text()
    font_name = _font_name(
        getattr(char, "fontname", getattr(char.font, "fontname", ""))
    )
    if (
        re.search(r"AdvPSMP\d+", font_name)
        and isinstance(decoded, str)
        and re.search(r"[A-Za-z]", decoded)
    ):
        # Legacy publisher math-pi fonts can label visual >=/Delta glyphs as
        # ASCII P/D in both maps. Keep the original CID for rendering, but do
        # not tell the model that the symbol is a Latin variable.
        return None
    if (
        not isinstance(decoded, str)
        or decoded != visible
        or re.search(r"\(cid\s*:", decoded, re.IGNORECASE)
        or not _safe_formula_unicode_char(decoded)
    ):
        return None
    # A few physics PDFs map a visual ASCII tilde to the spacing modifier U+02DC.
    return "~" if decoded == "\u02dc" else decoded


def _escape_formula_context_glyph(value: str) -> str:
    return value.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def _serialize_safe_inline_formula(
    formula_id: int,
    chars: list[LTChar],
    lines: list[LTLine],
    paragraph_id: int,
    paragraphs: list["Paragraph"],
    segments: list[str],
    italic_candidates: dict[int, str] | None = None,
) -> str | None:
    """Build a read-only semantic mirror for a high-confidence inline formula.

    This string is model context only.  Rendering continues to use the original
    PDF CID/font objects stored on each ``LTChar``.
    """
    if (
        formula_id in (italic_candidates or {})
        or any(getattr(c, "_pdf2zh_inline_stencils", None) for c in chars)
        or lines
        or not 0 <= paragraph_id < len(paragraphs)
        or not 0 <= paragraph_id < len(segments)
        or not 1 <= len(chars) <= _MAX_READONLY_FORMULA_GLYPHS
    ):
        return None

    segment = segments[paragraph_id]
    if _formula_ids_in_text(segment).count(formula_id) != 1:
        return None
    prose = _FORMULA_MARKER_RE.sub(" ", segment)
    # A one-word instrument heading may have its whole unit in a separate
    # math font. The unit disambiguates the label even without prose context.
    measurement_header = (
        getattr(paragraphs[paragraph_id], "region_kind", "") == "table_cell"
        and re.fullmatch(r"\s*[A-Za-z]{3,25}\s*\(\s*", prose)
        and re.fullmatch(
            r"[pnμµumckMG]?(?:s|Hz|V|A|W|m|K|J|Ω|Pa)\)",
            "".join(ch.get_text() for ch in chars),
        )
    )
    if len(re.findall(r"[A-Za-z]{2,}", prose)) < 2 and not measurement_header:
        return None

    paragraph_size = float(paragraphs[paragraph_id].size)
    if paragraph_size <= 0:
        return None
    visible_chars = [char for char in chars if char.get_text()]
    if not visible_chars:
        return None

    decoded_glyphs: list[str] = []
    for char in visible_chars:
        if getattr(char, "_pdf2zh_layout_class", 0) == 0:
            return None
        state = getattr(char, "_pdf2zh_source_text_state", None)
        matrix = state.matrix if state is not None else char.matrix
        if _is_non_horizontal_text_matrix(matrix):
            return None
        decoded = _decode_formula_glyph(char)
        if decoded is None:
            return None
        decoded_glyphs.append(decoded)

    sizes = [float(char.size) for char in visible_chars]
    if min(sizes) < 0.55 * paragraph_size or max(sizes) > 1.25 * paragraph_size:
        return None
    x0 = min(float(char.x0) for char in visible_chars)
    x1 = max(float(char.x1) for char in visible_chars)
    y0 = min(float(char.y0) for char in visible_chars)
    y1 = max(float(char.y1) for char in visible_chars)
    if x1 - x0 > 12.0 * paragraph_size or y1 - y0 > 1.8 * paragraph_size:
        return None
    baselines = [_char_baseline(char) for char in visible_chars]
    if max(baselines) - min(baselines) > 0.75 * paragraph_size:
        return None

    main_baselines = [
        baseline
        for char, baseline in zip(visible_chars, baselines, strict=True)
        if float(char.size) >= 0.90 * paragraph_size
    ]
    main_baseline = float(np.median(main_baselines or baselines))

    pieces: list[str] = []
    script_kind: str | None = None
    script_pieces: list[str] = []
    previous: LTChar | None = None

    def flush_script() -> None:
        nonlocal script_kind, script_pieces
        if script_kind is not None and script_pieces:
            marker = "^" if script_kind == "sup" else "_"
            pieces.append(f"{marker}{{{''.join(script_pieces)}}}")
        script_kind = None
        script_pieces = []

    for char, glyph, baseline in zip(
        visible_chars,
        decoded_glyphs,
        baselines,
        strict=True,
    ):
        if glyph.isspace():
            flush_script()
            if pieces and pieces[-1] != " ":
                pieces.append(" ")
            previous = char
            continue
        kind: str | None = None
        if float(char.size) <= 0.82 * paragraph_size:
            offset = baseline - main_baseline
            if offset > 0.12 * paragraph_size:
                kind = "sup"
            elif offset < -0.12 * paragraph_size:
                kind = "sub"
        escaped = _escape_formula_context_glyph(glyph)
        if kind is not None:
            if script_kind != kind:
                flush_script()
                script_kind = kind
            script_pieces.append(escaped)
        else:
            flush_script()
            if previous is not None:
                gap = float(char.x0) - float(previous.x1)
                if gap > 0.25 * paragraph_size and pieces and pieces[-1] != " ":
                    pieces.append(" ")
            pieces.append(escaped)
        previous = char
    flush_script()

    serialized = re.sub(r"\s+", " ", "".join(pieces)).strip()
    if (
        not serialized
        or len(serialized) > _MAX_READONLY_FORMULA_CODEPOINTS
        or not any(char.isalpha() or char.isdigit() for char in serialized)
        or not _safe_formula_unicode_char(serialized)
    ):
        return None
    return unicodedata.normalize("NFC", serialized)


def _collect_readonly_formula_contexts(
    formula_runs: list[list[LTChar]],
    formula_lines: list[list[LTLine]],
    formula_paragraphs: list[int],
    paragraphs: list["Paragraph"],
    segments: list[str],
    italic_candidates: dict[int, str] | None = None,
) -> dict[int, str]:
    contexts: dict[int, str] = {}
    for formula_id, (chars, lines, paragraph_id) in enumerate(
        zip(formula_runs, formula_lines, formula_paragraphs, strict=True)
    ):
        serialized = _serialize_safe_inline_formula(
            formula_id,
            chars,
            lines,
            paragraph_id,
            paragraphs,
            segments,
            italic_candidates,
        )
        if serialized is not None and not _looks_like_latin_identifier_fragment(
            formula_id,
            serialized,
            segments[paragraph_id],
        ):
            contexts[formula_id] = serialized
    return contexts


def _looks_like_latin_identifier_fragment(
    formula_id: int,
    serialized: str,
    segment: str,
) -> bool:
    """Reject conservative ASCII identifiers misdetected as formulas.

    A short run such as ``PY`` is ambiguous on its own and can be a genuine
    mathematical identifier.  It is treated as prose only when its placeholder
    is directly joined, without whitespace, to a neighbouring multi-letter
    Latin identifier in the source paragraph (for example ``{v0}EPR``).  The
    layout extractor may also group the complete product/library name into one
    run, as with ``PYEPR``.  An independent 3--12 character all-uppercase ASCII
    alphanumeric identifier is therefore omitted from the semantic formula
    mirror as well.  It must contain a letter, so a page or equation number does
    not take this path.

    The original placeholder remains in the translation stream, so rendering still
    reuses the source PDF glyphs; only the read-only semantic formula mirror is
    omitted.
    """
    if (
        3 <= len(serialized) <= 12
        and serialized.isascii()
        and serialized.isalnum()
        and serialized.upper() == serialized
        and any(char.isalpha() for char in serialized)
    ):
        return True
    if re.fullmatch(r"[A-Za-z]{1,4}", serialized) is None:
        return False
    marker = re.compile(rf"\{{v\s*{formula_id}\s*\}}")
    for match in marker.finditer(segment):
        left = segment[: match.start()]
        right = segment[match.end() :]
        if re.search(r"[A-Za-z]{2,}$", left) or re.match(r"^[A-Za-z]{2,}", right):
            return True
    return False


def _formula_context_for_text(
    text: str,
    contexts_by_id: dict[int, str] | None,
) -> dict[str, str]:
    """Select only mappings for exact placeholders present in one model item."""
    if not contexts_by_id:
        return {}
    selected: dict[str, str] = {}
    for match in _FORMULA_MARKER_RE.finditer(text):
        try:
            formula_id = int(re.sub(r"\s+", "", match.group(1)))
        except ValueError:
            continue
        value = contexts_by_id.get(formula_id)
        if value is not None:
            selected[match.group(0)] = value
    return selected


def _tag_translatable_italic_formulas(
    text: str,
    candidates: dict[int, str],
) -> tuple[str, tuple[int, ...]]:
    if not candidates or ITALIC_TAG_PREFIX in text:
        return text, ()
    used: list[int] = []

    def replace(match: re.Match[str]) -> str:
        try:
            formula_id = int(re.sub(r"\s+", "", match.group(1)))
        except ValueError:
            return match.group(0)
        phrase = candidates.get(formula_id)
        if phrase is None:
            return match.group(0)
        used.append(formula_id)
        return (
            f"[[PDF2ZH_ITALIC_{formula_id}_BEGIN]]"
            f"{phrase}"
            f"[[PDF2ZH_ITALIC_{formula_id}_END]]"
        )

    return _FORMULA_MARKER_RE.sub(replace, text), tuple(used)


def _join_reference_title_styles(text: str) -> str:
    block = r"\[\[PDF2ZH_ITALIC_\d+_BEGIN\]\].*?\[\[PDF2ZH_ITALIC_\d+_END\]\]"
    # A Roman edition suffix may share the final italic PDF run. Return
    # it to the metadata outside the translatable style boundaries.
    text = re.sub(
        r"(,\s*\d+(?:st|nd|rd|th))(\[\[PDF2ZH_ITALIC_\d+_END\]\])(?=\s+ed\.)",
        r"\2\1",
        text,
    )
    text = re.sub(
        r"(\[\[PDF2ZH_ITALIC_\d+_END\]\]),\s*(\[\[PDF2ZH_ITALIC_\d+_BEGIN\]\])"
        r"(?=Volume\s+\d+\s*:\s*[A-Za-z])",
        r",\1\2",
        text,
    )

    def join(match: re.Match[str]) -> str:
        value = match.group(0)
        formula_id = re.search(r"ITALIC_(\d+)_BEGIN", value).group(1)
        value = re.sub(
            r"(?<=[a-z])-\[\[PDF2ZH_ITALIC_\d+_END\]\]\s*"
            r"\[\[PDF2ZH_ITALIC_\d+_BEGIN\]\](?=[a-z])",
            "",
            value,
        )
        content = re.sub(
            r"\[\[PDF2ZH_ITALIC_\d+_END\]\]\s*\[\[PDF2ZH_ITALIC_\d+_BEGIN\]\]",
            " ",
            value,
        )
        return re.sub(
            r"\[\[PDF2ZH_ITALIC_\d+_END\]\]$",
            f"[[PDF2ZH_ITALIC_{formula_id}_END]]",
            content,
        )

    return re.sub(rf"{block}(?:\s*{block})+", join, text)


def _gen_target_text_op(
    font: str,
    size: float,
    x: float,
    y: float,
    rtxt: str,
    italic: bool = False,
) -> str:
    matrix = f"1 0 {ITALIC_SHEAR:f} 1" if italic else "1 0 0 1"
    return f"/{font} {size:f} Tf {matrix} " f"{x:f} {y:f} Tm [<{rtxt}>] TJ "


def _reference_byline_rules(candidates, sources, targets, text_chars):
    """Locate a drawn author-repeat dash touching the source comma.

    The same comma in the translated entry is the anchor. Require a
    numbered label and a quoted title on both sides of the translation,
    so ordinary rules or dashes in prose cannot attach to a citation.
    """
    if not candidates:
        return
    seen = set()
    for owner, source in enumerate(sources):
        for label in re.finditer(r'(\[\d{1,3}\])\s*,\s*[“"]', source):
            part = re.compile(re.escape(label[1]) + r'\s*(,)\s*[“"]')
            hits = list(part.finditer(targets[owner]))
            if len(hits) != 1 or len(part.findall(source)) != 1:
                continue
            chars = [ch for ch in text_chars[owner] if ch.get_text().strip()]
            for index, ch in enumerate(chars):
                if (
                    ch.get_text() != ","
                    or index < len(label[1])
                    or index + 1 >= len(chars)
                ):
                    continue
                prefix = chars[index - len(label[1]) : index]
                if "".join(c.get_text() for c in prefix) != label[1] or chars[
                    index + 1
                ].get_text() not in {'"', "“"}:
                    continue
                em = ch.size
                base = _char_baseline(ch)
                if em <= 0 or any(
                    abs(_char_baseline(c) - base) > 0.14 * em
                    or _is_non_horizontal_text_matrix(c.matrix)
                    for c in prefix + [ch, chars[index + 1]]
                ):
                    continue
                matches = [
                    (marker, (left, bottom, right, top))
                    for marker, (left, bottom, right, top) in candidates
                    if marker not in seen
                    and 1.2 * em <= right - left <= 4 * em
                    and 0 < top - bottom < 0.12 * em
                    and abs(ch.x0 - right) < 0.1 * em
                    and 0 <= left - prefix[-1].x1 < 1.6 * em
                    and 0.14 * em < (top + bottom) / 2 - base < 0.52 * em
                ]
                if len(matches) != 1:
                    continue
                marker, (left, bottom, right, top) = matches[0]
                center = (bottom + top) / 2
                rule = LTLine(top - bottom, (left, center), (right, center))
                rule._pdf2zh_fraction_marker = marker
                seen.add(marker)
                yield owner, hits[0].start(1), ch, rule
                break


def _attach_stacked_formula_rules(candidates, formulas, lines, owners, paragraphs):
    """Bind a short filled rule to a single complete reflowable formula.

    Fractions can have a ket or a subscripted name above a radical or
    another name. Once all the original glyphs occupy one inline run, the
    width and centered baselines of that run identify the bar. Never move
    a line between two different runs or underneath a text-only baseline.
    """
    if not candidates:
        return
    used = {
        getattr(line, "_pdf2zh_fraction_marker", None)
        for group in lines
        for line in group
    }
    for marker, (left, bottom, right, top) in candidates:
        if marker in used:
            continue
        center = (top + bottom) / 2
        width = right - left
        matches = []
        for i, run in enumerate(formulas):
            if (
                len(run) < 2
                or not 0 <= owners[i] < len(paragraphs)
                or paragraphs[owners[i]].region_kind
                not in {"plain text", "figure_caption", "table_caption", "footnote"}
            ):
                continue
            # Older PRL pages draw the Lucida root and its horizontal
            # roof in different passes. The radical's raised origin and
            # its right advance must coincide with the left end of the
            # roof. The far end must align with a radicand in this run.
            if any(
                _font_name(root.fontname).startswith("LucidaMath-Extension")
                and root.get_text() in {"p", "√"}
                and abs(root.x1 - left) < 0.12 * root.size
                and abs(_char_baseline(root) - center) < 0.1 * root.size
                and 0.30 * root.size < width < 7 * root.size
                and 0 < top - bottom < 0.095 * root.size
                and any(
                    abs(letter.x1 - right) < 0.22 * root.size
                    and 0.43 * root.size
                    < center - _char_baseline(letter)
                    < 1.36 * root.size
                    for letter in run
                )
                for root in run
            ):
                matches.append(i)
                continue
            near = [
                ch
                for ch in run
                if left <= (ch.x0 + ch.x1) / 2 <= right
                and -1.8 * ch.size <= _char_baseline(ch) - center <= 0.9 * ch.size
                and ch.get_text().strip()
            ]
            if len(near) < 2 or any(
                _is_non_horizontal_text_matrix(ch.matrix) for ch in near
            ):
                continue
            em = max(ch.size for ch in near)
            if not 0.45 * em <= width <= 6.5 * em or not 0 < top - bottom <= 0.12 * em:
                continue
            above = [ch for ch in near if _char_baseline(ch) > center + 0.05 * em]
            below = [ch for ch in near if _char_baseline(ch) < center - 0.05 * em]
            if (
                not above
                or not below
                or len(above) + len(below) != len(near)
                or max(_char_baseline(ch) for ch in above)
                - min(_char_baseline(ch) for ch in below)
                < 0.75 * em
            ):
                continue
            if not all(
                any(
                    _MATH_FONT_RE.search(_font_name(ch.fontname))
                    or re.fullmatch(r"AdvP[0-9A-Fa-f]{4,6}", _font_name(ch.fontname))
                    or ch.get_text().isdigit()
                    for ch in row
                )
                for row in (above, below)
            ):
                continue
            spans = [
                (min(ch.x0 for ch in row), max(ch.x1 for ch in row))
                for row in (above, below)
            ]
            if any(
                a < left - 0.1 * em
                or z > right + 0.1 * em
                or abs((a + z) - (left + right)) > 0.29 * em
                for a, z in spans
            ):
                continue
            if max(z - a for a, z in spans) < 0.84 * width:
                continue
            matches.append(i)
        if len(matches) == 1:
            idx = matches[0]
            rule = LTLine(top - bottom, (left, center), (right, center))
            rule._pdf2zh_fraction_marker = marker
            rule._pdf2zh_fraction_ink = _source_fill_color_op(formulas[idx][0])
            lines[idx].append(rule)
            used.add(marker)


def _inline_fraction_fills(rules, geometry_groups):
    """Find centered stacked fractions drawn with a filled rectangle.

    A normal underline has no second baseline, and a table rule can span
    several cells. Require one narrow centered numeric numerator and a
    second centered math run, both in the same prose region.
    """
    for marker, (left, bottom, right, top) in rules:
        midpoint = (left + right) / 2
        center = (bottom + top) / 2
        width = right - left
        for group in geometry_groups.values():
            nearby = [
                c
                for c in group
                if left - 0.25 <= (c.x0 + c.x1) / 2 <= right + 0.25
                and -1.65 * c.size < c.y0 - center < 0.95 * c.size
                and c.get_text().strip()
            ]
            if not 2 <= len(nearby) <= 12:
                continue
            above = [c for c in nearby if c.y0 > center]
            below = [c for c in nearby if c.y0 < center - 0.34 * c.size]
            if (
                not above
                or not below
                or len(above) + len(below) != len(nearby)
                or not all(c.get_text().isdigit() for c in above)
                or not all(
                    c.get_text().isalnum() or c.get_text() in "+−-" for c in below
                )
                or not any(
                    c.get_text().isdigit()
                    or _MATH_FONT_RE.search(_font_name(c.fontname))
                    or _is_prose_italic_font(c.fontname)
                    for c in below
                )
            ):
                continue
            em = max(c.size for c in nearby)
            if not (0.4 * em <= width <= 4 * em and top - bottom <= 0.12 * em):
                continue
            spans = [
                (min(c.x0 for c in run), max(c.x1 for c in run))
                for run in (above, below)
            ]
            if (
                any(
                    x0 < left - 0.12 * em
                    or x1 > right + 0.12 * em
                    or abs((x0 + x1) / 2 - midpoint) > 0.18 * em
                    for x0, x1 in spans
                )
                or max(x1 - x0 for x0, x1 in spans) < 0.63 * width
                or min(c.y0 for c in above) - max(c.y0 for c in below) < 0.85 * em
            ):
                continue
            rule = LTLine(top - bottom, (left, center), (right, center))
            rule._pdf2zh_fraction_marker = marker
            yield {object_id(c) for c in nearby}, rule
            break


def _release_publisher_connectors(texts, formulas, owners, paragraphs):
    """A single italic connector can share a face with opaque variables."""
    for i, (run, owner) in enumerate(zip(formulas, owners)):
        if not run or not 0 <= owner < len(texts):
            continue
        paragraph = paragraphs[owner]
        if paragraph.region_kind not in {
            "plain text",
            "figure_caption",
            "table_caption",
        }:
            continue
        source = texts[owner]
        marker = f"{{v{i}}}"
        if (
            source.count(marker) != 1
            or not re.fullmatch(r"AdvP[0-9A-Fa-f]{4,6}", _font_name(run[0].fontname))
            or not all(
                c.fontname == run[0].fontname
                and 0.9 * paragraph.size <= c.size <= 1.1 * paragraph.size
                and abs(_char_baseline(c) - _char_baseline(run[0])) < 0.15 * c.size
                and not _is_non_horizontal_text_matrix(c.matrix)
                for c in run
            )
        ):
            continue
        value = _reconstruct_italic_run(run).strip()
        before, _, after = source.partition(marker)
        if (
            re.fullmatch(
                r"vs\.?|did|does|was|were|(?:[a-z]{5,20} ){0,2}[a-z]{5,22}", value
            )
            and not any(w in _MATH_WORDS for w in value.split())
            and len(re.findall(r"\b[a-z]{3,}\b", source)) >= 5
            and re.search(r"[a-zA-Z]\s+$", before)
            and re.match(r"(?:[.,;:]\s|\s+[A-Za-z])", after)
        ):
            texts[owner] = before + value + after


def _release_inflected_symbols(texts, formulas, owners, paragraphs):
    """Expose Russian case endings and conjunctions attached to Latin symbols."""
    for index, (body, owner) in enumerate(zip(formulas, owners)):
        marker = f"{{v{index}}}"
        if (
            not (0 <= owner < len(texts))
            or paragraphs[owner].region_kind != "plain text"
        ):
            continue
        source = texts[owner]
        if source.count(marker) != 1 or not re.search(r"[а-яё]{4,}", source):
            continue
        value = "".join(ch.get_text() for ch in body).strip()
        before, _, after = source.partition(marker)
        if re.fullmatch(r"[ijkmn]-(?:го|му|м|й|ом)", value) and re.match(
            r"\s+(?:цикл|шаг|итераци|уровн|элемент|измерени|порядк|состоян)", after
        ):
            texts[owner] = before + value + after
        elif (pair := re.fullmatch(r"([A-Z])-\s*и\s*([A-Z])-", value)) and re.match(
            r"[а-яё]{3,}", after
        ):
            texts[owner] = before + pair[1] + "- и " + pair[2] + "-" + after


def _missing_script_digit(character, primary, fallback, extended=None):
    """Return a shifted glyph only if all selected fonts lack the script form."""
    if character not in "₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹ₓ":
        return None
    code = ord(character)
    if any(
        face is not None and face.has_glyph(code)
        for face in (primary, fallback, extended)
    ):
        return None
    return (
        "x" if character == "ₓ" else str(unicodedata.digit(character)),
        0.7,
        -0.18 if 0x2080 <= code <= 0x2089 or character == "ₓ" else 0.35,
    )


def _should_pre_wrap_line_break_unit(
    unit: LineBreakUnit,
    *,
    current_x: float,
    unit_extent: float,
    right_limit: float,
    line_capacity: float,
) -> bool:
    """Return whether an atomic unit should move off a non-empty line.

    An over-wide paired unit cannot fit on any line, but leaving its opening
    punctuation in the small remainder of the current line violates Chinese
    line-ending rules.  Move that unit to a fresh line first, then let the
    renderer's ordinary character fallback split its contents there.  Other
    over-wide non-splittable units (notably formulas) retain their existing
    placement behaviour.
    """
    if current_x + unit_extent <= right_limit:
        return False
    first_visible = next(
        (atom for atom in unit.atoms if not atom.zero_width),
        None,
    )
    starts_with_opening_punctuation = (
        first_visible is not None
        and first_visible.kind == "char"
        and first_visible.text in CJK_PROHIBITED_LINE_END
    )
    return (
        unit_extent <= line_capacity
        or unit.fallback_splittable
        or starts_with_opening_punctuation
    )


def _is_cjk_ideograph(character: str) -> bool:
    return bool(character) and (
        "\u3400" <= character <= "\u4dbf"
        or "\u4e00" <= character <= "\u9fff"
        or "\uf900" <= character <= "\ufaff"
    )


def _centered_paper_title(chars, size, page_width):
    """Require two or more centered baselines with different source widths."""
    if size < 12 or page_width <= 0 or len(chars) < 15:
        return False
    rows = []
    for ch in sorted(chars, key=lambda item: -_char_baseline(item)):
        if not ch.get_text().strip():
            continue
        if not 0.9 * size <= ch.size <= 1.1 * size or _is_non_horizontal_text_matrix(
            ch.matrix
        ):
            return False
        if (
            not rows
            or abs(_char_baseline(rows[-1][0]) - _char_baseline(ch)) > 0.16 * size
        ):
            rows.append([])
        rows[-1].append(ch)
    if not 2 <= len(rows) <= 4:
        return False
    bounds = [(min(c.x0 for c in row), max(c.x1 for c in row)) for row in rows]
    centers = [(left + right) / 2 for left, right in bounds]
    return (
        max(centers) - min(centers) < 0.45 * size
        and abs(centers[0] - page_width / 2) < 0.065 * page_width
        and max(r - l for l, r in bounds) >= 0.5 * page_width
        and max(l for l, r in bounds) - min(l for l, r in bounds) > size
    )


def _rebalance_cjk_title_orphan(
    text: str,
    *,
    line_capacity: float,
    character_advance: Callable[[str], float],
    minimum_last_line: int = 4,
) -> str:
    """Move a short CJK suffix to avoid a one/two-character title line.

    This is deliberately limited to unmarked text; formula/style tokens and
    explicit author-supplied newlines retain their exact physical ownership.
    The caller applies it only to detector-confirmed title regions.
    """

    if (
        line_capacity <= 0
        or minimum_last_line < 2
        or "\n" in text
        or "\r" in text
        or _FORMULA_MARKER_RE.search(text)
        or ITALIC_TAG_PREFIX in text
        or FLOW_TOKEN_PREFIX in text
    ):
        return text

    lines: list[tuple[int, int, float]] = []
    line_start = 0
    line_width = 0.0
    for index, character in enumerate(text):
        advance = max(0.0, float(character_advance(character)))
        if index > line_start and line_width + advance > line_capacity:
            lines.append((line_start, index, line_width))
            line_start = index
            line_width = 0.0
        line_width += advance
    lines.append((line_start, len(text), line_width))
    if len(lines) < 2:
        return text

    previous_start, previous_end, _ = lines[-2]
    last_start, last_end, last_width = lines[-1]
    last_count = sum(
        _is_cjk_ideograph(character) for character in text[last_start:last_end]
    )
    if not 0 < last_count < minimum_last_line:
        return text

    move_start = previous_end
    moved = 0
    new_last_width = last_width
    while move_start > previous_start and last_count + moved < minimum_last_line:
        character = text[move_start - 1]
        if not _is_cjk_ideograph(character):
            break
        advance = max(0.0, float(character_advance(character)))
        if new_last_width + advance > line_capacity:
            break
        move_start -= 1
        moved += 1
        new_last_width += advance

    previous_remaining = sum(
        _is_cjk_ideograph(character) for character in text[previous_start:move_start]
    )
    if last_count + moved < minimum_last_line or previous_remaining < minimum_last_line:
        return text
    return text[:move_start].rstrip() + "\n" + text[move_start:].lstrip()


_SUSPENDED_HYPHEN_CONTINUATION_INITIALS = frozenset("aot")


def _should_insert_reconstructed_line_space(
    preceding_text: str,
    next_character: str,
    preceding_formula_text: str = "",
) -> bool:
    """Decide whether a PDF line wrap needs a reconstructed prose space.

    A line-final ASCII hyphen is already the separator between two extracted
    Latin fragments, so inserting another space creates artifacts such as
    ``Cali- fornia`` and ``NbTi- NbTi``.  Keep the space for the conventional
    suspended-compound continuations ``and``, ``or``, and ``to`` (identified by
    their first character); this fails closed rather than collapsing those
    legitimate constructions.  Same-line hyphens never pass through this
    helper.
    """

    fragment = re.search(r"[A-Za-z][A-Za-z0-9]{1,31}-$", preceding_text)
    if fragment is None and re.search(r"\{v\d+\}\s*$", preceding_text):
        fragment = re.search(
            r"[A-Za-z][A-Za-z0-9]{1,31}-$",
            preceding_formula_text,
        )
    if fragment is None or re.fullmatch(r"[A-Za-z0-9]", next_character) is None:
        return True
    if next_character.islower() and next_character in (
        _SUSPENDED_HYPHEN_CONTINUATION_INITIALS
    ):
        return True
    return False


@dataclass(frozen=True, slots=True)
class TargetVerticalFit:
    line_height: float
    render_scale: float
    contained: bool


_MIN_COMPACT_LINE_HEIGHT = 1.15


def _expand_subsection_title_bounds(segments, paragraphs, page_width):
    """Use the following text column's empty width for a short section title."""
    for i, (text, heading) in enumerate(zip(segments, paragraphs)):
        separate_number = (
            i > 0
            and heading.region_kind == "title"
            and paragraphs[i - 1].region_kind == "title"
            and re.fullmatch(r"(?:\{v\d+\}|\d+\.)", segments[i - 1])
            and re.fullmatch(r"[A-Z][a-zA-Z-]+(?: [a-zA-Z-]+){1,6}", text.strip())
            and abs(paragraphs[i - 1].y0 - heading.y0) < 0.12 * heading.size
            and 0 < heading.x0 - paragraphs[i - 1].x1 < 1.8 * heading.size
            and 0 < paragraphs[i - 1].x1 - paragraphs[i - 1].x0 < 2 * heading.size
        )
        if (
            heading.region_kind != "title"
            or not separate_number
            and _SUBSECTION_ITALIC_LABEL_RE.fullmatch(text.strip()) is None
        ):
            continue
        em = heading.size
        anchor = paragraphs[i - 1].x0 if separate_number else heading.x0
        candidates = [
            p
            for p in paragraphs
            if p is not heading
            and p.region_kind == "plain text"
            and abs(p.x0 - anchor) <= em
            and -0.2 * em <= heading.y0 - p.y1 <= 4 * em
            and heading.x1 <= p.x1
            and p.x1 - p.x0 < page_width * 0.58
        ]
        if candidates and not any(
            p is not heading
            and p.x0 >= heading.x1
            and p.y0 < heading.y1
            and p.y1 > heading.y0
            and p.x0 < max(c.x1 for c in candidates)
            for p in paragraphs
        ):
            following = min(candidates, key=lambda p: abs(heading.y0 - p.y1))
            heading.x1 = following.x1


def _inline_script_offsets(ops, *, count, size, leading, height, scale):
    """Give deep limits and stacked fractions their own interline clearance.

    The limit of a sum may sit a full em below its baseline, much further
    than an ordinary subscript. Move the next row, never a single glyph
    within the formula. Keep the whole paragraph inside its source box.
    """
    step = size * leading
    gaps = [step] * count
    if count > 1 and height > 0 and size > 0:
        bars = {}
        for op in ops:
            if (
                op["type"] == OpType.LINE
                and 0 < op["linewidth"] <= 0.16 * size
                and abs(op["ylen"]) <= 0.02 * size
                and abs(op["xlen"]) >= 0.3 * size
                and abs(op["dy"]) < 0.7 * size
            ):
                left, right = sorted((op["x"], op["x"] + op["xlen"]))
                bars.setdefault(op["lidx"], []).append((left, right))
        above = [0.92 * size] * count
        below = [0.23 * size] * count
        for op in ops:
            index = op.get("lidx", 0)
            if op["type"] != OpType.TEXT or not 0 <= index < count:
                continue
            if (
                0.35 * size <= op["size"] < 0.92 * size
                and -1.8 * size < op["dy"] < -0.55 * size
            ):
                below[index] = max(below[index], -op["dy"] + 0.23 * op["size"])
            if (
                0.4 * size < abs(op["dy"]) < 1.8 * size
                and 0.45 * size <= op["size"] <= 1.1 * size
                and any(
                    left - 0.15 * size <= op["x"] <= right + 0.1 * size
                    for left, right in bars.get(index, ())
                )
            ):
                above[index] = max(above[index], op["dy"] + 0.95 * op["size"])
                below[index] = max(below[index], -op["dy"] + 0.27 * op["size"])
        for i in range(count - 1):
            if below[i] > 0.23 * size or above[i + 1] > 0.92 * size:
                gaps[i] = max(gaps[i], below[i] + above[i + 1])
    if not any(gap > step for gap in gaps):
        return None, scale
    offsets = [0.0]
    for gap in gaps[:-1]:
        offsets.append(offsets[-1] + gap)
    return offsets, min(scale, height / sum(gaps))


def _compact_reference_size(widths, *, size, width, height, default_line_height):
    """Fit short references by wrapping before applying uniform scaling.

    A final page number on a third line can force a two-line reference to
    64% size, leaving much of each line empty. Only reflow when a modest
    reduction saves a line and increases the final rendered font size.
    Widths are for the existing non-breaking units at the original size.
    """
    if not (size > 0 and width > 0 and 1.6 * size <= height <= 4.8 * size):
        return size
    if not widths or max(widths) > width:
        return size

    def fit(scale):
        count, x = 1, 0
        for advance in widths:
            if x and x + advance * scale > width:
                count += 1
                x = 0
            x += advance * scale
        layout = _fit_target_vertical_layout(
            line_count=count,
            font_size=size * scale,
            available_height=height,
            default_line_height=default_line_height,
        )
        return count, scale * layout.render_scale

    lines, original = fit(1)
    if original >= 0.82:
        return size
    for percent in range(99, 79, -1):
        scale = percent / 100
        count, rendered = fit(scale)
        if count < lines and rendered >= original + 0.04:
            return size * scale
    return size


def _fit_target_vertical_layout(
    *,
    line_count: int,
    font_size: float,
    available_height: float,
    default_line_height: float,
) -> TargetVerticalFit:
    """Choose readable leading, then uniformly shrink an overfull paragraph.

    CJK glyphs occupy nearly a full em. Leading below 1.15 makes dense lines
    touch or overlap, especially beside inline superscripts. Keep readable
    leading and uniformly scale the movable
    text/formula geometry so it remains inside the source paragraph box.
    """
    if (
        line_count <= 0
        or font_size <= 0
        or available_height <= 0
        or default_line_height <= 0
    ):
        return TargetVerticalFit(default_line_height, 1.0, False)

    line_height = default_line_height
    minimum_line_height = min(
        default_line_height, _MIN_COMPACT_LINE_HEIGHT if line_count > 1 else 0.95
    )
    while (
        line_count * font_size * line_height > available_height
        and line_height > minimum_line_height
    ):
        line_height = max(
            minimum_line_height,
            round(line_height - 0.05, 10),
        )

    occupied_height = line_count * font_size * line_height
    render_scale = min(1.0, available_height / occupied_height)
    return TargetVerticalFit(line_height, render_scale, True)


@dataclass(frozen=True)
class OriginalTextState:
    matrix: Matrix
    fontsize: float
    scaling: float
    rise: float


@dataclass(frozen=True)
class RotatedTableCaption:
    text: str
    x: float
    y: float
    direction: int
    size: float
    capacity: float


def _rotated_table_caption(run):
    """Accept one isolated straight caption, never axes or a numerical table."""
    if not 16 <= len(run) <= 280:
        return None
    first = getattr(run[0], "_pdf2zh_source_text_state", None)
    if not first:
        return None
    _, b, _, _, x, y = first.matrix
    em = abs(b) * first.fontsize
    direction = 1 if b > 0 else -1
    if not 5 <= em <= 18:
        return None
    words = []
    last = 0
    for glyph in run:
        state = getattr(glyph, "_pdf2zh_source_text_state", None)
        if not state:
            return None
        a, b, c, d, u, v = state.matrix
        start = (v - y) * direction
        if (
            max(abs(a), abs(d), abs(b + c)) > 0.001 * abs(b)
            or b * direction <= 0
            or abs(u - x) > 0.12 * em
            or abs(abs(b) * state.fontsize - em) > 0.06 * em
            or state.rise
            or abs(state.scaling - 1) > 0.01
            or not -0.12 * em <= start - last <= 0.8 * em
            or getattr(glyph, "_pdf2zh_source_render_mode", 0) != 0
        ):
            return None
        if start - last > 0.15 * em:
            words.append(" ")
        words.append(glyph.get_text())
        last = start + abs(glyph.y1 - glyph.y0)
    text = " ".join("".join(words).split())
    if not (
        re.fullmatch(
            r"Table\s+[Ss]?\d{1,3}[.:]\s+[A-Za-z][A-Za-z0-9 ,.'’-]{10,240}", text
        )
        and len(re.findall(r"\b[a-z]{3,}\b", text)) >= 3
    ):
        return None
    return RotatedTableCaption(text, x, y, direction, em, last)


def _caption_text_op(caption, translation, font, resource):
    """Align translated glyphs to the same baseline and measured endpoints."""
    text = " ".join(translation.split())
    source = caption.text
    # A two-way interaction is conventionally written 双因素交互作用.
    # Remove only the explicitly matched factor count from this check.
    if re.search(r"(?:双|雙|两|兩|二)因素交互", text):
        source = re.sub(
            r"\b2[- ]ways?(?=\s+interactions?\b)",
            "two-way",
            source,
            count=1,
            flags=re.I,
        )
    label = re.match(r"Table\s+([Ss]?\d{1,3})[.:]", source)
    if (
        not label
        or not re.match(r"表\s*" + re.escape(label[1]) + r"(?!\d)", text)
        or re.findall(r"\d+", text) != re.findall(r"\d+", source)
        or not all(font.has_glyph(ord(c)) for c in text)
    ):
        return None
    width = sum(font.char_lengths(text, caption.size))
    if not 0 < width <= caption.capacity / 0.76:
        return None
    size = caption.size * min(1, caption.capacity / width)
    sign = caption.direction
    state = OriginalTextState(
        matrix=(0, sign, -sign, 0, caption.x, caption.y),
        fontsize=size,
        scaling=1.0,
        rise=0.0,
    )
    raw = "".join(f"{font.has_glyph(ord(c)):04x}" for c in text)
    return _gen_preserved_text_op(resource, state, raw)


def _is_non_horizontal_text_matrix(
    matrix: Matrix,
    tolerance: float = 1e-6,
) -> bool:
    """Return whether the text baseline is meaningfully non-horizontal."""
    a, b, _, _, _, _ = matrix
    baseline_scale = max(abs(a), abs(b))
    return baseline_scale > tolerance and abs(b) > baseline_scale * tolerance


def _has_reversed_text_matrix(matrix: Matrix) -> bool:
    """Detect reflected glyph axes, including horizontal mirrored symbols."""
    a, _, _, d, _, _ = matrix
    return a < 0 or d < 0


def _requires_source_text_transform(
    state: OriginalTextState,
    tolerance: float = 1e-6,
) -> bool:
    """Keep transforms that one horizontal font size cannot reproduce.

    This is a rendering decision for glyphs already protected by layout.  A
    stretched or sheared prose font alone must not prevent its translation.
    """
    a, b, c, d, _, _ = state.matrix
    scale = max(abs(a), abs(b), abs(c), abs(d), tolerance)
    return (
        _has_reversed_text_matrix(state.matrix)
        or abs(b) > scale * tolerance
        or abs(c) > scale * tolerance
        or abs(a - d) > scale * tolerance
        or abs(state.scaling - 1.0) > tolerance
    )


def _gen_preserved_text_op(
    font: str,
    state: OriginalTextState,
    rtxt: str,
) -> str:
    """Rebuild protected transformed text without losing its source matrix."""
    a, b, c, d, e, f = state.matrix
    return (
        f"/{font} {state.fontsize:f} Tf "
        f"{state.scaling * 100:f} Tz {state.rise:f} Ts "
        f"{a:f} {b:f} {c:f} {d:f} {e:f} {f:f} Tm "
        f"[<{rtxt}>] TJ 100 Tz 0 Ts "
    )


def _source_fill_color_op(char: LTChar) -> str:
    """Keep the device or named fill color of an original protected glyph."""
    color = getattr(getattr(char, "graphicstate", None), "ncolor", None)
    colorspace = getattr(char, "ncs", None)
    name = getattr(colorspace, "name", None)
    expected = {"DeviceGray": (1, "g"), "DeviceRGB": (3, "rg"), "DeviceCMYK": (4, "k")}
    resource_name = getattr(colorspace, "_pdf2zh_resource_name", None)
    prefix = ""
    if name in ("ICCBased", "DeviceN") and isinstance(resource_name, str):
        # PDF names escape delimiters and arbitrary bytes using #XX, not string
        # quoting.  The page or figure retains this source resource dictionary.
        encoded_name = "".join(
            (
                chr(value)
                if 33 <= value <= 126 and chr(value) not in "()<>[]{}/%#"
                else f"#{value:02X}"
            )
            for value in resource_name.encode("utf-8")
        )
        prefix = f"/{encoded_name} cs "
        expected[name] = (colorspace.ncomponents, "scn")
    if name not in expected or color is None:
        return ""
    count, operator = expected[name]
    components = color if isinstance(color, (tuple, list)) else (color,)
    if len(components) != count:
        return ""
    try:
        return (
            prefix
            + " ".join(f"{float(value):f}" for value in components)
            + f" {operator} "
        )
    except (TypeError, ValueError):
        return ""


def _with_source_fill_color(ops: str, fill_color: str) -> str:
    # Color belongs to this source glyph, not the following translated text.
    return f"q {fill_color}{ops}Q " if fill_color else ops


class PDFConverterEx(PDFConverter):
    def __init__(
        self,
        rsrcmgr: PDFResourceManager,
    ) -> None:
        PDFConverter.__init__(self, rsrcmgr, None, "utf-8", 1, None)

    def preserve_source_stroke(self, start, end) -> bool:
        """Keep graph strokes and complete outlines in their original stream."""
        page_id = int(self.cur_item.pageid)
        (x0, y0), (x1, y1) = sorted((start, end))
        for stroke in getattr(self, "source_closed_box_strokes", {}).get(page_id, ()):
            if all(abs(a - b) <= 0.01 for a, b in zip((x0, y0, x1, y1), stroke)):
                return True
        layout = getattr(self, "layout", {}).get(page_id)
        if layout is None:
            return False
        height, width = layout.shape
        samples = (start, end, ((x0 + x1) / 2, (y0 + y1) / 2))
        if any(
            layout[int(np.clip(y, 0, height - 1)), int(np.clip(x, 0, width - 1))] != 0
            for x, y in samples
        ):
            return False
        for detection in getattr(self, "layout_detections", {}).get(page_id, ()):
            if detection.class_name not in {"figure", "table"}:
                continue
            left, bottom, right, top = detection.bounds
            if all(left <= x <= right and bottom <= y <= top for x, y in samples):
                # Preserve the original opacity, blend mode, clipping, cap,
                # color, and transform together instead of rebuilding a rule.
                return True
        return False

    def mark_printed_address_rule(self, rect):
        """Require the printed address width and its baseline, not just a link box."""
        page_id = getattr(getattr(self, "cur_item", None), "pageid", None)
        rows = getattr(self, "printed_address_rows", {}).get(page_id, ())
        left, low, right, high = rect
        for x0, x1, baseline, em in rows:
            if (
                0.05 <= high - low <= min(1, 0.12 * em)
                and right - left >= 2 * em
                and abs(left - x0) <= 0.12
                and abs(right - x1) <= 0.12
                and 0.04 * em <= baseline - high <= 0.26 * em
            ):
                records = getattr(self, "_uri_underline_records", None)
                if records is None:
                    records = self._uri_underline_records = []
                marker = f"%PDF2ZH_URI_UNDERLINE_{len(records)}%"
                records.append(
                    (
                        int(page_id),
                        (left, baseline - 0.12 * em, right, baseline + 0.62 * em),
                    )
                )
                return marker
        return ""

    def mark_uri_underline(self, start, end, graphicstate, *, filled=False) -> str:
        """Mark only a thin URI text underline; decide removal after reflow."""
        # A Form XObject may contain ordinary publisher prose. Its LTFigure
        # container is not a scientific-figure classification; the final
        # paragraph's layout class determines whether the stroke can go.
        width = float(graphicstate.linewidth or 0)
        color = graphicstate.ncolor if filled else graphicstate.scolor
        if (
            (not filled and not 0 < width <= 1.0)
            or (not filled and graphicstate.dash and graphicstate.dash[0])
            or not isinstance(color, (tuple, list))
            or len(color) not in (3, 4)
            or max(color[:3]) - min(color[:3]) < 0.05
            or abs(start[1] - end[1]) > 0.02
        ):
            return ""
        left, right = sorted((float(start[0]), float(end[0])))
        y = float(start[1])
        page_id = int(self.cur_item.pageid)
        for _, rect in getattr(self, "source_uri_links", {}).get(page_id, ()):
            x0, y0, x1, y1 = rect
            if (
                3 <= y1 - y0 <= 16
                and x1 - x0 >= 5
                and abs(left - x0) <= 0.1
                and abs(right - x1) <= 0.1
                and 0 <= y - y0 <= (1.5 if filled else 1.0)
            ):
                records = getattr(self, "_uri_underline_records", None)
                if records is None:
                    records = self._uri_underline_records = []
                marker = f"%PDF2ZH_URI_UNDERLINE_{len(records)}%"
                records.append((page_id, tuple(rect)))
                return marker
        return ""

    def _record_reflowed_uri_prose(self, page_id, sources, targets, paragraphs):
        changed = getattr(self, "_reflowed_uri_prose", None)
        if changed is None:
            changed = self._reflowed_uri_prose = []
        authors = getattr(self, "_reflowed_author_addresses", None)
        if authors is None:
            authors = self._reflowed_author_addresses = []
        for source, target, paragraph in zip(sources, targets, paragraphs):
            if source != target and getattr(paragraph, "affiliation_parts", ()):
                authors.append(
                    (
                        int(page_id),
                        (paragraph.x0, paragraph.y0, paragraph.x1, paragraph.y1),
                    )
                )
            if (
                source != target
                and paragraph.brk
                and paragraph.layout_class != 0
                and paragraph.region_kind == "plain text"
            ):
                changed.append(
                    (
                        int(page_id),
                        (paragraph.x0, paragraph.y0, paragraph.x1, paragraph.y1),
                    )
                )

    def mark_orcid_badge_path(self, bounds):
        page_id = int(self.cur_item.pageid)
        x0, y0, x1, y1 = bounds
        for a, b, c, d in getattr(self, "source_orcid_badges", {}).get(page_id, ()):
            if a - 0.05 <= x0 <= x1 <= c + 0.05 and b - 0.05 <= y0 <= y1 <= d + 0.05:
                records = getattr(self, "_orcid_badge_records", None)
                if records is None:
                    records = self._orcid_badge_records = []
                marker = f"%PDF2ZH_ORCID_BADGE_{len(records)}%"
                records.append((page_id, (a, b, c, d)))
                return marker
        return ""

    def mark_filled_rule(self, item, rect):
        marker = getattr(self, "_filled_rule_number", 0)
        self._filled_rule_number = marker + 1
        if rect[3] - rect[1] > rect[2] - rect[0]:
            if not hasattr(item, "_pdf2zh_vertical_candidates"):
                item._pdf2zh_vertical_candidates = []
            item._pdf2zh_vertical_candidates.append((marker, rect))
            return f"%PDF2ZH_FILLED_RULE_{marker}%"
        if not hasattr(item, "_pdf2zh_fraction_candidates"):
            item._pdf2zh_fraction_candidates = []
        item._pdf2zh_fraction_candidates.append((marker, rect))
        return f"%PDF2ZH_FILLED_RULE_{marker}%"

    def resolve_uri_underline_markers(self, operations: str) -> str:
        """Remove stale decorations only after their ordinary prose changed."""
        operations = resolve_stencils(
            operations, getattr(self, "_relocated_stencils", ())
        )
        records = getattr(self, "_uri_underline_records", ())
        changed = getattr(self, "_reflowed_uri_prose", ())
        moved = getattr(self, "_relocated_fraction_fills", set())
        operations = re.sub(
            r"%PDF2ZH_FILLED_RULE_(\d+)%\s*(f\*?|F)(?=\s|$)",
            lambda m: "n" if int(m[1]) in moved else m[2],
            operations,
        )

        def resolve(match):
            page_id, rect = records[int(match.group(1))]
            x0, y0, x1, y1 = rect
            for changed_page, bounds in changed:
                a, b, c, d = bounds
                # URI boxes include the font descender. The final label in
                # a column can therefore extend below the last baseline.
                if (
                    changed_page == page_id
                    and a - 0.1 <= x0 <= x1 <= c + 0.1
                    and b - max(1, 0.3 * (y1 - y0)) <= y0 <= y1 <= d + 1
                    and b <= (y0 + y1) / 2 <= d
                ):
                    return "n"
            return match[2]

        operations = re.sub(
            r"%PDF2ZH_URI_UNDERLINE_(\d+)%\s*(S|f\*?|F)(?=\s|$)", resolve, operations
        )
        badges = getattr(self, "_orcid_badge_records", ())

        def resolve_badge(match):
            page_id, (x0, y0, x1, y1) = badges[int(match[1])]
            for changed_page, (a, b, c, d) in getattr(
                self, "_reflowed_author_addresses", ()
            ):
                if (
                    changed_page == page_id
                    and a - 0.1 <= x0 <= x1 <= c + 0.1
                    and b - 1 <= y0 <= y1 <= d + 1
                ):
                    return "n"
            return match[2]

        return re.sub(
            r"%PDF2ZH_ORCID_BADGE_(\d+)%\s*(f\*?|F)(?=\s|$)", resolve_badge, operations
        )

    def begin_page(self, page, ctm) -> None:
        # 重载替换 cropbox
        x0, y0, x1, y1 = page.cropbox
        x0, y0 = apply_matrix_pt(ctm, (x0, y0))
        x1, y1 = apply_matrix_pt(ctm, (x1, y1))
        mediabox = (0, 0, abs(x0 - x1), abs(y0 - y1))
        self.cur_item = LTPage(page.pageno, mediabox)

    def end_page(self, page):
        # 重载返回指令流
        return self.receive_layout(self.cur_item)

    def begin_figure(self, name, bbox, matrix) -> None:
        # 重载设置 pageid
        self._stack.append(self.cur_item)
        # PDF Form /BBox is [x0 y0 x1 y1]. LTFigure expects x, y, width,
        # height. Treating positive offsets as lengths can expose the text
        # of an entire cropped-out manuscript behind a single diagram.
        x0, y0, x1, y1 = bbox
        rect = (x0, y0, x1 - x0, y1 - y0)
        self.cur_item = LTFigure(name, rect, mult_matrix(matrix, self.ctm))
        self.cur_item.pageid = self._stack[-1].pageid

    def end_figure(self, _: str) -> None:
        # 重载返回指令流
        fig = self.cur_item
        assert isinstance(self.cur_item, LTFigure), str(type(self.cur_item))
        self.cur_item = self._stack.pop()
        self.cur_item.add(fig)
        return self.receive_layout(fig)

    def render_char(
        self,
        matrix,
        font,
        fontsize: float,
        scaling: float,
        rise: float,
        cid: int,
        ncs,
        graphicstate: PDFGraphicState,
    ) -> float:
        # 重载设置 cid 和 font
        try:
            text = font.to_unichr(cid)
            assert isinstance(text, str), str(type(text))
        except PDFUnicodeNotDefined:
            text = self.handle_undefined_char(font, cid)
        # Ligatures are one source glyph but ordinary prose characters. Expose
        # their letters to translation without changing the source CID/width.
        text = publisher_ligature(text, getattr(font, "fontname", None))
        text = text.translate(
            str.maketrans(
                {
                    "\ufb00": "ff",
                    "\ufb01": "fi",
                    "\ufb02": "fl",
                    "\ufb03": "ffi",
                    "\ufb04": "ffl",
                    "\ufb05": "st",
                    "\ufb06": "st",
                }
            )
        )
        textwidth = font.char_width(cid)
        textdisp = font.char_disp(cid)
        item = LTChar(
            matrix,
            font,
            fontsize,
            scaling,
            rise,
            text,
            textwidth,
            textdisp,
            ncs,
            graphicstate,
        )
        item._pdf2zh_source_text_state = OriginalTextState(
            matrix=matrix,
            fontsize=float(fontsize),
            scaling=float(scaling),
            rise=float(rise),
        )
        item._pdf2zh_source_render_mode = getattr(self, "_source_render_mode", 0)
        if isinstance(self.cur_item, LTFigure):
            bounds = self.cur_item
            margin = 0.12 * abs(item.size)
            if (
                bounds.width > 0
                and bounds.height > 0
                and (
                    item.x1 < bounds.x0 - margin
                    or item.x0 > bounds.x1 + margin
                    or item.y1 < bounds.y0 - margin
                    or item.y0 > bounds.y1 + margin
                )
            ):
                # Outside the form's mandatory clip. Advance normally, but
                # never classify or submit this invisible glyph as body text.
                return item.adv
        self.cur_item.add(item)
        item.cid = cid  # hack 插入原字符编码
        item.font = font  # hack 插入原字符字体
        return item.adv

    def render_string(self, textstate, seq, ncs, graphicstate) -> None:
        previous = getattr(self, "_source_render_mode", 0)
        self._source_render_mode = textstate.render
        try:
            return super().render_string(textstate, seq, ncs, graphicstate)
        finally:
            self._source_render_mode = previous


def _collect_formula_annotation_contexts(
    paragraphs, formulas
) -> dict[int, dict[str, str]]:
    """Read nearby protected glyphs without merging them into a label's layout."""
    protected = [
        ch
        for formula in formulas
        for ch in formula
        if getattr(ch, "_pdf2zh_layout_class", None) == 0
    ]
    contexts = {}
    for index, paragraph in enumerate(paragraphs):
        if paragraph.region_kind not in {"formula_annotation", "formula_prose"}:
            continue
        em = max(paragraph.size, 1.0)
        row = [
            ch
            for ch in protected
            if (
                abs(_char_baseline(ch) - paragraph.y) <= 0.65 * em
                or (
                    re.match(r"\\(?:bigg?|Bigg?)[lr]?[()[\]]", ch.get_text())
                    and abs(ch.y0 - paragraph.y) <= 2 * em
                )
            )
            and ch.size <= 1.25 * em
        ]

        def side(left):
            candidates = sorted(
                [
                    ch
                    for ch in row
                    if (
                        ch.x1 <= paragraph.x0 + 0.05
                        if left
                        else ch.x0 >= paragraph.x1 - 0.05
                    )
                ],
                key=lambda ch: (ch.x0, -ch.y0),
                reverse=left,
            )
            edge = paragraph.x0 if left else paragraph.x1
            selected = []
            for ch in candidates:
                gap = edge - ch.x1 if left else ch.x0 - edge
                if gap > 2.5 * em or len(selected) >= 80:
                    break
                selected.append(ch)
                edge = min(edge, ch.x0) if left else max(edge, ch.x1)
                if ch.get_text().strip() in ({"(", "["} if left else {")", "]"}):
                    break
            return "".join(
                ch.get_text() for ch in sorted(selected, key=lambda ch: ch.x0)
            ).strip()

        left, right = side(True), side(False)
        meaningful = lambda text: bool(re.search(r"[\w\\≤≥∼=]", text))
        position = (
            "between-math"
            if meaningful(left) and meaningful(right)
            else (
                "before-math"
                if meaningful(right)
                else "after-math" if meaningful(left) else "label"
            )
        )
        contexts[index] = {"position": position, "left_math": left, "right_math": right}
    return contexts


class Paragraph:
    def __init__(
        self,
        y,
        x,
        x0,
        x1,
        y0,
        y1,
        size,
        brk,
        *,
        page_id: int = -1,
        layout_class: int = -1,
        region_kind: str = "",
    ):
        self.y: float = y  # 初始纵坐标
        self.x: float = x  # 初始横坐标
        self.x0: float = x0  # 左边界
        self.x1: float = x1  # 右边界
        self.y0: float = y0  # 上边界
        self.y1: float = y1  # 下边界
        self.size: float = size  # 字体大小
        self.brk: bool = brk  # 换行标记
        self.body_text_at_top = False
        self.break_offsets: list[int] = []  # 原文段落内换行在 sstk 中的位置
        self.page_id = int(page_id)
        self.layout_class = int(layout_class)
        self.region_kind = region_kind
        self.formula_annotation_context: dict[str, str] = {}
        self.affiliation_parts: tuple[SegmentPart, ...] = ()
        self.inline_addresses = False


@dataclass
class FragmentOverride:
    span: FragmentSpan
    translation: str


@dataclass
class PageLayoutDraft:
    ltpage: LTPage
    page_id: int
    page_xref: int
    width: float
    height: float
    sstk: list[str]
    pstk: list[Paragraph]
    var: list[list[LTChar]]
    varl: list[list[LTLine]]
    varf: list[float]
    varp: list[int]
    vlen: list[float]
    lstk: list[LTLine]
    formula_texts: list[str]
    italic_candidates: dict[int, str]
    readonly_formula_contexts: dict[int, str]
    fontid: dict
    fontmap: dict
    overrides: list[FragmentOverride]


def _classify_running_header_regions(
    sstk: list[str],
    pstk: list[Paragraph],
    *,
    page_width: float,
    page_height: float,
) -> tuple[int, ...]:
    """Mark top-margin running-head fragments with one structural kind."""

    if len(sstk) != len(pstk):
        raise ValueError(
            f"paragraph text/property count mismatch: {len(sstk)} != {len(pstk)}"
        )
    classified: list[int] = []
    # A body line can occupy the same top-margin band as a journal header.
    # Same-size body text immediately underneath, with ordinary line spacing
    # and a shared column, is stronger evidence than the margin alone.
    for index, paragraph in enumerate(pstk):
        if (
            not sstk[index].strip()
            or paragraph.region_kind not in {"", "plain text"}
            or paragraph.size <= 0
            or paragraph.y0 < page_height * 0.94
            or paragraph.y1 - paragraph.y0 > 1.5 * paragraph.size
        ):
            continue
        em = paragraph.size
        row = [
            (i, other)
            for i, other in enumerate(pstk)
            if sstk[i].strip()
            and other.region_kind in {"", "plain text"}
            and abs(other.y0 - paragraph.y0) <= 0.15 * em
            and 0.9 * em <= other.size <= 1.1 * em
        ]
        left = min(p.x0 for _, p in row)
        right = max(p.x1 for _, p in row)
        if any(
            sstk[i].strip()
            and other.region_kind == "plain text"
            and 0.9 * em <= other.size <= 1.1 * em
            and other.y1 - other.y0 > 1.5 * em
            and 0 <= paragraph.y0 - other.y1 <= 0.6 * em
            and abs(left - other.x0) <= 0.5 * em
            and min(right, other.x1) - max(left, other.x0) >= 0.8 * (right - left)
            for i, other in enumerate(pstk)
        ):
            for _, member in row:
                member.body_text_at_top = True
    for index, (text, paragraph) in enumerate(zip(sstk, pstk, strict=True)):
        source = SourceSegment(
            index=index,
            text=text,
            x0=paragraph.x0,
            x1=paragraph.x1,
            y0=paragraph.y0,
            y1=paragraph.y1,
            size=paragraph.size,
            page_width=page_width,
            page_height=page_height,
            break_offsets=tuple(paragraph.break_offsets),
            region_kind=paragraph.region_kind,
            page_index=paragraph.page_id,
            body_text_at_top=getattr(paragraph, "body_text_at_top", False),
        )
        if is_running_header_segment(source):
            paragraph.region_kind = RUNNING_HEADER_REGION_KIND
            classified.append(index)
    return tuple(classified)


def create_translation_service(
    service,
    lang_in,
    lang_out,
    envs=None,
    prompt=None,
    ignore_cache=False,
    chatgpt_task_id=None,
):
    # e.g. "ollama:gemma2:9b" -> ["ollama", "gemma2:9b"]
    param = service.split(":", 1)
    service_name = param[0]
    service_model = param[1] if len(param) > 1 else None
    if not envs:
        envs = {}
    translators = [
        GoogleTranslator,
        BingTranslator,
        DeepLTranslator,
        DeepLXTranslator,
        OllamaTranslator,
        XinferenceTranslator,
        AzureOpenAITranslator,
        OpenAITranslator,
        ZhipuTranslator,
        ModelScopeTranslator,
        SiliconTranslator,
        GeminiTranslator,
        AzureTranslator,
        TencentTranslator,
        DifyTranslator,
        AnythingLLMTranslator,
        ArgosTranslator,
        GrokTranslator,
        GroqTranslator,
        DeepseekTranslator,
        OpenAIlikedTranslator,
        CodexTranslator,
        QwenMtTranslator,
    ]
    if service_name == "chatgpt-browser":
        from pdf2zh.chatgpt import ChatGPTTranslator

        translators.append(ChatGPTTranslator)
    for translator in translators:
        if service_name == translator.name:
            task_options = (
                {"task_id": chatgpt_task_id}
                if service_name == "chatgpt-browser" and chatgpt_task_id is not None
                else {}
            )
            return translator(
                lang_in,
                lang_out,
                service_model,
                envs=envs,
                prompt=prompt,
                ignore_cache=ignore_cache,
                **task_options,
            )
    raise ValueError("Unsupported translation service")


# fmt: off
class TranslateConverter(PDFConverterEx):
    def mark_inline_stencil(self, name, image, matrix, color):
        if (
            getattr(self, "vfont", None) or getattr(self, "vchar", None)
            or not _supports_scientific_translation(getattr(self, "translator", None))
        ):
            return None
        return register_stencil(self, self.cur_item, name, image, matrix, color)

    def __init__(
        self,
        rsrcmgr,
        vfont: str = None,
        vchar: str = None,
        thread: int = 0,
        layout={},
        lang_in: str = "",
        lang_out: str = "",
        service: str = "",
        noto_name: str = "",
        noto: Font = None,
        envs: Dict = None,
        prompt: Template = None,
        ignore_cache: bool = False,
        chatgpt_task_id: str = None,
    ) -> None:
        super().__init__(rsrcmgr)
        self.vfont = vfont
        self.vchar = vchar
        self.thread = thread
        self.layout = layout
        self.noto_name = noto_name
        self.noto = noto
        self.translator: BaseTranslator = create_translation_service(service, lang_in, lang_out, envs, prompt, ignore_cache, chatgpt_task_id)
        if _supports_scientific_translation(self.translator):
            self.translator.set_concurrency(self.thread)
        self.translation_policy = DocumentTranslationPolicy()
        self._reviewed_titles = {}
        self.layout_region_types: dict[int, dict[int, str]] = {}
        self._pending_page: PageLayoutDraft | None = None
        self._completed_page_xrefs: list[int] = []
        self._flow_token_counter = 0

    def _check_cancelled(self) -> None:
        event = getattr(self, "cancellation_event", None)
        if event is not None and event.is_set():
            raise CancelledError("task cancelled")

    def _page_translation_started(self, page_number: int) -> None:
        self._check_cancelled()
        callback = getattr(self, "page_translation_callback", None)
        if callback is not None:
            callback(page_number)

    def _page_translation_completed(self, page_xref: int) -> None:
        self._check_cancelled()
        if not hasattr(self, "_completed_page_xrefs"):
            self._completed_page_xrefs = []
        self._completed_page_xrefs.append(page_xref)

    def take_completed_page_xrefs(self) -> tuple[int, ...]:
        """Drain after the interpreter has attached the returned page operators."""
        completed = tuple(getattr(self, "_completed_page_xrefs", ()))
        self._completed_page_xrefs = []
        return completed

    @staticmethod
    def _is_passthrough_text(s: str) -> bool:
        return (
            not s.strip()
            or re.fullmatch(r"\{v\d+\}", s.strip()) is not None
            or FLOW_TOKEN_RE.fullmatch(s.strip()) is not None
        )

    def _allocate_flow_token(self) -> str:
        counter = int(getattr(self, "_flow_token_counter", 0))
        self._flow_token_counter = counter + 1
        return f"{FLOW_TOKEN_PREFIX}{counter}]]"

    def _mask_protected_literals(
        self,
        text: str,
    ) -> tuple[str, dict[str, str]]:
        """Normalize and hide URLs, DOIs, and emails from the translator.

        FLOW tokens are already opaque, ordered tokens in the Codex protocol.
        Reusing that protocol prevents a model from inserting spaces, translating
        domain punctuation, or rewriting an identifier while keeping the actual
        literal local to the converter.
        """

        normalized = normalize_protected_literals(text)
        literals = list(iter_protected_literals(normalized))
        if not literals:
            return normalized, {}

        pieces: list[str] = []
        replacements: dict[str, str] = {}
        cursor = 0
        for literal in literals:
            pieces.append(normalized[cursor : literal.start])
            token = self._allocate_flow_token()
            pieces.append(token)
            replacements[token] = literal.text
            cursor = literal.end
        pieces.append(normalized[cursor:])
        return "".join(pieces), replacements

    @staticmethod
    def _restore_protected_literals(
        text: str,
        replacements: dict[str, str],
    ) -> str:
        restored = text
        for token, literal in replacements.items():
            if restored.count(token) != 1:
                raise ValueError(
                    "translation damaged a protected URL, DOI, or email token"
                )
            restored = restored.replace(token, literal, 1)
        return restored

    def _mask_protected_literal_batch(
        self,
        texts: list[str],
    ) -> tuple[list[str], list[dict[str, str]]]:
        masked: list[str] = []
        replacements: list[dict[str, str]] = []
        for text in texts:
            masked_text, item_replacements = self._mask_protected_literals(text)
            masked.append(masked_text)
            replacements.append(item_replacements)
        return masked, replacements

    @staticmethod
    def _restore_protected_literal_batch(
        texts: list[str],
        replacements: list[dict[str, str]],
    ) -> list[str]:
        if len(texts) != len(replacements):
            raise ValueError("protected literal result count mismatch")
        return [
            TranslateConverter._restore_protected_literals(text, mapping)
            for text, mapping in zip(texts, replacements, strict=True)
        ]

    @staticmethod
    def _validate_batch_result(
        translated,
        expected_count: int,
        operation: str,
    ) -> list[str]:
        if isinstance(translated, (str, bytes)):
            raise TypeError(f"{operation} returned a scalar instead of a list")
        try:
            results = list(translated)
        except TypeError as exc:
            raise TypeError(f"{operation} did not return an iterable") from exc
        if len(results) != expected_count:
            raise ValueError(
                f"{operation} returned {len(results)} items for "
                f"{expected_count} source items"
            )
        if not all(isinstance(result, str) for result in results):
            raise TypeError(f"{operation} returned a non-string item")
        return results

    def _translate_text_segments(
        self,
        sstk: list[str],
        formula_contexts: list[dict[str, str]] | None = None,
    ) -> list[str]:
        if not sstk:
            return []
        if formula_contexts is None:
            formula_contexts = [{} for _ in sstk]
        if len(formula_contexts) != len(sstk):
            raise ValueError(
                "formula context count does not match source segment count"
            )
        sstk, literal_replacements = self._mask_protected_literal_batch(sstk)

        @retry(
            wait=wait_fixed(1), stop=stop_after_attempt(3), retry=retry_if_exception(_retryable_translation_error), reraise=True,
        )
        def worker(s: str):
            self._check_cancelled()
            if self._is_passthrough_text(s):
                return s
            try:
                return self.translator.translate(s)
            except BaseException as e:
                if log.isEnabledFor(logging.DEBUG):
                    log.exception(e)
                else:
                    log.exception(e, exc_info=False)
                raise e

        @retry(
            wait=wait_fixed(1),
            stop=stop_after_attempt(3),
            retry=retry_if_exception(_retryable_translation_error),
        )
        def batch_worker(texts: list[str]):
            self._check_cancelled()
            try:
                translated = self.translator.translate_batch(texts)
                return self._validate_batch_result(
                    translated,
                    len(texts),
                    "translate_batch",
                )
            except BaseException as e:
                if log.isEnabledFor(logging.DEBUG):
                    log.exception(e)
                else:
                    log.exception(e, exc_info=False)
                raise e

        @retry(
            wait=wait_fixed(1),
            stop=stop_after_attempt(3),
            retry=retry_if_exception(_retryable_translation_error),
        )
        def contextual_batch_worker(
            texts: list[str],
            contexts: list[dict[str, str]],
        ):
            self._check_cancelled()
            contextual_translator = getattr(
                self.translator,
                "translate_batch_with_formula_contexts",
                None,
            )
            if not callable(contextual_translator):
                return batch_worker(texts)
            try:
                translated = contextual_translator(texts, contexts)
                return self._validate_batch_result(
                    translated,
                    len(texts),
                    "translate_batch_with_formula_contexts",
                )
            except BaseException as e:
                if log.isEnabledFor(logging.DEBUG):
                    log.exception(e)
                else:
                    log.exception(e, exc_info=False)
                raise e

        if _supports_scientific_translation(self.translator):
            results = list(sstk)
            ordinary_indices: list[int] = []
            ordinary_texts: list[str] = []
            contextual_indices: list[int] = []
            contextual_texts: list[str] = []
            contextual_contexts: list[dict[str, str]] = []
            for idx, (text, context) in enumerate(
                zip(sstk, formula_contexts, strict=True)
            ):
                if self._is_passthrough_text(text):
                    continue
                if context:
                    contextual_indices.append(idx)
                    contextual_texts.append(text)
                    contextual_contexts.append(context)
                else:
                    ordinary_indices.append(idx)
                    ordinary_texts.append(text)
            if ordinary_texts:
                translated_batch = batch_worker(ordinary_texts)
                for idx, translated in zip(
                    ordinary_indices, translated_batch, strict=True
                ):
                    results[idx] = translated
            if contextual_texts:
                translated_batch = contextual_batch_worker(
                    contextual_texts,
                    contextual_contexts,
                )
                for idx, translated in zip(
                    contextual_indices,
                    translated_batch,
                    strict=True,
                ):
                    results[idx] = translated
            return self._restore_protected_literal_batch(
                results,
                literal_replacements,
            )

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=self.thread
        ) as executor:
            futures = {executor.submit(copy_context().run, worker, item): index for index, item in enumerate(sstk)}
            results = list(sstk)
            try:
                for future in concurrent.futures.as_completed(futures):
                    results[futures[future]] = future.result()
            finally:
                for future in futures:
                    future.cancel()
        if len(results) != len(sstk):
            raise ValueError(
                f"translate returned {len(results)} items for {len(sstk)} source items"
            )
        return self._restore_protected_literal_batch(
            results,
            literal_replacements,
        )

    def _translate_reference_segments(
        self,
        entries: list[str],
        cache_contexts: list[str],
    ) -> list[str]:
        if not entries:
            return []
        if len(entries) != len(cache_contexts):
            raise ValueError(
                "reference entry/cache-context counts do not match"
            )
        normalized_entries = [
            normalize_protected_literals(entry) for entry in entries
        ]
        reference_translator = getattr(
            self.translator, "translate_reference_entries", None
        )
        if (
            not _supports_scientific_translation(self.translator)
            or not callable(reference_translator)
        ):
            return normalized_entries
        masked_entries, literal_replacements = self._mask_protected_literal_batch(
            normalized_entries
        )

        @retry(
            wait=wait_fixed(1),
            stop=stop_after_attempt(3),
            retry=retry_if_exception(_retryable_translation_error),
        )
        def reference_worker(
            texts: list[str], contexts: list[str]
        ) -> list[str]:
            self._check_cancelled()
            try:
                translated = reference_translator(
                    texts, cache_contexts=contexts
                )
                return self._validate_batch_result(
                    translated,
                    len(texts),
                    "translate_reference_entries",
                )
            except BaseException as e:
                if log.isEnabledFor(logging.DEBUG):
                    log.exception(e)
                else:
                    log.exception(e, exc_info=False)
                raise e

        return self._restore_protected_literal_batch(
            reference_worker(masked_entries, cache_contexts),
            literal_replacements,
        )

    def _translate_styled_segments(
        self,
        texts: list[str],
        formula_contexts: list[dict[str, str]] | None = None,
    ) -> list[str | None]:
        if not texts:
            return []
        self._check_cancelled()
        if formula_contexts is None:
            formula_contexts = [{} for _ in texts]
        if len(formula_contexts) != len(texts):
            raise ValueError(
                "styled formula context count does not match source segment count"
            )
        texts, literal_replacements = self._mask_protected_literal_batch(texts)
        styled_translator = getattr(
            self.translator,
            "translate_styled_batch",
            None,
        )
        if not callable(styled_translator):
            return [None] * len(texts)
        try:
            translated = styled_translator(
                texts,
                formula_contexts=formula_contexts,
            )
            if isinstance(translated, (str, bytes)):
                raise TypeError(
                    "translate_styled_batch returned a scalar instead of a list"
                )
            results = list(translated)
            if len(results) != len(texts):
                raise ValueError(
                    "translate_styled_batch result count does not match input"
                )
            if any(
                result is not None and not isinstance(result, str)
                for result in results
            ):
                raise TypeError(
                    "translate_styled_batch returned an unsupported item"
                )
            return [
                None
                if result is None
                else self._restore_protected_literals(result, replacements)
                for result, replacements in zip(
                    results,
                    literal_replacements,
                    strict=True,
                )
            ]
        except (CancelledError, TranslationAbortedError, CodexPermanentError):
            raise
        except BaseException as exc:
            if log.isEnabledFor(logging.DEBUG):
                log.exception(exc)
            else:
                log.exception(exc, exc_info=False)
            return [None] * len(texts)

    def _translate_planned_segments(
        self,
        sstk: list[str],
        pstk: list[Paragraph],
        formula_texts: list[str],
        page_width: float,
        page_height: float = 0.0,
        italic_candidates: dict[int, str] | None = None,
        readonly_formula_contexts: dict[int, str] | None = None,
        reference_title_italic_candidates: dict[int, str] | None = None,
    ) -> list[str]:
        if len(sstk) != len(pstk):
            raise ValueError(
                f"paragraph text/property count mismatch: {len(sstk)} != {len(pstk)}"
            )

        already_english = english_scan_sections_to_preserve(
            sstk,
            scanned=bool(pstk) and pstk[0].page_id in getattr(self, "scan_backgrounds", {}),
            source_language=getattr(self.translator, "lang_in", ""),
            target_language=getattr(self.translator, "lang_out", ""),
        )
        preserved_cells = table_author_cells(sstk, pstk, formula_texts)
        preserved_cells.update(benchmark_identifiers(sstk,pstk,formula_texts))
        preserved_cells.update(instrument_model_cells(sstk, pstk))
        preserved_cells.update(scientific_name_cells(sstk, pstk))
        preserved_cells.update(site_name_cells(sstk, pstk))
        preserved_cells.update(table_api_cells(sstk,pstk))
        preserved_cells.update(regression_term_cells(sstk,pstk))
        plans = []
        for segment_index, (text, paragraph) in enumerate(
            zip(sstk, pstk, strict=True)
        ):
            source = SourceSegment(
                index=segment_index,
                text=text,
                x0=paragraph.x0,
                x1=paragraph.x1,
                y0=paragraph.y0,
                y1=paragraph.y1,
                size=paragraph.size,
                page_width=page_width,
                page_height=page_height,
                break_offsets=tuple(paragraph.break_offsets),
                region_kind=paragraph.region_kind,
                page_index=paragraph.page_id,
                body_text_at_top=getattr(paragraph, "body_text_at_top", False),
            )
            if segment_index in already_english or segment_index in preserved_cells:
                plans.append(SegmentPlan(source, (SegmentPart(ROLE_PRESERVE, text),)))
                continue
            if (
                (
                    paragraph.region_kind in {"figure_caption", "table_cell", "table_footnote"}
                    or (paragraph.layout_class <= 1 and paragraph.region_kind == "")
                )
                and re.fullmatch(r"[A-Za-z]", text.strip())
            ):
                plans.append(SegmentPlan(source, (SegmentPart(ROLE_PRESERVE, text),)))
                continue
            if paragraph.affiliation_parts:
                plans.append(SegmentPlan(source, paragraph.affiliation_parts))
                continue
            if getattr(paragraph, "proceedings_edge",None) and FLOW_TOKEN_RE.search(text):
                parts = paragraph.bibliography_parts
                left, right = parts[0].text, parts[-1].text
                if (
                    text.startswith(left) and text.endswith(right)
                    and FLOW_TOKEN_RE.fullmatch(text[len(left):len(text)-len(right)])
                ):
                    plans.append(SegmentPlan(source,(SegmentPart(ROLE_PRESERVE,text),)))
                    continue
            if getattr(paragraph, "bibliography_parts", ()) and "[[PDF2ZH_FLOW_" not in text:
                plans.append(SegmentPlan(source, paragraph.bibliography_parts))
                continue
            plan = self.translation_policy.plan_segment(source, formula_texts=formula_texts)
            if (
                source.region_kind == "footnote"
                and plan.parts
                and plan.parts[0].role == ROLE_TRANSLATE
                and "@" not in text and not looks_like_affiliation(text)
                and (marker := re.match(r"^\d{1,2}(?=[A-Z][a-z]{1,}\b)",plan.parts[0].text))
            ):
                # A raised label such as the 17 in "17Otherwise" is not
                # part of the sentence and must survive every translation.
                plan = SegmentPlan(source,(
                    SegmentPart(ROLE_PRESERVE,marker[0]+" "),
                    SegmentPart(ROLE_TRANSLATE,plan.parts[0].text[marker.end():]),
                    *plan.parts[1:],
                ))
            plans.append(plan)

        part_results: list[list[str | None]] = [
            [None] * len(plan.parts) for plan in plans
        ]
        ordinary_locations: list[tuple[int, int, str, str]] = []
        ordinary_texts: list[str] = []
        ordinary_formula_contexts: list[dict[str, str]] = []
        styled_locations: list[tuple[int, int, str, str]] = []
        styled_texts: list[str] = []
        styled_formula_contexts: list[dict[str, str]] = []
        reference_locations: list[tuple[int, int]] = []
        reference_texts: list[str] = []
        reference_cache_contexts: list[str] = []
        annotation_locations: list[tuple[int, int]] = []
        annotation_texts: list[str] = []
        annotation_contexts: list[dict[str, str]] = []
        annotation_translator = getattr(self.translator, "translate_formula_annotations", None)

        for plan_index, plan in enumerate(plans):
            for part_index, part in enumerate(plan.parts):
                if part.role == ROLE_PRESERVE:
                    part_results[plan_index][part_index] = (
                        normalize_protected_literals(part.text)
                    )
                elif part.role in {ROLE_TRANSLATE, ROLE_AFFILIATION}:
                    if (
                        (pstk[plan_index].region_kind == "formula_annotation"
                         or (pstk[plan_index].region_kind == "formula_prose"
                             and pstk[plan_index].formula_annotation_context.get("position") == "before-math"))
                        and _supports_scientific_translation(self.translator)
                        and callable(annotation_translator)
                    ):
                        annotation_locations.append((plan_index, part_index))
                        annotation_texts.append(part.text)
                        annotation_contexts.append(pstk[plan_index].formula_annotation_context)
                        continue
                    styled_text, style_ids = _tag_translatable_italic_formulas(
                        part.text,
                        italic_candidates or {},
                    )
                    if style_ids:
                        styled_locations.append(
                            (plan_index, part_index, part.role, part.text)
                        )
                        styled_texts.append(styled_text)
                        styled_formula_contexts.append(
                            _formula_context_for_text(
                                styled_text,
                                readonly_formula_contexts,
                            )
                        )
                    else:
                        ordinary_locations.append(
                            (plan_index, part_index, part.role, part.text)
                        )
                        index = getattr(self, "source_spelling", None)
                        payload = part.text
                        if index and part.role == ROLE_TRANSLATE:
                            payload = index.clarify_role(payload)
                        if plan.source.region_kind=="centered_affiliation":
                            payload=re.sub(
                                r"^Mt\.\s+(?=[A-Z][\w'-]+ (?:University|College)\b)",
                                "Mount ",payload
                            )
                        ordinary_texts.append(payload)
                        ordinary_formula_contexts.append(
                            _formula_context_for_text(
                                part.text,
                                readonly_formula_contexts,
                            )
                        )
                elif part.role == ROLE_REFERENCE:
                    spelling = getattr(self, "source_spelling", None)
                    if spelling and spelling.identifies_quoted_product(part.text):
                        part_results[plan_index][part_index] = part.text
                        continue
                    reference_text, _ = _tag_translatable_italic_formulas(
                        part.text,
                        reference_title_italic_candidates or {},
                    )
                    # Adjacent font runs are one continuous book title.  Keep
                    # one style pair so translation sees the complete phrase.
                    reference_text = _join_reference_title_styles(reference_text)
                    reference_locations.append((plan_index, part_index))
                    reference_texts.append(reference_text)
                    reference_cache_contexts.append(
                        formula_cache_signature(part.text, formula_texts)
                    )
                else:
                    raise ValueError(f"Unsupported translation role: {part.role}")

        if annotation_texts:
            self._check_cancelled()
            annotation_results = self._validate_batch_result(
                annotation_translator(annotation_texts, annotation_contexts),
                len(annotation_texts),
                "translate_formula_annotations",
            )
            for (plan_index, part_index), result in zip(
                annotation_locations, annotation_results, strict=True
            ):
                part_results[plan_index][part_index] = result

        ordinary_results = self._translate_text_segments(
            ordinary_texts,
            ordinary_formula_contexts,
        )
        if len(ordinary_results) != len(ordinary_locations):
            raise ValueError(
                "ordinary translation result count does not match planned parts"
            )
        for location, translated in zip(
            ordinary_locations, ordinary_results, strict=True
        ):
            plan_index, part_index, role, source_text = location
            if role == ROLE_AFFILIATION:
                translated = restore_affiliation_breaks(
                    source_text,
                    translated,
                    formula_texts=formula_texts,
                )
            part_results[plan_index][part_index] = translated

        styled_results = self._translate_styled_segments(
            styled_texts,
            styled_formula_contexts,
        )
        if len(styled_results) != len(styled_locations):
            raise ValueError(
                "styled translation result count does not match planned parts"
            )
        for location, translated, formula_context, tagged_source in zip(
            styled_locations,
            styled_results,
            styled_formula_contexts,
            styled_texts,
            strict=True,
        ):
            plan_index, part_index, role, source_text = location
            if translated is None:
                # If Codex repeatedly damages a style marker, expose the styled
                # wording as ordinary prose for one final validated translation.
                # Losing emphasis is preferable to silently restoring an English
                # phrase through the opaque {vN} formula path.
                plain_source = ITALIC_TAG_RE.sub("", tagged_source)
                translated = self._translate_text_segments(
                    [plain_source],
                    [formula_context],
                )[0]
            if role == ROLE_AFFILIATION:
                translated = restore_affiliation_breaks(
                    source_text,
                    translated,
                    formula_texts=formula_texts,
                )
            part_results[plan_index][part_index] = translated

        reference_results = self._translate_reference_segments(
            reference_texts,
            reference_cache_contexts,
        )
        if len(reference_results) != len(reference_locations):
            raise ValueError(
                "reference translation result count does not match planned parts"
            )
        for location, translated in zip(
            reference_locations, reference_results, strict=True
        ):
            plan_index, part_index = location
            part_results[plan_index][part_index] = translated

        translated_segments: list[str] = []
        for plan, results in zip(plans, part_results, strict=True):
            pieces: list[str] = []
            row = plan.source
            address_count = sum(p.role == ROLE_AFFILIATION for p in plan.parts)
            address_rows = (row.y1 - row.y0) / row.size if row.size > 0 else 0
            inline_affiliations = (
                len(plan.parts) > 1
                and address_count == len(plan.parts)
                and (
                    row.region_kind == "footnote"
                    or (
                        not row.break_offsets
                        and 0 < row.y1 - row.y0 <= 1.25 * row.size
                        and row.x1 - row.x0 >= 24 * row.size
                    )
                    or (
                        0 < address_rows < address_count
                        and row.x1 - row.x0 > 45 * row.size
                        and address_count > len(row.break_offsets) + 1
                    )
                )
            )
            if inline_affiliations:
                pstk[row.index].inline_addresses = True
            for part, translated in zip(plan.parts, results, strict=True):
                if translated is None:
                    raise ValueError("A planned translation part has no result")
                if part.break_before and pieces:
                    preceding = "".join(pieces).rstrip(" \t\u00a0")
                    pieces = [preceding]
                    if preceding and not preceding.endswith(("\n", "\r")):
                        # Compact addresses can share a single physical row.
                        # Forced rows shrink them unnecessarily during fitting.
                        pieces.append(" " if inline_affiliations else "\n")
                pieces.append(translated)
            translated_segments.append("".join(pieces))

        if len(translated_segments) != len(sstk):
            raise ValueError(
                "planned translation result count does not match source paragraphs"
            )
        return translated_segments

    @staticmethod
    def _draft_flow_segments(draft: PageLayoutDraft) -> list[FlowSegment]:
        return [
            FlowSegment(
                ref=SegmentRef(draft.page_id, index),
                text=text,
                x0=paragraph.x0,
                x1=paragraph.x1,
                y0=paragraph.y0,
                y1=paragraph.y1,
                size=paragraph.size,
                page_width=draft.width,
                page_height=draft.height,
                region_kind="affiliation" if paragraph.affiliation_parts else paragraph.region_kind,
                formula_texts=tuple(draft.formula_texts),
                break_offsets=tuple(paragraph.break_offsets),
                proceedings_edge=getattr(paragraph,"proceedings_edge",None),
            )
            for index, (text, paragraph) in enumerate(
                zip(draft.sstk, draft.pstk, strict=True)
            )
        ]

    @staticmethod
    def _draft_by_ref(
        drafts: list[PageLayoutDraft],
    ) -> dict[SegmentRef, PageLayoutDraft]:
        return {
            SegmentRef(draft.page_id, index): draft
            for draft in drafts
            for index in range(len(draft.sstk))
        }

    def _translate_continuation_group(
        self,
        group: ContinuationGroup,
        draft_lookup: dict[SegmentRef, PageLayoutDraft],
    ) -> list[FragmentOverride] | None:
        self._check_cancelled()
        translate = getattr(
            self.translator,
            "translate_continuation_fragments",
            None,
        )
        if not callable(translate):
            return None
        tagged_sources: list[str] = []
        literal_replacements: list[dict[str, str]] = []
        formula_contexts: list[dict[str, str]] = []
        for span in group.fragments:
            draft = draft_lookup[span.ref]
            source = draft.sstk[span.ref.segment_index][span.start : span.end]
            tagged, _ = _tag_translatable_italic_formulas(
                source,
                draft.italic_candidates,
            )
            tagged, replacements = self._mask_protected_literals(tagged)
            tagged_sources.append(tagged)
            literal_replacements.append(replacements)
            formula_contexts.append(
                _formula_context_for_text(
                    tagged,
                    draft.readonly_formula_contexts,
                )
            )
        try:
            translated = translate(
                tagged_sources,
                formula_contexts,
                join_kind=f"{group.edge.kind}:{group.edge.join_mode}",
            )
        except (CancelledError, TranslationAbortedError, CodexPermanentError):
            raise
        except BaseException as exc:
            if log.isEnabledFor(logging.DEBUG):
                log.exception(exc)
            else:
                log.warning("Continuation translation failed: %s", exc)
            return None
        if translated is None or len(translated) != len(group.fragments):
            return None
        try:
            translated = self._restore_protected_literal_batch(
                list(translated),
                literal_replacements,
            )
        except ValueError as exc:
            log.warning("Continuation translation damaged a protected literal: %s", exc)
            return None
        if len(translated)==2 and tagged_sources[0].lstrip().startswith("("):
            from pdf2zh.translation_quality import continued_note_fragment

            last=group.fragments[1]
            remaining=draft_lookup[last.ref].sstk[last.ref.segment_index][last.end:]
            translated[1]=continued_note_fragment(
                *tagged_sources, remaining, translated[0], translated[1]
            )
        # In Chinese a sentence-final noun can move in front of its
        # modifiers. The validated second fragment may then be only the
        # full stop. Attach it to the sentence, not the next page's prose.
        if (
            len(translated)==2 and translated[1].strip()=="。"
            and re.fullmatch(r"\s*[A-Za-zÀ-öø-ÿ]{2,36}\.\s*",tagged_sources[1])
            and re.search(r"[\u3400-\u9fff]",translated[0])
            and not translated[0].rstrip().endswith(("。","！","？","!","?","."))
        ):
            head = group.fragments[1]
            destination = draft_lookup[head.ref].sstk[head.ref.segment_index]
            if head.start==0 and destination[head.end:].strip():
                translated[0]=translated[0].rstrip()+"。"
                translated[1]=""
        return [
            FragmentOverride(span, target)
            for span, target in zip(group.fragments, translated, strict=True)
        ]

    def _translate_reference_continuation_group(
        self,
        group: ReferenceContinuationGroup,
        draft_lookup: dict[SegmentRef, PageLayoutDraft],
    ) -> list[FragmentOverride] | None:
        self._check_cancelled()
        translate = getattr(
            self.translator,
            "translate_reference_continuation_fragments",
            None,
        )
        if not callable(translate):
            return None
        left_span, right_span = group.fragments
        left_draft = draft_lookup[left_span.ref]
        right_draft = draft_lookup[right_span.ref]
        left_entry = left_draft.sstk[left_span.ref.segment_index][
            left_span.start : left_span.end
        ]
        right_prefix = right_draft.sstk[right_span.ref.segment_index][
            right_span.start : right_span.end
        ]
        try:
            kwargs = {}
            if _FORMULA_MARKER_RE.search(left_entry + right_prefix):
                contexts = []
                for text, draft in ((left_entry, left_draft), (right_prefix, right_draft)):
                    formulas = getattr(draft, "formula_texts", [])
                    context = {}
                    for match in _FORMULA_MARKER_RE.finditer(text):
                        index = int(match.group(1))
                        if index >= len(formulas):
                            return None
                        context[match.group()] = formulas[index]
                    contexts.append(context)
                kwargs["formula_contexts"] = tuple(contexts)
            replacements = translate(left_entry, right_prefix, **kwargs)
        except (CancelledError, TranslationAbortedError, CodexPermanentError):
            raise
        except BaseException as exc:
            if log.isEnabledFor(logging.DEBUG):
                log.exception(exc)
            else:
                log.warning("Reference continuation translation failed: %s", exc)
            return None
        if replacements is None or len(replacements) != 2:
            return None
        left_replacement, right_replacement = replacements
        overrides = []
        for entry, span, replacement in (
            (left_entry, left_span, left_replacement),
            (right_prefix, right_span, right_replacement),
        ):
            if not replacement.source:
                if replacement.translated:
                    return None
                continue
            if entry.count(replacement.source) != 1:
                return None
            start = span.start + entry.index(replacement.source)
            overrides.append(FragmentOverride(
                FragmentSpan(span.ref, start, start + len(replacement.source)),
                replacement.translated,
            ))
        return overrides or None

    def _prepare_continuation_overrides(
        self,
        pending: PageLayoutDraft,
        following: PageLayoutDraft | None,
    ) -> None:
        drafts = [pending] + ([following] if following is not None else [])
        flow_by_page = {
            draft.page_id: self._draft_flow_segments(draft) for draft in drafts
        }
        edges = detect_page_edges(flow_by_page[pending.page_id])
        if following is not None:
            cross_page = detect_cross_page_edge(
                flow_by_page[pending.page_id],
                flow_by_page[following.page_id],
            )
            if cross_page is not None:
                edges.append(cross_page)
        texts = {
            SegmentRef(draft.page_id, index): text
            for draft in drafts
            for index, text in enumerate(draft.sstk)
        }
        occupied = [
            override.span
            for draft in drafts
            for override in draft.overrides
        ]
        draft_lookup = self._draft_by_ref(drafts)
        reference_pairs = [(flow_by_page[pending.page_id], flow_by_page[pending.page_id])]
        if following is not None:
            reference_pairs.append((flow_by_page[pending.page_id], flow_by_page[following.page_id]))
        for previous_flow, following_flow in reference_pairs:
            titles = detect_colon_title_continuation(
                previous_flow, following_flow, occupied=occupied
            )
            if titles is not None:
                overrides = self._translate_continuation_group(titles, draft_lookup)
                for override in overrides or ():
                    draft_lookup[override.span.ref].overrides.append(override)
                    occupied.append(override.span)
            reference_group = detect_reference_continuation(
                previous_flow,
                following_flow,
                occupied=occupied,
                allow_formulas=True,
            )
            if reference_group is not None:
                reference_overrides = (
                    self._translate_reference_continuation_group(
                        reference_group,
                        draft_lookup,
                    )
                )
                if reference_overrides is not None:
                    for override in reference_overrides:
                        draft_lookup[override.span.ref].overrides.append(override)
                        occupied.append(override.span)
        for group in detect_reference_note_continuations(
            flow_by_page[pending.page_id], occupied=occupied
        ):
            overrides = self._translate_continuation_group(group, draft_lookup)
            if overrides is not None:
                for override in overrides:
                    draft_lookup[override.span.ref].overrides.append(override)
                    occupied.append(override.span)
        groups = build_continuation_groups(
            edges,
            texts,
            occupied=occupied,
        )
        if not groups:
            return
        for group in groups:
            overrides = self._translate_continuation_group(group, draft_lookup)
            if overrides is None:
                continue
            for override in overrides:
                draft_lookup[override.span.ref].overrides.append(override)

    def _mask_fragment_overrides(
        self,
        sstk: list[str],
        overrides: list[FragmentOverride],
        page_id: int,
    ) -> tuple[list[str], dict[str, tuple[int, str]]]:
        masked = list(sstk)
        replacements: dict[str, tuple[int, str]] = {}
        by_segment: dict[int, list[FragmentOverride]] = {}
        for override in overrides:
            if override.span.ref.page_id == page_id:
                by_segment.setdefault(
                    override.span.ref.segment_index,
                    [],
                ).append(override)
        for segment_index, segment_overrides in by_segment.items():
            if not 0 <= segment_index < len(masked):
                continue
            previous_start = len(masked[segment_index])
            for override in sorted(
                segment_overrides,
                key=lambda item: item.span.start,
                reverse=True,
            ):
                start, end = override.span.start, override.span.end
                if not (0 <= start < end <= previous_start):
                    log.warning(
                        "Ignoring overlapping or invalid continuation span on page %s",
                        page_id,
                    )
                    continue
                token = self._allocate_flow_token()
                masked[segment_index] = (
                    masked[segment_index][:start]
                    + token
                    + masked[segment_index][end:]
                )
                replacements[token] = (segment_index, override.translation)
                previous_start = start
        return masked, replacements

    @staticmethod
    def _restore_fragment_overrides(
        translated: list[str],
        replacements: dict[str, tuple[int, str]],
    ) -> list[str]:
        restored = list(translated)
        for token, (segment_index, target) in replacements.items():
            if not 0 <= segment_index < len(restored):
                raise ValueError("continuation target segment is out of range")
            if restored[segment_index].count(token) != 1:
                raise ValueError("translation damaged a continuation layout token")
            restored[segment_index] = restored[segment_index].replace(
                token,
                target,
                1,
            )
        if any(FLOW_TOKEN_PREFIX in text for text in restored):
            raise ValueError("an unresolved continuation token reached page rendering")
        return restored

    def _reading_flow_enabled(self) -> bool:
        if getattr(self, 'ultrafast_pool', None) is not None:
            return False
        return (
            _supports_scientific_translation(self.translator)
            and not getattr(self.translator, "prompttext", None)
            and callable(
                getattr(
                    self.translator,
                    "translate_continuation_fragments",
                    None,
                )
            )
        )

    def _finalize_deferred_page(
        self,
        pending: PageLayoutDraft,
        following: PageLayoutDraft | None,
    ) -> str:
        self._page_translation_started(pending.page_id + 1)
        self._prepare_continuation_overrides(pending, following)
        self.fontid = dict(pending.fontid)
        self.fontmap = dict(pending.fontmap)
        operations = self.receive_layout(
            pending.ltpage,
            page_xref=pending.page_xref,
            overrides=pending.overrides,
        )
        self._page_translation_completed(pending.page_xref)
        return operations

    def end_page(self, page):
        self._check_cancelled()
        if not self._reading_flow_enabled():
            self._page_translation_started(int(self.cur_item.pageid) + 1)
            operations = self.receive_layout(self.cur_item)
            self._page_translation_completed(int(getattr(page, "page_xref", -1)))
            return operations
        current = self.receive_layout(
            self.cur_item,
            preview_only=True,
            page_xref=int(getattr(page, "page_xref", -1)),
        )
        completed: dict[int, str] = {}
        if self._pending_page is not None:
            completed[self._pending_page.page_xref] = self._finalize_deferred_page(
                self._pending_page,
                current,
            )
        self._pending_page = current
        return completed

    def flush_deferred_pages(self) -> dict[int, str]:
        self._check_cancelled()
        if self._pending_page is None:
            return {}
        pending = self._pending_page
        self._pending_page = None
        return {
            pending.page_xref: self._finalize_deferred_page(pending, None)
        }

    def receive_layout(
        self,
        ltpage: LTPage,
        *,
        preview_only: bool = False,
        page_xref: int = -1,
        overrides: list[FragmentOverride] | None = None,
    ):
        # 段落
        scan_background = getattr(self, "scan_backgrounds", {}).get(ltpage.pageid)
        if scan_background is not None:
            recover_scan_gap_fragments(ltpage, scan_background, self.layout[ltpage.pageid])
        sstk: list[str] = []            # 段落文字栈
        paragraph_text_chars: list[list[LTChar]] = []
        pstk: list[Paragraph] = []      # 段落属性栈
        vbkt: int = 0                   # 段落公式括号计数
        # 公式组
        vstk: list[LTChar] = []         # 公式符号组
        vlstk: list[LTLine] = []        # 公式线条组
        vfix: float = 0                 # 公式纵向偏移
        # 公式组栈
        var: list[list[LTChar]] = []    # 公式符号组栈
        varl: list[list[LTLine]] = []   # 公式线条组栈
        varf: list[float] = []          # 公式纵向偏移栈
        varp: list[int] = []            # 公式所属段落索引
        vlen: list[float] = []          # 公式宽度栈
        vx0: list[float] = []           # 公式视觉左锚点栈
        # 全局
        lstk: list[LTLine] = []         # 全局线条栈
        xt: LTChar = None               # 上一个字符
        xt_cls: int = -1                # 上一个字符所属段落，保证无论第一个字符属于哪个类别都可以触发新段落
        vmax: float = ltpage.width / 4  # 行内公式最大宽度
        ops: str = ""                   # 渲染结果
        toc_layout = detect_toc_layout(ltpage)
        region_types = dict(
            getattr(self, "layout_region_types", {}).get(ltpage.pageid, {})
        )
        toc_class_start = max(region_types, default=1) + 1
        if toc_layout.entries:
            toc_class_start = max(
                toc_class_start, int(np.max(self.layout[ltpage.pageid])) + 1
            )
            region_types.update({
                toc_class_start + index: "toc_entry"
                for index in range(len(toc_layout.entries))
            })

        def vflag(font: str, char: str):    # 匹配公式（和角标）字体
            if isinstance(font, bytes):     # 不一定能 decode，直接转 str
                try:
                    font = font.decode('utf-8')  # 尝试使用 UTF-8 解码
                except UnicodeDecodeError:
                    font = ""
            font = font.split("+")[-1]      # 字体名截断
            if re.match(r"\(cid:|\\", char):
                return True
            # 基于字体名规则的判定
            if self.vfont:
                if re.match(self.vfont, font):
                    return True
            else:
                if (_MATH_FONT_RE.search(font) and font not in body_fonts) or re.match(              # latex 字体
                    r"(CM(?!R|BX|B\d|CSC)[^R]|MS.M|XY|MT|BL|RM|EU|LA|RS|LINE|LCIRCLE|TeX-|rsfs|txsy|wasy|stmary|.*Mono|.*Code|.*Ital|.*Sym|.*Math)",
                    font,
                ):
                    return True
            # 基于字符集规则的判定
            if self.vchar:
                if re.match(self.vchar, char):
                    return True
            else:
                if (
                    char
                    and char != " "                                     # 非空格
                    and (
                        unicodedata.category(char[0])
                        in ["Lm", "Mn", "Sk", "Sm", "Zl", "Zp", "Zs", "Co"]   # 包括必须保留原字形的私用码位
                        or ord(char[0]) in range(0x370, 0x400)          # 希腊字母
                        or char in "〈〉⟨⟩⌊⌋⌈⌉✉"  # keep the source font for rare delimiters and mail icons
                        or char in "¼½¾⅐⅑⅒⅓⅔⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞"  # retain the source fraction glyph
                    )
                ):
                    return True
            return False

        ############################################################
        # A. 原文档解析
        text_glyphs = [child for child in ltpage if isinstance(child, LTChar)]
        if scan_background is not None and not self.vfont and not self.vchar:
            protect_scan_formulas(text_glyphs, self.layout[ltpage.pageid], scan_background)
        scan_sizes = (
            scan_prose_sizes(text_glyphs, self.layout[ltpage.pageid], region_types)
            if scan_background is not None
            else {}
        )
        if scan_sizes and not self.vfont and not self.vchar:
            recover_scan_word_edges(text_glyphs, self.layout[ltpage.pageid], scan_sizes)
            protect_noisy_math(text_glyphs, self.layout[ltpage.pageid], scan_sizes)
        body_fonts = _publisher_body_fonts(text_glyphs)
        _mark_prose_words(text_glyphs, body_fonts)
        shallow_scripts = (
            _shallow_subscript_chars(text_glyphs) | _reordered_equation_chars(text_glyphs)
            if not self.vfont and not self.vchar
            else set()
        )
        styled_prose_chars = (
            _italic_prose_blocks(text_glyphs, self.layout[ltpage.pageid], region_types)
            | _publisher_prose_glyphs(
                text_glyphs, self.layout[ltpage.pageid], region_types, body_fonts
            )
            if not self.vfont and not self.vchar
            else set()
        )
        split_header_chars = _split_running_header_chars(
            [child for child in ltpage if isinstance(child, LTChar)],
            self.layout[ltpage.pageid],
            float(ltpage.height),
        )
        split_header_chars |= _clipped_figure_word_chars(
            [child for child in ltpage if isinstance(child, LTChar)],
            self.layout[ltpage.pageid],
            getattr(self, "layout_detections", {}).get(ltpage.pageid, ()),
        )
        code_chars = code_block_chars(ltpage)
        for x0, y0, x1, y1 in getattr(self, "source_listings", {}).get(ltpage.pageid, ()):
            code_chars.update(
                ch for ch in text_glyphs
                if x0 <= (ch.x0 + ch.x1) / 2 <= x1 and y0 <= (ch.y0 + ch.y1) / 2 <= y1
            )
        identity_chars = orcid_list_chars(ltpage) | author_byline_chars(ltpage)
        for x0, y0, x1, y1 in getattr(self, "source_bylines", {}).get(ltpage.pageid, ()):
            identity_chars.update(
                char for char in ltpage if isinstance(char, LTChar)
                and x0 <= (char.x0 + char.x1) / 2 <= x1
                and y0 <= (char.y0 + char.y1) / 2 <= y1
            )
        recovered_region_classes = _recover_preserved_region_prose(
            [child for child in ltpage if isinstance(child, LTChar)],
            self.layout[ltpage.pageid],
            getattr(self, "layout_detections", {}).get(ltpage.pageid, ()),
            region_types,
            {object_id(char) for char in code_chars | identity_chars},
        )
        caption_classes = _recover_supplementary_caption_lines(
            [child for child in ltpage if isinstance(child, LTChar)],
            region_types,
            {object_id(char) for char in code_chars | identity_chars},
        )
        recovered_region_classes.update(caption_classes)
        split_header_chars.difference_update(caption_classes)
        footnote_operators = _bridge_recovered_footnote_math(
            [child for child in ltpage if isinstance(child, LTChar)],
            recovered_region_classes,
            region_types,
            {object_id(char) for char in code_chars | identity_chars},
        )
        source_list_markers = _source_list_markers(
            [child for child in ltpage if isinstance(child, LTChar)],
            {object_id(char) for char in code_chars | identity_chars},
        )
        algorithm_displays = _algorithm_display_math_chars(
            [child for child in ltpage if isinstance(child, LTChar)],
            recovered_region_classes,
            region_types,
        )
        boundary_text_classes = _recover_detector_boundary_text(
            [child for child in ltpage if isinstance(child, LTChar)],
            self.layout[ltpage.pageid],
            region_types,
            {object_id(char) for char in code_chars | identity_chars}
            | set(toc_layout.omitted_chars)
            | set(toc_layout.page_number_chars)
            | set(toc_layout.entry_by_char),
            vflag,
        )
        excluded_chars = {object_id(char) for char in code_chars | identity_chars}
        excluded_chars.update(
            i for i, cls in recovered_region_classes.items()
            if region_types.get(cls) == "formula_prose"
        )
        display_layout = detect_display_math(
            [child for child in ltpage if isinstance(child, LTChar) and object_id(child) not in excluded_chars],
            [child for child in ltpage if isinstance(child, LTLine)],
            getattr(ltpage, "_pdf2zh_filled_rules", ()),
            detections=getattr(self, "layout_detections", {}).get(ltpage.pageid, ()),
        )
        next_region = max(region_types, default=1) + 1
        for annotation in display_layout.annotation_groups:
            region_types[next_region] = "formula_annotation"
            for char in annotation:
                recovered_region_classes[object_id(char)] = next_region
                excluded_chars.add(object_id(char))
            next_region += 1
        excluded_chars.update(display_layout.preserved_char_ids)
        geometry_groups = {}
        math_regions = {}
        layout = self.layout[ltpage.pageid]
        h, w = layout.shape
        for char in (item for item in ltpage if isinstance(item, LTChar)):
            if object_id(char) in excluded_chars:
                continue
            actual_class = recovered_region_classes.get(
                object_id(char),
                int(layout[int(np.clip(char.y0, 0, h - 1)), int(np.clip(char.x0, 0, w - 1))]),
            )
            if region_types.get(actual_class) == "plain text":
                geometry_groups.setdefault(actual_class, []).append(char)
            if not self.vfont and not self.vchar and region_types.get(actual_class) in {"plain text","figure_caption"}:
                math_regions.setdefault(actual_class,[]).append(char)
        layered_math={i for group in math_regions.values() for i in interleaved_math_ids(group)}
        filled_fractions = list(_inline_fraction_fills(
            getattr(ltpage, "_pdf2zh_fraction_candidates", ()), geometry_groups
        ))
        fraction_chars = {key for group, _ in filled_fractions for key in group}
        image_slots, relocated_images, image_classes = inline_stencil_slots(
            ltpage, geometry_groups
        )
        drawn_stencils = set()
        recovered_region_classes.update(image_classes)
        occupied_images = image_clusters(
            [item for item in ltpage if isinstance(item, LTFigure)
             and object_id(item) not in relocated_images
             and any(isinstance(child, LTImage) for child in item)]
        )
        for chars in geometry_groups.values():
            slots = definition_rows(chars)
            selected = {object_id(char) for slot in slots for char in slot.chars}
            slots += image_adjacent_prose(chars, occupied_images, excluded=selected)
            for slot in slots:
                if slot.kind == "fixed_math":
                    display_layout.preserved_char_ids.update(object_id(char) for char in slot.chars)
                    continue
                region_types[next_region] = slot.kind
                for char in slot.chars:
                    recovered_region_classes[object_id(char)] = next_region
                next_region += 1
        for child in ltpage:
            if image_slots and object_id(child) in image_slots:
                child = image_slots[object_id(child)]
            if isinstance(child, LTChar):
                if object_id(child) in toc_layout.omitted_chars and child not in code_chars:
                    continue
                cur_v = False
                layout = self.layout[ltpage.pageid]
                # ltpage.height 可能是 fig 里面的高度，这里统一用 layout.shape
                h, w = layout.shape
                # 读取当前字符在 layout 中的类别
                cx, cy = np.clip(int(child.x0), 0, w - 1), np.clip(int(child.y0), 0, h - 1)
                cls = layout[cy, cx]
                toc_entry_index = toc_layout.entry_by_char.get(object_id(child))
                child._pdf2zh_preserved_code = child in code_chars
                child._pdf2zh_preserved_identity = child in identity_chars
                if child in code_chars or child in identity_chars or object_id(child) in split_header_chars or child.get_text() in {"■", "□", "▪", "▫", "●", "○", "◆", "◇"}:
                    cls = 0
                elif toc_entry_index is not None:
                    cls = toc_class_start + toc_entry_index
                elif object_id(child) in toc_layout.page_number_chars:
                    cls = 0
                elif object_id(child) in recovered_region_classes:
                    cls = recovered_region_classes[object_id(child)]
                elif object_id(child) in boundary_text_classes:
                    cls = boundary_text_classes[object_id(child)]
                actual_cls = int(cls)
                quote = (
                    _tex_prose_quote(child, actual_cls)
                    if not self.vfont and not self.vchar
                    else None
                )
                child._pdf2zh_prose_quote = quote is not None
                child._pdf2zh_layout_class = actual_cls
                candidate_region_kind = region_types.get(actual_cls, "")
                previous_actual_cls = int(
                    getattr(xt, "_pdf2zh_layout_class", xt_cls)
                )
                logical_region_kind = region_types.get(int(xt_cls), "")
                previous_region_kind = region_types.get(
                    previous_actual_cls,
                    "",
                )
                bridge_cross_class_script = bool(sstk and pstk) and (
                    _should_bridge_cross_class_inline_script(
                        xt,
                        child,
                        sstk[-1],
                        float(pstk[-1].size),
                        previous_actual_cls,
                        actual_cls,
                        previous_region_kind,
                        candidate_region_kind,
                    )
                    or _should_bridge_formula_inline_script(
                        vstk,
                        xt,
                        child,
                        float(pstk[-1].size),
                        previous_actual_cls,
                        actual_cls,
                        logical_region_kind,
                        candidate_region_kind,
                    )
                    or _should_continue_cross_class_inline_script(
                        vstk,
                        xt,
                        child,
                        float(pstk[-1].size),
                        previous_actual_cls,
                        actual_cls,
                        logical_region_kind,
                        candidate_region_kind,
                    )
                )
                if bridge_cross_class_script:
                    # Preserve ``actual_cls`` on the glyph for later safety
                    # checks, but keep the prior logical class so this script
                    # and the following prose remain in one text segment.
                    cls = xt_cls
                    cur_v = True
                elif _should_attach_unlabelled_closing_punctuation(
                    xt, child, xt_cls, actual_cls, logical_region_kind
                ):
                    cls = xt_cls
                elif _attach_overlapping_region_punctuation(
                    xt, child, int(xt_cls), actual_cls, logical_region_kind, candidate_region_kind
                ):
                    # Small overlapping text detections can isolate only the
                    # final quote/space of a reference row. Keeping that glyph
                    # with its touching source row avoids splitting one entry
                    # into title, journal, and year paragraphs.
                    cls = xt_cls
                # Source list markers end the preceding item's reflow even
                # when the detector puts the entire list in one region.
                if object_id(child) in source_list_markers | algorithm_displays | display_layout.preserved_char_ids:
                    cls = 0
                    # The formula renderer must use the original first glyph
                    # anchor for this preserved run. A later list marker may
                    # lie left of a display in the same PDF content sequence.
                    child._pdf2zh_layout_class = 0
                # Use the final region: an oversized OCR period just outside
                # a text box can be attached to the preceding line above.
                prose_size = (
                    min(child.size, scan_sizes[cls])
                    if cls in scan_sizes and is_hidden_ocr(child)
                    else child.size
                )
                # 判定当前字符是否属于公式
                if (                                                                                        # 判定当前字符是否属于公式
                    cls == 0                                                                                # 1. 类别为保留区域
                    or getattr(child, "_pdf2zh_scan_fragment", False)
                    or getattr(child, "_pdf2zh_inline_stencils", None)
                    or object_id(child) in shallow_scripts
                    or object_id(child) in layered_math
                    or object_id(child) in footnote_operators
                    or (cls == xt_cls and len(sstk[-1].strip()) > 1 and child.size < pstk[-1].size * 0.79)  # 2. 角标字体，有 0.76 的角标和 0.799 的大写，这里用 0.79 取中，同时考虑首字母放大的情况
                    or (vflag(child.fontname, quote or child.get_text())
                        and object_id(child) not in styled_prose_chars
                        and not (not self.vfont and getattr(child, "_pdf2zh_cm_prose", False)))                                              # 3. 公式字体
                    or _is_non_horizontal_text_matrix(child.matrix)                                      # 4. 旋转文字
                    or _has_reversed_text_matrix(child.matrix)
                ):
                    cur_v = True
                if (
                    not cur_v
                    and vstk
                    and cls == xt_cls
                    and object_id(child) not in styled_prose_chars
                    and not (
                        actual_cls == int(xt_cls)
                        and any(
                            int(
                                getattr(
                                    formula_char,
                                    "_pdf2zh_layout_class",
                                    xt_cls,
                                )
                            )
                            != int(xt_cls)
                            for formula_char in vstk
                        )
                    )
                    and _should_extend_formula_run(vstk, child)
                ):
                    cur_v = True
                previous_formula = (
                    var[-1]
                    if var and varp[-1] == len(sstk) - 1
                    else None
                )
                if (
                    cur_v
                    and not vstk
                    and sstk
                    and pstk
                    and cls == xt_cls
                    and _should_absorb_trailing_formula_base(
                        xt,
                        child,
                        sstk[-1],
                        float(pstk[-1].size),
                        previous_formula,
                    )
                ):
                    base = xt.get_text()
                    sstk[-1] = _remove_absorbed_formula_base(
                        sstk[-1],
                        base,
                        previous_formula,
                        xt,
                        float(pstk[-1].size),
                        child,
                    )
                    vstk.append(xt)
                if (
                    not cur_v and vstk and vlstk and child.get_text().isdigit()
                    and cls == xt_cls and cls > 1
                ):
                    rule = vlstk[-1]
                    # Roman digits are often the only non-math glyphs of
                    # an inline fraction. Keep a denominator with the same
                    # horizontal rule and its numerator before reflow.
                    if (
                        0 < rule.linewidth < 0.15 * child.size
                        and rule.x0 - 0.1 <= (child.x0 + child.x1) / 2 <= rule.x1 + 0.1
                        and 0.25 * child.size < rule.y0 - child.y0 < 1.55 * child.size
                        and any(
                            rule.x0 - 0.1 <= (c.x0 + c.x1) / 2 <= rule.x1 + 0.1
                            and 0 < c.y0 - rule.y0 < c.size
                            for c in vstk
                        )
                    ):
                        cur_v = True
                if object_id(child) in fraction_chars:
                    cur_v = True
                # 判定括号组是否属于公式
                if not cur_v:
                    if vstk and child.get_text() == "(":
                        cur_v = True
                        vbkt += 1
                    if vbkt and child.get_text() == ")":
                        cur_v = True
                        vbkt -= 1
                if (                                                        # 判定当前公式是否结束
                    not cur_v                                               # 1. 当前字符不属于公式
                    or cls != xt_cls                                        # 2. 当前字符与前一个字符不属于同一段落
                    # or (abs(child.x0 - xt.x0) > vmax and cls != 0)        # 3. 段落内换行，可能是一长串斜体的段落，也可能是段内分式换行，这里设个阈值进行区分
                    # 禁止纯公式（代码）段落换行，直到文字开始再重开文字段落，保证只存在两种情况
                    # A. 纯公式（代码）段落（锚定绝对位置）sstk[-1]=="" -> sstk[-1]=="{v*}"
                    # B. 文字开头段落（排版相对位置）sstk[-1]!=""
                    or (sstk[-1] != "" and abs(child.x0 - xt.x0) > vmax)    # 因为 cls==xt_cls==0 一定有 sstk[-1]==""，所以这里不需要再判定 cls!=0
                ):
                    if vstk:
                        if (                                                # 根据公式右侧的文字修正公式的纵向偏移
                            not cur_v                                       # 1. 当前字符不属于公式
                            and cls == xt_cls                               # 2. 当前字符与前一个字符属于同一段落
                            and child.x0 > max([vch.x0 for vch in vstk])    # 3. 当前字符在公式右侧
                        ):
                            vfix = vstk[0].y0 - child.y0
                        formula_chars = interleaved_reading_order(vstk,layered_math)
                        vfix += formula_chars[0].y0-vstk[0].y0
                        prose_suffix = ""
                        continues_runin_prose = False
                        if not cur_v and cls == xt_cls:
                            formula_chars, prose_openers = (
                                _split_trailing_prose_openers(formula_chars)
                            )
                            prose_suffix = prose_openers
                            (
                                formula_chars,
                                prose_clause,
                                prose_clause_chars,
                            ) = _split_trailing_formula_prose_clause(
                                formula_chars,
                                paragraph_layout_class=int(
                                    pstk[-1].layout_class
                                ),
                            )
                            if prose_clause:
                                paragraph_text_chars[-1].extend(
                                    prose_clause_chars
                                )
                                prose_suffix = prose_clause + prose_suffix
                            (
                                formula_chars,
                                runin_connector,
                                runin_connector_chars,
                            ) = _split_trailing_runin_connector(
                                formula_chars,
                                paragraph_layout_class=int(
                                    pstk[-1].layout_class
                                ),
                            )
                            if runin_connector:
                                paragraph_text_chars[-1].extend(
                                    runin_connector_chars
                                )
                                prose_suffix = runin_connector + prose_suffix
                                continues_runin_prose = True
                        (
                            formula_chars,
                            closing_delimiters,
                            closing_delimiter_chars,
                        ) = _split_punctuation_only_formula_run(
                            formula_chars,
                            has_prose_context=_segment_contains_prose(sstk[-1]),
                            paragraph_layout_class=int(pstk[-1].layout_class),
                        )
                        if closing_delimiters:
                            paragraph_text_chars[-1].extend(
                                closing_delimiter_chars
                            )
                            prose_suffix = closing_delimiters + prose_suffix
                        if _segment_contains_prose(sstk[-1]):
                            before_punctuation_split = formula_chars
                            formula_chars, punctuation = (
                                _split_trailing_prose_punctuation(
                                    formula_chars
                                )
                            )
                            paragraph_text_chars[-1].extend(
                                before_punctuation_split[len(formula_chars) :]
                            )
                            prose_suffix = punctuation + prose_suffix
                        if not cur_v and cls == xt_cls:
                            formula_chars, prose_word, prose_word_chars = (
                                _split_trailing_formula_prose_word(
                                    formula_chars,
                                    has_prose_context=_segment_contains_prose(
                                        sstk[-1]
                                    ),
                                    paragraph_layout_class=int(
                                        pstk[-1].layout_class
                                    ),
                                )
                            )
                            if prose_word:
                                paragraph_text_chars[-1].extend(prose_word_chars)
                                prose_suffix = prose_word + prose_suffix
                        if (
                            sstk[-1] == ""
                            and formula_chars
                            and not continues_runin_prose
                        ):
                            xt_cls = -1 # 禁止纯公式段落（sstk[-1]=="{v*}"）的后续连接，但是要考虑新字符和后续字符的连接，所以这里修改的是上个字符的类别
                        if formula_chars:
                            sstk[-1] += f"{{v{len(var)}}}"
                            var.append(formula_chars)
                            varl.append(vlstk)
                            varf.append(vfix)
                            varp.append(len(sstk) - 1)
                        sstk[-1] += prose_suffix
                        vstk = []
                        vlstk = []
                        vfix = 0
                # 当前字符不属于公式或当前字符是公式的第一个字符
                if not vstk:
                    if cls == xt_cls:               # 当前字符与前一个字符属于同一段落
                        if child.x0 > xt.x1 + 1:    # 添加行内空格
                            sstk[-1] += " "
                        elif child.x1 < xt.x0:      # 添加换行空格并标记原文段落存在换行
                            break_offset = len(sstk[-1])
                            if (
                                not pstk[-1].break_offsets
                                or pstk[-1].break_offsets[-1] != break_offset
                            ):
                                pstk[-1].break_offsets.append(break_offset)
                            preceding_formula_text = ""
                            formula_match = re.search(
                                r"\{v(\d+)\}\s*$",
                                sstk[-1],
                            )
                            if (
                                formula_match is not None
                                and int(formula_match.group(1)) < len(var)
                            ):
                                preceding_formula_text = "".join(
                                    char.get_text()
                                    for char in var[
                                        int(formula_match.group(1))
                                    ]
                                )
                            if _should_insert_reconstructed_line_space(
                                sstk[-1],
                                child.get_text(),
                                preceding_formula_text,
                            ):
                                sstk[-1] += " "
                            pstk[-1].brk = True
                    else:                           # 根据当前字符构建一个新的段落
                        sstk.append("")
                        paragraph_text_chars.append([])
                        pstk.append(
                            Paragraph(
                                child.y0,
                                child.x0,
                                child.x0,
                                child.x0,
                                child.y0,
                                child.y1,
                                prose_size,
                                False,
                                page_id=ltpage.pageid,
                                layout_class=int(cls),
                                region_kind=region_types.get(int(cls), ""),
                            )
                        )
                if not cur_v:                                               # 文字入栈
                    if (                                                    # 根据当前字符修正段落属性
                        prose_size > pstk[-1].size                          # 1. 当前字符比段落字体大
                        or len(sstk[-1].strip()) == 1                       # 2. 当前字符为段落第二个文字（考虑首字母放大的情况）
                    ) and child.get_text() != " ":                          # 3. 当前字符不是空格
                        pstk[-1].y -= prose_size - pstk[-1].size            # 修正段落初始纵坐标，假设两个不同大小字符的上边界对齐
                        pstk[-1].size = prose_size
                    sstk[-1] += quote or child.get_text()
                    paragraph_text_chars[-1].append(child)
                else:                                                       # 公式入栈
                    if (                                                    # 根据公式左侧的文字修正公式的纵向偏移
                        not vstk                                            # 1. 当前字符是公式的第一个字符
                        and cls == xt_cls                                   # 2. 当前字符与前一个字符属于同一段落
                        and child.x0 > xt.x0                                # 3. 前一个字符在公式左侧
                    ):
                        vfix = child.y0 - xt.y0
                    vstk.append(child)
                # 更新段落边界，因为段落内换行之后可能是公式开头，所以要在外边处理
                pstk[-1].x0 = min(pstk[-1].x0, child.x0)
                pstk[-1].x1 = max(pstk[-1].x1, child.x1)
                pstk[-1].y0 = min(pstk[-1].y0, child.y0)
                pstk[-1].y1 = max(pstk[-1].y1, child.y1)
                # 更新上一个字符
                xt = child
                xt_cls = cls
            elif isinstance(child, LTFigure):   # 图表
                pass
            elif isinstance(child, LTLine):     # 线条
                layout = self.layout[ltpage.pageid]
                # ltpage.height 可能是 fig 里面的高度，这里统一用 layout.shape
                h, w = layout.shape
                # 读取当前线条在 layout 中的类别
                cx, cy = np.clip(int(child.x0), 0, w - 1), np.clip(int(child.y0), 0, h - 1)
                cls = layout[cy, cx]
                if object_id(child) in display_layout.line_ids:
                    lstk.append(child)
                elif vstk and cls == xt_cls:      # 公式线条
                    vlstk.append(child)
                else:                           # 全局线条
                    lstk.append(child)
            else:
                pass
        # 处理结尾
        if vstk:    # 公式出栈
            formula_chars = interleaved_reading_order(vstk,layered_math)
            vfix += formula_chars[0].y0-vstk[0].y0
            prose_suffix = ""
            (
                formula_chars,
                closing_delimiters,
                closing_delimiter_chars,
            ) = _split_punctuation_only_formula_run(
                formula_chars,
                has_prose_context=_segment_contains_prose(sstk[-1]),
                paragraph_layout_class=int(pstk[-1].layout_class),
            )
            if closing_delimiters:
                paragraph_text_chars[-1].extend(closing_delimiter_chars)
                prose_suffix = closing_delimiters
            (
                formula_chars,
                prose_clause,
                prose_clause_chars,
            ) = _split_trailing_formula_prose_clause(
                formula_chars,
                paragraph_layout_class=int(pstk[-1].layout_class),
            )
            if prose_clause:
                paragraph_text_chars[-1].extend(prose_clause_chars)
                prose_suffix = prose_clause + prose_suffix
            if _segment_contains_prose(sstk[-1]):
                before_punctuation_split = formula_chars
                formula_chars, punctuation_suffix = (
                    _split_trailing_prose_punctuation(formula_chars)
                )
                paragraph_text_chars[-1].extend(
                    before_punctuation_split[len(formula_chars) :]
                )
                prose_suffix = punctuation_suffix + prose_suffix
            formula_chars, prose_word, prose_word_chars = (
                _split_trailing_formula_prose_word(
                    formula_chars,
                    has_prose_context=_segment_contains_prose(sstk[-1]),
                    paragraph_layout_class=int(pstk[-1].layout_class),
                )
            )
            if prose_word:
                paragraph_text_chars[-1].extend(prose_word_chars)
                prose_suffix = prose_word + prose_suffix
            if formula_chars:
                sstk[-1] += f"{{v{len(var)}}}"
                var.append(formula_chars)
                varl.append(vlstk)
                varf.append(vfix)
                varp.append(len(sstk) - 1)
            sstk[-1] += prose_suffix
        if filled_fractions:
            for run, lines in zip(var, varl):
                members = {object_id(c) for c in run}
                for group, rule in filled_fractions:
                    if group <= members:
                        lines.append(rule)
        for index, paragraph in enumerate(pstk):
            if paragraph.layout_class <= 1:
                continue
            sstk[index], offsets = normalize_source_wraps(
                sstk[index],
                paragraph.break_offsets,
                getattr(self, "source_spelling", None),
            )
            paragraph.break_offsets = list(offsets)
        if not self.vfont and not self.vchar:
            _bridge_image_row_words(sstk, pstk, getattr(self, "source_spelling", None))
            _join_column_label_endings(sstk, pstk, float(ltpage.width))
            _reunite_short_column_leadins(sstk,pstk,float(ltpage.width))
        _merge_split_radical_numbers(
            sstk, var, varl, varp, paragraph_text_chars
        )
        _merge_overlapping_split_math_islands(
            sstk,
            var,
            varp,
            paragraph_text_chars,
        )
        _release_chemical_direction_qualifiers(
            sstk,
            var,
            varp,
            paragraph_text_chars,
        )
        if not self.vfont and not self.vchar:
            _release_publisher_connectors(sstk, var, varp, pstk)
        if str(getattr(self.translator, "lang_in", "")).lower() == "ru" and str(
            getattr(self.translator, "lang_out", "")
        ).lower().startswith("zh"):
            _release_inflected_symbols(sstk, var, varp, pstk)
        _release_parenthetical_prose_articles(sstk, var, varp, paragraph_text_chars)
        _release_private_punctuation_articles(sstk, var, varp, pstk, paragraph_text_chars)
        _release_formula_prose_suffixes(sstk, var, varp, pstk, paragraph_text_chars)
        if not self.vfont and not self.vchar:
            _split_state_descriptions(sstk, var, varp, varf, varl, pstk, paragraph_text_chars)
        _release_inline_prose_closers(sstk, var, varp, pstk, paragraph_text_chars)
        _merge_encoded_formula_gaps(sstk, var, varp, pstk, paragraph_text_chars, varl)
        _release_formula_case_explanations(sstk, var, varp, pstk, paragraph_text_chars)
        if not self.vfont and not self.vchar:
            _release_reference_number_labels(sstk, var, varl, varp, pstk, paragraph_text_chars, body_fonts)
            while _merge_adjacent_reference_tail_lines(sstk,var,varp,pstk,paragraph_text_chars):
                pass
            _release_tex_accented_prose_words(sstk, var, varp, pstk, paragraph_text_chars)
            _release_reference_prose_fragments(sstk, var, varp, pstk, paragraph_text_chars)
            _release_standalone_prose_periods(sstk, var, varp, pstk, paragraph_text_chars)
            _restore_drawn_uri_underscores(
                sstk, pstk, paragraph_text_chars, lstk,
                getattr(self, "source_uri_links", {}).get(ltpage.pageid, ()),
            )
            _restore_wrapped_source_uris(
                sstk, pstk, paragraph_text_chars,
                getattr(self, "source_uri_links", {}).get(ltpage.pageid, ()),
            )
        _release_caption_prose_delimiters(sstk, var, varp, pstk)
        _release_caption_title_words(sstk, var, varp, pstk, paragraph_text_chars)
        _release_bold_chemical_names(sstk, var, varp, pstk, paragraph_text_chars)
        _split_parenthetical_variable_definitions(
            sstk, var, varl, varf, varp, pstk, paragraph_text_chars
        )
        _split_inline_formula_items(
            sstk, var, varl, varf, varp, pstk, paragraph_text_chars
        )
        if not self.vfont and not self.vchar:
            _join_group_membership(sstk, var, varp, pstk, paragraph_text_chars)
            _release_runin_labels(sstk, var, varp, pstk, paragraph_text_chars)
            _join_wrapped_cell_text(sstk, varp, pstk, paragraph_text_chars)
            _release_error_axis_prefixes(sstk,var,varp,pstk,paragraph_text_chars)
            _join_compound_math_subjects(sstk,var,varl,varf,varp,pstk)
            _join_inline_note_math(
                sstk, var, varl, varf, varp, pstk, paragraph_text_chars
            )
        _recover_author_information_affiliations(sstk, var, varp, pstk)
        if not self.vfont and not self.vchar:
            _join_split_affiliation_rows(sstk,pstk)
            _recover_numbered_institutions(sstk,pstk,var,varp)
        publications = {}
        if sum(bool(re.search(r"\.\s+(?:19|20)\d\d[a-z]?\.\s+",s)) for s in sstk) >= 3:
            publication_formulas=["".join(ch.get_text() for ch in run) for run in var]
            publications={
                i: recs for i,(s,p) in enumerate(zip(sstk,pstk))
                if p.region_kind=="plain text" and (recs:=proceedings_records(s,publication_formulas))
            }
            if len(publications)<3:
                publications.clear()
        for pid,(source, paragraph) in enumerate(zip(sstk, pstk)):
            if pid in publications:
                paragraph.bibliography_parts = _styled_bibliography_parts(
                    source, paragraph, var, publications[pid]
                )
                continue
            if publications and paragraph.region_kind=="plain text" and source.strip():
                split=proceedings_fragment(
                    source,publication_formulas,
                    at_top=paragraph.y1>0.75*ltpage.height,
                    at_bottom=paragraph.y0<0.25*ltpage.height,
                )
                if split:
                    kind,left,right=split
                    if kind=="metadata":
                        paragraph.bibliography_parts=(SegmentPart(ROLE_PRESERVE,source),)
                    else:
                        paragraph.bibliography_parts=(
                            SegmentPart(ROLE_PRESERVE,source[:left]),
                            SegmentPart(ROLE_TRANSLATE,source[left:right]),
                            SegmentPart(ROLE_PRESERVE,source[right:]),
                        )
                        if kind in {"head","tail"}:
                            paragraph.proceedings_edge=split
                    continue
            if (source.count("{v") >= 3 and (
                source.count(").") >= 3 or re.match(r"^\[\d{1,3}\]\s+[A-Z]\.",source)
            )) or (
                source.count("“")>=2 and source.count("{v")>=2
                and len(re.findall(r"\.\s+(?:18|19|20)\d\d\.\s",source))>=3
            ):
                paragraph.bibliography_parts = _styled_bibliography_parts(
                    source, paragraph, var
                )
        _release_prose_slash_connectives(sstk, var, varp, pstk)
        _repair_leading_whitespace_anchors(sstk, pstk, var, paragraph_text_chars)
        for paragraph in pstk:
            if paragraph.region_kind == "toc_entry":
                entry = toc_layout.entries[paragraph.layout_class - toc_class_start]
                paragraph.x1 = entry.x1
                paragraph.y0 = entry.y0
                paragraph.y1 = entry.y1
                paragraph.brk = True
        # Occasionally the source itself wraps a destination number onto the
        # next line at the left margin.  Keep that baseline while restoring the
        # page-number column established by the surrounding contents rows.
        toc_numbers = {
            object_id(char): entry
            for entry in toc_layout.entries
            for char in entry.page_number
        }
        for formula, paragraph_id in zip(var, varp):
            if formula and all(object_id(char) in toc_numbers for char in formula):
                entry = toc_numbers[object_id(formula[0])]
                shift = entry.page_right - max(char.x1 for char in entry.page_number)
                pstk[paragraph_id].x += shift
                pstk[paragraph_id].x0 += shift
                pstk[paragraph_id].x1 += shift
        if not self.vfont:
            _split_formula_prose_boundaries(
                sstk,
                var,
                varl,
                varf,
                varp,
                pstk,
                theorem_only=not _supports_scientific_translation(self.translator),
            )
        if not self.vfont:
            if not self.vchar:
                _restore_split_prose_suffixes(
                    sstk,pstk,var,varp,paragraph_text_chars,getattr(self,"source_spelling",None)
                )
                _group_layered_products(sstk,pstk,var,varp,varl,text_glyphs)
                attach_leading_math_accents(sstk,pstk,var,varp,varl)
                assemble_inline_integrals(sstk,pstk,var,varp,varl,text_glyphs)
                assemble_layered_definitions(sstk,pstk,var,varp,varl,text_glyphs)
                assemble_indexed_expressions(sstk,pstk,var,varp,varl,text_glyphs)
                assemble_split_roots(sstk,pstk,var,varp,varl,text_glyphs)
                attach_variable_accents(
                    getattr(ltpage,"_pdf2zh_fraction_candidates",()),sstk,pstk,var,varp,varf,
                    varl,paragraph_text_chars,text_glyphs,
                )
                attach_vector_state_bars(
                    getattr(ltpage,"_pdf2zh_vertical_candidates",()),
                    sstk,pstk,var,varp,varl,text_glyphs,
                )
                _release_reference_opening_quotes(sstk,var,varp,pstk,paragraph_text_chars)
            _release_standalone_italic_headings(sstk, var, varp, pstk)
            attach_bitmap_overlines(lstk,var,varl,varp,sstk)
            _attach_stacked_formula_rules(
                getattr(ltpage, "_pdf2zh_fraction_candidates", ()), var, varl, varp, pstk
            )
        _expand_subsection_title_bounds(sstk, pstk, float(ltpage.width))
        log.debug("\n==========[VSTACK]==========\n")
        for id, v in enumerate(var):  # 计算公式宽度
            anchor_x, l = _formula_horizontal_geometry(v)
            for rule in varl[id]:
                left=getattr(rule,"_pdf2zh_state_left",anchor_x)
                if left<anchor_x:
                    l+=anchor_x-left
                    anchor_x=left
            if (
                scan_background is not None
                and all(is_hidden_ocr(ch) for ch in v)
                and any(
                    getattr(ch, "_pdf2zh_scan_fragment", False)
                    or getattr(ch, "_pdf2zh_noisy_scan_em", None) for ch in v
                )
            ):
                # Reserve the actual clipping width, including overhanging
                # script ink, so neighbouring translated text stays clear.
                clip = scan_text_bounds(v, scan_background, fragment=True)
                anchor_x = clip[0]
                l = max(l, clip[2] - clip[0])
            log.debug(f'< {l:.1f} {v[0].x0:.1f} {v[0].y0:.1f} {v[0].cid} {v[0].fontname} {len(varl[id])} > v{id} = {"".join([ch.get_text() for ch in v])}')
            vx0.append(anchor_x)
            vlen.append(l)

        formula_texts = [
            "".join(ch.get_text() for ch in value) for value in var
        ]
        measurement_values = {
            f"{{v{index}}}": value for index, value in enumerate(formula_texts)
        }
        for paragraph_id, context in _collect_formula_annotation_contexts(pstk, var).items():
            pstk[paragraph_id].formula_annotation_context = context
        running_headers = _classify_running_header_regions(
            sstk,
            pstk,
            page_width=float(ltpage.width),
            page_height=float(ltpage.height),
        )
        if running_headers:
            log.debug("Running-header segments preserved: %s", running_headers)
        hidden_formula_probes = {
            formula_id
            for formula_id, value in enumerate(var)
            if _is_hidden_glyph_repertoire_probe(value, float(ltpage.width))
        }
        italic_candidates = (
            _collect_translatable_italic_runs(var, varp, pstk, sstk)
            if _supports_scientific_translation(self.translator) and not self.vfont
            else {}
        )
        _join_wrapped_italic_terms(sstk, var, varp, pstk, italic_candidates)
        _restore_italic_affiliation_layout(sstk, var, pstk, italic_candidates, float(ltpage.height))
        reference_title_italic_candidates = (
            _collect_reference_title_italic_runs(var, varp, pstk, sstk)
            if _supports_scientific_translation(self.translator) and not self.vfont
            else {}
        )
        if italic_candidates:
            log.debug("Translatable italic formula runs: %s", italic_candidates)
        if reference_title_italic_candidates:
            log.debug(
                "Translatable italic reference titles: %s",
                reference_title_italic_candidates,
            )
        readonly_formula_contexts = (
            _collect_readonly_formula_contexts(
                var,
                varl,
                varp,
                pstk,
                sstk,
                italic_candidates,
            )
            if _supports_scientific_translation(self.translator)
            else {}
        )
        if readonly_formula_contexts:
            log.debug(
                "Read-only inline formula contexts selected: %s",
                sorted(readonly_formula_contexts),
            )

        side_captions = {}
        if (
            _supports_scientific_translation(self.translator)
            and str(getattr(self.translator,"lang_out","")).lower().startswith("zh")
            and not self.vfont and not self.vchar
        ):
            for idx, source in enumerate(sstk):
                single = re.fullmatch(r"\s*\{v(\d+)\}\s*",source)
                if not single:
                    continue
                token = int(single[1])
                if token >= len(var) or varl[token]:
                    continue
                caption = _rotated_table_caption(var[token])
                if caption:
                    side_captions[idx] = (caption,source)
                    sstk[idx] = caption.text
                    pstk[idx].region_kind = "table_caption"
        if preview_only:
            return PageLayoutDraft(
                ltpage=ltpage,
                page_id=int(ltpage.pageid),
                page_xref=int(page_xref),
                width=float(ltpage.width),
                height=float(ltpage.height),
                sstk=list(sstk),
                pstk=pstk,
                var=var,
                varl=varl,
                varf=varf,
                varp=varp,
                vlen=vlen,
                lstk=lstk,
                formula_texts=formula_texts,
                italic_candidates=italic_candidates,
                readonly_formula_contexts=readonly_formula_contexts,
                fontid=dict(getattr(self, "fontid", {})),
                fontmap=dict(getattr(self, "fontmap", {})),
                overrides=[],
            )

        ############################################################
        # B. 段落翻译
        log.debug("\n==========[SSTACK]==========\n")
        source_sstk = list(sstk)
        replacement_map: dict[str, tuple[int, str]] = {}
        if overrides:
            sstk, replacement_map = self._mask_fragment_overrides(
                sstk,
                overrides,
                int(ltpage.pageid),
            )
        options = dict(
            formula_texts=formula_texts,
            page_width=ltpage.width,
            page_height=ltpage.height,
            italic_candidates=italic_candidates,
            readonly_formula_contexts=readonly_formula_contexts,
            reference_title_italic_candidates=reference_title_italic_candidates,
        )
        pool = getattr(self, "ultrafast_pool", None)
        if pool is None:
            news = self._translate_planned_segments(sstk, pstk, **options)
        elif pool.collecting:
            pool.submit(sstk, pstk, self._translate_planned_segments, options)
            return ""
        else:
            news = pool.take(sstk)
        if replacement_map:
            news = self._restore_fragment_overrides(news, replacement_map)
        if len(source_sstk) != len(news):
            raise ValueError("continuation translation changed segment count")
        if str(getattr(self.translator,"lang_out","")).lower().startswith("zh"):
            news = [
                normalize_scientific_reflow(source, target, measurement_values)
                for source,target in zip(source_sstk,news,strict=True)
            ]
            if not self.vfont and not self.vchar:
                self._square_lattice_terminology = align_square_lattice_terms(
                    source_sstk, news, established=getattr(self, "_square_lattice_terminology", False)
                )
                align_wrapped_comparisons(source_sstk, news, pstk)
                align_reviewed_work(
                    source_sstk, news, pstk, formula_texts, getattr(self, "_reviewed_titles", {})
                )
        _restore_caption_footnote_anchors(
            source_sstk, news, pstk, var, varp, paragraph_text_chars
        )
        if not self.vfont and not self.vchar:
            _restore_enclosed_state_labels(source_sstk,news,var,varp,paragraph_text_chars)
            _restore_split_math_symbols(
                source_sstk, news, var, varp, paragraph_text_chars, varl, vx0, vlen, varf
            )
            _join_wrapped_method_names(source_sstk, news, var, varl, varp, vlen)
            # Attach the line to the reflowed comma only after translation.
            # The original fill is suppressed only when this rule is drawn.
            dashes = _reference_byline_rules(
                getattr(ltpage, "_pdf2zh_fraction_candidates", ()), source_sstk,
                news, paragraph_text_chars,
            )
            for pid, start, comma, rule in reversed(list(dashes)):
                news[pid] = news[pid][:start] + f"{{v{len(var)}}}" + news[pid][start+1:]
                var.append([comma])
                varl.append([rule])
                varp.append(pid)
                varf.append(0)
                vx0.append(rule.pts[0][0])
                vlen.append(comma.x1-rule.pts[0][0])
        self._record_reflowed_uri_prose(ltpage.pageid, source_sstk, news, pstk)

        ############################################################
        # C. 新文档排版
        def raw_string(fcur: str, cstk: str):  # 编码字符串
            if fcur == self.noto_name:
                return "".join(["%04x" % self.noto.has_glyph(ord(c)) for c in cstk])
            elif fcur == getattr(self, "latin_name", None):
                return "".join("%04x" % self.latin.has_glyph(ord(c)) for c in cstk)
            elif fcur == getattr(self, "extended_latin_name", None):
                return "".join("%04x" % self.extended_latin.has_glyph(ord(c)) for c in cstk)
            elif isinstance(self.fontmap[fcur], PDFCIDFont):  # 判断编码长度
                return "".join(["%04x" % ord(c) for c in cstk])
            else:
                return "".join(["%02x" % ord(c) for c in cstk])

        def text_font_and_advance(
            character: str,
            font_size: float,
        ) -> tuple[str, float]:
            script = _missing_script_digit(character, self.noto, getattr(self, "latin", None), getattr(self, "extended_latin", None))
            if script:
                character = script[0]
                font_size *= script[1]
            font_name = None
            try:
                if (
                    ord(character) < 256
                    and self.fontmap["tiro"].to_unichr(ord(character)) == character
                ):
                    font_name = "tiro"
            except Exception:
                pass
            if font_name is None:
                font_name = self.noto_name
                latin = getattr(self, "latin", None)
                if (
                    not self.noto.has_glyph(ord(character))
                    and latin is not None
                    and latin.has_glyph(ord(character))
                ):
                    font_name = self.latin_name
                elif (
                    not self.noto.has_glyph(ord(character))
                    and getattr(self, "extended_latin", None) is not None
                    and self.extended_latin.has_glyph(ord(character))
                ):
                    font_name = self.extended_latin_name
            if font_name == self.noto_name:
                advance = self.noto.char_lengths(character, font_size)[0]
            elif font_name == getattr(self, "latin_name", None):
                advance = self.latin.char_lengths(character, font_size)[0]
            elif font_name == getattr(self, "extended_latin_name", None):
                advance = self.extended_latin.char_lengths(character, font_size)[0]
            else:
                advance = self.fontmap[font_name].char_width(ord(character)) * font_size
            return font_name, advance

        def formula_advance(marker: str) -> float:
            match = _FORMULA_MARKER_RE.fullmatch(marker)
            if match is None:
                return 0.0
            try:
                formula_id = int(match.group(1).replace(" ", ""))
                if formula_id in hidden_formula_probes:
                    return 0.0
                advance = vlen[formula_id]
                if (
                    var[formula_id][-1].get_text()
                    and unicodedata.category(var[formula_id][-1].get_text()[0])
                    in ["Lm", "Mn", "Sk"]
                ):
                    advance -= var[formula_id][-1].width
                return advance
            except (IndexError, TypeError, ValueError):
                return 0.0

        def measure_line_break_unit(
            unit: LineBreakUnit,
            font_size: float,
            initial_italic: bool,
        ) -> float:
            cursor = 0.0
            visual_extent = 0.0
            measured_italic = initial_italic
            for atom in unit.atoms:
                if atom.kind == "style":
                    style_match = ITALIC_TAG_RE.fullmatch(atom.text)
                    if style_match is not None:
                        measured_italic = style_match.group(2) == "BEGIN"
                    continue
                if atom.kind == "newline":
                    break
                if atom.kind == "formula":
                    cursor += formula_advance(atom.text)
                    visual_extent = max(visual_extent, cursor)
                    continue
                for character in atom.text:
                    _, advance = text_font_and_advance(character, font_size)
                    cursor += advance
                    visual_extent = max(
                        visual_extent,
                        cursor
                        + (ITALIC_SHEAR * font_size if measured_italic else 0.0),
                    )
            return visual_extent

        # 根据目标语言获取默认行距
        LANG_LINEHEIGHT_MAP = {
            "zh-cn": 1.4, "zh-tw": 1.4, "zh-hans": 1.4, "zh-hant": 1.4, "zh": 1.4,
            "ja": 1.1, "ko": 1.2, "en": 1.2, "ar": 1.0, "ru": 0.8, "uk": 0.8, "ta": 0.8
        }
        default_line_height = LANG_LINEHEIGHT_MAP.get(self.translator.lang_out.lower(), 1.1) # 小语种默认1.1
        _x, _y = 0, 0
        ops_list = []
        scan_background = getattr(self, "scan_backgrounds", {}).get(ltpage.pageid)
        scan_masks: list[str] = []

        def gen_op_line(x, y, xlen, ylen, linewidth, ink=""):
            if ink and not ylen:
                return f"ET q {ink} {x:f} {y-linewidth/2:f} {xlen:f} {linewidth:f} re f Q BT "
            return f"ET q 1 0 0 1 {x:f} {y:f} cm [] 0 d 0 J {linewidth:f} w 0 0 m {xlen:f} {ylen:f} l S Q BT "

        table_limits = _table_label_right_limits(source_sstk, pstk, formula_texts, ltpage)
        for id, new in enumerate(news):
            if id in side_captions:
                caption, original_marker = side_captions[id]
                rotated = _caption_text_op(caption,new,self.noto,self.noto_name)
                if rotated:
                    ops_list.append(rotated)
                    continue
                new = original_marker
            source_chars = list(paragraph_text_chars[id])
            for formula_chars, paragraph_id in zip(var, varp):
                if paragraph_id == id:
                    source_chars.extend(formula_chars)
            scanned_paragraph = (
                scan_background is not None
                and bool(source_chars)
                and all(is_hidden_ocr(char) for char in source_chars)
            )
            if scanned_paragraph:
                if "".join(new.split()) == "".join(source_sstk[id].split()):
                    # The scan already contains protected headers, page numbers,
                    # and untranslated text. Its hidden OCR must stay hidden.
                    continue
                scan_masks.append(scan_line_mask_ops(source_chars, scan_background))
            new = add_cjk_latin_spacing(new)
            x: float = pstk[id].x                       # 段落初始横坐标
            y: float = pstk[id].y                       # 段落初始纵坐标
            x0: float = pstk[id].x0                     # 段落左边界
            x1: float = pstk[id].x1                     # 段落右边界
            height: float = pstk[id].y1 - pstk[id].y0   # 段落高度
            size: float = pstk[id].size                 # 段落字体大小
            if (pstk[id].region_kind=="table_cell" and sstk[id].strip()=="Ref."
                    and new.strip()=="参考文献" and 0<x1-x0<3.5*size):
                new="文献"
            brk: bool = pstk[id].brk                    # 段落换行标记
            postal = getattr(pstk[id], "postal_row", False)
            centered_line = pstk[id].region_kind in {"publication_dates","centered_affiliation"}
            comparison = getattr(source_chars[0], "_pdf2zh_comparison_cell", None) if source_chars else None
            if (
                comparison and pstk[id].region_kind == "table_cell"
                and re.search(r"[\u3400-\u9fff]", new)
                and all(getattr(c, "_pdf2zh_comparison_cell", None) == comparison for c in source_chars)
                and not any(t in new for t in ("{v", "[[PDF2ZH_", "\r", "\n"))
            ):
                left, right, baseline = comparison
                length = sum(text_font_and_advance(c, size)[1] for c in new)
                if length <= (right-left) * 1.08:
                    x = x0 = left
                    x1 = right
                    y = baseline
                    centered_line = True
            if (
                pstk[id].region_kind=="title" and ltpage.pageid==0
                and y>0.62*ltpage.height and x-x0>size
                and self.translator.lang_out.lower().startswith("zh")
                and not any(t in new for t in ("{v","[[PDF2ZH_","\r","\n"))
                and _centered_paper_title(source_chars,size,float(ltpage.width))
                and sum(text_font_and_advance(c,size)[1] for c in new)<=x1-x0
            ):
                # A short first row is centered, not a paragraph indent.
                # A single translated line may occupy the full source span.
                x=x0
                centered_line=True
            if postal:
                # A centered two-line address can become a single line in
                # Chinese. Allow the width of the verified address block
                # before scaling an individual short row.
                peers = [p for p in pstk if getattr(p, "postal_row", False)]
                x0 = x = min(p.x0 for p in peers)
                x1 = max(p.x1 for p in peers)
                brk = height >= 1.8 * size
            elif centered_line:
                brk = False
            cstk: str = ""                              # 当前文字栈
            fcur: str = None                            # 当前字体 ID
            lidx = 0                                    # 记录换行次数
            tx = x
            fcur_ = fcur
            ptr = 0
            italic_active = False
            target_right = x0
            log.debug(f"< {y} {x} {x0} {x1} {size} {brk} > {sstk[id]} | {new}")

            if pstk[id].region_kind == "title" and self.translator.lang_out.lower() in {
                "zh",
                "zh-cn",
                "zh-tw",
                "zh-hans",
                "zh-hant",
            }:
                new = _rebalance_cjk_title_orphan(
                    new,
                    line_capacity=x1 - x0 + 0.1 * size,
                    character_advance=lambda character: text_font_and_advance(
                        character,
                        size,
                    )[1],
                )

            ops_vals: list[dict] = []
            units = iter_line_break_units(new)
            if "{v" in new:
                units = keep_measurements_together(
                    units,
                    (m.span() for m in measured_quantity_matches(new, measurement_values)),
                )
            line_break_units = {unit.start: unit for unit in units}
            if (
                brk
                and abs(x - x0) < 0.1
                and 1.6 * size <= height <= 4.8 * size
                and re.match(r"^\s*(?:\[S?\d+\]|\d+\.)\s+", new)
                and re.search(r"\b(?:19|20)\d{2}\b", new)
                and re.search(r"[\u3400-\u9fff]", new)
                and not any(
                    atom.kind in {"style", "formula", "newline"}
                    for unit in line_break_units.values()
                    for atom in unit.atoms
                )
            ):
                size = _compact_reference_size(
                    [measure_line_break_unit(u, size, False) for u in line_break_units.values()],
                    size=size,
                    width=x1 - x0,
                    height=height,
                    default_line_height=default_line_height,
                )

            while ptr < len(new):
                break_unit = line_break_units.get(ptr)
                if (
                    brk
                    and break_unit is not None
                    and not any(
                        atom.kind == "newline" for atom in break_unit.atoms
                    )
                    and x > x0 + 0.01
                ):
                    unit_extent = measure_line_break_unit(
                        break_unit,
                        size,
                        italic_active,
                    )
                    line_capacity = x1 - x0 + 0.1 * size
                    if _should_pre_wrap_line_break_unit(
                        break_unit,
                        current_x=x,
                        unit_extent=unit_extent,
                        right_limit=x1 + 0.1 * size,
                        line_capacity=line_capacity,
                    ):
                        if cstk:
                            ops_vals.append({
                                "type": OpType.TEXT,
                                "font": fcur,
                                "size": size,
                                "x": tx,
                                "dy": 0,
                                "rtxt": raw_string(fcur, cstk),
                                "lidx": lidx,
                                "italic": italic_active,
                            })
                            cstk = ""
                        x = x0
                        lidx += 1
                        fcur = None
                italic_tag = ITALIC_TAG_RE.match(new, ptr)
                if italic_tag is not None:
                    if cstk:
                        ops_vals.append({
                            "type": OpType.TEXT,
                            "font": fcur,
                            "size": size,
                            "x": tx,
                            "dy": 0,
                            "rtxt": raw_string(fcur, cstk),
                            "lidx": lidx,
                            "italic": italic_active,
                        })
                        cstk = ""
                    italic_active = italic_tag.group(2) == "BEGIN"
                    ptr = italic_tag.end()
                    fcur = None
                    continue
                if new.startswith(ITALIC_TAG_PREFIX, ptr):
                    # Internal markup must never leak into the rendered PDF.
                    if cstk:
                        ops_vals.append({
                            "type": OpType.TEXT,
                            "font": fcur,
                            "size": size,
                            "x": tx,
                            "dy": 0,
                            "rtxt": raw_string(fcur, cstk),
                            "lidx": lidx,
                            "italic": italic_active,
                        })
                        cstk = ""
                    marker_end = new.find("]]", ptr)
                    ptr = len(new) if marker_end < 0 else marker_end + 2
                    italic_active = False
                    fcur = None
                    continue
                if new[ptr] in "\r\n":
                    if cstk:
                        ops_vals.append({
                            "type": OpType.TEXT,
                            "font": fcur,
                            "size": size,
                            "x": tx,
                            "dy": 0,
                            "rtxt": raw_string(fcur, cstk),
                            "lidx": lidx,
                            "italic": italic_active,
                        })
                        cstk = ""
                    if new[ptr] == "\r" and ptr + 1 < len(new) and new[ptr + 1] == "\n":
                        ptr += 1
                    ptr += 1
                    x = x0
                    lidx += 1
                    fcur = None
                    continue
                vy_regex = re.match(
                    r"\{\s*v([\d\s]+)\}", new[ptr:], re.IGNORECASE
                )  # 匹配 {vn} 公式标记
                mod = 0  # 文字修饰符
                script = None
                if vy_regex:  # 加载公式
                    ptr += len(vy_regex.group(0))
                    try:
                        vid = int(vy_regex.group(1).replace(" ", ""))
                        if vid in hidden_formula_probes:
                            continue
                        adv = vlen[vid]
                    except Exception:
                        continue  # 翻译器可能会自动补个越界的公式标记
                    mod = _right_modifier_advance(var[vid])
                else:  # 加载文字
                    ch = new[ptr]
                    script = _missing_script_digit(ch, self.noto, getattr(self, "latin", None), getattr(self, "extended_latin", None))
                    fcur_, adv = text_font_and_advance(ch, size)
                    ptr += 1
                visual_end = x + adv + (
                    ITALIC_SHEAR * size if italic_active and not vy_regex else 0.0
                )
                target_right = max(target_right, visual_end)
                right_limit = x1 + (
                    size
                    if not vy_regex and ch in CJK_PROHIBITED_LINE_START
                    else 0.1 * size
                )
                if (                                # 输出文字缓冲区
                    fcur_ != fcur                   # 1. 字体更新
                    or script is not None
                    or vy_regex                     # 2. 插入公式
                    or visual_end > right_limit     # 3. 到达右边界（含斜体右悬伸）
                ):
                    if cstk:
                        ops_vals.append({
                            "type": OpType.TEXT,
                            "font": fcur,
                            "size": size,
                            "x": tx,
                            "dy": 0,
                            "rtxt": raw_string(fcur, cstk),
                            "lidx": lidx,
                            "italic": italic_active,
                        })
                        cstk = ""
                if brk and visual_end > right_limit:  # 到达右边界且原文段落存在换行
                    x = x0
                    lidx += 1
                if vy_regex:  # 插入公式
                    # A wrapped inline formula may begin a new target line after
                    # ``fcur`` has been reset.  Its source baseline correction is
                    # still required; otherwise a subscript becomes a detached
                    # baseline glyph merely because translation changed wrapping.
                    fix = varf[vid]
                    if (
                        pstk[id].region_kind == "table_footnote"
                        and new.strip() == f"{{v{vid}}}"
                        and all(ch.get_text().isdigit() for ch in var[vid])
                    ):
                        # The label is a standalone paragraph with its own
                        # raised baseline. Do not apply the rise twice.
                        fix = 0
                    if scanned_paragraph and all(is_hidden_ocr(char) for char in var[vid]):
                        # OCR fonts are often unembedded or have unusable glyph
                        # codes. Move the exact original scan fragment instead.
                        bounds = scan_text_bounds(var[vid], scan_background, fragment=True)
                        ops_vals.append({
                            "type": OpType.SCANNED_FRAGMENT,
                            "bounds": bounds,
                            "x": x + bounds[0] - vx0[vid],
                            "dy": fix + bounds[1] - var[vid][0].y0,
                            "lidx": lidx,
                        })
                    for vch in var[vid]:  # 排版公式字符
                        if getattr(vch, "_pdf2zh_inline_stencils", None):
                            ops_vals.append({
                                "type": OpType.INLINE_STENCIL,
                                "glyph": vch,
                                "x": x + vch.x0 - vx0[vid],
                                "dy": fix + vch.y0 - var[vid][0].y0,
                                "lidx": lidx,
                            })
                            continue
                        if scanned_paragraph and is_hidden_ocr(vch):
                            continue
                        vc = chr(vch.cid)
                        source_state = getattr(
                            vch,
                            "_pdf2zh_source_text_state",
                            None,
                        )
                        preserve_source_transform = (
                            source_state is not None
                            and (
                                _is_non_horizontal_text_matrix(source_state.matrix)
                                or _has_reversed_text_matrix(source_state.matrix)
                                or (
                                    getattr(vch, "_pdf2zh_layout_class", None) == 0
                                    and (
                                        _requires_source_text_transform(source_state)
                                        or getattr(vch, "_pdf2zh_preserved_code", False)
                                        or getattr(vch, "_pdf2zh_preserved_identity", False)
                                    )
                                )
                            )
                        )
                        if preserve_source_transform:
                            source_font = self.fontid[vch.font]
                            ops_vals.append({
                                "type": OpType.PRESERVED_TEXT,
                                "font": source_font,
                                "state": source_state,
                                "rtxt": raw_string(source_font, vc),
                                "fill_color": _source_fill_color_op(vch),
                            })
                            continue
                        ops_vals.append({
                            "type": OpType.TEXT,
                            "font": self.fontid[vch.font],
                            "size": vch.size,
                            "x": x + vch.x0 - vx0[vid],
                            "dy": fix + vch.y0 - var[vid][0].y0,
                            "rtxt": raw_string(self.fontid[vch.font], vc),
                            "lidx": lidx,
                            "italic": False,
                            "fill_color": _source_fill_color_op(vch),
                        })
                        if log.isEnabledFor(logging.DEBUG):
                            lstk.append(LTLine(0.1, (_x, _y), (x + vch.x0 - vx0[vid], fix + y + vch.y0 - var[vid][0].y0)))
                            _x, _y = x + vch.x0 - vx0[vid], fix + y + vch.y0 - var[vid][0].y0
                    for l in varl[vid]:  # 排版公式线条
                        if l.linewidth < 5:  # hack 有的文档会用粗线条当图片背景
                            if hasattr(l, "_pdf2zh_fraction_marker"):
                                if not hasattr(self, "_relocated_fraction_fills"):
                                    self._relocated_fraction_fills = set()
                                self._relocated_fraction_fills.add(l._pdf2zh_fraction_marker)
                            ops_vals.append({
                                "type": OpType.LINE,
                                "ink": getattr(l,"_pdf2zh_fraction_ink",""),
                                "x": l.pts[0][0] + x - vx0[vid],
                                "dy": l.pts[0][1] + fix - var[vid][0].y0,
                                "linewidth": l.linewidth,
                                "xlen": l.pts[1][0] - l.pts[0][0],
                                "ylen": l.pts[1][1] - l.pts[0][1],
                                "lidx": lidx
                            })
                elif script:
                    # The model can emit a Unicode subscript in place of a
                    # plain digit. Never encode a missing glyph as CID zero.
                    digit, factor, rise = script
                    ops_vals.append({
                        "type": OpType.TEXT,
                        "font": fcur_,
                        "size": size * factor,
                        "x": x,
                        "dy": size * rise,
                        "rtxt": raw_string(fcur_, digit),
                        "lidx": lidx,
                        "italic": italic_active,
                    })
                else:  # 插入文字缓冲区
                    if not cstk:  # 单行开头
                        tx = x
                        if x == x0 and ch == " ":  # 消除段落换行空格
                            adv = 0
                        else:
                            cstk += ch
                    else:
                        cstk += ch
                adv -= mod # 文字修饰符
                fcur = fcur_
                x += adv
                if log.isEnabledFor(logging.DEBUG):
                    lstk.append(LTLine(0.1, (_x, _y), (x, y)))
                    _x, _y = x, y
            # 处理结尾
            if cstk:
                ops_vals.append({
                    "type": OpType.TEXT,
                    "font": fcur,
                    "size": size,
                    "x": tx,
                    "dy": 0,
                    "rtxt": raw_string(fcur, cstk),
                    "lidx": lidx,
                    "italic": italic_active,
                })

            vertical_fit = _fit_target_vertical_layout(
                line_count=lidx + 1,
                font_size=size,
                available_height=height,
                default_line_height=default_line_height,
            )
            line_height = vertical_fit.line_height
            render_scale = vertical_fit.render_scale
            row_offsets = None
            if brk and lidx and pstk[id].layout_class > 0 and pstk[id].region_kind != "toc_entry":
                row_offsets, render_scale = _inline_script_offsets(
                    ops_vals, count=lidx + 1, size=size, leading=line_height,
                    height=height, scale=render_scale,
                )
            if (
                not lidx
                and pstk[id].region_kind == "table_cell"
                and re.search(r"[\u3400-\u9fff]", new)
                and height <= 1.45 * size
            ):
                # Even a one-line label can cross a vertical rule and touch
                # a preserved formula. Scale every operator in the cell,
                # including its embedded symbols, around the same origin.
                render_scale = min(
                    render_scale,
                    horizontal_fit_scale(
                        source_left=x0, source_right=table_limits.get(id, x1), target_right=target_right
                    ),
                )
            if not brk and (
                scanned_paragraph or postal or centered_line or pstk[id].inline_addresses
                or pstk[id].region_kind in {"formula_annotation", "formula_prose", "formula_definition"}
            ):
                render_scale = min(
                    render_scale,
                    horizontal_fit_scale(
                        source_left=x0,
                        source_right=x1,
                        target_right=target_right,
                    ),
                )
            toc_entry = None
            if pstk[id].region_kind == "toc_entry":
                toc_entry = toc_layout.entries[pstk[id].layout_class - toc_class_start]
                # Align the final translated line with the preserved destination
                # page, including entries whose source title spans several lines.
                y = (
                    sum(char.y0 for char in toc_entry.page_number)
                    / len(toc_entry.page_number)
                    + lidx * size * render_scale * line_height
                )
            if not vertical_fit.contained:
                log.warning(
                    "Unable to fit target paragraph %s: invalid geometry "
                    "(lines=%s, size=%s, height=%s)",
                    id,
                    lidx + 1,
                    size,
                    height,
                )
            elif render_scale < 0.65:
                log.warning(
                    "Target paragraph %s required strong uniform scaling: %.3f",
                    id,
                    render_scale,
                )

            first_line_origin = _paragraph_first_line_origin(id, source_sstk, pstk)

            def render_y(vals):
                i = vals["lidx"]
                offset = (
                    row_offsets[i] * render_scale
                    if row_offsets is not None
                    else i * size * render_scale * line_height
                )
                return vals["dy"] * render_scale + y - offset

            def render_x(vals):
                if (postal or centered_line) and lidx == 0:
                    margin = max(0, x1 - x0 - (target_right - x0) * render_scale) / 2
                    return x0 + margin + (vals["x"] - x0) * render_scale
                origin = first_line_origin if vals["lidx"] == 0 else x0
                return origin + (vals["x"] - origin) * render_scale

            for vals in ops_vals:
                if vals["type"] == OpType.TEXT:
                    ops_list.append(_with_source_fill_color(_gen_target_text_op(
                        vals["font"],
                        vals["size"] * render_scale,
                        render_x(vals),
                        render_y(vals),
                        vals["rtxt"],
                        vals.get("italic", False),
                    ), vals.get("fill_color", "")))
                elif vals["type"] == OpType.PRESERVED_TEXT:
                    ops_list.append(_with_source_fill_color(
                        _gen_preserved_text_op(vals["font"], vals["state"], vals["rtxt"]),
                        vals.get("fill_color", ""),
                    ))
                elif vals["type"] == OpType.INLINE_STENCIL:
                    glyph = vals["glyph"]
                    ops_list.append(stencil_ops(
                        glyph._pdf2zh_inline_stencils,
                        render_x(vals), render_y(vals), glyph.x0, glyph.y0, render_scale,
                        drawn_stencils,
                    ))
                elif vals["type"] == OpType.SCANNED_FRAGMENT:
                    ops_list.append(scan_background.fragment_ops(
                        vals["bounds"],
                        render_x(vals),
                        render_y(vals),
                        render_scale,
                    ))
                elif vals["type"] == OpType.LINE:
                    ops_list.append(gen_op_line(
                        render_x(vals),
                        render_y(vals),
                        vals["xlen"] * render_scale,
                        vals["ylen"] * render_scale,
                        vals["linewidth"] * render_scale,
                        vals.get("ink",""),
                    ))

            if toc_entry is not None:
                ops_list.append(toc_leader_op(
                    toc_entry,
                    x0 + (x - x0) * render_scale,
                    y - lidx * size * render_scale * line_height,
                    size * render_scale,
                ))

        for l in lstk:  # 排版全局线条
            if l.linewidth < 5:  # hack 有的文档会用粗线条当图片背景
                ops_list.append(gen_op_line(l.pts[0][0], l.pts[0][1], l.pts[1][0] - l.pts[0][0], l.pts[1][1] - l.pts[0][1], l.linewidth))

        if image_slots:
            expected = {st.number for c in image_slots.values() for st in c._pdf2zh_inline_stencils}
            if expected != drawn_stencils:
                raise ValueError("inline formula image missing after reflow")
            if not hasattr(self, "_relocated_stencils"):
                self._relocated_stencils = set()
            self._relocated_stencils.update(drawn_stencils)
        ops = f"{''.join(scan_masks)}BT {''.join(ops_list)}ET "
        return ops


class OpType(Enum):
    TEXT = "text"
    INLINE_STENCIL = "inline_stencil"
    PRESERVED_TEXT = "preserved_text"
    SCANNED_FRAGMENT = "scanned_fragment"
    LINE = "line"
