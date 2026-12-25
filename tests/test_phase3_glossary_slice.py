from __future__ import annotations

from pathlib import Path
import random

from dich_truyen_agent.models import GlossaryTerm
from dich_truyen_agent.orchestrator.runners.llama_server import (
    STATIC_SYSTEM_GLOSSARY_MAX_CHARS,
)
from tools.phase3_sft.glossary_slice import (
    apply_leaf_glossary_dropout,
    build_v2112_repair_messages,
    build_v2112_translate_messages,
    fold_vi_lookup,
    load_frozen_snapshot_glossary,
    slice_sft_glossary,
)


def _term(
    translation: str,
    *,
    category: str = "term",
    narrator_pronoun: str | None = None,
    dialogue_pronouns: str | None = None,
) -> GlossaryTerm:
    return GlossaryTerm(
        translation=translation,
        category=category,
        narrator_pronoun=narrator_pronoun,
        dialogue_pronouns=dialogue_pronouns,
        source="manual",
    )


def test_slice_sft_glossary_requires_raw_and_folded_vi_match() -> None:
    terms = {
        "陈平安": _term("Trần Bình An", category="character", narrator_pronoun="hắn"),
        "剑气": _term("kiếm khí"),
        "未来词": _term("từ tương lai"),
        "李宝瓶": _term("Lý Bảo Bình", category="character"),
        "符箓": _term("phù lục"),
    }
    raw = "陈平安挥出剑气，看向李宝瓶，催动符箓。"
    vi = "trần bình an vung ra kiếm khí, không nhắc tên kia."
    assert fold_vi_lookup("LÝ BẢO BÌNH") == fold_vi_lookup("lí bảo bình")
    ctx = slice_sft_glossary(
        chapter_id=120,
        raw_text=raw,
        vi_text=vi,
        glossary_terms=terms,
        rejected_aliases={"陈平安": ["Trần Bình An cũ"]},
    )
    assert set(ctx.terms.keys()) == {"陈平安", "剑气"}
    assert ctx.terms["陈平安"].rejected_aliases == ["Trần Bình An cũ"]

    vi_iy = "Trần Bình An vung ra kiếm khí, gọi lí bảo bình."
    ctx_iy = slice_sft_glossary(
        chapter_id=120,
        raw_text=raw,
        vi_text=vi_iy,
        glossary_terms=terms,
    )
    assert set(ctx_iy.terms.keys()) == {"陈平安", "剑气", "李宝瓶"}


def test_slice_sft_glossary_drops_case_and_iy_only_rejected_aliases() -> None:
    terms = {
        "金桥": _term("cầu kim"),
        "地火": _term("Tị Hỏa"),
        "陈平安": _term("Trần Bình An", category="character"),
    }
    raw = "金桥横空，地火翻涌，陈平安立于桥头。"
    vi = "Cầu kim vắt ngang trời, Tị Hỏa cuộn trào, Trần Bình An đứng đầu cầu."
    ctx = slice_sft_glossary(
        chapter_id=12,
        raw_text=raw,
        vi_text=vi,
        glossary_terms=terms,
        rejected_aliases={
            "金桥": ["cầu Kim", "  Cầu Kim  "],
            "地火": ["Tỵ Hỏa", "tị hỏa"],
            "陈平安": ["trần bình an", "Trần Bình cũ"],
        },
    )
    assert ctx.terms["金桥"].rejected_aliases == []
    assert ctx.terms["地火"].rejected_aliases == []
    assert ctx.terms["陈平安"].rejected_aliases == ["Trần Bình cũ"]


