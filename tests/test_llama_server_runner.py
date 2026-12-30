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
    bodies_seen: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/props":
            return httpx.Response(404)
        body = json.loads(req.content.decode("utf-8"))
        bodies_seen.append(body)
        if len(bodies_seen) == 1:
            content = (
                "<think>draft</think># Chương 4: Khởi Đầu\n\nTrần Bình An bước đi."
            )
        elif len(bodies_seen) == 2:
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
    assert "KHÔNG lặp lại tiêu đề" in bodies_seen[0]["messages"][1]["content"]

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


def test_repair_lines_missing_terms_aligns_candidate_lines_and_keeps_compat() -> None:
    seen_users: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        seen_users.append(body["messages"][1]["content"])
        if len(seen_users) == 1:
            # Line 3 is far from paragraph 16; only aligned line should be accepted
            content = json.dumps(
                {
                    "patches": [
                        {"line": 3, "text": "Wrong arbitrary line 3"},
                        {"line": 17, "text": "Hắn tế ra Phi Kiếm trảm xuống."},
                    ]
                },
                ensure_ascii=False,
            )
        else:
            content = json.dumps(
                {"patches": [{"line": 5, "text": "Đã sửa dòng 5."}]},
                ensure_ascii=False,
            )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    runner = LlamaServerRunner(
        base_url="http://127.0.0.1:1235",
        transport=httpx.MockTransport(handler),
    )
    raw_paras = [f"第{i}段。" for i in range(1, 21)]
    raw_paras[15] = "他祭出飞剑斩下。"
    vi_lines = ["# Chương 4: Thử", ""] + [f"Đoạn {i}." for i in range(1, 21)]
    patches, _ = runner.repair_lines(
        chapter_id=4,
        bad_lines=[],
        glossary_context_text="飞剑: Phi Kiếm",
        style_data={"name": "tien_hiep", "tone": "archaic"},
        missing_terms=[
            {
                "term": "飞剑",
                "expected": "Phi Kiếm",
                "snippet": "他祭出飞剑斩下。",
            }
        ],
        translated_lines=vi_lines,
        raw_text="\n\n".join(raw_paras),
    )
    assert (
        "Thuật ngữ glossary còn thiếu cần bổ sung/sửa đúng bản dịch:" in seen_users[0]
    )
    assert "飞剑 => Phi Kiếm" in seen_users[0]
    assert "他祭出飞剑斩下。" in seen_users[0]
    assert "Dòng 18:" in seen_users[0] or "Dòng 17:" in seen_users[0]
    assert "Dòng 3:" not in seen_users[0]
    assert patches == [{"line": 17, "text": "Hắn tế ra Phi Kiếm trảm xuống."}]

    # Backward compatibility when translated_lines=None and bad_lines is non-empty
    patches2, _ = runner.repair_lines(
        chapter_id=4,
        bad_lines=[{"line": 5, "text": "Lỗi 走", "reason": "cjk_residue:走"}],
        glossary_context_text="",
        style_data={"name": "general"},
        missing_terms=[{"term": "飞剑", "expected": "Phi Kiếm", "snippet": "飞剑"}],
    )
    assert (
        "Thuật ngữ glossary còn thiếu cần bổ sung/sửa đúng bản dịch:" in seen_users[1]
    )
    assert patches2 == [{"line": 5, "text": "Đã sửa dòng 5."}]


def test_manager_duplicate_start_preserves_owned_process(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    exe.write_bytes(b"bin")
    model.write_bytes(b"mod")
    health_calls = 0
    spawn_calls = 0
    proc = _FakeProc()

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal health_calls
        health_calls += 1
        return httpx.Response(200 if health_calls >= 2 else 503)

    def popen(argv: list[str], **kwargs: Any) -> _FakeProc:
        nonlocal spawn_calls
        spawn_calls += 1
        return proc

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        autostart=True,
        startup_timeout_s=2.0,
        poll_interval_s=0.0,
        transport=httpx.MockTransport(handler),
        popen_factory=popen,
    )
    mgr.start()
    assert mgr.owned_process is True
    assert spawn_calls == 1
    # Duplicate start while healthy must NOT clear owned_process or respawn
    mgr.start()
    assert mgr.owned_process is True
    assert spawn_calls == 1
    mgr.stop()
    assert proc.terminated is True


