"""Source geometry, page lookahead and the immutable input to typesetting.

The mutable draft is confined to extraction / reading flow. Marker numbers
are page-local stable indexes, including slots retired by legacy repairs.
A renderer sees a single object per slot, never independent geometry arrays.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field

from pdfminer.layout import LTChar, LTLine, LTPage
from pdfminer.utils import Matrix

from pdf2zh.reading_flow import FragmentSpan
from pdf2zh.toc_layout import TocLayout
from pdf2zh.translation_policy import SegmentPart

ITALIC_TAG_PREFIX = "[[PDF2ZH_ITALIC_"
ITALIC_TAG_RE = re.compile(r"\[\[PDF2ZH_ITALIC_(\d+)_(BEGIN|END)\]\]")
ITALIC_SHEAR = math.tan(math.radians(12.0))
_FORMULA_MARKER_RE = re.compile(r"\{\s*v([\d\s]+)\s*\}", re.IGNORECASE)
FLOW_TOKEN_PREFIX = "[[PDF2ZH_FLOW_"
FLOW_TOKEN_RE = re.compile(r"\[\[PDF2ZH_FLOW_(\d+)\]\]")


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


def _char_baseline(char: LTChar) -> float:
    state = getattr(char, "_pdf2zh_source_text_state", None)
    if state is not None:
        return float(state.matrix[5])
    return float(char.y0)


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
        self.preservation_reason: str | None = None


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
    assets: PageAssets | None = None
    source_formulas: tuple[FormulaObject, ...] = field(init=False, repr=False)

    def __post_init__(self):
        self.source_formulas = self.bind_formulas()

    def bind_formulas(self):
        """Freeze the legacy builder's slots before and after boundary repairs."""
        if self.assets is None:
            return ()
        slots = zip(
            self.varp,
            self.var,
            self.varl,
            self.assets.anchors,
            self.varf,
            self.vlen,
            strict=True,
        )
        return tuple(
            FormulaObject.bind(
                owner, glyphs, lines, x, dy, width, i in self.assets.hidden_probes
            )
            for i, (owner, glyphs, lines, x, dy, width) in enumerate(slots)
        )


@dataclass(frozen=True, slots=True)
class PageAssets:
    """Details needed to render a parsed draft without visiting the PDF again."""

    text_chars: list[list[LTChar]]
    anchors: list[float]
    hidden_probes: set[int]
    reference_styles: dict[int, str]
    side_captions: dict[int, tuple[RotatedTableCaption, str]]
    toc: TocLayout
    toc_class_start: int
    image_slots: dict[int, LTChar]
    original_rows: list[list[LTChar]]


@dataclass(frozen=True, slots=True)
class FormulaObject:
    """Paint glyphs, stencils and rules in the same local coordinate frame."""

    owner: int
    glyphs: tuple[LTChar, ...]
    rules: tuple[LTLine, ...]
    anchor: float
    offset: float
    width: float
    advance: float
    hidden: bool

    @property
    def attached(self):
        return bool(self.rules) or any(
            getattr(c, "_pdf2zh_inline_stencils", None) for c in self.glyphs
        )

    def artwork(self):
        for line in self.rules:
            marker = getattr(line, "_pdf2zh_fraction_marker", None)
            yield ("fill", marker) if marker is not None else ("stroke", id(line))
        for char in self.glyphs:
            for image in getattr(char, "_pdf2zh_inline_stencils", ()):
                yield ("stencil", image.number)

    @classmethod
    def bind(cls, owner, glyphs, rules, anchor, offset, width, hidden):
        # Legacy passes may retire a slot by deleting its marker. Never
        # renumber surviving slots or charge an empty/probe slot for ink.
        advance = 0.0
        if glyphs and not hidden:
            advance = max(0.0, width - _right_modifier_advance(glyphs))
        return cls(
            owner, tuple(glyphs), tuple(rules), anchor, offset, width, advance, hidden
        )


@dataclass(frozen=True, slots=True)
class RenderPlan:
    page: LTPage
    paragraphs: tuple[Paragraph, ...]
    sources: tuple[str, ...]
    targets: tuple[str, ...]
    source_chars: tuple[tuple[LTChar, ...], ...]
    source_formulas: tuple[FormulaObject, ...]
    formulas: tuple[FormulaObject, ...]
    lines: tuple[LTLine, ...]
    assets: PageAssets
    values: dict[str, str]

    @classmethod
    def build(cls, draft: PageLayoutDraft, sources, targets):
        assets = draft.assets
        if assets is None:
            raise ValueError("Cannot typeset a text-only draft")
        if (
            not len(sources)
            == len(targets)
            == len(assets.text_chars)
            == len(draft.pstk)
        ):
            raise ValueError("Inconsistent paragraph count before typesetting")
        formulas = draft.bind_formulas()
        by_owner = [list(chars) for chars in assets.text_chars]
        for formula in formulas:
            if 0 <= formula.owner < len(by_owner):
                by_owner[formula.owner].extend(formula.glyphs)
        return cls(
            draft.ltpage,
            tuple(draft.pstk),
            tuple(sources),
            tuple(targets),
            tuple(tuple(chars) for chars in by_owner),
            draft.source_formulas,
            formulas,
            tuple(draft.lstk),
            assets,
            {f"{{v{i}}}": value for i, value in enumerate(draft.formula_texts)},
        )
