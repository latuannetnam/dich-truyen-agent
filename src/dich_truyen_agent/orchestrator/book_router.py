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
    out = store.update_scope_state(scope, updates)
    store.append_audit(
        scope,
        "route_decision",
        {"route": route, "reason": reason},
    )
    return out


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
            store.append_audit(
                scope,
                "route_override",
                {"override": override, "epoch": epoch},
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
            store.append_audit(
                scope,
                "route_override",
                {"override": override, "epoch": epoch},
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
            resolve_auto_calibration,
        )
        from dich_truyen_agent.paths import find_project_root

        proj_root = find_project_root(Path(ws)) if ws else None
        cal_out = resolve_auto_calibration(
            config,
            project_root=proj_root,
            resume=bool(loaded.get("policy_digest")),
            saved_policy={
                "difficulty_calibration_path": getattr(
                    config, "difficulty_calibration_path", None
                ),
                "difficulty_calibration_digest": getattr(
                    config, "difficulty_calibration_digest", None
                ),
            },
            env_file=(proj_root / ".env") if proj_root else None,
        )
        if not cal_out["ok"]:
            return {
                "status": "paused",
                "error_code": cal_out["error_code"],
                "error_message": cal_out["error_message"],
                "effective_engine": None,
                "routing_phase": "calibration_remediation",
                "routing_epoch": epoch,
                "start_llama": False,
            }
        anchors = cal_out["anchors"]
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
            paused_probe = next(
                (
                    p
                    for p in probe_results
                    if isinstance(p, dict)
                    and p.get("status") in ("paused", "quota_wait_5h")
                ),
                None,
            )
            if paused_probe is not None:
                return {
                    "status": paused_probe["status"],
                    "error_code": paused_probe.get("error_code"),
                    "error_message": paused_probe.get("error_message"),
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


def _load_workspace_raw_chapters(
    workspace_root: Path,
) -> tuple[list[int], dict[int, Path], dict[int, str]]:
    """Load approved-scope chapter IDs, raw file paths, and expected SHA-256 digests."""
    import yaml

    from dich_truyen_agent.paths import workspace_paths

    ws = Path(workspace_root)
    paths = workspace_paths(ws.parent, ws.name)
    cat_raw = (
        yaml.safe_load(paths.chapters.read_text(encoding="utf-8"))
        if paths.chapters.is_file()
        else {}
    ) or {}
    st_raw = (
        yaml.safe_load(paths.state.read_text(encoding="utf-8"))
        if paths.state.is_file()
        else {}
    ) or {}
    scope_limit: int | None = None
    if paths.source_scope.is_file():
        sc_raw = yaml.safe_load(paths.source_scope.read_text(encoding="utf-8")) or {}
        if isinstance(sc_raw, dict) and sc_raw.get("chapter_limit") is not None:
            scope_limit = int(sc_raw["chapter_limit"])

    cat_by_id = {
        int(e["chapter_id"]): e
        for e in (cat_raw.get("chapters") or [])
        if isinstance(e, dict) and e.get("chapter_id") is not None
    }
    st_by_id = {
        int(e["chapter_id"]): e
        for e in (st_raw.get("chapters") or [])
        if isinstance(e, dict) and e.get("chapter_id") is not None
    }

    avail: list[int] = []
    raw_paths: dict[int, Path] = {}
    expected_shas: dict[int, str] = {}
    for cid in sorted(cat_by_id):
        if scope_limit is not None and cid > scope_limit:
            continue
        fname = str(cat_by_id[cid].get("raw_filename") or "")
        if not fname:
            continue
        p_raw = paths.raw / fname
        if p_raw.is_file():
            avail.append(cid)
            raw_paths[cid] = p_raw
            expected_shas[cid] = ((st_by_id.get(cid) or {}).get("raw") or {}).get(
                "sha256"
            ) or ""
    return avail, raw_paths, expected_shas


def classify_workspace_source(
    workspace_root: Path, anchors: dict[str, Any]
) -> dict[str, Any]:
    """Deterministically classify a crawl-approved workspace using calibrated anchors."""
    from hashlib import sha256

    from dich_truyen_agent.orchestrator.difficulty import classify
    from dich_truyen_agent.orchestrator.difficulty_features import (
        extract_windows,
        read_allowed_chapters,
    )

    avail, raw_paths, expected_shas = _load_workspace_raw_chapters(workspace_root)
    if len(avail) > 160:
        step = max(1, (len(avail) - 30) // 3)
        selected_set: set[int] = set()
        for q in range(4):
            q_start = min(len(avail) - 30, q * step)
            selected_set.update(avail[q_start : q_start + 30])
        allowed = sorted(selected_set)
    else:
        allowed = avail

    def _reader(cid: int) -> tuple[str, str]:
        p_raw = raw_paths[cid]
        text = p_raw.read_text(encoding="utf-8")
        actual = sha256(text.encode("utf-8")).hexdigest()
        expected = expected_shas.get(cid) or ""
        if expected and actual != expected:
            if sha256(p_raw.read_bytes()).hexdigest() != expected:
                raise ValueError(f"raw hash mismatch for chapter {cid}")
            return text, actual
        return text, expected or actual

    rows, _dups = read_allowed_chapters(allowed, set(), _reader)
    windows = extract_windows(rows)
    return classify(windows, anchors)


def build_auto_routing_context(
    workspace_root: Path,
    state: dict[str, Any],
    config: Any,
    *,
    store: RoutingStore,
    scope_digest: str,
    runner: Any = None,
    quota_guard: Any = None,
    tracer: Any = None,
) -> dict[str, Any]:
    """Assemble production callbacks for ``resolve_translation_route`` in ``translate_node``."""
    from hashlib import sha256
    import json

    from dich_truyen_agent.orchestrator.quality_agent import (
        DEFAULT_REVIEW_MODEL,
        request_review,
    )
    from dich_truyen_agent.orchestrator.routing_store import make_op_key

    ws = Path(workspace_root)
    avail, raw_paths, _ = _load_workspace_raw_chapters(ws)
    esc_model = getattr(config, "escalation_model", None) or DEFAULT_REVIEW_MODEL
    auto_wait_5h = bool(getattr(config, "quota_auto_wait_5h", True))

    def _classify_source(anchors: dict[str, Any]) -> dict[str, Any]:
        return classify_workspace_source(ws, anchors)

    def _make_review_runner() -> Any | None:
        if runner is None or not hasattr(runner, "open_translation_session"):
            return None

        def _invoke(
            role: str, payload: dict[str, Any], *, model: str, use_g1_credits: bool
        ) -> dict[str, Any]:
            if role == "source":
                prompt = (
                    "Evaluate the literary difficulty of these Chinese novel excerpts for a "
                    "local 26B QAT translation model. Return ONLY strict JSON: "
                    '{"role":"source","label":"easy"|"hard"|"uncertain",'
                    '"confidence":"high"|"medium"|"low","insufficient_data":false,"sample_ids":[...]}.\n\n'
                    + json.dumps(payload, ensure_ascii=False)
                )
            else:
                prompt = (
                    "Score this local Vietnamese draft against the Chinese source (0..10). "
                    "Return ONLY strict JSON: "
                    '{"role":"probe","chapter_id":int,"local_score":float,"hybrid_score":float,'
                    '"final_errors":int,"note_passed":true}.\n\n'
                    + json.dumps(payload, ensure_ascii=False)
                )
            review_settings = json.dumps(
                {
                    "useG1Credits": False,
                    "agentMode": "accept-edits",
                    "toolPermission": "request-review",
                    "allowNonWorkspaceAccess": False,
                    "permissions": {
                        "allow": [],
                        "deny": [
                            "command(*)",
                            "mcp(*)",
                            "read_url(*)",
                            "execute_url(*)",
                            "write_file(*)",
                        ],
                    },
                },
                separators=(",", ":"),
            )
            log_dir = (
                Path(state["run_dir"]) / "harness"
                if state.get("run_dir")
                else ws / "reports" / "harness"
            )
            sess = runner.open_translation_session(
                workspace=ws,
                model=model,
                run_id=state.get("run_id"),
                settings_json=review_settings,
                timeout_seconds=600,
                log_dir=log_dir,
            )
            try:
                turn = sess.send_turn(prompt, timeout_seconds=600)
            finally:
                try:
                    sess.close()
                except Exception:
                    pass
            if getattr(turn, "exit_code", 0) != 0:
                raise RuntimeError(
                    str(getattr(turn, "failure_detail", None) or "review turn failed")
                )
            from types import SimpleNamespace

            data = turn.data if isinstance(getattr(turn, "data", None), dict) else {}
            raw_txt = str(
                data.get("response") or data.get("result") or data.get("text") or ""
            )
            return SimpleNamespace(text=raw_txt, usage=data.get("usage"))

        return _invoke

    def _run_source_review(summary: dict[str, Any]) -> dict[str, Any]:
        review_runner = _make_review_runner()
        if review_runner is None:
            return {"status": "blocked", "reason": "no_streaming_runner"}
        chapters = [
            (cid, raw_paths[cid].read_text(encoding="utf-8"))
            for cid in avail
            if cid in raw_paths
        ]
        samples = select_source_samples(chapters)
        if not samples:
            return {"status": "ok", "result": {"insufficient_data": True}}
        payload = {
            "scope_digest": scope_digest,
            "sample_ids": [s["sample_id"] for s in samples],
            "samples": samples,
            "summary": {
                "label": summary.get("label"),
                "score": summary.get("score"),
                "prose_count": summary.get("prose_count"),
            },
        }
        in_hash = sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        op_key = make_op_key(scope_digest, 0, 0, "source_review", 1, in_hash)
        return request_review(
            store,
            op_key,
            "source",
            payload,
            runner=review_runner,
            guard=quota_guard,
            model=esc_model,
            auto_wait_5h=auto_wait_5h,
            tracer=tracer,
        )

    def _run_probe(pids: list[int]) -> list[dict[str, Any]]:
        review_runner = _make_review_runner()
        if review_runner is None or len(pids) < MIN_PROBE_PROSE:
            return []
        import yaml

        from dich_truyen_agent.orchestrator.easy_prompt import (
            EASY_SAMPLING,
            is_runtime_author_note,
            plan_easy,
        )
        from dich_truyen_agent.orchestrator.runners.llama_server import (
            LlamaServerCrashError,
            LlamaServerManager,
            LlamaServerRunner,
            LlamaServerUnavailableError,
            _tail_log_line,
            check_local_runtime_readiness,
            format_local_runtime_remediation,
        )
        from dich_truyen_agent.paths import workspace_paths
        from dich_truyen_agent.text_norm import normalize_cjk_punctuation

        paths = workspace_paths(ws.parent, ws.name)
        style_data = (
            yaml.safe_load(paths.style.read_text(encoding="utf-8"))
            if paths.style.is_file()
            else {"name": "general"}
        ) or {"name": "general"}

        mgr = LlamaServerManager(
            base_url=str(getattr(config, "llama_url", "http://127.0.0.1:1235")),
            llama_bin=getattr(config, "llama_bin", None),
            llama_model=getattr(config, "llama_model", None),
            llama_mtp_model=getattr(config, "llama_mtp_model", None),
            mtp_disabled=bool(getattr(config, "llama_mtp_disabled", False)),
            mtp_model_explicit=bool(getattr(config, "llama_mtp_model_explicit", False)),
            llama_lora=getattr(config, "llama_lora", None),
            n_cpu_moe=getattr(config, "llama_n_cpu_moe", None),
            autostart=bool(getattr(config, "llama_autostart", True)),
        )
        started_by_probe = False
        results: list[dict[str, Any]] = []
        try:
            if not mgr.is_healthy():
                readiness = check_local_runtime_readiness(mgr, workspace_hint=str(ws))
                if not readiness["ok"]:
                    return [
                        {
                            "chapter_id": pids[0],
                            "status": "paused",
                            "error_code": readiness["error_code"],
                            "error_message": readiness["message"],
                        }
                    ]
                try:
                    mgr.start()
                except (LlamaServerUnavailableError, LlamaServerCrashError) as exc:
                    tail = _tail_log_line(mgr.log_path)
                    detail = f"{exc} | log: {tail}" if tail else str(exc)
                    return [
                        {
                            "chapter_id": pids[0],
                            "status": "paused",
                            "error_code": "local_runtime_remediation_required",
                            "error_message": format_local_runtime_remediation(
                                "server_unreachable_or_start_failed",
                                detail,
                                workspace_hint=str(ws),
                            ),
                        }
                    ]
                started_by_probe = bool(getattr(mgr, "owned_process", True))
            client = LlamaServerRunner(
                base_url=mgr.base_url,
                llama_model=getattr(config, "llama_model", None),
            )
            for cid in pids:
                p_raw = raw_paths.get(cid)
                if p_raw is None:
                    continue
                raw_text = p_raw.read_text(encoding="utf-8")
                is_note = is_runtime_author_note(raw_text)
                plans = plan_easy(
                    raw_text,
                    cid,
                    {
                        "style": style_data,
                        "tail": "",
                        "glossary": {},
                        "note": is_note,
                        "observed_slot": 16384,
                        "overrides": {},
                    },
                    16384,
                )
                parts: list[str] = []
                for item in plans:
                    if item["route"] == "local":
                        resp = client._chat_complete(  # noqa: SLF001
                            item["messages"],
                            max_tokens=min(8192, max(512, int(item["max_tokens"]))),
                            temperature=EASY_SAMPLING["temperature"],
                            top_p=EASY_SAMPLING["top_p"],
                            top_k=EASY_SAMPLING["top_k"],
                            min_p=EASY_SAMPLING["min_p"],
                            cache_prompt=False,
                            logit_bias=client._ensure_cjk_logit_bias(),  # noqa: SLF001
                        )
                        parts.append(normalize_cjk_punctuation(resp.content))
                cand_vi = "\n\n".join(parts).strip()
                payload = {
                    "scope_digest": scope_digest,
                    "chapter_id": cid,
                    "is_note": is_note,
                    "source": raw_text[:6000],
                    "candidate": cand_vi[:12000],
                }
                in_hash = sha256(
                    json.dumps(payload, sort_keys=True, ensure_ascii=False).encode(
                        "utf-8"
                    )
                ).hexdigest()
                op_key = make_op_key(scope_digest, 0, cid, "probe", 1, in_hash)
                rev = request_review(
                    store,
                    op_key,
                    "probe",
                    payload,
                    runner=review_runner,
                    guard=quota_guard,
                    model=esc_model,
                    auto_wait_5h=auto_wait_5h,
                    tracer=tracer,
                )
                if rev.get("status") in ("paused", "quota_wait_5h"):
                    results.append({"chapter_id": cid, "status": rev["status"]})
                    break
                if rev.get("status") != "ok":
                    results.append({"chapter_id": cid, "status": rev.get("status")})
                    continue
                body = rev.get("result") or {}
                results.append(
                    {
                        "chapter_id": cid,
                        "status": "ok",
                        "is_note": is_note,
                        "note_passed": bool(body.get("note_passed", False)),
                        "local_score": body.get("local_score"),
                        "hybrid_score": body.get("hybrid_score"),
                        "final_errors": int(body.get("final_errors", 0)),
                    }
                )
        except Exception:
            return []
        finally:
            if started_by_probe:
                verdict = evaluate_probe_results(results)
                if not verdict.get("passed"):
                    try:
                        mgr.stop()
                    except Exception:
                        pass
        return results

    return {
        "store": store,
        "scope_digest": scope_digest,
        "classify_source": _classify_source,
        "run_source_review": _run_source_review,
        "run_probe": _run_probe,
        "next_chapter_id": avail[0] if avail else 1,
        "last_chapter_id": avail[-1] if avail else 1,
    }
