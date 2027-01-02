# v2.13.3 Reader-First Cost and Quality Experiment Report

- **Execution dates:** 2027-01-01 to 2027-01-02
- **Design spec:** `docs/superpowers/specs/2027-01-01-v2133-reader-first-cost-and-quality-design.md`
- **Plan:** `docs/superpowers/plans/2027-01-01-v2133-reader-first-cost-and-quality.md`
- **Baseline A SHA (untouched):** `f415b4dbb5fc98c006fb15e415baf830187eb603`
- **Implementation base SHA (`main`, untouched):** `e87dcbb0a3759add0dbd00c3d9024defc994fa79`
- **Candidate B SHA (`experiment/v2133-reader-first`):** `de3935f460aae7735455f3c48e530b7189cabc6a`
- **Offline receipts:**
  - `c40b307f50a355009fd16db8b5c9a1cbf16aab49`: SHA-256 `4aba34500e299bb35aeb5145e7dd7da81a4e0d060ca99d0d4d21518ad95f5d12` (`1874 passed, 1 skipped`)
  - `b78d67342c6f591fa62674dafaa927bfcb7c75ef`: SHA-256 `0463e3e7d7556a61e51b1b413c012978a9fad6e8999d2ae1471296d4df755f68` (`1892 passed, 1 skipped`)
- **Freeze digest:** `NONE` (stopped early at S1 dev screening by owner decision; S2/S3/E2E gates unopened)
- **Production default status:** **Unchanged** (`f415b4d`). No merge and no push performed.

---

## 1. Decision Summary (Precedence Order)

Verdicts are evaluated strictly in the order `REGRESSION` > `INCONCLUSIVE` > `QUALITY_ONLY` > `READY_FOR_REVIEW`:

1. **`REGRESSION`:** Not triggered for the retained subset (`B0` strict reader + `2a54231`/`de3935f` fixes + Case 26 staging padding recovery). Note: `B0` 2-chapter pairing (`pair_max_cjk = 4200`) **did** trigger a severe defect (`major_mistranslation` on chapter 41, `s11`) and was immediately eliminated at S1 screening.
2. **`INCONCLUSIVE` (Formal `decision.py` gate verdict):** **ACTIVE.** S1 dev screening eliminated every deep cost-reduction lever (`B1`, `B2`, `G1`, `pair_max_cjk = 4200`), so the owner elected an early stop before opening S2 Freeze, S3 Independent (`>= 30` chapters across `>= 2` books), or S3 End-to-End (`3 x 60` paired replicates). Because required full-run evidence was intentionally not collected, `evaluate_evidence(...)` returns `INCONCLUSIVE`.
3. **`QUALITY_ONLY` (Practical engineering outcome / ceiling):** Eliminating only the stochastic Case 26 fallback (`187,202` tokens out of clean baseline `~1,866,079`) caps theoretical saving at `~10.0%` (`~1.68M` tokens), which fails both `<= 1,450,000` and `>= 15%` median reduction; `decide(False, True, True, [(1_866_079, 1_678_877, 3200)] * 3) == "QUALITY_ONLY"`.
4. **`READY_FOR_REVIEW`:** **Not reached.**

---

## 2. Gate Status

| Gate | Status | Notes |
| --- | --- | --- |
| **S0 Offline** (Tasks 1–15, golden A parity, lock, ruff, adapter sync, privacy, full pytest) | **PASS** | Two sealed offline receipts; optional Tasks 10 (`B2`) and 11 (`G1`/`G2` shadow) verified offline before live screening. |
| **S1 Dev Screening** (cloud-only, 0 GPU, `screening_only=true`) | **COMPLETED (early stop)** | `a_drift_ok = true`; `B0` & Case 26 kept; `B1`, `B2`, `G1`, `pair_max_cjk = 4200` eliminated. |
| **S2 Freeze** | **UNOPENED** | Stopped before freeze to avoid spending GPU/cloud budget without a viable dual-gate candidate. |
| **S3 Independent** (`>= 30` ch across `>= 2` books) | **UNOPENED** | Not started. |
| **S3 E2E** (`3 x 60` paired Long Tang replicates) | **UNOPENED** | Not started. |
| **Sealed Holdout** (`gou-zai-chu-sheng-mo-men-dang-ren-cai`, `1100–1139`) | **SEALED / UNOPENED** | Never read or accessed. |
| **S4 Fault-Injection & Rollback Drill** | **PASS** | Offline drill verified glossary crash recovery, cross-arm resume block, source SHA-256 invariance, and formal verdict precedence. |

---

## 3. Empirical S1 Screening Matrix (All Cloud-Only, 0 GPU, 0 `usage_unknown`)

All blind comparisons used balanced positional assignment with `gemini-4-neon-medium` + `gemini-4-neon-high` reviewers (`gemini-4-neon-high` judge only when triggered), with zero raw chapter prose inspected in the coordinator context. Source workspace: `books/long-tang-v2132-60` (read-only; SHA-256 verified before and after every stage).

### 3.1 Baseline Noise & Drift Check (6 regular pilot chapters: `10, 15, 20, 29, 41, 50`)

