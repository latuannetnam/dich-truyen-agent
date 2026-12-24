# Hybrid llama-server Architecture (v2.11) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a reversible hybrid translation engine (`--engine <agy|hybrid>`, switchable even across pause/`--resume`) combining `llama-server` (`Gemma-4-26B-A4B QAT-UD-Q4_K_XL` + MTP on SSD) for bulk/chunked chapters with `agy` for seed chapters, `jieba`-prefiltered Pre-Window Glossary Mining, and per-chunk fallback escalation, while bumping and auto-verifying project version `2.11.0`.

**Architecture:** All domain artifacts (`state.yaml`, `chapters.yaml`, `translations/`, `glossary.yaml`, `reports/`) remain identical across `agy` and `hybrid` modes. A standalone loopback-only runner (`orchestrator/runners/llama_server.py`) manages Attach-or-Spawn `llama-server` lifecycle and single-shot/repair/glossary completions; `hybrid_quality.py` provides dialogue-safe balanced semantic chunking, per-chunk gates, and a deterministic glossary adherence gate; `hybrid_glossary.py` runs `jieba` POS + suffix n-gram pre-filtering and warm-session `agy` mining with a rejected-candidate stop-list; `hybrid.py` orchestrates routing, the 4-step failure ladder, circuit breaker, 5h quota deferral, and telemetry while leaving `--engine agy` untouched.

**Tech Stack:** Python 3.13+, `pydantic>=2.13`, `pyyaml>=6.0`, `httpx>=0.28`, `jieba>=0.42.1`, `langgraph>=1.2.12`, `llama-server` (`b13689`, CUDA 12.4) + `gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf` + `mtp-gemma-4-26B-A4B-it.gguf`, Antigravity CLI (`agy` stream-json), `pytest>=9`, `ruff>=0.15`.

**Spec:** `docs/superpowers/specs/2026-12-24-hybrid-llama-server-architecture-design.md`

---

## File Structure

- Modify: `pyproject.toml` — bump `version = "2.11.0"` and add `"jieba>=0.42.1,<1"` dependency.
- Modify: `uv.lock` — regenerated via `uv lock` (requires network access during Task 1).
- Modify: `src/dich_truyen_agent/__init__.py` — bump `__version__ = "2.11.0"`.
- Modify: `ARCHITECTURE.md` — bump header to `v2.11`, prepend `pyproject.toml` and `src/dich_truyen_agent/__init__.py` to `Versioned changes must update:`, add `v2.11` bullet, append `ADR-0012`.
- Modify: `.harness/source/guides/shared-main-agent.md` — update references to `v2.11` / `ADR-0001..ADR-0012`, document `--engine <agy|hybrid>` and `--resume --engine`, list `hybrid.py` / `llama_server.py` ownership.
- Regenerate via `tools/sync_harness_adapters.py`: `AGENTS.md`, `CLAUDE.md`, and generated adapters.
- Modify: `.env.example` — add commented examples for `DICH_TRUYEN_ENGINE`, `DICH_TRUYEN_LLAMA_*`, and `DICH_TRUYEN_HYBRID_*`.
- Modify: `tools/sync_harness_adapters.py` — add `check_version_sync(root: Path = ROOT) -> list[str]` using `tomllib` and invoke it inside `check_outputs()`.
- Modify: `src/dich_truyen_agent/orchestrator/models.py` — add hybrid fields to `OrchestratorConfig` and `RunPolicy` (with `v2.10`-compatible defaults), `resolve_hybrid_settings()`, and `RunSummary.hybrid_summary`.
- Create: `src/dich_truyen_agent/orchestrator/runners/llama_server.py` — `validate_loopback_url`, `LlamaServerError`, `LlamaServerUnavailableError`, `LlamaServerCrashError`, `LocalCompletionResult`, `LlamaServerManager` (Attach-or-Spawn, `atexit`, `stop()`, `restart()`), and `LlamaServerRunner` (`translate_text`, `repair_lines`, `extract_glossary_local`) sharing style/craft source with `.harness/source/agents/translator.md`.
- Create: `src/dich_truyen_agent/orchestrator/hybrid_quality.py` — `split_chapter_into_semantic_chunks` (dialogue-safe `“ ”` / `「 」` / `『 』`), `strip_duplicate_continuation_header`, `GlossaryAdherenceResult`, `check_glossary_adherence`, `ChunkVerificationResult`, `verify_chunk_translation`, `record_adherence_warning`, `load_adherence_warnings`.
- Modify: `src/dich_truyen_agent/qa.py` — read optional `reports/glossary-adherence-warnings.yaml` and emit `QAFinding(finding_type=QAFindingType.GLOSSARY, severity="warning")` without altering behavior on legacy workspaces lacking that file.
- Create: `src/dich_truyen_agent/orchestrator/hybrid_glossary.py` — `GlossaryCandidate`, `load_rejected_candidates`, `append_rejected_candidates`, `extract_window_glossary_candidates` (`jieba.posseg` `nr/ns/nz/nt` + suffix regex − glossary − stop-list, freq `>= 2` or suffix match, `<= 3` snippets `±40` chars), `load_mined_windows`, `record_mined_window`, and `PreWindowGlossaryMiner` (warm `AgyStreamSession` `gemini-4-hydrogen-medium`, rotates at `120k`, `<= 150` candidates/turn, staging YAML output, immutable existing terms).
- Create: `src/dich_truyen_agent/orchestrator/hybrid.py` — `HybridTranslationPipeline`: routing matrix (`hybrid_max_local_cjk=0` unlimited default), 4-step per-chunk failure ladder (local → 1-turn surgical repair when `length_ratio_ok` and `<= 15` bad lines → lazy warm `AgyStreamSession` `ag_translator` `hydrogen` chunk retranslation via staging file → full-chapter `agy` retry ladder), circuit breaker (restart once; 3 consecutive crashes → `status="paused"`, `exit_code=2`, `error_code="llama_server_repeated_crash"`), 5h quota deferral (keep translating pre-mined local chapters; release VRAM before sleep/pause), telemetry (`hybrid_summary`, `hybrid-chapters.jsonl`, `invocations` with `backend: "llama_server"`).
- Modify: `src/dich_truyen_agent/orchestrator/graph.py` — route `translate_node` to `HybridTranslationPipeline` when `config.engine == "hybrid"`, leaving `--engine agy` 100% unchanged.
- Modify: `src/dich_truyen_agent/orchestrator/orchestrator.py` — extend `BookOrchestrator.resume(..., engine_override=None, hybrid_overrides=None)`, persist updated `run_policy`, fallback `.env` for `llama_bin`/`llama_model`/`llama_mtp_model` on `agy -> hybrid` switch, append `hybrid_summary["engine_switches"]`, skip `agy` model preflight when `engine == "hybrid"` and `hybrid_glossary_mode in ("local", "off")`.
- Modify: `src/dich_truyen_agent/cli.py` — add the 13 CLI flags (`--engine`, `--llama-*`, `--hybrid-*`), allow them with `--resume`, wire `engine_override` and `hybrid_overrides` into `orchestrator.resume(...)`.
- Create: `tests/test_version_sync.py` — verify version sync check passes on repo and catches mismatches.
- Modify: `tests/test_orchestrator_models.py` — update package version assertion to `2.11.0` and add hybrid config/policy tests.
- Create: `tests/test_llama_server_runner.py` — offline tests for loopback guard, Attach-or-Spawn lifecycle, and `LlamaServerRunner` methods via `httpx.MockTransport` and fake `Popen`.
- Create: `tests/test_hybrid_orchestrator.py` — offline tests for chunker, adherence gate, `jieba` pre-filter, mining, failure ladder, circuit breaker, 5h quota deferral, telemetry, and bidirectional pause/resume engine switching.

**Note on Windows PowerShell:** Run every CLI command with:
```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
```

---

### Task 1: Bump Version to `2.11.0`, Add `jieba`, ADR-0012 & Automated Version Sync Check

**Files:**
- Modify: `pyproject.toml`
- Modify: `uv.lock`
- Modify: `src/dich_truyen_agent/__init__.py`
- Modify: `ARCHITECTURE.md`
- Modify: `.harness/source/guides/shared-main-agent.md`
- Modify: `.env.example`
- Modify: `tools/sync_harness_adapters.py`
- Create: `tests/test_version_sync.py`
- Modify: `tests/test_orchestrator_models.py:170-185`

- [ ] **Step 1: Write failing `tests/test_version_sync.py` and update `tests/test_orchestrator_models.py`**

Create `tests/test_version_sync.py`:

```python
from __future__ import annotations

from pathlib import Path

from tools.sync_harness_adapters import check_version_sync


def _seed_version_tree(root: Path, *, py_ver: str = "2.11.0", minor: str = "2.11") -> None:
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
```

In `tests/test_orchestrator_models.py`, update lines 174–175:

```python
    assert dich_truyen_agent.__version__ == "2.11.0"
    assert CrawlSettings().user_agent == "dich-truyen-agent/2.11.0"
```

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_version_sync.py tests/test_orchestrator_models.py::test_package_version_and_quota_validation -v
```
Expected: FAIL (`ImportError: cannot import name 'check_version_sync'` and version `2.10.0 != 2.11.0`).

- [ ] **Step 3: Add `check_version_sync` to `tools/sync_harness_adapters.py`**

Add `import tomllib` at the top of `tools/sync_harness_adapters.py`, add the helper right before `check_outputs()`, and call it inside `check_outputs()`:

```python
def check_version_sync(root: Path = ROOT) -> list[str]:
    """Verify MAJOR.MINOR (and package __version__) match across project metadata and docs."""
    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.is_file():
        return [f"missing: {pyproject_path.name}"]

    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    version = str((data.get("project") or {}).get("version") or "").strip()
    parts = version.split(".")
    if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return [f"invalid project.version in pyproject.toml: {version!r}"]
    major_minor = f"{parts[0]}.{parts[1]}"
    tag = f"v{major_minor}"

    errors: list[str] = []

    init_path = root / "src" / "dich_truyen_agent" / "__init__.py"
    if not init_path.is_file():
        errors.append("missing: src/dich_truyen_agent/__init__.py")
    elif f'__version__ = "{version}"' not in init_path.read_text(encoding="utf-8"):
        errors.append(
            f"version mismatch: src/dich_truyen_agent/__init__.py does not contain __version__ = \"{version}\""
        )

    arch_path = root / "ARCHITECTURE.md"
    if not arch_path.is_file():
        errors.append("missing: ARCHITECTURE.md")
    else:
        arch_text = arch_path.read_text(encoding="utf-8")
        expected_header = f"Translation Orchestration Architecture {tag}"
        expected_bullet = f"- **{tag} -"
        if expected_header not in arch_text:
            errors.append(
                f"version mismatch: ARCHITECTURE.md missing {expected_header!r}"
            )
        if expected_bullet not in arch_text:
            errors.append(
                f"version mismatch: ARCHITECTURE.md missing bullet {expected_bullet!r}"
            )

    shared_path = root / ".harness" / "source" / "guides" / "shared-main-agent.md"
    if not shared_path.is_file():
        errors.append("missing: .harness/source/guides/shared-main-agent.md")
    elif f"(`{tag}` / " not in shared_path.read_text(encoding="utf-8"):
        errors.append(
            f"version mismatch: .harness/source/guides/shared-main-agent.md missing (`{tag}` / "
        )

    for guide_name in ("AGENTS.md", "CLAUDE.md"):
        guide_path = root / guide_name
        if not guide_path.is_file():
            errors.append(f"missing: {guide_name}")
        elif f"(`{tag}` / " not in guide_path.read_text(encoding="utf-8"):
            errors.append(f"version mismatch: {guide_name} missing (`{tag}` / ")

    return errors
```

And inside `check_outputs(rendered)`:

```python
    version_errors = check_version_sync()
    if stale or obsolete or version_errors:
        print("Generated adapters or version metadata are out of date:")
        for entry in stale + obsolete + version_errors:
            print(f"- {entry}")
        return 1
    print("all generated adapters and version metadata are current")
    return 0
```

- [ ] **Step 4: Bump `pyproject.toml`, add `jieba`, update `__init__.py`, `.env.example`, `ARCHITECTURE.md`, and `shared-main-agent.md`**

Update `pyproject.toml`:
```toml
version = "2.11.0"
```
and add to `[project].dependencies`:
```toml
    "jieba>=0.42.1,<1",
```

Update `src/dich_truyen_agent/__init__.py`:
```python
"""Deterministic helpers for the Dich Truyen Agent workflow."""

__version__ = "2.11.0"
```

Append to `.env.example`:
```env
# Optional hybrid engine settings (loopback-only llama-server + agy)
# DICH_TRUYEN_ENGINE=agy
# DICH_TRUYEN_LLAMA_URL=http://127.0.0.1:1235
# DICH_TRUYEN_LLAMA_BIN=%USERPROFILE%\.local\llama-server\bin\llama-server.exe
# DICH_TRUYEN_LLAMA_MODEL=%USERPROFILE%\.local\llama-server\models\gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf
# DICH_TRUYEN_LLAMA_MTP_MODEL=%USERPROFILE%\.local\llama-server\models\mtp-gemma-4-26B-A4B-it.gguf
# DICH_TRUYEN_LLAMA_N_CPU_MOE=13
# DICH_TRUYEN_LLAMA_AUTOSTART=true
# DICH_TRUYEN_HYBRID_CHUNK_THRESHOLD=6500
# DICH_TRUYEN_HYBRID_CHUNK_TARGET=4000
# DICH_TRUYEN_HYBRID_MAX_LOCAL_CJK=0
# DICH_TRUYEN_HYBRID_GLOSSARY_MODE=agy
# DICH_TRUYEN_HYBRID_GLOSSARY_WINDOW_CHAPTERS=10
# DICH_TRUYEN_HYBRID_GLOSSARY_BATCH_CANDIDATES=150
```

Update `ARCHITECTURE.md`:
- Change `**Translation Orchestration Architecture v2.10**` → `**Translation Orchestration Architecture v2.11**`.
- Add bullet under `Current versions:` after `- **v2.10 - ...**`:
  ```markdown
  - **v2.11 - Hybrid `agy` + loopback `llama-server` engine, dialogue-safe chunking & pre-filter glossary mining:**
    Adds opt-in `--engine hybrid` (default `agy` unchanged) switchable bidirectionally
    even across pause/`--resume` with `engine_switches` audit records; adds
    `orchestrator/runners/llama_server.py` (loopback-only Attach-or-Spawn manager
    for `llama-server` + `Gemma-4-26B-A4B QAT-UD-Q4_K_XL` + MTP), `orchestrator/hybrid_quality.py`
    (dialogue-safe balanced semantic chunking with no default upper cap plus deterministic
    glossary adherence gate), `orchestrator/hybrid_glossary.py` (`jieba` POS + suffix
    n-gram pre-filtering with rejected-candidate stop-list and warm-session `agy` mining),
    and `orchestrator/hybrid.py` (4-step failure ladder, 3-crash pause circuit breaker,
    5h quota deferral preserving VRAM release). Enforces `pyproject.toml` / doc / adapter
    version sync inside `tools/sync_harness_adapters.py --check`. See ADR-0012.
  ```
- Update `Versioned changes must update:` so `pyproject.toml` (`version = "X.Y.Z"`) and `src/dich_truyen_agent/__init__.py` (`__version__`) are item #1.
- Append `ADR-0012` at the end of `ARCHITECTURE.md`:
  ```markdown
  ---

  ### ADR-0012: Hybrid `agy` + Loopback `llama-server` Engine, No-Cap Dialogue-Safe Chunking & Version Sync Governance

  - **Status:** Accepted
  - **Date:** 2026-12-24
  - **Architecture version:** v2.11
  - **Design spec:** [2026-12-24-hybrid-llama-server-architecture-design.md](docs/superpowers/specs/2026-12-24-hybrid-llama-server-architecture-design.md)

  #### Context

  Benchmarking on `books/kiem-lai` established that local `Gemma-4-26B-A4B QAT-UD-Q4_K_XL` + MTP on `llama-server b13689` sustains `61.5 tok/s` (`84.5s/ch`, `11.2 GB` VRAM at `16k` ctx) with `7.75` blind score vs `8.45` `agy` baseline. Across all `1,298` chapters of `kiem-lai`, `69.3%` exceed `6,500` CJK characters (`median=8,280`, `max=28,655`), making chunking the primary execution path, while local LLMs emit zero new glossary terms when combined with translation.

  #### Decision

  1. **Opt-in Hybrid Engine & Reversible Pause/Resume Switching:** Add `--engine <agy|hybrid>` (default `agy` preserves `v2.10`) plus `--llama-*` and `--hybrid-*` flags allowed on `--resume`. `BookOrchestrator.resume()` persists updated `run_policy` and logs `hybrid_summary["engine_switches"]`.
  2. **Loopback-Only Local Guardrail Clarification:** Keep cloud external LLM API bans in `check_external_llm.py` intact. Explicitly allow `http://127.0.0.1`, `http://localhost`, and `http://[::1]` connections via `httpx` (`trust_env=False`) exclusively for local `llama-server` when `--engine hybrid` is selected.
  3. **No-Cap Dialogue-Safe Chunking & 4-Step Escalation Ladder:** Route chapters `> 6,500` CJK through balanced semantic chunking (`N = ceil(len/4000)`, never splitting inside open dialogue quotes), `hybrid_max_local_cjk = 0` (no upper cap), deterministic glossary adherence gate, max 1 local surgical repair, lazy warm `AgyStreamSession` (`gemini-4-hydrogen-medium`) single-chunk retranslation, and full-chapter `agy` retry ladder fallback.
  4. **`jieba`-Prefiltered Pre-Window Glossary Mining:** Pre-filter unique `jieba` proper-noun POS (`nr/ns/nz/nt`) and suffix n-grams minus `glossary.yaml` and `glossary-rejected-candidates.yaml`, keeping freq `>= 2` or suffix hits with `<= 3` `±40`-char snippets. Send batches of `<= 150` candidates over `<= 10`-chapter windows to a dedicated warm `gemini-4-hydrogen-medium` mining session; existing glossary terms are immutable.
  5. **Operational Safety & Automated Version Sync:** Treat chapters as atomic (no chunk-level checkpoints); crash/timeout restarts once and `3` consecutive crashes pause (`exit_code=2`, `llama_server_repeated_crash`) without silently falling back to `agy`; during 5h quota floor, keep translating pre-mined local chapters and release VRAM before sleeping. Enforce `pyproject.toml` ↔ `__init__.py` ↔ `ARCHITECTURE.md` ↔ `shared-main-agent.md` ↔ `AGENTS.md`/`CLAUDE.md` sync in `tools/sync_harness_adapters.py --check`.

  #### Consequences

  - Zero regression to `--engine agy` standalone workflows and cloud-API guardrails.
  - Substantial `agy` quota reduction on long novels without compromising chapter atomicity or canonical glossary immutability.
  - Version drift between `pyproject.toml`, docs, and generated adapters fails CI/quality gates immediately.
  ```

Update `.harness/source/guides/shared-main-agent.md`:
- Under `Model Selection & Quota Governance`, add concise bullet for `--engine <agy|hybrid>` (default `agy`; switchable on `--resume`), `--llama-*`, and `--hybrid-*` flags (`--hybrid-max-local-cjk 0`, `--hybrid-glossary-mode <agy|local|off>`, `--hybrid-glossary-window-chapters 10`, `--hybrid-glossary-batch-candidates 150`).
- Under `Architecture and Ownership`:
  - Update design reference line to ``(`v2.11` / `ADR-0001..ADR-0012`)`` and link `docs/superpowers/specs/2026-12-24-hybrid-llama-server-architecture-design.md`.
  - Mention `hybrid.py`, `hybrid_quality.py`, `hybrid_glossary.py`, and `runners/llama_server.py`.

- [ ] **Step 5: Refresh `uv.lock` (requires network), sync adapters, and run tests**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv lock
uv sync --offline
uv run python tools/sync_harness_adapters.py
uv run python tools/sync_harness_adapters.py --check
uv run python -m pytest tests/test_version_sync.py tests/test_orchestrator_models.py -v
```
Expected: `uv lock` resolves `jieba`, `sync_harness_adapters.py --check` prints `all generated adapters and version metadata are current`, pytest passes.

