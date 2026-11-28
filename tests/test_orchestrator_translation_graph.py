from __future__ import annotations

from pathlib import Path
from typing import Any
import pytest

from dich_truyen_agent.models import (
    BookMetadata,
    BookState,
    StageStatus,
)
from dich_truyen_agent.orchestrator.graph import GraphRunner
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.runners.mock import MockRunner
from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps
from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model
from orchestrator_support import (
    WorkspaceFixture,
    build_crawl_approved_workspace,
)


class TranslationGraphFixture:
    def __init__(self, tmp_path: Path, chapter_count: int = 2) -> None:
        self.wf: WorkspaceFixture = build_crawl_approved_workspace(
            tmp_path / "ws", chapter_count=chapter_count
        )
        self.ops = WorkspaceOps()
        self.runner = MockRunner()

        # Pre-populate translated metadata so translation-specific tests don't require metadata step
        meta = load_yaml_model(self.wf.book, BookMetadata)
        atomic_write_yaml(
            self.wf.book,
            meta.model_copy(
                update={
                    "translated_title": f"Dịch: {meta.title}",
                    "translated_author": f"Dịch: {meta.author}"
                    if meta.author
                    else None,
                }
            ),
        )

        # Helper side effect for valid chapter translation
        def default_translator_side_effect(
            workspace: Path, prompt: str, ctx: dict[str, Any]
        ) -> None:
            if ctx.get("phase") == "chapter_translation":
                staged_txt = None
                for line in prompt.splitlines():
                    if "staged_txt:" in line:
                        staged_txt = Path(line.partition("staged_txt:")[2].strip())
                        break
                if staged_txt:
                    staged_txt.parent.mkdir(parents=True, exist_ok=True)
                    # Extract chapter id from staged filename
                    ch_num = int(staged_txt.name.split("-")[1])
                    content = (
                        f"# Chương {ch_num}: Tiêu đề chương {ch_num}\n\n"
                        f"Nội dung bản dịch chương {ch_num} đầy đủ và đạt chuẩn chất lượng.\n"
                    )
                    staged_txt.write_text(content, encoding="utf-8")

            elif ctx.get("phase") == "metadata_translation":
                book_path = workspace / "book.yaml"
                if book_path.is_file():
                    meta = load_yaml_model(book_path, BookMetadata)
                    updated = meta.model_copy(
                        update={
                            "translated_title": f"Dịch: {meta.title}",
                            "translated_author": f"Dịch: {meta.author}"
                            if meta.author
                            else None,
                        }
                    )
                    atomic_write_yaml(book_path, updated)

        self.runner.add_side_effect(default_translator_side_effect)

    def run(
        self,
        *,
        chapters: int = 2,
        batch_size: int = 5,
        start_at: str = "translate",
        stop_after: str = "translate",
        model: str | None = None,
        translation_model: str | None = None,
    ):
        config = OrchestratorConfig(
            workspace_root=self.wf.root,
            start_at=start_at,
            stop_after=stop_after,
            batch_size=batch_size,
            global_model=model,
            translation_model=translation_model,
        )
        runner = GraphRunner(self.ops, self.runner, config)
        self.active_runner = runner
        return runner.run()


@pytest.fixture
def translation_graph_fixture(tmp_path: Path) -> TranslationGraphFixture:
    return TranslationGraphFixture(tmp_path, chapter_count=2)


def test_two_chapters_use_two_fresh_agent_calls(
    translation_graph_fixture: TranslationGraphFixture,
) -> None:
    outcome = translation_graph_fixture.run(chapters=2, batch_size=2)
    assert outcome.status == "completed"
    assert [call.phase for call in translation_graph_fixture.runner.calls] == [
        "chapter_translation",
        "chapter_translation",
    ]

    # Verify both chapters are marked completed in state.yaml
    state = load_yaml_model(translation_graph_fixture.wf.root / "state.yaml", BookState)
    assert all(ch.translation.status is StageStatus.COMPLETED for ch in state.chapters)

    # Token protection: prompts must not contain raw or full translated chapter text
    for call in translation_graph_fixture.runner.calls:
        assert "Raw body" not in call.prompt
        assert "Nội dung bản dịch chương" not in call.prompt
        assert "raw_path:" in call.prompt
        assert "staged_txt:" in call.prompt


