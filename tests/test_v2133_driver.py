from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.runners.agy import AgyRunner
from tools.hybrid_benchmark.v2133.driver import (
    ExperimentBinding,
    SegmentLedgerChain,
    prepare_bound_b,
    run_bound,
    seal,
    seal_phase_receipt,
    verify,
    verify_phase_receipt,
    verify_slice_workspace,
)
from tools.hybrid_benchmark.v2133.policy import Arm, Manifest


def test_freeze_is_immutable(tmp_path):
    path = tmp_path / "freeze.json"
    key = seal(path, {"candidate": "abc"})
    assert verify(path, key)["candidate"] == "abc"
    with pytest.raises(FileExistsError):
        seal(path, {"candidate": "x"})
    with pytest.raises(ValueError):
        verify(path, "wrong")
    # Corrupted file after crash fails verify
    path.write_text("{truncated", encoding="utf-8")
    with pytest.raises(ValueError, match="receipt mismatch"):
        verify(path, key)


def test_phase_receipt_chain_and_tamper_rejection(tmp_path):
    sha_b = "b" * 40
    off_p = tmp_path / "offline.json"
    off_h = seal_phase_receipt(
        off_p, phase="offline", candidate_sha=sha_b, payload={"tests": 100}
    )
    dev_p = tmp_path / "dev.json"
    dev_h = seal_phase_receipt(
        dev_p,
        phase="dev",
        candidate_sha=sha_b,
        payload={"s1": "ok"},
        parent_path=off_p,
        parent_sha256=off_h,
    )
    verify_phase_receipt(
        dev_p,
        expected_sha256=dev_h,
        expected_phase="dev",
        expected_candidate_sha=sha_b,
        expected_parent_sha256=off_h,
    )
    # Candidate SHA mismatch rejected
    with pytest.raises(ValueError, match="candidate SHA mismatch"):
        seal_phase_receipt(
            tmp_path / "freeze.json",
            phase="freeze",
            candidate_sha="c" * 40,
            payload={},
            parent_path=dev_p,
            parent_sha256=dev_h,
        )
    # Wrong parent digest rejected
    with pytest.raises(ValueError, match="chain mismatch"):
        verify_phase_receipt(
            dev_p,
            expected_sha256=dev_h,
            expected_phase="dev",
            expected_candidate_sha=sha_b,
            expected_parent_sha256="0" * 64,
        )


def _make_slice_ws(tmp_path: Path, arm_id: str = "B0"):
    bench = tmp_path / ".tmp-bench" / "v2133"
    ws = bench / "dev" / "rep1" / arm_id / "ws"
    (ws / "raw").mkdir(parents=True)
    (ws / "reports").mkdir(parents=True)
    raw1 = ws / "raw" / "ch10.txt"
    raw1.write_bytes(b"chapter-10")
    receipt = {
        "book": "demo",
        "group": "dev",
        "start": 10,
        "end": 10,
        "predecessor": 9,
        "snapshot": 9,
        "lookahead": [11],
        "copied_hashes": {
            "raw/ch10.txt": sha256(b"chapter-10").hexdigest(),
        },
    }
    (ws / "reports" / "benchmark-scope.json").write_text(
        json.dumps(receipt), encoding="utf-8"
    )
    digest = "a" * 64
    git_sha = "f" * 40
    manifest = (
        None
        if arm_id == "A"
        else Manifest(
            run="r1",
            source_scope=digest,
            epoch=0,
            revision=0,
            arm_id=arm_id,
            base_sha=git_sha,
            candidate_sha=git_sha,
            suite=digest,
            policy=digest,
            model="gemini-test",
            settings=digest,
            prompt=digest,
            runtime=digest,
            grader=digest,
            seed=20270101,
            arm=Arm(staging_recovery=True),
        )
    )
    return bench, ws, ws.relative_to(bench), manifest


