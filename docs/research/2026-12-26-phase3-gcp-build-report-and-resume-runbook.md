# Phase 3 (Gemma-4 26B-A4B Tiên Hiệp SFT) — Build Report, Quota Diagnosis & Resume Runbook

**Date:** 2026-12-26  
**Status:** Paused at **Step 3.2B** (GCP Quota Blocker) — Cloud resources cleaned up to **`$0.00/day`**; Step 3.1 local dataset preserved.  
**Related Spec:** [2026-12-25-phase3-gemma4-26b-tien-hiep-sft-design.md](../superpowers/specs/2026-12-25-phase3-gemma4-26b-tien-hiep-sft-design.md)

## 1. Executive Summary

| Stage | Status | Result / Notes |
| --- | --- | --- |
| **Step 3.0** LoRA Go/No-Go | Done | `GO`, recommended 2D Dense rank `64` (`205` modules, `87.22 tok/s`) |
| **Step 3.1** Local Dataset | Done (`$0.00`) | `2,520` records (`2,419` train / `101` val), `0` holdout leaks, preserved in `.tmp/phase3_sft/` |
| **Step 3.2A** Cloud Build Image + CPU Staging | Done (`$0.00` build) | `unsloth-gemma4:v1` (`6.97 GiB`) & `unsloth/gemma-4-26B-A4B-it` (`48.10 GiB`, 12 objects) built cleanly |
| **Step 3.2B** Vertex AI Canary (`10` steps) | **Blocked (HTTP 429)** | `custom_model_training_preemptible_cpus = 1` (need `>= 12` for `a2-highgpu-1g`) |
| **Cloud Cleanup** | Done | `0` objects in Phase 3 bucket, `0` AR images, `0` active Vertex AI jobs (`$0.00/day` ongoing) |

### Root Cause of Blocker

Submitting the Vertex AI Canary job (`a2-highgpu-1g`, `1 × NVIDIA_TESLA_A100` 40GB Spot, `12` vCPUs) failed immediately before VM provisioning with:

```text
429 RESOURCE_EXHAUSTED
The following quota metrics exceed quota limits: aiplatform.googleapis.com/custom_model_training_preemptible_cpus
```

A full read-only audit via Service Usage API and Cloud Quotas API revealed:

| Quota Metric (`aiplatform.googleapis.com` / `compute.googleapis.com`) | `us-central1` Limit | `quotaIncreaseEligibility` |
| --- | --- | --- |
| `CustomModelTrainingPreemptibleA100GPUsPerProjectPerRegion` | `1` (OK) | `ineligible` (`NOT_ENOUGH_USAGE_HISTORY`) |
| `CustomModelTrainingA2CPUsPerProjectPerRegion` (GLOBAL) | `-1` (unlimited, OK) | `ineligible` (`NOT_ENOUGH_USAGE_HISTORY`) |
| `CustomModelTrainingPreemptibleCPUsPerProjectPerRegion` | **`1`** (need `>= 12`) | `ineligible` (`NOT_ENOUGH_USAGE_HISTORY`) |
| `CustomModelTrainingCPUsPerProjectPerRegion` (On-Demand) | **`1`** | `ineligible` (`NOT_ENOUGH_USAGE_HISTORY`) |
| `CustomModelTrainingA100GPUsPerProjectPerRegion` (On-Demand) | `None` / `0` | `ineligible` (`NOT_ENOUGH_USAGE_HISTORY`) |
| `compute.googleapis.com` `PREEMPTIBLE_CPUS`, `A100`, `L4` | `0` / `None` | `ineligible` (`NOT_ENOUGH_USAGE_HISTORY`) |

The same `custom_model_training_preemptible_cpus = 1` cap applies to `asia-southeast1`, `europe-west4`, and `us-east1`, so switching regions cannot bypass it. An automated Cloud Quotas preference request (`1 → 16` vCPUs in `us-central1`) was immediately auto-capped back to `1`.

> **Note:** Billing is enabled and active (`open: true`), so unlocking Vertex AI requires either upgrading from Free Trial (if applicable) or submitting a manual Cloud Billing Support request to lift `NOT_ENOUGH_USAGE_HISTORY`.

---

## 2. Preserved Local Dataset (Step 3.1 — Ready to Reuse)

Stored locally under gitignored `$PWD/.tmp/phase3_sft/` (do **not** re-run Step 3.1 unless training corpus or prompts change):

