# Local LLM Shortlist Benchmark Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a standalone, loopback-only LM Studio benchmark harness under `tools/local_benchmark/` with manifest `tools/local_llm_shortlist.yaml` to evaluate 5 shortlist local LLMs on `books/kiem-lai` (`Ch.4..8`) using real `dich_truyen_agent` verification/QA gates, Pattern-A baseline fallback, hardware telemetry, parallel excerpt extraction, and an opt-in blind-judge workflow.

**Architecture:** Modular package under `tools/local_benchmark/` (`config`, `lmstudio`, `prompts`, `hardware`, `runner`, `report`, `cli`) with zero edits to `src/dich_truyen_agent/orchestrator/`, `.agents/hooks/`, `AGENTS.md`, or `books/kiem-lai/`. Each model runs in an isolated workspace cloned via `tools/clone_book_benchmark.py` under `.tmp/local-benchmark/<run_id>/<model_key>/workspace/`, translating `Ch.4..8` sequentially with real `verify_staged_chapter`, `validate_staged_glossary_consistency`, `promote_chapter_translation`, and `run_qa_check`, falling back to the `agy` baseline translation on Attempt-1 failure to preserve `prev_tail` continuity.

**Tech Stack:** Python 3.13+, `pydantic>=2.13`, `pyyaml>=6.0`, `httpx>=0.28`, `nvidia-smi` CLI, Win32 `ctypes.windll.kernel32.GlobalMemoryStatusEx`, LM Studio `lms` CLI, `dich_truyen_agent` domain modules, `pytest>=9`, `ruff>=0.15`.

**Spec:** `docs/superpowers/specs/2026-12-24-local-llm-shortlist-benchmark-design.md`

---

## File Structure

- Modify: `.gitignore` — append `.tmp/` so ephemeral benchmark workspaces and outputs are never committed.
- Create: `tools/local_llm_shortlist.yaml` — manifest defining the 5 shortlist models and shared benchmark parameters.
- Create: `tools/local_benchmark/__init__.py` — ensures `src/` is on `sys.path` when invoked standalone and exports package metadata.
- Create: `tools/local_benchmark/config.py` — Pydantic schema (`BenchmarkConfig`, `ModelSpec`) and YAML loader with duplicate-key validation.
- Create: `tools/local_benchmark/lmstudio.py` — strict loopback URL guard, `lms` CLI wrappers (`ls`, `server status`, `unload --all`, `load`), readiness poller, and `httpx`-based `LMStudioClient`.
- Create: `tools/local_benchmark/prompts.py` — `<think>` stripping, paragraph-boundary CJK chunker, `general_novel` adapter (with defensive `===TRANSLATION===` / `===GLOSSARY_YAML===` parser), and `hy_mt_terminology` adapter.
- Create: `tools/local_benchmark/hardware.py` — `nvidia-smi` CSV parser, Win32 RAM query, and 2-second daemon `HardwareSampler` context manager.
- Create: `tools/local_benchmark/runner.py` — sequential `Ch.4..8` execution engine, real repo gates, Pattern-A baseline fallback seeding, incremental `benchmark-result.json` persistence, and `--resume` support.
- Create: `tools/local_benchmark/report.py` — parallel excerpt extractor, deterministic seeded blind-judge bundler (`Candidate A..F` including `agy_baseline`), opt-in `AgyRunner` blind judge, weighted scorer (25/25/20/15/15), deterministic decision gate, and Markdown report generator.
- Create: `tools/local_benchmark/cli.py` and `tools/local_benchmark/__main__.py` — CLI entry point for `preflight`, `run`, `report`, and `judge`.
- Create: `tests/test_local_benchmark.py` — fully offline unit tests covering all modules via `httpx.MockTransport` and mocked subprocess/probe callables.

---

### Task 1: Gitignore `.tmp/`, Package Scaffold & Manifest Config

**Files:**
- Modify: `.gitignore`
- Create: `tools/local_benchmark/__init__.py`
- Create: `tools/local_benchmark/config.py`
- Create: `tools/local_llm_shortlist.yaml`
- Test: `tests/test_local_benchmark.py`

- [ ] **Step 1: Write failing tests for manifest loading and validation**

Create `tests/test_local_benchmark.py`:

```python
from __future__ import annotations

from pathlib import Path
import pytest
import yaml

from tools.local_benchmark.config import (
    DEFAULT_CONFIG_PATH,
    BenchmarkConfig,
    load_benchmark_config,
)


def test_load_default_shortlist_manifest() -> None:
    cfg = load_benchmark_config(DEFAULT_CONFIG_PATH)
    assert isinstance(cfg, BenchmarkConfig)
    assert cfg.source_book == "books/kiem-lai"
    assert cfg.start_chapter == 4
    assert cfg.end_chapter == 8
    assert cfg.lm_studio_base_url == "http://127.0.0.1:1234"
    keys = [m.key for m in cfg.models]
    assert keys == [
        "qwen3.5-9b",
        "gemma-4-12b-it",
        "hy-mt1.5-7b",
        "qwen3.5-35b-a3b",
        "gemma-4-26b-a4b",
    ]
    by_key = {m.key: m for m in cfg.models}
    assert by_key["hy-mt1.5-7b"].adapter == "hy_mt_terminology"
    assert by_key["hy-mt1.5-7b"].chunk_max_cjk == 2500
    assert by_key["qwen3.5-9b"].extra_body == {
        "chat_template_kwargs": {"enable_thinking": False}
    }
    assert by_key["qwen3.5-35b-a3b"].gpu_offload == "auto"
    assert by_key["gemma-4-26b-a4b"].gpu_offload == "auto"


def test_config_rejects_duplicate_keys_and_invalid_adapter(tmp_path: Path) -> None:
    dup_path = tmp_path / "dup.yaml"
    dup_path.write_text(
        yaml.safe_dump(
            {
                "models": [
                    {
                        "key": "m1",
                        "display_name": "M1",
                        "lms_model_id": "m1-gguf",
                        "adapter": "general_novel",
                    },
                    {
                        "key": "m1",
                        "display_name": "M1 Dup",
                        "lms_model_id": "m1-dup-gguf",
                        "adapter": "general_novel",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate model key"):
        load_benchmark_config(dup_path)

    bad_adapter_path = tmp_path / "bad.yaml"
    bad_adapter_path.write_text(
        yaml.safe_dump(
            {
                "models": [
                    {
                        "key": "m1",
                        "display_name": "M1",
                        "lms_model_id": "m1-gguf",
                        "adapter": "unknown_adapter",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(Exception):
        load_benchmark_config(bad_adapter_path)
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.local_benchmark'`.

- [ ] **Step 3: Append `.tmp/` to `.gitignore` and create `__init__.py`, `config.py`, and `local_llm_shortlist.yaml`**

Append to `.gitignore`:

```text

# Local benchmark ephemeral workspaces
.tmp/
```

Create `tools/local_benchmark/__init__.py`:

```python
from __future__ import annotations

from pathlib import Path
import sys

__version__ = "0.1.0"

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
```

Create `tools/local_benchmark/config.py`:

```python
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = REPO_ROOT / "tools" / "local_llm_shortlist.yaml"
DEFAULT_RUNS_ROOT = REPO_ROOT / ".tmp" / "local-benchmark"

AdapterName = Literal["general_novel", "hy_mt_terminology"]


class ModelSpec(BaseModel):
    """Configuration entry for a single local LLM candidate."""

    key: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    lms_model_id: str = Field(min_length=1)
    adapter: AdapterName
    context_length: int = Field(default=16384, ge=2048)
    gpu_offload: str | float = "auto"
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    top_p: float = Field(default=0.9, gt=0.0, le=1.0)
    max_tokens: int = Field(default=8192, ge=256)
    chunk_max_cjk: int | None = Field(default=None, ge=200)
    extra_body: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""

    @model_validator(mode="after")
    def _validate_defaults_and_offload(self) -> ModelSpec:
        if isinstance(self.gpu_offload, str):
            if self.gpu_offload not in {"auto", "max", "off"}:
                try:
                    ratio = float(self.gpu_offload)
                except ValueError as exc:
                    raise ValueError(
                        f"Invalid gpu_offload '{self.gpu_offload}'; expected 'auto', 'max', 'off', or 0.0..1.0"
                    ) from exc
                if not 0.0 <= ratio <= 1.0:
                    raise ValueError(
                        f"gpu_offload ratio must be between 0.0 and 1.0, got {ratio}"
                    )
        else:
            if not 0.0 <= float(self.gpu_offload) <= 1.0:
                raise ValueError(
                    f"gpu_offload ratio must be between 0.0 and 1.0, got {self.gpu_offload}"
                )
        if self.adapter == "hy_mt_terminology" and self.chunk_max_cjk is None:
            self.chunk_max_cjk = 2500
        return self


class BenchmarkConfig(BaseModel):
    """Top-level configuration loaded from the shortlist YAML manifest."""

    source_book: str = "books/kiem-lai"
    start_chapter: int = Field(default=4, ge=1)
    end_chapter: int = Field(default=8, ge=1)
    lm_studio_base_url: str = "http://127.0.0.1:1234"
    load_timeout_seconds: int = Field(default=180, ge=10)
    request_timeout_seconds: int = Field(default=600, ge=30)
    models: list[ModelSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_range_and_unique_keys(self) -> BenchmarkConfig:
        if self.end_chapter < self.start_chapter:
            raise ValueError(
                f"end_chapter ({self.end_chapter}) must be >= start_chapter ({self.start_chapter})"
            )
        seen: set[str] = set()
        for spec in self.models:
            if spec.key in seen:
                raise ValueError(f"Duplicate model key in manifest: '{spec.key}'")
            seen.add(spec.key)
        return self


def load_benchmark_config(path: Path | str = DEFAULT_CONFIG_PATH) -> BenchmarkConfig:
    """Load and validate a BenchmarkConfig from YAML."""
    cfg_path = Path(path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Benchmark config not found: {cfg_path}")
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Benchmark config must be a YAML mapping: {cfg_path}")
    return BenchmarkConfig.model_validate(data)
```

Create `tools/local_llm_shortlist.yaml`:

```yaml
source_book: books/kiem-lai
start_chapter: 4
end_chapter: 8
lm_studio_base_url: http://127.0.0.1:1234
load_timeout_seconds: 180
request_timeout_seconds: 600

models:
  - key: qwen3.5-9b
    display_name: Qwen3.5-9B
    lms_model_id: qwen3.5-9b
    adapter: general_novel
    context_length: 16384
    gpu_offload: "max"
    temperature: 0.2
    top_p: 0.9
    max_tokens: 8192
    extra_body:
      chat_template_kwargs:
        enable_thinking: false
    notes: "Dense Q5_K_M/Q6_K (~6.5-7.5 GB), 100% VRAM. Run preflight to confirm exact lms ls identifier."

  - key: gemma-4-12b-it
    display_name: Gemma-4-12B-it
    lms_model_id: gemma-4-12b-it
    adapter: general_novel
    context_length: 16384
    gpu_offload: "max"
    temperature: 0.2
    top_p: 0.9
    max_tokens: 8192
    notes: "Dense + Hybrid Attention Q4_K_M/IQ4_XS (~7.5-8.5 GB). Enable Q8_0 KV cache in LM Studio if free VRAM < 9.5 GB."

  - key: hy-mt1.5-7b
    display_name: HY-MT1.5-7B
    lms_model_id: hy-mt1.5-7b
    adapter: hy_mt_terminology
    context_length: 16384
    gpu_offload: "max"
    temperature: 0.1
    top_p: 0.85
    max_tokens: 8192
    chunk_max_cjk: 2500
    notes: "Tencent specialized MT Q6_K/Q8_0 (~6-7.5 GB), Terminology Intervention + Contextual Translation. Does not emit staged_yaml."

  - key: qwen3.5-35b-a3b
    display_name: Qwen3.5-35B-A3B
    lms_model_id: qwen3.5-35b-a3b
    adapter: general_novel
    context_length: 16384
    gpu_offload: "auto"
    temperature: 0.2
    top_p: 0.9
    max_tokens: 8192
    extra_body:
      chat_template_kwargs:
        enable_thinking: false
    notes: "MoE 35B/3B active Q4_K_M (~21 GB), hybrid GPU + 64 GB DDR4 RAM."

  - key: gemma-4-26b-a4b
    display_name: Gemma-4-26B-A4B
    lms_model_id: gemma-4-26b-a4b
    adapter: general_novel
    context_length: 16384
    gpu_offload: "auto"
    temperature: 0.2
    top_p: 0.9
    max_tokens: 8192
    notes: "MoE 26B/4B active Q4_K_M (~16.5 GB hybrid) or IQ3_S (~11 GB VRAM). Supports manual --no-auto-load tuning."
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: PASS (2 passed).

- [ ] **Step 5: Commit Task 1**

```powershell
git add .gitignore tools/local_benchmark/__init__.py tools/local_benchmark/config.py tools/local_llm_shortlist.yaml tests/test_local_benchmark.py
git commit -m "feat(benchmark): add local LLM shortlist config manifest and package scaffold"
```

---

### Task 2: Loopback Guard, LM Studio CLI Wrapper & HTTP Client

**Files:**
- Create: `tools/local_benchmark/lmstudio.py`
- Test: `tests/test_local_benchmark.py`

- [ ] **Step 1: Append failing tests for loopback guard, LM Studio HTTP client, and `lms` CLI wrappers**

Append to `tests/test_local_benchmark.py`:

```python
import json
import subprocess

import httpx

from tools.local_benchmark.lmstudio import (
    LMStudioClient,
    list_local_models,
    load_model,
    match_local_model,
    unload_all_models,
    validate_loopback_url,
    wait_for_model_ready,
)


