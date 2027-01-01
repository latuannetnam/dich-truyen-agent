"""Tests for strict blind rating schema validation and isolated adjudication."""

from hashlib import sha256

import pytest

from dich_truyen_agent.orchestrator.final_qa import SEVERE_DEFECT_CODES
from tools.hybrid_benchmark.score import NOTE_CHECKS
from tools.hybrid_benchmark.hy30.grading import (
    check_rating,
    grade_blind_bundle,
    resolve_product_rating,
)


def _ident(text: str, *, label: str = "prose", glossary_hash: str = "g" * 64) -> dict:
    return {
        "source_hash": "s" * 64,
        "rubric": "v2120",
        "glossary_hash": glossary_hash,
        "label": label,
        "context_hash": "c" * 64,
        "content_hash": sha256(text.encode("utf-8")).hexdigest(),
    }


def test_no_fabricated_scores():
    sample = dict(
        reviewer="r1", values=[8] * 5, errors=0, findings=[], brackets_ok=False
    )
    check_rating(sample)
    for bad in (
        dict(values=[8]),
        dict(values=[float("nan")] * 5),
        dict(errors=1),
        dict(brackets_ok="false"),
        dict(reviewer=""),
        dict(errors=1, findings=["[unknown_code@s1] bad"]),
        dict(errors=1, findings=[f"[{SEVERE_DEFECT_CODES[0]}] missing loc"]),
    ):
        with pytest.raises(ValueError):
            check_rating({**sample, **bad})
    valid_code = SEVERE_DEFECT_CODES[0]
    check_rating(
        dict(
            reviewer="r1",
            values=[7] * 5,
            errors=1,
            findings=[f"[{valid_code}@s2] lỗi nặng"],
            brackets_ok=True,
        )
    )


def test_resolve_rating_duplicate_reviewer_missing_judge_and_vectors():
    ident = _ident("abc")
    r1 = dict(
        reviewer="r1", values=[8, 8, 8, 8, 8], errors=0, findings=[], brackets_ok=True
    )
    r2_dup = dict(
        reviewer="r1", values=[8, 8, 8, 8, 8], errors=0, findings=[], brackets_ok=True
    )
    with pytest.raises(ValueError, match="distinct"):
        resolve_product_rating(identity=ident, reviews=[r1, r2_dup])

    # Agreement retains 5-axis mean vector and brackets_ok=False as valid failing evidence.
    r2_agree = dict(
        reviewer="r2", values=[8, 7, 8, 8, 8], errors=0, findings=[], brackets_ok=False
    )
    r1_b = dict(
        reviewer="r1", values=[9, 8, 8, 8, 8], errors=0, findings=[], brackets_ok=False
    )
    ok = resolve_product_rating(identity=ident, reviews=[r1_b, r2_agree])
    assert ok["status"] == "scored" and ok["brackets_ok"] is False
    assert ok["vector"] == [8.5, 7.5, 8.0, 8.0, 8.0]

    # Disagreement without judge -> incomplete (never fabricated score).
    r2_dis = dict(
        reviewer="r2", values=[6, 6, 6, 6, 6], errors=0, findings=[], brackets_ok=True
    )
    inc = resolve_product_rating(identity=ident, reviews=[r1, r2_dis])
    assert inc["status"] == "incomplete" and inc["reason"] == "missing_adjudication"

    # With judge -> uses judge's 5-axis vector.
    judge = dict(
        reviewer="j1", values=[7, 7, 8, 7, 7], errors=0, findings=[], brackets_ok=True
    )
    done = resolve_product_rating(
        identity=ident, reviews=[r1, r2_dis], adjudication=judge
    )
    assert done["adjudicated"] is True and done["vector"] == [7.0, 7.0, 8.0, 7.0, 7.0]


def test_note_rating_has_no_prose_score():
    ident = _ident("note", label="author_note")
    checks = {k: True for k in NOTE_CHECKS}
    r1 = dict(reviewer="r1", note_checks=checks)
    r2 = dict(reviewer="r2", note_checks=checks)
    res = resolve_product_rating(identity=ident, reviews=[r1, r2])
    assert res["status"] == "note_checked"
    assert res["score"] is None and res["vector"] is None and res["note_passed"] is True
    with pytest.raises(ValueError, match="note schema"):
        check_rating(
            dict(reviewer="r1", note_checks={k: "true" for k in NOTE_CHECKS}), note=True
        )


def test_blind_bundle_does_not_merge_same_text_with_different_glossary(tmp_path):
    seen_calls: list[tuple[str, list[str]]] = []
    seen_calls_idents: list[tuple[str, list[str], dict]] = []

    def reviewer_call(reviewer_id, blinded_texts, _ident):
        seen_calls.append((reviewer_id, list(blinded_texts.keys())))
        seen_calls_idents.append(
            (reviewer_id, list(blinded_texts.keys()), dict(_ident))
        )
        return {
            oid: dict(
                reviewer=reviewer_id,
                values=[8] * 5,
                errors=0,
                findings=[],
                brackets_ok=True,
            )
            for oid in blinded_texts
        }

    candidates = {"G_L": "same text", "T_L": "same text"}
    idents = {
        "G_L": _ident("same text", glossary_hash="1" * 64),
        "T_L": _ident("same text", glossary_hash="2" * 64),
    }
    res = grade_blind_bundle(
        tmp_path,
        chapter_key="gz:165",
        seed=42,
        candidates=candidates,
        context_identities=idents,
        reviewer_call=reviewer_call,
    )
    assert len(seen_calls[0][1]) == 1
    assert len(seen_calls) == 4
    assert res["G_L"]["status"] == "scored" and res["T_L"]["status"] == "scored"
    blind_files = list((tmp_path / "blind").glob("gz_165*.json"))
    assert len(blind_files) == 2
    # Each partition call receives the exact glossary_hash matching its candidate(s).
    seen_gloss = {ident["glossary_hash"] for _rid, _bt, ident in seen_calls_idents}
    assert seen_gloss == {"1" * 64, "2" * 64}


def test_judge_only_receives_disputed_candidates(tmp_path):
    judged = []

    def review(role, texts, _context):
        if role == "judge":
            judged.extend(texts.values())
        return {
            key: dict(
                reviewer=role,
                values=[6 if role == "rev2" and value == "disputed" else 8] * 5,
                errors=0,
                findings=[],
                brackets_ok=True,
            )
            for key, value in texts.items()
        }

    candidates = {"G": "agreed", "T": "disputed"}
    grade_blind_bundle(
        tmp_path,
        chapter_key="test:1",
        seed=42,
        candidates=candidates,
        context_identities={key: _ident(value) for key, value in candidates.items()},
        reviewer_call=review,
    )
    assert judged == ["disputed"]
