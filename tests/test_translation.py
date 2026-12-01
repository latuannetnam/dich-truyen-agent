import json
from pathlib import Path
from datetime import UTC, datetime

import pytest
import yaml

from dich_truyen_agent.checkpoints import approve_checkpoint
from dich_truyen_agent.models import (
    BookMetadata,
    BookGlossary,
    BookState,
    ChapterCatalog,
    ChapterCatalogEntry,
    CheckpointType,
    GlossaryConflict,
    GlossaryConflictReport,
    GlossaryContext,
    GlossaryTerm,
    OperationStatus,
    StageRecord,
    StageStatus,
    TranslationStyle,
)
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model, sha256_file
from dich_truyen_agent.workspace import (
    initialize_workspace,
    prepare_translation_context,
    promote_chapter_translation,
    get_next_pending_translation,
    next_translation_work_item,
    verify_staged_chapter,
)


@pytest.fixture
def test_workspace(
    books_root: Path,
    metadata: BookMetadata,
    style: TranslationStyle,
) -> Path:
    # Initialize workspace with 3 sequential chapters
    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=1,
                slug="chuong-0001",
                source_url="http://example.com/1",
                original_title="第1章 仙人指路",
                raw_filename="0001-chuong-0001.txt",
                translation_filename="0001-chuong-0001.txt",
            ),
            ChapterCatalogEntry(
                chapter_id=2,
                slug="chuong-0002",
                source_url="http://example.com/2",
                original_title="第2章 炼气入体",
                raw_filename="0002-chuong-0002.txt",
                translation_filename="0002-chuong-0002.txt",
            ),
            ChapterCatalogEntry(
                chapter_id=3,
                slug="chuong-0003",
                source_url="http://example.com/3",
                original_title="第3章 宗门大比",
                raw_filename="0003-chuong-0003.txt",
                translation_filename="0003-chuong-0003.txt",
            ),
        ]
    )
    initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)

    # Write raw chapter texts
    (paths.raw / "0001-chuong-0001.txt").write_text("仙人指路", encoding="utf-8")
    (paths.raw / "0002-chuong-0002.txt").write_text("炼气入体", encoding="utf-8")
    (paths.raw / "0003-chuong-0003.txt").write_text("宗门大比", encoding="utf-8")

    # Set raw statuses to COMPLETED in state
    state = load_yaml_model(paths.state, BookState)
    for c_state in state.chapters:
        raw_name = f"{c_state.chapter_id:04d}-chuong-{c_state.chapter_id:04d}.txt"
        c_state.raw = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"raw/{raw_name}",
            sha256=sha256_file(paths.raw / raw_name),
            updated_at=datetime.now(UTC),
        )
    atomic_write_yaml(paths.state, state)

    return paths.root


def test_prepare_context_blocks_without_crawl_approved(test_workspace: Path) -> None:
    # Fails because gate is not approved yet
    result = prepare_translation_context(test_workspace, 1)
    assert result.status is OperationStatus.BLOCKED
    assert "missing crawl-approved" in result.reason


def test_prepare_context_blocks_with_invalid_chapter(test_workspace: Path) -> None:
    # Approve crawl checkpoint
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    report = paths.reports / "crawl.yaml"
    report.write_text("review", encoding="utf-8")
    approve_checkpoint(
        test_workspace,
        CheckpointType.CRAWL_APPROVED,
        "reports/crawl.yaml",
        ["raw/0001-chuong-0001.txt"],
    )

    result = prepare_translation_context(test_workspace, 999)
    assert result.status is OperationStatus.ERROR
    assert "not found in catalog" in result.reason


def test_prepare_context_resolves_fallback_on_first_chapter(
    test_workspace: Path,
) -> None:
    # Approve crawl checkpoint
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    report = paths.reports / "crawl.yaml"
    report.write_text("review", encoding="utf-8")
    approve_checkpoint(
        test_workspace,
        CheckpointType.CRAWL_APPROVED,
        "reports/crawl.yaml",
        ["raw/0001-chuong-0001.txt"],
    )

    result = prepare_translation_context(test_workspace, 1)
    assert result.status is OperationStatus.OK

    payload = json.loads(result.reason)
    assert payload["chapter_id"] == 1
    assert payload["title_cn"] == "第1章 仙人指路"
    assert payload["prev_translation_path"] is None
    assert payload["is_fallback"] is True
    assert "no predecessor" in payload["fallback_reason"]


