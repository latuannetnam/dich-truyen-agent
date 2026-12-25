from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import time
from types import SimpleNamespace
from typing import Any

import pytest

from dich_truyen_agent.orchestrator.runners.gguf_vocab import (
    _read_exact,
    _read_string,
    _read_u32,
    _read_u64,
)
from tools.local_benchmark import lora_smoketest
from tools.local_benchmark.lora_smoketest import (
    _GAUSS_TILE_LEN,
    _pack_gauss_f16,
    _run_config,
    build_synthetic_adapter,
    main,
    parse_moe_cache_mib,
    select_phase3_recommendation,
)


def _pstr(s: str) -> bytes:
    raw = s.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _write_synthetic_base_gguf(path: Path) -> Path:
    kv = _pstr("general.architecture") + struct.pack("<I", 8) + _pstr("gemma4")
    tensors = [
        ("blk.0.attn_q.weight", (16, 8), 2),
        ("blk.0.attn_v.weight", (16, 8), 2),
        ("blk.0.ffn_gate.weight", (16, 12), 2),
        ("blk.0.ffn_gate_up_exps.weight", (16, 12, 4), 2),
        ("blk.0.ffn_down_exps.weight", (6, 16, 4), 2),
        ("blk.5.attn_q.weight", (16, 8), 2),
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
) -> tuple[dict[str, object], dict[str, tuple[tuple[int, ...], list[float]]]]:
    with path.open("rb") as fh:
        assert _read_exact(fh, 4) == b"GGUF"
        assert _read_u32(fh) == 3
        n_tensors = _read_u64(fh)
        n_kv = _read_u64(fh)
        kvs: dict[str, object] = {}
        for _ in range(n_kv):
            key = _read_string(fh)
            vtype = _read_u32(fh)
            if vtype == 8:
                kvs[key] = _read_string(fh)
            elif vtype == 6:
                kvs[key] = struct.unpack("<f", _read_exact(fh, 4))[0]
            elif vtype == 4:
                kvs[key] = _read_u32(fh)
            else:
                raise AssertionError(f"unexpected KV type {vtype} for {key}")
        infos: list[tuple[str, tuple[int, ...], int]] = []
        for _ in range(n_tensors):
            name = _read_string(fh)
            n_dims = _read_u32(fh)
            dims = tuple(_read_u64(fh) for _ in range(n_dims))
            _ttype = _read_u32(fh)
            rel_offset = _read_u64(fh)
            infos.append((name, dims, rel_offset))
        alignment = int(kvs.get("general.alignment", 32))
        pos = fh.tell()
        data_offset = pos + ((alignment - (pos % alignment)) % alignment)
        tensors: dict[str, tuple[tuple[int, ...], list[float]]] = {}
        for name, dims, rel_offset in infos:
            fh.seek(data_offset + rel_offset)
            n_elems = math.prod(dims)
            vals = list(struct.unpack(f"<{n_elems}e", _read_exact(fh, n_elems * 2)))
            tensors[name] = (dims, vals)
    return kvs, tensors


def test_parse_moe_cache_mib_from_server_log() -> None:
    log = (
        "common_moe_cache_fit: same as: -cmoe --moe-cache-mib 4312 "
        "--moe-cache-cpu-share 0.90 -lm none -t 20\n"
    )
    assert parse_moe_cache_mib(log) == 4312
    assert parse_moe_cache_mib(log + "retry --moe-cache-mib 2048\n") == 2048
    assert parse_moe_cache_mib("no cache line here") is None