- [ ] **Step 6: Commit**

```powershell
git add pyproject.toml uv.lock src/dich_truyen_agent/__init__.py ARCHITECTURE.md .harness/source/guides/shared-main-agent.md .env.example AGENTS.md CLAUDE.md tools/sync_harness_adapters.py tests/test_version_sync.py tests/test_orchestrator_models.py
git commit -m "chore(v2.11): bump version, add jieba, ADR-0012, and automated version sync check"
```

---

### Task 2: Hybrid Config, `RunPolicy`, `RunSummary.hybrid_summary` & Loopback Guard

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/models.py`
- Create: `src/dich_truyen_agent/orchestrator/runners/llama_server.py` (initial module with `validate_loopback_url` and exception classes)
- Modify: `tests/test_orchestrator_models.py`

- [ ] **Step 1: Write failing tests for hybrid config resolution, validation, and loopback guard**

Append to `tests/test_orchestrator_models.py`:

```python
def test_hybrid_config_defaults_and_backward_compat(tmp_path: Path) -> None:
    from dich_truyen_agent.orchestrator.models import RunPolicy, RunSummary

    cfg = OrchestratorConfig(workspace_root=tmp_path)
    assert cfg.engine == "agy"
    assert cfg.llama_url == "http://127.0.0.1:1235"
    assert cfg.llama_n_cpu_moe == 13
    assert cfg.llama_autostart is True
    assert cfg.hybrid_chunk_threshold_cjk == 6500
    assert cfg.hybrid_chunk_target_cjk == 4000
    assert cfg.hybrid_max_local_cjk == 0
    assert cfg.hybrid_glossary_mode == "agy"
    assert cfg.hybrid_glossary_window_chapters == 10
    assert cfg.hybrid_glossary_batch_candidates == 150

    policy = RunPolicy.from_config(cfg)
    assert policy.engine == "agy"
    assert policy.hybrid_max_local_cjk == 0

    # Legacy v2.10 RunPolicy dict without hybrid keys parses cleanly
    legacy = RunPolicy.model_validate({"scope_limit": 5})
    assert legacy.engine == "agy"
    assert legacy.hybrid_glossary_window_chapters == 10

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
```

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_orchestrator_models.py -k "hybrid or loopback" -v
```
Expected: FAIL (`AttributeError` / `ModuleNotFoundError`).

- [ ] **Step 3: Create initial `src/dich_truyen_agent/orchestrator/runners/llama_server.py` with loopback guard and exceptions**

```python
from __future__ import annotations

from urllib.parse import urlparse


class LlamaServerError(RuntimeError):
    """Base error for local llama-server operations."""


class LlamaServerUnavailableError(LlamaServerError):
    """Raised when llama-server cannot be reached and autostart is disabled or missing binaries."""


class LlamaServerCrashError(LlamaServerError):
    """Raised when llama-server crashes or times out mid-request."""


def validate_loopback_url(base_url: str) -> str:
    """Ensure base_url strictly targets plain HTTP on loopback without credentials."""
    cleaned = base_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme != "http":
        raise ValueError(
            f"llama-server URL must use http:// scheme, got {parsed.scheme!r}"
        )
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("llama-server URL must not include embedded credentials")
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError(
            f"llama-server URL must target loopback (127.0.0.1, localhost, ::1), got {parsed.hostname!r}"
        )
    return cleaned
```

- [ ] **Step 4: Update `src/dich_truyen_agent/orchestrator/models.py`**

Add `from typing import Any, Literal` at the top, add hybrid fields to `OrchestratorConfig`:

```python
    engine: Literal["agy", "hybrid"] = "agy"
    llama_url: str = "http://127.0.0.1:1235"
    llama_bin: str | None = None
    llama_model: str | None = None
    llama_mtp_model: str | None = None
    llama_n_cpu_moe: int = Field(default=13, ge=0)
    llama_autostart: bool = True
    hybrid_chunk_threshold_cjk: int = Field(default=6500, gt=0)
    hybrid_chunk_target_cjk: int = Field(default=4000, gt=0)
    hybrid_max_local_cjk: int = Field(default=0, ge=0)
    hybrid_glossary_mode: Literal["agy", "local", "off"] = "agy"
    hybrid_glossary_window_chapters: int = Field(default=10, gt=0)
    hybrid_glossary_batch_candidates: int = Field(default=150, gt=0)
```

Add `resolve_hybrid_settings` classmethod on `OrchestratorConfig`:

```python
    @classmethod
    def resolve_hybrid_settings(
        cls,
        *,
        explicit_engine: str | None = None,
        explicit_llama_url: str | None = None,
        explicit_llama_bin: str | None = None,
        explicit_llama_model: str | None = None,
        explicit_llama_mtp_model: str | None = None,
        explicit_llama_n_cpu_moe: int | None = None,
        explicit_llama_autostart: bool | None = None,
        explicit_chunk_threshold: int | None = None,
        explicit_chunk_target: int | None = None,
        explicit_max_local_cjk: int | None = None,
        explicit_glossary_mode: str | None = None,
        explicit_glossary_window_chapters: int | None = None,
        explicit_glossary_batch_candidates: int | None = None,
        env_file: Path | None = None,
    ) -> dict[str, Any]:
        """Resolve hybrid engine and llama-server settings (CLI -> env -> .env -> default)."""

        def _parse_bool(key: str, default: bool) -> bool:
            raw = _read_env_value(key, env_file)
            if raw is None:
                return default
            return raw.strip().lower() not in {"0", "false", "no", "off"}

        def _parse_int(key: str, default: int) -> int:
            raw = _read_env_value(key, env_file)
            return int(raw) if raw is not None else default

        def _pick_str(
            explicit: str | None, key: str, default: str | None = None
        ) -> str | None:
            if explicit is not None and explicit.strip():
                return explicit.strip()
            env_val = _read_env_value(key, env_file)
            return env_val if env_val is not None else default

        return {
            "engine": (
                explicit_engine.strip().lower()
                if explicit_engine is not None and explicit_engine.strip()
                else (
                    _read_env_value("DICH_TRUYEN_ENGINE", env_file) or "agy"
                ).lower()
            ),
            "llama_url": _pick_str(
                explicit_llama_url,
                "DICH_TRUYEN_LLAMA_URL",
                "http://127.0.0.1:1235",
            ),
            "llama_bin": _pick_str(explicit_llama_bin, "DICH_TRUYEN_LLAMA_BIN"),
            "llama_model": _pick_str(explicit_llama_model, "DICH_TRUYEN_LLAMA_MODEL"),
            "llama_mtp_model": _pick_str(
                explicit_llama_mtp_model, "DICH_TRUYEN_LLAMA_MTP_MODEL"
            ),
            "llama_n_cpu_moe": (
                explicit_llama_n_cpu_moe
                if explicit_llama_n_cpu_moe is not None
                else _parse_int("DICH_TRUYEN_LLAMA_N_CPU_MOE", 13)
            ),
            "llama_autostart": (
                explicit_llama_autostart
                if explicit_llama_autostart is not None
                else _parse_bool("DICH_TRUYEN_LLAMA_AUTOSTART", True)
            ),
            "hybrid_chunk_threshold_cjk": (
                explicit_chunk_threshold
                if explicit_chunk_threshold is not None
                else _parse_int("DICH_TRUYEN_HYBRID_CHUNK_THRESHOLD", 6500)
            ),
            "hybrid_chunk_target_cjk": (
                explicit_chunk_target
                if explicit_chunk_target is not None
                else _parse_int("DICH_TRUYEN_HYBRID_CHUNK_TARGET", 4000)
            ),
            "hybrid_max_local_cjk": (
                explicit_max_local_cjk
                if explicit_max_local_cjk is not None
                else _parse_int("DICH_TRUYEN_HYBRID_MAX_LOCAL_CJK", 0)
            ),
            "hybrid_glossary_mode": (
                explicit_glossary_mode.strip().lower()
                if explicit_glossary_mode is not None
                and explicit_glossary_mode.strip()
                else (
                    _read_env_value("DICH_TRUYEN_HYBRID_GLOSSARY_MODE", env_file)
                    or "agy"
                ).lower()
            ),
            "hybrid_glossary_window_chapters": (
                explicit_glossary_window_chapters
                if explicit_glossary_window_chapters is not None
                else _parse_int("DICH_TRUYEN_HYBRID_GLOSSARY_WINDOW_CHAPTERS", 10)
            ),
            "hybrid_glossary_batch_candidates": (
                explicit_glossary_batch_candidates
                if explicit_glossary_batch_candidates is not None
                else _parse_int("DICH_TRUYEN_HYBRID_GLOSSARY_BATCH_CANDIDATES", 150)
            ),
        }
```

Add matching fields to `RunPolicy` and `RunPolicy.from_config(config)`:

```python
    engine: Literal["agy", "hybrid"] = "agy"
    llama_url: str = "http://127.0.0.1:1235"
    llama_bin: str | None = None
    llama_model: str | None = None
    llama_mtp_model: str | None = None
    llama_n_cpu_moe: int = 13
    llama_autostart: bool = True
    hybrid_chunk_threshold_cjk: int = 6500
    hybrid_chunk_target_cjk: int = 4000
    hybrid_max_local_cjk: int = 0
    hybrid_glossary_mode: Literal["agy", "local", "off"] = "agy"
    hybrid_glossary_window_chapters: int = 10
    hybrid_glossary_batch_candidates: int = 150
```

Add field to `RunSummary`:
```python
    hybrid_summary: dict[str, Any] = Field(default_factory=dict)
```

- [ ] **Step 5: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_orchestrator_models.py -v
```
Expected: PASS.

- [ ] **Step 6: Commit**

```powershell
git add src/dich_truyen_agent/orchestrator/models.py src/dich_truyen_agent/orchestrator/runners/llama_server.py tests/test_orchestrator_models.py
git commit -m "feat(v2.11): add hybrid config, RunPolicy, hybrid_summary, and loopback guard"
```

---

### Task 3: `LlamaServerManager` & `LlamaServerRunner`

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/runners/llama_server.py`
- Create: `tests/test_llama_server_runner.py`

- [ ] **Step 1: Write failing offline tests in `tests/test_llama_server_runner.py`**

```python
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerCrashError,
    LlamaServerManager,
    LlamaServerRunner,
    LlamaServerUnavailableError,
)


class _FakeProc:
    def __init__(self, *, exit_code: int | None = None) -> None:
        self._exit_code = exit_code
        self.terminated = False
        self.killed = False
        self.waited = False

    def poll(self) -> int | None:
        return self._exit_code

    def terminate(self) -> None:
        self.terminated = True
        self._exit_code = 0

    def kill(self) -> None:
        self.killed = True
        self._exit_code = -9

    def wait(self, timeout: float | None = None) -> int:
        self.waited = True
        return self._exit_code if self._exit_code is not None else 0


def test_manager_attaches_when_already_healthy(tmp_path: Path) -> None:
    spawned: list[list[str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        log_path=tmp_path / "llama.log",
        autostart=False,
        transport=httpx.MockTransport(handler),
        popen_factory=lambda argv, **kw: spawned.append(argv),
    )
    with mgr:
        assert mgr.owned_process is False
    assert spawned == []


def test_manager_refuses_when_unhealthy_and_no_autostart(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        log_path=tmp_path / "llama.log",
        autostart=False,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(LlamaServerUnavailableError):
        mgr.start()


def test_manager_spawns_with_expected_flags_and_stops(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    mtp = tmp_path / "mtp.gguf"
    exe.write_bytes(b"bin")
    model.write_bytes(b"mod")
    mtp.write_bytes(b"mtp")

    health_calls = 0
    captured_argv: list[str] = []
    fake_proc = _FakeProc()

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal health_calls
        health_calls += 1
        return httpx.Response(200 if health_calls >= 3 else 503)

    def popen(argv: list[str], **kwargs: Any) -> _FakeProc:
        captured_argv.extend(argv)
        return fake_proc

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        llama_mtp_model=mtp,
        n_cpu_moe=13,
        log_path=tmp_path / "logs" / "llama_server.log",
        autostart=True,
        startup_timeout_s=5.0,
        poll_interval_s=0.0,
        transport=httpx.MockTransport(handler),
        popen_factory=popen,
    )
    with mgr:
        assert mgr.owned_process is True
        for flag in (
            "-c",
            "16384",
            "-np",
            "1",
            "-ngl",
            "99",
            "-fa",
            "on",
            "-ctk",
            "q8_0",
            "-ctv",
            "q8_0",
            "--no-mmproj",
            "--reasoning",
            "off",
            "--reasoning-budget",
            "0",
            "--load-mode",
            "none",
            "--n-cpu-moe",
            "13",
            "--alias",
            "local-translator",
            "-md",
            str(mtp),
            "--spec-type",
            "draft-mtp",
        ):
            assert flag in captured_argv
    assert fake_proc.terminated is True


def test_manager_detects_early_crash(tmp_path: Path) -> None:
    exe = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    exe.write_bytes(b"bin")
    model.write_bytes(b"mod")

    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    mgr = LlamaServerManager(
        base_url="http://127.0.0.1:1235",
        llama_bin=exe,
        llama_model=model,
        log_path=tmp_path / "llama.log",
        autostart=True,
        startup_timeout_s=2.0,
        poll_interval_s=0.0,
        transport=httpx.MockTransport(handler),
        popen_factory=lambda argv, **kw: _FakeProc(exit_code=1),
    )
    with pytest.raises(LlamaServerCrashError, match="exited prematurely"):
        mgr.start()


def test_runner_translate_repair_and_glossary(tmp_path: Path) -> None:
    prompts_seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        prompts_seen.append(body["messages"][0]["content"])
        if len(prompts_seen) == 1:
            content = "<think>draft</think># Chương 4: Khởi Đầu\n\nTrần Bình An bước đi."
        elif len(prompts_seen) == 2:
            content = "```json\n{\"patches\": [{\"line\": 3, \"text\": \"Trần Bình An bước tới.\"}, {\"line\": 99, \"text\": \"ignored\"}]}\n```"
        else:
            content = json.dumps(
                {
                    "accepted": {
                        "陈平安": {
                            "translation": "Trần Bình An",
                            "category": "character",
                            "narrator_pronoun": "hắn",
                        }
                    },
                    "rejected": ["说道"],
                },
                ensure_ascii=False,
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                "timings": {
                    "predicted_per_second": 61.5,
                    "draft_n": 20,
                    "draft_n_accepted": 15,
                },
            },
        )

    runner = LlamaServerRunner(
        base_url="http://127.0.0.1:1235",
        transport=httpx.MockTransport(handler),
    )
    res = runner.translate_text(
        chapter_id=4,
        style_data={"name": "tien_hiep", "tone": "archaic", "guidelines": ["Dùng hắn"]},
        glossary_context_text="陈平安: Trần Bình An",
        prev_tail_text="Cuối chương trước.",
        raw_text="陈平安走去。",
        is_continuation=True,
    )
    assert "<think>" not in res.content
    assert res.decode_tok_per_s == pytest.approx(61.5)
    assert res.draft_accepted == 15
    assert "KHÔNG lặp lại tiêu đề" in prompts_seen[0]

    patches, rep_res = runner.repair_lines(
        chapter_id=4,
        bad_lines=[{"line": 3, "before": "", "text": "Trần Bình An 走.", "after": "", "reason": "cjk_residue"}],
        glossary_context_text="陈平安: Trần Bình An",
        style_data={"name": "tien_hiep", "tone": "archaic"},
    )
    assert patches == [{"line": 3, "text": "Trần Bình An bước tới."}]
    assert rep_res.completion_tokens == 50

    terms, rejected, gl_res = runner.extract_glossary_local(
        chapter_id=4,
        candidates=[{"term": "陈平安", "snippets": ["陈平安走去"]}],
        existing_glossary_text="",
    )
    assert "陈平安" in terms
    assert terms["陈平安"].narrator_pronoun == "hắn"
    assert rejected == ["说道"]
    assert gl_res.prompt_tokens == 100
```

- [ ] **Step 2: Run test to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_llama_server_runner.py -v
```
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `LlamaServerManager` and `LlamaServerRunner` in `src/dich_truyen_agent/orchestrator/runners/llama_server.py`**

Replace `src/dich_truyen_agent/orchestrator/runners/llama_server.py` with:

```python
from __future__ import annotations

import atexit
from collections.abc import Callable
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from dich_truyen_agent.models import GlossaryTerm

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_UNCLOSED_RE = re.compile(r"<think>.*$", re.DOTALL | re.IGNORECASE)
_JSON_FENCE_RE = re.compile(
    r"```(?:json)?\s*\r?\n?(.*?)\r?\n?```", re.DOTALL | re.IGNORECASE
)
_SHARED_CRAFT_HEADER = "## Universal Craft (shared with ag_translator)"


class LlamaServerError(RuntimeError):
    """Base error for local llama-server operations."""


class LlamaServerUnavailableError(LlamaServerError):
    """Raised when llama-server cannot be reached and autostart is disabled or missing binaries."""


class LlamaServerCrashError(LlamaServerError):
    """Raised when llama-server crashes or times out mid-request."""


def validate_loopback_url(base_url: str) -> str:
    """Ensure base_url strictly targets plain HTTP on loopback without credentials."""
    cleaned = base_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme != "http":
        raise ValueError(
            f"llama-server URL must use http:// scheme, got {parsed.scheme!r}"
        )
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("llama-server URL must not include embedded credentials")
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError(
            f"llama-server URL must target loopback (127.0.0.1, localhost, ::1), got {parsed.hostname!r}"
        )
    return cleaned


@dataclass
class LocalCompletionResult:
    """Telemetry and text returned by a single llama-server completion call."""

    content: str
    wall_seconds: float
    prompt_tokens: int = 0
    completion_tokens: int = 0
    decode_tok_per_s: float = 0.0
    draft_total: int = 0
    draft_accepted: int = 0
    raw_usage: dict[str, Any] = field(default_factory=dict)


def _strip_thinking_blocks(text: str) -> str:
    cleaned = _THINK_BLOCK_RE.sub("", text)
    cleaned = _THINK_UNCLOSED_RE.sub("", cleaned)
    return cleaned.strip()


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    cleaned = _strip_thinking_blocks(raw_text)
    for match in _JSON_FENCE_RE.finditer(cleaned):
        candidate = match.group(1).strip()
        if not candidate:
            continue
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(cleaned[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return None


def _load_shared_craft_rules() -> str:
    """Extract universal craft & pronoun rules from translator.md as single source of truth."""
    translator_md = (
        Path(__file__).resolve().parents[4]
        / ".harness"
        / "source"
        / "agents"
        / "translator.md"
    )
    fallback = (
        "- Giữ đúng cảm xúc, nhịp điệu câu văn và khẩu khí đối thoại tự nhiên của tiếng Việt.\n"
        "- Không sót chữ Hán, không chú thích song ngữ, không từ nối tiếng Anh rò rỉ.\n"
        "- Truyện cổ trang/tiên hiệp tuyệt đối không dùng đại từ hiện đại "
        "(tôi, chúng tôi, bọn tôi, anh ấy, cô ấy, anh ta, cô ta, cậu ta, cậu ấy).\n"
        "- Áp dụng đúng `narrator_pronoun` và `dialogue_pronouns` trong glossary; cấm dùng `rejected_aliases`."
    )
    if not translator_md.is_file():
        return fallback
    try:
        text = translator_md.read_text(encoding="utf-8")
    except OSError:
        return fallback
    rules: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if any(
            marker in s
            for marker in (
                "Emotional fidelity:",
                "Prose rhythm:",
                "Natural dialogue voice:",
                "Show, don't report:",
                "Treat `narrator_pronoun`",
                "Register, emotional fidelity",
            )
        ):
            rules.append(s if s.startswith("-") else f"- {s}")
    return "\n".join(rules) if rules else fallback


def _format_style_block(style_data: dict[str, Any]) -> str:
    sections: list[str] = []
    name = style_data.get("name", "general")
    desc = style_data.get("description", "")
    tone = style_data.get("tone", "")
    header = f"Profile: {name}" + (f" (tone: {tone})" if tone else "")
    sections.append(f"{header}\n{desc}".strip())

    for key, title in (
        ("guidelines", "Quy tắc dịch & đại từ"),
        ("emotion_guidelines", "Cảm xúc"),
        ("voice_guidelines", "Khẩu khí đối thoại"),
        ("rhythm_guidelines", "Nhịp điệu câu văn"),
    ):
        items = style_data.get(key)
        if isinstance(items, list) and items:
            sections.append(
                f"{title}:\n" + "\n".join(f"- {item}" for item in items)
            )
    vocab = style_data.get("vocabulary")
    if isinstance(vocab, dict) and vocab:
        sections.append(
            "Từ vựng cố định:\n"
            + "\n".join(f"- {src} => {tgt}" for src, tgt in vocab.items())
        )
    sections.append(f"{_SHARED_CRAFT_HEADER}:\n{_load_shared_craft_rules()}")
    return "\n\n".join(sections)


class LlamaServerManager:
    """Attach-or-Spawn lifecycle manager for a loopback-only llama-server process."""

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:1235",
        llama_bin: Path | str | None = None,
        llama_model: Path | str | None = None,
        llama_mtp_model: Path | str | None = None,
        n_cpu_moe: int = 13,
        ctx_size: int = 16384,
        autostart: bool = True,
        log_path: Path | None = None,
        startup_timeout_s: float = 180.0,
        poll_interval_s: float = 1.0,
        transport: httpx.BaseTransport | None = None,
        popen_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.base_url = validate_loopback_url(base_url)
        parsed = urlparse(self.base_url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 1235
        self.llama_bin = Path(llama_bin) if llama_bin else None
        self.llama_model = Path(llama_model) if llama_model else None
        self.llama_mtp_model = Path(llama_mtp_model) if llama_mtp_model else None
        self.n_cpu_moe = n_cpu_moe
        self.ctx_size = ctx_size
        self.autostart = autostart
        self.log_path = Path(log_path) if log_path else None
        self.startup_timeout_s = startup_timeout_s
        self.poll_interval_s = poll_interval_s
        self._transport = transport
        self._popen_factory = popen_factory or subprocess.Popen
        self._proc: Any = None
        self._log_file: Any = None
        self.owned_process: bool = False
        self._atexit_registered: bool = False

    def build_command(self) -> list[str]:
        exe = (
            str(self.llama_bin)
            if self.llama_bin is not None
            else (shutil.which("llama-server") or "llama-server")
        )
        if self.llama_model is None:
            raise LlamaServerUnavailableError(
                "llama_model must be configured when autostarting llama-server"
            )
        cmd = [
            exe,
            "-m",
            str(self.llama_model),
            "--host",
            self.host,
            "--port",
            str(self.port),
            "-c",
            str(self.ctx_size),
            "-np",
            "1",
            "-ngl",
            "99",
            "-fa",
            "on",
            "-ctk",
            "q8_0",
            "-ctv",
            "q8_0",
            "--no-mmproj",
            "--reasoning",
            "off",
            "--reasoning-budget",
            "0",
            "--load-mode",
            "none",
            "--n-cpu-moe",
            str(self.n_cpu_moe),
            "--alias",
            "local-translator",
        ]
        if self.llama_mtp_model is not None and self.llama_mtp_model.is_file():
            cmd.extend(
                ["-md", str(self.llama_mtp_model), "--spec-type", "draft-mtp"]
            )
        return cmd

    def is_healthy(self, timeout_s: float = 2.0) -> bool:
        try:
            with httpx.Client(
                base_url=self.base_url,
                trust_env=False,
                timeout=timeout_s,
                transport=self._transport,
            ) as client:
                resp = client.get("/health")
                return resp.status_code == 200
        except httpx.HTTPError:
            return False

    def start(self) -> None:
        if self.is_healthy():
            self.owned_process = False
            return
        if not self.autostart:
            raise LlamaServerUnavailableError(
                f"llama-server at {self.base_url} is unavailable and autostart is disabled"
            )
        if self.llama_bin is not None and not self.llama_bin.is_file():
            raise LlamaServerUnavailableError(
                f"llama-server binary not found: {self.llama_bin}"
            )
        if self.llama_model is None or not self.llama_model.is_file():
            raise LlamaServerUnavailableError(
                f"llama-server model not found: {self.llama_model}"
            )
        cmd = self.build_command()
        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self._log_file = self.log_path.open("a", encoding="utf-8", errors="replace")
            stdout_target: Any = self._log_file
            stderr_target: Any = subprocess.STDOUT
        else:
            stdout_target = subprocess.DEVNULL
            stderr_target = subprocess.DEVNULL

        self._proc = self._popen_factory(
            cmd,
            stdout=stdout_target,
            stderr=stderr_target,
            shell=False,
        )
        self.owned_process = True
        if not self._atexit_registered:
            atexit.register(self.stop)
            self._atexit_registered = True

        deadline = time.monotonic() + self.startup_timeout_s
        while time.monotonic() < deadline:
            exit_code = self._proc.poll()
            if exit_code is not None:
                self.stop()
                raise LlamaServerCrashError(
                    f"llama-server exited prematurely with code {exit_code}"
                )
            if self.is_healthy():
                return
            if self.poll_interval_s > 0:
                time.sleep(self.poll_interval_s)
        self.stop()
        raise LlamaServerCrashError(
            f"llama-server failed health check within {self.startup_timeout_s:.0f}s"
        )

    def stop(self) -> None:
        if self._proc is not None and self.owned_process:
            try:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=10.0)
                except Exception:
                    self._proc.kill()
                    self._proc.wait(timeout=5.0)
            except Exception:
                pass
        self._proc = None
        self.owned_process = False
        if self._log_file is not None:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None
        if self._atexit_registered:
            try:
                atexit.unregister(self.stop)
            except Exception:
                pass
            self._atexit_registered = False

    def restart(self) -> None:
        self.stop()
        self.start()

    def __enter__(self) -> LlamaServerManager:
        self.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self.stop()


class LlamaServerRunner:
    """Client wrapper for loopback llama-server chat completions."""

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:1235",
        model_alias: str = "local-translator",
        timeout_seconds: float = 600.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = validate_loopback_url(base_url)
        self.model_alias = model_alias
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    def _chat_complete(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        temperature: float = 0.2,
        top_p: float = 0.9,
    ) -> LocalCompletionResult:
        payload = {
            "model": self.model_alias,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "top_p": top_p,
            "stream": False,
        }
        started = time.monotonic()
        try:
            with httpx.Client(
                base_url=self.base_url,
                trust_env=False,
                timeout=self.timeout_seconds,
                transport=self._transport,
            ) as client:
                resp = client.post("/v1/chat/completions", json=payload)
        except httpx.HTTPError as exc:
            raise LlamaServerCrashError(
                f"llama-server request failed: {exc}"
            ) from exc
        wall = round(max(0.0, time.monotonic() - started), 3)
        if resp.status_code != 200:
            raise LlamaServerCrashError(
                f"llama-server returned HTTP {resp.status_code}: {resp.text[:240]}"
            )
        try:
            data = resp.json()
            raw_content = str(data["choices"][0]["message"]["content"] or "")
        except Exception as exc:
            raise LlamaServerCrashError(
                f"llama-server malformed JSON response: {exc}"
            ) from exc
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        timings = data.get("timings") if isinstance(data.get("timings"), dict) else {}
        return LocalCompletionResult(
            content=_strip_thinking_blocks(raw_content),
            wall_seconds=wall,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            decode_tok_per_s=float(timings.get("predicted_per_second") or 0.0),
            draft_total=int(timings.get("draft_n") or 0),
            draft_accepted=int(timings.get("draft_n_accepted") or 0),
            raw_usage=dict(usage),
        )

    def translate_text(
        self,
        *,
        chapter_id: int,
        style_data: dict[str, Any],
        glossary_context_text: str,
        prev_tail_text: str,
        raw_text: str,
        is_continuation: bool = False,
        max_tokens: int = 12288,
        temperature: float = 0.2,
        top_p: float = 0.9,
    ) -> LocalCompletionResult:
        style_block = _format_style_block(style_data)
        if is_continuation:
            header_rule = (
                "1. Đây là PHẦN TIẾP NỐI của chương: KHÔNG lặp lại tiêu đề chương "
                "`# Chương ...`, tiếp nối mạch văn và xưng hô từ `prev_tail`.\n"
            )
        else:
            header_rule = (
                f"1. Dòng 1 bắt buộc là `# Chương {chapter_id}: <Tiêu đề Hán-Việt>` "
                "đầy đủ dấu tiếng Việt; dòng 2 để trống; nội dung từ dòng 3.\n"
            )
        system_prompt = (
            "Bạn là dịch giả văn học Trung-Việt chuyên nghiệp.\n\n"
            f"{style_block}\n\n"
            "YÊU CẦU ĐỊNH DẠNG:\n"
            f"{header_rule}"
            "2. CHỈ xuất văn bản dịch tiếng Việt thuần túy; KHÔNG xuất YAML, KHÔNG ghi chú, KHÔNG sót chữ Hán.\n"
            "3. Dùng đúng mọi thuật ngữ trong bảng Glossary Context và cấm dùng `rejected_aliases`."
        )
        user_parts = [f"### chapter_id: {chapter_id}"]
        if glossary_context_text.strip():
            user_parts.append(
                f"### Glossary Context\n```yaml\n{glossary_context_text.strip()}\n```"
            )
        if prev_tail_text.strip():
            user_parts.append(
                f"### Ngữ cảnh liền trước (prev_tail)\n{prev_tail_text.strip()}"
            )
        user_parts.append(f"### Nguyên tác tiếng Trung\n{raw_text.strip()}")
        return self._chat_complete(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "\n\n".join(user_parts)},
            ],
            max_tokens=max_tokens,
            temperature=temperature,
            top_p=top_p,
        )

    def repair_lines(
        self,
        *,
        chapter_id: int,
        bad_lines: list[dict[str, Any]],
        glossary_context_text: str,
        style_data: dict[str, Any],
        max_tokens: int = 2048,
    ) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
        allowed = {
            int(item["line"])
            for item in bad_lines
            if isinstance(item.get("line"), int) and not isinstance(item.get("line"), bool)
        }
        system_prompt = (
            "Bạn là biên tập viên sửa lỗi bản dịch Trung-Việt. "
            f"Profile: {style_data.get('name', 'general')} (tone: {style_data.get('tone', '')}). "
            "CHỈ xuất DUY NHẤT JSON đúng schema: "
            '{"patches": [{"line": <int>, "text": "<dòng đã sửa, không chứa xuống dòng>"}]}.'
        )
        user_lines = [
            f"chapter_id: {chapter_id}",
            f"Glossary:\n{glossary_context_text.strip()}" if glossary_context_text.strip() else "",
            "Các dòng cần sửa:",
        ]
        for item in bad_lines:
            user_lines.append(
                f"- Dòng {item['line']} (lỗi: {item.get('reason', '')})\n"
                f"  Trước: {item.get('before', '')}\n"
                f"  Lỗi: {item.get('text', '')}\n"
                f"  Sau: {item.get('after', '')}"
            )
        res = self._chat_complete(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "\n".join(p for p in user_lines if p)},
            ],
            max_tokens=max_tokens,
            temperature=0.1,
            top_p=0.9,
        )
        payload = _extract_json_object(res.content)
        valid_patches: list[dict[str, Any]] = []
        raw_patches = payload.get("patches") if isinstance(payload, dict) else None
        if isinstance(raw_patches, list):
            for entry in raw_patches:
                if not isinstance(entry, dict):
                    continue
                line_no = entry.get("line")
                new_text = entry.get("text")
                if (
                    isinstance(line_no, int)
                    and not isinstance(line_no, bool)
                    and line_no in allowed
                    and isinstance(new_text, str)
                    and new_text.strip()
                    and "\n" not in new_text
                    and "\r" not in new_text
                ):
                    valid_patches.append({"line": line_no, "text": new_text.strip()})
        return valid_patches, res

    def extract_glossary_local(
        self,
        *,
        chapter_id: int,
        candidates: list[dict[str, Any]],
        existing_glossary_text: str,
        max_tokens: int = 2048,
    ) -> tuple[dict[str, GlossaryTerm], list[str], LocalCompletionResult]:
        if not candidates:
            return {}, [], LocalCompletionResult(content="{}", wall_seconds=0.0)
        system_prompt = (
            "Bạn là chuyên gia trích xuất thuật ngữ tiểu thuyết Trung-Việt. "
            "Từ danh sách candidate kèm snippet, CHỈ giữ tên riêng/thuật ngữ thực sự mới "
            "và loại bỏ từ thường. KHÔNG sửa term cũ. CHỈ xuất JSON:\n"
            '{"accepted": {"<CJK>": {"translation": "<VN>", "category": "character|sect|location|item|cultivation|other", '
            '"narrator_pronoun": "<tùy chọn>", "dialogue_pronouns": "<tùy chọn>"}}, "rejected": ["<CJK>"]}'
        )
        user_payload = json.dumps(
            {
                "chapter_id": chapter_id,
                "existing_glossary_excerpt": existing_glossary_text[:2000],
                "candidates": candidates,
            },
            ensure_ascii=False,
        )
        res = self._chat_complete(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_payload},
            ],
            max_tokens=max_tokens,
            temperature=0.1,
            top_p=0.9,
        )
        payload = _extract_json_object(res.content) or {}
        terms: dict[str, GlossaryTerm] = {}
        accepted = payload.get("accepted")
        if isinstance(accepted, dict):
            for key, val in accepted.items():
                if not isinstance(key, str) or not key.strip() or not isinstance(val, dict):
                    continue
                trans = val.get("translation")
                if not isinstance(trans, str) or not trans.strip():
                    continue
                terms[key.strip()] = GlossaryTerm(
                    translation=trans.strip(),
                    category=str(val.get("category") or "other"),
                    source=f"chapter_{chapter_id}_proposal",
                    is_canonical=False,
                    note=val.get("note") if isinstance(val.get("note"), str) else None,
                    narrator_pronoun=(
                        val.get("narrator_pronoun")
                        if isinstance(val.get("narrator_pronoun"), str)
                        else None
                    ),
                    dialogue_pronouns=(
                        val.get("dialogue_pronouns")
                        if isinstance(val.get("dialogue_pronouns"), str)
                        else None
                    ),
                )
        rejected = [
            str(x).strip()
            for x in (payload.get("rejected") or [])
            if isinstance(x, str) and x.strip()
        ]
        return terms, rejected, res
```

- [ ] **Step 4: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_llama_server_runner.py -v
```
Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/dich_truyen_agent/orchestrator/runners/llama_server.py tests/test_llama_server_runner.py
git commit -m "feat(v2.11): add LlamaServerManager (Attach-or-Spawn) and LlamaServerRunner"
```

---

### Task 4: Dialogue-Safe Chunker, Glossary Adherence Gate & QA Warning Hook

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/hybrid_quality.py`
- Modify: `src/dich_truyen_agent/qa.py:450-514`
- Create: `tests/test_hybrid_quality.py`

- [ ] **Step 1: Write failing tests in `tests/test_hybrid_quality.py`**

