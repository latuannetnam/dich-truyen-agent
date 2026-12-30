# v2.13.1 (Single-Writer Streaming QA, Local Pre-QA Hardening, Outlier Polish & `v2131` Acceptance) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement `v2.13.1` Option A — local pre-QA hardening (1-turn local `author_note` retry + deterministic `【…】` → `[…]` bad-line repair), 2-chapter genre-aware `final_qa` with per-line patch salvage and selective Pass-2 outlier polish, a single-writer in-memory `StreamingEasyQACoordinator` overlapping cloud QA with local GPU translation, and the anti-overfit `--suite v2131` benchmark harness (fresh 30-chapter `eval + cross`, sealed `1100–1139` `continuous`, conditional `2.13.0` default promotion).

**Architecture:** Extends `easy-v2` (keeping `easy-v1` backward compatibility) without restructuring LangGraph: `audit_easy_batch_in_memory(...)` encapsulates pure-RAM Pass-1 + Pass-2 outlier auditing inside `final_qa.py`; `streaming_qa.py` runs batches on a 2-worker `ThreadPoolExecutor` while the main thread remains the sole writer for `qa_transaction`, `easy-provenance.json`, `pre_qa_snapshots/`, and `tracer`; `qa_node` remains an idempotent catcher via `qa_audited_sha256`. All new benchmark artifacts live strictly below `.tmp-bench/v2131`, keeping `books/*`, `.tmp-bench/v2120`, and `.tmp-bench/v2130` untouched.

**Tech Stack:** Python 3.13, `uv`, Pydantic v2, `concurrent.futures`, `queue`, `threading`, `pytest`, `ruff`, LangGraph, `llama-server` (`Gemma-4-26B-A4B-it QAT` + `gemma4-assistant` MTP), `tools/sync_harness_adapters.py`, `tools/check_privacy_hygiene.py`.

**Shell prefix (all commands on Windows PowerShell):**
```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
```

---

## File Structure Map

| File | Responsibility |
| --- | --- |
| `src/dich_truyen_agent/orchestrator/easy_prompt.py` | Add `describe_author_note_fidelity_issues()` and `find_bracket_fidelity_bad_lines()`. |
| `src/dich_truyen_agent/orchestrator/hybrid.py` | Wire 1-turn local `author_note` retry before escalation, inject bracket bad lines into `local_repair`, write `pre_qa_snapshots/ch-XXXX.txt`, and drive `StreamingEasyQACoordinator` (`commit_ready_batches()` between chapters, `finish_and_drain()` at loop exit). |
| `src/dich_truyen_agent/orchestrator/final_qa.py` | Switch to 2-chapter batches (`max_cjk=6_800`, `checked_last_region` enforced for `len(batch) >= 2`), genre-aware prompt via `style.yaml`, `validate_bilingual_patch_with_meta()` (per-line salvage + non-regressing bracket multiset check), `_is_outlier_chapter()` + Pass-2 single-chapter polish, and pure-RAM `audit_easy_batch_in_memory()`. |
| `src/dich_truyen_agent/orchestrator/streaming_qa.py` | **New module:** `should_enable_streaming_qa()`, `InMemoryQABatchResult`, `save_pre_qa_snapshot()`, and `StreamingEasyQACoordinator` (single-writer RAM pool with `quota_stop` flag and main-thread commit). |
| `src/dich_truyen_agent/orchestrator/graph.py` | Construct and pass `streaming_qa_coordinator` into `HybridTranslationPipeline` when `should_enable_streaming_qa(...)` is `True`, keeping `qa_node` idempotent. |
| `tools/hybrid_benchmark/v2120/manifest.py`, `workspace.py`, `cli.py`, `live_runner.py` | Add `--suite v2131` (10 slices, verified snapshots `320`, `490`, `1220`, `1`, `866`, `1020`, `150` excluded *Cẩu Tại* chapters), allow `.tmp-bench/v2131`, and run single-pass `start_at="translate", stop_after="qa"` on `branch-easy` for `v2131` reading `L` from `pre_qa_snapshots/` and `H` from `translations/`. |
| `templates/calibration/v2130-gemma4-26b-qat.json`, `src/dich_truyen_agent/orchestrator/calibration.py` | Re-calibrate artifact with `150` excluded *Cẩu Tại* chapters (`cross_reads = 0`) and update `BUNDLED_DEFAULT_CALIBRATION_DIGEST`. |
| `tests/test_easy_prompt.py`, `tests/test_hybrid_orchestrator.py`, `tests/test_v2131_streaming_and_outlier_qa.py`, `tests/test_v2120_manifest.py`, `tests/test_v2130_acceptance_harness.py` | Comprehensive offline unit tests for all 4 components. |
| `docs/benchmarks/2026-12-30-v2131-streaming-qa-acceptance.md` | Privacy-clean, content-free acceptance report for all executed gates. |

---

### Task 1: Local Pre-QA Hardening (`easy_prompt.py` + `hybrid.py`)

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/easy_prompt.py`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid.py`
- Test: `tests/test_easy_prompt.py`, `tests/test_hybrid_orchestrator.py`

- [ ] **Step 1: Write failing unit tests in `tests/test_easy_prompt.py`**

