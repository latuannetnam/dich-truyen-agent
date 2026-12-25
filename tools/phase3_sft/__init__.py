from __future__ import annotations

from pathlib import Path

PHASE3_SEED = 20261225
MAX_SAMPLE_EST_TOKENS = 7900
MAX_SEQ_LENGTH = 8192
EXPECTED_2D_TARGET_COUNT = 205
DEFAULT_REGION = "us-central1"
FALLBACK_REGIONS: tuple[str, ...] = ("us-central1", "asia-southeast1", "europe-west4")
DEFAULT_AR_REPO = "phase3-sft"
DEFAULT_IMAGE_NAME = "unsloth-gemma4"
DEFAULT_IMAGE_TAG = "v1"
DEFAULT_BASE_MODEL_HF = "unsloth/gemma-4-26B-A4B-it-bnb-4bit"
DEFAULT_MODEL_GCS_SUBPATH = "models/gemma-4-26B-A4B-it-bnb-4bit"
DEFAULT_BOOT_DISK_GB = 150
CANARY_TIMEOUT_S = 1800
FULL_TIMEOUT_CAP_S = 9000
CANARY_MAX_USD_CAP = 0.80
FULL_MAX_USD_CAP = 4.50
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATASET_DIR = REPO_ROOT / ".tmp" / "phase3_sft"
DEFAULT_EVAL_DIR = REPO_ROOT / ".tmp" / "phase3_eval"
