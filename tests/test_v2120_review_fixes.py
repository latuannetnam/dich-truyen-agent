from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from dich_truyen_agent.checkpoints import qa_revision_evidence
from dich_truyen_agent.models import (
    BookState,
    ChapterCatalog,
    StageRecord,
    StageStatus,
)
from dich_truyen_agent.orchestrator.easy_monitor import monitor
from dich_truyen_agent.orchestrator.easy_pipeline import (
    recover_easy_boundary,
    run_easy_chapter,
)
from dich_truyen_agent.orchestrator.easy_prompt import plan_easy
from dich_truyen_agent.orchestrator.easy_repair import repair_candidate
from dich_truyen_agent.orchestrator.final_qa import run_final_qa
from dich_truyen_agent.orchestrator.models import (
    OrchestratorConfig,
    RunPolicy,
    resolve_easy_policy,
)
from dich_truyen_agent.orchestrator.routing_store import RoutingStore, make_op_key
from dich_truyen_agent.orchestrator.semantic_qa import audit_candidate
from dich_truyen_agent.qa_transaction import (
    begin_revision,
    commit_revision,
    recover_revision,
)
from dich_truyen_agent.storage import (
    atomic_write_text,
    atomic_write_yaml,
    load_yaml_model,
    sha256_file,
)
from orchestrator_support import build_crawl_approved_workspace
from tools.hybrid_benchmark.v2120.cli import main as bench_main
from tools.hybrid_benchmark.v2120.workspace import PROJECT_ROOT, prepare_slice


def test_c1_run_policy_preserves_policy_digest(tmp_path: Path):
    pol = resolve_easy_policy({}, {"engine": "auto"}, resume=False)
    cfg = (
        OrchestratorConfig(
            workspace_root=tmp_path,
            engine=pol["requested_engine"],
            requested_engine=pol["requested_engine"],
            effective_engine=pol["effective_engine"],
            hybrid_quality_profile=pol["hybrid_quality_profile"],
            hybrid_quality_revision=pol["hybrid_quality_revision"],
            qa_mode=pol["qa_mode"],
            qa_repair=pol["qa_repair"],
            policy_digest=pol["policy_digest"],
        )
        if "policy_digest" in OrchestratorConfig.model_fields
        else OrchestratorConfig(
            workspace_root=tmp_path,
            engine=pol["requested_engine"],
            requested_engine=pol["requested_engine"],
            effective_engine=pol["effective_engine"],
            hybrid_quality_profile=pol["hybrid_quality_profile"],
            hybrid_quality_revision=pol["hybrid_quality_revision"],
            qa_mode=pol["qa_mode"],
            qa_repair=pol["qa_repair"],
        )
    )
    rp = RunPolicy.from_config(cfg)
    assert rp.policy_digest is not None
    assert rp.policy_digest == pol["policy_digest"]


def test_c2_recover_easy_boundary_does_not_commit_stale_state(tmp_path: Path):
    wf = build_crawl_approved_workspace(tmp_path / "rec-book", chapter_count=1)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    tf = wf.root / "translations" / cat.chapters[0].translation_filename
    tf.parent.mkdir(parents=True, exist_ok=True)
    text = "# Chương 1: T\n\nNội dung mới.\n"
    atomic_write_text(tf, text)
    cand_hash = sha256_file(tf)
    # state.yaml is intentionally STILL pending (not completed with cand_hash)
    store = RoutingStore(wf.root / "reports" / "runs" / "run-1")
    scope = "s" * 64
    key = make_op_key(scope, 0, 1, "easy_promote", 1, "src-h")
    store.reserve(
        key,
        {
            "scope_digest": scope,
            "epoch": 0,
            "chapter_id": 1,
            "phase": "easy_promote",
            "attempt": 1,
            "input_hash": "src-h",
        },
    )
    store.finish(key, {"promotion_hash": cand_hash, "next_engine": "hybrid"})
    recover_easy_boundary(wf.root, store, scope=scope)
    # Must NOT mark SQLite committed when state.yaml does not reflect cand_hash!
    assert store.get_operation(key)["committed"] is False


