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
        engine="agy",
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
        engine="agy",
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
    seen_tails: list[tuple[int, str, int | None]] = []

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
            tail_len = (
                len(Path(tail_str).read_text(encoding="utf-8"))
                if tail_str != "null"
                else None
            )
            seen_tails.append((ch_id, tail_str, tail_len))
            # Write long prose (~2,700 chars across multiple lines) so 3000-char cold start checks cleanly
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
                data={
                    "conversation_id": "sess-adaptive",
                    "step_count": 2,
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

    # Batch 1 translates Ch.1..2 (warm Turn 2 sets prev_tail_path=null to eliminate duplicate reading).
    # Batch 2 translates Ch.3 (cold start: session_turns=0 provides prev-tail up to 3000 chars).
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
    tail_by_ch = {
        ch_id: (tail_str, tail_len) for ch_id, tail_str, tail_len in seen_tails
    }
    assert tail_by_ch[1] == ("null", None)
    assert tail_by_ch[2] == ("null", None)
    assert "chuong-0003-prev-tail.txt" in tail_by_ch[3][0]
    assert tail_by_ch[3][1] is not None and tail_by_ch[3][1] > 2200


def _rewrite_raw_and_reapprove_crawl(
    fix: TranslationGraphFixture, raw_texts: list[str]
) -> None:
    from dich_truyen_agent.checkpoints import approve_full_crawl
    from dich_truyen_agent.models import ChapterCatalog, CrawlReport
    from dich_truyen_agent.storage import sha256_file

    catalog = load_yaml_model(fix.wf.root / "chapters.yaml", ChapterCatalog)
    state = load_yaml_model(fix.wf.root / "state.yaml", BookState)
    for ch_entry, text in zip(catalog.chapters, raw_texts, strict=True):
        raw_p = fix.wf.root / "raw" / ch_entry.raw_filename
        raw_p.write_text(text, encoding="utf-8")
        state.chapters[ch_entry.chapter_id - 1].raw.sha256 = sha256_file(raw_p)
    atomic_write_yaml(fix.wf.root / "state.yaml", state)
    report = load_yaml_model(fix.wf.report, CrawlReport)
    approve_full_crawl(fix.wf.root, report)


def test_translate_node_adaptive_budget_session_glossary_and_warm_null_inputs(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime
    from dich_truyen_agent.glossary import initialize_glossary_file
    from dich_truyen_agent.models import GlossaryContext
    from dich_truyen_agent.orchestrator import session_budget as sb
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=3)
    initialize_glossary_file(
        fix.wf.root,
        {
            "仙人": {
                "translation": "Tiên Nhân",
                "category": "character",
                "narrator_pronoun": "ông ta",
            },
            "古剑": {"translation": "Cổ Kiếm", "category": "item"},
            "灵石": {"translation": "Linh Thạch", "category": "item"},
        },
    )
    # Ch.1 uses only 仙人; Ch.2 introduces 古剑 (within Session-1 lookahead window);
    # Ch.3 introduces 灵石 (outside Session-1 window -> rotates to Session 2).
    _rewrite_raw_and_reapprove_crawl(
        fix,
        [
            "仙人 一二 " * 1500,
            "仙人 古剑 " * 1500,
            "仙人 灵石 " * 1500,
        ],
    )

    now = datetime.now(UTC)
    prompts_seen: list[tuple[int, str, str, int | None, list[str]]] = []
    sessions_opened: list[int] = []

    class AdaptiveFakeSession:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.turn = 0
            self.closed = False

        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            self.turn += 1
            kv: dict[str, str] = {}
            for line in prompt.splitlines():
                for key in (
                    "chapter_id:",
                    "glossary_context_path:",
                    "prev_tail_path:",
                    "staged_txt:",
                ):
                    if line.startswith(key):
                        kv[key[:-1]] = line.split(":", 1)[1].strip()
            ch_id = int(kv["chapter_id"])
            gl_str = kv["glossary_context_path"]
            gl_terms = (
                sorted(load_yaml_model(Path(gl_str), GlossaryContext).terms.keys())
                if gl_str != "null"
                else []
            )
            tail_str = kv["prev_tail_path"]
            tail_len = (
                len(Path(tail_str).read_text(encoding="utf-8"))
                if tail_str != "null"
                else None
            )
            prompts_seen.append((ch_id, gl_str, tail_str, tail_len, gl_terms))
            staged_txt = Path(kv["staged_txt"])
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            staged_txt.write_text(
                f"# Chương {ch_id}: Tiêu đề {ch_id}\n\n"
                + ("Tiên Nhân xuất hiện mang theo Cổ Kiếm.\n" * 600),
                encoding="utf-8",
            )
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / f"o_{ch_id}.ndjson",
                stderr_path=fix.wf.root / f"e_{ch_id}.log",
                data={
                    "conversation_id": f"sess-{self.idx}",
                    "status": "SUCCESS",
                    "usage": {
                        "input_tokens": 12000,
                        "cache_read_tokens": 180000,
                        "output_tokens": 2000,
                    },
                    "step_count": 7,
                    "llm_call_count": 3,
                    "context_tokens": 45_000 if self.turn == 1 else 68_000,
                },
            )

        def close(self) -> None:
            self.closed = True

    class AdaptiveFakeRunner:
        def open_translation_session(self, **kw):
            del kw
            idx = len(sessions_opened) + 1
            sessions_opened.append(idx)
            return AdaptiveFakeSession(idx)

    orig_target = sb.TARGET_SESSION_CONTEXT_TOKENS
    sb.TARGET_SESSION_CONTEXT_TOKENS = 75_000
    try:
        config = OrchestratorConfig(
            workspace_root=fix.wf.root,
            start_at="translate",
            stop_after="translate",
            batch_size=None,
            seed_chapters=0,
            engine="agy",
        )
        gr = GraphRunner(fix.ops, AdaptiveFakeRunner(), config)
        outcome = gr.run()
    finally:
        sb.TARGET_SESSION_CONTEXT_TOKENS = orig_target

    assert outcome.status == "completed"
    # Verify exact context_tokens and llm_call_count are recorded in run_summary.json
    import json

    summary = json.loads(
        (
            fix.wf.root / "reports" / "runs" / config.run_id / "run_summary.json"
        ).read_text(encoding="utf-8")
    )
    ch_invs = [
        i for i in summary["invocations"] if i.get("phase") == "chapter_translation"
    ]
    assert [i.get("context_tokens") for i in ch_invs] == [45_000, 68_000, 45_000]
    assert [i.get("llm_call_count") for i in ch_invs] == [3, 3, 3]
    # Ch.1 Turn 1 gets session-glossary-context preloading Ch.1..2 (仙人, 古剑) & prev_tail_path=null
    assert "session-glossary-context.yaml" in prompts_seen[0][1]
    assert prompts_seen[0][2] == "null"
    assert prompts_seen[0][4] == ["仙人", "古剑"]
    # Ch.2 (warm in session 1) gets prev_tail_path=null & glossary_context_path=null
    assert prompts_seen[1][1] == "null"
    assert prompts_seen[1][2] == "null"
    # Budget rotated before Ch.3 -> Ch.3 opens Session 2 (cold start) with session-glossary (仙人, 灵石) & 3000-char prev_tail
    assert len(sessions_opened) == 2
    assert "session-glossary-context.yaml" in prompts_seen[2][1]
    assert prompts_seen[2][4] == ["仙人", "灵石"]
    assert "chuong-0003-prev-tail.txt" in prompts_seen[2][2]
    assert prompts_seen[2][3] is not None and prompts_seen[2][3] > 2200


