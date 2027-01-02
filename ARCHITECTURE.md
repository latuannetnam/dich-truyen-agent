# Dich Truyen Agent Architecture

This document describes the internal workflow logic for Dich Truyen Agent:
workspace artifacts, pipeline gates, glossary consistency, subagent isolation,
and generated harness adapters.

For setup and everyday usage, see [README.md](README.md).

---

## Architecture Versioning

This document describes **Translation Orchestration Architecture v2.13**.

Architecture changes are versioned when they alter durable workspace contracts,
CLI orchestration contracts, generated harness behavior, or recovery semantics.
Documentation-only clarifications do not create a new architecture version.

Current versions:

- **v2.13 - `auto` / `easy-v2` global default, Single-Writer Streaming QA & severe bracket-collapse guard:**
  promotes `--engine auto` and `--hybrid-quality-profile easy` (`easy-v2`) to global
  defaults for new runs (while keeping legacy `--resume` pinning to `agy`/`legacy-v2112`
  and explicit `--engine agy` pure-cloud opt-out). Adds OOD-gated default calibration
  (`templates/calibration/v2130-gemma4-26b-qat.json`, `v2130-features-v1`, `cross_reads = 0`),
  `gemma4-assistant` MTP compatibility, local 1-turn `author_note` retry (with `:00` clock
  normalization and echo guard), deterministic bracket repair hints + severe bracket-collapse
  escalation (`has_severe_bracket_collapse`), 2-chapter genre-aware `final_qa` with short-chapter
  tail anti-orphan merge (`<= 6,000` CJK), per-line patch salvage, selective Pass-2 outlier
  polish (`OUTLIER_DEFECT_THRESHOLD = 6`), and single-writer in-memory `StreamingEasyQACoordinator`
  overlapping cloud QA with local GPU translation (`90.4%–103.1%` throughput parity, `8.20–8.50`
  blind quality across 4 books). Promoted by user decision for personal-reading defaults; see
  [2026-12-30-v2131-streaming-qa-acceptance.md](docs/benchmarks/2026-12-30-v2131-streaming-qa-acceptance.md).
- **v1 - gated sequential pipeline:** crawl approval, sequential translation,
  per-chapter promotion, glossary consistency, QA approval, and export gates.
- **v2 - compact shared orchestration:** all harnesses use a shared 5-chapter
  batch contract, deterministic JSON CLI work items, structural staging
  verification through the CLI, and compact coordinator summaries for 1000+
  chapter books.
- **v2.1 - configurable compact batch size:** the compact orchestration batch
  size defaults to 5 but can be configured from project `.env` with
  `DICH_TRUYEN_TRANSLATION_BATCH_SIZE`.
- **v2.2 - genre-aware style profiles + emotional craft:** the translation
  style system is extended with genre-specific profiles and universal emotional
  craft guidance. `init-book` now accepts `--style <profile-name>` and defaults
  to `general` instead of `tien_hiep`. The translator prompt is rewritten to
  require emotional fidelity, prose rhythm, and natural dialogue voice, and the
  harmful ASCII diacritic-stripping rule is removed.
- **v2.4 - Cowork general-agent dispatch:** Cowork cannot dispatch the custom
  `cc_*` subagents, so the `cc-translate-book` skill carries a Cowork fallback that
  runs the compact loop in the Main Agent and dispatches a built-in
  `general-purpose` worker per chapter (mirroring OpenCode). The Cowork CLI form
  uses an isolated ephemeral venv. See ADR-0005.
- **v2.3 - Claude Cowork compatibility profile:** Cowork is treated as a
  Claude-Code-compatible runtime that reuses the generated `cc-*` adapters
  rather than a separate adapter tree. A `guide_profiles` manifest key renders a
  Cowork capability panel into `AGENTS.md` and `CLAUDE.md`, and the external-LLM
  guardrail is enforced at instruction level because Cowork does not fire hooks.
- **v2.5 - LangGraph agent orchestrator & durable checkpoints:** Replaces the
  multi-tier subagent coordinator hierarchy with a deterministic LangGraph-based
  orchestrator, backed by durable SQLite checkpoints (`.orchestrator/checkpoints.sqlite3`)
  and the unified `orchestrate` CLI subcommand. Harness skills become thin
  wrappers around `orchestrate`. Coordinator subagents and workflows are retired.
  See ADR-0006.
- **v2.6 - unified orchestrator CLI, frozen prefix scope & interactive gate approvals:** adds
  single-command URL execution (`main.py orchestrate --url ... --slug ... --style ...`),
  provenance-backed frozen prefix scope (`reports/source-scope.yaml`), external workspace locking
  (`books/.orchestrator-locks/<slug>.lock`), interactive terminal gate approval (`[y/N]`),
  clean-only auto-approval (`-y`), and strict run policy pinning across pause/resume. Legacy
  full-book workspaces retain existing contracts. See ADR-0007.
- **v2.7 - LLM-driven novel author discovery & rich catalog metadata:** Automatic
  extraction of novel metadata and author from index HTML context into
  `reports/catalog_intro.txt` without hardcoded regex scrapers; unified author
  discovery and metadata translation via `ag_metadata_translator` persona; Kindle
  AZW3, MOBI, and PDF export derivatives via Calibre integration. See ADR-0008.
- **v2.8 - Agy Ultra zero-credit guard, warm stream-json micro-batches & lean context:**
  Replaces sunset Gemini 3.8 defaults with tiered Gemini 4 routing
  (`gemini-4-neon-high`, `gemini-4-neon-medium`, `gemini-4-hydrogen-medium`), enforces
  session-level `"useG1Credits": false` and ephemeral `--settings` permissions,
  adds 0-token `/usage` quota probing (`UltraQuotaGuard`) with outer-loop 5-hour
  wait and LangGraph 1.2 `durability="sync"` 3-branch resume, introduces warm
  `AgyStreamSession` micro-batches with embedded prompts, unifies Antigravity
  adapters under `.agents/`, trims chapter context to `prev_tail_path` (~1,800
  chars) + 2-turn execution, adds shift-left CJK residue/length/punctuation
  gates, deduplicates glossary casing conflicts, and reduces snapshot bloat
  forward-only. See ADR-0009.
- **v2.9 - Zero-config adaptive session engine, zero-redundancy warm context, Kindle typography & unattended `-y` gates:**
  Replaces the fixed 5-chapter batch default (`DICH_TRUYEN_TRANSLATION_BATCH_SIZE`
  removed from `.env.example`) with `AdaptiveSessionController`
  (`src/dich_truyen_agent/orchestrator/session_budget.py`), dynamically scaling
  warm `AgyStreamSession` windows to a `120,000`-token budget with non-sticky
  per-turn telemetry calibration and mid-session 0-token `/usage` quota probes
  (`--batch-size` remains an optional fixed override). Adds tiered Turn-1
  lookahead session glossaries (`MAX_SESSION_GLOSSARY_TERMS = 120`) plus Turn
  `2..K` `delta-glossary-context.yaml` (or `null` when unchanged) and warm
  `prev_tail_path = null`, applies deterministic Kindle/EPUB typography polish
  in `text_norm.py` (`…`, per-line paired `“...”` and `‘...’` preserving
  intra-word apostrophes, trailing orphan divider cleanup) with curly-quote QA,
  and routes non-blocking catalog ordinal quirks and clean short chapters to
  `CrawlReport.catalog_notes` alongside source-aware terminal punctuation in
  `qa.py` for smooth unattended `-y` runs. See ADR-0010.
- **v2.10 - Surgical in-session repair, uncapped active glossary & long-novel scale engine:**
  Removes the opening-chapter glossary truncation cap (`max_opening_terms: int = 0`,
  retaining `100%` of current-chapter matches while keeping `MAX_SESSION_GLOSSARY_TERMS = 120`
  for upcoming lookahead), makes `validate_staged_glossary_consistency()` side-effect-free
  with full per-line conflict reporting, adds deterministic header/blank-line normalization
  (`normalize_staged_chapter_header()`) plus 1-turn-per-attempt `[SURGICAL REPAIR — JSON PATCH ONLY]`
  in-session line patching and `reconcile_staged_proposals_yaml()` without expanding
  the translator `[view_file, write_to_file]` allowlist, raises the adaptive context ceiling
  to `150,000` tokens for long chapters (`>= 10,000` CJK chars), adds `O(1)` stat-cached
  glossary/conflict YAML loading (`clear_glossary_caches()`) and `os.scandir` `translations/`
  protection, tightens `tien_hiep` place-suffix and modern-pronoun guardrails, and records
  bounded `failure_reason` and `retry_summary` telemetry in `run_summary.json`. See ADR-0011.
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
  - **v2.11.1:** Auto-enables `--moe-cache-fit` on `>= 48 GiB` RAM (falling back to
    `--n-cpu-moe 13`), extracts GGUF CJK `logit_bias` bans, pins a static chapter
    `system_prompt` for KV prefix caching (`cache_n` telemetry), and adds 3-layer
    escalation guards (Chunk-0 header normalizer, nuclear `i/y` canonicalization,
    and word-boundary alias safety net).
  - **v2.11.2:** Expands GGUF `logit_bias` and `verify_chunk_translation` script
    detection to CJK + Hangul + Kana, normalizes `***`/`---` scene dividers to `————`,
    adds a `dropped_content` completeness gate (`vi_body / raw_cjk < 2.20` or
    `> 50%` prose-paragraph loss when `raw_cjk >= 1000` and `raw_prose_paras >= 8`),
    compacts local-chunk glossary blocks (drops `note`/`source`/`is_canonical`; keeps
    `term => translation` with `category`, pronouns, and rejected aliases), splits
    prompt token estimation (`0.90` East-Asian / `0.34` Latin), and adds
    `--llama-lora` (`DICH_TRUYEN_LLAMA_LORA`) plus `--llama-mtp-model builtin|none`
    (or `DICH_TRUYEN_LLAMA_MTP_MODEL=builtin|none`) toggle support.
  - **v2.11.3:** Adds opt-in `--hybrid-quality-profile <legacy|balanced>`
    (`DICH_TRUYEN_HYBRID_QUALITY_PROFILE`, revisions `legacy-v2112` and
    `balanced-v1`; `--engine agy` remains the global default and `legacy`
    remains the hybrid default until cross-book acceptance passes). Preserves
    explicit `--hybrid-chunk-threshold` / `--hybrid-chunk-target` provenance
    (`*_explicit` flags) and override history across pause/`--resume` and
    bidirectional `hybrid <-> agy` engine switches, while legacy runs missing
    profile fields decode to `legacy-v2112`. Adds single-render prompt
    budgeting (`hybrid_budget.py`) with `finish_reason`/`truncated`
    enforcement, region-scoped name/alias collision detection (`hybrid_terms.py`,
    blocking on `glossary_alias_collision`), unified `QualityDecision`
    (`hybrid_policy.py`), bounded source-range splitting and adaptive
    scene-aware chunking (`hybrid_chunks.py`), single-render balanced
    prompt/craft/tail packaging (`hybrid_prompt.py`), rare-name balanced mining
    with stop-list protection (`hybrid_glossary.py`), `hybrid-quality.jsonl`
    telemetry, and transactional `reports/hybrid-quality-warnings.yaml`
    persistence in `PromotionTargetWrite`. Adds isolated cross-book benchmark
    harness (`tools/hybrid_benchmark/`) covering 39 `tien_hiep` chapters across
    *Kiếm Lai* (17 dev + 12 eval) and *Cẩu Tại* (10 eval); benchmark evidence is
    scoped to `tien_hiep` only and does not generalize to other genres. Rollback
    uses `--hybrid-quality-profile legacy` on new runs or valid `--resume`
    without downgrading promoted chapters. See
    [2026-12-26-v2113-hybrid-balanced-quality-design.md](docs/superpowers/specs/2026-12-26-v2113-hybrid-balanced-quality-design.md).
