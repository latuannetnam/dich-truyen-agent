from pathlib import Path

from dich_truyen_agent.models import (
    BookMetadata,
    BookState,
    ChapterCatalog,
    ChapterState,
    OperationStatus,
    StageRecord,
    StageStatus,
    TranslationStyle,
)
from dich_truyen_agent.paths import temp_sibling_path, workspace_paths
from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model, sha256_file
from dich_truyen_agent.workspace import initialize_workspace, resume_workspace


def test_initialize_workspace_creates_documented_layout(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    result = initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)

    assert result.status is OperationStatus.OK
    assert all(path.exists() for path in paths.stage_directories)
    assert all(
        path.exists() for path in (paths.book, paths.chapters, paths.state, paths.style)
    )


def test_update_book_metadata(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    workspace_root = initialized_workspace(books_root, metadata, catalog, style)
    from dich_truyen_agent.workspace import update_book_metadata

    result = update_book_metadata(
        workspace_root,
        translated_title="Tiêu đề đã dịch",
        translated_author="Tác giả đã dịch",
    )
    assert result.status is OperationStatus.OK

    paths = workspace_paths(books_root, metadata.book_slug)
    updated_meta = load_yaml_model(paths.book, BookMetadata)
    assert updated_meta.translated_title == "Tiêu đề đã dịch"
    assert updated_meta.translated_author == "Tác giả đã dịch"


def test_initialize_refuses_overwrite(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)
    before = paths.book.read_bytes()

    result = initialize_workspace(books_root, metadata, catalog, style)

    assert result.status is OperationStatus.BLOCKED
    assert paths.book.read_bytes() == before


def initialized_workspace(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> Path:
    initialize_workspace(books_root, metadata, catalog, style)
    return workspace_paths(books_root, metadata.book_slug).root


def test_resume_reports_orphan_temp_without_promoting_it(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    initialized_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)
    orphan = temp_sibling_path(paths.state)
    orphan.write_text("partial", encoding="utf-8")

    result = resume_workspace(books_root, metadata.book_slug)

    assert result.status is OperationStatus.OK
    assert result.orphan_temp_paths == [str(orphan)]
    assert orphan.exists()


def test_resume_preserves_valid_completed_artifact(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    initialized_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)
    artifact = paths.raw / "0001-opening.txt"
    artifact.write_text("chapter text", encoding="utf-8")
    state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                raw=StageRecord(
                    status=StageStatus.COMPLETED,
                    canonical_path="raw/0001-opening.txt",
                    sha256=sha256_file(artifact),
                ),
            )
        ]
    )
    atomic_write_yaml(paths.state, state)
    before = artifact.read_bytes()

    result = resume_workspace(books_root, metadata.book_slug)

    assert result.status is OperationStatus.OK
    assert artifact.read_bytes() == before


def test_resume_blocks_missing_completed_artifact(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    initialized_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)
    atomic_write_yaml(
        paths.state,
        BookState(
            chapters=[
                ChapterState(
                    chapter_id=1,
                    raw=StageRecord(
                        status=StageStatus.COMPLETED,
                        canonical_path="raw/0001-opening.txt",
                        sha256="0" * 64,
                    ),
                )
            ]
        ),
    )

    result = resume_workspace(books_root, metadata.book_slug)

    assert result.status is OperationStatus.BLOCKED
    assert "missing" in result.reason


def test_resume_blocks_hash_mismatch(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    initialized_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)
    artifact = paths.raw / "0001-opening.txt"
    artifact.write_text("changed", encoding="utf-8")
    atomic_write_yaml(
        paths.state,
        BookState(
            chapters=[
                ChapterState(
                    chapter_id=1,
                    raw=StageRecord(
                        status=StageStatus.COMPLETED,
                        canonical_path="raw/0001-opening.txt",
                        sha256="0" * 64,
                    ),
                )
            ]
        ),
    )

    result = resume_workspace(books_root, metadata.book_slug)

    assert result.status is OperationStatus.BLOCKED
    assert "hash mismatch" in result.reason


def test_resume_blocks_state_chapter_missing_from_catalog(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    initialized_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)
    atomic_write_yaml(paths.state, BookState(chapters=[ChapterState(chapter_id=2)]))

    result = resume_workspace(books_root, metadata.book_slug)

    assert result.status is OperationStatus.BLOCKED
    assert "absent from catalog" in result.reason


def test_resume_blocks_catalog_chapter_missing_from_state(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    initialized_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)
    atomic_write_yaml(paths.state, BookState())

    result = resume_workspace(books_root, metadata.book_slug)

    assert result.status is OperationStatus.BLOCKED
    assert "absent from state" in result.reason


def test_workspace_yaml_is_validated_on_resume(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    initialized_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)
    paths.state.write_text("not: valid: yaml", encoding="utf-8")

    result = resume_workspace(books_root, metadata.book_slug)

    assert result.status is OperationStatus.BLOCKED
    assert "invalid workspace" in result.reason
    assert load_yaml_model(paths.book, BookMetadata) == metadata


