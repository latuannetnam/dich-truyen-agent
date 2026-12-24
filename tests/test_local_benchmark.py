from __future__ import annotations

import json
from pathlib import Path
import subprocess

import httpx
import pytest
import yaml

from tools.local_benchmark.config import (
    DEFAULT_CONFIG_PATH,
    BenchmarkConfig,
    load_benchmark_config,
)
from tools.local_benchmark.lmstudio import (
    LMStudioClient,
    list_local_models,
    load_model,
    match_local_model,
    unload_all_models,
    validate_loopback_url,
    wait_for_model_ready,
)


def test_load_default_shortlist_manifest() -> None:
    cfg = load_benchmark_config(DEFAULT_CONFIG_PATH)
    assert isinstance(cfg, BenchmarkConfig)
    assert cfg.source_book == "books/kiem-lai"
    assert cfg.start_chapter == 4
    assert cfg.end_chapter == 8
    assert cfg.lm_studio_base_url == "http://127.0.0.1:1234"
    keys = [m.key for m in cfg.models]
    assert keys == [
        "qwen3.5-9b",
        "gemma-4-12b-it",
        "hy-mt1.5-7b",
        "qwen3.5-35b-a3b",
        "gemma-4-26b-a4b",
    ]
    by_key = {m.key: m for m in cfg.models}
    assert by_key["hy-mt1.5-7b"].adapter == "hy_mt_terminology"
    assert by_key["hy-mt1.5-7b"].chunk_max_cjk == 2500
    assert by_key["qwen3.5-9b"].extra_body == {
        "chat_template_kwargs": {"enable_thinking": False}
    }
    assert by_key["qwen3.5-35b-a3b"].gpu_offload == "auto"
    assert by_key["gemma-4-26b-a4b"].gpu_offload == "auto"


def test_config_rejects_duplicate_keys_and_invalid_adapter(tmp_path: Path) -> None:
    dup_path = tmp_path / "dup.yaml"
    dup_path.write_text(
        yaml.safe_dump(
            {
                "models": [
                    {
                        "key": "m1",
                        "display_name": "M1",
                        "lms_model_id": "m1-gguf",
                        "adapter": "general_novel",
                    },
                    {
                        "key": "m1",
                        "display_name": "M1 Dup",
                        "lms_model_id": "m1-dup-gguf",
                        "adapter": "general_novel",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate model key"):
        load_benchmark_config(dup_path)

    bad_adapter_path = tmp_path / "bad.yaml"
    bad_adapter_path.write_text(
        yaml.safe_dump(
            {
                "models": [
                    {
                        "key": "m1",
                        "display_name": "M1",
                        "lms_model_id": "m1-gguf",
                        "adapter": "unknown_adapter",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(Exception):
        load_benchmark_config(bad_adapter_path)


def test_validate_loopback_url_allows_local_and_rejects_external() -> None:
    assert validate_loopback_url("http://127.0.0.1:1234") == "http://127.0.0.1:1234"
    assert validate_loopback_url("http://localhost:1234/") == "http://localhost:1234"
    assert validate_loopback_url("http://[::1]:1234") == "http://[::1]:1234"
    for bad in [
        "https://api.openai.com",
        "http://192.168.1.10:1234",
        "http://example.com:1234",
        "https://127.0.0.1:1234",
        "ftp://127.0.0.1:1234",
    ]:
        with pytest.raises(ValueError, match="loopback"):
            validate_loopback_url(bad)


def test_lmstudio_client_chat_completion_and_stats_extraction() -> None:
    captured_payload: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3.5-9b"}]})
        if request.url.path == "/v1/chat/completions":
            captured_payload.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "Xin chào"}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 80},
                    "stats": {"tokens_per_second": 52.4},
                },
            )
        return httpx.Response(404)

    client = LMStudioClient(
        "http://127.0.0.1:1234",
        transport=httpx.MockTransport(handler),
    )
    assert client.list_loaded_models() == ["qwen3.5-9b"]
    resp = client.chat_completion(
        model="qwen3.5-9b",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.2,
        top_p=0.9,
        max_tokens=512,
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    assert resp.content == "Xin chào"
    assert resp.prompt_tokens == 120
    assert resp.completion_tokens == 80
    assert resp.decode_tok_per_s == pytest.approx(52.4)
    assert captured_payload["stream"] is False
    assert captured_payload["chat_template_kwargs"] == {"enable_thinking": False}
    client.close()


def test_lms_cli_list_load_unload_and_wait() -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[:2] == ["lms", "ls"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=(
                    "LLM                     PARAMS    ARCH       SIZE       DEVICE\n"
                    "unsloth/qwen3.5-9b-gguf 9B        qwen3      6.50 GB    Local\n"
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

    models = list_local_models(runner=fake_run)
    assert "unsloth/qwen3.5-9b-gguf" in models
    assert match_local_model("qwen3.5-9b", models) == "unsloth/qwen3.5-9b-gguf"
    assert match_local_model("nonexistent-model", models) is None

    unload_all_models(runner=fake_run)
    load_model(
        "unsloth/qwen3.5-9b-gguf",
        context_length=16384,
        gpu_offload="max",
        identifier="qwen3.5-9b",
        runner=fake_run,
    )
    assert calls[-2] == ["lms", "unload", "--all"]
    assert calls[-1] == [
        "lms",
        "load",
        "unsloth/qwen3.5-9b-gguf",
        "-c",
        "16384",
        "--gpu",
        "max",
        "--identifier",
        "qwen3.5-9b",
        "-y",
    ]

    seq = iter([[], ["qwen3.5-9b"]])

    def fake_handler(request: httpx.Request) -> httpx.Response:
        ids = next(seq)
        return httpx.Response(200, json={"data": [{"id": i} for i in ids]})

    client = LMStudioClient(
        "http://127.0.0.1:1234",
        transport=httpx.MockTransport(fake_handler),
    )
    assert wait_for_model_ready(
        client, "qwen3.5-9b", timeout_seconds=5, poll_interval=0.0
    )
    client.close()
