from __future__ import annotations

from datetime import UTC, datetime

from dich_truyen_agent.orchestrator import session_budget as sb
from dich_truyen_agent.orchestrator.quota import QuotaBucketStatus, QuotaSnapshot
from dich_truyen_agent.orchestrator.session_budget import (
    BASE_SESSION_FIXED_TOKENS,
    CJK_TOKEN_WEIGHT,
    FIXED_TURN_FRAMING_TOKENS,
    MAX_UNPROBED_WALL_SECONDS,
    TARGET_SESSION_CONTEXT_TOKENS,
    TIGHT_QUOTA_HEADROOM,
    AdaptiveSessionController,
    compute_base_session_overhead,
    count_cjk_chars,
    estimate_chapter_cost,
    should_probe_quota_mid_session,
)


def test_estimate_chapter_cost_and_overhead_scale_with_text_and_framing() -> None:
    assert count_cjk_chars("Chương 1: 李天命 hello 卫婧") == 5
    assert count_cjk_chars("") == 0
    assert compute_base_session_overhead(0) == BASE_SESSION_FIXED_TOKENS
    assert compute_base_session_overhead(-100) == BASE_SESSION_FIXED_TOKENS
    assert compute_base_session_overhead(3000) == BASE_SESSION_FIXED_TOKENS + 1000
    assert estimate_chapter_cost(0) == FIXED_TURN_FRAMING_TOKENS
    assert estimate_chapter_cost(-50) == FIXED_TURN_FRAMING_TOKENS
    assert estimate_chapter_cost(1000) == FIXED_TURN_FRAMING_TOKENS + int(
        1000 * CJK_TOKEN_WEIGHT
    )


def test_adaptive_controller_handles_tiny_chapters_and_mega_chapters() -> None:
    ctrl = AdaptiveSessionController(target_budget=TARGET_SESSION_CONTEXT_TOKENS)
    ctrl.reset(glossary_chars=6000)  # 16,000 base tokens

    # Tiny 50-CJK author notes still pay 2,200 + 140 = 2,340 framing tokens per chapter
    assert not ctrl.should_rotate_before_next(50)
    ctrl.record_turn(50)
    assert ctrl.session_turns == 1

    # Single mega-chapter > budget runs cleanly as Turn 1 (never rotates when turns == 0)
    mega = AdaptiveSessionController(target_budget=TARGET_SESSION_CONTEXT_TOKENS)
    mega.reset(glossary_chars=0)
    assert not mega.should_rotate_before_next(50_000)
    mega.record_turn(50_000)
    assert mega.session_turns == 1
    assert mega.should_rotate_before_next(2_000) is True


def test_adaptive_controller_uses_per_turn_telemetry_without_permanent_spike() -> None:
    ctrl = AdaptiveSessionController(target_budget=120_000)
    ctrl.reset(glossary_chars=0)

    # Turn 1: high-step turn spikes cache_read temporarily; next normal turn recalculates cleanly
    ctrl.record_turn(
        3_000,
        usage={"input_tokens": 40_000, "cache_read_tokens": 280_000},
        step_count=13,
    )
    # rounds = max(3, round(13/3)) = 4 -> depth = 320_000 // 4 = 80_000
    assert ctrl.effective_context_tokens == 80_000

    # Turn 2 returns to normal step_count=9 (rounds=3) and lower depth=42_000
    # est_cumulative = 34_000 + 2 * (2_200 + 8_400) = 55_200 -> drops back cleanly
    ctrl.record_turn(
        3_000,
        usage={"input_tokens": 15_000, "cache_read_tokens": 111_000},
        step_count=9,
    )
    assert ctrl.effective_context_tokens == 55_200


