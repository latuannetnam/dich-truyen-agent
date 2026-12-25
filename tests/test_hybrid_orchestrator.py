from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any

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
                    translation="Kiếm Khí", category="cultivation", source="manual"
                ),
                "青云宗": GlossaryTerm(
                    translation="Thanh Vân Tông", category="sect", source="manual"
                ),
                "长生": GlossaryTerm(
                    translation="Trường Sinh", category="cultivation", source="manual"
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
            content="Trần Bình An bước đi. " * 300,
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
    )
    mgr_b = _UnavailableRestartManager()
    pipe_b, _, _ = _make_pipeline(ws_b, cfg_b, mgr_b, _FakeLocalRunner(crash_b))
    out_b = pipe_b.run_translation_loop()
    assert out_b["status"] == "blocked"
    assert out_b["error_code"] == "llama_server_unavailable"
    assert calls_b["n"] == 1
    assert mgr_b.restarted == 1
