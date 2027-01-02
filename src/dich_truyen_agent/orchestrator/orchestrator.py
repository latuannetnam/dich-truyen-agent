from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver

from dich_truyen_agent.models import (
    BookMetadata,
    BookState,
    ChapterCatalog,
    OperationStatus,
    StageStatus,
)
from dich_truyen_agent.orchestrator.attempts import AttemptJournal
from dich_truyen_agent.orchestrator.graph import GraphRunner
from dich_truyen_agent.orchestrator.models import (
    OrchestratorConfig,
    RunOutcome,
    RunPolicy,
    RunSummary,
    quality_snapshot,
    resolve_quality_policy,
)
from dich_truyen_agent.orchestrator.quota import (
    UltraQuotaGuard,
    _parse_iso_dt,
    interruptible_wait,
)
from dich_truyen_agent.orchestrator.runners.agy import AgyRunner
from dich_truyen_agent.orchestrator.runners.base import HarnessRunner
from dich_truyen_agent.orchestrator.runners.llama_server import validate_loopback_url
from dich_truyen_agent.orchestrator.tracer import ActivityTracer
from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps
from dich_truyen_agent.paths import find_project_root, workspace_paths
from dich_truyen_agent.storage import atomic_write_text, load_yaml_model
from dich_truyen_agent.styles import load_style, resolve_style_path
from dich_truyen_agent.workspace import (
    get_next_pending_translation,
    initialize_workspace,
)


def _open_checkpoint_conn(db_path: Path) -> sqlite3.Connection:
    """Open SQLite checkpointer connection configured with WAL and busy timeout."""
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def _count_completed_translations(workspace_root: Path) -> int:
    """Return number of chapters with COMPLETED translation status in state.yaml."""
    state_file = workspace_root / "state.yaml"
    if not state_file.is_file():
        return 0
    try:
        state = load_yaml_model(state_file, BookState)
        return sum(
            1 for ch in state.chapters if ch.translation.status is StageStatus.COMPLETED
        )
    except Exception:
        return 0


def _lock_path(workspace_root: Path) -> Path:
    raw_path = Path(workspace_root)
    paths = workspace_paths(raw_path.parent, raw_path.name)
    resolved = paths.root.resolve()
    locks_dir = resolved.parent / ".orchestrator-locks"
    return locks_dir / f"{resolved.name}.lock"


def _legacy_lock_path(workspace_root: Path) -> Path:
    return Path(workspace_root).resolve() / "reports" / "runs" / ".orchestrator.lock"


