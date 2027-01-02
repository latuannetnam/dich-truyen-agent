from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import threading
import time
from typing import Any

from dich_truyen_agent.orchestrator.process import (
    WindowsJobObject,
    scrub_sensitive_text,
)
from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

_USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "thinking_tokens",
    "cache_read_tokens",
    "total_tokens",
)


def _close_pipe(pipe: Any) -> None:
    if pipe is not None:
        try:
            pipe.close()
        except Exception:
            pass


class AgyStreamSession:
    """Manages a warm `agy --input-format stream-json --output-format stream-json` worker process."""

    def __init__(
        self,
        *,
        argv: list[str],
        cwd: Path,
        log_dir: Path,
        model: str | None = None,
        default_timeout_seconds: float = 1800.0,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        proc_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.argv = list(argv)
        self.cwd = Path(cwd).resolve()
        self.log_dir = Path(log_dir).resolve()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.model = model
        self.default_timeout_seconds = default_timeout_seconds
        self.on_event = on_event
        self.turn_observer: Callable[[str, Any], None] | None = None

        ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
        self.stdout_path = self.log_dir / f"stream_{ts}_stdout.ndjson"
        self.stderr_path = self.log_dir / f"stream_{ts}_stderr.log"

        proc_env = os.environ.copy()
        proc_env["PYTHONUTF8"] = "1"

        self._job_object = (
            WindowsJobObject() if (os.name == "nt" and proc_factory is None) else None
        )
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "cwd": str(self.cwd),
            "env": proc_env,
            "shell": False,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True

        factory = proc_factory or subprocess.Popen
        try:
            self._proc = factory(self.argv, **popen_kwargs)
        except Exception:
            if self._job_object:
                self._job_object.close()
                self._job_object = None
            raise

        if self._job_object and hasattr(self._proc, "_handle"):
            assigned = self._job_object.assign_process(int(self._proc._handle))
            if not assigned and self._proc.poll() is None:
                self._job_object.terminate(1)
                self._job_object.close()
                self._job_object = None
                try:
                    self._proc.kill()
                except Exception:
                    pass
                try:
                    self._proc.wait(timeout=1.0)
                except Exception:
                    pass
                for pipe in (
                    getattr(self._proc, "stdin", None),
                    getattr(self._proc, "stdout", None),
                    getattr(self._proc, "stderr", None),
                ):
                    _close_pipe(pipe)
                raise OSError("AssignProcessToJobObject failed")

        self._line_queue: queue.Queue[str | None] = queue.Queue()
        self._stderr_lock = threading.Lock()
        self._stderr_tail = bytearray()
        self._cum_usage: dict[str, int] = {}
        self._cum_duration: float = 0.0
        self._closed = False
        self.conversation_id: str | None = None

        self._stdout_thread = threading.Thread(target=self._pump_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._pump_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def __enter__(self) -> AgyStreamSession:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _pump_stdout(self) -> None:
        try:
            stream = self._proc.stdout
            if stream is not None:
                with self.stdout_path.open("a", encoding="utf-8") as log_f:
                    for line in stream:
                        log_f.write(line)
                        log_f.flush()
                        self._line_queue.put(line)
        except Exception:
            pass
        finally:
            self._line_queue.put(None)

    def _pump_stderr(self) -> None:
        stream = self._proc.stderr
        if stream is None:
            return
        raw_stream = getattr(stream, "buffer", stream)
        use_read1 = hasattr(raw_stream, "read1")
        try:
            with self.stderr_path.open("ab") as err_f:
                while True:
                    if use_read1:
                        chunk = raw_stream.read1(4096)
                    elif hasattr(stream, "read"):
                        chunk = stream.read(4096)
                    else:
                        chunk = b""
                    if not chunk:
                        break
                    chunk_b = (
                        chunk.encode("utf-8", errors="replace")
                        if isinstance(chunk, str)
                        else chunk
                    )
                    err_f.write(chunk_b)
                    err_f.flush()
                    with self._stderr_lock:
                        self._stderr_tail.extend(chunk_b)
                        if len(self._stderr_tail) > 4096:
                            del self._stderr_tail[: len(self._stderr_tail) - 4096]
        except Exception:
            pass

    def _read_stderr_tail(self) -> str:
        with self._stderr_lock:
            raw = bytes(self._stderr_tail).decode("utf-8", errors="replace").strip()
        return scrub_sensitive_text(raw)

    def _close_finished_pipes(self) -> None:
        _close_pipe(getattr(self._proc, "stdin", None))
        if not self._stdout_thread.is_alive():
            _close_pipe(getattr(self._proc, "stdout", None))
        if not self._stderr_thread.is_alive():
            _close_pipe(getattr(self._proc, "stderr", None))

    def _emit_event(self, event: dict[str, Any]) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(event)
        except Exception:
            pass

    def _observe_turn(self, event: str, value: Any) -> None:
        if self.turn_observer is not None:
            try:
                self.turn_observer(event, value)
            except Exception:
                pass

    @staticmethod
    def _non_neg_int(val: Any) -> int:
        if val is None or isinstance(val, bool):
            return 0
        try:
            return max(0, int(val))
        except (TypeError, ValueError):
            return 0

    def _compute_turn_deltas(
        self, res: dict[str, Any]
    ) -> tuple[dict[str, int], dict[str, Any], float]:
        raw_usage = res.get("usage")
        cum_usage = raw_usage if isinstance(raw_usage, dict) else {}
        delta_usage: dict[str, int] = {}
        for key in _USAGE_KEYS:
            curr_v = int(cum_usage.get(key, 0) or 0)
            prev_v = int(self._cum_usage.get(key, 0) or 0)
            delta_usage[key] = max(0, curr_v - prev_v)
            self._cum_usage[key] = curr_v

        cum_dur = float(res.get("duration_seconds", 0.0) or 0.0)
        delta_dur = round(max(0.0, cum_dur - self._cum_duration), 3)
        self._cum_duration = cum_dur
        return delta_usage, dict(cum_usage), delta_dur

    def send_turn(
        self, prompt: str, *, timeout_seconds: float | None = None
    ) -> HarnessRunResult:
        """Send one prompt turn over stdin NDJSON and block until its `result` event."""
        if self.turn_observer is None:
            return self._send_turn(prompt, timeout_seconds=timeout_seconds)
        result = None
        try:
            result = self._send_turn(prompt, timeout_seconds=timeout_seconds)
            return result
        finally:
            self._observe_turn("finished", result)

    def _send_turn(
        self, prompt: str, *, timeout_seconds: float | None = None
    ) -> HarnessRunResult:
        if self._closed:
            raise RuntimeError("AgyStreamSession is already closed")

        effective_timeout = (
            self.default_timeout_seconds
            if timeout_seconds is None
            else float(timeout_seconds)
        )
        started_at = datetime.now(UTC)
        payload = json.dumps(
            {"event": "user", "message": {"content": prompt}},
            ensure_ascii=False,
        )
        if self.turn_observer is not None:
            # A benchmark must reserve this turn before any prompt bytes can leave.
            self.turn_observer("send", started_at)
        try:
            self._proc.stdin.write(payload + "\n")
            self._proc.stdin.flush()
        except Exception as exc:
            self.terminate()
            return HarnessRunResult(
                exit_code=1,
                started_at=started_at,
                ended_at=datetime.now(UTC),
                stdout_path=self.stdout_path,
                stderr_path=self.stderr_path,
                failure_detail=scrub_sensitive_text(
                    f"failed writing turn to stream stdin: {exc}"
                ),
                argv=self.argv,
            )

        step_count = 0
        llm_call_count = 0
        tool_call_count = 0
        last_context_tokens: int | None = None
        seen_done_steps: set[int] = set()
        deadline = time.monotonic() + effective_timeout

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.terminate()
                return HarnessRunResult(
                    exit_code=1,
                    timed_out=True,
                    started_at=started_at,
                    ended_at=datetime.now(UTC),
                    stdout_path=self.stdout_path,
                    stderr_path=self.stderr_path,
                    failure_detail=f"stream turn timed out after {effective_timeout:g}s",
                    argv=self.argv,
                )

            try:
                raw_line = self._line_queue.get(timeout=min(0.25, remaining))
            except queue.Empty:
                continue

            if raw_line is None:
                self.close()
                err_tail = self._read_stderr_tail()
                return HarnessRunResult(
                    exit_code=self._proc.poll() or 1,
                    started_at=started_at,
                    ended_at=datetime.now(UTC),
                    stdout_path=self.stdout_path,
                    stderr_path=self.stderr_path,
                    failure_detail=err_tail
                    or "stream stdout closed before result event",
                    argv=self.argv,
                )

            line_str = raw_line.strip()
            if not line_str:
                continue
            try:
                evt = json.loads(line_str)
            except json.JSONDecodeError:
                continue
            if not isinstance(evt, dict):
                continue

            etype = evt.get("event")
            if etype == "init":
                self.conversation_id = evt.get("conversation_id")
                self._emit_event(evt)
            elif etype == "step_update":
                raw_su = evt.get("step_update")
                su = raw_su if isinstance(raw_su, dict) else {}
                if su.get("state") == "DONE":
                    step_idx = su.get("step_index")
                    is_new_done = False
                    if isinstance(step_idx, int) and not isinstance(step_idx, bool):
                        if step_idx not in seen_done_steps:
                            seen_done_steps.add(step_idx)
                            step_count += 1
                            is_new_done = True
                    else:
                        step_count += 1
                        is_new_done = True
                    if is_new_done and su.get("step_type") == "agent_response":
                        llm_call_count += 1
                        su_usage = su.get("usage")
                        if isinstance(su_usage, dict):
                            u_in = self._non_neg_int(su_usage.get("input_tokens"))
                            u_cr = self._non_neg_int(su_usage.get("cache_read_tokens"))
                            u_out = self._non_neg_int(su_usage.get("output_tokens"))
                            if u_in > 0 or u_cr > 0:
                                last_context_tokens = u_in + u_cr + u_out
                    elif is_new_done and su.get("step_type") == "tool":
                        tool_call_count += 1
                self._emit_event(evt)
            elif etype == "result":
                raw_res = evt.get("result")
                res = raw_res if isinstance(raw_res, dict) else {}
                ended_at = datetime.now(UTC)
                self.conversation_id = (
                    res.get("conversation_id") or self.conversation_id
                )
                status = str(res.get("status", "ERROR"))
                self._observe_turn("raw_usage", res.get("usage"))
                delta_usage, cum_usage, delta_dur = self._compute_turn_deltas(res)

                raw_err_msg = res.get("error")
                scrubbed_err_msg = (
                    scrub_sensitive_text(str(raw_err_msg))
                    if raw_err_msg is not None
                    else None
                )
                exit_code = 0 if status == "SUCCESS" else 1
                detail_src: Any = scrubbed_err_msg
                if exit_code != 0 and not detail_src:
                    tail = self._read_stderr_tail()
                    if not tail:
                        time.sleep(0.02)
                        tail = self._read_stderr_tail()
                    detail_src = (
                        tail
                        or res.get("response")
                        or f"stream turn ended with status {status}"
                    )
                self._emit_event(evt)
                return HarnessRunResult(
                    exit_code=exit_code,
                    started_at=started_at,
                    ended_at=ended_at,
                    stdout_path=self.stdout_path,
                    stderr_path=self.stderr_path,
                    failure_detail=(
                        scrub_sensitive_text(str(detail_src)) if detail_src else None
                    ),
                    argv=self.argv,
                    data={
                        "conversation_id": self.conversation_id,
                        "status": status,
                        "usage": delta_usage,
                        "cumulative_usage": cum_usage,
                        "delta_duration_seconds": delta_dur,
                        "duration_seconds": delta_dur,
                        "step_count": step_count,
                        "llm_call_count": llm_call_count,
                        "tool_call_count": tool_call_count,
                        "context_tokens": last_context_tokens,
                        "model": self.model,
                        "error": scrubbed_err_msg,
                        "response": scrub_sensitive_text(
                            str(res.get("response") or "")
                        )[:16384],
                    },
                )

    def close(self) -> None:
        """Close stdin gracefully, wait for process exit, and reap stream pipes."""
        if self._closed:
            return
        self._closed = True
        _close_pipe(getattr(self._proc, "stdin", None))
        try:
            self._proc.wait(timeout=5.0)
        except Exception:
            self.terminate()
            return
        if self._job_object:
            self._job_object.close()
            self._job_object = None
        self._stdout_thread.join(timeout=2.0)
        self._stderr_thread.join(timeout=2.0)
        self._close_finished_pipes()

    def terminate(self) -> None:
        """Forcefully terminate the child process tree and reap stream pump threads."""
        self._closed = True
        _close_pipe(getattr(self._proc, "stdin", None))
        if self._job_object:
            self._job_object.terminate(1)
            self._job_object.close()
            self._job_object = None
            try:
                self._proc.wait(timeout=2.0)
            except Exception:
                pass
        elif os.name != "nt" and hasattr(self._proc, "pid"):
            pgid: int | None = None
            try:
                pgid = os.getpgid(self._proc.pid)
                os.killpg(pgid, signal.SIGTERM)
            except Exception:
                pgid = None
            try:
                self._proc.wait(timeout=2.0)
            except Exception:
                if pgid is not None:
                    try:
                        os.killpg(pgid, signal.SIGKILL)
                    except Exception:
                        pass
                try:
                    self._proc.kill()
                except Exception:
                    pass
                try:
                    self._proc.wait(timeout=1.0)
                except Exception:
                    pass
        else:
            try:
                self._proc.kill()
            except Exception:
                pass
            try:
                self._proc.wait(timeout=2.0)
            except Exception:
                pass
        self._stdout_thread.join(timeout=2.0)
        self._stderr_thread.join(timeout=2.0)
        self._close_finished_pipes()
