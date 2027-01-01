"""Tests for BenchPipeline span hooks, cloud rescue blocking, and D/L capture."""

from pathlib import Path
from uuid import uuid4

from dich_truyen_agent.models import GlossaryContext
from dich_truyen_agent.orchestrator.models import (
    OrchestratorConfig,
    RunPolicy,
    RunSummary,
)
from dich_truyen_agent.orchestrator.runners.llama_server import LocalCompletionResult
from dich_truyen_agent.orchestrator.tracer import ActivityTracer
from tools.hybrid_benchmark.hy30.local import BenchPipeline
from tools.hybrid_benchmark.hy30.runtime import sampler


def test_forbid_cloud_rescue():
    pipe = object.__new__(BenchPipeline)
    pipe.local_only = True
    ok, stop = pipe._translate_full_chapter_via_agy(chapter_id=4)
    assert not ok and stop["error_code"] == "missing_local"
    assert pipe._maybe_mine_window(None, None, 4) is None
    text, _u, esc_stop = pipe._escalate_chunk_to_agy()
    assert text == "" and esc_stop["error_code"] == "missing_local"


def _make_pipe(tmp_path: Path, *, branch: str, local_only: bool, runner, capture):
    ws = tmp_path / "ws"
    (ws / "raw").mkdir(parents=True, exist_ok=True)
    (ws / "translations").mkdir(parents=True, exist_ok=True)
    (ws / "reports").mkdir(parents=True, exist_ok=True)
    cfg = OrchestratorConfig(
        run_id=str(uuid4()),
        workspace_root=ws,
        engine="hybrid",
        requested_engine="hybrid",
        effective_engine="hybrid",
        hybrid_quality_profile="easy",
        hybrid_quality_revision="easy-v2",
        hybrid_glossary_mode="off" if local_only else "local",
        hybrid_max_local_cjk=0,
        seed_chapters=0,
        llama_url="http://127.0.0.1:1235",
        llama_autostart=False,
        start_at="translate",
        stop_after="translate" if local_only else "qa",
    )
    run_dir = ws / "reports" / "runs" / cfg.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    tracer = ActivityTracer(
        run_dir,
        RunSummary(
            run_id=cfg.run_id,
            status="running",
            start_at="translate",
            stop_after=cfg.stop_after,
            selected_span=("translate", cfg.stop_after),
            current_phase="translate",
            requested_formats=cfg.formats,
            global_model=cfg.global_model,
            translation_model=cfg.translation_model,
            run_policy=RunPolicy.from_config(cfg).model_dump(),
        ),
    )
    return BenchPipeline(
        local_only=local_only,
        profile={
            "branch": branch,
            "mode": "H3",
            "slot": 8192,
            "cap": 1000,
            "sampler": sampler(branch),
            "seed": 7,
        },
        capture=capture,
        config=cfg,
        workspace_root=ws,
        run_dir=run_dir,
        tracer=tracer,
        journal=None,
        agy_runner=object(),
        streaming_qa_coordinator=object(),
        easy_monitor_runner=object(),
        llama_runner=runner,
        llama_manager=None,
    )


def test_local_only_nulls_all_cloud_handles(tmp_path):
    pipe = _make_pipe(
        tmp_path, branch="G", local_only=True, runner=object(), capture=None
    )
    assert pipe.agy_runner is None
    assert pipe.streaming_qa_coordinator is None
    assert pipe.easy_monitor_runner is None


def test_t_branch_uses_locked_sampler_for_initial_continuation_and_note_retry(tmp_path):
    calls: list[dict] = []
    events: list[tuple[str, dict]] = []

    class FakeLlamaRunner:
        ctx_size = 8192

        def _ensure_cjk_logit_bias(self):
            return None

        def _chat_complete(self, messages, **kwargs):
            calls.append({"messages": messages, **kwargs})
            return LocalCompletionResult(
                content="# Chương 5: Thông báo\n\nNgày mai cập nhật lúc 8:00.",
                wall_seconds=0.1,
                prompt_tokens=20,
                completion_tokens=15,
                decode_tok_per_s=100.0,
                finish_reason="stop",
                truncated=False,
            )

    pipe = _make_pipe(
        tmp_path,
        branch="T",
        local_only=True,
        runner=FakeLlamaRunner(),
        capture=lambda ev, data: events.append((ev, data)),
    )
    ctx = GlossaryContext(chapter_id=5, terms={})
    # Initial span
    plan = pipe._plan_easy_spans(
        cid=5,
        raw_text="第一句。第二句。",
        prompt_ctx={"glossary": {}, "style": {"name": "general"}, "tail": "TAIL"},
        slot=8192,
    )[0]
    res, stop = pipe._generate_easy_span(
        cid=5,
        active_plan=plan,
        chunk_raw="第一句。第二句。",
        is_cont=False,
        is_note=False,
        style_data={"name": "general"},
        ctx_chunk=ctx,
        prev_tail="TAIL",
    )
    assert stop is None and res is not None
    assert calls[-1]["temperature"] == 0.7
    assert calls[-1]["top_k"] == 0
    assert calls[-1]["min_p"] == 0.0
    assert calls[-1]["repeat_penalty"] == 1.0
    assert calls[-1]["seed"] == 7

    # Continuation span
    cont_plan = pipe._render_easy_continuation(
        chunk_raw="第三句。",
        cid=5,
        prompt_ctx={"glossary": {}, "style": {"name": "general"}, "tail": "CH_TAIL"},
        prev_chunk_vi="PREV_CHUNK_VI",
        slot=8192,
        span_plan=plan,
    )
    assert "PREV_CHUNK_VI" in cont_plan["messages"][0]["content"]
    assert "CH_TAIL" not in cont_plan["messages"][0]["content"]

    # Note retry uses T sampler and separated repair marker
    n_res, n_stop = pipe._retry_easy_note(
        cid=5,
        chunk_raw="请假条\n明天8:00更新。",
        note_guidance="Giữ 8:00.",
        style_data={"name": "general"},
        ctx_chunk=ctx,
    )
    assert n_stop is None and n_res is not None
    assert calls[-1]["temperature"] == 0.7
    assert calls[-1]["repeat_penalty"] == 1.0
    assert "YÊU CẦU SỬA LỖI BẮT BUỘC" in calls[-1]["messages"][0]["content"]


