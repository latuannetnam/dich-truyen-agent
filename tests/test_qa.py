from pathlib import Path
import pytest

from dich_truyen_agent.models import (
    BookMetadata,
    BookGlossary,
    BookState,
    ChapterCatalog,
    ChapterCatalogEntry,
    ChapterState,
    CheckpointType,
    GlossaryConflict,
    GlossaryConflictReport,
    GlossaryTerm,
    OperationStatus,
    QAFindingType,
    StageStatus,
    TranslationStyle,
)
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.qa import run_qa_check
from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model
from dich_truyen_agent.workspace import initialize_workspace


@pytest.fixture
def qa_workspace(
    books_root: Path,
    metadata: BookMetadata,
    style: TranslationStyle,
) -> Path:
    # Set up a catalog with 2 chapters
    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=1,
                slug="chuong-1",
                source_url="https://example.com/c1",
                original_title="Chuong 1",
                raw_filename="0001-c1.txt",
                translation_filename="0001-c1.txt",
            ),
            ChapterCatalogEntry(
                chapter_id=2,
                slug="chuong-2",
                source_url="https://example.com/c2",
                original_title="Chuong 2",
                raw_filename="0002-c2.txt",
                translation_filename="0002-c2.txt",
            ),
        ]
    )
    initialize_workspace(books_root, metadata, catalog, style)
    paths = workspace_paths(books_root, metadata.book_slug)

    # Initialize book state to make them PENDING initially
    book_state = BookState(
        chapters=[
            ChapterState(chapter_id=1),
            ChapterState(chapter_id=2),
        ]
    )
    atomic_write_yaml(paths.state, book_state)
    return paths.root


def test_qa_blocks_missing_or_incomplete_translations(qa_workspace: Path) -> None:
    # Both chapters are initially pending and missing translation files
    report = run_qa_check(qa_workspace)
    assert not report.summary["passed"]
    assert report.summary["error_count"] > 0

    # Ensure findings identify state issues
    state_findings = [
        f for f in report.findings if f.finding_type == QAFindingType.STRUCTURAL
    ]
    assert len(state_findings) > 0
    assert any(
        "translation state is not completed" in f.message for f in state_findings
    )


def test_qa_validates_clean_translations(qa_workspace: Path) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    # Populate raw and clean translated texts
    (paths.raw / "0001-c1.txt").write_text(
        "Hello Chinese novel world.", encoding="utf-8"
    )
    (paths.raw / "0002-c2.txt").write_text(
        "Another Chinese raw chapter.", encoding="utf-8"
    )

    (paths.translations / "0001-c1.txt").write_text(
        "Thế giới tiểu thuyết.", encoding="utf-8"
    )
    (paths.translations / "0002-c2.txt").write_text(
        "Một chương truyện thô khác.", encoding="utf-8"
    )

    # Update state to completed
    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "dummy1",
                },
            ),
            ChapterState(
                chapter_id=2,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0002-c2.txt",
                    "sha256": "dummy2",
                },
            ),
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    # Run check
    report = run_qa_check(qa_workspace)
    assert report.summary["passed"]
    assert report.summary["error_count"] == 0
    assert report.summary["warning_count"] == 0


def test_qa_detects_empty_files_and_out_of_order_gaps(qa_workspace: Path) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    # Create empty translated file for Chapter 1
    (paths.raw / "0001-c1.txt").write_text("Raw", encoding="utf-8")
    (paths.translations / "0001-c1.txt").write_text("   \n  ", encoding="utf-8")

    # Leave Chapter 2 completely missing
    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "dummy1",
                },
            ),
            ChapterState(chapter_id=2),
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    report = run_qa_check(qa_workspace)
    assert not report.summary["passed"]
    assert any("Translated file is empty" in f.message for f in report.findings)


def test_qa_detects_gap_in_catalog(qa_workspace: Path) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    # Catalog missing Chapter 2 (contains 1 and 3)
    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=1,
                slug="chuong-1",
                source_url="https://example.com/c1",
                original_title="Chuong 1",
                raw_filename="0001-c1.txt",
                translation_filename="0001-c1.txt",
            ),
            ChapterCatalogEntry(
                chapter_id=3,
                slug="chuong-3",
                source_url="https://example.com/c3",
                original_title="Chuong 3",
                raw_filename="0003-c3.txt",
                translation_filename="0003-c3.txt",
            ),
        ]
    )
    atomic_write_yaml(paths.chapters, catalog)

    report = run_qa_check(qa_workspace)
    assert any("Out-of-order gap: Chapter 2" in f.message for f in report.findings)