def test_validate_loopback_url_allows_local_and_rejects_external() -> None:
    assert validate_loopback_url("http://127.0.0.1:1234") == "http://127.0.0.1:1234"
    assert validate_loopback_url("http://localhost:1234/") == "http://localhost:1234"
    assert validate_loopback_url("http://[::1]:1234") == "http://[::1]:1234"
    for bad in [
        "https://api.openai.com",
        "http://192.168.1.10:1234",
        "http://example.com:1234",
        "https://127.0.0.1:1234",
        "ftp://127.0.0.1:1234",
    ]:
        with pytest.raises(ValueError, match="loopback"):
            validate_loopback_url(bad)


def test_lmstudio_client_chat_completion_and_stats_extraction() -> None:
    captured_payload: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3.5-9b"}]})
        if request.url.path == "/v1/chat/completions":
            captured_payload.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "Xin chào"}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 80},
                    "stats": {"tokens_per_second": 52.4},
                },
            )
        return httpx.Response(404)

    client = LMStudioClient(
        "http://127.0.0.1:1234",
        transport=httpx.MockTransport(handler),
    )
    assert client.list_loaded_models() == ["qwen3.5-9b"]
    resp = client.chat_completion(
        model="qwen3.5-9b",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.2,
        top_p=0.9,
        max_tokens=512,
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    assert resp.content == "Xin chào"
    assert resp.prompt_tokens == 120
    assert resp.completion_tokens == 80
    assert resp.decode_tok_per_s == pytest.approx(52.4)
    assert captured_payload["stream"] is False
    assert captured_payload["chat_template_kwargs"] == {"enable_thinking": False}
    client.close()


def test_lms_cli_list_load_unload_and_wait() -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[:2] == ["lms", "ls"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=(
                    "LLM                     PARAMS    ARCH       SIZE       DEVICE\n"
                    "unsloth/qwen3.5-9b-gguf 9B        qwen3      6.50 GB    Local\n"
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

    models = list_local_models(runner=fake_run)
    assert "unsloth/qwen3.5-9b-gguf" in models
    assert match_local_model("qwen3.5-9b", models) == "unsloth/qwen3.5-9b-gguf"
    assert match_local_model("nonexistent-model", models) is None

    unload_all_models(runner=fake_run)
    load_model(
        "unsloth/qwen3.5-9b-gguf",
        context_length=16384,
        gpu_offload="max",
        identifier="qwen3.5-9b",
        runner=fake_run,
    )
    assert calls[-2] == ["lms", "unload", "--all"]
    assert calls[-1] == [
        "lms",
        "load",
        "unsloth/qwen3.5-9b-gguf",
        "-c",
        "16384",
        "--gpu",
        "max",
        "--identifier",
        "qwen3.5-9b",
        "-y",
    ]

    seq = iter([[], ["qwen3.5-9b"]])
    def fake_handler(request: httpx.Request) -> httpx.Response:
        ids = next(seq)
        return httpx.Response(200, json={"data": [{"id": i} for i in ids]})

    client = LMStudioClient(
        "http://127.0.0.1:1234",
        transport=httpx.MockTransport(fake_handler),
    )
    assert wait_for_model_ready(
        client, "qwen3.5-9b", timeout_seconds=5, poll_interval=0.0
    )
    client.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.local_benchmark.lmstudio'`.

- [ ] **Step 3: Implement `tools/local_benchmark/lmstudio.py`**

Create `tools/local_benchmark/lmstudio.py`:

```python
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import subprocess
import time
from typing import Any
from urllib.parse import urlparse

import httpx

ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]


def validate_loopback_url(base_url: str) -> str:
    """Validate that base_url strictly targets a local HTTP loopback endpoint."""
    parsed = urlparse(base_url.strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "http" or host not in ALLOWED_LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback endpoint '{base_url}'. "
            "Only http://127.0.0.1, http://localhost, or http://[::1] are permitted."
        )
    return base_url.strip().rstrip("/")


@dataclass
class CompletionResponse:
    """Normalized response from LM Studio /v1/chat/completions."""

    content: str
    wall_seconds: float
    prompt_tokens: int = 0
    completion_tokens: int = 0
    decode_tok_per_s: float = 0.0
    stats_source: str = "wall_fallback"
    raw_usage: dict[str, Any] = field(default_factory=dict)


def _extract_decode_speed(
    payload: dict[str, Any], completion_tokens: int, wall_seconds: float
) -> tuple[float, str]:
    stats = payload.get("stats")
    if isinstance(stats, dict):
        tps = stats.get("tokens_per_second")
        if isinstance(tps, (int, float)) and tps > 0:
            return round(float(tps), 2), "lmstudio_stats"
    timings = payload.get("timings")
    if isinstance(timings, dict):
        tps = timings.get("predicted_per_second")
        if isinstance(tps, (int, float)) and tps > 0:
            return round(float(tps), 2), "lmstudio_timings"
    if completion_tokens > 0 and wall_seconds > 0:
        return round(completion_tokens / wall_seconds, 2), "wall_fallback"
    return 0.0, "unavailable"


class LMStudioClient:
    """Minimal httpx client restricted strictly to loopback LM Studio endpoints."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:1234",
        *,
        timeout_seconds: float = 600.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = validate_loopback_url(base_url)
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout_seconds,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> LMStudioClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def list_loaded_models(self) -> list[str]:
        """Return identifiers currently served at GET /v1/models."""
        resp = self._client.get("/v1/models")
        resp.raise_for_status()
        data = resp.json()
        items = data.get("data", []) if isinstance(data, dict) else []
        ids: list[str] = []
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                ids.append(item["id"])
        return ids

    def chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
        top_p: float = 0.9,
        max_tokens: int = 8192,
        extra_body: dict[str, Any] | None = None,
    ) -> CompletionResponse:
        """Send a single non-streaming chat completion request."""
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "top_p": top_p,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if extra_body:
            body.update(extra_body)

        started = time.perf_counter()
        resp = self._client.post("/v1/chat/completions", json=body)
        elapsed = time.perf_counter() - started
        resp.raise_for_status()
        payload = resp.json()

        choices = payload.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise RuntimeError(f"LM Studio returned empty choices for model '{model}'")
        message = choices[0].get("message") or {}
        content = str(message.get("content") or "")

        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        decode_tps, stats_source = _extract_decode_speed(
            payload, completion_tokens, elapsed
        )
        return CompletionResponse(
            content=content,
            wall_seconds=round(elapsed, 3),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            decode_tok_per_s=decode_tps,
            stats_source=stats_source,
            raw_usage=dict(usage),
        )


def _run_lms(
    args: list[str],
    *,
    runner: SubprocessRunner = subprocess.run,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return runner(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def server_is_running(*, runner: SubprocessRunner = subprocess.run) -> bool:
    """Return True when `lms server status` reports an active server."""
    try:
        proc = _run_lms(["lms", "server", "status"], runner=runner, check=False)
    except OSError:
        return False
    combined = f"{proc.stdout}\n{proc.stderr}".lower()
    return proc.returncode == 0 and ("server: on" in combined or "running" in combined)


def list_local_models(*, runner: SubprocessRunner = subprocess.run) -> list[str]:
    """Parse installed model identifiers from `lms ls` output."""
    proc = _run_lms(["lms", "ls"], runner=runner, check=True)
    models: list[str] = []
    skip_prefixes = ("you have ", "llm ", "embedding ", "no models")
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith(skip_prefixes) or set(line) <= {"-", "="}:
            continue
        token = line.split()[0]
        if token and token.upper() not in {"LLM", "EMBEDDING", "MODEL"}:
            models.append(token)
    return models


def match_local_model(requested_id: str, installed: list[str]) -> str | None:
    """Match an exact or case-insensitive substring model key against `lms ls`."""
    req_low = requested_id.strip().lower()
    if not req_low:
        return None
    for item in installed:
        if item.lower() == req_low:
            return item
    for item in installed:
        if req_low in item.lower():
            return item
    return None


def unload_all_models(*, runner: SubprocessRunner = subprocess.run) -> None:
    """Unload all models currently resident in LM Studio."""
    _run_lms(["lms", "unload", "--all"], runner=runner, check=False)


def load_model(
    model_id: str,
    *,
    context_length: int,
    gpu_offload: str | float,
    identifier: str,
    runner: SubprocessRunner = subprocess.run,
) -> None:
    """Load a model into LM Studio with explicit context length, offload, and alias."""
    cmd = [
        "lms",
        "load",
        model_id,
        "-c",
        str(context_length),
        "--gpu",
        str(gpu_offload),
        "--identifier",
        identifier,
        "-y",
    ]
    _run_lms(cmd, runner=runner, check=True)


def wait_for_model_ready(
    client: LMStudioClient,
    identifier: str,
    *,
    timeout_seconds: float = 180.0,
    poll_interval: float = 2.0,
) -> bool:
    """Poll GET /v1/models until identifier is listed or timeout expires."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() <= deadline:
        try:
            loaded = client.list_loaded_models()
            if identifier in loaded:
                return True
        except httpx.HTTPError:
            pass
        if poll_interval > 0:
            time.sleep(poll_interval)
    return False
```

- [ ] **Step 4: Run tests to verify Task 2 passes**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: PASS (5 passed).

- [ ] **Step 5: Commit Task 2**

```powershell
git add tools/local_benchmark/lmstudio.py tests/test_local_benchmark.py
git commit -m "feat(benchmark): add loopback guard, lms CLI wrappers, and httpx client"
```

---

### Task 3: Prompt Adapters (`general_novel` & `hy_mt_terminology`), Chunking & Parsing

**Files:**
- Create: `tools/local_benchmark/prompts.py`
- Test: `tests/test_local_benchmark.py`

- [ ] **Step 1: Append failing tests for `<think>` stripping, `general_novel` parser, and `hy_mt_terminology` chunking**

Append to `tests/test_local_benchmark.py`:

```python
from tools.local_benchmark.prompts import (
    build_general_novel_messages,
    build_hy_mt_messages,
    parse_general_novel_output,
    split_cjk_chunks,
    strip_thinking_blocks,
)


def test_strip_thinking_blocks_closed_and_unclosed() -> None:
    cleaned, leaked = strip_thinking_blocks("<think>nháp</think>\nXin chào")
    assert leaked is True
    assert cleaned == "Xin chào"

    cleaned2, leaked2 = strip_thinking_blocks("Trước<think>chưa đóng")
    assert leaked2 is True
    assert cleaned2 == "Trước"

    cleaned3, leaked3 = strip_thinking_blocks("Bản dịch sạch")
    assert leaked3 is False
    assert cleaned3 == "Bản dịch sạch"


def test_general_novel_prompt_and_parser_with_malformed_yaml() -> None:
    msgs = build_general_novel_messages(
        chapter_id=4,
        style_data={
            "name": "tien_hiep",
            "description": "Phong cách tiên hiệp",
            "guidelines": ["Dùng hắn"],
            "vocabulary": {"金丹": "Kim Đan"},
        },
        glossary_context_text="terms:\n  陈平安:\n    translation: Trần Bình An\n",
        prev_tail_text="Trần Bình An khẽ gật đầu.",
        raw_text="第四章 山中人\n\n陈平安抬头看天。",
    )
    assert len(msgs) == 2
    assert msgs[0]["role"] == "system"
    assert "tien_hiep" in msgs[0]["content"]
    assert "===TRANSLATION===" in msgs[0]["content"]
    assert "Trần Bình An" in msgs[1]["content"]

    raw_out = (
        "<think>suy nghĩ</think>\n"
        "===TRANSLATION===\n"
        "# Chương 4: Người Trong Núi\n\n"
        "Trần Bình An ngẩng đầu nhìn trời.\n"
        "===GLOSSARY_YAML===\n"
        "invalid: [unclosed\n"
    )
    parsed = parse_general_novel_output(raw_out)
    assert parsed.thinking_leaked is True
    assert parsed.format_delimiter_missing is False
    assert parsed.glossary_yaml_invalid is True
    assert parsed.translation_text.startswith("# Chương 4: Người Trong Núi")
    assert parsed.proposals == {}

    valid_yaml_out = (
        "===TRANSLATION===\n"
        "# Chương 4: Người Trong Núi\n\n"
        "Trần Bình An ngẩng đầu nhìn trời.\n"
        "===GLOSSARY_YAML===\n"
        "```yaml\n"
        "山中人:\n"
        "  translation: Người Trong Núi\n"
        "  category: other\n"
        "```\n"
    )
    parsed_ok = parse_general_novel_output(valid_yaml_out)
    assert parsed_ok.glossary_yaml_invalid is False
    assert "山中人" in parsed_ok.proposals
    assert parsed_ok.proposals["山中人"].translation == "Người Trong Núi"


def test_hy_mt_chunking_and_prompt_contract() -> None:
    para = "陈平安" * 100  # 300 CJK chars
    text = "\n\n".join([para] * 10)  # 3000 CJK chars
    chunks = split_cjk_chunks(text, max_cjk=1000)
    assert len(chunks) >= 3
    assert all(len(c) > 0 for c in chunks)
    assert "\n\n".join(chunks) == text

    msgs = build_hy_mt_messages(
        glossary_pairs=[("陈平安", "Trần Bình An"), ("金丹", "Kim Đan")],
        context_snippet="Trần Bình An bước vào ngõ.",
        source_text="陈平安停下脚步。",
        include_header_hint=True,
        chapter_id=4,
    )
    assert len(msgs) == 1
    assert msgs[0]["role"] == "user"
    assert "陈平安 => Trần Bình An" in msgs[0]["content"]
    assert "GLOSSARY_YAML" not in msgs[0]["content"]
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.local_benchmark.prompts'`.

- [ ] **Step 3: Implement `tools/local_benchmark/prompts.py`**

Create `tools/local_benchmark/prompts.py`:

```python
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

import yaml

from dich_truyen_agent.models import GlossaryTerm
from dich_truyen_agent.text_norm import CJK_IDEOGRAPH_RE

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_UNCLOSED_RE = re.compile(r"<think>.*$", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"^```(?:ya?ml)?\s*\r?\n?(.*?)\r?\n?```$", re.DOTALL | re.IGNORECASE)

TRANSLATION_DELIM = "===TRANSLATION==="
GLOSSARY_DELIM = "===GLOSSARY_YAML==="


@dataclass
class ParsedGeneralOutput:
    """Parsed result from a `general_novel` completion."""

    translation_text: str
    proposals: dict[str, GlossaryTerm] = field(default_factory=dict)
    raw_glossary_yaml: str = ""
    thinking_leaked: bool = False
    format_delimiter_missing: bool = False
    glossary_yaml_invalid: bool = False


def strip_thinking_blocks(text: str) -> tuple[str, bool]:
    """Remove `<think>...</think>` blocks and return (cleaned_text, thinking_leaked)."""
    leaked = False
    cleaned = text
    if _THINK_BLOCK_RE.search(cleaned):
        cleaned = _THINK_BLOCK_RE.sub("", cleaned)
        leaked = True
    if _THINK_UNCLOSED_RE.search(cleaned):
        cleaned = _THINK_UNCLOSED_RE.sub("", cleaned)
        leaked = True
    return cleaned.strip(), leaked


def _cjk_count(text: str) -> int:
    return len(CJK_IDEOGRAPH_RE.findall(text))


def split_cjk_chunks(text: str, *, max_cjk: int = 2500) -> list[str]:
    """Split text at paragraph boundaries so each chunk stays within `max_cjk` Hanzi."""
    stripped = text.strip()
    if not stripped:
        return []
    if _cjk_count(stripped) <= max_cjk:
        return [stripped]

    paragraphs = stripped.split("\n\n")
    chunks: list[str] = []
    current: list[str] = []
    current_cjk = 0

    for para in paragraphs:
        para_cjk = _cjk_count(para)
        if current and current_cjk + para_cjk > max_cjk:
            chunks.append("\n\n".join(current))
            current = []
            current_cjk = 0
        if para_cjk > max_cjk and "\n" in para:
            sublines = para.split("\n")
            sub_buf: list[str] = []
            sub_cjk = 0
            for line in sublines:
                line_cjk = _cjk_count(line)
                if sub_buf and sub_cjk + line_cjk > max_cjk:
                    chunks.append("\n".join(sub_buf))
                    sub_buf = []
                    sub_cjk = 0
                sub_buf.append(line)
                sub_cjk += line_cjk
            if sub_buf:
                current.append("\n".join(sub_buf))
                current_cjk += sub_cjk
        else:
            current.append(para)
            current_cjk += para_cjk

    if current:
        chunks.append("\n\n".join(current))
    return chunks


def _format_style_block(style_data: dict[str, Any]) -> str:
    sections: list[str] = []
    name = style_data.get("name", "general")
    desc = style_data.get("description", "")
    sections.append(f"Profile: {name}\n{desc}".strip())

    for key, title in (
        ("guidelines", "Quy tắc dịch & đại từ"),
        ("emotion_guidelines", "Cảm xúc"),
        ("voice_guidelines", "Khẩu khí đối thoại"),
        ("rhythm_guidelines", "Nhịp điệu câu văn"),
    ):
        items = style_data.get(key)
        if isinstance(items, list) and items:
            bullets = "\n".join(f"- {item}" for item in items)
            sections.append(f"{title}:\n{bullets}")

    vocab = style_data.get("vocabulary")
    if isinstance(vocab, dict) and vocab:
        pairs = "\n".join(f"- {src} => {tgt}" for src, tgt in vocab.items())
        sections.append(f"Từ vựng cố định:\n{pairs}")

    examples = style_data.get("examples")
    if isinstance(examples, list) and examples:
        rendered = []
        for ex in examples[:4]:
            if isinstance(ex, dict) and ex.get("chinese") and ex.get("vietnamese"):
                rendered.append(
                    f"- Trung: {ex['chinese']}\n  Việt: {ex['vietnamese']}"
                )
        if rendered:
            sections.append("Ví dụ mẫu:\n" + "\n".join(rendered))
    return "\n\n".join(sections)


def build_general_novel_messages(
    *,
    chapter_id: int,
    style_data: dict[str, Any],
    glossary_context_text: str,
    prev_tail_text: str,
    raw_text: str,
) -> list[dict[str, str]]:
    """Build system + user messages for general-purpose literary LLMs."""
    style_block = _format_style_block(style_data)
    system_prompt = (
        "Bạn là dịch giả văn học Trung-Việt chuyên nghiệp.\n\n"
        f"{style_block}\n\n"
        "YÊU CẦU ĐỊNH DẠNG BẮT BUỘC:\n"
        f"1. Dòng 1 của bản dịch bắt buộc là `# Chương {chapter_id}: <Tiêu đề Hán-Việt>` đầy đủ dấu tiếng Việt.\n"
        "2. Dòng 2 để trống; nội dung bắt đầu từ dòng 3.\n"
        "3. Tuyệt đối KHÔNG sót chữ Hán, KHÔNG chú thích song ngữ, KHÔNG thêm lời bình của dịch giả.\n"
        "4. Tuân thủ nghiêm ngặt bảng glossary và KHÔNG dùng bất kỳ từ nào trong `rejected_aliases`.\n"
        "5. Trả lời theo đúng cấu trúc phân cách thuần văn bản sau:\n"
        f"{TRANSLATION_DELIM}\n"
        f"# Chương {chapter_id}: <Tiêu đề Hán-Việt>\n\n"
        "<Nội dung chương đã dịch>\n"
        f"{GLOSSARY_DELIM}\n"
        "<YAML đề xuất thuật ngữ mới nếu có (hoặc để trống)>\n"
    )

    user_parts = [f"### chapter_id: {chapter_id}"]
    if glossary_context_text.strip():
        user_parts.append(f"### Glossary Context\n```yaml\n{glossary_context_text.strip()}\n```")
    if prev_tail_text.strip():
        user_parts.append(f"### Ngữ cảnh cuối chương trước (prev_tail)\n{prev_tail_text.strip()}")
    user_parts.append(f"### Nguyên tác tiếng Trung\n{raw_text.strip()}")

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def parse_glossary_yaml_proposals(
    raw_yaml: str, *, chapter_id: int = 1
) -> tuple[dict[str, GlossaryTerm], bool]:
    """Parse optional glossary YAML proposals defensively into GlossaryTerm mapping."""
    stripped = raw_yaml.strip()
    if not stripped:
        return {}, False
    fence_match = _FENCE_RE.match(stripped)
    if fence_match:
        stripped = fence_match.group(1).strip()
    if not stripped or stripped in {"{}", "[]", "null", "~"}:
        return {}, False

    try:
        loaded = yaml.safe_load(stripped)
    except yaml.YAMLError:
        return {}, True

    if loaded is None or loaded == {} or loaded == []:
        return {}, False
    if not isinstance(loaded, dict):
        return {}, True

    terms_dict = loaded.get("terms") if isinstance(loaded.get("terms"), dict) else loaded
    proposals: dict[str, GlossaryTerm] = {}
    had_error = False
    for key, val in terms_dict.items():
        if not isinstance(key, str) or not key.strip():
            continue
        if isinstance(val, str) and val.strip():
            proposals[key.strip()] = GlossaryTerm(
                translation=val.strip(),
                category="other",
                source=f"chapter_{chapter_id}_proposal",
            )
            continue
        if isinstance(val, dict) and isinstance(val.get("translation"), str):
            try:
                proposals[key.strip()] = GlossaryTerm(
                    translation=val["translation"].strip(),
                    category=str(val.get("category") or "other"),
                    source=f"chapter_{chapter_id}_proposal",
                    note=val.get("note") if isinstance(val.get("note"), str) else None,
                    narrator_pronoun=(
                        val.get("narrator_pronoun")
                        if isinstance(val.get("narrator_pronoun"), str)
                        else None
                    ),
                    dialogue_pronouns=(
                        val.get("dialogue_pronouns")
                        if isinstance(val.get("dialogue_pronouns"), str)
                        else None
                    ),
                )
            except Exception:
                had_error = True
        else:
            had_error = True
    return proposals, had_error


def parse_general_novel_output(
    raw_output: str, *, chapter_id: int = 1
) -> ParsedGeneralOutput:
    """Strip thinking tags and split translation vs optional glossary YAML."""
    cleaned, thinking_leaked = strip_thinking_blocks(raw_output)
    format_missing = False
    if TRANSLATION_DELIM in cleaned:
        _, after = cleaned.split(TRANSLATION_DELIM, 1)
    else:
        after = cleaned
        format_missing = True

    raw_glossary = ""
    if GLOSSARY_DELIM in after:
        trans_part, raw_glossary = after.split(GLOSSARY_DELIM, 1)
    else:
        trans_part = after

    proposals, yaml_invalid = parse_glossary_yaml_proposals(
        raw_glossary, chapter_id=chapter_id
    )
    return ParsedGeneralOutput(
        translation_text=trans_part.strip(),
        proposals=proposals,
        raw_glossary_yaml=raw_glossary.strip(),
        thinking_leaked=thinking_leaked,
        format_delimiter_missing=format_missing,
        glossary_yaml_invalid=yaml_invalid,
    )


def build_hy_mt_messages(
    *,
    glossary_pairs: list[tuple[str, str]],
    context_snippet: str,
    source_text: str,
    include_header_hint: bool = False,
    chapter_id: int | None = None,
) -> list[dict[str, str]]:
    """Build single user message using Tencent HY-MT terminology + context format."""
    parts: list[str] = []
    if glossary_pairs:
        lines = "\n".join(f"{src} => {tgt}" for src, tgt in glossary_pairs)
        parts.append(f"参考下面的翻译：\n{lines}")
    if context_snippet.strip():
        parts.append(f"参考上文语境（仅用于保持人称和语气连贯，不要翻译上文）：\n{context_snippet.strip()}")

    header_rule = ""
    if include_header_hint and chapter_id is not None:
        header_rule = f"第一行输出标题 `# Chương {chapter_id}: <越南语汉越标题>` 并空一行。"

    parts.append(
        "请将下面的中文仙侠小说文本翻译成流畅、古风、自然的越南语，保留原有分段，"
        "严禁夹杂任何中文字符或注释，只输出越南语译文。"
        f"{header_rule}\n\n{source_text.strip()}"
    )
    return [{"role": "user", "content": "\n\n".join(parts)}]
```

- [ ] **Step 4: Run tests to verify Task 3 passes**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: PASS (8 passed).

- [ ] **Step 5: Commit Task 3**

```powershell
git add tools/local_benchmark/prompts.py tests/test_local_benchmark.py
git commit -m "feat(benchmark): add general_novel and hy_mt_terminology prompt adapters"
```

---

### Task 4: Background Hardware Sampler (`nvidia-smi` + Win32 RAM)

**Files:**
- Create: `tools/local_benchmark/hardware.py`
- Test: `tests/test_local_benchmark.py`

- [ ] **Step 1: Append failing tests for `nvidia-smi` CSV parsing and `HardwareSampler` aggregation**

Append to `tests/test_local_benchmark.py`:

```python
import time as _time

from tools.local_benchmark.hardware import (
    GpuSample,
    HardwareSampler,
    parse_nvidia_smi_csv,
)


def test_parse_nvidia_smi_csv() -> None:
    sample = parse_nvidia_smi_csv("8192, 95, 68\n")
    assert sample == GpuSample(memory_used_mb=8192.0, gpu_util_pct=95.0, temp_c=68.0)
    assert parse_nvidia_smi_csv("invalid line") is None


def test_hardware_sampler_aggregates_peaks_and_baseline() -> None:
    gpu_seq = iter(
        [
            GpuSample(2900.0, 5.0, 40.0),
            GpuSample(8100.0, 80.0, 62.0),
            GpuSample(9400.0, 100.0, 71.0),
        ]
    )
    ram_seq = iter([18.5, 29.0, 31.2])

    def next_gpu() -> GpuSample | None:
        return next(gpu_seq, GpuSample(9400.0, 100.0, 71.0))

    def next_ram() -> float | None:
        return next(ram_seq, 31.2)

    with HardwareSampler(
        interval_seconds=0.01,
        gpu_probe=next_gpu,
        ram_probe=next_ram,
    ) as sampler:
        _time.sleep(0.05)

    metrics = sampler.metrics
    assert metrics.vram_baseline_mb == 2900.0
    assert metrics.vram_peak_mb == 9400.0
    assert metrics.gpu_temp_peak_c == 71.0
    assert metrics.ram_peak_gb == 31.2
    assert metrics.sample_count >= 2
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.local_benchmark.hardware'`.

- [ ] **Step 3: Implement `tools/local_benchmark/hardware.py`**

Create `tools/local_benchmark/hardware.py`:

```python
from __future__ import annotations

from collections.abc import Callable
import ctypes
from dataclasses import dataclass
import subprocess
import sys
import threading


@dataclass(frozen=True)
class GpuSample:
    """Single GPU telemetry snapshot from nvidia-smi."""

    memory_used_mb: float
    gpu_util_pct: float
    temp_c: float


@dataclass
class HardwareMetrics:
    """Aggregated hardware telemetry collected across a benchmark turn."""

    vram_baseline_mb: float | None = None
    vram_peak_mb: float | None = None
    gpu_util_avg_pct: float | None = None
    gpu_temp_peak_c: float | None = None
    ram_peak_gb: float | None = None
    sample_count: int = 0


def parse_nvidia_smi_csv(raw_output: str) -> GpuSample | None:
    """Parse `memory.used,utilization.gpu,temperature.gpu` CSV output."""
    first_line = next((ln.strip() for ln in raw_output.splitlines() if ln.strip()), "")
    if not first_line:
        return None
    parts = [p.strip() for p in first_line.split(",")]
    if len(parts) < 3:
        return None
    try:
        return GpuSample(
            memory_used_mb=float(parts[0]),
            gpu_util_pct=float(parts[1]),
            temp_c=float(parts[2]),
        )
    except ValueError:
        return None


def query_nvidia_smi() -> GpuSample | None:
    """Query GPU VRAM, utilization, and temperature via nvidia-smi."""
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.used,utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return parse_nvidia_smi_csv(proc.stdout)


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def query_system_ram_gb() -> float | None:
    """Return used physical system RAM in GiB via Win32 GlobalMemoryStatusEx."""
    if sys.platform != "win32":
        return None
    try:
        status = _MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        if not ok:
            return None
        used_bytes = status.ullTotalPhys - status.ullAvailPhys
        return round(used_bytes / (1024**3), 2)
    except Exception:
        return None


class HardwareSampler:
    """Background daemon sampler collecting GPU VRAM/util/temp and RAM peaks."""

    def __init__(
        self,
        *,
        interval_seconds: float = 2.0,
        gpu_probe: Callable[[], GpuSample | None] = query_nvidia_smi,
        ram_probe: Callable[[], float | None] = query_system_ram_gb,
    ) -> None:
        self.interval_seconds = interval_seconds
        self._gpu_probe = gpu_probe
        self._ram_probe = ram_probe
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._gpu_samples: list[GpuSample] = []
        self._ram_samples: list[float] = []
        self.metrics = HardwareMetrics()

    def _record_once(self) -> None:
        gpu = self._gpu_probe()
        if gpu is not None:
            self._gpu_samples.append(gpu)
        ram = self._ram_probe()
        if ram is not None:
            self._ram_samples.append(ram)

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            self._record_once()

    def __enter__(self) -> HardwareSampler:
        self._record_once()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        self._record_once()

        sample_count = max(len(self._gpu_samples), len(self._ram_samples))
        if self._gpu_samples:
            self.metrics = HardwareMetrics(
                vram_baseline_mb=round(self._gpu_samples[0].memory_used_mb, 1),
                vram_peak_mb=round(max(s.memory_used_mb for s in self._gpu_samples), 1),
                gpu_util_avg_pct=round(
                    sum(s.gpu_util_pct for s in self._gpu_samples)
                    / len(self._gpu_samples),
                    1,
                ),
                gpu_temp_peak_c=round(max(s.temp_c for s in self._gpu_samples), 1),
                ram_peak_gb=(
                    round(max(self._ram_samples), 2) if self._ram_samples else None
                ),
                sample_count=sample_count,
            )
        else:
            self.metrics = HardwareMetrics(
                ram_peak_gb=(
                    round(max(self._ram_samples), 2) if self._ram_samples else None
                ),
                sample_count=sample_count,
            )
```

- [ ] **Step 4: Run tests to verify Task 4 passes**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: PASS (10 passed).

- [ ] **Step 5: Commit Task 4**

```powershell
git add tools/local_benchmark/hardware.py tests/test_local_benchmark.py
git commit -m "feat(benchmark): add background GPU and RAM hardware sampler"
```

---

### Task 5: Sequential Benchmark Runner (`Ch.4..8`, Real Gates, Pattern-A Fail Fallback & Resume)

**Files:**
- Create: `tools/local_benchmark/runner.py`
- Test: `tests/test_local_benchmark.py`

- [ ] **Step 1: Append failing test for sequential runner (pass branch, fail-fallback branch preserving `prev_tail`, and `--resume`)**

Append to `tests/test_local_benchmark.py`:

```python
from dich_truyen_agent.storage import sha256_file
from tools.local_benchmark.config import ModelSpec
from tools.local_benchmark.lmstudio import CompletionResponse
from tools.local_benchmark.runner import run_benchmark_suite, run_model_benchmark


def _create_mini_source_book(root: Path) -> Path:
    src = root / "mini-kiem-lai"
    (src / "raw").mkdir(parents=True)
    (src / "translations").mkdir(parents=True)
    (src / "reports").mkdir(parents=True)

    chapters = []
    state_chapters = []
    for cid in range(1, 6):
        raw_name = f"{cid:04d}-chuong-{cid:04d}.txt"
        raw_text = (
            f"第{cid}章 测试\n\n"
            + ("陈平安走在泥瓶巷中，抬头望着青天白云，心中思索着未来。" * 8)
        )
        raw_path = src / "raw" / raw_name
        raw_path.write_text(raw_text, encoding="utf-8")

        vi_text = (
            f"# Chương {cid}: Thử Nghiệm {cid}\n\n"
            + (
                "Trần Bình An bước đi trong ngõ Nê Bình, ngẩng đầu nhìn trời xanh mây trắng, "
                "trong lòng suy nghĩ về tương lai phía trước. "
                * 8
            ).strip()
            + "\n"
        )
        vi_path = src / "translations" / raw_name
        vi_path.write_text(vi_text, encoding="utf-8")

        chapters.append(
            {
                "chapter_id": cid,
                "slug": f"chuong-{cid:04d}",
                "source_url": f"https://example.com/{cid}.html",
                "original_title": f"第{cid}章 测试",
                "raw_filename": raw_name,
                "translation_filename": raw_name,
            }
        )
        state_chapters.append(
            {
                "chapter_id": cid,
                "raw": {
                    "status": "completed",
                    "canonical_path": f"raw/{raw_name}",
                    "sha256": sha256_file(raw_path),
                    "updated_at": "2026-12-01T00:00:00Z",
                    "error": None,
                },
                "translation": {
                    "status": "completed",
                    "canonical_path": f"translations/{raw_name}",
                    "sha256": sha256_file(vi_path),
                    "updated_at": "2026-12-01T00:00:00Z",
                    "error": None,
                },
            }
        )

    (src / "book.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "book_slug": "mini-kiem-lai",
                "source_url": "https://example.com/index.html",
                "title": "剑来",
                "author": "烽火戏诸侯",
                "translated_title": "Kiếm Lai",
                "translated_author": "Phong Hỏa Hí Chư Hầu",
                "scope_managed": False,
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (src / "chapters.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": 1, "chapters": chapters},
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (src / "state.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": 1, "chapters": state_chapters},
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (src / "style.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "tien_hiep",
                "description": "Phong cách tiên hiệp",
                "guidelines": ["Dùng hắn"],
                "vocabulary": {},
                "tone": "archaic",
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (src / "glossary.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "terms": {
                    "陈平安": {
                        "translation": "Trần Bình An",
                        "category": "character",
                        "source": "chapter_1_proposal",
                        "is_canonical": True,
                        "narrator_pronoun": "hắn",
                    }
                },
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return src


class _FakeLMClient:
    def __init__(self) -> None:
        self.calls: list[list[dict[str, str]]] = []

    def chat_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        top_p: float,
        max_tokens: int,
        extra_body: dict | None = None,
    ) -> CompletionResponse:
        self.calls.append(messages)
        if len(self.calls) == 1:
            # Ch.4 fails due to stray CJK ideograph -> triggers fallback seeding
            body = (
                "===TRANSLATION===\n"
                "# Chương 4: Bản Nháp Lỗi\n\n"
                + (
                    "Trần Bình An bước đi trong ngõ Nê Bình, ngẩng đầu nhìn 剑 trời xanh. "
                    * 8
                )
            )
        else:
            # Ch.5 passes cleanly and should receive Ch.4 baseline prev_tail
            body = (
                "===TRANSLATION===\n"
                "# Chương 5: Thành Công\n\n"
                + (
                    "Trần Bình An lặng lẽ tiến bước, gió đêm thổi qua mái hiên cũ kỹ trong ngõ Nê Bình. "
                    * 8
                )
                + "\n===GLOSSARY_YAML===\n"
                "泥瓶巷:\n"
                "  translation: ngõ Nê Bình\n"
                "  category: location\n"
            )
        return CompletionResponse(
            content=body,
            wall_seconds=1.5,
            prompt_tokens=300,
            completion_tokens=200,
            decode_tok_per_s=45.0,
            stats_source="lmstudio_stats",
        )


def test_runner_pass_and_fail_fallback_preserves_chain_and_resume(
    tmp_path: Path,
) -> None:
    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=5,
        models=[
            ModelSpec(
                key="fake-model",
                display_name="Fake Model",
                lms_model_id="fake-model",
                adapter="general_novel",
            )
        ],
    )
    fake_client = _FakeLMClient()
    result = run_model_benchmark(
        config=cfg,
        model_spec=cfg.models[0],
        run_id="r1",
        runs_root=runs_root,
        client=fake_client,  # type: ignore[arg-type]
        model_identifier="fake-model",
        sampler_factory=lambda: HardwareSampler(
            interval_seconds=0.01,
            gpu_probe=lambda: GpuSample(3000.0, 50.0, 55.0),
            ram_probe=lambda: 20.0,
        ),
    )
    assert result.status == "completed"
    assert len(result.chapters) == 2
    ch4, ch5 = result.chapters
    assert ch4.attempt_1_passed is False
    assert ch4.escalated_fallback is True
    assert "cjk_residue" in ch4.failure_buckets
    assert (runs_root / "r1" / "fake-model" / "failed_drafts" / "ch4.txt").is_file()

    # Ch.5 prompt must contain baseline Ch.4 text because of Pattern-A fallback
    assert "Trần Bình An bước đi trong ngõ Nê Bình" in fake_client.calls[1][1]["content"]
    assert ch5.attempt_1_passed is True
    assert ch5.escalated_fallback is False
    assert result.attempt_1_pass_count == 1
    assert result.attempt_1_pass_rate == pytest.approx(0.5)
    assert result.new_glossary_terms_accepted == 1

    # Resume skips completed model without calling LM Studio again
    resumed = run_benchmark_suite(
        config=cfg,
        run_id="r1",
        runs_root=runs_root,
        resume=True,
        auto_load=False,
        model_filter=["fake-model"],
        client_factory=lambda _: (_ for _ in ()).throw(
            AssertionError("should not invoke client when resuming completed model")
        ),
    )
    assert len(resumed) == 1
    assert resumed[0].status == "completed"
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.local_benchmark.runner'`.

- [ ] **Step 3: Implement `tools/local_benchmark/runner.py`**

Create `tools/local_benchmark/runner.py`:

```python
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

import httpx
from pydantic import BaseModel, Field
import yaml

from dich_truyen_agent.glossary import validate_staged_glossary_consistency
from dich_truyen_agent.models import (
    BookState,
    ChapterCatalog,
    OperationStatus,
    QAFindingType,
    StageStatus,
)
from dich_truyen_agent.qa import run_qa_check
from dich_truyen_agent.storage import (
    atomic_write_text,
    atomic_write_yaml,
    load_yaml_model,
    sha256_file,
)
from dich_truyen_agent.text_norm import (
    CJK_IDEOGRAPH_RE,
    normalize_cjk_punctuation,
    normalize_staged_chapter_header,
)
from dich_truyen_agent.workspace import (
    next_translation_work_item,
    promote_chapter_translation,
    verify_staged_chapter,
)
from tools.clone_book_benchmark import clone_book_for_benchmark
from tools.local_benchmark.config import (
    DEFAULT_RUNS_ROOT,
    REPO_ROOT,
    BenchmarkConfig,
    ModelSpec,
)
from tools.local_benchmark.hardware import HardwareSampler
from tools.local_benchmark.lmstudio import (
    LMStudioClient,
    SubprocessRunner,
    list_local_models,
    load_model,
    match_local_model,
    unload_all_models,
    wait_for_model_ready,
)
from tools.local_benchmark.prompts import (
    build_general_novel_messages,
    build_hy_mt_messages,
    parse_general_novel_output,
    split_cjk_chunks,
    strip_thinking_blocks,
)


class ChapterBenchmarkRecord(BaseModel):
    """Per-chapter execution facts and gate outcomes."""

    chapter_id: int
    raw_cjk_chars: int = 0
    trans_chars: int = 0
    expansion_ratio: float = 0.0
    baseline_trans_chars: int = 0
    baseline_expansion_ratio: float = 0.0
    wall_seconds: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    decode_tok_per_s: float = 0.0
    stats_source: str = "unavailable"
    chunks_count: int = 1
    thinking_leaked: bool = False
    format_delimiter_missing: bool = False
    glossary_yaml_invalid: bool = False
    cjk_residue_count: int = 0
    glossary_conflict_count: int = 0
    attempt_1_passed: bool = False
    escalated_fallback: bool = False
    failure_buckets: list[str] = Field(default_factory=list)
    error_detail: str | None = None
    vram_baseline_mb: float | None = None
    vram_peak_mb: float | None = None
    gpu_util_avg_pct: float | None = None
    gpu_temp_peak_c: float | None = None
    ram_peak_gb: float | None = None
    output_path: str | None = None
    failed_draft_path: str | None = None


class ModelBenchmarkResult(BaseModel):
    """Aggregated benchmark result saved to benchmark-result.json for one model."""

    run_id: str
    model_key: str
    display_name: str
    lms_model_id: str
    adapter: str
    status: str  # "running" | "completed" | "skipped_missing" | "load_failed"
    started_at: str
    ended_at: str | None = None
    notes: str = ""
    chapters: list[ChapterBenchmarkRecord] = Field(default_factory=list)
    total_chapters: int = 0
    attempt_1_pass_count: int = 0
    attempt_1_pass_rate: float = 0.0
    estimated_agy_quota_savings_pct: float = 0.0
    avg_wall_seconds: float = 0.0
    est_minutes_per_100ch: float = 0.0
    avg_decode_tok_per_s: float = 0.0
    cjk_residue_total: int = 0
    glossary_conflict_count: int = 0
    thinking_leaked_count: int = 0
    avg_expansion_ratio: float = 0.0
    avg_baseline_expansion_ratio: float = 0.0
    new_glossary_terms_accepted: int | None = None
    archaic_modern_pronoun_warnings: int = 0
    curly_quote_warnings: int = 0
    terminal_punct_warnings: int = 0
    vram_baseline_mb: float | None = None
    vram_peak_mb: float | None = None
    gpu_temp_peak_c: float | None = None
    ram_peak_gb: float | None = None
    local_qa_findings: list[dict[str, Any]] = Field(default_factory=list)


def _resolve_source_book(source_book: str) -> Path:
    path = Path(source_book)
    if path.is_absolute():
        return path.resolve()
    return (REPO_ROOT / path).resolve()


def _count_glossary_terms(glossary_path: Path) -> int:
    if not glossary_path.is_file():
        return 0
    data = yaml.safe_load(glossary_path.read_text(encoding="utf-8")) or {}
    terms = data.get("terms") if isinstance(data, dict) else {}
    return len(terms) if isinstance(terms, dict) else 0


def _extract_glossary_pairs(glossary_context_text: str) -> list[tuple[str, str]]:
    if not glossary_context_text.strip():
        return []
    data = yaml.safe_load(glossary_context_text) or {}
    terms = data.get("terms") if isinstance(data, dict) else {}
    pairs: list[tuple[str, str]] = []
    if isinstance(terms, dict):
        for src, info in terms.items():
            if isinstance(info, dict) and isinstance(info.get("translation"), str):
                pairs.append((str(src), info["translation"].strip()))
    return pairs


def _write_result_json(path: Path, result: ModelBenchmarkResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        path,
        json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False),
    )


def _seed_baseline_fallback_chapter(
    ws_root: Path,
    source_book_dir: Path,
    chapter_id: int,
) -> Path:
    """Copy the agy baseline translation for `chapter_id` and seal state.yaml."""
    catalog = load_yaml_model(ws_root / "chapters.yaml", ChapterCatalog)
    entry = next((ch for ch in catalog.chapters if ch.chapter_id == chapter_id), None)
    if entry is None:
        raise ValueError(f"Chapter {chapter_id} missing from catalog in {ws_root}")

    src_trans = source_book_dir / "translations" / entry.translation_filename
    if not src_trans.is_file():
        raise FileNotFoundError(
            f"Baseline agy translation missing for fallback seeding: {src_trans}"
        )

    dst_trans = ws_root / "translations" / entry.translation_filename
    dst_trans.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_trans, dst_trans)
    digest = sha256_file(dst_trans)

    state_path = ws_root / "state.yaml"
    state = load_yaml_model(state_path, BookState)
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    for ch_state in state.chapters:
        if ch_state.chapter_id == chapter_id:
            ch_state.translation.status = StageStatus.COMPLETED
            ch_state.translation.canonical_path = (
                f"translations/{entry.translation_filename}"
            )
            ch_state.translation.sha256 = digest
            ch_state.translation.updated_at = now_iso
            ch_state.translation.error = None
            break
    atomic_write_yaml(state_path, state.model_dump(mode="json"))
    return dst_trans


def _classify_verify_bucket(verify_data: dict[str, Any]) -> str:
    err_kind = str(verify_data.get("error_kind") or "verify_failed")
    if err_kind in {"cjk_residue", "chinese_residue"} or int(
        verify_data.get("cjk_char_count") or 0
    ) > 0:
        return "cjk_residue"
    if err_kind == "bad_header":
        return "bad_header"
    if verify_data.get("length_ratio_ok") is False or err_kind == "length_ratio":
        return "length_ratio"
    return err_kind


def _summarize_model_result(
    result: ModelBenchmarkResult,
    *,
    ws_root: Path,
    glossary_before: int,
) -> None:
    chapters = result.chapters
    total = len(chapters)
    passed = sum(1 for c in chapters if c.attempt_1_passed)
    result.total_chapters = total
    result.attempt_1_pass_count = passed
    result.attempt_1_pass_rate = round(passed / total, 4) if total else 0.0
    result.estimated_agy_quota_savings_pct = round(result.attempt_1_pass_rate * 100.0, 1)

    if chapters:
        result.avg_wall_seconds = round(
            sum(c.wall_seconds for c in chapters) / total, 2
        )
        result.est_minutes_per_100ch = round(result.avg_wall_seconds * 100.0 / 60.0, 1)
        tps_vals = [c.decode_tok_per_s for c in chapters if c.decode_tok_per_s > 0]
        result.avg_decode_tok_per_s = (
            round(sum(tps_vals) / len(tps_vals), 2) if tps_vals else 0.0
        )
        result.cjk_residue_total = sum(c.cjk_residue_count for c in chapters)
        result.glossary_conflict_count = sum(
            c.glossary_conflict_count for c in chapters
        )
        result.thinking_leaked_count = sum(1 for c in chapters if c.thinking_leaked)
        result.avg_expansion_ratio = round(
            sum(c.expansion_ratio for c in chapters) / total, 2
        )
        result.avg_baseline_expansion_ratio = round(
            sum(c.baseline_expansion_ratio for c in chapters) / total, 2
        )
        vram_base = [
            c.vram_baseline_mb for c in chapters if c.vram_baseline_mb is not None
        ]
        vram_peaks = [c.vram_peak_mb for c in chapters if c.vram_peak_mb is not None]
        temps = [c.gpu_temp_peak_c for c in chapters if c.gpu_temp_peak_c is not None]
        rams = [c.ram_peak_gb for c in chapters if c.ram_peak_gb is not None]
        result.vram_baseline_mb = vram_base[0] if vram_base else None
        result.vram_peak_mb = max(vram_peaks) if vram_peaks else None
        result.gpu_temp_peak_c = max(temps) if temps else None
        result.ram_peak_gb = max(rams) if rams else None

    if result.adapter == "hy_mt_terminology":
        result.new_glossary_terms_accepted = None
    else:
        glossary_after = _count_glossary_terms(ws_root / "glossary.yaml")
        result.new_glossary_terms_accepted = max(0, glossary_after - glossary_before)

    local_chapter_ids = {c.chapter_id for c in chapters if c.attempt_1_passed}
    qa_report = run_qa_check(ws_root)
    pronoun_warn = 0
    curly_warn = 0
    punct_warn = 0
    local_findings: list[dict[str, Any]] = []
    for finding in qa_report.findings:
        if finding.chapter_id not in local_chapter_ids:
            continue
        msg_low = finding.message.lower()
        local_findings.append(finding.model_dump(mode="json"))
        if finding.finding_type is QAFindingType.STYLE and (
            "pronoun" in msg_low or "đại từ" in msg_low
        ):
            pronoun_warn += 1
        elif "quote" in msg_low or "ngoặc kép" in msg_low:
            curly_warn += 1
        elif "punctuation" in msg_low or "dấu" in msg_low or "terminal" in msg_low:
            punct_warn += 1
    result.archaic_modern_pronoun_warnings = pronoun_warn
    result.curly_quote_warnings = curly_warn
    result.terminal_punct_warnings = punct_warn
    result.local_qa_findings = local_findings


def run_model_benchmark(
    *,
    config: BenchmarkConfig,
    model_spec: ModelSpec,
    run_id: str,
    runs_root: Path = DEFAULT_RUNS_ROOT,
    client: LMStudioClient,
    model_identifier: str,
    sampler_factory: Callable[[], HardwareSampler] = HardwareSampler,
) -> ModelBenchmarkResult:
    """Clone isolated workspace and run sequential Attempt-1 benchmark for one model."""
    source_book_dir = _resolve_source_book(config.source_book)
    model_dir = runs_root / run_id / model_spec.key
    ws_root = model_dir / "workspace"
    failed_dir = model_dir / "failed_drafts"
    result_path = model_dir / "benchmark-result.json"

    clone_book_for_benchmark(
        source_dir=source_book_dir,
        target_dir=ws_root,
        new_slug=f"{model_spec.key}-bench",
        reset_glossary=False,
        start_chapter=config.start_chapter,
        end_chapter=config.end_chapter,
    )
    glossary_before = _count_glossary_terms(ws_root / "glossary.yaml")
    catalog = load_yaml_model(ws_root / "chapters.yaml", ChapterCatalog)
    catalog_by_id = {ch.chapter_id: ch for ch in catalog.chapters}

    result = ModelBenchmarkResult(
        run_id=run_id,
        model_key=model_spec.key,
        display_name=model_spec.display_name,
        lms_model_id=model_spec.lms_model_id,
        adapter=model_spec.adapter,
        status="running",
        started_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        notes=model_spec.notes,
    )
    _write_result_json(result_path, result)

    for chapter_id in range(config.start_chapter, config.end_chapter + 1):
        work_item = next_translation_work_item(ws_root, include_glossary_context=True)
        if work_item.status is not OperationStatus.OK:
            raise RuntimeError(
                f"Failed to prepare work item for chapter {chapter_id}: {work_item.reason}"
            )
        payload = work_item.data
        raw_path = Path(payload["raw_path"])
        style_path = Path(payload["style_path"])
        gctx_path = (
            Path(payload["glossary_context_path"])
            if payload.get("glossary_context_path")
            else None
        )
        prev_tail_path = (
            Path(payload["prev_tail_path"]) if payload.get("prev_tail_path") else None
        )
        staged_txt = Path(payload["staged_txt"])
        staged_yaml = Path(payload["staged_yaml"])

        raw_text = raw_path.read_text(encoding="utf-8")
        raw_cjk_chars = len(CJK_IDEOGRAPH_RE.findall(raw_text))
        style_data = yaml.safe_load(style_path.read_text(encoding="utf-8")) or {}
        gctx_text = (
            gctx_path.read_text(encoding="utf-8")
            if gctx_path and gctx_path.is_file()
            else ""
        )
        prev_tail_text = (
            prev_tail_path.read_text(encoding="utf-8")
            if prev_tail_path and prev_tail_path.is_file()
            else ""
        )

        entry = catalog_by_id[chapter_id]
        baseline_file = source_book_dir / "translations" / entry.translation_filename
        baseline_chars = (
            len(baseline_file.read_text(encoding="utf-8"))
            if baseline_file.is_file()
            else 0
        )

        record = ChapterBenchmarkRecord(
            chapter_id=chapter_id,
            raw_cjk_chars=raw_cjk_chars,
            baseline_trans_chars=baseline_chars,
            baseline_expansion_ratio=round(baseline_chars / max(raw_cjk_chars, 1), 2),
        )

        proposals: dict[str, Any] = {}
        try:
            with sampler_factory() as sampler:
                if model_spec.adapter == "hy_mt_terminology":
                    glossary_pairs = _extract_glossary_pairs(gctx_text)
                    chunks = split_cjk_chunks(
                        raw_text, max_cjk=model_spec.chunk_max_cjk or 2500
                    )
                    translated_chunks: list[str] = []
                    total_wall = 0.0
                    total_prompt_tok = 0
                    total_comp_tok = 0
                    tps_samples: list[float] = []
                    last_context = prev_tail_text[-800:]
                    stats_source = "unavailable"
                    for idx, chunk in enumerate(chunks):
                        messages = build_hy_mt_messages(
                            glossary_pairs=glossary_pairs,
                            context_snippet=last_context,
                            source_text=chunk,
                            include_header_hint=(idx == 0),
                            chapter_id=chapter_id,
                        )
                        resp = client.chat_completion(
                            model=model_identifier,
                            messages=messages,
                            temperature=model_spec.temperature,
                            top_p=model_spec.top_p,
                            max_tokens=model_spec.max_tokens,
                            extra_body=model_spec.extra_body,
                        )
                        cleaned_chunk, leaked = strip_thinking_blocks(resp.content)
                        record.thinking_leaked = record.thinking_leaked or leaked
                        translated_chunks.append(cleaned_chunk)
                        last_context = cleaned_chunk[-400:]
                        total_wall += resp.wall_seconds
                        total_prompt_tok += resp.prompt_tokens
                        total_comp_tok += resp.completion_tokens
                        stats_source = resp.stats_source
                        if resp.decode_tok_per_s > 0:
                            tps_samples.append(resp.decode_tok_per_s)
                    trans_text = "\n\n".join(translated_chunks)
                    record.chunks_count = len(chunks)
                    record.wall_seconds = round(total_wall, 3)
                    record.prompt_tokens = total_prompt_tok
                    record.completion_tokens = total_comp_tok
                    record.decode_tok_per_s = (
                        round(sum(tps_samples) / len(tps_samples), 2)
                        if tps_samples
                        else 0.0
                    )
                    record.stats_source = stats_source
                else:
                    messages = build_general_novel_messages(
                        chapter_id=chapter_id,
                        style_data=style_data,
                        glossary_context_text=gctx_text,
                        prev_tail_text=prev_tail_text,
                        raw_text=raw_text,
                    )
                    resp = client.chat_completion(
                        model=model_identifier,
                        messages=messages,
                        temperature=model_spec.temperature,
                        top_p=model_spec.top_p,
                        max_tokens=model_spec.max_tokens,
                        extra_body=model_spec.extra_body,
                    )
                    parsed = parse_general_novel_output(
                        resp.content, chapter_id=chapter_id
                    )
                    trans_text = parsed.translation_text
                    proposals = parsed.proposals
                    record.thinking_leaked = parsed.thinking_leaked
                    record.format_delimiter_missing = parsed.format_delimiter_missing
                    record.glossary_yaml_invalid = parsed.glossary_yaml_invalid
                    record.wall_seconds = resp.wall_seconds
                    record.prompt_tokens = resp.prompt_tokens
                    record.completion_tokens = resp.completion_tokens
                    record.decode_tok_per_s = resp.decode_tok_per_s
                    record.stats_source = resp.stats_source

            hw = sampler.metrics
            record.vram_baseline_mb = hw.vram_baseline_mb
            record.vram_peak_mb = hw.vram_peak_mb
            record.gpu_util_avg_pct = hw.gpu_util_avg_pct
            record.gpu_temp_peak_c = hw.gpu_temp_peak_c
            record.ram_peak_gb = hw.ram_peak_gb

            normalized = normalize_staged_chapter_header(
                normalize_cjk_punctuation(trans_text), chapter_id
            )
            record.trans_chars = len(normalized)
            record.expansion_ratio = round(
                record.trans_chars / max(raw_cjk_chars, 1), 2
            )
            record.cjk_residue_count = len(CJK_IDEOGRAPH_RE.findall(normalized))

            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(staged_txt, normalized)
            staged_yaml_arg: Path | None = None
            if proposals:
                yaml_payload = {
                    term: info.model_dump(exclude_none=True)
                    for term, info in proposals.items()
                }
                atomic_write_yaml(staged_yaml, yaml_payload)
                staged_yaml_arg = staged_yaml

            verify_res = verify_staged_chapter(
                ws_root, chapter_id, staged_txt_path=staged_txt
            )
            glossary_res = validate_staged_glossary_consistency(
                ws_root, chapter_id, proposals, normalized, raw_path
            )

            buckets: list[str] = []
            reasons: list[str] = []
            if verify_res.status is not OperationStatus.OK:
                buckets.append(_classify_verify_bucket(verify_res.data))
                reasons.append(verify_res.reason)
            if glossary_res.status is not OperationStatus.OK:
                g_data = glossary_res.data or {}
                conflict_count = len(g_data.get("proposal_conflicts") or []) + len(
                    g_data.get("rejected_alias_usages") or []
                )
                record.glossary_conflict_count = conflict_count
                buckets.append(str(g_data.get("error_kind") or "glossary_conflict"))
                reasons.append(glossary_res.reason)

            if not buckets:
                promote_res = promote_chapter_translation(
                    ws_root,
                    chapter_id,
                    staged_txt_path=staged_txt,
                    staged_yaml_path=staged_yaml_arg,
                )
                if promote_res.status is OperationStatus.OK:
                    record.attempt_1_passed = True
                    record.output_path = str(
                        (ws_root / "translations" / entry.translation_filename).resolve()
                    )
                else:
                    buckets.append("promote_failed")
                    reasons.append(promote_res.reason)

            if not record.attempt_1_passed:
                record.escalated_fallback = True
                record.failure_buckets = buckets
                record.error_detail = " | ".join(reasons)
                failed_dir.mkdir(parents=True, exist_ok=True)
                draft_path = failed_dir / f"ch{chapter_id}.txt"
                atomic_write_text(draft_path, normalized)
                record.failed_draft_path = str(draft_path.resolve())
                _seed_baseline_fallback_chapter(ws_root, source_book_dir, chapter_id)

        except httpx.TimeoutException as exc:
            record.escalated_fallback = True
            record.failure_buckets = ["timeout"]
            record.error_detail = str(exc)
            _seed_baseline_fallback_chapter(ws_root, source_book_dir, chapter_id)
        except Exception as exc:
            record.escalated_fallback = True
            record.failure_buckets = ["runtime_error"]
            record.error_detail = f"{type(exc).__name__}: {exc}"
            _seed_baseline_fallback_chapter(ws_root, source_book_dir, chapter_id)

        result.chapters.append(record)
        _write_result_json(result_path, result)

    _summarize_model_result(result, ws_root=ws_root, glossary_before=glossary_before)
    result.status = "completed"
    result.ended_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    _write_result_json(result_path, result)
    return result


def run_benchmark_suite(
    *,
    config: BenchmarkConfig,
    run_id: str,
    runs_root: Path = DEFAULT_RUNS_ROOT,
    model_filter: list[str] | None = None,
    auto_load: bool = True,
    resume: bool = False,
    lms_runner: SubprocessRunner = subprocess.run,
    client_factory: Callable[[str], LMStudioClient] = LMStudioClient,
) -> list[ModelBenchmarkResult]:
    """Run benchmark across selected models with optional auto-load and resume."""
    selected = config.models
    if model_filter:
        wanted = set(model_filter)
        selected = [m for m in config.models if m.key in wanted]
        missing_keys = wanted - {m.key for m in selected}
        if missing_keys:
            raise ValueError(f"Unknown model key(s): {sorted(missing_keys)}")

    if not auto_load and len(selected) != 1:
        raise ValueError("--no-auto-load requires selecting exactly 1 model via --models")

    installed = list_local_models(runner=lms_runner) if auto_load else []
    results: list[ModelBenchmarkResult] = []
    try:
        for spec in selected:
            result_path = runs_root / run_id / spec.key / "benchmark-result.json"
            if resume and result_path.is_file():
                existing = ModelBenchmarkResult.model_validate_json(
                    result_path.read_text(encoding="utf-8")
                )
                if existing.status == "completed":
                    results.append(existing)
                    continue

            if auto_load:
                matched_id = match_local_model(spec.lms_model_id, installed)
                if matched_id is None:
                    skipped = ModelBenchmarkResult(
                        run_id=run_id,
                        model_key=spec.key,
                        display_name=spec.display_name,
                        lms_model_id=spec.lms_model_id,
                        adapter=spec.adapter,
                        status="skipped_missing",
                        started_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        ended_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        notes=f"Model '{spec.lms_model_id}' not found in `lms ls`.",
                    )
                    _write_result_json(result_path, skipped)
                    results.append(skipped)
                    continue

                unload_all_models(runner=lms_runner)
                try:
                    load_model(
                        matched_id,
                        context_length=spec.context_length,
                        gpu_offload=spec.gpu_offload,
                        identifier=spec.key,
                        runner=lms_runner,
                    )
                except Exception as exc:
                    failed = ModelBenchmarkResult(
                        run_id=run_id,
                        model_key=spec.key,
                        display_name=spec.display_name,
                        lms_model_id=spec.lms_model_id,
                        adapter=spec.adapter,
                        status="load_failed",
                        started_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        ended_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        notes=f"lms load failed: {exc}",
                    )
                    _write_result_json(result_path, failed)
                    results.append(failed)
                    continue

                with client_factory(config.lm_studio_base_url) as client:
                    ready = wait_for_model_ready(
                        client,
                        spec.key,
                        timeout_seconds=config.load_timeout_seconds,
                    )
                    if not ready:
                        failed = ModelBenchmarkResult(
                            run_id=run_id,
                            model_key=spec.key,
                            display_name=spec.display_name,
                            lms_model_id=spec.lms_model_id,
                            adapter=spec.adapter,
                            status="load_failed",
                            started_at=datetime.now(UTC)
                            .isoformat()
                            .replace("+00:00", "Z"),
                            ended_at=datetime.now(UTC)
                            .isoformat()
                            .replace("+00:00", "Z"),
                            notes=f"Timed out waiting for '{spec.key}' at /v1/models.",
                        )
                        _write_result_json(result_path, failed)
                        results.append(failed)
                        continue
                    res = run_model_benchmark(
                        config=config,
                        model_spec=spec,
                        run_id=run_id,
                        runs_root=runs_root,
                        client=client,
                        model_identifier=spec.key,
                    )
                    results.append(res)
            else:
                with client_factory(config.lm_studio_base_url) as client:
                    loaded = client.list_loaded_models()
                    if not loaded:
                        raise RuntimeError(
                            "No model is currently loaded in LM Studio for --no-auto-load."
                        )
                    active_id = spec.key if spec.key in loaded else loaded[0]
                    res = run_model_benchmark(
                        config=config,
                        model_spec=spec,
                        run_id=run_id,
                        runs_root=runs_root,
                        client=client,
                        model_identifier=active_id,
                    )
                    results.append(res)
    finally:
        if auto_load:
            unload_all_models(runner=lms_runner)
    return results
```

- [ ] **Step 4: Run tests to verify Task 5 passes**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: PASS (11 passed).

- [ ] **Step 5: Commit Task 5**

```powershell
git add tools/local_benchmark/runner.py tests/test_local_benchmark.py
git commit -m "feat(benchmark): add sequential Ch.4..8 runner with real gates and baseline fallback"
```

---

### Task 6: Excerpt Extraction, Blind Judge Bundle, Opt-in `agy` Judge & Markdown Report

**Files:**
- Create: `tools/local_benchmark/report.py`
- Test: `tests/test_local_benchmark.py`

- [ ] **Step 1: Append failing tests for excerpts, blind-judge shuffle/decode, decision gate order, and Markdown report**

Append to `tests/test_local_benchmark.py`:

```python
from tools.local_benchmark.report import (
    compute_weighted_score,
    evaluate_decision_gate,
    extract_parallel_excerpts,
    generate_markdown_report,
    prepare_blind_judge_bundle,
)


def test_extract_parallel_excerpts_and_blind_judge_roundtrip(tmp_path: Path) -> None:
    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=5,
        models=[
            ModelSpec(
                key="m-alpha",
                display_name="Model Alpha",
                lms_model_id="m-alpha",
                adapter="general_novel",
            )
        ],
    )
    fake_client = _FakeLMClient()
    run_model_benchmark(
        config=cfg,
        model_spec=cfg.models[0],
        run_id="r2",
        runs_root=runs_root,
        client=fake_client,  # type: ignore[arg-type]
        model_identifier="m-alpha",
        sampler_factory=lambda: HardwareSampler(
            interval_seconds=0.01,
            gpu_probe=lambda: GpuSample(3000.0, 40.0, 50.0),
            ram_probe=lambda: 18.0,
        ),
    )

    excerpts_path = extract_parallel_excerpts(
        config=cfg, run_id="r2", runs_root=runs_root
    )
    assert excerpts_path.is_file()
    excerpts_md = excerpts_path.read_text(encoding="utf-8")
    assert "agy_baseline" in excerpts_md
    assert "m-alpha" in excerpts_md
    assert "[FAILED-DRAFT]" in excerpts_md

    blind_dir_1 = prepare_blind_judge_bundle(
        config=cfg, run_id="r2", runs_root=runs_root, seed=20261224
    )
    key_1 = json.loads((blind_dir_1 / "blind-key.json").read_text(encoding="utf-8"))
    blind_dir_2 = prepare_blind_judge_bundle(
        config=cfg, run_id="r2", runs_root=runs_root, seed=20261224
    )
    key_2 = json.loads((blind_dir_2 / "blind-key.json").read_text(encoding="utf-8"))
    assert key_1 == key_2
    assert set(key_1["mapping"].values()) == {"agy_baseline", "m-alpha"}
    assert (blind_dir_1 / "judge-prompt.md").is_file()
    assert (blind_dir_1 / "candidate_A.md").is_file()
    assert (blind_dir_1 / "candidate_B.md").is_file()


def test_decision_gate_order_and_markdown_report(tmp_path: Path) -> None:
    score = compute_weighted_score(
        {
            "semantic_fidelity": 8,
            "vietnamese_fluency": 8,
            "xianxia_register": 8,
            "pronoun_consistency": 8,
            "grammar_typography": 8,
        }
    )
    assert score == pytest.approx(8.0)

    # REJECT takes precedence over PASS/CONDITIONAL
    assert evaluate_decision_gate(
        attempt_1_pass_rate=0.4, avg_wall_seconds=50.0, blind_score=9.0, delta_vs_agy=0.0
    ) == "REJECT"
    assert evaluate_decision_gate(
        attempt_1_pass_rate=1.0, avg_wall_seconds=50.0, blind_score=7.0, delta_vs_agy=1.8
    ) == "REJECT"
    assert evaluate_decision_gate(
        attempt_1_pass_rate=0.8, avg_wall_seconds=120.0, blind_score=7.8, delta_vs_agy=0.7
    ) == "PASS"
    assert evaluate_decision_gate(
        attempt_1_pass_rate=0.8, avg_wall_seconds=300.0, blind_score=7.8, delta_vs_agy=0.7
    ) == "CONDITIONAL"
    assert evaluate_decision_gate(
        attempt_1_pass_rate=0.8, avg_wall_seconds=120.0, blind_score=None, delta_vs_agy=None
    ) == "PENDING_BLIND_JUDGE"

    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    cfg = BenchmarkConfig(
        source_book=str(src),
        start_chapter=4,
        end_chapter=5,
        models=[
            ModelSpec(
                key="m-alpha",
                display_name="Model Alpha",
                lms_model_id="m-alpha",
                adapter="general_novel",
            )
        ],
    )
    run_model_benchmark(
        config=cfg,
        model_spec=cfg.models[0],
        run_id="r3",
        runs_root=runs_root,
        client=_FakeLMClient(),  # type: ignore[arg-type]
        model_identifier="m-alpha",
        sampler_factory=lambda: HardwareSampler(
            interval_seconds=0.01,
            gpu_probe=lambda: GpuSample(3000.0, 40.0, 50.0),
            ram_probe=lambda: 18.0,
        ),
    )
    blind_dir = prepare_blind_judge_bundle(
        config=cfg, run_id="r3", runs_root=runs_root, seed=42
    )
    mapping = json.loads((blind_dir / "blind-key.json").read_text(encoding="utf-8"))[
        "mapping"
    ]
    scores_payload = {"scores": {}}
    for label, name in mapping.items():
        val = 9 if name == "agy_baseline" else 8
        scores_payload["scores"][label] = {
            "semantic_fidelity": val,
            "vietnamese_fluency": val,
            "xianxia_register": val,
            "pronoun_consistency": val,
            "grammar_typography": val,
            "comment": "Good flow",
        }
    (blind_dir / "blind-scores.json").write_text(
        json.dumps(scores_payload, ensure_ascii=False), encoding="utf-8"
    )
    out_md = tmp_path / "report.md"
    generate_markdown_report(
        config=cfg, run_id="r3", runs_root=runs_root, output_path=out_md
    )
    content = out_md.read_text(encoding="utf-8")
    assert "Model Alpha" in content
    assert "8.00" in content
    assert "9.00" in content
    assert "REJECT" in content  # 1/2 = 50% < 60%
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.local_benchmark.report'`.

- [ ] **Step 3: Implement `tools/local_benchmark/report.py`**

Create `tools/local_benchmark/report.py`:

```python
from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
import random
import re
import string
from typing import Any

from dich_truyen_agent.models import ChapterCatalog
from dich_truyen_agent.orchestrator.runners.agy import AgyRunner
from dich_truyen_agent.storage import atomic_write_text, load_yaml_model
from tools.local_benchmark.config import DEFAULT_RUNS_ROOT, REPO_ROOT, BenchmarkConfig
from tools.local_benchmark.runner import ModelBenchmarkResult

RUBRIC_WEIGHTS: dict[str, float] = {
    "semantic_fidelity": 0.25,
    "vietnamese_fluency": 0.25,
    "xianxia_register": 0.20,
    "pronoun_consistency": 0.15,
    "grammar_typography": 0.15,
}

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*\r?\n?(.*?)\r?\n?```", re.DOTALL | re.IGNORECASE)
_QUOTE_RE = re.compile(r'[“"「『]')


def compute_weighted_score(criteria: dict[str, Any]) -> float:
    """Compute weighted 1..10 score using the 5-criterion rubric."""
    total = 0.0
    for key, weight in RUBRIC_WEIGHTS.items():
        total += float(criteria.get(key) or 0.0) * weight
    return round(total, 2)


def evaluate_decision_gate(
    *,
    attempt_1_pass_rate: float,
    avg_wall_seconds: float,
    blind_score: float | None,
    delta_vs_agy: float | None,
) -> str:
    """Deterministic decision gate: evaluate REJECT first, then PASS, else CONDITIONAL."""
    if blind_score is None or delta_vs_agy is None:
        return "PENDING_BLIND_JUDGE"
    if attempt_1_pass_rate < 0.60 or delta_vs_agy > 1.5:
        return "REJECT"
    if (
        attempt_1_pass_rate >= 0.80
        and blind_score >= 7.5
        and delta_vs_agy <= 1.0
        and avg_wall_seconds <= 240.0
    ):
        return "PASS"
    return "CONDITIONAL"


def _load_results(run_dir: Path) -> list[ModelBenchmarkResult]:
    results: list[ModelBenchmarkResult] = []
    if not run_dir.is_dir():
        return results
    for child in sorted(run_dir.iterdir()):
        res_file = child / "benchmark-result.json"
        if res_file.is_file():
            results.append(
                ModelBenchmarkResult.model_validate_json(
                    res_file.read_text(encoding="utf-8")
                )
            )
    return results


def _split_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]


