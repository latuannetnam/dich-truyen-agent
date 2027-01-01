from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any

import pytest

from dich_truyen_agent.checkpoints import approve_full_crawl
from dich_truyen_agent.crawl_reports import build_crawl_report
from dich_truyen_agent.glossary import _load_glossary
from dich_truyen_agent.models import (
    BookGlossary,
    BookMetadata,
    BookState,
    ChapterCatalog,
    ChapterCatalogEntry,
    ChapterState,
    CrawlChapterProfile,
    CrawlIndexProfile,
    CrawlProfile,
    CrawlSettings,
    GlossaryConflict,
    GlossaryConflictReport,
    GlossaryTerm,
    StageRecord,
    StageStatus,
    TranslationStyle,
)
from dich_truyen_agent.orchestrator.attempts import AttemptJournal
from dich_truyen_agent.orchestrator.graph import build_orchestrator_graph
from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
from dich_truyen_agent.orchestrator.models import OrchestratorConfig, RunSummary
from dich_truyen_agent.orchestrator.quota import QuotaDecision
from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerCrashError,
    LlamaServerUnavailableError,
    LocalCompletionResult,
)
from dich_truyen_agent.orchestrator.tracer import ActivityTracer
from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.storage import atomic_write_yaml, sha256_file


def _setup_workspace(
    tmp_path: Path,
    chapters: dict[int, str],
    *,
    tone: str = "archaic",
    conflicts: list[GlossaryConflict] | None = None,
) -> Path:
    ws = tmp_path / "book"
    (ws / "raw").mkdir(parents=True)
    (ws / "translations").mkdir(parents=True)
    (ws / "staging").mkdir(parents=True)
    (ws / "reports").mkdir(parents=True)
    (ws / "checkpoints").mkdir(parents=True)
    atomic_write_yaml(
        ws / "book.yaml",
        BookMetadata(
            book_slug="book",
            source_url="https://example.com",
            title="Test",
            author="Author",
        ),
    )
    atomic_write_yaml(
        ws / "style.yaml",
        TranslationStyle(name="tien_hiep", description="desc", tone=tone),
    )
    atomic_write_yaml(
        ws / "glossary.yaml",
        BookGlossary(
            terms={
                "陈平安": GlossaryTerm(
                    translation="Trần Bình An",
                    category="character",
                    source="manual",
                    is_canonical=True,
                ),
                "剑气": GlossaryTerm(
                    translation="Kiếm Khí",
                    category="cultivation",
                    source="manual",
                    is_canonical=True,
                ),
                "青云宗": GlossaryTerm(
                    translation="Thanh Vân Tông", category="sect", source="manual"
                ),
                "长生": GlossaryTerm(
                    translation="Trường Sinh",
                    category="cultivation",
                    source="manual",
                    is_canonical=True,
                ),
            }
        ),
    )
    if conflicts:
        atomic_write_yaml(
            ws / "reports" / "glossary-conflicts.yaml",
            GlossaryConflictReport(conflicts=conflicts),
        )
    cat_entries = []
    st_entries = []
    for cid, text in chapters.items():
        rname = f"{cid:04d}-ch{cid}.txt"
        tname = f"{cid:04d}-ch{cid}.txt"
        rpath = ws / "raw" / rname
        rpath.write_text(text, encoding="utf-8")
        cat_entries.append(
            ChapterCatalogEntry(
                chapter_id=cid,
                slug=f"ch{cid}",
                source_url=f"https://example.com/{cid}",
                original_title=f"第{cid}章",
                raw_filename=rname,
                translation_filename=tname,
            )
        )
        st_entries.append(
            ChapterState(
                chapter_id=cid,
                raw=StageRecord(
                    status=StageStatus.COMPLETED,
                    canonical_path=f"raw/{rname}",
                    sha256=sha256_file(rpath),
                ),
            )
        )
    atomic_write_yaml(ws / "chapters.yaml", ChapterCatalog(chapters=cat_entries))
    atomic_write_yaml(ws / "state.yaml", BookState(chapters=st_entries))
    prof = CrawlProfile(
        domain="example.com",
        index=CrawlIndexProfile(chapter_link_selector="a"),
        chapter=CrawlChapterProfile(title_selector="h1", content_selector="#c"),
    )
    rep = build_crawl_report(ws, prof, CrawlSettings(max_chapters=0))
    approve_full_crawl(ws, rep)
    return ws


class _FakeManager:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0
        self.restarted = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1

    def restart(self) -> None:
        self.restarted += 1

    def __enter__(self) -> _FakeManager:
        self.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self.stop()


class _FakeLocalRunner:
    def __init__(
        self, translate_fn: Any, repair_fn: Any = None, glossary_fn: Any = None
    ) -> None:
        self.translate_fn = translate_fn
        self.repair_fn = repair_fn or (
            lambda **kw: (
                [],
                LocalCompletionResult(content="{}", wall_seconds=0.1),
            )
        )
        self.glossary_fn = glossary_fn or (
            lambda **kw: (
                {},
                [],
                LocalCompletionResult(content="{}", wall_seconds=0.1),
            )
        )

    def translate_text(self, **kw: Any) -> LocalCompletionResult:
        return self.translate_fn(**kw)

    def repair_lines(
        self, **kw: Any
    ) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
        return self.repair_fn(**kw)

    def extract_glossary_local(
        self, **kw: Any
    ) -> tuple[dict[str, Any], list[str], LocalCompletionResult]:
        return self.glossary_fn(**kw)


def _make_turn_result(
    *, context_tokens: int = 4000, usage: dict[str, int] | None = None
) -> Any:
    now = datetime.now(UTC)
    return type(
        "Res",
        (),
        {
            "exit_code": 0,
            "timed_out": False,
            "cancelled": False,
            "started_at": now,
            "ended_at": now,
            "failure_detail": None,
            "data": {
                "status": "SUCCESS",
                "context_tokens": context_tokens,
                "usage": usage or {"input_tokens": 100, "output_tokens": 50},
            },
        },
    )()


def _make_pipeline(
    ws: Path,
    cfg: OrchestratorConfig,
    manager: Any,
    local: Any,
    agy_runner: Any = None,
    quota_guard: Any = None,
) -> tuple[HybridTranslationPipeline, ActivityTracer, AttemptJournal]:
    run_dir = ws / "reports" / "runs" / cfg.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    summary = RunSummary(
        run_id=cfg.run_id,
        start_at="auto",
        stop_after="translate",
        selected_span=("auto", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
    )
    tracer = ActivityTracer(run_dir, summary)
    journal = AttemptJournal(run_dir / "attempts.json")
    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=ws,
        run_dir=run_dir,
        tracer=tracer,
        journal=journal,
        agy_runner=agy_runner,
        quota_guard=quota_guard,
        llama_manager=manager,
        llama_runner=local,
    )
    return pipe, tracer, journal