def test_qa_detects_incompleteness_unbalanced_brackets_missing_ends(
    qa_workspace: Path,
) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    # Populate raw and incomplete translation
    (paths.raw / "0001-c1.txt").write_text("Raw.", encoding="utf-8")
    # Unbalanced quotes & parentheses, missing ending punctuation
    (paths.translations / "0001-c1.txt").write_text(
        '“Chào thế giới (tiểu thuyết " nói vậy', encoding="utf-8"
    )

    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "dummy1",
                },
            )
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    # Force catalog to only have Chapter 1
    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=1,
                slug="chuong-1",
                source_url="https://example.com/c1",
                original_title="Chuong 1",
                raw_filename="0001-c1.txt",
                translation_filename="0001-c1.txt",
            )
        ]
    )
    atomic_write_yaml(paths.chapters, catalog)

    report = run_qa_check(qa_workspace)
    assert report.summary["warning_count"] > 0

    warnings = [f.message for f in report.findings if f.severity == "warning"]
    assert any("Unbalanced standard double quotes" in w for w in warnings)
    assert any("Unbalanced parentheses" in w for w in warnings)
    assert any("missing terminal punctuation" in w for w in warnings)


def test_qa_detects_chinese_residue(qa_workspace: Path) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    # Raw content
    (paths.raw / "0001-c1.txt").write_text("Chinese raw text.", encoding="utf-8")
    # Translation contains Chinese character '仙' and CJK comma '，'
    (paths.translations / "0001-c1.txt").write_text(
        "Thế giới 仙 nhân，rất đẹp.", encoding="utf-8"
    )

    # Update state and catalog to 1 chapter
    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "dummy1",
                },
            )
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=1,
                slug="chuong-1",
                source_url="https://example.com/c1",
                original_title="Chuong 1",
                raw_filename="0001-c1.txt",
                translation_filename="0001-c1.txt",
            )
        ]
    )
    atomic_write_yaml(paths.chapters, catalog)

    report = run_qa_check(qa_workspace)
    assert report.summary["warning_count"] > 0
    residue_findings = [
        f for f in report.findings if f.finding_type == QAFindingType.RESIDUE
    ]
    assert len(residue_findings) == 2  # one for '仙', one for '，'
    assert residue_findings[0].details["char"] == "仙"
    assert residue_findings[1].details["char"] == "，"


def test_qa_detects_abnormal_length_ratio(qa_workspace: Path) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    # 1. Ratio too low (< 0.6): Raw is long, translation is extremely short
    (paths.raw / "0001-c1.txt").write_text(
        "A very long original Chinese novel chapter with many details." * 20,
        encoding="utf-8",
    )
    (paths.translations / "0001-c1.txt").write_text("Ngắn.", encoding="utf-8")

    # 2. Ratio too high (> 2.0): Raw is short, translation is extremely long
    (paths.raw / "0002-c2.txt").write_text("Raw", encoding="utf-8")
    (paths.translations / "0002-c2.txt").write_text(
        "Một bản dịch tiếng Việt vô cùng dài dòng văn tự lặp đi lặp lại rất nhiều lần để tạo độ dài."
        * 20,
        encoding="utf-8",
    )

    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "dummy1",
                },
            ),
            ChapterState(
                chapter_id=2,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0002-c2.txt",
                    "sha256": "dummy2",
                },
            ),
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    report = run_qa_check(qa_workspace)
    length_findings = [
        f for f in report.findings if f.finding_type == QAFindingType.LENGTH
    ]
    assert len(length_findings) == 2
    assert any("Abnormal character length ratio" in f.message for f in length_findings)


def test_qa_detects_glossary_conflicts(qa_workspace: Path) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    # Setup clean workspace details
    (paths.raw / "0001-c1.txt").write_text("Raw", encoding="utf-8")
    (paths.translations / "0001-c1.txt").write_text("Bản dịch sạch.", encoding="utf-8")

    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "dummy1",
                },
            )
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=1,
                slug="chuong-1",
                source_url="https://example.com/c1",
                original_title="Chuong 1",
                raw_filename="0001-c1.txt",
                translation_filename="0001-c1.txt",
            )
        ]
    )
    atomic_write_yaml(paths.chapters, catalog)

    # Create glossary conflict report
    conflict_report = GlossaryConflictReport(
        conflicts=[
            GlossaryConflict(
                term="剑来",
                existing_translation="Kiếm Lai",
                existing_source="manual",
                proposed_translation="Kiếm Đến",
                proposed_source="chapter_1_proposal",
                chapter_id=1,
            )
        ]
    )
    atomic_write_yaml(paths.glossary_conflicts, conflict_report)

    report = run_qa_check(qa_workspace)
    glossary_findings = [
        f for f in report.findings if f.finding_type == QAFindingType.GLOSSARY
    ]
    assert len(glossary_findings) == 1
    assert glossary_findings[0].severity == "error"
    assert "Unresolved glossary conflict" in glossary_findings[0].message
    assert glossary_findings[0].details["term"] == "剑来"
    assert report.summary["passed"] is False


