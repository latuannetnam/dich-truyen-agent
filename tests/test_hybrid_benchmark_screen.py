"""Synthetic development probe using the balanced pipeline and private clones."""

from types import SimpleNamespace
from dataclasses import replace
import pytest
from tools.hybrid_benchmark import cli, run, prepare
from test_clone_book_benchmark import make_slice_source
from tools.clone_book_benchmark import clone_book_for_benchmark
from test_hybrid_orchestrator import _FakeManager, _FakeLocalRunner, _make_pipeline
from dich_truyen_agent.orchestrator.runners.llama_server import LocalCompletionResult

ARGS = [
    "run",
    "--group",
    "kl_dev",
    "--branches",
    "B2a,B2b,B2c,B2d",
    "--screen",
    "5,84,1081",
]


@pytest.mark.parametrize(
    "index,value",
    [
        (2, "kl_eval"),
        (2, "gz_eval"),
        (4, "B2x"),
        (4, "B2a,B2a"),
        (6, "5,84,1092"),
        (6, "5,84,84"),
        (6, "5"),
    ],
)
def test_guard(monkeypatch, index, value):
    args = ARGS.copy()
    args[index] = value
    monkeypatch.setattr(
        run.ws, "_straight", lambda *a: pytest.fail("filesystem before guard")
    )
    assert cli.main(args) == 2


@pytest.mark.parametrize("extras", [False, True])
def test_screen(tmp_path, monkeypatch, extras):
    from tools.hybrid_benchmark import screen

    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    output = tmp_path / ".tmp-bench" / "runs"
    source = tmp_path / "kiem-lai"
    template = make_slice_source(tmp_path)
    clone_book_for_benchmark(
        template, source, "kiem-lai", start_chapter=5, end_chapter=5
    )
    (source / "style.yaml").write_text("name: synthetic\n")
    snaps = source / prepare.SNAPS
    snaps.mkdir()
    (snaps / "chapter-0003.yaml").write_bytes((template / "glossary.yaml").read_bytes())
    spec = run.default_slices()[0]

    spec = replace(spec, end=5)
    data = dict(
        manifest_digest="fake", evidence={spec.book: prepare._evidence(source, [spec])}
    )
    monkeypatch.setattr(
        screen, "read_manifest", lambda root: ((spec,), {spec.book: source}, data)
    )
    monkeypatch.setattr(screen, "targets", lambda slices: [(spec, 5)])
    monkeypatch.setattr(
        screen,
        "_revision",
        lambda: run.subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True
        ).strip(),
    )
    env = tmp_path / "runtime.env"
    env.write_text(
        "".join(
            f"DICH_TRUYEN_LLAMA_{key}={env}\n" for key in ("BIN", "MODEL", "MTP_MODEL")
        )
    )
    clones = []
    monkeypatch.setattr(
        screen.hybrid_glossary,
        "extract_window_glossary_candidates",
        lambda *a, **kw: [],
    )
    monkeypatch.setattr(
        screen.hybrid_glossary,
        "rare_name_candidates",
        lambda *a, **kw: (
            [screen.hybrid_glossary.GlossaryCandidate("魏明", 1)] if extras else []
        ),
    )

    def fake_turn(prompt, **kw):
        from pathlib import Path

        assert extras and "魏明" in prompt
        path = Path(prompt.split("output_yaml: ", 1)[1].splitlines()[0])
        path.write_text("accepted: {}\nrejected: []\n")
        return SimpleNamespace(
            data=dict(
                usage=dict(input_tokens=30, cache_read_tokens=5, output_tokens=9),
                llm_call_count=1,
            ),
            exit_code=0,
        )

    def start(self, cfg):
        clone = cfg.workspace_root
        clones.append(clone)

        def translate(**kw):
            return LocalCompletionResult(
                content="# Chương 5: Gió\n\n" + "Gió thổi qua. " * 60,
                wall_seconds=1,
                completion_tokens=190,
                prompt_tokens=550,
                cached_tokens=11 if len(clones) != 11 else 0,
                requested_max_tokens=600,
                finish_reason="stop",
            )

        local = _FakeLocalRunner(translate)
        local.translate_balanced = translate
        pipe, tracer, _ = _make_pipeline(
            clone,
            cfg,
            _FakeManager(),
            local,
            agy_runner=SimpleNamespace(
                open_translation_session=lambda **kw: SimpleNamespace(
                    send_turn=fake_turn, close=lambda: None
                )
            ),
        )
        outcome = pipe.run_translation_loop()
        assert outcome["status"] == "completed", outcome
        return SimpleNamespace(status="completed")

    monkeypatch.setattr(run.BookOrchestrator, "start", start)
    args = ARGS.copy()

    args += ["--root", str(output), "--env-file", str(env)]
    assert cli.main(args) == 0
    assert len(set(clones)) == 11
    receipts = [run._load(c.parent / "screen.json") for c in clones]
    assert len({r["config_digest"] for r in receipts}) == 11
    assert (
        receipts[0]["regions"][0]["pair_digest"]
        == receipts[1]["regions"][0]["pair_digest"]
    )
    assert (
        receipts[0]["regions"][0]["prompt_digest"]
        != receipts[1]["regions"][0]["prompt_digest"]
    )
    assert len({r["input_digest"] for r in receipts}) == 1
    for r in receipts:
        assert r["regions"][0]["cached_tokens"] == (None if r is receipts[-1] else 11)
        assert r["regions"][0]["before"]
        assert r["rows"][0]["artifacts"]["local"]
        assert r["rows"][0]["qa"] is not None
        assert r["role_errors"] is None
    assert all(r["mining"]["windows"] == 1 for r in receipts[-2:])
    probe = receipts[-1]["mining_probe"]
    assert probe["status"] == ("submitted" if extras else "no_extra_candidates")
    assert probe["extra_sent"] == int(extras)
    assert probe["totals"]["agy_calls"] == int(extras)
    assert probe["totals"]["agy_total"] == (44 if extras else None)
    assert probe["call_ids"] == [
        c["id"] for c in receipts[-1]["calls"] if c["phase"] == "glossary_mining"
    ]
    next((source / "translations").glob("0004*")).write_text("changed")
    assert cli.main(args) == 2 and len(clones) == 11


