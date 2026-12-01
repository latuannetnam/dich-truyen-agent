# Dich Truyen Agent (v2.10.0)

Dich Truyen Agent is a coding-agent native workflow for crawling Chinese web
novels, translating them sequentially into literary Vietnamese, checking
translation quality through deterministic gates, and exporting EPUB 3.3 ebooks
plus optional Calibre derivatives.

Version `2.10.0` introduces **Surgical In-Session Repair** (auto-normalizing
recoverable headers/blank lines and patching minor CJK/glossary line defects
inside the active warm `AgyStreamSession` via JSON line-patches without closing
the session or expanding the translator tool allowlist), **Uncapped Opening-Chapter
Glossaries & Side-Effect-Free Conflict Validation**, **Dynamic `150,000`-Token
Long-Chapter Context Ceiling** (`>= 10,000` CJK chars), **`O(1)` Stat-Cached YAML
& `os.scandir` Protection**, **`tien_hiep` Place-Suffix & Pronoun Guardrails**,
and **`retry_summary` / `failure_reason` Telemetry**, building on `v2.9.0`'s
**Zero-Config Adaptive Session Engine**, **Kindle/EPUB Typography Polish**, and
**Unattended `-y` Gate Refinements**.

The project is operated through lightweight Python CLI helpers and generated
agent harness adapters. It avoids a long-running UI or centralized server, so
the workspace stays local, resumable, and inspectable.

For internal pipeline design, workspace artifacts, checkpoint logic, glossary
consistency gates, and harness adapter generation, see
[ARCHITECTURE.md](ARCHITECTURE.md).

---

## Core Values

- **Resumability and atomicity:** interrupted runs preserve completed work.
- **Sequential continuity:** chapter `N` uses the promoted Vietnamese chapter
  `N-1` as narrative context.
- **Gated checkpoints:** crawl approval is required before translation; QA
  approval is required before export.
- **Token efficiency:** agents receive compact manifests and paths instead of
  bulk-reading whole books into the main context.
- **Standard conformance:** canonical exports target EPUB 3.3 and can be
  validated with EPUBCheck.

---

## Environment Setup

Requirements:

- Python 3.13
- `uv`

Install dependencies:

```powershell
uv sync --all-groups
```

Optional export tools:

```powershell
$env:DICH_TRUYEN_EPUBCHECK_PATH = "$PWD\tools\epubcheck-5.3.0"
$env:DICH_TRUYEN_CALIBRE_PATH = "C:\Program Files\Calibre2\ebook-convert.exe"
```

Optional translation orchestration, Gemini 4 model tiering, and Ultra quota
settings can be placed in project `.env` (see `.env.example`). Adaptive session
sizing is enabled by default (`batch_size` unset); no batch-size variable is
needed in `.env` unless you want a fixed chapter count override (`--batch-size`):

```env
DICH_TRUYEN_GLOBAL_MODEL=gemini-4-neon-high
DICH_TRUYEN_SEED_MODEL=gemini-4-neon-medium
DICH_TRUYEN_SEED_CHAPTERS=3
DICH_TRUYEN_TRANSLATION_MODEL=gemini-4-hydrogen-medium
DICH_TRUYEN_QUOTA_FLOOR_5H=0.10
DICH_TRUYEN_QUOTA_FLOOR_WEEKLY=0.10
DICH_TRUYEN_QUOTA_AUTO_WAIT_5H=true
DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL=50
```

Explicit CLI flags override `.env` / OS environment variables, which override
the built-in defaults above.

Run tests:

```powershell
$env:UV_CACHE_DIR="$PWD\.uv-cache"
$env:PYTHONUTF8=1
uv run python -m pytest -q
```

---

## Quick Usage

### 1. Unified Single-Command Novel Run (Recommended)

Run a novel directly from its source URL through crawl, translation, QA, and export in a single command:

```powershell
$env:PYTHONUTF8=1
uv run python main.py orchestrate --url "<source-url>" --slug <book-slug> --style <style> [--limit <N>] [--formats epub,pdf] [-y]
```

Optional Gemini 4 model-tiering and Ultra quota protection flags:

```powershell
$env:PYTHONUTF8=1
uv run python main.py orchestrate --url "<source-url>" --slug <book-slug> --style <style> `
  --agy-model gemini-4-neon-high `
  --agy-escalation-model gemini-4-neon-medium `
  --agy-translation-model gemini-4-hydrogen-medium `
  --seed-chapters 3 `
  --quota-floor-5h 0.10 `
  --quota-floor-weekly 0.10 `
  [-y]
