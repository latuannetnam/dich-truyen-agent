from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

from dich_truyen_agent.models import OperationResult, OperationStatus
from dich_truyen_agent.orchestrator.process import ProcessResult, run_process
from dich_truyen_agent.orchestrator.runners.agy_stream import AgyStreamSession
from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult
from dich_truyen_agent.paths import find_project_root


def _resolve_project_root(workspace: Path) -> Path:
    """Resolve the enclosing project root containing pyproject.toml, falling back to workspace."""
    ws = Path(workspace).resolve()
    try:
        candidate = find_project_root(ws).resolve()
        if ws == candidate or ws.is_relative_to(candidate):
            return candidate
    except Exception:
        pass
    return ws


def _workspace_permission_paths(project_root: Path, workspace: Path) -> tuple[str, str]:
    """Return POSIX workspace (read_arg, path_prefix) relative to project_root."""
    proj = Path(project_root).resolve()
    ws = Path(workspace).resolve()
    if ws == proj:
        return ".", ""
    if ws.is_relative_to(proj):
        rel = ws.relative_to(proj).as_posix().rstrip("/")
        return f"{rel}/", f"{rel}/"
    abs_posix = ws.as_posix().rstrip("/")
    return f"{abs_posix}/", f"{abs_posix}/"


def build_phase_settings_json(
    phase: str,
    project_root: Path,
    workspace: Path,
    run_id: str | None = None,
) -> str:
    """Build ephemeral per-phase `--settings` JSON locking credits and filesystem permissions."""
    ws_read, ws_prefix = _workspace_permission_paths(project_root, workspace)

    if phase in ("chapter_translation", "translate"):
        staging_allow = (
            f"write_file({ws_prefix}reports/runs/{run_id}/staging/)"
            if run_id
            else f"write_file({ws_prefix}staging/)"
        )
        allow_rules = [f"read_file({ws_read})", staging_allow]
        deny_rules = [
            "command(*)",
            "mcp(*)",
            "read_url(*)",
            "execute_url(*)",
            f"write_file({ws_prefix}translations/)",
            f"write_file({ws_prefix}book.yaml)",
            f"write_file({ws_prefix}chapters.yaml)",
            f"write_file({ws_prefix}state.yaml)",
            f"write_file({ws_prefix}glossary.yaml)",
        ]
    elif phase in ("metadata_translation", "metadata"):
        allow_rules = [
            f"read_file({ws_read})",
            f"write_file({ws_prefix}book.yaml)",
        ]
        deny_rules = [
            "command(*)",
            "mcp(*)",
            "read_url(*)",
            "execute_url(*)",
            f"write_file({ws_prefix}chapters.yaml)",
            f"write_file({ws_prefix}state.yaml)",
        ]
    elif phase == "profile_repair":
        run_dir_allow = (
            f"write_file({ws_prefix}reports/runs/{run_id}/)"
            if run_id
            else f"write_file({ws_prefix}reports/runs/)"
        )
        allow_rules = [
            f"read_file({ws_read})",
            "read_file(templates/crawl_profiles/)",
            "read_url(*)",
            run_dir_allow,
        ]
        deny_rules = [
            "command(*)",
            "mcp(*)",
            "execute_url(*)",
        ]
    else:
        allow_rules = [f"read_file({ws_read})"]
        deny_rules = [
            "command(*)",
            "mcp(*)",
            "read_url(*)",
            "execute_url(*)",
        ]

    payload = {
        "useG1Credits": False,
        "agentMode": "accept-edits",
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "permissions": {
            "allow": allow_rules,
            "deny": deny_rules,
        },
    }
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


