"""Isolated native agy reviewer gateway with strict JSON and quota guarding.

Every cloud call routes through ``request_review``, enforcing:
- Separate roles (``source``, ``probe``, ``glossary``, ``adjudicate``, ``verify``,
  ``monitor``, ``confirm``, ``dependency``) with no shared chat history.
- Escalation model pinning and ``use_g1_credits=False``.
- Quota guard preflight before every call (5h wait / no-wait / weekly pause).
  Quota pauses NEVER produce a ``result`` key and cannot be mistaken for grades.
- Strict JSON decoding (rejecting duplicate keys, wrong IDs, wrong hashes).
- Idempotent caching inside ``RoutingStore`` and unknown usage tracking.
"""

from __future__ import annotations

from hashlib import sha256
import json
import time
from typing import Any
from uuid import uuid4

from dich_truyen_agent.orchestrator.routing_store import RoutingStore

DEFAULT_REVIEW_MODEL = "gemini-4-neon-medium"
VALID_ROLES: frozenset[str] = frozenset(
    {
        "source",
        "probe",
        "glossary",
        "adjudicate",
        "verify",
        "monitor",
        "confirm",
        "dependency",
    }
)
MAX_MALFORMED_RETRIES = 1


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"duplicate JSON key: {k!r}")
        obj[k] = v
    return obj


def _extract_json_text(raw: str) -> str:
    stripped = (raw or "").strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    return stripped


def _parse_and_validate_review(
    raw_text: str, role: str, payload: dict[str, Any]
) -> dict[str, Any]:
    cleaned = _extract_json_text(raw_text)
    data = json.loads(cleaned, object_pairs_hook=_unique_object)
    if not isinstance(data, dict):
        raise ValueError("review response must be a JSON object")

    if "role" in data and data["role"] != role:
        raise ValueError(f"role mismatch: expected {role!r}, got {data['role']!r}")
    if "chapter_id" in payload and payload["chapter_id"] is not None:
        if "chapter_id" in data and data["chapter_id"] != payload["chapter_id"]:
            raise ValueError("chapter_id mismatch in review response")
    if "candidate_hash" in payload and payload["candidate_hash"] is not None:
        if (
            "candidate_hash" in data
            and data["candidate_hash"] != payload["candidate_hash"]
        ):
            raise ValueError("candidate_hash mismatch in review response")
    expected_ids = payload.get("sample_ids") or payload.get("checked_ids")
    if expected_ids is not None:
        got_ids = data.get("sample_ids")
        if got_ids is None:
            got_ids = data.get("checked_ids")
        if got_ids is not None and list(got_ids) != list(expected_ids):
            if set(got_ids) != set(expected_ids):
                raise ValueError("ID coverage mismatch in review response")
    return data


