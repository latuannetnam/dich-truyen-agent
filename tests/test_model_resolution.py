from pathlib import Path
import pytest
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.runners import resolve_model_for_phase


def test_resolve_models_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("DICH_TRUYEN_GLOBAL_MODEL", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_TRANSLATION_MODEL", raising=False)
    non_existent_env = tmp_path / "non_existent.env"

    g_model, t_model = OrchestratorConfig.resolve_models(env_file=non_existent_env)
    assert g_model == "gemini-3.8-flash-high"
    assert t_model == "gemini-3.8-flash-medium"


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
    g = "gemini-3.8-flash-high"
    t = "gemini-3.8-flash-medium"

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
