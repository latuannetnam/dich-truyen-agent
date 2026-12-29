"""End-to-end easy-v1 chapter execution and crash-recoverable boundary promotion."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import re
from typing import Any

import yaml

from dich_truyen_agent.orchestrator.easy_monitor import monitor
from dich_truyen_agent.orchestrator.easy_prompt import plan_easy, render_easy_span
from dich_truyen_agent.orchestrator.easy_repair import repair_candidate
from dich_truyen_agent.orchestrator.easy_terms import prepare_terms, verified_delta
from dich_truyen_agent.orchestrator.hybrid_quality import (
    strip_duplicate_continuation_header,
)
from dich_truyen_agent.orchestrator.routing_store import RoutingStore, make_op_key
from dich_truyen_agent.orchestrator.semantic_qa import audit_candidate
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.storage import sha256_file
from dich_truyen_agent.text_norm import normalize_cjk_punctuation

_CONT_LEAK_RE = re.compile(
    r"^\s*(?:#*\s*)?(?:Chương|Chuong)\s+\d+\s*[—–\-:]?\s*PHẦN TIẾP NỐI[^\n]*\r?\n*",
    re.IGNORECASE,
)


def _clean_continuation_piece(text: str) -> str:
    cleaned = _CONT_LEAK_RE.sub("", text or "")
    cleaned = strip_duplicate_continuation_header(cleaned)
    return cleaned.strip()


def _sha256(text: str) -> str:
    return sha256((text or "").encode("utf-8")).hexdigest()


def _disk_translation_hash(workspace: Path, chapter_id: int) -> str | None:
    try:
        paths = workspace_paths(workspace.parent, workspace.name)
        fname = f"chapter-{chapter_id:04d}.txt"
        if paths.chapters.is_file():
            loaded = yaml.safe_load(paths.chapters.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("chapters"), list):
                for entry in loaded["chapters"]:
                    if isinstance(entry, dict) and int(
                        entry.get("chapter_id", -1)
                    ) == int(chapter_id):
                        cand_name = str(entry.get("translation_filename") or "").strip()
                        if cand_name:
                            fname = cand_name
                            break
        candidate = paths.translations / fname
        if candidate.is_file():
            return sha256_file(candidate)
    except Exception:
        return None
    return None


def _state_translation_matches(workspace: Path, chapter_id: int, expected: str) -> bool:
    """Verify state.yaml records chapter_id completed with exact expected SHA-256."""
    paths = workspace_paths(workspace.parent, workspace.name)
    if not paths.state.is_file():
        return True
    try:
        loaded = yaml.safe_load(paths.state.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict) or not isinstance(loaded.get("chapters"), list):
            return False
        for row in loaded["chapters"]:
            if isinstance(row, dict) and int(row.get("chapter_id", -1)) == int(
                chapter_id
            ):
                trans = row.get("translation") or {}
                return (
                    trans.get("status") == "completed"
                    and trans.get("sha256") == expected
                )
    except Exception:
        return False
    return False


def recover_easy_boundary(
    workspace: Path,
    store: RoutingStore,
    *,
    scope: str | None = None,
) -> None:
    """Reconcile promotion journal and finalize any pending SQLite easy boundary commit.

    Must be called under the caller's existing workspace lock (never acquires a nested lock).
    """
    from dich_truyen_agent.models import OperationStatus
    from dich_truyen_agent.workspace import recover_chapter_promotion

    ws = Path(workspace)
    scopes_to_check: list[str] = [scope] if scope else []
    if not scopes_to_check:
        with store._connect() as conn:  # noqa: SLF001
            rows = conn.execute(
                "SELECT DISTINCT scope_digest FROM v2120_operations WHERE scope_digest IS NOT NULL"
            ).fetchall()
            scopes_to_check = [str(r["scope_digest"]) for r in rows]

    for sc in scopes_to_check:
        loaded = store.load(sc)
        changed = False
        for op in loaded["operations"]:
            if op["phase"] != "easy_promote" or op["committed"]:
                continue
            cid = op.get("chapter_id")
            res = op.get("result") or {}
            cand_hash = res.get("promotion_hash")
            if cid is None or not cand_hash:
                continue
            rec = recover_chapter_promotion(ws, int(cid))
            if rec.status is OperationStatus.BLOCKED:
                continue
            disk_hash = _disk_translation_hash(ws, int(cid))
            if (
                disk_hash
                and disk_hash == cand_hash
                and _state_translation_matches(ws, int(cid), cand_hash)
            ):
                store.commit_chapter(
                    op["op_key"],
                    {
                        "scope_digest": sc,
                        "chapter_id": int(cid),
                        "epoch": op["epoch"],
                        "input_hash": op["inputs"].get("input_hash"),
                        "promotion_hash": cand_hash,
                        "locked_engine": res.get("locked_engine"),
                        "effective_engine": res.get("next_engine", "hybrid"),
                        "streak": res.get("new_streak", 0),
                        "audit_count": res.get("official_count", 0),
                        "confirmation_pending": res.get("confirmation_pending"),
                    },
                )
                changed = True
        if changed:
            store.write_projections(ws, sc)


def _record_trace(ctx: dict[str, Any], event: dict[str, Any]) -> None:
    tracer = ctx.get("tracer")
    if tracer is not None and hasattr(tracer, "record_routing_event"):
        tracer.record_routing_event(event)


def run_easy_chapter(chapter: int, ctx: dict[str, Any]) -> dict[str, Any]:
    """Execute one sequential easy-v1 chapter with D/L/H0 sealing and atomic promote."""
    ws = Path(ctx["workspace"])
    scope = str(ctx.get("scope_digest") or "")
    epoch = int(ctx.get("epoch", 0))
    store: RoutingStore = ctx["store"]
    raw = str(ctx.get("raw") or "")
    source_hash = _sha256(raw)

    # Enforce predecessor presence (only chapter 1 may lack a predecessor).
    if int(chapter) > 1 and not ctx.get("predecessor_ok", True):
        return {
            "status": "blocked",
            "error_code": "missing_predecessor",
            "effective_engine": "hybrid",
            "next_chapter": int(chapter),
            "promotion_hash": None,
            "artifacts": {},
        }

    promote_key = make_op_key(
        scope, epoch, int(chapter), "easy_promote", 1, source_hash
    )
    existing_op = store.get_operation(promote_key)

    # Recover seamlessly if chapter was already promoted on disk before a crash.
    has_promoted_fn = ctx.get("has_promoted_hash")
    if existing_op is not None and existing_op["result"] is not None:
        saved_res = existing_op["result"]
        saved_hash = saved_res.get("promotion_hash")
        promoted_on_disk = (
            has_promoted_fn(int(chapter))
            if callable(has_promoted_fn)
            else _disk_translation_hash(ws, int(chapter))
        )
        if existing_op["committed"] or (saved_hash and promoted_on_disk == saved_hash):
            if not existing_op["committed"] and saved_hash:
                store.commit_chapter(
                    promote_key,
                    {
                        "scope_digest": scope,
                        "chapter_id": int(chapter),
                        "epoch": epoch,
                        "input_hash": source_hash,
                        "promotion_hash": saved_hash,
                        "locked_engine": saved_res.get("locked_engine"),
                        "effective_engine": saved_res.get("next_engine", "hybrid"),
                        "streak": saved_res.get("new_streak", 0),
                        "audit_count": saved_res.get("official_count", 0),
                        "confirmation_pending": saved_res.get("confirmation_pending"),
                    },
                )
            return {
                "status": "ok",
                "effective_engine": saved_res.get("next_engine", "hybrid"),
                "next_chapter": int(chapter) + 1,
                "promotion_hash": saved_hash,
                "artifacts": saved_res.get("artifacts", {}),
                "recovered": True,
                "official_count": saved_res.get("official_count", 0),
                "new_streak": saved_res.get("new_streak", 0),
                "should_lock": bool(saved_res.get("locked_engine") == "agy"),
            }

    locked_glossary = dict(ctx.get("locked") or ctx.get("glossary") or {})

    # 1. Pre-prompt provisional glossary mining (T07)
    overlay = prepare_terms(
        int(chapter),
        raw,
        list(ctx.get("ahead") or []),
        locked_glossary,
        local=ctx.get("local"),
        review=ctx.get("review"),
    )
    merged_glossary = {**locked_glossary, **overlay.get("proposed", {})}

    # 2. Whole-chapter prompt planning against real slot (T08)
    prompt_ctx = {
        "style": dict(ctx.get("style") or {"name": "general"}),
        "tail": str(ctx.get("tail") or ""),
        "glossary": merged_glossary,
        "note": bool(ctx.get("note", False)),
        "prev_is_note": bool(ctx.get("prev_is_note", False)),
        "observed_slot": ctx.get("observed_slot"),
        "overrides": dict(ctx.get("overrides") or {}),
    }
    plan = plan_easy(raw, int(chapter), prompt_ctx, int(ctx.get("slot") or 16384))

    artifacts: dict[str, dict[str, Any]] = {}
    agy_replaced = False
    local_failed = False

    # 3. Generate candidate translation (D)
    if any(p["route"] == "agy" for p in plan):
        agy_gen = ctx.get("agy_translate")
        if not callable(agy_gen):
            return {
                "status": "blocked",
                "error_code": "missing_agy_fallback",
                "effective_engine": "hybrid",
                "next_chapter": int(chapter),
                "promotion_hash": None,
                "artifacts": artifacts,
            }
        gen_text = str(agy_gen(raw, prompt_ctx))
        agy_replaced = True
        d_hash = _sha256(gen_text)
        artifacts["D"] = {"hash": d_hash, "origin": "agy_prerouted"}
        # Never treat a pre-routed agy chapter as local artifact L.
        artifacts["L"] = {"hash": None, "status": "not_local"}
    else:
        gen_fn = ctx.get("local_generate")
        if not callable(gen_fn):
            return {
                "status": "blocked",
                "error_code": "missing_local_generator",
                "effective_engine": "hybrid",
                "next_chapter": int(chapter),
                "promotion_hash": None,
                "artifacts": artifacts,
            }
        pieces: list[str] = []
        eff_slot = int(ctx.get("slot") or 16384)
        for idx, span_plan in enumerate(plan):
            active_plan = span_plan
            if idx > 0 and pieces:
                s_start, s_end = span_plan["span"]
                active_plan = render_easy_span(
                    raw_span=raw[s_start:s_end],
                    chapter=int(chapter),
                    context=prompt_ctx,
                    continuation=True,
                    continuation_tail=pieces[-1],
                    slot=eff_slot,
                )
            piece = str(gen_fn(active_plan))
            if idx > 0:
                piece = _clean_continuation_piece(piece)
            pieces.append(piece)
        gen_text = normalize_cjk_punctuation("\n".join(pieces))
        d_hash = _sha256(gen_text)
        artifacts["D"] = {"hash": d_hash, "origin": "local"}

    # 4. Bilingual semantic QA (T10)
    auditor = ctx.get("audit")
    if callable(auditor):
        audit_res = auditor(raw, gen_text, ctx)
    else:
        audit_res = audit_candidate(
            raw,
            gen_text,
            {
                "chapter_id": int(chapter),
                "qa_mode": str(ctx.get("qa_mode") or "selective"),
                "slot": int(ctx.get("slot") or 16384),
            },
            local=ctx.get("local"),
            review=ctx.get("review"),
        )
    if audit_res.get("status") in ("paused", "quota_wait_5h"):
        return {
            "status": audit_res["status"],
            "error_code": audit_res.get("error_code"),
            "effective_engine": "hybrid",
            "next_chapter": int(chapter),
            "promotion_hash": None,
            "artifacts": artifacts,
        }

    # 5. Bounded 4-level repair (T11); capture L before any cloud rescue
    pre_rescue_text = gen_text
    rescue_used = False

    def _wrapped_rescue(cur_text: str, ids: list[str]) -> dict[str, Any]:
        nonlocal pre_rescue_text, rescue_used, local_failed, agy_replaced
        pre_rescue_text = cur_text
        fn = ctx.get("agy_rescue")
        if not callable(fn):
            return {"status": "blocked"}
        resp = fn(cur_text, ids)
        if isinstance(resp, dict) and resp.get("status") == "ok":
            rescue_used = True
            local_failed = True
            agy_replaced = True
        return resp

    def _reaudit_adapter(text: str, _cand_obj: dict[str, Any]) -> dict[str, Any]:
        if callable(auditor):
            return auditor(raw, text, ctx)
        return audit_candidate(
            raw,
            text,
            {
                "chapter_id": int(chapter),
                "qa_mode": str(ctx.get("qa_mode") or "selective"),
                "slot": int(ctx.get("slot") or 16384),
            },
            local=ctx.get("local"),
            review=ctx.get("review"),
        )

    repair_ctx = {
        **ctx,
        "audit": _reaudit_adapter,
        "agy_rescue": _wrapped_rescue if ctx.get("agy_rescue") else None,
    }
    candidate_obj = {
        "chapter_id": int(chapter),
        "text": gen_text,
        "candidate_hash": _sha256(gen_text),
        "lineage": [],
    }
    repair_res = repair_candidate(
        candidate_obj, list(audit_res.get("findings") or []), repair_ctx
    )
    if repair_res["status"] in ("paused", "quota_wait_5h"):
        return {
            "status": repair_res["status"],
            "error_code": repair_res.get("error_code"),
            "effective_engine": "hybrid",
            "next_chapter": int(chapter),
            "promotion_hash": None,
            "artifacts": artifacts,
        }
    if repair_res["status"] != "ok":
        return {
            "status": "blocked",
            "error_code": repair_res.get("error_code") or "needs_repair",
            "effective_engine": "hybrid",
            "next_chapter": int(chapter),
            "promotion_hash": None,
            "artifacts": artifacts,
        }

    final_text = str(repair_res["text"])
    if not agy_replaced:
        artifacts["L"] = {"hash": _sha256(final_text), "origin": "local_repaired"}
    elif rescue_used:
        artifacts["L"] = {
            "hash": _sha256(pre_rescue_text),
            "origin": "pre_rescue_local",
        }
    # Seal H0 strictly before final QA / post-promote revisions.
    artifacts["H0"] = {"hash": _sha256(final_text)}

    # 6. Periodic monitoring & confirmation (T12)
    mon_state = {
        "official_count": int(ctx.get("official_count", 0)),
        "streak": int(ctx.get("streak", 0)),
        "first_fail_chapter": ctx.get("first_fail_chapter"),
        "confirmation_pending": ctx.get("confirmation_pending"),
        "pending_override": ctx.get("pending_override"),
    }
    mon_cand = {
        "chapter_id": int(chapter),
        "text": final_text,
        "candidate_hash": _sha256(final_text),
        "official": bool(ctx.get("official", True)),
        "is_note": bool(ctx.get("note", False)),
        "local_failed": local_failed,
        "already_rescued": rescue_used,
    }
    mon_res = monitor(mon_cand, mon_state, ctx)
    if mon_res["status"] in ("paused", "quota_wait_5h", "blocked", "error"):
        return {
            "status": mon_res["status"],
            "error_code": mon_res.get("error_code"),
            "effective_engine": "hybrid",
            "next_chapter": int(chapter),
            "promotion_hash": None,
            "artifacts": artifacts,
            "confirmation_pending": mon_res.get("confirmation_pending"),
        }

    promoted_text = str(mon_res["candidate"].get("text") or final_text)
    promotion_hash = _sha256(promoted_text)
    artifacts["promoted"] = {"hash": promotion_hash}

    # Discard failed overlay if whole chapter was replaced by agy
    delta = (
        {} if agy_replaced else verified_delta(overlay, promoted_text, locked_glossary)
    )
    overlay_hash = _sha256(str(sorted(delta.items())))

    next_engine = "agy" if mon_res.get("should_lock") else "hybrid"
    locked_engine = "agy" if mon_res.get("should_lock") else None

    # 7. Reserve promotion intent in SQLite BEFORE calling promote
    store.reserve(
        promote_key,
        {
            "scope_digest": scope,
            "epoch": epoch,
            "chapter_id": int(chapter),
            "phase": "easy_promote",
            "attempt": 1,
            "input_hash": source_hash,
            "overlay_hash": overlay_hash,
        },
    )
    store.finish(
        promote_key,
        {
            "promotion_hash": promotion_hash,
            "overlay_hash": overlay_hash,
            "artifacts": artifacts,
            "next_engine": next_engine,
            "locked_engine": locked_engine,
            "new_streak": mon_res["new_streak"],
            "official_count": mon_res["official_count"],
            "confirmation_pending": mon_res.get("confirmation_pending"),
            "delta_count": len(delta),
        },
    )

    promote_fn = ctx.get("promote")
    if callable(promote_fn):
        actual_hash = promote_fn(int(chapter), promoted_text, delta, overlay_hash)
        if actual_hash and actual_hash != promotion_hash:
            raise ValueError("promotion hash mismatch after promote")

    store.commit_chapter(
        promote_key,
        {
            "scope_digest": scope,
            "chapter_id": int(chapter),
            "epoch": epoch,
            "input_hash": source_hash,
            "promotion_hash": promotion_hash,
            "locked_engine": locked_engine,
            "effective_engine": next_engine,
            "streak": mon_res["new_streak"],
            "audit_count": mon_res["official_count"],
            "confirmation_pending": mon_res.get("confirmation_pending"),
        },
    )
    store.write_projections(ws, scope)

    _record_trace(
        ctx,
        {
            "phase": "easy_promote",
            "chapter_id": int(chapter),
            "source_hash": source_hash,
            "promotion_hash": promotion_hash,
            "overlay_hash": overlay_hash,
            "effective_engine": next_engine,
            "audit_triggered": bool(mon_res.get("audit_triggered")),
        },
    )
    return {
        "status": "ok",
        "effective_engine": next_engine,
        "next_chapter": int(chapter) + 1,
        "promotion_hash": promotion_hash,
        "artifacts": artifacts,
        "delta": delta,
        "official_count": mon_res["official_count"],
        "new_streak": mon_res["new_streak"],
        "should_lock": bool(mon_res.get("should_lock")),
        "recovered": False,
    }
