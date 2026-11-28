# Zero-Config Adaptive Session, Zero-Redundancy Context & Unattended `-y` Engine (`v2.9.0`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Nâng cấp `dich-truyen-agent` lên phiên bản `2.9.0` (`Architecture v2.9`, `ADR-0010`) để tự động co giãn phiên dịch ấm `AgyStreamSession` theo ngân sách ngữ cảnh `120,000` tokens (`AdaptiveSessionController`), loại bỏ `DICH_TRUYEN_TRANSLATION_BATCH_SIZE` khỏi `.env`, khử dữ liệu đọc thừa ở lượt ấm (`Lookahead Tiered Session Glossary <= 120 mục`, `Delta Glossary`, `prev_tail_path = null`), chuẩn hóa typography Kindle/EPUB (`“...”`, `‘...’`, `…`), và loại bỏ các cảnh báo giả chặn `-y` tại `crawl_reports.py` và `qa.py`.

**Architecture:** Giữ nguyên chủ quyền dữ liệu tất định của Python (`state.yaml`, `PromotionJournal`, `WorkspaceLock`, SHA-256 `evidence_hashes`, `durability="sync"`), mở rộng thêm tầng điều phối ngân sách `session_budget.py` tính trọng số động theo chữ Hán + chi phí khung cố định và tự hiệu chỉnh mỗi lượt theo telemetry `agy`. Lượt 1 mở phiên dùng lookahead phân tầng ghi `session-glossary-context.yaml` cùng `prev_tail_path` (`<= 3,000` ký tự); các lượt ấm `2..K` bỏ đọc lại `prev_tail_path` (`null`) và chỉ truyền `delta-glossary-context.yaml` (hoặc `null` nếu không đổi). Chuẩn hóa toàn bộ dấu câu/ngoặc cong bằng Python trước promote và lọc cảnh báo không chặn cho `-y`.

**Tech Stack:** Python 3.13, `uv`, Pydantic 2, LangGraph `1.2.12` + `langgraph-checkpoint-sqlite 3.1.1`, Antigravity CLI (`agy 1.5.18`), `pytest`, `ruff`.

**Design:** [2026-11-28-adaptive-lean-session-engine-design.md](../specs/2026-11-28-adaptive-lean-session-engine-design.md)

---

## Quy Tắc Thực Thi Chung (Bắt Buộc Ở Mọi Task)

- Luôn đặt biến môi trường Windows trước khi chạy `uv` và dùng `uv run python -m pytest` (vì `tests/test_benchmark_metrics.py` import `tools.*`):
  ```powershell
  $env:PYTHONUTF8=1
  $env:UV_CACHE_DIR="$PWD\.uv-cache"
  uv run python -m pytest -q
  ```
- **Forward-Only Storage Rule:** Tuyệt đối **không** sửa, nén, hoặc xóa bất kỳ file nào trong các thư mục sách hiện có dưới `books/`. Mọi test tự động chạy hoàn toàn offline trong `tmp_path` của `pytest`.
- Không dùng External LLM API trong code hoặc test.

---

## File Structure & Ownership Map

| Tệp | Hành động | Trách nhiệm duy nhất |
| --- | --- | --- |
| `pyproject.toml`, `src/dich_truyen_agent/__init__.py`, `uv.lock`, `.env.example` | Sửa | Bơm version `2.9.0`, gỡ `DICH_TRUYEN_TRANSLATION_BATCH_SIZE` khỏi `.env.example` |
| `src/dich_truyen_agent/models.py`, `orchestrator/models.py`, `cli.py` | Sửa | `batch_size: int | None = None` (Zero-Config Adaptive mặc định, giữ override tùy chọn), `CrawlReport.catalog_notes`, `batch_mode` ở `show-translation-settings` |
| `src/dich_truyen_agent/orchestrator/session_budget.py` | Tạo mới | `AdaptiveSessionController`, `compute_base_session_overhead`, `count_cjk_chars`, `estimate_chapter_cost`, hiệu chỉnh per-turn, `plan_session_window`, `should_probe_quota_mid_session` |
| `src/dich_truyen_agent/glossary.py`, `workspace.py` | Sửa | `MAX_SESSION_GLOSSARY_TERMS = 120`, `write_session_glossary_context`, `write_delta_glossary_context`, dọn staging session/delta sau promote |
| `src/dich_truyen_agent/text_norm.py` | Sửa | Đồng bộ `…`, `"..."` → `“...”` và `'...'` → `‘...’` theo dòng chẵn (bảo toàn apostrophe nội từ), dọn dòng phân cách mồ côi cuối chương |
| `src/dich_truyen_agent/crawl_reports.py`, `qa.py` | Sửa | Route lệch ordinal + chương ngắn hợp lệ vào `catalog_notes`; QA cân bằng `“”` / `‘’` và đối chiếu dấu kết câu theo bản `raw` gốc |
| `src/dich_truyen_agent/orchestrator/graph.py` | Sửa | Tích hợp `AdaptiveSessionController`, mid-session quota probe không đóng phiên, Lookahead + Delta glossary, `prev_tail_path = None` ở `Turn 2..K`, reset `session_glossary_baseline` trong `_close_session()` |
| `.harness/source/agents/translator.md`, `skills/orchestrate-book.md`, adapters | Sửa | Hỗ trợ `glossary_context_path: null` & `prev_tail_path: null` ở `Turn 2..K`, ghi chú Adaptive mặc định, sync lại bằng `tools/sync_harness_adapters.py` |
| `ARCHITECTURE.md`, `README.md` | Sửa | Cập nhật `v2.9` + `ADR-0010` và hướng dẫn vận hành Zero-Config |

---

## Task 1: Version `2.9.0`, Zero-Config `batch_size: int | None = None`, & `CrawlReport.catalog_notes`

**Files:**
- Modify: `pyproject.toml:1-15`
- Modify: `src/dich_truyen_agent/__init__.py:1-3`
- Modify: `.env.example:1-10`
- Modify: `src/dich_truyen_agent/models.py:164-181`, `447-465`
- Modify: `src/dich_truyen_agent/orchestrator/models.py:52`, `99-156`, `258`, `282`
- Modify: `src/dich_truyen_agent/cli.py:511-525`
- Test: `tests/test_models.py`, `tests/test_orchestrator_models.py`, `tests/test_cli.py`

- [ ] **Step 1: Write failing tests for Zero-Config `batch_size=None`, `CrawlReport.catalog_notes`, and `show-translation-settings` `batch_mode`**

Update `tests/test_models.py:78-105`:

```python
def test_translation_settings_default_batch_size(monkeypatch) -> None:
    monkeypatch.delenv("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", raising=False)
    settings = TranslationSettings(_env_file=None)
    assert settings.batch_size is None


def test_translation_settings_reads_environment_batch_size(monkeypatch) -> None:
    monkeypatch.setenv("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", "12")

    settings = TranslationSettings(_env_file=None)

    assert settings.batch_size == 12


def test_translation_settings_reads_dotenv_batch_size(tmp_path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("DICH_TRUYEN_TRANSLATION_BATCH_SIZE=8\n", encoding="utf-8")

    settings = TranslationSettings(_env_file=env_file)

    assert settings.batch_size == 8


def test_translation_settings_rejects_invalid_batch_size(monkeypatch) -> None:
    monkeypatch.setenv("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", "0")

    with pytest.raises(ValidationError):
        TranslationSettings(_env_file=None)
```

Update `tests/test_orchestrator_models.py:84-119`:

```python
def test_batch_size_resolution_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Explicit CLI override wins
    assert OrchestratorConfig.resolve_batch_size(explicit_batch_size=12) == 12

    # 2. Environment variable wins over .env and default
    monkeypatch.setenv("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", "8")
    env_file = tmp_path / ".env"
    env_file.write_text("DICH_TRUYEN_TRANSLATION_BATCH_SIZE=3\n", encoding="utf-8")
    assert (
        OrchestratorConfig.resolve_batch_size(
            explicit_batch_size=None, env_file=env_file
        )
        == 8
    )

    # 3. .env file wins over default
    monkeypatch.delenv("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", raising=False)
    assert (
        OrchestratorConfig.resolve_batch_size(
            explicit_batch_size=None, env_file=env_file
        )
        == 3
    )

    # 4. Default is None (Adaptive mode)
    empty_env = tmp_path / "empty.env"
    empty_env.write_text("", encoding="utf-8")
    assert (
        OrchestratorConfig.resolve_batch_size(
            explicit_batch_size=None, env_file=empty_env
        )
        is None
    )
```

Append to `tests/test_cli.py` after `test_show_translation_settings_reports_invalid_snapshot_interval`:

```python
def test_show_translation_settings_reports_adaptive_mode_when_unset(
    monkeypatch,
) -> None:
    monkeypatch.delenv("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", raising=False)
    args = build_parser().parse_args(["show-translation-settings", "--json"])

    result = run_command(args)

    assert result.status is OperationStatus.OK
    assert result.data["batch_size"] is None
    assert result.data["batch_mode"] == "adaptive"
```

- [ ] **Step 2: Run targeted tests to observe failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_models.py tests/test_orchestrator_models.py tests/test_cli.py -q
```
Expected: FAIL (`settings.batch_size == 5 != None`, `resolve_batch_size(...) == 5`, `KeyError: 'batch_mode'`).

- [ ] **Step 3: Apply Task 1 production edits**

1. In `pyproject.toml`: change `version = "2.8.0"` -> `version = "2.9.0"`.
2. In `src/dich_truyen_agent/__init__.py`: change `__version__ = "2.8.0"` -> `__version__ = "2.9.0"`.
3. In `.env.example`: remove lines 4–7 (`# Translation orchestration ... DICH_TRUYEN_TRANSLATION_BATCH_SIZE=5`). *(Note: at execution time on local workspace, also remove `DICH_TRUYEN_TRANSLATION_BATCH_SIZE=5` from untracked `.env` if present.)*
4. In `src/dich_truyen_agent/models.py`:
   - Line 170 (`TranslationSettings`):
     ```python
     batch_size: int | None = Field(default=None, ge=1)
     ```
   - `CrawlReport` (`lines 456-464`):
     ```python
     blockers: list[str] = Field(default_factory=list)
     warnings: list[str] = Field(default_factory=list)
     catalog_notes: list[str] = Field(default_factory=list)
     ```
5. In `src/dich_truyen_agent/orchestrator/models.py`:
   - `OrchestratorConfig`:
     ```python
     batch_size: int | None = None
     ```
   - Validator for `batch_size` vs positive ints:
     ```python
     @field_validator("batch_size")
     @classmethod
     def validate_optional_batch_size(cls, v: int | None) -> int | None:
         if v is not None and v <= 0:
             raise ValueError(f"must be positive: {v}")
         return v

     @field_validator(
         "timeout_seconds",
         "crawl_timeout_seconds",
         "translation_timeout_seconds",
         "qa_timeout_seconds",
         "export_timeout_seconds",
         "max_repair_attempts",
         "max_chapter_attempts",
     )
     @classmethod
     def validate_positive_int(cls, v: int) -> int:
         if v <= 0:
             raise ValueError(f"must be positive: {v}")
         return v
     ```
   - `OrchestratorConfig.resolve_batch_size`:
     ```python
     @classmethod
     def resolve_batch_size(
         cls, explicit_batch_size: int | None = None, env_file: Path | None = None
     ) -> int | None:
         """Resolve optional fixed translation batch size; returns None for Adaptive mode."""
         if explicit_batch_size is not None and explicit_batch_size > 0:
             return explicit_batch_size

         env_val = _read_env_value("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", env_file)
         if env_val:
             try:
                 val = int(env_val.strip())
                 if val > 0:
                     return val
             except ValueError:
                 pass

         return None
     ```
   - `RunPolicy`:
     ```python
     batch_size: int | None = None
     ```
6. In `src/dich_truyen_agent/cli.py` (`show-translation-settings`, lines 518-527):
   ```python
   result = OperationResult(
       status=OperationStatus.OK,
       reason="translation settings loaded",
       data={
           "batch_size": settings.batch_size,
           "batch_mode": "adaptive" if settings.batch_size is None else "fixed",
           "glossary_snapshot_interval": settings.glossary_snapshot_interval,
       },
   )
   ```

- [ ] **Step 4: Sync package metadata, format check, lint, and verify tests**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv sync --offline --all-groups
uv run ruff format --check pyproject.toml src/dich_truyen_agent/__init__.py src/dich_truyen_agent/models.py src/dich_truyen_agent/orchestrator/models.py src/dich_truyen_agent/cli.py tests/test_models.py tests/test_orchestrator_models.py tests/test_cli.py
uv run ruff check src tests main.py tools/sync_harness_adapters.py
uv run python -m pytest tests/test_models.py tests/test_orchestrator_models.py tests/test_cli.py -q
```
Expected: ALL pass (and `uv.lock` updates `dich-truyen-agent` root version to `2.9.0`).

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1
git add pyproject.toml uv.lock .env.example src/dich_truyen_agent/__init__.py src/dich_truyen_agent/models.py src/dich_truyen_agent/orchestrator/models.py src/dich_truyen_agent/cli.py tests/test_models.py tests/test_orchestrator_models.py tests/test_cli.py
git commit -m "feat(config): bump to 2.9.0, default to adaptive batch_size=None, and add CrawlReport.catalog_notes"
```

---

## Task 2: Zero-Config `AdaptiveSessionController` & Mid-Session Quota Probe Policy

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/session_budget.py`
- Create: `tests/test_session_budget.py`

- [ ] **Step 1: Write failing tests in `tests/test_session_budget.py`**

Create `tests/test_session_budget.py`:

```python
from datetime import UTC, datetime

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
    assert compute_base_session_overhead(0) == BASE_SESSION_FIXED_TOKENS
    assert compute_base_session_overhead(3000) == BASE_SESSION_FIXED_TOKENS + 1000
    assert estimate_chapter_cost(0) == FIXED_TURN_FRAMING_TOKENS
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
        usage={"input_tokens": 30_000, "cache_read_tokens": 240_000},
        step_count=13,
    )
    # rounds = max(2, round(13/3)) = 4 -> depth = 270_000 // 4 = 67_500
    assert ctrl.effective_context_tokens == 67_500

    # Turn 2 returns to normal step_count=9 (rounds=3) and lower depth=42_000
    # est_cumulative = 14_000 + 2 * (2_200 + 8_400) = 35_200 -> drops back cleanly
    ctrl.record_turn(
        3_000,
        usage={"input_tokens": 15_000, "cache_read_tokens": 111_000},
        step_count=9,
    )
    assert ctrl.effective_context_tokens == 42_000


def test_adaptive_controller_explicit_batch_size_and_window_planning() -> None:
    ctrl = AdaptiveSessionController(target_budget=120_000)
    ctrl.reset()
    assert not ctrl.should_rotate_before_next(3_000, explicit_batch_size=2)
    ctrl.record_turn(3_000)
    assert not ctrl.should_rotate_before_next(3_000, explicit_batch_size=2)
    ctrl.record_turn(3_000)
    assert ctrl.should_rotate_before_next(3_000, explicit_batch_size=2) is True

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


def test_mid_session_quota_probe_triggers() -> None:
    now = datetime.now(UTC)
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
```

- [ ] **Step 2: Run test to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_session_budget.py -q
```
Expected: FAIL (`ModuleNotFoundError: No module named 'dich_truyen_agent.orchestrator.session_budget'`).

