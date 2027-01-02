<!-- GENERATED from .harness/source by tools/sync_harness_adapters.py. Do not edit directly. -->

# Dich Truyen Agent - Shared Harness Orchestration Guide

Shared guide for orchestrating Chinese-to-Vietnamese novel translation and developing the codebase across supported harnesses.

## Operations

### Workspace Lifecycle

The `orchestrate` CLI drives a book workspace through four deterministic, hash-gated phases (`crawl-approved`, `qa-approved`):

1. **Crawl:** Discovers the chapter catalog, freezes prefix scope (`--limit <N>`), downloads raw chapters, and builds `reports/crawl.yaml`.
2. **Translate:** Translates chapters sequentially using isolated native `AgyStreamSession` workers (`ag_translator`), promoting atomically with deterministic Kindle typography normalization.
3. **QA:** Audits residue, length ratio, glossary/pronoun consistency, curly-quote balance, and source-aware terminal punctuation (`reports/qa-report.yaml`).
4. **Export:** Validates gate compliance and compiles canonical EPUB (and optional PDF) outputs.

### Genre Profile Selection

Before starting a new book, inspect source metadata via terminal HTTP requests (explicit `gbk` or `utf-8`), prefer the site's chapter TOC/index URL (e.g. `/html/.../index.html` on `piaotia.com` rather than `/bookinfo/`), recommend a `--style` profile to the user, and wait for confirmation:

| Genre | `--style` | When to use |
| --- | --- | --- |
| Apocalypse / survival (mạt thế) | `mat_the` | Zombie, doomsday, post-collapse survival |
| Modern urban | `do_thi` | Contemporary city life, office romance, drama |
| Xianxia / cultivation | `tien_hiep` | Martial arts, cultivation, xuanhuan, wuxia |
| Anything else / unsure | `general` | Default when genre is mixed or unclear |

### Running the Orchestrator

**Windows & Sandbox Environment:** Always run CLI commands with `PYTHONUTF8=1` (and `$env:UV_CACHE_DIR="$PWD\.uv-cache"` in sandboxed sessions):
```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
```

```powershell
# 1. Create and run a new novel in one command (--style confirmed with user)
uv run python main.py orchestrate --url "<source-url>" --slug <book-slug> --style <style> [--title "<title>"] [--author "<author>"] [--limit <N>] [--formats epub,pdf] [-y]

# 2. Run remaining phases or explicit phase bounds on an existing workspace
uv run python main.py orchestrate --workspace books/<book-slug> [-y]
uv run python main.py orchestrate --workspace books/<book-slug> --start-at <crawl|translate|qa|export> --stop-after <crawl|translate|qa|export>

# Optional escape hatch to initialize an empty workspace before crawling
uv run python main.py init-book --slug <book-slug> --title "<title>" --source-url "<source-url>" --style <style> [--author "<author>"]
```

- `--limit <N>`: Freezes the first `N` chapters in `reports/source-scope.yaml` with a cryptographic digest of the full source (immutable once bound). Duplicate source URLs/IDs anywhere and gaps inside `1..N` block cleanly, while upstream gaps strictly outside `> N` route to `CrawlReport.catalog_notes`.
- `-y`, `--yes`, `--auto-approve`: Clean-only auto-approval. Proceeds automatically only when `warnings` and `errors` are both empty; clean short author notes (`>= min_chapter_characters`, `0` residue) and non-blocking ordinal quirks route into `CrawlReport.catalog_notes` so unattended `-y` runs do not false-pause.

### Gate Review & Exit Codes

When a report contains warnings, interactive TTY runs display the summary/hash and prompt `Approve [y/N]?` (`y` approves, `n` blocks exit `3`, `Enter`/EOF pauses exit `2`). Headless/`--json`/unattended runs exit `2`, let the operator inspect `books/<book-slug>/reports/crawl.yaml` or `reports/qa-report.yaml`, and resume with locked policy options (matches `run_summary.json`):

```powershell
uv run python main.py orchestrate --workspace books/<book-slug> --resume --decision <approve|reject>
```

| Exit Code | Status | Meaning |
| --- | --- | --- |
| `0` | `completed` | Requested phase span finished cleanly. |
| `2` | `paused` | Human review/decision or weekly quota pause (`--resume`). |
| `3` | `blocked` | Missing gate/prerequisite, scope mismatch, or unrecoverable error. |
| `1` | `error` | Unexpected runtime failure. |

### Model Selection & Quota Governance

