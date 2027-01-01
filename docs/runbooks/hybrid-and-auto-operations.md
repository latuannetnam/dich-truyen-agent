# Operational Runbook: `v2.13` Book Difficulty Routing (`--engine auto`) & Easy-Hybrid (`easy-v2` + Streaming QA)

This runbook guides Main Agents and operators running Dich Truyen Agent with the **`v2.13.0` default** book-difficulty routing (`--engine auto`), the unified Easy-Hybrid translation pipeline (`--hybrid-quality-profile easy` -> **`easy-v2`**, maintaining full **`easy-v1`** resume/QA/export compatibility), **Single-Writer Streaming QA**, periodic quality monitoring, and transactional 2-chapter genre-aware `final_qa`.

- **Architecture & ADR:** [ARCHITECTURE.md](../../ARCHITECTURE.md) (`v2.13` / `ADR-0013` + `v2.13` default promotion)
- **Design specs:** [2026-12-28-v2120-book-difficulty-and-easy-hybrid-design.md](../superpowers/specs/2026-12-28-v2120-book-difficulty-and-easy-hybrid-design.md) · [2026-12-30-v2130-core-easy-v2-and-auto-routing-design.md](../superpowers/specs/2026-12-30-v2130-core-easy-v2-and-auto-routing-design.md) · [2026-12-30-v2131-streaming-qa-and-outlier-polish-design.md](../superpowers/specs/2026-12-30-v2131-streaming-qa-and-outlier-polish-design.md)
- **Acceptance reports:** [2026-12-30-v2131-streaming-qa-acceptance.md](../benchmarks/2026-12-30-v2131-streaming-qa-acceptance.md) (primary `v2.13` 45-chapter report) · [2026-12-28-v2120-easy-hybrid-acceptance.md](../benchmarks/2026-12-28-v2120-easy-hybrid-acceptance.md) (historical `v2.12`)

---

## 1. Engine & Quality Profile Decision Matrix

As of `v2.13.0` (user-approved default promotion for personal reading), global CLI defaults for **new runs** are `--engine auto` and `--hybrid-quality-profile easy` (`easy-v2`, `qa_mode: selective`, `qa_repair: auto`, Single-Writer Streaming QA, and severe bracket-collapse escalation to `agy`). Legacy `--resume` workspaces without recorded engine/profile remain pinned to `agy`/`legacy-v2112`. Explicit `--engine agy` remains pure cloud (`legacy` profile, `qa_mode: null`, `qa_repair: report`).

See [2026-12-30-v2131-streaming-qa-acceptance.md](../benchmarks/2026-12-30-v2131-streaming-qa-acceptance.md) for the full 45-chapter `v2131` evaluation. Choose an explicit override when needed:

| Mode / Flags | Effective Behavior | When to Use |
| --- | --- | --- |
| `--engine auto` *(default in `v2.13.0`)* | Classifies the approved source scope once on CPU using the bundled `v2130` calibration artifact (`v2130-features-v1` + OOD gate); routes `easy` -> `hybrid` (`easy-v2` + Streaming QA), `hard` -> `agy` (never starts `llama-server`), and `uncertain` / OOD -> isolated `source_review` + optional disposable `probe`. | Default for unattended mixed-catalog runs when local GPU + `llama-server` are ready. |
| `--engine agy` *(pure-cloud override)* | Pure cloud `AgyStreamSession` (`gemini-4-neon-medium` seeds/retries + `gemini-helium-medium` bulk + `claude-sonnet-5-5-medium` fallback). | Override for maximum literary quality or when no local GPU is available. |
| `--engine hybrid --hybrid-quality-profile easy` | Forces the unified Easy-Hybrid pipeline (`easy-v2` default; `easy-v1` kept for resume/QA/export compatibility): whole-chapter/continuation local drafting, foreign `·` term locking, `author_note` local 1-turn retry + `verify_author_note_fidelity`, severe bracket-collapse escalation to `agy`, selective semantic QA, milestone 20/40 monitoring, and 2-ch genre-aware `final_qa` (short tail merge `<= 6,000` CJK) overlapped via `StreamingEasyQACoordinator`. | Known modern / straightforward webnovels where you want ~85% cloud token savings while maintaining `8.20–8.50` blind quality and `90%–103%` throughput parity. |
| `--engine hybrid --hybrid-quality-profile balanced` | `v2.11.3` balanced hybrid (`balanced-v1`) with single-render budgeting and scene-aware chunking. | Legacy `v2.11.3` `tien_hiep` comparison runs. |
| `--engine hybrid --hybrid-quality-profile legacy` | `v2.11.2` legacy hybrid (`legacy-v2112`). | Rollback target for existing `v2.11` hybrid workspaces. |

