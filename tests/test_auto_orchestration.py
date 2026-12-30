from __future__ import annotations

from pathlib import Path

import pytest

from dich_truyen_agent.orchestrator.book_router import resolve_translation_route
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.routing_store import RoutingStore
from dich_truyen_agent.orchestrator.state import create_initial_state
from orchestrator_support import build_crawl_approved_workspace


@pytest.fixture
def graph_case(tmp_path: Path):
    def _run(*, stop: str = "confirmation_pending", override: str | None = None):
        wf = build_crawl_approved_workspace(tmp_path / "auto-book", chapter_count=5)
        cfg = OrchestratorConfig(
            workspace_root=wf.root,
            start_at="translate",
            stop_after="translate",
            engine="auto",
        )
        run_dir = wf.root / "reports" / "runs" / cfg.run_id
        store = RoutingStore(run_dir)
        state = create_initial_state(cfg, run_dir)
        scope = "s" * 64
        confirmed_calls = 0
        promoted_at_boundary = 0

        if stop == "confirmation_pending":
            store.update_scope_state(
                scope,
                {
                    "effective_engine": "hybrid",
                    "streak": 1,
                    "audit_count": 39,
                    "confirmation_pending": {
                        "boundary_chapter": 40,
                        "first_fail_chapter": 20,
                        "epoch": 0,
                        "rescued": True,
                        "samples": [
                            {
                                "chapter_id": 24,
                                "source_offset": [0, 1],
                                "target_offset": [0, 1],
                                "source_hash": "a",
                                "target_hash": "b",
                            },
                            {
                                "chapter_id": 30,
                                "source_offset": [0, 1],
                                "target_offset": [0, 1],
                                "source_hash": "c",
                                "target_hash": "d",
                            },
                            {
                                "chapter_id": 36,
                                "source_offset": [0, 1],
                                "target_offset": [0, 1],
                                "source_hash": "e",
                                "target_hash": "f",
                            },
                        ],
                        "verdict": None,
                    },
                },
            )

        def finish_boundary(_pending: dict) -> dict:
            nonlocal confirmed_calls, promoted_at_boundary
            confirmed_calls += 1
            promoted_at_boundary += 1
            return {"status": "ok", "should_lock": False, "new_streak": 0}

        ctx = {
            "store": store,
            "scope_digest": scope,
            "resume_override": override,
            "finish_confirmation_boundary": finish_boundary,
            "load_calibration": lambda: {"status": "missing"},
        }
        out = resolve_translation_route(state, cfg, ctx)
        return {
            **out,
            "confirmed_calls": confirmed_calls,
            "promoted_at_boundary": promoted_at_boundary,
            "next_engine": out.get("effective_engine"),
        }

    return _run


def test_resume_after_confirmation(graph_case):
    r = graph_case(stop="confirmation_pending", override="agy")
    assert r["confirmed_calls"] == 1 and r["promoted_at_boundary"] == 1
    assert r["next_engine"] == "agy"


def test_missing_calibration_hard_no_llama_probe_quota_and_epoch_override(
    tmp_path: Path,
):
    wf = build_crawl_approved_workspace(tmp_path / "auto-full", chapter_count=10)
    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        start_at="translate",
        stop_after="translate",
        engine="auto",
        seed_chapters=0,
    )
    run_dir = wf.root / "reports" / "runs" / cfg.run_id
    store = RoutingStore(run_dir)
    state = create_initial_state(cfg, run_dir)
    scope = "a" * 64

    # 1. Missing calibration blocks auto cleanly
    miss = resolve_translation_route(
        state,
        cfg,
        {"store": store, "scope_digest": scope, "load_calibration": lambda: None},
    )
    assert miss["status"] == "blocked"
    assert miss["error_code"] == "missing_calibration"
    assert miss["start_llama"] is False

    # 2. Hard book routes to agy and NEVER starts llama
    hard = resolve_translation_route(
        state,
        cfg,
        {
            "store": store,
            "scope_digest": scope,
            "load_calibration": lambda: {"digest": "d"},
            "difficulty_summary": {"label": "hard"},
        },
    )
    assert hard["status"] == "ok"
    assert hard["effective_engine"] == "agy"
    assert hard["start_llama"] is False

    # 3. Uncertain book with quota wait at probe pauses without deciding route
    scope2 = "b" * 64
    probe_q = resolve_translation_route(
        state,
        cfg,
        {
            "store": store,
            "scope_digest": scope2,
            "load_calibration": lambda: {"digest": "d"},
            "difficulty_summary": {"label": "uncertain"},
            "source_review": {"status": "ok", "label": "easy", "confidence": "medium"},
            "run_probe": lambda _ids: [{"chapter_id": 1, "status": "quota_wait_5h"}],
            "next_chapter_id": 1,
            "last_chapter_id": 10,
        },
    )
    assert probe_q["status"] == "quota_wait_5h"
    assert probe_q["effective_engine"] is None

    # 4. Locked agy survives plain/auto resume; explicit hybrid exits in new epoch
    scope3 = "c" * 64
    store.update_scope_state(
        scope3,
        {
            "locked_engine": "agy",
            "effective_engine": "agy",
            "epoch": 0,
            "streak": 2,
            "audit_count": 40,
            "hybrid_quality_profile": "easy",
        },
    )
    locked_res = resolve_translation_route(
        state, cfg, {"store": store, "scope_digest": scope3}
    )
    assert locked_res["effective_engine"] == "agy"
    assert locked_res["routing_epoch"] == 0

    exited = resolve_translation_route(
        state,
        cfg,
        {"store": store, "scope_digest": scope3, "resume_override": "hybrid"},
    )
    assert exited["effective_engine"] == "hybrid"
    assert exited["hybrid_quality_profile"] == "easy"
    assert exited["routing_epoch"] == 1
    assert exited["streak"] == 0 and exited["audit_count"] == 0

    # Repeating the active override does NOT bump epoch or reset counters
    store.update_scope_state(scope3, {"streak": 1, "audit_count": 20})
    repeated = resolve_translation_route(
        state,
        cfg,
        {"store": store, "scope_digest": scope3, "resume_override": "hybrid"},
    )
    assert repeated["routing_epoch"] == 1
    assert repeated["streak"] == 1 and repeated["audit_count"] == 20


