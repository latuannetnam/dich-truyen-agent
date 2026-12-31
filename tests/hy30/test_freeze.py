"""Tests for round-by-round freeze digests and receipt verification."""

import json

import pytest

from tools.hybrid_benchmark.hy30.freeze import (
    authorize_continuous_windows,
    build_mac_child_fingerprint,
    build_main_freeze,
    digest,
    load_and_verify_receipt,
    require_receipt,
    seal_appendix,
    write_immutable_json,
    write_receipt,
)


def _sample_freeze_payload():
    return {
        "head": "abc1234",
        "manifest": [{"phase": "main"}],
        "models": {"G": "g_sha", "T": "t_sha", "draft": "d_sha"},
        "template": "tpl_sha",
        "tokenizer": "tok_id",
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


def test_continuous_needs_main_pass():
    fp = digest({"slot": 8192})
    ok = {"gate": "hybrid45", "freeze": fp, "status": "pass"}
    require_receipt(ok, "hybrid45", fp)
    for bad in (
        {**ok, "status": "uncertain"},
        {**ok, "freeze": digest({"slot": 16384})},
    ):
        with pytest.raises(PermissionError):
            require_receipt(bad, "hybrid45", fp)


def test_main_freeze_requires_all_fields_and_is_immutable(tmp_path):
    payload = _sample_freeze_payload()
    with pytest.raises(ValueError, match="missing"):
        build_main_freeze({k: v for k, v in payload.items() if k != "models"})
    frozen = build_main_freeze(payload)
    p = tmp_path / "freeze.json"
    d1 = write_immutable_json(p, frozen)
    assert write_immutable_json(p, frozen) == d1
    with pytest.raises(ValueError, match="conflict"):
        write_immutable_json(p, {**frozen, "slot": {"G": 8192, "T": 8192}})


def test_receipt_chain_and_tamper_checks(tmp_path):
    fp = build_main_freeze(_sample_freeze_payload())["freeze_digest"]
    local_ev = {"paired": 45, "errors_t": 0, "errors_g": 1, "log_digest": "l" * 64}
    hyb_ev = {"paired": 45, "errors_t": 0, "errors_g": 0, "log_digest": "h" * 64}

    local_rec = write_receipt(
        tmp_path,
        gate="local45",
        run_id="win-01",
        machine="windows",
        freeze_fp=fp,
        status="pass",
        evidence=local_ev,
        interval="pending",
    )
    assert local_rec["interval"] == "pending"

    # Cannot unlock continuous 40 before hybrid45 exists.
    with pytest.raises(PermissionError):
        authorize_continuous_windows(
            tmp_path,
            run_id="win-01",
            machine="windows",
            freeze_fp=fp,
            local45_evidence=local_ev,
            hybrid45_evidence=hyb_ev,
            expected_head="abc1234",
            current_head="abc1234",
        )

    write_receipt(
        tmp_path,
        gate="hybrid45",
        run_id="win-01",
        machine="windows",
        freeze_fp=fp,
        status="pass",
        evidence=hyb_ev,
        previous_receipt_digest=local_rec["receipt_digest"],
        interval="noninferior",
    )
    authorize_continuous_windows(
        tmp_path,
        run_id="win-01",
        machine="windows",
        freeze_fp=fp,
        local45_evidence=local_ev,
        hybrid45_evidence=hyb_ev,
        expected_head="abc1234",
        current_head="abc1234",
    )

    # Swapped machine, changed HEAD, edited evidence, Mac unlocking 40 all fail.
    with pytest.raises(PermissionError, match="only Windows"):
        authorize_continuous_windows(
            tmp_path,
            run_id="win-01",
            machine="mac",
            freeze_fp=fp,
            local45_evidence=local_ev,
            hybrid45_evidence=hyb_ev,
            expected_head="abc1234",
            current_head="abc1234",
        )
    with pytest.raises(PermissionError, match="HEAD drift"):
        load_and_verify_receipt(
            tmp_path,
            "local45",
            expected_run_id="win-01",
            expected_machine="windows",
            expected_freeze=fp,
            evidence=local_ev,
            expected_head="abc1234",
            current_head="def5678",
        )
    with pytest.raises(PermissionError, match="evidence digest"):
        load_and_verify_receipt(
            tmp_path,
            "local45",
            expected_run_id="win-01",
            expected_machine="windows",
            expected_freeze=fp,
            evidence={**local_ev, "log_digest": "x" * 64},
        )
    with pytest.raises(PermissionError, match="machine mismatch"):
        load_and_verify_receipt(
            tmp_path,
            "local45",
            expected_run_id="win-01",
            expected_machine="mac",
            expected_freeze=fp,
            evidence=local_ev,
        )

    # Tampering directly with status inside receipt file fails digest check.
    rec_path = tmp_path / "receipts" / "local45.json"
    tampered = json.loads(rec_path.read_text(encoding="utf-8"))
    tampered["status"] = "fail"
    rec_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(PermissionError, match="receipt digest"):
        load_and_verify_receipt(
            tmp_path,
            "local45",
            expected_run_id="win-01",
            expected_machine="windows",
            expected_freeze=fp,
            evidence=local_ev,
        )


def test_mac_child_fingerprint_and_sealed_appendix(tmp_path):
    fp = build_main_freeze(_sample_freeze_payload())["freeze_digest"]
    child = build_mac_child_fingerprint(
        fp,
        machine="mac",
        blocks=[{"book": "a", "start": 745}],
        file_hashes={"G": "g", "T": "t"},
        sampler={"temperature": 0.7},
        slot=8192,
        runtime={"n_cpu_moe": 0},
    )
    assert child["unlocks_windows_continuous"] is False
    sealed = seal_appendix(
        tmp_path,
        "local45",
        phase="local45",
        source_hashes={"gz:165": "1" * 64},
        labels={"gz:165": "prose"},
    )
    with pytest.raises(ValueError, match="conflict"):
        seal_appendix(
            tmp_path,
            "local45",
            phase="local45",
            source_hashes={"gz:165": "1" * 64},
            labels={"gz:165": "author_note"},
        )
    assert sealed["labels"]["gz:165"] == "prose"
