from __future__ import annotations

import pytest

from dich_truyen_agent.models import QAReport
from dich_truyen_agent.qa import merge_ledger_findings
from dich_truyen_agent.qa_queue import affected_ids, build_queue


def test_tail_and_terms():
    assert affected_ids(10, True, {4, 13}, {4, 10, 11, 13}) == {4, 10, 11, 13}
    assert affected_ids(10, False, set(), {10, 11}) == {10}
    # Tail change at end of scope never pulls chapter outside scope
    assert affected_ids(11, True, set(), {10, 11}) == {11}


def test_queue_dedup_warnings_ambiguous_and_stale_block():
    prov = {
        "scope": [4, 5, 10, 11],
        "chapters": {
            4: {
                "revision": "easy-v1",
                "verified": True,
                "content_hash": "h4",
                "source_hash": "s4",
            },
            5: {
                "revision": "easy-v1",
                "verified": True,
                "content_hash": "h5",
                "source_hash": "s5",
            },
            10: {
                "revision": "agy",
                "verified": True,
                "content_hash": "h10",
                "source_hash": "s10",
            },
            11: {
                "revision": "easy-v1",
                "verified": True,
                "content_hash": "h11",
                "source_hash": "s11",
            },
        },
        "term_index": {"林青": {4, 5}},
    }

    # Warnings, info, ambiguous terms, infra errors, and non-easy chapters produce ZERO jobs.
    non_jobs = [
        {
            "chapter_id": 4,
            "severity": "warning",
            "reason_code": "low_score",
            "content_hash": "h4",
        },
        {
            "chapter_id": 4,
            "severity": "warning",
            "reason_code": "style",
            "content_hash": "h4",
        },
        {
            "chapter_id": 4,
            "severity": "error",
            "reason_code": "infra_error",
            "content_hash": "h4",
        },
        {
            "chapter_id": 4,
            "severity": "error",
            "reason_code": "term_err",
            "ambiguous": True,
            "content_hash": "h4",
        },
        {
            "chapter_id": 10,
            "severity": "error",
            "reason_code": "negation_flip",
            "content_hash": "h10",
        },
    ]
    assert build_queue(non_jobs, prov, 1) == []

    # Duplicate findings after streak reset yield a single job per chapter, grouped by shared dependencies.
    dups = [
        {
            "chapter_id": 4,
            "severity": "error",
            "reason_code": "alias",
            "content_hash": "h4",
            "source_hash": "s4",
            "term": "林青",
        },
        {
            "chapter_id": 4,
            "severity": "error",
            "reason_code": "alias",
            "content_hash": "h4",
            "source_hash": "s4",
            "term": "林青",
        },
        {
            "chapter_id": 5,
            "severity": "critical",
            "reason_code": "negation_flip",
            "content_hash": "h5",
            "source_hash": "s5",
            "term": "林青",
        },
    ]
    jobs = build_queue(dups, prov, 1)
    assert [j["chapter_id"] for j in jobs] == [4, 5]
    assert jobs[0]["group_id"] == jobs[1]["group_id"]
    assert jobs[1]["strategy"] == "agy_regional"
    assert jobs[1]["requires_agy_verify"] is True

    # Stale finding hash is blocked (raises ValueError) instead of silently skipped.
    with pytest.raises(ValueError, match="stale finding hash"):
        build_queue(
            [
                {
                    "chapter_id": 4,
                    "severity": "error",
                    "reason_code": "alias",
                    "content_hash": "OLD",
                }
            ],
            prov,
            1,
        )

    # Out-of-scope required dependency blocks before reading.
    prov_oob = {**prov, "term_index": {"远": {4, 99}}}
    with pytest.raises(ValueError, match="outside approved scope"):
        build_queue(
            [
                {
                    "chapter_id": 4,
                    "severity": "error",
                    "reason_code": "alias",
                    "content_hash": "h4",
                    "term": "远",
                }
            ],
            prov_oob,
            1,
        )

    # merge_ledger_findings preserves warnings/errors and flags stale hash.
    base_report = QAReport(
        summary={
            "total_chapters": 1,
            "error_count": 0,
            "warning_count": 0,
            "passed": True,
        }
    )
    merged = merge_ledger_findings(
        base_report,
        [
            {
                "chapter_id": 4,
                "severity": "warning",
                "reason_code": "low_score",
                "content_hash": "h4",
                "payload": {},
            },
            {
                "chapter_id": 4,
                "severity": "critical",
                "reason_code": "bad",
                "content_hash": "WRONG",
                "payload": {},
            },
        ],
        {4: "h4"},
    )
    assert merged.summary["warning_count"] == 1
    assert merged.summary["error_count"] == 1
    assert any(f.details.get("reason_code") == "stale_hash" for f in merged.findings)


def test_build_queue_accepts_both_easy_v1_and_easy_v2() -> None:
    from dich_truyen_agent.qa_queue import build_queue

    prov = {
        "scope": [1, 2],
        "chapters": {
            1: {"revision": "easy-v1", "verified": True, "content_hash": "h1"},
            2: {"revision": "easy-v2", "verified": True, "content_hash": "h2"},
        },
    }
    findings = [
        {
            "chapter_id": 1,
            "severity": "error",
            "reason_code": "negation_flip",
            "content_hash": "h1",
        },
        {
            "chapter_id": 2,
            "severity": "error",
            "reason_code": "role_reversal",
            "content_hash": "h2",
        },
    ]
    jobs = build_queue(findings, prov, round_no=1)
    assert [job["chapter_id"] for job in jobs] == [1, 2]
    assert all(job["requires_agy_verify"] is False for job in jobs)