def test_manager_missing_binary_on_path_and_popen_fnf_raise_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "model.gguf"
    model.write_bytes(b"mod")
    monkeypatch.setattr(
        "dich_truyen_agent.orchestrator.runners.llama_server.shutil.which",
        lambda name: None,
    )
    mgr_path = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=None,
        llama_model=model,
        autostart=True,
        transport=httpx.MockTransport(lambda req: httpx.Response(503)),
    )
    with pytest.raises(LlamaServerUnavailableError, match="not found on PATH"):
        mgr_path.build_command()
    with pytest.raises(LlamaServerUnavailableError, match="not found on PATH"):
        mgr_path.start()

    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"bin")
    mgr_fnf = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        log_path=tmp_path / "llama.log",
        autostart=True,
        transport=httpx.MockTransport(lambda req: httpx.Response(503)),
        popen_factory=lambda argv, **kw: (_ for _ in ()).throw(
            FileNotFoundError("vanished")
        ),
    )
    with pytest.raises(LlamaServerUnavailableError, match="executable not found"):
        mgr_fnf.start()
    assert mgr_fnf.owned_process is False
    assert mgr_fnf._log_file is None


def test_manager_restart_and_stop_kills_on_terminate_timeout(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    exe.write_bytes(b"bin")
    model.write_bytes(b"mod")

    class _StubbornProc:
        def __init__(self) -> None:
            self.terminated = False
            self.killed = False
            self.wait_calls = 0

        def poll(self) -> int | None:
            return -9 if self.killed else None

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.killed = True

        def wait(self, timeout: float | None = None) -> int:
            self.wait_calls += 1
            if not self.killed:
                raise TimeoutError("still exiting")
            return -9

    procs: list[_StubbornProc] = []
    health_seq = [503, 200, 503, 200]

    def handler(req: httpx.Request) -> httpx.Response:
        code = health_seq.pop(0) if health_seq else 200
        return httpx.Response(code)

    def popen(argv: list[str], **kwargs: Any) -> _StubbornProc:
        p = _StubbornProc()
        procs.append(p)
        return p

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        autostart=True,
        startup_timeout_s=2.0,
        poll_interval_s=0.0,
        transport=httpx.MockTransport(handler),
        popen_factory=popen,
    )
    mgr.start()
    assert len(procs) == 1
    mgr.restart()
    assert len(procs) == 2
    assert procs[0].terminated is True
    assert procs[0].killed is True
    mgr.stop()
    assert procs[1].terminated is True
    assert procs[1].killed is True


def test_translate_prompt_includes_register_four_examples_and_vietnamese_craft() -> (
    None
):
    seen_system: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/props":
            return httpx.Response(404)
        body = json.loads(req.content.decode("utf-8"))
        seen_system.append(body["messages"][0]["content"])
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "# Chương 1: Thử\n\nOk."}}]},
        )

    runner = LlamaServerRunner(
        base_url="http://127.0.0.1:1235",
        transport=httpx.MockTransport(handler),
    )
    examples = [
        {"chinese": f"例句{i}", "vietnamese": f"Ví dụ Việt {i}"} for i in range(1, 6)
    ]
    runner.translate_text(
        chapter_id=1,
        style_data={
            "name": "tien_hiep",
            "tone": "archaic",
            "register": "cổ trang, trang trọng, huyền ảo",
            "description": "Phong cách tiên hiệp.",
            "examples": examples,
        },
        glossary_context_text="",
        prev_tail_text="",
        raw_text="测试",
    )
    runner.translate_text(
        chapter_id=2,
        style_data={
            "name": "do_thi",
            "tone": "modern",
            "genre_register": "hiện đại, thành thị",
            "examples": examples[:2],
        },
        glossary_context_text="",
        prev_tail_text="",
        raw_text="测试",
    )

    p1 = seen_system[0]
    assert "Sắc thái thể loại: cổ trang, trang trọng, huyền ảo" in p1
    assert "Ví dụ mẫu:" in p1
    for i in range(1, 5):
        assert f"- Trung: 例句{i}\n  Việt: Ví dụ Việt {i}" in p1
    assert "例句5" not in p1
    assert "Bám sát nghĩa gốc, thành ngữ, điển cố và ẩn dụ" in p1
    assert "Diễn đạt thuần Việt tự nhiên, giàu nhạc tính" in p1
    assert "Khóa nhất quán cặp đại từ xưng hô đối thoại" in p1
    assert "Lời thoại luôn dùng cặp ngoặc kép cong mở–đóng" in p1
    for english_marker in (
        "Emotional fidelity:",
        "Prose rhythm:",
        "Natural dialogue voice:",
        "Show, don't report:",
        "Treat `narrator_pronoun`",
        "Register, emotional fidelity",
    ):
        assert english_marker not in p1

    assert "Sắc thái thể loại: hiện đại, thành thị" in seen_system[1]
    assert "Ví dụ Việt 2" in seen_system[1]
    assert "Ví dụ Việt 3" not in seen_system[1]


