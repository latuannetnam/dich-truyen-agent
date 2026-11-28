from pathlib import Path
from typing import Any
from dich_truyen_agent.models import BookMetadata
from dich_truyen_agent.orchestrator.graph import GraphRunner
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.runners.mock import MockRunner
from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps
from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model
from orchestrator_support import build_crawl_approved_workspace


def test_metadata_node_passes_catalog_intro_path_when_author_unknown(tmp_path: Path):
    wf = build_crawl_approved_workspace(tmp_path / "ws", chapter_count=1)
    ops = WorkspaceOps()
    runner = MockRunner()

    # Set author to Unknown and clear translations
    meta = load_yaml_model(wf.book, BookMetadata)
    atomic_write_yaml(
        wf.book,
        meta.model_copy(
            update={
                "author": "Unknown",
                "translated_title": None,
                "translated_author": None,
            }
        ),
    )

    # Create catalog_intro.txt in reports
    reports_dir = wf.root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    intro_file = reports_dir / "catalog_intro.txt"
    intro_file.write_text("仙府长生\n作者：长亭空省\n修仙凡人流", encoding="utf-8")

    def side_effect(workspace: Path, prompt: str, ctx: dict[str, Any]) -> None:
        if ctx.get("phase") == "metadata_translation":
            assert "catalog_intro.txt" in prompt
            assert "Source author: Unknown" in prompt
            b_meta = load_yaml_model(wf.book, BookMetadata)
            updated = b_meta.model_copy(
                update={
                    "author": "长亭空省",
                    "translated_title": "Tiên Phủ Trường Sinh",
                    "translated_author": "Trường Đình Không Tỉnh",
                }
            )
            atomic_write_yaml(wf.book, updated)
        elif ctx.get("phase") == "chapter_translation":
            for line in prompt.splitlines():
                if "staged_txt:" in line:
                    staged_txt = Path(line.partition("staged_txt:")[2].strip())
                    staged_txt.parent.mkdir(parents=True, exist_ok=True)
                    staged_txt.write_text(
                        "# Chương 1: Tiêu đề\n\nNội dung dịch chuẩn chất lượng.\n",
                        encoding="utf-8",
                    )
                    break

    runner.add_side_effect(side_effect)

    config = OrchestratorConfig(
        workspace_root=wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=1,
    )
    graph_runner = GraphRunner(ops, runner, config)
    outcome = graph_runner.run()
    assert outcome.status == "completed"

    final_meta = load_yaml_model(wf.book, BookMetadata)
    assert final_meta.author == "长亭空省"
    assert final_meta.translated_title == "Tiên Phủ Trường Sinh"
    assert final_meta.translated_author == "Trường Đình Không Tỉnh"


def test_metadata_node_omits_catalog_intro_when_author_already_known(tmp_path: Path):
    wf = build_crawl_approved_workspace(tmp_path / "ws2", chapter_count=1)
    ops = WorkspaceOps()
    runner = MockRunner()

    meta = load_yaml_model(wf.book, BookMetadata)
    atomic_write_yaml(
        wf.book,
        meta.model_copy(
            update={
                "author": "长亭空省",
                "translated_title": None,
                "translated_author": None,
            }
        ),
    )

    def side_effect(workspace: Path, prompt: str, ctx: dict[str, Any]) -> None:
        if ctx.get("phase") == "metadata_translation":
            assert "catalog_intro.txt" not in prompt
            assert "Source author: 长亭空省" in prompt
            b_meta = load_yaml_model(wf.book, BookMetadata)
            updated = b_meta.model_copy(
                update={
                    "translated_title": "Tiên Phủ Trường Sinh",
                    "translated_author": "Trường Đình Không Tỉnh",
                }
            )
            atomic_write_yaml(wf.book, updated)
        elif ctx.get("phase") == "chapter_translation":
            for line in prompt.splitlines():
                if "staged_txt:" in line:
                    staged_txt = Path(line.partition("staged_txt:")[2].strip())
                    staged_txt.parent.mkdir(parents=True, exist_ok=True)
                    staged_txt.write_text(
                        "# Chương 1: Tiêu đề\n\nNội dung dịch chuẩn chất lượng.\n",
                        encoding="utf-8",
                    )
                    break

    runner.add_side_effect(side_effect)

    config = OrchestratorConfig(
        workspace_root=wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=1,
    )
    graph_runner = GraphRunner(ops, runner, config)
    outcome = graph_runner.run()
    assert outcome.status == "completed"


