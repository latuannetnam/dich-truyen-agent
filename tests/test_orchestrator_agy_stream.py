from __future__ import annotations

import io
import json
from pathlib import Path
import sys
from unittest.mock import MagicMock

import pytest

from dich_truyen_agent.orchestrator.runners import AgyStreamSession
from dich_truyen_agent.orchestrator.runners.agy import (
    AgyRunner,
    build_phase_settings_json,
)


def test_build_phase_settings_json_locks_credits_and_commands(tmp_path: Path) -> None:
    proj = tmp_path
    ws = proj / "books" / "my-novel"
    ws.mkdir(parents=True)

    raw_json = build_phase_settings_json(
        phase="chapter_translation",
        project_root=proj,
        workspace=ws,
        run_id="run-123",
    )
    cfg = json.loads(raw_json)
    assert cfg["useG1Credits"] is False
    assert cfg["agentMode"] == "accept-edits"
    assert cfg["toolPermission"] == "request-review"
    assert cfg["allowNonWorkspaceAccess"] is False
    assert "command(*)" in cfg["permissions"]["deny"]
    assert "mcp(*)" in cfg["permissions"]["deny"]
    assert "read_url(*)" in cfg["permissions"]["deny"]
    assert "execute_url(*)" in cfg["permissions"]["deny"]
    assert "read_file(books/my-novel/)" in cfg["permissions"]["allow"]
    assert (
        "write_file(books/my-novel/reports/runs/run-123/staging/)"
        in cfg["permissions"]["allow"]
    )
    assert "write_file(books/my-novel/translations/)" in cfg["permissions"]["deny"]
    assert "write_file(books/my-novel/book.yaml)" in cfg["permissions"]["deny"]
    assert "write_file(books/my-novel/chapters.yaml)" in cfg["permissions"]["deny"]
    assert "write_file(books/my-novel/state.yaml)" in cfg["permissions"]["deny"]
    assert "write_file(books/my-novel/glossary.yaml)" in cfg["permissions"]["deny"]

    meta_cfg = json.loads(
        build_phase_settings_json(
            phase="metadata_translation",
            project_root=proj,
            workspace=ws,
            run_id="run-123",
        )
    )
    assert meta_cfg["useG1Credits"] is False
    assert "read_file(books/my-novel/)" in meta_cfg["permissions"]["allow"]
    assert "write_file(books/my-novel/book.yaml)" in meta_cfg["permissions"]["allow"]
    assert "command(*)" in meta_cfg["permissions"]["deny"]
    assert "write_file(books/my-novel/chapters.yaml)" in meta_cfg["permissions"]["deny"]
    assert "write_file(books/my-novel/state.yaml)" in meta_cfg["permissions"]["deny"]

    repair_cfg = json.loads(
        build_phase_settings_json(
            phase="profile_repair",
            project_root=proj,
            workspace=ws,
            run_id="run-123",
        )
    )
    assert repair_cfg["useG1Credits"] is False
    assert "read_file(books/my-novel/)" in repair_cfg["permissions"]["allow"]
    assert "read_file(templates/crawl_profiles/)" in repair_cfg["permissions"]["allow"]
    assert "read_url(*)" in repair_cfg["permissions"]["allow"]
    assert (
        "write_file(books/my-novel/reports/runs/run-123/)"
        in repair_cfg["permissions"]["allow"]
    )
    assert "command(*)" in repair_cfg["permissions"]["deny"]
    assert "mcp(*)" in repair_cfg["permissions"]["deny"]
    assert "execute_url(*)" in repair_cfg["permissions"]["deny"]


