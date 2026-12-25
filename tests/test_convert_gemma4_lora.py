from __future__ import annotations

import json
import math
from pathlib import Path
import struct

import pytest

from dich_truyen_agent.orchestrator.runners.gguf_vocab import (
    _read_exact,
    _read_string,
    _read_u32,
    _read_u64,
)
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


def _parse_gguf_lora(
    path: Path,
) -> tuple[
    dict[str, object], dict[str, tuple[tuple[int, ...], int, int, list[float]]], int
]:
    """Parse a GGUF v3 LoRA adapter file back into (kvs, tensors, data_offset)."""
    with path.open("rb") as fh:
        assert _read_exact(fh, 4) == b"GGUF"
        version = _read_u32(fh)
        assert version == 3
        n_tensors = _read_u64(fh)
        n_kv = _read_u64(fh)
        kvs: dict[str, object] = {}
        for _ in range(n_kv):
            key = _read_string(fh)
            vtype = _read_u32(fh)
            if vtype == 8:  # string
                kvs[key] = _read_string(fh)
            elif vtype == 6:  # float32
                kvs[key] = struct.unpack("<f", _read_exact(fh, 4))[0]
            elif vtype == 4:  # uint32
                kvs[key] = _read_u32(fh)
            else:
                raise AssertionError(f"unexpected KV type {vtype} for {key}")
        infos: list[tuple[str, tuple[int, ...], int, int]] = []
        for _ in range(n_tensors):
            name = _read_string(fh)
            n_dims = _read_u32(fh)
            dims = tuple(_read_u64(fh) for _ in range(n_dims))
            ttype = _read_u32(fh)
            rel_offset = _read_u64(fh)
            infos.append((name, dims, ttype, rel_offset))
        alignment = int(kvs.get("general.alignment", 32))
        pos = fh.tell()
        data_offset = pos + ((alignment - (pos % alignment)) % alignment)
        tensors: dict[str, tuple[tuple[int, ...], int, int, list[float]]] = {}
        for name, dims, ttype, rel_offset in infos:
            fh.seek(data_offset + rel_offset)
            n_elems = math.prod(dims)
            vals = list(
                struct.unpack("<" + "e" * n_elems, _read_exact(fh, n_elems * 2))
            )
            tensors[name] = (dims, ttype, rel_offset, vals)
    return kvs, tensors, data_offset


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
    assert len(raw) % 32 == 0 and summary["data_offset"] % 32 == 0

    kvs, parsed_tensors, parsed_data_offset = _parse_gguf_lora(out_gguf)
    assert parsed_data_offset == summary["data_offset"]
    assert kvs == {
        "general.architecture": "gemma4",
        "general.type": "adapter",
        "adapter.type": "lora",
        "adapter.lora.alpha": pytest.approx(4.0),
        "general.alignment": 32,
    }
    assert set(parsed_tensors) == {
        "blk.0.attn_q.weight.lora_a",
        "blk.0.attn_q.weight.lora_b",
    }
    dims_a, ttype_a, off_a, vals_a = parsed_tensors["blk.0.attn_q.weight.lora_a"]
    dims_b, ttype_b, off_b, vals_b = parsed_tensors["blk.0.attn_q.weight.lora_b"]
    assert dims_a == (8, 2)
    assert dims_b == (2, 4)
    assert ttype_a == 1  # GGML_TYPE_F16
    assert ttype_b == 1  # GGML_TYPE_F16
    assert off_a % 32 == 0 and off_b % 32 == 0
    assert vals_a == pytest.approx([0.25] * 16)
    assert vals_b == pytest.approx([0.5] * 8)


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
    # BF16 1.0 = 0x3F80, BF16 0.5 = 0x3F00
    a_exp = struct.pack("<" + "H" * (4 * 2 * 8), *([0x3F80] * (4 * 2 * 8)))
    b_exp = struct.pack("<" + "H" * (4 * 6 * 2), *([0x3F00] * (4 * 6 * 2)))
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

    kvs, parsed_tensors, _ = _parse_gguf_lora(out_gguf)
    assert kvs["adapter.lora.alpha"] == pytest.approx(8.0)
    dims_a, ttype_a, off_a, vals_a = parsed_tensors[
        "blk.0.ffn_gate_up_exps.weight.lora_a"
    ]
    dims_b, ttype_b, off_b, vals_b = parsed_tensors[
        "blk.0.ffn_gate_up_exps.weight.lora_b"
    ]
    assert dims_a == (8, 2, 4)
    assert dims_b == (2, 6, 4)
    assert ttype_a == 1 and ttype_b == 1
    assert off_a % 32 == 0 and off_b % 32 == 0
    assert vals_a == pytest.approx([1.0] * (4 * 2 * 8))
    assert vals_b == pytest.approx([0.5] * (4 * 6 * 2))


