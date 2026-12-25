from __future__ import annotations

import time

from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm, GlossaryTerm
from tools.phase3_sft.aligner import (
    AlignedChunk,
    align_chunks_to_vi_paragraphs,
    filter_aligned_chunk,
)


def _mk_pair(raw_label: str, vi_label: str, *, quoted: bool = False) -> tuple[str, str]:
    r_prefix = "“" if quoted else ""
    r_suffix = "”" if quoted else ""
    v_prefix = "“" if quoted else ""
    v_suffix = "”" if quoted else ""
    raw = f"{r_prefix}{raw_label}剑气纵横万里。" + ("星" * 110) + r_suffix
    vi = (
        f"{v_prefix}{vi_label} kiếm khí tung hoành vạn dặm. "
        + ("Lời văn mượt mà. " * 26)
        + v_suffix
    )
    return raw, vi


def test_align_chunks_to_vi_paragraphs_tracks_divider_and_glossary_anchors() -> None:
    raw_paras: list[str] = ["第一百章 剑来"]
    vi_paras: list[str] = []
    for i in range(6):
        r, v = _mk_pair(f"陈平安{i}", f"Trần Bình An {i}", quoted=(i == 3))
        raw_paras.append(r)
        vi_paras.append(v)
        if i == 2:
            raw_paras.append("————")
            vi_paras.append("————")
    raw_chunks = [
        "\n\n".join(raw_paras[1:4]),  # ends just before ————
        "\n\n".join(raw_paras[4:]),  # starts with ———— then quoted 陈平安3
    ]
    vi_text = "# Chương 100: Kiếm Lai\n\n" + "\n\n".join(vi_paras)
    glossary = {
        "陈平安": GlossaryTerm(
            translation="Trần Bình An", category="character", source="manual"
        )
    }
    aligned = align_chunks_to_vi_paragraphs(
        chapter_id=100,
        raw_chunks=raw_chunks,
        vi_full_text=vi_text,
        glossary_terms=glossary,
    )
    assert len(aligned) == 2
    assert aligned[0].vi_text.startswith("# Chương 100: Kiếm Lai\n\n")
    assert aligned[0].is_continuation is False
    assert aligned[1].is_continuation is True
    assert aligned[1].vi_text.startswith("————")
    assert "Trần Bình An 3" in aligned[1].vi_text
    assert aligned[1].prev_tail_text


def test_filter_aligned_chunk_rejects_bad_ratio_deviation_and_foreign_script() -> None:
    ctx = GlossaryContext(chapter_id=100, terms={})
    raw_ok = "星" * 1200
    vi_short = "Đoạn dịch quá ngắn. " * 40
    chunk_bad = AlignedChunk(
        chapter_id=100,
        chunk_idx=1,
        is_continuation=True,
        raw_text=raw_ok,
        vi_text=vi_short,
        prev_tail_text="",
        mu_chapter=4.0,
    )
    ok, reason = filter_aligned_chunk(chunk_bad, ctx)
    assert ok is False
    assert reason in {"ratio_out_of_bounds", "ratio_deviation"}

    vi_hangul = "Đoạn dịch dính 숙 tiếng Hàn. " * 200
    chunk_ea = AlignedChunk(
        chapter_id=100,
        chunk_idx=1,
        is_continuation=True,
        raw_text=raw_ok,
        vi_text=vi_hangul,
        prev_tail_text="",
        mu_chapter=len(vi_hangul) / 1200,
    )
    ok2, reason2 = filter_aligned_chunk(chunk_ea, ctx)
    assert ok2 is False
    assert reason2 == "foreign_east_asian_residue"


def test_align_chunks_edge_cases() -> None:
    assert (
        align_chunks_to_vi_paragraphs(
            chapter_id=10,
            raw_chunks=[],
            vi_full_text="# Chương 10\n\nMột.\n\nHai.\n\nBa.",
            glossary_terms={},
        )
        == []
    )
    assert (
        align_chunks_to_vi_paragraphs(
            chapter_id=10,
            raw_chunks=["陈平安出剑。"],
            vi_full_text="Không có tiêu đề.\n\nĐoạn hai.\n\nĐoạn ba.",
            glossary_terms={},
        )
        == []
    )
    assert (
        align_chunks_to_vi_paragraphs(
            chapter_id=10,
            raw_chunks=["甲" * 20, "乙" * 20],
            vi_full_text="# Chương 10\n\nA\n\nB\n\nC\n\nD\n\nE",
            glossary_terms={},
        )
        == []
    )

    single = align_chunks_to_vi_paragraphs(
        chapter_id=10,
        raw_chunks=["陈平安出剑。"],
        vi_full_text="# Chương 10: Xuất kiếm\n\nMột.\n\nHai.\n\nBa.",
        glossary_terms={},
        prev_chapter_tail="đuôi chương 9",
    )
    assert len(single) == 1
    assert single[0].chunk_idx == 0
    assert single[0].is_continuation is False
    assert single[0].prev_tail_text == "đuôi chương 9"
    assert single[0].vi_text.startswith("# Chương 10: Xuất kiếm\n\n")


