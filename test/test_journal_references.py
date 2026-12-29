"""Preserve names, titles, and locators across journal reference styles."""

import pytest

from pdf2zh.journal_references import author_date_title_spans, journal_work_title
from pdf2zh.translation_policy import (
    ROLE_PRESERVE,
    ROLE_REFERENCE,
    ROLE_TRANSLATE,
    DocumentTranslationPolicy,
    SourceSegment,
    is_explanatory_reference_note,
)
from pdf2zh.translator import CodexTranslator


@pytest.mark.parametrize(
    "authors, title, publication",
    [
        ("Thomas J", "Statistical sampling", "J Field Res 15: 100–102."),
        (
            "van Eck L, Jones DP",
            "How does the ice change? A survey",
            "Ice Sci 8: e172.",
        ),
        (
            "Rao P, Yang XL, et al.",
            "A guide to sampling",
            "Forest Res 11(2): 255– 274. [[PDF2ZH_FLOW_10]].",
        ),
        (
            "White T, The Task Force on Methods and Statistics",
            "Statistical sampling",
            "Ann Stat 3: 12–14.",
        ),
        (
            "Pe{v1}rez M",
            "Population patterns",
            "Environ Lett 33: 24–29. doi:10.1234/123.456.",
        ),
        ("Cooper AS", "History of the observatory", "Oxford: Survey Press."),
        (
            "Smith B",
            "Monthly job reports",
            "Proc 17th Int Conf Employment, Paris, pp. 123–125.",
        ),
        (
            "Clark M",
            "A study of clouds",
            "Clim R e s 1 4 : 2 – 4 . d o i : 1 0 . 1 2 3 4 / 5678.",
        ),
        (
            "Baker CP",
            "The diffuse sky",
            "In: Hill S, ed. Optical Astronomy. London: Sky Press. pp 21–42.",
        ),
    ],
)
def test_author_date_title_requires_both_boundaries(authors, title, publication):
    entry = f"13. {authors} (2020) {title}. {publication}"
    context = {"{v1}": "´"}
    assert journal_work_title(entry, context) == title
    assert CodexTranslator._structured_reference_title_spans(
        entry, formula_context=context
    ) == (title,)
    assert CodexTranslator._reference_title_boundary_is_safe(
        entry, title, formula_context=context
    )
    assert not CodexTranslator._reference_title_boundary_is_safe(
        entry, title.split()[-1], formula_context=context
    )
    assert not journal_work_title(entry + " Unrelated prose.", context)


def test_numbered_author_year_records_win_over_affiliation_words():
    text = (
        "1. Brown KC (2001) Climate data analysis. New York: University Press. "
        "2. Zhou Q, Ray M (2013) Comparing two forecasts. Ecol Lett 8: 21–37. "
        "3. Swift A (2009) Synthesis of results. Earth Sci 12: 4–11."
    )
    policy = DocumentTranslationPolicy()
    policy.plan_segment(SourceSegment(0, "References"))
    parts = policy.plan_segment(SourceSegment(1, text)).parts
    assert [p.role for p in parts] == [ROLE_REFERENCE] * 3
    assert "".join(p.text for p in parts) == text


def test_vancouver_needs_a_complete_journal_year_and_pages():
    entry = (
        "3. Li Y, Patel SD. The impact of urban density. City Sci. 2020; 7(3):12–19."
    )
    assert journal_work_title(entry) == "The impact of urban density"
    for broken in (
        entry.replace("Li Y, Patel SD", "See the work of the authors"),
        entry.replace("2020;", ""),
        entry.replace("12–19.", ""),
        "2. The year (1999) may be used here. Research 6: 8–12.",
        "3. Lee C (2010) Phys Rev A 19: 6–8.",
    ):
        assert journal_work_title(broken) is None


@pytest.mark.parametrize(
    "tail",
    [
        "City Studies. 2021, 12 (2): e1097.",
        "Journal of History. 2019; 33–51.",
        "Journal of History. Under review.",
        "Rome: University Press; 2013. Volumes I and II.",
        "In Jones M and Brown J, editors. Urbanism and roads. York: University Press; 2001. pp 990–998.",
        "In Miller T, editor. A guide to architecture. Oxford: City Press; in press.",
    ],
)
def test_oxford_comma_requires_a_verified_publication_tail(tail):
    title = "The history of public roads"
    entry = f"18. Wong P, Hill LJ, and Martin A. {title}. {tail}"
    assert journal_work_title(entry) == title
    assert CodexTranslator._reference_title_boundary_is_safe(entry, title)
    assert not journal_work_title(entry + " Unrelated text.")
    assert not journal_work_title(entry.replace("Martin A", "this study"))


def test_numbered_data_access_note_is_prose_but_link_only_is_not():
    uri = "https://example.org/dataset (accessed 1st June 2020)."
    assert is_explanatory_reference_note("These data can be downloaded from " + uri)
    assert not is_explanatory_reference_note(uri)
    assert not is_explanatory_reference_note("Data access. Journal 2021; 1: 2–9.")