def test_c3_easy_pipeline_and_repair_audit_signature_compatible(tmp_path: Path):
    ws = tmp_path / "ws-sig"
    run_dir = ws / "reports" / "runs" / "run-1"
    store = RoutingStore(run_dir)
    calls = 0

    def three_arg_audit(raw: str, vi: str, _ctx: dict) -> dict:
        nonlocal calls
        calls += 1
        if "Bad" in vi:
            return {
                "status": "ok",
                "findings": [
                    {
                        "code": "alias",
                        "severity": "error",
                        "source_ids": ["s1"],
                        "allowed_lines": [1],
                        "confirmed": True,
                    }
                ],
                "coverage": {"complete": True},
                "public_findings": [],
                "usage": {},
            }
        return {
            "status": "ok",
            "findings": [],
            "coverage": {"complete": True},
            "public_findings": [],
            "usage": {},
        }

    res = run_easy_chapter(
        1,
        {
            "workspace": ws,
            "run_dir": run_dir,
            "scope_digest": "s" * 64,
            "epoch": 0,
            "store": store,
            "official_count": 0,
            "streak": 0,
            "raw": "林青。",
            "ahead": [],
            "locked": {},
            "style": {"name": "tien_hiep"},
            "tail": "",
            "slot": 16384,
            "qa_mode": "selective",
            "local_generate": lambda _p: "Bad line",
            "audit": three_arg_audit,
            "local_patch": lambda _t, _d, _a: {1: "Good line"},
            "promote": lambda _cid, txt, _d, _oh: sha256(
                txt.encode("utf-8")
            ).hexdigest(),
        },
    )
    assert res["status"] == "ok"
    assert calls >= 2


def test_c4_load_workspace_lock_respects_newer_epoch(tmp_path: Path):
    ws = tmp_path / "ws-epoch"
    scope = "e" * 64
    s1 = RoutingStore(ws / "reports" / "runs" / "run-1")
    s1.update_scope_state(scope, {"epoch": 0, "locked_engine": "agy"})
    s2 = RoutingStore(ws / "reports" / "runs" / "run-2")
    s2.update_scope_state(
        scope, {"epoch": 1, "locked_engine": None, "effective_engine": "hybrid"}
    )
    lock = RoutingStore.load_workspace_lock(ws, scope)
    assert lock["epoch"] == 1
    assert lock["locked_engine"] is None


def test_c5_semantic_qa_sends_bilingual_text_and_matches_region_ids():
    raw = "他没有去。\n他没有笑。"
    vi = "Hắn đã đi.\nHắn không cười."
    cand_hash = sha256(vi.encode("utf-8")).hexdigest()
    captured: list[dict] = []

    class FakeLocal:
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
                                "severity": "critical",
                                "source_ids": ["s1"],
                                "target_ids": ["t1"],
                                "reason_code": "negation_flip",
                            },
                            {
                                "code": "negation_flip",
                                "severity": "critical",
                                "source_ids": ["s2"],
                                "target_ids": ["t2"],
                                "reason_code": "negation_flip",
                            },
                        ],
                    }
                ),
                finish_reason="stop",
                usage={"input_tokens": 50, "output_tokens": 20},
            )

    def spy_review(payload: dict) -> dict:
        captured.append(payload)
        return {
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
        }

    out = audit_candidate(
        raw,
        vi,
        {"chapter_id": 4, "qa_mode": "full", "slot": 4096},
        local=FakeLocal(),
        review=spy_review,
    )
    assert captured
    # Must send actual bilingual text in review payload!
    assert "他没有去" in json.dumps(captured[0], ensure_ascii=False)
    assert "Hắn đã đi" in json.dumps(captured[0], ensure_ascii=False)
    # Only s1/t1 confirmed; s2/t2 must NOT be auto-confirmed by code alone!
    by_src = {tuple(f["source_ids"]): f for f in out["findings"]}
    assert by_src[("s1",)]["confirmed"] is True
    assert by_src[("s2",)]["confirmed"] is False
    assert by_src[("s2",)]["severity"] == "warning"


