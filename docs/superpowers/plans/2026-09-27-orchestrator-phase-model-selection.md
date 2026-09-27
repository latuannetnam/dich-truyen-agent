# Orchestrator Phase Model Selection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enable configurable model selection per orchestrator phase via `.env` (defaulting to `gemini-3.8-flash-high` for `init-book`/`crawl` and `gemini-3.8-flash-medium` for translation), with cascading precedence: CLI flags > OS environment variables > `.env` file > built-in defaults.

**Architecture:** Add `OrchestratorConfig.resolve_models` in `models.py` following the established `resolve_batch_size` cascade pattern. Route models in `runners/base.py` (`resolve_model_for_phase`) and `graph.py` so that chapter translation uses `translation_model` while metadata translation and profile repair use `global_model`. Wire through `cli.py` and document in `.env`/`.env.example`.

**Tech Stack:** Python 3.13, Pydantic, pytest, ruff, Git.

---

## File Structure

- **Modified Files:**
  - `src/dich_truyen_agent/orchestrator/models.py`: Implement `resolve_models` classmethod.
  - `src/dich_truyen_agent/orchestrator/runners/base.py`: Ensure `resolve_model_for_phase` covers all phases (`metadata_translation`, `profile_repair`, `chapter_translation`).
  - `src/dich_truyen_agent/orchestrator/graph.py`: Wire `resolve_model_for_phase` into `profile_repair_node`.
  - `src/dich_truyen_agent/cli.py`: Resolve models via `OrchestratorConfig.resolve_models` before constructing `OrchestratorConfig`.
  - `.env` & `.env.example`: Add `DICH_TRUYEN_GLOBAL_MODEL` and `DICH_TRUYEN_TRANSLATION_MODEL`.

- **Test Files:**
  - `tests/test_model_resolution.py`: Comprehensive unit tests for precedence resolution and phase routing.

---

### Task 1: Write Unit Tests for Model Resolution & Phase Routing

**Files:**
- Create: `tests/test_model_resolution.py`

- [ ] **Step 1: Write the unit test suite covering all precedence tiers and phase routing**

```python
# tests/test_model_resolution.py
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


def test_resolve_models_env_var_overrides_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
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


def test_resolve_models_cli_overrides_all(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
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

    assert resolve_model_for_phase("chapter_translation", global_model=g, translation_model=t) == t
    assert resolve_model_for_phase("translate", global_model=g, translation_model=t) == t
    assert resolve_model_for_phase("metadata_translation", global_model=g, translation_model=t) == g
    assert resolve_model_for_phase("profile_repair", global_model=g, translation_model=t) == g
    assert resolve_model_for_phase("init_book", global_model=g, translation_model=t) == g
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```powershell
$env:PYTHONUTF8=1; $env:PYTHONPATH="src"; uv run pytest tests/test_model_resolution.py -v
```
Expected: FAIL with `AttributeError: type object 'OrchestratorConfig' has no attribute 'resolve_models'`.

---

### Task 2: Implement `OrchestratorConfig.resolve_models` in `models.py`

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/models.py`

- [ ] **Step 1: Implement `resolve_models` method**

Add to `OrchestratorConfig` in `src/dich_truyen_agent/orchestrator/models.py`:
```python
    @classmethod
    def resolve_models(
        cls,
        explicit_global: str | None = None,
        explicit_translation: str | None = None,
        env_file: Path | None = None,
    ) -> tuple[str, str]:
        """Resolve (global_model, translation_model) with cascade precedence:
        CLI explicit -> OS environment variable -> .env file -> fallback defaults.
        """
        resolved_global = "gemini-3.8-flash-high"
        resolved_translation = "gemini-3.8-flash-medium"

        if env_file and env_file.is_file():
            try:
                for line in env_file.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("#") or not line:
                        continue
                    if line.startswith("DICH_TRUYEN_GLOBAL_MODEL="):
                        val = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if val:
                            resolved_global = val
                    elif line.startswith("DICH_TRUYEN_TRANSLATION_MODEL="):
                        val = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if val:
                            resolved_translation = val
            except Exception:
                pass

        env_g = os.environ.get("DICH_TRUYEN_GLOBAL_MODEL")
        if env_g and env_g.strip():
            resolved_global = env_g.strip()

        env_t = os.environ.get("DICH_TRUYEN_TRANSLATION_MODEL")
        if env_t and env_t.strip():
            resolved_translation = env_t.strip()

        if explicit_global is not None and explicit_global.strip():
            resolved_global = explicit_global.strip()

        if explicit_translation is not None and explicit_translation.strip():
            resolved_translation = explicit_translation.strip()

        return resolved_global, resolved_translation
```

