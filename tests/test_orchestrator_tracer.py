from __future__ import annotations

import json
from pathlib import Path

import pytest

from dich_truyen_agent.orchestrator.models import RunSummary
from dich_truyen_agent.orchestrator.tracer import (
    ActivityTracer,
    classify_failure_bucket,
    format_bounded_failure_reason,
)


def test_activity_tracer_writes_summary_atomically(tmp_path: Path) -> None:
    run_dir = tmp_path / "reports" / "runs" / "test-run-1"
    summary = RunSummary(
        run_id="test-run-1",
        status="running",
        start_at="crawl",
        stop_after="export",
        selected_span=("crawl", "export"),
        current_phase="crawl",
        requested_formats=["epub", "txt"],
        global_model="gemini-3.8-flash-high",
    )

    tracer = ActivityTracer(run_dir, summary)
    assert tracer.summary_file.is_file()

    # Verify initial summary content
    data = json.loads(tracer.summary_file.read_text(encoding="utf-8"))
    assert data["run_id"] == "test-run-1"
    assert data["status"] == "running"
    assert data["selected_span"] == ["crawl", "export"]
    assert data["global_model"] == "gemini-3.8-flash-high"


def test_activity_tracer_updates_status_and_timestamps(tmp_path: Path) -> None:
    run_dir = tmp_path / "reports" / "runs" / "test-run-2"
    summary = RunSummary(
        run_id="test-run-2",
        status="running",
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=["txt"],
    )

    tracer = ActivityTracer(run_dir, summary)
    assert tracer.summary.finished_at is None

    # Update progress
    tracer.update_status(
        "running", current_phase="translate", completed_chapters=3, total_chapters=10
    )
    data = json.loads(tracer.summary_file.read_text(encoding="utf-8"))
    assert data["completed_chapters"] == 3
    assert data["total_chapters"] == 10
    assert data["finished_at"] is None

    # Complete run
    tracer.update_status("completed", effective_model="gemini-3.8-flash-high")
    data = json.loads(tracer.summary_file.read_text(encoding="utf-8"))
    assert data["status"] == "completed"
    assert data["effective_model"] == "gemini-3.8-flash-high"
    assert data["finished_at"] is not None


def test_activity_tracer_sanitizes_secrets_in_invocations(tmp_path: Path) -> None:
    run_dir = tmp_path / "reports" / "runs" / "test-run-3"
    summary = RunSummary(
        run_id="test-run-3",
        status="running",
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
    )

    tracer = ActivityTracer(run_dir, summary)
    tracer.record_invocation(
        {
            "phase": "translate",
            "chapter_id": 1,
            "auth_header": "Bearer sk-proj-1234567890abcdefghijklmn",  # privacy-scan: ignore
            "prompt_summary": "Translate chapter 1 without raw text",
        }
    )

    data = json.loads(tracer.summary_file.read_text(encoding="utf-8"))
    inv = data["invocations"][0]
    assert "sk-proj" not in inv["auth_header"]
    assert "[REDACTED]" in inv["auth_header"]
    assert inv["chapter_id"] == 1
    tracer.record_invocation({"phase": "translate", "chapter_id": 1})
    assert inv["id"] != summary.invocations[-1]["id"]


def test_activity_tracer_allocates_distinct_log_paths(tmp_path: Path) -> None:
    run_dir = tmp_path / "reports" / "runs" / "test-run-4"
    summary = RunSummary(
        run_id="test-run-4",
        status="running",
        start_at="crawl",
        stop_after="crawl",
        selected_span=("crawl", "crawl"),
        current_phase="crawl",
        requested_formats=["epub"],
    )

    tracer = ActivityTracer(run_dir, summary)
    stdout_path, stderr_path = tracer.get_invocation_log_paths("ch0001_attempt1")
    assert stdout_path != stderr_path
    assert stdout_path.parent == run_dir / "logs"
    assert "ch0001_attempt1" in stdout_path.name
    assert "stdout" in stdout_path.name
    assert "stderr" in stderr_path.name