def test_prepare_context_writes_relevant_glossary_context(test_workspace: Path) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    report = paths.reports / "crawl.yaml"
    report.write_text("review", encoding="utf-8")
    approve_checkpoint(
        test_workspace,
        CheckpointType.CRAWL_APPROVED,
        "reports/crawl.yaml",
        ["raw/0001-chuong-0001.txt"],
    )

    atomic_write_yaml(
        paths.glossary,
        BookGlossary(
            terms={
                "仙人": GlossaryTerm(
                    translation="Tiên Nhân",
                    category="character",
                    source="manual",
                    is_canonical=True,
                ),
                "炼气": GlossaryTerm(
                    translation="Luyện Khí",
                    category="cultivation",
                    source="manual",
                    is_canonical=True,
                ),
            }
        ),
    )
    atomic_write_yaml(
        paths.glossary_conflicts,
        GlossaryConflictReport(
            conflicts=[
                GlossaryConflict(
                    term="仙人",
                    existing_translation="Tiên Nhân",
                    existing_source="manual",
                    proposed_translation="Tiên Ông",
                    proposed_source="chapter_2_proposal",
                    chapter_id=2,
                )
            ]
        ),
    )

    result = prepare_translation_context(test_workspace, 1)

    assert result.status is OperationStatus.OK
    payload = json.loads(result.reason)
    context_path = Path(payload["glossary_context_path"])
    assert context_path == paths.staging / "chuong-0001-glossary-context.yaml"
    context = load_yaml_model(context_path, GlossaryContext)
    assert context.chapter_id == 1
    assert set(context.terms) == {"仙人"}
    assert context.terms["仙人"].translation == "Tiên Nhân"
    assert context.terms["仙人"].rejected_aliases == ["Tiên Ông"]


def test_prepare_context_out_of_order_blocks(test_workspace: Path) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    report = paths.reports / "crawl.yaml"
    report.write_text("review", encoding="utf-8")
    approve_checkpoint(
        test_workspace,
        CheckpointType.CRAWL_APPROVED,
        "reports/crawl.yaml",
        ["raw/0001-chuong-0001.txt", "raw/0002-chuong-0002.txt"],
    )

    # Trying to translate Chapter 2 before Chapter 1 is completed
    result = prepare_translation_context(test_workspace, 2)
    assert result.status is OperationStatus.BLOCKED
    assert "preceding chapter 1 translation is not completed" in result.reason


def test_promote_chapter_validation_and_success(test_workspace: Path) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    staged_txt = paths.staging / "chuong-0001-staged.txt"
    staged_yaml = paths.staging / "chuong-0001-proposals.yaml"

    # 1. Blocks if staged file not found
    result = promote_chapter_translation(test_workspace, 1)
    assert result.status is OperationStatus.ERROR
    assert "staged translation file not found" in result.reason

    # Write staged translation
    staged_txt.write_text(
        "Chương 1: Tiên Nhân Chỉ Lộ\nHắn nhẹ nhàng bước lên...", encoding="utf-8"
    )

    # Write staged proposals (invalid YAML)
    staged_yaml.write_text("invalid: - proposals: : yaml", encoding="utf-8")
    result = promote_chapter_translation(test_workspace, 1)
    assert result.status is OperationStatus.ERROR
    assert "invalid staged proposals YAML syntax" in result.reason

    # Write valid proposals
    proposals = {
        "修炼": {"translation": "tu luyện", "category": "other", "note": "cultivate"}
    }
    staged_yaml.write_text(yaml.safe_dump(proposals), encoding="utf-8")

    # Promote successfully
    result = promote_chapter_translation(test_workspace, 1)
    assert result.status is OperationStatus.OK
    assert "promoted successfully" in result.reason

    # Check outputs exist and are promoted
    promoted_file = paths.translations / "0001-chuong-0001.txt"
    assert promoted_file.is_file()
    assert promoted_file.read_text(encoding="utf-8") == (
        "# Chương 1: Tiên Nhân Chỉ Lộ\n\nHắn nhẹ nhàng bước lên…"
    )

    # State is updated
    state = load_yaml_model(paths.state, BookState)
    ch1_state = next(c for c in state.chapters if c.chapter_id == 1)
    assert ch1_state.translation.status is StageStatus.COMPLETED
    assert ch1_state.translation.canonical_path == "translations/0001-chuong-0001.txt"
    assert ch1_state.translation.sha256 == sha256_file(promoted_file)

    # Glossary proposals merged
    glossary = load_yaml_model(paths.glossary, BookGlossary)
    assert "修炼" in glossary.terms
    assert glossary.terms["修炼"].translation == "tu luyện"
    assert glossary.terms["修炼"].source == "chapter_1_proposal"

    # Staging cleaned
    assert not staged_txt.exists()
    assert not staged_yaml.exists()


