from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import threading

from dich_truyen_agent.orchestrator.quota import (
    QuotaSnapshot,
    UltraQuotaGuard,
    interruptible_wait,
    is_quota_exhaustion_error,
    is_recitation_or_copyright_block,
    is_third_party_model,
    parse_usage_payload,
)


def _sample_usage(
    five_h: float,
    weekly: float,
    reset_5h: str | None = None,
    reset_wk: str | None = None,
) -> str:
    now = datetime.now(UTC)
    r5 = reset_5h or (now + timedelta(minutes=45)).isoformat().replace("+00:00", "Z")
    rw = reset_wk or (now + timedelta(days=3)).isoformat().replace("+00:00", "Z")
    return json.dumps(
        {
            "status": "SUCCESS",
            "usage": {"total_tokens": 0},
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-5h",
                                    "window": "5h",
                                    "remaining_fraction": five_h,
                                    "reset_time": r5,
                                },
                                {
                                    "id": "gemini-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": weekly,
                                    "reset_time": rw,
                                },
                            ],
                        }
                    ]
                },
            },
        }
    )


def test_parse_usage_payload_extracts_gemini_buckets() -> None:
    snap = parse_usage_payload(_sample_usage(0.75, 0.42))
    assert snap.raw_available is True
    assert snap.five_hour is not None
    assert snap.five_hour.remaining_fraction == 0.75
    assert snap.weekly is not None
    assert snap.weekly.remaining_fraction == 0.42


def test_probe_never_passes_disable_slash_commands() -> None:
    captured_argvs: list[list[str]] = []

    def fake_run(argv, **kwargs):
        captured_argvs.append(list(argv))

        class Res:
            returncode = 0
            stdout = _sample_usage(0.8, 0.8)
            stderr = ""

        return Res()

    guard = UltraQuotaGuard(executable="agy", subprocess_runner=fake_run)
    snap = guard.probe()
    assert snap.raw_available is True
    assert captured_argvs[0] == ["agy", "-p", "/usage", "--output-format", "json"]
    assert "--disable-slash-commands" not in captured_argvs[0]


def test_probe_returns_unavailable_on_subprocess_exception() -> None:
    def failing_run(argv, **kwargs):
        raise OSError("agy not found")

    guard = UltraQuotaGuard(executable="agy", subprocess_runner=failing_run)
    snap = guard.probe()
    assert isinstance(snap, QuotaSnapshot)
    assert snap.raw_available is False


def test_evaluate_quota_decisions() -> None:
    guard = UltraQuotaGuard(floor_5h=0.10, floor_weekly=0.10, auto_wait_5h=True)

    assert (
        guard.evaluate(parse_usage_payload(_sample_usage(0.50, 0.50))).action
        == "proceed"
    )
    wk_stop = guard.evaluate(parse_usage_payload(_sample_usage(0.90, 0.10)))
    assert wk_stop.action == "pause_weekly"
    assert wk_stop.error_code == "quota_weekly_floor"

    wait_5h = guard.evaluate(parse_usage_payload(_sample_usage(0.10, 0.50)))
    assert wait_5h.action == "wait_5h"
    assert wait_5h.wait_seconds >= 30

    guard_no_wait = UltraQuotaGuard(
        floor_5h=0.10, floor_weekly=0.10, auto_wait_5h=False
    )
    stop_5h = guard_no_wait.evaluate(parse_usage_payload(_sample_usage(0.08, 0.50)))
    assert stop_5h.action == "pause_5h"
    assert stop_5h.error_code == "quota_5h_floor"


def test_graceful_degradation_when_buckets_absent() -> None:
    snap = parse_usage_payload('{"status":"SUCCESS","response":"ok"}')
    assert snap.raw_available is False
    decision = UltraQuotaGuard().evaluate(snap)
    assert decision.action == "proceed"


