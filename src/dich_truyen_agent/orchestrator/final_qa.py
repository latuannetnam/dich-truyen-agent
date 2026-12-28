"""Bounded post-save final QA repair loop (max 2 rounds) and manual manifest recovery."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

import yaml

from dich_truyen_agent.models import QAFinding, QAFindingType, QAReport
from dich_truyen_agent.qa_queue import build_queue
from dich_truyen_agent.qa_transaction import (
    begin_revision,
    commit_revision,
    recover_revision,
    repair_pending,
)
from dich_truyen_agent.storage import atomic_write_text, atomic_write_yaml, sha256_file

MAX_FINAL_QA_ROUNDS = 2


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
                if chapter_prov.get(d, {}).get("revision") != "easy-v1"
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
