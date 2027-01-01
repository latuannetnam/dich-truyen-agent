from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pytest

from dich_truyen_agent.models import (
    BookState,
    ChapterCatalog,
    StageRecord,
    StageStatus,
)
from dich_truyen_agent.orchestrator.final_qa import run_final_qa
from dich_truyen_agent.orchestrator.routing_store import RoutingStore
from dich_truyen_agent.storage import (
    atomic_write_text,
    atomic_write_yaml,
    load_yaml_model,
    sha256_file,
)
from orchestrator_support import build_crawl_approved_workspace


@pytest.fixture
def final_case(tmp_path: Path):
    def _run(
        *,
        new_dependent_error: bool = False,
        pause_after: int | None = None,
        resume: bool = False,
    ):
        wf = build_crawl_approved_workspace(tmp_path / "final-book", chapter_count=2)
        cat = load_yaml_model(wf.catalog, ChapterCatalog)
        st = load_yaml_model(wf.state, BookState)
        st = st.model_copy(update={"easy_revision_managed": True})
        for i, ch in enumerate(cat.chapters):
            tf = wf.root / "translations" / ch.translation_filename
            tf.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(
                tf, f"# Chương {ch.chapter_id}: Test\n\nBản cũ {ch.chapter_id}.\n"
            )
            st.chapters[i].translation = StageRecord(
                status=StageStatus.COMPLETED,
                canonical_path=f"translations/{ch.translation_filename}",
                sha256=sha256_file(tf),
            )
        atomic_write_yaml(wf.state, st)

        run_dir = wf.root / "reports" / "runs" / "run-1"
        store = RoutingStore(run_dir)
        scope = "s" * 64
        scan_calls = 0

        def scan(root: Path) -> list[dict]:
            nonlocal scan_calls
            scan_calls += 1
            ch1_file = root / "translations" / cat.chapters[0].translation_filename
            ch2_file = root / "translations" / cat.chapters[1].translation_filename
            if new_dependent_error:
                # Always reports a brand-new dependent error on alternating chapters
                target_ch = 1 if (scan_calls % 2 == 1) else 2
                tf = ch1_file if target_ch == 1 else ch2_file
                return [
                    {
                        "chapter_id": target_ch,
                        "severity": "error",
                        "reason_code": f"dep_err_{scan_calls}",
                        "content_hash": sha256_file(tf),
                        "source_hash": sha256(b"src").hexdigest(),
                    }
                ]
            return []

        def repair_group(group: dict, texts: dict[int, str], round_no: int) -> dict:
            if (
                pause_after is not None
                and round_no == pause_after
                and not resume_flag["active"]
            ):
                return {"status": "paused", "error_code": "quota_pause_weekly"}
            return {
                "status": "ok",
                "replacements": {
                    cid: txt.replace("Bản cũ", f"Bản mới r{round_no}")
                    for cid, txt in texts.items()
                },
            }

        resume_flag = {"active": False}
        ctx = {
            "store": store,
            "scope_digest": scope,
            "epoch": 0,
            "provenance": lambda root: {
                "scope": [1, 2],
                "chapters": {
                    ch.chapter_id: {
                        "revision": "easy-v1",
                        "verified": True,
                        "content_hash": sha256_file(
                            root / "translations" / ch.translation_filename
                        ),
                        "source_hash": sha256(b"src").hexdigest(),
                    }
                    for ch in cat.chapters
                },
            },
            "scan_findings": scan,
            "repair_group": repair_group,
        }
        res = run_final_qa(wf.root, ctx, mode="auto")
        if resume and res["status"] == "paused":
            resume_flag["active"] = True
            res = run_final_qa(wf.root, ctx, mode="auto")
        return res

    return _run


def test_two_rounds_survive_resume(final_case):
    r = final_case(new_dependent_error=True, pause_after=1, resume=True)
    assert r["rounds"] == 2 and r["status"] == "blocked"
    assert r["error_code"] == "needs_repair"


