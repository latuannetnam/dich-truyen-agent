# Hybrid Phase 1 Optimization & Escalation Hardening (`v2.11.1`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Promote the validated Phase 1 `llama-server` optimizations (`--moe-cache-fit --moe-cache-cpu-share 0.90` auto-enabled on `>= 48 GiB` RAM, GGUF-derived `20,572`-token CJK `logit_bias`, and static chapter `system_prompt` prefix KV-cache with `cached_tokens` telemetry) and the 3-layer `chapter_escalated` hardening guards (Chunk-0 header guard, Vietnamese nuclear `i/y` canonicalization, word-boundary `rejected_aliases` + post-escalation verification + multi-word alias safety net) into `v2.11.1`, then verify via isolated shadow-workspace A/B acceptance (`Ch.84–85` + `Ch.1075–1084`) with Blind Judge.

**Architecture:** All durable workspace artifacts (`state.yaml`, `chapters.yaml`, `translations/`, `glossary.yaml`, `reports/`) and the standalone `--engine agy` code path remain unchanged. A small pure-Python GGUF v2/v3 metadata reader (`orchestrator/runners/gguf_vocab.py`) extracts CJK token IDs in-memory with zero new dependencies; `LlamaServerManager` selects `--moe-cache-fit` vs `--n-cpu-moe 13` using stdlib RAM detection when `llama_n_cpu_moe` is `None`; `LlamaServerRunner` applies `logit_bias`, `cache_prompt: true`, Phase 1 samplers, and `ctx_size` clamping only on `translate_text()`; `hybrid_quality.py` and `glossary.py` enforce the 3-layer escalation guards; `hybrid.py` wires static chapter glossary prompting, post-escalation verification, and prefix-cache telemetry.

**Tech Stack:** Python 3.13+, `pydantic>=2.13`, `pyyaml>=6.0`, `httpx>=0.28`, `jieba>=0.42.1`, stdlib `struct`/`ctypes`/`os.sysconf`/`re`/`math`, `llama-server b13689` (CUDA) + `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf` + `mtp-gemma-4-26B-A4B-it.gguf`, `pytest>=9`, `ruff>=0.15`.

**Spec:** `docs/superpowers/specs/2026-12-25-v2111-hybrid-phase1-and-escalation-hardening-design.md`

---

## Windows PowerShell Environment

Run every CLI command in this plan with:

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
```

---

## File Structure

- Create: `src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py` — pure-Python GGUF v2/v3 metadata parser extracting CJK token IDs (`\u3400–\u4dbf`, `\u4e00-\u9fff`, `\uf900-\ufaff`, excluding `<0xXX>`) with process-level memoization keyed by `(resolved_path, size, mtime_ns, bias)`.
- Create: `tests/test_gguf_vocab.py` — synthetic GGUF v3 binary fixture tests covering extraction, exclusions, caching/invalidation, and malformed-header errors.
- Modify: `src/dich_truyen_agent/orchestrator/models.py` — change `llama_n_cpu_moe` to `int | None = None` in `OrchestratorConfig`, `RunPolicy`, and `resolve_hybrid_settings()`.
- Modify: `src/dich_truyen_agent/orchestrator/orchestrator.py` — preserve `llama_n_cpu_moe` override/env fallback cleanly when switching `agy -> hybrid` on `--resume`.
- Modify: `src/dich_truyen_agent/orchestrator/runners/llama_server.py` — add `detect_total_ram_gib()`, hardware-aware `--moe-cache-fit --moe-cache-cpu-share 0.90` auto mode in `LlamaServerManager`, `cached_tokens` in `LocalCompletionResult`, lazy `/props` GGUF discovery + CJK `logit_bias` + static `system_prompt` + `top_k`/`min_p`/`cache_prompt` + `max_tokens` context clamping in `LlamaServerRunner`.
- Modify: `src/dich_truyen_agent/glossary.py` — switch `find_rejected_alias_usages()` to Unicode word-boundary regex `(?<!\w){re.escape(alias)}(?!\w)`.
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_quality.py` — add `ChunkVerificationResult.header_ok`, `normalize_hybrid_chunk0_header()`, `chapter_id` header check in `verify_chunk_translation()`, `fold_vietnamese_iy()`, `canonicalize_glossary_orthography()`, and `replace_residual_multiword_rejected_aliases()`.
- Modify: `src/dich_truyen_agent/orchestrator/hybrid.py` — wire `llama_model` into `LlamaServerRunner`, compute chapter glossary once for static `system_prompt` (falling back to per-chunk `user` glossary when `> 18,000` chars), require `ver.header_ok`, apply unified post-processing + verification + 1 local repair pass to `_escalate_chunk_to_agy()` outputs, run `replace_residual_multiword_rejected_aliases()`, and track `local_total_prompt_tokens`, `local_total_cached_tokens`, `local_prompt_cache_hit_ratio`, `cjk_logit_bias_tokens`, and `residual_alias_replacements`.
- Modify: `tests/test_orchestrator_models.py` — update `llama_n_cpu_moe` auto default and `2.11.1` package version assertions.
- Modify: `tests/test_llama_server_runner.py` — add tests for auto `--moe-cache-fit` / RAM fallback / explicit override, CJK `logit_bias` scoping, `/props` attach discovery, byte-identical static `system_prompt`, `>18k` fallback, `max_tokens` clamping, and `cached_tokens` parsing.
- Modify: `tests/test_glossary.py` — add Unicode word-boundary tests for `find_rejected_alias_usages()`.
- Modify: `tests/test_hybrid_quality.py` — add tests for Chunk-0 header rewrite & check, `i/y` folding & canonicalization, and residual multi-word alias replacement.
- Modify: `tests/test_hybrid_orchestrator.py` — add integration tests for static chapter glossary prompting + fallback, post-escalation verification + local repair, residual alias safety net, cache telemetry, and legacy `v2.11.0` `RunPolicy` resume compatibility.
- Modify: `pyproject.toml`, `uv.lock`, `src/dich_truyen_agent/__init__.py`, `.env.example`, `ARCHITECTURE.md`, `.harness/source/guides/shared-main-agent.md` — bump version to `2.11.1` and document auto `--moe-cache-fit` / `v2.11.1`.
- Regenerate: `AGENTS.md`, `CLAUDE.md` (via `tools/sync_harness_adapters.py`).
- Create: `docs/benchmarks/2026-12-25-v2111-hybrid-acceptance.md` — live shadow-workspace A/B acceptance report (`Ch.84–85` + `Ch.1075–1084` + Blind Judge) comparing `v2.11.0` vs `v2.11.1`.

---

### Task 1: Pure-Python GGUF Header CJK Vocab Extractor (`gguf_vocab.py`)

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py`
- Create: `tests/test_gguf_vocab.py`

- [ ] **Step 1: Write the failing tests in `tests/test_gguf_vocab.py`**

```python
from __future__ import annotations

import os
from pathlib import Path
import struct

import pytest

from dich_truyen_agent.orchestrator.runners.gguf_vocab import (
    clear_cjk_logit_bias_cache,
    extract_cjk_token_ids,
    load_cjk_logit_bias,
)


def _pack_string(value: str) -> bytes:
    raw = value.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _pack_kv_header(key: str, vtype: int) -> bytes:
    return _pack_string(key) + struct.pack("<I", vtype)


def _write_synthetic_gguf_v3(
    path: Path,
    tokens: list[str],
    *,
    magic: bytes = b"GGUF",
    version: int = 3,
    include_tokens: bool = True,
) -> Path:
    parts: list[bytes] = [magic, struct.pack("<I", version)]
    kvs: list[bytes] = [
        # UINT32 (4)
        _pack_kv_header("general.quantization_version", 4) + struct.pack("<I", 2),
        # BOOL (7)
        _pack_kv_header("tokenizer.ggml.add_bos_token", 7) + struct.pack("<B", 1),
        # STRING (8)
        _pack_kv_header("general.name", 8) + _pack_string("synthetic-test"),
        # ARRAY of INT32 (9 -> elem_type=5)
        _pack_kv_header("dummy.int_array", 9)
        + struct.pack("<IQ", 5, 2)
        + struct.pack("<ii", 1, -2),
        # FLOAT64 (12)
        _pack_kv_header("dummy.f64", 12) + struct.pack("<d", 3.5),
    ]
    if include_tokens:
        arr = [struct.pack("<IQ", 8, len(tokens))]
        arr.extend(_pack_string(tok) for tok in tokens)
        kvs.append(_pack_kv_header("tokenizer.ggml.tokens", 9) + b"".join(arr))
    # Trailing metadata key to prove reader stops early safely
    kvs.append(_pack_kv_header("general.architecture", 8) + _pack_string("gemma4"))
    parts.append(struct.pack("<QQ", 0, len(kvs)))
    parts.extend(kvs)
    # Trailing dummy bytes simulating tensor payload
    parts.append(b"\x00" * 64)
    path.write_bytes(b"".join(parts))
    return path


