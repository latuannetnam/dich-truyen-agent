"""Exact boundary rules distinguishing non-inferiority, equivalence, and Gate 1-4 decisions."""

from __future__ import annotations

from decimal import Decimal
from math import isfinite
from typing import Any

MARGIN_L = Decimal("0.20")
MARGIN_H = Decimal("0.15")
MARGIN_MEANING = Decimal("0.20")
MARGIN_FLUENCY = Decimal("0.30")


def _dec(value: int | float | str | Decimal) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float) and not isfinite(value):
        raise ValueError("non-finite score")
    return Decimal(str(value))


def pilot(delta: float, repeated: bool, used_retry: bool) -> str:
    """Gate 1 Long Tang screening decision from mean delta L."""
    if not isfinite(delta) or repeated or _dec(delta) < Decimal("-0.70"):
        return "stop"
    if _dec(delta) < Decimal("-0.30"):
        return "stop" if used_retry else "dev_once"
    return "pass"


def verdict(local: tuple[float, float], final: tuple[float, float]) -> str:
    """Classify coupled 95% CIs into uncertain, equivalent, or noninferior."""
    pairs = ((local, 0.20), (final, 0.15))
    if any(not (isfinite(lo) and isfinite(hi) and lo <= hi) for (lo, hi), _ in pairs):
        raise ValueError("invalid interval")
    if any(_dec(lo) < -_dec(margin) for (lo, hi), margin in pairs):
        return "uncertain"
    if all(_dec(hi) <= _dec(margin) for (lo, hi), margin in pairs):
        return "equivalent"
    return "noninferior"


def evaluate_gate1_pilot(
    *,
    local_outputs_g: int,
    local_outputs_t: int,
    graded_pairs: int,
    delta_l: float | str | Decimal,
    errors_t: int,
    errors_g: int,
    repeated_omission_or_role_chapters: int,
    used_retry: bool,
    hypothesis: str | None = None,
) -> dict[str, Any]:
    """Evaluate Gate 1 pilot completeness, severe error guard, and single dev_once rule."""
    if local_outputs_g != 17 or local_outputs_t != 17 or graded_pairs != 5:
        return {
            "status": "incomplete",
            "decision": "incomplete",
            "reason": "missing_pilot_outputs",
        }
    repeated = repeated_omission_or_role_chapters >= 2
    if errors_t > errors_g or repeated:
        return {
            "status": "fail",
            "decision": "stop",
            "reason": "severe_error_increase"
            if errors_t > errors_g
            else "repeated_severe_defect",
        }
    dec = pilot(float(_dec(delta_l)), repeated, used_retry)
    if dec == "dev_once":
        return {
            "status": "dev_once",
            "decision": "dev_once",
            "requires_new_manifest_and_pilot": True,
            "hypothesis": hypothesis,
        }
    return {
        "status": "pass" if dec == "pass" else "fail",
        "decision": dec,
        "requires_new_manifest_and_pilot": False,
    }


def _check_stage_thresholds(
    stage_name: str,
    stage: dict[str, Any],
    margin: Decimal,
) -> list[str]:
    reasons: list[str] = []
    if _dec(stage["mean_delta"]) < -margin:
        reasons.append(f"{stage_name}_mean_below_margin")
    axis = stage.get("axis_deltas")
    if axis is None or len(axis) != 5:
        reasons.append(f"{stage_name}_missing_axis_deltas")
    else:
        if _dec(axis[0]) < -MARGIN_MEANING:
            reasons.append(f"{stage_name}_meaning_below_margin")
        if _dec(axis[1]) < -MARGIN_FLUENCY:
            reasons.append(f"{stage_name}_fluency_below_margin")
    if int(stage["errors_t"]) > int(stage["errors_g"]):
        reasons.append(f"{stage_name}_severe_errors_increased")
    return reasons


def evaluate_gate2_local(
    summary: dict[str, Any],
    *,
    eligible: int = 45,
    paired: int | None = None,
) -> dict[str, Any]:
    """Evaluate Gate 2 local 45 (interval stays pending until Gate 3 completes)."""
    if summary.get("status") != "ok":
        return {
            "status": "incomplete",
            "interval": "pending",
            "reasons": ["missing_pairs"],
        }
    if paired is not None and paired != eligible:
        return {
            "status": "incomplete",
            "interval": "pending",
            "reasons": ["incomplete_coverage"],
        }
    reasons = _check_stage_thresholds("L", summary["L"], MARGIN_L)
    if reasons:
        return {"status": "fail", "interval": "pending", "reasons": reasons}
    return {"status": "pass", "interval": "pending", "reasons": []}


