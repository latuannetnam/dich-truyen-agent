---
name: "ag-orchestrate-book"
description: "Use when running the orchestrate-book phase of the Chinese-to-Vietnamese novel translation pipeline in the ag harness."
metadata:
  short-description: "Use when running the orchestrate-book phase of the Chinese-to-Vietnamese novel translation pipeline in the ag harness."
---

<!-- GENERATED from .harness/source by tools/sync_harness_adapters.py. Do not edit directly. -->

# AG-Orchestrate Book

Execute and supervise the deterministic LangGraph Chinese-to-Vietnamese novel translation pipeline across crawl, translation, QA, and export phases.

## Overview

The orchestrator manages the full book lifecycle through deterministic workspace gates and supervised child processes:
- Deterministic code discovers, crawls, verifies staging, promotes chapters, runs QA, and exports ebooks.
- A fresh Antigravity process translates one chapter at a time into isolated attempt-scoped staging.
- LangGraph checkpoints state in SQLite per run (`reports/runs/<run_id>/checkpoint.sqlite`).
- Human approval decisions pause cleanly for review and resume on unchanged evidence.

## CLI Usage

### 1. Unified Single-Command Novel Creation & Run (Recommended)

Run a new novel directly from its source URL through crawl, translation, QA, and export in one command:

```powershell
$env:PYTHONUTF8=1
uv run python main.py orchestrate --url "<source-url>" --slug <book-slug> --style <style> [--limit <N>] [--formats epub,pdf] [-y]
```

- `--style`: Required for new workspaces (`tien_hiep`, `mat_the`, `do_thi`, `general`). Recommend a style profile and confirm with the user before running.
- `--limit <N>`: Freezes the workspace to the first `N` chapters of the discovered source novel, writing provenance to `reports/source-scope.yaml`.
- `-y`, `--yes`: Clean-only auto-approval policy (auto-approves gates only if there are zero warnings and zero errors).

### 2. Existing Workspace Execution

Start or resume an existing book workspace through the remaining lifecycle (crawl -> translate -> QA -> export):

```powershell
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> [-y]
```

Defaults: `--start-at auto`, `--stop-after export`, Zero-Config Adaptive session sizing (`batch_size` unset; auto-scales chapters per warm session to a `120,000`-token context budget).

### 3. Bounded Phase Spans

Run only specific phases of the workflow:

```powershell
# Crawl only
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> --start-at crawl --stop-after crawl

# Translate only
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> --start-at translate --stop-after translate

# QA audit only
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> --start-at qa --stop-after qa

# Export ebooks only
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> --start-at export --stop-after export

# Translate through QA
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> --start-at translate --stop-after qa
```

Valid phases in order: `crawl` -> `translate` -> `qa` -> `export`.

### 4. Resuming and Approval Decisions

When a run pauses for manual review (crawl or QA approval with warnings), it exits with code 2:

```powershell
# Inspect the pending review report
# (e.g. reports/crawl.yaml or reports/qa-report.yaml)

# Resume with approval
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> --resume --decision approve

# Resume with rejection (halts run as blocked)
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> --resume --decision reject

# Resume an interrupted translation batch without decision
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> --resume
```

### 5. Tuning Models, Quota Floors, and Timeouts

```powershell
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> `
  --start-at translate --stop-after translate `
  --chapter-timeout 1800 `
  --agent-timeout 1800 `
  --formats epub,azw3 `
  --agy-model gemini-4-neon-high `
  --agy-escalation-model gemini-4-neon-medium `
  --agy-translation-model gemini-helium-medium `
  --seed-chapters 3 `
  --quota-floor-5h 0.10 `
  --quota-floor-weekly 0.10 `
  --auto-approve
```

- `--batch-size`: Optional fixed chapter count override between graph checkpoints (default unset: Zero-Config Adaptive mode dynamically fills each warm session up to `120,000` tokens based on raw Hanzi length and per-turn telemetry).
- `--chapter-timeout`: Wall-clock timeout in seconds per chapter translation turn (default `1800`).
- `--agy-model`: Global / profile-repair model slug (default `gemini-4-neon-high`).
- `--agy-escalation-model`: Model slug for metadata translation, seed chapters, and retry escalations (default `gemini-4-neon-medium`).
- `--agy-translation-model`: Bulk chapter translation model slug for `attempt == 1` beyond seed chapters (default `gemini-helium-medium`).
- `--agy-fallback-model`: Cross-family fallback model slug for `attempt >= 3` and fast-fail API recitation/copyright blocks (default `claude-sonnet-5-5-medium`; set `none` to disable).
- `--seed-chapters`: Number of initial chapters translated with `--agy-escalation-model` before switching to `--agy-translation-model` (default `3`; set `0` to disable).
- `--quota-floor-5h`: Minimum remaining 5-hour quota fraction before pausing or auto-waiting for reset (default `0.10`).
- `--quota-floor-weekly`: Minimum remaining weekly quota fraction before pausing safely (`exit code 2`) (default `0.10`).
- `--no-quota-wait`: Pause immediately (`exit code 2`) instead of sleeping until the 5-hour quota window resets.
- `--auto-approve`: Automatically approve crawl/QA gates with zero findings (refuses warnings).
- `--engine <agy|hybrid|auto>`: Translation engine (default `auto` in `v2.13.0`; uses bundled `templates/calibration/v2130-gemma4-26b-qat.json` unless overridden in `.env`, routing to `hybrid easy-v2` + Single-Writer Streaming QA or pure cloud `agy`; pass `--engine agy` for pure cloud).
- `--hybrid-quality-profile <legacy|balanced|easy>`: Hybrid quality profile (default `easy` -> `easy-v2` for `auto`/`hybrid`; `legacy` for `--engine agy`; `easy-v1`, `balanced`, and `legacy` kept for compatibility/rollback).
- `--hybrid-qa-mode <selective|full>`: Bilingual semantic QA scope for `auto`/`easy` (default `selective`).
- `--qa-repair <report|auto>`: Post-save final QA repair mode (default `auto` for `easy-v1`/`easy-v2`; new QA-only runs default to `report`).
- `--qa-repair-manifest <path>`: Operator-supplied recovery manifest (only allowed with `--start-at qa --stop-after qa` on a content-blocked group).
- `--allow-harness-permission-bypass`: Explicit opt-in flag to bypass harness interactive prompts.

For step-by-step `--engine auto`, `easy-v2`, Single-Writer Streaming QA, GPU/VRAM preflight, milestone monitoring, `needs_repair` recovery, and rollback procedures, follow `docs/runbooks/v212-easy-hybrid-and-auto-operations.md`.

## Status and Exit Codes

| Exit Code | Status | Meaning |
| --- | --- | --- |
| 0 | `completed` | Requested phase span completed successfully. |
| 2 | `paused` | Manual review / approval required. Inspect report and resume with `--decision`. |
| 3 | `blocked` | Missing prerequisite gate, chapter gap, or unrecoverable error. Fix prerequisite before rerunning. |
| 1 | `error` | Unexpected runtime error. |

## Context Protection & Guardrails

- **Never read raw Chinese or full translation chapters into your Main Agent session.** Trust the compact CLI output and report files (`reports/runs/<run_id>/run_summary.json`).
- **Never use external LLM APIs.** All translations are performed by native child processes managed by the orchestrator.
- When Cowork runs on Linux, execute with:
  ```bash
  UV_CACHE_DIR=/tmp/uv-cache uv run --isolated --python 3.13 main.py orchestrate --workspace books/<book-slug>
  ```
