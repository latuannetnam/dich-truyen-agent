from __future__ import annotations

from pathlib import Path
import struct

import pytest

from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerManager,
    check_local_runtime_readiness,
)


def _write_minimal_gguf(
    path: Path, *, arch: str = "gemma4", split_count: int = 0
) -> None:
    def _str(val: str) -> bytes:
        b = val.encode("utf-8")
        return struct.pack("<Q", len(b)) + b

    kvs = [(_str("general.architecture"), struct.pack("<I", 8) + _str(arch))]
    if split_count > 1:
        # GGUF_TYPE_UINT16 == 2
        kvs.append(
            (_str("split.count"), struct.pack("<I", 2) + struct.pack("<H", split_count))
        )
    header = struct.pack("<4sIQQ", b"GGUF", 3, 0, len(kvs))
    payload = b"".join(k + v for k, v in kvs)
    path.write_bytes(header + payload)


def _unhealthy_manager(**kwargs) -> LlamaServerManager:
    import httpx

    def _fail(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    return LlamaServerManager(
        base_url="http://127.0.0.1:19999",
        transport=httpx.MockTransport(_fail),
        **kwargs,
    )


def test_preflight_reports_all_five_remediation_reasons(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("shutil.which", lambda _name: None)

    # 1. Missing llama_model
    r1 = check_local_runtime_readiness(
        _unhealthy_manager(llama_model=None), workspace_hint="books/demo"
    )
    assert r1["ok"] is False and r1["reason"] == "missing_llama_model"
    assert (
        "[Nguyên nhân]" in r1["message"]
        and "[Cách khắc phục]" in r1["message"]
        and "[Lệnh chạy tiếp]" in r1["message"]
    )

    # 2. Missing model file or split shard
    shard1 = tmp_path / "model-00001-of-00002.gguf"
    _write_minimal_gguf(shard1, arch="gemma4", split_count=2)
    r2 = check_local_runtime_readiness(
        _unhealthy_manager(llama_model=shard1), workspace_hint="books/demo"
    )
    assert r2["ok"] is False and r2["reason"] == "missing_model_or_shard"
    assert "00002-of-00002" in r2["message"]

    # 3. Invalid MTP config (explicit missing file / architecture mismatch)
    model = tmp_path / "main.gguf"
    _write_minimal_gguf(model, arch="gemma4")
    bad_mtp = tmp_path / "mtp-wrong.gguf"
    _write_minimal_gguf(bad_mtp, arch="qwen4exp")
    fake_bin = tmp_path / "llama-server.exe"
    fake_bin.write_bytes(b"")
    r3 = check_local_runtime_readiness(
        _unhealthy_manager(
            llama_bin=fake_bin,
            llama_model=model,
            llama_mtp_model=bad_mtp,
            mtp_model_explicit=True,
        ),
        workspace_hint="books/demo",
    )
    assert r3["ok"] is False and r3["reason"] == "invalid_mtp_config"

    # 4. Missing llama_bin
    r4 = check_local_runtime_readiness(
        _unhealthy_manager(llama_bin=tmp_path / "nope.exe", llama_model=model),
        workspace_hint="books/demo",
    )
    assert r4["ok"] is False and r4["reason"] == "missing_llama_bin"

    # 5. autostart=False and server unreachable
    r5 = check_local_runtime_readiness(
        _unhealthy_manager(llama_model=model, autostart=False),
        workspace_hint="books/demo",
    )
    assert r5["ok"] is False and r5["reason"] == "server_unreachable_or_start_failed"


def test_orchestrator_resume_reloads_env_after_local_runtime_remediation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from dich_truyen_agent.models import BookMetadata
    from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model
    from orchestrator_support import build_crawl_approved_workspace

    wf = build_crawl_approved_workspace(tmp_path / "remed-book", chapter_count=1)
    meta = load_yaml_model(wf.root / "book.yaml", BookMetadata).model_copy(
        update={"translated_title": "Truyện Thử Nghiệm"}
    )
    atomic_write_yaml(wf.root / "book.yaml", meta)
    monkeypatch.delenv("DICH_TRUYEN_LLAMA_MODEL", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_LLAMA_BIN", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_LLAMA_MTP_MODEL", raising=False)

    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        start_at="translate",
        stop_after="translate",
        engine="hybrid",
        requested_engine="hybrid",
        effective_engine="hybrid",
        llama_url="http://127.0.0.1:19999",
        seed_chapters=0,
    )
    orch = BookOrchestrator(runner=MockRunner())
    out1 = orch.start(cfg)
    assert out1.status == "paused"
    assert out1.exit_code == 2
    assert out1.error_code == "local_runtime_remediation_required"

    # Simulate user fixing .env after reading remediation guidance
    fixed_model = tmp_path / "fixed.gguf"
    _write_minimal_gguf(fixed_model, arch="gemma4")
    fixed_bin = tmp_path / "llama-server.exe"
    fixed_bin.write_bytes(b"")
    monkeypatch.setenv("DICH_TRUYEN_LLAMA_MODEL", str(fixed_model))
    monkeypatch.setenv("DICH_TRUYEN_LLAMA_BIN", str(fixed_bin))

    seen: dict[str, str | None] = {}

    def _fake_loop(self):
        seen["model"] = self.config.llama_model
        seen["bin"] = self.config.llama_bin
        return {"status": "completed", "phase": "translate"}

    monkeypatch.setattr(HybridTranslationPipeline, "run_translation_loop", _fake_loop)
    out2 = orch.resume(wf.root)
    assert out2.status == "completed"
    assert seen["model"] == str(fixed_model)
    assert seen["bin"] == str(fixed_bin)


def test_probe_and_route_forward_local_runtime_remediation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from types import SimpleNamespace

    from dich_truyen_agent.orchestrator.book_router import (
        build_auto_routing_context,
        resolve_translation_route,
    )
    from dich_truyen_agent.orchestrator.routing_store import RoutingStore
    from orchestrator_support import build_crawl_approved_workspace

    wf = build_crawl_approved_workspace(tmp_path / "probe-book", chapter_count=5)
    store = RoutingStore(tmp_path / "routing")
    scope = "scope-probe-remed"

    class _FakeSess:
        def send_turn(self, _prompt: str, timeout_seconds: int = 600):
            return SimpleNamespace(exit_code=0, data={"response": "{}"})

        def close(self) -> None:
            pass

    class _FakeRunner:
        def open_translation_session(self, **_kwargs):
            return _FakeSess()

    cfg = SimpleNamespace(
        engine="auto",
        requested_engine="auto",
        llama_url="http://127.0.0.1:19999",
        llama_bin=None,
        llama_model=None,
        llama_mtp_model=None,
        llama_mtp_disabled=False,
        llama_mtp_model_explicit=False,
        llama_lora=None,
        llama_n_cpu_moe=None,
        llama_autostart=True,
        escalation_model="gemini-4-neon-medium",
        quota_auto_wait_5h=True,
        seed_chapters=0,
    )
    monkeypatch.setattr("shutil.which", lambda _name: None)

    ctx = build_auto_routing_context(
        wf.root,
        {"run_dir": str(tmp_path / "run"), "run_id": "r1"},
        cfg,
        store=store,
        scope_digest=scope,
        runner=_FakeRunner(),
    )
    probe_out = ctx["run_probe"]([1, 2, 3])
    assert len(probe_out) == 1
    assert probe_out[0]["status"] == "paused"
    assert probe_out[0]["error_code"] == "local_runtime_remediation_required"
    assert "[Nguyên nhân]" in probe_out[0]["error_message"]

    route_out = resolve_translation_route(
        {"scope_digest": scope, "anchors": {}},
        cfg,
        {
            "store": store,
            "scope_digest": scope,
            "load_calibration": lambda: {"anchor": 1},
            "classify_source": lambda _a: {"label": "uncertain", "prose_count": 5},
            "run_source_review": lambda _s: {
                "status": "ok",
                "result": {
                    "role": "source",
                    "label": "uncertain",
                    "confidence": "low",
                    "insufficient_data": False,
                },
            },
            "run_probe": lambda _pids: probe_out,
            "next_chapter_id": 1,
            "last_chapter_id": 5,
        },
    )
    assert route_out["status"] == "paused"
    assert route_out["error_code"] == "local_runtime_remediation_required"
    assert "[Nguyên nhân]" in route_out["error_message"]
    assert route_out["start_llama"] is False


def test_remediation_resume_preserves_normalized_mtp_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from dich_truyen_agent.models import BookMetadata
    from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model
    from orchestrator_support import build_crawl_approved_workspace

    def _start_paused(slug: str):
        wf = build_crawl_approved_workspace(tmp_path / slug, chapter_count=1)
        meta = load_yaml_model(wf.root / "book.yaml", BookMetadata).model_copy(
            update={"translated_title": "Truyện Thử Nghiệm"}
        )
        atomic_write_yaml(wf.root / "book.yaml", meta)
        monkeypatch.delenv("DICH_TRUYEN_LLAMA_MODEL", raising=False)
        monkeypatch.delenv("DICH_TRUYEN_LLAMA_BIN", raising=False)
        monkeypatch.delenv("DICH_TRUYEN_LLAMA_MTP_MODEL", raising=False)
        cfg = OrchestratorConfig(
            workspace_root=wf.root,
            start_at="translate",
            stop_after="translate",
            engine="hybrid",
            requested_engine="hybrid",
            effective_engine="hybrid",
            llama_url="http://127.0.0.1:19999",
            seed_chapters=0,
        )
        orch = BookOrchestrator(runner=MockRunner())
        out = orch.start(cfg)
        assert out.status == "paused"
        assert out.error_code == "local_runtime_remediation_required"
        return wf, orch

    fixed_model = tmp_path / "fixed.gguf"
    _write_minimal_gguf(fixed_model, arch="gemma4")
    fixed_bin = tmp_path / "llama-server.exe"
    fixed_bin.write_bytes(b"")
    env_mtp = tmp_path / "env-mtp.gguf"
    _write_minimal_gguf(env_mtp, arch="gemma4")

    # Case 1: env has DICH_TRUYEN_LLAMA_MTP_MODEL=none, resume passes builtin override
    wf1, orch1 = _start_paused("remed-mtp-builtin")
    seen1: dict[str, object] = {}

    def _capture_1(self):
        seen1["llama_mtp_model"] = self.config.llama_mtp_model
        seen1["llama_mtp_disabled"] = self.config.llama_mtp_disabled
        return {"status": "completed", "phase": "translate"}

    with monkeypatch.context() as mp:
        mp.setenv("DICH_TRUYEN_LLAMA_MODEL", str(fixed_model))
        mp.setenv("DICH_TRUYEN_LLAMA_BIN", str(fixed_bin))
        mp.setenv("DICH_TRUYEN_LLAMA_MTP_MODEL", "none")
        mp.setattr(HybridTranslationPipeline, "run_translation_loop", _capture_1)
        out1 = orch1.resume(wf1.root, hybrid_overrides={"llama_mtp_model": "builtin"})
    assert out1.status == "completed"
    assert seen1 == {"llama_mtp_model": "builtin", "llama_mtp_disabled": False}

    # Case 2: env has a real MTP path, resume passes none override
    wf2, orch2 = _start_paused("remed-mtp-none")
    seen2: dict[str, object] = {}

    def _capture_2(self):
        seen2["llama_mtp_model"] = self.config.llama_mtp_model
        seen2["llama_mtp_disabled"] = self.config.llama_mtp_disabled
        return {"status": "completed", "phase": "translate"}

    with monkeypatch.context() as mp:
        mp.setenv("DICH_TRUYEN_LLAMA_MODEL", str(fixed_model))
        mp.setenv("DICH_TRUYEN_LLAMA_BIN", str(fixed_bin))
        mp.setenv("DICH_TRUYEN_LLAMA_MTP_MODEL", str(env_mtp))
        mp.setattr(HybridTranslationPipeline, "run_translation_loop", _capture_2)
        out2 = orch2.resume(wf2.root, hybrid_overrides={"llama_mtp_model": "none"})
    assert out2.status == "completed"
    assert seen2 == {"llama_mtp_model": None, "llama_mtp_disabled": True}


def test_orchestrator_resume_reloads_env_after_calibration_remediation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from dich_truyen_agent.models import BookMetadata
    from dich_truyen_agent.orchestrator import book_router
    from dich_truyen_agent.orchestrator.calibration import (
        BUNDLED_DEFAULT_CALIBRATION_DIGEST,
        BUNDLED_DEFAULT_CALIBRATION_RELPATH,
        resolve_auto_calibration as real_resolve_auto_calibration,
        resolve_calibration_from_env as real_resolve_calibration_from_env,
    )
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from dich_truyen_agent.storage import atomic_write_yaml, load_yaml_model
    from orchestrator_support import build_crawl_approved_workspace

    # Isolate from any developer .env on disk so test is deterministic in every checkout
    isolated_env = tmp_path / "missing.env"
    monkeypatch.setattr(
        "dich_truyen_agent.orchestrator.calibration.resolve_calibration_from_env",
        lambda *, resume, saved_policy=None, env_file=None: (
            real_resolve_calibration_from_env(
                resume=resume, saved_policy=saved_policy, env_file=isolated_env
            )
        ),
    )

    wf = build_crawl_approved_workspace(tmp_path / "cal-remed-book", chapter_count=1)
    meta = load_yaml_model(wf.root / "book.yaml", BookMetadata).model_copy(
        update={"translated_title": "Truyện Thử Nghiệm"}
    )
    atomic_write_yaml(wf.root / "book.yaml", meta)

    # Start with partial calibration env var (path set, digest missing)
    monkeypatch.setenv(
        "DICH_TRUYEN_DIFFICULTY_CALIBRATION",
        "templates/calibration/does-not-exist.json",
    )
    monkeypatch.delenv("DICH_TRUYEN_DIFFICULTY_DIGEST", raising=False)

    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        start_at="translate",
        stop_after="translate",
        engine="auto",
        requested_engine="auto",
        effective_engine=None,
        seed_chapters=0,
    )
    runner = MockRunner()

    def _side_effect(_ws: Path, prompt: str, ctx: dict[str, object]) -> None:
        if ctx.get("phase") != "chapter_translation":
            return
        staged_txt = None
        for line in prompt.splitlines():
            if "staged_txt:" in line:
                staged_txt = Path(line.partition("staged_txt:")[2].strip())
        if staged_txt:
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            staged_txt.write_text(
                "# Chương 1: Khởi Đầu\n\n" + ("Nội dung dịch mẫu chuẩn xác.\n" * 5),
                encoding="utf-8",
            )

    runner.add_side_effect(_side_effect)
    orch = BookOrchestrator(runner=runner)
    out1 = orch.start(cfg)
    assert out1.status == "paused"
    assert out1.exit_code == 2
    assert out1.error_code == "calibration_remediation_required"

    # Clear both env vars and resume: must reload env and succeed with bundled v2130 default
    monkeypatch.delenv("DICH_TRUYEN_DIFFICULTY_CALIBRATION", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_DIFFICULTY_DIGEST", raising=False)

    seen_cal: list[dict[str, object]] = []

    def _spy_resolve(config, **kwargs):
        res = real_resolve_auto_calibration(config, **kwargs)
        seen_cal.append(res)
        return res

    monkeypatch.setattr(
        "dich_truyen_agent.orchestrator.calibration.resolve_auto_calibration",
        _spy_resolve,
    )
    monkeypatch.setattr(
        book_router,
        "classify_workspace_source",
        lambda _root, _anchors, **_kw: {
            "label": "hard",
            "prose_count": 1,
            "margin": 0.9,
            "confidence": "high",
        },
    )

    out2 = orch.resume(wf.root)
    assert out2.status == "completed"
    assert len(seen_cal) == 1
    assert seen_cal[0]["ok"] is True
    assert seen_cal[0]["calibration_path"] == BUNDLED_DEFAULT_CALIBRATION_RELPATH
    assert seen_cal[0]["calibration_digest"] == BUNDLED_DEFAULT_CALIBRATION_DIGEST


def test_preflight_accepts_gemma4_assistant_and_rejects_qwen4_gemma4_assistant(
    tmp_path: Path,
):
    fake_bin = tmp_path / "llama-server.exe"
    fake_bin.write_bytes(b"")
    gemma_model = tmp_path / "gemma4.gguf"
    _write_minimal_gguf(gemma_model, arch="gemma4")
    qwen_model = tmp_path / "qwen4.gguf"
    _write_minimal_gguf(qwen_model, arch="qwen4")

    for name, arch in (
        ("mtp-gemma4-assistant.gguf", "gemma4-assistant"),
        ("mtp-gemma4-mtp.gguf", "gemma4_mtp"),
    ):
        mtp = tmp_path / name
        _write_minimal_gguf(mtp, arch=arch)
        ok_res = check_local_runtime_readiness(
            _unhealthy_manager(
                llama_bin=fake_bin,
                llama_model=gemma_model,
                llama_mtp_model=mtp,
                mtp_model_explicit=True,
            ),
            workspace_hint="books/demo",
        )
        assert ok_res["ok"] is True

    gemma_assist = tmp_path / "mtp-gemma4-assistant.gguf"
    bad_res = check_local_runtime_readiness(
        _unhealthy_manager(
            llama_bin=fake_bin,
            llama_model=qwen_model,
            llama_mtp_model=gemma_assist,
            mtp_model_explicit=True,
        ),
        workspace_hint="books/demo",
    )
    assert bad_res["ok"] is False
    assert bad_res["reason"] == "invalid_mtp_config"