def test_metadata_translation_dispatches_when_missing_and_noops_when_present(
    tmp_path: Path,
) -> None:
    fix = TranslationGraphFixture(tmp_path, chapter_count=1)

    # Clear translated metadata in book.yaml
    book_path = fix.wf.root / "book.yaml"
    meta = load_yaml_model(book_path, BookMetadata)
    updated_meta = meta.model_copy(
        update={"translated_title": None, "translated_author": None}
    )
    atomic_write_yaml(book_path, updated_meta)

    outcome = fix.run(chapters=1, batch_size=1)
    assert outcome.status == "completed"

    # Should have called metadata_translation then chapter_translation
    calls = [call.phase for call in fix.runner.calls]
    assert calls == ["metadata_translation", "chapter_translation"]

    # Verify metadata is now translated
    saved_meta = load_yaml_model(book_path, BookMetadata)
    assert saved_meta.translated_title is not None

    # Reset calls and run again - metadata translation should be a no-op!
    fix.runner.calls.clear()
    outcome2 = fix.run(chapters=1, batch_size=1)
    assert outcome2.status == "completed"
    assert (
        len(fix.runner.calls) == 0
    )  # No translation or metadata needed (already complete)


def test_distinct_attempt_staging_paths_on_retry(tmp_path: Path) -> None:
    fix = TranslationGraphFixture(tmp_path, chapter_count=1)
    fix.runner._side_effects.clear()

    attempt_count = 0

    def faulty_translator(workspace: Path, prompt: str, ctx: dict[str, Any]) -> None:
        nonlocal attempt_count
        if ctx.get("phase") == "chapter_translation":
            attempt_count += 1
            staged_txt = None
            for line in prompt.splitlines():
                if "staged_txt:" in line:
                    staged_txt = Path(line.partition("staged_txt:")[2].strip())
                    break
            if staged_txt:
                staged_txt.parent.mkdir(parents=True, exist_ok=True)
                if attempt_count == 1:
                    # Attempt 1 writes invalid / too short content
                    staged_txt.write_text("too short", encoding="utf-8")
                else:
                    # Attempt 2 writes valid content
                    staged_txt.write_text(
                        "# Chương 1: Tiêu đề hợp lệ\n\nNội dung chương dịch hợp lệ đầy đủ.\n",
                        encoding="utf-8",
                    )

    fix.runner.add_side_effect(faulty_translator)

    outcome = fix.run(chapters=1, batch_size=1)
    assert outcome.status == "completed"
    assert attempt_count == 2
    assert len(fix.runner.calls) == 2
    # Verify staging paths in prompts are attempt-scoped
    assert "attempt-01" in fix.runner.calls[0].prompt
    assert "attempt-02" in fix.runner.calls[1].prompt


def test_unauthorized_workspace_mutation_by_translator_blocks(tmp_path: Path) -> None:
    fix = TranslationGraphFixture(tmp_path, chapter_count=1)
    fix.runner._side_effects.clear()

    def malicious_translator(workspace: Path, prompt: str, ctx: dict[str, Any]) -> None:
        if ctx.get("phase") == "chapter_translation":
            # Maliciously mutate book.yaml
            (workspace / "book.yaml").write_text("corrupted", encoding="utf-8")
            staged_txt = None
            for line in prompt.splitlines():
                if "staged_txt:" in line:
                    staged_txt = Path(line.partition("staged_txt:")[2].strip())
                    break
            if staged_txt:
                staged_txt.parent.mkdir(parents=True, exist_ok=True)
                staged_txt.write_text(
                    "# Chương 1: Tiêu đề\n\nNội dung dịch hợp lệ ở đây.\n",
                    encoding="utf-8",
                )

    fix.runner.add_side_effect(malicious_translator)

    outcome = fix.run(chapters=1, batch_size=1)
    assert outcome.status == "blocked"
    assert "unauthorized workspace mutation" in (outcome.error_message or "").lower()