def test_first_agency_report_after_a_detected_title_stays_a_reference():
    policy = DocumentTranslationPolicy()
    policy.plan_segment(SourceSegment(0, "References", region_kind="title"))
    text = (
        "1. United Nations. City population estimates: 2020 update. "
        "Department of Science, Population Division: 2020. "
        "2. Jones J, Lin A. Methods of measuring population density. "
        "Urban Sci. 2019; 7: 339–350."
    )
    parts = policy.plan_segment(SourceSegment(1, text, region_kind="plain text")).parts
    assert [p.role for p in parts] == [ROLE_REFERENCE, ROLE_REFERENCE]
    assert journal_work_title(parts[0].text) == "City population estimates: 2020 update"


def test_final_doi_digit_cannot_consume_following_label():
    entry = (
        "15. Li X. Methods for measuring rainfall. Journal of Climate. "
        "2022. pp. 14–27. https://doi.org/10.1234/s123-234-7 "
    )
    policy = DocumentTranslationPolicy()
    policy.plan_segment(SourceSegment(0, "References"))
    parts = policy.plan_segment(
        SourceSegment(
            1, entry + "16. Green L. Rainfall conditions. Climate 2021; 12: 22–29."
        )
    ).parts
    assert parts[0].text == entry
    assert parts[1].text.startswith("16. Green")
    assert journal_work_title(parts[0].text) == "Methods for measuring rainfall"


def test_suppressed_terminal_title_has_already_been_translated():
    from pdf2zh.journal_references import split_terminal_column

    text = (
        "A. Baker, B. Smith, and C. Jones, [[PDF2ZH_FLOW_7]], Nature {v3}, "
        "149 (2021). [12] S. Jones, J. Parker, and H. Martin,"
    )
    rows = split_terminal_column(text, ["", "", "", "322"])
    assert len(rows) == 2 and all(left == right for _, left, right in rows)
    assert not split_terminal_column(
        text.replace("Nature", "Nature; arbitrary"), ["", "", "", "322"]
    )


def test_protected_publication_tails_require_positive_url_evidence():
    citation = (
        "[14] Green, R.; Ortiz, A. Measuring snow on mountain slopes. "
        "Climate science and technology 2019, {v0}."
    )
    metadata = {"{v0}": "14,33001.https://doi.org/10.1000/example"}
    assert journal_work_title(citation, metadata) == "Measuring snow on mountain slopes"
    assert not journal_work_title(citation, {"{v0}": "remainder of the title"})
    software = "[12] Hill, R. RATES Circuit Simulator, 2009. available at: {v0} {v1}."
    link = {"{v0}": "https://example.org/", "{v1}": "index.html"}
    assert journal_work_title(software, link) == "RATES Circuit Simulator"
    assert not journal_work_title(software, {"{v0}": "https://example.org/"})


@pytest.mark.parametrize(
    "author",
    [
        "Perez A, d’Anderson M (2019)",
        "Mori Y (2019{v1}",
        "Perez A, Abba{v0}",
        "Jones C (1896/1994)",
    ],
)
def test_dated_reprints_and_overprinted_accents(author):
    entry = f"4. {author} A survey of landscape art. Visual Studies. pp 21–29."
    context = {"{v1}": ")", "{v0}": "´C(2019)"}
    assert journal_work_title(entry, context) == "A survey of landscape art"
    assert not journal_work_title(entry + " Other text.", context)


def test_unnumbered_titles_do_not_include_authors_journals_or_urls():
    text = (
        "Díaz, M. A., Smith, J., … Lin, C. (2021). Local light curves. II. Stellar flux. "
        "Astronomy and Physics, 8(2), 114–119. https://doi.org/10.1234/ab.0123 "
        "Zhao, A., & Moon, Z. (2012). A handbook of sea ice. East-West. ISBN: 978-1234567890"
    )
    parts = DocumentTranslationPolicy().plan_segment(SourceSegment(0, text)).parts
    assert [p.text for p in parts if p.role == ROLE_TRANSLATE] == [
        "Local light curves. II. Stellar flux",
        "A handbook of sea ice",
    ]
    assert [p.role for p in parts] == [ROLE_PRESERVE, ROLE_TRANSLATE, ROLE_PRESERVE] * 2
    assert [p.break_before for p in parts] == [False, False, False, True, False, False]
    assert "".join(p.text for p in parts) == text
    assert not author_date_title_spans(text + " The next section begins here.")
    assert not author_date_title_spans(text.replace("Díaz, M. A.", "The team"))


def test_reference_continuation_requires_independent_publication_evidence():
    left = "Brown, J., & Wilson, E. (2022). Observing storms at very high"
    assert not author_date_title_spans(left)
    spans = author_date_title_spans(left, following_heading=True)
    assert left[spans[0][1] : spans[0][2]] == "Observing storms at very high"
    right = (
        "spatial resolution. Climate Science, 18, 101. https://doi.org/10.1234/example "
        "Chen, W. (2003). Modern forecasts. Forecasting, 12(1), 133. https://doi.org/10.1234/other"
    )
    spans = author_date_title_spans(right)
    assert [right[i:j] for _, i, j in spans] == [
        "spatial resolution",
        "Modern forecasts",
    ]
