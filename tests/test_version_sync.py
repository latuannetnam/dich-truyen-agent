from __future__ import annotations

from pathlib import Path

from tools.sync_harness_adapters import check_version_sync


def _seed_version_tree(
    root: Path, *, py_ver: str = "2.11.0", minor: str = "2.11"
) -> None:
    (root / "src" / "dich_truyen_agent").mkdir(parents=True, exist_ok=True)
    (root / ".harness" / "source" / "guides").mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "dich-truyen-agent"\nversion = "{py_ver}"\n',
        encoding="utf-8",
    )
    (root / "src" / "dich_truyen_agent" / "__init__.py").write_text(
        f'__version__ = "{py_ver}"\n',
        encoding="utf-8",
    )
    (root / "ARCHITECTURE.md").write_text(
        f"This document describes **Translation Orchestration Architecture v{minor}**.\n\n"
        f"- **v{minor} - test release:** notes.\n",
        encoding="utf-8",
    )
    (root / ".harness" / "source" / "guides" / "shared-main-agent.md").write_text(
        f"- **Design references:** [ARCHITECTURE.md](ARCHITECTURE.md) (`v{minor}` / `ADR-0001..ADR-0012`).\n",
        encoding="utf-8",
    )
    (root / "AGENTS.md").write_text(
        f"Reference (`v{minor}` / `ADR-0001..ADR-0012`).\n",
        encoding="utf-8",
    )
    (root / "CLAUDE.md").write_text(
        f"Reference (`v{minor}` / `ADR-0001..ADR-0012`).\n",
        encoding="utf-8",
    )


def test_repo_version_sync_passes() -> None:
    assert check_version_sync() == []


def test_check_version_sync_detects_pyproject_drift(tmp_path: Path) -> None:
    _seed_version_tree(tmp_path, py_ver="2.11.0", minor="2.11")
    assert check_version_sync(tmp_path) == []

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "dich-truyen-agent"\nversion = "2.99.0"\n',
        encoding="utf-8",
    )
    errors = check_version_sync(tmp_path)
    assert errors
    assert any("ARCHITECTURE.md" in e for e in errors)
    assert any("__init__.py" in e for e in errors)
    assert any("shared-main-agent.md" in e for e in errors)
    assert any("AGENTS.md" in e for e in errors)
    assert any("CLAUDE.md" in e for e in errors)
