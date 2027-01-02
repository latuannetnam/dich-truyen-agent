"""Quality-before-cost decision engine for v2133 Reader-First experiments."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from math import isfinite
from statistics import median
from typing import Any, Literal

Verdict = Literal["REGRESSION", "INCONCLUSIVE", "QUALITY_ONLY", "READY_FOR_REVIEW"]

_FORBIDDEN_OVERRIDES = frozenset(
    {"pass", "passed", "quality", "regression", "promote", "set_default"}
)
_FLOOR = Decimal("-0.10")
_SCORE_15_MIN = Decimal("8.70")
_TOKEN_BUDGET = 1_450_000
_TIME_BUDGET_SECONDS = 3300
_MIN_MEDIAN_SAVING = Fraction(15, 100)


def _dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return dec if dec.is_finite() else None


def decide(
    regression: bool,
    complete: bool,
    quality: bool,
    pairs: Sequence[tuple[int, int, float]],
) -> Verdict:
    """Enforce precedence: REGRESSION > INCONCLUSIVE > QUALITY_ONLY > READY_FOR_REVIEW."""
    if regression:
        return "REGRESSION"
    if not complete or not quality or len(pairs) != 3:
        return "INCONCLUSIVE"
    if any(
        type(a) is not int
        or type(b) is not int
        or min(a, b) <= 0
        or isinstance(s, bool)
        or not isfinite(s)
        or s <= 0
        for a, b, s in pairs
    ):
        return "INCONCLUSIVE"
    gains = [Fraction(a - b, a) for a, b, _ in pairs]
    cost = (
        median(b for _, b, _ in pairs) <= _TOKEN_BUDGET
        and median(s for _, _, s in pairs) <= _TIME_BUDGET_SECONDS
        and sum(x > 0 for x in gains) >= 2
        and median(gains) >= _MIN_MEDIAN_SAVING
    )
    return "READY_FOR_REVIEW" if cost else "QUALITY_ONLY"


def meets_scores(
    scores15: Sequence[Any],
    independent: Sequence[Any],
    e2e: Any,
    strata: Sequence[Any],
) -> bool:
    """Check simultaneous numeric thresholds using exact finite Decimal arithmetic."""
    if len(scores15) != 3 or len(independent) != 2 or not strata:
        return False
    b = _dec(scores15[0])
    archived = _dec(scores15[1])
    current = _dec(scores15[2])
    delta = _dec(independent[0])
    lower = _dec(independent[1])
    e2e_delta = _dec(e2e)
    parsed_strata = [_dec(x) for x in strata]
    if any(
        v is None
        for v in (b, archived, current, delta, lower, e2e_delta, *parsed_strata)
    ):
        return False
    assert (
        b is not None
        and archived is not None
        and current is not None
        and delta is not None
        and lower is not None
        and e2e_delta is not None
    )
    return (
        b >= _SCORE_15_MIN
        and min(b - archived, b - current) >= _FLOOR
        and delta >= Decimal(0)
        and lower >= _FLOOR
        and e2e_delta >= _FLOOR
        and all(v is not None and v >= _FLOOR for v in parsed_strata)
    )


def evaluate_evidence(evidence: Mapping[str, Any]) -> dict[str, Any]:
    """Aggregate raw verified evidence and emit a non-promoting verdict."""
    forbidden = sorted(_FORBIDDEN_OVERRIDES.intersection(evidence))
    if forbidden:
        raise ValueError(f"caller override flags forbidden: {forbidden}")

    regression_reasons: list[str] = []
    inconclusive_reasons: list[str] = []

    # 1. Hard confirmed regression signals (§7.3 / §9.1)
    if evidence.get("new_severe_defects", 0) > 0:
        regression_reasons.append("new_severe_defect")
    if evidence.get("brackets_ok") is False:
        regression_reasons.append("bracket_failure")
    if evidence.get("contamination_confirmed") is True:
        regression_reasons.append("history_contamination")
    if evidence.get("hash_or_permission_bypass") is True:
        regression_reasons.append("integrity_or_permission_bypass")
    if evidence.get("consistency_regressed") is True:
        regression_reasons.append("terminology_consistency_regression")
    if evidence.get("duplicate_patch_committed") is True:
        regression_reasons.append("duplicate_patch_commit")
    if evidence.get("notes_all_passed") is False:
        regression_reasons.append("author_note_failed")
    if evidence.get("warnings_or_errors_count", 0) > 0:
        regression_reasons.append("long_tang_warnings_or_errors")
    if evidence.get("export_ok") is False:
        regression_reasons.append("export_verification_failed")
    if evidence.get("coverage_complete") is False:
        inconclusive_reasons.append("coverage_incomplete")

    # 2. Sample completeness, review, usage, and A/A drift checks
    if evidence.get("sample_complete") is not True:
        inconclusive_reasons.append("insufficient_sample")
    if evidence.get("reviewers_complete") is not True:
        inconclusive_reasons.append("missing_reviewer_or_adjudication")
    if evidence.get("manual_review_complete") is not True:
        inconclusive_reasons.append("manual_blind_review_incomplete")
    if evidence.get("usage_complete") is not True:
        inconclusive_reasons.append("usage_unknown")
    if evidence.get("required_strata_observed") is not True:
        inconclusive_reasons.append("required_stratum_unobserved")
    if evidence.get("feature_triggered") is not True:
        inconclusive_reasons.append("feature_not_triggered")

    a_archived = _dec(evidence.get("a_archived_score15"))
    a_current = _dec(evidence.get("a_current_score15"))
    if (
        a_archived is None
        or a_current is None
        or (a_current - a_archived) < _FLOOR
        or evidence.get("a_new_severe_defect") is True
    ):
        inconclusive_reasons.append("baseline_a_drift")

    # 3. Numeric quality thresholds (including axes inside strata)
    b15 = _dec(evidence.get("b_score15"))
    ind_delta = _dec(evidence.get("independent_mean_delta"))
    ind_lower = _dec(evidence.get("independent_lower_p05"))
    e2e_delta = _dec(evidence.get("e2e_prose_delta"))
    strata_map = evidence.get("strata_deltas")
    strata_values: list[Any] = (
        list(strata_map.values()) if isinstance(strata_map, Mapping) else []
    )
    scores_valid = (
        b15 is not None
        and a_archived is not None
        and a_current is not None
        and ind_delta is not None
        and ind_lower is not None
        and e2e_delta is not None
        and bool(strata_values)
        and all(_dec(v) is not None for v in strata_values)
    )
    quality_ok = False
    if not scores_valid:
        inconclusive_reasons.append("missing_score_metrics")
    else:
        assert (
            b15 is not None
            and a_archived is not None
            and a_current is not None
            and ind_delta is not None
            and ind_lower is not None
            and e2e_delta is not None
        )
        if b15 < _SCORE_15_MIN:
            regression_reasons.append("score15_below_8_70")
        if (b15 - a_archived) < _FLOOR or (b15 - a_current) < _FLOOR:
            regression_reasons.append("score15_drop_exceeds_margin")
        if ind_lower < _FLOOR:
            regression_reasons.append("independent_lower_below_margin")
        if e2e_delta < _FLOOR:
            regression_reasons.append("e2e_prose_drop_exceeds_margin")
        if any(_dec(v) < _FLOOR for v in strata_values):  # type: ignore[operator]
            regression_reasons.append("stratum_or_axis_drop_exceeds_margin")
        if ind_delta < Decimal(0) and ind_lower >= _FLOOR:
            inconclusive_reasons.append("independent_mean_negative_within_margin")
        quality_ok = meets_scores(
            (b15, a_archived, a_current),
            (ind_delta, ind_lower),
            e2e_delta,
            strata_values,
        )

    # 4. Unique 3-replicate cost pairs (full inclusive totals including retries)
    raw_pairs = list(evidence.get("replicates") or [])
    seen_ids: set[str] = set()
    cost_pairs: list[tuple[int, int, float]] = []
    quota_wait_total = 0.0
    sensitivity_pairs: list[tuple[int, int]] = []
    for row in raw_pairs:
        if not isinstance(row, Mapping):
            inconclusive_reasons.append("malformed_replicate")
            continue
        rep_id = str(row.get("replicate_id") or "")
        if not rep_id or rep_id in seen_ids:
            inconclusive_reasons.append("duplicate_or_missing_replicate_id")
            continue
        seen_ids.add(rep_id)
        if row.get("outage") is True or row.get("model_changed") is True:
            inconclusive_reasons.append("invalidated_replicate_pair")
            continue
        quota_wait_total += float(row.get("quota_wait_seconds") or 0.0)
        ta = row.get("tokens_a")
        tb = row.get("tokens_b")
        eb = row.get("e2e_seconds_b")
        cost_pairs.append((ta, tb, eb))  # type: ignore[arg-type]
        fa = row.get("abnormal_fallback_tokens_a", 0)
        fb = row.get("abnormal_fallback_tokens_b", 0)
        if (
            type(ta) is int
            and type(tb) is int
            and type(fa) is int
            and type(fb) is int
            and ta - fa > 0
            and tb - fb > 0
        ):
            sensitivity_pairs.append((ta - fa, tb - fb))

    complete = not inconclusive_reasons and evidence.get("notes_all_passed") is True
    complete = complete and evidence.get("brackets_ok") is True
    complete = complete and evidence.get("export_ok") is True
    complete = complete and evidence.get("coverage_complete") is True
    complete = complete and evidence.get("consistency_regressed") is False
    complete = complete and evidence.get("contamination_confirmed") is False
    complete = complete and evidence.get("hash_or_permission_bypass") is False
    complete = complete and evidence.get("duplicate_patch_committed") is False

    verdict = decide(bool(regression_reasons), complete, quality_ok, cost_pairs)

    sensitivity_median_gain: float | None = None
    if len(sensitivity_pairs) == 3:
        sensitivity_median_gain = float(
            median(Fraction(a - b, a) for a, b in sensitivity_pairs)
        )

    return {
        "verdict": verdict,
        "auto_promote": False,
        "default_remains": "A",
        "regression_reasons": regression_reasons,
        "inconclusive_reasons": inconclusive_reasons,
        "quota_wait_seconds_reported_separately": quota_wait_total,
        "sensitivity_median_gain_excluding_abnormal_fallback": sensitivity_median_gain,
    }