def test_extract_cjk_token_ids_filters_and_excludes_bytes_and_punct(
    tmp_path: Path,
) -> None:
    clear_cjk_logit_bias_cache()
    tokens = [
        "<bos>",  # 0: ASCII
        "hello",  # 1: ASCII
        "Trần",  # 2: Vietnamese
        "。",  # 3: CJK punctuation (must NOT match)
        "「",  # 4: CJK corner quote (must NOT match)
        "<0xE4>",  # 5: raw byte-fallback token (must NOT match)
        "陈",  # 6: CJK Unified (\u4e00-\u9fff)
        "▁平安",  # 7: leading SentencePiece space + CJK Unified
        "㐀",  # 8: CJK Extension A (\u3400-\u4dbf)
        "豈",  # 9: CJK Compatibility Ideograph (\uf900-\ufaff)
        "ab你cd",  # 10: mixed token containing CJK
        "\uf900",  # 11: CJK Compatibility Ideograph start
    ]
    gguf = _write_synthetic_gguf_v3(tmp_path / "vocab.gguf", tokens)
    ids = extract_cjk_token_ids(gguf)
    assert ids == (6, 7, 8, 9, 10, 11)

    cached_ids, bias_map = load_cjk_logit_bias(gguf, bias=-100.0)
    assert cached_ids == ids
    assert bias_map == {str(i): -100.0 for i in ids}


def test_load_cjk_logit_bias_caches_and_invalidates_on_change(tmp_path: Path) -> None:
    clear_cjk_logit_bias_cache()
    gguf = _write_synthetic_gguf_v3(tmp_path / "vocab.gguf", ["a", "剑"])
    ids1, map1 = load_cjk_logit_bias(gguf)
    ids2, map2 = load_cjk_logit_bias(gguf)
    assert ids1 == (1,)
    assert ids1 is ids2
    assert map1 is map2

    _write_synthetic_gguf_v3(tmp_path / "vocab.gguf", ["a", "剑", "道"])
    st = gguf.stat()
    os.utime(gguf, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    ids3, map3 = load_cjk_logit_bias(gguf)
    assert ids3 == (1, 2)
    assert map3 == {"1": -100.0, "2": -100.0}


def test_gguf_vocab_rejects_invalid_headers(tmp_path: Path) -> None:
    bad_magic = _write_synthetic_gguf_v3(
        tmp_path / "bad_magic.gguf", ["剑"], magic=b"NOPE"
    )
    with pytest.raises(ValueError, match="magic"):
        extract_cjk_token_ids(bad_magic)

    bad_ver = _write_synthetic_gguf_v3(
        tmp_path / "bad_ver.gguf", ["剑"], version=1
    )
    with pytest.raises(ValueError, match="version"):
        extract_cjk_token_ids(bad_ver)

    missing_toks = _write_synthetic_gguf_v3(
        tmp_path / "missing.gguf", [], include_tokens=False
    )
    with pytest.raises(ValueError, match="tokenizer.ggml.tokens"):
        extract_cjk_token_ids(missing_toks)
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_gguf_vocab.py -v
```
Expected: FAIL with `ModuleNotFoundError: No module named 'dich_truyen_agent.orchestrator.runners.gguf_vocab'`

- [ ] **Step 3: Implement `src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py`**

```python
from __future__ import annotations

import os
from pathlib import Path
import re
import struct
from typing import BinaryIO

_GGUF_MAGIC = b"GGUF"
_SUPPORTED_VERSIONS = (2, 3)
_TOKENS_KEY = "tokenizer.ggml.tokens"

_GGUF_TYPE_UINT8 = 0
_GGUF_TYPE_INT8 = 1
_GGUF_TYPE_UINT16 = 2
_GGUF_TYPE_INT16 = 3
_GGUF_TYPE_UINT32 = 4
_GGUF_TYPE_INT32 = 5
_GGUF_TYPE_FLOAT32 = 6
_GGUF_TYPE_BOOL = 7
_GGUF_TYPE_STRING = 8
_GGUF_TYPE_ARRAY = 9
_GGUF_TYPE_UINT64 = 10
_GGUF_TYPE_INT64 = 11
_GGUF_TYPE_FLOAT64 = 12

_FIXED_SCALAR_SIZES: dict[int, int] = {
    _GGUF_TYPE_UINT8: 1,
    _GGUF_TYPE_INT8: 1,
    _GGUF_TYPE_UINT16: 2,
    _GGUF_TYPE_INT16: 2,
    _GGUF_TYPE_UINT32: 4,
    _GGUF_TYPE_INT32: 4,
    _GGUF_TYPE_FLOAT32: 4,
    _GGUF_TYPE_BOOL: 1,
    _GGUF_TYPE_UINT64: 8,
    _GGUF_TYPE_INT64: 8,
    _GGUF_TYPE_FLOAT64: 8,
}

_CJK_VOCAB_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_RAW_BYTE_TOKEN_RE = re.compile(r"^<0x[0-9A-Fa-f]{2}>$")

_CJK_BIAS_CACHE: dict[
    tuple[str, int, int, float], tuple[tuple[int, ...], dict[str, float]]
] = {}


def _read_exact(fh: BinaryIO, size: int) -> bytes:
    data = fh.read(size)
    if len(data) != size:
        raise ValueError(f"truncated GGUF metadata: expected {size} bytes, got {len(data)}")
    return data


def _read_u32(fh: BinaryIO) -> int:
    return struct.unpack("<I", _read_exact(fh, 4))[0]


def _read_u64(fh: BinaryIO) -> int:
    return struct.unpack("<Q", _read_exact(fh, 8))[0]


def _read_string(fh: BinaryIO) -> str:
    length = _read_u64(fh)
    return _read_exact(fh, length).decode("utf-8", errors="replace")


def _skip_string(fh: BinaryIO) -> None:
    length = _read_u64(fh)
    fh.seek(length, os.SEEK_CUR)


def _skip_value(fh: BinaryIO, value_type: int) -> None:
    fixed = _FIXED_SCALAR_SIZES.get(value_type)
    if fixed is not None:
        fh.seek(fixed, os.SEEK_CUR)
        return
    if value_type == _GGUF_TYPE_STRING:
        _skip_string(fh)
        return
    if value_type == _GGUF_TYPE_ARRAY:
        elem_type = _read_u32(fh)
        count = _read_u64(fh)
        elem_fixed = _FIXED_SCALAR_SIZES.get(elem_type)
        if elem_fixed is not None:
            fh.seek(elem_fixed * count, os.SEEK_CUR)
            return
        for _ in range(count):
            _skip_value(fh, elem_type)
        return
    raise ValueError(f"unsupported GGUF metadata value type: {value_type}")


def extract_cjk_token_ids(gguf_path: Path | str) -> tuple[int, ...]:
    """Read only the GGUF v2/v3 metadata header and return token IDs containing CJK ideographs."""
    path = Path(gguf_path)
    with path.open("rb") as fh:
        magic = _read_exact(fh, 4)
        if magic != _GGUF_MAGIC:
            raise ValueError(f"invalid GGUF magic header in {path}: {magic!r}")
        version = _read_u32(fh)
        if version not in _SUPPORTED_VERSIONS:
            raise ValueError(f"unsupported GGUF version {version} in {path}")
        _tensor_count = _read_u64(fh)
        kv_count = _read_u64(fh)

        for _ in range(kv_count):
            key = _read_string(fh)
            value_type = _read_u32(fh)
            if key == _TOKENS_KEY:
                if value_type != _GGUF_TYPE_ARRAY:
                    raise ValueError(
                        f"expected {_TOKENS_KEY} to be GGUF array, got type {value_type}"
                    )
                elem_type = _read_u32(fh)
                if elem_type != _GGUF_TYPE_STRING:
                    raise ValueError(
                        f"expected {_TOKENS_KEY} elements to be strings, got type {elem_type}"
                    )
                count = _read_u64(fh)
                ids: list[int] = []
                for idx in range(count):
                    token = _read_string(fh)
                    if _RAW_BYTE_TOKEN_RE.match(token):
                        continue
                    if _CJK_VOCAB_RE.search(token):
                        ids.append(idx)
                return tuple(ids)
            _skip_value(fh, value_type)

    raise ValueError(f"GGUF metadata key {_TOKENS_KEY!r} not found in {path}")


def load_cjk_logit_bias(
    gguf_path: Path | str, *, bias: float = -100.0
) -> tuple[tuple[int, ...], dict[str, float]]:
    """Return memoized (cjk_token_ids, logit_bias_map) keyed by resolved path, size, mtime, and bias."""
    resolved = Path(gguf_path).resolve()
    st = resolved.stat()
    key = (str(resolved), st.st_size, st.st_mtime_ns, float(bias))
    cached = _CJK_BIAS_CACHE.get(key)
    if cached is not None:
        return cached
    ids = extract_cjk_token_ids(resolved)
    bias_map = {str(tok_id): float(bias) for tok_id in ids}
    entry = (ids, bias_map)
    _CJK_BIAS_CACHE[key] = entry
    return entry


def clear_cjk_logit_bias_cache() -> None:
    """Clear the in-process CJK logit bias memoization cache."""
    _CJK_BIAS_CACHE.clear()
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_gguf_vocab.py -v
```
Expected: PASS (`3 passed`)

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
git add src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py tests/test_gguf_vocab.py
git commit -m "feat(v2.11.1): add pure-Python GGUF v2/v3 CJK vocab logit_bias extractor"
```

---

### Task 2: Hardware-Aware Auto `--moe-cache-fit` Config & `LlamaServerManager`

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/models.py`
- Modify: `src/dich_truyen_agent/orchestrator/orchestrator.py`
- Modify: `src/dich_truyen_agent/orchestrator/runners/llama_server.py`
- Modify: `tests/test_orchestrator_models.py`
- Modify: `tests/test_llama_server_runner.py`

- [ ] **Step 1: Write failing tests in `tests/test_orchestrator_models.py` and `tests/test_llama_server_runner.py`**

In `tests/test_orchestrator_models.py`, update `test_hybrid_config_defaults_and_backward_compat`:

```python
    cfg = OrchestratorConfig(workspace_root=tmp_path)
    assert cfg.engine == "agy"
    assert cfg.llama_url == "http://127.0.0.1:1235"
    assert cfg.llama_n_cpu_moe is None
    assert cfg.llama_autostart is True
    assert cfg.hybrid_chunk_threshold_cjk == 6500
    assert cfg.hybrid_chunk_target_cjk == 4000
    assert cfg.hybrid_max_local_cjk == 0
    assert cfg.hybrid_glossary_mode == "agy"
    assert cfg.hybrid_glossary_window_chapters == 10
    assert cfg.hybrid_glossary_batch_candidates == 150

    policy = RunPolicy.from_config(cfg)
    assert policy.engine == "agy"
    assert policy.llama_n_cpu_moe is None
    assert policy.hybrid_max_local_cjk == 0

    # Legacy v2.10 RunPolicy dict without hybrid keys parses cleanly
    legacy = RunPolicy.model_validate({"scope_limit": 5})
    assert legacy.engine == "agy"
    assert legacy.llama_n_cpu_moe is None
    assert legacy.hybrid_glossary_window_chapters == 10

    # Legacy v2.11.0 RunPolicy dict with integer llama_n_cpu_moe stays pinned
    legacy_v2110 = RunPolicy.model_validate({"engine": "hybrid", "llama_n_cpu_moe": 13})
    assert legacy_v2110.llama_n_cpu_moe == 13
```

Add to `tests/test_llama_server_runner.py`:

```python
def test_manager_auto_moe_cache_fit_and_ram_fallback(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    exe.write_bytes(b"bin")
    model.write_bytes(b"mod")

    mgr_high = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        n_cpu_moe=None,
        ram_gib_detector=lambda: 64.0,
    )
    cmd_high = mgr_high.build_command()
    assert "--moe-cache-fit" in cmd_high
    assert "--moe-cache-cpu-share" in cmd_high
    assert "0.90" in cmd_high
    assert "--n-cpu-moe" not in cmd_high
    assert "--swa-full" not in cmd_high

    mgr_low = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        n_cpu_moe=None,
        ram_gib_detector=lambda: 32.0,
    )
    cmd_low = mgr_low.build_command()
    assert "--moe-cache-fit" not in cmd_low
    idx = cmd_low.index("--n-cpu-moe")
    assert cmd_low[idx + 1] == "13"

    mgr_unknown = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        n_cpu_moe=None,
        ram_gib_detector=lambda: None,
    )
    cmd_unknown = mgr_unknown.build_command()
    assert "--moe-cache-fit" not in cmd_unknown
    idx_u = cmd_unknown.index("--n-cpu-moe")
    assert cmd_unknown[idx_u + 1] == "13"

    mgr_explicit = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        n_cpu_moe=11,
        ram_gib_detector=lambda: 64.0,
    )
    cmd_explicit = mgr_explicit.build_command()
    assert "--moe-cache-fit" not in cmd_explicit
    idx_e = cmd_explicit.index("--n-cpu-moe")
    assert cmd_explicit[idx_e + 1] == "11"
