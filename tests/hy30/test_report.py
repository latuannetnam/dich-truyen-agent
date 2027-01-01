"""Tests for read-only deterministic replay and allowlisted public reporting."""

import json
from pathlib import Path

import pytest

from tools.hybrid_benchmark.hy30.freeze import (
    build_main_freeze,
    seal_appendix,
    write_immutable_json,
)
from tools.hybrid_benchmark.hy30.ledger import Ledger, make_key
from tools.hybrid_benchmark.hy30.report import public_summary, replay
from tools.hybrid_benchmark.hy30.suite import BLOCKS


def _build_synthetic_run(run_root: Path, *, include_h: bool = True) -> str:
    run_root.mkdir(parents=True, exist_ok=True)
    freeze_obj = build_main_freeze(
        {
            "head": "abc1234",
            "manifest": [{"phase": "main"}],
            "models": {"G": "g", "T": "t", "draft": "d"},
            "template": "tpl",
            "tokenizer": "tok",
            "sampler": {"G": {"temperature": 0.2}, "T": {"temperature": 0.7}},
            "slot": {"G": 16384, "T": 8192},
            "runtime": {"build": "b1"},
            "machine": "windows",
            "seed": 20261231,
            "grader": {"rev1": "m1", "rev2": "m2", "judge": "m3"},
            "policy": "easy-v2",
            "budget": {"cap": 4096},
            "rubric": "v2120",
            "candidate_digest": "c" * 64,
            "pilot_receipt_digest": "p" * 64,
        }
    )
    fp = freeze_obj["freeze_digest"]
    write_immutable_json(run_root / "freeze.json", freeze_obj)

    with Ledger(run_root / "ledger.sqlite") as led:
        k = make_key("r1", "windows", "local45", "b1", "G", 165, "all", "translate", 1)
        led.record(k, "intent", {"input_digest": "a" * 64})
        led.record(k, "result", {"tokens": 100, "seconds": 1.0})

    (run_root / "lineage.jsonl").write_text(
        json.dumps(
            {
                "machine": "windows",
                "phase": "hybrid45" if include_h else "local45",
                "block": "main:165-169",
                "book": "gz",
                "chapter": 165,
                "branch": "G",
                "stage": "L",
                "content_hash": "0" * 64,
                "source_hash": "0" * 64,
                "seed": 20261231,
                "glossary_hash": "0" * 64,
                "tail_hash": "0" * 64,
                "origin": "local",
                "event_ids": ["e1"],
                "check_status": "ok",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    main_blocks = tuple(b for b in BLOCKS if b.phase == "main")
    source_hashes = {}
    labels = {}
    ratings = []
    for bi, blk in enumerate(main_blocks):
        for cid in blk.ids:
            sh = f"{bi:02d}{cid:04d}".ljust(64, "0")
            source_hashes[f"{blk.book}:{cid}"] = sh
            labels[f"{blk.book}:{cid}"] = "prose"
            for stage in ("L", "H") if include_h else ("L",):
                for branch in ("G", "T"):
                    ratings.append(
                        {
                            "machine": "windows",
                            "freeze": fp,
                            "block": blk.key,
                            "book": blk.book,
                            "chapter": cid,
                            "stage": stage,
                            "branch": branch,
                            "label": "prose",
                            "status": "scored",
                            "score": 8.0,
                            "vector": [8.0] * 5,
                            "errors": 0,
                            "raw_cjk": 1000,
                            "source_hash": sh,
                        }
                    )
    seal_appendix(
        run_root, "main", phase="main", source_hashes=source_hashes, labels=labels
    )
    (run_root / "ratings").mkdir(exist_ok=True)
    (run_root / "ratings" / "resolved.json").write_text(
        json.dumps(ratings), encoding="utf-8"
    )
    if include_h:
        (run_root / "operational_inputs.json").write_text(
            json.dumps(
                {
                    "t_speed": 100.0,
                    "g_speed": 100.0,
                    "tokens_t": 10,
                    "tokens_g": 12,
                    "tokens_a": 100,
                    "rescue_t": 0.0,
                    "rescue_g": 0.0,
                }
            ),
            encoding="utf-8",
        )
    return fp


def test_only_aggregate_fields():
    row = public_summary(
        {
            "gate": "local45",
            "status": "incomplete",
            "eligible": 45,
            "paired": 44,
            "raw": "PRIVATE",
        }
    )
    assert "raw" not in row
    with pytest.raises(ValueError):
        public_summary({**row, "status": "pass"})
    with pytest.raises(ValueError):
        public_summary(
            {
                "gate": "local45",
                "status": "fail",
                "eligible": 45,
                "paired": 45,
                "delta_L": float("nan"),
            }
        )
    with pytest.raises(ValueError):
        public_summary(
            {
                "gate": "local45",
                "status": "fail",
                "eligible": 45,
                "paired": 45,
                "verdict": "C:/secret",
            }
        )


def test_replay_is_deterministic_readonly_and_detects_tampering(tmp_path):
    run_root = tmp_path / "run"
    _build_synthetic_run(run_root, include_h=True)

    code1, pub1 = replay(run_root)
    assert code1 == 0 and pub1["status"] == "pass" and pub1["verdict"] == "equivalent"
    m1 = (run_root / "metrics.json").read_bytes()
    d1 = (run_root / "decision.json").read_bytes()

    code2, pub2 = replay(run_root)
    assert code2 == 0 and pub2 == pub1
    assert (run_root / "metrics.json").read_bytes() == m1
    assert (run_root / "decision.json").read_bytes() == d1

    # Tampering with resolved rating flips decision_digest -> exit 3.
    r_path = run_root / "ratings" / "resolved.json"
    tampered = json.loads(r_path.read_text(encoding="utf-8"))
    tampered[0]["score"] = 5.0
    r_path.write_text(json.dumps(tampered), encoding="utf-8")
    code3, s3 = replay(run_root)
    assert code3 == 3 and s3["reason"] in {
        "metrics_digest_mismatch",
        "decision_digest_mismatch",
    }


def test_replay_missing_evidence_returns_3(tmp_path):
    code, s = replay(tmp_path / "absent")
    assert code == 3 and s["reason"] == "missing_run_root"
    run_root = tmp_path / "partial"
    _build_synthetic_run(run_root, include_h=False)
    (run_root / "lineage.jsonl").unlink()
    code2, s2 = replay(run_root)
    assert code2 == 3 and s2["reason"] == "missing_lineage"


def test_replay_checks_t_h_bracket_note_route_switch_and_readonly_metrics(tmp_path):
    # C2: T H bracket failure must fail Gate 3 on replay.
    r1 = tmp_path / "bk"
    _build_synthetic_run(r1, include_h=True)
    rp = r1 / "ratings" / "resolved.json"
    rows = json.loads(rp.read_text(encoding="utf-8"))
    for row in rows:
        if row["stage"] == "H" and row["branch"] == "T":
            row["brackets_ok"] = False
            break
    rp.write_text(json.dumps(rows), encoding="utf-8")
    code, pub = replay(r1)
    assert code == 0 and pub["status"] == "fail" and pub["unlocks_continuous"] is False

    # C3: replay(write_outputs=False) fails if decision.json/metrics.json missing or tampered.
    r2 = tmp_path / "ro"
    _build_synthetic_run(r2, include_h=True)
    assert replay(r2, write_outputs=False)[0] == 3
    assert replay(r2, write_outputs=True)[0] == 0
    (r2 / "metrics.json").write_text("{}", encoding="utf-8")
    assert replay(r2, write_outputs=False)[0] == 3
    assert replay(r2, write_outputs=True)[0] == 3

    # C3: missing appendices must fail closed.
    r3 = tmp_path / "noapp"
    _build_synthetic_run(r3, include_h=False)
    for f in (r3 / "appendices").glob("*.json"):
        f.unlink()
    assert replay(r3)[0] == 3

    # I12: non-enum gate/verdict/interval and string delta_L rejected in public_summary.
    with pytest.raises(ValueError):
        public_summary(
            {"gate": "free text", "status": "fail", "eligible": 45, "paired": 45}
        )
    with pytest.raises(ValueError):
        public_summary(
            {
                "gate": "hybrid45",
                "status": "fail",
                "eligible": 45,
                "paired": 45,
                "verdict": "secret",
            }
        )
    with pytest.raises(ValueError):
        public_summary(
            {
                "gate": "hybrid45",
                "status": "fail",
                "eligible": 45,
                "paired": 45,
                "delta_L": "not-a-num",
            }
        )
