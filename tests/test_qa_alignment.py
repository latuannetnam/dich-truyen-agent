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