---

## 2. Preflight Checklist (Before Starting `auto` or `hybrid`)

### 2.1 Verify Calibration Artifact (`--engine auto` only)
When `DICH_TRUYEN_DIFFICULTY_CALIBRATION` and `DICH_TRUYEN_DIFFICULTY_DIGEST` are unset in `.env`, `--engine auto` uses the bundled default artifact:

```dotenv
DICH_TRUYEN_DIFFICULTY_CALIBRATION=templates/calibration/v2130-gemma4-26b-qat.json
DICH_TRUYEN_DIFFICULTY_DIGEST=fdc742935ce32a7a4a7f18dcb6f87c83d8d4d637eb3bc874dad7088caead0bed
```

This artifact uses `v2130-features-v1`, `cross_reads = 0`, and an anchor-only OOD gate on `transliteration_dots_per_1k` (`median >= 0.35`, `p90 >= 0.5`) and `foreign_entities_per_1k` (`median >= 4.5`). Relative paths resolve against the repository root (`$PWD`), so `run_summary.json` and SQLite checkpoints remain free of machine-specific paths.

If an explicit calibration override is partial, missing, or digest-mismatched, `--engine auto` pauses cleanly (`exit code 2`, `error_code: calibration_remediation_required`) with Vietnamese remediation instructions. Fix or remove both variables in `.env` and run `--resume` (which reloads `.env` automatically).

### 2.2 Verify Loopback `llama-server` & GPU VRAM
Local inference is strictly loopback-only (`http://127.0.0.1:1235` by default) and requires `~10.5–11.5 GiB` free VRAM for `Gemma-4-26B-A4B-it-qat-UD-Q4_K_XL` + MTP at a `16k` slot.

1. Confirm `.env` defines machine-local paths (`DICH_TRUYEN_LLAMA_BIN`, `DICH_TRUYEN_LLAMA_MODEL`, and optionally `DICH_TRUYEN_LLAMA_MTP_MODEL` or `none`; `gemma4-assistant` / `*_mtp` / `*_draft` MTP companion architectures are accepted automatically by `llama_server.py`). Missing or invalid runtime config pauses cleanly (`exit code 2`, `error_code: local_runtime_remediation_required`) and reloads `.env` automatically on `--resume` (preserving explicit CLI overrides).
2. In interactive agent sessions, **ask the user before launching GPU workloads or stopping GPU containers** (e.g., WSL Docker services holding VRAM).
3. Verify free VRAM and loopback health before running:

```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
nvidia-smi --query-gpu=name,memory.used,memory.free --format=csv,noheader
```

4. If `--engine auto` classifies a book as `hard`, `llama-server` is **never started**.

### 2.3 Verify Zero-Credit Quota Guard
All cloud `agy` calls (seed chapters, escalation, `source_review`, `probe`, `easy_monitor`, and `final_qa`) enforce `"useG1Credits": false` and preflight 0-token `/usage` checks:

- `--quota-floor-5h 0.10`: auto-sleeps outside the graph and releases `WorkspaceLock` + VRAM before waiting (unless `--no-quota-wait` is set, which pauses with `exit code 2`).
- `--quota-floor-weekly 0.10`: always pauses cleanly (`exit code 2`).

---

## 3. Standard CLI Workflows

Always set `$env:PYTHONUTF8=1` (and `$env:UV_CACHE_DIR="$PWD\.uv-cache"` in sandboxed sessions):

```powershell
# 1. Default v2.13.0 full lifecycle (--engine auto, easy-v2, Streaming QA; confirm --style with user first)
uv run python main.py orchestrate --url "<source-url>" --slug <book-slug> --style <style> [--limit <N>] [-y]

# 2. Default translate + QA on an existing crawl-approved workspace (--engine auto, bundled v2130 calibration)
uv run python main.py orchestrate --workspace books/<book-slug> --start-at translate --stop-after qa

# 3. Explicit pure-cloud override (never starts llama-server, uses legacy/report)
uv run python main.py orchestrate --workspace books/<book-slug> --engine agy --start-at translate --stop-after qa

# 4. Force easy-v2 hybrid directly (skips difficulty classifier)
uv run python main.py orchestrate --workspace books/<book-slug> --engine hybrid --hybrid-quality-profile easy --hybrid-qa-mode selective --qa-repair auto --start-at translate --stop-after qa

# 5. Full per-chapter semantic QA instead of selective QA (higher cloud token cost)
uv run python main.py orchestrate --workspace books/<book-slug> --engine hybrid --hybrid-quality-profile easy --hybrid-qa-mode full --start-at translate --stop-after qa
```

