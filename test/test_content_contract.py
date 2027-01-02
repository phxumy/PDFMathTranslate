"""Adversarial translator responses must not become silent PDF errors."""

from types import SimpleNamespace

import pytest
from pdfminer.pdffont import PDFUnicodeNotDefined
from test_code_blocks import page_with_lines
from test_codex_formula_context import paragraph, translator_stub

from pdf2zh.content_contract import ContentContract, Kind, content_spans
from pdf2zh.glyphs import TargetFonts, unreliable_unicode
from pdf2zh.translation_history import HistoryStore, TaskRecorder
from pdf2zh.translation_progress import TranslationProgressTracker
from pdf2zh.ultrafast import ParagraphPool


def test_content_partition_is_lossless_and_does_not_extract_internal_numbers():
    source = "We used OpenQASM and core_id2 at 2.1 {v42} [6–9]. See https://test.org/a5"
    spans = list(content_spans(source))
    assert "".join(s.text for s in spans) == source
    assert all(s.text == source[s.start : s.end] for s in spans)
    assert [s.kind for s in spans if s.kind != Kind.PROSE] == [
        Kind.IDENTIFIER,
        Kind.IDENTIFIER,
        Kind.NUMBER,
        Kind.FORMULA,
        Kind.CITATION,
        Kind.LITERAL,
    ]
    assert ContentContract.capture(source, {}).numbers == {"2.1": 1}


@pytest.mark.parametrize(
    "source,target,reason",
    [
        ("Value {v0}.", "结果。", "formula_mismatch"),
        ("Value {v0}.", "结果{v0} {v0}", "formula_mismatch"),
        ("Values {v2} {v3}", "结果{v3} {v2}", "formula_mismatch"),
        ("Value {v0}", "数值{ v 0 }", None),
        ("See [1, 2, 3].", "参见［1–3］。", None),
        ("See [3,4].", "参见[3,5]。", "citation_mismatch"),
        ("Values were -0.34 and 1.5%.", "值为−0.34 和 1.5 %。", None),
        ("Values were -0.34 and 1.5%.", "值为0.34 和 1.5 %。", "number_mismatch"),
        ("1.5% and 1.5%", "1.5%", "number_mismatch"),
        ("Pressure 1.2e-3", "压强 1.2e3", "number_mismatch"),
        (
            "See https://example.org/doc.pdf",
            "参见 https://example.org/other.pdf",
            "identifier_mismatch",
        ),
        ("Use DataTable", "使用 DataTable", None),
        ("Use DataTable", "使用 DataTables", "identifier_mismatch"),
        ("Value based on model", "值[[PDF2ZH_FLOW_4]]", "invalid_control"),
        ("Some text", "[[PDF2ZH_ITALIC_0_BEGIN]]文本", "invalid_control"),
        (
            "Some text",
            "[[PDF2ZH_ITALIC_8_BEGIN]]文本[[PDF2ZH_ITALIC_8_END]]",
            "invalid_control",
        ),
        ("Some text", "正文{v}", "invalid_control"),
        ("Some text", "正文{v", "invalid_control"),
        ("Some text", " ", "empty_translation"),
        ("Published 06 April 2021", "发表于2021年4月6日", None),
        ("Published February 9, 2022.", "发表于2022年9月2日", "number_mismatch"),
        ("June 2, 2011", "2011-06-02", None),
        ("11 {v2} and 18 {v3}", "18 {v2} 和 11 {v3}", "measurement_mismatch"),
        ("11 ms and 18 GHz", "18 ms 和 11 GHz", "measurement_mismatch"),
        ("11 μs and 18 GHz", "18 吉赫兹和 11 微秒", None),
        ("Time 1 s", "时间为 1秒", None),
        ("The signal is 1.25 mW.", "信号为 1.25 MW。", "measurement_mismatch"),
        ("The signal is 1.25 mW.", "信号为 1.25。", "measurement_mismatch"),
    ],
)
def test_cross_provider_contract(source, target, reason):
    values = {"{v2}": "nm", "{v3}": "ms"}
    assert ContentContract.capture(source, values).violation(target, values) == reason


def test_styled_prose_may_be_exposed_but_not_an_unrelated_formula():
    contract = ContentContract.capture("One {v0} with {v1}", {})
    target = "[[PDF2ZH_ITALIC_0_BEGIN]]文本[[PDF2ZH_ITALIC_0_END]]含有{v1}"
    assert contract.violation(target, {}, styles={0: "word"}) is None
    assert (
        contract.violation(target.replace("{v1}", ""), {}, styles={0: "word"})
        == "formula_mismatch"
    )
    assert (
        contract.violation(target.replace("{v1}", "{v0}"), {}, styles={0: "word"})
        == "formula_mismatch"
    )


