# Live 10-Chapter Validation Report: *Kiếm Lai* `Ch.1075..1084` (`v2.10.0`)

- **Date:** 2026-12-01
- **Release Under Test:** `v2.10.0` Surgical Repair, Glossary Auto-Canonicalization & Adaptive Headroom
- **Baseline Reference:** [2026-12-01-kiem-lai-1298ch-production-postmortem.md](2026-12-01-kiem-lai-1298ch-production-postmortem.md) (`v2.9.0` full `1,298`ch production run + exact `Ch.1075..1084` cohort from run `676413cf-fb65-486c-8660-17fd09fa3082`)
- **Workspace / Benchmark Slice:** Ephemeral range-sliced clone from `books/kiem-lai` via `tools/clone_book_benchmark.py` (`--start-chapter 1075 --end-chapter 1084`), seeded with `checkpoints/glossary-snapshots/chapter-1050.yaml` (`5,261` terms; `Ch.1..1074` pre-completed, `Ch.1075..1084` pending)
- **Models & Policy:** `translation_model = gemini-4-hydrogen-medium`, `escalation_model = gemini-4-neon-medium`, `global_model = gemini-4-neon-high`, `fallback_model = claude-sonnet-5-5-medium`, `seed_chapters = 3`, `batch_size = null` (Zero-Config Adaptive), `"useG1Credits": false`
- **Orchestrator Run ID:** `17933b5a-ae57-45de-8331-200caff57b1b` (`2026-12-01T10:36:21Z` -> `2026-12-01T11:07:10Z`, `status: completed` after `qa_approval` via `--resume --decision approve`, `checkpoints/qa-approved.yaml` verified)

---

## 1. Executive Scorecard: `v2.10.0` vs `v2.9.0`

| Benchmark Metric | `v2.9.0` Full `1,298`ch Baseline | `v2.9.0` Exact `Ch.1075..1084` (`676413cf`) | `v2.9.0` Postmortem Target | **`v2.10.0` Live `Ch.1075..1084` (`17933b5a`)** | Target Verdict |
| --- | ---: | ---: | ---: | ---: | --- |
| **Attempt-1 Pass Rate (`promoted` on Attempt 1)** | `89.06%` (`1,156/1,298`) | `40.00%` (`4/10`) | `>= 96.0%` | **`100.00%` (`10/10`)** | **EXCEEDED** |
| **`promote_failed` Rate (of chapters)** | `6.63%` (`86` failures) | `50.00%` (`5/10`) | `< 0.5%` | **`0.00%` (`0/10`)** | **EXCEEDED** |
| **Discarded `verify_failed` Rate (of chapters)** | `5.70%` (`74` failures) | `10.00%` (`1/10`) | `<= 2.0%` | **`0.00%` (`0/10`)** (`1` surgical repair) | **EXCEEDED** |
| **Escalations to `gemini-4-neon-medium`** | `135` (`10.40%`) | `6` (`60.00%`) | — | **`0` (`0.00%`)** | **-100%** |
| **Retry / Repair Wall-Time Waste Share** | `14.1%` | `30.31%` (`876.38s / 2,891.75s`) | `<= 4.0%` | **`0.41%` (`6.33s / 1,559.41s`)** | **EXCEEDED** |
| **Retry / Repair Uncached Input Waste Share** | `14.3%` | `35.89%` (`528,980 / 1,473,885`) | `<= 4.5%` | **`0.36%` (`2,624 / 726,759`)** | **EXCEEDED** |
| **Retry / Repair Output Waste Share** | `13.3%` | `39.00%` (`156,145 / 400,422`) | `<= 4.5%` | **`0.15%` (`383 / 249,383`)** | **EXCEEDED** |
| **Prefix Cache Hit Ratio** | `78.77%` (`75.5%` late-book) | `67.85%` | — | **`84.09%`** | **+16.24 pp** (vs cohort) |
| **Late-Book Avg Turns / Warm Session** | `1.49` (`Ch.786..1298`) | `1.00` (`16` sessions) | `>= 2.2` | **`2.20`** (`5` sessions; `2.00` ch/session) | **MET** |
| **Post-Translation QA Glossary Errors** | `150` (`55` conflicts + `95` aliases) | — | `0` | **`0`** (`glossary-conflicts.yaml` absent) | **MET** |
| **Archaic Modern-Pronoun QA Warnings (`Ch.1075..1084`)** | `4.47%` (`58/1,298`) | — | `< 1.0%` | **`0.00%` (`0/10`)** | **EXCEEDED** |

---

## 2. Aggregate Telemetry Breakdown (`Ch.1075..1084`)

### 2.1 Token & Wall-Time Savings vs `v2.9.0` Same-Slice Cohort

On the exact same 10 heavy late-book chapters (`155,325` raw CJK characters, averaging `15,532.5` chars/chapter):

| Aggregate Metric | `v2.9.0` (`676413cf`, `Ch.1075..1084`) | `v2.10.0` (`17933b5a`, `Ch.1075..1084`) | Delta (`v2.10.0` vs `v2.9.0`) |
| --- | ---: | ---: | ---: |
| **Total Invocations** | `16` | `11` (`10` primary + `1` surgical repair) | **`-31.3%`** |
| **Distinct Warm Sessions (`conversation_id`)** | `16` | `5` (`4 × 2` turns, `1 × 3` turns) | **`-68.8%`** |
| **Summed Invocation Duration** | `2,891.75s` (`48.20` min) | `1,559.41s` (`25.99` min) | **`-46.1%`** |
| **Uncached Input Tokens** | `1,473,885` | `726,759` | **`-50.7%`** |
| **Output Tokens** | `400,422` | `249,383` | **`-37.7%`** |
| **Thinking Tokens** | `69,616` | `29,559` | **`-57.5%`** |
| **Cache Read Tokens** | `3,110,574` | `3,841,897` | **`+23.5%`** |
| **Global Cache Hit Ratio** | `67.85%` | `84.09%` | **`+16.24 pp`** |

