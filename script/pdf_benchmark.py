"""Freeze disjoint PDF cohorts and score an identified build without model calls.

No translation, page extraction, or network access here. Use the existing
replay / verify tools for the actual run. Manual evidence is bound to both
source and output digests, never inferred from an automatic pass.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path

import pymupdf


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write(path, data):
    with path.open("x", encoding="utf8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def _index(rows, *, allow_empty=False):
    if not isinstance(rows, list) or not rows and not allow_empty:
        raise ValueError("Expected a JSON array of records")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Expected a record object")
        key = row.get("id")
        if not isinstance(key, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", key
        ):
            raise ValueError("Invalid case identifier")
        if key in result:
            raise ValueError(f"Duplicate case {key}")
        result[key] = row
    return result


def _prepare(manifest, unseen):
    rows = _index(_read(manifest))
    for row in rows.values():
        key = row["id"]
        if row.get("unseen", False) is not unseen:
            raise ValueError("Only explicitly unseen sources may enter the blind set")
        if unseen and any(
            field in row for field in ("mono", "dual", "checks", "review")
        ):
            raise ValueError("Blind input contains prior review or output artifacts")
        if row.get("mode", "fast") not in {"fast", "precise"}:
            raise ValueError(f"Invalid engine for {key}")
        row.setdefault("mode", "fast")
        path = (manifest.parent / row["source"]).resolve(strict=True)
        if path.suffix.lower() != ".pdf" or digest(path) != row["source_sha256"]:
            raise ValueError(f"Source changed for {key}")
        # A structural open and page count only. Never render, extract or
        # inspect content when assembling the unseen cohort.
        with pymupdf.open(path) as doc:
            if doc.needs_pass or not doc.page_count or not doc.is_pdf:
                raise ValueError(f"Cannot read {key}")
            row["pages"] = doc.page_count
        row["source"] = str(path)
        for field in ("mono", "dual"):
            if field in row:
                row[field] = str((manifest.parent / row[field]).resolve())
    return list(rows.values())


def freeze(known, blind, destination, *, sizes=(80, 30, 30), seed="pdf2zh-v1"):
    """Lock membership once. Reject leaks even among surplus candidates."""
    if len(sizes) != 3 or min(sizes) <= 0:
        raise ValueError("Expected three positive cohort sizes")
    candidates = _prepare(known, False)
    held = _prepare(blind, True)
    all_rows = candidates + held
    _index(all_rows)
    for field in ("id", "source_sha256", "work_id"):
        values = [
            str(row.get(field) or row["source_sha256"]).strip().casefold()
            for row in all_rows
        ]
        if len(set(values)) != len(all_rows):
            raise ValueError(
                f"Duplicate {field} in corpus, remove overlapping editions"
            )
    dev_size, reg_size, blind_size = sizes

    def rank(row):
        return hashlib.sha256(f'{seed}/{row["source_sha256"]}'.encode()).digest()

    candidates.sort(key=rank)
    regression = [row for row in candidates if not row.get("development_only")][
        :reg_size
    ]
    chosen = {row["id"] for row in regression}
    development = [row for row in candidates if row["id"] not in chosen][:dev_size]
    cohorts = {
        "development": development,
        "regression": regression,
        "blind": sorted(held, key=rank)[:blind_size],
    }
    if tuple(map(len, cohorts.values())) != tuple(sizes):
        raise ValueError(
            "Insufficient distinct, eligible documents for the requested split"
        )

    destination.mkdir(parents=True, exist_ok=False)
    summary = {"format": 1, "seed": seed, "cohorts": {}}
    for name, members in cohorts.items():
        directory = destination / name
        directory.mkdir()
        for row in members:
            row["cohort"] = name
            for field in ("source", "mono", "dual"):
                if field in row:
                    try:
                        row[field] = os.path.relpath(row[field], directory)
                    except ValueError:
                        pass  # A PDF on a different Windows volume needs its absolute path.
        path = directory / "manifest.json"
        _write(path, members)
        summary["cohorts"][name] = {
            "articles": len(members),
            "pages": sum(r["pages"] for r in members),
            "manifest_sha256": digest(path),
        }
    _write(destination / "lock.json", summary)
    return summary


def locked_cohort(root, cohort, *, check_files=False):
    lock = _read(root / "lock.json")["cohorts"][cohort]
    path = root / cohort / "manifest.json"
    if digest(path) != lock["manifest_sha256"]:
        raise ValueError("Frozen manifest changed")
    rows = _index(_read(path))
    if len(rows) != lock["articles"] or any(
        r["cohort"] != cohort for r in rows.values()
    ):
        raise ValueError("Unexpected cohort membership")
    if check_files:
        for key, row in rows.items():
            if digest(path.parent / row["source"]) != row["source_sha256"]:
                raise ValueError(f"Source changed for {key}")
    return rows


COUNTS = ("serious_layout_errors", "formula_errors", "number_errors", "regressions")
FLAGS = ("first_pass", "manual_intervention")
FIELDS = COUNTS + FLAGS


def evidence(cohort, results):
    indexed = _index(results, allow_empty=True)
    if indexed.keys() - cohort.keys():
        raise ValueError("Report contains an unknown article")
    if len({r.get("version") for r in indexed.values()}) > 1:
        raise ValueError("Report mixes multiple program versions")
    for key, item in indexed.items():
        if not isinstance(item.get("failures"), list) or not isinstance(
            item.get("review"), list
        ):
            raise ValueError(f"Incomplete verification status for {key}")
        hashes = item.get("sha256", {})
        if not hashes and item.get("failures"):
            continue  # Failed runs stay in the denominator.
        if hashes.get("source") != cohort[key]["source_sha256"]:
            raise ValueError(f"Report refers to another source for {key}")
        for name in ("mono", "dual"):
            if not re.fullmatch("[0-9a-f]{64}", hashes.get(name, "")):
                raise ValueError(f"A {name} PDF digest is required")
        if not item.get("failures") and len(item["pages"]) != cohort[key]["pages"]:
            raise ValueError(f"Incomplete verification for {key}")
    return indexed


def review_template(cohort, results):
    report = evidence(cohort, results)
    return [
        {
            "id": key,
            "source_sha256": row["source_sha256"],
            "mono_sha256": report.get(key, {}).get("sha256", {}).get("mono"),
            "dual_sha256": report.get(key, {}).get("sha256", {}).get("dual"),
            **dict.fromkeys(FIELDS),
        }
        for key, row in cohort.items()
    ]


def score(cohort, results, reviews, *, version):
    if not version.strip() or not cohort:
        raise ValueError("Version and cohort are required")
    report = evidence(cohort, results)
    manual = _index(reviews, allow_empty=True)
    if manual.keys() - cohort.keys():
        raise ValueError("Review contains an unknown article")
    verified = {}
    for key, row in manual.items():
        if all(row.get(k) is None for k in FIELDS):
            continue
        hashes = report.get(key, {}).get("sha256", {})
        if (
            not hashes
            or hashes["source"] != row.get("source_sha256")
            or hashes["mono"] != row.get("mono_sha256")
            or hashes["dual"] != row.get("dual_sha256")
        ):
            raise ValueError(f"Review is not bound to the current output for {key}")
        if any(type(row.get(k)) is not bool for k in FLAGS) or any(
            type(row.get(k)) is not int or row[k] < 0 for k in COUNTS
        ):
            raise ValueError(f"Incomplete or invalid human review for {key}")
        if row["first_pass"] and (
            any(row[k] for k in COUNTS) or row["manual_intervention"]
        ):
            raise ValueError(f"Contradictory first-pass evidence for {key}")
        verified[key] = row
    failures = sum(bool(r["failures"]) for r in report.values())
    complete = len(verified) == len(cohort) == len(report)
    pages = sum(row["pages"] for row in cohort.values())
    totals = {field: sum(r[field] for r in verified.values()) for field in FIELDS}
    measures = {
        "human_first_pass_rate": totals["first_pass"] / len(cohort),
        "serious_layout_errors_per_100_pages": 100
        * totals["serious_layout_errors"]
        / pages,
        "formula_or_number_errors": totals["formula_errors"] + totals["number_errors"],
        "regressions": totals["regressions"],
        "manual_intervention_rate": totals["manual_intervention"] / len(cohort),
    }
    meets = (
        measures["human_first_pass_rate"] >= 0.90
        and measures["serious_layout_errors_per_100_pages"] <= 1
        and not measures["formula_or_number_errors"]
        and not measures["regressions"]
        and measures["manual_intervention_rate"] <= 0.05
    )
    return {
        "version": version,
        "articles": len(cohort),
        "pages": pages,
        "reported": len(report),
        "human_reviewed": len(verified),
        "automatic_failures": failures,
        "automatic_review_flags": sum(
            len(r.get("review", [])) for r in report.values()
        ),
        "preservation_reporting": sum(
            r.get("preserved") is not None for r in report.values()
        ),
        "articles_with_preservation": (
            sum(bool(r.get("preserved")) for r in report.values())
            if report and all(r.get("preserved") is not None for r in report.values())
            else None
        ),
        "measures": measures if complete else dict.fromkeys(measures),
        "status": (
            "failed"
            if failures
            else "incomplete" if not complete else "passed" if meets else "failed"
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="command", required=True)
    setup = actions.add_parser("freeze")
    setup.add_argument("known", type=Path)
    setup.add_argument("blind", type=Path)
    setup.add_argument("output", type=Path)
    setup.add_argument("--sizes", nargs=3, type=int, default=(80, 30, 30))
    setup.add_argument("--seed", default="pdf2zh-v1")
    for op in ("check", "review-template", "score"):
        command = actions.add_parser(op)
        command.add_argument("root", type=Path)
        command.add_argument("cohort", choices=("development", "regression", "blind"))
        if op != "check":
            command.add_argument("report", type=Path)
            command.add_argument("--output", required=True, type=Path)
        if op == "score":
            command.add_argument("--reviews", required=True, type=Path)
            command.add_argument("--version", required=True)
    args = parser.parse_args()
    if args.command == "freeze":
        print(
            json.dumps(
                freeze(
                    args.known,
                    args.blind,
                    args.output,
                    sizes=args.sizes,
                    seed=args.seed,
                ),
                indent=2,
            )
        )
        return 0
    rows = locked_cohort(args.root, args.cohort, check_files=True)
    if args.command == "check":
        print(args.cohort, len(rows), "verified")
        return 0
    results = _read(args.report)
    if args.command == "review-template":
        _write(args.output, review_template(rows, results))
        return 0
    summary = score(rows, results, _read(args.reviews), version=args.version)
    summary["report_sha256"] = digest(args.report)
    summary["reviews_sha256"] = digest(args.reviews)
    summary["cohort"] = args.cohort
    summary["manifest_sha256"] = digest(args.root / args.cohort / "manifest.json")
    _write(args.output, summary)
    print(json.dumps(summary, indent=2))
    return {"passed": 0, "failed": 1, "incomplete": 2}[summary["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
