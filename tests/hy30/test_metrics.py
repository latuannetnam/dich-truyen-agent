"""Tests for throughput, active-interval union, usage reconciliation, and operational gate."""

import pytest

from tools.hybrid_benchmark.hy30.metrics import (
    active_seconds_union,
    evaluate_operational_gate,
    latency_percentiles,
    memory_record,
    operational,
    reconcile_usage,
    rescued_share_union,
    speed,
)


def test_cost_cannot_hide_rescue():
    assert speed(3600, 1800) == 7200
    assert operational(92, 100, 16, 17, 100, 0.01, 0.01)
    assert not operational(92, 100, 16, 17, 100, 0.04, 0.01)
    assert not operational(89, 100, 12, 17, 100, 0, 0)
    with pytest.raises(ValueError):
        operational(92, 100, 16, 17, 0, 0, 0)


def test_overlapping_intervals_and_excluded_waits():
    assert active_seconds_union([(0, 10), (5, 12)]) == pytest.approx(12.0)
    # Exclude quota wait [3, 6) from [0, 12) -> 9s.
    assert active_seconds_union(
        [(0, 10), (5, 12)], excluded_intervals=[(3, 6)]
    ) == pytest.approx(9.0)


def test_usage_reconciliation_no_cache_double_count_and_duplicates():
    telemetry = [
        {
            "invocation_id": "i1",
            "category": "model",
            "input_tokens": 100,
            "output_tokens": 20,
            "cached_tokens": 80,
        },
        # Duplicate invocation ID ignored.
        {
            "invocation_id": "i1",
            "category": "model",
            "total_tokens": 120,
        },
        {
            "invocation_id": "i2",
            "category": "grading",
            "total_tokens": 50,
            "cached_tokens": 40,
        },
        {
            "invocation_id": "i3",
            "category": "rescue",
            "total_tokens": 30,
        },
    ]
    ledger = {
        "i1": {"tokens": 120},
        "i2": {"tokens": 50},
        "i3": {"tokens": 999},  # mismatch flagged
    }
    rec = reconcile_usage(telemetry, ledger)
    assert rec["operational_tokens"] == 120
    assert rec["grading_tokens"] == 50
    assert rec["mismatched_ids"] == ["i3"]
    assert rec["unknown_usage_ids"] == []


def test_rescued_share_union_and_blockers():
    share = rescued_share_union(
        [
            {
                "raw_text": "一二三四五六七八九十",
                "raw_cjk": 10,
                "rescued_spans": [(0, 4), (2, 6)],
            }
        ]
    )
    assert share == pytest.approx(0.6)

    blocked = evaluate_operational_gate(
        t_speed=95,
        g_speed=100,
        tokens_t=10,
        tokens_g=12,
        tokens_a=100,
        rescue_t=0.0,
        rescue_g=0.0,
        unknown_usage=True,
    )
    assert blocked["status"] == "blocked" and "unknown_usage" in blocked["blockers"]

    via_g = evaluate_operational_gate(
        t_speed=92,
        g_speed=100,
        tokens_t=16,
        tokens_g=17,
        tokens_a=100,
        rescue_t=0.01,
        rescue_g=0.02,
    )
    assert via_g["passed"] is True and via_g["cost_passed_via_g_only"] is True
    assert latency_percentiles([])["p50"] == "not_measured"
    assert memory_record()["peak_ram_mb"] == "not_measured"


def test_reconcile_usage_flags_ledger_rows_missing_from_telemetry():
    rec = reconcile_usage([], {"missing_inv": {"tokens": 77, "unknown_usage": False}})
    assert rec["mismatched_ids"] == ["missing_inv"]