def test_adaptive_controller_exact_context_tokens_and_llm_call_count_precedence() -> (
    None
):
    ctrl = AdaptiveSessionController(target_budget=120_000)
    ctrl.reset(glossary_chars=6_000)  # base = 36_000

    # Priority 1: exact context_tokens anchors both est_cumulative_tokens and effective_context_tokens
    # Even when aggregate cache_read spikes due to 4 LLM calls (e.g. Ch.23 edit_file), depth stays exact!
    eff1 = ctrl.record_turn(
        2_000,
        usage={"input_tokens": 13_317, "cache_read_tokens": 294_291},
        step_count=10,
        llm_call_count=4,
        context_tokens=80_301,
    )
    assert eff1 == 80_301
    assert ctrl.est_cumulative_tokens == 80_301
    assert ctrl.should_rotate_before_next(2_000) is False  # 80_301 + 7_800 <= 120_000

    # Turn 2: exact context reaches 114k -> rotates before another 2k chapter (114k + 7.8k > 120k)
    eff2 = ctrl.record_turn(
        2_000,
        usage={"input_tokens": 10_000, "cache_read_tokens": 300_000},
        step_count=7,
        llm_call_count=3,
        context_tokens=114_000,
    )
    assert eff2 == 114_000
    assert ctrl.should_rotate_before_next(2_000) is True

    # Priority 2: when context_tokens is absent, llm_call_count beats step_count heuristic
    ctrl.reset(glossary_chars=0)
    eff_calls = ctrl.record_turn(
        2_000,
        usage={"input_tokens": 10_000, "cache_read_tokens": 190_000},
        step_count=7,
        llm_call_count=4,
        context_tokens=None,
    )
    # 200_000 // 4 = 50_000 (> est 34_000 + 7_800 = 41_800)
    assert eff_calls == 50_000

    # Priority 3: warm 7-step lean turn uses min 3 rounds (never 2 -> no 1.5x inflation!)
    ctrl.reset(glossary_chars=0)
    eff_lean = ctrl.record_turn(
        2_000,
        usage={"input_tokens": 10_000, "cache_read_tokens": 170_000},
        step_count=7,
    )
    # rounds = max(3, round(7/3)) = 3 -> 180_000 // 3 = 60_000 (instead of 90_000!)
    assert eff_lean == 60_000


def test_adaptive_controller_step_count_and_usage_edge_cases() -> None:
    ctrl = AdaptiveSessionController(target_budget=120_000)
    ctrl.reset(glossary_chars=0)

    # step_count=None and step_count=0 default to (9 / 3) = 3 rounds
    ctrl.record_turn(
        1_000,
        usage={"input_tokens": 30_000, "cache_read_tokens": 120_000},
        step_count=None,
    )
    assert ctrl.effective_context_tokens == 50_000

    ctrl.reset(glossary_chars=0)
    ctrl.record_turn(
        1_000,
        usage={"input_tokens": 30_000, "cache_read_tokens": 120_000},
        step_count=0,
    )
    assert ctrl.effective_context_tokens == 50_000

    # step_count=1 clamps rounds to minimum 3
    ctrl.reset(glossary_chars=0)
    ctrl.record_turn(
        1_000,
        usage={"input_tokens": 30_000, "cache_read_tokens": 120_000},
        step_count=1,
    )
    assert ctrl.effective_context_tokens == 50_000

    # cache_read_tokens=None or <= 0 does not corrupt depth calculation
    ctrl.reset(glossary_chars=0)
    ctrl.record_turn(
        1_000,
        usage={"input_tokens": 150_000, "cache_read_tokens": None},
        step_count=9,
    )
    assert ctrl.effective_context_tokens == 50_000

    ctrl.reset(glossary_chars=0)
    ctrl.record_turn(
        1_000,
        usage={"input_tokens": 150_000, "cache_read_tokens": -5_000},
        step_count=9,
    )
    assert ctrl.effective_context_tokens == 50_000

    # Zero / empty usage falls back cleanly to est_cumulative
    ctrl.reset(glossary_chars=0)
    ctrl.record_turn(
        1_000,
        usage={"input_tokens": 0, "cache_read_tokens": 0},
        step_count=9,
    )
    assert (
        ctrl.effective_context_tokens
        == BASE_SESSION_FIXED_TOKENS + estimate_chapter_cost(1_000)
    )