- **v2.12 - Book difficulty classification, unified Easy-Hybrid (`easy-v1`) & transactional batched Final QA:**
  Adds opt-in `--engine auto` (default `--engine agy` and `--hybrid-quality-profile legacy`
  remain unchanged) and `--hybrid-quality-profile easy` (`easy-v1`), backed by a
  canonical content-free calibration artifact (`templates/calibration/v2120-gemma4-26b-qat.json`,
  configured via `DICH_TRUYEN_DIFFICULTY_CALIBRATION` and `DICH_TRUYEN_DIFFICULTY_DIGEST`).
  Adds 7-group CPU difficulty classification (`difficulty_features.py`, `difficulty.py`,
  `calibration.py`), deterministic 3-way routing (`easy` -> `hybrid easy-v1`, `hard` ->
  `agy` without starting `llama-server`, `uncertain` -> isolated `source_review` +
  disposable post-seed `probe` in `book_router.py` & `quality_agent.py`), SQLite-backed
  routing ledger & cross-run lock persistence (`routing_store.py`, projecting
  `reports/difficulty.yaml`, `reports/routing-pointer.json`, and
  `reports/runs/<run_id>/routing.jsonl`), whole-chapter/continuation `easy-v1` planning
  with runtime `author_note` isolation (`easy_terms.py`, `easy_prompt.py`,
  `easy_repair.py`, `semantic_qa.py`, `easy_pipeline.py`, `reports/easy-provenance.json`),
  periodic milestone 20/40 auditing with 2-strike 3-passage confirmation (`easy_monitor.py`),
  and post-save concurrent interleaved batched bilingual `final_qa` (`final_qa.py`,
  `qa_alignment.py`, `qa_transaction.py`, `reports/qa-repair.yaml`,
  `reports/qa-revisions/`) with `--hybrid-qa-mode <selective|full>`,
  `--qa-repair <report|auto>`, and `--qa-repair-manifest <path>`. See ADR-0013 and
  [docs/runbooks/hybrid-and-auto-operations.md](docs/runbooks/hybrid-and-auto-operations.md).
  - **`v2.13-core` opt-in update (superseded by `v2.13` global default promotion above):**
    Bumped default revision for `--engine auto` and `--hybrid-quality-profile easy` to
    `easy-v2` while preserving full `easy-v1` resume, QA, and export compatibility
    (`SUPPORTED_EASY_REVISIONS = {"easy-v1", "easy-v2"}`). Shipped bundled default
    `templates/calibration/v2130-gemma4-26b-qat.json` (`v2130-features-v1`, anchor-only
    OOD gate on `transliteration_dots_per_1k` and `foreign_entities_per_1k`,
    `cross_reads = 0`), Vietnamese remediation pauses (`exit_code = 2`),
    soft `<archaic_diction_hints>`, middle-dot (`·`/`・`/`•`) foreign term locking, and
    `verify_author_note_fidelity`. Initially kept `--engine agy` as global default until
    `v2.13.0` promoted `--engine auto` and `easy-v2` + Single-Writer Streaming QA. See
    [2026-12-30-v2130-core-easy-v2-and-auto-routing-design.md](docs/superpowers/specs/2026-12-30-v2130-core-easy-v2-and-auto-routing-design.md).


Versioned changes must update:

- `pyproject.toml` (`version = "X.Y.Z"`) and `src/dich_truyen_agent/__init__.py` (`__version__`).
- `ARCHITECTURE.md`, including an ADR entry for the decision.
- `README.md`, `.env.example`, and `docs/runbooks/hybrid-and-auto-operations.md`.
- `.harness/source/**` when generated harness behavior changes.
- Generated adapters via `tools/sync_harness_adapters.py` (mechanically enforced by
  `tools/sync_harness_adapters.py --check` and `.githooks/pre-commit`).
- Tests that prove CLI contracts, generated adapter sync, and compatibility
  with existing quality gates.

---

## Workspace Structure

A book workspace is managed under `books/<book-slug>/`:

```text
books/<book-slug>/
├── book.yaml               # Immutable book metadata and translated metadata
├── chapters.yaml           # Chapter catalog mapping IDs to files and URLs
├── state.yaml              # Active raw and translation stage records
├── style.yaml              # Local translation style guide snapshot
├── glossary.yaml           # Chinese to Vietnamese terminology glossary
├── raw/                    # Downloaded Chinese raw text files
├── translations/           # Promoted Vietnamese translation files
├── staging/                # Staged drafts, glossary contexts, proposals
├── checkpoints/            # Cryptographic approvals
├── exports/                # Exported ebook files (EPUB 3.3, AZW3, MOBI, PDF)
└── reports/
    ├── crawl.yaml          # Crawler verification statistics
    ├── catalog_intro.txt   # Extracted index metadata/intro for author discovery
    ├── source-scope.yaml   # Provenance-backed frozen prefix scope (when --limit is set)
    ├── difficulty.yaml     # v2.12 projected book difficulty classification & routing decision
    ├── routing-pointer.json # v2.12 cross-run routing lock & epoch pointer
    ├── easy-provenance.json # v2.12/v2.13 per-chapter easy-v1/easy-v2 provenance, is_note & qa_audited_sha256
    ├── qa-report.yaml      # Translation QA findings
    ├── qa-repair.yaml      # v2.12/v2.13 post-save batched bilingual final QA & repair report
    ├── qa-revisions/       # v2.12/v2.13 transactional QA revision backups & recovery state
    ├── glossary-conflicts.yaml # Glossary merge conflict log
    └── runs/               # Orchestrator run summaries, SQLite checkpoints, routing.jsonl, pre_qa_snapshots/ & attempt journals
```

External runtime locks are stored outside the book workspace at
`books/.orchestrator-locks/<book-slug>.lock` to protect the workspace across
initialization, crawling, translation, and export.

`state.yaml` is the source of truth for completed raw and translation stages.
The actual file hashes are stored in state and checkpoint records, so manual
file changes invalidate the affected gate or completed stage.

---

## End-To-End Pipeline Logic

The pipeline is a gated local workflow. Each phase writes deterministic
workspace artifacts, and later phases refuse to run until required earlier
evidence has been approved.

### 1. Initialize Book Workspace

Workspaces can be created explicitly with `init-book` or automatically as part
of unified single-command orchestration (`orchestrate --url <url> --slug <slug> --style <style>`):

```powershell
# Explicit initialization
$env:PYTHONUTF8=1
uv run python main.py init-book --slug <book-slug> --title "<title>" --source-url "<source-url>" --style <profile-name> [--author "<author>"]

# Or single-command end-to-end orchestration
uv run python main.py orchestrate --url "<source-url>" --slug <book-slug> --style <profile-name> [--limit <N>] [-y]
```

The `--style` flag accepts either a bare profile name (`general`, `tien_hiep`,
`mat_the`, `do_thi`) or an explicit path to a custom YAML file. It defaults to
`general` when omitted. The agent infers the book's genre before initialization
and recommends the most appropriate profile; the user confirms or overrides
before `init-book` or `orchestrate` runs. See the shared main-agent guide for
the recommendation flow.

Novel author metadata is optional: if omitted or unlisted on the CLI, the author
defaults to `"Unknown"`, and the orchestrator dynamically resolves the author
using LLM reading comprehension on catalog intro evidence during translation
metadata preparation (see Section 4).

Important outputs:

- `book.yaml`: source URL, original title, author, and translated metadata.
- `chapters.yaml`: chapter catalog once crawling discovers chapters.
- `state.yaml`: per-chapter raw and translation stage status.
- `style.yaml`: local style guide snapshot copied into the workspace.

### 2. Crawl Raw Chinese Chapters

The crawler discovers chapter URLs, downloads raw Chinese text, writes files under `raw/`,
updates `chapters.yaml` and `state.yaml`, and creates verification reports:

- `reports/crawl.yaml`: crawler verification statistics, HTTP status codes, encoding
  checks, `blockers`, `warnings`, and non-blocking `catalog_notes` (author-side
  ordinal quirks and clean short chapters meeting `min_chapter_characters`).
- `reports/catalog_intro.txt`: bounded introductory text (< 3,000 characters) extracted from
  the novel's index page. It strips bulky chapter link elements (`<a>`) while preserving
  `<meta>` tags, intro paragraphs, and inline JavaScript metadata (such as `var bookinfo = {...}`).
  This artifact provides context for author discovery without flooding agent context windows.
- `reports/source-scope.yaml` (when `--limit N` is specified): records total source novel
  chapters, the frozen prefix ID range, and a SHA-256 digest of the complete catalog for
  provenance verification.

The crawl output is not trusted automatically. In interactive sessions, the orchestrator
presents a summary and prompts `Approve [y/N]?`. In headless sessions or script workflows,
approval is submitted via:

```powershell
$env:PYTHONUTF8=1
uv run python main.py approve-crawl --workspace books/<book-slug>
# Or via orchestrator resume:
uv run python main.py orchestrate --workspace books/<book-slug> --resume --decision approve
```

This creates `checkpoints/crawl-approved.yaml`. Translation is blocked until
that checkpoint is valid.

### 3. Prepare Translation Work Item

Before each chapter is translated, the coordinator calls the compact shared
work-item command:

```powershell
$env:PYTHONUTF8=1
uv run python main.py next-translation-work-item --workspace books/<book-slug> --json
```

This command combines progress discovery and translation context preparation
into a deterministic JSON `OperationResult.data` payload. It enforces the crawl
gate, detects completed workspaces, reports blocked state gaps, prepares the
chapter glossary context, and returns absolute paths for the translator.

The lower-level context command remains available:

```powershell
$env:PYTHONUTF8=1
uv run python main.py prepare-translation-context --workspace books/<book-slug> --chapter-id <chapter_id>
```

Both commands enforce strict sequential order. Chapter `N` cannot be prepared
until every earlier chapter is promoted.

The work-item payload returns compact orchestration data only:

- `state`: `pending`, `completed`, `blocked`, or `error`.
- `progress_completed` and `progress_total`.
- `chapter_id`, `slug`, and `original_title` for pending work.
- `raw_path`, `style_path`, `glossary_path`, `glossary_context_path`.
- `prev_translation_path` and `prev_tail_path`, or `null` for chapter 1.
- `staged_txt` and `staged_yaml`.
- staging existence and fallback metadata.

It must never include raw Chinese text, completed Vietnamese chapter bodies, or
cumulative chapter lists.

The chapter translator receives these paths:

- `raw_path`: the raw Chinese chapter file.
- `style_path`: the workspace style guide (passed on Turn 1 of a warm session).
- `glossary_context_path`: in standalone `next-translation-work-item`, a
  chapter-specific glossary context file (`< 2 KB`); inside warm orchestrator
  sessions, Turn 1 receives `staging/chuong-NNNN-session-glossary-context.yaml`
  (tiered lookahead capped at `120` terms), and warm Turn `2..K` receives
  `staging/chuong-NNNN-delta-glossary-context.yaml` or `null` when unchanged.
- `prev_tail_path`: a bounded excerpt (`staging/chuong-NNNN-prev-tail.txt`) containing
  line 1 plus trailing lines of promoted Vietnamese chapter `N-1` up to `3,000`
  characters on Turn 1 / cold-start (or `1,800` characters in standalone
  `prepare-translation-context`), `null` on warm Turn `2..K` inside an active
  `AgyStreamSession`, and `null` for chapter 1.

While `next-translation-work-item` retains `glossary_path` and `prev_translation_path`
for CLI/test backward compatibility, the orchestrator omits global `glossary.yaml` and
full prior chapters from the translator prompt to prevent `O(N^2)` context growth.

The generated `staging/chuong-NNNN-glossary-context.yaml` file narrows the full
glossary down to terms found in the current raw chapter and includes rejected
aliases from unresolved glossary conflicts. It helps the translator use
canonical names and avoid known bad variants.

### 4. Translate Sequentially With Isolated Subagents

Translation is orchestrated deterministically by the LangGraph pipeline
(`src/dich_truyen_agent/orchestrator/`) and executed in strict sequential order.
Before any agent-backed phase launches (`metadata_node`, `profile_repair_node`, or
`translate_node`), `UltraQuotaGuard` runs a 0-token `/usage` probe (`agy -p "/usage"
--output-format json`) and every `agy` invocation enforces ephemeral `--settings`
with `"useG1Credits": false`, `"allowNonWorkspaceAccess": false`, and phase-scoped
`permissions.allow` / `permissions.deny` rules. Model selection follows deterministic
Gemini 4 tiering via `resolve_model_for_phase()`:

- `profile_repair`: `global_model` (`--agy-model`, default `gemini-4-neon-high`).
- `metadata_translation`: `escalation_model` (`--agy-escalation-model`, default `gemini-4-neon-medium`).
- `chapter_translation`: `escalation_model` for leading `seed_chapters` (default `3`) and
  retry attempts (`attempt >= 2`); `translation_model` (`--agy-translation-model`, default
  `gemini-helium-medium`) for bulk first-attempt chapters.

The orchestrator coordinates two distinct translation nodes:

#### 4.1. Metadata Translation & LLM Author Discovery (`metadata_node`)

Before translating chapters, the orchestrator inspects `book.yaml`. If the Vietnamese title
is missing or the author is unresolved (`None`, `""`, or `"Unknown"`):

1. The orchestrator embeds `.harness/source/agents/metadata-translator.md` directly into the
   prompt and supplies `book.yaml` and `reports/catalog_intro.txt` (if present) to `agy`
   using `escalation_model` with `--settings` write access restricted to `book.yaml`.
2. The metadata worker reads the bounded catalog intro and uses LLM semantic comprehension
   to identify the Chinese author from page text or inline script variables, avoiding
   brittle regex scraping.
3. In a single invocation, the worker translates both the original Chinese title and author
   into elegant literary Sino-Vietnamese (Title Case). If the author is truly unlisted on
   the source site, it assigns `"Khuyết Danh"`.
4. The worker updates `book.yaml` with the resolved `author`, `translated_title`, and
   `translated_author`.
5. The orchestrator reloads and verifies `book.yaml` before proceeding to chapter translation.

#### 4.2. Chapter Translation Loop (`chapter_translation_node`)

