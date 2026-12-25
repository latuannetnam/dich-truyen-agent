from __future__ import annotations

import os
from pathlib import Path
import struct

import pytest

from dich_truyen_agent.orchestrator.runners.gguf_vocab import (
    clear_cjk_logit_bias_cache,
    extract_cjk_token_ids,
    load_cjk_logit_bias,
)


def _pack_string(value: str) -> bytes:
    raw = value.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _pack_kv_header(key: str, vtype: int) -> bytes:
    return _pack_string(key) + struct.pack("<I", vtype)


def _write_synthetic_gguf_v3(
    path: Path,
    tokens: list[str],
    *,
    magic: bytes = b"GGUF",
    version: int = 3,
    include_tokens: bool = True,
) -> Path:
    parts: list[bytes] = [magic, struct.pack("<I", version)]
    kvs: list[bytes] = [
        # UINT32 (4)
        _pack_kv_header("general.quantization_version", 4) + struct.pack("<I", 2),
        # BOOL (7)
        _pack_kv_header("tokenizer.ggml.add_bos_token", 7) + struct.pack("<B", 1),
        # STRING (8)
        _pack_kv_header("general.name", 8) + _pack_string("synthetic-test"),
        # ARRAY of INT32 (9 -> elem_type=5)
        _pack_kv_header("dummy.int_array", 9)
        + struct.pack("<IQ", 5, 2)
        + struct.pack("<ii", 1, -2),
        # FLOAT64 (12)
        _pack_kv_header("dummy.f64", 12) + struct.pack("<d", 3.5),
    ]
    if include_tokens:
        arr = [struct.pack("<IQ", 8, len(tokens))]
        arr.extend(_pack_string(tok) for tok in tokens)
        kvs.append(_pack_kv_header("tokenizer.ggml.tokens", 9) + b"".join(arr))
    # Trailing metadata key to prove reader stops early safely
    kvs.append(_pack_kv_header("general.architecture", 8) + _pack_string("gemma4"))
    parts.append(struct.pack("<QQ", 0, len(kvs)))
    parts.extend(kvs)
    # Trailing dummy bytes simulating tensor payload
    parts.append(b"\x00" * 64)
    path.write_bytes(b"".join(parts))
    return path


def test_extract_cjk_token_ids_filters_and_excludes_bytes_and_punct(
    tmp_path: Path,
) -> None:
    clear_cjk_logit_bias_cache()
    tokens = [
        "<bos>",  # 0: ASCII
        "hello",  # 1: ASCII
        "Trần",  # 2: Vietnamese
        "。",  # 3: CJK punctuation (must NOT match)
        "「",  # 4: CJK corner quote (must NOT match)
        "<0xE4>",  # 5: raw byte-fallback token (must NOT match)
        "陈",  # 6: CJK Unified (\u4e00-\u9fff)
        "▁平安",  # 7: leading SentencePiece space + CJK Unified
        "㐀",  # 8: CJK Extension A (\u3400-\u4dbf)
        "豈",  # 9: CJK Compatibility Ideograph (\uf900-\ufaff)
        "ab你cd",  # 10: mixed token containing CJK
        "\uf900",  # 11: CJK Compatibility Ideograph start
    ]
    gguf = _write_synthetic_gguf_v3(tmp_path / "vocab.gguf", tokens)
    ids = extract_cjk_token_ids(gguf)
    assert ids == (6, 7, 8, 9, 10, 11)

    cached_ids, bias_map = load_cjk_logit_bias(gguf, bias=-100.0)
    assert cached_ids == ids
    assert bias_map == {str(i): -100.0 for i in ids}


def test_load_cjk_logit_bias_caches_and_invalidates_on_change(tmp_path: Path) -> None:
    clear_cjk_logit_bias_cache()
    gguf = _write_synthetic_gguf_v3(tmp_path / "vocab.gguf", ["a", "剑"])
    ids1, map1 = load_cjk_logit_bias(gguf)
    ids2, map2 = load_cjk_logit_bias(gguf)
    assert ids1 == (1,)
    assert ids1 is ids2
    assert map1 is map2

    _write_synthetic_gguf_v3(tmp_path / "vocab.gguf", ["a", "剑", "道"])
    st = gguf.stat()
    os.utime(gguf, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    ids3, map3 = load_cjk_logit_bias(gguf)
    assert ids3 == (1, 2)
    assert map3 == {"1": -100.0, "2": -100.0}


def test_gguf_vocab_rejects_invalid_headers(tmp_path: Path) -> None:
    bad_magic = _write_synthetic_gguf_v3(
        tmp_path / "bad_magic.gguf", ["剑"], magic=b"NOPE"
    )
    with pytest.raises(ValueError, match="magic"):
        extract_cjk_token_ids(bad_magic)

    bad_ver = _write_synthetic_gguf_v3(tmp_path / "bad_ver.gguf", ["剑"], version=1)
    with pytest.raises(ValueError, match="version"):
        extract_cjk_token_ids(bad_ver)

    missing_toks = _write_synthetic_gguf_v3(
        tmp_path / "missing.gguf", [], include_tokens=False
    )
    with pytest.raises(ValueError, match="tokenizer.ggml.tokens"):
        extract_cjk_token_ids(missing_toks)


def test_extract_cjk_token_ids_blocks_hangul_and_kana() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        clear_cjk_logit_bias_cache()
        tokens = [
            "Trần",  # 0: Vietnamese
            "숙",  # 1: Hangul syllable
            "ㄱ",  # 2: Hangul compat jamo
            "あ",  # 3: Hiragana
            "ア",  # 4: Katakana
            "剑",  # 5: CJK Unified
            "<0xEC>",  # 6: raw byte token (excluded)
            "。",  # 7: fullwidth punctuation (excluded)
            "————",  # 8: em-dash divider (excluded)
        ]
        gguf = _write_synthetic_gguf_v3(Path(td) / "ea.gguf", tokens)
        assert extract_cjk_token_ids(gguf) == (1, 2, 3, 4, 5)
