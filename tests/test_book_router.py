from __future__ import annotations

from pathlib import Path

from dich_truyen_agent.orchestrator.book_router import (
    evaluate_probe_results,
    probe_ids,
    record_route_decision,
    select_route,
    select_source_samples,
)
from dich_truyen_agent.orchestrator.routing_store import RoutingStore


def _prose(cid: int, local: float, hybrid: float, errors: int = 0) -> dict:
    return {
        "chapter_id": cid,
        "status": "ok",
        "is_note": False,
        "local_score": local,
        "hybrid_score": hybrid,
        "final_errors": errors,
    }


def _note(cid: int, passed: bool) -> dict:
    return {
        "chapter_id": cid,
        "status": "ok",
        "is_note": True,
        "note_passed": passed,
        "final_errors": 0,
    }


def test_seed_boundary():
    assert probe_ids(1, 80, 3) == [4, 5, 6, 7, 8]
    assert probe_ids(41, 43, 3) == [41, 42, 43]
    assert select_route({"label": "hard"}, None, []) == "agy"


def test_uncertain_pending_and_high_confidence_skip():
    uncertain = {"label": "uncertain"}
    assert select_route(uncertain, None, []) == "source_review"
    assert select_route(uncertain, {"status": "paused"}, []) == "source_review"
    assert select_route(uncertain, {"label": "hard", "confidence": "high"}, []) == "agy"
    # Medium confidence hard still requires probe
    assert (
        select_route(uncertain, {"label": "hard", "confidence": "medium"}, [])
        == "probe"
    )
    # Even easy source review still requires probe
    assert (
        select_route(uncertain, {"label": "easy", "confidence": "high"}, []) == "probe"
    )
    # Probe pause stays pending, never turns into agy/hybrid decision
    assert (
        select_route(
            uncertain,
            {"label": "easy", "confidence": "high"},
            [{"chapter_id": 4, "status": "quota_wait_5h"}],
        )
        == "probe"
    )


def test_probe_thresholds_notes_and_short_book():
    # Exactly at thresholds passes
    ok_probe = [_prose(4, 7.5, 8.0), _prose(5, 7.5, 8.0), _prose(6, 7.5, 8.0)]
    assert select_route({"label": "uncertain"}, {"label": "easy"}, ok_probe) == "hybrid"

    # Just below threshold fails (no rounding)
    near_miss = [_prose(4, 7.499, 8.0), _prose(5, 7.5, 8.0), _prose(6, 7.5, 8.0)]
    assert select_route({"label": "uncertain"}, {"label": "easy"}, near_miss) == "agy"

    # 2 notes in 5 chapters -> 3 prose still suffices if notes pass
    mixed_ok = [
        _prose(4, 8.0, 8.5),
        _note(5, True),
        _prose(6, 8.0, 8.5),
        _note(7, True),
        _prose(8, 8.0, 8.5),
    ]
    assert evaluate_probe_results(mixed_ok)["passed"] is True

    # Failed note rejects probe
    mixed_bad = [*mixed_ok[:-2], _note(7, False), mixed_ok[-1]]
    assert evaluate_probe_results(mixed_bad)["passed"] is False

    # Fewer than 3 prose chapters -> agy
    too_short = [_prose(4, 9.0, 9.0), _prose(5, 9.0, 9.0), _note(6, True)]
    assert evaluate_probe_results(too_short)["passed"] is False
    assert evaluate_probe_results(too_short)["reason"] == "insufficient_probe_prose"

    # Final error rejects probe
    with_err = [_prose(4, 9.0, 9.0, errors=1), _prose(5, 9.0, 9.0), _prose(6, 9.0, 9.0)]
    assert evaluate_probe_results(with_err)["reason"] == "probe_final_errors"

    # Model/probe error -> agy
    bad_item = [{"chapter_id": 4, "status": "error"}]
    assert select_route({"label": "uncertain"}, {"label": "easy"}, bad_item) == "agy"


def test_source_samples_bounded_and_decision_persisted(tmp_path: Path):
    long_text = "山风吹过古道，少年缓缓前行。" * 120
    chapters = [(i, long_text) for i in range(1, 11)]
    samples = select_source_samples(chapters, hardest_chapter_id=9, max_cjk=800)
    assert [s["chapter_id"] for s in samples] == [1, 6, 9]
    for s in samples:
        assert len([ch for ch in s["excerpt"] if "\u4e00" <= ch <= "\u9fff"]) <= 800

    store = RoutingStore(tmp_path / "run")
    record_route_decision(
        store,
        "s" * 64,
        route="hybrid",
        reason="probe_passed",
        seed_completed=[1, 2, 3],
    )
    loaded = store.load("s" * 64)
    assert loaded["effective_engine"] == "hybrid"
    assert loaded["seed_completed"] == [1, 2, 3]