def test_parse_usage_payload_defensive_type_guards(monkeypatch) -> None:
    # Non-dict JSON payloads
    for raw in ("[]", '"bad"', "null"):
        snap = parse_usage_payload(raw)
        assert snap.raw_available is False

    # Even if json.loads returns a non-dict (e.g. list) from extracted slice
    monkeypatch.setattr(json, "loads", lambda _s: ["not-a-dict"])
    assert parse_usage_payload("{}").raw_available is False
    monkeypatch.undo()

    # Non-dict command / data / non-list groups / non-dict group / non-list buckets
    for payload in (
        {"command": "bad"},
        {"command": {"data": ["bad"]}},
        {"command": {"data": {"groups": "bad"}}},
        {
            "command": {
                "data": {
                    "groups": [None, "bad", {"name": "Gemini Models", "buckets": "bad"}]
                }
            }
        },
        {
            "command": {
                "data": {
                    "groups": [{"name": "Gemini Models", "buckets": [None, "bad"]}]
                }
            }
        },
    ):
        snap = parse_usage_payload(json.dumps(payload))
        assert snap.raw_available is False

    # Invalid remaining_fraction values (null, "NaN", "abc") are safely skipped
    for bad_frac in (None, "NaN", "abc"):
        payload = {
            "command": {
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-5h",
                                    "window": "5h",
                                    "remaining_fraction": bad_frac,
                                },
                                {
                                    "id": "gemini-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 0.42,
                                },
                            ],
                        }
                    ]
                }
            }
        }
        snap = parse_usage_payload(json.dumps(payload))
        assert snap.five_hour is None
        assert snap.weekly is not None
        assert snap.weekly.remaining_fraction == 0.42
        assert snap.raw_available is True


def test_is_quota_exhaustion_error() -> None:
    assert (
        is_quota_exhaustion_error("HTTP 429 RESOURCE_EXHAUSTED: quota exceeded") is True
    )
    assert is_quota_exhaustion_error("Normal syntax validation error") is False
    assert is_quota_exhaustion_error(None) is False


def test_interruptible_wait_completes_and_cancels() -> None:
    sleeps: list[float] = []
    assert interruptible_wait(5, sleep_fn=sleeps.append, tick_seconds=2.0) is True
    assert sleeps == [2.0, 2.0, 1.0]

    cancel = threading.Event()
    cancel.set()
    assert interruptible_wait(10, cancel_event=cancel, sleep_fn=lambda _: None) is False


def _setup_translatable_workspace(tmp_path: Path, chapter_count: int = 2):
    from dich_truyen_agent.models import BookMetadata
    from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model
    from orchestrator_support import build_crawl_approved_workspace

    wf = build_crawl_approved_workspace(tmp_path / "ws", chapter_count=chapter_count)
    meta = load_yaml_model(wf.book, BookMetadata)
    atomic_write_yaml(
        wf.book,
        meta.model_copy(
            update={
                "translated_title": f"Dịch: {meta.title}",
                "translated_author": f"Dịch: {meta.author}" if meta.author else None,
            }
        ),
    )
    return wf


def _make_translator_side_effect():
    from pathlib import Path
    from typing import Any

    def _side_effect(workspace: Path, prompt: str, ctx: dict[str, Any]) -> None:
        if ctx.get("phase") == "chapter_translation":
            staged_txt = None
            ch_num = 1
            for line in prompt.splitlines():
                if line.startswith("staged_txt:"):
                    staged_txt = Path(line.partition("staged_txt:")[2].strip())
                elif line.startswith("chapter_id:"):
                    ch_num = int(line.partition("chapter_id:")[2].strip())
            if staged_txt:
                staged_txt.parent.mkdir(parents=True, exist_ok=True)
                staged_txt.write_text(
                    f"# Chương {ch_num}: Tiêu đề chương {ch_num}\n\n"
                    f"Nội dung bản dịch chương {ch_num} đầy đủ và tự nhiên.\n",
                    encoding="utf-8",
                )

    return _side_effect