def test_opaque_identifiers_stay_local_but_translator_sees_prose_and_units():
    converter, _ = page_with_lines(["text"], "Times-Roman")
    text = "Use OpenQASM with signal_id at 3.1 MHz."
    masked, mapping = converter._mask_protected_literals(text)
    assert "OpenQASM" not in masked and "signal_id" not in masked
    assert "3.1 MHz." in masked and "with" in masked
    assert converter._restore_protected_literals(masked, mapping) == text


@pytest.mark.parametrize(
    "unknown", ["\ufffd", "\U000f0001", "\0", "(cid:37)", "\ud800", "\ufffc"]
)
def test_missing_or_untrusted_character_is_not_exposed_as_ordinary_text(unknown):
    assert unreliable_unicode(unknown)


def test_missing_target_glyph_uses_real_source_codes():
    converter, page = page_with_lines(["Valid text"], "Times-Roman")
    converter.noto = SimpleNamespace(has_glyph=lambda _: 0)
    converter._translate_planned_segments = lambda *a, **kw: ["不存在的字"]
    notes = []
    converter.preservation_callback = lambda *args: notes.append(args)
    ops = converter.receive_layout(page)
    assert notes == [(1, 1, "unavailable_glyph")]
    assert "/noto" not in ops and "[<0000>]" not in ops
    assert ops.count("/F1 ") == len("Valid text")


def test_generic_backend_dropping_a_masked_identifier_preserves_its_row():
    converter, page = page_with_lines(["Use OpenQASM for this circuit."], "Times-Roman")
    calls = []

    def translate(text):
        calls.append(text)
        return "Missing the name."

    converter.translator = SimpleNamespace(
        name="other", lang_out="en", translate=translate
    )
    notes = []
    converter.preservation_callback = lambda *args: notes.append(args)
    ops = converter.receive_layout(page)
    assert (
        len(calls) == 1 and "[[PDF2ZH_FLOW_" in calls[0] and "OpenQASM" not in calls[0]
    )
    assert notes == [(1, 1, "identifier_mismatch")]
    assert ops.count("/F1 ") == len(page)


def test_damaged_continuation_only_marks_rows_with_damaged_bindings():
    converter, _ = page_with_lines(["one"], "Times-Roman")
    errors = {}
    marker = "[[PDF2ZH_FLOW_1]]"
    restored = converter._restore_fragment_overrides(
        ["missing", f"moved {marker}", "unaffected"], {marker: (0, "expected")}, errors
    )
    assert errors == {0: "continuation_mismatch", 1: "continuation_mismatch"}
    assert restored[2] == "unaffected"


def test_target_glyph_is_resolved_once_for_measurement_and_encoding():
    calls = []

    def lookup(code):
        calls.append(code)
        return 325 if code == ord("字") else 0

    face = SimpleNamespace(has_glyph=lookup, char_lengths=lambda t, size: (0.9 * size,))
    fonts = TargetFonts(SimpleNamespace(noto=face, noto_name="noto"))
    assert fonts.measure("字", 10) == ("noto", 9)
    assert fonts.encode("noto", "字字") == "01450145"
    assert calls == [ord("字")]
    assert fonts.lookup("错") is None
    with pytest.raises(ValueError):
        fonts.encode("noto", "错")


def test_undefined_glyph_from_source_font_is_opaque_to_translation():
    converter, page = page_with_lines(["prose word"], "Times-Roman")
    font = converter.fontmap["F1"]

    def missing(code):
        raise PDFUnicodeNotDefined("Broken", code)

    font.to_unichr = missing
    converter.render_char((1, 0, 0, 1, 98, 740), font, 9, 1, 0, 85, None, None)
    draft = converter.receive_layout(page, preview_only=True)
    assert "cid:" not in "".join(draft.sstk)
    assert any(c.cid == 85 for run in draft.var for c in run)
    assert not draft.readonly_formula_contexts


