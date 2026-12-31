from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from dich_truyen_agent.models import (
    ApprovalScope,
    CrawlReport,
    OperationResult,
    OperationStatus,
)
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
from dich_truyen_agent.orchestrator.runners.mock import MockRunner
from dich_truyen_agent.orchestrator.workspace_ops import WorkspaceOps
from dich_truyen_agent.storage import atomic_write_yaml
from orchestrator_support import build_initialized_workspace


def test_paused_run_summary_contains_policy_and_resume_pins_it(tmp_path: Path) -> None:
    wf = build_initialized_workspace(
        tmp_path / "books" / "policy-book", chapter_count=2
    )

    for i, raw_p in enumerate(wf.raw_paths, start=1):
        raw_p.write_text(f"Raw body {i}\n" * 10, encoding="utf-8")
    rep = CrawlReport(
        discovered_count=2,
        selected_count=2,
        completed_count=2,
        failed_count=0,
        max_chapters=0,
        scope=ApprovalScope.FULL,
        active_profile_source="shared",
        warnings=[],
    )
    atomic_write_yaml(wf.report, rep)

    ops = WorkspaceOps()
    ops.run_crawl = MagicMock(
        return_value=OperationResult(status=OperationStatus.OK, reason="ok")
    )

    orchestrator = BookOrchestrator(runner=MockRunner(), ops=ops)
    config = OrchestratorConfig(
        workspace_root=wf.root,
        start_at="crawl",
        stop_after="crawl",
        scope_limit=2,
        formats=["epub", "azw3"],
        auto_approve=False,
        batch_size=3,
        timeout_seconds=1200,
        crawl_timeout_seconds=900,
        translation_timeout_seconds=900,
        qa_timeout_seconds=400,
        export_timeout_seconds=400,
        max_repair_attempts=2,
        max_chapter_attempts=4,
        global_model="test-global-model",
        translation_model="test-trans-model",
        allow_harness_permission_bypass=True,
        engine="agy",
    )

    observed = []

    def preflight():
        observed.append(
            json.loads(
                (
                    wf.root / "reports" / "runs" / config.run_id / "run_summary.json"
                ).read_text()
            )["run_policy"]
        )
        return []

    orchestrator.runner.get_available_models = preflight
    first_outcome = orchestrator.start(config)
    assert observed[0]["hybrid_quality_revision"] == "legacy-v2112"
    assert first_outcome.status == "paused"

    # Verify run_summary.json contains run_policy
    run_dir = wf.root / "reports" / "runs" / first_outcome.run_id
    summary_file = run_dir / "run_summary.json"
    assert summary_file.is_file()
    summary = json.loads(summary_file.read_text(encoding="utf-8"))

    assert "run_policy" in summary
    policy = summary["run_policy"]
    assert policy["scope_limit"] == 2
    assert policy["formats"] == ["epub", "azw3"]
    assert policy["batch_size"] == 3
    assert policy["timeout_seconds"] == 1200
    assert policy["crawl_timeout_seconds"] == 900
    assert policy["translation_timeout_seconds"] == 900
    assert policy["qa_timeout_seconds"] == 400
    assert policy["export_timeout_seconds"] == 400
    assert policy["max_repair_attempts"] == 2
    assert policy["max_chapter_attempts"] == 4
    assert policy["global_model"] == "test-global-model"
    assert policy["translation_model"] == "test-trans-model"
    assert policy["allow_harness_permission_bypass"] is True

    # Resume the paused run
    resumed = orchestrator.resume(
        wf.root,
        decision="approve",
        hybrid_overrides={"hybrid_quality_profile": "balanced"},
    )
    event = json.loads(summary_file.read_text())["hybrid_summary"]["engine_switches"][
        -1
    ]
    assert event["effective_chapter_id"] == 1
    assert (
        event["old"]["hybrid_quality_profile"] == "legacy"
        and event["new"]["hybrid_quality_profile"] == "balanced"
    )
    assert event["reason"]
    assert resumed.status == "completed"


def test_resume_blocks_when_scope_digest_changes(tmp_path: Path) -> None:
    wf = build_initialized_workspace(
        tmp_path / "books" / "digest-mismatch-book", chapter_count=2
    )
    for i, raw_p in enumerate(wf.raw_paths, start=1):
        raw_p.write_text(f"Raw body {i}\n" * 10, encoding="utf-8")
    rep = CrawlReport(
        discovered_count=2,
        selected_count=2,
        completed_count=2,
        failed_count=0,
        max_chapters=0,
        scope=ApprovalScope.FULL,
        active_profile_source="shared",
        warnings=[],
    )
    atomic_write_yaml(wf.report, rep)

    ops = WorkspaceOps()
    ops.run_crawl = MagicMock(
        return_value=OperationResult(status=OperationStatus.OK, reason="ok")
    )

    orchestrator = BookOrchestrator(runner=MockRunner(), ops=ops)
    config = OrchestratorConfig(
        workspace_root=wf.root,
        start_at="crawl",
        stop_after="crawl",
        auto_approve=False,
    )

    first_outcome = orchestrator.start(config)
    assert first_outcome.status == "paused"

    # Inject source_scope_digest in run_summary
    run_dir = wf.root / "reports" / "runs" / first_outcome.run_id
    summary_file = run_dir / "run_summary.json"
    summary = json.loads(summary_file.read_text(encoding="utf-8"))
    summary["source_scope_digest"] = "expected_digest_123"
    summary_file.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    # When scope file has different digest or missing, resume blocks
    resumed = orchestrator.resume(wf.root, decision="approve")
    assert resumed.status == "blocked"
    assert "scope" in (resumed.error_message or "").lower()


