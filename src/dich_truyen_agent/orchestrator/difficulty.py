"""Deterministic CPU difficulty calibration and book-level scoring for v2.12."""

from __future__ import annotations

from hashlib import sha256
import json
import math
from statistics import median
from typing import Any

from dich_truyen_agent.orchestrator.difficulty_features import (
    FEATURE_VERSION,
    GROUP_ORDER,
    GROUP_SIGNALS,
)

SUPPORTED_FEATURE_VERSIONS: tuple[str, ...] = (
    "v2120-features-v2",
    "v2130-features-v1",
)
GROUP_WEIGHTS: dict[str, int] = {
    "classical": 25,
    "sentence_structure": 20,
    "entities": 15,
    "dialogue": 15,
    "length": 10,
    "subject_omission": 10,
    "special_structure": 5,
}
CORE_GROUPS: frozenset[str] = frozenset({"classical", "sentence_structure"})
EASY_THRESHOLD = 30.0
HARD_THRESHOLD = 70.0
MIN_PROSE_CHAPTERS = 20
MIN_COVERAGE = 0.70
MIN_QUARTILE_AGREEMENT = 3


def _canonical_digest(payload: dict[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "digest"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(raw.encode("utf-8")).hexdigest()


def _quartile_index(idx: int, total: int) -> int:
    if total <= 0:
        return 0
    return min(3, (idx * 4) // total)


def _split_quartiles(windows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    buckets: list[list[dict[str, Any]]] = [[], [], [], []]
    n = len(windows)
    for idx, win in enumerate(windows):
        buckets[_quartile_index(idx, n)].append(win)
    return buckets


def _signal_values(windows: list[dict[str, Any]], signal: str) -> list[float]:
    out: list[float] = []
    for win in windows:
        if win.get("prose_count", 0) <= 0:
            continue
        val = (win.get("features") or {}).get(signal)
        if val is not None and isinstance(val, (int, float)) and math.isfinite(val):
            out.append(float(val))
    return out


def _weighted_signal_quantile(
    windows: list[dict[str, Any]], signal: str, q: float
) -> float:
    pairs: list[tuple[float, int]] = []
    for win in windows:
        w = int(win.get("prose_count", 0))
        if w <= 0:
            continue
        val = (win.get("features") or {}).get(signal)
        if val is not None and isinstance(val, (int, float)) and math.isfinite(val):
            pairs.append((float(val), w))
    if not pairs:
        return 0.0
    return weighted_quantile(pairs, q)


def weighted_quantile(pairs: list[tuple[float, int]], q: float) -> float:
    """Return the first value whose cumulative weight meets or exceeds q * total."""
    valid = [(float(v), int(w)) for v, w in pairs if w > 0 and math.isfinite(v)]
    if not valid:
        raise ValueError("weighted_quantile requires positive weights")
    valid.sort(key=lambda item: item[0])
    total = sum(w for _, w in valid)
    threshold = total * q
    cumulative = 0
    for value, weight in valid:
        cumulative += weight
        if cumulative >= threshold:
            return value
    return valid[-1][0]


def route_score(
    median_val: float,
    p90: float,
    peak: float,
    count: int,
    coverage: float,
    core: bool,
) -> str:
    """Map aggregate difficulty stats to 'easy', 'hard', or 'uncertain'."""
    if not core:
        return "uncertain"
    if coverage < MIN_COVERAGE:
        return "uncertain"
    if count < MIN_PROSE_CHAPTERS:
        return "uncertain"
    score = 0.7 * float(median_val) + 0.3 * float(p90)
    if score <= EASY_THRESHOLD:
        if float(peak) >= HARD_THRESHOLD:
            return "uncertain"
        return "easy"
    if score >= HARD_THRESHOLD:
        return "hard"
    return "uncertain"


def fit_anchors(
    easy: list[dict[str, Any]],
    hard: list[dict[str, Any]],
    *,
    min_quartile_agreement: int = MIN_QUARTILE_AGREEMENT,
) -> dict[str, Any]:
    """Fit monotonic E/H anchors from easy and hard anchor feature windows."""
    easy_q = _split_quartiles(easy)
    hard_q = _split_quartiles(hard)

    kept_signals: dict[str, dict[str, Any]] = {}
    dropped_signals: dict[str, str] = {}

    for group in GROUP_ORDER:
        for signal in GROUP_SIGNALS[group]:
            e_vals = _signal_values(easy, signal)
            h_vals = _signal_values(hard, signal)
            if not e_vals or not h_vals:
                dropped_signals[signal] = "missing_anchor_values"
                continue
            e_med = float(median(e_vals))
            h_med = float(median(h_vals))
            if not (h_med > e_med):
                dropped_signals[signal] = (
                    "equal_anchors" if h_med == e_med else "non_monotonic_overall"
                )
                continue
            agreements = 0
            comparable = 0
            for q in range(4):
                eq = _signal_values(easy_q[q], signal)
                hq = _signal_values(hard_q[q], signal)
                if not eq or not hq:
                    continue
                comparable += 1
                if float(median(hq)) > float(median(eq)):
                    agreements += 1
            if (
                comparable < min_quartile_agreement
                or agreements < min_quartile_agreement
            ):
                dropped_signals[signal] = (
                    f"quartile_agreement_{agreements}_of_{comparable}"
                )
                continue
            kept_signals[signal] = {
                "group": group,
                "easy": e_med,
                "hard": h_med,
                "quartile_agreements": agreements,
                "quartile_comparable": comparable,
            }

    dropped_groups = [
        g
        for g in GROUP_ORDER
        if not any(info["group"] == g for info in kept_signals.values())
    ]

    easy_p90_dots = _weighted_signal_quantile(easy, "transliteration_dots_per_1k", 0.90)
    hard_p90_dots = _weighted_signal_quantile(hard, "transliteration_dots_per_1k", 0.90)
    max_p90_dots = max(easy_p90_dots, hard_p90_dots)
    easy_med_foreign = _weighted_signal_quantile(easy, "foreign_entities_per_1k", 0.50)
    hard_med_foreign = _weighted_signal_quantile(hard, "foreign_entities_per_1k", 0.50)
    max_med_foreign = max(easy_med_foreign, hard_med_foreign)
    ood_thresholds = {
        "transliteration_dots_median": max(0.35, 2.0 * max_p90_dots),
        "transliteration_dots_p90": max(0.50, 3.0 * max_p90_dots),
        "foreign_entities_median": max(4.50, 2.0 * max_med_foreign),
    }

    artifact: dict[str, Any] = {
        "feature_version": FEATURE_VERSION,
        "group_weights": dict(GROUP_WEIGHTS),
        "thresholds": {
            "easy": EASY_THRESHOLD,
            "hard": HARD_THRESHOLD,
            "min_prose_chapters": MIN_PROSE_CHAPTERS,
            "min_coverage": MIN_COVERAGE,
        },
        "signals": kept_signals,
        "dropped_signals": dropped_signals,
        "dropped_groups": dropped_groups,
        "ood_thresholds": ood_thresholds,
    }
    artifact["digest"] = _canonical_digest(artifact)
    return artifact


def verify_anchors(anchors: dict[str, Any]) -> None:
    """Validate anchor digest and feature version before scoring."""
    if not isinstance(anchors, dict):
        raise ValueError("anchors must be a mapping")
    expected = anchors.get("digest")
    if not expected or expected != _canonical_digest(anchors):
        raise ValueError("stale or corrupted calibration anchors digest")
    if anchors.get("feature_version") not in SUPPORTED_FEATURE_VERSIONS:
        raise ValueError(
            f"feature_version mismatch: expected one of {SUPPORTED_FEATURE_VERSIONS!r}, got {anchors.get('feature_version')!r}"
        )


def _score_window(
    win: dict[str, Any], signals: dict[str, dict[str, Any]], weights: dict[str, int]
) -> tuple[float | None, list[str]]:
    by_group: dict[str, list[float]] = {}
    feats = win.get("features") or {}
    for sig, info in signals.items():
        raw_val = feats.get(sig)
        if (
            raw_val is None
            or not isinstance(raw_val, (int, float))
            or not math.isfinite(raw_val)
        ):
            continue
        e = float(info["easy"])
        h = float(info["hard"])
        if h <= e:
            continue
        clipped = min(1.0, max(0.0, (float(raw_val) - e) / (h - e)))
        by_group.setdefault(info["group"], []).append(100.0 * clipped)
    if not by_group:
        return None, []
    total_w = sum(weights.get(g, 0) for g in by_group)
    if total_w <= 0:
        return None, []
    score = (
        sum((sum(vals) / len(vals)) * weights.get(g, 0) for g, vals in by_group.items())
        / total_w
    )
    return score, sorted(by_group)


def classify(windows: list[dict[str, Any]], anchors: dict[str, Any]) -> dict[str, Any]:
    """Score and classify a book from content-free feature windows."""
    verify_anchors(anchors)
    signals = anchors.get("signals") or {}
    weights = anchors.get("group_weights") or GROUP_WEIGHTS
    total_possible_weight = sum(weights.values()) or 100

    anchors_fv = anchors["feature_version"]
    for win in windows:
        wv = win.get("feature_version")
        if wv is not None and wv != anchors_fv:
            if not (
                anchors_fv == "v2120-features-v2" and wv in SUPPORTED_FEATURE_VERSIONS
            ):
                raise ValueError(
                    f"window feature_version {wv!r} does not match anchors {anchors_fv!r}"
                )

    scored_pairs: list[tuple[float, int]] = []
    peak_candidates: list[float] = []
    observed_groups: set[str] = set()
    quartile_buckets: list[list[tuple[float, int]]] = [[], [], [], []]
    prose_total = 0
    n_win = len(windows)

    for idx, win in enumerate(windows):
        prose_count = int(win.get("prose_count", 0))
        if prose_count <= 0:
            continue
        prose_total += prose_count
        w_score, groups = _score_window(win, signals, weights)
        if w_score is None:
            continue
        observed_groups.update(groups)
        scored_pairs.append((w_score, prose_count))
        # Do not let a lone length-only window trigger a hard peak.
        if any(g != "length" for g in groups):
            peak_candidates.append(w_score)
        quartile_buckets[_quartile_index(idx, n_win)].append((w_score, prose_count))

    available_weight = sum(weights.get(g, 0) for g in observed_groups)
    coverage = available_weight / total_possible_weight
    core = any(g in CORE_GROUPS for g in observed_groups)

    reasons: list[str] = []
    if not core:
        reasons.append("missing_core_signals")
    if coverage < MIN_COVERAGE:
        reasons.append("low_group_coverage")
    if prose_total < MIN_PROSE_CHAPTERS:
        reasons.append("insufficient_prose_chapters")

    quartile_stats: list[dict[str, Any]] = []
    for q in range(4):
        bucket = quartile_buckets[q]
        if bucket:
            quartile_stats.append(
                {
                    "quartile": q,
                    "prose_count": sum(w for _, w in bucket),
                    "median": weighted_quantile(bucket, 0.5),
                    "p90": weighted_quantile(bucket, 0.9),
                }
            )
        else:
            quartile_stats.append(
                {"quartile": q, "prose_count": 0, "median": None, "p90": None}
            )

    if not scored_pairs:
        return {
            "score": None,
            "median": None,
            "p90": None,
            "peak": None,
            "prose_count": prose_total,
            "coverage": 0.0,
            "core_present": False,
            "label": "uncertain",
            "reasons": reasons or ["no_scorable_windows"],
            "quartiles": quartile_stats,
            "digest": anchors["digest"],
        }

    med = weighted_quantile(scored_pairs, 0.5)
    p90 = weighted_quantile(scored_pairs, 0.9)
    peak = max(peak_candidates) if peak_candidates else 0.0
    score = 0.7 * med + 0.3 * p90
    label = route_score(med, p90, peak, prose_total, coverage, core)
    if label == "uncertain" and score <= EASY_THRESHOLD and peak >= HARD_THRESHOLD:
        reasons.append("high_window_peak")
    elif label == "uncertain" and not reasons:
        reasons.append("score_in_middle_band")

    ood_thresholds = anchors.get("ood_thresholds")
    dots_med = _weighted_signal_quantile(windows, "transliteration_dots_per_1k", 0.50)
    dots_p90 = _weighted_signal_quantile(windows, "transliteration_dots_per_1k", 0.90)
    foreign_med = _weighted_signal_quantile(windows, "foreign_entities_per_1k", 0.50)
    ood_reasons: list[str] = []
    if label == "easy" and isinstance(ood_thresholds, dict):
        if dots_med >= float(
            ood_thresholds.get("transliteration_dots_median", math.inf)
        ) or dots_p90 >= float(
            ood_thresholds.get("transliteration_dots_p90", math.inf)
        ):
            ood_reasons.append("transliteration_dots")
            reasons.append("ood_transliteration")
        if foreign_med >= float(
            ood_thresholds.get("foreign_entities_median", math.inf)
        ):
            ood_reasons.append("foreign_entities")
            reasons.append("ood_foreign_entities")
        if ood_reasons:
            label = "uncertain"

    ood_info = {
        "triggered": bool(ood_reasons),
        "reasons": ood_reasons,
        "metrics": {
            "transliteration_dots_median": dots_med,
            "transliteration_dots_p90": dots_p90,
            "foreign_entities_median": foreign_med,
        },
        "thresholds": dict(ood_thresholds)
        if isinstance(ood_thresholds, dict)
        else None,
    }

    return {
        "score": score,
        "median": med,
        "p90": p90,
        "peak": peak,
        "prose_count": prose_total,
        "coverage": coverage,
        "core_present": core,
        "label": label,
        "reasons": reasons,
        "quartiles": quartile_stats,
        "digest": anchors["digest"],
        "ood": ood_info,
    }


def leave_one_quartile_out(
    easy: list[dict[str, Any]],
    hard: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Evaluate anchor stability by holding out each quartile in turn."""
    easy_q = _split_quartiles(easy)
    hard_q = _split_quartiles(hard)
    folds: list[dict[str, Any]] = []
    for held in range(4):
        train_e = [w for q in range(4) if q != held for w in easy_q[q]]
        train_h = [w for q in range(4) if q != held for w in hard_q[q]]
        test_e = easy_q[held]
        test_h = hard_q[held]
        if not train_e or not train_h or not test_e or not test_h:
            folds.append({"quartile": held, "status": "skipped_empty"})
            continue
        fold_anchors = fit_anchors(train_e, train_h, min_quartile_agreement=2)
        easy_res = classify(test_e, fold_anchors)
        hard_res = classify(test_h, fold_anchors)
        folds.append(
            {
                "quartile": held,
                "status": "ok",
                "easy_score": easy_res["score"],
                "hard_score": hard_res["score"],
                "separated": (
                    easy_res["score"] is not None
                    and hard_res["score"] is not None
                    and hard_res["score"] > easy_res["score"]
                ),
            }
        )
    return folds