def test_promote_chapter_blocks_conflicting_glossary_proposal(
    test_workspace: Path,
) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    staged_txt = paths.staging / "chuong-0001-staged.txt"
    staged_yaml = paths.staging / "chuong-0001-proposals.yaml"

    atomic_write_yaml(
        paths.glossary,
        BookGlossary(
            terms={
                "修炼": GlossaryTerm(
                    translation="tu luyện",
                    category="cultivation",
                    source="manual",
                    is_canonical=True,
                )
            }
        ),
    )
    staged_txt.write_text("# Chương 1\n\nHắn bắt đầu tu hành.", encoding="utf-8")
    staged_yaml.write_text(
        yaml.safe_dump(
            {"修炼": {"translation": "tu hành", "category": "cultivation"}},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    result = promote_chapter_translation(test_workspace, 1)

    assert result.status is OperationStatus.BLOCKED
    assert "glossary consistency blocked" in result.reason
    assert not (paths.translations / "0001-chuong-0001.txt").exists()
    assert staged_txt.exists()
    assert staged_yaml.exists()
    state = load_yaml_model(paths.state, BookState)
    ch1_state = next(c for c in state.chapters if c.chapter_id == 1)
    assert ch1_state.translation.status is StageStatus.PENDING
    assert not paths.glossary_conflicts.exists()
    assert result.data["error_kind"] == "glossary_proposal_conflict"
    assert len(result.data["proposal_conflicts"]) == 1
    assert result.data["proposal_conflicts"][0]["term"] == "修炼"
    assert result.data["proposal_conflicts"][0]["proposed_translation"] == "tu hành"


def test_promote_chapter_blocks_rejected_alias_in_staged_text(
    test_workspace: Path,
) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    staged_txt = paths.staging / "chuong-0001-staged.txt"

    atomic_write_yaml(
        paths.glossary,
        BookGlossary(
            terms={
                "仙人": GlossaryTerm(
                    translation="Tiên Nhân",
                    category="character",
                    source="manual",
                    is_canonical=True,
                )
            }
        ),
    )
    atomic_write_yaml(
        paths.glossary_conflicts,
        GlossaryConflictReport(
            conflicts=[
                GlossaryConflict(
                    term="仙人",
                    existing_translation="Tiên Nhân",
                    existing_source="manual",
                    proposed_translation="Tiên Ông",
                    proposed_source="chapter_2_proposal",
                    chapter_id=2,
                )
            ]
        ),
    )
    staged_txt.write_text("# Chương 1\n\nTiên Ông chỉ đường cho hắn.", encoding="utf-8")

    result = promote_chapter_translation(test_workspace, 1)

    assert result.status is OperationStatus.BLOCKED
    assert "rejected glossary alias" in result.reason
    assert not (paths.translations / "0001-chuong-0001.txt").exists()
    assert staged_txt.exists()
    state = load_yaml_model(paths.state, BookState)
    ch1_state = next(c for c in state.chapters if c.chapter_id == 1)
    assert ch1_state.translation.status is StageStatus.PENDING


def test_get_next_pending_translation(test_workspace: Path) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)

    # Approve crawl checkpoint
    report = paths.reports / "crawl.yaml"
    report.write_text("review", encoding="utf-8")
    approve_checkpoint(
        test_workspace,
        CheckpointType.CRAWL_APPROVED,
        "reports/crawl.yaml",
        [
            "raw/0001-chuong-0001.txt",
            "raw/0002-chuong-0002.txt",
            "raw/0003-chuong-0003.txt",
        ],
    )

    # Initially next pending is Chapter 1
    result = get_next_pending_translation(test_workspace)
    assert result.status is OperationStatus.OK
    payload = json.loads(result.reason)
    assert payload["chapter_id"] == 1

    # Staging and promoting Chapter 1
    (paths.staging / "chuong-0001-staged.txt").write_text(
        "Chương 1: Tiên Nhân Chỉ Lộ\nNội dung chương 1...", encoding="utf-8"
    )
    promote_chapter_translation(test_workspace, 1)

    # Next pending is Chapter 2
    result = get_next_pending_translation(test_workspace)
    assert result.status is OperationStatus.OK
    payload = json.loads(result.reason)
    assert payload["chapter_id"] == 2

    # Simulating gap (Chapter 3 is completed but Chapter 2 is pending)
    # This shouldn't happen under normal sequential orchestration, but we verify gap detection blocks
    state = load_yaml_model(paths.state, BookState)
    ch3_state = next(c for c in state.chapters if c.chapter_id == 3)
    ch3_state.translation = StageRecord(
        status=StageStatus.COMPLETED,
        canonical_path="translations/0003-chuong-0003.txt",
        sha256="0" * 64,
        updated_at=datetime.now(UTC),
    )
    # Write a dummy file to satisfy validation if inspect runs
    (paths.translations / "0003-chuong-0003.txt").write_text(
        "Chương 3: Tông Môn Đại Tỷ\n...", encoding="utf-8"
    )
    ch3_state.translation.sha256 = sha256_file(
        paths.translations / "0003-chuong-0003.txt"
    )
    atomic_write_yaml(paths.state, state)

    # Next pending is Chapter 2, but progress check fails on Chapter 2 due to ordering constraint block
    result = get_next_pending_translation(test_workspace)
    # Since Chapter 2 is pending but Chapter 3 is completed, wait, does that block?
    # Yes, get_next_pending_translation checks from catalog order:
    # First pending is Chapter 2.
    # Check prior chapters: Chapter 1 is completed.
    # Is it blocked? No, because all chapters BEFORE 2 are completed!
    # But if we query next pending when Chapter 3 is pending but Chapter 2 is not completed, and we try to translate Chapter 3:
    # Yes! If we query get_next_pending_translation, it returns Chapter 2 is pending.
    # What if Chapter 2 is PENDING, but Chapter 3 was completed?
    # get_next_pending_translation(test_workspace) will return Chapter 2 (payload), which is correct.
    # Let's verify out-of-order check: if we try to translate Chapter 3:
    result = prepare_translation_context(test_workspace, 3)
    assert result.status is OperationStatus.BLOCKED
    assert "preceding chapter 2 translation is not completed" in result.reason


def test_next_translation_work_item_returns_compact_pending_payload(
    test_workspace: Path,
) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    report = paths.reports / "crawl.yaml"
    report.write_text("review", encoding="utf-8")
    approve_checkpoint(
        test_workspace,
        CheckpointType.CRAWL_APPROVED,
        "reports/crawl.yaml",
        ["raw/0001-chuong-0001.txt"],
    )

    result = next_translation_work_item(test_workspace)

    assert result.status is OperationStatus.OK
    payload = result.data
    assert payload["state"] == "pending"
    assert payload["chapter_id"] == 1
    assert payload["progress_completed"] == 0
    assert payload["progress_total"] == 3
    assert payload["raw_path"] == str((paths.raw / "0001-chuong-0001.txt").resolve())
    assert payload["style_path"] == str(paths.style.resolve())
    assert payload["glossary_context_path"] == str(
        (paths.staging / "chuong-0001-glossary-context.yaml").resolve()
    )
    assert payload["staged_txt"] == str(
        (paths.staging / "chuong-0001-staged.txt").resolve()
    )
    assert payload["staged_yaml"] == str(
        (paths.staging / "chuong-0001-proposals.yaml").resolve()
    )
    assert payload["staged_txt_exists"] is False
    assert "raw_text" not in payload
    assert "chapter_body" not in payload


def test_next_translation_work_item_reports_completed_state(
    test_workspace: Path,
) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    report = paths.reports / "crawl.yaml"
    report.write_text("review", encoding="utf-8")
    approve_checkpoint(
        test_workspace, CheckpointType.CRAWL_APPROVED, "reports/crawl.yaml", []
    )

    for chapter_id in (1, 2, 3):
        staged_txt = paths.staging / f"chuong-{chapter_id:04d}-staged.txt"
        staged_txt.write_text(
            f"# Chương {chapter_id}\n\nNội dung chương {chapter_id}.", encoding="utf-8"
        )
        assert (
            promote_chapter_translation(test_workspace, chapter_id).status
            is OperationStatus.OK
        )

    result = next_translation_work_item(test_workspace)

    assert result.status is OperationStatus.OK
    assert result.data == {
        "state": "completed",
        "progress_completed": 3,
        "progress_total": 3,
        "next_chapter_id": None,
        "message": "all chapter translations completed",
    }


def test_next_translation_work_item_blocks_completed_future_gap(
    test_workspace: Path,
) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    report = paths.reports / "crawl.yaml"
    report.write_text("review", encoding="utf-8")
    approve_checkpoint(
        test_workspace, CheckpointType.CRAWL_APPROVED, "reports/crawl.yaml", []
    )

    state = load_yaml_model(paths.state, BookState)
    ch3_state = next(c for c in state.chapters if c.chapter_id == 3)
    promoted = paths.translations / "0003-chuong-0003.txt"
    promoted.write_text("# Chương 3\n\nNội dung chương 3.", encoding="utf-8")
    ch3_state.translation = StageRecord(
        status=StageStatus.COMPLETED,
        canonical_path="translations/0003-chuong-0003.txt",
        sha256=sha256_file(promoted),
        updated_at=datetime.now(UTC),
    )
    atomic_write_yaml(paths.state, state)

    result = next_translation_work_item(test_workspace)

    assert result.status is OperationStatus.BLOCKED
    assert result.data["state"] == "blocked"
    assert result.data["chapter_id"] == 1
    assert result.data["completed_after_pending"] == [3]


def test_verify_staged_chapter_is_structural_only(test_workspace: Path) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    staged_txt = paths.staging / "chuong-0001-staged.txt"
    staged_txt.write_text(
        "# Chương 1 Tiên Nhân Chỉ Lộ\n\nTiên Ông chỉ đường.", encoding="utf-8"
    )

    result = verify_staged_chapter(test_workspace, 1)

    assert result.status is OperationStatus.OK
    assert result.data["ok"] is True
    assert result.data["first_line"] == "# Chương 1 Tiên Nhân Chỉ Lộ"


@pytest.mark.parametrize(
    ("contents", "reason_fragment"),
    [
        ("", "missing or empty"),
        ("# Chương 2\n\nSai số chương.", "must start with '# Chương 1'"),
        ("Chương 10\n\nSai số chương.", "must start with '# Chương 1'"),
        ("# Chương 1", "line 2 must be blank"),
    ],
)
def test_verify_staged_chapter_rejects_missing_or_malformed_output(
    test_workspace: Path,
    contents: str,
    reason_fragment: str,
) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    staged_txt = paths.staging / "chuong-0001-staged.txt"
    if contents:
        staged_txt.write_text(contents, encoding="utf-8")

    result = verify_staged_chapter(test_workspace, 1)

    assert result.status is OperationStatus.ERROR
    assert result.data["ok"] is False
    assert reason_fragment in result.data["reason"]


def test_next_translation_work_item_large_catalog_stays_compact(
    books_root: Path,
    metadata: BookMetadata,
    style: TranslationStyle,
) -> None:
    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=chapter_id,
                slug=f"chuong-{chapter_id:04d}",
                source_url=f"http://example.com/{chapter_id}",
                original_title=f"第{chapter_id}章 标题",
                raw_filename=f"{chapter_id:04d}-chuong-{chapter_id:04d}.txt",
                translation_filename=f"{chapter_id:04d}-chuong-{chapter_id:04d}.txt",
            )
            for chapter_id in range(1, 1002)
        ]
    )
    initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)
    raw_path = paths.raw / "0001-chuong-0001.txt"
    raw_path.write_text("第一章正文", encoding="utf-8")
    state = load_yaml_model(paths.state, BookState)
    first = next(c for c in state.chapters if c.chapter_id == 1)
    first.raw = StageRecord(
        status=StageStatus.COMPLETED,
        canonical_path="raw/0001-chuong-0001.txt",
        sha256=sha256_file(raw_path),
        updated_at=datetime.now(UTC),
    )
    atomic_write_yaml(paths.state, state)
    (paths.reports / "crawl.yaml").write_text("review", encoding="utf-8")
    approve_checkpoint(
        paths.root, CheckpointType.CRAWL_APPROVED, "reports/crawl.yaml", []
    )

    result = next_translation_work_item(paths.root)
    serialized = json.dumps(result.data, ensure_ascii=False)

    assert result.status is OperationStatus.OK
    assert result.data["state"] == "pending"
    assert result.data["progress_total"] == 1001
    assert "chapters" not in result.data
    assert "第一章正文" not in serialized
    assert len(serialized) < 2500


