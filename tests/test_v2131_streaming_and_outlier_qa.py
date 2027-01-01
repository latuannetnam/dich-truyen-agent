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
    assert DEFAULT_QA_BATCH_MAX_CJK == DEFAULT_QA_BATCH_PAIR_MAX_CJK == 3_600
    # Very short chapters (3 * 1200 = 3600 <= 3600) merge the orphan tail into [3, 4, 5]
    very_short_chs = [
        {"chapter_id": i, "cjk": 1200, "is_note": False} for i in range(1, 6)
    ]
    assert [
        [c["chapter_id"] for c in b] for b in batch_easy_chapters_for_qa(very_short_chs)
    ] == [
        [1, 2],
        [3, 4, 5],
    ]
    # Short chapters (2 * 1800 = 3600, 3 * 1800 = 5400 > 3600) pair without merging tail
    short_chs = [{"chapter_id": i, "cjk": 1800, "is_note": False} for i in range(1, 6)]
    assert [
        [c["chapter_id"] for c in b] for b in batch_easy_chapters_for_qa(short_chs)
    ] == [
        [1, 2],
        [3, 4],
        [5],
    ]
    # Typical chapters (2200 CJK: 2 * 2200 = 4400 > 3600) audit 1-on-1
    normal_chs = [{"chapter_id": i, "cjk": 2200, "is_note": False} for i in range(1, 6)]
    assert [
        [c["chapter_id"] for c in b] for b in batch_easy_chapters_for_qa(normal_chs)
    ] == [[1], [2], [3], [4], [5]]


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
                                {
                                    "code": "negation_flip",
                                    "line": 3,
                                    "source_ids": ["s1"],
                                },
                                {
                                    "code": "wrong_canonical_name",
                                    "line": 3,
                                    "source_ids": ["s1"],
                                },
                                {
                                    "code": "major_omission_or_hallucination",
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
    assert res["patched_texts"][2].endswith("Hắn cầm 3 khẩu súng.")
    assert 1 in res["audited_cids"] and 2 in res["audited_cids"]
    phases = [p for p, _ in prompts]
    assert "final_qa_retry_2" in phases
    # Cleanly patched 6-defect chapter MUST NOT waste a redundant Pass-2 call
    assert "final_qa_outlier_polish_2" not in phases
    assert "final_qa_outlier_polish_1" not in phases


def test_single_chapter_batch_enforces_checked_last_region_retry():
    phases: list[str] = []
    batch = [
        {
            "chapter_id": 10,
            "raw": "碧空白云。",
            "vi": "# Chương 10: Trời\n\nMây xanh biếc trắng.",
            "cjk": 2200,
            "is_note": False,
        }
    ]
    last_r = _format_interleaved_bilingual_with_last_region(
        batch[0]["raw"], batch[0]["vi"]
    )[1]

    def fake_agy(prompt: str, *, model: str, phase: str) -> dict[str, Any]:
        del prompt, model
        phases.append(phase)
        if phase == "final_qa_batch_1":
            return {
                "status": "ok",
                "duration_seconds": 0.5,
                "usage": {
                    "input_tokens": 100,
                    "cache_read_tokens": 0,
                    "output_tokens": 10,
                },
                "result": {
                    "chapters": {
                        "10": {
                            "checked_last_region": "r0",
                            "defects": [],
                            "patches": [],
                        }
                    }
                },
            }
        return {
            "status": "ok",
            "duration_seconds": 0.5,
            "usage": {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 20},
            "result": {
                "chapters": {
                    "10": {
                        "checked_last_region": last_r,
                        "defects": [],
                        "patches": [{"line": 3, "text": "Trời xanh mây trắng."}],
                    }
                }
            },
        }

    res = audit_easy_batch_in_memory(
        batch,
        gloss_excerpt="",
        rejected_aliases=set(),
        style_name="tien_hiep",
        tone="archaic",
        agy_batch_call=fake_agy,
        model="gemini-4-neon-medium",
        batch_id=1,
    )
    assert res["status"] == "ok"
    assert phases == ["final_qa_batch_1", "final_qa_retry_10"]
    assert res["patched_texts"][10].endswith("Trời xanh mây trắng.")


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
            assert "<rescue_context>" in prompt
            assert "ngoặc" in prompt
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
                        # Ch 4: 3 valid defects cleanly patched (no bracket deficit, dropped=0) -> MUST NOT trigger Pass 2
                        "4": {
                            "checked_last_region": last_r[4],
                            "defects": [
                                {
                                    "code": "negation_flip",
                                    "line": 3,
                                    "source_ids": ["s1"],
                                },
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
                            ],
                            "patches": [{"line": 3, "text": "Hắn không đồng ý."}],
                        },
                    }
                },
            }
        if phase == "final_qa_outlier_polish_3":
            assert "<rescue_context>" in prompt
            assert "1 dòng patch bị loại" in prompt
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


