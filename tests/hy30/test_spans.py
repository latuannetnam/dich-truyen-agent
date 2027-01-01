"""Tests for slot fitting, output cap estimation, safe span splitting, and half-split retry."""

import pytest

from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm
from tools.hybrid_benchmark.hy30.spans import (
    check_cover,
    fit_span_prompt,
    fits,
    generate_span_with_single_split,
    is_truncated_output,
    limit,
    plan_t_spans,
    pool_dual_slot_cap,
)


def test_source_colon_is_valid_only_for_normal_stop():
    args = dict(
        source_span="他问：", text="Anh hỏi:", truncated=False, completion_tokens=32
    )
    assert not is_truncated_output(**args, finish_reason="stop")
    assert is_truncated_output(**args, finish_reason="length")
    assert is_truncated_output(
        **{**args, "source_span": "他问。"}, finish_reason="stop"
    )


def test_span_boundaries():
    assert fits(3840, 8192) and not fits(3841, 8192)
    assert fits(12032, 16384) and not fits(12033, 16384)
    assert limit([2.0] * 20) == 1780
    assert pool_dual_slot_cap([1.5, 2.0], [2.0, 2.0]) == 1780
    check_cover([(0, 3), (3, 7)], 7)
    with pytest.raises(ValueError):
        check_cover([(0, 3), (4, 7)], 7)
    with pytest.raises(ValueError):
        limit([])
    with pytest.raises(ValueError):
        limit([float("nan")])


def test_fit_span_prompt_trims_examples_optional_then_tail_sentences():
    ctx = GlossaryContext(
        chapter_id=1,
        terms={
            "甲": GlossaryContextTerm(
                translation="Giáp", category="character", is_canonical=True
            ),
            "剑": GlossaryContextTerm(
                translation="kiếm", category="item", is_canonical=False
            ),
        },
    )
    style = {"name": "tien_hiep", "examples": [{"chinese": "a", "vietnamese": "b"}]}
    tail = "第一句。第二句。"

    def counter(messages):
        text = messages[0]["content"]
        # Over-budget until examples dropped and oldest tail sentence dropped.
        return 3900 if "第一句。" in text else 3000

    fitted = fit_span_prompt(
        mode="H3",
        raw_span="甲持剑。",
        chapter_ctx=ctx,
        style=style,
        tail=tail,
        slot=8192,
        count_prompt=counter,
    )
    assert fitted["fits"] is True
    assert fitted["dropped"]["tail_sentences"] >= 1
    assert "Giáp" in fitted["messages"][0]["content"]
    assert "第二句。" in fitted["messages"][0]["content"]

    # If it never fits even after trimming, report needs_smaller_span instead of dropping required terms or all tail.
    over = fit_span_prompt(
        mode="H3",
        raw_span="甲持剑。",
        chapter_ctx=ctx,
        style=style,
        tail=tail,
        slot=8192,
        count_prompt=lambda _m: 5000,
    )
    assert over["fits"] is False
    assert over["reason"] == "needs_smaller_span"


def test_plan_t_spans_respects_brackets_and_routes_unsplittable():
    text = "第一段。【系统提示。不要切断。】\n\n第二段结束。"
    planned = plan_t_spans(text, cap_cjk=8)
    assert planned["status"] == "local"
    assert "".join(text[lo:hi] for lo, hi in planned["spans"]) == text
    check_cover(planned["spans"], len(text))

    # Unsplittable single bracketed sentence -> incomplete for local, agy for hybrid.
    bad = "【" + "甲" * 10 + "】"
    assert plan_t_spans(bad, cap_cjk=5, local_only=True)["status"] == "incomplete"
    assert plan_t_spans(bad, cap_cjk=5, local_only=False)["status"] == "agy"


def test_truncation_discards_and_splits_once_retaining_all_costs():
    text = "第一句完了。第二句完了。第三句完了。第四句完了。"
    seen_calls: list[tuple[tuple[int, int], str]] = []

    def gen_ok_on_split(span, tail):
        seen_calls.append((span, tail))
        if len(seen_calls) == 1:
            return {
                "content": "Đoạn cụt,",
                "finish_reason": "length",
                "truncated": True,
                "completion_tokens": 4096,
            }
        return {
            "content": f"OK-{span[0]}-{span[1]}.",
            "finish_reason": "stop",
            "truncated": False,
            "completion_tokens": 20,
        }

    res = generate_span_with_single_split(
        text, (0, len(text)), gen_ok_on_split, initial_tail="TAIL"
    )
    assert res["status"] == "ok" and res["split_used"] is True
    assert len(res["attempts"]) == 3
    assert "Đoạn cụt" not in res["text"]
    # Right child receives left child's output as tail.
    assert seen_calls[2][1].startswith("OK-")
    check_cover(res["spans"], len(text))

    # Child still truncated -> incomplete (no second recursive split).
    res2 = generate_span_with_single_split(
        text,
        (0, len(text)),
        lambda _s, _t: {
            "content": "cut",
            "finish_reason": "length",
            "truncated": True,
            "completion_tokens": 4096,
        },
    )
    assert res2["status"] == "incomplete"
    assert len(res2["attempts"]) == 2
    assert is_truncated_output(
        finish_reason="stop", truncated=False, completion_tokens=10, text="x,"
    )
