from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
import re
import json
import math
import threading
from typing import Any
from uuid import UUID, uuid4

from dich_truyen_agent.orchestrator.models import RunSummary
from dich_truyen_agent.orchestrator.process import scrub_sensitive_text
from dich_truyen_agent.orchestrator.quota import is_recitation_or_copyright_block
from dich_truyen_agent.storage import atomic_write_text


_USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "thinking_tokens",
    "cache_read_tokens",
    "total_tokens",
)
_WHITESPACE_RE = re.compile(r"\s+")
_TRAILING_PROSE_SNIPPET_RE = re.compile(r"(?:\s*:\s*|\s+)?\.\.\..*\.\.\.\s*$")
_FAILED_INVOCATION_STATUSES = frozenset(
    {"verify_failed", "promote_failed", "failed", "quota_exhausted"}
)
_TIMEOUT_REASON_RE = re.compile(
    r"(\btimeout\b|\btimed\s+out\b|\btimed_out\b(?!\s*=\s*false))",
    re.IGNORECASE,
)
_QUOTA_REASON_RE = re.compile(
    r"(quota|rate[\s_]*limit|resource_exhausted|(?<!line\s)\b429\b|usage[\s_]*limit|\bcredits?\b)",
    re.IGNORECASE,
)


def format_bounded_failure_reason(
    reason: str | None, *, max_chars: int = 240
) -> str | None:
    """Collapse whitespace, scrub secrets, strip trailing prose excerpts, and bound length."""
    if reason is None:
        return None
    cleaned = scrub_sensitive_text(reason)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    cleaned = _TRAILING_PROSE_SNIPPET_RE.sub("", cleaned).strip()
    if not cleaned:
        return None
    if max_chars <= 0:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]
    return f"{cleaned[: max_chars - 3].rstrip()}..."


def classify_failure_bucket(status: str, reason: str | None) -> str:
    """Classify a chapter_translation repair or failure reason into a canonical bucket."""
    if status == "quota_exhausted":
        return "quota"
    text = (reason or "").strip()
    if not text:
        return "other"
    lowered = text.lower()

    if (
        "cjk_residue" in lowered
        or "cjk residue" in lowered
        or "chinese ideograph" in lowered
        or "hanzi" in lowered
    ):
        return "cjk_residue"
    if (
        "glossary_proposal_conflict" in lowered
        or "glossary_and_alias" in lowered
        or "proposal conflict" in lowered
        or "glossary consistency blocked: proposal" in lowered
        or (
            "proposal" in lowered and ("glossary" in lowered or "requires '" in lowered)
        )
    ):
        return "glossary_proposal_conflict"
    if (
        "rejected_alias" in lowered
        or "rejected glossary alias" in lowered
        or "rejected alias" in lowered
    ):
        return "rejected_alias"
    if (
        "length_ratio" in lowered
        or "abnormal length ratio" in lowered
        or "length ratio" in lowered
    ):
        return "length_ratio"
    if (
        "bad_header" in lowered
        or "bad header" in lowered
        or "invalid header" in lowered
        or "line 1 must start with" in lowered
        or "line 2 must be blank" in lowered
    ):
        return "bad_header"
    if (
        "missing_staged_txt" in lowered
        or "missing_or_empty" in lowered
        or "staged translation missing" in lowered
        or "staged translation file not found" in lowered
        or "staged translation file is empty" in lowered
        or (
            "staged" in lowered
            and ("missing" in lowered or "not found" in lowered or "empty" in lowered)
        )
    ):
        return "missing_staged_txt"
    if (
        "yaml_syntax" in lowered
        or "yaml syntax" in lowered
        or "yamlerror" in lowered
        or (
            "yaml" in lowered
            and any(k in lowered for k in ("syntax", "invalid", "parse", "malformed"))
        )
    ):
        return "yaml_syntax"
    if is_recitation_or_copyright_block(text) or "recitation" in lowered:
        return "recitation"
    if _QUOTA_REASON_RE.search(text):
        return "quota"
    if _TIMEOUT_REASON_RE.search(text):
        return "timeout"
    return "other"