| File | Size | SHA-256 |
| --- | --- | --- |
| `train.jsonl` | `61,149,566` bytes (`58.32 MiB`) | `41fc604bd1a9cc357085143aae4fd83b3be252c09b6d0e7f103c710735487c97` |
| `val.jsonl` | `2,498,722` bytes (`2.38 MiB`) | `4177ba34c33e90ca2912dbd727fa3861fb59bad4de5a8b49942d0345dc216fc7` |
| `manifest.json` | `1,494` bytes | — |
| `gcp_cost_ledger.jsonl` | `~2.6 KB` | — |

- **Records:** `2,520` total (`2,419` train / `101` val), `seed = 20261225`, `dropout_rate = 0.15`, `max_est_tokens = 7,900`, `sft_chunk_target_cjk = 2,000`.
- **Holdout protection:** `123` chapters strictly excluded (`kiem-lai`: `[1..20]`, `[74..95]`, `[1065..1095]`; `gou-zai-chu-sheng-mo-men-dang-ren-cai`: `[1494..1543]`); duplicate book `khai-cuc-hoang-co-thanh-the-v29-exact` excluded.
- **Estimated token distribution:** `p50 = 7,165` | `p90 = 7,726` | `p99 = 7,887` | `max = 7,900`.
- **Task breakdown:** `translate_single = 852`, `translate_chunk0 = 648`, `translate_cont = 900`, `repair_json = 120`.
- **Book breakdown:** `kiem-lai = 1,286`, `gou-zai-chu-sheng-mo-men-dang-ren-cai = 1,090`, `kiem-dao-de-nhat-tien = 59`, `van-co-de-nhat-than = 35`, `khai-cuc-hoang-co-thanh-the = 31`, `tien-cong-khai-vat = 19`.

---

## 3. Step 3.2A Build Chronology & Resolved Pitfalls

All compatibility fixes below are **already committed and pushed on `main`** (`4f3c709..1f4e72c`):

| Attempt | Purpose | Status | Duration | Root Cause / Resolution |
| --- | --- | --- | --- | --- |
| Build 1 | Stage model (`--stage-model`) | `FAILURE` | `4m 23s` (`263.1s`) | `machineType: E2_HIGHCPU_8` failed precondition in `us-central1`; removed machineType to use default pool (`9d0796c`). |
| Build 2 | Build image (`--build-image`) | `FAILURE` | `7m 34s` (`454.3s`) | `pip freeze > /app/pip-freeze.txt` ran before `WORKDIR /app`, and PyPI `torch 2.14.1` pulled `cu13` wheels; moved `WORKDIR /app` up and pinned `torch==2.14.1+cu126` via PyTorch cu126 wheel index (`1f4e72c`). |
| Build 3 | Stage model (`--stage-model`) | `SUCCESS` | `18m 48s` (`1,127.8s`) | Downloaded `unsloth/gemma-4-26B-A4B-it` (`51,644,381,732` bytes / `48.10 GiB`, 12 objects) from Hugging Face to GCS. |
| Build 4 | Build image (`--build-image`) | `SUCCESS` | `19m 17s` (`1,156.9s`) | Built & pushed `unsloth-gemma4:v1` (`7,480,232,684` bytes / `6.97 GiB` compressed) to Artifact Registry. |

