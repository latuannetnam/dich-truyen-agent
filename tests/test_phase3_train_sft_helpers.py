from __future__ import annotations

from pathlib import Path
import sys
import types

import pytest

from tools.phase3_sft.train_sft import (
    _clear_cuda_cache,
    assert_response_only_mask_valid,
    build_epoch_one_snapshot_callback,
    build_nan_circuit_breaker_callback,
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
            types.SimpleNamespace(
                named_modules=lambda: [
                    ("model.language_model.layers.0.self_attn.q_proj", object())
                ]
            )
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
    assert should_halt_for_loss({"eval_loss": float("nan")}) is True
    assert should_halt_for_loss({"grad_norm": float("inf")}) is True
    assert compute_dynamic_full_timeout_s(18.0, 230) == 6624
    assert compute_dynamic_full_timeout_s(30.0, 230) == 9000


def test_nan_circuit_breaker_callback_sets_tripped_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_transformers = types.SimpleNamespace(TrainerCallback=object)
    monkeypatch.setitem(sys.modules, "transformers", fake_transformers)

    cb = build_nan_circuit_breaker_callback()
    control = types.SimpleNamespace(should_training_stop=False)
    assert cb.tripped is False

    cb.on_log(None, None, control, logs={"loss": 1.2, "eval_loss": 1.1})
    assert cb.tripped is False
    assert control.should_training_stop is False

    cb.on_log(None, None, control, logs={"eval_loss": float("nan")})
    assert cb.tripped is True
    assert control.should_training_stop is True


def test_epoch_one_snapshot_callback_does_not_overwrite_existing_adapter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_transformers = types.SimpleNamespace(TrainerCallback=object)
    monkeypatch.setitem(sys.modules, "transformers", fake_transformers)

    save_calls: list[str] = []

    def _fake_save_pretrained(path_str: str) -> None:
        save_calls.append(path_str)
        Path(path_str, "adapter_config.json").write_text("{}", encoding="utf-8")
        Path(path_str, "adapter_model.safetensors").write_bytes(b"weights")

    fake_model = types.SimpleNamespace(save_pretrained=_fake_save_pretrained)
    control = types.SimpleNamespace(should_training_stop=False)
    epoch1_dir = tmp_path / "epoch1_adapter"

    # Partial snapshot (adapter_config.json only, missing safetensors) must re-save.
    epoch1_dir.mkdir(parents=True, exist_ok=True)
    (epoch1_dir / "adapter_config.json").write_text("{}", encoding="utf-8")
    cb0 = build_epoch_one_snapshot_callback(epoch1_dir)
    cb0.on_epoch_end(None, types.SimpleNamespace(epoch=1.0), control, model=fake_model)
    assert save_calls == [str(epoch1_dir)]
    assert (epoch1_dir / "adapter_config.json").is_file()
    assert (epoch1_dir / "adapter_model.safetensors").is_file()

    # Fresh callback instance (simulating resume past epoch 1.0) must not overwrite once complete.
    cb2 = build_epoch_one_snapshot_callback(epoch1_dir)
    cb2.on_epoch_end(None, types.SimpleNamespace(epoch=1.5), control, model=fake_model)
    assert save_calls == [str(epoch1_dir)]
    assert cb2._saved is True


def test_assert_response_only_mask_valid() -> None:
    assert_response_only_mask_valid([-100, -100, 12, 15])
    with pytest.raises(ValueError, match="mask"):
        assert_response_only_mask_valid([-100, -100, -100])
    with pytest.raises(ValueError, match="mask"):
        assert_response_only_mask_valid([1, 2, 3])
    with pytest.raises(ValueError, match="mask"):
        assert_response_only_mask_valid([])


def test_clear_cuda_cache_handles_mocked_torch_and_absent_torch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cleared: list[bool] = []
    fake_torch = types.SimpleNamespace(
        cuda=types.SimpleNamespace(
            is_available=lambda: True,
            empty_cache=lambda: cleared.append(True),
        )
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    _clear_cuda_cache()
    assert cleared == [True]

    monkeypatch.setitem(sys.modules, "torch", None)
    _clear_cuda_cache()
