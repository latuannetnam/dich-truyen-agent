# Phase 3 Gemma-4-26B Tiên Hiệp SFT Dataset, Vertex AI Spot Training & 2-Tier Local A/B Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the standalone `tools/phase3_sft/` pipeline covering Step 3.1 (zero-cost local Tiên Hiệp SFT dataset builder matching `v2.11.2` prompts with hard holdout isolation, protected `15%` leaf glossary dropout, Monotonic DP alignment for `kiem-lai`, and `5%` `repair_lines` JSON samples) and Step 3.2 (single-region `us-central1` Vertex AI `1 × A100 40GB` Spot training via pinned Cloud Build container, CPU-only GCS weight staging + `/tmp/model` SSD copy, hard USD caps `$0.80`/`$4.50`, dynamic timeout capped at `9000s`, `epoch1_adapter/` + `best_adapter/` preservation, 7-day GCS lifecycle + `--cleanup-cloud`, 4-minute dual-book checkpoint screen, and 2-tier local A/B evaluation with baseline cache and shuffled 3-way Blind Judge).

**Architecture:** All offline dataset, cloud orchestration, and evaluation scripts live strictly under `tools/phase3_sft/` with zero changes to runtime `src/dich_truyen_agent/` and strictly read-only access to `books/*`. Dataset builders import existing `v2.11.2` helpers (`_format_style_block`, `_format_local_glossary_compact`, `_estimate_prompt_tokens`, `split_chapter_into_semantic_chunks`, `verify_chunk_translation`, `_apply_line_patches`) directly so train and inference share exact formatting. `train_sft.py` keeps ML imports (`torch`, `unsloth`, `transformers`, `trl`, `datasets`) lazy inside `run_training()` so every helper/callback is unit-testable locally without a GPU. `submit_vertex_job.py` and `eval_holdout_ab.py` isolate all GCP/HTTP/subprocess boundaries behind injectable runner callables for deterministic TDD verification.

**Tech Stack:** Python 3.13+, `pydantic>=2.13`, `pyyaml>=6.0`, `httpx>=0.28`, stdlib (`argparse`, `dataclasses`, `hashlib`, `json`, `math`, `os`, `pathlib`, `random`, `re`, `shutil`, `subprocess`), Docker + Google Cloud Build + Artifact Registry + Vertex AI Custom Training (`a2-highgpu-1g`, `NVIDIA_TESLA_A100` 40GB `SPOT`, `150 GB` `pd-ssd`), `unsloth` + `torch` + `transformers` + `peft` + `trl` + `bitsandbytes` (container only), `tools/convert_gemma4_lora.py`, `llama-server b13689`, `pytest>=9`, `ruff>=0.15`.

**Spec:** `docs/superpowers/specs/2026-12-25-phase3-gemma4-26b-tien-hiep-sft-design.md`

---

## Windows PowerShell Environment

