"""Regressions for filled bars and vector roots in reflowed journal articles."""

from types import SimpleNamespace

import pytest
import pymupdf as fitz

from pdf2zh.converter import _attach_stacked_formula_rules, _reference_byline_rules
from pdf2zh.fraction_reflow import relocate_fraction_artwork
from test_cm_prose_and_region_recovery import run


def _page(doc, groups, *, color=(0, 0, 0), fill=True, root=False):
    page = doc.new_page(width=220, height=300)
    for dx, dy in groups:
        page.insert_text((50.6 + dx, 97 + dy), "1" if root else "1+2", fontsize=7)
        page.insert_text((55 + dx, 107 + dy), "4", fontsize=7)
    page.insert_text((45, 145), "Outside the formula", fontsize=9)
    if fill:
        page.draw_rect(fitz.Rect(50, 100, 63, 100.4), color=None, fill=color, width=0)
    page.clean_contents()
    return page


def test_move_only_the_bar_when_every_glyph_moved_together():
    with fitz.open() as source, fitz.open() as result:
        a = _page(source, [(0, 0)])
        b = _page(result, [(43, 30)])
        before = a.read_contents()
        text = b.get_text()
        shifts = relocate_fraction_artwork(a, b)
        assert len(shifts) == 1
        assert (shifts[0].dx, shifts[0].dy) == pytest.approx((43, 30))
        assert tuple(b.get_drawings()[0]["rect"]) == pytest.approx(
            (93, 130, 106, 130.4), abs=0.02
        )
        assert b.get_text() == text and a.read_contents() == before
        second = b.read_contents()
        assert not relocate_fraction_artwork(a, b)
        assert b.read_contents() == second


@pytest.mark.parametrize(
    "copies,color,source_rule",
    [
        ([(23, 11), (73, 28)], (0, 0, 0), True),
        ([(0, 0)], (0, 0, 0), True),
        ([], (0, 0, 0), True),
        ([(23, 11)], (0.1, 0.2, 0.8), True),
        ([(23, 11)], (0, 0, 0), False),
    ],
)
def test_ignore_ambiguous_or_non_math_drawings(copies, color, source_rule):
    with fitz.open() as source, fitz.open() as result:
        a = _page(source, [(0, 0)], fill=source_rule)
        b = _page(result, copies, color=color)
        before = b.read_contents()
        assert not relocate_fraction_artwork(a, b)
        assert b.read_contents() == before


def test_untouched_if_a_denominator_is_missing_or_the_page_is_rotated():
    with fitz.open() as source, fitz.open() as result:
        a = _page(source, [(0, 0)])
        b = _page(result, [(10, 20)])
        b.set_rotation(180)
        assert not relocate_fraction_artwork(a, b)
        b.set_rotation(0)
        b.add_redact_annot(fitz.Rect(64, 120, 72, 130))
        b.apply_redactions()
        b.clean_contents()
        assert not relocate_fraction_artwork(a, b)


def test_two_sided_rule_binding_checks_shared_run_and_both_baselines():
    numer = run("1+2", 40, 103, "CMR8", 8)
    denom = run("4", 43.6, 93, "CMR8", 8)
    attrs = [SimpleNamespace(region_kind="plain text")]

    def attach(runs):
        rows = [[] for _ in runs]
        for _ in range(2):
            _attach_stacked_formula_rules(
                [(7, (40, 99.8, 50.8, 100.2))], runs, rows, [0] * len(runs), attrs
            )
        return [line for row in rows for line in row]

    assert len(attach([numer + denom])) == 1
    assert not attach([numer, denom])
    assert not attach([numer + run("4", 40, 93, "CMR8", 8)])
    assert not attach([numer + denom, numer + denom])
    assert not attach([numer + run("4", 43.6, 101, "CMR8", 8)])
    attrs[0].region_kind = "table_cell"
    assert not attach([numer + denom])


def test_repeat_author_rule_requires_a_numbered_quote_and_verified_comma():
    label = run("[3]", 30, 91, size=8)
    tail = run(", “", 60, 91, size=8)
    source = ["[3] , “Quantum transport,” vol. 11."]
    target = ["[3] , “量子输运,” vol. 11."]
    geometry = [(1, (44, 93, 60, 93.3))]
    rows = list(_reference_byline_rules(geometry, source, target, [label + tail]))
    assert len(rows) == 1 and rows[0][2] is tail[0]
    assert target[0][rows[0][1]] == ","
    assert not list(
        _reference_byline_rules(geometry, source, ["[2] , “不同,”"], [label + tail])
    )
    assert not list(
        _reference_byline_rules(geometry, source, target, [label + tail[1:]])
    )
    assert not list(
        _reference_byline_rules(geometry * 2, source, target, [label + tail])
    )
