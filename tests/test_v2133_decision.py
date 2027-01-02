from decimal import Decimal
import pytest

from tools.hybrid_benchmark.v2133.decision import (
    decide,
    evaluate_evidence,
    meets_scores,
)


def test_cost_cannot_override_quality():
    pairs = [(2000000, 1400000, 3200)] * 3
    assert decide(True, True, True, pairs) == "REGRESSION"
    assert decide(False, False, True, pairs) == "INCONCLUSIVE"
    assert decide(False, True, True, pairs[:2]) == "INCONCLUSIVE"
    assert decide(False, True, True, pairs) == "READY_FOR_REVIEW"
    assert decide(False, True, True, [(1450000, 1400000, 3200)] * 3) == "QUALITY_ONLY"


def test_exact_cost_and_time_boundaries():
    # Exact 1,450,000 tokens, exact 3300s (55 min), exact 15% savings -> READY_FOR_REVIEW
    # 1,705,883 -> 1,450,000 gives >= 15%; 1,700,000 -> 1,445,000 is exactly 15%
    assert (
        decide(False, True, True, [(1700000, 1445000, 3300)] * 3) == "READY_FOR_REVIEW"
    )
    # 1 token over budget -> QUALITY_ONLY
    assert decide(False, True, True, [(1700000, 1450001, 3200)] * 3) == "QUALITY_ONLY"
    # 0.1s over 55 min -> QUALITY_ONLY
    assert decide(False, True, True, [(1700000, 1445000, 3300.1)] * 3) == "QUALITY_ONLY"
    # 1 token short of 15% savings -> QUALITY_ONLY
    assert decide(False, True, True, [(1700000, 1445001, 3200)] * 3) == "QUALITY_ONLY"
    # 2/3 pairs positive with median >= 15% -> READY_FOR_REVIEW
    assert (
        decide(
            False,
            True,
            True,
            [
                (1700000, 1400000, 3000),
                (1700000, 1445000, 3100),
                (1400000, 1450000, 3200),
            ],
        )
        == "READY_FOR_REVIEW"
    )
    # Only 1/3 pairs positive -> QUALITY_ONLY
    assert (
        decide(
            False,
            True,
            True,
            [
                (2000000, 1000000, 3000),
                (1400000, 1400000, 3100),
                (1400000, 1400000, 3200),
            ],
        )
        == "QUALITY_ONLY"
    )
    # Invalid pair values (bool, zero, NaN, inf) -> INCONCLUSIVE
    assert decide(False, True, True, [(True, 100, 10)] * 3) == "INCONCLUSIVE"
    assert decide(False, True, True, [(1000, 0, 10)] * 3) == "INCONCLUSIVE"
    assert decide(False, True, True, [(1000, 500, float("nan"))] * 3) == "INCONCLUSIVE"


def test_meets_scores_boundaries():
    assert meets_scores(
        ("8.70", "8.80", "8.80"), ("0", "-0.10"), "-0.10", ("-0.10", "0.02")
    )
    assert not meets_scores(("8.699", "8.70", "8.70"), ("0", "-0.10"), "0", ("0",))
    assert not meets_scores(("8.70", "8.801", "8.70"), ("0", "-0.10"), "0", ("0",))
    assert not meets_scores(("8.70", "8.70", "8.70"), ("-0.001", "-0.05"), "0", ("0",))
    assert not meets_scores(("8.70", "8.70", "8.70"), ("0.02", "-0.1001"), "0", ("0",))
    assert not meets_scores(
        ("8.70", "8.70", "8.70"), ("0.02", "-0.05"), "0", ("0.0", "-0.101")
    )
    assert not meets_scores(("8.70", "8.70", "8.70"), ("0.02", "-0.05"), "0", ())


def _valid_evidence(**overrides):
    base = {
        "new_severe_defects": 0,
        "brackets_ok": True,
        "contamination_confirmed": False,
        "hash_or_permission_bypass": False,
        "consistency_regressed": False,
        "duplicate_patch_committed": False,
        "notes_all_passed": True,
        "warnings_or_errors_count": 0,
        "export_ok": True,
        "coverage_complete": True,
        "sample_complete": True,
        "reviewers_complete": True,
        "manual_review_complete": True,
        "usage_complete": True,
        "required_strata_observed": True,
        "feature_triggered": True,
        "a_archived_score15": "8.78",
        "a_current_score15": "8.76",
        "a_new_severe_defect": False,
        "b_score15": "8.75",
        "independent_mean_delta": "0.02",
        "independent_lower_p05": "-0.07",
        "e2e_prose_delta": "-0.03",
        "strata_deltas": {
            "regular": "0.01",
            "outlier": "-0.02",
            "semantics": "0.00",
            "fluency": "0.03",
        },
        "replicates": [
            {
                "replicate_id": "r1",
                "tokens_a": 2000000,
                "tokens_b": 1400000,
                "e2e_seconds_b": 3100,
                "quota_wait_seconds": 120,
                "abnormal_fallback_tokens_a": 180000,
            },
            {
                "replicate_id": "r2",
                "tokens_a": 1950000,
                "tokens_b": 1380000,
                "e2e_seconds_b": 3000,
            },
            {
                "replicate_id": "r3",
                "tokens_a": 2050000,
                "tokens_b": 1420000,
                "e2e_seconds_b": 3200,
            },
        ],
    }
    base.update(overrides)
    return base


def test_evaluate_evidence_precedence_and_no_auto_promote():
    ok = evaluate_evidence(_valid_evidence())
    assert ok["verdict"] == "READY_FOR_REVIEW"
    assert ok["auto_promote"] is False
    assert ok["default_remains"] == "A"
    assert ok["quota_wait_seconds_reported_separately"] == 120.0
    assert ok["sensitivity_median_gain_excluding_abnormal_fallback"] is not None

    # Caller override flags forbidden
    with pytest.raises(ValueError, match="forbidden"):
        evaluate_evidence(_valid_evidence(**{"pass": True}))

    # Confirmed new severe defect overrides huge cost savings
    reg = evaluate_evidence(_valid_evidence(new_severe_defects=1))
    assert reg["verdict"] == "REGRESSION"

    # Negative independent mean within margin -> INCONCLUSIVE (not REGRESSION)
    inc_neg = evaluate_evidence(
        _valid_evidence(independent_mean_delta="-0.02", independent_lower_p05="-0.08")
    )
    assert inc_neg["verdict"] == "INCONCLUSIVE"
    assert "independent_mean_negative_within_margin" in inc_neg["inconclusive_reasons"]

    # Duplicate replicate ID -> INCONCLUSIVE
    ev_dup = _valid_evidence()
    ev_dup["replicates"] = [
        ev_dup["replicates"][0],
        ev_dup["replicates"][0],
        ev_dup["replicates"][2],
    ]
    assert evaluate_evidence(ev_dup)["verdict"] == "INCONCLUSIVE"

    # A/A drift -> INCONCLUSIVE
    assert (
        evaluate_evidence(_valid_evidence(a_current_score15="8.60"))["verdict"]
        == "INCONCLUSIVE"
    )

    # Missing manual review / usage / coverage -> INCONCLUSIVE
    for field in ("manual_review_complete", "usage_complete", "coverage_complete"):
        assert (
            evaluate_evidence(_valid_evidence(**{field: False}))["verdict"]
            == "INCONCLUSIVE"
        )
    assert Decimal("8.70") == Decimal("8.7")