- [ ] **Step 3: Implement `src/dich_truyen_agent/orchestrator/session_budget.py`**

Create `src/dich_truyen_agent/orchestrator/session_budget.py`:

```python
from __future__ import annotations

from typing import Any

from dich_truyen_agent.orchestrator.quota import QuotaSnapshot
from dich_truyen_agent.text_norm import CJK_IDEOGRAPH_RE

BASE_SESSION_FIXED_TOKENS = 14_000
FIXED_TURN_FRAMING_TOKENS = 2_200
CJK_TOKEN_WEIGHT = 2.8
TARGET_SESSION_CONTEXT_TOKENS = 120_000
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
    if snapshot.five_hour is not None and (
        snapshot.five_hour.remaining_fraction - floor_5h
    ) < TIGHT_QUOTA_HEADROOM:
        return True
    if snapshot.weekly is not None and (
        snapshot.weekly.remaining_fraction - floor_weekly
    ) < TIGHT_QUOTA_HEADROOM:
        return True
    return False


class AdaptiveSessionController:
    """Tracks warm stream-json session token budget and triggers clean rotation."""

    def __init__(self, *, target_budget: int = TARGET_SESSION_CONTEXT_TOKENS) -> None:
        self.target_budget = max(1, int(target_budget))
        self.session_turns: int = 0
        self.est_cumulative_tokens: int = BASE_SESSION_FIXED_TOKENS
        self.effective_context_tokens: int = BASE_SESSION_FIXED_TOKENS

    def reset(self, *, glossary_chars: int = 0) -> None:
        base = compute_base_session_overhead(glossary_chars)
        self.session_turns = 0
        self.est_cumulative_tokens = base
        self.effective_context_tokens = base

    def adjust_base_glossary(self, glossary_chars: int) -> None:
        """Update Turn-1 baseline once session glossary size is known before first turn."""
        if self.session_turns == 0:
            self.reset(glossary_chars=glossary_chars)

    def record_turn(
        self,
        raw_cjk_chars: int,
        *,
        usage: dict[str, Any] | None = None,
        step_count: int | None = None,
    ) -> int:
        """Update context depth after a promoted chapter turn and return effective tokens."""
        self.session_turns += 1
        self.est_cumulative_tokens += estimate_chapter_cost(raw_cjk_chars)

        current_turn_depth = 0
        if isinstance(usage, dict) and usage:
            in_tok = int(usage.get("input_tokens", 0) or 0)
            cache_tok = int(usage.get("cache_read_tokens", 0) or 0)
            if in_tok > 0 or cache_tok > 0:
                rounds = max(2, round((step_count or 9) / 3))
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
        return self.effective_context_tokens + next_cost > self.target_budget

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
            return [ch_id for ch_id, _ in upcoming_cjk_by_chapter[:explicit_batch_size]]

        planned: list[int] = []
        running_tokens = compute_base_session_overhead(glossary_chars)
        for ch_id, cjk_len in upcoming_cjk_by_chapter:
            cost = estimate_chapter_cost(cjk_len)
            if planned and running_tokens + cost > self.target_budget:
                break
            planned.append(ch_id)
            running_tokens += cost
        return planned
```

- [ ] **Step 4: Format, lint, and verify tests**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run ruff format --check src/dich_truyen_agent/orchestrator/session_budget.py tests/test_session_budget.py
uv run ruff check src/dich_truyen_agent/orchestrator/session_budget.py tests/test_session_budget.py
uv run python -m pytest tests/test_session_budget.py -q
```
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1
git add src/dich_truyen_agent/orchestrator/session_budget.py tests/test_session_budget.py
git commit -m "feat(session): add zero-config AdaptiveSessionController and mid-session probe policy"
```

---

## Task 3: Tiered Lookahead Session Glossary (`<= 120` Terms), Delta Glossary & Staging Cleanup

**Files:**
- Modify: `src/dich_truyen_agent/glossary.py:69-115`
- Modify: `src/dich_truyen_agent/workspace.py:719-738`
- Test: `tests/test_glossary.py`, `tests/test_translation.py`

- [ ] **Step 1: Write failing tests for tiered lookahead session glossary, delta glossary, and cleanup**

Append to `tests/test_glossary.py`:

```python
def test_tiered_session_glossary_and_delta_evolution(tmp_path: Path) -> None:
    from dich_truyen_agent.glossary import (
        initialize_glossary_file,
        merge_glossary_proposals,
        write_delta_glossary_context,
        write_session_glossary_context,
    )
    from dich_truyen_agent.models import GlossaryContext
    from dich_truyen_agent.storage import load_yaml_model

    workspace = tmp_path / "books" / "tiered-book"
    paths = workspace_paths(workspace.parent, workspace.name)
    paths.raw.mkdir(parents=True, exist_ok=True)
    paths.staging.mkdir(parents=True, exist_ok=True)
    paths.glossary_snapshots.mkdir(parents=True, exist_ok=True)

    # Seed opening chapter terms (3), canonical term (1), character term (1),
    # 1-off minor items beyond cap -> 130 terms total to verify max_terms=120 cap!
    init_terms: dict[str, dict] = {
        "主角甲": {"translation": "Chính Giáp", "category": "character"},
        "古剑": {"translation": "Cổ Kiếm", "category": "item", "is_canonical": True},
        "长老乙": {"translation": "Trưởng Lão Ất", "category": "character"},
    }
    for i in range(130):
        init_terms[f"灵草{i:03d}"] = {
            "translation": f"Linh Thảo {i:03d}",
            "category": "item",
        }
    initialize_glossary_file(workspace, init_terms)
    # Mark Cổ Kiếm canonical via raw load
    gl = load_yaml_model(paths.glossary, BookGlossary)
    gl.terms["古剑"].is_canonical = True
    from dich_truyen_agent.storage import atomic_write_yaml

    atomic_write_yaml(paths.glossary, gl)

    r1 = paths.raw / "0001.txt"
    r2 = paths.raw / "0002.txt"
    r3 = paths.raw / "0003.txt"
    r1.write_text("主角甲 cầm 灵草000", encoding="utf-8")
    r2.write_text("古剑 và 长老乙", encoding="utf-8")
    minor_text = " ".join(f"灵草{i:03d}" for i in range(1, 130))
    r3.write_text(minor_text, encoding="utf-8")

    sess_path, baseline, char_len = write_session_glossary_context(
        workspace, 1, [r1, r2, r3], max_terms=120
    )
    assert sess_path.is_file()
    assert char_len > 0
    sess_ctx = load_yaml_model(sess_path, GlossaryContext)
    assert len(sess_ctx.terms) == 120
    # Opening chapter + canonical + character are guaranteed included
    assert "主角甲" in sess_ctx.terms
    assert "灵草000" in sess_ctx.terms
    assert "古剑" in sess_ctx.terms
    assert "长老乙" in sess_ctx.terms

    # Warm Ch.2 uses only already-loaded terms (古剑, 长老乙) -> delta MUST be None!
    delta_2_path, baseline = write_delta_glossary_context(workspace, 2, r2, baseline)
    assert delta_2_path is None

    # Suppose Ch.2 backfills 长老乙 narrator_pronoun and adds new term 新兽 -> Ch.3 sees delta!
    merge_glossary_proposals(
        workspace,
        2,
        {
            "长老乙": GlossaryTerm(
                translation="Trưởng Lão Ất",
                category="character",
                source="chapter_2_proposal",
                narrator_pronoun="ông ta",
            ),
            "新兽": GlossaryTerm(
                translation="Tân Thú",
                category="other",
                source="chapter_2_proposal",
            ),
        },
    )
    r3.write_text(minor_text + " 长老乙 新兽", encoding="utf-8")
    delta_3_path, baseline = write_delta_glossary_context(workspace, 3, r3, baseline)
    assert delta_3_path is not None
    delta_3_ctx = load_yaml_model(delta_3_path, GlossaryContext)
    # Includes newly added 新兽, updated 长老乙, plus deferred 1-off items that missed top-120
    assert "新兽" in delta_3_ctx.terms
    assert "长老乙" in delta_3_ctx.terms
    assert delta_3_ctx.terms["长老乙"].narrator_pronoun == "ông ta"
    assert "古剑" not in delta_3_ctx.terms
```