def test_qa_detects_rejected_glossary_alias_usage(qa_workspace: Path) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    (paths.raw / "0001-c1.txt").write_text("剑来", encoding="utf-8")
    (paths.translations / "0001-c1.txt").write_text(
        "Kiếm Đến xuất hiện.", encoding="utf-8"
    )

    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "dummy1",
                },
            )
        ]
    )
    atomic_write_yaml(paths.state, book_state)
    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=1,
                slug="chuong-1",
                source_url="https://example.com/c1",
                original_title="Chuong 1",
                raw_filename="0001-c1.txt",
                translation_filename="0001-c1.txt",
            )
        ]
    )
    atomic_write_yaml(paths.chapters, catalog)
    atomic_write_yaml(
        paths.glossary,
        BookGlossary(
            terms={
                "剑来": GlossaryTerm(
                    translation="Kiếm Lai",
                    category="item",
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
                    term="剑来",
                    existing_translation="Kiếm Lai",
                    existing_source="manual",
                    proposed_translation="Kiếm Đến",
                    proposed_source="chapter_1_proposal",
                    chapter_id=1,
                )
            ]
        ),
    )

    report = run_qa_check(qa_workspace)

    glossary_findings = [
        f for f in report.findings if f.finding_type == QAFindingType.GLOSSARY
    ]
    assert any("Rejected glossary alias" in f.message for f in glossary_findings)
    alias_finding = next(
        f for f in glossary_findings if "Rejected glossary alias" in f.message
    )
    assert alias_finding.severity == "error"
    assert alias_finding.details["term"] == "剑来"
    assert alias_finding.details["expected_translation"] == "Kiếm Lai"
    assert alias_finding.details["rejected_alias"] == "Kiếm Đến"


def test_cli_check_and_approve_qa(qa_workspace: Path, capsys) -> None:
    from dich_truyen_agent.cli import build_parser, run_command
    from dich_truyen_agent.models import CheckpointRecord

    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    # 1. Clean workspace setup
    (paths.raw / "0001-c1.txt").write_text(
        "Hello Chinese novel world.", encoding="utf-8"
    )
    (paths.raw / "0002-c2.txt").write_text(
        "Another Chinese raw chapter.", encoding="utf-8"
    )

    (paths.translations / "0001-c1.txt").write_text(
        "Thế giới tiểu thuyết.", encoding="utf-8"
    )
    (paths.translations / "0002-c2.txt").write_text(
        "Một chương truyện thô khác.", encoding="utf-8"
    )

    # Update state to completed
    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "dummy1",
                },
            ),
            ChapterState(
                chapter_id=2,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0002-c2.txt",
                    "sha256": "dummy2",
                },
            ),
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    # 2. Run CLI command check-translation
    args_check = build_parser().parse_args(
        ["check-translation", "--workspace", str(qa_workspace)]
    )
    res_check = run_command(args_check)
    assert res_check.status is OperationStatus.OK
    assert "QA check completed" in res_check.reason
    assert (paths.reports / "qa-report.yaml").is_file()

    # Capture stdout
    stdout = capsys.readouterr().out
    assert "### Translation QA Findings Summary" in stdout
    assert "✨ No issues found! Workspace is ready for approval." in stdout

    # 3. Run CLI command approve-qa
    args_approve = build_parser().parse_args(
        ["approve-qa", "--workspace", str(qa_workspace)]
    )
    res_approve = run_command(args_approve)
    assert res_approve.status is OperationStatus.OK
    assert "checkpoint approved" in res_approve.reason
    assert (qa_workspace / "checkpoints" / "qa-approved.yaml").is_file()

    # Verify checkpoint contents
    checkpoint = load_yaml_model(
        qa_workspace / "checkpoints" / "qa-approved.yaml", CheckpointRecord
    )
    assert checkpoint.checkpoint_type == CheckpointType.QA_APPROVED
    assert set(checkpoint.evidence_hashes.keys()) == {
        "chapters.yaml",
        "state.yaml",
        "reports/qa-report.yaml",
        "translations/0001-c1.txt",
        "translations/0002-c2.txt",
    }


