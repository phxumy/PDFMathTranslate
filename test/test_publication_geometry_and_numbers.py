"""End-to-end checks for sparse title pages and bilingual quantity notation."""

from types import SimpleNamespace

import pytest
from test_cm_prose_and_region_recovery import run

from pdf2zh.content_contract import ContentContract
from pdf2zh.formula_geometry import join_leading_relations
from pdf2zh.identity_layout import _centered_cover_metadata
from pdf2zh.translation_quality import measurement_spans
from pdf2zh.translation_policy import (
    ROLE_PRESERVE,
    ROLE_TRANSLATE,
    DocumentTranslationPolicy,
    SourceSegment,
)


@pytest.mark.parametrize(
    "source,target,valid",
    [
        ("At sub-1 mW power", "功率低于 1 mW 时", True),
        ("At sub-1 mW power", "功率为 -1 mW 时", False),
        ("2-to-20 GHz controller", "2 至 20 GHz 控制器", True),
        ("2-to-20 GHz controller", "2 至 20 MHz 控制器", False),
        ("2-to-20 GHz at 4 mW", "2 至 20 GHz，功耗 4 mW", True),
        ("2-to-20 GHz controller", "2 至 −20 GHz 控制器", False),
        ("2 to -20 GHz", "2 至 20 GHz", False),
        ("2-to--20 GHz", "2 至 20 GHz", False),
        ("2-D grid", "二维网格", True),
        ("2-D grid", "三维网格", False),
        ("4 mW/qubit", "4 mW/量子比特", True),
        ("4 mW/qubit", "4 mW/通道", False),
        ("4 mW/Qubit", "4 mW/量子比特", True),
        ("4 mW/Qubit", "4 mW", False),
        ("4 mW/Channel", "4 mW/量子比特", False),
        ("in the early 1980s and mid-1990s", "20世纪80年代初和20世纪90年代中期", True),
        ("in the 1980s", "19世纪80年代", False),
        ("in the 1980s", "20世纪90年代", False),
        ("in the 1980s", "20世纪80年代和20世纪80年代", False),
        ("in mid-1996", "1996年年中", True),
        ("at -1996 mV", "在 1996 mV 时", False),
        ("see p.3", "见第 3 页", True),
        ("5.5 µW/channel", "5.5 μW/通道", True),
        ("5.5 µW/channel", "5.5 mW/通道", False),
        ("At -1 mW power", "功率为 1 mW 时", False),
        ("From 300 down to 4 K", "从 300 K 降至 4 K", True),
        ("From 300 down to 4 K", "从 300 mK 降至 4 K", False),
        ("From 300 down to 4 K", "从 300 K 降至 4 mK", False),
        ("A width of 300 and 4 K", "宽度为 300 K，温度为 4 K", False),
        (
            "At 10 and 32 ns edge duration, respectively",
            "边沿时长分别为 10 ns 和 32 ns",
            True,
        ),
        ("For 70 and 100 ns, respectively", "分别持续 70 ns 和 100 ns", True),
        ("Two frequencies are 1.3 and 1.4 GHz", "频率分别为 1.3 GHz 和 1.4 GHz", True),
        ("Two frequencies are 1.3 and 1.4 GHz", "频率分别为 1.4 GHz 和 1.3 GHz", False),
        ("Two frequencies are 1.3 and 1.4 GHz", "频率分别为 1.3 MHz 和 1.4 GHz", False),
        ("Two frequencies are 1.3 and 1.4 GHz", "频率分别为 1.3 GHz 和 1.4", False),
        ("More than eight times", "超过 8 倍", True),
        ("More than eight times", "超过 7 倍", False),
        ("100 times smaller", "缩小到原来的 1/100", True),
        ("100 times smaller", "缩小到原来的 2/100", False),
        ("one part in 1000", "千分之一", True),
        ("one part in 1,000", "千分之一", True),
        ("one part in 1000", "1/1000", True),
        ("one part in 1000", "万分之一", False),
        ("one part in 1000", "两千分之一", False),
        ("one part in 1000", "千分之一和 1000", False),
        ("Rates of 3 percent", "三维", False),
        ("A 3D device in a 3D cavity", "三维腔中的三维器件", True),
        ("Below 3D", "十三维以下", False),
        ("Below 3D", "二维以下", False),
        (
            "sub-unity contrast, near unity accuracy",
            "对比度低于1，准确率接近于 1",
            True,
        ),
        ("sub-unity contrast", "对比度高于1", False),
        ("above unity", "大于 1.2", False),
        ("near unity", "接近1 ms", False),
        ("near unity, 0.5 ms", "接近1，0.8 ms", False),
        ("a 3D cell with 8 MHz drive", "三维单元，驱动为 8 GHz", False),
        ("Cooling for 24 hours at the 4-K stage", "在 4 K 冷板上冷却 24 小时", True),
        ("Cooling for 24 hours at the 4-K stage", "在 4 mK 冷板上冷却 24 小时", False),
        ("Measured 98.02 and 99.20%", "测得 98.02% 和 99.20%", True),
        ("From 98.02 to 97.98%", "从 98.02% 降至 97.98%", True),
        ("From 98.02 to 97.98%", "从 98.02 降至 97.98", False),
        ("From 98.02 to 97.98%", "从 98.02% 降至 97.99%", False),
        ("At 10 K and 30%", "在 10% 和 30% 下", False),
        ("At 8 and 10%, 8 s", "在 8% 和 10% 下，8% 秒", False),
        ("Fig.5 shows 50 Ω at 4K", "图 5 显示在 4 K 下为 50 Ω", True),
        ("Fig.5 shows 50 Ω at 4K", "图 5 显示在 4 mK 下为 50 Ω", False),
        ("Measured a gain .5", "测得增益 5", False),
        ("Figs. 4(d)-4(f)", "图4(d)–4(f)", True),
        ("pre- and post-4.2 K cooldown", "冷却至4.2 K前后", True),
        ("at -4.2 K", "在 4.2 K 下", False),
        ("in a range of-0.5 V to 0 V", "在 −0.5 V 至 0 V 范围", True),
        ("in a range of-0.5 V to 0 V", "在 0.5 V 至 0 V 范围", False),
        ("[12] Smith D 1991 A new method", "[12] Smith D 1991 一种新方法", True),
        (
            "[3] Q. Lee, “19.2 A 110mK circuit,” in IEEE",
            "[3] Q. Lee, “19.2 一种 110 mK 电路,” in IEEE",
            True,
        ),
        (
            "[3] Q. Lee, “19.2 A 110mK circuit,” in IEEE",
            "[3] Q. Lee, “19.3 一种 110 mK 电路,” in IEEE",
            False,
        ),
        ("19.2 A at 110 mK", "110 mK 下为 19.2 mA", False),
        ("17 A month earlier, I read a report", "17 一个月前我读了一份报告", True),
        ("17 A current in the circuit", "电路中的电流为 17 mA", False),
        (
            "[9] Nash J 2019 A CMOS dynamic memory",
            "[9] Nash J 2019 一种 CMOS 动态存储器",
            True,
        ),
        ("[9] measured 2019 A under load", "[9] 在负载下测得 2019 mA", False),
        ("at 1991 A under load", "负载电流为 1991 K", False),
        ("500 Gigahertz", "500 吉赫兹", True),
        ("500 Gigahertz", "500 MHz", False),
    ],
)
def test_numeric_proof(source, target, valid):
    assert (ContentContract.capture(source, {}).violation(target, {}) is None) == valid


