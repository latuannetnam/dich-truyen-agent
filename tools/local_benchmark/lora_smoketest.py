from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import random
import re
import struct
import sys
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "src"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import yaml  # noqa: E402

from dich_truyen_agent.glossary import build_chapter_glossary_context  # noqa: E402
from dich_truyen_agent.orchestrator.hybrid import (  # noqa: E402
    _format_local_glossary_compact,
)
from dich_truyen_agent.orchestrator.hybrid_quality import (  # noqa: E402
    split_chapter_into_semantic_chunks,
)
from dich_truyen_agent.orchestrator.runners.llama_server import (  # noqa: E402
    LlamaServerManager,
    LlamaServerRunner,
)
from tools.convert_gemma4_lora import (  # noqa: E402
    convert_peft_to_gguf_lora,
    inspect_gemma4_lora_targets,
    write_safetensors,
)

_MOE_CACHE_MIB_RE = re.compile(r"--moe-cache-mib\s+(\d+)")
_GAUSS_TILE_LEN = 4093  # Prime, coprime to all Gemma 4 dimensions.
_FP16_MAX = 65504.0


def parse_moe_cache_mib(log_text: str) -> int | None:
    """Extract the auto-fitted --moe-cache-mib value from llama-server logs."""
    matches = _MOE_CACHE_MIB_RE.findall(log_text)
    return int(matches[-1]) if matches else None


