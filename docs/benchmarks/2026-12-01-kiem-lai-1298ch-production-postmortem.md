# Production Postmortem & Benchmark Baseline: *Kiếm Lai* (1,298 Chapters, `v2.9.0`)

- **Date:** 2026-12-01
- **Baseline Architecture:** `v2.9.0` Adaptive Lean Session Engine (`2457911`) + 7 mid-run production hotfixes (`3b45859` .. `0ed33f1`)
- **Workspace / Dataset:** `books/kiem-lai` (*Kiếm Lai* — Phong Hỏa Hí Chư Hầu), `https://www.piaotia.com/html/8/8717/index.html`, `--style tien_hiep` (`tone: archaic`), full `1,298` chapters (`38.65 MB` raw Chinese -> `65.80 MB` translated Vietnamese)
- **Models & Policy:** `translation_model = gemini-4-hydrogen-medium`, `escalation_model = gemini-4-neon-medium`, `global_model = gemini-4-neon-high`, `fallback_model = claude-sonnet-5-5-medium`, `seed_chapters = 3`, `batch_size = null` (Zero-Config Adaptive `120,000` ctx budget), `"useG1Credits": false` (`0` paid AI Credits)
- **Final Verified Outputs:**
  - `books/kiem-lai/exports/kiem-lai.epub` — `22.89 MB` (`23,999,463` bytes), `1,303` ZIP entries / `1,299` XHTML files (`PASSED`, `0` QA errors)
  - `books/kiem-lai/exports/kiem-lai.azw3` — `41.58 MB` (`43,602,952` bytes)

---

## 1. Chronology of Production Runs (`7` Orchestrator Runs)

| Run ID | Started (UTC) -> Finished | Terminal Status | Span / Chapters | Promoted | Failed / Retry | Prefix Cache Hit | Key Events & Fixes Triggered |
| --- | --- | --- | --- | ---: | ---: | ---: | --- |
| `aa76ad37` | `2026-11-28T13:52:53Z` | `blocked` | `Ch.1..786` | `785` | `59` (`7.0%`) | `81.3%` | Baseline `v2.9.0` sailed through 785 chapters; stopped at `Ch.786` by Gemini API `RECITATION` filter. |
| `679ca535` | `2026-11-29T23:03:24Z` | `blocked` | `Ch.786..786` | `0` | `3` | `70.3%` | Confirmed `RECITATION` block across 3 Gemini retries on `Ch.786` -> motivated `1a89366`. |
| `8326a4db` | `2026-11-30T00:26:36Z` | `blocked` | `Ch.786..850` | `64` | `15` | `74.4%` | Fast-fail `RECITATION` routed `Ch.786` & `Ch.821` to `claude-sonnet-5-5-medium`; blocked at `Ch.850` (`promote_failed` Attempt 3 routed to Claude + 160-term cap) -> motivated `8d83b63`. |
| `dea898b7` | `2026-11-30T04:27:46Z` | `blocked` | `Ch.850..985` | `135` | `41` | `73.4%` | `gemini-4-neon-high` rescued `promote_failed` Attempt 3s cleanly; blocked at `Ch.985` due to silent `utf-8` lossy decode on 2 stray GBK bytes -> motivated `c2dfe71`. |
| `676413cf` | `2026-11-30T13:45:35Z` | `running` (stopped) | `Ch.985..1298` | `314` | `43` | `76.7%` | Cleanly re-crawled `Ch.985–986` (`2` `U+FFFD` each) and completed `1,298 / 1,298` translations; stalled ~55m in `run_qa_check()` (`1,298` glossary YAML reloads) -> motivated `0ed33f1`. |
| `87ece9df` | `2026-12-01T07:09:19Z` | `blocked` | `qa -> export` | `0` | `0` | — | Fast QA finished in ~50s (`0ed33f1`); flagged `150` glossary errors (`55` unresolved conflicts + `95` rejected aliases) and `65` minor warnings. |
| `f104ea94` | `2026-12-01T07:12:37Z` -> `07:23:12Z` | `completed` (`exit 0`) | `qa -> export` | `0` | `0` | — | Re-ran QA after unifying `95` alias usages (`89` chapters) & locking `52` canonical terms -> `0` QA errors (`passed: true`), approved gate, built EPUB + AZW3. |

### Chapter Length Regime Shift (`raw` Characters)

| Range | Average Raw Chars | Max Raw Chars | Operational Impact |
| --- | ---: | ---: | --- |
| `Ch.1..785` | `9,245` | `31,696` | Comfortably fits `2–4` chapters inside `TARGET_SESSION_CONTEXT_TOKENS = 120,000`. |
| `Ch.786..1298` | `12,923` (`+39.8%`) | `34,333` | Single chapters frequently hit `75k–116k` context tokens, forcing 1-chapter session rotation (`avg_turns = 1.49`). |