```

- [ ] **Step 2: Run tests to verify they fail**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_orchestrator_models.py::test_hybrid_config_defaults_and_backward_compat tests/test_llama_server_runner.py::test_manager_auto_moe_cache_fit_and_ram_fallback -v
```
Expected: FAIL (`cfg.llama_n_cpu_moe == 13 != None`, unexpected keyword argument `ram_gib_detector`)

- [ ] **Step 3: Implement minimal changes in `models.py`, `orchestrator.py`, and `llama_server.py`**

In `src/dich_truyen_agent/orchestrator/models.py`:
- Change `OrchestratorConfig.llama_n_cpu_moe`:
```python
    llama_n_cpu_moe: int | None = Field(default=None, ge=0)
```
- Change `resolve_hybrid_settings()` `"llama_n_cpu_moe"` entry:
```python
            "llama_n_cpu_moe": (
                explicit_llama_n_cpu_moe
                if explicit_llama_n_cpu_moe is not None
                else (
                    int(raw_ncmoe)
                    if (raw_ncmoe := _read_env_value("DICH_TRUYEN_LLAMA_N_CPU_MOE", env_file))
                    is not None
                    else None
                )
            ),
```
- Change `RunPolicy.llama_n_cpu_moe`:
```python
    llama_n_cpu_moe: int | None = None
```

In `src/dich_truyen_agent/orchestrator/orchestrator.py` inside `resume()`, extend the `.env` fallback block when switching to `hybrid`:
```python
                for k in (
                    "llama_bin",
                    "llama_model",
                    "llama_mtp_model",
                    "llama_url",
                    "llama_n_cpu_moe",
                ):
                    if k == "llama_url":
                        url_explicit = bool(
                            hybrid_overrides and "llama_url" in hybrid_overrides
                        )
                        is_default_on_switch = (
                            prev_engine != "hybrid"
                            and not url_explicit
                            and config_kwargs.get("llama_url")
                            in (None, "", "http://127.0.0.1:1235")
                        )
                        if (
                            not config_kwargs.get("llama_url") or is_default_on_switch
                        ) and env_hybrid.get("llama_url"):
                            config_kwargs["llama_url"] = env_hybrid["llama_url"]
                    elif k == "llama_n_cpu_moe":
                        ncmoe_explicit = bool(
                            hybrid_overrides and "llama_n_cpu_moe" in hybrid_overrides
                        )
                        if (
                            prev_engine != "hybrid"
                            and not ncmoe_explicit
                            and config_kwargs.get("llama_n_cpu_moe") is None
                            and env_hybrid.get("llama_n_cpu_moe") is not None
                        ):
                            config_kwargs["llama_n_cpu_moe"] = env_hybrid[
                                "llama_n_cpu_moe"
                            ]
                    elif not config_kwargs.get(k) and env_hybrid.get(k):
                        config_kwargs[k] = env_hybrid[k]
```

In `src/dich_truyen_agent/orchestrator/runners/llama_server.py`:
- Import `ctypes` and `os` at module top.
- Add constants and `detect_total_ram_gib()`:
```python
MIN_RAM_GIB_FOR_MOE_CACHE_FIT = 48.0
DEFAULT_FALLBACK_N_CPU_MOE = 13
DEFAULT_MOE_CACHE_CPU_SHARE = 0.90


def detect_total_ram_gib() -> float | None:
    """Return total installed physical RAM in GiB using stdlib APIs, or None if unavailable."""
    try:
        if os.name == "nt":

            class _MemoryStatusEx(ctypes.Structure):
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

            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return float(status.ullTotalPhys) / (1024**3)
        if hasattr(os, "sysconf"):
            page_size = os.sysconf("SC_PAGE_SIZE")
            phys_pages = os.sysconf("SC_PHYS_PAGES")
            if page_size > 0 and phys_pages > 0:
                return float(page_size * phys_pages) / (1024**3)
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("MemTotal:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return float(parts[1]) / (1024**2)
    except Exception:
        return None
    return None
```
- Update `LlamaServerManager.__init__` defaults & fields:
```python
        n_cpu_moe: int | None = None,
        moe_cache_cpu_share: float = DEFAULT_MOE_CACHE_CPU_SHARE,
        ram_gib_detector: Callable[[], float | None] = detect_total_ram_gib,
```
  storing `self.n_cpu_moe = n_cpu_moe`, `self.moe_cache_cpu_share = moe_cache_cpu_share`, `self._ram_gib_detector = ram_gib_detector`.
- In `LlamaServerManager.build_command()`, replace static `"--n-cpu-moe", str(self.n_cpu_moe)` with:
```python
        cmd = [
            exe,
            "-m",
            str(self.llama_model),
            "--host",
            self.host,
            "--port",
            str(self.port),
            "-c",
            str(self.ctx_size),
            "-np",
            "1",
            "-ngl",
            "99",
            "-fa",
            "on",
            "-ctk",
            "q8_0",
            "-ctv",
            "q8_0",
            "--no-mmproj",
            "--reasoning",
            "off",
            "--reasoning-budget",
            "0",
            "--load-mode",
            "none",
        ]
        if self.n_cpu_moe is not None:
            cmd.extend(["--n-cpu-moe", str(self.n_cpu_moe)])
        else:
            ram_gib = self._ram_gib_detector()
            if ram_gib is not None and ram_gib >= MIN_RAM_GIB_FOR_MOE_CACHE_FIT:
                cmd.extend(
                    [
                        "--moe-cache-fit",
                        "--moe-cache-cpu-share",
                        f"{self.moe_cache_cpu_share:.2f}",
                    ]
                )
            else:
                cmd.extend(["--n-cpu-moe", str(DEFAULT_FALLBACK_N_CPU_MOE)])
        cmd.extend(["--alias", "local-translator"])
```

