from pathlib import Path
import yaml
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
        "terms": [{"source": "仙府", "target": "Tiên Phủ", "category": "term"}],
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
    assert target_glossary["terms"] == []

    with open(target_dir / "state.yaml", encoding="utf-8") as f:
        target_state = yaml.safe_load(f)
    assert target_state["chapters"][0]["raw"]["status"] == "completed"
    assert target_state["chapters"][0]["translation"]["status"] == "not_started"
    assert target_state["chapters"][0]["translation"]["canonical_path"] is None
    assert (target_dir / "checkpoints" / "crawl-approved.yaml").exists()