def test_c6_begin_revision_rejects_pre_existing_manual_edit(tmp_path: Path):
    wf = build_crawl_approved_workspace(tmp_path / "manual-edit-ws", chapter_count=1)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    tf = wf.root / "translations" / cat.chapters[0].translation_filename
    tf.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(tf, "# Chương 1: T\n\nBản gốc.\n")
    orig_hash = sha256_file(tf)
    st = load_yaml_model(wf.state, BookState)
    st.chapters[0].translation = StageRecord(
        status=StageStatus.COMPLETED,
        canonical_path=f"translations/{cat.chapters[0].translation_filename}",
        sha256=orig_hash,
    )
    atomic_write_yaml(wf.state, st)
    # User edits file BEFORE repair begins
    atomic_write_text(tf, "# Chương 1: T\n\nBản người dùng sửa tay.\n")
    with pytest.raises(ValueError, match="external_hash_conflict"):
        begin_revision(
            wf.root, {"group_id": "g1", "base_hashes": {1: orig_hash}}, {1: "Overwrite"}
        )


def test_i7_critical_repair_fails_closed_without_verifier():
    res = repair_candidate(
        {"chapter_id": 1, "text": "Bad", "candidate_hash": sha256(b"Bad").hexdigest()},
        [
            {
                "code": "neg",
                "severity": "critical",
                "source_ids": ["s1"],
                "allowed_lines": [1],
                "confirmed": True,
            }
        ],
        {
            "audit": lambda t, _: set() if t == "Fixed" else {"neg:s1"},
            "agy_patch": lambda _t, _d, _ids: {
                "status": "ok",
                "text": "Fixed",
                "intact": True,
            },
            # Missing independent verifier!
        },
    )
    assert res["status"] == "blocked"


def test_i8_final_qa_blocks_unverified_agy_dep_and_preserves_round_history(
    tmp_path: Path,
):
    wf = build_crawl_approved_workspace(tmp_path / "fqa-i8", chapter_count=2)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    files = {}
    for i, ch in enumerate(cat.chapters):
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(tf, f"# Chương {ch.chapter_id}: T\n\nText {ch.chapter_id}.\n")
        st.chapters[i].translation = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"translations/{ch.translation_filename}",
            sha256=sha256_file(tf),
        )
        files[ch.chapter_id] = tf
    atomic_write_yaml(wf.state, st)
    store = RoutingStore(wf.root / "reports" / "runs" / "run-1")
    scope = "z" * 64
    rep_called = False

    def spy_repair(*_a):
        nonlocal rep_called
        rep_called = True
        return {"status": "ok", "replacements": {}}

    # Missing verify_agy_dependency MUST block group instead of silently skipping
    out = run_final_qa(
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
            "repair_group": spy_repair,
        },
        mode="auto",
    )
    assert out["status"] == "blocked"
    assert rep_called is False


def test_i9_monitor_enforces_numeric_score_even_when_passed_true(tmp_path: Path):
    store = RoutingStore(tmp_path / "run")
    scope = "m" * 64
    between = [
        {
            "chapter_id": i,
            "is_note": False,
            "agy_replaced": False,
            "raw": "林青走进山门。",
            "vi": "Lâm Thanh bước vào sơn môn.",
        }
        for i in range(21, 40)
    ]
    res = monitor(
        {
            "chapter_id": 40,
            "text": "x",
            "candidate_hash": sha256(b"x").hexdigest(),
            "official": True,
        },
        {"official_count": 39, "streak": 1, "first_fail_chapter": 20},
        {
            "store": store,
            "scope_digest": scope,
            "epoch": 0,
            "between_passages": between,
            "prior_passages": [],
            "monitor_audit": lambda _c: {
                "status": "ok",
                "result": {"score": 5.0, "errors": 1},
            },
            "monitor_rescue": lambda c: {"status": "ok", "candidate": c},
            # Reviewer claims passed=True despite score=5.0 and errors=1!
            "confirm": lambda _k, samples: {
                "status": "ok",
                "result": {
                    "passages": [
                        {
                            "chapter_id": s["chapter_id"],
                            "passed": True,
                            "score": 5.0,
                            "errors": 1,
                            "brackets_ok": False,
                        }
                        for s in samples
                    ]
                },
            },
        },
    )
    assert res["should_lock"] is True
    assert res["confirmation_failures"] == 3