def test_apply_leaf_glossary_dropout_protects_constrained_and_frequent_terms() -> None:
    raw = "核心" * 6 + " " + " ".join(f"辅{i}" for i in range(40))
    terms = {
        "核心": _term("hạt nhân"),
        "主角": _term("nhân vật chính", narrator_pronoun="hắn"),
        "对话": _term("đối thoại", dialogue_pronouns="ta - ngươi"),
        "禁用": _term("từ cấm"),
    }
    raw_full = raw + " 主角 对话 禁用"
    for i in range(40):
        terms[f"辅{i}"] = _term(f"phụ {i}")
    ctx = slice_sft_glossary(
        chapter_id=50,
        raw_text=raw_full,
        vi_text="hạt nhân nhân vật chính đối thoại từ cấm "
        + " ".join(f"phụ {i}" for i in range(40)),
        glossary_terms=terms,
        rejected_aliases={"禁用": ["từ sai"]},
    )
    dropped_ctx, dropped_keys = apply_leaf_glossary_dropout(
        ctx, raw_full, dropout_rate=0.25, rng=random.Random(20261225)
    )
    assert {"核心", "主角", "对话", "禁用"}.issubset(dropped_ctx.terms.keys())
    assert len(dropped_keys) > 0
    assert len(dropped_ctx.terms) + len(dropped_keys) == len(ctx.terms)

    # Zero dropout rate leaves context untouched.
    unchanged_ctx, unchanged_dropped = apply_leaf_glossary_dropout(
        ctx, raw_full, dropout_rate=0.0, rng=random.Random(20261225)
    )
    assert unchanged_dropped == []
    assert unchanged_ctx.terms == ctx.terms


def test_build_v2112_translate_messages_switches_static_vs_user_glossary() -> None:
    style = {"name": "tien_hiep", "tone": "cổ phong", "guidelines": ["Giữ Hán-Việt"]}
    small_gloss = "- 陈平安 => Trần Bình An (character; ngôi kể: hắn)"
    msgs_small = build_v2112_translate_messages(
        chapter_id=100,
        style_data=style,
        glossary_context_text=small_gloss,
        system_glossary_context_text=small_gloss,
        prev_tail_text="Đoạn trước.",
        raw_text="陈平安笑了。",
        is_continuation=False,
    )
    assert "### Glossary Context\n" + small_gloss in msgs_small[0]["content"]
    assert "### Glossary Context" not in msgs_small[1]["content"]
    assert "# Chương 100:" in msgs_small[1]["content"]
    assert (
        "### Ngữ cảnh liền trước (prev_tail)\nĐoạn trước." in msgs_small[1]["content"]
    )

    huge_gloss = "a" * (STATIC_SYSTEM_GLOSSARY_MAX_CHARS + 10)
    msgs_huge = build_v2112_translate_messages(
        chapter_id=100,
        style_data=style,
        glossary_context_text=huge_gloss,
        system_glossary_context_text=huge_gloss,
        prev_tail_text="",
        raw_text="陈平安笑了。",
        is_continuation=True,
    )
    assert "### Glossary Context" not in msgs_huge[0]["content"]
    assert "### Glossary Context\n" in msgs_huge[1]["content"]
    assert "PHẦN TIẾP NỐI" in msgs_huge[1]["content"]


def test_build_v2112_repair_messages_and_snapshot_loader(tmp_path: Path) -> None:
    snap = tmp_path / "chapter-0050.yaml"
    snap.write_text(
        "terms:\n"
        "  陈平安:\n"
        "    translation: Trần Bình An\n"
        "    category: character\n"
        "    source: manual\n",
        encoding="utf-8",
    )
    glossary, aliases = load_frozen_snapshot_glossary(snap)
    assert "陈平安" in glossary.terms
    assert aliases == {}

    msgs = build_v2112_repair_messages(
        chapter_id=55,
        style_data={"name": "tien_hiep", "tone": "cổ phong"},
        glossary_context_text="- 陈平安 => Trần Bình An (character)",
        bad_lines=[
            {
                "line": 3,
                "reason": "cjk_residue:剑",
                "before": "Trước",
                "text": "Lỗi 剑",
                "after": "Sau",
            }
        ],
        missing_terms=[
            {"term": "陈平安", "expected": "Trần Bình An", "snippet": "陈平安来了"}
        ],
        translated_lines=["# Chương 55: Test", "", "Lỗi 剑", "Thiếu tên nhân vật."],
        raw_text="第一段\n陈平安来了",
    )
    assert '{"patches":' in msgs[0]["content"]
    assert "Dòng 3 (lỗi: cjk_residue:剑)" in msgs[1]["content"]
    assert (
        "Các dòng ứng viên có thể sửa (chọn đúng dòng tương ứng ngữ cảnh gốc):"
        in msgs[1]["content"]
    )
    assert "- Dòng 4: Thiếu tên nhân vật." in msgs[1]["content"]
