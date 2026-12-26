from __future__ import annotations

from pathlib import Path
import pytest
import yaml

from dich_truyen_agent.models import (
    OperationStatus,
    StageStatus,
)
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.storage import sha256_file
from dich_truyen_agent.workspace import (
    PromotionFailpoint,
    inspect_workspace,
    promote_chapter_translation,
    recover_chapter_promotion,
)
from orchestrator_support import (
    WorkspaceFixture,
    build_crawl_approved_workspace,
)


class FailpointController:
    def __init__(self, name: str):
        self.name = name

    def enable(self) -> None:
        PromotionFailpoint.set(self.name)

    def disable(self) -> None:
        PromotionFailpoint.set(None)


@pytest.fixture
def fail_after_glossary():
    controller = FailpointController("after_glossary")
    yield controller
    controller.disable()


@pytest.fixture
def fail_after_canonical():
    controller = FailpointController("after_canonical")
    yield controller
    controller.disable()


@pytest.fixture
def fail_after_state():
    controller = FailpointController("after_state")
    yield controller
    controller.disable()


@pytest.fixture
def workspace_with_staged_chapter(tmp_path: Path) -> WorkspaceFixture:
    wf = build_crawl_approved_workspace(tmp_path, chapter_count=2)
    run_staging = wf.root / "reports" / "runs" / "run-a" / "staging"
    run_staging.mkdir(parents=True, exist_ok=True)

    staged_txt = run_staging / "chuong-0001-attempt-01-staged.txt"
    staged_yaml = run_staging / "chuong-0001-attempt-01-proposals.yaml"

    staged_txt.write_text(
        "# Chương 1 Tiên Nhân Chỉ Lộ\n\nNội dung chương 1 mượt mà.\n", encoding="utf-8"
    )
    staged_yaml.write_text(
        yaml.safe_dump({"仙人": {"translation": "Tiên Nhân", "category": "character"}}),
        encoding="utf-8",
    )
    return wf


def test_recovery_is_idempotent(
    workspace_with_staged_chapter: WorkspaceFixture,
    fail_after_glossary: FailpointController,
) -> None:
    fail_after_glossary.enable()
    promote_chapter_translation(
        workspace_with_staged_chapter.root, 1, run_id="run-a", attempt=1
    )
    fail_after_glossary.disable()

    res1 = recover_chapter_promotion(workspace_with_staged_chapter.root, 1)
    assert res1.status is OperationStatus.OK

    res2 = recover_chapter_promotion(workspace_with_staged_chapter.root, 1)
    assert res2.status is OperationStatus.OK

    inspect_res = inspect_workspace(workspace_with_staged_chapter.root)
    assert inspect_res.status is OperationStatus.OK

    state = workspace_with_staged_chapter.reload_state()
    assert state.chapters[0].translation.status is StageStatus.COMPLETED
    assert state.chapters[0].translation.sha256 == sha256_file(
        workspace_with_staged_chapter.translation_paths[0]
    )


def test_recovery_after_canonical_failpoint(
    workspace_with_staged_chapter: WorkspaceFixture,
    fail_after_canonical: FailpointController,
) -> None:
    fail_after_canonical.enable()
    promote_chapter_translation(
        workspace_with_staged_chapter.root, 1, run_id="run-a", attempt=1
    )
    fail_after_canonical.disable()

    # Canonical file was written, but glossary and state were not yet updated
    recover_res = recover_chapter_promotion(workspace_with_staged_chapter.root, 1)
    assert recover_res.status is OperationStatus.OK

    state = workspace_with_staged_chapter.reload_state()
    assert state.chapters[0].translation.status is StageStatus.COMPLETED

    paths = workspace_paths(
        workspace_with_staged_chapter.root.parent,
        workspace_with_staged_chapter.root.name,
    )
    assert paths.glossary.is_file()


def test_recovery_blocks_on_divergent_file(
    workspace_with_staged_chapter: WorkspaceFixture,
    fail_after_glossary: FailpointController,
) -> None:
    fail_after_glossary.enable()
    promote_chapter_translation(
        workspace_with_staged_chapter.root, 1, run_id="run-a", attempt=1
    )
    fail_after_glossary.disable()

    # Mutate canonical translation file so its hash matches neither before nor after
    trans_file = workspace_with_staged_chapter.translation_paths[0]
    trans_file.write_text(
        "Tampered content that diverges from journal!", encoding="utf-8"
    )

    recover_res = recover_chapter_promotion(workspace_with_staged_chapter.root, 1)
    assert recover_res.status is OperationStatus.BLOCKED
    assert (
        "diverged" in recover_res.reason.lower()
        or "blocked" in recover_res.reason.lower()
    )