def test_orchestrator_pauses_cleanly_on_weekly_floor_and_resumes_without_decision(
    tmp_path: Path,
) -> None:
    import sqlite3
    from dich_truyen_agent.orchestrator.orchestrator import (
        BookOrchestrator,
        WorkspaceLock,
    )
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps

    wf = _setup_translatable_workspace(tmp_path, chapter_count=2)
    runner = MockRunner(side_effects=[_make_translator_side_effect()])

    probes = iter([_sample_usage(0.90, 0.09), _sample_usage(0.90, 0.80)])
    guard = UltraQuotaGuard(
        executable="agy",
        floor_5h=0.10,
        floor_weekly=0.10,
        auto_wait_5h=True,
        subprocess_runner=lambda *a, **kw: type(
            "R", (), {"returncode": 0, "stdout": next(probes), "stderr": ""}
        )(),
    )
    orchestrator = BookOrchestrator(
        runner=runner, ops=WorkspaceOps(), quota_guard=guard
    )

    paused = orchestrator.start(wf.root, start_at="translate", stop_after="translate")
    assert paused.status == "paused"
    assert paused.exit_code == 2
    assert paused.error_code == "quota_weekly_floor"
    assert len(runner.calls) == 0

    # Lock must be released cleanly so another lock attempt succeeds immediately
    lock = WorkspaceLock(orchestrator._lock_path(wf.root))
    assert lock.acquire() is True
    lock.release()

    # SQLite checkpoint must be cleanly persisted with next == () and status == paused
    db_path = wf.root / "reports" / "runs" / paused.run_id / "checkpoint.sqlite"
    assert db_path.is_file()
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute("SELECT count(*) FROM checkpoints").fetchone()
        assert rows is not None and rows[0] > 0
    finally:
        conn.close()

    # Resume without --decision (LangGraph 1.2.12 Branch 3 partial dict invoke from END)
    resumed = orchestrator.resume(wf.root)
    assert resumed.status == "completed"
    assert resumed.exit_code == 0
    assert resumed.run_id == paused.run_id
    assert len(runner.calls) == 2


def test_orchestrator_waits_for_5h_reset_outside_sqlite_and_resumes(
    tmp_path: Path, monkeypatch
) -> None:
    import dich_truyen_agent.orchestrator.orchestrator as orch_mod
    from dich_truyen_agent.orchestrator.orchestrator import (
        BookOrchestrator,
        WorkspaceLock,
    )
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps

    wf = _setup_translatable_workspace(tmp_path, chapter_count=2)
    runner = MockRunner(side_effects=[_make_translator_side_effect()])

    soon = (
        (datetime.now(UTC) + timedelta(seconds=10)).isoformat().replace("+00:00", "Z")
    )
    probes = iter([_sample_usage(0.05, 0.80, reset_5h=soon), _sample_usage(0.95, 0.80)])
    guard = UltraQuotaGuard(
        executable="agy",
        floor_5h=0.10,
        floor_weekly=0.10,
        auto_wait_5h=True,
        subprocess_runner=lambda *a, **kw: type(
            "R", (), {"returncode": 0, "stdout": next(probes), "stderr": ""}
        )(),
    )

    events: list[str] = []
    orig_open = orch_mod._open_checkpoint_conn

    def tracking_open(db_path):
        conn = orig_open(db_path)
        events.append("conn_open")

        class ConnWrapper:
            def __getattr__(self, name):
                return getattr(conn, name)

            def close(self):
                events.append("conn_close")
                return conn.close()

        return ConnWrapper()

    monkeypatch.setattr(orch_mod, "_open_checkpoint_conn", tracking_open)

    orig_release = WorkspaceLock.release

    def tracking_release(self):
        if self._file is not None:
            events.append("lock_release")
        return orig_release(self)

    monkeypatch.setattr(WorkspaceLock, "release", tracking_release)

    orchestrator = None

    def fake_sleep(secs: float) -> None:
        if "sleep" not in events:
            events.append("sleep")
            # Lock must NOT be held during sleep!
            probe_lock = WorkspaceLock(orchestrator._lock_path(wf.root))
            assert probe_lock.acquire() is True
            probe_lock.release()

    orchestrator = BookOrchestrator(
        runner=runner, ops=WorkspaceOps(), quota_guard=guard, sleep_fn=fake_sleep
    )
    outcome = orchestrator.start(wf.root, start_at="translate", stop_after="translate")

    assert outcome.status == "completed"
    assert outcome.exit_code == 0
    assert len(runner.calls) == 2

    # Verify conn_close and lock_release both happened BEFORE sleep!
    sleep_idx = events.index("sleep")
    assert "conn_close" in events[:sleep_idx]
    assert "lock_release" in events[:sleep_idx]
    assert events.count("conn_open") >= 2

    summary_file = wf.root / "reports" / "runs" / outcome.run_id / "run_summary.json"
    summary = json.loads(summary_file.read_text(encoding="utf-8"))
    assert len(summary["quota_wait_events"]) == 1
    assert len(summary["quota_snapshots"]) >= 2


