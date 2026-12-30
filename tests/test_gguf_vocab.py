from __future__ import annotations

import os
from pathlib import Path
import struct

import pytest

from dich_truyen_agent.orchestrator.runners.gguf_vocab import (
    GgufModelCapabilities,
    clear_cjk_logit_bias_cache,
    expected_gguf_shard_paths,
    extract_cjk_token_ids,
    inspect_gguf_capabilities,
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


def _write_capabilities_gguf(path: Path, kvs: list[bytes]) -> Path:
    parts: list[bytes] = [
        b"GGUF",
        struct.pack("<I", 3),
        struct.pack("<QQ", 0, len(kvs)),
    ]
    parts.extend(kvs)
    parts.append(b"\x00" * 32)
    path.write_bytes(b"".join(parts))
    return path


def test_inspect_gguf_capabilities_gemma4_vs_qwen4exp(tmp_path: Path) -> None:
    clear_cjk_logit_bias_cache()

    gemma_kvs = [
        _pack_kv_header("general.architecture", 8) + _pack_string("gemma4"),
        _pack_kv_header("gemma4.embedding_length_per_layer_input", 4)
        + struct.pack("<I", 0),
    ]
    gemma_path = _write_capabilities_gguf(tmp_path / "gemma4.gguf", gemma_kvs)
    assert inspect_gguf_capabilities(gemma_path) == GgufModelCapabilities(
        architecture="gemma4",
        has_ple_engram=False,
        builtin_mtp_layers=0,
        split_count=1,
    )

    tokens = ["a", "b", "c"]
    tok_arr = struct.pack("<IQ", 8, len(tokens)) + b"".join(
        _pack_string(t) for t in tokens
    )
    qwen_kvs = [
        _pack_kv_header("tokenizer.ggml.tokens", 9) + tok_arr,
        _pack_kv_header("qwen4exp.embedding_length_per_layer_input", 4)
        + struct.pack("<I", 128),
        _pack_kv_header("qwen4exp.ple.ngram_size", 4) + struct.pack("<I", 3),
        _pack_kv_header("qwen4exp.nextn_predict_layers", 4) + struct.pack("<I", 1),
        _pack_kv_header("split.count", 2) + struct.pack("<H", 2),
        # Architecture placed AFTER large arrays & scalar keys to verify order independence
        _pack_kv_header("general.architecture", 8) + _pack_string("qwen4exp"),
    ]
    qwen_path = _write_capabilities_gguf(tmp_path / "qwen4exp.gguf", qwen_kvs)
    assert inspect_gguf_capabilities(qwen_path) == GgufModelCapabilities(
        architecture="qwen4exp",
        has_ple_engram=True,
        builtin_mtp_layers=1,
        split_count=2,
    )


def test_expected_gguf_shard_paths(tmp_path: Path) -> None:
    shard1 = tmp_path / "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
    assert expected_gguf_shard_paths(shard1, 2) == (
        tmp_path / "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
        tmp_path / "Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf",
    )

    single = tmp_path / "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf"
    assert expected_gguf_shard_paths(single, 1) == (single,)


def test_extract_cjk_token_ids_decodes_gpt2_byte_bpe_and_skips_single_bytes(
    tmp_path: Path,
) -> None:
    clear_cjk_logit_bias_cache()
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
    b2u = {b: chr(c) for b, c in zip(bs, cs)}

    def enc(text: str) -> str:
        return "".join(b2u[b] for b in text.encode("utf-8"))

    tokens = [
        enc("Trần"),  # 0: Vietnamese (must NOT match)
        enc("“"),  # 1: curly quote (must NOT match)
        b2u[0xE4],  # 2: single UTF-8 lead byte (must NOT match)
        enc("少年"),  # 3: CJK word (MUST match)
        "Ġ" + enc("陈"),  # 4: leading space + CJK char (MUST match)
        enc("ab你cd"),  # 5: mixed token containing CJK (MUST match)
    ]
    tok_arr = struct.pack("<IQ", 8, len(tokens)) + b"".join(
        _pack_string(t) for t in tokens
    )
    kvs = [
        _pack_kv_header("tokenizer.ggml.model", 8) + _pack_string("gpt2"),
        _pack_kv_header("tokenizer.ggml.tokens", 9) + tok_arr,
    ]
    gguf = _write_capabilities_gguf(tmp_path / "gpt2.gguf", kvs)
    assert extract_cjk_token_ids(gguf) == (3, 4, 5)