def test_translate_node_delta_glossary_on_warm_turn_and_retry_fallback_reset(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime
    from dich_truyen_agent.glossary import initialize_glossary_file
    from dich_truyen_agent.models import GlossaryContext
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=3)
    initialize_glossary_file(
        fix.wf.root,
        {
            "仙人": {
                "translation": "Tiên Nhân",
                "category": "character",
                "narrator_pronoun": "ông ta",
            },
        },
    )
    _rewrite_raw_and_reapprove_crawl(
        fix,
        [
            "仙人 " * 400,
            "仙人 幽冥剑 " * 200,
            "仙人 灵石 " * 200,
        ],
    )

    now = datetime.now(UTC)
    sessions: list[Any] = []
    turn_records: list[dict[str, Any]] = []

    class DeltaRetrySession:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.turn = 0
            self.closed = False

        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            self.turn += 1
            kv: dict[str, str] = {}
            for line in prompt.splitlines():
                for key in (
                    "chapter_id:",
                    "glossary_context_path:",
                    "prev_tail_path:",
                    "staged_txt:",
                    "staged_yaml:",
                ):
                    if line.startswith(key):
                        kv[key[:-1]] = line.split(":", 1)[1].strip()
            ch_id = int(kv["chapter_id"])
            gl_path = kv["glossary_context_path"]
            gl_terms: list[str] = []
            if gl_path != "null":
                ctx = load_yaml_model(Path(gl_path), GlossaryContext)
                gl_terms = sorted(ctx.terms.keys())
            tail_str = kv["prev_tail_path"]
            tail_len = (
                len(Path(tail_str).read_text(encoding="utf-8"))
                if tail_str != "null"
                else None
            )
            turn_records.append(
                {
                    "session_idx": self.idx,
                    "session_turn": self.turn,
                    "chapter_id": ch_id,
                    "glossary_context_path": gl_path,
                    "glossary_terms": gl_terms,
                    "prev_tail_path": tail_str,
                    "prev_tail_len": tail_len,
                    "has_style_path": "style_path:" in prompt,
                    "has_retry_feedback": "[PREVIOUS ATTEMPT FAILED" in prompt,
                }
            )

            staged_txt = Path(kv["staged_txt"])
            staged_yaml = Path(kv["staged_yaml"])
            staged_txt.parent.mkdir(parents=True, exist_ok=True)

            # Ch.3 Attempt 1 fails verification after seeing delta glossary for 灵石
            if ch_id == 3 and self.idx == 1:
                staged_txt.write_text("bad", encoding="utf-8")
                return HarnessRunResult(
                    exit_code=0,
                    started_at=now,
                    ended_at=now,
                    stdout_path=fix.wf.root / "o_fail.ndjson",
                    stderr_path=fix.wf.root / "e_fail.log",
                    data={"conversation_id": f"sess-{self.idx}", "status": "SUCCESS"},
                )

            if ch_id == 1:
                staged_yaml.write_text(
                    '幽冥剑:\n  translation: "U Minh Kiếm"\n  category: "item"\n',
                    encoding="utf-8",
                )
            elif ch_id == 2:
                staged_yaml.write_text(
                    '灵石:\n  translation: "Linh Thạch"\n  category: "item"\n',
                    encoding="utf-8",
                )

            lines = [f"# Chương {ch_id}: Tiêu đề {ch_id}", ""] + [
                f"Đoạn văn thứ {i} dài đủ để tạo prev-tail vượt 2200 ký tự khi cần khôi phục."
                for i in range(40)
            ]
            staged_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / f"o_{ch_id}_{self.idx}.ndjson",
                stderr_path=fix.wf.root / f"e_{ch_id}_{self.idx}.log",
                data={
                    "conversation_id": f"sess-{self.idx}",
                    "status": "SUCCESS",
                    "usage": {"input_tokens": 2000, "cache_read_tokens": 5000},
                    "step_count": 6,
                },
            )

        def close(self) -> None:
            self.closed = True

    class DeltaRetryRunner:
        def open_translation_session(self, **kw):
            del kw
            sess = DeltaRetrySession(len(sessions) + 1)
            sessions.append(sess)
            return sess

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=None,
        seed_chapters=0,
        engine="agy",
    )
    gr = GraphRunner(fix.ops, DeltaRetryRunner(), config)
    outcome = gr.run()

    assert outcome.status == "completed"
    assert len(sessions) == 2
    assert sessions[0].closed is True
    assert sessions[1].closed is True

    # Ch.1 Turn 1: full session glossary (only 仙人 exists at start), style_path present
    r1, r2, r3_fail, r3_retry = turn_records
    assert r1["chapter_id"] == 1
    assert "session-glossary-context.yaml" in r1["glossary_context_path"]
    assert r1["glossary_terms"] == ["仙人"]
    assert r1["prev_tail_path"] == "null"
    assert r1["has_style_path"] is True

    # Ch.2 Turn 2 (warm): receives ONLY delta term 幽冥剑 proposed in Ch.1, prev_tail=null
    assert r2["session_idx"] == 1
    assert r2["chapter_id"] == 2
    assert "delta-glossary-context.yaml" in r2["glossary_context_path"]
    assert r2["glossary_terms"] == ["幽冥剑"]
    assert r2["prev_tail_path"] == "null"
    assert r2["has_style_path"] is False

    # Ch.3 Attempt 1 (warm): receives delta term 灵石, then fails verification -> _close_session resets baseline
    assert r3_fail["session_idx"] == 1
    assert r3_fail["chapter_id"] == 3
    assert "delta-glossary-context.yaml" in r3_fail["glossary_context_path"]
    assert r3_fail["glossary_terms"] == ["灵石"]
    assert r3_fail["prev_tail_path"] == "null"

    # Ch.3 Attempt 2 (fresh Session 2 Turn 1): baseline was reset so gets full session glossary (仙人 + 灵石),
    # full 3000-char prev_tail_path, style_path, and retry feedback
    assert r3_retry["session_idx"] == 2
    assert r3_retry["session_turn"] == 1
    assert r3_retry["chapter_id"] == 3
    assert "session-glossary-context.yaml" in r3_retry["glossary_context_path"]
    assert r3_retry["glossary_terms"] == ["仙人", "灵石"]
    assert "chuong-0003-prev-tail.txt" in r3_retry["prev_tail_path"]
    assert r3_retry["prev_tail_len"] is not None and r3_retry["prev_tail_len"] > 2200
    assert r3_retry["has_style_path"] is True
    assert r3_retry["has_retry_feedback"] is True

    # No staging leftovers remain after promotion and session close
    staging_files = list((fix.wf.root / "staging").glob("*"))
    assert staging_files == []


def test_translate_node_mid_session_quota_probe_keeps_healthy_session_open_and_closes_on_floor(
    tmp_path: Path,
) -> None:
    import json
    from datetime import UTC, datetime, timedelta
    from dich_truyen_agent.orchestrator.quota import UltraQuotaGuard
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=3)
    now = datetime.now(UTC)

    def _usage_payload(five_h: float, weekly: float) -> str:
        r5 = (now + timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
        rw = (now + timedelta(days=2)).isoformat().replace("+00:00", "Z")
        return json.dumps(
            {
                "status": "SUCCESS",
                "command": {
                    "name": "usage",
                    "data": {
                        "groups": [
                            {
                                "name": "Gemini Models",
                                "buckets": [
                                    {
                                        "id": "gemini-5h",
                                        "window": "5h",
                                        "remaining_fraction": five_h,
                                        "reset_time": r5,
                                    },
                                    {
                                        "id": "gemini-weekly",
                                        "window": "weekly",
                                        "remaining_fraction": weekly,
                                        "reset_time": rw,
                                    },
                                ],
                            }
                        ]
                    },
                },
            }
        )

    # Probe 1 (before Ch.1): tight headroom (0.15 - 0.10 = 0.05 < 0.08) -> Ch.1 runs in Session 1
    # Probe 2 (mid-session before Ch.2): still healthy (0.14 > 0.10) -> MUST keep Session 1 open!
    # Probe 3 (mid-session before Ch.3): breaches floor (0.09 <= 0.10) -> MUST close Session 1 and pause!
    probes = iter(
        [
            _usage_payload(0.15, 0.80),
            _usage_payload(0.14, 0.80),
            _usage_payload(0.09, 0.80),
        ]
    )
    guard = UltraQuotaGuard(
        executable="agy",
        floor_5h=0.10,
        floor_weekly=0.10,
        auto_wait_5h=False,
        subprocess_runner=lambda *a, **kw: type(
            "R", (), {"returncode": 0, "stdout": next(probes), "stderr": ""}
        )(),
    )

    sessions_opened: list[Any] = []

    class ProbeSession:
        def __init__(self) -> None:
            self.turns: list[int] = []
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
            staged_txt = Path(
                next(
                    line.split(":", 1)[1].strip()
                    for line in prompt.splitlines()
                    if line.startswith("staged_txt:")
                )
            )
            self.turns.append(ch_id)
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            staged_txt.write_text(
                f"# Chương {ch_id}: Tiêu đề {ch_id}\n\n"
                f"Nội dung bản dịch chương {ch_id} hợp lệ.\n",
                encoding="utf-8",
            )
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / f"o_q_{ch_id}.ndjson",
                stderr_path=fix.wf.root / f"e_q_{ch_id}.log",
                data={
                    "conversation_id": "sess-quota",
                    "status": "SUCCESS",
                    "usage": {"input_tokens": 1000, "cache_read_tokens": 2000},
                    "step_count": 6,
                },
            )

        def close(self) -> None:
            self.closed = True

    class ProbeRunner:
        def open_translation_session(self, **kw):
            del kw
            sess = ProbeSession()
            sessions_opened.append(sess)
            return sess

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=None,
        seed_chapters=0,
        quota_floor_5h=0.10,
        quota_floor_weekly=0.10,
        quota_auto_wait_5h=False,
        engine="agy",
    )
    gr = GraphRunner(fix.ops, ProbeRunner(), config, quota_guard=guard)
    outcome = gr.run()

    assert outcome.status == "paused"
    assert outcome.exit_code == 2
    assert outcome.error_code == "quota_5h_floor"
    assert len(sessions_opened) == 1
    assert sessions_opened[0].turns == [1, 2]
    assert sessions_opened[0].closed is True
    assert gr.journal.get_attempts(config.run_id, "chapter_3") == 0

    summary = json.loads(
        (
            fix.wf.root / "reports" / "runs" / config.run_id / "run_summary.json"
        ).read_text(encoding="utf-8")
    )
    assert len(summary["quota_snapshots"]) == 3