def test_orchestrator_5h_wait_stops_paused_after_max_two_cycles(tmp_path: Path) -> None:
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps

    wf = _setup_translatable_workspace(tmp_path, chapter_count=1)
    runner = MockRunner(side_effects=[_make_translator_side_effect()])

    soon = (
        (datetime.now(UTC) + timedelta(seconds=10)).isoformat().replace("+00:00", "Z")
    )
    guard = UltraQuotaGuard(
        executable="agy",
        floor_5h=0.10,
        floor_weekly=0.10,
        auto_wait_5h=True,
        subprocess_runner=lambda *a, **kw: type(
            "R",
            (),
            {
                "returncode": 0,
                "stdout": _sample_usage(0.05, 0.80, reset_5h=soon),
                "stderr": "",
            },
        )(),
    )
    sleeps: list[float] = []
    orchestrator = BookOrchestrator(
        runner=runner, ops=WorkspaceOps(), quota_guard=guard, sleep_fn=sleeps.append
    )
    outcome = orchestrator.start(wf.root, start_at="translate", stop_after="translate")
    assert outcome.status == "paused"
    assert outcome.exit_code == 2
    assert outcome.error_code == "quota_5h_floor"
    assert len(runner.calls) == 0

    summary_file = wf.root / "reports" / "runs" / outcome.run_id / "run_summary.json"
    summary = json.loads(summary_file.read_text(encoding="utf-8"))
    assert len(summary["quota_wait_events"]) == 2


def test_orchestrator_escape_hatch_lowers_quota_floor_on_paused_workspace(
    tmp_path: Path,
) -> None:
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps

    wf = _setup_translatable_workspace(tmp_path, chapter_count=1)
    runner = MockRunner(side_effects=[_make_translator_side_effect()])

    guard1 = UltraQuotaGuard(
        executable="agy",
        floor_5h=0.10,
        floor_weekly=0.10,
        auto_wait_5h=True,
        subprocess_runner=lambda *a, **kw: type(
            "R",
            (),
            {"returncode": 0, "stdout": _sample_usage(0.80, 0.08), "stderr": ""},
        )(),
    )
    orch1 = BookOrchestrator(runner=runner, ops=WorkspaceOps(), quota_guard=guard1)
    paused = orch1.start(
        wf.root, start_at="translate", stop_after="translate", quota_floor_weekly=0.10
    )
    assert paused.status == "paused"

    # Explicit --start-at translate with lowered quota_floor_weekly=0.05 supersedes old run
    guard2 = UltraQuotaGuard(
        executable="agy",
        floor_5h=0.10,
        floor_weekly=0.05,
        auto_wait_5h=True,
        subprocess_runner=lambda *a, **kw: type(
            "R",
            (),
            {"returncode": 0, "stdout": _sample_usage(0.80, 0.08), "stderr": ""},
        )(),
    )
    orch2 = BookOrchestrator(runner=runner, ops=WorkspaceOps(), quota_guard=guard2)
    resumed = orch2.start(
        wf.root, start_at="translate", stop_after="translate", quota_floor_weekly=0.05
    )
    assert resumed.status == "completed"
    assert resumed.run_id != paused.run_id
    old_summary = json.loads(
        (wf.root / "reports" / "runs" / paused.run_id / "run_summary.json").read_text(
            encoding="utf-8"
        )
    )
    assert old_summary["status"] == "superseded"


