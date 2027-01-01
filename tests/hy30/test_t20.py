import pytest

from tools.hybrid_benchmark.hy30.freeze import (
    digest,
    write_immutable_json,
    write_receipt,
)
from tools.hybrid_benchmark.hy30.t20 import choose_h3, verified_smoke
from tools.hybrid_benchmark.hy30 import t20


def test_t20_selects_complete_candidate_with_near_tie_speed():
    base = {"complete": 5, "mean": 8, "errors": 0, "splits": 1}
    slow = {**base, "slot": 16384, "seconds": 90}
    fast = {**base, "slot": 8192, "seconds": 60, "mean": 7.95}
    assert choose_h3([slow, fast], 5) == fast
    assert choose_h3([slow, {**fast, "mean": 7.8}], 5) == slow
    assert choose_h3([{**fast, "complete": 4}], 5) is None
    assert choose_h3([slow, {**fast, "errors": 1}], 5) == slow


def test_t20_recomputes_smoke_evidence_and_requires_both_slots(tmp_path):
    manifest = {"run_id": "demo", "machine": "windows"}
    inputs = {"manifest": digest(manifest)}
    write_immutable_json(tmp_path / "manifest.json", manifest)
    evidence = {
        "inputs": inputs,
        "attempts": [
            {
                "branch": branch,
                "slot": slot,
                "pass": True,
                "processes": [{"stopped": True}],
            }
            for branch, slot in [("G", 16384), ("T", 8192), ("T", 16384)]
        ],
    }
    path = tmp_path / "smoke-evidence.json"
    write_immutable_json(path, evidence)
    write_receipt(
        tmp_path,
        gate="smoke",
        run_id="demo",
        machine="windows",
        freeze_fp=digest(inputs),
        status="pass",
        evidence=evidence,
    )
    _, _, configs = verified_smoke(tmp_path, "demo")
    assert len(configs) == 3
    path.write_text(
        path.read_text().replace('"pass": true', '"pass": false'), encoding="utf-8"
    )
    with pytest.raises(PermissionError, match="evidence digest"):
        verified_smoke(tmp_path, "demo")


def test_quota_pause_precedes_ledger_intent_and_generation(tmp_path, monkeypatch):
    grader = object.__new__(t20.Grader)
    grader.root = tmp_path
    grader.stage = "dev"
    grader.block = t20.BLOCKS[0]
    grader.scratch = tmp_path / "scratch"
    grader.models = {"escalation": "fixture"}
    grader.guard = object()
    grader.budget = None

    def quota(*args, **kwargs):
        return {"error_code": "quota_pause_weekly", "reset_time": "fixture-reset"}

    monkeypatch.setattr(t20, "_check_quota", quota)
    with t20.Ledger(tmp_path / "ledger.sqlite") as ledger:
        grader.ledger = ledger
        with pytest.raises(t20.QuotaPaused) as error:
            grader.call(670, "label", {"source": "synthetic"})
        assert error.value.reset_time == "fixture-reset"
        assert ledger.states_by_key() == {}