- `--agy-model <slug>`: Global / profile-repair model (default `gemini-4-neon-high`).
- `--agy-escalation-model <slug>`: Metadata, seed chapters, and retry escalation model (default `gemini-4-neon-medium`).
- `--agy-translation-model <slug>`: Bulk chapter translation model (default `gemini-helium-medium`).
- `--agy-fallback-model <slug>`: Cross-family fallback model for Attempt 3 and fast-fail API recitation/copyright blocks (default `claude-sonnet-5-5-medium`; pass `none` to disable).
- `--seed-chapters <int>`: Opening chapters routed to `--agy-escalation-model` before switching to bulk (default `3`; `0` disables).
- `--batch-size <int>`: Optional fixed checkpoint override. Default is **Zero-Config Adaptive** (`batch_size` unset / `None`), sizing warm `AgyStreamSession` windows to `TARGET_SESSION_CONTEXT_TOKENS = 120,000` (`150,000` for long chapters `>= 10,000` CJK chars; `BASE_SESSION_FIXED_TOKENS = 34,000`) via exact last-call `context_tokens` telemetry, uncapped opening-chapter glossary terms plus `<= 120` lookahead terms on Turn 1, lean warm turns (`prev_tail_path: null` and delta/`null` glossary), in-session `[SURGICAL REPAIR — JSON PATCH ONLY]` patching, and mid-session 0-token `/usage` probes.
- `--quota-floor-5h <float>` / `--quota-floor-weekly <float>` (default `0.10`): Release workspace lock on breach; 5h auto-sleeps outside the graph until reset unless `--no-quota-wait` pauses (`exit code 2`); weekly always pauses (`exit code 2`). All sessions validate model slugs upfront and enforce `"useG1Credits": false`.
- `--engine <agy|hybrid|auto>` (default **`auto`** in `v2.13.0`; switchable across pause/`--resume`): By default, `auto` classifies the approved source scope once on CPU and routes `easy` novels to `hybrid easy-v2` (loopback `llama-server` + Single-Writer Streaming QA), `hard` novels to pure cloud `agy` (never starts `llama-server`), and `uncertain` / OOD novels to isolated `source_review` + optional disposable probe. Use `--engine agy` for pure cloud translation (`legacy` profile, `qa_mode: null`, `qa_repair: report`). Legacy `--resume` workspaces without recorded engine/profile remain pinned to `agy`/`legacy-v2112`. Configured via `--llama-*` and `--hybrid-*` flags (`--llama-lora <path|none>`, `--llama-mtp-model <path|builtin|none>` accepting `gemma4-assistant` / `*_mtp` / `*_draft` suffixes, `--hybrid-max-local-cjk 0`, `--hybrid-glossary-mode <agy|local|off>`, `--hybrid-glossary-window-chapters 10`, `--hybrid-glossary-batch-candidates 150`).
  - `--hybrid-quality-profile <legacy|balanced|easy>` (default **`easy`** / `easy-v2` for `auto`/`hybrid`, `legacy` for `--engine agy`): Uses bundled default `templates/calibration/v2130-gemma4-26b-qat.json` (`v2130-features-v1`, anchor-only OOD gate on `transliteration_dots_per_1k` and `foreign_entities_per_1k`, `cross_reads = 0`) when `DICH_TRUYEN_DIFFICULTY_CALIBRATION` / `DICH_TRUYEN_DIFFICULTY_DIGEST` are unset in `.env`. Invalid explicit calibration or missing local runtime pauses with `exit code 2` (`calibration_remediation_required` / `local_runtime_remediation_required`) and reloads `.env` automatically on `--resume`. Easy QA flags: `--hybrid-qa-mode <selective|full>`, `--qa-repair <report|auto>`, and `--qa-repair-manifest <path>` (only with `--start-at qa --stop-after qa` on a blocked content group). `final_qa` runs reader-first 1-ch focused batches (`<= 3,600` CJK pairing & tail merge, `checked_last_region` enforced on `>= 1` ch, per-line patch salvage, rescue-only Pass-2 for bracket deficits or dropped/rejected patches), overlapped via single-writer in-memory `StreamingEasyQACoordinator` (`pre_qa_snapshots/` + `qa_audited_sha256` idempotency). Easy-mode pre-window glossary mining uses a read-only `gemini-helium-medium` JSON turn (falling back cleanly to local sub-batch `40`). Includes anti-calque local prompt rules, local 1-turn `author_note` retry (`:00` clock normalization + echo guard), deterministic `【…】` → `[…]` repair hints, and `has_severe_bracket_collapse` escalation to `agy`. Keeps `easy-v1`, `balanced`, and `legacy` compatibility/rollback. See [docs/runbooks/hybrid-and-auto-operations.md](docs/runbooks/hybrid-and-auto-operations.md).
    ```powershell
    # Default v2.13.0 auto routing (bundled calibration, easy-v2 + Streaming QA)
    uv run python main.py orchestrate --workspace books/<book-slug> --start-at translate --stop-after qa
    # Explicit pure-cloud override / rollback
    uv run python main.py orchestrate --workspace books/<book-slug> --engine agy --start-at translate --stop-after qa
    # Rollback to legacy quality profile on resume from the next unpromoted chapter
    uv run python main.py orchestrate --workspace books/<book-slug> --resume --hybrid-quality-profile legacy
    ```

