from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pytest

from dich_truyen_agent.orchestrator.easy_pipeline import (
    recover_easy_boundary,
    run_easy_chapter,
)
from dich_truyen_agent.orchestrator.routing_store import RoutingStore


@pytest.fixture
def easy_case(tmp_path: Path):
    def _run(*, crash: str | None = None, resume: bool = False):
        ws = tmp_path / f"ws-{crash or 'clean'}"
        run_dir = ws / "reports" / "runs" / "run-1"
        run_dir.mkdir(parents=True, exist_ok=True)
        store = RoutingStore(run_dir)
        scope = "s" * 64
        promotions = 0
        audit_count = 0
        promoted_hashes: dict[int, str] = {}

        def promote(cid: int, text: str, delta: dict, overlay_hash: str) -> str:
            nonlocal promotions
            promotions += 1
            h = sha256(text.encode("utf-8")).hexdigest()
            promoted_hashes[cid] = h
            if crash == "after_canonical" and promotions == 1:
                raise RuntimeError("crash:after_canonical")
            if crash == "after_glossary" and promotions == 1:
                raise RuntimeError("crash:after_glossary")
            if crash == "after_state" and promotions == 1:
                raise RuntimeError("crash:after_state")
            if crash == "after_cleanup" and promotions == 1:
                raise RuntimeError("crash:after_cleanup")
            return h

        def monitor_audit(_cand: dict) -> dict:
            nonlocal audit_count
            audit_count += 1
            return {"status": "ok", "result": {"score": 8.5, "errors": 0}}

        ctx = {
            "workspace": ws,
            "run_dir": run_dir,
            "scope_digest": scope,
            "epoch": 0,
            "store": store,
            "official_count": 19,
            "streak": 0,
            "raw": "林青走进山门。",
            "ahead": [],
            "locked": {},
            "style": {"name": "tien_hiep"},
            "tail": "Đuôi chương 19.",
            "predecessor_ok": True,
            "slot": 16384,
            "qa_mode": "selective",
            "local_generate": lambda _plan: "Lâm Thanh bước vào sơn môn.",
            "local": None,
            "review": None,
            "audit": lambda raw, vi, _c: {
                "status": "ok",
                "findings": [],
                "coverage": {"complete": True},
                "public_findings": [],
                "usage": {},
            },
            "monitor_audit": monitor_audit,
            "promote": promote,
            "has_promoted_hash": lambda cid: promoted_hashes.get(cid),
        }
        try:
            res = run_easy_chapter(20, ctx)
        except RuntimeError:
            if not resume:
                raise
            recover_easy_boundary(ws, store, scope=scope)
            ctx_resume = {**ctx, "crash": None}
            res = run_easy_chapter(20, ctx_resume)
        return {
            **res,
            "promotions": promotions,
            "audit_count": audit_count,
        }

    return _run


def test_recover_after_state(easy_case):
    r = easy_case(crash="after_state", resume=True)
    assert r["promotions"] == 1 and r["audit_count"] == 1
    assert r["next_chapter"] == 21


@pytest.mark.parametrize(
    "point", ["after_canonical", "after_glossary", "after_cleanup"]
)
def test_recover_all_crash_points(easy_case, point: str):
    r = easy_case(crash=point, resume=True)
    assert r["promotions"] == 1
    assert r["audit_count"] == 1
    assert r["next_chapter"] == 21


def test_missing_predecessor_agy_replacement_and_content_free_trace(tmp_path: Path):
    ws = tmp_path / "ws-edge"
    run_dir = ws / "reports" / "runs" / "run-1"
    store = RoutingStore(run_dir)
    events: list[dict] = []

    class SpyTracer:
        def record_routing_event(self, ev: dict) -> None:
            events.append(ev)

    base = {
        "workspace": ws,
        "run_dir": run_dir,
        "scope_digest": "s" * 64,
        "epoch": 0,
        "store": store,
        "official_count": 0,
        "streak": 0,
        "raw": "林青走进山门。",
        "ahead": [],
        "locked": {},
        "style": {"name": "tien_hiep"},
        "tail": "",
        "slot": 16384,
        "qa_mode": "selective",
        "tracer": SpyTracer(),
        "audit": lambda _r, _v, _c: {
            "status": "ok",
            "findings": [],
            "coverage": {"complete": True},
            "public_findings": [],
            "usage": {},
        },
        "promote": lambda _cid, txt, _d, _oh: sha256(txt.encode("utf-8")).hexdigest(),
    }

    # Missing predecessor blocks chapter > 1
    missing = run_easy_chapter(2, {**base, "predecessor_ok": False})
    assert missing["status"] == "blocked"
    assert missing["error_code"] == "missing_predecessor"

    # Pre-routed agy replacement (via max_local_cjk) keeps L=None, never confuses H0 with L
    replaced = run_easy_chapter(
        2,
        {
            **base,
            "predecessor_ok": True,
            "overrides": {"hybrid_max_local_cjk": 1},
            "agy_translate": lambda _r, _ctx: "Bản dịch agy đầy đủ.",
        },
    )
    assert replaced["status"] == "ok"
    assert replaced["artifacts"]["L"]["hash"] is None
    assert replaced["artifacts"]["H0"]["hash"] == replaced["promotion_hash"]
    # Trace stores digests, never raw Vietnamese/Chinese prose
    assert events
    assert "Bản dịch" not in str(events)
    assert "林青" not in str(events)
    assert "promotion_hash" in events[0]
