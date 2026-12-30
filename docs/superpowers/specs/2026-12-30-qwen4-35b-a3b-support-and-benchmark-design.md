# Qwen4-35B-A3B Native Runner Support & Staged A/B Benchmark Design

**Date:** `2026-12-30`
**Branch:** `feat/qwen4-experiment`
**Baseline:** `books/long-tang-clean-60` (Gemma-4-26B-A4B QAT, `v2.12.0`, `easy-v1`, commit `c1bb003`)

## 1. Purpose & Scope

Add backward-compatible native support for `Qwen4-35B-A3B` (`qwen4exp` split GGUF + lazy SSD Engram + built-in MTP + non-thinking chat template) to `LlamaServerManager`, without altering `easy-v1` translation logic, glossary mining, or QA semantics. Evaluate Qwen4 against Gemma 4 using a controlled 3-gate staged benchmark on *Long Tạng* (*龙藏*).

## 2. Native Runner Architecture

1. **GGUF Binary Capability Inspection (`src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py`):**
   - Introduce frozen dataclass `GgufModelCapabilities(architecture, has_ple_engram, builtin_mtp_layers, split_count)`.
   - Implement `inspect_gguf_capabilities(gguf_path)` with memoization keyed by `(resolved_path, size, mtime_ns)`.
   - Skip large arrays and unrelated strings (`tokenizer.ggml.tokens`, `merges`, `chat_template`) in `< 1 ms` while reading `general.architecture`, `<arch>.embedding_length_per_layer_input`, `<arch>.ple.ngram_size`, `<arch>.nextn_predict_layers`, and `split.count`.
   - Implement `expected_gguf_shard_paths(gguf_path, split_count)` matching `-(idx:05d)-of-(total:05d).gguf`.
2. **Adaptive `llama-server` Flags (`src/dich_truyen_agent/orchestrator/runners/llama_server.py`):**
   - Safely inspect GGUF metadata; fall back to default `GgufModelCapabilities()` on missing/invalid/tiny dummy files so existing unit tests and non-GGUF mocks remain unchanged.
   - **Gemma 4 (`has_ple_engram=False`, `builtin_mtp_layers=0`):** Preserve exact existing command (`--load-mode none`, `-md <mtp> --spec-type draft-mtp`).
   - **Qwen 4 (`has_ple_engram=True`, `builtin_mtp_layers=1`):**
     - Load mode (auto `--moe-cache-fit` on `>= 48 GiB` RAM): omit `-ngl 99`, `--load-mode`, and `-ot`, and pass `--lazy-mode on --no-reasoning-preserve --moe-cache-fit --moe-cache-cpu-share 0.90` so `common_moe_cache_fit` auto-configures `-cmoe`, `--moe-cache-mib`, and Direct-I/O `-lm dio` without PCIe shared-memory thrashing.
     - Load mode (explicit `--llama-n-cpu-moe` or `< 48 GiB` RAM): pass `-ngl 99 --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --n-cpu-moe <N>`.
     - Thinking suppression: rely on `--reasoning off --reasoning-budget 0 --no-reasoning-preserve` (no deprecated `--chat-template-kwargs`).
     - GPT-2 byte-level BPE `logit_bias`: decode `tokenizer.ggml.model == "gpt2"` entries via GPT-2's `bytes_to_unicode()` inverse before CJK/East-Asian matching (`65,695` tokens on Qwen4, skipping single-byte partial tokens).
     - Built-in MTP: when no external `-md` file is used and `not mtp_disabled`, pass `--spec-type draft-mtp --spec-draft-n-max 2`.
     - Sampling: retain `EASY_SAMPLING` (`temp=0.2, top_p=0.95, top_k=64, min_p=0.05`) without `presence_penalty=1.5` to prevent pronoun/canonical term drift or language mixing.
3. **Validation & `.env` Override Handling (`models.py`, `cli.py`, `hybrid.py`, `book_router.py`):**
   - Add `llama_mtp_model_explicit: bool = False` to `OrchestratorConfig` and `RunPolicy`.
   - Support `--llama-mtp-model builtin` (and `auto`) to clear an `.env`-pinned external MTP path while keeping built-in MTP enabled; `none`/`off`/`false`/`0` continues disabling all MTP.
   - Validate all shards exist before spawning split GGUF models (`split_count > 1`).
   - If an external `-md` MTP file's `general.architecture` differs from the main model's architecture: ignore it and fall back to built-in MTP when `mtp_model_explicit=False` (`.env` fallback); raise `LlamaServerUnavailableError` when `mtp_model_explicit=True`.

## 3. Staged 3-Gate Benchmark Protocol

- **Model artifact:** `unsloth/Qwen4-35B-A3B-GGUF` (`UD-Q4_K_XL`, 2 shards totaling `36,616,810,784` bytes / `34.10 GiB`) stored under `%USERPROFILE%\.local\llama-server\models\Qwen4-35B-A3B-UD-Q4_K_XL\`, verified by byte size and SHA-256.
- **Gate 0 — Technical Smoke (~1 min):** Verify GGUF detection, `12 GB` VRAM fit at `ctx=16384`, `cjk_logit_bias_tokens > 0`, no `<think>` or East-Asian leakage, and `draft_accepted > 0`.
- **Gate 1 — Controlled 20-Chapter Micro-Benchmark (~15 min):** `.tmp-bench/long-tang-qwen4-20` inheriting chapters `1..3` seed translations and the 23 seed glossary terms from `books/long-tang-clean-60` (read-only copy). Run `4..20` local + `final_qa`. Go/No-Go requires `qa-report` `error_count == 0`, `0` `modern_pronoun` warnings, `<= 3/17` escalations, `0` crashes, `>= 35 tok/s`, and blind quality mean `>= 7.5/10` (within `1.0` point of Gemma 4 on chapters `4, 10, 18`).
- **Gate 2 — Full 60-Chapter Independent Benchmark (~50 min):** `.tmp-bench/long-tang-qwen4-60` reset to raw-only (no seed translations or glossary inherited). Run `1..60` via `--engine hybrid --hybrid-quality-profile easy --hybrid-qa-mode selective --qa-repair auto --llama-mtp-model builtin -y`. Publish full 15-metric + blind 5-chapter (`6, 15, 28, 42, 56`) evaluation report to `docs/benchmarks/2026-12-30-qwen4-vs-gemma4-v2120-benchmark.md`.

## 4. Safety & Hygiene Constraints

- Keep `books/*` untouched (read-only copies into `.tmp-bench/` only).
- Do not read raw Chinese or full translated Vietnamese prose into the Main Agent context; blind literary scoring runs inside isolated subagents.
- Run a WSL Docker GPU watchdog daemon during GPU phases and verify `NO_LLAMA_SERVER` after each phase.
- Enforce zero personal paths, OS usernames, or secrets in tracked files (`tools/check_privacy_hygiene.py`).
