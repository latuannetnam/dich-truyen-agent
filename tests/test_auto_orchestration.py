from __future__ import annotations

from pathlib import Path

import pytest

from dich_truyen_agent.orchestrator.book_router import resolve_translation_route
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.routing_store import RoutingStore
from dich_truyen_agent.orchestrator.state import create_initial_state
from orchestrator_support import build_crawl_approved_workspace


@pytest.fixture
def graph_case(tmp_path: Path):
    def _run(*, stop: str = "confirmation_pending", override: str | None = None):
        wf = build_crawl_approved_workspace(tmp_path / "auto-book", chapter_count=5)
        cfg = OrchestratorConfig(
            workspace_root=wf.root,
            start_at="translate",
            stop_after="translate",
            engine="auto",
        )
        run_dir = wf.root / "reports" / "runs" / cfg.run_id
        store = RoutingStore(run_dir)
        state = create_initial_state(cfg, run_dir)
        scope = "s" * 64
        confirmed_calls = 0
        promoted_at_boundary = 0

        if stop == "confirmation_pending":
            store.update_scope_state(
                scope,
                {
                    "effective_engine": "hybrid",
                    "streak": 1,
                    "audit_count": 39,
                    "confirmation_pending": {
                        "boundary_chapter": 40,
                        "first_fail_chapter": 20,
                        "epoch": 0,
                        "rescued": True,
                        "samples": [
                            {
                                "chapter_id": 24,
                                "source_offset": [0, 1],
                                "target_offset": [0, 1],
                                "source_hash": "a",
                                "target_hash": "b",
                            },
                            {
                                "chapter_id": 30,
                                "source_offset": [0, 1],
                                "target_offset": [0, 1],
                                "source_hash": "c",
                                "target_hash": "d",
                            },
                            {
                                "chapter_id": 36,
                                "source_offset": [0, 1],
                                "target_offset": [0, 1],
                                "source_hash": "e",
                                "target_hash": "f",
                            },
                        ],
                        "verdict": None,
                    },
                },
            )

        def finish_boundary(_pending: dict) -> dict:
            nonlocal confirmed_calls, promoted_at_boundary
            confirmed_calls += 1
            promoted_at_boundary += 1
            return {"status": "ok", "should_lock": False, "new_streak": 0}

        ctx = {
            "store": store,
            "scope_digest": scope,
            "resume_override": override,
            "finish_confirmation_boundary": finish_boundary,
            "load_calibration": lambda: {"status": "missing"},
        }
        out = resolve_translation_route(state, cfg, ctx)
        return {
            **out,
            "confirmed_calls": confirmed_calls,
            "promoted_at_boundary": promoted_at_boundary,
            "next_engine": out.get("effective_engine"),
        }

    return _run


def test_resume_after_confirmation(graph_case):
    r = graph_case(stop="confirmation_pending", override="agy")
    assert r["confirmed_calls"] == 1 and r["promoted_at_boundary"] == 1
    assert r["next_engine"] == "agy"


def test_missing_calibration_hard_no_llama_probe_quota_and_epoch_override(
    tmp_path: Path,
):
    wf = build_crawl_approved_workspace(tmp_path / "auto-full", chapter_count=10)
    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        start_at="translate",
        stop_after="translate",
        engine="auto",
        seed_chapters=0,
    )
    run_dir = wf.root / "reports" / "runs" / cfg.run_id
    store = RoutingStore(run_dir)
    state = create_initial_state(cfg, run_dir)
    scope = "a" * 64

    # 1. Missing calibration blocks auto cleanly
    miss = resolve_translation_route(
        state,
        cfg,
        {"store": store, "scope_digest": scope, "load_calibration": lambda: None},
    )
    assert miss["status"] == "blocked"
    assert miss["error_code"] == "missing_calibration"
    assert miss["start_llama"] is False

    # 2. Hard book routes to agy and NEVER starts llama
    hard = resolve_translation_route(
        state,
        cfg,
        {
            "store": store,
            "scope_digest": scope,
            "load_calibration": lambda: {"digest": "d"},
            "difficulty_summary": {"label": "hard"},
        },
    )
    assert hard["status"] == "ok"
    assert hard["effective_engine"] == "agy"
    assert hard["start_llama"] is False

    # 3. Uncertain book with quota wait at probe pauses without deciding route
    scope2 = "b" * 64
    probe_q = resolve_translation_route(
        state,
        cfg,
        {
            "store": store,
            "scope_digest": scope2,
            "load_calibration": lambda: {"digest": "d"},
            "difficulty_summary": {"label": "uncertain"},
            "source_review": {"status": "ok", "label": "easy", "confidence": "medium"},
            "run_probe": lambda _ids: [{"chapter_id": 1, "status": "quota_wait_5h"}],
            "next_chapter_id": 1,
            "last_chapter_id": 10,
        },
    )
    assert probe_q["status"] == "quota_wait_5h"
    assert probe_q["effective_engine"] is None

    # 4. Locked agy survives plain/auto resume; explicit hybrid exits in new epoch
    scope3 = "c" * 64
    store.update_scope_state(
        scope3,
        {
            "locked_engine": "agy",
            "effective_engine": "agy",
            "epoch": 0,
            "streak": 2,
            "audit_count": 40,
            "hybrid_quality_profile": "easy",
        },
    )
    locked_res = resolve_translation_route(
        state, cfg, {"store": store, "scope_digest": scope3}
    )
    assert locked_res["effective_engine"] == "agy"
    assert locked_res["routing_epoch"] == 0

    exited = resolve_translation_route(
        state,
        cfg,
        {"store": store, "scope_digest": scope3, "resume_override": "hybrid"},
    )
    assert exited["effective_engine"] == "hybrid"
    assert exited["hybrid_quality_profile"] == "easy"
    assert exited["routing_epoch"] == 1
    assert exited["streak"] == 0 and exited["audit_count"] == 0

    # Repeating the active override does NOT bump epoch or reset counters
    store.update_scope_state(scope3, {"streak": 1, "audit_count": 20})
    repeated = resolve_translation_route(
        state,
        cfg,
        {"store": store, "scope_digest": scope3, "resume_override": "hybrid"},
    )
    assert repeated["routing_epoch"] == 1
    assert repeated["streak"] == 1 and repeated["audit_count"] == 20