def test_should_enable_streaming_qa_respects_stop_after_and_flags():
    from types import SimpleNamespace

    from dich_truyen_agent.orchestrator.streaming_qa import (
        should_enable_streaming_qa,
    )

    runner = SimpleNamespace(open_translation_session=lambda **_kw: None)
    cfg_translate = SimpleNamespace(
        stop_after="translate",
        qa_repair="auto",
        qa_repair_manifest=None,
    )
    assert (
        should_enable_streaming_qa(
            cfg_translate, is_easy_managed=True, agy_runner=runner
        )
        is False
    )

    cfg_crawl = SimpleNamespace(
        stop_after="crawl",
        qa_repair="auto",
        qa_repair_manifest=None,
    )
    assert (
        should_enable_streaming_qa(cfg_crawl, is_easy_managed=True, agy_runner=runner)
        is False
    )

    cfg_qa = SimpleNamespace(
        stop_after="qa",
        qa_repair="auto",
        qa_repair_manifest=None,
    )
    assert (
        should_enable_streaming_qa(cfg_qa, is_easy_managed=True, agy_runner=runner)
        is True
    )
    assert (
        should_enable_streaming_qa(cfg_qa, is_easy_managed=False, agy_runner=runner)
        is False
    )
    assert (
        should_enable_streaming_qa(cfg_qa, is_easy_managed=True, agy_runner=None)
        is False
    )
    assert (
        should_enable_streaming_qa(
            cfg_qa, is_easy_managed=True, agy_runner=SimpleNamespace()
        )
        is False
    )

    cfg_report = SimpleNamespace(
        stop_after="qa",
        qa_repair="report",
        qa_repair_manifest=None,
    )
    assert (
        should_enable_streaming_qa(cfg_report, is_easy_managed=True, agy_runner=runner)
        is False
    )