def test_manager_auto_moe_cache_fit_and_ram_fallback(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    exe.write_bytes(b"bin")
    model.write_bytes(b"mod")

    mgr_high = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        n_cpu_moe=None,
        ram_gib_detector=lambda: 64.0,
    )
    cmd_high = mgr_high.build_command()
    assert "--moe-cache-fit" in cmd_high
    assert "--moe-cache-cpu-share" in cmd_high
    assert "0.90" in cmd_high
    assert "--n-cpu-moe" not in cmd_high
    assert "--swa-full" not in cmd_high

    mgr_low = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        n_cpu_moe=None,
        ram_gib_detector=lambda: 32.0,
    )
    cmd_low = mgr_low.build_command()
    assert "--moe-cache-fit" not in cmd_low
    idx = cmd_low.index("--n-cpu-moe")
    assert cmd_low[idx + 1] == "13"

    mgr_unknown = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        n_cpu_moe=None,
        ram_gib_detector=lambda: None,
    )
    cmd_unknown = mgr_unknown.build_command()
    assert "--moe-cache-fit" not in cmd_unknown
    idx_u = cmd_unknown.index("--n-cpu-moe")
    assert cmd_unknown[idx_u + 1] == "13"

    mgr_explicit = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        n_cpu_moe=11,
        ram_gib_detector=lambda: 64.0,
    )
    cmd_explicit = mgr_explicit.build_command()
    assert "--moe-cache-fit" not in cmd_explicit
    idx_e = cmd_explicit.index("--n-cpu-moe")
    assert cmd_explicit[idx_e + 1] == "11"


def test_runner_logit_bias_static_system_prompt_clamp_and_cache_telemetry(
    tmp_path: Path,
) -> None:
    import struct
    from dich_truyen_agent.orchestrator.runners.gguf_vocab import (
        clear_cjk_logit_bias_cache,
    )

    def _pstr(s: str) -> bytes:
        b = s.encode("utf-8")
        return struct.pack("<Q", len(b)) + b

    gguf = tmp_path / "model.gguf"
    tokens = ["a", "剑", "渊"]
    arr = [struct.pack("<IQ", 8, len(tokens))] + [_pstr(t) for t in tokens]
    kv = _pstr("tokenizer.ggml.tokens") + struct.pack("<I", 9) + b"".join(arr)
    gguf.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, 1) + kv)
    clear_cjk_logit_bias_cache()

    seen_bodies: list[dict[str, Any]] = []
    props_calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal props_calls
        if req.url.path == "/props":
            props_calls += 1
            return httpx.Response(200, json={"model_path": str(gguf)})
        body = json.loads(req.content.decode("utf-8"))
        seen_bodies.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"patches": []}'
                            if len(seen_bodies) == 3
                            else "# Chương 10: A\n\nOk."
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 200,
                    "completion_tokens": 40,
                    "prompt_tokens_details": {"cached_tokens": 130},
                },
                "timings": {"predicted_per_second": 81.2, "cache_n": 131},
            },
        )

    runner = LlamaServerRunner(
        base_url="http://127.0.0.1:1235",
        llama_model=None,  # triggers lazy /props discovery
        ctx_size=16384,
        transport=httpx.MockTransport(handler),
    )
    style = {"name": "tien_hiep", "tone": "archaic"}
    r0 = runner.translate_text(
        chapter_id=10,
        style_data=style,
        glossary_context_text="剑: Kiếm",
        prev_tail_text="",
        raw_text="剑" * 200,
        is_continuation=False,
    )
    r1 = runner.translate_text(
        chapter_id=10,
        style_data=style,
        glossary_context_text="剑: Kiếm",
        prev_tail_text="Đoạn trước.",
        raw_text="渊" * 200,
        is_continuation=True,
    )
    runner.repair_lines(
        chapter_id=10,
        bad_lines=[{"line": 1, "text": "x", "reason": "cjk_residue:剑"}],
        glossary_context_text="剑: Kiếm",
        style_data=style,
    )
    runner.extract_glossary_local(
        chapter_id=10,
        candidates=[{"term": "剑", "snippets": ["剑"]}],
        existing_glossary_text="",
    )

    assert props_calls == 1
    assert runner.cjk_logit_bias_enabled is True
    assert runner.cjk_logit_bias_tokens == 2
    assert r0.cached_tokens == 131  # timings.cache_n preferred
    assert r1.cached_tokens == 131

    # Byte-identical static system_prompt across Chunk 0 and Continuation
    assert (
        seen_bodies[0]["messages"][0]["content"]
        == seen_bodies[1]["messages"][0]["content"]
    )
    assert "### Glossary Context" in seen_bodies[0]["messages"][0]["content"]
    assert "chapter_id" not in seen_bodies[0]["messages"][0]["content"]
    assert "### chapter_id: 10" in seen_bodies[0]["messages"][1]["content"]
    assert "KHÔNG lặp lại tiêu đề" in seen_bodies[1]["messages"][1]["content"]

    # Phase 1 sampler + cache_prompt + logit_bias on translate_text only
    for b in seen_bodies[:2]:
        assert b["cache_prompt"] is True
        assert b["temperature"] == pytest.approx(0.2)
        assert b["top_p"] == pytest.approx(0.95)
        assert b["top_k"] == 64
        assert b["min_p"] == pytest.approx(0.05)
        assert b["logit_bias"] == {"1": -100.0, "2": -100.0}
    assert "logit_bias" not in seen_bodies[2]
    assert "logit_bias" not in seen_bodies[3]


