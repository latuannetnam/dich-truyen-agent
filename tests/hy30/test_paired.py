"""Tests for keyed paired alignment, 9-block cluster bootstrap, and 40-chapter drift."""

import pytest

from tools.hybrid_benchmark.hy30.paired import (
    build_paired_table,
    intervals,
    summarize_continuous_40,
    summarize_main_pairs,
)
from tools.hybrid_benchmark.hy30.suite import BLOCKS


def _main_ratings(
    *,
    include_h: bool = True,
    note_block_idx: int | None = None,
    book_shift: dict[str, float] | None = None,
):
    main_blocks = tuple(b for b in BLOCKS if b.phase == "main")
    ratings = []
    digests = {}
    book_shift = book_shift or {}
    for bi, blk in enumerate(main_blocks):
        for cid in blk.ids:
            sh = f"{bi:02d}{cid:04d}".ljust(64, "0")
            digests[(blk.book, cid)] = sh
            is_note = note_block_idx == bi
            stages = ("L", "H") if include_h else ("L",)
            for stage in stages:
                for branch in ("G", "T"):
                    delta = book_shift.get(blk.book, 0.0) if branch == "T" else 0.0
                    base_score = 8.0 + delta
                    ratings.append(
                        {
                            "machine": "windows",
                            "freeze": "fp",
                            "block": blk.key,
                            "book": blk.book,
                            "chapter": cid,
                            "stage": stage,
                            "branch": branch,
                            "label": "author_note" if is_note else "prose",
                            "status": "note_checked" if is_note else "scored",
                            "score": None if is_note else base_score,
                            "vector": None if is_note else [base_score] * 5,
                            "errors": 0,
                            "raw_cjk": 1000,
                            "source_hash": sh,
                        }
                    )
    return main_blocks, digests, ratings


def test_cluster_pairs():
    x = [[(-0.1, 0.1)] * 5 for _ in range(9)]
    for lo, hi in intervals(x):
        assert lo == pytest.approx(hi)
    with pytest.raises(ValueError):
        intervals(x[:-1])
    with pytest.raises(ValueError):
        intervals(x[:-1] + [[]])


def test_paired_alignment_gate2_gate3_and_order_invariance():
    blocks, digests, ratings = _main_ratings(include_h=False)
    table2 = build_paired_table(
        list(reversed(ratings)),
        blocks,
        digests,
        machine="windows",
        freeze="fp",
        require_final=False,
    )
    s2 = summarize_main_pairs(table2)
    assert s2["status"] == "ok" and s2["interval"] == "pending"
    assert s2["prose_count"] == 45 and "H" not in s2

    # Missing a single stage yields incomplete (never zip-aligned).
    blocks, digests, ratings3 = _main_ratings(include_h=True)
    missing_one = ratings3[:-1]
    t_inc = build_paired_table(
        missing_one, blocks, digests, machine="windows", freeze="fp"
    )
    assert t_inc["complete"] is False
    assert summarize_main_pairs(t_inc)["status"] == "incomplete"

    # Duplicate rating key rejected immediately.
    with pytest.raises(ValueError, match="duplicate"):
        build_paired_table(
            [*ratings3, ratings3[0]], blocks, digests, machine="windows", freeze="fp"
        )

    # Full Gate 3 returns coupled CIs and 6 leave-one-book-out values.
    t3 = build_paired_table(ratings3, blocks, digests, machine="windows", freeze="fp")
    s3 = summarize_main_pairs(t3)
    assert s3["status"] == "ok"
    assert s3["ci_L"] == (0.0, 0.0) and s3["ci_H"] == (0.0, 0.0)
    assert len(s3["L"]["leave_one_book_out"]) == 6


def test_all_note_block_and_leave_one_book_out_sign_flip():
    blocks, digests, ratings = _main_ratings(include_h=True, note_block_idx=0)
    t = build_paired_table(ratings, blocks, digests, machine="windows", freeze="fp")
    s = summarize_main_pairs(t)
    assert s["prose_count"] == 40 and s["note_count"] == 5
    assert s["ci_L"] is None and s["ci_warning"] == "prose_block_empty"

    # One book pushes overall mean positive, dropping it flips sign negative.
    gz = blocks[0].book
    blocks2, digests2, ratings2 = _main_ratings(
        include_h=True, book_shift={gz: 1.0, blocks[4].book: -0.2}
    )
    t2 = build_paired_table(ratings2, blocks2, digests2, machine="windows", freeze="fp")
    s2 = summarize_main_pairs(t2)
    assert s2["L"]["mean_delta"] > 0
    assert s2["L"]["leave_one_book_out"][gz] < 0


def test_continuous_40_drift_separate_from_bootstrap():
    entries = [
        {
            "chapter": 1000 + i,
            "label": "prose",
            "delta_L": -0.05 if i < 10 else -0.15,
            "delta_H": -0.02,
        }
        for i in range(40)
    ]
    summary = summarize_continuous_40(entries)
    assert summary["count"] == 40 and len(summary["blocks_5"]) == 8
    assert summary["first_10_mean_delta_L"] == pytest.approx(-0.05)
    assert summary["last_10_mean_delta_L"] == pytest.approx(-0.15)
    assert set(summary["milestones"].keys()) == {"1019", "1039"}
