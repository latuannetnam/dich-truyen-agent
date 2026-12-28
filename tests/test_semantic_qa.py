from __future__ import annotations

from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from dich_truyen_agent.orchestrator.semantic_qa import audit_candidate, parse_audit


def test_reject_missing_ids():
    expect = {"chapter_id": 4, "candidate_hash": "a" * 64, "checked_ids": ["r1"]}
    with pytest.raises(ValueError):
        parse_audit(json.dumps({**expect, "checked_ids": [], "findings": []}), expect)


def test_markdown_fence_duplicate_keys_and_stale_hash():
    expect = {"chapter_id": 4, "candidate_hash": "a" * 64, "checked_ids": ["r1"]}
    fenced = "```json\n" + json.dumps({**expect, "findings": []}) + "\n```"
    assert parse_audit(fenced, expect)["checked_ids"] == ["r1"]

    dup = (
        '{"chapter_id":4,"chapter_id":4,"candidate_hash":"'
        + "a" * 64
        + '","checked_ids":["r1"],"findings":[]}'
    )
    with pytest.raises(ValueError, match="duplicate"):
        parse_audit(dup, expect)

    stale = json.dumps({**expect, "candidate_hash": "b" * 64, "findings": []})
    with pytest.raises(ValueError, match="hash"):
        parse_audit(stale, expect)


def test_full_mode_checks_negation_and_requires_agy_verification():
    raw = "他没有答应。"
    vi = "Hắn đã đồng ý."
    cand_hash = sha256(vi.encode("utf-8")).hexdigest()
    local_calls: list[dict] = []

    class FakeLocal:
        def audit_bilingual(self, payload: dict, *, max_tokens: int):
            local_calls.append(payload)
            return SimpleNamespace(
                content=json.dumps(
                    {
                        "chapter_id": 4,
                        "candidate_hash": cand_hash,
                        "checked_ids": payload["checked_ids"],
                        "findings": [
                            {
                                "code": "negation_flip",
                                "severity": "critical",
                                "source_ids": ["s1"],
                                "target_ids": ["t1"],
                                "reason_code": "negation_flip",
                            }
                        ],
                    }
                ),
                finish_reason="stop",
                usage={"input_tokens": 50, "output_tokens": 20},
            )

    # Without confirmation evidence, suspicion degrades to warning (never auto-repairs).
    unverified = audit_candidate(
        raw,
        vi,
        {"chapter_id": 4, "qa_mode": "full", "slot": 4096},
        local=FakeLocal(),
        review=lambda _p: {"status": "ok", "result": {"confirmed": [], "rejected": []}},
    )
    assert len(local_calls) == 1
    assert unverified["coverage"]["complete"] is True
    assert unverified["findings"][0]["severity"] == "warning"
    assert unverified["findings"][0]["confirmed"] is False

    # With agy confirmation, finding is confirmed and critical maps to public error.
    verified = audit_candidate(
        raw,
        vi,
        {"chapter_id": 4, "qa_mode": "full", "slot": 4096},
        local=FakeLocal(),
        review=lambda _p: {
            "status": "ok",
            "result": {
                "confirmed": [
                    {
                        "code": "negation_flip",
                        "reason_code": "negation_flip",
                        "source_ids": ["s1"],
                        "target_ids": ["t1"],
                    }
                ],
                "rejected": [],
            },
            "usage": {"input_tokens": 30, "output_tokens": 10},
        },
    )
    assert verified["findings"][0]["confirmed"] is True
    assert verified["public_findings"][0]["severity"] == "error"
    assert verified["usage"]["input_tokens"] == 80


def test_warning_does_not_escalate_and_allowed_lines_and_review_patches():
    raw = "第一句。\n他没有答应。"
    vi = "Câu đầu.\nHắn đã đồng ý."
    cand_hash = sha256(vi.encode("utf-8")).hexdigest()
    review_calls = 0

    class WarnOnlyLocal:
        def audit_bilingual(self, payload: dict, *, max_tokens: int):
            return SimpleNamespace(
                content=json.dumps(
                    {
                        "chapter_id": 4,
                        "candidate_hash": cand_hash,
                        "checked_ids": payload["checked_ids"],
                        "findings": [
                            {
                                "code": "style_minor",
                                "severity": "warning",
                                "source_ids": ["s1"],
                                "target_ids": ["t1"],
                                "reason_code": "style_minor",
                            }
                        ],
                    }
                ),
                finish_reason="stop",
                usage={"input_tokens": 10, "output_tokens": 5},
            )

    def spy_review(_payload: dict) -> dict:
        nonlocal review_calls
        review_calls += 1
        return {"status": "ok", "result": {"confirmed": [], "rejected": []}}

    warn_out = audit_candidate(
        raw,
        vi,
        {"chapter_id": 4, "qa_mode": "full", "slot": 4096},
        local=WarnOnlyLocal(),
        review=spy_review,
    )
    assert review_calls == 0
    assert warn_out["findings"][0]["severity"] == "warning"
    assert warn_out["findings"][0]["confirmed"] is False
    assert warn_out["findings"][0]["origin"] == "local_warning"
    assert warn_out["findings"][0]["allowed_lines"] == [1]

    class ErrLocal:
        def audit_bilingual(self, payload: dict, *, max_tokens: int):
            return SimpleNamespace(
                content=json.dumps(
                    {
                        "chapter_id": 4,
                        "candidate_hash": cand_hash,
                        "checked_ids": payload["checked_ids"],
                        "findings": [
                            {
                                "code": "negation_flip",
                                "severity": "error",
                                "source_ids": ["s2"],
                                "target_ids": ["t2"],
                                "reason_code": "negation_flip",
                            }
                        ],
                    }
                ),
                finish_reason="stop",
                usage={"input_tokens": 10, "output_tokens": 5},
            )

    err_out = audit_candidate(
        raw,
        vi,
        {"chapter_id": 4, "qa_mode": "full", "slot": 4096},
        local=ErrLocal(),
        review=lambda _p: {
            "status": "ok",
            "result": {
                "confirmed": [
                    {
                        "code": "negation_flip",
                        "reason_code": "negation_flip",
                        "source_ids": ["s2"],
                        "target_ids": ["t2"],
                    }
                ],
                "rejected": [],
                "patches": [
                    {"line": 2, "text": "Hắn không đồng ý."},
                    {"line": "bad", "text": "ignored"},
                ],
            },
        },
    )
    assert err_out["findings"][0]["allowed_lines"] == [2]
    assert err_out["review_patches"] == [{"line": 2, "text": "Hắn không đồng ý."}]
    assert "patches" not in str(err_out["public_findings"])
    assert "Hắn không đồng ý." not in str(err_out["public_findings"])