def test_activity_tracer_aggregates_usage_and_quota_telemetry(tmp_path: Path) -> None:
    run_dir = tmp_path / "reports" / "runs" / "test-run-5"
    summary = RunSummary(
        run_id="test-run-5",
        status="running",
        start_at="translate",
        stop_after="export",
        selected_span=("translate", "export"),
        current_phase="translate",
        requested_formats=["epub"],
    )

    tracer = ActivityTracer(run_dir, summary)
    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "chapter_id": 1,
            "usage": {
                "input_tokens": 1000,
                "output_tokens": 400,
                "thinking_tokens": 100,
                "cache_read_tokens": 0,
                "total_tokens": 1400,
            },
        }
    )
    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "chapter_id": 2,
            "usage": {
                "input_tokens": 500,
                "output_tokens": 350,
                "thinking_tokens": 50,
                "cache_read_tokens": 4500,
                "total_tokens": 5000,
            },
        }
    )
    tracer.record_quota_snapshot(
        {"raw_available": True, "five_hour": {"remaining_fraction": 0.85}}
    )
    tracer.record_quota_wait(
        {"wait_seconds": 600, "reason": "5h floor", "interrupted": False}
    )

    data = json.loads(tracer.summary_file.read_text(encoding="utf-8"))
    assert data["total_usage"] == {
        "input_tokens": 1500,
        "output_tokens": 750,
        "thinking_tokens": 150,
        "cache_read_tokens": 4500,
        "total_tokens": 6400,
    }
    # 4500 / (1500 + 4500) = 0.75
    assert data["cache_hit_ratio"] == 0.75
    assert len(data["quota_snapshots"]) == 1
    assert len(data["quota_wait_events"]) == 1


def test_format_bounded_failure_reason() -> None:
    assert format_bounded_failure_reason(None) is None
    assert format_bounded_failure_reason("   \n\t  ") is None
    assert format_bounded_failure_reason("...only chapter prose...") is None

    # Collapses newlines, scrubs secrets, strips trailing ...snippet... prose excerpt
    raw = (
        "Chinese ideograph '仙' detected at line 42\n"
        "with Bearer sk-proj-1234567890abcdefghijklmn: "  # privacy-scan: ignore
        "...Một đoạn văn bản chữ Hán 仙 dài dòng..."
    )
    formatted = format_bounded_failure_reason(raw)
    assert formatted is not None
    assert "\n" not in formatted
    assert "sk-proj" not in formatted
    assert "[REDACTED]" in formatted
    assert "Một đoạn văn bản" not in formatted
    assert formatted == (
        "Chinese ideograph '仙' detected at line 42 with Bearer [REDACTED]"
    )

    # Preserves non-snippet double-dot ranges
    ratio_msg = "abnormal length ratio 0.45 (expected 1.50..6.00 for 1200 CJK chars)"
    assert format_bounded_failure_reason(ratio_msg) == ratio_msg

    # Caps at 240 chars even when prose snippet makes raw input much longer
    long_reason = ("X" * 280) + ": ...prose snippet..."
    capped = format_bounded_failure_reason(long_reason)
    assert capped is not None
    assert len(capped) <= 240
    assert "prose snippet" not in capped


@pytest.mark.parametrize(
    "status,reason,expected_bucket",
    [
        (
            "verify_failed",
            "Chinese ideograph '仙' detected at line 12: ...abc...",
            "cjk_residue",
        ),
        (
            "promote_failed",
            "glossary consistency blocked: proposal for '青云宗' uses 'Thanh Vân', but glossary requires 'Thanh Vân Tông'",
            "glossary_proposal_conflict",
        ),
        (
            "promote_failed",
            "glossary consistency blocked: proposal for 'A' uses 'B', but glossary requires 'C'; also rejected glossary alias 'X' used for 'Y', expected 'Z'",
            "glossary_proposal_conflict",
        ),
        (
            "promote_failed",
            "glossary consistency blocked: rejected glossary alias 'Tiểu Huyền' used for '小玄', expected 'Tiểu Huyên'",
            "rejected_alias",
        ),
        (
            "verify_failed",
            "abnormal length ratio 0.42 (expected 1.50..6.00 for 1200 CJK chars)",
            "length_ratio",
        ),
        (
            "verify_failed",
            "line 1 must start with '# Chương 5'",
            "bad_header",
        ),
        (
            "verify_failed",
            "line 2 must be blank",
            "bad_header",
        ),
        (
            "verify_failed",
            "staged translation missing or empty: D:/tmp/ch0005.txt",
            "missing_staged_txt",
        ),
        (
            "promote_failed",
            "invalid staged proposals YAML syntax: while scanning a simple key",
            "yaml_syntax",
        ),
        (
            "failed",
            "API error: RECITATION content filter triggered",
            "recitation",
        ),
        (
            "failed",
            "Output resembles existing copyrighted material",
            "recitation",
        ),
        ("quota_exhausted", None, "quota"),
        ("failed", "429 quota exceeded for model", "quota"),
        ("failed", "turn failed (exit_code=1, timed_out=True)", "timeout"),
        ("failed", "Process timed out after 1800s", "timeout"),
        ("failed", "turn failed (exit_code=1, timed_out=False)", "other"),
        ("failed", "unexpected error", "other"),
        ("failed", None, "other"),
    ],
)
def test_classify_failure_bucket(
    status: str, reason: str | None, expected_bucket: str
) -> None:
    assert classify_failure_bucket(status, reason) == expected_bucket


