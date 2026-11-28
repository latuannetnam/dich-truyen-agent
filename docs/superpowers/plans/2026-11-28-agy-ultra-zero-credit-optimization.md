# Agy Ultra Zero-Credit & Lean Pipeline Optimization (v2.8.0) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Nâng cấp `dich-truyen-agent` lên phiên bản `2.8.0` (Architecture v2.8) để chạy dịch tiểu thuyết qua `agy` CLI (`v1.5.18`) bằng hệ model **Gemini 4** (`Neon` + `Hydrogen`) với **0 phát sinh AI Credit**, tận dụng tối đa gói **Google AI Ultra** (tự động ngủ chờ chu kỳ 5h ngoài SQLite, dừng sạch theo sàn Tuần), phiên ấm `stream-json` cho mỗi micro-batch 5 chương, khóa quyền qua `--settings`, tinh gọn ngữ cảnh (`prev_tail_path`, bỏ đọc `glossary.yaml`), Shift-Left QA và tối ưu lưu trữ forward-only.

**Architecture:** Giữ nguyên chủ quyền dữ liệu tất định của Python (`state.yaml`, `PromotionJournal`, `WorkspaceLock`, SHA-256 `evidence_hashes`, export EPUB/AZW3/PDF) và đồ thị LangGraph `1.2.12` dùng `durability="sync"` + SQLite `WAL`. Bổ sung tầng `UltraQuotaGuard` (`agy -p "/usage"` không tắt slash command + `"useG1Credits": false`), tầng `AgyStreamSession` (`--input-format stream-json --output-format stream-json` tái sử dụng phiên trong batch cùng model), nhúng trực tiếp chỉ dẫn vào prompt của 3 pha agent, và chuẩn hóa adapter `.agents/` + hooks.

**Tech Stack:** Python 3.13, `uv`, Pydantic 2, LangGraph `1.2.12` + `langgraph-checkpoint-sqlite 3.1.1`, Antigravity CLI (`agy 1.5.18`), `pytest`, `ruff`.

**Design:** [2026-11-28-agy-ultra-zero-credit-optimization-design.md](../specs/2026-11-28-agy-ultra-zero-credit-optimization-design.md)

---

## Quy Tắc Thực Thi Chung (Bắt Buộc Ở Mọi Task)

- Luôn đặt biến môi trường Windows trước khi chạy `uv`:
  ```powershell
  $env:PYTHONUTF8=1
  $env:UV_CACHE_DIR="$PWD\.uv-cache"
  ```
- **Forward-Only Storage Rule:** Tuyệt đối **không** sửa, nén, hoặc xóa bất kỳ file nào trong 12 thư mục sách hiện có dưới `books/`. Mọi thử nghiệm live đều dùng `tools/clone_book_benchmark.py` sang slug tạm riêng.
- **Không dùng External LLM API** trong code hay test tự động; toàn bộ test `pytest` ở Task 1–7 chạy hoàn toàn offline với mock/fixtures.

---

## File Structure & Ownership Map

| Tệp | Hành động | Trách nhiệm duy nhất |
| --- | --- | --- |
| `pyproject.toml`, `src/dich_truyen_agent/__init__.py`, `src/dich_truyen_agent/models.py`, `uv.lock` | Sửa | Đồng bộ version `2.8.0`, `CrawlSettings.user_agent`, `TranslationSettings.glossary_snapshot_interval` |
| `src/dich_truyen_agent/orchestrator/models.py`, `runners/base.py`, `.env.example` | Sửa | Tham số model Gemini 4 (`global`, `escalation`, `translation`, `seed_chapters`), quota (`quota_floor_5h`, `quota_floor_weekly`, `quota_auto_wait_5h`), `RunPolicy`, `RunSummary` telemetry |
| `src/dich_truyen_agent/orchestrator/quota.py` | Tạo mới | `UltraQuotaGuard` parse `agy -p "/usage" --output-format json`, đánh giá ngưỡng sàn 5h/Tuần, kiểm tra dấu hiệu cạn quota |
| `src/dich_truyen_agent/orchestrator/attempts.py` | Sửa | Bổ sung `AttemptJournal.release()` hoàn trả attempt khi đứt vì quota |
| `src/dich_truyen_agent/orchestrator/runners/agy_stream.py` | Tạo mới | `AgyStreamSession` giữ tiến trình `agy --input-format stream-json --output-format stream-json`, timeout từng turn, delta usage, Windows Job Object |
| `src/dich_truyen_agent/orchestrator/runners/agy.py` | Sửa | Sinh ephemeral `--settings` (`useG1Credits: false` + quyền theo pha), truyền `--mode accept-edits --disable-slash-commands`, `open_translation_session()` |
| `src/dich_truyen_agent/text_norm.py` | Tạo mới | `normalize_cjk_punctuation()` chuyển dấu câu CJK toàn giác sang tiếng Việt chuẩn đối xứng (`“...”`, `‘...’`) |
| `src/dich_truyen_agent/workspace.py` | Sửa | `prev_tail_path` (`<= 1800` chars), Shift-Left `verify_staged_chapter()` (chặn chữ Hán, tỷ lệ `[1.5, 6.0]`), chuẩn hóa CJK trước SHA-256, snapshot mỗi 50 chương & tự dọn staging sau promote |
| `src/dich_truyen_agent/glossary.py` | Sửa | `normalize_glossary_translation()` khử conflict giả hoa/thường/khoảng trắng |
| `src/dich_truyen_agent/qa.py` | Sửa | Sửa ngưỡng độ dài CJK `[1.8, 5.5]` (`cjk_chars >= 100`) và giữ tương thích fixture không CJK |
| `src/dich_truyen_agent/orchestrator/state.py`, `tracer.py`, `graph.py`, `orchestrator.py`, `cli.py` | Sửa | `durability="sync"`, SQLite WAL, `recursion_limit`, 3-branch resume LangGraph 1.2, ngủ chờ 5h ở vòng ngoài `BookOrchestrator`, nhúng prompt 3 pha, telemetry & CLI flags mới, sửa lỗi `QAReport` import |
| `.harness/source/**`, `tools/sync_harness_adapters.py`, `.agents/**` | Sửa | Hợp nhất `.agents/` thay `.agent/`, frontmatter YAML array, 2-turn `translator.md`, sửa `.agents/hooks.json` & `check_external_llm.py` (`args` + `google.genai`) |
| `ARCHITECTURE.md`, `README.md`, `docs/benchmarks/...` | Sửa / Tạo mới | Ghi nhận `v2.8` & `ADR-0009`, cập nhật hướng dẫn & báo cáo Benchmark 3 chương |

---

## Task 1: Package Version `2.8.0` & Tiered Gemini 4 / Quota Config Models

**Files:**
- Modify: `pyproject.toml:1-10`
- Modify: `src/dich_truyen_agent/__init__.py:1-3`
- Modify: `src/dich_truyen_agent/models.py:141-163`
- Modify: `src/dich_truyen_agent/orchestrator/models.py:16-261`
- Modify: `src/dich_truyen_agent/orchestrator/runners/base.py:45-58`
- Modify: `.env.example:1-22`
- Test: `tests/test_model_resolution.py`, `tests/test_orchestrator_models.py`

- [ ] **Step 1: Write failing tests for v2.8.0 version, Gemini 4 defaults, escalation routing, and quota config resolution**

Append to `tests/test_model_resolution.py` (and update existing default assertion in `test_resolve_models_defaults` and `test_resolve_model_for_phase_routing`):

```python
# Update test_resolve_models_defaults in tests/test_model_resolution.py:
def test_resolve_models_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("DICH_TRUYEN_GLOBAL_MODEL", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_TRANSLATION_MODEL", raising=False)
    non_existent_env = tmp_path / "non_existent.env"

    g_model, t_model = OrchestratorConfig.resolve_models(env_file=non_existent_env)
    assert g_model == "gemini-4-neon-high"
    assert t_model == "gemini-4-hydrogen-low"


def test_resolve_escalation_seed_and_quota_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    for var in (
        "DICH_TRUYEN_SEED_MODEL",
        "DICH_TRUYEN_SEED_CHAPTERS",
        "DICH_TRUYEN_QUOTA_FLOOR_5H",
        "DICH_TRUYEN_QUOTA_FLOOR_WEEKLY",
        "DICH_TRUYEN_QUOTA_AUTO_WAIT_5H",
    ):
        monkeypatch.delenv(var, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "DICH_TRUYEN_SEED_MODEL=gemini-4-neon-high\n"
        "DICH_TRUYEN_SEED_CHAPTERS=2\n"
        "DICH_TRUYEN_QUOTA_FLOOR_5H=0.15\n"
        "DICH_TRUYEN_QUOTA_FLOOR_WEEKLY=0.05\n"
        "DICH_TRUYEN_QUOTA_AUTO_WAIT_5H=false\n",
        encoding="utf-8",
    )

    assert OrchestratorConfig.resolve_escalation_model(env_file=tmp_path / "none.env") == "gemini-4-neon-medium"
    assert OrchestratorConfig.resolve_escalation_model(env_file=env_file) == "gemini-4-neon-high"
    assert OrchestratorConfig.resolve_escalation_model(explicit_escalation="cli-esc", env_file=env_file) == "cli-esc"

    assert OrchestratorConfig.resolve_seed_chapters(env_file=tmp_path / "none.env") == 3
    assert OrchestratorConfig.resolve_seed_chapters(env_file=env_file) == 2
    assert OrchestratorConfig.resolve_seed_chapters(explicit_seed_chapters=0, env_file=env_file) == 0

    f5h, fwk, wait = OrchestratorConfig.resolve_quota_settings(env_file=env_file)
    assert f5h == 0.15
    assert fwk == 0.05
    assert wait is False


def test_resolve_model_for_phase_tiered_routing():
    g = "gemini-4-neon-high"
    e = "gemini-4-neon-medium"
    t = "gemini-4-hydrogen-low"

    assert resolve_model_for_phase("profile_repair", global_model=g, translation_model=t, escalation_model=e) == g
    assert resolve_model_for_phase("metadata_translation", global_model=g, translation_model=t, escalation_model=e) == e
    assert resolve_model_for_phase("chapter_translation", global_model=g, translation_model=t, escalation_model=e, chapter_id=1, attempt=1, seed_chapters=3) == e
    assert resolve_model_for_phase("chapter_translation", global_model=g, translation_model=t, escalation_model=e, chapter_id=3, attempt=1, seed_chapters=3) == e
    assert resolve_model_for_phase("chapter_translation", global_model=g, translation_model=t, escalation_model=e, chapter_id=4, attempt=1, seed_chapters=3) == t
    assert resolve_model_for_phase("chapter_translation", global_model=g, translation_model=t, escalation_model=e, chapter_id=10, attempt=2, seed_chapters=3) == e
    assert resolve_model_for_phase("chapter_translation", global_model=g, translation_model=t, escalation_model=e, chapter_id=1, attempt=1, seed_chapters=0) == t
```

