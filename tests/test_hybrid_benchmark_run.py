import json
from dataclasses import replace

import pytest

from dich_truyen_agent.orchestrator import hybrid
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.runners.llama_server import LocalCompletionResult
from tools.hybrid_benchmark import run
from tools.hybrid_benchmark.manifest import default_slices
from test_hybrid_orchestrator import (
    _setup_workspace,
    _make_pipeline,
    _FakeManager,
    _FakeLocalRunner,
)


def test_cost_uses_every_distinct_call_once():
    calls = [
        dict(
            id="a", backend="agy", input_tokens=100, cached_tokens=70, output_tokens=12
        ),
        dict(id="b", backend="agy", input_tokens=8, cached_tokens=0, output_tokens=2),
    ]
    totals = run.summarize_calls(calls + calls[:1])
    assert totals["agy_total"] == 122
    assert totals["agy_cached"] == 70
    assert "text" not in totals
    assert (
        run.summarize_calls(calls + [dict(id="c", backend="agy")])["agy_total"] is None
    )
    with pytest.raises(ValueError):
        run.summarize_calls(calls + [dict(calls[0], input_tokens=1)])


def test_guards_precede_clone(tmp_path):
    spec = default_slices()[3]
    for row, branch in [
        (spec, "A"),
        (replace(spec, group="kl_dev"), "L0"),
        (spec, "B1"),
        (default_slices()[1], "B2"),
        (default_slices()[1], "selected"),
    ]:
        with pytest.raises(ValueError):
            run.run_slice(
                row, branch, tmp_path / "src", tmp_path / "out", frozen_digest=None
            )
    assert not (tmp_path / "out").exists()