```python
from __future__ import annotations

from pathlib import Path

from dich_truyen_agent.models import (
    BookGlossary,
    BookState,
    ChapterCatalog,
    ChapterCatalogEntry,
    ChapterState,
    GlossaryContext,
    GlossaryContextTerm,
    GlossaryTerm,
    StageRecord,
    StageStatus,
)
from dich_truyen_agent.orchestrator.hybrid_quality import (
    check_glossary_adherence,
    record_adherence_warning,
    split_chapter_into_semantic_chunks,
    strip_duplicate_continuation_header,
    verify_chunk_translation,
)
from dich_truyen_agent.qa import run_qa_check
from dich_truyen_agent.storage import atomic_write_yaml, sha256_file
from dich_truyen_agent.text_norm import CJK_IDEOGRAPH_RE


def test_chunker_balances_and_protects_open_dialogue_quotes() -> None:
    paras = [
        "甲" * 1800,
        "乙" * 1800 + "“这句话",
        "还在继续说着。”" + "丙" * 1800,
        "丁" * 1800,
        "戊" * 1800,
    ]
    raw = "\n\n".join(paras)
    chunks = split_chapter_into_semantic_chunks(raw, target_cjk=4000)
    assert len(chunks) == 3  # ceil(9000 / 4000) = 3
    for ch in chunks[:-1]:
        assert ch.count("“") == ch.count("”")
    assert "\n\n".join(chunks) == raw


def test_chunker_single_chunk_and_unbalanced_source_fallback() -> None:
    short = "甲" * 1000
    assert split_chapter_into_semantic_chunks(short, target_cjk=4000) == [short]

    broken = "\n\n".join(["“" + "甲" * 2500, "乙" * 2500, "丙" * 2500])
    chunks = split_chapter_into_semantic_chunks(broken, target_cjk=4000)
    assert len(chunks) >= 2
    assert sum(len(CJK_IDEOGRAPH_RE.findall(c)) for c in chunks) == 7500


def test_strip_duplicate_continuation_header() -> None:
    assert (
        strip_duplicate_continuation_header("# Chương 84: Tiêu Đề\n\nNội dung.")
        == "Nội dung."
    )
    assert strip_duplicate_continuation_header("Nội dung bình thường.") == "Nội dung bình thường."


def test_glossary_adherence_gate_filters_and_diacritics() -> None:
    ctx = GlossaryContext(
        chapter_id=4,
        terms={
            "陈平安": GlossaryContextTerm(
                translation="Trần Bình An",
                category="character",
                rejected_aliases=["Trần An"],
            ),
            "山": GlossaryContextTerm(translation="Sơn", category="location"),  # 1-char ignored
            "东西": GlossaryContextTerm(translation="đồ vật", category="other"),  # other ignored
            "剑气": GlossaryContextTerm(translation="Kiếm Khí", category="cultivation"),
        },
    )
    res_ok = check_glossary_adherence(
        "陈平安带着山里的东西释放剑气。",
        "trần bình an phóng ra kiếm khí.",
        ctx,
    )
    assert res_ok.ok is True
    assert res_ok.missing_terms == []

    # Accent-sensitive: "Tran Binh An" does NOT satisfy "Trần Bình An"
    res_miss = check_glossary_adherence(
        "陈平安释放剑气。",
        "Tran Binh An dùng sức.",
        ctx,
    )
    assert res_miss.ok is False
    assert [m["term"] for m in res_miss.missing_terms] == ["陈平安", "剑气"]


def test_verify_chunk_translation_checks_cjk_ratio_quotes_and_adherence() -> None:
    ctx = GlossaryContext(
        chapter_id=4,
        terms={
            "陈平安": GlossaryContextTerm(translation="Trần Bình An", category="character")
        },
    )
    raw = "陈平安" + "走" * 300
    good = "Trần Bình An bước đi " * 40
    assert verify_chunk_translation(raw, good, ctx, is_continuation=True).ok is True

    bad = "“Trần Bình An 走." + "a" * 800
    ver = verify_chunk_translation(raw, bad, ctx, is_continuation=True)
    assert ver.ok is False
    assert ver.cjk_char_count == 1
    assert ver.quote_unbalanced is True


def test_qa_reads_glossary_adherence_warnings(tmp_path: Path) -> None:
    ws = tmp_path / "book"
    (ws / "raw").mkdir(parents=True)
    (ws / "translations").mkdir(parents=True)
    (ws / "reports").mkdir(parents=True)
    raw_file = ws / "raw" / "0001-ch1.txt"
    vi_file = ws / "translations" / "0001-ch1.txt"
    raw_file.write_text("陈平安" + "走" * 120, encoding="utf-8")
    vi_file.write_text("# Chương 1: Mở\n\n" + "Hắn bước đi. " * 25, encoding="utf-8")
    atomic_write_yaml(
        ws / "chapters.yaml",
        ChapterCatalog(
            chapters=[
                ChapterCatalogEntry(
                    chapter_id=1,
                    slug="ch1",
                    source_url="https://example.com/1",
                    original_title="一",
                    raw_filename="0001-ch1.txt",
                    translation_filename="0001-ch1.txt",
                )
            ]
        ),
    )
    atomic_write_yaml(
        ws / "state.yaml",
        BookState(
            chapters=[
                ChapterState(
                    chapter_id=1,
                    raw=StageRecord(
                        status=StageStatus.COMPLETED,
                        canonical_path="raw/0001-ch1.txt",
                        sha256=sha256_file(raw_file),
                    ),
                    translation=StageRecord(
                        status=StageStatus.COMPLETED,
                        canonical_path="translations/0001-ch1.txt",
                        sha256=sha256_file(vi_file),
                    ),
                )
            ]
        ),
    )
    atomic_write_yaml(ws / "glossary.yaml", BookGlossary(terms={"陈平安": GlossaryTerm(translation="Trần Bình An", category="character", source="manual")}))
    record_adherence_warning(ws, 1, [{"term": "陈平安", "expected": "Trần Bình An"}])
    report = run_qa_check(ws)
    assert report.summary["error_count"] == 0
    assert any(
        f.severity == "warning" and "adherence" in f.message.lower()
        for f in report.findings
    )
```

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_hybrid_quality.py -v
```
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Create `src/dich_truyen_agent/orchestrator/hybrid_quality.py`**

```python
from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path
import re
from typing import Any

import yaml

from dich_truyen_agent.models import GlossaryContext
from dich_truyen_agent.text_norm import CJK_IDEOGRAPH_RE

_DUP_HEADER_RE = re.compile(r"^\s*#\s*(?:Chương|Chuong)\b[^\n]*\r?\n+", re.IGNORECASE)
_QUOTE_PAIRS = (("“", "”"), ("「", "」"), ("『", "』"))
ADHERENCE_WARNINGS_REL = Path("reports") / "glossary-adherence-warnings.yaml"


@dataclass
class GlossaryAdherenceResult:
    """Result of deterministic glossary presence validation on translated text."""

    ok: bool
    missing_terms: list[dict[str, str]] = field(default_factory=list)


@dataclass
class ChunkVerificationResult:
    """Per-chunk structural, length, quote-balance, and adherence gate outcome."""

    ok: bool
    length_ratio_ok: bool = True
    cjk_char_count: int = 0
    quote_unbalanced: bool = False
    bad_lines: list[dict[str, Any]] = field(default_factory=list)
    missing_terms: list[dict[str, str]] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)


def _cjk_count(text: str) -> int:
    return len(CJK_IDEOGRAPH_RE.findall(text))


def _update_quote_depth(text: str, depth: dict[str, int]) -> None:
    for open_q, close_q in _QUOTE_PAIRS:
        depth[open_q] = max(
            0, depth.get(open_q, 0) + text.count(open_q) - text.count(close_q)
        )


def _split_paragraphs_for_chunking(raw_text: str, target_cjk: int) -> tuple[list[str], str]:
    paragraphs = raw_text.split("\n\n")
    max_para = int(target_cjk * 1.25)
    if any(_cjk_count(p) > max_para and "\n" in p for p in paragraphs):
        expanded: list[str] = []
        for p in paragraphs:
            if _cjk_count(p) > max_para and "\n" in p:
                expanded.extend(p.split("\n"))
            else:
                expanded.append(p)
        return expanded, "\n"
    return paragraphs, "\n\n"


def split_chapter_into_semantic_chunks(
    raw_text: str, target_cjk: int = 4000
) -> list[str]:
    """Split raw Chinese text into balanced paragraph chunks without breaking open dialogue."""
    if not raw_text:
        return []
    total_cjk = _cjk_count(raw_text)
    if total_cjk <= target_cjk:
        return [raw_text]

    n_chunks = max(2, math.ceil(total_cjk / target_cjk))
    units, sep = _split_paragraphs_for_chunking(raw_text, target_cjk)
    if len(units) <= 1:
        return [raw_text]

    unit_cjk = [_cjk_count(u) for u in units]
    prefix: list[int] = [0]
    for c in unit_cjk:
        prefix.append(prefix[-1] + c)

    safe_boundaries: list[int] = []
    depth: dict[str, int] = {}
    for idx, u in enumerate(units[:-1], start=1):
        _update_quote_depth(u, depth)
        if all(v == 0 for v in depth.values()):
            safe_boundaries.append(idx)

    # Fallback if source has unbalanced quotes throughout
    candidates = safe_boundaries if len(safe_boundaries) >= n_chunks - 1 else list(range(1, len(units)))
    ideal = total_cjk / n_chunks
    chosen: list[int] = []
    prev_cut = 0
    for k in range(1, n_chunks):
        target_pos = k * ideal
        remaining_needed = n_chunks - 1 - k
        eligible = [
            b
            for b in candidates
            if b > prev_cut and len([c for c in candidates if c > b]) >= remaining_needed
        ]
        if not eligible:
            break
        best = min(eligible, key=lambda b: abs(prefix[b] - target_pos))
        chosen.append(best)
        prev_cut = best

    chunks: list[str] = []
    start = 0
    for cut in chosen:
        chunks.append(sep.join(units[start:cut]))
        start = cut
    chunks.append(sep.join(units[start:]))
    return [c for c in chunks if c]


def strip_duplicate_continuation_header(text: str) -> str:
    """Strip an accidentally repeated '# Chương ...' heading from continuation chunks."""
    return _DUP_HEADER_RE.sub("", text, count=1)


def check_glossary_adherence(
    raw_text: str,
    translated_text: str,
    glossary_context: GlossaryContext,
) -> GlossaryAdherenceResult:
    """Check that multi-char non-'other' glossary terms present in raw appear in translation."""
    vi_folded = translated_text.casefold()
    missing: list[dict[str, str]] = []
    for src_term, ctx_term in glossary_context.terms.items():
        if len(src_term) <= 1 or ctx_term.category == "other":
            continue
        if src_term not in raw_text:
            continue
        candidates = [ctx_term.translation, *ctx_term.rejected_aliases]
        if not any(c and c.casefold() in vi_folded for c in candidates):
            missing.append({"term": src_term, "expected": ctx_term.translation})
    return GlossaryAdherenceResult(ok=not missing, missing_terms=missing)


def verify_chunk_translation(
    raw_text: str,
    translated_text: str,
    glossary_context: GlossaryContext,
    *,
    is_continuation: bool = False,
) -> ChunkVerificationResult:
    """Run deterministic residue, length-ratio, quote-balance, and adherence checks on one chunk."""
    lines = translated_text.splitlines()
    bad_lines: list[dict[str, Any]] = []
    bad_by_no: dict[int, dict[str, Any]] = {}
    cjk_count = 0
    for match in CJK_IDEOGRAPH_RE.finditer(translated_text):
        cjk_count += 1
        ch = match.group()
        line_no = translated_text[: match.start()].count("\n") + 1
        line_text = lines[line_no - 1] if 0 <= line_no - 1 < len(lines) else ""
        if line_no not in bad_by_no:
            before = lines[line_no - 2] if line_no >= 2 else ""
            after = lines[line_no] if line_no < len(lines) else ""
            entry = {
                "line": line_no,
                "before": before,
                "text": line_text,
                "after": after,
                "reason": f"cjk_residue:{ch}",
            }
            bad_by_no[line_no] = entry
            bad_lines.append(entry)

    raw_cjk = _cjk_count(raw_text)
    raw_len = len(raw_text.strip())
    length_ratio_ok = True
    reasons: list[str] = []
    if not translated_text.strip():
        length_ratio_ok = False
        reasons.append("empty_translation")
    elif raw_cjk >= 200 and raw_len > 0:
        ratio = len(translated_text.strip()) / raw_len
        if ratio < 1.5 or ratio > 6.0:
            length_ratio_ok = False
            reasons.append(f"length_ratio:{ratio:.2f}")

    quote_unbalanced = translated_text.count("“") != translated_text.count("”")
    if quote_unbalanced:
        reasons.append("unbalanced_curly_quotes")
    if cjk_count > 0:
        reasons.append(f"cjk_residue:{cjk_count}")

    adherence = check_glossary_adherence(raw_text, translated_text, glossary_context)
    if not adherence.ok:
        reasons.append(f"glossary_adherence_missing:{len(adherence.missing_terms)}")
        for miss in adherence.missing_terms:
            # Target first content line for surgical repair hint if no CJK line already queued
            hint_line = 3 if (not is_continuation and len(lines) >= 3) else 1
            if hint_line not in bad_by_no and lines:
                entry = {
                    "line": hint_line,
                    "before": lines[hint_line - 2] if hint_line >= 2 else "",
                    "text": lines[hint_line - 1],
                    "after": lines[hint_line] if hint_line < len(lines) else "",
                    "reason": f"missing_glossary_term:{miss['term']}=>{miss['expected']}",
                }
                bad_by_no[hint_line] = entry
                bad_lines.append(entry)

    ok = (
        length_ratio_ok
        and cjk_count == 0
        and not quote_unbalanced
        and adherence.ok
    )
    return ChunkVerificationResult(
        ok=ok,
        length_ratio_ok=length_ratio_ok,
        cjk_char_count=cjk_count,
        quote_unbalanced=quote_unbalanced,
        bad_lines=bad_lines,
        missing_terms=adherence.missing_terms,
        reasons=reasons,
    )


def record_adherence_warning(
    workspace_root: Path, chapter_id: int, missing_terms: list[dict[str, str]]
) -> None:
    """Persist accepted <=2 missing-term adherence warnings for qa.py to surface."""
    if not missing_terms:
        return
    path = Path(workspace_root) / ADHERENCE_WARNINGS_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if path.is_file():
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    entries = data.setdefault("chapters", {})
    entries[str(chapter_id)] = missing_terms
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def load_adherence_warnings(workspace_root: Path) -> dict[int, list[dict[str, str]]]:
    path = Path(workspace_root) / ADHERENCE_WARNINGS_REL
    if not path.is_file():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    raw = loaded.get("chapters") if isinstance(loaded, dict) else None
    if not isinstance(raw, dict):
        return {}
    out: dict[int, list[dict[str, str]]] = {}
    for k, v in raw.items():
        try:
            cid = int(k)
        except (TypeError, ValueError):
            continue
        if isinstance(v, list) and v:
            out[cid] = v
    return out
```

- [ ] **Step 4: Hook `load_adherence_warnings` into `src/dich_truyen_agent/qa.py`**

Right before `# 5. Compile summary statistics` in `src/dich_truyen_agent/qa.py`:

```python
    # 4b. Optional Hybrid Glossary Adherence Warnings
    from dich_truyen_agent.orchestrator.hybrid_quality import load_adherence_warnings

    for cid, missing_terms in sorted(load_adherence_warnings(workspace_root).items()):
        summary_terms = ", ".join(
            f"{m.get('term')}->{m.get('expected')}" for m in missing_terms[:5]
        )
        findings.append(
            QAFinding(
                chapter_id=cid,
                finding_type=QAFindingType.GLOSSARY,
                severity="warning",
                message=(
                    f"Glossary adherence warning: {len(missing_terms)} term(s) "
                    f"missing after local repair ({summary_terms})."
                ),
                details={"missing_terms": missing_terms},
            )
        )
```

- [ ] **Step 5: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_hybrid_quality.py tests/test_qa.py -v
```
Expected: PASS.

- [ ] **Step 6: Commit**

```powershell
git add src/dich_truyen_agent/orchestrator/hybrid_quality.py src/dich_truyen_agent/qa.py tests/test_hybrid_quality.py
git commit -m "feat(v2.11): add dialogue-safe semantic chunker and glossary adherence gate"
```

---

### Task 5: `jieba` Pre-Filter Candidate Extractor & `PreWindowGlossaryMiner`

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/hybrid_glossary.py`
- Create: `tests/test_hybrid_glossary.py`

- [ ] **Step 1: Write failing tests in `tests/test_hybrid_glossary.py`**

