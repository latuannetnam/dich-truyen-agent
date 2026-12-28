"""Pure book-routing decisions and sequential probe evaluation for v2.12."""

from __future__ import annotations

import math
import re
from typing import Any

from dich_truyen_agent.orchestrator.routing_store import RoutingStore
from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars

MAX_PROBE_CHAPTERS = 5
MIN_PROBE_PROSE = 3
MAX_SOURCE_SAMPLE_CJK = 800
PROBE_LOCAL_MIN = 7.5
PROBE_HYBRID_MIN = 8.0

_SENTENCE_END_RE = re.compile(r"(?<=[。！？!?…])(?:[”’」』\"'》）\)\]]*)")
_PENDING_STATUSES: frozenset[str] = frozenset({"paused", "quota_wait_5h"})


def probe_ids(next_id: int, last_id: int, seed: int = 3) -> list[int]:
    """Return up to five contiguous chapter IDs after the configured seed window."""
    if last_id < next_id:
        return []
    start = max(int(next_id), int(seed) + 1)
    if start > int(last_id):
        return []
    end = min(int(last_id), start + MAX_PROBE_CHAPTERS - 1)
    return list(range(start, end + 1))


def _trim_at_sentence_boundary(text: str, max_cjk: int = MAX_SOURCE_SAMPLE_CJK) -> str:
    if count_cjk_chars(text) <= max_cjk:
        return text
    out: list[str] = []
    used = 0
    pos = 0
    for m in _SENTENCE_END_RE.finditer(text):
        seg = text[pos : m.end()]
        seg_cjk = count_cjk_chars(seg)
        if used + seg_cjk > max_cjk:
            break
        out.append(seg)
        used += seg_cjk
        pos = m.end()
    if out:
        return "".join(out).strip()
    # Single very long sentence: truncate by CJK budget safely
    chars: list[str] = []
    seen_cjk = 0
    for ch in text:
        if count_cjk_chars(ch) > 0:
            if seen_cjk >= max_cjk:
                break
            seen_cjk += 1
        chars.append(ch)
    return "".join(chars).strip()


def select_source_samples(
    chapters: list[tuple[int, str]],
    *,
    hardest_chapter_id: int | None = None,
    max_cjk: int = MAX_SOURCE_SAMPLE_CJK,
) -> list[dict[str, Any]]:
    """Select up to three distinct regions (start, middle, hardest), each <= max_cjk."""
    if not chapters:
        return []
    ordered = sorted(chapters, key=lambda item: item[0])
    chosen_ids: list[int] = []
    by_id = {cid: txt for cid, txt in ordered}

    candidates = [ordered[0][0], ordered[len(ordered) // 2][0]]
    if hardest_chapter_id is not None and hardest_chapter_id in by_id:
        candidates.append(hardest_chapter_id)
    else:
        candidates.append(ordered[-1][0])

    for cid in candidates:
        if cid not in chosen_ids:
            chosen_ids.append(cid)
        if len(chosen_ids) == 3:
            break

    return [
        {
            "sample_id": f"src-{cid}",
            "chapter_id": cid,
            "excerpt": _trim_at_sentence_boundary(by_id[cid], max_cjk=max_cjk),
        }
        for cid in chosen_ids
    ]


def _is_finite_score(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def evaluate_probe_results(probe: list[dict[str, Any]]) -> dict[str, Any]:
    """Apply strict §4.3 thresholds without rounding."""
    if not probe:
        return {"status": "pending", "passed": False, "reason": "no_probe_results"}

    prose_local: list[float] = []
    prose_hybrid: list[float] = []
    note_failures = 0
    final_errors = 0

    for item in probe:
        st = item.get("status")
        if st in _PENDING_STATUSES:
            return {"status": "pending", "passed": False, "reason": f"probe_{st}"}
        if st not in (None, "ok"):
            return {
                "status": "decided",
                "passed": False,
                "reason": f"probe_item_{st}",
                "prose_count": len(prose_local),
            }
        if item.get("is_note"):
            if not item.get("note_passed", False):
                note_failures += 1
            final_errors += int(item.get("final_errors", 0))
            continue

        loc = item.get("local_score")
        hyb = item.get("hybrid_score")
        if not _is_finite_score(loc) or not _is_finite_score(hyb):
            return {
                "status": "decided",
                "passed": False,
                "reason": "missing_or_invalid_probe_score",
                "prose_count": len(prose_local),
            }
        prose_local.append(float(loc))
        prose_hybrid.append(float(hyb))
        final_errors += int(item.get("final_errors", 0))

    if len(prose_local) < MIN_PROBE_PROSE:
        return {
            "status": "decided",
            "passed": False,
            "reason": "insufficient_probe_prose",
            "prose_count": len(prose_local),
            "note_failures": note_failures,
            "final_errors": final_errors,
        }

    local_mean = sum(prose_local) / len(prose_local)
    hybrid_mean = sum(prose_hybrid) / len(prose_hybrid)
    passed = (
        local_mean >= PROBE_LOCAL_MIN
        and hybrid_mean >= PROBE_HYBRID_MIN
        and final_errors == 0
        and note_failures == 0
    )
    reason = "probe_passed" if passed else "probe_below_threshold"
    if not passed:
        if final_errors > 0:
            reason = "probe_final_errors"
        elif note_failures > 0:
            reason = "probe_note_failed"
        elif local_mean < PROBE_LOCAL_MIN:
            reason = "probe_local_below_7_5"
        elif hybrid_mean < PROBE_HYBRID_MIN:
            reason = "probe_hybrid_below_8_0"

    return {
        "status": "decided",
        "passed": passed,
        "reason": reason,
        "prose_count": len(prose_local),
        "local_mean": local_mean,
        "hybrid_mean": hybrid_mean,
        "note_failures": note_failures,
        "final_errors": final_errors,
    }


def select_route(
    summary: dict[str, Any],
    source_review: dict[str, Any] | None,
    probe: list[dict[str, Any]],
) -> str:
    """Return 'hybrid', 'agy', or pending stage ('source_review' / 'probe')."""
    label = summary.get("label")
    if label == "easy":
        return "hybrid"
    if label == "hard":
        return "agy"

    if source_review is None:
        return "source_review"
    rev_status = source_review.get("status")
    if rev_status in _PENDING_STATUSES:
        return "source_review"
    if rev_status in ("blocked", "error"):
        return "agy"

    rev_body = source_review.get("result", source_review)
    if rev_body.get("insufficient_data"):
        return "agy"
    if rev_body.get("label") == "hard" and rev_body.get("confidence") == "high":
        return "agy"

    if not probe:
        return "probe"
    verdict = evaluate_probe_results(probe)
    if verdict["status"] == "pending":
        return "probe"
    return "hybrid" if verdict["passed"] else "agy"


def record_route_decision(
    store: RoutingStore,
    scope: str,
    *,
    route: str,
    reason: str,
    seed_completed: list[int] | None = None,
    difficulty_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist routing verdict before official bulk translation starts."""
    if route not in ("agy", "hybrid"):
        raise ValueError(f"cannot persist non-final route {route!r}")
    updates: dict[str, Any] = {
        "effective_engine": route,
        "route_decision": {"route": route, "reason": reason},
    }
    if seed_completed is not None:
        updates["seed_completed"] = sorted({int(c) for c in seed_completed})
    if difficulty_summary is not None:
        updates["difficulty_summary"] = difficulty_summary
    return store.update_scope_state(scope, updates)
