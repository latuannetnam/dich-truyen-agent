# Operational Runbook: `v2.12` Book Difficulty Routing (`--engine auto`) & Easy-Hybrid (`easy-v1`)

This runbook guides Main Agents and operators running Dich Truyen Agent `v2.12.0` with opt-in book-difficulty routing (`--engine auto`), the unified Easy-Hybrid translation pipeline (`--hybrid-quality-profile easy` / `easy-v1`), periodic quality monitoring, and transactional batched `final_qa`.

- **Architecture & ADR:** [ARCHITECTURE.md](../../ARCHITECTURE.md) (`v2.12` / `ADR-0013`)
- **Design spec:** [2026-12-28-v2120-book-difficulty-and-easy-hybrid-design.md](../superpowers/specs/2026-12-28-v2120-book-difficulty-and-easy-hybrid-design.md)
- **45-chapter acceptance report:** [2026-12-28-v2120-easy-hybrid-acceptance.md](../benchmarks/2026-12-28-v2120-easy-hybrid-acceptance.md)

---

## 1. Engine & Quality Profile Decision Matrix

Global defaults remain `--engine agy` and `--hybrid-quality-profile legacy` (`legacy-v2112`) for conservative stability. Choose an opt-in mode based on the novel's literary difficulty and local GPU availability:

| Mode / Flags | Effective Behavior | When to Use |
| --- | --- | --- |
| `--engine agy` *(default)* | Pure cloud `AgyStreamSession` (`gemini-4-neon-medium` seeds/retries + `gemini-helium-medium` bulk + `claude-sonnet-5-5-medium` fallback). | Default for literary, classical-heavy, or high-nuance novels (e.g., *Kiếm Lai*), or when no local GPU is available. |
| `--engine auto` *(opt-in)* | Classifies the approved source scope once on CPU using the verified calibration artifact; routes `easy` -> `hybrid` (`easy-v1`), `hard` -> `agy` (never starts `llama-server`), and `uncertain` -> isolated `source_review` + optional disposable `probe`. | Recommended for unattended mixed-catalog runs when local GPU + `llama-server` are ready. |
| `--engine hybrid --hybrid-quality-profile easy` | Forces the `v2.12` unified Easy-Hybrid pipeline (`easy-v1`): whole-chapter/continuation local drafting, runtime `author_note` isolation, selective semantic QA, milestone 20/40 monitoring, and post-save interleaved batched bilingual `final_qa`. | Known modern / straightforward webnovels where you want ~85% cloud token savings (~14.7% of `agy` cost) while maintaining `8.17–8.46` blind quality (`0` regressions vs `H0`). |
| `--engine hybrid --hybrid-quality-profile balanced` | `v2.11.3` balanced hybrid (`balanced-v1`) with single-render budgeting and scene-aware chunking. | Legacy `v2.11.3` `tien_hiep` comparison runs. |
| `--engine hybrid --hybrid-quality-profile legacy` | `v2.11.2` legacy hybrid (`legacy-v2112`). | Rollback target for existing `v2.11` hybrid workspaces. |

---

## 2. Preflight Checklist (Before Starting `auto` or `hybrid`)

### 2.1 Verify Calibration Artifact (`--engine auto` only)
`--engine auto` requires a cryptographically verified calibration artifact and blocks cleanly (`exit code 3`, `error_code: missing_calibration`) if missing or tampered with.

Confirm `.env` (or OS environment) contains:

```dotenv
DICH_TRUYEN_DIFFICULTY_CALIBRATION=templates/calibration/v2120-gemma4-26b-qat.json
DICH_TRUYEN_DIFFICULTY_DIGEST=e108299c46236ff848ced61e8dcc1674bf7f962105fce6fa96be97274feecf0d
```

Relative paths resolve against the repository root (`$PWD`), so `run_summary.json` and SQLite checkpoints remain free of machine-specific paths.

### 2.2 Verify Loopback `llama-server` & GPU VRAM
Local inference is strictly loopback-only (`http://127.0.0.1:1235` by default) and requires `~10.5–11.5 GiB` free VRAM for `Gemma-4-26B-A4B-it-qat-UD-Q4_K_XL` + MTP at a `16k` slot.