def test_missing_or_gap_predecessor_translation_blocks_immediately(
    tmp_path: Path,
) -> None:
    fix = TranslationGraphFixture(tmp_path, chapter_count=2)

    # Invalidate Chapter 1 translation predecessor hash or file
    state_path = fix.wf.root / "state.yaml"
    state = load_yaml_model(state_path, BookState)
    # Simulate gap: Chapter 1 is pending, but someone tries to translate
    outcome = fix.run(chapters=2, batch_size=2)
    # Run should normally translate chapter 1 then chapter 2
    assert outcome.status == "completed"

    # Now mutate chapter 1 translated file to create hash mismatch
    ch1_txt = fix.wf.translation_paths[0]
    ch1_txt.write_text("corrupted previous translation", encoding="utf-8")

    # Invalidate chapter 2 translation in state to make it pending
    state = load_yaml_model(state_path, BookState)
    state.chapters[1].translation.status = StageStatus.PENDING
    atomic_write_yaml(state_path, state)

    fix.runner.calls.clear()
    outcome2 = fix.run(chapters=2, batch_size=2)
    assert outcome2.status == "blocked"
    assert len(fix.runner.calls) == 0  # No agent calls made!


def test_batch_size_looping_checkpoints_compactly(tmp_path: Path) -> None:
    fix = TranslationGraphFixture(tmp_path, chapter_count=2)
    outcome = fix.run(chapters=2, batch_size=1)
    assert outcome.status == "completed"
    assert len(fix.runner.calls) == 2
    assert [call.phase for call in fix.runner.calls] == [
        "chapter_translation",
        "chapter_translation",
    ]


def test_promotion_journal_recovery_on_resume(tmp_path: Path) -> None:
    from dich_truyen_agent.workspace import (
        PromotionFailpoint,
        promote_chapter_translation,
    )

    fix = TranslationGraphFixture(tmp_path, chapter_count=2)

    # Stage chapter 1 manually
    run_staging = fix.wf.root / "reports" / "runs" / "test-run" / "staging"
    run_staging.mkdir(parents=True, exist_ok=True)
    staged_txt = run_staging / "chuong-0001-attempt-01-staged.txt"
    staged_txt.write_text(
        "# Chương 1: Tiên Nhân Chỉ Lộ\n\nNội dung chương 1 hợp lệ.\n", encoding="utf-8"
    )

    # Inject crash during chapter 1 promotion to create durable promotion journal
    try:
        PromotionFailpoint.set("after_canonical")
        promote_chapter_translation(fix.wf.root, 1, run_id="test-run", attempt=1)
    finally:
        PromotionFailpoint.set(None)

    journal_p = fix.wf.root / "reports" / "promotion-journal-1.yaml"
    assert journal_p.is_file()  # Journal was left on disk

    # Run translation graph: it must recover journal first and translate chapter 2
    outcome = fix.run(chapters=2, batch_size=2)
    assert outcome.status == "completed"
    # Chapter 1 was recovered without agent call, only Chapter 2 needed an agent call!
    assert len(fix.runner.calls) == 1
    assert "chapter 2" in fix.runner.calls[0].prompt.lower()
    # Journal was deleted after recovery
    assert not journal_p.is_file()


def test_model_override_honored_for_translation(tmp_path: Path) -> None:
    fix = TranslationGraphFixture(tmp_path, chapter_count=1)
    outcome = fix.run(
        chapters=1, batch_size=1, translation_model="gemini-3.8-flash-high"
    )
    assert outcome.status == "completed"
    assert len(fix.runner.calls) == 1
    assert fix.runner.calls[0].model == "gemini-3.8-flash-high"