class WorkspaceLock:
    """Inter-process workspace lock to prevent concurrent orchestrator runs."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._file: Any = None

    @property
    def is_held(self) -> bool:
        return self._file is not None

    def acquire(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._file = open(self.lock_path, "a+", encoding="utf-8")
            if sys.platform == "win32":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._file.seek(0)
            self._file.truncate()
            self._file.write(f"pid={os.getpid()}\n")
            self._file.flush()
            return True
        except (BlockingIOError, OSError, PermissionError):
            if self._file:
                try:
                    self._file.close()
                except Exception:
                    pass
                self._file = None
            return False

    def release(self) -> None:
        if self._file is not None:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    self._file.seek(0)
                    msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                self._file.close()
            except Exception:
                pass
            self._file = None

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.release()


class BookOrchestrator:
    """Durable lifecycle manager for novel translation workflow."""

    def __init__(
        self,
        runner: HarnessRunner | None = None,
        ops: WorkspaceOps | None = None,
        quota_guard: UltraQuotaGuard | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        cancel_event: threading.Event | None = None,
        hybrid_observer: Callable[..., None] | None = None,
        hybrid_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.runner = runner or AgyRunner()
        self.ops = ops or WorkspaceOps()
        self.quota_guard = quota_guard
        self.sleep_fn = sleep_fn
        self.cancel_event = cancel_event
        self.hybrid_observer = hybrid_observer
        self.hybrid_factory = hybrid_factory

    def _manifest_path(self, workspace_root: Path) -> Path:
        return workspace_root / "reports" / "runs" / "manifest.json"

    def _lock_path(self, workspace_root: Path) -> Path:
        return _lock_path(workspace_root)

    def _legacy_lock_path(self, workspace_root: Path) -> Path:
        return _legacy_lock_path(workspace_root)

    def _acquire_locks(
        self, workspace_root: Path
    ) -> tuple[WorkspaceLock | None, WorkspaceLock | None]:
        try:
            ext_path = self._lock_path(workspace_root)
        except Exception:
            return None, None
        ext_lock = WorkspaceLock(ext_path)
        if not ext_lock.acquire():
            return None, None
        legacy_path = self._legacy_lock_path(workspace_root)
        legacy_lock = None
        if legacy_path.is_file():
            legacy_lock = WorkspaceLock(legacy_path)
            if not legacy_lock.acquire():
                ext_lock.release()
                return None, None
        return ext_lock, legacy_lock

    def _release_locks(
        self,
        ext_lock: WorkspaceLock | None,
        legacy_lock: WorkspaceLock | None,
    ) -> None:
        if legacy_lock is not None:
            try:
                legacy_lock.release()
            except Exception:
                pass
        if ext_lock is not None:
            try:
                ext_lock.release()
            except Exception:
                pass

    def _load_manifest(self, workspace_root: Path) -> dict[str, Any] | None:
        manifest_file = self._manifest_path(workspace_root)
        if not manifest_file.is_file():
            return None
        try:
            return json.loads(manifest_file.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _save_manifest(self, workspace_root: Path, data: dict[str, Any]) -> None:
        manifest_file = self._manifest_path(workspace_root)
        manifest_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = manifest_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(manifest_file)

    def start(
        self,
        config_or_workspace: OrchestratorConfig | Path | str,
        **kwargs: Any,
    ) -> RunOutcome:
        if isinstance(config_or_workspace, OrchestratorConfig):
            config = config_or_workspace
        else:
            try:
                config = OrchestratorConfig(
                    workspace_root=Path(config_or_workspace), **kwargs
                )
            except Exception as e:
                start_at = str(kwargs.get("start_at", "auto"))
                stop_after = str(kwargs.get("stop_after", "export"))
                return RunOutcome(
                    status="blocked",
                    run_id="invalid",
                    selected_span=(start_at, stop_after),
                    current_phase="inspect",
                    error_message=str(e),
                    exit_code=3,
                )

        workspace_root = config.workspace_root
        try:
            self._lock_path(workspace_root)
        except Exception as e:
            return RunOutcome(
                status="blocked",
                run_id=config.run_id,
                selected_span=(config.start_at, config.stop_after),
                current_phase="inspect",
                error_message=f"Invalid workspace path or slug: {e}",
                exit_code=3,
            )

        outcome = self._run_once_start(config)
        if outcome.status == "quota_wait_5h":
            return self._supervise_quota_wait(workspace_root, outcome)
        return outcome

    def _effective_hybrid_factory(
        self,
        workspace_root: Path,
        run_dir: Path,
        ext_lock: WorkspaceLock | None,
    ) -> Callable[..., Any] | None:
        if self.hybrid_factory is not None:
            return self.hybrid_factory
        if ext_lock is None or not isinstance(self.runner, AgyRunner):
            return None
        from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
        from dich_truyen_agent.orchestrator.staging_recovery import StagingRecoveryHook

        hook = StagingRecoveryHook(
            workspace_root=workspace_root,
            run_dir=run_dir,
            lock_checker=lambda: ext_lock.is_held,
            mode="recover",
            record_causes=False,
        )

        def _factory(**kwargs: Any) -> HybridTranslationPipeline:
            kwargs.setdefault("stage_hook", hook)
            return HybridTranslationPipeline(**kwargs)

        return _factory

    def _run_once_start(self, config: OrchestratorConfig) -> RunOutcome:
        workspace_root = config.workspace_root
        ext_lock, legacy_lock = self._acquire_locks(workspace_root)
        if ext_lock is None:
            return RunOutcome(
                status="blocked",
                run_id=config.run_id,
                selected_span=(config.start_at, config.stop_after),
                current_phase="lock",
                error_code="workspace_locked",
                error_message="Workspace is locked by another process",
                exit_code=3,
            )

        try:
            return self._execute_start(config, ext_lock=ext_lock)
        finally:
            self._release_locks(ext_lock, legacy_lock)

    def _discover_title(self, source_url: str, workspace_root: Path) -> str | None:
        try:
            import asyncio
            from dich_truyen_agent.crawl_batch import discover_initial_title
            from dich_truyen_agent.paths import find_project_root

            project_root = find_project_root(workspace_root)
            return asyncio.run(
                discover_initial_title(
                    project_root, source_url, workspace_root=workspace_root
                )
            )
        except Exception:
            return None

    def _execute_start(
        self,
        config: OrchestratorConfig,
        *,
        ext_lock: WorkspaceLock | None = None,
    ) -> RunOutcome:
        workspace_root = config.workspace_root
        paths = workspace_paths(workspace_root.parent, workspace_root.name)

        if not paths.book.is_file():
            if not config.source_url:
                return RunOutcome(
                    status="blocked",
                    run_id=config.run_id,
                    selected_span=(config.start_at, config.stop_after),
                    current_phase="inspect",
                    error_message=f"workspace metadata book.yaml is missing: {paths.book}",
                    exit_code=3,
                )

            project_root = find_project_root(workspace_root)
            style_key = config.style
            try:
                style_path = resolve_style_path(
                    project_root, Path(style_key) if style_key else None
                )
            except Exception as e:
                return RunOutcome(
                    status="blocked",
                    run_id=config.run_id,
                    selected_span=(config.start_at, config.stop_after),
                    current_phase="inspect",
                    error_code="invalid_style",
                    error_message=f"Invalid style profile: {e}",
                    exit_code=3,
                )

            title = config.title
            if not title:
                title = self._discover_title(config.source_url, workspace_root)
            if not title or not title.strip():
                return RunOutcome(
                    status="blocked",
                    run_id=config.run_id,
                    selected_span=(config.start_at, config.stop_after),
                    current_phase="inspect",
                    error_code="missing_title",
                    error_message="Could not discover novel title and no title was provided.",
                    exit_code=3,
                )

            slug = config.book_slug or workspace_root.name
            metadata = BookMetadata(
                title=title.strip(),
                author=config.author or "Unknown",
                source_url=config.source_url,
                book_slug=slug,
                scope_managed=True,
            )
            catalog = ChapterCatalog(chapters=[])
            style_obj = load_style(style_path)
            init_res = initialize_workspace(
                workspace_root.parent, metadata, catalog, style_obj
            )
            if init_res.status != OperationStatus.OK:
                return RunOutcome(
                    status="blocked",
                    run_id=config.run_id,
                    selected_span=(config.start_at, config.stop_after),
                    current_phase="inspect",
                    error_message=f"Failed to initialize workspace: {init_res.reason}",
                    exit_code=3,
                )
        else:
            existing_meta = load_yaml_model(paths.book, BookMetadata)
            if (
                config.source_url
                and existing_meta.source_url
                and existing_meta.source_url != config.source_url
            ):
                return RunOutcome(
                    status="blocked",
                    run_id=config.run_id,
                    selected_span=(config.start_at, config.stop_after),
                    current_phase="inspect",
                    error_code="source_url_mismatch",
                    error_message=f"Workspace source URL {existing_meta.source_url} does not match {config.source_url}",
                    exit_code=3,
                )
            if paths.source_scope.is_file():
                from dich_truyen_agent.scope import load_source_scope

                try:
                    scope_rec = load_source_scope(paths.source_scope)
                    if (
                        config.scope_limit is not None
                        and config.scope_limit != scope_rec.requested_limit
                    ):
                        return RunOutcome(
                            status="blocked",
                            run_id=config.run_id,
                            selected_span=(config.start_at, config.stop_after),
                            current_phase="inspect",
                            error_code="scope_conflict",
                            error_message=f"Cannot change scope limit of existing scoped workspace from {scope_rec.requested_limit} to {config.scope_limit}.",
                            exit_code=3,
                        )
                except Exception as e:
                    return RunOutcome(
                        status="blocked",
                        run_id=config.run_id,
                        selected_span=(config.start_at, config.stop_after),
                        current_phase="inspect",
                        error_code="scope_error",
                        error_message=f"Failed to load existing source scope: {e}",
                        exit_code=3,
                    )

        # Check manifest for previous paused/waiting run
        manifest = self._load_manifest(workspace_root)
        if manifest and manifest.get("status") in ("paused", "quota_wait_5h"):
            old_run_id = manifest.get("current_run_id")
            if config.start_at == "auto":
                # Plain new invocation reports pending resume
                return RunOutcome(
                    status="paused",
                    run_id=old_run_id or config.run_id,
                    selected_span=(
                        manifest.get("start_at", "auto"),
                        manifest.get("stop_after", "export"),
                    ),
                    current_phase="paused",
                    error_message=f"Run {old_run_id} is paused. Resume it with --resume or start a new run with an explicit --start-at.",
                    next_command=f"orchestrate --workspace {workspace_root} --resume",
                    exit_code=2,
                )
            else:
                # Explicit new --start-at marks old run superseded
                if old_run_id:
                    old_summary_file = (
                        workspace_root
                        / "reports"
                        / "runs"
                        / old_run_id
                        / "run_summary.json"
                    )
                    if old_summary_file.is_file():
                        try:
                            old_summary = json.loads(
                                old_summary_file.read_text(encoding="utf-8")
                            )
                            old_summary["status"] = "superseded"
                            old_summary["finished_at"] = datetime.now(UTC).isoformat()
                            old_summary_file.write_text(
                                json.dumps(old_summary, indent=2), encoding="utf-8"
                            )
                        except Exception:
                            pass

        # Pin policy before native model discovery, even if discovery fails.
        run_dir = workspace_root / "reports" / "runs" / config.run_id
        tracer = ActivityTracer(
            run_dir,
            RunSummary(
                run_id=config.run_id,
                status="running",
                start_at=config.start_at,
                stop_after=config.stop_after,
                selected_span=(config.start_at, config.stop_after),
                current_phase="inspect",
                requested_formats=config.formats,
                global_model=config.global_model,
                translation_model=config.translation_model,
                allow_harness_permission_bypass=config.allow_harness_permission_bypass,
                run_policy=RunPolicy.from_config(config).model_dump(),
            ),
        )
        if config.engine == "agy" and config.hybrid_quality_profile_explicit:
            print(
                "Hybrid quality profile saved, inactive while engine is agy.",
                file=sys.stderr,
            )

        # Model validation preflight (easy always requires agy for audit/monitoring/arbitration)
        skip_agy_preflight = (
            config.engine == "hybrid"
            and config.hybrid_quality_profile != "easy"
            and config.hybrid_glossary_mode in ("local", "off")
        )
        if (
            not skip_agy_preflight
            and config.start_at not in ("qa", "export")
            and hasattr(self.runner, "get_available_models")
        ):
            models_to_check: list[str] = []
            for candidate in (
                config.global_model,
                config.translation_model,
                config.escalation_model,
            ):
                if candidate and candidate not in models_to_check:
                    models_to_check.append(candidate)
            if models_to_check or config.fallback_model:
                try:
                    avail = self.runner.get_available_models()
                except Exception:
                    avail = None
                if avail:
                    for m in models_to_check:
                        if m not in avail:
                            tracer.update_status(
                                "blocked",
                                current_phase="model_preflight",
                                error_code="invalid_model",
                            )
                            return RunOutcome(
                                status="blocked",
                                run_id=config.run_id,
                                selected_span=(
                                    config.start_at,
                                    config.stop_after,
                                ),
                                current_phase="model_preflight",
                                error_code="invalid_model",
                                error_message=f"Requested model '{m}' is not available in agy models ({avail})",
                                exit_code=3,
                            )
                    if config.fallback_model and config.fallback_model not in avail:
                        if config.fallback_model_explicit:
                            tracer.update_status(
                                "blocked",
                                current_phase="model_preflight",
                                error_code="invalid_model",
                            )
                            return RunOutcome(
                                status="blocked",
                                run_id=config.run_id,
                                selected_span=(
                                    config.start_at,
                                    config.stop_after,
                                ),
                                current_phase="model_preflight",
                                error_code="invalid_model",
                                error_message=f"Requested model '{config.fallback_model}' is not available in agy models ({avail})",
                                exit_code=3,
                            )
                        config.fallback_model = None
                        tracer.summary.run_policy = RunPolicy.from_config(
                            config
                        ).model_dump()
                        tracer.write_summary()
        # Persist initial manifest
        self._save_manifest(
            workspace_root,
            {
                "current_run_id": config.run_id,
                "status": "running",
                "start_at": config.start_at,
                "stop_after": config.stop_after,
                "selected_span": [config.start_at, config.stop_after],
                "updated_at": datetime.now(UTC).isoformat(),
            },
        )

        # SQLite checkpointer
        db_path = run_dir / "checkpoint.sqlite"
        conn = _open_checkpoint_conn(db_path)
        saver = SqliteSaver(conn)

        journal = AttemptJournal(run_dir / "attempts.json")
        graph_runner = GraphRunner(
            ops=self.ops,
            runner=self.runner,
            config=config,
            checkpointer=saver,
            journal=journal,
            tracer=tracer,
            quota_guard=self.quota_guard,
            hybrid_observer=self.hybrid_observer,
            hybrid_factory=self._effective_hybrid_factory(
                workspace_root, run_dir, ext_lock
            ),
        )

        try:
            outcome = graph_runner.run()
        finally:
            conn.close()

        # Update manifest with final status
        self._save_manifest(
            workspace_root,
            {
                "current_run_id": config.run_id,
                "status": outcome.status,
                "start_at": config.start_at,
                "stop_after": config.stop_after,
                "selected_span": [config.start_at, config.stop_after],
                "updated_at": datetime.now(UTC).isoformat(),
            },
        )
        return outcome

    def resume(
        self,
        workspace: Path | str,
        decision: str | bool | None = None,
        *,
        engine_override: str | None = None,
        hybrid_overrides: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> RunOutcome:
        workspace_root = Path(workspace)
        try:
            self._lock_path(workspace_root)
        except Exception as e:
            return RunOutcome(
                status="blocked",
                run_id="unknown",
                selected_span=("auto", "export"),
                current_phase="resume",
                error_message=f"Invalid workspace path or slug: {e}",
                exit_code=3,
            )

        outcome = self._run_once_resume(
            workspace_root,
            decision=decision,
            engine_override=engine_override,
            hybrid_overrides=hybrid_overrides,
        )
        if outcome.status == "quota_wait_5h":
            return self._supervise_quota_wait(workspace_root, outcome)
        return outcome

    def _run_once_resume(
        self,
        workspace_root: Path,
        *,
        decision: str | bool | None = None,
        pending_wait_event: dict[str, Any] | None = None,
        engine_override: str | None = None,
        hybrid_overrides: dict[str, Any] | None = None,
    ) -> RunOutcome:
        ext_lock, legacy_lock = self._acquire_locks(workspace_root)
        if ext_lock is None:
            return RunOutcome(
                status="blocked",
                run_id="unknown",
                selected_span=("auto", "export"),
                current_phase="lock",
                error_code="workspace_locked",
                error_message="Workspace is locked by another process",
                exit_code=3,
            )

        try:
            manifest = self._load_manifest(workspace_root)
            if not manifest or not manifest.get("current_run_id"):
                return RunOutcome(
                    status="error",
                    run_id="unknown",
                    selected_span=("auto", "export"),
                    current_phase="resume",
                    error_code="no_saved_run",
                    error_message="No run found to resume. Please start a new run.",
                    exit_code=1,
                )

            run_id = manifest["current_run_id"]
            run_dir = workspace_root / "reports" / "runs" / run_id
            summary_file = run_dir / "run_summary.json"
            if not summary_file.is_file():
                return RunOutcome(
                    status="error",
                    run_id=run_id,
                    selected_span=("auto", "export"),
                    current_phase="resume",
                    error_code="missing_run_summary",
                    error_message=f"Run summary for {run_id} is missing.",
                    exit_code=1,
                )

            summary = json.loads(summary_file.read_text(encoding="utf-8"))
            if summary.get("status") == "superseded":
                return RunOutcome(
                    status="blocked",
                    run_id=run_id,
                    selected_span=tuple(
                        summary.get("selected_span", ["auto", "export"])
                    ),
                    current_phase="resume",
                    error_code="run_superseded",
                    error_message=f"Run {run_id} has been superseded and cannot be resumed.",
                    exit_code=3,
                )

            if summary.get("status") == "completed":
                return RunOutcome(
                    status="blocked",
                    run_id=run_id,
                    selected_span=tuple(
                        summary.get("selected_span", ["auto", "export"])
                    ),
                    current_phase="resume",
                    error_code="run_completed",
                    error_message=f"Run {run_id} is already completed.",
                    exit_code=3,
                )

            if summary.get("status") in ("blocked", "error"):
                return RunOutcome(
                    status="blocked",
                    run_id=run_id,
                    selected_span=tuple(
                        summary.get("selected_span", ["auto", "export"])
                    ),
                    current_phase="resume",
                    error_code=f"run_{summary.get('status')}",
                    error_message=(
                        f"Run {run_id} ended with terminal status '{summary.get('status')}' "
                        "and cannot be resumed; start a new run instead."
                    ),
                    exit_code=3,
                )

            expected_digest = summary.get("source_scope_digest")
            if expected_digest:
                paths = workspace_paths(workspace_root.parent, workspace_root.name)
                if not paths.source_scope.is_file():
                    return RunOutcome(
                        status="blocked",
                        run_id=run_id,
                        selected_span=tuple(
                            summary.get("selected_span", ["auto", "export"])
                        ),
                        current_phase="resume",
                        error_code="scope_digest_mismatch",
                        error_message=f"Source scope file missing on resume: {paths.source_scope}",
                        exit_code=3,
                    )
                from dich_truyen_agent.scope import load_source_scope

                try:
                    scope_rec = load_source_scope(paths.source_scope)
                    if scope_rec.source_digest != expected_digest:
                        return RunOutcome(
                            status="blocked",
                            run_id=run_id,
                            selected_span=tuple(
                                summary.get("selected_span", ["auto", "export"])
                            ),
                            current_phase="resume",
                            error_code="scope_digest_mismatch",
                            error_message=f"Source scope digest changed from {expected_digest} to {scope_rec.source_digest}.",
                            exit_code=3,
                        )
                except Exception as e:
                    return RunOutcome(
                        status="blocked",
                        run_id=run_id,
                        selected_span=tuple(
                            summary.get("selected_span", ["auto", "export"])
                        ),
                        current_phase="resume",
                        error_code="scope_digest_mismatch",
                        error_message=f"Failed to validate source scope on resume: {e}",
                        exit_code=3,
                    )

            db_path = run_dir / "checkpoint.sqlite"
            if not db_path.is_file():
                return RunOutcome(
                    status="error",
                    run_id=run_id,
                    selected_span=tuple(
                        summary.get("selected_span", ["auto", "export"])
                    ),
                    current_phase="resume",
                    error_code="missing_checkpoint",
                    error_message=f"Checkpoint file for run {run_id} is missing.",
                    exit_code=1,
                )

            conn = _open_checkpoint_conn(db_path)
            saver = SqliteSaver(conn)

            # Reconstruct config pinned from saved summary / run_policy
            policy = summary.get("run_policy") or {}
            config_kwargs: dict[str, Any] = {
                "run_id": run_id,
                "workspace_root": workspace_root,
                "start_at": summary.get("start_at", "auto"),
                "stop_after": summary.get("stop_after", "export"),
                "scope_limit": policy.get("scope_limit", summary.get("scope_limit")),
                "formats": policy.get(
                    "formats", summary.get("requested_formats", ["epub", "txt"])
                ),
                "auto_approve": policy.get(
                    "auto_approve", summary.get("auto_approve", False)
                ),
                "allow_warnings": policy.get(
                    "allow_warnings", summary.get("allow_warnings", False)
                ),
                "global_model": policy.get("global_model", summary.get("global_model")),
                "translation_model": policy.get(
                    "translation_model", summary.get("translation_model")
                ),
                "escalation_model": policy.get(
                    "escalation_model", summary.get("escalation_model")
                ),
                "fallback_model": policy.get(
                    "fallback_model", summary.get("fallback_model")
                ),
                "allow_harness_permission_bypass": policy.get(
                    "allow_harness_permission_bypass",
                    summary.get("allow_harness_permission_bypass", False),
                ),
            }
            for field_name in (
                "batch_size",
                "timeout_seconds",
                "crawl_timeout_seconds",
                "translation_timeout_seconds",
                "qa_timeout_seconds",
                "export_timeout_seconds",
                "max_repair_attempts",
                "max_chapter_attempts",
                "seed_chapters",
                "quota_floor_5h",
                "quota_floor_weekly",
                "quota_auto_wait_5h",
            ):
                val = policy.get(field_name)
                if val is None:
                    val = summary.get(field_name)
                if val is not None:
                    config_kwargs[field_name] = val

            prev_engine = str(policy.get("engine") or "agy")
            for field_name in (
                "engine",
                "requested_engine",
                "effective_engine",
                "llama_url",
                "llama_bin",
                "llama_model",
                "llama_mtp_model",
                "llama_mtp_disabled",
                "llama_lora",
                "llama_lora_disabled",
                "llama_n_cpu_moe",
                "llama_autostart",
                "hybrid_chunk_threshold_cjk",
                "hybrid_chunk_target_cjk",
                "hybrid_max_local_cjk",
                "hybrid_glossary_mode",
                "hybrid_glossary_window_chapters",
                "hybrid_glossary_batch_candidates",
                "qa_mode",
                "qa_mode_explicit",
                "qa_repair",
                "qa_repair_explicit",
                "difficulty_calibration_path",
                "difficulty_calibration_digest",
                "policy_digest",
            ):
                val = policy.get(field_name)
                if val is not None:
                    config_kwargs[field_name] = val

            applied_overrides: dict[str, Any] = {}
            if engine_override is not None:
                config_kwargs["engine"] = engine_override
                applied_overrides["engine"] = engine_override
            if hybrid_overrides:
                normalized_overrides = dict(hybrid_overrides)
                for path_key, disabled_key in (
                    ("llama_mtp_model", "llama_mtp_disabled"),
                    ("llama_lora", "llama_lora_disabled"),
                ):
                    if path_key in normalized_overrides:
                        val = normalized_overrides[path_key]
                        if val is None or (
                            isinstance(val, str)
                            and val.strip().lower() in {"none", "off", "false", "0"}
                        ):
                            normalized_overrides[path_key] = None
                            normalized_overrides.setdefault(disabled_key, True)
                        else:
                            normalized_overrides[path_key] = (
                                val.strip() if isinstance(val, str) else val
                            )
                            normalized_overrides.setdefault(disabled_key, False)
                config_kwargs.update(normalized_overrides)
                applied_overrides.update(normalized_overrides)

            prev_error_code = str(summary.get("error_code") or "")
            is_remediation_resume = summary.get(
                "status"
            ) == "paused" and prev_error_code in (
                "local_runtime_remediation_required",
                "calibration_remediation_required",
            )
            if is_remediation_resume:
                env_file = find_project_root(workspace_root) / ".env"
                if prev_error_code == "local_runtime_remediation_required":
                    env_hybrid = OrchestratorConfig.resolve_hybrid_settings(
                        env_file=env_file, llama_only=True
                    )
                    for k in (
                        "llama_bin",
                        "llama_model",
                        "llama_mtp_model",
                        "llama_mtp_disabled",
                        "llama_mtp_model_explicit",
                        "llama_lora",
                        "llama_lora_disabled",
                        "llama_url",
                        "llama_n_cpu_moe",
                        "llama_autostart",
                    ):
                        if k in applied_overrides:
                            continue
                        if k in env_hybrid:
                            config_kwargs[k] = env_hybrid[k]
                elif prev_error_code == "calibration_remediation_required":
                    from dich_truyen_agent.orchestrator.calibration import (
                        resolve_calibration_from_env,
                    )

                    cal_p, cal_d = resolve_calibration_from_env(
                        resume=False, env_file=env_file
                    )
                    config_kwargs["difficulty_calibration_path"] = cal_p
                    config_kwargs["difficulty_calibration_digest"] = cal_d

            if config_kwargs.get("engine") in ("hybrid", "auto") and (
                prev_engine not in ("hybrid", "auto")
                or any(
                    not config_kwargs.get(k)
                    and not (
                        k == "llama_mtp_model"
                        and config_kwargs.get("llama_mtp_disabled")
                    )
                    for k in ("llama_bin", "llama_model", "llama_mtp_model")
                )
            ):
                env_file = find_project_root(workspace_root) / ".env"
                env_hybrid = OrchestratorConfig.resolve_hybrid_settings(
                    env_file=env_file, llama_only=True
                )
                for k in (
                    "llama_bin",
                    "llama_model",
                    "llama_mtp_model",
                    "llama_lora",
                    "llama_url",
                    "llama_n_cpu_moe",
                ):
                    if k == "llama_url":
                        url_explicit = bool(
                            hybrid_overrides and "llama_url" in hybrid_overrides
                        )
                        is_default_on_switch = (
                            prev_engine not in ("hybrid", "auto")
                            and not url_explicit
                            and config_kwargs.get("llama_url")
                            in (None, "", "http://127.0.0.1:1235")
                        )
                        if (
                            not config_kwargs.get("llama_url") or is_default_on_switch
                        ) and env_hybrid.get("llama_url"):
                            config_kwargs["llama_url"] = env_hybrid["llama_url"]
                    elif k == "llama_n_cpu_moe":
                        ncmoe_explicit = bool(
                            hybrid_overrides and "llama_n_cpu_moe" in hybrid_overrides
                        )
                        if (
                            prev_engine not in ("hybrid", "auto")
                            and not ncmoe_explicit
                            and config_kwargs.get("llama_n_cpu_moe") is None
                            and env_hybrid.get("llama_n_cpu_moe") is not None
                        ):
                            config_kwargs["llama_n_cpu_moe"] = env_hybrid[
                                "llama_n_cpu_moe"
                            ]
                    elif k in ("llama_mtp_model", "llama_lora"):
                        disabled_key = (
                            "llama_mtp_disabled"
                            if k == "llama_mtp_model"
                            else "llama_lora_disabled"
                        )
                        explicit = bool(hybrid_overrides and k in hybrid_overrides)
                        if (
                            not explicit
                            and not config_kwargs.get(disabled_key)
                            and not config_kwargs.get(k)
                            and env_hybrid.get(k)
                        ):
                            config_kwargs[k] = env_hybrid[k]
                    elif not config_kwargs.get(k) and env_hybrid.get(k):
                        config_kwargs[k] = env_hybrid[k]

            if (
                applied_overrides.get("engine") == "auto"
                and prev_engine != "auto"
                and policy.get("requested_engine") != "auto"
                and not config_kwargs.get("difficulty_calibration_path")
            ):
                from dich_truyen_agent.orchestrator.calibration import (
                    resolve_calibration_from_env,
                )

                cal_p, cal_d = resolve_calibration_from_env(
                    resume=False, env_file=find_project_root(workspace_root) / ".env"
                )
                if cal_p:
                    config_kwargs["difficulty_calibration_path"] = cal_p
                if cal_d:
                    config_kwargs["difficulty_calibration_digest"] = cal_d

            try:
                if (
                    policy.get("hybrid_quality_profile") == "easy"
                    or policy.get("requested_engine") == "auto"
                    or applied_overrides.get("engine") == "auto"
                    or applied_overrides.get("hybrid_quality_profile") == "easy"
                ):
                    from dich_truyen_agent.orchestrator.models import (
                        resolve_easy_policy,
                    )

                    easy_res = resolve_easy_policy(
                        policy, applied_overrides, resume=True
                    )
                    config_kwargs.update(
                        {
                            "engine": easy_res["requested_engine"],
                            "requested_engine": easy_res["requested_engine"],
                            "effective_engine": easy_res["effective_engine"],
                            "hybrid_quality_profile": easy_res[
                                "hybrid_quality_profile"
                            ],
                            "hybrid_quality_revision": easy_res[
                                "hybrid_quality_revision"
                            ],
                            "qa_mode": easy_res["qa_mode"],
                            "qa_mode_explicit": easy_res["qa_mode_explicit"],
                            "qa_repair": easy_res["qa_repair"],
                            "qa_repair_explicit": easy_res["qa_repair_explicit"],
                            "policy_digest": easy_res["policy_digest"],
                        }
                    )
                else:
                    config_kwargs.update(
                        resolve_quality_policy(policy, applied_overrides)
                    )
                config = OrchestratorConfig(**config_kwargs)
                if config.engine in ("hybrid", "auto"):
                    validate_loopback_url(config.llama_url)
            except Exception as e:
                conn.close()
                return RunOutcome(
                    status="blocked",
                    run_id=run_id,
                    selected_span=tuple(
                        summary.get("selected_span", ["auto", "export"])
                    ),
                    current_phase="resume",
                    error_code="config_validation_error",
                    error_message=str(e),
                    exit_code=3,
                )

            effective_policy = RunPolicy.from_config(config).model_dump()
            summary["run_policy"] = effective_policy
            if config.engine == "agy" and "hybrid_quality_profile" in applied_overrides:
                print(
                    "Hybrid quality profile saved, inactive while engine is agy.",
                    file=sys.stderr,
                )
            if applied_overrides:
                pending = get_next_pending_translation(workspace_root)
                chapter_id = None
                if (
                    pending.status is OperationStatus.OK
                    and pending.progress
                    and pending.progress.completed < pending.progress.total
                ):
                    chapter_id = json.loads(pending.reason)["chapter_id"]
                hs = summary.get("hybrid_summary")
                if not isinstance(hs, dict):
                    hs = {}
                    summary["hybrid_summary"] = hs
                hs["engine"] = config.engine
                switches = hs.setdefault("engine_switches", [])
                switches.append(
                    {
                        "timestamp": datetime.now(UTC).isoformat(),
                        "from_engine": prev_engine,
                        "to_engine": config.engine,
                        "completed_chapters": _count_completed_translations(
                            workspace_root
                        ),
                        "overrides": applied_overrides,
                        "reason": "explicit_resume_override",
                        "effective_chapter_id": chapter_id,
                        "old": quality_snapshot(policy),
                        "new": quality_snapshot(effective_policy),
                    }
                )
            atomic_write_text(summary_file, json.dumps(summary, indent=2))

            tracer: ActivityTracer | None = None
            try:
                loaded_summary = RunSummary.model_validate(summary)
                tracer = ActivityTracer(run_dir, loaded_summary)
                if pending_wait_event is not None:
                    tracer.record_quota_wait(pending_wait_event)
            except Exception:
                tracer = None

            journal = AttemptJournal(run_dir / "attempts.json")
            graph_runner = GraphRunner(
                ops=self.ops,
                runner=self.runner,
                config=config,
                checkpointer=saver,
                journal=journal,
                tracer=tracer,
                quota_guard=self.quota_guard,
                hybrid_observer=self.hybrid_observer,
                hybrid_factory=self._effective_hybrid_factory(
                    workspace_root, run_dir, ext_lock
                ),
            )

            thread_config = {"configurable": {"thread_id": run_id}}
            state_snapshot = graph_runner.graph.get_state(thread_config)
            is_paused = bool(
                state_snapshot.tasks and any(t.interrupts for t in state_snapshot.tasks)
            )

            if is_paused:
                if decision is None:
                    # Missing decision is reported as still paused without graph advancement
                    conn.close()
                    interrupt_val = state_snapshot.tasks[0].interrupts[0].value
                    pending_app = (
                        interrupt_val.get("type")
                        if isinstance(interrupt_val, dict)
                        else "approval"
                    )
                    rep_path = (
                        interrupt_val.get("report_path")
                        if isinstance(interrupt_val, dict)
                        else None
                    )
                    rep_hash = (
                        interrupt_val.get("report_hash")
                        if isinstance(interrupt_val, dict)
                        else None
                    )
                    return RunOutcome(
                        status="paused",
                        run_id=run_id,
                        selected_span=(config.start_at, config.stop_after),
                        current_phase=state_snapshot.values.get(
                            "phase", "crawl_decision"
                        ),
                        pending_approval=pending_app,
                        approval_report_path=rep_path,
                        approval_report_hash=rep_hash,
                        exit_code=2,
                        next_command=f"orchestrate --workspace {workspace_root} --resume --decision approve",
                        error_message="Run is paused awaiting approval decision. Supply --decision approve or --decision reject.",
                    )
                bool_decision = (
                    True if decision in (True, "approve", "approved") else False
                )
                try:
                    outcome = graph_runner.run(resume_decision=bool_decision)
                finally:
                    conn.close()
            else:
                if decision is not None:
                    conn.close()
                    return RunOutcome(
                        status="blocked",
                        run_id=run_id,
                        selected_span=(config.start_at, config.stop_after),
                        current_phase="resume",
                        error_code="no_pending_approval",
                        error_message="Cannot supply --decision when there is no pending approval.",
                        exit_code=3,
                    )
                try:
                    outcome = graph_runner.run()
                finally:
                    conn.close()

            self._save_manifest(
                workspace_root,
                {
                    "current_run_id": config.run_id,
                    "status": outcome.status,
                    "start_at": config.start_at,
                    "stop_after": config.stop_after,
                    "selected_span": [config.start_at, config.stop_after],
                    "updated_at": datetime.now(UTC).isoformat(),
                },
            )
            return outcome
        finally:
            self._release_locks(ext_lock, legacy_lock)

    def _finalize_quota_pause(
        self,
        workspace_root: Path,
        outcome: RunOutcome,
        *,
        reason: str,
        wait_event: dict[str, Any] | None = None,
    ) -> RunOutcome:
        ext_lock, legacy_lock = self._acquire_locks(workspace_root)
        try:
            run_dir = workspace_root / "reports" / "runs" / outcome.run_id
            summary_file = run_dir / "run_summary.json"
            if summary_file.is_file():
                try:
                    loaded = RunSummary.model_validate_json(
                        summary_file.read_text(encoding="utf-8")
                    )
                    tracer = ActivityTracer(run_dir, loaded)
                    if wait_event is not None:
                        tracer.record_quota_wait(wait_event)
                    tracer.update_status(
                        "paused",
                        error_code="quota_5h_floor",
                        error_message=reason,
                    )
                except Exception:
                    pass
            manifest = self._load_manifest(workspace_root)
            if manifest and manifest.get("current_run_id") == outcome.run_id:
                manifest["status"] = "paused"
                manifest["updated_at"] = datetime.now(UTC).isoformat()
                self._save_manifest(workspace_root, manifest)
        finally:
            self._release_locks(ext_lock, legacy_lock)

        return RunOutcome(
            status="paused",
            run_id=outcome.run_id,
            selected_span=outcome.selected_span,
            current_phase=outcome.current_phase,
            error_code="quota_5h_floor",
            error_message=reason,
            exit_code=2,
            next_command=f"orchestrate --workspace {workspace_root} --resume",
            data=dict(outcome.data or {}),
        )

    def _supervise_quota_wait(
        self, workspace_root: Path, outcome: RunOutcome
    ) -> RunOutcome:
        """Outer-loop 5h quota sleep executed strictly after closing SQLite and WorkspaceLock."""
        wait_cycles = 0
        max_wait_cycles = 2

        while outcome.status == "quota_wait_5h":
            if wait_cycles >= max_wait_cycles:
                return self._finalize_quota_pause(
                    workspace_root,
                    outcome,
                    reason=(
                        f"5h quota remained at or below floor after {max_wait_cycles} "
                        "consecutive wait cycles; resume with --resume"
                    ),
                )

            reset_iso = outcome.data.get("quota_reset_at") if outcome.data else None
            reset_dt = _parse_iso_dt(reset_iso)
            raw_delta = (
                int((reset_dt - datetime.now(UTC)).total_seconds()) + 30
                if reset_dt
                else 300
            )
            wait_seconds = max(30, min(18_600, raw_delta))

            wait_started_at = datetime.now(UTC)
            completed_wait = interruptible_wait(
                wait_seconds,
                cancel_event=self.cancel_event,
                sleep_fn=self.sleep_fn,
            )
            wait_ended_at = datetime.now(UTC)

            wait_event = {
                "cycle": wait_cycles + 1,
                "started_at": wait_started_at.isoformat(),
                "ended_at": wait_ended_at.isoformat(),
                "wait_seconds": wait_seconds,
                "actual_seconds": round(
                    max(0.0, (wait_ended_at - wait_started_at).total_seconds()), 3
                ),
                "reset_at": reset_iso,
                "interrupted": not completed_wait,
                "reason": outcome.error_message,
            }

            if not completed_wait:
                return self._finalize_quota_pause(
                    workspace_root,
                    outcome,
                    reason="5h quota wait interrupted; resume with --resume",
                    wait_event=wait_event,
                )

            prev_completed = _count_completed_translations(workspace_root)
            outcome = self._run_once_resume(
                workspace_root, pending_wait_event=wait_event
            )
            curr_completed = _count_completed_translations(workspace_root)
            if curr_completed > prev_completed:
                wait_cycles = 0
            else:
                wait_cycles += 1

        return outcome

    def prune_terminal_runs(
        self, workspace_root: Path, max_age_days: int = 30
    ) -> list[str]:
        ext_lock, legacy_lock = self._acquire_locks(workspace_root)
        if ext_lock is None:
            return []

        pruned = []
        try:
            runs_dir = workspace_root / "reports" / "runs"
            if not runs_dir.is_dir():
                return []

            now = datetime.now(UTC)
            for item in runs_dir.iterdir():
                if not item.is_dir() or item.name.startswith("."):
                    continue
                summary_file = item / "run_summary.json"
                if not summary_file.is_file():
                    continue

                try:
                    summary = json.loads(summary_file.read_text(encoding="utf-8"))
                except Exception:
                    continue

                status = summary.get("status")
                # Never prune active, paused, or quota-wait runs
                if status in ("running", "paused", "quota_wait_5h"):
                    continue

                # For terminal runs, check age
                ts_str = summary.get("finished_at") or summary.get("started_at")
                if not ts_str:
                    continue

                try:
                    ts = datetime.fromisoformat(ts_str)
                    age_days = (now - ts).total_seconds() / 86400
                except Exception:
                    age_days = 0

                if age_days >= max_age_days:
                    # Prune SQLite database, preserve run_summary.json
                    for db_name in (
                        "checkpoint.sqlite",
                        "checkpoint.sqlite-wal",
                        "checkpoint.sqlite-shm",
                    ):
                        p = item / db_name
                        if p.is_file():
                            p.unlink(missing_ok=True)
                    pruned.append(item.name)
        finally:
            self._release_locks(ext_lock, legacy_lock)

        return pruned
