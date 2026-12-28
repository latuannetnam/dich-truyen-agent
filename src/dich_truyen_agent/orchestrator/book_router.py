"""Pure book-routing decisions and sequential probe evaluation for v2.12."""

from __future__ import annotations

import math
from pathlib import Path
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


def resolve_translation_route(
    state: dict[str, Any],
    config: Any,
    ctx: dict[str, Any],
) -> dict[str, Any]:
    """Resolve effective translation engine, honoring pending confirmations and epoch locks.

    Never starts llama-server for hard/agy routes, and blocks ``auto`` if no verified
    calibration artifact/loader is available.
    """
    store: RoutingStore = ctx["store"]
    scope = str(ctx.get("scope_digest") or "")
    loaded = store.load(scope)
    ws = state.get("workspace_root")
    ws_lock = (
        RoutingStore.load_workspace_lock(ws, scope)
        if ws and scope
        else {"locked_engine": None, "epoch": 0}
    )

    epoch = max(int(loaded.get("epoch", 0)), int(ws_lock.get("epoch", 0)))
    locked_engine = loaded.get("locked_engine") or ws_lock.get("locked_engine")
    requested = str(
        getattr(config, "requested_engine", None) or getattr(config, "engine", "agy")
    )
    override = ctx.get("resume_override")
    override_profile = ctx.get("resume_override_profile")
    active_override = loaded["state"].get("active_override")
    streak = int(loaded.get("streak", 0))
    audit_count = int(loaded.get("audit_count", 0))

    # 1. Always finish any pending confirmation boundary BEFORE applying overrides.
    pending_conf = loaded.get("confirmation_pending")
    if pending_conf is not None and pending_conf.get("verdict") is None:
        finish_fn = ctx.get("finish_confirmation_boundary")
        if callable(finish_fn):
            fin = finish_fn(pending_conf)
            if isinstance(fin, dict) and fin.get("status") in (
                "paused",
                "quota_wait_5h",
                "blocked",
                "error",
            ):
                return {
                    "status": fin["status"],
                    "error_code": fin.get("error_code"),
                    "effective_engine": None,
                    "routing_phase": "confirmation_pending",
                    "routing_epoch": epoch,
                    "streak": streak,
                    "audit_count": audit_count,
                }
            if isinstance(fin, dict) and fin.get("should_lock"):
                locked_engine = "agy"
            elif isinstance(fin, dict):
                streak = int(fin.get("new_streak", streak))
            store.update_scope_state(
                scope,
                {
                    "confirmation_pending": {**pending_conf, "verdict": fin},
                    "locked_engine": locked_engine,
                    "streak": streak,
                },
            )
        else:
            return {
                "status": "paused",
                "error_code": "confirmation_pending",
                "effective_engine": None,
                "routing_phase": "confirmation_pending",
                "routing_epoch": epoch,
            }

    # 2. Apply explicit resume override after boundary recovery (epoch-guarded).
    if override in ("agy", "hybrid"):
        same_override = (
            active_override == override
            and override_profile is None
            and loaded.get("effective_engine") == override
        )
        if override == "hybrid" and not same_override:
            # Explicit --engine hybrid exits an agy lock in a NEW epoch with reset counters.
            epoch += 1
            locked_engine = None
            streak = 0
            audit_count = 0
            selected_profile = override_profile or loaded["state"].get(
                "hybrid_quality_profile", "easy"
            )
            store.update_scope_state(
                scope,
                {
                    "epoch": epoch,
                    "locked_engine": None,
                    "effective_engine": "hybrid",
                    "streak": 0,
                    "audit_count": 0,
                    "active_override": "hybrid",
                    "hybrid_quality_profile": selected_profile,
                },
            )
            return {
                "status": "ok",
                "effective_engine": "hybrid",
                "hybrid_quality_profile": selected_profile,
                "routing_phase": "override_hybrid",
                "routing_epoch": epoch,
                "streak": streak,
                "audit_count": audit_count,
                "start_llama": True,
            }
        if override == "agy":
            store.update_scope_state(
                scope,
                {
                    "effective_engine": "agy",
                    "active_override": "agy",
                },
            )
            return {
                "status": "ok",
                "effective_engine": "agy",
                "routing_phase": "override_agy",
                "routing_epoch": epoch,
                "streak": streak,
                "audit_count": audit_count,
                "start_llama": False,
            }

    # 3. Cross-run agy lock cannot be cleared by plain resume or --engine auto.
    if locked_engine == "agy":
        return {
            "status": "ok",
            "effective_engine": "agy",
            "routing_phase": "locked_agy",
            "routing_epoch": epoch,
            "streak": streak,
            "audit_count": audit_count,
            "start_llama": False,
        }

    # 4. Non-auto explicit engines preserve existing behavior directly.
    if requested != "auto":
        return {
            "status": "ok",
            "effective_engine": requested,
            "routing_phase": f"explicit_{requested}",
            "routing_epoch": epoch,
            "streak": streak,
            "audit_count": audit_count,
            "start_llama": requested == "hybrid",
        }

    # 5. Return already-persisted route decision on resume.
    saved_eff = loaded.get("effective_engine")
    if saved_eff in ("agy", "hybrid"):
        return {
            "status": "ok",
            "effective_engine": saved_eff,
            "routing_phase": "resumed_route",
            "routing_epoch": epoch,
            "streak": streak,
            "audit_count": audit_count,
            "start_llama": saved_eff == "hybrid",
        }

    # 6. Auto routing requires a verified calibration loader/artifact.
    loader = ctx.get("load_calibration")
    anchors: dict[str, Any] | None = None
    if callable(loader):
        cal_res = loader()
        if isinstance(cal_res, dict) and cal_res.get("status") == "missing":
            cal_res = None
        anchors = cal_res
    else:
        from dich_truyen_agent.orchestrator.calibration import (
            load_calibration,
            resolve_calibration_from_env,
        )

        cal_path, cal_digest = resolve_calibration_from_env(
            resume=bool(loaded.get("policy_digest")),
            saved_policy={
                "difficulty_calibration_path": getattr(
                    config, "difficulty_calibration_path", None
                ),
                "difficulty_calibration_digest": getattr(
                    config, "difficulty_calibration_digest", None
                ),
            },
        )
        if cal_path and cal_digest:
            loaded_cal = load_calibration(Path(cal_path), cal_digest)
            anchors = loaded_cal.get("anchors")
    if not anchors:
        return {
            "status": "blocked",
            "error_code": "missing_calibration",
            "error_message": "Auto routing requires a verified difficulty calibration artifact",
            "effective_engine": None,
            "routing_phase": "calibration_missing",
            "routing_epoch": epoch,
            "start_llama": False,
        }

    # Classify source windows (injected summary or extract+classify callback).
    summary = ctx.get("difficulty_summary")
    if summary is None and callable(ctx.get("classify_source")):
        summary = ctx["classify_source"](anchors)
    if not isinstance(summary, dict):
        return {
            "status": "blocked",
            "error_code": "missing_difficulty_summary",
            "effective_engine": None,
            "routing_phase": "classify",
            "routing_epoch": epoch,
            "start_llama": False,
        }

    source_review = ctx.get("source_review")
    probe_results = list(ctx.get("probe_results") or [])
    decision = select_route(summary, source_review, probe_results)

    if decision == "source_review":
        review_fn = ctx.get("run_source_review")
        if callable(review_fn):
            source_review = review_fn(summary)
            if isinstance(source_review, dict) and source_review.get("status") in (
                "paused",
                "quota_wait_5h",
            ):
                return {
                    "status": source_review["status"],
                    "error_code": source_review.get("error_code"),
                    "effective_engine": None,
                    "routing_phase": "source_review",
                    "routing_epoch": epoch,
                    "start_llama": False,
                }
            decision = select_route(summary, source_review, probe_results)

    if decision == "probe":
        # Run missing sequential seeds FIRST before cloning for isolated probe.
        seed_target = int(getattr(config, "seed_chapters", 3))
        seed_done = list(loaded.get("seed_completed") or [])
        run_seed_fn = ctx.get("run_seed")
        if seed_target > 0 and len(seed_done) < seed_target and callable(run_seed_fn):
            for sid in range(1, seed_target + 1):
                if sid in seed_done:
                    continue
                s_res = run_seed_fn(sid)
                if isinstance(s_res, dict) and s_res.get("status") in (
                    "paused",
                    "quota_wait_5h",
                    "blocked",
                    "error",
                ):
                    store.update_scope_state(scope, {"seed_completed": seed_done})
                    return {
                        "status": s_res["status"],
                        "error_code": s_res.get("error_code"),
                        "effective_engine": None,
                        "routing_phase": "seed",
                        "routing_epoch": epoch,
                        "seed_completed": seed_done,
                        "start_llama": False,
                    }
                seed_done.append(sid)
            store.update_scope_state(scope, {"seed_completed": seed_done})

        probe_fn = ctx.get("run_probe")
        if callable(probe_fn):
            next_id = int(ctx.get("next_chapter_id") or (max(seed_done, default=0) + 1))
            last_id = int(ctx.get("last_chapter_id") or next_id)
            pids = probe_ids(next_id, last_id, seed_target)
            probe_results = list(probe_fn(pids))
            if any(
                isinstance(p, dict) and p.get("status") in ("paused", "quota_wait_5h")
                for p in probe_results
            ):
                p_st = next(
                    p["status"]
                    for p in probe_results
                    if p.get("status") in ("paused", "quota_wait_5h")
                )
                return {
                    "status": p_st,
                    "effective_engine": None,
                    "routing_phase": "probe",
                    "routing_epoch": epoch,
                    "seed_completed": seed_done,
                    "start_llama": False,
                }
            decision = select_route(summary, source_review, probe_results)

    if decision not in ("agy", "hybrid"):
        return {
            "status": "paused",
            "error_code": f"awaiting_{decision}",
            "effective_engine": None,
            "routing_phase": decision,
            "routing_epoch": epoch,
            "start_llama": False,
        }

    record_route_decision(
        store,
        scope,
        route=decision,
        reason=f"auto_{summary.get('label', 'unknown')}",
        difficulty_summary=summary,
    )
    return {
        "status": "ok",
        "effective_engine": decision,
        "routing_phase": f"routed_{decision}",
        "routing_epoch": epoch,
        "streak": streak,
        "audit_count": audit_count,
        "start_llama": decision == "hybrid",
    }