def _pick_excerpt_window(paragraphs: list[str], mode: str) -> tuple[int, int]:
    if not paragraphs:
        return (0, 0)
    if mode == "opening":
        return (0, min(5, len(paragraphs)))
    win = min(6, len(paragraphs))
    best_start = 0
    best_score = -1
    for start in range(0, len(paragraphs) - win + 1):
        window = paragraphs[start : start + win]
        joined = "\n\n".join(window)
        if mode == "dialogue":
            score = len(_QUOTE_RE.findall(joined))
        else:
            score = len(joined)
        if score > best_score:
            best_score = score
            best_start = start
    return (best_start, best_start + win)


def _read_candidate_chapter(
    result: ModelBenchmarkResult,
    chapter_id: int,
) -> tuple[str, bool]:
    rec = next((c for c in result.chapters if c.chapter_id == chapter_id), None)
    if rec is None:
        return "", False
    if rec.attempt_1_passed and rec.output_path and Path(rec.output_path).is_file():
        return Path(rec.output_path).read_text(encoding="utf-8"), False
    if rec.failed_draft_path and Path(rec.failed_draft_path).is_file():
        return Path(rec.failed_draft_path).read_text(encoding="utf-8"), True
    return "", False


def _select_excerpt_specs(
    config: BenchmarkConfig,
) -> list[tuple[str, int, str]]:
    available = list(range(config.start_chapter, config.end_chapter + 1))
    ch_open = available[0]
    ch_dialogue = 6 if 6 in available else available[min(1, len(available) - 1)]
    ch_action = 7 if 7 in available else available[-1]
    return [
        ("Mở chương / Tả cảnh", ch_open, "opening"),
        ("Hội thoại / Xưng hô", ch_dialogue, "dialogue"),
        ("Hành động / Cao trào", ch_action, "action"),
    ]


