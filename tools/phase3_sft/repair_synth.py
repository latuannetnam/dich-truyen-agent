from __future__ import annotations

import json
import random
import re
from typing import Any

from dich_truyen_agent.models import GlossaryContext
from dich_truyen_agent.orchestrator.hybrid import (
    _apply_line_patches,
    _format_local_glossary_compact,
)
from dich_truyen_agent.orchestrator.hybrid_quality import verify_chunk_translation
from dich_truyen_agent.orchestrator.runners.llama_server import _estimate_prompt_tokens
from tools.phase3_sft import MAX_SAMPLE_EST_TOKENS
from tools.phase3_sft.glossary_slice import build_v2112_repair_messages

REPAIR_MODES: tuple[str, ...] = (
    "quote",
    "alias_or_pronoun",
    "cjk_leak",
    "missing_term",
)
_PRONOUN_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    (r"(?<!\w)hắn(?!\w)", "anh ấy"),
    (r"(?<!\w)nàng(?!\w)", "cô ta"),
    (r"(?<!\w)ta(?!\w)", "tôi"),
)


def _body_line_indices(lines: list[str]) -> list[int]:
    return [
        i
        for i, ln in enumerate(lines)
        if ln.strip() and not (i == 0 and ln.lstrip().startswith("#"))
    ]


def _inject_quote_error(
    lines: list[str],
) -> tuple[int, str, str] | None:
    for idx in _body_line_indices(lines):
        ln = lines[idx]
        if "“" in ln and "”" in ln:
            broken = ln.replace("”", "", 1)
            if broken != ln:
                return idx, broken, "unbalanced_quotes"
    for idx in _body_line_indices(lines):
        ln = lines[idx]
        if len(ln.strip()) >= 12:
            return idx, f'"{ln}', "unbalanced_quotes"
    return None


def _inject_alias_or_pronoun_error(
    lines: list[str], ctx: GlossaryContext
) -> tuple[int, str, str] | None:
    for _term, entry in ctx.terms.items():
        if not entry.rejected_aliases:
            continue
        alias = entry.rejected_aliases[0]
        for idx in _body_line_indices(lines):
            ln = lines[idx]
            if entry.translation in ln:
                broken = ln.replace(entry.translation, alias, 1)
                if broken != ln:
                    return idx, broken, f"rejected_alias:{alias}"
    for idx in _body_line_indices(lines):
        ln = lines[idx]
        for pat, bad in _PRONOUN_REPLACEMENTS:
            broken, count = re.subn(pat, bad, ln, count=1, flags=re.IGNORECASE)
            if count > 0 and broken != ln:
                return idx, broken, f"modern_pronoun:{bad}"
    return None


def _inject_cjk_leak(
    lines: list[str], ctx: GlossaryContext
) -> tuple[int, str, str] | None:
    for term, entry in ctx.terms.items():
        for idx in _body_line_indices(lines):
            ln = lines[idx]
            if entry.translation in ln:
                broken = ln.replace(entry.translation, term, 1)
                if broken != ln:
                    return idx, broken, f"cjk_residue:{term}"
    return None


def _inject_missing_term(
    lines: list[str], raw_text: str, ctx: GlossaryContext
) -> tuple[int, str, dict[str, str]] | None:
    for term, entry in ctx.terms.items():
        if not entry.translation:
            continue
        if sum(ln.count(entry.translation) for ln in lines) != 1:
            continue
        for idx in _body_line_indices(lines):
            ln = lines[idx]
            if entry.translation in ln:
                broken = ln.replace(entry.translation, "thứ đó", 1)
                if broken != ln:
                    pos = raw_text.find(term)
                    if pos >= 0:
                        start = max(0, pos - 40)
                        end = min(len(raw_text), pos + len(term) + 40)
                        snippet = raw_text[start:end].replace("\n", " ").strip()
                    else:
                        snippet = term
                    return (
                        idx,
                        broken,
                        {
                            "term": term,
                            "expected": entry.translation,
                            "snippet": snippet,
                        },
                    )
    return None