```python
from __future__ import annotations

from pathlib import Path
from typing import Any

from dich_truyen_agent.models import BookGlossary, GlossaryTerm
from dich_truyen_agent.orchestrator.hybrid_glossary import (
    PreWindowGlossaryMiner,
    append_rejected_candidates,
    extract_window_glossary_candidates,
    load_mined_windows,
    load_rejected_candidates,
    record_mined_window,
)
from dich_truyen_agent.storage import atomic_write_yaml
from datetime import UTC, datetime


def test_extract_candidates_filters_glossary_stoplist_and_caps_snippets(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "book"
    ws.mkdir()
    atomic_write_yaml(
        ws / "glossary.yaml",
        BookGlossary(
            terms={
                "陈平安": GlossaryTerm(
                    translation="Trần Bình An",
                    category="character",
                    source="manual",
                    is_canonical=True,
                )
            }
        ),
    )
    append_rejected_candidates(ws, ["普通词"])

    texts = [
        "陈平安走向青云宗，看见李长生。李长生笑着对李长生说。青云宗很大。普通词普通词。",
        "李长生在青云宗修炼剑诀，遇到了玄铁剑。孤峰出现一次。",
    ]
    cands = extract_window_glossary_candidates(
        texts,
        existing_terms={"陈平安"},
        rejected_terms=load_rejected_candidates(ws),
        snippet_radius=40,
        max_snippets=3,
    )
    surfaces = {c.term for c in cands}
    assert "陈平安" not in surfaces
    assert "普通词" not in surfaces
    assert "青云宗" in surfaces or "玄铁剑" in surfaces
    for c in cands:
        assert len(c.snippets) <= 3


def test_miner_batches_candidates_protects_existing_terms_and_persists_rejected(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "book"
    run_dir = ws / "reports" / "runs" / "r1"
    (ws / "raw").mkdir(parents=True)
    run_dir.mkdir(parents=True)
    atomic_write_yaml(
        ws / "glossary.yaml",
        BookGlossary(
            terms={
                "陈平安": GlossaryTerm(
                    translation="Trần Bình An",
                    category="character",
                    source="manual",
                    is_canonical=True,
                )
            }
        ),
    )
    raw1 = ws / "raw" / "0004-ch4.txt"
    raw1.write_text("陈平安前往青云宗。青云宗山门宏伟。青云宗弟子很多。普通词普通词。", encoding="utf-8")

    prompts: list[str] = []

    class _FakeSession:
        def __init__(self) -> None:
            self.closed = False

        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            prompts.append(prompt)
            # Extract staging YAML path from prompt
            for line in prompt.splitlines():
                if line.startswith("output_yaml:"):
                    out_p = Path(line.split(":", 1)[1].strip())
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_text(
                        "accepted:\n"
                        "  青云宗:\n"
                        "    translation: Thanh Vân Tông\n"
                        "    category: sect\n"
                        "  陈平安:\n"
                        "    translation: SHOULD_NOT_OVERRIDE\n"
                        "    category: character\n"
                        "rejected:\n"
                        "  - 普通词\n",
                        encoding="utf-8",
                    )
            now = datetime.now(UTC)
            return type(
                "Res",
                (),
                {
                    "exit_code": 0,
                    "timed_out": False,
                    "cancelled": False,
                    "started_at": now,
                    "ended_at": now,
                    "failure_detail": None,
                    "data": {"status": "SUCCESS", "context_tokens": 5000, "usage": {}},
                },
            )()

        def close(self) -> None:
            self.closed = True

    miner = PreWindowGlossaryMiner(
        workspace_root=ws,
        run_dir=run_dir,
        model="gemini-4-hydrogen-medium",
        session_factory=lambda: _FakeSession(),
        batch_size=150,
    )
    stats = miner.mine_window(chapter_ids=[4], raw_paths=[raw1])
    assert stats["terms_accepted"] == 1
    assert stats["candidates_rejected"] == 1
    assert "普通词" in load_rejected_candidates(ws)

    # Canonical term must remain untouched
    import yaml

    gl = yaml.safe_load((ws / "glossary.yaml").read_text(encoding="utf-8"))
    assert gl["terms"]["陈平安"]["translation"] == "Trần Bình An"
    assert gl["terms"]["青云宗"]["translation"] == "Thanh Vân Tông"

    record_mined_window(run_dir, 4, 10, stats)
    assert any(w["start_ch"] <= 4 <= w["end_ch"] for w in load_mined_windows(run_dir))
    miner.close()
```

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_hybrid_glossary.py -v
```
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Create `src/dich_truyen_agent/orchestrator/hybrid_glossary.py`**

```python
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any

import jieba.posseg as pseg
import yaml

from dich_truyen_agent.glossary import _load_glossary, prepare_glossary_merge
from dich_truyen_agent.models import GlossaryTerm
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.storage import atomic_write_text, atomic_write_yaml

REJECTED_CANDIDATES_FILENAME = "glossary-rejected-candidates.yaml"
MINED_WINDOWS_FILENAME = "glossary-windows.json"
_PROPER_POS = frozenset({"nr", "ns", "nz", "nt"})
_SUFFIX_RE = re.compile(
    r"[\u4e00-\u9fff]{1,4}(?:宗|门|山|城|剑|诀|阁|殿|谷|峰|岛|湖|江|河|教|派|府|郡|州|国|王|祖|尊|真人|长老|丹|阵|印|塔|楼|观|巷|街|桥|镇)"
)
_CJK_ONLY_RE = re.compile(r"^[\u4e00-\u9fff]{2,8}$")


@dataclass
class GlossaryCandidate:
    """Deterministic pre-filtered glossary candidate with bounded context snippets."""

    term: str
    frequency: int
    matched_suffix: bool = False
    snippets: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "term": self.term,
            "frequency": self.frequency,
            "matched_suffix": self.matched_suffix,
            "snippets": list(self.snippets),
        }


def load_rejected_candidates(workspace_root: Path) -> set[str]:
    path = Path(workspace_root) / REJECTED_CANDIDATES_FILENAME
    if not path.is_file():
        return set()
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return set()
    items = loaded.get("rejected") if isinstance(loaded, dict) else loaded
    if not isinstance(items, list):
        return set()
    return {str(x).strip() for x in items if str(x).strip()}


def append_rejected_candidates(workspace_root: Path, rejected: list[str]) -> None:
    if not rejected:
        return
    existing = load_rejected_candidates(workspace_root)
    merged = sorted(existing | {r.strip() for r in rejected if r and r.strip()})
    path = Path(workspace_root) / REJECTED_CANDIDATES_FILENAME
    atomic_write_text(
        path,
        yaml.safe_dump({"rejected": merged}, allow_unicode=True, sort_keys=False),
    )


def _collect_snippets(
    texts: list[str], term: str, *, radius: int = 40, max_snippets: int = 3
) -> list[str]:
    snippets: list[str] = []
    for txt in texts:
        pos = 0
        while len(snippets) < max_snippets:
            idx = txt.find(term, pos)
            if idx == -1:
                break
            start = max(0, idx - radius)
            end = min(len(txt), idx + len(term) + radius)
            snippet = txt[start:end].replace("\n", " ").strip()
            if snippet not in snippets:
                snippets.append(snippet)
            pos = idx + len(term)
        if len(snippets) >= max_snippets:
            break
    return snippets


def extract_window_glossary_candidates(
    texts: list[str],
    *,
    existing_terms: set[str],
    rejected_terms: set[str],
    snippet_radius: int = 40,
    max_snippets: int = 3,
) -> list[GlossaryCandidate]:
    """Extract proper-noun/suffix CJK candidates unseen in glossary or stop-list."""
    counts: Counter[str] = Counter()
    suffix_hits: set[str] = set()
    excluded = existing_terms | rejected_terms

    for text in texts:
        for pair in pseg.cut(text):
            word = pair.word.strip()
            if (
                pair.flag in _PROPER_POS
                and _CJK_ONLY_RE.match(word)
                and word not in excluded
            ):
                counts[word] += 1
        for m in _SUFFIX_RE.finditer(text):
            word = m.group(0).strip()
            if _CJK_ONLY_RE.match(word) and word not in excluded:
                counts[word] += 1
                suffix_hits.add(word)

    candidates: list[GlossaryCandidate] = []
    for term, freq in counts.items():
        has_suffix = term in suffix_hits
        if freq < 2 and not has_suffix:
            continue
        snippets = _collect_snippets(
            texts, term, radius=snippet_radius, max_snippets=max_snippets
        )
        candidates.append(
            GlossaryCandidate(
                term=term,
                frequency=freq,
                matched_suffix=has_suffix,
                snippets=snippets,
            )
        )
    candidates.sort(key=lambda c: (-int(c.matched_suffix), -c.frequency, c.term))
    return candidates


def load_mined_windows(run_dir: Path) -> list[dict[str, Any]]:
    path = Path(run_dir) / MINED_WINDOWS_FILENAME
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return list(data) if isinstance(data, list) else []
    except Exception:
        return []


def is_chapter_in_mined_window(run_dir: Path, chapter_id: int) -> bool:
    return any(
        int(w.get("start_ch", 0)) <= chapter_id <= int(w.get("end_ch", -1))
        for w in load_mined_windows(run_dir)
    )


def record_mined_window(
    run_dir: Path, start_ch: int, end_ch: int, stats: dict[str, int]
) -> None:
    windows = load_mined_windows(run_dir)
    windows.append({"start_ch": start_ch, "end_ch": end_ch, **stats})
    path = Path(run_dir) / MINED_WINDOWS_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(windows, ensure_ascii=False, indent=2))


def _parse_mining_yaml(
    yaml_path: Path, chapter_id: int
) -> tuple[dict[str, GlossaryTerm], list[str], bool]:
    if not yaml_path.is_file():
        return {}, [], True
    try:
        loaded = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except Exception:
        return {}, [], True
    if not isinstance(loaded, dict):
        return {}, [], True
    accepted_raw = loaded.get("accepted") or {}
    terms: dict[str, GlossaryTerm] = {}
    if isinstance(accepted_raw, dict):
        for term, entry in accepted_raw.items():
            if not isinstance(term, str) or not term.strip() or not isinstance(entry, dict):
                continue
            trans = entry.get("translation")
            if not isinstance(trans, str) or not trans.strip():
                continue
            terms[term.strip()] = GlossaryTerm(
                translation=trans.strip(),
                category=str(entry.get("category") or "other"),
                source=f"chapter_{chapter_id}_proposal",
                is_canonical=False,
                note=entry.get("note") if isinstance(entry.get("note"), str) else None,
                narrator_pronoun=(
                    entry.get("narrator_pronoun")
                    if isinstance(entry.get("narrator_pronoun"), str)
                    else None
                ),
                dialogue_pronouns=(
                    entry.get("dialogue_pronouns")
                    if isinstance(entry.get("dialogue_pronouns"), str)
                    else None
                ),
            )
    rejected = [
        str(x).strip()
        for x in (loaded.get("rejected") or [])
        if isinstance(x, str) and x.strip()
    ]
    return terms, rejected, False


class PreWindowGlossaryMiner:
    """Warm-session agy glossary miner operating on pre-filtered candidate snippets."""

    def __init__(
        self,
        *,
        workspace_root: Path,
        run_dir: Path,
        model: str | None,
        session_factory: Callable[[], Any],
        batch_size: int = 150,
        rotate_context_tokens: int = 120_000,
    ) -> None:
        self.workspace_root = Path(workspace_root)
        self.run_dir = Path(run_dir)
        self.model = model
        self._session_factory = session_factory
        self.batch_size = max(1, batch_size)
        self.rotate_context_tokens = rotate_context_tokens
        self._session: Any = None
        self._last_context_tokens = 0

    def _ensure_session(self) -> Any:
        if self._session is not None and self._last_context_tokens >= self.rotate_context_tokens:
            self.close()
        if self._session is None:
            self._session = self._session_factory()
            self._last_context_tokens = 0
        return self._session

    def close(self) -> None:
        if self._session is not None:
            try:
                self._session.close()
            except Exception:
                pass
            self._session = None
            self._last_context_tokens = 0

    def mine_window(
        self,
        *,
        chapter_ids: list[int],
        raw_paths: list[Path],
        timeout_seconds: float = 600.0,
    ) -> dict[str, int]:
        stats = {
            "candidates_sent": 0,
            "terms_accepted": 0,
            "candidates_rejected": 0,
            "warnings": 0,
        }
        if not chapter_ids or not raw_paths:
            return stats
        paths = workspace_paths(self.workspace_root.parent, self.workspace_root.name)
        glossary = _load_glossary(paths)
        rejected_set = load_rejected_candidates(self.workspace_root)
        texts = [p.read_text(encoding="utf-8") for p in raw_paths if p.is_file()]
        candidates = extract_window_glossary_candidates(
            texts,
            existing_terms=set(glossary.terms.keys()),
            rejected_terms=rejected_set,
        )
        if not candidates:
            return stats

        start_ch, end_ch = min(chapter_ids), max(chapter_ids)
        all_new_terms: dict[str, GlossaryTerm] = {}
        all_rejected: list[str] = []

        for idx in range(0, len(candidates), self.batch_size):
            batch = candidates[idx : idx + self.batch_size]
            stats["candidates_sent"] += len(batch)
            out_yaml = (
                self.run_dir
                / "staging"
                / f"glossary-window-{start_ch}-{end_ch}-b{idx // self.batch_size}.yaml"
            )
            payload_json = json.dumps(
                [c.to_dict() for c in batch], ensure_ascii=False, indent=2
            )
            prompt = (
                "[GLOSSARY MINING — CANDIDATE CONFIRMATION ONLY]\n"
                "Xác nhận candidate nào là tên riêng/thuật ngữ tiểu thuyết MỚI, đặt tên Hán-Việt "
                "và gán `narrator_pronoun` (bắt buộc cho `character`). "
                "KHÔNG sửa term cũ đã có. Ghi kết quả YAML (2 khóa: `accepted`, `rejected`) vào:\n"
                f"output_yaml: {out_yaml.resolve()}\n\n"
                f"Candidates:\n```json\n{payload_json}\n```\n"
            )
            session = self._ensure_session()
            res = session.send_turn(prompt, timeout_seconds=timeout_seconds)
            res_data = res.data if isinstance(getattr(res, "data", None), dict) else {}
            ctx = res_data.get("context_tokens")
            if isinstance(ctx, int) and not isinstance(ctx, bool):
                self._last_context_tokens = ctx
            if (
                getattr(res, "timed_out", False)
                or getattr(res, "cancelled", False)
                or getattr(res, "exit_code", 0) not in (None, 0)
            ):
                stats["warnings"] += 1
                self.close()
                continue
            accepted, rejected, had_err = _parse_mining_yaml(out_yaml, start_ch)
            out_yaml.unlink(missing_ok=True)
            if had_err:
                stats["warnings"] += 1
                continue
            # Strictly keep only terms absent from existing canonical glossary
            for term, gterm in accepted.items():
                if term not in glossary.terms:
                    all_new_terms[term] = gterm
            all_rejected.extend(rejected)

        if all_new_terms:
            merged, _ = prepare_glossary_merge(
                self.workspace_root, start_ch, all_new_terms
            )
            atomic_write_yaml(paths.glossary, merged)
            stats["terms_accepted"] = len(all_new_terms)
        if all_rejected:
            append_rejected_candidates(self.workspace_root, all_rejected)
            stats["candidates_rejected"] = len(set(all_rejected))
        return stats
```

- [ ] **Step 4: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_hybrid_glossary.py -v
```
Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/dich_truyen_agent/orchestrator/hybrid_glossary.py tests/test_hybrid_glossary.py
git commit -m "feat(v2.11): add jieba candidate pre-filter and PreWindowGlossaryMiner"
```

---

### Task 6: `HybridTranslationPipeline` & `graph.py` Integration

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/hybrid.py`
- Modify: `src/dich_truyen_agent/orchestrator/graph.py` (add hybrid branch at start of `translate_node`, ~line 1435)
- Create: `tests/test_hybrid_orchestrator.py`

- [ ] **Step 1: Write failing tests in `tests/test_hybrid_orchestrator.py`**

