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


def test_scene_priority_and_tone():
    from dich_truyen_agent.orchestrator.hybrid_chunks import scene_target

    def target(text, tone="archaic", characters=0):
        return scene_target(text, tone=tone, characters=characters)

    assert target("诗曰" + "“甲。”\n" * 4, "modern") == 1400
    assert target("之" * 12 + "甲" * 188) == 1400
    assert target("之" * 12 + "甲" * 187) == 3200
    assert target("之" * 12 + "甲" * 189) == 3200
    assert target("之" * 12 + "甲" * 188, "modern") == 3200
    assert target("“甲。”\n" * 4) == 1800
    assert target("“甲。”\n乙。") == 2200
    lines = "问：“甲。”\n" * 3
    assert target(lines, characters=3) == 1800
    assert target("第一章 标题\n" + lines + "乙。\n" * 7) == 2200
    assert target(lines + "乙。\n" * 6) == 2200
    assert target(lines + "乙。\n" * 8) == 3200
    assert target("甲" * 3500 + "碑文") == target("甲\n---\n碑文") == 3200


def _plan(raw, **opts):
    from dich_truyen_agent.models import GlossaryContext
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig
    from dich_truyen_agent.orchestrator.hybrid_chunks import plan_chapter

    cfg = OrchestratorConfig(
        workspace_root=".", hybrid_quality_profile="balanced", **opts
    )
    ctx = GlossaryContext(chapter_id=7, terms={})
    plans = plan_chapter(raw, ctx, cfg, tone="archaic")
    assert rebuild_source(raw, plans) == raw
    return plans


def test_overrides_and_short_tail():
    raw = ("甲" * 100 + "。\n") * 60
    assert [p.cjk_count for p in _plan(raw)] == [3200, 2800]
    assert [p.cjk_count for p in _plan(raw, hybrid_chunk_target_cjk=4000)] == [
        4000,
        2000,
    ]
    short = raw[: 24 * 102] + "乙" * 48
    assert _plan(short)[0].cjk_count == 2448
    assert len(_plan(short, hybrid_chunk_threshold_cjk=2447)) == 2
    assert (
        len(_plan(short, hybrid_chunk_threshold_cjk=2448, hybrid_chunk_target_cjk=1000))
        == 1
    )
    assert [
        p.cjk_count
        for p in _plan(
            short, hybrid_chunk_threshold_cjk=2000, hybrid_chunk_target_cjk=2400
        )
    ] == [1200, 1248]
    assert len(_plan(raw[: 39 * 102])) == 1
    assert len(_plan(raw[: 41 * 102])) == 2


def test_scene_tie_and_nearby_markers():
    raw = (
        "甲" * 1500
        + "。\n---\n"
        + "乙" * 500
        + "。\n"
        + "丙" * 500
        + "。\n***\n"
        + "丁" * 900
    )
    first, second = _plan(raw, hybrid_chunk_target_cjk=2000)
    assert first.cjk_count == 1500 and first.boundary_after
    assert len(second.markers) == 1
    raw = "甲" * 2000 + "。\n---\n乙。\n***\n丙。"
    plans = _plan(raw, hybrid_chunk_target_cjk=2000)
    assert sum(len(p.markers) + bool(p.boundary_after) for p in plans) == 2
    assert raw[plans[-1].start : plans[-1].end].endswith("丙。")
    with pytest.raises(ValueError):
        rebuild_source(raw, [plans[0], replace(plans[1], markers=())])


def test_character_snapshot_and_classification_after_boundary():
    from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig
    from dich_truyen_agent.orchestrator.hybrid_chunks import plan_chapter

    ctx = GlossaryContext(
        chapter_id=8,
        terms={
            k: GlossaryContextTerm(translation=v, category="character")
            for k, v in zip("甲乙丙", ["Giáp", "Ất", "Bính"])
        },
    )
    raw = "甲乙丙\n" + "答：“是。”\n" * 3 + "丁" * 1791 + "。\n---\n诗曰" + "甲" * 2000
    plans = plan_chapter(
        raw,
        ctx,
        OrchestratorConfig(workspace_root=".", hybrid_quality_profile="balanced"),
        tone="modern",
    )
    assert [p.scene_class for p in plans] == ["multi_speaker", "classical"]
    assert plans[0].boundary_after and plans[0].cjk_count == 1800
    assert rebuild_source(raw, plans) == raw


def test_merge_only_a_short_tail_and_keep_scene_with_substantial_tail():
    raw = "甲" * 2500 + "。\n---\n" + "乙" * 1200
    first, second = _plan(raw)
    assert first.boundary_after and second.cjk_count == 1200
    assert len(_plan("甲" * 3200 + "。\n---\n" + "乙" * 799)) == 1
    assert len(_plan("甲" * 3200 + "。\n---\n" + "乙" * 800)) == 2
