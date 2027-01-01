"""Slot fitting, CJK cap estimation, safe span splitting, and single half-split retry."""

from __future__ import annotations

from collections.abc import Callable
from math import ceil, isfinite
import re
from typing import Any

from dich_truyen_agent.orchestrator.easy_prompt import _split_safe_spans
from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars

from .prompt import R_MODES, build_t_prompt

INITIAL_H3_CAP_CJK = 1000
MAX_OUTPUT_TOKENS = 4096
SAFETY_MARGIN_TOKENS = 256
VALID_SLOTS: tuple[int, ...] = (8192, 16384)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；\n.!?])")


def limit(ratios: list[float] | tuple[float, ...]) -> int:
    """Compute conservative CJK cap from valid output_tokens / source_cjk ratios."""
    v = sorted(ratios)
    if not v or any(not isfinite(x) or x <= 0 for x in v):
        raise ValueError("no valid length estimate")
    cap = int(MAX_OUTPUT_TOKENS / (1.15 * v[ceil(0.95 * len(v)) - 1]))
    if cap < 1:
        raise ValueError("invalid cap")
    return cap


def fits(prompt_tokens: int, slot: int) -> bool:
    """Verify prompt_tokens + 4096 + 256 <= slot for supported Hy-MT3 slot sizes."""
    return (
        slot in VALID_SLOTS
        and 0 < prompt_tokens <= slot - MAX_OUTPUT_TOKENS - SAFETY_MARGIN_TOKENS
    )


def check_cover(
    spans: list[tuple[int, int]] | tuple[tuple[int, int], ...], length: int
) -> None:
    """Verify spans form a contiguous, non-overlapping partition of [0, length)."""
    cursor = 0
    for lo, hi in spans:
        if lo != cursor or not lo < hi <= length:
            raise ValueError("gap or overlap")
        cursor = hi
    if cursor != length or not length:
        raise ValueError("incomplete chapter")


def pool_dual_slot_cap(ratios_8k: list[float], ratios_16k: list[float]) -> int:
    """Pool valid output/CJK ratios from both 8K and 16K H3 dev runs into one cap."""
    combined = [
        float(r)
        for r in (*ratios_8k, *ratios_16k)
        if isinstance(r, (int, float)) and isfinite(r) and r > 0
    ]
    return limit(combined)


def _trim_tail_by_sentence(tail: str) -> str:
    """Remove the oldest sentence from tail, returning '' if only one segment remains."""
    parts = [p for p in _SENTENCE_SPLIT_RE.split(tail or "") if p]
    if len(parts) <= 1:
        return ""
    return "".join(parts[1:])