def test_runner_degrades_gracefully_and_clamps_max_tokens_and_oversized_glossary(
    tmp_path: Path,
) -> None:
    seen_bodies: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/props":
            return httpx.Response(500, text="no props")
        seen_bodies.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Ok."}}],
                "usage": {
                    "prompt_tokens": 500,
                    "completion_tokens": 20,
                    "prompt_tokens_details": {"cached_tokens": 250},
                },
            },
        )

    runner = LlamaServerRunner(
        base_url="http://127.0.0.1:1235",
        llama_model=tmp_path / "does-not-exist.gguf",
        ctx_size=16384,
        transport=httpx.MockTransport(handler),
    )
    huge_glossary = "词: Từ\n" * 3500  # > 18,000 chars
    res = runner.translate_text(
        chapter_id=1,
        style_data={"name": "general"},
        glossary_context_text="词: Từ",
        system_glossary_context_text=huge_glossary,
        prev_tail_text="",
        raw_text="词" * 9000,
        is_continuation=False,
        max_tokens=12288,
    )
    assert runner.cjk_logit_bias_enabled is False
    assert runner.cjk_logit_bias_tokens == 0
    assert res.cached_tokens == 250
    assert "logit_bias" not in seen_bodies[0]
    assert "### Glossary Context" not in seen_bodies[0]["messages"][0]["content"]
    assert "### Glossary Context" in seen_bodies[0]["messages"][1]["content"]
    assert 2048 <= seen_bodies[0]["max_tokens"] < 12288


def test_manager_lora_flag_and_missing_file_error(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    lora = tmp_path / "adapter.lora.gguf"
    exe.write_bytes(b"bin")
    model.write_bytes(b"mod")
    lora.write_bytes(b"lora")

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        llama_lora=lora,
        n_cpu_moe=None,
        ram_gib_detector=lambda: 64.0,
    )
    cmd = mgr.build_command()
    idx = cmd.index("--lora")
    assert cmd[idx + 1] == str(lora)

    mgr_missing = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        llama_lora=tmp_path / "missing.lora.gguf",
        autostart=True,
        transport=httpx.MockTransport(lambda req: httpx.Response(503)),
    )
    with pytest.raises(LlamaServerUnavailableError, match="LoRA adapter not found"):
        mgr_missing.start()