def test_activity_tracer_retry_summary_telemetry(tmp_path: Path) -> None:
    run_dir = tmp_path / "reports" / "runs" / "test-run-retry-summary"
    summary = RunSummary(
        run_id="test-run-retry-summary",
        status="running",
        start_at="translate",
        stop_after="export",
        selected_span=("translate", "export"),
        current_phase="translate",
        requested_formats=["epub"],
    )

    tracer = ActivityTracer(run_dir, summary)

    # Non-chapter invocation should not alter retry_summary
    tracer.record_invocation({"phase": "crawl", "status": "completed"})
    assert tracer.summary.retry_summary == {}

    # 1. Attempt-1 promoted cleanly
    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "chapter_id": 1,
            "attempt": 1,
            "status": "promoted",
            "surgical_repairs": 0,
        }
    )
    # 2. Repair requested on Attempt 1 (with prose snippet that must be stripped)
    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "chapter_id": 2,
            "attempt": 1,
            "status": "repair_requested",
            "failure_reason": "Chinese ideograph '仙' detected at line 3: ...Một đoạn văn bản 仙...",
        }
    )
    # 3. Surgical repair promoted on Attempt 1
    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "chapter_id": 2,
            "attempt": 1,
            "status": "promoted",
            "surgical_repairs": 1,
        }
    )
    # 4. verify_failed
    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "chapter_id": 3,
            "attempt": 1,
            "status": "verify_failed",
            "failure_reason": "abnormal length ratio 0.40 (expected 1.50..6.00 for 1000 CJK chars)",
        }
    )
    # 5. promote_failed
    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "chapter_id": 3,
            "attempt": 2,
            "status": "promote_failed",
            "failure_reason": "glossary consistency blocked: rejected glossary alias 'A' used for 'B', expected 'C'",
        }
    )

    data = json.loads(tracer.summary_file.read_text(encoding="utf-8"))
    rs = data["retry_summary"]
    assert rs["promoted_count"] == 2
    assert rs["first_try_promoted_count"] == 1
    assert rs["surgical_repair_promoted_count"] == 1
    assert rs["repair_requested_count"] == 1
    assert rs["failed_invocations"] == 2
    assert rs["by_status"] == {
        "promoted": 2,
        "repair_requested": 1,
        "verify_failed": 1,
        "promote_failed": 1,
    }
    assert rs["by_reason_bucket"] == {
        "cjk_residue": 1,
        "length_ratio": 1,
        "rejected_alias": 1,
    }

    # Ensure raw chapter prose never leaked into run_summary.json
    repair_inv = data["invocations"][2]
    assert repair_inv["failure_reason"] == "Chinese ideograph '仙' detected at line 3"
    assert "Một đoạn văn bản" not in tracer.summary_file.read_text(encoding="utf-8")


def test_activity_tracer_retry_summary_attempt2_and_quota_exhausted(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "reports" / "runs" / "test-run-retry-summary-2"
    summary = RunSummary(
        run_id="test-run-retry-summary-2",
        status="running",
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
    )

    tracer = ActivityTracer(run_dir, summary)
    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "chapter_id": 1,
            "attempt": 2,
            "status": "promoted",
            "surgical_repairs": 0,
        }
    )
    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "chapter_id": 2,
            "attempt": 1,
            "status": "failed",
            "failure_reason": "Process timed out after 1800s",
        }
    )
    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "chapter_id": 3,
            "attempt": 1,
            "status": "quota_exhausted",
        }
    )

    rs = tracer.summary.retry_summary
    assert rs["promoted_count"] == 1
    assert rs["first_try_promoted_count"] == 0
    assert rs["surgical_repair_promoted_count"] == 0
    assert rs["repair_requested_count"] == 0
    assert rs["failed_invocations"] == 2
    assert rs["by_status"] == {
        "promoted": 1,
        "failed": 1,
        "quota_exhausted": 1,
    }
    assert rs["by_reason_bucket"] == {
        "timeout": 1,
        "quota": 1,
    }