def test_signed_values_and_hyphenated_range_ends_are_compared_separately():
    values = {"{v0}": "\u2009", "{v1}": "\u2009°C—", "{v2}": " dB"}
    a = ContentContract.capture("from –60 to  –120{v0}dBm", values)
    assert a.violation("从 −60 到 −120{v0}dBm", values) is None
    assert a.violation("从 60 到 −120{v0}dBm", values) is not None
    b = ContentContract.capture("at –40{v1}the limit", values)
    assert b.violation("为 −40{v1}下限", values) is None
    assert b.violation("为 40{v1}下限", values)
    c = ContentContract.capture("d.c.-to-10{v0}GHz", values)
    assert c.violation("直流至 10{v0}GHz", values) is None
    assert c.violation("直流至 −10{v0}GHz", values)
    d = ContentContract.capture("the –20{v2} port", values)
    assert d.violation("−20{v2} 端口", values) is None
    assert d.violation("20{v2} 端口", values)
    e = ContentContract.capture("at 4–8{v0}GHz", values)
    assert e.violation("4 至 8{v0}GHz", values) is None
    assert e.violation("4 至 −8{v0}GHz", values)


@pytest.mark.parametrize(
    "source,target,valid",
    [
        ("a distance-3 surface code", "码距为 3 的表面码", True),
        ("number of length-2 paths", "长度为 2 的路径数", True),
        ("a distance-3 surface code", "码距为 −3 的表面码", False),
        ("a distance -3 units", "距离 3 个单位", False),
        ("a distance-3 m", "距离 3 m", False),
        ("a distance−3 surface code", "码距为 3 的表面码", False),
        ("a single-pole-4-throw switch", "单刀 4 掷开关", True),
        ("a rank-5 tensor", "一个 4 阶张量", False),
    ],
)
def test_noun_counts_do_not_hide_a_negative_input(source, target, valid):
    assert (ContentContract.capture(source, {}).violation(target, {}) is None) == valid