def test_estimate_prompt_tokens_distinguishes_east_asian_vs_vietnamese() -> None:
    from dich_truyen_agent.orchestrator.runners.llama_server import (
        _estimate_prompt_tokens,
    )

    cjk_text = "剑" * 3000
    vi_text = "Trần Bình An bước đi " * 150  # 3,150 chars Latin/Vietnamese
    assert _estimate_prompt_tokens(cjk_text) > _estimate_prompt_tokens(vi_text)
    assert _estimate_prompt_tokens(vi_text) < 1500
    assert _estimate_prompt_tokens(cjk_text) >= 2800


@pytest.mark.parametrize(
    "reason,flag", [("stop", "false"), ("length", True), (None, None)]
)
def test_balanced_completion(reason, flag):
    messages = [{"role": "user", "content": "a"}]

    def handler(req):
        data = json.loads(req.content)
        assert data["messages"] == messages
        assert data["max_tokens"] == 1400
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "ok"}, "finish_reason": reason},
                    {"finish_reason": "other"},
                ],
                "truncated": flag,
            },
        )

    runner = LlamaServerRunner(
        transport=httpx.MockTransport(handler), enable_cjk_logit_bias=False
    )
    res = runner.translate_balanced(messages, cjk=1, chars=1, max_tokens=1400)
    assert res.requested_max_tokens == 1400
    assert res.finish_reason == reason
    assert res.truncated is (False if flag == "false" else flag)


@pytest.mark.parametrize(
    "kind", ["network", "context_length_exceeded", "invalid_request_error"]
)
def test_balanced_errors(kind):
    from dich_truyen_agent.orchestrator.runners.llama_server import (
        LlamaContextOverflowError,
    )

    def handler(req):
        if kind == "network":
            raise httpx.ConnectError("offline")
        return httpx.Response(400, json={"error": {"type": kind}})

    runner = LlamaServerRunner(
        transport=httpx.MockTransport(handler), enable_cjk_logit_bias=False
    )
    with pytest.raises(
        LlamaContextOverflowError
        if kind == "context_length_exceeded"
        else LlamaServerCrashError
    ):
        runner.translate_balanced([{"role": "user", "content": "x"}], cjk=1, chars=1)


def test_balanced_preflight():
    from dich_truyen_agent.orchestrator.runners.llama_server import (
        LlamaContextOverflowError,
    )

    runner = LlamaServerRunner(
        transport=httpx.MockTransport(lambda req: pytest.fail("unexpected HTTP")),
        enable_cjk_logit_bias=False,
    )
    with pytest.raises(LlamaContextOverflowError):
        runner.translate_balanced(
            [{"role": "user", "content": "a"}], cjk=3000, chars=3600, slot_ctx=4096
        )
    with pytest.raises(LlamaContextOverflowError):
        runner.repair_lines(
            chapter_id=1,
            bad_lines=[{"line": 1, "text": "a" * 7000}],
            glossary_context_text="",
            style_data={},
            balanced=True,
        )


@pytest.mark.parametrize(
    "reason,suffix,accepted",
    [("stop", "", True), ("length", "", False), ("stop", " junk", False)],
)
def test_balanced_patch_guard(reason, suffix, accepted):
    content = json.dumps({"patches": [{"line": 1, "text": "ok"}]}) + suffix

    def handler(req):
        assert json.loads(req.content)["max_tokens"] == 2048
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}, "finish_reason": reason}]
            },
        )

    runner = LlamaServerRunner(transport=httpx.MockTransport(handler))
    patches, res = runner.repair_lines(
        chapter_id=1,
        bad_lines=[{"line": 1, "text": "a"}],
        glossary_context_text="",
        style_data={},
        balanced=True,
        max_tokens=4000,
    )
    assert bool(patches) is accepted
    assert res.requested_max_tokens == 2048


@pytest.mark.parametrize(
    "content",
    [
        '{"patches":[{"line":1,"text":"ok"},{"line":2,"text":"no"}]}',
        "9" * 5000,
        "[" * 2000 + "]" * 2000,
        '{"patches":[{"line":1,"text":"a"}]}',
        '<think>omit</think>{"patches":[{"line":1,"text":"ok"}]}',
    ],
    ids=["partial", "huge", "nested", "noop", "wrapped"],
)
def test_balanced_atomic(content):
    def handler(req):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"completion_tokens": 19},
            },
        )

    runner = LlamaServerRunner(
        transport=httpx.MockTransport(handler), enable_cjk_logit_bias=False
    )
    patches, res = runner.repair_lines(
        chapter_id=1,
        bad_lines=[{"line": 1, "text": "a"}],
        glossary_context_text="",
        style_data={},
        balanced=True,
        missing_terms=[{"term": "甲"}],
        translated_lines=["a", "b"],
    )
    assert patches == [] and res.completion_tokens == 19