def test_prepare_context_writes_bounded_prev_tail_for_chapter_two(
    test_workspace: Path,
) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    report = paths.reports / "crawl.yaml"
    report.write_text("review", encoding="utf-8")
    approve_checkpoint(
        test_workspace,
        CheckpointType.CRAWL_APPROVED,
        "reports/crawl.yaml",
        ["raw/0001-chuong-0001.txt", "raw/0002-chuong-0002.txt"],
    )

    body_lines = [f"Dòng nội dung thứ {i:03d}: " + ("a" * 80) for i in range(55)]
    ch1_text = "# Chương 1 Tiên Nhân Chỉ Lộ\n\n" + "\n".join(body_lines) + "\n"
    assert len(ch1_text) > 5000

    staged_ch1 = paths.staging / "chuong-0001-staged.txt"
    staged_ch1.write_text(ch1_text, encoding="utf-8")
    assert promote_chapter_translation(test_workspace, 1).status is OperationStatus.OK

    result = prepare_translation_context(test_workspace, 2)
    assert result.status is OperationStatus.OK
    payload = json.loads(result.reason)
    assert "prev_tail_path" in payload
    assert payload["prev_tail_path"] is not None
    tail_path = Path(payload["prev_tail_path"])
    assert tail_path.is_file()
    assert tail_path.name == "chuong-0002-prev-tail.txt"

    tail_text = tail_path.read_text(encoding="utf-8")
    tail_lines = tail_text.splitlines()
    assert tail_lines[0].startswith("# Chương 1")
    assert tail_lines[1] == ""
    trailing_body = "\n".join(tail_lines[2:])
    assert len(trailing_body) <= 1800
    assert trailing_body.endswith(body_lines[-1])
    for line in tail_lines[2:]:
        assert line in body_lines


