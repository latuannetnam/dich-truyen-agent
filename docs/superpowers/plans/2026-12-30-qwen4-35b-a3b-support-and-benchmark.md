# Qwen4-35B-A3B Native Runner Support & Benchmark Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add backward-compatible native Qwen4-35B-A3B (`qwen4exp`) support to `LlamaServerManager` and run the 3-gate staged A/B benchmark against Gemma-4-26B-A4B (`books/long-tang-clean-60`).

**Architecture:** Read GGUF v2/v3 metadata headers directly in `gguf_vocab.py` to detect PLE/Engram tensors, built-in MTP layers, and split shard count. Wire `--llama-mtp-model builtin` through `models.py`/`cli.py` and propagate `mtp_disabled`/`mtp_model_explicit` into `LlamaServerManager`.

**Tech Stack:** Python 3.13, Pydantic, struct (GGUF v3), pytest, ruff, `llama-server` (`v1.2.0-dev build 13689`).

---

- [ ] **Task 1:** Create `.worktrees/qwen4-experiment` (`feat/qwen4-experiment`), copy `.env`, verify baseline tests, commit spec + plan.
- [ ] **Task 2:** Implement `GgufModelCapabilities`, `inspect_gguf_capabilities`, and `expected_gguf_shard_paths` in `src/dich_truyen_agent/orchestrator/runners/gguf_vocab.py` (TDD in `tests/test_gguf_vocab.py`).
- [ ] **Task 3:** Wire native Qwen4 flags, split-shard check, MTP mismatch guard, and `--llama-mtp-model builtin` across `llama_server.py`, `models.py`, `cli.py`, `hybrid.py`, `book_router.py`, and `.env.example` (TDD in `tests/test_llama_server_runner.py`).
- [ ] **Task 4:** Run full offline quality suite (`uv lock --check --offline`, `pytest`, `ruff check`, `ruff format --check`, `sync_harness_adapters --check`, `check_privacy_hygiene.py`) and commit on `feat/qwen4-experiment`.
- [ ] **Task 5:** Download `unsloth/Qwen4-35B-A3B-GGUF` (`UD-Q4_K_XL` shards 1 & 2, `34.10 GiB`) to `%USERPROFILE%\.local\llama-server\models\Qwen4-35B-A3B-UD-Q4_K_XL\` and verify exact byte sizes + SHA-256 digests.
- [ ] **Task 6:** Clean WSL GPU memory, launch WSL Docker GPU watchdog daemon, and execute Gate 0 technical smoke test (`NO_LLAMA_SERVER` verified afterward).
- [ ] **Task 7:** Prepare `.tmp-bench/long-tang-qwen4-20` (inheriting seed chapters `1..3` + 23 seed glossary terms), run Gate 1 (`4..20` + `qa`), run isolated blind quality review on chapters `4, 10, 18`, and verify Go/No-Go gate.
- [ ] **Task 8:** Prepare `.tmp-bench/long-tang-qwen4-60` (raw-only reset), run Gate 2 (`1..60` + `qa`), tear down GPU watchdog, run isolated blind quality review on chapters `6, 15, 28, 42, 56`, write & commit `docs/benchmarks/2026-12-30-qwen4-vs-gemma4-v2120-benchmark.md`.
