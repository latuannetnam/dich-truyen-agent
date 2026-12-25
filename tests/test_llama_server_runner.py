from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerCrashError,
    LlamaServerManager,
    LlamaServerRunner,
    LlamaServerUnavailableError,
)


class _FakeProc:
    def __init__(self, *, exit_code: int | None = None) -> None:
        self._exit_code = exit_code
        self.terminated = False
        self.killed = False
        self.waited = False

    def poll(self) -> int | None:
        return self._exit_code

    def terminate(self) -> None:
        self.terminated = True
        self._exit_code = 0

    def kill(self) -> None:
        self.killed = True
        self._exit_code = -9

    def wait(self, timeout: float | None = None) -> int:
        self.waited = True
        return self._exit_code if self._exit_code is not None else 0


def test_manager_attaches_when_already_healthy(tmp_path: Path) -> None:
    spawned: list[list[str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        log_path=tmp_path / "llama.log",
        autostart=False,
        transport=httpx.MockTransport(handler),
        popen_factory=lambda argv, **kw: spawned.append(argv),
    )
    with mgr:
        assert mgr.owned_process is False
    assert spawned == []


def test_manager_refuses_when_unhealthy_and_no_autostart(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        log_path=tmp_path / "llama.log",
        autostart=False,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(LlamaServerUnavailableError):
        mgr.start()


def test_manager_spawns_with_expected_flags_and_stops(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    mtp = tmp_path / "mtp.gguf"
    exe.write_bytes(b"bin")
    model.write_bytes(b"mod")
    mtp.write_bytes(b"mtp")

    health_calls = 0
    captured_argv: list[str] = []
    captured_kwargs: dict[str, Any] = {}
    fake_proc = _FakeProc()

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal health_calls
        health_calls += 1
        return httpx.Response(200 if health_calls >= 3 else 503)

    def popen(argv: list[str], **kwargs: Any) -> _FakeProc:
        captured_argv.extend(argv)
        captured_kwargs.update(kwargs)
        return fake_proc

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        llama_mtp_model=mtp,
        n_cpu_moe=13,
        log_path=tmp_path / "logs" / "llama_server.log",
        autostart=True,
        startup_timeout_s=5.0,
        poll_interval_s=0.0,
        transport=httpx.MockTransport(handler),
        popen_factory=popen,
    )
    with mgr:
        assert mgr.owned_process is True
        assert captured_kwargs.get("shell") is False
        for flag in (
            "-c",
            "16384",
            "-np",
            "1",
            "-ngl",
            "99",
            "-fa",
            "on",
            "-ctk",
            "q8_0",
            "-ctv",
            "q8_0",
            "--no-mmproj",
            "--reasoning",
            "off",
            "--reasoning-budget",
            "0",
            "--load-mode",
            "none",
            "--n-cpu-moe",
            "13",
            "--alias",
            "local-translator",
            "-md",
            str(mtp),
            "--spec-type",
            "draft-mtp",
        ):
            assert flag in captured_argv
    assert fake_proc.terminated is True


def test_manager_detects_early_crash(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    exe.write_bytes(b"bin")
    model.write_bytes(b"mod")

    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        log_path=tmp_path / "llama.log",
        autostart=True,
        startup_timeout_s=2.0,
        poll_interval_s=0.0,
        transport=httpx.MockTransport(handler),
        popen_factory=lambda argv, **kw: _FakeProc(exit_code=1),
    )
    with pytest.raises(LlamaServerCrashError, match="exited prematurely"):
        mgr.start()


def test_runner_translate_repair_and_glossary(tmp_path: Path) -> None:
    prompts_seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        prompts_seen.append(body["messages"][0]["content"])
        if len(prompts_seen) == 1:
            content = (
                "<think>draft</think># Chương 4: Khởi Đầu\n\nTrần Bình An bước đi."
            )
        elif len(prompts_seen) == 2:
            content = '```json\n{"patches": [{"line": 3, "text": "Trần Bình An bước tới."}, {"line": 99, "text": "ignored"}]}\n```'
        else:
            content = json.dumps(
                {
                    "accepted": {
                        "陈平安": {
                            "translation": "Trần Bình An",
                            "category": "character",
                            "narrator_pronoun": "hắn",
                        }
                    },
                    "rejected": ["说道"],
                },
                ensure_ascii=False,
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                "timings": {
                    "predicted_per_second": 61.5,
                    "draft_n": 20,
                    "draft_n_accepted": 15,
                },
            },
        )

    runner = LlamaServerRunner(
        base_url="http://127.0.0.1:1235",
        transport=httpx.MockTransport(handler),
    )
    res = runner.translate_text(
        chapter_id=4,
        style_data={"name": "tien_hiep", "tone": "archaic", "guidelines": ["Dùng hắn"]},
        glossary_context_text="陈平安: Trần Bình An",
        prev_tail_text="Cuối chương trước.",
        raw_text="陈平安走去。",
        is_continuation=True,
    )
    assert "<think>" not in res.content
    assert res.decode_tok_per_s == pytest.approx(61.5)
    assert res.draft_accepted == 15
    assert "KHÔNG lặp lại tiêu đề" in prompts_seen[0]

    patches, rep_res = runner.repair_lines(
        chapter_id=4,
        bad_lines=[
            {
                "line": 3,
                "before": "",
                "text": "Trần Bình An 走.",
                "after": "",
                "reason": "cjk_residue",
            }
        ],
        glossary_context_text="陈平安: Trần Bình An",
        style_data={"name": "tien_hiep", "tone": "archaic"},
    )
    assert patches == [{"line": 3, "text": "Trần Bình An bước tới."}]
    assert rep_res.completion_tokens == 50

    terms, rejected, gl_res = runner.extract_glossary_local(
        chapter_id=4,
        candidates=[{"term": "陈平安", "snippets": ["陈平安走去"]}],
        existing_glossary_text="",
    )
    assert "陈平安" in terms
    assert terms["陈平安"].narrator_pronoun == "hắn"
    assert rejected == ["说道"]
    assert gl_res.prompt_tokens == 100


def test_loopback_validation_enforced_in_manager_and_runner() -> None:
    with pytest.raises(ValueError, match="loopback"):
        LlamaServerManager(base_url="http://api.openai.com:1235")
    with pytest.raises(ValueError, match="loopback"):
        LlamaServerRunner(base_url="http://192.168.1.5:1235")
    with pytest.raises(ValueError, match="http://"):
        LlamaServerRunner(base_url="https://127.0.0.1:1235")
    with pytest.raises(ValueError, match="credentials"):
        LlamaServerManager(base_url="http://user:pass@127.0.0.1:1235")


def test_manager_omits_mtp_flags_when_missing_and_cleans_log_on_popen_error(
    tmp_path: Path,
) -> None:
    exe = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    exe.write_bytes(b"bin")
    model.write_bytes(b"mod")

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        llama_mtp_model=tmp_path / "missing-mtp.gguf",
        log_path=tmp_path / "llama.log",
        autostart=True,
        transport=httpx.MockTransport(lambda req: httpx.Response(503)),
        popen_factory=lambda argv, **kw: (_ for _ in ()).throw(OSError("boom")),
    )
    cmd = mgr.build_command()
    assert "-md" not in cmd
    assert "--spec-type" not in cmd
    with pytest.raises(OSError, match="boom"):
        mgr.start()
    assert mgr.owned_process is False
    assert mgr._log_file is None