**Total Cloud Build time:** `3,002.1s` = **`50.03 min`** (within GCP's `120` free default-pool build-minutes/day).

### Key Technical Fixes Preserved in Repo

1. **Gemma-4 HF repo, Unsloth & chat markers (`4f3c709`):** `unsloth/gemma-4-26B-A4B-it-bnb-4bit` does not exist (HTTP 401). Switched to public ungated `unsloth/gemma-4-26B-A4B-it` (`48.10 GiB`), `DEFAULT_BOOT_DISK_GB = 200`, `unsloth==2026.12.16`, `FastModel` + `SFTConfig`, and Gemma-4 `<|turn>user\n` / `<|turn>model\n` turn markers.
2. **Windows `gcloud` wrapper (`1d1360d`):** `submit_vertex_job.py` resolves `gcloud.cmd` via `shutil.which` and decodes subprocess output with `encoding="utf-8", errors="replace"`.
3. **Minimal Cloud Build upload context (`91aba84`, `17358ef`):** `.gcloudignore` restricts build uploads to only `tools/phase3_sft/` (`12` files, `~146.8 KiB` / `~37 KiB` gzipped).
4. **Glob & machine pool (`9d0796c`):** Removed `E2_HIGHCPU_8` from both Cloud Build YAMLs and unquoted `/workspace/model/*` in `cloudbuild_stage_model.yaml`.
5. **CUDA 12.6 & Dockerfile ordering (`1f4e72c`):** Added `WORKDIR /app` before `pip freeze`, removed `torchaudio`, pinned `torch==2.14.1+cu126` from `https://download.pytorch.org/whl/cu126` to match Vertex AI A100 host drivers.
6. **Least-privilege Cloud Build IAM (already configured):** `roles/storage.objectAdmin` on Phase 3 bucket & `_cloudbuild` staging bucket, `roles/artifactregistry.writer` on `phase3-sft` repo, `roles/logging.logWriter` on project.
   - *Expected non-fatal warning:* During `--stage-model`, `gcloud storage cp` prints `Cannot check if the destination bucket is compatible for running parallel composite uploads` because `objectAdmin` excludes `storage.buckets.get`. It falls back cleanly to single-stream resumable upload (~14 min instead of ~4 min) with zero data corruption.
7. **Windows `gcloud builds submit` hang caveat:** On Windows PowerShell, `gcloud builds submit` occasionally hangs streaming final logs even after the remote build reaches `SUCCESS`. Always verify true status via `gcloud builds list --region=us-central1 --limit=5` rather than waiting indefinitely on the local command.

---

## 4. Estimated GCP Cost Summary (Sanitized)

| Line Item | Usage | Unit Rate | Est. USD |
| --- | --- | --- | --- |
| Cloud Build default pool (4 builds) | `50.03 min` | `$0.00` (first `120` min/day free) | `$0.00` |
| Vertex AI `a2-highgpu-1g` Spot GPU | `0 min` (rejected HTTP 429) | `$1.40/hr` (conservative cap) | `$0.00` |
| GCS Standard (`us-central1`) short-lived | `48.10 GiB` model + `63.65 MB` dataset (`< 1h`) | `$0.020 / GB-month` | `< $0.001` |
| Artifact Registry short-lived | `6.97 GiB` image (`~0.35h`) | `$0.10 / GB-month` (first `0.5 GB` free) | `< $0.001` |
| `_cloudbuild` staging tarballs (3 files) | `109.54 KiB` | `$0.00` (5 GB/mo free tier) | `$0.00` |
| **Total Session Spend (Est.)** | — | — | **`< $0.002`** |
| **Post-Cleanup Ongoing Daily Cost** | `0` Phase 3 objects, `0` AR images, `0` jobs | — | **`$0.00/day`** |

**Zero-cost persistent setup retained for fast resume:** enabled GCP APIs (`aiplatform`, `cloudbuild`, `artifactregistry`, `storage`, `cloudquotas`), empty GCS bucket `$BUCKET` with verified **7-day Delete lifecycle**, empty Artifact Registry repo `phase3-sft`, and the 3 least-privilege IAM bindings above.

---

## 5. Resume Runbook — Path A (GCP Vertex AI After Quota Unlock)

### A.1 Confirm Quota Is Unlocked (`>= 12` vCPUs)

```powershell
$env:PYTHONUTF8="1"; $env:UV_CACHE_DIR="$PWD\.uv-cache"
$proj = (gcloud config get-value project 2>$null).Trim()
gcloud beta quotas info describe CustomModelTrainingPreemptibleCPUsPerProjectPerRegion `
  --service=aiplatform.googleapis.com --project=$proj `
  --format="json(dimensionsInfos)"
```

Proceed only once `us-central1` shows `"value": "12"` or higher (recommended `16`–`24`).

### A.2 Rebuild Image & Re-Stage Model (~19 min, `$0.00` build)

```powershell
$proj = (gcloud config get-value project 2>$null).Trim()
$bucket = "gs://$proj-phase3-sft-us-central1"

# Run in two terminals in parallel (~19 min wall time; verify via `gcloud builds list`)
uv run python -m tools.phase3_sft.submit_vertex_job --stage-model --project $proj --region us-central1 --bucket $bucket
uv run python -m tools.phase3_sft.submit_vertex_job --build-image --project $proj --region us-central1
```

### A.3 Canary (`10` steps, cap `<= $0.80`)

```powershell
uv run python -m tools.phase3_sft.submit_vertex_job --submit --mode canary `
  --project $proj --region us-central1 --bucket $bucket --run-id sft-v1 --max-usd-cap 0.80 --yes

# After JOB_STATE_SUCCEEDED:
gcloud storage cp "$bucket/phase3_sft/sft-v1/outputs/canary/canary_report.json" .tmp/phase3_sft/canary_report.json
uv run python -m tools.phase3_sft.submit_vertex_job --pull-and-convert --mode canary `
  --project $proj --region us-central1 --bucket $bucket --run-id sft-v1 `
  --canary-report .tmp/phase3_sft/canary_report.json

# Mandatory pre-GPU guard before running any local llama-server test:
uv run python -c "import json; from tools.phase3_sft.eval_holdout_ab import check_local_gpu_resources; print(json.dumps(check_local_gpu_resources(), indent=2))"
```

Verify `passed == true`, `target_module_count == 205`, `peak_vram_gib`, and `sec_per_step` in `canary_report.json`, and run a 1-chunk port-`1239` smoke test with the Canary `.lora.gguf`.

### A.4 Full SFT (`<= $4.50` cap) → Pull → Cleanup → Step 3.2D Eval

```powershell
uv run python -m tools.phase3_sft.submit_vertex_job --submit --mode full `
  --project $proj --region us-central1 --bucket $bucket --run-id sft-v1 `
  --canary-report .tmp/phase3_sft/canary_report.json --max-usd-cap 4.50 --yes

# After JOB_STATE_SUCCEEDED (IMPORTANT: pass --mode full explicitly!):
uv run python -m tools.phase3_sft.submit_vertex_job --pull-and-convert --mode full `
  --project $proj --region us-central1 --bucket $bucket --run-id sft-v1

# Clean up cloud artifacts back to $0.00/day:
uv run python -m tools.phase3_sft.submit_vertex_job --cleanup-cloud --include-staged-model `
  --project $proj --region us-central1 --bucket $bucket --run-id sft-v1
```

Then run Step 3.2D local A/B acceptance (`eval_holdout_ab.py`: `screen-checkpoints` → `run-tier1` → `judge-tier1` → `run-tier2`) after checking `check_local_gpu_resources()`.

---

## 6. Resume Runbook — Path B (Alternative Linux GPU Cloud: RunPod / Vast.ai / Colab Pro)

No GCP quota required. Needs **1× A100 40GB/80GB**, `>= 100 GB` local SSD free, and `>= 48 GB` RAM.

### B.1 Upload Files

Upload from local machine to `/workspace/app/`:
- `tools/phase3_sft/` and `tools/__init__.py`
- `.tmp/phase3_sft/train.jsonl` (`58.32 MiB`) and `.tmp/phase3_sft/val.jsonl` (`2.38 MiB`)

### B.2 Environment Setup (matches `tools/phase3_sft/docker/Dockerfile`)

Either run inside an image built from `tools/phase3_sft/docker/Dockerfile`, or install directly:

```bash
pip uninstall -y torchaudio || true
pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cu126 torch==2.14.1+cu126
pip install --no-cache-dir "unsloth==2026.12.16" "bitsandbytes>=0.45.0" "accelerate>=1.3.0" "safetensors>=0.5.0"
```

### B.3 Run Canary & Full SFT Directly Against Hugging Face

```bash
cd /workspace/app

# Canary (10 steps, picks best safe rank/seq_len and verifies 205 2D modules)
python -m tools.phase3_sft.train_sft --mode canary \
  --model-source unsloth/gemma-4-26B-A4B-it \
  --train-jsonl data/train.jsonl \
  --val-jsonl data/val.jsonl \
  --output-dir outputs/canary \
  --canary-steps 10

cat outputs/canary/canary_report.json

# Full SFT (substitute chosen rank & max_seq_length from canary_report.json)
python -m tools.phase3_sft.train_sft --mode full \
  --model-source unsloth/gemma-4-26B-A4B-it \
  --train-jsonl data/train.jsonl \
  --val-jsonl data/val.jsonl \
  --output-dir outputs/full \
  --rank 64 \
  --max-seq-length 8192 \
  --epochs 1.5
```

### B.4 Download Adapters & Convert Locally

Download `outputs/full/epoch1_adapter/` and `outputs/full/best_adapter/` (`~280 MB` total) to `$PWD/.tmp/phase3_sft/artifacts/sft-v1/`, then convert locally using `tools/convert_gemma4_lora.py` against `%USERPROFILE%\.local\llama-server\models\gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf`, check `check_local_gpu_resources()`, and run Step 3.2D `eval_holdout_ab.py`.

Terminate/destroy the rented GPU pod immediately after downloading both adapter directories.