def test_recovery_after_state_failpoint(
    workspace_with_staged_chapter: WorkspaceFixture,
    fail_after_state: FailpointController,
) -> None:
    fail_after_state.enable()
    promote_chapter_translation(
        workspace_with_staged_chapter.root, 1, run_id="run-a", attempt=1
    )
    fail_after_state.disable()

    # All targets were written, but journal wasn't removed yet
    journal_file = (
        workspace_with_staged_chapter.root / "reports" / "promotion-journal-1.yaml"
    )
    assert journal_file.is_file()

    recover_res = recover_chapter_promotion(workspace_with_staged_chapter.root, 1)
    assert recover_res.status is OperationStatus.OK
    assert not journal_file.exists()

    state = workspace_with_staged_chapter.reload_state()
    assert state.chapters[0].translation.status is StageStatus.COMPLETED


@pytest.fixture
def warning_case(workspace_with_staged_chapter):
    from dich_truyen_agent.hybrid_warnings import QualityRecord
    from dich_truyen_agent.qa import run_qa_check
    import hashlib

    wf = workspace_with_staged_chapter
    reports = wf.root / "reports"
    staging = reports / "runs/run-a/staging"
    next(staging.glob("*proposals.yaml")).unlink()
    expected = "# Chương 1 Tiên Nhân Chỉ Lộ\n\nNội dung chương 1 mượt mà.\n"
    next(staging.glob("*staged.txt")).write_text(
        expected.replace(".", "。"), encoding="utf-8"
    )

    class Case:
        root = wf.root
        sidecar = reports / "hybrid-quality-warnings.yaml"
        legacy = reports / "glossary-adherence-warnings.yaml"
        record = QualityRecord(
            chapter_id=1,
            sha256=hashlib.sha256(expected.encode()).hexdigest(),
            revision="balanced-v1",
            findings=[{"code": "name_frequency"}],
        )

        def promote(self):
            return promote_chapter_translation(
                self.root, 1, run_id="run-a", attempt=1, quality_record=self.record
            )

        def interrupted_at(self, point):
            PromotionFailpoint.set(point)
            try:
                res = self.promote()
                assert res.status is OperationStatus.ERROR and point in res.reason
            finally:
                PromotionFailpoint.set(None)

        def recover(self):
            return recover_chapter_promotion(self.root, 1)

        def chapter_hash(self):
            return sha256_file(wf.translation_paths[0])

        def saved(self):
            return yaml.safe_load(self.sidecar.read_bytes())["chapters"]["1"]

        def qa_codes(self):
            return [f.details.get("code") for f in run_qa_check(self.root).findings]

    return Case()


@pytest.mark.parametrize("point", ["after_canonical", "after_glossary", "after_state"])
def test_quality_record_recovers_without_proposals(warning_case, point):
    c = warning_case
    c.legacy.write_text("chapters:\n  1: []\n  2: [{term: a, expected: b}]\n")
    c.interrupted_at(point)
    if point != "after_canonical":
        assert c.saved()["sha256"] == c.chapter_hash()
    assert c.recover().status is OperationStatus.OK
    assert c.saved()["sha256"] == c.chapter_hash()
    assert c.qa_codes().count("name_frequency") == 1
    assert list(yaml.safe_load(c.legacy.read_bytes())["chapters"]) == [2]


def test_quality_recovery_refuses_divergent_sidecar(warning_case):
    c = warning_case
    c.interrupted_at("after_canonical")
    c.sidecar.write_text("changed")
    assert c.recover().status is OperationStatus.BLOCKED
    assert c.sidecar.read_text() == "changed"


@pytest.mark.parametrize(
    "invalid", ["chapter_id", "sha256", "sidecar", "legacy", "findings"]
)
def test_invalid_quality_stops_before_journal(warning_case, invalid):
    c = warning_case
    if invalid in {"sidecar", "legacy"}:
        getattr(c, invalid).write_text("chapters: {1: [], 1: []}")
    else:
        c.record = c.record.model_copy(
            update={
                invalid: {
                    "chapter_id": 2,
                    "sha256": "0" * 64,
                    "findings": [{"code": "name_frequency", "snippet": "secret"}],
                }[invalid]
            }
        )
    assert c.promote().status is OperationStatus.ERROR
    assert not (c.root / "reports/promotion-journal-1.yaml").exists()
    assert not list((c.root / "translations").glob("*.txt"))


def test_clean_balanced_then_legacy_recovery(warning_case):
    c = warning_case
    c.record = c.record.model_copy(update={"findings": []})
    c.legacy.write_text("chapters: {1: [{term: old, expected: old}]}")
    c.interrupted_at("after_glossary")
    assert c.saved()["findings"] == []
    assert yaml.safe_load(c.legacy.read_bytes()) == {"chapters": {}}
    assert c.recover().status is OperationStatus.OK
    # Restage a legacy translation of the same chapter, then interrupt it.
    staged = c.root / "reports/runs/run-a/staging/chuong-0001-attempt-01-staged.txt"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_text(
        "# Chương 1 Tiêu đề\n\nNội dung thay thế cho chương này.\n", encoding="utf-8"
    )
    c.record = None
    c.interrupted_at("after_canonical")
    assert c.recover().status is OperationStatus.OK
    assert yaml.safe_load(c.sidecar.read_bytes()) == {"chapters": {}}
