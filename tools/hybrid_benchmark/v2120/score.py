"""Unrounded §9 acceptance thresholds, ratio-of-sums aggregation, and mode selection."""

from __future__ import annotations

import math
from typing import Any


def _finite(val: Any) -> bool:
    return (
        not isinstance(val, bool)
        and isinstance(val, (int, float))
        and math.isfinite(float(val))
    )


def ratio_of_sums(numerators: list[float], denominators: list[float]) -> float | None:
    """Compute exact sum(numerators) / sum(denominators) (never average of ratios)."""
    if not numerators or not denominators:
        return None
    if not all(_finite(x) for x in numerators) or not all(
        _finite(y) for y in denominators
    ):
        return None
    den = math.fsum(float(y) for y in denominators)
    if den <= 0:
        return None
    return math.fsum(float(x) for x in numerators) / den


def passes(metrics: dict[str, Any]) -> bool:
    """Evaluate mandatory §9 gates strictly without rounding."""
    if not isinstance(metrics, dict):
        return False
    if metrics.get("complete") is not True:
        return False
    if int(metrics.get("unknown_usage", 0)) != 0:
        return False
    if metrics.get("local_status") in ("local_failed", "not_measured"):
        return False
    for key in ("local", "hybrid", "agy", "cost_ratio", "throughput_ratio"):
        if not _finite(metrics.get(key)):
            return False
    for key in ("failed_notes", "qa_errors", "brackets_failed"):
        if int(metrics.get(key, 0)) != 0:
            return False
    err_count = int(metrics.get("errors", 0))
    raw_agy_err = metrics.get("agy_errors")
    allowed_errors = (
        int(raw_agy_err)
        if isinstance(raw_agy_err, int)
        and not isinstance(raw_agy_err, bool)
        and raw_agy_err >= 0
        else 0
    )
    if err_count < 0 or err_count > allowed_errors:
        return False

    local = float(metrics["local"])
    hybrid = float(metrics["hybrid"])
    agy = float(metrics["agy"])
    cost_ratio = float(metrics["cost_ratio"])
    throughput_ratio = float(metrics["throughput_ratio"])

    return (
        7.5 <= local <= 10.0
        and 8.0 <= hybrid <= 10.0
        and agy <= 10.0
        and (agy - hybrid) <= 1.0
        and cost_ratio <= 0.15
        and throughput_ratio >= 0.90
    )


def cost_only_miss(metrics: dict[str, Any]) -> bool:
    """Return True if ONLY cost_ratio exceeds 0.15 (eligible for opt-in warning only)."""
    if passes(metrics):
        return False
    return passes({**metrics, "cost_ratio": 0.15})


def choose_qa_mode(selective: dict[str, Any], full: dict[str, Any]) -> str:
    """Select winning QA mode on dev per §8 priority order (exact tie -> selective)."""
    sel_ok = passes(selective)
    full_ok = passes(full)
    if sel_ok and not full_ok:
        return "selective"
    if full_ok and not sel_ok:
        return "full"
    if not sel_ok and not full_ok:
        return "none"

    def _rank(m: dict[str, Any]) -> tuple[Any, ...]:
        return (
            int(m.get("prerepair_serious_leaks", 0)),
            -float(m["hybrid"]),
            float(m["cost_ratio"]),
            -float(m["throughput_ratio"]),
        )

    sr = _rank(selective)
    fr = _rank(full)
    if sr <= fr:
        return "selective"
    return "full"


def release_decision(
    group_metrics: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Compute main_45_pass and continuous_open eligibility without cross-book averaging."""
    required_main = ("dev", "eval", "cross")
    main_ok = True
    cost_only = True
    failures: dict[str, str] = {}

    for group in required_main:
        m = group_metrics.get(group)
        if not isinstance(m, dict):
            main_ok = False
            cost_only = False
            failures[group] = "missing"
            continue
        # Cross books routed to agy waive ONLY easy perf/quality gates if all 4 artifacts valid.
        if group == "cross" and isinstance(m.get("books"), dict):
            books_map = m["books"]
            if not books_map:
                main_ok = False
                cost_only = False
                failures["cross"] = "missing"
                continue
            for b_slug, b_m in sorted(books_map.items()):
                f_key = f"cross:{b_slug}"
                if not isinstance(b_m, dict):
                    main_ok = False
                    cost_only = False
                    failures[f_key] = "missing"
                    continue
                if b_m.get("router_choice") == "agy":
                    if b_m.get("local_status") in (
                        "local_failed",
                        "not_measured",
                    ) or not b_m.get("complete"):
                        main_ok = False
                        cost_only = False
                        failures[f_key] = str(b_m.get("local_status") or "incomplete")
                    continue
                if not passes(b_m):
                    main_ok = False
                    if cost_only_miss(b_m):
                        failures[f_key] = "cost_ratio"
                    else:
                        cost_only = False
                        failures[f_key] = "gate_failed"
            continue
        if group == "cross" and m.get("router_choice") == "agy":
            if m.get("local_status") in ("local_failed", "not_measured") or not m.get(
                "complete"
            ):
                main_ok = False
                cost_only = False
                failures[group] = str(m.get("local_status") or "incomplete")
            continue
        if not passes(m):
            main_ok = False
            if cost_only_miss(m):
                failures[group] = "cost_ratio"
            else:
                cost_only = False
                failures[group] = "gate_failed"

    cont = group_metrics.get("continuous")
    full_pass = bool(main_ok and isinstance(cont, dict) and passes(cont))
    return {
        "main_45_pass": main_ok,
        "can_open_continuous": main_ok,
        "cost_only_opt_in": (not main_ok) and cost_only and bool(failures),
        "full_acceptance": full_pass,
        "failures": failures,
    }