---

## 2. Quantitative Telemetry Breakdown (`1,459` Chapter Invocations)

### 2.1 Outcome, Attempt Ladder & Retry Cost

| Category / `(status, attempt, model)` | Count | Share / Notes |
| --- | ---: | --- |
| **Promoted `(1, gemini-4-hydrogen-medium)`** | `1,153` | `88.83%` of chapters (bulk model Attempt 1) |
| **Promoted `(1, gemini-4-neon-medium)`** | `3` | `0.23%` (`seed_chapters = 3`) -> total **Attempt-1 pass rate: `89.06%` (`1,156 / 1,298`)** |
| **Promoted `(2, gemini-4-neon-medium)`** | `134` | `10.32%` |
| **Promoted `(3, gemini-4-neon-high)`** | `5` | `0.39%` (rescued `promote_failed` Attempt 3s after `8d83b63`) |
| **Promoted `(2, claude-sonnet-5-5-medium)`** | `1` | `0.08%` (`RECITATION` fast-fail rescue) |
| **Promoted `(3, claude-sonnet-5-5-medium)`** | `1` | `0.08%` |
| **Promoted `(3, gemini-4-neon-medium)`** | `1` | `0.08%` |
| **Failed `promote_failed`** | `86` | `79` Attempt 1 (`hydrogen-medium`) + `7` Attempt 2 (`neon-medium`) — **53.4% of all failures** |
| **Failed `verify_failed`** | `74` | `66` Attempt 1 (`hydrogen-medium`) + `4` Attempt 2 (`neon-medium`) + `2` Attempt 3 (`neon-medium`) + `2` Attempt 3 (`claude-sonnet-5-5-medium`) |
| **Failed `failed`** | `1` | `1` Attempt 1 (`hydrogen-medium`) |

### 2.2 Time, Token Consumption & Retry Waste

| Metric | Promoted (`1,298`) | Failed / Retried (`161`) | Total (All Invocations) | Retry Waste % |
| --- | ---: | ---: | ---: | ---: |
| **Cumulative Duration (hours)** | `42.77h` | `7.04h` | `49.81h` | **`14.1%`** |
| **Uncached Input Tokens (`chapter_translation`)** | `75,333,202` | `12,580,946` | `87,914,148` (`87,940,136` all phases) | **`14.3%`** |
| **Output Tokens (`chapter_translation`)** | `21,460,374` | `3,286,222` | `24,746,596` (`24,747,248` all phases) | **`13.3%`** |
| **Cache Read Tokens (All Runs)** | — | — | `326,206,657` | Global cache hit: **`78.77%`** |

### 2.3 Warm Session Efficiency (`810` Conversations)

Overall turns-per-session distribution (`avg = 1.80`, `median = 2.0`, `max = 7`):
- `1 turn`: `389` sessions (`48.0%`)
- `2 turns`: `281` sessions (`34.7%`)
- `3 turns`: `89` sessions (`11.0%`)
- `4 turns`: `25` sessions (`3.1%`)
- `5+ turns`: `26` sessions (`3.2%`: `16 × 5`, `9 × 6`, `1 × 7`)

| Cohort | Promoted | Failed (`Fail Rate`) | Sessions | Avg Turns / Session | Cache Hit | Median Steps | Median LLM Calls | Median / P90 `context_tokens` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `Ch.1..785` (`aa76ad37`) | `785` | `59` (`7.0%`) | `396` | `2.13` | `81.4%` | `10` | `4` | `87,709` / `114,335` |
| `Ch.786..1298` (`8326`, `dea8`, `6764`) | `513` | `99` (`16.2%`) | `411` | `1.49` | `75.5%` | `12` | `4` | `88,699` / `118,350` |

### 2.4 Glossary, QA Findings & Workspace Disk Footprint

- **Glossary Scale (`books/kiem-lai/glossary.yaml`):** `6,486` terms (`54,725` YAML lines, `1.96 MB`):
  - `character`: `2,603`, `location`: `1,603`, `item`: `1,013`, `other`: `512`, `sect`: `510`, `cultivation`: `245`.
  - Per-chapter glossary matches in late chapters (`Ch.900..1298` sampled every 20th chapter): **`85–342` existing glossary terms per chapter** (median ~`175–200`), exceeding `MAX_OPENING_CHAPTER_GLOSSARY_TERMS = 160` and `MAX_SESSION_GLOSSARY_TERMS = 120`.
- **Archived Glossary Conflicts (`55` entries / `52` distinct terms before resolution):**
  - `location`: **`34` (`61.8%`)**, `item`: `7`, `sect`: `6`, `character`: `5`, `other`: `2`, `cultivation`: `1`.
  - Pre-repair QA flagged `150` glossary errors (`55` unresolved conflicts + `95` `rejected_alias` usages across `89` chapters).
