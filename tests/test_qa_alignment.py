from __future__ import annotations

from dich_truyen_agent.orchestrator.qa_alignment import (
    align,
    audit_batches,
    validate_coverage,
)


def test_full_coverage_requires_exact_ownership():
    assert validate_coverage({"a", "b"}, ["a", "b"])
    assert not validate_coverage({"a", "b"}, ["a", "a", "b"])
    assert not validate_coverage({"a", "b"}, ["a"])


def test_align_two_to_one_one_to_two_extra_target_and_header_scene():
    raw = "第一章 山门\n林青走进山门。他停下脚步。\n————\n第一句。\n第二句。"
    vi = (
        "# Chương 1: Sơn Môn\n\n"
        "Lâm Thanh bước vào sơn môn.\nHắn dừng bước lại.\n"
        "————\n"
        "Câu thứ nhất. Câu thứ hai.\n"
        "Một câu thừa hoàn toàn không có trong nguyên tác."
    )
    regions = align(raw, vi)
    assert regions[0]["kind"] == "header"
    assert any(r["kind"] == "scene" for r in regions)
    assert any(len(r["target_ids"]) == 2 for r in regions)  # 1:2
    assert any(len(r["source_ids"]) == 2 for r in regions)  # 2:1
    assert any("unmatched_target" in r["risk"] for r in regions)

    # Full mode owns every region ID exactly once across batches
    batches = audit_batches(regions, "full", 1200)
    owners = [rid for b in batches for rid in b["region_ids"]]
    required = {r["id"] for r in regions}
    assert validate_coverage(required, owners)


def test_balanced_brackets_missing_payload_number_and_neighbor_hash():
    raw = "第一句。\n【获得灵石100块】\n第三句。"
    vi_a = "Câu đầu.\n[Nhận được linh thạch 10]\nCâu thứ ba."
    vi_b = "Câu đầu.\n[Nhận được linh thạch 10]\nCâu thứ ba đã sửa."

    reg_a = align(raw, vi_a)
    reg_b = align(raw, vi_b)
    # Balanced [ ] still flagged for payload number mismatch
    assert "bracket_payload_number_mismatch" in reg_a[1]["risk"]
    # Modifying adjacent sentence invalidates region 1's input_hash
    assert reg_a[1]["input_hash"] != reg_b[1]["input_hash"]
    # Selective mode picks only risky/uncertain regions
    sel = audit_batches(reg_a, "selective", 4096)
    sel_ids = [rid for b in sel for rid in b["region_ids"]]
    assert reg_a[1]["id"] in sel_ids
    assert reg_a[0]["id"] not in sel_ids


def test_header_ordinal_and_chinese_arabic_numeral_equivalence():
    # Header ordinals match across Chinese/Arabic numerals
    r_ok = align("第四章 山门\n第六百七十二章 标题", "# Chương 4: Sơn Môn\nCâu hai.")
    assert r_ok[0]["kind"] == "header"
    assert "number_mismatch" not in r_ok[0]["risk"]

    r_ok_big = align("第六百七十二章 标题\n正文。", "# Chương 672: Tiêu Đề\nChính văn.")
    assert "number_mismatch" not in r_ok_big[0]["risk"]

    r_bad = align("第四章 山门\n正文。", "# Chương 5: Sơn Môn\nChính văn.")
    assert "number_mismatch" in r_bad[0]["risk"]

    # Body Chinese↔Arabic numerals match, real mismatch still flagged
    body_ok = align("他取出三百灵石。", "Hắn lấy ra 300 linh thạch.")
    assert "number_mismatch" not in body_ok[0]["risk"]

    body_bad = align("【获得灵石100块】", "[Nhận được linh thạch 10]")
    assert "number_mismatch" in body_bad[0]["risk"]
    assert "bracket_payload_number_mismatch" in body_bad[0]["risk"]


def test_clean_split_not_uncertain_while_bad_split_is_uncertain():
    # Clean 1:2 split with normal ~2.5x ratio and no anchor mismatch -> uncertain=False
    src = "林青走进山门，目光环顾四周的古老殿宇，心中暗自赞叹不已。"
    vi_1 = "Lâm Thanh bước vào sơn môn, ánh mắt đảo quanh những cổ điện nguy nga,"
    vi_2 = "trong lòng thầm cảm thán không dứt."
    regs_clean = align(src, f"{vi_1}\n{vi_2}")
    assert len(regs_clean) == 1
    assert len(regs_clean[0]["target_ids"]) == 2
    assert regs_clean[0]["uncertain"] is False

    # Badly mismatched 1:2 split (very short ratio or anchor mismatch) -> uncertain=True
    regs_bad = align(src, "Quá ngắn.\nNgắn.")
    assert regs_bad[0]["uncertain"] is True


def test_dedup_leading_chapter_headers_and_alignment_no_s2_shift():
    from dich_truyen_agent.orchestrator.qa_alignment import (
        dedup_leading_chapter_headers,
    )

    raw_dup = "第四章 山门\n第四章 山门\n林青走进山门。\n他停下脚步。"
    assert (
        dedup_leading_chapter_headers(raw_dup)
        == "第四章 山门\n林青走进山门。\n他停下脚步。"
    )
    # Single header untouched
    raw_single = "第四章 山门\n林青走进山门。"
    assert dedup_leading_chapter_headers(raw_single) == raw_single

    vi = "# Chương 4: Sơn Môn\n\nLâm Thanh bước vào sơn môn.\nHắn dừng bước lại."
    regs = align(raw_dup, vi)
    assert regs[0]["kind"] == "header"
    assert regs[0]["source_ids"] == ["s1", "s2"]
    assert "number_mismatch" not in regs[0]["risk"]
    assert all("number_mismatch" not in r["risk"] for r in regs)
    assert all(not r["uncertain"] for r in regs)
