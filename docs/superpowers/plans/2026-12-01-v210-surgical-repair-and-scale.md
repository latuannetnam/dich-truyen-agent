# Surgical In-Session Repair, Uncapped Active Glossary & Long-Novel Scale Engine (v2.10.0) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Upgrade `dich-truyen-agent` to `v2.10.0` (`Architecture v2.10`, `ADR-0011`) to slash retry waste (`14.1% -> <= 4%`), eliminate QA glossary error pollution (`150 -> 0`), add in-session JSON Line-Patch surgical repair preserving warm KV-caches, widen long-chapter warm session ceilings (`120k -> 150k`), eliminate `O(N²)` I/O & redundant large-YAML reloads, tighten `tien_hiep` place-suffix/pronoun rules, and validate on a live 10-chapter slice of *Kiếm Lai*.

**Architecture:** Python retains deterministic domain ownership (`state.yaml`, `glossary.yaml`, `verify_staged_chapter`, `promote_chapter_translation`) while subagents retain `[view_file, write_to_file]`. Turn-1 session glossaries uncap active-chapter matches and keep caps strictly for lookahead; blocked staged glossary validations stay side-effect-free and return full 1-based line diagnostics so `translate_node` can either reconcile `staged_yaml` in 0 turns or send at most 1 in-session `[SURGICAL REPAIR — JSON PATCH ONLY]` turn returning line patches (`line_patches`) applied deterministically by Python before promotion.

**Tech Stack:** Python 3.13, `uv`, Pydantic 2, LangGraph `1.2.12` + `langgraph-checkpoint-sqlite`, Antigravity CLI (`agy`), `pytest`, `ruff`.

**Spec:** [2026-12-01-v210-surgical-repair-and-scale-design.md](../specs/2026-12-01-v210-surgical-repair-and-scale-design.md)

## Global Constraints

- Always set `$env:PYTHONUTF8 = '1'` and `$env:UV_CACHE_DIR = 'D:\latuan\Programming\dich-truyen-agent\.uv-cache'`; run tests with `uv run python -m pytest` (never bare `uv run pytest`).
- **Forward-Only Storage Rule:** Never modify, compact, or delete `books/kiem-lai` or any existing directory under `books/*` during tests or Task 7 benchmarking (clone slices into `.tmp-bench/` outside `books/` and clean up afterwards).
- Keep the translator subagent tool allowlist strictly at `[view_file, write_to_file]` across all 5 harnesses (verify via `uv run python tools/sync_harness_adapters.py --check`).
- Enforce `"useG1Credits": false` and never invoke external LLM APIs; never read or log raw/translated chapter prose into Main Agent prompts or `run_summary.json`.

## Review Focus

- **Fence-wrapped vs malformed/out-of-bounds surgical JSON patches:** An LLM returning ```` ```json {...} ``` ```` for target line `3` must succeed cleanly, whereas a patch targeting an unrequested line number, returning empty `text`, or embedding `\r`/`\n` inside a line patch must abort without touching `staged_txt`, close the warm session, and escalate to Attempt 2 (pinned in **Task 5**, `tests/test_orchestrator_translation_graph.py`).
- **Wrong chapter ID or digit-prefix collision in header normalization:** `normalize_staged_chapter_header(text, 985)` must leave `# Chương 984: ...` and `Chương 9850: ...` completely untouched so `verify_staged_chapter()` rejects them as `bad_header` instead of silently renumbering chapters (pinned in **Task 2**, `tests/test_translation.py`).
- **Glossary cache isolation & no in-place mutation:** `prepare_glossary_merge()` and external disk rewrites changing `(st_mtime_ns, st_size)` must never mutate a cached read-only `BookGlossary` or serve stale terms after writes (pinned in **Task 1**, `tests/test_glossary.py`).
- **Zero-turn `staged_yaml`-only reconciliation:** When `staged_txt` has 0 CJK chars and 0 lines using a conflicted alias (`lines == []`), including a valid character pronoun backfill with a slightly altered `translation`, Python reconciles `staged_yaml` deterministically (`0` LLM surgical turns!) and promotes on Attempt 1 (pinned in **Task 5**, `tests/test_orchestrator_translation_graph.py`).
- **Mutation guard via `os.scandir` `(st_mtime_ns, st_size)`:** Modifying or deleting an existing `translations/0001-c1.txt` during a translation turn must trigger targeted SHA-256 verification and block with `"unauthorized workspace mutation"` even though normal turns skip hashing `translations/` (pinned in **Task 5**, `tests/test_orchestrator_translation_graph.py`).

## File Structure & Ownership Map

