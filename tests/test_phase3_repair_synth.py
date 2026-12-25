from __future__ import annotations

import json
import random

from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm
from dich_truyen_agent.orchestrator.hybrid import _apply_line_patches
from dich_truyen_agent.orchestrator.hybrid_quality import verify_chunk_translation
from tools.phase3_sft.repair_synth import synthesize_repair_samples


def _make_sample_pool() -> tuple[list[dict[str, object]], GlossaryContext, str, str]:
    ctx = GlossaryContext(
        chapter_id=120,
        terms={
            "陈平安": GlossaryContextTerm(
                translation="Trần Bình An",
                category="character",
                narrator_pronoun="hắn",
                rejected_aliases=["Trần Bình cũ"],
            ),
            "剑气": GlossaryContextTerm(
                translation="kiếm khí",
                category="term",
            ),
        },
    )
    clean_vi = "\n\n".join(
        [
            "“Trần Bình An ngẩng đầu nhìn trời.”",
            "Hắn nhẹ nhàng vận chuyển kiếm khí giữa đêm tĩnh mịch.",
            "Gió lạnh thổi qua thung lũng dài, lá thu rơi lả tả xuống mặt đá.",
            "Không một ai nói thêm lời nào suốt một nén hương.",
        ]
    )
    raw = "“陈平安抬头看天。”\n\n他轻轻运转剑气，山谷寂静。\n\n秋风吹过。\n\n无人再言。"
    source_pool: list[dict[str, object]] = [
        {
            "book": "kiem-lai",
            "chapter_id": 120,
            "chunk_idx": 1,
            "is_continuation": True,
            "raw_text": raw,
            "vi_text": clean_vi,
            "glossary_ctx": ctx,
            "style_data": {"name": "tien_hiep", "tone": "cổ phong"},
        }
    ]
    return source_pool, ctx, raw, clean_vi


def test_synthesize_repair_samples_covers_all_four_modes_and_roundtrips() -> None:
    source_pool, ctx, raw, clean_vi = _make_sample_pool()
    samples = synthesize_repair_samples(
        source_pool, target_count=4, rng=random.Random(20261225)
    )
    assert len(samples) == 4
    modes = {s["repair_mode"] for s in samples}
    assert modes == {"quote", "alias_or_pronoun", "cjk_leak", "missing_term"}
    for sample in samples:
        assert sample["task"] == "repair_json"
        payload = json.loads(sample["messages"][2]["content"])
        assert isinstance(payload["patches"], list) and len(payload["patches"]) == 1
        repaired = _apply_line_patches(sample["broken_vi"], payload["patches"])
        assert repaired == clean_vi
        ver = verify_chunk_translation(
            raw, repaired, ctx, is_continuation=True, chapter_id=120
        )
        assert ver.header_ok is True
        assert ver.cjk_char_count == 0
        assert ver.rejected_alias_count == 0
        assert ver.quote_unbalanced is False


def test_synthesize_repair_samples_deterministic_and_empty_inputs() -> None:
    source_pool, _ctx, _raw, _clean_vi = _make_sample_pool()
    first = synthesize_repair_samples(
        source_pool, target_count=4, rng=random.Random(20261225)
    )
    second = synthesize_repair_samples(
        source_pool, target_count=4, rng=random.Random(20261225)
    )
    assert first == second
    assert synthesize_repair_samples([], target_count=4, rng=random.Random(1)) == []
    assert (
        synthesize_repair_samples(source_pool, target_count=0, rng=random.Random(1))
        == []
    )


def test_synthesize_repair_samples_checks_chunk0_header_and_protects_header_line() -> (
    None
):
    ctx = GlossaryContext(
        chapter_id=12,
        terms={
            "陈平安": GlossaryContextTerm(
                translation="Trần Bình An",
                category="character",
                narrator_pronoun="hắn",
                rejected_aliases=["Trần Bình cũ"],
            ),
        },
    )
    raw = "第十二章 山风\n\n“陈平安抬头看天。”\n\n他站起身来。"
    bad_header_vi = "\n\n".join(
        [
            "# Chương 99: Sai số chương",
            "“Trần Bình An ngẩng đầu nhìn trời.”",
            "Hắn đứng dậy bước ra khỏi cửa.",
        ]
    )
    bad_pool = [
        {
            "book": "kiem-lai",
            "chapter_id": 12,
            "chunk_idx": 0,
            "is_continuation": False,
            "raw_text": raw,
            "vi_text": bad_header_vi,
            "glossary_ctx": ctx,
            "style_data": {"name": "tien_hiep", "tone": "cổ phong"},
        }
    ]
    assert (
        synthesize_repair_samples(bad_pool, target_count=4, rng=random.Random(7)) == []
    )

    good_header_vi = "\n\n".join(
        [
            "# Chương 12: Sơn phong",
            "“Trần Bình An ngẩng đầu nhìn trời.”",
            "Hắn đứng dậy bước ra khỏi cửa.",
        ]
    )
    good_pool = [{**bad_pool[0], "vi_text": good_header_vi}]
    samples = synthesize_repair_samples(good_pool, target_count=4, rng=random.Random(7))
    assert len(samples) == 4
    for sample in samples:
        payload = json.loads(sample["messages"][2]["content"])
        assert payload["patches"][0]["line"] >= 2
        assert sample["broken_vi"].splitlines()[0] == "# Chương 12: Sơn phong"
        repaired = _apply_line_patches(sample["broken_vi"], payload["patches"])
        assert repaired == good_header_vi


def test_synthesize_repair_samples_respects_fallbacks_and_token_budget() -> None:
    ctx = GlossaryContext(
        chapter_id=5,
        terms={
            "剑气": GlossaryContextTerm(
                translation="kiếm khí",
                category="term",
            ),
        },
    )
    clean_vi = "\n\n".join(
        [
            "Hắn nhẹ nhàng vận chuyển kiếm khí giữa đêm tĩnh mịch.",
            "Gió lạnh thổi qua thung lũng dài, lá thu rơi xuống mặt đá.",
        ]
    )
    raw = "他轻轻运转剑气，山谷寂静。\n\n秋风吹过。"
    pool = [
        {
            "book": "kiem-lai",
            "chapter_id": 5,
            "chunk_idx": 1,
            "is_continuation": True,
            "raw_text": raw,
            "vi_text": clean_vi,
            "glossary_ctx": ctx,
            "style_data": {"name": "tien_hiep", "tone": "cổ phong"},
        }
    ]
    samples = synthesize_repair_samples(pool, target_count=4, rng=random.Random(99))
    assert {s["repair_mode"] for s in samples} == {
        "quote",
        "alias_or_pronoun",
        "cjk_leak",
        "missing_term",
    }
    by_mode = {s["repair_mode"]: s for s in samples}
    assert "lỗi: straight_quote" in by_mode["quote"]["messages"][1]["content"]
    assert (
        "lỗi: modern_pronoun:anh ấy"
        in by_mode["alias_or_pronoun"]["messages"][1]["content"]
    )
    assert (
        "Các dòng ứng viên có thể sửa"
        in by_mode["missing_term"]["messages"][1]["content"]
    )
    assert (
        synthesize_repair_samples(
            pool, target_count=4, rng=random.Random(99), max_est_tokens=10
        )
        == []
    )
