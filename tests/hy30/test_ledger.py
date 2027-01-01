"""Tests for durable benchmark ledger and crash recovery."""

import sqlite3

import pytest

from tools.hybrid_benchmark.hy30.ledger import Ledger, make_key, record


def test_once():
    db = sqlite3.connect(":memory:")
    assert record(db, "run/1", "intent", {"attempt": 1})
    assert not record(db, "run/1", "intent", {"attempt": 1})
    with pytest.raises(ValueError):
        record(db, "run/1", "intent", {"attempt": 2})
    assert record(db, "run/1", "result", {"tokens": 7})


def test_rejects_skipped_or_unknown_states():
    db = sqlite3.connect(":memory:")
    with pytest.raises(ValueError, match="invalid ledger state"):
        record(db, "k", "bogus", {})
    with pytest.raises(ValueError, match="invalid transition"):
        record(db, "k", "result", {"tokens": 1})
    assert record(db, "k", "intent", {"input_digest": "a" * 64})
    with pytest.raises(ValueError, match="invalid transition"):
        record(db, "k", "committed", {"output_digest": "b" * 64})


def test_crash_after_intent_marks_unknown_usage_without_blind_retry(tmp_path):
    db_path = tmp_path / "ledger.sqlite"
    key = make_key("r1", "windows", "local45", "b1", "T", 165, "0:10", "translate", 1)
    with Ledger(db_path) as led:
        led.record(key, "intent", {"input_digest": "a" * 64})
    with Ledger(db_path) as led:
        report = led.reconcile_resume()
        assert report["unknown_usage"] == [key]
        usage = led.summarize_usage_and_time()
        assert usage["unknown_usage_keys"] == [key]
        assert usage["tokens"] == 0


def test_crash_between_promote_and_commit_reconciles_hash_once(tmp_path):
    db_path = tmp_path / "ledger.sqlite"
    key = make_key("r1", "windows", "hybrid45", "b1", "G", 165, "all", "promote", 1)
    with Ledger(db_path) as led:
        led.record(key, "intent", {"input_digest": "a" * 64})
        led.record(
            key, "result", {"tokens": 120, "seconds": 4.5, "output_digest": "b" * 64}
        )
        led.record(key, "promote_intent", {"output_digest": "b" * 64})
    with Ledger(db_path) as led:
        with pytest.raises(ValueError, match="hash mismatch"):
            led.reconcile_resume(promoted_hashes={key: "c" * 64})
        report = led.reconcile_resume(promoted_hashes={key: "b" * 64})
        assert report["committed_recovered"] == [key]
        # Second resume is idempotent and does not double-count.
        report2 = led.reconcile_resume(promoted_hashes={key: "b" * 64})
        assert report2["committed_recovered"] == []
        assert led.summarize_usage_and_time() == {
            "tokens": 120,
            "seconds": 4.5,
            "unknown_usage_keys": [],
        }


def test_same_chapter_different_branches_and_quota_pause_and_replay_export(tmp_path):
    db_path = tmp_path / "ledger.sqlite"
    events_path = tmp_path / "events.jsonl"
    k_g = make_key("r1", "windows", "hybrid45", "b1", "G", 165, "all", "qa_drain", 1)
    k_t = make_key("r1", "windows", "hybrid45", "b1", "T", 165, "all", "qa_drain", 1)
    with Ledger(db_path) as led:
        led.record(k_g, "intent", {"input_digest": "1" * 64})
        led.record(k_g, "result", {"tokens": 50, "seconds": 2.0})
        led.record(k_t, "intent", {"input_digest": "2" * 64})
        led.record(k_t, "result", {"status": "paused", "tokens": 10, "seconds": 0.5})
        digest1 = led.export_events_jsonl(events_path)
        s1 = led.summarize_usage_and_time()
    # Two consecutive resumes preserve totals and byte-identical events.jsonl.
    with Ledger(db_path) as led:
        assert led.reconcile_resume()["paused_keys"] == [k_t]
        assert led.summarize_usage_and_time() == s1
        assert led.export_events_jsonl(events_path) == digest1
    with Ledger(db_path) as led:
        assert led.summarize_usage_and_time() == s1
        assert led.export_events_jsonl(events_path) == digest1


def test_single_process_lock_rejects_second_owner(tmp_path):
    db_path = tmp_path / "ledger.sqlite"
    with Ledger(db_path):
        with pytest.raises(RuntimeError, match="lock already held"):
            Ledger(db_path)


def test_reconcile_resume_includes_result_unknown_usage(tmp_path):
    db_path = tmp_path / "ledger.sqlite"
    key = make_key("r1", "windows", "hybrid45", "b1", "T", 165, "all", "translate", 1)
    with Ledger(db_path) as led:
        led.record(key, "intent", {"input_digest": "a" * 64})
        led.record(key, "result", {"unknown_usage": True})
        assert led.reconcile_resume()["unknown_usage"] == [key]