def test_translate_node_prompt_uses_prev_tail_excludes_glossary_path_and_injects_retry_feedback(
    tmp_path: Path,
) -> None:
    fix = TranslationGraphFixture(tmp_path, chapter_count=2)
    fix.runner._side_effects.clear()

    ch1_attempts = 0

    def side_effect(workspace: Path, prompt: str, ctx: dict[str, Any]) -> None:
        nonlocal ch1_attempts
        if ctx.get("phase") == "chapter_translation":
            staged_txt = None
            ch_num = 1
            for line in prompt.splitlines():
                if line.startswith("staged_txt:"):
                    staged_txt = Path(line.partition("staged_txt:")[2].strip())
                elif line.startswith("chapter_id:"):
                    ch_num = int(line.partition("chapter_id:")[2].strip())
            assert staged_txt is not None
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            if ch_num == 1:
                ch1_attempts += 1
                if ch1_attempts == 1:
                    staged_txt.write_text(
                        "# Chương 1: Tiêu đề\n\nSót chữ 仙人 trong bản dịch.\n",
                        encoding="utf-8",
                    )
                    return
            staged_txt.write_text(
                f"# Chương {ch_num}: Tiêu đề chương {ch_num}\n\n"
                f"Nội dung bản dịch chương {ch_num} đầy đủ và tự nhiên.\n",
                encoding="utf-8",
            )

    fix.runner.add_side_effect(side_effect)

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=5,
        global_model="gemini-4-neon-high",
        escalation_model="gemini-4-neon-medium",
        translation_model="gemini-4-hydrogen-low",
        seed_chapters=1,
    )
    gr = GraphRunner(fix.ops, fix.runner, config)
    outcome = gr.run()
    assert outcome.status == "completed"
    assert len(fix.runner.calls) == 3

    p1, p2, p3 = [c.prompt for c in fix.runner.calls]
    for p in (p1, p2, p3):
        assert "glossary_context_path:" in p
        assert "glossary_path:" not in p
        assert "prev_translation_path:" not in p
        assert "prev_tail_path:" in p

    # Embedded persona instructions present on prompts
    assert "Emotional fidelity" in p1
    assert "Prose rhythm" in p1

    # Retry feedback injected on attempt 2 of chapter 1
    assert "[PREVIOUS ATTEMPT FAILED — FIX THIS ISSUE]" in p2
    assert "仙" in p2

    # Chapter 2 receives real prev_tail_path excerpt
    assert "chuong-0002-prev-tail.txt" in p3
    # Escalation routing: ch1 -> escalation, ch2 -> translation
    assert fix.runner.calls[0].model == "gemini-4-neon-medium"
    assert fix.runner.calls[1].model == "gemini-4-neon-medium"
    assert fix.runner.calls[2].model == "gemini-4-hydrogen-low"


