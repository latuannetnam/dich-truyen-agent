from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from tools.phase3_sft.holdout import (
    EXCLUDED_BOOKS,
    HOLDOUT_RANGES,
    assert_no_holdout_leak,
    is_holdout_chapter,
    split_train_val_by_chapter,
)


def test_holdout_range_counts_match_spec() -> None:
    kiem_lai_ids = [
        cid for lo, hi in HOLDOUT_RANGES["kiem-lai"] for cid in range(lo, hi + 1)
    ]
    gou_zai_ids = [
        cid
        for lo, hi in HOLDOUT_RANGES["gou-zai-chu-sheng-mo-men-dang-ren-cai"]
        for cid in range(lo, hi + 1)
    ]
    assert len(kiem_lai_ids) == 73
    assert len(set(kiem_lai_ids)) == 73
    assert len(gou_zai_ids) == 50
    assert len(set(gou_zai_ids)) == 50
    assert "khai-cuc-hoang-co-thanh-the-v29-exact" in EXCLUDED_BOOKS


def test_is_holdout_chapter_boundaries() -> None:
    assert is_holdout_chapter("kiem-lai", 1) is True
    assert is_holdout_chapter("kiem-lai", 20) is True
    assert is_holdout_chapter("kiem-lai", 21) is False
    assert is_holdout_chapter("kiem-lai", 74) is True
    assert is_holdout_chapter("kiem-lai", 95) is True
    assert is_holdout_chapter("kiem-lai", 96) is False
    assert is_holdout_chapter("kiem-lai", 1065) is True
    assert is_holdout_chapter("kiem-lai", 1095) is True
    assert is_holdout_chapter("kiem-lai", 1096) is False
    assert is_holdout_chapter("gou-zai-chu-sheng-mo-men-dang-ren-cai", 1493) is False
    assert is_holdout_chapter("gou-zai-chu-sheng-mo-men-dang-ren-cai", 1494) is True
    assert is_holdout_chapter("gou-zai-chu-sheng-mo-men-dang-ren-cai", 1543) is True
    assert is_holdout_chapter("kiem-dao-de-nhat-tien", 1) is False


def test_assert_no_holdout_leak_catches_chapter_prev_tail_and_duplicate_book() -> None:
    clean = [
        {
            "id": "kiem-lai:ch0100:c0",
            "book": "kiem-lai",
            "chapter_id": 100,
            "prev_tail_source_chapter_id": 99,
        }
    ]
    assert_no_holdout_leak(clean)

    with pytest.raises(ValueError, match="holdout leak"):
        assert_no_holdout_leak([{"id": "x", "book": "kiem-lai", "chapter_id": 84}])

    with pytest.raises(ValueError, match="prev_tail"):
        assert_no_holdout_leak(
            [
                {
                    "id": "kiem-lai:ch0096:c0",
                    "book": "kiem-lai",
                    "chapter_id": 96,
                    "prev_tail_source_chapter_id": 95,
                }
            ]
        )

    with pytest.raises(ValueError, match="excluded duplicate"):
        assert_no_holdout_leak(
            [
                {
                    "id": "dup",
                    "book": "khai-cuc-hoang-co-thanh-the-v29-exact",
                    "chapter_id": 5,
                }
            ]
        )


def test_split_train_val_by_chapter_keeps_chunks_together() -> None:
    records = []
    for ch in range(100, 120):
        for chunk_idx in range(3):
            records.append(
                {
                    "id": f"kiem-lai:ch{ch:04d}:c{chunk_idx}",
                    "task": "translate_chunk0" if chunk_idx == 0 else "translate_cont",
                    "book": "kiem-lai",
                    "chapter_id": ch,
                    "chunk_idx": chunk_idx,
                }
            )
    train, val = split_train_val_by_chapter(records, val_target=12, seed=20261225)
    assert len(train) + len(val) == len(records)
    assert len(val) >= 9
    train_groups = {(r["book"], r["chapter_id"]) for r in train}
    val_groups = {(r["book"], r["chapter_id"]) for r in val}
    assert train_groups.isdisjoint(val_groups)


def test_split_train_val_by_chapter_deterministic_on_tied_tasks() -> None:
    script = """
import json
from tools.phase3_sft.holdout import split_train_val_by_chapter

records = []
for ch in range(100, 120):
    if ch % 3 == 0:
        tasks = ["translate_chunk0", "translate_cont"]
    elif ch % 3 == 1:
        tasks = ["translate_chunk0"]
    else:
        tasks = ["translate_cont"]
    for idx, task in enumerate(tasks):
        records.append({
            "id": f"kiem-lai:ch{ch:04d}:c{idx}",
            "task": task,
            "book": "kiem-lai",
            "chapter_id": ch,
            "chunk_idx": idx,
        })

train, val = split_train_val_by_chapter(records, val_target=8, seed=20261225)
print(json.dumps({"train": [r["id"] for r in train], "val": [r["id"] for r in val]}))
"""
    results = []
    for hash_seed in ("1", "42"):
        env = dict(os.environ, PYTHONHASHSEED=hash_seed)
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        results.append(json.loads(proc.stdout))
    assert results[0]["train"] == results[1]["train"]
    assert results[0]["val"] == results[1]["val"]
    assert results[0]["val"]