def test_verify_slice_and_prepare_bound_b_vs_a(tmp_path):
    bench, ws_b, rel_b, manifest_b = _make_slice_ws(tmp_path, "B0")
    verified_b = verify_slice_workspace(
        ws_b,
        bench,
        {rel_b: manifest_b},
        claimed=manifest_b,
        translated_lookahead_ids=[11],
    )
    assert verified_b["graded_chapter_ids"] == [10]
    assert verified_b["scheduled_chapter_ids"] == [10, 11]
    assert 9 not in verified_b["scheduled_chapter_ids"]

    runner_b = AgyRunner(executable="unused")
    assert not hasattr(runner_b, "reader_experiment")
    bound_runner, factory_b = prepare_bound_b(
        verified_binding=verified_b,
        runner=runner_b,
        run_dir=ws_b / "reports" / "runs" / "r1",
        lock_checker=lambda: True,
    )
    assert isinstance(bound_runner.reader_experiment, ExperimentBinding)
    assert bound_runner.reader_experiment.chapter_ids == frozenset({10, 11})
    assert callable(factory_b)

    # Tampered copied file hash rejected
    (ws_b / "raw" / "ch10.txt").write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="hash mismatch"):
        verify_slice_workspace(ws_b, bench, {rel_b: manifest_b}, resume=True)

    # Arm A binding never attaches reader_experiment
    bench_a, ws_a, rel_a, _ = _make_slice_ws(tmp_path / "arm_a", "A")
    verified_a = verify_slice_workspace(ws_a, bench_a, {rel_a: None})
    assert verified_a["arm"] is None
    assert verified_a["bound_digest"] is None
    with pytest.raises(ValueError, match="verified B binding"):
        prepare_bound_b(
            verified_binding=verified_a,
            runner=AgyRunner(executable="unused"),
            run_dir=ws_a / "run",
            lock_checker=lambda: True,
        )


