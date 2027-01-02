"""Dataset membership, evidence completeness and release metrics."""

from __future__ import annotations

import json

import pymupdf
import pytest

from script.pdf_benchmark import digest, freeze, locked_cohort, review_template, score


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf8")
    return path


def case(root, index, *, unseen=False):
    path = root / f"case{index}.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((20, 40), f"Case {index}")
        doc.save(path)
    return dict(
        id=f"doc{index}", source=path.name, source_sha256=digest(path), unseen=unseen
    )


def test_membership_is_order_independent_and_never_recycles_blind_cases(
    tmp_path, monkeypatch
):
    known = [case(tmp_path, i) for i in range(5)]
    held = [case(tmp_path, 6, unseen=True)]
    known[1]["development_only"] = True
    k, h = write(tmp_path / "known.json", known), write(tmp_path / "held.json", held)

    def forbidden(*args, **kwargs):
        raise AssertionError("Blind content was inspected")

    monkeypatch.setattr(pymupdf.Page, "get_text", forbidden)
    monkeypatch.setattr(pymupdf.Page, "get_pixmap", forbidden)
    out = tmp_path / "baseline"
    summary = freeze(k, h, out, sizes=(3, 2, 1))
    assert summary["cohorts"]["regression"]["articles"] == 2
    first = locked_cohort(out, "regression", check_files=True)
    assert "doc1" not in first and "doc6" not in first
    assert set(locked_cohort(out, "blind")) == {"doc6"}
    write(k, list(reversed(known)))
    freeze(k, h, tmp_path / "other", sizes=(3, 2, 1))
    assert first == locked_cohort(tmp_path / "other", "regression")
    with pytest.raises(FileExistsError):
        freeze(k, h, out, sizes=(3, 2, 1))
    path = out / "regression" / "manifest.json"
    path.write_text("[]", encoding="utf8")
    with pytest.raises(ValueError, match="manifest changed"):
        locked_cohort(out, "regression")
    (tmp_path / "case6.pdf").write_bytes(b"changed")
    with pytest.raises(ValueError, match="Source changed"):
        locked_cohort(out, "blind", check_files=True)


@pytest.mark.parametrize("bad", ["hash", "work", "unseen", "outputs", "insufficient"])
def test_freeze_rejects_overlap_and_used_documents(tmp_path, bad):
    known = [case(tmp_path, 0), case(tmp_path, 1)]
    held = case(tmp_path, 2, unseen=True)
    if bad == "hash":
        held = dict(known[0], id="new", unseen=True)
    if bad == "work":
        known[1]["work_id"] = "ArticleA"
        held["work_id"] = "articlea"
    if bad == "unseen":
        held.pop("unseen")
    if bad == "outputs":
        held["mono"] = "prior.pdf"
    with pytest.raises(ValueError):
        freeze(
            write(tmp_path / "known.json", known),
            write(tmp_path / "held.json", [held]),
            tmp_path / "out",
            sizes=(2 if bad == "insufficient" else 1, 1, 1),
        )
    assert not (tmp_path / "out").exists()


@pytest.fixture
def evidence():
    cohort = {f"case{i}": {"source_sha256": f"{i:064x}", "pages": 5} for i in range(20)}
    results = [
        dict(
            id=k,
            sha256={"source": v["source_sha256"], "mono": "a" * 64, "dual": "b" * 64},
            pages=[{}] * 5,
            failures=[],
            review=[],
            preserved=[],
        )
        for k, v in cohort.items()
    ]
    reviews = review_template(cohort, results)
    return cohort, results, reviews


def complete(reviews):
    for row in reviews:
        row.update(
            first_pass=True,
            manual_intervention=False,
            serious_layout_errors=0,
            formula_errors=0,
            number_errors=0,
            regressions=0,
        )