- [ ] **Step 2: Run tests to verify they pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:PYTHONPATH="src"; uv run pytest tests/test_model_resolution.py -v
```
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add src/dich_truyen_agent/orchestrator/models.py tests/test_model_resolution.py
git commit -m "feat(orchestrator): add resolve_models with cascade precedence in OrchestratorConfig"
```

---

### Task 3: Complete Phase Routing in `runners/base.py` and `graph.py`

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/runners/base.py`
- Modify: `src/dich_truyen_agent/orchestrator/graph.py`

- [ ] **Step 1: Verify `resolve_model_for_phase` in `base.py`**
Ensure docstring and routing clearly specify:
```python
def resolve_model_for_phase(
    phase: str,
    *,
    global_model: str | None,
    translation_model: str | None,
) -> str | None:
    """Resolve the effective model slug for a given orchestrator phase.

    Global model applies to metadata, profile repair, and crawl.
    Translation override changes chapter translation only.
    """
    if phase in ("translate", "chapter_translation"):
        return translation_model if translation_model is not None else global_model
    return global_model
```

- [ ] **Step 2: Update `profile_repair_node` in `graph.py`**
In `src/dich_truyen_agent/orchestrator/graph.py`:
Change:
```python
model = config.global_model if config else None
```
To:
```python
model = (
    resolve_model_for_phase(
        "profile_repair",
        global_model=config.global_model,
        translation_model=config.translation_model,
    )
    if config
    else None
)
```

- [ ] **Step 3: Run existing orchestrator unit tests to verify no regressions**

Run:
```powershell
$env:PYTHONUTF8=1; $env:PYTHONPATH="src"; uv run pytest tests/test_orchestrator*.py -v
```
Expected: PASS.

- [ ] **Step 4: Commit**

```bash
git add src/dich_truyen_agent/orchestrator/runners/base.py src/dich_truyen_agent/orchestrator/graph.py
git commit -m "feat(orchestrator): ensure profile_repair uses resolve_model_for_phase"
```

---

### Task 4: Connect Model Resolution into `cli.py`

**Files:**
- Modify: `src/dich_truyen_agent/cli.py`

- [ ] **Step 1: Wire `OrchestratorConfig.resolve_models` before building `OrchestratorConfig`**
In `src/dich_truyen_agent/cli.py`:
Find:
```python
global_model=args.agy_model,
translation_model=args.agy_translation_model,
```
Update to:
```python
resolved_global, resolved_translation = OrchestratorConfig.resolve_models(
    explicit_global=args.agy_model,
    explicit_translation=args.agy_translation_model,
    env_file=PROJECT_ROOT / ".env",
)
...
global_model=resolved_global,
translation_model=resolved_translation,
```

- [ ] **Step 2: Run CLI tests to verify integration**

Run:
```powershell
$env:PYTHONUTF8=1; $env:PYTHONPATH="src"; uv run pytest tests/test_cli*.py tests/test_model_resolution.py -v
```
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add src/dich_truyen_agent/cli.py
git commit -m "feat(cli): resolve global and translation models from .env in orchestrator CLI"
```

---

### Task 5: Update `.env` and `.env.example`

**Files:**
- Modify: `.env`
- Modify: `.env.example`

- [ ] **Step 1: Add model variables to `.env`**

Add to `.env`:
```bash
# Model selection for orchestration phases
# Default global model for init-book metadata translation and crawler profile repair
DICH_TRUYEN_GLOBAL_MODEL=gemini-3.8-flash-high

# Default model for chapter translation
DICH_TRUYEN_TRANSLATION_MODEL=gemini-3.8-flash-medium
```

- [ ] **Step 2: Add model variables to `.env.example`**

Add to `.env.example`:
```bash
# Model selection for orchestration phases
# Default global model for init-book metadata translation and crawler profile repair
DICH_TRUYEN_GLOBAL_MODEL=gemini-3.8-flash-high

# Default model for chapter translation
DICH_TRUYEN_TRANSLATION_MODEL=gemini-3.8-flash-medium
```

- [ ] **Step 3: Commit**

```bash
git add .env .env.example
git commit -m "docs(env): add DICH_TRUYEN_GLOBAL_MODEL and DICH_TRUYEN_TRANSLATION_MODEL to .env and .env.example"
```

---

### Task 6: Full Verification & Integration Test

**Files:**
- Run full pytest suite and ruff checks.

- [ ] **Step 1: Run linter and formatting checks**

Run:
```powershell
$env:PYTHONUTF8=1; uv run ruff check src tests
$env:PYTHONUTF8=1; uv run ruff format --check src tests
```
Expected: All checks pass.

- [ ] **Step 2: Run full test suite**

Run:
```powershell
$env:PYTHONUTF8=1; $env:PYTHONPATH="src;."; uv run pytest -q
```
Expected: All tests pass.