```python
from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any

import pytest

from dich_truyen_agent.models import (
    BookGlossary,
    BookMetadata,
    BookState,
    ChapterCatalog,
    ChapterCatalogEntry,
    ChapterState,
    GlossaryTerm,
    StageRecord,
    StageStatus,
    TranslationStyle,
)
from dich_truyen_agent.orchestrator.attempts import AttemptJournal
from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
from dich_truyen_agent.orchestrator.models import OrchestratorConfig, RunSummary
from dich_truyen_agent.orchestrator.quota import QuotaDecision
from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerCrashError,
    LocalCompletionResult,
)
from dich_truyen_agent.orchestrator.tracer import ActivityTracer
from dich_truyen_agent.storage import atomic_write_yaml, sha256_file
from dich_truyen_agent.checkpoints import approve_full_crawl
from dich_truyen_agent.crawl_reports import build_crawl_report
from dich_truyen_agent.models import (
    CrawlChapterProfile,
    CrawlIndexProfile,
    CrawlProfile,
    CrawlSettings,
)


def _setup_workspace(tmp_path: Path, chapters: dict[int, str]) -> Path:
    ws = tmp_path / "book"
    (ws / "raw").mkdir(parents=True)
    (ws / "translations").mkdir(parents=True)
    (ws / "staging").mkdir(parents=True)
    (ws / "reports").mkdir(parents=True)
    (ws / "checkpoints").mkdir(parents=True)
    atomic_write_yaml(
        ws / "book.yaml",
        BookMetadata(
            book_slug="book",
            source_url="https://example.com",
            title="Test",
            author="Author",
        ),
    )
    atomic_write_yaml(
        ws / "style.yaml",
        TranslationStyle(name="tien_hiep", description="desc", tone="archaic"),
    )
    atomic_write_yaml(
        ws / "glossary.yaml",
        BookGlossary(
            terms={
                "陈平安": GlossaryTerm(
                    translation="Trần Bình An",
                    category="character",
                    source="manual",
                    is_canonical=True,
                ),
                "剑气": GlossaryTerm(
                    translation="Kiếm Khí", category="cultivation", source="manual"
                ),
                "青云宗": GlossaryTerm(
                    translation="Thanh Vân Tông", category="sect", source="manual"
                ),
                "长生": GlossaryTerm(
                    translation="Trường Sinh", category="cultivation", source="manual"
                ),
            }
        ),
    )
    cat_entries = []
    st_entries = []
    for cid, text in chapters.items():
        rname = f"{cid:04d}-ch{cid}.txt"
        tname = f"{cid:04d}-ch{cid}.txt"
        rpath = ws / "raw" / rname
        rpath.write_text(text, encoding="utf-8")
        cat_entries.append(
            ChapterCatalogEntry(
                chapter_id=cid,
                slug=f"ch{cid}",
                source_url=f"https://example.com/{cid}",
                original_title=f"第{cid}章",
                raw_filename=rname,
                translation_filename=tname,
            )
        )
        st_entries.append(
            ChapterState(
                chapter_id=cid,
                raw=StageRecord(
                    status=StageStatus.COMPLETED,
                    canonical_path=f"raw/{rname}",
                    sha256=sha256_file(rpath),
                ),
            )
        )
    atomic_write_yaml(ws / "chapters.yaml", ChapterCatalog(chapters=cat_entries))
    atomic_write_yaml(ws / "state.yaml", BookState(chapters=st_entries))
    prof = CrawlProfile(
        domain="example.com",
        index=CrawlIndexProfile(chapter_link_selector="a"),
        chapter=CrawlChapterProfile(title_selector="h1", content_selector="#c"),
    )
    rep = build_crawl_report(ws, prof, CrawlSettings(max_chapters=0))
    approve_full_crawl(ws, rep)
    return ws


class _FakeManager:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0
        self.restarted = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1

    def restart(self) -> None:
        self.restarted += 1

    def __enter__(self) -> _FakeManager:
        self.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self.stop()


class _FakeLocalRunner:
    def __init__(self, translate_fn: Any, repair_fn: Any = None) -> None:
        self.translate_fn = translate_fn
        self.repair_fn = repair_fn or (lambda **kw: ([], LocalCompletionResult(content="{}", wall_seconds=0.1)))

    def translate_text(self, **kw: Any) -> LocalCompletionResult:
        return self.translate_fn(**kw)

    def repair_lines(self, **kw: Any) -> tuple[list[dict[str, Any]], LocalCompletionResult]:
        return self.repair_fn(**kw)

    def extract_glossary_local(self, **kw: Any) -> tuple[dict[str, Any], list[str], LocalCompletionResult]:
        return {}, [], LocalCompletionResult(content="{}", wall_seconds=0.1)


def _make_pipeline(ws: Path, cfg: OrchestratorConfig, manager: Any, local: Any, agy_runner: Any = None, quota_guard: Any = None) -> tuple[HybridTranslationPipeline, ActivityTracer]:
    run_dir = ws / "reports" / "runs" / cfg.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    summary = RunSummary(
        run_id=cfg.run_id,
        start_at="auto",
        stop_after="translate",
        selected_span=("auto", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
    )
    tracer = ActivityTracer(run_dir, summary)
    journal = AttemptJournal(run_dir / "attempts.json")
    pipe = HybridTranslationPipeline(
        config=cfg,
        workspace_root=ws,
        run_dir=run_dir,
        tracer=tracer,
        journal=journal,
        agy_runner=agy_runner,
        quota_guard=quota_guard,
        llama_manager=manager,
        llama_runner=local,
    )
    return pipe, tracer


def test_circuit_breaker_pauses_after_3_consecutive_crashes(tmp_path: Path) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
    )
    mgr = _FakeManager()

    def crash(**kw: Any) -> LocalCompletionResult:
        raise LlamaServerCrashError("boom")

    pipe, tracer = _make_pipeline(ws, cfg, mgr, _FakeLocalRunner(crash))
    out = pipe.run_translation_loop()
    assert out["status"] == "paused"
    assert out["error_code"] == "llama_server_repeated_crash"
    assert mgr.restarted >= 1
    assert mgr.stopped >= 1
    assert tracer.summary.hybrid_summary["engine"] == "hybrid"


def test_local_single_shot_and_surgical_repair_promotes_without_agy(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
    )
    mgr = _FakeManager()
    local = _FakeLocalRunner(
        translate_fn=lambda **kw: LocalCompletionResult(
            content="# Chương 1: Mở\n\n" + "Trần Bình An 走. " + "Hắn bước đi. " * 40,
            wall_seconds=1.2,
            completion_tokens=200,
            decode_tok_per_s=60.0,
        ),
        repair_fn=lambda **kw: (
            [{"line": 3, "text": "Trần Bình An bước đi. " + "Hắn bước đi. " * 40}],
            LocalCompletionResult(content="{}", wall_seconds=0.3, completion_tokens=30),
        ),
    )
    pipe, tracer = _make_pipeline(ws, cfg, mgr, local)
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    hs = tracer.summary.hybrid_summary
    assert hs["local_chapters_promoted"]["single_shot"] == 1
    assert hs["local_surgical_repairs"]["succeeded"] == 1
    assert (ws / "reports" / "runs" / cfg.run_id / "hybrid-chapters.jsonl").is_file()


def test_chunk_escalation_uses_lazy_warm_hydrogen_session(tmp_path: Path) -> None:
    # 7,000 CJK chars -> splits into 2 balanced chunks (>6,500 threshold)
    raw = "\n\n".join(["陈平安剑气青云宗长生" + "走" * 3490, "陈平安" + "跑" * 3490])
    ws = _setup_workspace(tmp_path, {1: raw})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="off",
        stop_after="translate",
    )
    calls = {"n": 0}

    def tr_fn(**kw: Any) -> LocalCompletionResult:
        calls["n"] += 1
        if calls["n"] == 1:
            # Missing all 4 terms -> adherence fails (>2 missing after repair)
            return LocalCompletionResult(
                content="# Chương 1: Dài\n\n" + "Hắn đi rất nhanh. " * 300,
                wall_seconds=2.0,
                completion_tokens=1000,
                decode_tok_per_s=58.0,
            )
        return LocalCompletionResult(
            content="Trần Bình An bước đi. " * 300,
            wall_seconds=2.0,
            completion_tokens=1000,
            decode_tok_per_s=58.0,
        )

    esc_prompts: list[str] = []

    class _FakeEscSession:
        def send_turn(self, prompt: str, timeout_seconds: float = 600.0) -> Any:
            esc_prompts.append(prompt)
            for line in prompt.splitlines():
                if line.startswith("output_txt:"):
                    p = Path(line.split(":", 1)[1].strip())
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(
                        "# Chương 1: Dài\n\n"
                        + "Trần Bình An thi triển Kiếm Khí ở Thanh Vân Tông cầu Trường Sinh. " * 120,
                        encoding="utf-8",
                    )
            now = datetime.now(UTC)
            return type(
                "Res",
                (),
                {
                    "exit_code": 0,
                    "timed_out": False,
                    "cancelled": False,
                    "started_at": now,
                    "ended_at": now,
                    "failure_detail": None,
                    "data": {"status": "SUCCESS", "context_tokens": 4000, "usage": {}},
                },
            )()

        def close(self) -> None:
            pass

    class _FakeAgy:
        def open_translation_session(self, **kw: Any) -> _FakeEscSession:
            return _FakeEscSession()

    mgr = _FakeManager()
    pipe, tracer = _make_pipeline(ws, cfg, mgr, _FakeLocalRunner(tr_fn), agy_runner=_FakeAgy())
    out = pipe.run_translation_loop()
    assert out["status"] == "completed"
    assert len(esc_prompts) == 1
    assert tracer.summary.hybrid_summary["local_chunks"]["escalated_to_agy"] == 1
    assert tracer.summary.hybrid_summary["agy_chapters_routed"]["chunk_escalated"] == 1


def test_5h_quota_floor_continues_premined_local_chapter_then_waits_for_agy(
    tmp_path: Path,
) -> None:
    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250, 2: "陈平安" + "跑" * 250})
    cfg = OrchestratorConfig(
        workspace_root=ws,
        engine="hybrid",
        seed_chapters=0,
        hybrid_glossary_mode="agy",
        hybrid_glossary_window_chapters=1,
        stop_after="translate",
    )
    run_dir = ws / "reports" / "runs" / cfg.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    # Mark Ch.1 already mined, Ch.2 NOT mined
    (run_dir / "glossary-windows.json").write_text(
        json.dumps([{"start_ch": 1, "end_ch": 1, "candidates_sent": 0}]),
        encoding="utf-8",
    )

    class _LowQuotaGuard:
        floor_5h = 0.10
        floor_weekly = 0.10

        def probe(self) -> Any:
            return type("Snap", (), {"model_dump": lambda self, mode="json": {}})()

        def evaluate(self, snapshot: Any, model: str | None = None) -> QuotaDecision:
            return QuotaDecision(
                action="wait_5h",
                error_code="quota_5h_floor",
                reason="5h quota low",
            )

    mgr = _FakeManager()
    local = _FakeLocalRunner(
        translate_fn=lambda **kw: LocalCompletionResult(
            content="# Chương 1: Mở\n\n" + "Trần Bình An bước đi. " * 40,
            wall_seconds=1.0,
            completion_tokens=150,
            decode_tok_per_s=60.0,
        )
    )
    pipe, tracer = _make_pipeline(ws, cfg, mgr, local, quota_guard=_LowQuotaGuard())
    out = pipe.run_translation_loop()
    assert tracer.summary.hybrid_summary["local_chapters_promoted"]["single_shot"] == 1
    assert out["status"] == "quota_wait_5h"
    assert mgr.stopped >= 1
```

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_hybrid_orchestrator.py -v
```
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Create `src/dich_truyen_agent/orchestrator/hybrid.py`**

```python
from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any

import yaml

from dich_truyen_agent.glossary import (
    _load_glossary,
    build_chapter_glossary_context,
    prepare_glossary_merge,
    validate_staged_glossary_consistency,
)
from dich_truyen_agent.models import (
    BookState,
    ChapterCatalog,
    OperationStatus,
    StageStatus,
    TranslationSettings,
)
from dich_truyen_agent.orchestrator.attempts import AttemptJournal
from dich_truyen_agent.orchestrator.hybrid_glossary import (
    PreWindowGlossaryMiner,
    append_rejected_candidates,
    extract_window_glossary_candidates,
    is_chapter_in_mined_window,
    load_rejected_candidates,
    record_mined_window,
)
from dich_truyen_agent.orchestrator.hybrid_quality import (
    record_adherence_warning,
    split_chapter_into_semantic_chunks,
    strip_duplicate_continuation_header,
    verify_chunk_translation,
)
from dich_truyen_agent.orchestrator.models import OrchestratorConfig
from dich_truyen_agent.orchestrator.quota import UltraQuotaGuard
from dich_truyen_agent.orchestrator.runners import resolve_model_for_phase
from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerCrashError,
    LlamaServerManager,
    LlamaServerRunner,
    LlamaServerUnavailableError,
)
from dich_truyen_agent.orchestrator.session_budget import count_cjk_chars
from dich_truyen_agent.orchestrator.tracer import ActivityTracer
from dich_truyen_agent.paths import find_project_root, workspace_paths
from dich_truyen_agent.storage import atomic_write_text, atomic_write_yaml, load_yaml_model
from dich_truyen_agent.text_norm import (
    normalize_cjk_punctuation,
    normalize_staged_chapter_header,
)
from dich_truyen_agent.workspace import (
    get_staging_paths,
    next_translation_work_item,
    promote_chapter_translation,
    recover_chapter_promotion,
    verify_staged_chapter,
)

MAX_CONSECUTIVE_LOCAL_CRASHES = 3
MAX_SURGICAL_BAD_LINES = 15
LOCAL_CHUNK_PREV_TAIL_CHARS = 1500
CHAPTER_PREV_TAIL_CHARS = 2500
ESCALATION_ROTATE_TOKENS = 120_000


def _ensure_hybrid_summary(summary: Any, engine: str) -> dict[str, Any]:
    hs = summary.hybrid_summary
    if not isinstance(hs, dict):
        hs = {}
        summary.hybrid_summary = hs
    hs.setdefault("engine", engine)
    hs.setdefault("engine_switches", [])
    hs.setdefault("local_chapters_promoted", {"single_shot": 0, "chunked": 0})
    hs.setdefault("local_chunks", {"total": 0, "repaired": 0, "escalated_to_agy": 0})
    hs.setdefault("local_surgical_repairs", {"attempted": 0, "succeeded": 0})
    hs.setdefault("glossary_adherence_warnings", 0)
    hs.setdefault(
        "agy_chapters_routed",
        {
            "seed": 0,
            "extreme_length": 0,
            "chunk_escalated": 0,
            "chapter_escalated": 0,
        },
    )
    hs.setdefault(
        "glossary_windows_mined",
        {
            "windows": 0,
            "candidates_sent": 0,
            "terms_accepted": 0,
            "candidates_rejected": 0,
            "warnings": 0,
        },
    )
    hs.setdefault("local_avg_decode_tok_per_s", 0.0)
    hs.setdefault("local_avg_wall_seconds", 0.0)
    hs.setdefault("local_total_completion_tokens", 0)
    return hs


def _format_glossary_yaml(ctx: Any) -> str:
    if not getattr(ctx, "terms", None):
        return ""
    payload = {
        term: {
            k: v
            for k, v in entry.model_dump(mode="json").items()
            if k != "source" and v is not None and v != [] and not (k == "is_canonical" and v is False)
        }
        for term, entry in ctx.terms.items()
    }
    return yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)


def _apply_line_patches(text: str, patches: list[dict[str, Any]]) -> str:
    lines = text.splitlines()
    for p in patches:
        idx = int(p["line"]) - 1
        if 0 <= idx < len(lines):
            lines[idx] = str(p["text"])
    return "\n".join(lines)