def _collect_excerpts_data(
    *,
    config: BenchmarkConfig,
    run_id: str,
    runs_root: Path,
) -> tuple[list[dict[str, Any]], list[ModelBenchmarkResult]]:
    source_dir = Path(config.source_book)
    if not source_dir.is_absolute():
        source_dir = (REPO_ROOT / source_dir).resolve()
    catalog = load_yaml_model(source_dir / "chapters.yaml", ChapterCatalog)
    by_id = {ch.chapter_id: ch for ch in catalog.chapters}
    results = [
        r for r in _load_results(runs_root / run_id) if r.status == "completed"
    ]

    excerpts: list[dict[str, Any]] = []
    for label, ch_id, mode in _select_excerpt_specs(config):
        entry = by_id[ch_id]
        raw_paras = _split_paragraphs(
            (source_dir / "raw" / entry.raw_filename).read_text(encoding="utf-8")
        )
        base_paras = _split_paragraphs(
            (source_dir / "translations" / entry.translation_filename).read_text(
                encoding="utf-8"
            )
        )
        start, end = _pick_excerpt_window(base_paras, mode)
        raw_start, raw_end = _pick_excerpt_window(raw_paras, mode)
        cand_texts: dict[str, str] = {
            "agy_baseline": "\n\n".join(base_paras[start:end])
        }
        for res in results:
            text, is_failed = _read_candidate_chapter(res, ch_id)
            paras = _split_paragraphs(text)
            excerpt = "\n\n".join(paras[start:end]) if paras else "(trống)"
            if is_failed:
                excerpt = f"[FAILED-DRAFT]\n{excerpt}"
            cand_texts[res.model_key] = excerpt
        excerpts.append(
            {
                "label": label,
                "chapter_id": ch_id,
                "mode": mode,
                "raw": "\n\n".join(raw_paras[raw_start:raw_end]),
                "candidates": cand_texts,
            }
        )
    return excerpts, results


