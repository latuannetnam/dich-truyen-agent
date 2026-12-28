"""Periodic quality monitoring and 2-fail confirmation protocol for easy-v1."""

from __future__ import annotations

from hashlib import sha256
from typing import Any

from dich_truyen_agent.orchestrator.routing_store import make_op_key
from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars

AUDIT_INTERVAL = 20
PASS_SCORE_THRESHOLD = 8.0
MAX_CONFIRMATION_CJK = 400


def sample_indexes(n: int) -> tuple[int, int, int]:
    """Return floor indices at 1/6, 3/6, and 5/6 of an eligible list of length n."""
    if n < 3:
        raise ValueError(f"sample_indexes requires n >= 3, got {n}")
    return (n // 6, (n * 3) // 6, (n * 5) // 6)


def advance(streak: int, passed: bool, failures: int | None) -> tuple[int, bool]:
    """Update consecutive failure streak and return (new_streak, should_lock_agy).

    ``failures=None`` is reserved strictly for genuine ``insufficient_samples``.
    Technical errors and quota pauses must never be passed as ``None`` here.
    """
    if passed:
        return (0, False)
    if streak <= 0:
        return (1, False)
    if failures is None:
        return (1, False)
    if failures >= 2:
        return (2, True)
    return (0, False)


def _center_passage(
    raw: str, vi: str, max_cjk: int = MAX_CONFIRMATION_CJK
) -> dict[str, Any] | None:
    """Pick the centered continuous prose region <= max_cjk CJK chars (preferring earlier on tie)."""
    s_lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip()]
    t_lines = [ln.strip() for ln in (vi or "").splitlines() if ln.strip()]
    if not s_lines or not t_lines or len(s_lines) != len(t_lines):
        # Fallback: single centered block if small enough
        total_cjk = count_cjk_chars(raw)
        if 0 < total_cjk <= max_cjk and vi.strip():
            return {
                "source_excerpt": raw.strip(),
                "target_excerpt": vi.strip(),
                "source_offset": (0, len(raw)),
                "target_offset": (0, len(vi)),
                "source_hash": sha256(raw.encode("utf-8")).hexdigest(),
                "target_hash": sha256(vi.encode("utf-8")).hexdigest(),
            }
        return None
    mid = (len(s_lines) - 1) // 2
    if count_cjk_chars(s_lines[mid]) > max_cjk:
        return None
    lo = hi = mid
    used = count_cjk_chars(s_lines[mid])
    while True:
        expanded = False
        if lo > 0 and used + count_cjk_chars(s_lines[lo - 1]) <= max_cjk:
            lo -= 1
            used += count_cjk_chars(s_lines[lo])
            expanded = True
        if hi + 1 < len(s_lines) and used + count_cjk_chars(s_lines[hi + 1]) <= max_cjk:
            hi += 1
            used += count_cjk_chars(s_lines[hi])
            expanded = True
        if not expanded:
            break
    src_seg = "\n".join(s_lines[lo : hi + 1])
    tgt_seg = "\n".join(t_lines[lo : hi + 1])
    return {
        "source_excerpt": src_seg,
        "target_excerpt": tgt_seg,
        "source_offset": (lo, hi + 1),
        "target_offset": (lo, hi + 1),
        "source_hash": sha256(src_seg.encode("utf-8")).hexdigest(),
        "target_hash": sha256(tgt_seg.encode("utf-8")).hexdigest(),
    }


