from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pytest

from dich_truyen_agent.orchestrator.easy_pipeline import (
    recover_easy_boundary,
    run_easy_chapter,
)
from dich_truyen_agent.orchestrator.routing_store import RoutingStore


@pytest.fixture
def easy_case(tmp_path: Path):
    def _run(*, crash: str | None = None, resume: bool = False):
        ws = tmp_path / f"ws-{crash or 'clean'}"
        run_dir = ws / "reports" / "runs" / "run-1"
        run_dir.mkdir(parents=True, exist_ok=True)
        store = RoutingStore(run_dir)
        scope = "s" * 64
        promotions = 0
        audit_count = 0
        promoted_hashes: dict[int, str] = {}

        def promote(cid: int, text: str, delta: dict, overlay_hash: str) -> str:
            nonlocal promotions
            promotions += 1
            h = sha256(text.encode("utf-8")).hexdigest()
            promoted_hashes[cid] = h
            if crash == "after_canonical" and promotions == 1:
                raise RuntimeError("crash:after_canonical")
            if crash == "after_glossary" and promotions == 1:
                raise RuntimeError("crash:after_glossary")
            if crash == "after_state" and promotions == 1:
                raise RuntimeError("crash:after_state")
            if crash == "after_cleanup" and promotions == 1:
                raise RuntimeError("crash:after_cleanup")
            return h

        def monitor_audit(_cand: dict) -> dict:
            nonlocal audit_count
            audit_count += 1
            return {"status": "ok", "result": {"score": 8.5, "errors": 0}}

        ctx = {
            "workspace": ws,
            "run_dir": run_dir,
            "scope_digest": scope,
            "epoch": 0,
            "store": store,
            "official_count": 19,
            "streak": 0,
            "raw": "林青走进山门。",
            "ahead": [],
            "locked": {},
            "style": {"name": "tien_hiep"},
            "tail": "Đuôi chương 19.",
            "predecessor_ok": True,
            "slot": 16384,
            "qa_mode": "selective",
            "local_generate": lambda _plan: "Lâm Thanh bước vào sơn môn.",
            "local": None,
            "review": None,
            "audit": lambda raw, vi, _c: {
                "status": "ok",
                "findings": [],
                "coverage": {"complete": True},
                "public_findings": [],
                "usage": {},
            },
            "monitor_audit": monitor_audit,
            "promote": promote,
            "has_promoted_hash": lambda cid: promoted_hashes.get(cid),
        }
        try:
            res = run_easy_chapter(20, ctx)
        except RuntimeError:
            if not resume:
                raise
            recover_easy_boundary(ws, store, scope=scope)
            ctx_resume = {**ctx, "crash": None}
            res = run_easy_chapter(20, ctx_resume)
        return {
            **res,
            "promotions": promotions,
            "audit_count": audit_count,
        }

    return _run


def test_recover_after_state(easy_case):
    r = easy_case(crash="after_state", resume=True)
    assert r["promotions"] == 1 and r["audit_count"] == 1
    assert r["next_chapter"] == 21


@pytest.mark.parametrize(
    "point", ["after_canonical", "after_glossary", "after_cleanup"]
)
def test_recover_all_crash_points(easy_case, point: str):
    r = easy_case(crash=point, resume=True)
    assert r["promotions"] == 1
    assert r["audit_count"] == 1
    assert r["next_chapter"] == 21


def test_missing_predecessor_agy_replacement_and_content_free_trace(tmp_path: Path):
    ws = tmp_path / "ws-edge"
    run_dir = ws / "reports" / "runs" / "run-1"
    store = RoutingStore(run_dir)
    events: list[dict] = []

    class SpyTracer:
        def record_routing_event(self, ev: dict) -> None:
            events.append(ev)

    base = {
        "workspace": ws,
        "run_dir": run_dir,
        "scope_digest": "s" * 64,
        "epoch": 0,
        "store": store,
        "official_count": 0,
        "streak": 0,
        "raw": "林青走进山门。",
        "ahead": [],
        "locked": {},
        "style": {"name": "tien_hiep"},
        "tail": "",
        "slot": 16384,
        "qa_mode": "selective",
        "tracer": SpyTracer(),
        "audit": lambda _r, _v, _c: {
            "status": "ok",
            "findings": [],
            "coverage": {"complete": True},
            "public_findings": [],
            "usage": {},
        },
        "promote": lambda _cid, txt, _d, _oh: sha256(txt.encode("utf-8")).hexdigest(),
    }

    # Missing predecessor blocks chapter > 1
    missing = run_easy_chapter(2, {**base, "predecessor_ok": False})
    assert missing["status"] == "blocked"
    assert missing["error_code"] == "missing_predecessor"

    # Pre-routed agy replacement (via max_local_cjk) keeps L=None, never confuses H0 with L
    replaced = run_easy_chapter(
        2,
        {
            **base,
            "predecessor_ok": True,
            "overrides": {"hybrid_max_local_cjk": 1},
            "agy_translate": lambda _r, _ctx: "Bản dịch agy đầy đủ.",
        },
    )
    assert replaced["status"] == "ok"
    assert replaced["artifacts"]["L"]["hash"] is None
    assert replaced["artifacts"]["H0"]["hash"] == replaced["promotion_hash"]
    # Trace stores digests, never raw Vietnamese/Chinese prose
    assert events
    assert "Bản dịch" not in str(events)
    assert "林青" not in str(events)
    assert "promotion_hash" in events[0]