class AgyRunner:
    """Antigravity CLI harness runner adapter."""

    def __init__(
        self,
        *,
        executable: str = "agy",
        allow_permission_bypass: bool = False,
        available_models: list[str] | None = None,
        process_runner: Callable[..., ProcessResult] | None = None,
    ) -> None:
        if executable == "agy" and shutil.which("agy") is None:
            candidates = [
                Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe",
                Path.home() / ".gemini" / "bin" / "agy.exe",
            ]
            for cand in candidates:
                if cand.is_file():
                    executable = str(cand)
                    break
        self.executable = executable
        self.allow_permission_bypass = allow_permission_bypass
        self._available_models = available_models
        self._cached_available_models: list[str] | None = None
        self.process_runner = process_runner or run_process

    def build_command(
        self,
        agent_name: str | None,
        prompt: str | None = None,
        model: str | None = None,
        timeout_seconds: int = 1800,
        *,
        allow_permission_bypass: bool = False,
        settings_json: str | None = None,
        stream_json: bool = False,
    ) -> list[str]:
        """Build command vector without a shell, preserving model, agent, and hardened flags."""
        cmd = [self.executable]
        if agent_name:
            cmd.extend(["--agent", agent_name])
        if model:
            cmd.extend(["--model", model])
        cmd.extend(["--mode", "accept-edits", "--disable-slash-commands"])
        if settings_json:
            cmd.extend(["--settings", settings_json])
        if allow_permission_bypass or self.allow_permission_bypass:
            cmd.append("--dangerously-skip-permissions")
        if stream_json:
            cmd.extend(
                ["--input-format", "stream-json", "--output-format", "stream-json"]
            )
        else:
            cmd.extend(["--print", prompt or "", "--output-format", "json"])
        return cmd

    def get_available_models(self) -> list[str]:
        """Query target agy installation for available model slugs."""
        if self._available_models is not None:
            return list(self._available_models)
        if self._cached_available_models is not None:
            return list(self._cached_available_models)

        try:
            res = subprocess.run(
                [self.executable, "models"],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0:
                raw_lines = [
                    line.strip() for line in res.stdout.splitlines() if line.strip()
                ]
                models = []
                for line in raw_lines:
                    if (
                        line.startswith("-")
                        or line.lower().startswith("model")
                        or line.lower().startswith("fetching")
                    ):
                        continue
                    slug = line.split()[0]
                    if slug:
                        models.append(slug)
                self._cached_available_models = models
                return list(models)
        except Exception:
            pass
        return []

    def validate_model(self, model: str | None) -> OperationResult:
        """Validate an explicitly requested model slug against available models."""
        if model is None:
            return OperationResult(
                status=OperationStatus.OK,
                reason="no model specified; using CLI default",
            )

        available = self.get_available_models()
        if available and model not in available:
            return OperationResult(
                status=OperationStatus.BLOCKED,
                reason=f"requested model '{model}' is not available in agy models",
                data={"available_models": available, "requested_model": model},
            )

        return OperationResult(
            status=OperationStatus.OK,
            reason=f"model '{model}' is available",
            data={"model": model},
        )

    def open_translation_session(
        self,
        *,
        workspace: Path,
        model: str | None = None,
        run_id: str | None = None,
        settings_json: str | None = None,
        timeout_seconds: int = 1800,
        log_dir: Path | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        proc_factory: Callable[..., Any] | None = None,
    ) -> AgyStreamSession:
        """Launch a warm stream-json worker session pinned to the project root."""
        workspace_path = Path(workspace).resolve()
        project_root = _resolve_project_root(workspace_path)
        effective_settings = settings_json or build_phase_settings_json(
            phase="chapter_translation",
            project_root=project_root,
            workspace=workspace_path,
            run_id=run_id,
        )
        argv = self.build_command(
            agent_name=None,
            prompt=None,
            model=model,
            timeout_seconds=timeout_seconds,
            settings_json=effective_settings,
            stream_json=True,
        )
        session_log_dir = log_dir or (workspace_path / "reports" / "harness")
        return AgyStreamSession(
            argv=argv,
            cwd=project_root,
            log_dir=session_log_dir,
            model=model,
            default_timeout_seconds=float(timeout_seconds),
            on_event=on_event,
            proc_factory=proc_factory,
        )

    def run_phase(
        self,
        *,
        phase: str,
        workspace: Path,
        prompt: str,
        model: str | None = None,
        timeout_seconds: int = 1800,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        run_id: str | None = None,
        settings_json: str | None = None,
    ) -> HarnessRunResult:
        """Execute a phase prompt using supervised agy subprocess."""
        workspace = Path(workspace).resolve()
        now = datetime.now(UTC)

        # 1. Model preflight check
        if model is not None:
            validation = self.validate_model(model)
            if validation.status is OperationStatus.BLOCKED:
                log_dir = workspace / "reports" / "harness"
                log_dir.mkdir(parents=True, exist_ok=True)
                stdout_path = log_dir / f"{phase}_preflight_stdout.log"
                stderr_path = log_dir / f"{phase}_preflight_stderr.log"
                stderr_path.write_text(
                    f"Preflight error: {validation.reason}\n", encoding="utf-8"
                )
                stdout_path.write_text("", encoding="utf-8")
                return HarnessRunResult(
                    exit_code=1,
                    timed_out=False,
                    cancelled=False,
                    started_at=now,
                    ended_at=now,
                    stdout_path=stdout_path,
                    stderr_path=stderr_path,
                    failure_detail=validation.reason,
                    argv=[],
                    data={"preflight_failed": True, "reason": validation.reason},
                )

        # 2. Select agent persona based on phase
        agent_name: str | None = None
        if phase in ("translate", "chapter_translation"):
            agent_name = "ag_translator"
        elif phase in ("metadata", "metadata_translation"):
            agent_name = "ag_metadata_translator"

        # 3. Resolve project root and build hardened command vector
        project_root = _resolve_project_root(workspace)
        effective_settings = settings_json or build_phase_settings_json(
            phase=phase,
            project_root=project_root,
            workspace=workspace,
            run_id=run_id,
        )
        argv = self.build_command(
            agent_name=agent_name,
            prompt=prompt,
            model=model,
            timeout_seconds=timeout_seconds,
            settings_json=effective_settings,
        )

        # 4. Prepare log files
        timestamp_str = now.strftime("%Y%m%d_%H%M%S")
        log_dir = workspace / "reports" / "harness"
        log_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = log_dir / f"{phase}_{timestamp_str}_stdout.log"
        stderr_path = log_dir / f"{phase}_{timestamp_str}_stderr.log"

        # 5. Supervise process
        proc_result = self.process_runner(
            argv,
            cwd=project_root,
            timeout_seconds=timeout_seconds,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            on_event=on_event,
        )

        # 6. Extract CLI metadata from stdout if available
        parsed_data: dict[str, Any] = {}
        if stdout_path.is_file():
            try:
                content = stdout_path.read_text(encoding="utf-8").strip()
                if content.startswith("{") and content.endswith("}"):
                    parsed_data = json.loads(content)
            except Exception:
                pass

        return HarnessRunResult(
            exit_code=proc_result.exit_code,
            timed_out=proc_result.timed_out,
            cancelled=proc_result.cancelled,
            started_at=proc_result.started_at,
            ended_at=proc_result.finished_at,
            stdout_path=proc_result.stdout_path,
            stderr_path=proc_result.stderr_path,
            failure_detail=proc_result.failure_detail,
            argv=argv,
            data=parsed_data,
        )
