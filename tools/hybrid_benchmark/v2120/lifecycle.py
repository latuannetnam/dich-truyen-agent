"""Phase-open guards, freeze sealing, and read-only release aggregation."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any

from tools.hybrid_benchmark.v2120.evidence import digest
from tools.hybrid_benchmark.v2120.score import release_decision


def require_open(group: str, locks: dict[str, Any]) -> None:
    """Block premature reads/runs of eval, cross, or sealed continuous sets."""
    if group == "dev":
        return
    if group in ("eval", "cross"):
        if not (locks.get("eval_open") is True and locks.get("freeze_digest")):
            raise PermissionError(
                f"group {group!r} is locked; freeze dev candidate before opening"
            )
        return
    if group == "continuous":
        if not (
            locks.get("continuous_open") is True
            and locks.get("freeze_digest")
            and locks.get("continuous_labels_sealed") is True
        ):
            raise PermissionError(
                "continuous 40-chapter set is sealed until main 45 passes and labels are sealed"
            )
        return
    raise ValueError(f"unknown benchmark group {group!r}")


def freeze(root: Path, *, payload: dict[str, Any] | None = None) -> str:
    """Seal the single winning dev candidate and write root/freeze.json."""
    out_root = Path(root)
    out_root.mkdir(parents=True, exist_ok=True)
    body = {
        "schema_version": 1,
        "frozen_at": datetime.now(UTC).isoformat(),
        **(payload or {}),
    }
    f_digest = digest(body)
    body["freeze_digest"] = f_digest
    (out_root / "freeze.json").write_text(
        json.dumps(body, indent=2, sort_keys=True), encoding="utf-8"
    )
    return f_digest


def release(root: Path) -> dict[str, Any]:
    """Read-only aggregation of persisted group metrics and freeze state."""
    out_root = Path(root)
    freeze_file = out_root / "freeze.json"
    freeze_data = (
        json.loads(freeze_file.read_text(encoding="utf-8"))
        if freeze_file.is_file()
        else None
    )
    metrics_file = out_root / "group_metrics.json"
    group_metrics = (
        json.loads(metrics_file.read_text(encoding="utf-8"))
        if metrics_file.is_file()
        else {}
    )
    decision = release_decision(group_metrics)
    return {
        "frozen": freeze_data is not None,
        "freeze_digest": freeze_data.get("freeze_digest") if freeze_data else None,
        "decision": decision,
        "group_metrics": group_metrics,
    }
