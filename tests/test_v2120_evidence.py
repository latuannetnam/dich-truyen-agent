from __future__ import annotations

from pathlib import Path

import pytest

from tools.hybrid_benchmark.v2120.evidence import inclusive_tokens, validate_receipt
from tools.hybrid_benchmark.v2120.lifecycle import freeze, release, require_open
from tools.hybrid_benchmark.v2120.run import run_slice
from tools.hybrid_benchmark.v2120.score import (
    choose_qa_mode,
    passes,
    ratio_of_sums,
    release_decision,
)


@pytest.fixture
def metric_case():
    def _build(
        *,
        local: float = 8.0,
        hybrid: float = 8.5,
        agy: float = 9.0,
        cost_ratio: float = 0.10,
        throughput_ratio: float = 1.0,
        errors: int = 0,
        failed_notes: int = 0,
        qa_errors: int = 0,
        brackets_failed: int = 0,
        complete: bool = True,
        unknown_usage: int = 0,
        local_status: str = "ok",
        router_choice: str = "hybrid",
    ) -> dict:
        return {
            "local": local,
            "hybrid": hybrid,
            "agy": agy,
            "cost_ratio": cost_ratio,
            "throughput_ratio": throughput_ratio,
            "errors": errors,
            "failed_notes": failed_notes,
            "qa_errors": qa_errors,
            "brackets_failed": brackets_failed,
            "complete": complete,
            "unknown_usage": unknown_usage,
            "local_status": local_status,
            "router_choice": router_choice,
        }

    return _build


def test_thresholds(metric_case):
    m = metric_case(local=7.5, hybrid=8, agy=9, cost_ratio=0.15, throughput_ratio=0.90)
    assert passes(m)
    for key, value in [
        ("cost_ratio", 0.15001),
        ("hybrid", 7.99),
        ("errors", 1),
        ("complete", False),
    ]:
        assert not passes({**m, key: value})


def test_ratio_tokens_cross_exemption_and_mode_choice(metric_case):
    # Ratio of sums differs from average of ratios
    assert ratio_of_sums([10, 90], [100, 900]) == pytest.approx(0.1)
    # Inclusive tokens never double-count thinking_tokens inside output_tokens
    assert (
        inclusive_tokens(
            {
                "input_tokens": 100,
                "cache_read_tokens": 50,
                "output_tokens": 40,
                "thinking_tokens": 20,
            }
        )
        == 190
    )
    assert inclusive_tokens({}) is None

    # Cross book routed to agy with valid L/H/L0/A passes exemption
    dec_ok = release_decision(
        {
            "dev": metric_case(),
            "eval": metric_case(),
            "cross": metric_case(local=5.0, hybrid=6.0, router_choice="agy"),
        }
    )
    assert dec_ok["main_45_pass"] is True
    assert dec_ok["can_open_continuous"] is True

    # local_failed and not_measured on cross ALWAYS block opening continuous
    for bad_status in ("local_failed", "not_measured"):
        dec_bad = release_decision(
            {
                "dev": metric_case(),
                "eval": metric_case(),
                "cross": metric_case(router_choice="agy", local_status=bad_status),
            }
        )
        assert dec_bad["main_45_pass"] is False
        assert dec_bad["can_open_continuous"] is False

    # Cost-only miss is opt-in only, never opens continuous
    dec_cost = release_decision(
        {
            "dev": metric_case(),
            "eval": metric_case(cost_ratio=0.18),
            "cross": metric_case(),
        }
    )
    assert dec_cost["main_45_pass"] is False
    assert dec_cost["cost_only_opt_in"] is True

    # Exact tie in QA mode selection chooses selective
    sel = metric_case(hybrid=8.5, cost_ratio=0.10, throughput_ratio=1.0)
    assert choose_qa_mode(sel, sel) == "selective"


def test_locks_receipts_and_late_qa_accounting(tmp_path: Path):
    spec = {"key": "gz_dev_early", "book": "b", "group": "dev", "start": 4, "end": 8}
    with pytest.raises(PermissionError):
        require_open("eval", {})
    with pytest.raises(PermissionError):
        require_open("continuous", {"continuous_open": True, "freeze_digest": "f"})

    f_digest = freeze(tmp_path, payload={"qa_mode": "selective"})
    rec = run_slice(
        spec,
        "easy",
        {"qa_mode": "selective"},
        tmp_path,
        locks={"freeze_digest": f_digest},
        executor=lambda _s, _b, _p, _d: {
            "usage": {
                "input_tokens": 100,
                "cache_read_tokens": 20,
                "output_tokens": 30,
            },
            "late_qa_usage": {
                "input_tokens": 10,
                "cache_read_tokens": 0,
                "output_tokens": 5,
            },
            "active_seconds": 10.0,
            "late_qa_seconds": 2.5,
            "wait_seconds": 5.0,
            "router_choice": "hybrid",
            "artifacts": {"D": "d", "L": "l", "H0": "h0", "H": "h"},
            "complete": True,
        },
    )
    assert rec["total_tokens"] == 165
    assert rec["late_qa_tokens"] == 15
    assert rec["active_seconds"] == 12.5
    validate_receipt(rec, {"freeze_digest": f_digest})

    # Tampered receipt digest fails validation
    with pytest.raises(ValueError, match="tampered"):
        validate_receipt({**rec, "total_tokens": 1}, {"freeze_digest": f_digest})

    # Release view reads without mutating
    rel = release(tmp_path)
    assert rel["frozen"] is True
    assert rel["freeze_digest"] == f_digest