def test_finite_overflow_clamping_and_non_finite_rejection(tmp_path: Path) -> None:
    # Finite overflow clamps to ±65504.0
    f32_clamped = f32_bytes_to_f16_bytes(struct.pack("<ff", 100000.0, -100000.0))
    assert struct.unpack("<ee", f32_clamped) == pytest.approx((65504.0, -65504.0))
    # BF16 100000.0 ≈ 0x47C3, -100000.0 ≈ 0xC7C3
    bf16_clamped = bf16_bytes_to_f16_bytes(struct.pack("<HH", 0x47C3, 0xC7C3))
    assert struct.unpack("<ee", bf16_clamped) == pytest.approx((65504.0, -65504.0))

    # Non-finite values raise ValueError across F32, BF16, and F16
    for val in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="non-finite"):
            f32_bytes_to_f16_bytes(struct.pack("<f", val))
    for bf16_bits in (0x7FC0, 0x7F80, 0xFF80):  # NaN, +Inf, -Inf
        with pytest.raises(ValueError, match="non-finite"):
            bf16_bytes_to_f16_bytes(struct.pack("<H", bf16_bits))

    base = _write_synthetic_base_gguf(tmp_path / "base.gguf")
    st_f16_inf = tmp_path / "f16_inf.safetensors"
    write_safetensors(
        st_f16_inf,
        {
            "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_A.weight": (
                "F16",
                (2, 8),
                struct.pack("<" + "e" * 16, *([float("inf")] + [1.0] * 15)),
            ),
            "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_B.weight": (
                "F16",
                (4, 2),
                struct.pack("<" + "e" * 8, *([0.5] * 8)),
            ),
        },
    )
    with pytest.raises(ValueError, match="non-finite"):
        convert_peft_to_gguf_lora(
            base_gguf_path=base,
            safetensors_path=st_f16_inf,
            out_path=tmp_path / "bad.gguf",
        )


def test_validation_duplicate_keys_truncated_offsets_and_shape_rank(
    tmp_path: Path,
) -> None:
    base = _write_synthetic_base_gguf(tmp_path / "base.gguf")

    # 1. Duplicate keys mapping to the same (base_name, ab)
    dup_st = tmp_path / "dup.safetensors"
    a_data = struct.pack("<" + "f" * 16, *([0.25] * 16))
    b_data = struct.pack("<" + "f" * 8, *([0.5] * 8))
    write_safetensors(
        dup_st,
        {
            "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_A.weight": (
                "F32",
                (2, 8),
                a_data,
            ),
            "model.language_model.layers.0.self_attn.q_proj.lora_A.default.weight": (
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
    with pytest.raises(ValueError, match="Duplicate LoRA tensor"):
        convert_peft_to_gguf_lora(
            base_gguf_path=base,
            safetensors_path=dup_st,
            out_path=tmp_path / "dup.gguf",
        )

    # 2. Truncated payload (declared shape (2, 8) F32 = 64 bytes, only 16 bytes provided)
    trunc_st = tmp_path / "trunc.safetensors"
    write_safetensors(
        trunc_st,
        {
            "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_A.weight": (
                "F32",
                (2, 8),
                struct.pack("<4f", 1.0, 2.0, 3.0, 4.0),
            ),
            "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_B.weight": (
                "F32",
                (4, 2),
                b_data,
            ),
        },
    )
    with pytest.raises(ValueError, match="Payload length mismatch"):
        convert_peft_to_gguf_lora(
            base_gguf_path=base,
            safetensors_path=trunc_st,
            out_path=tmp_path / "trunc.gguf",
        )

    # 3. Negative / inverted safetensors offsets
    for bad_offsets in ([-4, 4], [8, 4]):
        neg_st = tmp_path / f"bad_off_{bad_offsets[0]}.safetensors"
        hdr = json.dumps(
            {
                "t": {
                    "dtype": "F32",
                    "shape": [1],
                    "data_offsets": bad_offsets,
                }
            },
            separators=(",", ":"),
        ).encode("utf-8")
        neg_st.write_bytes(struct.pack("<Q", len(hdr)) + hdr + b"\x00" * 16)
        with pytest.raises(ValueError, match="data_offsets"):
            read_safetensors(neg_st)

    # 4. Rank == 0 and ndim/shape mismatch
    for label, shape_a, bytes_a, shape_b, bytes_b in [
        ("zero_rank", (0, 8), b"", (4, 0), b""),
        ("bad_ndim", (16,), a_data, (4, 2), b_data),
        ("bad_in_dim", (2, 4), struct.pack("<8f", *([0.1] * 8)), (4, 2), b_data),
    ]:
        bad_shape_st = tmp_path / f"{label}.safetensors"
        write_safetensors(
            bad_shape_st,
            {
                "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_A.weight": (
                    "F32",
                    shape_a,
                    bytes_a,
                ),
                "base_model.model.model.language_model.layers.0.self_attn.q_proj.lora_B.weight": (
                    "F32",
                    shape_b,
                    bytes_b,
                ),
            },
        )
        with pytest.raises(ValueError, match="Shape mismatch"):
            convert_peft_to_gguf_lora(
                base_gguf_path=base,
                safetensors_path=bad_shape_st,
                out_path=tmp_path / f"{label}.gguf",
            )
