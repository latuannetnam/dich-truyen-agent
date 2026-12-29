"""1:1 maximum-overlap detector evaluation against blind gold errors on sealed D."""

from __future__ import annotations

from typing import Any

from tools.hybrid_benchmark.v2120.grading import extract_finding_code


def _item_key(
    item: dict[str, Any], fallback_idx: int
) -> tuple[int, str, tuple[str, ...], str]:
    cid = int(item.get("chapter_id", 0))
    code = extract_finding_code(item.get("code") or item.get("reason_code") or "defect")
    s_ids = tuple(sorted({str(x) for x in (item.get("source_ids") or [])}))
    fid = str(item.get("id") or f"{cid}:{code}:{','.join(s_ids)}:{fallback_idx}")
    return cid, code, s_ids, fid


def _overlap(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    if not a and not b:
        return 1
    return len(set(a) & set(b))


def detection_metrics(
    gold: list[dict[str, Any]],
    found: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute 1:1 matched TP/FP/FN/precision/recall (None when denominator is 0)."""
    # Deduplicate found items by (chapter_id, code, source_ids)
    dedup_found: list[tuple[int, str, tuple[str, ...], str]] = []
    seen_found: set[tuple[int, str, tuple[str, ...]]] = set()
    for idx, item in enumerate(found):
        cid, code, s_ids, fid = _item_key(item, idx)
        sig = (cid, code, s_ids)
        if sig in seen_found:
            continue
        seen_found.add(sig)
        dedup_found.append((cid, code, s_ids, fid))

    norm_gold = [_item_key(item, idx) for idx, item in enumerate(gold)]

    # Build candidate pairs ranked by (-overlap, gold_id, found_id)
    candidates: list[tuple[int, str, str, int, int]] = []
    for gi, (gc, gcode, gsids, gid) in enumerate(norm_gold):
        for fi, (fc, fcode, fsids, fid) in enumerate(dedup_found):
            if gc != fc or gcode != fcode:
                continue
            ov = _overlap(gsids, fsids)
            if ov > 0:
                candidates.append((-ov, gid, fid, gi, fi))
    candidates.sort()

    used_g: set[int] = set()
    used_f: set[int] = set()
    matched_pairs: list[tuple[str, str]] = []
    for _neg_ov, gid, fid, gi, fi in candidates:
        if gi in used_g or fi in used_f:
            continue
        used_g.add(gi)
        used_f.add(fi)
        matched_pairs.append((gid, fid))

    tp = len(matched_pairs)
    fp = len(dedup_found) - tp
    fn = len(norm_gold) - tp
    precision = (tp / (tp + fp)) if (tp + fp) > 0 else None
    recall = (tp / (tp + fn)) if (tp + fn) > 0 else None

    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "matched_pairs": matched_pairs,
    }