Also add to `tests/test_orchestrator_models.py`:

```python
def test_package_version_and_quota_validation(tmp_path: Path) -> None:
    import dich_truyen_agent
    from dich_truyen_agent.models import CrawlSettings, TranslationSettings

    assert dich_truyen_agent.__version__ == "2.8.0"
    assert CrawlSettings().user_agent == "dich-truyen-agent/2.8.0"
    assert TranslationSettings().glossary_snapshot_interval == 50

    with pytest.raises(ValueError):
        OrchestratorConfig(workspace_root=tmp_path, quota_floor_5h=1.0)
    with pytest.raises(ValueError):
        OrchestratorConfig(workspace_root=tmp_path, quota_floor_weekly=-0.1)
    with pytest.raises(ValueError):
        OrchestratorConfig(workspace_root=tmp_path, seed_chapters=-1)
```

- [ ] **Step 2: Run tests to verify they fail**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run pytest tests/test_model_resolution.py tests/test_orchestrator_models.py -q
```
Expected: FAIL (`AssertionError` on `__version__ == "2.8.0"`, `resolve_escalation_model` AttributeError, `gemini-3.8-flash-*` mismatch).

- [ ] **Step 3: Implement version 2.8.0 and config/routing updates**

1. In `pyproject.toml`: set `version = "2.8.0"`.
2. In `src/dich_truyen_agent/__init__.py`: set `__version__ = "2.8.0"`.
3. In `src/dich_truyen_agent/models.py`:
```python
from dich_truyen_agent import __version__

class CrawlSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DICH_TRUYEN_CRAWL_",
        extra="forbid",
    )

    max_chapters: int = Field(default=0, ge=0)
    chapter_delay_seconds: float = Field(default=3.0, ge=0)
    max_attempts: int = Field(default=3, gt=0)
    backoff_seconds: float = Field(default=1.0, ge=0)
    timeout_seconds: float = Field(default=30.0, gt=0)
    user_agent: str = f"dich-truyen-agent/{__version__}"


class TranslationSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DICH_TRUYEN_TRANSLATION_",
        extra="ignore",
    )

    batch_size: int = Field(default=5, ge=1)
    glossary_snapshot_interval: int = Field(default=50, ge=0)
```

4. In `src/dich_truyen_agent/orchestrator/models.py`:
   - Add helper `_read_env_value(key: str, env_file: Path | None) -> str | None` reading OS env first, then `.env` file.
   - Extend `OrchestratorConfig` and `RunPolicy` with:
     - `escalation_model: str | None = None`
     - `seed_chapters: int = Field(default=3, ge=0)`
     - `quota_floor_5h: float = Field(default=0.10, ge=0.0, lt=1.0)`
     - `quota_floor_weekly: float = Field(default=0.10, ge=0.0, lt=1.0)`
     - `quota_auto_wait_5h: bool = True`
   - Update `OrchestratorConfig.resolve_models` defaults to `("gemini-4-neon-high", "gemini-4-hydrogen-low")`.
   - Add `resolve_escalation_model`, `resolve_seed_chapters`, and `resolve_quota_settings`:
```python
    @classmethod
    def resolve_escalation_model(
        cls,
        explicit_escalation: str | None = None,
        env_file: Path | None = None,
    ) -> str:
        if explicit_escalation is not None and explicit_escalation.strip():
            return explicit_escalation.strip()
        val = _read_env_value("DICH_TRUYEN_SEED_MODEL", env_file)
        return val if val else "gemini-4-neon-medium"

    @classmethod
    def resolve_seed_chapters(
        cls,
        explicit_seed_chapters: int | None = None,
        env_file: Path | None = None,
    ) -> int:
        if explicit_seed_chapters is not None:
            if explicit_seed_chapters < 0:
                raise ValueError(f"seed_chapters must be >= 0: {explicit_seed_chapters}")
            return explicit_seed_chapters
        val = _read_env_value("DICH_TRUYEN_SEED_CHAPTERS", env_file)
        if val is not None:
            parsed = int(val)
            if parsed < 0:
                raise ValueError(f"DICH_TRUYEN_SEED_CHAPTERS must be >= 0: {parsed}")
            return parsed
        return 3

    @classmethod
    def resolve_quota_settings(
        cls,
        *,
        explicit_floor_5h: float | None = None,
        explicit_floor_weekly: float | None = None,
        explicit_auto_wait_5h: bool | None = None,
        env_file: Path | None = None,
    ) -> tuple[float, float, bool]:
        def _parse_float(key: str, default: float) -> float:
            raw = _read_env_value(key, env_file)
            return float(raw) if raw is not None else default

        f5h = explicit_floor_5h if explicit_floor_5h is not None else _parse_float("DICH_TRUYEN_QUOTA_FLOOR_5H", 0.10)
        fwk = explicit_floor_weekly if explicit_floor_weekly is not None else _parse_float("DICH_TRUYEN_QUOTA_FLOOR_WEEKLY", 0.10)
        if explicit_auto_wait_5h is not None:
            wait = explicit_auto_wait_5h
        else:
            raw_w = _read_env_value("DICH_TRUYEN_QUOTA_AUTO_WAIT_5H", env_file)
            wait = raw_w.strip().lower() not in {"0", "false", "no", "off"} if raw_w is not None else True
        return f5h, fwk, wait
```
   - Extend `RunSummary` with telemetry fields:
```python
    total_usage: dict[str, int] = Field(default_factory=dict)
    cache_hit_ratio: float = 0.0
    quota_snapshots: list[dict[str, Any]] = Field(default_factory=list)
    quota_wait_events: list[dict[str, Any]] = Field(default_factory=list)
```

5. In `src/dich_truyen_agent/orchestrator/runners/base.py`:
```python
def resolve_model_for_phase(
    phase: str,
    *,
    global_model: str | None,
    translation_model: str | None,
    escalation_model: str | None = None,
    chapter_id: int | None = None,
    attempt: int = 1,
    seed_chapters: int = 3,
) -> str | None:
    """Resolve the effective model slug for a given orchestrator phase."""
    if phase == "profile_repair":
        return global_model
    if phase in ("metadata", "metadata_translation"):
        if escalation_model is not None:
            return escalation_model
        return global_model if global_model is not None else translation_model
    if phase in ("translate", "chapter_translation"):
        is_retry = attempt >= 2
        is_seed = chapter_id is not None and seed_chapters > 0 and chapter_id <= seed_chapters
        if (is_retry or is_seed) and escalation_model is not None:
            return escalation_model
        return translation_model if translation_model is not None else global_model
    return global_model
```

6. In `.env.example`: update to Gemini 4 defaults, `DICH_TRUYEN_SEED_MODEL=gemini-4-neon-medium`, `DICH_TRUYEN_SEED_CHAPTERS=3`, `DICH_TRUYEN_QUOTA_FLOOR_5H=0.10`, `DICH_TRUYEN_QUOTA_FLOOR_WEEKLY=0.10`, `DICH_TRUYEN_QUOTA_AUTO_WAIT_5H=true`, `DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL=50`.
   *(Note: Also update `test_resolve_model_for_phase_routing` in `tests/test_model_resolution.py` if it previously asserted `metadata_translation -> global_model` when `escalation_model` is omitted — when `escalation_model=None`, it still returns `global_model`, keeping backward compatibility!)*

- [ ] **Step 4: Run targeted tests and verify green**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run pytest tests/test_model_resolution.py tests/test_orchestrator_models.py tests/test_orchestrator_agy_runner.py -q
```
Expected: All PASS.

- [ ] **Step 5: Commit Task 1**