def test_balanced_preserves_bracket_payload():
    from dich_truyen_agent.text_norm import normalize_cjk_punctuation
    from dich_truyen_agent.orchestrator.hybrid_prompt import balanced_craft

    assert "【" in balanced_craft({})
    assert normalize_cjk_punctuation("【Mưa 12】【Gió 3】") == "[Mưa 12][Gió 3]"


def test_balanced_strict_json_sets_response_format_and_legacy_omits_it():
    captured: list[dict] = []

    def handler(req):
        body = json.loads(req.content)
        captured.append(body)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": '{"patches": []}'},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"completion_tokens": 5},
            },
        )

    runner = LlamaServerRunner(
        transport=httpx.MockTransport(handler), enable_cjk_logit_bias=False
    )
    runner.repair_lines(
        chapter_id=1,
        bad_lines=[{"line": 1, "text": "a"}],
        glossary_context_text="",
        style_data={},
        balanced=True,
    )
    runner.extract_glossary_local(
        chapter_id=1,
        candidates=[{"term": "甲", "snippet": "甲说"}],
        existing_glossary_text="",
        balanced=True,
    )
    runner.repair_lines(
        chapter_id=1,
        bad_lines=[{"line": 1, "text": "a"}],
        glossary_context_text="",
        style_data={},
        balanced=False,
    )
    runner.translate_balanced(
        [{"role": "user", "content": "甲"}], cjk=1, chars=1, slot_ctx=4096
    )

    assert len(captured) == 4
    assert captured[0].get("response_format") == {"type": "json_object"}
    assert captured[1].get("response_format") == {"type": "json_object"}
    assert "response_format" not in captured[2]
    assert "response_format" not in captured[3]


def _pack_gguf_str(value: str) -> bytes:
    import struct

    raw = value.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _write_minimal_gguf(
    path: Path,
    *,
    architecture: str,
    ple_dim: int | None = None,
    ngram_size: int | None = None,
    nextn_layers: int | None = None,
    split_count: int | None = None,
) -> Path:
    import struct

    kvs: list[bytes] = [
        _pack_gguf_str("general.architecture")
        + struct.pack("<I", 8)
        + _pack_gguf_str(architecture)
    ]
    if ple_dim is not None:
        kvs.append(
            _pack_gguf_str(f"{architecture}.embedding_length_per_layer_input")
            + struct.pack("<II", 4, ple_dim)
        )
    if ngram_size is not None:
        kvs.append(
            _pack_gguf_str(f"{architecture}.ple.ngram_size")
            + struct.pack("<II", 4, ngram_size)
        )
    if nextn_layers is not None:
        kvs.append(
            _pack_gguf_str(f"{architecture}.nextn_predict_layers")
            + struct.pack("<II", 4, nextn_layers)
        )
    if split_count is not None:
        kvs.append(_pack_gguf_str("split.count") + struct.pack("<IH", 2, split_count))
    payload = (
        b"GGUF" + struct.pack("<IQQ", 3, 0, len(kvs)) + b"".join(kvs) + b"\x00" * 16
    )
    path.write_bytes(payload)
    return path


def test_build_command_gemma4_gguf_unchanged(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"bin")
    model = _write_minimal_gguf(
        tmp_path / "gemma-4-26B-A4B.gguf",
        architecture="gemma4",
        ple_dim=0,
    )
    mtp = _write_minimal_gguf(tmp_path / "mtp-gemma4.gguf", architecture="gemma4")
    mgr = LlamaServerManager(
        llama_bin=exe,
        llama_model=model,
        llama_mtp_model=mtp,
        n_cpu_moe=13,
    )
    argv = mgr.build_command()
    assert argv[argv.index("--load-mode") + 1] == "none"
    assert "--lazy-mode" not in argv
    assert "-ot" not in argv
    assert "--chat-template-kwargs" not in argv
    assert "--spec-draft-n-max" not in argv
    assert argv[argv.index("-md") + 1] == str(mtp)
    assert argv[argv.index("--spec-type") + 1] == "draft-mtp"