Invalid flag combinations (such as `--engine agy --hybrid-qa-mode full`, `--engine auto --hybrid-glossary-mode local`, or `--hybrid-quality-profile legacy --qa-repair auto`) fail fast during CLI validation (`exit code 3`).

---

## 4. Token-Safe Telemetry Inspection for Main Agents

Main Agents must preserve context protection at all times:

| Safe to Inspect (Bounded Metadata / Reports) | Strictly Prohibited (Never Read in Main Agent) |
| --- | --- |
| `books/<slug>/reports/runs/<run_id>/run_summary.json` | `books/<slug>/raw/*.txt` |
| `books/<slug>/reports/difficulty.yaml` | `books/<slug>/translations/*.txt` |
| `books/<slug>/reports/easy-provenance.json` | `books/<slug>/staging/*.txt` |
| `books/<slug>/reports/routing-pointer.json` | `books/<slug>/reports/qa-revisions/*/*.txt` |
| `books/<slug>/reports/runs/<run_id>/routing.jsonl` | Full prose dumps from any benchmark clone |
| `books/<slug>/reports/qa-repair.yaml` | `books/<slug>/reports/runs/<run_id>/pre_qa_snapshots/*.txt` |
| `books/<slug>/reports/qa-report.yaml` | |

---

## 5. Understanding `auto` Routing & Periodic `easy_monitor` Milestones

### 5.1 Three-Way Source Classification (`reports/difficulty.yaml`)
1. **`easy`** (`score <= 30.0`, `peak < 70.0`, `prose_count >= 20`, `coverage >= 0.70`, core signals present, and `ood.triggered == false`): immediately locks `effective_engine: hybrid` (`easy-v2`).
2. **`hard`** (`score >= 70.0` with sufficient coverage): immediately locks `effective_engine: agy` without starting `llama-server`.
3. **`uncertain`** (`30.0 < score < 70.0`, `peak >= 70.0`, `< 20` prose chapters, or OOD gate triggered on `transliteration_dots_per_1k` / `foreign_entities_per_1k`):
   - Runs an isolated `source_review` (`<= 3` sentence-bounded excerpts of `<= 800` CJK each via `escalation_model`). High-confidence `hard` or `insufficient_data` routes directly to `agy`.
   - Otherwise runs up to `5` disposable post-seed probe chapters (never mutating `translations/` or `state.yaml`) and requires `>= 3` prose chapters with `local_mean >= 7.5`, `hybrid_mean >= 8.0`, `final_errors == 0`, and `note_failures == 0` to choose `hybrid`; any miss or error falls back safely to `agy` and stops any probe-spawned `llama-server`.

### 5.2 Periodic `easy_monitor`, Foreign Term Locking, Author Notes & Bracket Guards
- Every `20`th official `easy-v1`/`easy-v2` chapter (`ch. 20, 40, ...`) triggers an isolated quality audit (`score >= 8.0`, `errors == 0`, `brackets_ok == true`).
- A single failure increments `streak` (`0 -> 1`) and rescues the chapter.
- A second consecutive milestone failure triggers a **3-passage confirmation** (centered `<= 400` CJK excerpts at `1/6`, `3/6`, `5/6` of the interval). If `>= 2` passages fail, `RoutingStore` persists `locked_engine: agy` into `reports/routing-pointer.json` and `reports/difficulty.yaml`.
- **Cross-run lock protection:** Plain `--resume` or `--engine auto` will **not** clear `locked_engine: agy`. To intentionally re-enter hybrid after investigating, pass an explicit override `--resume --engine hybrid` (which increments `routing_epoch` and resets `streak`/`audit_count` to `0`).
- **Foreign `·` term locking & cloud-light glossary mining:** Middle-dot transliterated foreign names (`·`/`・`/`•`) are extracted and pinned as required glossary entries (`hybrid_glossary.py`, `easy_prompt.py`). In `easy-v2`, pre-window glossary mining uses a single zero-tool read-only JSON turn on `gemini-helium-medium` and falls back seamlessly to local `llama-server` mining (`LOCAL_GLOSSARY_SUBBATCH_MAX = 40`) when offline, quota-paused, or on invalid JSON.
- **Author note fidelity & local 1-turn retry:** Runtime author notes are checked deterministically via `verify_author_note_fidelity` (header, numbers with `:00` clock normalization such as `8:00 -> 8 giờ`, completeness, and echo guard). Failures trigger a local 1-turn retry before falling back to `agy`.
- **Deterministic bracket hints & severe bracket-collapse escalation:** `find_bracket_fidelity_bad_lines()` detects `【…】` → `[…]` mismatches and feeds local repair hints. When merged system panels collapse severely (`has_severe_bracket_collapse()`: `missing >= 2` and `(missing >= 3 or missing/src > 15%)`), the chapter escalates cleanly to `agy`.