Run every local command in this plan with:

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
```

---

## Privacy & Path Hygiene Rules

- Never hardcode personal OS usernames, emails, real `GCP_PROJECT_ID`, `GCP_BILLING_ACCOUNT_ID`, `GCP_BUCKET_URI`, or credit balances in any file.
- Use `os.environ["USERPROFILE"]` / `%USERPROFILE%` for local `llama-server` binaries and models, and CLI flags / `.env` env vars (`GCP_PROJECT_ID`, `GCP_REGION`, `GCP_BUCKET_URI`, `GCP_AR_REPO`) for cloud targets.
- Never modify `books/*`; write all dataset, staging, and evaluation artifacts strictly under gitignored `.tmp/phase3_sft/` and `.tmp/phase3_eval/`.

---

## File Structure

- Create: `tools/phase3_sft/__init__.py` — shared constants (`PHASE3_SEED`, `MAX_SAMPLE_EST_TOKENS`, `DEFAULT_REGION`, `EXPECTED_2D_TARGET_COUNT`, `LOCAL_DEFAULT_MODELS_DIR`).
- Create: `tools/phase3_sft/holdout.py` — hard exclusion zones (`73` `kiem-lai` + `50` `gou-zai` chapters), `is_holdout_chapter`, `assert_no_holdout_leak`, and chapter-grouped `split_train_val_by_chapter`.
- Create: `tools/phase3_sft/glossary_slice.py` — `slice_sft_glossary` (`term in raw_text` + folded translation check in Vietnamese target), `apply_leaf_glossary_dropout` (`15%` protected leaf-only dropout), `load_frozen_snapshot_glossary`, `build_v2112_translate_messages` (exact `v2.11.2` system/user layout & `18,000`-char threshold), and `build_v2112_repair_messages`.
- Create: `tools/phase3_sft/aligner.py` — `align_chunks_to_vi_paragraphs` (Monotonic DP Paragraph Aligner using `————` divider, glossary anchor, opening quote, and ratio deviation scoring) and `filter_aligned_chunk`.
- Create: `tools/phase3_sft/repair_synth.py` — deterministic 4-mode `repair_lines` JSON sample generator with closed-loop `_apply_line_patches` + `verify_chunk_translation` validation.
- Create: `tools/phase3_sft/build_dataset.py` — Step 3.1 CLI producing `.tmp/phase3_sft/{train.jsonl,val.jsonl,manifest.json}`.
- Create: `tools/phase3_sft/docker/Dockerfile` — pinned Unsloth + Gemma 4 container image definition.
- Create: `tools/phase3_sft/docker/cloudbuild_image.yaml` — Cloud Build recipe pushing image to Artifact Registry in `us-central1`.
- Create: `tools/phase3_sft/docker/cloudbuild_stage_model.yaml` — CPU-only Cloud Build recipe staging 4-bit weights (`~18 GB`) into same-region GCS (`$0` GPU).
- Create: `tools/phase3_sft/train_sft.py` — Vertex AI training entrypoint + pure-Python testable helpers (`select_gemma4_2d_lora_targets`, `choose_canary_rank_config`, `find_latest_checkpoint`, `compute_dynamic_full_timeout_s`, `copy_model_dir_to_local_ssd`, `build_nan_circuit_breaker_callback`, `build_epoch_one_snapshot_callback`).
- Create: `tools/phase3_sft/submit_vertex_job.py` — Cloud orchestration CLI (`--preflight`, `--ensure-bucket`, `--build-image`, `--stage-model`, `--submit --mode <canary|full>`, `--pull-and-convert`, `--cleanup-cloud`).
- Create: `tools/phase3_sft/eval_holdout_ab.py` — 2-tier local A/B evaluator (`screen-checkpoints`, `run-tier1`, `run-tier2`, `report`) with baseline cache, automatic MTP-OFF fallback, shuffled 3-way Blind Judge (`Base` vs `SFT` vs `agy_reference`), and Pass/Close gates.
- Create tests: `tests/test_phase3_holdout.py`, `tests/test_phase3_glossary_slice.py`, `tests/test_phase3_aligner.py`, `tests/test_phase3_repair_synth.py`, `tests/test_phase3_build_dataset.py`, `tests/test_phase3_train_sft_helpers.py`, `tests/test_phase3_submit_vertex_job.py`, `tests/test_phase3_eval_holdout_ab.py`.

---

### Task 1: Shared Constants & Hard Holdout Isolation (`tools/phase3_sft/holdout.py`)

**Files:**
- Create: `tools/phase3_sft/__init__.py`
- Create: `tools/phase3_sft/holdout.py`
- Test: `tests/test_phase3_holdout.py`

- [ ] **Step 1: Write failing tests in `tests/test_phase3_holdout.py`**

```python
from __future__ import annotations

import pytest

from tools.phase3_sft.holdout import (
    EXCLUDED_BOOKS,
    HOLDOUT_RANGES,
    assert_no_holdout_leak,
    is_holdout_chapter,
    split_train_val_by_chapter,
)


def test_holdout_range_counts_match_spec() -> None:
    kiem_lai_ids = [
        cid for lo, hi in HOLDOUT_RANGES["kiem-lai"] for cid in range(lo, hi + 1)
    ]
    gou_zai_ids = [
        cid
        for lo, hi in HOLDOUT_RANGES["gou-zai-chu-sheng-mo-men-dang-ren-cai"]
        for cid in range(lo, hi + 1)
    ]
    assert len(kiem_lai_ids) == 73
    assert len(set(kiem_lai_ids)) == 73
    assert len(gou_zai_ids) == 50
    assert len(set(gou_zai_ids)) == 50
    assert "khai-cuc-hoang-co-thanh-the-v29-exact" in EXCLUDED_BOOKS


def test_is_holdout_chapter_boundaries() -> None:
    assert is_holdout_chapter("kiem-lai", 1) is True
    assert is_holdout_chapter("kiem-lai", 20) is True
    assert is_holdout_chapter("kiem-lai", 21) is False
    assert is_holdout_chapter("kiem-lai", 74) is True
    assert is_holdout_chapter("kiem-lai", 95) is True
    assert is_holdout_chapter("kiem-lai", 96) is False
    assert is_holdout_chapter("kiem-lai", 1065) is True
    assert is_holdout_chapter("kiem-lai", 1095) is True
    assert is_holdout_chapter("kiem-lai", 1096) is False
    assert is_holdout_chapter("gou-zai-chu-sheng-mo-men-dang-ren-cai", 1493) is False
    assert is_holdout_chapter("gou-zai-chu-sheng-mo-men-dang-ren-cai", 1494) is True
    assert is_holdout_chapter("gou-zai-chu-sheng-mo-men-dang-ren-cai", 1543) is True
    assert is_holdout_chapter("kiem-dao-de-nhat-tien", 1) is False


def test_assert_no_holdout_leak_catches_chapter_prev_tail_and_duplicate_book() -> None:
    clean = [
        {
            "id": "kiem-lai:ch0100:c0",
            "book": "kiem-lai",
            "chapter_id": 100,
            "prev_tail_source_chapter_id": 99,
        }
    ]
    assert_no_holdout_leak(clean)

    with pytest.raises(ValueError, match="holdout leak"):
        assert_no_holdout_leak([{"id": "x", "book": "kiem-lai", "chapter_id": 84}])

    with pytest.raises(ValueError, match="prev_tail"):
        assert_no_holdout_leak(
            [
                {
                    "id": "kiem-lai:ch0096:c0",
                    "book": "kiem-lai",
                    "chapter_id": 96,
                    "prev_tail_source_chapter_id": 95,
                }
            ]
        )

    with pytest.raises(ValueError, match="excluded duplicate"):
        assert_no_holdout_leak(
            [
                {
                    "id": "dup",
                    "book": "khai-cuc-hoang-co-thanh-the-v29-exact",
                    "chapter_id": 5,
                }
            ]
        )


def test_split_train_val_by_chapter_keeps_chunks_together() -> None:
    records = []
    for ch in range(100, 120):
        for chunk_idx in range(3):
            records.append(
                {
                    "id": f"kiem-lai:ch{ch:04d}:c{chunk_idx}",
                    "task": "translate_chunk0" if chunk_idx == 0 else "translate_cont",
                    "book": "kiem-lai",
                    "chapter_id": ch,
                    "chunk_idx": chunk_idx,
                }
            )
    train, val = split_train_val_by_chapter(records, val_target=12, seed=20261225)
    assert len(train) + len(val) == len(records)
    assert len(val) >= 9
    train_groups = {(r["book"], r["chapter_id"]) for r in train}
    val_groups = {(r["book"], r["chapter_id"]) for r in val}
    assert train_groups.isdisjoint(val_groups)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_phase3_holdout.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.phase3_sft'`.

- [ ] **Step 3: Create `tools/phase3_sft/__init__.py` and `tools/phase3_sft/holdout.py`**

`tools/phase3_sft/__init__.py`:
```python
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
```

`tools/phase3_sft/holdout.py`:
```python
from __future__ import annotations

from collections import defaultdict
import random
from typing import Any

EXCLUDED_BOOKS: frozenset[str] = frozenset({"khai-cuc-hoang-co-thanh-the-v29-exact"})

# Hard inclusive chapter ranges excluded from ALL training/val splits AND prev_tail sources.
# kiem-lai: 20 + 22 + 31 = 73 chapters covering Ch.4-8, Ch.84-85, Ch.1075-1084 with +-10 buffer.
# gou-zai: 50 tail chapters reserved for cross-book generalization acceptance.
HOLDOUT_RANGES: dict[str, tuple[tuple[int, int], ...]] = {
    "kiem-lai": ((1, 20), (74, 95), (1065, 1095)),
    "gou-zai-chu-sheng-mo-men-dang-ren-cai": ((1494, 1543),),
}

# Frozen evaluation slices and matched ~30-34 chapter snapshot lag.
EVAL_SLICES: tuple[dict[str, Any], ...] = (
    {
        "name": "kiem_lai_mid",
        "book": "kiem-lai",
        "chapters": tuple(range(84, 86)),
        "snapshot": "chapter-0050.yaml",
    },
    {
        "name": "kiem_lai_long",
        "book": "kiem-lai",
        "chapters": tuple(range(1075, 1085)),
        "snapshot": "chapter-1050.yaml",
    },
    {
        "name": "gou_zai_tail",
        "book": "gou-zai-chu-sheng-mo-men-dang-ren-cai",
        "chapters": tuple(range(1500, 1505)),
        "snapshot": "chapter-1470.yaml",
    },
)


def is_holdout_chapter(book: str, chapter_id: int) -> bool:
    """Return True if (book, chapter_id) falls inside any hard holdout exclusion range."""
    for lo, hi in HOLDOUT_RANGES.get(book, ()):
        if lo <= chapter_id <= hi:
            return True
    return False


def assert_no_holdout_leak(records: list[dict[str, Any]]) -> None:
    """Raise ValueError if any record references an excluded duplicate book or holdout chapter."""
    for rec in records:
        book = str(rec.get("book") or "")
        rid = str(rec.get("id") or "<unknown>")
        if book in EXCLUDED_BOOKS:
            raise ValueError(
                f"Dataset record {rid} references excluded duplicate book '{book}'"
            )
        cid = rec.get("chapter_id")
        if cid is not None and is_holdout_chapter(book, int(cid)):
            raise ValueError(
                f"Dataset holdout leak detected in {rid}: {book} ch.{cid} is reserved"
            )
        prev_cid = rec.get("prev_tail_source_chapter_id")
        if prev_cid is not None and is_holdout_chapter(book, int(prev_cid)):
            raise ValueError(
                f"Dataset prev_tail holdout leak detected in {rid}: {book} ch.{prev_cid} is reserved"
            )


def split_train_val_by_chapter(
    records: list[dict[str, Any]],
    *,
    val_target: int = 100,
    seed: int = 20261225,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split records into (train, val) strictly grouped by (book, chapter_id)."""
    if not records or val_target <= 0:
        return list(records), []
    groups: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    by_primary_task: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for rec in records:
        key = (str(rec["book"]), int(rec["chapter_id"]))
        groups[key].append(rec)
    for key in sorted(groups):
        tasks = [str(r.get("task") or "translate_single") for r in groups[key]]
        primary = max(set(tasks), key=tasks.count)
        by_primary_task[primary].append(key)

    rng = random.Random(seed)
    total = len(records)
    val_keys: set[tuple[str, int]] = set()
    val_count = 0
    for task_name in sorted(by_primary_task):
        keys = list(by_primary_task[task_name])
        rng.shuffle(keys)
        task_records = sum(len(groups[k]) for k in keys)
        quota = max(1, round(val_target * (task_records / max(1, total))))
        picked = 0
        for key in keys:
            if len(groups) - len(val_keys) <= 1:
                break
            if picked >= quota:
                break
            val_keys.add(key)
            picked += len(groups[key])
            val_count += len(groups[key])

    train_out: list[dict[str, Any]] = []
    val_out: list[dict[str, Any]] = []
    for rec in records:
        key = (str(rec["book"]), int(rec["chapter_id"]))
        if key in val_keys:
            val_out.append(rec)
        else:
            train_out.append(rec)
    return train_out, val_out
```

- [ ] **Step 4: Run tests and ruff**

Run: `uv run python -m pytest tests/test_phase3_holdout.py -v && uv run ruff check tools/phase3_sft/__init__.py tools/phase3_sft/holdout.py tests/test_phase3_holdout.py`
Expected: `4 passed` and `All checks passed!`.

- [ ] **Step 5: Commit**

```bash
git add tools/phase3_sft/__init__.py tools/phase3_sft/holdout.py tests/test_phase3_holdout.py
git commit -m "feat(phase3): add shared constants and hard holdout isolation module"
```

---

### Task 2: SFT Glossary Slicer, Protected `15%` Leaf Dropout & `v2.11.2` Prompt Builders (`tools/phase3_sft/glossary_slice.py`)

**Files:**
- Create: `tools/phase3_sft/glossary_slice.py`
- Test: `tests/test_phase3_glossary_slice.py`

- [ ] **Step 1: Write failing tests in `tests/test_phase3_glossary_slice.py`**

```python
from __future__ import annotations

from pathlib import Path
import random

from dich_truyen_agent.models import GlossaryContext, GlossaryTerm
from dich_truyen_agent.orchestrator.runners.llama_server import (
    STATIC_SYSTEM_GLOSSARY_MAX_CHARS,
)
from tools.phase3_sft.glossary_slice import (
    apply_leaf_glossary_dropout,
    build_v2112_repair_messages,
    build_v2112_translate_messages,
    load_frozen_snapshot_glossary,
    slice_sft_glossary,
)


def _term(
    translation: str,
    *,
    category: str = "term",
    narrator_pronoun: str | None = None,
    dialogue_pronouns: str | None = None,
    rejected: list[str] | None = None,
) -> GlossaryTerm:
    return GlossaryTerm(
        translation=translation,
        category=category,
        narrator_pronoun=narrator_pronoun,
        dialogue_pronouns=dialogue_pronouns,
        rejected_aliases=rejected or [],
        source="manual",
    )


def test_slice_sft_glossary_requires_raw_and_folded_vi_match() -> None:
    terms = {
        "陈平安": _term("Trần Bình An", category="character", narrator_pronoun="hắn"),
        "剑气": _term("kiếm khí"),
        "未来词": _term("từ tương lai"),
        "李宝瓶": _term("Lý Bảo Bình", category="character"),
    }
    raw = "陈平安挥出剑气，看向李宝瓶。"
    vi = "Trần Bình An vung ra kiếm khí, không nhắc tên kia."
    ctx = slice_sft_glossary(
        chapter_id=120,
        raw_text=raw,
        vi_text=vi,
        glossary_terms=terms,
        rejected_aliases={"陈平安": ["Trần Bình An cũ"]},
    )
    assert set(ctx.terms.keys()) == {"陈平安", "剑气"}
    assert ctx.terms["陈平安"].rejected_aliases == ["Trần Bình An cũ"]


def test_apply_leaf_glossary_dropout_protects_constrained_and_frequent_terms() -> None:
    raw = "核心" * 6 + " " + " ".join(f"辅{i}" for i in range(40))
    terms = {
        "核心": _term("hạt nhân"),
        "主角": _term("nhân vật chính", narrator_pronoun="hắn"),
        "对话": _term("đối thoại", dialogue_pronouns="ta - ngươi"),
        "禁用": _term("từ cấm", rejected=["từ sai"]),
    }
    raw_full = raw + " 主角 对话 禁用"
    for i in range(40):
        terms[f"辅{i}"] = _term(f"phụ {i}")
    ctx = slice_sft_glossary(
        chapter_id=50,
        raw_text=raw_full,
        vi_text="hạt nhân nhân vật chính đối thoại từ cấm "
        + " ".join(f"phụ {i}" for i in range(40)),
        glossary_terms=terms,
        rejected_aliases={"禁用": ["từ sai"]},
    )
    dropped_ctx, dropped_keys = apply_leaf_glossary_dropout(
        ctx, raw_full, dropout_rate=0.25, rng=random.Random(20261225)
    )
    assert {"核心", "主角", "对话", "禁用"}.issubset(dropped_ctx.terms.keys())
    assert len(dropped_keys) > 0
    assert len(dropped_ctx.terms) + len(dropped_keys) == len(ctx.terms)


def test_build_v2112_translate_messages_switches_static_vs_user_glossary() -> None:
    style = {"name": "tien_hiep", "tone": "cổ phong", "guidelines": ["Giữ Hán-Việt"]}
    small_gloss = "- 陈平安 => Trần Bình An (character; ngôi kể: hắn)"
    msgs_small = build_v2112_translate_messages(
        chapter_id=100,
        style_data=style,
        glossary_context_text=small_gloss,
        system_glossary_context_text=small_gloss,
        prev_tail_text="Đoạn trước.",
        raw_text="陈平安笑了。",
        is_continuation=False,
    )
    assert "### Glossary Context\n" + small_gloss in msgs_small[0]["content"]
    assert "### Glossary Context" not in msgs_small[1]["content"]
    assert "# Chương 100:" in msgs_small[1]["content"]

    huge_gloss = "a" * (STATIC_SYSTEM_GLOSSARY_MAX_CHARS + 10)
    msgs_huge = build_v2112_translate_messages(
        chapter_id=100,
        style_data=style,
        glossary_context_text=huge_gloss,
        system_glossary_context_text=huge_gloss,
        prev_tail_text="",
        raw_text="陈平安笑了。",
        is_continuation=True,
    )
    assert "### Glossary Context" not in msgs_huge[0]["content"]
    assert "### Glossary Context\n" in msgs_huge[1]["content"]
    assert "PHẦN TIẾP NỐI" in msgs_huge[1]["content"]


def test_build_v2112_repair_messages_and_snapshot_loader(tmp_path: Path) -> None:
    snap = tmp_path / "chapter-0050.yaml"
    snap.write_text(
        "terms:\n"
        "  陈平安:\n"
        "    translation: Trần Bình An\n"
        "    category: character\n"
        "    source: manual\n",
        encoding="utf-8",
    )
    glossary, aliases = load_frozen_snapshot_glossary(snap)
    assert "陈平安" in glossary.terms
    assert aliases == {}

    msgs = build_v2112_repair_messages(
        chapter_id=55,
        style_data={"name": "tien_hiep", "tone": "cổ phong"},
        glossary_context_text="- 陈平安 => Trần Bình An (character)",
        bad_lines=[
            {
                "line": 3,
                "reason": "cjk_residue:剑",
                "before": "Trước",
                "text": "Lỗi 剑",
                "after": "Sau",
            }
        ],
    )
    assert '{"patches":' in msgs[0]["content"]
    assert "Dòng 3 (lỗi: cjk_residue:剑)" in msgs[1]["content"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_phase3_glossary_slice.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.phase3_sft.glossary_slice'`.

- [ ] **Step 3: Create `tools/phase3_sft/glossary_slice.py`**

```python
from __future__ import annotations

from pathlib import Path
import random
import re
from typing import Any

from dich_truyen_agent.glossary import _to_glossary_context_term
from dich_truyen_agent.models import (
    BookGlossary,
    GlossaryContext,
    GlossaryContextTerm,
    GlossaryTerm,
)
from dich_truyen_agent.orchestrator.runners.llama_server import (
    STATIC_SYSTEM_GLOSSARY_MAX_CHARS,
    _format_style_block,
)
from dich_truyen_agent.storage import load_yaml_model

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


def fold_vi_lookup(text: str) -> str:
    """Fold Vietnamese case and i/y variants for glossary presence checks."""
    return text.lower().translate(_IY_FOLD_MAP)


def load_frozen_snapshot_glossary(
    snapshot_path: Path,
) -> tuple[BookGlossary, dict[str, list[str]]]:
    """Load a frozen glossary snapshot YAML and extract any inline rejected aliases."""
    glossary = load_yaml_model(snapshot_path, BookGlossary)
    aliases: dict[str, list[str]] = {}
    for term, entry in glossary.terms.items():
        if entry.rejected_aliases:
            aliases[term] = list(entry.rejected_aliases)
    return glossary, aliases


def slice_sft_glossary(
    *,
    chapter_id: int,
    raw_text: str,
    vi_text: str,
    glossary_terms: dict[str, GlossaryTerm],
    rejected_aliases: dict[str, list[str]] | None = None,
) -> GlossaryContext:
    """Filter book glossary to terms present in raw_text AND matched in vi_text."""
    vi_folded = fold_vi_lookup(vi_text)
    aliases_map = rejected_aliases or {}
    relevant: dict[str, GlossaryContextTerm] = {}
    for term, entry in glossary_terms.items():
        if not term or term not in raw_text:
            continue
        target_folded = fold_vi_lookup(entry.translation)
        if not target_folded or target_folded not in vi_folded:
            continue
        relevant[term] = _to_glossary_context_term(entry, aliases_map.get(term, []))
    return GlossaryContext(chapter_id=chapter_id, terms=relevant)


def apply_leaf_glossary_dropout(
    ctx: GlossaryContext,
    raw_text: str,
    *,
    dropout_rate: float = 0.15,
    max_occurrences: int = 5,
    rng: random.Random,
) -> tuple[GlossaryContext, list[str]]:
    """Randomly drop leaf/minor terms while protecting core/constrained glossary entries."""
    if dropout_rate <= 0.0 or not ctx.terms:
        return ctx, []
    kept: dict[str, GlossaryContextTerm] = {}
    dropped: list[str] = []
    for term, entry in ctx.terms.items():
        is_constrained = (
            bool(entry.rejected_aliases)
            or bool(entry.narrator_pronoun)
            or bool(entry.dialogue_pronouns)
        )
        occurrences = raw_text.count(term)
        eligible = (not is_constrained) and (occurrences <= max_occurrences)
        if eligible and rng.random() < dropout_rate:
            dropped.append(term)
        else:
            kept[term] = entry
    return GlossaryContext(chapter_id=ctx.chapter_id, terms=kept), dropped


def build_v2112_translate_messages(
    *,
    chapter_id: int,
    style_data: dict[str, Any],
    glossary_context_text: str,
    prev_tail_text: str,
    raw_text: str,
    is_continuation: bool = False,
    system_glossary_context_text: str | None = None,
) -> list[dict[str, str]]:
    """Build exact v2.11.2 system+user messages matching LlamaServerRunner.translate_text."""
    style_block = _format_style_block(style_data)
    static_candidate = (
        system_glossary_context_text
        if system_glossary_context_text is not None
        else glossary_context_text
    ).strip()
    use_static = (
        bool(static_candidate)
        and len(static_candidate) <= STATIC_SYSTEM_GLOSSARY_MAX_CHARS
    )
    system_parts = [
        "Bạn là dịch giả văn học Trung-Việt chuyên nghiệp.",
        style_block,
        (
            "YÊU CẦU ĐỊNH DẠNG:\n"
            "1. CHỈ xuất văn bản dịch tiếng Việt thuần túy; KHÔNG xuất YAML, KHÔNG ghi chú, KHÔNG sót chữ Hán.\n"
            "2. Dùng đúng mọi thuật ngữ trong bảng Glossary Context và cấm dùng `rejected_aliases`.\n"
            "3. Tuân thủ đúng chỉ thị tiêu đề của từng đoạn ở phần người dùng.\n"
            "4. Dịch ĐẦY ĐỦ từng đoạn, không tóm tắt hay bỏ sót câu; giữ nguyên các dòng phân cảnh (ví dụ `————`)."
        ),
    ]
    if use_static:
        system_parts.append(f"### Glossary Context\n{static_candidate}")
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
    user_parts = [
        f"### chapter_id: {chapter_id}",
        f"### Yêu cầu đoạn\n{header_rule}",
    ]
    if not use_static and glossary_context_text.strip():
        user_parts.append(f"### Glossary Context\n{glossary_context_text.strip()}")
    if prev_tail_text.strip():
        user_parts.append(
            f"### Ngữ cảnh liền trước (prev_tail)\n{prev_tail_text.strip()}"
        )
    user_parts.append(f"### Nguyên tác tiếng Trung\n{raw_text.strip()}")
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def build_v2112_repair_messages(
    *,
    chapter_id: int,
    style_data: dict[str, Any],
    glossary_context_text: str,
    bad_lines: list[dict[str, Any]],
    missing_terms: list[dict[str, str]] | None = None,
    translated_lines: list[str] | None = None,
    raw_text: str | None = None,
) -> list[dict[str, str]]:
    """Build exact v2.11.2 system+user messages matching LlamaServerRunner.repair_lines."""
    allowed = {
        int(item["line"])
        for item in bad_lines
        if isinstance(item.get("line"), int) and not isinstance(item.get("line"), bool)
    }
    candidate_line_nos: list[int] = []
    if missing_terms and translated_lines:
        body_indices = [
            idx + 1
            for idx, line in enumerate(translated_lines)
            if line.strip() and not (idx == 0 and line.lstrip().startswith("#"))
        ]
        if not body_indices:
            body_indices = [
                idx + 1 for idx, line in enumerate(translated_lines) if line.strip()
            ]
        selected: set[int] = set()
        if raw_text and body_indices:
            raw_paras = [p for p in re.split(r"\n+", raw_text) if p.strip()]
            for miss in missing_terms:
                term = str(miss.get("term") or "")
                if not term:
                    continue
                p_idx = next((i for i, p in enumerate(raw_paras) if term in p), None)
                if len(raw_paras) > 1 and p_idx is not None:
                    ratio = p_idx / (len(raw_paras) - 1)
                else:
                    pos = raw_text.find(term)
                    ratio = pos / max(1, len(raw_text) - 1) if pos >= 0 else -1.0
                if ratio < 0:
                    selected.update(body_indices)
                else:
                    center = round(ratio * (len(body_indices) - 1))
                    lo = max(0, center - 2)
                    hi = min(len(body_indices), center + 3)
                    selected.update(body_indices[lo:hi])
        else:
            selected.update(body_indices)
        candidate_line_nos = sorted(ln for ln in selected if ln not in allowed)

    system_prompt = (
        "Bạn là biên tập viên sửa lỗi bản dịch Trung-Việt. "
        f"Profile: {style_data.get('name', 'general')} (tone: {style_data.get('tone', '')}). "
        "CHỈ xuất DUY NHẤT JSON đúng schema: "
        '{"patches": [{"line": <int>, "text": "<dòng đã sửa, không chứa xuống dòng>"}]}.'
    )
    user_lines = [
        f"chapter_id: {chapter_id}",
        f"Glossary:\n{glossary_context_text.strip()}"
        if glossary_context_text.strip()
        else "",
    ]
    if bad_lines:
        user_lines.append("Các dòng cần sửa:")
        for item in bad_lines:
            user_lines.append(
                f"- Dòng {item['line']} (lỗi: {item.get('reason', '')})\n"
                f"  Trước: {item.get('before', '')}\n"
                f"  Lỗi: {item.get('text', '')}\n"
                f"  Sau: {item.get('after', '')}"
            )
    if missing_terms:
        user_lines.append(
            "Thuật ngữ glossary còn thiếu cần bổ sung/sửa đúng bản dịch:"
        )
        for miss in missing_terms:
            term = miss.get("term", "")
            expected = miss.get("expected", "")
            snippet = str(miss.get("snippet") or "").strip()
            if snippet:
                user_lines.append(f"- {term} => {expected} (ngữ cảnh gốc: {snippet})")
            else:
                user_lines.append(f"- {term} => {expected}")
        if candidate_line_nos and translated_lines:
            user_lines.append("Các dòng ứng viên có thể sửa:")
            for ln in candidate_line_nos:
                user_lines.append(f"- Dòng {ln}: {translated_lines[ln - 1]}")
    user_content = "\n".join(part for part in user_lines if part)
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]
```

- [ ] **Step 4: Run tests and ruff**

Run: `uv run python -m pytest tests/test_phase3_glossary_slice.py -v && uv run ruff check tools/phase3_sft/glossary_slice.py tests/test_phase3_glossary_slice.py`
Expected: `4 passed` and `All checks passed!`.

- [ ] **Step 5: Commit**

```bash
git add tools/phase3_sft/glossary_slice.py tests/test_phase3_glossary_slice.py
git commit -m "feat(phase3): add SFT glossary slicer with protected 15% leaf dropout and v2.11.2 prompts"
```

---

### Task 3: Monotonic DP Paragraph Aligner for `kiem-lai` (`tools/phase3_sft/aligner.py`)

**Files:**
- Create: `tools/phase3_sft/aligner.py`
- Test: `tests/test_phase3_aligner.py`

- [ ] **Step 1: Write failing tests in `tests/test_phase3_aligner.py`**

```python
from __future__ import annotations

from dich_truyen_agent.models import GlossaryContext, GlossaryTerm
from tools.phase3_sft.aligner import (
    AlignedChunk,
    align_chunks_to_vi_paragraphs,
    filter_aligned_chunk,
)


def _mk_pair(
    raw_label: str, vi_label: str, *, quoted: bool = False
) -> tuple[str, str]:
    r_prefix = "“" if quoted else ""
    r_suffix = "”" if quoted else ""
    v_prefix = "“" if quoted else ""
    v_suffix = "”" if quoted else ""
    raw = f"{r_prefix}{raw_label}剑气纵横万里。" + ("星" * 110) + r_suffix
    vi = f"{v_prefix}{vi_label} kiếm khí tung hoành vạn dặm. " + ("Lời văn mượt mà. " * 26) + v_suffix
    return raw, vi


def test_align_chunks_to_vi_paragraphs_tracks_divider_and_glossary_anchors() -> None:
    raw_paras: list[str] = ["第一百章 剑来"]
    vi_paras: list[str] = []
    for i in range(6):
        r, v = _mk_pair(f"陈平安{i}", f"Trần Bình An {i}", quoted=(i == 3))
        raw_paras.append(r)
        vi_paras.append(v)
        if i == 2:
            raw_paras.append("————")
            vi_paras.append("————")
    raw_chunks = [
        "\n\n".join(raw_paras[1:4]),  # ends just before ————
        "\n\n".join(raw_paras[4:]),   # starts with ———— then quoted 陈平安3
    ]
    vi_text = "# Chương 100: Kiếm Lai\n\n" + "\n\n".join(vi_paras)
    glossary = {"陈平安": GlossaryTerm(translation="Trần Bình An", category="character", source="manual")}
    aligned = align_chunks_to_vi_paragraphs(
        chapter_id=100,
        raw_chunks=raw_chunks,
        vi_full_text=vi_text,
        glossary_terms=glossary,
    )
    assert len(aligned) == 2
    assert aligned[0].vi_text.startswith("# Chương 100: Kiếm Lai\n\n")
    assert aligned[0].is_continuation is False
    assert aligned[1].is_continuation is True
    assert aligned[1].vi_text.startswith("————")
    assert "Trần Bình An 3" in aligned[1].vi_text
    assert aligned[1].prev_tail_text


def test_filter_aligned_chunk_rejects_bad_ratio_deviation_and_foreign_script() -> None:
    ctx = GlossaryContext(chapter_id=100, terms={})
    raw_ok = "星" * 1200
    vi_short = "Đoạn dịch quá ngắn. " * 40
    chunk_bad = AlignedChunk(
        chapter_id=100,
        chunk_idx=1,
        is_continuation=True,
        raw_text=raw_ok,
        vi_text=vi_short,
        prev_tail_text="",
        mu_chapter=4.0,
    )
    ok, reason = filter_aligned_chunk(chunk_bad, ctx)
    assert ok is False
    assert reason in {"ratio_out_of_bounds", "ratio_deviation"}

    vi_hangul = "Đoạn dịch dính 숙 tiếng Hàn. " * 200
    chunk_ea = AlignedChunk(
        chapter_id=100,
        chunk_idx=1,
        is_continuation=True,
        raw_text=raw_ok,
        vi_text=vi_hangul,
        prev_tail_text="",
        mu_chapter=len(vi_hangul) / 1200,
    )
    ok2, reason2 = filter_aligned_chunk(chunk_ea, ctx)
    assert ok2 is False
    assert reason2 == "foreign_east_asian_residue"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_phase3_aligner.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.phase3_sft.aligner'`.

- [ ] **Step 3: Create `tools/phase3_sft/aligner.py`**

```python
from __future__ import annotations

from dataclasses import dataclass
import math
import re

from dich_truyen_agent.models import GlossaryContext, GlossaryTerm
from dich_truyen_agent.orchestrator.hybrid_quality import (
    FOREIGN_EAST_ASIAN_RE,
    verify_chunk_translation,
)
from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars
from tools.phase3_sft.glossary_slice import fold_vi_lookup

_EMDASH_LINE_RE = re.compile(r"^\s*—{2,}\s*$")
_QUOTE_OPEN_CHARS = ("“", "「", "『", '"')
_CHAPTER_HEADER_RE = re.compile(r"^\s*#\s*(?:Chương|Chuong)\s+\d+[^\n]*$", re.IGNORECASE)
_RAW_TITLE_RE = re.compile(r"^\s*第[0-9一二三四五六七八九十百千万零〇两]+[章节回卷]")


@dataclass(frozen=True)
class AlignedChunk:
    """One aligned (raw_chunk, vi_chunk) pair extracted from a multi-chunk chapter."""

    chapter_id: int
    chunk_idx: int
    is_continuation: bool
    raw_text: str
    vi_text: str
    prev_tail_text: str
    mu_chapter: float


def _split_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\r?\n+", text) if p.strip()]


def extract_vi_header_and_body_paras(vi_full_text: str) -> tuple[str | None, list[str]]:
    """Split translated chapter into optional `# Chương ...` header line and non-empty body paragraphs."""
    paras = _split_paragraphs(vi_full_text)
    if not paras:
        return None, []
    if _CHAPTER_HEADER_RE.match(paras[0]):
        return paras[0], paras[1:]
    return None, paras


def _boundary_score(
    raw_left: str,
    raw_right: str,
    vi_left: str,
    vi_right: str,
    glossary_pairs: list[tuple[str, str]],
) -> float:
    score = 0.0
    if (_EMDASH_LINE_RE.match(raw_left) and _EMDASH_LINE_RE.match(vi_left)) or (
        _EMDASH_LINE_RE.match(raw_right) and _EMDASH_LINE_RE.match(vi_right)
    ):
        score += 4.0

    if raw_right and vi_right:
        raw_q = raw_right.lstrip().startswith(_QUOTE_OPEN_CHARS)
        vi_q = vi_right.lstrip().startswith(_QUOTE_OPEN_CHARS)
        if raw_q == vi_q:
            score += 1.0

    if glossary_pairs:
        raw_ctx = raw_left + "\n" + raw_right
        vi_folded = fold_vi_lookup(vi_left + "\n" + vi_right)
        present = [(r, v) for r, v in glossary_pairs if r in raw_ctx]
        if present:
            matched = sum(1 for _, v in present if v in vi_folded)
            score += 3.0 * (matched / len(present))
    return score


def align_chunks_to_vi_paragraphs(
    *,
    chapter_id: int,
    raw_chunks: list[str],
    vi_full_text: str,
    glossary_terms: dict[str, GlossaryTerm],
    prev_chapter_tail: str = "",
    continuation_tail_chars: int = 1500,
    ratio_penalty_weight: float = 6.0,
) -> list[AlignedChunk]:
    """Align raw semantic chunks onto monotonic Vietnamese paragraph spans using DP."""
    k = len(raw_chunks)
    if k == 0:
        return []
    header, vi_paras = extract_vi_header_and_body_paras(vi_full_text)
    q_total = len(vi_paras)
    if q_total < k * 3 or not header:
        return []

    if k == 1:
        body = "\n\n".join(vi_paras)
        raw_cjk = max(1, count_cjk_chars(raw_chunks[0]))
        return [
            AlignedChunk(
                chapter_id=chapter_id,
                chunk_idx=0,
                is_continuation=False,
                raw_text=raw_chunks[0].strip(),
                vi_text=f"{header}\n\n{body}",
                prev_tail_text=prev_chapter_tail,
                mu_chapter=len(body) / raw_cjk,
            )
        ]

    # Precompute chunk raw boundary texts (strip chapter title on chunk 0 for CJK accounting).
    chunk_raw_paras: list[list[str]] = []
    chunk_cjks: list[int] = []
    for idx, ch in enumerate(raw_chunks):
        ps = _split_paragraphs(ch)
        if idx == 0 and len(ps) > 1 and _RAW_TITLE_RE.match(ps[0]):
            ps = ps[1:]
        chunk_raw_paras.append(ps)
        chunk_cjks.append(max(1, count_cjk_chars("\n".join(ps))))

    total_raw_cjk = max(1, sum(chunk_cjks))
    prefix_vi_len = [0]
    for p in vi_paras:
        prefix_vi_len.append(prefix_vi_len[-1] + len(p) + 2)
    total_vi_chars = max(1, prefix_vi_len[-1])
    mu_chapter = total_vi_chars / total_raw_cjk

    full_raw = "\n".join(raw_chunks)
    glossary_pairs = [
        (term, fold_vi_lookup(entry.translation))
        for term, entry in glossary_terms.items()
        if term and term in full_raw and entry.translation
    ]

    # DP[m][q]: best score placing first m chunks into vi_paras[0:q]
    neg_inf = -math.inf
    dp: list[list[float]] = [[neg_inf] * (q_total + 1) for _ in range(k + 1)]
    back: list[list[int]] = [[-1] * (q_total + 1) for _ in range(k + 1)]
    dp[0][0] = 0.0

    for m in range(1, k + 1):
        raw_cjk_m = chunk_cjks[m - 1]
        q_min = m * 2
        q_max = q_total - (k - m) * 2
        for q_end in range(q_min, q_max + 1):
            p_start_min = 0 if m == 1 else (m - 1) * 2
            p_start_max = 0 if m == 1 else q_end - 2
            best_score = neg_inf
            best_prev = -1
            for q_start in range(p_start_min, p_start_max + 1):
                prev_score = dp[m - 1][q_start]
                if prev_score == neg_inf:
                    continue
                vi_len_m = prefix_vi_len[q_end] - prefix_vi_len[q_start]
                ratio_m = vi_len_m / raw_cjk_m
                rel_dev = (ratio_m - mu_chapter) / max(mu_chapter, 1e-6)
                fit_score = -ratio_penalty_weight * (rel_dev * rel_dev)
                b_score = 0.0
                if m > 1:
                    raw_left = chunk_raw_paras[m - 2][-1]
                    raw_right = chunk_raw_paras[m - 1][0]
                    vi_left = vi_paras[q_start - 1]
                    vi_right = vi_paras[q_start]
                    b_score = _boundary_score(
                        raw_left, raw_right, vi_left, vi_right, glossary_pairs
                    )
                cand = prev_score + fit_score + b_score
                if cand > best_score:
                    best_score = cand
                    best_prev = q_start
            if m == k and q_end != q_total:
                continue
            dp[m][q_end] = best_score
            back[m][q_end] = best_prev

    if dp[k][q_total] == neg_inf:
        return []

    bounds = [q_total]
    cur = q_total
    for m in range(k, 0, -1):
        prev = back[m][cur]
        bounds.append(prev)
        cur = prev
    bounds.reverse()

    out: list[AlignedChunk] = []
    for idx in range(k):
        body = "\n\n".join(vi_paras[bounds[idx] : bounds[idx + 1]])
        if idx == 0:
            vi_chunk = f"{header}\n\n{body}"
            prev_tail = prev_chapter_tail
        else:
            vi_chunk = body
            prev_body = out[idx - 1].vi_text
            prev_tail = prev_body[-continuation_tail_chars:]
        out.append(
            AlignedChunk(
                chapter_id=chapter_id,
                chunk_idx=idx,
                is_continuation=idx > 0,
                raw_text=raw_chunks[idx].strip(),
                vi_text=vi_chunk,
                prev_tail_text=prev_tail,
                mu_chapter=mu_chapter,
            )
        )
    return out


def filter_aligned_chunk(
    chunk: AlignedChunk,
    glossary_ctx: GlossaryContext,
    *,
    min_ratio: float = 2.60,
    max_ratio: float = 5.80,
    max_rel_deviation: float = 0.30,
) -> tuple[bool, str]:
    """Validate an aligned chunk against ratio, residue, quote, alias, and missing-term gates."""
    if FOREIGN_EAST_ASIAN_RE.search(chunk.vi_text):
        return False, "foreign_east_asian_residue"
    body = chunk.vi_text
    if not chunk.is_continuation:
        _, paras = extract_vi_header_and_body_paras(chunk.vi_text)
        body = "\n\n".join(paras)
    raw_cjk = max(1, count_cjk_chars(chunk.raw_text))
    ratio = len(body.strip()) / raw_cjk
    if ratio < min_ratio or ratio > max_ratio:
        return False, "ratio_out_of_bounds"
    if chunk.mu_chapter > 0:
        rel_dev = abs(ratio - chunk.mu_chapter) / chunk.mu_chapter
        if rel_dev > max_rel_deviation:
            return False, "ratio_deviation"

    ver = verify_chunk_translation(
        chunk.raw_text,
        chunk.vi_text,
        glossary_ctx,
        is_continuation=chunk.is_continuation,
    )
    if not ver.header_ok:
        return False, "bad_header"
    if ver.quote_unbalanced:
        return False, "quote_unbalanced"
    if ver.rejected_alias_count > 0:
        return False, "rejected_alias"
    if ver.cjk_char_count > 0:
        return False, "foreign_east_asian_residue"
    if len(ver.missing_terms) > 1:
        return False, "too_many_missing_terms"
    return True, "ok"
```

- [ ] **Step 4: Run tests and ruff**

Run: `uv run python -m pytest tests/test_phase3_aligner.py -v && uv run ruff check tools/phase3_sft/aligner.py tests/test_phase3_aligner.py`
Expected: `2 passed` and `All checks passed!`.

- [ ] **Step 5: Commit**

```bash
git add tools/phase3_sft/aligner.py tests/test_phase3_aligner.py
git commit -m "feat(phase3): add Monotonic DP paragraph aligner and chunk quality filter"
```

---
### Task 4: Deterministic 4-Mode `repair_lines` JSON Synthesizer (`tools/phase3_sft/repair_synth.py`)

**Files:**
- Create: `tools/phase3_sft/repair_synth.py`
- Test: `tests/test_phase3_repair_synth.py`

- [ ] **Step 1: Write failing tests in `tests/test_phase3_repair_synth.py`**

```python
from __future__ import annotations

import json
import random

from dich_truyen_agent.models import GlossaryContext, GlossaryContextTerm
from dich_truyen_agent.orchestrator.hybrid import _apply_line_patches
from dich_truyen_agent.orchestrator.hybrid_quality import verify_chunk_translation
from tools.phase3_sft.repair_synth import synthesize_repair_samples


def test_synthesize_repair_samples_covers_all_four_modes_and_roundtrips() -> None:
    ctx = GlossaryContext(
        chapter_id=120,
        terms={
            "陈平安": GlossaryContextTerm(
                translation="Trần Bình An",
                category="character",
                narrator_pronoun="hắn",
                rejected_aliases=["Trần Bình cũ"],
            ),
            "剑气": GlossaryContextTerm(
                translation="kiếm khí",
                category="term",
            ),
        },
    )
    clean_vi = "\n\n".join(
        [
            "“Trần Bình An ngẩng đầu nhìn trời.”",
            "Hắn nhẹ nhàng vận chuyển kiếm khí giữa đêm tĩnh mịch.",
            "Gió lạnh thổi qua thung lũng dài, lá thu rơi lả tả xuống mặt đá.",
            "Không một ai nói thêm lời nào suốt một nén hương.",
        ]
    )
    raw = "“陈平安抬头看天。”\n\n他轻轻运转剑气，山谷寂静。\n\n秋风吹过。\n\n无人再言。"
    source_pool = [
        {
            "book": "kiem-lai",
            "chapter_id": 120,
            "chunk_idx": 1,
            "is_continuation": True,
            "raw_text": raw,
            "vi_text": clean_vi,
            "glossary_ctx": ctx,
            "style_data": {"name": "tien_hiep", "tone": "cổ phong"},
        }
    ]
    samples = synthesize_repair_samples(
        source_pool, target_count=4, rng=random.Random(20261225)
    )
    assert len(samples) == 4
    modes = {s["repair_mode"] for s in samples}
    assert modes == {"quote", "alias_or_pronoun", "cjk_leak", "missing_term"}
    for sample in samples:
        assert sample["task"] == "repair_json"
        payload = json.loads(sample["messages"][2]["content"])
        assert isinstance(payload["patches"], list) and len(payload["patches"]) == 1
        repaired = _apply_line_patches(sample["broken_vi"], payload["patches"])
        assert repaired == clean_vi
        ver = verify_chunk_translation(raw, repaired, ctx, is_continuation=True)
        assert ver.cjk_char_count == 0
        assert ver.rejected_alias_count == 0
        assert ver.quote_unbalanced is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_phase3_repair_synth.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.phase3_sft.repair_synth'`.

- [ ] **Step 3: Create `tools/phase3_sft/repair_synth.py`**

```python
from __future__ import annotations

import json
import random
import re
from typing import Any

from dich_truyen_agent.models import GlossaryContext
from dich_truyen_agent.orchestrator.hybrid import (
    _apply_line_patches,
    _format_local_glossary_compact,
)
from dich_truyen_agent.orchestrator.hybrid_quality import verify_chunk_translation
from dich_truyen_agent.orchestrator.runners.llama_server import _estimate_prompt_tokens
from tools.phase3_sft import MAX_SAMPLE_EST_TOKENS
from tools.phase3_sft.glossary_slice import build_v2112_repair_messages

REPAIR_MODES: tuple[str, ...] = (
    "quote",
    "alias_or_pronoun",
    "cjk_leak",
    "missing_term",
)
_PRONOUN_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    (r"(?<!\w)hắn(?!\w)", "anh ấy"),
    (r"(?<!\w)nàng(?!\w)", "cô ta"),
    (r"(?<!\w)ta(?!\w)", "tôi"),
)


def _body_line_indices(lines: list[str]) -> list[int]:
    return [
        i
        for i, ln in enumerate(lines)
        if ln.strip() and not (i == 0 and ln.lstrip().startswith("#"))
    ]


def _inject_quote_error(
    lines: list[str],
) -> tuple[int, str, str] | None:
    for idx in _body_line_indices(lines):
        ln = lines[idx]
        if "“" in ln and "”" in ln:
            broken = ln.replace("”", "", 1)
            if broken != ln:
                return idx, broken, "unbalanced_quote"
    for idx in _body_line_indices(lines):
        ln = lines[idx]
        if len(ln.strip()) >= 12:
            return idx, f'"{ln}', "straight_quote"
    return None


def _inject_alias_or_pronoun_error(
    lines: list[str], ctx: GlossaryContext
) -> tuple[int, str, str] | None:
    for term, entry in ctx.terms.items():
        if not entry.rejected_aliases:
            continue
        alias = entry.rejected_aliases[0]
        for idx in _body_line_indices(lines):
            ln = lines[idx]
            if entry.translation in ln:
                broken = ln.replace(entry.translation, alias, 1)
                if broken != ln:
                    return idx, broken, f"rejected_alias:{term}"
    for idx in _body_line_indices(lines):
        ln = lines[idx]
        for pat, bad in _PRONOUN_REPLACEMENTS:
            broken, count = re.subn(pat, bad, ln, count=1, flags=re.IGNORECASE)
            if count > 0 and broken != ln:
                return idx, broken, f"modern_pronoun:{bad}"
    return None


def _inject_cjk_leak(
    lines: list[str], ctx: GlossaryContext
) -> tuple[int, str, str] | None:
    for term, entry in ctx.terms.items():
        for idx in _body_line_indices(lines):
            ln = lines[idx]
            if entry.translation in ln:
                broken = ln.replace(entry.translation, term, 1)
                if broken != ln:
                    return idx, broken, f"cjk_residue:{term}"
    return None


def _inject_missing_term(
    lines: list[str], ctx: GlossaryContext
) -> tuple[int, str, dict[str, str]] | None:
    for term, entry in ctx.terms.items():
        for idx in _body_line_indices(lines):
            ln = lines[idx]
            if entry.translation in ln:
                broken = ln.replace(entry.translation, "thứ đó", 1)
                if broken != ln:
                    return (
                        idx,
                        broken,
                        {"term": term, "expected": entry.translation, "snippet": term},
                    )
    return None


def synthesize_repair_samples(
    source_pool: list[dict[str, Any]],
    *,
    target_count: int = 120,
    rng: random.Random,
    max_est_tokens: int = MAX_SAMPLE_EST_TOKENS,
) -> list[dict[str, Any]]:
    """Deterministically build validated repair_lines JSON SFT samples across 4 fault modes."""
    if not source_pool or target_count <= 0:
        return []
    candidates = list(source_pool)
    rng.shuffle(candidates)
    out: list[dict[str, Any]] = []
    used_cursor = 0
    max_attempts = max(target_count * 6, len(candidates) * 4)

    for attempt in range(max_attempts):
        if len(out) >= target_count:
            break
        mode = REPAIR_MODES[len(out) % len(REPAIR_MODES)]
        src = candidates[used_cursor % len(candidates)]
        used_cursor += 1
        clean_vi = str(src["vi_text"])
        raw_text = str(src["raw_text"])
        ctx: GlossaryContext = src["glossary_ctx"]
        style_data: dict[str, Any] = src["style_data"]
        is_cont = bool(src.get("is_continuation", False))
        chapter_id = int(src["chapter_id"])
        lines = clean_vi.splitlines()
        if len(_body_line_indices(lines)) < 2:
            continue

        bad_lines: list[dict[str, Any]] = []
        missing_terms: list[dict[str, str]] = []
        broken_lines = list(lines)

        if mode == "quote":
            hit = _inject_quote_error(lines)
            if hit is None:
                continue
            idx, broken_line, reason = hit
            broken_lines[idx] = broken_line
            bad_lines.append(
                {
                    "line": idx + 1,
                    "reason": reason,
                    "before": lines[idx - 1] if idx > 0 else "",
                    "text": broken_line,
                    "after": lines[idx + 1] if idx + 1 < len(lines) else "",
                }
            )
            patch_idx = idx
        elif mode == "alias_or_pronoun":
            hit = _inject_alias_or_pronoun_error(lines, ctx)
            if hit is None:
                continue
            idx, broken_line, reason = hit
            broken_lines[idx] = broken_line
            bad_lines.append(
                {
                    "line": idx + 1,
                    "reason": reason,
                    "before": lines[idx - 1] if idx > 0 else "",
                    "text": broken_line,
                    "after": lines[idx + 1] if idx + 1 < len(lines) else "",
                }
            )
            patch_idx = idx
        elif mode == "cjk_leak":
            hit = _inject_cjk_leak(lines, ctx)
            if hit is None:
                continue
            idx, broken_line, reason = hit
            broken_lines[idx] = broken_line
            bad_lines.append(
                {
                    "line": idx + 1,
                    "reason": reason,
                    "before": lines[idx - 1] if idx > 0 else "",
                    "text": broken_line,
                    "after": lines[idx + 1] if idx + 1 < len(lines) else "",
                }
            )
            patch_idx = idx
        else:
            hit_m = _inject_missing_term(lines, ctx)
            if hit_m is None:
                continue
            idx, broken_line, miss = hit_m
            broken_lines[idx] = broken_line
            missing_terms.append(miss)
            patch_idx = idx

        broken_vi = "\n".join(broken_lines)
        patches = [{"line": patch_idx + 1, "text": lines[patch_idx]}]
        repaired = _apply_line_patches(broken_vi, patches)
        if repaired != clean_vi:
            continue
        ver = verify_chunk_translation(raw_text, repaired, ctx, is_continuation=is_cont)
        if ver.cjk_char_count > 0 or ver.rejected_alias_count > 0 or ver.quote_unbalanced:
            continue

        msgs = build_v2112_repair_messages(
            chapter_id=chapter_id,
            style_data=style_data,
            glossary_context_text=_format_local_glossary_compact(ctx),
            bad_lines=bad_lines,
            missing_terms=missing_terms or None,
            translated_lines=broken_lines if missing_terms else None,
            raw_text=raw_text if missing_terms else None,
        )
        assistant_json = json.dumps({"patches": patches}, ensure_ascii=False)
        est_tokens = _estimate_prompt_tokens(
            msgs[0]["content"] + "\n" + msgs[1]["content"] + "\n" + assistant_json
        )
        if est_tokens > max_est_tokens:
            continue
        out.append(
            {
                "id": f"{src['book']}:ch{chapter_id:04d}:c{src['chunk_idx']}:repair:{attempt}",
                "task": "repair_json",
                "repair_mode": mode,
                "book": src["book"],
                "chapter_id": chapter_id,
                "chunk_idx": int(src["chunk_idx"]),
                "prev_tail_source_chapter_id": None,
                "est_total_tokens": est_tokens,
                "broken_vi": broken_vi,
                "messages": [*msgs, {"role": "assistant", "content": assistant_json}],
            }
        )
    return out
```

- [ ] **Step 4: Run tests and ruff**

Run: `uv run python -m pytest tests/test_phase3_repair_synth.py -v && uv run ruff check tools/phase3_sft/repair_synth.py tests/test_phase3_repair_synth.py`
Expected: `1 passed` and `All checks passed!`.

- [ ] **Step 5: Commit**

```bash
git add tools/phase3_sft/repair_synth.py tests/test_phase3_repair_synth.py
git commit -m "feat(phase3): add deterministic 4-mode repair_lines JSON synthesizer"
```

---

### Task 5: Step 3.1 Dataset Builder CLI (`tools/phase3_sft/build_dataset.py`)

**Files:**
- Create: `tools/phase3_sft/build_dataset.py`
- Test: `tests/test_phase3_build_dataset.py`

- [ ] **Step 1: Write failing tests in `tests/test_phase3_build_dataset.py`**

```python
from __future__ import annotations

import json
from pathlib import Path

import yaml

from tools.phase3_sft.build_dataset import build_phase3_dataset


def _write_fake_book(
    books_dir: Path, slug: str, chapter_ids: list[int], *, cjk_len: int = 1200
) -> None:
    b = books_dir / slug
    (b / "raw").mkdir(parents=True)
    (b / "translations").mkdir(parents=True)
    chapters = []
    for cid in chapter_ids:
        raw_fn = f"{cid:04d}-ch.txt"
        tr_fn = f"{cid:04d}-ch.txt"
        raw_body = "\n\n".join(
            [f"第{cid}章 测试", "陈平安挥出剑气。" + ("星" * (cjk_len // 2)), "“他笑了。”" + ("月" * (cjk_len // 2))]
        )
        tr_body = "\n\n".join(
            [
                f"# Chương {cid}: Thử Nghiệm",
                "Trần Bình An vung ra kiếm khí. " + ("Lời văn mượt mà. " * 140),
                "“Hắn cười khẽ.” " + ("Ánh trăng sáng rọi. " * 140),
            ]
        )
        (b / "raw" / raw_fn).write_text(raw_body, encoding="utf-8")
        (b / "translations" / tr_fn).write_text(tr_body, encoding="utf-8")
        chapters.append(
            {
                "chapter_id": cid,
                "raw_filename": raw_fn,
                "translated_filename": tr_fn,
                "state": "completed",
            }
        )
    (b / "chapters.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": chapters}, allow_unicode=True),
        encoding="utf-8",
    )
    (b / "style.yaml").write_text(
        yaml.safe_dump(
            {"name": "tien_hiep", "tone": "cổ phong", "guidelines": ["Giữ Hán-Việt"]},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (b / "glossary.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "terms": {
                    "陈平安": {
                        "translation": "Trần Bình An",
                        "category": "character",
                        "narrator_pronoun": "hắn",
                        "rejected_aliases": ["Trần Bình cũ"],
                        "source": "manual",
                    },
                    "剑气": {
                        "translation": "kiếm khí",
                        "category": "term",
                        "source": "manual",
                    },
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )


def test_build_phase3_dataset_excludes_holdout_and_writes_manifest(
    tmp_path: Path,
) -> None:
    books_dir = tmp_path / "books"
    out_dir = tmp_path / "out"
    # Include both holdout (84, 85, 1495) and clean chapters
    _write_fake_book(books_dir, "kiem-lai", [84, 85, 96, 97, 98, 99], cjk_len=1200)
    _write_fake_book(
        books_dir,
        "gou-zai-chu-sheng-mo-men-dang-ren-cai",
        [10, 11, 12, 13, 1495],
        cjk_len=1200,
    )
    manifest = build_phase3_dataset(
        books_dir=books_dir,
        out_dir=out_dir,
        single_shot_target=4,
        kiem_lai_target=4,
        repair_target=2,
        val_target=2,
        seed=20261225,
    )
    train_rows = [
        json.loads(line)
        for line in (out_dir / "train.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    val_rows = [
        json.loads(line)
        for line in (out_dir / "val.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    all_rows = train_rows + val_rows
    assert manifest["total_records"] == len(all_rows)
    assert manifest["sha256"]["train.jsonl"]
    assert all(r["chapter_id"] not in {84, 85, 1495} for r in all_rows)
    assert all(r["est_total_tokens"] <= 7900 for r in all_rows)
    assert any(r["task"] == "repair_json" for r in all_rows)
    assert all(len(r["messages"]) == 3 for r in all_rows)
    # Chapter 96 follows holdout chapter 95, so prev_tail must be empty.
    ch96 = [r for r in all_rows if r["book"] == "kiem-lai" and r["chapter_id"] == 96]
    assert all(r["prev_tail_source_chapter_id"] is None for r in ch96)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_phase3_build_dataset.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.phase3_sft.build_dataset'`.

- [ ] **Step 3: Create `tools/phase3_sft/build_dataset.py`**

```python
from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Sequence
import hashlib
import json
from pathlib import Path
import random
import sys
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from dich_truyen_agent.glossary import (  # noqa: E402
    _load_glossary,
    _rejected_aliases_by_term,
)
from dich_truyen_agent.models import ChapterCatalog  # noqa: E402
from dich_truyen_agent.orchestrator.hybrid import _format_local_glossary_compact  # noqa: E402
from dich_truyen_agent.orchestrator.hybrid_quality import (  # noqa: E402
    FOREIGN_EAST_ASIAN_RE,
    split_chapter_into_semantic_chunks,
    verify_chunk_translation,
)
from dich_truyen_agent.orchestrator.runners.llama_server import _estimate_prompt_tokens  # noqa: E402
from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars  # noqa: E402
from dich_truyen_agent.paths import workspace_paths  # noqa: E402
from dich_truyen_agent.storage import atomic_write_text, load_yaml_model  # noqa: E402
from tools.phase3_sft import (  # noqa: E402
    DEFAULT_DATASET_DIR,
    MAX_SAMPLE_EST_TOKENS,
    PHASE3_SEED,
    REPO_ROOT,
)
from tools.phase3_sft.aligner import (  # noqa: E402
    align_chunks_to_vi_paragraphs,
    extract_vi_header_and_body_paras,
    filter_aligned_chunk,
)
from tools.phase3_sft.glossary_slice import (  # noqa: E402
    apply_leaf_glossary_dropout,
    build_v2112_translate_messages,
    slice_sft_glossary,
)
from tools.phase3_sft.holdout import (  # noqa: E402
    EXCLUDED_BOOKS,
    HOLDOUT_RANGES,
    assert_no_holdout_leak,
    is_holdout_chapter,
    split_train_val_by_chapter,
)
from tools.phase3_sft.repair_synth import synthesize_repair_samples  # noqa: E402

SINGLE_SHOT_BOOKS: tuple[str, ...] = (
    "khai-cuc-hoang-co-thanh-the",
    "kiem-dao-de-nhat-tien",
    "tien-cong-khai-vat",
    "van-co-de-nhat-than",
    "gou-zai-chu-sheng-mo-men-dang-ren-cai",
)
KIEM_LAI_SLUG = "kiem-lai"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_book_bundle(book_dir: Path) -> tuple[ChapterCatalog, dict[str, Any], dict[str, Any], dict[str, list[str]]]:
    paths = workspace_paths(book_dir.parent, book_dir.name)
    catalog = load_yaml_model(paths.chapters, ChapterCatalog)
    style_data = (
        yaml.safe_load(paths.style.read_text(encoding="utf-8"))
        if paths.style.is_file()
        else {"name": "tien_hiep", "tone": "cổ phong"}
    ) or {"name": "tien_hiep", "tone": "cổ phong"}
    glossary = _load_glossary(paths)
    conflict_report = None
    if paths.conflict_report.is_file():
        from dich_truyen_agent.models import GlossaryConflictReport

        conflict_report = load_yaml_model(paths.conflict_report, GlossaryConflictReport)
    aliases = _rejected_aliases_by_term(glossary, conflict_report)
    return catalog, style_data, glossary.terms, aliases


def _evenly_subsample(
    items: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    if limit <= 0 or len(items) <= limit:
        return items
    step = (len(items) - 1) / max(1, limit - 1)
    idxs = sorted({round(i * step) for i in range(limit)})
    return [items[i] for i in idxs]


def _percentile(values: list[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round((pct / 100.0) * (len(ordered) - 1))))
    return ordered[idx]


def build_phase3_dataset(
    *,
    books_dir: Path,
    out_dir: Path,
    single_shot_target: int = 1200,
    kiem_lai_target: int = 1200,
    repair_target: int = 120,
    val_target: int = 100,
    dropout_rate: float = 0.15,
    empty_prev_tail_prob: float = 0.20,
    max_est_tokens: int = MAX_SAMPLE_EST_TOKENS,
    seed: int = PHASE3_SEED,
) -> dict[str, Any]:
    """Build train.jsonl, val.jsonl, and manifest.json strictly read-only from books_dir."""
    rng = random.Random(seed)
    reject_counts: Counter[str] = Counter()
    single_short: list[dict[str, Any]] = []
    single_main: list[dict[str, Any]] = []
    repair_pool: list[dict[str, Any]] = []

    for slug in SINGLE_SHOT_BOOKS:
        if slug in EXCLUDED_BOOKS:
            continue
        book_dir = books_dir / slug
        if not (book_dir / "chapters.yaml").is_file():
            continue
        catalog, style_data, terms, aliases = _load_book_bundle(book_dir)
        by_id = {ch.chapter_id: ch for ch in catalog.chapters}
        for ch in sorted(catalog.chapters, key=lambda c: c.chapter_id):
            if str(ch.state) not in {"completed", "ChapterState.COMPLETED"} and getattr(ch.state, "value", str(ch.state)) != "completed":
                continue
            if is_holdout_chapter(slug, ch.chapter_id):
                reject_counts["holdout_excluded"] += 1
                continue
            if not ch.raw_filename or not ch.translated_filename:
                continue
            raw_path = book_dir / "raw" / ch.raw_filename
            tr_path = book_dir / "translations" / ch.translated_filename
            if not raw_path.is_file() or not tr_path.is_file():
                continue
            raw_text = raw_path.read_text(encoding="utf-8")
            vi_text = tr_path.read_text(encoding="utf-8").strip()
            raw_cjk = count_cjk_chars(raw_text)
            if raw_cjk < 800 or raw_cjk > 4000:
                reject_counts["single_cjk_bounds"] += 1
                continue
            if FOREIGN_EAST_ASIAN_RE.search(vi_text):
                reject_counts["foreign_east_asian_residue"] += 1
                continue
            header, body_paras = extract_vi_header_and_body_paras(vi_text)
            if not header or not body_paras:
                reject_counts["bad_header"] += 1
                continue
            ratio = len("\n\n".join(body_paras)) / max(1, raw_cjk)
            if ratio < 2.50 or ratio > 5.80:
                reject_counts["single_ratio_bounds"] += 1
                continue
            ctx_full = slice_sft_glossary(
                chapter_id=ch.chapter_id,
                raw_text=raw_text,
                vi_text=vi_text,
                glossary_terms=terms,
                rejected_aliases=aliases,
            )
            ver = verify_chunk_translation(raw_text, vi_text, ctx_full, is_continuation=False)
            if not ver.header_ok or ver.quote_unbalanced or ver.rejected_alias_count > 0:
                reject_counts["single_quality_gate"] += 1
                continue
            ctx_drop, _ = apply_leaf_glossary_dropout(
                ctx_full, raw_text, dropout_rate=dropout_rate, rng=rng
            )
            prev_tail = ""
            prev_src_cid: int | None = None
            prev_entry = by_id.get(ch.chapter_id - 1)
            if (
                prev_entry is not None
                and prev_entry.translated_filename
                and not is_holdout_chapter(slug, ch.chapter_id - 1)
                and rng.random() >= empty_prev_tail_prob
            ):
                p_path = book_dir / "translations" / prev_entry.translated_filename
                if p_path.is_file():
                    prev_tail = p_path.read_text(encoding="utf-8")[-2500:]
                    prev_src_cid = ch.chapter_id - 1
            gloss_compact = _format_local_glossary_compact(ctx_drop)
            msgs = build_v2112_translate_messages(
                chapter_id=ch.chapter_id,
                style_data=style_data,
                glossary_context_text=gloss_compact,
                system_glossary_context_text=gloss_compact,
                prev_tail_text=prev_tail,
                raw_text=raw_text,
                is_continuation=False,
            )
            est = _estimate_prompt_tokens(
                msgs[0]["content"] + "\n" + msgs[1]["content"] + "\n" + vi_text
            )
            if est > max_est_tokens:
                reject_counts["token_limit"] += 1
                continue
            rec = {
                "id": f"{slug}:ch{ch.chapter_id:04d}:s0",
                "task": "translate_single",
                "book": slug,
                "chapter_id": ch.chapter_id,
                "chunk_idx": 0,
                "prev_tail_source_chapter_id": prev_src_cid,
                "est_total_tokens": est,
                "messages": [*msgs, {"role": "assistant", "content": vi_text}],
            }
            if slug == "gou-zai-chu-sheng-mo-men-dang-ren-cai":
                single_main.append(rec)
            else:
                single_short.append(rec)
            repair_pool.append(
                {
                    "book": slug,
                    "chapter_id": ch.chapter_id,
                    "chunk_idx": 0,
                    "is_continuation": False,
                    "raw_text": raw_text,
                    "vi_text": vi_text,
                    "glossary_ctx": ctx_full,
                    "style_data": style_data,
                }
            )

    selected_single = list(single_short)
    rem_single = max(0, single_shot_target - len(selected_single))
    selected_single.extend(_evenly_subsample(single_main, rem_single))

    kl_chunk0: list[dict[str, Any]] = []
    kl_cont: list[dict[str, Any]] = []
    kl_dir = books_dir / KIEM_LAI_SLUG
    if (kl_dir / "chapters.yaml").is_file():
        catalog, style_data, terms, aliases = _load_book_bundle(kl_dir)
        by_id = {ch.chapter_id: ch for ch in catalog.chapters}
        for ch in sorted(catalog.chapters, key=lambda c: c.chapter_id):
            if getattr(ch.state, "value", str(ch.state)) != "completed":
                continue
            if is_holdout_chapter(KIEM_LAI_SLUG, ch.chapter_id):
                reject_counts["holdout_excluded"] += 1
                continue
            if not ch.raw_filename or not ch.translated_filename:
                continue
            raw_path = kl_dir / "raw" / ch.raw_filename
            tr_path = kl_dir / "translations" / ch.translated_filename
            if not raw_path.is_file() or not tr_path.is_file():
                continue
            raw_text = raw_path.read_text(encoding="utf-8")
            vi_text = tr_path.read_text(encoding="utf-8").strip()
            raw_chunks = split_chapter_into_semantic_chunks(raw_text, target_cjk=3500)
            prev_ch_tail = ""
            prev_src_cid: int | None = None
            prev_entry = by_id.get(ch.chapter_id - 1)
            if (
                prev_entry is not None
                and prev_entry.translated_filename
                and not is_holdout_chapter(KIEM_LAI_SLUG, ch.chapter_id - 1)
                and rng.random() >= empty_prev_tail_prob
            ):
                p_path = kl_dir / "translations" / prev_entry.translated_filename
                if p_path.is_file():
                    prev_ch_tail = p_path.read_text(encoding="utf-8")[-2500:]
                    prev_src_cid = ch.chapter_id - 1
            aligned = align_chunks_to_vi_paragraphs(
                chapter_id=ch.chapter_id,
                raw_chunks=raw_chunks,
                vi_full_text=vi_text,
                glossary_terms=terms,
                prev_chapter_tail=prev_ch_tail,
            )
            if not aligned:
                reject_counts["alignment_failed"] += 1
                continue
            for ac in aligned:
                ctx_full = slice_sft_glossary(
                    chapter_id=ch.chapter_id,
                    raw_text=ac.raw_text,
                    vi_text=ac.vi_text,
                    glossary_terms=terms,
                    rejected_aliases=aliases,
                )
                ok, reason = filter_aligned_chunk(ac, ctx_full)
                if not ok:
                    reject_counts[f"kl_{reason}"] += 1
                    continue
                ctx_drop, _ = apply_leaf_glossary_dropout(
                    ctx_full, ac.raw_text, dropout_rate=dropout_rate, rng=rng
                )
                gloss_compact = _format_local_glossary_compact(ctx_drop)
                msgs = build_v2112_translate_messages(
                    chapter_id=ch.chapter_id,
                    style_data=style_data,
                    glossary_context_text=gloss_compact,
                    system_glossary_context_text=gloss_compact,
                    prev_tail_text=ac.prev_tail_text,
                    raw_text=ac.raw_text,
                    is_continuation=ac.is_continuation,
                )
                est = _estimate_prompt_tokens(
                    msgs[0]["content"] + "\n" + msgs[1]["content"] + "\n" + ac.vi_text
                )
                if est > max_est_tokens:
                    reject_counts["token_limit"] += 1
                    continue
                task_name = "translate_cont" if ac.is_continuation else "translate_chunk0"
                rec = {
                    "id": f"{KIEM_LAI_SLUG}:ch{ch.chapter_id:04d}:c{ac.chunk_idx}",
                    "task": task_name,
                    "book": KIEM_LAI_SLUG,
                    "chapter_id": ch.chapter_id,
                    "chunk_idx": ac.chunk_idx,
                    "prev_tail_source_chapter_id": prev_src_cid if ac.chunk_idx == 0 else ch.chapter_id,
                    "est_total_tokens": est,
                    "messages": [*msgs, {"role": "assistant", "content": ac.vi_text}],
                }
                if ac.is_continuation:
                    kl_cont.append(rec)
                else:
                    kl_chunk0.append(rec)
                repair_pool.append(
                    {
                        "book": KIEM_LAI_SLUG,
                        "chapter_id": ch.chapter_id,
                        "chunk_idx": ac.chunk_idx,
                        "is_continuation": ac.is_continuation,
                        "raw_text": ac.raw_text,
                        "vi_text": ac.vi_text,
                        "glossary_ctx": ctx_full,
                        "style_data": style_data,
                    }
                )

    c0_target = round(kiem_lai_target * 0.40)
    cont_target = kiem_lai_target - c0_target
    selected_kl = _evenly_subsample(kl_chunk0, c0_target) + _evenly_subsample(
        kl_cont, cont_target
    )

    repair_raw = synthesize_repair_samples(
        repair_pool, target_count=repair_target, rng=rng, max_est_tokens=max_est_tokens
    )
    repair_records = [
        {k: v for k, v in r.items() if k not in {"broken_vi", "repair_mode"}}
        for r in repair_raw
    ]

    all_records = selected_single + selected_kl + repair_records
    assert_no_holdout_leak(all_records)
    train_rows, val_rows = split_train_val_by_chapter(
        all_records, val_target=val_target, seed=seed
    )
    assert_no_holdout_leak(train_rows)
    assert_no_holdout_leak(val_rows)

    out_dir.mkdir(parents=True, exist_ok=True)
    train_path = out_dir / "train.jsonl"
    val_path = out_dir / "val.jsonl"
    atomic_write_text(
        train_path,
        "\n".join(json.dumps(r, ensure_ascii=False) for r in train_rows) + ("\n" if train_rows else ""),
    )
    atomic_write_text(
        val_path,
        "\n".join(json.dumps(r, ensure_ascii=False) for r in val_rows) + ("\n" if val_rows else ""),
    )

    est_tokens = [int(r["est_total_tokens"]) for r in all_records]
    manifest = {
        "seed": seed,
        "dropout_rate": dropout_rate,
        "max_est_tokens": max_est_tokens,
        "holdout_ranges": {k: [list(rng_t) for rng_t in v] for k, v in HOLDOUT_RANGES.items()},
        "excluded_books": sorted(EXCLUDED_BOOKS),
        "total_records": len(all_records),
        "train_records": len(train_rows),
        "val_records": len(val_rows),
        "by_task": dict(Counter(str(r["task"]) for r in all_records)),
        "by_book": dict(Counter(str(r["book"]) for r in all_records)),
        "est_tokens": {
            "p50": _percentile(est_tokens, 50),
            "p90": _percentile(est_tokens, 90),
            "p99": _percentile(est_tokens, 99),
            "max": max(est_tokens) if est_tokens else 0,
        },
        "rejected": dict(reject_counts),
        "sha256": {
            "train.jsonl": _sha256_file(train_path),
            "val.jsonl": _sha256_file(val_path),
        },
    }
    atomic_write_text(
        out_dir / "manifest.json",
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
    )
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.phase3_sft.build_dataset",
        description="Build Step 3.1 Tien Hiep SFT dataset matching v2.11.2 prompts.",
    )
    parser.add_argument("--books-dir", type=Path, default=REPO_ROOT / "books")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_DATASET_DIR)
    parser.add_argument("--single-shot-target", type=int, default=1200)
    parser.add_argument("--kiem-lai-target", type=int, default=1200)
    parser.add_argument("--repair-target", type=int, default=120)
    parser.add_argument("--val-target", type=int, default=100)
    parser.add_argument("--dropout-rate", type=float, default=0.15)
    parser.add_argument("--seed", type=int, default=PHASE3_SEED)
    args = parser.parse_args(argv)
    manifest = build_phase3_dataset(
        books_dir=args.books_dir,
        out_dir=args.out_dir,
        single_shot_target=args.single_shot_target,
        kiem_lai_target=args.kiem_lai_target,
        repair_target=args.repair_target,
        val_target=args.val_target,
        dropout_rate=args.dropout_rate,
        seed=args.seed,
    )
    print(json.dumps(manifest, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run tests and ruff**

Run: `uv run python -m pytest tests/test_phase3_build_dataset.py -v && uv run ruff check tools/phase3_sft/build_dataset.py tests/test_phase3_build_dataset.py`
Expected: `1 passed` and `All checks passed!`.

- [ ] **Step 5: Commit**

```bash
git add tools/phase3_sft/build_dataset.py tests/test_phase3_build_dataset.py
git commit -m "feat(phase3): add Step 3.1 SFT dataset builder CLI matching v2.11.2 prompts"
```

---

### Task 6: Vertex AI Container, CPU-Only Weight Staging & Unsloth Trainer (`tools/phase3_sft/train_sft.py` + `docker/`)

**Files:**
- Create: `tools/phase3_sft/docker/Dockerfile`
- Create: `tools/phase3_sft/docker/cloudbuild_image.yaml`
- Create: `tools/phase3_sft/docker/cloudbuild_stage_model.yaml`
- Create: `tools/phase3_sft/train_sft.py`
- Test: `tests/test_phase3_train_sft_helpers.py`

- [ ] **Step 1: Write failing tests in `tests/test_phase3_train_sft_helpers.py`**

```python
from __future__ import annotations

from pathlib import Path
import types

import pytest

from tools.phase3_sft.train_sft import (
    choose_canary_rank_config,
    compute_dynamic_full_timeout_s,
    find_latest_checkpoint,
    select_gemma4_2d_lora_targets,
    should_halt_for_loss,
)


def _build_fake_gemma4_module_names() -> list[str]:
    names = ["model.embed_tokens"]
    for i in range(30):
        names.extend(
            [
                f"model.language_model.layers.{i}.self_attn.q_proj",
                f"model.language_model.layers.{i}.self_attn.k_proj",
                f"model.language_model.layers.{i}.self_attn.o_proj",
                f"model.language_model.layers.{i}.mlp.gate_proj",
                f"model.language_model.layers.{i}.mlp.up_proj",
                f"model.language_model.layers.{i}.mlp.down_proj",
                f"model.language_model.layers.{i}.experts.gate_up_proj",
                f"model.language_model.layers.{i}.experts.down_proj",
            ]
        )
        if i not in {5, 11, 17, 23, 29}:
            names.append(f"model.language_model.layers.{i}.self_attn.v_proj")
    # Decoy vision/audio towers that must NEVER be selected.
    for i in range(4):
        names.extend(
            [
                f"model.vision_tower.encoder.layers.{i}.self_attn.q_proj",
                f"model.vision_tower.encoder.layers.{i}.mlp.gate_proj",
                f"model.audio_tower.layers.{i}.self_attn.q_proj",
            ]
        )
    return names


def test_select_gemma4_2d_lora_targets_returns_exact_205_and_blocks_towers() -> None:
    fake_names = _build_fake_gemma4_module_names()
    fake_model = types.SimpleNamespace(
        named_modules=lambda: [(n, object()) for n in fake_names]
    )
    selected = select_gemma4_2d_lora_targets(fake_model)
    assert len(selected) == 205
    assert all("vision_tower" not in n and "audio_tower" not in n for n in selected)
    assert all("experts" not in n for n in selected)

    with pytest.raises(ValueError, match="205"):
        select_gemma4_2d_lora_targets(
            types.SimpleNamespace(named_modules=lambda: [("model.language_model.layers.0.self_attn.q_proj", object())])
        )


def test_choose_canary_rank_config_thresholds() -> None:
    assert choose_canary_rank_config(
        [{"rank": 64, "max_seq_length": 8192, "peak_vram_gib": 34.2, "oom": False}]
    ) == {"rank": 64, "lora_alpha": 64, "max_seq_length": 8192, "peak_vram_gib": 34.2}

    assert choose_canary_rank_config(
        [
            {"rank": 64, "max_seq_length": 8192, "peak_vram_gib": 39.5, "oom": True},
            {"rank": 32, "max_seq_length": 8192, "peak_vram_gib": 33.8, "oom": False},
        ]
    ) == {"rank": 32, "lora_alpha": 32, "max_seq_length": 8192, "peak_vram_gib": 33.8}

    assert choose_canary_rank_config(
        [
            {"rank": 64, "max_seq_length": 8192, "peak_vram_gib": 39.0, "oom": True},
            {"rank": 32, "max_seq_length": 8192, "peak_vram_gib": 37.0, "oom": False},
            {"rank": 32, "max_seq_length": 6144, "peak_vram_gib": 30.5, "oom": False},
        ]
    ) == {"rank": 32, "lora_alpha": 32, "max_seq_length": 6144, "peak_vram_gib": 30.5}


def test_find_latest_checkpoint_and_loss_circuit_breaker(tmp_path: Path) -> None:
    assert find_latest_checkpoint(tmp_path) is None
    (tmp_path / "checkpoint-50").mkdir()
    (tmp_path / "checkpoint-150").mkdir()
    (tmp_path / "checkpoint-100").mkdir()
    assert find_latest_checkpoint(tmp_path) == tmp_path / "checkpoint-150"
    assert should_halt_for_loss({"loss": 1.23, "grad_norm": 0.45}) is False
    assert should_halt_for_loss({"loss": float("nan")}) is True
    assert should_halt_for_loss({"grad_norm": float("inf")}) is True
    assert compute_dynamic_full_timeout_s(18.0, 230) == 6624
    assert compute_dynamic_full_timeout_s(30.0, 230) == 9000
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_phase3_train_sft_helpers.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.phase3_sft.train_sft'`.

- [ ] **Step 3: Create `docker/Dockerfile`, `cloudbuild_image.yaml`, `cloudbuild_stage_model.yaml`, and `train_sft.py`**

`tools/phase3_sft/docker/Dockerfile`:
```dockerfile
FROM pytorch/pytorch:2.6.0-cuda12.4-cudnn9-runtime

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    git curl ca-certificates && rm -rf /var/lib/apt/lists/*

# Pinned Unsloth + Gemma 4 stack (rebuilt explicitly via Cloud Build, never on A100 runtime).
RUN pip install --upgrade pip && pip install \
    "unsloth==2026.4.4" \
    "transformers>=4.57.0" \
    "peft>=0.15.0" \
    "trl>=0.16.0" \
    "bitsandbytes>=0.45.5" \
    "accelerate>=1.5.0" \
    "datasets>=3.4.0" \
    "safetensors>=0.5.3" \
    "google-cloud-storage>=3.0.0"

WORKDIR /app
COPY tools/phase3_sft /app/tools/phase3_sft
ENTRYPOINT ["python", "-m", "tools.phase3_sft.train_sft"]
```

`tools/phase3_sft/docker/cloudbuild_image.yaml`:
```yaml
steps:
  - name: gcr.io/cloud-builders/docker
    args:
      - build
      - -f
      - tools/phase3_sft/docker/Dockerfile
      - -t
      - ${_IMAGE_URI}
      - .
images:
  - ${_IMAGE_URI}
options:
  machineType: E2_HIGHCPU_8
  diskSizeGb: 100
timeout: 1800s
```

`tools/phase3_sft/docker/cloudbuild_stage_model.yaml`:
```yaml
steps:
  - name: python:3.12-slim
    entrypoint: bash
    args:
      - -ceu
      - |
        pip install --no-cache-dir "huggingface_hub>=0.29.0" "google-cloud-storage>=3.0.0"
        python -c "
        from huggingface_hub import snapshot_download
        snapshot_download(
            repo_id='${_HF_REPO}',
            local_dir='/workspace/model',
            ignore_patterns=['*.msgpack', '*.h5', '*.ot'],
        )
        "
        apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
        pip install --no-cache-dir "gsutil" || true
        python -c "
        import os, pathlib
        from google.cloud import storage
        dest = '${_GCS_MODEL_URI}'.removeprefix('gs://')
        bucket_name, prefix = dest.split('/', 1)
        prefix = prefix.rstrip('/')
        client = storage.Client()
        bucket = client.bucket(bucket_name)
        root = pathlib.Path('/workspace/model')
        for p in sorted(root.rglob('*')):
            if p.is_file():
                rel = p.relative_to(root).as_posix()
                blob = bucket.blob(f'{prefix}/{rel}')
                blob.upload_from_filename(str(p), timeout=600)
                print(f'uploaded {rel} ({p.stat().st_size} bytes)')
        "
options:
  machineType: E2_HIGHCPU_8
  diskSizeGb: 100
timeout: 3600s
```

`tools/phase3_sft/train_sft.py`:
```python
from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
import math
from pathlib import Path
import re
import shutil
import time
from typing import Any

EXPECTED_2D_TARGET_COUNT = 205
VRAM_CEILING_GIB = 35.5
FULL_TIMEOUT_CAP_S = 9000

_FORBIDDEN_MODULE_RE = re.compile(
    r"(?:vision_tower|embed_vision|audio_tower|experts)", re.IGNORECASE
)
_LANG_LAYER_TARGET_RE = re.compile(
    r"(?:^|\.)language_model\.layers\.\d+\.(?:self_attn\.(?:q|k|v|o)_proj|mlp\.(?:gate|up|down)_proj)$"
)
_PLAIN_LAYER_TARGET_RE = re.compile(
    r"(?:^|\.)layers\.\d+\.(?:self_attn\.(?:q|k|v|o)_proj|mlp\.(?:gate|up|down)_proj)$"
)
_CHECKPOINT_DIR_RE = re.compile(r"^checkpoint-(\d+)$")


def select_gemma4_2d_lora_targets(
    model: Any, *, expected_count: int = EXPECTED_2D_TARGET_COUNT
) -> list[str]:
    """Select exact 205 Gemma-4 2D Dense language modules, blocking vision/audio/experts."""
    all_names = [name for name, _mod in model.named_modules()]
    has_vision = any(_FORBIDDEN_MODULE_RE.search(n) for n in all_names)
    selected = [
        n
        for n in all_names
        if _LANG_LAYER_TARGET_RE.match(n) and not _FORBIDDEN_MODULE_RE.search(n)
    ]
    if not selected and not has_vision:
        selected = [
            n
            for n in all_names
            if _PLAIN_LAYER_TARGET_RE.match(n) and not _FORBIDDEN_MODULE_RE.search(n)
        ]
    unique_sorted = sorted(set(selected))
    if len(unique_sorted) != expected_count:
        raise ValueError(
            f"Expected exact {expected_count} 2D Gemma-4 LoRA target modules, "
            f"got {len(unique_sorted)}"
        )
    return unique_sorted


def choose_canary_rank_config(
    probes: list[dict[str, Any]], *, vram_ceiling_gib: float = VRAM_CEILING_GIB
) -> dict[str, Any]:
    """Pick highest safe (rank, max_seq_length) from ordered canary probes."""
    for probe in probes:
        if not probe.get("oom") and float(probe.get("peak_vram_gib", 999.0)) <= vram_ceiling_gib:
            rank = int(probe["rank"])
            return {
                "rank": rank,
                "lora_alpha": rank,
                "max_seq_length": int(probe["max_seq_length"]),
                "peak_vram_gib": round(float(probe["peak_vram_gib"]), 2),
            }
    raise RuntimeError(f"All canary VRAM probes exceeded {vram_ceiling_gib} GiB: {probes}")


def compute_dynamic_full_timeout_s(
    canary_sec_per_step: float, total_steps: int, *, cap_s: int = FULL_TIMEOUT_CAP_S
) -> int:
    """Compute safe Vertex AI timeout from measured canary throughput, capped at 2.5h."""
    est = math.ceil(1.6 * max(1.0, float(canary_sec_per_step)) * max(1, int(total_steps)))
    return min(cap_s, max(1800, est))


def find_latest_checkpoint(checkpoints_dir: Path) -> Path | None:
    """Return checkpoint-<step> subdirectory with highest numeric step, or None."""
    if not checkpoints_dir.is_dir():
        return None
    best_step = -1
    best_path: Path | None = None
    for child in checkpoints_dir.iterdir():
        if not child.is_dir():
            continue
        m = _CHECKPOINT_DIR_RE.match(child.name)
        if m:
            step = int(m.group(1))
            if step > best_step:
                best_step = step
                best_path = child
    return best_path


def should_halt_for_loss(logs: dict[str, Any]) -> bool:
    """Return True if any tracked loss or gradient norm value is NaN or infinite."""
    for key in ("loss", "eval_loss", "grad_norm"):
        if key not in logs:
            continue
        val = logs[key]
        if isinstance(val, (int, float)) and not math.isfinite(float(val)):
            return True
    return False


def copy_model_dir_to_local_ssd(gcs_fuse_dir: Path, local_ssd_dir: Path = Path("/tmp/model")) -> Path:
    """Copy staged 4-bit weights from same-region GCS FUSE mount onto local SSD once."""
    if local_ssd_dir.exists() and any(local_ssd_dir.iterdir()):
        return local_ssd_dir
    local_ssd_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(gcs_fuse_dir, local_ssd_dir, dirs_exist_ok=True)
    return local_ssd_dir


def build_nan_circuit_breaker_callback() -> Any:
    """Create a Transformers TrainerCallback halting immediately on NaN/Inf loss."""
    from transformers import TrainerCallback

    class _NaNLossCircuitBreaker(TrainerCallback):
        def on_log(self, args: Any, state: Any, control: Any, logs: dict[str, Any] | None = None, **kwargs: Any) -> Any:
            if logs and should_halt_for_loss(logs):
                print(f"CIRCUIT_BREAKER: non-finite metric detected: {logs}", flush=True)
                control.should_training_stop = True
            return control

    return _NaNLossCircuitBreaker()


def build_epoch_one_snapshot_callback(epoch1_dir: Path) -> Any:
    """Create a TrainerCallback saving an immutable epoch1_adapter/ snapshot at 1.0 epoch."""
    from transformers import TrainerCallback

    class _EpochOneSnapshot(TrainerCallback):
        def __init__(self) -> None:
            self._saved = False

        def on_epoch_end(self, args: Any, state: Any, control: Any, model: Any = None, **kwargs: Any) -> Any:
            if not self._saved and model is not None and (state.epoch or 0.0) >= 0.99:
                epoch1_dir.mkdir(parents=True, exist_ok=True)
                model.save_pretrained(str(epoch1_dir))
                self._saved = True
                print(f"Saved immutable epoch-1 adapter snapshot to {epoch1_dir}", flush=True)
            return control

    return _EpochOneSnapshot()


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _run_single_training(
    *,
    model_source: str,
    train_rows: list[dict[str, Any]],
    val_rows: list[dict[str, Any]],
    output_dir: Path,
    rank: int,
    max_seq_length: int,
    max_steps: int,
    num_train_epochs: float,
    resume: bool,
) -> dict[str, Any]:
    import torch
    from datasets import Dataset
    from transformers import EarlyStoppingCallback, TrainingArguments
    from trl import SFTTrainer
    from unsloth import FastLanguageModel
    from unsloth.chat_templates import train_on_responses_only

    torch.cuda.reset_peak_memory_stats()
    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=model_source,
        max_seq_length=max_seq_length,
        dtype=torch.bfloat16,
        load_in_4bit=True,
    )
    target_modules = select_gemma4_2d_lora_targets(model)
    model = FastLanguageModel.get_peft_model(
        model,
        r=rank,
        lora_alpha=rank,
        lora_dropout=0.0,
        bias="none",
        target_modules=target_modules,
        use_gradient_checkpointing="unsloth",
        random_state=20261225,
    )

    def _fmt(row: dict[str, Any]) -> dict[str, str]:
        return {
            "text": tokenizer.apply_chat_template(
                row["messages"], tokenize=False, add_generation_prompt=False
            )
        }

    train_ds = Dataset.from_list([_fmt(r) for r in train_rows])
    val_ds = Dataset.from_list([_fmt(r) for r in val_rows]) if val_rows else None
    ckpt_dir = output_dir / "checkpoints"
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    args = TrainingArguments(
        output_dir=str(ckpt_dir),
        per_device_train_batch_size=1,
        gradient_accumulation_steps=16,
        warmup_ratio=0.05,
        learning_rate=5e-5,
        lr_scheduler_type="cosine",
        weight_decay=0.01,
        max_grad_norm=1.0,
        optim="adamw_8bit",
        bf16=True,
        fp16=False,
        logging_steps=10 if max_steps <= 0 else 1,
        save_strategy="steps",
        save_steps=50 if max_steps <= 0 else max_steps,
        save_total_limit=3,
        eval_strategy="steps" if (val_ds is not None and max_steps <= 0) else "no",
        eval_steps=50,
        load_best_model_at_end=(val_ds is not None and max_steps <= 0),
        metric_for_best_model="eval_loss",
        num_train_epochs=num_train_epochs,
        max_steps=max_steps,
        seed=20261225,
        report_to="none",
    )
    callbacks = [build_nan_circuit_breaker_callback()]
    if max_steps <= 0:
        callbacks.append(build_epoch_one_snapshot_callback(output_dir / "epoch1_adapter"))
        if val_ds is not None:
            callbacks.append(EarlyStoppingCallback(early_stopping_patience=2))

    trainer = SFTTrainer(
        model=model,
        tokenizer=tokenizer,
        train_dataset=train_ds,
        eval_dataset=val_ds,
        dataset_text_field="text",
        max_seq_length=max_seq_length,
        packing=False,
        args=args,
        callbacks=callbacks,
    )
    trainer = train_on_responses_only(
        trainer,
        instruction_part="<start_of_turn>user\n",
        response_part="<start_of_turn>model\n",
    )
    latest_ckpt = find_latest_checkpoint(ckpt_dir) if resume else None
    t0 = time.monotonic()
    train_res = trainer.train(
        resume_from_checkpoint=str(latest_ckpt) if latest_ckpt is not None else None
    )
    wall = time.monotonic() - t0
    peak_vram = float(torch.cuda.max_memory_allocated()) / (1024**3)
    steps_done = max(1, int(trainer.state.global_step or 1))
    best_dir = output_dir / "best_adapter"
    best_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(best_dir))
    return {
        "rank": rank,
        "max_seq_length": max_seq_length,
        "target_module_count": len(target_modules),
        "peak_vram_gib": round(peak_vram, 2),
        "sec_per_step": round(wall / steps_done, 2),
        "global_step": steps_done,
        "train_loss": float(train_res.training_loss),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.phase3_sft.train_sft")
    parser.add_argument("--mode", choices=("canary", "full"), required=True)
    parser.add_argument("--model-source", required=True)
    parser.add_argument("--train-jsonl", type=Path, required=True)
    parser.add_argument("--val-jsonl", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--rank", type=int, default=64)
    parser.add_argument("--max-seq-length", type=int, default=8192)
    parser.add_argument("--epochs", type=float, default=1.5)
    parser.add_argument("--canary-steps", type=int, default=10)
    args = parser.parse_args(argv)

    src_path = Path(args.model_source)
    model_source = (
        str(copy_model_dir_to_local_ssd(src_path))
        if src_path.is_dir() and str(src_path).startswith("/gcs/")
        else args.model_source
    )
    train_rows = _load_jsonl(args.train_jsonl)
    val_rows = _load_jsonl(args.val_jsonl)
    args.output_dir.mkdir(parents=True, exist_ok=True)

    if args.mode == "canary":
        longest = sorted(
            train_rows, key=lambda r: int(r.get("est_total_tokens", 0)), reverse=True
        )[:16]
        probes: list[dict[str, Any]] = []
        last_metrics: dict[str, Any] | None = None
        for r, seq in ((64, 8192), (32, 8192), (32, 6144)):
            try:
                m = _run_single_training(
                    model_source=model_source,
                    train_rows=longest,
                    val_rows=[],
                    output_dir=args.output_dir / f"probe_r{r}_{seq}",
                    rank=r,
                    max_seq_length=seq,
                    max_steps=args.canary_steps,
                    num_train_epochs=1.0,
                    resume=False,
                )
                probes.append({**m, "oom": False})
                last_metrics = m
                if m["peak_vram_gib"] <= VRAM_CEILING_GIB:
                    break
            except RuntimeError as exc:
                if "out of memory" not in str(exc).lower():
                    raise
                probes.append({"rank": r, "max_seq_length": seq, "peak_vram_gib": 40.0, "oom": True})
        chosen = choose_canary_rank_config(probes)
        report = {
            "passed": True,
            "chosen": chosen,
            "probes": probes,
            "sec_per_step": last_metrics["sec_per_step"] if last_metrics else 0.0,
            "target_module_count": EXPECTED_2D_TARGET_COUNT,
        }
        (args.output_dir / "canary_report.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )
        return 0

    metrics = _run_single_training(
        model_source=model_source,
        train_rows=train_rows,
        val_rows=val_rows,
        output_dir=args.output_dir,
        rank=args.rank,
        max_seq_length=args.max_seq_length,
        max_steps=-1,
        num_train_epochs=args.epochs,
        resume=True,
    )
    (args.output_dir / "training_metrics.json").write_text(
        json.dumps(metrics, indent=2) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run tests and ruff**

Run: `uv run python -m pytest tests/test_phase3_train_sft_helpers.py -v && uv run ruff check tools/phase3_sft/train_sft.py tests/test_phase3_train_sft_helpers.py`
Expected: `3 passed` and `All checks passed!`.

- [ ] **Step 5: Commit**

```bash
git add tools/phase3_sft/docker/Dockerfile tools/phase3_sft/docker/cloudbuild_image.yaml tools/phase3_sft/docker/cloudbuild_stage_model.yaml tools/phase3_sft/train_sft.py tests/test_phase3_train_sft_helpers.py
git commit -m "feat(phase3): add pinned Unsloth Gemma 4 container, CPU model staging, and train_sft.py"
```

---
### Task 7: Vertex AI Orchestration, USD Caps, 7-Day GCS Lifecycle & `--cleanup-cloud` (`tools/phase3_sft/submit_vertex_job.py`)

**Files:**
- Create: `tools/phase3_sft/submit_vertex_job.py`
- Test: `tests/test_phase3_submit_vertex_job.py`

- [ ] **Step 1: Write failing tests in `tests/test_phase3_submit_vertex_job.py`**

```python
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.phase3_sft.submit_vertex_job import (
    build_bucket_lifecycle_json,
    build_vertex_custom_job_spec,
    estimate_job_cost_usd,
    main,
)


def test_bucket_lifecycle_and_cost_estimate_guard() -> None:
    lifecycle = build_bucket_lifecycle_json(delete_after_days=7)
    assert lifecycle["rule"][0]["action"]["type"] == "Delete"
    assert lifecycle["rule"][0]["condition"]["age"] == 7

    canary_cost = estimate_job_cost_usd(
        timeout_s=1800, boot_disk_gb=150, region="us-central1"
    )
    assert 0.1 < canary_cost["total_usd"] <= 0.80

    full_cost = estimate_job_cost_usd(
        timeout_s=9000, boot_disk_gb=150, region="us-central1"
    )
    assert full_cost["total_usd"] <= 4.50


def test_vertex_custom_job_spec_uses_spot_pd_ssd_and_hard_timeout() -> None:
    spec = build_vertex_custom_job_spec(
        display_name="phase3-canary-r1",
        image_uri="us-central1-docker.pkg.dev/demo/phase3-sft/unsloth-gemma4:v1",
        bucket_uri="gs://demo-bucket",
        run_id="r1",
        mode="canary",
        timeout_s=1800,
        rank=64,
        max_seq_length=8192,
        boot_disk_gb=150,
    )
    pool = spec["workerPoolSpecs"][0]
    assert pool["machineSpec"]["machineType"] == "a2-highgpu-1g"
    assert pool["machineSpec"]["acceleratorType"] == "NVIDIA_TESLA_A100"
    assert pool["machineSpec"]["acceleratorCount"] == 1
    assert pool["diskSpec"]["bootDiskType"] == "pd-ssd"
    assert pool["diskSpec"]["bootDiskSizeGb"] == 150
    assert spec["scheduling"]["strategy"] == "SPOT"
    assert spec["scheduling"]["timeout"] == "1800s"


def test_submit_full_requires_canary_report_and_respects_usd_cap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str], *, input_text: str | None = None) -> tuple[int, str, str]:
        calls.append(cmd)
        return 0, "", ""

    rc = main(
        [
            "--submit",
            "--mode",
            "full",
            "--project",
            "demo-proj",
            "--region",
            "us-central1",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "run01",
            "--canary-report",
            str(tmp_path / "missing.json"),
            "--yes",
        ],
        cmd_runner=fake_runner,
    )
    assert rc == 2
    assert "canary_report" in capsys.readouterr().err

    canary_report = tmp_path / "canary_report.json"
    canary_report.write_text(
        json.dumps(
            {
                "passed": True,
                "chosen": {"rank": 64, "max_seq_length": 8192, "peak_vram_gib": 32.1},
                "sec_per_step": 18.0,
            }
        ),
        encoding="utf-8",
    )
    rc_cap = main(
        [
            "--submit",
            "--mode",
            "canary",
            "--project",
            "demo-proj",
            "--region",
            "us-central1",
            "--bucket",
            "gs://demo-bucket",
            "--run-id",
            "run01",
            "--max-usd-cap",
            "0.10",
            "--yes",
        ],
        cmd_runner=fake_runner,
    )
    assert rc_cap == 2
    assert calls == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_phase3_submit_vertex_job.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.phase3_sft.submit_vertex_job'`.

- [ ] **Step 3: Create `tools/phase3_sft/submit_vertex_job.py`**

```python
from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools.convert_gemma4_lora import convert_peft_to_gguf_lora  # noqa: E402
from tools.phase3_sft import (  # noqa: E402
    CANARY_MAX_USD_CAP,
    CANARY_TIMEOUT_S,
    DEFAULT_AR_REPO,
    DEFAULT_BASE_MODEL_HF,
    DEFAULT_BOOT_DISK_GB,
    DEFAULT_DATASET_DIR,
    DEFAULT_IMAGE_NAME,
    DEFAULT_IMAGE_TAG,
    DEFAULT_MODEL_GCS_SUBPATH,
    DEFAULT_REGION,
    FULL_MAX_USD_CAP,
    REPO_ROOT,
)
from tools.phase3_sft.train_sft import compute_dynamic_full_timeout_s  # noqa: E402

REQUIRED_APIS: tuple[str, ...] = (
    "cloudbuild.googleapis.com",
    "artifactregistry.googleapis.com",
    "aiplatform.googleapis.com",
    "storage.googleapis.com",
)
# Conservative worst-case Spot rates (USD/hour) per region for cost ceiling enforcement.
SPOT_A100_40GB_USD_PER_HR: dict[str, float] = {
    "us-central1": 1.40,
    "europe-west4": 1.55,
    "asia-southeast1": 1.75,
}
PD_SSD_USD_PER_GB_HR = 0.17 / 730.0

CmdRunner = Callable[..., tuple[int, str, str]]


def _default_cmd_runner(
    cmd: list[str], *, input_text: str | None = None
) -> tuple[int, str, str]:
    proc = subprocess.run(
        cmd,
        input=input_text,
        text=True,
        capture_output=True,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def build_bucket_lifecycle_json(*, delete_after_days: int = 7) -> dict[str, Any]:
    """Return GCS lifecycle policy JSON deleting temporary objects after N days."""
    return {
        "rule": [
            {
                "action": {"type": "Delete"},
                "condition": {"age": int(delete_after_days)},
            }
        ]
    }


def estimate_job_cost_usd(
    *, timeout_s: int, boot_disk_gb: int = DEFAULT_BOOT_DISK_GB, region: str = DEFAULT_REGION
) -> dict[str, float]:
    """Estimate upper-bound USD cost for a Spot A100 40GB job including boot pd-ssd."""
    hours = max(0.0, float(timeout_s) / 3600.0)
    gpu_rate = SPOT_A100_40GB_USD_PER_HR.get(region, 1.75)
    gpu_usd = hours * gpu_rate
    disk_usd = hours * boot_disk_gb * PD_SSD_USD_PER_GB_HR
    return {
        "hours_cap": round(hours, 2),
        "gpu_usd": round(gpu_usd, 2),
        "disk_usd": round(disk_usd, 2),
        "total_usd": round(gpu_usd + disk_usd, 2),
    }


def _gcs_to_fuse_path(uri: str) -> str:
    return "/gcs/" + uri.removeprefix("gs://").rstrip("/")


def build_vertex_custom_job_spec(
    *,
    display_name: str,
    image_uri: str,
    bucket_uri: str,
    run_id: str,
    mode: str,
    timeout_s: int,
    rank: int,
    max_seq_length: int,
    boot_disk_gb: int = DEFAULT_BOOT_DISK_GB,
    model_gcs_subpath: str = DEFAULT_MODEL_GCS_SUBPATH,
) -> dict[str, Any]:
    """Build Vertex AI CustomJob JSON spec pinned to a2-highgpu-1g SPOT + pd-ssd."""
    run_fuse = _gcs_to_fuse_path(f"{bucket_uri.rstrip('/')}/phase3_sft/{run_id}")
    model_fuse = _gcs_to_fuse_path(f"{bucket_uri.rstrip('/')}/{model_gcs_subpath}")
    args = [
        "--mode",
        mode,
        "--model-source",
        model_fuse,
        "--train-jsonl",
        f"{run_fuse}/data/train.jsonl",
        "--val-jsonl",
        f"{run_fuse}/data/val.jsonl",
        "--output-dir",
        f"{run_fuse}/outputs/{mode}",
        "--rank",
        str(rank),
        "--max-seq-length",
        str(max_seq_length),
    ]
    return {
        "displayName": display_name,
        "scheduling": {
            "strategy": "SPOT",
            "timeout": f"{int(timeout_s)}s",
        },
        "workerPoolSpecs": [
            {
                "machineSpec": {
                    "machineType": "a2-highgpu-1g",
                    "acceleratorType": "NVIDIA_TESLA_A100",
                    "acceleratorCount": 1,
                },
                "replicaCount": 1,
                "diskSpec": {
                    "bootDiskType": "pd-ssd",
                    "bootDiskSizeGb": int(boot_disk_gb),
                },
                "containerSpec": {
                    "imageUri": image_uri,
                    "args": args,
                },
            }
        ],
    }


def _resolve_image_uri(project: str, region: str, ar_repo: str) -> str:
    return f"{region}-docker.pkg.dev/{project}/{ar_repo}/{DEFAULT_IMAGE_NAME}:{DEFAULT_IMAGE_TAG}"


def _run_preflight(project: str, cmd_runner: CmdRunner) -> int:
    rc, out, err = cmd_runner(
        ["gcloud", "services", "list", "--enabled", f"--project={project}", "--format=value(config.name)"]
    )
    if rc != 0:
        print(f"Preflight failed listing APIs: {err}", file=sys.stderr)
        return 1
    enabled = {ln.strip() for ln in out.splitlines() if ln.strip()}
    missing = [api for api in REQUIRED_APIS if api not in enabled]
    if missing:
        print(
            f"Missing required GCP APIs: {', '.join(missing)}. "
            f"Enable with: gcloud services enable {' '.join(missing)} --project={project}",
            file=sys.stderr,
        )
        return 2
    print("Preflight OK: all required APIs enabled.")
    return 0


def _ensure_bucket(project: str, region: str, bucket_uri: str, cmd_runner: CmdRunner) -> int:
    rc, _out, _err = cmd_runner(["gcloud", "storage", "buckets", "describe", bucket_uri])
    if rc != 0:
        rc_mk, _o, e = cmd_runner(
            ["gcloud", "storage", "buckets", "create", bucket_uri, f"--project={project}", f"--location={region}"]
        )
        if rc_mk != 0:
            print(f"Failed creating bucket {bucket_uri}: {e}", file=sys.stderr)
            return 1
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(build_bucket_lifecycle_json(delete_after_days=7), fh)
        lc_path = Path(fh.name)
    try:
        rc_lc, _o, e = cmd_runner(
            ["gcloud", "storage", "buckets", "update", bucket_uri, f"--lifecycle-file={lc_path}"]
        )
    finally:
        lc_path.unlink(missing_ok=True)
    if rc_lc != 0:
        print(f"Failed setting 7-day lifecycle on {bucket_uri}: {e}", file=sys.stderr)
        return 1
    print(f"Bucket ready with 7-day Delete lifecycle: {bucket_uri}")
    return 0


def main(argv: Sequence[str] | None = None, *, cmd_runner: CmdRunner = _default_cmd_runner) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.phase3_sft.submit_vertex_job")
    parser.add_argument("--project", default=os.environ.get("GCP_PROJECT_ID", ""))
    parser.add_argument("--region", default=os.environ.get("GCP_REGION", DEFAULT_REGION))
    parser.add_argument("--bucket", default=os.environ.get("GCP_BUCKET_URI", ""))
    parser.add_argument("--ar-repo", default=os.environ.get("GCP_AR_REPO", DEFAULT_AR_REPO))
    parser.add_argument("--run-id", default="sft-v1")
    parser.add_argument("--dataset-dir", type=Path, default=DEFAULT_DATASET_DIR)
    parser.add_argument("--canary-report", type=Path, default=None)
    parser.add_argument("--total-steps", type=int, default=230)
    parser.add_argument("--max-usd-cap", type=float, default=None)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--base-gguf", type=Path, default=None)
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--ensure-bucket", action="store_true")
    parser.add_argument("--build-image", action="store_true")
    parser.add_argument("--stage-model", action="store_true")
    parser.add_argument("--submit", action="store_true")
    parser.add_argument("--mode", choices=("canary", "full"), default="canary")
    parser.add_argument("--pull-and-convert", action="store_true")
    parser.add_argument("--cleanup-cloud", action="store_true")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)

    if not args.project:
        print("Missing --project or GCP_PROJECT_ID env var.", file=sys.stderr)
        return 2
    image_uri = _resolve_image_uri(args.project, args.region, args.ar_repo)

    if args.preflight:
        return _run_preflight(args.project, cmd_runner)
    if args.ensure_bucket:
        return _ensure_bucket(args.project, args.region, args.bucket, cmd_runner)
    if args.build_image:
        cmd_runner(
            [
                "gcloud",
                "artifacts",
                "repositories",
                "create",
                args.ar_repo,
                "--repository-format=docker",
                f"--location={args.region}",
                f"--project={args.project}",
            ]
        )
        rc, _o, e = cmd_runner(
            [
                "gcloud",
                "builds",
                "submit",
                str(REPO_ROOT),
                f"--project={args.project}",
                f"--region={args.region}",
                f"--config={REPO_ROOT / 'tools/phase3_sft/docker/cloudbuild_image.yaml'}",
                f"--substitutions=_IMAGE_URI={image_uri}",
            ]
        )
        if rc != 0:
            print(f"Cloud Build image failed: {e}", file=sys.stderr)
            return 1
        return 0
    if args.stage_model:
        model_gcs = f"{args.bucket.rstrip('/')}/{DEFAULT_MODEL_GCS_SUBPATH}"
        rc, _o, e = cmd_runner(
            [
                "gcloud",
                "builds",
                "submit",
                "--no-source",
                f"--project={args.project}",
                f"--region={args.region}",
                f"--config={REPO_ROOT / 'tools/phase3_sft/docker/cloudbuild_stage_model.yaml'}",
                f"--substitutions=_HF_REPO={DEFAULT_BASE_MODEL_HF},_GCS_MODEL_URI={model_gcs}",
            ]
        )
        if rc != 0:
            print(f"CPU model staging failed: {e}", file=sys.stderr)
            return 1
        return 0
    if args.submit:
        cap = args.max_usd_cap
        if cap is None:
            cap = CANARY_MAX_USD_CAP if args.mode == "canary" else FULL_MAX_USD_CAP
        if args.mode == "full":
            if args.canary_report is None or not args.canary_report.is_file():
                print(
                    "Refusing --mode full: valid --canary-report JSON is required.",
                    file=sys.stderr,
                )
                return 2
            cr = json.loads(args.canary_report.read_text(encoding="utf-8"))
            if not cr.get("passed"):
                print("Refusing --mode full: canary_report.passed is not true.", file=sys.stderr)
                return 2
            chosen = cr["chosen"]
            rank = int(chosen["rank"])
            max_seq = int(chosen["max_seq_length"])
            timeout_s = compute_dynamic_full_timeout_s(float(cr["sec_per_step"]), args.total_steps)
        else:
            rank, max_seq, timeout_s = 64, 8192, CANARY_TIMEOUT_S

        est = estimate_job_cost_usd(
            timeout_s=timeout_s, boot_disk_gb=DEFAULT_BOOT_DISK_GB, region=args.region
        )
        print(
            f"Estimate [{args.mode} | {args.region} | timeout={timeout_s}s | r={rank} | seq={max_seq}]: "
            f"gpu<=${est['gpu_usd']:.2f} + disk<=${est['disk_usd']:.2f} = ${est['total_usd']:.2f} (cap=${cap:.2f})"
        )
        if est["total_usd"] > cap:
            print(
                f"Refusing submit: worst-case cost ${est['total_usd']:.2f} exceeds --max-usd-cap ${cap:.2f}.",
                file=sys.stderr,
            )
            return 2
        if not args.yes:
            ans = input("Proceed to submit Vertex AI Spot job? [y/N]: ").strip().lower()
            if ans != "y":
                print("Aborted by user.")
                return 2
        data_uri = f"{args.bucket.rstrip('/')}/phase3_sft/{args.run_id}/data"
        rc_up, _o, e = cmd_runner(
            [
                "gcloud",
                "storage",
                "cp",
                str(args.dataset_dir / "train.jsonl"),
                str(args.dataset_dir / "val.jsonl"),
                data_uri + "/",
            ]
        )
        if rc_up != 0:
            print(f"Dataset upload failed: {e}", file=sys.stderr)
            return 1
        spec = build_vertex_custom_job_spec(
            display_name=f"phase3-{args.mode}-{args.run_id}",
            image_uri=image_uri,
            bucket_uri=args.bucket,
            run_id=args.run_id,
            mode=args.mode,
            timeout_s=timeout_s,
            rank=rank,
            max_seq_length=max_seq,
        )
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
            json.dump(spec, fh, indent=2)
            cfg_path = Path(fh.name)
        try:
            rc, out, e = cmd_runner(
                [
                    "gcloud",
                    "ai",
                    "custom-jobs",
                    "create",
                    f"--project={args.project}",
                    f"--region={args.region}",
                    f"--display-name=phase3-{args.mode}-{args.run_id}",
                    f"--config={cfg_path}",
                ]
            )
        finally:
            cfg_path.unlink(missing_ok=True)
        if rc != 0:
            print(f"Vertex job submit failed: {e}", file=sys.stderr)
            return 1
        print(out)
        return 0
    if args.pull_and_convert:
        out_dir = args.out_dir or (
            Path(os.environ["USERPROFILE"]) / ".local" / "llama-server" / "models"
        )
        base_gguf = args.base_gguf or (
            Path(os.environ["USERPROFILE"])
            / ".local"
            / "llama-server"
            / "models"
            / "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf"
        )
        local_art = DEFAULT_DATASET_DIR / "artifacts" / args.run_id
        local_art.mkdir(parents=True, exist_ok=True)
        gcs_full = f"{args.bucket.rstrip('/')}/phase3_sft/{args.run_id}/outputs/full"
        for sub in ("epoch1_adapter", "best_adapter"):
            rc, _o, e = cmd_runner(
                ["gcloud", "storage", "cp", "-r", f"{gcs_full}/{sub}", str(local_art)]
            )
            if rc != 0:
                print(f"Warning: could not fetch {sub}: {e}", file=sys.stderr)
                continue
            tag = "epoch1" if sub == "epoch1_adapter" else "best"
            gguf_out = out_dir / f"gemma-4-26B-A4B-tien-hiep-sft-{args.run_id}-{tag}.lora.gguf"
            cfg = json.loads((local_art / sub / "adapter_config.json").read_text(encoding="utf-8"))
            alpha = float(cfg.get("lora_alpha", cfg.get("r", 64)))
            convert_peft_to_gguf_lora(
                base_gguf_path=base_gguf,
                safetensors_path=local_art / sub / "adapter_model.safetensors",
                out_path=gguf_out,
                alpha=alpha,
            )
            print(f"Converted {sub} -> {gguf_out}")
        return 0
    if args.cleanup_cloud:
        rc1, _o1, e1 = cmd_runner(
            ["gcloud", "artifacts", "docker", "images", "delete", image_uri, "--delete-tags", "--quiet"]
        )
        rc2, _o2, e2 = cmd_runner(
            ["gcloud", "storage", "rm", "-r", f"{args.bucket.rstrip('/')}/phase3_sft/{args.run_id}"]
        )
        if rc1 != 0 or rc2 != 0:
            print(f"Cleanup warnings: ar={e1!r} gcs={e2!r}", file=sys.stderr)
            return 1
        print("Cloud image and run artifacts deleted cleanly.")
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run tests and ruff**

Run: `uv run python -m pytest tests/test_phase3_submit_vertex_job.py -v && uv run ruff check tools/phase3_sft/submit_vertex_job.py tests/test_phase3_submit_vertex_job.py`
Expected: `3 passed` and `All checks passed!`.

- [ ] **Step 5: Commit**

```bash
git add tools/phase3_sft/submit_vertex_job.py tests/test_phase3_submit_vertex_job.py
git commit -m "feat(phase3): add Vertex AI Spot submitter with USD caps, 7-day lifecycle, and cleanup"
```

---

### Task 8: 2-Tier Local A/B Evaluator, Baseline Cache & Shuffled 3-Way Blind Judge (`tools/phase3_sft/eval_holdout_ab.py`)

**Files:**
- Create: `tools/phase3_sft/eval_holdout_ab.py`
- Test: `tests/test_phase3_eval_holdout_ab.py`

- [ ] **Step 1: Write failing tests in `tests/test_phase3_eval_holdout_ab.py`**

```python
from __future__ import annotations

from tools.phase3_sft.eval_holdout_ab import (
    build_baseline_cache_key,
    evaluate_phase3_gates,
    select_winning_checkpoint,
    shuffle_three_way_labels,
)


def test_baseline_cache_key_is_deterministic_and_sensitive() -> None:
    k1 = build_baseline_cache_key(
        base_gguf_id="base-v1", prompt_hash="p1", snapshot_hashes={"a": "1"}
    )
    k2 = build_baseline_cache_key(
        base_gguf_id="base-v1", prompt_hash="p1", snapshot_hashes={"a": "1"}
    )
    k3 = build_baseline_cache_key(
        base_gguf_id="base-v1", prompt_hash="p2", snapshot_hashes={"a": "1"}
    )
    assert k1 == k2
    assert k1 != k3


def test_shuffle_three_way_labels_varies_by_chapter() -> None:
    m1 = shuffle_three_way_labels(book="kiem-lai", chapter_id=84, seed=20261225)
    m2 = shuffle_three_way_labels(book="kiem-lai", chapter_id=1077, seed=20261225)
    assert set(m1.keys()) == {"A", "B", "C"}
    assert set(m1.values()) == {"base", "sft", "agy_reference"}
    assert m1 == shuffle_three_way_labels(book="kiem-lai", chapter_id=84, seed=20261225)
    assert set(m2.values()) == {"base", "sft", "agy_reference"}


def test_select_winning_checkpoint_prefers_fewer_errors_and_escalations() -> None:
    best = select_winning_checkpoint(
        [
            {
                "name": "epoch1",
                "hard_errors": 0,
                "would_escalate_chunks": 1,
                "avg_decode_tok_s": 86.5,
                "mtp_accept_pct": 38.2,
            },
            {
                "name": "best",
                "hard_errors": 0,
                "would_escalate_chunks": 2,
                "avg_decode_tok_s": 87.1,
                "mtp_accept_pct": 37.9,
            },
        ]
    )
    assert best["name"] == "epoch1"


def test_evaluate_phase3_gates_pass_and_close_decisions() -> None:
    close_res = evaluate_phase3_gates(
        base_score=6.4,
        sft_score=7.9,
        agy_score=8.8,
        hard_errors=0,
        avg_decode_tok_s=84.2,
        base_would_escalate=11,
        sft_would_escalate=6,
        tier2_chapter_escalated=0,
    )
    assert close_res["pass_gate"] is True
    assert close_res["close_phase3"] is True  # gap 0.9 <= 1.0

    dpo_res = evaluate_phase3_gates(
        base_score=6.2,
        sft_score=7.4,
        agy_score=8.9,
        hard_errors=0,
        avg_decode_tok_s=83.0,
        base_would_escalate=11,
        sft_would_escalate=7,
        tier2_chapter_escalated=0,
    )
    assert dpo_res["pass_gate"] is True
    assert dpo_res["close_phase3"] is False  # gap 1.5 > 1.0 and score < 8.0

    fail_res = evaluate_phase3_gates(
        base_score=6.5,
        sft_score=7.2,
        agy_score=8.9,
        hard_errors=0,
        avg_decode_tok_s=82.0,
        base_would_escalate=10,
        sft_would_escalate=10,
        tier2_chapter_escalated=0,
    )
    assert fail_res["pass_gate"] is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m pytest tests/test_phase3_eval_holdout_ab.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tools.phase3_sft.eval_holdout_ab'`.

- [ ] **Step 3: Create `tools/phase3_sft/eval_holdout_ab.py`**

```python
from __future__ import annotations

import argparse
from collections.abc import Sequence
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[2]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from dich_truyen_agent.glossary import build_chapter_glossary_context  # noqa: E402
from dich_truyen_agent.models import ChapterCatalog  # noqa: E402
from dich_truyen_agent.orchestrator.hybrid import (  # noqa: E402
    _apply_line_patches,
    _format_local_glossary_compact,
)
from dich_truyen_agent.orchestrator.hybrid_quality import (  # noqa: E402
    FOREIGN_EAST_ASIAN_RE,
    normalize_scene_dividers,
    split_chapter_into_semantic_chunks,
    verify_chunk_translation,
)
from dich_truyen_agent.orchestrator.runners.llama_server import (  # noqa: E402
    LlamaServerManager,
    LlamaServerRunner,
)
from dich_truyen_agent.storage import atomic_write_text, load_yaml_model  # noqa: E402
from tools.phase3_sft import DEFAULT_EVAL_DIR, PHASE3_SEED, REPO_ROOT  # noqa: E402
from tools.phase3_sft.glossary_slice import load_frozen_snapshot_glossary  # noqa: E402
from tools.phase3_sft.holdout import EVAL_SLICES  # noqa: E402


def build_baseline_cache_key(
    *, base_gguf_id: str, prompt_hash: str, snapshot_hashes: dict[str, str]
) -> str:
    """Compute deterministic SHA-256 cache key for Pure-Local Base v2.11.2 outputs."""
    payload = json.dumps(
        {
            "base_gguf_id": base_gguf_id,
            "prompt_hash": prompt_hash,
            "snapshot_hashes": dict(sorted(snapshot_hashes.items())),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def shuffle_three_way_labels(
    *, book: str, chapter_id: int, seed: int = PHASE3_SEED
) -> dict[str, str]:
    """Shuffle A/B/C labels deterministically and independently per chapter."""
    rng = random.Random(f"{seed}:{book}:{chapter_id}")
    candidates = ["base", "sft", "agy_reference"]
    rng.shuffle(candidates)
    return {"A": candidates[0], "B": candidates[1], "C": candidates[2]}


def select_winning_checkpoint(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Select best checkpoint from quick dual-book screen."""
    if not candidates:
        raise ValueError("No checkpoint screen results provided")
    return sorted(
        candidates,
        key=lambda c: (
            int(c.get("hard_errors", 999)),
            int(c.get("would_escalate_chunks", 999)),
            -float(c.get("avg_decode_tok_s", 0.0)),
            -float(c.get("mtp_accept_pct", 0.0)),
        ),
    )[0]


def evaluate_phase3_gates(
    *,
    base_score: float,
    sft_score: float,
    agy_score: float,
    hard_errors: int,
    avg_decode_tok_s: float,
    base_would_escalate: int,
    sft_would_escalate: int,
    tier2_chapter_escalated: int = 0,
) -> dict[str, Any]:
    """Evaluate calibrated Step 3.2 Pass Gate and Phase-3-Close Gate."""
    delta_vs_base = round(sft_score - base_score, 2)
    gap_vs_agy = round(agy_score - sft_score, 2)
    pass_gate = (
        hard_errors == 0
        and avg_decode_tok_s >= 65.0
        and sft_would_escalate < base_would_escalate
        and tier2_chapter_escalated == 0
        and delta_vs_base >= 1.00
    )
    close_phase3 = pass_gate and (gap_vs_agy <= 1.00 or sft_score >= 8.00)
    return {
        "pass_gate": pass_gate,
        "close_phase3": close_phase3,
        "delta_vs_base": delta_vs_base,
        "gap_vs_agy": gap_vs_agy,
        "next_action": (
            "CLOSE_PHASE3"
            if close_phase3
            else ("OPEN_STEP_33_DPO" if pass_gate else "ITERATE_SFT")
        ),
    }


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _run_pure_local_slice(
    *,
    books_dir: Path,
    slices: Sequence[dict[str, Any]],
    out_dir: Path,
    base_gguf: Path,
    mtp_gguf: Path | None,
    lora_gguf: Path | None,
    port: int,
) -> dict[str, Any]:
    llama_bin = (
        Path(os.environ["USERPROFILE"])
        / ".local"
        / "llama-server"
        / "bin"
        / "llama-server.exe"
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "llama_server.log"
    mgr = LlamaServerManager(
        base_url=f"http://127.0.0.1:{port}",
        binary_path=str(llama_bin),
        model_path=str(base_gguf),
        mtp_model_path=str(mtp_gguf) if mtp_gguf else None,
        lora_path=str(lora_gguf) if lora_gguf else None,
        ctx_size=16384,
        n_cpu_moe=None,
        log_path=log_path,
    )
    runner = LlamaServerRunner(
        base_url=f"http://127.0.0.1:{port}",
        ctx_size=16384,
        model_path=str(base_gguf),
    )

    chapter_results: list[dict[str, Any]] = []
    decode_samples: list[float] = []
    draft_total = 0
    draft_accepted = 0
    hard_errors = 0
    would_escalate_chunks = 0

    with mgr:
        for sl in slices:
            book_dir = books_dir / sl["book"]
            catalog = load_yaml_model(book_dir / "chapters.yaml", ChapterCatalog)
            by_id = {ch.chapter_id: ch for ch in catalog.chapters}
            style_data = (
                yaml.safe_load((book_dir / "style.yaml").read_text(encoding="utf-8"))
                if (book_dir / "style.yaml").is_file()
                else {"name": "tien_hiep", "tone": "cổ phong"}
            ) or {"name": "tien_hiep", "tone": "cổ phong"}
            snap_path = book_dir / "checkpoints" / "glossary-snapshots" / sl["snapshot"]
            glossary, aliases = load_frozen_snapshot_glossary(snap_path)
            for cid in sl["chapters"]:
                ch = by_id[cid]
                raw_text = (book_dir / "raw" / ch.raw_filename).read_text(encoding="utf-8")
                chunks = split_chapter_into_semantic_chunks(raw_text, target_cjk=3500)
                chapter_ctx = build_chapter_glossary_context(
                    book_dir, cid, raw_text, glossary=glossary, rejected_aliases=aliases
                )
                chapter_compact = _format_local_glossary_compact(chapter_ctx)
                prev_tail = ""
                translated_parts: list[str] = []
                ch_would_esc = 0
                ch_hard_err = 0
                for idx, raw_chunk in enumerate(chunks):
                    ctx = build_chapter_glossary_context(
                        book_dir, cid, raw_chunk, glossary=glossary, rejected_aliases=aliases
                    )
                    ctx_compact = _format_local_glossary_compact(ctx)
                    res = runner.translate_text(
                        chapter_id=cid,
                        style_data=style_data,
                        glossary_context_text=ctx_compact,
                        system_glossary_context_text=chapter_compact,
                        prev_tail_text=prev_tail,
                        raw_text=raw_chunk,
                        is_continuation=idx > 0,
                    )
                    decode_samples.append(res.decode_tok_per_s)
                    draft_total += res.draft_total
                    draft_accepted += res.draft_accepted
                    vi_chunk = normalize_scene_dividers(raw_chunk, res.content)
                    ver = verify_chunk_translation(
                        raw_chunk, vi_chunk, ctx, is_continuation=idx > 0
                    )
                    if not ver.ok and ver.bad_lines:
                        try:
                            patches, rep_res = runner.repair_lines(
                                chapter_id=cid,
                                bad_lines=ver.bad_lines[:15],
                                glossary_context_text=ctx_compact,
                                style_data=style_data,
                            )
                            decode_samples.append(rep_res.decode_tok_per_s)
                            draft_total += rep_res.draft_total
                            draft_accepted += rep_res.draft_accepted
                            vi_chunk = _apply_line_patches(vi_chunk, patches)
                        except Exception:
                            ch_hard_err += 1
                    ver_after = verify_chunk_translation(
                        raw_chunk, vi_chunk, ctx, is_continuation=idx > 0
                    )
                    if FOREIGN_EAST_ASIAN_RE.search(vi_chunk) or ver_after.dropped_content:
                        ch_hard_err += 1
                    if not ver_after.ok:
                        ch_would_esc += 1
                    translated_parts.append(vi_chunk.strip())
                    prev_tail = vi_chunk[-1500:]
                full_vi = "\n\n".join(translated_parts)
                tr_out = out_dir / f"{sl['book']}-ch{cid:04d}.txt"
                atomic_write_text(tr_out, full_vi + "\n")
                hard_errors += ch_hard_err
                would_escalate_chunks += ch_would_esc
                chapter_results.append(
                    {
                        "book": sl["book"],
                        "chapter_id": cid,
                        "chunks": len(chunks),
                        "hard_errors": ch_hard_err,
                        "would_escalate_chunks": ch_would_esc,
                        "translation_path": str(tr_out),
                    }
                )

    avg_decode = round(sum(decode_samples) / max(1, len(decode_samples)), 2)
    mtp_pct = round(100.0 * draft_accepted / max(1, draft_total), 2) if draft_total else 0.0
    summary = {
        "hard_errors": hard_errors,
        "would_escalate_chunks": would_escalate_chunks,
        "avg_decode_tok_s": avg_decode,
        "mtp_accept_pct": mtp_pct,
        "chapters": chapter_results,
    }
    atomic_write_text(out_dir / "summary.json", json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.phase3_sft.eval_holdout_ab")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scr = sub.add_parser("screen-checkpoints")
    p_scr.add_argument("--epoch1-lora", type=Path, required=True)
    p_scr.add_argument("--best-lora", type=Path, required=True)
    p_scr.add_argument("--books-dir", type=Path, default=REPO_ROOT / "books")
    p_scr.add_argument("--port", type=int, default=1239)

    p_t1 = sub.add_parser("run-tier1")
    p_t1.add_argument("--sft-lora", type=Path, required=True)
    p_t1.add_argument("--books-dir", type=Path, default=REPO_ROOT / "books")
    p_t1.add_argument("--port", type=int, default=1239)
    p_t1.add_argument("--refresh-baseline", action="store_true")

    p_t2 = sub.add_parser("run-tier2")
    p_t2.add_argument("--sft-lora", type=Path, required=True)
    p_t2.add_argument("--books-dir", type=Path, default=REPO_ROOT / "books")
    args = parser.parse_args(argv)

    models_dir = Path(os.environ["USERPROFILE"]) / ".local" / "llama-server" / "models"
    base_gguf = models_dir / "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf"
    mtp_gguf = models_dir / "mtp-gemma-4-26B-A4B-it.gguf"

    if args.command == "screen-checkpoints":
        screen_slices = (
            {"name": "kl_84", "book": "kiem-lai", "chapters": (84,), "snapshot": "chapter-0050.yaml"},
            {"name": "gz_1500", "book": "gou-zai-chu-sheng-mo-men-dang-ren-cai", "chapters": (1500,), "snapshot": "chapter-1470.yaml"},
        )
        rows = []
        for name, lora in (("epoch1", args.epoch1_lora), ("best", args.best_lora)):
            res = _run_pure_local_slice(
                books_dir=args.books_dir,
                slices=screen_slices,
                out_dir=DEFAULT_EVAL_DIR / "screen" / name,
                base_gguf=base_gguf,
                mtp_gguf=mtp_gguf,
                lora_gguf=lora,
                port=args.port,
            )
            rows.append({"name": name, "lora": str(lora), **res})
        winner = select_winning_checkpoint(rows)
        print(json.dumps({"winner": winner, "candidates": rows}, indent=2, ensure_ascii=False))
        return 0

    if args.command == "run-tier1":
        snap_hashes = {
            sl["name"]: _file_sha256(
                args.books_dir / sl["book"] / "checkpoints" / "glossary-snapshots" / sl["snapshot"]
            )
            for sl in EVAL_SLICES
        }
        cache_key = build_baseline_cache_key(
            base_gguf_id=base_gguf.name,
            prompt_hash=_file_sha256(REPO_ROOT / "tools" / "phase3_sft" / "glossary_slice.py"),
            snapshot_hashes=snap_hashes,
        )
        base_dir = DEFAULT_EVAL_DIR / "baseline_cache" / cache_key
        if (base_dir / "summary.json").is_file() and not args.refresh_baseline:
            base_summary = json.loads((base_dir / "summary.json").read_text(encoding="utf-8"))
        else:
            base_summary = _run_pure_local_slice(
                books_dir=args.books_dir,
                slices=EVAL_SLICES,
                out_dir=base_dir,
                base_gguf=base_gguf,
                mtp_gguf=mtp_gguf,
                lora_gguf=None,
                port=args.port,
            )
        sft_dir = DEFAULT_EVAL_DIR / "tier1_sft"
        sft_summary = _run_pure_local_slice(
            books_dir=args.books_dir,
            slices=EVAL_SLICES,
            out_dir=sft_dir,
            base_gguf=base_gguf,
            mtp_gguf=mtp_gguf,
            lora_gguf=args.sft_lora,
            port=args.port,
        )
        if sft_summary["mtp_accept_pct"] < 22.0 or sft_summary["avg_decode_tok_s"] < 65.0:
            sft_mtp_off_dir = DEFAULT_EVAL_DIR / "tier1_sft_mtp_off"
            sft_summary = _run_pure_local_slice(
                books_dir=args.books_dir,
                slices=EVAL_SLICES,
                out_dir=sft_mtp_off_dir,
                base_gguf=base_gguf,
                mtp_gguf=None,
                lora_gguf=args.sft_lora,
                port=args.port,
            )
        blind_map = {
            f"{sl['book']}:ch{cid}": shuffle_three_way_labels(book=sl["book"], chapter_id=cid)
            for sl in EVAL_SLICES
            for cid in sl["chapters"]
        }
        atomic_write_text(
            DEFAULT_EVAL_DIR / "blind_3way_key.json",
            json.dumps(blind_map, indent=2, ensure_ascii=False) + "\n",
        )
        print(
            json.dumps(
                {"cache_key": cache_key, "base": base_summary, "sft": sft_summary},
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    # Tier 2 end-to-end orchestrator smoke on Ch.84-85 + Ch.1077, 1081
    smoke_jobs = (
        ("ch84_85", 84, 85, "chapter-0050.yaml"),
        ("ch1077", 1077, 1077, "chapter-1050.yaml"),
        ("ch1081", 1081, 1081, "chapter-1050.yaml"),
    )
    overall_rc = 0
    for tag, start_ch, end_ch, snap in smoke_jobs:
        target = DEFAULT_EVAL_DIR / f"tier2_smoke_{tag}"
        clone_cmd = [
            sys.executable,
            str(REPO_ROOT / "tools" / "clone_book_benchmark.py"),
            "--source",
            str(args.books_dir / "kiem-lai"),
            "--target",
            str(target),
            "--slug",
            f"phase3-t2-{tag}",
            "--keep-glossary",
            "--start-chapter",
            str(start_ch),
            "--end-chapter",
            str(end_ch),
            "--glossary-snapshot",
            str(args.books_dir / "kiem-lai" / "checkpoints" / "glossary-snapshots" / snap),
        ]
        subprocess.run(clone_cmd, check=True)
        orch_cmd = [
            sys.executable,
            str(REPO_ROOT / "main.py"),
            "orchestrate",
            "--workspace",
            str(target),
            "--start-at",
            "translate",
            "--stop-after",
            "translate",
            "--engine",
            "hybrid",
            "--hybrid-glossary-mode",
            "off",
            "--llama-lora",
            str(args.sft_lora),
            "-y",
            "--json",
        ]
        rc = subprocess.run(orch_cmd, check=False).returncode
        if rc != 0:
            overall_rc = rc
    return overall_rc


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run tests and ruff**

Run: `uv run python -m pytest tests/test_phase3_eval_holdout_ab.py -v && uv run ruff check tools/phase3_sft/eval_holdout_ab.py tests/test_phase3_eval_holdout_ab.py`
Expected: `4 passed` and `All checks passed!`.

- [ ] **Step 5: Commit**

```bash
git add tools/phase3_sft/eval_holdout_ab.py tests/test_phase3_eval_holdout_ab.py
git commit -m "feat(phase3): add 2-tier local A/B evaluator, baseline cache, and 3-way blind key"
```

---

### Task 9: Live Step 3.1 Dataset Build (`$0`) + User-Confirmed Step 3.2 Vertex AI Execution, Acceptance & Cleanup

**Files:**
- Create (after live Step 3.2 run): `docs/benchmarks/2026-12-25-gemma4-26b-phase3-sft-acceptance.md`

- [ ] **Step 1: Build real Step 3.1 dataset locally (`$0`, read-only `books/*`)**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m tools.phase3_sft.build_dataset --out-dir .tmp/phase3_sft
```
Expected: writes `.tmp/phase3_sft/train.jsonl`, `.tmp/phase3_sft/val.jsonl`, `.tmp/phase3_sft/manifest.json` with `total_records` near `2,520` (`~1,200` single-shot, `~1,200` `kiem-lai` multi-chunk, `~120` `repair_json`), `est_tokens.max <= 7900`, `0` holdout leaks.

- [ ] **Step 2: Run full repository quality gates on Step 3.1 + Step 3.2 tooling (`$0`)**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest -q
uv run ruff check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py tools/convert_gemma4_lora.py tools/local_benchmark/lora_smoketest.py tools/phase3_sft .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff format --check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py tools/convert_gemma4_lora.py tools/local_benchmark/lora_smoketest.py tools/phase3_sft .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
uv run python tools/check_privacy_hygiene.py
```
Expected: all 5 exit `0`.

- [ ] **Step 3: [USER CONFIRMATION GATE] Cloud Setup, CPU Model Staging & Canary (`<=$0.80` cap)**

*(Pause and obtain explicit user confirmation before executing any billable GCP command; pass real values via `.env` or CLI flags.)*
```powershell
uv run python -m tools.phase3_sft.submit_vertex_job --preflight
uv run python -m tools.phase3_sft.submit_vertex_job --ensure-bucket
uv run python -m tools.phase3_sft.submit_vertex_job --build-image
uv run python -m tools.phase3_sft.submit_vertex_job --stage-model
uv run python -m tools.phase3_sft.submit_vertex_job --submit --mode canary --run-id sft-v1 --max-usd-cap 0.80
```
Expected: confirms `205` modules, selects safe `(rank, max_seq_length)` with `peak_vram_gib <= 35.5`, writes `canary_report.json` to GCS, and passes local `.lora.gguf` roundtrip smoke test on port `1239`.

- [ ] **Step 4: [USER CONFIRMATION GATE] Full SFT (`<=$4.50` cap, dynamic timeout `<= 9000s`), Pull & Convert**

```powershell
uv run python -m tools.phase3_sft.submit_vertex_job --submit --mode full --run-id sft-v1 --canary-report .tmp/phase3_sft/canary_report.json --max-usd-cap 4.50
uv run python -m tools.phase3_sft.submit_vertex_job --pull-and-convert --run-id sft-v1
```
Expected: exports both `...-epoch1.lora.gguf` and `...-best.lora.gguf` into `%USERPROFILE%\.local\llama-server\models\`.

- [ ] **Step 5: Run 4-min Checkpoint Screen, Tier 1 (17 Holdout + 3-Way Blind Judge), Tier 2 Smoke & Cleanup Cloud**

```powershell
uv run python -m tools.phase3_sft.eval_holdout_ab screen-checkpoints --epoch1-lora "%USERPROFILE%\.local\llama-server\models\gemma-4-26B-A4B-tien-hiep-sft-sft-v1-epoch1.lora.gguf" --best-lora "%USERPROFILE%\.local\llama-server\models\gemma-4-26B-A4B-tien-hiep-sft-sft-v1-best.lora.gguf"
uv run python -m tools.phase3_sft.eval_holdout_ab run-tier1 --sft-lora "<WINNER_LORA_GGUF>"
uv run python -m tools.phase3_sft.eval_holdout_ab run-tier2 --sft-lora "<WINNER_LORA_GGUF>"
uv run python -m tools.phase3_sft.submit_vertex_job --cleanup-cloud --run-id sft-v1
```
Write sanitized report `docs/benchmarks/2026-12-25-gemma4-26b-phase3-sft-acceptance.md`, verify `tools/check_privacy_hygiene.py`, and commit:
```powershell
git add docs/benchmarks/2026-12-25-gemma4-26b-phase3-sft-acceptance.md
git commit -m "docs(benchmarks): add Phase 3 Tien Hiep SFT 2-tier A/B acceptance report"
```