def test_runner_error_and_edge_cases() -> None:
    def err_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="server exploded")

    err_runner = LlamaServerRunner(
        base_url="http://127.0.0.1:1235",
        transport=httpx.MockTransport(err_handler),
    )
    with pytest.raises(LlamaServerCrashError, match="HTTP 500"):
        err_runner.translate_text(
            chapter_id=1,
            style_data={"name": "general", "tone": "modern"},
            glossary_context_text="",
            prev_tail_text="",
            raw_text="你好。",
        )

    terms, rejected, res = err_runner.extract_glossary_local(
        chapter_id=1,
        candidates=[],
        existing_glossary_text="",
    )
    assert terms == {}
    assert rejected == []
    assert res.content == "{}"

    def bad_patch_handler(req: httpx.Request) -> httpx.Response:
        content = json.dumps(
            {
                "patches": [
                    {"line": True, "text": "bool rejected"},
                    {"line": 2, "text": "line1\nline2"},
                    {"line": 2, "text": "   "},
                    {"line": 2, "text": "Sửa đúng."},
                ]
            }
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    patch_runner = LlamaServerRunner(
        base_url="http://127.0.0.1:1235",
        transport=httpx.MockTransport(bad_patch_handler),
    )
    patches, _ = patch_runner.repair_lines(
        chapter_id=1,
        bad_lines=[{"line": 2, "text": "bad"}],
        glossary_context_text="",
        style_data={"name": "general"},
    )
    assert patches == [{"line": 2, "text": "Sửa đúng."}]


@pytest.mark.parametrize("bad_rejected", ["说道", 123, True, {"term": "说道"}])
def test_extract_glossary_local_ignores_non_list_rejected(
    bad_rejected: Any,
) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        content = json.dumps(
            {"accepted": {}, "rejected": bad_rejected},
            ensure_ascii=False,
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    runner = LlamaServerRunner(
        base_url="http://127.0.0.1:1235",
        transport=httpx.MockTransport(handler),
    )
    terms, rejected, _ = runner.extract_glossary_local(
        chapter_id=4,
        candidates=[{"term": "陈平安", "snippets": ["陈平安走去"]}],
        existing_glossary_text="",
    )
    assert terms == {}
    assert rejected == []
