"""Throughput, active-interval union, usage reconciliation, and operational gate checks."""

from __future__ import annotations

from collections import defaultdict
from math import ceil, isfinite
from typing import Any

from .evidence import merge_intervals, rescued_cjk_union

USAGE_CATEGORIES: tuple[str, ...] = (
    "model",
    "mining",
    "retry",
    "qa",
    "pass2",
    "rescue",
    "monitor",
    "grading",
)


def speed(cjk: float, seconds: float) -> float:
    """Compute completed unique source CJK chars per active hour."""
    if not all(isfinite(x) and x > 0 for x in (cjk, seconds)):
        raise ValueError("incomplete duration")
    return 3600.0 * cjk / seconds


def operational(
    t: float,
    g: float,
    tokens_t: float,
    tokens_g: float,
    tokens_a: float,
    rescue_t: float,
    rescue_g: float,
) -> bool:
    """Evaluate the three conjunctive operational criteria on identical machine & scope."""
    data = (t, g, tokens_t, tokens_g, tokens_a, rescue_t, rescue_g)
    if not all(isfinite(x) and x >= 0 for x in data) or min(t, g, tokens_a) == 0:
        raise ValueError("invalid denominator")
    if max(rescue_t, rescue_g) > 1:
        raise ValueError("invalid rescue share")
    return (
        t / g >= 0.90
        and (tokens_t / tokens_a <= 0.15 or tokens_t <= tokens_g)
        and rescue_t <= rescue_g
    )


