from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import io
import json
from unittest.mock import MagicMock

import pytest

from dich_truyen_agent.orchestrator.models import RunSummary
from dich_truyen_agent.orchestrator.process import ProcessResult
from dich_truyen_agent.orchestrator.runners.agy import AgyRunner
from dich_truyen_agent.orchestrator.tracer import ActivityTracer
from tools.hybrid_benchmark.v2133.usage import (
    NativeUsageLedger,
    ObservedAgyRunner,
    reconcile,
)


def _usage(input_tokens, output_tokens, cache_read_tokens, **extra):
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "total_tokens": input_tokens + output_tokens,
        **extra,
    }


def test_thinking_not_counted_twice():
    usage = _usage(80, 20, 30000, thinking_tokens=17)
    assert reconcile([("r", 1, 1, usage)], 100) == 100
    for rows in [[("r", 1, 1, None)], [("r", 1, 1, usage)] * 2]:
        with pytest.raises(ValueError, match="usage_unknown"):
            reconcile(rows, 100)


@pytest.mark.parametrize(
    "override",
    [
        {"input_tokens": True},
        {"input_tokens": "80"},
        {"output_tokens": -1},
        {"cache_read_tokens": None},
        {"total_tokens": 117},
        {"thinking_tokens": 21},
    ],
)
def test_invalid_usage_cannot_reconcile(override):
    usage = _usage(80, 20, 30000)
    usage.update(override)
    with pytest.raises(ValueError, match="usage_unknown"):
        reconcile([("r", 1, 1, usage)], 100)


def _tracer(tmp_path):
    summary = RunSummary(
        run_id="test-run",
        status="running",
        start_at="crawl",
        stop_after="export",
        selected_span=("crawl", "export"),
        current_phase="crawl",
        requested_formats=["epub"],
    )
    return ActivityTracer(tmp_path / "run", summary)


def _process(events):
    process = MagicMock()
    process.stdin = io.StringIO()
    process.stdout = io.StringIO("".join(json.dumps(event) + "\n" for event in events))
    process.stderr = io.BytesIO()
    process.poll.return_value = 1
    return lambda *args, **kwargs: process


def _step(index, step_type, **usage):
    return dict(
        event="step_update",
        step_update=dict(
            step_index=index,
            state="DONE",
            step_type=step_type,
            usage=usage,
            payload="private tool payload",
        ),
    )


def _result(status="SUCCESS", **usage):
    return dict(
        event="result",
        result=dict(
            status=status,
            usage=usage,
            conversation_id="native-conversation-id",
            response="private response Bearer ABCDEFGHIJKLMNOP",
        ),
    )


def _read(tracer):
    return [
        json.loads(line)
        for line in (tracer.run_dir / "turns.jsonl").read_text().splitlines()
    ]