def test_verify_staged_chapter_rejects_chinese_ideograph_and_abnormal_cjk_ratio(
    test_workspace: Path,
) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    raw_path = paths.raw / "0001-chuong-0001.txt"
    raw_text = "仙人指路炼气入体" * 38  # 304 CJK chars (>= 200)
    raw_path.write_text(raw_text, encoding="utf-8")

    run_staging = paths.root / "reports" / "runs" / "r1" / "staging"
    run_staging.mkdir(parents=True, exist_ok=True)
    staged_txt = run_staging / "chuong-0001-attempt-01-staged.txt"

    # 1. Contains Chinese ideograph '仙'
    staged_txt.write_text(
        "# Chương 1 Tiên Nhân Chỉ Lộ\n\n"
        + ("Đây là đoạn văn bản tiếng Việt chứa chữ 仙. " * 25),
        encoding="utf-8",
    )
    res_cjk = verify_staged_chapter(test_workspace, 1, run_id="r1", attempt=1)
    assert res_cjk.status is OperationStatus.ERROR
    assert "Chinese ideograph" in res_cjk.reason

    # 2. Abnormal length ratio (< 1.5x of ~304 raw chars)
    staged_txt.write_text(
        "# Chương 1 Tiên Nhân Chỉ Lộ\n\nĐoạn dịch quá ngắn so với bản gốc.",
        encoding="utf-8",
    )
    res_ratio = verify_staged_chapter(test_workspace, 1, run_id="r1", attempt=1)
    assert res_ratio.status is OperationStatus.ERROR
    assert "length ratio" in res_ratio.reason