def extract_parallel_excerpts(
    *,
    config: BenchmarkConfig,
    run_id: str,
    runs_root: Path = DEFAULT_RUNS_ROOT,
) -> Path:
    """Write 3 parallel representative excerpts to `.tmp/local-benchmark/<run_id>/excerpts.md`."""
    excerpts, _ = _collect_excerpts_data(
        config=config, run_id=run_id, runs_root=runs_root
    )
    lines = [f"# Parallel Excerpts — Run `{run_id}`", ""]
    for idx, ex in enumerate(excerpts, start=1):
        lines.append(f"## Excerpt {idx}: {ex['label']} (`Ch.{ex['chapter_id']}`)")
        lines.append("")
        lines.append("### Raw (Chinese)")
        lines.append("")
        lines.append(ex["raw"])
        lines.append("")
        for key, text in ex["candidates"].items():
            lines.append(f"### `{key}`")
            lines.append("")
            lines.append(text)
            lines.append("")
    out_path = runs_root / run_id / "excerpts.md"
    atomic_write_text(out_path, "\n".join(lines).strip() + "\n")
    return out_path


def prepare_blind_judge_bundle(
    *,
    config: BenchmarkConfig,
    run_id: str,
    runs_root: Path = DEFAULT_RUNS_ROOT,
    seed: int = 20261224,
) -> Path:
    """Create anonymized Candidate A..F files, blind-key.json, and judge-prompt.md."""
    excerpts, results = _collect_excerpts_data(
        config=config, run_id=run_id, runs_root=runs_root
    )
    blind_dir = runs_root / run_id / "blind-judge"
    blind_dir.mkdir(parents=True, exist_ok=True)

    names = ["agy_baseline"] + [r.model_key for r in results]
    rng = random.Random(seed)
    rng.shuffle(names)

    mapping: dict[str, str] = {}
    for idx, name in enumerate(names):
        label = string.ascii_uppercase[idx]
        mapping[label] = name
        cand_lines = [f"# Candidate {label}", ""]
        for ex_idx, ex in enumerate(excerpts, start=1):
            cand_lines.append(f"## Excerpt {ex_idx}: {ex['label']} (`Ch.{ex['chapter_id']}`)")
            cand_lines.append("")
            cand_lines.append(ex["candidates"].get(name, "(thiếu dữ liệu)"))
            cand_lines.append("")
        atomic_write_text(
            blind_dir / f"candidate_{label}.md",
            "\n".join(cand_lines).strip() + "\n",
        )

    atomic_write_text(
        blind_dir / "raw_excerpts.md",
        "\n\n".join(
            f"## Excerpt {i}: {ex['label']} (`Ch.{ex['chapter_id']}`)\n\n{ex['raw']}"
            for i, ex in enumerate(excerpts, start=1)
        )
        + "\n",
    )
    atomic_write_text(
        blind_dir / "blind-key.json",
        json.dumps({"seed": seed, "mapping": mapping}, indent=2, ensure_ascii=False),
    )

    labels = list(mapping.keys())
    prompt_lines = [
        "Bạn là chuyên gia thẩm định bản dịch tiểu thuyết tiên hiệp Trung-Việt độc lập.",
        "Hãy đọc `raw_excerpts.md` và tất cả các file ẩn danh: "
        + ", ".join(f"`candidate_{lbl}.md`" for lbl in labels)
        + ".",
        "Chấm điểm MỖI ứng viên theo thang 1-10 cho 5 tiêu chí:",
        "- `semantic_fidelity` (25%): độ chính xác ngữ nghĩa, không bỏ sót/bịa đặt.",
        "- `vietnamese_fluency` (25%): độ mượt, tự nhiên tiếng Việt.",
        "- `xianxia_register` (20%): sắc thái cổ phong tiên hiệp.",
        "- `pronoun_consistency` (15%): nhất quán xưng hô, không lọt đại từ hiện đại.",
        "- `grammar_typography` (15%): ngữ pháp, chính tả, dấu câu.",
        "",
        "Chỉ trả về DUY NHẤT một khối JSON hợp lệ theo schema:",
        "```json",
        json.dumps(
            {
                "scores": {
                    lbl: {
                        "semantic_fidelity": 0,
                        "vietnamese_fluency": 0,
                        "xianxia_register": 0,
                        "pronoun_consistency": 0,
                        "grammar_typography": 0,
                        "comment": "nhận xét ngắn",
                    }
                    for lbl in labels
                }
            },
            indent=2,
            ensure_ascii=False,
        ),
        "```",
    ]
    atomic_write_text(blind_dir / "judge-prompt.md", "\n".join(prompt_lines) + "\n")
    return blind_dir


