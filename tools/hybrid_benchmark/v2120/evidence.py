"""Immutable receipt digesting and inclusive token accounting for v2.12."""

from __future__ import annotations

from hashlib import sha256
import json
from typing import Any


def digest(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(raw.encode("utf-8")).hexdigest()


def inclusive_tokens(usage: dict[str, Any] | None) -> int | None:
    """Count input + cache_read + output once (never double-count thinking inside output)."""
    if not isinstance(usage, dict):
        return None
    total = 0
    seen = False
    for key in ("input_tokens", "cache_read_tokens", "output_tokens"):
        val = usage.get(key)
        if val is None:
            continue
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            return None
        total += val
        seen = True
    return total if seen else None


def validate_receipt(receipt: dict[str, Any], locks: dict[str, Any]) -> None:
    """Validate receipt integrity against active freeze locks and usage completeness."""
    if not isinstance(receipt, dict):
        raise ValueError("receipt must be a mapping")
    for req in ("slice_key", "branch", "fingerprint", "artifacts", "usage_unknown"):
        if req not in receipt:
            raise ValueError(f"receipt missing required field {req!r}")
    if receipt.get("usage_unknown"):
        raise ValueError("receipt contains unknown usage and cannot pass verification")
    expected_freeze = locks.get("freeze_digest")
    if expected_freeze and receipt.get("freeze_digest") != expected_freeze:
        raise ValueError("receipt freeze_digest mismatch")
    artifacts = receipt.get("artifacts") or {}
    if not isinstance(artifacts, dict):
        raise ValueError("receipt artifacts must be a mapping")
    expected_rec_digest = receipt.get("receipt_digest")
    if expected_rec_digest:
        body = {k: v for k, v in receipt.items() if k != "receipt_digest"}
        if digest(body) != expected_rec_digest:
            raise ValueError("receipt digest tampered or corrupted")
