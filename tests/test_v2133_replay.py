from __future__ import annotations

from hashlib import sha256
import json
import random

import pytest

from tools.hybrid_benchmark.v2120.live_runner import _grade_single_blind
from tools.hybrid_benchmark.v2133.replay import (
    REQUIRED,
    capture_enqueue_snapshot,
    compare_chapter_defects,
    find_position_seed,
    grade_paired_chapter,
    locked_position_schedule,
    replay_key,
    replay_qa_batch,
)


def test_no_future_glossary():
    row = dict.fromkeys(REQUIRED, "digest")
    key = replay_key(row)
    assert key != replay_key(dict(row, glossary="other"))
    del row["glossary"]
    with pytest.raises(ValueError, match="screening only"):
        replay_key(row)


def test_enqueue_snapshot_marks_missing_glossary_as_screening_only(tmp_path):
    batch = [
        {
            "chapter_id": 10,
            "raw": "第一章",
            "vi": "# Chương 10: Test",
            "is_note": False,
            "expected_last_region": "s1",
        }
    ]
    rec_screen = capture_enqueue_snapshot(
        private_dir=tmp_path / "p1",
        batch_id=1,
        scope_digest="s" * 64,
        window_id="w1",
        order=[10],
        batch=batch,
        gloss_excerpt=None,
        rejected_aliases=None,
        style_name="tien_hiep",
        tone="co_trang",
        chapter_revisions={10: "easy-v2"},
    )
    assert rec_screen["screening_only"] is True
    assert rec_screen["entries"][0]["replay_key"] is None

    rec_full = capture_enqueue_snapshot(
        private_dir=tmp_path / "p2",
        batch_id=1,
        scope_digest="s" * 64,
        window_id="w1",
        order=[10],
        batch=batch,
        gloss_excerpt="林凡 -> Lâm Phàm",
        rejected_aliases={"Lâm Phi"},
        style_name="tien_hiep",
        tone="co_trang",
        chapter_revisions={10: "easy-v2"},
    )
    assert rec_full["screening_only"] is False
    assert len(rec_full["entries"][0]["replay_key"]) == 64