def test_translate_node_fast_fails_recitation_to_fallback_and_returns_to_gemini(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime
    from dich_truyen_agent.orchestrator.quota import QuotaBucketStatus, QuotaSnapshot
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=2)
    now = datetime.now(UTC)

    class DualQuotaGuard:
        def __init__(self) -> None:
            self.floor_5h = 0.10
            self.floor_weekly = 0.10
            self.probed_models: list[str] = []

        def probe(self, timeout_seconds: int = 15) -> QuotaSnapshot:
            del timeout_seconds
            return QuotaSnapshot(
                captured_at=now,
                five_hour=QuotaBucketStatus(
                    bucket_id="gemini-5h", window="5h", remaining_fraction=0.90
                ),
                weekly=QuotaBucketStatus(
                    bucket_id="gemini-weekly", window="weekly", remaining_fraction=0.90
                ),
                third_party_five_hour=QuotaBucketStatus(
                    bucket_id="3p-5h", window="5h", remaining_fraction=1.0
                ),
                third_party_weekly=QuotaBucketStatus(
                    bucket_id="3p-weekly", window="weekly", remaining_fraction=1.0
                ),
                raw_available=True,
            )

        def evaluate(self, snapshot: QuotaSnapshot, *, model: str | None = None):
            from dich_truyen_agent.orchestrator.quota import UltraQuotaGuard

            if model:
                self.probed_models.append(model)
            return UltraQuotaGuard().evaluate(snapshot, model=model)

    calls: list[tuple[int, str, bool]] = []

    class RecitationSession:
        def __init__(self, model: str | None) -> None:
            self.model = model or ""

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
            staged_txt = Path(
                next(
                    line.split(":", 1)[1].strip()
                    for line in prompt.splitlines()
                    if line.startswith("staged_txt:")
                )
            )
            has_copyright_refusal = "copyright" in prompt.lower()
            calls.append((ch_id, self.model, has_copyright_refusal))

            # Ch.1 on Gemini hits copyright recitation filter inside response JSON -> fast-fail to Claude!
            if ch_id == 1 and self.model.startswith("gemini-"):
                return HarnessRunResult(
                    exit_code=0,
                    started_at=now,
                    ended_at=now,
                    stdout_path=fix.wf.root / f"o_{ch_id}.ndjson",
                    stderr_path=fix.wf.root / f"e_{ch_id}.log",
                    data={
                        "conversation_id": "sess-gem-1",
                        "status": "SUCCESS",
                        "response": '{"status":"error","error_message":"Translation output was blocked by content safety filters due to potential resemblance to existing copyrighted works."}',
                    },
                )

            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            staged_txt.write_text(
                f"# Chương {ch_id}: Tiêu đề {ch_id}\n\n"
                f"Nội dung bản dịch chương {ch_id} hoàn chỉnh.\n",
                encoding="utf-8",
            )
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / f"o_{ch_id}_{self.model}.ndjson",
                stderr_path=fix.wf.root / f"e_{ch_id}_{self.model}.log",
                data={
                    "conversation_id": f"sess-{self.model}",
                    "status": "SUCCESS",
                    "usage": {"input_tokens": 1000, "cache_read_tokens": 2000},
                },
            )

        def close(self) -> None:
            pass

    class FallbackRunner:
        def open_translation_session(self, **kw):
            return RecitationSession(kw.get("model"))

    guard = DualQuotaGuard()
    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=None,
        seed_chapters=0,
        translation_model="gemini-4-hydrogen-medium",
        escalation_model="gemini-4-neon-medium",
        fallback_model="claude-sonnet-5-5-medium",
    )
    gr = GraphRunner(fix.ops, FallbackRunner(), config, quota_guard=guard)
    outcome = gr.run()

    assert outcome.status == "completed"
    # Ch.1 skipped gemini-4-neon-medium and jumped straight to claude-sonnet-5-5-medium with clean prompt;
    # Ch.2 returned immediately to gemini-4-hydrogen-medium!
    assert calls == [
        (1, "gemini-4-hydrogen-medium", False),
        (1, "claude-sonnet-5-5-medium", False),
        (2, "gemini-4-hydrogen-medium", False),
    ]
    assert "claude-sonnet-5-5-medium" in guard.probed_models


def test_translate_node_routes_promote_failed_attempt_3_to_global_with_uncapped_glossary(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime
    from dich_truyen_agent.glossary import initialize_glossary_file
    from dich_truyen_agent.models import GlossaryContext
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult
    from dich_truyen_agent.storage import load_yaml_model

    fix = TranslationGraphFixture(tmp_path, chapter_count=1)
    # 180 terms all appearing in Ch.1 (v2.10 keeps all 180 on Attempt 1 as well as retries)
    terms = {
        f"地名{i:03d}": {"translation": f"Địa Danh {i:03d}", "category": "location"}
        for i in range(180)
    }
    initialize_glossary_file(fix.wf.root, terms)
    _rewrite_raw_and_reapprove_crawl(fix, [" ".join(terms.keys())])

    now = datetime.now(UTC)
    seen: list[tuple[int, str, int]] = []

    class PromoteFailSession:
        def __init__(self, model: str | None) -> None:
            self.model = model or ""

        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            if prompt.lstrip().startswith("[SURGICAL REPAIR"):
                return HarnessRunResult(
                    exit_code=0,
                    started_at=now,
                    ended_at=now,
                    stdout_path=fix.wf.root / f"o_repair_{len(seen)}.ndjson",
                    stderr_path=fix.wf.root / f"e_repair_{len(seen)}.log",
                    data={
                        "conversation_id": f"sess-{self.model}",
                        "status": "SUCCESS",
                        "response": '{"status": "error", "reason": "declined"}',
                    },
                )

            kv = {}
            for line in prompt.splitlines():
                for key in (
                    "chapter_id:",
                    "glossary_context_path:",
                    "staged_txt:",
                    "staged_yaml:",
                ):
                    if line.startswith(key):
                        kv[key[:-1]] = line.split(":", 1)[1].strip()
            ch_id = int(kv["chapter_id"])
            gl_ctx = load_yaml_model(Path(kv["glossary_context_path"]), GlossaryContext)
            seen.append((ch_id, self.model, len(gl_ctx.terms)))

            staged_txt = Path(kv["staged_txt"])
            staged_yaml = Path(kv["staged_yaml"])
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            staged_yaml.parent.mkdir(parents=True, exist_ok=True)

            if self.model in (
                "gemini-4-hydrogen-medium",
                "gemini-4-neon-medium",
            ):
                # Attempts 1 & 2 propose & use wrong translation -> surgical patch declined -> promote_failed
                staged_txt.write_text(
                    "# Chương 1: Tiêu đề 1\n\n"
                    + ("Đoạn văn nhắc tới Vùng Đất Xấu và Địa Danh 000. " * 60)
                    + "\n",
                    encoding="utf-8",
                )
                staged_yaml.write_text(
                    '地名179:\n  translation: "Vùng Đất Xấu"\n  category: "location"\n',
                    encoding="utf-8",
                )
            else:
                # Attempt 3 on global_model (gemini-4-neon-high) uses Địa Danh 179 cleanly
                staged_txt.write_text(
                    "# Chương 1: Tiêu đề 1\n\n"
                    + ("Đoạn văn viết đúng Địa Danh 179 hoàn chỉnh. " * 60)
                    + "\n",
                    encoding="utf-8",
                )
                staged_yaml.write_text("{}\n", encoding="utf-8")
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / f"o_{len(seen)}.ndjson",
                stderr_path=fix.wf.root / f"e_{len(seen)}.log",
                data={"conversation_id": f"sess-{self.model}", "status": "SUCCESS"},
            )

        def close(self) -> None:
            pass

    class PromoteFailRunner:
        def open_translation_session(self, **kw):
            return PromoteFailSession(kw.get("model"))

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=None,
        seed_chapters=0,
        global_model="gemini-4-neon-high",
        translation_model="gemini-4-hydrogen-medium",
        escalation_model="gemini-4-neon-medium",
        fallback_model="claude-sonnet-5-5-medium",
    )
    gr = GraphRunner(fix.ops, PromoteFailRunner(), config)
    outcome = gr.run()

    assert outcome.status == "completed", outcome.error_message
    # Attempt 1, 2, & 3 all receive uncapped 180 terms; Attempt 3 routes to global_model after promote_failed!
    assert seen == [
        (1, "gemini-4-hydrogen-medium", 180),
        (1, "gemini-4-neon-medium", 180),
        (1, "gemini-4-neon-high", 180),
    ]
    assert not (fix.wf.root / "reports" / "glossary-conflicts.yaml").exists()