---

## 6. Single-Writer Streaming QA, 2-Chapter Genre-Aware `final_qa` & `needs_repair` Recovery

When an `easy-v1` or `easy-v2` workspace translates and reaches `qa_node` (`--qa-repair auto`, default for `easy_revision_managed` workspaces):

1. **Single-Writer Streaming QA (`StreamingEasyQACoordinator`):** During `translate_node`, eligible `easy-v2` chapters (excluding `is_note: true` and chapters whose `qa_audited_sha256` already matches the current file SHA-256) are grouped at **`<= 3,600` CJK** (normal chapters `>= 1,800` CJK audit **1-on-1** for focused reader-first editing; very short chapters `< 1,800` CJK pair up to `3,600` CJK with tail merge `<= 3,600` CJK) and audited in RAM on background workers (`ThreadPoolExecutor(max_workers=2)`) using side-by-side `[L<n>] <source> || <translation>` alignment while the GPU translates subsequent chapters. The main thread remains the **sole writer**: it snapshots pre-QA files to `reports/runs/<run_id>/pre_qa_snapshots/ch-XXXX.txt`, commits verified patches atomically via `qa_transaction`, and records `qa_audited_sha256` in `reports/easy-provenance.json`. When `qa_node` runs afterward, chapters whose `qa_audited_sha256` already matches their file SHA-256 are skipped with zero duplicate cloud calls.
2. **Reader-First Polish, Truncation Retry & Rescue-Only Pass-2:** The bilingual editor checks both semantic/terminology defects (calques, cultivation verbs, modifier scope, `否则` clause breaks, `还没 + V` tense, canonical names) and stiff word-by-word phrasing (capped softly at ~15 worthwhile lines/chapter). `checked_last_region` verification is enforced on both single- and multi-chapter batches (`>= 1` ch). Per-line patch salvage (`validate_bilingual_patch_with_meta`) applies clean patches while rejecting any line with CJK leakage, archaic/modern pronoun regressions, or bracket-multiset regressions. Pass-2 runs **strictly as rescue** (with targeted `<rescue_context>`) only when a bracket deficit, dropped patch line, or fully rejected patch set remains after Pass-1.
3. **Transactional Revision Commits:** Verified line patches are committed atomically via `qa_transaction` (`reports/qa-revisions/<rev_id>/` backup snapshots + `state.yaml` SHA-256 updates + `reports/qa-repair.yaml`). Interrupted revisions auto-recover on the next run.
4. **Handling `needs_repair` (`exit code 3`):**
   - If `final_qa` exhausts its bounded `2` auto-repair rounds with unresolved severe findings, `reports/qa-repair.yaml` records `status: needs_repair` and the orchestrator blocks (`exit code 3`).
   - Prepare a verified manifest JSON inside the workspace's `staging/` directory (e.g., `books/<book-slug>/staging/qa-fix.json`) and apply it exclusively inside a QA-only span:

```powershell
$env:PYTHONUTF8=1
uv run python main.py orchestrate --workspace books/<book-slug> --start-at qa --stop-after qa --qa-repair-manifest staging/qa-fix.json
```

   - `--qa-repair-manifest` is rejected outside `--start-at qa --stop-after qa` (`exit code 3`).
   - Once `qa` passes cleanly (or warnings are approved via `--resume --decision approve`), proceed to `--start-at export --stop-after export`.

---

## 7. Pause, Resume & Safe Forward-Only Rollback

- **Pinned Policy on Resume:** Normal `--resume` reuses the pinned `RunPolicy` (`requested_engine`, `hybrid_quality_profile`, `qa_mode`, `qa_repair`, `difficulty_calibration_path`, `difficulty_calibration_digest`) and never drifts if `.env` changes mid-book.
- **Forward-Only Rollback (Never Mutates Promoted Chapters):**
  - Switch an interrupted hybrid/`auto` book back to pure cloud `agy` from the next unpromoted chapter:
    ```powershell
    uv run python main.py orchestrate --workspace books/<book-slug> --resume --engine agy
    ```
  - Roll back an interrupted `easy` or `balanced` hybrid run to `legacy` (`legacy-v2112`) from the next unpromoted chapter:
    ```powershell
    uv run python main.py orchestrate --workspace books/<book-slug> --resume --hybrid-quality-profile legacy
    ```