def test_metadata_node_embeds_persona_instructions_and_uses_escalation_model(
    tmp_path: Path,
):
    wf = build_crawl_approved_workspace(tmp_path / "ws3", chapter_count=1)
    ops = WorkspaceOps()
    runner = MockRunner()

    meta = load_yaml_model(wf.book, BookMetadata)
    atomic_write_yaml(
        wf.book,
        meta.model_copy(
            update={
                "author": "长亭空省",
                "translated_title": None,
                "translated_author": None,
            }
        ),
    )

    seen_prompts: list[str] = []

    def side_effect(workspace: Path, prompt: str, ctx: dict[str, Any]) -> None:
        if ctx.get("phase") == "metadata_translation":
            seen_prompts.append(prompt)
            b_meta = load_yaml_model(wf.book, BookMetadata)
            updated = b_meta.model_copy(
                update={
                    "translated_title": "Tiên Phủ Trường Sinh",
                    "translated_author": "Trường Đình Không Tỉnh",
                }
            )
            atomic_write_yaml(wf.book, updated)
        elif ctx.get("phase") == "chapter_translation":
            for line in prompt.splitlines():
                if "staged_txt:" in line:
                    staged_txt = Path(line.partition("staged_txt:")[2].strip())
                    staged_txt.parent.mkdir(parents=True, exist_ok=True)
                    staged_txt.write_text(
                        "# Chương 1: Tiêu đề\n\nNội dung dịch chuẩn chất lượng.\n",
                        encoding="utf-8",
                    )
                    break

    runner.add_side_effect(side_effect)

    config = OrchestratorConfig(
        workspace_root=wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=1,
        global_model="gemini-4-neon-high",
        escalation_model="gemini-4-neon-medium",
        translation_model="gemini-4-hydrogen-low",
    )
    graph_runner = GraphRunner(ops, runner, config)
    outcome = graph_runner.run()
    assert outcome.status == "completed"

    assert len(seen_prompts) == 1
    meta_prompt = seen_prompts[0]
    assert "Khuyết Danh" in meta_prompt
    assert "Sino-Vietnamese" in meta_prompt
    assert "Do NOT alter any other fields in `book.yaml`" in meta_prompt
    meta_call = next(c for c in runner.calls if c.phase == "metadata_translation")
    assert meta_call.model == "gemini-4-neon-medium"


def test_metadata_node_detects_quota_exhaustion_in_data_error_despite_stderr_detail(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    wf = build_crawl_approved_workspace(tmp_path / "ws_meta_quota", chapter_count=1)
    ops = WorkspaceOps()

    meta = load_yaml_model(wf.book, BookMetadata)
    atomic_write_yaml(
        wf.book,
        meta.model_copy(
            update={
                "author": "长亭空省",
                "translated_title": None,
                "translated_author": None,
            }
        ),
    )

    now = datetime.now(UTC)
    log_dir = wf.root / "reports" / "harness"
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
        workspace_root=wf.root,
        start_at="translate",
        stop_after="translate",
        batch_size=1,
        quota_auto_wait_5h=False,
    )
    gr = GraphRunner(ops, runner, config)
    outcome = gr.run()

    assert outcome.status == "paused"
    assert outcome.exit_code == 2
    assert outcome.error_code == "quota_5h_floor"