def test_native_stream_three_turns_and_session_reset(tmp_path):
    tracer = _tracer(tmp_path)
    ledger = NativeUsageLedger(tracer)
    runner = ObservedAgyRunner(executable="unused", ledger=ledger)
    assert isinstance(runner, AgyRunner)
    emitted = []
    first = _step(1, "agent_response", **_usage(20, 5, 0))
    tool = _step(2, "tool")
    second = _step(3, "agent_response", **_usage(2, 3, 400))
    failed_turn = _result("ERROR", **_usage(38, 12, 500, thinking_tokens=6))
    events = [
        first,
        first,
        tool,
        tool,
        second,
        _result(**_usage(22, 8, 400, thinking_tokens=4)),
        failed_turn,
        _result(**_usage(52, 14, 700, thinking_tokens=7)),
    ]

    def work():
        with runner.open_translation_session(
            workspace=tmp_path,
            proc_factory=_process(events),
            on_event=emitted.append,
            model="gemini-test",
        ) as session:
            for chapter in range(1, 4):
                with ledger.scope(
                    chapter_ids=[chapter],
                    attempt=1,
                    worker=0,
                    subphase="bulk",
                    prompt="private raw chapter",
                    reason_chain=["local_repair", "verify"],
                ):
                    result = session.send_turn("private source")
                tracer.record_invocation(
                    {"phase": "chapter_translation", "usage": result.data["usage"]}
                )
        with runner.open_translation_session(
            workspace=tmp_path,
            proc_factory=_process([_result(**_usage(1, 2, 0))]),
        ) as new_session:
            result = new_session.send_turn("private source")
            assert result.data["usage"]["thinking_tokens"] == 0
            tracer.record_invocation(
                {"phase": "chapter_translation", "usage": result.data["usage"]}
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(work).result()
        with pytest.raises(RuntimeError, match="main thread"):
            pool.submit(ledger.flush).result()

    assert not (tracer.run_dir / "turns.jsonl").exists()
    assert ledger.reconcile(tracer.summary.total_usage) == 69
    assert emitted == events
    rows = _read(tracer)
    assert [(row["session"], row["turn"]) for row in rows] == [
        (1, 1),
        (1, 2),
        (1, 3),
        (2, 1),
    ]
    assert rows[0]["first_cache_read_tokens"] == 0
    assert rows[0]["context_tokens"] == 405
    assert rows[0]["tool_calls"] == 1
    assert rows[0]["llm_calls"] == 2
    assert rows[0]["usage"]["cache_read_tokens"] == 400
    assert rows[0]["chapter_ids"] == [1]
    assert rows[0]["reason_chain"] == ["local_repair", "verify"]
    assert rows[1]["status"] == "failed"
    assert rows[1]["usage"]["cache_read_tokens"] == 100
    assert rows[1]["reason"] == "unknown"
    assert rows[3]["usage"] == _usage(1, 2, 0)
    assert len(tracer.summary.invocations) == 4
    assert all(
        marker not in json.dumps(rows)
        for marker in ("private", "native-conversation-id", str(tmp_path), "Bearer")
    )


@pytest.mark.parametrize(
    "events,timeout,status",
    [
        ([], 1, "failed"),
        ([], 0, "timeout"),
        ([_result(**_usage(0, 0, 1))], 1, "success"),
        ([_result(total_tokens=0)], 1, "success"),
    ],
)
def test_native_stream_unknown_usage_blocks_report(tmp_path, events, timeout, status):
    tracer = _tracer(tmp_path)
    ledger = NativeUsageLedger(tracer)
    runner = ObservedAgyRunner(executable="unused", ledger=ledger)
    with runner.open_translation_session(
        workspace=tmp_path,
        proc_factory=_process([_result(**_usage(1, 2, 5)), *events]),
    ) as session:
        session.send_turn("one")
        session.send_turn("two", timeout_seconds=timeout)
    with pytest.raises(ValueError, match="usage_unknown"):
        ledger.reconcile(_usage(1, 2, 5))
    first, second = _read(tracer)
    assert first["usage_unknown"] is False
    assert second["usage"] is None
    assert second["usage_unknown"] is True
    assert second["status"] == status


def test_native_one_shots_distinguish_preflights_and_production(tmp_path):
    tracer = _tracer(tmp_path)
    ledger = NativeUsageLedger(tracer)
    usage = _usage(20, 5, 4)
    calls = []

    def dispatch(argv, *, stdout_path, stderr_path, **kwargs):
        calls.append(argv)
        prompt = argv[argv.index("--print") + 1]
        started = datetime.now(UTC)
        failed = prompt == "fail"
        launch_failed = prompt == "no-start"
        if not launch_failed:
            stdout_path.write_text(json.dumps({"usage": usage}), encoding="utf-8")
        return ProcessResult(
            started_at=started,
            finished_at=datetime.now(UTC),
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            exit_code=int(failed or launch_failed),
            failure_detail="failed to start process: path" if launch_failed else None,
        )

    runner = ObservedAgyRunner(
        executable="unused",
        ledger=ledger,
        available_models=["known"],
        process_runner=dispatch,
    )
    kwargs = dict(workspace=tmp_path, phase="metadata_translation")
    blocked = runner.run_phase(model="missing", prompt="blocked", **kwargs)
    assert blocked.data["preflight_failed"]
    assert not calls
    runner.run_phase(prompt="no-start", **kwargs)
    with ledger.scope(category="grader"):
        runner.run_phase(prompt="grade", **kwargs)
    result = runner.run_phase(prompt="production", **kwargs)
    tracer.record_invocation(
        {"phase": "metadata_translation", "usage": result.data["usage"]}
    )
    assert ledger.reconcile(tracer.summary.total_usage) == 25

    runner.run_phase(phase="profile_repair", workspace=tmp_path, prompt="fail")
    with pytest.raises(ValueError, match="usage_unknown"):
        ledger.reconcile(tracer.summary.total_usage)
    rows = _read(tracer)
    assert [row["category"] for row in rows] == ["grader", "production", "production"]
    assert [row["status"] for row in rows] == ["success", "success", "failed"]
    assert rows[-1]["phase"] == "profile_repair"
    assert ledger.reconcile(_usage(40, 10, 8)) == 50


def test_reservation_failure_stops_before_stdin_and_blocks_reporting(
    tmp_path, monkeypatch
):
    tracer = _tracer(tmp_path)
    ledger = NativeUsageLedger(tracer)
    runner = ObservedAgyRunner(executable="unused", ledger=ledger)
    factory = _process([])
    process = factory()

    def fail_reservation(*args, **kwargs):
        raise OSError("reservation failed")

    monkeypatch.setattr(ledger, "reserve", fail_reservation)
    with runner.open_translation_session(
        workspace=tmp_path, proc_factory=factory
    ) as session:
        with pytest.raises(OSError, match="reservation failed"):
            session.send_turn("chapter")
        assert process.stdin.getvalue() == ""
    with pytest.raises(ValueError, match="usage_unknown"):
        ledger.reconcile(_usage(0, 0, 0))
    assert not (tracer.run_dir / "turns.jsonl").exists()
