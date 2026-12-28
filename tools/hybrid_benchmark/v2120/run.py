"""Receipt-producing slice runner enforcing locks, router ordering, and late QA cost."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tools.hybrid_benchmark.v2120.evidence import (
    digest,
    inclusive_tokens,
    validate_receipt,
)
from tools.hybrid_benchmark.v2120.lifecycle import require_open


def run_slice(
    spec: dict[str, Any],
    branch: str,
    policy: dict[str, Any],
    root: Path,
    *,
    locks: dict[str, Any] | None = None,
    executor: Any = None,
) -> dict[str, Any]:
    """Execute one benchmark slice with lock enforcement and sealed operational receipt."""
    active_locks = dict(locks or {})
    require_open(str(spec["group"]), active_locks)

    out_dir = Path(root) / str(spec["group"]) / str(spec["key"]) / branch
    receipt_path = out_dir / "receipt.json"
    fp = digest({"spec": spec, "branch": branch, "policy": policy})

    # Refuse to overwrite an existing completed receipt (no reruns after labels exposed).
    if receipt_path.is_file():
        existing = json.loads(receipt_path.read_text(encoding="utf-8"))
        if existing.get("fingerprint") != fp:
            raise ValueError(
                f"existing receipt fingerprint mismatch for {spec['key']}/{branch}"
            )
        if existing.get("complete") is True:
            validate_receipt(existing, active_locks)
            return existing

    if not callable(executor):
        raise RuntimeError(
            "run_slice requires an explicit executor (GPU runs require separate confirmation)"
        )

    raw_run = executor(spec, branch, policy, out_dir)
    main_usage = raw_run.get("usage")
    late_qa_usage = raw_run.get("late_qa_usage") or {}
    main_tok = inclusive_tokens(main_usage)
    late_tok = inclusive_tokens(late_qa_usage) if late_qa_usage else 0
    usage_unknown = main_tok is None or (bool(late_qa_usage) and late_tok is None)
    total_tokens = (main_tok or 0) + (late_tok or 0) if not usage_unknown else None

    active_seconds = float(raw_run.get("active_seconds", 0.0)) + float(
        raw_run.get("late_qa_seconds", 0.0)
    )
    wait_seconds = float(raw_run.get("wait_seconds", 0.0))

    receipt: dict[str, Any] = {
        "slice_key": spec["key"],
        "book": spec["book"],
        "group": spec["group"],
        "branch": branch,
        "fingerprint": fp,
        "freeze_digest": active_locks.get("freeze_digest"),
        "router_choice": raw_run.get("router_choice"),
        "artifacts": raw_run.get("artifacts") or {},
        "total_tokens": total_tokens,
        "late_qa_tokens": late_tok if not usage_unknown else None,
        "usage_unknown": usage_unknown,
        "active_seconds": active_seconds,
        "wait_seconds": wait_seconds,
        "complete": bool(raw_run.get("complete", True)),
    }
    receipt["receipt_digest"] = digest(receipt)

    out_dir.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(
        json.dumps(receipt, indent=2, sort_keys=True), encoding="utf-8"
    )
    return receipt