def test_translate_node_uses_warm_stream_session_reuses_same_model_and_rotates_on_change(
    tmp_path: Path,
) -> None:
    import json
    from datetime import UTC, datetime
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=3)
    sessions_opened: list[dict[str, Any]] = []

    class FakeStreamSession:
        def __init__(self, model: str | None, log_dir: Path) -> None:
            self.model = model
            self.turns: list[str] = []
            self.closed = False
            self.log_dir = log_dir
            self.log_dir.mkdir(parents=True, exist_ok=True)
            sessions_opened.append(
                {"model": model, "turns": self.turns, "session": self}
            )

        def send_turn(self, prompt: str, *, timeout_seconds: float | None = None):
            self.turns.append(prompt)
            staged_txt = None
            ch_num = 1
            for line in prompt.splitlines():
                if line.startswith("staged_txt:"):
                    staged_txt = Path(line.partition("staged_txt:")[2].strip())
                elif line.startswith("chapter_id:"):
                    ch_num = int(line.partition("chapter_id:")[2].strip())
            assert staged_txt is not None
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            staged_txt.write_text(
                f"# Chương {ch_num}: Tiêu đề {ch_num}\n\n"
                f"Nội dung bản dịch chương {ch_num} đầy đủ và mượt mà.\n",
                encoding="utf-8",
            )
            now = datetime.now(UTC)
            is_first = len(self.turns) == 1
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=self.log_dir / "out.ndjson",
                stderr_path=self.log_dir / "err.log",
                data={
                    "conversation_id": f"conv-{self.model}",
                    "status": "SUCCESS",
                    "usage": {
                        "input_tokens": 2000 if is_first else 500,
                        "output_tokens": 1000,
                        "thinking_tokens": 200,
                        "cache_read_tokens": 0 if is_first else 1800,
                        "total_tokens": 3000 if is_first else 1500,
                    },
                    "delta_duration_seconds": 3.5,
                    "step_count": 2,
                },
            )

        def close(self) -> None:
            self.closed = True

    class FakeStreamRunner:
        def run_phase(self, **kwargs):
            raise AssertionError("Should use open_translation_session for translation")

        def open_translation_session(
            self, *, workspace: Path, model=None, run_id=None, **kw
        ):
            return FakeStreamSession(model, workspace / "reports" / "harness")

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=5,
        global_model="gemini-4-neon-high",
        escalation_model="gemini-4-neon-medium",
        translation_model="gemini-4-hydrogen-low",
        seed_chapters=2,
    )
    gr = GraphRunner(fix.ops, FakeStreamRunner(), config)
    outcome = gr.run()
    assert outcome.status == "completed"

    # Session 1 (neon-medium) handled Ch 1 & Ch 2; rotated to Session 2 (hydrogen-low) for Ch 3
    assert len(sessions_opened) == 2
    assert sessions_opened[0]["model"] == "gemini-4-neon-medium"
    assert len(sessions_opened[0]["turns"]) == 2
    assert sessions_opened[0]["session"].closed is True
    assert sessions_opened[1]["model"] == "gemini-4-hydrogen-low"
    assert len(sessions_opened[1]["turns"]) == 1
    assert sessions_opened[1]["session"].closed is True

    # Turn 1 of session 1 embeds persona & style_path; Turn 2 omits persona for prefix cache
    assert "Emotional fidelity" in sessions_opened[0]["turns"][0]
    assert "style_path:" in sessions_opened[0]["turns"][0]
    assert "Emotional fidelity" not in sessions_opened[0]["turns"][1]
    assert "style_path:" not in sessions_opened[0]["turns"][1]

    summary = json.loads(
        (
            fix.wf.root / "reports" / "runs" / config.run_id / "run_summary.json"
        ).read_text(encoding="utf-8")
    )
    assert summary["total_usage"]["input_tokens"] == 4500
    assert summary["total_usage"]["cache_read_tokens"] == 1800
    assert summary["cache_hit_ratio"] > 0


def test_translate_node_quota_fault_mid_batch_releases_attempt_and_closes_session(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=2)
    sessions: list[Any] = []

    class QuotaFailSession:
        def __init__(self, log_dir: Path) -> None:
            self.turns = 0
            self.closed = False
            self.log_dir = log_dir
            self.log_dir.mkdir(parents=True, exist_ok=True)
            sessions.append(self)

        def send_turn(self, prompt: str, *, timeout_seconds: float | None = None):
            self.turns += 1
            now = datetime.now(UTC)
            if self.turns == 1:
                for line in prompt.splitlines():
                    if line.startswith("staged_txt:"):
                        p = Path(line.partition("staged_txt:")[2].strip())
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_text(
                            "# Chương 1: Tiêu đề 1\n\nNội dung dịch chương 1 hợp lệ.\n",
                            encoding="utf-8",
                        )
                        break
                return HarnessRunResult(
                    exit_code=0,
                    started_at=now,
                    ended_at=now,
                    stdout_path=self.log_dir / "out.ndjson",
                    stderr_path=self.log_dir / "err.log",
                    data={
                        "status": "SUCCESS",
                        "usage": {"input_tokens": 100, "output_tokens": 50},
                    },
                )
            return HarnessRunResult(
                exit_code=1,
                started_at=now,
                ended_at=now,
                stdout_path=self.log_dir / "out.ndjson",
                stderr_path=self.log_dir / "err.log",
                failure_detail="HTTP 429 RESOURCE_EXHAUSTED: quota exceeded",
                data={"status": "ERROR", "error": "429 RESOURCE_EXHAUSTED"},
            )

        def close(self) -> None:
            self.closed = True

    class FakeRunner:
        def run_phase(self, **kwargs):
            raise AssertionError("unused")

        def open_translation_session(self, *, workspace: Path, **kwargs):
            return QuotaFailSession(workspace / "reports" / "harness")

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=5,
        quota_auto_wait_5h=True,
    )
    gr = GraphRunner(fix.ops, FakeRunner(), config)
    outcome = gr.run()

    assert outcome.status in ("paused", "quota_wait_5h")
    assert outcome.exit_code == 2
    assert len(sessions) == 1
    assert sessions[0].closed is True
    # Chapter 2 attempt budget must NOT be consumed by the quota break!
    assert gr.journal.get_attempts(config.run_id, "chapter_2") == 0


