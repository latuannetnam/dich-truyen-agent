from __future__ import annotations

import argparse
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path
import re
import struct
import sys
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from dich_truyen_agent.orchestrator.runners.gguf_vocab import (  # noqa: E402
    _read_exact,
    _read_string,
    _read_u32,
    _read_u64,
    _skip_value,
)

_GGUF_MAGIC = b"GGUF"
_GGML_TYPE_F16 = 1
_DEFAULT_ALIGNMENT = 32
_DTYPE_ITEMSIZES: dict[str, int] = {"F16": 2, "BF16": 2, "F32": 4}

_DENSE_TARGET_RE = re.compile(
    r"^blk\.(\d+)\.(attn_q|attn_k|attn_v|attn_output|ffn_gate|ffn_up|ffn_down)\.weight$"
)
_EXPERT_TARGET_RE = re.compile(
    r"^blk\.(\d+)\.(ffn_gate_up_exps|ffn_down_exps)\.weight$"
)

_FORBIDDEN_MODULE_RE = re.compile(
    r"(?:vision_tower|embed_vision|audio_tower)", re.IGNORECASE
)
_PEFT_DENSE_RE = re.compile(
    r"^(?:base_model\.model\.)?(?:model\.)?(?:language_model\.)?layers\.(\d+)\."
    r"(self_attn\.(q|k|v|o)_proj|mlp\.(gate|up|down)_proj)\."
    r"lora_([ABab])(?:\.[^.]+)?\.weight$"
)
_PEFT_EXPERT_RE = re.compile(
    r"^(?:base_model\.model\.)?(?:model\.)?(?:language_model\.)?layers\.(\d+)\."
    r"experts\.(gate_up_proj|down_proj)\.lora_([ABab])(?:\.[^.]+)?(?:\.weight)?$"
)
_ATTN_MAP = {"q": "attn_q", "k": "attn_k", "v": "attn_v", "o": "attn_output"}
_MLP_MAP = {"gate": "ffn_gate", "up": "ffn_up", "down": "ffn_down"}
_EXPERT_MAP = {"gate_up_proj": "ffn_gate_up_exps", "down_proj": "ffn_down_exps"}


@dataclass(frozen=True)
class LoraTargetTensor:
    """GGUF base weight tensor descriptor eligible for LoRA adaptation."""

    name: str
    layer: int
    dims: tuple[int, ...]
    is_expert: bool = False


def inspect_gemma4_lora_targets(
    base_gguf_path: Path | str, *, include_experts: bool = False
) -> list[LoraTargetTensor]:
    """Parse base GGUF header + tensor descriptors and return eligible LoRA targets."""
    path = Path(base_gguf_path)
    targets: list[LoraTargetTensor] = []
    with path.open("rb") as fh:
        magic = _read_exact(fh, 4)
        if magic != _GGUF_MAGIC:
            raise ValueError(f"invalid GGUF magic header in {path}: {magic!r}")
        version = _read_u32(fh)
        if version not in (2, 3):
            raise ValueError(f"unsupported GGUF version {version} in {path}")
        tensor_count = _read_u64(fh)
        kv_count = _read_u64(fh)
        for _ in range(kv_count):
            _read_string(fh)
            vtype = _read_u32(fh)
            _skip_value(fh, vtype)
        for _ in range(tensor_count):
            name = _read_string(fh)
            n_dims = _read_u32(fh)
            dims = tuple(_read_u64(fh) for _ in range(n_dims))
            _ttype = _read_u32(fh)
            _offset = _read_u64(fh)
            m_dense = _DENSE_TARGET_RE.match(name)
            if m_dense is not None and len(dims) == 2:
                targets.append(
                    LoraTargetTensor(
                        name=name,
                        layer=int(m_dense.group(1)),
                        dims=dims,
                        is_expert=False,
                    )
                )
            elif include_experts:
                m_exp = _EXPERT_TARGET_RE.match(name)
                if m_exp is not None and len(dims) == 3:
                    targets.append(
                        LoraTargetTensor(
                            name=name,
                            layer=int(m_exp.group(1)),
                            dims=dims,
                            is_expert=True,
                        )
                    )
    return targets