def test_easy_pipeline_multi_span_chains_continuation_tail_and_strips_leaked_header(
    tmp_path: Path,
):
    ws = tmp_path / "ws-multi"
    run_dir = ws / "reports" / "runs" / "run-1"
    store = RoutingStore(run_dir)
    raw = (
        ("林青走进山门，心中微动。\n" * 40)
        + "————\n"
        + ("他继续前行，望向远方。\n" * 40)
    )
    seen_spans: list[dict] = []
    promoted_texts: list[str] = []

    def fake_gen(span_plan: dict) -> str:
        seen_spans.append(span_plan)
        if len(seen_spans) == 1:
            return "# Chương 10: Sơn Môn\n\nĐoạn một kết thúc ở ĐUÔI_ĐOẠN_MỘT."
        return (
            "Chương 10 — PHẦN TIẾP NỐI\n# Chương 10: Lặp\n\nĐoạn hai tiếp nối mượt mà."
        )

    res = run_easy_chapter(
        10,
        {
            "workspace": ws,
            "run_dir": run_dir,
            "scope_digest": "s" * 64,
            "epoch": 0,
            "store": store,
            "official_count": 0,
            "streak": 0,
            "raw": raw,
            "ahead": [],
            "locked": {},
            "style": {"name": "tien_hiep", "tone": "archaic"},
            "tail": "ĐUÔI_CHƯƠNG_9.",
            "predecessor_ok": True,
            "slot": 16384,
            "qa_mode": "selective",
            "overrides": {
                "hybrid_chunk_threshold_explicit": True,
                "hybrid_chunk_threshold_cjk": 200,
                "hybrid_chunk_target_explicit": True,
                "hybrid_chunk_target_cjk": 400,
            },
            "local_generate": fake_gen,
            "audit": lambda _r, _v, _c: {
                "status": "ok",
                "findings": [],
                "coverage": {"complete": True},
                "public_findings": [],
                "usage": {},
            },
            "promote": lambda _cid, txt, _d, _oh: (
                promoted_texts.append(txt) or sha256(txt.encode("utf-8")).hexdigest()
            ),
        },
    )
    assert res["status"] == "ok"
    assert len(seen_spans) >= 2
    # Chunk 1 must receive Chunk 0's translated tail, NOT Chapter 9's tail!
    chunk1_user = seen_spans[1]["messages"][1]["content"]
    assert "ĐUÔI_ĐOẠN_MỘT." in chunk1_user
    assert "ĐUÔI_CHƯƠNG_9." not in chunk1_user
    # Promoted chapter must strip leaked PHẦN TIẾP NỐI / duplicate header!
    assert promoted_texts
    assert "PHẦN TIẾP NỐI" not in promoted_texts[0]
    assert promoted_texts[0].count("# Chương 10") == 1


