from __future__ import annotations

import json
from pathlib import Path
import uuid

import pytest

from dich_truyen_agent.orchestrator.models import (
    OrchestratorConfig,
    RunPolicy,
    RunSummary,
)
from dich_truyen_agent.orchestrator.state import create_initial_state


@pytest.mark.parametrize(
    "start,stop",
    [
        ("crawl", "crawl"),
        ("crawl", "translate"),
        ("crawl", "qa"),
        ("crawl", "export"),
        ("translate", "translate"),
        ("translate", "qa"),
        ("translate", "export"),
        ("qa", "qa"),
        ("qa", "export"),
        ("export", "export"),
        ("auto", "crawl"),
        ("auto", "translate"),
        ("auto", "qa"),
        ("auto", "export"),
    ],
)
def test_valid_phase_spans(tmp_path: Path, start: str, stop: str) -> None:
    config = OrchestratorConfig(
        workspace_root=tmp_path,
        start_at=start,
        stop_after=stop,
    )
    assert config.start_at == start
    assert config.stop_after == stop


@pytest.mark.parametrize(
    "start,stop",
    [
        ("translate", "crawl"),
        ("qa", "crawl"),
        ("qa", "translate"),
        ("export", "crawl"),
        ("export", "translate"),
        ("export", "qa"),
    ],
)
def test_reversed_phase_spans_raise_validation_error(
    tmp_path: Path, start: str, stop: str
) -> None:
    with pytest.raises(ValueError, match="cannot precede start_at"):
        OrchestratorConfig(
            workspace_root=tmp_path,
            start_at=start,
            stop_after=stop,
        )