def run_blind_judge(
    *,
    run_id: str,
    runs_root: Path = DEFAULT_RUNS_ROOT,
    judge_model: str = "gemini-4-neon-medium",
    runner: AgyRunner | None = None,
) -> Path:
    """Opt-in call to `agy` to score the anonymized blind-judge bundle."""
    blind_dir = runs_root / run_id / "blind-judge"
    prompt_path = blind_dir / "judge-prompt.md"
    if not prompt_path.is_file():
        raise FileNotFoundError(
            f"Blind judge bundle missing ({prompt_path}). Run `report --prepare-blind-judge` first."
        )
    agy = runner or AgyRunner()
    prompt = prompt_path.read_text(encoding="utf-8")
    res = agy.run_phase(
        phase="blind_judge",
        workspace=blind_dir,
        prompt=prompt,
        model=judge_model,
    )
    raw_out = (
        res.stdout_path.read_text(encoding="utf-8")
        if res.stdout_path.is_file()
        else ""
    )
    match = _FENCED_JSON_RE.search(raw_out)
    json_text = match.group(1).strip() if match else raw_out.strip()
    parsed = json.loads(json_text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("scores"), dict):
        raise ValueError("Judge output JSON missing top-level 'scores' object.")
    scores_path = blind_dir / "blind-scores.json"
    atomic_write_text(
        scores_path, json.dumps(parsed, indent=2, ensure_ascii=False)
    )
    return scores_path