- [ ] **Step 4: Run tests to verify they pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_orchestrator_models.py tests/test_llama_server_runner.py -v
```
Expected: PASS

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
git add src/dich_truyen_agent/orchestrator/models.py src/dich_truyen_agent/orchestrator/orchestrator.py src/dich_truyen_agent/orchestrator/runners/llama_server.py tests/test_orchestrator_models.py tests/test_llama_server_runner.py
git commit -m "feat(v2.11.1): auto-enable --moe-cache-fit on >=48 GiB RAM with n-cpu-moe fallback"
```

---

### Task 3: `LlamaServerRunner` CJK `logit_bias`, Static Chapter `system_prompt`, Prefix Cache Telemetry & `16k` Context Guard

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/runners/llama_server.py`
- Modify: `tests/test_llama_server_runner.py`

- [ ] **Step 1: Write failing tests in `tests/test_llama_server_runner.py`**

Update `test_runner_translate_repair_and_glossary` line checking `"KHÔNG lặp lại tiêu đề"` so it inspects `messages[1]` (the `user` message) and records full JSON request bodies. Also add the new test below:

```python
def test_runner_logit_bias_static_system_prompt_clamp_and_cache_telemetry(
    tmp_path: Path,
) -> None:
    import struct
    from dich_truyen_agent.orchestrator.runners.gguf_vocab import (
        clear_cjk_logit_bias_cache,
    )

    def _pstr(s: str) -> bytes:
        b = s.encode("utf-8")
        return struct.pack("<Q", len(b)) + b

    gguf = tmp_path / "model.gguf"
    tokens = ["a", "剑", "渊"]
    arr = [struct.pack("<IQ", 8, len(tokens))] + [_pstr(t) for t in tokens]
    kv = _pstr("tokenizer.ggml.tokens") + struct.pack("<I", 9) + b"".join(arr)
    gguf.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, 1) + kv)
    clear_cjk_logit_bias_cache()

    seen_bodies: list[dict[str, Any]] = []
    props_calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal props_calls
        if req.url.path == "/props":
            props_calls += 1
            return httpx.Response(200, json={"model_path": str(gguf)})
        body = json.loads(req.content.decode("utf-8"))
        seen_bodies.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"patches": []}'
                            if len(seen_bodies) == 3
                            else "# Chương 10: A\n\nOk."
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 200,
                    "completion_tokens": 40,
                    "prompt_tokens_details": {"cached_tokens": 130},
                },
                "timings": {"predicted_per_second": 81.2, "cache_n": 131},
            },
        )

    runner = LlamaServerRunner(
        base_url="http://127.0.0.1:1235",
        llama_model=None,  # triggers lazy /props discovery
        ctx_size=16384,
        transport=httpx.MockTransport(handler),
    )
    style = {"name": "tien_hiep", "tone": "archaic"}
    r0 = runner.translate_text(
        chapter_id=10,
        style_data=style,
        glossary_context_text="剑: Kiếm",
        prev_tail_text="",
        raw_text="剑" * 200,
        is_continuation=False,
    )
    r1 = runner.translate_text(
        chapter_id=10,
        style_data=style,
        glossary_context_text="剑: Kiếm",
        prev_tail_text="Đoạn trước.",
        raw_text="渊" * 200,
        is_continuation=True,
    )
    runner.repair_lines(
        chapter_id=10,
        bad_lines=[{"line": 1, "text": "x", "reason": "cjk_residue:剑"}],
        glossary_context_text="剑: Kiếm",
        style_data=style,
    )
    runner.extract_glossary_local(
        chapter_id=10,
        candidates=[{"term": "剑", "snippets": ["剑"]}],
        existing_glossary_text="",
    )

    assert props_calls == 1
    assert runner.cjk_logit_bias_enabled is True
    assert runner.cjk_logit_bias_tokens == 2
    assert r0.cached_tokens == 131  # timings.cache_n preferred
    assert r1.cached_tokens == 131

    # Byte-identical static system_prompt across Chunk 0 and Continuation
    assert seen_bodies[0]["messages"][0]["content"] == seen_bodies[1]["messages"][0]["content"]
    assert "### Glossary Context" in seen_bodies[0]["messages"][0]["content"]
    assert "chapter_id" not in seen_bodies[0]["messages"][0]["content"]
    assert "### chapter_id: 10" in seen_bodies[0]["messages"][1]["content"]
    assert "KHÔNG lặp lại tiêu đề" in seen_bodies[1]["messages"][1]["content"]

    # Phase 1 sampler + cache_prompt + logit_bias on translate_text only
    for b in seen_bodies[:2]:
        assert b["cache_prompt"] is True
        assert b["temperature"] == pytest.approx(0.2)
        assert b["top_p"] == pytest.approx(0.95)
        assert b["top_k"] == 64
        assert b["min_p"] == pytest.approx(0.05)
        assert b["logit_bias"] == {"1": -100.0, "2": -100.0}
    assert "logit_bias" not in seen_bodies[2]
    assert "logit_bias" not in seen_bodies[3]


def test_runner_degrades_gracefully_and_clamps_max_tokens_and_oversized_glossary(
    tmp_path: Path,
) -> None:
    seen_bodies: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/props":
            return httpx.Response(500, text="no props")
        seen_bodies.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Ok."}}],
                "usage": {
                    "prompt_tokens": 500,
                    "completion_tokens": 20,
                    "prompt_tokens_details": {"cached_tokens": 250},
                },
            },
        )

    runner = LlamaServerRunner(
        base_url="http://127.0.0.1:1235",
        llama_model=tmp_path / "does-not-exist.gguf",
        ctx_size=16384,
        transport=httpx.MockTransport(handler),
    )
    huge_glossary = "词: Từ\n" * 3000  # > 18,000 chars
    res = runner.translate_text(
        chapter_id=1,
        style_data={"name": "general"},
        glossary_context_text="词: Từ",
        system_glossary_context_text=huge_glossary,
        prev_tail_text="",
        raw_text="词" * 4000,
        is_continuation=False,
        max_tokens=12288,
    )
    assert runner.cjk_logit_bias_enabled is False
    assert runner.cjk_logit_bias_tokens == 0
    assert res.cached_tokens == 250
    assert "logit_bias" not in seen_bodies[0]
    assert "### Glossary Context" not in seen_bodies[0]["messages"][0]["content"]
    assert "### Glossary Context" in seen_bodies[0]["messages"][1]["content"]
    assert 2048 <= seen_bodies[0]["max_tokens"] < 12288
```

- [ ] **Step 2: Run tests to verify they fail**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_llama_server_runner.py::test_runner_logit_bias_static_system_prompt_clamp_and_cache_telemetry tests/test_llama_server_runner.py::test_runner_degrades_gracefully_and_clamps_max_tokens_and_oversized_glossary -v
```
Expected: FAIL (`TypeError: LlamaServerRunner.__init__() got an unexpected keyword argument 'llama_model'`)

- [ ] **Step 3: Implement updates in `src/dich_truyen_agent/orchestrator/runners/llama_server.py`**

- Add imports: `import math`, `import struct`, and `from dich_truyen_agent.orchestrator.runners.gguf_vocab import load_cjk_logit_bias`.
- Add constant `STATIC_SYSTEM_GLOSSARY_MAX_CHARS = 18_000`.
- Add `cached_tokens: int = 0` to `LocalCompletionResult`.
- Add `_extract_cached_tokens(data: dict[str, Any], usage: dict[str, Any], timings: dict[str, Any]) -> int`:
```python
def _extract_cached_tokens(
    data: dict[str, Any], usage: dict[str, Any], timings: dict[str, Any]
) -> int:
    for candidate in (
        timings.get("cache_n"),
        (
            usage.get("prompt_tokens_details", {}).get("cached_tokens")
            if isinstance(usage.get("prompt_tokens_details"), dict)
            else None
        ),
        data.get("tokens_cached"),
    ):
        if isinstance(candidate, int) and not isinstance(candidate, bool) and candidate >= 0:
            return candidate
    return 0
```
- Update `LlamaServerRunner.__init__` and add lazy CJK `logit_bias` loader:
```python
    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:1235",
        model_alias: str = "local-translator",
        timeout_seconds: float = 600.0,
        llama_model: Path | str | None = None,
        ctx_size: int = 16384,
        enable_cjk_logit_bias: bool = True,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = validate_loopback_url(base_url)
        self.model_alias = model_alias
        self.timeout_seconds = timeout_seconds
        self.llama_model = Path(llama_model) if llama_model else None
        self.ctx_size = ctx_size
        self.enable_cjk_logit_bias = enable_cjk_logit_bias
        self._transport = transport
        self._cjk_bias_initialized = False
        self._cjk_logit_bias: dict[str, float] | None = None
        self._cjk_logit_bias_tokens: int = 0

    @property
    def cjk_logit_bias_tokens(self) -> int:
        return self._cjk_logit_bias_tokens

    @property
    def cjk_logit_bias_enabled(self) -> bool:
        return self._cjk_logit_bias is not None and self._cjk_logit_bias_tokens > 0

    def _discover_model_path_from_props(self) -> Path | None:
        with httpx.Client(
            base_url=self.base_url,
            trust_env=False,
            timeout=2.0,
            transport=self._transport,
        ) as client:
            resp = client.get("/props")
            if resp.status_code != 200:
                return None
            payload = resp.json()
        if not isinstance(payload, dict):
            return None
        raw_path = payload.get("model_path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            dgs = payload.get("default_generation_settings")
            if isinstance(dgs, dict) and isinstance(dgs.get("model"), str):
                raw_path = dgs["model"]
        if isinstance(raw_path, str) and raw_path.strip():
            return Path(raw_path.strip())
        return None

    def _ensure_cjk_logit_bias(self) -> dict[str, float] | None:
        if not self.enable_cjk_logit_bias:
            return None
        if self._cjk_bias_initialized:
            return self._cjk_logit_bias
        self._cjk_bias_initialized = True
        try:
            model_path = self.llama_model or self._discover_model_path_from_props()
            if model_path is None or not model_path.is_file():
                return None
            _ids, bias_map = load_cjk_logit_bias(model_path, bias=-100.0)
            if bias_map:
                self._cjk_logit_bias = bias_map
                self._cjk_logit_bias_tokens = len(bias_map)
        except (OSError, ValueError, struct.error, httpx.HTTPError, TypeError):
            self._cjk_logit_bias = None
            self._cjk_logit_bias_tokens = 0
        return self._cjk_logit_bias
```
- Update `_chat_complete` signature & payload:
```python
    def _chat_complete(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        temperature: float = 0.2,
        top_p: float = 0.9,
        top_k: int | None = None,
        min_p: float | None = None,
        cache_prompt: bool | None = None,
        logit_bias: dict[str, float] | None = None,
    ) -> LocalCompletionResult:
        payload: dict[str, Any] = {
            "model": self.model_alias,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "top_p": top_p,
            "stream": False,
        }
        if top_k is not None:
            payload["top_k"] = top_k
        if min_p is not None:
            payload["min_p"] = min_p
        if cache_prompt is not None:
            payload["cache_prompt"] = cache_prompt
        if logit_bias:
            payload["logit_bias"] = logit_bias
```
  and pass `cached_tokens=_extract_cached_tokens(data, usage, timings)` into `LocalCompletionResult(...)`.
