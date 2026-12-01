from __future__ import annotations

from typing import Any

from dich_truyen_agent.orchestrator.quota import QuotaSnapshot
from dich_truyen_agent.text_norm import CJK_IDEOGRAPH_RE

BASE_SESSION_FIXED_TOKENS = 34_000
FIXED_TURN_FRAMING_TOKENS = 2_200
CJK_TOKEN_WEIGHT = 2.8
TARGET_SESSION_CONTEXT_TOKENS = 120_000
LONG_CHAPTER_CJK_THRESHOLD = 10_000
LONG_CHAPTER_TARGET_CONTEXT_TOKENS = 150_000
TIGHT_QUOTA_HEADROOM = 0.08
MAX_UNPROBED_WALL_SECONDS = 420.0


def count_cjk_chars(text: str) -> int:
    """Count Hanzi ideographs inside a raw Chinese source string."""
    return len(CJK_IDEOGRAPH_RE.findall(text))


def compute_base_session_overhead(session_glossary_chars: int = 0) -> int:
    """Compute Turn-1 cold-start context overhead including loaded glossary size."""
    return BASE_SESSION_FIXED_TOKENS + (max(0, int(session_glossary_chars)) // 3)


def estimate_chapter_cost(raw_cjk_chars: int) -> int:
    """Estimate incremental session token growth for translating one chapter."""
    return FIXED_TURN_FRAMING_TOKENS + int(max(0, raw_cjk_chars) * CJK_TOKEN_WEIGHT)


def _non_neg_int(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def should_probe_quota_mid_session(
    snapshot: QuotaSnapshot | None,
    *,
    last_probe_mono: float,
    now_mono: float,
    floor_5h: float,
    floor_weekly: float,
) -> bool:
    """Return True when remaining quota is close to its floor or unprobed wall time expired."""
    if now_mono - last_probe_mono >= MAX_UNPROBED_WALL_SECONDS:
        return True
    if snapshot is None or not snapshot.raw_available:
        return False
    if (
        snapshot.five_hour is not None
        and (snapshot.five_hour.remaining_fraction - floor_5h) < TIGHT_QUOTA_HEADROOM
    ):
        return True
    if (
        snapshot.weekly is not None
        and (snapshot.weekly.remaining_fraction - floor_weekly) < TIGHT_QUOTA_HEADROOM
    ):
        return True
    return False


class AdaptiveSessionController:
    """Tracks warm stream-json session token budget and triggers clean rotation."""

    def __init__(self, *, target_budget: int | None = None) -> None:
        self._dynamic_ceiling = target_budget is None
        resolved_budget = (
            TARGET_SESSION_CONTEXT_TOKENS if target_budget is None else target_budget
        )
        self.target_budget = max(1, int(resolved_budget))
        self.session_turns: int = 0
        self.max_cjk_in_session: int = 0
        self.est_cumulative_tokens: int = BASE_SESSION_FIXED_TOKENS
        self.effective_context_tokens: int = BASE_SESSION_FIXED_TOKENS

    def reset(self, *, glossary_chars: int = 0) -> None:
        """Reset all per-session counters and baseline context depth."""
        base = compute_base_session_overhead(glossary_chars)
        self.session_turns = 0
        self.max_cjk_in_session = 0
        self.est_cumulative_tokens = base
        self.effective_context_tokens = base

    def adjust_base_glossary(self, glossary_chars: int) -> None:
        """Update Turn-1 baseline once session glossary size is known before first turn."""
        if self.session_turns == 0:
            self.reset(glossary_chars=glossary_chars)

    def effective_target_budget(self, next_raw_cjk_chars: int = 0) -> int:
        """Return active ceiling, widening to 150k for long chapters when dynamic."""
        if not self._dynamic_ceiling:
            return self.target_budget
        peak_cjk = max(self.max_cjk_in_session, _non_neg_int(next_raw_cjk_chars))
        if peak_cjk >= LONG_CHAPTER_CJK_THRESHOLD:
            return max(self.target_budget, LONG_CHAPTER_TARGET_CONTEXT_TOKENS)
        return self.target_budget

    def record_turn(
        self,
        raw_cjk_chars: int,
        *,
        usage: dict[str, Any] | None = None,
        step_count: int | None = None,
        llm_call_count: int | None = None,
        context_tokens: int | None = None,
    ) -> int:
        """Update context depth after a promoted chapter turn and return effective tokens."""
        self.session_turns += 1
        self.max_cjk_in_session = max(
            self.max_cjk_in_session, _non_neg_int(raw_cjk_chars)
        )

        exact_ctx = _non_neg_int(context_tokens)
        if exact_ctx > 0:
            self.est_cumulative_tokens = exact_ctx
            self.effective_context_tokens = exact_ctx
            return self.effective_context_tokens

        self.est_cumulative_tokens += estimate_chapter_cost(raw_cjk_chars)

        current_turn_depth = 0
        if isinstance(usage, dict) and usage:
            in_tok = _non_neg_int(usage.get("input_tokens"))
            cache_tok = _non_neg_int(usage.get("cache_read_tokens"))
            if in_tok > 0 or cache_tok > 0:
                calls = _non_neg_int(llm_call_count)
                if calls > 0:
                    rounds = calls
                else:
                    steps = _non_neg_int(step_count)
                    rounds = max(3, round((steps or 9) / 3))
                current_turn_depth = (in_tok + cache_tok) // rounds

        self.effective_context_tokens = max(
            self.est_cumulative_tokens, current_turn_depth
        )
        return self.effective_context_tokens

    def should_rotate_before_next(
        self,
        next_raw_cjk_chars: int,
        *,
        explicit_batch_size: int | None = None,
    ) -> bool:
        """Decide whether to rotate/close the warm session before starting the next chapter."""
        if self.session_turns <= 0:
            return False
        if explicit_batch_size is not None:
            return self.session_turns >= explicit_batch_size
        next_cost = estimate_chapter_cost(next_raw_cjk_chars)
        return self.effective_context_tokens + next_cost > self.effective_target_budget(
            next_raw_cjk_chars
        )

    def plan_session_window(
        self,
        upcoming_cjk_by_chapter: list[tuple[int, int]],
        *,
        glossary_chars: int = 0,
        explicit_batch_size: int | None = None,
    ) -> list[int]:
        """Project candidate chapter IDs fitting inside a single warm session window."""
        if not upcoming_cjk_by_chapter:
            return []
        if explicit_batch_size is not None:
            return [
                ch_id
                for ch_id, _ in upcoming_cjk_by_chapter[: max(0, explicit_batch_size)]
            ]

        planned: list[int] = []
        running_tokens = compute_base_session_overhead(glossary_chars)
        window_max_cjk = 0
        for ch_id, cjk_len in upcoming_cjk_by_chapter:
            cost = estimate_chapter_cost(cjk_len)
            window_max_cjk = max(window_max_cjk, _non_neg_int(cjk_len))
            if planned and running_tokens + cost > self.effective_target_budget(
                window_max_cjk
            ):
                break
            planned.append(ch_id)
            running_tokens += cost
        return planned
