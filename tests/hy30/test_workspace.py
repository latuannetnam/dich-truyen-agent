"""Tests for verified block clone building."""

from hashlib import sha256
import json
from pathlib import Path

import pytest
import yaml

from tools.hybrid_benchmark.hy30.suite import BLOCKS
from tools.hybrid_benchmark.hy30.workspace import (
    check_hash,
    check_target,
    clone_block,
    prepare_branch_clone,
    verify_source,
)


def _sha(data: bytes) -> str:
    return sha256(data).hexdigest()


def _tree_digest(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): _sha(p.read_bytes())
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _make_source(
    tmp_path: Path,
    block,
    *,
    with_future_term=False,
    missing_snap=False,
    bad_pred_status="promoted",
    dup_url=False,
    missing_raw_hash=False,
    bad_filename=False,
):
    src = tmp_path / "books" / block.book
    (src / "raw").mkdir(parents=True)
    (src / "translations").mkdir(parents=True)
    (src / "checkpoints" / "glossary-snapshots").mkdir(parents=True)
    (src / "reports").mkdir(parents=True)
    (src / "reports" / "qa-cache.json").write_text("{}", encoding="utf-8")
    (src / "book.yaml").write_text(
        f"book_slug: {block.book}\ntitle: Test\n", encoding="utf-8"
    )
    (src / "style.yaml").write_text("name: general\n", encoding="utf-8")

    cat_rows = []
    state_rows = []
    hashes = {}

    pred_id = block.predecessor
    pred_bytes = f"# Chương {pred_id}: Pred\n\nNội dung trước.".encode("utf-8")
    pred_name = f"ch_{pred_id:04d}.txt"
    (src / "translations" / pred_name).write_bytes(pred_bytes)
    hashes[f"translation:{pred_id}"] = _sha(pred_bytes)
    cat_rows.append(
        {
            "chapter_id": pred_id,
            "raw_filename": f"ch_{pred_id:04d}_raw.txt",
            "translation_filename": pred_name,
            "source_url": f"https://example.com/{pred_id}",
        }
    )
    state_rows.append(
        {
            "chapter_id": pred_id,
            "raw": {"sha256": _sha(b"pred raw")},
            "translation": {"status": bad_pred_status, "sha256": _sha(pred_bytes)},
        }
    )

    for idx, cid in enumerate(block.ids):
        raw_bytes = f"第{cid}章\n测试内容".encode("utf-8")
        rname = (
            "../escape.txt" if (bad_filename and idx == 0) else f"ch_{cid:04d}_raw.txt"
        )
        if not (bad_filename and idx == 0):
            (src / "raw" / rname).write_bytes(raw_bytes)
        (src / "translations" / f"ch_{cid:04d}.txt").write_text(
            "TARGET MUST NOT COPY", encoding="utf-8"
        )
        url = (
            f"https://example.com/{pred_id}"
            if (dup_url and idx == 0)
            else f"https://example.com/{cid}"
        )
        cat_rows.append(
            {
                "chapter_id": cid,
                "raw_filename": rname,
                "translation_filename": f"ch_{cid:04d}.txt",
                "source_url": url,
            }
        )
        rhash = None if (missing_raw_hash and idx == 0) else _sha(raw_bytes)
        if rhash:
            hashes[f"raw:{cid}"] = rhash
        state_rows.append(
            {
                "chapter_id": cid,
                "raw": {"sha256": rhash} if rhash else {},
                "translation": {
                    "status": "promoted",
                    "sha256": _sha(b"should not copy"),
                },
            }
        )

    # Extra out-of-range chapter that must never be copied.
    extra = block.end + 5
    (src / "raw" / f"ch_{extra:04d}_raw.txt").write_text(
        "OUT OF RANGE", encoding="utf-8"
    )

    (src / "chapters.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": cat_rows}, allow_unicode=True),
        encoding="utf-8",
    )
    (src / "state.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": 1, "chapters": state_rows}, allow_unicode=True
        ),
        encoding="utf-8",
    )

    if not missing_snap:
        terms = {
            "剑": {
                "translation": "kiếm",
                "source": f"chapter_{block.snapshot:04d}_raw.txt",
            }
        }
        if with_future_term:
            terms["未来"] = {
                "translation": "tương lai",
                "source": f"chapter_{block.snapshot + 1:04d}_raw.txt",
            }
        snap_bytes = yaml.safe_dump(
            {"schema_version": 1, "terms": terms}, allow_unicode=True
        ).encode("utf-8")
        (
            src
            / "checkpoints"
            / "glossary-snapshots"
            / f"chapter-{block.snapshot:04d}.yaml"
        ).write_bytes(snap_bytes)
        hashes[f"snapshot:{block.snapshot}"] = _sha(snap_bytes)
    return src, hashes


def test_strict_hash(tmp_path):
    f = tmp_path / "chapter"
    f.write_bytes(b"source")
    check_hash(f, sha256(b"source").hexdigest())
    for expected in (None, "", "f" * 64):
        with pytest.raises(ValueError):
            check_hash(f, expected)