### 2.2 Per-Chapter Session & Character Metrics (`tools/benchmark_metrics.py`)

| Chapter | Raw Chars | `v2.10.0` Status & Session | `context_tokens` / `llm_calls` | Duration (s) | `v2.10.0` Trans Chars (Ratio) | `v2.9.0` Trans Chars (Ratio) | Residue |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| `Ch.1075` | `16,343` | `promoted` (`S1`, Turn 1) | `86,435` / `5` | `138.80` | `61,879` (`3.79`) | `60,331` (`3.69`) | `0` |
| `Ch.1076` | `12,693` | `promoted` (`S1`, Turn 2) | `124,381` / `4` | `115.64` | `48,845` (`3.85`) | `48,551` (`3.83`) | `0` |
| `Ch.1077` | `18,090` | `promoted` (`S2`, Turn 1) | `89,408` / `5` | `153.58` | `69,948` (`3.87`) | `71,159` (`3.93`) | `0` |
| `Ch.1078` | `18,896` | `repair_requested` -> `promoted` (`S2`, Turns 2–3) | `143,719` (`5`) -> `144,585` (`1`) | `170.32` + `6.33` | `74,042` (`3.92`) | `73,709` (`3.90`) | `0` |
| `Ch.1079` | `14,436` | `promoted` (`S3`, Turn 1) | `83,768` / `5` | `128.82` | `56,499` (`3.91`) | `55,846` (`3.87`) | `0` |
| `Ch.1080` | `17,808` | `promoted` (`S3`, Turn 2) | `135,963` / `5` | `152.59` | `68,819` (`3.86`) | `67,744` (`3.80`) | `0` |
| `Ch.1081` | `11,908` | `promoted` (`S4`, Turn 1) | `97,059` / `5` | `177.12` | `45,216` (`3.80`) | `44,597` (`3.75`) | `0` |
| `Ch.1082` | `15,310` | `promoted` (`S4`, Turn 2) | `162,785` / `5` | `214.82` | `58,499` (`3.82`) | `57,634` (`3.76`) | `0` |
| `Ch.1083` | `17,483` | `promoted` (`S5`, Turn 1) | `92,800` / `4` | `162.08` | `67,437` (`3.86`) | `64,906` (`3.71`) | `0` |
| `Ch.1084` | `12,358` | `promoted` (`S5`, Turn 2) | `129,067` / `5` | `139.32` | `47,612` (`3.85`) | `46,374` (`3.75`) | `0` |
| **Total / Avg** | **`155,325`** | **`10/10` Attempt-1 (`5` sessions)** | `avg ctx Turn 2: 139,183` | **`1,559.41`** | **`598,796` (`3.86`)** | **`590,851` (`3.80`)** | **`0`** |

---

## 3. Surgical Mechanism Verification

1. **Zero `promote_failed` via Active-Chapter Glossary Completeness & Auto-Canonicalization:**
   - In `v2.9.0`, `5` of these exact `10` chapters (`Ch.1075, 1078, 1081, 1082, 1083`) failed Attempt 1 with `promote_failed`.
   - In `v2.10.0`, seeding from `chapter-1050.yaml` (`5,261` terms) and growing cleanly to `5,336` terms (`+75` net terms) produced **`0` `promote_failed`** events and left `glossary-conflicts.yaml` completely absent.
2. **In-Session Surgical Repair (`Ch.1078`):**
   - `Ch.1078` hit a single-character CJK residue failure (`cjk_residue` bucket: `1` stray ideograph detected at line 235) on Turn 2 of Session `S2`.
   - Instead of tearing down the warm session and discarding a `74,042`-char translation for full `gemini-4-neon-medium` re-translation (`274.23s` in `v2.9.0`), `v2.10.0` issued an in-session surgical repair turn (`S2` Turn 3) that fixed the residue in **`6.328s`**, **`1` LLM call**, **`2,624` uncached input tokens**, and **`383` output tokens** (`141,578` cached tokens), promoting `Ch.1078` cleanly on Attempt 1.
3. **Adaptive Late-Book Context Headroom (`120k -> 150k`):**
   - Because `Ch.1075..1084` average `15,532.5` raw CJK chars/chapter (`>= 10,000` threshold), `session_budget.py` automatically unlocked late-book headroom (`Turn 2` context tokens ranged from `124,381` to `162,785`), keeping **every consecutive pair of chapters** in a 2-chapter warm session (`2.20` avg turns/session vs `1.00` on this exact cohort in `v2.9.0`).
4. **Full QA Gate Compliance:**
   - `reports/qa-report.yaml` across all `1,084` chapters completed with `passed: True`, `error_count: 0`, `warning_count: 56` (`50` `style` + `6` `structural`, all originating in pre-`v2.10` `Ch.1..1074`).
   - Across `Ch.1075..1084`, QA recorded **`0` errors and `0` warnings** (`0` residue, `0` structural, `0` archaic modern-pronoun findings), and `orchestrate --resume --decision approve` cleanly sealed `checkpoints/qa-approved.yaml`.