| File(s) | Action | Responsibility |
| --- | --- | --- |
| `src/dich_truyen_agent/glossary.py` | Modify | Stat cache (`clear_glossary_caches`), uncapped Turn-1 opening terms, side-effect-free `validate_staged_glossary_consistency`, `reconcile_staged_proposals_yaml` |
| `src/dich_truyen_agent/text_norm.py`, `src/dich_truyen_agent/workspace.py` | Modify | `normalize_staged_chapter_header`, enriched `verify_staged_chapter` diagnostics, `include_glossary_context: bool = True` flag |
| `src/dich_truyen_agent/orchestrator/session_budget.py`, `runners/agy_stream.py` | Modify | Dynamic `120k`/`150k` budget (`LONG_CHAPTER_CJK_THRESHOLD = 10_000`), `res.data["response"]` limit `16_384` |
| `src/dich_truyen_agent/orchestrator/models.py`, `orchestrator/tracer.py` | Modify | `RunSummary.retry_summary`, `classify_failure_bucket`, `format_bounded_failure_reason` |
| `src/dich_truyen_agent/orchestrator/graph.py` | Modify | `os.scandir` `translations/` guard, `include_glossary_context=False`, 0-turn `staged_yaml` reconciliation, max-1 in-session JSON line-patch surgical repair |
| `templates/styles/tien_hiep.yaml`, `.harness/source/**`, adapters, `pyproject.toml`, `uv.lock`, `__init__.py`, `ARCHITECTURE.md`, `README.md` | Modify | `tien_hiep` suffix & `cậu ta` guardrails, surgical contract in `translator.md`, bump `2.10.0` + `ADR-0011`, sync harness adapters |
| `tools/clone_book_benchmark.py`, `docs/benchmarks/2026-12-01-v210-kiem-lai-10ch-validation.md` | Modify / Create | Range-sliced benchmark cloner (`--start-chapter`, `--end-chapter`, `--glossary-snapshot`) & live 10-chapter validation scorecard |

---

### Task 1: Glossary Stat-Cache, Uncapped Active-Chapter Terms & Side-Effect-Free Conflict Diagnostics

**Files:**
- Modify: `src/dich_truyen_agent/glossary.py`
- Test: `tests/test_glossary.py`

**Interfaces:**
- Consumes: `BookGlossary`, `GlossaryTerm`, `GlossaryConflictReport`, `OperationResult` from `dich_truyen_agent.models`
- Produces in `dich_truyen_agent.glossary`:
  - `clear_glossary_caches() -> None`
  - `write_session_glossary_context(workspace_root: Path, chapter_id: int, window_raw_paths: list[Path], *, max_terms: int = MAX_SESSION_GLOSSARY_TERMS, max_opening_terms: int = 0) -> tuple[Path, GlossaryBaselineSnapshot, int]`
  - `validate_staged_glossary_consistency(workspace_root: Path, chapter_id: int, proposals: dict[str, GlossaryTerm], staged_text: str, raw_path: Path, *, glossary: BookGlossary | None = None, conflict_report: GlossaryConflictReport | None = None, rejected_aliases: dict[str, list[str]] | None = None) -> OperationResult`
  - `reconcile_staged_proposals_yaml(staged_yaml_path: Path, workspace_root: Path) -> bool`

- [ ] **Step 1: Write failing tests in `tests/test_glossary.py`**