def _subtract_intervals(
    base: list[tuple[float, float]], excluded: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    if not base or not excluded:
        return base
    out: list[tuple[float, float]] = []
    for b_lo, b_hi in base:
        cur_lo = b_lo
        for e_lo, e_hi in excluded:
            if e_hi <= cur_lo:
                continue
            if e_lo >= b_hi:
                break
            if e_lo > cur_lo:
                out.append((cur_lo, e_lo))
            cur_lo = max(cur_lo, e_hi)
            if cur_lo >= b_hi:
                break
        if cur_lo < b_hi:
            out.append((cur_lo, b_hi))
    return out


def _merge_float_intervals(
    intervals: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    valid = sorted(
        (float(lo), float(hi))
        for lo, hi in intervals
        if isfinite(lo) and isfinite(hi) and float(hi) > float(lo)
    )
    if not valid:
        return []
    merged: list[tuple[float, float]] = [valid[0]]
    for lo, hi in valid[1:]:
        p_lo, p_hi = merged[-1]
        if lo <= p_hi:
            merged[-1] = (p_lo, max(p_hi, hi))
        else:
            merged.append((lo, hi))
    return merged


def active_seconds_union(
    intervals: list[tuple[float, float]],
    *,
    excluded_intervals: list[tuple[float, float]] = (),
) -> float:
    """Measure non-overlapping union of active monotonic intervals minus excluded waits."""
    merged = _merge_float_intervals(list(intervals))
    ex = _merge_float_intervals(list(excluded_intervals))
    effective = _subtract_intervals(merged, ex)
    return sum(hi - lo for lo, hi in effective)


def reconcile_usage(
    telemetry: list[dict[str, Any]],
    ledger_results: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Reconcile orchestrator telemetry against ledger rows by invocation ID without cache double-count."""
    by_category: dict[str, int] = defaultdict(int)
    seen_ids: set[str] = set()
    unknown_ids: list[str] = []
    mismatched_ids: list[str] = []
    total_operational = 0
    total_grading = 0

    for item in telemetry:
        inv_id = str(item.get("invocation_id") or "")
        if not inv_id:
            raise ValueError("telemetry row missing invocation_id")
        if inv_id in seen_ids:
            continue
        seen_ids.add(inv_id)
        if item.get("unknown_usage"):
            unknown_ids.append(inv_id)
            continue
        category = str(item.get("category") or "model")
        if category not in USAGE_CATEGORIES:
            raise ValueError(f"unknown usage category: {category!r}")
        # Never add cached_tokens on top of total_tokens (or input+output).
        if "total_tokens" in item and item["total_tokens"] is not None:
            tokens = int(item["total_tokens"])
        else:
            tokens = int(item.get("input_tokens") or 0) + int(
                item.get("output_tokens") or 0
            )
        if tokens < 0:
            raise ValueError("negative token count")
        led = ledger_results.get(inv_id)
        if led is not None:
            if led.get("unknown_usage"):
                unknown_ids.append(inv_id)
                continue
            led_tokens = int(led.get("tokens") or 0)
            if led_tokens != tokens:
                mismatched_ids.append(inv_id)
                continue
        by_category[category] += tokens
        if category == "grading":
            total_grading += tokens
        else:
            total_operational += tokens

    for inv_id, led in ledger_results.items():
        if inv_id not in seen_ids:
            if led.get("unknown_usage"):
                unknown_ids.append(inv_id)
            else:
                mismatched_ids.append(inv_id)

    return {
        "operational_tokens": total_operational,
        "grading_tokens": total_grading,
        "by_category": {k: by_category.get(k, 0) for k in USAGE_CATEGORIES},
        "unknown_usage_ids": sorted(set(unknown_ids)),
        "mismatched_ids": sorted(set(mismatched_ids)),
    }


def rescued_share_union(chapters: list[dict[str, Any]]) -> float:
    """Compute unique rescued CJK / total unique source CJK across chapters."""
    total_cjk = 0
    rescued_cjk = 0
    for ch in chapters:
        raw_text = str(ch.get("raw_text") or "")
        spans = list(ch.get("rescued_spans") or [])
        ch_total = int(ch.get("raw_cjk") or 0)
        if ch_total <= 0:
            raise ValueError("chapter raw_cjk must be positive")
        total_cjk += ch_total
        if spans:
            rescued_cjk += rescued_cjk_union(raw_text, merge_intervals(spans))
    if total_cjk == 0:
        raise ValueError("invalid denominator")
    return rescued_cjk / total_cjk


def evaluate_operational_gate(
    *,
    t_speed: float,
    g_speed: float,
    tokens_t: int,
    tokens_g: int,
    tokens_a: int,
    rescue_t: float,
    rescue_g: float,
    unknown_usage: bool = False,
    oom_events: int = 0,
    unresolved_errors: int = 0,
    coverage_complete: bool = True,
) -> dict[str, Any]:
    """Check operational blockers BEFORE calling operational()."""
    blockers: list[str] = []
    if unknown_usage:
        blockers.append("unknown_usage")
    if oom_events > 0:
        blockers.append("oom")
    if unresolved_errors > 0:
        blockers.append("unresolved_errors")
    if not coverage_complete:
        blockers.append("incomplete_coverage")
    if blockers:
        return {"passed": False, "status": "blocked", "blockers": blockers}
    passed = operational(
        t_speed, g_speed, tokens_t, tokens_g, tokens_a, rescue_t, rescue_g
    )
    return {
        "passed": passed,
        "status": "pass" if passed else "fail",
        "blockers": [],
        "cost_ratio_t_to_a": tokens_t / tokens_a,
        "cost_ratio_g_to_a": tokens_g / tokens_a,
        "cost_passed_via_g_only": tokens_t / tokens_a > 0.15 and tokens_t <= tokens_g,
        "throughput_ratio_t_to_g": t_speed / g_speed,
        "rescue_t": rescue_t,
        "rescue_g": rescue_g,
    }


def latency_percentiles(durations: list[float]) -> dict[str, float | str]:
    """Compute nearest-rank p50 and p95 seconds/chapter (or not_measured if empty)."""
    valid = sorted(float(d) for d in durations if isfinite(d) and float(d) > 0)
    if not valid:
        return {"p50": "not_measured", "p95": "not_measured"}
    p50 = valid[ceil(0.50 * len(valid)) - 1]
    p95 = valid[ceil(0.95 * len(valid)) - 1]
    return {"p50": p50, "p95": p95}


def memory_record(
    *,
    peak_ram_mb: float | None = None,
    vram_dedicated_mb: float | None = None,
    vram_shared_mb: float | None = None,
    swap_delta_mb: float | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    """Record machine memory stats with explicit source or 'not_measured'."""

    def _val(v: float | None) -> float | str:
        return float(v) if (v is not None and isfinite(v)) else "not_measured"

    return {
        "peak_ram_mb": _val(peak_ram_mb),
        "vram_dedicated_mb": _val(vram_dedicated_mb),
        "vram_shared_mb": _val(vram_shared_mb),
        "swap_delta_mb": _val(swap_delta_mb),
        "source": source or "not_measured",
    }
