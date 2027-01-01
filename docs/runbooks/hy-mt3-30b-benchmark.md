# Hy-MT3-30B-A3B vs Gemma 4 26B-A4B QAT Benchmark Runbook

Operational reference for the isolated `tools.hybrid_benchmark.hy30` suite. All commands run from the repository root with `PYTHONUTF8=1` and a local `UV_CACHE_DIR`. Do not commit `.tmp-bench/`, downloaded weights, raw chapters, translations, or private run artifacts.

## Benchmark closed

On 2027-01-01, Windows run `win-hy30-02` passed smoke and failed dev. Follow-up `win-hy30-r1-01` ended at `stop_structure`, with no candidate eligible for confirmation. Gemma 4 26B-A4B QAT remains the baseline. The Hy-MT3 GGUF and temporary scheduler files were removed. The private receipts, run logs and evidence were retained for offline reporting. The live commands below document the protocol for a separately authorized experiment. [T20-R1 results](../benchmarks/2027-01-01-hy-mt3-t20-r1-potential.md)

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

Gate 0 records synthetic checks in `smoke-evidence.json`, the gate receipt in
`receipts/smoke.json`, and the per-attempt server logs and process exit status
under `smoke/` inside the run directory. Use a new run ID for a new Gate 0
attempt after a final receipt. The current CLI supports the live Windows
smoke stage and T20. T21–T24 require their live handlers before execution.

### T20 · Dev Prompt Selection and Long Tang Pilot

Use the run ID with the passing Windows smoke receipt (`win-hy30-02` for the
current benchmark). T20 verifies the smoke evidence and model hashes before
opening the selected block. Pilot opens after dev writes a passing receipt and
an immutable candidate profile. A quota pause exits with code 2 and records the
reset time when available. Reissue the same stage after the reset to reuse
verified labels and grading responses. A call with unverified usage requires
reconciliation before replay.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-02 --stage dev
uv run --offline python -m tools.hybrid_benchmark.hy30 run --run win-hy30-02 --stage pilot
```

### T20-R1 · Hy-MT3 dev research on Windows

Use a fresh `win-hy30-r1-NN` run ID. The research CLI verifies the original
Windows smoke and dev evidence, the five saved Gemma outputs, the source
hashes, the style, the glossary snapshot and the predecessor. The same
GGUF is loaded at 8K. Grading requires native `agy` on PATH.

```powershell
$env:PYTHONUTF8 = 1
$env:UV_CACHE_DIR = "$PWD\.uv-cache"
$env:HY30_GGUF = "$PWD\.tmp-bench\hy-mt3-30b\models\Hy-MT3-30B-A3B-Q4_K_M.gguf"
uv run --offline python -m tools.hybrid_benchmark.hy30.potential --run win-hy30-r1-01 --step preflight
uv run --offline python -m tools.hybrid_benchmark.hy30.potential --run win-hy30-r1-01 --step screen
```

Screen evaluates four prompts on chapters 670–672. When it returns
`selected`, the confirm step runs the selected prompt on chapters 670–674
with a fresh seed. Apply the operator's GPU and quota approval before live
steps. Reuse a completed arm with `--resume`. Reconcile an interrupted arm
or unverified grading call before repeating it.

```powershell
uv run --offline python -m tools.hybrid_benchmark.hy30.potential --run win-hy30-r1-01 --step confirm
uv run --offline python -m tools.hybrid_benchmark.hy30.potential --run win-hy30-r1-01 --step report
```

If screen returns a terminal decision, proceed directly to `report`.
The report covers development data and has no authority over pilot gates.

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