class HybridTranslationPipeline:
    """Orchestrates hybrid translation combining loopback llama-server and agy."""

    def __init__(
        self,
        *,
        config: OrchestratorConfig,
        workspace_root: Path,
        run_dir: Path,
        tracer: ActivityTracer,
        journal: AttemptJournal,
        agy_runner: Any = None,
        quota_guard: UltraQuotaGuard | None = None,
        llama_manager: Any = None,
        llama_runner: Any = None,
    ) -> None:
        self.config = config
        self.workspace_root = Path(workspace_root)
        self.paths = workspace_paths(
            self.workspace_root.parent, self.workspace_root.name
        )
        self.run_dir = Path(run_dir)
        self.tracer = tracer
        self.journal = journal
        self.agy_runner = agy_runner
        self.quota_guard = quota_guard
        self.llama_manager = llama_manager or LlamaServerManager(
            base_url=config.llama_url,
            llama_bin=config.llama_bin,
            llama_model=config.llama_model,
            llama_mtp_model=config.llama_mtp_model,
            n_cpu_moe=config.llama_n_cpu_moe,
            autostart=config.llama_autostart,
            log_path=self.run_dir / "harness" / "llama_server.log",
        )
        self.llama_runner = llama_runner or LlamaServerRunner(
            base_url=config.llama_url,
            timeout_seconds=float(config.translation_timeout_seconds),
        )
        self._consecutive_crashes = 0
        self._esc_session: Any = None
        self._esc_context_tokens = 0
        self._mining_session_owner: PreWindowGlossaryMiner | None = None
        self._decode_samples: list[float] = []
        self._wall_samples: list[float] = []
        self._chapters_log = self.run_dir / "hybrid-chapters.jsonl"
        self.hs = _ensure_hybrid_summary(self.tracer.summary, "hybrid")
        self.hs["engine"] = "hybrid"

    def _load_style_data(self) -> dict[str, Any]:
        if not self.paths.style.is_file():
            return {"name": "general", "tone": "neutral"}
        loaded = yaml.safe_load(self.paths.style.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {"name": "general", "tone": ""}

    def _check_agy_quota(self, phase: str, model: str | None) -> dict[str, Any] | None:
        if self.quota_guard is None:
            return None
        snapshot = self.quota_guard.probe()
        self.tracer.record_quota_snapshot(snapshot)
        decision = self.quota_guard.evaluate(snapshot, model=model)
        if decision.action == "proceed":
            return None
        reset_iso = decision.reset_time.isoformat() if decision.reset_time else None
        status = "quota_wait_5h" if decision.action == "wait_5h" else "paused"
        return {
            "status": status,
            "phase": phase,
            "error_code": decision.error_code,
            "error_message": decision.reason,
            "quota_reset_at": reset_iso,
            "quota_pause_reason": decision.reason,
        }

    def _close_aux_sessions(self) -> None:
        if self._esc_session is not None:
            try:
                self._esc_session.close()
            except Exception:
                pass
            self._esc_session = None
            self._esc_context_tokens = 0
        if self._mining_session_owner is not None:
            self._mining_session_owner.close()
            self._mining_session_owner = None

    def _record_local_invocation(
        self,
        *,
        chapter_id: int,
        subphase: str,
        res: Any,
        status: str = "completed",
        failure_reason: str | None = None,
    ) -> None:
        if res is not None:
            if res.decode_tok_per_s > 0:
                self._decode_samples.append(res.decode_tok_per_s)
            if res.wall_seconds > 0:
                self._wall_samples.append(res.wall_seconds)
            self.hs["local_total_completion_tokens"] += int(res.completion_tokens or 0)
            if self._decode_samples:
                self.hs["local_avg_decode_tok_per_s"] = round(
                    sum(self._decode_samples) / len(self._decode_samples), 2
                )
            if self._wall_samples:
                self.hs["local_avg_wall_seconds"] = round(
                    sum(self._wall_samples) / len(self._wall_samples), 2
                )
        inv: dict[str, Any] = {
            "phase": "chapter_translation",
            "subphase": subphase,
            "backend": "llama_server",
            "chapter_id": chapter_id,
            "status": status,
        }
        if res is not None:
            inv["duration_seconds"] = res.wall_seconds
            inv["usage"] = {
                "input_tokens": res.prompt_tokens,
                "output_tokens": res.completion_tokens,
                "total_tokens": res.prompt_tokens + res.completion_tokens,
            }
        if failure_reason:
            inv["failure_reason"] = failure_reason
        self.tracer.record_invocation(inv)

    def _append_chapter_log(self, entry: dict[str, Any]) -> None:
        self._chapters_log.parent.mkdir(parents=True, exist_ok=True)
        with self._chapters_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _call_local_with_crash_breaker(self, fn: Any) -> tuple[Any, dict[str, Any] | None]:
        restarted = False
        while True:
            try:
                out = fn()
                self._consecutive_crashes = 0
                return out, None
            except LlamaServerCrashError as exc:
                self._consecutive_crashes += 1
                if self._consecutive_crashes >= MAX_CONSECUTIVE_LOCAL_CRASHES:
                    return None, {
                        "status": "paused",
                        "phase": "translate",
                        "error_code": "llama_server_repeated_crash",
                        "error_message": (
                            f"llama-server crashed {self._consecutive_crashes} consecutive times: {exc}"
                        ),
                    }
                if restarted:
                    return None, {
                        "status": "paused",
                        "phase": "translate",
                        "error_code": "llama_server_repeated_crash",
                        "error_message": f"llama-server crashed again after restart: {exc}",
                    }
                restarted = True
                try:
                    self.llama_manager.restart()
                except LlamaServerCrashError as r_exc:
                    self._consecutive_crashes += 1
                    if self._consecutive_crashes >= MAX_CONSECUTIVE_LOCAL_CRASHES:
                        return None, {
                            "status": "paused",
                            "phase": "translate",
                            "error_code": "llama_server_repeated_crash",
                            "error_message": f"llama-server restart failed repeatedly: {r_exc}",
                        }

    def _get_escalation_session(self) -> Any:
        if (
            self._esc_session is not None
            and self._esc_context_tokens >= ESCALATION_ROTATE_TOKENS
        ):
            self._esc_session.close()
            self._esc_session = None
            self._esc_context_tokens = 0
        if self._esc_session is None:
            model = self.config.translation_model or "gemini-4-hydrogen-medium"
            self._esc_session = self.agy_runner.open_translation_session(
                workspace=self.workspace_root,
                model=model,
                run_id=self.config.run_id,
                timeout_seconds=self.config.translation_timeout_seconds,
            )
            self._esc_context_tokens = 0
        return self._esc_session

    def _escalate_chunk_to_agy(
        self,
        *,
        chapter_id: int,
        chunk_idx: int,
        raw_chunk: str,
        glossary_yaml: str,
        prev_tail_text: str,
        is_continuation: bool,
    ) -> tuple[str | None, dict[str, Any] | None]:
        if self.agy_runner is None or not hasattr(
            self.agy_runner, "open_translation_session"
        ):
            return None, None
        q_stop = self._check_agy_quota("translate", self.config.translation_model)
        if q_stop is not None:
            return None, q_stop
        out_txt = (
            self.run_dir
            / "staging"
            / f"chuong-{chapter_id:04d}-chunk-{chunk_idx:02d}-staged.txt"
        )
        out_txt.parent.mkdir(parents=True, exist_ok=True)
        heading_rule = (
            "Không lặp lại tiêu đề chương."
            if is_continuation
            else f"Dòng 1 bắt buộc `# Chương {chapter_id}: <Tiêu đề Hán-Việt>`, dòng 2 để trống."
        )
        prompt = (
            "[CHUNK ESCALATION]\n"
            f"Dịch đoạn {chunk_idx + 1} của chương {chapter_id}. {heading_rule}\n"
            f"Ghi bản dịch thuần tiếng Việt vào:\noutput_txt: {out_txt.resolve()}\n\n"
            f"Glossary:\n```yaml\n{glossary_yaml}\n```\n\n"
            f"Prev tail:\n{prev_tail_text}\n\n"
            f"Raw chunk:\n{raw_chunk}\n"
        )
        session = self._get_escalation_session()
        res = session.send_turn(
            prompt, timeout_seconds=self.config.translation_timeout_seconds
        )
        res_data = res.data if isinstance(getattr(res, "data", None), dict) else {}
        ctx = res_data.get("context_tokens")
        if isinstance(ctx, int) and not isinstance(ctx, bool):
            self._esc_context_tokens = ctx
        if (
            getattr(res, "exit_code", 0) not in (None, 0)
            or getattr(res, "timed_out", False)
            or not out_txt.is_file()
        ):
            return None, None
        text = out_txt.read_text(encoding="utf-8")
        out_txt.unlink(missing_ok=True)
        return text, None

    def _translate_full_chapter_via_agy(
        self,
        *,
        chapter_id: int,
        work_data: dict[str, Any],
        is_seed: bool,
        is_extreme: bool,
    ) -> tuple[bool, dict[str, Any] | None]:
        if self.agy_runner is None:
            return False, {
                "status": "blocked",
                "phase": "translate",
                "error_message": f"agy runner unavailable for chapter {chapter_id} escalation",
            }
        start_attempt = 1 if (is_seed or is_extreme) else 2
        for attempt in range(start_attempt, self.config.max_chapter_attempts + 1):
            model = resolve_model_for_phase(
                "chapter_translation",
                global_model=self.config.global_model,
                translation_model=self.config.translation_model,
                escalation_model=self.config.escalation_model,
                fallback_model=self.config.fallback_model,
                chapter_id=chapter_id,
                attempt=attempt,
                seed_chapters=self.config.seed_chapters,
            )
            q_stop = self._check_agy_quota("translate", model)
            if q_stop is not None:
                return False, q_stop
            staged_txt, staged_yaml = get_staging_paths(
                self.paths, chapter_id, run_id=self.config.run_id, attempt=attempt
            )
            staged_txt.parent.mkdir(parents=True, exist_ok=True)
            prompt = (
                f"Translate chapter {chapter_id}: {work_data.get('original_title', '')}\n"
                f"raw_path: {work_data.get('raw_path')}\n"
                f"style_path: {work_data.get('style_path')}\n"
                f"glossary_context_path: {work_data.get('glossary_context_path') or 'null'}\n"
                f"prev_tail_path: {work_data.get('prev_tail_path') or 'null'}\n"
                f"staged_txt: {staged_txt}\n"
                f"staged_yaml: {staged_yaml}\n"
            )
            if hasattr(self.agy_runner, "open_translation_session"):
                sess = self.agy_runner.open_translation_session(
                    workspace=self.workspace_root,
                    model=model,
                    run_id=self.config.run_id,
                    timeout_seconds=self.config.translation_timeout_seconds,
                )
                try:
                    res = sess.send_turn(
                        prompt, timeout_seconds=self.config.translation_timeout_seconds
                    )
                finally:
                    sess.close()
            else:
                res = self.agy_runner.run_phase(
                    phase="chapter_translation",
                    workspace=self.workspace_root,
                    prompt=prompt,
                    model=model,
                    timeout_seconds=self.config.translation_timeout_seconds,
                )
            if getattr(res, "exit_code", 0) == 0 and staged_txt.is_file():
                prom = promote_chapter_translation(
                    self.workspace_root,
                    chapter_id,
                    run_id=self.config.run_id,
                    attempt=attempt,
                    staged_txt_path=staged_txt,
                    staged_yaml_path=staged_yaml,
                )
                if prom.status is OperationStatus.OK:
                    return True, None
        return False, {
            "status": "blocked",
            "phase": "translate",
            "error_message": f"chapter {chapter_id} failed all agy fallback attempts",
        }

    def _maybe_mine_window(
        self, catalog: ChapterCatalog, bstate: BookState, current_cid: int
    ) -> dict[str, Any] | None:
        if self.config.hybrid_glossary_mode != "agy":
            return None
        if is_chapter_in_mined_window(self.run_dir, current_cid):
            return None
        if self.agy_runner is None or not hasattr(
            self.agy_runner, "open_translation_session"
        ):
            return None
        q_stop = self._check_agy_quota("translate", self.config.translation_model)
        if q_stop is not None:
            return q_stop

        state_by_id = {c.chapter_id: c for c in bstate.chapters}
        window_ids: list[int] = []
        window_paths: list[Path] = []
        for ch in catalog.chapters:
            if ch.chapter_id < current_cid:
                continue
            if self.config.seed_chapters > 0 and ch.chapter_id <= self.config.seed_chapters:
                continue
            st = state_by_id.get(ch.chapter_id)
            if st and st.translation.status is StageStatus.COMPLETED:
                continue
            raw_p = self.paths.raw / ch.raw_filename
            if not raw_p.is_file():
                break
            window_ids.append(ch.chapter_id)
            window_paths.append(raw_p)
            if len(window_ids) >= self.config.hybrid_glossary_window_chapters:
                break

        if not window_ids:
            return None
        if self._mining_session_owner is None:
            model = self.config.translation_model or "gemini-4-hydrogen-medium"
            self._mining_session_owner = PreWindowGlossaryMiner(
                workspace_root=self.workspace_root,
                run_dir=self.run_dir,
                model=model,
                session_factory=lambda: self.agy_runner.open_translation_session(
                    workspace=self.workspace_root,
                    model=model,
                    run_id=self.config.run_id,
                    timeout_seconds=min(600, self.config.translation_timeout_seconds),
                ),
                batch_size=self.config.hybrid_glossary_batch_candidates,
            )
        stats = self._mining_session_owner.mine_window(
            chapter_ids=window_ids, raw_paths=window_paths
        )
        record_mined_window(self.run_dir, window_ids[0], window_ids[-1], stats)
        gm = self.hs["glossary_windows_mined"]
        gm["windows"] += 1
        gm["candidates_sent"] += stats["candidates_sent"]
        gm["terms_accepted"] += stats["terms_accepted"]
        gm["candidates_rejected"] += stats["candidates_rejected"]
        gm["warnings"] += stats["warnings"]
        return None

    def run_translation_loop(self) -> dict[str, Any]:
        project_root = find_project_root(self.workspace_root)
        try:
            snapshot_interval = TranslationSettings(
                _env_file=project_root / ".env"
            ).glossary_snapshot_interval
        except Exception:
            snapshot_interval = 50
        style_data = self._load_style_data()

        try:
            try:
                self.llama_manager.start()
            except LlamaServerUnavailableError as exc:
                return {
                    "status": "blocked",
                    "phase": "translate",
                    "error_code": "llama_server_unavailable",
                    "error_message": str(exc),
                }
            except LlamaServerCrashError as exc:
                return {
                    "status": "paused",
                    "phase": "translate",
                    "error_code": "llama_server_repeated_crash",
                    "error_message": str(exc),
                }

            while True:
                catalog = load_yaml_model(self.paths.chapters, ChapterCatalog)
                for ch in catalog.chapters:
                    if (self.paths.reports / f"promotion-journal-{ch.chapter_id}.yaml").is_file():
                        rec = recover_chapter_promotion(self.workspace_root, ch.chapter_id)
                        if rec.status is not OperationStatus.OK:
                            return {"status": "blocked", "phase": "translate", "error_message": rec.reason}

                work_res = next_translation_work_item(
                    self.workspace_root,
                    run_id=self.config.run_id,
                    attempt=1,
                    include_glossary_context=False,
                )
                if work_res.status is not OperationStatus.OK:
                    return {"status": "blocked", "phase": "translate", "error_message": work_res.reason}
                work_data = work_res.data
                if work_data.get("state") == "completed":
                    return {
                        "status": "completed" if self.config.stop_after == "translate" else "running",
                        "phase": "translate" if self.config.stop_after == "translate" else "qa",
                    }

                cid = int(work_data["chapter_id"])
                bstate = load_yaml_model(self.paths.state, BookState)
                raw_path = Path(work_data["raw_path"])
                raw_text = raw_path.read_text(encoding="utf-8")
                raw_cjk = count_cjk_chars(raw_text)

                is_seed = self.config.seed_chapters > 0 and cid <= self.config.seed_chapters
                is_extreme = (
                    self.config.hybrid_max_local_cjk > 0
                    and raw_cjk > self.config.hybrid_max_local_cjk
                )
                if is_seed or is_extreme:
                    key = "seed" if is_seed else "extreme_length"
                    self.hs["agy_chapters_routed"][key] += 1
                    ok, stop = self._translate_full_chapter_via_agy(
                        chapter_id=cid,
                        work_data=work_data,
                        is_seed=is_seed,
                        is_extreme=is_extreme,
                    )
                    if stop is not None:
                        return stop
                    if ok:
                        self._append_chapter_log({"chapter_id": cid, "route": key, "raw_cjk": raw_cjk})
                        continue
                    return {"status": "blocked", "phase": "translate", "error_message": f"chapter {cid} failed"}

                mine_stop = self._maybe_mine_window(catalog, bstate, cid)
                if mine_stop is not None:
                    return mine_stop

                # Single-shot vs balanced semantic chunking
                is_chunked = raw_cjk > self.config.hybrid_chunk_threshold_cjk
                chunks = (
                    split_chapter_into_semantic_chunks(
                        raw_text, target_cjk=self.config.hybrid_chunk_target_cjk
                    )
                    if is_chunked
                    else [raw_text]
                )
                prev_tail_chapter = ""
                prev_path_str = work_data.get("prev_translation_path")
                if prev_path_str and Path(prev_path_str).is_file():
                    prev_tail_chapter = Path(prev_path_str).read_text(encoding="utf-8")[
                        -CHAPTER_PREV_TAIL_CHARS:
                    ]

                translated_chunks: list[str] = []
                ch_adherence_warnings: list[dict[str, str]] = []
                ch_escalated_chunks = 0
                ch_repaired_chunks = 0
                need_full_agy = False
                prev_chunk_tail = prev_tail_chapter

                for idx, chunk_raw in enumerate(chunks):
                    self.hs["local_chunks"]["total"] += 1
                    ctx = build_chapter_glossary_context(
                        self.workspace_root, cid, chunk_raw
                    )
                    ctx_yaml = _format_glossary_yaml(ctx)
                    is_cont = idx > 0
                    res, stop = self._call_local_with_crash_breaker(
                        lambda c=chunk_raw, cy=ctx_yaml, pt=prev_chunk_tail, ic=is_cont: self.llama_runner.translate_text(
                            chapter_id=cid,
                            style_data=style_data,
                            glossary_context_text=cy,
                            prev_tail_text=pt,
                            raw_text=c,
                            is_continuation=ic,
                        )
                    )
                    if stop is not None:
                        return stop
                    self._record_local_invocation(
                        chapter_id=cid,
                        subphase="chunk" if is_chunked else "translate",
                        res=res,
                    )
                    text = res.content
                    if is_cont:
                        text = strip_duplicate_continuation_header(text)
                    ver = verify_chunk_translation(
                        chunk_raw, text, ctx, is_continuation=is_cont
                    )

                    if not ver.ok and ver.length_ratio_ok and 0 < len(ver.bad_lines) <= MAX_SURGICAL_BAD_LINES:
                        self.hs["local_surgical_repairs"]["attempted"] += 1
                        (patches, rep_res), stop = self._call_local_with_crash_breaker(
                            lambda bl=ver.bad_lines, cy=ctx_yaml: self.llama_runner.repair_lines(
                                chapter_id=cid,
                                bad_lines=bl,
                                glossary_context_text=cy,
                                style_data=style_data,
                            )
                        )
                        if stop is not None:
                            return stop
                        self._record_local_invocation(
                            chapter_id=cid, subphase="local_repair", res=rep_res
                        )
                        if patches:
                            text = _apply_line_patches(text, patches)
                        ver = verify_chunk_translation(
                            chunk_raw, text, ctx, is_continuation=is_cont
                        )
                        if ver.ok or (
                            ver.length_ratio_ok
                            and ver.cjk_char_count == 0
                            and not ver.quote_unbalanced
                            and len(ver.missing_terms) <= 2
                        ):
                            self.hs["local_surgical_repairs"]["succeeded"] += 1
                            self.hs["local_chunks"]["repaired"] += 1
                            ch_repaired_chunks += 1

                    # Accept <=2 missing terms after repair as warning; escalate otherwise
                    adherence_acceptable = (
                        ver.length_ratio_ok
                        and ver.cjk_char_count == 0
                        and not ver.quote_unbalanced
                        and len(ver.missing_terms) <= 2
                    )
                    if adherence_acceptable:
                        if ver.missing_terms:
                            ch_adherence_warnings.extend(ver.missing_terms)
                    else:
                        esc_text, q_stop = self._escalate_chunk_to_agy(
                            chapter_id=cid,
                            chunk_idx=idx,
                            raw_chunk=chunk_raw,
                            glossary_yaml=ctx_yaml,
                            prev_tail_text=prev_chunk_tail,
                            is_continuation=is_cont,
                        )
                        if q_stop is not None:
                            return q_stop
                        if esc_text is None:
                            need_full_agy = True
                            break
                        text = strip_duplicate_continuation_header(esc_text) if is_cont else esc_text
                        ch_escalated_chunks += 1
                        self.hs["local_chunks"]["escalated_to_agy"] += 1

                    translated_chunks.append(text.strip())
                    prev_chunk_tail = text[-LOCAL_CHUNK_PREV_TAIL_CHARS:]

                if not need_full_agy:
                    joined = "\n\n".join(translated_chunks)
                    joined = normalize_cjk_punctuation(joined)
                    joined = normalize_staged_chapter_header(joined, cid)
                    staged_txt, staged_yaml = get_staging_paths(
                        self.paths, cid, run_id=self.config.run_id, attempt=1
                    )
                    staged_txt.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_text(staged_txt, joined)
                    v_res = verify_staged_chapter(
                        self.workspace_root, cid, run_id=self.config.run_id, attempt=1, staged_txt_path=staged_txt
                    )
                    g_res = validate_staged_glossary_consistency(
                        self.workspace_root, cid, {}, joined, raw_path
                    )
                    if v_res.status is OperationStatus.OK and g_res.status is OperationStatus.OK:
                        prom = promote_chapter_translation(
                            self.workspace_root,
                            cid,
                            run_id=self.config.run_id,
                            attempt=1,
                            staged_txt_path=staged_txt,
                            staged_yaml_path=staged_yaml,
                            snapshot_interval=snapshot_interval,
                        )
                        if prom.status is OperationStatus.OK:
                            if ch_adherence_warnings:
                                self.hs["glossary_adherence_warnings"] += 1
                                record_adherence_warning(
                                    self.workspace_root, cid, ch_adherence_warnings
                                )
                            if ch_escalated_chunks > 0:
                                self.hs["agy_chapters_routed"]["chunk_escalated"] += 1
                            bucket = "chunked" if is_chunked else "single_shot"
                            self.hs["local_chapters_promoted"][bucket] += 1
                            self._append_chapter_log(
                                {
                                    "chapter_id": cid,
                                    "route": bucket,
                                    "raw_cjk": raw_cjk,
                                    "chunks": len(chunks),
                                    "repaired_chunks": ch_repaired_chunks,
                                    "escalated_chunks": ch_escalated_chunks,
                                    "adherence_warnings": len(ch_adherence_warnings),
                                }
                            )
                            if self.config.hybrid_glossary_mode == "local":
                                self._mine_local_chapter_glossary(cid, raw_text)
                            self.tracer.write_summary()
                            continue
                    need_full_agy = True

                # Step 4: full-chapter agy retry ladder
                self.hs["agy_chapters_routed"]["chapter_escalated"] += 1
                ok, stop = self._translate_full_chapter_via_agy(
                    chapter_id=cid,
                    work_data=work_data,
                    is_seed=False,
                    is_extreme=False,
                )
                if stop is not None:
                    return stop
                if not ok:
                    return {
                        "status": "blocked",
                        "phase": "translate",
                        "error_message": f"chapter {cid} failed hybrid pipeline and agy fallback",
                    }
                self._append_chapter_log(
                    {"chapter_id": cid, "route": "chapter_escalated", "raw_cjk": raw_cjk}
                )
                self.tracer.write_summary()
        finally:
            self._close_aux_sessions()
            self.llama_manager.stop()
            self.tracer.write_summary()

    def _mine_local_chapter_glossary(self, chapter_id: int, raw_text: str) -> None:
        try:
            glossary = _load_glossary(self.paths)
            rejected = load_rejected_candidates(self.workspace_root)
            cands = extract_window_glossary_candidates(
                [raw_text], existing_terms=set(glossary.terms.keys()), rejected_terms=rejected
            )
            if not cands:
                return
            terms, new_rej, res = self.llama_runner.extract_glossary_local(
                chapter_id=chapter_id,
                candidates=[c.to_dict() for c in cands[: self.config.hybrid_glossary_batch_candidates]],
                existing_glossary_text="",
            )
            self._record_local_invocation(
                chapter_id=chapter_id, subphase="local_glossary", res=res
            )
            new_only = {k: v for k, v in terms.items() if k not in glossary.terms}
            if new_only:
                merged, _ = prepare_glossary_merge(
                    self.workspace_root, chapter_id, new_only
                )
                atomic_write_yaml(self.paths.glossary, merged)
            if new_rej:
                append_rejected_candidates(self.workspace_root, new_rej)
        except Exception:
            self.hs["glossary_windows_mined"]["warnings"] += 1
```

- [ ] **Step 4: Wire `HybridTranslationPipeline` into `translate_node` in `src/dich_truyen_agent/orchestrator/graph.py`**

Right at the start of `translate_node(state)` (after `run_id = state["run_id"]` and `run_dir = Path(state["run_dir"])`, before creating `session`):

```python
        if config is not None and config.engine == "hybrid":
            from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline

            active_j = journal or AttemptJournal(run_dir / "attempts.json")
            hybrid_pipe = HybridTranslationPipeline(
                config=config,
                workspace_root=workspace_root,
                run_dir=run_dir,
                tracer=tracer
                or ActivityTracer(
                    run_dir,
                    RunSummary(
                        run_id=run_id,
                        start_at=config.start_at,
                        stop_after=config.stop_after,
                        selected_span=(config.start_at, config.stop_after),
                        current_phase="translate",
                        requested_formats=config.formats,
                    ),
                ),
                journal=active_j,
                agy_runner=runner,
                quota_guard=active_quota_guard,
            )
            return hybrid_pipe.run_translation_loop()
```

- [ ] **Step 5: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_hybrid_orchestrator.py tests/test_orchestrator_translation_graph.py -v
```
Expected: PASS.

- [ ] **Step 6: Commit**

```powershell
git add src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/graph.py tests/test_hybrid_orchestrator.py
git commit -m "feat(v2.11): add HybridTranslationPipeline with 4-step ladder, circuit breaker, and 5h quota deferral"
```

---

### Task 7: CLI Flags & Bidirectional `agy` ↔ `hybrid` Pause/Resume Switching

**Files:**
- Modify: `src/dich_truyen_agent/cli.py`
- Modify: `src/dich_truyen_agent/orchestrator/orchestrator.py`
- Modify: `tests/test_hybrid_orchestrator.py`

- [ ] **Step 1: Write failing tests for CLI `--resume --engine` and bidirectional switching**

Append to `tests/test_hybrid_orchestrator.py`:

```python
def test_cli_allows_engine_override_on_resume_and_orchestrator_switches_both_ways(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dich_truyen_agent import cli
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.models import RunOutcome

    ws = _setup_workspace(tmp_path, {1: "陈平安" + "走" * 250})
    captured: dict[str, Any] = {}

    class _FakeOrch:
        def resume(
            self,
            workspace_root: Path,
            decision: str | None = None,
            *,
            engine_override: str | None = None,
            hybrid_overrides: dict[str, Any] | None = None,
        ) -> RunOutcome:
            captured["engine_override"] = engine_override
            captured["hybrid_overrides"] = hybrid_overrides
            return RunOutcome(
                status="completed",
                run_id="00000000-0000-0000-0000-000000000001",
                selected_span=("auto", "export"),
                current_phase="export",
                exit_code=0,
            )

    monkeypatch.setattr(cli, "BookOrchestrator", lambda: _FakeOrch())
    args = cli.build_parser().parse_args(
        [
            "orchestrate",
            "--workspace",
            str(ws),
            "--resume",
            "--engine",
            "hybrid",
            "--hybrid-glossary-mode",
            "local",
            "--llama-n-cpu-moe",
            "15",
            "--llama-no-autostart",
        ]
    )
    out = cli.run_orchestrate(args)
    assert out.exit_code == 0
    assert captured["engine_override"] == "hybrid"
    assert captured["hybrid_overrides"]["hybrid_glossary_mode"] == "local"
    assert captured["hybrid_overrides"]["llama_n_cpu_moe"] == 15
    assert captured["hybrid_overrides"]["llama_autostart"] is False

    # Now test real BookOrchestrator.resume() policy rewrite & engine_switches audit
    orch = BookOrchestrator()
    run_id = "11111111-1111-1111-1111-111111111111"
    run_dir = ws / "reports" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    orch._save_manifest(
        ws,
        {
            "current_run_id": run_id,
            "status": "paused",
            "start_at": "translate",
            "stop_after": "translate",
            "selected_span": ["translate", "translate"],
        },
    )
    # Create minimal paused checkpoint & summary
    summary = RunSummary(
        run_id=run_id,
        status="paused",
        start_at="translate",
        stop_after="translate",
        selected_span=("translate", "translate"),
        current_phase="translate",
        requested_formats=["epub"],
        run_policy={"engine": "agy"},
    )
    (run_dir / "run_summary.json").write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    import sqlite3
    sqlite3.connect(str(run_dir / "checkpoint.sqlite")).close()

    monkeypatch.setattr(
        "dich_truyen_agent.orchestrator.orchestrator.GraphRunner",
        lambda **kw: type(
            "GR",
            (),
            {
                "graph": type("G", (), {"get_state": lambda self, cfg: type("S", (), {"tasks": []})()})(),
                "run": lambda self, resume_decision=None: RunOutcome(
                    status="paused",
                    run_id=run_id,
                    selected_span=("translate", "translate"),
                    current_phase="translate",
                    exit_code=2,
                ),
            },
        )(),
    )

    # agy -> hybrid
    orch.resume(ws, engine_override="hybrid", hybrid_overrides={"hybrid_glossary_mode": "off"})
    saved = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert saved["run_policy"]["engine"] == "hybrid"
    assert saved["run_policy"]["hybrid_glossary_mode"] == "off"
    assert saved["hybrid_summary"]["engine_switches"][-1]["from_engine"] == "agy"
    assert saved["hybrid_summary"]["engine_switches"][-1]["to_engine"] == "hybrid"

    # hybrid -> agy
    orch.resume(ws, engine_override="agy")
    saved2 = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert saved2["run_policy"]["engine"] == "agy"
    assert saved2["hybrid_summary"]["engine_switches"][-1]["from_engine"] == "hybrid"
    assert saved2["hybrid_summary"]["engine_switches"][-1]["to_engine"] == "agy"
```

- [ ] **Step 2: Run test to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_hybrid_orchestrator.py -k "switches_both_ways" -v
```
Expected: FAIL (`unrecognized arguments: --engine`).

- [ ] **Step 3: Add 13 CLI flags and resume passthrough to `src/dich_truyen_agent/cli.py`**

In `build_parser()` (inside `orch` subparser, right after `--quota-auto-wait-5h`):

```python
    orch.add_argument("--engine", choices=["agy", "hybrid"], default=None)
    orch.add_argument("--llama-url", type=str, default=None)
    orch.add_argument("--llama-bin", type=str, default=None)
    orch.add_argument("--llama-model", type=str, default=None)
    orch.add_argument("--llama-mtp-model", type=str, default=None)
    orch.add_argument("--llama-n-cpu-moe", type=int, default=None)
    orch.add_argument(
        "--llama-no-autostart",
        dest="llama_no_autostart",
        action="store_true",
        default=False,
    )
    orch.add_argument("--hybrid-chunk-threshold", type=int, default=None)
    orch.add_argument("--hybrid-chunk-target", type=int, default=None)
    orch.add_argument("--hybrid-max-local-cjk", type=int, default=None)
    orch.add_argument(
        "--hybrid-glossary-mode",
        choices=["agy", "local", "off"],
        default=None,
    )
    orch.add_argument("--hybrid-glossary-window-chapters", type=int, default=None)
    orch.add_argument("--hybrid-glossary-batch-candidates", type=int, default=None)
```

In `run_orchestrate()`:
1. Collect `hybrid_overrides` explicitly (NOT added to `explicit_overrides` blocker list on `--resume`):
```python
    hybrid_overrides: dict[str, Any] = {}
    if getattr(args, "llama_url", None) is not None:
        hybrid_overrides["llama_url"] = args.llama_url
    if getattr(args, "llama_bin", None) is not None:
        hybrid_overrides["llama_bin"] = args.llama_bin
    if getattr(args, "llama_model", None) is not None:
        hybrid_overrides["llama_model"] = args.llama_model
    if getattr(args, "llama_mtp_model", None) is not None:
        hybrid_overrides["llama_mtp_model"] = args.llama_mtp_model
    if getattr(args, "llama_n_cpu_moe", None) is not None:
        hybrid_overrides["llama_n_cpu_moe"] = args.llama_n_cpu_moe
    if getattr(args, "llama_no_autostart", False):
        hybrid_overrides["llama_autostart"] = False
    if getattr(args, "hybrid_chunk_threshold", None) is not None:
        hybrid_overrides["hybrid_chunk_threshold_cjk"] = args.hybrid_chunk_threshold
    if getattr(args, "hybrid_chunk_target", None) is not None:
        hybrid_overrides["hybrid_chunk_target_cjk"] = args.hybrid_chunk_target
    if getattr(args, "hybrid_max_local_cjk", None) is not None:
        hybrid_overrides["hybrid_max_local_cjk"] = args.hybrid_max_local_cjk
    if getattr(args, "hybrid_glossary_mode", None) is not None:
        hybrid_overrides["hybrid_glossary_mode"] = args.hybrid_glossary_mode
    if getattr(args, "hybrid_glossary_window_chapters", None) is not None:
        hybrid_overrides["hybrid_glossary_window_chapters"] = (
            args.hybrid_glossary_window_chapters
        )
    if getattr(args, "hybrid_glossary_batch_candidates", None) is not None:
        hybrid_overrides["hybrid_glossary_batch_candidates"] = (
            args.hybrid_glossary_batch_candidates
        )
```
2. On `--resume`, call:
```python
        outcome = orchestrator.resume(
            workspace_root,
            decision=args.decision,
            engine_override=getattr(args, "engine", None),
            hybrid_overrides=hybrid_overrides or None,
        )
```
3. On normal start, resolve hybrid settings via `OrchestratorConfig.resolve_hybrid_settings(...)` with `env_file=PROJECT_ROOT / ".env"` and pass `**hybrid_cfg` into `OrchestratorConfig(...)`.

- [ ] **Step 4: Update `src/dich_truyen_agent/orchestrator/orchestrator.py`**

1. Skip `agy` model preflight in `_execute_start()` when `config.engine == "hybrid" and config.hybrid_glossary_mode in ("local", "off")`.
2. Extend `resume()` and `_run_once_resume()` signatures:
```python
    def resume(
        self,
        workspace: Path | str,
        decision: str | bool | None = None,
        *,
        engine_override: str | None = None,
        hybrid_overrides: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> RunOutcome:
```
and forward `engine_override` / `hybrid_overrides` to `_run_once_resume()`.
3. In `_run_once_resume()`, restore all 13 hybrid policy fields from `policy`, apply `engine_override` and `hybrid_overrides` (falling back to `.env` for unset `llama_bin`/`llama_model`/`llama_mtp_model` when switching `agy -> hybrid`), persist updated `run_policy` in `summary`, and append an audit entry to `summary["hybrid_summary"]["engine_switches"]` whenever engine changes or overrides are supplied:
```python
            prev_engine = str(policy.get("engine") or "agy")
            for field_name in (
                "engine",
                "llama_url",
                "llama_bin",
                "llama_model",
                "llama_mtp_model",
                "llama_n_cpu_moe",
                "llama_autostart",
                "hybrid_chunk_threshold_cjk",
                "hybrid_chunk_target_cjk",
                "hybrid_max_local_cjk",
                "hybrid_glossary_mode",
                "hybrid_glossary_window_chapters",
                "hybrid_glossary_batch_candidates",
            ):
                val = policy.get(field_name)
                if val is not None:
                    config_kwargs[field_name] = val

            applied_overrides: dict[str, Any] = {}
            if engine_override is not None:
                config_kwargs["engine"] = engine_override
                applied_overrides["engine"] = engine_override
            if hybrid_overrides:
                config_kwargs.update(hybrid_overrides)
                applied_overrides.update(hybrid_overrides)

            if prev_engine != config_kwargs.get("engine", prev_engine) and (
                config_kwargs.get("engine") == "hybrid"
            ):
                env_file = find_project_root(workspace_root) / ".env"
                env_hybrid = OrchestratorConfig.resolve_hybrid_settings(
                    env_file=env_file
                )
                for k in ("llama_bin", "llama_model", "llama_mtp_model", "llama_url"):
                    if not config_kwargs.get(k) and env_hybrid.get(k):
                        config_kwargs[k] = env_hybrid[k]

            config = OrchestratorConfig(**config_kwargs)
            if applied_overrides:
                from dich_truyen_agent.orchestrator.models import RunPolicy

                summary["run_policy"] = RunPolicy.from_config(config).model_dump()
                hs = summary.setdefault("hybrid_summary", {})
                hs["engine"] = config.engine
                switches = hs.setdefault("engine_switches", [])
                switches.append(
                    {
                        "timestamp": datetime.now(UTC).isoformat(),
                        "from_engine": prev_engine,
                        "to_engine": config.engine,
                        "completed_chapters": _count_completed_translations(
                            workspace_root
                        ),
                        "overrides": applied_overrides,
                    }
                )
                summary_file.write_text(json.dumps(summary, indent=2), encoding="utf-8")
```

- [ ] **Step 5: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_hybrid_orchestrator.py tests/test_cli_orchestrate.py -v
```
Expected: PASS.

- [ ] **Step 6: Commit**

```powershell
git add src/dich_truyen_agent/cli.py src/dich_truyen_agent/orchestrator/orchestrator.py tests/test_hybrid_orchestrator.py
git commit -m "feat(v2.11): add CLI flags and bidirectional agy<->hybrid resume switching"
```

---

### Task 8: Full Offline Quality Gates

**Files:** None modified unless a lint/format/test issue is discovered.

- [ ] **Step 1: Run all quality gates**

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
uv lock --check --offline
uv run python -m pytest -q
uv run ruff check src tests tools/local_benchmark main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff format --check src tests tools/local_benchmark main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
```
Expected:
- `uv lock --check --offline`: exit 0
- `pytest -q`: all tests pass (0 failures)
- `ruff check` & `ruff format --check`: clean
- `sync_harness_adapters.py --check`: `all generated adapters and version metadata are current`

- [ ] **Step 2: Fix any formatting/lint issues and commit if needed**

If `ruff format` adjusted anything, re-run Step 1 and commit with `style(v2.11): format hybrid implementation`.

---

### Task 9: SSD Installation & Disk Cleanup (~`33.5 GB`)

**Files:** Host filesystem only (`%USERPROFILE%\.local\llama-server\`, `.env`, `.tmp/`, LM Studio Gemma folder). Does NOT touch `books/*`, `docs/benchmarks/`, `tools/local_benchmark/`, or user's `qwen3-vl`/embedding models.

- [ ] **Step 1: Verify source artifacts and target free space on `C:`**

```powershell
Get-PSDrive C | Select-Object Name,@{N='FreeGB';E={[math]::Round($_.Free/1GB,2)}}
Test-Path .tmp\llama-cpp\llama-server.exe
Test-Path .tmp\models-opt\gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf
Test-Path .tmp\models-opt\mtp-gemma-4-26B-A4B-it.gguf
```
Expected: `FreeGB > 25` and all three `True`.

- [ ] **Step 2: Move winning `llama-server` binary & GGUF models to SSD**

```powershell
New-Item -ItemType Directory -Force -Path "%USERPROFILE%\.local\llama-server\bin","%USERPROFILE%\.local\llama-server\models" | Out-Null
Move-Item -Force ".tmp\llama-cpp\*" "%USERPROFILE%\.local\llama-server\bin\"
Move-Item -Force ".tmp\models-opt\gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf" "%USERPROFILE%\.local\llama-server\models\"
Move-Item -Force ".tmp\models-opt\mtp-gemma-4-26B-A4B-it.gguf" "%USERPROFILE%\.local\llama-server\models\"
```

- [ ] **Step 3: Delete redundant benchmark artifacts (~`33.5 GB`)**

```powershell
Remove-Item -Force ".tmp\models-opt\Gemma4-26B-A4B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M.gguf" -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force ".tmp\models-opt",".tmp\llama-cpp",".tmp\mmproj-backup",".tmp\local-benchmark" -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force "%USERPROFILE%\.cache\lm-studio\models\unsloth\gemma-4-26B-A4B-it-GGUF" -ErrorAction SilentlyContinue
```

- [ ] **Step 4: Configure local `.env` (gitignored) and verify binary runs**

Append (or update) these 3 keys in `.env`:
```env
DICH_TRUYEN_LLAMA_BIN=%USERPROFILE%\.local\llama-server\bin\llama-server.exe
DICH_TRUYEN_LLAMA_MODEL=%USERPROFILE%\.local\llama-server\models\gemma-4-26B-A4B-it-qat-UD-Q4_K_XL.gguf
DICH_TRUYEN_LLAMA_MTP_MODEL=%USERPROFILE%\.local\llama-server\models\mtp-gemma-4-26B-A4B-it.gguf
```
Verify:
```powershell
& "%USERPROFILE%\.local\llama-server\bin\llama-server.exe" --version
```
Expected: prints build `b13689` cleanly without error.

---

### Task 10: Live E2E Acceptance on Shadow Workspaces (`Ch.84–85` & `Ch.1075–1084`)

**Files:** Ephemeral shadow workspaces under `.tmp/v211-acceptance/` (never modify `books/*`; never read raw Chinese or full translated chapters into the Main Agent session).

- [ ] **Step 1: Clone `Ch.84–85` and `Ch.1075–1084` from `books/kiem-lai` into `.tmp/v211-acceptance/`**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python tools/clone_book_benchmark.py --source books/kiem-lai --target .tmp/v211-acceptance/ch84-85 --slug kiem-lai-acc-84 --keep-glossary --start-chapter 84 --end-chapter 85
uv run python tools/clone_book_benchmark.py --source books/kiem-lai --target .tmp/v211-acceptance/ch1075-1084 --slug kiem-lai-acc-1075 --keep-glossary --start-chapter 1075 --end-chapter 1084
```

- [ ] **Step 2: Run `--engine hybrid` translate + QA on both shadow workspaces**

```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python main.py orchestrate --workspace .tmp/v211-acceptance/ch84-85 --start-at translate --stop-after qa --engine hybrid --seed-chapters 0 -y
uv run python main.py orchestrate --workspace .tmp/v211-acceptance/ch1075-1084 --start-at translate --stop-after qa --engine hybrid --seed-chapters 0 -y
```

- [ ] **Step 3: Inspect compact telemetry & QA summaries (no raw/full chapter reads)**

Check `run_summary.json` (`hybrid_summary`), `hybrid-chapters.jsonl`, and `reports/qa-report.yaml` summary section for both workspaces:
- Confirm `error_count == 0` in both QA reports.
- Confirm `local_chunks.escalated_to_agy / max(1, local_chunks.total) <= 0.20`.
- Run blind judge comparison (reusing `tools/local_benchmark/report.py` excerpt builder against `books/kiem-lai/translations/`) and confirm blind score gap vs `agy` `<= 1.0`.

- [ ] **Step 4: Write acceptance report under `docs/benchmarks/` and report back to user**

Save compact numeric results and pass/fail verdicts to `docs/benchmarks/2026-12-24-v211-hybrid-acceptance.md` (do not commit untracked benchmark reports without asking the user).