```powershell
$env:PYTHONUTF8=1
git add pyproject.toml src/dich_truyen_agent/__init__.py src/dich_truyen_agent/models.py src/dich_truyen_agent/orchestrator/models.py src/dich_truyen_agent/orchestrator/runners/base.py .env.example tests/test_model_resolution.py tests/test_orchestrator_models.py
git commit -m "feat(config): bump version to 2.8.0 and add Gemini 4 tiered routing and quota settings"
```

---

## Task 2: Zero-Credit `UltraQuotaGuard` & `AttemptJournal.release()`

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/quota.py`
- Modify: `src/dich_truyen_agent/orchestrator/attempts.py:36-57`
- Create: `tests/test_orchestrator_quota_guard.py`
- Modify: `tests/test_orchestrator_attempts.py:1-42`

- [ ] **Step 1: Write failing tests for `UltraQuotaGuard` and `AttemptJournal.release()`**

Create `tests/test_orchestrator_quota_guard.py`:

```python
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from unittest.mock import patch

from dich_truyen_agent.orchestrator.quota import (
    QuotaSnapshot,
    UltraQuotaGuard,
    is_quota_exhaustion_error,
    parse_usage_payload,
)


def _sample_usage(five_h: float, weekly: float, reset_5h: str | None = None, reset_wk: str | None = None) -> str:
    now = datetime.now(UTC)
    r5 = reset_5h or (now + timedelta(minutes=45)).isoformat().replace("+00:00", "Z")
    rw = reset_wk or (now + timedelta(days=3)).isoformat().replace("+00:00", "Z")
    return json.dumps({
        "status": "SUCCESS",
        "usage": {"total_tokens": 0},
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"id": "gemini-5h", "window": "5h", "remaining_fraction": five_h, "reset_time": r5},
                            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": weekly, "reset_time": rw},
                        ],
                    }
                ]
            },
        },
    })


def test_parse_usage_payload_extracts_gemini_buckets() -> None:
    snap = parse_usage_payload(_sample_usage(0.75, 0.42))
    assert snap.raw_available is True
    assert snap.five_hour is not None
    assert snap.five_hour.remaining_fraction == 0.75
    assert snap.weekly is not None
    assert snap.weekly.remaining_fraction == 0.42


def test_probe_never_passes_disable_slash_commands() -> None:
    captured_argvs: list[list[str]] = []

    def fake_run(argv, **kwargs):
        captured_argvs.append(list(argv))
        class Res:
            returncode = 0
            stdout = _sample_usage(0.8, 0.8)
            stderr = ""
        return Res()

    guard = UltraQuotaGuard(executable="agy", subprocess_runner=fake_run)
    snap = guard.probe()
    assert snap.raw_available is True
    assert captured_argvs[0] == ["agy", "-p", "/usage", "--output-format", "json"]
    assert "--disable-slash-commands" not in captured_argvs[0]


def test_evaluate_quota_decisions() -> None:
    guard = UltraQuotaGuard(floor_5h=0.10, floor_weekly=0.10, auto_wait_5h=True)

    assert guard.evaluate(parse_usage_payload(_sample_usage(0.50, 0.50))).action == "proceed"
    wk_stop = guard.evaluate(parse_usage_payload(_sample_usage(0.90, 0.10)))
    assert wk_stop.action == "pause_weekly"
    assert wk_stop.error_code == "quota_weekly_floor"

    wait_5h = guard.evaluate(parse_usage_payload(_sample_usage(0.10, 0.50)))
    assert wait_5h.action == "wait_5h"
    assert wait_5h.wait_seconds >= 30

    guard_no_wait = UltraQuotaGuard(floor_5h=0.10, floor_weekly=0.10, auto_wait_5h=False)
    stop_5h = guard_no_wait.evaluate(parse_usage_payload(_sample_usage(0.08, 0.50)))
    assert stop_5h.action == "pause_5h"
    assert stop_5h.error_code == "quota_5h_floor"


def test_graceful_degradation_when_buckets_absent() -> None:
    snap = parse_usage_payload('{"status":"SUCCESS","response":"ok"}')
    assert snap.raw_available is False
    decision = UltraQuotaGuard().evaluate(snap)
    assert decision.action == "proceed"


def test_is_quota_exhaustion_error() -> None:
    assert is_quota_exhaustion_error("HTTP 429 RESOURCE_EXHAUSTED: quota exceeded") is True
    assert is_quota_exhaustion_error("Normal syntax validation error") is False
```

Add to `tests/test_orchestrator_attempts.py`:

```python
def test_attempt_release_restores_budget(tmp_path: Path) -> None:
    journal = AttemptJournal(tmp_path / "attempts.json")
    assert journal.reserve("run-q", "chapter_3", limit=3) == 1
    assert journal.reserve("run-q", "chapter_3", limit=3) == 2
    journal.release("run-q", "chapter_3")
    assert journal.get_attempts("run-q", "chapter_3") == 1
    # Releasing at 0 stays at 0 safely
    journal.release("run-q", "chapter_99")
    assert journal.get_attempts("run-q", "chapter_99") == 0
```

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run pytest tests/test_orchestrator_quota_guard.py tests/test_orchestrator_attempts.py -q
```
Expected: FAIL (`ModuleNotFoundError: No module named 'dich_truyen_agent.orchestrator.quota'`).

- [ ] **Step 3: Implement `quota.py` and `AttemptJournal.release()`**

Create `src/dich_truyen_agent/orchestrator/quota.py`:

```python
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import json
import re
import subprocess
import threading
import time
from typing import Any, Literal

from pydantic import BaseModel, Field

_QUOTA_ERR_RE = re.compile(
    r"(quota|rate\s*limit|resource_exhausted|429|credit|usage\s*limit)",
    re.IGNORECASE,
)


class QuotaBucketStatus(BaseModel):
    bucket_id: str
    window: str
    remaining_fraction: float = Field(ge=0.0, le=1.0)
    reset_time: datetime | None = None


class QuotaSnapshot(BaseModel):
    captured_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    five_hour: QuotaBucketStatus | None = None
    weekly: QuotaBucketStatus | None = None
    raw_available: bool = False


class QuotaDecision(BaseModel):
    action: Literal["proceed", "wait_5h", "pause_5h", "pause_weekly"]
    reason: str
    error_code: str | None = None
    reset_time: datetime | None = None
    wait_seconds: int = 0
    snapshot: QuotaSnapshot | None = None


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def parse_usage_payload(raw_stdout: str) -> QuotaSnapshot:
    now = datetime.now(UTC)
    text = (raw_stdout or "").strip()
    if not text:
        return QuotaSnapshot(captured_at=now, raw_available=False)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        return QuotaSnapshot(captured_at=now, raw_available=False)
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return QuotaSnapshot(captured_at=now, raw_available=False)

    groups = ((data.get("command") or {}).get("data") or {}).get("groups") or []
    gemini_group = next((g for g in groups if g.get("name") == "Gemini Models"), None)
    if not gemini_group:
        return QuotaSnapshot(captured_at=now, raw_available=False)

    five_h = None
    weekly = None
    for b in gemini_group.get("buckets") or []:
        bid = str(b.get("id", ""))
        frac = float(b.get("remaining_fraction", 1.0))
        frac = max(0.0, min(1.0, frac))
        status = QuotaBucketStatus(
            bucket_id=bid,
            window=str(b.get("window", "")),
            remaining_fraction=frac,
            reset_time=_parse_iso_dt(b.get("reset_time")),
        )
        if bid == "gemini-5h" or status.window == "5h":
            five_h = status
        elif bid == "gemini-weekly" or status.window == "weekly":
            weekly = status

    return QuotaSnapshot(
        captured_at=now,
        five_hour=five_h,
        weekly=weekly,
        raw_available=bool(five_h or weekly),
    )


def is_quota_exhaustion_error(detail: str | None) -> bool:
    if not detail:
        return False
    return bool(_QUOTA_ERR_RE.search(detail))


def interruptible_wait(
    wait_seconds: int,
    *,
    cancel_event: threading.Event | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    tick_seconds: float = 2.0,
) -> bool:
    """Sleep in short interruptible ticks. Returns True if completed, False if cancelled."""
    remaining = float(max(0, wait_seconds))
    while remaining > 0:
        if cancel_event and cancel_event.is_set():
            return False
        step = min(tick_seconds, remaining)
        try:
            sleep_fn(step)
        except KeyboardInterrupt:
            return False
        remaining -= step
    return True


class UltraQuotaGuard:
    """Zero-token Ultra quota inspector and floor policy evaluator."""

    def __init__(
        self,
        *,
        executable: str = "agy",
        floor_5h: float = 0.10,
        floor_weekly: float = 0.10,
        auto_wait_5h: bool = True,
        subprocess_runner: Callable[..., Any] | None = None,
    ) -> None:
        self.executable = executable
        self.floor_5h = floor_5h
        self.floor_weekly = floor_weekly
        self.auto_wait_5h = auto_wait_5h
        self._subprocess_runner = subprocess_runner or subprocess.run

    def probe(self, timeout_seconds: int = 15) -> QuotaSnapshot:
        """Execute `agy -p "/usage" --output-format json` without --disable-slash-commands."""
        argv = [self.executable, "-p", "/usage", "--output-format", "json"]
        try:
            res = self._subprocess_runner(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                check=False,
            )
            return parse_usage_payload(getattr(res, "stdout", "") or "")
        except Exception:
            return QuotaSnapshot(raw_available=False)

    def evaluate(self, snapshot: QuotaSnapshot, *, now: datetime | None = None) -> QuotaDecision:
        if not snapshot.raw_available:
            return QuotaDecision(
                action="proceed",
                reason="quota buckets unavailable; proceeding with useG1Credits=false protection",
                snapshot=snapshot,
            )

        ref_now = now or datetime.now(UTC)
        if snapshot.weekly and snapshot.weekly.remaining_fraction <= self.floor_weekly:
            reset_iso = snapshot.weekly.reset_time.isoformat() if snapshot.weekly.reset_time else "unknown"
            return QuotaDecision(
                action="pause_weekly",
                error_code="quota_weekly_floor",
                reason=(
                    f"Ultra weekly quota at {snapshot.weekly.remaining_fraction:.1%} "
                    f"(<= floor {self.floor_weekly:.0%}); resets at {reset_iso}"
                ),
                reset_time=snapshot.weekly.reset_time,
                snapshot=snapshot,
            )

        if snapshot.five_hour and snapshot.five_hour.remaining_fraction <= self.floor_5h:
            rt = snapshot.five_hour.reset_time
            if not self.auto_wait_5h:
                reset_iso = rt.isoformat() if rt else "unknown"
                return QuotaDecision(
                    action="pause_5h",
                    error_code="quota_5h_floor",
                    reason=(
                        f"Ultra 5h quota at {snapshot.five_hour.remaining_fraction:.1%} "
                        f"(<= floor {self.floor_5h:.0%}); auto-wait disabled (resets at {reset_iso})"
                    ),
                    reset_time=rt,
                    snapshot=snapshot,
                )
            raw_delta = int((rt - ref_now).total_seconds()) + 30 if rt else 300
            wait_s = max(30, min(18_600, raw_delta))
            return QuotaDecision(
                action="wait_5h",
                error_code="quota_5h_floor",
                reason=(
                    f"Ultra 5h quota at {snapshot.five_hour.remaining_fraction:.1%} "
                    f"(<= floor {self.floor_5h:.0%}); waiting {wait_s}s for reset"
                ),
                reset_time=rt,
                wait_seconds=wait_s,
                snapshot=snapshot,
            )

        return QuotaDecision(action="proceed", reason="Ultra quota within safe headroom", snapshot=snapshot)
```