Chapters are translated strictly in order: Chapter `N` requires Chapter `N-1`'s promoted
Vietnamese output (`prev_tail_path` on Turn 1 or warm session history on Turn `2..K`,
verified via SHA-256) as narrative context to preserve pronoun and stylistic continuity.

By default (`batch_size: None`), the orchestrator runs in **Zero-Config Adaptive** mode via
`AdaptiveSessionController` (`src/dich_truyen_agent/orchestrator/session_budget.py`),
automatically sizing each warm `AgyStreamSession` to a `TARGET_SESSION_CONTEXT_TOKENS =
120,000` token budget using raw Hanzi counts (`BASE_SESSION_FIXED_TOKENS = 34,000` +
session glossary overhead, `FIXED_TURN_FRAMING_TOKENS = 2,200` + `2.8` tokens/CJK char)
and exact last-call `context_tokens` calibration from `agy` `step_update` telemetry
(always translating at least `1` chapter per session). Operators can still pass
`--batch-size <N>` (or set legacy `DICH_TRUYEN_TRANSLATION_BATCH_SIZE`) as an explicit
fixed chapter-count override.

For each chapter in the session window:

1. Verifies predecessor state and prepares the work item via `next-translation-work-item`.
   On Turn 1 (or non-streaming runners), `plan_session_window()` projects consecutive
   same-model chapters fitting the `120,000`-token budget and
   `write_session_glossary_context()` writes `staging/chuong-NNNN-session-glossary-context.yaml`
   (capped at `MAX_SESSION_GLOSSARY_TERMS = 120`) alongside a `3,000`-character
   `prev_tail_path`. On warm Turn `2..K`, `prev_tail_path` is `null` and
   `write_delta_glossary_context()` emits `staging/chuong-NNNN-delta-glossary-context.yaml`
   only for new/updated/unloaded terms (or `null` when unchanged).
2. Runs a pre-batch `UltraQuotaGuard` check, plus mid-session 0-token `/usage` probes
   when remaining headroom drops below `TIGHT_QUOTA_HEADROOM = 0.08` or elapsed unprobed
   wall time reaches `MAX_UNPROBED_WALL_SECONDS = 420.0`. Healthy probes keep the warm
   session open; reaching a floor closes the session cleanly (`paused` or
   `quota_wait_5h`), closes SQLite, and releases `WorkspaceLock` before any outer-loop
   5-hour wait.
3. Opens or reuses a warm `AgyStreamSession` (`agy --input-format stream-json --output-format
   stream-json`, fallback to `run_phase(...)` for non-streaming runners such as `MockRunner`).
   Turn 1 embeds `.harness/source/agents/translator.md` and `style_path`; subsequent
   same-model turns reuse the warm session context. Budget rotation (`effective_context_tokens
   + next_cost > 120,000` or explicit `--batch-size`), model transitions (e.g., seed
   Chapter 3 `Neon` -> Chapter 4 `Helium`, or Attempt 3 / fast-fail recitation escalation
   to `--agy-fallback-model` `claude-sonnet-5-5-medium` with `3p` quota gating), errors,
   timeouts, or retries (`attempt >= 2`, which inject `last_err` feedback) call
   `_close_session()` and reset `session_glossary_baseline`.
4. The translator executes in 2 turns: parallel `view_file` reads in Turn 1 (skipping any
   `null` field), followed by translation, internal self-check, parallel `write_to_file`
   to `reports/runs/<run_id>/staging/`, and JSON status output in Turn 2.
5. The orchestrator runs structural and shift-left verification (`verify-staged-chapter`),
   blocking missing headers, missing blank line 2, any CJK ideographs, and abnormal early
   length ratios (`< 1.5` or `> 6.0` when `raw_cjk_count >= 200`).
6. The orchestrator executes atomic promotion (`promote-chapter`), applying
   `normalize_cjk_punctuation()` (including Kindle typography normalization), checking
   case-insensitive glossary consistency against full chapter context, merging proposals
   into `glossary.yaml`, writing periodic snapshots, updating `state.yaml`, moving the
   draft into `translations/`, and cleaning up per-chapter/session/delta staging files.
7. Saves state checkpoint in SQLite (`reports/runs/<run_id>/checkpoint.sqlite`) using
   `durability="sync"`, `PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;`, and
   `recursion_limit = max(2000, total_chapters * 2 + 100)`.

The Main Agent and Orchestrator avoid reading raw, staged, or translated chapter contents into
their context sessions. Only compact JSON execution summaries are exchanged:

```json
{
  "status": "ok|completed|blocked|error",
  "processed_count": 0,
  "chapter_start": null,
  "chapter_end": null,
  "next_chapter_id": null,
  "failure_reason": null
}
```

This prevents agent context growth from cumulative per-chapter logs while preserving
perfect resumability through `state.yaml`.

### 5. Promote Chapter Output

After staging, the coordinator first runs structural verification:

```powershell
$env:PYTHONUTF8=1
uv run python main.py verify-staged-chapter --workspace books/<book-slug> --chapter-id <chapter_id> --json
```

This verifies only the staged file shape, such as header format and required
blank separator. It does not check glossary quality and does not replace
promotion.

Then the coordinator runs promotion:

```powershell
$env:PYTHONUTF8=1
uv run python main.py promote-chapter --workspace books/<book-slug> --chapter-id <chapter_id> --json
```

Promotion validates the staged text, checks glossary consistency, merges valid
new glossary proposals, writes the final chapter under `translations/`, updates
`state.yaml`, and removes the staged draft files.

Promotion is blocked if:

- The staged text is missing, empty, or malformed.
- The proposal file is invalid YAML.
- A proposed glossary mapping conflicts with an existing glossary term.
- The staged translation uses a rejected glossary alias for a relevant term.

When promotion blocks, staged files remain in place so the same chapter can be
retried or inspected. Completed chapters remain clean up to the last successful
promotion.

### 6. Quality Assurance Gate

After translation, the QA skill runs:

```powershell
$env:PYTHONUTF8=1
uv run python main.py check-translation --workspace books/<book-slug>
```

QA writes `reports/qa-report.yaml` and checks structural completeness, missing
or empty translations, unbalanced straight/curly quotes (`""`, `“”`, `‘’` excluding
intra-word apostrophes) and brackets, source-aware terminal punctuation (comparing
against `raw_text` endings and short-ratio before warning), Chinese residue,
abnormal raw to Vietnamese length ratios (`[1.8, 5.5]` when `cjk_chars >= 100`,
`[0.6, 5.5]` when `cjk_chars == 0`, skipped below `100` CJK characters), archaic
modern-pronoun leaks, unresolved glossary conflicts, and rejected glossary alias usage.

The user approves QA only after reviewing the report:

```powershell
$env:PYTHONUTF8=1
uv run python main.py approve-qa --workspace books/<book-slug>
```

This creates `checkpoints/qa-approved.yaml`. Export is blocked until that
checkpoint is valid.

### 7. Export Ebooks

The export phase validates the QA checkpoint, compiles the canonical EPUB 3.3
book from `translations/`, runs EPUBCheck when configured, and optionally derives
Kindle AZW3, MOBI, and PDF formats via Calibre (`ebook-convert`):

```powershell
# Direct export CLI
$env:PYTHONUTF8=1
uv run python main.py export-book --workspace books/<book-slug> --formats epub,azw3,mobi,pdf

# Or unified orchestrator export phase
uv run python main.py orchestrate --workspace books/<book-slug> --formats epub,azw3,pdf
```

Exports are written under `exports/`. Book metadata (title, author) in exported ebooks
reflects the literary Vietnamese translated metadata resolved in `book.yaml`.
Because checkpoint approvals include evidence hashes, changing approved reports or
translation files invalidates the gate and forces review again.

### Failure And Resume Behavior

The pipeline is resumable by design. Each phase writes atomically, stores compact
result metadata under `reports/results/`, and keeps `state.yaml` as the source of
truth for completed raw and translation stages. If translation stops, rerunning
the harness translate skill resumes from the first pending chapter.

For long books, the main agent must not remember which chapters were promoted
across batches. It must call `next-translation-work-item` again and trust the
workspace state.

---

## Translation Style System

Translation quality is controlled through two independent layers that are set at
init time and remain fixed for the lifetime of the workspace.

### Layer 1 — Register (per-genre)

The `style.yaml` workspace snapshot carries a genre-specific **register**: the
tonal dialect for the book (archaic-formal, modern-colloquial, etc.). The
translator subagent reads this from `style_path` and applies it throughout the
chapter.

Bundled genre profiles live in `templates/styles/`:

| Profile name | File | Genre |
| --- | --- | --- |
| `general` | `general.yaml` | Neutral fallback — used when genre is unclear |
| `mat_the` | `mat_the.yaml` | Modern apocalypse / zombie survival |
| `do_thi` | `do_thi.yaml` | Modern urban / contemporary city life |
| `tien_hiep` | `tien_hiep.yaml` | Xianxia / cultivation / wuxia |

Each profile declares:

- `name`, `description`, `tone` — identity fields.
- `guidelines` — prose-level rules specific to this genre.
- `vocabulary` — Chinese-to-Vietnamese term overrides.
- `examples` — sample passages showing expected output.
- `register` — tonal register label (e.g. `hiện đại, đời thường, căng thẳng sinh tồn`).
- `emotion_guidelines`, `voice_guidelines`, `rhythm_guidelines` — craft rules
  for emotion, character voice, and sentence rhythm that the translator must
  apply.

Custom profiles can be provided at any path and passed to `--style` as an
explicit file path.

`TranslationStyle` in `models.py` is the Pydantic model for these files. All
craft fields are optional with empty defaults, so workspace snapshots from
before v2.2 still load without errors.

### Layer 2 — Craft (universal)

The translator prompt (`.harness/source/agents/translator.md`) carries universal
craft rules that apply to every book regardless of genre:

- **Emotional fidelity:** convey each character's felt experience using verbs
  and adjectives that carry emotional charge; do not flatten to neutral narration.
- **Prose rhythm:** vary sentence length and cadence — short clipped sentences
  in action, longer flowing sentences in reflection; avoid uniform cadence.
- **Natural dialogue voice:** render speech as a Vietnamese speaker would
  naturally say it; give characters distinct voices.
- **Show, don't report:** prefer concrete, sensory phrasing over flat
  descriptive narration.

The prompt mandates a 2-turn execution flow (parallel reads in Turn 1;
translation, mental self-check, parallel writes, and JSON response in Turn 2)
without wasting an extra tool turn re-reading `staged_txt`. All Vietnamese output
must carry full diacritics; no ASCII diacritic stripping is performed.

### Style resolution

`src/dich_truyen_agent/styles.py` exposes `resolve_style_path()` with three modes:

1. `--style` omitted → `templates/styles/general.yaml`.
2. `--style <bare-name>` → `templates/styles/<bare-name>.yaml`.
3. `--style <path>` where the path exists → used as-is.

An unrecognized bare name raises a `ValueError` with a clear message rather than
silently producing a missing-file path.

---

## Glossary Lifecycle

After crawl approval, the agent initializes and evolves `glossary.yaml` as
translation proceeds. Users can edit names or terms directly in the glossary or
ask the agent to lock canonical translations for important terms.

During translation, `prepare-translation-context` writes a bounded
`staging/chuong-NNNN-glossary-context.yaml` file for standalone work items, while
the warm orchestrator uses `write_session_glossary_context()` (a tiered Turn-1
lookahead capped at `MAX_SESSION_GLOSSARY_TERMS = 120` in
`src/dich_truyen_agent/glossary.py`) and `write_delta_glossary_context()` on warm
Turn `2..K` (`null` when unchanged). Both expose relevant glossary terms—including
optional character pronoun anchors (`narrator_pronoun` and `dialogue_pronouns`)—and
any rejected aliases from unresolved conflict records.

`promote-chapter` normalizes fullwidth CJK punctuation and Kindle typography
(`normalize_cjk_punctuation()` in `src/dich_truyen_agent/text_norm.py`: Unicode
`…`, per-line paired `“...”` and `‘...’` preserving intra-word apostrophes, and
trailing orphan divider cleanup) before computing hashes, blocks before writing to
`translations/` if the staged draft proposes a conflicting mapping or uses a rejected
alias (checked deterministically via `validate_staged_glossary_consistency()`),
compares existing vs proposed translations using `normalize_glossary_translation()`
(case- and whitespace-insensitive) so minor capitalization differences reuse the
existing canonical entry without raising false conflicts, and backfills missing
`note`, `narrator_pronoun`, or `dialogue_pronouns` metadata when a character later
speaks or acts directly. Periodic glossary snapshots
(`checkpoints/glossary-snapshots/chapter-NNNN.yaml`) are written forward-only at
Chapter 1 and every `glossary_snapshot_interval` chapters (default `50` via
`TranslationSettings`), and per-chapter, session, delta, and `attempt-*` staging
artifacts are cleaned up immediately after verified promotion. QA treats genuine
unresolved glossary conflicts as blocking findings.

---

