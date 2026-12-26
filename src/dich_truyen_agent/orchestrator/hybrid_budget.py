"""Balanced generation budgets. Integer ceilings avoid floating-point boundary drift."""

from dataclasses import dataclass
import json
from typing import Any
from .runners.llama_server import LocalCompletionResult, _estimate_prompt_tokens


@dataclass(frozen=True)
class Budget:
    prompt: int
    reserve: int
    max_tokens: int
    fits: bool


def prompt_tokens(messages: list[dict[str, str]]) -> int:
    rendered = "\n".join(m["content"] for m in messages)
    return (11 * _estimate_prompt_tokens(rendered) + 9) // 10


def _bounded(ctx: int, prompt: int, reserve: int, limit: int) -> Budget:
    maximum = min(limit, ctx - prompt - 512)
    return Budget(prompt, reserve, maximum, maximum >= reserve)


def budget(ctx: int, prompt: int, cjk: int, chars: int, limit: int = 12288) -> Budget:
    reserve = max(512, 128 + (max(8 * cjk, 4 * chars) + 4) // 5)
    return _bounded(ctx, prompt, reserve, limit)


def patch_budget(
    ctx: int, prompt: int, patches: list[dict[str, Any]], limit: int = 2048
) -> Budget:
    rendered = json.dumps({"patches": patches}, ensure_ascii=False)
    return _bounded(ctx, prompt, _estimate_prompt_tokens(rendered), min(2048, limit))


def is_cut(result: LocalCompletionResult) -> bool:
    reason = getattr(result, "finish_reason", None)
    limit = getattr(result, "requested_max_tokens", None)
    return (
        reason == "length"
        or getattr(result, "truncated", None) is True
        or (
            not reason
            and limit is not None
            and getattr(result, "completion_tokens", 0) >= limit
        )
    )