def test_activity_tracer_excludes_llama_server_from_usage_cache_and_retry_summary(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "reports" / "runs" / "test-run-llama-exclusion"
    summary = RunSummary(
        run_id="test-run-llama-exclusion",
        status="running",
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
    )
    tracer = ActivityTracer(run_dir, summary)
    # Local llama_server invocation BEFORE any agy invocation must not leak via backfill
    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "subphase": "chunk",
            "backend": "llama_server",
            "chapter_id": 1,
            "status": "completed",
            "usage": {
                "input_tokens": 5000,
                "output_tokens": 2000,
                "cache_read_tokens": 0,
                "total_tokens": 7000,
            },
        }
    )
    assert len(tracer.summary.invocations) == 1
    assert tracer.summary.total_usage == {}
    assert tracer.summary.cache_hit_ratio == 0.0
    assert tracer.summary.retry_summary == {}

    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "backend": "agy",
            "chapter_id": 2,
            "attempt": 1,
            "status": "promoted",
            "usage": {
                "input_tokens": 100,
                "output_tokens": 50,
                "cache_read_tokens": 300,
                "total_tokens": 450,
            },
        }
    )
    tracer.record_invocation(
        {
            "phase": "chapter_translation",
            "subphase": "local_repair",
            "backend": "llama_server",
            "chapter_id": 3,
            "status": "failed",
            "failure_reason": "local boom",
            "usage": {"input_tokens": 900, "output_tokens": 400, "total_tokens": 1300},
        }
    )
    assert len(tracer.summary.invocations) == 3
    assert tracer.summary.total_usage == {
        "input_tokens": 100,
        "output_tokens": 50,
        "thinking_tokens": 0,
        "cache_read_tokens": 300,
        "total_tokens": 450,
    }
    assert tracer.summary.cache_hit_ratio == 0.75
    assert tracer.summary.retry_summary["promoted_count"] == 1
    assert tracer.summary.retry_summary["failed_invocations"] == 0
    assert tracer.summary.retry_summary["by_status"] == {"promoted": 1}


def test_quality_events(tmp_path):
    summary = RunSummary(
        run_id="test-run-1",
        status="running",
        start_at="crawl",
        stop_after="export",
        selected_span=("crawl", "export"),
        current_phase="crawl",
        requested_formats=["epub"],
        global_model="fake",
    )
    t = ActivityTracer(tmp_path, summary)
    event = dict(
        chapter_id=1,
        attempt=1,
        range=[1, 5],
        profile="balanced",
        revision="balanced-v1",
        route="local",
        step="repair",
        attempted=True,
        resolved=True,
        codes_before=["cut", "SECRET"],
        snippet="SECRET",
        finish_reason="SECRET",
        input_tokens="SECRET",
        invocation_id="SECRET",
        codes_after=["cut"],
    )
    t.record_quality(event)
    from uuid import uuid4

    invocation_id = str(uuid4())
    t.record_invocation({"id": invocation_id, "backend": "llama_server"})
    t.record_quality(
        dict(
            event,
            patch_applied=True,
            resolved=False,
            invocation_id=invocation_id,
            escalated=True,
        )
    )
    t.record_quality(dict(event, patch_applied=True, codes_after=[]))
    t.record_quality(dict(event, revision="legacy-v2112", profile="legacy"))
    raw = (tmp_path / "hybrid-quality.jsonl").read_text()
    assert "SECRET" not in raw
    rows = list(map(json.loads, raw.splitlines()))
    assert rows[1]["invocation_id"] == summary.invocations[-1]["id"]
    assert len({r["id"] for r in rows}) == 4 and not rows[0]["resolved"]
    hs = json.loads(t.summary_file.read_text())["hybrid_summary"]
    counts = hs["quality"]["by_revision"]["balanced-v1"]
    assert (counts["attempted"], counts["patch_applied"], counts["resolved"]) == (
        3,
        2,
        1,
    )
    assert counts["escalated"] == 1
    assert hs["local_surgical_repairs"] == {"attempted": 3, "succeeded": 1}
    assert not summary.total_usage.get("input_tokens")