## Harness Adapter Architecture

The workspace is operated through generated harness adapters rather than one
runtime-specific skill set. The shared architecture keeps one canonical source
of truth while still allowing each coding-agent runtime to use its native tools
for commands, bounded file reads, and subagent delegation.

- Canonical source lives in `.harness/source/`.
- Generated runtime adapters are committed so every harness can discover them
  without running setup first.
- Adapter names are prefixed to avoid duplicate or ambiguous discovery:
  `ag-*` for Antigravity, `cc-*` for Claude Code, `oc-*` for OpenCode, and
  `codex-*` for Codex.
- Root guide files are generated from shared main-agent logic:
  `AGENTS.md` contains the cross-harness guide and `CLAUDE.md` contains the
  Claude-specific panel.
- Claude Cowork reuses the generated `cc-*` skills and `cc_*` agents because it
  is built on Claude Code and reads the same `.claude/` adapters. It is declared
  as a `guide_profiles` entry (`cw`) so the sync tool renders a Cowork capability
  panel into `AGENTS.md` and `CLAUDE.md` without generating a duplicate `cw-*`
  adapter tree. Because Cowork does not fire hooks, the external-LLM guardrail is
  carried in skill/agent instruction text.
- OpenCode duplicate-discovery protection is declared in `opencode.json`; only
  the `oc-*` pipeline skills remain active for OpenCode.
- Translation orchestration is unified across harnesses through the LangGraph
  orchestrator (`main.py orchestrate`) and deterministic domain operations
  (`next-translation-work-item`, `verify-staged-chapter`, and `promote-chapter`);
  harness-specific code only controls native subagent dispatch.

Generated adapter locations:

```text
.agents/skills/ag-*         # Antigravity skills
.agents/agents/ag_*         # Antigravity subagents
.agents/hooks.json          # Antigravity PreToolUse external-LLM guardrail config
.agents/hooks/              # Antigravity hook script(s)
.claude/skills/cc-*         # Claude Code skills
.claude/agents/cc_*         # Claude Code subagents
.opencode/skill/oc-*        # OpenCode skills
.opencode/agent/oc-*        # OpenCode subagents
.codex/skills/codex-*       # Codex skills
.codex/agents/codex_*       # Codex subagents
```

Do not edit generated adapter files directly. Update `.harness/source/**`, then
regenerate and verify:

```powershell
$env:PYTHONUTF8=1
uv run python tools/sync_harness_adapters.py
uv run python tools/sync_harness_adapters.py --check
uv run pytest -q
uv run ruff check tools tests src main.py
```

Generated files include a `GENERATED from .harness/source` header. If a generated
file is stale, `tools/sync_harness_adapters.py --check` reports it.

---

## Architecture Decision Records

### ADR-0001: Shared Compact Translation Orchestration

- **Status:** Accepted
- **Date:** 2026-06-12
- **Architecture version:** v2

#### Context

The original translation loop delegated larger coordinator batches and required
harness instructions to parse progress and context separately. That worked for
short and medium books, but 1000+ chapter books risked main-agent context growth
from repeated per-chapter summaries and long-running coordinator state.

Codex exposed the pressure most clearly, but the underlying issue was not
Codex-specific. The repository has a multi-harness architecture, so fixing only
one adapter would create divergent behavior and harder recovery semantics.

The glossary quality gate already lived in `promote-chapter`, where staged
proposals and rejected aliases are checked before writing final translations.
Any orchestration redesign needed to preserve that promotion-bound gate.

#### Decision

Use one shared compact orchestration contract for every harness:

- Batch size is **5 chapters** for all harnesses.
- `next-translation-work-item --json` is the canonical work discovery and
  context path command.
- `verify-staged-chapter --json` performs structural staged-output checks only.
- `promote-chapter --json` remains mandatory after each staged chapter and
  preserves the glossary consistency gate.
- Coordinators return compact batch summaries only:
  `{status, processed_count, chapter_start, chapter_end, next_chapter_id,
  failure_reason}`.
- The main agent re-queries CLI state after each batch instead of accumulating
  promoted chapter arrays.

#### Consequences

- 1000+ chapter books can run through full automation using many fresh compact
  batches while keeping each coordinator context bounded.
- Main-agent memory growth is proportional to compact batch summaries, not raw
  chapter contents or cumulative chapter lists.
- Resume behavior remains deterministic because `state.yaml`, promoted file
  hashes, and checkpoints remain the source of truth.
- All harnesses share the same orchestration semantics; runtime-specific
  adapters only differ in native subagent dispatch.
- Promotion remains the only point that merges glossary proposals and writes
  canonical translations, so per-chapter glossary quality is not weakened.

#### Verification

The v2 contract is covered by tests for:

- compact pending/completed/blocked work-item payloads;
- structural staged verification;
- 1000+ chapter catalog compactness;
- generated harness adapter sync and shared batch-size wording;
- existing promotion blockers for conflicting glossary proposals and rejected
  aliases.

### ADR-0002: Configurable Compact Batch Size

- **Status:** Accepted
- **Date:** 2026-06-12
- **Architecture version:** v2.1

#### Context

The compact orchestration contract originally fixed the batch size at 5 for all
harnesses. That default is safe for 1000+ chapter books, but some workspaces and
models can tolerate larger batches, while constrained runs may need smaller
batches.

The repository already supports environment-based local configuration for
export tooling, and `.env` is ignored by git. The batch-size setting should
remain shared across harnesses rather than becoming adapter-specific.

#### Decision

Add `DICH_TRUYEN_TRANSLATION_BATCH_SIZE` as the shared translation batch-size
setting. The effective value is resolved through `show-translation-settings
--json`.

Precedence is:

1. explicit runtime argument, such as workflow `max_chapters`;
2. `.env` or process environment;
3. built-in default of 5.

Invalid values, including `0`, negative numbers, and non-integers, fail clearly
through the settings CLI.

#### Consequences

- All harnesses continue to share one compact orchestration contract.
- Operators can tune long-book throughput locally without editing generated
  adapters.
- The default remains conservative for memory safety.
- Translator isolation, sequential ordering, structural staging verification,
  and promotion-bound glossary gates are unchanged.

### ADR-0003: Genre-Aware Style Profiles and Emotional Craft

- **Status:** Accepted
- **Date:** 2026-06-15
- **Architecture version:** v2.2

#### Context

Translation output for `mo-ri-zhang-lang` (a modern zombie-survival novel) was
machine-like: characters' fear, panic, and banter did not come through, and
sentence rhythm was uniform regardless of scene pacing. Review identified two
root causes:

1. The translator prompt contained no guidance on emotional fidelity, prose
   rhythm, or character voice — it optimized for "professional, elegant, archaic"
   correctness only.
2. The style system had a single profile (`tien_hiep.yaml`), hardcoded as the
   default for every book. A zombie-apocalypse novel was being translated in
   archaic xianxia register, producing phrases like `"tại hạ xin cáo từ"` and
   `"thiên linh cái"` mid zombie-chase.

A secondary defect in the translator prompt — a "Lexical Sandbox Rule" with an
ASCII replacement table — was stripping Vietnamese diacritics and producing
output like `"Ngoi... la... ngoi... phuong... nao...?"` instead of fully
accented Vietnamese.

#### Decision

Separate **craft** (universal, every book) from **register** (per-genre,
per-book):

**Craft layer (translator prompt):** Rewrite Steps 4–5 and the self-review
checklist in `.harness/source/agents/translator.md` to mandate:

- Emotional fidelity — translate the character's felt experience, not just the
  literal words.
- Prose rhythm — vary sentence length and cadence to match scene pacing.
- Natural dialogue voice — render speech as a Vietnamese speaker would say it.
- Show, don't report — prefer concrete, sensory phrasing.
- Remove the ASCII diacritic-stripping rule; require fully-accented Vietnamese
  in all output.

**Register layer (style profiles):** Extend `TranslationStyle` with optional
fields `register`, `emotion_guidelines`, `voice_guidelines`, and
`rhythm_guidelines`. Provide four bundled profiles in `templates/styles/`:
`general` (neutral fallback), `mat_the` (apocalypse/survival), `do_thi`
(modern urban), and enrich `tien_hiep` with the new craft fields.

**Init flow:** Change the `--style` default from `tien_hiep` to `general`.
Add bare-profile-name resolution to `resolve_style_path()`. Document a
genre-recommendation step in the shared main-agent guide so the agent infers
genre and proposes a profile before `init-book` runs.

#### Consequences

- Future translations for any genre receive both correct register and explicit
  emotional-craft guidance.
- The wrong-register problem is eliminated for new books; existing workspace
  snapshots still load because all new `TranslationStyle` fields are optional
  with empty defaults.
- The diacritic-stripping defect is gone; the self-review checklist now verifies
  full diacritics explicitly.
- The `general` default prevents any book from silently receiving archaic
  xianxia styling.
- Translator isolation, sequential ordering, staging, promotion, and glossary
  gates are unchanged.
- A second "literary editor" refine pass was considered (Approach C) and
  rejected: it would double per-chapter cost, break the single-subagent-per-
  chapter contract, and add non-deterministic context coupling between passes.

#### Verification

- `TranslationStyle` loads with and without the new fields (backward compat).
- Each bundled profile passes `validate-style`.
- `load_selected_style` resolves bare profile names, explicit paths, and the
  `general` default.
- Translator prompt assertions: `"Emotional fidelity"`, `"Prose rhythm"`,
  `"dialogue voice"`, `"register"` present; `"Lexical Sandbox"` absent;
  `"diacritic"` present.
- Genre-recommendation section in shared guide: `"--style"`, `"genre"`,
  `"mat_the"`, `"recommend"` present.
- Generated adapters verified in sync via `sync_harness_adapters.py --check`.
- Full test suite: 311 passed, 1 skipped.

### ADR-0004: Claude Cowork Compatibility Profile

- **Status:** Accepted; delegation assumption superseded by ADR-0005
- **Date:** 2026-06-16
- **Architecture version:** v2.3

#### Context

Claude Cowork is Anthropic's autonomous desktop agent. It is built on Claude
Code, shares the plugin model, and reads the same `.claude/` adapters. Two of its
properties matter here: it executes Bash CLI commands (so `main.py` orchestration
works), but it does **not** fire Claude Code hooks, so the `check_external_llm.py`
guardrail hook is inert under Cowork. Whether a skill body can dispatch a subagent
in Cowork is officially undocumented, though Cowork inherits Claude Code's `Agent`
dispatch.

#### Decision

Support Cowork as a Claude-Code-compatible profile that reuses the generated
`cc-*` adapters instead of generating a separate `cw-*` adapter tree:

- Add an explicit external-LLM prohibition rule to the shared coordinator agent
  so the guardrail holds at instruction level across the whole delegation chain
  when hooks do not fire. The other workers (translator, metadata-translator) and
  the `translate-book` skill already carry this text.
- Introduce a `guide_profiles` manifest key. The sync tool renders each profile
  panel into `AGENTS.md` and `CLAUDE.md` but does **not** generate skills or
  agents for it.
- Add a Cowork capability panel that points users at the `cc-*` skills and
  documents the hooks gap and the subagent-dispatch verification step.

A full `cw-*` adapter set was rejected: Cowork reads `.claude/`, not a `.cowork/`
directory, so a separate tree would be ignored, and placing `cw-*` files into
`.claude/` would cause duplicate skill discovery with `cc-*` in both Claude Code
and Cowork — which Cowork cannot suppress because it has no hooks/config
equivalent to `opencode.json`.

#### Consequences

- Cowork runs the pipeline through the existing `cc-*` adapters with no duplicate
  discovery and no divergent adapter tree to maintain.
- The external-LLM guardrail is now enforced at instruction level for every
  harness, hardening behavior beyond hook-based blocking.
- Large-book support in Cowork depends on subagent dispatch, which is
  undocumented; the panel instructs users to verify dispatch on a small book
  first. No code path assumes Cowork-specific dispatch behavior.
- Translator isolation, sequential ordering, staging, promotion, and glossary
  gates are unchanged.

#### Verification

- The coordinator agent source and generated coordinator adapters contain the
  external-LLM prohibition.
- The manifest declares `guide_profiles: ["cw"]` and the `cw` panel source exists
  with the documented markers.
- `AGENTS.md` and `CLAUDE.md` both contain the Cowork panel; no `cw-*` skill or
  `cw_*` agent files are generated.
- `tools/sync_harness_adapters.py --check` reports a clean tree.

### ADR-0005: Cowork General-Agent Dispatch

- **Status:** Accepted
- **Date:** 2026-06-16
- **Architecture version:** v2.4
- **Supersedes:** ADR-0004 delegation assumption

#### Context

ADR-0004 assumed Cowork inherits Claude Code's `Agent` dispatch and could run the
`cc_coordinator` -> `cc_translator` delegation chain, pending a small-book
verification. Real-world Cowork testing disproved this: Cowork's `Agent` tool
exposes only **built-in** agents, so project-defined `cc_*` subagents are not
dispatchable. Testing also showed `uv run python main.py` fails in Cowork's Linux
sandbox because the committed `.venv` is a Windows virtualenv; the working form is
`UV_CACHE_DIR=/tmp/uv-cache uv run --isolated --python 3.13 main.py ...`.