def test_report_warning_only_mixed_agy_hold_and_manual_manifest(tmp_path: Path):
    import json
    from dich_truyen_agent.orchestrator.final_qa import validate_manual_manifest

    wf = build_crawl_approved_workspace(tmp_path / "manual-book", chapter_count=2)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    files = {}
    for i, ch in enumerate(cat.chapters):
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(tf, f"# Chương {ch.chapter_id}: T\n\nCũ {ch.chapter_id}.\n")
        st.chapters[i].translation = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"translations/{ch.translation_filename}",
            sha256=sha256_file(tf),
        )
        files[ch.chapter_id] = tf
    atomic_write_yaml(wf.state, st)
    store = RoutingStore(wf.root / "reports" / "runs" / "run-1")
    scope = "m" * 64

    # 1. Warning-only -> zero repair calls
    rep_calls = 0

    def spy_repair(*_a):
        nonlocal rep_calls
        rep_calls += 1
        return {"status": "ok", "replacements": {}}

    w_res = run_final_qa(
        wf.root,
        {
            "store": store,
            "scope_digest": scope,
            "scan_findings": lambda _r: [
                {"chapter_id": 1, "severity": "warning", "reason_code": "style"}
            ],
            "repair_group": spy_repair,
        },
        mode="auto",
    )
    assert w_res["status"] == "ok"
    assert rep_calls == 0

    # 2. Report-only -> zero repair calls even on errors
    r_res = run_final_qa(
        wf.root,
        {
            "store": store,
            "scope_digest": scope,
            "scan_findings": lambda _r: [
                {
                    "chapter_id": 1,
                    "severity": "error",
                    "reason_code": "alias",
                    "content_hash": sha256_file(files[1]),
                }
            ],
            "repair_group": spy_repair,
        },
        mode="report",
    )
    assert r_res["status"] == "blocked"
    assert rep_calls == 0

    # 3. Easy + pure-agy dependency group held when agy check fails (never sent to Gemma!)
    h_res = run_final_qa(
        wf.root,
        {
            "store": store,
            "scope_digest": scope,
            "provenance": lambda _r: {
                "scope": [1, 2],
                "chapters": {
                    1: {
                        "revision": "easy-v1",
                        "verified": True,
                        "content_hash": sha256_file(files[1]),
                    },
                    2: {
                        "revision": "agy",
                        "verified": True,
                        "content_hash": sha256_file(files[2]),
                    },
                },
                "term_index": {"甲": {1, 2}},
            },
            "scan_findings": lambda _r: [
                {
                    "chapter_id": 1,
                    "severity": "error",
                    "reason_code": "alias",
                    "term": "甲",
                    "content_hash": sha256_file(files[1]),
                }
            ],
            "verify_agy_dependency": lambda _deps, _jobs: {"ok": False},
            "repair_group": spy_repair,
        },
        mode="auto",
    )
    assert h_res["status"] == "blocked"
    assert rep_calls == 0

    # 4. Manual manifest validates hash/path/group and rejects stale base_hash
    staging_fix = wf.root / "staging" / "ch1-fix.txt"
    staging_fix.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(staging_fix, "# Chương 1: T\n\nĐã sửa tay.\n")
    manifest = wf.root / "staging" / "fix.json"
    manifest.write_text(
        json.dumps(
            {
                "group_id": "g1",
                "entries": [
                    {
                        "chapter_id": 1,
                        "source_hash": "s1",
                        "base_hash": "STALE",
                        "finding_ids": ["f1"],
                        "path": "staging/ch1-fix.txt",
                        "proposed_sha256": sha256_file(staging_fix),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="stale base_hash"):
        validate_manual_manifest(
            wf.root, manifest, {"group_id": "g1", "chapter_ids": [1]}
        )

    # Fix base_hash -> passes validation
    manifest.write_text(
        json.dumps(
            {
                "group_id": "g1",
                "entries": [
                    {
                        "chapter_id": 1,
                        "source_hash": "s1",
                        "base_hash": sha256_file(files[1]),
                        "finding_ids": ["f1"],
                        "path": "staging/ch1-fix.txt",
                        "proposed_sha256": sha256_file(staging_fix),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    repl = validate_manual_manifest(
        wf.root, manifest, {"group_id": "g1", "chapter_ids": [1]}
    )
    assert repl[1] == "# Chương 1: T\n\nĐã sửa tay.\n"


def test_batch_easy_chapters_for_qa_dual_caps_and_note_skip():
    from dich_truyen_agent.orchestrator.final_qa import batch_easy_chapters_for_qa

    chapters = [
        {"chapter_id": 670, "cjk": 2000, "is_note": False},
        {"chapter_id": 671, "cjk": 4200, "is_note": False},
        {"chapter_id": 672, "cjk": 5800, "is_note": False},
        {"chapter_id": 673, "cjk": 2100, "is_note": False},
        {"chapter_id": 674, "cjk": 2300, "is_note": False},
        {"chapter_id": 1453, "cjk": 234, "is_note": True},
        {
            "chapter_id": 1454,
            "cjk": 12000,
            "is_note": False,
        },  # > max_cjk alone -> 1-ch batch
    ]
    batches = batch_easy_chapters_for_qa(chapters, max_chapters=5, max_cjk=10_000)
    id_batches = [[c["chapter_id"] for c in b] for b in batches]
    # 670+671=6200 <= 10k; adding 672=12000 > 10k -> split; 672+673+674=10200 > 10k -> [672,673], [674]; 1453 skipped; 1454 alone
    assert id_batches == [[670, 671], [672, 673], [674], [1454]]


def test_run_batched_bilingual_qa_validates_commits_and_handles_quota_pause(
    tmp_path: Path,
):
    from dich_truyen_agent.orchestrator.final_qa import (
        SEVERE_DEFECT_CODES,
        _format_interleaved_bilingual_with_last_region,
        run_batched_bilingual_qa,
    )

    assert len(SEVERE_DEFECT_CODES) == 7
    wf = build_crawl_approved_workspace(tmp_path / "batched-qa-book", chapter_count=2)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    expected_last = {}
    for i, ch in enumerate(cat.chapters):
        raw_txt = f"第{ch.chapter_id}章 山门\n第{ch.chapter_id}章 山门\n他没有答应，【获得灵石100块】。"
        vi_txt = f"# Chương {ch.chapter_id}: Sơn Môn\n\nHắn đã đồng ý, [Nhận được linh thạch 100].\n"
        rf = wf.root / "raw" / ch.raw_filename
        rf.write_text(raw_txt, encoding="utf-8")
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(tf, vi_txt)
        st.chapters[i].translation = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"translations/{ch.translation_filename}",
            sha256=sha256_file(tf),
        )
        expected_last[ch.chapter_id] = _format_interleaved_bilingual_with_last_region(
            raw_txt, vi_txt
        )[1]
    atomic_write_yaml(wf.state, st)
    (wf.root / "style.yaml").write_text(
        "name: tien_hiep\ntone: archaic\n", encoding="utf-8"
    )

    run_dir = wf.root / "reports" / "runs" / "run-bqa-1"
    store = RoutingStore(run_dir)
    scope = "b" * 64
    calls: list[str] = []

    def fake_agy_batch(prompt: str, *, model: str, phase: str):
        calls.append(phase)
        # Ch 1 gets a valid surgical patch; Ch 2 gets an invalid patch (introduces modern pronoun tôi + CJK)
        return {
            "status": "ok",
            "result": {
                "chapters": {
                    "1": {
                        "checked_last_region": expected_last[1],
                        "defects": [
                            {"code": "negation_flip", "line": 3, "source_ids": ["s2"]}
                        ],
                        "patches": [
                            {
                                "line": 3,
                                "text": "Hắn không đồng ý, [Nhận được linh thạch 100].",
                            }
                        ],
                    },
                    "2": {
                        "checked_last_region": expected_last[2],
                        "defects": [
                            {"code": "negation_flip", "line": 3, "source_ids": ["s2"]}
                        ],
                        "patches": [
                            {
                                "line": 3,
                                "text": "Chuyện này tôi không đồng ý 灵石.",
                            }
                        ],
                    },
                }
            },
            "usage": {"input_tokens": 200, "cache_read_tokens": 0, "output_tokens": 80},
            "duration_seconds": 1.2,
        }

    res = run_batched_bilingual_qa(
        wf.root,
        store=store,
        scope_digest=scope,
        epoch=0,
        chapter_ids=[1, 2],
        agy_batch_call=fake_agy_batch,
        model="gemini-4-neon-medium",
    )
    assert res["status"] == "ok"
    # Both chapters audited in one Pass-1 batch turn; Ch 2's dropped patch triggers Pass-2 outlier polish
    assert calls == ["final_qa_batch_1", "final_qa_outlier_polish_2"]
    # Ch 1 committed atomically and updated state.yaml sha256
    ch1_path = wf.root / "translations" / cat.chapters[0].translation_filename
    assert "Hắn không đồng ý" in ch1_path.read_text(encoding="utf-8")
    st_after = load_yaml_model(wf.state, BookState)
    assert st_after.chapters[0].translation.sha256 == sha256_file(ch1_path)
    # Ch 2 invalid patch (CJK + modern pronoun) rejected deterministically, original intact
    ch2_path = wf.root / "translations" / cat.chapters[1].translation_filename
    assert "Hắn đã đồng ý" in ch2_path.read_text(encoding="utf-8")
    # Report is content-free
    rep_txt = (wf.root / "reports" / "qa-repair.yaml").read_text(encoding="utf-8")
    assert "Hắn không đồng ý" not in rep_txt

    # Quota pause returns cleanly without modifying files
    paused = run_batched_bilingual_qa(
        wf.root,
        store=store,
        scope_digest=scope,
        epoch=0,
        chapter_ids=[2],
        agy_batch_call=lambda _p, **_kw: {
            "status": "quota_wait_5h",
            "error_code": "quota_5h_floor",
        },
        model="gemini-4-neon-medium",
    )
    assert paused["status"] == "quota_wait_5h"


def test_format_interleaved_bilingual_chapter_and_concurrent_batched_qa(
    tmp_path: Path,
):
    import threading
    import time

    from dich_truyen_agent.orchestrator.final_qa import (
        DEFAULT_QA_BATCH_MAX_CHAPTERS,
        DEFAULT_QA_BATCH_MAX_CJK,
        DEFAULT_QA_MAX_WORKERS,
        _build_bilingual_qa_prompt,
        _format_interleaved_bilingual_with_last_region,
        format_interleaved_bilingual_chapter,
        run_batched_bilingual_qa,
    )

    assert DEFAULT_QA_BATCH_MAX_CHAPTERS == 2
    assert DEFAULT_QA_BATCH_MAX_CJK == 3_600
    assert DEFAULT_QA_MAX_WORKERS == 5
    sample_prompt, _ = _build_bilingual_qa_prompt(
        [
            {
                "chapter_id": 1,
                "raw": "碧空白云。",
                "vi": "# Chương 1: Trời\n\nMây xanh biếc trắng.",
            }
        ],
        gloss_excerpt="",
        style_name="tien_hiep",
        tone="archaic",
    )
    assert "TUYỆT ĐỐI KHÔNG sửa lỗi chọn từ phong cách nhỏ" not in sample_prompt
    assert "Nhóm B — Chuốt mượt đọc giải trí tự nhiên" in sample_prompt

    raw = "第一章 山门\n林青走进山门。\n【获得灵石100块】\n他微微点头。"
    vi = (
        "# Chương 1: Sơn Môn\n\n"
        "Lâm Thanh bước vào sơn môn.\n"
        "[Nhận được linh thạch 100]\n"
        "Hắn khẽ gật đầu.\n"
    )
    interleaved = format_interleaved_bilingual_chapter(raw, vi)
    # Every non-blank Vietnamese line appears with its exact 1-indexed L<n>: prefix
    assert "L1: # Chương 1: Sơn Môn" in interleaved
    assert "L3: Lâm Thanh bước vào sơn môn." in interleaved
    assert "L4: [Nhận được linh thạch 100]" in interleaved
    assert "L5: Hắn khẽ gật đầu." in interleaved
    # Source lines are interleaved directly above their corresponding Vietnamese lines
    assert interleaved.index("林青走进山门。") < interleaved.index("L3:")
    assert interleaved.index("L3:") < interleaved.index("【获得灵石100块】")
    assert interleaved.index("【获得灵石100块】") < interleaved.index("L4:")

    # Test concurrent batch execution across 4 chapters (2 batches of 2) with barrier
    wf = build_crawl_approved_workspace(tmp_path / "concurrent-bqa", chapter_count=4)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    (wf.root / "style.yaml").write_text(
        "name: tien_hiep\ntone: archaic\n", encoding="utf-8"
    )
    expected_last = {}
    for i, ch in enumerate(cat.chapters):
        raw_txt = f"第{ch.chapter_id}章 试炼\n他没有答应。"
        vi_txt = f"# Chương {ch.chapter_id}: Thí Luyện\n\nHắn đã đồng ý.\n"
        rf = wf.root / "raw" / ch.raw_filename
        rf.write_text(raw_txt, encoding="utf-8")
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(tf, vi_txt)
        st.chapters[i].translation = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"translations/{ch.translation_filename}",
            sha256=sha256_file(tf),
        )
        expected_last[ch.chapter_id] = _format_interleaved_bilingual_with_last_region(
            raw_txt, vi_txt
        )[1]
    atomic_write_yaml(wf.state, st)
    run_dir = wf.root / "reports" / "runs" / "run-conc-1"
    store = RoutingStore(run_dir)
    barrier = threading.Barrier(2, timeout=3.0)
    seen_prompts: list[str] = []
    lock = threading.Lock()

    def concurrent_agy(prompt: str, *, model: str, phase: str):
        with lock:
            seen_prompts.append(prompt)
        # Both batches MUST run concurrently to pass the barrier
        barrier.wait()
        time.sleep(0.05)
        batch_chs = {"1": 1, "2": 2} if phase.endswith("_1") else {"3": 3, "4": 4}
        return {
            "status": "ok",
            "result": {
                "chapters": {
                    k: {
                        "checked_last_region": expected_last[v],
                        "defects": [
                            {"code": "negation_flip", "line": 3, "source_ids": ["s2"]}
                        ],
                        "patches": [{"line": 3, "text": "Hắn không đồng ý."}],
                    }
                    for k, v in batch_chs.items()
                }
            },
            "usage": {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 40},
            "duration_seconds": 0.2,
        }

    res = run_batched_bilingual_qa(
        wf.root,
        store=store,
        scope_digest="c" * 64,
        epoch=0,
        chapter_ids=[1, 2, 3, 4],
        agy_batch_call=concurrent_agy,
        model="gemini-4-neon-medium",
    )
    assert res["status"] == "ok"
    assert res["batches"] == 2
    assert res["patched_chapters"] == [1, 2, 3, 4]
    assert "wall_seconds" in res and res["wall_seconds"] >= 0.0
    assert all("<aligned_bilingual>" in p for p in seen_prompts)
    assert all("L3:" in p for p in seen_prompts)
    assert all("夫人者" in p and "trợ từ phát ngữ" in p for p in seen_prompts)
    assert all("nhiều mệnh đề" in p for p in seen_prompts)
    assert all("L1" in p and "# Chương" in p for p in seen_prompts)
    assert all("lướt nhanh" not in p for p in seen_prompts)
    assert all("từ đoạn đầu đến đoạn cuối của MỌI chương" in p for p in seen_prompts)
    assert all("bất nhất" in p for p in seen_prompts)


def test_graph_qa_node_preserves_batched_qa_repair_report_and_skips_note(
    tmp_path: Path,
):
    import json
    from datetime import datetime, timezone
    from types import SimpleNamespace
    import yaml

    from dich_truyen_agent.checkpoints import approve_full_crawl
    from dich_truyen_agent.models import CrawlReport
    from dich_truyen_agent.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig

    wf = build_crawl_approved_workspace(tmp_path / "graph-bqa-book", chapter_count=2)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    raws = [
        "第一章 山门\n林青走进山门，没有答应。",
        "聊聊近况\n各位书友晚上好，今天更新晚一点。",
    ]
    vis = [
        "# Chương 1: Sơn Môn\n\nLâm Thanh bước vào sơn môn, đã đồng ý.\n",
        "# Chương 2: Trò Chuyện\n\nChào các đạo hữu, hôm nay cập nhật muộn hơn một chút.\n",
    ]
    prov = {}
    for i, ch in enumerate(cat.chapters):
        rf = wf.root / "raw" / ch.raw_filename
        rf.write_text(raws[i], encoding="utf-8")
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(tf, vis[i])
        st.chapters[i].raw.sha256 = sha256_file(rf)
        st.chapters[i].translation = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"translations/{ch.translation_filename}",
            sha256=sha256_file(tf),
        )
        prov[str(ch.chapter_id)] = {
            "revision": "easy-v1",
            "promoted_sha256": sha256_file(tf),
            "is_note": i == 1,
        }
    atomic_write_yaml(wf.state, st)
    approve_full_crawl(wf.root, load_yaml_model(wf.report, CrawlReport))
    (wf.root / "reports" / "easy-provenance.json").write_text(
        json.dumps(prov), encoding="utf-8"
    )
    (wf.root / "reports" / "routing-pointer.json").write_text(
        json.dumps({"run_id": "run-seed"}), encoding="utf-8"
    )

    seen_prompts: list[str] = []

    class FakeSession:
        def send_turn(self, prompt: str, **_kwargs):
            seen_prompts.append(prompt)
            now = datetime.now(timezone.utc)
            return SimpleNamespace(
                exit_code=0,
                failure_detail="",
                started_at=now,
                ended_at=now,
                data={
                    "response": json.dumps(
                        {
                            "chapters": {
                                "1": {
                                    "checked_last_region": "r2",
                                    "defects": [
                                        {
                                            "code": "negation_flip",
                                            "line": 3,
                                            "source_ids": ["s2"],
                                        }
                                    ],
                                    "patches": [
                                        {
                                            "line": 3,
                                            "text": "Lâm Thanh bước vào sơn môn, không đồng ý.",
                                        }
                                    ],
                                }
                            }
                        }
                    ),
                    "usage": {
                        "input_tokens": 120,
                        "cache_read_tokens": 0,
                        "output_tokens": 50,
                    },
                },
            )

        def close(self):
            pass

    class FakeRunner:
        def open_translation_session(self, **_kwargs):
            return FakeSession()

    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        engine="hybrid",
        requested_engine="hybrid",
        effective_engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v1",
        start_at="qa",
        stop_after="qa",
        auto_approve=True,
    )
    orch = BookOrchestrator(runner=FakeRunner())
    res = orch.start(cfg)
    assert res.status == "completed"
    # Note chapter 2 was skipped by batched QA
    assert len(seen_prompts) == 1
    assert "CHAPTER 1" in seen_prompts[0]
    assert "CHAPTER 2" not in seen_prompts[0]
    # qa-repair.yaml was NOT overwritten with status=blocked/queue_blocked!
    rep = yaml.safe_load((wf.root / "reports" / "qa-repair.yaml").read_text("utf-8"))
    assert rep["status"] == "ok"
    assert len(rep["revisions"]) == 1
    assert rep["blocked_groups"] == []


def test_run_batched_bilingual_qa_injects_archaic_pronoun_sweep(tmp_path: Path):
    wf = build_crawl_approved_workspace(tmp_path / "pronoun-sweep", chapter_count=1)
    (wf.root / "style.yaml").write_text(
        "name: tien_hiep\ntone: archaic\n", encoding="utf-8"
    )
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    ch = cat.chapters[0]
    (wf.root / "raw" / ch.raw_filename).write_text(
        "第一章 测试\n他点点头。\n", encoding="utf-8"
    )
    tf = wf.root / "translations" / ch.translation_filename
    tf.write_text("# Chương 1: Kiểm tra\n\nÔng ta gật đầu.\n", encoding="utf-8")

    store = RoutingStore(wf.root / "reports" / "runs" / "run-1")
    seen: list[str] = []

    def fake_call(prompt: str, *, model: str, phase: str):
        seen.append(prompt)
        return {
            "status": "ok",
            "result": {
                "chapters": {
                    "1": {
                        "checked_last_region": "r2",
                        "defects": [],
                        "patches": [{"line": 3, "text": "Lão gật đầu."}],
                    }
                }
            },
            "usage": {"input_tokens": 50, "cache_read_tokens": 0, "output_tokens": 20},
            "duration_seconds": 0.1,
        }

    from dich_truyen_agent.orchestrator.final_qa import run_batched_bilingual_qa

    out = run_batched_bilingual_qa(
        wf.root,
        store=store,
        scope_digest="p" * 64,
        epoch=0,
        chapter_ids=[1],
        agy_batch_call=fake_call,
        model="gemini-4-neon-medium",
    )
    assert out["status"] == "ok"
    assert len(seen) == 1
    assert "<archaic_pronoun_fixes_required>" in seen[0]
    assert "L3 ('Ông ta')" in seen[0]
    assert "Lão gật đầu." in tf.read_text(encoding="utf-8")


def test_batched_qa_resolves_ledger_findings_and_runs_pronoun_followup_pass(
    tmp_path: Path,
):
    from dich_truyen_agent.orchestrator.final_qa import run_batched_bilingual_qa

    wf = build_crawl_approved_workspace(tmp_path / "followup-pronoun", chapter_count=1)
    (wf.root / "style.yaml").write_text(
        "name: tien_hiep\ntone: archaic\n", encoding="utf-8"
    )
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    ch = cat.chapters[0]
    (wf.root / "raw" / ch.raw_filename).write_text(
        "第一章 测试\n他点点头。\n", encoding="utf-8"
    )
    tf = wf.root / "translations" / ch.translation_filename
    tf.write_text("# Chương 1: Kiểm tra\n\nÔng ta gật đầu.\n", encoding="utf-8")

    scope = "f" * 64
    store = RoutingStore(wf.root / "reports" / "runs" / "run-1")
    store.record_finding(
        scope_digest=scope,
        chapter_id=1,
        content_hash=sha256_file(tf),
        source_hash="s",
        severity="error",
        reason_code="confirmation_serious_defect",
        payload={"score": 6.0, "errors": 1},
    )

    phases: list[str] = []

    def fake_call(prompt: str, *, model: str, phase: str):
        phases.append(phase)
        if phase.startswith("final_qa_batch_"):
            # Round 1 mistakenly returns empty patches despite archaic pronoun hint
            return {
                "status": "ok",
                "result": {
                    "chapters": {
                        "1": {
                            "checked_last_region": "r2",
                            "defects": [],
                            "patches": [],
                        }
                    }
                },
                "usage": {
                    "input_tokens": 50,
                    "cache_read_tokens": 0,
                    "output_tokens": 10,
                },
                "duration_seconds": 0.1,
            }
        # Follow-up pronoun pass fixes line 3 cleanly
        assert "L3: Ông ta gật đầu." in prompt
        return {
            "status": "ok",
            "result": {
                "chapters": {"1": {"patches": [{"line": 3, "text": "Lão gật đầu."}]}}
            },
            "usage": {"input_tokens": 30, "cache_read_tokens": 0, "output_tokens": 10},
            "duration_seconds": 0.05,
        }

    out = run_batched_bilingual_qa(
        wf.root,
        store=store,
        scope_digest=scope,
        epoch=0,
        chapter_ids=[1],
        agy_batch_call=fake_call,
        model="gemini-4-neon-medium",
    )
    assert out["status"] == "ok"
    assert phases == ["final_qa_batch_1", "final_qa_pronoun_1"]
    assert "Lão gật đầu." in tf.read_text(encoding="utf-8")
    assert store.list_findings(scope, include_resolved=False) == []


def test_batch_easy_chapters_rebalances_orphan_tail_and_pairs_3k_chapters():
    from dich_truyen_agent.orchestrator.final_qa import batch_easy_chapters_for_qa

    # [3, 1] -> [2, 2]
    b4 = batch_easy_chapters_for_qa(
        [{"chapter_id": i, "cjk": 2200} for i in range(1, 5)],
        max_chapters=3,
        max_cjk=7_500,
    )
    assert [[c["chapter_id"] for c in b] for b in b4] == [[1, 2], [3, 4]]

    # [3, 3, 1] -> [3, 2, 2]
    b7 = batch_easy_chapters_for_qa(
        [{"chapter_id": i, "cjk": 2200} for i in range(1, 8)],
        max_chapters=3,
        max_cjk=7_500,
    )
    assert [[c["chapter_id"] for c in b] for b in b7] == [[1, 2, 3], [4, 5], [6, 7]]

    # Under reader-first default (3,600 CJK), ~3k CJK chapters audit 1-on-1 for focused editing
    b5 = batch_easy_chapters_for_qa(
        [{"chapter_id": i, "cjk": 3000} for i in range(1, 6)]
    )
    assert [[c["chapter_id"] for c in b] for b in b5] == [[1], [2], [3], [4], [5]]

    # Explicit 6,800 CJK cap still pairs ~3k CJK chapters
    b5_paired = batch_easy_chapters_for_qa(
        [{"chapter_id": i, "cjk": 3000} for i in range(1, 6)], max_cjk=6_800
    )
    assert [[c["chapter_id"] for c in b] for b in b5_paired] == [[1, 2], [3, 4], [5]]


def test_triple_batch_retries_missing_or_short_checked_last_region_and_injects_soft_hints(
    tmp_path: Path,
):
    from dich_truyen_agent.orchestrator.final_qa import (
        _format_interleaved_bilingual_with_last_region,
        run_batched_bilingual_qa,
    )

    wf = build_crawl_approved_workspace(tmp_path / "triple-bqa", chapter_count=3)
    (wf.root / "style.yaml").write_text(
        "name: tien_hiep\ntone: archaic\n", encoding="utf-8"
    )
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    expected_last = {}
    for i, ch in enumerate(cat.chapters):
        raw = f"第{ch.chapter_id}章 山门\n林青走进山门，说道：“不错。”\n"
        vi = f"# Chương {ch.chapter_id}: Sơn Môn\n\nLâm Thanh bước vào sơn môn, bất quá vẫn im lặng.\n"
        rf = wf.root / "raw" / ch.raw_filename
        rf.write_text(raw, encoding="utf-8")
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(tf, vi)
        st.chapters[i].translation = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"translations/{ch.translation_filename}",
            sha256=sha256_file(tf),
        )
        _, last_r = _format_interleaved_bilingual_with_last_region(raw, vi)
        expected_last[ch.chapter_id] = last_r
    atomic_write_yaml(wf.state, st)

    phases: list[str] = []
    prompts: list[str] = []

    def fake_agy(prompt: str, *, model: str, phase: str):
        phases.append(phase)
        prompts.append(prompt)
        if phase.startswith("final_qa_batch_"):
            return {
                "status": "ok",
                "result": {
                    "chapters": {
                        "1": {
                            "checked_last_region": expected_last[1],
                            "defects": [],
                            "patches": [],
                        },
                        "2": {
                            "checked_last_region": expected_last[2],
                            "defects": [],
                            "patches": [],
                        },
                        # Chapter 3 reports truncated region -> MUST trigger single-chapter retry
                        "3": {
                            "checked_last_region": "r1",
                            "defects": [],
                            "patches": [],
                        },
                    }
                },
                "usage": {
                    "input_tokens": 100,
                    "cache_read_tokens": 0,
                    "output_tokens": 20,
                },
                "duration_seconds": 0.1,
            }
        assert phase == "final_qa_retry_3"
        return {
            "status": "ok",
            "result": {
                "chapters": {
                    "3": {
                        "checked_last_region": expected_last[3],
                        "defects": [],
                        "patches": [
                            {
                                "line": 3,
                                "text": "Lâm Thanh bước vào sơn môn, có điều vẫn im lặng.",
                            }
                        ],
                    }
                }
            },
            "usage": {"input_tokens": 60, "cache_read_tokens": 0, "output_tokens": 20},
            "duration_seconds": 0.1,
        }

    store = RoutingStore(wf.root / "reports" / "runs" / "run-triple")
    res = run_batched_bilingual_qa(
        wf.root,
        store=store,
        scope_digest="t" * 64,
        epoch=0,
        chapter_ids=[1, 2, 3],
        agy_batch_call=fake_agy,
        model="gemini-4-neon-medium",
        max_chapters=3,
        max_cjk=7_500,
        chapter_revisions={1: "easy-v2", 2: "easy-v2", 3: "easy-v2"},
    )
    assert res["status"] == "ok"
    assert res["batches"] == 1
    assert "final_qa_retry_3" in phases
    assert any("<archaic_diction_hints>" in p for p in prompts)
    assert 3 in res["patched_chapters"]
    ch3_txt = (
        wf.root / "translations" / cat.chapters[2].translation_filename
    ).read_text(encoding="utf-8")
    assert "có điều vẫn im lặng" in ch3_txt

    # Verify easy-v1 chapters do NOT receive <archaic_diction_hints>
    v1_prompts: list[str] = []

    def fake_agy_v1(prompt: str, *, model: str, phase: str):
        v1_prompts.append(prompt)
        return {
            "status": "ok",
            "result": {
                "chapters": {
                    "1": {
                        "checked_last_region": expected_last[1],
                        "defects": [],
                        "patches": [],
                    },
                    "2": {
                        "checked_last_region": expected_last[2],
                        "defects": [],
                        "patches": [],
                    },
                    "3": {
                        "checked_last_region": expected_last[3],
                        "defects": [],
                        "patches": [],
                    },
                }
            },
            "usage": {"input_tokens": 10, "cache_read_tokens": 0, "output_tokens": 5},
            "duration_seconds": 0.05,
        }

    run_batched_bilingual_qa(
        wf.root,
        store=store,
        scope_digest="u" * 64,
        epoch=0,
        chapter_ids=[1, 2, 3],
        agy_batch_call=fake_agy_v1,
        model="gemini-4-neon-medium",
        max_chapters=3,
        max_cjk=7_500,
        chapter_revisions={1: "easy-v1", 2: "easy-v1", 3: "easy-v1"},
    )
    assert v1_prompts and all(
        "Gợi ý mềm từ ngữ có thể lệch sắc thái cổ trang:" not in p for p in v1_prompts
    )


def test_double_batch_retries_missing_chapter_key(tmp_path: Path):
    from dich_truyen_agent.orchestrator.final_qa import (
        _format_interleaved_bilingual_with_last_region,
        run_batched_bilingual_qa,
    )

    wf = build_crawl_approved_workspace(tmp_path / "double-missing", chapter_count=2)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    expected_last = {}
    for i, ch in enumerate(cat.chapters):
        raw_txt = f"第{ch.chapter_id}章 山门\n林青点头。"
        vi_txt = f"# Chương {ch.chapter_id}: Sơn Môn\n\nLâm Thanh gật đầu.\n"
        rf = wf.root / "raw" / ch.raw_filename
        rf.write_text(raw_txt, encoding="utf-8")
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(tf, vi_txt)
        st.chapters[i].translation = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"translations/{ch.translation_filename}",
            sha256=sha256_file(tf),
        )
        expected_last[ch.chapter_id] = _format_interleaved_bilingual_with_last_region(
            raw_txt, vi_txt
        )[1]
    atomic_write_yaml(wf.state, st)
    store = RoutingStore(wf.root / "reports" / "runs" / "run-double-missing")
    phases: list[str] = []

    def fake_agy(prompt: str, *, model: str, phase: str):
        phases.append(phase)
        if phase.startswith("final_qa_batch_"):
            # Omit chapter 2 from response
            return {
                "status": "ok",
                "result": {
                    "chapters": {
                        "1": {
                            "checked_last_region": expected_last[1],
                            "defects": [],
                            "patches": [],
                        }
                    }
                },
                "usage": {
                    "input_tokens": 20,
                    "cache_read_tokens": 0,
                    "output_tokens": 5,
                },
                "duration_seconds": 0.05,
            }
        return {
            "status": "ok",
            "result": {"chapters": {"2": {"defects": [], "patches": []}}},
            "usage": {"input_tokens": 10, "cache_read_tokens": 0, "output_tokens": 5},
            "duration_seconds": 0.05,
        }

    res = run_batched_bilingual_qa(
        wf.root,
        store=store,
        scope_digest="m" * 64,
        epoch=0,
        chapter_ids=[1, 2],
        agy_batch_call=fake_agy,
        model="gemini-4-neon-medium",
    )
    assert res["status"] == "ok"
    assert phases == ["final_qa_batch_1", "final_qa_retry_2"]


def test_graph_qa_batch_uses_probe_and_evaluate_quota_guard(tmp_path: Path):
    import json
    from types import SimpleNamespace

    from dich_truyen_agent.checkpoints import approve_full_crawl
    from dich_truyen_agent.models import CrawlReport
    from dich_truyen_agent.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig
    from dich_truyen_agent.orchestrator.quality_agent import _check_quota

    calls: list[tuple[str, object]] = []

    class ProbeOnlyGuard:
        """Mirrors QuotaGuard: exposes probe() + evaluate(), NOT check()."""

        def probe(self):
            calls.append(("probe", None))
            return {"five_hour_remaining": 0.05}

        def evaluate(self, snapshot, *, model: str):
            calls.append(("evaluate", (snapshot, model)))
            return SimpleNamespace(action="wait_5h", reason="quota_5h_floor")

    guard = ProbeOnlyGuard()
    block = _check_quota(guard, "gemini-4-neon-medium", auto_wait_5h=True)
    assert block is not None and block["status"] == "quota_wait_5h"
    assert [c[0] for c in calls] == ["probe", "evaluate"]

    wf = build_crawl_approved_workspace(tmp_path / "graph-quota-bqa", chapter_count=1)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    ch = cat.chapters[0]
    rf = wf.root / "raw" / ch.raw_filename
    rf.write_text("第一章 山门\n林青点头。", encoding="utf-8")
    tf = wf.root / "translations" / ch.translation_filename
    tf.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(tf, "# Chương 1: Sơn Môn\n\nLâm Thanh gật đầu.\n")
    st.chapters[0].raw.sha256 = sha256_file(rf)
    st.chapters[0].translation = StageRecord(
        status=StageStatus.COMPLETED,
        canonical_path=f"translations/{ch.translation_filename}",
        sha256=sha256_file(tf),
    )
    atomic_write_yaml(wf.state, st)
    approve_full_crawl(wf.root, load_yaml_model(wf.report, CrawlReport))
    (wf.root / "reports" / "easy-provenance.json").write_text(
        json.dumps(
            {
                "1": {
                    "revision": "easy-v2",
                    "promoted_sha256": sha256_file(tf),
                    "is_note": False,
                }
            }
        ),
        encoding="utf-8",
    )
    (wf.root / "reports" / "routing-pointer.json").write_text(
        json.dumps({"run_id": "run-seed"}), encoding="utf-8"
    )

    graph_calls: list[str] = []

    class GraphProbeGuard:
        def __init__(self, *args, **kwargs):
            pass

        def probe(self):
            graph_calls.append("probe")
            return {"five_hour_remaining": 0.05}

        def evaluate(self, snapshot, *, model: str):
            graph_calls.append("evaluate")
            return SimpleNamespace(action="pause", reason="weekly_floor")

    class MustNotOpenRunner:
        def open_translation_session(self, **_kwargs):
            raise AssertionError("quota guard should pause before opening session")

    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        engine="hybrid",
        requested_engine="hybrid",
        effective_engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v2",
        start_at="qa",
        stop_after="qa",
        auto_approve=True,
        quota_auto_wait_5h=False,
    )
    orch = BookOrchestrator(runner=MustNotOpenRunner(), quota_guard=GraphProbeGuard())
    res = orch.start(cfg)
    assert res.status == "paused"
    assert "probe" in graph_calls and "evaluate" in graph_calls


def test_failed_retry_does_not_resolve_stale_truncated_chapter_finding(tmp_path: Path):
    from dich_truyen_agent.orchestrator.final_qa import (
        _format_interleaved_bilingual_with_last_region,
        run_batched_bilingual_qa,
    )

    wf = build_crawl_approved_workspace(tmp_path / "retry-fail-bqa", chapter_count=3)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    expected_last = {}
    for i, ch in enumerate(cat.chapters):
        raw = f"第{ch.chapter_id}章 山门\n林青走进山门，说道：“不错。”\n"
        vi = f"# Chương {ch.chapter_id}: Sơn Môn\n\nLâm Thanh bước vào sơn môn.\n"
        rf = wf.root / "raw" / ch.raw_filename
        rf.write_text(raw, encoding="utf-8")
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(tf, vi)
        st.chapters[i].translation = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"translations/{ch.translation_filename}",
            sha256=sha256_file(tf),
        )
        _, last_r = _format_interleaved_bilingual_with_last_region(raw, vi)
        expected_last[ch.chapter_id] = last_r
    atomic_write_yaml(wf.state, st)

    scope = "r" * 64
    store = RoutingStore(wf.root / "reports" / "runs" / "run-retry-fail")
    for ch in cat.chapters:
        tf = wf.root / "translations" / ch.translation_filename
        store.record_finding(
            scope_digest=scope,
            chapter_id=ch.chapter_id,
            content_hash=sha256_file(tf),
            source_hash="s",
            severity="error",
            reason_code="confirmation_serious_defect",
            payload={"errors": 1},
        )

    phases: list[str] = []

    def fake_agy(prompt: str, *, model: str, phase: str):
        phases.append(phase)
        if phase.startswith("final_qa_batch_"):
            return {
                "status": "ok",
                "result": {
                    "chapters": {
                        "1": {
                            "checked_last_region": expected_last[1],
                            "defects": [],
                            "patches": [],
                        },
                        "2": {
                            "checked_last_region": expected_last[2],
                            "defects": [],
                            "patches": [],
                        },
                        # Chapter 3 is truncated with empty defects/patches
                        "3": {
                            "checked_last_region": "r1",
                            "defects": [],
                            "patches": [],
                        },
                    }
                },
                "usage": {
                    "input_tokens": 50,
                    "cache_read_tokens": 0,
                    "output_tokens": 10,
                },
                "duration_seconds": 0.1,
            }
        # Retry fails transiently
        return {"status": "error", "error_code": "transient_timeout"}

    res = run_batched_bilingual_qa(
        wf.root,
        store=store,
        scope_digest=scope,
        epoch=0,
        chapter_ids=[1, 2, 3],
        agy_batch_call=fake_agy,
        model="gemini-4-neon-medium",
        max_chapters=3,
        max_cjk=7_500,
    )
    assert res["status"] == "ok"
    assert phases == ["final_qa_batch_1", "final_qa_retry_3"]
    assert res["audited_chapters"] == [1, 2]
    assert res["unaudited_chapters"] == [3]
    # Chapters 1 and 2 resolved cleanly; chapter 3 MUST remain unresolved
    unresolved_cids = sorted(
        int(f["chapter_id"]) for f in store.list_findings(scope, include_resolved=False)
    )
    assert unresolved_cids == [3]


def test_graph_qa_node_stamps_qa_audited_sha256_only_for_audited_chapters(
    tmp_path: Path,
):
    import json
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from dich_truyen_agent.checkpoints import approve_full_crawl
    from dich_truyen_agent.models import CrawlReport
    from dich_truyen_agent.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.final_qa import (
        _format_interleaved_bilingual_with_last_region,
    )
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig

    wf = build_crawl_approved_workspace(tmp_path / "graph-audit-stamp", chapter_count=3)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    expected_last: dict[int, str | None] = {}
    prov: dict[str, dict[str, object]] = {}
    for i, ch in enumerate(cat.chapters):
        raw = f"第{ch.chapter_id}章 山门\n林青走进山门，说道：“不错。”\n"
        vi = f"# Chương {ch.chapter_id}: Sơn Môn\n\nLâm Thanh bước vào sơn môn.\n"
        rf = wf.root / "raw" / ch.raw_filename
        rf.write_text(raw, encoding="utf-8")
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(tf, vi)
        st.chapters[i].raw.sha256 = sha256_file(rf)
        st.chapters[i].translation = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"translations/{ch.translation_filename}",
            sha256=sha256_file(tf),
        )
        _, last_r = _format_interleaved_bilingual_with_last_region(raw, vi)
        expected_last[ch.chapter_id] = last_r
        prov[str(ch.chapter_id)] = {
            "revision": "easy-v2",
            "promoted_sha256": sha256_file(tf),
            "is_note": False,
        }
    atomic_write_yaml(wf.state, st)
    approve_full_crawl(wf.root, load_yaml_model(wf.report, CrawlReport))
    prov_path = wf.root / "reports" / "easy-provenance.json"
    prov_path.write_text(json.dumps(prov), encoding="utf-8")
    (wf.root / "reports" / "routing-pointer.json").write_text(
        json.dumps({"run_id": "run-stamp"}), encoding="utf-8"
    )

    phases: list[str] = []

    class FakeSession:
        def send_turn(self, prompt: str, **_kwargs):
            now = datetime.now(timezone.utc)
            is_retry = "CHAPTER 3" in prompt and "CHAPTER 1" not in prompt
            phases.append("final_qa_retry_3" if is_retry else "final_qa_batch_1")
            if is_retry:
                return SimpleNamespace(
                    exit_code=1,
                    failure_detail="transient_timeout",
                    started_at=now,
                    ended_at=now,
                    data={},
                )
            return SimpleNamespace(
                exit_code=0,
                failure_detail="",
                started_at=now,
                ended_at=now,
                data={
                    "response": json.dumps(
                        {
                            "chapters": {
                                "1": {
                                    "checked_last_region": expected_last[1],
                                    "defects": [],
                                    "patches": [],
                                },
                                "2": {
                                    "checked_last_region": expected_last[2],
                                    "defects": [],
                                    "patches": [],
                                },
                                "3": {
                                    "checked_last_region": "r1",
                                    "defects": [],
                                    "patches": [],
                                },
                            }
                        }
                    ),
                    "usage": {
                        "input_tokens": 50,
                        "cache_read_tokens": 0,
                        "output_tokens": 10,
                    },
                },
            )

        def close(self):
            pass

    class FakeRunner:
        def open_translation_session(self, **_kwargs):
            return FakeSession()

    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        engine="hybrid",
        requested_engine="hybrid",
        effective_engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v2",
        start_at="qa",
        stop_after="qa",
        auto_approve=True,
    )
    orch = BookOrchestrator(runner=FakeRunner())
    res = orch.start(cfg)
    assert res.status == "completed"
    assert phases == ["final_qa_batch_1", "final_qa_retry_3"]
    updated_prov = json.loads(prov_path.read_text(encoding="utf-8"))
    assert "qa_audited_sha256" in updated_prov["1"]
    assert "qa_audited_sha256" in updated_prov["2"]
    assert "qa_audited_sha256" not in updated_prov["3"]
