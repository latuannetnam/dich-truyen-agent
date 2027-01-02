"""Content-free usage accounting around the native production transports."""

from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
import hashlib
import queue
import threading
from typing import Any

from dich_truyen_agent.orchestrator.runners.agy import AgyRunner
from dich_truyen_agent.orchestrator.tracer import ActivityTracer, turn_usage_metadata

_REQUIRED = ("input_tokens", "output_tokens", "cache_read_tokens", "total_tokens")
_THINKING = "thinking_tokens"


def _count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value < 2**63 else None


def _usage(value: Any) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None
    counters = {}
    for key in _REQUIRED:
        count = _count(value.get(key))
        if count is None:
            return None
        counters[key] = count
    if counters["input_tokens"] + counters["output_tokens"] != counters["total_tokens"]:
        return None
    thinking = _count(value.get(_THINKING))
    if thinking is not None:
        if thinking > counters["output_tokens"]:
            return None
        counters[_THINKING] = thinking
    elif _THINKING in value and value[_THINKING] is not None:
        return None
    return counters


def reconcile(
    rows: Iterable[tuple[str, int, int, dict[str, int] | None]], expected: int
) -> int:
    seen = set()
    total = 0
    for run, sid, turn, usage in rows:
        key = run, sid, turn
        counters = _usage(usage)
        if key in seen or counters is None:
            raise ValueError("usage_unknown")
        seen.add(key)
        total += counters["total_tokens"]
    if _count(expected) is None or total != expected:
        raise ValueError("usage_unknown")
    return total