def test_promote_normalizes_cjk_punctuation_and_respects_snapshot_interval(
    test_workspace: Path,
) -> None:
    from dich_truyen_agent.text_norm import normalize_cjk_punctuation

    assert callable(normalize_cjk_punctuation)

    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    report = paths.reports / "crawl.yaml"
    report.write_text("review", encoding="utf-8")
    approve_checkpoint(
        test_workspace,
        CheckpointType.CRAWL_APPROVED,
        "reports/crawl.yaml",
        ["raw/0001-chuong-0001.txt", "raw/0002-chuong-0002.txt"],
    )

    # Promote chapter 1 first
    staged_ch1 = paths.staging / "chuong-0001-staged.txt"
    staged_ch1.write_text(
        "# Chương 1 Tiên Nhân\n\nNội dung chương một.", encoding="utf-8"
    )
    assert promote_chapter_translation(test_workspace, 1).status is OperationStatus.OK

    # Prepare context for chapter 2 so glossary-context and prev-tail exist in staging
    ctx_res = prepare_translation_context(test_workspace, 2)
    assert ctx_res.status is OperationStatus.OK
    glossary_ctx_file = paths.staging / "chuong-0002-glossary-context.yaml"
    prev_tail_file = paths.staging / "chuong-0002-prev-tail.txt"
    assert glossary_ctx_file.is_file()
    assert prev_tail_file.is_file()

    run_staging = paths.root / "reports" / "runs" / "r1" / "staging"
    run_staging.mkdir(parents=True, exist_ok=True)
    staged_txt = run_staging / "chuong-0002-attempt-01-staged.txt"
    staged_yaml = run_staging / "chuong-0002-attempt-01-proposals.yaml"
    prior_attempt_txt = run_staging / "chuong-0002-attempt-01-extra.txt"

    staged_txt.write_text(
        "# Chương 2 Luyện Khí\n\n「Xin chào，sư huynh！」『Thật sao？』",
        encoding="utf-8",
    )
    staged_yaml.write_text(
        yaml.safe_dump(
            {"炼气": {"translation": "Luyện Khí", "category": "cultivation"}}
        ),
        encoding="utf-8",
    )
    prior_attempt_txt.write_text("stale attempt artifact", encoding="utf-8")

    prom_res = promote_chapter_translation(
        test_workspace,
        2,
        run_id="r1",
        attempt=1,
        snapshot_interval=50,
    )
    assert prom_res.status is OperationStatus.OK

    promoted_file = paths.translations / "0002-chuong-0002.txt"
    promoted_text = promoted_file.read_text(encoding="utf-8")
    assert "“Xin chào, sư huynh!”‘Thật sao?’" in promoted_text
    assert "「" not in promoted_text
    assert "，" not in promoted_text

    state = load_yaml_model(paths.state, BookState)
    ch2_state = next(c for c in state.chapters if c.chapter_id == 2)
    assert ch2_state.translation.sha256 == sha256_file(promoted_file)

    assert not (paths.glossary_snapshots / "chapter-0002.yaml").exists()
    assert not glossary_ctx_file.exists()
    assert not prev_tail_file.exists()
    assert not staged_txt.exists()
    assert not staged_yaml.exists()
    assert not prior_attempt_txt.exists()


def test_normalize_cjk_punctuation_preserves_numbers_urls_and_quotes() -> None:
    from dich_truyen_agent.text_norm import normalize_cjk_punctuation

    assert (
        normalize_cjk_punctuation(
            "Lúc 10:30, tỉ lệ 1.5 và 100.000 người, 『Xin chào！』"
        )
        == "Lúc 10:30, tỉ lệ 1.5 và 100.000 người, ‘Xin chào!’"
    )
    assert normalize_cjk_punctuation("https://example.com") == "https://example.com"
    assert (
        normalize_cjk_punctuation("Tham khảo https://example.com/chuong-1?a=1.5 nhé.")
        == "Tham khảo https://example.com/chuong-1?a=1.5 nhé."
    )
    assert (
        normalize_cjk_punctuation("Link：https://example.com/a.html")
        == "Link: https://example.com/a.html"
    )
    assert (
        normalize_cjk_punctuation("Ngươi làm sao vậy？Hắn hỏi.")
        == "Ngươi làm sao vậy? Hắn hỏi."
    )
    assert normalize_cjk_punctuation("1,000 đồng") == "1,000 đồng"
    assert (
        normalize_cjk_punctuation("Tỉ lệ là 1.5.Hắn bước đi.")
        == "Tỉ lệ là 1.5. Hắn bước đi."
    )
    assert (
        normalize_cjk_punctuation("『Ngươi làm sao vậy？』") == "‘Ngươi làm sao vậy?’"
    )
    assert (
        normalize_cjk_punctuation("Hắn nói；nàng gật đầu.") == "Hắn nói; nàng gật đầu."
    )
    assert (
        normalize_cjk_punctuation(
            "Công pháp 《Âm Cốt Quyết》 và 〈Hồn Dẫn〉 【Phụ lục】〖Ghi chú〗〔Tác giả〕～\u3000hết."
        )
        == "Công pháp “Âm Cốt Quyết” và ‘Hồn Dẫn’ [Phụ lục][Ghi chú](Tác giả)~ hết."
    )
    from dich_truyen_agent.qa import CJK_REGEX

    assert (
        CJK_REGEX.findall(
            normalize_cjk_punctuation(
                "《Tiên Công Khai Vật》〈A〉【B】〖C〗〔D〕～\u3000"
            )
        )
        == []
    )