def test_select_phase3_recommendation_rules() -> None:
    results = [
        {"name": "C0_base_mtp_on", "ok": True, "avg_decode_tok_s": 82.0},
        {"name": "C2a_2d_r16_tiny", "ok": True, "avg_decode_tok_s": 76.0, "rank": 16},
        {"name": "C2b_2d_r32_tiny", "ok": True, "avg_decode_tok_s": 71.0, "rank": 32},
        {"name": "C2c_2d_r64_tiny", "ok": True, "avg_decode_tok_s": 61.0, "rank": 64},
        {"name": "C4_3d_experts_r8_probe", "ok": True, "avg_decode_tok_s": 63.0},
    ]
    rec = select_phase3_recommendation(results)
    assert rec["verdict"] == "GO"
    assert rec["recommended_2d_rank"] == 32
    assert rec["include_3d_experts_candidate"] is True

    cautious = select_phase3_recommendation(
        [
            {"name": "C0_base_mtp_on", "ok": True, "avg_decode_tok_s": 82.0},
            {
                "name": "C2a_2d_r16_tiny",
                "ok": True,
                "avg_decode_tok_s": 55.0,
                "rank": 16,
            },
            {
                "name": "C2b_2d_r32_tiny",
                "ok": True,
                "avg_decode_tok_s": 50.0,
                "rank": 32,
            },
            {"name": "C4_3d_experts_r8_probe", "ok": False, "avg_decode_tok_s": 70.0},
        ]
    )
    assert cautious["verdict"] == "GO_CAUTIOUS"
    assert cautious["recommended_2d_rank"] == 16
    assert cautious["include_3d_experts_candidate"] is False

    no_go = select_phase3_recommendation(
        [
            {"name": "C0_base_mtp_on", "ok": True, "avg_decode_tok_s": 82.0},
            {
                "name": "C2a_2d_r16_tiny",
                "ok": True,
                "avg_decode_tok_s": 40.0,
                "rank": 16,
            },
            {"name": "C4_3d_experts_r8_probe", "ok": True, "avg_decode_tok_s": 65.0},
        ]
    )
    assert no_go["verdict"] == "NO_GO_RUNTIME_LORA_MERGE_BF16"
    assert no_go["recommended_2d_rank"] is None
    assert no_go["include_3d_experts_candidate"] is False


def test_pack_gauss_f16_prime_tiled_fast_finite_and_clamped() -> None:
    assert _GAUSS_TILE_LEN == 4093
    assert _pack_gauss_f16(0, 0.1, 42) == b""

    for count in (1, 17, 4093, 4093 * 3 + 17):
        raw = _pack_gauss_f16(count, 0.05, 123)
        assert len(raw) == count * 2
        vals = struct.unpack(f"<{count}e", raw)
        assert all(math.isfinite(v) and -65504.0 <= v <= 65504.0 for v in vals)
        if count > _GAUSS_TILE_LEN:
            assert vals[_GAUSS_TILE_LEN] == vals[0]
            assert vals[_GAUSS_TILE_LEN + 16] == vals[16]

    assert _pack_gauss_f16(100, 0.05, 7) == _pack_gauss_f16(100, 0.05, 7)
    assert _pack_gauss_f16(100, 0.05, 7) != _pack_gauss_f16(100, 0.05, 8)

    extreme = struct.unpack("<4093e", _pack_gauss_f16(4093, 1e6, 99))
    assert all(math.isfinite(v) and -65504.0 <= v <= 65504.0 for v in extreme)
    assert any(abs(v) == 65504.0 for v in extreme)

    for bad_sigma in (float("nan"), float("inf")):
        safe_vals = struct.unpack("<256e", _pack_gauss_f16(256, bad_sigma, 1))
        assert all(math.isfinite(v) and v == 0.0 for v in safe_vals)

    start = time.perf_counter()
    big = _pack_gauss_f16(1_048_576, 0.01, 55)
    elapsed = time.perf_counter() - start
    assert len(big) == 1_048_576 * 2
    assert elapsed < 0.25