def test_positive_integers_validation(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must be positive"):
        OrchestratorConfig(workspace_root=tmp_path, batch_size=0)

    with pytest.raises(ValueError, match="must be positive"):
        OrchestratorConfig(workspace_root=tmp_path, timeout_seconds=-5)


def test_default_formats_and_uuid_generation(tmp_path: Path) -> None:
    config = OrchestratorConfig(workspace_root=tmp_path)
    assert config.formats == ["epub", "txt"]
    # Check that run_id is a valid UUID
    parsed_uuid = uuid.UUID(config.run_id)
    assert parsed_uuid.version == 4

    # Invalid run_id raises
    with pytest.raises(ValueError, match="valid UUID string"):
        OrchestratorConfig(workspace_root=tmp_path, run_id="not-a-uuid")


def test_batch_size_resolution_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Explicit CLI override wins
    assert OrchestratorConfig.resolve_batch_size(explicit_batch_size=12) == 12

    # 2. Environment variable wins over .env and default
    monkeypatch.setenv("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", "8")
    env_file = tmp_path / ".env"
    env_file.write_text("DICH_TRUYEN_TRANSLATION_BATCH_SIZE=3\n", encoding="utf-8")
    assert (
        OrchestratorConfig.resolve_batch_size(
            explicit_batch_size=None, env_file=env_file
        )
        == 8
    )

    # 3. .env file wins over default
    monkeypatch.delenv("DICH_TRUYEN_TRANSLATION_BATCH_SIZE", raising=False)
    assert (
        OrchestratorConfig.resolve_batch_size(
            explicit_batch_size=None, env_file=env_file
        )
        == 3
    )

    # 4. Default is None (Adaptive mode)
    empty_env = tmp_path / "empty.env"
    empty_env.write_text("", encoding="utf-8")
    assert (
        OrchestratorConfig.resolve_batch_size(
            explicit_batch_size=None, env_file=empty_env
        )
        is None
    )

    default_cfg = OrchestratorConfig(workspace_root=tmp_path)
    assert default_cfg.batch_size is None
    assert default_cfg.fallback_model is None
    assert RunPolicy.from_config(default_cfg).batch_size is None
    assert RunPolicy.from_config(default_cfg).fallback_model is None

    fb_cfg = OrchestratorConfig(
        workspace_root=tmp_path, fallback_model="claude-sonnet-5-5-medium"
    )
    assert RunPolicy.from_config(fb_cfg).fallback_model == "claude-sonnet-5-5-medium"


@pytest.mark.parametrize("bad_batch_size", [0, -3])
def test_resolve_batch_size_rejects_non_positive_explicit(bad_batch_size: int) -> None:
    with pytest.raises(ValueError, match="batch_size must be positive"):
        OrchestratorConfig.resolve_batch_size(explicit_batch_size=bad_batch_size)


def test_state_creation_and_serialization(tmp_path: Path) -> None:
    config = OrchestratorConfig(
        workspace_root=tmp_path,
        start_at="translate",
        stop_after="qa",
    )
    run_dir = tmp_path / "reports" / "runs" / config.run_id
    state = create_initial_state(config, run_dir)

    assert state["run_id"] == config.run_id
    assert state["workspace_root"] == str(tmp_path.resolve())
    assert state["start_at"] == "translate"
    assert state["stop_after"] == "qa"
    assert state["batch_index"] == 0
    assert state["chapter_attempt"] == 0
    assert state["profile_repair_attempts"] == 0
    assert state["status"] == "running"

    # Verify state can be serialized to JSON without custom encoders
    serialized = json.dumps(state)
    deserialized = json.loads(serialized)
    assert deserialized["run_id"] == config.run_id
    # Assert no raw text or full chapter arrays exist in state
    assert "chapters" not in deserialized
    assert "raw" not in deserialized
    assert "content" not in deserialized


def test_package_version_and_quota_validation(tmp_path: Path) -> None:
    import dich_truyen_agent
    from dich_truyen_agent.models import CrawlSettings, TranslationSettings

    assert dich_truyen_agent.__version__ == "2.13.3"
    assert CrawlSettings().user_agent == "dich-truyen-agent/2.13.3"
    assert TranslationSettings().glossary_snapshot_interval == 50

    with pytest.raises(ValueError):
        OrchestratorConfig(workspace_root=tmp_path, quota_floor_5h=1.0)
    with pytest.raises(ValueError):
        OrchestratorConfig(workspace_root=tmp_path, quota_floor_weekly=-0.1)
    with pytest.raises(ValueError):
        OrchestratorConfig(workspace_root=tmp_path, seed_chapters=-1)


def test_translation_settings_glossary_snapshot_interval_env_and_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import ValidationError
    from dich_truyen_agent.models import TranslationSettings

    monkeypatch.delenv("DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL", raising=False)
    monkeypatch.delenv(
        "DICH_TRUYEN_TRANSLATION_GLOSSARY_SNAPSHOT_INTERVAL", raising=False
    )

    assert TranslationSettings(_env_file=None).glossary_snapshot_interval == 50
    assert (
        TranslationSettings(
            _env_file=None, glossary_snapshot_interval=7
        ).glossary_snapshot_interval
        == 7
    )

    # Unprefixed documented env var in OS environment
    monkeypatch.setenv("DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL", "12")
    assert TranslationSettings(_env_file=None).glossary_snapshot_interval == 12
    monkeypatch.delenv("DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL", raising=False)

    # Prefixed env var in OS environment
    monkeypatch.setenv("DICH_TRUYEN_TRANSLATION_GLOSSARY_SNAPSHOT_INTERVAL", "25")
    assert TranslationSettings(_env_file=None).glossary_snapshot_interval == 25
    monkeypatch.delenv(
        "DICH_TRUYEN_TRANSLATION_GLOSSARY_SNAPSHOT_INTERVAL", raising=False
    )

    # Unprefixed documented env var in .env
    dotenv_unprefixed = tmp_path / "unprefixed.env"
    dotenv_unprefixed.write_text(
        "DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL=15\n", encoding="utf-8"
    )
    assert (
        TranslationSettings(_env_file=dotenv_unprefixed).glossary_snapshot_interval
        == 15
    )

    # Prefixed env var in .env
    dotenv_prefixed = tmp_path / "prefixed.env"
    dotenv_prefixed.write_text(
        "DICH_TRUYEN_TRANSLATION_GLOSSARY_SNAPSHOT_INTERVAL=30\n", encoding="utf-8"
    )
    assert (
        TranslationSettings(_env_file=dotenv_prefixed).glossary_snapshot_interval == 30
    )

    # Zero is permitted (disables periodic snapshots), negative is rejected
    monkeypatch.setenv("DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL", "0")
    assert TranslationSettings(_env_file=None).glossary_snapshot_interval == 0
    monkeypatch.setenv("DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL", "-1")
    with pytest.raises(ValidationError):
        TranslationSettings(_env_file=None)


def test_run_summary_retry_summary_default_and_serialization() -> None:
    summary = RunSummary(
        run_id="run-retry-summary-1",
        status="running",
        start_at="translate",
        stop_after="export",
        selected_span=("translate", "export"),
        current_phase="translate",
        requested_formats=["epub"],
    )
    assert summary.retry_summary == {}

    dumped = json.loads(summary.model_dump_json())
    assert dumped["retry_summary"] == {}

    populated = RunSummary(
        run_id="run-retry-summary-2",
        status="completed",
        start_at="translate",
        stop_after="export",
        selected_span=("translate", "export"),
        current_phase="export",
        requested_formats=["epub"],
        retry_summary={
            "promoted_count": 2,
            "first_try_promoted_count": 1,
            "surgical_repair_promoted_count": 1,
            "repair_requested_count": 1,
            "failed_invocations": 0,
            "by_status": {"promoted": 2, "repair_requested": 1},
            "by_reason_bucket": {"cjk_residue": 1},
        },
    )
    roundtrip = RunSummary.model_validate_json(populated.model_dump_json())
    assert roundtrip.retry_summary["promoted_count"] == 2
    assert roundtrip.retry_summary["by_reason_bucket"] == {"cjk_residue": 1}


def test_hybrid_config_defaults_and_backward_compat(tmp_path: Path) -> None:
    from dich_truyen_agent.orchestrator.models import RunPolicy, RunSummary

    cfg = OrchestratorConfig(workspace_root=tmp_path)
    assert cfg.engine == "auto"
    assert cfg.hybrid_quality_profile == "easy"
    assert cfg.hybrid_quality_revision == "easy-v2"
    assert cfg.llama_url == "http://127.0.0.1:1235"
    assert cfg.llama_n_cpu_moe is None
    assert cfg.llama_autostart is True
    assert cfg.hybrid_chunk_threshold_cjk == 6500
    assert cfg.hybrid_chunk_target_cjk == 4000
    assert cfg.hybrid_max_local_cjk == 0
    assert cfg.hybrid_glossary_mode == "agy"
    assert cfg.hybrid_glossary_window_chapters == 10
    assert cfg.hybrid_glossary_batch_candidates == 150

    policy = RunPolicy.from_config(cfg)
    assert policy.engine == "auto"
    assert policy.hybrid_quality_profile == "easy"
    assert policy.llama_n_cpu_moe is None
    assert policy.hybrid_max_local_cjk == 0

    # Legacy v2.10 RunPolicy dict without hybrid keys parses cleanly and stays pinned to agy/legacy
    legacy = RunPolicy.model_validate({"scope_limit": 5})
    assert legacy.engine == "agy"
    assert legacy.hybrid_quality_profile == "legacy"
    assert legacy.hybrid_quality_revision == "legacy-v2112"
    assert legacy.llama_n_cpu_moe is None
    assert legacy.hybrid_glossary_window_chapters == 10

    # Legacy v2.11.0 RunPolicy dict with integer llama_n_cpu_moe stays pinned
    legacy_v2110 = RunPolicy.model_validate({"engine": "hybrid", "llama_n_cpu_moe": 13})
    assert legacy_v2110.llama_n_cpu_moe == 13

    summary = RunSummary(
        run_id=cfg.run_id,
        start_at="auto",
        stop_after="export",
        selected_span=("auto", "export"),
        current_phase="inspect",
        requested_formats=["epub"],
    )
    assert summary.hybrid_summary == {}


def test_resolve_hybrid_settings_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DICH_TRUYEN_ENGINE=hybrid\n"
        "DICH_TRUYEN_LLAMA_N_CPU_MOE=15\n"
        "DICH_TRUYEN_LLAMA_AUTOSTART=false\n"
        "DICH_TRUYEN_HYBRID_GLOSSARY_MODE=local\n"
        "DICH_TRUYEN_HYBRID_GLOSSARY_WINDOW_CHAPTERS=8\n"
        "DICH_TRUYEN_HYBRID_GLOSSARY_BATCH_CANDIDATES=100\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DICH_TRUYEN_LLAMA_N_CPU_MOE", "14")
    resolved = OrchestratorConfig.resolve_hybrid_settings(
        explicit_glossary_mode="off",
        env_file=env_file,
    )
    assert resolved["engine"] == "hybrid"
    assert resolved["llama_n_cpu_moe"] == 14
    assert resolved["llama_autostart"] is False
    assert resolved["hybrid_glossary_mode"] == "off"
    assert resolved["hybrid_glossary_window_chapters"] == 8
    assert resolved["hybrid_glossary_batch_candidates"] == 100


