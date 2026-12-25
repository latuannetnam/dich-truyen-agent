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

    assert dich_truyen_agent.__version__ == "2.11.0"
    assert CrawlSettings().user_agent == "dich-truyen-agent/2.11.0"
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
