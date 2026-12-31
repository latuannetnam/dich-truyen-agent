"""Tests for shared hybrid_factory wiring across start and resume."""

from pathlib import Path
import re
from uuid import uuid4

from dich_truyen_agent.models import (
    ApprovalScope,
    BookMetadata,
    BookState,
    ChapterCatalog,
    ChapterCatalogEntry,
    ChapterState,
    CheckpointType,
    CrawlReport,
    StageRecord,
    StageStatus,
)
from dich_truyen_agent.orchestrator.graph import build_orchestrator_graph
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
from dich_truyen_agent.orchestrator.runners.base import HarnessRunner
from dich_truyen_agent.storage import atomic_write_yaml, sha256_file
from dich_truyen_agent.checkpoints import approve_checkpoint
from tools.hybrid_benchmark.hy30.pipeline import make_factory


def _make_approved_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    (ws / "raw").mkdir(parents=True)
    (ws / "translations").mkdir(parents=True)
    (ws / "reports").mkdir(parents=True)
    (ws / "checkpoints").mkdir(parents=True)
    raw = ws / "raw" / "ch_0001.txt"
    raw.write_text("第一章 测试\n正文内容。", encoding="utf-8")
    (ws / "style.yaml").write_text("name: general\n", encoding="utf-8")
    (ws / "glossary.yaml").write_text(
        "schema_version: 1\nterms: {}\n", encoding="utf-8"
    )
    atomic_write_yaml(
        ws / "book.yaml",
        BookMetadata(
            book_slug="demo",
            title="Demo",
            translated_title="Demo",
            source_url="https://example.com/demo",
        ),
    )
    atomic_write_yaml(
        ws / "chapters.yaml",
        ChapterCatalog(
            schema_version=1,
            chapters=[
                ChapterCatalogEntry(
                    chapter_id=1,
                    slug="ch-1",
                    source_url="https://example.com/1",
                    original_title="第一章 测试",
                    raw_filename="ch_0001.txt",
                    translation_filename="ch_0001_vi.txt",
                )
            ],
        ),
    )
    atomic_write_yaml(
        ws / "state.yaml",
        BookState(
            schema_version=1,
            chapters=[
                ChapterState(
                    chapter_id=1,
                    raw=StageRecord(
                        status=StageStatus.COMPLETED,
                        canonical_path="raw/ch_0001.txt",
                        sha256=sha256_file(raw),
                    ),
                    translation=StageRecord(status=StageStatus.PENDING),
                )
            ],
        ),
    )
    atomic_write_yaml(
        ws / "reports" / "crawl.yaml",
        CrawlReport(
            schema_version=1,
            discovered_count=1,
            selected_count=1,
            completed_count=1,
            failed_count=0,
            max_chapters=0,
            scope=ApprovalScope.FULL,
            active_profile_source="test",
            blockers=[],
            warnings=[],
            chapter_lengths={},
            suspicious_residue_findings={},
            excerpts={},
        ),
    )
    approve_checkpoint(
        ws,
        CheckpointType.CRAWL_APPROVED,
        "reports/crawl.yaml",
        ["chapters.yaml", "reports/crawl.yaml", "raw/ch_0001.txt"],
        scope=ApprovalScope.FULL,
    )
    return ws


class _StubRunner(HarnessRunner):
    def run_task(self, *args, **kwargs):
        raise AssertionError("agy should not run in spy test")


def test_factory_forwards_runtime():
    def collect(**kw):
        return kw

    factory = make_factory(collect, "manager", "runner")
    got = factory(config="cfg", observer="obs")
    assert got["llama_runner"] == "runner"
    assert got["llama_manager"] == "manager" and got["observer"] == "obs"


def test_orchestrator_start_and_resume_forward_factory_and_observer(tmp_path):
    ws = _make_approved_workspace(tmp_path)
    calls: list[dict] = []
    marker = {"branch": "T", "mode": "H3"}

    def observer(*args, **kwargs):
        return None

    class SpyPipeline:
        def __init__(self, **kw):
            calls.append(kw)

        def run_translation_loop(self):
            if len(calls) == 1:
                return {
                    "status": "paused",
                    "phase": "translate",
                    "error_code": "quota_pause_weekly",
                    "error_message": "pause",
                }
            return {"status": "completed", "phase": "translate"}

    factory = make_factory(SpyPipeline, "mgr", "rnr", profile=marker)
    orch = BookOrchestrator(
        runner=_StubRunner(),
        hybrid_observer=observer,
        hybrid_factory=factory,
    )
    cfg = OrchestratorConfig(
        run_id=str(uuid4()),
        workspace_root=ws,
        engine="hybrid",
        requested_engine="hybrid",
        effective_engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v2",
        llama_url="http://127.0.0.1:1235",
        llama_autostart=False,
        start_at="translate",
        stop_after="translate",
        auto_approve=True,
    )
    out1 = orch.start(cfg)
    assert len(calls) == 1
    assert calls[0]["llama_manager"] == "mgr"
    assert calls[0]["llama_runner"] == "rnr"
    assert calls[0]["profile"] == marker
    assert calls[0]["observer"] is observer
    assert "streaming_qa_coordinator" in calls[0]

    # Resume on a fresh BookOrchestrator with the rebuilt factory.
    orch2 = BookOrchestrator(
        runner=_StubRunner(),
        hybrid_observer=observer,
        hybrid_factory=factory,
    )
    out2 = orch2.resume(ws)
    assert out1.status == "paused"
    assert out2.status == "completed"
    assert len(calls) == 2
    assert calls[1]["profile"] == marker
    assert calls[1]["observer"] is observer
    assert "streaming_qa_coordinator" in calls[1]


def test_default_none_factory_and_agy_never_invokes_factory(tmp_path):
    ws = _make_approved_workspace(tmp_path)
    called = False

    def spy_factory(**_kw):
        nonlocal called
        called = True
        raise AssertionError("factory must not be invoked for engine='agy'")

    from dich_truyen_agent.orchestrator.orchestrator import WorkspaceOps

    g = build_orchestrator_graph(
        WorkspaceOps(),
        _StubRunner(),
        config=OrchestratorConfig(workspace_root=ws, engine="agy"),
        hybrid_factory=None,
    )
    assert g is not None

    orch = BookOrchestrator(runner=_StubRunner(), hybrid_factory=spy_factory)
    out = orch.start(
        OrchestratorConfig(
            run_id=str(uuid4()),
            workspace_root=ws,
            engine="agy",
            requested_engine="agy",
            effective_engine="agy",
            hybrid_quality_profile="legacy",
            hybrid_quality_revision="legacy-v2112",
            start_at="translate",
            stop_after="translate",
            auto_approve=True,
        )
    )
    assert called is False
    assert out.status in {"blocked", "error", "paused", "completed"}


def test_src_has_no_tools_imports():
    src_root = Path(__file__).resolve().parents[2] / "src"
    pat = re.compile(r"^\s*(?:from\s+tools\b|import\s+tools\b)", re.MULTILINE)
    offenders = [
        str(p.relative_to(src_root))
        for p in src_root.rglob("*.py")
        if pat.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []
