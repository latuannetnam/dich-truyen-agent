from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from dich_truyen_agent.models import (
    BookMetadata,
    BookState,
    ChapterCatalog,
    ChapterCatalogEntry,
    ChapterState,
    OperationResult,
    OperationStatus,
    StageRecord,
    StageStatus,
)
from dich_truyen_agent.orchestrator.attempts import AttemptJournal
from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
from dich_truyen_agent.orchestrator.models import OrchestratorConfig, RunSummary
from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult
from dich_truyen_agent.orchestrator.tracer import ActivityTracer
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.workspace import get_staging_paths
from tools.hybrid_benchmark.v2133.stage import (
    StagingRecoveryError,
    StagingRecoveryHook,
    create_verified,
    evaluate_clone_case26_eligibility,
)


def test_recover_never_overwrites(tmp_path):
    dest = tmp_path / "out"
    blob = b"valid"
    h = sha256(blob).hexdigest()
    create_verified(dest, blob, h)
    with pytest.raises(FileExistsError):
        create_verified(dest, blob, h)
    assert dest.read_bytes() == blob


def test_create_verified_rejects_bad_digest(tmp_path):
    dest = tmp_path / "bad"
    with pytest.raises(ValueError, match="source changed"):
        create_verified(dest, b"abc", "0" * 64)
    assert not dest.exists()