def test_draft_mixed_tail_and_promoted_capture_events(tmp_path):
    events: list[tuple[str, dict]] = []
    pipe = _make_pipe(
        tmp_path,
        branch="T",
        local_only=True,
        runner=object(),
        capture=lambda ev, data: events.append((ev, data)),
    )
    pipe._on_easy_span_draft(
        cid=10, span_idx=0, span=(0, 5), text="span0", prev_span_repaired=False
    )
    pipe._on_easy_span_repaired(
        cid=10,
        span_idx=0,
        span=(0, 5),
        text="span0_fixed",
        kind="json_patch",
        applied=True,
    )
    pipe._on_easy_span_draft(
        cid=10, span_idx=1, span=(5, 10), text="span1", prev_span_repaired=True
    )
    pipe._on_easy_chapter_promoted(
        cid=10, text="final L", prom_hash="h" * 64, is_note=False
    )
    assert events[0][1]["stage"] == "D"
    assert events[0][1]["mixed_tail"] is False
    assert events[1][0] == "repair" and events[1][1]["applied"] is True
    assert events[2][1]["stage"] == "D_mixed_tail"
    assert events[2][1]["mixed_tail"] is True
    assert events[3][0] == "promoted" and events[3][1]["stage"] == "L"


def test_t_note_retry_keeps_glossary_and_half_split_uses_count_prompt(tmp_path):
    from dich_truyen_agent.models import GlossaryContextTerm

    calls: list[dict] = []
    counted: list[int] = []

    class FakeRunner:
        ctx_size = 8192

        def _ensure_cjk_logit_bias(self):
            return None

        def _chat_complete(self, messages, **kwargs):
            calls.append({"messages": messages, **kwargs})
            if len(calls) == 1:
                return LocalCompletionResult(
                    content="cut,",
                    wall_seconds=0.1,
                    prompt_tokens=20,
                    completion_tokens=4096,
                    decode_tok_per_s=100.0,
                    finish_reason="length",
                    truncated=True,
                )
            return LocalCompletionResult(
                content="ok.",
                wall_seconds=0.1,
                prompt_tokens=20,
                completion_tokens=10,
                decode_tok_per_s=100.0,
                finish_reason="stop",
                truncated=False,
            )

    pipe = _make_pipe(
        tmp_path, branch="T", local_only=True, runner=FakeRunner(), capture=None
    )
    pipe.profile["count_prompt"] = lambda m: counted.append(len(m[0]["content"])) or 100

    # I8: note retry retains matching glossary terms.
    ctx = GlossaryContext(
        chapter_id=5,
        terms={
            "请假": GlossaryContextTerm(
                translation="xin nghỉ", category="term", is_canonical=True
            )
        },
    )
    pipe._retry_easy_note(
        cid=5,
        chunk_raw="请假一天。",
        note_guidance="Giữ đủ ý.",
        style_data={"name": "general"},
        ctx_chunk=ctx,
    )
    assert "xin nghỉ" in calls[-1]["messages"][0]["content"]

    # I6: half-split retry routes sub-spans through count_prompt / fit_span_prompt.
    calls.clear()
    counted.clear()
    raw = "第一句完了。第二句完了。第三句完了。第四句完了。"
    plan = pipe._plan_easy_spans(
        cid=6,
        raw_text=raw,
        prompt_ctx={"glossary": {}, "style": {"name": "general"}, "tail": ""},
        slot=8192,
    )[0]
    counted.clear()
    res, stop = pipe._generate_easy_span(
        cid=6,
        active_plan=plan,
        chunk_raw=raw,
        is_cont=False,
        is_note=False,
        style_data={"name": "general"},
        ctx_chunk=GlossaryContext(chapter_id=6, terms={}),
        prev_tail="",
    )
    assert stop is None and res is not None
    assert len(counted) >= 2

    # I7: needs_smaller_span attempts safe split before giving up to agy.
    # Prompt header itself contains 2 Chinese periods; raw has 4, each half has 2.
    pipe.profile["count_prompt"] = lambda m: (
        5000 if m[0]["content"].count("。") >= 5 else 100
    )
    plans = pipe._plan_easy_spans(
        cid=7,
        raw_text=raw,
        prompt_ctx={"glossary": {}, "style": {"name": "general"}, "tail": ""},
        slot=8192,
    )
    assert len(plans) >= 2 and all(p["route"] == "local" for p in plans)