def test_hybrid_translation_pipeline_executes_easy_profile_end_to_end(tmp_path: Path):
    from types import SimpleNamespace
    from uuid import uuid4

    from dich_truyen_agent.models import BookState, ChapterCatalog
    from dich_truyen_agent.orchestrator.attempts import AttemptJournal
    from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig, RunSummary
    from dich_truyen_agent.orchestrator.tracer import ActivityTracer
    from dich_truyen_agent.checkpoints import approve_full_crawl
    from dich_truyen_agent.models import CrawlReport
    from dich_truyen_agent.storage import (
        atomic_write_yaml,
        load_yaml_model,
        sha256_file,
    )
    from orchestrator_support import build_crawl_approved_workspace

    wf = build_crawl_approved_workspace(tmp_path / "easy-pipe-book", chapter_count=1)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    raw_file = wf.root / "raw" / cat.chapters[0].raw_filename
    raw_file.write_text(
        "第一章 山门\n第一章 山门\n"
        + ("林青走进山门，【获得灵石100块】，心中微动。\n" * 6),
        encoding="utf-8",
    )
    st_init = load_yaml_model(wf.state, BookState)
    st_init.chapters[0].raw.sha256 = sha256_file(raw_file)
    atomic_write_yaml(wf.state, st_init)
    approve_full_crawl(wf.root, load_yaml_model(wf.report, CrawlReport))
    run_id = str(uuid4())
    run_dir = wf.root / "reports" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        engine="hybrid",
        requested_engine="hybrid",
        effective_engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v1",
        hybrid_glossary_mode="local",
        seed_chapters=0,
        start_at="translate",
        stop_after="translate",
        run_id=run_id,
    )
    chat_calls: list[list[dict]] = []
    repair_calls: list[tuple[int, list[dict]]] = []

    class FakeMgr:
        owned_process = False

        def is_healthy(self):
            return True

        def start(self):
            pass

        def stop(self):
            pass

    class FakeRunner:
        ctx_size = 16384

        def observed_slot_context(self):
            return 16384

        def _ensure_cjk_logit_bias(self):
            return None

        def _chat_complete(self, messages, **_kwargs):
            chat_calls.append(messages)
            body = "\n".join(
                "Lâm Thanh bước vào sơn môn, 【Nhận được linh thạch 100】, trong lòng khẽ động."
                for _ in range(6)
            )
            return SimpleNamespace(
                content=f"# Chương 1: Sơn Môn\n\n{body}",
                wall_seconds=0.2,
                prompt_tokens=100,
                completion_tokens=40,
                decode_tok_per_s=95.0,
                cached_tokens=0,
                finish_reason="stop",
                truncated=False,
                requested_max_tokens=1024,
            )

        def extract_glossary_local(self, **_kwargs):
            return {}, [], SimpleNamespace(content="{}", wall_seconds=0.05)

        def repair_lines(self, *, chapter_id: int, bad_lines, **_kwargs):
            repair_calls.append((chapter_id, list(bad_lines)))
            if chapter_id == 2 and any(b.get("line") == 1 for b in bad_lines):
                return (
                    [{"line": 1, "text": "# Chương 2: Trò Chuyện Tình Hình Gần Đây"}],
                    SimpleNamespace(
                        content="{}",
                        wall_seconds=0.05,
                        prompt_tokens=20,
                        completion_tokens=10,
                        decode_tok_per_s=90.0,
                        cached_tokens=0,
                        finish_reason="stop",
                        truncated=False,
                        requested_max_tokens=128,
                    ),
                )
            return [], SimpleNamespace(content="{}", wall_seconds=0.05)

    summary = RunSummary(
        run_id=run_id,
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
    )
    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=wf.root,
        run_dir=run_dir,
        tracer=ActivityTracer(run_dir, summary),
        journal=AttemptJournal(run_dir / "attempts.json"),
        llama_manager=FakeMgr(),
        llama_runner=FakeRunner(),
    )
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    # Executed easy_prompt via _chat_complete (NOT legacy translate_text!)
    assert len(chat_calls) == 1
    assert (
        "### Glossary Context" in chat_calls[0][0]["content"]
        or "【…】" in chat_calls[0][0]["content"]
    )
    # Duplicate raw header collapsed in prompt
    assert chat_calls[0][1]["content"].count("第一章 山门") == 1
    # Promoted translation normalized 【…】 -> […] and marked easy_revision_managed
    tr_file = wf.root / "translations" / cat.chapters[0].translation_filename
    txt = tr_file.read_text(encoding="utf-8")
    assert "[Nhận được linh thạch 100]" in txt and "【" not in txt
    bstate = load_yaml_model(wf.state, BookState)
    assert bstate.easy_revision_managed is True
    import json as _json

    prov = _json.loads(
        (wf.root / "reports" / "easy-provenance.json").read_text(encoding="utf-8")
    )
    assert "1" in prov and prov["1"]["revision"] == "easy-v1"
    assert prov["1"]["is_note"] is False