def _setup_pipeline_ws(
    tmp_path: Path, cid: int = 26, run_id: str = "00000000-0000-4000-8000-000000000026"
):
    ws_root = tmp_path / "books" / "demo"
    paths = workspace_paths(ws_root.parent, ws_root.name)
    for d in (
        paths.raw,
        paths.translations,
        paths.reports / "runs" / run_id / "staging",
    ):
        d.mkdir(parents=True, exist_ok=True)
    raw_name = f"chuong-{cid:04d}-test.txt"
    trans_name = f"chuong-{cid:04d}-test.txt"
    raw_file = paths.raw / raw_name
    raw_text = "第二十六章 测试\n\n他走进大殿，心中十分平静。\n" * 4
    raw_file.write_text(raw_text, encoding="utf-8")
    (paths.style).write_text("name: tien_hiep\ntone: co_trang\n", encoding="utf-8")
    (paths.glossary).write_text("terms: {}\n", encoding="utf-8")
    (paths.book).write_text(
        yaml.safe_dump(
            BookMetadata(
                book_slug="demo",
                title="测试",
                source_url="https://example.invalid/book",
            ).model_dump(mode="json"),
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (paths.chapters).write_text(
        yaml.safe_dump(
            ChapterCatalog(
                chapters=[
                    ChapterCatalogEntry(
                        chapter_id=cid,
                        slug="test",
                        original_title="第二十六章 测试",
                        source_url="https://example.invalid/26",
                        raw_filename=raw_name,
                        translation_filename=trans_name,
                    )
                ]
            ).model_dump(mode="json"),
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (paths.state).write_text(
        yaml.safe_dump(
            BookState(
                chapters=[
                    ChapterState(
                        chapter_id=cid,
                        raw=StageRecord(
                            status=StageStatus.COMPLETED,
                            canonical_path=f"raw/{raw_name}",
                            sha256=sha256(raw_text.encode("utf-8")).hexdigest(),
                        ),
                    )
                ]
            ).model_dump(mode="json"),
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    run_dir = paths.reports / "runs" / run_id
    summary = RunSummary(
        run_id=run_id,
        status="running",
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
    )
    tracer = ActivityTracer(run_dir, summary)
    journal = AttemptJournal(run_dir / "attempts.json")
    cfg = OrchestratorConfig(
        run_id=run_id,
        workspace_root=ws_root,
        engine="hybrid",
        hybrid_quality_profile="easy",
        start_at="translate",
        stop_after="translate",
        seed_chapters=0,
        max_chapter_attempts=3,
        global_model="model-global",
        translation_model="model-bulk",
        escalation_model="model-esc",
        fallback_model="model-fallback",
        llama_autostart=False,
    )
    work_data = {
        "chapter_id": cid,
        "original_title": "第二十六章 测试",
        "raw_path": str(raw_file),
        "style_path": str(paths.style),
    }
    return tmp_path, ws_root, paths, run_dir, cfg, tracer, journal, work_data


class _FakeRunner:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[tuple[str | None, int]] = []

    def open_translation_session(self, *, model=None, on_event=None, **_kwargs):
        idx = len(self.calls)
        self.calls.append((model, idx))
        handler = self.handler

        class _Sess:
            def send_turn(self, _prompt, **_kw):
                return handler(idx, model, on_event)

            def close(self):
                pass

        return _Sess()


def _success_res(conv_id: str = "conv-1") -> HarnessRunResult:
    now = datetime.now(UTC)
    return HarnessRunResult(
        exit_code=0,
        started_at=now,
        ended_at=now,
        stdout_path=Path("out"),
        stderr_path=Path("err"),
        data={"status": "SUCCESS", "conversation_id": conv_id, "usage": {}},
    )


def _emit_write(
    on_event,
    file_path: Path,
    blob: bytes,
    *,
    step_index: int = 1,
    yaml_pair: tuple[Path, bytes] | None = None,
):
    if on_event is not None:
        on_event({"event": "init", "conversation_id": "conv-1"})
    file_path.write_bytes(blob)
    if on_event is not None:
        on_event(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": step_index,
                    "state": "DONE",
                    "tool_name": "write_file",
                    "conversation_id": "conv-1",
                    "tool_info": {"parameters": {"Path": str(file_path)}},
                },
            }
        )
    if yaml_pair is not None:
        ypath, yblob = yaml_pair
        ypath.write_bytes(yblob)
        if on_event is not None:
            on_event(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": step_index + 1,
                        "state": "DONE",
                        "tool_name": "write_file",
                        "conversation_id": "conv-1",
                        "tool_info": {"parameters": {"Path": str(ypath)}},
                    },
                }
            )
    if on_event is not None:
        on_event(
            {
                "event": "result",
                "result": {"conversation_id": "conv-1", "status": "SUCCESS"},
            }
        )


def test_shadow_mode_records_metadata_only_and_falls_back(tmp_path):
    project_root, ws_root, paths, run_dir, cfg, tracer, journal, work_data = (
        _setup_pipeline_ws(tmp_path)
    )
    hook = StagingRecoveryHook(
        workspace_root=ws_root,
        run_dir=run_dir,
        lock_checker=lambda: True,
        mode="shadow",
        worker_cwd=project_root,
    )
    staged_txt_2, _ = get_staging_paths(paths, 26, run_id=cfg.run_id, attempt=2)
    wrong_txt_2 = staged_txt_2.parent / "chuong-026-attempt-02-staged.txt"
    staged_txt_3, _ = get_staging_paths(paths, 26, run_id=cfg.run_id, attempt=3)
    good_text = (
        "# Chương 26: Kiểm thử\n\nHắn bước vào đại điện, trong lòng vô cùng bình tĩnh.\n"
        * 4
    ).encode("utf-8")

    def handler(idx, _model, on_event):
        if idx == 0:
            _emit_write(on_event, wrong_txt_2, good_text)
        else:
            _emit_write(on_event, staged_txt_3, good_text)
        return _success_res()

    runner = _FakeRunner(handler)
    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=ws_root,
        run_dir=run_dir,
        tracer=tracer,
        journal=journal,
        agy_runner=runner,
        stage_hook=hook,
    )
    with (
        patch(
            "dich_truyen_agent.orchestrator.hybrid.find_project_root",
            return_value=project_root,
        ),
        patch(
            "dich_truyen_agent.orchestrator.hybrid.promote_chapter_translation",
            return_value=OperationResult(status=OperationStatus.OK, reason="ok"),
        ) as prom_mock,
    ):
        ok, stop = pipe._translate_full_chapter_via_agy(
            chapter_id=26, work_data=work_data, is_seed=False, is_extreme=False
        )

    assert ok is True and stop is None
    assert [m for m, _ in runner.calls] == ["model-esc", "model-fallback"]
    assert not staged_txt_2.exists()
    assert wrong_txt_2.exists()
    assert prom_mock.call_args.kwargs["attempt"] == 3
    shadow_rows = [
        json.loads(ln)
        for ln in (run_dir / "staging-recovery" / "shadow.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert len(shadow_rows) == 1
    assert shadow_rows[0]["eligible"] is True
    assert shadow_rows[0]["action"] == "shadow_only"


def test_recover_mode_materializes_pair_preserves_source_and_verifies_via_promote(
    tmp_path,
):
    project_root, ws_root, paths, run_dir, cfg, tracer, journal, work_data = (
        _setup_pipeline_ws(tmp_path)
    )
    hook = StagingRecoveryHook(
        workspace_root=ws_root,
        run_dir=run_dir,
        lock_checker=lambda: True,
        mode="recover",
        worker_cwd=project_root,
    )
    staged_txt_2, staged_yaml_2 = get_staging_paths(
        paths, 26, run_id=cfg.run_id, attempt=2
    )
    wrong_txt_2 = staged_txt_2.parent / "chuong-026-attempt-02-staged.txt"
    wrong_yaml_2 = staged_yaml_2.parent / "chuong-026-attempt-02-proposals.yaml"
    txt_blob = "# Chương 26: Test\n\nNội dung.\n".encode("utf-8")
    yaml_blob = "大殿:\n  translation: đại điện\n".encode("utf-8")

    def handler(_idx, _model, on_event):
        _emit_write(
            on_event,
            wrong_txt_2,
            txt_blob,
            yaml_pair=(wrong_yaml_2, yaml_blob),
        )
        return _success_res()

    runner = _FakeRunner(handler)
    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=ws_root,
        run_dir=run_dir,
        tracer=tracer,
        journal=journal,
        agy_runner=runner,
        stage_hook=hook,
    )
    with (
        patch(
            "dich_truyen_agent.orchestrator.hybrid.find_project_root",
            return_value=project_root,
        ),
        patch(
            "dich_truyen_agent.orchestrator.hybrid.promote_chapter_translation",
            return_value=OperationResult(status=OperationStatus.OK, reason="ok"),
        ) as prom_mock,
    ):
        ok, stop = pipe._translate_full_chapter_via_agy(
            chapter_id=26, work_data=work_data, is_seed=False, is_extreme=False
        )

    assert ok is True and stop is None
    assert len(runner.calls) == 1
    assert staged_txt_2.read_bytes() == txt_blob
    assert staged_yaml_2.read_bytes() == yaml_blob
    # Misnamed originals stay intact as evidence.
    assert wrong_txt_2.read_bytes() == txt_blob
    assert wrong_yaml_2.read_bytes() == yaml_blob
    assert prom_mock.call_args.kwargs["attempt"] == 2
    assert (run_dir / "staging-recovery" / "ch-0026-attempt-02.complete.json").is_file()


def test_recovered_file_failing_verify_still_falls_back_with_exact_model_and_limit(
    tmp_path,
):
    project_root, ws_root, paths, run_dir, cfg, tracer, journal, work_data = (
        _setup_pipeline_ws(tmp_path)
    )
    hook = StagingRecoveryHook(
        workspace_root=ws_root,
        run_dir=run_dir,
        lock_checker=lambda: True,
        mode="recover",
        worker_cwd=project_root,
    )
    staged_txt_2, _ = get_staging_paths(paths, 26, run_id=cfg.run_id, attempt=2)
    wrong_txt_2 = staged_txt_2.parent / "chuong-026-attempt-02-staged.txt"
    staged_txt_3, _ = get_staging_paths(paths, 26, run_id=cfg.run_id, attempt=3)

    def handler(idx, _model, on_event):
        if idx == 0:
            _emit_write(on_event, wrong_txt_2, b"bad residue \xe4\xb8\xad")
        else:
            _emit_write(on_event, staged_txt_3, b"good")
        return _success_res()

    runner = _FakeRunner(handler)
    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=ws_root,
        run_dir=run_dir,
        tracer=tracer,
        journal=journal,
        agy_runner=runner,
        stage_hook=hook,
    )
    with (
        patch(
            "dich_truyen_agent.orchestrator.hybrid.find_project_root",
            return_value=project_root,
        ),
        patch(
            "dich_truyen_agent.orchestrator.hybrid.promote_chapter_translation",
            side_effect=[
                OperationResult(
                    status=OperationStatus.ERROR,
                    reason="cjk residue",
                    data={"error_kind": "cjk_residue"},
                ),
                OperationResult(status=OperationStatus.OK, reason="ok"),
            ],
        ),
    ):
        ok, stop = pipe._translate_full_chapter_via_agy(
            chapter_id=26, work_data=work_data, is_seed=False, is_extreme=False
        )

    assert ok is True and stop is None
    assert [m for m, _ in runner.calls] == ["model-esc", "model-fallback"]
    assert journal.get_attempts(cfg.run_id, "chapter_26") == 2
    events = [
        json.loads(ln)
        for ln in (run_dir / "staging-recovery" / "staging-events.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert any(e["reason"] == "agy_promote_failed" for e in events)


def test_crash_mid_pair_resumes_before_unlink_or_reserve_without_recalling_llm(
    tmp_path,
):
    project_root, ws_root, paths, run_dir, cfg, tracer, journal, work_data = (
        _setup_pipeline_ws(tmp_path)
    )
    staged_txt_2, staged_yaml_2 = get_staging_paths(
        paths, 26, run_id=cfg.run_id, attempt=2
    )
    wrong_txt_2 = staged_txt_2.parent / "chuong-026-attempt-02-staged.txt"
    wrong_yaml_2 = staged_yaml_2.parent / "chuong-026-attempt-02-proposals.yaml"
    txt_blob = b"recovered txt"
    yaml_blob = b"term: val\n"
    wrong_txt_2.write_bytes(txt_blob)
    wrong_yaml_2.write_bytes(yaml_blob)
    # Simulate crash after TXT copied, before YAML copied and before complete receipt.
    staged_txt_2.write_bytes(txt_blob)
    txt_stat = wrong_txt_2.lstat()
    yaml_stat = wrong_yaml_2.lstat()
    intent_dir = run_dir / "staging-recovery"
    intent_dir.mkdir(parents=True, exist_ok=True)
    intent = {
        "status": "intent",
        "run_id": cfg.run_id,
        "chapter_id": 26,
        "attempt": 2,
        "files": [
            {
                "source_rel": wrong_txt_2.relative_to(paths.root.absolute()).as_posix(),
                "destination_rel": staged_txt_2.relative_to(
                    paths.root.absolute()
                ).as_posix(),
                "dev": txt_stat.st_dev,
                "ino": txt_stat.st_ino,
                "sha256": sha256(txt_blob).hexdigest(),
                "needs_copy": True,
            },
            {
                "source_rel": wrong_yaml_2.relative_to(
                    paths.root.absolute()
                ).as_posix(),
                "destination_rel": staged_yaml_2.relative_to(
                    paths.root.absolute()
                ).as_posix(),
                "dev": yaml_stat.st_dev,
                "ino": yaml_stat.st_ino,
                "sha256": sha256(yaml_blob).hexdigest(),
                "needs_copy": True,
            },
        ],
    }
    (intent_dir / "ch-0026-attempt-02.intent.json").write_text(
        json.dumps(intent), encoding="utf-8"
    )

    hook = StagingRecoveryHook(
        workspace_root=ws_root,
        run_dir=run_dir,
        lock_checker=lambda: True,
        mode="recover",
        worker_cwd=project_root,
    )
    runner = _FakeRunner(lambda *_a: (_ for _ in ()).throw(AssertionError("no LLM")))
    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=ws_root,
        run_dir=run_dir,
        tracer=tracer,
        journal=journal,
        agy_runner=runner,
        stage_hook=hook,
    )
    with (
        patch(
            "dich_truyen_agent.orchestrator.hybrid.find_project_root",
            return_value=project_root,
        ),
        patch(
            "dich_truyen_agent.orchestrator.hybrid.promote_chapter_translation",
            return_value=OperationResult(status=OperationStatus.OK, reason="ok"),
        ),
    ):
        ok, stop = pipe._translate_full_chapter_via_agy(
            chapter_id=26, work_data=work_data, is_seed=False, is_extreme=False
        )

    assert ok is True and stop is None
    assert runner.calls == []
    assert journal.get_attempts(cfg.run_id, "chapter_26") == 0
    assert staged_txt_2.read_bytes() == txt_blob
    assert staged_yaml_2.read_bytes() == yaml_blob
    assert (intent_dir / "ch-0026-attempt-02.complete.json").is_file()


def test_corrupted_journal_or_dest_conflict_blocks_without_unlink(tmp_path):
    project_root, ws_root, paths, run_dir, cfg, tracer, journal, work_data = (
        _setup_pipeline_ws(tmp_path)
    )
    staged_txt_2, _ = get_staging_paths(paths, 26, run_id=cfg.run_id, attempt=2)
    staged_txt_2.write_bytes(b"precious-existing")
    intent_dir = run_dir / "staging-recovery"
    intent_dir.mkdir(parents=True, exist_ok=True)
    (intent_dir / "ch-0026-attempt-02.intent.json").write_text(
        "{corrupted", encoding="utf-8"
    )

    hook = StagingRecoveryHook(
        workspace_root=ws_root,
        run_dir=run_dir,
        lock_checker=lambda: True,
        mode="recover",
        worker_cwd=project_root,
    )
    runner = _FakeRunner(lambda *_a: (_ for _ in ()).throw(AssertionError("no LLM")))
    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=ws_root,
        run_dir=run_dir,
        tracer=tracer,
        journal=journal,
        agy_runner=runner,
        stage_hook=hook,
    )
    with patch(
        "dich_truyen_agent.orchestrator.hybrid.find_project_root",
        return_value=project_root,
    ):
        ok, stop = pipe._translate_full_chapter_via_agy(
            chapter_id=26, work_data=work_data, is_seed=False, is_extreme=False
        )

    assert ok is False
    assert stop is not None
    assert stop["error_code"] == "staging_recovery_reconciliation_required"
    assert staged_txt_2.read_bytes() == b"precious-existing"
    assert runner.calls == []
    assert journal.get_attempts(cfg.run_id, "chapter_26") == 0


def test_complete_receipt_without_lock_raises(tmp_path):
    _project_root, ws_root, paths, run_dir, cfg, _tracer, _journal, _work_data = (
        _setup_pipeline_ws(tmp_path)
    )
    staged_txt_2, staged_yaml_2 = get_staging_paths(
        paths, 26, run_id=cfg.run_id, attempt=2
    )
    intent_dir = run_dir / "staging-recovery"
    intent_dir.mkdir(parents=True, exist_ok=True)
    (intent_dir / "ch-0026-attempt-02.intent.json").write_text("{}", encoding="utf-8")
    hook = StagingRecoveryHook(
        workspace_root=ws_root,
        run_dir=run_dir,
        lock_checker=lambda: False,
        mode="recover",
    )
    with pytest.raises(StagingRecoveryError, match="lock"):
        hook.before_attempt(
            paths,
            run_id=cfg.run_id,
            chapter_id=26,
            attempt=2,
            staged_txt=staged_txt_2,
            staged_yaml=staged_yaml_2,
        )


def test_case26_clone_metadata_eligibility(tmp_path):
    _project_root, ws_root, paths, run_dir, cfg, _tracer, _journal, _work_data = (
        _setup_pipeline_ws(tmp_path)
    )
    staging = run_dir / "staging"
    (staging / "chuong-026-attempt-02-staged.txt").write_bytes(b"historical")

    # Missing pre-attempt shadow evidence -> ineligible, research only
    res = evaluate_clone_case26_eligibility(ws_root, run_id=cfg.run_id)
    assert res["eligible"] is False
    assert res["reason"] == "missing_pre_attempt_event_evidence"
    assert res["research_only"] is True
    assert res["candidates"] == ["chuong-026-attempt-02-staged.txt"]

    # When shadow evidence is recorded -> still research_only until blind review
    shadow_log = run_dir / "staging-recovery" / "shadow.jsonl"
    shadow_log.parent.mkdir(parents=True, exist_ok=True)
    shadow_log.write_text(
        json.dumps({"chapter_id": 26, "attempt": 2, "eligible": True}) + "\n",
        encoding="utf-8",
    )
    res2 = evaluate_clone_case26_eligibility(ws_root, run_id=cfg.run_id)
    assert res2["eligible"] is True
    assert res2["research_only"] is True


def test_complete_receipt_before_promote_resumes_without_recalling_llm(tmp_path):
    project_root, ws_root, paths, run_dir, cfg, tracer, journal, work_data = (
        _setup_pipeline_ws(tmp_path)
    )
    staged_txt_2, _ = get_staging_paths(paths, 26, run_id=cfg.run_id, attempt=2)
    wrong_txt_2 = staged_txt_2.parent / "chuong-026-attempt-02-staged.txt"
    blob = b"already-copied"
    wrong_txt_2.write_bytes(blob)
    staged_txt_2.write_bytes(blob)
    st = wrong_txt_2.lstat()
    intent_dir = run_dir / "staging-recovery"
    intent_dir.mkdir(parents=True, exist_ok=True)
    files = [
        {
            "source_rel": wrong_txt_2.relative_to(paths.root.absolute()).as_posix(),
            "destination_rel": staged_txt_2.relative_to(
                paths.root.absolute()
            ).as_posix(),
            "dev": st.st_dev,
            "ino": st.st_ino,
            "sha256": sha256(blob).hexdigest(),
            "needs_copy": True,
        }
    ]
    intent_bytes = json.dumps(
        {
            "status": "intent",
            "run_id": cfg.run_id,
            "chapter_id": 26,
            "attempt": 2,
            "files": files,
        },
        sort_keys=True,
    )
    (intent_dir / "ch-0026-attempt-02.intent.json").write_text(
        intent_bytes, encoding="utf-8"
    )
    (intent_dir / "ch-0026-attempt-02.complete.json").write_text(
        json.dumps(
            {
                "status": "complete",
                "run_id": cfg.run_id,
                "chapter_id": 26,
                "attempt": 2,
                "intent_sha256": sha256(intent_bytes.encode("utf-8")).hexdigest(),
                "files": files,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    hook = StagingRecoveryHook(
        workspace_root=ws_root,
        run_dir=run_dir,
        lock_checker=lambda: True,
        mode="recover",
        worker_cwd=project_root,
    )
    runner = _FakeRunner(lambda *_a: (_ for _ in ()).throw(AssertionError("no LLM")))
    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=ws_root,
        run_dir=run_dir,
        tracer=tracer,
        journal=journal,
        agy_runner=runner,
        stage_hook=hook,
    )
    with (
        patch(
            "dich_truyen_agent.orchestrator.hybrid.find_project_root",
            return_value=project_root,
        ),
        patch(
            "dich_truyen_agent.orchestrator.hybrid.promote_chapter_translation",
            return_value=OperationResult(status=OperationStatus.OK, reason="ok"),
        ),
    ):
        ok, stop = pipe._translate_full_chapter_via_agy(
            chapter_id=26, work_data=work_data, is_seed=False, is_extreme=False
        )
    assert ok is True and stop is None
    assert runner.calls == []
    assert journal.get_attempts(cfg.run_id, "chapter_26") == 0
    # Tampered destination after complete receipt must block instead of promoting.
    staged_txt_2.write_bytes(b"corrupted")
    with pytest.raises(StagingRecoveryError, match="hash mismatch"):
        hook.before_attempt(
            paths,
            run_id=cfg.run_id,
            chapter_id=26,
            attempt=2,
            staged_txt=staged_txt_2,
            staged_yaml=staged_txt_2,
        )


def test_agy_stream_emits_real_tool_call_count(tmp_path):
    import io

    from dich_truyen_agent.orchestrator.runners.agy_stream import AgyStreamSession

    def _run_stream(events: list[dict]):
        ndjson = "\n".join(json.dumps(e) for e in events) + "\n"

        class _FakeProc:
            def __init__(self, *_a, **_kw):
                self.stdin = io.StringIO()
                self.stdout = io.StringIO(ndjson)
                self.stderr = io.StringIO("")
                self.returncode = 0

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        sess = AgyStreamSession(
            argv=["agy"],
            cwd=tmp_path,
            log_dir=tmp_path / "logs",
            model="gemini-4-neon-medium",
            proc_factory=_FakeProc,
        )
        try:
            return sess.send_turn("hi", timeout_seconds=10)
        finally:
            sess.close()

    base_events = [
        {"event": "init", "conversation_id": "c1"},
        {
            "event": "step_update",
            "step_update": {
                "state": "DONE",
                "step_index": 0,
                "step_type": "user_input",
            },
        },
        {
            "event": "step_update",
            "step_update": {
                "state": "DONE",
                "step_index": 1,
                "step_type": "agent_response",
                "usage": {
                    "input_tokens": 100,
                    "cache_read_tokens": 200,
                    "output_tokens": 50,
                },
            },
        },
        {
            "event": "result",
            "result": {
                "conversation_id": "c1",
                "status": "SUCCESS",
                "response": "{}",
                "usage": {
                    "input_tokens": 100,
                    "cache_read_tokens": 200,
                    "output_tokens": 50,
                },
            },
        },
    ]
    res_no_tool = _run_stream(base_events)
    assert res_no_tool.data["step_count"] == 2
    assert res_no_tool.data["llm_call_count"] == 1
    assert res_no_tool.data["tool_call_count"] == 0

    with_tool = [
        *base_events[:2],
        {
            "event": "step_update",
            "step_update": {"state": "DONE", "step_index": 2, "step_type": "tool"},
        },
        *base_events[2:],
    ]
    res_tool = _run_stream(with_tool)
    assert res_tool.data["step_count"] == 3
    assert res_tool.data["llm_call_count"] == 1
    assert res_tool.data["tool_call_count"] == 1


def test_production_staging_hook_quiet_causes_and_workspace_lock_is_held(tmp_path):
    from dich_truyen_agent.orchestrator.orchestrator import WorkspaceLock

    lock = WorkspaceLock(tmp_path / "run.lock")
    assert lock.is_held is False
    assert lock.acquire() is True
    try:
        assert lock.is_held is True
        run_dir = tmp_path / "run"
        hook = StagingRecoveryHook(
            workspace_root=tmp_path,
            run_dir=run_dir,
            lock_checker=lambda: lock.is_held,
            mode="recover",
            record_causes=False,
        )
        hook.record_cause(26, "ladder", "agy_turn_failed", attempt=1)
        assert not (run_dir / "staging-recovery").exists()
    finally:
        lock.release()
    assert lock.is_held is False
