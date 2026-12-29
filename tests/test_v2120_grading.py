from __future__ import annotations

import pytest

from tools.hybrid_benchmark.score import NOTE_CHECKS
from tools.hybrid_benchmark.v2120.detection import detection_metrics
from tools.hybrid_benchmark.v2120.grading import artifact_key, needs_judge, rate


def test_empty_recall_is_unknown():
    assert detection_metrics([], [])["recall"] is None
    rating = {"errors": 0, "findings": [], "brackets_ok": True, "values": [8] * 5}
    assert needs_judge(rating, {**rating, "brackets_ok": False})


def test_detection_dedup_and_1_to_1_matching():
    gold = [
        {"id": "g1", "chapter_id": 4, "code": "neg", "source_ids": ["s1", "s2"]},
        {"id": "g2", "chapter_id": 4, "code": "neg", "source_ids": ["s3"]},
    ]
    found = [
        {"id": "f1", "chapter_id": 4, "code": "neg", "source_ids": ["s1", "s2"]},
        {"id": "f2", "chapter_id": 4, "code": "neg", "source_ids": ["s1", "s2"]},  # dup
        {"id": "f3", "chapter_id": 4, "code": "alias", "source_ids": ["s4"]},  # fp
    ]
    m = detection_metrics(gold, found)
    assert (m["tp"], m["fp"], m["fn"]) == (1, 1, 1)
    assert m["precision"] == 0.5
    assert m["recall"] == 0.5
    assert m["matched_pairs"] == [("g1", "f1")]


def test_brackets_false_same_reviewer_and_note_adjudication():
    base = {
        "reviewer": "rev-1",
        "values": [8, 8, 8, 8, 8],
        "errors": 0,
        "findings": [],
        "brackets_ok": False,
    }
    # Same reviewer must be rejected
    with pytest.raises(ValueError, match="distinct reviewers"):
        rate({"reviews": [base, {**base, "reviewer": "rev-1"}]}, "prose")

    # brackets_ok=False is accepted as valid failing evidence (retains numeric score)
    rated = rate({"reviews": [base, {**base, "reviewer": "rev-2"}]}, "prose")
    assert rated["score"] == 8.0
    assert rated["brackets_ok"] is False

    # Author note disagreement invokes judge
    ok_note = {k: True for k in NOTE_CHECKS}
    bad_note = {**ok_note, "numbers": False}
    note_prod = {
        "reviews": [
            {"reviewer": "r1", "note_checks": ok_note},
            {"reviewer": "r2", "note_checks": bad_note},
        ],
        "adjudication": {"reviewer": "judge-1", "note_checks": bad_note},
    }
    n_res = rate(note_prod, "author_note")
    assert n_res["status"] == "note_checked"
    assert n_res["note_passed"] is False
    assert n_res["adjudicated"] is True

    # Key shape binds stage and content hash
    assert artifact_key("book", 4, "easy", "D", "h1") != artifact_key(
        "book", 4, "easy", "H", "h2"
    )


def test_extract_finding_code_and_needs_judge_compares_codes_not_free_text():
    from tools.hybrid_benchmark.v2120.grading import extract_finding_code

    assert (
        extract_finding_code("[major_mistranslation@s5] Sai nghĩa thành ngữ")
        == "major_mistranslation"
    )
    assert extract_finding_code("e1") == "e1"

    r1 = {
        "reviewer": "rev-1",
        "values": [8, 8, 8, 8, 8],
        "errors": 1,
        "findings": ["[major_mistranslation@s5] Diễn giải khác của reviewer 1"],
        "brackets_ok": True,
    }
    r2 = {
        "reviewer": "rev-2",
        "values": [8, 8, 8, 8, 8],
        "errors": 1,
        "findings": ["[major_mistranslation@s5] Cách mô tả khác của reviewer 2"],
        "brackets_ok": True,
    }
    # Same error count, same canonical error code, same score -> NO unnecessary judge!
    assert needs_judge(r1, r2) is False

    # Different canonical error code -> MUST trigger judge!
    r3 = {
        **r2,
        "findings": ["[negation_flip@s5] Đảo phủ định"],
    }
    assert needs_judge(r1, r3) is True
