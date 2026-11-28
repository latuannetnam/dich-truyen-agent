# Benchmark Gate: `gemini-4-hydrogen-low` vs `gemini-4-hydrogen-medium` (3 Chapters, `agy 1.5.18`)

- **Date:** 2026-11-28
- **Architecture Version:** `v2.8.0` (`feat/v2.8-agy-ultra`)
- **Runner / Harness:** `agy 1.5.18` with ephemeral `--settings` (`"useG1Credits": false`, `"allowNonWorkspaceAccess": false`, phase-scoped rules), warm `AgyStreamSession` micro-batch (`--batch-size 5`), `--seed-chapters 0 -y --formats epub,azw3`
- **Source Dataset (Read-Only):** First 3 chapters of *Tiên Phủ Trường Sinh* (`books/tien-phu-truong-sinh`), cloned via `tools/clone_book_benchmark.py` into isolated worktree clones `bench-v28-h-low` and `bench-v28-h-med`.

---

## Executive Decision

**Default `translation_model` promoted to `gemini-4-hydrogen-medium`.**

Although `gemini-4-hydrogen-low` ran chapters 1 and 2 slightly faster (~`27s` vs `~42s`), **chapter 3 attempt 1 on `hydrogen-low` failed Shift-Left `verify_staged_chapter()` (`status: verify_failed`)**, triggering automatic retry escalation to `gemini-4-neon-medium` (`80.0s`, `48,691` tokens). Because of that escalation, `hydrogen-low` consumed **more total tokens (`113,593` vs `86,195`)**, **lower prefix cache hit ratio (`78.69%` vs `83.27%`)**, and **more wall-clock time (`183.6s` vs `138.5s`)** than `gemini-4-hydrogen-medium` running cleanly through all 3 chapters on a single warm session with `0` retries.

Qualitatively, `gemini-4-hydrogen-medium` also produced stronger Xianxia prose register, steadier internal-monologue pronoun consistency, and broader glossary coverage (`22` vs `20` terms).

---

## Telemetry & Quota Comparison (`run_summary.json` & `/usage`)

| Metric | `bench-v28-h-med` (`gemini-4-hydrogen-medium`) | `bench-v28-h-low` (`gemini-4-hydrogen-low` + Ch.3 escalation) |
| --- | --- | --- |
| Run ID | `0f336436-e8f3-4a4b-9aaf-b3051263ee80` | `189cec1a-7486-4fce-83d2-4d33e7f31af6` |
| Status / Exit Code | `completed` (`0`), `-y` auto-approved | `completed` (`0`), `-y` auto-approved |
| Attempts (`Ch.1 / Ch.2 / Ch.3`) | `1 / 1 / 1` (0 retries) | `1 / 1 / 2` (Ch.3 escalated to `gemini-4-neon-medium`) |
| Step Counts (`step_count`) | `9, 9, 10` | `9, 9, 10 (fail), 10 (escalated)` |
| Total Run Wall Time | `138.5s` (`2m 18s`) | `183.6s` (`3m 04s`) |
| Input Tokens (`uncached`) | `65,435` | `94,420` |
| Output Tokens | `20,760` | `19,173` |
| Thinking Tokens | `10,544` (`~3,515`/ch) | `6,143` (`318 / 126 / 136 / 5,563`) |
| Cache Read Tokens | `325,704` | `348,582` |
| Total Tokens (`input + output`) | **`86,195`** | **`113,593`** |
| Cache Hit Ratio | **`83.27%`** (single warm session `f6ce5418...`) | `78.69%` (warm `8543ec26...` + fresh `c55d1696...`) |
| QA Findings (`errors / warnings`) | `0 / 0` (`passed: true`) | `0 / 0` (`passed: true`) |
| Exports Generated | `.epub` (`17,005 B`), `.azw3` (`37,482 B`) | `.epub` (`16,577 B`), `.azw3` (`36,834 B`) |

### Zero-Credit & Quota Delta (`agy -p "/usage" --output-format json`)

- Baseline before benchmark: `gemini-5h = 0.9666`, `gemini-weekly = 0.8426`.
- After `bench-v28-h-low`: `gemini-5h = 0.9502` (`-1.64%`), `gemini-weekly = 0.8388` (`-0.38%`).
- After `bench-v28-h-med`: `gemini-5h = 0.9562`, `gemini-weekly = 0.8390` (within 5h rolling window recovery; minimal weekly draw).
- Total paid AI Credits consumed: **`0`** (`"useG1Credits": false` enforced on every invocation).

---

## Chapter Metrics (`tools/benchmark_metrics.py`)

| Chapter | Raw Chars | `medium` Trans Chars / Ratio / CJK Residue | `low` (+ Ch.3 `neon-medium`) Trans Chars / Ratio / CJK Residue |
| --- | --- | --- | --- |
| `0001-1.txt` | `2,136` | `8,081` (`3.78x`, `0` CJK) | `7,902` (`3.70x`, `0` CJK) |
| `0002-2.txt` | `2,726` | `10,174` (`3.73x`, `0` CJK) | `9,751` (`3.58x`, `0` CJK) |
| `0003-3.txt` | `2,306` | `8,730` (`3.79x`, `0` CJK) | `8,673` (`3.76x`, `0` CJK) |

- **Glossary Overlap:** `22` terms (`medium`) vs `20` terms (`low`), **`19` shared terms (`86.4%` overlap vs `medium`)**. `medium` captured `元神` (`Nguyên Thần`), `大周天` (`đại chu thiên`), and `水蓝星` (`Thủy Lam tinh`) that `low` omitted.

---

## Qualitative & Reliability Observations

1. **Shift-Left Guard Worked as Designed:** On `bench-v28-h-low` Chapter 3 attempt 1, `gemini-4-hydrogen-low` used only `136` thinking tokens, wrote staged outputs (`5,600` reported chars), and was rejected by `verify_staged_chapter()` (`status: verify_failed`) prior to canonical promotion; attempt 2 escalated automatically to `gemini-4-neon-medium` and succeeded.
2. **Pronoun & Register Craft:** Both runs kept `0` Chinese residue after promotion and strict `hắn` consistency for Lưu Ngọc across chapters 1–3. `gemini-4-hydrogen-medium` maintained steadier internal self-reference (`mình`) and stronger classical Xianxia register (`tuế nguyệt`, `thạch sàng`, `thanh sắc linh quang`), whereas `hydrogen-low` (`Ch.1–2`) read more literally and mixed vernacular/Sino-Vietnamese phrasing (`mưa gió sấm chớp, nhật nguyệt tinh thần`).
3. **Formatting & Sino-VN Caveats:** Neither model emitted fullwidth CJK quotes (`0` curly quotes in output; standard ASCII `"`/`'` throughout). Both remain protected by case-insensitive glossary merge and post-translation QA; rare Sino-Vietnamese characters (e.g., `姝`, `综`) remain worth watching in glossary reviews.

---

## Resulting Code & Configuration Update

Default bulk translation model updated from `gemini-4-hydrogen-low` to `gemini-4-hydrogen-medium` in:
- `src/dich_truyen_agent/orchestrator/models.py` (`OrchestratorConfig.resolve_models`)
- `.env.example`
- `.harness/source/guides/shared-main-agent.md` & `.harness/source/skills/orchestrate-book.md` (re-synced via `tools/sync_harness_adapters.py`)
- `README.md` & `ARCHITECTURE.md` (`ADR-0009`)
- Default assertions in `tests/test_model_resolution.py`, `tests/test_harness_source_contract.py`, and `tests/test_main_guides_generated.py`