### Token & Context Protection

- **Token & context protection:** Never read raw source Chinese files or full translated Vietnamese chapters into your own Main Agent session. Only the isolated Translator Subagent reads chapter files (Turn 1 loads tiered session glossary + `3,000`-char `prev_tail_path`; warm Turns `2..K` use `prev_tail_path: null` and delta/`null` glossary).
- **Sequential order:** Chapters must be translated strictly in order so Chapter `N` inherits Chapter `N-1`'s promoted narrative context (`prev_tail_path` or active KV-cache). Stop and report any gap or missing predecessor.
- **External LLM API guardrail:** Never use an External LLM API, endpoint, SDK import, API key, script, or curl request to translate. Use only the native harness translator subagent.

---

## Development

### Architecture and Ownership

- **Design references:** [ARCHITECTURE.md](ARCHITECTURE.md) (`v2.13` / `ADR-0001..ADR-0013`), [2026-11-28-adaptive-lean-session-engine-design.md](docs/superpowers/specs/2026-11-28-adaptive-lean-session-engine-design.md), [2026-12-01-v210-surgical-repair-and-scale-design.md](docs/superpowers/specs/2026-12-01-v210-surgical-repair-and-scale-design.md), [2026-12-24-hybrid-llama-server-architecture-design.md](docs/superpowers/specs/2026-12-24-hybrid-llama-server-architecture-design.md), [2026-12-26-v2113-hybrid-balanced-quality-design.md](docs/superpowers/specs/2026-12-26-v2113-hybrid-balanced-quality-design.md), [2026-12-28-v2120-book-difficulty-and-easy-hybrid-design.md](docs/superpowers/specs/2026-12-28-v2120-book-difficulty-and-easy-hybrid-design.md), [2026-12-30-v2130-core-easy-v2-and-auto-routing-design.md](docs/superpowers/specs/2026-12-30-v2130-core-easy-v2-and-auto-routing-design.md), [2026-12-30-v2131-streaming-qa-and-outlier-polish-design.md](docs/superpowers/specs/2026-12-30-v2131-streaming-qa-and-outlier-polish-design.md), [2027-01-01-v2133-reader-first-cost-and-quality-design.md](docs/superpowers/specs/2027-01-01-v2133-reader-first-cost-and-quality-design.md), [2026-12-28-v2120-easy-hybrid-acceptance.md](docs/benchmarks/2026-12-28-v2120-easy-hybrid-acceptance.md), [2026-12-30-v2130-easy-v2-acceptance.md](docs/benchmarks/2026-12-30-v2130-easy-v2-acceptance.md), [2026-12-30-v2131-streaming-qa-acceptance.md](docs/benchmarks/2026-12-30-v2131-streaming-qa-acceptance.md), [2027-01-01-v2133-reader-first-cost-and-quality.md](docs/benchmarks/2027-01-01-v2133-reader-first-cost-and-quality.md), [2026-12-30-v2120-long-tang-field-evaluation.md](docs/benchmarks/2026-12-30-v2120-long-tang-field-evaluation.md), [2026-12-30-qwen4-vs-gemma4-v2120-benchmark.md](docs/benchmarks/2026-12-30-qwen4-vs-gemma4-v2120-benchmark.md), and [hybrid-and-auto-operations.md](docs/runbooks/hybrid-and-auto-operations.md).
- **Domain operations (`src/dich_truyen_agent/`):** Own crawler/scope validation, glossary/typography (`text_norm.py`), atomic staging/promotion, QA & transactional QA revisions (`qa.py`, `qa_alignment.py`, `qa_transaction.py`), hash-backed approvals, and export.
- **Orchestrator (`src/dich_truyen_agent/orchestrator/`):** Owns LangGraph phase routing (`graph.py`), adaptive token budgeting (`session_budget.py`), hybrid translation/chunking/glossary orchestration (`hybrid.py`, `hybrid_policy.py`, `hybrid_terms.py`, `hybrid_budget.py`, `hybrid_chunks.py`, `hybrid_prompt.py`, `hybrid_quality.py`, `hybrid_glossary.py`), v2.12/v2.13 difficulty routing, easy-v2 & Single-Writer Streaming QA (`calibration.py`, `difficulty_features.py`, `difficulty.py`, `routing_store.py`, `book_router.py`, `quality_agent.py`, `easy_terms.py`, `easy_prompt.py`, `semantic_qa.py`, `easy_repair.py`, `easy_monitor.py`, `easy_pipeline.py`, `final_qa.py`, `streaming_qa.py`, `staging_recovery.py`), quota governance (`quota.py`), attempt journals, SQLite checkpoints (`reports/runs/<run_id>/checkpoint.sqlite`), and workspace locking.
- **Harness runners (`src/dich_truyen_agent/orchestrator/runners/agy.py`, `agy_stream.py`, `llama_server.py`):** Supervise Antigravity CLI and loopback `llama-server` processes and extract turn usage/context telemetry; never decide domain success independently.
- **Forward-Only Storage Rule:** Never modify, compact, or delete `books/*` during development/testing; never commit `.worktrees/` or `.superpowers/`.
- **Privacy & Path Hygiene:** Never commit OS usernames, machine-specific absolute paths, personal emails, or Cloud/Billing/Budget IDs/balances in code, specs, plans, or benchmark docs; use `%USERPROFILE%`, `$HOME`, `$PWD`, or `<PLACEHOLDER>`, keep personal notes under gitignored `docs/private/` / `.private/`, and keep `.githooks` enabled (`git config core.hooksPath .githooks`; `pre-commit` enforces both `check_privacy_hygiene.py --staged` and `sync_harness_adapters.py --check`).