def test_legacy_run_summary_without_run_policy_resumes_cleanly(tmp_path: Path) -> None:
    wf = build_initialized_workspace(
        tmp_path / "books" / "legacy-summary-book", chapter_count=2
    )
    for i, raw_p in enumerate(wf.raw_paths, start=1):
        raw_p.write_text(f"Raw body {i}\n" * 10, encoding="utf-8")
    rep = CrawlReport(
        discovered_count=2,
        selected_count=2,
        completed_count=2,
        failed_count=0,
        max_chapters=0,
        scope=ApprovalScope.FULL,
        active_profile_source="shared",
        warnings=[],
    )
    atomic_write_yaml(wf.report, rep)

    ops = WorkspaceOps()
    ops.run_crawl = MagicMock(
        return_value=OperationResult(status=OperationStatus.OK, reason="ok")
    )

    orchestrator = BookOrchestrator(runner=MockRunner(), ops=ops)
    config = OrchestratorConfig(
        workspace_root=wf.root,
        start_at="crawl",
        stop_after="crawl",
        auto_approve=False,
    )

    first_outcome = orchestrator.start(config)
    assert first_outcome.status == "paused"

    # Delete run_policy from summary to simulate legacy summary
    run_dir = wf.root / "reports" / "runs" / first_outcome.run_id
    summary_file = run_dir / "run_summary.json"
    summary = json.loads(summary_file.read_text(encoding="utf-8"))
    summary.pop("run_policy", None)
    summary_file.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    # Resume must still work using legacy fallback
    resumed = orchestrator.resume(wf.root, decision="approve")
    assert resumed.status == "completed"


def test_auto_pins_easy() -> None:
    from dich_truyen_agent.orchestrator.models import resolve_easy_policy

    p = resolve_easy_policy({}, {"engine": "auto"}, resume=False)
    assert (p["hybrid_quality_revision"], p["qa_mode"]) == ("easy-v2", "selective")
    assert (
        resolve_easy_policy(p, {}, resume=True)["policy_digest"] == p["policy_digest"]
    )