def test_approve_current_qa_rejects_errors(qa_workspace: Path) -> None:
    from dich_truyen_agent.checkpoints import approve_current_qa
    from dich_truyen_agent.models import QAReport

    report = QAReport(
        summary={"error_count": 2, "warning_count": 0, "findings_count": 2},
        findings=[],
    )
    result = approve_current_qa(qa_workspace, report)
    assert result.status is OperationStatus.BLOCKED
    assert (
        "critical errors" in result.reason.lower() or "error" in result.reason.lower()
    )


def test_approve_current_qa_rejects_warnings_without_allow_warnings(
    qa_workspace: Path,
) -> None:
    from dich_truyen_agent.checkpoints import approve_current_qa
    from dich_truyen_agent.models import QAReport, QAFinding, QAFindingType

    report = QAReport(
        summary={"error_count": 0, "warning_count": 1, "findings_count": 1},
        findings=[
            QAFinding(
                chapter_id=1,
                finding_type=QAFindingType.LENGTH,
                severity="warning",
                message="Length mismatch",
            )
        ],
    )
    result = approve_current_qa(qa_workspace, report, allow_warnings=False)
    assert result.status is OperationStatus.BLOCKED
    assert "allow_warnings" in result.reason or "findings" in result.reason


def test_approve_current_qa_allows_warnings_with_allow_warnings(
    qa_workspace: Path,
) -> None:
    from dich_truyen_agent.checkpoints import approve_current_qa
    from dich_truyen_agent.models import (
        ApprovalScope,
        CheckpointRecord,
        QAFinding,
        QAFindingType,
        QAReport,
    )

    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)
    (paths.raw / "0001-c1.txt").write_text("Raw 1", encoding="utf-8")
    (paths.raw / "0002-c2.txt").write_text("Raw 2", encoding="utf-8")
    (paths.translations / "0001-c1.txt").write_text("Dịch 1", encoding="utf-8")
    (paths.translations / "0002-c2.txt").write_text("Dịch 2", encoding="utf-8")

    report = QAReport(
        summary={"error_count": 0, "warning_count": 1, "findings_count": 1},
        findings=[
            QAFinding(
                chapter_id=1,
                finding_type=QAFindingType.LENGTH,
                severity="warning",
                message="Length mismatch",
            )
        ],
    )
    result = approve_current_qa(qa_workspace, report, allow_warnings=True)
    assert result.status is OperationStatus.OK
    checkpoint = load_yaml_model(
        qa_workspace / "checkpoints" / "qa-approved.yaml", CheckpointRecord
    )
    assert checkpoint.scope == ApprovalScope.PARTIAL


def test_qa_evidence_tracks_catalog_state_report_and_translations(
    qa_workspace: Path,
) -> None:
    from dich_truyen_agent.checkpoints import approve_current_qa, check_gate
    from dich_truyen_agent.models import QAReport

    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)
    (paths.raw / "0001-c1.txt").write_text("Raw 1", encoding="utf-8")
    (paths.raw / "0002-c2.txt").write_text("Raw 2", encoding="utf-8")
    (paths.translations / "0001-c1.txt").write_text("Dịch 1", encoding="utf-8")
    (paths.translations / "0002-c2.txt").write_text("Dịch 2", encoding="utf-8")

    report = QAReport(
        summary={"error_count": 0, "warning_count": 0, "findings_count": 0},
        findings=[],
    )

    res = approve_current_qa(qa_workspace, report, allow_warnings=False)
    assert res.status is OperationStatus.OK
    assert (
        check_gate(qa_workspace, CheckpointType.QA_APPROVED).status
        is OperationStatus.OK
    )

    # 1. Mutate chapters.yaml -> blocked
    orig_catalog = paths.chapters.read_bytes()
    paths.chapters.write_bytes(orig_catalog + b"\n# mutated")
    assert (
        check_gate(qa_workspace, CheckpointType.QA_APPROVED).status
        is OperationStatus.BLOCKED
    )
    paths.chapters.write_bytes(orig_catalog)
    assert (
        check_gate(qa_workspace, CheckpointType.QA_APPROVED).status
        is OperationStatus.OK
    )

    # 2. Mutate state.yaml -> blocked
    orig_state = paths.state.read_bytes()
    paths.state.write_bytes(orig_state + b"\n# mutated")
    assert (
        check_gate(qa_workspace, CheckpointType.QA_APPROVED).status
        is OperationStatus.BLOCKED
    )
    paths.state.write_bytes(orig_state)
    assert (
        check_gate(qa_workspace, CheckpointType.QA_APPROVED).status
        is OperationStatus.OK
    )

    # 3. Mutate qa-report.yaml -> blocked
    qa_rep_path = paths.reports / "qa-report.yaml"
    orig_rep = qa_rep_path.read_bytes()
    qa_rep_path.write_bytes(orig_rep + b"\n# mutated")
    assert (
        check_gate(qa_workspace, CheckpointType.QA_APPROVED).status
        is OperationStatus.BLOCKED
    )
    qa_rep_path.write_bytes(orig_rep)
    assert (
        check_gate(qa_workspace, CheckpointType.QA_APPROVED).status
        is OperationStatus.OK
    )

    # 4. Mutate a translation file -> blocked
    trans1 = paths.translations / "0001-c1.txt"
    orig_trans = trans1.read_bytes()
    trans1.write_bytes(b"Mutated translation text")
    assert (
        check_gate(qa_workspace, CheckpointType.QA_APPROVED).status
        is OperationStatus.BLOCKED
    )
    trans1.write_bytes(orig_trans)
    assert (
        check_gate(qa_workspace, CheckpointType.QA_APPROVED).status
        is OperationStatus.OK
    )