def test_graph_translate_node_auto_classifies_workspace_and_projects_difficulty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from dich_truyen_agent.models import BookState, ChapterCatalog
    from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from dich_truyen_agent.storage import (
        atomic_write_yaml,
        load_yaml_model,
        sha256_file,
    )

    cal_rel = "templates/calibration/v2120-gemma4-26b-qat.json"
    cal_dig = "e108299c46236ff848ced61e8dcc1674bf7f962105fce6fa96be97274feecf0d"

    def _seed_prose(ws_path: Path, bodies: list[str]) -> None:
        from dich_truyen_agent.checkpoints import approve_full_crawl
        from dich_truyen_agent.models import BookMetadata

        meta = load_yaml_model(ws_path / "book.yaml", BookMetadata).model_copy(
            update={"translated_title": "Truyện Thử Nghiệm"}
        )
        atomic_write_yaml(ws_path / "book.yaml", meta)
        cat = load_yaml_model(ws_path / "chapters.yaml", ChapterCatalog)
        st = load_yaml_model(ws_path / "state.yaml", BookState)
        by_id = {c.chapter_id: c for c in st.chapters}
        for idx, ch in enumerate(cat.chapters):
            rf = ws_path / "raw" / ch.raw_filename
            rf.write_text(f"第{ch.chapter_id}章\n{bodies[idx]}\n", encoding="utf-8")
            by_id[ch.chapter_id].raw.sha256 = sha256_file(rf)
        atomic_write_yaml(ws_path / "state.yaml", st)
        approve_full_crawl(ws_path)

    # 1. Hard classical book -> routes directly to agy without starting llama-server
    hard_ws = build_crawl_approved_workspace(tmp_path / "hard-auto", chapter_count=20)
    hard_surnames = "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许"
    hard_places = "青云紫霄太华天枢玉衡璇玑瑶光灵台"
    hard_bodies = []
    for idx in range(20):
        s1 = hard_surnames[idx % len(hard_surnames)]
        s2 = hard_surnames[(idx + 7) % len(hard_surnames)]
        pl = hard_places[idx % len(hard_places)]
        para = (
            f"然则夫君子之学，是以吾辈未尝轻言之乎者也，况且盖闻{s1}平安携{s2}玄机于{pl}宗问剑，"
            f"长老道友诸位皆叹其蔚为大观、不可胜数，殊不知诚然纵使纵横天下亦须知天道酬勤，"
            f"若非老夫贫道在下阁下本座诸位列位共商大计，安能焉能孰能一言以蔽之、水落石出。\n"
        )
        hard_bodies.append(para * (28 if idx % 2 == 0 else 72))
    _seed_prose(hard_ws.root, hard_bodies)

    hard_cfg = OrchestratorConfig(
        workspace_root=hard_ws.root,
        start_at="translate",
        stop_after="translate",
        engine="auto",
        requested_engine="auto",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v1",
        difficulty_calibration_path=cal_rel,
        difficulty_calibration_digest=cal_dig,
        seed_chapters=0,
    )
    hybrid_invoked: list[dict] = []

    def _fake_hybrid_loop(self):
        hybrid_invoked.append(
            {
                "workspace": self.workspace_root.name,
                "profile": self.config.hybrid_quality_profile,
                "revision": self.config.hybrid_quality_revision,
            }
        )
        return {"status": "completed", "phase": "translate"}

    monkeypatch.setattr(
        HybridTranslationPipeline, "run_translation_loop", _fake_hybrid_loop
    )

    import yaml

    hard_runner = MockRunner()
    hard_out = BookOrchestrator(runner=hard_runner).start(hard_cfg)
    assert hard_out.error_code != "missing_difficulty_summary"
    assert (hard_ws.root / "reports" / "difficulty.yaml").is_file()
    assert (hard_ws.root / "reports" / "routing-pointer.json").is_file()
    assert (
        hard_ws.root / "reports" / "runs" / hard_out.run_id / "routing.jsonl"
    ).is_file()
    hard_diff = yaml.safe_load(
        (hard_ws.root / "reports" / "difficulty.yaml").read_text(encoding="utf-8")
    )
    assert hard_diff["effective_engine"] == "agy"
    assert hard_diff["summary"]["label"] == "hard"
    assert hybrid_invoked == []
    assert any(c.phase == "chapter_translation" for c in hard_runner.calls)

    # 2. Easy modern book -> routes directly to hybrid (easy-v1)
    easy_ws = build_crawl_approved_workspace(tmp_path / "easy-auto", chapter_count=20)
    easy_sent = (
        "他推开门走进房间。他坐在椅子上喝水。他打开电脑看新闻。他拿起杯子放回桌上。\n"
        "我看着窗外的蓝天。我们一起吃早饭。大家都很高兴。你今天感觉怎么样。\n"
    )
    easy_bodies = [f"{easy_sent * 28}我记下第{idx + 1}天。\n" for idx in range(20)]
    _seed_prose(easy_ws.root, easy_bodies)

    easy_cfg = OrchestratorConfig(
        workspace_root=easy_ws.root,
        start_at="translate",
        stop_after="translate",
        engine="auto",
        requested_engine="auto",
        difficulty_calibration_path=cal_rel,
        difficulty_calibration_digest=cal_dig,
        seed_chapters=0,
    )
    easy_out = BookOrchestrator(runner=MockRunner()).start(easy_cfg)
    assert easy_out.error_code != "missing_difficulty_summary"
    assert easy_out.status == "completed", (easy_out.error_code, easy_out.error_message)
    assert (easy_ws.root / "reports" / "difficulty.yaml").is_file()
    assert (easy_ws.root / "reports" / "routing-pointer.json").is_file()
    assert (
        easy_ws.root / "reports" / "runs" / easy_out.run_id / "routing.jsonl"
    ).is_file()
    easy_diff = yaml.safe_load(
        (easy_ws.root / "reports" / "difficulty.yaml").read_text(encoding="utf-8")
    )
    assert easy_diff["effective_engine"] == "hybrid"
    assert easy_diff["summary"]["label"] == "easy"
    assert len(hybrid_invoked) == 1
    assert hybrid_invoked[0]["workspace"] == easy_ws.root.name
    assert hybrid_invoked[0]["profile"] == "easy"
    assert hybrid_invoked[0]["revision"] == "easy-v2"