```

- `--style`: Genre style profile (`tien_hiep`, `mat_the`, `do_thi`, `general`).
- `--limit <N>`: Freezes the workspace to the first `N` chapters of the source novel, recording complete source catalog provenance in `reports/source-scope.yaml`.
- `--batch-size <int>`: Optional fixed chapter count override per warm session checkpoint (default unset: Zero-Config Adaptive mode auto-scales each warm session up to `120,000` tokens, or `150,000` tokens when chapters reach `>= 10,000` CJK chars).
- `--agy-model <slug>`: Global / profile-repair model (default `gemini-4-neon-high`).
- `--agy-escalation-model <slug>`: Model for metadata translation, seed chapters, and retry escalations (default `gemini-4-neon-medium`).
- `--agy-translation-model <slug>`: Bulk chapter translation model (default `gemini-4-hydrogen-medium`).
- `--seed-chapters <int>`: Leading chapters routed to `--agy-escalation-model` before switching to `--agy-translation-model` (default `3`; `0` disables seed routing).
- `--quota-floor-5h <float>` / `--quota-floor-weekly <float>`: Minimum remaining Ultra quota fractions (default `0.10`). Reaching the 5-hour floor releases locks and sleeps outside the graph until reset unless `--no-quota-wait` is passed; reaching the weekly floor pauses safely (`exit code 2`). Every `agy` session locks `"useG1Credits": false`.
- `-y`, `--yes`: Clean-only auto-approval policy (auto-approves gates only when there are zero warnings and zero errors; non-blocking catalog ordinal quirks and clean short chapters are recorded under `catalog_notes`, and terminal punctuation QA checks the Chinese source ending).

### 2. Existing Workspace Execution

Run the remaining pipeline or explicit phase bounds on an existing workspace:

```powershell
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> [--start-at <phase>] [--stop-after <phase>] [-y]
```

Or trigger through the harness-specific orchestrate skill:
```text
$ag-orchestrate-book books/<book-slug>/
$cc-orchestrate-book books/<book-slug>/
$oc-orchestrate-book books/<book-slug>/
$codex-orchestrate-book books/<book-slug>/
```

### 3. Gate Approvals and Resuming

When a crawl or QA report contains warnings:
- **Interactive TTY:** The orchestrator displays the gate summary, report path, report hash, and chapter counts, then prompts `Approve [y/N]?`. Answering `y` continues immediately in the same process.
- **Headless / Non-TTY:** The orchestrator pauses with exit code 2. Inspect reports under `reports/` and resume explicitly:
```powershell
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> --resume --decision approve
```

### 4. Explicit Workspace Initialization (Advanced / Manual)

If you prefer to initialize a directory before running:

```powershell
$env:PYTHONUTF8=1
uv run python main.py init-book --slug <book-slug> --title "<title>" --source-url "<source-url>" --style <style> [--author "<author>"]
```

### 5. Individual Phase Skills (Thin Compatibility Wrappers)

Individual phase skills delegate directly to `orchestrate --start-at <phase> --stop-after <phase>`:

- **Crawl:** `ag-crawl-book`, `cc-crawl-book`, `oc-crawl-book`, `codex-crawl-book`
- **Translate:** `ag-translate-book`, `cc-translate-book`, `oc-translate-book`, `codex-translate-book`
- **QA:** `ag-check-translation`, `cc-check-translation`, `oc-check-translation`, `codex-check-translation`
- **Export:** `ag-export-book`, `cc-export-book`, `oc-export-book`, `codex-export-book`

Outputs are written to `books/<book-slug>/exports/`.

---

## Harness Skill Matrix

Generated harness adapters live under `.agents/skills/ag-*` (Antigravity),
`.claude/skills/cc-*` (Claude Code / Cowork), `.opencode/skill/oc-*` (OpenCode),
and `.codex/skills/codex-*` (Codex).

| Phase | Antigravity | Claude Code | OpenCode | Codex |
|---|---|---|---|---|
| Orchestrate | `ag-orchestrate-book` | `cc-orchestrate-book` | `oc-orchestrate-book` | `codex-orchestrate-book` |
| Crawl | `ag-crawl-book` | `cc-crawl-book` | `oc-crawl-book` | `codex-crawl-book` |
| Translate | `ag-translate-book` | `cc-translate-book` | `oc-translate-book` | `codex-translate-book` |
| QA | `ag-check-translation` | `cc-check-translation` | `oc-check-translation` | `codex-check-translation` |
| Export | `ag-export-book` | `cc-export-book` | `oc-export-book` | `codex-export-book` |

---


## Common CLI Commands

Check a gate:

```powershell
$env:PYTHONUTF8=1
uv run python main.py check-gate --workspace books/<book-slug> --type <crawl-approved|qa-approved>
```

Check translation progress:

```powershell
$env:PYTHONUTF8=1
uv run python main.py show-translation-progress --workspace books/<book-slug>
```

Manually lock a glossary term:

```powershell
$env:PYTHONUTF8=1
uv run python main.py lock-term --workspace books/<book-slug> --term "<Chinese term>"
```

---

## Code Quality

```powershell
$env:UV_CACHE_DIR="$PWD\.uv-cache"
$env:PYTHONUTF8=1
uv lock --check
uv run ruff format --check src tests main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff check src tests main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
uv run python -m pytest -q
```