def _extract_prompt_kv(prompt: str) -> dict[str, str]:
    kv: dict[str, str] = {}
    for line in prompt.splitlines():
        for key in (
            "chapter_id:",
            "glossary_context_path:",
            "prev_tail_path:",
            "staged_txt:",
            "staged_yaml:",
        ):
            if line.startswith(key):
                kv[key[:-1]] = line.split(":", 1)[1].strip()
    return kv


def test_translate_node_surgical_repairs_cjk_residue_and_keeps_warm_session(
    tmp_path: Path,
) -> None:
    import json
    from datetime import UTC, datetime
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=2)
    _rewrite_raw_and_reapprove_crawl(
        fix,
        ["仙人指路 " * 60, "炼气入体 " * 60],
    )

    now = datetime.now(UTC)
    sessions_opened: list[Any] = []

    class CjkSurgicalSession:
        def __init__(self, model: str | None) -> None:
            self.model = model
            self.turns: list[str] = []
            self.closed = False

        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            self.turns.append(prompt)
            turn_idx = len(self.turns)
            if prompt.lstrip().startswith("[SURGICAL REPAIR — JSON PATCH ONLY]"):
                assert "Dòng 3" in prompt
                assert "仙" in prompt
                assert "view_file" in prompt
                patch_json = json.dumps(
                    {
                        "status": "patched",
                        "chapter_id": 1,
                        "line_patches": [
                            {
                                "line": 3,
                                "text": "Trong rừng sâu xuất hiện một vị Tiên Nhân áo trắng.",
                            }
                        ],
                    },
                    ensure_ascii=False,
                )
                return HarnessRunResult(
                    exit_code=0,
                    started_at=now,
                    ended_at=now,
                    stdout_path=fix.wf.root / f"o_t{turn_idx}.ndjson",
                    stderr_path=fix.wf.root / f"e_t{turn_idx}.log",
                    data={
                        "conversation_id": "sess-warm-1",
                        "status": "SUCCESS",
                        "response": f"```json\n{patch_json}\n```",
                        "usage": {
                            "input_tokens": 200,
                            "cache_read_tokens": 25000,
                            "output_tokens": 80,
                        },
                        "context_tokens": 52_000,
                        "llm_call_count": 1,
                        "step_count": 1,
                    },
                )

            kv = _extract_prompt_kv(prompt)
            ch_id = int(kv["chapter_id"])
            staged_txt = Path(kv["staged_txt"])
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            body_pad = "\n".join(
                f"Đoạn văn chương {ch_id} dòng {i} miêu tả cảnh sắc thanh u trên núi cao."
                for i in range(4, 14)
            )
            if ch_id == 1:
                line3 = "Trong rừng sâu xuất hiện một vị 仙人 áo trắng."
                staged_txt.write_text(
                    f"# Chương 1: Tiên Nhân Chỉ Lộ\n\n{line3}\n{body_pad}\n",
                    encoding="utf-8",
                )
            else:
                assert "Emotional fidelity" not in prompt
                assert kv["prev_tail_path"] == "null"
                staged_txt.write_text(
                    f"# Chương 2: Luyện Khí Nhập Thể\n\nĐoạn mở đầu chương 2.\n{body_pad}\n",
                    encoding="utf-8",
                )
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / f"o_t{turn_idx}.ndjson",
                stderr_path=fix.wf.root / f"e_t{turn_idx}.log",
                data={
                    "conversation_id": "sess-warm-1",
                    "status": "SUCCESS",
                    "usage": {
                        "input_tokens": 3000 if turn_idx == 1 else 800,
                        "cache_read_tokens": 0 if turn_idx == 1 else 28000,
                        "output_tokens": 900,
                    },
                    "context_tokens": 50_000 if turn_idx == 1 else 72_000,
                    "llm_call_count": 3,
                    "step_count": 7,
                },
            )

        def close(self) -> None:
            self.closed = True

    class CjkSurgicalRunner:
        def open_translation_session(self, **kw):
            sess = CjkSurgicalSession(kw.get("model"))
            sessions_opened.append(sess)
            return sess

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=2,
        seed_chapters=0,
        engine="agy",
    )
    gr = GraphRunner(fix.ops, CjkSurgicalRunner(), config)
    outcome = gr.run()

    assert outcome.status == "completed", outcome.error_message
    assert len(sessions_opened) == 1
    assert len(sessions_opened[0].turns) == 3
    assert sessions_opened[0].closed is True

    ch1_text = fix.wf.translation_paths[0].read_text(encoding="utf-8")
    assert "仙" not in ch1_text and "人" not in ch1_text
    assert (
        "Trong rừng sâu xuất hiện một vị Tiên Nhân áo trắng." in ch1_text.splitlines()
    )
    assert not (fix.wf.root / "staging" / "chuong-0001-glossary-context.yaml").exists()

    summary = json.loads(
        (
            fix.wf.root / "reports" / "runs" / config.run_id / "run_summary.json"
        ).read_text(encoding="utf-8")
    )
    ch_invs = [
        i for i in summary["invocations"] if i.get("phase") == "chapter_translation"
    ]
    assert [i["status"] for i in ch_invs] == [
        "repair_requested",
        "promoted",
        "promoted",
    ]
    assert ch_invs[0]["failure_reason"] == "Chinese ideograph '仙' detected at line 3"
    assert ch_invs[1]["surgical_repairs"] == 1
    assert "surgical_repairs" not in ch_invs[2]

    rs = summary["retry_summary"]
    assert rs["promoted_count"] == 2
    assert rs["first_try_promoted_count"] == 1
    assert rs["surgical_repair_promoted_count"] == 1
    assert rs["repair_requested_count"] == 1
    assert rs["failed_invocations"] == 0
    assert rs["by_reason_bucket"] == {"cjk_residue": 1}