def test_qa_accepts_natural_vietnamese_cjk_expansion_ratio(qa_workspace: Path) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    raw_text = "仙人指路炼气入体宗门大比" * 16 + "仙人指路炼气入体"  # 200 CJK chars
    assert len(raw_text) == 200
    vi_body = ("Đây là đoạn văn bản tiếng Việt dịch tự nhiên mạch lạc. " * 14).strip()
    vi_text = ("# Chương 1\n\n" + vi_body)[:779] + "."
    assert len(vi_text) == 780  # 3.9x of 200

    (paths.raw / "0001-c1.txt").write_text(raw_text, encoding="utf-8")
    (paths.translations / "0001-c1.txt").write_text(vi_text, encoding="utf-8")

    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=1,
                slug="chuong-1",
                source_url="https://example.com/c1",
                original_title="Chuong 1",
                raw_filename="0001-c1.txt",
                translation_filename="0001-c1.txt",
            )
        ]
    )
    atomic_write_yaml(paths.chapters, catalog)
    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "dummy1",
                },
            )
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    report = run_qa_check(qa_workspace)
    length_findings = [
        f for f in report.findings if f.finding_type == QAFindingType.LENGTH
    ]
    assert length_findings == []
    assert report.summary["passed"] is True


def test_qa_accepts_chapters_ending_with_single_closing_quotes(
    qa_workspace: Path,
) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    (paths.raw / "0001-c1.txt").write_text("Raw 1", encoding="utf-8")
    (paths.raw / "0002-c2.txt").write_text("Raw 2", encoding="utf-8")
    (paths.raw / "0003-c3.txt").write_text("Raw 3", encoding="utf-8")
    (paths.translations / "0001-c1.txt").write_text(
        "‘Ngươi làm sao vậy?’", encoding="utf-8"
    )
    (paths.translations / "0002-c2.txt").write_text("'Thật sao?'", encoding="utf-8")
    (paths.translations / "0003-c3.txt").write_text(
        "Xem kỹ [Chú thích cuối chương.]", encoding="utf-8"
    )

    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "dummy1",
                },
            ),
            ChapterState(
                chapter_id=2,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0002-c2.txt",
                    "sha256": "dummy2",
                },
            ),
            ChapterState(
                chapter_id=3,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0003-c3.txt",
                    "sha256": "dummy3",
                },
            ),
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    report = run_qa_check(qa_workspace)
    assert report.summary["passed"] is True
    assert report.summary["warning_count"] == 0


def test_qa_flags_modern_pronouns_only_in_archaic_style(qa_workspace: Path) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)
    archaic_style = TranslationStyle(
        name="tien_hiep",
        description="Archaic",
        guidelines=[],
        vocabulary={},
        tone="archaic",
        examples=[],
    )
    atomic_write_yaml(paths.style, archaic_style)

    (paths.raw / "0001-c1.txt").write_text("Raw 1", encoding="utf-8")
    (paths.raw / "0002-c2.txt").write_text("Raw 2", encoding="utf-8")
    # Ch.1 uses modern pronouns ("anh ấy", utterance-initial "Tôi")
    (paths.translations / "0001-c1.txt").write_text(
        '# Chương 1: Trôi\n\nHắn nhìn anh ấy rồi đáp: "Tôi không đi đâu."',
        encoding="utf-8",
    )
    # Ch.2 uses valid archaic Vietnamese idioms ("tôi luyện", "tôi tớ") -> must NOT trigger
    (paths.translations / "0002-c2.txt").write_text(
        "# Chương 2: Chuẩn\n\nMọi gian khổ đều là tôi luyện, đám tôi tớ đều kính sợ hắn.",
        encoding="utf-8",
    )

    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "dummy1",
                },
            ),
            ChapterState(
                chapter_id=2,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0002-c2.txt",
                    "sha256": "dummy2",
                },
            ),
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    report = run_qa_check(qa_workspace)
    style_findings = [
        f for f in report.findings if f.finding_type == QAFindingType.STYLE
    ]
    assert len(style_findings) == 1
    assert style_findings[0].chapter_id == 1
    assert style_findings[0].severity == "warning"
    assert style_findings[0].details["count"] == 2

    # Non-archaic styles (e.g. modern-natural) must allow modern pronouns
    modern_style = archaic_style.model_copy(update={"tone": "modern-natural"})
    atomic_write_yaml(paths.style, modern_style)
    report_modern = run_qa_check(qa_workspace)
    assert [
        f for f in report_modern.findings if f.finding_type == QAFindingType.STYLE
    ] == []