def test_i10_qa_revision_evidence_requires_routing_pointer(tmp_path: Path):
    wf = build_crawl_approved_workspace(tmp_path / "ptr-book", chapter_count=1)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    atomic_write_yaml(wf.state, st)
    atomic_write_text(wf.root / "reports" / "qa-repair.yaml", "schema_version: 1\n")
    # Missing reports/routing-pointer.json MUST fail closed!
    with pytest.raises(ValueError, match="routing-pointer.json"):
        qa_revision_evidence(wf.root)


def test_i11_recover_revision_finds_pending_journal_even_if_pointer_terminal(
    tmp_path: Path,
):
    wf = build_crawl_approved_workspace(tmp_path / "ptr-stale", chapter_count=1)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    tf = wf.root / "translations" / cat.chapters[0].translation_filename
    tf.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(tf, "Old")
    st = load_yaml_model(wf.state, BookState)
    st.chapters[0].translation = StageRecord(
        status=StageStatus.COMPLETED,
        canonical_path=f"translations/{cat.chapters[0].translation_filename}",
        sha256=sha256_file(tf),
    )
    atomic_write_yaml(wf.state, st)
    rev = begin_revision(wf.root, {"group_id": "g1"}, {1: "New"})
    try:
        commit_revision(wf.root, rev, failpoint="after_first_text")
    except RuntimeError:
        pass
    # Simulate stale terminal active.json while journal is still pending
    ptr_path = wf.root / "reports" / "qa-revisions" / "active.json"
    ptr = json.loads(ptr_path.read_text(encoding="utf-8"))
    ptr["status"] = "committed"
    ptr_path.write_text(json.dumps(ptr), encoding="utf-8")
    assert recover_revision(wf.root) == "committed"


def test_i12_easy_prompt_continuation_never_puts_chinese_in_tail():
    raw = "林青走进山门。\n" * 60 + "————\n" + "林青点头。\n" * 60
    plan = plan_easy(
        raw,
        4,
        {
            "style": {"name": "tien_hiep"},
            "tail": "Đuôi chương trước.",
            "glossary": {},
            "note": False,
            "observed_slot": 16384,
            "overrides": {
                "hybrid_chunk_threshold_explicit": True,
                "hybrid_chunk_threshold_cjk": 150,
                "hybrid_chunk_target_explicit": True,
                "hybrid_chunk_target_cjk": 300,
            },
        },
        16384,
    )
    assert len(plan) >= 2
    cont_user = plan[1]["messages"][1]["content"]
    if "<tail>" in cont_user:
        tail_block = cont_user.split("<tail>")[1].split("</tail>")[0]
        assert "林青" not in tail_block


def test_i13_freeze_requires_calibration_and_snapshot_auth(tmp_path: Path):
    # freeze without calibration.json must block (3)
    root = tmp_path / "bench-no-cal"
    root.mkdir()
    (root / "dev_metrics.json").write_text(
        json.dumps(
            {
                "complete": True,
                "local": 8.0,
                "hybrid": 8.5,
                "agy": 9.0,
                "cost_ratio": 0.1,
                "throughput_ratio": 1.0,
                "errors": 0,
                "failed_notes": 0,
                "qa_errors": 0,
                "brackets_failed": 0,
                "unknown_usage": 0,
            }
        ),
        encoding="utf-8",
    )
    assert bench_main(["--root", str(root), "freeze"]) == 3

    # Snapshot read must consult authorize_read
    src = tmp_path / "src" / "gou-zai-chu-sheng-mo-men-dang-ren-cai"
    (src / "raw").mkdir(parents=True)
    (src / "translations").mkdir(parents=True)
    (src / "checkpoints" / "glossary-snapshots").mkdir(parents=True)
    (src / "chapters.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": []}), encoding="utf-8"
    )
    (src / "state.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": []}), encoding="utf-8"
    )
    bench_root = PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_revfix-{tmp_path.name}"
    with pytest.raises(PermissionError, match="snapshot"):
        prepare_slice(
            src,
            bench_root,
            {
                "key": "gz_snap_leak",
                "book": "gou-zai-chu-sheng-mo-men-dang-ren-cai",
                "group": "dev",
                "start": 1141,
                "end": 1142,
                "predecessor": 1140,
                "snapshot": 1100,  # sealed snapshot!
            },
            {},
        )


