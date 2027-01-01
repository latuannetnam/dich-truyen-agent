"""Tests for explicit model selection, sampler, loopback safety, and prompt counting."""

import json
from hashlib import sha256

import httpx
import pytest

from dich_truyen_agent.orchestrator.runners.llama_server import (
    GgufModelCapabilities,
    LlamaServerRunner,
)
from tools.hybrid_benchmark.hy30 import runtime as rt


def test_no_gemma_draft_in_t():
    t = rt.options("T", "t.gguf", None)
    assert t["llama_mtp_model"] is None and t["llama_mtp_disabled"]
    assert t["llama_lora_disabled"] and rt.sampler("T")["min_p"] == 0
    with pytest.raises(ValueError):
        rt.options("G", "g.gguf", None)


def test_resolve_runtime_settings_never_inherits_env_mtp_or_lora(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DICH_TRUYEN_LLAMA_MTP_MODEL=gemma-draft.gguf\n"
        "DICH_TRUYEN_LLAMA_LORA=old.lora\n"
        "DICH_TRUYEN_LLAMA_AUTOSTART=true\n",
        encoding="utf-8",
    )
    resolved = rt.resolve_runtime_settings("T", "hy30.gguf", env_file=env_file)
    assert resolved["llama_mtp_model"] is None
    assert resolved["llama_mtp_disabled"] is True
    assert resolved["llama_lora"] is None
    assert resolved["llama_lora_disabled"] is True
    assert resolved["llama_autostart"] is False


def test_build_command_flags_for_t_and_mac_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "dich_truyen_agent.orchestrator.runners.llama_server._safe_inspect_caps",
        lambda _p: GgufModelCapabilities(architecture="hy_v3", builtin_mtp_layers=1),
    )
    model = tmp_path / "hy.gguf"
    model.write_bytes(b"fake")
    bin_path = tmp_path / "llama-server"
    bin_path.write_bytes(b"bin")

    mgr_mac, runner_mac = rt.build_runtime_pair(
        "T", model, None, machine="mac", ctx_size=8192, llama_bin=bin_path
    )
    cmd_mac = mgr_mac.build_command()
    assert runner_mac.ctx_size == 8192
    assert "-np" in cmd_mac and cmd_mac[cmd_mac.index("-np") + 1] == "1"
    assert "--n-cpu-moe" in cmd_mac and cmd_mac[cmd_mac.index("--n-cpu-moe") + 1] == "0"
    assert "--moe-cache-fit" not in cmd_mac
    for forbidden in ("-md", "--spec-type", "--lora"):
        assert forbidden not in cmd_mac

    mgr_win, _ = rt.build_runtime_pair(
        "T",
        model,
        None,
        machine="windows",
        ctx_size=16384,
        llama_bin=bin_path,
        n_cpu_moe=12,
    )
    cmd_win = mgr_win.build_command()
    assert (
        "--n-cpu-moe" in cmd_win and cmd_win[cmd_win.index("--n-cpu-moe") + 1] == "12"
    )
    assert "--moe-cache-fit" not in cmd_win


def test_chat_complete_sends_repeat_penalty_and_seed_only_when_specified():
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "xin chào"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2},
                "timings": {},
            },
        )

    runner = LlamaServerRunner(
        base_url="http://127.0.0.1:1235",
        enable_cjk_logit_bias=False,
        transport=httpx.MockTransport(handler),
    )
    g = rt.sampler("G")
    runner._chat_complete([{"role": "user", "content": "hi"}], max_tokens=16, **g)
    assert "repeat_penalty" not in captured[0]
    assert "seed" not in captured[0]

    t = rt.sampler("T")
    runner._chat_complete(
        [{"role": "user", "content": "hi"}], max_tokens=16, seed=42, **t
    )
    assert captured[1]["repeat_penalty"] == 1.0
    assert captured[1]["top_k"] == 0
    assert captured[1]["min_p"] == 0.0
    assert captured[1]["seed"] == 42


def test_refuses_foreign_server_and_counts_prompt_tokens():
    def healthy_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "<bos>USER:hi"})
        if request.url.path == "/tokenize":
            assert json.loads(request.content)["parse_special"] is True
            return httpx.Response(200, json={"tokens": [1, 2, 3, 4, 5]})
        return httpx.Response(404)

    transport = httpx.MockTransport(healthy_handler)
    mgr, runner = rt.build_runtime_pair(
        "T", "hy.gguf", None, machine="windows", ctx_size=8192, transport=transport
    )
    with pytest.raises(RuntimeError, match="foreign llama-server"):
        rt.start_owned_server(mgr)
    assert not mgr.owned_process

    assert (
        rt.count_prompt(
            runner, [{"role": "user", "content": "hi"}], expected_prompt_tokens=5
        )
        == 5
    )
    with pytest.raises(ValueError, match="mismatch"):
        rt.count_prompt(
            runner, [{"role": "user", "content": "hi"}], expected_prompt_tokens=6
        )


def test_verify_model_file_streaming_hash_and_arch(tmp_path, monkeypatch):
    data = b"hy30-model-bytes"
    model = tmp_path / "hy.gguf"
    model.write_bytes(data)
    monkeypatch.setattr(
        rt,
        "inspect_gguf_capabilities",
        lambda _p: GgufModelCapabilities(architecture="hy_v3"),
    )
    info = rt.verify_model_file(
        "T",
        model,
        expected_size=len(data),
        expected_sha256=sha256(data).hexdigest(),
    )
    assert info["architecture"] == "hy_v3"
    with pytest.raises(ValueError, match="size mismatch"):
        rt.verify_model_file(
            "T",
            model,
            expected_size=len(data) + 1,
            expected_sha256=sha256(data).hexdigest(),
        )
    with pytest.raises(ValueError, match="SHA-256"):
        rt.verify_model_file(
            "T", model, expected_size=len(data), expected_sha256="0" * 64
        )
    monkeypatch.setattr(
        rt,
        "inspect_gguf_capabilities",
        lambda _p: GgufModelCapabilities(architecture="gemma4"),
    )
    with pytest.raises(ValueError, match="architecture mismatch"):
        rt.verify_model_file(
            "T",
            model,
            expected_size=len(data),
            expected_sha256=sha256(data).hexdigest(),
        )
