# Hy-MT3-30B-A3B vs Gemma 4 26B-A4B QAT Benchmark Runbook

Operational reference for the isolated `tools.hybrid_benchmark.hy30` suite. All commands run from the repository root with `PYTHONUTF8=1` and a local `UV_CACHE_DIR`. Do not commit `.tmp-bench/`, downloaded weights, raw chapters, translations, or private run artifacts.

## Definitions

- **Branches:**
  - `G`: Baseline Gemma 4 26B-A4B QAT (`easy-v2` + MTP draft + `EASY_SAMPLING`, 16K slot).
  - `T`: Candidate Hy-MT3-30B-A3B Q4_K_M (`hy_v3`, MTP disabled, LoRA disabled, temperature `0.7`, top-p `1.0`, top-k disabled, min-p `0.0`, repeat penalty `1.0`, max output `4096`).
  - `A`: Pure cloud `agy` reference (`--engine agy`, `legacy-v2112`).
- **Product Stages:**
  - `D`: Raw normalized local draft before content repair (`D_mixed_tail` when consuming tail from a repaired earlier span).
  - `L`: Controlled local-only output after allowed local repairs, with zero cloud prose rescue.
  - `H0`: Pre-QA snapshot from an operational hybrid run (may include cloud rescue).
  - `H`: Final post-QA output after Streaming QA drain and transaction commit.
- **Exit Codes:** `0` completed, `2` paused (human decision / quota pause), `3` blocked (closed gate, missing prerequisite, digest mismatch, or invalid evidence), `1` unexpected system error.

## Pre-GPU CPU Verification

```powershell
$env:PYTHONUTF8 = 1
$env:UV_CACHE_DIR = "$PWD\.uv-cache"
uv run --offline python -m tools.hybrid_benchmark.hy30 offline-check --run cpu-check
```

Confirm `offline_ok=true`, `gpu_started=false`, `agy_calls=0`, `sealed_reads=0`, and `source_writes=0`.

## Conditional GPU Stages (Explicit Approval Required Per Stage)

Before each GPU stage, confirm the target machine, chapter scope, download size, and quota estimate with the operator. Never chain these stages into an unattended script.

### T19 · Model Check and Gate 0 (Windows)

Set `HY30_GGUF` to the verified local `Hy-MT3-30B-A3B-Q4_K_M.gguf` file (size `19502694048` bytes, SHA-256 `6e301af0e6d374ff16953dd61665c53e2993ef0b439e2d5ee28f1b6f6570bfea`) without modifying `.env`.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 prepare --run win-hy30-01
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage smoke
```

### T20 · Dev Prompt Selection and Long Tang Pilot

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage dev
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage pilot
```

### T21 · Local 45 (Windows)

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage local45
uv run --offline python -m tools.hybrid_benchmark.hy30 status --run win-hy30-01
```

### T22 · Hybrid 45 and Replay (Windows)

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage hybrid45
uv run --offline python -m tools.hybrid_benchmark.hy30 replay --run win-hy30-01
```

### T23 · Mac mini Verification (Separate Child Fingerprint)

Transfer only the allowlisted `mac-transfer/parent.json` manifest (no Windows paths, no chapter contents).

```bash
export PYTHONUTF8=1
export UV_CACHE_DIR="$PWD/.uv-cache"
export HY30_GGUF="$PWD/.tmp-bench/hy-mt3-30b/models/Hy-MT3-30B-A3B-Q4_K_M.gguf"
uv run --offline python -m tools.hybrid_benchmark.hy30 prepare --machine mac --run mac-hy30-01
uv run --offline python -m tools.hybrid_benchmark.hy30 run --machine mac --run mac-hy30-01 --stage mac10
uv run --offline python -m tools.hybrid_benchmark.hy30 report --machine mac --run mac-hy30-01
```

### T24 · Conditional 40-Chapter Continuous Run and Final Report

Run only after Gate 3 passes quality, coverage, sensitivity, and operational checks with a resolved `equivalent` or `noninferior` interval and explicit operator approval.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage continuous
uv run --offline python -m tools.hybrid_benchmark.hy30 replay --run win-hy30-01
uv run --offline python -m tools.hybrid_benchmark.hy30 report --run win-hy30-01
```

## Resume Rules

- Resume only an interrupted, same-machine, same-freeze stage: `uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-01 --stage hybrid45 --resume`.
- Never use `--resume` to open the next stage, change policy, or approve pending QA warnings.
- Completed branches (especially `A`) are reused from the ledger without re-execution. Dangling `intent` entries without `result` are surfaced as `unknown_usage` and never blindly retried.

## Reading Verdicts

- `equivalent`: Both 95% block-bootstrap CIs stay within `[-0.20, +0.20]` (L) and `[-0.15, +0.15]` (H), with all defect, note, bracket, and sensitivity checks passing.
- `noninferior`: Both lower bounds clear `-0.20` (L) and `-0.15` (H), with upper bound(s) exceeding the positive margin. Claim superiority only on stages with CI lower bound `> 0`.
- `uncertain`: At least one CI lower bound crosses below margin; blocks `continuous`.
- `incomplete`: Missing pairs, ratings, adjudication, or evidence; never coerced to `0`.
- `fail`: Mean score, axis margin, severe error count, note/QA/bracket check, or operational check failed.
