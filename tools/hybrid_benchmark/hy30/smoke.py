"""Run the Windows compatibility gate on synthetic prompts."""

import json
import re
import socket
import subprocess
from pathlib import Path
from time import monotonic

from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.runners.llama_server import LlamaServerError

from .freeze import digest, read_json, write_immutable_json, write_receipt
from .prompt import render
from .runtime import (
    build_runtime_pair,
    count_prompt,
    sampler,
    start_owned_server,
    stop_owned_server,
    streaming_sha256,
    verify_model_file,
)

SOURCE = "我给李明买了三本书。活动编号是【12】。"


def probe_auxiliary(runner, branch, bias):
    try:
        patch = runner._chat_complete(
            [
                {
                    "role": "user",
                    "content": (
                        'Return a JSON object whose "edits" field is a list containing one '
                        'object. Set "line" to 1 and "text" to "Hẹn gặp lại."'
                    ),
                }
            ],
            **sampler(branch),
            logit_bias=bias,
            max_tokens=128,
            seed=20261231,
            strict_json=True,
        )
        patch_ok = json.loads(patch.content) == {
            "edits": [{"line": 1, "text": "Hẹn gặp lại."}]
        }
    except (ValueError, TypeError, LlamaServerError):
        patch_ok = False
    note = runner._chat_complete(
        render("H3", "作者通知：今天晚上十点更新。", (), "通知", "", note=True),
        **sampler(branch),
        logit_bias=bias,
        max_tokens=128,
        seed=20261231,
    )
    note_ok = (
        note.finish_reason == "stop"
        and not note.truncated
        and bool(re.search(r"\b(?:10|mười|22)\b", note.content.casefold()))
        and not re.search(r"[\u3400-\u9fff]", note.content)
    )
    return {"json_patch_shape": patch_ok, "note_time": note_ok}


def gpu_memory():
    try:
        output = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=10,
        )
        used, capacity = map(int, output.splitlines()[0].split(","))
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    return {"used_mib": used, "capacity_mib": capacity}


def probe(manager, runner, branch, slot):
    if branch == "T":
        messages = render(
            "H3",
            SOURCE,
            ("李明 → Lý Minh",),
            "Giọng hiện đại. Giữ mã hoạt động 【12】 dưới dạng [12].",
            "Hôm qua trời mưa.",
        )
    else:
        messages = [
            {
                "role": "user",
                "content": (
                    "Dịch sang tiếng Việt. Dùng tên Lý Minh, chuyển mã 【12】 thành [12], "
                    "chỉ xuất bản dịch.\n" + SOURCE
                ),
            }
        ]
    t0 = monotonic()
    try:
        start_owned_server(manager)
        load_seconds = monotonic() - t0
        if runner.observed_slot_context() != slot:
            raise ValueError("slot mismatch")
        bias = runner._ensure_cjk_logit_bias()
        if not bias:
            raise ValueError("missing CJK logit bias")
        memory = gpu_memory()
        prompt_tokens = count_prompt(runner, messages)
        samples = []
        checks = None
        for _ in range(4):
            res = runner._chat_complete(
                messages,
                **sampler(branch),
                max_tokens=128,
                seed=20261231,
                logit_bias=bias,
                cache_prompt=False,
            )
            if res.prompt_tokens != prompt_tokens:
                prompt_tokens = count_prompt(
                    runner,
                    messages,
                    add_special=True,
                    expected_prompt_tokens=res.prompt_tokens,
                )
            result = res.content.casefold()
            checks = {
                "eos": res.finish_reason == "stop" and not res.truncated,
                "name": "lý minh" in result,
                "quantity": bool(re.search(r"\b(?:ba|3)\b", result)),
                "bracket": "[12]" in result,
                "vietnamese": bool(re.search(r"[^\x00-\x7f]", result))
                and not re.search(r"[\u3400-\u9fff]", result),
                "no_echo": "hôm qua trời mưa" not in result,
            }
            samples.append(
                {
                    "checks": checks,
                    "decode_tok_s": res.decode_tok_per_s,
                    "completion_tokens": res.completion_tokens,
                }
            )
        auxiliary = probe_auxiliary(runner, branch, bias)
        return {
            "branch": branch,
            "slot": slot,
            "load_seconds": load_seconds,
            "prompt_tokens": prompt_tokens,
            "cjk_bias_entries": len(bias),
            "memory_loaded": memory,
            "warmup": samples[0],
            "samples": samples[1:],
            "auxiliary": auxiliary,
            "pass": auxiliary["note_time"]
            and all(all(sample["checks"].values()) for sample in samples),
        }
    finally:
        stop_owned_server(manager)


