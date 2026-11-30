from pathlib import Path
import pytest
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.runners import resolve_model_for_phase


def test_resolve_models_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("DICH_TRUYEN_GLOBAL_MODEL", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_TRANSLATION_MODEL", raising=False)
    non_existent_env = tmp_path / "non_existent.env"

    g_model, t_model = OrchestratorConfig.resolve_models(env_file=non_existent_env)
    assert g_model == "gemini-4-neon-high"
    assert t_model == "gemini-4-hydrogen-medium"


def test_resolve_models_from_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("DICH_TRUYEN_GLOBAL_MODEL", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_TRANSLATION_MODEL", raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "DICH_TRUYEN_GLOBAL_MODEL=custom-global-model\n"
        "DICH_TRUYEN_TRANSLATION_MODEL=custom-trans-model\n",
        encoding="utf-8",
    )

    g_model, t_model = OrchestratorConfig.resolve_models(env_file=env_file)
    assert g_model == "custom-global-model"
    assert t_model == "custom-trans-model"


def test_resolve_models_env_var_overrides_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DICH_TRUYEN_GLOBAL_MODEL=file-global\n"
        "DICH_TRUYEN_TRANSLATION_MODEL=file-trans\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("DICH_TRUYEN_GLOBAL_MODEL", "env-global")
    monkeypatch.setenv("DICH_TRUYEN_TRANSLATION_MODEL", "env-trans")

    g_model, t_model = OrchestratorConfig.resolve_models(env_file=env_file)
    assert g_model == "env-global"
    assert t_model == "env-trans"


def test_resolve_models_cli_overrides_all(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DICH_TRUYEN_GLOBAL_MODEL=file-global\n"
        "DICH_TRUYEN_TRANSLATION_MODEL=file-trans\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("DICH_TRUYEN_GLOBAL_MODEL", "env-global")
    monkeypatch.setenv("DICH_TRUYEN_TRANSLATION_MODEL", "env-trans")

    g_model, t_model = OrchestratorConfig.resolve_models(
        explicit_global="cli-global",
        explicit_translation="cli-trans",
        env_file=env_file,
    )
    assert g_model == "cli-global"
    assert t_model == "cli-trans"


def test_resolve_model_for_phase_routing():
    g = "gemini-4-neon-high"
    t = "gemini-4-hydrogen-medium"

    assert (
        resolve_model_for_phase(
            "chapter_translation", global_model=g, translation_model=t
        )
        == t
    )
    assert (
        resolve_model_for_phase("translate", global_model=g, translation_model=t) == t
    )
    assert (
        resolve_model_for_phase(
            "metadata_translation", global_model=g, translation_model=t
        )
        == g
    )
    assert (
        resolve_model_for_phase("profile_repair", global_model=g, translation_model=t)
        == g
    )
    assert (
        resolve_model_for_phase("init_book", global_model=g, translation_model=t) == g
    )


def test_resolve_escalation_seed_and_quota_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    for var in (
        "DICH_TRUYEN_SEED_MODEL",
        "DICH_TRUYEN_SEED_CHAPTERS",
        "DICH_TRUYEN_QUOTA_FLOOR_5H",
        "DICH_TRUYEN_QUOTA_FLOOR_WEEKLY",
        "DICH_TRUYEN_QUOTA_AUTO_WAIT_5H",
    ):
        monkeypatch.delenv(var, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "DICH_TRUYEN_SEED_MODEL=gemini-4-neon-high\n"
        "DICH_TRUYEN_SEED_CHAPTERS=2\n"
        "DICH_TRUYEN_QUOTA_FLOOR_5H=0.15\n"
        "DICH_TRUYEN_QUOTA_FLOOR_WEEKLY=0.05\n"
        "DICH_TRUYEN_QUOTA_AUTO_WAIT_5H=false\n",
        encoding="utf-8",
    )

    assert (
        OrchestratorConfig.resolve_escalation_model(env_file=tmp_path / "none.env")
        == "gemini-4-neon-medium"
    )
    assert (
        OrchestratorConfig.resolve_escalation_model(env_file=env_file)
        == "gemini-4-neon-high"
    )
    assert (
        OrchestratorConfig.resolve_escalation_model(
            explicit_escalation="cli-esc", env_file=env_file
        )
        == "cli-esc"
    )

    assert OrchestratorConfig.resolve_seed_chapters(env_file=tmp_path / "none.env") == 3
    assert OrchestratorConfig.resolve_seed_chapters(env_file=env_file) == 2
    assert (
        OrchestratorConfig.resolve_seed_chapters(
            explicit_seed_chapters=0, env_file=env_file
        )
        == 0
    )

    f5h, fwk, wait = OrchestratorConfig.resolve_quota_settings(env_file=env_file)
    assert f5h == 0.15
    assert fwk == 0.05
    assert wait is False


def test_resolve_model_for_phase_tiered_routing():
    g = "gemini-4-neon-high"
    e = "gemini-4-neon-medium"
    t = "gemini-4-hydrogen-medium"

    assert (
        resolve_model_for_phase(
            "profile_repair", global_model=g, translation_model=t, escalation_model=e
        )
        == g
    )
    assert (
        resolve_model_for_phase(
            "metadata_translation",
            global_model=g,
            translation_model=t,
            escalation_model=e,
        )
        == e
    )
    assert (
        resolve_model_for_phase(
            "chapter_translation",
            global_model=g,
            translation_model=t,
            escalation_model=e,
            chapter_id=1,
            attempt=1,
            seed_chapters=3,
        )
        == e
    )
    assert (
        resolve_model_for_phase(
            "chapter_translation",
            global_model=g,
            translation_model=t,
            escalation_model=e,
            chapter_id=3,
            attempt=1,
            seed_chapters=3,
        )
        == e
    )
    assert (
        resolve_model_for_phase(
            "chapter_translation",
            global_model=g,
            translation_model=t,
            escalation_model=e,
            chapter_id=4,
            attempt=1,
            seed_chapters=3,
        )
        == t
    )
    assert (
        resolve_model_for_phase(
            "chapter_translation",
            global_model=g,
            translation_model=t,
            escalation_model=e,
            chapter_id=10,
            attempt=2,
            seed_chapters=3,
        )
        == e
    )
    assert (
        resolve_model_for_phase(
            "chapter_translation",
            global_model=g,
            translation_model=t,
            escalation_model=e,
            chapter_id=1,
            attempt=1,
            seed_chapters=0,
        )
        == t
    )


def test_resolve_fallback_model_and_phase_routing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.delenv("DICH_TRUYEN_FALLBACK_MODEL", raising=False)
    missing_env = tmp_path / "missing.env"

    # Default resolves to claude-sonnet-5-5-medium (non-explicit)
    assert OrchestratorConfig.resolve_fallback_model(env_file=missing_env) == (
        "claude-sonnet-5-5-medium",
        False,
    )

    # Explicit disable via "none"/"off"/"false"/"0" returns (None, False)
    for disabled in ("none", "OFF", "false", "0"):
        assert OrchestratorConfig.resolve_fallback_model(
            explicit_fallback=disabled, env_file=missing_env
        ) == (None, False)

    # Env file and explicit CLI precedence
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DICH_TRUYEN_FALLBACK_MODEL=claude-opus-5-5-medium\n", encoding="utf-8"
    )
    assert OrchestratorConfig.resolve_fallback_model(env_file=env_file) == (
        "claude-opus-5-5-medium",
        True,
    )
    assert OrchestratorConfig.resolve_fallback_model(
        explicit_fallback="gpt-oss-120b-medium", env_file=env_file
    ) == ("gpt-oss-120b-medium", True)

    # Phase routing: Attempt 1 -> translation, Attempt 2 -> escalation, Attempt 3 or force_fallback -> fallback
    g, e, t, fb = (
        "gemini-4-neon-high",
        "gemini-4-neon-medium",
        "gemini-4-hydrogen-medium",
        "claude-sonnet-5-5-medium",
    )
    assert (
        resolve_model_for_phase(
            "chapter_translation",
            global_model=g,
            translation_model=t,
            escalation_model=e,
            fallback_model=fb,
            chapter_id=10,
            attempt=2,
        )
        == e
    )
    assert (
        resolve_model_for_phase(
            "chapter_translation",
            global_model=g,
            translation_model=t,
            escalation_model=e,
            fallback_model=fb,
            chapter_id=10,
            attempt=3,
        )
        == fb
    )
    assert (
        resolve_model_for_phase(
            "chapter_translation",
            global_model=g,
            translation_model=t,
            escalation_model=e,
            fallback_model=fb,
            chapter_id=10,
            attempt=2,
            force_fallback=True,
        )
        == fb
    )
    # promote_failed final retry prefers global_model (e.g. gemini-4-neon-high) over 3p fallback
    assert (
        resolve_model_for_phase(
            "chapter_translation",
            global_model=g,
            translation_model=t,
            escalation_model=e,
            fallback_model=fb,
            chapter_id=10,
            attempt=3,
            prefer_global_on_final_retry=True,
        )
        == g
    )
    # force_fallback (recitation block) still takes precedence over prefer_global_on_final_retry
    assert (
        resolve_model_for_phase(
            "chapter_translation",
            global_model=g,
            translation_model=t,
            escalation_model=e,
            fallback_model=fb,
            chapter_id=10,
            attempt=3,
            force_fallback=True,
            prefer_global_on_final_retry=True,
        )
        == fb
    )