def test_stream_session_computes_delta_usage_across_turns(tmp_path: Path) -> None:
    turn_lines = [
        json.dumps(
            {
                "event": "init",
                "conversation_id": "conv-1",
                "init": {"cwd": str(tmp_path)},
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 0,
                    "state": "DONE",
                    "step_type": "user_input",
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "view_file",
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-1",
                    "status": "SUCCESS",
                    "response": '{"status":"success"}',
                    "duration_seconds": 12.5,
                    "num_turns": 1,
                    "usage": {
                        "input_tokens": 5000,
                        "output_tokens": 3000,
                        "thinking_tokens": 800,
                        "cache_read_tokens": 0,
                        "total_tokens": 8000,
                    },
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "user_input",
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-1",
                    "status": "SUCCESS",
                    "response": '{"status":"success"}',
                    "duration_seconds": 22.0,
                    "num_turns": 2,
                    "usage": {
                        "input_tokens": 7500,
                        "output_tokens": 6200,
                        "thinking_tokens": 1500,
                        "cache_read_tokens": 4500,
                        "total_tokens": 13700,
                    },
                },
            }
        )
        + "\n",
    ]

    fake_proc = MagicMock()
    fake_proc.stdin = io.StringIO()
    fake_proc.stdout = io.StringIO("".join(turn_lines))
    fake_proc.stderr = io.BytesIO(b"")
    fake_proc.poll.return_value = None
    fake_proc.wait.return_value = 0

    events_seen: list[dict] = []
    session = AgyStreamSession(
        argv=["agy", "--input-format", "stream-json", "--output-format", "stream-json"],
        cwd=tmp_path,
        log_dir=tmp_path / "logs",
        model="gemini-4-hydrogen-low",
        on_event=events_seen.append,
        proc_factory=lambda *a, **kw: fake_proc,
    )
    res1 = session.send_turn("Translate ch 1", timeout_seconds=60)
    assert res1.exit_code == 0
    assert res1.data["conversation_id"] == "conv-1"
    assert res1.data["usage"]["input_tokens"] == 5000
    assert res1.data["usage"]["output_tokens"] == 3000
    assert res1.data["delta_duration_seconds"] == 12.5
    assert res1.data["step_count"] == 2

    res2 = session.send_turn("Translate ch 2", timeout_seconds=60)
    assert res2.exit_code == 0
    assert res2.data["usage"]["input_tokens"] == 2500
    assert res2.data["usage"]["output_tokens"] == 3200
    assert res2.data["usage"]["thinking_tokens"] == 700
    assert res2.data["usage"]["cache_read_tokens"] == 4500
    assert res2.data["usage"]["total_tokens"] == 5700
    assert res2.data["delta_duration_seconds"] == 9.5
    assert res2.data["step_count"] == 1
    assert len(events_seen) >= 3
    session.close()


def test_stream_session_tracks_llm_call_count_and_last_context_tokens(
    tmp_path: Path,
) -> None:
    turn_lines = [
        json.dumps({"event": "init", "conversation_id": "conv-ctx"}) + "\n",
        # Turn 1: 3 agent_response calls (44.6k final context)
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 0,
                    "state": "DONE",
                    "step_type": "user_input",
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "usage": {
                        "input_tokens": 29_748,
                        "cache_read_tokens": 0,
                        "output_tokens": 329,
                    },
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "read_file",
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "usage": {
                        "input_tokens": 9_235,
                        "cache_read_tokens": 29_749,
                        "output_tokens": 5_364,
                    },
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 4,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "usage": {
                        "input_tokens": 5_523,
                        "cache_read_tokens": 38_985,
                        "output_tokens": 164,
                    },
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-ctx",
                    "status": "SUCCESS",
                    "response": '{"status":"success"}',
                    "duration_seconds": 40.0,
                    "usage": {
                        "input_tokens": 44_506,
                        "cache_read_tokens": 68_734,
                        "output_tokens": 5_857,
                    },
                },
            }
        )
        + "\n",
        # Turn 2: 2 agent_response calls on warm turn (52.5k final context)
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 5,
                    "state": "DONE",
                    "step_type": "user_input",
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 6,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "usage": {
                        "input_tokens": 1_500,
                        "cache_read_tokens": 45_000,
                        "output_tokens": 200,
                    },
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 7,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "usage": {
                        "input_tokens": 2_000,
                        "cache_read_tokens": 50_000,
                        "output_tokens": 500,
                    },
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-ctx",
                    "status": "SUCCESS",
                    "response": '{"status":"success"}',
                    "duration_seconds": 70.0,
                    "usage": {
                        "input_tokens": 48_006,
                        "cache_read_tokens": 163_734,
                        "output_tokens": 6_557,
                    },
                },
            }
        )
        + "\n",
    ]

    fake_proc = MagicMock()
    fake_proc.stdin = io.StringIO()
    fake_proc.stdout = io.StringIO("".join(turn_lines))
    fake_proc.stderr = io.BytesIO(b"")
    fake_proc.poll.return_value = None
    fake_proc.wait.return_value = 0

    session = AgyStreamSession(
        argv=["agy", "--input-format", "stream-json", "--output-format", "stream-json"],
        cwd=tmp_path,
        log_dir=tmp_path / "logs",
        model="gemini-4-hydrogen-medium",
        proc_factory=lambda *a, **kw: fake_proc,
    )
    res1 = session.send_turn("Turn 1", timeout_seconds=60)
    assert res1.data["llm_call_count"] == 3
    assert res1.data["context_tokens"] == 5_523 + 38_985 + 164

    res2 = session.send_turn("Turn 2", timeout_seconds=60)
    assert res2.data["llm_call_count"] == 2
    assert res2.data["context_tokens"] == 2_000 + 50_000 + 500
    session.close()