def _empty_retry_summary() -> dict[str, Any]:
    return {
        "promoted_count": 0,
        "first_try_promoted_count": 0,
        "surgical_repair_promoted_count": 0,
        "repair_requested_count": 0,
        "failed_invocations": 0,
        "by_status": {},
        "by_reason_bucket": {},
    }


def _int_value(value: Any, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _apply_retry_summary_invocation(
    retry_summary: dict[str, Any],
    inv: dict[str, Any],
    *,
    raw_reason: str | None = None,
) -> None:
    status = str(inv.get("status") or "unknown")
    by_status = retry_summary.setdefault("by_status", {})
    by_status[status] = by_status.get(status, 0) + 1

    if status == "promoted":
        retry_summary["promoted_count"] = retry_summary.get("promoted_count", 0) + 1
        attempt = _int_value(inv.get("attempt"), 0)
        surgical_repairs = _int_value(inv.get("surgical_repairs"), 0)
        if attempt == 1 and surgical_repairs == 0:
            retry_summary["first_try_promoted_count"] = (
                retry_summary.get("first_try_promoted_count", 0) + 1
            )
        if surgical_repairs > 0:
            retry_summary["surgical_repair_promoted_count"] = (
                retry_summary.get("surgical_repair_promoted_count", 0) + 1
            )
    elif status == "repair_requested":
        retry_summary["repair_requested_count"] = (
            retry_summary.get("repair_requested_count", 0) + 1
        )
    elif status in _FAILED_INVOCATION_STATUSES:
        retry_summary["failed_invocations"] = (
            retry_summary.get("failed_invocations", 0) + 1
        )

    if status == "repair_requested" or status in _FAILED_INVOCATION_STATUSES:
        reason_for_bucket = (
            raw_reason
            if raw_reason is not None
            else inv.get("failure_reason")
            or inv.get("reason")
            or inv.get("error_message")
        )
        bucket = classify_failure_bucket(
            status,
            reason_for_bucket if isinstance(reason_for_bucket, str) else None,
        )
        by_reason_bucket = retry_summary.setdefault("by_reason_bucket", {})
        by_reason_bucket[bucket] = by_reason_bucket.get(bucket, 0) + 1


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_sensitive_text(value)
    if isinstance(value, dict):
        return {k: _sanitize_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_value(item) for item in value]
    return value


_QUALITY_CODES = frozenset(
    """
glossary_alias_collision folded_alias_collision rejected_alias suspected_alias
ambiguous_term glossary_adherence_missing low_length_ratio suspected_gender
cut empty_translation length_ratio dropped_content bad_header duplicate_header
cjk_residue modern_pronoun missing_scene_dividers extra_scene_dividers
source_unbalanced_quotes unbalanced_quotes missing_terminal_punctuation
""".split()
)
_QUALITY_FLAGS = (
    "attempted",
    "patch_applied",
    "resolved",
    "accepted_with_warning",
    "escalated",
)
_QUALITY_FIELDS = {
    "route": (
        "local",
        "agy",
        "agy_chunk",
        "seed",
        "fallback",
        "extreme",
        "whole_chapter",
        "deterministic",
    ),
    "step": (
        "translate",
        "repair",
        "assess",
        "alias",
        "assemble",
        "promote",
        "escalate",
        "split",
        "mining",
        "verify",
        "fallback",
    ),
    "decision_before": ("PASS", "REVIEW", "FAIL"),
    "decision_after": ("PASS", "REVIEW", "FAIL"),
    "finish_reason": (
        "stop",
        "length",
        "max_tokens",
        "error",
        "timeout",
        "content_filter",
        "overflow",
        "eos",
        "unknown",
    ),
    "action": (
        "accept",
        "repair",
        "reject",
        "review",
        "escalate",
        "block",
        "resplit",
        "retry",
        "promote",
        "rollback",
    ),
}


def _quality_event(event: dict, run_id: str) -> dict:
    revision = event["revision"]
    profile = {"balanced-v1": "balanced", "legacy-v2112": "legacy"}[revision]
    if event.get("profile", profile) != profile:
        raise ValueError("inconsistent quality profile")
    row = dict(
        schema_version=1,
        id=str(uuid4()),
        run_id=run_id,
        timestamp=datetime.now(UTC).isoformat(),
        revision=revision,
        profile=profile,
    )
    for key, allowed in _QUALITY_FIELDS.items():
        if event.get(key) in allowed:
            row[key] = event[key]
    for key in ("invocation_id", "attempt_id"):
        value = event.get(key)
        if isinstance(value, str):
            try:
                row[key] = str(UUID(value))
            except ValueError:
                pass
    for key in (
        *_USAGE_KEYS,
        "chapter_id",
        "attempt",
        "prompt_tokens",
        "completion_tokens",
        "cached_tokens",
        "requested_max_tokens",
    ):
        value = event.get(key)
        if type(value) is int and 0 <= value < 2**63:
            row[key] = value
    seconds = event.get("wall_seconds")
    if (
        type(seconds) in (int, float)
        and 0 <= seconds < 2**63
        and math.isfinite(seconds)
    ):
        row["wall_seconds"] = seconds
    span = event.get("range")
    if (
        isinstance(span, (tuple, list))
        and len(span) == 2
        and all(type(x) is int for x in span)
        and 0 <= span[0] <= span[1] < 2**63
    ):
        row["range"] = list(span)
    for key in ("codes_before", "codes_after"):
        codes = event.get(key)
        row[key] = (
            list(
                dict.fromkeys(
                    c for c in codes if isinstance(c, str) and c in _QUALITY_CODES
                )
            )
            if isinstance(codes, (list, tuple))
            else []
        )
    for flag in _QUALITY_FLAGS:
        row[flag] = event.get(flag) is True
    row["patch_applied"] &= row["attempted"]
    row["resolved"] &= row["patch_applied"]
    return row


_TURN_ENUMS = {
    "category": {
        "production",
        "quota",
        "grader",
        "shadow",
        "replay",
        "local",
        "manual",
    },
    "phase": {
        "crawl",
        "profile_repair",
        "metadata_translation",
        "metadata",
        "chapter_translation",
        "translate",
        "qa",
        "export",
        "source_review",
    },
    "subphase": {
        "unknown",
        "metadata",
        "profile_repair",
        "seed",
        "bulk",
        "glossary",
        "verify",
        "monitor",
        "retry",
        "fallback",
        "pass1",
        "pass2",
        "rescue",
        "shadow",
        "grader",
    },
    "reason": {
        "unknown",
        "local_repair",
        "numeric",
        "brackets",
        "residue",
        "length",
        "glossary",
        "monitor",
        "technical",
        "timeout",
        "staging",
        "verify",
        "quota",
        "rotation",
        "fallback",
        "recitation",
        "context",
        "none",
    },
}
_TURN_ID = re.compile(r"[A-Za-z0-9_-]{1,128}", re.ASCII)
_TURN_HASH = re.compile(r"[a-f0-9]{64}", re.ASCII)


def _turn_count(value: Any) -> bool:
    return type(value) is int and 0 <= value < 2**63


def turn_usage_metadata(event: dict) -> dict:
    """Project benchmark context onto bounded enums, identifiers and counters."""
    row = {}
    for key, choices in _TURN_ENUMS.items():
        value = event.get(key)
        if isinstance(value, str) and value in choices:
            row[key] = value
    for key in ("worker", "batch_id", "attempt"):
        value = event.get(key)
        if _turn_count(value):
            row[key] = value
    chapters = event.get("chapter_ids")
    if (
        isinstance(chapters, (list, tuple))
        and len(chapters) <= 1024
        and all(_turn_count(chapter) for chapter in chapters)
    ):
        row["chapter_ids"] = list(chapters)
    chain = event.get("reason_chain")
    if (
        isinstance(chain, (list, tuple))
        and len(chain) <= 32
        and all(
            isinstance(reason, str) and reason in _TURN_ENUMS["reason"]
            for reason in chain
        )
    ):
        row["reason_chain"] = list(chain)
    model = event.get("model")
    if (
        isinstance(model, str)
        and _TURN_ID.fullmatch(model)
        and scrub_sensitive_text(model) == model
    ):
        row["model"] = model
    config = event.get("config_sha256")
    if isinstance(config, str) and _TURN_HASH.fullmatch(config):
        row["config_sha256"] = config
    return row


def _native_turn_event(event: dict, run_id: str) -> dict:
    if not _TURN_ID.fullmatch(run_id) or scrub_sensitive_text(run_id) != run_id:
        raise ValueError("invalid turn run ID")
    row = turn_usage_metadata(event)
    row.update(schema_version=1, run_id=run_id)
    for key in ("session", "turn"):
        value = event.get(key)
        if not _turn_count(value) or value == 0:
            raise ValueError("invalid turn identifier")
        row[key] = value
    status = event.get("status")
    if status not in ("success", "failed", "cancelled", "timeout", "unknown"):
        raise ValueError("invalid turn status")
    row["status"] = status
    row["started_at"] = datetime.fromisoformat(event["started_at"]).isoformat()
    seconds = event.get("wall_seconds")
    if type(seconds) in (int, float) and 0 <= seconds < 2**63:
        row["wall_seconds"] = seconds
    for key in ("llm_calls", "tool_calls", "context_tokens", "first_cache_read_tokens"):
        value = event.get(key)
        row[key] = value if _turn_count(value) else None
    usage = event.get("usage")
    row["usage"] = None
    if (
        event.get("usage_unknown") is False
        and isinstance(usage, dict)
        and all(
            _turn_count(usage.get(key))
            for key in _USAGE_KEYS
            if key != "thinking_tokens"
        )
        and usage["input_tokens"] + usage["output_tokens"] == usage["total_tokens"]
    ):
        row["usage"] = {
            key: usage[key] for key in _USAGE_KEYS if _turn_count(usage.get(key))
        }
    row["usage_unknown"] = row["usage"] is None
    return row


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
            raw_failure_reason = (
                invocation_data.get("failure_reason")
                if isinstance(invocation_data.get("failure_reason"), str)
                else None
            )
            sanitized = _sanitize_value(invocation_data)
            sanitized.setdefault("id", str(uuid4()))
            if "failure_reason" in sanitized and isinstance(
                sanitized["failure_reason"], str
            ):
                bounded = format_bounded_failure_reason(sanitized["failure_reason"])
                if bounded is not None:
                    sanitized["failure_reason"] = bounded
                else:
                    sanitized.pop("failure_reason", None)
            self.summary.invocations.append(sanitized)

            is_local_backend = sanitized.get("backend") == "llama_server"

            if not is_local_backend and sanitized.get("phase") == "chapter_translation":
                if not self.summary.retry_summary:
                    retry_summary = _empty_retry_summary()
                    for prev in self.summary.invocations[:-1]:
                        if (
                            isinstance(prev, dict)
                            and prev.get("backend") != "llama_server"
                            and prev.get("phase") == "chapter_translation"
                        ):
                            _apply_retry_summary_invocation(retry_summary, prev)
                    self.summary.retry_summary = retry_summary
                _apply_retry_summary_invocation(
                    self.summary.retry_summary,
                    sanitized,
                    raw_reason=raw_failure_reason,
                )

            usage = sanitized.get("usage")
            if not is_local_backend and isinstance(usage, dict):
                for key in _USAGE_KEYS:
                    delta = int(usage.get(key, 0) or 0)
                    self.summary.total_usage[key] = (
                        self.summary.total_usage.get(key, 0) + delta
                    )
                inp = self.summary.total_usage.get("input_tokens", 0)
                cr = self.summary.total_usage.get("cache_read_tokens", 0)
                self.summary.cache_hit_ratio = round(cr / max(1, inp + cr), 4)

            self._write_summary_locked()

    def record_native_turn(self, event: dict) -> None:
        """Persist benchmark usage without mutating the invocation summary."""
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("turn usage must be persisted by the main thread")
        with self._lock:
            row = _native_turn_event(event, self.summary.run_id)
            with (self.run_dir / "turns.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")

    def record_quality(self, event: dict) -> None:
        """Append a decision without charging invocation usage a second time."""
        with self._lock:
            row = _quality_event(event, self.summary.run_id)
            with (self.run_dir / "hybrid-quality.jsonl").open(
                "a", encoding="utf-8"
            ) as stream:
                stream.write(json.dumps(row) + "\n")
            hs = self.summary.hybrid_summary
            quality = hs.setdefault("quality", {"schema_version": 1, "by_revision": {}})
            counts = quality["by_revision"].setdefault(
                row["revision"], dict.fromkeys(_QUALITY_FLAGS, 0)
            )
            for flag in _QUALITY_FLAGS:
                counts[flag] += int(row[flag])
            if (
                row["profile"] == "balanced"
                and row.get("route") == "local"
                and row.get("step") == "repair"
                and row["attempted"]
            ):
                repairs = hs.setdefault(
                    "local_surgical_repairs", {"attempted": 0, "succeeded": 0}
                )
                repairs["attempted"] += 1
                repairs["succeeded"] += int(row["resolved"])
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

    def record_routing_event(self, event: dict[str, Any]) -> None:
        """Append a scrubbed, content-free v2.12 routing event to hybrid_summary."""
        forbidden = {
            "raw",
            "raw_text",
            "text",
            "body",
            "content",
            "translation",
            "vi",
            "prompt",
            "messages",
        }
        for key in event:
            if str(key) in forbidden:
                raise ValueError(f"forbidden prose key {key!r} in routing event")
        sanitized = {
            k: scrub_sensitive_text(v) if isinstance(v, str) else v
            for k, v in event.items()
        }
        sanitized.setdefault("timestamp", datetime.now(UTC).isoformat())
        with self._lock:
            hs = self.summary.hybrid_summary
            events = hs.setdefault("routing_events", [])
            events.append(sanitized)
            if sanitized.get("usage_unknown"):
                hs["unknown_usage_count"] = int(hs.get("unknown_usage_count", 0)) + 1
            self._write_summary_locked()

    def record_review_usage(
        self,
        *,
        invocation_id: str,
        role: str,
        model: str,
        status: str,
        usage: dict[str, int] | None,
        usage_unknown: bool,
        elapsed_seconds: float,
    ) -> None:
        """Record isolated reviewer telemetry once, with no chapter prose."""
        with self._lock:
            hs = self.summary.hybrid_summary
            reviews = hs.setdefault("review_invocations", [])
            if any(r.get("invocation_id") == invocation_id for r in reviews):
                return
            reviews.append(
                {
                    "invocation_id": invocation_id,
                    "role": role,
                    "model": scrub_sensitive_text(model),
                    "status": status,
                    "usage": dict(usage) if isinstance(usage, dict) else None,
                    "usage_unknown": bool(usage_unknown),
                    "elapsed_seconds": round(max(0.0, float(elapsed_seconds)), 4),
                    "timestamp": datetime.now(UTC).isoformat(),
                }
            )
            if usage_unknown:
                hs["unknown_usage_count"] = int(hs.get("unknown_usage_count", 0)) + 1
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
