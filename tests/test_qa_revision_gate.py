from __future__ import annotations

from pathlib import Path

import pytest

from dich_truyen_agent.checkpoints import (
    CheckpointType,
    approve_current_qa,
    check_gate,
    check_orchestrator_gate,
)
from dich_truyen_agent.export import export_book
from dich_truyen_agent.models import (
    BookState,
    ChapterCatalog,
    OperationStatus,
    QAReport,
    StageStatus,
)
from dich_truyen_agent.qa_transaction import begin_revision
from dich_truyen_agent.storage import (
    atomic_write_text,
    atomic_write_yaml,
    load_yaml_model,
    sha256_file,
)
from dich_truyen_agent.workspace import (
    next_translation_work_item,
    promote_chapter_translation,
)
from orchestrator_support import build_crawl_approved_workspace


@pytest.fixture
def gate_case(tmp_path: Path):
    def _run(*, pending: bool = False, old_approval: bool = True):
        wf = build_crawl_approved_workspace(tmp_path / "gate-book", chapter_count=1)
        catalog = load_yaml_model(wf.catalog, ChapterCatalog)
        trans_name = catalog.chapters[0].translation_filename
        trans_file = wf.root / "translations" / trans_name
        trans_file.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(trans_file, "# Chương 1: Mở đầu\n\nNội dung chương 1.\n")
        if old_approval:
            from dich_truyen_agent.models import StageRecord

            st = load_yaml_model(wf.state, BookState)
            st.chapters[0].translation = StageRecord(
                status=StageStatus.COMPLETED,
                canonical_path=f"translations/{trans_name}",
                sha256=sha256_file(trans_file),
            )
            atomic_write_yaml(wf.state, st)
            report = QAReport(
                summary={
                    "total_chapters": 1,
                    "findings_count": 0,
                    "error_count": 0,
                    "warning_count": 0,
                    "passed": True,
                }
            )
            res = approve_current_qa(wf.root, report=report)
            assert res.status == OperationStatus.OK

        if pending:
            begin_revision(
                wf.root, {"group_id": "g1"}, {1: "# Chương 1: Mở đầu\n\nMới.\n"}
            )

        blocked: list[str] = []
        if next_translation_work_item(wf.root).status == OperationStatus.BLOCKED:
            blocked.append("translate")
        staged = wf.root / "staging" / "chuong-0001.txt"
        staged.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(staged, "# Chương 1: Mới\n\nNội dung.\n")
        if promote_chapter_translation(wf.root, 1).status == OperationStatus.BLOCKED:
            blocked.append("promote")
        if approve_current_qa(wf.root).status == OperationStatus.BLOCKED:
            blocked.append("approve")
        if export_book(wf.root, formats=["txt"]).status == OperationStatus.BLOCKED:
            blocked.append("export")
        if (
            check_gate(wf.root, CheckpointType.QA_APPROVED).status
            == OperationStatus.BLOCKED
            and check_orchestrator_gate(wf.root, CheckpointType.QA_APPROVED).status
            == OperationStatus.BLOCKED
        ):
            blocked.append("orchestrate")
        return blocked

    return _run


def test_pending_blocks_all_paths(gate_case):
    blocked = gate_case(pending=True, old_approval=True)
    assert set(blocked) == {"translate", "promote", "approve", "export", "orchestrate"}


def test_easy_missing_ledger_stale_approval_warning_and_legacy(tmp_path: Path):
    from dich_truyen_agent.checkpoints import qa_revision_evidence

    # 1. Truly legacy workspace returns {} and remains valid
    legacy = build_crawl_approved_workspace(tmp_path / "legacy-book", chapter_count=1)
    assert qa_revision_evidence(legacy.root) == {}

    # 2. Easy workspace marker without reports/qa-repair.yaml raises ValueError
    easy_ws = build_crawl_approved_workspace(tmp_path / "easy-book", chapter_count=1)
    st_easy = load_yaml_model(easy_ws.state, BookState)
    st_easy = st_easy.model_copy(update={"easy_revision_managed": True})
    atomic_write_yaml(easy_ws.state, st_easy)
    with pytest.raises(ValueError, match="qa-repair.yaml"):
        qa_revision_evidence(easy_ws.root)

    # 3. Creating qa-repair.yaml binds it into QA approval; modifying it makes approval stale
    cat = load_yaml_model(easy_ws.catalog, ChapterCatalog)
    t_name = cat.chapters[0].translation_filename
    t_file = easy_ws.root / "translations" / t_name
    t_file.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(t_file, "# Chương 1: Mở\n\nNội dung.\n")
    from dich_truyen_agent.models import StageRecord

    st = load_yaml_model(easy_ws.state, BookState)
    st.chapters[0].translation = StageRecord(
        status=StageStatus.COMPLETED,
        canonical_path=f"translations/{t_name}",
        sha256=sha256_file(t_file),
    )
    atomic_write_yaml(easy_ws.state, st)
    atomic_write_text(
        easy_ws.root / "reports" / "qa-repair.yaml", "schema_version: 1\nrounds: 0\n"
    )
    atomic_write_text(
        easy_ws.root / "reports" / "routing-pointer.json",
        '{"schema_version": 1, "locked_engine": null}\n',
    )
    ok_rep = QAReport(
        summary={
            "total_chapters": 1,
            "findings_count": 0,
            "error_count": 0,
            "warning_count": 0,
            "passed": True,
        }
    )
    assert approve_current_qa(easy_ws.root, report=ok_rep).status == OperationStatus.OK
    assert (
        check_gate(easy_ws.root, CheckpointType.QA_APPROVED).status
        == OperationStatus.OK
    )
    assert (
        check_orchestrator_gate(easy_ws.root, CheckpointType.QA_APPROVED).status
        == OperationStatus.OK
    )

    # Mutate qa-repair.yaml -> both normal and strict gates + direct export block!
    atomic_write_text(
        easy_ws.root / "reports" / "qa-repair.yaml", "schema_version: 1\nrounds: 1\n"
    )
    assert (
        check_gate(easy_ws.root, CheckpointType.QA_APPROVED).status
        == OperationStatus.BLOCKED
    )
    assert (
        check_orchestrator_gate(easy_ws.root, CheckpointType.QA_APPROVED).status
        == OperationStatus.BLOCKED
    )
    assert export_book(easy_ws.root, formats=["txt"]).status == OperationStatus.BLOCKED

    # Warnings are not auto-approved when allow_warnings=False
    warn_rep = QAReport(
        summary={
            "total_chapters": 1,
            "findings_count": 1,
            "error_count": 0,
            "warning_count": 1,
            "passed": True,
        }
    )
    assert (
        approve_current_qa(easy_ws.root, report=warn_rep, allow_warnings=False).status
        == OperationStatus.BLOCKED
    )