def test_qa_source_aware_terminal_punctuation_and_curly_quote_balance(
    qa_workspace: Path,
) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    # Ch.1: raw authentically ends without sentence punctuation (date/list) -> NO warning
    (paths.raw / "0001-c1.txt").write_text(
        "第1章 公告\n\n作者 22/4/2024", encoding="utf-8"
    )
    (paths.translations / "0001-c1.txt").write_text(
        "# Chương 1: Thông báo\n\nTác giả 22/4/2024", encoding="utf-8"
    )
    # Ch.2: raw ends with period 。, translation is truncated without punctuation & has unbalanced “ -> warns!
    (paths.raw / "0002-c2.txt").write_text("第2章 正文\n\n他说：好。", encoding="utf-8")
    (paths.translations / "0002-c2.txt").write_text(
        "# Chương 2: Chính văn\n\nHắn nói: “Tốt", encoding="utf-8"
    )

    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "d1",
                },
            ),
            ChapterState(
                chapter_id=2,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0002-c2.txt",
                    "sha256": "d2",
                },
            ),
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    report = run_qa_check(qa_workspace)
    ch1_findings = [f for f in report.findings if f.chapter_id == 1]
    assert ch1_findings == []
    ch2_msgs = [f.message for f in report.findings if f.chapter_id == 2]
    assert any("Unbalanced curly double quotes" in m for m in ch2_msgs)
    assert any("missing terminal punctuation" in m for m in ch2_msgs)


def test_qa_curly_single_quotes_apostrophes_and_wrapped_raw_punctuation(
    qa_workspace: Path,
) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    # Ch.1: balanced curly single quotes + intraword curly apostrophes + full-length unpunctuated long raw -> clean
    long_raw = (
        "仙人指路炼气入体" * 13
    ) + " 作者 2024"  # >= 100 CJK chars, ends without punct
    long_vi = (
        "# Chương 1: Thông báo\n\n"
        + ("Đây là đoạn văn bản tiếng Việt dịch tự nhiên mạch lạc. " * 6)
        + "‘O’Brien don’t move’ 2024"
    )
    (paths.raw / "0001-c1.txt").write_text(long_raw, encoding="utf-8")
    (paths.translations / "0001-c1.txt").write_text(long_vi, encoding="utf-8")

    # Ch.2: raw ends with wrapped punctuation 。” + unbalanced curly single quote (not intraword) -> warns both
    (paths.raw / "0002-c2.txt").write_text("第2章\n\n他说：“走吧。”", encoding="utf-8")
    (paths.translations / "0002-c2.txt").write_text(
        "# Chương 2\n\nHắn nói: ‘don’t đi", encoding="utf-8"
    )

    # Ch.3: long raw without punctuation, BUT truncated short translation (ratio < 1.8) -> warns missing terminal punct
    (paths.raw / "0003-c3.txt").write_text("仙人指路炼气入体" * 15, encoding="utf-8")
    (paths.translations / "0003-c3.txt").write_text(
        "# Chương 3\n\nBản dịch ngắn cụt", encoding="utf-8"
    )

    # Ch.4: raw missing (None), translation missing terminal punctuation -> still warns
    (paths.translations / "0004-c4.txt").write_text(
        "# Chương 4\n\nKhông có raw và thiếu dấu câu", encoding="utf-8"
    )

    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=i,
                slug=f"chuong-{i}",
                source_url=f"https://example.com/c{i}",
                original_title=f"Chuong {i}",
                raw_filename=f"000{i}-c{i}.txt",
                translation_filename=f"000{i}-c{i}.txt",
            )
            for i in range(1, 5)
        ]
    )
    atomic_write_yaml(paths.chapters, catalog)
    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=i,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": f"translations/000{i}-c{i}.txt",
                    "sha256": f"d{i}",
                },
            )
            for i in range(1, 5)
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    report = run_qa_check(qa_workspace)
    assert [f for f in report.findings if f.chapter_id == 1] == []

    ch2_msgs = [f.message for f in report.findings if f.chapter_id == 2]
    assert any("Unbalanced curly single quotes" in m for m in ch2_msgs)
    assert any("missing terminal punctuation" in m for m in ch2_msgs)

    ch3_msgs = [f.message for f in report.findings if f.chapter_id == 3]
    assert any("missing terminal punctuation" in m for m in ch3_msgs)

    ch4_msgs = [f.message for f in report.findings if f.chapter_id == 4]
    assert any("missing terminal punctuation" in m for m in ch4_msgs)