def test_build_command_qwen4exp_builtin_mtp_and_lazy_engram(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"bin")
    shard1 = _write_minimal_gguf(
        tmp_path / "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
        architecture="qwen4exp",
        ple_dim=128,
        ngram_size=3,
        nextn_layers=1,
        split_count=2,
    )
    (tmp_path / "Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf").write_bytes(b"shard2")

    mgr = LlamaServerManager(
        llama_bin=exe,
        llama_model=shard1,
        llama_mtp_model=None,
        mtp_disabled=False,
        ram_gib_detector=lambda: 64.0,
    )
    argv = mgr.build_command()
    assert "-ngl" not in argv
    assert "--load-mode" not in argv
    assert "-ot" not in argv
    assert "--chat-template-kwargs" not in argv
    assert "--no-reasoning-preserve" in argv
    assert argv[argv.index("--lazy-mode") + 1] == "on"
    assert "--moe-cache-fit" in argv
    assert argv[argv.index("--moe-cache-cpu-share") + 1] == "0.90"
    assert argv[argv.index("--spec-type") + 1] == "draft-mtp"
    assert argv[argv.index("--spec-draft-n-max") + 1] == "2"
    assert "-md" not in argv


def test_build_command_qwen4exp_explicit_n_cpu_moe_uses_mmap_ot(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"bin")
    shard1 = _write_minimal_gguf(
        tmp_path / "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
        architecture="qwen4exp",
        ple_dim=128,
        ngram_size=3,
        nextn_layers=1,
        split_count=2,
    )
    (tmp_path / "Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf").write_bytes(b"shard2")

    mgr = LlamaServerManager(
        llama_bin=exe,
        llama_model=shard1,
        llama_mtp_model=None,
        mtp_disabled=False,
        n_cpu_moe=20,
    )
    argv = mgr.build_command()
    assert argv[argv.index("-ngl") + 1] == "99"
    assert argv[argv.index("--load-mode") + 1] == "mmap"
    assert argv[argv.index("--lazy-mode") + 1] == "on"
    assert argv[argv.index("-ot") + 1] == "per_layer_token_embd=CPU"
    assert "--no-reasoning-preserve" in argv
    assert "--moe-cache-fit" not in argv
    assert argv[argv.index("--n-cpu-moe") + 1] == "20"
    assert argv[argv.index("--spec-type") + 1] == "draft-mtp"
    assert argv[argv.index("--spec-draft-n-max") + 1] == "2"


def test_qwen4exp_mtp_disabled_omits_spec_type(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"bin")
    shard1 = _write_minimal_gguf(
        tmp_path / "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
        architecture="qwen4exp",
        ple_dim=128,
        nextn_layers=1,
        split_count=2,
    )
    (tmp_path / "Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf").write_bytes(b"shard2")
    mgr = LlamaServerManager(
        llama_bin=exe,
        llama_model=shard1,
        llama_mtp_model=None,
        mtp_disabled=True,
    )
    argv = mgr.build_command()
    assert "--spec-type" not in argv
    assert "--spec-draft-n-max" not in argv
    assert "-md" not in argv


def test_qwen4exp_ignores_non_explicit_env_gemma4_mtp_but_rejects_explicit(
    tmp_path: Path,
) -> None:
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"bin")
    shard1 = _write_minimal_gguf(
        tmp_path / "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
        architecture="qwen4exp",
        ple_dim=128,
        nextn_layers=1,
        split_count=2,
    )
    (tmp_path / "Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf").write_bytes(b"shard2")
    gemma_mtp = _write_minimal_gguf(tmp_path / "mtp-gemma4.gguf", architecture="gemma4")

    # Non-explicit (.env fallback): ignores mismatched gemma4 MTP, uses built-in MTP
    mgr_env = LlamaServerManager(
        llama_bin=exe,
        llama_model=shard1,
        llama_mtp_model=gemma_mtp,
        mtp_disabled=False,
        mtp_model_explicit=False,
        autostart=True,
        startup_timeout_s=2.0,
        poll_interval_s=0.0,
        transport=httpx.MockTransport(lambda req: httpx.Response(200)),
    )
    argv = mgr_env.build_command()
    assert "-md" not in argv
    assert argv[argv.index("--spec-type") + 1] == "draft-mtp"
    assert argv[argv.index("--spec-draft-n-max") + 1] == "2"

    # Explicit CLI mismatch: fails cleanly before spawn
    mgr_exp = LlamaServerManager(
        llama_bin=exe,
        llama_model=shard1,
        llama_mtp_model=gemma_mtp,
        mtp_disabled=False,
        mtp_model_explicit=True,
        autostart=True,
        startup_timeout_s=2.0,
        poll_interval_s=0.0,
        transport=httpx.MockTransport(lambda req: httpx.Response(503)),
    )
    with pytest.raises(LlamaServerUnavailableError, match="architecture"):
        mgr_exp.start()