- Update `translate_text()`:
```python
    def translate_text(
        self,
        *,
        chapter_id: int,
        style_data: dict[str, Any],
        glossary_context_text: str,
        prev_tail_text: str,
        raw_text: str,
        is_continuation: bool = False,
        system_glossary_context_text: str | None = None,
        max_tokens: int = 12288,
        temperature: float = 0.2,
        top_p: float = 0.95,
        top_k: int = 64,
        min_p: float = 0.05,
    ) -> LocalCompletionResult:
        style_block = _format_style_block(style_data)
        static_glossary_candidate = (
            system_glossary_context_text
            if system_glossary_context_text is not None
            else glossary_context_text
        ).strip()
        use_static_glossary = (
            bool(static_glossary_candidate)
            and len(static_glossary_candidate) <= STATIC_SYSTEM_GLOSSARY_MAX_CHARS
        )
        system_parts = [
            "Bạn là dịch giả văn học Trung-Việt chuyên nghiệp.",
            style_block,
            (
                "YÊU CẦU ĐỊNH DẠNG:\n"
                "1. CHỈ xuất văn bản dịch tiếng Việt thuần túy; KHÔNG xuất YAML, KHÔNG ghi chú, KHÔNG sót chữ Hán.\n"
                "2. Dùng đúng mọi thuật ngữ trong bảng Glossary Context và cấm dùng `rejected_aliases`.\n"
                "3. Tuân thủ đúng chỉ thị tiêu đề của từng đoạn ở phần người dùng."
            ),
        ]
        if use_static_glossary:
            system_parts.append(
                f"### Glossary Context\n```yaml\n{static_glossary_candidate}\n```"
            )
        system_prompt = "\n\n".join(system_parts)

        if is_continuation:
            header_rule = (
                "PHẦN TIẾP NỐI của chương: KHÔNG lặp lại tiêu đề chương "
                "`# Chương ...`, tiếp nối mạch văn và xưng hô từ `prev_tail`."
            )
        else:
            header_rule = (
                f"Chunk đầu: dòng 1 bắt buộc là `# Chương {chapter_id}: <Tiêu đề Hán-Việt>` "
                "đầy đủ dấu tiếng Việt; dòng 2 để trống; nội dung từ dòng 3."
            )
        user_parts = [f"### chapter_id: {chapter_id}", f"### Yêu cầu đoạn\n{header_rule}"]
        if not use_static_glossary and glossary_context_text.strip():
            user_parts.append(
                f"### Glossary Context\n```yaml\n{glossary_context_text.strip()}\n```"
            )
        if prev_tail_text.strip():
            user_parts.append(
                f"### Ngữ cảnh liền trước (prev_tail)\n{prev_tail_text.strip()}"
            )
        user_parts.append(f"### Nguyên tác tiếng Trung\n{raw_text.strip()}")
        user_content = "\n\n".join(user_parts)

        est_prompt_tokens = math.ceil((len(system_prompt) + len(user_content)) / 2.2) + 128
        safe_max_tokens = max(
            2048, min(max_tokens, self.ctx_size - est_prompt_tokens - 512)
        )
        return self._chat_complete(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            max_tokens=safe_max_tokens,
            temperature=temperature,
            top_p=top_p,
            top_k=top_k,
            min_p=min_p,
            cache_prompt=True,
            logit_bias=self._ensure_cjk_logit_bias(),
        )
```
- Update `test_runner_translate_repair_and_glossary` in `tests/test_llama_server_runner.py` to check `"KHÔNG lặp lại tiêu đề" in user_prompts_seen[0]` (where `user_prompts_seen` records `body["messages"][1]["content"]`).

- [ ] **Step 4: Run tests to verify they pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_llama_server_runner.py -v
```
Expected: PASS

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
git add src/dich_truyen_agent/orchestrator/runners/llama_server.py tests/test_llama_server_runner.py
git commit -m "feat(v2.11.1): add CJK logit_bias, static system glossary, Phase 1 samplers, and cache telemetry"
```

---

### Task 4: 3-Layer Escalation Guards (`glossary.py`, `hybrid_quality.py`)

**Files:**
- Modify: `src/dich_truyen_agent/glossary.py:501-515`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_quality.py`
- Modify: `tests/test_glossary.py`
- Modify: `tests/test_hybrid_quality.py`

- [ ] **Step 1: Write failing tests in `tests/test_glossary.py` and `tests/test_hybrid_quality.py`**

Append to `tests/test_glossary.py`:

```python
def test_find_rejected_alias_usages_uses_unicode_word_boundaries() -> None:
    from dich_truyen_agent.glossary import find_rejected_alias_usages
    from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm

    ctx = GlossaryContext(
        chapter_id=10,
        terms={
            "安": GlossaryContextTerm(
                translation="An",
                category="character",
                rejected_aliases=["an"],
            ),
            "李希圣": GlossaryContextTerm(
                translation="Lý Hi Thánh",
                category="character",
                rejected_aliases=["Lý Hý Thánh"],
            ),
        },
    )
    # "an" inside "bình an" matches as a whole word; inside "can" or "lanh" must NOT
    assert find_rejected_alias_usages(ctx, "Người can đảm lanh lợi.") == []
    hits = find_rejected_alias_usages(ctx, "Ông ta nhìn an và Lý Hý Thánh.")
    assert [h["rejected_alias"] for h in hits] == ["an", "Lý Hý Thánh"]
```

Append to `tests/test_hybrid_quality.py`:

