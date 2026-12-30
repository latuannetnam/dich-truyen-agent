from __future__ import annotations

from typing import Any

from dich_truyen_agent.orchestrator.final_qa import (
    DEFAULT_QA_BATCH_MAX_CHAPTERS,
    DEFAULT_QA_BATCH_MAX_CJK,
    DEFAULT_QA_BATCH_PAIR_MAX_CJK,
    _format_interleaved_bilingual_with_last_region,
    audit_easy_batch_in_memory,
    batch_easy_chapters_for_qa,
    validate_bilingual_patch_with_meta,
)


def test_defaults_use_two_chapter_batches_and_enforce_checked_last_region():
    assert DEFAULT_QA_BATCH_MAX_CHAPTERS == 2
    assert DEFAULT_QA_BATCH_MAX_CJK == DEFAULT_QA_BATCH_PAIR_MAX_CJK
    chs = [{"chapter_id": i, "cjk": 2000, "is_note": False} for i in range(1, 6)]
    batches = batch_easy_chapters_for_qa(chs)
    assert [[c["chapter_id"] for c in b] for b in batches] == [[1, 2], [3, 4], [5]]


def test_validate_bilingual_patch_with_meta_salvages_valid_lines_and_prevents_bracket_regression():
    raw = "他看到【灵石+50】与【经验+10】。\n林青点头。"
    base_vi = "# Chương 1: Mở\n\nHắn thấy [Linh thạch +50] và [Kinh nghiệm].\nLâm Thanh lắc đầu."
    # Line 3 adds CJK (dropped), line 4 is valid (kept despite pre-existing missing '10' in line 3)
    patched, dropped = validate_bilingual_patch_with_meta(
        raw,
        base_vi,
        [
            {"line": 3, "text": "Hắn thấy [灵石+50] và [Kinh nghiệm +10]."},
            {"line": 4, "text": "Lâm Thanh gật đầu."},
        ],
        tone="archaic",
        rejected_aliases={"anh ta"},
    )
    assert dropped == 1
    assert patched is not None
    assert "Lâm Thanh gật đầu." in patched
    assert "Linh thạch +50" in patched


def test_audit_easy_batch_in_memory_genre_prompt_2ch_retry_and_outlier_pass2():
    prompts: list[tuple[str, str]] = []
    batch = [
        {
            "chapter_id": 1,
            "raw": "林青走。",
            "vi": "# Chương 1: Đi\n\nLâm Thanh đi.",
            "cjk": 3,
            "is_note": False,
        },
        {
            "chapter_id": 2,
            "raw": "他拿3把步枪。",
            "vi": "# Chương 2: Súng\n\nHắn cầm súng.",
            "cjk": 7,
            "is_note": False,
        },
    ]
    last_r = {
        ch["chapter_id"]: _format_interleaved_bilingual_with_last_region(
            ch["raw"], ch["vi"]
        )[1]
        for ch in batch
    }

    def fake_agy(prompt: str, *, model: str, phase: str) -> dict[str, Any]:
        prompts.append((phase, prompt))
        if phase.startswith("final_qa_retry_"):
            return {
                "status": "ok",
                "duration_seconds": 1.0,
                "usage": {
                    "input_tokens": 100,
                    "cache_read_tokens": 0,
                    "output_tokens": 20,
                },
                "result": {
                    "chapters": {
                        "2": {
                            "checked_last_region": last_r[2],
                            "defects": [
                                {
                                    "code": "major_mistranslation",
                                    "line": 3,
                                    "source_ids": ["s1"],
                                },
                                {
                                    "code": "role_reversal",
                                    "line": 3,
                                    "source_ids": ["s1"],
                                },
                                {
                                    "code": "number_unit_error",
                                    "line": 3,
                                    "source_ids": ["s1"],
                                },
                            ],
                            "patches": [{"line": 3, "text": "Hắn cầm 3 khẩu súng."}],
                        }
                    }
                },
            }
        if phase.startswith("final_qa_outlier_polish_"):
            return {
                "status": "ok",
                "duration_seconds": 1.0,
                "usage": {
                    "input_tokens": 80,
                    "cache_read_tokens": 0,
                    "output_tokens": 20,
                },
                "result": {
                    "chapters": {
                        "2": {
                            "checked_last_region": last_r[2],
                            "defects": [],
                            "patches": [
                                {"line": 3, "text": "Hắn cầm đúng 3 khẩu súng trường."}
                            ],
                        }
                    }
                },
            }
        # Batch Pass 1: ch 1 clean, ch 2 mismatched checked_last_region -> triggers 2-ch retry + Pass 2 outlier
        return {
            "status": "ok",
            "duration_seconds": 1.0,
            "usage": {"input_tokens": 200, "cache_read_tokens": 0, "output_tokens": 40},
            "result": {
                "chapters": {
                    "1": {
                        "checked_last_region": last_r[1],
                        "defects": [],
                        "patches": [],
                    },
                    "2": {"checked_last_region": "r0", "defects": [], "patches": []},
                }
            },
        }

    res = audit_easy_batch_in_memory(
        batch,
        gloss_excerpt="",
        rejected_aliases=set(),
        style_name="mat_the",
        tone="modern",
        agy_batch_call=fake_agy,
        model="gemini-4-neon-medium",
        batch_id=1,
    )
    assert res["status"] == "ok"
    assert "mạt thế" in prompts[0][1].lower()
    assert "tiên hiệp" not in prompts[0][1].lower()
    assert "夫人者" not in prompts[0][1]
    assert res["patched_texts"][2].endswith("Hắn cầm đúng 3 khẩu súng trường.")
    assert 1 in res["audited_cids"] and 2 in res["audited_cids"]
    phases = [p for p, _ in prompts]
    assert "final_qa_retry_2" in phases
    assert "final_qa_outlier_polish_2" in phases
    assert "final_qa_outlier_polish_1" not in phases