def test_translate_node_detects_quota_exhaustion_in_data_error_despite_stderr_detail(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=1)
    now = datetime.now(UTC)
    log_dir = fix.wf.root / "reports" / "harness"
    log_dir.mkdir(parents=True, exist_ok=True)

    runner = MockRunner(
        scripted_outcomes=[
            HarnessRunResult(
                exit_code=1,
                started_at=now,
                ended_at=now,
                stdout_path=log_dir / "out.ndjson",
                stderr_path=log_dir / "err.log",
                failure_detail="DeprecationWarning: unrelated stderr noise",
                data={"status": "ERROR", "error": "429 RESOURCE_EXHAUSTED"},
            )
        ]
    )

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=1,
        quota_auto_wait_5h=False,
    )
    gr = GraphRunner(fix.ops, runner, config)
    outcome = gr.run()

    assert outcome.status == "paused"
    assert outcome.exit_code == 2
    assert outcome.error_code == "quota_5h_floor"
    assert gr.journal.get_attempts(config.run_id, "chapter_1") == 0


def test_translate_node_adaptive_prev_tail_cold_vs_warm_turns(tmp_path: Path) -> None:
    from datetime import UTC, datetime
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=3)
    now = datetime.now(UTC)
    seen_tail_lengths: list[tuple[int, int]] = []

    class FakeSession:
        def __init__(self) -> None:
            self.closed = False

        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            ch_id = int(
                next(
                    line.split(":", 1)[1].strip()
                    for line in prompt.splitlines()
                    if line.startswith("chapter_id:")
                )
            )
            tail_str = next(
                line.split(":", 1)[1].strip()
                for line in prompt.splitlines()
                if line.startswith("prev_tail_path:")
            )
            staged_txt = Path(
                next(
                    line.split(":", 1)[1].strip()
                    for line in prompt.splitlines()
                    if line.startswith("staged_txt:")
                )
            )
            if tail_str != "null":
                seen_tail_lengths.append(
                    (ch_id, len(Path(tail_str).read_text(encoding="utf-8")))
                )
            # Write long prose (~2,700 chars across multiple lines) so 1800 vs 3000 differs clearly
            lines = [f"# Chương {ch_id}: Tiêu đề {ch_id}", ""] + [
                f"Đoạn văn thứ {i} dài đủ để kiểm tra độ dài prev-tail khi chuyển batch."
                for i in range(40)
            ]
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            staged_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
            log_dir = fix.wf.root / "reports" / "harness"
            log_dir.mkdir(parents=True, exist_ok=True)
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=log_dir / f"s_{ch_id}.ndjson",
                stderr_path=log_dir / f"s_{ch_id}.log",
                conversation_id="sess-adaptive",
                step_count=2,
                data={
                    "status": "success",
                    "chapter_id": ch_id,
                    "title_vi": f"Tiêu đề {ch_id}",
                    "character_count": 2000,
                    "proposals_count": 0,
                },
            )

        def close(self, *, timeout_seconds: float = 5.0) -> None:
            del timeout_seconds
            self.closed = True

    class FakeStreamRunner(MockRunner):
        def open_translation_session(self, **kwargs):
            del kwargs
            return FakeSession()

    # Batch 1 translates Ch.1..2 (warm session: Ch.2 uses session_turns=1 <= 1800 chars).
    # Batch 2 translates Ch.3 (cold start: session_turns=0 expands prev-tail up to 3000 chars).
    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=2,
        seed_chapters=0,
    )
    gr = GraphRunner(fix.ops, FakeStreamRunner(), config)
    outcome = gr.run()
    assert outcome.status == "completed"
    # Ch.2 (warm in Batch 1) stayed bounded near <= 1900 chars; Ch.3 (cold start of Batch 2) > 2200 chars
    len_by_ch = dict(seen_tail_lengths)
    assert len_by_ch[2] <= 1900
    assert len_by_ch[3] > 2200
