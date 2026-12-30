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

KIEM_DAO = "kiem-dao-de-nhat-tien"
CROSS_BOOKS: frozenset[str] = frozenset({KHAI_CUC, KIEM_DAO, MO_RI, SHU_SHI})
VALID_SUITES: tuple[str, ...] = ("v2120", "v2130", "v2131")
SEALED_CONTINUOUS_RANGE: tuple[str, int, int] = (GOU_ZAI, 1100, 1139)

_SUITE_V2120: tuple[dict[str, Any], ...] = (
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


_SUITE = _SUITE_V2120
_SUITE_V2130: tuple[dict[str, Any], ...] = (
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
    # eval fresh (15)
    {
        "key": "gz_eval_v2_early",
        "book": GOU_ZAI,
        "group": "eval",
        "start": 220,
        "end": 224,
        "predecessor": 219,
        "snapshot": 190,
        "notes": (),
    },
    {
        "key": "gz_eval_v2_mid",
        "book": GOU_ZAI,
        "group": "eval",
        "start": 950,
        "end": 954,
        "predecessor": 949,
        "snapshot": 920,
        "notes": (),
    },
    {
        "key": "gz_eval_v2_late",
        "book": GOU_ZAI,
        "group": "eval",
        "start": 1320,
        "end": 1324,
        "predecessor": 1319,
        "snapshot": 1290,
        "notes": (),
    },
    # cross fresh (15)
    {
        "key": "kd_cross_early",
        "book": KIEM_DAO,
        "group": "cross",
        "start": 4,
        "end": 8,
        "predecessor": 3,
        "snapshot": 1,
        "notes": (),
    },
    {
        "key": "mr_cross_mid",
        "book": MO_RI,
        "group": "cross",
        "start": 600,
        "end": 604,
        "predecessor": 599,
        "snapshot": 569,
        "notes": (),
    },
    {
        "key": "ss_cross_ood",
        "book": SHU_SHI,
        "group": "cross",
        "start": 890,
        "end": 894,
        "predecessor": 889,
        "snapshot": 860,
        "notes": (),
    },
    # continuous sealed (40)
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
_SUITE_V2131: tuple[dict[str, Any], ...] = (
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
    # eval fresh (15)
    {
        "key": "gz_eval_v3_early",
        "book": GOU_ZAI,
        "group": "eval",
        "start": 350,
        "end": 354,
        "predecessor": 349,
        "snapshot": 320,
        "notes": (),
    },
    {
        "key": "gz_eval_v3_mid",
        "book": GOU_ZAI,
        "group": "eval",
        "start": 520,
        "end": 524,
        "predecessor": 519,
        "snapshot": 490,
        "notes": (),
    },
    {
        "key": "gz_eval_v3_late",
        "book": GOU_ZAI,
        "group": "eval",
        "start": 1250,
        "end": 1254,
        "predecessor": 1249,
        "snapshot": 1220,
        "notes": (),
    },
    # cross fresh (15)
    {
        "key": "kd_cross_v3",
        "book": KIEM_DAO,
        "group": "cross",
        "start": 20,
        "end": 24,
        "predecessor": 19,
        "snapshot": 1,
        "notes": (),
    },
    {
        "key": "mr_cross_v3",
        "book": MO_RI,
        "group": "cross",
        "start": 900,
        "end": 904,
        "predecessor": 899,
        "snapshot": 866,
        "notes": (),
    },
    {
        "key": "ss_cross_v3",
        "book": SHU_SHI,
        "group": "cross",
        "start": 1050,
        "end": 1054,
        "predecessor": 1049,
        "snapshot": 1020,
        "notes": (),
    },
    # continuous sealed (40)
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
_SUITES: dict[str, tuple[dict[str, Any], ...]] = {
    "v2120": _SUITE_V2120,
    "v2130": _SUITE_V2130,
    "v2131": _SUITE_V2131,
}


def suite(name: str = "v2120") -> tuple[dict[str, Any], ...]:
    """Return immutable copies of the 10 slices for the named benchmark suite."""
    if name not in _SUITES:
        raise ValueError(f"unknown suite {name!r}; expected one of {VALID_SUITES}")
    return tuple(dict(row) for row in _SUITES[name])


def excluded_chapters_for_book(book: str) -> set[int]:
    """Return union of ALL excluded chapters: Phase 3 holdouts + v2.12 + v2.13 + v2.13.1 slices."""
    excluded: set[int] = set()
    for lo, hi in HOLDOUT_RANGES.get(book, ()):
        excluded.update(range(lo, hi + 1))
    for spec in (*_SUITE_V2120, *_SUITE_V2130, *_SUITE_V2131):
        if spec["book"] == book:
            excluded.update(range(spec["start"], spec["end"] + 1))
    return excluded


def manifest_digest(name: str = "v2120") -> str:
    if name not in _SUITES:
        raise ValueError(f"unknown suite {name!r}; expected one of {VALID_SUITES}")
    raw = json.dumps(_SUITES[name], sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def _in_slice_range(book: str, chapter: int, group: str) -> bool:
    return any(
        s["book"] == book and s["group"] == group and s["start"] <= chapter <= s["end"]
        for s in (*_SUITE_V2120, *_SUITE_V2130, *_SUITE_V2131)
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
