from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from dich_truyen_agent.orchestrator.easy_monitor import (
    advance,
    monitor,
    sample_indexes,
)
from dich_truyen_agent.orchestrator.routing_store import RoutingStore


def _cand(cid: int, *, rescued: bool = False, note: bool = False) -> dict:
    txt = f"Nội dung chương {cid}."
    return {
        "chapter_id": cid,
        "text": txt,
        "candidate_hash": sha256(txt.encode("utf-8")).hexdigest(),
        "official": True,
        "is_note": note,
        "already_rescued": rescued,
    }


def _passages(ids: list[int]) -> list[dict]:
    return [
        {
            "chapter_id": i,
            "is_note": False,
            "agy_replaced": False,
            "raw": "林青走进山门。",
            "vi": "Lâm Thanh bước vào sơn môn.",
        }
        for i in ids
    ]


def test_confirmation_threshold():
    assert sample_indexes(19) == (3, 9, 15)
    assert advance(1, False, 1) == (0, False)
    assert advance(1, False, 2) == (2, True)
    assert advance(1, False, None) == (1, False)
    assert advance(1, True, None) == (0, False)


def test_milestones_19_20_21_and_39_40_confirmation_with_ledger_findings(
    tmp_path: Path,
):
    store = RoutingStore(tmp_path / "run")
    scope = "s" * 64
    base_ctx = {
        "store": store,
        "scope_digest": scope,
        "epoch": 0,
        "between_passages": _passages(list(range(21, 40))),
        "prior_passages": _passages(list(range(1, 20))),
    }

    # Ch.19 does not trigger audit
    r19 = monitor(_cand(19), {"official_count": 18, "streak": 0}, base_ctx)
    assert r19["audit_triggered"] is False
    assert r19["official_count"] == 19

    # Ch.20 triggers audit, fails (score 7.0), already rescued -> no duplicate rescue!
    rescue_calls = 0

    def spy_rescue(cand):
        nonlocal rescue_calls
        rescue_calls += 1
        return {"status": "ok", "candidate": cand}

    r20 = monitor(
        _cand(20, rescued=True),
        {"official_count": 19, "streak": 0},
        {
            **base_ctx,
            "monitor_audit": lambda _c: {
                "status": "ok",
                "result": {"score": 7.0, "errors": 0},
            },
            "monitor_rescue": spy_rescue,
        },
    )
    assert r20["audit_triggered"] is True
    assert r20["original_passed"] is False
    assert r20["new_streak"] == 1
    assert rescue_calls == 0

    # Ch.40 fails with 1/3 serious defect -> streak resets, finding STILL recorded!
    r40_one = monitor(
        _cand(40),
        {"official_count": 39, "streak": 1, "first_fail_chapter": 20},
        {
            **base_ctx,
            "monitor_audit": lambda _c: {
                "status": "ok",
                "result": {"score": 6.5, "errors": 1},
            },
            "monitor_rescue": lambda c: {"status": "ok", "candidate": c},
            "confirm": lambda _k, samples: {
                "status": "ok",
                "result": {
                    "passages": [
                        {
                            "chapter_id": samples[0]["chapter_id"],
                            "score": 6.0,
                            "errors": 1,
                            "brackets_ok": True,
                        },
                        {
                            "chapter_id": samples[1]["chapter_id"],
                            "score": 8.5,
                            "errors": 0,
                            "brackets_ok": True,
                        },
                        {
                            "chapter_id": samples[2]["chapter_id"],
                            "score": 8.6,
                            "errors": 0,
                            "brackets_ok": True,
                        },
                    ]
                },
            },
        },
    )
    assert r40_one["new_streak"] == 0
    assert r40_one["should_lock"] is False
    assert r40_one["findings_recorded"] == 1
    assert len(store.list_findings(scope)) == 1


def test_quota_pause_and_missing_context_never_count_as_insufficient_samples(
    tmp_path: Path,
):
    store = RoutingStore(tmp_path / "run")
    scope = "q" * 64
    ctx = {
        "store": store,
        "scope_digest": scope,
        "epoch": 0,
        "between_passages": _passages(list(range(21, 40))),
        "prior_passages": [],
        "monitor_audit": lambda _c: {
            "status": "ok",
            "result": {"score": 6.0, "errors": 1},
        },
        "monitor_rescue": lambda c: {"status": "ok", "candidate": c},
        "confirm": lambda _k, _s: {
            "status": "paused",
            "error_code": "quota_pause_weekly",
        },
    }
    paused = monitor(_cand(40), {"official_count": 39, "streak": 1}, ctx)
    assert paused["status"] == "paused"
    assert paused["confirmation_pending"] is not None
    assert paused["should_lock"] is False

    # Missing context during confirmation blocks rather than returning insufficient_samples
    blocked = monitor(
        _cand(40),
        {
            "official_count": 39,
            "streak": 1,
            "confirmation_pending": paused["confirmation_pending"],
        },
        {
            **ctx,
            "confirm": lambda _k, _s: {
                "status": "ok",
                "result": {"missing_context": True},
            },
        },
    )
    assert blocked["status"] == "blocked"
    assert blocked["error_code"] == "confirmation_missing_context"
    assert blocked["should_lock"] is False