def test_no_blind_pass_from_automatic_success_or_partial_reviews(evidence):
    cohort, results, reviews = evidence
    for batch in (reviews, []):
        summary = score(cohort, results, batch, version="candidate")
        assert summary["status"] == "incomplete" and summary["human_reviewed"] == 0
        assert set(summary["measures"].values()) == {None}
    complete(reviews)
    assert (
        score(cohort, results, reviews[:-1], version="candidate")["status"]
        == "incomplete"
    )
    assert (
        score(cohort, results[:-1], reviews[:-1], version="candidate")["reported"] == 19
    )
    results[0] = {"id": "case0", "failures": ["run failed"], "pages": [], "review": []}
    assert score(cohort, results, [], version="candidate")["status"] == "failed"


def test_score_is_bound_to_translated_pdf_and_rejects_duplicate_or_invalid_rows(
    evidence,
):
    cohort, results, reviews = evidence
    complete(reviews)
    for invalid in (
        dict(number_errors=-1),
        dict(first_pass=1),
        dict(mono_sha256="b" * 64),
        dict(dual_sha256="c" * 64),
        dict(regressions=1),
        dict(id="unknown"),
        dict(manual_intervention=None),
    ):
        with pytest.raises(ValueError):
            score(cohort, results, [dict(reviews[0], **invalid)], version="v")
    with pytest.raises(ValueError):
        score(cohort, results + results, [], version="v")
    with pytest.raises(ValueError):
        score(cohort, results, reviews + reviews, version="v")
    results[0]["pages"].pop()
    with pytest.raises(ValueError, match="Incomplete verification"):
        score(cohort, results, reviews, version="v")


def test_exact_thresholds_and_each_failure_gate(evidence):
    cohort, results, reviews = evidence
    complete(reviews)
    reviews[0].update(first_pass=False, manual_intervention=True)
    reviews[1].update(first_pass=False, serious_layout_errors=1)
    results[1]["preserved"] = [[1, 1, "formula_mismatch"]]
    record = score(cohort, results, reviews, version="v")
    assert record["articles_with_preservation"] == 1
    assert record["status"] == "passed"
    assert record["measures"] == dict(
        human_first_pass_rate=0.9,
        manual_intervention_rate=0.05,
        serious_layout_errors_per_100_pages=1,
        formula_or_number_errors=0,
        regressions=0,
    )
    for extra in (
        {"manual_intervention": True},
        {"formula_errors": 1},
        {"number_errors": 1},
        {"regressions": 1},
        {"serious_layout_errors": 2},
    ):
        changed = [dict(row) for row in reviews]
        changed[1].update(extra)
        assert score(cohort, results, changed, version="v")["status"] == "failed"
    reviews[2]["first_pass"] = False
    assert score(cohort, results, reviews, version="v")["status"] == "failed"


def test_missing_preservation_telemetry_is_not_counted_as_zero(evidence):
    cohort, results, _ = evidence
    results[0].pop("preserved")
    record = score(cohort, results, [], version="archived")
    assert record["preservation_reporting"] == 19
    assert record["articles_with_preservation"] is None
    results[0]["version"] = "different"
    with pytest.raises(ValueError, match="multiple program versions"):
        score(cohort, results, [], version="complete")


def test_blind_replay_requires_explicit_intent_full_cohort_and_fresh_cache(
    tmp_path, monkeypatch
):
    import sys
    from script import replay_pdf_corpus as replay

    known = write(tmp_path / "known.json", [case(tmp_path, 1), case(tmp_path, 2)])
    blind = write(tmp_path / "blind.json", [case(tmp_path, 3, unseen=True)])
    frozen = tmp_path / "locked"
    freeze(known, blind, frozen, sizes=(1, 1, 1))
    command = [
        "replay",
        str(frozen / "blind" / "manifest.json"),
        "--output",
        str(tmp_path / "result"),
        "--codex-bin",
        sys.executable,
        "--allow-model-requests",
    ]
    for args in (
        [],
        ["--evaluate-blind", "--case", "doc3"],
        ["--evaluate-blind", "--cache", "previous.db"],
    ):
        monkeypatch.setattr(sys, "argv", command + args)
        with pytest.raises(SystemExit):
            replay._arguments()
    monkeypatch.setattr(sys, "argv", command + ["--evaluate-blind"])
    _, selected = replay._arguments()
    assert [item["id"] for item in selected] == ["doc3"]
    assert not (tmp_path / "result").exists()
