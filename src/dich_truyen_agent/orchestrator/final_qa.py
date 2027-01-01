"""Bounded post-save final QA repair loop (max 2 rounds) and manual manifest recovery."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import re
import time
from typing import Any

import yaml

from dich_truyen_agent.models import QAFinding, QAFindingType, QAReport
from dich_truyen_agent.orchestrator.easy_repair import _apply_line_patch
from dich_truyen_agent.orchestrator.models import SUPPORTED_EASY_REVISIONS
from dich_truyen_agent.orchestrator.qa_alignment import (
    align,
    dedup_leading_chapter_headers,
)
from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars
from dich_truyen_agent.qa import (
    _find_archaic_diction_hints,
    _find_archaic_modern_pronoun_hits,
)
from dich_truyen_agent.qa_queue import build_queue
from dich_truyen_agent.qa_transaction import (
    begin_revision,
    commit_revision,
    recover_revision,
    repair_pending,
)
from dich_truyen_agent.storage import atomic_write_text, atomic_write_yaml, sha256_file
from dich_truyen_agent.text_norm import (
    EAST_ASIAN_SCRIPT_RE,
    normalize_cjk_punctuation,
)

MAX_FINAL_QA_ROUNDS = 2
DEFAULT_QA_BATCH_MAX_CHAPTERS = 2
DEFAULT_QA_TAIL_MERGE_MAX_CJK = 3_600
DEFAULT_QA_BATCH_PAIR_MAX_CJK = 3_600
DEFAULT_QA_BATCH_TRIPLE_MAX_CJK = 7_500
DEFAULT_QA_TRIPLE_PAIR_MAX_CJK = 6_800
DEFAULT_QA_BATCH_MAX_CJK = DEFAULT_QA_BATCH_PAIR_MAX_CJK
DEFAULT_QA_MAX_WORKERS = 5
SEVERE_DEFECT_CODES: tuple[str, ...] = (
    "major_mistranslation",
    "negation_flip",
    "role_reversal",
    "wrong_canonical_name",
    "number_unit_error",
    "bracket_payload_error",
    "major_omission_or_hallucination",
)
_SRC_BK_RE = re.compile(r"【([^】]*)】")
_TGT_BK_RE = re.compile(r"\[([^\]]*)\]")
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
_CLOCK_ZERO_MIN_RE = re.compile(r"(?<!\d)(\d{1,2})[:：]00(?!\d)")
_GENRE_LABELS: dict[str, str] = {
    "tien_hiep": "tiểu thuyết tiên hiệp / cổ trang",
    "mat_the": "tiểu thuyết mạt thế / sinh tồn",
    "do_thi": "tiểu thuyết đô thị hiện đại",
}


def _genre_label_for_style(style_name: str, tone: str) -> str:
    key = str(style_name or "").strip().lower()
    if key in _GENRE_LABELS:
        return _GENRE_LABELS[key]
    if str(tone or "").strip().lower() == "archaic":
        return "tiểu thuyết cổ trang"
    return "tiểu thuyết Trung–Việt"


def _repair_digest(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(raw.encode("utf-8")).hexdigest()


def _translation_path(root: Path, chapter_id: int) -> Path:
    cat_path = Path(root) / "chapters.yaml"
    if cat_path.is_file():
        loaded = yaml.safe_load(cat_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("chapters"), list):
            for entry in loaded["chapters"]:
                if isinstance(entry, dict) and int(entry.get("chapter_id", -1)) == int(
                    chapter_id
                ):
                    fname = str(entry.get("translation_filename") or "").strip()
                    if fname:
                        return Path(root) / "translations" / fname
    for cand in (
        f"translations/chuong-{int(chapter_id):04d}.txt",
        f"translations/chapter-{int(chapter_id):04d}.txt",
    ):
        p = Path(root) / cand
        if p.is_file():
            return p
    return Path(root) / f"translations/chapter-{int(chapter_id):04d}.txt"


def _safe_manifest_entry_path(root: Path, rel_path: str) -> Path:
    if not rel_path or ".." in Path(rel_path).parts or Path(rel_path).is_absolute():
        raise ValueError(f"unsafe manifest entry path: {rel_path!r}")
    root_abs = Path(root).absolute()
    target = root_abs / rel_path
    if target.is_symlink():
        raise ValueError(f"symlink rejected in manual manifest: {rel_path!r}")
    if not target.resolve().is_relative_to(root_abs.resolve()):
        raise ValueError(f"path escapes workspace: {rel_path!r}")
    if not target.is_file():
        raise ValueError(f"manual manifest file missing: {rel_path!r}")
    return target


def validate_manual_manifest(
    root: Path,
    manifest: Path,
    group: dict[str, Any],
) -> dict[int, str]:
    """Validate an operator-supplied manual recovery manifest for a blocked group."""
    root = Path(root)
    manifest = Path(manifest)
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError("manual manifest must be a regular non-symlink file")
    if not manifest.resolve().is_relative_to(root.resolve()):
        raise ValueError("manual manifest must reside inside the workspace")

    data = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("manual manifest must be a JSON object")
    if data.get("group_id") != group.get("group_id"):
        raise ValueError(
            f"group_id mismatch: expected {group.get('group_id')!r}, got {data.get('group_id')!r}"
        )

    allowed_ids = {int(c) for c in (group.get("chapter_ids") or [])}
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        raise ValueError("manual manifest requires non-empty entries list")

    replacements: dict[int, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("manual manifest entry must be an object")
        cid = int(entry["chapter_id"])
        if allowed_ids and cid not in allowed_ids:
            raise ValueError(f"unauthorized chapter {cid} in manual manifest")
        if cid in replacements:
            raise ValueError(f"duplicate chapter {cid} in manual manifest")
        if not entry.get("finding_ids"):
            raise ValueError(f"chapter {cid} missing finding_ids in manual manifest")

        cur_file = _translation_path(root, cid)
        if not cur_file.is_file():
            raise ValueError(f"current translation missing for chapter {cid}")
        cur_hash = sha256_file(cur_file)
        if entry.get("base_hash") != cur_hash:
            raise ValueError(
                f"stale base_hash for chapter {cid}: expected {cur_hash}, got {entry.get('base_hash')}"
            )

        prop_path = _safe_manifest_entry_path(root, str(entry.get("path") or ""))
        actual_sha = sha256_file(prop_path)
        if entry.get("proposed_sha256") != actual_sha:
            raise ValueError(
                f"proposed_sha256 mismatch for chapter {cid}: expected {actual_sha}"
            )
        replacements[cid] = prop_path.read_text(encoding="utf-8")

    if allowed_ids and set(replacements) != allowed_ids:
        raise ValueError(
            f"manual manifest incomplete for group {group.get('group_id')}: "
            f"expected {sorted(allowed_ids)}, got {sorted(replacements)}"
        )
    return replacements


def _write_repair_report(
    root: Path,
    *,
    status: str,
    rounds: int,
    revisions: list[str],
    blocked_groups: list[str],
    error_code: str | None,
) -> tuple[Path, str]:
    payload = {
        "schema_version": 1,
        "status": status,
        "rounds": int(rounds),
        "revisions": list(revisions),
        "blocked_groups": list(blocked_groups),
        "error_code": error_code,
    }
    digest = _repair_digest(payload)
    payload["repair_digest"] = digest
    out_path = Path(root) / "reports" / "qa-repair.yaml"
    atomic_write_text(
        out_path, yaml.safe_dump(payload, allow_unicode=True, sort_keys=True)
    )
    return out_path, digest


def _write_public_qa_report(root: Path, findings: list[dict[str, Any]]) -> Path:
    qa_findings = [
        QAFinding(
            chapter_id=max(1, int(f.get("chapter_id", 1))),
            finding_type=QAFindingType.SEMANTIC,
            severity="error"
            if str(f.get("severity") or "").lower() in ("error", "critical")
            else "warning",
            message=f"QA finding ({f.get('reason_code') or f.get('code') or 'qa'}) on chapter {f.get('chapter_id')}.",
            details={
                "reason_code": str(f.get("reason_code") or f.get("code") or "qa"),
                "internal_severity": str(f.get("severity") or "warning").lower(),
            },
        )
        for f in findings
        if str(f.get("severity") or "").lower() != "info"
    ]
    err_cnt = sum(1 for f in qa_findings if f.severity == "error")
    warn_cnt = sum(1 for f in qa_findings if f.severity == "warning")
    rep = QAReport(
        summary={
            "findings_count": len(qa_findings),
            "error_count": err_cnt,
            "warning_count": warn_cnt,
            "passed": err_cnt == 0,
        },
        findings=qa_findings,
    )
    out = Path(root) / "reports" / "qa-report.yaml"
    atomic_write_yaml(out, rep)
    return out


def _finding_signature(findings: list[dict[str, Any]]) -> tuple[tuple[Any, ...], ...]:
    return tuple(
        sorted(
            (
                int(f.get("chapter_id", 0)),
                str(f.get("reason_code") or f.get("code") or ""),
                str(f.get("content_hash") or ""),
            )
            for f in findings
            if str(f.get("severity") or "").lower() in ("error", "critical")
        )
    )


def run_final_qa(
    root: Path,
    ctx: dict[str, Any],
    *,
    mode: str,
    manifest: Path | None = None,
) -> dict[str, Any]:
    """Run final post-save QA with at most 2 persistent repair rounds across resume."""
    if mode not in ("report", "auto"):
        raise ValueError(f"invalid final QA mode {mode!r}; expected 'report' or 'auto'")

    root = Path(root)
    store = ctx.get("store")
    scope = str(ctx.get("scope_digest") or "")
    epoch = int(ctx.get("epoch", 0))

    # Load persisted round counter first (never erase history on blocked recovery).
    rounds = 0
    revisions: list[str] = []
    if store is not None and scope:
        saved_state = store.load(scope)["state"]
        rounds = int(saved_state.get("final_qa_rounds", 0))
        revisions = list(saved_state.get("final_qa_revisions", []))

    # Recover any pending revision journal before reading or scanning.
    rec_status = recover_revision(root)
    if rec_status == "blocked" or repair_pending(root):
        rep_path, digest = _write_repair_report(
            root,
            status="blocked",
            rounds=rounds,
            revisions=revisions,
            blocked_groups=["pending_or_blocked_revision"],
            error_code="revision_blocked",
        )
        return {
            "status": "blocked",
            "report_path": str(rep_path),
            "rounds": rounds,
            "error_code": "revision_blocked",
            "repair_digest": digest,
        }

    def _persist_rounds(new_rounds: int, new_revs: list[str]) -> None:
        if store is not None and scope:
            store.update_scope_state(
                scope,
                {
                    "final_qa_rounds": int(new_rounds),
                    "final_qa_revisions": list(new_revs),
                },
            )

    scan_fn = ctx.get("scan_findings")
    if not callable(scan_fn):
        raise ValueError("final QA requires callable ctx['scan_findings']")

    findings = list(scan_fn(root))
    _write_public_qa_report(root, findings)

    errors = [
        f
        for f in findings
        if str(f.get("severity") or "").lower() in ("error", "critical")
    ]

    # Manual manifest path: strictly on content needs_repair, no extra auto-repair rounds.
    if manifest is not None:
        if not errors:
            rep_path, digest = _write_repair_report(
                root,
                status="blocked",
                rounds=rounds,
                revisions=revisions,
                blocked_groups=[],
                error_code="manifest_not_allowed_without_errors",
            )
            return {
                "status": "blocked",
                "report_path": str(rep_path),
                "rounds": rounds,
                "error_code": "manifest_not_allowed_without_errors",
                "repair_digest": digest,
            }
        group = ctx.get("manual_group") or {
            "group_id": "manual",
            "chapter_ids": sorted({int(f["chapter_id"]) for f in errors}),
        }
        try:
            replacements = validate_manual_manifest(root, manifest, group)
        except (ValueError, OSError, json.JSONDecodeError) as err:
            rep_path, digest = _write_repair_report(
                root,
                status="blocked",
                rounds=rounds,
                revisions=revisions,
                blocked_groups=[str(group.get("group_id"))],
                error_code="invalid_manual_manifest",
            )
            return {
                "status": "blocked",
                "report_path": str(rep_path),
                "rounds": rounds,
                "error_code": "invalid_manual_manifest",
                "error_message": str(err),
                "repair_digest": digest,
            }
        verifier = ctx.get("verify_manual")
        if callable(verifier):
            v_res = verifier(group, replacements)
            if not (v_res.get("ok") if isinstance(v_res, dict) else bool(v_res)):
                rep_path, digest = _write_repair_report(
                    root,
                    status="blocked",
                    rounds=rounds,
                    revisions=revisions,
                    blocked_groups=[str(group.get("group_id"))],
                    error_code="manual_verification_failed",
                )
                return {
                    "status": "blocked",
                    "report_path": str(rep_path),
                    "rounds": rounds,
                    "error_code": "manual_verification_failed",
                    "repair_digest": digest,
                }
        rev = begin_revision(
            root, {**group, "scope_digest": scope, "epoch": epoch}, replacements
        )
        commit_revision(root, rev)
        revisions.append(rev)
        if store is not None and scope and hasattr(store, "resolve_findings"):
            store.resolve_findings(scope, sorted(replacements))
        _persist_rounds(rounds, revisions)
        post = list(scan_fn(root))
        _write_public_qa_report(root, post)
        still_err = any(
            str(f.get("severity") or "").lower() in ("error", "critical") for f in post
        )
        status = "blocked" if still_err else "ok"
        err_code = "needs_repair" if still_err else None
        rep_path, digest = _write_repair_report(
            root,
            status=status,
            rounds=rounds,
            revisions=revisions,
            blocked_groups=[str(group.get("group_id"))] if still_err else [],
            error_code=err_code,
        )
        return {
            "status": status,
            "report_path": str(rep_path),
            "rounds": rounds,
            "error_code": err_code,
            "repair_digest": digest,
        }

    # Report-only or clean/warning-only -> ZERO repair calls.
    if mode == "report" or not errors:
        status = "blocked" if errors else "ok"
        err_code = "needs_repair" if errors else None
        rep_path, digest = _write_repair_report(
            root,
            status=status,
            rounds=rounds,
            revisions=revisions,
            blocked_groups=[],
            error_code=err_code,
        )
        return {
            "status": status,
            "report_path": str(rep_path),
            "rounds": rounds,
            "error_code": err_code,
            "repair_digest": digest,
            "warnings": sum(
                1 for f in findings if str(f.get("severity") or "").lower() == "warning"
            ),
        }

    prov_fn = ctx.get("provenance")
    repair_group_fn = ctx.get("repair_group")
    verify_agy_dep_fn = ctx.get("verify_agy_dependency")
    blocked_groups: list[str] = []
    prev_sig: tuple[tuple[Any, ...], ...] | None = None

    while rounds < MAX_FINAL_QA_ROUNDS and errors:
        cur_sig = _finding_signature(errors)
        if prev_sig is not None and cur_sig == prev_sig:
            break
        prev_sig = cur_sig

        prov = prov_fn(root) if callable(prov_fn) else dict(ctx.get("provenance") or {})
        try:
            jobs = build_queue(errors, prov, rounds + 1)
        except ValueError:
            blocked_groups.append("queue_blocked")
            break
        if not jobs:
            break

        # Cluster jobs by group_id in ascending chapter order.
        grouped: dict[str, list[dict[str, Any]]] = {}
        for job in jobs:
            grouped.setdefault(job["group_id"], []).append(job)

        chapter_prov = {int(k): v for k, v in (prov.get("chapters") or {}).items()}
        next_round = rounds + 1
        any_committed = False

        for gid, g_jobs in grouped.items():
            dep_ids = sorted({d for j in g_jobs for d in j["dependencies"]})
            agy_deps = [
                d
                for d in dep_ids
                if chapter_prov.get(d, {}).get("revision")
                not in SUPPORTED_EASY_REVISIONS
            ]
            # Never send pure-agy dependent chapters to Gemma; fail closed if verifier missing.
            if agy_deps:
                if not callable(verify_agy_dep_fn):
                    blocked_groups.append(gid)
                    continue
                dep_res = verify_agy_dep_fn(agy_deps, g_jobs)
                if isinstance(dep_res, dict) and dep_res.get("status") in (
                    "paused",
                    "quota_wait_5h",
                ):
                    rep_path, digest = _write_repair_report(
                        root,
                        status=dep_res["status"],
                        rounds=rounds,
                        revisions=revisions,
                        blocked_groups=blocked_groups,
                        error_code=dep_res.get("error_code"),
                    )
                    return {
                        "status": dep_res["status"],
                        "report_path": str(rep_path),
                        "rounds": rounds,
                        "error_code": dep_res.get("error_code"),
                        "repair_digest": digest,
                    }
                if not (
                    dep_res.get("ok") if isinstance(dep_res, dict) else bool(dep_res)
                ):
                    blocked_groups.append(gid)
                    continue

            texts = {
                j["chapter_id"]: _translation_path(root, j["chapter_id"]).read_text(
                    encoding="utf-8"
                )
                for j in g_jobs
            }
            if not callable(repair_group_fn):
                blocked_groups.append(gid)
                continue

            rep_resp = repair_group_fn(
                {
                    "group_id": gid,
                    "chapter_ids": sorted(texts),
                    "dependencies": dep_ids,
                    "agy_dependencies": agy_deps,
                },
                texts,
                next_round,
            )
            if isinstance(rep_resp, dict) and rep_resp.get("status") in (
                "paused",
                "quota_wait_5h",
            ):
                # Quota pause MUST NOT consume an extra repair round.
                rep_path, digest = _write_repair_report(
                    root,
                    status=rep_resp["status"],
                    rounds=rounds,
                    revisions=revisions,
                    blocked_groups=blocked_groups,
                    error_code=rep_resp.get("error_code"),
                )
                return {
                    "status": rep_resp["status"],
                    "report_path": str(rep_path),
                    "rounds": rounds,
                    "error_code": rep_resp.get("error_code"),
                    "repair_digest": digest,
                }
            if not isinstance(rep_resp, dict) or rep_resp.get("status") != "ok":
                blocked_groups.append(gid)
                continue

            replacements = {
                int(k): str(v) for k, v in (rep_resp.get("replacements") or {}).items()
            }
            if not replacements:
                blocked_groups.append(gid)
                continue

            rev = begin_revision(
                root,
                {"group_id": gid, "scope_digest": scope, "epoch": epoch},
                replacements,
            )
            commit_revision(root, rev)
            revisions.append(rev)
            if store is not None and scope and hasattr(store, "resolve_findings"):
                store.resolve_findings(scope, sorted(replacements))
            any_committed = True

        if not any_committed:
            break

        rounds = next_round
        _persist_rounds(rounds, revisions)
        findings = list(scan_fn(root))
        _write_public_qa_report(root, findings)
        errors = [
            f
            for f in findings
            if str(f.get("severity") or "").lower() in ("error", "critical")
        ]

    status = "blocked" if errors else "ok"
    err_code = "needs_repair" if errors else None
    rep_path, digest = _write_repair_report(
        root,
        status=status,
        rounds=rounds,
        revisions=revisions,
        blocked_groups=blocked_groups,
        error_code=err_code,
    )
    return {
        "status": status,
        "report_path": str(rep_path),
        "rounds": rounds,
        "error_code": err_code,
        "repair_digest": digest,
        "blocked_groups": blocked_groups,
    }


def batch_easy_chapters_for_qa(
    chapters: list[dict[str, Any]],
    *,
    max_chapters: int = DEFAULT_QA_BATCH_MAX_CHAPTERS,
    max_cjk: int = DEFAULT_QA_BATCH_MAX_CJK,
    pair_max_cjk: int | None = None,
) -> list[list[dict[str, Any]]]:
    """Group prose easy chapters in ascending order with anti-orphan tail rebalancing."""
    ordered = sorted(
        (c for c in chapters if not c.get("is_note")),
        key=lambda item: int(item["chapter_id"]),
    )
    eff_pair_max = (
        pair_max_cjk
        if pair_max_cjk is not None
        else (
            DEFAULT_QA_TRIPLE_PAIR_MAX_CJK
            if max_cjk == DEFAULT_QA_BATCH_TRIPLE_MAX_CJK and max_chapters >= 3
            else max_cjk
        )
    )
    batches: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_cjk = 0
    for ch in ordered:
        ch_cjk = max(0, int(ch.get("cjk", 0)))
        cap_for_next = eff_pair_max if len(cur) == 1 else max_cjk
        if cur and (len(cur) >= max_chapters or cur_cjk + ch_cjk > cap_for_next):
            batches.append(cur)
            cur = [ch]
            cur_cjk = ch_cjk
        else:
            cur.append(ch)
            cur_cjk += ch_cjk
    if cur:
        batches.append(cur)

    # Anti-orphan tail rebalance: [3, 1] -> [2, 2], [3, 3, 1] -> [3, 2, 2]
    if len(batches) >= 2 and len(batches[-1]) == 1 and len(batches[-2]) == 3:
        moved = batches[-2][-1]
        if int(moved.get("cjk", 0)) + int(batches[-1][0].get("cjk", 0)) <= eff_pair_max:
            batches[-2].pop()
            batches[-1].insert(0, moved)
    # Short-chapter tail merge: [..., 2, 1] -> [..., 3] when combined <= 6,000 CJK
    if (
        max_chapters == 2
        and len(batches) >= 2
        and len(batches[-1]) == 1
        and len(batches[-2]) == 2
    ):
        tail_cjk = sum(max(0, int(c.get("cjk", 0))) for c in batches[-2] + batches[-1])
        if tail_cjk <= DEFAULT_QA_TAIL_MERGE_MAX_CJK:
            batches[-2].extend(batches.pop())
    return batches


def _bracket_num_counter(bks: list[str]) -> Counter[str]:
    return Counter(
        n.replace(",", ".")
        for bk in bks
        for n in _NUM_RE.findall(_CLOCK_ZERO_MIN_RE.sub(r"\1", bk))
    )


def _has_bracket_deficit(raw: str, vi: str) -> bool:
    src_bks = _SRC_BK_RE.findall(raw or "")
    if not src_bks:
        return False
    tgt_bks = _TGT_BK_RE.findall(vi or "")
    if len(tgt_bks) < len(src_bks):
        return True
    if any(not b.strip() for b in tgt_bks):
        return True
    return (
        sum((_bracket_num_counter(src_bks) - _bracket_num_counter(tgt_bks)).values())
        > 0
    )


def validate_bilingual_patch_with_meta(
    raw: str,
    base_vi: str,
    patches: list[dict[str, Any]],
    *,
    tone: str = "",
    rejected_aliases: set[str] | None = None,
) -> tuple[str | None, int]:
    """Apply valid 1-indexed line patches (per-line salvage) with non-regressing bracket checks."""
    if not patches:
        return None, 0
    base_lines = base_vi.splitlines()
    is_archaic = str(tone or "").strip().lower() == "archaic"
    patch_map: dict[int, str] = {}
    dropped = 0

    for item in patches:
        if not isinstance(item, dict):
            dropped += 1
            continue
        ln = item.get("line")
        txt = item.get("text")
        if (
            not isinstance(ln, int)
            or isinstance(ln, bool)
            or not (1 <= ln <= len(base_lines))
            or not isinstance(txt, str)
            or not txt.strip()
            or "\n" in txt
            or "\r" in txt
        ):
            dropped += 1
            continue
        norm_txt = normalize_cjk_punctuation(txt.strip())
        if EAST_ASIAN_SCRIPT_RE.search(norm_txt):
            dropped += 1
            continue
        orig_ln = base_lines[ln - 1]
        if rejected_aliases and any(
            alias and alias in norm_txt and alias not in orig_ln
            for alias in rejected_aliases
        ):
            dropped += 1
            continue
        if (
            is_archaic
            and ln >= 2
            and _find_archaic_modern_pronoun_hits(f"\n{norm_txt}")
        ):
            dropped += 1
            continue
        patch_map[ln] = norm_txt

    if not patch_map:
        return None, dropped

    allowed = set(patch_map)
    patched_lines, intact = _apply_line_patch(base_lines, patch_map, allowed)
    if not intact:
        return None, dropped + len(patch_map)

    trailing_nl = "\n" if base_vi.endswith("\n") else ""
    candidate = "\n".join(patched_lines) + trailing_nl

    # Non-regression chapter-level bracket check (never drops clean fixes for unrelated pre-existing defects)
    src_bks = _SRC_BK_RE.findall(raw or "")
    if src_bks:
        before_bks = _TGT_BK_RE.findall(base_vi)
        after_bks = _TGT_BK_RE.findall(candidate)
        if len(after_bks) < min(len(src_bks), len(before_bks)):
            return None, dropped + len(patch_map)
        before_empty = sum(1 for b in before_bks if not b.strip())
        after_empty = sum(1 for b in after_bks if not b.strip())
        if after_empty > before_empty:
            return None, dropped + len(patch_map)
        src_nums = _bracket_num_counter(src_bks)
        before_missing = sum((src_nums - _bracket_num_counter(before_bks)).values())
        after_missing = sum((src_nums - _bracket_num_counter(after_bks)).values())
        if after_missing > before_missing:
            return None, dropped + len(patch_map)

    return (candidate if candidate != base_vi else None), dropped


def validate_bilingual_patch(
    raw: str,
    base_vi: str,
    patches: list[dict[str, Any]],
    *,
    tone: str = "",
    rejected_aliases: set[str] | None = None,
) -> str | None:
    """Backward-compatible wrapper returning only the patched text or None."""
    patched, _dropped = validate_bilingual_patch_with_meta(
        raw,
        base_vi,
        patches,
        tone=tone,
        rejected_aliases=rejected_aliases,
    )
    return patched


def _raw_path(root: Path, chapter_id: int) -> Path:
    cat_path = Path(root) / "chapters.yaml"
    if cat_path.is_file():
        loaded = yaml.safe_load(cat_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("chapters"), list):
            for entry in loaded["chapters"]:
                if isinstance(entry, dict) and int(entry.get("chapter_id", -1)) == int(
                    chapter_id
                ):
                    fname = str(entry.get("raw_filename") or "").strip()
                    if fname:
                        return Path(root) / "raw" / fname
    for cand in (
        f"raw/chuong-{int(chapter_id):04d}.txt",
        f"raw/chapter-{int(chapter_id):04d}.txt",
    ):
        p = Path(root) / cand
        if p.is_file():
            return p
    return Path(root) / f"raw/chapter-{int(chapter_id):04d}.txt"


def _load_glossary_summary(root: Path, combined_raw: str) -> tuple[str, set[str]]:
    g_path = Path(root) / "glossary.yaml"
    if not g_path.is_file():
        return "", set()
    loaded = yaml.safe_load(g_path.read_text(encoding="utf-8")) or {}
    terms = loaded.get("terms") if isinstance(loaded, dict) else None
    if not isinstance(terms, dict):
        return "", set()
    lines: list[str] = []
    rejected: set[str] = set()
    for src, entry in terms.items():
        if src not in combined_raw:
            continue
        if isinstance(entry, dict):
            trans = str(entry.get("translation") or "").strip()
            cat = str(entry.get("category") or "term").strip()
            if trans:
                lines.append(f"- {src} => {trans} ({cat})")
            for a in entry.get("rejected_aliases") or []:
                if str(a).strip():
                    rejected.add(str(a).strip())
        elif isinstance(entry, str) and entry.strip():
            lines.append(f"- {src} => {entry.strip()}")
    return "\n".join(lines[:200]), rejected


def _format_interleaved_bilingual_with_last_region(
    raw: str, vi: str
) -> tuple[str, str | None]:
    """Interleave aligned Chinese source regions directly above exact 1-indexed Vietnamese lines."""
    regions = align(raw or "", vi or "")
    vi_lines_meta: list[tuple[int, int, int, str]] = []
    offset = 0
    for ln_no, raw_ln in enumerate((vi or "").splitlines(keepends=True), start=1):
        start = offset
        end = offset + len(raw_ln)
        offset = end
        stripped = raw_ln.rstrip("\r\n")
        if stripped.strip():
            vi_lines_meta.append((ln_no, start, end, stripped))

    blocks: list[str] = []
    emitted: set[int] = set()
    last_r_id: str | None = None
    for reg in regions:
        r_id = str(reg.get("id") or "r?")
        last_r_id = r_id
        s_ids = ",".join(str(x) for x in (reg.get("source_ids") or [])) or "none"
        src_txt = str(reg.get("source_text") or "").strip()
        t_start, t_end = (reg.get("offsets") or {}).get("target", (0, 0))
        matched_vi: list[str] = []
        if t_end > t_start:
            for ln_no, s, e, txt in vi_lines_meta:
                if ln_no not in emitted and s >= t_start and e <= t_end:
                    emitted.add(ln_no)
                    matched_vi.append(f"L{ln_no}: {txt}")
        header = (
            f"[{r_id} | {s_ids}] {src_txt}"
            if src_txt
            else f"[{r_id} | {s_ids}] (no source)"
        )
        if matched_vi:
            blocks.append(header + "\n" + "\n".join(matched_vi))
        else:
            blocks.append(header + "\n(missing translation)")

    extra_vi = [
        f"L{ln_no}: {txt}"
        for ln_no, _s, _e, txt in vi_lines_meta
        if ln_no not in emitted
    ]
    if extra_vi:
        blocks.append("[extra]\n" + "\n".join(extra_vi))
    return "\n\n".join(blocks), last_r_id


def format_interleaved_bilingual_chapter(raw: str, vi: str) -> str:
    """Interleave aligned Chinese source regions directly above exact 1-indexed Vietnamese lines."""
    return _format_interleaved_bilingual_with_last_region(raw, vi)[0]


OUTLIER_DEFECT_THRESHOLD = (
    0  # Deprecated: Pass-2 is rescue-only (brackets / dropped / rejected patches).
)


def _is_outlier_chapter(
    raw: str,
    vi: str,
    *,
    defects: list[Any],
    dropped_count: int,
    had_patches: bool,
    validated: str | None,
) -> bool:
    """Return True only when technical/patch rescue is needed after Pass-1."""
    del defects
    if _has_bracket_deficit(raw, vi):
        return True
    if dropped_count > 0:
        return True
    return bool(had_patches and validated is None)


def _build_bilingual_qa_prompt(
    ch_list: list[dict[str, Any]],
    *,
    gloss_excerpt: str,
    style_name: str,
    tone: str,
    chapter_revisions: dict[int, str] | None = None,
    rescue_note: str | None = None,
) -> tuple[str, dict[int, str | None]]:
    codes_str = ", ".join(SEVERE_DEFECT_CODES)
    is_archaic = str(tone or "").strip().lower() == "archaic"
    genre_label = _genre_label_for_style(style_name, tone)
    rev_map = chapter_revisions or {}

    ch_blocks: list[str] = []
    last_regions: dict[int, str | None] = {}
    for ch in ch_list:
        cid = int(ch["chapter_id"])
        interleaved, last_r_id = _format_interleaved_bilingual_with_last_region(
            ch["raw"], ch["vi"]
        )
        last_regions[cid] = last_r_id
        pronoun_block = ""
        hint_block = ""
        if is_archaic:
            hits = _find_archaic_modern_pronoun_hits(ch["vi"])
            if hits:
                refs = ", ".join(f"L{ln} ('{tok}')" for ln, tok, _ctx in hits)
                pronoun_block = (
                    "<archaic_pronoun_fixes_required>\n"
                    "Bắt buộc đưa các dòng sau vào patches để thay đại từ hiện đại "
                    f"sang đại từ cổ trang phù hợp ngữ cảnh (hắn/y/lão/ông/lão giả/người/nàng/ta...): {refs}\n"
                    "</archaic_pronoun_fixes_required>\n"
                )
            if rev_map.get(cid, "easy-v2") == "easy-v2":
                diction_hints = _find_archaic_diction_hints(ch["vi"])
                if diction_hints:
                    h_refs = ", ".join(f"L{ln} ('{tok}')" for ln, tok in diction_hints)
                    hint_block = (
                        "<archaic_diction_hints>\n"
                        "Gợi ý mềm từ ngữ có thể lệch sắc thái cổ trang: "
                        f"{h_refs}. Chỉ sửa trong patches nếu thực sự lạc giọng trong ngữ cảnh cổ trang; "
                        "giữ nguyên nếu phù hợp (các chỉnh sửa tùy chọn theo gợi ý này không cần ghi vào defects).\n"
                        "</archaic_diction_hints>\n"
                    )
        ch_blocks.append(
            f"=== CHAPTER {cid} ===\n"
            + pronoun_block
            + hint_block
            + f"<aligned_bilingual>\n{interleaved}\n</aligned_bilingual>"
        )

    archaic_mistranslation_note = (
        "; đặc biệt chú ý trợ từ phát ngữ cổ văn đầu câu như `夫...` = `Phàm/Ấy` "
        "(ví dụ `夫人者` = `Phàm con người`, tuyệt đối không dịch nhầm thành `Phu nhân`).\n"
        if is_archaic
        else ".\n"
    )
    style_exception_note = (
        "Nhóm B — Chuốt mượt đọc giải trí tự nhiên: ĐƯỢC PHÉP đưa thẳng vào `patches` "
        "(không bắt buộc ghi vào `defects` nếu không thuộc 7 mã lỗi trên) các dòng dịch bám cấu trúc "
        "tiếng Trung cứng nhắc (word-by-word), ghép chữ nghĩa đen gượng gạo, tối nghĩa, lủng củng "
        "hoặc lặp từ thô làm khựng mạch đọc. "
        "Riêng mọi dòng có đại từ hiện đại trong <archaic_pronoun_fixes_required> thì BẮT BUỘC sửa "
        "sang đại từ cổ trang phù hợp ngữ cảnh (hắn/y/lão/ông/lão giả/người/nàng/ta...) kể cả khi "
        "không có lỗi ngữ nghĩa nào khác, và các gợi ý trong <archaic_diction_hints> sửa khi lạc giọng cổ trang. "
        "Chốt chặn chống sửa lan man: giữ nguyên các dòng đã đúng nghĩa và đọc trôi chảy tự nhiên; "
        "chỉ đưa vào `patches` những dòng thực sự sai nghĩa/xưng hô/ngoặc hoặc gượng gạo, tối nghĩa "
        "(thông thường tối đa khoảng 15 dòng đáng sửa nhất mỗi chương, tuyệt đối không viết lại cả chương). "
        if is_archaic
        else "Nhóm B — Chuốt mượt đọc giải trí tự nhiên: ĐƯỢC PHÉP đưa thẳng vào `patches` "
        "(không bắt buộc ghi vào `defects` nếu không thuộc 7 mã lỗi trên) các dòng dịch bám cấu trúc "
        "tiếng Trung cứng nhắc (word-by-word), ghép chữ nghĩa đen gượng gạo, tối nghĩa, lủng củng "
        "hoặc lặp từ thô làm khựng mạch đọc. "
        "Chốt chặn chống sửa lan man: giữ nguyên các dòng đã đúng nghĩa và đọc trôi chảy tự nhiên; "
        "chỉ đưa vào `patches` những dòng thực sự sai nghĩa/ngoặc hoặc gượng gạo, tối nghĩa "
        "(thông thường tối đa khoảng 15 dòng đáng sửa nhất mỗi chương, tuyệt đối không viết lại cả chương). "
    )
    archaic_patch_guard = (
        ", không dùng đại từ hiện đại nếu tone cổ trang" if is_archaic else ""
    )
    rescue_block = (
        f"\n<rescue_context>\n{rescue_note.strip()}\n</rescue_context>\n"
        if rescue_note and rescue_note.strip()
        else ""
    )

    prompt = (
        f"Bạn là biên tập viên song ngữ Trung–Việt ĐỘC LẬP cho {genre_label}, "
        "ưu tiên chất lượng đọc giải trí: ĐÚNG NGHĨA, TỰ NHIÊN, TRÔI CHẢY. "
        "Mỗi đoạn nguyên tác `[rK | s...]` đặt ngay phía trên các dòng dịch tương ứng có đánh số 1-indexed `L<n>:`. "
        "Kiểm tra ĐẦY ĐỦ, KỸ LƯỠNG từ đoạn đầu đến đoạn cuối của MỌI chương trong lô "
        "(tuyệt đối không bỏ sót chương thứ hai trong lô hay các đoạn đầu/giữa/cuối chương). "
        "Ghi các lỗi nghiêm trọng vào `defects` theo đúng 7 mã sau: "
        f"[{codes_str}].\n"
        "Nhóm A — Chuẩn nghĩa & thuật ngữ miền (bắt buộc kiểm tra kỹ):\n"
        "1. `major_mistranslation`: dịch sai nghĩa thành ngữ/cụm 4 chữ ghép chữ nghĩa đen (calque, "
        "ví dụ `碧空白云` = `trời xanh mây trắng`, không ghép rời `mây xanh biếc trắng`), "
        "dịch thô động từ/thuật ngữ tu luyện (`吞吐` linh khí/nguyệt hoa = `thôn thổ / hít thở hấp thu`, "
        "phân biệt `筋肉` = `gân thịt / cân nhục` với `骨` = `cốt`), phạm vi bổ nghĩa danh từ/lượng từ "
        "(`新弟子谷` = `Tân Đệ Tử Cốc`, `六部功诀` = `sáu bộ công quyết`), mốc thời gian "
        "(`还没 + V` = `vẫn chưa V`, không tự thêm `xong`), hướng hành động "
        "(`把 X 的钱省下来` = `tiết kiệm khoản tiền vốn chi cho X`), dịch đoán chữ"
        + archaic_mistranslation_note
        + "2. `negation_flip`: đảo ngược phủ định/khẳng định; đặc biệt từ nối chuyển ý `否则` đầu vế phải "
        "tách rõ `Bằng không,` (có dấu phẩy, tránh viết `Nếu không...` dính liền gây hiểu ngược).\n"
        "3. `role_reversal`: nhầm chủ-tân, nhầm vai nhân vật hoặc người nói.\n"
        "4. `wrong_canonical_name`: sai tên nhân vật, địa danh, tông môn, công pháp so với `<glossary>`, "
        "dịch sai âm Hán-Việt hoặc bất nhất cùng một tên riêng trong chương, hoặc dịch nhầm tên riêng thành danh từ thường / ngược lại.\n"
        "5. `number_unit_error`: sai con số, thứ tự, đơn vị (vạn/nghìn/trăm, thời gian, số lượng, cảnh giới); "
        "KHÔNG coi số thứ tự chương ở dòng tiêu đề L1 `# Chương <id>:` là lỗi dù dòng s1 nguyên tác đánh số chương khác.\n"
        "6. `bracket_payload_error`: kiểm tra TỪNG cặp `【…】` → `[…]`, đảm bảo đủ cặp, dịch ĐÚNG nghĩa và ĐÚNG mọi con số bên trong `[…]`.\n"
        "7. `major_omission_or_hallucination`: bỏ sót câu/ý quan trọng hoặc thêm tình tiết không có trong nguyên tác; "
        "kiểm tra đủ mọi vế trong câu dài nhiều mệnh đề để phát hiện vế câu bị bỏ sót hoặc ghép nhầm chủ-vị giữa hai vế liền kề.\n"
        + style_exception_note
        + rescue_block
        + "Với mỗi chương cần sửa, trả về `patches` đúng số dòng 1-indexed `n` từ tiền tố `L<n>:` "
        "(KHÔNG kèm tiền tố `L<n>:` trong `text`; giữ nguyên định dạng, bảo toàn `[…]` và số liệu, không để sót chữ Hán"
        + archaic_patch_guard
        + "). "
        "Bắt buộc ghi `checked_last_region` đúng bằng mã vùng `r<N>` cuối cùng đã kiểm tra của từng chương. "
        "Chương sạch và đã mượt trả `defects: [], patches: []`. "
        'Chỉ trả JSON nghiêm ngặt: {"chapters": {"<chapter_id>": '
        '{"checked_last_region": "r<N>", '
        '"defects": [{"code": "<1 trong 7 mã>", "line": <int>, "source_ids": ["s1"]}], '
        '"patches": [{"line": <int>, "text": "<dòng đã sửa, 1 dòng duy nhất>"}]}}}.\n\n'
        + (f"<glossary>\n{gloss_excerpt}\n</glossary>\n\n" if gloss_excerpt else "")
        + "\n\n".join(ch_blocks)
    )
    return prompt, last_regions


def audit_easy_batch_in_memory(
    batch: list[dict[str, Any]],
    *,
    gloss_excerpt: str,
    rejected_aliases: set[str],
    style_name: str,
    tone: str,
    agy_batch_call: Callable[..., dict[str, Any]],
    model: str,
    batch_id: int = 1,
    chapter_revisions: dict[int, str] | None = None,
) -> dict[str, Any]:
    """Audit a batch of chapters purely in RAM (zero workspace disk I/O)."""
    patched_texts: dict[int, str] = {}
    audited_cids: list[int] = []
    clean_or_repaired_cids: list[int] = []
    rejected_patch_chapters: list[int] = []
    invocations: list[dict[str, Any]] = []
    usage: dict[str, int] = {
        "input_tokens": 0,
        "cache_read_tokens": 0,
        "output_tokens": 0,
    }
    duration_seconds = 0.0

    def _accumulate(
        resp_obj: dict[str, Any], *, subphase: str, cids: list[int]
    ) -> None:
        nonlocal duration_seconds
        u = resp_obj.get("usage")
        if isinstance(u, dict):
            for k in ("input_tokens", "cache_read_tokens", "output_tokens"):
                v = u.get(k)
                if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                    usage[k] += v
        dur = resp_obj.get("duration_seconds")
        if isinstance(dur, (int, float)) and dur >= 0:
            duration_seconds += float(dur)
        invocations.append(
            {
                "phase": "qa",
                "subphase": subphase,
                "backend": "agy",
                "model": model,
                "status": "ok",
                "duration_seconds": float(dur or 0.0),
                "usage": dict(u) if isinstance(u, dict) else {},
                "chapter_ids": list(cids),
            }
        )

    def _result(status: str, error_code: str | None = None) -> dict[str, Any]:
        return {
            "status": status,
            "error_code": error_code,
            "patched_texts": patched_texts,
            "audited_cids": audited_cids,
            "clean_or_repaired_cids": clean_or_repaired_cids,
            "rejected_patch_chapters": rejected_patch_chapters,
            "invocations": invocations,
            "usage": usage,
            "duration_seconds": duration_seconds,
        }

    if not batch:
        return _result("ok")

    prompt, last_regions = _build_bilingual_qa_prompt(
        batch,
        gloss_excerpt=gloss_excerpt,
        style_name=style_name,
        tone=tone,
        chapter_revisions=chapter_revisions,
    )
    resp = agy_batch_call(prompt, model=model, phase=f"final_qa_batch_{batch_id}")
    if isinstance(resp, dict) and resp.get("status") in ("paused", "quota_wait_5h"):
        return _result(str(resp["status"]), resp.get("error_code"))
    if not isinstance(resp, dict) or resp.get("status") != "ok":
        return _result(
            str(resp.get("status") or "error") if isinstance(resp, dict) else "error",
            resp.get("error_code") if isinstance(resp, dict) else "batch_call_failed",
        )
    _accumulate(
        resp,
        subphase="final_qa_batched_bilingual",
        cids=[int(ch["chapter_id"]) for ch in batch],
    )

    res_body = resp.get("result") or {}
    raw_ch_results = res_body.get("chapters")
    ch_results = dict(raw_ch_results) if isinstance(raw_ch_results, dict) else {}

    # Enforce checked_last_region coverage check for both single- and multi-chapter batches
    incomplete_chs: list[dict[str, Any]] = []
    for ch in batch:
        cid = int(ch["chapter_id"])
        ch_out = ch_results.get(str(cid)) or ch_results.get(cid)
        missing_key = len(batch) >= 1 and not isinstance(ch_out, dict)
        last_r_id = last_regions.get(cid)
        bad_last_region = (
            len(batch) >= 1
            and last_r_id is not None
            and (
                not isinstance(ch_out, dict)
                or str(ch_out.get("checked_last_region") or "").strip()
                != str(last_r_id)
            )
        )
        if missing_key or bad_last_region:
            # Drop stale truncated entry so a failed/empty retry cannot falsely resolve findings.
            ch_results.pop(str(cid), None)
            ch_results.pop(cid, None)
            incomplete_chs.append(ch)

    for retry_ch in incomplete_chs:
        r_cid = int(retry_ch["chapter_id"])
        single_prompt, _ = _build_bilingual_qa_prompt(
            [retry_ch],
            gloss_excerpt=gloss_excerpt,
            style_name=style_name,
            tone=tone,
            chapter_revisions=chapter_revisions,
        )
        r_resp = agy_batch_call(
            single_prompt,
            model=model,
            phase=f"final_qa_retry_{r_cid}",
        )
        if isinstance(r_resp, dict) and r_resp.get("status") in (
            "paused",
            "quota_wait_5h",
        ):
            return _result(str(r_resp["status"]), r_resp.get("error_code"))
        if not isinstance(r_resp, dict) or r_resp.get("status") != "ok":
            continue
        _accumulate(r_resp, subphase="final_qa_retry_single", cids=[r_cid])
        r_body = r_resp.get("result") or {}
        r_ch_results = (
            r_body.get("chapters") if isinstance(r_body.get("chapters"), dict) else {}
        )
        r_out = r_ch_results.get(str(r_cid)) or r_ch_results.get(r_cid)
        if isinstance(r_out, dict):
            ch_results[str(r_cid)] = r_out

    outliers: list[tuple[dict[str, Any], str, bool, list[Any], str]] = []
    pass1_meta: dict[int, tuple[bool, list[Any]]] = {}
    for ch in batch:
        cid = int(ch["chapter_id"])
        ch_out = ch_results.get(str(cid)) or ch_results.get(cid)
        if not isinstance(ch_out, dict):
            continue
        audited_cids.append(cid)
        raw_patches = ch_out.get("patches")
        has_patches = isinstance(raw_patches, list) and bool(raw_patches)
        defects = (
            ch_out.get("defects") if isinstance(ch_out.get("defects"), list) else []
        )
        pass1_meta[cid] = (has_patches, defects)

        cur_vi = ch["vi"]
        validated: str | None = None
        dropped = 0
        if has_patches:
            validated, dropped = validate_bilingual_patch_with_meta(
                ch["raw"],
                cur_vi,
                raw_patches,
                tone=tone,
                rejected_aliases=rejected_aliases,
            )
            if validated is not None:
                cur_vi = validated
                patched_texts[cid] = validated
            else:
                rejected_patch_chapters.append(cid)

        if _is_outlier_chapter(
            ch["raw"],
            cur_vi,
            defects=defects,
            dropped_count=dropped,
            had_patches=has_patches,
            validated=validated,
        ):
            reasons: list[str] = []
            if _has_bracket_deficit(ch["raw"], cur_vi):
                reasons.append(
                    "Vẫn còn thiếu cặp ngoặc `[…]` hoặc con số bên trong `[…]` so với `【…】` ở nguyên tác; bắt buộc khôi phục đầy đủ."
                )
            if dropped > 0:
                reasons.append(
                    f"Ở lượt trước có {dropped} dòng patch bị loại do lỗi định dạng/sót chữ Hán/đại từ hiện đại/làm giảm ngoặc; hãy sửa lại sạch bằng tiếng Việt chuẩn."
                )
            elif has_patches and validated is None:
                reasons.append(
                    "Toàn bộ patch ở lượt trước bị bộ lọc từ chối; hãy kiểm tra kỹ lại dòng lỗi, không sót chữ Hán, giữ nguyên `[…]` và đại từ phù hợp."
                )
            outliers.append((ch, cur_vi, has_patches, defects, " ".join(reasons)))

    # Pass 2 single-chapter rescue strictly for bracket deficits or dropped/rejected patches
    for out_ch, cur_vi, _has_patches, _defects, rescue_note in outliers:
        o_cid = int(out_ch["chapter_id"])
        polish_ch = {
            "chapter_id": o_cid,
            "raw": out_ch["raw"],
            "vi": cur_vi,
            "cjk": out_ch.get("cjk", 0),
            "is_note": bool(out_ch.get("is_note", False)),
        }
        p2_prompt, _ = _build_bilingual_qa_prompt(
            [polish_ch],
            gloss_excerpt=gloss_excerpt,
            style_name=style_name,
            tone=tone,
            chapter_revisions=chapter_revisions,
            rescue_note=rescue_note,
        )
        p2_resp = agy_batch_call(
            p2_prompt,
            model=model,
            phase=f"final_qa_outlier_polish_{o_cid}",
        )
        if isinstance(p2_resp, dict) and p2_resp.get("status") in (
            "paused",
            "quota_wait_5h",
        ):
            return _result(str(p2_resp["status"]), p2_resp.get("error_code"))
        if not isinstance(p2_resp, dict) or p2_resp.get("status") != "ok":
            continue
        _accumulate(p2_resp, subphase="final_qa_outlier_polish", cids=[o_cid])
        p2_body = p2_resp.get("result") or {}
        p2_ch_results = (
            p2_body.get("chapters") if isinstance(p2_body.get("chapters"), dict) else {}
        )
        p2_out = p2_ch_results.get(str(o_cid)) or p2_ch_results.get(o_cid)
        if not isinstance(p2_out, dict):
            continue
        p2_patches = p2_out.get("patches")
        if isinstance(p2_patches, list) and p2_patches:
            p2_validated, _p2_dropped = validate_bilingual_patch_with_meta(
                out_ch["raw"],
                cur_vi,
                p2_patches,
                tone=tone,
                rejected_aliases=rejected_aliases,
            )
            if p2_validated is not None:
                patched_texts[o_cid] = p2_validated
                if o_cid in rejected_patch_chapters:
                    rejected_patch_chapters.remove(o_cid)

    for ch in batch:
        cid = int(ch["chapter_id"])
        if cid not in pass1_meta:
            continue
        has_patches, defects = pass1_meta[cid]
        if cid in patched_texts:
            clean_or_repaired_cids.append(cid)
        elif not has_patches and not defects:
            clean_or_repaired_cids.append(cid)

    return _result("ok")


def run_batched_bilingual_qa(
    root: Path,
    *,
    store: Any,
    scope_digest: str,
    epoch: int,
    chapter_ids: list[int],
    agy_batch_call: Callable[..., dict[str, Any]],
    model: str,
    max_chapters: int = DEFAULT_QA_BATCH_MAX_CHAPTERS,
    max_cjk: int = DEFAULT_QA_BATCH_MAX_CJK,
    max_workers: int = DEFAULT_QA_MAX_WORKERS,
    note_chapter_ids: set[int] | None = None,
    tracer: Any = None,
    chapter_revisions: dict[int, str] | None = None,
) -> dict[str, Any]:
    """Run batched agy bilingual severe-error scan + deterministic surgical line-patch in final QA."""
    root = Path(root)
    style_path = root / "style.yaml"
    style_name = ""
    tone = ""
    if style_path.is_file():
        st_data = yaml.safe_load(style_path.read_text(encoding="utf-8")) or {}
        if isinstance(st_data, dict):
            style_name = str(st_data.get("name") or "")
            tone = str(st_data.get("tone") or "")

    notes = set(note_chapter_ids or ())
    items: list[dict[str, Any]] = []
    for cid in sorted({int(c) for c in chapter_ids}):
        rf = _raw_path(root, cid)
        tf = _translation_path(root, cid)
        if not rf.is_file() or not tf.is_file():
            continue
        raw_clean = dedup_leading_chapter_headers(rf.read_text(encoding="utf-8"))
        vi_txt = tf.read_text(encoding="utf-8")
        items.append(
            {
                "chapter_id": cid,
                "raw": raw_clean,
                "vi": vi_txt,
                "cjk": count_cjk_chars(raw_clean),
                "is_note": cid in notes,
            }
        )

    batches = batch_easy_chapters_for_qa(
        items, max_chapters=max_chapters, max_cjk=max_cjk
    )
    revisions: list[str] = []
    patched_chapters: list[int] = []
    rejected_patch_chapters: list[int] = []
    total_usage: dict[str, int] = {
        "input_tokens": 0,
        "cache_read_tokens": 0,
        "output_tokens": 0,
    }
    total_seconds = 0.0

    def _trace_invocations(invs: list[dict[str, Any]]) -> None:
        if tracer is None or not hasattr(tracer, "record_invocation"):
            return
        for inv in invs:
            try:
                tracer.record_invocation(inv)
            except Exception:
                pass

    prepared: list[tuple[int, list[dict[str, Any]], str, set[str]]] = []
    for b_idx, batch in enumerate(batches, start=1):
        combined_raw = "\n".join(ch["raw"] for ch in batch)
        gloss_excerpt, rejected_aliases = _load_glossary_summary(root, combined_raw)
        prepared.append((b_idx, batch, gloss_excerpt, rejected_aliases))

    t0 = time.monotonic()
    batch_results: dict[int, dict[str, Any]] = {}
    worker_count = min(max(1, int(max_workers)), len(prepared)) if prepared else 0
    if worker_count > 1:
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futs = {
                b_idx: pool.submit(
                    audit_easy_batch_in_memory,
                    batch,
                    gloss_excerpt=gloss_excerpt,
                    rejected_aliases=rejected_aliases,
                    style_name=style_name,
                    tone=tone,
                    agy_batch_call=agy_batch_call,
                    model=model,
                    batch_id=b_idx,
                    chapter_revisions=chapter_revisions,
                )
                for b_idx, batch, gloss_excerpt, rejected_aliases in prepared
            }
            for b_idx, fut in futs.items():
                batch_results[b_idx] = fut.result()
    else:
        for b_idx, batch, gloss_excerpt, rejected_aliases in prepared:
            batch_results[b_idx] = audit_easy_batch_in_memory(
                batch,
                gloss_excerpt=gloss_excerpt,
                rejected_aliases=rejected_aliases,
                style_name=style_name,
                tone=tone,
                agy_batch_call=agy_batch_call,
                model=model,
                batch_id=b_idx,
                chapter_revisions=chapter_revisions,
            )
    wall_seconds = max(0.0, time.monotonic() - t0)

    clean_or_repaired_cids: list[int] = []
    audited_chapters: set[int] = set()
    for b_idx, _batch, _gloss, _rejected_aliases in prepared:
        b_res = batch_results.get(b_idx)
        if not isinstance(b_res, dict):
            continue
        _trace_invocations(list(b_res.get("invocations") or []))
        b_usage = b_res.get("usage")
        if isinstance(b_usage, dict):
            for k in ("input_tokens", "cache_read_tokens", "output_tokens"):
                v = b_usage.get(k)
                if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                    total_usage[k] += v
        b_dur = b_res.get("duration_seconds")
        if isinstance(b_dur, (int, float)) and b_dur >= 0:
            total_seconds += float(b_dur)

        if b_res.get("status") in ("paused", "quota_wait_5h"):
            rep_path, digest = _write_repair_report(
                root,
                status=str(b_res["status"]),
                rounds=0,
                revisions=revisions,
                blocked_groups=[],
                error_code=b_res.get("error_code"),
            )
            return {
                "status": str(b_res["status"]),
                "error_code": b_res.get("error_code"),
                "revisions": revisions,
                "patched_chapters": patched_chapters,
                "usage": total_usage,
                "duration_seconds": total_seconds,
                "wall_seconds": wall_seconds,
                "report_path": str(rep_path),
                "repair_digest": digest,
            }
        if b_res.get("status") != "ok":
            continue

        audited_chapters.update(int(c) for c in (b_res.get("audited_cids") or []))
        clean_or_repaired_cids.extend(
            int(c) for c in (b_res.get("clean_or_repaired_cids") or [])
        )
        rejected_patch_chapters.extend(
            int(c) for c in (b_res.get("rejected_patch_chapters") or [])
        )
        replacements = {
            int(k): str(v) for k, v in (b_res.get("patched_texts") or {}).items()
        }
        if replacements:
            rev = begin_revision(
                root,
                {
                    "group_id": f"batched-qa-{b_idx}",
                    "scope_digest": scope_digest,
                    "epoch": epoch,
                },
                replacements,
            )
            commit_revision(root, rev)
            revisions.append(rev)
            patched_chapters.extend(sorted(replacements))

    if store is not None and scope_digest and clean_or_repaired_cids:
        if hasattr(store, "resolve_findings"):
            store.resolve_findings(scope_digest, sorted(set(clean_or_repaired_cids)))

    # Lightweight archaic modern-pronoun follow-up pass for any chapter still unpatched
    if str(tone or "").strip().lower() == "archaic":
        remaining_pronoun_items: list[dict[str, Any]] = []
        for ch in items:
            if ch.get("is_note"):
                continue
            cid = int(ch["chapter_id"])
            tf = _translation_path(root, cid)
            if not tf.is_file():
                continue
            cur_vi = tf.read_text(encoding="utf-8")
            hits = _find_archaic_modern_pronoun_hits(cur_vi)
            if hits:
                remaining_pronoun_items.append(
                    {
                        "chapter_id": cid,
                        "raw": ch["raw"],
                        "vi": cur_vi,
                        "hits": hits,
                    }
                )
        for p_idx, start_i in enumerate(
            range(0, len(remaining_pronoun_items), 5), start=1
        ):
            p_batch = remaining_pronoun_items[start_i : start_i + 5]
            combined_raw = "\n".join(x["raw"] for x in p_batch)
            gloss_excerpt, rej_aliases = _load_glossary_summary(root, combined_raw)
            blocks: list[str] = []
            for x in p_batch:
                vi_lines = x["vi"].splitlines()
                hit_lines = sorted({int(ln) for ln, _w, _ctx in x["hits"]})
                line_strs = [
                    f"L{ln}: {vi_lines[ln - 1]}"
                    for ln in hit_lines
                    if 1 <= ln <= len(vi_lines)
                ]
                blocks.append(
                    f"=== CHAPTER {x['chapter_id']} ===\n" + "\n".join(line_strs)
                )
            p_prompt = (
                "Thay thế MỌI đại từ hiện đại (ông ta/bà ta/cậu ta/cậu ấy/bọn tôi/tôi...) "
                "trong các dòng sau sang đại từ cổ trang tự nhiên phù hợp ngữ cảnh tiên hiệp "
                "(hắn/y/lão/ông/lão giả/người/nàng/bà/ta/chúng ta...). Giữ nguyên mọi chi tiết, "
                "dấu câu, số liệu và `[…]`, KHÔNG kèm tiền tố `L<n>:` trong `text`. "
                'Chỉ trả JSON nghiêm ngặt: {"chapters": {"<chapter_id>": '
                '{"patches": [{"line": <int>, "text": "<dòng đã sửa>"}]}}}.\n\n'
                + (
                    f"<glossary>\n{gloss_excerpt}\n</glossary>\n\n"
                    if gloss_excerpt
                    else ""
                )
                + "\n\n".join(blocks)
            )
            p_resp = agy_batch_call(
                p_prompt, model=model, phase=f"final_qa_pronoun_{p_idx}"
            )
            if not isinstance(p_resp, dict) or p_resp.get("status") != "ok":
                continue
            p_usage = p_resp.get("usage")
            if isinstance(p_usage, dict):
                for k in ("input_tokens", "cache_read_tokens", "output_tokens"):
                    v = p_usage.get(k)
                    if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                        total_usage[k] += v
            p_dur = p_resp.get("duration_seconds")
            if isinstance(p_dur, (int, float)) and p_dur >= 0:
                total_seconds += float(p_dur)
            if tracer is not None and hasattr(tracer, "record_invocation"):
                try:
                    tracer.record_invocation(
                        {
                            "phase": "qa",
                            "subphase": "final_qa_pronoun_followup",
                            "backend": "agy",
                            "model": model,
                            "status": "ok",
                            "duration_seconds": float(p_dur or 0.0),
                            "usage": dict(p_usage) if isinstance(p_usage, dict) else {},
                            "chapter_ids": [x["chapter_id"] for x in p_batch],
                        }
                    )
                except Exception:
                    pass
            p_body = p_resp.get("result") or {}
            p_ch_results = (
                p_body.get("chapters")
                if isinstance(p_body.get("chapters"), dict)
                else {}
            )
            p_replacements: dict[int, str] = {}
            for x in p_batch:
                cid = int(x["chapter_id"])
                ch_out = p_ch_results.get(str(cid)) or p_ch_results.get(cid)
                if not isinstance(ch_out, dict):
                    continue
                raw_patches = ch_out.get("patches")
                if not isinstance(raw_patches, list) or not raw_patches:
                    continue
                validated = validate_bilingual_patch(
                    x["raw"],
                    x["vi"],
                    raw_patches,
                    tone=tone,
                    rejected_aliases=rej_aliases,
                )
                if validated is not None:
                    p_replacements[cid] = validated
            if p_replacements:
                rev = begin_revision(
                    root,
                    {
                        "group_id": f"batched-qa-pronoun-{p_idx}",
                        "scope_digest": scope_digest,
                        "epoch": epoch,
                    },
                    p_replacements,
                )
                commit_revision(root, rev)
                revisions.append(rev)
                patched_chapters.extend(sorted(p_replacements))
                if (
                    store is not None
                    and scope_digest
                    and hasattr(store, "resolve_findings")
                ):
                    store.resolve_findings(scope_digest, sorted(p_replacements))

    rep_path, digest = _write_repair_report(
        root,
        status="ok",
        rounds=1 if revisions else 0,
        revisions=revisions,
        blocked_groups=[],
        error_code=None,
    )
    if store is not None and scope_digest and revisions:
        store.update_scope_state(
            scope_digest,
            {"final_qa_revisions": list(revisions)},
        )
    wall_seconds = max(0.0, time.monotonic() - t0)
    unaudited_chapters = sorted(
        int(ch["chapter_id"])
        for ch in items
        if not ch.get("is_note") and int(ch["chapter_id"]) not in audited_chapters
    )
    return {
        "status": "ok",
        "revisions": revisions,
        "patched_chapters": sorted(patched_chapters),
        "rejected_patch_chapters": sorted(rejected_patch_chapters),
        "audited_chapters": sorted(audited_chapters),
        "unaudited_chapters": unaudited_chapters,
        "batches": len(batches),
        "usage": total_usage,
        "duration_seconds": total_seconds,
        "wall_seconds": wall_seconds,
        "report_path": str(rep_path),
        "repair_digest": digest,
    }
