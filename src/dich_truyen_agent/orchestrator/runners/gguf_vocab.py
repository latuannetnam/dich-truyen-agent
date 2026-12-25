from __future__ import annotations

import os
from pathlib import Path
import re
import struct
from typing import BinaryIO

_GGUF_MAGIC = b"GGUF"
_SUPPORTED_VERSIONS = (2, 3)
_TOKENS_KEY = "tokenizer.ggml.tokens"

_GGUF_TYPE_UINT8 = 0
_GGUF_TYPE_INT8 = 1
_GGUF_TYPE_UINT16 = 2
_GGUF_TYPE_INT16 = 3
_GGUF_TYPE_UINT32 = 4
_GGUF_TYPE_INT32 = 5
_GGUF_TYPE_FLOAT32 = 6
_GGUF_TYPE_BOOL = 7
_GGUF_TYPE_STRING = 8
_GGUF_TYPE_ARRAY = 9
_GGUF_TYPE_UINT64 = 10
_GGUF_TYPE_INT64 = 11
_GGUF_TYPE_FLOAT64 = 12

_FIXED_SCALAR_SIZES: dict[int, int] = {
    _GGUF_TYPE_UINT8: 1,
    _GGUF_TYPE_INT8: 1,
    _GGUF_TYPE_UINT16: 2,
    _GGUF_TYPE_INT16: 2,
    _GGUF_TYPE_UINT32: 4,
    _GGUF_TYPE_INT32: 4,
    _GGUF_TYPE_FLOAT32: 4,
    _GGUF_TYPE_BOOL: 1,
    _GGUF_TYPE_UINT64: 8,
    _GGUF_TYPE_INT64: 8,
    _GGUF_TYPE_FLOAT64: 8,
}

EAST_ASIAN_SCRIPT_RE = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"  # CJK Unified + Ext A + Compat
    r"\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7af\ud7b0-\ud7ff"  # Hangul
    r"\u3040-\u309f\u30a0-\u30ff\u31f0-\u31ff]"  # Hiragana + Katakana
)
_CJK_VOCAB_RE = EAST_ASIAN_SCRIPT_RE
_RAW_BYTE_TOKEN_RE = re.compile(r"^<0x[0-9A-Fa-f]{2}>$")

_CJK_BIAS_CACHE: dict[
    tuple[str, int, int, float], tuple[tuple[int, ...], dict[str, float]]
] = {}


def _read_exact(fh: BinaryIO, size: int) -> bytes:
    data = fh.read(size)
    if len(data) != size:
        raise ValueError(
            f"truncated GGUF metadata: expected {size} bytes, got {len(data)}"
        )
    return data


def _read_u32(fh: BinaryIO) -> int:
    return struct.unpack("<I", _read_exact(fh, 4))[0]


def _read_u64(fh: BinaryIO) -> int:
    return struct.unpack("<Q", _read_exact(fh, 8))[0]


def _read_string(fh: BinaryIO) -> str:
    length = _read_u64(fh)
    return _read_exact(fh, length).decode("utf-8", errors="replace")


def _skip_string(fh: BinaryIO) -> None:
    length = _read_u64(fh)
    fh.seek(length, os.SEEK_CUR)


def _skip_value(fh: BinaryIO, value_type: int) -> None:
    fixed = _FIXED_SCALAR_SIZES.get(value_type)
    if fixed is not None:
        fh.seek(fixed, os.SEEK_CUR)
        return
    if value_type == _GGUF_TYPE_STRING:
        _skip_string(fh)
        return
    if value_type == _GGUF_TYPE_ARRAY:
        elem_type = _read_u32(fh)
        count = _read_u64(fh)
        elem_fixed = _FIXED_SCALAR_SIZES.get(elem_type)
        if elem_fixed is not None:
            fh.seek(elem_fixed * count, os.SEEK_CUR)
            return
        for _ in range(count):
            _skip_value(fh, elem_type)
        return
    raise ValueError(f"unsupported GGUF metadata value type: {value_type}")


def extract_cjk_token_ids(gguf_path: Path | str) -> tuple[int, ...]:
    """Read only the GGUF v2/v3 metadata header and return token IDs containing CJK ideographs."""
    path = Path(gguf_path)
    with path.open("rb") as fh:
        magic = _read_exact(fh, 4)
        if magic != _GGUF_MAGIC:
            raise ValueError(f"invalid GGUF magic header in {path}: {magic!r}")
        version = _read_u32(fh)
        if version not in _SUPPORTED_VERSIONS:
            raise ValueError(f"unsupported GGUF version {version} in {path}")
        _tensor_count = _read_u64(fh)
        kv_count = _read_u64(fh)

        for _ in range(kv_count):
            key = _read_string(fh)
            value_type = _read_u32(fh)
            if key == _TOKENS_KEY:
                if value_type != _GGUF_TYPE_ARRAY:
                    raise ValueError(
                        f"expected {_TOKENS_KEY} to be GGUF array, got type {value_type}"
                    )
                elem_type = _read_u32(fh)
                if elem_type != _GGUF_TYPE_STRING:
                    raise ValueError(
                        f"expected {_TOKENS_KEY} elements to be strings, got type {elem_type}"
                    )
                count = _read_u64(fh)
                ids: list[int] = []
                for idx in range(count):
                    token = _read_string(fh)
                    if _RAW_BYTE_TOKEN_RE.match(token):
                        continue
                    if _CJK_VOCAB_RE.search(token):
                        ids.append(idx)
                return tuple(ids)
            _skip_value(fh, value_type)

    raise ValueError(f"GGUF metadata key {_TOKENS_KEY!r} not found in {path}")


def load_cjk_logit_bias(
    gguf_path: Path | str, *, bias: float = -100.0
) -> tuple[tuple[int, ...], dict[str, float]]:
    """Return memoized (cjk_token_ids, logit_bias_map) keyed by resolved path, size, mtime, and bias."""
    resolved = Path(gguf_path).resolve()
    st = resolved.stat()
    key = (str(resolved), st.st_size, st.st_mtime_ns, float(bias))
    cached = _CJK_BIAS_CACHE.get(key)
    if cached is not None:
        return cached
    ids = extract_cjk_token_ids(resolved)
    bias_map = {str(tok_id): float(bias) for tok_id in ids}
    entry = (ids, bias_map)
    _CJK_BIAS_CACHE[key] = entry
    return entry


def clear_cjk_logit_bias_cache() -> None:
    """Clear the in-process CJK logit bias memoization cache."""
    _CJK_BIAS_CACHE.clear()