```python
def test_normalize_hybrid_chunk0_header_and_verify_header_guard() -> None:
    from dich_truyen_agent.orchestrator.hybrid_quality import (
        normalize_hybrid_chunk0_header,
    )

    assert (
        normalize_hybrid_chunk0_header("# Chương 1068: Hỏi Đạo\n\nNội dung.", 1077)
        == "# Chương 1077: Hỏi Đạo\n\nNội dung."
    )
    assert (
        normalize_hybrid_chunk0_header("Chương 1068 - Hỏi Đạo\nNội dung.", 1077)
        == "# Chương 1077: Hỏi Đạo\n\nNội dung."
    )
    assert (
        normalize_hybrid_chunk0_header("# Hỏi Đạo Kiếm Tâm\n\nNội dung.", 1077)
        == "# Chương 1077: Hỏi Đạo Kiếm Tâm\n\nNội dung."
    )

    ctx = GlossaryContext(chapter_id=1077, terms={})
    raw = "道" * 300
    no_header = "Trần Bình An bước đi rất chậm. " * 25
    ver = verify_chunk_translation(
        raw, no_header, ctx, is_continuation=False, chapter_id=1077
    )
    assert ver.ok is False
    assert ver.header_ok is False
    assert "bad_header" in ver.reasons
    assert ver.bad_lines[0]["line"] == 1

    ver_cont = verify_chunk_translation(
        raw, no_header, ctx, is_continuation=True, chapter_id=1077
    )
    assert ver_cont.header_ok is True


def test_vietnamese_iy_folding_and_canonicalize_glossary_orthography() -> None:
    from dich_truyen_agent.orchestrator.hybrid_quality import (
        canonicalize_glossary_orthography,
        fold_vietnamese_iy,
    )

    # Nuclear sole vowel i/y folds identically with tone preserved
    assert fold_vietnamese_iy("Lý Hy Thánh") == fold_vietnamese_iy("Lý Hi Thánh")
    assert fold_vietnamese_iy("Kỳ Lân") == fold_vietnamese_iy("Kì Lân")
    assert fold_vietnamese_iy("Mỹ Nhân") == fold_vietnamese_iy("Mĩ Nhân")
    assert fold_vietnamese_iy("Sỹ Tử") == fold_vietnamese_iy("Sĩ Tử")
    # Off-glides / diphthongs MUST NOT fold
    assert fold_vietnamese_iy("tai") != fold_vietnamese_iy("tay")
    assert fold_vietnamese_iy("mai") != fold_vietnamese_iy("may")
    assert fold_vietnamese_iy("hải") != fold_vietnamese_iy("hãy")
    assert fold_vietnamese_iy("tui") != fold_vietnamese_iy("tuy")

    ctx = GlossaryContext(
        chapter_id=1078,
        terms={
            "李希圣": GlossaryContextTerm(
                translation="Lý Hi Thánh",
                category="character",
                is_canonical=True,
            ),
            "麒麟": GlossaryContextTerm(
                translation="Kì Lân",
                category="other",
            ),
            # Ambiguous pair sharing the same folded key must be skipped
            "奇人A": GlossaryContextTerm(translation="Kì Nhân", category="other"),
            "奇人B": GlossaryContextTerm(translation="Kỳ Nhân", category="other"),
        },
    )
    out = canonicalize_glossary_orthography(
        "Lý Hy Thánh cưỡi Kỳ Lân, gặp Kỳ Nhân đưa tay lên tai.", ctx
    )
    assert "Lý Hi Thánh" in out
    assert "Kì Lân" in out
    assert "Kỳ Nhân" in out  # ambiguous key untouched
    assert "đưa tay lên tai" in out


def test_replace_residual_multiword_rejected_aliases() -> None:
    from dich_truyen_agent.orchestrator.hybrid_quality import (
        replace_residual_multiword_rejected_aliases,
    )

    ctx = GlossaryContext(
        chapter_id=10,
        terms={
            "陈平安": GlossaryContextTerm(
                translation="Trần Bình An",
                category="character",
                rejected_aliases=["Trần An", "An"],
            )
        },
    )
    fixed, count = replace_residual_multiword_rejected_aliases(
        "Trần An gọi An đi cùng Trần Bình An.", ctx
    )
    assert count == 1
    assert fixed == "Trần Bình An gọi An đi cùng Trần Bình An."
```

- [ ] **Step 2: Run tests to verify they fail**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_glossary.py::test_find_rejected_alias_usages_uses_unicode_word_boundaries tests/test_hybrid_quality.py::test_normalize_hybrid_chunk0_header_and_verify_header_guard tests/test_hybrid_quality.py::test_vietnamese_iy_folding_and_canonicalize_glossary_orthography tests/test_hybrid_quality.py::test_replace_residual_multiword_rejected_aliases -v
```
Expected: FAIL

- [ ] **Step 3: Implement minimal edits in `glossary.py` and `hybrid_quality.py`**

In `src/dich_truyen_agent/glossary.py`, replace `find_rejected_alias_usages`:

```python
def find_rejected_alias_usages(
    context: GlossaryContext,
    text: str,
) -> list[dict[str, str]]:
    usages = []
    for term, context_term in context.terms.items():
        for alias in context_term.rejected_aliases:
            if not alias or alias == context_term.translation:
                continue
            pattern = re.compile(rf"(?<!\w){re.escape(alias)}(?!\w)")
            if not pattern.search(text):
                continue
            usages.append(
                {
                    "term": term,
                    "expected_translation": context_term.translation,
                    "rejected_alias": alias,
                }
            )
    return usages
```

In `src/dich_truyen_agent/orchestrator/hybrid_quality.py`:
- Import `normalize_staged_chapter_header` from `dich_truyen_agent.text_norm`.
- Add regexes & folding maps:
```python
_MISMATCHED_CH_HEADER_RE = re.compile(
    r"^#*\s*(?:Chương|Chuong)\s+\d+(?!\d)\s*(?:[:.\-–—]\s*(.*))?$",
    re.IGNORECASE,
)
_SHORT_HASH_TITLE_RE = re.compile(r"^#\s+([^#\n]{1,120})$")
_IY_FOLD_MAP = str.maketrans(
    {
        "y": "i",
        "ý": "í",
        "ỳ": "ì",
        "ỷ": "ỉ",
        "ỹ": "ĩ",
        "ỵ": "ị",
        "Y": "I",
        "Ý": "Í",
        "Ỳ": "Ì",
        "Ỷ": "Ỉ",
        "Ỹ": "Ĩ",
        "Ỵ": "Ị",
    }
)
_NUCLEAR_IY_SYLLABLE_RE = re.compile(
    r"(?<!\w)(qu|ngh|ng|nh|ch|gh|gi|kh|ph|th|tr|[bcdđghklmnpqrstvx])([yýỳỷỹỵ])(?!\w)",
    re.IGNORECASE,
)
```
- Add `header_ok: bool = True` field to `ChunkVerificationResult`.
- Add functions:
```python
def normalize_hybrid_chunk0_header(text: str, chapter_id: int) -> str:
    """Normalize Chunk 0 header for hybrid mode, rewriting mismatched source-ordinal headings."""
    if not text or not text.strip():
        return text
    trailing_newline = text.endswith(("\n", "\r"))
    normalized = normalize_staged_chapter_header(text, chapter_id)
    lines = normalized.splitlines()
    if not lines:
        return normalized
    if not re.match(rf"^# (?:Chương|Chuong) {chapter_id}(?!\d)", lines[0]):
        m_ord = _MISMATCHED_CH_HEADER_RE.match(lines[0].strip())
        if m_ord is not None:
            subtitle = (m_ord.group(1) or "").strip()
            lines[0] = (
                f"# Chương {chapter_id}: {subtitle}"
                if subtitle
                else f"# Chương {chapter_id}"
            )
            if len(lines) >= 2 and lines[1].strip() != "":
                lines.insert(1, "")
            elif len(lines) >= 2:
                lines[1] = ""
        elif len(lines) >= 2 and lines[1].strip() == "":
            m_hash = _SHORT_HASH_TITLE_RE.match(lines[0].strip())
            if m_hash is not None:
                lines[0] = f"# Chương {chapter_id}: {m_hash.group(1).strip()}"
    result = "\n".join(lines)
    if trailing_newline:
        result += "\n"
    return result


def fold_vietnamese_iy(text: str) -> str:
    """Fold tone-preserving nuclear y->i at the end of a consonant-onset syllable without touching diphthongs."""
    return _NUCLEAR_IY_SYLLABLE_RE.sub(
        lambda m: m.group(1) + m.group(2).translate(_IY_FOLD_MAP), text
    )


def canonicalize_glossary_orthography(
    text: str, glossary_context: GlossaryContext
) -> str:
    """Rewrite unambiguous multi-word glossary variants differing only in nuclear i/y to canonical spelling."""
    if not text or not glossary_context.terms:
        return text
    by_folded: dict[str, set[str]] = {}
    for ctx_term in glossary_context.terms.values():
        canonical = ctx_term.translation.strip()
        if len(canonical.split()) < 2:
            continue
        key = fold_vietnamese_iy(canonical).casefold()
        by_folded.setdefault(key, set()).add(canonical)
    canonical_map = {
        key: next(iter(vals))
        for key, vals in by_folded.items()
        if len(vals) == 1
    }
    if not canonical_map:
        return text

    result = text
    for folded_key, canonical in sorted(
        canonical_map.items(), key=lambda item: (-len(item[1]), item[1])
    ):
        words = folded_key.split()
        # Match each word allowing nuclear i<->y alternation with matching tone
        word_patterns: list[str] = []
        for w in words:
            m = _NUCLEAR_IY_SYLLABLE_RE.fullmatch(w)
            if m is not None:
                onset, vowel = m.group(1), m.group(2)
                alt = {
                    "i": "[iy]",
                    "í": "[íý]",
                    "ì": "[ìỳ]",
                    "ỉ": "[ỉỷ]",
                    "ĩ": "[ĩỹ]",
                    "ị": "[ịỵ]",
                }.get(vowel.casefold(), re.escape(vowel))
                word_patterns.append(re.escape(onset) + alt)
            else:
                word_patterns.append(re.escape(w))
        pat = re.compile(
            r"(?<!\w)" + r"\s+".join(word_patterns) + r"(?!\w)", re.IGNORECASE
        )

        def _repl(match: re.Match[str], target: str = canonical) -> str:
            return target if match.group(0) != target else match.group(0)

        result = pat.sub(_repl, result)
    return result


def replace_residual_multiword_rejected_aliases(
    text: str, glossary_context: GlossaryContext
) -> tuple[str, int]:
    """Deterministically replace word-bounded multi-word rejected aliases with canonical translation."""
    pairs: dict[str, set[str]] = {}
    for ctx_term in glossary_context.terms.values():
        expected = ctx_term.translation.strip()
        if not expected:
            continue
        for alias in ctx_term.rejected_aliases:
            cleaned = alias.strip()
            if len(cleaned.split()) < 2 or cleaned == expected:
                continue
            pairs.setdefault(cleaned, set()).add(expected)
    unambiguous = [
        (alias, next(iter(targets)))
        for alias, targets in pairs.items()
        if len(targets) == 1
    ]
    if not unambiguous:
        return text, 0
    total = 0
    result = text
    for alias, expected in sorted(
        unambiguous, key=lambda item: (-len(item[0]), item[0])
    ):
        pat = re.compile(rf"(?<!\w){re.escape(alias)}(?!\w)")
        result, n = pat.subn(expected, result)
        total += n
    return result, total
