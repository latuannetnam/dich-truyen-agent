# Dich Truyen Agent (v2.13.3)

Dich Truyen Agent is a coding-agent native workflow for crawling Chinese web
novels, translating them sequentially into literary Vietnamese, checking
translation quality through deterministic gates, and exporting EPUB 3.3 ebooks
plus optional Calibre derivatives.

Version `2.13.0` promotes **Book Difficulty Classification & `--engine auto`
Routing** and the unified **Easy-Hybrid (`easy-v2`)** local+cloud translation
pipeline (`--hybrid-quality-profile easy`, `qa_mode: selective`, `qa_repair: auto`)
to global defaults for new runs, backed by the bundled calibration artifact
`templates/calibration/v2130-gemma4-26b-qat.json` (`v2130-features-v1`,
anchor-only OOD gate, `cross_reads = 0`). It adds **Single-Writer Streaming QA**
(`StreamingEasyQACoordinator`), **1-chapter focused Reader-First `final_qa`**
(`<= 3,600` CJK pairing & short-tail merge, `checked_last_region` enforced on
`>= 1` ch, per-line patch salvage, rescue-only Pass-2 for bracket deficits or
dropped/rejected patches), cloud-light `gemini-helium-medium` pre-window
glossary mining (with automatic local fallback at sub-batch `40`), anti-calque
local drafting rules, local 1-turn `author_note` retry (`:00` clock
normalization + echo guard), `gemma4-assistant` MTP compatibility, and severe
bracket-collapse escalation (`has_severe_bracket_collapse`). Legacy `--resume`
workspaces without recorded
engine/profile remain pinned to `agy`/`legacy-v2112`, and explicit `--engine agy`
remains available as the pure-cloud override (`legacy`, `qa_mode: null`,
`qa_repair: report`).

Version `2.13.3` keeps all `v2.13` Reader-First defaults unchanged and adds
event-verified staging zero-padding recovery (`staging_recovery.py`, avoiding
redundant fallback turns on shorter-padded writes like `chuong-026` →
`chuong-0026`), explicit `tool_call_count` stream telemetry (`agy_stream.py`),
and the reusable `v2133` benchmark/audit harness (`tools/hybrid_benchmark/v2133/`).

The project is operated through lightweight Python CLI helpers and generated
agent harness adapters. It avoids a long-running UI or centralized server, so
the workspace stays local, resumable, and inspectable.

- **Architecture & ADRs:** [ARCHITECTURE.md](ARCHITECTURE.md) (`v2.13` / `ADR-0001..ADR-0013`)
- **v2.13 Operational Runbook (Hybrid & Auto Routing):** [docs/runbooks/hybrid-and-auto-operations.md](docs/runbooks/hybrid-and-auto-operations.md)
- **v2.13.3 Reader-First Cost & Quality Report:** [docs/benchmarks/2027-01-01-v2133-reader-first-cost-and-quality.md](docs/benchmarks/2027-01-01-v2133-reader-first-cost-and-quality.md)
- **v2.13.1 Streaming QA 45-Chapter Acceptance Report:** [docs/benchmarks/2026-12-30-v2131-streaming-qa-acceptance.md](docs/benchmarks/2026-12-30-v2131-streaming-qa-acceptance.md)
- **v2.12 45-Chapter Acceptance Report (Historical):** [docs/benchmarks/2026-12-28-v2120-easy-hybrid-acceptance.md](docs/benchmarks/2026-12-28-v2120-easy-hybrid-acceptance.md)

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
DICH_TRUYEN_TRANSLATION_MODEL=gemini-helium-medium
DICH_TRUYEN_FALLBACK_MODEL=claude-sonnet-5-5-medium
DICH_TRUYEN_QUOTA_FLOOR_5H=0.10
DICH_TRUYEN_QUOTA_FLOOR_WEEKLY=0.10
DICH_TRUYEN_QUOTA_AUTO_WAIT_5H=true
DICH_TRUYEN_GLOSSARY_SNAPSHOT_INTERVAL=50
# Optional difficulty calibration override for --engine auto.
# Leave both unset to use the bundled v2.13.0 default automatically:
# DICH_TRUYEN_DIFFICULTY_CALIBRATION=templates/calibration/v2130-gemma4-26b-qat.json
# DICH_TRUYEN_DIFFICULTY_DIGEST=fdc742935ce32a7a4a7f18dcb6f87c83d8d4d637eb3bc874dad7088caead0bed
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
  --agy-translation-model gemini-helium-medium `
  --agy-fallback-model claude-sonnet-5-5-medium `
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
- `--agy-translation-model <slug>`: Bulk chapter translation model (default `gemini-helium-medium`).
- `--agy-fallback-model <slug>`: Cross-family fallback model for Attempt 3 and recitation/copyright content blocks (default `claude-sonnet-5-5-medium`; pass `none` to disable).
- `--seed-chapters <int>`: Leading chapters routed to `--agy-escalation-model` before switching to `--agy-translation-model` (default `3`; `0` disables seed routing).
- `--quota-floor-5h <float>` / `--quota-floor-weekly <float>`: Minimum remaining Ultra quota fractions (default `0.10`). Reaching the 5-hour floor releases locks and sleeps outside the graph until reset unless `--no-quota-wait` is passed; reaching the weekly floor pauses safely (`exit code 2`). Every `agy` session locks `"useG1Credits": false`.
- `-y`, `--yes`: Clean-only auto-approval policy (auto-approves gates only when there are zero warnings and zero errors; non-blocking catalog ordinal quirks and clean short chapters are recorded under `catalog_notes`, and terminal punctuation QA checks the Chinese source ending).

