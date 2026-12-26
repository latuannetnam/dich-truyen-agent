from __future__ import annotations

import argparse
from collections.abc import Sequence
import gc
import json
import math
from pathlib import Path
import re
import shutil
import time
from typing import Any

from tools.phase3_sft import (
    EXPECTED_2D_TARGET_COUNT,
    FULL_TIMEOUT_CAP_S,
    PHASE3_SEED,
)

VRAM_CEILING_GIB = 35.5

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
        if _LANG_LAYER_TARGET_RE.search(n) and not _FORBIDDEN_MODULE_RE.search(n)
    ]
    if not selected and not has_vision:
        selected = [
            n
            for n in all_names
            if _PLAIN_LAYER_TARGET_RE.search(n) and not _FORBIDDEN_MODULE_RE.search(n)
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
        if (
            not probe.get("oom")
            and float(probe.get("peak_vram_gib", 999.0)) <= vram_ceiling_gib
        ):
            rank = int(probe["rank"])
            return {
                "rank": rank,
                "lora_alpha": rank,
                "max_seq_length": int(probe["max_seq_length"]),
                "peak_vram_gib": round(float(probe["peak_vram_gib"]), 2),
            }
    raise RuntimeError(
        f"All canary VRAM probes exceeded {vram_ceiling_gib} GiB: {probes}"
    )


def compute_dynamic_full_timeout_s(
    canary_sec_per_step: float,
    total_steps: int,
    *,
    cap_s: int = FULL_TIMEOUT_CAP_S,
) -> int:
    """Compute safe Vertex AI timeout from measured canary throughput, capped at 2.5h."""
    est = math.ceil(
        1.6 * max(1.0, float(canary_sec_per_step)) * max(1, int(total_steps))
    )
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


def assert_response_only_mask_valid(labels: Sequence[int]) -> None:
    """Raise ValueError unless labels contain both masked prompt (-100) and assistant tokens."""
    has_masked = any(tok == -100 for tok in labels)
    has_unmasked = any(tok != -100 for tok in labels)
    if not has_masked or not has_unmasked:
        raise ValueError(
            "Response-only label mask invalid: expected both -100 (masked prompt) "
            f"and non--100 (assistant response) tokens (has_masked={has_masked}, "
            f"has_unmasked={has_unmasked}, length={len(labels)})."
        )


def copy_model_dir_to_local_ssd(
    gcs_fuse_dir: Path, local_ssd_dir: Path = Path("/tmp/model")
) -> Path:
    """Copy staged model weights from same-region GCS FUSE mount onto local SSD once."""
    if local_ssd_dir.exists() and any(local_ssd_dir.iterdir()):
        return local_ssd_dir
    local_ssd_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        gcs_fuse_dir,
        local_ssd_dir,
        dirs_exist_ok=True,
        copy_function=shutil.copyfile,
    )
    return local_ssd_dir