#### Decision

Reuse the OpenCode dispatch shape for Cowork without adding a `cw-*` adapter tree:

- Add a **Cowork Fallback Dispatch** block to `.harness/source/dispatch/translate-cc.md`
  (and therefore to the generated `cc-translate-book` skill). Under Cowork the Main
  Agent runs the compact per-chapter loop itself (no Coordinator tier) and
  dispatches a built-in `general-purpose` agent per chapter, instructing it to read
  and follow `.claude/agents/cc_translator.md`; metadata uses
  `.claude/agents/cc_metadata_translator.md`.
- Document the isolated-venv CLI form and the no-custom-subagent reality in the
  Cowork capability panel (`cw.md`).

The guide-only Cowork profile from ADR-0004 is retained — no `cw-*` skills or
agents are generated. Only the cc dispatch text and the Cowork panel change.

#### Consequences

- Cowork can run the full translation loop using a built-in worker, with token
  protection intact: the Main Agent never reads raw chapters; only the dispatched
  general worker does.
- The Cowork path has no coordinator tier, matching OpenCode. Large-book batching
  is driven by the Main Agent loop in the skill body.
- Claude Code proper is unchanged: it still uses the `cc_coordinator` /
  `cc_translator` path; the fallback block is explicitly Cowork-scoped.
- The Cowork CLI form differs from Windows; the panel documents both.

#### Verification

- `.harness/source/dispatch/translate-cc.md` contains the `Cowork Fallback Dispatch`
  block with `general-purpose`, `cc_translator.md`, `uv run --isolated`, and
  `no separate subagent tier`.
- The generated `.claude/skills/cc-translate-book/SKILL.md` contains the fallback.
- The `cw` panel documents the isolated-venv CLI, the not-dispatchable reality, and
  the general-agent dispatch.
- `tools/sync_harness_adapters.py --check` reports a clean tree.

### ADR-0006: LangGraph Agent Orchestrator & Durable SQLite Checkpoints

- **Status:** Accepted
- **Date:** 2026-09-25
- **Architecture version:** v2.5
- **Supersedes:** Multi-tier harness coordinator subagents and harness-specific translation loops

#### Context

Previous iterations relied on coordinator subagents (`ag_coordinator`, `cc_coordinator`, etc.)
or prompt-driven Main Agent loops to orchestrate translation batches, gate approvals,
and handle errors. This had several drawbacks:
1. Each harness required disparate dispatch logic (workflows in Claude Code, general agent tasks in OpenCode, subagents in Antigravity).
2. Coordinating long-running workflows across hundreds or thousands of chapters risked context overflow and unrecoverable interruptions.
3. Pause, resume, and gate verification logic was fragmented across separate commands (`approve-crawl`, `approve-qa`, `check-gate`).

#### Decision

Implement a unified, deterministic LangGraph-based orchestrator in `src/dich_truyen_agent/orchestrator/`
exposed through `main.py orchestrate`:
- State graph manages the complete lifecycle: `crawl` -> `crawl_decision` -> `translate` -> `qa` -> `qa_decision` -> `export`.
- Persistence backed by `SqliteSaver` in `books/<book-slug>/.orchestrator/checkpoints.sqlite3`.
- Bounded batch loops (`TranslationState` with `batch_size`, `max_chapters`, `consecutive_failures`) maintain token isolation.
- Native harness translator subagent (`agy`) is invoked inside the worker boundary; the Main Agent only receives compact CLI JSON outputs.
- Harness skill adapters (`ag-*`, `cc-*`, `oc-*`, `codex-*`) are simplified to thin CLI entrypoints targeting `main.py orchestrate`.
- Retired legacy coordinator subagents and Claude workflow JS files.

#### Consequences

- One single orchestrator engine runs across all harnesses on Windows and Linux.
- Runs can be interrupted at any chapter or decision point and resumed deterministically with `--resume`.
- Gate checks and approvals are automated with `--auto-approve` or interactive decisions (`--decision approve`).
- Cross-platform file locking (`WorkspaceLock`) prevents concurrent mutations.

---

### ADR-0007: Unified Orchestrator CLI, Frozen Prefix Scope & Interactive Approval UX

- **Status:** Accepted
- **Date:** 2026-09-26
- **Architecture version:** v2.6
- **Supersedes:** Separate init/crawl/translate commands and manual approval-only flows

#### Context

While v2.5 introduced LangGraph orchestration, running a new novel still required multiple manual steps:
1. `init-book` to create the workspace.
2. `orchestrate` with separate flags and approvals.
3. No mechanism to test or translate a small prefix (e.g., first 3 chapters) with full source provenance; `--max-chapters` only truncated the download without preserving source evidence.
4. Workspace locking was inside `reports/runs/`, leaving initial workspace creation unprotected from race conditions.
5. Operators in interactive terminals had to exit, inspect reports, and rerun `orchestrate --resume --decision approve` manually instead of reviewing and approving directly.

#### Decision

Extend `main.py orchestrate` with unified inputs, frozen scope provenance, external locks, and interactive UX:
- **One-Command URL Execution:** `orchestrate --url <url> --slug <slug> --style <style> [--limit N]` automatically initializes the workspace (discovering or verifying metadata title) under an external lock.
- **Frozen Prefix Scope:** When `--limit N` is specified, `reports/source-scope.yaml` records the complete discovered source catalog alongside the selected prefix IDs and a cryptographic source digest. Gate evidence incorporates this file. Modifying the scope limit on an existing scoped workspace is blocked.
- **External Workspace Locking:** Locks are anchored at `<books-root>/.orchestrator-locks/<slug>.lock`, protecting the workspace from the start of auto-initialization through export.
- **Interactive Approval UX:** In interactive TTY environments, gate interrupts display concise metrics, warning summaries, report hashes, and prompt `[y/N]`. Affirmative input continues immediately in the same process; negative rejects; Enter/EOF defers safely with exit code 2.
- **Clean-Only Auto-Approval (`-y`, `--yes`):** Automatically approves gates only when reports have zero warnings and zero errors. Any warning defers to human review.
- **Strict Policy Pinning:** Run configuration (phase span, models, scope limit, timeouts, batch size) is serialized into `run_summary.json` at run creation; `--resume` rejects conflicting command-line overrides and verifies source digest integrity.
- **Legacy Compatibility:** Full-book workspaces and legacy workspaces lacking `scope_managed` remain fully supported without requiring scope files.

#### Consequences

- Novel translation can be kicked off with a single CLI command from source URL to EPUB/PDF.
- Prefix testing is fully reproducible, deterministic, and auditable against the entire source novel catalog.
- Human-in-the-loop terminal sessions have a frictionless, safe review-and-approve flow.
- Non-interactive, CI, or subagent runners retain full headless safety and deterministic exit codes.

---

### ADR-0008: LLM-Driven Novel Author Discovery and Metadata Translation

- **Status:** Accepted
- **Date:** 2026-09-26
- **Architecture version:** v2.7
- **Supersedes:** Brittle regex author scraping and decoupled metadata translation

#### Context

When initializing novel workspaces automatically from source URLs (via `orchestrate --url <url>`
or `init-book`), operators frequently omit the author name. Traditional novel crawlers rely on
hardcoded regex patterns to scrape author names (e.g. `作者：...`, `xxx 著`, `meta[name=author]`).

This regex approach proved brittle in practice across Chinese novel websites:
1. Many modern novel platforms (e.g., 69shuba) embed catalog metadata inside inline JavaScript
   variables (such as `var bookinfo = {articlename: "...", author: "..."};`) or non-standard
   DOM structures that static CSS selectors and regex miss.
2. Hardcoding site-specific scraping rules creates technical debt and contradicts the agent-native
   architecture.
3. Metadata translation was decoupled from author discovery: if the crawler failed to extract
   the author, `book.yaml` held `"Unknown"`, resulting in exported ebooks with untranslated or
   missing author attribution (`"Khuyết Danh"`).
4. Full catalog HTML pages cannot be loaded into the Main Agent session due to token limits
   (thousands of chapter links bloat HTML beyond 50,000 tokens).

#### Decision

Implement LLM-driven author discovery combined with metadata translation during the orchestrator's
metadata preparation node:

- **Bounded Catalog Intro Extraction:** During crawling, `extract_catalog_intro()` extracts a
  bounded text snippet (< 3,000 characters) from the index HTML and saves it to
  `reports/catalog_intro.txt`. It strips bulky chapter link elements (`<a>`, `selector`) while
  explicitly preserving inline `<script>` blocks containing metadata keywords (`author`, `bookinfo`,
  `articlename`, `ld+json`), `<meta>` tags, and title/synopsis text.
- **Unified Metadata Agent Persona:** Upgrade `ag_metadata_translator` (`.harness/source/agents/metadata-translator.md`)
  with dual responsibility:
  1. If `author` in `book.yaml` is `"Unknown"`, read `reports/catalog_intro.txt` and identify the
     Chinese author using natural language reading comprehension, without regex constraints.
  2. Translate both Chinese title and author into elegant Sino-Vietnamese (Title Case). If the author
     is genuinely absent from the catalog text, assign `"Khuyết Danh"`.
  3. Update `book.yaml` with the resolved `author`, `translated_title`, and `translated_author`.
- **Single Invocation Efficiency:** Author discovery and metadata translation occur within a single
  subagent process invocation, saving startup latency (~15–20s) and avoiding external LLM APIs.
- **Kindle AZW3 & PDF Derivatives:** Extend ebook export with Calibre integration (`ebook-convert`)
  to produce Kindle AZW3, MOBI, and PDF derivatives from the canonical EPUB 3.3, carrying the
  resolved metadata.

#### Consequences

- Eliminates fragile regex author scrapers across novel catalog sites.
- Safely handles inline JS objects, meta tags, and diverse catalog layouts without token bloat.
- Guarantees exported ebooks (EPUB, AZW3, MOBI, PDF) contain accurate, translated Sino-Vietnamese
  title and author metadata.
- Preserves backward compatibility: if `reports/catalog_intro.txt` is missing, the metadata
  translator falls back gracefully to translating existing `book.yaml` metadata.

#### Verification

- Unit tests verify `extract_catalog_intro()` extracts metadata scripts and strips chapter lists.
- Unit tests verify `metadata_node` constructs correct prompts and validates updated `book.yaml`.
- End-to-end runs across varied novel sources (e.g. Piaotia and 69shuba) successfully discover
  novel authors and generate EPUB and AZW3 exports.
- All unit and integration test suites pass (611/611 tests).

---

### ADR-0009: Agy Ultra Zero-Credit Guard, Warm Stream-JSON Micro-Batches & Lean Context

- **Status:** Accepted
- **Date:** 2026-11-28
- **Architecture version:** v2.8
- **Supersedes:** Gemini 3.8 Flash defaults, cold per-chapter `--print` invocations, `.agent/` Antigravity adapter directory, and legacy QA/glossary strictness thresholds

#### Context

Telemetry from production runs across 12 novels on `agy 1.5.18` (Windows) and platform changes exposed critical reliability, cost, and throughput issues:

1. **Gemini 3.8 / Argon Sunset (2026-11-30) & Ultra Quota Constraints:** `gemini-3.8-flash-*` and `gemini-4-argon-*` were scheduled for removal from `agy models`, breaking `BookOrchestrator` model preflight. Google AI Ultra 5-hour and weekly quota applies exclusively to authenticated `agy` CLI runs (external API keys incur separate billing and violate project guardrails), and runs needed hard protection against spilling into paid AI Credits (`useG1Credits`).
2. **Headless Worker Exploration & Permission Exposure:** On `agy 1.5.18`, `--agent ag_translator` did not automatically load `.agent/agents/ag_translator.md` in headless `-p` mode, causing workers to spend 32–82 tool steps probing repository code to infer formatting and schemas (`274K–664K` uncached input tokens and `160–359s` per chapter).
3. **`O(N^2)` Context Bloat & Cold Process Overhead:** On 1,300–2,100 chapter books, `glossary.yaml` reached `515–847 KB`, and `translator.md` instructed workers to read both global `glossary.yaml` and full `prev_translation_path` (`~14 KB`), plus perform an extra re-read turn of `staged_txt`, inflating latency and `thinking_tokens` (`61%–80%` of output tokens).
4. **QA / Glossary Friction Blocking `-y` Auto-Approval:** `qa.py` flagged normal Chinese-to-Vietnamese expansion (`3.4x–4.3x`) as abnormal above `2.0x`, `glossary.py` raised case-sensitive false conflicts (e.g., `Thính U Tổ sư` vs `Thính U tổ sư`), CJK residue was only caught post-book in QA, and `cli.py` imported a non-existent `dich_truyen_agent.qa.models.QAReport`.
5. **Hook & Storage Defects:** `.agents/hooks.json` lacked the required top-level named hook wrapper, `check_external_llm.py` failed to read `tool_call.get("args")` and lacked `google.genai`, and per-chapter `glossary-snapshots/` copies consumed `385–487 MB` on long books.