Append to `tests/test_easy_prompt.py`:
```python
def test_describe_author_note_fidelity_issues_lists_missing_numbers():
    from dich_truyen_agent.orchestrator.easy_prompt import (
        describe_author_note_fidelity_issues,
    )

    errs, guidance = describe_author_note_fidelity_issues(
        "更新通知\n明天加更，感谢第90位盟主。",
        "# Chương 1322: Thông báo\n\nNgày mai đăng thêm, cảm ơn minh chủ.",
        chapter_id=1322,
    )
    assert errs == ["missing_note_numbers"]
    assert "90" in guidance


def test_find_bracket_fidelity_bad_lines_detects_cjk_bracket_count_and_number():
    from dich_truyen_agent.orchestrator.easy_prompt import (
        find_bracket_fidelity_bad_lines,
    )

    # Clean match returns empty list
    assert (
        find_bracket_fidelity_bad_lines(
            "他看见【灵石+50】。",
            "Hắn thấy [Linh thạch +50].",
        )
        == []
    )
    # Missing number inside bracket flags the bracket line
    bad_num = find_bracket_fidelity_bad_lines(
        "他看见【灵石+50】。",
        "Hắn thấy [Linh thạch].",
    )
    assert len(bad_num) == 1
    assert bad_num[0]["line"] == 1
    assert "50" in bad_num[0]["reason"]
    # Residual full-width bracket flags exact line
    bad_fw = find_bracket_fidelity_bad_lines(
        "提示：【经验+10】",
        "Thông báo:\n【Kinh nghiệm +10】",
    )
    assert any(b["line"] == 2 for b in bad_fw)
    # Missing bracket altogether falls back to last non-empty line
    bad_miss = find_bracket_fidelity_bad_lines(
        "提示：【经验+10】",
        "Thông báo: Kinh nghiệm tăng mười.",
    )
    assert len(bad_miss) == 1
    assert bad_miss[0]["line"] == 1
```

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest -q tests/test_easy_prompt.py -k "describe_author_note or find_bracket_fidelity"
```
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `describe_author_note_fidelity_issues()` and `find_bracket_fidelity_bad_lines()` in `src/dich_truyen_agent/orchestrator/easy_prompt.py`**

Add near `verify_author_note_fidelity()` (right after line 326):
```python
_SRC_BK_EXTRACT_RE = re.compile(r"【([^】]*)】")
_TGT_BK_EXTRACT_RE = re.compile(r"\[([^\]]*)\]")


def describe_author_note_fidelity_issues(
    raw: str, vi: str, *, chapter_id: int
) -> tuple[list[str], str]:
    """Return fidelity error codes plus actionable Vietnamese repair guidance."""
    from dich_truyen_agent.text_norm import EAST_ASIAN_SCRIPT_RE

    errors: list[str] = []
    tips: list[str] = []
    raw_lines = [
        ln.strip()
        for ln in dedup_leading_chapter_headers(raw or "").splitlines()
        if ln.strip()
    ]
    vi_lines = (vi or "").splitlines()
    vi_first = vi_lines[0].strip() if vi_lines else ""
    if not re.match(
        rf"^#\s*(?:Chương|Chuong)\s+{chapter_id}:\s+\S+",
        vi_first,
        flags=re.IGNORECASE,
    ) or EAST_ASIAN_SCRIPT_RE.search(vi_first):
        errors.append("missing_note_header")
        tips.append(
            f"Dòng 1 BẮT BUỘC ghi `# Chương {chapter_id}: <Tiêu đề dịch tiếng Việt đầy đủ>`, không sót chữ Hán."
        )

    raw_body = "\n".join(raw_lines[1:]) if len(raw_lines) > 1 else ""
    vi_body = "\n".join(vi_lines[1:]).strip()
    raw_norm = _CLOCK_ZERO_MIN_RE.sub(r"\1", raw_body)
    vi_norm = _CLOCK_ZERO_MIN_RE.sub(r"\1", vi_body)
    raw_nums = {n.replace(",", ".") for n in _NOTE_NUM_RE.findall(raw_norm)}
    vi_nums = {n.replace(",", ".") for n in _NOTE_NUM_RE.findall(vi_norm)}
    missing_nums = sorted(raw_nums - vi_nums)
    if missing_nums:
        errors.append("missing_note_numbers")
        tips.append(
            "Bảo toàn NGUYÊN VẸN các con số đang bị thiếu sau trong phần thân: "
            + ", ".join(missing_nums)
            + "."
        )

    raw_body_cjk = count_cjk_chars(raw_body)
    if raw_body_cjk > 0 and len(vi_body) < max(12, raw_body_cjk):
        errors.append("truncated_note_body")
        tips.append("Dịch ĐẦY ĐỦ từng câu trong thông báo, không tóm tắt hay bỏ đoạn.")
    return errors, " ".join(tips)


def find_bracket_fidelity_bad_lines(
    raw_span: str, vi_text: str
) -> list[dict[str, Any]]:
    """Identify 1-indexed lines with residual 【…】, missing […], or dropped bracket numbers."""
    from collections import Counter

    src_bks = _SRC_BK_EXTRACT_RE.findall(raw_span or "")
    if not src_bks:
        return []
    vi_lines = (vi_text or "").splitlines()
    if not vi_lines:
        return []

    bad: list[dict[str, Any]] = []
    seen_lines: set[int] = set()
    for idx, line in enumerate(vi_lines, start=1):
        if "【" in line or "】" in line:
            bad.append(
                {
                    "line": idx,
                    "reason": "residual_cjk_bracket: đổi toàn bộ cặp `【…】` thành `[…]`",
                    "text": line.strip(),
                }
            )
            seen_lines.add(idx)

    tgt_bks = _TGT_BK_EXTRACT_RE.findall(vi_text or "")
    src_nums = Counter(
        n.replace(",", ".")
        for bk in src_bks
        for n in _NOTE_NUM_RE.findall(_CLOCK_ZERO_MIN_RE.sub(r"\1", bk))
    )
    tgt_nums = Counter(
        n.replace(",", ".")
        for bk in tgt_bks
        for n in _NOTE_NUM_RE.findall(_CLOCK_ZERO_MIN_RE.sub(r"\1", bk))
    )
    missing_num_counter = src_nums - tgt_nums
    missing_nums = sorted(missing_num_counter.elements())
    missing_count = len(src_bks) - len(tgt_bks)

    if missing_count > 0 or missing_nums:
        reasons: list[str] = []
        if missing_count > 0:
            reasons.append(
                f"thiếu {missing_count} cặp ngoặc `[…]` (nguồn có {len(src_bks)} cặp `【…】`, bản dịch có {len(tgt_bks)} cặp `[…]`)"
            )
        if missing_nums:
            reasons.append(
                "thiếu con số bên trong `[…]`: " + ", ".join(missing_nums)
            )
        reason_str = "bracket_fidelity: " + "; ".join(reasons)
        candidate_idxs = [
            idx
            for idx, line in enumerate(vi_lines, start=1)
            if any(ch in line for ch in ("[", "]", "【", "】"))
        ]
        if not candidate_idxs:
            last_nonempty = max(
                (i for i, ln in enumerate(vi_lines, start=1) if ln.strip()),
                default=len(vi_lines),
            )
            candidate_idxs = [last_nonempty]
        for idx in candidate_idxs:
            if idx not in seen_lines:
                bad.append(
                    {
                        "line": idx,
                        "reason": reason_str,
                        "text": vi_lines[idx - 1].strip(),
                    }
                )
                seen_lines.add(idx)
    return bad