def _clear_cuda_cache() -> None:
    """Release Python and CUDA cached allocations between canary probes."""
    gc.collect()
    try:
        import torch
    except ImportError:
        return
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def build_nan_circuit_breaker_callback() -> Any:
    """Create a Transformers TrainerCallback halting immediately on NaN/Inf loss."""
    from transformers import TrainerCallback

    class _NaNLossCircuitBreaker(TrainerCallback):
        def __init__(self) -> None:
            self.tripped = False

        def on_log(
            self,
            args: Any,
            state: Any,
            control: Any,
            logs: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> Any:
            if logs and should_halt_for_loss(logs):
                print(
                    f"CIRCUIT_BREAKER: non-finite metric detected: {logs}", flush=True
                )
                self.tripped = True
                control.should_training_stop = True
            return control

    return _NaNLossCircuitBreaker()


def build_epoch_one_snapshot_callback(epoch1_dir: Path) -> Any:
    """Create a TrainerCallback saving an immutable epoch1_adapter/ snapshot at 1.0 epoch."""
    from transformers import TrainerCallback

    class _EpochOneSnapshot(TrainerCallback):
        def __init__(self) -> None:
            self._saved = False

        def on_epoch_end(
            self,
            args: Any,
            state: Any,
            control: Any,
            model: Any = None,
            **kwargs: Any,
        ) -> Any:
            if (epoch1_dir / "adapter_config.json").is_file() and (
                epoch1_dir / "adapter_model.safetensors"
            ).is_file():
                self._saved = True
                return control
            if not self._saved and model is not None and (state.epoch or 0.0) >= 0.99:
                epoch1_dir.mkdir(parents=True, exist_ok=True)
                model.save_pretrained(str(epoch1_dir))
                self._saved = True
                print(
                    f"Saved immutable epoch-1 adapter snapshot to {epoch1_dir}",
                    flush=True,
                )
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
    from transformers import EarlyStoppingCallback
    from trl import SFTConfig, SFTTrainer
    from unsloth import FastModel
    from unsloth.chat_templates import train_on_responses_only

    torch.cuda.reset_peak_memory_stats()
    model, tokenizer = FastModel.from_pretrained(
        model_name=model_source,
        max_seq_length=max_seq_length,
        dtype=torch.bfloat16,
        load_in_4bit=True,
    )
    target_modules = select_gemma4_2d_lora_targets(model)
    model = FastModel.get_peft_model(
        model,
        finetune_vision_layers=False,
        finetune_language_layers=True,
        r=rank,
        lora_alpha=rank,
        lora_dropout=0.0,
        bias="none",
        target_modules=target_modules,
        use_gradient_checkpointing="unsloth",
        random_state=PHASE3_SEED,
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
    args = SFTConfig(
        output_dir=str(ckpt_dir),
        dataset_text_field="text",
        max_length=max_seq_length,
        packing=False,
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
        seed=PHASE3_SEED,
        report_to="none",
    )
    nan_cb = build_nan_circuit_breaker_callback()
    callbacks = [nan_cb]
    if max_steps <= 0:
        callbacks.append(
            build_epoch_one_snapshot_callback(output_dir / "epoch1_adapter")
        )
        if val_ds is not None:
            callbacks.append(EarlyStoppingCallback(early_stopping_patience=2))

    trainer = SFTTrainer(
        model=model,
        processing_class=tokenizer,
        train_dataset=train_ds,
        eval_dataset=val_ds,
        args=args,
        callbacks=callbacks,
    )
    trainer = train_on_responses_only(
        trainer,
        instruction_part="<|turn>user\n",
        response_part="<|turn>model\n",
    )
    if len(trainer.train_dataset) > 0:
        assert_response_only_mask_valid(trainer.train_dataset[0]["labels"])
    latest_ckpt = find_latest_checkpoint(ckpt_dir) if resume else None
    t0 = time.monotonic()
    train_res = trainer.train(
        resume_from_checkpoint=str(latest_ckpt) if latest_ckpt is not None else None
    )
    wall = time.monotonic() - t0
    peak_vram = float(torch.cuda.max_memory_allocated()) / (1024**3)
    steps_done = max(1, int(trainer.state.global_step or 1))
    raw_train_loss = float(train_res.training_loss)
    train_loss = raw_train_loss if math.isfinite(raw_train_loss) else None
    metrics = {
        "rank": rank,
        "max_seq_length": max_seq_length,
        "target_module_count": len(target_modules),
        "peak_vram_gib": round(peak_vram, 2),
        "sec_per_step": round(wall / steps_done, 2),
        "global_step": steps_done,
        "train_loss": train_loss,
        "halted_for_non_finite_loss": bool(nan_cb.tripped),
    }
    if nan_cb.tripped:
        return metrics
    best_dir = output_dir / "best_adapter"
    best_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(best_dir))
    return metrics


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
        if args.model_source.startswith("/gcs/") and src_path.is_dir()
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
                if m.get("halted_for_non_finite_loss"):
                    report = {
                        "passed": False,
                        "halted_for_non_finite_loss": True,
                        "probes": probes,
                        "target_module_count": EXPECTED_2D_TARGET_COUNT,
                    }
                    (args.output_dir / "canary_report.json").write_text(
                        json.dumps(report, indent=2) + "\n", encoding="utf-8"
                    )
                    return 1
                last_metrics = m
                if m["peak_vram_gib"] <= VRAM_CEILING_GIB:
                    break
            except RuntimeError as exc:
                if "out of memory" not in str(exc).lower():
                    raise
                probes.append(
                    {
                        "rank": r,
                        "max_seq_length": seq,
                        "peak_vram_gib": 40.0,
                        "oom": True,
                    }
                )
            finally:
                _clear_cuda_cache()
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
    return 1 if metrics.get("halted_for_non_finite_loss") else 0


if __name__ == "__main__":
    raise SystemExit(main())