def test_local_window_glossary_mining_subbatches_and_splits_on_overflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from dich_truyen_agent.orchestrator.attempts import AttemptJournal
    from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
    from dich_truyen_agent.orchestrator.hybrid_glossary import GlossaryCandidate
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig, RunSummary
    from dich_truyen_agent.orchestrator.runners.llama_server import (
        LlamaContextOverflowError,
        LocalCompletionResult,
    )
    from dich_truyen_agent.orchestrator.tracer import ActivityTracer

    wf = build_crawl_approved_workspace(tmp_path / "gl-sub", chapter_count=10)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState)
    run_dir = wf.root / "reports" / "runs" / "r1"
    run_dir.mkdir(parents=True, exist_ok=True)
    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_glossary_batch_candidates=100,
        seed_chapters=0,
        start_at="translate",
        stop_after="translate",
    )

    fake_cands = [
        GlossaryCandidate(
            term=f"宗门{i}", frequency=2, matched_suffix=True, snippets=[f"ctx {i}"]
        )
        for i in range(95)
    ]
    monkeypatch.setattr(
        "dich_truyen_agent.orchestrator.hybrid.extract_window_glossary_candidates",
        lambda *_a, **_kw: fake_cands,
    )

    call_sizes: list[int] = []

    class _FakeLlamaRunner:
        def extract_glossary_local(self, *, chapter_id, candidates, max_tokens, **_kw):
            call_sizes.append(len(candidates))
            assert len(candidates) <= 40
            if len(candidates) == 40 and len(call_sizes) == 1:
                raise LlamaContextOverflowError("simulated overflow")
            return (
                {},
                [c["term"] for c in candidates[:1]],
                LocalCompletionResult(content="{}", wall_seconds=0.01),
            )

    class _FakeMgr:
        def start(self):
            return None

        def is_healthy(self):
            return True

        def stop(self):
            pass

    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=wf.root,
        run_dir=run_dir,
        tracer=ActivityTracer(
            run_dir,
            RunSummary(
                run_id="r1",
                start_at="translate",
                stop_after="translate",
                selected_span=("translate", "translate"),
                current_phase="translate",
                requested_formats=["epub"],
            ),
        ),
        journal=AttemptJournal(run_dir / "attempts.json"),
        llama_manager=_FakeMgr(),
        llama_runner=_FakeLlamaRunner(),
    )
    pipe._maybe_mine_local_window(cat, st, 1)
    # 95 -> [40 -> overflow split (20, 20), 40, 15]
    assert call_sizes == [40, 20, 20, 40, 15]
    assert pipe.hs["glossary_windows_mined"]["windows"] == 1
    assert pipe.hs["glossary_windows_mined"]["candidates_sent"] == 95
    assert (run_dir / "glossary-windows.json").is_file()


