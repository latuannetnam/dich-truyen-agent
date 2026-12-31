from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from tools.sync_harness_adapters import check_version_sync

_CAL_RELPATH = "templates/calibration/test-cal.json"


def _write_calibration(root: Path, relpath: str = _CAL_RELPATH) -> str:
    body = {"schema": "test-v1", "anchors": {"a": 1}}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"))
    digest = sha256(raw.encode("utf-8")).hexdigest()
    target = root / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({**body, "digest": digest}), encoding="utf-8")
    return digest


def _seed_version_tree(
    root: Path,
    *,
    py_ver: str = "2.13.0",
    minor: str = "2.13",
    engine: str = "auto",
    profile: str = "easy",
    cal_relpath: str = _CAL_RELPATH,
) -> str:
    digest = _write_calibration(root, cal_relpath)
    (root / "src" / "dich_truyen_agent" / "orchestrator").mkdir(
        parents=True, exist_ok=True
    )
    (root / "docs" / "runbooks").mkdir(parents=True, exist_ok=True)
    (root / ".harness" / "source" / "guides").mkdir(parents=True, exist_ok=True)
    (root / ".harness" / "source" / "skills").mkdir(parents=True, exist_ok=True)

    (root / "pyproject.toml").write_text(
        f'[project]\nname = "dich-truyen-agent"\nversion = "{py_ver}"\n',
        encoding="utf-8",
    )
    (root / "src" / "dich_truyen_agent" / "__init__.py").write_text(
        f'__version__ = "{py_ver}"\n',
        encoding="utf-8",
    )
    (root / "src" / "dich_truyen_agent" / "orchestrator" / "models.py").write_text(
        f'DEFAULT_ENGINE = "{engine}"\nDEFAULT_QUALITY_PROFILE = "{profile}"\n',
        encoding="utf-8",
    )
    (root / "src" / "dich_truyen_agent" / "orchestrator" / "calibration.py").write_text(
        f'BUNDLED_DEFAULT_CALIBRATION_RELPATH = "{cal_relpath}"\n'
        f'BUNDLED_DEFAULT_CALIBRATION_DIGEST = "{digest}"\n',
        encoding="utf-8",
    )
    (root / "ARCHITECTURE.md").write_text(
        f"This document describes **Translation Orchestration Architecture v{minor}**.\n\n"
        f"- **v{minor} - test release:** notes.\n"
        f"Calibration: `{cal_relpath}` (`{digest}`).\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text(
        f"# Dich Truyen Agent (v{py_ver})\n\n"
        f"[ARCHITECTURE.md](ARCHITECTURE.md) (`v{minor}` / `ADR-0001..ADR-0013`)\n"
        f"Use `--engine {engine}` and `--hybrid-quality-profile {profile}`.\n"
        f"# DICH_TRUYEN_DIFFICULTY_CALIBRATION={cal_relpath}\n"
        f"# DICH_TRUYEN_DIFFICULTY_DIGEST={digest}\n",
        encoding="utf-8",
    )
    (root / "docs" / "runbooks" / "v212-easy-hybrid-and-auto-operations.md").write_text(
        f"# Runbook v{minor}\n"
        f"Default `--engine {engine}` and `--hybrid-quality-profile {profile}`.\n"
        f"DICH_TRUYEN_DIFFICULTY_CALIBRATION={cal_relpath}\n"
        f"DICH_TRUYEN_DIFFICULTY_DIGEST={digest}\n",
        encoding="utf-8",
    )
    (root / ".env.example").write_text(
        f"# DICH_TRUYEN_ENGINE={engine}\n"
        f"# DICH_TRUYEN_HYBRID_QUALITY_PROFILE={profile}\n"
        f"# DICH_TRUYEN_DIFFICULTY_CALIBRATION={cal_relpath}\n"
        f"# DICH_TRUYEN_DIFFICULTY_DIGEST={digest}\n",
        encoding="utf-8",
    )
    guide_text = (
        f"- **Design references:** [ARCHITECTURE.md](ARCHITECTURE.md) (`v{minor}` / `ADR-0001..ADR-0013`).\n"
        f"- `--engine`: default **`{engine}`**, `--hybrid-quality-profile`: default **`{profile}`**.\n"
        f"- Calibration: `{cal_relpath}`.\n"
    )
    (root / ".harness" / "source" / "guides" / "shared-main-agent.md").write_text(
        guide_text, encoding="utf-8"
    )
    (root / "AGENTS.md").write_text(guide_text, encoding="utf-8")
    (root / "CLAUDE.md").write_text(guide_text, encoding="utf-8")
    (root / ".harness" / "source" / "skills" / "orchestrate-book.md").write_text(
        f"- `--engine`: (default `{engine}`, uses `{cal_relpath}`)\n"
        f"- `--hybrid-quality-profile`: (default `{profile}`)\n",
        encoding="utf-8",
    )
    return digest


def test_repo_version_sync_passes() -> None:
    assert check_version_sync() == []


def test_check_version_sync_detects_pyproject_drift(tmp_path: Path) -> None:
    _seed_version_tree(tmp_path, py_ver="2.13.0", minor="2.13")
    assert check_version_sync(tmp_path) == []

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "dich-truyen-agent"\nversion = "2.99.0"\n',
        encoding="utf-8",
    )
    errors = check_version_sync(tmp_path)
    assert errors
    for marker in (
        "__init__.py",
        "ARCHITECTURE.md",
        "README.md",
        "v212-easy-hybrid-and-auto-operations.md",
        "shared-main-agent.md",
        "AGENTS.md",
        "CLAUDE.md",
    ):
        assert any(marker in e for e in errors), f"expected {marker} in {errors}"


def test_check_version_sync_detects_default_engine_and_profile_drift(
    tmp_path: Path,
) -> None:
    _seed_version_tree(tmp_path)
    (tmp_path / "src" / "dich_truyen_agent" / "orchestrator" / "models.py").write_text(
        'DEFAULT_ENGINE = "hybrid"\nDEFAULT_QUALITY_PROFILE = "balanced"\n',
        encoding="utf-8",
    )
    errors = check_version_sync(tmp_path)
    for marker in (
        "README.md",
        ".env.example",
        "v212-easy-hybrid-and-auto-operations.md",
        "shared-main-agent.md",
        "orchestrate-book.md",
    ):
        assert any(marker in e for e in errors), f"expected {marker} in {errors}"


def test_check_version_sync_detects_calibration_tamper_and_env_override_drift(
    tmp_path: Path,
) -> None:
    _seed_version_tree(tmp_path)
    cal_file = tmp_path / _CAL_RELPATH
    tampered = json.loads(cal_file.read_text(encoding="utf-8"))
    tampered["anchors"]["a"] = 999
    cal_file.write_text(json.dumps(tampered), encoding="utf-8")

    errors = check_version_sync(tmp_path)
    assert any("calibration digest mismatch" in e for e in errors)

    # Restore valid calibration, then introduce a stale uncommented .env.example override.
    _write_calibration(tmp_path)
    env_example = tmp_path / ".env.example"
    env_example.write_text(
        env_example.read_text(encoding="utf-8")
        + "DICH_TRUYEN_DIFFICULTY_CALIBRATION=templates/calibration/old.json\n"
        + "DICH_TRUYEN_DIFFICULTY_DIGEST=deadbeef\n",
        encoding="utf-8",
    )
    errors = check_version_sync(tmp_path)
    assert any("uncommented DICH_TRUYEN_DIFFICULTY_CALIBRATION" in e for e in errors)
    assert any("uncommented DICH_TRUYEN_DIFFICULTY_DIGEST" in e for e in errors)