def test_hyphenated_bound_requires_a_known_measurement():
    values = {"{v0}": "μs"}
    threshold = ContentContract.capture("sub-100-{v0} timing", values)
    assert threshold.violation("耗时低于 100-{v0}", values) is None
    assert threshold.violation("耗时低于 101-{v0}", values) == "number_mismatch"
    negative = ContentContract.capture("At -100 {v0}", values)
    assert negative.violation("在 100 {v0} 时", values) == "number_mismatch"


@pytest.mark.parametrize(
    "source,target,valid",
    [
        ("nearly 3 billion", "约 30 亿", True),
        ("nearly 3 billion", "约 3 亿", False),
        ("2.8 billion", "28亿", True),
        ("2.8 billion", "2.8", False),
        ("100 million and 10 million", "一亿和一千万", True),
        ("100 million", "一千万", False),
        ("100 million", "100", False),
        ("422 million", "4.22 亿", True),
        ("422 million", "4.23 亿", False),
        ("0.05 million", "50000", True),
        ("1 million", "1.000001 百万", False),
        ("0.0000001 million", "0.1", True),
    ],
)
def test_written_number_scales_must_match_exactly(source, target, valid):
    assert (ContentContract.capture(source, {}).violation(target, {}) is None) == valid


def test_threshold_with_protected_gap_or_exponent_keeps_its_unit_and_sign():
    values = {"{v1}": "\u2009", "{v2}": "−14", "{v3}": "x"}
    line = ContentContract.capture("sub-10{v1}MHz linewidth", values)
    assert line.violation("线宽低于 10{v1}MHz", values) is None
    assert line.violation("线宽低于 10{v1}GHz", values) == "measurement_mismatch"
    assert line.violation("线宽低于 −10{v1}MHz", values) == "number_mismatch"
    power = ContentContract.capture("sub-10{v2} at 5 s", values)
    assert power.violation("5 s 时低于 10{v2}", values) is None
    assert power.violation("5 s 时低于 10，见 {v2}", values) is not None
    assert ContentContract.capture("at -10{v2}", values).violation("为 10{v2}", values)
    assert ContentContract.capture("sub-10{v3}", values).violation(
        "低于 10{v3}", values
    )


def test_negative_value_after_protected_equality_does_not_lose_sign_or_magnitude():
    values = {"{v1}": "=", "{v2}": "–1"}
    bound = ContentContract.capture("Noise {v1} –116 dBc Hz{v2}", values)
    assert bound.violation("噪声{v1} −116 dBc Hz{v2}", values) is None
    for n in ("116", "−3116"):
        assert bound.violation("噪声{v1} " + n + " dBc Hz{v2}", values)
    duration = ContentContract.capture("for 30 seconds", {})
    assert duration.violation("持续 30 秒", {}) is None
    assert duration.violation("持续 30 分钟", {})


def test_numbered_presentation_after_author_list_is_not_an_ampere_rating():
    line = (
        "37. Lee J. et al. 12.2 A scalable amplifier. In 2021 International Conference"
    )
    target = line.replace("A scalable amplifier", "可扩展放大器")
    assert ContentContract.capture(line, {}).violation(target, {}) is None
    assert ContentContract.capture(line, {}).violation(
        target.replace("12.2", "12.3"), {}
    )
    assert ContentContract.capture("12.2 A at the output", {}).violation(
        "输出为 12.2 mA", {}
    )


def test_single_centered_author_address_date_block():
    from pdf2zh.identity_layout import front_matter_rows

    def line(s, x, y):
        return dict(bbox=(x, y, 600 - x, y + 9), spans=[dict(text=s, size=9)])

    authors = line("F. Morgan, S. Davis, M. Yu", 80, 80)
    address = line("University of Melbourne, Melbourne, Australia", 70, 90)
    date = line("(Dated: February 5, 2021)", 180, 100)
    found = list(front_matter_rows([dict(lines=[authors, address, date])], 800))
    assert ("publisher_identity", authors["bbox"]) in found
    assert ("centered_affiliation", address["bbox"]) in found
    assert ("publication_dates", date["bbox"]) in found
    address["bbox"] = (120, 90, 530, 99)
    assert ("publisher_identity", authors["bbox"]) not in list(
        front_matter_rows([dict(lines=[authors, address, date])], 800)
    )


