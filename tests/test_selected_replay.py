"""Synthetic balanced observer and isolated replay, no server."""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock

import pytest
from tools.hybrid_benchmark import run, evidence
from dich_truyen_agent.orchestrator import hybrid
from dich_truyen_agent.orchestrator.runners.llama_server import LocalCompletionResult


@pytest.mark.parametrize("route", ["clean", "recover", "fail", "slot"])
def test_selected_local_stages(tmp_path, monkeypatch, route):
    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    clone = tmp_path / ".tmp-bench" / "slice"
    clone.mkdir(parents=True)
    observer = run.StageCollector(clone, "book")
    cfg = run.OrchestratorConfig(
        workspace_root=clone, engine="hybrid", hybrid_quality_profile="balanced"
    )
    raw = "风" * 200 + "。"
    body = "Gió nhẹ thổi qua đồng. " * 17
    good = "# Chương 1: Mở\n\n" + body
    messages = []
    reads = []
    requests = []
    real_slot = hybrid.HybridTranslationPipeline._slot_context

    def read_slot(pipe):
        reads.append(pipe)
        return real_slot(pipe) if len(reads) <= 2 else 7000

    monkeypatch.setattr(hybrid.HybridTranslationPipeline, "_slot_context", read_slot)

    def translate(**kw):
        requests.append(("translate", kw["slot_ctx"]))
        messages.append(deepcopy(kw["messages"]))
        return LocalCompletionResult(
            content=good + "あ",
            wall_seconds=0.1,
            prompt_tokens=10,
            completion_tokens=8,
            finish_reason="stop",
            requested_max_tokens=kw["max_tokens"],
        )

    def repair(**kw):
        requests.append(("repair", kw["slot_ctx"]))
        ok = route == "clean" or (len(messages) > 1 and route == "recover")
        return ([dict(line=3, text=body)] if ok else []), LocalCompletionResult(
            content="{}", wall_seconds=0.1, prompt_tokens=6, completion_tokens=4
        )

    def runner(**kwargs):
        return SimpleNamespace(
            translate_balanced=translate,
            repair_lines=repair,
            observed_slot_context=lambda: (
                8000 if route == "slot" and messages else 12000
            ),
        )

    monkeypatch.setattr(hybrid, "LlamaServerRunner", runner)
    monkeypatch.setattr(hybrid, "LlamaServerManager", lambda **kw: Mock())
    calls = []
    tracer = SimpleNamespace(
        summary=SimpleNamespace(hybrid_summary=None),
        record_invocation=calls.append,
        record_quality=Mock(),
    )
    pipe = hybrid.HybridTranslationPipeline(
        config=cfg,
        workspace_root=clone,
        run_dir=clone,
        tracer=tracer,
        journal=None,
        observer=observer,
    )
    pipe._attempt_id = str(uuid4())
    pipe._state = state = hybrid.BalancedChapter(
        1,
        raw,
        hybrid.GlossaryContext(chapter_id=1, terms={}),
        {"tone": "neutral"},
        tail="Đã nhận.",
    )

    def rescue(**kwargs):
        pipe._record_agy_invocation(
            "chunk_escalation", SimpleNamespace(data={}), chapter_id=1
        )
        return good.replace("Gió", "Mây"), None

    pipe._escalate_chunk_to_agy = rescue

    def forbidden(*a, **kw):
        pytest.fail("replay tried to leave local-only route")

    for method in (
        "_escalate_chunk_to_agy",
        "_reserve_attempt",
        "_release_attempt",
        "_maybe_mine_window",
        "_translate_full_chapter_via_agy",
    ):
        monkeypatch.setattr(hybrid.HybridTranslationPipeline, method, forbidden)
    observer("chapter", pipe, chapter=1)
    assert not pipe._balanced_ranges(state, [raw]) and state.complete
    observer(
        "balanced_chapter",
        pipe,
        chapter=1,
        text=hybrid.canonical_chapter_text(state.texts[0], 1),
        source_clean=not state.escalated,
    )
    before = deepcopy((calls, pipe.hs, state))
    directory = clone / "reports" / "runs" / cfg.run_id
    directory.mkdir(parents=True)
    run._save(directory / "run_summary.json", dict(invocations=calls))
    (clone / "raw.txt").write_text(raw, encoding="utf8")
    final = clone / "final.txt"
    final.write_text(hybrid.canonical_chapter_text(state.texts[0], 1), encoding="utf8")
    monkeypatch.setattr(
        run.ws,
        "_prefix",
        lambda *a: [
            dict(
                chapter_id=1,
                translation=dict(status="completed"),
                raw=dict(canonical_path="raw.txt"),
            )
        ],
    )
    monkeypatch.setattr(
        run.ws, "_rows", lambda *a: [dict(translation_filename=final.name)]
    )
    monkeypatch.setattr(run.ws, "_record", lambda *a: final)
    monkeypatch.setattr(run, "_qa_counts", lambda *a: {1: {}})
    summary = run._load(
        run._receipt(
            clone,
            cfg,
            dict(manifest_digest="test", input_digest="test"),
            SimpleNamespace(start=1, end=1, key="slice", book="book", group="kl_dev"),
            "selected",
            observer,
            SimpleNamespace(status="completed"),
            1,
        )
    )
    row = summary["rows"][0]
    assert row["local_status"] == {"slot": "not_measured", "fail": "local_failed"}.get(
        route, "complete"
    )
    assert row["local_score"] is None
    assert len(reads) == (1 if route == "clean" else 2)
    assert requests == [("translate", 12000), ("repair", 12000)] * (
        2 if route in {"recover", "fail"} else 1
    )
    assert summary["calls"] == list(map(run._call, calls))
    assert summary["replay_calls"] == observer.replay_calls
    assert (calls, pipe.hs, state) == before
    assert not (clone / "staging").exists()
    if route == "slot":
        assert not observer.replayed and set(observer.artifacts[1]) == {"final"}
        return
    if route != "clean":
        assert observer.replayed == {1} and messages[0] == messages[1]
        assert len(observer.replay_calls) == 2
    if route == "fail":
        assert set(observer.artifacts[1]) == {"final"}
        return
    artifacts = observer.artifacts[1]
    assert "あ" in (clone / artifacts["normalized"]).read_text(encoding="utf8")
    assert "あ" not in (clone / artifacts["local"]).read_text(encoding="utf8")
    trace = dict(
        run_id=cfg.run_id,
        invocations=calls,
        run_policy=run.RunPolicy.from_config(cfg).model_dump(mode="json"),
    )
    args = (
        clone.parent,
        SimpleNamespace(key="slice", book="book"),
        row,
        clone / artifacts["final"],
        trace,
    )
    evidence._artifacts(*args, raw=raw, replay_calls=observer.replay_calls)
    if route == "recover":
        assert (clone / artifacts["final"]).read_bytes() != (
            clone / artifacts["local"]
        ).read_bytes()
        for field, value in [
            ("agy_tail", True),
            ("attempt_id", pipe._attempt_id),
            ("input_tokens", 999),
        ]:
            tampered = deepcopy(observer.replay_calls)
            tampered[0][field] = value
            with pytest.raises(ValueError):
                evidence._artifacts(*args, raw=raw, replay_calls=tampered)
        with pytest.raises(ValueError):
            evidence._artifacts(
                *args, raw=raw + "风", replay_calls=observer.replay_calls
            )
    (clone / artifacts["normalized"]).write_text("tampered")
    with pytest.raises(ValueError):
        evidence._artifacts(*args, raw=raw, replay_calls=observer.replay_calls)
