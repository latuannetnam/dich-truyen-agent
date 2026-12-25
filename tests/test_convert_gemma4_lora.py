from __future__ import annotations

import json
from pathlib import Path
import struct

import pytest

from tools.convert_gemma4_lora import (
    bf16_bytes_to_f16_bytes,
    convert_peft_to_gguf_lora,
    f32_bytes_to_f16_bytes,
    inspect_gemma4_lora_targets,
    main,
    map_peft_key_to_gguf,
    read_safetensors,
    write_safetensors,
)


def _pstr(s: str) -> bytes:
    raw = s.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _write_synthetic_base_gguf(path: Path) -> Path:
    kv = _pstr("general.architecture") + struct.pack("<I", 8) + _pstr("gemma4")
    tensors = [
        ("blk.0.attn_q.weight", (8, 4), 2),
        ("blk.0.attn_v.weight", (8, 4), 2),
        ("blk.0.ffn_gate.weight", (8, 6), 2),
        ("blk.0.ffn_gate_up_exps.weight", (8, 6, 4), 2),
        ("blk.0.ffn_down_exps.weight", (3, 8, 4), 2),
        ("blk.5.attn_q.weight", (8, 4), 2),  # global layer: no attn_v
    ]
    parts = [b"GGUF", struct.pack("<IQQ", 3, len(tensors), 1), kv]
    offset = 0
    for name, dims, ttype in tensors:
        parts.append(_pstr(name))
        parts.append(struct.pack("<I", len(dims)))
        parts.append(b"".join(struct.pack("<Q", d) for d in dims))
        parts.append(struct.pack("<IQ", ttype, offset))
        offset += 64
    path.write_bytes(b"".join(parts))
    return path


def test_inspect_targets_and_key_mapping(tmp_path: Path) -> None:
    base = _write_synthetic_base_gguf(tmp_path / "base.gguf")
    dense = inspect_gemma4_lora_targets(base, include_experts=False)
    assert [t.name for t in dense] == [
        "blk.0.attn_q.weight",
        "blk.0.attn_v.weight",
        "blk.0.ffn_gate.weight",
        "blk.5.attn_q.weight",
    ]
    both = inspect_gemma4_lora_targets(base, include_experts=True)
    assert len(both) == 6

    assert map_peft_key_to_gguf(
        "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_A.default.weight"
    ) == ("blk.0.attn_q.weight", "a")
    assert map_peft_key_to_gguf(
        "model.language_model.layers.5.mlp.down_proj.lora_B.weight"
    ) == ("blk.5.ffn_down.weight", "b")
    assert map_peft_key_to_gguf(
        "base_model.model.model.language_model.layers.0.experts.gate_up_proj.lora_A.weight"
    ) == ("blk.0.ffn_gate_up_exps.weight", "a")
    assert map_peft_key_to_gguf(
        "base_model.model.model.language_model.layers.0.experts.gate_up_proj.lora_A.default.weight"
    ) == ("blk.0.ffn_gate_up_exps.weight", "a")
    assert map_peft_key_to_gguf(
        "base_model.model.model.language_model.layers.0.experts.down_proj.lora_A"
    ) == ("blk.0.ffn_down_exps.weight", "a")
    assert map_peft_key_to_gguf(
        "base_model.model.model.language_model.layers.0.experts.down_proj.lora_B.default"
    ) == ("blk.0.ffn_down_exps.weight", "b")
    with pytest.raises(ValueError, match="non-language module"):
        map_peft_key_to_gguf(
            "model.vision_tower.encoder.layers.0.self_attn.q_proj.lora_A.weight"
        )


def test_dtype_conversions_and_peft_to_gguf_roundtrip(tmp_path: Path) -> None:
    # BF16 1.0 (0x3F80) and F32 -0.5 convert accurately to F16
    assert struct.unpack("<e", bf16_bytes_to_f16_bytes(struct.pack("<H", 0x3F80)))[
        0
    ] == pytest.approx(1.0)
    assert struct.unpack("<e", f32_bytes_to_f16_bytes(struct.pack("<f", -0.5)))[
        0
    ] == pytest.approx(-0.5)

    base = _write_synthetic_base_gguf(tmp_path / "base.gguf")
    peft_dir = tmp_path / "peft"
    peft_dir.mkdir()
    (peft_dir / "adapter_config.json").write_text(
        json.dumps({"r": 2, "lora_alpha": 4.0}), encoding="utf-8"
    )
    # blk.0.attn_q.weight has GGUF shape [ne0=8, ne1=4] -> A: (r=2, in=8), B: (out=4, r=2)
    a_data = struct.pack("<" + "f" * (2 * 8), *([0.25] * 16))
    b_data = struct.pack("<" + "f" * (4 * 2), *([0.5] * 8))
    st_path = peft_dir / "adapter_model.safetensors"
    write_safetensors(
        st_path,
        {
            "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_A.weight": (
                "F32",
                (2, 8),
                a_data,
            ),
            "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_B.weight": (
                "F32",
                (4, 2),
                b_data,
            ),
        },
    )
    loaded = read_safetensors(st_path)
    assert len(loaded) == 2

    out_gguf = tmp_path / "adapter.lora.gguf"
    summary = convert_peft_to_gguf_lora(
        base_gguf_path=base,
        safetensors_path=st_path,
        out_path=out_gguf,
        alpha=4.0,
    )
    assert summary["pairs"] == 1
    assert summary["tensors"] == 2
    assert summary["rank"] == 2
    raw = out_gguf.read_bytes()
    assert raw[:4] == b"GGUF"
    ver, n_tensors, n_kv = struct.unpack("<IQQ", raw[4:24])
    assert ver == 3
    assert n_tensors == 2
    assert n_kv == 5
    # Verify 32-byte alignment
    assert len(raw) % 32 == 0 or summary["data_offset"] % 32 == 0


def test_expert_roundtrip_and_cli_alpha_from_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _write_synthetic_base_gguf(tmp_path / "base.gguf")
    peft_dir = tmp_path / "peft_exp"
    peft_dir.mkdir()
    (peft_dir / "adapter_config.json").write_text(
        json.dumps({"r": 2, "lora_alpha": 8.0}), encoding="utf-8"
    )
    # blk.0.ffn_gate_up_exps.weight has GGUF shape [ne0=8, ne1=6, n_exp=4]
    a_exp = struct.pack("<" + "H" * (4 * 2 * 8), *([0x3C00] * (4 * 2 * 8)))
    b_exp = struct.pack("<" + "H" * (4 * 6 * 2), *([0x3800] * (4 * 6 * 2)))
    write_safetensors(
        peft_dir / "adapter_model.safetensors",
        {
            "base_model.model.model.language_model.layers.0.experts.gate_up_proj.lora_A.default.weight": (
                "BF16",
                (4, 2, 8),
                a_exp,
            ),
            "base_model.model.model.language_model.layers.0.experts.gate_up_proj.lora_B.default.weight": (
                "BF16",
                (4, 6, 2),
                b_exp,
            ),
        },
    )
    out_gguf = tmp_path / "exp.lora.gguf"
    rc = main(
        [
            "--base-gguf",
            str(base),
            "--peft-dir",
            str(peft_dir),
            "--outfile",
            str(out_gguf),
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pairs"] == 1
    assert payload["rank"] == 2
    assert payload["alpha"] == 8.0
    assert payload["data_offset"] % 32 == 0
    assert payload["size_bytes"] % 32 == 0
