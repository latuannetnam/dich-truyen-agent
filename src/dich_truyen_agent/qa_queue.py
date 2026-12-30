"""Post-save QA defect queueing and dependency clustering for v2.12 §5.6."""

from __future__ import annotations

from hashlib import sha256
import json
from typing import Any

from dich_truyen_agent.orchestrator.models import SUPPORTED_EASY_REVISIONS

_NON_REPAIRABLE_CODES: frozenset[str] = frozenset(
    {
        "infra_error",
        "missing_file",
        "missing_artifact",
        "hash_mismatch",
        "stale_hash",
        "glossary_conflict",
        "missing_predecessor",
        "untrusted_source",
        "invalid_adherence_sidecar",
        "ambiguous_term",
    }
)


def affected_ids(
    changed: int,
    tail_changed: bool,
    term_hits: set[int],
    scope: set[int],
) -> set[int]:
    """Compute affected chapter IDs within ``scope`` without crossing scope end."""
    out: set[int] = set()
    if changed in scope:
        out.add(changed)
    if tail_changed and (changed + 1) in scope:
        out.add(changed + 1)
    for cid in term_hits:
        if cid in scope:
            out.add(cid)
    return out


def validate_dependencies_in_scope(required_deps: set[int], scope: set[int]) -> None:
    """Block before reading if any required dependency lies outside approved scope."""
    outside = sorted(cid for cid in required_deps if cid not in scope)
    if outside:
        raise ValueError(
            f"required dependency chapter(s) outside approved scope: {outside}"
        )


def _group_id(chapters: set[int], round_no: int) -> str:
    payload = json.dumps(
        {"round": int(round_no), "chapters": sorted(chapters)},
        separators=(",", ":"),
    )
    return sha256(payload.encode("utf-8")).hexdigest()[:16]


def build_queue(
    findings: list[dict[str, Any]],
    provenance: dict[str, Any],
    round_no: int,
) -> list[dict[str, Any]]:
    """Build ordered, deduplicated, dependency-grouped repair jobs for easy-v1 chapters.

    Warnings, info entries, infrastructure errors, and non-easy chapters never
    produce auto-repair jobs. Stale finding hashes raise ``ValueError`` so they
    are blocked rather than silently dropped.
    """
    chapter_prov: dict[int, dict[str, Any]] = {
        int(k): v for k, v in (provenance.get("chapters") or {}).items()
    }
    scope: set[int] = set(
        int(c) for c in (provenance.get("scope") or chapter_prov.keys())
    )
    term_index: dict[str, set[int]] = {
        str(term): {int(c) for c in cids}
        for term, cids in (provenance.get("term_index") or {}).items()
    }

    by_chapter: dict[int, list[dict[str, Any]]] = {}
    seen_keys: set[tuple[Any, ...]] = set()

    for f in findings:
        sev = str(f.get("severity") or "").lower()
        internal_sev = str(f.get("internal_severity") or sev).lower()
        if internal_sev not in ("error", "critical") or sev not in (
            "error",
            "critical",
        ):
            continue
        code = str(f.get("reason_code") or f.get("code") or "").strip()
        if not code or code in _NON_REPAIRABLE_CODES:
            continue
        if f.get("ambiguous"):
            continue

        cid = int(f["chapter_id"])
        meta = chapter_prov.get(cid)
        if not meta:
            raise ValueError(f"missing provenance for chapter {cid}")

        current_hash = str(meta.get("content_hash") or "")
        finding_hash = str(f.get("content_hash") or f.get("base_hash") or "")
        if finding_hash and current_hash and finding_hash != current_hash:
            raise ValueError(
                f"stale finding hash for chapter {cid}: expected {current_hash}, got {finding_hash}"
            )

        # Only verified easy-v1/easy-v2 chapters are eligible for automated post-save repair.
        if meta.get("revision") not in SUPPORTED_EASY_REVISIONS or not meta.get(
            "verified", True
        ):
            continue

        dedup_key = (cid, code, f.get("source_hash") or "", current_hash)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        fid = str(
            f.get("finding_id")
            or f.get("finding_key")
            or sha256(f"{cid}|{code}|{current_hash}".encode("utf-8")).hexdigest()[:12]
        )
        by_chapter.setdefault(cid, []).append(
            {
                "finding_id": fid,
                "code": code,
                "source_hash": f.get("source_hash") or meta.get("source_hash") or "",
                "base_hash": current_hash,
                "tail_changed": bool(f.get("tail_changed", False)),
                "term": f.get("term"),
                "severity": internal_sev,
            }
        )

    if not by_chapter:
        return []

    # Compute dependency sets per chapter and check scope boundary before reading
    dep_sets: dict[int, set[int]] = {}
    for cid, items in by_chapter.items():
        tail_changed = any(it["tail_changed"] for it in items)
        term_hits: set[int] = set()
        for it in items:
            t = it.get("term")
            if t and t in term_index:
                term_hits.update(term_index[t])
        required_outside = {d for d in term_hits if d not in scope}
        if required_outside:
            validate_dependencies_in_scope(required_outside, scope)
        dep_sets[cid] = affected_ids(cid, tail_changed, term_hits, scope)

    # Cluster overlapping dependency sets via union-find
    parent: dict[int, int] = {cid: cid for cid in by_chapter}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    cids = sorted(by_chapter)
    for i, a in enumerate(cids):
        for b in cids[i + 1 :]:
            if dep_sets[a] & dep_sets[b]:
                union(a, b)

    clusters: dict[int, set[int]] = {}
    for cid in cids:
        root = find(cid)
        clusters.setdefault(root, set()).update(dep_sets[cid])

    jobs: list[dict[str, Any]] = []
    for cid in cids:
        root = find(cid)
        group_chapters = clusters[root]
        items = by_chapter[cid]
        has_critical = any(it["severity"] == "critical" for it in items)
        requires_agy = any(
            chapter_prov.get(d, {}).get("revision") not in SUPPORTED_EASY_REVISIONS
            for d in group_chapters
        )
        jobs.append(
            {
                "group_id": _group_id(group_chapters, round_no),
                "round_no": int(round_no),
                "chapter_id": cid,
                "source_hash": items[0]["source_hash"],
                "base_hash": items[0]["base_hash"],
                "finding_ids": [it["finding_id"] for it in items],
                "strategy": "agy_regional" if has_critical else "bounded_4_level",
                "dependencies": sorted(group_chapters),
                "requires_agy_verify": requires_agy or has_critical,
            }
        )
    return jobs