def test_qa_preloads_glossary_once_across_chapters(
    qa_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import dich_truyen_agent.glossary as glossary_mod

    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)
    (paths.raw / "0001-c1.txt").write_text("第一章 测试内容。", encoding="utf-8")
    (paths.raw / "0002-c2.txt").write_text("第二章 剑气长城风云。", encoding="utf-8")
    (paths.translations / "0001-c1.txt").write_text(
        "# Chương 1\n\nNội dung kiểm thử đầy đủ dài hơn để kiểm tra.",
        encoding="utf-8",
    )
    (paths.translations / "0002-c2.txt").write_text(
        "# Chương 2\n\nPhong vân nơi Trường Thành Kiếm Khí cuộn trào.",
        encoding="utf-8",
    )

    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "d1",
                },
            ),
            ChapterState(
                chapter_id=2,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0002-c2.txt",
                    "sha256": "d2",
                },
            ),
        ]
    )
    atomic_write_yaml(paths.state, book_state)
    atomic_write_yaml(
        paths.glossary,
        BookGlossary(
            terms={
                "剑气长城": GlossaryTerm(
                    translation="Kiếm Khí Trường Thành",
                    category="place",
                    source="chapter_1_proposal",
                )
            }
        ),
    )
    atomic_write_yaml(
        paths.glossary_conflicts,
        GlossaryConflictReport(
            conflicts=[
                GlossaryConflict(
                    term="剑气长城",
                    existing_translation="Kiếm Khí Trường Thành",
                    existing_source="chapter_1_proposal",
                    proposed_translation="Trường Thành Kiếm Khí",
                    proposed_source="chapter_2_proposal",
                    chapter_id=2,
                )
            ]
        ),
    )

    load_calls = 0
    original_load = glossary_mod._load_glossary

    def counted_load(p):
        nonlocal load_calls
        load_calls += 1
        return original_load(p)

    monkeypatch.setattr(glossary_mod, "_load_glossary", counted_load)

    report = run_qa_check(qa_workspace)
    assert load_calls == 1
    assert any(
        f.finding_type == QAFindingType.GLOSSARY
        and f.chapter_id == 2
        and "Trường Thành Kiếm Khí" in f.message
        for f in report.findings
    )


@pytest.fixture
def balanced_qa(tmp_path):
    from orchestrator_support import build_translated_workspace
    from dich_truyen_agent.storage import sha256_file
    import yaml

    wf = build_translated_workspace(tmp_path)
    sidecar = wf.root / "reports/hybrid-quality-warnings.yaml"

    def save(items):
        records = {
            str(cid): dict(
                chapter_id=cid,
                sha256=sha256_file(wf.translation_paths[cid - 1]),
                revision="balanced-v1",
                findings=rows,
            )
            for cid, rows in items.items()
        }
        sidecar.write_text(yaml.safe_dump({"chapters": records}))

    return wf, sidecar, save


def test_balanced_empty_suppresses_legacy_only_for_matching_bytes(balanced_qa):
    wf, sidecar, save = balanced_qa
    legacy = sidecar.with_name("glossary-adherence-warnings.yaml")
    legacy.write_text(
        "chapters: {1: [{term: x, expected: a}], 2: [{term: y, expected: b}]}"
    )
    save({1: []})
    before = (legacy.read_bytes(), sidecar.read_bytes())
    assert [
        f.chapter_id
        for f in run_qa_check(wf.root).findings
        if "missing_terms" in f.details
    ] == [2]
    path = wf.translation_paths[0]
    raw = path.read_bytes()
    path.write_bytes(
        raw.replace(b"\r\n", b"\n") if b"\r\n" in raw else raw.replace(b"\n", b"\r\n")
    )
    findings = run_qa_check(wf.root).findings
    assert any(
        f.details.get("code") == "stale_quality_record" and f.severity == "error"
        for f in findings
    )
    assert [f.chapter_id for f in findings if "missing_terms" in f.details] == [1, 2]
    assert before == (legacy.read_bytes(), sidecar.read_bytes())


