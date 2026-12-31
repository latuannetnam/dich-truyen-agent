"""Locked manifest for the Hy-MT3-30B-A3B vs Gemma 4 26B-A4B QAT benchmark."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any

from tools.hybrid_benchmark.v2120.manifest import (
    GOU_ZAI as GZ,
    KIEM_DAO as KD,
    KIEM_LAI as KL,
    MO_RI as MR,
    SEALED_CONTINUOUS_RANGE,
    SHU_SHI as SS,
    excluded_chapters_for_book,
)

LT = "long-tang-clean-60"
PILOT: tuple[int, ...] = (4, 6, 10, 15, 18)


@dataclass(frozen=True)
class Block:
    phase: str
    book: str
    start: int
    snapshot: int
    size: int = 5

    @property
    def ids(self) -> range:
        return range(self.start, self.start + self.size)

    @property
    def end(self) -> int:
        return self.start + self.size - 1

    @property
    def predecessor(self) -> int:
        return self.start - 1

    @property
    def key(self) -> str:
        return f"{self.phase}:{self.book}:{self.start}-{self.end}"


BLOCKS: tuple[Block, ...] = (
    Block("dev", GZ, 670, 640),
    Block("pilot", LT, 4, 1, 17),
    Block("main", GZ, 165, 135),
    Block("main", GZ, 745, 715),
    Block("main", GZ, 1360, 1330),
    Block("main", LT, 33, 1),
    Block("main", KD, 12, 1),
    Block("main", MR, 720, 689),
    Block("main", SS, 760, 730),
    Block("main", KL, 131, 100),
    Block("main", KL, 881, 850),
    Block("continuous", GZ, 1000, 999, 40),
)


def is_old_sealed_continuous(book: str, cid: int) -> bool:
    """Return True when (book, cid) lies inside the legacy sealed 1100-1139 range."""
    s_book, s_lo, s_hi = SEALED_CONTINUOUS_RANGE
    return book == s_book and s_lo <= int(cid) <= s_hi


def validate(blocks: Iterable[Block]) -> None:
    """Validate that the manifest matches the frozen 12-block Hy-MT3 suite."""
    blocks_tuple = tuple(blocks)
    if blocks_tuple != BLOCKS:
        raise ValueError("manifest drift")
    seen: set[tuple[str, int]] = set()
    for b in blocks_tuple:
        scope = {*b.ids, b.start - 1, b.snapshot}
        denied = set(excluded_chapters_for_book(b.book))
        # Always forbid the legacy continuous holdout regardless of external lock flags.
        s_book, s_lo, s_hi = SEALED_CONTINUOUS_RANGE
        if b.book == s_book:
            denied.update(range(s_lo, s_hi + 1))
        if b.phase == "dev":
            denied = denied.difference(range(670, 675))
        keys = {(b.book, i) for i in b.ids}
        if not 0 < b.snapshot < b.start or scope & denied or seen & keys:
            raise ValueError("invalid slice")
        seen.update(keys)


def manifest_records(blocks: Iterable[Block] = BLOCKS) -> list[dict[str, Any]]:
    """Serialize validated blocks with dataclasses.asdict for freeze records."""
    validate(blocks)
    return [asdict(b) for b in blocks]


def validate_catalog_uniqueness(catalog_entries: Iterable[dict[str, Any]]) -> None:
    """Reject duplicate chapter IDs or duplicate source URLs across a catalog."""
    seen_ids: set[int] = set()
    seen_urls: set[str] = set()
    for entry in catalog_entries:
        cid = int(entry["chapter_id"])
        if cid in seen_ids:
            raise ValueError(f"duplicate chapter_id: {cid}")
        seen_ids.add(cid)
        url = str(entry.get("source_url") or "").strip()
        if url:
            if url in seen_urls:
                raise ValueError(f"duplicate source_url: {url}")
            seen_urls.add(url)


def pilot_snapshot_note(*, post_ch3_digest: str | None) -> dict[str, Any]:
    """Document snapshot provenance for the Long Tang pilot (fallback to snapshot 1)."""
    if post_ch3_digest:
        return {
            "snapshot_source": "post_ch3_verified",
            "post_ch3_digest": post_ch3_digest,
            "historical_difference": None,
        }
    return {
        "snapshot_source": "chapter_0001_shared_fallback",
        "post_ch3_digest": None,
        "historical_difference": (
            "Post-chapter-3 23-term snapshot digest unavailable; "
            "both branches use verified snapshot 1."
        ),
    }
