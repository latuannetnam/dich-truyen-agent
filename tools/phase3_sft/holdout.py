from __future__ import annotations

from collections import defaultdict
import random
from typing import Any

EXCLUDED_BOOKS: frozenset[str] = frozenset({"khai-cuc-hoang-co-thanh-the-v29-exact"})

# Hard inclusive chapter ranges excluded from ALL training/val splits AND prev_tail sources.
# kiem-lai: 20 + 22 + 31 = 73 chapters covering Ch.4-8, Ch.84-85, Ch.1075-1084 with +-10 buffer.
# gou-zai: 50 tail chapters reserved for cross-book generalization acceptance.
HOLDOUT_RANGES: dict[str, tuple[tuple[int, int], ...]] = {
    "kiem-lai": ((1, 20), (74, 95), (1065, 1095)),
    "gou-zai-chu-sheng-mo-men-dang-ren-cai": ((1494, 1543),),
}

# Frozen evaluation slices and matched ~30-34 chapter snapshot lag.
EVAL_SLICES: tuple[dict[str, Any], ...] = (
    {
        "name": "kiem_lai_mid",
        "book": "kiem-lai",
        "chapters": tuple(range(84, 86)),
        "snapshot": "chapter-0050.yaml",
    },
    {
        "name": "kiem_lai_long",
        "book": "kiem-lai",
        "chapters": tuple(range(1075, 1085)),
        "snapshot": "chapter-1050.yaml",
    },
    {
        "name": "gou_zai_tail",
        "book": "gou-zai-chu-sheng-mo-men-dang-ren-cai",
        "chapters": tuple(range(1500, 1505)),
        "snapshot": "chapter-1470.yaml",
    },
)


def is_holdout_chapter(book: str, chapter_id: int) -> bool:
    """Return True if (book, chapter_id) falls inside any hard holdout exclusion range."""
    for lo, hi in HOLDOUT_RANGES.get(book, ()):
        if lo <= chapter_id <= hi:
            return True
    return False


def assert_no_holdout_leak(records: list[dict[str, Any]]) -> None:
    """Raise ValueError if any record references an excluded duplicate book or holdout chapter."""
    for rec in records:
        book = str(rec.get("book") or "")
        rid = str(rec.get("id") or "<unknown>")
        if book in EXCLUDED_BOOKS:
            raise ValueError(
                f"Dataset record {rid} references excluded duplicate book '{book}'"
            )
        cid = rec.get("chapter_id")
        if cid is not None and is_holdout_chapter(book, int(cid)):
            raise ValueError(
                f"Dataset holdout leak detected in {rid}: {book} ch.{cid} is reserved"
            )
        prev_cid = rec.get("prev_tail_source_chapter_id")
        if prev_cid is not None and is_holdout_chapter(book, int(prev_cid)):
            raise ValueError(
                f"Dataset prev_tail holdout leak detected in {rid}: {book} ch.{prev_cid} is reserved"
            )


def split_train_val_by_chapter(
    records: list[dict[str, Any]],
    *,
    val_target: int = 100,
    seed: int = 20261225,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split records into (train, val) strictly grouped by (book, chapter_id)."""
    if not records or val_target <= 0:
        return list(records), []
    groups: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    by_primary_task: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for rec in records:
        key = (str(rec["book"]), int(rec["chapter_id"]))
        groups[key].append(rec)
    for key in sorted(groups):
        tasks = [str(r.get("task") or "translate_single") for r in groups[key]]
        primary = max(set(tasks), key=tasks.count)
        by_primary_task[primary].append(key)

    rng = random.Random(seed)
    total = len(records)
    val_keys: set[tuple[str, int]] = set()
    val_count = 0
    for task_name in sorted(by_primary_task):
        keys = list(by_primary_task[task_name])
        rng.shuffle(keys)
        task_records = sum(len(groups[k]) for k in keys)
        quota = max(1, round(val_target * (task_records / max(1, total))))
        picked = 0
        for key in keys:
            if len(groups) - len(val_keys) <= 1:
                break
            if picked >= quota:
                break
            val_keys.add(key)
            picked += len(groups[key])
            val_count += len(groups[key])

    train_out: list[dict[str, Any]] = []
    val_out: list[dict[str, Any]] = []
    for rec in records:
        key = (str(rec["book"]), int(rec["chapter_id"]))
        if key in val_keys:
            val_out.append(rec)
        else:
            train_out.append(rec)
    return train_out, val_out
