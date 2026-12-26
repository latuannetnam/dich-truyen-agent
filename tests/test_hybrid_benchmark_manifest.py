from dataclasses import replace

import pytest

from tools.hybrid_benchmark.manifest import (
    chapter_keys,
    default_slices,
    guard_open,
    manifest_digest,
    require_open,
    validate_manifest,
)


def test_default_ranges_and_predecessors():
    rows = default_slices()
    validate_manifest(rows)
    assert [(r.group, r.start, r.end, r.snapshot) for r in rows] == [
        ("kl_dev", 4, 8, "seed-0003.yaml"),
        ("kl_dev", 84, 85, "chapter-0050.yaml"),
        ("kl_dev", 1075, 1084, "chapter-1050.yaml"),
        ("kl_eval", 74, 77, "chapter-0050.yaml"),
        ("kl_eval", 90, 93, "chapter-0050.yaml"),
        ("kl_eval", 1092, 1095, "chapter-1050.yaml"),
        ("gz_eval", 1500, 1504, "chapter-1470.yaml"),
        ("gz_eval", 1515, 1519, "chapter-1485.yaml"),
    ]
    assert [r.predecessor for r in rows] == [3, 83, 1074, 73, 89, 1091, 1499, 1514]


def test_manifest_rejects_duplicate_key_and_missing_range():
    rows = default_slices()
    with pytest.raises(ValueError, match="duplicate slice key"):
        validate_manifest(rows[:-1] + (replace(rows[-1], key=rows[0].key),))
    with pytest.raises(ValueError):
        validate_manifest(rows[:-1])


@pytest.mark.parametrize(
    "snapshot", ["chapter-1515.yaml", "chapter-1550.yaml", "../chapter-1485.yaml", ""]
)
def test_manifest_rejects_invalid_snapshot(snapshot):
    rows = default_slices()
    with pytest.raises(ValueError, match="snapshot"):
        validate_manifest(rows[:-1] + (replace(rows[-1], snapshot=snapshot),))


def test_manifest_rejects_invalid_predecessor():
    rows = default_slices()
    with pytest.raises(ValueError, match="predecessor"):
        validate_manifest((replace(rows[0], start=1, end=5),) + rows[1:])


def test_manifest_rejects_overlap_even_with_preserved_group_count():
    rows = default_slices()
    with pytest.raises(ValueError, match="duplicate chapter"):
        validate_manifest(
            rows[:-1]
            + (replace(rows[-1], start=1504, end=1508, snapshot="chapter-1474.yaml"),)
        )


def test_manifest_rejects_chapters_outside_training_exclusions():
    rows = default_slices()
    with pytest.raises(ValueError, match="holdout exclusions"):
        validate_manifest(rows[:-1] + (replace(rows[-1], start=1540, end=1544),))


def test_chapter_keys_include_book_slug():
    row = replace(default_slices()[0], start=4, end=4)
    other = replace(row, key="other", book="another-book")
    assert set(chapter_keys((row, other))) == {("kiem-lai", 4), ("another-book", 4)}


def test_manifest_digest_changes_with_snapshot():
    rows = default_slices()
    original_digest = manifest_digest(rows)
    assert len(original_digest) == 64
    assert manifest_digest(default_slices()) == original_digest
    assert (
        manifest_digest(rows[:-1] + (replace(rows[-1], snapshot="chapter-1484.yaml"),))
        != original_digest
    )


@pytest.mark.parametrize("group", ["gz_eval", "kl_eval", "typo"])
@pytest.mark.parametrize("frozen_digest", [None, "", "mismatch"])
def test_require_open_rejects_unfrozen_or_unknown_group(group, frozen_digest):
    with pytest.raises(ValueError):
        require_open(group, frozen_digest, "frozen")


def test_require_open_permits_unfrozen_development_and_locked_holdout():
    require_open("kl_dev", None, "actual")
    require_open("gz_eval", "config", "config")
    with pytest.raises(ValueError):
        require_open("gz_eval", "", "")


@pytest.mark.parametrize("branch", ["B1", "B2a", "B2b", "B2c", "B2d", "unknown"])
def test_guard_open_rejects_unapproved_holdout_branches(branch):
    events = []
    with pytest.raises(ValueError, match="branch"):
        guard_open(
            default_slices()[-1],
            branch,
            frozen_digest="config",
            actual_digest="config",
            frozen_manifest_digest="slices",
            actual_manifest_digest="slices",
            record_event=events.append,
        )
    assert events == []


@pytest.mark.parametrize("frozen_manifest_digest", [None, "", "mismatch"])
def test_guard_open_rejects_manifest_mismatch_even_if_configuration_matches(
    frozen_manifest_digest,
):
    events = []
    with pytest.raises(ValueError, match="manifest digest"):
        guard_open(
            default_slices()[-1],
            "selected",
            frozen_digest="config",
            actual_digest="config",
            frozen_manifest_digest=frozen_manifest_digest,
            actual_manifest_digest="slices",
            record_event=events.append,
        )
    assert events == []


@pytest.mark.parametrize("branch", ["L0", "A", "selected"])
def test_guard_open_records_each_locked_holdout_access(branch):
    events = []
    row = default_slices()[-1]
    for _ in range(2):
        guard_open(
            row,
            branch,
            frozen_digest="config",
            actual_digest="config",
            frozen_manifest_digest="slices",
            actual_manifest_digest="slices",
            record_event=events.append,
        )
    assert len(events) == 2
    for event in events:
        assert event["slice_key"] == "gou_zai_edge"
        assert event["group"] == "gz_eval"
        assert event["branch"] == branch
        assert event["manifest_digest"] == "slices"
        assert event["config_digest"] == "config"
        assert event["opened_at"]