```

- [ ] **Step 4: Wire bracket bad lines and 1-turn local `author_note` retry in `src/dich_truyen_agent/orchestrator/hybrid.py`**

1. Import `describe_author_note_fidelity_issues` and `find_bracket_fidelity_bad_lines` from `.easy_prompt`.
2. Right before `has_bad = 0 < len(bad_lines) <= MAX_SURGICAL_BAD_LINES` (around line 1585):
```python
            if not is_note:
                existing_bad_lines = {int(b.get("line", -1)) for b in bad_lines}
                for bk_bad in find_bracket_fidelity_bad_lines(chunk_raw, text):
                    if bk_bad["line"] not in existing_bad_lines:
                        bad_lines.append(bk_bad)
                        existing_bad_lines.add(bk_bad["line"])
```
3. Replace the immediate escalation block at `if is_note and not is_chunked:` (around line 1636):
```python
            if is_note and not is_chunked:
                note_errs, note_guidance = describe_author_note_fidelity_issues(
                    chunk_raw, text, chapter_id=cid
                )
                if note_errs:
                    self.hs["local_surgical_repairs"]["attempted"] += 1
                    retry_prompt_raw = (
                        f"{chunk_raw}\n\n"
                        f"[YÊU CẦU SỬA LỖI BẮT BUỘC — KHÔNG DỊCH DÒNG NÀY]: {note_guidance}"
                    )
                    rep_note_out, stop = self._call_local_with_crash_breaker(
                        lambda rt=retry_prompt_raw: self.llama_runner.translate_text(
                            chapter_id=cid,
                            style_data=style_data,
                            glossary_context_text=_format_local_glossary_compact(
                                ctx_chunk
                            ),
                            prev_tail_text="",
                            raw_text=rt,
                        )
                    )
                    if stop is not None:
                        return [], ch_repaired, ch_warnings, False, stop
                    self._record_local_invocation(
                        chapter_id=cid, subphase="local_repair", res=rep_note_out
                    )
                    cand_text = self._postprocess_chunk_text(
                        rep_note_out.content,
                        chapter_id=cid,
                        is_continuation=False,
                        ctx=ctx_chunk,
                        raw_text=chunk_raw,
                    )
                    cand_errs, _ = describe_author_note_fidelity_issues(
                        chunk_raw, cand_text, chapter_id=cid
                    )
                    cand_ver = verify_chunk_translation(
                        chunk_raw,
                        cand_text,
                        ctx_chunk,
                        is_continuation=False,
                        style_tone=style_tone,
                        chapter_id=cid,
                    )
                    if (
                        not cand_errs
                        and cand_ver.length_ratio_ok
                        and cand_ver.cjk_char_count == 0
                    ):
                        text = cand_text
                        ver = cand_ver
                        self.hs["local_surgical_repairs"]["succeeded"] += 1
                        self.hs["local_chunks"]["repaired"] += 1
                        ch_repaired += 1
                    else:
                        logging.getLogger(__name__).warning(
                            "Author note fidelity check failed for chapter %s after local retry; escalating: %s",
                            cid,
                            cand_errs or note_errs,
                        )
                        return [], ch_repaired, ch_warnings, True, None
```

- [ ] **Step 5: Add unit tests in `tests/test_hybrid_orchestrator.py` and verify pass**

Add two focused tests in `tests/test_hybrid_orchestrator.py`:
- `test_author_note_local_retry_fixes_missing_number_without_escalation`: draft omits `"90"` on call 1; local retry call 2 includes `"90"` and `"# Chương 1: Thông báo"` → promoted locally with `0` cloud escalation.
- `test_author_note_persistent_failure_escalates_after_one_local_retry`: both local draft and local retry omit `"90"` → escalates to `agy` after exactly 1 local retry.
- `test_bracket_fidelity_mismatch_triggers_local_repair_lines`: raw has `【灵石+50】`, local draft drops `50` → `repair_lines` is invoked with `"50"` in `bad_lines[0]["reason"]`.

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest -q tests/test_easy_prompt.py tests/test_hybrid_orchestrator.py -k "author_note or bracket_fidelity or describe_author_note or find_bracket_fidelity"
```
Expected: ALL PASS.

- [ ] **Step 6: Commit**

```powershell
git add src/dich_truyen_agent/orchestrator/easy_prompt.py src/dich_truyen_agent/orchestrator/hybrid.py tests/test_easy_prompt.py tests/test_hybrid_orchestrator.py
git commit -m "feat(v2.13.1): add local 1-turn author_note retry and deterministic bracket repair hints"
```