def map_peft_key_to_gguf(key: str) -> tuple[str, str] | None:
    """Map a PEFT/Unsloth Gemma 4 LoRA key to (gguf_base_tensor_name, 'a'|'b')."""
    if _FORBIDDEN_MODULE_RE.search(key):
        raise ValueError(f"Refusing non-language module LoRA tensor: {key}")
    m_d = _PEFT_DENSE_RE.match(key)
    if m_d is not None:
        layer = int(m_d.group(1))
        ab = m_d.group(5).lower()
        if m_d.group(3):
            return f"blk.{layer}.{_ATTN_MAP[m_d.group(3)]}.weight", ab
        return f"blk.{layer}.{_MLP_MAP[m_d.group(4)]}.weight", ab
    m_e = _PEFT_EXPERT_RE.match(key)
    if m_e is not None:
        layer = int(m_e.group(1))
        ab = m_e.group(3).lower()
        return f"blk.{layer}.{_EXPERT_MAP[m_e.group(2)]}.weight", ab
    return None


@lru_cache(maxsize=1)
def _bf16_to_f16_lut() -> tuple[bytes | None, ...]:
    table: list[bytes | None] = []
    for raw in range(65536):
        if raw & 0x7F80 == 0x7F80:
            table.append(None)
            continue
        val = struct.unpack("<f", struct.pack("<I", raw << 16))[0]
        if val > 65504.0:
            val = 65504.0
        elif val < -65504.0:
            val = -65504.0
        table.append(struct.pack("<e", val))
    return tuple(table)


def bf16_bytes_to_f16_bytes(data: bytes) -> bytes:
    """Convert little-endian BF16 raw bytes to IEEE FP16 raw bytes with ±65504 clamping."""
    lut = _bf16_to_f16_lut()
    chunks: list[bytes] = []
    for (raw,) in struct.iter_unpack("<H", data):
        converted = lut[raw]
        if converted is None:
            raise ValueError("non-finite weight (NaN/Inf) in BF16 tensor")
        chunks.append(converted)
    return b"".join(chunks)