def test_adaptive_controller_reset_and_adjust_base_glossary() -> None:
    ctrl = AdaptiveSessionController(target_budget=120_000)
    ctrl.adjust_base_glossary(3_000)
    assert ctrl.est_cumulative_tokens == BASE_SESSION_FIXED_TOKENS + 1_000
    assert ctrl.effective_context_tokens == BASE_SESSION_FIXED_TOKENS + 1_000

    ctrl.record_turn(
        2_000,
        usage={"input_tokens": 30_000, "cache_read_tokens": 180_000},
        step_count=9,
    )
    assert ctrl.session_turns == 1

    # adjust_base_glossary is ignored once turns > 0
    prev_est = ctrl.est_cumulative_tokens
    ctrl.adjust_base_glossary(9_000)
    assert ctrl.est_cumulative_tokens == prev_est

    # reset() clears all per-session state cleanly
    ctrl.reset()
    assert ctrl.session_turns == 0
    assert ctrl.est_cumulative_tokens == BASE_SESSION_FIXED_TOKENS
    assert ctrl.effective_context_tokens == BASE_SESSION_FIXED_TOKENS


def test_adaptive_controller_reads_patched_default_budget() -> None:
    orig_target = sb.TARGET_SESSION_CONTEXT_TOKENS
    sb.TARGET_SESSION_CONTEXT_TOKENS = 60_000
    try:
        ctrl = AdaptiveSessionController()
        assert ctrl.target_budget == 60_000
        ctrl.reset(glossary_chars=0)
        ctrl.record_turn(6_000)  # 34_000 + 2_200 + 16_800 = 53_000
        assert ctrl.should_rotate_before_next(6_000) is True
    finally:
        sb.TARGET_SESSION_CONTEXT_TOKENS = orig_target


def test_adaptive_controller_explicit_batch_size_and_window_planning() -> None:
    ctrl = AdaptiveSessionController(target_budget=120_000)
    ctrl.reset()
    assert not ctrl.should_rotate_before_next(3_000, explicit_batch_size=2)
    ctrl.record_turn(3_000)
    assert not ctrl.should_rotate_before_next(3_000, explicit_batch_size=2)
    ctrl.record_turn(3_000)
    assert ctrl.should_rotate_before_next(3_000, explicit_batch_size=2) is True

    # Empty upcoming list returns []
    assert ctrl.plan_session_window([]) == []

    # Single mega-chapter exceeding budget always allows Turn 1 -> window of 1
    assert ctrl.plan_session_window([(99, 50_000), (100, 1_000)], glossary_chars=0) == [
        99
    ]

    # Plan lookahead window on ~13,600-CJK mega chapters -> 2 chapters fit cleanly inside 120k
    mega_window = ctrl.plan_session_window(
        [(10, 13_600), (11, 13_600), (12, 13_600)],
        glossary_chars=6_000,
    )
    assert mega_window == [10, 11]

    # Plan lookahead window with explicit fixed cap
    capped = ctrl.plan_session_window(
        [(1, 2_000), (2, 2_000), (3, 2_000), (4, 2_000)],
        explicit_batch_size=2,
    )
    assert capped == [1, 2]


def test_adaptive_ceiling_widens_for_long_chapters() -> None:
    ctrl = AdaptiveSessionController()
    ctrl.reset(glossary_chars=0)
    ctrl.record_turn(12_500, context_tokens=90_000)
    assert ctrl.effective_target_budget(12_500) == 150_000
    assert ctrl.should_rotate_before_next(12_500) is False

    short_ctrl = AdaptiveSessionController()
    assert short_ctrl.effective_target_budget(3_000) == 120_000

    fixed = AdaptiveSessionController(target_budget=100_000)
    assert fixed.effective_target_budget(15_000) == 100_000
    fixed.record_turn(15_000, context_tokens=90_000)
    assert fixed.effective_target_budget(15_000) == 100_000
    assert fixed.should_rotate_before_next(15_000) is True