def test_split_gguf_missing_shard_2_raises_unavailable(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"bin")
    shard1 = _write_minimal_gguf(
        tmp_path / "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
        architecture="qwen4exp",
        ple_dim=128,
        nextn_layers=1,
        split_count=2,
    )
    spawned: list[list[str]] = []
    mgr = LlamaServerManager(
        llama_bin=exe,
        llama_model=shard1,
        autostart=True,
        startup_timeout_s=2.0,
        poll_interval_s=0.0,
        transport=httpx.MockTransport(lambda req: httpx.Response(503)),
        popen_factory=lambda argv, **kw: spawned.append(argv),
    )
    with pytest.raises(LlamaServerUnavailableError, match="00002-of-00002"):
        mgr.start()
    assert spawned == []


def test_resolve_hybrid_settings_builtin_mtp_overrides_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig

    monkeypatch.delenv("DICH_TRUYEN_LLAMA_MTP_MODEL", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DICH_TRUYEN_LLAMA_MTP_MODEL=C:/fake/mtp-gemma4.gguf\n", encoding="utf-8"
    )
    resolved = OrchestratorConfig.resolve_hybrid_settings(
        explicit_llama_mtp_model="builtin",
        env_file=env_file,
    )
    assert resolved["llama_mtp_model"] is None
    assert resolved["llama_mtp_disabled"] is False
    assert resolved["llama_mtp_model_explicit"] is True

    resolved_env = OrchestratorConfig.resolve_hybrid_settings(env_file=env_file)
    assert resolved_env["llama_mtp_model"] == "C:/fake/mtp-gemma4.gguf"
    assert resolved_env["llama_mtp_disabled"] is False
    assert resolved_env["llama_mtp_model_explicit"] is False


def test_gemma4_assistant_and_mtp_suffixes_accepted_while_cross_family_rejected(
    tmp_path: Path,
) -> None:
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"bin")
    gemma_model = _write_minimal_gguf(
        tmp_path / "gemma-4-26B-A4B.gguf",
        architecture="gemma4",
        ple_dim=0,
    )
    for mtp_name, mtp_arch in (
        ("mtp-assistant.gguf", "gemma4-assistant"),
        ("mtp-underscore.gguf", "gemma4_mtp"),
    ):
        mtp = _write_minimal_gguf(tmp_path / mtp_name, architecture=mtp_arch)
        mgr = LlamaServerManager(
            llama_bin=exe,
            llama_model=gemma_model,
            llama_mtp_model=mtp,
            mtp_model_explicit=True,
            n_cpu_moe=13,
        )
        argv = mgr.build_command()
        assert argv[argv.index("-md") + 1] == str(mtp)
        assert argv[argv.index("--spec-type") + 1] == "draft-mtp"

    # Cross-family qwen4 vs gemma4-assistant is still rejected when explicit, ignored when implicit
    qwen_model = _write_minimal_gguf(
        tmp_path / "qwen4.gguf",
        architecture="qwen4",
        ple_dim=0,
    )
    gemma_assist_mtp = _write_minimal_gguf(
        tmp_path / "mtp-gemma4-assistant.gguf", architecture="gemma4-assistant"
    )
    mgr_imp = LlamaServerManager(
        llama_bin=exe,
        llama_model=qwen_model,
        llama_mtp_model=gemma_assist_mtp,
        mtp_model_explicit=False,
        n_cpu_moe=13,
    )
    assert "-md" not in mgr_imp.build_command()
    assert "--spec-type" not in mgr_imp.build_command()

    mgr_exp = LlamaServerManager(
        llama_bin=exe,
        llama_model=qwen_model,
        llama_mtp_model=gemma_assist_mtp,
        mtp_model_explicit=True,
        n_cpu_moe=13,
    )
    with pytest.raises(LlamaServerUnavailableError, match="architecture"):
        mgr_exp.build_command()