```
- Update `verify_chunk_translation` signature & header guard:
```python
def verify_chunk_translation(
    raw_text: str,
    translated_text: str,
    glossary_context: GlossaryContext,
    *,
    is_continuation: bool = False,
    style_tone: str = "",
    chapter_id: int | None = None,
) -> ChunkVerificationResult:
```
  After initializing `reasons: list[str] = []`, add:
```python
    header_ok = True
    if chapter_id is not None and not is_continuation:
        first_line = lines[0] if lines else ""
        if (
            not re.match(rf"^# (?:Chương|Chuong) {chapter_id}(?!\d)", first_line)
            or len(lines) < 2
            or lines[1] != ""
        ):
            header_ok = False
            reasons.append("bad_header")
            if lines:
                _queue_bad_line(1, f"bad_header:expected_chapter_{chapter_id}")
```
  Include `header_ok` in `ok = header_ok and length_ratio_ok and ...` and pass `header_ok=header_ok` to `ChunkVerificationResult(...)`.

- [ ] **Step 4: Run tests to verify they pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_glossary.py tests/test_hybrid_quality.py -v
```
Expected: PASS

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
git add src/dich_truyen_agent/glossary.py src/dich_truyen_agent/orchestrator/hybrid_quality.py tests/test_glossary.py tests/test_hybrid_quality.py
git commit -m "feat(v2.11.1): add Chunk-0 header guard, nuclear i/y canonicalization, and word-boundary alias safety net"
```

---

### Task 5: Wire Phase 1 Optimizations & 3-Layer Guards into `HybridTranslationPipeline` (`hybrid.py`)

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/hybrid.py`
- Modify: `tests/test_hybrid_orchestrator.py`

- [ ] **Step 1: Write failing integration tests in `tests/test_hybrid_orchestrator.py`**

Append to `tests/test_hybrid_orchestrator.py`:

```python
def test_hybrid_static_chapter_glossary_and_oversized_fallback(
    tmp_path: Path,
) -> None:
    raw = "\n\n".join(["陈平安" + "甲" * 1800, "剑气" + "乙" * 1800, "青云宗" + "丙" * 1800])
    ws = _setup_workspace(tmp_path, {4: raw})
    run_dir = ws / "reports" / "runs" / "11111111-1111-4111-8111-111111111111"
    run_dir.mkdir(parents=True)
    cfg = OrchestratorConfig(
        run_id="11111111-1111-4111-8111-111111111111",
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_chunk_threshold_cjk=3000,
        hybrid_chunk_target_cjk=2500,
        hybrid_glossary_mode="off",
    )
    summary = RunSummary(
        run_id=cfg.run_id,
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=[],
    )
    tracer = ActivityTracer(run_dir, summary)
    journal = AttemptJournal(run_dir / "attempts.sqlite")
    seen_calls: list[dict[str, Any]] = []

    class _FakeMgr:
        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

    class _FakeRunner:
        cjk_logit_bias_tokens = 20572

        def translate_text(self, **kwargs: Any) -> LocalCompletionResult:
            seen_calls.append(kwargs)
            idx = len(seen_calls) - 1
            body = "Trần Bình An cầm Kiếm Khí tới Thanh Vân Tông. " * 110
            content = f"# Chương 4: Thử\n\n{body}" if idx == 0 else body
            return LocalCompletionResult(
                content=content,
                wall_seconds=1.0,
                prompt_tokens=1000,
                cached_tokens=0 if idx == 0 else 650,
                completion_tokens=400,
                decode_tok_per_s=82.0,
            )

        def repair_lines(self, **kwargs: Any) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
            return [], LocalCompletionResult(content="{}", wall_seconds=0.1)

    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=ws,
        run_dir=run_dir,
        tracer=tracer,
        journal=journal,
        llama_manager=_FakeMgr(),
        llama_runner=_FakeRunner(),
    )
    res = pipe.run_translation_loop()
    assert res["status"] == "completed"
    assert len(seen_calls) >= 2
    sys_gloss_values = [c["system_glossary_context_text"] for c in seen_calls]
    assert sys_gloss_values[0] and len(set(sys_gloss_values)) == 1
    assert "陈平安" in sys_gloss_values[0]
    assert "剑气" in sys_gloss_values[0]
    assert "青云宗" in sys_gloss_values[0]
    assert tracer.summary.hybrid_summary["local_total_prompt_tokens"] >= 2000
    assert tracer.summary.hybrid_summary["local_total_cached_tokens"] >= 650
    assert tracer.summary.hybrid_summary["local_prompt_cache_hit_ratio"] > 0.0
    assert tracer.summary.hybrid_summary["cjk_logit_bias_tokens"] == 20572


def test_hybrid_post_escalation_repair_and_residual_alias_safety_net(
    tmp_path: Path,
) -> None:
    raw = "陈平安" + "走" * 350
    ws = _setup_workspace(
        tmp_path,
        {4: raw},
        conflicts=[
            GlossaryConflict(
                term="陈平安",
                existing_translation="Trần Bình An",
                existing_source="manual",
                proposed_translation="Trần An",
                proposed_source="chapter_1_proposal",
                chapter_id=1,
            )
        ],
    )
    run_dir = ws / "reports" / "runs" / "22222222-2222-4222-8222-222222222222"
    run_dir.mkdir(parents=True)
    cfg = OrchestratorConfig(
        run_id="22222222-2222-4222-8222-222222222222",
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
    )
    summary = RunSummary(
        run_id=cfg.run_id,
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=[],
    )
    tracer = ActivityTracer(run_dir, summary)
    journal = AttemptJournal(run_dir / "attempts.sqlite")
    repairs = {"n": 0}

    class _FakeMgr:
        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

    class _FakeRunner:
        cjk_logit_bias_tokens = 0

        def translate_text(self, **kwargs: Any) -> LocalCompletionResult:
            # Mismatched source ordinal header + persistent multi-word rejected alias
            body = "Trần An bước đi thật nhanh giữa màn đêm. " * 25
            return LocalCompletionResult(
                content=f"# Chương 999: Đêm Dài\n\n{body}",
                wall_seconds=1.0,
                prompt_tokens=300,
                completion_tokens=200,
                decode_tok_per_s=80.0,
            )

        def repair_lines(self, **kwargs: Any) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
            repairs["n"] += 1
            return [], LocalCompletionResult(content='{"patches": []}', wall_seconds=0.1)

    class _FakeEscSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 60.0) -> Any:
            import re
            from types import SimpleNamespace

            m = re.search(r"output_txt:\s*(\S+)", prompt)
            assert m is not None
            body = "Trần An bước đi trong sương mù lạnh giá. " * 25
            Path(m.group(1)).write_text(f"# Chương 999: Đêm Dài\n\n{body}", encoding="utf-8")
            return SimpleNamespace(exit_code=0, timed_out=False, cancelled=False, data={})

        def close(self) -> None:
            pass

    class _FakeAgy:
        def open_translation_session(self, **kwargs: Any) -> _FakeEscSession:
            return _FakeEscSession()

    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=ws,
        run_dir=run_dir,
        tracer=tracer,
        journal=journal,
        agy_runner=_FakeAgy(),
        llama_manager=_FakeMgr(),
        llama_runner=_FakeRunner(),
    )
    res = pipe.run_translation_loop()
    assert res["status"] == "completed"
    # Never fell through to Step 4 chapter_escalated
    assert tracer.summary.hybrid_summary["agy_chapters_routed"]["chapter_escalated"] == 0
    assert tracer.summary.hybrid_summary["residual_alias_replacements"] >= 1
    out_text = (ws / "translations" / "0004-ch4.txt").read_text(encoding="utf-8")
    assert out_text.startswith("# Chương 4: Đêm Dài\n\n")
    assert "Trần An" not in out_text
    assert "Trần Bình An" in out_text
```

- [ ] **Step 2: Run tests to verify they fail**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_hybrid_orchestrator.py::test_hybrid_static_chapter_glossary_and_oversized_fallback tests/test_hybrid_orchestrator.py::test_hybrid_post_escalation_repair_and_residual_alias_safety_net -v
```
Expected: FAIL

- [ ] **Step 3: Implement minimal edits in `src/dich_truyen_agent/orchestrator/hybrid.py`**

1. Import `canonicalize_glossary_orthography`, `normalize_hybrid_chunk0_header`, `replace_residual_multiword_rejected_aliases` from `dich_truyen_agent.orchestrator.hybrid_quality`.
2. In `_ensure_hybrid_summary`, add defaults:
```python
    hs.setdefault("local_total_prompt_tokens", 0)
    hs.setdefault("local_total_cached_tokens", 0)
    hs.setdefault("local_prompt_cache_hit_ratio", 0.0)
    hs.setdefault("cjk_logit_bias_tokens", 0)
    hs.setdefault("residual_alias_replacements", 0)