def generate_markdown_report(
    *,
    config: BenchmarkConfig,
    run_id: str,
    runs_root: Path = DEFAULT_RUNS_ROOT,
    output_path: Path | None = None,
) -> Path:
    """Generate final Tier 1 + optional Tier 2 Markdown benchmark report."""
    run_dir = runs_root / run_id
    results = _load_results(run_dir)
    if output_path is None:
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        output_path = (
            REPO_ROOT / "docs" / "benchmarks" / f"{today}-local-llm-shortlist-kiem-lai.md"
        )

    decoded_scores: dict[str, tuple[float, dict[str, Any]]] = {}
    blind_dir = run_dir / "blind-judge"
    key_path = blind_dir / "blind-key.json"
    scores_path = blind_dir / "blind-scores.json"
    if key_path.is_file() and scores_path.is_file():
        key_data = json.loads(key_path.read_text(encoding="utf-8"))
        scores_data = json.loads(scores_path.read_text(encoding="utf-8"))
        mapping = key_data.get("mapping") or {}
        raw_scores = scores_data.get("scores") or {}
        for label, model_name in mapping.items():
            if label in raw_scores and isinstance(raw_scores[label], dict):
                crit = raw_scores[label]
                decoded_scores[model_name] = (compute_weighted_score(crit), crit)

    agy_anchor_score = (
        decoded_scores["agy_baseline"][0] if "agy_baseline" in decoded_scores else None
    )

    lines = [
        f"# Benchmark Shortlist Local LLM — `books/kiem-lai` (`Ch.{config.start_chapter}..{config.end_chapter}`)",
        "",
        f"- **Run ID:** `{run_id}`",
        f"- **Nguồn:** `{config.source_book}` (`Ch.{config.start_chapter}..{config.end_chapter}`)",
        f"- **Blind Judge:** {'Đã chấm (`agy_baseline` = `' + f'{agy_anchor_score:.2f}' + '`)' if agy_anchor_score is not None else 'PENDING_BLIND_JUDGE'}",
        "",
        "## 1. Bảng tổng hợp Tier 1 & Phán quyết",
        "",
        "| Model | Adapter | Status | Attempt-1 Pass | Est. Quota Saved | Avg s/ch | Est. min/100ch | tok/s | CJK Res | Glossary Conflicts | Pronoun Warn | VRAM Peak (MB) | RAM Peak (GB) | Blind Score | Delta vs agy | Verdict |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |",
    ]

    for res in results:
        if res.status != "completed":
            lines.append(
                f"| `{res.display_name}` | `{res.adapter}` | `{res.status}` | — | — | — | — | — | — | — | — | — | — | — | — | — |"
            )
            continue
        b_score = decoded_scores[res.model_key][0] if res.model_key in decoded_scores else None
        delta = (
            round(agy_anchor_score - b_score, 2)
            if (agy_anchor_score is not None and b_score is not None)
            else None
        )
        verdict = evaluate_decision_gate(
            attempt_1_pass_rate=res.attempt_1_pass_rate,
            avg_wall_seconds=res.avg_wall_seconds,
            blind_score=b_score,
            delta_vs_agy=delta,
        )
        vram_str = f"{res.vram_peak_mb:.0f}" if res.vram_peak_mb is not None else "N/A"
        ram_str = f"{res.ram_peak_gb:.1f}" if res.ram_peak_gb is not None else "N/A"
        b_str = f"{b_score:.2f}" if b_score is not None else "N/A"
        d_str = f"{delta:+.2f}" if delta is not None else "N/A"
        lines.append(
            f"| `{res.display_name}` | `{res.adapter}` | `{res.status}` | "
            f"{res.attempt_1_pass_count}/{res.total_chapters} ({res.attempt_1_pass_rate * 100:.0f}%) | "
            f"{res.estimated_agy_quota_savings_pct:.0f}% | "
            f"{res.avg_wall_seconds:.1f} | {res.est_minutes_per_100ch:.1f} | "
            f"{res.avg_decode_tok_per_s:.1f} | {res.cjk_residue_total} | "
            f"{res.glossary_conflict_count} | {res.archaic_modern_pronoun_warnings} | "
            f"{vram_str} | {ram_str} | {b_str} | {d_str} | **{verdict}** |"
        )

    lines.extend(["", "## 2. Chi tiết độ dài & thuật ngữ", ""])
    lines.append(
        "| Model | Avg Expansion Ratio | Baseline Ratio | Thinking Leaked | Curly Quote Warn | Terminal Punct Warn | New Glossary Terms |"
    )
    lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for res in results:
        if res.status != "completed":
            continue
        gloss_str = (
            "N/A (MT-only)"
            if res.new_glossary_terms_accepted is None
            else str(res.new_glossary_terms_accepted)
        )
        lines.append(
            f"| `{res.display_name}` | {res.avg_expansion_ratio:.2f} | "
            f"{res.avg_baseline_expansion_ratio:.2f} | {res.thinking_leaked_count} | "
            f"{res.curly_quote_warnings} | {res.terminal_punct_warnings} | {gloss_str} |"
        )

    if decoded_scores:
        lines.extend(["", "## 3. Điểm Blind Judge chi tiết (5 tiêu chí)", ""])
        lines.append(
            "| Ứng viên | Ngữ nghĩa (25%) | Độ mượt (25%) | Tiên hiệp (20%) | Xưng hô (15%) | Ngữ pháp (15%) | Tổng | Nhận xét |"
        )
        lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |")
        for name, (weighted, crit) in sorted(
            decoded_scores.items(), key=lambda kv: kv[1][0], reverse=True
        ):
            comment = str(crit.get("comment") or "").replace("|", "/").replace("\n", " ")
            lines.append(
                f"| `{name}` | {crit.get('semantic_fidelity', 0)} | "
                f"{crit.get('vietnamese_fluency', 0)} | {crit.get('xianxia_register', 0)} | "
                f"{crit.get('pronoun_consistency', 0)} | {crit.get('grammar_typography', 0)} | "
                f"**{weighted:.2f}** | {comment} |"
            )

    atomic_write_text(output_path, "\n".join(lines).strip() + "\n")
    return output_path
