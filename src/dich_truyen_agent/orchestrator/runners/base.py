from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field


class HarnessRunResult(BaseModel):
    """Execution facts reported by a harness runner. Does not claim domain success."""

    exit_code: int | None = None
    timed_out: bool = False
    cancelled: bool = False
    started_at: datetime
    ended_at: datetime
    stdout_path: Path
    stderr_path: Path
    failure_detail: str | None = None
    argv: list[str] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)

    @property
    def finished_at(self) -> datetime:
        return self.ended_at


class HarnessRunner(Protocol):
    """Protocol for harness agent runners."""

    def run_phase(
        self,
        *,
        phase: str,
        workspace: Path,
        prompt: str,
        model: str | None = None,
        timeout_seconds: int = 1800,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> HarnessRunResult: ...


def resolve_model_for_phase(
    phase: str,
    *,
    global_model: str | None,
    translation_model: str | None,
    escalation_model: str | None = None,
    fallback_model: str | None = None,
    chapter_id: int | None = None,
    attempt: int = 1,
    seed_chapters: int = 3,
    force_fallback: bool = False,
    prefer_global_on_final_retry: bool = False,
) -> str | None:
    """Resolve the effective model slug for a given orchestrator phase."""
    if phase == "profile_repair":
        return global_model
    if phase in ("metadata", "metadata_translation"):
        if escalation_model is not None:
            return escalation_model
        return global_model if global_model is not None else translation_model
    if phase in ("translate", "chapter_translation"):
        if force_fallback and fallback_model is not None:
            return fallback_model
        if attempt >= 3:
            if prefer_global_on_final_retry and global_model is not None:
                return global_model
            if fallback_model is not None:
                return fallback_model
        is_retry = attempt >= 2
        is_seed = (
            chapter_id is not None and seed_chapters > 0 and chapter_id <= seed_chapters
        )
        if (is_retry or is_seed) and escalation_model is not None:
            return escalation_model
        return translation_model if translation_model is not None else global_model
    return global_model
