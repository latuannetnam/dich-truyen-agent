from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
import yaml

from dich_truyen_agent.storage import sha256_file
from tools.hybrid_benchmark.v2120.manifest import (
    GOU_ZAI,
    KHAI_CUC,
    authorize_read,
    excluded_chapters_for_book,
    lookahead_window_coverage,
    suite,
)
from tools.hybrid_benchmark.v2120.workspace import PROJECT_ROOT, prepare_slice


def _make_fake_book(
    base: Path, book: str, chapter_ids: list[int], snapshot_ch: int
) -> Path:
    bdir = base / book
    (bdir / "raw").mkdir(parents=True, exist_ok=True)
    (bdir / "translations").mkdir(parents=True, exist_ok=True)
    (bdir / "checkpoints" / "glossary-snapshots").mkdir(parents=True, exist_ok=True)
    (bdir / "book.yaml").write_text(f"book_slug: {book}\n", encoding="utf-8")
    (bdir / "style.yaml").write_text("name: tien_hiep\n", encoding="utf-8")
    cat_rows = []
    state_rows = []
    for cid in chapter_ids:
        rf = bdir / "raw" / f"chuong-{cid:04d}.txt"
        tf = bdir / "translations" / f"chuong-{cid:04d}.txt"
        rf.write_text(f"正文{cid}", encoding="utf-8")
        tf.write_text(f"Dịch {cid}", encoding="utf-8")
        cat_rows.append(
            {
                "chapter_id": cid,
                "original_title": f"Ch{cid}",
                "raw_filename": rf.name,
                "translation_filename": tf.name,
            }
        )
        state_rows.append(
            {
                "chapter_id": cid,
                "raw": {"status": "completed", "sha256": sha256_file(rf)},
                "translation": {"status": "completed", "sha256": sha256_file(tf)},
            }
        )
    (bdir / "chapters.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": cat_rows}), encoding="utf-8"
    )
    (bdir / "state.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": state_rows}), encoding="utf-8"
    )
    snap = (
        bdir / "checkpoints" / "glossary-snapshots" / f"chapter-{snapshot_ch:04d}.yaml"
    )
    snap.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "terms": {
                    "旧": {
                        "translation": "Cũ",
                        "source": f"chapter_{snapshot_ch}_proposal",
                    },
                    "未来": {
                        "translation": "Tương lai",
                        "source": f"chapter_{snapshot_ch + 10}_proposal",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    return bdir


def test_manifest_and_sealed_source():
    sizes = Counter()
    for s in suite():
        sizes[s["group"]] += s["end"] - s["start"] + 1
    assert sizes == {"dev": 15, "eval": 15, "cross": 15, "continuous": 40}
    assert not authorize_read(GOU_ZAI, 1100, "raw", "dev", {})
    assert not authorize_read(
        GOU_ZAI, 1139, "translation", "eval", {"eval_open": True, "freeze_digest": "f"}
    )
    assert not authorize_read(
        "khai-cuc-hoang-co-thanh-the-v29-exact", 4, "raw", "dev", {}
    )
    assert not authorize_read(KHAI_CUC, 4, "raw", "calibrate", {})
    assert authorize_read(
        GOU_ZAI,
        1100,
        "raw",
        "continuous",
        {
            "continuous_open": True,
            "freeze_digest": "f",
            "continuous_labels_sealed": True,
        },
    )


def test_prepare_slice_never_reads_sealed_or_future_terms(tmp_path: Path):
    src = _make_fake_book(
        tmp_path / "src", GOU_ZAI, [1099, 1100, 1101, 1449, 1450, 1451], 1420
    )
    bench_root = PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-{tmp_path.name}"
    reads: list[tuple[str, int, str]] = []

    try:
        # Sealed continuous slice is denied before touching filesystem.
        cont_spec = next(s for s in suite() if s["key"] == "gz_continuous_40")
        with pytest.raises(PermissionError):
            prepare_slice(
                src, bench_root, cont_spec, {}, read_hook=lambda *a: reads.append(a)
            )
        assert reads == []

        # Future snapshot >= start rejected.
        bad_snap = {
            "key": "gz_bad",
            "book": GOU_ZAI,
            "group": "dev",
            "start": 1450,
            "end": 1451,
            "predecessor": 1449,
            "snapshot": 1450,
        }
        with pytest.raises(ValueError, match="snapshot"):
            prepare_slice(src, bench_root, bad_snap, {})

        # Wrong predecessor rejected.
        bad_pred = {**bad_snap, "snapshot": 1420, "predecessor": 1448}
        with pytest.raises(ValueError, match="predecessor"):
            prepare_slice(src, bench_root, bad_pred, {})

        # Authorized slice copies ONLY authorized files and filters future glossary terms.
        ok_spec = {**bad_snap, "snapshot": 1420}
        clone = prepare_slice(
            src, bench_root, ok_spec, {}, read_hook=lambda *a: reads.append(a)
        )
        assert (GOU_ZAI, 1449, "translation") in reads
        assert all(not (1100 <= cid <= 1139) for _, cid, _ in reads)
        gloss = yaml.safe_load((clone / "glossary.yaml").read_text(encoding="utf-8"))
        assert "旧" in gloss["terms"]
        assert "未来" not in gloss["terms"]
        # Never fabricates production checkpoint directory
        assert not (clone / "checkpoints").exists()
    finally:
        import shutil

        if bench_root.exists():
            shutil.rmtree(bench_root, ignore_errors=True)


def test_lookahead_10_20_stats_never_cross_excluded_gaps():
    excluded = excluded_chapters_for_book(GOU_ZAI)
    assert 1100 in excluded and 1494 in excluded and 1450 in excluded
    cov = lookahead_window_coverage(list(range(1, 50)), {25}, windows=(10, 20))
    assert cov[10] == (24 - 10) + (24 - 10)
    assert cov[20] == (24 - 20) + (24 - 20)


def test_v2130_suite_union_exclusions_and_historical_digest_stability():
    from tools.hybrid_benchmark.v2120.manifest import (
        CROSS_BOOKS,
        KIEM_DAO,
        manifest_digest,
    )

    assert KIEM_DAO in CROSS_BOOKS
    # Default v2120 signature and digest remain unchanged
    assert manifest_digest() == manifest_digest("v2120")
    assert manifest_digest("v2130") != manifest_digest("v2120")

    sizes = Counter()
    for s in suite("v2130"):
        sizes[s["group"]] += s["end"] - s["start"] + 1
    assert sizes == {"dev": 15, "eval": 15, "cross": 15, "continuous": 40}

    # Union exclusions on GOU_ZAI: 50 holdout + 15 dev + 15 eval v2120 + 15 eval v2130 + 15 eval v2131 + 40 continuous = 150
    excl_gz = excluded_chapters_for_book(GOU_ZAI)
    assert len(excl_gz) == 150
    for cid in (220, 224, 950, 954, 1320, 1324, 100, 800, 1400, 1100, 1139, 1494):
        assert cid in excl_gz

    # Fresh v2130 eval slices are also blocked during dev phase
    assert not authorize_read(GOU_ZAI, 220, "raw", "dev", {})
    assert not authorize_read(GOU_ZAI, 950, "raw", "dev", {})
    assert not authorize_read(GOU_ZAI, 1320, "raw", "dev", {})
    assert not authorize_read(KIEM_DAO, 4, "raw", "calibrate", {})

    with pytest.raises(ValueError, match="unknown suite"):
        suite("v9999")


def test_v2131_suite_union_exclusions_and_historical_digest_stability():
    from tools.hybrid_benchmark.v2120.manifest import (
        KIEM_LAI,
        manifest_digest,
    )

    assert manifest_digest("v2120") == manifest_digest()
    assert manifest_digest("v2131") != manifest_digest("v2120")
    assert manifest_digest("v2131") != manifest_digest("v2130")

    sizes = Counter()
    for s in suite("v2131"):
        sizes[s["group"]] += s["end"] - s["start"] + 1
    assert sizes == {"dev": 15, "eval": 15, "cross": 15, "continuous": 40}

    excl_gz = excluded_chapters_for_book(GOU_ZAI)
    assert len(excl_gz) == 150
    for cid in (350, 354, 520, 524, 1250, 1254):
        assert cid in excl_gz
    assert len(excluded_chapters_for_book(KIEM_LAI)) == 73

    # Fresh v2131 eval & cross slices are blocked during dev phase
    assert not authorize_read(GOU_ZAI, 350, "raw", "dev", {})
    assert not authorize_read(GOU_ZAI, 520, "raw", "dev", {})
    assert not authorize_read(GOU_ZAI, 1250, "raw", "dev", {})


def test_check_target_allows_v2130_and_v2131_and_rejects_other(tmp_path: Path):
    from tools.hybrid_benchmark.v2120.workspace import check_target

    src = tmp_path / "src"
    src.mkdir()
    root_2130 = PROJECT_ROOT / ".tmp-bench" / "v2130" / f"_pytest-{tmp_path.name}"
    assert check_target(src, root_2130, root_2130 / "slice-a") == root_2130 / "slice-a"
    root_2131 = PROJECT_ROOT / ".tmp-bench" / "v2131" / f"_pytest-{tmp_path.name}"
    assert check_target(src, root_2131, root_2131 / "slice-a") == root_2131 / "slice-a"
    root_other = PROJECT_ROOT / ".tmp-bench" / "other" / f"_pytest-{tmp_path.name}"
    with pytest.raises(ValueError, match="v2120.*v2130.*v2131"):
        check_target(src, root_other, root_other / "slice-a")
    books_target = PROJECT_ROOT / "books" / f"_pytest-{tmp_path.name}"
    with pytest.raises(ValueError, match="v2120.*v2130.*v2131"):
        check_target(src, books_target, books_target / "slice-a")
