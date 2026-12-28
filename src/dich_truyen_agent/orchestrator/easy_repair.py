"""Bounded 4-level pre-promotion repair with strict non-regression checks."""

from __future__ import annotations

from hashlib import sha256
import re
from typing import Any

from dich_truyen_agent.orchestrator.hybrid_repair import stable_defect_id
from dich_truyen_agent.text_norm import normalize_cjk_punctuation


def accept_revision(
    before: set[str],
    after: set[str],
    targets: set[str],
    intact: bool,
) -> bool:
    """Accept a staged edit only if intact, no new defects appear, and all targets clear."""
    if not intact:
        return False
    if not targets:
        return False
    # Any newly introduced defect vetoes the patch even if total count dropped.
    if after - before:
        return False
    # The patch must eliminate every target ID it claimed to fix.
    if targets & after:
        return False
    return True


def _finding_id(f: dict[str, Any]) -> str:
    return str(
        f.get("defect_id")
        or stable_defect_id(str(f.get("code") or "defect"), f.get("source_ids") or [])
    )


def _active_defects(findings: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for f in findings:
        sev = str(f.get("severity") or "").lower()
        if sev not in ("error", "critical"):
            continue
        if f.get("confirmed") is False:
            continue
        did = _finding_id(f)
        out[did] = f
    return out


def _sha256(text: str) -> str:
    return sha256((text or "").encode("utf-8")).hexdigest()


def _apply_line_patch(
    lines: list[str], patches: dict[int, str], allowed: set[int]
) -> tuple[list[str], bool]:
    updated = list(lines)
    for ln, new_text in patches.items():
        if ln not in allowed or not (1 <= ln <= len(updated)):
            return lines, False
        if not isinstance(new_text, str) or not new_text.strip():
            return lines, False
        updated[ln - 1] = new_text.strip()
    intact = all(
        updated[i] == lines[i] for i in range(len(lines)) if (i + 1) not in allowed
    )
    return updated, intact


def _python_normalize(text: str) -> str:
    # Deterministic idempotent CJK punctuation & whitespace normalization (never invents content).
    normalized = normalize_cjk_punctuation(text or "")
    return "\n".join(re.sub(r"[ \t]+$", "", ln) for ln in normalized.splitlines())


def _audit_ids(
    text: str,
    candidate: dict[str, Any],
    ctx: dict[str, Any],
    fallback_ids: set[str],
) -> set[str]:
    auditor = ctx.get("audit")
    if callable(auditor):
        res = auditor(text, candidate)
        if isinstance(res, dict):
            return set(_active_defects(res.get("findings") or []))
        if isinstance(res, (set, list, tuple)):
            return {str(x) for x in res}
    return set(fallback_ids)


def repair_candidate(
    candidate: dict[str, Any],
    findings: list[dict[str, Any]],
    ctx: dict[str, Any],
) -> dict[str, Any]:
    """Run the 4-level §5.5 repair pipeline with shared per-defect attempt counters."""
    base_text = str(candidate.get("text") or "")
    base_hash = _sha256(base_text)
    expected_hash = candidate.get("candidate_hash")
    if expected_hash and expected_hash != base_hash:
        raise ValueError("candidate_hash mismatch before repair")

    counters: dict[str, dict[str, int]] = ctx.setdefault("repair_counters", {})
    lineage: list[dict[str, Any]] = list(candidate.get("lineage") or [])
    applied_ids: list[str] = []
    resolved_ids: list[str] = []

    active = _active_defects(findings)
    if not active:
        return {
            "text": base_text,
            "candidate_hash": base_hash,
            "applied_ids": applied_ids,
            "resolved_ids": resolved_ids,
            "remaining_ids": [],
            "status": "ok",
            "error_code": None,
            "lineage": lineage,
            "counters": counters,
        }

    current_text = base_text
    current_ids = set(active)

    # Level 1: deterministic Python normalization (once per chapter)
    if not ctx.get("python_normalized_once"):
        ctx["python_normalized_once"] = True
        norm_text = _python_normalize(current_text)
        if norm_text != current_text:
            after_ids = _audit_ids(norm_text, candidate, ctx, current_ids)
            cleared = current_ids - after_ids
            if cleared and not (after_ids - current_ids):
                lineage.append(
                    {
                        "level": "python",
                        "base_hash": _sha256(current_text),
                        "new_hash": _sha256(norm_text),
                    }
                )
                current_text = norm_text
                resolved_ids.extend(sorted(cleared))
                current_ids = after_ids

    # Level 2: Gemma local JSON patch (skip critical defects, max 1 attempt per defect)
    local_patcher = ctx.get("local_patch")
    if current_ids and callable(local_patcher):
        lines = current_text.splitlines()
        local_candidates = [
            (did, active[did])
            for did in sorted(current_ids)
            if str(active[did].get("severity") or "").lower() != "critical"
            and counters.get(did, {}).get("local", 0) < 1
        ]
        accepted_patches: list[tuple[str, dict[int, str], set[int]]] = []
        for did, defect in local_candidates:
            counters.setdefault(did, {})["local"] = 1
            allowed = {
                int(x)
                for x in (defect.get("allowed_lines") or [])
                if isinstance(x, int) and not isinstance(x, bool)
            }
            if not allowed:
                continue
            try:
                patch_map = local_patcher(current_text, defect, sorted(allowed))
            except Exception:
                continue
            if not isinstance(patch_map, dict) or not patch_map:
                continue
            patched_lines, intact = _apply_line_patch(lines, patch_map, allowed)
            if not intact:
                continue
            trial_text = "\n".join(patched_lines)
            after_ids = _audit_ids(trial_text, candidate, ctx, current_ids)
            if accept_revision(current_ids, after_ids, {did}, intact):
                accepted_patches.append((did, patch_map, allowed))

        # Combine independent accepted patches and re-audit the combined result.
        if accepted_patches:
            combined_lines = list(lines)
            combined_allowed: set[int] = set()
            combined_targets: set[str] = set()
            overlap = False
            for did, patch_map, allowed in accepted_patches:
                if combined_allowed & set(patch_map):
                    overlap = True
                    break
                combined_lines, ok = _apply_line_patch(
                    combined_lines, patch_map, allowed
                )
                if not ok:
                    overlap = True
                    break
                combined_allowed.update(patch_map)
                combined_targets.add(did)
            if not overlap:
                combined_text = "\n".join(combined_lines)
                after_ids = _audit_ids(combined_text, candidate, ctx, current_ids)
                if accept_revision(current_ids, after_ids, combined_targets, True):
                    lineage.append(
                        {
                            "level": "local",
                            "base_hash": _sha256(current_text),
                            "new_hash": _sha256(combined_text),
                            "targets": sorted(combined_targets),
                        }
                    )
                    current_text = combined_text
                    applied_ids.extend(sorted(combined_targets))
                    resolved_ids.extend(sorted(current_ids - after_ids))
                    current_ids = after_ids

    # Level 3: Agy regional repair (once per chapter, batched; verify criticals independently)
    agy_patcher = ctx.get("agy_patch")
    verifier = ctx.get("verify")
    if current_ids and callable(agy_patcher):
        eligible = [
            did
            for did in sorted(current_ids)
            if counters.get(did, {}).get("agy_regional", 0) < 1
        ]
        if eligible:
            for did in eligible:
                counters.setdefault(did, {})["agy_regional"] = 1
            resp = agy_patcher(
                current_text,
                [active[d] for d in eligible],
                eligible,
            )
            if isinstance(resp, dict) and resp.get("status") in (
                "paused",
                "quota_wait_5h",
            ):
                return {
                    "text": current_text,
                    "candidate_hash": _sha256(current_text),
                    "applied_ids": applied_ids,
                    "resolved_ids": resolved_ids,
                    "remaining_ids": sorted(current_ids),
                    "status": resp["status"],
                    "error_code": resp.get("error_code"),
                    "lineage": lineage,
                    "counters": counters,
                }
            if isinstance(resp, dict) and resp.get("status") == "ok":
                trial_text = str(resp.get("text") or "")
                intact = bool(resp.get("intact", True))
                after_ids = _audit_ids(trial_text, candidate, ctx, current_ids)
                if accept_revision(current_ids, after_ids, set(eligible), intact):
                    has_critical = any(
                        str(active[d].get("severity") or "").lower() == "critical"
                        for d in eligible
                    )
                    if has_critical and not callable(verifier):
                        verified_ok = False
                    else:
                        verified_ok = True
                    if has_critical and callable(verifier):
                        v_res = verifier(trial_text, eligible)
                        if isinstance(v_res, dict) and v_res.get("status") in (
                            "paused",
                            "quota_wait_5h",
                        ):
                            return {
                                "text": current_text,
                                "candidate_hash": _sha256(current_text),
                                "applied_ids": applied_ids,
                                "resolved_ids": resolved_ids,
                                "remaining_ids": sorted(current_ids),
                                "status": v_res["status"],
                                "error_code": v_res.get("error_code"),
                                "lineage": lineage,
                                "counters": counters,
                            }
                        verified_ok = bool(
                            v_res.get("ok") if isinstance(v_res, dict) else v_res
                        )
                    if verified_ok:
                        lineage.append(
                            {
                                "level": "agy_regional",
                                "base_hash": _sha256(current_text),
                                "new_hash": _sha256(trial_text),
                                "targets": eligible,
                            }
                        )
                        current_text = trial_text
                        applied_ids.extend(eligible)
                        resolved_ids.extend(sorted(current_ids - after_ids))
                        current_ids = after_ids

    # Level 4: Full-chapter agy rescue (at most once across retries)
    agy_rescue = ctx.get("agy_rescue")
    if (
        current_ids
        and callable(agy_rescue)
        and counters.get("__chapter__", {}).get("rescue", 0) < 1
    ):
        counters.setdefault("__chapter__", {})["rescue"] = 1
        pre_rescue_hash = _sha256(current_text)
        resp = agy_rescue(current_text, sorted(current_ids))
        if isinstance(resp, dict) and resp.get("status") in ("paused", "quota_wait_5h"):
            return {
                "text": current_text,
                "candidate_hash": pre_rescue_hash,
                "applied_ids": applied_ids,
                "resolved_ids": resolved_ids,
                "remaining_ids": sorted(current_ids),
                "status": resp["status"],
                "error_code": resp.get("error_code"),
                "lineage": lineage,
                "counters": counters,
            }
        if isinstance(resp, dict) and resp.get("status") == "ok":
            rescued_text = str(resp.get("text") or "")
            after_ids = _audit_ids(rescued_text, candidate, ctx, current_ids)
            if not after_ids:
                lineage.append(
                    {
                        "level": "agy_rescue",
                        "base_hash": pre_rescue_hash,
                        "new_hash": _sha256(rescued_text),
                        "targets": sorted(current_ids),
                    }
                )
                resolved_ids.extend(sorted(current_ids))
                applied_ids.extend(sorted(current_ids))
                current_text = rescued_text
                current_ids = set()

    if current_ids:
        return {
            "text": current_text,
            "candidate_hash": _sha256(current_text),
            "applied_ids": applied_ids,
            "resolved_ids": resolved_ids,
            "remaining_ids": sorted(current_ids),
            "status": "blocked",
            "error_code": "needs_repair",
            "lineage": lineage,
            "counters": counters,
        }

    return {
        "text": current_text,
        "candidate_hash": _sha256(current_text),
        "applied_ids": applied_ids,
        "resolved_ids": resolved_ids,
        "remaining_ids": [],
        "status": "ok",
        "error_code": None,
        "lineage": lineage,
        "counters": counters,
    }