def test_verify_source_rejects_bad_filename_and_closed(tmp_path):
    b = BLOCKS[0]
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    f = raw_dir / "ch.txt"
    f.write_bytes(b"abc")
    with pytest.raises(PermissionError):
        verify_source(tmp_path, b, None, b.start, "raw", "ch.txt", _sha(b"abc"))
    with pytest.raises(PermissionError):
        verify_source(tmp_path, b, b, b.start, "raw", "sub/ch.txt", _sha(b"abc"))
    with pytest.raises(PermissionError):
        verify_source(tmp_path, b, b, b.start, "metadata", "ch.txt", _sha(b"abc"))
    assert verify_source(tmp_path, b, b, b.start, "raw", "ch.txt", _sha(b"abc")) == f


def test_clone_block_is_clean_and_preserves_source(tmp_path):
    b = BLOCKS[0]
    src, hashes = _make_source(tmp_path, b)
    before = _tree_digest(src)
    base = tmp_path / ".tmp-bench" / "hy-mt3-30b"
    run_root = base / "demo-run"

    # Remove snapshot hash to verify appendix recording path.
    appendix = run_root / "snapshot-appendix.json"
    hashes_no_snap = {k: v for k, v in hashes.items() if not k.startswith("snapshot:")}
    clone = clone_block(
        src,
        run_root,
        b,
        b,
        hashes_no_snap,
        allowed_base=base,
        snapshot_appendix_path=appendix,
    )
    assert _tree_digest(src) == before
    assert appendix.is_file()
    assert (
        json.loads(appendix.read_text(encoding="utf-8"))[f"{b.book}:{b.snapshot}"]
        == hashes[f"snapshot:{b.snapshot}"]
    )

    # Only predecessor translation is copied; no target translations or QA cache.
    trans_files = [p.name for p in (clone / "translations").iterdir()]
    assert trans_files == [f"ch_{b.predecessor:04d}.txt"]
    raw_files = sorted(p.name for p in (clone / "raw").iterdir())
    assert raw_files == [f"ch_{cid:04d}_raw.txt" for cid in b.ids]
    assert not (clone / "reports" / "qa-cache.json").exists()

    cloned_state = yaml.safe_load((clone / "state.yaml").read_text(encoding="utf-8"))
    for row in cloned_state["chapters"]:
        if row["chapter_id"] in b.ids:
            assert row["translation"]["status"] == "pending"

    branch = prepare_branch_clone(
        clone,
        run_root / "branch-g",
        source_root=src,
        run_root=run_root,
        allowed_base=base,
    )
    assert (branch / "checkpoints" / "crawl-approved.yaml").is_file()


@pytest.mark.parametrize(
    "kwargs,exc",
    [
        ({"missing_snap": True}, ValueError),
        ({"with_future_term": True}, ValueError),
        ({"bad_pred_status": "pending"}, ValueError),
        ({"dup_url": True}, ValueError),
        ({"missing_raw_hash": True}, ValueError),
        ({"bad_filename": True}, PermissionError),
    ],
)
def test_clone_block_rejects_invalid_sources(tmp_path, kwargs, exc):
    b = BLOCKS[0]
    src, hashes = _make_source(tmp_path, b, **kwargs)
    base = tmp_path / ".tmp-bench" / "hy-mt3-30b"
    run_root = base / "demo-run"
    with pytest.raises(exc):
        clone_block(src, run_root, b, b, hashes, allowed_base=base)


def test_check_target_rejects_existing_and_outside(tmp_path):
    src = tmp_path / "books" / "s"
    src.mkdir(parents=True)
    base = tmp_path / ".tmp-bench" / "hy-mt3-30b"
    run_root = base / "r"
    existing = run_root / "exists"
    existing.mkdir(parents=True)
    with pytest.raises(ValueError):
        check_target(src, run_root, existing, allowed_base=base)
    with pytest.raises(PermissionError):
        check_target(src, run_root, tmp_path / "outside", allowed_base=base)


def test_clone_block_does_not_create_dir_outside_base_or_empty_hash_bypass(tmp_path):
    b = BLOCKS[0]
    src, hashes = _make_source(tmp_path, b)
    base = tmp_path / ".tmp-bench" / "hy-mt3-30b"
    bad_root = tmp_path / "outside-root"
    with pytest.raises(PermissionError):
        clone_block(src, bad_root, b, b, hashes, allowed_base=base)
    assert not bad_root.exists()

    # Empty string digest must fail instead of bypassing check (I14).
    good_root = base / "demo-empty-hash"
    bad_hashes = {**hashes, f"raw:{b.start}": ""}
    with pytest.raises(ValueError, match="digest"):
        clone_block(src, good_root, b, b, bad_hashes, allowed_base=base)

    # Appendix outside run_root must be rejected (C4).
    outside_app = tmp_path / "evil-appendix.json"
    hashes_no_snap = {k: v for k, v in hashes.items() if not k.startswith("snapshot:")}
    with pytest.raises(PermissionError):
        clone_block(
            src,
            base / "demo-app",
            b,
            b,
            hashes_no_snap,
            allowed_base=base,
            snapshot_appendix_path=outside_app,
        )
    assert not outside_app.exists()