def test_replay_qa_batch_writes_isolated_output(tmp_path):
    batch = [
        {
            "chapter_id": 10,
            "raw": "林凡微笑。",
            "vi": "# Chương 10: Thử\n\nLâm Phàm mỉm cười.",
            "promoted_sha256": "a" * 64,
            "is_note": False,
        }
    ]
    out_file = tmp_path / "out" / "batch-1.json"

    def fake_call(prompt, *, model, phase):
        assert model == "m"
        assert phase
        return {
            "status": "ok",
            "result": {
                "chapters": {
                    "10": {
                        "checked_last_region": "R2",
                        "defects": [],
                        "patches": [],
                    }
                }
            },
            "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        }

    res = replay_qa_batch(
        batch=batch,
        gloss_excerpt="",
        rejected_aliases=set(),
        style_name="tien_hiep",
        tone="co_trang",
        agy_batch_call=fake_call,
        model="m",
        output_path=out_file,
    )
    assert isinstance(res, dict)
    assert out_file.is_file()
    assert json.loads(out_file.read_text(encoding="utf-8"))


def test_position_schedule_and_seed_match_actual_shuffle():
    sched = locked_position_schedule([10, 15, 20, 29, 41, 50])
    assert sum(sched.values()) == 3  # balanced 3 at slot 0, 3 at slot 1

    ha = sha256(b"version-a").hexdigest()
    hb = sha256(b"version-b").hexdigest()
    for target_slot in (0, 1):
        seed = find_position_seed(26, ha, hb, target_slot)
        assert seed >= 20270101 + 26
        order = sorted([ha, hb])
        random.Random(seed).shuffle(order)
        assert order[target_slot] == ha


def _make_rating_response(scores: dict[str, tuple[list[float], int, list[str], bool]]):
    return json.dumps(
        {
            "ratings": {
                k: {
                    "values": v[0],
                    "errors": v[1],
                    "findings": v[2],
                    "brackets_ok": v[3],
                }
                for k, v in scores.items()
            }
        }
    )


def test_grade_paired_chapter_agree_disagree_missing_judge_and_identical(tmp_path):
    quota_hits: list[str] = []

    # 1. Agreeing scores -> no judge call, evidence captured
    def call_agree(prompt, *, model, phase):
        r = _make_rating_response(
            {
                "text-0": ([9, 9, 9, 9, 9], 0, [], True),
                "text-1": ([8.5, 8.5, 8.5, 8.5, 8.5], 0, [], True),
            }
        )
        return r, {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}, 0.2

    res_agree = grade_paired_chapter(
        cid=10,
        raw="第一章\n内容",
        label="prose",
        text_a="bản A",
        text_b="bản B",
        a_slot=1,
        agy_call=call_agree,
        first_model="rev-med",
        second_model="rev-high",
        judge_model="judge-high",
        quota_check=quota_hits.append,
        mapping_dir=tmp_path / "map1",
    )
    assert len(res_agree["grading_calls"]) == 2
    assert len(quota_hits) == 2
    assert all(c["category"] == "grading" for c in res_agree["grading_calls"])
    assert res_agree["mapping"]["a_slot"] == 1
    assert (tmp_path / "map1" / "ch-0010-mapping.json").is_file()
    assert len(res_agree["evidence_by_hash"]) == 2
    assert all(ev["judge"] is None for ev in res_agree["evidence_by_hash"].values())

    # 2. Gap >= 1.0 triggers judge and captures adjudication
    calls_gap: list[str] = []

    def call_gap(prompt, *, model, phase):
        calls_gap.append(phase)
        if phase.startswith("blind_rev1"):
            val = [9, 9, 9, 9, 9]
        elif phase.startswith("blind_rev2"):
            val = [7, 7, 7, 7, 7]
        else:
            val = [8, 8, 8, 8, 8]
        return (
            _make_rating_response(
                {"text-0": (val, 0, [], True), "text-1": ([8, 8, 8, 8, 8], 0, [], True)}
            ),
            {"input_tokens": 50, "output_tokens": 10, "total_tokens": 60},
            0.1,
        )

    res_gap = grade_paired_chapter(
        cid=15,
        raw="内容",
        label="prose",
        text_a="A15",
        text_b="B15",
        a_slot=0,
        agy_call=call_gap,
        first_model="m1",
        second_model="m2",
        judge_model="mj",
    )
    assert len(calls_gap) == 3
    assert any(ev["judge"] is not None for ev in res_gap["evidence_by_hash"].values())

    # 3. Missing judge retains chapter as status="incomplete"
    def call_missing_judge(prompt, *, model, phase):
        if "judge" in phase:
            return "{}", None, 0.1
        err = 0 if phase.startswith("blind_rev1") else 1
        f = [] if err == 0 else ["[negation_flip@s1] reversed"]
        return (
            _make_rating_response(
                {
                    "text-0": ([8, 8, 8, 8, 8], err, f, True),
                    "text-1": ([8, 8, 8, 8, 8], 0, [], True),
                }
            ),
            None,
            0.1,
        )

    res_inc = grade_paired_chapter(
        cid=20,
        raw="内容",
        label="prose",
        text_a="A20",
        text_b="B20",
        a_slot=0,
        agy_call=call_missing_judge,
        first_model="m1",
        second_model="m2",
        judge_model="mj",
    )
    assert any(r["status"] == "incomplete" for r in res_inc["results"].values())
    assert set(res_inc["results"]) == {"A", "B"}

    # 4. Identical hashes graded once and mapped to both arms
    seen_texts = []

    def call_ident(prompt, *, model, phase):
        seen_texts.append(prompt)
        return (
            _make_rating_response({"text-0": ([9, 9, 9, 9, 9], 0, [], True)}),
            None,
            0.1,
        )

    res_same = grade_paired_chapter(
        cid=29,
        raw="内容",
        label="prose",
        text_a="exact same",
        text_b="exact same",
        a_slot=0,
        agy_call=call_ident,
        first_model="m1",
        second_model="m2",
        judge_model="mj",
    )
    assert res_same["mapping"]["identical_hash"] is True
    assert len(res_same["evidence_by_hash"]) == 1
    assert '"text-1"' not in seen_texts[0]
    assert res_same["results"]["A"]["score"] == res_same["results"]["B"]["score"] == 9.0


def test_evidence_sink_note_and_legacy_default():
    note_ok = {
        "meaning": True,
        "numbers": True,
        "title": True,
        "scenes": True,
        "no_tail": True,
        "no_additions": True,
        "complete": True,
    }
    captured = []

    def call_note(_prompt, *, model, phase):
        return json.dumps({"ratings": {"text-0": note_ok}}), None, 0.0

    # Without evidence_sink (legacy behavior untouched)
    legacy = _grade_single_blind(
        41,
        "通知",
        "author_note",
        {"A": "note A"},
        agy_call=call_note,
        first_model="m1",
        second_model="m2",
        judge_model="mj",
        seed=1,
    )
    assert legacy["A"]["note_passed"] is True

    # With evidence_sink
    _grade_single_blind(
        41,
        "通知",
        "author_note",
        {"A": "note A"},
        agy_call=call_note,
        first_model="m1",
        second_model="m2",
        judge_model="mj",
        seed=1,
        evidence_sink=lambda *args: captured.append(args),
    )
    assert len(captured) == 1
    assert captured[0][4]["status"] == "note_checked"


def test_new_defect_not_masked_by_fixed_defect():
    diff = compare_chapter_defects(
        50,
        findings_a=["[wrong_canonical_name@s2] old error"],
        findings_b=["[negation_flip@s7] new error"],
    )
    assert diff["has_new_defect"] is True
    assert diff["net_error_delta"] == 0
    assert diff["new_defects"] == [{"code": "negation_flip", "source_id": "s7"}]
    assert diff["fixed_defects"] == [
        {"code": "wrong_canonical_name", "source_id": "s2"}
    ]