In `src/dich_truyen_agent/orchestrator/attempts.py`, add `release`:

```python
    def release(self, run_id: str, item_id: int | str) -> None:
        """Release the most recently reserved attempt when an infrastructure/quota fault occurs."""
        records = self._load()
        run_records = records.get(run_id)
        if not run_records:
            return
        key = str(item_id)
        current = run_records.get(key, 0)
        if current <= 1:
            run_records.pop(key, None)
        else:
            run_records[key] = current - 1
        self._save(records)
```

- [ ] **Step 4: Run tests to verify green**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run pytest tests/test_orchestrator_quota_guard.py tests/test_orchestrator_attempts.py -q
```
Expected: All PASS.

- [ ] **Step 5: Commit Task 2**

```powershell
$env:PYTHONUTF8=1
git add src/dich_truyen_agent/orchestrator/quota.py src/dich_truyen_agent/orchestrator/attempts.py tests/test_orchestrator_quota_guard.py tests/test_orchestrator_attempts.py
git commit -m "feat(quota): add UltraQuotaGuard zero-token probe and AttemptJournal.release"
```

---

## Task 3: Ephemeral `--settings`, `AgyStreamSession` (`stream-json`) & `AgyRunner` Upgrade

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/runners/agy_stream.py`
- Modify: `src/dich_truyen_agent/orchestrator/runners/agy.py:16-211`
- Modify: `src/dich_truyen_agent/orchestrator/runners/__init__.py:1-18`
- Create: `tests/test_orchestrator_agy_stream.py`
- Modify: `tests/test_orchestrator_agy_runner.py:28-161`

- [ ] **Step 1: Write failing tests for ephemeral `--settings` and `AgyStreamSession`**

Create `tests/test_orchestrator_agy_stream.py`:

```python
from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import MagicMock

from dich_truyen_agent.orchestrator.runners.agy import AgyRunner, build_phase_settings_json
from dich_truyen_agent.orchestrator.runners.agy_stream import AgyStreamSession


def test_build_phase_settings_json_locks_credits_and_commands(tmp_path: Path) -> None:
    proj = tmp_path
    ws = proj / "books" / "my-novel"
    ws.mkdir(parents=True)

    raw_json = build_phase_settings_json(
        phase="chapter_translation",
        project_root=proj,
        workspace=ws,
        run_id="run-123",
    )
    cfg = json.loads(raw_json)
    assert cfg["useG1Credits"] is False
    assert cfg["agentMode"] == "accept-edits"
    assert cfg["allowNonWorkspaceAccess"] is False
    assert "command(*)" in cfg["permissions"]["deny"]
    assert "read_url(*)" in cfg["permissions"]["deny"]
    assert "write_file(books/my-novel/reports/runs/run-123/staging/)" in cfg["permissions"]["allow"]
    assert "write_file(books/my-novel/translations/)" in cfg["permissions"]["deny"]

    repair_cfg = json.loads(
        build_phase_settings_json(
            phase="profile_repair",
            project_root=proj,
            workspace=ws,
            run_id="run-123",
        )
    )
    assert "read_url(*)" in repair_cfg["permissions"]["allow"]
    assert "command(*)" in repair_cfg["permissions"]["deny"]


def test_stream_session_computes_delta_usage_across_turns(tmp_path: Path) -> None:
    turn_1_lines = [
        json.dumps({"event": "init", "conversation_id": "conv-1", "init": {"cwd": str(tmp_path)}}) + "\n",
        json.dumps({"event": "step_update", "step_update": {"step_index": 0, "state": "DONE", "step_type": "user_input"}}) + "\n",
        json.dumps({"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", "step_type": "tool", "tool_name": "view_file"}}) + "\n",
        json.dumps({"event": "result", "result": {"conversation_id": "conv-1", "status": "SUCCESS", "response": "{\"status\":\"success\"}", "duration_seconds": 12.5, "num_turns": 1, "usage": {"input_tokens": 5000, "output_tokens": 3000, "thinking_tokens": 800, "cache_read_tokens": 0, "total_tokens": 8000}}}) + "\n",
        json.dumps({"event": "step_update", "step_update": {"step_index": 2, "state": "DONE", "step_type": "user_input"}}) + "\n",
        json.dumps({"event": "result", "result": {"conversation_id": "conv-1", "status": "SUCCESS", "response": "{\"status\":\"success\"}", "duration_seconds": 22.0, "num_turns": 2, "usage": {"input_tokens": 7500, "output_tokens": 6200, "thinking_tokens": 1500, "cache_read_tokens": 4500, "total_tokens": 13700}}}) + "\n",
    ]

    fake_proc = MagicMock()
    fake_proc.stdin = io.StringIO()
    fake_proc.stdout = io.StringIO("".join(turn_1_lines))
    fake_proc.stderr = io.BytesIO(b"")
    fake_proc.poll.return_value = None
    fake_proc.wait.return_value = 0

    session = AgyStreamSession(
        argv=["agy", "--input-format", "stream-json", "--output-format", "stream-json"],
        cwd=tmp_path,
        log_dir=tmp_path / "logs",
        model="gemini-4-hydrogen-low",
        proc_factory=lambda *a, **kw: fake_proc,
    )
    res1 = session.send_turn("Translate ch 1", timeout_seconds=60)
    assert res1.exit_code == 0
    assert res1.data["usage"]["input_tokens"] == 5000
    assert res1.data["delta_duration_seconds"] == 12.5
    assert res1.data["step_count"] == 2

    res2 = session.send_turn("Translate ch 2", timeout_seconds=60)
    assert res2.exit_code == 0
    assert res2.data["usage"]["input_tokens"] == 2500
    assert res2.data["usage"]["output_tokens"] == 3200
    assert res2.data["usage"]["thinking_tokens"] == 700
    assert res2.data["usage"]["cache_read_tokens"] == 4500
    assert res2.data["delta_duration_seconds"] == 9.5
    session.close()


def test_agy_runner_builds_hardened_command(tmp_path: Path) -> None:
    runner = AgyRunner(executable="agy", available_models=["gemini-4-hydrogen-low"])
    cmd = runner.build_command(
        "ag_translator",
        "Translate chapter 1",
        "gemini-4-hydrogen-low",
        1800,
        settings_json='{"useG1Credits":false}',
    )
    assert "--mode" in cmd and cmd[cmd.index("--mode") + 1] == "accept-edits"
    assert "--disable-slash-commands" in cmd
    assert "--settings" in cmd and cmd[cmd.index("--settings") + 1] == '{"useG1Credits":false}'
    assert "--dangerously-skip-permissions" not in cmd
```

Update `tests/test_orchestrator_agy_runner.py` to also assert `--mode accept-edits`, `--disable-slash-commands`, and `--settings` are present when `AgyRunner.run_phase` runs.

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run pytest tests/test_orchestrator_agy_stream.py tests/test_orchestrator_agy_runner.py -q
```
Expected: FAIL (`ImportError: cannot import name 'build_phase_settings_json'` / missing `agy_stream`).

- [ ] **Step 3: Implement `agy_stream.py` and update `agy.py`**

Create `src/dich_truyen_agent/orchestrator/runners/agy_stream.py`:

```python
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import threading
from typing import Any