def test_outlier_pass2_triggers_on_bracket_deficit_and_dropped_patch_not_clean_chapter():
    phases: list[str] = []
    batch1 = [
        {
            "chapter_id": 1,
            "raw": "林青走。",
            "vi": "# Chương 1: Đi\n\nLâm Thanh đi.",
            "cjk": 3,
            "is_note": False,
        },
        {
            "chapter_id": 2,
            "raw": "【灵石+50】。",
            "vi": "# Chương 2: Thưởng\n\nHắn nhận được [Linh thạch].",
            "cjk": 5,
            "is_note": False,
        },
    ]
    batch2 = [
        {
            "chapter_id": 3,
            "raw": "林青点头。他继续走。",
            "vi": "# Chương 3: Đi\n\nLâm Thanh lắc đầu.\nHắn dừng lại.",
            "cjk": 9,
            "is_note": False,
        },
        {
            "chapter_id": 4,
            "raw": "他没有答应。",
            "vi": "# Chương 4: Đáp\n\nHắn đã đồng ý.",
            "cjk": 5,
            "is_note": False,
        },
    ]
    last_r = {
        ch["chapter_id"]: _format_interleaved_bilingual_with_last_region(
            ch["raw"], ch["vi"]
        )[1]
        for ch in batch1 + batch2
    }

    def fake_agy(prompt: str, *, model: str, phase: str) -> dict[str, Any]:
        phases.append(phase)
        if phase == "final_qa_batch_1":
            return {
                "status": "ok",
                "duration_seconds": 0.5,
                "usage": {
                    "input_tokens": 100,
                    "cache_read_tokens": 0,
                    "output_tokens": 30,
                },
                "result": {
                    "chapters": {
                        # Ch 1: clean non-outlier -> MUST NOT trigger Pass 2
                        "1": {
                            "checked_last_region": last_r[1],
                            "defects": [],
                            "patches": [],
                        },
                        # Ch 2: 0 defects, 0 patches, but pre-existing bracket deficit -> MUST trigger Pass 2
                        "2": {
                            "checked_last_region": last_r[2],
                            "defects": [],
                            "patches": [],
                        },
                    }
                },
            }
        if phase == "final_qa_outlier_polish_2":
            return {
                "status": "ok",
                "duration_seconds": 0.4,
                "usage": {
                    "input_tokens": 60,
                    "cache_read_tokens": 0,
                    "output_tokens": 15,
                },
                "result": {
                    "chapters": {
                        "2": {
                            "checked_last_region": last_r[2],
                            "defects": [],
                            "patches": [
                                {"line": 3, "text": "Hắn nhận được [Linh thạch +50]."}
                            ],
                        }
                    }
                },
            }
        if phase == "final_qa_batch_2":
            return {
                "status": "ok",
                "duration_seconds": 0.5,
                "usage": {
                    "input_tokens": 100,
                    "cache_read_tokens": 0,
                    "output_tokens": 30,
                },
                "result": {
                    "chapters": {
                        # Ch 3: 1 valid patch + 1 dropped patch (CJK leak) -> dropped_count > 0 -> MUST trigger Pass 2
                        "3": {
                            "checked_last_region": last_r[3],
                            "defects": [
                                {
                                    "code": "major_mistranslation",
                                    "line": 3,
                                    "source_ids": ["s1"],
                                }
                            ],
                            "patches": [
                                {"line": 3, "text": "Lâm Thanh gật đầu."},
                                {"line": 4, "text": "Vẫn còn 汉字 sót lại."},
                            ],
                        },
                        # Ch 4: 1 valid defect and 1 valid patch -> non-outlier -> MUST NOT trigger Pass 2
                        "4": {
                            "checked_last_region": last_r[4],
                            "defects": [
                                {
                                    "code": "negation_flip",
                                    "line": 3,
                                    "source_ids": ["s1"],
                                }
                            ],
                            "patches": [{"line": 3, "text": "Hắn không đồng ý."}],
                        },
                    }
                },
            }
        if phase == "final_qa_outlier_polish_3":
            return {
                "status": "ok",
                "duration_seconds": 0.4,
                "usage": {
                    "input_tokens": 60,
                    "cache_read_tokens": 0,
                    "output_tokens": 15,
                },
                "result": {
                    "chapters": {
                        "3": {
                            "checked_last_region": last_r[3],
                            "defects": [],
                            "patches": [{"line": 4, "text": "Hắn bước tiếp."}],
                        }
                    }
                },
            }
        raise AssertionError(f"unexpected phase: {phase}")

    res1 = audit_easy_batch_in_memory(
        batch1,
        gloss_excerpt="",
        rejected_aliases=set(),
        style_name="tien_hiep",
        tone="archaic",
        agy_batch_call=fake_agy,
        model="gemini-4-neon-medium",
        batch_id=1,
    )
    assert res1["status"] == "ok"
    assert res1["patched_texts"][2].endswith("Hắn nhận được [Linh thạch +50].")
    assert 1 not in res1["patched_texts"]

    res2 = audit_easy_batch_in_memory(
        batch2,
        gloss_excerpt="",
        rejected_aliases=set(),
        style_name="tien_hiep",
        tone="archaic",
        agy_batch_call=fake_agy,
        model="gemini-4-neon-medium",
        batch_id=2,
    )
    assert res2["status"] == "ok"
    assert "Lâm Thanh gật đầu." in res2["patched_texts"][3]
    assert "Hắn bước tiếp." in res2["patched_texts"][3]
    assert "Hắn không đồng ý." in res2["patched_texts"][4]
    assert phases == [
        "final_qa_batch_1",
        "final_qa_outlier_polish_2",
        "final_qa_batch_2",
        "final_qa_outlier_polish_3",
    ]


def test_validate_bilingual_patch_with_meta_blocks_archaic_modern_pronoun_on_body_line_only():
    raw = "第一章 我来了\n他点头。\n他起身。"
    base_vi = "# Chương 1: Tới\n\nHắn lắc đầu.\nHắn ngồi xuống."
    patched, dropped = validate_bilingual_patch_with_meta(
        raw,
        base_vi,
        [
            {"line": 1, "text": "# Chương 1: Chuyện của tôi"},
            {"line": 3, "text": "Anh ta gật đầu."},
            {"line": 4, "text": "Hắn đứng dậy."},
        ],
        tone="archaic",
        rejected_aliases=set(),
    )
    assert dropped == 1
    assert patched is not None
    lines = patched.splitlines()
    assert lines[0] == "# Chương 1: Chuyện của tôi"
    assert lines[2] == "Hắn lắc đầu."
    assert lines[3] == "Hắn đứng dậy."
