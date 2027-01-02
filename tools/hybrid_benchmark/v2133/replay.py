"""Paired QA replay input freezing and blind grading evidence capture (v2133)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from hashlib import sha256
import inspect
import json
from pathlib import Path
import random
import re
from typing import Any

from dich_truyen_agent.orchestrator.final_qa import audit_easy_batch_in_memory
from tools.hybrid_benchmark.v2120.grading import extract_finding_code
from tools.hybrid_benchmark.v2120.live_runner import _grade_single_blind

from .golden import fingerprint

REQUIRED = (
    "scope",
    "raw",
    "draft",
    "glossary",
    "aliases",
    "revision",
    "style",
    "tone",
    "note",
    "regions",
    "order",
    "batch",
    "window",
    "source_id",
)

_FINDING_LOC_RE = re.compile(r"^\s*\[([a-zA-Z0-9_-]+)(?:@([^\]]+))?\]")


def _sha256_text(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def replay_key(row: Mapping[str, Any]) -> str:
    """Hash all required replay inputs; missing/None fields are screening-only."""
    if any(k not in row or row[k] is None for k in REQUIRED):
        raise ValueError("screening only")
    return fingerprint({k: row[k] for k in REQUIRED})


def capture_enqueue_snapshot(
    *,
    private_dir: Path,
    batch_id: int,
    scope_digest: str,
    window_id: str,
    order: Sequence[int],
    batch: Sequence[Mapping[str, Any]],
    gloss_excerpt: str | None,
    rejected_aliases: Sequence[str] | set[str] | None,
    style_name: str,
    tone: str,
    chapter_revisions: Mapping[int, str],
) -> dict[str, Any]:
    """Capture private payloads and hash-only metadata at enqueue/submit time.

    When historical glossary state is unavailable (``gloss_excerpt is None``),
    the record is flagged ``screening_only=True`` instead of backfilling a
    future glossary.
    """
    private_dir = Path(private_dir)
    private_dir.mkdir(parents=True, exist_ok=True)
    screening_only = gloss_excerpt is None or rejected_aliases is None

    sorted_aliases = (
        sorted(set(str(a) for a in rejected_aliases))
        if rejected_aliases is not None
        else None
    )
    gloss_hash = _sha256_text(gloss_excerpt) if gloss_excerpt is not None else None
    alias_hash = fingerprint(sorted_aliases) if sorted_aliases is not None else None
    private_payload = {
        "batch_id": int(batch_id),
        "scope": scope_digest,
        "window": window_id,
        "order": [int(cid) for cid in order],
        "style": style_name,
        "tone": tone,
        "gloss_excerpt": gloss_excerpt,
        "rejected_aliases": sorted_aliases,
        "chapters": [dict(item) for item in batch],
        "chapter_revisions": {str(k): str(v) for k, v in chapter_revisions.items()},
    }
    payload_path = private_dir / f"batch-{int(batch_id):04d}-enqueue.json"
    with payload_path.open("x", encoding="utf-8") as fh:
        fh.write(json.dumps(private_payload, ensure_ascii=False, sort_keys=True))

    entries: list[dict[str, Any]] = []
    for item in batch:
        cid = int(item["chapter_id"])
        raw = str(item["raw"])
        draft = str(item["vi"])
        row = {
            "scope": scope_digest,
            "raw": _sha256_text(raw),
            "draft": _sha256_text(draft),
            "glossary": gloss_hash,
            "aliases": alias_hash,
            "revision": str(chapter_revisions.get(cid, "")),
            "style": style_name,
            "tone": tone,
            "note": bool(item.get("is_note", False)),
            "regions": str(item.get("expected_last_region", "")),
            "order": [int(x) for x in order],
            "batch": int(batch_id),
            "window": window_id,
            "source_id": f"{scope_digest}:{cid}",
        }
        r_key = None if screening_only else replay_key(row)
        entries.append({"chapter_id": cid, "row": row, "replay_key": r_key})

    return {
        "batch_id": int(batch_id),
        "screening_only": screening_only,
        "private_rel": payload_path.name,
        "private_sha256": sha256(payload_path.read_bytes()).hexdigest(),
        "entries": entries,
    }


def replay_qa_batch(
    *,
    batch: list[dict[str, Any]],
    gloss_excerpt: str,
    rejected_aliases: set[str],
    style_name: str,
    tone: str,
    agy_batch_call: Callable[..., dict[str, Any]],
    model: str,
    batch_id: int = 1,
    strict_reader: bool = True,
    chapter_revisions: dict[int, str] | None = None,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Run audit_easy_batch_in_memory on a frozen batch and save isolated output."""
    extra_kwargs: dict[str, Any] = {}
    if "strict_reader" in inspect.signature(audit_easy_batch_in_memory).parameters:
        extra_kwargs["strict_reader"] = strict_reader
    result = audit_easy_batch_in_memory(
        batch,
        gloss_excerpt=gloss_excerpt,
        rejected_aliases=rejected_aliases,
        style_name=style_name,
        tone=tone,
        agy_batch_call=agy_batch_call,
        model=model,
        batch_id=batch_id,
        chapter_revisions=chapter_revisions,
        **extra_kwargs,
    )
    if output_path is not None:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("x", encoding="utf-8") as fh:
            fh.write(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return result


def locked_position_schedule(
    chapter_ids: Sequence[int], *, seed: int = 20270101
) -> dict[int, int]:
    """Assign balanced blind slot positions (0 or 1) for arm A before grading."""
    ordered = sorted(int(cid) for cid in chapter_ids)
    slots = [i % 2 for i in range(len(ordered))]
    random.Random(seed).shuffle(slots)
    return dict(zip(ordered, slots, strict=True))


def find_position_seed(cid: int, hash_a: str, hash_b: str, a_slot: int) -> int:
    """Choose the smallest seed >= 20270101 + cid placing hash_a at a_slot."""
    if a_slot not in (0, 1):
        raise ValueError("a_slot must be 0 or 1")
    if hash_a == hash_b:
        return 20270101 + int(cid)
    seed = 20270101 + int(cid)
    base = sorted([hash_a, hash_b])
    while True:
        candidate = list(base)
        random.Random(seed).shuffle(candidate)
        if candidate[a_slot] == hash_a:
            return seed
        seed += 1


def _parse_finding_key(item: str) -> tuple[str, str]:
    text = str(item or "").strip()
    matched = _FINDING_LOC_RE.match(text)
    if matched:
        return matched.group(1).strip().lower(), str(matched.group(2) or "").strip()
    return extract_finding_code(text), ""


def compare_chapter_defects(
    chapter_id: int,
    findings_a: Sequence[str],
    findings_b: Sequence[str],
) -> dict[str, Any]:
    """Compare defect keys without letting fixed defects mask newly introduced ones."""
    keys_a = {_parse_finding_key(item) for item in findings_a}
    keys_b = {_parse_finding_key(item) for item in findings_b}
    new_defects = sorted(keys_b - keys_a)
    fixed_defects = sorted(keys_a - keys_b)
    return {
        "chapter_id": int(chapter_id),
        "new_defects": [{"code": c, "source_id": s} for c, s in new_defects],
        "fixed_defects": [{"code": c, "source_id": s} for c, s in fixed_defects],
        "has_new_defect": bool(new_defects),
        "net_error_delta": len(findings_b) - len(findings_a),
    }


def grade_paired_chapter(
    *,
    cid: int,
    raw: str,
    label: str,
    text_a: str,
    text_b: str,
    a_slot: int,
    agy_call: Callable[..., tuple[str, dict[str, int] | None, float]],
    first_model: str,
    second_model: str,
    judge_model: str,
    quota_check: Callable[[str], None] | None = None,
    glossary_text: str = "",
    mapping_dir: Path | None = None,
) -> dict[str, Any]:
    """Grade one A/B pair with locked blind positioning, quota check, and full evidence."""
    hash_a = _sha256_text(text_a)
    hash_b = _sha256_text(text_b)
    identical = hash_a == hash_b
    chosen_seed = find_position_seed(cid, hash_a, hash_b, a_slot)

    unique_hashes = sorted({hash_a, hash_b})
    shuffled = list(unique_hashes)
    random.Random(chosen_seed).shuffle(shuffled)
    opaque_map = {f"text-{i}": h for i, h in enumerate(shuffled)}

    mapping_record = {
        "chapter_id": int(cid),
        "seed": chosen_seed,
        "a_slot": int(a_slot),
        "hash_a": hash_a,
        "hash_b": hash_b,
        "identical_hash": identical,
        "opaque_map": opaque_map,
    }
    if mapping_dir is not None:
        mapping_dir = Path(mapping_dir)
        mapping_dir.mkdir(parents=True, exist_ok=True)
        mapping_path = mapping_dir / f"ch-{int(cid):04d}-mapping.json"
        with mapping_path.open("x", encoding="utf-8") as fh:
            fh.write(json.dumps(mapping_record, ensure_ascii=False, sort_keys=True))

    grading_tally: list[dict[str, Any]] = []

    def _guarded_call(prompt: str, *, model: str, phase: str):
        if quota_check is not None:
            quota_check(model)
        txt, usage, elapsed = agy_call(prompt, model=model, phase=phase)
        grading_tally.append(
            {
                "category": "grading",
                "phase": phase,
                "model": model,
                "usage": dict(usage) if isinstance(usage, dict) else None,
                "elapsed_seconds": float(elapsed),
            }
        )
        return txt, usage, elapsed

    evidence_by_hash: dict[str, dict[str, Any]] = {}

    def _sink(
        h: str, r1_item: Any, r2_item: Any, judge_item: Any, resolved: dict[str, Any]
    ):
        evidence_by_hash[h] = {
            "hash": h,
            "reviewer_1": r1_item,
            "reviewer_2": r2_item,
            "judge": judge_item,
            "resolved": resolved,
        }

    results = _grade_single_blind(
        cid,
        raw,
        label,
        {"A": text_a, "B": text_b},
        agy_call=_guarded_call,
        first_model=first_model,
        second_model=second_model,
        judge_model=judge_model,
        seed=chosen_seed,
        glossary_text=glossary_text,
        evidence_sink=_sink,
    )
    defect_diff = (
        compare_chapter_defects(
            cid,
            results["A"].get("findings") or [],
            results["B"].get("findings") or [],
        )
        if label != "author_note"
        and results["A"].get("status") == "scored"
        and results["B"].get("status") == "scored"
        else None
    )
    return {
        "chapter_id": int(cid),
        "label": label,
        "mapping": mapping_record,
        "results": results,
        "evidence_by_hash": evidence_by_hash,
        "defect_diff": defect_diff,
        "grading_calls": grading_tally,
    }