1. Confirm `.env` defines machine-local paths (`DICH_TRUYEN_LLAMA_BIN`, `DICH_TRUYEN_LLAMA_MODEL`, and optionally `DICH_TRUYEN_LLAMA_MTP_MODEL` or `none`).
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
# 1. Full book lifecycle with calibrated auto routing (confirm --style with user first)
uv run python main.py orchestrate --url "<source-url>" --slug <book-slug> --style <style> --engine auto [--limit <N>] [-y]

# 2. Run translate + batched final QA on an existing crawl-approved workspace using auto routing
uv run python main.py orchestrate --workspace books/<book-slug> --engine auto --hybrid-qa-mode selective --qa-repair auto --start-at translate --stop-after qa

# 3. Force easy-v1 hybrid directly (skips difficulty classifier)
uv run python main.py orchestrate --workspace books/<book-slug> --engine hybrid --hybrid-quality-profile easy --hybrid-qa-mode selective --qa-repair auto --start-at translate --stop-after qa

# 4. Run full per-chapter semantic QA instead of selective QA (higher cloud token cost)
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
| `books/<slug>/reports/qa-repair.yaml` | |
| `books/<slug>/reports/qa-report.yaml` | |

---

## 5. Understanding `auto` Routing & Periodic `easy_monitor` Milestones

### 5.1 Three-Way Source Classification (`reports/difficulty.yaml`)
1. **`easy`** (`score <= 30.0`, `peak < 70.0`, `prose_count >= 20`, `coverage >= 0.70`, core signals present): immediately locks `effective_engine: hybrid` (`easy-v1`).
2. **`hard`** (`score >= 70.0` with sufficient coverage): immediately locks `effective_engine: agy` without starting `llama-server`.
3. **`uncertain`** (`30.0 < score < 70.0`, `peak >= 70.0`, or `< 20` prose chapters):
   - Runs an isolated `source_review` (`<= 3` sentence-bounded excerpts of `<= 800` CJK each via `escalation_model`). High-confidence `hard` or `insufficient_data` routes directly to `agy`.
   - Otherwise runs up to `5` disposable post-seed probe chapters (never mutating `translations/` or `state.yaml`) and requires `>= 3` prose chapters with `local_mean >= 7.5`, `hybrid_mean >= 8.0`, `final_errors == 0`, and `note_failures == 0` to choose `hybrid`; any miss or error falls back safely to `agy` and stops any probe-spawned `llama-server`.

### 5.2 Periodic `easy_monitor` & Sticky `locked_engine: agy`
- Every `20`th official `easy-v1` chapter (`ch. 20, 40, ...`) triggers an isolated quality audit (`score >= 8.0`, `errors == 0`, `brackets_ok == true`).
- A single failure increments `streak` (`0 -> 1`) and rescues the chapter.
- A second consecutive milestone failure triggers a **3-passage confirmation** (centered `<= 400` CJK excerpts at `1/6`, `3/6`, `5/6` of the interval). If `>= 2` passages fail, `RoutingStore` persists `locked_engine: agy` into `reports/routing-pointer.json` and `reports/difficulty.yaml`.
- **Cross-run lock protection:** Plain `--resume` or `--engine auto` will **not** clear `locked_engine: agy`. To intentionally re-enter hybrid after investigating, pass an explicit override `--resume --engine hybrid` (which increments `routing_epoch` and resets `streak`/`audit_count` to `0`).

---

## 6. Post-Save Batched Bilingual `final_qa` & `needs_repair` Recovery

When an `easy-v1` workspace reaches `qa_node` (`--qa-repair auto`, default for `easy_revision_managed` workspaces):

1. **Interleaved Batched Bilingual QA:** Chapters recorded as `revision: easy-v1` in `reports/easy-provenance.json` (excluding `is_note: true` and chapters whose `qa_audited_sha256` already matches the current file SHA-256) are grouped into batches of up to **`2` chapters / `5,800` CJK** and audited concurrently (`ThreadPoolExecutor(max_workers=4)`) using side-by-side `[L<n>] <source> || <translation>` alignment.
2. **Transactional Revision Commits:** Verified line patches are committed atomically via `qa_transaction` (`reports/qa-revisions/<rev_id>/` backup snapshots + `state.yaml` SHA-256 updates + `reports/qa-repair.yaml`). Interrupted revisions auto-recover on the next run.
3. **Handling `needs_repair` (`exit code 3`):**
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