def test_validate_loopback_url() -> None:
    from dich_truyen_agent.orchestrator.runners.llama_server import (
        validate_loopback_url,
    )

    assert validate_loopback_url("http://127.0.0.1:1235/") == "http://127.0.0.1:1235"
    assert validate_loopback_url("http://localhost:1235") == "http://localhost:1235"
    assert validate_loopback_url("http://[::1]:1235") == "http://[::1]:1235"
    for bad in (
        "https://127.0.0.1:1235",
        "http://api.openai.com/v1",
        "http://192.168.1.10:1235",
        "http://user:pass@127.0.0.1:1235",
        "ftp://localhost:1235",
    ):
        with pytest.raises(ValueError):
            validate_loopback_url(bad)


def test_resolve_hybrid_settings_lora_and_mtp_none(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DICH_TRUYEN_LLAMA_MTP_MODEL=/env/mtp.gguf\n"
        "DICH_TRUYEN_LLAMA_LORA=/env/adapter.gguf\n",
        encoding="utf-8",
    )
    default_resolved = OrchestratorConfig.resolve_hybrid_settings(env_file=env_file)
    assert default_resolved["llama_mtp_model"] == "/env/mtp.gguf"
    assert default_resolved["llama_mtp_disabled"] is False
    assert default_resolved["llama_lora"] == "/env/adapter.gguf"
    assert default_resolved["llama_lora_disabled"] is False

    disabled = OrchestratorConfig.resolve_hybrid_settings(
        explicit_llama_mtp_model="none",
        explicit_llama_lora="off",
        env_file=env_file,
    )
    assert disabled["llama_mtp_model"] is None
    assert disabled["llama_mtp_disabled"] is True
    assert disabled["llama_lora"] is None
    assert disabled["llama_lora_disabled"] is True

    legacy = RunPolicy.model_validate({"engine": "hybrid"})
    assert legacy.llama_lora is None
    assert legacy.llama_mtp_disabled is False
    assert legacy.llama_lora_disabled is False