def test_author_and_doi_rows_on_a_multiblock_cover_need_alignment():
    def row(text, y, em=10, x=40):
        return dict(bbox=(x, y, 380, y + em), spans=[dict(text=text, size=em)])

    t = row("A study of resonators", 120, 16)
    first = row("T. Bell, J. Wang,", 140)
    last = row("and F. Bertrand", 154)
    cite = row("J. Exp. 98, 10044 — Published 21 May 2026", 168)
    doi = row("DOI: 10.1234/abcd.10044", 182)
    rows = [dict(lines=[t, first]), dict(lines=[last, cite, doi])]
    assert set(_centered_cover_metadata(rows, 600)) == {
        ("publisher_identity", first["bbox"]),
        ("publisher_identity", last["bbox"]),
        ("publisher_identity", doi["bbox"]),
        ("publication_dates", cite["bbox"]),
    }
    for override in (
        row("DOI: incomplete", 182),
        row("DOI: 10.1234/abcd.10044", 182, x=90),
    ):
        assert not list(
            _centered_cover_metadata(
                [dict(lines=[t, first, last, cite, override])], 600
            )
        )


def test_publication_line_translates_only_date_event():
    source = SourceSegment(
        index=0,
        text="J. Data 137, 5060 — Published 7 May 2024",
        page_width=595,
        region_kind="publication_dates",
        page_index=0,
    )
    plan = DocumentTranslationPolicy().plan_segment(source)
    assert [(p.role, p.text) for p in plan.parts] == [
        (ROLE_PRESERVE, "J. Data 137, 5060 — "),
        (ROLE_TRANSLATE, "Published 7 May 2024"),
    ]


def test_scientific_notation_keeps_coefficient_and_exponent_on_one_row():
    source = "The change is from 22 {v1} to 8 {v2}."
    values = {"{v1}": "×10−4", "{v2}": "×10−2"}
    original = ContentContract.capture(source, values)
    assert original.violation("由 22 {v1} 变为 8 {v2}。", values) is None
    assert (
        original.violation("由 8 {v1} 变为 22 {v2}。", values) == "measurement_mismatch"
    )
    assert [source[a:b] for a, b in measurement_spans(source, values)] == [
        "22 {v1}",
        "8 {v2}",
    ]


def test_named_operator_and_argument_can_cross_a_font_boundary():
    values = {"{v1}": "y=[1+", "{v2}": "(x)]", "{v3}": "(x)"}
    text = "取 {v1} exp{v2}，再求 sin {v3}。"
    assert [text[a:b] for a, b in measurement_spans(text, values)] == [
        "{v1} exp{v2}",
        "sin {v3}",
    ]


def test_variable_and_partial_quantities_stay_together_on_their_row():
    text = "取 Ω{v0}，对 50 %、X{v1} 和 0{v2} 建模，参照图 5{v3}。"
    values = {"{v0}": "R≈0.3κ", "{v1}": "/2", "{v2}": ".112", "{v3}": "8"}
    assert [text[a:b] for a, b in measurement_spans(text, values)] == [
        "Ω{v0}",
        "50 %",
        "X{v1}",
        "0{v2}",
    ]
    assert not measurement_spans("Ω\n{v0}", values)


@pytest.mark.parametrize("delta,merged", [(0, True), (-13, False)])
def test_column_opening_relation_meets_only_a_digit_on_its_baseline(delta, merged):
    props = dict(region_kind="plain text", layout_class=2, size=10)
    a = SimpleNamespace(x0=20, x=20, x1=29, y=100, break_offsets=[], **props)
    b = SimpleNamespace(x0=20, x=32, x1=150, y=100 + delta, break_offsets=[8], **props)
    chars = [
        [],
        run("0", 32, 100 + delta, "Text", 10)
        + run("each", 41, 100 + delta, "Text", 10),
    ]
    texts = ["{v0}", "0 each sample was tested"]
    formulas = [run("t=", 20, 100, "Math", 10)]
    owners = [0]
    join_leading_relations(texts, [a, b], formulas, owners, [[]], [0], chars)
    assert (owners == [1]) == merged
    assert (texts[1] == "{v0} each sample was tested") == merged
    assert ("".join(c.get_text() for c in formulas[0]) == "t=0") == merged
    assert (chars[1][0].get_text() == "e") == merged