Append to `tests/test_translation.py`:

```python
def test_promote_chapter_cleans_session_and_delta_glossary_artifacts(
    test_workspace: Path,
) -> None:
    paths = workspace_paths(test_workspace.parent, test_workspace.name)
    staged_txt = paths.staging / "chuong-0001-staged.txt"
    staged_txt.write_text("# Chương 1: Khởi đầu\n\nHắn mở mắt.", encoding="utf-8")
    sess_file = paths.staging / "chuong-0001-session-glossary-context.yaml"
    delta_file = paths.staging / "chuong-0001-delta-glossary-context.yaml"
    sess_file.write_text("schema_version: 1\nchapter_id: 1\nterms: {}\n", encoding="utf-8")
    delta_file.write_text("schema_version: 1\nchapter_id: 1\nterms: {}\n", encoding="utf-8")

    res = promote_chapter_translation(test_workspace, 1)
    assert res.status is OperationStatus.OK
    assert not sess_file.exists()
    assert not delta_file.exists()
```

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_glossary.py tests/test_translation.py -k "tiered_session or cleans_session" -q
```
Expected: FAIL (`ImportError: cannot import name 'write_session_glossary_context'`).

- [ ] **Step 3: Implement Task 3 changes in `glossary.py` and `workspace.py`**

In `src/dich_truyen_agent/glossary.py` (around lines 69–110):

```python
MAX_SESSION_GLOSSARY_TERMS = 120

GlossaryBaselineSnapshot = dict[
    str, tuple[str, str | None, str | None, str | None, tuple[str, ...]]
]


def _term_snapshot_value(
    term: GlossaryContextTerm,
) -> tuple[str, str | None, str | None, str | None, tuple[str, ...]]:
    return (
        term.translation,
        term.narrator_pronoun,
        term.dialogue_pronouns,
        term.note,
        tuple(term.rejected_aliases),
    )


def _to_glossary_context_term(
    glossary_term: GlossaryTerm,
    rejected_aliases: list[str],
) -> GlossaryContextTerm:
    return GlossaryContextTerm(
        translation=glossary_term.translation,
        category=glossary_term.category,
        source=glossary_term.source,
        is_canonical=glossary_term.is_canonical,
        note=glossary_term.note,
        narrator_pronoun=glossary_term.narrator_pronoun,
        dialogue_pronouns=glossary_term.dialogue_pronouns,
        rejected_aliases=rejected_aliases,
    )


def session_glossary_context_path(workspace_root: Path, chapter_id: int) -> Path:
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    return paths.staging / f"chuong-{chapter_id:04d}-session-glossary-context.yaml"


def delta_glossary_context_path(workspace_root: Path, chapter_id: int) -> Path:
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    return paths.staging / f"chuong-{chapter_id:04d}-delta-glossary-context.yaml"


def write_session_glossary_context(
    workspace_root: Path,
    chapter_id: int,
    window_raw_paths: list[Path],
    *,
    max_terms: int = MAX_SESSION_GLOSSARY_TERMS,
) -> tuple[Path, GlossaryBaselineSnapshot, int]:
    """Write tiered Turn-1 session glossary across upcoming chapters and return baseline snapshot."""
    paths = workspace_paths(workspace_root.parent, workspace_root.name)
    glossary = _load_glossary(paths)
    conflict_report = _load_conflict_report(paths)
    aliases = _rejected_aliases_by_term(glossary, conflict_report)

    window_texts = [
        p.read_text(encoding="utf-8") if p.is_file() else "" for p in window_raw_paths
    ]
    first_text = window_texts[0] if window_texts else ""

    selected_terms: dict[str, GlossaryContextTerm] = {}
    later_candidates: list[tuple[tuple[int, int, int], str, GlossaryTerm]] = []

    for term, g_term in glossary.terms.items():
        if term in first_text:
            selected_terms[term] = _to_glossary_context_term(
                g_term, aliases.get(term, [])
            )
            continue
        freq = sum(1 for txt in window_texts[1:] if term in txt)
        if freq <= 0:
            continue
        score = (
            1 if g_term.is_canonical else 0,
            1 if g_term.category == "character" else 0,
            freq,
        )
        later_candidates.append((score, term, g_term))

    remaining_slots = max(0, max_terms - len(selected_terms))
    if remaining_slots > 0 and later_candidates:
        later_candidates.sort(key=lambda item: (-item[0][0], -item[0][1], -item[0][2], item[1]))
        for _, term, g_term in later_candidates[:remaining_slots]:
            selected_terms[term] = _to_glossary_context_term(
                g_term, aliases.get(term, [])
            )

    context = GlossaryContext(chapter_id=chapter_id, terms=selected_terms)
    out_path = session_glossary_context_path(workspace_root, chapter_id)
    atomic_write_yaml(out_path, context)
    char_len = len(out_path.read_text(encoding="utf-8"))
    baseline: GlossaryBaselineSnapshot = {
        term: _term_snapshot_value(ctx_term)
        for term, ctx_term in selected_terms.items()
    }
    return out_path, baseline, char_len


def write_delta_glossary_context(
    workspace_root: Path,
    chapter_id: int,
    raw_path: Path,
    baseline: GlossaryBaselineSnapshot,
) -> tuple[Path | None, GlossaryBaselineSnapshot]:
    """Write delta glossary containing only new/updated terms unseen in session baseline."""
    raw_text = raw_path.read_text(encoding="utf-8")
    full_ctx = build_chapter_glossary_context(workspace_root, chapter_id, raw_text)

    updated_baseline = dict(baseline)
    delta_terms: dict[str, GlossaryContextTerm] = {}
    for term, ctx_term in full_ctx.terms.items():
        val = _term_snapshot_value(ctx_term)
        if baseline.get(term) != val:
            delta_terms[term] = ctx_term
            updated_baseline[term] = val

    if not delta_terms:
        return None, updated_baseline

    out_path = delta_glossary_context_path(workspace_root, chapter_id)
    atomic_write_yaml(
        out_path, GlossaryContext(chapter_id=chapter_id, terms=delta_terms)
    )
    return out_path, updated_baseline
```

And in `src/dich_truyen_agent/workspace.py:719-728`:

```python
        for extra_staging in (
            paths.staging / f"chuong-{chapter_id:04d}-glossary-context.yaml",
            paths.staging / f"chuong-{chapter_id:04d}-session-glossary-context.yaml",
            paths.staging / f"chuong-{chapter_id:04d}-delta-glossary-context.yaml",
            paths.staging / f"chuong-{chapter_id:04d}-prev-tail.txt",
        ):
            if extra_staging.is_file():
                try:
                    extra_staging.unlink()
                except OSError:
                    pass