def _leave_one_book_out_flips(stage: dict[str, Any], margin: Decimal) -> list[str]:
    flips: list[str] = []
    for book, val in (stage.get("leave_one_book_out") or {}).items():
        if _dec(val) < -margin:
            flips.append(book)
    return sorted(flips)


def evaluate_gate3_hybrid(
    summary: dict[str, Any],
    *,
    operational_result: dict[str, Any],
    t_h_note_failures: int = 0,
    t_h_qa_failures: int = 0,
    t_h_bracket_failures: int = 0,
    route_switched_to_agy: bool = False,
) -> dict[str, Any]:
    """Evaluate Gate 3 hybrid 45 and decide whether Windows continuous 40 may open."""
    if (
        summary.get("status") != "ok"
        or summary.get("ci_L") is None
        or summary.get("ci_H") is None
    ):
        return {
            "status": "incomplete",
            "verdict": "incomplete",
            "unlocks_continuous": False,
            "reasons": ["missing_pairs_or_ci"],
        }

    reasons = [
        *_check_stage_thresholds("L", summary["L"], MARGIN_L),
        *_check_stage_thresholds("H", summary["H"], MARGIN_H),
    ]
    if t_h_note_failures > 0:
        reasons.append("t_h_note_failure")
    if t_h_qa_failures > 0:
        reasons.append("t_h_qa_failure")
    if t_h_bracket_failures > 0:
        reasons.append("t_h_bracket_failure")
    if reasons:
        return {
            "status": "fail",
            "verdict": "fail",
            "unlocks_continuous": False,
            "reasons": reasons,
        }

    ci_l = tuple(summary["ci_L"])
    ci_h = tuple(summary["ci_H"])
    v = verdict(ci_l, ci_h)
    blockers: list[str] = []
    if v == "uncertain":
        blockers.append("ci_crosses_lower_margin")
    flips_l = _leave_one_book_out_flips(summary["L"], MARGIN_L)
    flips_h = _leave_one_book_out_flips(summary["H"], MARGIN_H)
    if flips_l or flips_h:
        blockers.append("leave_one_book_out_flip")
    if not operational_result.get("passed"):
        blockers.append(f"operational_{operational_result.get('status', 'fail')}")
    if route_switched_to_agy:
        blockers.append("route_switched_to_agy")

    superior_stages = []
    if _dec(ci_l[0]) > 0:
        superior_stages.append("L")
    if _dec(ci_h[0]) > 0:
        superior_stages.append("H")

    passed = not blockers
    return {
        "status": "pass"
        if passed
        else ("uncertain" if v == "uncertain" else "blocked"),
        "verdict": v,
        "unlocks_continuous": passed,
        "superior_stages": superior_stages,
        "leave_one_book_out_flips": {"L": flips_l, "H": flips_h},
        "reasons": blockers,
    }


def historical_reference(
    *,
    local_score: float,
    hybrid_score: float,
    agy_score: float,
    errors_h: int,
    errors_a: int,
) -> dict[str, Any]:
    """Record comparison against historical v2.12 reference thresholds (separate from verdict)."""
    return {
        "reference_only": True,
        "local_ge_7_5": _dec(local_score) >= Decimal("7.5"),
        "hybrid_ge_8_0": _dec(hybrid_score) >= Decimal("8.0"),
        "gap_a_minus_h_le_1_0": (_dec(agy_score) - _dec(hybrid_score))
        <= Decimal("1.0"),
        "errors_h_le_a": int(errors_h) <= int(errors_a),
    }


def evaluate_gate4_continuous(
    *,
    count: int,
    delta_l: float,
    delta_h: float,
    errors_l_t: int,
    errors_l_g: int,
    errors_h_t: int,
    errors_h_g: int,
    operational_result: dict[str, Any],
    route_switched_to_agy: bool = False,
) -> dict[str, Any]:
    """Evaluate standalone 40-chapter continuous gate without pooling into 45-ch CI."""
    if count != 40:
        return {"status": "incomplete", "reasons": ["incomplete_40_sequence"]}
    reasons: list[str] = []
    if route_switched_to_agy:
        reasons.append("route_switched_to_agy")
    if _dec(delta_l) < -MARGIN_L:
        reasons.append("L_mean_below_margin")
    if _dec(delta_h) < -MARGIN_H:
        reasons.append("H_mean_below_margin")
    if errors_l_t > errors_l_g:
        reasons.append("L_severe_errors_increased")
    if errors_h_t > errors_h_g:
        reasons.append("H_severe_errors_increased")
    if not operational_result.get("passed"):
        reasons.append(f"operational_{operational_result.get('status', 'fail')}")
    return {
        "status": "pass" if not reasons else "fail",
        "pooled_with_45": False,
        "reasons": reasons,
    }
