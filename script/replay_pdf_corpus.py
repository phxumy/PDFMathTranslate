"""Translate a local corpus with the selected Codex CLI and verify each saved pair.

This is a manual integration test. The offline verifier is verify_pdf_corpus.py.
Use --allow-model-requests only for PDFs you intend to send to the selected model.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_pdf_corpus import _digest, check_case


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf8")


def _arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--workers", type=int, default=5, choices=range(1, 17))
    parser.add_argument("--codex-bin", type=Path, required=True)
    parser.add_argument(
        "--cache",
        type=Path,
        help="Dedicated regression cache, never the desktop database",
    )
    parser.add_argument("--allow-model-requests", required=True, action="store_true")
    parser.add_argument(
        "--evaluate-blind",
        action="store_true",
        help="Evaluate the entire locked blind cohort once with a fresh cache",
    )
    args = parser.parse_args()
    cases = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    if any(row.get("unseen") or row.get("cohort") == "blind" for row in cases):
        if not args.evaluate_blind or args.case or args.cache:
            parser.error(
                "Use --evaluate-blind without --case or --cache for a blind run"
            )
        from pdf_benchmark import locked_cohort

        locked = locked_cohort(
            args.manifest.resolve().parents[1], "blind", check_files=True
        )
        if cases != list(locked.values()):
            parser.error("Blind evaluation requires the complete locked manifest")
    elif args.evaluate_blind:
        parser.error("Expected a locked blind cohort")
    keys = {c["id"] for c in cases}
    if not cases or len(keys) != len(cases) or not set(args.case) <= keys:
        parser.error("Unknown, duplicate or missing case ID")
    chosen = [c for c in cases if not args.case or c["id"] in args.case]
    if not args.codex_bin.is_file():
        parser.error("Provide an installed Codex executable")
    for case in chosen:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", case["id"]):
            parser.error("Use a short file-safe case ID")
        if case["mode"] not in ("fast", "precise"):
            parser.error("Unknown layout engine")
        path = (args.manifest.parent / case["source"]).resolve()
        if path.suffix.lower() != ".pdf" or _digest(path) != case["source_sha256"]:
            parser.error("Unexpected source file for " + case["id"])
        case["source"] = str(path)
    return args, chosen


def main():
    args, cases = _arguments()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    # A separate profile keeps the two executable scopes from overwriting
    # each other's settings. Never copy personal auth/config into test output.
    with TemporaryDirectory(dir=output, prefix="work-") as temp:
        for name in ("TEMP", "TMP", "TMPDIR"):
            os.environ[name] = temp
        import tempfile

        tempfile.tempdir = temp
        if not getattr(sys.flags, "isolated", False):
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from pdf2zh import cache
        from pdf2zh.config import ConfigManager
        from pdf2zh.doclayout import OnnxModel
        from pdf2zh.high_level import translate_stream
        from pdf2zh.translation_history import safe_error
        from pdf2zh.version import APP_VERSION

        ConfigManager._instance = ConfigManager(Path(temp) / "settings.json")
        database = (args.cache or (output / "translations.sqlite3")).resolve()
        if database == Path(cache.db.database).resolve():
            raise ValueError("Use a separate test cache")
        cache.db.close()
        cache.db.init(
            str(database), pragmas={"journal_mode": "wal", "busy_timeout": 30000}
        )
        cache.db.create_tables([cache._TranslationCache], safe=True)
        settings = {
            "CODEX_BIN": str(args.codex_bin.resolve()),
            "CODEX_PROFILE": "",
            "CODEX_MODEL": "gpt-6-luna",
            "CODEX_REASONING_EFFORT": "max",
            "CODEX_FAST_MODE": "true",
            "CODEX_MAX_CONCURRENCY": str(args.workers),
            "CODEX_TIMEOUT": "360",
        }
        report, completed = [], []
        model = None
        cancelled = Event()
        for original in cases:
            case = dict(original)
            key = case["id"]
            print("START", key, APP_VERSION, flush=True)
            try:
                if model is None and case["mode"] == "fast":
                    model = OnnxModel.from_pretrained()
                data = Path(case["source"]).read_bytes()
                if hashlib.sha256(data).hexdigest() != case["source_sha256"]:
                    raise ValueError("Input changed after preflight")
                recoveries = []

                def record_preservations(event):
                    recoveries[:] = getattr(event, "preserved", ())

                pair = translate_stream(
                    data,
                    lang_in=case.get("language", "en"),
                    lang_out=case.get("target", "zh"),
                    service="codex",
                    envs=dict(settings),
                    thread=args.workers,
                    mode=case["mode"],
                    model=model,
                    cancellation_event=cancelled,
                    progress_callback=record_preservations,
                )
                for kind, payload in zip(("mono", "dual"), pair, strict=True):
                    case[kind] = f"{key}-{kind}.pdf"
                    (output / case[kind]).write_bytes(payload)
                result = check_case(case, output)
                result["preserved"] = recoveries
                case["preserved"] = recoveries
                completed.append(case)
            except KeyboardInterrupt:
                cancelled.set()
                raise
            except Exception as exc:
                # Keep independent papers running and report every failure.
                result = {
                    "id": key,
                    "failures": [safe_error(exc)[:800]],
                    "review": [],
                    "pages": [],
                }
            result["version"] = APP_VERSION
            report.append(result)
            _write(output / "report.json", report)
            _write(output / "manifest.json", completed)
            print("FAILED" if result["failures"] else "DONE", key, flush=True)
        cache.db.close()
        with sqlite3.connect(database) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Regression cache integrity check failed")
        return int(any(r["failures"] for r in report))


if __name__ == "__main__":
    sys.exit(main())