def test_circuit_breaker_pauses_after_3_consecutive_crashes(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    mgr = _FakeManager()

    def crash(**kw: Any) -> LocalCompletionResult:
        raise LlamaServerCrashError("boom")

    pipe, tracer, journal = _make_pipeline(ws, cfg, mgr, _FakeLocalRunner(crash))
    out = pipe.run_translation_loop()
    assert out["status"] == "paused"
    assert out["error_code"] == "llama_server_repeated_crash"
    assert mgr.started == 1
    assert mgr.restarted >= 1
    assert mgr.stopped >= 1
    assert journal.get_attempts(cfg.run_id, "chapter_1") == 0
    assert journal.get_attempts(cfg.run_id, 1) == 0
    assert tracer.summary.hybrid_summary["engine"] == "hybrid"


def test_local_single_shot_and_surgical_repair_promotes_without_agy(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    mgr = _FakeManager()
    local = _FakeLocalRunner(
        translate_fn=lambda **kw: LocalCompletionResult(
            content="# Chương 1: Mở\n\n" + "Trần Bình An 走. " + "Hắn bước đi. " * 40,
            wall_seconds=1.2,
            completion_tokens=200,
            decode_tok_per_s=60.0,
        ),
        repair_fn=lambda **kw: (
            [{"line": 3, "text": "Trần Bình An bước đi. " + "Hắn bước đi. " * 40}],
            LocalCompletionResult(content="{}", wall_seconds=0.3, completion_tokens=30),
        ),
    )
    pipe, tracer, journal = _make_pipeline(ws, cfg, mgr, local)
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    hs = tracer.summary.hybrid_summary
    assert hs["local_chapters_promoted"]["single_shot"] == 1
    assert hs["local_surgical_repairs"]["succeeded"] == 1
    assert journal.get_attempts(cfg.run_id, "chapter_1") == 1
    assert journal.get_attempts(cfg.run_id, 1) == 0
    assert (ws / "reports" / "runs" / cfg.run_id / "hybrid-chapters.jsonl").is_file()


def test_chunk_escalation_uses_lazy_warm_hydrogen_session(tmp_path: Path) -> None:
    raw = "\n\n".join(["陈平安剑气青云宗长生" + "走" * 3490, "陈平安" + "跑" * 3490])
    ws = _setup_workspace(tmp_path, {1: raw})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    calls = {"n": 0}

    def tr_fn(**kw: Any) -> LocalCompletionResult:
        calls["n"] += 1
        if calls["n"] == 1:
            return LocalCompletionResult(
                content="# Chương 1: Dài\n\n" + "Hắn đi rất nhanh. " * 300,
                wall_seconds=2.0,
                completion_tokens=1000,
                decode_tok_per_s=58.0,
            )
        return LocalCompletionResult(
            content="Trần Bình An bước đi. " * 400,
            wall_seconds=2.0,
            completion_tokens=1000,
            decode_tok_per_s=58.0,
        )

    esc_prompts: list[str] = []

    class _FakeEscSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            esc_prompts.append(prompt)
            for line in prompt.splitlines():
                if line.startswith("output_txt:"):
                    p = Path(line.split(":", 1)[1].strip())
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(
                        "# Chương 1: Dài\n\n"
                        + "Trần Bình An thi triển Kiếm Khí ở Thanh Vân Tông cầu Trường Sinh. "
                        * 120,
                        encoding="utf-8",
                    )
            return _make_turn_result(
                context_tokens=4000, usage={"input_tokens": 500, "output_tokens": 200}
            )

        def close(self) -> None:
            pass

    class _FakeAgy:
        def open_translation_session(self, **kw: Any) -> _FakeEscSession:
            return _FakeEscSession()

    mgr = _FakeManager()
    pipe, tracer, _ = _make_pipeline(
        ws, cfg, mgr, _FakeLocalRunner(tr_fn), agy_runner=_FakeAgy()
    )
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    assert len(esc_prompts) == 1
    assert tracer.summary.hybrid_summary["local_chunks"]["escalated_to_agy"] == 1
    assert tracer.summary.hybrid_summary["agy_chapters_routed"]["chunk_escalated"] == 1
    agy_invs = [
        inv
        for inv in tracer.summary.invocations
        if inv.get("phase") == "chunk_escalation"
    ]
    assert len(agy_invs) == 1
    assert agy_invs[0]["backend"] == "agy"


def test_5h_quota_floor_continues_premined_local_chapter_then_waits_for_agy(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(
        tmp_path, {1: "陈平安" + "走" * 250, 2: "陈平安" + "跑" * 250}
    )
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="agy",
        hybrid_glossary_window_chapters=1,
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    run_dir = ws / "reports" / "runs" / cfg.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "glossary-windows.json").write_text(
        json.dumps([{"start_ch": 1, "end_ch": 1, "candidates_sent": 0}]),
        encoding="utf-8",
    )

    class _LowQuotaGuard:
        floor_5h = 0.10
        floor_weekly = 0.10

        def probe(self) -> Any:
            return type("Snap", (), {"model_dump": lambda self, mode="json": {}})()

        def evaluate(self, snapshot: Any, model: str | None = None) -> QuotaDecision:
            return QuotaDecision(
                action="wait_5h",
                error_code="quota_5h_floor",
                reason="5h quota low",
            )

    mgr = _FakeManager()
    local = _FakeLocalRunner(
        translate_fn=lambda **kw: LocalCompletionResult(
            content="# Chương 1: Mở\n\n" + "Trần Bình An bước đi. " * 40,
            wall_seconds=1.0,
            completion_tokens=150,
            decode_tok_per_s=60.0,
        )
    )
    pipe, tracer, _ = _make_pipeline(ws, cfg, mgr, local, quota_guard=_LowQuotaGuard())
    out = pipe.run_translation_loop()
    assert tracer.summary.hybrid_summary["local_chapters_promoted"]["single_shot"] == 1
    assert out["status"] == "quota_wait_5h"
    assert mgr.started == 1
    assert mgr.stopped >= 1


def test_rejected_alias_is_not_accepted_and_escalates(tmp_path: Path) -> None:
    ws = _setup_workspace(
        tmp_path,
        {1: "陈平安" + "走" * 250},
        conflicts=[
            GlossaryConflict(
                term="陈平安",
                existing_translation="Trần Bình An",
                existing_source="manual",
                proposed_translation="Trần Bình Yên",
                proposed_source="chapter_1_proposal",
                chapter_id=1,
            )
        ],
    )
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    esc_called = {"n": 0}

    class _FakeEscSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            esc_called["n"] += 1
            for line in prompt.splitlines():
                if line.startswith("output_txt:"):
                    p = Path(line.split(":", 1)[1].strip())
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(
                        "# Chương 1: Mở\n\n" + "Trần Bình An bước đi. " * 40,
                        encoding="utf-8",
                    )
            return _make_turn_result()

        def close(self) -> None:
            pass

    class _FakeAgy:
        def open_translation_session(self, **kw: Any) -> _FakeEscSession:
            return _FakeEscSession()

    mgr = _FakeManager()
    # 0 missing terms, valid length ratio, 0 CJK, balanced quotes, BUT uses rejected alias
    local = _FakeLocalRunner(
        translate_fn=lambda **kw: LocalCompletionResult(
            content="# Chương 1: Mở\n\nTrần Bình An và Trần Bình Yên. "
            + "Hắn bước đi. " * 40,
            wall_seconds=1.0,
            completion_tokens=150,
            decode_tok_per_s=60.0,
        )
    )
    pipe, tracer, _ = _make_pipeline(ws, cfg, mgr, local, agy_runner=_FakeAgy())
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    assert esc_called["n"] == 1
    assert tracer.summary.hybrid_summary["local_surgical_repairs"]["attempted"] == 1
    assert tracer.summary.hybrid_summary["local_surgical_repairs"]["succeeded"] == 0
    assert tracer.summary.hybrid_summary["local_chunks"]["escalated_to_agy"] == 1


def test_residual_modern_pronoun_repairs_locally_without_escalating(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250}, tone="archaic")
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    esc_called = {"n": 0}
    repair_called = {"n": 0}

    class _FakeEscSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            esc_called["n"] += 1
            return _make_turn_result()

        def close(self) -> None:
            pass

    class _FakeAgy:
        def open_translation_session(self, **kw: Any) -> _FakeEscSession:
            return _FakeEscSession()

    def rep_fn(**kw: Any) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
        repair_called["n"] += 1
        return [], LocalCompletionResult(content="{}", wall_seconds=0.1)

    mgr = _FakeManager()
    local = _FakeLocalRunner(
        translate_fn=lambda **kw: LocalCompletionResult(
            content="# Chương 1: Mở\n\n"
            + "Trần Bình An nhìn anh ta rời đi. "
            + "Hắn bước đi. " * 40,
            wall_seconds=1.0,
            completion_tokens=150,
            decode_tok_per_s=60.0,
        ),
        repair_fn=rep_fn,
    )
    pipe, tracer, _ = _make_pipeline(ws, cfg, mgr, local, agy_runner=_FakeAgy())
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    assert repair_called["n"] == 1
    assert esc_called["n"] == 0
    assert tracer.summary.hybrid_summary["local_surgical_repairs"]["succeeded"] == 1
    assert tracer.summary.hybrid_summary["local_chunks"]["escalated_to_agy"] == 0


def test_chunk_cjk_quotes_normalized_before_verification(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    repair_called = {"n": 0}

    def rep_fn(**kw: Any) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
        repair_called["n"] += 1
        return [], LocalCompletionResult(content="{}", wall_seconds=0.1)

    mgr = _FakeManager()
    # Balanced CJK corner quotes + straight quotes should normalize to curly quotes cleanly
    local = _FakeLocalRunner(
        translate_fn=lambda **kw: LocalCompletionResult(
            content="# Chương 1: Mở\n\n"
            + 'Trần Bình An nói: 「Ta đi đây.」 "Đúng vậy." '
            + "Hắn bước đi. " * 40,
            wall_seconds=1.0,
            completion_tokens=150,
            decode_tok_per_s=60.0,
        ),
        repair_fn=rep_fn,
    )
    pipe, tracer, _ = _make_pipeline(ws, cfg, mgr, local)
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    assert repair_called["n"] == 0
    promoted = (ws / "translations" / "0001-ch1.txt").read_text(encoding="utf-8")
    assert "“Ta đi đây.”" in promoted
    assert "“Đúng vậy.”" in promoted
    assert tracer.summary.hybrid_summary["local_chapters_promoted"]["single_shot"] == 1


def test_agy_seed_materializes_glossary_context_and_skips_llama_start(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=1,
        hybrid_glossary_mode="off",
        stop_after="translate",
    )
    seen_prompts: list[str] = []
    gctx_exists_during_turn: list[bool] = []

    class _FakeSeedSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            seen_prompts.append(prompt)
            for line in prompt.splitlines():
                if line.startswith("glossary_context_path:"):
                    val = line.split(":", 1)[1].strip()
                    gctx_exists_during_turn.append(
                        val != "null" and Path(val).is_file()
                    )
                if line.startswith("staged_txt:"):
                    p = Path(line.split(":", 1)[1].strip())
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(
                        "# Chương 1: Mở\n\n" + "Trần Bình An bước đi. " * 40,
                        encoding="utf-8",
                    )
            return _make_turn_result(
                context_tokens=2000, usage={"input_tokens": 300, "output_tokens": 120}
            )

        def close(self) -> None:
            pass

    class _FakeAgy:
        def open_translation_session(self, **kw: Any) -> _FakeSeedSession:
            return _FakeSeedSession()

    mgr = _FakeManager()
    local = _FakeLocalRunner(
        translate_fn=lambda **kw: (_ for _ in ()).throw(
            AssertionError("llama should not translate seed chapter")
        )
    )
    pipe, tracer, _ = _make_pipeline(ws, cfg, mgr, local, agy_runner=_FakeAgy())
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    # Lazy start: seed-only run never starts GPU llama-server
    assert mgr.started == 0
    assert mgr.stopped == 1
    assert len(seen_prompts) == 1
    gctx_line = next(
        line
        for line in seen_prompts[0].splitlines()
        if line.startswith("glossary_context_path:")
    )
    gctx_val = gctx_line.split(":", 1)[1].strip()
    assert gctx_val != "null"
    assert gctx_exists_during_turn == [True]
    ch_invs = [
        inv
        for inv in tracer.summary.invocations
        if inv.get("phase") == "chapter_translation" and inv.get("backend") == "agy"
    ]
    assert len(ch_invs) == 1
    assert ch_invs[0]["status"] == "promoted"


def test_maybe_mine_window_skips_extreme_length_and_records_telemetry(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(
        tmp_path,
        {
            1: "陈平安" + "走" * 250,
            2: "青云宗" + "长" * 600,  # exceeds hybrid_max_local_cjk=400
            3: "剑气青云宗" + "跑" * 250,
        },
    )
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="agy",
        hybrid_glossary_window_chapters=2,
        hybrid_max_local_cjk=400,
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    mining_prompts: list[str] = []

    class _FakeMineSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            mining_prompts.append(prompt)
            for line in prompt.splitlines():
                if line.startswith("output_yaml:"):
                    p = Path(line.split(":", 1)[1].strip())
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text("accepted: {}\nrejected: []\n", encoding="utf-8")
            return _make_turn_result(
                context_tokens=1500, usage={"input_tokens": 200, "output_tokens": 60}
            )

        def close(self) -> None:
            pass

    class _FakeAgy:
        def open_translation_session(self, **kw: Any) -> _FakeMineSession:
            return _FakeMineSession()

    mgr = _FakeManager()
    pipe, tracer, _ = _make_pipeline(
        ws,
        cfg,
        mgr,
        _FakeLocalRunner(
            translate_fn=lambda **kw: LocalCompletionResult(
                content="# Chương 1: Mở\n\nTrần Bình An bước đi.",
                wall_seconds=0.5,
            )
        ),
        agy_runner=_FakeAgy(),
    )
    import dich_truyen_agent.orchestrator.hybrid as hybrid_mod

    captured_ids: list[int] = []
    orig_mine = hybrid_mod.PreWindowGlossaryMiner.mine_window

    def spy_mine(
        self: Any, *, chapter_ids: list[int], raw_paths: list[Path], **kw: Any
    ) -> dict[str, int]:
        captured_ids.extend(chapter_ids)
        # Inject one synthetic candidate by ensuring extract sees a term via callback check
        return orig_mine(self, chapter_ids=chapter_ids, raw_paths=raw_paths, **kw)

    monkeypatch_orig = hybrid_mod.PreWindowGlossaryMiner.mine_window
    hybrid_mod.PreWindowGlossaryMiner.mine_window = spy_mine  # type: ignore[method-assign]
    try:
        catalog = __import__(
            "dich_truyen_agent.storage", fromlist=["load_yaml_model"]
        ).load_yaml_model(workspace_paths(ws.parent, ws.name).chapters, ChapterCatalog)
        bstate = __import__(
            "dich_truyen_agent.storage", fromlist=["load_yaml_model"]
        ).load_yaml_model(workspace_paths(ws.parent, ws.name).state, BookState)
        stop = pipe._maybe_mine_window(catalog, bstate, 1)
    finally:
        hybrid_mod.PreWindowGlossaryMiner.mine_window = monkeypatch_orig  # type: ignore[method-assign]

    assert stop is None
    assert captured_ids == [1, 3]
    # Also verify telemetry hook directly with non-empty candidates
    ws2 = _setup_workspace(tmp_path / "m2", {1: "李青云来到青云山。" * 3})
    cfg2 = OrchestratorConfig(
        workspace_root=ws2,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="agy",
        hybrid_glossary_window_chapters=1,
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    pipe2, tracer2, _ = _make_pipeline(
        ws2,
        cfg2,
        _FakeManager(),
        _FakeLocalRunner(lambda **kw: None),
        agy_runner=_FakeAgy(),
    )
    cat2 = __import__(
        "dich_truyen_agent.storage", fromlist=["load_yaml_model"]
    ).load_yaml_model(workspace_paths(ws2.parent, ws2.name).chapters, ChapterCatalog)
    st2 = __import__(
        "dich_truyen_agent.storage", fromlist=["load_yaml_model"]
    ).load_yaml_model(workspace_paths(ws2.parent, ws2.name).state, BookState)
    assert pipe2._maybe_mine_window(cat2, st2, 1) is None
    mine_invs = [
        inv
        for inv in tracer2.summary.invocations
        if inv.get("phase") == "glossary_mining"
    ]
    assert len(mine_invs) == 1
    assert mine_invs[0]["backend"] == "agy"


def test_mine_local_chapter_glossary_clears_cache(
    tmp_path: Path, monkeypatch: Any
) -> None:
    ws = _setup_workspace(tmp_path, {1: "李青云来到青云山，李青云拜入青云山。"})
    paths = workspace_paths(ws.parent, ws.name)
    # Prime stat-keyed cache
    assert "李青云" not in _load_glossary(paths).terms

    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="local",
        stop_after="translate",
    )
    events: list[str] = []
    import dich_truyen_agent.orchestrator.hybrid as hybrid_mod

    orig_write = hybrid_mod.atomic_write_yaml
    orig_clear = hybrid_mod.clear_glossary_caches

    def spy_write(path: Path, model: Any) -> Any:
        events.append("write_yaml")
        return orig_write(path, model)

    def spy_clear() -> None:
        events.append("clear_cache")
        orig_clear()

    monkeypatch.setattr(hybrid_mod, "atomic_write_yaml", spy_write)
    monkeypatch.setattr(hybrid_mod, "clear_glossary_caches", spy_clear)

    local = _FakeLocalRunner(
        translate_fn=lambda **kw: LocalCompletionResult(content="", wall_seconds=0.1),
        glossary_fn=lambda **kw: (
            {
                "李青云": GlossaryTerm(
                    translation="Lý Thanh Vân",
                    category="character",
                    source="chapter_1_proposal",
                    is_canonical=False,
                )
            },
            [],
            LocalCompletionResult(content="{}", wall_seconds=0.2),
        ),
    )
    pipe, _, _ = _make_pipeline(ws, cfg, _FakeManager(), local)
    pipe._mine_local_chapter_glossary(1, "李青云来到青云山，李青云拜入青云山。")
    assert events == ["write_yaml", "clear_cache"]
    assert "李青云" in _load_glossary(paths).terms


def test_graph_translate_node_dispatches_hybrid_engine(
    tmp_path: Path, monkeypatch: Any
) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    atomic_write_yaml(
        ws / "book.yaml",
        BookMetadata(
            book_slug="book",
            source_url="https://example.com",
            title="Test",
            author="Author",
            translated_title="Thử",
            translated_author="Tác Giả",
        ),
    )
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        start_at="translate",
        stop_after="translate",
    )
    called: dict[str, Any] = {}

    import dich_truyen_agent.orchestrator.hybrid as hybrid_mod

    def fake_run_loop(self: HybridTranslationPipeline) -> dict[str, Any]:
        called["engine"] = self.config.engine
        return {"status": "completed", "phase": "translate"}

    monkeypatch.setattr(
        hybrid_mod.HybridTranslationPipeline, "run_translation_loop", fake_run_loop
    )

    class _DummyRunner:
        pass

    graph = build_orchestrator_graph(
        ops=WorkspaceOps(),
        runner=_DummyRunner(),  # type: ignore[arg-type]
        config=cfg,
    )
    run_dir = ws / "reports" / "runs" / cfg.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    result = graph.invoke(
        {
            "run_id": cfg.run_id,
            "workspace_root": str(ws),
            "run_dir": str(run_dir),
            "start_at": "translate",
            "stop_after": "translate",
            "phase": "translate",
            "status": "running",
        },
        config={"configurable": {"thread_id": cfg.run_id}},
    )
    assert called["engine"] == "hybrid"
    assert result["status"] == "completed"


def test_escalate_chunk_unlinks_stale_out_txt_and_resets_session(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
    )
    run_dir = ws / "reports" / "runs" / cfg.run_id
    out_txt = run_dir / "staging" / "chuong-0001-chunk-00-staged.txt"
    out_txt.parent.mkdir(parents=True, exist_ok=True)
    out_txt.write_text("STALE OLD CHUNK", encoding="utf-8")

    closed = {"n": 0}
    seen_exists_before_write: list[bool] = []

    class _FakeFailingEscSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            seen_exists_before_write.append(out_txt.is_file())
            # Simulate a failed turn that leaves out_txt untouched
            now = datetime.now(UTC)
            return type(
                "Res",
                (),
                {
                    "exit_code": 1,
                    "timed_out": False,
                    "cancelled": False,
                    "started_at": now,
                    "ended_at": now,
                    "failure_detail": "turn failed",
                    "data": {"status": "ERROR"},
                },
            )()

        def close(self) -> None:
            closed["n"] += 1

    class _FakeEmptyEscSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            out_txt.write_text("   \n  ", encoding="utf-8")
            return _make_turn_result()

        def close(self) -> None:
            closed["n"] += 1

    sessions = [_FakeFailingEscSession(), _FakeEmptyEscSession()]

    class _FakeAgy:
        def open_translation_session(self, **kw: Any) -> Any:
            return sessions.pop(0)

    pipe, _, _ = _make_pipeline(
        ws,
        cfg,
        _FakeManager(),
        _FakeLocalRunner(
            lambda **kw: LocalCompletionResult(content="", wall_seconds=0.1)
        ),
        agy_runner=_FakeAgy(),
    )
    text, stop = pipe._escalate_chunk_to_agy(
        chapter_id=1,
        chunk_idx=0,
        raw_chunk="陈平安",
        glossary_yaml="",
        prev_tail_text="",
        is_continuation=False,
    )
    assert (text, stop) == (None, None)
    assert seen_exists_before_write == [False]
    assert not out_txt.is_file()
    assert closed["n"] == 1
    assert pipe._esc_session is None

    # Empty/whitespace output is also rejected and resets the session
    text2, stop2 = pipe._escalate_chunk_to_agy(
        chapter_id=1,
        chunk_idx=0,
        raw_chunk="陈平安",
        glossary_yaml="",
        prev_tail_text="",
        is_continuation=False,
    )
    assert (text2, stop2) == (None, None)
    assert not out_txt.is_file()
    assert closed["n"] == 2
    assert pipe._esc_session is None


def test_translate_full_chapter_via_agy_unlinks_stale_staging_and_checks_timeout(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=1,
        max_chapter_attempts=1,
        hybrid_glossary_mode="off",
        stop_after="translate",
    )
    run_staging = ws / "reports" / "runs" / cfg.run_id / "staging"
    run_staging.mkdir(parents=True, exist_ok=True)
    stale_txt = run_staging / "chuong-0001-attempt-01-staged.txt"
    stale_yaml = run_staging / "chuong-0001-attempt-01-proposals.yaml"
    stale_txt.write_text("# Chương 1: Cũ\n\nNội dung cũ.", encoding="utf-8")
    stale_yaml.write_text("old: {translation: cũ}\n", encoding="utf-8")

    saw_stale: list[tuple[bool, bool]] = []

    class _FakeTimeoutAgy:
        def open_translation_session(self, **kw: Any) -> Any:
            return self

        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            saw_stale.append((stale_txt.is_file(), stale_yaml.is_file()))
            stale_txt.write_text(
                "# Chương 1: Mới\n\n" + "Trần Bình An bước đi. " * 40,
                encoding="utf-8",
            )
            now = datetime.now(UTC)
            return type(
                "Res",
                (),
                {
                    "exit_code": 0,
                    "timed_out": True,
                    "cancelled": False,
                    "started_at": now,
                    "ended_at": now,
                    "failure_detail": "timed out",
                    "data": {"status": "ERROR"},
                },
            )()

        def close(self) -> None:
            pass

    pipe, _, journal = _make_pipeline(
        ws,
        cfg,
        _FakeManager(),
        _FakeLocalRunner(
            lambda **kw: LocalCompletionResult(content="", wall_seconds=0.1)
        ),
        agy_runner=_FakeTimeoutAgy(),
    )
    ok, stop = pipe._translate_full_chapter_via_agy(
        chapter_id=1,
        work_data={
            "original_title": "第1章",
            "raw_path": str(ws / "raw" / "0001-ch1.txt"),
            "style_path": str(ws / "style.yaml"),
        },
        is_seed=True,
        is_extreme=False,
        snapshot_interval=50,
    )
    assert not ok
    assert stop is not None and stop["status"] == "blocked"
    assert saw_stale == [(False, False)]
    assert not (ws / "translations" / "0001-ch1.txt").is_file()
    assert journal.get_attempts(cfg.run_id, "chapter_1") == 1


def test_crash_breaker_stops_immediately_when_restart_fails(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )

    class _CrashRestartManager(_FakeManager):
        def restart(self) -> None:
            self.restarted += 1
            raise LlamaServerCrashError("restart exploded")

    calls_a = {"n": 0}

    def crash_a(**kw: Any) -> LocalCompletionResult:
        calls_a["n"] += 1
        raise LlamaServerCrashError("boom")

    mgr_a = _CrashRestartManager()
    pipe_a, _, journal_a = _make_pipeline(ws, cfg, mgr_a, _FakeLocalRunner(crash_a))
    out_a = pipe_a.run_translation_loop()
    assert out_a["status"] == "paused"
    assert out_a["error_code"] == "llama_server_repeated_crash"
    assert calls_a["n"] == 1
    assert mgr_a.restarted == 1
    assert journal_a.get_attempts(cfg.run_id, "chapter_1") == 0

    class _UnavailableRestartManager(_FakeManager):
        def restart(self) -> None:
            self.restarted += 1
            raise LlamaServerUnavailableError("binary vanished")

    calls_b = {"n": 0}

    def crash_b(**kw: Any) -> LocalCompletionResult:
        calls_b["n"] += 1
        raise LlamaServerCrashError("boom")

    ws_b = _setup_workspace(tmp_path / "b", {1: "陈平安" + "走" * 250})
    cfg_b = OrchestratorConfig(
        workspace_root=ws_b,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    mgr_b = _UnavailableRestartManager()
    pipe_b, _, _ = _make_pipeline(ws_b, cfg_b, mgr_b, _FakeLocalRunner(crash_b))
    out_b = pipe_b.run_translation_loop()
    assert out_b["status"] == "blocked"
    assert out_b["error_code"] == "llama_server_unavailable"
    assert calls_b["n"] == 1
    assert mgr_b.restarted == 1


def test_cli_allows_engine_override_on_resume_and_orchestrator_switches_both_ways(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dich_truyen_agent import cli
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.models import RunOutcome

    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    captured: dict[str, Any] = {}

    class _FakeOrch:
        def resume(
            self,
            workspace_root: Path,
            decision: str | None = None,
            *,
            engine_override: str | None = None,
            hybrid_overrides: dict[str, Any] | None = None,
        ) -> RunOutcome:
            captured["engine_override"] = engine_override
            captured["hybrid_overrides"] = hybrid_overrides
            return RunOutcome(
                status="completed",
                run_id="00000000-0000-0000-0000-000000000001",
                selected_span=("auto", "export"),
                current_phase="export",
                exit_code=0,
            )

    monkeypatch.setattr(cli, "BookOrchestrator", lambda: _FakeOrch())
    args = cli.build_parser().parse_args(
        [
            "orchestrate",
            "--workspace",
            str(ws),
            "--resume",
            "--engine",
            "hybrid",
            "--hybrid-glossary-mode",
            "local",
            "--llama-n-cpu-moe",
            "15",
            "--llama-no-autostart",
        ]
    )
    out = cli.run_orchestrate(args)
    assert out.exit_code == 0
    assert captured["engine_override"] == "hybrid"
    assert captured["hybrid_overrides"]["hybrid_glossary_mode"] == "local"
    assert captured["hybrid_overrides"]["llama_n_cpu_moe"] == 15
    assert captured["hybrid_overrides"]["llama_autostart"] is False

    # Now test real BookOrchestrator.resume() policy rewrite & engine_switches audit
    orch = BookOrchestrator()
    run_id = "11111111-1111-1111-1111-111111111111"
    run_dir = ws / "reports" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    orch._save_manifest(
        ws,
        {
            "current_run_id": run_id,
            "status": "paused",
            "start_at": "translate",
            "stop_after": "translate",
            "selected_span": ["translate", "translate"],
        },
    )
    # Create minimal paused checkpoint & summary
    summary = RunSummary(
        run_id=run_id,
        status="paused",
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
        run_policy={"engine": "agy"},
    )
    (run_dir / "run_summary.json").write_text(
        summary.model_dump_json(indent=2), encoding="utf-8"
    )
    import sqlite3

    sqlite3.connect(str(run_dir / "checkpoint.sqlite")).close()

    monkeypatch.setattr(
        "dich_truyen_agent.orchestrator.orchestrator.GraphRunner",
        lambda **kw: type(
            "GR",
            (),
            {
                "graph": type(
                    "G",
                    (),
                    {"get_state": lambda self, cfg: type("S", (), {"tasks": []})()},
                )(),
                "run": lambda self, resume_decision=None: RunOutcome(
                    status="paused",
                    run_id=run_id,
                    selected_span=("translate", "translate"),
                    current_phase="translate",
                    exit_code=2,
                ),
            },
        )(),
    )

    summary_file = run_dir / "run_summary.json"
    monkeypatch.setenv("DICH_TRUYEN_HYBRID_QUALITY_PROFILE", "balanced")
    orch.resume(ws)
    decoded = json.loads(summary_file.read_text())
    assert decoded["run_policy"]["hybrid_quality_revision"] == "legacy-v2112"
    assert not decoded["run_policy"]["hybrid_chunk_target_explicit"]
    decoded["run_policy"]["hybrid_quality_revision"] = "future-v9"
    summary_file.write_text(json.dumps(decoded))
    bad = orch.resume(ws)
    assert bad.exit_code == 3 and "--hybrid-quality-profile" in bad.error_message
    assert json.loads(summary_file.read_text()) == decoded

    # agy -> hybrid
    orch.resume(
        ws,
        engine_override="hybrid",
        hybrid_overrides={
            "hybrid_glossary_mode": "off",
            "hybrid_chunk_target_cjk": 4000,
            "hybrid_quality_profile": "balanced",
            "llama_lora": "none",
            "llama_mtp_model": "none",
        },
    )
    saved = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert saved["run_policy"]["engine"] == "hybrid"
    assert saved["run_policy"]["hybrid_glossary_mode"] == "off"
    assert saved["hybrid_summary"]["engine_switches"][-1]["from_engine"] == "agy"
    assert saved["hybrid_summary"]["engine_switches"][-1]["to_engine"] == "hybrid"

    # hybrid -> agy
    orch.resume(ws, engine_override="agy")
    saved2 = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert saved2["run_policy"]["engine"] == "agy"
    assert saved2["hybrid_summary"]["engine_switches"][-1]["from_engine"] == "hybrid"
    assert saved2["hybrid_summary"]["engine_switches"][-1]["to_engine"] == "agy"

    monkeypatch.setenv("DICH_TRUYEN_HYBRID_QUALITY_PROFILE", "invalid")
    monkeypatch.setenv("DICH_TRUYEN_HYBRID_CHUNK_THRESHOLD", "bad")
    orch.resume(ws, engine_override="hybrid")
    again = json.loads((run_dir / "run_summary.json").read_text())
    policy = again["run_policy"]
    assert policy["hybrid_quality_revision"] == "balanced-v1"
    assert (
        policy["hybrid_chunk_target_explicit"]
        and not policy["hybrid_chunk_threshold_explicit"]
    )
    assert policy["llama_lora_disabled"] and policy["llama_mtp_disabled"]
    assert len(again["hybrid_summary"]["engine_switches"]) == 3


def test_resume_switch_env_fallback_and_tracer_preserves_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from dich_truyen_agent.orchestrator.models import RunOutcome
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "pyproject.toml").write_text("[project]\nname='t'\n", encoding="utf-8")
    (proj / ".env").write_text(
        "\n".join(
            [
                "DICH_TRUYEN_LLAMA_BIN=/ssd/llama-server",
                "DICH_TRUYEN_LLAMA_MODEL=/ssd/model.gguf",
                "DICH_TRUYEN_LLAMA_MTP_MODEL=/ssd/mtp.gguf",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    for key in (
        "DICH_TRUYEN_LLAMA_BIN",
        "DICH_TRUYEN_LLAMA_MODEL",
        "DICH_TRUYEN_LLAMA_MTP_MODEL",
        "DICH_TRUYEN_LLAMA_URL",
    ):
        monkeypatch.delenv(key, raising=False)

    ws = _setup_workspace(proj, {1: "陈平安" + "走" * 250, 2: "陈平安" + "跑" * 250})
    # Mark chapter 1 translation completed to verify completed_chapters audit
    st_path = ws / "state.yaml"
    from dich_truyen_agent.storage import load_yaml_model

    st = load_yaml_model(st_path, BookState)
    tpath = ws / "translations" / "0001-ch1.txt"
    tpath.write_text("# Chương 1\n\nTrần Bình An bước đi.\n", encoding="utf-8")
    st.chapters[0].translation = StageRecord(
        status=StageStatus.COMPLETED,
        canonical_path="translations/0001-ch1.txt",
        sha256=sha256_file(tpath),
    )
    atomic_write_yaml(st_path, st)

    orch = BookOrchestrator()
    run_id = "22222222-2222-2222-2222-222222222222"
    run_dir = ws / "reports" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    orch._save_manifest(
        ws,
        {
            "current_run_id": run_id,
            "status": "paused",
            "start_at": "translate",
            "stop_after": "translate",
            "selected_span": ["translate", "translate"],
        },
    )
    summary = RunSummary(
        run_id=run_id,
        status="paused",
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
        run_policy={"engine": "agy"},
    )
    (run_dir / "run_summary.json").write_text(
        summary.model_dump_json(indent=2), encoding="utf-8"
    )
    conn = sqlite3.connect(str(run_dir / "checkpoint.sqlite"))
    conn.close()

    captured_cfg: dict[str, Any] = {}

    def _fake_graph_runner(**kw: Any) -> Any:
        captured_cfg["config"] = kw["config"]
        tracer = kw["tracer"]

        def _run(resume_decision: Any = None) -> RunOutcome:
            # Simulate GraphRunner flushing tracer summary; must NOT clobber policy/switches
            assert tracer is not None
            tracer.write_summary()
            return RunOutcome(
                status="paused",
                run_id=run_id,
                selected_span=("translate", "translate"),
                current_phase="translate",
                exit_code=2,
            )

        return type(
            "GR",
            (),
            {
                "graph": type(
                    "G",
                    (),
                    {"get_state": lambda self, cfg: type("S", (), {"tasks": []})()},
                )(),
                "run": _run,
            },
        )()

    monkeypatch.setattr(
        "dich_truyen_agent.orchestrator.orchestrator.GraphRunner",
        _fake_graph_runner,
    )

    orch.resume(
        ws,
        engine_override="hybrid",
        hybrid_overrides={"hybrid_glossary_mode": "local"},
    )
    assert captured_cfg["config"].llama_bin == "/ssd/llama-server"
    assert captured_cfg["config"].llama_model == "/ssd/model.gguf"
    assert captured_cfg["config"].llama_mtp_model == "/ssd/mtp.gguf"

    saved = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert saved["run_policy"]["engine"] == "hybrid"
    assert saved["run_policy"]["llama_bin"] == "/ssd/llama-server"
    assert saved["run_policy"]["llama_model"] == "/ssd/model.gguf"
    assert saved["run_policy"]["llama_mtp_model"] == "/ssd/mtp.gguf"
    assert saved["run_policy"]["hybrid_glossary_mode"] == "local"
    assert saved["hybrid_summary"]["engine"] == "hybrid"
    assert len(saved["hybrid_summary"]["engine_switches"]) == 1
    sw = saved["hybrid_summary"]["engine_switches"][0]
    assert sw["from_engine"] == "agy"
    assert sw["to_engine"] == "hybrid"
    assert sw["completed_chapters"] == 1
    assert sw["overrides"] == {
        "engine": "hybrid",
        "hybrid_glossary_mode": "local",
    }

    # Same-engine hybrid resume with unset llama paths also falls back to .env
    saved["run_policy"]["llama_bin"] = None
    saved["run_policy"]["llama_model"] = None
    saved["run_policy"]["llama_mtp_model"] = None
    (run_dir / "run_summary.json").write_text(json.dumps(saved), encoding="utf-8")
    orch.resume(ws)
    assert captured_cfg["config"].llama_bin == "/ssd/llama-server"
    assert captured_cfg["config"].llama_model == "/ssd/model.gguf"
    assert captured_cfg["config"].llama_mtp_model == "/ssd/mtp.gguf"


def test_cli_start_resolves_hybrid_flags_and_all_resume_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dich_truyen_agent import cli
    from dich_truyen_agent.orchestrator.models import RunOutcome

    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    captured: dict[str, Any] = {}

    class _FakeOrch:
        def start(self, config: OrchestratorConfig) -> RunOutcome:
            captured["config"] = config
            return RunOutcome(
                status="completed",
                run_id="00000000-0000-0000-0000-000000000010",
                selected_span=("auto", "export"),
                current_phase="export",
                exit_code=0,
            )

        def resume(
            self,
            workspace_root: Path,
            decision: str | None = None,
            *,
            engine_override: str | None = None,
            hybrid_overrides: dict[str, Any] | None = None,
        ) -> RunOutcome:
            captured["engine_override"] = engine_override
            captured["hybrid_overrides"] = hybrid_overrides
            return RunOutcome(
                status="completed",
                run_id="00000000-0000-0000-0000-000000000011",
                selected_span=("auto", "export"),
                current_phase="export",
                exit_code=0,
            )

    monkeypatch.setattr(cli, "BookOrchestrator", lambda: _FakeOrch())
    env_file = tmp_path / ".env"
    env_file.write_text("DICH_TRUYEN_LLAMA_BIN=/env/llama\n", encoding="utf-8")
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    for key in (
        "DICH_TRUYEN_ENGINE",
        "DICH_TRUYEN_LLAMA_URL",
        "DICH_TRUYEN_LLAMA_BIN",
        "DICH_TRUYEN_LLAMA_MODEL",
        "DICH_TRUYEN_LLAMA_MTP_MODEL",
        "DICH_TRUYEN_LLAMA_N_CPU_MOE",
        "DICH_TRUYEN_LLAMA_AUTOSTART",
        "DICH_TRUYEN_HYBRID_CHUNK_THRESHOLD",
        "DICH_TRUYEN_HYBRID_CHUNK_TARGET",
        "DICH_TRUYEN_HYBRID_MAX_LOCAL_CJK",
        "DICH_TRUYEN_HYBRID_GLOSSARY_MODE",
        "DICH_TRUYEN_HYBRID_GLOSSARY_WINDOW_CHAPTERS",
        "DICH_TRUYEN_HYBRID_GLOSSARY_BATCH_CANDIDATES",
    ):
        monkeypatch.delenv(key, raising=False)

    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(
            ["orchestrate", "--hybrid-quality-profile", "wrong"]
        )
    start_args = cli.build_parser().parse_args(
        [
            "orchestrate",
            "--workspace",
            str(ws),
            "--hybrid-quality-profile",
            "balanced",
            "--engine",
            "hybrid",
            "--llama-url",
            "http://127.0.0.1:9999",
            "--llama-model",
            "/cli/model.gguf",
            "--llama-mtp-model",
            "/cli/mtp.gguf",
            "--llama-n-cpu-moe",
            "17",
            "--llama-no-autostart",
            "--hybrid-chunk-threshold",
            "7000",
            "--hybrid-chunk-target",
            "4500",
            "--hybrid-max-local-cjk",
            "20000",
            "--hybrid-glossary-mode",
            "local",
            "--hybrid-glossary-window-chapters",
            "12",
            "--hybrid-glossary-batch-candidates",
            "180",
        ]
    )
    out_start = cli.run_orchestrate(start_args)
    assert out_start.exit_code == 0
    cfg = captured["config"]
    assert cfg.engine == "hybrid"
    assert cfg.llama_url == "http://127.0.0.1:9999"
    assert cfg.llama_bin == "/env/llama"
    assert cfg.hybrid_quality_revision == "balanced-v1"
    assert cfg.llama_model == "/cli/model.gguf"
    assert cfg.llama_mtp_model == "/cli/mtp.gguf"
    assert cfg.llama_n_cpu_moe == 17
    assert cfg.llama_autostart is False
    assert cfg.hybrid_chunk_threshold_cjk == 7000
    assert cfg.hybrid_chunk_target_cjk == 4500
    assert cfg.hybrid_max_local_cjk == 20000
    assert cfg.hybrid_glossary_mode == "local"
    assert cfg.hybrid_glossary_window_chapters == 12
    assert cfg.hybrid_glossary_batch_candidates == 180

    resume_args = cli.build_parser().parse_args(
        [
            "orchestrate",
            "--workspace",
            str(ws),
            "--resume",
            "--hybrid-quality-profile",
            "balanced",
            "--engine",
            "hybrid",
            "--llama-url",
            "http://127.0.0.1:8888",
            "--llama-bin",
            "/r/bin",
            "--llama-model",
            "/r/model.gguf",
            "--llama-mtp-model",
            "/r/mtp.gguf",
            "--llama-n-cpu-moe",
            "14",
            "--llama-no-autostart",
            "--hybrid-chunk-threshold",
            "6000",
            "--hybrid-chunk-target",
            "3500",
            "--hybrid-max-local-cjk",
            "15000",
            "--hybrid-glossary-mode",
            "off",
            "--hybrid-glossary-window-chapters",
            "8",
            "--hybrid-glossary-batch-candidates",
            "100",
        ]
    )
    out_resume = cli.run_orchestrate(resume_args)
    assert out_resume.exit_code == 0
    assert captured["engine_override"] == "hybrid"
    assert captured["hybrid_overrides"] == {
        "hybrid_quality_profile": "balanced",
        "llama_url": "http://127.0.0.1:8888",
        "llama_bin": "/r/bin",
        "llama_model": "/r/model.gguf",
        "llama_mtp_model": "/r/mtp.gguf",
        "llama_mtp_disabled": False,
        "llama_mtp_model_explicit": True,
        "llama_n_cpu_moe": 14,
        "llama_autostart": False,
        "hybrid_chunk_threshold_cjk": 6000,
        "hybrid_chunk_target_cjk": 3500,
        "hybrid_max_local_cjk": 15000,
        "hybrid_glossary_mode": "off",
        "hybrid_glossary_window_chapters": 8,
        "hybrid_glossary_batch_candidates": 100,
    }


def test_execute_start_skips_agy_preflight_when_purely_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dich_truyen_agent.orchestrator.models import RunOutcome
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator

    preflight_calls = {"n": 0}

    class _SpyRunner:
        def get_available_models(self) -> list[str]:
            preflight_calls["n"] += 1
            return ["gemini-4-neon-high"]

    def _fake_gr(**kw: Any) -> Any:
        return type(
            "GR",
            (),
            {
                "run": lambda self: RunOutcome(
                    status="completed",
                    run_id=kw["config"].run_id,
                    selected_span=("translate", "translate"),
                    current_phase="translate",
                    exit_code=0,
                )
            },
        )()

    monkeypatch.setattr(
        "dich_truyen_agent.orchestrator.orchestrator.GraphRunner", _fake_gr
    )

    for idx, (engine, gmode, expected_calls) in enumerate(
        [
            ("hybrid", "local", 0),
            ("hybrid", "off", 0),
            ("hybrid", "agy", 1),
            ("agy", "off", 1),
        ]
    ):
        preflight_calls["n"] = 0
        ws = _setup_workspace(tmp_path / f"case-{idx}", {1: "陈平安" + "走" * 250})
        orch = BookOrchestrator(runner=_SpyRunner())  # type: ignore[arg-type]
        cfg = OrchestratorConfig(
            workspace_root=ws,
            engine=engine,
            hybrid_glossary_mode=gmode,
            global_model="gemini-4-neon-high",
            start_at="translate",
            stop_after="translate",
            hybrid_quality_profile="legacy",
        )
        out = orch.start(cfg)
        assert out.exit_code == 0
        assert preflight_calls["n"] == expected_calls, (
            f"engine={engine} gmode={gmode} expected {expected_calls} preflight calls, "
            f"got {preflight_calls['n']}"
        )


def test_translate_full_chapter_via_agy_uses_persona_prompt_retry_err_and_clears_warning(
    tmp_path: Path,
) -> None:
    from dich_truyen_agent.orchestrator.hybrid_quality import (
        load_adherence_warnings,
        record_adherence_warning,
    )

    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    record_adherence_warning(ws, 1, [{"term": "陈平安", "expected": "Trần Bình An"}])
    # max_chapter_attempts=1 with is_seed=False, is_extreme=False must clamp start_attempt=1
    cfg1 = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        max_chapter_attempts=1,
        hybrid_glossary_mode="off",
        stop_after="translate",
    )
    seen_prompts: list[str] = []

    class _SeedOkAgy:
        def open_translation_session(self, **kw: Any) -> Any:
            return self

        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            seen_prompts.append(prompt)
            for line in prompt.splitlines():
                if line.startswith("staged_txt:"):
                    p = Path(line.split(":", 1)[1].strip())
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(
                        "# Chương 1: Mở\n\n" + "Trần Bình An bước đi. " * 40,
                        encoding="utf-8",
                    )
            return _make_turn_result()

        def close(self) -> None:
            pass

    pipe1, _, _ = _make_pipeline(
        ws,
        cfg1,
        _FakeManager(),
        _FakeLocalRunner(
            lambda **kw: LocalCompletionResult(content="", wall_seconds=0.1)
        ),
        agy_runner=_SeedOkAgy(),
    )
    ok, stop = pipe1._translate_full_chapter_via_agy(
        chapter_id=1,
        work_data={
            "original_title": "第1章",
            "raw_path": str(ws / "raw" / "0001-ch1.txt"),
            "style_path": str(ws / "style.yaml"),
        },
        is_seed=False,
        is_extreme=False,
    )
    assert ok is True
    assert stop is None
    assert len(seen_prompts) == 1
    assert "## Chapter Task" in seen_prompts[0]
    assert "style_path:" in seen_prompts[0]
    assert load_adherence_warnings(ws) == {}

    # Retry forwards last_err from failed prior attempt
    ws2 = _setup_workspace(tmp_path / "retry", {1: "陈平安" + "走" * 250})
    cfg2 = OrchestratorConfig(
        workspace_root=ws2,
        engine="hybrid",
        seed_chapters=1,
        max_chapter_attempts=2,
        hybrid_glossary_mode="off",
        stop_after="translate",
    )
    retry_prompts: list[str] = []

    class _FailThenOkAgy:
        def open_translation_session(self, **kw: Any) -> Any:
            return self

        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            retry_prompts.append(prompt)
            if len(retry_prompts) == 1:
                now = datetime.now(UTC)
                return type(
                    "Res",
                    (),
                    {
                        "exit_code": 1,
                        "timed_out": False,
                        "cancelled": False,
                        "started_at": now,
                        "ended_at": now,
                        "failure_detail": "bad output format",
                        "data": {"status": "ERROR"},
                    },
                )()
            for line in prompt.splitlines():
                if line.startswith("staged_txt:"):
                    p = Path(line.split(":", 1)[1].strip())
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(
                        "# Chương 1: Mở\n\n" + "Trần Bình An bước đi. " * 40,
                        encoding="utf-8",
                    )
            return _make_turn_result()

        def close(self) -> None:
            pass

    pipe2, _, _ = _make_pipeline(
        ws2,
        cfg2,
        _FakeManager(),
        _FakeLocalRunner(
            lambda **kw: LocalCompletionResult(content="", wall_seconds=0.1)
        ),
        agy_runner=_FailThenOkAgy(),
    )
    ok2, stop2 = pipe2._translate_full_chapter_via_agy(
        chapter_id=1,
        work_data={
            "original_title": "第1章",
            "raw_path": str(ws2 / "raw" / "0001-ch1.txt"),
            "style_path": str(ws2 / "style.yaml"),
        },
        is_seed=True,
        is_extreme=False,
    )
    assert ok2 is True
    assert stop2 is None
    assert len(retry_prompts) == 2
    assert (
        "[PREVIOUS ATTEMPT FAILED — FIX THIS ISSUE]: bad output format"
        in retry_prompts[1]
    )


def test_escalate_chunk_to_agy_full_style_turn1_and_concise_warm_turn2(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
    )
    prompts: list[str] = []

    class _WarmEscSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            prompts.append(prompt)
            for line in prompt.splitlines():
                if line.startswith("output_txt:"):
                    p = Path(line.split(":", 1)[1].strip())
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text("Trần Bình An bước đi.", encoding="utf-8")
            return _make_turn_result(context_tokens=5000)

        def close(self) -> None:
            pass

    class _WarmAgy:
        def open_translation_session(self, **kw: Any) -> _WarmEscSession:
            return _WarmEscSession()

    pipe, _, _ = _make_pipeline(
        ws,
        cfg,
        _FakeManager(),
        _FakeLocalRunner(
            lambda **kw: LocalCompletionResult(content="", wall_seconds=0.1)
        ),
        agy_runner=_WarmAgy(),
    )
    style = {
        "name": "tien_hiep",
        "tone": "archaic",
        "guidelines": ["Giữ cổ phong"],
    }
    t1, s1 = pipe._escalate_chunk_to_agy(
        chapter_id=1,
        chunk_idx=0,
        raw_chunk="陈平安",
        glossary_yaml="陈平安: Trần Bình An",
        prev_tail_text="",
        is_continuation=False,
        style_data=style,
    )
    t2, s2 = pipe._escalate_chunk_to_agy(
        chapter_id=1,
        chunk_idx=1,
        raw_chunk="陈平安",
        glossary_yaml="陈平安: Trần Bình An",
        prev_tail_text="Trần Bình An bước đi.",
        is_continuation=True,
        style_data=style,
    )
    assert t1 and t2 and s1 is None and s2 is None
    assert "Profile: tien_hiep (tone: archaic)" in prompts[0]
    assert "Giữ cổ phong" in prompts[0]
    assert "QUY TẮC TYPOGRAPHY & CHẤT LƯỢNG BẮT BUỘC:" in prompts[0]
    assert "“...”" in prompts[0]
    assert "Nhắc nhanh (warm turn):" in prompts[1]
    assert "Profile: tien_hiep" not in prompts[1]
    pipe._close_aux_sessions()
    assert pipe._esc_session_turns == 0


def test_missing_terms_only_triggers_surgical_repair_and_clears_warning(
    tmp_path: Path,
) -> None:
    from dich_truyen_agent.orchestrator.hybrid_quality import (
        load_adherence_warnings,
        record_adherence_warning,
    )

    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    record_adherence_warning(ws, 1, [{"term": "剑气", "expected": "Kiếm Khí"}])
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    repair_kwargs: list[dict[str, Any]] = []

    def rep_fn(**kw: Any) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
        repair_kwargs.append(kw)
        return (
            [{"line": 3, "text": "Trần Bình An bước đi. " + "Hắn đi. " * 50}],
            LocalCompletionResult(content="{}", wall_seconds=0.2),
        )

    local = _FakeLocalRunner(
        translate_fn=lambda **kw: LocalCompletionResult(
            content="# Chương 1: Mở\n\n" + "Hắn bước đi. " * 50,
            wall_seconds=1.0,
        ),
        repair_fn=rep_fn,
    )
    pipe, tracer, _ = _make_pipeline(ws, cfg, _FakeManager(), local)
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    assert len(repair_kwargs) == 1
    assert repair_kwargs[0]["bad_lines"] == []
    assert repair_kwargs[0]["missing_terms"][0]["term"] == "陈平安"
    assert "陈平安" in repair_kwargs[0]["missing_terms"][0]["snippet"]
    assert repair_kwargs[0]["translated_lines"] is not None
    assert repair_kwargs[0]["raw_text"] is not None
    assert tracer.summary.hybrid_summary["local_surgical_repairs"]["succeeded"] == 1
    assert load_adherence_warnings(ws) == {}


def test_crash_breaker_pauses_at_3_across_chunks_and_resets_on_local_promote(
    tmp_path: Path,
) -> None:
    # 3 chunks: crash on chunk 1 (recovers), crash on chunk 2 (recovers), crash on chunk 3 -> pause at 3 without 3rd restart
    raw = "\n\n".join(
        ["陈平安" + "甲" * 3500, "陈平安" + "乙" * 3500, "陈平安" + "丙" * 3500]
    )
    ws = _setup_workspace(tmp_path, {1: raw})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    calls = {"n": 0}
    crashed_indices = {1, 3, 5}

    def tr_fn(**kw: Any) -> LocalCompletionResult:
        calls["n"] += 1
        if calls["n"] in crashed_indices:
            raise LlamaServerCrashError(f"crash #{calls['n']}")
        prefix = "# Chương 1: Dài\n\n" if not kw["is_continuation"] else ""
        return LocalCompletionResult(
            content=prefix + "Trần Bình An bước đi. " * 400,
            wall_seconds=1.0,
        )

    mgr = _FakeManager()
    pipe, _, journal = _make_pipeline(ws, cfg, mgr, _FakeLocalRunner(tr_fn))
    out = pipe.run_translation_loop()
    assert out["status"] == "paused"
    assert out["error_code"] == "llama_server_repeated_crash"
    assert "3 consecutive" in out["error_message"]
    assert mgr.restarted == 2
    assert journal.get_attempts(cfg.run_id, "chapter_1") == 0

    # Crash on ch1 recovers -> ch1 promotes cleanly -> resets counter -> 2 crashes across ch2/ch3 still recover
    ws2 = _setup_workspace(
        tmp_path / "reset",
        {
            1: "陈平安" + "走" * 250,
            2: "陈平安" + "跑" * 250,
            3: "陈平安" + "跳" * 250,
        },
    )
    cfg2 = OrchestratorConfig(
        workspace_root=ws2,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    c2 = {"n": 0}

    def tr_fn2(**kw: Any) -> LocalCompletionResult:
        c2["n"] += 1
        if c2["n"] in {1, 3, 5}:
            raise LlamaServerCrashError(f"transient #{c2['n']}")
        cid = kw["chapter_id"]
        return LocalCompletionResult(
            content=f"# Chương {cid}: OK\n\n" + "Trần Bình An bước đi. " * 40,
            wall_seconds=1.0,
        )

    mgr2 = _FakeManager()
    pipe2, _, _ = _make_pipeline(ws2, cfg2, mgr2, _FakeLocalRunner(tr_fn2))
    out2 = pipe2.run_translation_loop()
    assert out2["status"] == "completed"
    assert mgr2.restarted == 3
    assert pipe2._consecutive_crashes == 0


def test_resume_llama_url_env_fallback_and_validation_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3
    from dich_truyen_agent import cli
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "pyproject.toml").write_text("[project]\nname='t'\n", encoding="utf-8")
    (proj / ".env").write_text(
        "DICH_TRUYEN_LLAMA_URL=http://127.0.0.1:4321\n"
        "DICH_TRUYEN_LLAMA_BIN=/ssd/llama-server\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("DICH_TRUYEN_LLAMA_URL", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_LLAMA_BIN", raising=False)
    monkeypatch.setattr(cli, "PROJECT_ROOT", proj)

    ws = _setup_workspace(proj, {1: "陈平安" + "走" * 250})
    orch = BookOrchestrator()
    run_id = "33333333-3333-3333-3333-333333333333"
    run_dir = ws / "reports" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    orch._save_manifest(
        ws,
        {
            "current_run_id": run_id,
            "status": "paused",
            "start_at": "translate",
            "stop_after": "translate",
            "selected_span": ["translate", "translate"],
        },
    )
    summary = RunSummary(
        run_id=run_id,
        status="paused",
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
        run_policy={"engine": "agy", "llama_url": "http://127.0.0.1:1235"},
    )
    (run_dir / "run_summary.json").write_text(
        summary.model_dump_json(indent=2), encoding="utf-8"
    )
    sqlite3.connect(str(run_dir / "checkpoint.sqlite")).close()

    # Invalid loopback URL on resume returns blocked config_validation_error (exit 3)
    bad_res = orch.resume(
        ws,
        engine_override="hybrid",
        hybrid_overrides={"llama_url": "http://evil.example.com:1235"},
    )
    assert bad_res.status == "blocked"
    assert bad_res.error_code == "config_validation_error"
    assert bad_res.exit_code == 3

    # Invalid loopback URL on CLI start returns blocked config_validation_error (exit 3)
    bad_cli_args = cli.build_parser().parse_args(
        [
            "orchestrate",
            "--workspace",
            str(ws),
            "--engine",
            "hybrid",
            "--llama-url",
            "http://evil.example.com:1235",
        ]
    )
    bad_cli = cli.run_orchestrate(bad_cli_args)
    assert bad_cli.status == "blocked"
    assert bad_cli.error_code == "config_validation_error"
    assert bad_cli.exit_code == 3

    # Switching agy -> hybrid without explicit llama_url picks up .env URL via atomic_write_text
    import dich_truyen_agent.orchestrator.orchestrator as orch_mod

    atomic_writes: list[Path] = []
    real_atomic = orch_mod.atomic_write_text

    def _spy_atomic(path: Path, content: str) -> Any:
        atomic_writes.append(Path(path))
        return real_atomic(path, content)

    monkeypatch.setattr(orch_mod, "atomic_write_text", _spy_atomic)
    captured_cfg: dict[str, Any] = {}
    monkeypatch.setattr(
        "dich_truyen_agent.orchestrator.orchestrator.GraphRunner",
        lambda **kw: (
            captured_cfg.__setitem__("config", kw["config"])
            or type(
                "GR",
                (),
                {
                    "graph": type(
                        "G",
                        (),
                        {"get_state": lambda self, cfg: type("S", (), {"tasks": []})()},
                    )(),
                    "run": lambda self, resume_decision=None: type(
                        "RO",
                        (),
                        {
                            "status": "paused",
                            "run_id": run_id,
                            "selected_span": ("translate", "translate"),
                            "current_phase": "translate",
                            "exit_code": 2,
                        },
                    )(),
                },
            )()
        ),
    )
    orch.resume(ws, engine_override="hybrid")
    assert captured_cfg["config"].llama_url == "http://127.0.0.1:4321"
    assert (run_dir / "run_summary.json") in atomic_writes
    saved = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert saved["run_policy"]["llama_url"] == "http://127.0.0.1:4321"


def test_reactive_quota_exhaustion_in_escalation_full_chapter_and_mining(
    tmp_path: Path,
) -> None:
    def _quota_res() -> Any:
        now = datetime.now(UTC)
        return type(
            "Res",
            (),
            {
                "exit_code": 1,
                "timed_out": False,
                "cancelled": False,
                "started_at": now,
                "ended_at": now,
                "failure_detail": "HTTP 429 quota exceeded",
                "data": {"status": "ERROR"},
            },
        )()

    class _QuotaAgy:
        def open_translation_session(self, **kw: Any) -> Any:
            return self

        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            return _quota_res()

        def close(self) -> None:
            pass

    ws = _setup_workspace(
        tmp_path, {1: "李青云来到青云山，李青云拜入青云山。" + "走" * 250}
    )
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="agy",
        quota_auto_wait_5h=True,
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    pipe, tracer, journal = _make_pipeline(
        ws,
        cfg,
        _FakeManager(),
        _FakeLocalRunner(
            lambda **kw: LocalCompletionResult(content="", wall_seconds=0.1)
        ),
        agy_runner=_QuotaAgy(),
    )

    # 1. Chunk escalation reactive quota stop
    t_esc, s_esc = pipe._escalate_chunk_to_agy(
        chapter_id=1,
        chunk_idx=0,
        raw_chunk="陈平安",
        glossary_yaml="",
        prev_tail_text="",
        is_continuation=False,
    )
    assert t_esc is None
    assert s_esc is not None and s_esc["status"] == "quota_wait_5h"

    # 2. Full chapter agy reactive quota stop releases attempt
    ok_ch, s_ch = pipe._translate_full_chapter_via_agy(
        chapter_id=1,
        work_data={
            "original_title": "第1章",
            "raw_path": str(ws / "raw" / "0001-ch1.txt"),
            "style_path": str(ws / "style.yaml"),
        },
        is_seed=True,
        is_extreme=False,
    )
    assert ok_ch is False
    assert s_ch is not None and s_ch["status"] == "quota_wait_5h"
    assert journal.get_attempts(cfg.run_id, "chapter_1") == 0

    # 3. Mining reactive quota stop does not mark window as mined
    from dich_truyen_agent.orchestrator.hybrid_glossary import (
        is_chapter_in_mined_window,
    )
    from dich_truyen_agent.storage import load_yaml_model

    paths = workspace_paths(ws.parent, ws.name)
    s_mine = pipe._maybe_mine_window(
        load_yaml_model(paths.chapters, ChapterCatalog),
        load_yaml_model(paths.state, BookState),
        1,
    )
    assert s_mine is not None and s_mine["status"] == "quota_wait_5h"
    assert not is_chapter_in_mined_window(ws / "reports" / "runs" / cfg.run_id, 1)
    assert any(
        inv.get("status") == "quota_exhausted" for inv in tracer.summary.invocations
    )


def test_hybrid_glossary_mode_local_end_to_end_in_run_translation_loop(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(
        tmp_path, {1: "李青云来到青云山，李青云拜入青云山。" + "走" * 250}
    )
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="local",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    glossary_calls = {"n": 0}

    def gl_fn(
        **kw: Any,
    ) -> tuple[dict[str, Any], list[str], LocalCompletionResult]:
        glossary_calls["n"] += 1
        return (
            {
                "李青云": GlossaryTerm(
                    translation="Lý Thanh Vân",
                    category="character",
                    source="chapter_1_proposal",
                    is_canonical=False,
                )
            },
            [],
            LocalCompletionResult(content="{}", wall_seconds=0.2, completion_tokens=40),
        )

    local = _FakeLocalRunner(
        translate_fn=lambda **kw: LocalCompletionResult(
            content="# Chương 1: Nhập Môn\n\n"
            + "Lý Thanh Vân bước vào Thanh Vân Sơn. " * 40,
            wall_seconds=1.0,
            completion_tokens=200,
            decode_tok_per_s=62.0,
        ),
        glossary_fn=gl_fn,
    )
    pipe, tracer, _ = _make_pipeline(ws, cfg, _FakeManager(), local)
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    assert glossary_calls["n"] == 1
    assert "李青云" in _load_glossary(workspace_paths(ws.parent, ws.name)).terms
    assert tracer.summary.total_usage == {}
    assert tracer.summary.retry_summary == {}
    assert any(
        inv.get("backend") == "llama_server" and inv.get("subphase") == "local_glossary"
        for inv in tracer.summary.invocations
    )


def test_residual_unbalanced_multiline_quote_repairs_first_then_promotes_without_escalation(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    esc_called = {"n": 0}
    repair_calls: list[dict[str, Any]] = []

    class _FakeEscSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            esc_called["n"] += 1
            return _make_turn_result()

        def close(self) -> None:
            pass

    class _FakeAgy:
        def open_translation_session(self, **kw: Any) -> _FakeEscSession:
            return _FakeEscSession()

    def rep_fn(**kw: Any) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
        repair_calls.append(kw)
        # Return no patch so quote remains unbalanced after Step 2 repair
        return [], LocalCompletionResult(content="{}", wall_seconds=0.1)

    # Line 3 has an unbalanced opening quote; even-count mixed/inverted quotes on line 4 normalize cleanly
    local = _FakeLocalRunner(
        translate_fn=lambda **kw: LocalCompletionResult(
            content=(
                "# Chương 1: Mở\n\n"
                "Trần Bình An nói: “Ta có chuyện này\n"
                'hắn lại đáp: "Được.” rồi quay đi: ”Tốt“.\n' + "Hắn bước đi. " * 40
            ),
            wall_seconds=1.0,
            completion_tokens=160,
            decode_tok_per_s=60.0,
        ),
        repair_fn=rep_fn,
    )
    pipe, tracer, _ = _make_pipeline(
        ws, cfg, _FakeManager(), local, agy_runner=_FakeAgy()
    )
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    assert len(repair_calls) == 1
    assert repair_calls[0]["bad_lines"][0]["line"] == 3
    assert "unbalanced_quotes" in repair_calls[0]["bad_lines"][0]["reason"]
    assert esc_called["n"] == 0
    assert tracer.summary.hybrid_summary["local_surgical_repairs"]["attempted"] == 1
    assert tracer.summary.hybrid_summary["local_surgical_repairs"]["succeeded"] == 1
    assert tracer.summary.hybrid_summary["local_chunks"]["escalated_to_agy"] == 0
    promoted = (ws / "translations" / "0001-ch1.txt").read_text(encoding="utf-8")
    assert "“Được.”" in promoted
    assert "“Tốt”" in promoted


def _setup_workspace_with_completed_prefix(
    tmp_path: Path,
    target_cid: int,
    target_raw: str,
    *,
    tone: str = "archaic",
    conflicts: list[GlossaryConflict] | None = None,
) -> Path:
    from dich_truyen_agent.storage import load_yaml_model

    chapters = {cid: "陈平安" + "走" * 50 for cid in range(1, target_cid)}
    chapters[target_cid] = target_raw
    ws = _setup_workspace(tmp_path, chapters, tone=tone, conflicts=conflicts)
    st_path = ws / "state.yaml"
    st = load_yaml_model(st_path, BookState)
    for entry in st.chapters:
        if entry.chapter_id < target_cid:
            tname = f"{entry.chapter_id:04d}-ch{entry.chapter_id}.txt"
            tpath = ws / "translations" / tname
            tpath.write_text(
                f"# Chương {entry.chapter_id}: Trước\n\nTrần Bình An bước đi.\n",
                encoding="utf-8",
            )
            entry.translation = StageRecord(
                status=StageStatus.COMPLETED,
                canonical_path=f"translations/{tname}",
                sha256=sha256_file(tpath),
            )
    atomic_write_yaml(st_path, st)
    return ws


def test_hybrid_static_chapter_glossary_and_oversized_fallback(
    tmp_path: Path,
) -> None:
    raw = "\n\n".join(
        ["陈平安" + "甲" * 1800, "剑气" + "乙" * 1800, "青云宗" + "丙" * 1800]
    )
    ws = _setup_workspace_with_completed_prefix(tmp_path, 4, raw)
    run_dir = ws / "reports" / "runs" / "11111111-1111-4111-8111-111111111111"
    run_dir.mkdir(parents=True)
    cfg = OrchestratorConfig(
        run_id="11111111-1111-4111-8111-111111111111",
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_chunk_threshold_cjk=3000,
        hybrid_chunk_target_cjk=2500,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    summary = RunSummary(
        run_id=cfg.run_id,
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=[],
    )
    tracer = ActivityTracer(run_dir, summary)
    journal = AttemptJournal(run_dir / "attempts.sqlite")
    seen_calls: list[dict[str, Any]] = []

    class _FakeMgr:
        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

    class _FakeRunner:
        cjk_logit_bias_tokens = 20572

        def translate_text(self, **kwargs: Any) -> LocalCompletionResult:
            seen_calls.append(kwargs)
            idx = len(seen_calls) - 1
            body = "Trần Bình An cầm Kiếm Khí tới Thanh Vân Tông. " * 110
            content = f"# Chương 4: Thử\n\n{body}" if idx == 0 else body
            return LocalCompletionResult(
                content=content,
                wall_seconds=1.0,
                prompt_tokens=1000,
                cached_tokens=0 if idx == 0 else 650,
                completion_tokens=400,
                decode_tok_per_s=82.0,
            )

        def repair_lines(
            self, **kwargs: Any
        ) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
            return [], LocalCompletionResult(content="{}", wall_seconds=0.1)

    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=ws,
        run_dir=run_dir,
        tracer=tracer,
        journal=journal,
        llama_manager=_FakeMgr(),
        llama_runner=_FakeRunner(),
    )
    res = pipe.run_translation_loop()
    assert res["status"] == "completed"
    assert len(seen_calls) >= 2
    sys_gloss_values = [c["system_glossary_context_text"] for c in seen_calls]
    assert sys_gloss_values[0] and len(set(sys_gloss_values)) == 1
    assert "陈平安" in sys_gloss_values[0]
    assert "剑气" in sys_gloss_values[0]
    assert "青云宗" in sys_gloss_values[0]
    assert tracer.summary.hybrid_summary["local_total_prompt_tokens"] >= 2000
    assert tracer.summary.hybrid_summary["local_total_cached_tokens"] >= 650
    assert tracer.summary.hybrid_summary["local_prompt_cache_hit_ratio"] > 0.0
    assert tracer.summary.hybrid_summary["cjk_logit_bias_tokens"] == 20572


def test_hybrid_post_escalation_repair_and_residual_alias_safety_net(
    tmp_path: Path,
) -> None:
    raw = "陈平安" + "走" * 350
    ws = _setup_workspace_with_completed_prefix(
        tmp_path,
        4,
        raw,
        conflicts=[
            GlossaryConflict(
                term="陈平安",
                existing_translation="Trần Bình An",
                existing_source="manual",
                proposed_translation="Trần An",
                proposed_source="chapter_1_proposal",
                chapter_id=1,
            )
        ],
    )
    run_dir = ws / "reports" / "runs" / "22222222-2222-4222-8222-222222222222"
    run_dir.mkdir(parents=True)
    cfg = OrchestratorConfig(
        run_id="22222222-2222-4222-8222-222222222222",
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    summary = RunSummary(
        run_id=cfg.run_id,
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=[],
    )
    tracer = ActivityTracer(run_dir, summary)
    journal = AttemptJournal(run_dir / "attempts.sqlite")
    repairs = {"n": 0}

    class _FakeMgr:
        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

    class _FakeRunner:
        cjk_logit_bias_tokens = 0

        def translate_text(self, **kwargs: Any) -> LocalCompletionResult:
            # Mismatched source ordinal header + persistent multi-word rejected alias
            body = "Trần An bước đi thật nhanh giữa màn đêm. " * 25
            return LocalCompletionResult(
                content=f"# Chương 999: Đêm Dài\n\n{body}",
                wall_seconds=1.0,
                prompt_tokens=300,
                completion_tokens=200,
                decode_tok_per_s=80.0,
            )

        def repair_lines(
            self, **kwargs: Any
        ) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
            repairs["n"] += 1
            return [], LocalCompletionResult(
                content='{"patches": []}', wall_seconds=0.1
            )

    class _FakeEscSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 60.0) -> Any:
            import re
            from types import SimpleNamespace

            m = re.search(r"output_txt:\s*(\S+)", prompt)
            assert m is not None
            body = "Trần An bước đi trong sương mù lạnh giá. " * 25
            Path(m.group(1)).write_text(
                f"# Chương 999: Đêm Dài\n\n{body}", encoding="utf-8"
            )
            return SimpleNamespace(
                exit_code=0, timed_out=False, cancelled=False, data={}
            )

        def close(self) -> None:
            pass

    class _FakeAgy:
        def open_translation_session(self, **kwargs: Any) -> _FakeEscSession:
            return _FakeEscSession()

    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=ws,
        run_dir=run_dir,
        tracer=tracer,
        journal=journal,
        agy_runner=_FakeAgy(),
        llama_manager=_FakeMgr(),
        llama_runner=_FakeRunner(),
    )
    res = pipe.run_translation_loop()
    assert res["status"] == "completed"
    # Never fell through to Step 4 chapter_escalated
    assert (
        tracer.summary.hybrid_summary["agy_chapters_routed"]["chapter_escalated"] == 0
    )
    assert tracer.summary.hybrid_summary["residual_alias_replacements"] >= 1
    out_text = (ws / "translations" / "0004-ch4.txt").read_text(encoding="utf-8")
    assert out_text.startswith("# Chương 4: Đêm Dài\n\n")
    assert "Trần An" not in out_text
    assert "Trần Bình An" in out_text
    assert repairs["n"] == 2
    assert not (ws / "reports" / "glossary-adherence-warnings.yaml").is_file()


def test_hybrid_post_escalation_cjk_residue_falls_back_and_passes_llama_model(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace_with_completed_prefix(tmp_path, 4, "陈平安" + "走" * 350)
    cfg_default = OrchestratorConfig(
        run_id="33333333-3333-4333-8333-333333333333",
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        llama_model="/tmp/fake-model.gguf",
        hybrid_quality_profile="legacy",
    )
    run_dir_def = ws / "reports" / "runs" / cfg_default.run_id
    run_dir_def.mkdir(parents=True)
    summary_def = RunSummary(
        run_id=cfg_default.run_id,
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=[],
    )
    pipe_def = HybridTranslationPipeline(
        config=cfg_default,
        workspace_root=ws,
        run_dir=run_dir_def,
        tracer=ActivityTracer(run_dir_def, summary_def),
        journal=AttemptJournal(run_dir_def / "attempts.sqlite"),
        llama_manager=_FakeManager(),
    )
    assert pipe_def.llama_runner.llama_model == Path("/tmp/fake-model.gguf")

    cfg = OrchestratorConfig(
        run_id="44444444-4444-4444-8444-444444444444",
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    repairs = {"n": 0}
    full_ch_calls = {"n": 0}

    def _tr_fn(**kw: Any) -> LocalCompletionResult:
        # Unrepairable CJK residue on line 3
        body = "Trần Bình An 走 trong đêm. " * 25
        return LocalCompletionResult(
            content=f"# Chương 4: Đêm\n\n{body}",
            wall_seconds=1.0,
            prompt_tokens=200,
            completion_tokens=150,
            decode_tok_per_s=70.0,
        )

    def _rep_fn(**kw: Any) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
        repairs["n"] += 1
        return [], LocalCompletionResult(content='{"patches": []}', wall_seconds=0.1)

    class _FakeAgy:
        def open_translation_session(self, **kw: Any) -> Any:
            return self

        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            import re

            m_esc = re.search(r"output_txt:\s*(\S+)", prompt)
            if m_esc is not None:
                body = "Trần Bình An 走 giữa sương mù. " * 25
                Path(m_esc.group(1)).write_text(
                    f"# Chương 4: Đêm\n\n{body}", encoding="utf-8"
                )
                return _make_turn_result()
            m_full = re.search(r"staged_txt:\s*(\S+)", prompt)
            assert m_full is not None
            full_ch_calls["n"] += 1
            body = "Trần Bình An bước đi giữa sương mù. " * 25
            Path(m_full.group(1)).write_text(
                f"# Chương 4: Đêm\n\n{body}", encoding="utf-8"
            )
            return _make_turn_result()

        def close(self) -> None:
            pass

    pipe, tracer, _ = _make_pipeline(
        ws,
        cfg,
        _FakeManager(),
        _FakeLocalRunner(_tr_fn, repair_fn=_rep_fn),
        agy_runner=_FakeAgy(),
    )
    res = pipe.run_translation_loop()
    assert res["status"] == "completed"
    assert repairs["n"] == 2
    assert full_ch_calls["n"] == 1
    assert (
        tracer.summary.hybrid_summary["agy_chapters_routed"]["chapter_escalated"] == 1
    )
    out_text = (ws / "translations" / "0004-ch4.txt").read_text(encoding="utf-8")
    assert "走" not in out_text


def test_format_local_glossary_compact_omits_notes_and_highlights_pronouns() -> None:
    from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm
    from dich_truyen_agent.orchestrator.hybrid import _format_local_glossary_compact

    ctx = GlossaryContext(
        chapter_id=1081,
        terms={
            "钟倩": GlossaryContextTerm(
                translation="Chung Thiến",
                category="character",
                narrator_pronoun="hắn",
                dialogue_pronouns="ta / ngươi",
                rejected_aliases=["Chung Thiên"],
                note="Một ghi chú rất dài không cần gửi cho mô hình local." * 10,
            ),
            "骊珠洞天": GlossaryContextTerm(
                translation="Ly Châu Động Thiên",
                category="location",
                note="Ghi chú dài.",
            ),
        },
    )
    compact = _format_local_glossary_compact(ctx)
    assert "```yaml" not in compact
    assert "ghi chú rất dài" not in compact
    assert (
        "- 钟倩 => Chung Thiến (character; ngôi kể: hắn; thoại: ta / ngươi; cấm: Chung Thiên)"
        in compact
    )
    assert "- 骊珠洞天 => Ly Châu Động Thiên (location)" in compact


def test_cli_llama_lora_and_mtp_none_forwarding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dich_truyen_agent import cli
    from dich_truyen_agent.orchestrator.models import RunOutcome

    ws = tmp_path / "ws"
    ws.mkdir()
    captured: dict[str, Any] = {}

    class _FakeOrch:
        def resume(
            self,
            workspace: Path,
            decision: Any = None,
            *,
            engine_override: str | None = None,
            hybrid_overrides: dict[str, Any] | None = None,
        ) -> RunOutcome:
            captured["engine_override"] = engine_override
            captured["hybrid_overrides"] = dict(hybrid_overrides or {})
            return RunOutcome(
                status="completed",
                run_id="r1",
                selected_span=("translate", "qa"),
                current_phase="qa",
                exit_code=0,
            )

    monkeypatch.setattr(cli, "BookOrchestrator", lambda: _FakeOrch())
    args = cli.build_parser().parse_args(
        [
            "orchestrate",
            "--workspace",
            str(ws),
            "--resume",
            "--engine",
            "hybrid",
            "--llama-mtp-model",
            "none",
            "--llama-lora",
            "/tmp/tien_hiep.lora.gguf",
        ]
    )
    out = cli.run_orchestrate(args)
    assert out.exit_code == 0
    assert captured["engine_override"] == "hybrid"
    assert captured["hybrid_overrides"]["llama_mtp_model"] is None
    assert captured["hybrid_overrides"]["llama_mtp_disabled"] is True
    assert captured["hybrid_overrides"]["llama_lora"] == "/tmp/tien_hiep.lora.gguf"
    assert captured["hybrid_overrides"]["llama_lora_disabled"] is False


def test_resume_persists_disabled_mtp_and_lora_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from dich_truyen_agent.orchestrator.models import RunOutcome, RunPolicy
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "pyproject.toml").write_text("[project]\nname='t'\n", encoding="utf-8")
    (proj / ".env").write_text(
        "\n".join(
            [
                "DICH_TRUYEN_LLAMA_BIN=/ssd/llama-server",
                "DICH_TRUYEN_LLAMA_MODEL=/ssd/model.gguf",
                "DICH_TRUYEN_LLAMA_MTP_MODEL=/ssd/mtp.gguf",
                "DICH_TRUYEN_LLAMA_LORA=/ssd/lora.gguf",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DICH_TRUYEN_LLAMA_MTP_MODEL", "/env/mtp.gguf")
    monkeypatch.setenv("DICH_TRUYEN_LLAMA_LORA", "/env/lora.gguf")

    ws = _setup_workspace(proj, {1: "陈平安" + "走" * 250})
    orch = BookOrchestrator()
    run_id = "33333333-3333-3333-3333-333333333333"
    run_dir = ws / "reports" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    orch._save_manifest(
        ws,
        {
            "current_run_id": run_id,
            "status": "paused",
            "start_at": "translate",
            "stop_after": "translate",
            "selected_span": ["translate", "translate"],
        },
    )
    # 1. Initial run disabled both MTP and LoRA (e.g. via --llama-mtp-model none / --llama-lora none)
    initial_cfg = OrchestratorConfig(
        run_id=run_id,
        workspace_root=ws,
        engine="hybrid",
        llama_bin="/ssd/llama-server",
        llama_model="/ssd/model.gguf",
        llama_mtp_model=None,
        llama_mtp_disabled=True,
        llama_lora=None,
        llama_lora_disabled=True,
    )
    summary = RunSummary(
        run_id=run_id,
        status="paused",
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
        run_policy=RunPolicy.from_config(initial_cfg).model_dump(),
    )
    (run_dir / "run_summary.json").write_text(
        summary.model_dump_json(indent=2), encoding="utf-8"
    )
    sqlite3.connect(str(run_dir / "checkpoint.sqlite")).close()

    captured_cfg: dict[str, Any] = {}

    def _fake_graph_runner(**kw: Any) -> Any:
        captured_cfg["config"] = kw["config"]
        tracer = kw["tracer"]

        def _run(resume_decision: Any = None) -> RunOutcome:
            assert tracer is not None
            tracer.write_summary()
            return RunOutcome(
                status="paused",
                run_id=run_id,
                selected_span=("translate", "translate"),
                current_phase="translate",
                exit_code=2,
            )

        return type(
            "GR",
            (),
            {
                "graph": type(
                    "G",
                    (),
                    {"get_state": lambda self, cfg: type("S", (), {"tasks": []})()},
                )(),
                "run": _run,
            },
        )()

    monkeypatch.setattr(
        "dich_truyen_agent.orchestrator.orchestrator.GraphRunner",
        _fake_graph_runner,
    )

    # Plain resume must keep both disabled and NOT reload from .env/OS env
    orch.resume(ws)
    assert captured_cfg["config"].llama_mtp_model is None
    assert captured_cfg["config"].llama_mtp_disabled is True
    assert captured_cfg["config"].llama_lora is None
    assert captured_cfg["config"].llama_lora_disabled is True

    # 2. Explicit paths on resume clear *_disabled and activate those paths
    orch.resume(
        ws,
        hybrid_overrides={
            "llama_mtp_model": "/new/mtp.gguf",
            "llama_lora": "/new/lora.gguf",
        },
    )
    assert captured_cfg["config"].llama_mtp_model == "/new/mtp.gguf"
    assert captured_cfg["config"].llama_mtp_disabled is False
    assert captured_cfg["config"].llama_lora == "/new/lora.gguf"
    assert captured_cfg["config"].llama_lora_disabled is False
    saved = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert saved["run_policy"]["llama_mtp_disabled"] is False
    assert saved["run_policy"]["llama_lora_disabled"] is False

    # 3. Disabling via --resume persists *_disabled=True across a SECOND plain resume
    orch.resume(
        ws,
        hybrid_overrides={
            "llama_mtp_model": None,
            "llama_lora": "none",
        },
    )
    assert captured_cfg["config"].llama_mtp_model is None
    assert captured_cfg["config"].llama_mtp_disabled is True
    assert captured_cfg["config"].llama_lora is None
    assert captured_cfg["config"].llama_lora_disabled is True
    saved = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert saved["run_policy"]["llama_mtp_disabled"] is True
    assert saved["run_policy"]["llama_lora_disabled"] is True

    # Second plain resume must STILL keep both None despite env/.env being set
    orch.resume(ws)
    assert captured_cfg["config"].llama_mtp_model is None
    assert captured_cfg["config"].llama_mtp_disabled is True
    assert captured_cfg["config"].llama_lora is None
    assert captured_cfg["config"].llama_lora_disabled is True


_BAL_HEADER = "# Chương 1: Mở\n\n"
_BAL_BODY = "Gió nhẹ thổi qua đồng. " * 17
_BAL_GOOD = _BAL_HEADER + _BAL_BODY


@pytest.fixture
def balanced_case(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from dich_truyen_agent.orchestrator import hybrid

    def run(scenario, **opts):
        raw = "风" * 100 + "。\n\n" + "雨" * 100 + "。"
        conflicts = []
        if scenario == "warning":
            raw = "陈平安" + raw
        if scenario == "collision_across_chunks":
            raw = "陈平安" + raw + "剑气"
            conflicts.append(
                GlossaryConflict(
                    term="陈平安",
                    existing_translation="Trần Bình An",
                    existing_source="manual",
                    proposed_translation="Kiếm Khí",
                    proposed_source="chapter_1_proposal",
                    chapter_id=1,
                )
            )
            opts.update(hybrid_chunk_threshold_cjk=110, hybrid_chunk_target_cjk=105)
        ws = _setup_workspace(tmp_path, {1: raw}, conflicts=conflicts)
        cfg = OrchestratorConfig(
            workspace_root=ws,
            engine="hybrid",
            hybrid_quality_profile="balanced",
            hybrid_glossary_mode="off",
            stop_after="translate",
            seed_chapters=opts.pop("seed_chapters", 0),
            **opts,
        )
        manager = _FakeManager()
        trace = dict(
            local_translate=0,
            chunk_escalations=0,
            agy_calls=0,
            promotes=0,
            repairs=0,
            releases=0,
            ws=ws,
            manager=manager,
        )

        def translate(**kw):
            trace.setdefault("sent", []).append(kw["messages"])
            trace["local_translate"] += 1
            n = trace["local_translate"]
            text = _BAL_GOOD
            reason = "stop"
            if scenario == "collision_across_chunks":
                text = _BAL_HEADER + "Kiếm Khí " + _BAL_BODY
            if scenario == "unsent" and n == 1:
                raise hybrid.LlamaContextOverflowError("preflight", sent=False)
            if scenario in {"cut_left_cut_right_ok", "context", "unsent"}:
                if n == 1 and scenario == "context":
                    raise hybrid.LlamaContextOverflowError("context")
                if n <= 2 and scenario == "cut_left_cut_right_ok":
                    reason = "length"
                    text = "Bị cắt."
                if n > 1:
                    text = (_BAL_HEADER if n == 2 else "") + _BAL_BODY
                if n == 3:
                    assert "Bị cắt" not in str(kw["messages"])
                    trace["right_tail_source"] = (
                        "accepted_left" if "Đã nhận" in str(kw["messages"]) else "other"
                    )
            if scenario in {
                "patch",
                "post_patch",
                "patch_crash",
                "resume",
                "noop",
                "quota",
                "fallback",
                "quota_whole",
                "resume_whole",
                "resume_preflight",
                "post_crash",
                "prequota",
            }:
                text += "あ"
            return LocalCompletionResult(
                content=text,
                wall_seconds=0.1,
                finish_reason=reason,
                requested_max_tokens=kw["max_tokens"],
            )

        def repair(**kw):
            trace["repairs"] += 1
            if scenario == "patch_crash" or (
                scenario == "post_crash" and trace["repairs"] == 2
            ):
                raise LlamaServerCrashError("transport")
            assert kw["balanced"] and len(kw["bad_lines"]) == 1
            patches = (
                [dict(line=3, text=_BAL_BODY)]
                if scenario == "patch"
                or (scenario == "post_patch" and trace["repairs"] == 2)
                else []
            )
            return patches, LocalCompletionResult(
                content=json.dumps(dict(patches=patches)), wall_seconds=0.1
            )

        class Agy:
            def open_translation_session(self, **kw):
                return self

            def close(self):
                pass

            def send_turn(self, prompt, **kw):
                trace["agy_calls"] += 1
                chunk = "[CHUNK ESCALATION]" in prompt
                trace["chunk_escalations"] += int(chunk)
                res = _make_turn_result()
                if (
                    (scenario == "resume" and trace["agy_calls"] == 1)
                    or scenario == "quota"
                    or (scenario == "resume_whole" and trace["agy_calls"] == 3)
                    or (scenario == "quota_whole" and not chunk)
                ):
                    res.exit_code = 1
                    res.failure_detail = "HTTP 429 quota exceeded"
                    res.data = {"status": "ERROR"}
                    return res
                path = next(
                    Path(row.partition(":")[2].strip())
                    for row in prompt.splitlines()
                    if row.startswith(("output_txt:", "staged_txt:"))
                )
                text = _BAL_GOOD
                if scenario == "cut_left_cut_right_ok":
                    text += "Đã nhận."
                if (
                    (
                        scenario in {"resume_whole", "resume_preflight"}
                        and trace["agy_calls"] <= 2
                    )
                    or (scenario == "post_crash" and chunk)
                    or scenario == "always_bad"
                    or (scenario in {"fallback", "quota_whole", "post_patch"} and chunk)
                ):
                    text += "한"
                path.write_text(text, encoding="utf-8")
                return res

        local = _FakeLocalRunner(translate, repair)
        local.translate_balanced = translate
        if scenario == "budget":
            local.observed_slot_context = lambda: 600
        pipe, tracer, journal = _make_pipeline(ws, cfg, manager, local, Agy())
        trace.update(pipe=pipe, tracer=tracer, journal=journal)
        if scenario == "second":
            journal.reserve(cfg.run_id, "chapter_1")
        if scenario == "resume_preflight":
            from unittest.mock import Mock

            pipe._check_agy_quota = Mock(
                side_effect=[None, None, dict(status="paused", phase="translate")]
            )
        original = hybrid.promote_chapter_translation

        def promote(*args, **kw):
            trace["promotes"] += 1
            trace["promoted_attempt"] = kw["attempt"]
            trace["promoted_path"] = kw["staged_txt_path"].name
            if scenario == "io":
                raise OSError("disk")
            if scenario == "hash":
                return SimpleNamespace(
                    status="error", reason="Promotion failed: hash mismatch"
                )
            return original(*args, **kw)

        monkeypatch.setattr(hybrid, "promote_chapter_translation", promote)
        release = pipe._release_attempt

        def count_release(cid):
            trace["releases"] += 1
            release(cid)

        monkeypatch.setattr(pipe, "_release_attempt", count_release)
        if scenario == "prequota":
            monkeypatch.setattr(
                pipe,
                "_check_agy_quota",
                lambda *a: dict(status="paused", phase="translate"),
            )
        return pipe.run_translation_loop(), trace

    return SimpleNamespace(run=run)


def test_no_escalation_loop_or_alias_corruption(balanced_case):
    result, trace = balanced_case.run("collision_across_chunks")
    assert result["status"] == "blocked"
    assert result["error_code"] == "glossary_alias_collision"
    assert trace["promotes"] == trace["agy_calls"] == trace["repairs"] == 0
    assert (
        trace["pipe"].run_translation_loop()["error_code"] == "glossary_alias_collision"
    )
    assert trace["local_translate"] == 1


def test_cut_then_child_cut(balanced_case):
    result, trace = balanced_case.run("cut_left_cut_right_ok")
    assert result["status"] == "completed"
    assert trace["local_translate"] == 3 and trace["chunk_escalations"] == 1
    assert trace["right_tail_source"] == "accepted_left"
    assert [i["boundary_reason"] for i in trace["tracer"].summary.invocations] == [
        "adaptive"
    ] + ["retry_split"] * 3


@pytest.mark.parametrize(
    "scenario, calls, repairs",
    [
        ("clean", 0, 0),
        ("patch", 0, 1),
        ("noop", 1, 1),
        ("fallback", 2, 2),
        ("context", 0, 0),
    ],
)
def test_balanced_routes(balanced_case, scenario, calls, repairs):
    import yaml

    result, t = balanced_case.run(scenario)
    assert result["status"] == "completed"
    assert (t["agy_calls"], t["repairs"], t["promotes"]) == (calls, repairs, 1)
    assert t["manager"].restarted == 0
    record = yaml.safe_load(
        (t["ws"] / "reports/hybrid-quality-warnings.yaml").read_text(encoding="utf-8")
    )["chapters"]["1"]
    assert record["findings"] == []
    assert record["sha256"] == sha256_file(t["ws"] / "translations/0001-ch1.txt")
    events = [
        json.loads(row)
        for row in (t["pipe"].run_dir / "hybrid-quality.jsonl").read_text().splitlines()
    ]
    assert {ev["invocation_id"] for ev in events if ev.get("invocation_id")} == {
        inv["id"] for inv in t["tracer"].summary.invocations
    }
    assert sum(ev["resolved"] for ev in events) == int(scenario == "patch")


@pytest.mark.parametrize("opts", [{"seed_chapters": 1}, {"hybrid_max_local_cjk": 10}])
def test_balanced_whole_guard(balanced_case, opts):
    result, t = balanced_case.run("always_bad", **opts)
    assert result["status"] == "blocked"
    assert t["promotes"] == t["manager"].started == 0
    assert t["agy_calls"] == 3


@pytest.mark.parametrize(
    "scenario,attempts", [("prequota", 0), ("quota", 0), ("quota_whole", 1)]
)
def test_balanced_pause_releases_only_interrupted_attempt(
    balanced_case, scenario, attempts
):
    result, t = balanced_case.run(scenario)
    assert result["status"] in {"paused", "quota_wait_5h"}
    assert t["releases"] == 1 and t["promotes"] == 0
    assert t["journal"].get_attempts(t["pipe"].config.run_id, "chapter_1") == attempts


def test_balanced_storage_failure_is_not_retried(balanced_case):
    result, t = balanced_case.run("hash")
    assert result["status"] == "blocked"
    assert t["promotes"] == 1 and not t["agy_calls"]


@pytest.mark.parametrize("seed", [0, 1])
def test_balanced_io_stops(balanced_case, seed):
    result, t = balanced_case.run("io", seed_chapters=seed)
    assert result["status"] == "blocked" and t["promotes"] == 1
    assert t["agy_calls"] == seed
    inv = t["tracer"].summary.invocations
    assert len(inv) == 1
    rows = [
        json.loads(line)
        for line in (t["pipe"].run_dir / "hybrid-quality.jsonl")
        .read_text()
        .splitlines()
    ]
    assert len([r for r in rows if r.get("invocation_id") == inv[0]["id"]]) == 1
    if seed:
        assert inv[0]["status"] == "promote_failed"
        assert inv[0]["usage"]["input_tokens"] == 100


@pytest.mark.parametrize("seed", [0, 1])
def test_balanced_warning_is_journaled(balanced_case, seed):
    import yaml

    result, t = balanced_case.run("warning", seed_chapters=seed)
    assert result["status"] == "completed"
    warnings = yaml.safe_load(
        (t["ws"] / "reports/hybrid-quality-warnings.yaml").read_text(encoding="utf-8")
    )
    assert (
        warnings["chapters"]["1"]["findings"][0]["code"] == "glossary_adherence_missing"
    )
    assert not (t["ws"] / "reports/glossary-adherence-warnings.yaml").exists()


@pytest.mark.parametrize("limit, calls", [(1, 2), (2, 1)])
def test_balanced_post_agy_patch_cap(balanced_case, limit, calls):
    result, t = balanced_case.run("post_patch", max_repair_attempts=limit)
    assert result["status"] == "completed"
    assert t["repairs"] == limit and t["agy_calls"] == calls


def test_balanced_budget_splits_before_model(balanced_case):
    result, t = balanced_case.run("budget", hybrid_chunk_threshold_cjk=6500)
    assert [i["boundary_reason"] for i in t["tracer"].summary.invocations] == [
        "context_budget"
    ] * 2
    assert not t["local_translate"] and t["chunk_escalations"] == 2
    assert t["pipe"].hs["slot_context"]["source"] == "props"
    assert result["status"] == "completed"


def test_balanced_resume_restarts_pending_chapter(balanced_case):
    result, t = balanced_case.run("resume")
    assert result["status"] in {"paused", "quota_wait_5h"}
    pipe = t["pipe"]
    assert pipe.run_translation_loop()["status"] == "completed"
    assert t["promotes"] == 1 and t["local_translate"] == 2
    events = [
        json.loads(row)
        for row in (pipe.run_dir / "hybrid-quality.jsonl").read_text().splitlines()
    ]
    assert len({row["attempt_id"] for row in events}) == 2
    assert t["releases"] == 1


def test_balanced_repair_crash_does_not_repeat_a_sent_patch(balanced_case):
    result, t = balanced_case.run("patch_crash")
    assert result["status"] == "completed"
    assert t["manager"].restarted == t["repairs"] == 1
    assert t["pipe"].hs["local_surgical_repairs"] == {"attempted": 1, "succeeded": 0}
    assert len(t["tracer"].summary.invocations) == 3


@pytest.mark.parametrize("scenario", ["resume_whole", "resume_preflight"])
def test_balanced_resume_final_whole_attempt(balanced_case, scenario):
    result, t = balanced_case.run(scenario)
    assert result["status"] in {"paused", "quota_wait_5h"}
    old = t["pipe"]
    assert t["journal"].get_attempts(old.config.run_id, "chapter_1") == 2
    manager = _FakeManager()
    pipe, tracer, journal = _make_pipeline(
        t["ws"], old.config, manager, old.llama_runner, old.agy_runner
    )
    assert pipe.run_translation_loop()["status"] == "completed"
    assert (
        manager.started == 0
        and t["local_translate"] == 1
        and t["chunk_escalations"] == 1
    )
    assert journal.get_attempts(old.config.run_id, "chapter_1") == 3
    assert [inv["attempt"] for inv in tracer.summary.invocations] == [3]
    assert t["promoted_attempt"] == 3


def test_balanced_local_uses_reservation(balanced_case):
    result, t = balanced_case.run("second")
    assert result["status"] == "completed"
    assert t["promoted_attempt"] == 2
    assert "attempt-02" in t["promoted_path"]


def test_balanced_post_agy_crash_metadata(balanced_case):
    result, t = balanced_case.run("post_crash")
    assert result["status"] == "completed"
    failed = [
        inv for inv in t["tracer"].summary.invocations if inv["status"] == "failed"
    ]
    assert [inv["subphase"] for inv in failed] == ["post_agy_repair"]


def test_balanced_unsent_overflow_no_usage(balanced_case):
    result, t = balanced_case.run("unsent")
    assert result["status"] == "completed"
    assert len(t["tracer"].summary.invocations) == 2


def test_balanced_required_overflow_preserves_measured_object(
    balanced_case, monkeypatch
):
    from dich_truyen_agent.orchestrator import hybrid, hybrid_prompt

    measured = []
    original = hybrid_prompt.prompt_tokens

    def measure(messages):
        measured.append(messages)
        return original(messages)

    monkeypatch.setattr(hybrid_prompt, "prompt_tokens", measure)
    monkeypatch.setattr(
        hybrid,
        "select_glossary",
        lambda raw, ctx: hybrid_prompt.PromptGlossary(
            ("Tên bắt buộc " * 145,), (), True
        ),
    )
    result, t = balanced_case.run("clean")
    assert result["status"] == "completed"
    assert len(measured) == len(t["sent"]) == 2
    for sent, expected in zip(t["sent"], measured, strict=True):
        assert sent is expected
        assert "Tên bắt buộc " * 145 in sent[1]["content"]
    assert t["pipe"]._prompt_meta["required_glossary_overflow"]
    assert len(t["pipe"]._prompt_meta["effective_style_digest"]) == 64


@pytest.mark.parametrize("size", [201, 116])
def test_balanced_short_chapter_tail(tmp_path, size):
    ws = _setup_workspace(tmp_path, {1: "风" * 900 + "。", 2: "雨" * (size - 1) + "。"})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        hybrid_quality_profile="balanced",
        hybrid_glossary_mode="off",
        stop_after="translate",
        seed_chapters=0,
    )
    sent = []

    def translate(**kw):
        sent.append(kw["messages"][1]["content"])
        text = (
            _BAL_HEADER + "Gió nhẹ thổi qua đồng. " * 130
            if len(sent) == 1
            else "# Chương 2: Mưa\n\n" + "Mưa rơi trên mái. " * (size // 5)
        )
        return LocalCompletionResult(
            content=text.strip(),
            wall_seconds=0.1,
            finish_reason="stop",
            requested_max_tokens=kw["max_tokens"],
        )

    local = _FakeLocalRunner(translate)
    local.translate_balanced = translate
    pipe, _, _ = _make_pipeline(ws, cfg, _FakeManager(), local)
    result = pipe.run_translation_loop()
    assert len(sent) == 2, result
    previous = (ws / "translations/0001-ch1.txt").read_text(encoding="utf8")
    assert len(previous) > 2500
    assert (
        "không dịch lại" in sent[1]
        and f"<tail>\n{previous[-2500:]}\n</tail>" in sent[1]
    )
    assert "Gió nhẹ" not in (ws / "translations/0002-ch2.txt").read_text(
        encoding="utf8"
    )


def test_b2c_synthetic_regions():
    from tools.hybrid_benchmark.run import run_b2c
    from dich_truyen_agent.models import GlossaryContext
    from dich_truyen_agent.orchestrator.hybrid_chunks import rebuild_source

    raw = (
        ("甲" * 100 + "。\n") * 32 + "---\n" + ("乙" * 100 + "。\n") * 36 + "***\n丙。"
    )
    offsets = [0, raw.index("乙"), raw.index("丙")]
    inputs = dict(
        book="fake", raw=raw, ctx=GlossaryContext(chapter_id=7, terms={}), tone="modern"
    )

    def review(variant, plans):
        assert rebuild_source(raw, list(plans)) == raw
        return offsets

    rows = run_b2c(**inputs, role_errors=review)
    assert [r["chunk_count"] for r in rows] == [2, 4, 2]
    assert rows[-1]["chunks"][0]["boundary_after"]["start"] == raw.index("---")
    for row in rows:
        assert row["source_span"] == [0, len(raw)]
        assert row["role_errors"] == offsets
        assert [i for chunk in row["chunks"] for i in chunk["role_errors"]] == offsets
        assert row["chunks"][0]["reason"] in {
            "threshold",
            "explicit_target",
            "adaptive",
        }
        for marker in ("---", "***"):
            with pytest.raises(ValueError, match="outside source prose"):
                run_b2c(
                    **inputs,
                    role_errors=lambda variant, plans: (
                        [raw.index(marker)] if variant == row["variant"] else []
                    ),
                )


@pytest.mark.parametrize("mode", ["local", "agy", "off"])
def test_balanced_mining_timing_and_limits(tmp_path, monkeypatch, mode):
    from types import SimpleNamespace
    from dich_truyen_agent.orchestrator import hybrid, hybrid_glossary as hg

    for module in (hybrid, hg):
        monkeypatch.setattr(
            module, "extract_window_glossary_candidates", lambda *a, **k: []
        )
    ws = _setup_workspace(tmp_path, {1: "魏檗笑道。崔瀺看着他。" + "风" * 200 + "。"})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_quality_profile="balanced",
        hybrid_glossary_mode=mode,
        hybrid_glossary_batch_candidates=1,
        stop_after="translate",
    )
    events = []

    def mine(**kw):
        events.append(
            (
                "local",
                (ws / "translations" / "0001-ch1.txt").exists(),
                len(kw["candidates"]),
            )
        )
        term = GlossaryTerm(
            translation="Fake", category="character", source="chapter_1_proposal"
        )
        return (
            {k: term for k in ["陈平安", "魏檗", "崔瀺"]},
            ["未知"],
            LocalCompletionResult(content="{}", wall_seconds=0.1),
        )

    def translate(**kw):
        events.append("translate")
        return LocalCompletionResult(content=_BAL_GOOD, wall_seconds=0.1)

    def send(prompt, **kw):
        events.append("agy")
        Path(prompt.split("output_yaml: ")[1].splitlines()[0]).write_text(
            "accepted: {}\nrejected: []"
        )
        return _make_turn_result()

    local = _FakeLocalRunner(translate, glossary_fn=mine)
    local.translate_balanced = translate
    agy = SimpleNamespace(
        open_translation_session=lambda **kw: SimpleNamespace(
            send_turn=send, close=lambda: None
        )
    )
    pipe, _, _ = _make_pipeline(ws, cfg, _FakeManager(), local, agy_runner=agy)
    assert pipe.run_translation_loop()["status"] == "completed"
    assert (
        events
        == {
            "agy": ["agy", "agy", "translate"],
            "off": ["translate"],
            "local": ["translate", ("local", True, 1)],
        }[mode]
    )
    terms = _load_glossary(workspace_paths(ws.parent, ws.name)).terms
    assert terms["陈平安"].translation == "Trần Bình An"
    assert len({"魏檗", "崔瀺"} & terms.keys()) == int(mode == "local")
    assert not hg.load_rejected_candidates(ws)


def test_balanced_whole_chapter_rejection_formats_actionable_details(tmp_path: Path):
    import re
    from types import SimpleNamespace
    from dich_truyen_agent.orchestrator.hybrid import _Rejected
    from dich_truyen_agent.orchestrator.hybrid_policy import Finding, QualityDecision

    decision = QualityDecision(
        "FAIL",
        (
            Finding(
                "modern_pronoun",
                "FAIL",
                "escalate",
                297,
                {"phrase": "cậu ta"},
            ),
            Finding(
                "missing_scene_dividers",
                "FAIL",
                "escalate",
                None,
                {"expected": 2, "actual": 0},
            ),
        ),
        "escalate",
        "modern_pronoun",
        {},
    )
    err = str(_Rejected(decision))
    assert "modern_pronoun:cậu ta (line 297)" in err
    assert "missing_scene_dividers (expected=2, actual=0)" in err

    # End-to-end balanced fallback retry receives actionable detail in Attempt 3 prompt.
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 350}, tone="archaic")
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_quality_profile="balanced",
        hybrid_glossary_mode="off",
        max_chapter_attempts=3,
        stop_after="translate",
    )
    prompts: list[str] = []
    body_bad = (
        "Trần Bình An bước đi thật chậm. " * 25 + "\n\nĐột nhiên cậu ta dừng lại."
    )
    body_good = "Trần Bình An bước đi thật chậm. " * 25 + "\n\nĐột nhiên hắn dừng lại."

    def translate_local(**kw):
        return LocalCompletionResult(content="", wall_seconds=0.1, finish_reason="stop")

    def send(prompt, **kw):
        prompts.append(prompt)
        m = re.search(r"(?:output_txt|staged_txt):\s*(\S+)", prompt)
        assert m is not None
        out = Path(m.group(1))
        if len(prompts) <= 2:
            # Call 1 (chunk_escalation) and Call 2 (fallback Attempt 2) fail with modern_pronoun
            out.write_text(f"# Chương 1: Mở\n\n{body_bad}", encoding="utf-8")
        else:
            # Call 3 (fallback Attempt 3) fixes it cleanly
            out.write_text(f"# Chương 1: Mở\n\n{body_good}", encoding="utf-8")
        return _make_turn_result()

    local = _FakeLocalRunner(
        translate_local,
        repair_fn=lambda **kw: (
            [],
            LocalCompletionResult(
                content='{"patches": []}', wall_seconds=0.1, finish_reason="stop"
            ),
        ),
    )
    local.translate_balanced = translate_local
    agy = SimpleNamespace(
        open_translation_session=lambda **kw: SimpleNamespace(
            send_turn=send, close=lambda: None
        )
    )
    pipe, _, _ = _make_pipeline(ws, cfg, _FakeManager(), local, agy_runner=agy)
    result = pipe.run_translation_loop()
    assert result["status"] == "completed"
    assert len(prompts) == 3
    assert "modern_pronoun:cậu ta (line 5)" in prompts[2]


def test_maybe_mine_local_window_subbatch_40_and_focused_excerpt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dich_truyen_agent.models import (
        BookGlossary,
        BookState,
        ChapterCatalog,
        GlossaryTerm,
    )
    from dich_truyen_agent.orchestrator import hybrid as hybrid_mod
    from dich_truyen_agent.orchestrator.hybrid_glossary import GlossaryCandidate
    from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model

    def _run_case(slug: str, cand_count: int) -> list[tuple[int, int]]:
        ws = _setup_workspace(tmp_path / slug, {1: "陈平安" + "走" * 250})
        # Seed 35 glossary terms; only 25 share CJK chars with candidates
        terms = {
            f"{chr(0x4E00 + i)}{chr(0x5000 + i)}": GlossaryTerm(
                source=f"{chr(0x4E00 + i)}{chr(0x5000 + i)}",
                translation=f"Từ {i}",
                category="other",
            )
            for i in range(35)
        }
        paths = workspace_paths(ws.parent, ws.name)
        atomic_write_yaml(paths.glossary, BookGlossary(terms=terms))
        cands = [
            GlossaryCandidate(
                term=f"{chr(0x4E00 + (i % 25))}{chr(0x5000 + (i % 25))}",
                frequency=5,
                snippets=["s"],
            )
            for i in range(cand_count)
        ]
        monkeypatch.setattr(
            hybrid_mod,
            "extract_window_glossary_candidates",
            lambda *_a, **_kw: cands,
        )
        calls: list[tuple[int, int]] = []

        def _fake_glossary(
            *,
            chapter_id: int,
            candidates: list[dict[str, Any]],
            existing_glossary_text: str,
            **_kw: Any,
        ):
            lines = [ln for ln in existing_glossary_text.splitlines() if ln.strip()]
            calls.append((len(candidates), len(lines)))
            return (
                {},
                [],
                LocalCompletionResult(
                    content="{}", wall_seconds=0.1, finish_reason="stop"
                ),
            )

        cfg = OrchestratorConfig(
            workspace_root=ws,
            engine="hybrid",
            seed_chapters=0,
            hybrid_glossary_mode="local",
            hybrid_glossary_batch_candidates=150,
            stop_after="translate",
        )
        local = _FakeLocalRunner(
            lambda **kw: LocalCompletionResult(
                content="# Chương 1: Mở\n\nTrần Bình An bước đi. " * 20,
                wall_seconds=0.1,
                finish_reason="stop",
            ),
            glossary_fn=_fake_glossary,
        )
        pipe, _, _ = _make_pipeline(ws, cfg, _FakeManager(), local)
        catalog = load_yaml_model(paths.chapters, ChapterCatalog)
        bstate = load_yaml_model(paths.state, BookState)
        pipe._maybe_mine_local_window(catalog, bstate, 1)
        return calls

    calls_50 = _run_case("win-50", 50)
    assert [c[0] for c in calls_50] == [40, 10]
    assert all(c[1] <= 20 for c in calls_50)

    calls_100 = _run_case("win-100", 100)
    assert [c[0] for c in calls_100] == [40, 40, 20]
    assert all(c[1] <= 20 for c in calls_100)


def test_maybe_mine_easy_cloud_window_success_and_local_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from dich_truyen_agent.models import BookGlossary, BookState, ChapterCatalog
    from dich_truyen_agent.orchestrator import hybrid as hybrid_mod
    from dich_truyen_agent.orchestrator.hybrid_glossary import (
        GlossaryCandidate,
        load_rejected_candidates,
    )
    from dich_truyen_agent.storage import atomic_write_text, load_yaml_model

    ws = _setup_workspace(tmp_path / "cloud-gloss-ok", {1: "徐杜前往弟子谷。" * 20})
    paths = workspace_paths(ws.parent, ws.name)
    cands = [
        GlossaryCandidate(term="徐杜", frequency=4, snippets=["徐杜点头"]),
        GlossaryCandidate(term="弟子谷", frequency=3, snippets=["来到弟子谷"]),
        GlossaryCandidate(term="漓泉", frequency=2, snippets=["漓泉"]),
        GlossaryCandidate(term="走走", frequency=2, snippets=["走走"]),
    ]
    monkeypatch.setattr(
        hybrid_mod,
        "extract_window_glossary_candidates",
        lambda *_a, **_kw: cands,
    )
    seen_models: list[str] = []

    class _FakeSess:
        def send_turn(self, prompt: str, **_kw: Any):
            assert "徐杜" in prompt
            payload = json.dumps(
                {
                    "accepted": {
                        "徐杜": {
                            "translation": "Từ Đỗ",
                            "category": "character",
                            "narrator_pronoun": "ông ta",
                        },
                        "弟子谷": {
                            "translation": "Đệ Tử Cốc",
                            "category": "location",
                            "narrator_pronoun": None,
                        },
                        "漓泉": {
                            "translation": "漓 Tuyền",
                            "category": "item",
                        },
                        "额外": {
                            "translation": "Ngoài danh sách",
                            "category": "other",
                        },
                    },
                    "rejected": ["走走", "徐杜", "非候选"],
                },
                ensure_ascii=False,
            )
            return SimpleNamespace(
                exit_code=0,
                timed_out=False,
                cancelled=False,
                failure_detail=None,
                data={
                    "status": "SUCCESS",
                    "response": payload,
                    "usage": {"input_tokens": 100, "output_tokens": 50},
                },
                started_at=None,
                ended_at=None,
            )

        def close(self) -> None:
            pass

    class _FakeAgy:
        def open_translation_session(
            self, *, model: str, settings_json: str, **_kw: Any
        ):
            seen_models.append(model)
            parsed_settings = json.loads(settings_json)
            assert parsed_settings["useG1Credits"] is False
            assert parsed_settings["permissions"]["allow"] == []
            return _FakeSess()

    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        hybrid_quality_profile="easy",
        seed_chapters=0,
        translation_model="gemini-helium-medium",
        stop_after="translate",
    )
    # Force archaic tone to verify modern pronoun stripping
    atomic_write_text(paths.style, "name: tien_hiep\ntone: archaic\n")
    local_calls: list[int] = []
    local = _FakeLocalRunner(
        lambda **kw: LocalCompletionResult(
            content="# Chương 1: Mở\n\nTừ Đỗ đi. " * 20,
            wall_seconds=0.1,
            finish_reason="stop",
        ),
        glossary_fn=lambda **_kw: (
            local_calls.append(1)
            or (
                {},
                [],
                LocalCompletionResult(
                    content="{}", wall_seconds=0.1, finish_reason="stop"
                ),
            )
        ),
    )
    pipe, _, _ = _make_pipeline(ws, cfg, _FakeManager(), local)
    pipe.agy_runner = _FakeAgy()
    catalog = load_yaml_model(paths.chapters, ChapterCatalog)
    bstate = load_yaml_model(paths.state, BookState)

    assert pipe._maybe_mine_window(catalog, bstate, 1) is None
    assert seen_models == ["gemini-helium-medium"]
    assert local_calls == []
    gl = load_yaml_model(paths.glossary, BookGlossary)
    assert "徐杜" in gl.terms
    assert gl.terms["徐杜"].translation == "Từ Đỗ"
    assert gl.terms["徐杜"].narrator_pronoun is None  # modern 'ông ta' stripped
    assert "弟子谷" in gl.terms
    assert "漓泉" not in gl.terms  # CJK residue dropped
    assert "额外" not in gl.terms  # out-of-batch key dropped
    rej = load_rejected_candidates(ws)
    assert rej == {"走走"}

    # Fallback: invalid cloud JSON falls back seamlessly to local glossary mining
    ws2 = _setup_workspace(
        tmp_path / "cloud-gloss-fallback", {1: "徐杜前往弟子谷。" * 20}
    )
    paths2 = workspace_paths(ws2.parent, ws2.name)

    class _BadSess:
        def send_turn(self, *_a: Any, **_kw: Any):
            return SimpleNamespace(
                exit_code=0,
                timed_out=False,
                cancelled=False,
                failure_detail=None,
                data={"status": "SUCCESS", "response": "not valid json"},
                started_at=None,
                ended_at=None,
            )

        def close(self) -> None:
            pass

    class _BadAgy:
        def open_translation_session(self, **_kw: Any):
            return _BadSess()

    cfg2 = OrchestratorConfig(
        workspace_root=ws2,
        engine="hybrid",
        hybrid_quality_profile="easy",
        seed_chapters=0,
        translation_model="gemini-helium-medium",
        stop_after="translate",
    )
    pipe2, _, _ = _make_pipeline(ws2, cfg2, _FakeManager(), local)
    pipe2.agy_runner = _BadAgy()
    cat2 = load_yaml_model(paths2.chapters, ChapterCatalog)
    st2 = load_yaml_model(paths2.state, BookState)
    pipe2._maybe_mine_window(cat2, st2, 1)
    assert local_calls == [1]


class _EasyFakeLocalRunner(_FakeLocalRunner):
    ctx_size = 16384

    def __init__(
        self,
        chat_fn: Any,
        translate_fn: Any = None,
        repair_fn: Any = None,
    ) -> None:
        super().__init__(
            translate_fn=translate_fn
            or (lambda **kw: LocalCompletionResult(content="", wall_seconds=0.1)),
            repair_fn=repair_fn,
        )
        self._chat_fn = chat_fn

    def observed_slot_context(self) -> int:
        return 16384

    def _ensure_cjk_logit_bias(self) -> None:
        return None

    def _chat_complete(self, messages: Any, **_kw: Any) -> LocalCompletionResult:
        return self._chat_fn(messages, **_kw)


def test_author_note_local_retry_fixes_missing_number_without_escalation(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    note_raw = "更新通知\n明天加更，感谢第90位盟主。"
    ws = _setup_workspace(tmp_path / "note-fix", {1: note_raw})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v2",
        hybrid_glossary_mode="off",
        seed_chapters=0,
        stop_after="translate",
    )
    retry_prompts: list[str] = []
    agy_calls = 0

    def _chat(_messages: Any, **_kw: Any) -> LocalCompletionResult:
        return LocalCompletionResult(
            content="# Chương 1: Thông báo\n\nNgày mai đăng thêm, cảm ơn minh chủ.",
            wall_seconds=0.1,
            finish_reason="stop",
        )

    def _retry(**kw: Any) -> LocalCompletionResult:
        retry_prompts.append(kw["raw_text"])
        return LocalCompletionResult(
            content="# Chương 1: Thông báo\n\nNgày mai đăng thêm, cảm ơn minh chủ thứ 90.",
            wall_seconds=0.1,
            finish_reason="stop",
        )

    def _agy_send(_prompt: str, **_kw: Any) -> Any:
        nonlocal agy_calls
        agy_calls += 1
        raise AssertionError("Should not escalate to agy when local retry fixes note")

    agy = SimpleNamespace(
        open_translation_session=lambda **_kw: SimpleNamespace(
            send_turn=_agy_send, close=lambda: None
        )
    )
    local = _EasyFakeLocalRunner(_chat, translate_fn=_retry)
    pipe, _tracer, _journal = _make_pipeline(
        ws, cfg, _FakeManager(), local, agy_runner=agy
    )
    result = pipe.run_translation_loop()
    assert result["status"] == "completed"
    assert len(retry_prompts) == 1
    assert "90" in retry_prompts[0]
    assert agy_calls == 0
    assert pipe.hs["local_surgical_repairs"] == {"attempted": 1, "succeeded": 1}
    assert pipe.hs["local_chunks"]["repaired"] == 1
    promoted = (ws / "translations" / "0001-ch1.txt").read_text(encoding="utf-8")
    assert "90" in promoted


def test_author_note_persistent_failure_escalates_after_one_local_retry(
    tmp_path: Path,
) -> None:
    import re
    from types import SimpleNamespace

    note_raw = "更新通知\n明天加更，感谢第90位盟主。"
    ws = _setup_workspace(tmp_path / "note-esc", {1: note_raw})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v2",
        hybrid_glossary_mode="off",
        seed_chapters=0,
        stop_after="translate",
    )
    retry_calls = 0
    agy_calls = 0

    def _chat(_messages: Any, **_kw: Any) -> LocalCompletionResult:
        return LocalCompletionResult(
            content="# Chương 1: Thông báo\n\nNgày mai đăng thêm, cảm ơn minh chủ.",
            wall_seconds=0.1,
            finish_reason="stop",
        )

    def _retry(**_kw: Any) -> LocalCompletionResult:
        nonlocal retry_calls
        retry_calls += 1
        return LocalCompletionResult(
            content="# Chương 1: Thông báo\n\nNgày mai đăng thêm, cảm ơn các bạn.",
            wall_seconds=0.1,
            finish_reason="stop",
        )

    def _agy_send(prompt: str, **_kw: Any) -> Any:
        nonlocal agy_calls
        agy_calls += 1
        m = re.search(r"(?:output_txt|staged_txt):\s*(\S+)", prompt)
        assert m is not None
        Path(m.group(1)).write_text(
            "# Chương 1: Thông báo cập nhật\n\nNgày mai đăng thêm, cảm ơn minh chủ thứ 90.",
            encoding="utf-8",
        )
        return _make_turn_result()

    agy = SimpleNamespace(
        open_translation_session=lambda **_kw: SimpleNamespace(
            send_turn=_agy_send, close=lambda: None
        )
    )
    local = _EasyFakeLocalRunner(_chat, translate_fn=_retry)
    pipe, _tracer, _journal = _make_pipeline(
        ws, cfg, _FakeManager(), local, agy_runner=agy
    )
    result = pipe.run_translation_loop()
    assert result["status"] == "completed"
    assert retry_calls == 1
    assert agy_calls == 1
    assert pipe.hs["local_surgical_repairs"] == {"attempted": 1, "succeeded": 0}


def test_bracket_fidelity_mismatch_triggers_local_repair_lines(
    tmp_path: Path,
) -> None:
    raw = "第一章 山门\n林青推开山门，他看见【灵石+50】。"
    ws = _setup_workspace(tmp_path / "bk-repair", {1: raw})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v2",
        hybrid_glossary_mode="off",
        seed_chapters=0,
        stop_after="translate",
    )
    captured_bad_lines: list[list[dict[str, Any]]] = []

    def _chat(_messages: Any, **_kw: Any) -> LocalCompletionResult:
        return LocalCompletionResult(
            content="# Chương 1: Sơn Môn\n\nLâm Thanh đẩy cửa sơn môn, hắn thấy [Linh thạch].",
            wall_seconds=0.1,
            finish_reason="stop",
        )

    def _repair(**kw: Any) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
        captured_bad_lines.append(list(kw["bad_lines"]))
        return (
            [
                {
                    "line": 3,
                    "text": "Lâm Thanh đẩy cửa sơn môn, hắn thấy [Linh thạch +50].",
                }
            ],
            LocalCompletionResult(content="{}", wall_seconds=0.1, finish_reason="stop"),
        )

    local = _EasyFakeLocalRunner(_chat, repair_fn=_repair)
    pipe, _tracer, _journal = _make_pipeline(ws, cfg, _FakeManager(), local)
    result = pipe.run_translation_loop()
    assert result["status"] == "completed"
    assert len(captured_bad_lines) == 1
    assert "50" in captured_bad_lines[0][0]["reason"]
    promoted = (ws / "translations" / "0001-ch1.txt").read_text(encoding="utf-8")
    assert "[Linh thạch +50]" in promoted
    assert pipe.hs["local_surgical_repairs"] == {"attempted": 1, "succeeded": 1}
    assert pipe.hs["local_chunks"]["repaired"] == 1


def test_bracket_fidelity_unresolved_after_repair_does_not_count_as_succeeded(
    tmp_path: Path,
) -> None:
    raw = "第一章 山门\n林青推开山门，他看见【灵石+50】。"
    ws = _setup_workspace(tmp_path / "bk-repair-fail", {1: raw})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v2",
        hybrid_glossary_mode="off",
        seed_chapters=0,
        stop_after="translate",
    )
    captured_bad_lines: list[list[dict[str, Any]]] = []

    def _chat(_messages: Any, **_kw: Any) -> LocalCompletionResult:
        return LocalCompletionResult(
            content="# Chương 1: Sơn Môn\n\nLâm Thanh đẩy cửa sơn môn, hắn thấy [Linh thạch].",
            wall_seconds=0.1,
            finish_reason="stop",
        )

    def _repair(**kw: Any) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
        captured_bad_lines.append(list(kw["bad_lines"]))
        return (
            [
                {
                    "line": 3,
                    "text": "Lâm Thanh đẩy cửa sơn môn, hắn trông thấy [Linh thạch].",
                }
            ],
            LocalCompletionResult(content="{}", wall_seconds=0.1, finish_reason="stop"),
        )

    local = _EasyFakeLocalRunner(_chat, repair_fn=_repair)
    pipe, _tracer, _journal = _make_pipeline(ws, cfg, _FakeManager(), local)
    result = pipe.run_translation_loop()
    assert result["status"] == "completed"
    assert len(captured_bad_lines) == 1
    assert "50" in captured_bad_lines[0][0]["reason"]
    assert pipe.hs["local_surgical_repairs"]["attempted"] == 1
    assert pipe.hs["local_surgical_repairs"]["succeeded"] == 0
    assert pipe.hs["local_chunks"]["repaired"] == 0


def test_severe_bracket_collapse_after_local_repair_escalates_to_agy(
    tmp_path: Path,
) -> None:
    import re
    from types import SimpleNamespace

    raw = "第一章 系统\n" + "\n".join(f"【提示{i}】" for i in range(10))
    ws = _setup_workspace(tmp_path / "bk-collapse", {1: raw})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v2",
        hybrid_glossary_mode="off",
        seed_chapters=0,
        stop_after="translate",
    )
    esc_called = {"n": 0}

    def _chat(_messages: Any, **_kw: Any) -> LocalCompletionResult:
        # Collapse 10 bracket pairs down to 4 (missing=6, severe!)
        return LocalCompletionResult(
            content="# Chương 1: Hệ Thống\n\n"
            + "\n".join(f"[Thông báo {i}]" for i in range(4)),
            wall_seconds=0.1,
            finish_reason="stop",
        )

    def _repair(**_kw: Any) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
        return (
            [],
            LocalCompletionResult(content="{}", wall_seconds=0.1, finish_reason="stop"),
        )

    class _FakeEscSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            esc_called["n"] += 1
            m = re.search(r"(?:output_txt|staged_txt):\s*(\S+)", prompt)
            assert m is not None
            Path(m.group(1)).write_text(
                "# Chương 1: Hệ Thống\n\n"
                + "\n".join(f"[Thông báo {i}]" for i in range(10)),
                encoding="utf-8",
            )
            return _make_turn_result()

        def close(self) -> None:
            pass

    agy = SimpleNamespace(open_translation_session=lambda **kw: _FakeEscSession())
    local = _EasyFakeLocalRunner(_chat, repair_fn=_repair)
    pipe, _tracer, _journal = _make_pipeline(
        ws, cfg, _FakeManager(), local, agy_runner=agy
    )
    result = pipe.run_translation_loop()
    assert result["status"] == "completed"
    assert esc_called["n"] == 1