def fit_span_prompt(
    *,
    mode: str,
    raw_span: str,
    chapter_ctx: Any,
    style: dict[str, Any] | str,
    tail: str,
    slot: int,
    count_prompt: Callable[[list[dict[str, str]]], int],
    note: bool = False,
    previous_note: bool = False,
    continuation: bool = False,
    prev_chunk_vi: str = "",
) -> dict[str, Any]:
    """Fit a single span into slot via exact token counting without dropping required terms.

    Trimming order: examples -> optional terms (via shrinking soft_cap) -> oldest tail sentence.
    Never drops required terms or empties an existing non-empty tail; caller must shrink span instead.
    """
    work_style: dict[str, Any] | str = dict(style) if isinstance(style, dict) else style
    work_tail = prev_chunk_vi if continuation else (tail or "")
    had_tail = (
        bool(work_tail)
        and mode in {"H3", "R2", "R3", "R4"}
        and not (note or previous_note)
    )
    dropped = {"examples": 0, "optional_terms": 0, "tail_sentences": 0}
    soft_cap = 2500

    while True:
        messages, meta = build_t_prompt(
            mode,
            raw_span,
            chapter_ctx,
            work_style,
            work_tail,
            note=note,
            previous_note=previous_note,
            continuation=continuation,
            prev_chunk_vi=work_tail if continuation else "",
            soft_cap=soft_cap,
        )
        tok = int(count_prompt(messages))
        if fits(tok, slot):
            return {
                "fits": True,
                "messages": messages,
                "prompt_tokens": tok,
                "dropped": dropped,
                "meta": meta,
                "tail_used": work_tail if had_tail else "",
            }
        # 1. Drop style examples
        if (
            mode not in R_MODES
            and isinstance(work_style, dict)
            and work_style.get("examples")
        ):
            dropped["examples"] += len(work_style["examples"])
            work_style = {**work_style, "examples": []}
            continue
        # 2. Drop optional terms (never required terms)
        if meta["optional_terms"] and soft_cap > 0:
            dropped["optional_terms"] += 1
            soft_cap = max(0, soft_cap - max(250, soft_cap // 2))
            if soft_cap == 0 and meta["optional_terms"]:
                # Force zero optional budget once more, then proceed to tail trimming.
                continue
            continue
        # 3. Trim tail by sentence, never dropping the ENTIRE existing tail
        if had_tail and work_tail:
            shorter = _trim_tail_by_sentence(work_tail)
            if shorter:
                work_tail = shorter
                dropped["tail_sentences"] += 1
                continue
        return {
            "fits": False,
            "messages": messages,
            "prompt_tokens": tok,
            "dropped": dropped,
            "meta": meta,
            "reason": "needs_smaller_span",
        }


def plan_t_spans(
    raw_text: str,
    *,
    cap_cjk: int = INITIAL_H3_CAP_CJK,
    local_only: bool = True,
) -> dict[str, Any]:
    """Split raw_text on exact scene/sentence boundaries outside brackets with full coverage."""
    if not raw_text:
        return {
            "status": "incomplete" if local_only else "agy",
            "spans": [],
            "reason": "empty_source",
        }
    if count_cjk_chars(raw_text) <= cap_cjk:
        spans = [(0, len(raw_text))]
    else:
        raw_spans = _split_safe_spans(raw_text, cap_cjk)
        if not raw_spans:
            return {
                "status": "incomplete" if local_only else "agy",
                "spans": [],
                "reason": "no_safe_boundary",
            }
        spans = [(int(lo), int(hi)) for lo, hi in raw_spans]
    try:
        check_cover(spans, len(raw_text))
    except ValueError as exc:
        return {
            "status": "incomplete" if local_only else "agy",
            "spans": [],
            "reason": f"coverage_error:{exc}",
        }
    return {"status": "local", "spans": spans, "reason": "ok"}


def split_span_once(
    raw_text: str, span: tuple[int, int]
) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """Split a single failing span roughly in half at a safe boundary outside brackets."""
    lo, hi = span
    sub = raw_text[lo:hi]
    sub_cjk = count_cjk_chars(sub)
    if sub_cjk <= 1 or len(sub) < 2:
        return None
    target = max(1, sub_cjk // 2)
    parts = _split_safe_spans(sub, target)
    if not parts or len(parts) < 2:
        return None
    # Merge into exactly 2 non-empty contiguous halves closest to midpoint.
    mid = len(sub) // 2
    boundaries = [lo + int(end) for _s, end in parts[:-1]]
    cut = min(boundaries, key=lambda pos: abs(pos - (lo + mid)))
    if not (lo < cut < hi):
        return None
    return (lo, cut), (cut, hi)


def is_truncated_output(
    *,
    finish_reason: str | None,
    truncated: bool,
    completion_tokens: int,
    text: str,
    max_output_tokens: int = MAX_OUTPUT_TOKENS,
    source_span: str | None = None,
) -> bool:
    """Detect length-truncated outputs conservatively."""
    if truncated:
        return True
    if str(finish_reason or "").lower() == "length":
        return True
    if int(completion_tokens or 0) >= max_output_tokens:
        return True
    stripped = (text or "").rstrip()
    if source_span is not None and not stripped:
        return True
    if (
        finish_reason == "stop"
        and source_span
        and source_span.rstrip().endswith(("：", ":"))
        and stripped.endswith(("：", ":"))
    ):
        return False
    if stripped and stripped[-1] in {",", ";", ":", "，", "；", "：", "、", "（", "("}:
        return True
    return False


def generate_span_with_single_split(
    raw_text: str,
    span: tuple[int, int],
    generate_fn: Callable[[tuple[int, int], str], dict[str, Any]],
    *,
    initial_tail: str = "",
    source_aware: bool = False,
) -> dict[str, Any]:
    """Generate a span; on truncation discard it, split once into left+right, and keep all costs."""
    attempts: list[dict[str, Any]] = []
    first = dict(generate_fn(span, initial_tail))
    attempts.append({**first, "span": span, "stage": "initial"})
    if not is_truncated_output(
        finish_reason=first.get("finish_reason"),
        truncated=bool(first.get("truncated", False)),
        completion_tokens=int(first.get("completion_tokens") or 0),
        text=str(first.get("content") or ""),
        source_span=raw_text[slice(*span)] if source_aware else None,
    ):
        return {
            "status": "ok",
            "spans": [span],
            "text": str(first.get("content") or ""),
            "attempts": attempts,
            "split_used": False,
        }

    halves = split_span_once(raw_text, span)
    if halves is None:
        return {
            "status": "incomplete",
            "spans": [],
            "text": "",
            "attempts": attempts,
            "split_used": False,
            "reason": "cannot_split_truncated_span",
        }
    left, right = halves
    check_cover(
        [
            (left[0] - span[0], left[1] - span[0]),
            (right[0] - span[0], right[1] - span[0]),
        ],
        span[1] - span[0],
    )

    left_res = dict(generate_fn(left, initial_tail))
    attempts.append({**left_res, "span": left, "stage": "split_left"})
    if is_truncated_output(
        finish_reason=left_res.get("finish_reason"),
        truncated=bool(left_res.get("truncated", False)),
        completion_tokens=int(left_res.get("completion_tokens") or 0),
        text=str(left_res.get("content") or ""),
        source_span=raw_text[slice(*left)] if source_aware else None,
    ):
        return {
            "status": "incomplete",
            "spans": [],
            "text": "",
            "attempts": attempts,
            "split_used": True,
            "reason": "split_child_truncated",
        }

    right_res = dict(generate_fn(right, str(left_res.get("content") or "")))
    attempts.append({**right_res, "span": right, "stage": "split_right"})
    if is_truncated_output(
        finish_reason=right_res.get("finish_reason"),
        truncated=bool(right_res.get("truncated", False)),
        completion_tokens=int(right_res.get("completion_tokens") or 0),
        text=str(right_res.get("content") or ""),
        source_span=raw_text[slice(*right)] if source_aware else None,
    ):
        return {
            "status": "incomplete",
            "spans": [],
            "text": "",
            "attempts": attempts,
            "split_used": True,
            "reason": "split_child_truncated",
        }

    joined = f"{str(left_res.get('content') or '').rstrip()}\n{str(right_res.get('content') or '').lstrip()}"
    return {
        "status": "ok",
        "spans": [left, right],
        "text": joined,
        "attempts": attempts,
        "split_used": True,
    }