def test_filter_aligned_chunk_happy_path_and_remaining_gates() -> None:
    raw = "陈平安来到骊珠洞天。" + ("星" * 1000)
    vi_base = "Trần Bình An tới Ly Châu Động Thiên. " + ("Lời văn mượt. " * 250)
    ratio = len(vi_base.strip()) / len([c for c in raw if "\u4e00" <= c <= "\u9fff"])
    ctx_ok = GlossaryContext(
        chapter_id=100,
        terms={
            "陈平安": GlossaryContextTerm(
                translation="Trần Bình An",
                category="character",
                is_canonical=True,
                rejected_aliases=["Trần Bỉnh An"],
            ),
            "骊珠洞天": GlossaryContextTerm(
                translation="Ly Châu Động Thiên",
                category="location",
                is_canonical=True,
            ),
        },
    )
    chunk_ok = AlignedChunk(
        chapter_id=100,
        chunk_idx=1,
        is_continuation=True,
        raw_text=raw,
        vi_text=vi_base,
        prev_tail_text="",
        mu_chapter=ratio,
    )
    assert filter_aligned_chunk(chunk_ok, ctx_ok) == (True, "ok")

    # Ratio inside [2.60, 5.80] but > 30% away from mu_chapter
    chunk_dev = AlignedChunk(
        chapter_id=100,
        chunk_idx=1,
        is_continuation=True,
        raw_text=raw,
        vi_text=vi_base,
        prev_tail_text="",
        mu_chapter=ratio / 1.45,
    )
    assert filter_aligned_chunk(chunk_dev, ctx_ok) == (False, "ratio_deviation")

    # Unbalanced curly quote
    chunk_q = AlignedChunk(
        chapter_id=100,
        chunk_idx=1,
        is_continuation=True,
        raw_text=raw,
        vi_text=vi_base + " “mở mà không đóng",
        prev_tail_text="",
        mu_chapter=ratio,
    )
    assert filter_aligned_chunk(chunk_q, ctx_ok) == (False, "quote_unbalanced")

    # Rejected alias
    chunk_alias = AlignedChunk(
        chapter_id=100,
        chunk_idx=1,
        is_continuation=True,
        raw_text=raw,
        vi_text=vi_base.replace("Trần Bình An", "Trần Bình An, Trần Bỉnh An"),
        prev_tail_text="",
        mu_chapter=ratio,
    )
    assert filter_aligned_chunk(chunk_alias, ctx_ok) == (False, "rejected_alias")

    # Too many missing terms (> 1)
    vi_missing = "Văn bản không có tên riêng. " + ("Lời văn mượt. " * 250)
    chunk_miss = AlignedChunk(
        chapter_id=100,
        chunk_idx=1,
        is_continuation=True,
        raw_text=raw,
        vi_text=vi_missing,
        prev_tail_text="",
        mu_chapter=len(vi_missing.strip())
        / len([c for c in raw if "\u4e00" <= c <= "\u9fff"]),
    )
    assert filter_aligned_chunk(chunk_miss, ctx_ok) == (
        False,
        "too_many_missing_terms",
    )


def test_filter_aligned_chunk_validates_chunk0_header() -> None:
    raw = "星" * 1000
    body = "Lời văn mượt. " * 260
    mu = len(body.strip()) / 1000
    ctx = GlossaryContext(chapter_id=100, terms={})

    chunk_ok = AlignedChunk(
        chapter_id=100,
        chunk_idx=0,
        is_continuation=False,
        raw_text=raw,
        vi_text=f"# Chương 100: Khởi đầu\n\n{body}",
        prev_tail_text="",
        mu_chapter=mu,
    )
    assert filter_aligned_chunk(chunk_ok, ctx) == (True, "ok")

    chunk_wrong_num = AlignedChunk(
        chapter_id=100,
        chunk_idx=0,
        is_continuation=False,
        raw_text=raw,
        vi_text=f"# Chương 99: Sai số\n\n{body}",
        prev_tail_text="",
        mu_chapter=mu,
    )
    assert filter_aligned_chunk(chunk_wrong_num, ctx) == (False, "bad_header")

    chunk_missing = AlignedChunk(
        chapter_id=100,
        chunk_idx=0,
        is_continuation=False,
        raw_text=raw,
        vi_text=body,
        prev_tail_text="",
        mu_chapter=mu,
    )
    assert filter_aligned_chunk(chunk_missing, ctx) == (False, "bad_header")


def test_align_chunks_large_chapter_performance() -> None:
    k = 4
    paras_per_chunk = 100
    q_total = k * paras_per_chunk
    raw_chunks: list[str] = []
    vi_paras: list[str] = []
    for c in range(k):
        chunk_paras: list[str] = []
        if c == 0:
            chunk_paras.append("第二百章 大道")
        for i in range(paras_per_chunk):
            idx = c * paras_per_chunk + i
            r, v = _mk_pair(
                f"陈平安{idx}",
                f"Trần Bình An {idx}",
                quoted=(i == 0 and c > 0),
            )
            chunk_paras.append(r)
            vi_paras.append(v)
        raw_chunks.append("\n\n".join(chunk_paras))
    assert len(vi_paras) == q_total
    vi_text = "# Chương 200: Đại Đạo\n\n" + "\n\n".join(vi_paras)
    glossary = {
        f"陈平安{i}": GlossaryTerm(
            translation=f"Trần Bình An {i}", category="character", source="manual"
        )
        for i in range(q_total)
    }
    glossary["陈平安"] = GlossaryTerm(
        translation="Trần Bình An", category="character", source="manual"
    )

    t0 = time.perf_counter()
    aligned = align_chunks_to_vi_paragraphs(
        chapter_id=200,
        raw_chunks=raw_chunks,
        vi_full_text=vi_text,
        glossary_terms=glossary,
    )
    elapsed = time.perf_counter() - t0

    assert len(aligned) == k
    assert elapsed < 2.0, f"aligner took {elapsed:.3f}s (expected < 2.0s)"
    assert aligned[0].vi_text.startswith("# Chương 200: Đại Đạo\n\n")
    assert all(ch.is_continuation is (i > 0) for i, ch in enumerate(aligned))