def test_agy_runner_builds_hardened_command(tmp_path: Path) -> None:
    runner = AgyRunner(executable="agy", available_models=["gemini-4-hydrogen-low"])
    cmd = runner.build_command(
        "ag_translator",
        "Translate chapter 1",
        "gemini-4-hydrogen-low",
        1800,
        settings_json='{"useG1Credits":false}',
    )
    assert "--mode" in cmd and cmd[cmd.index("--mode") + 1] == "accept-edits"
    assert "--disable-slash-commands" in cmd
    assert (
        "--settings" in cmd
        and cmd[cmd.index("--settings") + 1] == '{"useG1Credits":false}'
    )
    assert "--dangerously-skip-permissions" not in cmd


def test_agy_runner_open_translation_session_uses_project_root_and_stream_json(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "test"\n', encoding="utf-8"
    )
    ws = tmp_path / "books" / "my-novel"
    ws.mkdir(parents=True)

    captured: dict[str, object] = {}
    fake_proc = MagicMock()
    fake_proc.stdin = io.StringIO()
    fake_proc.stdout = io.StringIO("")
    fake_proc.stderr = io.BytesIO(b"")
    fake_proc.poll.return_value = 0
    fake_proc.wait.return_value = 0

    def fake_factory(argv, **kwargs):
        captured["argv"] = list(argv)
        captured["cwd"] = kwargs.get("cwd")
        return fake_proc

    runner = AgyRunner(executable="agy", available_models=["gemini-4-hydrogen-low"])
    session = runner.open_translation_session(
        workspace=ws,
        model="gemini-4-hydrogen-low",
        run_id="run-xyz",
        proc_factory=fake_factory,
    )
    try:
        argv = captured["argv"]
        assert isinstance(argv, list)
        assert Path(str(captured["cwd"])).resolve() == tmp_path.resolve()
        assert argv[0] == "agy"
        assert argv[argv.index("--model") + 1] == "gemini-4-hydrogen-low"
        assert argv[argv.index("--mode") + 1] == "accept-edits"
        assert "--disable-slash-commands" in argv
        assert argv[argv.index("--input-format") + 1] == "stream-json"
        assert argv[argv.index("--output-format") + 1] == "stream-json"
        assert "--json-schema" not in argv
        assert "--agent" not in argv
        assert "--dangerously-skip-permissions" not in argv
        settings = json.loads(argv[argv.index("--settings") + 1])
        assert settings["useG1Credits"] is False
        assert (
            "write_file(books/my-novel/reports/runs/run-xyz/staging/)"
            in settings["permissions"]["allow"]
        )
    finally:
        session.close()


