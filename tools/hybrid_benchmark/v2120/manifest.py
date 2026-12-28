"""v2.12.0 benchmark manifest and strict read-authorization guard."""

from __future__ import annotations

from hashlib import sha256
import json
from typing import Any

from dich_truyen_agent.orchestrator.difficulty_features import allowed_ids
from tools.phase3_sft.holdout import EXCLUDED_BOOKS, HOLDOUT_RANGES

GOU_ZAI = "gou-zai-chu-sheng-mo-men-dang-ren-cai"
KIEM_LAI = "kiem-lai"
KHAI_CUC = "khai-cuc-hoang-co-thanh-the"
MO_RI = "mo-ri-zhang-lang"
SHU_SHI = "shu-shi-shou-ce"

CROSS_BOOKS: frozenset[str] = frozenset({KHAI_CUC, MO_RI, SHU_SHI})
SEALED_CONTINUOUS_RANGE: tuple[str, int, int] = (GOU_ZAI, 1100, 1139)

_SUITE: tuple[dict[str, Any], ...] = (
    # dev (15)
    {
        "key": "gz_dev_early",
        "book": GOU_ZAI,
        "group": "dev",
        "start": 4,
        "end": 8,
        "predecessor": 3,
        "snapshot": 3,
        "notes": (),
    },
    {
        "key": "gz_dev_long",
        "book": GOU_ZAI,
        "group": "dev",
        "start": 670,
        "end": 674,
        "predecessor": 669,
        "snapshot": 640,
        "notes": (),
    },
    {
        "key": "gz_dev_probe",
        "book": GOU_ZAI,
        "group": "dev",
        "start": 1450,
        "end": 1454,
        "predecessor": 1449,
        "snapshot": 1420,
        "notes": (1453,),
    },
    # eval (15)
    {
        "key": "gz_eval_early",
        "book": GOU_ZAI,
        "group": "eval",
        "start": 100,
        "end": 104,
        "predecessor": 99,
        "snapshot": 70,
        "notes": (),
    },
    {
        "key": "gz_eval_mid",
        "book": GOU_ZAI,
        "group": "eval",
        "start": 800,
        "end": 804,
        "predecessor": 799,
        "snapshot": 770,
        "notes": (),
    },
    {
        "key": "gz_eval_short",
        "book": GOU_ZAI,
        "group": "eval",
        "start": 1400,
        "end": 1404,
        "predecessor": 1399,
        "snapshot": 1370,
        "notes": (),
    },
    # cross (15)
    {
        "key": "kc_cross_empty",
        "book": KHAI_CUC,
        "group": "cross",
        "start": 4,
        "end": 8,
        "predecessor": 3,
        "snapshot": 1,
        "notes": (),
    },
    {
        "key": "mr_cross_genre",
        "book": MO_RI,
        "group": "cross",
        "start": 300,
        "end": 304,
        "predecessor": 299,
        "snapshot": 270,
        "notes": (),
    },
    {
        "key": "ss_cross_dense",
        "book": SHU_SHI,
        "group": "cross",
        "start": 600,
        "end": 604,
        "predecessor": 599,
        "snapshot": 570,
        "notes": (),
    },
    # continuous (40)
    {
        "key": "gz_continuous_40",
        "book": GOU_ZAI,
        "group": "continuous",
        "start": 1100,
        "end": 1139,
        "predecessor": 1099,
        "snapshot": 1099,
        "notes": (),
    },
)


def suite() -> tuple[dict[str, Any], ...]:
    """Return immutable copies of the 10 v2.12 slices (85 unique source chapters)."""
    return tuple(dict(row) for row in _SUITE)


def excluded_chapters_for_book(book: str) -> set[int]:
    """Return ALL excluded chapters for calibration: Phase 3 holdouts + all v2.12 slices."""
    excluded: set[int] = set()
    for lo, hi in HOLDOUT_RANGES.get(book, ()):
        excluded.update(range(lo, hi + 1))
    for spec in _SUITE:
        if spec["book"] == book:
            excluded.update(range(spec["start"], spec["end"] + 1))
    return excluded


def manifest_digest() -> str:
    raw = json.dumps(_SUITE, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def _in_slice_range(book: str, chapter: int, group: str) -> bool:
    return any(
        s["book"] == book and s["group"] == group and s["start"] <= chapter <= s["end"]
        for s in _SUITE
    )


def _in_holdout(book: str, chapter: int) -> bool:
    return any(lo <= chapter <= hi for lo, hi in HOLDOUT_RANGES.get(book, ()))


def authorize_read(
    book: str,
    chapter: int,
    kind: str,
    phase: str,
    locks: dict[str, Any],
) -> bool:
    """Enforce strict read boundaries, blocking sealed continuous & cross/holdout leaks."""
    if book in EXCLUDED_BOOKS:
        return False
    if kind not in ("raw", "translation", "snapshot", "metadata"):
        return False

    ch = int(chapter)
    sealed_book, sealed_lo, sealed_hi = SEALED_CONTINUOUS_RANGE

    # Metadata-only checks are allowed for pre-open manifest hashing (never raw/translation bytes).
    if kind == "metadata":
        return True

    # Sealed 40-chapter continuous range: blocked in ALL phases until explicitly unlocked.
    if book == sealed_book and sealed_lo <= ch <= sealed_hi:
        return bool(
            phase == "continuous"
            and locks.get("continuous_open") is True
            and locks.get("freeze_digest")
            and locks.get("continuous_labels_sealed") is True
        )

    if phase == "calibrate":
        if book in CROSS_BOOKS:
            return False
        if _in_holdout(book, ch):
            return False
        if ch in excluded_chapters_for_book(book):
            return False
        return True

    if phase == "dev":
        if _in_slice_range(book, ch, "eval") or _in_slice_range(book, ch, "cross"):
            return False
        return True

    if phase in ("eval", "cross"):
        if not (locks.get("eval_open") is True and locks.get("freeze_digest")):
            return False
        return True

    if phase == "continuous":
        return bool(locks.get("continuous_open") is True and locks.get("freeze_digest"))

    return False


def lookahead_window_coverage(
    ids: list[int],
    excluded: set[int],
    windows: tuple[int, ...] = (10, 20),
) -> dict[int, int]:
    """Measure how many chapters have full lookahead within contiguous non-excluded runs."""
    runs = allowed_ids(ids, excluded)
    out: dict[int, int] = {}
    for w in windows:
        covered = 0
        for run in runs:
            covered += max(0, len(run) - w)
        out[int(w)] = covered
    return out