def test_quality_policy_provenance(tmp_path, monkeypatch):
    from dich_truyen_agent.orchestrator.models import resolve_quality_policy

    for key in ("QUALITY_PROFILE", "CHUNK_TARGET", "CHUNK_THRESHOLD"):
        monkeypatch.delenv("DICH_TRUYEN_HYBRID_" + key, raising=False)
    resolve = OrchestratorConfig.resolve_hybrid_settings
    assert not resolve()["hybrid_chunk_target_explicit"]
    env = tmp_path / ".env"
    env.write_text(
        "DICH_TRUYEN_HYBRID_QUALITY_PROFILE=balanced\nDICH_TRUYEN_HYBRID_CHUNK_THRESHOLD=6500"
    )
    assert resolve(env_file=env)["hybrid_quality_revision"] == "balanced-v1"
    monkeypatch.setenv("DICH_TRUYEN_HYBRID_QUALITY_PROFILE", " Legacy ")
    monkeypatch.setenv("DICH_TRUYEN_HYBRID_CHUNK_TARGET", "4000")
    cfg = OrchestratorConfig(workspace_root=tmp_path, **resolve(env_file=env))
    assert cfg.hybrid_quality_revision == "legacy-v2112"
    assert cfg.hybrid_chunk_threshold_explicit and cfg.hybrid_chunk_target_explicit
    monkeypatch.setenv("DICH_TRUYEN_HYBRID_QUALITY_PROFILE", "invalid")
    with pytest.raises(ValueError):
        resolve()
    assert (
        resolve(explicit_quality_profile="balanced")["hybrid_quality_revision"]
        == "balanced-v1"
    )
    direct = OrchestratorConfig(
        workspace_root=tmp_path,
        hybrid_chunk_target_cjk=4000,
        hybrid_quality_profile="balanced",
    )
    saved = RunPolicy.from_config(direct).model_dump()
    assert (
        saved["hybrid_chunk_target_explicit"]
        and not saved["hybrid_chunk_threshold_explicit"]
    )
    assert resolve_quality_policy(saved, {})["hybrid_chunk_target_explicit"]
    old = resolve_quality_policy(
        {"hybrid_chunk_target_cjk": 4000, "hybrid_chunk_threshold_cjk": 6000}, {}
    )
    assert old["hybrid_quality_profile"] == "legacy"
    assert (
        not old["hybrid_chunk_target_explicit"]
        and old["hybrid_chunk_threshold_explicit"]
    )
    saved["hybrid_quality_revision"] = "unknown"
    with pytest.raises(ValueError, match="--hybrid-quality-profile"):
        resolve_quality_policy(saved, {})
    assert (
        resolve_quality_policy(saved, {"hybrid_quality_profile": "balanced"})[
            "hybrid_quality_revision"
        ]
        == "balanced-v1"
    )


def test_v2113_metadata_and_old_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dich_truyen_agent
    from dich_truyen_agent.models import CrawlSettings
    from dich_truyen_agent.orchestrator.models import resolve_quality_policy

    monkeypatch.delenv("DICH_TRUYEN_HYBRID_QUALITY_PROFILE", raising=False)
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")

    assert dich_truyen_agent.__version__ == "2.13.3"
    assert CrawlSettings().user_agent == "dich-truyen-agent/2.13.3"
    assert OrchestratorConfig(workspace_root=tmp_path).engine == "auto"
    assert (
        OrchestratorConfig(workspace_root=tmp_path, engine="agy").hybrid_quality_profile
        == "legacy"
    )
    assert (
        OrchestratorConfig.resolve_hybrid_settings(env_file=env)[
            "hybrid_quality_profile"
        ]
        == "easy"
    )
    assert (
        OrchestratorConfig.resolve_hybrid_settings(explicit_engine="agy", env_file=env)[
            "hybrid_quality_profile"
        ]
        == "legacy"
    )
    assert resolve_quality_policy({}, {})["hybrid_quality_profile"] == "legacy"
    assert resolve_quality_policy({}, {})["hybrid_quality_revision"] == "legacy-v2112"