def synthesize_repair_samples(
    source_pool: list[dict[str, Any]],
    *,
    target_count: int = 120,
    rng: random.Random,
    max_est_tokens: int = MAX_SAMPLE_EST_TOKENS,
) -> list[dict[str, Any]]:
    """Deterministically build validated repair_lines JSON SFT samples across 4 fault modes."""
    if not source_pool or target_count <= 0:
        return []
    candidates = list(source_pool)
    rng.shuffle(candidates)
    out: list[dict[str, Any]] = []
    used_cursor = 0
    max_attempts = max(target_count * 6, len(candidates) * 4)

    for attempt in range(max_attempts):
        if len(out) >= target_count:
            break
        mode = REPAIR_MODES[len(out) % len(REPAIR_MODES)]
        src = candidates[used_cursor % len(candidates)]
        used_cursor += 1
        clean_vi = str(src["vi_text"])
        raw_text = str(src["raw_text"])
        ctx: GlossaryContext = src["glossary_ctx"]
        style_data: dict[str, Any] = src["style_data"]
        is_cont = bool(src.get("is_continuation", False))
        chapter_id = int(src["chapter_id"])
        lines = clean_vi.splitlines()
        if len(_body_line_indices(lines)) < 2:
            continue

        bad_lines: list[dict[str, Any]] = []
        missing_terms: list[dict[str, str]] = []
        broken_lines = list(lines)

        if mode == "quote":
            hit = _inject_quote_error(lines)
            if hit is None:
                continue
            idx, broken_line, reason = hit
            broken_lines[idx] = broken_line
            bad_lines.append(
                {
                    "line": idx + 1,
                    "reason": reason,
                    "before": lines[idx - 1] if idx > 0 else "",
                    "text": broken_line,
                    "after": lines[idx + 1] if idx + 1 < len(lines) else "",
                }
            )
            patch_idx = idx
        elif mode == "alias_or_pronoun":
            hit = _inject_alias_or_pronoun_error(lines, ctx)
            if hit is None:
                continue
            idx, broken_line, reason = hit
            broken_lines[idx] = broken_line
            bad_lines.append(
                {
                    "line": idx + 1,
                    "reason": reason,
                    "before": lines[idx - 1] if idx > 0 else "",
                    "text": broken_line,
                    "after": lines[idx + 1] if idx + 1 < len(lines) else "",
                }
            )
            patch_idx = idx
        elif mode == "cjk_leak":
            hit = _inject_cjk_leak(lines, ctx)
            if hit is None:
                continue
            idx, broken_line, reason = hit
            broken_lines[idx] = broken_line
            bad_lines.append(
                {
                    "line": idx + 1,
                    "reason": reason,
                    "before": lines[idx - 1] if idx > 0 else "",
                    "text": broken_line,
                    "after": lines[idx + 1] if idx + 1 < len(lines) else "",
                }
            )
            patch_idx = idx
        else:
            hit_m = _inject_missing_term(lines, raw_text, ctx)
            if hit_m is None:
                continue
            idx, broken_line, miss = hit_m
            broken_lines[idx] = broken_line
            missing_terms.append(miss)
            patch_idx = idx

        broken_vi = "\n".join(broken_lines)
        patches = [{"line": patch_idx + 1, "text": lines[patch_idx]}]
        repaired = _apply_line_patches(broken_vi, patches)
        if repaired != clean_vi:
            continue
        ver = verify_chunk_translation(
            raw_text,
            repaired,
            ctx,
            is_continuation=is_cont,
            chapter_id=chapter_id,
        )
        if (
            not ver.header_ok
            or ver.cjk_char_count > 0
            or ver.rejected_alias_count > 0
            or ver.quote_unbalanced
        ):
            continue

        msgs = build_v2112_repair_messages(
            chapter_id=chapter_id,
            style_data=style_data,
            glossary_context_text=_format_local_glossary_compact(ctx),
            bad_lines=bad_lines,
            missing_terms=missing_terms or None,
            translated_lines=broken_lines if missing_terms else None,
            raw_text=raw_text if missing_terms else None,
        )
        if missing_terms and f"- Dòng {patch_idx + 1}: " not in msgs[1]["content"]:
            continue
        assistant_json = json.dumps({"patches": patches}, ensure_ascii=False)
        est_tokens = _estimate_prompt_tokens(
            msgs[0]["content"] + "\n" + msgs[1]["content"] + "\n" + assistant_json
        )
        if est_tokens > max_est_tokens:
            continue
        out.append(
            {
                "id": f"{src['book']}:ch{chapter_id:04d}:c{src['chunk_idx']}:repair:{attempt}",
                "task": "repair_json",
                "repair_mode": mode,
                "book": src["book"],
                "chapter_id": chapter_id,
                "chunk_idx": int(src["chunk_idx"]),
                "prev_tail_source_chapter_id": None,
                "est_total_tokens": est_tokens,
                "broken_vi": broken_vi,
                "messages": [*msgs, {"role": "assistant", "content": assistant_json}],
            }
        )
    return out