def f32_bytes_to_f16_bytes(data: bytes) -> bytes:
    """Convert little-endian F32 raw bytes to IEEE FP16 raw bytes with ±65504 clamping."""
    out = bytearray((len(data) // 4) * 2)
    pos = 0
    for (val,) in struct.iter_unpack("<f", data):
        if not math.isfinite(val):
            raise ValueError("non-finite weight (NaN/Inf) in F32 tensor")
        if val > 65504.0:
            val = 65504.0
        elif val < -65504.0:
            val = -65504.0
        struct.pack_into("<e", out, pos, val)
        pos += 2
    return bytes(out)


def _to_f16_bytes(dtype: str, data: bytes) -> bytes:
    if dtype == "F16":
        for (val,) in struct.iter_unpack("<e", data):
            if not math.isfinite(val):
                raise ValueError("non-finite weight (NaN/Inf) in F16 tensor")
        return data
    if dtype == "BF16":
        return bf16_bytes_to_f16_bytes(data)
    if dtype == "F32":
        return f32_bytes_to_f16_bytes(data)
    raise ValueError(f"Unsupported safetensors dtype for LoRA export: {dtype}")


def _validate_payload_size(
    tensor_name: str, dtype: str, shape: tuple[int, ...], data: bytes
) -> None:
    itemsize = _DTYPE_ITEMSIZES.get(dtype)
    if itemsize is None:
        raise ValueError(f"Unsupported safetensors dtype for LoRA export: {dtype}")
    expected = math.prod(shape) * itemsize
    if len(data) != expected:
        raise ValueError(
            f"Payload length mismatch for {tensor_name}: expected {expected} bytes, got {len(data)}"
        )


def write_safetensors(
    path: Path | str, tensors: dict[str, tuple[str, tuple[int, ...], bytes]]
) -> Path:
    """Write a minimal valid .safetensors file from {name: (dtype, shape, raw_bytes)}."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    header: dict[str, Any] = {}
    chunks: list[bytes] = []
    offset = 0
    for name, (dtype, shape, raw) in tensors.items():
        header[name] = {
            "dtype": dtype,
            "shape": list(shape),
            "data_offsets": [offset, offset + len(raw)],
        }
        chunks.append(raw)
        offset += len(raw)
    hdr_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    pad = (8 - (len(hdr_bytes) % 8)) % 8
    hdr_bytes += b" " * pad
    with out.open("wb") as fh:
        fh.write(struct.pack("<Q", len(hdr_bytes)))
        fh.write(hdr_bytes)
        for chunk in chunks:
            fh.write(chunk)
    return out


def read_safetensors(
    path: Path | str,
) -> dict[str, tuple[str, tuple[int, ...], bytes]]:
    """Read tensors from a .safetensors file into {name: (dtype, shape, raw_bytes)}."""
    src = Path(path)
    with src.open("rb") as fh:
        hdr_len = _read_u64(fh)
        header = json.loads(_read_exact(fh, hdr_len).decode("utf-8"))
        data_base = 8 + hdr_len
        out: dict[str, tuple[str, tuple[int, ...], bytes]] = {}
        for name, meta in header.items():
            if name == "__metadata__":
                continue
            start, end = meta["data_offsets"]
            if (
                isinstance(start, bool)
                or isinstance(end, bool)
                or not isinstance(start, int)
                or not isinstance(end, int)
                or not (0 <= start <= end)
            ):
                raise ValueError(
                    f"invalid safetensors data_offsets for {name}: {[start, end]!r}"
                )
            fh.seek(data_base + start)
            out[name] = (
                str(meta["dtype"]),
                tuple(int(d) for d in meta["shape"]),
                _read_exact(fh, end - start),
            )
    return out


def _pack_gguf_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def _pack_kv_str(k: str, v: str) -> bytes:
    return _pack_gguf_str(k) + struct.pack("<I", 8) + _pack_gguf_str(v)


def _pack_kv_f32(k: str, v: float) -> bytes:
    return _pack_gguf_str(k) + struct.pack("<If", 6, float(v))


def _pack_kv_u32(k: str, v: int) -> bytes:
    return _pack_gguf_str(k) + struct.pack("<II", 4, int(v))


def convert_peft_to_gguf_lora(
    *,
    base_gguf_path: Path | str,
    safetensors_path: Path | str,
    out_path: Path | str,
    alpha: float | None = None,
    architecture: str = "gemma4",
    alignment: int = _DEFAULT_ALIGNMENT,
) -> dict[str, Any]:
    """Convert a PEFT/Unsloth Gemma 4 .safetensors LoRA adapter into a 32-byte-aligned F16 GGUF v3 adapter."""
    st_file = Path(safetensors_path)
    if alpha is None:
        cfg_file = st_file.parent / "adapter_config.json"
        if cfg_file.is_file():
            cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
            alpha = float(cfg.get("lora_alpha", 16.0))
        else:
            alpha = 16.0

    base_targets = {
        t.name: t
        for t in inspect_gemma4_lora_targets(base_gguf_path, include_experts=True)
    }
    raw_tensors = read_safetensors(st_file)
    grouped: dict[str, dict[str, tuple[str, tuple[int, ...], bytes]]] = {}
    for key, val in raw_tensors.items():
        mapped = map_peft_key_to_gguf(key)
        if mapped is None:
            continue
        base_name, ab = mapped
        bucket = grouped.setdefault(base_name, {})
        if ab in bucket:
            raise ValueError(
                f"Duplicate LoRA tensor mapped to {base_name} ({ab}): {key}"
            )
        bucket[ab] = val

    if not grouped:
        raise ValueError(f"No Gemma 4 LoRA tensor pairs found in {st_file}")

    gguf_tensors: list[tuple[str, tuple[int, ...], bytes]] = []
    detected_rank: int | None = None
    for base_name in sorted(grouped):
        pair = grouped[base_name]
        if "a" not in pair or "b" not in pair:
            raise ValueError(
                f"Incomplete LoRA pair for {base_name}: found {sorted(pair)}"
            )
        target = base_targets.get(base_name)
        if target is None:
            raise ValueError(f"LoRA target {base_name} not present in base GGUF")
        dtype_a, shape_a, bytes_a = pair["a"]
        dtype_b, shape_b, bytes_b = pair["b"]
        if len(target.dims) == 2:
            ne0, ne1 = target.dims
            if len(shape_a) != 2 or len(shape_b) != 2:
                raise ValueError(
                    f"Shape mismatch for {base_name}: expected 2D tensors, got A={shape_a}, B={shape_b}"
                )
            rank = shape_a[0]
            if rank <= 0 or shape_a != (rank, ne0) or shape_b != (ne1, rank):
                raise ValueError(
                    f"Shape mismatch for {base_name}: base={target.dims}, A={shape_a}, B={shape_b}"
                )
            gguf_dims_a = (ne0, rank)
            gguf_dims_b = (rank, ne1)
        else:
            ne0, ne1, n_exp = target.dims
            if len(shape_a) != 3 or len(shape_b) != 3:
                raise ValueError(
                    f"3D expert shape mismatch for {base_name}: expected 3D tensors, got A={shape_a}, B={shape_b}"
                )
            rank = shape_a[1]
            # 3D expert PEFT layout: (n_exp, r, ne0) / (n_exp, ne1, r)
            if (
                rank <= 0
                or shape_a != (n_exp, rank, ne0)
                or shape_b
                != (
                    n_exp,
                    ne1,
                    rank,
                )
            ):
                raise ValueError(
                    f"3D expert shape mismatch for {base_name}: base={target.dims}, A={shape_a}, B={shape_b}"
                )
            gguf_dims_a = (ne0, rank, n_exp)
            gguf_dims_b = (rank, ne1, n_exp)
        _validate_payload_size(f"{base_name}.lora_a", dtype_a, shape_a, bytes_a)
        _validate_payload_size(f"{base_name}.lora_b", dtype_b, shape_b, bytes_b)
        if detected_rank is None:
            detected_rank = rank
        gguf_tensors.append(
            (f"{base_name}.lora_a", gguf_dims_a, _to_f16_bytes(dtype_a, bytes_a))
        )
        gguf_tensors.append(
            (f"{base_name}.lora_b", gguf_dims_b, _to_f16_bytes(dtype_b, bytes_b))
        )

    kvs = [
        _pack_kv_str("general.architecture", architecture),
        _pack_kv_str("general.type", "adapter"),
        _pack_kv_str("adapter.type", "lora"),
        _pack_kv_f32("adapter.lora.alpha", float(alpha)),
        _pack_kv_u32("general.alignment", alignment),
    ]
    header_parts = [
        _GGUF_MAGIC,
        struct.pack("<IQQ", 3, len(gguf_tensors), len(kvs)),
        *kvs,
    ]
    offset = 0
    tensor_infos: list[bytes] = []
    padded_payloads: list[bytes] = []
    for name, dims, data in gguf_tensors:
        tensor_infos.append(
            _pack_gguf_str(name)
            + struct.pack("<I", len(dims))
            + b"".join(struct.pack("<Q", d) for d in dims)
            + struct.pack("<IQ", _GGML_TYPE_F16, offset)
        )
        pad = (alignment - (len(data) % alignment)) % alignment
        padded_payloads.append(data + (b"\x00" * pad))
        offset += len(data) + pad

    prefix = b"".join(header_parts) + b"".join(tensor_infos)
    hdr_pad = (alignment - (len(prefix) % alignment)) % alignment
    data_offset = len(prefix) + hdr_pad

    dst = Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("wb") as fh:
        fh.write(prefix)
        if hdr_pad:
            fh.write(b"\x00" * hdr_pad)
        for payload in padded_payloads:
            fh.write(payload)

    return {
        "pairs": len(grouped),
        "tensors": len(gguf_tensors),
        "rank": detected_rank,
        "alpha": float(alpha),
        "data_offset": data_offset,
        "size_bytes": dst.stat().st_size,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert PEFT/Unsloth Gemma 4 .safetensors LoRA to F16 GGUF v3 adapter."
    )
    parser.add_argument("--base-gguf", type=Path, required=True)
    parser.add_argument("--peft-dir", type=Path, default=None)
    parser.add_argument("--safetensors", type=Path, default=None)
    parser.add_argument("--outfile", type=Path, required=True)
    parser.add_argument("--alpha", type=float, default=None)
    args = parser.parse_args(argv)

    st_path = args.safetensors
    if st_path is None:
        if args.peft_dir is None:
            raise SystemExit("Provide either --peft-dir or --safetensors")
        st_path = args.peft_dir / "adapter_model.safetensors"
    summary = convert_peft_to_gguf_lora(
        base_gguf_path=args.base_gguf,
        safetensors_path=st_path,
        out_path=args.outfile,
        alpha=args.alpha,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