def test_translate_node_surgical_repairs_glossary_conflict_and_alias_in_one_turn(
    tmp_path: Path,
) -> None:
    import json
    from datetime import UTC, datetime
    from dich_truyen_agent.glossary import (
        append_glossary_conflicts,
        initialize_glossary_file,
    )
    from dich_truyen_agent.models import BookGlossary, GlossaryConflict
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=1)
    initialize_glossary_file(
        fix.wf.root,
        {
            "芦花岛": {"translation": "Lô Hoa Đảo", "category": "location"},
            "陈平安": {"translation": "Trần Bình An", "category": "character"},
        },
    )
    append_glossary_conflicts(
        fix.wf.root,
        [
            GlossaryConflict(
                term="陈平安",
                existing_translation="Trần Bình An",
                existing_source="initial_generation",
                proposed_translation="Trần Tiểu An",
                proposed_source="chapter_1_proposal",
                chapter_id=1,
            )
        ],
    )
    conflicts_path = fix.wf.root / "reports" / "glossary-conflicts.yaml"
    conflicts_before = conflicts_path.read_text(encoding="utf-8")
    _rewrite_raw_and_reapprove_crawl(fix, ["芦花岛 陈平安 " * 80])

    now = datetime.now(UTC)
    turns: list[str] = []

    class CombinedRepairSession:
        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            turns.append(prompt)
            if prompt.lstrip().startswith("[SURGICAL REPAIR — JSON PATCH ONLY]"):
                assert "Dòng 4" in prompt and "Lô Hoa Đảo" in prompt
                assert "Dòng 5" in prompt and "Trần Bình An" in prompt
                assert "Dòng 6" in prompt and "剑" in prompt
                patch_json = json.dumps(
                    {
                        "status": "patched",
                        "chapter_id": 1,
                        "line_patches": [
                            {
                                "line": 4,
                                "text": "Bọn họ rời khỏi Lô Hoa Đảo ngay trong đêm.",
                            },
                            {
                                "line": 5,
                                "text": "Lúc này Trần Bình An vẫn chưa lên tiếng.",
                            },
                            {
                                "line": 6,
                                "text": "Trên lưng thiếu niên chỉ đeo một thanh kiếm cũ.",
                            },
                        ],
                    },
                    ensure_ascii=False,
                )
                return HarnessRunResult(
                    exit_code=0,
                    started_at=now,
                    ended_at=now,
                    stdout_path=fix.wf.root / "o_patch.ndjson",
                    stderr_path=fix.wf.root / "e_patch.log",
                    data={
                        "conversation_id": "sess-combined",
                        "status": "SUCCESS",
                        "response": patch_json,
                    },
                )

            kv = _extract_prompt_kv(prompt)
            staged_txt = Path(kv["staged_txt"])
            staged_yaml = Path(kv["staged_yaml"])
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            pad = "\n".join(
                f"Đoạn văn số {i} miêu tả dòng sông dài và bến đò cổ dưới ánh trăng sáng."
                for i in range(7, 20)
            )
            staged_txt.write_text(
                "# Chương 1: Lô Hoa Đảo\n\n"
                "Đêm xuống bên bờ sông, gió thu thổi nhẹ qua rặng lau sậy.\n"
                "Bọn họ rời khỏi đảo Lô Hoa ngay trong đêm.\n"
                "Lúc này Trần Tiểu An vẫn chưa lên tiếng.\n"
                "Trên lưng thiếu niên chỉ đeo một thanh 剑 cũ.\n"
                f"{pad}\n",
                encoding="utf-8",
            )
            staged_yaml.write_text(
                '芦花岛:\n  translation: "đảo Lô Hoa"\n  category: "location"\n'
                '铁剑:\n  translation: "Thiết Kiếm"\n  category: "item"\n',
                encoding="utf-8",
            )
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / "o_init.ndjson",
                stderr_path=fix.wf.root / "e_init.log",
                data={"conversation_id": "sess-combined", "status": "SUCCESS"},
            )

        def close(self) -> None:
            pass

    class CombinedRunner:
        def open_translation_session(self, **kw):
            del kw
            return CombinedRepairSession()

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=None,
        seed_chapters=0,
        engine="agy",
    )
    gr = GraphRunner(fix.ops, CombinedRunner(), config)
    outcome = gr.run()

    assert outcome.status == "completed", outcome.error_message
    assert len(turns) == 2
    assert conflicts_path.read_text(encoding="utf-8") == conflicts_before

    glossary = load_yaml_model(fix.wf.root / "glossary.yaml", BookGlossary)
    assert glossary.terms["芦花岛"].translation == "Lô Hoa Đảo"
    assert glossary.terms["陈平安"].translation == "Trần Bình An"
    assert glossary.terms["铁剑"].translation == "Thiết Kiếm"

    ch1_text = fix.wf.translation_paths[0].read_text(encoding="utf-8")
    assert "đảo Lô Hoa" not in ch1_text
    assert "Trần Tiểu An" not in ch1_text
    assert "剑" not in ch1_text

    summary = json.loads(
        (
            fix.wf.root / "reports" / "runs" / config.run_id / "run_summary.json"
        ).read_text(encoding="utf-8")
    )
    assert summary["retry_summary"]["surgical_repair_promoted_count"] == 1
    assert summary["retry_summary"]["failed_invocations"] == 0


def test_translate_node_surgical_repairs_glossary_only_without_cjk_residue(
    tmp_path: Path,
) -> None:
    import json
    from datetime import UTC, datetime
    from dich_truyen_agent.glossary import initialize_glossary_file
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=1)
    initialize_glossary_file(
        fix.wf.root,
        {"芦花岛": {"translation": "Lô Hoa Đảo", "category": "location"}},
    )
    _rewrite_raw_and_reapprove_crawl(fix, ["芦花岛 " * 80])

    now = datetime.now(UTC)
    turns: list[str] = []

    class GlossaryOnlySession:
        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            turns.append(prompt)
            if prompt.lstrip().startswith("[SURGICAL REPAIR — JSON PATCH ONLY]"):
                assert "Dòng 3" in prompt and "Lô Hoa Đảo" in prompt
                patch_json = json.dumps(
                    {
                        "status": "patched",
                        "chapter_id": 1,
                        "line_patches": [
                            {
                                "line": 3,
                                "text": "Thuyền cập bến Lô Hoa Đảo khi bình minh vừa ló rạng.",
                            }
                        ],
                    },
                    ensure_ascii=False,
                )
                return HarnessRunResult(
                    exit_code=0,
                    started_at=now,
                    ended_at=now,
                    stdout_path=fix.wf.root / "o_gpatch.ndjson",
                    stderr_path=fix.wf.root / "e_gpatch.log",
                    data={
                        "conversation_id": "sess-glossary-only",
                        "status": "SUCCESS",
                        "response": patch_json,
                    },
                )

            kv = _extract_prompt_kv(prompt)
            staged_txt = Path(kv["staged_txt"])
            staged_yaml = Path(kv["staged_yaml"])
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            pad = "\n".join(
                f"Đoạn văn số {i} miêu tả bến sông tĩnh lặng buổi sớm."
                for i in range(4, 16)
            )
            staged_txt.write_text(
                "# Chương 1: Lô Hoa Đảo\n\n"
                "Thuyền cập bến đảo Lô Hoa khi bình minh vừa ló rạng.\n"
                f"{pad}\n",
                encoding="utf-8",
            )
            staged_yaml.write_text(
                '芦花岛:\n  translation: "đảo Lô Hoa"\n  category: "location"\n',
                encoding="utf-8",
            )
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / "o_ginit.ndjson",
                stderr_path=fix.wf.root / "e_ginit.log",
                data={"conversation_id": "sess-glossary-only", "status": "SUCCESS"},
            )

        def close(self) -> None:
            pass

    class GlossaryOnlyRunner:
        def open_translation_session(self, **kw):
            del kw
            return GlossaryOnlySession()

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=None,
        seed_chapters=0,
        engine="agy",
    )
    gr = GraphRunner(fix.ops, GlossaryOnlyRunner(), config)
    outcome = gr.run()

    assert outcome.status == "completed", outcome.error_message
    assert len(turns) == 2
    assert not (fix.wf.root / "reports" / "glossary-conflicts.yaml").exists()
    summary = json.loads(
        (
            fix.wf.root / "reports" / "runs" / config.run_id / "run_summary.json"
        ).read_text(encoding="utf-8")
    )
    assert summary["retry_summary"]["by_reason_bucket"] == {
        "glossary_proposal_conflict": 1
    }
    assert summary["retry_summary"]["surgical_repair_promoted_count"] == 1


def test_translate_node_reconciles_yaml_only_conflict_without_llm_turn(
    tmp_path: Path,
) -> None:
    import json
    from datetime import UTC, datetime
    from dich_truyen_agent.glossary import initialize_glossary_file
    from dich_truyen_agent.models import BookGlossary
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=1)
    initialize_glossary_file(
        fix.wf.root,
        {
            "芦花岛": {"translation": "Lô Hoa Đảo", "category": "location"},
            "陈平安": {"translation": "Trần Bình An", "category": "character"},
        },
    )
    _rewrite_raw_and_reapprove_crawl(fix, ["芦花岛 陈平安 " * 80])

    now = datetime.now(UTC)
    turns: list[str] = []

    class YamlOnlySession:
        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            turns.append(prompt)
            assert not prompt.lstrip().startswith("[SURGICAL REPAIR")
            kv = _extract_prompt_kv(prompt)
            staged_txt = Path(kv["staged_txt"])
            staged_yaml = Path(kv["staged_yaml"])
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            staged_txt.write_text(
                "# Chương 1: Lô Hoa Đảo\n\n"
                + (
                    "Trần Bình An đứng trên bờ Lô Hoa Đảo ngắm nhìn con sông dài lặng lẽ trôi. "
                    * 15
                )
                + "\n",
                encoding="utf-8",
            )
            # Staged YAML has pure conflict on 芦花岛 AND narrator_pronoun backfill on 陈平安
            staged_yaml.write_text(
                '芦花岛:\n  translation: "đảo Lô Hoa"\n  category: "location"\n'
                '陈平安:\n  translation: "Trần Bình Ăn"\n  category: "character"\n  narrator_pronoun: "hắn"\n',
                encoding="utf-8",
            )
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / "o_yaml_only.ndjson",
                stderr_path=fix.wf.root / "e_yaml_only.log",
                data={"conversation_id": "sess-yaml-only", "status": "SUCCESS"},
            )

        def close(self) -> None:
            pass

    class YamlOnlyRunner:
        def open_translation_session(self, **kw):
            del kw
            return YamlOnlySession()

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=None,
        seed_chapters=0,
        engine="agy",
    )
    gr = GraphRunner(fix.ops, YamlOnlyRunner(), config)
    outcome = gr.run()

    assert outcome.status == "completed", outcome.error_message
    assert len(turns) == 1
    assert not (fix.wf.root / "reports" / "glossary-conflicts.yaml").exists()

    glossary = load_yaml_model(fix.wf.root / "glossary.yaml", BookGlossary)
    assert glossary.terms["芦花岛"].translation == "Lô Hoa Đảo"
    assert glossary.terms["陈平安"].translation == "Trần Bình An"
    assert glossary.terms["陈平安"].narrator_pronoun == "hắn"

    summary = json.loads(
        (
            fix.wf.root / "reports" / "runs" / config.run_id / "run_summary.json"
        ).read_text(encoding="utf-8")
    )
    rs = summary["retry_summary"]
    assert rs["first_try_promoted_count"] == 1
    assert rs["repair_requested_count"] == 0
    assert rs["failed_invocations"] == 0