def test_streaming_qa_coordinator_single_writer_snapshots_and_zero_duplicate_qa_node(
    tmp_path, monkeypatch
):
    import json
    import threading
    from types import SimpleNamespace

    from dich_truyen_agent.checkpoints import approve_full_crawl
    from dich_truyen_agent.models import (
        BookState,
        ChapterCatalog,
        CrawlReport,
        StageRecord,
        StageStatus,
    )
    from dich_truyen_agent.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig
    from dich_truyen_agent.orchestrator.routing_store import RoutingStore
    import dich_truyen_agent.orchestrator.streaming_qa as streaming_qa_mod
    from dich_truyen_agent.orchestrator.streaming_qa import (
        PRE_QA_SNAPSHOTS_DIRNAME,
        StreamingEasyQACoordinator,
        save_pre_qa_snapshot,
    )
    from dich_truyen_agent.storage import (
        atomic_write_text,
        atomic_write_yaml,
        load_yaml_model,
        sha256_file,
    )
    from orchestrator_support import build_crawl_approved_workspace

    wf = build_crawl_approved_workspace(tmp_path / "stream-book", chapter_count=2)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    run_dir = wf.root / "reports" / "runs" / "run-stream"
    run_dir.mkdir(parents=True, exist_ok=True)
    prov_path = wf.root / "reports" / "easy-provenance.json"
    prov_data: dict[str, Any] = {}
    vi_texts: dict[int, str] = {}
    raw_texts: dict[int, str] = {}
    shas: dict[int, str] = {}

    for i, ch in enumerate(cat.chapters):
        cid = ch.chapter_id
        rf = wf.root / "raw" / ch.raw_filename
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        raw_txt = f"第{cid}章 测试\n林青摇头。\n"
        vi_txt = f"# Chương {cid}: Thử\n\nLâm Thanh lắc đầu.\n"
        atomic_write_text(rf, raw_txt)
        atomic_write_text(tf, vi_txt)
        sha = sha256_file(tf)
        raw_texts[cid] = raw_txt
        vi_texts[cid] = vi_txt
        shas[cid] = sha
        prov_data[str(cid)] = {
            "revision": "easy-v2",
            "promoted_sha256": sha,
            "is_note": False,
        }
        st.chapters[i].raw.sha256 = sha256_file(rf)
        st.chapters[i].translation = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"translations/{ch.translation_filename}",
            sha256=sha,
        )
    atomic_write_yaml(wf.state, st)
    approve_full_crawl(wf.root, load_yaml_model(wf.report, CrawlReport))
    atomic_write_text(prov_path, json.dumps(prov_data, indent=2, sort_keys=True))
    atomic_write_text(
        wf.root / "reports" / "routing-pointer.json",
        json.dumps({"run_id": "run-stream"}),
    )

    main_tid = threading.get_ident()
    worker_tids: list[int] = []
    revision_tids: list[int] = []
    traced_invs: list[dict[str, Any]] = []

    orig_begin = streaming_qa_mod.begin_revision

    def tracked_begin(*args: Any, **kwargs: Any) -> Any:
        revision_tids.append(threading.get_ident())
        return orig_begin(*args, **kwargs)

    monkeypatch.setattr(streaming_qa_mod, "begin_revision", tracked_begin)

    def fake_agy(prompt: str, *, model: str, phase: str) -> dict[str, Any]:
        worker_tids.append(threading.get_ident())
        last_r_1 = _format_interleaved_bilingual_with_last_region(
            raw_texts[1], vi_texts[1]
        )[1]
        last_r_2 = _format_interleaved_bilingual_with_last_region(
            raw_texts[2], vi_texts[2]
        )[1]
        return {
            "status": "ok",
            "duration_seconds": 0.2,
            "usage": {"input_tokens": 50, "cache_read_tokens": 0, "output_tokens": 10},
            "result": {
                "chapters": {
                    "1": {
                        "checked_last_region": last_r_1,
                        "defects": [
                            {
                                "code": "major_mistranslation",
                                "line": 3,
                                "source_ids": ["s2"],
                            }
                        ],
                        "patches": [{"line": 3, "text": "Lâm Thanh gật đầu."}],
                    },
                    "2": {
                        "checked_last_region": last_r_2,
                        "defects": [],
                        "patches": [],
                    },
                }
            },
        }

    store = RoutingStore(run_dir)
    tracer = SimpleNamespace(record_invocation=traced_invs.append)
    coord = StreamingEasyQACoordinator(
        workspace_root=wf.root,
        run_dir=run_dir,
        store=store,
        scope_digest="s" * 64,
        epoch=0,
        agy_batch_call=fake_agy,
        model="gemini-4-neon-medium",
        style_name="tien_hiep",
        tone="archaic",
        tracer=tracer,
        max_workers=2,
        max_chapters=2,
        max_cjk=6800,
    )

    for cid in (1, 2):
        coord.enqueue_chapter(
            chapter_id=cid,
            raw=raw_texts[cid],
            vi=vi_texts[cid],
            promoted_sha256=shas[cid],
            cjk=10,
            revision="easy-v2",
            gloss_excerpt="",
            rejected_aliases=set(),
            is_note=False,
        )

    # Snapshot files written before QA finishes and skip overwrite if already present
    snap1 = run_dir / PRE_QA_SNAPSHOTS_DIRNAME / "ch-0001.txt"
    snap2 = run_dir / PRE_QA_SNAPSHOTS_DIRNAME / "ch-0002.txt"
    assert snap1.is_file() and snap2.is_file()
    assert snap1.read_text(encoding="utf-8") == vi_texts[1]
    save_pre_qa_snapshot(run_dir, 1, "SHOULD NOT OVERWRITE")
    assert snap1.read_text(encoding="utf-8") == vi_texts[1]

    res = coord.finish_and_drain()
    assert res["status"] == "ok"
    assert sorted(res["audited_cids"]) == [1, 2]
    assert len(res["revisions"]) == 1
    assert worker_tids and all(tid != main_tid for tid in worker_tids)
    assert revision_tids and all(tid == main_tid for tid in revision_tids)
    assert len(traced_invs) == 1

    tf1 = wf.root / "translations" / cat.chapters[0].translation_filename
    tf2 = wf.root / "translations" / cat.chapters[1].translation_filename
    assert "Lâm Thanh gật đầu." in tf1.read_text(encoding="utf-8")
    updated_prov = json.loads(prov_path.read_text(encoding="utf-8"))
    assert updated_prov["1"]["qa_audited_sha256"] == sha256_file(tf1)
    assert updated_prov["2"]["qa_audited_sha256"] == sha256_file(tf2)

    # Running qa_node afterward must make ZERO duplicate cloud calls
    cloud_calls = 0

    def fail_if_called(**_kw: Any) -> Any:
        nonlocal cloud_calls
        cloud_calls += 1
        raise AssertionError("qa_node made a duplicate cloud QA call")

    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        engine="hybrid",
        requested_engine="hybrid",
        effective_engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v2",
        start_at="qa",
        stop_after="qa",
        qa_repair="auto",
        auto_approve=True,
    )
    qa_runner = SimpleNamespace(open_translation_session=fail_if_called)
    orch = BookOrchestrator(runner=qa_runner)
    qa_out = orch.start(cfg)
    assert cloud_calls == 0
    assert qa_out.status == "completed"