from dich_truyen_agent.orchestrator.process import WindowsJobObject, scrub_sensitive_text
from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult


class AgyStreamSession:
    """Manages a warm `agy --input-format stream-json --output-format stream-json` worker process."""

    def __init__(
        self,
        *,
        argv: list[str],
        cwd: Path,
        log_dir: Path,
        model: str | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        proc_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.argv = argv
        self.cwd = Path(cwd).resolve()
        self.log_dir = Path(log_dir).resolve()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.model = model
        self.on_event = on_event

        ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        self.stdout_path = self.log_dir / f"stream_{ts}_stdout.ndjson"
        self.stderr_path = self.log_dir / f"stream_{ts}_stderr.log"

        proc_env = os.environ.copy()
        proc_env["PYTHONUTF8"] = "1"

        self._job_object = WindowsJobObject() if (os.name == "nt" and proc_factory is None) else None
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "cwd": str(self.cwd),
            "env": proc_env,
            "shell": False,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True

        factory = proc_factory or subprocess.Popen
        self._proc = factory(argv, **popen_kwargs)
        if self._job_object and hasattr(self._proc, "_handle"):
            self._job_object.assign_process(int(self._proc._handle))

        self._line_queue: queue.Queue[str | None] = queue.Queue()
        self._stderr_tail = bytearray()
        self._cum_usage: dict[str, int] = {}
        self._cum_duration: float = 0.0
        self._closed = False
        self.conversation_id: str | None = None

        self._stdout_thread = threading.Thread(target=self._pump_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._pump_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _pump_stdout(self) -> None:
        with self.stdout_path.open("a", encoding="utf-8") as log_f:
            for line in self._proc.stdout:
                log_f.write(line)
                log_f.flush()
                self._line_queue.put(line)
        self._line_queue.put(None)

    def _pump_stderr(self) -> None:
        stream = self._proc.stderr
        if stream is None:
            return
        with self.stderr_path.open("ab") as err_f:
            while True:
                chunk = stream.read(4096) if hasattr(stream, "read") else b""
                if not chunk:
                    break
                if isinstance(chunk, str):
                    chunk_b = chunk.encode("utf-8", errors="replace")
                else:
                    chunk_b = chunk
                err_f.write(chunk_b)
                err_f.flush()
                self._stderr_tail.extend(chunk_b)
                if len(self._stderr_tail) > 4096:
                    del self._stderr_tail[: len(self._stderr_tail) - 4096]

    def send_turn(self, prompt: str, *, timeout_seconds: int = 1800) -> HarnessRunResult:
        if self._closed:
            raise RuntimeError("AgyStreamSession is already closed")

        started_at = datetime.now(UTC)
        payload = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False)
        try:
            self._proc.stdin.write(payload + "\n")
            self._proc.stdin.flush()
        except Exception as exc:
            self.terminate()
            return HarnessRunResult(
                exit_code=1,
                started_at=started_at,
                ended_at=datetime.now(UTC),
                stdout_path=self.stdout_path,
                stderr_path=self.stderr_path,
                failure_detail=f"failed writing turn to stream stdin: {exc}",
                argv=self.argv,
            )

        step_count = 0
        deadline = started_at.timestamp() + timeout_seconds
        while True:
            remaining = deadline - datetime.now(UTC).timestamp()
            if remaining <= 0:
                self.terminate()
                return HarnessRunResult(
                    exit_code=1,
                    timed_out=True,
                    started_at=started_at,
                    ended_at=datetime.now(UTC),
                    stdout_path=self.stdout_path,
                    stderr_path=self.stderr_path,
                    failure_detail=f"stream turn timed out after {timeout_seconds}s",
                    argv=self.argv,
                )

            try:
                raw_line = self._line_queue.get(timeout=min(1.0, remaining))
            except queue.Empty:
                continue

            if raw_line is None:
                err_tail = scrub_sensitive_text(bytes(self._stderr_tail).decode("utf-8", errors="replace").strip())
                self.close()
                return HarnessRunResult(
                    exit_code=self._proc.poll() or 1,
                    started_at=started_at,
                    ended_at=datetime.now(UTC),
                    stdout_path=self.stdout_path,
                    stderr_path=self.stderr_path,
                    failure_detail=err_tail or "stream stdout closed before result event",
                    argv=self.argv,
                )

            line_str = raw_line.strip()
            if not line_str:
                continue
            try:
                evt = json.loads(line_str)
            except json.JSONDecodeError:
                continue

            etype = evt.get("event")
            if etype == "init":
                self.conversation_id = evt.get("conversation_id")
            elif etype == "step_update":
                su = evt.get("step_update") or {}
                if su.get("state") == "DONE":
                    step_count += 1
                if self.on_event:
                    try:
                        self.on_event(evt)
                    except Exception:
                        pass
            elif etype == "result":
                res = evt.get("result") or {}
                ended_at = datetime.now(UTC)
                self.conversation_id = res.get("conversation_id") or self.conversation_id
                status = str(res.get("status", "ERROR"))
                cum_usage = res.get("usage") or {}
                delta_usage: dict[str, int] = {}
                for k in ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens"):
                    curr_v = int(cum_usage.get(k, 0) or 0)
                    prev_v = int(self._cum_usage.get(k, 0) or 0)
                    delta_usage[k] = max(0, curr_v - prev_v)
                    self._cum_usage[k] = curr_v

                cum_dur = float(res.get("duration_seconds", 0.0) or 0.0)
                delta_dur = round(max(0.0, cum_dur - self._cum_duration), 3)
                self._cum_duration = cum_dur

                err_msg = res.get("error")
                exit_code = 0 if status == "SUCCESS" else 1
                return HarnessRunResult(
                    exit_code=exit_code,
                    started_at=started_at,
                    ended_at=ended_at,
                    stdout_path=self.stdout_path,
                    stderr_path=self.stderr_path,
                    failure_detail=scrub_sensitive_text(str(err_msg)) if err_msg else None,
                    argv=self.argv,
                    data={
                        "conversation_id": self.conversation_id,
                        "status": status,
                        "usage": delta_usage,
                        "cumulative_usage": dict(cum_usage),
                        "delta_duration_seconds": delta_dur,
                        "step_count": step_count,
                        "model": self.model,
                        "error": err_msg,
                    },
                )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
        except Exception:
            pass
        try:
            self._proc.wait(timeout=5.0)
        except Exception:
            self.terminate()
        if self._job_object:
            self._job_object.close()
            self._job_object = None

    def terminate(self) -> None:
        self._closed = True
        if self._job_object:
            self._job_object.terminate(1)
            self._job_object.close()
            self._job_object = None
        else:
            try:
                if os.name != "nt" and hasattr(self._proc, "pid"):
                    os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
                else:
                    self._proc.kill()
            except Exception:
                pass
        try:
            self._proc.wait(timeout=2.0)
        except Exception:
            pass
```

Update `src/dich_truyen_agent/orchestrator/runners/agy.py`:
- Implement `build_phase_settings_json(phase: str, project_root: Path, workspace: Path, run_id: str | None = None) -> str` returning compact JSON with `"useG1Credits": False`, `"agentMode": "accept-edits"`, `"toolPermission": "request-review"`, `"allowNonWorkspaceAccess": False`, and the exact `permissions` `allow`/`deny` rules from Spec Section 4.3 using POSIX relative paths from `project_root`.
- Update `AgyRunner.build_command(...)` to include `--mode accept-edits`, `--disable-slash-commands`, and `--settings <settings_json>` when provided (defaulting `settings_json` inside `run_phase` via `build_phase_settings_json`).
- Add `AgyRunner.open_translation_session(self, *, workspace: Path, model: str | None, run_id: str | None = None, on_event=None) -> AgyStreamSession` launching `agy --model <model> --mode accept-edits --disable-slash-commands --settings <json> --input-format stream-json --output-format stream-json` with `cwd = find_project_root(workspace)` (falling back to `workspace`).
- Export `AgyStreamSession` in `src/dich_truyen_agent/orchestrator/runners/__init__.py`.

- [ ] **Step 4: Run tests to verify green**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run pytest tests/test_orchestrator_agy_stream.py tests/test_orchestrator_agy_runner.py -q
```
Expected: All PASS.

- [ ] **Step 5: Commit Task 3**

```powershell
$env:PYTHONUTF8=1
git add src/dich_truyen_agent/orchestrator/runners/agy_stream.py src/dich_truyen_agent/orchestrator/runners/agy.py src/dich_truyen_agent/orchestrator/runners/__init__.py tests/test_orchestrator_agy_stream.py tests/test_orchestrator_agy_runner.py
git commit -m "feat(runner): add AgyStreamSession warm micro-batch and ephemeral --settings lock"
```

---

## Task 4: Lean Context (`prev_tail_path`), CJK Normalization, Shift-Left Verification, Case-Insensitive Glossary & Periodic Snapshots

**Files:**
- Create: `src/dich_truyen_agent/text_norm.py`
- Modify: `src/dich_truyen_agent/workspace.py:263-641,957-1068`
- Modify: `src/dich_truyen_agent/glossary.py:142-395`
- Modify: `src/dich_truyen_agent/qa.py:277-313`
- Test: `tests/test_translation.py`, `tests/test_glossary.py`, `tests/test_qa.py`

- [ ] **Step 1: Write failing tests for all domain improvements**

Add tests in `tests/test_translation.py`:
- `test_prepare_context_writes_bounded_prev_tail_for_chapter_two`: Write a 5,000-char chapter 1 translation, prepare context for chapter 2, assert `payload["prev_tail_path"]` exists, ends with `chuong-0002-prev-tail.txt`, starts with line 1 heading `# Chương 1...`, and its trailing body portion is `<= 1800` characters on clean line boundaries.
- `test_verify_staged_chapter_rejects_chinese_ideograph_and_abnormal_cjk_ratio`: With `run_id="r1"`, `attempt=1`, raw text having 300 CJK chars, verify that staged text containing `'仙'` fails with `"Chinese ideograph"`, and staged text < 1.5x fails with `"length ratio"`.
- `test_promote_normalizes_cjk_punctuation_and_respects_snapshot_interval`: Staged text containing `「Xin chào，sư huynh！」『Thật sao？』` promotes cleanly into `“Xin chào, sư huynh!”‘Thật sao?’` with matching SHA-256 in `state.yaml`; promoting chapter 2 with `snapshot_interval=50` does NOT write `checkpoints/glossary-snapshots/chapter-0002.yaml`; staging artifacts (`chuong-0002-glossary-context.yaml`, `chuong-0002-prev-tail.txt`, `attempt-*`) are cleaned up after promotion.

Add test in `tests/test_glossary.py`:
- `test_case_insensitive_glossary_proposal_does_not_conflict`: Existing `"听幽祖师" -> "Thính U Tổ sư"`; proposing `"Thính U tổ sư"` produces `0` conflicts in `find_proposal_conflicts()` and `promote_chapter_translation()` succeeds preserving `"Thính U Tổ sư"`.

Add test in `tests/test_qa.py`:
- `test_qa_accepts_natural_vietnamese_cjk_expansion_ratio`: Raw Chinese text of 200 CJK chars + Vietnamese translation of 780 chars (`3.9x`) yields `0` `LENGTH` warnings and `passed == True`.

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run pytest tests/test_translation.py tests/test_glossary.py tests/test_qa.py -q
```
Expected: FAIL on missing `text_norm`, missing `prev_tail_path`, CJK length warning at `3.9x`, and false glossary conflict.

- [ ] **Step 3: Implement `text_norm.py`, `workspace.py`, `glossary.py`, and `qa.py`**

1. Create `src/dich_truyen_agent/text_norm.py`:

```python
from __future__ import annotations

import re

CJK_IDEOGRAPH_RE = re.compile(r"[\u4e00-\u9fff]")

_PUNCT_MAP = str.maketrans({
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
    "（": "(",
    "）": ")",
})

_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+([,.;:!?])")


def normalize_cjk_punctuation(text: str) -> str:
    """Normalize fullwidth CJK punctuation into standard Vietnamese publishing punctuation."""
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
        converted = re.sub(r"([,.;:!?])([^\s\n\r\"”’)\]}.,!?])", r"\1 \2", converted)
        out.append(converted)
    return "".join(out)
```

2. Update `src/dich_truyen_agent/workspace.py`:
   - Add helper `_write_prev_tail_excerpt(paths, chapter_id: int, prev_path: Path, max_chars: int = 1800) -> Path`:
```python
def _write_prev_tail_excerpt(
    paths: WorkspacePaths, chapter_id: int, prev_path: Path, max_chars: int = 1800
) -> Path:
    raw = prev_path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    heading = lines[0] if lines else ""
    body_lines = lines[2:] if len(lines) > 2 else lines[1:]
    selected: list[str] = []
    total = 0
    for line in reversed(body_lines):
        if selected and total + len(line) + 1 > max_chars:
            break
        selected.append(line)
        total += len(line) + 1
        if total >= max_chars:
            break
    selected.reverse()
    excerpt_parts = [heading, ""] if heading else []
    excerpt_parts.extend(selected)
    tail_path = paths.staging / f"chuong-{chapter_id:04d}-prev-tail.txt"
    atomic_write_text(tail_path, "\n".join(excerpt_parts).rstrip() + "\n")
    return tail_path
```
   - In `prepare_translation_context()` & `next_translation_work_item()`: write `prev_tail_path` when `chapter_id > 1` (else `None`) and include `"prev_tail_path"` in the payload alongside `"prev_translation_path"` and `"glossary_path"`.
   - In `verify_staged_chapter()`: accept `# Chương {chapter_id}` / `# Chuong {chapter_id}`; scan `CJK_IDEOGRAPH_RE.search(text)` and return `OperationStatus.ERROR` with line number and snippet if matched; when `run_id is not None`, check `raw_path` CJK count `>= 200` -> enforce `1.5 <= len(text.strip()) / len(raw_text.strip()) <= 6.0`.
   - In `promote_chapter_translation(..., snapshot_interval: int = 50)`:
     - Run `text = normalize_cjk_punctuation(text)` right after `verify_staged_chapter` and before computing `dest_after_sha`.
     - Only append the `checkpoints/glossary-snapshots/chapter-{chapter_id:04d}.yaml` target when `proposals` AND `snapshot_interval > 0` AND (`chapter_id == 1` or `chapter_id % snapshot_interval == 0`).
     - After step 7 cleanup, also remove `paths.staging / f"chuong-{chapter_id:04d}-glossary-context.yaml"`, `paths.staging / f"chuong-{chapter_id:04d}-prev-tail.txt"`, and any sibling `chuong-{chapter_id:04d}-attempt-*` in `staged_txt.parent` when `run_id is not None`.

3. Update `src/dich_truyen_agent/glossary.py`:
   - Add `normalize_glossary_translation(value: str) -> str`: `return " ".join(value.split()).casefold()`.
   - Replace `existing_term.translation == proposed_term.translation` in `find_proposal_conflicts`, `prepare_glossary_merge`, and `merge_glossary_proposals` with `normalize_glossary_translation(existing_term.translation) == normalize_glossary_translation(proposed_term.translation)`.

4. Update `src/dich_truyen_agent/qa.py`:
   - In section H (`Abnormal character length checks`):
```python
cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", raw_text))
if cjk_chars >= 100:
    is_abnormal = ratio < 1.8 or ratio > 5.5
elif cjk_chars == 0:
    is_abnormal = ratio < 0.6 or ratio > 5.5
else:
    is_abnormal = False
if is_abnormal:
    findings.append(...)
```

- [ ] **Step 4: Run targeted tests and verify green**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run pytest tests/test_translation.py tests/test_glossary.py tests/test_qa.py tests/test_workspace.py -q
```
Expected: All PASS.

- [ ] **Step 5: Commit Task 4**

```powershell
$env:PYTHONUTF8=1
git add src/dich_truyen_agent/text_norm.py src/dich_truyen_agent/workspace.py src/dich_truyen_agent/glossary.py src/dich_truyen_agent/qa.py tests/test_translation.py tests/test_glossary.py tests/test_qa.py
git commit -m "feat(domain): add lean prev_tail, CJK normalization, shift-left verify, and case-insensitive glossary"
```

---

## Task 5: LangGraph 1.2 `durability="sync"`, Outer-Loop 5h Quota Sleep, Embedded Persona Prompts, Telemetry & CLI Flags

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/state.py:9-52`
- Modify: `src/dich_truyen_agent/orchestrator/tracer.py:34-111`
- Modify: `src/dich_truyen_agent/orchestrator/graph.py:245-275,520-829,1037-1356`
- Modify: `src/dich_truyen_agent/orchestrator/orchestrator.py:240-750`
- Modify: `src/dich_truyen_agent/cli.py:180-226,596-635,712-1040`
- Test: `tests/test_orchestrator_quota_guard.py`, `tests/test_orchestrator_translation_graph.py`, `tests/test_orchestrator_metadata_node.py`, `tests/test_orchestrator_cli.py`, `tests/test_orchestrator_tracer.py`

- [ ] **Step 1: Write failing tests for LangGraph 1.2 `next == ()` resume, outer-loop 5h wait, embedded prompts, delta telemetry, and CLI fixes**

Add tests covering:
1. `tests/test_orchestrator_quota_guard.py`:
   - `test_orchestrator_pauses_cleanly_on_weekly_floor_and_resumes_without_decision`: Mock `UltraQuotaGuard` returning `weekly=0.09` -> `start()` returns `status="paused"`, `exit_code=2`, `WorkspaceLock` is released; subsequent `resume(ws)` (with `decision=None`, `next == ()`) resets state to `running` via LangGraph `1.2.12` partial dict invoke and completes translation!
   - `test_orchestrator_waits_for_5h_reset_outside_sqlite_and_resumes`: Mock `UltraQuotaGuard` returning `five_hour=0.05` on first probe, then `0.95` on second probe; verify `conn.close()` & `WorkspaceLock.release()` occurred before `sleep_fn`, and `resume()` finished the book.
2. `tests/test_orchestrator_metadata_node.py`: Assert `metadata_node` prompt embeds instructions from `.harness/source/agents/metadata-translator.md` and resolves `escalation_model`.
3. `tests/test_orchestrator_translation_graph.py`: Assert `translate_node` prompt includes `prev_tail_path` (when `chapter_id > 1`) and `glossary_context_path`, **excludes** `glossary_path:`, injects `[PREVIOUS ATTEMPT FAILED — FIX THIS ISSUE]` on retry, and uses `AgyStreamSession` when runner provides `open_translation_session()`.
4. `tests/test_orchestrator_tracer.py`: Verify `record_invocation` aggregates `total_usage` and `cache_hit_ratio`, plus `record_quota_snapshot` / `record_quota_wait`.
5. `tests/test_orchestrator_cli.py`: Verify `_print_paused_approval_summary` prints `QAReport` summary & warnings cleanly without `ModuleNotFoundError`, and new CLI flags (`--agy-escalation-model`, `--seed-chapters`, `--quota-floor-5h`, `--quota-floor-weekly`, `--no-quota-wait`) parse and are rejected on `--resume`.

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run pytest tests/test_orchestrator_quota_guard.py tests/test_orchestrator_translation_graph.py tests/test_orchestrator_metadata_node.py tests/test_orchestrator_cli.py tests/test_orchestrator_tracer.py -q
```
Expected: FAIL.

- [ ] **Step 3: Implement `state.py`, `tracer.py`, `graph.py`, `orchestrator.py`, and `cli.py`**

1. `src/dich_truyen_agent/orchestrator/state.py`: add `"quota_reset_at": str | None` to `BookOrchestratorState` and initialize `quota_reset_at=None` in `create_initial_state`.
2. `src/dich_truyen_agent/orchestrator/tracer.py`:
   - In `record_invocation`: accumulate `input_tokens`, `output_tokens`, `thinking_tokens`, `cache_read_tokens`, `total_tokens` into `self.summary.total_usage` and compute `self.summary.cache_hit_ratio = round(cr / max(1, inp + cr), 4)`.
   - Add `record_quota_snapshot(snapshot_dict)` and `record_quota_wait(wait_dict)`.
3. `src/dich_truyen_agent/orchestrator/graph.py`:
   - Accept optional `quota_guard: UltraQuotaGuard | None = None` in `build_orchestrator_graph` / `GraphRunner`.
   - Embed `.harness/source/agents/translator.md` on Turn 1 of `AgyStreamSession` (or each fallback `run_phase`), `.harness/source/agents/metadata-translator.md` in `metadata_node`, and `CrawlProfile` YAML schema template in `profile_repair_node`.
   - In `translate_node`:
     - Run `quota_guard.evaluate(quota_guard.probe())` before each batch; if `pause_weekly` or `pause_5h`, return `{"status": "paused", "error_code": decision.error_code, "error_message": decision.reason, "quota_reset_at": ...}`; if `wait_5h`, return `{"status": "quota_wait_5h", "error_code": "quota_5h_floor", "error_message": decision.reason, "quota_reset_at": ...}`.
     - Resolve model via `resolve_model_for_phase("chapter_translation", ..., escalation_model=config.escalation_model, chapter_id=chapter_id, attempt=attempt, seed_chapters=config.seed_chapters)`.
     - Use `AgyStreamSession` when `hasattr(runner, "open_translation_session")` for Attempt 1 micro-batches, closing and reopening when model changes, batch completes, or an error/timeout/quota fault occurs. On quota fault mid-batch (`is_quota_exhaustion_error`), close session, call `active_journal.release(...)`, probe `/usage`, and return `paused` or `quota_wait_5h`.
     - Pass `prev_tail_path` (never `glossary_path:`) in prompt; inject `last_err` feedback on `attempt >= 2`; pass `snapshot_interval` from `TranslationSettings(_env_file=PROJECT_ROOT / ".env").glossary_snapshot_interval` to `promote_chapter_translation`.
     - Add conditional routing to `END` when `status in ("paused", "quota_wait_5h")`.
   - In `GraphRunner.run()`:
     - Pass `thread_config = {"configurable": {"thread_id": self.config.run_id}, "recursion_limit": max(2000, total_chapters * 2 + 100)}`.
     - Implement the 3-branch resume on `langgraph 1.2.12` (`Command(resume=...)` if `is_paused`, `None` if `state_snapshot.next`, and `{"status": "running", "pending_approval": None, "error_code": None, "error_message": None, "quota_reset_at": None}` if `state_snapshot.values` and `not state_snapshot.next`), always passing `durability="sync"`.
     - Return `RunOutcome(status=final_status, ..., data={"quota_reset_at": raw_output.get("quota_reset_at")})` with `exit_code=2` when `final_status in ("paused", "quota_wait_5h")`.
4. `src/dich_truyen_agent/orchestrator/orchestrator.py`:
   - Helper `_open_checkpoint_conn(db_path)`: `conn = sqlite3.connect(str(db_path), check_same_thread=False)` + `conn.execute("PRAGMA journal_mode=WAL;")` + `conn.execute("PRAGMA busy_timeout=5000;")`.
   - Model preflight checks `global_model`, `translation_model`, and `escalation_model`.
   - Outer-loop 5h wait in `BookOrchestrator.start()` / `resume()`: when `outcome.status == "quota_wait_5h"`, `conn.close()` and `_release_locks(...)` have ALREADY run; perform `interruptible_wait(...)` outside all locks/DBs (up to 2 consecutive wait cycles), then call `self.resume(workspace_root)` until non-`quota_wait_5h` outcome (normalizing `"quota_wait_5h"` -> `"paused"` if cycles exhausted or interrupted).
   - Restore `escalation_model`, `seed_chapters`, `quota_floor_5h`, `quota_floor_weekly`, `quota_auto_wait_5h` from `run_policy` in `resume()`.
5. `src/dich_truyen_agent/cli.py`:
   - Add `--agy-escalation-model`, `--seed-chapters`, `--quota-floor-5h`, `--quota-floor-weekly`, `--no-quota-wait` (and reject them when combined with `--resume`).
   - Fix `_print_paused_approval_summary`: `from dich_truyen_agent.models import QAReport`, print `qrep.summary.get("total_chapters")`, `qrep.summary.get("findings_count")`, `qrep.summary.get("warning_count")`, and up to 5 findings.

- [ ] **Step 4: Run targeted tests and verify green**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run pytest tests/test_orchestrator_quota_guard.py tests/test_orchestrator_translation_graph.py tests/test_orchestrator_metadata_node.py tests/test_orchestrator_cli.py tests/test_orchestrator_tracer.py tests/test_orchestrator_lifecycle.py tests/test_orchestrator_policy_resume.py -q
```
Expected: All PASS.

- [ ] **Step 5: Commit Task 5**

```powershell
$env:PYTHONUTF8=1
git add src/dich_truyen_agent/orchestrator/state.py src/dich_truyen_agent/orchestrator/tracer.py src/dich_truyen_agent/orchestrator/graph.py src/dich_truyen_agent/orchestrator/orchestrator.py src/dich_truyen_agent/cli.py tests/test_orchestrator_quota_guard.py tests/test_orchestrator_translation_graph.py tests/test_orchestrator_metadata_node.py tests/test_orchestrator_cli.py tests/test_orchestrator_tracer.py
git commit -m "feat(orchestrator): add LangGraph 1.2 sync durability, outer-loop 5h wait, embedded prompts, and CLI flags"
```

---

## Task 6: Unify `.agents/` Customizations, 2-Turn Lean `translator.md` & Antigravity Hooks Fix

**Files:**
- Modify: `.harness/source/agents/translator.md`, `.harness/source/skills/orchestrate-book.md`, `.harness/source/guides/shared-main-agent.md`, `.harness/source/guides/panels/ag.md`, `.harness/source/guardrails/external-llm-policy.json`
- Modify: `tools/sync_harness_adapters.py`
- Modify (via sync): `.agents/hooks.json`, `.agents/hooks/check_external_llm.py`, `.agents/agents/ag_*.md`, `.agents/skills/ag-*/SKILL.md`, `AGENTS.md`, `CLAUDE.md`
- Remove (via sync): `.agent/` legacy generated adapters
- Test: `tests/test_harness_adapter_discovery.py`, `tests/test_harness_source_contract.py`, `tests/test_hooks.py`, `tests/test_main_guides_generated.py`

- [ ] **Step 1: Update tests to assert the new `.agents/` layout, YAML tool array frontmatter, `hooks.json` schema, and `google.genai` guardrail**

Update `tests/test_harness_adapter_discovery.py` to expect `.agents/skills` (`ag-`) and `.agents/agents/ag_*.md` (and assert `.agent/skills` / `.agent/agents` are removed).
Update `tests/test_harness_source_contract.py` to keep verifying `"Emotional fidelity"`, `"Prose rhythm"`, `"dialogue voice"`, `"register"`, `"diacritic"`, `"external LLM"`, `"single chapter"` while allowing `"prev_tail_path"` and 2-turn execution (without `"Step 9 - Self-review"` re-read tool call).
Update `tests/test_hooks.py` to test BOTH `"args"` (Antigravity protojson) and `"arguments"` payloads, `"google.genai"` banned import, and verify `.agents/hooks.json` has `"external-llm-guardrail"` wrapping `"PreToolUse"`.

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run pytest tests/test_harness_adapter_discovery.py tests/test_harness_source_contract.py tests/test_hooks.py tests/test_main_guides_generated.py -q
```
Expected: FAIL.

- [ ] **Step 3: Update `.harness/source/**` and `tools/sync_harness_adapters.py`, then regenerate**

1. Rewrite `.harness/source/agents/translator.md` for **2-Turn Lean Execution** (`view_file` parallel read of `style_path` on Turn 1, `raw_path`, `glossary_context_path`, `prev_tail_path` -> internal self-check for full Vietnamese diacritics, emotional fidelity, prose rhythm, dialogue voice, no Chinese residue, no leaked English, no rejected aliases -> parallel `write_to_file` to `staged_txt` `# Chương <chapter_id>: <Title Vi>` and optional `staged_yaml` -> return JSON immediately; remove Step 9 tool re-read and remove `glossary_path`).
2. Add `"google.genai"` to `.harness/source/guardrails/external-llm-policy.json` `"imports"`.
3. Update `.harness/source/skills/orchestrate-book.md` & `.harness/source/guides/shared-main-agent.md` with Gemini 4 default flags (`--agy-model`, `--agy-escalation-model`, `--agy-translation-model`, `--seed-chapters`, `--quota-floor-5h`, `--quota-floor-weekly`, `--no-quota-wait`) and quota-pause behavior.
4. Update `tools/sync_harness_adapters.py`:
   - Target `.agents/skills/ag-{skill}/SKILL.md` and `.agents/agents/ag_{agent}.md`.
   - Add legacy `.agent/skills/*` and `.agent/agents/*` (and empty `.agent/`) to `OBSOLETE_GENERATED_PATHS` / cleanup.
   - Render `ag` agent frontmatter with YAML array `tools: [view_file, write_to_file]`, `subagent: true`, `mainAgent: true`, `model: inherit`, `commandExecutionPolicy: off`.
   - Render `.agents/hooks.json` (wrapped under `"external-llm-guardrail"`) and `.agents/hooks/check_external_llm.py` reading `tool_call.get("args") or tool_call.get("arguments") or {}`, `payload.get("cwd") or arguments.get("Cwd", "")`, and `"google.genai"` in `BANNED_IMPORTS`.
5. Run generator and `--check`:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python tools/sync_harness_adapters.py
uv run python tools/sync_harness_adapters.py --check
```

- [ ] **Step 4: Run tests to verify green**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run pytest tests/test_harness_adapter_discovery.py tests/test_harness_source_contract.py tests/test_hooks.py tests/test_main_guides_generated.py tests/test_harness_generator_check.py -q
```
Expected: All PASS.

- [ ] **Step 5: Commit Task 6**

```powershell
$env:PYTHONUTF8=1
git add .harness/source tools/sync_harness_adapters.py .agents AGENTS.md CLAUDE.md tests/test_harness_adapter_discovery.py tests/test_harness_source_contract.py tests/test_hooks.py tests/test_main_guides_generated.py
git add -u .agent
git commit -m "feat(harness): unify .agents adapters, 2-turn lean translator prompt, and fix agy hooks"
```

---

## Task 7: Architecture `v2.8` Documentation (`ADR-0009`), `uv.lock` Sync & Full Offline Quality Gate

**Files:**
- Modify: `ARCHITECTURE.md`, `README.md`, `uv.lock`

- [ ] **Step 1: Update `ARCHITECTURE.md` and `README.md` for v2.8**

1. In `ARCHITECTURE.md`:
   - Bump `Translation Orchestration Architecture v2.8` and add `- **v2.8 - Agy Ultra Zero-Credit, Warm Micro-Batch & Lean Pipeline:** ...`.
   - Append **`ADR-0009: Agy Ultra Zero-Credit Guard, Warm Stream-JSON Micro-Batches & Lean Context`** documenting context, decisions (`useG1Credits: false`, `/usage` 0-token probe, outer-loop 5h wait + LangGraph 1.2 `durability="sync"` + 3-branch resume, `Neon` seed/escalation + `Hydrogen` bulk, `.agents/` unification, `prev_tail_path`, CJK normalization, `[1.8, 5.5]` QA ratio, forward-only periodic snapshots), and consequences.
2. In `README.md`: update Quick Usage examples with Gemini 4 / quota flags and version `2.8.0`.
3. Refresh `uv.lock` cleanly via `uv lock` (offline/check if needed) so `pyproject.toml` `version = "2.8.0"` is in sync.

- [ ] **Step 2: Run complete offline test, lint, format, and sync suite**

Run:
```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run pytest -q
uv run ruff check src tests main.py tools/sync_harness_adapters.py
uv run ruff format --check src tests main.py tools/sync_harness_adapters.py
uv run python tools/sync_harness_adapters.py --check
```
Expected: All commands exit `0` with zero errors/failures.

- [ ] **Step 3: Commit Task 7**

```powershell
$env:PYTHONUTF8=1
git add ARCHITECTURE.md README.md uv.lock
git commit -m "docs(arch): document Architecture v2.8 (ADR-0009) and sync uv.lock for 2.8.0"
```

---

## Task 8: Live 3-Chapter Benchmark Gate on `agy 1.5.18` (`gemini-4-hydrogen-low` vs `gemini-4-hydrogen-medium`)

**Files:**
- Read-only source: `books/tien-phu-truong-sinh` (NEVER mutate original)
- Temporary disposable workspaces: `books/bench-v28-h-low`, `books/bench-v28-h-med` (or kept ignored / cleaned per user preference)
- Create: `docs/benchmarks/2026-11-28-gemini-4-hydrogen-low-vs-medium.md`

- [ ] **Step 1: Clone two isolated 3-chapter benchmark workspaces**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python tools/clone_book_benchmark.py --source books/tien-phu-truong-sinh --target books/bench-v28-h-low --slug bench-v28-h-low
uv run python tools/clone_book_benchmark.py --source books/tien-phu-truong-sinh --target books/bench-v28-h-med --slug bench-v28-h-med
```

- [ ] **Step 2: Run end-to-end orchestration on both clones with `--seed-chapters 0 -y`**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python main.py orchestrate --workspace books/bench-v28-h-low --start-at translate --stop-after export --agy-translation-model gemini-4-hydrogen-low --seed-chapters 0 -y --formats epub,azw3
uv run python main.py orchestrate --workspace books/bench-v28-h-med --start-at translate --stop-after export --agy-translation-model gemini-4-hydrogen-medium --seed-chapters 0 -y --formats epub,azw3
```
Expected: Both exit `0` (`completed`), zero QA warnings/errors under `-y`, `<= 4` internal steps per chapter in `run_summary.json`, `0` AI Credit consumed.

- [ ] **Step 3: Measure metrics & publish decision report**

Run `uv run python tools/benchmark_metrics.py --book-a books/bench-v28-h-med --book-b books/bench-v28-h-low --json`, inspect `run_summary.json` token/step/cache telemetry for both runs, write `docs/benchmarks/2026-11-28-gemini-4-hydrogen-low-vs-medium.md`.
- If `gemini-4-hydrogen-low` achieves `0` Chinese residue, `>= 85%` glossary overlap, and parity on pronoun/dialogue craft, keep `gemini-4-hydrogen-low` as default.
- Otherwise, flip `DICH_TRUYEN_TRANSLATION_MODEL` default in `OrchestratorConfig.resolve_models`, `.env.example`, and `tests/test_model_resolution.py` to `gemini-4-hydrogen-medium` and re-run `pytest`.

- [ ] **Step 4: Commit Benchmark Report**

```powershell
$env:PYTHONUTF8=1
git add docs/benchmarks/2026-11-28-gemini-4-hydrogen-low-vs-medium.md
git commit -m "docs(benchmarks): record gemini-4-hydrogen low vs medium 3-chapter benchmark gate"
```

---

## Final Spec Coverage Self-Check

| Spec Section | Implementing Tasks |
| --- | --- |
| §1.1–1.4 Sunset Gemini 3.8, Ultra Constraint, `2.8.0` Version | Task 1, Task 7 |
| §2.1–2.5 `UltraQuotaGuard`, `useG1Credits: false`, `/usage`, Outer-Loop 5h Wait, LangGraph 1.2 `durability="sync"` + 3-Branch Resume, Escape Hatch | Task 1, Task 2, Task 5 |
| §3.1–3.4 Tiered Gemini 4 (`Neon` + `Hydrogen`), `metadata_translation -> escalation_model`, Benchmark Gate | Task 1, Task 5, Task 8 |
| §4.1–4.4 `AgyStreamSession`, Ephemeral `--settings`, Embedded Prompts, `.agents/` + Hooks Fix | Task 3, Task 5, Task 6 |
| §5.1–5.3 Lean Context (`prev_tail_path`, omit `glossary_path`, 2-turn `translator.md`) | Task 4, Task 5, Task 6 |
| §6.1–6.5 Symmetric CJK Punctuation, Shift-Left Verify, QA `[1.8, 5.5]`, `cli.py` QAReport Fix, Case-Insensitive Glossary, Periodic Snapshots Forward-Only | Task 4, Task 5 |
| §7.1–7.3 `AttemptJournal.release`, Per-turn Timeout, Error Feedback, Delta Usage Telemetry | Task 2, Task 3, Task 5 |
| §8.1–8.2 Offline Test Matrix & Live 3-Chapter Benchmark | Task 1–8 |
