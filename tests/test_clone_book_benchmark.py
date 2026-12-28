from pathlib import Path
import yaml

from dich_truyen_agent.checkpoints import CheckpointType, check_orchestrator_gate
from dich_truyen_agent.models import OperationStatus
from dich_truyen_agent.storage import sha256_file
from tools.clone_book_benchmark import clone_book_for_benchmark


def test_clone_book_for_benchmark(tmp_path: Path):
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    (source_dir / "raw").mkdir()
    (source_dir / "translations").mkdir()
    (source_dir / "reports").mkdir()

    # Setup source files
    (source_dir / "raw" / "0001-1.txt").write_text("第一章 仙府", encoding="utf-8")
    (source_dir / "translations" / "0001-1.txt").write_text(
        "Chương 1 Tiên Phủ", encoding="utf-8"
    )

    source_book = {
        "schema_version": 1,
        "book_slug": "source-slug",
        "title": "仙府",
        "author": "长亭",
        "translated_title": "Tiên Phủ",
        "translated_author": "Trường Đình",
        "scope_managed": True,
    }
    with open(source_dir / "book.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(source_book, f)

    source_glossary = {
        "schema_version": 1,
        "terms": {"仙府": {"translation": "Tiên Phủ", "category": "term"}},
    }
    with open(source_dir / "glossary.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(source_glossary, f)

    source_state = {
        "schema_version": 1,
        "chapters": [
            {
                "chapter_id": 1,
                "raw": {
                    "status": "completed",
                    "canonical_path": "raw/0001-1.txt",
                    "sha256": "dummy-raw-sha",
                    "updated_at": "2026-09-27T00:00:00Z",
                    "error": None,
                },
                "translation": {
                    "status": "completed",
                    "canonical_path": "translations/0001-1.txt",
                    "sha256": "dummy-trans-sha",
                    "updated_at": "2026-09-27T00:00:00Z",
                    "error": None,
                },
            }
        ],
    }
    with open(source_dir / "state.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(source_state, f)

    (source_dir / "checkpoints").mkdir()
    (source_dir / "checkpoints" / "crawl-approved.yaml").write_text(
        "checkpoint_type: crawl-approved\n", encoding="utf-8"
    )

    # Perform clone
    clone_book_for_benchmark(
        source_dir=source_dir,
        target_dir=target_dir,
        new_slug="target-slug",
        reset_glossary=True,
    )

    # Assertions
    assert target_dir.exists()
    assert (target_dir / "raw" / "0001-1.txt").read_text(
        encoding="utf-8"
    ) == "第一章 仙府"
    assert (target_dir / "translations").exists()
    assert list((target_dir / "translations").glob("*.txt")) == []

    with open(target_dir / "book.yaml", encoding="utf-8") as f:
        target_book = yaml.safe_load(f)
    assert target_book["book_slug"] == "target-slug"

    with open(target_dir / "glossary.yaml", encoding="utf-8") as f:
        target_glossary = yaml.safe_load(f)
    assert target_glossary["terms"] == {}

    with open(target_dir / "state.yaml", encoding="utf-8") as f:
        target_state = yaml.safe_load(f)
    assert target_state["chapters"][0]["raw"]["status"] == "completed"
    assert target_state["chapters"][0]["translation"]["status"] == "pending"
    assert target_state["chapters"][0]["translation"]["canonical_path"] is None
    assert (target_dir / "checkpoints" / "crawl-approved.yaml").exists()


def make_slice_source(tmp_path: Path):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "raw").mkdir()
    (source_dir / "translations").mkdir()
    (source_dir / "reports").mkdir()
    (source_dir / "checkpoints").mkdir()

    source_book = {
        "schema_version": 1,
        "book_slug": "source-slug",
        "source_url": "https://www.piaotia.com/html/8/8717/index.html",
        "title": "剑来",
        "author": "烽火",
        "translated_title": "Kiếm Lai",
        "translated_author": "Phong Hỏa",
        "scope_managed": True,
    }
    with open(source_dir / "book.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(source_book, f, allow_unicode=True, sort_keys=False)

    (source_dir / "reports" / "source-scope.yaml").write_text(
        "schema_version: 1\n", encoding="utf-8"
    )

    chapters = []
    state_chapters = []
    for cid in range(1, 6):
        fname = f"{cid:04d}-chuong-{cid}.txt"
        raw_path = source_dir / "raw" / fname
        trans_path = source_dir / "translations" / fname
        raw_path.write_text(f"第{cid}章\n" + ("内容" * 200), encoding="utf-8")
        trans_path.write_text(
            f"# Chương {cid}: Tiêu đề\n\n" + ("Nội dung dịch. " * 40),
            encoding="utf-8",
        )
        chapters.append(
            {
                "chapter_id": cid,
                "slug": f"chuong-{cid}",
                "source_url": f"https://www.piaotia.com/html/8/8717/{1000 + cid}.html",
                "original_title": f"第{cid}章",
                "raw_filename": fname,
                "translation_filename": fname,
            }
        )
        state_chapters.append(
            {
                "chapter_id": cid,
                "raw": {
                    "status": "completed",
                    "canonical_path": f"raw/{fname}",
                    "sha256": sha256_file(raw_path),
                    "updated_at": "2026-12-01T00:00:00Z",
                    "error": None,
                },
                "translation": {
                    "status": "completed",
                    "canonical_path": f"translations/{fname}",
                    "sha256": sha256_file(trans_path),
                    "updated_at": "2026-12-01T00:00:00Z",
                    "error": None,
                },
            }
        )

    with open(source_dir / "chapters.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(
            {"schema_version": 1, "chapters": chapters}, f, allow_unicode=True
        )
    with open(source_dir / "state.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(
            {"schema_version": 1, "chapters": state_chapters}, f, allow_unicode=True
        )

    snapshot_glossary = {
        "schema_version": 1,
        "terms": {
            "陈平安": {
                "translation": "Trần Bình An",
                "category": "character",
                "source": "chapter_1_proposal",
                "is_canonical": False,
            },
            "齐静春": {
                "translation": "Tề Tĩnh Xuân",
                "category": "character",
                "source": "chapter_3_proposal",
                "is_canonical": False,
            },
            "剑气长城": {
                "translation": "Kiếm Khí Trường Thành",
                "category": "location",
                "source": "chapter_4_proposal",
                "is_canonical": False,
            },
        },
    }
    with open(source_dir / "glossary.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(snapshot_glossary, f, allow_unicode=True, sort_keys=False)

    return source_dir


def test_clone_book_range_slice_with_snapshot(tmp_path: Path):
    source_dir = make_slice_source(tmp_path)
    target_dir = tmp_path / "target"
    clone_book_for_benchmark(
        source_dir,
        target_dir,
        "slice-test",
        reset_glossary=False,
        start_chapter=3,
        end_chapter=4,
        glossary_snapshot=source_dir / "glossary.yaml",
    )

    with open(target_dir / "chapters.yaml", encoding="utf-8") as f:
        target_chapters = yaml.safe_load(f)
    assert [c["chapter_id"] for c in target_chapters["chapters"]] == [1, 2, 3, 4]

    with open(target_dir / "state.yaml", encoding="utf-8") as f:
        target_state = yaml.safe_load(f)
    assert [c["chapter_id"] for c in target_state["chapters"]] == [1, 2, 3, 4]

    for ch in target_state["chapters"]:
        cid = ch["chapter_id"]
        fname = f"{cid:04d}-chuong-{cid}.txt"
        assert (target_dir / "raw" / fname).is_file()
        if cid < 3:
            assert ch["translation"]["status"] == "completed"
            assert ch["translation"]["canonical_path"] == f"translations/{fname}"
            copied_trans = target_dir / "translations" / fname
            assert copied_trans.is_file()
            assert ch["translation"]["sha256"] == sha256_file(copied_trans)
        else:
            assert ch["translation"]["status"] == "pending"
            assert ch["translation"]["canonical_path"] is None
            assert ch["translation"]["sha256"] is None
            assert not (target_dir / "translations" / fname).exists()

    assert not (target_dir / "raw" / "0005-chuong-5.txt").exists()
    assert not (target_dir / "translations" / "0005-chuong-5.txt").exists()

    with open(target_dir / "glossary.yaml", encoding="utf-8") as f:
        target_glossary = yaml.safe_load(f)
    assert list(target_glossary["terms"].keys()) == ["陈平安"]

    with open(target_dir / "book.yaml", encoding="utf-8") as f:
        target_book = yaml.safe_load(f)
    assert target_book["book_slug"] == "slice-test"
    assert target_book["scope_managed"] is False
    assert not (target_dir / "reports" / "source-scope.yaml").exists()

    with open(target_dir / "reports" / "crawl.yaml", encoding="utf-8") as f:
        crawl_report = yaml.safe_load(f)
    assert crawl_report["discovered_count"] == 4
    assert crawl_report["completed_count"] == 4

    gate = check_orchestrator_gate(target_dir, CheckpointType.CRAWL_APPROVED)
    assert gate.status == OperationStatus.OK


def test_clone_book_rejects_overlap_and_redirected_target(tmp_path: Path, monkeypatch):
    import os
    import subprocess
    import pytest
    import tools.clone_book_benchmark as mod

    source_dir = make_slice_source(tmp_path)
    sentinel = source_dir / "book.yaml"
    original_bytes = sentinel.read_bytes()

    # 1-3: target overlaps source_dir (same, child, parent)
    for bad in (source_dir, source_dir / "nested", source_dir.parent):
        with pytest.raises(ValueError):
            clone_book_for_benchmark(source_dir, bad, "bad-overlap")
        assert sentinel.read_bytes() == original_bytes

    # 4: target overlaps protected books/ directory
    fake_books = tmp_path / "books"
    existing_book = fake_books / "existing"
    existing_book.mkdir(parents=True)
    book_sentinel = existing_book / "sentinel.txt"
    book_sentinel.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(mod, "_BOOKS_ROOT", fake_books)
    for bad in (fake_books, existing_book, fake_books / "new"):
        with pytest.raises(ValueError):
            clone_book_for_benchmark(source_dir, bad, "bad-books")
        assert book_sentinel.read_text(encoding="utf-8") == "keep"

    # 5: redirected junction/symlink ancestor
    protected = tmp_path / "protected"
    protected.mkdir()
    prot_sentinel = protected / "keep.txt"
    prot_sentinel.write_text("safe", encoding="utf-8")
    link_dir = tmp_path / "link_dir"
    try:
        if os.name == "nt":
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_dir), str(protected)],
                check=True,
                capture_output=True,
            )
        else:
            link_dir.symlink_to(protected, target_is_directory=True)
        with pytest.raises(ValueError):
            clone_book_for_benchmark(source_dir, link_dir / "sub", "bad-link")
        assert prot_sentinel.read_text(encoding="utf-8") == "safe"
        assert not (protected / "sub").exists()
    finally:
        if link_dir.exists() or link_dir.is_symlink():
            if os.name == "nt":
                link_dir.rmdir()
            else:
                link_dir.unlink()