def test_stream_session_real_subprocess_multiturn_and_close(tmp_path: Path) -> None:
    script = (
        "import json, sys\n"
        "print(json.dumps({'event': 'init', 'conversation_id': 'real-conv'}), flush=True)\n"
        "for idx, line in enumerate(sys.stdin, start=1):\n"
        "    if not line.strip():\n"
        "        continue\n"
        "    print(json.dumps({'event': 'step_update', 'step_update': {'step_index': idx, 'state': 'DONE'}}), flush=True)\n"
        "    print(json.dumps({'event': 'result', 'result': {'conversation_id': 'real-conv', 'status': 'SUCCESS', 'duration_seconds': idx * 2.0, 'usage': {'input_tokens': idx * 100, 'output_tokens': idx * 50, 'thinking_tokens': idx * 10, 'cache_read_tokens': (idx - 1) * 80, 'total_tokens': idx * 150}}}), flush=True)\n"
    )
    session = AgyStreamSession(
        argv=[sys.executable, "-c", script],
        cwd=tmp_path,
        log_dir=tmp_path / "logs",
        model="gemini-4-hydrogen-low",
    )
    try:
        r1 = session.send_turn("Turn 1", timeout_seconds=10)
        assert r1.exit_code == 0
        assert r1.data["usage"]["input_tokens"] == 100
        assert r1.data["delta_duration_seconds"] == 2.0

        r2 = session.send_turn("Turn 2", timeout_seconds=10)
        assert r2.exit_code == 0
        assert r2.data["usage"]["input_tokens"] == 100
        assert r2.data["usage"]["cache_read_tokens"] == 80
        assert r2.data["delta_duration_seconds"] == 2.0
        assert session.stdout_path.is_file()
    finally:
        session.close()

    with pytest.raises(RuntimeError, match="already closed"):
        session.send_turn("Turn 3", timeout_seconds=1)


def test_stream_session_real_subprocess_timeout_terminates_cleanly(
    tmp_path: Path,
) -> None:
    script = "import sys, time\nsys.stdin.readline()\ntime.sleep(10)\n"
    session = AgyStreamSession(
        argv=[sys.executable, "-c", script],
        cwd=tmp_path,
        log_dir=tmp_path / "logs",
        model="gemini-4-hydrogen-low",
    )
    res = session.send_turn("Hang forever", timeout_seconds=0.3)
    assert res.timed_out is True
    assert res.exit_code == 1
    assert "timed out" in (res.failure_detail or "")
    with pytest.raises(RuntimeError, match="already closed"):
        session.send_turn("After timeout", timeout_seconds=1)


def test_stream_session_eof_and_error_scrub_secrets(tmp_path: Path) -> None:
    eof_script = (
        "import sys\n"
        "sys.stdin.readline()\n"
        "sys.stderr.write('Bearer sk-secret1234567890123456 fatal\\n')\n"
        "sys.stderr.flush()\n"
        "sys.exit(2)\n"
    )
    s_eof = AgyStreamSession(
        argv=[sys.executable, "-c", eof_script],
        cwd=tmp_path,
        log_dir=tmp_path / "logs_eof",
    )
    eof_res = s_eof.send_turn("Fail early", timeout_seconds=5)
    assert eof_res.exit_code == 2
    assert eof_res.failure_detail is not None
    assert "sk-secret1234567890123456" not in eof_res.failure_detail
    assert "[REDACTED]" in eof_res.failure_detail

    fake_proc = MagicMock()
    fake_proc.stdin = io.StringIO()
    fake_proc.stdout = io.StringIO(
        json.dumps(
            {
                "event": "result",
                "result": {
                    "status": "ERROR",
                    "error": "HTTP 429 RESOURCE_EXHAUSTED with Bearer sk-secret9876543210987654",
                    "duration_seconds": 1.0,
                    "usage": {},
                },
            }
        )
        + "\n"
    )
    fake_proc.stderr = io.BytesIO(b"")
    fake_proc.poll.return_value = None
    fake_proc.wait.return_value = 0

    s_err = AgyStreamSession(
        argv=["agy"],
        cwd=tmp_path,
        log_dir=tmp_path / "logs_err",
        proc_factory=lambda *a, **kw: fake_proc,
    )
    err_res = s_err.send_turn("Quota hit", timeout_seconds=5)
    assert err_res.exit_code == 1
    assert err_res.failure_detail is not None
    assert "sk-secret9876543210987654" not in err_res.failure_detail
    assert "[REDACTED]" in err_res.failure_detail
    assert "sk-secret9876543210987654" not in (err_res.data.get("error") or "")
    assert "[REDACTED]" in (err_res.data.get("error") or "")
    assert err_res.data["status"] == "ERROR"
    s_err.close()