def test_hybrid_easy_monitor_fires_at_milestone_20_and_records_routing_jsonl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from types import SimpleNamespace

    from dich_truyen_agent.orchestrator.attempts import AttemptJournal
    from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig, RunSummary
    from dich_truyen_agent.orchestrator.runners.llama_server import (
        LocalCompletionResult,
    )
    from dich_truyen_agent.orchestrator.tracer import ActivityTracer

    wf = build_crawl_approved_workspace(tmp_path / "mon-20", chapter_count=20)
    run_dir = wf.root / "reports" / "runs" / "r20"
    run_dir.mkdir(parents=True, exist_ok=True)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState)
    by_id = {c.chapter_id: c for c in st.chapters}
    raw_body = "林青走进山门。他微微点头，笑着说：“今天天气不错。”\n" * 12
    for ch in cat.chapters:
        rf = wf.root / "raw" / ch.raw_filename
        rf.write_text(f"第{ch.chapter_id}章 山门\n{raw_body}", encoding="utf-8")
        by_id[ch.chapter_id].raw.sha256 = sha256_file(rf)
    atomic_write_yaml(wf.state, st)
    from dich_truyen_agent.checkpoints import approve_full_crawl

    approve_full_crawl(wf.root)

    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_glossary_mode="off",
        seed_chapters=0,
        start_at="translate",
        stop_after="translate",
    )

    class _FakeLlama:
        ctx_size = 16384

        def observed_slot_context(self):
            return 16384

        def _ensure_cjk_logit_bias(self):
            return {}

        def _chat_complete(self, messages, **_kw):
            # Pull chapter number from prompt so header matches
            import re

            m = re.search(r"Chương\s+(\d+)", messages[-1]["content"]) or re.search(
                r"第(\d+)章", messages[-1]["content"]
            )
            cid = m.group(1) if m else "1"
            vi_body = (
                "Lâm Thanh bước vào sơn môn. Hắn khẽ gật đầu, cười nói: “Hôm nay thời tiết rất đẹp.”\n"
                * 12
            )
            return LocalCompletionResult(
                content=f"# Chương {cid}: Sơn Môn\n\n{vi_body}",
                wall_seconds=0.01,
                prompt_tokens=100,
                completion_tokens=100,
            )

    class _FakeMgr:
        def start(self):
            return None

        def is_healthy(self):
            return True

        def stop(self):
            pass

    monitor_calls: list[int] = []

    def _fake_monitor_runner(
        role: str, payload: dict, *, model: str, use_g1_credits: bool
    ):
        assert role == "monitor"
        assert use_g1_credits is False
        monitor_calls.append(int(payload["chapter_id"]))
        return SimpleNamespace(
            text='{"role":"monitor","score":8.7,"errors":0,"brackets_ok":true}',
            usage={"input_tokens": 50, "cache_read_tokens": 0, "output_tokens": 10},
            elapsed_seconds=0.05,
        )

    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=wf.root,
        run_dir=run_dir,
        tracer=ActivityTracer(
            run_dir,
            RunSummary(
                run_id="r20",
                start_at="translate",
                stop_after="translate",
                selected_span=("translate", "translate"),
                current_phase="translate",
                requested_formats=["epub"],
            ),
        ),
        journal=AttemptJournal(run_dir / "attempts.json"),
        llama_manager=_FakeMgr(),
        llama_runner=_FakeLlama(),
        easy_monitor_runner=_fake_monitor_runner,
    )
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    assert monitor_calls == [20]
    diff = yaml.safe_load((wf.root / "reports" / "difficulty.yaml").read_text("utf-8"))
    assert diff["last_committed_chapter"] == 20
    rj = (run_dir / "routing.jsonl").read_text(encoding="utf-8")
    assert "easy_monitor_milestone" in rj


def test_cjk_book_title_and_leading_header_excluded_from_glossary_and_adherence(
    tmp_path: Path,
):
    from dich_truyen_agent.glossary import (
        build_chapter_glossary_context,
        clear_glossary_caches,
        prepare_glossary_merge,
    )
    from dich_truyen_agent.models import (
        BookGlossary,
        BookMetadata,
        GlossaryContext,
        GlossaryContextTerm,
        GlossaryTerm,
    )
    from dich_truyen_agent.orchestrator.hybrid_quality import check_glossary_adherence

    clear_glossary_caches()
    wf = build_crawl_approved_workspace(tmp_path / "title-guard", chapter_count=1)
    meta = load_yaml_model(wf.book, BookMetadata).model_copy(
        update={"title": "龙藏", "translated_title": "Long Tàng"}
    )
    atomic_write_yaml(wf.book, meta)
    atomic_write_yaml(wf.root / "glossary.yaml", BookGlossary(terms={}))

    # 1. prepare_glossary_merge drops non-canonical CJK book title proposal
    merged, _ = prepare_glossary_merge(
        wf.root,
        51,
        {
            "龙藏": GlossaryTerm(
                translation="Long Tạng",
                category="location",
                source="chapter_51_proposal",
            ),
            "卫渊": GlossaryTerm(
                translation="Vệ Uyên",
                category="character",
                source="chapter_51_proposal",
            ),
        },
    )
    assert "龙藏" not in merged.terms
    assert "卫渊" in merged.terms

    # 2. build_chapter_glossary_context strips leading `<BookTitle>  第N章` & ignores non-canonical book title
    atomic_write_yaml(
        wf.root / "glossary.yaml",
        BookGlossary(
            terms={
                "龙藏": GlossaryTerm(
                    translation="Long Tạng",
                    category="location",
                    source="chapter_51_proposal",
                    is_canonical=False,
                ),
                "卫渊": GlossaryTerm(
                    translation="Vệ Uyên",
                    category="character",
                    source="chapter_1_proposal",
                    is_canonical=True,
                ),
            }
        ),
    )
    clear_glossary_caches()
    raw = "龙藏  第五十一章 来个猛的\n\n卫渊微微点头。"
    ctx = build_chapter_glossary_context(wf.root, 51, raw)
    assert "龙藏" not in ctx.terms
    assert "卫渊" in ctx.terms

    # 3. check_glossary_adherence ignores site-prepended `<BookTitle>  第N章` header
    adh_ctx = GlossaryContext(
        chapter_id=51,
        terms={
            "龙藏": GlossaryContextTerm(
                translation="Long Tạng", category="location", is_canonical=True
            )
        },
    )
    adh = check_glossary_adherence(
        raw, "# Chương 51: Tới một đòn mạnh\n\nVệ Uyên khẽ gật đầu.", adh_ctx
    )
    assert adh.ok is True
    assert adh.missing_terms == []