```

- [ ] **Step 4: Format, lint, and verify tests**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run ruff format src/dich_truyen_agent/glossary.py src/dich_truyen_agent/workspace.py tests/test_glossary.py tests/test_translation.py
uv run ruff check src/dich_truyen_agent/glossary.py src/dich_truyen_agent/workspace.py tests/test_glossary.py tests/test_translation.py
uv run python -m pytest tests/test_glossary.py tests/test_translation.py -q
```
Expected: ALL PASS (1 pre-existing skip in `test_glossary.py`).

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1
git add src/dich_truyen_agent/glossary.py src/dich_truyen_agent/workspace.py tests/test_glossary.py tests/test_translation.py
git commit -m "feat(glossary): add tiered 120-term session lookahead, delta glossary, and staging cleanup"
```

---

## Task 4: Kindle/EPUB Typography Polish & Unattended `-y` Gate Refinements

**Files:**
- Modify: `src/dich_truyen_agent/text_norm.py:1-60`
- Modify: `src/dich_truyen_agent/crawl_reports.py:55-68`, `115-184`
- Modify: `src/dich_truyen_agent/qa.py:169-215`
- Test: `tests/test_translation.py`, `tests/test_crawl_reports.py`, `tests/test_qa.py`

- [ ] **Step 1: Write failing tests for typography polish, curly-quote QA, `catalog_notes`, and source-aware terminal punctuation**

Append to `tests/test_translation.py`:

```python
def test_normalize_cjk_punctuation_polishes_typography_and_trailing_dividers() -> None:
    from dich_truyen_agent.text_norm import normalize_cjk_punctuation

    src = (
        "# Chương 1: Khởi Đầu...\n"
        "\n"
        'Hắn nói: "Đi thôi... Đừng nhìn nữa!" Nàng đáp: \'Vâng……\'\n'
        "Chiến mã O'Connor phi qua bản H'Mông, lời lẻ \"không đóng.\n"
        "https://example.com/a...b?q='x'\n"
        "---\n"
        "Ở giữa vẫn giữ phân cảnh.\n"
        "……\n"
        "---\n"
    )
    norm = normalize_cjk_punctuation(src)
    lines = norm.splitlines()
    assert lines[0] == "# Chương 1: Khởi Đầu..."
    assert lines[2] == "Hắn nói: “Đi thôi… Đừng nhìn nữa!” Nàng đáp: ‘Vâng…’"
    assert lines[3] == "Chiến mã O'Connor phi qua bản H'Mông, lời lẻ \"không đóng."
    assert lines[4] == "https://example.com/a...b?q='x'"
    assert lines[5] == "---"  # internal divider preserved
    assert lines[-1] == "Ở giữa vẫn giữ phân cảnh."  # orphan trailing dividers removed
```

Append to `tests/test_crawl_reports.py`:

```python
def test_build_crawl_report_routes_ordinal_quirks_and_valid_short_chapters_to_catalog_notes(
    tmp_path: Path, style
) -> None:
    from dich_truyen_agent.models import BookMetadata, SourceScopeRecord, DiscoveredChapter
    from dich_truyen_agent.scope import compute_source_digest, save_source_scope

    books_root = tmp_path / "books"
    slug = "short-clean-book"
    entries = [
        DiscoveredChapter(
            position=1,
            source_id="c1",
            source_url="https://www.piaotia.com/book/c1.html",
            original_title="第1章 Khởi",
            parsed_ordinal=1,
        ),
        DiscoveredChapter(
            position=2,
            source_id="c2",
            source_url="https://www.piaotia.com/book/c2.html",
            original_title="番外 Lời tác giả",
            parsed_ordinal=None,
        ),
        DiscoveredChapter(
            position=3,
            source_id="c3",
            source_url="https://www.piaotia.com/book/c3.html",
            original_title="第200章 Dupe",
            parsed_ordinal=200,
        ),
    ]
    catalog = ChapterCatalog(
        chapters=[
            ChapterCatalogEntry(
                chapter_id=1,
                slug="c1",
                source_url="https://www.piaotia.com/book/c1.html",
                original_title="第1章 Khởi",
                raw_filename="0001-c1.txt",
                translation_filename="0001-c1.txt",
            ),
            ChapterCatalogEntry(
                chapter_id=2,
                slug="c2",
                source_url="https://www.piaotia.com/book/c2.html",
                original_title="番外 Lời tác giả",
                raw_filename="0002-c2.txt",
                translation_filename="0002-c2.txt",
            ),
        ]
    )
    meta = BookMetadata(
        book_slug=slug,
        source_url="https://www.piaotia.com/book/index.html",
        title="Demo",
        scope_managed=True,
    )
    initialize_workspace(books_root, meta, catalog, style)
    paths = workspace_paths(books_root, slug)
    scope_rec = SourceScopeRecord(
        source_url="https://www.piaotia.com/book/index.html",
        mode="prefix",
        requested_limit=2,
        source_count=3,
        source_digest=compute_source_digest(entries),
        selected_count=2,
        selected_chapter_ids=[1, 2],
        selected_urls=[entries[0].source_url, entries[1].source_url],
        entries=entries,
    )
    save_source_scope(paths.source_scope, scope_rec)

    (paths.raw / "0001-c1.txt").write_text("Nội dung đủ dài " * 30, encoding="utf-8")
    # 160 chars >= profile min_chapter_characters=50 and clean -> catalog_notes, NOT warnings
    (paths.raw / "0002-c2.txt").write_text("Lời tác giả xin nghỉ phép. " * 6, encoding="utf-8")
    bstate = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                raw=StageRecord(
                    status=StageStatus.COMPLETED,
                    canonical_path="raw/0001-c1.txt",
                    sha256="x",
                ),
            ),
            ChapterState(
                chapter_id=2,
                raw=StageRecord(
                    status=StageStatus.COMPLETED,
                    canonical_path="raw/0002-c2.txt",
                    sha256="y",
                ),
            ),
        ]
    )
    atomic_write_yaml(paths.state, bstate)

    profile = CrawlProfile(
        domain="www.piaotia.com",
        index=CrawlIndexProfile(chapter_link_selector=".chapters a"),
        chapter=CrawlChapterProfile(title_selector="h1", content_selector="#content"),
        encoding=CrawlEncodingProfile(index="gbk", chapter="gbk"),
        validation=CrawlValidationProfile(min_chapter_characters=50),
    )
    report = build_crawl_report(paths.root, profile, CrawlSettings(max_chapters=0))
    assert report.warnings == []
    assert any("unparsed" in n or "parsed ordinals" in n for n in report.catalog_notes)
    assert any("short author note" in n for n in report.catalog_notes)
```

Append to `tests/test_qa.py`:

```python
def test_qa_source_aware_terminal_punctuation_and_curly_quote_balance(
    qa_workspace: Path,
) -> None:
    paths = workspace_paths(qa_workspace.parent, qa_workspace.name)

    # Ch.1: raw authentically ends without sentence punctuation (date/list) -> NO warning
    (paths.raw / "0001-c1.txt").write_text("第1章 公告\n\n作者 22/4/2024", encoding="utf-8")
    (paths.translations / "0001-c1.txt").write_text(
        "# Chương 1: Thông báo\n\nTác giả 22/4/2024", encoding="utf-8"
    )
    # Ch.2: raw ends with period 。, translation is truncated without punctuation & has unbalanced “ -> warns!
    (paths.raw / "0002-c2.txt").write_text("第2章 正文\n\n他说：好。", encoding="utf-8")
    (paths.translations / "0002-c2.txt").write_text(
        "# Chương 2: Chính văn\n\nHắn nói: “Tốt", encoding="utf-8"
    )

    book_state = BookState(
        chapters=[
            ChapterState(
                chapter_id=1,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0001-c1.txt",
                    "sha256": "d1",
                },
            ),
            ChapterState(
                chapter_id=2,
                translation={
                    "status": StageStatus.COMPLETED,
                    "canonical_path": "translations/0002-c2.txt",
                    "sha256": "d2",
                },
            ),
        ]
    )
    atomic_write_yaml(paths.state, book_state)

    report = run_qa_check(qa_workspace)
    ch1_findings = [f for f in report.findings if f.chapter_id == 1]
    assert ch1_findings == []
    ch2_msgs = [f.message for f in report.findings if f.chapter_id == 2]
    assert any("Unbalanced curly double quotes" in m for m in ch2_msgs)
    assert any("missing terminal punctuation" in m for m in ch2_msgs)