def test_build_synthetic_adapter_modes_and_perturb_scale(tmp_path: Path) -> None:
    base = _write_synthetic_base_gguf(tmp_path / "base.gguf")
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    zero_path = build_synthetic_adapter(
        base_gguf=base,
        scratch_dir=scratch,
        name="zero",
        rank=4,
        alpha=4.0,
        mode="zero",
    )
    assert not (scratch / "zero.safetensors").exists()
    kvs_z, tensors_z = _parse_gguf_lora(zero_path)
    assert kvs_z["adapter.lora.alpha"] == pytest.approx(4.0)
    assert len(tensors_z) == 8  # 4 dense targets * (a, b)
    assert all(v == 0.0 for v in tensors_z["blk.0.attn_q.weight.lora_b"][1])

    tiny_exp = build_synthetic_adapter(
        base_gguf=base,
        scratch_dir=scratch,
        name="exp",
        rank=4,
        alpha=4.0,
        mode="tiny",
        include_experts=True,
    )
    _, tensors_e = _parse_gguf_lora(tiny_exp)
    assert set(tensors_e) == {
        "blk.0.ffn_gate_up_exps.weight.lora_a",
        "blk.0.ffn_gate_up_exps.weight.lora_b",
        "blk.0.ffn_down_exps.weight.lora_a",
        "blk.0.ffn_down_exps.weight.lora_b",
    }
    assert tensors_e["blk.0.ffn_gate_up_exps.weight.lora_a"][0] == (16, 4, 4)

    p_small = build_synthetic_adapter(
        base_gguf=base,
        scratch_dir=scratch,
        name="p_small",
        rank=8,
        alpha=8.0,
        mode="perturbed",
        perturb_scale=0.005,
    )
    p_large = build_synthetic_adapter(
        base_gguf=base,
        scratch_dir=scratch,
        name="p_large",
        rank=8,
        alpha=8.0,
        mode="perturbed",
        perturb_scale=0.05,
    )
    _, ts_small = _parse_gguf_lora(p_small)
    _, ts_large = _parse_gguf_lora(p_large)
    b_small = ts_small["blk.0.attn_q.weight.lora_b"][1]
    b_large = ts_large["blk.0.attn_q.weight.lora_b"][1]
    assert all(math.isfinite(v) for v in b_small + b_large)
    rms_small = math.sqrt(sum(v * v for v in b_small) / len(b_small))
    rms_large = math.sqrt(sum(v * v for v in b_large) / len(b_large))
    assert rms_small > 0.0
    assert rms_large / rms_small == pytest.approx(10.0, rel=0.05)

    with pytest.raises(ValueError, match="Unknown mode"):
        build_synthetic_adapter(
            base_gguf=base,
            scratch_dir=scratch,
            name="bad",
            rank=4,
            alpha=4.0,
            mode="bogus",
        )


def test_run_config_includes_log_tail_only_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_path = tmp_path / "server.log"
    prompts = [
        {
            "label": "ch5",
            "chapter_id": 5,
            "raw_text": "c5",
            "glossary": "g5",
            "system_glossary": "g5",
            "is_continuation": False,
        },
        {
            "label": "ch84_c0",
            "chapter_id": 84,
            "raw_text": "c84_0",
            "glossary": "g84",
            "system_glossary": "g84",
            "is_continuation": False,
        },
        {
            "label": "ch84_c1",
            "chapter_id": 84,
            "raw_text": "c84_1",
            "glossary": "g84",
            "system_glossary": "g84",
            "is_continuation": True,
        },
    ]

    exited = {"count": 0}

    class FakeManager:
        def __init__(self, **kwargs: Any) -> None:
            self.log_path = Path(kwargs["log_path"])

        def __enter__(self) -> FakeManager:
            return self

        def __exit__(self, *args: Any) -> None:
            exited["count"] += 1

    seen_prev_tails: list[str] = []

    class SuccessRunner:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def translate_text(self, **kwargs: Any) -> SimpleNamespace:
            seen_prev_tails.append(kwargs["prev_tail_text"])
            log_path.write_text("init --moe-cache-mib 4312\nready\n", encoding="utf-8")
            return SimpleNamespace(
                content=f"translated-{kwargs['chapter_id']}-tail",
                decode_tok_per_s=80.0,
                prompt_tokens=100,
                cached_tokens=64 if kwargs["is_continuation"] else 0,
                completion_tokens=200,
                draft_total=10,
                draft_accepted=7,
                wall_seconds=2.5,
            )

    monkeypatch.setattr(lora_smoketest, "LlamaServerManager", FakeManager)
    monkeypatch.setattr(lora_smoketest, "LlamaServerRunner", SuccessRunner)

    ok_res = _run_config(
        name="C0_base_mtp_on",
        llama_bin=tmp_path / "llama-server.exe",
        base_gguf=tmp_path / "base.gguf",
        mtp_gguf=tmp_path / "mtp.gguf",
        lora_gguf=None,
        log_path=log_path,
        port=1239,
        style_data={},
        prompts=prompts,
    )
    assert exited["count"] == 1
    assert ok_res["ok"] is True
    assert ok_res["error"] is None
    assert "log_tail" not in ok_res
    assert ok_res["moe_cache_mib"] == 4312
    assert ok_res["mtp_accept_pct"] == 70.0
    assert ok_res["ch84_c1_cached_tokens"] == 64
    assert seen_prev_tails == ["", "", "translated-84-tail"]

    class FailingRunner:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def translate_text(self, **kwargs: Any) -> SimpleNamespace:
            lines = [f"line-{i}" for i in range(25)]
            lines[-1] = "llama_adapter_lora_init: unsupported 3D tensor"
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            raise RuntimeError("server exited with code 1")

    monkeypatch.setattr(lora_smoketest, "LlamaServerRunner", FailingRunner)

    err_res = _run_config(
        name="C4_3d_experts_r8_probe",
        llama_bin=tmp_path / "llama-server.exe",
        base_gguf=tmp_path / "base.gguf",
        mtp_gguf=tmp_path / "mtp.gguf",
        lora_gguf=None,
        log_path=log_path,
        port=1239,
        style_data={},
        prompts=prompts,
        rank=8,
    )
    assert exited["count"] == 2
    assert err_res["ok"] is False
    assert err_res["error"] == "server exited with code 1"
    assert len(err_res["log_tail"]) == 15
    assert err_res["log_tail"][0] == "line-10"
    assert err_res["log_tail"][-1] == "llama_adapter_lora_init: unsupported 3D tensor"