---

### Task 2: 2-Chapter Genre-Aware `final_qa`, Per-Line Patch Salvage & Pass-2 Outlier Polish (`final_qa.py`)

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/final_qa.py`
- Create: `tests/test_v2131_streaming_and_outlier_qa.py`

- [ ] **Step 1: Write failing tests in `tests/test_v2131_streaming_and_outlier_qa.py`**

```python
from __future__ import annotations

from pathlib import Path
from typing import Any

from dich_truyen_agent.orchestrator.final_qa import (
    DEFAULT_QA_BATCH_MAX_CHAPTERS,
    DEFAULT_QA_BATCH_MAX_CJK,
    DEFAULT_QA_BATCH_PAIR_MAX_CJK,
    audit_easy_batch_in_memory,
    batch_easy_chapters_for_qa,
    validate_bilingual_patch_with_meta,
)


def test_defaults_use_two_chapter_batches_and_enforce_checked_last_region():
    assert DEFAULT_QA_BATCH_MAX_CHAPTERS == 2
    assert DEFAULT_QA_BATCH_MAX_CJK == DEFAULT_QA_BATCH_PAIR_MAX_CJK
    chs = [{"chapter_id": i, "cjk": 2000, "is_note": False} for i in range(1, 6)]
    batches = batch_easy_chapters_for_qa(chs)
    assert [[c["chapter_id"] for c in b] for b in batches] == [[1, 2], [3, 4], [5]]


def test_validate_bilingual_patch_with_meta_salvages_valid_lines_and_prevents_bracket_regression():
    raw = "他看到【灵石+50】与【经验+10】。\n林青点头。"
    base_vi = "# Chương 1: Mở\n\nHắn thấy [Linh thạch +50] và [Kinh nghiệm].\nLâm Thanh lắc đầu."
    # Line 3 adds CJK (dropped), line 4 is valid (kept despite pre-existing missing '10' in line 3)
    patched, dropped = validate_bilingual_patch_with_meta(
        raw,
        base_vi,
        [
            {"line": 3, "text": "Hắn thấy [灵石+50] và [Kinh nghiệm +10]."},
            {"line": 4, "text": "Lâm Thanh gật đầu."},
        ],
        tone="archaic",
        rejected_aliases={"anh ta"},
    )
    assert dropped == 1
    assert patched is not None
    assert "Lâm Thanh gật đầu." in patched
    assert "Linh thạch +50" in patched


def test_audit_easy_batch_in_memory_genre_prompt_2ch_retry_and_outlier_pass2():
    prompts: list[tuple[str, str]] = []

    def fake_agy(prompt: str, *, model: str, phase: str) -> dict[str, Any]:
        prompts.append((phase, prompt))
        if phase.startswith("final_qa_retry_"):
            return {
                "status": "ok",
                "duration_seconds": 1.0,
                "usage": {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 20},
                "result": {
                    "chapters": {
                        "2": {
                            "checked_last_region": "r1",
                            "defects": [
                                {"code": "major_mistranslation", "line": 3, "source_ids": ["s1"]},
                                {"code": "role_reversal", "line": 3, "source_ids": ["s1"]},
                                {"code": "number_unit_error", "line": 3, "source_ids": ["s1"]},
                            ],
                            "patches": [{"line": 3, "text": "Hắn cầm 3 khẩu súng."}],
                        }
                    }
                },
            }
        if phase.startswith("final_qa_outlier_polish_"):
            return {
                "status": "ok",
                "duration_seconds": 1.0,
                "usage": {"input_tokens": 80, "cache_read_tokens": 0, "output_tokens": 20},
                "result": {
                    "chapters": {
                        "2": {
                            "checked_last_region": "r1",
                            "defects": [],
                            "patches": [{"line": 3, "text": "Hắn cầm đúng 3 khẩu súng trường."}],
                        }
                    }
                },
            }
        # Batch Pass 1: ch 1 clean, ch 2 missing checked_last_region -> triggers 2-ch retry + Pass 2 outlier
        return {
            "status": "ok",
            "duration_seconds": 1.0,
            "usage": {"input_tokens": 200, "cache_read_tokens": 0, "output_tokens": 40},
            "result": {
                "chapters": {
                    "1": {"checked_last_region": "r1", "defects": [], "patches": []},
                    "2": {"checked_last_region": "r0", "defects": [], "patches": []},
                }
            },
        }

    batch = [
        {"chapter_id": 1, "raw": "林青走。", "vi": "# Chương 1: Đi\n\nLâm Thanh đi.", "cjk": 3, "is_note": False},
        {"chapter_id": 2, "raw": "他拿3把步枪。", "vi": "# Chương 2: Súng\n\nHắn cầm súng.", "cjk": 7, "is_note": False},
    ]
    res = audit_easy_batch_in_memory(
        batch,
        gloss_excerpt="",
        rejected_aliases=set(),
        style_name="mat_the",
        tone="modern",
        agy_batch_call=fake_agy,
        model="gemini-4-neon-medium",
        batch_id=1,
    )
    assert res["status"] == "ok"
    assert "mạt thế" in prompts[0][1].lower()
    assert "tiên hiệp" not in prompts[0][1].lower()
    assert "夫人者" not in prompts[0][1]
    assert res["patched_texts"][2].endswith("Hắn cầm đúng 3 khẩu súng trường.")
    assert 1 in res["audited_cids"] and 2 in res["audited_cids"]
    phases = [p for p, _ in prompts]
    assert "final_qa_retry_2" in phases
    assert "final_qa_outlier_polish_2" in phases
    assert "final_qa_outlier_polish_1" not in phases