def _setup_crawl_approved_workspace(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
    *,
    raw_text: str,
) -> Path:
    from datetime import UTC, datetime

    from dich_truyen_agent.checkpoints import approve_checkpoint
    from dich_truyen_agent.models import CheckpointType
    from dich_truyen_agent.workspace import (
        initialize_workspace as init_ws,
    )

    init_ws(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)
    raw_file = paths.raw / catalog.chapters[0].raw_filename
    raw_file.write_text(raw_text, encoding="utf-8")

    state = load_yaml_model(paths.state, BookState)
    state.chapters[0].raw = StageRecord(
        status=StageStatus.COMPLETED,
        canonical_path=f"raw/{catalog.chapters[0].raw_filename}",
        sha256=sha256_file(raw_file),
        updated_at=datetime.now(UTC),
    )
    atomic_write_yaml(paths.state, state)
    (paths.reports / "crawl.yaml").write_text("review", encoding="utf-8")
    approve_checkpoint(
        paths.root,
        CheckpointType.CRAWL_APPROVED,
        "reports/crawl.yaml",
        [f"raw/{catalog.chapters[0].raw_filename}"],
    )
    return paths.root


def test_verify_staged_chapter_normalizes_header_and_reports_cjk_bad_lines(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    from dich_truyen_agent.workspace import verify_staged_chapter

    ws = _setup_crawl_approved_workspace(
        books_root, metadata, catalog, style, raw_text="仙人指路"
    )
    paths = workspace_paths(books_root, metadata.book_slug)
    run_staging = paths.root / "reports" / "runs" / "r1" / "staging"
    run_staging.mkdir(parents=True, exist_ok=True)
    staged_txt = run_staging / "chuong-0001-attempt-01-staged.txt"
    staged_txt.write_text(
        "Chương 1: Khởi đầu\n"
        "Dòng 3 có chữ 仙.\n"
        "Dòng 4 bình thường.\n"
        "Dòng 5 có 炼 và 气.\n",
        encoding="utf-8",
    )

    res = verify_staged_chapter(ws, 1, run_id="r1", attempt=1)

    assert staged_txt.read_text(encoding="utf-8") == (
        "# Chương 1: Khởi đầu\n"
        "\n"
        "Dòng 3 có chữ 仙.\n"
        "Dòng 4 bình thường.\n"
        "Dòng 5 có 炼 và 气.\n"
    )
    assert res.status is OperationStatus.ERROR
    assert res.data["ok"] is False
    assert res.data["error_kind"] == "cjk_residue"
    assert res.data["cjk_char_count"] == 3
    assert res.data["length_ratio_ok"] is True
    assert res.data["bad_lines"] == [
        {"line": 3, "text": "Dòng 3 có chữ 仙.", "chars": ["仙"]},
        {"line": 5, "text": "Dòng 5 có 炼 và 气.", "chars": ["炼", "气"]},
    ]


def test_verify_staged_chapter_prioritizes_length_ratio_over_small_cjk_residue(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    from dich_truyen_agent.workspace import verify_staged_chapter

    ws = _setup_crawl_approved_workspace(
        books_root,
        metadata,
        catalog,
        style,
        raw_text="仙人指路炼气入体" * 38,
    )
    paths = workspace_paths(books_root, metadata.book_slug)
    run_staging = paths.root / "reports" / "runs" / "r1" / "staging"
    run_staging.mkdir(parents=True, exist_ok=True)
    staged_txt = run_staging / "chuong-0001-attempt-01-staged.txt"
    staged_txt.write_text(
        "# Chương 1: Khởi đầu\n\nBản dịch quá ngắn sót 仙 và 气.",
        encoding="utf-8",
    )

    res = verify_staged_chapter(ws, 1, run_id="r1", attempt=1)

    assert res.status is OperationStatus.ERROR
    assert res.data["ok"] is False
    assert res.data["error_kind"] == "length_ratio"
    assert res.data["length_ratio_ok"] is False
    assert res.data["cjk_char_count"] == 2
    assert len(res.data["bad_lines"]) == 1


def test_next_translation_work_item_skip_glossary_context(
    books_root: Path,
    metadata: BookMetadata,
    catalog: ChapterCatalog,
    style: TranslationStyle,
) -> None:
    from dich_truyen_agent.workspace import next_translation_work_item

    ws = _setup_crawl_approved_workspace(
        books_root, metadata, catalog, style, raw_text="仙人指路"
    )
    paths = workspace_paths(books_root, metadata.book_slug)

    res = next_translation_work_item(
        ws, run_id="r1", attempt=1, include_glossary_context=False
    )

    assert res.status is OperationStatus.OK
    assert res.data["glossary_context_path"] is None
    assert list(paths.staging.glob("*-glossary-context.yaml")) == []


def test_replacing_balanced_with_legacy_removes_only_one_chapter(tmp_path):
    import yaml
    from dich_truyen_agent.hybrid_warnings import (
        QUALITY,
        QualityRecord,
        quality_targets,
    )

    assert quality_targets(tmp_path, 1, "0" * 64, None) == []
    path = tmp_path / QUALITY
    path.parent.mkdir()
    for cid in (1, 2):
        record = QualityRecord(
            chapter_id=cid, sha256="0" * 64, revision="balanced-v1", findings=[]
        )
        (target,) = quality_targets(tmp_path, cid, record.sha256, record)
        path.write_bytes(target.content.encode())
    (target,) = quality_targets(tmp_path, 1, "1" * 64, None)
    assert target.before_sha256 == sha256_file(path)
    assert yaml.safe_load(target.content) == {"chapters": {"2": record.model_dump()}}


def test_warning_redirect_rejected(tmp_path, monkeypatch):
    import pytest
    from dich_truyen_agent.hybrid_warnings import QUALITY, quality_targets

    redirected = tmp_path / QUALITY
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == redirected or original(p))
    with pytest.raises(ValueError, match="redirected"):
        quality_targets(tmp_path, 1, "0" * 64, None)