def select_phase3_recommendation(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Choose the Phase 3 training configuration per the Step 3.0 Go/No-Go rules."""
    dense_runs = [
        r
        for r in results
        if r.get("name", "").startswith("C2") and r.get("ok") and r.get("rank")
    ]
    passing_65 = [
        r for r in dense_runs if float(r.get("avg_decode_tok_s", 0.0)) >= 65.0
    ]
    best_2d = max(passing_65, key=lambda r: int(r["rank"]), default=None)
    max_any_2d = max(
        (float(r.get("avg_decode_tok_s", 0.0)) for r in dense_runs), default=0.0
    )
    c4 = next((r for r in results if r.get("name") == "C4_3d_experts_r8_probe"), None)
    include_3d = bool(
        c4 and c4.get("ok") and float(c4.get("avg_decode_tok_s", 0.0)) >= 60.0
    )
    if best_2d is not None:
        return {
            "verdict": "GO",
            "recommended_2d_rank": int(best_2d["rank"]),
            "recommended_2d_tok_s": float(best_2d["avg_decode_tok_s"]),
            "include_3d_experts_candidate": include_3d,
        }
    if max_any_2d >= 45.0:
        best_fallback = max(
            dense_runs, key=lambda r: float(r.get("avg_decode_tok_s", 0.0))
        )
        return {
            "verdict": "GO_CAUTIOUS",
            "recommended_2d_rank": int(best_fallback["rank"]),
            "recommended_2d_tok_s": float(best_fallback["avg_decode_tok_s"]),
            "include_3d_experts_candidate": include_3d,
        }
    return {
        "verdict": "NO_GO_RUNTIME_LORA_MERGE_BF16",
        "recommended_2d_rank": None,
        "recommended_2d_tok_s": max_any_2d,
        "include_3d_experts_candidate": False,
    }


def _gguf_to_peft_base(name: str) -> str | None:
    m = re.match(
        r"^blk\.(\d+)\.(attn_q|attn_k|attn_v|attn_output|ffn_gate|ffn_up|ffn_down)\.weight$",
        name,
    )
    if m is not None:
        layer = m.group(1)
        rev = {
            "attn_q": "self_attn.q_proj",
            "attn_k": "self_attn.k_proj",
            "attn_v": "self_attn.v_proj",
            "attn_output": "self_attn.o_proj",
            "ffn_gate": "mlp.gate_proj",
            "ffn_up": "mlp.up_proj",
            "ffn_down": "mlp.down_proj",
        }[m.group(2)]
        return f"base_model.model.model.language_model.layers.{layer}.{rev}"
    m_e = re.match(r"^blk\.(\d+)\.(ffn_gate_up_exps|ffn_down_exps)\.weight$", name)
    if m_e is not None:
        layer = m_e.group(1)
        rev_e = {
            "ffn_gate_up_exps": "experts.gate_up_proj",
            "ffn_down_exps": "experts.down_proj",
        }[m_e.group(2)]
        return f"base_model.model.model.language_model.layers.{layer}.{rev_e}"
    return None


def _pack_const_f16(count: int, value: float) -> bytes:
    return struct.pack("<e", value) * count


def _pack_alt_f16(count: int, mag: float) -> bytes:
    pos = struct.pack("<e", mag)
    neg = struct.pack("<e", -mag)
    half = count // 2
    buf = (pos + neg) * half
    if count % 2:
        buf += pos
    return buf


def _pack_gauss_f16(count: int, sigma: float, seed: int) -> bytes:
    """Pack count little-endian FP16 pseudo-Gaussian values via a prime-length tile."""
    if count <= 0:
        return b""
    tile_len = min(count, _GAUSS_TILE_LEN)
    rng = random.Random(seed)
    vals: list[float] = []
    for _ in range(tile_len):
        v = rng.gauss(0.0, sigma)
        if not math.isfinite(v):
            v = 0.0
        elif v > _FP16_MAX:
            v = _FP16_MAX
        elif v < -_FP16_MAX:
            v = -_FP16_MAX
        vals.append(v)
    tile = struct.pack(f"<{tile_len}e", *vals)
    if count == tile_len:
        return tile
    repeats, rem = divmod(count, tile_len)
    return tile * repeats + tile[: rem * 2]


def build_synthetic_adapter(
    *,
    base_gguf: Path,
    scratch_dir: Path,
    name: str,
    rank: int,
    alpha: float,
    mode: str,
    include_experts: bool = False,
    perturb_scale: float = 0.005,
) -> Path:
    targets = inspect_gemma4_lora_targets(base_gguf, include_experts=include_experts)
    if include_experts:
        targets = [t for t in targets if t.is_expert]
    tensors: dict[str, tuple[str, tuple[int, ...], bytes]] = {}
    for idx, t in enumerate(targets):
        prefix = _gguf_to_peft_base(t.name)
        if prefix is None:
            continue
        if not t.is_expert:
            ne0, ne1 = t.dims
            shape_a, shape_b = (rank, ne0), (ne1, rank)
            ka, kb = f"{prefix}.lora_A.weight", f"{prefix}.lora_B.weight"
        else:
            ne0, ne1, n_exp = t.dims
            shape_a, shape_b = (n_exp, rank, ne0), (n_exp, ne1, rank)
            ka, kb = f"{prefix}.lora_A", f"{prefix}.lora_B"
        n_a = math.prod(shape_a)
        n_b = math.prod(shape_b)
        if mode == "zero":
            raw_a = _pack_const_f16(n_a, 1e-3)
            raw_b = _pack_const_f16(n_b, 0.0)
        elif mode == "tiny":
            raw_a = _pack_alt_f16(n_a, 1e-4)
            raw_b = _pack_alt_f16(n_b, 1e-4)
        elif mode == "perturbed":
            sigma_a = 1.0 / math.sqrt(ne0)
            sigma_b = perturb_scale * math.sqrt(rank) / max(alpha, 1e-6)
            raw_a = _pack_gauss_f16(n_a, sigma_a, 1000 + idx)
            raw_b = _pack_gauss_f16(n_b, sigma_b, 2000 + idx)
        else:
            raise ValueError(f"Unknown mode: {mode}")
        tensors[ka] = ("F16", shape_a, raw_a)
        tensors[kb] = ("F16", shape_b, raw_b)

    st_path = scratch_dir / f"{name}.safetensors"
    out_gguf = scratch_dir / f"{name}.lora.gguf"
    try:
        write_safetensors(st_path, tensors)
        convert_peft_to_gguf_lora(
            base_gguf_path=base_gguf,
            safetensors_path=st_path,
            out_path=out_gguf,
            alpha=alpha,
        )
    finally:
        st_path.unlink(missing_ok=True)
    return out_gguf


def _run_config(
    *,
    name: str,
    llama_bin: Path,
    base_gguf: Path,
    mtp_gguf: Path | None,
    lora_gguf: Path | None,
    log_path: Path,
    port: int,
    style_data: dict[str, Any],
    prompts: list[dict[str, Any]],
    rank: int | None = None,
) -> dict[str, Any]:
    log_path.unlink(missing_ok=True)
    mgr = LlamaServerManager(
        base_url=f"http://127.0.0.1:{port}",
        llama_bin=llama_bin,
        llama_model=base_gguf,
        llama_mtp_model=mtp_gguf,
        llama_lora=lora_gguf,
        n_cpu_moe=None,
        autostart=True,
        log_path=log_path,
    )
    runner = LlamaServerRunner(
        base_url=f"http://127.0.0.1:{port}",
        llama_model=base_gguf,
        timeout_seconds=300.0,
    )
    runs: list[dict[str, Any]] = []
    error: str | None = None
    try:
        with mgr:
            prev_tail = ""
            for p in prompts:
                res = runner.translate_text(
                    chapter_id=p["chapter_id"],
                    style_data=style_data,
                    glossary_context_text=p["glossary"],
                    system_glossary_context_text=p["system_glossary"],
                    prev_tail_text=prev_tail if p["is_continuation"] else "",
                    raw_text=p["raw_text"],
                    is_continuation=p["is_continuation"],
                    max_tokens=4096,
                )
                runs.append(
                    {
                        "label": p["label"],
                        "decode_tok_s": round(res.decode_tok_per_s, 2),
                        "prompt_tokens": res.prompt_tokens,
                        "cached_tokens": res.cached_tokens,
                        "completion_tokens": res.completion_tokens,
                        "draft_total": res.draft_total,
                        "draft_accepted": res.draft_accepted,
                        "wall_seconds": res.wall_seconds,
                    }
                )
                if p["chapter_id"] == 84:
                    prev_tail = res.content[-1500:]
    except Exception as exc:
        error = str(exc)

    log_text = (
        log_path.read_text(encoding="utf-8", errors="replace")
        if log_path.is_file()
        else ""
    )
    tot_draft = sum(r["draft_total"] for r in runs)
    tot_acc = sum(r["draft_accepted"] for r in runs)
    avg_tps = (
        round(sum(r["decode_tok_s"] for r in runs) / len(runs), 2) if runs else 0.0
    )
    ch84_c1 = next((r for r in runs if r["label"] == "ch84_c1"), None)
    result: dict[str, Any] = {
        "name": name,
        "rank": rank,
        "mtp_enabled": mtp_gguf is not None,
        "lora_size_mb": round(lora_gguf.stat().st_size / (1024**2), 1)
        if lora_gguf and lora_gguf.is_file()
        else 0.0,
        "ok": error is None and len(runs) == len(prompts),
        "error": error,
        "moe_cache_mib": parse_moe_cache_mib(log_text),
        "avg_decode_tok_s": avg_tps,
        "mtp_accept_pct": round(100.0 * tot_acc / tot_draft, 2)
        if tot_draft > 0
        else 0.0,
        "ch84_c1_cached_tokens": ch84_c1["cached_tokens"] if ch84_c1 else 0,
        "runs": runs,
    }
    if error is not None:
        result["log_tail"] = log_text.splitlines()[-15:]
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Step 3.0 LoRA compatibility & speed matrix."
    )
    parser.add_argument("--workspace", type=Path, default=_ROOT / "books" / "kiem-lai")
    parser.add_argument(
        "--scratch-dir", type=Path, default=_ROOT / ".tmp" / "step30-lora"
    )
    parser.add_argument("--port", type=int, default=1239)
    parser.add_argument("--perturb-scale", type=float, default=0.005)
    parser.add_argument("--out-json", type=Path, default=None)
    args = parser.parse_args(argv)

    home = Path(os.environ["USERPROFILE"])
    llama_bin = home / ".local" / "llama-server" / "bin" / "llama-server.exe"
    base_gguf = (
        home
        / ".local"
        / "llama-server"
        / "models"
        / "gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf"
    )
    mtp_gguf = (
        home / ".local" / "llama-server" / "models" / "mtp-gemma-4-26B-A4B-it.gguf"
    )
    args.scratch_dir.mkdir(parents=True, exist_ok=True)

    style_data = yaml.safe_load(
        (args.workspace / "style.yaml").read_text(encoding="utf-8")
    )
    ch5_raw = (args.workspace / "raw" / "0005-chuong-0005.txt").read_text(
        encoding="utf-8"
    )
    ch84_raw = (args.workspace / "raw" / "0084-chuong-0084.txt").read_text(
        encoding="utf-8"
    )
    ch84_chunks = split_chapter_into_semantic_chunks(ch84_raw, target_cjk=3500)
    g5 = _format_local_glossary_compact(
        build_chapter_glossary_context(args.workspace, 5, ch5_raw)
    )
    g84 = _format_local_glossary_compact(
        build_chapter_glossary_context(args.workspace, 84, ch84_raw)
    )
    prompts = [
        {
            "label": "ch5",
            "chapter_id": 5,
            "raw_text": ch5_raw,
            "glossary": g5,
            "system_glossary": g5,
            "is_continuation": False,
        },
        {
            "label": "ch84_c0",
            "chapter_id": 84,
            "raw_text": ch84_chunks[0],
            "glossary": g84,
            "system_glossary": g84,
            "is_continuation": False,
        },
        {
            "label": "ch84_c1",
            "chapter_id": 84,
            "raw_text": ch84_chunks[1],
            "glossary": g84,
            "system_glossary": g84,
            "is_continuation": True,
        },
    ]

    results: list[dict[str, Any]] = []
    results.append(
        _run_config(
            name="C0_base_mtp_on",
            llama_bin=llama_bin,
            base_gguf=base_gguf,
            mtp_gguf=mtp_gguf,
            lora_gguf=None,
            log_path=args.scratch_dir / "c0.log",
            port=args.port,
            style_data=style_data,
            prompts=prompts,
        )
    )

    c1_lora = build_synthetic_adapter(
        base_gguf=base_gguf,
        scratch_dir=args.scratch_dir,
        name="c1_zero_r16",
        rank=16,
        alpha=16.0,
        mode="zero",
    )
    results.append(
        _run_config(
            name="C1_2d_r16_zero",
            llama_bin=llama_bin,
            base_gguf=base_gguf,
            mtp_gguf=mtp_gguf,
            lora_gguf=c1_lora,
            log_path=args.scratch_dir / "c1.log",
            port=args.port,
            style_data=style_data,
            prompts=prompts,
            rank=16,
        )
    )
    c1_lora.unlink(missing_ok=True)

    for label, r in (
        ("C2a_2d_r16_tiny", 16),
        ("C2b_2d_r32_tiny", 32),
        ("C2c_2d_r64_tiny", 64),
    ):
        lp = build_synthetic_adapter(
            base_gguf=base_gguf,
            scratch_dir=args.scratch_dir,
            name=label,
            rank=r,
            alpha=float(r),
            mode="tiny",
        )
        results.append(
            _run_config(
                name=label,
                llama_bin=llama_bin,
                base_gguf=base_gguf,
                mtp_gguf=mtp_gguf,
                lora_gguf=lp,
                log_path=args.scratch_dir / f"{label}.log",
                port=args.port,
                style_data=style_data,
                prompts=prompts,
                rank=r,
            )
        )
        lp.unlink(missing_ok=True)

    prelim = select_phase3_recommendation(results)
    best_r = prelim["recommended_2d_rank"] or 16
    c3_lora = build_synthetic_adapter(
        base_gguf=base_gguf,
        scratch_dir=args.scratch_dir,
        name=f"c3_pert_r{best_r}",
        rank=best_r,
        alpha=float(best_r),
        mode="perturbed",
        perturb_scale=args.perturb_scale,
    )
    results.append(
        _run_config(
            name="C3a_2d_perturbed_mtp_on",
            llama_bin=llama_bin,
            base_gguf=base_gguf,
            mtp_gguf=mtp_gguf,
            lora_gguf=c3_lora,
            log_path=args.scratch_dir / "c3a.log",
            port=args.port,
            style_data=style_data,
            prompts=prompts,
            rank=best_r,
        )
    )
    results.append(
        _run_config(
            name="C3b_2d_perturbed_mtp_off",
            llama_bin=llama_bin,
            base_gguf=base_gguf,
            mtp_gguf=None,
            lora_gguf=c3_lora,
            log_path=args.scratch_dir / "c3b.log",
            port=args.port,
            style_data=style_data,
            prompts=prompts,
            rank=best_r,
        )
    )
    c3_lora.unlink(missing_ok=True)

    c4_lora = build_synthetic_adapter(
        base_gguf=base_gguf,
        scratch_dir=args.scratch_dir,
        name="c4_experts_r8",
        rank=8,
        alpha=8.0,
        mode="tiny",
        include_experts=True,
    )
    results.append(
        _run_config(
            name="C4_3d_experts_r8_probe",
            llama_bin=llama_bin,
            base_gguf=base_gguf,
            mtp_gguf=mtp_gguf,
            lora_gguf=c4_lora,
            log_path=args.scratch_dir / "c4.log",
            port=args.port,
            style_data=style_data,
            prompts=prompts,
            rank=8,
        )
    )
    c4_lora.unlink(missing_ok=True)

    payload = {
        "results": results,
        "recommendation": select_phase3_recommendation(results),
    }
    out_text = json.dumps(payload, indent=2, ensure_ascii=False)
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(out_text, encoding="utf-8")
    print(out_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