```

- [ ] **Step 2: Run test to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest -q tests/test_v2131_streaming_and_outlier_qa.py
```
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement Task 2 changes in `src/dich_truyen_agent/orchestrator/final_qa.py`**

1. Set defaults:
```python
DEFAULT_QA_BATCH_MAX_CHAPTERS = 2
DEFAULT_QA_BATCH_PAIR_MAX_CJK = 6_800
DEFAULT_QA_BATCH_TRIPLE_MAX_CJK = 7_500
DEFAULT_QA_BATCH_MAX_CJK = DEFAULT_QA_BATCH_PAIR_MAX_CJK
DEFAULT_QA_MAX_WORKERS = 5
```
2. Add `_GENRE_LABELS` and `_genre_label_for_style(style_name: str, tone: str) -> str` + `_CLOCK_ZERO_MIN_RE = re.compile(r"(?<!\d)(\d{1,2})[:：]00(?!\d)")`:
```python
_GENRE_LABELS: dict[str, str] = {
    "tien_hiep": "tiểu thuyết tiên hiệp / cổ trang",
    "mat_the": "tiểu thuyết mạt thế / sinh tồn",
    "do_thi": "tiểu thuyết đô thị hiện đại",
}


def _genre_label_for_style(style_name: str, tone: str) -> str:
    key = str(style_name or "").strip().lower()
    if key in _GENRE_LABELS:
        return _GENRE_LABELS[key]
    if str(tone or "").strip().lower() == "archaic":
        return "tiểu thuyết cổ trang"
    return "tiểu thuyết Trung–Việt"
```
3. Add `validate_bilingual_patch_with_meta(...)` implementing per-line salvage and non-regressing bracket multiset validation, and make `validate_bilingual_patch(...)` delegate to it:
```python
def _bracket_num_counter(bks: list[str]) -> Counter[str]:
    return Counter(
        n.replace(",", ".")
        for bk in bks
        for n in _NUM_RE.findall(_CLOCK_ZERO_MIN_RE.sub(r"\1", bk))
    )


def _has_bracket_deficit(raw: str, vi: str) -> bool:
    src_bks = _SRC_BK_RE.findall(raw or "")
    if not src_bks:
        return False
    tgt_bks = _TGT_BK_RE.findall(vi or "")
    if len(tgt_bks) < len(src_bks):
        return True
    if any(not b.strip() for b in tgt_bks):
        return True
    return sum((_bracket_num_counter(src_bks) - _bracket_num_counter(tgt_bks)).values()) > 0


def validate_bilingual_patch_with_meta(
    raw: str,
    base_vi: str,
    patches: list[dict[str, Any]],
    *,
    tone: str = "",
    rejected_aliases: set[str] | None = None,
) -> tuple[str | None, int]:
    """Apply valid 1-indexed line patches (per-line salvage) with non-regressing bracket checks."""
    if not patches:
        return None, 0
    base_lines = base_vi.splitlines()
    is_archaic = str(tone or "").strip().lower() == "archaic"
    patch_map: dict[int, str] = {}
    dropped = 0

    for item in patches:
        if not isinstance(item, dict):
            dropped += 1
            continue
        ln = item.get("line")
        txt = item.get("text")
        if (
            not isinstance(ln, int)
            or isinstance(ln, bool)
            or not (1 <= ln <= len(base_lines))
            or not isinstance(txt, str)
            or not txt.strip()
            or "\n" in txt
            or "\r" in txt
        ):
            dropped += 1
            continue
        norm_txt = normalize_cjk_punctuation(txt.strip())
        if EAST_ASIAN_SCRIPT_RE.search(norm_txt):
            dropped += 1
            continue
        orig_ln = base_lines[ln - 1]
        if rejected_aliases and any(
            alias and alias in norm_txt and alias not in orig_ln
            for alias in rejected_aliases
        ):
            dropped += 1
            continue
        if is_archaic and _find_archaic_modern_pronoun_hits(norm_txt):
            dropped += 1
            continue
        patch_map[ln] = norm_txt

    if not patch_map:
        return None, dropped

    allowed = set(patch_map)
    patched_lines, intact = _apply_line_patch(base_lines, patch_map, allowed)
    if not intact:
        return None, dropped + len(patch_map)

    trailing_nl = "\n" if base_vi.endswith("\n") else ""
    candidate = "\n".join(patched_lines) + trailing_nl

    # Non-regression chapter-level bracket check (never drops clean fixes for unrelated pre-existing defects)
    src_bks = _SRC_BK_RE.findall(raw or "")
    if src_bks:
        before_bks = _TGT_BK_RE.findall(base_vi)
        after_bks = _TGT_BK_RE.findall(candidate)
        if len(after_bks) < min(len(src_bks), len(before_bks)):
            return None, dropped + len(patch_map)
        before_empty = sum(1 for b in before_bks if not b.strip())
        after_empty = sum(1 for b in after_bks if not b.strip())
        if after_empty > before_empty:
            return None, dropped + len(patch_map)
        src_nums = _bracket_num_counter(src_bks)
        before_missing = sum((src_nums - _bracket_num_counter(before_bks)).values())
        after_missing = sum((src_nums - _bracket_num_counter(after_bks)).values())
        if after_missing > before_missing:
            return None, dropped + len(patch_map)

    return (candidate if candidate != base_vi else None), dropped


def validate_bilingual_patch(
    raw: str,
    base_vi: str,
    patches: list[dict[str, Any]],
    *,
    tone: str = "",
    rejected_aliases: set[str] | None = None,
) -> str | None:
    """Backward-compatible wrapper returning only the patched text or None."""
    patched, _dropped = validate_bilingual_patch_with_meta(
        raw,
        base_vi,
        patches,
        tone=tone,
        rejected_aliases=rejected_aliases,
    )
    return patched
```
4. Add `_is_outlier_chapter(...)`, `_build_bilingual_qa_prompt(...)`, and pure-RAM `audit_easy_batch_in_memory(...)` (zero disk I/O):
   - Enforce `checked_last_region` check for `len(batch) >= 2`.
   - Use `_genre_label_for_style(style_name, tone)` and include archaic particle (`夫...`) / `<archaic_pronoun_fixes_required>` / `<archaic_diction_hints>` ONLY when `is_archaic`.
   - Mark chapter `cid` as outlier when:
     - `len(defects) >= 3`, OR
     - any defect has `code == "bracket_payload_error"` OR `_has_bracket_deficit(ch["raw"], cur_vi)`, OR
     - `dropped_count > 0` OR (`bool(raw_patches)` and `validated is None`).
   - Run Pass-2 single-chapter polish (`phase=f"final_qa_outlier_polish_{cid}"`, `subphase="final_qa_outlier_polish"`) on outlier chapters using the post-Pass-1 text, applying validated patches via `validate_bilingual_patch_with_meta`.
   - Return dict `{status, error_code, patched_texts, audited_cids, clean_or_repaired_cids, rejected_patch_chapters, invocations, usage, duration_seconds}`.
