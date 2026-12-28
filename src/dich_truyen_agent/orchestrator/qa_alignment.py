"""Monotonic bilingual region alignment and single-owner QA coverage ledger."""

from __future__ import annotations

from hashlib import sha256
import json
import re
from typing import Any

from dich_truyen_agent.orchestrator.hybrid_budget import prompt_tokens
from dich_truyen_agent.orchestrator.hybrid_quality import is_scene_divider_line

_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
_SRC_BRACKET_RE = re.compile(r"【([^】]*)】")
_TGT_BRACKET_RE = re.compile(r"\[([^\]]*)\]")
_VI_HEADER_RE = re.compile(r"^#\s*Chương\s+\d+", re.IGNORECASE)
_ZH_HEADER_RE = re.compile(r"^第[\d一二三四五六七八九十百千万零两]+章")
_SCHEMA_OVERHEAD_TOKENS = 320
_MIN_OUTPUT_RESERVE_TOKENS = 512


def _input_hash(
    source_text: str,
    target_text: str,
    prev_source: str,
    next_source: str,
    prev_target: str,
    next_target: str,
    source_ids: list[str],
    target_ids: list[str],
) -> str:
    payload = {
        "source_text": source_text,
        "target_text": target_text,
        "prev_source": prev_source,
        "next_source": next_source,
        "prev_target": prev_target,
        "next_target": next_target,
        "source_ids": source_ids,
        "target_ids": target_ids,
    }
    return sha256(
        json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


def _parse_paragraphs(text: str, prefix: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    offset = 0
    idx = 0
    for line in (text or "").splitlines(keepends=True):
        stripped = line.rstrip("\r\n").strip()
        start = offset
        end = offset + len(line)
        offset = end
        if not stripped:
            continue
        idx += 1
        kind = "scene" if is_scene_divider_line(stripped) else "body"
        if idx == 1 and (
            (prefix == "t" and _VI_HEADER_RE.match(stripped))
            or (prefix == "s" and _ZH_HEADER_RE.match(stripped))
        ):
            kind = "header"
        items.append(
            {
                "id": f"{prefix}{idx}",
                "text": stripped,
                "start": start,
                "end": end,
                "kind": kind,
            }
        )
    return items


def _numbers(text: str) -> list[str]:
    return sorted(_NUM_RE.findall(text or ""))


def _brackets(text: str, pattern: re.Pattern[str]) -> list[str]:
    return pattern.findall(text or "")


def _risk_flags(
    src_text: str,
    tgt_text: str,
    *,
    kind: str,
    matched: bool,
) -> list[str]:
    risks: list[str] = []
    if not src_text and tgt_text:
        return ["unmatched_target"]
    if src_text and not tgt_text:
        return ["unmatched_source"]
    if kind == "scene":
        return risks
    if not matched:
        risks.append("uncertain_alignment")

    src_br = _brackets(src_text, _SRC_BRACKET_RE)
    tgt_br = _brackets(tgt_text, _TGT_BRACKET_RE)
    if len(src_br) != len(tgt_br):
        risks.append("bracket_mismatch")
    elif src_br and any(not b.strip() for b in tgt_br):
        risks.append("bracket_payload_empty")
    elif src_br:
        # Balanced bracket counts do not prove payload numbers match.
        src_br_nums = sorted(n for b in src_br for n in _NUM_RE.findall(b))
        tgt_br_nums = sorted(n for b in tgt_br for n in _NUM_RE.findall(b))
        if src_br_nums != tgt_br_nums:
            risks.append("bracket_payload_number_mismatch")

    if _numbers(src_text) != _numbers(tgt_text):
        risks.append("number_mismatch")

    src_len = max(1, len(src_text))
    tgt_len = len(tgt_text)
    ratio = tgt_len / src_len
    if kind == "body" and (ratio < 0.7 or ratio > 5.0):
        risks.append("length_ratio_outlier")
    return risks


def _pair_cost(src: str, tgt: str) -> float:
    src_len = max(1.0, float(len(src)))
    # Expected Vietnamese length roughly 2.2x-3.0x Chinese char count
    expected = src_len * 2.5
    len_cost = abs(len(tgt) - expected) / expected
    anchor_penalty = 0.0
    if _numbers(src) != _numbers(tgt):
        anchor_penalty += 1.2
    src_br = len(_SRC_BRACKET_RE.findall(src))
    tgt_br = len(_TGT_BRACKET_RE.findall(tgt))
    if src_br != tgt_br:
        anchor_penalty += 1.5
    return len_cost + anchor_penalty


def _align_segment(
    sources: list[dict[str, Any]], targets: list[dict[str, Any]]
) -> list[tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    """Monotonic DP supporting 1:1, 1:2, 2:1, 1:0, and 0:1 alignments."""
    n = len(sources)
    m = len(targets)
    if n == 0 and m == 0:
        return []
    if n == 0:
        return [([], [t]) for t in targets]
    if m == 0:
        return [([s], []) for s in sources]

    inf = 1e9
    dp = [[inf] * (m + 1) for _ in range(n + 1)]
    back: list[list[tuple[int, int] | None]] = [[None] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = 0.0

    for i in range(n + 1):
        for j in range(m + 1):
            cur = dp[i][j]
            if cur >= inf:
                continue
            # 1:1
            if i < n and j < m:
                c = cur + _pair_cost(sources[i]["text"], targets[j]["text"])
                if c < dp[i + 1][j + 1]:
                    dp[i + 1][j + 1] = c
                    back[i + 1][j + 1] = (i, j)
            # 1:2 (one source split into two targets)
            if i < n and j + 1 < m:
                joined_t = targets[j]["text"] + "\n" + targets[j + 1]["text"]
                c = cur + _pair_cost(sources[i]["text"], joined_t) + 0.35
                if c < dp[i + 1][j + 2]:
                    dp[i + 1][j + 2] = c
                    back[i + 1][j + 2] = (i, j)
            # 2:1 (two sources merged into one target)
            if i + 1 < n and j < m:
                joined_s = sources[i]["text"] + "\n" + sources[i + 1]["text"]
                c = cur + _pair_cost(joined_s, targets[j]["text"]) + 0.35
                if c < dp[i + 2][j + 1]:
                    dp[i + 2][j + 1] = c
                    back[i + 2][j + 1] = (i, j)
            # Skip source (unmatched source)
            if i < n:
                c = cur + 2.5
                if c < dp[i + 1][j]:
                    dp[i + 1][j] = c
                    back[i + 1][j] = (i, j)
            # Skip target (extra target)
            if j < m:
                c = cur + 2.5
                if c < dp[i][j + 1]:
                    dp[i][j + 1] = c
                    back[i][j + 1] = (i, j)

    pairs: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
    i, j = n, m
    while i > 0 or j > 0:
        prev = back[i][j]
        assert prev is not None
        pi, pj = prev
        pairs.append((sources[pi:i], targets[pj:j]))
        i, j = pi, pj
    pairs.reverse()
    return pairs


def align(raw: str, vi: str) -> list[dict[str, Any]]:
    """Align source and target into ordered regions with neighbor-sensitive hashes."""
    src_items = _parse_paragraphs(raw, "s")
    tgt_items = _parse_paragraphs(vi, "t")

    raw_groups: list[tuple[str, list[dict[str, Any]], list[dict[str, Any]]]] = []

    # Separate headers first
    s_idx = 0
    t_idx = 0
    src_header = (
        src_items[0] if src_items and src_items[0]["kind"] == "header" else None
    )
    tgt_header = (
        tgt_items[0] if tgt_items and tgt_items[0]["kind"] == "header" else None
    )
    if src_header or tgt_header:
        raw_groups.append(
            (
                "header",
                [src_header] if src_header else [],
                [tgt_header] if tgt_header else [],
            )
        )
        if src_header:
            s_idx = 1
        if tgt_header:
            t_idx = 1

    # Split remaining items by scene dividers when counts match; otherwise align flat.
    s_rest = src_items[s_idx:]
    t_rest = tgt_items[t_idx:]
    s_scenes = [p for p in s_rest if p["kind"] == "scene"]
    t_scenes = [p for p in t_rest if p["kind"] == "scene"]

    if s_scenes and len(s_scenes) == len(t_scenes):

        def _split_by_scene(items: list[dict[str, Any]]):
            segs: list[list[dict[str, Any]]] = []
            dividers: list[dict[str, Any]] = []
            cur: list[dict[str, Any]] = []
            for it in items:
                if it["kind"] == "scene":
                    segs.append(cur)
                    dividers.append(it)
                    cur = []
                else:
                    cur.append(it)
            segs.append(cur)
            return segs, dividers

        s_segs, s_divs = _split_by_scene(s_rest)
        t_segs, t_divs = _split_by_scene(t_rest)
        for seg_i, (ss, ts) in enumerate(zip(s_segs, t_segs, strict=True)):
            for sp, tp in _align_segment(ss, ts):
                raw_groups.append(("body", sp, tp))
            if seg_i < len(s_divs):
                raw_groups.append(("scene", [s_divs[seg_i]], [t_divs[seg_i]]))
    else:
        for sp, tp in _align_segment(s_rest, t_rest):
            kind = "scene" if (sp and all(x["kind"] == "scene" for x in sp)) else "body"
            raw_groups.append((kind, sp, tp))

    # Build final region objects with read-only adjacent context and neighbor-bound hashes
    rendered: list[tuple[str, list[dict[str, Any]], list[dict[str, Any]], str, str]] = [
        (
            kind,
            sp,
            tp,
            "\n".join(x["text"] for x in sp),
            "\n".join(x["text"] for x in tp),
        )
        for kind, sp, tp in raw_groups
    ]

    regions: list[dict[str, Any]] = []
    for idx, (kind, sp, tp, s_text, t_text) in enumerate(rendered):
        prev_s = rendered[idx - 1][3] if idx > 0 else ""
        next_s = rendered[idx + 1][3] if idx + 1 < len(rendered) else ""
        prev_t = rendered[idx - 1][4] if idx > 0 else ""
        next_t = rendered[idx + 1][4] if idx + 1 < len(rendered) else ""
        s_ids = [x["id"] for x in sp]
        t_ids = [x["id"] for x in tp]
        matched = bool(sp) and bool(tp)
        risk = _risk_flags(s_text, t_text, kind=kind, matched=matched)
        uncertain = (
            "uncertain_alignment" in risk
            or "unmatched_source" in risk
            or "unmatched_target" in risk
            or (len(s_ids) > 1 or len(t_ids) > 1)
        )
        if not matched and kind == "body":
            kind = "unmatched"
        s_off = (sp[0]["start"], sp[-1]["end"]) if sp else (0, 0)
        t_off = (tp[0]["start"], tp[-1]["end"]) if tp else (0, 0)
        regions.append(
            {
                "id": f"r{idx + 1}",
                "kind": kind,
                "source_ids": s_ids,
                "target_ids": t_ids,
                "source_text": s_text,
                "target_text": t_text,
                "prev_source": prev_s,
                "next_source": next_s,
                "prev_target": prev_t,
                "next_target": next_t,
                "offsets": {"source": s_off, "target": t_off},
                "risk": risk,
                "uncertain": uncertain,
                "input_hash": _input_hash(
                    s_text, t_text, prev_s, next_s, prev_t, next_t, s_ids, t_ids
                ),
            }
        )
    return regions


def validate_coverage(required: set[str], owners: list[str]) -> bool:
    """Return True iff every required ID is owned exactly once with no extras."""
    if len(owners) != len(set(owners)):
        return False
    return set(owners) == set(required)


def _estimate_region_tokens(region: dict[str, Any]) -> int:
    msgs = [
        {
            "role": "user",
            "content": "\n".join(
                [
                    region.get("id", ""),
                    region.get("source_text", ""),
                    region.get("target_text", ""),
                ]
            ),
        }
    ]
    return prompt_tokens(msgs)


def audit_batches(
    regions: list[dict[str, Any]],
    mode: str,
    slot: int,
) -> list[dict[str, Any]]:
    """Group regions into token-budgeted audit batches with single ownership."""
    if mode not in ("full", "selective"):
        raise ValueError(f"invalid audit mode {mode!r}; expected 'full' or 'selective'")

    if mode == "full":
        selected = list(regions)
    else:
        selected = [r for r in regions if r.get("risk") or r.get("uncertain")]

    if not selected:
        return []

    max_input_tokens = max(
        256, int(slot) - _SCHEMA_OVERHEAD_TOKENS - _MIN_OUTPUT_RESERVE_TOKENS
    )

    batches: list[dict[str, Any]] = []
    cur_items: list[dict[str, Any]] = []
    cur_tokens = 0

    for reg in selected:
        # Include read-only adjacent context in token budgeting
        ctx_overhead = prompt_tokens(
            [
                {
                    "role": "user",
                    "content": (
                        reg.get("prev_source", "")
                        + reg.get("next_source", "")
                        + reg.get("prev_target", "")
                        + reg.get("next_target", "")
                    ),
                }
            ]
        )
        reg_cost = _estimate_region_tokens(reg) + (ctx_overhead if not cur_items else 0)
        if cur_items and cur_tokens + reg_cost > max_input_tokens:
            batches.append(
                {
                    "batch_id": f"b{len(batches) + 1}",
                    "region_ids": [r["id"] for r in cur_items],
                    "regions": cur_items,
                    "estimated_tokens": cur_tokens + _SCHEMA_OVERHEAD_TOKENS,
                    "output_reserve": _MIN_OUTPUT_RESERVE_TOKENS,
                    "mode": mode,
                }
            )
            cur_items = [reg]
            cur_tokens = _estimate_region_tokens(reg) + ctx_overhead
        else:
            cur_items.append(reg)
            cur_tokens += reg_cost

    if cur_items:
        batches.append(
            {
                "batch_id": f"b{len(batches) + 1}",
                "region_ids": [r["id"] for r in cur_items],
                "regions": cur_items,
                "estimated_tokens": cur_tokens + _SCHEMA_OVERHEAD_TOKENS,
                "output_reserve": _MIN_OUTPUT_RESERVE_TOKENS,
                "mode": mode,
            }
        )
    return batches
