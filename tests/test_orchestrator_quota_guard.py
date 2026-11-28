from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import threading

from dich_truyen_agent.orchestrator.quota import (
    QuotaSnapshot,
    UltraQuotaGuard,
    interruptible_wait,
    is_quota_exhaustion_error,
    parse_usage_payload,
)


def _sample_usage(
    five_h: float,
    weekly: float,
    reset_5h: str | None = None,
    reset_wk: str | None = None,
) -> str:
    now = datetime.now(UTC)
    r5 = reset_5h or (now + timedelta(minutes=45)).isoformat().replace("+00:00", "Z")
    rw = reset_wk or (now + timedelta(days=3)).isoformat().replace("+00:00", "Z")
    return json.dumps(
        {
            "status": "SUCCESS",
            "usage": {"total_tokens": 0},
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-5h",
                                    "window": "5h",
                                    "remaining_fraction": five_h,
                                    "reset_time": r5,
                                },
                                {
                                    "id": "gemini-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": weekly,
                                    "reset_time": rw,
                                },
                            ],
                        }
                    ]
                },
            },
        }
    )


def test_parse_usage_payload_extracts_gemini_buckets() -> None:
    snap = parse_usage_payload(_sample_usage(0.75, 0.42))
    assert snap.raw_available is True
    assert snap.five_hour is not None
    assert snap.five_hour.remaining_fraction == 0.75
    assert snap.weekly is not None
    assert snap.weekly.remaining_fraction == 0.42


def test_probe_never_passes_disable_slash_commands() -> None:
    captured_argvs: list[list[str]] = []

    def fake_run(argv, **kwargs):
        captured_argvs.append(list(argv))

        class Res:
            returncode = 0
            stdout = _sample_usage(0.8, 0.8)
            stderr = ""

        return Res()

    guard = UltraQuotaGuard(executable="agy", subprocess_runner=fake_run)
    snap = guard.probe()
    assert snap.raw_available is True
    assert captured_argvs[0] == ["agy", "-p", "/usage", "--output-format", "json"]
    assert "--disable-slash-commands" not in captured_argvs[0]


def test_probe_returns_unavailable_on_subprocess_exception() -> None:
    def failing_run(argv, **kwargs):
        raise OSError("agy not found")

    guard = UltraQuotaGuard(executable="agy", subprocess_runner=failing_run)
    snap = guard.probe()
    assert isinstance(snap, QuotaSnapshot)
    assert snap.raw_available is False


def test_evaluate_quota_decisions() -> None:
    guard = UltraQuotaGuard(floor_5h=0.10, floor_weekly=0.10, auto_wait_5h=True)

    assert (
        guard.evaluate(parse_usage_payload(_sample_usage(0.50, 0.50))).action
        == "proceed"
    )
    wk_stop = guard.evaluate(parse_usage_payload(_sample_usage(0.90, 0.10)))
    assert wk_stop.action == "pause_weekly"
    assert wk_stop.error_code == "quota_weekly_floor"

    wait_5h = guard.evaluate(parse_usage_payload(_sample_usage(0.10, 0.50)))
    assert wait_5h.action == "wait_5h"
    assert wait_5h.wait_seconds >= 30

    guard_no_wait = UltraQuotaGuard(
        floor_5h=0.10, floor_weekly=0.10, auto_wait_5h=False
    )
    stop_5h = guard_no_wait.evaluate(parse_usage_payload(_sample_usage(0.08, 0.50)))
    assert stop_5h.action == "pause_5h"
    assert stop_5h.error_code == "quota_5h_floor"


def test_graceful_degradation_when_buckets_absent() -> None:
    snap = parse_usage_payload('{"status":"SUCCESS","response":"ok"}')
    assert snap.raw_available is False
    decision = UltraQuotaGuard().evaluate(snap)
    assert decision.action == "proceed"


def test_is_quota_exhaustion_error() -> None:
    assert (
        is_quota_exhaustion_error("HTTP 429 RESOURCE_EXHAUSTED: quota exceeded") is True
    )
    assert is_quota_exhaustion_error("Normal syntax validation error") is False
    assert is_quota_exhaustion_error(None) is False


def test_interruptible_wait_completes_and_cancels() -> None:
    sleeps: list[float] = []
    assert interruptible_wait(5, sleep_fn=sleeps.append, tick_seconds=2.0) is True
    assert sleeps == [2.0, 2.0, 1.0]

    cancel = threading.Event()
    cancel.set()
    assert interruptible_wait(10, cancel_event=cancel, sleep_fn=lambda _: None) is False