def test_hybrid_easy_pipeline_isolates_author_note_and_following_prose(tmp_path: Path):
    import json as _json
    from types import SimpleNamespace
    from uuid import uuid4

    from dich_truyen_agent.checkpoints import approve_full_crawl
    from dich_truyen_agent.models import BookState, ChapterCatalog, CrawlReport
    from dich_truyen_agent.orchestrator.attempts import AttemptJournal
    from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig, RunSummary
    from dich_truyen_agent.orchestrator.tracer import ActivityTracer
    from dich_truyen_agent.storage import (
        atomic_write_yaml,
        load_yaml_model,
        sha256_file,
    )
    from orchestrator_support import build_crawl_approved_workspace

    wf = build_crawl_approved_workspace(tmp_path / "easy-note-book", chapter_count=3)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    raws = [
        "第一章 山门\n" + ("林青走进山门，心中微动，望向远处云海。\n" * 6),
        "聊聊近况\n各位书友晚上好！今天更新推迟到晚上十点，顺便求一下月票和推荐票，感谢各位支持本书！",
        "第三章 试炼\n" + ("次日清晨，林青前往演武场参加宗门试炼。\n" * 6),
    ]
    st_init = load_yaml_model(wf.state, BookState)
    for idx, content in enumerate(raws):
        rf = wf.root / "raw" / cat.chapters[idx].raw_filename
        rf.write_text(content, encoding="utf-8")
        st_init.chapters[idx].raw.sha256 = sha256_file(rf)
    atomic_write_yaml(wf.state, st_init)
    approve_full_crawl(wf.root, load_yaml_model(wf.report, CrawlReport))

    run_id = str(uuid4())
    run_dir = wf.root / "reports" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        engine="hybrid",
        requested_engine="hybrid",
        effective_engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v1",
        hybrid_glossary_mode="local",
        seed_chapters=0,
        start_at="translate",
        stop_after="translate",
        run_id=run_id,
    )
    chat_calls: list[list[dict]] = []
    repair_calls: list[tuple[int, list[dict]]] = []

    class FakeMgr:
        owned_process = False

        def is_healthy(self):
            return True

        def start(self):
            pass

        def stop(self):
            pass

    class FakeRunner:
        ctx_size = 16384

        def observed_slot_context(self):
            return 16384

        def _ensure_cjk_logit_bias(self):
            return None

        def _chat_complete(self, messages, **_kwargs):
            chat_calls.append(messages)
            idx = len(chat_calls)
            if idx == 1:
                body = "\n".join(
                    "Lâm Thanh bước vào sơn môn, trong lòng khẽ động, nhìn ra biển mây."
                    for _ in range(6)
                )
                txt = f"# Chương 1: Sơn Môn\n\n{body}"
            elif idx == 2:
                txt = (
                    "# Chương 2\n\n"
                    "Chào buổi tối các đạo hữu! Hôm nay cập nhật lùi sang mười giờ tối, "
                    "nhân tiện xin nguyệt phiếu và phiếu đề cử, cảm ơn mọi người ủng hộ bộ sách này!"
                )
            else:
                body = "\n".join(
                    "Sáng sớm hôm sau, Lâm Thanh đến diễn võ trường tham gia thí luyện tông môn."
                    for _ in range(6)
                )
                txt = f"# Chương 3: Thí Luyện\n\n{body}"
            return SimpleNamespace(
                content=txt,
                wall_seconds=0.1,
                prompt_tokens=100,
                completion_tokens=40,
                decode_tok_per_s=95.0,
                cached_tokens=0,
                finish_reason="stop",
                truncated=False,
                requested_max_tokens=1024,
            )

        def extract_glossary_local(self, **_kwargs):
            return {}, [], SimpleNamespace(content="{}", wall_seconds=0.05)

        def repair_lines(self, *, chapter_id: int, bad_lines, **_kwargs):
            repair_calls.append((chapter_id, list(bad_lines)))
            if chapter_id == 2 and any(b.get("line") == 1 for b in bad_lines):
                return (
                    [{"line": 1, "text": "# Chương 2: Trò Chuyện Tình Hình Gần Đây"}],
                    SimpleNamespace(
                        content="{}",
                        wall_seconds=0.05,
                        prompt_tokens=20,
                        completion_tokens=10,
                        decode_tok_per_s=90.0,
                        cached_tokens=0,
                        finish_reason="stop",
                        truncated=False,
                        requested_max_tokens=128,
                    ),
                )
            return [], SimpleNamespace(content="{}", wall_seconds=0.05)

    summary = RunSummary(
        run_id=run_id,
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
    )
    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=wf.root,
        run_dir=run_dir,
        tracer=ActivityTracer(run_dir, summary),
        journal=AttemptJournal(run_dir / "attempts.json"),
        llama_manager=FakeMgr(),
        llama_runner=FakeRunner(),
    )
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    assert len(chat_calls) == 3
    # Ch 2 (author note): uses _NOTICE_RULES, omits <tail> from ch 1
    assert "THÔNG BÁO / LỜI TÁC GIẢ" in chat_calls[1][0]["content"]
    assert "<tail>" not in chat_calls[1][1]["content"]
    # Ch 3 (prose after author note): omits <tail> from ch 2 author note
    assert "<tail>" not in chat_calls[2][1]["content"]
    # easy-provenance.json marks is_note accurately
    prov = _json.loads(
        (wf.root / "reports" / "easy-provenance.json").read_text(encoding="utf-8")
    )
    assert prov["1"]["is_note"] is False
    assert prov["2"]["is_note"] is True
    assert prov["3"]["is_note"] is False
    # Missing subtitle on bare '# Chương 2' triggered line-1 repair and restored full notice title
    assert any(
        cid == 2 and any(b.get("line") == 1 for b in bl) for cid, bl in repair_calls
    )
    ch2_txt = (
        wf.root / "translations" / cat.chapters[1].translation_filename
    ).read_text(encoding="utf-8")
    assert ch2_txt.splitlines()[0] == "# Chương 2: Trò Chuyện Tình Hình Gần Đây"
