from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import threading
from typing import Any

from dich_truyen_agent.orchestrator.models import RunSummary
from dich_truyen_agent.orchestrator.process import scrub_sensitive_text
from dich_truyen_agent.storage import atomic_write_text


_USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "thinking_tokens",
    "cache_read_tokens",
    "total_tokens",
)


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_sensitive_text(value)
    if isinstance(value, dict):
        return {k: _sanitize_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_value(item) for item in value]
    return value


class ActivityTracer:
    """Manages the run directory, bounded log allocation, and atomic run_summary.json updates."""

    def __init__(self, run_dir: Path | str, summary: RunSummary) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.summary = summary
        self.logs_dir = self.run_dir / "logs"
        self.summary_file = self.run_dir / "run_summary.json"
        self._lock = threading.Lock()

        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.write_summary()

    def get_invocation_log_paths(self, prefix: str) -> tuple[Path, Path]:
        """Allocate distinct stdout and stderr log paths for a harness invocation."""
        timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        stdout_path = self.logs_dir / f"{prefix}_{timestamp}_stdout.log"
        stderr_path = self.logs_dir / f"{prefix}_{timestamp}_stderr.log"
        return stdout_path, stderr_path

    def record_invocation(self, invocation_data: dict[str, Any]) -> None:
        """Record a single harness or deterministic subprocess invocation and accumulate token usage."""
        with self._lock:
            sanitized = _sanitize_value(invocation_data)
            self.summary.invocations.append(sanitized)

            usage = sanitized.get("usage")
            if isinstance(usage, dict):
                for key in _USAGE_KEYS:
                    delta = int(usage.get(key, 0) or 0)
                    self.summary.total_usage[key] = (
                        self.summary.total_usage.get(key, 0) + delta
                    )
                inp = self.summary.total_usage.get("input_tokens", 0)
                cr = self.summary.total_usage.get("cache_read_tokens", 0)
                self.summary.cache_hit_ratio = round(cr / max(1, inp + cr), 4)

            self._write_summary_locked()

    def record_quota_snapshot(self, snapshot: dict[str, Any] | Any) -> None:
        """Record a 0-token Ultra /usage probe snapshot."""
        payload = (
            snapshot.model_dump(mode="json")
            if hasattr(snapshot, "model_dump")
            else dict(snapshot)
        )
        with self._lock:
            self.summary.quota_snapshots.append(_sanitize_value(payload))
            self._write_summary_locked()

    def record_quota_wait(self, wait_event: dict[str, Any]) -> None:
        """Record an outer-loop 5h quota reset wait cycle."""
        with self._lock:
            self.summary.quota_wait_events.append(_sanitize_value(dict(wait_event)))
            self._write_summary_locked()

    def update_status(
        self,
        status: str,
        *,
        current_phase: str | None = None,
        completed_chapters: int | None = None,
        total_chapters: int | None = None,
        pending_approval: str | None = None,
        approval_report_path: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        effective_model: str | None = None,
        clear_transient: bool = False,
    ) -> None:
        """Update summary status and metadata, atomically persisting the changes."""
        with self._lock:
            self.summary.status = status
            if clear_transient:
                self.summary.pending_approval = None
                self.summary.error_code = None
                self.summary.error_message = None
                self.summary.finished_at = None
            if current_phase is not None:
                self.summary.current_phase = current_phase
            if completed_chapters is not None:
                self.summary.completed_chapters = completed_chapters
            if total_chapters is not None:
                self.summary.total_chapters = total_chapters
            if pending_approval is not None:
                self.summary.pending_approval = pending_approval
            if approval_report_path is not None:
                self.summary.approval_report_path = approval_report_path
            if error_code is not None:
                self.summary.error_code = error_code
            if error_message is not None:
                self.summary.error_message = scrub_sensitive_text(error_message)
            if effective_model is not None:
                self.summary.effective_model = effective_model

            if status in {"completed", "error", "superseded"}:
                self.summary.finished_at = datetime.now(UTC)

            self._write_summary_locked()

    def add_report_path(self, path: str) -> None:
        with self._lock:
            if path not in self.summary.report_paths:
                self.summary.report_paths.append(path)
                self._write_summary_locked()

    def update_scope(
        self,
        *,
        source_scope_digest: str | None = None,
        scope_summary: str | None = None,
    ) -> None:
        with self._lock:
            if source_scope_digest is not None:
                self.summary.source_scope_digest = source_scope_digest
            if scope_summary is not None:
                self.summary.scope_summary = scope_summary
            self._write_summary_locked()

    def write_summary(self) -> Path:
        with self._lock:
            self._write_summary_locked()
            return self.summary_file

    def _write_summary_locked(self) -> None:
        raw_json = self.summary.model_dump_json(indent=2)
        atomic_write_text(self.summary_file, raw_json)
