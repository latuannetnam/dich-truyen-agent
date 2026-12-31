"""Tests for preserving H0 pre-QA snapshots and lineage integrity."""

from hashlib import sha256
import json

import pytest

from tools.hybrid_benchmark.hy30.evidence import (
    append_lineage,
    collect_hybrid_evidence,
    read_pair,
    read_pair_lf,
    rescued_cjk_union,
    save_pre_qa_snapshot_once,
    store_artifact,
)


def _h(s: str) -> str:
    return sha256(s.encode("utf-8")).hexdigest()


def test_never_substitute_h(tmp_path):
    final = tmp_path / "final"
    final.write_bytes(b"final")
    h = sha256(b"final").hexdigest()
    with pytest.raises(ValueError):
        read_pair(tmp_path / "missing", final, h, h)
    snap = tmp_path / "before"
    snap.write_bytes(b"draft")
    assert read_pair(snap, final, sha256(b"draft").hexdigest(), h) == (
        b"draft",
        b"final",
    )


def test_lf_normalization_and_no_overwrite_on_resume(tmp_path):
    snap = tmp_path / "ch-0001.txt"
    final = tmp_path / "final.txt"
    d1 = save_pre_qa_snapshot_once(snap, "line1\r\nline2")
    assert d1 == _h("line1\nline2")
    # Same content is idempotent; differing content is rejected.
    assert save_pre_qa_snapshot_once(snap, "line1\nline2") == d1
    with pytest.raises(ValueError, match="overwrite rejected"):
        save_pre_qa_snapshot_once(snap, "changed")
    final.write_bytes(b"line1\r\nline2_qa")
    b, a = read_pair_lf(snap, final, _h("line1\nline2"), _h("line1\nline2_qa"))
    assert b == "line1\nline2" and a == "line1\nline2_qa"


def test_collect_hybrid_evidence_changed_same_rollback_and_exempt_note(tmp_path):
    ws = tmp_path / "ws"
    run_id = "r1"
    snap_dir = ws / "reports" / "runs" / run_id / "pre_qa_snapshots"
    snap_dir.mkdir(parents=True)
    prov_path = ws / "reports" / "easy-provenance.json"
    final = ws / "final.txt"

    # Case 1: H0 != H
    (snap_dir / "ch-0001.txt").write_text("h0 text", encoding="utf-8")
    final.write_text("h text", encoding="utf-8")
    prov_path.write_text(
        json.dumps(
            {
                "1": {
                    "promoted_sha256": _h("h0 text"),
                    "qa_audited_sha256": _h("h text"),
                    "is_note": False,
                },
                "2": {
                    "promoted_sha256": _h("same"),
                    "qa_audited_sha256": _h("same"),
                    "is_note": False,
                },
                "3": {
                    "promoted_sha256": _h("note"),
                    "is_note": True,
                },
            }
        ),
        encoding="utf-8",
    )
    ev1 = collect_hybrid_evidence(ws, run_id, 1, final)
    assert ev1["changed_by_qa"] is True
    assert ev1["h0_text"] == "h0 text" and ev1["h_text"] == "h text"

    # Case 2: H0 == H
    (snap_dir / "ch-0002.txt").write_text("same", encoding="utf-8")
    final2 = ws / "final2.txt"
    final2.write_text("same", encoding="utf-8")
    ev2 = collect_hybrid_evidence(ws, run_id, 2, final2)
    assert ev2["changed_by_qa"] is False

    # Case 3: Exempt note with observer snapshot
    obs_snap = tmp_path / "obs_note.txt"
    obs_snap.write_text("note", encoding="utf-8")
    final3 = ws / "final3.txt"
    final3.write_text("note", encoding="utf-8")
    ev3 = collect_hybrid_evidence(
        ws, run_id, 3, final3, observer_snapshot_path=obs_snap, qa_exempt=True
    )
    assert ev3["qa_exempt"] is True and ev3["h0_text"] == "note"

    # Missing snapshot must fail even for note (never substitute H for H0).
    with pytest.raises(ValueError, match="missing"):
        collect_hybrid_evidence(ws, run_id, 3, final3, qa_exempt=True)

    # Rolled-back H mismatches qa_audited_sha256.
    final.write_text("rolled back", encoding="utf-8")
    with pytest.raises(ValueError, match="mismatch"):
        collect_hybrid_evidence(ws, run_id, 1, final)


def test_rescued_cjk_union_and_lineage(tmp_path):
    raw = "一二三四五六七八九十"
    # Overlapping spans [0,6) and [3,8) -> union is [0,8) = 8 chars, not 11.
    assert rescued_cjk_union(raw, [(0, 6), (3, 8)]) == 8

    h = store_artifact(tmp_path, "body\r\ntext")
    assert (tmp_path / "artifacts" / f"{h}.txt").read_bytes() == b"body\ntext"
    with pytest.raises(ValueError, match="missing fields"):
        append_lineage(tmp_path, {"machine": "windows"})
    rec = {
        "machine": "windows",
        "phase": "hybrid45",
        "block": "main:165-169",
        "book": "gz",
        "chapter": 165,
        "branch": "T",
        "stage": "H0",
        "content_hash": h,
        "source_hash": "s" * 64,
        "seed": 7,
        "glossary_hash": "g" * 64,
        "tail_hash": "t" * 64,
        "origin": "local",
        "event_ids": ["e1"],
        "check_status": "ok",
    }
    append_lineage(tmp_path, rec)
    lines = (tmp_path / "lineage.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["origin"] == "local"