```

- [ ] **Step 2: Run targeted tests to verify failures**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_translation.py tests/test_crawl_reports.py tests/test_qa.py -k "polishes_typography or catalog_notes or source_aware_terminal" -q
```
Expected: FAIL.

- [ ] **Step 3: Implement `text_norm.py`, `crawl_reports.py`, and `qa.py` refinements**

In `src/dich_truyen_agent/text_norm.py`:

```python
from __future__ import annotations

import re

CJK_IDEOGRAPH_RE = re.compile(r"[\u4e00-\u9fff]")

_PUNCT_MAP = str.maketrans(
    {
        "，": ", ",
        "。": ".",
        "！": "!",
        "？": "?",
        "；": ";",
        "：": ":",
        "、": ", ",
        "「": "“",
        "」": "”",
        "『": "‘",
        "』": "’",
        "《": "“",
        "》": "”",
        "〈": "‘",
        "〉": "’",
        "（": "(",
        "）": ")",
        "【": "[",
        "】": "]",
        "〖": "[",
        "〗": "]",
        "〔": "(",
        "〕": ")",
        "～": "~",
        "\u3000": " ",
    }
)

_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+([,.;:!?])")
_URL_RE = re.compile(r"https?://[^\s\"”’'<>()\[\]{}]+(?<![.,;:!?])")
_ELLIPSIS_RUN_RE = re.compile(r"…{2,}|\.{3,}")
_ELLIPSIS_AFTER_SPACE_RE = re.compile(r"…([^\s\n\r\"”’')\]}.,;!?])")
_INTRAWORD_APOSTROPHE_RE = re.compile(r"(?<=\w)'(?=\w)")
_ORPHAN_TRAILER_LINE_RE = re.compile(r"^\s*(?:[….\-*=~_—]{2,}|…|\(\s*\))\s*$")


def _convert_paired_quotes(line: str, quote_char: str, open_q: str, close_q: str) -> str:
    if line.count(quote_char) < 2 or line.count(quote_char) % 2 != 0:
        return line
    is_open = True
    chars: list[str] = []
    for ch in line:
        if ch == quote_char:
            chars.append(open_q if is_open else close_q)
            is_open = not is_open
        else:
            chars.append(ch)
    return "".join(chars)


def _normalize_single_quotes_line(line: str) -> str:
    if "'" not in line:
        return line
    sentinel = "\x00APOS\x00"
    while sentinel in line:
        sentinel = f"\x00{sentinel}\x00"
    protected = _INTRAWORD_APOSTROPHE_RE.sub(sentinel, line)
    converted = _convert_paired_quotes(protected, "'", "‘", "’")
    return converted.replace(sentinel, "'")


def normalize_cjk_punctuation(text: str) -> str:
    """Normalize fullwidth CJK punctuation and Kindle typography deterministically."""
    lines = text.splitlines(keepends=True)
    if not lines:
        return text
    out: list[str] = []
    for idx, line in enumerate(lines):
        if idx == 0 and line.lstrip().startswith("# "):
            out.append(line.translate(_PUNCT_MAP))
            continue
        converted = line.translate(_PUNCT_MAP)
        converted = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", converted)

        urls: list[tuple[str, str]] = []

        def _stash_url(match: re.Match[str]) -> str:
            token = f"\x00URL{len(urls)}\x00"
            while token in converted:
                token = f"\x00{token}\x00"
            urls.append((token, match.group(0)))
            return token

        converted = _URL_RE.sub(_stash_url, converted)
        converted = _ELLIPSIS_RUN_RE.sub("…", converted)
        converted = _ELLIPSIS_AFTER_SPACE_RE.sub(r"… \1", converted)
        converted = re.sub(
            r"([;!?]|[,.:](?!\d)|(?<!\d)[,.:])(?!//)([^\s\n\r\"”’')\]}.,;!?])",
            r"\1 \2",
            converted,
        )
        converted = _convert_paired_quotes(converted, '"', "“", "”")
        converted = _normalize_single_quotes_line(converted)
        for token, url in urls:
            converted = converted.replace(token, url, 1)
        out.append(converted)

    body_lines = "".join(out).splitlines()
    had_trailing_nl = text.endswith("\n")
    while len(body_lines) > 2 and _ORPHAN_TRAILER_LINE_RE.match(body_lines[-1]):
        body_lines.pop()
    result = "\n".join(body_lines)
    if had_trailing_nl or text.strip():
        result += "\n"
    return result
```

In `src/dich_truyen_agent/crawl_reports.py`:
- Track `catalog_notes: list[str] = []`.
- Route `full_source_val.get("warnings", [])` and `cat_val["warnings"]` cleanly into `catalog_notes` (deduplicated).
- At lines 163–168 (`char_len < 300`), defer emitting short-chapter warning until after scanning `residue` (`lines 171–183`):
  ```python
  if char_len == 0:
      blockers.append(f"Chapter {tc.chapter_id} raw file is empty")
  elif char_len < 300:
      if (
          char_len >= active_profile.validation.min_chapter_characters
          and not residue
      ):
          catalog_notes.append(
              f"Chapter {tc.chapter_id} short author note ({char_len} chars)"
          )
      else:
          warnings.append(
              f"Chapter {tc.chapter_id} raw body is unusually short ({char_len} chars)"
          )
  ```
- Pass `catalog_notes=catalog_notes` into `CrawlReport(...)`.

In `src/dich_truyen_agent/qa.py`:
- Add balanced curly-quote checks (`“ vs ”`, `‘ vs ’` ignoring intra-word `(?<=\w)’(?=\w)`):
  ```python
  curly_double = vi_text.count("“") - vi_text.count("”")
  if curly_double != 0:
      findings.append(
          QAFinding(
              chapter_id=cid,
              finding_type=QAFindingType.STRUCTURAL,
              severity="warning",
              message=f"Unbalanced curly double quotes (“ vs ”: difference is {curly_double}).",
              details={"difference": curly_double},
          )
      )

  vi_sq_clean = re.sub(r"(?<=\w)’(?=\w)", "", vi_text)
  curly_single = vi_sq_clean.count("‘") - vi_sq_clean.count("’")
  if curly_single != 0:
      findings.append(
          QAFinding(
              chapter_id=cid,
              finding_type=QAFindingType.STRUCTURAL,
              severity="warning",
              message=f"Unbalanced curly single quotes (‘ vs ’: difference is {curly_single}).",
              details={"difference": curly_single},
          )
      )
  ```
- Update terminal punctuation check (`lines 188-215`):
  ```python
  _TERMINAL_WRAPPERS = ('"', "”", "’", "'", "」", "』", "》", "〉", ")", "]", "}")
  _VI_TERMINAL_PUNCT = (".", "!", "?", "…")
  _RAW_TERMINAL_PUNCT = (".", "!", "?", "…", "。", "！", "？", "~", "～")

  content = vi_text.strip()
  while content and content[-1] in _TERMINAL_WRAPPERS:
      content = content[:-1].strip()

  raw_ends_with_punct = True
  is_short_ratio = False
  if raw_text is not None:
      raw_content = raw_text.strip()
      while raw_content and raw_content[-1] in _TERMINAL_WRAPPERS:
          raw_content = raw_content[:-1].strip()
      raw_ends_with_punct = bool(
          raw_content and raw_content[-1] in _RAW_TERMINAL_PUNCT
      )
      if len(raw_text.strip()) > 0:
          cjk_n = len(re.findall(r"[\u4e00-\u9fff]", raw_text))
          if cjk_n >= 100 and (len(vi_text.strip()) / len(raw_text.strip())) < 1.8:
              is_short_ratio = True

  if content and content[-1] not in _VI_TERMINAL_PUNCT and (raw_ends_with_punct or is_short_ratio):
      ...
  ```