def test_orchestrator_5h_floor_pauses_immediately_when_auto_wait_disabled(
    tmp_path: Path,
) -> None:
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps

    wf = _setup_translatable_workspace(tmp_path, chapter_count=1)
    runner = MockRunner(side_effects=[_make_translator_side_effect()])

    guard = UltraQuotaGuard(
        executable="agy",
        floor_5h=0.10,
        floor_weekly=0.10,
        auto_wait_5h=False,
        subprocess_runner=lambda *a, **kw: type(
            "R",
            (),
            {"returncode": 0, "stdout": _sample_usage(0.05, 0.80), "stderr": ""},
        )(),
    )
    sleeps: list[float] = []
    orchestrator = BookOrchestrator(
        runner=runner, ops=WorkspaceOps(), quota_guard=guard, sleep_fn=sleeps.append
    )
    outcome = orchestrator.start(
        wf.root,
        start_at="translate",
        stop_after="translate",
        quota_auto_wait_5h=False,
    )
    assert outcome.status == "paused"
    assert outcome.exit_code == 2
    assert outcome.error_code == "quota_5h_floor"
    assert sleeps == []


def test_profile_repair_prompt_embeds_crawl_profile_schema_and_honors_quota_guard(
    tmp_path: Path,
) -> None:
    from dich_truyen_agent.models import OperationResult, OperationStatus
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps
    from orchestrator_support import build_initialized_workspace

    wf = build_initialized_workspace(tmp_path / "ws_repair", chapter_count=1)
    ops = WorkspaceOps()
    ops.run_crawl = lambda *a, **kw: OperationResult(
        status=OperationStatus.BLOCKED, reason="profile selector broken"
    )
    runner = MockRunner()

    # 1. Quota guard pauses before launching profile repair agent (budget preserved)
    guard_low = UltraQuotaGuard(
        executable="agy",
        floor_5h=0.10,
        floor_weekly=0.10,
        auto_wait_5h=False,
        subprocess_runner=lambda *a, **kw: type(
            "R",
            (),
            {"returncode": 0, "stdout": _sample_usage(0.90, 0.05), "stderr": ""},
        )(),
    )
    orch1 = BookOrchestrator(runner=runner, ops=ops, quota_guard=guard_low)
    paused = orch1.start(wf.root, start_at="crawl", stop_after="crawl")
    assert paused.status == "paused"
    assert paused.error_code == "quota_weekly_floor"
    assert len(runner.calls) == 0

    # 2. When quota is OK, profile repair embeds full CrawlProfile YAML schema template
    guard_ok = UltraQuotaGuard(
        executable="agy",
        floor_5h=0.10,
        floor_weekly=0.10,
        auto_wait_5h=True,
        subprocess_runner=lambda *a, **kw: type(
            "R",
            (),
            {"returncode": 0, "stdout": _sample_usage(0.90, 0.90), "stderr": ""},
        )(),
    )
    orch2 = BookOrchestrator(runner=runner, ops=ops, quota_guard=guard_ok)
    orch2.start(wf.root, start_at="crawl", stop_after="crawl")
    assert len(runner.calls) >= 1
    repair_prompt = runner.calls[0].prompt
    for section in (
        "domain:",
        "index:",
        "chapter:",
        "encoding:",
        "validation:",
        "browser:",
    ):
        assert section in repair_prompt