- **Final Clean QA Summary (`reports/qa-report.yaml`, `passed: True`):**
  - `error_count`: `0`, `warning_count`: `65` (`4.9%` of chapters):
    - `0` Chinese residue warnings
    - `0` length ratio warnings
    - `7` structural warnings (`5` unbalanced curly double quotes `Ch.761, 782, 821, 898, 1111`; `1` ASCII `"` in `Ch.730`; `1` ending with `'*'` in `Ch.1057`)
    - `58` archaic modern-pronoun warnings (`1..300: 14`, `301..785: 26`, `786..1298: 18`): `cậu ta: 22`, `chúng tôi: 12`, `cô ta: 6`, `anh ta: 4`, `anh ấy: 4`, `cô ấy: 3`, `chị ấy: 3`, `cậu ấy: 3`, `bọn tôi: 1`.
- **Workspace Disk Footprint (`264.01 MB` total):** `exports: 64.47 MB (2)`, `reports: 74.79 MB (1,657)`, `translations: 65.80 MB (1,298)`, `raw: 38.65 MB (1,298)`, `checkpoints: 20.30 MB (27)`.

---

## 3. Mid-Run Fixes Already Shipped (`v2.9.0` -> `0ed33f1`)

1. `3b45859` — Parsed missing-`章` ordinals, scoped out-of-range catalog gaps vs `--limit N`, and skipped unrepairable profile repairs.
2. `37890d4` — Added exact last-call `context_tokens` + `llm_call_count` tracking (`BASE_SESSION_FIXED_TOKENS = 34_000`) replacing `round(step_count / 3)` estimates.
3. `c9d7016` — Compacted session glossary YAML output and capped opening chapter glossary terms at `160`.
4. `1a89366` — Added cross-family `fallback_model` (`claude-sonnet-5-5-medium`), fast-fail `RECITATION` routing, and `3p` quota window guards.
5. `8d83b63` — Omitted `"source"` from compact glossary context YAML, uncapped retry glossary (`max_opening_terms=0`), and routed `promote_failed` Attempt 3 to `global_model` (`gemini-4-neon-high`).
6. `c2dfe71` — Selected lowest-loss encoding in `crawler.py:decode_html()` (`chardet` confidence >= `0.5` gate + GB18030 superset) and blocked garbled `U+FFFD` raw files in `crawl_reports.py`.
7. `0ed33f1` — Preloaded glossary & rejected aliases once per `run_qa_check()` (`glossary.py` + `qa.py`), cutting 1,298-chapter QA runtime from ~55 minutes to ~50 seconds.

---

## 4. Root-Cause Analysis of Remaining Bottlenecks & Prioritized Improvements

### 4.1 Remaining Bottleneck #1 (P0): Glossary Term Capping vs Strict Promotion Rejection (`86` `promote_failed`)
- **Where:** `src/dich_truyen_agent/glossary.py` (`write_session_glossary_context`, `validate_staged_glossary_consistency`) and `src/dich_truyen_agent/orchestrator/graph.py` (`translate_node`).
- **Mechanism:** `MAX_OPENING_CHAPTER_GLOSSARY_TERMS = 160` and `MAX_SESSION_GLOSSARY_TERMS = 120` prioritize `character` entries and silently drop matched `location` / `item` / `sect` terms when a long chapter matches `170–342` glossary entries. The translator then coins a reasonable translation for an omitted term, submits it in `staged_yaml`, and fails promotion — wasting the entire chapter, tearing down the warm session (`_close_session()`), AND writing the rejected proposal into `glossary-conflicts.yaml` (creating downstream `150` QA blockers).
- **Recommended Fix:**
  - Never truncate glossary terms that match the **active chapter's `raw_path`** (only apply session caps to future-chapter lookahead).
  - Never append to `glossary-conflicts.yaml` on rejected/unpromoted attempts (`validate_staged_glossary_consistency()` should validate read-only or deterministically canonicalize hidden omissions).
  - Auto-canonicalize conflicted proposals when a term was **not included** in that session's `glossary_context_path` (replace `proposed -> existing` in `staged_txt` & drop from `staged_yaml`) instead of throwing away a 30k-char chapter.

### 4.2 Remaining Bottleneck #2 (P0): Whole-Chapter Discard & Session Tear-Down on Minor `verify_failed` (`74` `verify_failed`)
- **Where:** `src/dich_truyen_agent/workspace.py` (`verify_staged_chapter`) and `src/dich_truyen_agent/orchestrator/graph.py` (`translate_node`).
- **Mechanism:** Missing `# ` header prefix, missing blank line 2, or even `1–3` stray Hanzi chars immediately closes the warm session and forces a full re-translation on `gemini-4-neon-medium` instead of deterministic normalization or an in-session surgical fix turn.
- **Recommended Fix:**
  - Deterministically normalize missing `# Chương <id>:` prefix / blank line 2 when safe.
  - Add an in-session **surgical repair turn** for minor residue (`<= 3` isolated CJK occurrences when length ratio is healthy), keeping the warm session intact rather than calling `_close_session()` + escalating immediately.