def test_streaming_qa_coordinator_quota_stop_commits_completed_and_skips_new(tmp_path):
    import json
    import threading

    from dich_truyen_agent.models import ChapterCatalog
    from dich_truyen_agent.orchestrator.routing_store import RoutingStore
    from dich_truyen_agent.orchestrator.streaming_qa import (
        StreamingEasyQACoordinator,
    )
    from dich_truyen_agent.storage import (
        atomic_write_text,
        load_yaml_model,
        sha256_file,
    )
    from orchestrator_support import build_crawl_approved_workspace

    wf = build_crawl_approved_workspace(tmp_path / "quota-book", chapter_count=5)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    run_dir = wf.root / "reports" / "runs" / "run-q"
    run_dir.mkdir(parents=True, exist_ok=True)
    prov_path = wf.root / "reports" / "easy-provenance.json"
    prov_data: dict[str, Any] = {}
    raw_texts: dict[int, str] = {}
    vi_texts: dict[int, str] = {}
    shas: dict[int, str] = {}

    for ch in cat.chapters:
        cid = ch.chapter_id
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        raw_txt = f"第{cid}章 测试\n林青走。\n"
        vi_txt = f"# Chương {cid}: Đi\n\nLâm Thanh đi.\n"
        atomic_write_text(tf, vi_txt)
        sha = sha256_file(tf)
        raw_texts[cid] = raw_txt
        vi_texts[cid] = vi_txt
        shas[cid] = sha
        prov_data[str(cid)] = {
            "revision": "easy-v2",
            "promoted_sha256": sha,
            "is_note": False,
        }
    atomic_write_text(prov_path, json.dumps(prov_data, indent=2, sort_keys=True))

    called_phases: list[str] = []
    call_lock = threading.Lock()

    def quota_agy(prompt: str, *, model: str, phase: str) -> dict[str, Any]:
        with call_lock:
            called_phases.append(phase)
        if phase == "final_qa_batch_1":
            last_r_1 = _format_interleaved_bilingual_with_last_region(
                raw_texts[1], vi_texts[1]
            )[1]
            last_r_2 = _format_interleaved_bilingual_with_last_region(
                raw_texts[2], vi_texts[2]
            )[1]
            return {
                "status": "ok",
                "duration_seconds": 0.1,
                "usage": {
                    "input_tokens": 10,
                    "cache_read_tokens": 0,
                    "output_tokens": 5,
                },
                "result": {
                    "chapters": {
                        "1": {
                            "checked_last_region": last_r_1,
                            "defects": [],
                            "patches": [],
                        },
                        "2": {
                            "checked_last_region": last_r_2,
                            "defects": [],
                            "patches": [],
                        },
                    }
                },
            }
        return {"status": "quota_wait_5h", "error_code": "quota_5h"}

    store = RoutingStore(run_dir)
    coord = StreamingEasyQACoordinator(
        workspace_root=wf.root,
        run_dir=run_dir,
        store=store,
        scope_digest="q" * 64,
        epoch=0,
        agy_batch_call=quota_agy,
        model="gemini-4-neon-medium",
        style_name="tien_hiep",
        tone="archaic",
        max_workers=1,
        max_chapters=2,
        max_cjk=6800,
    )

    for cid in (1, 2, 3, 4):
        coord.enqueue_chapter(
            chapter_id=cid,
            raw=raw_texts[cid],
            vi=vi_texts[cid],
            promoted_sha256=shas[cid],
            cjk=10,
            revision="easy-v2",
            gloss_excerpt="",
            rejected_aliases=set(),
            is_note=False,
        )

    # Wait for batch 1 & batch 2 to finish with max_workers=1
    drain_res = coord.finish_and_drain()
    # Now enqueue chapter 5 after quota_stop is set -> must NOT submit new batch
    coord.enqueue_chapter(
        chapter_id=5,
        raw=raw_texts[5],
        vi=vi_texts[5],
        promoted_sha256=shas[5],
        cjk=10,
        revision="easy-v2",
        gloss_excerpt="",
        rejected_aliases=set(),
        is_note=False,
    )

    assert coord.has_quota_stop() is not None
    assert drain_res["status"] == "quota_wait_5h"
    assert drain_res["error_code"] == "quota_5h"
    assert sorted(drain_res["audited_cids"]) == [1, 2]
    assert "final_qa_batch_3" not in called_phases

    updated_prov = json.loads(prov_path.read_text(encoding="utf-8"))
    assert updated_prov["1"]["qa_audited_sha256"] == shas[1]
    assert updated_prov["2"]["qa_audited_sha256"] == shas[2]
    assert "qa_audited_sha256" not in updated_prov["3"]
    assert "qa_audited_sha256" not in updated_prov["4"]
    assert "qa_audited_sha256" not in updated_prov["5"]