def test_observer_does_not_change_legacy_prompt_or_route(tmp_path, monkeypatch):
    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    ws = _setup_workspace(tmp_path / ".tmp-bench", {1: "陈平安" + "走" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    prompts = []

    def translate(**kwargs):
        prompts.append(kwargs)
        return LocalCompletionResult(
            content="# Chương 1: Mở\n\n" + "Trần Bình An 走. " + "Hắn bước đi. " * 40,
            wall_seconds=1.2,
            completion_tokens=200,
        )

    local = _FakeLocalRunner(
        translate_fn=translate,
        repair_fn=lambda **kw: (
            [{"line": 3, "text": "Trần Bình An bước đi. " + "Hắn bước đi. " * 40}],
            LocalCompletionResult(content="{}", wall_seconds=0.3, completion_tokens=30),
        ),
    )
    original = hybrid.HybridTranslationPipeline
    observer = run.StageCollector(ws, "kiem-lai")
    with run.observe(observer):
        pipe, tracer, _ = _make_pipeline(ws, cfg, _FakeManager(), local)
        assert pipe.run_translation_loop()["status"] == "completed"
    assert hybrid.HybridTranslationPipeline is original
    assert len(prompts) == 1
    assert prompts[0]["prev_tail_text"] == ""
    assert prompts[0]["is_continuation"] is False
    assert tracer.summary.hybrid_summary["local_chapters_promoted"]["single_shot"] == 1
    assert "走" in (ws / observer.artifacts[1]["normalized"]).read_text(encoding="utf8")
    assert "走" not in (ws / observer.artifacts[1]["local"]).read_text(encoding="utf8")
    assert "Hắn" not in json.dumps(observer.artifacts, ensure_ascii=False)


@pytest.mark.parametrize("recover", [False, True])
def test_mixed_tail_and_replay_are_isolated(tmp_path, monkeypatch, recover):
    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    raw = "陈平安剑气青云宗长生" + "走" * 3490 + "\n\n陈平安" + "跑" * 3490
    ws = _setup_workspace(tmp_path / ".tmp-bench", {1: raw})
    config = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    observer = run.StageCollector(ws, "kiem-lai")
    tails = []

    def translate(**kw):
        tails.append(kw["prev_tail_text"])
        text = (
            "# Chương 1: Dài\n\n" + "Hắn đi rất nhanh. " * 300
            if not kw["is_continuation"]
            else "Trần Bình An bước đi. " * 400
        )
        return LocalCompletionResult(
            content=text, wall_seconds=2, completion_tokens=500
        )

    with run.observe(observer):
        pipe, tracer, _ = _make_pipeline(
            ws, config, _FakeManager(), _FakeLocalRunner(translate)
        )

        def rescue(**kwargs):
            from test_hybrid_orchestrator import _make_turn_result

            pipe._record_agy_invocation(
                "chunk_escalation",
                _make_turn_result(
                    context_tokens=22,
                    usage={
                        "input_tokens": 6,
                        "cache_read_tokens": 4,
                        "output_tokens": 12,
                    },
                ),
                chapter_id=1,
            )
            return (
                "# Chương 1: Dài\n\n"
                + "Trần Bình An thi triển Kiếm Khí ở Thanh Vân Tông cầu Trường Sinh. "
                * 120,
                None,
            )

        monkeypatch.setattr(pipe, "_escalate_chunk_to_agy", rescue)
        assert pipe.run_translation_loop()["status"] == "completed"
    assert "local" not in observer.artifacts[1]
    assert "Thanh Vân" in tails[1]
    calls = [run._call(inv) for inv in tracer.summary.invocations]
    assert calls[-1]["agy_tail"]
    assert calls[0]["source_span"] == calls[1]["source_span"]
    assert run.summarize_calls(calls)["agy_total"] == 22
    original = (ws / "state.yaml").read_bytes()
    if recover:

        def clean(**kw):
            tails.append(kw["prev_tail_text"])
            text = (
                "Trần Bình An bước đi. " * 400
                if kw["is_continuation"]
                else "# Chương 1: Dài\n\n"
                + "Trần Bình An thi triển Kiếm Khí ở Thanh Vân Tông cầu Trường Sinh. "
                * 120
            )
            return LocalCompletionResult(
                content=text, wall_seconds=2, completion_tokens=500
            )

        monkeypatch.setattr(pipe.llama_runner, "translate_text", clean)
    observer.replay()
    assert tails[2] == tails[0] == ""
    assert (1 in observer.pending) is not recover
    assert ("local" in observer.artifacts[1]) is recover
    assert (ws / "state.yaml").read_bytes() == original
    assert len(tracer.summary.invocations) == len(calls)
    assert len(observer.replay_calls) == 1 + int(recover)


def test_superficial_freeze_never_reaches_clone_and_observer_restores(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    root = tmp_path / ".tmp-bench"
    root.mkdir()
    candidate = {"profile": "selected"}
    digest = run._digest(candidate)
    run._save(root / "candidate.json", candidate)
    run._save(
        root / "freeze.json",
        dict(
            config_digest=digest, manifest_digest=run.manifest_digest(default_slices())
        ),
    )

    def stop(*args):
        pytest.fail("opened unverified holdout")

    monkeypatch.setattr(run.ws, "prepare_slice", stop)
    with pytest.raises(ValueError):
        run.run_slice(
            default_slices()[3], "A", tmp_path / "source", root, frozen_digest=digest
        )
    original = hybrid.HybridTranslationPipeline.__init__
    with pytest.raises(InterruptedError), run.observe(run.StageCollector(root, "book")):
        raise InterruptedError
    assert hybrid.HybridTranslationPipeline.__init__ is original


@pytest.mark.parametrize(
    ("branch", "waits", "expected"),
    [
        ("L0", [{"wait_seconds": 30}], 30),
        ("A", [], 0),
        ("A", None, None),
        ("B1", [], 0),
        ("B1", None, None),
        ("B1", "raise", None),
        ("B1", "pause", None),
        ("B1", "empty", None),
        ("B1", "mining", None),
        ("B1", "local_mining", None),
        ("B1", "partial", None),
        ("B1", "blocked_empty", None),
        ("B1", "blocked_mining", None),
    ],
)
def test_run_slice_uses_real_clone_and_private_final(
    tmp_path, monkeypatch, branch, waits, expected
):
    import yaml
    from types import SimpleNamespace
    from test_clone_book_benchmark import make_slice_source
    from tools.clone_book_benchmark import clone_book_for_benchmark

    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    from tools.hybrid_benchmark import evidence as ev

    monkeypatch.setattr(ev, "_revision", lambda: ev.B1)
    output = tmp_path / ".tmp-bench" / "runs"
    template = make_slice_source(tmp_path)
    source = tmp_path / "kiem-lai"
    clone_book_for_benchmark(
        template, source, "kiem-lai", start_chapter=5, end_chapter=5
    )
    (source / "style.yaml").write_text("name: synthetic\n")
    snapshots = source / "checkpoints" / "glossary-snapshots"
    snapshots.mkdir()
    (snapshots / "chapter-0001.yaml").write_bytes(
        (template / "glossary.yaml").read_bytes()
    )
    manifest = list(default_slices())
    manifest[1] = replace(manifest[1], start=3, end=4, snapshot="chapter-0001.yaml")
    monkeypatch.setattr(run, "default_slices", lambda: tuple(manifest))
    monkeypatch.setattr(run, "manifest_digest", lambda slices: "test-digest")
    env = tmp_path / "runtime.env"
    env.write_text(
        "DICH_TRUYEN_HYBRID_QUALITY_PROFILE=balanced\n"
        + "".join(
            f"DICH_TRUYEN_LLAMA_{key}={env}\n" for key in ("BIN", "MODEL", "MTP_MODEL")
        )
    )

    if branch == "L0":
        from tools.hybrid_benchmark import prepare

        data = dict(
            labels=[],
            evidence={manifest[1].book: prepare._evidence(source, [manifest[1]])},
            sources={manifest[1].book: str(source)},
            manifest_digest="test-digest",
        )
        revision = run._runtime_fields(run._config(output, branch, env), branch)[
            "revision"
        ]
        monkeypatch.setattr(ev, "_revision", lambda: revision)
        monkeypatch.setattr(
            ev,
            "read_manifest",
            lambda root: (tuple(manifest), {manifest[1].book: source}, data),
        )
        monkeypatch.setattr(ev, "verified_legacy_parity", lambda *a: "a" * 64)

    def start(self, config):
        clone = config.workspace_root
        assert clone.is_relative_to(output)
        assert (clone.parent / "manifest.json").is_file()
        assert config.engine == ("hybrid" if branch != "A" else "agy")
        assert config.hybrid_quality_revision == (
            "balanced-v1" if branch == "B1" else "legacy-v2112"
        )
        if branch != "A":
            assert run._load(clone.parent / "manifest.json")["file_hashes"][
                "llama_mtp_model"
            ] == run.sha256_file(env)
        if waits == "raise":
            raise OSError("private translation")
        if waits == "pause":
            return SimpleNamespace(status="paused", error_code="quota_5h_floor")
        blocked = branch == "B1" and (
            waits is None or waits in ("blocked_empty", "blocked_mining")
        )
        state = run.ws._read(clone / "state.yaml")
        catalog = run.ws._read(clone / "chapters.yaml")
        for row, item in zip(
            state["chapters"][2:], catalog["chapters"][2:], strict=True
        ):
            if blocked and row["chapter_id"] == 4:
                break
            rel = "translations/" + item["translation_filename"]
            (clone / rel).write_text("private translation")
            row["translation"].update(
                status="completed",
                canonical_path=rel,
                sha256=run.sha256_file(clone / rel),
            )
        (clone / "state.yaml").write_text(yaml.safe_dump(state))
        directory = clone / "reports" / "runs" / config.run_id
        directory.mkdir(parents=True)
        usage = {"input_tokens": 6, "cache_read_tokens": 4, "output_tokens": 12}
        calls = [
            dict(
                id=str(idx),
                phase=phase,
                chapter_id=3,
                usage=usage,
                failure_reason="private translation",
            )
            for idx, phase in enumerate(("chunk_escalation", "chapter_translation"))
        ]
        if branch == "B1":
            (directory / "hybrid-quality.jsonl").write_text(
                "".join(
                    json.dumps(
                        dict(
                            chapter_id=i,
                            run_id=config.run_id,
                            revision="balanced-v1",
                            attempted=True,
                            step="repair",
                            message="private translation",
                            input_tokens=999,
                        )
                    )
                    + "\n"
                    for i in (1, 3)
                )
            )
            calls[0].update(
                source_span=[1, 2],
                requested_max_tokens=555,
                finish_reason="length",
                slot_context={"effective": 8192},
                truncated=True,
            )
        if not blocked and waits != "partial":
            calls[1]["chapter_id"] = 4
        if waits in ("empty", "blocked_empty"):
            calls = []
        if waits in ("mining", "blocked_mining", "local_mining"):
            calls = [
                dict(id="mine", chapter_id=3, phase="glossary_mining", usage=usage)
            ]
            if waits == "local_mining":
                calls[0].update(phase="chapter_translation", subphase="local_glossary")
        run._save(
            directory / "run_summary.json",
            dict(
                run_id=config.run_id,
                run_policy=ev.RunPolicy.from_config(config).model_dump(mode="json"),
                invocations=calls,
                hybrid_summary={
                    "glossary_windows_mined": {
                        "windows": 1,
                        "terms_accepted": 2,
                        "note": "private translation",
                    }
                },
                **({} if waits is None else {"quota_wait_events": waits}),
            ),
        )
        return SimpleNamespace(
            run_id=config.run_id,
            status="blocked" if blocked else "completed",
            error_code="glossary_alias_collision"
            if blocked and waits is None
            else None,
        )

    monkeypatch.setattr(run.BookOrchestrator, "start", start)
    if waits in ("raise", "empty", "mining", "local_mining", "partial"):
        with pytest.raises(RuntimeError):
            run.run_slice(manifest[1], branch, source, output, env_file=env)
        (receipt,) = output.rglob("failure.json")
        assert "private translation" not in receipt.read_text()
        assert run._load(receipt)["status"] == "error"
        return
    result = run.run_slice(manifest[1], branch, source, output, env_file=env)
    summary = run._load(result)
    assert "private translation" not in result.read_text()
    if waits == "pause":
        assert summary["status"] == "paused"
        assert not summary["trace_available"]
        assert [row["status"] for row in summary["rows"]] == ["paused", "not_run"]
        return
    if waits in ("blocked_empty", "blocked_mining"):
        assert summary["status"] == "blocked" and not summary["trace_available"]
        if waits == "blocked_mining":
            assert summary["totals"]["agy_total"] == 22
        else:
            assert summary["totals"] is None
        return
    assert summary["trace_available"]
    if branch in ("A", "L0"):
        raw = run.ws._read(source / "state.yaml")["chapters"][3]["raw"]
        assert summary["calls"][1]["source_span"] == [
            0,
            len((source / raw["canonical_path"]).read_text(encoding="utf8")),
        ]
    assert summary["totals"]["agy_total"] == 44
    assert summary["wait_seconds"] == expected
    assert [row["chapter_id"] for row in summary["rows"]] == [3, 4]
    if branch == "B1":
        assert summary["mining"] == {"windows": 1, "terms_accepted": 2}
        assert summary["replay_seconds"] == 0
        assert summary["calls"][0]["requested_max_tokens"] == 555
        assert summary["calls"][0]["source_span"] == [1, 2]
        assert "source_span" not in summary["calls"][1]
        assert summary["rows"][0]["quality"]["attempted"] == 1
        assert summary["rows"][0]["qa"] is not None
        if waits is None:
            assert summary["status"] == "blocked"
            assert [r["status"] for r in summary["rows"]] == ["completed", "blocked"]
            assert not summary["rows"][1]["artifacts"]
            return
    for row in summary["rows"]:
        assert (
            result.parent / row["artifacts"]["final"]
        ).read_text() == "private translation"
        assert row["local_status"] == "not_measured"


def test_seed_callback_runs_only_once(tmp_path, monkeypatch):
    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    output = tmp_path / ".tmp-bench"
    spec = default_slices()[0]
    calls = []

    def bootstrap(source, root, native):
        target = root / "frozen"
        target.mkdir()
        native(target)
        snapshot = target / spec.snapshot
        snapshot.touch()
        return snapshot

    monkeypatch.setattr(run.ws, "bootstrap_seed", bootstrap)
    paths = [
        run._snapshot(tmp_path / "source", output, spec, calls.append) for _ in range(2)
    ]
    assert paths[0] == paths[1]
    assert calls == [paths[0].parent]


@pytest.mark.parametrize("route", ["local", "rescue", "replay"])
def test_repeated_repair_crash_never_promotes(tmp_path, monkeypatch, route):
    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    raw = "陈平安" + "走" * 250
    ws = _setup_workspace(tmp_path / ".tmp-bench", {1: raw})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="legacy",
    )
    bad = "# Chương 1: Mở\n\n" + "Trần Bình An 走. " + "Hắn bước đi. " * 40

    def translate(**kwargs):
        return LocalCompletionResult(
            content="x" if route == "rescue" else bad,
            wall_seconds=1,
            completion_tokens=100,
        )

    def crash(**kwargs):
        raise hybrid.LlamaServerCrashError("repair")

    observer = run.StageCollector(ws, "kiem-lai")
    with run.observe(observer):
        pipe, tracer, journal = _make_pipeline(
            ws, cfg, _FakeManager(), _FakeLocalRunner(translate, crash)
        )
        if route == "replay":
            ctx = hybrid.build_chapter_glossary_context(ws, 1, raw)
            inputs = dict(
                chapter=1,
                raw=raw,
                chunks=[raw],
                style=pipe._load_style_data(),
                tail="",
                glossary=hybrid._format_local_glossary_compact(ctx),
                chunked=False,
            )
            observer.pending[1] = (pipe, inputs, [ctx])
            observer.replay()
            assert 1 in observer.replayed and 1 in observer.pending
            assert not tracer.summary.invocations
            calls = observer.replay_calls
        else:
            if route == "rescue":
                monkeypatch.setattr(
                    pipe, "_escalate_chunk_to_agy", lambda **kwargs: (bad, None)
                )
            result = pipe.run_translation_loop()
            assert result["status"] == "paused"
            assert result["error_code"] == "llama_server_repeated_crash"
            assert journal.get_attempts(cfg.run_id, "chapter_1") == 0
            calls = tracer.summary.invocations
        assert [call["status"] for call in calls[-2:]] == ["crashed", "crashed"]
        assert not list((ws / "translations").iterdir())


@pytest.mark.parametrize("clean", [True, False])
def test_balanced_artifact_requires_clean(tmp_path, monkeypatch, clean):
    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    obs = run.StageCollector(tmp_path / ".tmp-bench", "kiem-lai")
    obs("chapter", None, chapter=1, raw="abc", chunks=["abc"])
    obs("balanced_chapter", None, chapter=1, text="private", source_clean=clean)
    assert ("local" in obs.artifacts[1]) is clean
    assert not obs.pending


def test_balanced_pipeline_preserves_native_call_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    raw = "风" * 240 + "。"
    ws = _setup_workspace(tmp_path / ".tmp-bench", {1: raw})
    config = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
        hybrid_quality_profile="balanced",
    )
    obs = run.StageCollector(ws, "kiem-lai")

    def translate(**kw):
        return LocalCompletionResult(
            content="# Chương 1: Gió\n\n" + "Gió thổi qua. " * 40,
            wall_seconds=1,
            completion_tokens=180,
            requested_max_tokens=600,
            finish_reason="stop",
        )

    local = _FakeLocalRunner(translate)
    local.translate_balanced = translate
    with run.observe(obs):
        pipe, tracer, _ = _make_pipeline(ws, config, _FakeManager(), local)
        assert pipe.run_translation_loop()["status"] == "completed"
    (call,) = map(run._call, tracer.summary.invocations)
    local = ws / obs.artifacts[1]["local"]
    proof = run._load(local.with_suffix(".json"))
    assert proof["attempt_id"] == call["attempt_id"]
    assert proof["run_id"] == config.run_id and proof["sha256"] == run.sha256_file(
        local
    )
    assert call["source_span"] == [0, len(raw)]
    assert call["requested_max_tokens"] == 600
    assert call["slot_context"]["effective"] > 0
    assert call["finish_reason"] == "stop"
    assert set(obs.artifacts[1]) == {"local", "normalized"}
    assert proof["normalized_sha256"] == run.sha256_file(
        ws / obs.artifacts[1]["normalized"]
    )
    assert (
        run._decisions(tracer.run_dir, replace(default_slices()[0], start=1, end=1))[1][
            "step.translate"
        ]
        == 1
    )


def test_sample_history_is_shared_across_artifact_roots(tmp_path, monkeypatch):
    from tools.hybrid_benchmark import lifecycle as lc

    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    root = tmp_path / ".tmp-bench" / "one"
    root.mkdir(parents=True)
    data = {"labels": [], "manifest_digest": "d"}
    lc.require_unused(default_slices())
    for name in ("one", "two"):
        dest = root.parent / name
        dest.mkdir(exist_ok=True)
        run._save(dest / "freeze.json", {"config_digest": "a"})
    claim = lc.claim_sample(root, default_slices(), data)
    assert lc.claim_sample(root, default_slices(), data) == claim
    with pytest.raises(ValueError):
        lc.claim_sample(root.parent / "two", default_slices(), data)
    with pytest.raises(ValueError):
        lc.claim_sample(root, default_slices(), dict(data, labels=["changed"]))
    with pytest.raises(ValueError, match="new sample"):
        lc.require_unused(default_slices())


def test_selected_call_observer_passive(tmp_path):
    from types import SimpleNamespace

    observer = run.StageCollector(tmp_path, "sample")
    inv = {
        "backend": "llama_server",
        "usage": dict(cache_read_tokens=0, input_tokens=0, output_tokens=0),
        "phase": "chapter_translation",
    }
    before = json.dumps(inv)
    observer("call", SimpleNamespace(balanced=True), inv=inv)
    assert json.dumps(inv) == before


def test_lifecycle_rejects_relabeled_holdout_before_snapshot(tmp_path, monkeypatch):
    from tools.hybrid_benchmark import evidence as ev, lifecycle as lc

    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    root = tmp_path / ".tmp-bench" / "private"
    source = tmp_path / "source"
    slices = default_slices()
    spec = replace(slices[3], group="kl_dev")
    digest = run.manifest_digest(slices)
    monkeypatch.setattr(
        ev,
        "read_manifest",
        lambda root: (
            slices,
            {spec.book: source},
            {"labels": [], "manifest_digest": digest},
        ),
    )
    monkeypatch.setattr(ev, "verify_sources", lambda *a: None)
    monkeypatch.setattr(run, "_runtime_fields", lambda *a: {"revision": "test"})
    monkeypatch.setattr(ev, "_revision", lambda: "test")

    def forbidden(*a, **kw):
        pytest.fail("unauthorised holdout access")

    monkeypatch.setattr(run, "_snapshot", forbidden)
    monkeypatch.setattr(run.ws, "prepare_slice", forbidden)
    monkeypatch.setattr(run, "BookOrchestrator", forbidden)
    with pytest.raises(ValueError):
        lc.execute(
            root, spec, "selected", source, slices, digest, None, None, forbidden
        )
    assert not root.exists()


@pytest.mark.parametrize(
    "group,replayed", [("kl_dev", False), ("kl_eval", False), ("kl_eval", True)]
)
@pytest.mark.parametrize("branch", ["selected", "L0"])
def test_native_selected_paused_receipts(
    tmp_path, monkeypatch, group, replayed, branch
):
    from datetime import datetime, UTC
    from types import SimpleNamespace
    from uuid import uuid4
    import yaml
    from test_clone_book_benchmark import make_slice_source
    from tools.clone_book_benchmark import clone_book_for_benchmark
    from tools.hybrid_benchmark import evidence as ev, lifecycle as lc, prepare

    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    root = tmp_path / ".tmp-bench" / "test"
    root.mkdir(parents=True)
    template = make_slice_source(tmp_path)
    source = tmp_path / "kiem-lai"
    clone_book_for_benchmark(
        template, source, "kiem-lai", start_chapter=5, end_chapter=5
    )
    (source / "style.yaml").write_text("name: synthetic\n")
    snapshots = source / prepare.SNAPS
    snapshots.mkdir()
    (snapshots / "chapter-0001.yaml").write_bytes(
        (template / "glossary.yaml").read_bytes()
    )
    slices = list(default_slices())
    i = 1 if group == "kl_dev" else 3
    spec = slices[i] = replace(slices[i], start=3, end=4, snapshot="chapter-0001.yaml")
    slices = tuple(slices)
    monkeypatch.setattr(run, "default_slices", lambda: slices)
    monkeypatch.setattr(run, "manifest_digest", lambda slices: "mock")
    data = dict(
        labels=[],
        evidence={spec.book: prepare._evidence(source, [spec])},
        sources={spec.book: str(source)},
        manifest_digest="mock",
    )
    monkeypatch.setattr(
        ev, "read_manifest", lambda root: (slices, {spec.book: source}, data)
    )
    monkeypatch.setattr(
        ev,
        "verify_sources",
        lambda *a: prepare.verify_sources([spec], {spec.book: source}, data),
    )
    env = tmp_path / "synthetic.env"
    env.write_text(
        "DICH_TRUYEN_SEED_CHAPTERS=2\n"
        + "".join(
            f"DICH_TRUYEN_LLAMA_{k}={env}\n" for k in ("BIN", "MODEL", "MTP_MODEL")
        )
    )
    monkeypatch.setattr(run, "configured_runtime", lambda: run._config(root, "L0", env))
    runtime = run._runtime_fields(run._config(root, "selected", env), "selected")
    monkeypatch.setattr(ev, "_revision", lambda: runtime["revision"])
    candidate = ev.candidate_for(runtime)
    frozen = None
    if group != "kl_dev":
        frozen = run._digest(candidate)
        freeze = dict(config_digest=frozen, manifest_digest="mock")
        run._save(root / "freeze.json", freeze)
        run._save(root / "candidate.json", candidate)
        monkeypatch.setattr(ev, "development", lambda *a: (None, freeze))
        monkeypatch.setattr(ev, "_verify_materials", lambda *a: None)
    seen = []

    def invoke():
        return run.run_slice(
            spec, branch, source, root, env_file=env, frozen_digest=frozen
        )

    class Native:
        def __init__(self, hybrid_observer):
            self.observer = hybrid_observer

        def start(self, config):
            assert config.seed_chapters == 2
            assert config.hybrid_quality_revision == (
                "balanced-v1" if branch == "selected" else "legacy-v2112"
            )
            seen.append(config)
            directory = config.workspace_root / "reports" / "runs" / config.run_id
            directory.mkdir(parents=True)
            run._save(
                directory.parent / "manifest.json", dict(current_run_id=config.run_id)
            )
            (directory / "checkpoint.sqlite").touch()
            trace = dict(
                invocations=[],
                quota_wait_events=[],
                run_id=config.run_id,
                run_policy=lc._policy(config),
                start_at="translate",
                stop_after="translate",
                started_at=datetime.now(UTC).isoformat(),
            )
            self.promote(config, trace, 3)
            if replayed:
                self.observer.replayed.add(3)
                if branch == "selected":
                    # Deliberately incomplete proof must remain sealed but ineligible.
                    self.observer.selected_proofs[3] = {"seconds": 0.25}
                    self.observer.replay_calls.append(
                        dict(id=str(uuid4()), chapter_id=3)
                    )
            self.observer("chapter", self, chapter=4)
            if group == "kl_eval":
                self.finish(directory, trace, "running")
                raise InterruptedError
            return self.finish(directory, trace, "paused")

        def resume(self, clone):
            config = seen[0]
            assert config.workspace_root == clone and len(seen) == 1
            seen.append(config)
            directory = clone / "reports" / "runs" / config.run_id
            trace = run._load(directory / "run_summary.json")
            trace["finished_at"] = datetime.now(UTC).isoformat()
            self.promote(config, trace, 4)
            return self.finish(directory, trace, "completed")

        balanced = True

        def promote(self, config, trace, cid):
            self.config = config
            self._attempt_id = str(uuid4())
            self.observer("chapter", self, chapter=cid)
            self.observer(
                "balanced_chapter", self, chapter=cid, text="product", source_clean=True
            )
            clone = config.workspace_root
            state = run.ws._read(clone / "state.yaml")
            rel = (
                "translations/"
                + run.ws._read(clone / "chapters.yaml")["chapters"][cid - 1][
                    "translation_filename"
                ]
            )
            (clone / rel).write_text("product")
            state["chapters"][cid - 1]["translation"].update(
                status="completed",
                canonical_path=rel,
                sha256=run.sha256_file(clone / rel),
            )
            (clone / "state.yaml").write_text(yaml.safe_dump(state))
            trace["invocations"].append(
                dict(
                    id=str(uuid4()),
                    chapter_id=cid,
                    attempt_id=self._attempt_id,
                    phase="chapter_translation",
                    backend="llama_server",
                    status="completed",
                    usage=dict(input_tokens=5, output_tokens=3, cache_read_tokens=2),
                )
            )

        def finish(self, directory, trace, status):
            trace["status"] = status
            (directory / "run_summary.json").write_text(json.dumps(trace))
            return SimpleNamespace(run_id=trace["run_id"], status=status)

    monkeypatch.setattr(run, "BookOrchestrator", Native)
    monkeypatch.setattr(run, "observe", lambda *a, **k: pytest.fail("monkeypatch path"))
    if frozen:
        with pytest.raises(ValueError, match="legacy parity"):
            run.run_slice(spec, "L0", source, root, env_file=env, frozen_digest=frozen)
        assert not list(root.glob("open-*"))
        assert not list(root.glob(f"{spec.key}-*"))
    if branch == "L0":

        def proof(root, manifest, proposed):
            ev._same(candidate, proposed)
            return "d" * 64

        monkeypatch.setattr(ev, "verified_legacy_parity", proof)
    first = invoke()
    if branch == "L0":
        with monkeypatch.context() as patch:
            patch.setattr(ev, "verified_legacy_parity", lambda *args: "f" * 64)
            with pytest.raises(ValueError):
                invoke()
    assert first.name == "pause-0.json"
    if frozen:
        assert run._load(first)["error_code"] == "interrupted"
    checkpoint = (
        seen[0].workspace_root
        / "reports"
        / "runs"
        / seen[0].run_id
        / "checkpoint.sqlite"
    )
    checkpoint.write_text("tampered")
    with pytest.raises(ValueError):
        invoke()
    assert len(seen) == 1
    checkpoint.write_bytes(b"")
    result = invoke()
    summary = run._load(result)
    assert first.parent == result.parent and len(summary["calls"]) == 2
    assert run._load(first)["rows"][0]["local_replayed"] is replayed
    assert summary["rows"][0] == run._load(first)["rows"][0]
    if replayed and branch == "selected":
        assert summary["replay_seconds"] == 0.25
        assert summary["replay_calls"] == run._load(first)["replay_calls"]
    assert summary["totals"]["local_total"] == 16
    assert summary["rows"][-1]["artifacts"]["local"].endswith("attempt-2-local.txt")
    assert invoke() == result and len(seen) == 2

    def verify():
        return ev.validate_receipt(
            root,
            result.relative_to(root).as_posix(),
            {(spec.key, branch): spec},
            data,
            candidate,
        )

    if replayed and branch == "selected":
        with pytest.raises(ValueError, match="unproven selected local stage"):
            verify()
        return
    assert len(verify()[0]) == 2
    result.write_text(json.dumps(dict(summary, opening_digest="wrong")))
    with pytest.raises(ValueError):
        verify()
    if frozen:
        env.write_text(env.read_text() + "#changed")
        with pytest.raises(ValueError):
            invoke()
        assert (root / "invalidated.json").exists()