def select_confirmation_passages(
    between: list[dict[str, Any]],
    prior: list[dict[str, Any]],
    *,
    max_cjk: int = MAX_CONFIRMATION_CJK,
) -> list[dict[str, Any]] | None:
    """Select three eligible passages per §6, topping up from prior window if short."""

    def _eligible(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in items:
            if item.get("is_note") or item.get("agy_replaced"):
                continue
            passage = item.get("passage") or _center_passage(
                str(item.get("raw") or ""), str(item.get("vi") or ""), max_cjk=max_cjk
            )
            if passage is None:
                continue
            out.append({**item, "passage": passage})
        return out

    elig_between = sorted(_eligible(between), key=lambda x: int(x["chapter_id"]))
    if len(elig_between) >= 3:
        idxs = sample_indexes(len(elig_between))
        return [elig_between[i] for i in idxs]

    elig_prior = sorted(
        _eligible(prior), key=lambda x: int(x["chapter_id"]), reverse=True
    )
    combined = list(elig_between)
    need = 3 - len(combined)
    combined.extend(elig_prior[:need])
    if len(combined) < 3:
        return None
    return combined


def _verdict_passed(
    verdict: dict[str, Any], *, is_note: bool, local_failed: bool
) -> bool:
    if local_failed:
        return False
    if is_note:
        return (
            bool(verdict.get("note_passed", False))
            and int(verdict.get("errors", 0)) == 0
        )
    score = verdict.get("score")
    if not isinstance(score, (int, float)) or isinstance(score, bool):
        return False
    if float(score) < PASS_SCORE_THRESHOLD:
        return False
    if int(verdict.get("errors", 0)) > 0:
        return False
    if verdict.get("brackets_ok") is False:
        return False
    return True


def _record_confirmed_passage_findings(
    store: Any, scope: str, passages: list[dict[str, Any]]
) -> int:
    if store is None or not scope:
        return 0
    recorded = 0
    for item in passages:
        if item.get("passed", True):
            continue
        has_serious = bool(item.get("errors", 0)) or item.get("brackets_ok") is False
        sev = "error" if has_serious else "warning"
        code = (
            "confirmation_serious_defect" if has_serious else "confirmation_low_score"
        )
        store.record_finding(
            scope_digest=scope,
            chapter_id=int(item["chapter_id"]),
            content_hash=str(item.get("target_hash") or ""),
            source_hash=item.get("source_hash"),
            severity=sev,
            reason_code=code,
            payload={
                "source_offset": item.get("source_offset"),
                "score": item.get("score"),
                "errors": int(item.get("errors", 0)),
                "brackets_ok": item.get("brackets_ok", True),
            },
        )
        recorded += 1
    return recorded


def monitor(
    candidate: dict[str, Any],
    state: dict[str, Any],
    ctx: dict[str, Any],
) -> dict[str, Any]:
    """Audit every 20th official easy chapter and confirm degradation on 2nd consecutive fail."""
    chapter_id = int(candidate["chapter_id"])
    streak = int(state.get("streak", 0))
    count = int(state.get("official_count", 0))
    is_official = bool(candidate.get("official", True))
    is_note = bool(candidate.get("is_note", False))
    local_failed = bool(candidate.get("local_failed", False))
    already_rescued = bool(candidate.get("already_rescued", False))
    store = ctx.get("store")
    scope = str(ctx.get("scope_digest") or "")
    epoch = int(ctx.get("epoch", 0))
    pending_override = state.get("pending_override")

    if not is_official:
        return {
            "status": "ok",
            "audit_triggered": False,
            "official_count": count,
            "streak": streak,
            "new_streak": streak,
            "should_lock": False,
            "confirmation_pending": state.get("confirmation_pending"),
            "pending_override": pending_override,
            "findings_recorded": 0,
            "candidate": candidate,
        }

    # Resume existing confirmation_pending without calling monitor audit twice.
    existing_pending = state.get("confirmation_pending")
    if (
        existing_pending
        and int(existing_pending.get("boundary_chapter", -1)) == chapter_id
    ):
        original_passed = False
        rescued = bool(existing_pending.get("rescued", already_rescued))
        new_count = count
        if existing_pending.get("verdict") is not None:
            verdict_data = existing_pending["verdict"]
            failures = verdict_data.get("failures")
            new_streak, should_lock = advance(streak, False, failures)
            return {
                "status": "ok",
                "audit_triggered": True,
                "original_passed": False,
                "rescued": rescued,
                "official_count": new_count,
                "new_streak": new_streak,
                "should_lock": should_lock,
                "next_engine": "agy" if should_lock else "hybrid",
                "confirmation_pending": existing_pending,
                "pending_override": pending_override,
                "findings_recorded": int(verdict_data.get("findings_recorded", 0)),
                "candidate": candidate,
            }
        # Otherwise fall through directly to confirmation call using saved samples.
        samples_to_confirm = existing_pending["samples"]
        first_fail_ch = existing_pending.get("first_fail_chapter")
    else:
        new_count = count + 1
        if new_count % AUDIT_INTERVAL != 0:
            return {
                "status": "ok",
                "audit_triggered": False,
                "official_count": new_count,
                "streak": streak,
                "new_streak": streak,
                "should_lock": False,
                "confirmation_pending": None,
                "pending_override": pending_override,
                "findings_recorded": 0,
                "candidate": candidate,
            }
        audit_fn = ctx.get("monitor_audit")
        if not callable(audit_fn):
            return {
                "status": "error",
                "error_code": "missing_monitor_audit",
                "audit_triggered": True,
                "official_count": new_count,
                "new_streak": streak,
                "should_lock": False,
                "candidate": candidate,
            }
        audit_resp = audit_fn(candidate)
        if isinstance(audit_resp, dict) and audit_resp.get("status") in (
            "paused",
            "quota_wait_5h",
        ):
            return {
                "status": audit_resp["status"],
                "error_code": audit_resp.get("error_code"),
                "audit_triggered": True,
                "official_count": count,
                "new_streak": streak,
                "should_lock": False,
                "pending_override": pending_override,
                "candidate": candidate,
            }
        if not isinstance(audit_resp, dict) or audit_resp.get("status") != "ok":
            return {
                "status": "error",
                "error_code": "monitor_audit_failed",
                "audit_triggered": True,
                "official_count": count,
                "new_streak": streak,
                "should_lock": False,
                "candidate": candidate,
            }

        verdict = audit_resp.get("result") or {}
        original_passed = _verdict_passed(
            verdict, is_note=is_note, local_failed=local_failed
        )
        rescued = already_rescued

        if original_passed:
            new_streak, should_lock = advance(streak, True, None)
            return {
                "status": "ok",
                "audit_triggered": True,
                "original_passed": True,
                "rescued": rescued,
                "official_count": new_count,
                "new_streak": new_streak,
                "should_lock": False,
                "next_engine": "hybrid",
                "confirmation_pending": None,
                "pending_override": pending_override,
                "findings_recorded": 0,
                "candidate": candidate,
            }

        # Rescue failed milestone once (skip if already rescued cleanly by agy)
        rescue_fn = ctx.get("monitor_rescue")
        if not already_rescued and callable(rescue_fn):
            rescue_resp = rescue_fn(candidate)
            if isinstance(rescue_resp, dict) and rescue_resp.get("status") in (
                "paused",
                "quota_wait_5h",
            ):
                return {
                    "status": rescue_resp["status"],
                    "error_code": rescue_resp.get("error_code"),
                    "audit_triggered": True,
                    "original_passed": False,
                    "official_count": count,
                    "new_streak": streak,
                    "should_lock": False,
                    "candidate": candidate,
                }
            if isinstance(rescue_resp, dict) and rescue_resp.get("status") == "ok":
                candidate = {**candidate, **rescue_resp.get("candidate", {})}
                rescued = True
            else:
                return {
                    "status": "blocked",
                    "error_code": "needs_repair",
                    "audit_triggered": True,
                    "original_passed": False,
                    "official_count": count,
                    "new_streak": streak,
                    "should_lock": False,
                    "candidate": candidate,
                }

        # First consecutive fail: stay hybrid with streak=1
        if streak == 0:
            new_streak, should_lock = advance(0, False, None)
            return {
                "status": "ok",
                "audit_triggered": True,
                "original_passed": False,
                "rescued": rescued,
                "official_count": new_count,
                "new_streak": new_streak,
                "should_lock": False,
                "next_engine": "hybrid",
                "confirmation_pending": None,
                "pending_override": pending_override,
                "findings_recorded": 0,
                "candidate": candidate,
            }

        # Second consecutive fail: select 3 independent passages and persist confirmation_pending
        between = list(ctx.get("between_passages") or [])
        prior = list(ctx.get("prior_passages") or [])
        selected = select_confirmation_passages(between, prior)
        if selected is None:
            new_streak, should_lock = advance(streak, False, None)
            return {
                "status": "ok",
                "audit_triggered": True,
                "original_passed": False,
                "rescued": rescued,
                "official_count": new_count,
                "new_streak": new_streak,
                "should_lock": False,
                "next_engine": "hybrid",
                "confirmation_reason": "insufficient_samples",
                "confirmation_pending": None,
                "pending_override": pending_override,
                "findings_recorded": 0,
                "candidate": candidate,
            }

        first_fail_ch = state.get("first_fail_chapter")
        samples_to_confirm = [
            {
                "chapter_id": int(s["chapter_id"]),
                "source_offset": s["passage"]["source_offset"],
                "target_offset": s["passage"]["target_offset"],
                "source_hash": s["passage"]["source_hash"],
                "target_hash": s["passage"]["target_hash"],
            }
            for s in selected
        ]
        existing_pending = {
            "boundary_chapter": chapter_id,
            "boundary_candidate_hash": str(candidate.get("candidate_hash") or ""),
            "first_fail_chapter": first_fail_ch,
            "epoch": epoch,
            "rescued": rescued,
            "samples": samples_to_confirm,
            "verdict": None,
        }
        if store is not None and scope:
            store.update_scope_state(scope, {"confirmation_pending": existing_pending})

    # Run single batched confirmation call
    confirm_fn = ctx.get("confirm")
    if not callable(confirm_fn):
        return {
            "status": "error",
            "error_code": "missing_confirm_reviewer",
            "audit_triggered": True,
            "original_passed": False,
            "rescued": rescued,
            "official_count": new_count,
            "new_streak": streak,
            "should_lock": False,
            "confirmation_pending": existing_pending,
            "pending_override": pending_override,
            "candidate": candidate,
        }

    confirm_hash = str(
        existing_pending.get("boundary_candidate_hash")
        or candidate.get("candidate_hash")
        or ""
    )
    confirm_key = make_op_key(scope, epoch, chapter_id, "confirm", 1, confirm_hash)
    confirm_resp = confirm_fn(confirm_key, samples_to_confirm)
    if isinstance(confirm_resp, dict) and confirm_resp.get("status") in (
        "paused",
        "quota_wait_5h",
    ):
        return {
            "status": confirm_resp["status"],
            "error_code": confirm_resp.get("error_code"),
            "audit_triggered": True,
            "original_passed": False,
            "rescued": rescued,
            "official_count": new_count,
            "new_streak": streak,
            "should_lock": False,
            "confirmation_pending": existing_pending,
            "pending_override": pending_override,
            "candidate": candidate,
        }
    if not isinstance(confirm_resp, dict) or confirm_resp.get("status") != "ok":
        return {
            "status": "error",
            "error_code": confirm_resp.get("error_code", "confirm_failed")
            if isinstance(confirm_resp, dict)
            else "confirm_failed",
            "audit_triggered": True,
            "original_passed": False,
            "rescued": rescued,
            "official_count": new_count,
            "new_streak": streak,
            "should_lock": False,
            "confirmation_pending": existing_pending,
            "pending_override": pending_override,
            "candidate": candidate,
        }

    body = confirm_resp.get("result") or {}
    if body.get("missing_context"):
        return {
            "status": "blocked",
            "error_code": "confirmation_missing_context",
            "audit_triggered": True,
            "original_passed": False,
            "rescued": rescued,
            "official_count": new_count,
            "new_streak": streak,
            "should_lock": False,
            "confirmation_pending": existing_pending,
            "pending_override": pending_override,
            "candidate": candidate,
        }

    passages = list(body.get("passages") or [])
    expected_ids = {int(s["chapter_id"]) for s in samples_to_confirm}
    got_ids = {int(p["chapter_id"]) for p in passages if "chapter_id" in p}
    if got_ids != expected_ids or len(passages) != len(samples_to_confirm):
        return {
            "status": "blocked",
            "error_code": "confirmation_id_mismatch",
            "audit_triggered": True,
            "original_passed": False,
            "rescued": rescued,
            "official_count": new_count,
            "new_streak": streak,
            "should_lock": False,
            "confirmation_pending": existing_pending,
            "pending_override": pending_override,
            "candidate": candidate,
        }

    # Merge hash metadata back onto passage verdicts for durable QA finding ledger.
    by_ch = {int(s["chapter_id"]): s for s in samples_to_confirm}
    enriched: list[dict[str, Any]] = []
    failures = 0
    for p in passages:
        cid = int(p["chapter_id"])
        meta = by_ch[cid]
        passed_p = (
            float(p.get("score", 0)) >= PASS_SCORE_THRESHOLD
            and int(p.get("errors", 0)) == 0
            and p.get("brackets_ok") is not False
            and bool(p.get("passed", True))
        )
        if not passed_p:
            failures += 1
        enriched.append(
            {
                **p,
                "chapter_id": cid,
                "passed": passed_p,
                "source_hash": meta["source_hash"],
                "target_hash": meta["target_hash"],
                "source_offset": meta["source_offset"],
            }
        )

    findings_recorded = _record_confirmed_passage_findings(store, scope, enriched)
    new_streak, should_lock = advance(streak, False, failures)
    updated_pending = {
        **existing_pending,
        "verdict": {
            "failures": failures,
            "should_lock": should_lock,
            "findings_recorded": findings_recorded,
        },
    }
    if store is not None and scope:
        store.update_scope_state(scope, {"confirmation_pending": updated_pending})

    return {
        "status": "ok",
        "audit_triggered": True,
        "original_passed": False,
        "rescued": rescued,
        "official_count": new_count,
        "new_streak": new_streak,
        "should_lock": should_lock,
        "next_engine": "agy" if should_lock else "hybrid",
        "confirmation_failures": failures,
        "confirmation_pending": updated_pending,
        "pending_override": pending_override,
        "findings_recorded": findings_recorded,
        "candidate": candidate,
    }