| Comparison | QA Tokens A | QA Tokens B | Cold Prefix Misses | Blind Mean A | Blind Mean B | Mean Delta (B − A) | W/T/L | Errors (A/B) | Brackets OK | Adj |
| --- | ---: | ---: | --- | ---: | ---: | ---: | --- | --- | --- | ---: |
| `Archived A` vs `A1` | — | 221,115 | A1: 4/6 | 8.6629 | 8.7121 | `+0.0492` | 3/1/2 | 0/0 | 6/6, 6/6 | 0 |
| `A1` vs `A2` | 221,115 | 126,617 | A1: 4/6, A2: 1/6 | 8.7438 | 8.7567 | `+0.0129` | 3/0/3 | 0/0 | 6/6, 6/6 | 0 |

- Pure prefix cache-lottery variance between identical `A1` and `A2` runs reached **`-42.7%`** (`94,498` tokens) on just 6 chapters.
- `a_drift_ok = true`.

### 3.2 Candidate Components Tested

| Component | Commits | Cost Evidence (vs B0 `96,561` on 6 regular ch) | Blind Quality Evidence | Decision |
| --- | --- | --- | --- | --- |
| **`B0` isolated + whole-message JSON fence fix** | `2a54231` | `96,561` tokens (`48,010 in`, `48,551 out`, `43,144 thinking`, `182,889 cache_read`, 0/6 cold miss, 6/6 `inv=1`) | `A1` vs `B0`: `8.6363` vs `8.6396` (**`+0.0033`**, 3W/1T/2L, 0 errors, 6/6 `brackets_ok`, 0 adj, 0 new defects) | **KEPT** |
| **`B1` native tool-schema reduction** | `305d426` | `agy --help` exposes no tool-schema reduction flag | N/A (fallback `B0`) | **ELIMINATED (`unsupported`)** |
| **Staging padding recovery (`Case 26` clone)** | `7ae1318`, `97158d1` | Avoids `187,202`-token Claude fallback (`0` extra tokens); clone `verify_staged_chapter=ok`, `validate_staged_glossary_consistency=ok`, `promote_chapter_translation=ok` (`93` lines, `0` CJK, `3` valid proposals `sect`/`location`/`cultivation`, `0` modern pronoun violations) | `Claude fallback` vs `Gemini Attempt 2 staged`: `9.0225` vs `9.1825` (**`+0.1600`**, 0 errors, 1/1 `brackets_ok`, 0 adj, 0 new defects) | **KEPT** (requires live `StageAttempt` event evidence in production per §5.1) |
| **`B2` warm QA sessions (`cap=3`, 2 workers)** | `6bb0558`, `de3935f` | `115,050` tokens (**`+19.15%`** vs `B0`): `turn_1` (2 turns) = `30,671` (`7.96k in/ch`, `6.62k thinking/ch`); `turns_2_3` (4 turns) = `84,379` (**`13.71k in/ch`**, `6.55k thinking/ch`). `close_reasons={"cap_reached":2}`, `disqualified=false`, 0 cold miss | `A1` vs `B2`: `8.7621` vs `8.6317` (**`-0.1304`**, 1W/1T/4L, 0 errors, 6/6 `brackets_ok`, 0 adj, 0 new defects); `turn_1` delta `-0.2675`, `turns_2_3` delta `-0.0619` | **ELIMINATED** |
| **`G1` compact glossary (`gemini-helium-medium`)** | `b78d673` | 0 cache reads on all 4 turns (`hook_res="committed"` on both). `w1_4_13` (150 terms): prompt `-21.23%`, `60,514 -> 60,416` (**`-0.16%`**, thinking `3,510 -> 5,489`). `w2_54_60` (34 terms): prompt `-21.08%`, `40,078 -> 39,676` (**`-1.00%`**, thinking `1,801 -> 2,098`). `G2` shadow: `100%` cloud | `100%` exact translation match on overlapping terms; Jaccard `0.725` (`w1`) and `0.8333` (`w2`) | **ELIMINATED** (net noise) |
| **`B0` 2-ch pairing (`pair_max_cjk = 4200`)** | `de3935f` (no code edit) | 3 regular pairs (`10+15`, `20+29`, `41+50`): `67,255` tokens (**`-30.35%`** vs `B0` singleton, 4/4 `inv=1`, 0 rescues, 0 cold miss); outlier pair `44+48` (`4,108` CJK): `24,907` tokens | `A1` vs `B0-pair` (6 regular ch): `8.8867` vs `8.5154` (**`-0.3713`**, 0W/1T/5L, 6/6 `brackets_ok`, **`errors_b = 1`**, **`adjudicated = 1`**: new `major_mistranslation` on ch. 41 at `s11`, `9.125 -> 8.390`). `Archived A` vs `B0-pair` (`44, 48`): `8.7963` vs `8.6463` (**`-0.1500`**, 0W/1T/1L, 0 errors) | **ELIMINATED** (quality regression) |

---

## 4. Sources of Variance and Bugs Caught by Screening

