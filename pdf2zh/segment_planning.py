"""Decide document and paragraph roles independently of backend dispatch."""

from __future__ import annotations

import re

from pdf2zh.identity_layout import (
    benchmark_identifiers,
    instrument_model_cells,
    regression_term_cells,
    scientific_name_cells,
    site_name_cells,
    table_api_cells,
    table_author_cells,
)
from pdf2zh.page_plan import FLOW_TOKEN_RE, Paragraph
from pdf2zh.scanned_pdf import english_scan_sections_to_preserve
from pdf2zh.translation_policy import (
    ROLE_PRESERVE,
    ROLE_TRANSLATE,
    DocumentTranslationPolicy,
    SegmentPart,
    SegmentPlan,
    SourceSegment,
    looks_like_affiliation,
)


def plan_page_segments(
    policy: DocumentTranslationPolicy,
    sstk: list[str],
    pstk: list[Paragraph],
    formula_texts: list[str],
    page_width: float,
    page_height: float,
    *,
    scanned: bool,
    source_language: str,
    target_language: str,
) -> list[SegmentPlan]:
    """Plan in reading order so reference continuation state advances only once."""
    if len(sstk) != len(pstk):
        raise ValueError(
            f"paragraph text/property count mismatch: {len(sstk)} != {len(pstk)}"
        )

    already_english = english_scan_sections_to_preserve(
        sstk,
        scanned=scanned,
        source_language=source_language,
        target_language=target_language,
    )
    preserved_cells = table_author_cells(sstk, pstk, formula_texts)
    preserved_cells.update(benchmark_identifiers(sstk, pstk, formula_texts))
    preserved_cells.update(instrument_model_cells(sstk, pstk))
    preserved_cells.update(scientific_name_cells(sstk, pstk))
    preserved_cells.update(site_name_cells(sstk, pstk))
    preserved_cells.update(table_api_cells(sstk, pstk))
    preserved_cells.update(regression_term_cells(sstk, pstk))
    plans = []
    for segment_index, (text, paragraph) in enumerate(zip(sstk, pstk, strict=True)):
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
            paragraph.region_kind in {"figure_caption", "table_cell", "table_footnote"}
            or (paragraph.layout_class <= 1 and paragraph.region_kind == "")
        ) and re.fullmatch(r"[A-Za-z]", text.strip()):
            plans.append(SegmentPlan(source, (SegmentPart(ROLE_PRESERVE, text),)))
            continue
        if paragraph.affiliation_parts:
            plans.append(SegmentPlan(source, paragraph.affiliation_parts))
            continue
        if getattr(paragraph, "proceedings_edge", None) and FLOW_TOKEN_RE.search(text):
            parts = paragraph.bibliography_parts
            left, right = parts[0].text, parts[-1].text
            if (
                text.startswith(left)
                and text.endswith(right)
                and FLOW_TOKEN_RE.fullmatch(text[len(left) : len(text) - len(right)])
            ):
                plans.append(SegmentPlan(source, (SegmentPart(ROLE_PRESERVE, text),)))
                continue
        if (
            getattr(paragraph, "bibliography_parts", ())
            and "[[PDF2ZH_FLOW_" not in text
        ):
            plans.append(SegmentPlan(source, paragraph.bibliography_parts))
            continue
        plan = policy.plan_segment(source, formula_texts=formula_texts)
        if (
            source.region_kind == "footnote"
            and plan.parts
            and plan.parts[0].role == ROLE_TRANSLATE
            and "@" not in text
            and not looks_like_affiliation(text)
            and (
                marker := re.match(r"^\d{1,2}(?=[A-Z][a-z]{1,}\b)", plan.parts[0].text)
            )
        ):
            # A raised label such as the 17 in "17Otherwise" is not
            # part of the sentence and must survive every translation.
            plan = SegmentPlan(
                source,
                (
                    SegmentPart(ROLE_PRESERVE, marker[0] + " "),
                    SegmentPart(ROLE_TRANSLATE, plan.parts[0].text[marker.end() :]),
                    *plan.parts[1:],
                ),
            )
        plans.append(plan)

    return plans