5. Refactor `run_batched_bilingual_qa(...)` to load `style_name` and `tone` from `style.yaml`, call `audit_easy_batch_in_memory(...)` across `ThreadPoolExecutor(max_workers=worker_count)`, record invocations into `tracer`, commit `replacements` via `begin_revision`/`commit_revision`, and run the existing archaic modern-pronoun follow-up pass.

- [ ] **Step 4: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest -q tests/test_v2131_streaming_and_outlier_qa.py tests/test_final_qa.py
```
Expected: ALL PASS (if `tests/test_final_qa.py` has any assertion expecting `DEFAULT_QA_BATCH_MAX_CHAPTERS == 3`, update that assertion only after checking it).

- [ ] **Step 5: Commit**

```powershell
git add src/dich_truyen_agent/orchestrator/final_qa.py tests/test_v2131_streaming_and_outlier_qa.py
git commit -m "feat(v2.13.1): switch final_qa to 2-ch genre-aware batches, per-line salvage, and outlier pass-2"
```

---

### Task 3: Single-Writer Streaming QA (`streaming_qa.py` + `hybrid.py` + `graph.py`)

**Files:**
- Create: `src/dich_truyen_agent/orchestrator/streaming_qa.py`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid.py`
- Modify: `src/dich_truyen_agent/orchestrator/graph.py`
- Test: `tests/test_v2131_streaming_and_outlier_qa.py`

- [ ] **Step 1: Write failing tests in `tests/test_v2131_streaming_and_outlier_qa.py`**

Append tests verifying:
1. `should_enable_streaming_qa(...)` returns `False` when `stop_after="translate"` and `True` when `is_easy_managed=True`, `qa_repair="auto"`, `stop_after="qa"`, and `agy_runner` has `open_translation_session`.
2. `StreamingEasyQACoordinator` writes `pre_qa_snapshots/ch-0001.txt` & `ch-0002.txt` before QA, runs `audit_easy_batch_in_memory(...)` on background worker (never calling `begin_revision` from worker thread), commits revision on main thread in `finish_and_drain()`, stamps `qa_audited_sha256` in `easy-provenance.json`, and returns `0` duplicate cloud calls when `qa_node` runs afterward.
3. When background `agy_batch_call` returns `{"status": "quota_wait_5h", "error_code": "quota_5h"}`, coordinator sets `quota_stop`, stops submitting new batches, commits already-completed batches, and leaves unaudited chapters without `qa_audited_sha256`.

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest -q tests/test_v2131_streaming_and_outlier_qa.py -k "streaming"
```
Expected: FAIL (`ModuleNotFoundError: No module named 'dich_truyen_agent.orchestrator.streaming_qa'`).

- [ ] **Step 3: Implement `src/dich_truyen_agent/orchestrator/streaming_qa.py`**

Implement:
- `PRE_QA_SNAPSHOTS_DIRNAME = "pre_qa_snapshots"`
- `should_enable_streaming_qa(config: Any, *, is_easy_managed: bool, agy_runner: Any) -> bool`
- `save_pre_qa_snapshot(run_dir: Path, chapter_id: int, text: str) -> Path` (atomic write, skips overwrite if file already exists)
- `@dataclass class InMemoryQABatchResult`: `batch_id`, `cids`, `expected_sha256`, `status`, `error_code`, `patched_texts`, `audited_cids`, `clean_or_repaired_cids`, `invocations`
- `class StreamingEasyQACoordinator`:
  - `__init__(workspace_root, run_dir, store, scope_digest, epoch, agy_batch_call, model, style_name, tone, tracer=None, max_workers=2, max_chapters=DEFAULT_QA_BATCH_MAX_CHAPTERS, max_cjk=DEFAULT_QA_BATCH_MAX_CJK)`
  - `enqueue_chapter(chapter_id, raw, vi, promoted_sha256, cjk, revision, gloss_excerpt, rejected_aliases, is_note=False)` — saves `pre_qa_snapshots/ch-<cid:04d>.txt`; skips QA submission for `is_note=True` or when `quota_stop` is set; flushes a batch immediately when `len(pending) >= max_chapters` or `cur_cjk + next_cjk > max_cjk`.
  - `_submit_pending()` — submits pure-RAM `audit_easy_batch_in_memory(...)` task into `ThreadPoolExecutor(max_workers=2)` (never touches workspace files, provenance, or tracer).
  - `commit_ready_batches()` — drains `completed_queue` non-blockingly on main thread, calls `tracer.record_invocation(...)`, verifies `sha256_file(tf) == expected_sha256[cid]` before `begin_revision` / `commit_revision`, stamps `qa_audited_sha256` in `reports/easy-provenance.json`, and calls `store.resolve_findings(...)`.
  - `finish_and_drain() -> dict[str, Any]` — if `quota_stop` is None, flushes final pending tail batch; waits for in-flight futures; calls `commit_ready_batches()`; shuts down executor (`cancel_futures=bool(quota_stop)`); returns `{status, error_code, revisions, audited_cids}`.
  - `has_quota_stop() -> dict[str, Any] | None`.

- [ ] **Step 4: Wire `StreamingEasyQACoordinator` into `hybrid.py` and `graph.py`**

- In `HybridTranslationPipeline.__init__`, add optional `streaming_qa_coordinator: Any = None`.
- After promoting an `easy` chapter and writing `easy-provenance.json` (around line 2965 in `hybrid.py`):
  - If `self.streaming_qa_coordinator is not None`: call `enqueue_chapter(...)` (passing `_load_glossary_summary(self.workspace_root, raw_text)` output) and `commit_ready_batches()`.
  - If `has_quota_stop()` is set, return `{status, error_code, phase="translate", error_message="Streaming QA paused on quota"}` cleanly after finishing the active chapter.
- At the end of `run_translation_loop()`, if `self.streaming_qa_coordinator is not None`, call `finish_and_drain()` and return `paused`/`quota_wait_5h` if `quota_stop` occurred.
- In `graph.py` (`translate_node`, around line 1529): when `should_enable_streaming_qa(effective_config, is_easy_managed=is_easy_managed, agy_runner=runner)` is `True`, construct `StreamingEasyQACoordinator` reusing the exact quota-guarded `_agy_qa_batch` closure (extract a tiny shared helper `make_agy_qa_batch_callable(...)` in `graph.py` so `translate_node` and `qa_node` do not duplicate settings JSON or quota logic).

- [ ] **Step 5: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest -q tests/test_v2131_streaming_and_outlier_qa.py tests/test_hybrid_orchestrator.py tests/test_final_qa.py
```
Expected: ALL PASS.