Add tests pinning:
1. `test_write_session_glossary_context_keeps_all_active_chapter_terms`: seed `220` terms matching `window_raw_paths[0]` plus `20` matching `window_raw_paths[1]`. Call `write_session_glossary_context(ws, 1, [raw1, raw2])` -> assert all `220` terms from `raw1` are present and lookahead terms from `raw2` are omitted because `max_terms=120` is filled.
2. `test_validate_staged_glossary_side_effect_free_and_collects_all_lines`: pass `proposals` conflicting on 2 terms AND `staged_text` containing a rejected alias on lines 3 and 5 -> assert `status is OperationStatus.BLOCKED`, `paths.glossary_conflicts` was **not** created/modified, and `res.data` has `error_kind == "glossary_and_alias"`, both entries in `res.data["proposal_conflicts"]` with 1-based `lines`, and `res.data["rejected_alias_usages"]` with lines `[3, 5]`.
3. `test_reconcile_staged_proposals_yaml_preserves_backfills_and_drops_conflicts`: stage YAML with (a) existing character term proposing mismatched `translation` + missing `narrator_pronoun`, (b) pure duplicate/conflicting location term, and (c) brand-new term -> assert returns `True`, keeps (a) with `translation` reset to canonical glossary value + preserved `narrator_pronoun`, drops (b), keeps (c), and unlinks file when all keys are dropped.
4. `test_glossary_stat_cache_hits_and_invalidates_without_mutating_cached_model` *(Review Focus #3)*: spy on `load_yaml_model`; call `_load_glossary` twice -> 1 disk parse; call `prepare_glossary_merge` -> assert cached `BookGlossary` does not receive the unmerged proposal; rewrite `glossary.yaml` with extra term -> second load sees new term and `clear_glossary_caches()` resets state.

- [ ] **Step 2: Run tests to verify they fail**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run python -m pytest tests/test_glossary.py -k "keeps_all_active or side_effect_free or reconcile_staged_proposals or stat_cache" -v
```
Expected: FAIL (`clear_glossary_caches` / `reconcile_staged_proposals_yaml` undefined, `max_opening_terms` truncating to `160`, `glossary-conflicts.yaml` mutated).

- [ ] **Step 3: Implement changes in `src/dich_truyen_agent/glossary.py`**

- Add `_CACHE_LOCK = threading.Lock()`, `_GLOSSARY_CACHE`, `_CONFLICT_CACHE`, and `clear_glossary_caches() -> None`. Implement stat-keyed lookup `(resolved_path, (st.st_mtime_ns, st.st_size))` in `_load_glossary(paths, *, copy: bool = False)` and `_load_conflict_report(paths, *, copy: bool = False)`. Ensure every mutating caller (`prepare_glossary_merge`, `merge_glossary_proposals`, `lock_glossary_term`, `append_glossary_conflicts`) passes `copy=True` and invalidates/updates cache on write.
- Change default `max_opening_terms: int = 0` in `write_session_glossary_context()` so `0` keeps 100% of `opening_candidates`, applying `max_terms` strictly to `later_candidates`. (Leave `MAX_OPENING_CHAPTER_GLOSSARY_TERMS = 160` exported for backwards import compatibility.)
- Add helper `_find_phrase_lines(staged_text: str, phrase: str) -> list[dict[str, Any]]` returning `[{"line": idx, "text": line}]` (exact substring match per line, falling back to word-boundary case-insensitive regex if none exact).
- Update `validate_staged_glossary_consistency()` to accept optional preloaded `glossary`, `conflict_report`, `rejected_aliases`; remove `append_glossary_conflicts(...)`; collect **all** proposal conflicts + rejected alias usages across lines; set `error_kind` (`"glossary_proposal_conflict"`, `"rejected_alias"`, or `"glossary_and_alias"`) and structured lists in `OperationResult.data`.
- Implement `reconcile_staged_proposals_yaml(staged_yaml_path: Path, workspace_root: Path) -> bool` loading YAML safely, checking each term against cached `glossary.terms`, keeping useful unset metadata (`narrator_pronoun`, `dialogue_pronouns`, `note`) with canonical `translation`, dropping conflicts/duplicates, and either writing cleaned YAML or unlinking if empty.

- [ ] **Step 4: Run `tests/test_glossary.py` to verify pass**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run python -m pytest tests/test_glossary.py -v
```
Expected: ALL tests in `tests/test_glossary.py` PASS.

- [ ] **Step 5: Commit Task 1**

```powershell
git add src/dich_truyen_agent/glossary.py tests/test_glossary.py
git commit -m "feat(glossary): uncap active chapter terms, add stat cache, and make conflict check side-effect-free"
```

---

### Task 2: Safe Header Normalization, Enriched `verify_staged_chapter` & Optional Glossary Skip

**Files:**
- Modify: `src/dich_truyen_agent/text_norm.py`
- Modify: `src/dich_truyen_agent/workspace.py`
- Test: `tests/test_translation.py`, `tests/test_workspace.py`

**Interfaces:**
- Consumes: Task 1 `validate_staged_glossary_consistency`
- Produces:
  - `dich_truyen_agent.text_norm.normalize_staged_chapter_header(text: str, chapter_id: int) -> str`
  - `dich_truyen_agent.workspace.verify_staged_chapter(...) -> OperationResult` with `data`: `{"ok": bool, "chapter_id": int, "first_line": str | None, "reason": str | None, "error_kind": str | None, "cjk_char_count": int, "bad_lines": list[dict[str, Any]], "length_ratio_ok": bool}`
  - `dich_truyen_agent.workspace.prepare_translation_context(workspace_root: Path, chapter_id: int, *, include_glossary_context: bool = True) -> OperationResult`
  - `dich_truyen_agent.workspace.next_translation_work_item(workspace_root: Path, *, run_id: str | None = None, attempt: int | None = None, include_glossary_context: bool = True) -> OperationResult`

- [ ] **Step 1: Write failing tests in `tests/test_translation.py` and `tests/test_workspace.py`**

- In `tests/test_translation.py`:
  - `test_normalize_staged_chapter_header_fixes_safe_variants`: BOM + leading blank line + `#Chương 985: Tiêu đề` + non-blank line 2 -> `# Chương 985: Tiêu đề\n\nNội dung...`; `**Chương 985: Kiếm Khí**` -> `# Chương 985: Kiếm Khí`.
  - `test_normalize_staged_chapter_header_leaves_mismatched_chapter_id_untouched` *(Review Focus #2)*: `# Chương 984: Sai` and `Chương 9850: Sai` for `chapter_id=985` remain unchanged.
- In `tests/test_workspace.py`:
  - `test_verify_staged_chapter_normalizes_header_and_reports_cjk_bad_lines`: chapter missing `# ` and blank line 2 with `3` CJK ideographs across lines 3 and 5 -> normalized header saved cleanly, `status is OperationStatus.ERROR`, `data["error_kind"] == "cjk_residue"`, `data["cjk_char_count"] == 3`, `data["length_ratio_ok"] is True`, and `data["bad_lines"]` lists both lines with 1-based line numbers.
  - `test_verify_staged_chapter_prioritizes_length_ratio_over_small_cjk_residue`: short truncated draft (`ratio < 1.5` for `>= 200` CJK raw) containing 2 CJK chars -> `data["error_kind"] == "length_ratio"` and `data["length_ratio_ok"] is False`.
  - `test_next_translation_work_item_skip_glossary_context`: calling with `include_glossary_context=False` returns `"glossary_context_path": None` and writes no draft context file in `staging/`.

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run python -m pytest tests/test_translation.py tests/test_workspace.py -k "normalize_staged_chapter_header or reports_cjk_bad_lines or prioritizes_length_ratio or skip_glossary_context" -v
```
Expected: FAIL (`normalize_staged_chapter_header` not found, missing `error_kind` / `bad_lines` / `include_glossary_context`).

- [ ] **Step 3: Implement in `src/dich_truyen_agent/text_norm.py` and `src/dich_truyen_agent/workspace.py`**

- In `text_norm.py`: implement `normalize_staged_chapter_header(text: str, chapter_id: int) -> str` handling UTF-8 BOM, leading blank lines, balanced `**`/`__` header wrappers when `Chương|Chuong <chapter_id>` matches exact word/colon boundary `(?!\d)`, `#Chương` spacing, and inserting blank line 2 when missing. Preserve trailing newline state.
- In `workspace.py`:
  - Run `normalize_staged_chapter_header(text, chapter_id)` at top of `verify_staged_chapter()` (writing back via `atomic_write_text` if changed) and before `normalize_cjk_punctuation(text)` in `promote_chapter_translation()`.
  - Update `verify_staged_chapter()` to inspect both `CJK_IDEOGRAPH_RE.finditer(text)` (counting all Hanzi chars and grouping up to 15 distinct `bad_lines`) and length ratio (`raw_cjk_count >= 200` -> `1.50 <= ratio <= 6.00`), checking `length_ratio` **before** `cjk_residue` so truncated drafts never qualify for surgical repair. Populate `error_kind`, `cjk_char_count`, `bad_lines`, `length_ratio_ok` on all return paths.
  - Add `include_glossary_context: bool = True` to `prepare_translation_context()` and forward it from `next_translation_work_item()`.

- [ ] **Step 4: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run python -m pytest tests/test_translation.py tests/test_workspace.py -v
```
Expected: ALL tests PASS.

- [ ] **Step 5: Commit Task 2**

```powershell
git add src/dich_truyen_agent/text_norm.py src/dich_truyen_agent/workspace.py tests/test_translation.py tests/test_workspace.py
git commit -m "feat(workspace): add safe header normalization, diagnostic verify fields, and optional glossary skip"
```

---

### Task 3: Adaptive Long-Chapter Context Ceiling & Stream Response Buffer

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/session_budget.py`
- Modify: `src/dich_truyen_agent/orchestrator/runners/agy_stream.py`
- Modify: `src/dich_truyen_agent/orchestrator/runners/agy.py`
- Test: `tests/test_session_budget.py`, `tests/test_orchestrator_agy_stream.py`

**Interfaces:**
- Produces in `dich_truyen_agent.orchestrator.session_budget`:
  - `LONG_CHAPTER_CJK_THRESHOLD = 10_000`
  - `LONG_CHAPTER_TARGET_CONTEXT_TOKENS = 150_000`
  - `AdaptiveSessionController.effective_target_budget(next_raw_cjk_chars: int = 0) -> int`
- Produces in `AgyStreamSession.send_turn()`: `res.data["response"]` preserved up to `16_384` chars.

- [ ] **Step 1: Write failing tests in `tests/test_session_budget.py` and `tests/test_orchestrator_agy_stream.py`**

- In `tests/test_session_budget.py`:
  - `test_adaptive_ceiling_widens_for_long_chapters`: `ctrl = AdaptiveSessionController()`; record turn with `12_500` CJK and `exact_ctx = 90_000`; `next_raw_cjk_chars = 12_500` (`estimate_chapter_cost = 37_200`). Assert `ctrl.effective_target_budget(12_500) == 150_000` and `ctrl.should_rotate_before_next(12_500) is False` (`127_200 <= 150_000`); verify short chapters (`3_000` CJK) keep `effective_target_budget(3_000) == 120_000`, and explicit `AdaptiveSessionController(target_budget=100_000)` stays fixed at `100_000` even for `15_000` CJK chapters.
  - `test_plan_session_window_widens_for_long_chapter_pair`: `plan_session_window([(1, 12_500), (2, 12_500)], glossary_chars=12_000)` returns `[1, 2]`.
- In `tests/test_orchestrator_agy_stream.py`:
  - `test_stream_session_preserves_response_up_to_16384_chars`: mock NDJSON `result` event with a `6_000`-char JSON `response` string -> assert `len(result.data["response"]) == 6_000` (not truncated at `2000`).

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run python -m pytest tests/test_session_budget.py tests/test_orchestrator_agy_stream.py -k "widens_for_long or preserves_response_up_to_16384" -v
```
Expected: FAIL (`effective_target_budget` missing, response truncated to `2000`).

- [ ] **Step 3: Implement in `session_budget.py` and `agy_stream.py`**

- In `session_budget.py`: define `LONG_CHAPTER_CJK_THRESHOLD = 10_000` and `LONG_CHAPTER_TARGET_CONTEXT_TOKENS = 150_000`. Track `_dynamic_ceiling = target_budget is None` and `self.max_cjk_in_session: int = 0` (reset in `reset()`), update in `record_turn()`, add `effective_target_budget(next_raw_cjk_chars: int = 0) -> int`, and use it in `should_rotate_before_next()` and `plan_session_window()`.
- In `agy_stream.py` line 391: raise response truncation slice from `[:2000]` to `[:16384]`. Confirm `agy.py` keeps full parsed JSON `parsed_data` cleanly.

- [ ] **Step 4: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run python -m pytest tests/test_session_budget.py tests/test_orchestrator_agy_stream.py tests/test_orchestrator_agy_runner.py -v
```
Expected: ALL tests PASS.

- [ ] **Step 5: Commit Task 3**

```powershell
git add src/dich_truyen_agent/orchestrator/session_budget.py src/dich_truyen_agent/orchestrator/runners/agy_stream.py tests/test_session_budget.py tests/test_orchestrator_agy_stream.py
git commit -m "perf(session_budget): widen long-chapter ceiling to 150k and raise stream response buffer to 16k"
```

---

### Task 4: Failure Reason Categorization, Surgical Telemetry & `retry_summary`

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/models.py`
- Modify: `src/dich_truyen_agent/orchestrator/tracer.py`
- Test: `tests/test_orchestrator_models.py`, `tests/test_orchestrator_tracer.py`

**Interfaces:**
- Produces in `dich_truyen_agent.orchestrator.models`: `RunSummary.retry_summary: dict[str, Any]`
- Produces in `dich_truyen_agent.orchestrator.tracer`:
  - `format_bounded_failure_reason(reason: str | None, *, max_chars: int = 240) -> str | None`
  - `classify_failure_bucket(status: str, reason: str | None) -> str`
  - `ActivityTracer.record_invocation()` updating `self.summary.retry_summary` on `chapter_translation` records

- [ ] **Step 1: Write failing tests in `tests/test_orchestrator_models.py` and `tests/test_orchestrator_tracer.py`**

- Test `RunSummary` includes `retry_summary: dict = {}` default and serializes cleanly.
- Test `format_bounded_failure_reason()` collapses newlines, scrubs secrets via `scrub_sensitive_text`, strips trailing `...snippet...` prose excerpts, and caps at `240` chars.
- Test `classify_failure_bucket()` maps representative errors (`"Chinese ideograph ..."` -> `"cjk_residue"`, `"glossary consistency blocked: proposal ..."` -> `"glossary_proposal_conflict"`, `"rejected glossary alias ..."` -> `"rejected_alias"`, `"abnormal length ratio ..."` -> `"length_ratio"`, `"RECITATION"` -> `"recitation"`, `"quota"` -> `"quota"`).
- Test `ActivityTracer.record_invocation()` computes accurate `retry_summary` across: Attempt-1 promoted, `repair_requested` + surgical `promoted` (`surgical_repairs: 1`), `verify_failed`, and `promote_failed` invocations (`promoted_count == 2`, `first_try_promoted_count == 1`, `surgical_repair_promoted_count == 1`, `repair_requested_count == 1`, `failed_invocations == 2`, `by_status`, `by_reason_bucket`).

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run python -m pytest tests/test_orchestrator_models.py tests/test_orchestrator_tracer.py -k "retry_summary or failure_bucket or bounded_failure_reason" -v
```
Expected: FAIL (`retry_summary`, `classify_failure_bucket`, `format_bounded_failure_reason` missing).

- [ ] **Step 3: Implement in `models.py` and `tracer.py`**

- Add `retry_summary: dict[str, Any] = Field(default_factory=dict)` to `RunSummary` (`models.py`).
- Add `format_bounded_failure_reason()` and `classify_failure_bucket()` to `tracer.py`, and compute/update `self.summary.retry_summary` inside `ActivityTracer.record_invocation()` whenever `phase == "chapter_translation"`.

- [ ] **Step 4: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run python -m pytest tests/test_orchestrator_models.py tests/test_orchestrator_tracer.py -v
```
Expected: ALL tests PASS.

- [ ] **Step 5: Commit Task 4**

```powershell
git add src/dich_truyen_agent/orchestrator/models.py src/dich_truyen_agent/orchestrator/tracer.py tests/test_orchestrator_models.py tests/test_orchestrator_tracer.py
git commit -m "feat(telemetry): add failure buckets, bounded failure_reason, and retry_summary in RunSummary"
```

---

### Task 5: Orchestrator In-Session JSON Line-Patch Surgical Repair & `os.scandir` Mutation Guard

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/graph.py`
- Test: `tests/test_orchestrator_translation_graph.py`

**Interfaces:**
- Consumes: Tasks 1–4 helpers (`validate_staged_glossary_consistency`, `reconcile_staged_proposals_yaml`, `verify_staged_chapter`, `next_translation_work_item(..., include_glossary_context=False)`, `classify_failure_bucket`, `format_bounded_failure_reason`)
- Produces in `dich_truyen_agent.orchestrator.graph`:
  - `_snapshot_dir_stats(directory: Path, pattern_suffix: str = ".txt") -> dict[str, tuple[int, int]]`
  - `_parse_and_apply_surgical_line_patch(staged_txt: Path, response_text: str, *, expected_chapter_id: int, allowed_lines: set[int]) -> OperationResult`
  - Updated `_record_harness_invocation(..., failure_reason: str | None = None, surgical_repairs: int = 0)`
  - Integrated surgical repair & fast stat guard inside `translate_node`

- [ ] **Step 1: Write failing tests in `tests/test_orchestrator_translation_graph.py`**

Add tests pinning:
1. `test_translate_node_surgical_repairs_cjk_residue_and_keeps_warm_session`: Ch.1 emits 2 leftover Hanzi chars on line 3 with healthy length ratio -> Turn 2 receives `[SURGICAL REPAIR — JSON PATCH ONLY]`, returns fenced ```` ```json {"status": "patched", "chapter_id": 1, "line_patches": [{"line": 3, "text": "..."}]} ``` ```` -> promotes on Attempt 1 inside **same `session`**, Ch.2 reuses that warm session! Check `run_summary.json` has `repair_requested` + `promoted` (`surgical_repairs == 1`) and `retry_summary["surgical_repair_promoted_count"] == 1`.
2. `test_translate_node_surgical_repairs_glossary_conflict_and_alias_in_one_turn`: Ch.1 emits conflicted proposal used on line 4 AND 1 Hanzi char on line 6 -> single surgical turn patches lines 4 and 6, `reconcile_staged_proposals_yaml` drops conflicted proposal, promotes cleanly without touching `glossary-conflicts.yaml`.
3. `test_translate_node_reconciles_yaml_only_conflict_without_llm_turn` *(Review Focus #4)*: Ch.1 `staged_txt` is 100% clean (`lines == []`), while `staged_yaml` has a conflicted location key AND a character `narrator_pronoun` backfill -> Python reconciles `staged_yaml` in **0 LLM repair turns** and promotes immediately on Attempt 1.
4. `test_translate_node_rejects_malformed_or_out_of_scope_surgical_patch` *(Review Focus #1)*: subagent returns patch touching unrequested line index `99` or containing `\n` -> staged file untouched, session closed, cleanly escalates to Attempt 2.
5. `test_translate_node_escalates_without_surgical_repair_when_length_ratio_fails`: truncated draft with 2 CJK chars -> skips surgical repair, closes session immediately, escalates to Attempt 2.
6. `test_translate_node_scandir_guard_catches_sneaky_translation_mutation` *(Review Focus #5)*: mock subagent turn modifies an already-promoted `translations/0001-*.txt` file -> blocked with `"unauthorized workspace mutation detected"`.

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run python -m pytest tests/test_orchestrator_translation_graph.py -k "surgical_repair or reconciles_yaml_only or out_of_scope_surgical or length_ratio_fails or scandir_guard" -v
```
Expected: FAIL (`_parse_and_apply_surgical_line_patch` / `_snapshot_dir_stats` / surgical flow absent).

- [ ] **Step 3: Implement in `src/dich_truyen_agent/orchestrator/graph.py`**

- Implement `_snapshot_dir_stats()` using `os.scandir()` and `_verify_protected_translations(paths, pre_stats, pre_sha_by_name)` (pre-populate exact SHA-256 only once on `translate_node` entry lazily or verify via `state.yaml`'s recorded `translation.sha256` whenever `post_stats != pre_stats`). Remove the per-turn full-directory `sha256_file` loop over `translations/*.txt` (keep full SHA-256 on the 4 YAML root files `book.yaml`, `chapters.yaml`, `state.yaml`, `style.yaml`).
- Call `next_translation_work_item(workspace_root, run_id=run_id, attempt=attempt, include_glossary_context=False)`.
- Implement `_parse_and_apply_surgical_line_patch()` parsing fenced/raw JSON, verifying `status == "patched"`, matching `chapter_id`, `allowed_lines` subset, single-line non-empty text, and applying `normalize_staged_chapter_header` + `normalize_cjk_punctuation`.
- Implement combined eligibility & surgical flow inside `translate_node`:
  - Check `verify_res` + pre-check `staged_yaml` & `validate_staged_glossary_consistency()` when eligible; handle 0-turn `reconcile_staged_proposals_yaml()` fast path if `lines == []` and no CJK residue; else send `[SURGICAL REPAIR — JSON PATCH ONLY]` prompt (max 1 per attempt when `supports_stream and session is not None`); handle quota check cleanly; record `repair_requested` + `failure_reason` for Turn A and `promoted` (`surgical_repairs=1`) or failed status for Turn B, updating `controller.record_turn()` for both turns' telemetry; preserve `session` on promotion, or `_close_session()` + escalate cleanly on failure.

- [ ] **Step 4: Run orchestrator translation & integration tests**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run python -m pytest tests/test_orchestrator_translation_graph.py tests/test_orchestrator_promotion.py tests/test_orchestrator_staging.py -v
```
Expected: ALL tests PASS.

- [ ] **Step 5: Commit Task 5**

```powershell
git add src/dich_truyen_agent/orchestrator/graph.py tests/test_orchestrator_translation_graph.py
git commit -m "feat(orchestrator): add in-session JSON line-patch surgical repair and O(1) scandir mutation guard"
```

---

### Task 6: `tien_hiep` Place-Suffix & Pronoun Guardrails, Translator Surgical Contract, Version `2.10.0` & Docs Sync

**Files:**
- Modify: `templates/styles/tien_hiep.yaml`, `.harness/source/agents/translator.md`, `.harness/source/guides/shared-main-agent.md`, `pyproject.toml`, `uv.lock`, `src/dich_truyen_agent/__init__.py`, `ARCHITECTURE.md`, `README.md`, `tests/test_orchestrator_models.py`
- Generated via script: all files synced by `tools/sync_harness_adapters.py`
- Test: `tests/test_styles.py`, `tests/test_harness_generator_check.py`, `tests/test_main_guides_generated.py`, `tests/test_orchestrator_models.py`

- [ ] **Step 1: Write failing tests for version `2.10.0`, style rules & translator surgical contract**

- Update `tests/test_orchestrator_models.py:170-171` to expect `"2.10.0"` and `"dich-truyen-agent/2.10.0"`.
- In `tests/test_styles.py`: add assertion verifying `tien_hiep.yaml` contains explicit Sino-Vietnamese place-suffix convention (`Quán`, `Đảo`, `Giang`, `Sơn`) and bans `cậu ta` / `cậu ấy` / `bọn tôi`.
- In `tests/test_harness_generator_check.py`: verify `.harness/source/agents/translator.md` documents `[SURGICAL REPAIR — JSON PATCH ONLY]` and retains `[view_file, write_to_file]`.

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run python -m pytest tests/test_orchestrator_models.py tests/test_styles.py tests/test_harness_generator_check.py -v
```
Expected: FAIL on version `2.9.0 != 2.10.0` and new guardrail/contract assertions.

- [ ] **Step 3: Apply edits, sync adapters, refresh `uv.lock`, and document `ADR-0011`**

- Update `pyproject.toml` and `src/dich_truyen_agent/__init__.py` to `"2.10.0"`. Run `uv lock --offline`.
- Update `templates/styles/tien_hiep.yaml` guidelines with place-name Sino-Vietnamese suffix standardization (`X Sơn`, `X Giang`, `X Đảo`, `X Độ`, Taoist temple `观 -> Quán`) and reinforce prohibition of `cậu ta`, `cậu ấy`, `bọn tôi`.
- Update `.harness/source/agents/translator.md` (self-check list + `Surgical Repair Mode ([SURGICAL REPAIR — JSON PATCH ONLY])` JSON-only contract with zero tool calls) and `.harness/source/guides/shared-main-agent.md` (reference `v2.10` / `ADR-0011`).
- Run `uv run python tools/sync_harness_adapters.py`.
- Update `README.md` (`v2.10.0`) and `ARCHITECTURE.md` (concise `v2.10` / `ADR-0011` section pointing to the new design spec).

- [ ] **Step 4: Run full verification suite across repo**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv lock --check --offline && uv run ruff format src tests main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py && uv run ruff check src tests main.py tools/sync_harness_adapters.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py && uv run python tools/sync_harness_adapters.py --check && uv run python -m pytest -q
```
Expected: exit code `0`, all unit/contract tests pass (`765+ passed, 1 skipped`).

- [ ] **Step 5: Commit Task 6**

```powershell
git add -A
git commit -m "chore(release): bump v2.10.0, tighten tien_hiep style, add ADR-0011, and sync harness adapters"
```

---

### Task 7: Range-Sliced Benchmark Cloner & Live 10-Chapter *Kiếm Lai* Validation (`Ch.1075..1084`)

**Files:**
- Modify: `tools/clone_book_benchmark.py`
- Test: `tests/test_clone_book_benchmark.py`
- Create: `docs/benchmarks/2026-12-01-v210-kiem-lai-10ch-validation.md`

**Interfaces:**
- Produces in `tools/clone_book_benchmark.py`:
  `clone_book_for_benchmark(source_dir: Path, target_dir: Path, new_slug: str, reset_glossary: bool = True, *, start_chapter: int = 1, end_chapter: int | None = None, glossary_snapshot: Path | None = None) -> None`
  plus CLI flags `--start-chapter`, `--end-chapter`, `--glossary-snapshot`.

- [ ] **Step 1: Write failing test in `tests/test_clone_book_benchmark.py`**

- Add `test_clone_book_range_slice_with_snapshot`: build a 5-chapter mock source book (all `raw` + `translations` completed, `glossary.yaml` with `chapter_1_proposal`, `chapter_3_proposal`, `chapter_4_proposal`), call `clone_book_for_benchmark(src, dst, "slice-test", reset_glossary=False, start_chapter=3, end_chapter=4, glossary_snapshot=src / "glossary.yaml")`:
  - Assert `chapters.yaml` and `state.yaml` contain Chapters `1..4` (Chapter 5 omitted).
  - Assert Chapters `1..2` keep `translation.status == "completed"` with copied `translations/` files and updated `sha256`, while Chapters `3..4` are reset to `translation.status == "pending"` (with `translations/0003-*` and `0004-*` absent).
  - Assert `glossary.yaml` dropped `chapter_3_proposal` and `chapter_4_proposal` terms (avoiding future leakage) while retaining `< 3` terms, `book.yaml` has `scope_managed: false`, and `checkpoints/crawl-approved.yaml` is freshly approved for Chapters `1..4`.

- [ ] **Step 2: Run test to verify failure**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run python -m pytest tests/test_clone_book_benchmark.py -v
```
Expected: FAIL (unexpected keyword argument `start_chapter`).

- [ ] **Step 3: Implement range slicing in `tools/clone_book_benchmark.py` and run tests**

- Implement `start_chapter`, `end_chapter`, `glossary_snapshot` (filtering out `chapter_<id>_proposal` where `id >= start_chapter`), copy pre-slice completed `translations/`, regenerate `reports/crawl.yaml` + clean `approve_full_crawl(target_dir)` when sliced, and set `scope_managed: false`.
- Run `uv run python -m pytest tests/test_clone_book_benchmark.py -v` and `ruff check tools/clone_book_benchmark.py tests/test_clone_book_benchmark.py`. Expected: PASS.

- [ ] **Step 4: Run isolated live 10-chapter *Kiếm Lai* benchmark (`Ch.1075..1084`) & record scorecard**

1. Clone into `.tmp-bench/kiem-lai-v210-1075-1084` (outside `books/` — NEVER modifying `books/kiem-lai`!):
   ```powershell
   $env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
   uv run python tools/clone_book_benchmark.py --source books/kiem-lai --target .tmp-bench/kiem-lai-v210-1075-1084 --slug kiem-lai-v210-bench --keep-glossary --glossary-snapshot books/kiem-lai/checkpoints/glossary-snapshots/chapter-1050.yaml --start-chapter 1075 --end-chapter 1084
   ```
2. Execute orchestrator (`translate -> qa`) cleanly:
   ```powershell
   uv run python main.py orchestrate --workspace .tmp-bench/kiem-lai-v210-1075-1084 --start-at translate --stop-after qa -y
   ```
   (Approve `--resume --decision approve` if paused only on non-blocking style/quote warnings after checking `error_count == 0`.)
3. Extract bounded aggregate telemetry ONLY (`run_summary.json` `retry_summary`, `invocations`, `avg_turns`, `cache_hit_ratio`, `qa-report.yaml` summary, zero chapter prose read!), remove `.tmp-bench/` cleanly, write [docs/benchmarks/2026-12-01-v210-kiem-lai-10ch-validation.md](../../benchmarks/2026-12-01-v210-kiem-lai-10ch-validation.md) comparing live results directly against [2026-12-01-kiem-lai-1298ch-production-postmortem.md](../../benchmarks/2026-12-01-kiem-lai-1298ch-production-postmortem.md).

- [ ] **Step 5: Run final repo checks and commit Task 7**

Run:
```powershell
$env:PYTHONUTF8='1'; $env:UV_CACHE_DIR='D:\latuan\Programming\dich-truyen-agent\.uv-cache'
uv run ruff check src tests main.py tools/*.py && uv run ruff format --check src tests main.py tools/*.py && uv run python tools/sync_harness_adapters.py --check && uv run python -m pytest -q
```
Commit:
```powershell
git add tools/clone_book_benchmark.py tests/test_clone_book_benchmark.py docs/benchmarks/2026-12-01-v210-kiem-lai-10ch-validation.md
git commit -m "test(benchmark): add range-sliced cloner and v2.10 10-chapter kiem-lai validation report"
```