def run_smoke(root: Path, run_id: str, candidate: Path):
    manifest = read_json(root / "manifest.json")
    manifest_body = {k: v for k, v in manifest.items() if k != "manifest_digest"}
    if (
        manifest.get("run_id") != run_id
        or manifest.get("machine") != "windows"
        or digest(manifest_body) != manifest.get("manifest_digest")
    ):
        raise ValueError("invalid smoke manifest")
    cfg = OrchestratorConfig.resolve_hybrid_settings(
        explicit_engine="hybrid", env_file=Path(".env")
    )
    baseline = Path(cfg["llama_model"] or "")
    draft = Path(cfg["llama_mtp_model"] or "")
    binary = Path(cfg["llama_bin"] or "")
    if not binary.is_file():
        raise FileNotFoundError("llama-server binary")
    with socket.socket() as preflight:
        preflight.settimeout(1.0)
        if preflight.connect_ex(("127.0.0.1", 18473)) == 0:
            raise PermissionError("smoke port already occupied")
    models = {
        "G": verify_model_file(
            "G",
            baseline,
            expected_arch="gemma4",
            expected_size=14_249_047_104,
            draft_path=draft,
            expected_draft_size=251_939_328,
        ),
        "T": verify_model_file("T", candidate),
    }
    inputs = {
        "manifest": manifest["manifest_digest"],
        "models": models,
        "server_sha256": streaming_sha256(binary),
        "fixture": SOURCE,
        "sampler": {name: sampler(name) for name in models},
    }
    attempts = []
    for branch, slot in (("G", 16384), ("T", 8192), ("T", 16384)):
        modes = (None, 24) if branch == "G" else (36, 48)
        for offload in modes:
            log = root / "smoke" / f"{branch}-{slot}-{offload}.log"
            children = []

            def spawn(command, **kwargs):
                command = list(command)
                if branch == "T":
                    command[command.index("--load-mode") + 1] = "mmap"
                child = subprocess.Popen(command, **kwargs)
                children.append(child)
                return child

            manager, runner = build_runtime_pair(
                branch,
                baseline if branch == "G" else candidate,
                draft if branch == "G" else None,
                machine="windows",
                ctx_size=slot,
                base_url="http://127.0.0.1:18473",
                llama_bin=binary,
                n_cpu_moe=offload,
                log_path=log,
                popen_factory=spawn,
            )
            try:
                result = probe(manager, runner, branch, slot)
            except (RuntimeError, ValueError) as exc:
                result = {
                    "branch": branch,
                    "slot": slot,
                    "pass": False,
                    "error": str(exc),
                }
            result.update(
                cpu_moe=offload,
                load_mode="mmap" if branch == "T" else "none",
                processes=[
                    {"pid": child.pid, "stopped": child.poll() is not None}
                    for child in children
                ],
            )
            attempts.append(result)
            write_immutable_json(log.with_suffix(".json"), result)
            if any(not child["stopped"] for child in result["processes"]):
                raise RuntimeError("owned server did not stop")
            if (
                result["pass"]
                or not children
                or "llama-server" not in result.get("error", "")
            ):
                break
    passed = all(
        any(r["pass"] and (r["branch"], r["slot"]) == pair for r in attempts)
        for pair in [("G", 16384), ("T", 8192)]
    )
    status = "pass" if passed else "fail"
    evidence = {
        "status": status,
        "inputs": inputs,
        "attempts": attempts,
        "agy_calls": 0,
    }
    write_immutable_json(root / "smoke-evidence.json", evidence)
    write_receipt(
        root,
        gate="smoke",
        run_id=run_id,
        machine="windows",
        freeze_fp=digest(inputs),
        status=status,
        evidence=evidence,
    )
    return (0 if passed else 3), evidence