- [ ] **Step 6: Commit**

```powershell
git add src/dich_truyen_agent/orchestrator/streaming_qa.py src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/graph.py tests/test_v2131_streaming_and_outlier_qa.py
git commit -m "feat(v2.13.1): add single-writer in-memory StreamingEasyQACoordinator"
```

---

### Task 4: `--suite v2131` Harness, Single-Pass Pipelined `branch-easy` & Re-Calibration (`150` Excluded Chapters)

**Files:**
- Modify: `tools/hybrid_benchmark/v2120/manifest.py`
- Modify: `tools/hybrid_benchmark/v2120/workspace.py`
- Modify: `tools/hybrid_benchmark/v2120/cli.py`
- Modify: `tools/hybrid_benchmark/v2120/live_runner.py`
- Modify: `templates/calibration/v2130-gemma4-26b-qat.json`
- Modify: `src/dich_truyen_agent/orchestrator/calibration.py`
- Test: `tests/test_v2120_manifest.py`, `tests/test_v2130_acceptance_harness.py`

- [ ] **Step 1: Add `_SUITE_V2131` in `manifest.py` & allow `.tmp-bench/v2131` in `workspace.py`**

1. In `tools/hybrid_benchmark/v2120/manifest.py`:
   - `VALID_SUITES: tuple[str, ...] = ("v2120", "v2130", "v2131")`
   - Define `_SUITE_V2131` with exact verified snapshots:
     - `dev`: `gz_dev_early` (`4–8`, `pred=3`, `snap=3`), `gz_dev_long` (`670–674`, `pred=669`, `snap=640`), `gz_dev_probe` (`1450–1454`, `pred=1449`, `snap=1420`, `notes=(1453,)`)
     - `eval`: `gz_eval_v3_early` (`350–354`, `pred=349`, `snap=320`), `gz_eval_v3_mid` (`520–524`, `pred=519`, `snap=490`), `gz_eval_v3_late` (`1250–1254`, `pred=1249`, `snap=1220`)
     - `cross`: `kd_cross_v3` (`KIEM_DAO`, `20–24`, `pred=19`, `snap=1`), `mr_cross_v3` (`MO_RI`, `900–904`, `pred=899`, `snap=866`), `ss_cross_v3` (`SHU_SHI`, `1050–1054`, `pred=1049`, `snap=1020`)
     - `continuous`: `gz_continuous_40` (`GOU_ZAI`, `1100–1139`, `pred=1099`, `snap=1099`)
   - Update `suite()`, `excluded_chapters_for_book()`, and `authorize_read()` to union `_SUITE_V2120 + _SUITE_V2130 + _SUITE_V2131` (`150` excluded *Cẩu Tại* chapters, `73` *Kiếm Lai*).
2. In `tools/hybrid_benchmark/v2120/workspace.py`: add `_straight(PROJECT_ROOT / ".tmp-bench" / "v2131")` to `allowed_bases` in `check_target()`.
3. In `tools/hybrid_benchmark/v2120/live_runner.py`:
   - Treat `suite_name in ("v2130", "v2131")` as `easy_revision = "easy-v2"` with 4-draft deduplicated dev blind grading and OOD `source_review` + `4–8` probe.
   - When `suite_name == "v2131"`, run `branch-easy` in **single pass** (`start_at="translate", stop_after="qa"`), capturing `L` from `<br_e>/reports/runs/<rid>/pre_qa_snapshots/ch-<cid:04d>.txt` (verified against `easy-provenance.json[str(cid)]["promoted_sha256"]`, falling back to `translations/` when `is_note` is `True`) and `H` from `translations/`. Keep 2-pass untouched for `v2120` and `v2130`.