def test_promote_chapter_persists_and_backfills_pronouns(
    test_workspace: Path,
) -> None:
    from dich_truyen_agent.glossary import build_chapter_glossary_context

    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    (paths.raw / "0001-chuong-0001.txt").write_text(
        "李天命 và 李炎枫", encoding="utf-8"
    )
    (paths.raw / "0002-chuong-0002.txt").write_text(
        "李炎枫 nhìn 李天命", encoding="utf-8"
    )

    staged_txt_1 = paths.staging / "chuong-0001-staged.txt"
    staged_yaml_1 = paths.staging / "chuong-0001-proposals.yaml"
    staged_txt_1.write_text("# Chương 1: Khởi đầu\n\nHắn mở mắt.", encoding="utf-8")
    staged_yaml_1.write_text(
        "李天命:\n"
        "  translation: Lý Thiên Mệnh\n"
        "  category: character\n"
        "  pronoun: hắn\n"
        "  address: 'với Lý Viêm Phong: con - phụ thân'\n"
        "李炎枫:\n"
        "  translation: Lý Viêm Phong\n"
        "  category: character\n"
        "  note: Thành chủ\n",
        encoding="utf-8",
    )
    res1 = promote_chapter_translation(test_workspace, 1)
    assert res1.status is OperationStatus.OK

    # Ch.2 backfills Lý Viêm Phong's pronouns without overwriting note
    staged_txt_2 = paths.staging / "chuong-0002-staged.txt"
    staged_yaml_2 = paths.staging / "chuong-0002-proposals.yaml"
    staged_txt_2.write_text("# Chương 2: Phụ tử\n\nÔng ta nhìn con.", encoding="utf-8")
    staged_yaml_2.write_text(
        "李炎枫:\n"
        "  translation: Lý Viêm Phong\n"
        "  category: character\n"
        "  narrator_pronoun: ông ta\n"
        "  dialogue_pronouns: 'với Lý Thiên Mệnh: ta - con/nghịch tử'\n",
        encoding="utf-8",
    )
    res2 = promote_chapter_translation(test_workspace, 2)
    assert res2.status is OperationStatus.OK

    ctx = build_chapter_glossary_context(test_workspace, 2, "李炎枫 và 李天命")
    assert ctx.terms["李天命"].narrator_pronoun == "hắn"
    assert ctx.terms["李天命"].dialogue_pronouns == "với Lý Viêm Phong: con - phụ thân"
    assert ctx.terms["李炎枫"].narrator_pronoun == "ông ta"
    assert (
        ctx.terms["李炎枫"].dialogue_pronouns == "với Lý Thiên Mệnh: ta - con/nghịch tử"
    )
    assert ctx.terms["李炎枫"].note == "Thành chủ"


def test_promote_chapter_cleans_session_and_delta_glossary_artifacts(
    test_workspace: Path,
) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    staged_txt = paths.staging / "chuong-0001-staged.txt"
    staged_txt.write_text("# Chương 1: Khởi đầu\n\nHắn mở mắt.", encoding="utf-8")
    sess_file = paths.staging / "chuong-0001-session-glossary-context.yaml"
    delta_file = paths.staging / "chuong-0001-delta-glossary-context.yaml"
    sess_file.write_text(
        "schema_version: 1\nchapter_id: 1\nterms: {}\n", encoding="utf-8"
    )
    delta_file.write_text(
        "schema_version: 1\nchapter_id: 1\nterms: {}\n", encoding="utf-8"
    )

    res = promote_chapter_translation(test_workspace, 1)
    assert res.status is OperationStatus.OK
    assert not sess_file.exists()
    assert not delta_file.exists()