def test_stream_session_warm_error_captures_small_stderr_without_eof(
    tmp_path: Path,
) -> None:
    warm_script = (
        "import json, sys\n"
        "for idx, line in enumerate(sys.stdin, start=1):\n"
        "    if not line.strip():\n"
        "        continue\n"
        "    if idx == 1:\n"
        "        sys.stderr.write('HTTP 429 RESOURCE_EXHAUSTED Bearer sk-warmstderr1234567890\\n')\n"
        "        sys.stderr.flush()\n"
        "        print(json.dumps({'event': 'result', 'result': {'status': 'ERROR', 'duration_seconds': 0.5, 'usage': {}}}), flush=True)\n"
        "    else:\n"
        "        print(json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'duration_seconds': 1.0, 'usage': {'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15}}}), flush=True)\n"
    )
    session = AgyStreamSession(
        argv=[sys.executable, "-c", warm_script],
        cwd=tmp_path,
        log_dir=tmp_path / "logs_warm_err",
        model="gemini-4-hydrogen-low",
    )
    try:
        r1 = session.send_turn("Turn 1 fails with stderr", timeout_seconds=5)
        assert r1.exit_code == 1
        assert r1.failure_detail is not None
        assert "429 RESOURCE_EXHAUSTED" in r1.failure_detail
        assert "sk-warmstderr1234567890" not in r1.failure_detail
        assert "[REDACTED]" in r1.failure_detail

        stderr_text = session.stderr_path.read_text(encoding="utf-8")
        assert "429 RESOURCE_EXHAUSTED" in stderr_text

        r2 = session.send_turn("Turn 2 still warm", timeout_seconds=5)
        assert r2.exit_code == 0
        assert r2.data["usage"]["input_tokens"] == 10
    finally:
        session.close()


def test_stream_session_ignores_non_dict_json_stdout_lines(tmp_path: Path) -> None:
    lines = [
        "123\n",
        "[]\n",
        '"just a string"\n',
        "null\n",
        json.dumps(
            {
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "duration_seconds": 1.2,
                    "usage": {
                        "input_tokens": 42,
                        "output_tokens": 8,
                        "total_tokens": 50,
                    },
                },
            }
        )
        + "\n",
    ]
    fake_proc = MagicMock()
    fake_proc.stdin = io.StringIO()
    fake_proc.stdout = io.StringIO("".join(lines))
    fake_proc.stderr = io.BytesIO(b"")
    fake_proc.poll.return_value = None
    fake_proc.wait.return_value = 0

    session = AgyStreamSession(
        argv=["agy"],
        cwd=tmp_path,
        log_dir=tmp_path / "logs_nondict",
        proc_factory=lambda *a, **kw: fake_proc,
    )
    try:
        res = session.send_turn("Ignore non-dict json", timeout_seconds=5)
        assert res.exit_code == 0
        assert res.data["usage"]["input_tokens"] == 42
    finally:
        session.close()


def test_stream_session_stdin_write_failure_scrubs_secrets(tmp_path: Path) -> None:
    broken_stdin = MagicMock()
    broken_stdin.write.side_effect = OSError("Bearer sk-stdinsecret1234567890")
    fake_proc = MagicMock()
    fake_proc.stdin = broken_stdin
    fake_proc.stdout = io.StringIO("")
    fake_proc.stderr = io.BytesIO(b"")
    fake_proc.poll.return_value = 1
    fake_proc.wait.return_value = 1

    session = AgyStreamSession(
        argv=["agy"],
        cwd=tmp_path,
        log_dir=tmp_path / "logs_stdin_err",
        proc_factory=lambda *a, **kw: fake_proc,
    )
    res = session.send_turn("Write fails", timeout_seconds=5)
    assert res.exit_code == 1
    assert res.failure_detail is not None
    assert "sk-stdinsecret1234567890" not in res.failure_detail
    assert "[REDACTED]" in res.failure_detail
    assert fake_proc.stdin.close.called
    assert fake_proc.stdout.closed
    assert fake_proc.stderr.closed


def test_stream_session_assign_job_object_failure_cleans_proc_and_pipes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dich_truyen_agent.orchestrator.runners.agy_stream as agy_stream_mod

    fake_job = MagicMock()
    fake_job.assign_process.return_value = False

    fake_proc = MagicMock()
    fake_proc._handle = 12345
    fake_proc.poll.return_value = None
    fake_proc.stdin = MagicMock()
    fake_proc.stdout = MagicMock()
    fake_proc.stderr = MagicMock()

    monkeypatch.setattr(agy_stream_mod.os, "name", "nt")
    monkeypatch.setattr(agy_stream_mod, "WindowsJobObject", lambda: fake_job)
    monkeypatch.setattr(agy_stream_mod.subprocess, "Popen", lambda *a, **kw: fake_proc)

    with pytest.raises(OSError, match="AssignProcessToJobObject failed"):
        AgyStreamSession(
            argv=["agy"],
            cwd=tmp_path,
            log_dir=tmp_path / "logs_job_fail",
        )

    fake_job.terminate.assert_called_once_with(1)
    fake_job.close.assert_called_once()
    fake_proc.kill.assert_called_once()
    fake_proc.wait.assert_called_once()
    fake_proc.stdin.close.assert_called_once()
    fake_proc.stdout.close.assert_called_once()
    fake_proc.stderr.close.assert_called_once()


