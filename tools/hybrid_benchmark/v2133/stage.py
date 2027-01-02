"""Benchmark wrapper re-exporting production staging padding recovery."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dich_truyen_agent.orchestrator.staging_recovery import (
    StageAttempt,
    StageEvidence,
    StageFile,
    StagingRecoveryError,
    StagingRecoveryHook,
    _SUFFIXES,
    create_verified,
    match,
)

__all__ = [
    "StageAttempt",
    "StageEvidence",
    "StageFile",
    "StagingRecoveryError",
    "StagingRecoveryHook",
    "_SUFFIXES",
    "create_verified",
    "evaluate_clone_case26_eligibility",
    "match",
]


def evaluate_clone_case26_eligibility(
    workspace_root: Path,
    *,
    run_id: str,
    chapter_id: int = 26,
    attempt: int = 2,
) -> dict[str, Any]:
    """Check whether a historical clone retains pre-attempt event evidence."""
    root = Path(workspace_root).absolute()
    staging_dir = root / "reports" / "runs" / run_id / "staging"
    shadow_log = (
        root / "reports" / "runs" / run_id / "staging-recovery" / "shadow.jsonl"
    )
    has_shadow = False
    if shadow_log.is_file():
        for line in shadow_log.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (
                isinstance(row, dict)
                and row.get("chapter_id") == chapter_id
                and row.get("attempt") == attempt
                and row.get("eligible") is True
            ):
                has_shadow = True
                break
    candidates = (
        sorted(
            p.name
            for p in staging_dir.iterdir()
            if p.is_file()
            and any(match(p.name, chapter_id, attempt, suf) for suf in _SUFFIXES)
        )
        if staging_dir.is_dir()
        else []
    )
    if not has_shadow:
        return {
            "eligible": False,
            "reason": "missing_pre_attempt_event_evidence",
            "research_only": True,
            "candidates": candidates,
        }
    return {
        "eligible": True,
        "reason": "observed_shadow_evidence",
        "research_only": True,
        "candidates": candidates,
    }