- [ ] **Step 4: Format, lint, and verify full impacted suites**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run ruff format src/dich_truyen_agent/text_norm.py src/dich_truyen_agent/crawl_reports.py src/dich_truyen_agent/qa.py tests/test_translation.py tests/test_crawl_reports.py tests/test_qa.py
uv run ruff check src/dich_truyen_agent/text_norm.py src/dich_truyen_agent/crawl_reports.py src/dich_truyen_agent/qa.py tests/test_translation.py tests/test_crawl_reports.py tests/test_qa.py
uv run python -m pytest tests/test_translation.py tests/test_crawl_reports.py tests/test_qa.py tests/test_scoped_gates.py -q
```
Expected: ALL PASS. *(If any existing test in `test_crawl_reports.py` or `test_orchestrator_crawl.py` asserted `len(warnings) > 0` for short body `< 300`, check and ensure `< min_chapter_characters` still triggers `warnings`.)*

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1
git add src/dich_truyen_agent/text_norm.py src/dich_truyen_agent/crawl_reports.py src/dich_truyen_agent/qa.py tests/test_translation.py tests/test_crawl_reports.py tests/test_qa.py
git commit -m "feat(typography,gates): polish Kindle typography and reduce false -y gate warnings"
```

---

## Task 5: `translate_node` Adaptive Integration, Warm `null` Inputs & Harness Adapter Sync

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/graph.py` (`_build_translation_prompt`, `_check_quota_gate`, `translate_node`)
- Modify: `.harness/source/agents/translator.md`, `.harness/source/skills/orchestrate-book.md`, `.harness/source/guides/shared-main-agent.md`
- Regenerate: `AGENTS.md`, `CLAUDE.md`, `.agents/**`, `.claude/**`, `.codex/**`, `.opencode/**` via `tools/sync_harness_adapters.py`
- Test: `tests/test_orchestrator_translation_graph.py`, `tests/test_harness_source_contract.py`, `tests/test_main_guides_generated.py`

- [ ] **Step 1: Write failing tests in `tests/test_orchestrator_translation_graph.py`**

Replace `test_translate_node_adaptive_prev_tail_cold_vs_warm_turns` and add adaptive rotation + mid-session probe + `delta/null` glossary test:

```python
def test_translate_node_adaptive_budget_session_glossary_and_warm_null_inputs(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime
    from dich_truyen_agent.glossary import initialize_glossary_file
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    fix = TranslationGraphFixture(tmp_path, chapter_count=3)
    initialize_glossary_file(
        fix.wf.root,
        {
            "仙人": {"translation": "Tiên Nhân", "category": "character", "narrator_pronoun": "ông ta"},
            "古剑": {"translation": "Cổ Kiếm", "category": "item"},
        },
    )
    catalog = load_yaml_model(fix.wf.root / "chapters.yaml", ChapterCatalog)
    for ch_entry in catalog.chapters:
        (fix.wf.root / "raw" / ch_entry.raw_filename).write_text(
            ("仙人 古剑 " * 1500), encoding="utf-8"  # ~6,000 CJK chars -> rotates smoothly with tight budget
        )

    now = datetime.now(UTC)
    prompts_seen: list[tuple[int, str, str]] = []
    sessions_opened: list[int] = []

    class AdaptiveFakeSession:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.turn = 0
            self.closed = False

        def send_turn(self, prompt: str, *, timeout_seconds: int = 1800) -> HarnessRunResult:
            del timeout_seconds
            self.turn += 1
            kv = {}
            for line in prompt.splitlines():
                for key in ("chapter_id:", "glossary_context_path:", "prev_tail_path:", "staged_txt:"):
                    if line.startswith(key):
                        kv[key[:-1]] = line.split(":", 1)[1].strip()
            ch_id = int(kv["chapter_id"])
            prompts_seen.append((ch_id, kv["glossary_context_path"], kv["prev_tail_path"]))
            staged_txt = Path(kv["staged_txt"])
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            staged_txt.write_text(
                f"# Chương {ch_id}: Tiêu đề {ch_id}\n\n" + ("Tiên Nhân xuất hiện. " * 200),
                encoding="utf-8",
            )
            return HarnessRunResult(
                exit_code=0,
                started_at=now,
                ended_at=now,
                stdout_path=fix.wf.root / f"o_{ch_id}.ndjson",
                stderr_path=fix.wf.root / f"e_{ch_id}.log",
                data={
                    "conversation_id": f"sess-{self.idx}",
                    "status": "SUCCESS",
                    "usage": {"input_tokens": 12000, "cache_read_tokens": 20000, "output_tokens": 2000},
                    "step_count": 9,
                },
            )

        def close(self) -> None:
            self.closed = True

    class AdaptiveFakeRunner:
        def open_translation_session(self, **kw):
            del kw
            idx = len(sessions_opened) + 1
            sessions_opened.append(idx)
            return AdaptiveFakeSession(idx)

    # Adaptive mode (batch_size=None) + tight budget via TARGET_SESSION_CONTEXT_TOKENS patch or explicit
    from dich_truyen_agent.orchestrator import session_budget as sb

    orig_target = sb.TARGET_SESSION_CONTEXT_TOKENS
    sb.TARGET_SESSION_CONTEXT_TOKENS = 40_000
    try:
        config = OrchestratorConfig(
            workspace_root=fix.wf.root,
            start_at="translate",
            stop_after="translate",
            batch_size=None,
            seed_chapters=0,
        )
        gr = GraphRunner(fix.ops, AdaptiveFakeRunner(), config)
        outcome = gr.run()
    finally:
        sb.TARGET_SESSION_CONTEXT_TOKENS = orig_target

    assert outcome.status == "completed"
    # Ch.1 Turn 1 gets session-glossary-context & prev_tail_path=null (Ch.1)
    assert "session-glossary-context.yaml" in prompts_seen[0][1]
    assert prompts_seen[0][2] == "null"
    # Ch.2 (warm in session 1) gets prev_tail_path=null & glossary_context_path=null (no new terms!)
    assert prompts_seen[1][1] == "null"
    assert prompts_seen[1][2] == "null"
    # Budget rotated before Ch.3 -> Ch.3 opens Session 2 (cold start) with session-glossary & 3000-char prev_tail
    assert len(sessions_opened) == 2
    assert "session-glossary-context.yaml" in prompts_seen[2][1]
    assert "chuong-0003-prev-tail.txt" in prompts_seen[2][2]
    assert len(Path(prompts_seen[2][2]).read_text(encoding="utf-8")) > 2200
```

- [ ] **Step 2: Run targeted test to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_orchestrator_translation_graph.py -k "adaptive_budget_session_glossary" -q
```
Expected: FAIL.

- [ ] **Step 3: Implement Task 5 changes in `graph.py`, `.harness/source/**`, and sync adapters**

1. In `src/dich_truyen_agent/orchestrator/graph.py`:
   - Track `last_quota_snapshot: QuotaSnapshot | None = None` and `last_quota_probe_mono: float = 0.0` alongside `active_quota_guard` inside `_check_quota_gate()`, updating `last_quota_snapshot = snapshot` and `last_quota_probe_mono = time.monotonic()` on every probe.
   - Update `_build_translation_prompt()` so `glossary_context_path` renders `'null'` when `None` (`work_data.get("glossary_context_path") or "null"`), and both Turn 1 & warm `Turn 2..K` instructions explicitly state: *"Skip `view_file` on any field whose value is `null` (reusing session glossary and prior translated chapter already in session history)."*
   - In `translate_node`:
     - Replace `batch_size = config.batch_size if config else 5` with `explicit_batch_size = config.batch_size if config else None`.
     - Instantiate `controller = AdaptiveSessionController()` and `session_baseline: GlossaryBaselineSnapshot = {}` + `session_glossary_files: list[Path] = []`.
     - Inside `_close_session()`: close `session`, reset `session = None; session_model = None; session_turns = 0`, reset `controller.reset()`, clear `session_baseline.clear()`, and unlink any transient `session-glossary-context.yaml` / `delta-glossary-context.yaml` tracked in `session_glossary_files`.
     - Replace `while translated_in_batch < batch_size:` with `while True:`:
       - Before reserving/translating chapter `chapter_id`: if `session_turns > 0`, peek `raw_text` (`count_cjk_chars(...)`); if `controller.should_rotate_before_next(raw_cjk, explicit_batch_size=explicit_batch_size)` -> `_close_session()` and exit batch (`return {"phase": "translate", "batch_index": state.get("batch_index", 0) + 1, "current_chapter_id": last_chapter_id}`).
       - Check quota gate before Turn 1 (`not batch_quota_checked`) OR whenever `session_turns > 0 and should_probe_quota_mid_session(last_quota_snapshot, last_probe_mono=last_quota_probe_mono, now_mono=time.monotonic(), floor_5h=..., floor_weekly=...)` without closing session unless stopped (`if q_stop is not None: _close_session(); return q_stop`).
       - On Turn 1 (`not supports_stream` or `session_turns == 0`):
         - Plan upcoming same-model raw paths (`plan_session_window`) from remaining `PENDING` chapters in `catalog` / `state`.
         - Call `write_session_glossary_context(workspace_root, chapter_id, window_raw_paths)` -> get `(sess_gl_path, session_baseline, gl_chars)`.
         - Set `prompt_work["glossary_context_path"] = str(sess_gl_path.resolve())`, update `controller.adjust_base_glossary(gl_chars)`, refresh `3,000`-char `prev-tail.txt` if `chapter_id > 1`.
       - On warm `Turn 2..K` (`supports_stream and session_turns >= 1`):
         - Call `write_delta_glossary_context(workspace_root, chapter_id, Path(work_data["raw_path"]), session_baseline)` -> update `session_baseline`.
         - Set `prompt_work["glossary_context_path"] = str(delta_path.resolve()) if delta_path else None` and `prompt_work["prev_tail_path"] = None`.
       - After `promote_chapter_translation()` succeeds: call `controller.record_turn(raw_cjk, usage=res_data.get("usage"), step_count=res_data.get("step_count"))`, remove chapter's generic `chuong-NNNN-glossary-context.yaml` / `prev-tail.txt` if any, and if `explicit_batch_size is not None and translated_in_batch >= explicit_batch_size`: exit batch cleanly!
2. Update `.harness/source/agents/translator.md`: document `glossary_context_path` / `prev_tail_path` possibly being `null` on warm turns (`Turn 2..K`) — skip `view_file` when `null`.
3. Update `.harness/source/skills/orchestrate-book.md` & `.harness/source/guides/shared-main-agent.md` to explain Zero-Config Adaptive batch sizing (keeping `--batch-size` optional fixed override) and run `uv run python tools/sync_harness_adapters.py`.

- [ ] **Step 4: Format, lint, sync check, and run tests**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python tools/sync_harness_adapters.py
uv run ruff format src/dich_truyen_agent/orchestrator/graph.py tests/test_orchestrator_translation_graph.py
uv run ruff check src tests main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
uv run python -m pytest tests/test_orchestrator_translation_graph.py tests/test_harness_source_contract.py tests/test_main_guides_generated.py tests/test_orchestrator_policy_resume.py -q
```
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1
git add -u
git commit -m "feat(orchestrator): integrate adaptive session controller, warm null context, and adapter updates"
```

---

## Task 6: Architecture `v2.9` Documentation (`ADR-0010`), `README.md` & Full Quality Gate

**Files:**
- Modify: `ARCHITECTURE.md` (add `v2.9` milestone & `ADR-0010`, update Context Diet, Glossary Lifecycle, & QA section)
- Modify: `README.md` (update version `2.9.0`, remove `DICH_TRUYEN_TRANSLATION_BATCH_SIZE` default from `.env` quickstart)

- [ ] **Step 1: Update `ARCHITECTURE.md` and `README.md` accurately to match `v2.9.0`**

1. In `ARCHITECTURE.md`:
   - Add `v2.9` entry under Architecture Milestones summarizing `AdaptiveSessionController`, tiered `120`-term session lookahead + `delta` glossary + warm `prev_tail_path = null`, Kindle/EPUB typography polish, and `CrawlReport.catalog_notes` / source-aware QA (`ADR-0010`).
   - Append `ADR-0010` documenting the empirical basis across the 15 books (`26–13,667` CJK chars/ch), first-principles `TARGET_SESSION_CONTEXT_TOKENS = 120,000`, why `DICH_TRUYEN_TRANSLATION_BATCH_SIZE` was dropped from `.env`, why `seed_chapters = 3` was kept, and why `-y` false-warning gates were separated into `catalog_notes` and source-aware QA.
2. In `README.md`:
   - Update header to `Dich Truyen Agent (v2.9.0)` and summarize Zero-Config Adaptive batching & Kindle typography polish.
   - Remove `DICH_TRUYEN_TRANSLATION_BATCH_SIZE=5` from the `.env` snippet (noting `--batch-size` stays available as an optional fixed override).

- [ ] **Step 2: Run full repository quality gate & test suite**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv lock --check
uv run ruff format --check src tests main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff check src tests main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
uv run python -m pytest -q
```
Expected: ALL checks exit `0`, entire test suite passes (`0` failures, only 1 pre-existing optional skip in `tests/test_glossary.py`).

- [ ] **Step 3: Commit**

```powershell
$env:PYTHONUTF8=1
git add ARCHITECTURE.md README.md
git commit -m "docs(arch): document Architecture v2.9 (ADR-0010) and update README for 2.9.0"
```

---

## Final Spec Coverage Self-Check

- **§2 AdaptiveSessionController:** Covered cleanly by Task 1 (`batch_size: int | None = None`, `.env.example`) + Task 2 (`session_budget.py`, `14_000 + len//3`, `2_200 + cjk*2.8`, per-turn `rounds` calibration, `120_000` budget, `0.08` headroom / `420s` mid-session probe) + Task 5 (`graph.py`).
- **§3 Zero-Redundancy Warm Context:** Covered cleanly by Task 3 (`write_session_glossary_context` tiered `<= 120` terms, `write_delta_glossary_context`, staging cleanup) + Task 5 (`plan_session_window`, Turn-1 `session-glossary-context` + `3,000`-char `prev_tail_path`, warm `Turn 2..K` `prev_tail_path = null` + delta/null, `_close_session()` reset, `translator.md`).
- **§4 Kindle Typography & Curly-Quote QA:** Covered cleanly by Task 4 (`text_norm.py` `…`, `“...”`, `‘...’` apostrophe-safe, orphan trailer removal; `qa.py` `“”` & `‘’` balance checks).
- **§5 Unattended `-y` Gate Refinements:** Covered cleanly by Task 1 (`CrawlReport.catalog_notes`) + Task 4 (`crawl_reports.py` ordinal routing + clean short chapters `>= min_chapter_characters`, `qa.py` source-aware terminal punctuation check).
- **§6 Version `2.9.0` & Docs:** Covered cleanly by Task 1 + Task 6 (`ARCHITECTURE.md` `ADR-0010`, `README.md`, `uv.lock`).