def test_build_auto_routing_context_source_review_uses_agy_session_contract(
    tmp_path: Path,
):
    import json
    from types import SimpleNamespace

    from dich_truyen_agent.orchestrator.book_router import build_auto_routing_context

    wf = build_crawl_approved_workspace(tmp_path / "auto-rev", chapter_count=5)
    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        start_at="translate",
        stop_after="translate",
        engine="auto",
        requested_engine="auto",
        escalation_model="gemini-4-neon-medium",
    )
    run_dir = wf.root / "reports" / "runs" / cfg.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    store = RoutingStore(run_dir)
    state = create_initial_state(cfg, run_dir)

    recorded: dict[str, object] = {"closed": False}

    class _FakeSession:
        def send_turn(self, prompt: str, *, timeout_seconds: float | None = None):
            recorded["prompt"] = prompt
            recorded["send_timeout"] = timeout_seconds
            return SimpleNamespace(
                exit_code=0,
                failure_detail=None,
                data={
                    "response": json.dumps(
                        {
                            "role": "source",
                            "label": "easy",
                            "confidence": "medium",
                            "insufficient_data": False,
                            "sample_ids": ["src-1", "src-3", "src-5"],
                        }
                    ),
                    "usage": {"input_tokens": 120, "output_tokens": 40},
                },
            )

        def close(self) -> None:
            recorded["closed"] = True

    class _FakeRunner:
        def open_translation_session(self, **kwargs):
            recorded["open_kwargs"] = kwargs
            return _FakeSession()

    ctx = build_auto_routing_context(
        wf.root,
        state,
        cfg,
        store=store,
        scope_digest="d" * 64,
        runner=_FakeRunner(),
    )
    res = ctx["run_source_review"](
        {"label": "uncertain", "score": 45.0, "prose_count": 5}
    )
    assert res["status"] == "ok"
    assert res["result"]["label"] == "easy"
    assert res["usage"] == {"input_tokens": 120, "output_tokens": 40}
    assert recorded["closed"] is True
    assert recorded["send_timeout"] == 600

    open_kwargs = recorded["open_kwargs"]
    assert isinstance(open_kwargs, dict)
    assert open_kwargs["workspace"] == wf.root
    assert open_kwargs["model"] == "gemini-4-neon-medium"
    assert open_kwargs["run_id"] == cfg.run_id
    assert open_kwargs["timeout_seconds"] == 600
    assert open_kwargs["log_dir"] == run_dir / "harness"
    settings = json.loads(open_kwargs["settings_json"])
    assert settings["useG1Credits"] is False
    assert "write_file(*)" in settings["permissions"]["deny"]
