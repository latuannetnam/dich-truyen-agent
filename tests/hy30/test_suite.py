"""Tests for Hy-MT3 benchmark suite manifest."""

import pytest

from tools.hybrid_benchmark.hy30.suite import (
    BLOCKS,
    LT,
    PILOT,
    Block,
    is_old_sealed_continuous,
    manifest_records,
    pilot_snapshot_note,
    validate,
    validate_catalog_uniqueness,
)
from tools.hybrid_benchmark.v2120.manifest import GOU_ZAI


def test_manifest():
    validate(BLOCKS)
    assert len(BLOCKS) == 12
    assert sum(b.size for b in BLOCKS) == 107
    assert sum(b.size for b in BLOCKS if b.phase == "dev") == 5
    assert sum(b.size for b in BLOCKS if b.phase == "pilot") == 17
    assert sum(b.size for b in BLOCKS if b.phase == "main") == 45
    assert sum(b.size for b in BLOCKS if b.phase == "continuous") == 40
    assert PILOT == (4, 6, 10, 15, 18)
    with pytest.raises(ValueError):
        validate((*BLOCKS, BLOCKS[0]))


def test_long_tang_shared_snapshot_without_target_overlap():
    lt_blocks = [b for b in BLOCKS if b.book == LT]
    assert len(lt_blocks) == 2
    assert lt_blocks[0].snapshot == 1 and lt_blocks[1].snapshot == 1
    assert set(lt_blocks[0].ids).isdisjoint(lt_blocks[1].ids)


def test_continuous_1000_separate_and_1100_always_blocked():
    cont = BLOCKS[-1]
    assert cont.phase == "continuous"
    assert cont.book == GOU_ZAI
    assert list(cont.ids) == list(range(1000, 1040))
    assert cont.predecessor == 999 and cont.snapshot == 999
    assert not any(is_old_sealed_continuous(b.book, i) for b in BLOCKS for i in b.ids)
    assert is_old_sealed_continuous(GOU_ZAI, 1100)
    assert is_old_sealed_continuous(GOU_ZAI, 1139)
    with pytest.raises(ValueError):
        validate((*BLOCKS[:-1], Block("continuous", GOU_ZAI, 1100, 1099, 40)))


def test_dev_only_reuses_670_to_674():
    dev = BLOCKS[0]
    assert dev.phase == "dev" and list(dev.ids) == list(range(670, 675))
    with pytest.raises(ValueError):
        validate((Block("main", GOU_ZAI, 670, 640), *BLOCKS[1:]))
    with pytest.raises(ValueError):
        validate((Block("dev", GOU_ZAI, 4, 3), *BLOCKS[1:]))


def test_manifest_records_serializes_with_asdict():
    records = manifest_records()
    assert len(records) == 12
    assert records[0] == {
        "phase": "dev",
        "book": GOU_ZAI,
        "start": 670,
        "snapshot": 640,
        "size": 5,
    }


def test_catalog_uniqueness_rejects_duplicate_id_or_url():
    validate_catalog_uniqueness(
        [
            {"chapter_id": 1, "source_url": "https://example.com/1"},
            {"chapter_id": 2, "source_url": "https://example.com/2"},
        ]
    )
    with pytest.raises(ValueError, match="duplicate chapter_id"):
        validate_catalog_uniqueness(
            [
                {"chapter_id": 1, "source_url": "https://example.com/1"},
                {"chapter_id": 1, "source_url": "https://example.com/2"},
            ]
        )
    with pytest.raises(ValueError, match="duplicate source_url"):
        validate_catalog_uniqueness(
            [
                {"chapter_id": 1, "source_url": "https://example.com/same"},
                {"chapter_id": 2, "source_url": "https://example.com/same"},
            ]
        )


def test_pilot_snapshot_note_tracks_fallback():
    fb = pilot_snapshot_note(post_ch3_digest=None)
    assert fb["snapshot_source"] == "chapter_0001_shared_fallback"
    assert fb["historical_difference"]
    ok = pilot_snapshot_note(post_ch3_digest="a" * 64)
    assert ok["snapshot_source"] == "post_ch3_verified"
    assert ok["historical_difference"] is None