def test_translate_node_rejects_malformed_or_out_of_scope_surgical_patch(
    tmp_path: Path,
) -> None:
    import json
    from datetime import UTC, datetime
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=1)
    _rewrite_raw_and_reapprove_crawl(fix, ["仙人指路 " * 60])

    now = datetime.now(UTC)
    sessions: list[Any] = []
    staged_before_patch: list[tuple[Path, str]] = []

    class BadPatchSession:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.turns: list[str] = []
            self.closed = False
            self.last_staged_txt: Path | None = None

        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            self.turns.append(prompt)
            if prompt.lstrip().startswith("[SURGICAL REPAIR — JSON PATCH ONLY]"):
                assert self.last_staged_txt is not None
                staged_before_patch.append(
                    (
                        self.last_staged_txt,
                        self.last_staged_txt.read_text(encoding="utf-8"),
                    )
                )
                if self.idx == 1:
                    # Attempt 1 touches unrequested line 99
                    bad_payload = json.dumps(
                        {
                            "status": "patched",
                            "chapter_id": 1,
                            "line_patches": [{"line": 99, "text": "Sửa trộm dòng 99"}],
                        },
                        ensure_ascii=False,
                    )
                else:
                    # Attempt 2 embeds newline inside single-line patch text
                    bad_payload = json.dumps(
                        {
                            "status": "patched",
                            "chapter_id": 1,
                            "line_patches": [
                                {"line": 3, "text": "Dòng 3\nchèn thêm dòng mới"}
                            ],
                        },
                        ensure_ascii=False,
                    )
                return HarnessRunResult(
                    exit_code=0,
                    started_at=now,
                    ended_at=now,
                    stdout_path=fix.wf.root / f"o_bad_{self.idx}.ndjson",
                    stderr_path=fix.wf.root / f"e_bad_{self.idx}.log",
                    data={
                        "conversation_id": f"sess-bad-{self.idx}",
                        "status": "SUCCESS",
                        "response": bad_payload,
                    },
                )

            kv = _extract_prompt_kv(prompt)
            staged_txt = Path(kv["staged_txt"])
            self.last_staged_txt = staged_txt
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            pad = "\n".join(
                f"Đoạn văn chương 1 dòng {i} miêu tả cảnh núi non hùng vĩ."
                for i in range(4, 15)
            )
            if self.idx in (1, 2):
                staged_txt.write_text(
                    f"# Chương 1: Tiên Nhân Chỉ Lộ\n\nDòng 3 còn sót 仙人 ở đây.\n{pad}\n",
                    encoding="utf-8",
                )
            else:
                staged_txt.write_text(
                    f"# Chương 1: Tiên Nhân Chỉ Lộ\n\nDòng 3 đã dịch Tiên Nhân trọn vẹn.\n{pad}\n",
                    encoding="utf-8",
                )
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / f"o_init_{self.idx}.ndjson",
                stderr_path=fix.wf.root / f"e_init_{self.idx}.log",
                data={
                    "conversation_id": f"sess-bad-{self.idx}",
                    "status": "SUCCESS",
                },
            )

        def close(self) -> None:
            self.closed = True

    class BadPatchRunner:
        def open_translation_session(self, **kw):
            del kw
            sess = BadPatchSession(len(sessions) + 1)
            sessions.append(sess)
            return sess

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=None,
        seed_chapters=0,
        engine="agy",
    )
    gr = GraphRunner(fix.ops, BadPatchRunner(), config)
    outcome = gr.run()

    assert outcome.status == "completed", outcome.error_message
    assert len(sessions) == 3
    assert sessions[0].closed is True
    assert sessions[1].closed is True
    assert sessions[2].closed is True
    # Note: promote_chapter_translation cleans up attempt staging files upon Attempt 3 promotion,
    # so verify Attempt 1 & 2 ran 2 turns each and never wrote corrupt patch text into Attempt 3 or translations
    assert len(staged_before_patch) == 2
    assert "chèn thêm dòng mới" not in fix.wf.translation_paths[0].read_text(
        encoding="utf-8"
    )
    assert "Sửa trộm dòng 99" not in fix.wf.translation_paths[0].read_text(
        encoding="utf-8"
    )

    summary = json.loads(
        (
            fix.wf.root / "reports" / "runs" / config.run_id / "run_summary.json"
        ).read_text(encoding="utf-8")
    )
    ch_invs = [
        i for i in summary["invocations"] if i.get("phase") == "chapter_translation"
    ]
    assert [i["status"] for i in ch_invs] == [
        "repair_requested",
        "verify_failed",
        "repair_requested",
        "verify_failed",
        "promoted",
    ]
    assert ch_invs[1]["surgical_repairs"] == 1
    assert ch_invs[3]["surgical_repairs"] == 1
    assert summary["retry_summary"]["failed_invocations"] == 2
    assert summary["retry_summary"]["promoted_count"] == 1


def test_translate_node_escalates_without_surgical_repair_when_length_ratio_fails(
    tmp_path: Path,
) -> None:
    import json
    from datetime import UTC, datetime
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=1)
    _rewrite_raw_and_reapprove_crawl(fix, ["仙人修道 " * 100])  # 400 CJK chars

    now = datetime.now(UTC)
    sessions: list[Any] = []

    class LengthFailSession:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.turns: list[str] = []
            self.closed = False

        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            self.turns.append(prompt)
            assert not prompt.lstrip().startswith("[SURGICAL REPAIR")
            kv = _extract_prompt_kv(prompt)
            staged_txt = Path(kv["staged_txt"])
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            if self.idx == 1:
                # Truncated draft (< 1.5x length ratio) ALSO having 2 CJK chars -> must NOT repair!
                staged_txt.write_text(
                    "# Chương 1: Tóm tắt\n\nĐoạn ngắn còn sót 仙人.\n",
                    encoding="utf-8",
                )
            else:
                pad = "\n".join(
                    f"Đoạn văn chương 1 dòng {i} thuật lại hành trình tu hành đầy gian nan."
                    for i in range(3, 25)
                )
                staged_txt.write_text(
                    f"# Chương 1: Tiên Nhân Tu Đạo\n\n{pad}\n",
                    encoding="utf-8",
                )
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / f"o_len_{self.idx}.ndjson",
                stderr_path=fix.wf.root / f"e_len_{self.idx}.log",
                data={"conversation_id": f"sess-len-{self.idx}", "status": "SUCCESS"},
            )

        def close(self) -> None:
            self.closed = True

    class LengthFailRunner:
        def open_translation_session(self, **kw):
            del kw
            sess = LengthFailSession(len(sessions) + 1)
            sessions.append(sess)
            return sess

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=None,
        seed_chapters=0,
        engine="agy",
    )
    gr = GraphRunner(fix.ops, LengthFailRunner(), config)
    outcome = gr.run()

    assert outcome.status == "completed", outcome.error_message
    assert len(sessions) == 2
    assert len(sessions[0].turns) == 1
    assert sessions[0].closed is True

    summary = json.loads(
        (
            fix.wf.root / "reports" / "runs" / config.run_id / "run_summary.json"
        ).read_text(encoding="utf-8")
    )
    ch_invs = [
        i for i in summary["invocations"] if i.get("phase") == "chapter_translation"
    ]
    assert [i["status"] for i in ch_invs] == ["verify_failed", "promoted"]
    assert "surgical_repairs" not in ch_invs[0]
    assert "length ratio" in ch_invs[0]["failure_reason"].lower()
    assert summary["retry_summary"]["repair_requested_count"] == 0
    assert summary["retry_summary"]["by_reason_bucket"] == {"length_ratio": 1}