def test_resolve_easy_policy_matrix(monkeypatch) -> None:
    import pytest
    from dich_truyen_agent.orchestrator.models import resolve_easy_policy

    monkeypatch.delenv("DICH_TRUYEN_HYBRID_QUALITY_PROFILE", raising=False)

    # 1. Default v2.13.0 new run resolves to auto / easy-v2 / selective / auto repair
    default_new = resolve_easy_policy({}, {}, resume=False)
    assert default_new["requested_engine"] == "auto"
    assert default_new["effective_engine"] is None
    assert default_new["hybrid_quality_profile"] == "easy"
    assert default_new["hybrid_quality_revision"] == "easy-v2"
    assert default_new["qa_mode"] == "selective"
    assert default_new["qa_repair"] == "auto"

    # 1b. Explicit agy keeps legacy profile and report-only QA
    agy = resolve_easy_policy({}, {"engine": "agy"}, resume=False)
    assert agy["requested_engine"] == "agy"
    assert agy["effective_engine"] == "agy"
    assert agy["hybrid_quality_profile"] == "legacy"
    assert agy["hybrid_quality_revision"] == "legacy-v2112"
    assert agy["qa_mode"] is None
    assert agy["qa_repair"] == "report"

    # 1c. Legacy resume without engine/profile stays pinned to agy / legacy-v2112
    legacy_resume = resolve_easy_policy({}, {}, resume=True)
    assert legacy_resume["requested_engine"] == "agy"
    assert legacy_resume["effective_engine"] == "agy"
    assert legacy_resume["hybrid_quality_profile"] == "legacy"
    assert legacy_resume["hybrid_quality_revision"] == "legacy-v2112"

    # 2. auto separates requested_engine from undecided effective_engine
    auto_new = resolve_easy_policy({}, {"engine": "auto"}, resume=False)
    assert auto_new["requested_engine"] == "auto"
    assert auto_new["effective_engine"] is None
    assert auto_new["hybrid_quality_profile"] == "easy"
    assert auto_new["qa_repair"] == "auto"

    # 3. Conflicting env profile rejected on new auto run, ignored on resume
    monkeypatch.setenv("DICH_TRUYEN_HYBRID_QUALITY_PROFILE", "balanced")
    with pytest.raises(ValueError, match="Conflicting"):
        resolve_easy_policy({}, {"engine": "auto"}, resume=False)
    resumed_auto = resolve_easy_policy(auto_new, {}, resume=True)
    assert resumed_auto["policy_digest"] == auto_new["policy_digest"]
    monkeypatch.delenv("DICH_TRUYEN_HYBRID_QUALITY_PROFILE", raising=False)

    # 4. Explicit legacy glossary mode rejected with auto or easy
    with pytest.raises(ValueError, match="hybrid-glossary-mode"):
        resolve_easy_policy(
            {}, {"engine": "auto", "hybrid_glossary_mode": "local"}, resume=False
        )
    with pytest.raises(ValueError, match="hybrid-glossary-mode"):
        resolve_easy_policy(
            {},
            {
                "engine": "hybrid",
                "hybrid_quality_profile": "easy",
                "hybrid_glossary_mode": "agy",
            },
            resume=False,
        )

    # 5. Legacy hybrid balanced / legacy resume preserves exact fields
    bal = resolve_easy_policy(
        {"engine": "hybrid", "hybrid_quality_profile": "balanced"},
        {},
        resume=True,
    )
    assert bal["hybrid_quality_revision"] == "balanced-v1"
    assert bal["effective_engine"] == "hybrid"
    assert bal["qa_repair"] == "report"

    # 6. QA-only new run defaults to report
    qa_only = resolve_easy_policy(
        {}, {"start_at": "qa", "stop_after": "qa"}, resume=False
    )
    assert qa_only["qa_repair"] == "report"

    # 7. Unknown revision blocked unless profile explicitly overridden
    with pytest.raises(ValueError, match="Unsupported hybrid quality revision"):
        resolve_easy_policy(
            {"hybrid_quality_profile": "easy", "hybrid_quality_revision": "easy-v99"},
            {},
            resume=True,
        )
    fixed = resolve_easy_policy(
        {"hybrid_quality_profile": "easy", "hybrid_quality_revision": "easy-v99"},
        {"hybrid_quality_profile": "easy"},
        resume=True,
    )
    assert fixed["hybrid_quality_revision"] == "easy-v2"

    # 8. Provenance preserved for MTP/LoRA and chunk overrides
    prov = resolve_easy_policy(
        {
            "engine": "hybrid",
            "hybrid_quality_profile": "easy",
            "llama_mtp_disabled": True,
            "llama_lora": "adapters/test.gguf",
            "hybrid_chunk_threshold_cjk": 7000,
            "hybrid_chunk_threshold_explicit": True,
        },
        {},
        resume=True,
    )
    assert prov["llama_mtp_disabled"] is True
    assert prov["llama_lora"] == "adapters/test.gguf"
    assert prov["hybrid_chunk_threshold_cjk"] == 7000
    assert prov["hybrid_chunk_threshold_explicit"] is True

    # 9. Invalid qa_mode / qa_repair on non-easy rejected
    with pytest.raises(ValueError, match="hybrid-qa-mode"):
        resolve_easy_policy({}, {"engine": "agy", "qa_mode": "full"}, resume=False)
    with pytest.raises(ValueError, match="qa-repair auto"):
        resolve_easy_policy(
            {},
            {
                "engine": "hybrid",
                "hybrid_quality_profile": "legacy",
                "qa_repair": "auto",
            },
            resume=False,
        )


def test_resume_preserves_pinned_easy_v1_revision() -> None:
    from dich_truyen_agent.orchestrator.models import (
        SUPPORTED_EASY_REVISIONS,
        resolve_easy_policy,
        resolve_quality_policy,
    )

    assert SUPPORTED_EASY_REVISIONS == frozenset({"easy-v1", "easy-v2"})

    saved_v1 = {
        "engine": "auto",
        "requested_engine": "auto",
        "hybrid_quality_profile": "easy",
        "hybrid_quality_revision": "easy-v1",
        "qa_mode": "selective",
        "qa_repair": "auto",
    }
    resumed = resolve_easy_policy(saved_v1, {}, resume=True)
    assert resumed["hybrid_quality_revision"] == "easy-v1"

    q_res = resolve_quality_policy(saved_v1, {})
    assert q_res["hybrid_quality_revision"] == "easy-v1"

    fresh = resolve_easy_policy({}, {"engine": "auto"}, resume=False)
    assert fresh["hybrid_quality_revision"] == "easy-v2"

    upgraded = resolve_easy_policy(
        saved_v1, {"hybrid_quality_profile": "easy"}, resume=True
    )
    assert upgraded["hybrid_quality_revision"] == "easy-v2"