def test_plan_session_window_widens_for_long_chapter_pair() -> None:
    ctrl = AdaptiveSessionController()
    assert ctrl.plan_session_window(
        [(1, 12_500), (2, 12_500)], glossary_chars=12_000
    ) == [1, 2]
    assert ctrl.plan_session_window(
        [(1, 14_500), (2, 14_500)], glossary_chars=12_000
    ) == [1, 2]
    assert ctrl.plan_session_window(
        [(1, 12_500), (2, 12_500), (3, 12_500)], glossary_chars=12_000
    ) == [1, 2, 3]

    fixed_120k = AdaptiveSessionController(target_budget=120_000)
    assert fixed_120k.plan_session_window(
        [(1, 14_500), (2, 14_500)], glossary_chars=12_000
    ) == [1]


def test_mid_session_quota_probe_triggers() -> None:
    now = datetime.now(UTC)

    # snapshot=None or raw_available=False only trigger when wall time expires
    assert (
        should_probe_quota_mid_session(
            None,
            last_probe_mono=100.0,
            now_mono=100.0 + MAX_UNPROBED_WALL_SECONDS - 1.0,
            floor_5h=0.10,
            floor_weekly=0.10,
        )
        is False
    )
    assert (
        should_probe_quota_mid_session(
            None,
            last_probe_mono=100.0,
            now_mono=100.0 + MAX_UNPROBED_WALL_SECONDS,
            floor_5h=0.10,
            floor_weekly=0.10,
        )
        is True
    )
    unavailable = QuotaSnapshot(captured_at=now, raw_available=False)
    assert (
        should_probe_quota_mid_session(
            unavailable,
            last_probe_mono=100.0,
            now_mono=110.0,
            floor_5h=0.10,
            floor_weekly=0.10,
        )
        is False
    )

    comfortable = QuotaSnapshot(
        captured_at=now,
        five_hour=QuotaBucketStatus(
            bucket_id="gemini-5h", window="5h", remaining_fraction=0.50
        ),
        weekly=QuotaBucketStatus(
            bucket_id="gemini-weekly", window="weekly", remaining_fraction=0.50
        ),
        raw_available=True,
    )
    assert (
        should_probe_quota_mid_session(
            comfortable,
            last_probe_mono=100.0,
            now_mono=100.0 + MAX_UNPROBED_WALL_SECONDS - 10.0,
            floor_5h=0.10,
            floor_weekly=0.10,
        )
        is False
    )
    assert (
        should_probe_quota_mid_session(
            comfortable,
            last_probe_mono=100.0,
            now_mono=100.0 + MAX_UNPROBED_WALL_SECONDS,
            floor_5h=0.10,
            floor_weekly=0.10,
        )
        is True
    )

    tight_5h = QuotaSnapshot(
        captured_at=now,
        five_hour=QuotaBucketStatus(
            bucket_id="gemini-5h",
            window="5h",
            remaining_fraction=0.10 + TIGHT_QUOTA_HEADROOM - 0.01,
        ),
        weekly=QuotaBucketStatus(
            bucket_id="gemini-weekly", window="weekly", remaining_fraction=0.50
        ),
        raw_available=True,
    )
    assert (
        should_probe_quota_mid_session(
            tight_5h,
            last_probe_mono=100.0,
            now_mono=110.0,
            floor_5h=0.10,
            floor_weekly=0.10,
        )
        is True
    )

    tight_weekly = QuotaSnapshot(
        captured_at=now,
        five_hour=QuotaBucketStatus(
            bucket_id="gemini-5h", window="5h", remaining_fraction=0.80
        ),
        weekly=QuotaBucketStatus(
            bucket_id="gemini-weekly",
            window="weekly",
            remaining_fraction=0.10 + TIGHT_QUOTA_HEADROOM - 0.01,
        ),
        raw_available=True,
    )
    assert (
        should_probe_quota_mid_session(
            tight_weekly,
            last_probe_mono=100.0,
            now_mono=110.0,
            floor_5h=0.10,
            floor_weekly=0.10,
        )
        is True
    )