class NativeUsageLedger:
    """Queue private turn reservations and flush completed metadata on the main thread."""

    def __init__(self, tracer: ActivityTracer) -> None:
        self.tracer = tracer
        if (tracer.run_dir / "turns.jsonl").exists():
            raise ValueError("turn usage already exists for this run")
        self._metadata: ContextVar[dict] = ContextVar("v2133_turn_metadata", default={})
        self._completed: queue.SimpleQueue = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._next_session = 0
        self._pending: set[tuple[int, int]] = set()
        self._rows: list[dict] = []
        self._invalid = False

    @contextmanager
    def scope(self, **metadata):
        """Supply benchmark decision metadata for calls on the current worker."""
        token = self._metadata.set(
            {**self._metadata.get(), **turn_usage_metadata(metadata)}
        )
        try:
            yield
        finally:
            self._metadata.reset(token)

    def session(self) -> int:
        with self._lock:
            self._next_session += 1
            return self._next_session

    def reserve(self, sid, turn, started_at, *, phase, model, argv):
        settings = argv[argv.index("--settings") + 1] if "--settings" in argv else ""
        row = {
            **turn_usage_metadata(
                {
                    "phase": phase,
                    "model": model,
                    "category": "production",
                    "config_sha256": hashlib.sha256(settings.encode()).hexdigest(),
                    "reason": "unknown",
                    **self._metadata.get(),
                }
            ),
            "session": sid,
            "turn": turn,
            "started_at": started_at.isoformat(),
        }
        with self._lock:
            self._pending.add((sid, turn))
        return row

    def invalidate(self) -> None:
        with self._lock:
            self._invalid = True

    def discard_unsent(self, row):
        with self._lock:
            self._pending.remove((row["session"], row["turn"]))

    def finish(self, row, result, usage, **metrics):
        if result is None:
            status = "unknown"
            end = datetime.now(UTC)
        else:
            status = (
                "timeout"
                if result.timed_out
                else "cancelled"
                if result.cancelled
                else "success"
                if result.exit_code == 0
                else "failed"
            )
            end = result.ended_at
        if status in {"timeout", "cancelled"}:
            usage = None
        row.update(
            usage=usage,
            usage_unknown=usage is None,
            status=status,
            wall_seconds=max(
                0, (end - datetime.fromisoformat(row["started_at"])).total_seconds()
            ),
            **metrics,
        )
        with self._lock:
            self._completed.put(row)
            self._pending.remove((row["session"], row["turn"]))

    def flush(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("turn usage must be persisted by the main thread")
        while True:
            try:
                row = self._completed.get_nowait()
            except queue.Empty:
                return
            try:
                self.tracer.record_native_turn(row)
            except Exception:
                self.invalidate()
                raise
            self._rows.append(row)

    def reconcile(self, expected: Mapping[str, int]) -> int:
        """Check observed production counters against independently recorded summary."""
        self.flush()
        with self._lock:
            if self._invalid or self._pending or not self._completed.empty():
                raise ValueError("usage_unknown")
        rows = [row for row in self._rows if row.get("category") == "production"]
        total = reconcile(
            (
                (self.tracer.summary.run_id, row["session"], row["turn"], row["usage"])
                for row in rows
            ),
            expected.get("total_tokens"),
        )
        for key in _REQUIRED:
            value = expected.get(key)
            if _count(value) is None or sum(row["usage"][key] for row in rows) != value:
                raise ValueError("usage_unknown")
        if all(_THINKING in row["usage"] for row in rows) and _THINKING in expected:
            if (
                _count(expected[_THINKING]) is None
                or sum(row["usage"][_THINKING] for row in rows) != expected[_THINKING]
            ):
                raise ValueError("usage_unknown")
        return total


class _StreamObserver:
    def __init__(self, ledger, model, callback):
        self.ledger = ledger
        self.model = model
        self.callback = callback
        self.sid = ledger.session()
        self.turn = 0
        self.row = None
        self.previous = dict.fromkeys((*_REQUIRED, _THINKING), 0)
        self.cumulative = None
        self.steps = set()
        self.agent_steps = set()
        self.tool_steps = set()
        self.first_cache = None
        self.last_context = None

    def receive_event(self, event):
        try:
            if self.row is not None and event.get("event") == "step_update":
                self.step(event.get("step_update"))
        finally:
            if self.callback is not None:
                self.callback(event)

    def step(self, step):
        if not isinstance(step, dict) or step.get("state") != "DONE":
            return
        index = _count(step.get("step_index"))
        if index is None or index in self.steps:
            return
        self.steps.add(index)
        if step.get("step_type") == "tool":
            self.tool_steps.add(index)
        if step.get("step_type") != "agent_response":
            return
        self.agent_steps.add(index)
        usage = step.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        cached = _count(usage.get("cache_read_tokens"))
        if len(self.agent_steps) == 1:
            self.first_cache = cached
        inp = _count(usage.get("input_tokens"))
        out = _count(usage.get("output_tokens"))
        self.last_context = (
            _count(inp + cached + out)
            if inp is not None
            and cached is not None
            and out is not None
            and inp + cached > 0
            else None
        )

    def observe(self, event, value):
        if event == "send":
            self.turn += 1
            try:
                self.row = self.ledger.reserve(
                    self.sid,
                    self.turn,
                    value,
                    phase="translate",
                    model=self.model,
                    argv=self.session.argv,
                )
            except Exception:
                self.ledger.invalidate()
                raise
            self.steps.clear()
            self.agent_steps.clear()
            self.tool_steps.clear()
            self.first_cache = None
            self.last_context = None
            self.cumulative = None
        elif event == "raw_usage":
            self.cumulative = _usage(value)
        elif event == "finished" and self.row is not None:
            delta = self.checked_delta(value)
            self.ledger.finish(
                self.row,
                value,
                delta,
                llm_calls=len(self.agent_steps),
                tool_calls=len(self.tool_steps),
                first_cache_read_tokens=self.first_cache,
                context_tokens=self.last_context,
            )
            self.row = None

    def checked_delta(self, result):
        current, previous = self.cumulative, self.previous
        self.previous = None
        if current is None or previous is None or result is None:
            return None
        if any(
            current[key] < previous[key] for key in current.keys() & previous.keys()
        ):
            return None
        delta = {
            key: current[key] - previous[key]
            for key in current.keys() & previous.keys()
        }
        native = result.data.get("usage")
        if not isinstance(native, dict) or any(
            native.get(key) != val for key, val in delta.items()
        ):
            return None
        if _usage(delta) is None:
            return None
        self.previous = current
        return delta


class ObservedAgyRunner(AgyRunner):
    """Use the production native transports, with benchmark-specific accounting."""

    def __init__(self, *, ledger: NativeUsageLedger, **kwargs):
        super().__init__(**kwargs)
        self.ledger = ledger
        self._one_shot: ContextVar[Any] = ContextVar("v2133_one_shot", default=None)
        native_process_runner = self.process_runner

        def observe_dispatch(argv, **process_kwargs):
            dispatch = self._one_shot.get()
            if dispatch is None:
                return native_process_runner(argv, **process_kwargs)
            dispatch["row"] = self.ledger.reserve(
                self.ledger.session(),
                1,
                datetime.now(UTC),
                phase=dispatch["phase"],
                model=dispatch["model"],
                argv=argv,
            )
            result = native_process_runner(argv, **process_kwargs)
            if (result.failure_detail or "").startswith("failed to start process:"):
                self.ledger.discard_unsent(dispatch.pop("row"))
            return result

        self.process_runner = observe_dispatch

    def open_translation_session(self, *, on_event=None, model=None, **kwargs):
        observer = _StreamObserver(self.ledger, model, on_event)
        session = super().open_translation_session(
            model=model, on_event=observer.receive_event, **kwargs
        )
        observer.session = session
        session.turn_observer = observer.observe
        return session

    def run_phase(self, *, phase, model=None, **kwargs):
        dispatch = {"phase": phase, "model": model}
        token = self._one_shot.set(dispatch)
        result = None
        try:
            result = super().run_phase(phase=phase, model=model, **kwargs)
            return result
        finally:
            self._one_shot.reset(token)
            if "row" in dispatch:
                usage = _usage(result.data.get("usage")) if result is not None else None
                self.ledger.finish(dispatch["row"], result, usage)