### 2. Auto Difficulty Routing & Easy-Hybrid (Default in v2.13.0)

New runs default to `--engine auto` and `--hybrid-quality-profile easy` (`easy-v2` + Single-Writer Streaming QA), using the bundled calibration artifact `templates/calibration/v2130-gemma4-26b-qat.json` automatically when `.env` leaves the calibration variables unset. Configure loopback `llama-server` paths in `.env` (`Gemma-4-26B-A4B QAT` + optional MTP) when running locally, or pass `--engine agy` for pure cloud translation:

```powershell
$env:PYTHONUTF8=1
# Default v2.13.0 auto routing (easy-v2 + Streaming QA, bundled v2130 calibration)
uv run python main.py orchestrate --workspace books/<book-slug> --engine auto --start-at translate --stop-after qa

# Explicit pure-cloud override (disables local llama-server, uses legacy/report)
uv run python main.py orchestrate --workspace books/<book-slug> --engine agy --start-at translate --stop-after qa

# Direct easy-v2 hybrid run (skips difficulty classifier)
uv run python main.py orchestrate --workspace books/<book-slug> --engine hybrid --hybrid-quality-profile easy --start-at translate --stop-after qa
```

See [docs/runbooks/hybrid-and-auto-operations.md](docs/runbooks/hybrid-and-auto-operations.md) for GPU/VRAM preflight, `reports/difficulty.yaml` inspection, milestone 20/40 monitoring, Single-Writer Streaming QA, `needs_repair` recovery (`--qa-repair-manifest`), and safe rollback.

### 3. Existing Workspace Execution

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

### 4. Gate Approvals and Resuming

When a crawl or QA report contains warnings:
- **Interactive TTY:** The orchestrator displays the gate summary, report path, report hash, and chapter counts, then prompts `Approve [y/N]?`. Answering `y` continues immediately in the same process.
- **Headless / Non-TTY:** The orchestrator pauses with exit code 2. Inspect reports under `reports/` and resume explicitly:
```powershell
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> --resume --decision approve
```

### 5. Explicit Workspace Initialization (Advanced / Manual)

If you prefer to initialize a directory before running:

```powershell
$env:PYTHONUTF8=1
uv run python main.py init-book --slug <book-slug> --title "<title>" --source-url "<source-url>" --style <style> [--author "<author>"]
```

### 6. Individual Phase Skills (Thin Compatibility Wrappers)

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
uv lock --check --offline
uv run ruff format --check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
uv run python tools/check_privacy_hygiene.py
uv run python -m pytest -q
```
