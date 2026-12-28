"""Bilingual semantic QA orchestration and strict JSON evidence validation."""

from __future__ import annotations

from hashlib import sha256
import json
from typing import Any

from dich_truyen_agent.orchestrator.hybrid_budget import is_cut
from dich_truyen_agent.orchestrator.hybrid_policy import (
    INTERNAL_SEVERITIES,
    to_public_qa_findings,
)
from dich_truyen_agent.orchestrator.qa_alignment import (
    align,
    audit_batches,
    validate_coverage,
)

_DETERMINISTIC_CODES: frozenset[str] = frozenset(
    {
        "bracket_mismatch",
        "bracket_payload_empty",
        "bracket_payload_number_mismatch",
        "number_mismatch",
        "rejected_alias",
        "cjk_residue",
    }
)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"duplicate JSON key: {k!r}")
        obj[k] = v
    return obj


def _strip_fences(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def parse_audit(text: str, expected: dict[str, Any]) -> dict[str, Any]:
    """Parse and strictly validate a bilingual audit response against expected metadata."""
    cleaned = _strip_fences(text)
    data = json.loads(cleaned, object_pairs_hook=_unique_object)
    if not isinstance(data, dict):
        raise ValueError("audit payload must be a JSON object")

    if data.get("chapter_id") != expected.get("chapter_id"):
        raise ValueError(
            f"chapter_id mismatch: expected {expected.get('chapter_id')!r}, got {data.get('chapter_id')!r}"
        )
    if data.get("candidate_hash") != expected.get("candidate_hash"):
        raise ValueError("candidate_hash mismatch in audit payload")

    expected_ids = list(expected.get("checked_ids") or [])
    checked_ids = data.get("checked_ids")
    if not isinstance(checked_ids, list) or not validate_coverage(
        set(expected_ids), [str(x) for x in checked_ids]
    ):
        raise ValueError(
            f"checked_ids coverage mismatch: expected {expected_ids}, got {checked_ids}"
        )

    raw_findings = data.get("findings")
    if not isinstance(raw_findings, list):
        raise ValueError("findings must be a list")

    validated_findings: list[dict[str, Any]] = []
    for item in raw_findings:
        if not isinstance(item, dict):
            raise ValueError("each finding must be an object")
        sev = str(item.get("severity") or "").lower()
        if sev not in INTERNAL_SEVERITIES:
            raise ValueError(f"invalid finding severity {sev!r}")
        code = str(item.get("code") or "").strip()
        if not code:
            raise ValueError("finding missing code")
        reason_code = str(item.get("reason_code") or code).strip()
        s_ids = item.get("source_ids")
        t_ids = item.get("target_ids")
        if not isinstance(s_ids, list) or not isinstance(t_ids, list):
            raise ValueError("finding must include source_ids and target_ids lists")
        # Never carry suggested replacement text into repair automatically.
        validated_findings.append(
            {
                "code": code,
                "severity": sev,
                "source_ids": [str(x) for x in s_ids],
                "target_ids": [str(x) for x in t_ids],
                "reason_code": reason_code,
                "region_id": item.get("region_id"),
                "confirmed": code in _DETERMINISTIC_CODES,
            }
        )

    return {
        "chapter_id": data["chapter_id"],
        "candidate_hash": data["candidate_hash"],
        "checked_ids": [str(x) for x in checked_ids],
        "findings": validated_findings,
    }


def _merge_usage(acc: dict[str, int], extra: Any) -> bool:
    if not isinstance(extra, dict):
        return False
    any_seen = False
    for k in ("input_tokens", "cache_read_tokens", "output_tokens", "total_tokens"):
        v = extra.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            acc[k] = acc.get(k, 0) + v
            any_seen = True
    return any_seen


def _run_batch_with_split(
    batch_regions: list[dict[str, Any]],
    *,
    chapter_id: int,
    candidate_hash: str,
    local: object,
    max_tokens: int,
    usage: dict[str, int],
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Run local bilingual audit; split recursively if cut or malformed."""
    if not batch_regions:
        return [], [], [], False
    region_ids = [r["id"] for r in batch_regions]
    payload = {
        "chapter_id": chapter_id,
        "candidate_hash": candidate_hash,
        "checked_ids": region_ids,
        "regions": [
            {
                "id": r["id"],
                "source_ids": r["source_ids"],
                "target_ids": r["target_ids"],
                "source_text": r["source_text"],
                "target_text": r["target_text"],
                "prev_context": r.get("prev_source", ""),
                "next_context": r.get("next_source", ""),
                "risk": r.get("risk", []),
            }
            for r in batch_regions
        ],
    }
    try:
        res = local.audit_bilingual(payload, max_tokens=max_tokens)
    except Exception:
        return [], [], batch_regions, True

    usage_ok = True
    if hasattr(res, "usage") and res.usage is not None:
        usage_ok = _merge_usage(usage, res.usage)
    else:
        for attr_in, key in (
            ("prompt_tokens", "input_tokens"),
            ("completion_tokens", "output_tokens"),
        ):
            val = getattr(res, attr_in, None)
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                usage[key] = usage.get(key, 0) + val

    raw_text = (
        res.content
        if hasattr(res, "content")
        else (res.text if hasattr(res, "text") else str(res))
    )
    if is_cut(res):
        if len(batch_regions) == 1:
            return [], [], batch_regions, not usage_ok
        mid = len(batch_regions) // 2
        l_ids, l_f, l_u, l_unk = _run_batch_with_split(
            batch_regions[:mid],
            chapter_id=chapter_id,
            candidate_hash=candidate_hash,
            local=local,
            max_tokens=max_tokens,
            usage=usage,
        )
        r_ids, r_f, r_u, r_unk = _run_batch_with_split(
            batch_regions[mid:],
            chapter_id=chapter_id,
            candidate_hash=candidate_hash,
            local=local,
            max_tokens=max_tokens,
            usage=usage,
        )
        return l_ids + r_ids, l_f + r_f, l_u + r_u, (l_unk or r_unk)

    try:
        parsed = parse_audit(
            raw_text,
            {
                "chapter_id": chapter_id,
                "candidate_hash": candidate_hash,
                "checked_ids": region_ids,
            },
        )
    except (ValueError, TypeError, json.JSONDecodeError):
        if len(batch_regions) == 1:
            return [], [], batch_regions, not usage_ok
        mid = len(batch_regions) // 2
        l_ids, l_f, l_u, l_unk = _run_batch_with_split(
            batch_regions[:mid],
            chapter_id=chapter_id,
            candidate_hash=candidate_hash,
            local=local,
            max_tokens=max_tokens,
            usage=usage,
        )
        r_ids, r_f, r_u, r_unk = _run_batch_with_split(
            batch_regions[mid:],
            chapter_id=chapter_id,
            candidate_hash=candidate_hash,
            local=local,
            max_tokens=max_tokens,
            usage=usage,
        )
        return l_ids + r_ids, l_f + r_f, l_u + r_u, (l_unk or r_unk)

    return parsed["checked_ids"], parsed["findings"], [], not usage_ok


def _target_allowed_lines(vi: str, region: dict[str, Any] | None) -> list[int]:
    if not region:
        return []
    offsets = region.get("offsets") or {}
    t_off = offsets.get("target")
    if not isinstance(t_off, (list, tuple)) or len(t_off) != 2:
        return []
    start, end = int(t_off[0]), int(t_off[1])
    if end <= start:
        return []
    # Map char span [start, end) to 1-indexed line numbers in vi.
    start_line = (vi[:start]).count("\n") + 1
    end_trimmed = max(start, end - 1)
    # Exclude trailing newline belonging to the last line itself.
    if end > start and end <= len(vi) and vi[end - 1] == "\n":
        end_trimmed = max(start, end - 2)
    end_line = (vi[:end_trimmed]).count("\n") + 1
    return list(range(start_line, end_line + 1))


def _match_region(
    finding: dict[str, Any], regions: list[dict[str, Any]]
) -> dict[str, Any] | None:
    rid = finding.get("region_id")
    if rid:
        hit = next((r for r in regions if r.get("id") == rid), None)
        if hit is not None:
            return hit
    f_src_set = set(finding.get("source_ids") or [])
    if f_src_set:
        hit = next(
            (r for r in regions if f_src_set & set(r.get("source_ids") or [])),
            None,
        )
        if hit is not None:
            return hit
    f_tgt_set = set(finding.get("target_ids") or [])
    if f_tgt_set:
        return next(
            (r for r in regions if f_tgt_set & set(r.get("target_ids") or [])),
            None,
        )
    return None


def _sanitize_review_patches(raw_patches: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_patches, list):
        return []
    clean: list[dict[str, Any]] = []
    seen_lines: set[int] = set()
    for item in raw_patches:
        if not isinstance(item, dict):
            continue
        ln = item.get("line")
        txt = item.get("text")
        if (
            isinstance(ln, int)
            and not isinstance(ln, bool)
            and ln >= 1
            and ln not in seen_lines
            and isinstance(txt, str)
            and txt.strip()
        ):
            seen_lines.add(ln)
            clean.append({"line": ln, "text": txt.strip()})
    return clean


def audit_candidate(
    raw: str,
    vi: str,
    ctx: dict[str, Any],
    *,
    local: object,
    review: object,
) -> dict[str, Any]:
    """Run selective or full bilingual QA and verify semantic suspicions via agy."""
    chapter_id = int(ctx.get("chapter_id", 0))
    mode = str(ctx.get("qa_mode") or "selective")
    slot = int(ctx.get("slot") or 16384)
    candidate_hash = sha256((vi or "").encode("utf-8")).hexdigest()
    max_tokens = int(ctx.get("audit_max_tokens") or 2048)

    regions = align(raw, vi)
    batches = audit_batches(regions, mode, slot)
    required_ids = (
        {r["id"] for r in regions}
        if mode == "full"
        else {r["id"] for r in regions if r.get("risk") or r.get("uncertain")}
    )

    checked_ids: list[str] = []
    local_findings: list[dict[str, Any]] = []
    unresolved_regions: list[dict[str, Any]] = []
    usage: dict[str, int] = {}
    usage_unknown = False

    for batch in batches:
        c_ids, f_list, u_regs, u_unk = _run_batch_with_split(
            batch["regions"],
            chapter_id=chapter_id,
            candidate_hash=candidate_hash,
            local=local,
            max_tokens=max_tokens,
            usage=usage,
        )
        checked_ids.extend(c_ids)
        local_findings.extend(f_list)
        unresolved_regions.extend(u_regs)
        if u_unk:
            usage_unknown = True

    # Attach 1-indexed target allowed_lines to every finding matching an aligned region.
    enriched_findings: list[dict[str, Any]] = []
    for f in local_findings:
        matched_reg = _match_region(f, regions)
        allowed = _target_allowed_lines(vi, matched_reg)
        item = {**f}
        if matched_reg is not None and not item.get("region_id"):
            item["region_id"] = matched_reg["id"]
        if allowed:
            item["allowed_lines"] = allowed
        enriched_findings.append(item)
    local_findings = enriched_findings

    # Only error/critical semantic findings escalate to independent agy verification;
    # warnings remain local unverified warnings without spending cloud tokens.
    needs_verify = [
        f
        for f in local_findings
        if f["severity"] in ("error", "critical")
        and f["code"] not in _DETERMINISTIC_CODES
    ]
    verified_findings: list[dict[str, Any]] = []
    for f in local_findings:
        if f["code"] in _DETERMINISTIC_CODES and f["severity"] in ("error", "critical"):
            verified_findings.append(
                {**f, "confirmed": True, "origin": "deterministic"}
            )
        elif f["severity"] == "warning" and f["code"] not in _DETERMINISTIC_CODES:
            verified_findings.append(
                {
                    **f,
                    "severity": "warning",
                    "confirmed": False,
                    "origin": "local_warning",
                }
            )
        elif f["severity"] == "info":
            verified_findings.append({**f, "confirmed": False, "origin": "local_info"})

    status = "ok"
    review_patches: list[dict[str, Any]] = []
    if (needs_verify or unresolved_regions) and review is not None:

        def _finding_sig(
            item: dict[str, Any],
        ) -> tuple[str, str, tuple[str, ...], tuple[str, ...]]:
            return (
                str(item.get("code") or ""),
                str(item.get("reason_code") or ""),
                tuple(sorted(str(x) for x in (item.get("source_ids") or []))),
                tuple(sorted(str(x) for x in (item.get("target_ids") or []))),
            )

        # Attach full aligned bilingual evidence + read-only neighbor context for agy verifier.
        suspicion_evidence: list[dict[str, Any]] = []
        for f in needs_verify:
            matched_reg = _match_region(f, regions)
            ev: dict[str, Any] = {**f}
            if matched_reg is not None:
                ev.update(
                    {
                        "region_id": matched_reg["id"],
                        "source_text": matched_reg["source_text"],
                        "target_text": matched_reg["target_text"],
                        "prev_source": matched_reg.get("prev_source", ""),
                        "next_source": matched_reg.get("next_source", ""),
                        "prev_target": matched_reg.get("prev_target", ""),
                        "next_target": matched_reg.get("next_target", ""),
                    }
                )
            suspicion_evidence.append(ev)

        unresolved_evidence = [
            {
                "id": r["id"],
                "source_ids": r["source_ids"],
                "target_ids": r["target_ids"],
                "source_text": r["source_text"],
                "target_text": r["target_text"],
                "prev_source": r.get("prev_source", ""),
                "next_source": r.get("next_source", ""),
                "allowed_lines": _target_allowed_lines(vi, r),
            }
            for r in unresolved_regions
        ]
        rev_payload = {
            "chapter_id": chapter_id,
            "candidate_hash": candidate_hash,
            "suspicions": suspicion_evidence,
            "unresolved_region_ids": [r["id"] for r in unresolved_regions],
            "unresolved_regions": unresolved_evidence,
        }
        rev_resp = (
            review(rev_payload) if callable(review) else review.request(rev_payload)
        )
        if isinstance(rev_resp, dict) and rev_resp.get("status") in (
            "paused",
            "quota_wait_5h",
        ):
            status = rev_resp["status"]
            # Preserve unverified suspicions as warnings (never drop silently)
            for f in needs_verify:
                verified_findings.append(
                    {
                        **f,
                        "severity": "warning",
                        "confirmed": False,
                        "origin": "unverified_paused",
                    }
                )
        elif isinstance(rev_resp, dict) and rev_resp.get("status") == "ok":
            rev_body = rev_resp.get("result") or {}
            review_patches = _sanitize_review_patches(rev_body.get("patches"))
            confirmed_keys = {
                _finding_sig(c)
                for c in (rev_body.get("confirmed") or [])
                if isinstance(c, dict)
            }
            rejected_keys = {
                _finding_sig(r)
                for r in (rev_body.get("rejected") or [])
                if isinstance(r, dict)
            }
            for f in needs_verify:
                key = _finding_sig(f)
                if key in confirmed_keys:
                    verified_findings.append(
                        {**f, "confirmed": True, "origin": "agy_verified"}
                    )
                elif key in rejected_keys:
                    # Confirmed false positive is logged as info only
                    verified_findings.append(
                        {
                            **f,
                            "severity": "info",
                            "confirmed": False,
                            "origin": "agy_rejected",
                        }
                    )
                else:
                    # Lack of confirmation evidence keeps warning for user review
                    verified_findings.append(
                        {
                            **f,
                            "severity": "warning",
                            "confirmed": False,
                            "origin": "unverified_kept",
                        }
                    )
            if rev_body.get("covered_unresolved_ids"):
                covered = set(rev_body["covered_unresolved_ids"])
                checked_ids.extend(
                    r["id"] for r in unresolved_regions if r["id"] in covered
                )
                unresolved_regions = [
                    r for r in unresolved_regions if r["id"] not in covered
                ]
            _merge_usage(usage, rev_resp.get("usage"))
        else:
            for f in needs_verify:
                verified_findings.append(
                    {
                        **f,
                        "severity": "warning",
                        "confirmed": False,
                        "origin": "unverified_error",
                    }
                )
    else:
        for f in needs_verify:
            verified_findings.append(
                {
                    **f,
                    "severity": "warning",
                    "confirmed": False,
                    "origin": "no_reviewer",
                }
            )

    coverage_ok = validate_coverage(required_ids, checked_ids)
    if status == "ok" and (not coverage_ok or unresolved_regions):
        status = "incomplete"

    return {
        "status": status,
        "mode": mode,
        "chapter_id": chapter_id,
        "candidate_hash": candidate_hash,
        "coverage": {
            "required": sorted(required_ids),
            "checked": sorted(set(checked_ids)),
            "complete": coverage_ok and not unresolved_regions,
            "unresolved_ids": [r["id"] for r in unresolved_regions],
        },
        "findings": verified_findings,
        "raw_findings": local_findings,
        "public_findings": to_public_qa_findings(verified_findings),
        "review_patches": review_patches,
        "unresolved": [r["id"] for r in unresolved_regions],
        "usage": usage,
        "usage_unknown": usage_unknown,
        "regions": regions,
    }