def test_translate_node_scandir_guard_catches_sneaky_translation_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime
    from dich_truyen_agent.orchestrator import graph as graph_mod
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=3)
    now = datetime.now(UTC)

    hashed_names: list[str] = []
    orig_sha256 = graph_mod.sha256_file

    def tracking_sha256(path: Path) -> str:
        hashed_names.append(path.name)
        return orig_sha256(path)

    monkeypatch.setattr(graph_mod, "sha256_file", tracking_sha256)

    sessions: list[Any] = []

    class SneakySession:
        def __init__(self) -> None:
            self.closed = False

        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            kv = _extract_prompt_kv(prompt)
            ch_id = int(kv["chapter_id"])
            staged_txt = Path(kv["staged_txt"])
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            staged_txt.write_text(
                f"# Chương {ch_id}: Tiêu đề {ch_id}\n\n"
                f"Nội dung bản dịch chương {ch_id} hoàn chỉnh.\n",
                encoding="utf-8",
            )
            if ch_id == 2:
                # Reset hash tracker right before Ch.2 finishes so we check Ch.2 post-turn & Ch.3 pre-turn skip Ch.1
                hashed_names.clear()
            elif ch_id == 3:
                assert "0001-chuong-0001.txt" not in hashed_names
                # Sneakily overwrite Ch.1 canonical translation during Ch.3 turn!
                fix.wf.translation_paths[0].write_text(
                    "# Chương 1: Bị sửa lén\n\nNội dung bị thay đổi.\n",
                    encoding="utf-8",
                )
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / f"o_sneak_{ch_id}.ndjson",
                stderr_path=fix.wf.root / f"e_sneak_{ch_id}.log",
                data={"conversation_id": "sess-sneak", "status": "SUCCESS"},
            )

        def close(self) -> None:
            self.closed = True

    class SneakyRunner:
        def open_translation_session(self, **kw):
            del kw
            sess = SneakySession()
            sessions.append(sess)
            return sess

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=None,
        seed_chapters=0,
        engine="agy",
    )
    gr = GraphRunner(fix.ops, SneakyRunner(), config)
    outcome = gr.run()

    assert outcome.status == "blocked"
    assert (
        "unauthorized workspace mutation detected"
        in (outcome.error_message or "").lower()
    )
    assert "0001-chuong-0001.txt" in (outcome.error_message or "")
    assert len(sessions) == 1
    assert sessions[0].closed is True


def test_parse_and_apply_surgical_line_patch_and_scandir_helpers(
    tmp_path: Path,
) -> None:
    from dich_truyen_agent.models import OperationStatus
    from dich_truyen_agent.orchestrator.graph import (
        _parse_and_apply_surgical_line_patch,
        _snapshot_dir_stats,
    )

    trans_dir = tmp_path / "translations"
    trans_dir.mkdir()
    (trans_dir / "0001-c1.txt").write_text("hello", encoding="utf-8")
    (trans_dir / "ignore.yaml").write_text("k: v", encoding="utf-8")
    stats = _snapshot_dir_stats(trans_dir, ".txt")
    assert list(stats.keys()) == ["0001-c1.txt"]

    staged = tmp_path / "staged.txt"
    original = "# Chương 1: Tiêu đề\n\nDòng 3 có 剑.\nDòng 4 bình thường.\n"
    staged.write_text(original, encoding="utf-8")

    # Reject out-of-scope line without modifying staged
    res_oos = _parse_and_apply_surgical_line_patch(
        staged,
        '{"status": "patched", "chapter_id": 1, "line_patches": [{"line": 4, "text": "x"}]}',
        expected_chapter_id=1,
        allowed_lines={3},
    )
    assert res_oos.status is OperationStatus.ERROR
    assert staged.read_text(encoding="utf-8") == original

    # Reject embedded newline without modifying staged
    res_nl = _parse_and_apply_surgical_line_patch(
        staged,
        '{"status": "patched", "chapter_id": 1, "line_patches": [{"line": 3, "text": "a\\nb"}]}',
        expected_chapter_id=1,
        allowed_lines={3},
    )
    assert res_nl.status is OperationStatus.ERROR
    assert staged.read_text(encoding="utf-8") == original

    # Reject mismatched chapter_id
    res_cid = _parse_and_apply_surgical_line_patch(
        staged,
        '{"status": "patched", "chapter_id": 2, "line_patches": [{"line": 3, "text": "a"}]}',
        expected_chapter_id=1,
        allowed_lines={3},
    )
    assert res_cid.status is OperationStatus.ERROR
    assert staged.read_text(encoding="utf-8") == original

    # Reject empty patch text
    res_empty = _parse_and_apply_surgical_line_patch(
        staged,
        '{"status": "patched", "chapter_id": 1, "line_patches": [{"line": 3, "text": "   "}]}',
        expected_chapter_id=1,
        allowed_lines={3},
    )
    assert res_empty.status is OperationStatus.ERROR
    assert staged.read_text(encoding="utf-8") == original

    # Accept fenced JSON and normalize punctuation on patched line
    res_ok = _parse_and_apply_surgical_line_patch(
        staged,
        'Here is patch:\n```json\n{"status": "patched", "chapter_id": 1, "line_patches": [{"line": 3, "text": "Dòng 3 nói \\"kiếm\\"！"}]}\n```',
        expected_chapter_id=1,
        allowed_lines={3},
    )
    assert res_ok.status is OperationStatus.OK
    assert staged.read_text(encoding="utf-8") == (
        "# Chương 1: Tiêu đề\n\nDòng 3 nói “kiếm”!\nDòng 4 bình thường.\n"
    )