def test_main_forwards_perturb_scale_and_writes_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    (ws / "raw").mkdir(parents=True)
    (ws / "style.yaml").write_text("name: tien_hiep\n", encoding="utf-8")
    (ws / "raw" / "0005-chuong-0005.txt").write_text("第一章", encoding="utf-8")
    (ws / "raw" / "0084-chuong-0084.txt").write_text("第二章", encoding="utf-8")
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setattr(
        lora_smoketest, "build_chapter_glossary_context", lambda *_a, **_kw: {}
    )
    monkeypatch.setattr(
        lora_smoketest, "_format_local_glossary_compact", lambda _ctx: ""
    )
    monkeypatch.setattr(
        lora_smoketest,
        "split_chapter_into_semantic_chunks",
        lambda _raw, target_cjk=3500: ["part0", "part1"],
    )

    built_calls: list[dict[str, Any]] = []

    def fake_build(**kwargs: Any) -> Path:
        built_calls.append(kwargs)
        p = Path(kwargs["scratch_dir"]) / f"{kwargs['name']}.lora.gguf"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"fake")
        return p

    def fake_run(**kwargs: Any) -> dict[str, Any]:
        return {
            "name": kwargs["name"],
            "rank": kwargs.get("rank"),
            "ok": True,
            "avg_decode_tok_s": 75.0,
        }

    monkeypatch.setattr(lora_smoketest, "build_synthetic_adapter", fake_build)
    monkeypatch.setattr(lora_smoketest, "_run_config", fake_run)

    out_json = tmp_path / "out" / "results.json"
    rc = main(
        [
            "--workspace",
            str(ws),
            "--scratch-dir",
            str(tmp_path / "scratch"),
            "--out-json",
            str(out_json),
            "--perturb-scale",
            "0.012",
        ]
    )
    assert rc == 0
    pert_calls = [c for c in built_calls if c["mode"] == "perturbed"]
    assert len(pert_calls) == 1
    assert pert_calls[0]["perturb_scale"] == pytest.approx(0.012)
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["recommendation"]["verdict"] == "GO"
    assert not list((tmp_path / "scratch").glob("*.lora.gguf"))

    built_calls.clear()
    rc_default = main(
        [
            "--workspace",
            str(ws),
            "--scratch-dir",
            str(tmp_path / "scratch2"),
        ]
    )
    assert rc_default == 0
    pert_default = [c for c in built_calls if c["mode"] == "perturbed"]
    assert pert_default[0]["perturb_scale"] == pytest.approx(0.005)