def _metadata_only_inputs(role: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Strip any in-memory prose fields before persisting reservation metadata."""
    payload_hash = sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode(
            "utf-8"
        )
    ).hexdigest()
    meta: dict[str, Any] = {
        "role": role,
        "payload_hash": payload_hash,
    }
    for key in (
        "scope_digest",
        "epoch",
        "chapter_id",
        "phase",
        "attempt",
        "candidate_hash",
        "source_hash",
        "input_hash",
        "sample_ids",
    ):
        if key in payload and payload[key] is not None:
            meta[key] = payload[key]
    return meta


def _check_quota(
    guard: Any, model: str, *, auto_wait_5h: bool
) -> dict[str, Any] | None:
    if guard is None:
        return None
    if hasattr(guard, "check"):
        decision = guard.check(model)
    elif hasattr(guard, "probe") and hasattr(guard, "evaluate"):
        snapshot = guard.probe()
        decision = guard.evaluate(snapshot, model=model)
    elif hasattr(guard, "evaluate"):
        decision = guard.evaluate(model)
    else:
        return None

    action = getattr(decision, "action", None)
    if action is None and isinstance(decision, dict):
        action = decision.get("action")
    if not action or action == "proceed":
        return None
    reason = getattr(decision, "reason", None) or (
        decision.get("reason") if isinstance(decision, dict) else "quota_floor"
    )
    reset_time = getattr(decision, "reset_time", None) or (
        decision.get("reset_time") if isinstance(decision, dict) else None
    )
    if action == "wait_5h" and auto_wait_5h:
        return {
            "status": "quota_wait_5h",
            "reason": str(reason),
            "reset_time": str(reset_time) if reset_time else None,
        }
    return {
        "status": "paused",
        "reason": str(reason),
        "error_code": f"quota_{action}",
        "reset_time": str(reset_time) if reset_time else None,
    }


def _normalize_usage(raw_usage: Any) -> tuple[dict[str, int] | None, bool]:
    if raw_usage is None:
        return None, True
    if not isinstance(raw_usage, dict):
        return None, True
    out: dict[str, int] = {}
    has_any = False
    for key in ("input_tokens", "cache_read_tokens", "output_tokens", "total_tokens"):
        val = raw_usage.get(key)
        if val is None:
            continue
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            return None, True
        out[key] = val
        has_any = True
    if not has_any:
        return None, True
    return out, False


def _invoke_runner(
    runner: Any, role: str, payload: dict[str, Any], *, model: str
) -> Any:
    if hasattr(runner, "run_review"):
        return runner.run_review(role, payload, model=model, use_g1_credits=False)
    if hasattr(runner, "send_turn"):
        return runner.send_turn(
            prompt=json.dumps(
                {"role": role, "payload": payload}, ensure_ascii=False, sort_keys=True
            ),
            model=model,
            use_g1_credits=False,
        )
    if callable(runner):
        return runner(role, payload, model=model, use_g1_credits=False)
    raise TypeError("runner must implement run_review, send_turn, or be callable")


def request_review(
    store: RoutingStore,
    key: str,
    role: str,
    payload: dict[str, Any],
    *,
    runner: object,
    guard: object,
    model: str = DEFAULT_REVIEW_MODEL,
    auto_wait_5h: bool = True,
    tracer: object | None = None,
) -> dict[str, Any]:
    """Execute one isolated, quota-guarded native agy review request."""
    if role not in VALID_ROLES:
        raise ValueError(
            f"invalid review role {role!r}; expected one of {sorted(VALID_ROLES)}"
        )

    meta_inputs = _metadata_only_inputs(role, payload)
    op = store.reserve(key, meta_inputs)

    # Cached valid verdict: never call the runner again.
    if op["status"] in ("result", "committed") and op["result"] is not None:
        return {
            "status": "ok",
            "result": op["result"],
            "usage": op["usage"],
            "usage_unknown": op["usage_unknown"],
            "invocation_id": op["result"].get("invocation_id"),
            "cached": True,
        }

    # Preflight quota check BEFORE invoking runner (even when local mining is used).
    quota_block = _check_quota(guard, model, auto_wait_5h=auto_wait_5h)
    if quota_block is not None:
        if tracer is not None and hasattr(tracer, "record_routing_event"):
            tracer.record_routing_event(
                {
                    "phase": "quality_agent",
                    "role": role,
                    "status": quota_block["status"],
                    "reason": quota_block["reason"],
                }
            )
        return quota_block

    last_error: str | None = None
    last_usage: dict[str, int] | None = None
    last_usage_unknown = False
    invocation_id: str | None = None

    for attempt in range(MAX_MALFORMED_RETRIES + 1):
        started = time.monotonic()
        try:
            response = _invoke_runner(runner, role, payload, model=model)
        except Exception as err:
            last_error = f"runner_error: {err}"
            last_usage = None
            last_usage_unknown = True
            elapsed = time.monotonic() - started
            inv_id = str(uuid4())
            if tracer is not None and hasattr(tracer, "record_review_usage"):
                tracer.record_review_usage(
                    invocation_id=inv_id,
                    role=role,
                    model=model,
                    status="error",
                    usage=None,
                    usage_unknown=True,
                    elapsed_seconds=elapsed,
                )
            return {
                "status": "error",
                "error_code": "review_runner_error",
                "reason": last_error,
                "usage": None,
                "usage_unknown": True,
                "invocation_id": inv_id,
            }

        elapsed = float(
            getattr(response, "elapsed_seconds", None)
            if getattr(response, "elapsed_seconds", None) is not None
            else (time.monotonic() - started)
        )
        invocation_id = str(getattr(response, "invocation_id", None) or uuid4())
        raw_usage = getattr(response, "usage", None)
        usage, usage_unknown = _normalize_usage(raw_usage)
        last_usage = usage
        last_usage_unknown = usage_unknown

        raw_text = (
            response.text
            if hasattr(response, "text")
            else (
                response.get("text", "")
                if isinstance(response, dict)
                else str(response)
            )
        )
        try:
            parsed = _parse_and_validate_review(raw_text, role, payload)
        except (ValueError, TypeError, json.JSONDecodeError) as err:
            last_error = f"malformed_review_json: {err}"
            if tracer is not None and hasattr(tracer, "record_review_usage"):
                tracer.record_review_usage(
                    invocation_id=invocation_id,
                    role=role,
                    model=model,
                    status="malformed",
                    usage=usage,
                    usage_unknown=usage_unknown,
                    elapsed_seconds=elapsed,
                )
            if attempt < MAX_MALFORMED_RETRIES:
                continue
            return {
                "status": "blocked",
                "error_code": "malformed_review_json",
                "reason": last_error,
                "usage": usage,
                "usage_unknown": usage_unknown,
                "invocation_id": invocation_id,
            }

        # Persist result without any raw prose keys.
        safe_result = {
            k: v
            for k, v in parsed.items()
            if k
            not in {
                "raw",
                "raw_text",
                "text",
                "body",
                "content",
                "translation",
                "vi",
                "prompt",
                "messages",
                "proposed_text",
            }
        }
        safe_result["invocation_id"] = invocation_id
        store.finish(key, safe_result, usage=usage, usage_unknown=usage_unknown)
        if tracer is not None and hasattr(tracer, "record_review_usage"):
            tracer.record_review_usage(
                invocation_id=invocation_id,
                role=role,
                model=model,
                status="ok",
                usage=usage,
                usage_unknown=usage_unknown,
                elapsed_seconds=elapsed,
            )
        return {
            "status": "ok",
            "result": safe_result,
            "usage": usage,
            "usage_unknown": usage_unknown,
            "invocation_id": invocation_id,
            "cached": False,
        }

    return {
        "status": "blocked",
        "error_code": "malformed_review_json",
        "reason": last_error or "malformed",
        "usage": last_usage,
        "usage_unknown": last_usage_unknown,
        "invocation_id": invocation_id,
    }