def test_resume_and_graph_runner_do_not_resurrect_terminal_blocked_run(
    tmp_path: Path,
) -> None:
    from dich_truyen_agent.orchestrator.graph import GraphRunner
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps
    from orchestrator_support import build_full_crawl_workspace

    # 1. BookOrchestrator.resume(decision=None) must reject terminal blocked runs (e.g. rejected gate)
    wf = build_full_crawl_workspace(tmp_path / "ws_orch", chapter_count=1)
    orch = BookOrchestrator(runner=MockRunner(), ops=WorkspaceOps())

    paused = orch.start(
        wf.root, start_at="crawl", stop_after="crawl", auto_approve=False
    )
    assert paused.status == "paused"

    rejected = orch.resume(wf.root, decision="reject")
    assert rejected.status == "blocked"
    assert rejected.exit_code == 3

    summary_file = wf.root / "reports" / "runs" / paused.run_id / "run_summary.json"
    summary_before = summary_file.read_text(encoding="utf-8")

    replay = orch.resume(wf.root)
    assert replay.status == "blocked"
    assert replay.exit_code == 3
    assert replay.error_code == "run_blocked"
    assert summary_file.read_text(encoding="utf-8") == summary_before

    # 2. GraphRunner.run() directly on a terminal blocked state (next == ()) must NOT re-invoke or clear summary
    wf2 = build_full_crawl_workspace(tmp_path / "ws_graph", chapter_count=1)
    config = OrchestratorConfig(
        workspace_root=wf2.root,
        start_at="crawl",
        stop_after="crawl",
        auto_approve=False,
    )
    gr = GraphRunner(WorkspaceOps(), MockRunner(), config)
    first = gr.run()
    assert first.status == "paused"

    blocked = gr.run(resume_decision="reject")
    assert blocked.status == "blocked"
    assert blocked.exit_code == 3

    gr_summary_file = wf2.root / "reports" / "runs" / config.run_id / "run_summary.json"
    gr_summary_before = gr_summary_file.read_text(encoding="utf-8")

    replay_gr = gr.run()
    assert replay_gr.status == "blocked"
    assert replay_gr.exit_code == 3
    assert gr_summary_file.read_text(encoding="utf-8") == gr_summary_before


def test_third_party_quota_parsing_epoch_normalization_and_recitation_detection() -> (
    None
):
    raw = json.dumps(
        {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-5h",
                                    "window": "5h",
                                    "remaining_fraction": 0.90,
                                    "reset_time": "2026-11-30T01:01:51Z",
                                },
                                {
                                    "id": "gemini-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 0.05,
                                    "reset_time": "2026-12-03T07:01:51Z",
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {
                                    "id": "3p-5h",
                                    "window": "5h",
                                    "remaining_fraction": 1.0,
                                    "reset_time": "1970-01-01T00:00:00Z",
                                },
                                {
                                    "id": "3p-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 0.85,
                                    "reset_time": "2026-12-05T07:00:00Z",
                                },
                            ],
                        },
                    ]
                },
            },
        }
    )
    snap = parse_usage_payload(raw)
    assert snap.third_party_five_hour is not None
    assert snap.third_party_five_hour.remaining_fraction == 1.0
    assert (
        snap.third_party_five_hour.reset_time is None
    )  # 1970 epoch normalized to None
    assert snap.third_party_weekly is not None
    assert snap.third_party_weekly.remaining_fraction == 0.85

    guard = UltraQuotaGuard(floor_5h=0.10, floor_weekly=0.10, auto_wait_5h=False)
    # Gemini weekly is at 5% -> Gemini pauses, while Claude 3p is at 85%/100% -> proceeds!
    assert (
        guard.evaluate(snap, model="gemini-4-hydrogen-medium").action == "pause_weekly"
    )
    assert guard.evaluate(snap, model="claude-sonnet-5-5-medium").action == "proceed"

    # When 3p 5h hits floor, third-party model pauses with "Ultra 3p" reason
    low_3p = parse_usage_payload(
        raw.replace('"remaining_fraction": 1.0', '"remaining_fraction": 0.05')
    )
    dec_3p = guard.evaluate(low_3p, model="claude-sonnet-5-5-medium")
    assert dec_3p.action == "pause_5h"
    assert "3p" in dec_3p.reason

    assert is_third_party_model("claude-sonnet-5-5-medium") is True
    assert is_third_party_model("GPT-OSS-120B") is True
    assert is_third_party_model("gemini-4-hydrogen-medium") is False
    assert is_third_party_model("gemini-helium-medium") is False
    assert is_third_party_model(None) is False

    assert is_recitation_or_copyright_block(
        "The generated content was filtered because it may contain material that resembles existing copyrighted works."
    )
    assert is_recitation_or_copyright_block("blocked by copyright content policies")
    assert not is_recitation_or_copyright_block("missing terminal newline")