#### Decision

Implement a coordinated set of quota, runner, context, and quality-gate upgrades across `v2.8`:

1. **Two-Layer Ultra Zero-Credit Guard (`src/dich_truyen_agent/orchestrator/quota.py`):**
   - **Layer 1 (Hard Credit Lock & Permission Sandbox):** `build_phase_settings_json()` in `orchestrator/runners/agy.py` passes an ephemeral `--settings <json>` payload to every `agy` invocation with `"useG1Credits": false`, `"agentMode": "accept-edits"`, `"toolPermission": "request-review"`, `"allowNonWorkspaceAccess": false`, and phase-scoped `permissions.allow` / `permissions.deny` rules (denying `command(*)`, `mcp(*)`, `execute_url(*)`, and protected workspace metadata/canonical files). `--allow-harness-permission-bypass` remains opt-in (`False` by default).
   - **Layer 2 (Zero-Token `/usage` Probe & Outer-Loop 5h Wait):** `UltraQuotaGuard` probes `agy -p "/usage" --output-format json` (explicitly omitting `--disable-slash-commands`) before `metadata_node`, `profile_repair_node`, and each translation batch, parsing `gemini-5h` and `gemini-weekly` buckets from `Gemini Models` (degrading gracefully to `proceed` if buckets are unavailable). Weekly floor (`quota_floor_weekly`, default `0.10`) pauses cleanly (`exit_code=2`). 5-hour floor (`quota_floor_5h`, default `0.10`) transitions to `status="quota_wait_5h"` when `quota_auto_wait_5h=True` (default): `GraphRunner` saves state with `durability="sync"`, `BookOrchestrator` closes `checkpoint.sqlite` (`PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;`), releases `WorkspaceLock`, sleeps interruptibly outside the graph (up to `18,600s` with `+30s` buffer, capped at `2` consecutive cycles without progress), and re-enters via `_run_once_resume()`. Reactive quota/rate-limit errors release the chapter's attempt slot via `AttemptJournal.release()` before re-probing.
   - **LangGraph `1.2.12` 3-Branch Resume (`GraphRunner.run`):** Handles (1) pending `interrupt()` via `Command(resume=...)`, (2) mid-graph recovery (`state_snapshot.next` non-empty) via `invoke(None, durability="sync")`, and (3) resumption from `END` after `paused` / `quota_wait_5h` via an explicit state-reset dictionary (`{"status": "running", ...}`), plus `recursion_limit = max(2000, total_chapters * 2 + 100)`.
2. **Gemini 4 Tiered Model Routing (`orchestrator/models.py`, `runners/base.py`, `cli.py`):**
   - Replace Gemini 3.8 defaults with `global_model = "gemini-4-neon-high"` (`--agy-model` / `DICH_TRUYEN_GLOBAL_MODEL`), `escalation_model = "gemini-4-neon-medium"` (`--agy-escalation-model` / `DICH_TRUYEN_SEED_MODEL`), `translation_model = "gemini-4-hydrogen-medium"` (`--agy-translation-model` / `DICH_TRUYEN_TRANSLATION_MODEL`, promoted from `gemini-4-hydrogen-low` after the live 3-chapter benchmark gate in `docs/benchmarks/2026-11-28-gemini-4-hydrogen-low-vs-medium.md`), and `seed_chapters = 3` (`--seed-chapters` / `DICH_TRUYEN_SEED_CHAPTERS`), plus `--quota-floor-5h`, `--quota-floor-weekly`, and `--no-quota-wait`.
   - `resolve_model_for_phase()` routes `profile_repair` to `global_model`, `metadata_translation` to `escalation_model`, and `chapter_translation` to `escalation_model` for chapters `<= seed_chapters` or retries (`attempt >= 2`), using `translation_model` for bulk first-attempt chapters. Preflight validates all three model slugs against `agy models`.
3. **Warm Stream-JSON Micro-Batches & Embedded Prompts (`runners/agy_stream.py`, `graph.py`):**
   - `AgyRunner.open_translation_session()` launches `AgyStreamSession` (`--input-format stream-json --output-format stream-json`) pinned to `project_root` under `WindowsJobObject` (or POSIX process groups), tracking per-turn token and duration deltas into `RunSummary` (`total_usage`, `cache_hit_ratio`, `quota_snapshots`, `quota_wait_events`).
   - `translate_node`, `metadata_node`, and `profile_repair_node` embed authoritative instructions (`translator.md`, `metadata-translator.md`, `CrawlProfile` YAML schema) in prompts. Turn 2..K in a same-model micro-batch reuse the warm session context; sessions close cleanly at batch end, model change, error, timeout, or retry (`attempt >= 2`, injecting `last_err` feedback). `MockRunner` and non-streaming runners retain `run_phase()` compatibility.
4. **Lean Context Diet & `.agents/` Adapter Unification (`workspace.py`, `translator.md`, `tools/sync_harness_adapters.py`):**
   - `prepare_translation_context()` writes `staging/chuong-NNNN-prev-tail.txt` (`prev_tail_path`: heading + trailing lines up to `1,800` chars). The translator prompt supplies only `style_path` (Turn 1), `raw_path`, `glossary_context_path`, and `prev_tail_path` (never global `glossary.yaml` or full previous chapters), and `translator.md` enforces strict 2-turn execution without re-reading `staged_txt`.
   - `tools/sync_harness_adapters.py` moves Antigravity generated adapters from `.agent/` to `.agents/` (removing obsolete `.agent/` paths), updates agent frontmatter (`subagent: true`, `mainAgent: true`, `commandExecutionPolicy: off`), wraps `.agents/hooks.json` under `"external-llm-guardrail"`, and updates `check_external_llm.py` (`args` + `arguments`, `google.genai`, word-boundary import regex).
5. **Shift-Left QA, CJK Normalization & Forward-Only Storage (`text_norm.py`, `workspace.py`, `qa.py`, `glossary.py`, `cli.py`):**
   - `normalize_cjk_punctuation()` in `src/dich_truyen_agent/text_norm.py` converts fullwidth CJK punctuation to Vietnamese publishing punctuation (`「」` -> `“”`, `『』` -> `‘’`, etc.) inside `promote_chapter_translation()` prior to computing `dest_after_sha`.
   - `verify_staged_chapter()` enforces `# Chương <id>` / `# Chuong <id>`, blank line 2, zero-tolerance `CJK_IDEOGRAPH_RE` scan, and early length ratio bounds (`1.5..6.0` when `raw_cjk_count >= 200`).
   - `qa.py` applies `[1.8, 5.5]` length bounds for `cjk_chars >= 100` (`[0.6, 5.5]` for `cjk_chars == 0`, skipped below `100` CJK chars). `cli.py` fixes `_print_paused_approval_summary()` to import `QAReport` from `dich_truyen_agent.models`.
   - `glossary.py` adds `normalize_glossary_translation()` (`" ".join(value.split()).casefold()`) across `find_proposal_conflicts()`, `prepare_glossary_merge()`, and `merge_glossary_proposals()`.
   - Forward-only storage: `TranslationSettings.glossary_snapshot_interval` (default `50`) limits `checkpoints/glossary-snapshots/` writes to Chapter 1 and interval multiples when proposals exist, and `promote_chapter_translation()` removes per-chapter `glossary-context.yaml`, `prev-tail.txt`, and `attempt-*` staging files after verified promotion without modifying historical book workspaces.

#### Consequences

- **Zero paid credit risk:** `"useG1Credits": false` and `/usage` floor checks prevent accidental credit spend, while outer-loop 5-hour waits keep long books running unattended without holding SQLite locks or `WorkspaceLock`.
- **Dramatically lower token & time cost:** Embedded instructions, `--settings` command denial, warm stream-json prefix reuse, `prev_tail_path`, and 2-turn execution eliminate repository exploration and `O(N^2)` context growth.
- **Clean `-y` automation:** Shift-left CJK checks, CJK-aware QA length ratios, and case-insensitive glossary matching prevent false blockers while preserving deterministic promotion gates.
- **Forward-only compatibility:** Existing workspaces and `MockRunner`-based workflows continue operating without retroactive rewrites or migrations.

#### Verification

- Unit and integration tests cover `UltraQuotaGuard` parsing/routing, `AgyStreamSession` NDJSON deltas/timeouts/cleanup, LangGraph `durability="sync"` 3-branch resume and outer-loop 5-hour waits, Gemini 4 tiered routing and CLI overrides, `prev_tail_path`, `normalize_cjk_punctuation()`, shift-left `verify_staged_chapter()`, CJK-aware `qa.py` thresholds, case-insensitive `glossary.py` merging, `.agents/` adapter sync, and `check_external_llm.py` hooks.
- Full offline quality gate passes via `pytest`, `ruff check`, `ruff format --check` on changed Python files, `tools/sync_harness_adapters.py --check`, and `uv lock --check`.

---

### ADR-0010: Zero-Config Adaptive Session Engine, Zero-Redundancy Warm Context, Kindle Typography & Unattended `-y` Gates

- **Status:** Accepted
- **Date:** 2026-11-28
- **Architecture version:** v2.9
- **Supersedes:** Fixed 5-chapter batch default (`DICH_TRUYEN_TRANSLATION_BATCH_SIZE` in `.env` template), redundant warm-turn `prev_tail_path` and full-glossary reads, straight-quote / ASCII-ellipsis output drift, and false-warning `-y` gate pauses on clean catalogs and chapters

#### Context

Empirical measurements across 15 novel workspaces in `books/` and `v2.8.0` `run_summary.json` telemetry exposed four bottlenecks in fixed `batch_size=5` execution and `-y` gating:

1. **Extreme chapter length variance:** Raw chapter lengths span **`26` to `13,667` CJK characters** (`quan-zhi-fa-shi` `~2,221` CJK chars vs `gou-zai-chu-sheng-mo-men-dang-ren-cai` `26–8,309` CJK chars vs `shu-shi-shou-ce` up to `13,667` CJK chars / `61.9 KB` Vietnamese). Fixed 5-chapter batches underfill short-chapter novels (leaving Gemini 4 warm context at `~85k–95k` tokens, under 10% of the 1M+ window) while risking bloat on mega-chapters.
2. **Cold-start vs. warm-turn cost & non-sticky outliers:** Turn 1 cold starts consume `48k–53k` uncached input and `5,400–9,750` thinking tokens (`50s–64s`), whereas warm Turn `2..5` drops to `13.8k–17.3k` input and `531–1,274` thinking tokens (`32s–42s`). However, occasional multi-step turns (e.g., `13` tool steps pushing `cache_read` to `268k` before dropping back to `190k`) show that session depth calibration must be **per-turn (non-sticky)** so one outlier turn does not permanently shrink remaining turns.
3. **Warm-turn read redundancy & punctuation drift:** On Turn `2..K`, workers still executed `view_file(prev_tail_path)` (re-reading `1,800` chars already written in the active KV-cache) and re-read chapter glossary terms already loaded at Turn 1, while 1,000–2,000+ chapter books risk bloated Turn-1 glossaries. Meanwhile, across `70` real chapters (`2,332` dialogue lines), `0 / 2,332` lines had odd quotes, yet `gemini-4-hydrogen-medium` emitted straight `"..."` and ASCII `...` plus trailing orphan dividers after Turn `6+`.
4. **False-positive `-y` gate stops:** Production `-y` runs paused at `crawl_approval` on clean books due to author-side ordinal quirks (duplicate ordinals or out-of-scope extras), valid short author notes meeting `min_chapter_characters`, and chapters ending in dates/lists without terminal punctuation in the Chinese source.

#### Decision

Implement a zero-config adaptive engine, lean warm-context delta protocol, deterministic typography polish, and clean `-y` gate separation in `v2.9`:

1. **Zero-Config `AdaptiveSessionController` (`src/dich_truyen_agent/orchestrator/session_budget.py`, `models.py`, `orchestrator/models.py`, `cli.py`, `.env.example`):**
   - Set `TranslationSettings.batch_size`, `OrchestratorConfig.batch_size`, and `RunPolicy.batch_size` default to `None` (`"batch_mode": "adaptive"` in `show-translation-settings`), removing `DICH_TRUYEN_TRANSLATION_BATCH_SIZE` from `.env.example`. Explicit `--batch-size <N>` (and legacy env vars) remain supported as optional fixed overrides.
   - Size warm sessions around `TARGET_SESSION_CONTEXT_TOKENS = 120_000` using `compute_base_session_overhead(glossary_chars)` (`BASE_SESSION_FIXED_TOKENS = 34_000 + glossary_chars // 3`) and `estimate_chapter_cost(raw_cjk_chars)` (`FIXED_TURN_FRAMING_TOKENS = 2_200 + int(raw_cjk_chars * 2.8)`).
   - Calibrate per-turn with Priority 1 exact `context_tokens` (`input_tokens + cache_read_tokens + output_tokens` from the turn's final `agent_response` `step_update` in `AgyStreamSession`, anchoring both `est_cumulative_tokens` and `effective_context_tokens`), Priority 2 `(input_tokens + cache_read_tokens) // llm_call_count`, and Priority 3 `(input_tokens + cache_read_tokens) // max(3, round((step_count or 9) / 3))` fallback, always allowing at least `1` chapter per session (`session_turns <= 0` never rotates early).
   - Keep `seed_chapters = 3` (`gemini-4-neon-medium`) by default to anchor character pronouns and voice at book start, and add mid-session 0-token `/usage` probes (`should_probe_quota_mid_session()` when remaining headroom `< TIGHT_QUOTA_HEADROOM = 0.08` or unprobed wall time `>= MAX_UNPROBED_WALL_SECONDS = 420.0`) that keep healthy warm sessions open.
2. **Zero-Redundancy Warm Context (`src/dich_truyen_agent/glossary.py`, `workspace.py`, `orchestrator/graph.py`, `.harness/source/agents/translator.md`):**
   - At Turn 1 (or cold start), `_plan_session_window_raw_paths()` projects consecutive same-model chapters fitting the budget and `write_session_glossary_context()` writes `staging/chuong-NNNN-session-glossary-context.yaml` capped at `MAX_SESSION_GLOSSARY_TERMS = 120` (100% of opening chapter terms, then `is_canonical`, `category == "character"`, and multi-chapter frequency in upcoming window chapters), paired with a `3,000`-character `prev_tail_path`.
   - On warm Turn `2..K`, `prev_tail_path` is set to `null` and `write_delta_glossary_context()` emits `staging/chuong-NNNN-delta-glossary-context.yaml` only for terms absent from or mutated relative to `session_glossary_baseline` (otherwise passing `glossary_context_path: null`).
   - `_close_session()` resets `session_glossary_baseline` and cleans leftover session files on any rotation, model switch, error, or retry; `promote_chapter_translation()` cleans `*-session-glossary-context.yaml` and `*-delta-glossary-context.yaml` while `validate_staged_glossary_consistency()` continues validating full per-chapter `rejected_aliases`.
3. **Deterministic Kindle/EPUB Typography Polish (`src/dich_truyen_agent/text_norm.py`, `src/dich_truyen_agent/qa.py`):**
   - Extend `normalize_cjk_punctuation()` (executed deterministically before `dest_after_sha`) to collapse `...` / `……` runs into Unicode `…` with spacing normalization, convert per-line even-count straight `"..."` to `“...”` and `'...'` to `‘...’` (while stashing URLs and protecting intra-word apostrophes `(?<=\w)'(?=\w)`), and strip orphan divider lines only at the trailing end of the chapter body.
   - Extend `run_qa_check()` in `qa.py` to check balanced curly double quotes (`“ vs ”`) and curly single quotes (`‘ vs ’`, ignoring intra-word `(?<=\w)’(?=\w)`).
4. **Unattended `-y` Gate Refinements (`src/dich_truyen_agent/models.py`, `crawl_reports.py`, `qa.py`):**
   - Add `CrawlReport.catalog_notes: list[str]` (backward-compatible default `[]`). Keep `validate_discovered_catalog()` blocker contracts unchanged, while `build_crawl_report()` routes non-blocking ordinal quirks (`duplicate chapter ordinal:`, `clear numeric chapter gaps:`, `chapter ordinals are not strictly increasing`, `* chapters do not have parsed ordinals`) and clean short chapters (`char_len >= min_chapter_characters` with no residue) into `catalog_notes` instead of `warnings`.
   - Make `qa.py` terminal punctuation warnings source-aware: check `_strip_terminal_wrappers(raw_text)` against `_RAW_TERMINAL_PUNCT` and short-length ratio (`cjk_n >= 100` and ratio `< 1.8`) so unpunctuated source endings (e.g., dates/author sign-offs) do not emit false warnings when length is preserved.
5. **YAGNI Rejection of LLM Post-Audit:**
   - Do not add a secondary LLM arc-audit pass; deterministic shift-left CJK/length checks, pronoun-anchored glossary validation, and curly-quote/punctuation QA prevent reader-impacting defects at zero extra LLM cost.

#### Consequences

- **Zero-config throughput scaling:** Short-chapter novels naturally pack more turns per warm prefix-cached session while mega-chapters rotate safely within `120,000` tokens, with no manual batch-size tuning in `.env`.
- **Leaner warm turns & consistent typography:** Eliminating redundant Turn `2..K` `view_file` reads and unifying `“...”` / `‘...’` / `…` across `Neon` and `Hydrogen` tiers produces clean Kindle/EPUB formatting deterministically.
- **Reliable unattended `-y` runs:** Real blockers (missing chapters, residue, low-length chapters, CJK leaks, glossary conflicts, missing source-backed punctuation) still pause or block, while clean catalog quirks no longer stall automation.

#### Verification

- Dedicated offline unit and integration tests cover `AdaptiveSessionController` / `session_budget.py`, tiered `write_session_glossary_context()` & `write_delta_glossary_context()`, `normalize_cjk_punctuation()` typography & trailing-divider stripping, `CrawlReport.catalog_notes` routing, curly-quote & source-aware terminal punctuation QA, and `translate_node` warm-turn integration in `tests/test_session_budget.py`, `tests/test_glossary.py`, `tests/test_translation.py`, `tests/test_crawl_reports.py`, `tests/test_qa.py`, and `tests/test_orchestrator_translation_graph.py`.
- Full offline quality gate passes via `uv lock --check`, `ruff format --check`, `ruff check`, `tools/sync_harness_adapters.py --check`, and `uv run python -m pytest -q`.

---

### ADR-0011: Surgical In-Session Repair, Uncapped Active Glossary & Long-Novel Scale Engine

- **Status:** Accepted
- **Date:** 2026-12-01
- **Architecture version:** v2.10
- **Design spec:** [2026-12-01-v210-surgical-repair-and-scale-design.md](docs/superpowers/specs/2026-12-01-v210-surgical-repair-and-scale-design.md)
- **Supersedes:** Fixed `160`-term opening-chapter glossary cap, conflict-log writes inside `validate_staged_glossary_consistency()`, full-chapter cold-restart retries for minor header/CJK/glossary defects, static `120,000`-token ceiling on `>= 10,000` CJK chapters, uncached `glossary.yaml` reloads, and `O(N^2)` SHA-256 scans over `translations/`

#### Context

Production telemetry across a complete `1,298`-chapter run of *Kiếm Lai* on `v2.9.0` exposed four scale and retry bottlenecks on long chapters (`10,000+` CJK characters, `6,486` glossary entries):

1. **Opening-chapter glossary truncation & feedback-loop blocking:** Capping Turn-1 opening terms at `160` dropped matched locations/items, prompting translators to coin conflicting aliases in `staged_yaml`. `validate_staged_glossary_consistency()` blocked promotion AND persisted the rejected proposal to `glossary-conflicts.yaml`, compounding into `86` `promote_failed` retries and `150` post-translation QA blockers.
2. **Full-chapter retries on minor local defects:** Missing line-2 blank separators, minor header formatting drift, `1–5` leftover CJK characters, or localized glossary mismatches closed the warm session and restarted the entire chapter on `gemini-4-neon-medium`, driving `74` `verify_failed` retries (`14.1%` of total wall time).
3. **`O(N^2)` file hashing, repeated YAML parsing, and tight `120k` ceiling:** Re-hashing all promoted `translations/*.txt` twice per chapter and re-parsing `glossary.yaml` multiple times per chapter (including a discarded draft context in `next_translation_work_item()`) degraded throughput, while `10,000+` CJK chapters rotated sessions after a single turn under `120,000` tokens.
4. **Telemetry & `tien_hiep` style gaps:** `run_summary.json` omitted failure reasons and retry breakdowns, while `tien_hiep` QA warnings clustered around modern pronouns (`cậu ta`, `cậu ấy`, `bọn tôi`) and inverted Sino-Vietnamese place-name suffixes (`đảo X` vs `X Đảo`, `sông X` vs `X Giang`, `Quan` vs `Quán`).

#### Decision

Implement six coordinated upgrades in `v2.10` while keeping the translator tool allowlist strictly at `[view_file, write_to_file]`:

1. **Uncapped Active-Chapter Glossary & Side-Effect-Free Conflict Checks (`src/dich_truyen_agent/glossary.py`):**
   - Change `write_session_glossary_context()` default to `max_opening_terms: int = 0` (`<= 0` retains `100%` of terms matched in the opening chapter; `MAX_SESSION_GLOSSARY_TERMS = 120` bounds only upcoming lookahead slots).
   - Remove `append_glossary_conflicts()` from `validate_staged_glossary_consistency()`, return all `proposal_conflicts` and `rejected_alias_usages` with 1-based matching `lines`, and accept optional preloaded `glossary` / `conflict_report` / `rejected_aliases`.
2. **Header Auto-Normalization & In-Session JSON Line-Patch Repair (`text_norm.py`, `workspace.py`, `glossary.py`, `agy_stream.py`, `orchestrator/graph.py`, `.harness/source/agents/translator.md`):**
   - Add `normalize_staged_chapter_header(text, chapter_id)` (stripping UTF-8 BOM/leading blanks, normalizing `# Chương <id>` only when `chapter_id` matches, and inserting missing blank line 2) executed at the start of `verify_staged_chapter()` and `promote_chapter_translation()`.
   - Extend `verify_staged_chapter()` diagnostics (`error_kind`, `cjk_char_count`, `bad_lines`, `length_ratio_ok`) and widen `AgyStreamSession` `response` capture to `[:16384]`.
   - In `translate_node`, allow at most `1` in-session `[SURGICAL REPAIR — JSON PATCH ONLY]` turn per attempt when `supports_stream` and defects are localized (`1 <= cjk_char_count <= 5` with `length_ratio_ok`, and/or `glossary_proposal_conflict` / `rejected_alias`), strictly validating returned 1-based line numbers against `target_line_numbers`, reconciling `staged_yaml` via `reconcile_staged_proposals_yaml()` (zero-token Python-only repair when prose is already clean), and keeping the warm session open on promoted repair.
3. **Dynamic `150,000`-Token Long-Chapter Ceiling (`src/dich_truyen_agent/orchestrator/session_budget.py`):**
   - Add `LONG_CHAPTER_CJK_THRESHOLD = 10_000` and `LONG_CHAPTER_TARGET_CONTEXT_TOKENS = 150_000`. Adaptive sessions (`target_budget=None`) raise `effective_target_budget()` to `150,000` whenever `max_cjk_in_session` or `next_raw_cjk_chars` meets `10,000`, while explicit `target_budget` overrides remain fixed.
4. **Stat-Cached YAML & `os.scandir` Protection (`glossary.py`, `workspace.py`, `orchestrator/graph.py`):**
   - Cache `glossary.yaml` and `glossary-conflicts.yaml` by `(resolved_path, st_mtime_ns, st_size)` under a thread lock (`_GLOSSARY_CACHE`, `_CONFLICT_CACHE`, `clear_glossary_caches()`), returning deep copies on mutable paths and read-only views on scan paths.
   - Add `include_glossary_context: bool = True` to `prepare_translation_context()` / `next_translation_work_item()` so `translate_node` passes `False` and avoids redundant YAML parses/writes.
   - Replace full-directory `translations/*.txt` SHA-256 sweeps in `translate_node` with `_snapshot_dir_stats()` (`os.scandir` `(st_mtime_ns, st_size)`), hashing only changed/added files when directory stats differ.
5. **`tien_hiep` Place-Suffix & Pronoun Guardrails (`templates/styles/tien_hiep.yaml`, `.harness/source/agents/translator.md`):**
   - Standardize Sino-Vietnamese place/temple suffixes (`X Sơn`, `X Giang`, `X Đảo`, `Quán` for Taoist temples vs `Quan` for offices/passes) and explicitly ban `cậu ta`, `cậu ấy`, `bọn tôi` across `tien_hiep.yaml` and the synced translator prompt.
6. **Failure Telemetry & `retry_summary` (`orchestrator/models.py`, `orchestrator/tracer.py`, `orchestrator/graph.py`):**
   - Record scrubbed single-line `failure_reason` (`<= 240` chars) and `surgical_repairs` on invocations, and maintain `RunSummary.retry_summary` (`promoted_count`, `first_try_promoted_count`, `surgical_repair_promoted_count`, `repair_requested_count`, `failed_invocations`, `by_status`, `by_reason_bucket` via `classify_failure_bucket()`).

#### Consequences

- **Higher first-pass/warm-repair yield without extra tools:** Localized CJK/glossary/header glitches resolve inside the active warm session in a compact JSON turn while preserving `[view_file, write_to_file]` across all 5 harnesses.
- **Scale stability on 1,000+ chapter novels:** Uncapped opening-chapter glossaries, side-effect-free validation, stat-cached YAML, `os.scandir` protection, and dynamic `150,000`-token ceilings eliminate `O(N^2)` bottlenecks and spurious single-turn session rotations.
- **Actionable diagnostics:** `run_summary.json` exposes exact failure buckets and surgical-repair yield for benchmarking and postmortems.

#### Verification

- Dedicated unit and integration tests cover uncapped Turn-1 glossaries, side-effect-free conflict validation, cache invalidation, `normalize_staged_chapter_header()`, `verify_staged_chapter()` diagnostics, `150,000`-token dynamic ceiling, `16,384`-char `AgyStreamSession` responses, in-session surgical repair & fallback, `os.scandir` tampering detection, `retry_summary` / `failure_reason` telemetry, `tien_hiep.yaml` guardrails, and synced harness adapters.
- Full offline quality gate passes via `uv lock --check --offline`, `ruff format --check`, `ruff check`, `tools/sync_harness_adapters.py --check`, and `uv run python -m pytest -q`.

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
3. **No-Cap Dialogue-Safe Chunking & 4-Step Escalation Ladder:** Route chapters `> 6,500` CJK through balanced semantic chunking (`N = ceil(len/4000)`, never splitting inside open dialogue quotes), `hybrid_max_local_cjk = 0` (no upper cap), deterministic glossary adherence gate, max 1 local surgical repair, lazy warm `AgyStreamSession` (`gemini-helium-medium`) single-chunk retranslation, and full-chapter `agy` retry ladder fallback.
4. **`jieba`-Prefiltered Pre-Window Glossary Mining:** Pre-filter unique `jieba` proper-noun POS (`nr/ns/nz/nt`) and suffix n-grams minus `glossary.yaml` and `glossary-rejected-candidates.yaml`, keeping freq `>= 2` or suffix hits with `<= 3` `±40`-char snippets. Send batches of `<= 150` candidates over `<= 10`-chapter windows to a dedicated warm `gemini-helium-medium` mining session; existing glossary terms are immutable.
5. **Operational Safety & Automated Version Sync:** Treat chapters as atomic (no chunk-level checkpoints); crash/timeout restarts once and `3` consecutive crashes pause (`exit_code=2`, `llama_server_repeated_crash`) without silently falling back to `agy`; during 5h quota floor, keep translating pre-mined local chapters and release VRAM before sleeping. Enforce `pyproject.toml` ↔ `__init__.py` ↔ `ARCHITECTURE.md` ↔ `shared-main-agent.md` ↔ `AGENTS.md`/`CLAUDE.md` sync in `tools/sync_harness_adapters.py --check`.

#### Consequences

- Zero regression to `--engine agy` standalone workflows and cloud-API guardrails.
- Substantial `agy` quota reduction on long novels without compromising chapter atomicity or canonical glossary immutability.
- Version drift between `pyproject.toml`, docs, and generated adapters fails CI/quality gates immediately.

---

### ADR-0013: Book Difficulty Classification, Unified Easy-Hybrid Pipeline (`easy-v1`) & Transactional Batched Final QA

- **Status:** Accepted
- **Date:** 2026-12-29
- **Architecture version:** v2.12
- **Design spec:** [2026-12-28-v2120-book-difficulty-and-easy-hybrid-design.md](docs/superpowers/specs/2026-12-28-v2120-book-difficulty-and-easy-hybrid-design.md)
- **Benchmark report:** [2026-12-28-v2120-easy-hybrid-acceptance.md](docs/benchmarks/2026-12-28-v2120-easy-hybrid-acceptance.md) · [2026-12-30-v2120-long-tang-field-evaluation.md](docs/benchmarks/2026-12-30-v2120-long-tang-field-evaluation.md) · [2026-12-30-qwen4-vs-gemma4-v2120-benchmark.md](docs/benchmarks/2026-12-30-qwen4-vs-gemma4-v2120-benchmark.md)
- **Operational runbook:** [hybrid-and-auto-operations.md](docs/runbooks/hybrid-and-auto-operations.md)

#### Context

Cross-book evaluation revealed that local `Gemma-4-26B-A4B QAT` excels on modern/straightforward webnovels when paired with whole-chapter planning and lightweight cloud post-save QA, whereas literary/classical novels (e.g., *Kiếm Lai*) require pure cloud `agy`. Running a single hybrid policy across all novels either wastes cloud quota on easy books or degrades literary quality on hard books. Furthermore, per-chapter cloud QA adds latency and token overhead, while unguarded post-save edits risk corrupting `translations/` or `state.yaml` hashes on crash.

#### Decision

1. **Calibrated 7-Group CPU Difficulty Classifier & `--engine auto` Router (`difficulty_features.py`, `difficulty.py`, `calibration.py`, `book_router.py`, `quality_agent.py`):**
   - Ship a verified, content-free calibration artifact (`templates/calibration/v2120-gemma4-26b-qat.json`, digest `e108299c46236ff848ced61e8dcc1674bf7f962105fce6fa96be97274feecf0d`) configured via `DICH_TRUYEN_DIFFICULTY_CALIBRATION` and `DICH_TRUYEN_DIFFICULTY_DIGEST` (resolving relative paths against project root, pinned into `RunPolicy` across `--resume`). Missing or unverified calibration blocks `--engine auto` (`exit code 3`, `missing_calibration`).
   - Score approved-scope chapters on CPU (`easy <= 30.0` with `peak < 70.0` -> `hybrid easy-v1`; `hard >= 70.0` -> `agy` without starting `llama-server`; `uncertain` -> isolated 3-excerpt `source_review` and optional disposable post-seed `probe`).
   - Persist routing state, audit ledger, and cross-run locks in SQLite (`routing_store.py`), projecting `reports/difficulty.yaml`, `reports/routing-pointer.json`, and `reports/runs/<run_id>/routing.jsonl`.
2. **Unified Easy-Hybrid Pipeline (`easy-v1`: `easy_terms.py`, `easy_prompt.py`, `semantic_qa.py`, `easy_repair.py`, `easy_monitor.py`, `easy_pipeline.py`):**
   - Plan whole-chapter or minimal-continuation local drafts against real `llama-server` slot capacity, isolate runtime author notices (`is_runtime_author_note`, `prev_is_note`, `"is_note"` in `reports/easy-provenance.json`), and deduplicate leading short-notice headers (`qa_alignment.py`).
   - Audit every 20th official `easy-v1` chapter via `easy_monitor.py`; 2 consecutive milestone failures trigger a 3-passage confirmation that persists sticky `locked_engine: agy` (clearable only by explicit `--resume --engine hybrid` in a new `routing_epoch`).
3. **Concurrent Interleaved Batched `final_qa` & Transactional Revisions (`final_qa.py`, `qa_alignment.py`, `qa_transaction.py`, `graph.py`):**
   - Run post-save bilingual semantic QA in `2 ch / 5,800 CJK` interleaved `[L<n>] <source> || <translation>` batches (`ThreadPoolExecutor(max_workers=4)`), skipping `is_note` chapters and unchanged `qa_audited_sha256` entries.
   - Commit surgical line-patch repairs atomically via `qa_transaction` (`reports/qa-revisions/<rev_id>/` backups + `state.yaml` SHA updates + `reports/qa-repair.yaml`). Unresolved severe defects after 2 bounded rounds block cleanly (`needs_repair`, `exit code 3`), recoverable via `--start-at qa --stop-after qa --qa-repair-manifest <path>`.
4. **Conservative Global Defaults Preserved:**
   - Across 45 live benchmark chapters (`95,092` CJK across 4 novels), `easy-v1` achieved `41W/2T/0L` over `H0`, reduced severe errors by `-91.8%` (`98 -> 8`, below `A = 10`), beat `L0` `39/0/4` (`90.7%`), and cut cloud tokens by `-41.9%` vs `L0` (`14.68%` of `A`). Because `eval` and 2 of 3 `cross` slices missed strict individual gate thresholds (`main_45_pass = false`, sealed 40-chapter `continuous` unopened), `--engine agy` and `--hybrid-quality-profile legacy` remain the global defaults while `--engine auto` and `--hybrid-quality-profile easy` ship opt-in.

#### Consequences

- Easy novels achieve ~85% cloud token reduction with near-`agy` quality and zero regressions over local drafts, while hard literary novels automatically stay on pure `agy` without touching GPU VRAM.
- Post-save QA repairs are crash-recoverable and hash-verified, preserving `state.yaml` and `qa-approved` gate integrity.
- Operators can switch or roll back forward-only (`--resume --engine agy` or `--resume --hybrid-quality-profile legacy`) without mutating promoted chapters.

#### Verification

- Unit and integration tests cover calibration digest/fingerprint/env resolution, 7-group difficulty classification, 3-way `auto` routing and workspace projection, `easy-v1` prompt/note/monitor/confirmation flows, interleaved batched `final_qa`, `qa_transaction` crash recovery, CLI policy pinning, and harness adapter/version/privacy sync.
- Full offline quality gate passes via `uv lock --check --offline`, `pytest -q`, `ruff check`, `ruff format --check`, `tools/sync_harness_adapters.py --check`, and `tools/check_privacy_hygiene.py`.

#### `v2.13` Global Default Promotion (`v2.13.0`, User-Approved Practical Reading Defaults)

- **Global defaults updated:** New runs default to `--engine auto` and `--hybrid-quality-profile easy` (`easy-v2`, `qa_mode: selective`, `qa_repair: auto`), using bundled calibration `templates/calibration/v2130-gemma4-26b-qat.json` (`digest: fdc742935ce32a7a4a7f18dcb6f87c83d8d4d637eb3bc874dad7088caead0bed`) when `.env` leaves calibration variables unset. Existing runs resumed without explicit overrides keep legacy pinning (`agy` / `legacy-v2112`), and explicit `--engine agy` stays pure cloud (`legacy` profile, `qa_mode: null`, `qa_repair: report`).
- **Single-Writer Streaming QA (`streaming_qa.py`):** Overlaps reader-first `final_qa` (`<= 3,600` CJK pairing & tail merge — normal chapters audit 1-on-1 — `checked_last_region` enforced on `>= 1` ch, per-line patch salvage, and rescue-only Pass-2 on bracket deficits or dropped/rejected patches) in RAM on `ThreadPoolExecutor(max_workers=2)` while the main thread remains the sole writer for `qa_transaction`, `easy-provenance.json`, `pre_qa_snapshots/`, and `tracer`.
- **Cloud-light glossary & anti-calque drafting:** Easy-mode pre-window glossary mining runs a single zero-tool read-only JSON turn on `gemini-helium-medium` (with automatic fallback to local sub-batch `40` on offline/quota/parse failure), paired with concise anti-calque craft rules in `easy_prompt.py`.
- **Resilience guards:** Adds `gemma4-assistant` MTP architecture compatibility, local 1-turn `author_note` retry (`:00` clock normalization + echo guard), deterministic `【…】` → `[…]` repair hints, and `has_severe_bracket_collapse` escalation (`missing >= 2` and `(missing >= 3 or missing/src > 15%)`) so merged system-panel chapters escalate cleanly to `agy`.
- **Empirical basis:** Across `v2131` (45 chapters, 4 books, 3 genres), Streaming QA achieved `90.4%–103.1%` throughput parity vs `L0` and `8.20–8.50` blind quality (`0` crashes, `0` duplicate `qa_node` calls, `0` `author_note` escalations). Strict §9 `main_45_pass` remained `false` (`continuous 1100–1139` sealed); promoted as `v2.13.0` global default by user decision for personal-reading ergonomics. See [2026-12-30-v2131-streaming-qa-acceptance.md](docs/benchmarks/2026-12-30-v2131-streaming-qa-acceptance.md).

#### `v2.13.3` Reliability & Benchmark Harness Update

- **Event-verified staging zero-padding recovery (`staging_recovery.py`):** Recovers verified shorter-padded staging writes (e.g., `chuong-026-attempt-02-staged.txt` → `chuong-0026-attempt-02-staged.txt`) via create-only SHA-256 journaling under the held `WorkspaceLock`, before falling back to an extra cloud turn, without bypassing `verify_staged_chapter` or `promote_chapter_translation`. Wired automatically in `BookOrchestrator` when running with native `AgyRunner` and default `hybrid_factory` (`record_causes=False` so normal runs emit zero extra files).
- **Explicit stream telemetry (`agy_stream.py`, `tracer.py`):** Emits `tool_call_count` counted strictly on `step_type == "tool"` (instead of inferring from `step_count - llm_call_count`, which includes `user_input`), plus optional `turn_observer` and `ActivityTracer.record_native_turn` for content-free benchmark accounting.
- **Reusable `v2133` benchmark harness (`tools/hybrid_benchmark/v2133/`):** Ports immutable receipts, read-boundary guards, blind replay/paired statistics, and decision precedence gates (`decision.py`). Eliminated experimental branches (`B1`, `B2` warm QA, `G1` compact glossary, `pair_max_cjk = 4200`) remain excluded; defaults stay unchanged. See [2027-01-01-v2133-reader-first-cost-and-quality.md](docs/benchmarks/2027-01-01-v2133-reader-first-cost-and-quality.md).