```

- [ ] **Step 4: Run tests to verify Task 6 passes**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: PASS (13 passed).

- [ ] **Step 5: Commit Task 6**

```powershell
git add tools/local_benchmark/report.py tests/test_local_benchmark.py
git commit -m "feat(benchmark): add excerpt extractor, blind judge bundle, and markdown reporter"
```

---

### Task 7: CLI Entrypoint (`preflight`, `run`, `report`, `judge`)

**Files:**
- Create: `tools/local_benchmark/cli.py`
- Create: `tools/local_benchmark/__main__.py`
- Test: `tests/test_local_benchmark.py`

- [ ] **Step 1: Append failing tests for CLI `preflight` and `report` commands**

Append to `tests/test_local_benchmark.py`:

```python
from tools.local_benchmark.cli import main as cli_main


def test_cli_preflight_and_no_auto_load_validation(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "tools.local_benchmark.cli.server_is_running", lambda: True
    )
    monkeypatch.setattr(
        "tools.local_benchmark.cli.list_local_models",
        lambda: ["qwen3.5-9b-gguf"],
    )
    code = cli_main(["preflight"])
    assert code == 0
    out = capsys.readouterr().out
    assert "READY" in out
    assert "MISSING" in out

    # --no-auto-load with >1 model must exit non-zero
    code_err = cli_main(["run", "--run-id", "test-bad", "--no-auto-load"])
    assert code_err != 0


def test_cli_report_generates_markdown_and_blind_bundle(tmp_path: Path) -> None:
    src = _create_mini_source_book(tmp_path)
    runs_root = tmp_path / "runs"
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "source_book": str(src),
                "start_chapter": 4,
                "end_chapter": 5,
                "models": [
                    {
                        "key": "m-alpha",
                        "display_name": "Model Alpha",
                        "lms_model_id": "m-alpha",
                        "adapter": "general_novel",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    cfg = load_benchmark_config(cfg_path)
    run_model_benchmark(
        config=cfg,
        model_spec=cfg.models[0],
        run_id="rcli",
        runs_root=runs_root,
        client=_FakeLMClient(),  # type: ignore[arg-type]
        model_identifier="m-alpha",
        sampler_factory=lambda: HardwareSampler(
            interval_seconds=0.01,
            gpu_probe=lambda: GpuSample(3000.0, 40.0, 50.0),
            ram_probe=lambda: 18.0,
        ),
    )
    out_md = tmp_path / "cli-report.md"
    code = cli_main(
        [
            "report",
            "--run-id",
            "rcli",
            "--config",
            str(cfg_path),
            "--runs-root",
            str(runs_root),
            "--prepare-blind-judge",
            "--seed",
            "77",
            "--output",
            str(out_md),
        ]
    )
    assert code == 0
    assert out_md.is_file()
    assert (runs_root / "rcli" / "excerpts.md").is_file()
    assert (runs_root / "rcli" / "blind-judge" / "blind-key.json").is_file()
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.local_benchmark.cli'`.

- [ ] **Step 3: Implement `tools/local_benchmark/cli.py` and `tools/local_benchmark/__main__.py`**

Create `tools/local_benchmark/cli.py`:

```python
from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
import sys

from tools.local_benchmark.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_RUNS_ROOT,
    load_benchmark_config,
)
from tools.local_benchmark.lmstudio import (
    list_local_models,
    match_local_model,
    server_is_running,
)
from tools.local_benchmark.report import (
    extract_parallel_excerpts,
    generate_markdown_report,
    prepare_blind_judge_bundle,
    run_blind_judge,
)
from tools.local_benchmark.runner import run_benchmark_suite


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.local_benchmark",
        description="Local LLM shortlist benchmark harness for dich-truyen-agent (LM Studio loopback only).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preflight", help="Check LM Studio server and shortlist model availability.")
    p_pre.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))

    p_run = sub.add_parser("run", help="Run sequential benchmark on configured chapter slice.")
    p_run.add_argument("--run-id", required=True)
    p_run.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p_run.add_argument("--runs-root", default=str(DEFAULT_RUNS_ROOT))
    p_run.add_argument("--models", default=None, help="Comma-separated model keys to run.")
    p_run.add_argument("--no-auto-load", action="store_true")
    p_run.add_argument("--resume", action="store_true")

    p_rep = sub.add_parser("report", help="Generate Tier 1 report, excerpts, and optional blind-judge bundle.")
    p_rep.add_argument("--run-id", required=True)
    p_rep.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    p_rep.add_argument("--runs-root", default=str(DEFAULT_RUNS_ROOT))
    p_rep.add_argument("--prepare-blind-judge", action="store_true")
    p_rep.add_argument("--seed", type=int, default=20261224)
    p_rep.add_argument("--output", default=None)

    p_judge = sub.add_parser("judge", help="Opt-in agy blind judging over prepared bundle.")
    p_judge.add_argument("--run-id", required=True)
    p_judge.add_argument("--runs-root", default=str(DEFAULT_RUNS_ROOT))
    p_judge.add_argument("--judge-model", default="gemini-4-neon-medium")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.command == "preflight":
        cfg = load_benchmark_config(args.config)
        srv_ok = server_is_running()
        print(f"LM Studio server ({cfg.lm_studio_base_url}): {'ON' if srv_ok else 'OFF'}")
        installed = list_local_models()
        print(f"{'KEY':<18} {'ADAPTER':<20} {'STATUS':<10} MATCHED ID")
        print("-" * 72)
        for spec in cfg.models:
            matched = match_local_model(spec.lms_model_id, installed)
            status = "READY" if matched else "MISSING"
            print(f"{spec.key:<18} {spec.adapter:<20} {status:<10} {matched or '-'}")
        return 0 if srv_ok else 2

    if args.command == "run":
        cfg = load_benchmark_config(args.config)
        model_filter = (
            [item.strip() for item in args.models.split(",") if item.strip()]
            if args.models
            else None
        )
        try:
            results = run_benchmark_suite(
                config=cfg,
                run_id=args.run_id,
                runs_root=Path(args.runs_root),
                model_filter=model_filter,
                auto_load=not args.no_auto_load,
                resume=args.resume,
            )
        except Exception as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        for res in results:
            print(
                f"{res.model_key}: status={res.status} "
                f"pass={res.attempt_1_pass_count}/{res.total_chapters} "
                f"avg_s={res.avg_wall_seconds}"
            )
        return 0

    if args.command == "report":
        cfg = load_benchmark_config(args.config)
        runs_root = Path(args.runs_root)
        excerpts_path = extract_parallel_excerpts(
            config=cfg, run_id=args.run_id, runs_root=runs_root
        )
        print(f"Excerpts written: {excerpts_path}")
        if args.prepare_blind_judge:
            blind_dir = prepare_blind_judge_bundle(
                config=cfg,
                run_id=args.run_id,
                runs_root=runs_root,
                seed=args.seed,
            )
            print(f"Blind judge bundle ready: {blind_dir}")
        out_path = Path(args.output) if args.output else None
        report_path = generate_markdown_report(
            config=cfg,
            run_id=args.run_id,
            runs_root=runs_root,
            output_path=out_path,
        )
        print(f"Report written: {report_path}")
        return 0

    if args.command == "judge":
        scores_path = run_blind_judge(
            run_id=args.run_id,
            runs_root=Path(args.runs_root),
            judge_model=args.judge_model,
        )
        print(f"Blind scores written: {scores_path}")
        return 0

    return 1
```

Create `tools/local_benchmark/__main__.py`:

```python
from __future__ import annotations

import sys

from tools.local_benchmark.cli import main

raise SystemExit(main(sys.argv[1:]))
```

- [ ] **Step 4: Run tests to verify Task 7 passes**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest tests/test_local_benchmark.py -v
```
Expected: PASS (15 passed).

- [ ] **Step 5: Commit Task 7**

```powershell
git add tools/local_benchmark/cli.py tools/local_benchmark/__main__.py tests/test_local_benchmark.py
git commit -m "feat(benchmark): add CLI subcommands for preflight, run, report, and opt-in judge"
```

---

### Task 8: Full Regression, Ruff Lint & Format Verification

**Files:**
- Verify only (fix any formatting/lint warnings inline if reported)

- [ ] **Step 1: Run full pytest suite**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m pytest -q
```
Expected: all existing tests + 15 new tests in `tests/test_local_benchmark.py` PASS.

- [ ] **Step 2: Run ruff check, ruff format check, and adapter sync check**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run ruff check src tests tools/local_benchmark main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff format --check src tests tools/local_benchmark main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
```
Expected: 0 ruff errors, formatting clean, harness adapters in sync. (If `ruff format` reports diffs on the newly created files only, run `uv run ruff format tools/local_benchmark tests/test_local_benchmark.py`, re-verify, and commit.)

- [ ] **Step 3: Smoke-test live CLI `preflight` against local LM Studio**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; uv run python -m tools.local_benchmark preflight
```
Expected: prints `LM Studio server (http://127.0.0.1:1234): ON` and a 5-row status table (`READY` / `MISSING`) with exit code `0`.