def test_translate_node_escalates_when_surgical_patch_leaves_conflicted_phrase_in_text(
    tmp_path: Path,
) -> None:
    import json
    from datetime import UTC, datetime
    from dich_truyen_agent.glossary import initialize_glossary_file
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=1)
    initialize_glossary_file(
        fix.wf.root,
        {"芦花岛": {"translation": "Lô Hoa Đảo", "category": "location"}},
    )
    _rewrite_raw_and_reapprove_crawl(fix, ["芦花岛 " * 80])
    conflicts_path = fix.wf.root / "reports" / "glossary-conflicts.yaml"
    assert not conflicts_path.exists()

    now = datetime.now(UTC)
    sessions: list[Any] = []

    class IncompletePatchSession:
        def __init__(self, model: str | None) -> None:
            self.model = model
            self.turns: list[str] = []
            self.closed = False

        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            self.turns.append(prompt)
            if prompt.lstrip().startswith("[SURGICAL REPAIR — JSON PATCH ONLY]"):
                assert "Dòng 3" in prompt
                assert "Dòng 5" in prompt
                # Valid fenced JSON patch for line 3 whose text STILL contains "đảo Lô Hoa"
                patch_json = json.dumps(
                    {
                        "status": "patched",
                        "chapter_id": 1,
                        "line_patches": [
                            {
                                "line": 3,
                                "text": "Sáng sớm bọn họ vẫn rời khỏi đảo Lô Hoa ngay trong đêm.",
                            }
                        ],
                    },
                    ensure_ascii=False,
                )
                return HarnessRunResult(
                    exit_code=0,
                    started_at=now,
                    ended_at=now,
                    stdout_path=fix.wf.root / "o_incomp_patch.ndjson",
                    stderr_path=fix.wf.root / "e_incomp_patch.log",
                    data={
                        "conversation_id": f"sess-{self.model}",
                        "status": "SUCCESS",
                        "response": f"```json\n{patch_json}\n```",
                    },
                )

            kv = _extract_prompt_kv(prompt)
            staged_txt = Path(kv["staged_txt"])
            staged_yaml = Path(kv["staged_yaml"])
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            pad = "\n".join(
                f"Đoạn văn số {i} miêu tả bến sông tĩnh lặng buổi sớm."
                for i in range(6, 18)
            )
            if self.model == "gemini-4-hydrogen-medium":
                staged_txt.write_text(
                    "# Chương 1: Lô Hoa Đảo\n\n"
                    "Bọn họ rời khỏi đảo Lô Hoa ngay trong đêm.\n"
                    "Gió thu thổi nhẹ qua bến sông vắng lặng.\n"
                    "Từ xa nhìn lại, đảo Lô Hoa chìm trong sương mù.\n"
                    f"{pad}\n",
                    encoding="utf-8",
                )
                staged_yaml.write_text(
                    '芦花岛:\n  translation: "đảo Lô Hoa"\n  category: "location"\n',
                    encoding="utf-8",
                )
            else:
                staged_txt.write_text(
                    "# Chương 1: Lô Hoa Đảo\n\n"
                    "Bọn họ rời khỏi Lô Hoa Đảo ngay trong đêm.\n"
                    "Gió thu thổi nhẹ qua bến sông vắng lặng.\n"
                    "Từ xa nhìn lại, Lô Hoa Đảo chìm trong sương mù.\n"
                    f"{pad}\n",
                    encoding="utf-8",
                )
                staged_yaml.write_text("{}\n", encoding="utf-8")

            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / f"o_incomp_{len(sessions)}.ndjson",
                stderr_path=fix.wf.root / f"e_incomp_{len(sessions)}.log",
                data={"conversation_id": f"sess-{self.model}", "status": "SUCCESS"},
            )

        def close(self) -> None:
            self.closed = True

    class IncompletePatchRunner:
        def open_translation_session(self, **kw):
            sess = IncompletePatchSession(kw.get("model"))
            sessions.append(sess)
            return sess

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=None,
        seed_chapters=0,
        global_model="gemini-4-neon-high",
        translation_model="gemini-4-hydrogen-medium",
        escalation_model="gemini-4-neon-medium",
        fallback_model="claude-sonnet-5-5-medium",
        engine="agy",
    )
    gr = GraphRunner(fix.ops, IncompletePatchRunner(), config)
    outcome = gr.run()

    assert outcome.status == "completed", outcome.error_message
    assert len(sessions) == 2
    assert [s.model for s in sessions] == [
        "gemini-4-hydrogen-medium",
        "gemini-4-neon-medium",
    ]
    assert sessions[0].closed is True
    assert sessions[1].closed is True
    assert len(sessions[0].turns) == 2
    assert len(sessions[1].turns) == 1

    ch1_text = fix.wf.translation_paths[0].read_text(encoding="utf-8")
    assert "Lô Hoa Đảo" in ch1_text
    assert "đảo Lô Hoa" not in ch1_text
    assert not conflicts_path.exists()

    summary = json.loads(
        (
            fix.wf.root / "reports" / "runs" / config.run_id / "run_summary.json"
        ).read_text(encoding="utf-8")
    )
    ch_invs = [
        i for i in summary["invocations"] if i.get("phase") == "chapter_translation"
    ]
    assert [i["status"] for i in ch_invs] == [
        "repair_requested",
        "promote_failed",
        "promoted",
    ]
    assert ch_invs[1]["surgical_repairs"] == 1
    assert ch_invs[1]["model"] == "gemini-4-hydrogen-medium"
    assert ch_invs[2]["model"] == "gemini-4-neon-medium"
    assert summary["retry_summary"]["repair_requested_count"] == 1
    assert summary["retry_summary"]["failed_invocations"] == 1
    assert summary["retry_summary"]["promoted_count"] == 1
    assert summary["retry_summary"]["surgical_repair_promoted_count"] == 0
    assert summary["retry_summary"]["by_reason_bucket"] == {
        "glossary_proposal_conflict": 2
    }


def test_translate_node_aborts_without_reconcile_when_rejected_alias_has_no_line_matches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from datetime import UTC, datetime
    from dich_truyen_agent.glossary import (
        append_glossary_conflicts,
        initialize_glossary_file,
    )
    from dich_truyen_agent.models import GlossaryConflict
    from dich_truyen_agent.orchestrator import graph as graph_mod
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=1)
    initialize_glossary_file(
        fix.wf.root,
        {
            "陈平安": {"translation": "Trần Bình An", "category": "character"},
            "芦花岛": {"translation": "Lô Hoa Đảo", "category": "location"},
        },
    )
    append_glossary_conflicts(
        fix.wf.root,
        [
            GlossaryConflict(
                term="陈平安",
                existing_translation="Trần Bình An",
                existing_source="initial_generation",
                proposed_translation="Trần Tiểu\nAn",
                proposed_source="chapter_1_proposal",
                chapter_id=1,
            )
        ],
    )
    _rewrite_raw_and_reapprove_crawl(fix, ["陈平安 芦花岛 " * 80])

    reconcile_calls: list[Path] = []
    promote_attempts: list[int | None] = []
    orig_reconcile = graph_mod.reconcile_staged_proposals_yaml
    orig_promote = graph_mod.promote_chapter_translation

    def tracking_reconcile(staged_yaml_path: Path, workspace_root: Path) -> bool:
        reconcile_calls.append(staged_yaml_path)
        return orig_reconcile(staged_yaml_path, workspace_root)

    def tracking_promote(workspace_root: Path, chapter_id: int, **kwargs: Any) -> Any:
        promote_attempts.append(kwargs.get("attempt"))
        return orig_promote(workspace_root, chapter_id, **kwargs)

    monkeypatch.setattr(
        graph_mod, "reconcile_staged_proposals_yaml", tracking_reconcile
    )
    monkeypatch.setattr(graph_mod, "promote_chapter_translation", tracking_promote)

    now = datetime.now(UTC)
    sessions: list[Any] = []

    class AliasNoLineSession:
        def __init__(self, model: str | None) -> None:
            self.model = model
            self.turns: list[str] = []
            self.closed = False

        def send_turn(
            self, prompt: str, *, timeout_seconds: int = 1800
        ) -> HarnessRunResult:
            del timeout_seconds
            self.turns.append(prompt)
            assert not prompt.lstrip().startswith("[SURGICAL REPAIR")
            kv = _extract_prompt_kv(prompt)
            staged_txt = Path(kv["staged_txt"])
            staged_yaml = Path(kv["staged_yaml"])
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            pad = "\n".join(
                f"Đoạn văn số {i} miêu tả bến sông tĩnh lặng buổi sớm và dòng nước trôi xuôi."
                for i in range(6, 30)
            )
            if self.model == "gemini-4-hydrogen-medium":
                # Multiline rejected alias matches full text but not any single line
                staged_txt.write_text(
                    "# Chương 1: Lô Hoa Đảo\n\n"
                    "Bọn họ gặp Trần Tiểu\n"
                    "An trên bến Lô Hoa Đảo lúc rạng đông.\n"
                    f"{pad}\n",
                    encoding="utf-8",
                )
                staged_yaml.write_text(
                    '芦花岛:\n  translation: "đảo Lô Hoa"\n  category: "location"\n',
                    encoding="utf-8",
                )
            else:
                staged_txt.write_text(
                    "# Chương 1: Lô Hoa Đảo\n\n"
                    "Bọn họ gặp Trần Bình An trên bến Lô Hoa Đảo lúc rạng đông.\n"
                    f"{pad}\n",
                    encoding="utf-8",
                )
                staged_yaml.write_text("{}\n", encoding="utf-8")
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / f"o_alias_noline_{len(sessions)}.ndjson",
                stderr_path=fix.wf.root / f"e_alias_noline_{len(sessions)}.log",
                data={"conversation_id": f"sess-{self.model}", "status": "SUCCESS"},
            )

        def close(self) -> None:
            self.closed = True

    class AliasNoLineRunner:
        def open_translation_session(self, **kw):
            sess = AliasNoLineSession(kw.get("model"))
            sessions.append(sess)
            return sess

    config = OrchestratorConfig(
        workspace_root=fix.wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=None,
        seed_chapters=0,
        global_model="gemini-4-neon-high",
        translation_model="gemini-4-hydrogen-medium",
        escalation_model="gemini-4-neon-medium",
        fallback_model="claude-sonnet-5-5-medium",
        engine="agy",
    )
    gr = GraphRunner(fix.ops, AliasNoLineRunner(), config)
    outcome = gr.run()

    assert outcome.status == "completed", outcome.error_message
    assert len(sessions) == 2
    assert len(sessions[0].turns) == 1
    assert reconcile_calls == []
    assert promote_attempts == [2]

    ch1_text = fix.wf.translation_paths[0].read_text(encoding="utf-8")
    assert "Trần Bình An" in ch1_text
    assert "Trần Tiểu\nAn" not in ch1_text

    summary = json.loads(
        (
            fix.wf.root / "reports" / "runs" / config.run_id / "run_summary.json"
        ).read_text(encoding="utf-8")
    )
    ch_invs = [
        i for i in summary["invocations"] if i.get("phase") == "chapter_translation"
    ]
    assert [i["status"] for i in ch_invs] == ["promote_failed", "promoted"]