### Running Quality and Test Suites

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
uv lock --check --offline
uv run python -m pytest -q
uv run ruff check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff format --check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
uv run python tools/check_privacy_hygiene.py
```

## Harness Capability Matrix

### Antigravity Panel

- Skills use the `ag-` prefix under `.agents/skills/ag-*/SKILL.md`: `ag-orchestrate-book`, `ag-crawl-book`, `ag-translate-book`, `ag-check-translation`, and `ag-export-book`.
- Agent definitions live under `.agents/agents/` (`ag_translator` and `ag_metadata_translator`).
- Use `run_command` for CLI commands.
- Use `view_file` for bounded file inspection.
- Antigravity CLI serves as the initial agent execution backend for the orchestrator (`ag_translator` and `ag_metadata_translator`).

### Claude Code Panel

- Skills use the `cc-` prefix: `cc-orchestrate-book`, `cc-crawl-book`, `cc-translate-book`, `cc-check-translation`, and `cc-export-book`.
- Use `Bash` for CLI commands.
- Use `Read` for bounded file inspection.
- Operating skills invoke the unified orchestrator CLI; no coordinator or translator subagent dispatch needed.

### OpenCode Panel

- Skills use the `oc-` prefix: `oc-orchestrate-book`, `oc-crawl-book`, `oc-translate-book`, `oc-check-translation`, and `oc-export-book`.
- Use `bash` for CLI commands.
- Use `read` for bounded file inspection.
- Keep external LLM guardrails aligned with `opencode.json`.

### Codex Panel

- Skills use the `codex-` prefix: `codex-orchestrate-book`, `codex-crawl-book`, `codex-translate-book`, `codex-check-translation`, and `codex-export-book`.
- Use `shell_command` for CLI commands.

### Claude Cowork Panel

- Claude Cowork is **built on Claude Code** and reads the same `.claude/` plugin adapters. Run the Claude Code pipeline skills directly: `cc-orchestrate-book`, `cc-crawl-book`, `cc-translate-book`, `cc-check-translation`, and `cc-export-book`. There is no separate `cw-*` adapter set.
- **CLI form under Cowork's Linux sandbox:** A host Windows `.venv` is unusable in Cowork's Linux sandbox. Run every CLI command in an isolated, ephemeral environment:
  ```bash
  UV_CACHE_DIR=/tmp/uv-cache uv run --isolated --python 3.13 main.py <command>
  ```
- **Token protection still holds:** The Main Agent handles only CLI JSON and dispatch. Never read raw Chinese or completed Vietnamese chapters into the Main Agent session.
- **Cowork hooks do not fire:** The `check_external_llm.py` guardrail hook is inert under Cowork, so the external-LLM prohibition is enforced at **instruction level** inside the skills. Never use an external LLM API to translate.