def test_normalize_cjk_punctuation_polishes_typography_and_trailing_dividers() -> None:
    from dich_truyen_agent.text_norm import normalize_cjk_punctuation

    src = (
        "# Chương 1: Khởi Đầu...\n"
        "\n"
        "Hắn nói: \"Đi thôi... Đừng nhìn nữa!\" Nàng đáp: 'Vâng……'\n"
        "Chiến mã O'Connor phi qua bản H'Mông, lời lẻ \"không đóng.\n"
        "https://example.com/a...b?q='x'\n"
        "---\n"
        "Ở giữa vẫn giữ phân cảnh.\n"
        "……\n"
        "---\n"
    )
    norm = normalize_cjk_punctuation(src)
    lines = norm.splitlines()
    assert lines[0] == "# Chương 1: Khởi Đầu..."
    assert lines[2] == "Hắn nói: “Đi thôi… Đừng nhìn nữa!” Nàng đáp: ‘Vâng…’"
    assert lines[3] == "Chiến mã O'Connor phi qua bản H'Mông, lời lẻ \"không đóng."
    assert lines[4] == "https://example.com/a...b?q='x'"
    assert lines[5] == "---"  # internal divider preserved
    assert lines[-1] == "Ở giữa vẫn giữ phân cảnh."  # orphan trailing dividers removed
    assert normalize_cjk_punctuation(norm) == norm


def test_normalize_cjk_punctuation_apostrophes_spacing_dividers_and_idempotency() -> (
    None
):
    from dich_truyen_agent.text_norm import normalize_cjk_punctuation

    samples = [
        "don't",
        "O'Brien và rock'n'roll, isn't it? Yes, n't.",
        "He said 'don't move'",
        "He said 'don't",
        'Hắn nói:"Đi thôi...Đừng dừng."',
        'Hắn nói: "Đi thôi... Đừng dừng."',
        "Nàng đáp:'Vâng……' rồi đi.",
        "Xem 'link': https://example.com/a...b?q='x' hoặc 'https://example.com.'",
        (
            "# Chương 2: Thử Nghiệm\n"
            "\n"
            "Đoạn một.\n"
            "* * *\n"
            "Đoạn hai vẫn còn.\n"
            "\n"
            "***\n"
            "===\n"
            "———\n"
            "* * *\n"
            "\n"
        ),
    ]

    assert normalize_cjk_punctuation(samples[0]) == "don't"
    assert normalize_cjk_punctuation(samples[1]) == samples[1]
    assert normalize_cjk_punctuation(samples[2]) == "He said ‘don't move’"
    assert normalize_cjk_punctuation(samples[3]) == "He said 'don't"
    assert normalize_cjk_punctuation(samples[4]) == "Hắn nói: “Đi thôi… Đừng dừng.”"
    assert normalize_cjk_punctuation(samples[5]) == "Hắn nói: “Đi thôi… Đừng dừng.”"
    assert normalize_cjk_punctuation(samples[6]) == "Nàng đáp: ‘Vâng…’ rồi đi."
    assert (
        normalize_cjk_punctuation(samples[7])
        == "Xem ‘link’: https://example.com/a...b?q='x' hoặc ‘https://example.com.’"
    )
    cleaned_body = normalize_cjk_punctuation(samples[8])
    assert cleaned_body == (
        "# Chương 2: Thử Nghiệm\n\nĐoạn một.\n* * *\nĐoạn hai vẫn còn.\n"
    )

    for sample in samples:
        once = normalize_cjk_punctuation(sample)
        twice = normalize_cjk_punctuation(once)
        assert twice == once


def test_normalize_staged_chapter_header_fixes_safe_variants() -> None:
    from dich_truyen_agent.text_norm import normalize_staged_chapter_header

    raw = "\ufeff\n\n#Chương 985: Tiêu đề\nNội dung đoạn một.\n"
    assert (
        normalize_staged_chapter_header(raw, 985)
        == "# Chương 985: Tiêu đề\n\nNội dung đoạn một.\n"
    )

    assert (
        normalize_staged_chapter_header("**Chương 985: Kiếm Khí**", 985)
        == "# Chương 985: Kiếm Khí"
    )
    assert (
        normalize_staged_chapter_header("__# Chương 985: Kiếm Khí__\nNội dung.", 985)
        == "# Chương 985: Kiếm Khí\n\nNội dung."
    )
    assert (
        normalize_staged_chapter_header("# **Chuong 985: Tieu de**\n\nBody.", 985)
        == "# Chuong 985: Tieu de\n\nBody."
    )


def test_normalize_staged_chapter_header_leaves_mismatched_chapter_id_untouched() -> (
    None
):
    from dich_truyen_agent.text_norm import normalize_staged_chapter_header

    wrong_id = "# Chương 984: Sai\n\nNội dung.\n"
    digit_prefix_collision = "Chương 9850: Sai\n\nNội dung.\n"
    digit_prefix_no_blank = "# Chương 9850: Sai\nNội dung."
    no_chapter_label = "Tiêu đề tự do\nNội dung."

    assert normalize_staged_chapter_header(wrong_id, 985) == wrong_id
    assert (
        normalize_staged_chapter_header(digit_prefix_collision, 985)
        == digit_prefix_collision
    )
    assert (
        normalize_staged_chapter_header(digit_prefix_no_blank, 985)
        == digit_prefix_no_blank
    )
    assert normalize_staged_chapter_header(no_chapter_label, 985) == no_chapter_label