def test_east_asian_script_in_glossary_translation_is_dropped(tmp_path: Path):
    import json

    from dich_truyen_agent.glossary import (
        build_chapter_glossary_context,
        clear_glossary_caches,
        prepare_glossary_merge,
    )
    from dich_truyen_agent.models import BookGlossary, GlossaryTerm
    from dich_truyen_agent.orchestrator.runners.llama_server import (
        LlamaServerRunner,
        LocalCompletionResult,
    )

    # 1. extract_glossary_local drops CJK-contaminated translations without rejecting them
    runner = LlamaServerRunner(base_url="http://127.0.0.1:1235")

    def fake_complete(_msgs, **_kw):
        return LocalCompletionResult(
            content=json.dumps(
                {
                    "accepted": {
                        "漓泉散": {"translation": "漓 Tuyền Tán", "category": "item"},
                        "晏铭": {"translation": "晏铭", "category": "character"},
                        "此际殿": {
                            "translation": "Thử Tế Điện",
                            "category": "location",
                        },
                    },
                    "rejected": [],
                },
                ensure_ascii=False,
            ),
            wall_seconds=0.01,
        )

    runner._chat_complete = fake_complete  # type: ignore[method-assign]
    terms, rejected, _res = runner.extract_glossary_local(
        chapter_id=5,
        candidates=[
            {"term": "漓泉散", "frequency": 2, "snippets": []},
            {"term": "晏铭", "frequency": 2, "snippets": []},
            {"term": "此际殿", "frequency": 2, "snippets": []},
        ],
        existing_glossary_text="",
    )
    assert list(terms.keys()) == ["此际殿"]
    assert rejected == []

    # 2. prepare_glossary_merge drops proposals with CJK in translation
    clear_glossary_caches()
    wf = build_crawl_approved_workspace(tmp_path / "cjk-trans-guard", chapter_count=1)
    atomic_write_yaml(wf.root / "glossary.yaml", BookGlossary(terms={}))
    merged, _ = prepare_glossary_merge(
        wf.root,
        5,
        {
            "漓泉散": GlossaryTerm(
                translation="漓 Tuyền Tán",
                category="item",
                source="chapter_5_proposal",
            ),
            "此际殿": GlossaryTerm(
                translation="Thử Tế Điện",
                category="location",
                source="chapter_5_proposal",
            ),
        },
    )
    assert "漓泉散" not in merged.terms
    assert "此际殿" in merged.terms

    # 3. build_chapter_glossary_context skips non-canonical CJK-contaminated entries
    atomic_write_yaml(
        wf.root / "glossary.yaml",
        BookGlossary(
            terms={
                "晏铭": GlossaryTerm(
                    translation="晏铭",
                    category="character",
                    source="chapter_26_proposal",
                    is_canonical=False,
                ),
                "此际殿": GlossaryTerm(
                    translation="Thử Tế Điện",
                    category="location",
                    source="chapter_31_proposal",
                    is_canonical=False,
                ),
            }
        ),
    )
    clear_glossary_caches()
    ctx = build_chapter_glossary_context(wf.root, 26, "晏铭走进此际殿。")
    assert "晏铭" not in ctx.terms
    assert "此际殿" in ctx.terms