def test_verified_seed_and_historical_four(tmp_path, monkeypatch):
    from tools.hybrid_benchmark import screen
    import yaml

    monkeypatch.setattr(run.ws, "PROJECT_ROOT", tmp_path)
    output = tmp_path / ".tmp-bench" / "runs"
    source = tmp_path / "kiem-lai"
    template = make_slice_source(tmp_path)
    clone_book_for_benchmark(
        template, source, "kiem-lai", start_chapter=5, end_chapter=5
    )
    (source / "style.yaml").write_text("name: synthetic\n")

    def native(clone):
        state = run.ws._read(clone / "state.yaml")
        for row in state["chapters"]:
            rel = row["raw"]["canonical_path"].replace("raw/", "translations/")
            (clone / rel).write_text("seed")
            row["translation"].update(
                status="completed",
                canonical_path=rel,
                sha256=run.sha256_file(clone / rel),
            )
        (clone / "state.yaml").write_text(yaml.safe_dump(state))

    seed = run.ws.bootstrap_seed(source, output, native)

    spec = replace(run.default_slices()[0], start=5, end=5)
    copy = screen._clone(source, output, spec, seed)
    rows = run.ws._prefix(copy, 5, 5)
    assert (copy / rows[2]["translation"]["canonical_path"]).read_text() == "seed"
    assert rows[3]["translation"] == run.ws._prefix(source, 5, 5)[3]["translation"]
    seed.write_text("terms: {}")
    with pytest.raises(ValueError, match="seed evidence"):
        screen._clone(source, output, spec, seed)


def test_arm_guard_and_restore(monkeypatch):
    from tools.hybrid_benchmark import screen

    manager = screen.LlamaServerManager
    monkeypatch.setattr(manager, "start", lambda self: None)
    original = run.hybrid.plan_chapter
    with screen.experiment("B2d", "base", [], [], {}):
        assert (
            screen.hybrid_glossary.rare_name_candidates(["魏明说"], excluded=set())
            == []
        )
        with pytest.raises(screen.ScreenBlocked, match="cold cache"):
            manager.start(
                SimpleNamespace(
                    build_command=lambda: ["test", "-md", "mtp"], owned_process=False
                )
            )
    assert run.hybrid.plan_chapter is original
    with pytest.raises(screen.ScreenBlocked, match="region mismatch"):
        with screen.experiment("B2a", "after", [], [], {}):
            state = run.hybrid.BalancedChapter(
                5, "风", run.hybrid.GlossaryContext(chapter_id=5, terms={}), {}
            )
            part = run.hybrid._initial_ranges(state, ["风"])[0]
            run.hybrid.HybridTranslationPipeline._run_balanced_chunk(
                SimpleNamespace(llama_runner=None), part, state
            )


def test_real_target_ids():
    from tools.hybrid_benchmark import screen

    assert [(s.group, cid) for s, cid in screen.targets(run.default_slices())] == [
        ("kl_dev", cid) for cid in (5, 84, 1081)
    ]


@pytest.mark.parametrize("missing", ["render", "result", "attempt"])
def test_two_regions_require_matching_local_evidence(missing):
    from tools.hybrid_benchmark import screen

    reference = [(None, None, "first"), (None, None, "second")]
    regions = [
        dict(
            pair_digest=key,
            prompt_digest="render",
            before="artifact",
            attempts=["returned"],
        )
        for key in ("first", "second")
    ]
    assert screen._paired_complete(reference, regions)
    if missing == "render":
        del regions[1]["pair_digest"]
    elif missing == "result":
        del regions[1]["before"]
        regions[1]["attempts"] = ["failed"]
    else:
        regions[1]["attempts"] = []
    assert not screen._paired_complete(reference, regions)


def test_unsent_extras_cannot_qualify():
    from tools.hybrid_benchmark import screen

    stats = dict(windows=1, candidates_sent=1, extra_sent=1)
    assert screen._mining_probe("extras", stats, [], 150)["status"] == "incomplete"


def test_paired_complete_allows_deterministic_pre_generation_splits():
    from tools.hybrid_benchmark import screen

    reference = [(None, None, None), (None, None, "leaf1"), (None, None, "leaf2")]
    regions = [
        dict(action="split", attempts=[]),
        dict(
            pair_digest="leaf1",
            prompt_digest="render",
            before="artifact1",
            attempts=["returned"],
        ),
        dict(
            pair_digest="leaf2",
            prompt_digest="render",
            before="artifact2",
            attempts=["returned"],
        ),
    ]
    assert screen._paired_complete(reference, regions)
    assert not screen._paired_complete(
        [(None, None, None)], [dict(action="split", attempts=[])]
    )
    assert not screen._paired_complete(
        [(None, None, "rendered"), *reference[1:]], regions
    )
    assert not screen._paired_complete(
        reference, [dict(action="split", attempts=["failed"]), *regions[1:]]
    )