1. **Prefix cache-hit lottery (`~30.1k` prefix tokens):** Both `gemini-4-neon-medium` and `gemini-helium-medium` exhibited uncached prefix misses (`cache_read_tokens = 0`) independent of prompt correctness, producing up to `~43%` single-run swing (`A1` vs `A2`) and `4/4` cold misses on glossary mining.
2. **Whole-message JSON code fence rejection (fixed in `2a54231`):** `gemini-4-neon-medium` wrapped 12/12 valid JSON QA responses in a single ```` ```json ... ``` ```` fence, causing 100% retry failure (`342,615` wasted pre-fix tokens) until `reader_checks.parse()` allowed exactly one whole-message fence with zero surrounding prose.
3. **`user_input` step miscounted as tool call (fixed in `de3935f`):** Native `agy` emits `step_type="user_input"` plus `"agent_response"` (`step_count=2, llm_call_count=1, tool_calls=0`). `transport.py`'s fallback `step_count - llm_call_count` falsely closed 6/6 `B2` sessions after Turn 1 (`96,329` pre-fix tokens). `agy_stream.py` now emits explicit `tool_call_count`, and `transport.py` fails closed when both counters are missing.
4. **Per-chapter vs whole-window glossary key (fixed in `de3935f`):** `streaming_qa.py` now hashes `glossary.yaml` and `glossary-rejected-candidates.yaml` bytes rather than per-chapter excerpts for warm-session keying.

---

## 5. Audited Cloud Token Cost & Quota Governance

| Run | Production / Experiment Tokens | Blind Grading Tokens (`category=grading`) | Total | GPU Calls | `usage_unknown` | Quota Waits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| S1 Pilot 6 (`A1`, `A2`, pre-fix `B0`, fixed `B0`) | 786,908 | 864,458 (36 turns) | 1,651,366 | 0 | 0 | 0 |
| S1 Step 2 (pre-fix `B2`, warm `B2`, `G0`/`G1`) | 412,063 | 281,013 (14 turns) | 693,076 | 0 | 0 | 0 |
| S1 `pair4200` (4 pairs = 8 ch) | 92,162 | 354,970 (17 turns, incl. 1 judge) | 447,132 | 0 | 0 | 0 |
| **Grand Total** | **1,291,133** | **1,500,441 (67 turns)** | **2,791,574** | **0** | **0** | **0** |

*Note: All pre-fix bug-catching runs (`b0-results-pre-fence-fix.json`: `342,615`; `b2-results-pre-tool-fix.json`: `96,329`) are included in the production total above for complete accounting. Remaining quota after final run: Gemini 5h `95.2%` / weekly `89.8%`, Claude 5h `100%` / weekly `97.9%`.*

---

## 6. S4 Offline Fault-Injection & Rollback Drill

Executed offline (`0` cloud, `0` GPU) and recorded under `.tmp-bench/v2133/s4-drill/rollback-drill.json`:

- **Glossary crash after write (`GlossaryWindowJournal`):** Simulated crash at `glossary_written` raised expected `RuntimeError`; subsequent `resume(...)` returned `"recovered"` with final stage `"mined_recorded"` and exactly 1 accepted term (zero duplication, zero cloud retry). Second `resume(...)` returned `"already_done"`.
- **Mid-QA stop & recovery (`StreamingEasyQACoordinator` / `ReaderQAJournal`):** Verified by `tests/test_v2133_writer.py` and `tests/test_v2133_rotation.py` in the full offline pytest suite (quota stop closes workers on owning thread, blocks stale-epoch commits, recovers post-commit pre-stamp state).
- **Cross-arm resume protection (`bind_registered`):** Resuming a registered `B` workspace without matching `B` manifest raised `ValueError` (blocks resuming `B` under `A` configuration).
- **Source & baseline integrity:** All source file SHA-256 hashes from `step2-manifest.json` (67 files) and `pair4200-manifest.json` (28 files) verified unchanged in `books/long-tang-v2132-60`. Baseline `A` (`f415b4d`) and `main` (`e87dcbb`) remain clean and untouched.
- **Formal decision check:** `evaluate_evidence(...)` returned `"INCONCLUSIVE"` (unopened S2/S3/E2E gates); Case 26-only saving ceiling checked as `"QUALITY_ONLY"`.

---

## 7. Recommendation for Owner Review

- **Keep `f415b4d` as the default Reader-First implementation.** Do not enable `B2`, `G1`, or `pair_max_cjk = 4200`.
- **Optional follow-up (separate PR/review):** Only the proven reliability fixes are worth considering for selective promotion:
  1. Whole-message JSON code fence tolerance in strict reader parsing (`2a54231`).
  2. Explicit `tool_call_count` emission in `agy_stream.py` and window-level glossary digest in `streaming_qa.py` (`de3935f`).
  3. Guarded, event-verified staging padding recovery (`7ae1318`, `97158d1`), keeping default `shadow` mode until live `StageAttempt` event capture proves recovery in production.
- **If pursuing `<= 1.45M` tokens in a future experiment:** Test a lighter Pass-1 QA model (e.g., `gemini-helium-medium` for Pass-1 with `gemini-4-neon-medium` rescue) as a fresh hypothesis under a new benchmark cycle — do **not** trade away per-chapter QA isolation.