```
3. In `_is_adherence_acceptable`, include `ver.header_ok`:
```python
    core_ok = (
        ver.header_ok
        and ver.length_ratio_ok
        and ver.cjk_char_count == 0
        and ver.rejected_alias_count == 0
        and len(ver.missing_terms) <= 2
    )
```
4. Pass `llama_model=config.llama_model` to `LlamaServerRunner(...)` inside `HybridTranslationPipeline.__init__`.
5. In `_record_local_invocation`, accumulate prompt/cached tokens and ratio + `cjk_logit_bias_tokens`:
```python
            prompt_tok = int(getattr(res, "prompt_tokens", 0) or 0)
            cached_tok = int(getattr(res, "cached_tokens", 0) or 0)
            self.hs["local_total_prompt_tokens"] += prompt_tok
            self.hs["local_total_cached_tokens"] += cached_tok
            total_prompt = self.hs["local_total_prompt_tokens"]
            if total_prompt > 0:
                self.hs["local_prompt_cache_hit_ratio"] = round(
                    self.hs["local_total_cached_tokens"] / total_prompt, 4
                )
            bias_count = int(getattr(self.llama_runner, "cjk_logit_bias_tokens", 0) or 0)
            if bias_count > 0:
                self.hs["cjk_logit_bias_tokens"] = bias_count
```
6. Add helper `_postprocess_chunk_text(self, text: str, *, chapter_id: int, is_continuation: bool, ctx: Any) -> str`:
```python
    def _postprocess_chunk_text(
        self, text: str, *, chapter_id: int, is_continuation: bool, ctx: Any
    ) -> str:
        cleaned = (
            strip_duplicate_continuation_header(text)
            if is_continuation
            else normalize_hybrid_chunk0_header(text, chapter_id)
        )
        cleaned = normalize_cjk_punctuation(cleaned)
        cleaned = normalize_chunk_quotes(cleaned)
        cleaned = canonicalize_glossary_orthography(cleaned, ctx)
        return cleaned
```
7. Before the chunk loop in `run_translation_loop()`, compute chapter glossary once:
```python
                chapter_ctx = build_chapter_glossary_context(
                    self.workspace_root, cid, raw_text
                )
                chapter_ctx_yaml = _format_glossary_yaml(chapter_ctx)
```
   Pass `system_glossary_context_text=chapter_ctx_yaml` to `self.llama_runner.translate_text(...)`.
8. Call `self._postprocess_chunk_text(...)` and `verify_chunk_translation(..., chapter_id=None if is_cont else cid)` after initial local generation, after local repair, and after `_escalate_chunk_to_agy(...)`. On post-escalation failure when `esc_ver.length_ratio_ok and 0 < len(esc_ver.bad_lines) <= MAX_SURGICAL_BAD_LINES`, run 1 local `repair_lines(...)` pass and re-verify; if `not esc_ver.header_ok or not esc_ver.length_ratio_ok or esc_ver.cjk_char_count > 0`, set `need_full_agy = True` and break.
9. Right before `translated_chunks.append(text.strip())`, run:
```python
                    text, replaced_aliases = replace_residual_multiword_rejected_aliases(
                        text, ctx
                    )
                    if replaced_aliases > 0:
                        self.hs["residual_alias_replacements"] += replaced_aliases
```

- [ ] **Step 4: Run tests to verify they pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_hybrid_orchestrator.py -v
```
Expected: PASS

- [ ] **Step 5: Commit**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
git add src/dich_truyen_agent/orchestrator/hybrid.py tests/test_hybrid_orchestrator.py
git commit -m "feat(v2.11.1): wire static glossary prompting, post-escalation checks, and cache telemetry"
```

---

### Task 6: Bump Version to `2.11.1`, Update Docs / `.env.example`, Regenerate Adapters & Verify Full Suite

**Files:**
- Modify: `pyproject.toml`
- Modify: `uv.lock`
- Modify: `src/dich_truyen_agent/__init__.py`
- Modify: `tests/test_orchestrator_models.py`
- Modify: `.env.example`
- Modify: `ARCHITECTURE.md`
- Modify: `.harness/source/guides/shared-main-agent.md`
- Regenerate: `AGENTS.md`, `CLAUDE.md`

- [ ] **Step 1: Update version metadata and docs**

- `pyproject.toml`: `version = "2.11.1"`
- `src/dich_truyen_agent/__init__.py`: `__version__ = "2.11.1"`
- `tests/test_orchestrator_models.py`: update `test_package_version_and_quota_validation` to assert `"2.11.1"` and `"dich-truyen-agent/2.11.1"`.
- `.env.example`: replace `# DICH_TRUYEN_LLAMA_N_CPU_MOE=13` with:
  `# Auto when unset: enables --moe-cache-fit on >=48 GiB RAM, falls back to --n-cpu-moe 13`
  `# DICH_TRUYEN_LLAMA_N_CPU_MOE=`
- `ARCHITECTURE.md`: append concise `v2.11.1` note under the `v2.11` bullet referencing auto `--moe-cache-fit` (`>= 48 GiB` RAM), GGUF CJK `logit_bias`, static chapter `system_prompt` prefix cache, and 3-layer escalation guards.
- `.harness/source/guides/shared-main-agent.md`: note `auto --moe-cache-fit` on `>= 48 GiB` RAM in the `--engine <agy|hybrid>` bullet.

- [ ] **Step 2: Refresh lockfile & regenerate adapters**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv lock --offline
uv run python tools/sync_harness_adapters.py
```
Expected: lockfile updated cleanly, adapters rendered.

- [ ] **Step 3: Run all 6 repo quality gates**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv lock --check --offline
uv run python -m pytest -q
uv run ruff check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff format --check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
uv run python tools/check_privacy_hygiene.py
```
Expected: all 6 checks exit `0`.

- [ ] **Step 4: Commit**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
git add pyproject.toml uv.lock src/dich_truyen_agent/__init__.py tests/test_orchestrator_models.py .env.example ARCHITECTURE.md .harness/source/guides/shared-main-agent.md AGENTS.md CLAUDE.md
git commit -m "chore(v2.11.1): bump version, document auto --moe-cache-fit, and sync adapters"
```

---

### Task 7: Live Shadow-Workspace A/B Acceptance (`Ch.84–85` + `Ch.1075–1084`), Blind Judge & `v2.11.1` Report

**Files:**
- Create: `docs/benchmarks/2026-12-25-v2111-hybrid-acceptance.md`

- [ ] **Step 1: Smoke-check real GGUF CJK vocab extraction (`0` GPU, `0` quota)**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -c "import os, pathlib; from dich_truyen_agent.orchestrator.runners.gguf_vocab import extract_cjk_token_ids; p = pathlib.Path(os.environ['USERPROFILE']) / '.local/llama-server/models/gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf'; ids = extract_cjk_token_ids(p); print('cjk_tokens:', len(ids))"
```
Expected: `cjk_tokens: 20572`

- [ ] **Step 2: Clone isolated shadow workspaces under `.tmp/v2111-acceptance/` (never touch `books/kiem-lai`)**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python tools/clone_book_benchmark.py --source books/kiem-lai --dest .tmp/v2111-acceptance/ch84-85 --chapters 84-85
uv run python tools/clone_book_benchmark.py --source books/kiem-lai --dest .tmp/v2111-acceptance/ch1075-1084 --chapters 1075-1084
```
Expected: two isolated shadow workspaces created under `.tmp/v2111-acceptance/`.

- [ ] **Step 3: Run `orchestrate --engine hybrid` (`translate` → `qa`) on both slices**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python main.py orchestrate --workspace .tmp/v2111-acceptance/ch84-85 --start-at translate --stop-after qa --engine hybrid -y
uv run python main.py orchestrate --workspace .tmp/v2111-acceptance/ch1075-1084 --start-at translate --stop-after qa --engine hybrid -y
```
Expected: both complete with `0` QA hard errors; collect `run_summary.json` metrics (`local_avg_decode_tok_per_s`, `local_prompt_cache_hit_ratio`, `cjk_logit_bias_tokens`, `residual_alias_replacements`, `local_chunks`, `agy_chapters_routed`, `total_usage`).

- [ ] **Step 4: Run isolated Blind Judge subagent(s) (Token Protection: Main Agent never reads raw/translated chapters)**

Dispatch isolated `research` subagent(s) with randomized anonymous labels (`Candidate A` vs `Candidate B`) comparing `.tmp/v2111-acceptance/<slice>/translations/` vs `books/kiem-lai/translations/` on the 5-axis rubric (Ngữ nghĩa 25%, Độ mượt 25%, Tiên hiệp 20%, Xưng hô 15%, Ngữ pháp/Ngoặc 15%).

- [ ] **Step 5: Write sanitized report `docs/benchmarks/2026-12-25-v2111-hybrid-acceptance.md`, clean up `.tmp/v2111-acceptance/`, check hygiene, and commit**

Write the comparison table against `v2.11.0` (`9420e91`) covering all 7 metrics from §7.2 of the spec, using `%USERPROFILE%` (no personal OS paths). Then:

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
Remove-Item -Recurse -Force .tmp/v2111-acceptance
uv run python tools/check_privacy_hygiene.py
git add docs/benchmarks/2026-12-25-v2111-hybrid-acceptance.md
git commit -m "docs(benchmarks): add v2.11.1 hybrid A/B acceptance report"
```
Expected: `privacy hygiene check passed` and clean commit.
