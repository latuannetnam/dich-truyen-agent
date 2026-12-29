from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from dich_truyen_agent.orchestrator.quality_agent import request_review
from dich_truyen_agent.orchestrator.quota import QuotaDecision
from dich_truyen_agent.orchestrator.routing_store import RoutingStore


@pytest.fixture
def review_case(tmp_path: Path):
    def _run(mode: str):
        run_dir = tmp_path / mode
        run_dir.mkdir(parents=True, exist_ok=True)
        store = RoutingStore(run_dir)
        calls = 0

        class FakeRunner:
            def run_review(
                self, role: str, payload: dict, *, model: str, use_g1_credits: bool
            ):
                nonlocal calls
                calls += 1
                assert use_g1_credits is False
                return SimpleNamespace(
                    text=json.dumps(
                        {
                            "role": role,
                            "chapter_id": payload.get("chapter_id"),
                            "candidate_hash": payload.get("candidate_hash"),
                            "label": "easy",
                            "confidence": "high",
                            "reasons": ["clear"],
                            "sample_ids": payload.get("sample_ids", []),
                        }
                    ),
                    usage={
                        "input_tokens": 100,
                        "cache_read_tokens": 20,
                        "output_tokens": 15,
                    },
                    invocation_id=f"inv-{calls}",
                    elapsed_seconds=0.5,
                )

        class FakeGuard:
            def __init__(self, action: str) -> None:
                self.action = action

            def check(self, model: str) -> QuotaDecision:
                return QuotaDecision(
                    action=self.action,
                    reason=f"forced {self.action}",
                    error_code=f"quota_{self.action}"
                    if self.action != "proceed"
                    else None,
                )

        payload = {
            "scope_digest": "s" * 64,
            "chapter_id": 4,
            "candidate_hash": sha256(b"cand").hexdigest(),
            "sample_ids": ["r1"],
        }
        if mode == "weekly_floor":
            out = request_review(
                store,
                "k-weekly",
                "source",
                payload,
                runner=FakeRunner(),
                guard=FakeGuard("pause_weekly"),
            )
            return {**out, "calls": calls}
        if mode == "cached":
            first = request_review(
                store,
                "k-cache",
                "source",
                payload,
                runner=FakeRunner(),
                guard=FakeGuard("proceed"),
            )
            assert first["status"] == "ok"
            calls = 0
            second = request_review(
                store,
                "k-cache",
                "source",
                payload,
                runner=FakeRunner(),
                guard=FakeGuard("proceed"),
            )
            return {**second, "calls": calls}
        raise ValueError(mode)

    return _run


def test_quota_cannot_be_a_grade(review_case):
    r = review_case("weekly_floor")
    assert r["status"] == "paused" and "result" not in r
    assert review_case("cached")["calls"] == 0


def test_5h_wait_no_wait_malformed_twice_and_unknown_usage(tmp_path: Path):
    store = RoutingStore(tmp_path / "run")
    events: list[dict] = []

    class SpyTracer:
        def record_routing_event(self, event: dict) -> None:
            events.append(event)

        def record_review_usage(self, **kwargs) -> None:
            events.append(kwargs)

    class Guard5h:
        def check(self, model: str) -> QuotaDecision:
            return QuotaDecision(
                action="wait_5h", reason="5h floor", error_code="quota_5h"
            )

    class BadRunner:
        def __init__(self) -> None:
            self.calls = 0

        def run_review(
            self, role: str, payload: dict, *, model: str, use_g1_credits: bool
        ):
            self.calls += 1
            assert use_g1_credits is False
            return SimpleNamespace(
                text="{not valid json",
                usage=None,
                invocation_id=f"bad-{self.calls}",
                elapsed_seconds=0.1,
            )

    payload = {"scope_digest": "s" * 64, "chapter_id": 5, "candidate_hash": "a" * 64}

    wait_res = request_review(
        store,
        "k-5h-wait",
        "monitor",
        payload,
        runner=BadRunner(),
        guard=Guard5h(),
        auto_wait_5h=True,
        tracer=SpyTracer(),
    )
    assert wait_res["status"] == "quota_wait_5h"
    assert "result" not in wait_res

    no_wait_res = request_review(
        store,
        "k-5h-nowait",
        "monitor",
        payload,
        runner=BadRunner(),
        guard=Guard5h(),
        auto_wait_5h=False,
        tracer=SpyTracer(),
    )
    assert no_wait_res["status"] == "paused"
    assert "result" not in no_wait_res

    class OkGuard:
        def check(self, model: str) -> QuotaDecision:
            return QuotaDecision(action="proceed", reason="ok")

    bad_runner = BadRunner()
    mal = request_review(
        store,
        "k-mal",
        "adjudicate",
        payload,
        runner=bad_runner,
        guard=OkGuard(),
        tracer=SpyTracer(),
    )
    assert mal["status"] == "blocked"
    assert mal["error_code"] == "malformed_review_json"
    assert bad_runner.calls == 2
    assert mal["usage_unknown"] is True
    assert mal["usage"] is None
    assert "text" not in json.dumps(events)


def test_check_quota_calls_probe_before_evaluate_on_ultra_quota_guard(tmp_path: Path):
    from dich_truyen_agent.orchestrator.quality_agent import _check_quota
    from dich_truyen_agent.orchestrator.quota import (
        QuotaBucketStatus as QuotaBucket,
        QuotaSnapshot,
        UltraQuotaGuard,
    )

    guard = UltraQuotaGuard(floor_5h=0.10, floor_weekly=0.10)
    seen: list[str] = []

    def fake_probe(timeout_seconds: int = 15) -> QuotaSnapshot:
        seen.append("probe")
        return QuotaSnapshot(
            raw_available=True,
            five_hour=QuotaBucket(
                bucket_id="gemini-5h", window="5h", remaining_fraction=0.80
            ),
            weekly=QuotaBucket(
                bucket_id="gemini-weekly", window="weekly", remaining_fraction=0.50
            ),
        )

    guard.probe = fake_probe  # type: ignore[method-assign]
    assert _check_quota(guard, "gemini-4-neon-medium", auto_wait_5h=True) is None
    assert seen == ["probe"]

    # Low weekly bucket pauses cleanly
    def low_weekly(timeout_seconds: int = 15) -> QuotaSnapshot:
        return QuotaSnapshot(
            raw_available=True,
            five_hour=QuotaBucket(
                bucket_id="gemini-5h", window="5h", remaining_fraction=0.80
            ),
            weekly=QuotaBucket(
                bucket_id="gemini-weekly", window="weekly", remaining_fraction=0.05
            ),
        )

    guard.probe = low_weekly  # type: ignore[method-assign]
    res = _check_quota(guard, "gemini-4-neon-medium", auto_wait_5h=True)
    assert res is not None and res["status"] == "paused"
    assert res["error_code"] == "quota_pause_weekly"