def test_progress_and_history_count_each_recovered_paragraph_once(tmp_path):
    store = HistoryStore(tmp_path)
    task = TaskRecorder("entry", "test.pdf", {}, store=store)
    tracker = TranslationProgressTracker(1, task.progress)
    tracker.preserve(1, 3, "formula_mismatch")
    tracker.page_completed(1)
    tracker.emit("finalizing")
    tracker.emit("complete")
    task.finish("completed")
    assert store.get("entry")["progress"]["preserved"] == [[1, 3, "formula_mismatch"]]
    assert [r["kind"] for r in store.events("entry")].count("preserved") == 1


def test_full_scan_and_unknown_page_are_not_reported_as_a_first_paragraph(tmp_path):
    from pdf2zh.history_ui import _status
    from pdf2zh.translation_history import preserved_count

    store = HistoryStore(tmp_path)
    task = TaskRecorder("review", "sample.pdf", {}, store=store)
    tracker = TranslationProgressTracker(3, task.progress)
    tracker.preserve(3, 1, "unmasked_scan")
    tracker.preserve(2, 5, "number_mismatch")
    tracker.preserve(None, 9, "unavailable_glyph")
    tracker.emit("complete")
    task.finish("completed")
    row = store.get("review")
    assert preserved_count(row["progress"]["preserved"]) == "1 个扫描页、2 段"
    assert _status(row) == "已完成（需复核）"
    assert _status({**row, "status": "failed"}) == "失败"
    assert _status({"status": "completed"}) == "已完成"
    details = [e["detail"] for e in store.events("review") if e["kind"] == "preserved"]
    assert "第 3 页保留原文" in details[0] and "扫描页" in details[0]
    assert "第 2 页第 5 段" in details[1]
    assert "Precise 请求 9" in details[2]


def test_parallel_dispatch_keeps_formula_ids_and_plans_in_page_order():
    rows = [SimpleNamespace(inline_addresses=False) for _ in range(2)]
    final = [SimpleNamespace(inline_addresses=False) for _ in rows]
    formulas = {3: "a", 9: "b"}
    pool = ParagraphPool(2)

    def translate(texts, paragraphs, *, plans, readonly_formula_contexts):
        assert readonly_formula_contexts == formulas
        paragraphs[0].inline_addresses = plans[0] == "A"
        return [plans[0] + texts[0]]

    try:
        pool.submit(
            ["{v9}", "{v3}"],
            rows,
            translate,
            dict(plans=["A", "B"], readonly_formula_contexts=formulas),
        )
        pool.begin_render(lambda: None)
        assert pool.take(["{v9}", "{v3}"], final) == ["A{v9}", "B{v3}"]
        assert [r.inline_addresses for r in final] == [True, False]
    finally:
        pool.close()


def test_failed_scientific_item_keeps_valid_siblings_and_never_caches_source():
    from pdf2zh.codex_errors import CodexTranslationValidationError

    converter, _ = page_with_lines([], "Times-Roman")
    backend = converter.translator = translator_stub()
    first = "This paragraph describes the measured energy."
    broken = "A private unpublished scientific result."
    last = "The instrument records the pulse."
    translations = {first: "本段介绍测得的能量。", last: "仪器记录脉冲。"}
    backend._run_batch_translation = lambda texts, **kw: [
        translations.get(t, t) for t in texts
    ]
    source = [first, broken, last]
    paragraphs = [paragraph() for _ in source]
    targets = converter._translate_planned_segments(source, paragraphs, [], 400, 600)
    assert targets == [translations[first], broken, translations[last]]
    assert [p.preservation_reason for p in paragraphs] == [
        None,
        "validation_failed",
        None,
    ]
    assert backend.cache.get(broken) is None
    assert backend.cache.get(last) == translations[last]
    with pytest.raises(CodexTranslationValidationError) as exc:
        backend.translate_batch(source)
    assert exc.value.results_for(source) == (
        translations[first],
        None,
        translations[last],
    )
    assert exc.value.results_for(list(source)) is None
    assert broken not in str(exc.value)


def test_rejected_batch_part_cannot_be_applied_to_a_different_request():
    from pdf2zh.codex_errors import CodexPermanentError, CodexTranslationValidationError
    from pdf2zh.converter import _guard_batch

    notes = []

    def invalid(texts):
        raise CodexTranslationValidationError("invalid").attach_results(
            list(texts), [None]
        )

    def abort(_):
        raise CodexPermanentError("no service")

    with pytest.raises(CodexTranslationValidationError):
        _guard_batch(invalid, ["one"], lambda *a: notes.append(a))
    with pytest.raises(CodexPermanentError):
        _guard_batch(abort, ["one"], lambda *a: notes.append(a))
    assert not notes