- [ ] **Step 2: Add failing unit tests in `tests/test_v2120_manifest.py` and `tests/test_v2130_acceptance_harness.py`**

- Assert `manifest_digest("v2120")` and `manifest_digest("v2130")` are unchanged, `manifest_digest("v2131")` is distinct, `len(excluded_chapters_for_book(GOU_ZAI)) == 150`, and `v2131` group sizes equal `{"dev": 15, "eval": 15, "cross": 15, "continuous": 40}`.
- Assert `workspace.check_target` accepts `.tmp-bench/v2131/...` and still rejects `books/...`.
- Assert `live_runner` helper extracts `L` from `pre_qa_snapshots/` matching `promoted_sha256` and `H` from `translations/`.

- [ ] **Step 3: Run offline prepare, calibrate, offline-check for `.tmp-bench/v2131` and sync bundled digest**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; $env:PYTHONPATH="$PWD\src;$PWD"
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2131 --suite v2131 prepare --books books &&
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2131 --suite v2131 calibrate --books books &&
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2131 --suite v2131 offline-check
```
Copy `.tmp-bench/v2131/calibration.json` → `templates/calibration/v2130-gemma4-26b-qat.json` and update `BUNDLED_DEFAULT_CALIBRATION_DIGEST` in `src/dich_truyen_agent/orchestrator/calibration.py` (+ any matching digest string in `ARCHITECTURE.md` / runbook).

- [ ] **Step 4: Run full 6-gate offline verification & commit**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv lock --check --offline &&
uv run ruff check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py tools/hybrid_benchmark/v2120 &&
uv run ruff format --check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py tools/hybrid_benchmark/v2120 &&
uv run python tools/sync_harness_adapters.py --check &&
uv run python tools/check_privacy_hygiene.py &&
uv run python -m pytest -q
```
Commit:
```powershell
git add tools/hybrid_benchmark/v2120/manifest.py tools/hybrid_benchmark/v2120/workspace.py tools/hybrid_benchmark/v2120/cli.py tools/hybrid_benchmark/v2120/live_runner.py templates/calibration/v2130-gemma4-26b-qat.json src/dich_truyen_agent/orchestrator/calibration.py tests/test_v2120_manifest.py tests/test_v2130_acceptance_harness.py
git commit -m "feat(bench): add v2131 streaming-QA suite, single-pass runner, and 150-ch recalibration"
```

---

### Task 5: Gate 1 (Live GPU `dev 15` + `freeze`)

- [ ] **Step 1: Verify GPU free VRAM & no stale `llama-server` (stop competing WSL Docker GPU containers if any)**
- [ ] **Step 2: Run `dev 15` (`--suite v2131 --env-file .env --reuse-baselines-from .tmp-bench/v2120 --confirm-gpu`)**
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; $env:PYTHONPATH="$PWD\src;$PWD"
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2131 --suite v2131 dev --books books --env-file .env --reuse-baselines-from .tmp-bench/v2120 --confirm-gpu
```
Confirm `loading draft model` (`mtp-gemma-4-26B-A4B-it.gguf`) in `.tmp-bench/v2131/dev/llama-server.log` and `NO_LLAMA_SERVER` after exit.
- [ ] **Step 3: Inspect numeric `dev_metrics.json`; ONLY if `passes(dev_metrics) == True`, run `freeze`**
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; $env:PYTHONPATH="$PWD\src;$PWD"
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2131 --suite v2131 freeze
```
If `passes(dev_metrics) == False`, STOP immediately and report root cause (do NOT run `freeze` or open `eval + cross`).

---

### Task 6: Gate 2 (Live GPU Fresh 30-Ch `eval + cross`) & Conditional Gate 3 (`continuous 40`)

- [ ] **Step 1: Run `eval --suite v2131 --books books --env-file .env --confirm-gpu`**
Verify `NO_LLAMA_SERVER` and inspect `router_decisions.json`, `group_metrics.json`, and `release_decision(gm)`.
- [ ] **Step 2: Hard Unsealing Gate:**
  - If `main_45_pass == False`: **STOP** (keep `1100–1139` sealed; skip Step 3 and default promotion in Task 7).
  - If `main_45_pass == True`: run `continuous --suite v2131 --books books --env-file .env --confirm-gpu`, verify `NO_LLAMA_SERVER`, and run `report` + inspect content-free `easy_monitor` events (`ch. 1119`, `ch. 1139`).

---

### Task 7: Benchmark Report & Conditional Global `2.13.0` Default Promotion

- [ ] **Step 1: Write `docs/benchmarks/2026-12-30-v2131-streaming-qa-acceptance.md`** (content-free, privacy-clean, exact digests, router decisions, per-group metrics, streaming overlap telemetry, `release_decision`, and honest verdict).
- [ ] **Step 2: ONLY IF `full_acceptance == True`:**
  - Set `DEFAULT_ENGINE = "auto"` and `DEFAULT_QUALITY_PROFILE = "easy"` in `src/dich_truyen_agent/orchestrator/models.py` (keeping legacy `--resume` pinning to `"agy"` / `"legacy-v2112"` when omitted).
  - Bump version to `2.13.0` in `pyproject.toml` and `src/dich_truyen_agent/__init__.py`, run `uv lock --offline`, update `ARCHITECTURE.md`, `.harness/source/guides/shared-main-agent.md`, `docs/runbooks/v212-easy-hybrid-and-auto-operations.md`, run `uv run python tools/sync_harness_adapters.py`, and update default-sensitive unit tests.
- [ ] **Step 3: Run full 6-gate offline verification and commit cleanly on `main`.**