def test_quality_dedup_location_chapter_and_severity(balanced_qa):
    wf, _, save = balanced_qa
    warning = {"code": "name_frequency", "target_line": 2}
    save(
        {
            1: [
                warning,
                dict(warning, severity="error"),
                warning,
                dict(warning, target_line=3),
            ],
            2: [warning],
        }
    )
    assert all(
        f.details["severity"] == f.severity
        for f in run_qa_check(wf.root).findings
        if f.details.get("code") == "name_frequency"
    )
    assert [
        (f.chapter_id, f.details["target_line"], f.severity)
        for f in run_qa_check(wf.root).findings
        if f.details.get("code") == "name_frequency"
    ] == [(1, 2, "error"), (1, 3, "warning"), (2, 2, "warning")]


def test_quality_merges_native_terminal_finding(balanced_qa):
    wf, _, save = balanced_qa
    wf.raw_paths[0].write_text("Example.")
    wf.translation_paths[0].write_text(
        "# Chương 1\n\nĐoạn chưa kết thúc", encoding="utf-8"
    )
    save(
        {
            1: [
                dict(
                    code="missing_terminal_punctuation", target_line=3, severity="error"
                )
            ]
        }
    )
    matches = [
        f
        for f in run_qa_check(wf.root).findings
        if f.details.get("code") == "missing_terminal_punctuation"
    ]
    assert (
        len(matches) == 1
        and matches[0].severity == "error"
        and "ending_char" in matches[0].details
    )


@pytest.mark.parametrize(
    "item",
    [
        {"code": "name_frequency", "message": "secret"},
        {"code": "secret"},
        {"code": "name_frequency", "count": True},
        {"code": "modern_pronoun", "target_line": 0},
    ],
)
def test_corrupt_quality_reported_without_evidence(balanced_qa, item):
    wf, _, save = balanced_qa
    save({1: [item]})
    report = run_qa_check(wf.root)
    assert any(
        f.details.get("code") == "invalid_quality_sidecar" and f.severity == "error"
        for f in report.findings
    )
    assert "secret" not in report.model_dump_json()


def test_quality_warning_pauses_auto_approve(balanced_qa):
    from dich_truyen_agent.orchestrator.graph import GraphRunner
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps

    wf, _, save = balanced_qa
    assert not run_qa_check(wf.root).findings
    save({1: [{"code": "name_frequency"}]})
    config = OrchestratorConfig(
        workspace_root=wf.root, start_at="qa", stop_after="qa", auto_approve=True
    )
    outcome = GraphRunner(WorkspaceOps(), MockRunner(), config).run()
    assert outcome.status == "paused" and outcome.pending_approval == "qa_approval"


@pytest.mark.parametrize("tag", ["!!bool", "!!timestamp"])
@pytest.mark.parametrize(
    ("filename", "code"),
    [
        ("hybrid-quality-warnings.yaml", "invalid_quality_sidecar"),
        ("glossary-adherence-warnings.yaml", "invalid_adherence_sidecar"),
    ],
)
def test_invalid_yaml_constructor_is_read_only_qa_error(
    balanced_qa, tag, filename, code
):
    wf, sidecar, _ = balanced_qa
    path = sidecar.with_name(filename)
    raw = f"chapters: {tag} invalid\n".encode()
    path.write_bytes(raw)
    report = run_qa_check(wf.root)
    assert [(f.details.get("code"), f.severity) for f in report.findings] == [
        (code, "error")
    ]
    assert path.read_bytes() == raw


def test_archaic_diction_hints_ignores_brackets_and_emits_no_qa_findings():
    from pathlib import Path
    import yaml

    from dich_truyen_agent.qa import _find_archaic_diction_hints

    vi = (
        "# Chương 1: Thử nghiệm\n\n"
        "Hắn bước vào đại điện, bất quá vẫn chưa nói gì.\n"
        "[Suất tuyển dụng: 3/5 — nhân viên đang phỏng vấn]\n"
        "Tông môn đại tỷ sắp khai mạc.\n"
    )
    hits = _find_archaic_diction_hints(vi)
    assert hits == [(3, "bất quá"), (5, "khai mạc")]

    st = yaml.safe_load(
        Path("templates/styles/tien_hiep.yaml").read_text(encoding="utf-8")
    )
    st_text = yaml.safe_dump(st, allow_unicode=True)
    assert "ông ta" not in st_text
    assert "ông ấy" not in st_text
    assert "bà ấy" not in st_text
    assert "khai mạc" not in st_text
    tr_text = Path(".harness/source/agents/translator.md").read_text(encoding="utf-8")
    assert "ông ta" not in tr_text
    assert "ông ấy" not in tr_text
    assert "bà ấy" not in tr_text
