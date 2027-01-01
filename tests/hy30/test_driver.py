"""Tests for hy30 BookOrchestrator driver, stage execution, resume, and Mac parent export."""

import json
from types import SimpleNamespace

import pytest

from tools.hybrid_benchmark.hy30.driver import (
    arm,
    block_branch_order,
    execute,
    export_mac_parent_manifest,
    run_block_three_branches,
    run_continuous_40_simulation,
    run_stage,
    strict_label_source,
)
from tools.hybrid_benchmark.hy30.freeze import write_receipt
from tools.hybrid_benchmark.hy30.ledger import Ledger
from tools.hybrid_benchmark.hy30.suite import BLOCKS


def test_arms(tmp_path):
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig

    for branch, local in [("A", False), ("G", True), ("T", False)]:
        cfg = OrchestratorConfig(workspace_root=tmp_path, **arm(branch, local))
        assert cfg.seed_chapters == 0
    assert arm("A", False)["engine"] == "agy"
    assert arm("G", True)["stop_after"] == "translate"
    assert arm("T", True)["hybrid_glossary_mode"] == "off"
    assert arm("T", False)["qa_mode"] == "selective"
    with pytest.raises(ValueError):
        arm("A", True)
    with pytest.raises(ValueError):
        execute("A", False, factory=object(), observer=None, settings={})


def test_strict_label_and_alternating_order_and_mac_export(tmp_path):
    assert strict_label_source({"label": "prose"}) == "prose"
    assert strict_label_source({"label": "author_note"}) == "author_note"
    for bad in ({}, {"label": "unknown"}, {"label": "prose", "extra": 1}, "prose"):
        with pytest.raises(ValueError):
            strict_label_source(bad)

    o0 = block_branch_order(0, 123)
    o1 = block_branch_order(1, 123)
    assert o0 == (o1[1], o1[0])

    out = export_mac_parent_manifest(
        tmp_path,
        parent_freeze_digest="f" * 64,
        file_hashes={"G": "g", "T": "t"},
        sampler={"temperature": 0.7},
    )
    data = json.loads(out.read_text(encoding="utf-8"))
    assert len(data["blocks"]) == 2
    assert data["unlocks_windows_continuous"] is False
    assert "C:\\" not in out.read_text(encoding="utf-8")


def test_three_branch_block_halt_and_resume_skips_completed_a(tmp_path):
    blk = BLOCKS[2]
    calls: list[str] = []
    attempt_num = {"T": 0}

    def branch_exec(branch, _blk, _seed):
        calls.append(branch)
        if branch == "T":
            attempt_num["T"] += 1
            if attempt_num["T"] == 1:
                return {
                    "status": "incomplete",
                    "failed_chapter": 167,
                    "reason": "missing_local",
                }
        return {"status": "ok", "chapters": list(_blk.ids)}

    with Ledger(tmp_path / "ledger.sqlite") as led:
        r1 = run_block_three_branches(
            run_id="r1",
            machine="windows",
            phase="hybrid45",
            block=blk,
            local=False,
            seed=1,
            ledger=led,
            branch_exec=branch_exec,
        )
        assert r1["status"] == "incomplete"
        assert "H" not in r1["branches"]
        calls.clear()
        # Simulate A having already completed before resume.
        r2 = run_block_three_branches(
            run_id="r1",
            machine="windows",
            phase="hybrid45",
            block=blk,
            local=False,
            seed=1,
            ledger=led,
            branch_exec=branch_exec,
        )
        assert r2["status"] == "ok"
        assert "A" not in calls
        assert calls == ["T"]


def test_continuous_40_milestones_and_stage_gating(tmp_path):
    cont = BLOCKS[-1]
    res = run_continuous_40_simulation(
        block=cont,
        chapter_eval=lambda cid: {
            "chapter": cid,
            "label": "prose",
            "delta_L": -0.05,
            "delta_H": -0.02,
        },
    )
    assert res["count"] == 40
    assert set(res["milestones"].keys()) == {"1019", "1039"}

    args = SimpleNamespace(
        run="demo", machine="windows", stage="continuous", resume=False
    )
    code, summary = run_stage(args, run_root=tmp_path)
    assert code == 3 and "missing_prerequisite" in summary["reason"]

    # hybrid45 with interval=pending still blocks continuous.
    write_receipt(
        tmp_path,
        gate="hybrid45",
        run_id="demo",
        machine="windows",
        freeze_fp="fp",
        status="pass",
        evidence={"ok": True},
        interval="pending",
    )
    code2, summary2 = run_stage(args, run_root=tmp_path)
    assert (
        code2 == 3 and "freeze" in summary2["reason"] or "missing" in summary2["reason"]
    )


def test_run_stage_rejects_forged_receipt_and_resume_unknown_usage(tmp_path):
    # Forged bare status="pass" receipt without freeze/digest must be blocked (C1).
    (tmp_path / "receipts").mkdir(parents=True, exist_ok=True)
    (tmp_path / "receipts" / "hybrid45.json").write_text(
        json.dumps({"status": "pass", "interval": "equivalent"}), encoding="utf-8"
    )
    args = SimpleNamespace(
        run="demo", machine="windows", stage="continuous", resume=False
    )
    code, s = run_stage(args, run_root=tmp_path)
    assert code == 3

    # Dangling intent / unknown_usage blocks blind retry in run_block_three_branches (I9).
    blk = BLOCKS[2]
    with Ledger(tmp_path / "unk.sqlite") as led:
        from tools.hybrid_benchmark.hy30.ledger import make_key

        k = make_key(
            "r1", "windows", "hybrid45", blk.key, "T", blk.start, "block", "run", 1
        )
        led.record(k, "intent", {"block": blk.key, "branch": "T"})
        calls = []
        out = run_block_three_branches(
            run_id="r1",
            machine="windows",
            phase="hybrid45",
            block=blk,
            local=False,
            seed=1,
            block_index=1,
            ledger=led,
            branch_exec=lambda b, _blk, _s: calls.append(b) or {"status": "ok"},
        )
        assert out["status"] == "incomplete"
        assert "T" not in calls
        assert out["branches"]["T"]["reason"] == "unknown_usage"

    # Hybrid mode pauses immediately on quota pause without running branch A (I9).
    with Ledger(tmp_path / "pause.sqlite") as led:
        calls2 = []

        def pause_first(branch, _blk, _s):
            calls2.append(branch)
            return {"status": "paused", "reason": "quota_pause_weekly"}

        out2 = run_block_three_branches(
            run_id="r2",
            machine="windows",
            phase="hybrid45",
            block=blk,
            local=False,
            seed=1,
            block_index=0,
            ledger=led,
            branch_exec=pause_first,
        )
        assert out2["status"] == "incomplete"
        assert "A" not in calls2