def test_stream_session_posix_terminate_escalates_to_sigkill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import signal
    import subprocess
    import dich_truyen_agent.orchestrator.runners.agy_stream as agy_stream_mod

    fake_proc = MagicMock()
    fake_proc.pid = 4242
    fake_proc.stdin = io.StringIO()
    fake_proc.stdout = io.StringIO("")
    fake_proc.stderr = io.BytesIO(b"")
    fake_proc.wait.side_effect = [
        subprocess.TimeoutExpired(cmd="agy", timeout=2.0),
        0,
    ]

    session = AgyStreamSession(
        argv=["agy"],
        cwd=tmp_path,
        log_dir=tmp_path / "logs_posix_term",
        proc_factory=lambda *a, **kw: fake_proc,
    )

    signals_sent: list[tuple[int, int]] = []
    monkeypatch.setattr(agy_stream_mod.os, "name", "posix")
    monkeypatch.setattr(
        agy_stream_mod.os, "getpgid", lambda pid: 9000 + pid, raising=False
    )
    monkeypatch.setattr(
        agy_stream_mod.os,
        "killpg",
        lambda pgid, sig: signals_sent.append((pgid, sig)),
        raising=False,
    )
    monkeypatch.setattr(agy_stream_mod.signal, "SIGKILL", 9, raising=False)

    session.terminate()

    assert signals_sent == [
        (13242, signal.SIGTERM),
        (13242, 9),
    ]
    assert fake_proc.stdin.closed
    assert fake_proc.stdout.closed
    assert fake_proc.stderr.closed


def test_stream_session_preserves_response_up_to_16384_chars(tmp_path: Path) -> None:
    payload_obj = {
        "status": "success",
        "patches": [{"line": i, "text": "x" * 100} for i in range(45)],
    }
    raw_json = json.dumps(payload_obj)
    pad_needed = 6_000 - len(raw_json)
    assert pad_needed > 0
    payload_obj["pad"] = "a" * (pad_needed - len(', "pad": ""'))
    response_6k = json.dumps(payload_obj)
    assert len(response_6k) == 6_000

    response_20k = "z" * 20_000
    turn_lines = [
        json.dumps({"event": "init", "conversation_id": "conv-buf"}) + "\n",
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-buf",
                    "status": "SUCCESS",
                    "response": response_6k,
                    "duration_seconds": 1.0,
                    "usage": {"input_tokens": 100, "output_tokens": 50},
                },
            }
        )
        + "\n",
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "conv-buf",
                    "status": "SUCCESS",
                    "response": response_20k,
                    "duration_seconds": 2.0,
                    "usage": {"input_tokens": 200, "output_tokens": 100},
                },
            }
        )
        + "\n",
    ]

    fake_proc = MagicMock()
    fake_proc.stdin = io.StringIO()
    fake_proc.stdout = io.StringIO("".join(turn_lines))
    fake_proc.stderr = io.BytesIO(b"")
    fake_proc.poll.return_value = None
    fake_proc.wait.return_value = 0

    session = AgyStreamSession(
        argv=["agy", "--input-format", "stream-json", "--output-format", "stream-json"],
        cwd=tmp_path,
        log_dir=tmp_path / "logs_buf",
        proc_factory=lambda *a, **kw: fake_proc,
    )
    try:
        res1 = session.send_turn("Turn 1", timeout_seconds=10)
        assert res1.exit_code == 0
        assert len(res1.data["response"]) == 6_000
        assert res1.data["response"] == response_6k

        res2 = session.send_turn("Turn 2", timeout_seconds=10)
        assert res2.exit_code == 0
        assert len(res2.data["response"]) == 16_384
    finally:
        session.close()