def test_run_bound_guards_root_guard_runner_and_long_tang_seed(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = OrchestratorConfig(
        run_id="00000000-0000-4000-8000-000000000001",
        workspace_root=ws,
        seed_chapters=0,
        start_at="translate",
        stop_after="qa",
    )
    runner = AgyRunner(executable="unused")
    guard = object()

    with pytest.raises(ValueError, match="invalid workspace or guard"):
        run_bound(cfg, runner, None, None, guard)
    with pytest.raises(ValueError, match="invalid workspace or guard"):
        run_bound(cfg, runner, None, ws, None)
    with pytest.raises(ValueError, match="invalid workspace or guard"):
        run_bound(cfg, runner, None, tmp_path, guard)
    with pytest.raises(ValueError, match="quota protection"):
        run_bound(cfg, object(), None, ws, guard)
    with pytest.raises(ValueError, match="seed_chapters=3"):
        run_bound(cfg, runner, None, ws, guard, is_full_long_tang=True)

    cfg_full = cfg.model_copy(update={"seed_chapters": 3})
    with patch(
        "dich_truyen_agent.orchestrator.orchestrator.BookOrchestrator.start",
        return_value="ok",
    ) as start_mock:
        assert (
            run_bound(cfg_full, runner, None, ws, guard, is_full_long_tang=True) == "ok"
        )
        assert start_mock.call_count == 1


def test_segment_ledger_chain_separates_categories_and_blocks_unknown(tmp_path):
    chain = SegmentLedgerChain(tmp_path / "segs")

    def row(cat, inp, out, cr, unk=False):
        return {
            "category": cat,
            "usage_unknown": unk,
            "usage": None
            if unk
            else {
                "input_tokens": inp,
                "output_tokens": out,
                "cache_read_tokens": cr,
                "total_tokens": inp + out,
            },
        }

    chain.seal_segment(
        run_id="seg-1",
        rows=[row("production", 100, 20, 500), row("grading", 50, 10, 0)],
    )
    chain.seal_segment(
        run_id="seg-2",
        rows=[row("production", 200, 30, 800), row("shadow", 10, 5, 0)],
    )
    summary = chain.reconcile_all(expected_production_total=350)
    assert summary["segments"] == 2
    assert summary["by_category"]["production"]["total_tokens"] == 350
    assert summary["by_category"]["grading"]["total_tokens"] == 60
    assert summary["by_category"]["shadow"]["total_tokens"] == 15

    # Ambiguous send fails closed
    with pytest.raises(ValueError, match="usage_unknown"):
        chain.seal_segment(run_id="seg-3", rows=[], ambiguous_send=True)
    # Unknown usage row fails closed
    with pytest.raises(ValueError, match="usage_unknown"):
        chain.seal_segment(run_id="seg-4", rows=[row("production", 0, 0, 0, unk=True)])


def test_legacy_a_usage_adapter_against_real_checkout_a(tmp_path):
    repo_root = Path(__file__).resolve().parents[1]
    checkout_a_src = repo_root.parent / "v2133-reader-first-a" / "src"
    if not checkout_a_src.is_dir():
        pytest.skip("checkout A worktree not present")

    script = f"""
import io, json, sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, r"{checkout_a_src}")
sys.path.insert(0, r"{repo_root}")

import dich_truyen_agent
assert Path(dich_truyen_agent.__file__).resolve().is_relative_to(Path(r"{checkout_a_src}").resolve())

from dich_truyen_agent.orchestrator.runners.agy import AgyRunner
from tools.hybrid_benchmark.v2133.driver import LegacyAUsageAdapter

def make_proc(events):
    p = MagicMock()
    p.stdin = io.StringIO()
    p.stdout = io.StringIO("".join(json.dumps(e) + "\\n" for e in events))
    p.stderr = io.BytesIO()
    p.poll.return_value = 0
    return lambda *a, **k: p

def res_evt(inp, out, cr, status="SUCCESS"):
    return {{"event": "result", "result": {{
        "status": status,
        "conversation_id": "a-conv",
        "usage": {{"input_tokens": inp, "output_tokens": out, "cache_read_tokens": cr, "total_tokens": inp + out}},
    }}}}

tmp = Path(r"{tmp_path}")
# 1. Valid two-turn delta reconciliation
a1 = LegacyAUsageAdapter(AgyRunner(executable="unused"), tmp / "a1.jsonl")
with a1.open_translation_session(workspace=tmp, proc_factory=make_proc([res_evt(10, 5, 100), res_evt(30, 12, 250)])) as s:
    s.send_turn("t1")
    s.send_turn("t2")
assert a1.reconcile() == 42

# 2. Backward cumulative counter -> usage_unknown
a2 = LegacyAUsageAdapter(AgyRunner(executable="unused"), tmp / "a2.jsonl")
with a2.open_translation_session(workspace=tmp, proc_factory=make_proc([res_evt(30, 12, 250), res_evt(10, 5, 100)])) as s:
    s.send_turn("t1")
    s.send_turn("t2")
try:
    a2.reconcile()
    raise AssertionError("expected usage_unknown for backward counter")
except ValueError as exc:
    assert "usage_unknown" in str(exc)

# 3. Missing cumulative_usage -> usage_unknown
a3 = LegacyAUsageAdapter(AgyRunner(executable="unused"), tmp / "a3.jsonl")
with a3.open_translation_session(workspace=tmp, proc_factory=make_proc([{{"event": "result", "result": {{"status": "SUCCESS", "conversation_id": "c"}}}}])) as s:
    s.send_turn("t1")
try:
    a3.reconcile()
    raise AssertionError("expected usage_unknown for missing usage")
except ValueError as exc:
    assert "usage_unknown" in str(exc)

# 4. Timeout (EOF before result) -> usage_unknown
a4 = LegacyAUsageAdapter(AgyRunner(executable="unused"), tmp / "a4.jsonl")
with a4.open_translation_session(workspace=tmp, proc_factory=make_proc([])) as s:
    s.send_turn("t1")
try:
    a4.reconcile()
    raise AssertionError("expected usage_unknown for EOF/timeout")
except ValueError as exc:
    assert "usage_unknown" in str(exc)

print("CHECKOUT_A_ADAPTER_OK")
"""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "CHECKOUT_A_ADAPTER_OK" in proc.stdout