### 4.3 Remaining Bottleneck #3 (P1): `O(N²)` Hashing, Repeated Large-YAML Loads & Single-Turn Caps on Long Chapters
- **Where:** `src/dich_truyen_agent/orchestrator/graph.py` (`protected_hashes` at lines `1293–1295` & `1428–1431`), `src/dich_truyen_agent/workspace.py` (`next_translation_work_item` line `356`, `promote_chapter_translation`), and `src/dich_truyen_agent/orchestrator/session_budget.py` (`TARGET_SESSION_CONTEXT_TOKENS`).
- **Mechanism:**
  - Computing SHA-256 over all existing `translations/*.txt` twice per attempt performs ~`1.9M` file reads (~`100 GB` disk I/O across 1,298 chapters).
  - Parsing the `54k`-line `glossary.yaml` redundantly in `next_translation_work_item()` (only to unlink the file immediately in `translate_node`) plus `2–3` extra reloads inside `validate_staged_glossary_consistency()` / `prepare_glossary_merge()` burns ~`8–10s` Python CPU per chapter (~`3 hours` cumulative).
  - A rigid `120,000` token session target collapses late-book sessions to `avg_turns = 1.49` when raw chapters exceed `12,000` chars.
- **Recommended Fix:**
  - Replace full `translations/*.txt` SHA-256 sweeps with `(st_mtime_ns, st_size)` stat caching (re-hash only on stat change).
  - Add an in-process `(mtime_ns, size)` glossary cache + `skip_glossary_context=True` flag on `next_translation_work_item()` for `translate_node`.
  - Allow adaptive `TARGET_SESSION_CONTEXT_TOKENS` headroom up to `150,000` when trailing chapters average `>= 10,000` raw CJK chars (while respecting Gemini model context & quota health).

### 4.4 Remaining Bottleneck #4 (P2): Observability & `tien_hiep` Style Guardrails
- **Where:** `src/dich_truyen_agent/orchestrator/graph.py` (`_record_harness_invocation`), `templates/styles/tien_hiep.yaml`, and `.harness/source/agents/translator.md`.
- **Mechanism:** `run_summary.json` records `status` (`verify_failed` / `promote_failed`) without a short `failure_reason`, forcing log forensics during postmortems. Meanwhile `cậu ta` (`22/58`) and `chúng tôi` (`12/58`) dominate remaining archaic pronoun warnings, and `34/55` conflicts stemmed from inconsistent Sino-Vietnamese vs native Vietnamese place-name conventions (`X Đảo` vs `đảo X`, `Quán` vs `Quan`).
- **Recommended Fix:** Persist bounded `failure_reason` (`<= 200` chars) on failed invocations in `run_summary.json`; tighten `tien_hiep.yaml` + `translator.md` place-suffix conventions (`X Sơn`, `X Giang`, `X Đảo`, `X Độ`, đạo quán -> `Quán`) and add an explicit anti-`cậu ta`/`chúng tôi` reminder or deterministic check.

---

## 5. Comparison Baseline Scorecard (For Next Optimization Milestone)

| Benchmark Metric | *Kiếm Lai* `v2.9.0` Baseline (`1,298` ch) | Target for Next Milestone (`v2.10+`) |
| --- | --- | --- |
| **Attempt-1 Pass Rate (`promoted` on Attempt 1)** | `89.06%` (`1,156 / 1,298`) | **`>= 96.0%`** |
| **`promote_failed` Rate (of chapters)** | `6.63%` (`86` failures) | **`< 0.5%`** |
| **`verify_failed` Rate (of chapters)** | `5.70%` (`74` failures) | **`<= 2.0%`** |
| **Retry Wall-Time Waste Share** | `14.1%` (`7.04h / 49.81h`) | **`<= 4.0%`** |
| **Retry Token Waste Share (Uncached Input / Output)** | `14.3%` in / `13.3%` out | **`<= 4.5%`** |
| **Late-Book Avg Turns / Warm Session (`> 10k` chars/ch)** | `1.49` (`avg = 1.80` overall) | **`>= 2.2` late-book** (`>= 2.6` overall) |
| **Post-Translation QA Glossary Errors** | `150` (`55` conflicts + `95` aliases) | **`0`** |
| **Per-Chapter Python / Disk Overhead (`@1,000+` ch)** | `~8–10s` YAML + `O(N²)` SHA-256 | **`< 0.2s` (`O(1)` stat check + cached YAML)** |
| **Archaic Modern-Pronoun QA Warnings** | `58 / 1,298` (`4.47%`) | **`< 1.0%`** |
