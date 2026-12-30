from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import struct
from typing import Any, BinaryIO

from dich_truyen_agent.text_norm import EAST_ASIAN_SCRIPT_RE

_GGUF_MAGIC = b"GGUF"
_SUPPORTED_VERSIONS = (2, 3)
_TOKENS_KEY = "tokenizer.ggml.tokens"
_TOKENIZER_MODEL_KEY = "tokenizer.ggml.model"


def _build_gpt2_unicode_to_byte() -> dict[str, int]:
    bs = (
        list(range(ord("!"), ord("~") + 1))
        + list(range(ord("¡"), ord("¬") + 1))
        + list(range(ord("®"), ord("ÿ") + 1))
    )
    cs = list(bs)
    extra = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + extra)
            extra += 1
    return {chr(c): b for b, c in zip(bs, cs)}


_GPT2_UNICODE_TO_BYTE: dict[str, int] = _build_gpt2_unicode_to_byte()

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

_SCALAR_UNPACK_FMTS: dict[int, str] = {
    _GGUF_TYPE_UINT8: "<B",
    _GGUF_TYPE_INT8: "<b",
    _GGUF_TYPE_UINT16: "<H",
    _GGUF_TYPE_INT16: "<h",
    _GGUF_TYPE_UINT32: "<I",
    _GGUF_TYPE_INT32: "<i",
    _GGUF_TYPE_FLOAT32: "<f",
    _GGUF_TYPE_BOOL: "<?",
    _GGUF_TYPE_UINT64: "<Q",
    _GGUF_TYPE_INT64: "<q",
    _GGUF_TYPE_FLOAT64: "<d",
}

_SPLIT_SHARD_RE = re.compile(
    r"^(?P<prefix>.+)-(?P<idx>\d{5})-of-(?P<total>\d{5})(?P<ext>\.gguf)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class GgufModelCapabilities:
    architecture: str = ""
    has_ple_engram: bool = False
    builtin_mtp_layers: int = 0
    split_count: int = 1


_CJK_VOCAB_RE = EAST_ASIAN_SCRIPT_RE
_RAW_BYTE_TOKEN_RE = re.compile(r"^<0x[0-9A-Fa-f]{2}>$")

_CJK_BIAS_CACHE: dict[
    tuple[str, int, int, float], tuple[tuple[int, ...], dict[str, float]]
] = {}
_GGUF_CAPS_CACHE: dict[tuple[str, int, int], GgufModelCapabilities] = {}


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
    tokenizer_model = ""
    raw_tokens: list[str] | None = None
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
            if key == _TOKENIZER_MODEL_KEY and value_type == _GGUF_TYPE_STRING:
                tokenizer_model = _read_string(fh)
                continue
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
                raw_tokens = [_read_string(fh) for _ in range(count)]
                continue
            _skip_value(fh, value_type)

    if raw_tokens is None:
        raise ValueError(f"GGUF metadata key {_TOKENS_KEY!r} not found in {path}")

    is_gpt2 = tokenizer_model.strip().lower() == "gpt2"
    ids: list[int] = []
    for idx, token in enumerate(raw_tokens):
        if _RAW_BYTE_TOKEN_RE.match(token):
            continue
        if is_gpt2 and token and all(ch in _GPT2_UNICODE_TO_BYTE for ch in token):
            raw_bytes = bytes(_GPT2_UNICODE_TO_BYTE[ch] for ch in token)
            if len(raw_bytes) <= 1:
                continue
            candidate = raw_bytes.decode("utf-8", errors="ignore")
        else:
            candidate = token
        if candidate and _CJK_VOCAB_RE.search(candidate):
            ids.append(idx)
    return tuple(ids)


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


def inspect_gguf_capabilities(gguf_path: Path | str) -> GgufModelCapabilities:
    """Read GGUF v2/v3 metadata header without loading large arrays to inspect model capabilities."""
    resolved = Path(gguf_path).resolve()
    st = resolved.stat()
    cache_key = (str(resolved), st.st_size, st.st_mtime_ns)
    cached = _GGUF_CAPS_CACHE.get(cache_key)
    if cached is not None:
        return cached

    scalars: dict[str, Any] = {}
    with resolved.open("rb") as fh:
        magic = _read_exact(fh, 4)
        if magic != _GGUF_MAGIC:
            raise ValueError(f"invalid GGUF magic header in {resolved}: {magic!r}")
        version = _read_u32(fh)
        if version not in _SUPPORTED_VERSIONS:
            raise ValueError(f"unsupported GGUF version {version} in {resolved}")
        _tensor_count = _read_u64(fh)
        kv_count = _read_u64(fh)

        for _ in range(kv_count):
            key = _read_string(fh)
            value_type = _read_u32(fh)
            fmt = _SCALAR_UNPACK_FMTS.get(value_type)
            if fmt is not None:
                size = _FIXED_SCALAR_SIZES[value_type]
                scalars[key] = struct.unpack(fmt, _read_exact(fh, size))[0]
            elif value_type == _GGUF_TYPE_STRING and key == "general.architecture":
                scalars[key] = _read_string(fh)
            else:
                _skip_value(fh, value_type)

    arch = str(scalars.get("general.architecture") or "").strip()
    has_ple_engram = bool(
        arch
        and (
            int(scalars.get(f"{arch}.embedding_length_per_layer_input") or 0) > 0
            or int(scalars.get(f"{arch}.ple.ngram_size") or 0) > 0
        )
    )
    builtin_mtp_layers = (
        max(0, int(scalars.get(f"{arch}.nextn_predict_layers") or 0)) if arch else 0
    )
    split_count = max(1, int(scalars.get("split.count") or 1))
    caps = GgufModelCapabilities(
        architecture=arch,
        has_ple_engram=has_ple_engram,
        builtin_mtp_layers=builtin_mtp_layers,
        split_count=split_count,
    )
    _GGUF_CAPS_CACHE[cache_key] = caps
    return caps


def expected_gguf_shard_paths(
    gguf_path: Path | str, split_count: int
) -> tuple[Path, ...]:
    """Return expected shard paths for a split GGUF file, or a single-element tuple otherwise."""
    path = Path(gguf_path)
    if split_count <= 1:
        return (path,)
    match = _SPLIT_SHARD_RE.match(path.name)
    if match is None:
        return (path,)
    prefix = match.group("prefix")
    ext = match.group("ext")
    total = max(int(split_count), int(match.group("total")))
    return tuple(
        path.parent / f"{prefix}-{idx:05d}-of-{total:05d}{ext}"
        for idx in range(1, total + 1)
    )


def clear_cjk_logit_bias_cache() -> None:
    """Clear the in-process CJK logit bias and GGUF capability memoization caches."""
    _CJK_BIAS_CACHE.clear()
    _GGUF_CAPS_CACHE.clear()
