from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pytest

from dich_truyen_agent.orchestrator.routing_store import RoutingStore, make_op_key


@pytest.fixture
def store(tmp_path: Path) -> RoutingStore:
    run_dir = tmp_path / "reports" / "runs" / "run-1"
    run_dir.mkdir(parents=True)
    return RoutingStore(run_dir)


@pytest.fixture
def evidence() -> dict:
    return {
        "scope_digest": "s" * 64,
        "epoch": 0,
        "chapter_id": 20,
        "phase": "monitor",
        "attempt": 1,
        "input_hash": sha256(b"chapter-20-input").hexdigest(),
        "translation_hash": sha256(b"chapter-20-vi").hexdigest(),
    }


def test_commit_is_idempotent(store: RoutingStore, evidence: dict):
    store.reserve("c20", evidence)
    store.finish("c20", {"decision": "pass"})
    assert store.commit_chapter("c20", evidence)
    assert not store.commit_chapter("c20", evidence)


def test_crash_after_commit_reconstructs_projections_and_cross_run_lock(
    tmp_path: Path, evidence: dict
):
    ws = tmp_path / "ws"
    run1_dir = ws / "reports" / "runs" / "run-1"
    store1 = RoutingStore(run1_dir)
    key = make_op_key(
        evidence["scope_digest"], 0, 40, "confirm", 1, evidence["input_hash"]
    )
    store1.reserve(key, {**evidence, "chapter_id": 40, "phase": "confirm"})
    store1.finish(
        key,
        {"decision": "lock_agy"},
        usage=None,
        usage_unknown=True,
    )
    assert store1.commit_chapter(
        key,
        {**evidence, "chapter_id": 40, "locked_engine": "agy", "streak": 2},
    )

    # Simulate crash after commit before projections were written, then reconstruct.
    assert not (ws / "reports" / "difficulty.yaml").exists()
    out = store1.reconstruct_projections(ws, evidence["scope_digest"])
    assert out["routing_jsonl"].is_file()
    assert out["difficulty_yaml"].is_file()
    assert out["pointer"].is_file()

    # Unknown usage is kept distinct from zero.
    loaded = store1.load(evidence["scope_digest"])
    assert loaded["unknown_usage_count"] == 1
    assert loaded["usage_totals"] == {}

    # Opening a new run in the same workspace still observes the agy lock.
    run2_dir = ws / "reports" / "runs" / "run-2"
    _ = RoutingStore(run2_dir)
    lock = RoutingStore.load_workspace_lock(ws, evidence["scope_digest"])
    assert lock["locked_engine"] == "agy"
    assert lock["last_committed_chapter"] == 40


def test_rejects_mismatched_digest_and_raw_content(store: RoutingStore, evidence: dict):
    store.reserve("k1", evidence)
    with pytest.raises(ValueError, match="digest mismatch"):
        store.reserve("k1", {**evidence, "attempt": 2})

    with pytest.raises(ValueError, match="forbidden"):
        store.reserve("k2", {**evidence, "text": "raw chapter prose"})

    with pytest.raises(KeyError, match="not reserved"):
        store.finish("missing", {"decision": "pass"})

    store.finish("k1", {"decision": "pass"})
    store.commit_chapter("k1", evidence)
    with pytest.raises(ValueError, match="evidence mismatch"):
        store.commit_chapter("k1", {**evidence, "translation_hash": "0" * 64})


def test_append_audit_populates_routing_jsonl(tmp_path: Path, evidence: dict):
    import json

    ws = tmp_path / "ws-audit"
    run_dir = ws / "reports" / "runs" / "run-1"
    s = RoutingStore(run_dir)
    scope = evidence["scope_digest"]
    s.append_audit(scope, "route_decision", {"route": "hybrid", "reason": "auto_easy"})
    out = s.write_projections(ws, scope)
    lines = out["routing_jsonl"].read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["event"] == "route_decision"
    assert row["payload"] == {"route": "hybrid", "reason": "auto_easy"}


def test_resolve_findings_marks_rows_resolved_and_skips_in_merge(
    tmp_path: Path, evidence: dict
):
    from dich_truyen_agent.models import QAReport
    from dich_truyen_agent.qa import merge_ledger_findings

    s = RoutingStore(tmp_path / "run-resolve")
    scope = evidence["scope_digest"]
    s.record_finding(
        scope_digest=scope,
        chapter_id=131,
        content_hash="oldhash",
        source_hash="srchash",
        severity="error",
        reason_code="confirmation_serious_defect",
        payload={"score": 6.5, "errors": 1},
    )
    assert len(s.list_findings(scope, include_resolved=False)) == 1
    # Even if caller passes resolved findings, merge_ledger_findings ignores them
    assert s.resolve_findings(scope, [131]) == 1
    assert s.list_findings(scope, include_resolved=False) == []

    all_findings = s.list_findings(scope, include_resolved=True)
    rep = QAReport(
        schema_version=1,
        generated_at="2026-12-30T00:00:00",
        summary={
            "total_chapters": 1,
            "findings_count": 0,
            "error_count": 0,
            "warning_count": 0,
            "passed": True,
        },
        findings=[],
    )
    merged = merge_ledger_findings(rep, all_findings, {131: "newhash"})
    assert merged.summary["error_count"] == 0
    assert merged.summary["passed"] is True
