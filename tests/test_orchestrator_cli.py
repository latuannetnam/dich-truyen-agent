from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from orchestrator_support import (
    build_full_crawl_workspace,
    build_initialized_workspace,
    build_qa_approved_workspace,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MAIN_PY = REPO_ROOT / "main.py"


def run_cli(*args: str, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, str(MAIN_PY), *args]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["UV_CACHE_DIR"] = str(REPO_ROOT / ".uv-cache")
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_cli_legacy_command_exits_zero(tmp_path: Path) -> None:
    wf = build_initialized_workspace(tmp_path / "ws")
    proc = run_cli("inspect-workspace", "--workspace", str(wf.root))
    assert proc.returncode == 0
    assert "status:" in proc.stdout


def test_cli_orchestrate_completed_exits_zero(tmp_path: Path) -> None:
    wf = build_qa_approved_workspace(tmp_path / "ws")
    proc = run_cli(
        "orchestrate",
        "--workspace",
        str(wf.root),
        "--start-at",
        "qa",
        "--stop-after",
        "qa",
    )
    assert proc.returncode == 0
    assert "status: completed" in proc.stdout
    assert "span: qa -> qa" in proc.stdout


def test_cli_orchestrate_paused_exits_two(tmp_path: Path) -> None:
    wf = build_full_crawl_workspace(tmp_path / "ws")
    proc = run_cli(
        "orchestrate",
        "--workspace",
        str(wf.root),
        "--start-at",
        "crawl",
        "--stop-after",
        "crawl",
    )
    assert proc.returncode == 2
    assert "status: paused" in proc.stdout
    assert "--resume" in proc.stdout


def test_cli_orchestrate_blocked_reversed_spans_exits_three(tmp_path: Path) -> None:
    wf = build_initialized_workspace(tmp_path / "ws")
    proc = run_cli(
        "orchestrate",
        "--workspace",
        str(wf.root),
        "--start-at",
        "qa",
        "--stop-after",
        "crawl",
    )
    assert proc.returncode == 3
    assert "cannot precede start_at" in (proc.stdout + proc.stderr)


def test_cli_orchestrate_resume_conflict_exits_three(tmp_path: Path) -> None:
    wf = build_initialized_workspace(tmp_path / "ws")
    # Combining --resume with explicit start-at is disallowed
    proc = run_cli(
        "orchestrate",
        "--workspace",
        str(wf.root),
        "--resume",
        "--start-at",
        "translate",
    )
    assert proc.returncode == 3
    assert "cannot be combined" in (proc.stdout + proc.stderr).lower()


def test_cli_orchestrate_decision_without_resume_exits_three(tmp_path: Path) -> None:
    wf = build_initialized_workspace(tmp_path / "ws")
    proc = run_cli("orchestrate", "--workspace", str(wf.root), "--decision", "approve")
    assert proc.returncode == 3
    assert "--decision requires --resume" in (proc.stdout + proc.stderr)


def test_cli_orchestrate_json_output_mode(tmp_path: Path) -> None:
    wf = build_qa_approved_workspace(tmp_path / "ws")
    proc = run_cli(
        "orchestrate",
        "--workspace",
        str(wf.root),
        "--start-at",
        "qa",
        "--stop-after",
        "qa",
        "--json",
    )
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["status"] == "completed"
    assert data["selected_span"] == ["qa", "qa"]
    assert "run_id" in data


def test_cli_orchestrate_resume_flow(tmp_path: Path) -> None:
    wf = build_full_crawl_workspace(tmp_path / "ws")
    # 1. Run pauses on crawl approval
    proc1 = run_cli(
        "orchestrate",
        "--workspace",
        str(wf.root),
        "--start-at",
        "crawl",
        "--stop-after",
        "crawl",
    )
    assert proc1.returncode == 2

    # 2. Resume with plain resume (no decision) still pauses
    proc2 = run_cli("orchestrate", "--workspace", str(wf.root), "--resume")
    assert proc2.returncode == 2

    # 3. Resume with approve decision completes
    proc3 = run_cli(
        "orchestrate", "--workspace", str(wf.root), "--resume", "--decision", "approve"
    )
    assert proc3.returncode == 0
    assert "status: completed" in proc3.stdout


def test_print_paused_approval_summary_prints_qa_report_without_error(
    tmp_path: Path, capsys
) -> None:
    from dich_truyen_agent.cli import _print_paused_approval_summary
    from dich_truyen_agent.models import QAFinding, QAFindingType, QAReport
    from dich_truyen_agent.orchestrator.models import RunOutcome
    from dich_truyen_agent.storage import atomic_write_yaml

    wf = build_initialized_workspace(tmp_path / "ws")
    qa_file = wf.root / "reports" / "qa-report.yaml"
    qa_file.parent.mkdir(parents=True, exist_ok=True)
    report = QAReport(
        summary={
            "total_chapters": 12,
            "findings_count": 2,
            "error_count": 0,
            "warning_count": 2,
            "passed": True,
        },
        findings=[
            QAFinding(
                chapter_id=3,
                finding_type=QAFindingType.LENGTH,
                severity="warning",
                message="Unusual length ratio on chapter 3",
            ),
            QAFinding(
                chapter_id=7,
                finding_type=QAFindingType.STRUCTURAL,
                severity="warning",
                message="Missing trailing blank line",
            ),
        ],
    )
    atomic_write_yaml(qa_file, report)

    outcome = RunOutcome(
        status="paused",
        run_id="run-qa-1",
        selected_span=("qa", "export"),
        current_phase="qa_decision",
        pending_approval="qa_approval",
        approval_report_path="reports/qa-report.yaml",
        approval_report_hash="abcdef1234567890",
        exit_code=2,
    )
    _print_paused_approval_summary(wf.root, outcome)
    out = capsys.readouterr().out
    assert "12" in out
    assert "Warnings: 2" in out
    assert "Unusual length ratio on chapter 3" in out


def test_cli_ultra_flags_parse_and_rejected_on_resume(tmp_path: Path) -> None:
    from dich_truyen_agent.cli import build_parser, run_orchestrate

    wf = build_initialized_workspace(tmp_path / "ws")
    parser = build_parser()
    args = parser.parse_args(
        [
            "orchestrate",
            "--workspace",
            str(wf.root),
            "--agy-escalation-model",
            "gemini-4-neon-medium",
            "--seed-chapters",
            "5",
            "--quota-floor-5h",
            "0.15",
            "--quota-floor-weekly",
            "0.05",
            "--no-quota-wait",
        ]
    )
    assert args.agy_escalation_model == "gemini-4-neon-medium"
    assert args.seed_chapters == 5
    assert args.quota_floor_5h == 0.15
    assert args.quota_floor_weekly == 0.05
    assert args.no_quota_wait is True

    for flag_pair in (
        ["--agy-escalation-model", "gemini-4-neon-medium"],
        ["--seed-chapters", "0"],
        ["--quota-floor-5h", "0.2"],
        ["--quota-floor-weekly", "0.2"],
        ["--no-quota-wait"],
    ):
        bad_args = parser.parse_args(
            ["orchestrate", "--workspace", str(wf.root), "--resume", *flag_pair]
        )
        outcome = run_orchestrate(bad_args)
        assert outcome.status == "blocked"
        assert outcome.exit_code == 3
        assert flag_pair[0] in (outcome.error_message or "")

    from unittest.mock import MagicMock, patch
    from dich_truyen_agent.orchestrator.models import RunOutcome

    with patch("dich_truyen_agent.cli.BookOrchestrator") as mock_orch_cls:
        mock_orch = MagicMock()
        mock_orch.start.return_value = RunOutcome(
            status="completed",
            run_id="run-flags-1",
            selected_span=("auto", "export"),
            current_phase="export",
            exit_code=0,
        )
        mock_orch_cls.return_value = mock_orch
        run_orchestrate(args)
        cfg = mock_orch.start.call_args[0][0]
        assert cfg.escalation_model == "gemini-4-neon-medium"
        assert cfg.seed_chapters == 5
        assert cfg.quota_floor_5h == 0.15
        assert cfg.quota_floor_weekly == 0.05
        assert cfg.quota_auto_wait_5h is False


def test_cli_tty_quota_pause_without_pending_approval_does_not_prompt(
    tmp_path: Path,
) -> None:
    from unittest.mock import MagicMock, patch
    from dich_truyen_agent.cli import build_parser, run_orchestrate
    from dich_truyen_agent.orchestrator.models import RunOutcome

    wf = build_initialized_workspace(tmp_path / "ws")
    parser = build_parser()
    args = parser.parse_args(["orchestrate", "--workspace", str(wf.root)])

    quota_paused = RunOutcome(
        status="paused",
        run_id="run-quota-pause-1",
        selected_span=("auto", "export"),
        current_phase="translate",
        pending_approval=None,
        error_code="quota_weekly_floor",
        error_message="Ultra weekly quota at 9.0% (<= floor 10%)",
        exit_code=2,
        next_command=f"orchestrate --workspace {wf.root} --resume",
    )

    with (
        patch("dich_truyen_agent.cli.BookOrchestrator") as mock_orch_cls,
        patch("sys.stdin.isatty", return_value=True),
        patch("sys.stdout.isatty", return_value=True),
        patch("builtins.input") as mock_input,
    ):
        mock_orch = MagicMock()
        mock_orch.start.return_value = quota_paused
        mock_orch_cls.return_value = mock_orch

        outcome = run_orchestrate(args)
        assert outcome.status == "paused"
        assert outcome.exit_code == 2
        assert outcome.error_code == "quota_weekly_floor"
        assert mock_input.call_count == 0
        assert mock_orch.resume.call_count == 0


def test_cli_orchestrate_help_exposes_hybrid_quality_profile_opt_in() -> None:
    from dich_truyen_agent.cli import build_parser

    proc = run_cli("orchestrate", "--help")
    assert proc.returncode == 0
    assert "--hybrid-quality-profile" in proc.stdout
    assert "{legacy,balanced,easy}" in proc.stdout
    assert "--engine" in proc.stdout
    assert "{agy,hybrid,auto}" in proc.stdout

    args = build_parser().parse_args(["orchestrate", "--workspace", "ws"])
    assert args.engine is None
    assert args.hybrid_quality_profile is None


def test_auto_cli(monkeypatch):
    import pytest
    from dich_truyen_agent.cli import build_parser
    from dich_truyen_agent.orchestrator.models import resolve_easy_policy

    def argv_policy(extra: list[str]) -> dict:
        parser = build_parser()
        args = parser.parse_args(["orchestrate", "--workspace", "books/demo", *extra])
        overrides = {}
        if args.engine is not None:
            overrides["engine"] = args.engine
        if args.hybrid_quality_profile is not None:
            overrides["hybrid_quality_profile"] = args.hybrid_quality_profile
        if args.hybrid_qa_mode is not None:
            overrides["qa_mode"] = args.hybrid_qa_mode
        if args.qa_repair is not None:
            overrides["qa_repair"] = args.qa_repair
        if args.hybrid_glossary_mode is not None:
            overrides["hybrid_glossary_mode"] = args.hybrid_glossary_mode
        return resolve_easy_policy({}, overrides, resume=False)

    monkeypatch.delenv("DICH_TRUYEN_HYBRID_QUALITY_PROFILE", raising=False)
    p = argv_policy(["--engine", "auto", "--hybrid-qa-mode", "full"])
    assert p["requested_engine"] == "auto" and p["qa_mode"] == "full"

    # Defaults stay None when flags are omitted on parser
    parser = build_parser()
    bare = parser.parse_args(["orchestrate", "--workspace", "books/demo"])
    assert bare.engine is None
    assert bare.hybrid_qa_mode is None
    assert bare.qa_repair is None
    assert bare.qa_repair_manifest is None

    # Invalid combinations rejected
    with pytest.raises(ValueError, match="hybrid-qa-mode"):
        argv_policy(["--engine", "agy", "--hybrid-qa-mode", "full"])
    with pytest.raises(ValueError, match="qa-repair auto"):
        argv_policy(
            [
                "--engine",
                "hybrid",
                "--hybrid-quality-profile",
                "legacy",
                "--qa-repair",
                "auto",
            ]
        )
    with pytest.raises(ValueError, match="hybrid-glossary-mode"):
        argv_policy(["--engine", "auto", "--hybrid-glossary-mode", "local"])

    # --qa-repair-manifest rejected outside QA-only span
    proc = run_cli(
        "orchestrate",
        "--workspace",
        "books/demo",
        "--start-at",
        "translate",
        "--stop-after",
        "qa",
        "--qa-repair-manifest",
        "staging/fix.json",
        "--json",
    )
    assert proc.returncode == 3
