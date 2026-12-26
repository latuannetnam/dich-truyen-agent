from dataclasses import replace

import pytest

from dich_truyen_agent.orchestrator.hybrid_chunks import (
    plan_ranges,
    rebuild_source,
    split_for_budget,
    split_for_retry,
)


def test_retry_preserves_exact_divider_group_and_offsets():
    raw = "甲。\r\n" * 8 + "————\r\n***\r\n" + "乙。\r\n" * 8
    (root,) = plan_ranges(raw, 4000, chapter_id=23)
    left, right = split_for_retry(raw, root)
    marker = left.boundary_after
    assert marker is not None
    assert raw[marker.start : marker.end] == "————\r\n***\r\n"
    assert marker.line_count == 2
    assert left.start == 0 and right.end == len(raw)
    assert left.end == marker.start and right.start == marker.end
    assert left.parent_id == right.parent_id == root.id
    assert not left.continuation and right.continuation
    assert split_for_retry(raw, right) is None
    assert rebuild_source(raw, [left, right]) == raw
    assert split_for_retry(raw, root) == (left, right)


def test_budget_cut_keeps_retry_available_and_transfers_boundary():
    raw = "甲。\n" * 8 + "---\n" + "甲。\n" * 8
    first, second = plan_ranges(raw, 8)
    left, right = split_for_budget(raw, first)
    assert right.boundary_after == first.boundary_after
    assert split_for_retry(raw, right) is not None
    assert rebuild_source(raw, [left, right, second]) == raw


def test_nested_dialogue_across_lines_and_sentence_punctuation():
    quote = "“甲。\r\n「乙？！\r\n丙。」丁。”"
    raw = "甲！？" + quote + "丙。丁。"
    parts = plan_ranges(raw, 2)
    assert len(parts) > 1
    assert any(quote in raw[p.start : p.end] for p in parts)
    assert rebuild_source(raw, parts) == raw


@pytest.mark.parametrize("raw", ["。！？\r\n———", "甲" * 100, "甲。！？\n---\n。"])
def test_no_punctuation_only_children_or_unsafe_cuts(raw):
    if not any(c.isalnum() for c in raw):
        with pytest.raises(ValueError):
            plan_ranges(raw, 1)
        return
    (root,) = plan_ranges(raw, 1)
    assert split_for_retry(raw, root) is None


def test_non_cjk_midpoint_and_gap_overlap_validation():
    raw = "word.\r\n" * 4
    (root,) = plan_ranges(raw, 4000)
    left, right = split_for_retry(raw, root)
    assert left.end == right.start == len(raw) // 2
    for bad in (
        [left],
        [right],
        [right, left],
        [left, replace(right, start=right.start - 1)],
    ):
        with pytest.raises(ValueError):
            rebuild_source(raw, bad)


def test_adjacent_quoted_sentences_can_split_between_closed_dialogues():
    raw = "“甲！？”“乙……”"
    left, right = plan_ranges(raw, 1)
    assert raw[left.start : left.end] == "“甲！？”"
    assert raw[right.start : right.end] == "“乙……”"


def test_oversized_paragraph_can_split_near_target_without_tiny_tail():
    raw = "甲" * 7 + "。" + "乙" * 5 + "。" + "丙。"
    parts = plan_ranges(raw, 10)
    assert [p.cjk_count for p in parts] == [7, 6]


def test_decimal_point_is_not_a_sentence_boundary():
    raw = "他有3.14两银子。"
    (root,) = plan_ranges(raw, 2)
    assert split_for_retry(raw, root) is None


def test_continued_dialogue_reopens_at_line_start_and_closes_before_narration():
    raw = "“甲。\n  “乙。”\n丙。\n丁。"
    (root,) = plan_ranges(raw, 4000)
    left, right = split_for_retry(raw, root)
    assert raw[left.start : left.end] == "“甲。\n  “乙。”\n"
    assert raw[right.start : right.end] == "丙。\n丁。"
    assert rebuild_source(raw, [left, right]) == raw


def test_matching_same_mark_nested_quote_is_not_a_continuation():
    raw = "“甲。\n“乙。”\n丙。”\n丁。"
    (root,) = plan_ranges(raw, 4000)
    left, right = split_for_retry(raw, root)
    assert raw[left.start : left.end] == "“甲。\n“乙。”\n丙。”\n"
    assert raw[right.start : right.end] == "丁。"


def test_later_continuation_cannot_open_a_boundary_in_nested_dialogue():
    first = "“甲。\n“乙。”\n丙。”\n"
    second = "“丁。\n“戊。”"
    raw = first + second
    (root,) = plan_ranges(raw, 4000)
    left, right = split_for_retry(raw, root)
    assert raw[left.start : left.end] == first
    assert raw[right.start : right.end] == second
