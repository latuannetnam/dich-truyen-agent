# v2.13-core (`easy-v2` & Autonomous Auto-Routing) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement Chặng 1 (`v2.13-core`) from `docs/superpowers/specs/2026-12-30-v2130-core-easy-v2-and-auto-routing-design.md` (`4656a99`): `easy-v2` identity with `easy-v1` backward compatibility, `v2130-features-v1` anchor-only OOD gate (`cross_reads = 0`), bundled default `templates/calibration/v2130-gemma4-26b-qat.json`, local runtime preflight pause (`exit_code = 2`) with 3-part Vietnamese remediation and `.env` reload on `--resume`, archaic prompt cleanup + soft `<archaic_diction_hints>` + foreign `·` glossary locking + `author_note` fidelity check, and balanced 3-chapter parallel `final_qa` with `checked_last_region` verification and `UltraQuotaGuard` fix.

**Architecture:** All changes preserve backward compatibility with `--engine agy` (unchanged global default), `--hybrid-quality-profile legacy`, and existing `easy-v1` workspaces (`books/long-tang-clean-60`). Work MUST happen inside an isolated git worktree (`.worktrees/v2130-core`), NEVER modifying `books/*` and NEVER reading or unsealing `gou-zai-chu-sheng-mo-men-dang-ren-cai` chapters `1100–1139` in `.tmp-bench/v2120`.

**Tech Stack:** Python 3.13, `uv`, Pydantic v2, `jieba`, `httpx`, `pytest`, `ruff`, LangGraph, SQLite WAL, `tools/sync_harness_adapters.py`, `tools/check_privacy_hygiene.py`.

**Shell prefix (all commands on Windows PowerShell):**
```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
```

---

## File Structure Map

| File | Responsibility |
| --- | --- |
| `src/dich_truyen_agent/orchestrator/models.py` | Update `QUALITY_REVISIONS["easy"] = "easy-v2"`, add `SUPPORTED_EASY_REVISIONS`, preserve pinned `easy-v1` on `resume=True`. |
| `src/dich_truyen_agent/qa_queue.py` | Accept `SUPPORTED_EASY_REVISIONS` in `build_queue()`. |
| `src/dich_truyen_agent/orchestrator/difficulty_features.py` | Bump `FEATURE_VERSION = "v2130-features-v1"`, extract `transliteration_dots_per_1k` and `foreign_entities_per_1k`, expand `_NOTICE_TITLE_RE` / `_NOTICE_BODY_RE`. |
| `src/dich_truyen_agent/orchestrator/difficulty.py` | Add `SUPPORTED_FEATURE_VERSIONS`, fit anchor-only `ood_thresholds`, apply OOD `easy -> uncertain` gate in `classify()`. |
| `templates/calibration/v2130-gemma4-26b-qat.json` | Newly calibrated bundled default artifact (`cross_reads = 0`, `v2130-features-v1`). |
| `src/dich_truyen_agent/orchestrator/calibration.py` | Add `BUNDLED_DEFAULT_CALIBRATION_RELPATH`, `BUNDLED_DEFAULT_CALIBRATION_DIGEST`, and `resolve_auto_calibration()`. |
| `src/dich_truyen_agent/orchestrator/runners/llama_server.py` | Add `format_local_runtime_remediation()` and `check_local_runtime_readiness()`; add archaic diction craft bullet; add `·` transliteration note in `extract_glossary_local()`. |
| `src/dich_truyen_agent/orchestrator/book_router.py` | Call `resolve_auto_calibration()` in production `auto` branch; run `check_local_runtime_readiness()` before probe `mgr.start()`; propagate `error_code` and `error_message` on paused probe results. |
| `src/dich_truyen_agent/orchestrator/orchestrator.py` | Reload local runtime / calibration fields from `.env` on `--resume` when `status == "paused"` and `error_code` is `local_runtime_remediation_required` or `calibration_remediation_required`. |
| `templates/styles/tien_hiep.yaml` | Remove contradictory `"ông ta"` guideline and `"khai mạc"` few-shot example. |
| `.harness/source/agents/translator.md` | Replace `"ông ta"` example with `"ông ấy"`, then sync all generated adapters. |
| `src/dich_truyen_agent/qa.py` | Add soft `_find_archaic_diction_hints(vi_text)` (ignores `[...]`, never emits `QAFinding`). |
| `src/dich_truyen_agent/orchestrator/easy_prompt.py` | Lock `·`/`・`/`•` glossary terms as `required`, retain matching glossary entries when `is_note=True`, add `verify_author_note_fidelity()`. |
| `src/dich_truyen_agent/orchestrator/hybrid_glossary.py` | Extract `nrt`/`nrfg` and `_TRANSLIT_TERM_RE` middle-dot foreign compounds as glossary candidates. |
| `src/dich_truyen_agent/orchestrator/hybrid.py` | Write effective `hybrid_quality_revision` to `easy-provenance.json`, run `check_local_runtime_readiness()` in `_ensure_llama_started()`, run `verify_author_note_fidelity()` on `is_note=True` before promote. |
| `src/dich_truyen_agent/orchestrator/final_qa.py` | Balanced 3-ch/2-ch batching with anti-orphan tail rebalancing, `max_workers=5`, `_format_interleaved_bilingual_with_last_region()`, `checked_last_region` 3-ch retry recovery, soft `<archaic_diction_hints>` injection for `easy-v2`. |
| `src/dich_truyen_agent/orchestrator/graph.py` | Accept `SUPPORTED_EASY_REVISIONS` in `qa_node`, pass `chapter_revisions` to `run_batched_bilingual_qa()`, replace `active_quota_guard.check` with `_check_quota()`. |
| `ARCHITECTURE.md`, `.harness/source/guides/shared-main-agent.md`, `docs/runbooks/v212-easy-hybrid-and-auto-operations.md` | Document `easy-v2`, bundled `v2130` calibration + OOD gate, remediation pause/resume, and balanced 3-ch `final_qa`. |
| `tests/test_orchestrator_policy_resume.py`, `tests/test_qa_queue.py`, `tests/test_auto_orchestration.py`, `tests/test_difficulty_features.py`, `tests/test_difficulty.py`, `tests/test_v2120_calibration.py`, `tests/test_local_runtime_preflight.py`, `tests/test_easy_prompt.py`, `tests/test_qa.py`, `tests/test_hybrid_glossary.py`, `tests/test_final_qa.py` | Automated offline unit and integration tests for Tasks 1–6. |

---

### Task 1: `easy-v2` Revision Identity & `easy-v1` Backward Compatibility

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/models.py:40-175`
- Modify: `src/dich_truyen_agent/qa_queue.py:98-115`
- Modify: `src/dich_truyen_agent/orchestrator/graph.py:2590-2610`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid.py:2895-2906`
- Test: `tests/test_orchestrator_policy_resume.py`, `tests/test_qa_queue.py`, `tests/test_auto_orchestration.py`

- [ ] **Step 1: Update assertions and add backward-compatibility tests**

In `tests/test_orchestrator_policy_resume.py`:
- Update lines 220 and 300 from `"easy-v1"` to `"easy-v2"`.
- Append this test function to `tests/test_orchestrator_policy_resume.py`:

```python
def test_resume_preserves_pinned_easy_v1_revision() -> None:
    from dich_truyen_agent.orchestrator.models import (
        SUPPORTED_EASY_REVISIONS,
        resolve_easy_policy,
        resolve_quality_policy,
    )

    assert SUPPORTED_EASY_REVISIONS == frozenset({"easy-v1", "easy-v2"})

    saved_v1 = {
        "engine": "auto",
        "requested_engine": "auto",
        "hybrid_quality_profile": "easy",
        "hybrid_quality_revision": "easy-v1",
        "qa_mode": "selective",
        "qa_repair": "auto",
    }
    resumed = resolve_easy_policy(saved_v1, {}, resume=True)
    assert resumed["hybrid_quality_revision"] == "easy-v1"

    q_res = resolve_quality_policy(saved_v1, {})
    assert q_res["hybrid_quality_revision"] == "easy-v1"

    fresh = resolve_easy_policy({}, {"engine": "auto"}, resume=False)
    assert fresh["hybrid_quality_revision"] == "easy-v2"

    upgraded = resolve_easy_policy(
        saved_v1, {"hybrid_quality_profile": "easy"}, resume=True
    )
    assert upgraded["hybrid_quality_revision"] == "easy-v2"
```

In `tests/test_auto_orchestration.py` line 333, update:
```python
    assert hybrid_invoked[0]["revision"] == "easy-v2"
```

In `tests/test_qa_queue.py`, append:
```python
def test_build_queue_accepts_both_easy_v1_and_easy_v2() -> None:
    from dich_truyen_agent.qa_queue import build_queue

    prov = {
        "scope": [1, 2],
        "chapters": {
            1: {"revision": "easy-v1", "verified": True, "content_hash": "h1"},
            2: {"revision": "easy-v2", "verified": True, "content_hash": "h2"},
        },
    }
    findings = [
        {"chapter_id": 1, "severity": "error", "reason_code": "negation_flip", "content_hash": "h1"},
        {"chapter_id": 2, "severity": "error", "reason_code": "role_reversal", "content_hash": "h2"},
    ]
    jobs = build_queue(findings, prov, round_no=1)
    assert sorted(cid for job in jobs for cid in job["chapter_ids"]) == [1, 2]
```

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_orchestrator_policy_resume.py::test_resume_preserves_pinned_easy_v1_revision tests/test_qa_queue.py::test_build_queue_accepts_both_easy_v1_and_easy_v2 -v
```
Expected: FAIL (`ImportError: cannot import name 'SUPPORTED_EASY_REVISIONS'`).

- [ ] **Step 3: Implement minimal `easy-v2` revision & compatibility changes**

In `src/dich_truyen_agent/orchestrator/models.py`:
```python
QUALITY_REVISIONS = {
    "legacy": "legacy-v2112",
    "balanced": "balanced-v1",
    "easy": "easy-v2",
}
SUPPORTED_EASY_REVISIONS: frozenset[str] = frozenset({"easy-v1", "easy-v2"})
```

In `resolve_quality_policy(saved, overrides)` replace the revision check with:
```python
    saved_rev = saved.get("hybrid_quality_revision")
    revision = QUALITY_REVISIONS[profile]
    if key not in overrides and saved_rev is not None and saved_rev != revision:
        if profile == "easy" and saved_rev in SUPPORTED_EASY_REVISIONS:
            revision = saved_rev
        else:
            raise ValueError(
                f"Unsupported hybrid quality revision {saved_rev!r}. Select --hybrid-quality-profile legacy, balanced, or easy explicitly"
            )
```

In `resolve_easy_policy(...)` replace the saved revision validation and assignment with:
```python
    if (
        explicit_profile_override is None
        and saved_profile in QUALITY_REVISIONS
        and saved_revision != QUALITY_REVISIONS[saved_profile]
        and not (
            saved_profile == "easy" and saved_revision in SUPPORTED_EASY_REVISIONS
        )
    ):
        raise ValueError(
            f"Unsupported hybrid quality revision {saved_revision!r}. Select --hybrid-quality-profile legacy, balanced, or easy explicitly"
        )
```
and after resolving `profile`:
```python
    if (
        profile == "easy"
        and explicit_profile_override is None
        and resume
        and saved.get("hybrid_quality_revision") in SUPPORTED_EASY_REVISIONS
    ):
        revision = str(saved["hybrid_quality_revision"])
    else:
        revision = QUALITY_REVISIONS[profile]
```

In `src/dich_truyen_agent/qa_queue.py`:
```python
from dich_truyen_agent.orchestrator.models import SUPPORTED_EASY_REVISIONS
```
and replace:
```python
        # Only verified easy-v1/easy-v2 chapters are eligible for automated post-save repair.
        if meta.get("revision") not in SUPPORTED_EASY_REVISIONS or not meta.get(
            "verified", True
        ):
            continue
```

In `src/dich_truyen_agent/orchestrator/graph.py` inside `qa_node` (`easy_cids` filter):
```python
                    from dich_truyen_agent.orchestrator.models import (
                        SUPPORTED_EASY_REVISIONS,
                    )
```
(import once before the loop) and replace:
```python
                        if (
                            not isinstance(entry, dict)
                            or entry.get("revision") not in SUPPORTED_EASY_REVISIONS
                        ):
                            continue
```

In `src/dich_truyen_agent/orchestrator/hybrid.py` where `easy-provenance.json` is written:
```python
                                prov_data[str(cid)] = {
                                    "revision": str(
                                        self.config.hybrid_quality_revision or "easy-v2"
                                    ),
                                    "promoted_sha256": prom_hash,
                                    "is_note": bool(is_easy_note),
                                }
```

- [ ] **Step 4: Run affected tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_orchestrator_policy_resume.py tests/test_qa_queue.py tests/test_easy_pipeline.py tests/test_auto_orchestration.py -q
```
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/dich_truyen_agent/orchestrator/models.py src/dich_truyen_agent/qa_queue.py src/dich_truyen_agent/orchestrator/graph.py src/dich_truyen_agent/orchestrator/hybrid.py tests/test_orchestrator_policy_resume.py tests/test_qa_queue.py tests/test_auto_orchestration.py
git commit -m "feat(easy-v2): bump default easy revision to easy-v2 with easy-v1 compatibility"
```

---

### Task 2: `v2130-features-v1` OOD Feature Extraction & Anchor-Derived OOD Gate (`cross_reads = 0`)

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/difficulty_features.py`
- Modify: `src/dich_truyen_agent/orchestrator/difficulty.py`
- Test: `tests/test_difficulty_features.py`, `tests/test_difficulty.py`

- [ ] **Step 1: Write failing tests for OOD features, notice regexes, and anchor-only OOD gate**

Append to `tests/test_difficulty_features.py`:
```python
def test_v2130_extracts_transliteration_dots_and_foreign_entities():
    assert FEATURE_VERSION == "v2130-features-v1"
    ch = (
        "亚修·希斯走进学院大门，看见伊芙琳·克莱尔和奥古斯都·冯·贝尔正在交谈。"
        "亚修·希斯点头示意。"
    )
    windows = extract_windows([(1, ch)])
    feats = windows[0]["features"]
    assert feats["transliteration_dots_per_1k"] is not None
    assert feats["transliteration_dots_per_1k"] > 0.0
    assert feats["foreign_entities_per_1k"] is not None
    # Content-free contract preserved
    assert "亚修" not in json.dumps(windows, ensure_ascii=False)


def test_expanded_author_note_patterns_are_detected():
    for sample in (
        "聊聊近况\n各位书友今天卡文整理大纲，补更安排明天说一下，谢谢。",
        "完结感言\n月初和月底都感谢大家，推本新书，欠更已补完。",
    ):
        windows = extract_windows([(1, sample)])
        assert windows[0]["note_count"] == 1
        assert windows[0]["prose_count"] == 0
```

Append to `tests/test_difficulty.py`:
```python
def test_ood_thresholds_fit_from_anchors_and_route_easy_foreign_to_uncertain():
    from dich_truyen_agent.orchestrator.difficulty import (
        SUPPORTED_FEATURE_VERSIONS,
        classify,
        fit_anchors,
    )

    assert "v2120-features-v2" in SUPPORTED_FEATURE_VERSIONS
    assert "v2130-features-v1" in SUPPORTED_FEATURE_VERSIONS

    def _win(first: int, classical: float, p90: float, dots: float, foreign: float):
        return {
            "first": first,
            "last": first + 19,
            "chapter_count": 20,
            "prose_count": 20,
            "note_count": 0,
            "feature_version": "v2130-features-v1",
            "features": {
                "classical_cues_per_1k": classical,
                "p90_cjk_per_sentence": p90,
                "avg_clauses_per_sentence": 2.5 if classical < 7 else 4.0,
                "distinct_entities_per_1k": 6.0 if classical < 7 else 8.0,
                "median_cjk_per_chapter": 2000.0 if classical < 7 else 8500.0,
                "iqr_over_median": 0.1 if classical < 7 else 0.4,
                "omitted_subject_rate": 0.45 if classical < 7 else 0.55,
                "transliteration_dots_per_1k": dots,
                "foreign_entities_per_1k": foreign,
            },
        }

    easy_wins = [_win(i * 20 + 1, 5.0, 38.0, 0.02, 1.5) for i in range(4)]
    hard_wins = [_win(i * 20 + 1, 9.0, 68.0, 0.0, 0.9) for i in range(4)]
    anchors = fit_anchors(easy_wins, hard_wins)
    assert anchors["ood_thresholds"] == {
        "transliteration_dots_median": 0.35,
        "transliteration_dots_p90": 0.5,
        "foreign_entities_median": 4.5,
    }

    # Normal easy Chinese novel stays easy
    cn_easy = classify([_win(1, 5.2, 39.0, 0.01, 1.2)], anchors)
    assert cn_easy["label"] == "easy"
    assert cn_easy["ood"]["triggered"] is False

    # Western fantasy easy-score novel triggers OOD -> uncertain
    wf_dots = classify([_win(1, 4.8, 37.0, 0.55, 2.0)], anchors)
    assert wf_dots["label"] == "uncertain"
    assert wf_dots["ood"]["triggered"] is True
    assert "transliteration_dots" in wf_dots["ood"]["reasons"]
    assert "ood_transliteration" in wf_dots["reasons"]

    # High foreign entity density triggers OOD -> uncertain
    wf_ent = classify([_win(1, 4.8, 37.0, 0.0, 6.2)], anchors)
    assert wf_ent["label"] == "uncertain"
    assert wf_ent["ood"]["triggered"] is True
    assert "foreign_entities" in wf_ent["ood"]["reasons"]

    # Hard novel stays hard even with high transliteration dots
    wf_hard = classify([_win(1, 9.5, 70.0, 0.9, 8.0)], anchors)
    assert wf_hard["label"] == "hard"
```

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_difficulty_features.py tests/test_difficulty.py -v
```
Expected: FAIL (`FEATURE_VERSION` mismatch / `cannot import name 'SUPPORTED_FEATURE_VERSIONS'`).

- [ ] **Step 3: Implement `v2130-features-v1` and anchor-only OOD gate**

In `src/dich_truyen_agent/orchestrator/difficulty_features.py`:
- Update `FEATURE_VERSION = "v2130-features-v1"`.
- Update `_NOTICE_TITLE_RE` and `_NOTICE_BODY_RE`:
```python
_NOTICE_TITLE_RE = re.compile(
    r"(?:请假|通知|公告|感言|说明|单章|更新|致歉|求票|求订阅|作者有话说|番外说明|停更|加更|推书|祝大家|聊聊|汇报|说一下|推本|完结感言|补更|欠更|卡文|整理大纲)"
)
_NOTICE_BODY_RE = re.compile(
    r"(?:请假|今天.*更新|明日.*更新|上架感言|完结感言|推荐票|月票|求订阅|感谢.*打赏|读者老爷|兄弟们|本书|各位书友|修改一下|停更|补更|欠更|卡文|整理大纲|推本|月初|月底|汇报|说一下|聊聊)"
)
_TRANSLIT_DOT_RE = re.compile(
    r"[\u4e00-\u9fff]{1,10}[·・•][\u4e00-\u9fff]{1,10}(?:[·・•][\u4e00-\u9fff]{1,10})*"
)
_FOREIGN_POS = frozenset({"nrt", "nrfg"})
```
- Inside `extract_windows(rows)`:
  - Initialize `translit_dot_count = 0` and `window_foreign_entities: set[str] = set()` beside `window_entities`.
  - On each prose chapter:
    ```python
            translit_dot_count += len(_TRANSLIT_DOT_RE.findall(norm_text))
    ```
    and right after `window_entities.update(_extract_entities(tokens))`:
    ```python
            window_foreign_entities.update(
                word
                for word, flag in tokens
                if flag in _FOREIGN_POS and count_cjk_chars(word) >= 2
            )
    ```
  - Add `"transliteration_dots_per_1k": None` and `"foreign_entities_per_1k": None` to the initial `features` dict, and when `total_cjk > 0 and prose_count > 0`:
    ```python
            features["transliteration_dots_per_1k"] = translit_dot_count * scale
            features["foreign_entities_per_1k"] = len(window_foreign_entities) * scale
    ```

In `src/dich_truyen_agent/orchestrator/difficulty.py`:
- Add constant:
```python
SUPPORTED_FEATURE_VERSIONS: tuple[str, ...] = (
    "v2120-features-v2",
    "v2130-features-v1",
)
```
- Add helper right after `_signal_values`:
```python
def _weighted_signal_quantile(
    windows: list[dict[str, Any]], signal: str, q: float
) -> float:
    pairs: list[tuple[float, int]] = []
    for win in windows:
        w = int(win.get("prose_count", 0))
        if w <= 0:
            continue
        val = (win.get("features") or {}).get(signal)
        if val is not None and isinstance(val, (int, float)) and math.isfinite(val):
            pairs.append((float(val), w))
    if not pairs:
        return 0.0
    return weighted_quantile(pairs, q)
```
- In `fit_anchors(easy, hard, ...)`, right before building `artifact`:
```python
    easy_p90_dots = _weighted_signal_quantile(easy, "transliteration_dots_per_1k", 0.90)
    hard_p90_dots = _weighted_signal_quantile(hard, "transliteration_dots_per_1k", 0.90)
    max_p90_dots = max(easy_p90_dots, hard_p90_dots)
    easy_med_foreign = _weighted_signal_quantile(easy, "foreign_entities_per_1k", 0.50)
    hard_med_foreign = _weighted_signal_quantile(hard, "foreign_entities_per_1k", 0.50)
    max_med_foreign = max(easy_med_foreign, hard_med_foreign)
    ood_thresholds = {
        "transliteration_dots_median": max(0.35, 2.0 * max_p90_dots),
        "transliteration_dots_p90": max(0.50, 3.0 * max_p90_dots),
        "foreign_entities_median": max(4.50, 2.0 * max_med_foreign),
    }
```
and include `"ood_thresholds": ood_thresholds,` in `artifact` before `_canonical_digest(artifact)`.

- In `verify_anchors(anchors)`:
```python
    if anchors.get("feature_version") not in SUPPORTED_FEATURE_VERSIONS:
        raise ValueError(
            f"feature_version mismatch: expected one of {SUPPORTED_FEATURE_VERSIONS!r}, got {anchors.get('feature_version')!r}"
        )
```

- In `classify(windows, anchors)`:
  - Relax window version check strictly for legacy `v2120-features-v2` compatibility:
    ```python
    anchors_fv = anchors["feature_version"]
    for win in windows:
        wv = win.get("feature_version")
        if wv is not None and wv != anchors_fv:
            if not (
                anchors_fv == "v2120-features-v2" and wv in SUPPORTED_FEATURE_VERSIONS
            ):
                raise ValueError(
                    f"window feature_version {wv!r} does not match anchors {anchors_fv!r}"
                )
    ```
  - Right before returning the summary dict in `classify`:
    ```python
    ood_thresholds = anchors.get("ood_thresholds")
    dots_med = _weighted_signal_quantile(windows, "transliteration_dots_per_1k", 0.50)
    dots_p90 = _weighted_signal_quantile(windows, "transliteration_dots_per_1k", 0.90)
    foreign_med = _weighted_signal_quantile(windows, "foreign_entities_per_1k", 0.50)
    ood_reasons: list[str] = []
    if label == "easy" and isinstance(ood_thresholds, dict):
        if dots_med >= float(
            ood_thresholds.get("transliteration_dots_median", math.inf)
        ) or dots_p90 >= float(
            ood_thresholds.get("transliteration_dots_p90", math.inf)
        ):
            ood_reasons.append("transliteration_dots")
            reasons.append("ood_transliteration")
        if foreign_med >= float(
            ood_thresholds.get("foreign_entities_median", math.inf)
        ):
            ood_reasons.append("foreign_entities")
            reasons.append("ood_foreign_entities")
        if ood_reasons:
            label = "uncertain"

    ood_info = {
        "triggered": bool(ood_reasons),
        "reasons": ood_reasons,
        "metrics": {
            "transliteration_dots_median": dots_med,
            "transliteration_dots_p90": dots_p90,
            "foreign_entities_median": foreign_med,
        },
        "thresholds": dict(ood_thresholds) if isinstance(ood_thresholds, dict) else None,
    }
    ```
  - Add `"ood": ood_info,` to the returned dict.

- [ ] **Step 4: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_difficulty_features.py tests/test_difficulty.py tests/test_auto_orchestration.py -q
```
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/dich_truyen_agent/orchestrator/difficulty_features.py src/dich_truyen_agent/orchestrator/difficulty.py tests/test_difficulty_features.py tests/test_difficulty.py
git commit -m "feat(routing): add v2130-features-v1 OOD transliteration and foreign entity gate"
```

---

### Task 3: Generate & Bundle `templates/calibration/v2130-gemma4-26b-qat.json` + Auto Calibration Resolution

**Files:**
- Create: `templates/calibration/v2130-gemma4-26b-qat.json`
- Modify: `src/dich_truyen_agent/orchestrator/calibration.py`
- Modify: `src/dich_truyen_agent/orchestrator/book_router.py:420-475`
- Test: `tests/test_v2120_calibration.py`

- [ ] **Step 1: Generate `templates/calibration/v2130-gemma4-26b-qat.json` from anchor books (`cross_reads = 0`)**

Run (read-only against `books/`, output to a temp dir then move into `templates/calibration/v2130-gemma4-26b-qat.json` so `calibration.json` stays canonical):
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; $env:PYTHONPATH="$PWD\src;$PWD"
uv run python -c "
import json, shutil, tempfile
from pathlib import Path
from tools.hybrid_benchmark.v2120.calibrate import calibrate

with tempfile.TemporaryDirectory() as td:
    art = calibrate(Path('books'), Path(td))
    assert art['separates_anchors'] is True
    assert art['cross_reads'] == 0
    assert art['feature_version'] == 'v2130-features-v1'
    assert all(f['separated'] for f in art['folds'])
    dst = Path('templates/calibration/v2130-gemma4-26b-qat.json')
    shutil.copyfile(Path(td) / 'calibration.json', dst)
    print('DIGEST:', art['digest'])
    print('OOD:', json.dumps(art['anchors']['ood_thresholds'], sort_keys=True))
    print('EVAL:', json.dumps(art['anchor_eval'], sort_keys=True))
"
```
Expected: prints `DIGEST: <64-hex>`, `OOD: ...`, `EVAL: ...` with `easy.label == "easy"` and `hard.label == "hard"`. Record the exact printed 64-hex `DIGEST` string and paste it into `BUNDLED_DEFAULT_CALIBRATION_DIGEST` in Step 4.

- [ ] **Step 2: Write failing tests for bundled default calibration & `calibration_remediation_required`**

Append to `tests/test_v2120_calibration.py`:
```python
def test_resolve_auto_calibration_uses_bundled_default_and_pauses_on_broken_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from dich_truyen_agent.orchestrator.calibration import (
        BUNDLED_DEFAULT_CALIBRATION_DIGEST,
        BUNDLED_DEFAULT_CALIBRATION_RELPATH,
        resolve_auto_calibration,
    )

    monkeypatch.delenv("DICH_TRUYEN_DIFFICULTY_CALIBRATION", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_DIFFICULTY_DIGEST", raising=False)

    project_root = Path(__file__).resolve().parents[1]
    assert (project_root / BUNDLED_DEFAULT_CALIBRATION_RELPATH).is_file()
    assert len(BUNDLED_DEFAULT_CALIBRATION_DIGEST) == 64

    empty_cfg = SimpleNamespace(
        difficulty_calibration_path=None,
        difficulty_calibration_digest=None,
    )
    ok = resolve_auto_calibration(
        empty_cfg,
        project_root=project_root,
        resume=False,
        env_file=tmp_path / "missing.env",
    )
    assert ok["ok"] is True
    assert ok["anchors"]["feature_version"] == "v2130-features-v1"
    assert "ood_thresholds" in ok["anchors"]

    # Partial env override must pause with remediation, never silently fall back
    monkeypatch.setenv("DICH_TRUYEN_DIFFICULTY_CALIBRATION", "templates/calibration/v2130-gemma4-26b-qat.json")
    partial = resolve_auto_calibration(
        empty_cfg,
        project_root=project_root,
        resume=False,
        env_file=tmp_path / "missing.env",
    )
    assert partial["ok"] is False
    assert partial["status"] == "paused"
    assert partial["error_code"] == "calibration_remediation_required"
    assert "[Nguyên nhân]" in partial["error_message"]
    assert "[Cách khắc phục]" in partial["error_message"]
    assert "[Lệnh chạy tiếp]" in partial["error_message"]

    # Wrong digest must pause with remediation
    monkeypatch.setenv("DICH_TRUYEN_DIFFICULTY_DIGEST", "0" * 64)
    bad_dig = resolve_auto_calibration(
        empty_cfg,
        project_root=project_root,
        resume=False,
        env_file=tmp_path / "missing.env",
    )
    assert bad_dig["ok"] is False
    assert bad_dig["status"] == "paused"
    assert bad_dig["error_code"] == "calibration_remediation_required"
```

- [ ] **Step 3: Run test to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_v2120_calibration.py::test_resolve_auto_calibration_uses_bundled_default_and_pauses_on_broken_env -v
```
Expected: FAIL (`ImportError: cannot import name 'BUNDLED_DEFAULT_CALIBRATION_DIGEST'`).

- [ ] **Step 4: Implement `resolve_auto_calibration` and wire into `book_router.py`**

In `src/dich_truyen_agent/orchestrator/calibration.py`, append (replacing `<INSERT_DIGEST_FROM_STEP_1>` with the exact 64-hex string printed in Step 1):
```python
BUNDLED_DEFAULT_CALIBRATION_RELPATH = "templates/calibration/v2130-gemma4-26b-qat.json"
BUNDLED_DEFAULT_CALIBRATION_DIGEST = "<INSERT_DIGEST_FROM_STEP_1>"


def _format_calibration_remediation(detail: str, workspace_hint: str) -> str:
    return (
        f"[Nguyên nhân] Cấu hình calibration cho `--engine auto` không hợp lệ: {detail}.\n"
        "[Cách khắc phục] Khai báo đủ cặp `DICH_TRUYEN_DIFFICULTY_CALIBRATION` và "
        "`DICH_TRUYEN_DIFFICULTY_DIGEST` đúng trong `.env`, hoặc xóa cả hai biến này "
        f"để dùng bản mặc định `{BUNDLED_DEFAULT_CALIBRATION_RELPATH}`.\n"
        f"[Lệnh chạy tiếp] uv run python main.py orchestrate --workspace {workspace_hint} --resume"
    )


def resolve_auto_calibration(
    config: Any,
    *,
    project_root: Path | None,
    resume: bool,
    saved_policy: dict[str, Any] | None = None,
    env_file: Path | None = None,
) -> dict[str, Any]:
    """Resolve explicit, env, or bundled default calibration with remediation pause."""
    workspace_hint = str(getattr(config, "workspace_root", None) or "<workspace>")
    cfg_path = getattr(config, "difficulty_calibration_path", None)
    cfg_digest = getattr(config, "difficulty_calibration_digest", None)

    if cfg_path or cfg_digest:
        cal_path = str(cfg_path).strip() if cfg_path else None
        cal_digest = str(cfg_digest).strip() if cfg_digest else None
        if not (cal_path and cal_digest):
            return {
                "ok": False,
                "status": "paused",
                "error_code": "calibration_remediation_required",
                "error_message": _format_calibration_remediation(
                    "chỉ khai báo 1 trong 2 giá trị đường dẫn/digest", workspace_hint
                ),
            }
    else:
        cal_path, cal_digest = resolve_calibration_from_env(
            resume=resume, saved_policy=saved_policy, env_file=env_file
        )
        if bool(cal_path) != bool(cal_digest):
            return {
                "ok": False,
                "status": "paused",
                "error_code": "calibration_remediation_required",
                "error_message": _format_calibration_remediation(
                    "chỉ khai báo 1 trong 2 biến DICH_TRUYEN_DIFFICULTY_CALIBRATION / DICH_TRUYEN_DIFFICULTY_DIGEST",
                    workspace_hint,
                ),
            }
        if not cal_path and not cal_digest:
            cal_path = BUNDLED_DEFAULT_CALIBRATION_RELPATH
            cal_digest = BUNDLED_DEFAULT_CALIBRATION_DIGEST

    try:
        resolved_p = resolve_calibration_path(cal_path, project_root=project_root)
        loaded_cal = load_calibration(
            resolved_p,
            cal_digest,
            expected_fingerprint=DEFAULT_MODEL_FINGERPRINT,
        )
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "status": "paused",
            "error_code": "calibration_remediation_required",
            "error_message": _format_calibration_remediation(str(exc), workspace_hint),
        }

    return {
        "ok": True,
        "anchors": loaded_cal.get("anchors"),
        "calibration_path": cal_path,
        "calibration_digest": cal_digest,
    }
```

In `src/dich_truyen_agent/orchestrator/book_router.py`, replace the `else:` branch inside step 6 (`# 6. Auto routing requires a verified calibration loader/artifact.`) with:
```python
    else:
        from dich_truyen_agent.orchestrator.calibration import (
            resolve_auto_calibration,
        )
        from dich_truyen_agent.paths import find_project_root

        proj_root = find_project_root(Path(ws)) if ws else None
        cal_out = resolve_auto_calibration(
            config,
            project_root=proj_root,
            resume=bool(loaded.get("policy_digest")),
            saved_policy={
                "difficulty_calibration_path": getattr(
                    config, "difficulty_calibration_path", None
                ),
                "difficulty_calibration_digest": getattr(
                    config, "difficulty_calibration_digest", None
                ),
            },
            env_file=(proj_root / ".env") if proj_root else None,
        )
        if not cal_out["ok"]:
            return {
                "status": "paused",
                "error_code": cal_out["error_code"],
                "error_message": cal_out["error_message"],
                "effective_engine": None,
                "routing_phase": "calibration_remediation",
                "routing_epoch": epoch,
                "start_llama": False,
            }
        anchors = cal_out["anchors"]
```

- [ ] **Step 5: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_v2120_calibration.py tests/test_auto_orchestration.py -q
```
Expected: ALL PASS.

- [ ] **Step 6: Commit**

```powershell
git add templates/calibration/v2130-gemma4-26b-qat.json src/dich_truyen_agent/orchestrator/calibration.py src/dich_truyen_agent/orchestrator/book_router.py tests/test_v2120_calibration.py
git commit -m "feat(calibration): bundle v2130 Gemma 4 calibration artifact with auto remediation"
```

---

### Task 4: Local Runtime Preflight (`paused` Exit Code 2) & `.env` Reload on `--resume`

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/runners/llama_server.py:590-630`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid.py:408-495`
- Modify: `src/dich_truyen_agent/orchestrator/book_router.py:545-575, 860-960`
- Modify: `src/dich_truyen_agent/orchestrator/orchestrator.py:880-990`
- Create: `tests/test_local_runtime_preflight.py`

- [ ] **Step 1: Write failing tests in `tests/test_local_runtime_preflight.py`**

Create `tests/test_local_runtime_preflight.py`:
```python
from __future__ import annotations

import json
from pathlib import Path
import struct

import pytest

from dich_truyen_agent.orchestrator.runners.llama_server import (
    LlamaServerManager,
    check_local_runtime_readiness,
)


def _write_minimal_gguf(path: Path, *, arch: str = "gemma4", split_count: int = 0) -> None:
    def _str(val: str) -> bytes:
        b = val.encode("utf-8")
        return struct.pack("<Q", len(b)) + b

    kvs = [(_str("general.architecture"), struct.pack("<I", 8) + _str(arch))]
    if split_count > 1:
        kvs.append((_str("split.count"), struct.pack("<I", 5) + struct.pack("<H", split_count)))
    header = struct.pack("<4sIQQ", b"GGUF", 3, 0, len(kvs))
    payload = b"".join(k + v for k, v in kvs)
    path.write_bytes(header + payload)


def _unhealthy_manager(**kwargs) -> LlamaServerManager:
    import httpx

    def _fail(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    return LlamaServerManager(
        base_url="http://127.0.0.1:19999",
        transport=httpx.MockTransport(_fail),
        **kwargs,
    )


def test_preflight_reports_all_five_remediation_reasons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("shutil.which", lambda _name: None)

    # 1. Missing llama_model
    r1 = check_local_runtime_readiness(_unhealthy_manager(llama_model=None), workspace_hint="books/demo")
    assert r1["ok"] is False and r1["reason"] == "missing_llama_model"
    assert "[Nguyên nhân]" in r1["message"] and "[Cách khắc phục]" in r1["message"] and "[Lệnh chạy tiếp]" in r1["message"]

    # 2. Missing model file or split shard
    shard1 = tmp_path / "model-00001-of-00002.gguf"
    _write_minimal_gguf(shard1, arch="gemma4", split_count=2)
    r2 = check_local_runtime_readiness(_unhealthy_manager(llama_model=shard1), workspace_hint="books/demo")
    assert r2["ok"] is False and r2["reason"] == "missing_model_or_shard"
    assert "00002-of-00002" in r2["message"]

    # 3. Invalid MTP config (explicit missing file / architecture mismatch)
    model = tmp_path / "main.gguf"
    _write_minimal_gguf(model, arch="gemma4")
    bad_mtp = tmp_path / "mtp-wrong.gguf"
    _write_minimal_gguf(bad_mtp, arch="qwen4exp")
    fake_bin = tmp_path / "llama-server.exe"
    fake_bin.write_bytes(b"")
    r3 = check_local_runtime_readiness(
        _unhealthy_manager(
            llama_bin=fake_bin,
            llama_model=model,
            llama_mtp_model=bad_mtp,
            mtp_model_explicit=True,
        ),
        workspace_hint="books/demo",
    )
    assert r3["ok"] is False and r3["reason"] == "invalid_mtp_config"

    # 4. Missing llama_bin
    r4 = check_local_runtime_readiness(
        _unhealthy_manager(llama_bin=tmp_path / "nope.exe", llama_model=model),
        workspace_hint="books/demo",
    )
    assert r4["ok"] is False and r4["reason"] == "missing_llama_bin"

    # 5. autostart=False and server unreachable
    r5 = check_local_runtime_readiness(
        _unhealthy_manager(llama_model=model, autostart=False),
        workspace_hint="books/demo",
    )
    assert r5["ok"] is False and r5["reason"] == "server_unreachable_or_start_failed"


def test_orchestrator_resume_reloads_env_after_local_runtime_remediation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from dich_truyen_agent.orchestrator.hybrid import HybridTranslationPipeline
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.orchestrator.runners.mock import MockRunner
    from orchestrator_support import build_crawl_approved_workspace

    wf = build_crawl_approved_workspace(tmp_path / "remed-book", chapter_count=1)
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.delenv("DICH_TRUYEN_LLAMA_MODEL", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_LLAMA_BIN", raising=False)
    monkeypatch.delenv("DICH_TRUYEN_LLAMA_MTP_MODEL", raising=False)

    cfg = OrchestratorConfig(
        workspace_root=wf.root,
        start_at="translate",
        stop_after="translate",
        engine="hybrid",
        requested_engine="hybrid",
        effective_engine="hybrid",
        llama_url="http://127.0.0.1:19999",
        seed_chapters=0,
    )
    orch = BookOrchestrator(runner=MockRunner())
    out1 = orch.start(cfg)
    assert out1.status == "paused"
    assert out1.exit_code == 2
    assert out1.error_code == "local_runtime_remediation_required"

    # Simulate user fixing .env after reading remediation guidance
    fixed_model = tmp_path / "fixed.gguf"
    _write_minimal_gguf(fixed_model, arch="gemma4")
    fixed_bin = tmp_path / "llama-server.exe"
    fixed_bin.write_bytes(b"")
    monkeypatch.setenv("DICH_TRUYEN_LLAMA_MODEL", str(fixed_model))
    monkeypatch.setenv("DICH_TRUYEN_LLAMA_BIN", str(fixed_bin))

    seen: dict[str, str | None] = {}

    def _fake_loop(self):
        seen["model"] = self.config.llama_model
        seen["bin"] = self.config.llama_bin
        return {"status": "completed", "phase": "translate"}

    monkeypatch.setattr(HybridTranslationPipeline, "run_translation_loop", _fake_loop)
    out2 = orch.resume(wf.root)
    assert out2.status == "completed"
    assert seen["model"] == str(fixed_model)
    assert seen["bin"] == str(fixed_bin)
```

- [ ] **Step 2: Run test to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_local_runtime_preflight.py -v
```
Expected: FAIL (`ImportError: cannot import name 'check_local_runtime_readiness'`).

- [ ] **Step 3: Implement preflight helpers, probe/hybrid hooks, and `.env` reload on `--resume`**

In `src/dich_truyen_agent/orchestrator/runners/llama_server.py`, add right after `LlamaServerManager`:
```python
def format_local_runtime_remediation(
    reason: str, detail: str, workspace_hint: str = "<workspace>"
) -> str:
    """Format structured 3-part Vietnamese remediation guidance for local runtime errors."""
    advice = {
        "missing_llama_model": (
            "Thêm `DICH_TRUYEN_LLAMA_MODEL=\"<đường-dẫn-model.gguf>\"` vào `.env` "
            "(hoặc truyền `--llama-model`)."
        ),
        "missing_model_or_shard": (
            "Kiểm tra lại thư mục model và bảo đảm tệp `.gguf` chính cùng đủ các shard "
            "phụ (`-00002-of-0000N.gguf`, ...) đã tải xong, rồi cập nhật `DICH_TRUYEN_LLAMA_MODEL` nếu đổi vị trí."
        ),
        "invalid_mtp_config": (
            "Sửa `DICH_TRUYEN_LLAMA_MTP_MODEL` cho đúng kiến trúc model chính, "
            "hoặc dùng `--llama-mtp-model builtin` (model có MTP nhúng sẵn) / `--llama-mtp-model none`."
        ),
        "missing_llama_bin": (
            "Cài đặt `llama-server` hoặc khai báo đúng `DICH_TRUYEN_LLAMA_BIN` trỏ tới "
            "`llama-server` / `llama-server.exe` trong `.env`."
        ),
        "server_unreachable_or_start_failed": (
            "Kiểm tra tiến trình `llama-server` và giải phóng VRAM nếu GPU đang bị chiếm "
            "(ví dụ tạm dừng container WSL Docker dùng GPU), hoặc sửa `DICH_TRUYEN_LLAMA_URL`."
        ),
    }.get(reason, "Kiểm tra lại cấu hình `DICH_TRUYEN_LLAMA_*` trong `.env`.")
    return (
        f"[Nguyên nhân] {detail}\n"
        f"[Cách khắc phục] {advice}\n"
        f"[Lệnh chạy tiếp] uv run python main.py orchestrate --workspace {workspace_hint} --resume "
        "(hoặc thêm `--engine agy` nếu chủ ý chuyển sang dịch cloud)."
    )


def _tail_log_line(log_path: Path | None) -> str:
    if log_path is None or not log_path.is_file():
        return ""
    try:
        lines = [
            ln.strip()
            for ln in log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip()
        ]
        return lines[-1][:240] if lines else ""
    except OSError:
        return ""


def check_local_runtime_readiness(
    manager: LlamaServerManager, *, workspace_hint: str = "<workspace>"
) -> dict[str, Any]:
    """Validate local llama-server readiness without auto-falling back to cloud."""
    if manager.is_healthy():
        return {"ok": True}

    def _fail(reason: str, detail: str) -> dict[str, Any]:
        return {
            "ok": False,
            "error_code": "local_runtime_remediation_required",
            "reason": reason,
            "message": format_local_runtime_remediation(reason, detail, workspace_hint),
        }

    if not manager.autostart:
        return _fail(
            "server_unreachable_or_start_failed",
            f"Server tại {manager.base_url} không phản hồi và đang tắt autostart.",
        )
    if manager.llama_model is None:
        return _fail(
            "missing_llama_model",
            "Chưa cấu hình mô hình local (`DICH_TRUYEN_LLAMA_MODEL`).",
        )
    if not manager.llama_model.is_file():
        return _fail(
            "missing_model_or_shard",
            f"Không tìm thấy tệp model: {manager.llama_model.name}.",
        )
    model_caps = _safe_inspect_caps(manager.llama_model)
    if model_caps.split_count > 1:
        missing_shards = [
            shard.name
            for shard in expected_gguf_shard_paths(
                manager.llama_model, model_caps.split_count
            )
            if not shard.is_file()
        ]
        if missing_shards:
            return _fail(
                "missing_model_or_shard",
                f"Model split GGUF thiếu shard: {', '.join(missing_shards)}.",
            )
    if not manager.mtp_disabled and manager.llama_mtp_model is not None:
        if not manager.llama_mtp_model.is_file():
            if manager.mtp_model_explicit:
                return _fail(
                    "invalid_mtp_config",
                    f"Không tìm thấy tệp MTP draft: {manager.llama_mtp_model.name}.",
                )
        else:
            mtp_caps = _safe_inspect_caps(manager.llama_mtp_model)
            if (
                manager.mtp_model_explicit
                and model_caps.architecture
                and mtp_caps.architecture
                and mtp_caps.architecture != model_caps.architecture
            ):
                return _fail(
                    "invalid_mtp_config",
                    f"Lệch kiến trúc GGUF giữa model ({model_caps.architecture}) và MTP ({mtp_caps.architecture}).",
                )
    if manager.llama_lora is not None and not manager.llama_lora.is_file():
        return _fail(
            "missing_model_or_shard",
            f"Không tìm thấy tệp LoRA adapter: {manager.llama_lora.name}.",
        )
    if manager.llama_bin is not None:
        if not manager.llama_bin.is_file():
            return _fail(
                "missing_llama_bin",
                f"Không tìm thấy binary llama-server tại: {manager.llama_bin.name}.",
            )
    elif shutil.which("llama-server") is None:
        return _fail(
            "missing_llama_bin",
            "Không tìm thấy lệnh `llama-server` trên PATH và chưa đặt `DICH_TRUYEN_LLAMA_BIN`.",
        )
    return {"ok": True}
```

In `src/dich_truyen_agent/orchestrator/hybrid.py`:
- Record `self._custom_llama_manager = llama_manager is not None` in `__init__`.
- Update `_ensure_llama_started()` (preserving existing exception handling when `self._custom_llama_manager` is `True`):
```python
        if self._llama_started:
            return None
        if not self._custom_llama_manager:
            from .runners.llama_server import (
                _tail_log_line,
                check_local_runtime_readiness,
                format_local_runtime_remediation,
            )

            readiness = check_local_runtime_readiness(
                self.llama_manager, workspace_hint=str(self.workspace_root)
            )
            if not readiness["ok"]:
                return {
                    "status": "paused",
                    "phase": "translate",
                    "error_code": readiness["error_code"],
                    "error_message": readiness["message"],
                }
        try:
            self.llama_manager.start()
            self._llama_started = True
            return None
        except (LlamaServerUnavailableError, LlamaServerCrashError) as exc:
            if not self._custom_llama_manager:
                from .runners.llama_server import (
                    _tail_log_line,
                    format_local_runtime_remediation,
                )

                tail = _tail_log_line(self.llama_manager.log_path)
                detail = f"{exc} | log: {tail}" if tail else str(exc)
                return {
                    "status": "paused",
                    "phase": "translate",
                    "error_code": "local_runtime_remediation_required",
                    "error_message": format_local_runtime_remediation(
                        "server_unreachable_or_start_failed",
                        detail,
                        workspace_hint=str(self.workspace_root),
                    ),
                }
            if isinstance(exc, LlamaServerUnavailableError):
                return {
                    "status": "blocked",
                    "phase": "translate",
                    "error_code": "llama_server_unavailable",
                    "error_message": str(exc),
                }
            return {
                "status": "paused",
                "phase": "translate",
                "error_code": "llama_server_repeated_crash",
                "error_message": str(exc),
            }
```

In `src/dich_truyen_agent/orchestrator/book_router.py`:
- In `resolve_translation_route` (where `probe_results` pauses are handled):
```python
            paused_probe = next(
                (
                    p
                    for p in probe_results
                    if isinstance(p, dict)
                    and p.get("status") in ("paused", "quota_wait_5h")
                ),
                None,
            )
            if paused_probe is not None:
                return {
                    "status": paused_probe["status"],
                    "error_code": paused_probe.get("error_code"),
                    "error_message": paused_probe.get("error_message"),
                    "effective_engine": None,
                    "routing_phase": "probe",
                    "routing_epoch": epoch,
                    "seed_completed": seed_done,
                    "start_llama": False,
                }
```
- In `build_auto_routing_context._run_probe`: call `check_local_runtime_readiness(mgr, workspace_hint=str(ws))` before `mgr.start()`, returning `[{"chapter_id": pids[0], "status": "paused", "error_code": readiness["error_code"], "error_message": readiness["message"]}]` on failure, and catching `(LlamaServerUnavailableError, LlamaServerCrashError)` from `mgr.start()` to return the same remediation pause entry.

In `src/dich_truyen_agent/orchestrator/orchestrator.py:_run_once_resume`, right before policy reconstruction:
```python
            prev_error_code = str(summary.get("error_code") or "")
            is_remediation_resume = (
                summary.get("status") == "paused"
                and prev_error_code
                in (
                    "local_runtime_remediation_required",
                    "calibration_remediation_required",
                )
            )
            if is_remediation_resume:
                env_file = find_project_root(workspace_root) / ".env"
                if prev_error_code == "local_runtime_remediation_required":
                    env_hybrid = OrchestratorConfig.resolve_hybrid_settings(
                        env_file=env_file, llama_only=True
                    )
                    for k in (
                        "llama_bin",
                        "llama_model",
                        "llama_mtp_model",
                        "llama_mtp_disabled",
                        "llama_mtp_model_explicit",
                        "llama_lora",
                        "llama_lora_disabled",
                        "llama_url",
                        "llama_n_cpu_moe",
                        "llama_autostart",
                    ):
                        if hybrid_overrides and k in hybrid_overrides:
                            continue
                        if k in env_hybrid:
                            config_kwargs[k] = env_hybrid[k]
                elif prev_error_code == "calibration_remediation_required":
                    from dich_truyen_agent.orchestrator.calibration import (
                        resolve_calibration_from_env,
                    )

                    cal_p, cal_d = resolve_calibration_from_env(
                        resume=False, env_file=env_file
                    )
                    config_kwargs["difficulty_calibration_path"] = cal_p
                    config_kwargs["difficulty_calibration_digest"] = cal_d
```

- [ ] **Step 4: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_local_runtime_preflight.py tests/test_hybrid_orchestrator.py -k "preflight or remediation or llama_server_unavailable" -q
```
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/dich_truyen_agent/orchestrator/runners/llama_server.py src/dich_truyen_agent/orchestrator/hybrid.py src/dich_truyen_agent/orchestrator/book_router.py src/dich_truyen_agent/orchestrator/orchestrator.py tests/test_local_runtime_preflight.py
git commit -m "feat(preflight): pause with Vietnamese remediation and reload env on resume"
```

---

### Task 5: Archaic Prompt Cleanup, Adapter Sync, Soft `<archaic_diction_hints>`, Foreign `·` Locking & `author_note` Fidelity

**Files:**
- Modify: `templates/styles/tien_hiep.yaml:25-65`
- Modify: `.harness/source/agents/translator.md:55-65` (+ sync generated adapters)
- Modify: `src/dich_truyen_agent/orchestrator/runners/llama_server.py:254-265, 1134-1145`
- Modify: `src/dich_truyen_agent/qa.py:34-95`
- Modify: `src/dich_truyen_agent/orchestrator/easy_prompt.py:70-120, 250-260`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid_glossary.py:30-35, 290-335`
- Modify: `src/dich_truyen_agent/orchestrator/hybrid.py:1570-1595`
- Test: `tests/test_qa.py`, `tests/test_easy_prompt.py`, `tests/test_hybrid_glossary.py`

- [ ] **Step 1: Write failing tests**

Append to `tests/test_qa.py`:
```python
def test_archaic_diction_hints_ignores_brackets_and_emits_no_qa_findings():
    from pathlib import Path
    import yaml

    from dich_truyen_agent.qa import _find_archaic_diction_hints

    vi = (
        "# Chương 1: Thử nghiệm\n\n"
        "Hắn bước vào đại điện, bất quá vẫn chưa nói gì.\n"
        "[Suất tuyển dụng: 3/5 — nhân viên đang phỏng vấn]\n"
        "Tông môn đại tỷ sắp khai mạc.\n"
    )
    hits = _find_archaic_diction_hints(vi)
    assert hits == [(3, "bất quá"), (5, "khai mạc")]

    st = yaml.safe_load(Path("templates/styles/tien_hiep.yaml").read_text(encoding="utf-8"))
    st_text = yaml.safe_dump(st, allow_unicode=True)
    assert "ông ta" not in st_text
    assert "khai mạc" not in st_text
    tr_text = Path(".harness/source/agents/translator.md").read_text(encoding="utf-8")
    assert "ông ta" not in tr_text
```

Append to `tests/test_easy_prompt.py`:
```python
def test_foreign_middle_dot_terms_are_required_and_notes_keep_matching_glossary():
    from dich_truyen_agent.orchestrator.easy_prompt import (
        _format_glossary_line,
        plan_easy,
        verify_author_note_fidelity,
    )

    _line, is_req, _cat, _note = _format_glossary_line(
        "亚修·希斯", {"translation": "Á Tu · Hi Tư", "category": "other"}
    )
    assert is_req is True

    # Author note retains matching glossary entry instead of wiping glossary={}
    plans = plan_easy(
        "请假条\n各位书友，明天亚修·希斯剧情停更1天，2026年1月2日恢复。",
        10,
        {
            "style": {"name": "general"},
            "tail": "",
            "glossary": {"亚修·希斯": {"translation": "Á Tu · Hi Tư", "category": "character"}},
            "note": True,
            "observed_slot": 16384,
            "overrides": {},
        },
        16384,
    )
    assert plans[0]["route"] == "local"
    assert "Á Tu · Hi Tư" in plans[0]["messages"][1]["content"] or "Á Tu · Hi Tư" in plans[0]["messages"][0]["content"]

    assert verify_author_note_fidelity(
        "请假条\n今天停更1天，明天20点恢复。",
        "# Chương 10: Thông báo nghỉ\n\nHôm nay tạm nghỉ 1 ngày, 20 giờ ngày mai đăng lại.",
        chapter_id=10,
    ) == []
    errs = verify_author_note_fidelity(
        "请假条\n今天停更1天，明天20点恢复。",
        "# Chương 10:\n\nNghỉ.",
        chapter_id=10,
    )
    assert "missing_note_header" in errs
    assert "missing_note_numbers" in errs
    assert "truncated_note_body" in errs
```

Append to `tests/test_hybrid_glossary.py`:
```python
def test_extract_window_glossary_candidates_captures_middle_dot_foreign_names():
    from dich_truyen_agent.orchestrator.hybrid_glossary import (
        extract_window_glossary_candidates,
    )

    cands = extract_window_glossary_candidates(
        ["亚修·希斯推开石门，看向远处的索菲娅·罗兰。"],
        existing_terms=set(),
        rejected_terms=set(),
    )
    terms = {c.term for c in cands}
    assert "亚修·希斯" in terms
    assert "索菲娅·罗兰" in terms
```

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_qa.py::test_archaic_diction_hints_ignores_brackets_and_emits_no_qa_findings tests/test_easy_prompt.py::test_foreign_middle_dot_terms_are_required_and_notes_keep_matching_glossary tests/test_hybrid_glossary.py::test_extract_window_glossary_candidates_captures_middle_dot_foreign_names -v
```
Expected: FAIL (`ImportError` / assertion failures).

- [ ] **Step 3: Apply edits across templates, prompts, `qa.py`, `easy_prompt.py`, `hybrid_glossary.py`, and `hybrid.py`**

1. `templates/styles/tien_hiep.yaml`:
   - Line 29: change `thống nhất "ông" hoặc "ông ta",` to `thống nhất "ông" hoặc "ông ấy",`
   - Line 59: change `vietnamese: Tông môn đại tỷ sắp khai mạc, các lộ thiên tài tề tựu một nơi.` to `vietnamese: Tông môn đại tỷ sắp mở màn, thiên tài các ngả tề tựu một nơi.`

2. `.harness/source/agents/translator.md`:
   - Line 59: change `hắn | ông ta | lão |` to `hắn | ông ấy | lão |`.

3. `src/dich_truyen_agent/orchestrator/runners/llama_server.py`:
   - In `_load_shared_craft_rules()`, add before the final bullet:
     ```python
        "- Với văn phong cổ trang (`tone: archaic`), hạn chế liên từ convertese `bất quá` "
        "(ưu tiên `có điều`, `nhưng`, `chỉ là`), tránh từ hành chính hiện đại (`khai mạc`, "
        "`suất tuyển dụng`, `nhân viên`) trong mạch kể nghiêm túc, và dịch sát sắc thái từ "
        "võ học/sinh hoạt cổ (`劲装` → `võ phục gọn gàng`, `寮舍` → `lều xá` / `phòng xá`).\n"
     ```
   - In `extract_glossary_local()` `system_prompt`, append:
     ```python
            " Với tên riêng ngoại lai có dấu `·`, giữ nhất quán cách phiên âm tiếng Việt theo glossary."
     ```

4. `src/dich_truyen_agent/qa.py`: add right after `_find_archaic_modern_pronoun_hits`:
```python
_ARCHAIC_DICTION_HINT_RE = re.compile(
    r"(?<!\w)(?:bất quá|khai mạc|bế mạc|suất tuyển dụng|tuyển dụng|nhân viên|phỏng vấn|hợp đồng lao động|chỉ tiêu tuyển sinh)(?!\w)",
    re.IGNORECASE,
)
_BRACKET_SPAN_RE = re.compile(r"\[[^\]]*\]")


def _find_archaic_diction_hints(vi_text: str) -> list[tuple[int, str]]:
    """Return soft contextual diction hints for archaic tone, ignoring bracketed UI tags."""
    hints: list[tuple[int, str]] = []
    for line_idx, line in enumerate(vi_text.splitlines()[1:], start=2):
        stripped = _BRACKET_SPAN_RE.sub("", line)
        for match in _ARCHAIC_DICTION_HINT_RE.finditer(stripped):
            hints.append((line_idx, match.group(0)))
    return hints
```

5. `src/dich_truyen_agent/orchestrator/easy_prompt.py`:
   - Add `_TRANSLIT_SEP_CHARS = ("·", "・", "•")` and update `_format_glossary_line`:
     ```python
     has_translit_sep = any(sep in src for sep in _TRANSLIT_SEP_CHARS)
     is_required = (
         has_translit_sep
         or is_canon
         or cat == "character"
         or bool(rejected)
         or bool(narrator)
     )
     ```
   - In `_fit_span`, pass `glossary` directly to `_select_easy_glossary(raw_span, glossary, soft_cap)`.
   - In `_render_messages`, inside the `if is_note:` branch, append `glossary_lines` when non-empty so matching terms are actually rendered into the note prompt:
     ```python
     if is_note:
         note_parts = [_NOTICE_RULES, _EASY_BRACKET_RULE]
         if glossary_lines:
             note_parts.append(
                 "### Glossary Context\n" + _sanitize_data("\n".join(glossary_lines))
             )
         system = "\n\n".join(note_parts)
     ```
   - Add `verify_author_note_fidelity`:
     ```python
     _NOTE_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")

     def verify_author_note_fidelity(
         raw: str, vi: str, *, chapter_id: int
     ) -> list[str]:
         """Verify deterministic header, number, and completeness fidelity for author notes."""
         from dich_truyen_agent.text_norm import EAST_ASIAN_SCRIPT_RE

         errors: list[str] = []
         raw_lines = [ln.strip() for ln in dedup_leading_chapter_headers(raw or "").splitlines() if ln.strip()]
         vi_lines = (vi or "").splitlines()
         vi_first = vi_lines[0].strip() if vi_lines else ""
         if (
             not re.match(rf"^#\s*(?:Chương|Chuong)\s+{chapter_id}:\s+\S+", vi_first, flags=re.IGNORECASE)
             or EAST_ASIAN_SCRIPT_RE.search(vi_first)
         ):
             errors.append("missing_note_header")

         raw_body = "\n".join(raw_lines[1:]) if len(raw_lines) > 1 else ""
         vi_body = "\n".join(vi_lines[1:]).strip()
         raw_nums = {n.replace(",", ".") for n in _NOTE_NUM_RE.findall(raw_body)}
         vi_nums = {n.replace(",", ".") for n in _NOTE_NUM_RE.findall(vi_body)}
         if raw_nums and not raw_nums.issubset(vi_nums):
             errors.append("missing_note_numbers")

         raw_body_cjk = count_cjk_chars(raw_body)
         if raw_body_cjk > 0 and len(vi_body) < max(12, raw_body_cjk):
             errors.append("truncated_note_body")
         return errors
     ```

6. `src/dich_truyen_agent/orchestrator/hybrid_glossary.py`:
   - Expand `_PROPER_POS = frozenset({"nr", "ns", "nz", "nt", "nrt", "nrfg"})`.
   - Add `_TRANSLIT_TERM_RE = re.compile(r"[\u4e00-\u9fff]{1,10}[·・•][\u4e00-\u9fff]{1,10}(?:[·・•][\u4e00-\u9fff]{1,10})*")`.
   - Inside `extract_window_glossary_candidates`:
     ```python
        for m in _TRANSLIT_TERM_RE.finditer(text):
            t_word = m.group(0)
            if t_word not in excluded:
                counts[t_word] += 1
                suffix_hits.add(t_word)
     ```

7. `src/dich_truyen_agent/orchestrator/hybrid.py`:
   - Import `verify_author_note_fidelity` from `.easy_prompt`.
   - Inside `_easy_ranges`, right before `if not ver.length_ratio_ok or ver.cjk_char_count > 0:`:
     ```python
            if is_note and not is_chunked:
                note_errs = verify_author_note_fidelity(chunk_raw, text, chapter_id=cid)
                if note_errs:
                    return [], ch_repaired, ch_warnings, True, None
     ```

- [ ] **Step 4: Sync harness adapters and run tests**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python tools/sync_harness_adapters.py
uv run python -m pytest tests/test_qa.py tests/test_easy_prompt.py tests/test_hybrid_glossary.py tests/test_easy_pipeline.py -q
```
Expected: adapter sync clean, ALL tests PASS.

- [ ] **Step 5: Commit**

```powershell
git add templates/styles/tien_hiep.yaml .harness/source/agents/translator.md .agents .claude .codex .opencode AGENTS.md CLAUDE.md src/dich_truyen_agent/orchestrator/runners/llama_server.py src/dich_truyen_agent/qa.py src/dich_truyen_agent/orchestrator/easy_prompt.py src/dich_truyen_agent/orchestrator/hybrid_glossary.py src/dich_truyen_agent/orchestrator/hybrid.py tests/test_qa.py tests/test_easy_prompt.py tests/test_hybrid_glossary.py
git commit -m "feat(quality): clean archaic prompt contradictions, add soft diction hints, lock foreign dot terms, verify notes"
```

---

### Task 6: Balanced Parallel `final_qa` Batching, `checked_last_region` Guard, Soft Diction Hint Injection & Quota Guard Fix

**Files:**
- Modify: `src/dich_truyen_agent/orchestrator/final_qa.py:35-45, 575-605, 720-1010`
- Modify: `src/dich_truyen_agent/orchestrator/graph.py:2625-2710`
- Test: `tests/test_final_qa.py`

- [ ] **Step 1: Update constants test and add failing tests for balanced batching, `checked_last_region` retry, soft diction hints, and `_check_quota`**

In `tests/test_final_qa.py` lines 438–440, update:
```python
    assert DEFAULT_QA_BATCH_MAX_CHAPTERS == 3
    assert DEFAULT_QA_BATCH_MAX_CJK == 7_500
    assert DEFAULT_QA_MAX_WORKERS == 5
```

Append to `tests/test_final_qa.py`:
```python
def test_batch_easy_chapters_rebalances_orphan_tail_and_pairs_3k_chapters():
    from dich_truyen_agent.orchestrator.final_qa import batch_easy_chapters_for_qa

    # [3, 1] -> [2, 2]
    b4 = batch_easy_chapters_for_qa([{"chapter_id": i, "cjk": 2200} for i in range(1, 5)])
    assert [[c["chapter_id"] for c in b] for b in b4] == [[1, 2], [3, 4]]

    # [3, 3, 1] -> [3, 2, 2]
    b7 = batch_easy_chapters_for_qa([{"chapter_id": i, "cjk": 2200} for i in range(1, 8)])
    assert [[c["chapter_id"] for c in b] for b in b7] == [[1, 2, 3], [4, 5], [6, 7]]

    # ~3k CJK chapters (like dense western fantasy) pair up instead of splitting into singles
    b5 = batch_easy_chapters_for_qa([{"chapter_id": i, "cjk": 3000} for i in range(1, 6)])
    assert [[c["chapter_id"] for c in b] for b in b5] == [[1, 2], [3, 4], [5]]


def test_triple_batch_retries_missing_or_short_checked_last_region_and_injects_soft_hints(
    tmp_path: Path,
):
    from dich_truyen_agent.orchestrator.final_qa import (
        _format_interleaved_bilingual_with_last_region,
        run_batched_bilingual_qa,
    )

    wf = build_crawl_approved_workspace(tmp_path / "triple-bqa", chapter_count=3)
    (wf.root / "style.yaml").write_text("name: tien_hiep\ntone: archaic\n", encoding="utf-8")
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(update={"easy_revision_managed": True})
    expected_last = {}
    for i, ch in enumerate(cat.chapters):
        raw = f"第{ch.chapter_id}章 山门\n林青走进山门，说道：“不错。”\n"
        vi = f"# Chương {ch.chapter_id}: Sơn Môn\n\nLâm Thanh bước vào sơn môn, bất quá vẫn im lặng.\n"
        rf = wf.root / "raw" / ch.raw_filename
        rf.write_text(raw, encoding="utf-8")
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(tf, vi)
        st.chapters[i].translation = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"translations/{ch.translation_filename}",
            sha256=sha256_file(tf),
        )
        _, last_r = _format_interleaved_bilingual_with_last_region(raw, vi)
        expected_last[ch.chapter_id] = last_r
    atomic_write_yaml(wf.state, st)

    phases: list[str] = []
    prompts: list[str] = []

    def fake_agy(prompt: str, *, model: str, phase: str):
        phases.append(phase)
        prompts.append(prompt)
        if phase.startswith("final_qa_batch_"):
            return {
                "status": "ok",
                "result": {
                    "chapters": {
                        "1": {"checked_last_region": expected_last[1], "defects": [], "patches": []},
                        "2": {"checked_last_region": expected_last[2], "defects": [], "patches": []},
                        # Chapter 3 reports truncated region -> MUST trigger single-chapter retry
                        "3": {"checked_last_region": "r1", "defects": [], "patches": []},
                    }
                },
                "usage": {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 20},
                "duration_seconds": 0.1,
            }
        assert phase == "final_qa_retry_3"
        return {
            "status": "ok",
            "result": {
                "chapters": {
                    "3": {
                        "checked_last_region": expected_last[3],
                        "defects": [],
                        "patches": [
                            {"line": 3, "text": "Lâm Thanh bước vào sơn môn, có điều vẫn im lặng."}
                        ],
                    }
                }
            },
            "usage": {"input_tokens": 60, "cache_read_tokens": 0, "output_tokens": 20},
            "duration_seconds": 0.1,
        }

    store = RoutingStore(wf.root / "reports" / "runs" / "run-triple")
    res = run_batched_bilingual_qa(
        wf.root,
        store=store,
        scope_digest="t" * 64,
        epoch=0,
        chapter_ids=[1, 2, 3],
        agy_batch_call=fake_agy,
        model="gemini-4-neon-medium",
        chapter_revisions={1: "easy-v2", 2: "easy-v2", 3: "easy-v2"},
    )
    assert res["status"] == "ok"
    assert res["batches"] == 1
    assert "final_qa_retry_3" in phases
    assert any("<archaic_diction_hints>" in p for p in prompts)
    assert 3 in res["patched_chapters"]
    ch3_txt = (wf.root / "translations" / cat.chapters[2].translation_filename).read_text(encoding="utf-8")
    assert "có điều vẫn im lặng" in ch3_txt
```

- [ ] **Step 2: Run tests to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_final_qa.py::test_batch_easy_chapters_rebalances_orphan_tail_and_pairs_3k_chapters tests/test_final_qa.py::test_triple_batch_retries_missing_or_short_checked_last_region_and_injects_soft_hints -v
```
Expected: FAIL.

- [ ] **Step 3: Implement balanced batching, `checked_last_region` retry, soft diction hints, and `_check_quota` fix**

In `src/dich_truyen_agent/orchestrator/final_qa.py`:
- Import `_find_archaic_diction_hints` alongside `_find_archaic_modern_pronoun_hits` from `dich_truyen_agent.qa`.
- Update constants:
```python
DEFAULT_QA_BATCH_MAX_CHAPTERS = 3
DEFAULT_QA_BATCH_PAIR_MAX_CJK = 6_800
DEFAULT_QA_BATCH_TRIPLE_MAX_CJK = 7_500
DEFAULT_QA_BATCH_MAX_CJK = DEFAULT_QA_BATCH_TRIPLE_MAX_CJK
DEFAULT_QA_MAX_WORKERS = 5
```
- Update `batch_easy_chapters_for_qa`:
```python
def batch_easy_chapters_for_qa(
    chapters: list[dict[str, Any]],
    *,
    max_chapters: int = DEFAULT_QA_BATCH_MAX_CHAPTERS,
    max_cjk: int = DEFAULT_QA_BATCH_MAX_CJK,
    pair_max_cjk: int | None = None,
) -> list[list[dict[str, Any]]]:
    """Group prose easy chapters in ascending order with anti-orphan tail rebalancing."""
    ordered = sorted(
        (c for c in chapters if not c.get("is_note")),
        key=lambda item: int(item["chapter_id"]),
    )
    eff_pair_max = (
        pair_max_cjk
        if pair_max_cjk is not None
        else (
            DEFAULT_QA_BATCH_PAIR_MAX_CJK
            if max_cjk == DEFAULT_QA_BATCH_TRIPLE_MAX_CJK and max_chapters >= 3
            else max_cjk
        )
    )
    batches: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_cjk = 0
    for ch in ordered:
        ch_cjk = max(0, int(ch.get("cjk", 0)))
        cap_for_next = eff_pair_max if len(cur) == 1 else max_cjk
        if cur and (len(cur) >= max_chapters or cur_cjk + ch_cjk > cap_for_next):
            batches.append(cur)
            cur = [ch]
            cur_cjk = ch_cjk
        else:
            cur.append(ch)
            cur_cjk += ch_cjk
    if cur:
        batches.append(cur)

    # Anti-orphan tail rebalance: [3, 1] -> [2, 2], [3, 3, 1] -> [3, 2, 2]
    if len(batches) >= 2 and len(batches[-1]) == 1 and len(batches[-2]) == 3:
        moved = batches[-2][-1]
        if int(moved.get("cjk", 0)) + int(batches[-1][0].get("cjk", 0)) <= eff_pair_max:
            batches[-2].pop()
            batches[-1].insert(0, moved)
    return batches
```
- Add `_format_interleaved_bilingual_with_last_region(raw: str, vi: str) -> tuple[str, str | None]` returning `(text, last_r_id)` (tracking `last_r_id = r_id` inside the `for reg in regions:` loop), and delegate `format_interleaved_bilingual_chapter(raw, vi)` to `_format_interleaved_bilingual_with_last_region(raw, vi)[0]`.
- Add optional kwarg `chapter_revisions: dict[int, str] | None = None` to `run_batched_bilingual_qa`:
  - Save `ch["last_region_id"] = last_r_id` on each chapter dict while building prompts.
  - Inject `<archaic_diction_hints>` when `is_archaic` and `(chapter_revisions or {}).get(ch["chapter_id"], "easy-v2") == "easy-v2"` and `_find_archaic_diction_hints(ch["vi"])` is non-empty.
  - Include `"checked_last_region": "r<N>"` in the JSON schema prompt instruction and note that optional edits on `<archaic_diction_hints>` lines do not need an entry in `defects`.
  - After receiving a batch response, detect `incomplete_chs`:
    - Missing chapter entry when `len(batch) >= 2`
    - Mismatched/missing `checked_last_region` when `len(batch) >= 3` and `ch.get("last_region_id")` is not `None`.
  - For each incomplete chapter, issue 1 single-chapter call `agy_batch_call(single_prompt, model=model, phase=f"final_qa_retry_{cid}")`, accumulate usage/duration/tracer, and merge its returned chapter object into `ch_results[str(cid)]` before validating patches and committing `qa_transaction`.

In `src/dich_truyen_agent/orchestrator/graph.py`:
- Replace the `hasattr(active_quota_guard, "check")` block in `_agy_qa_batch` with:
```python
                        from dich_truyen_agent.orchestrator.quality_agent import (
                            _check_quota,
                        )

                        q_block = _check_quota(
                            active_quota_guard,
                            model,
                            auto_wait_5h=bool(
                                getattr(config, "quota_auto_wait_5h", True)
                            ),
                        )
                        if q_block is not None:
                            return {
                                "status": q_block["status"],
                                "error_code": q_block.get("error_code")
                                or q_block.get("reason"),
                            }
```
- Pass `chapter_revisions` into `run_batched_bilingual_qa(...)`:
```python
                        chapter_revisions={
                            cid: str(
                                (prov_map.get(str(cid)) or {}).get("revision")
                                or "easy-v2"
                            )
                            for cid in easy_cids
                        },
```

- [ ] **Step 4: Run `tests/test_final_qa.py` to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_final_qa.py -q
```
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/dich_truyen_agent/orchestrator/final_qa.py src/dich_truyen_agent/orchestrator/graph.py tests/test_final_qa.py
git commit -m "feat(final-qa): balanced 3-ch parallel batching, checked_last_region retry, soft hints, quota fix"
```

---

### Task 7: Documentation, Runbook, Adapter Sync & Full Offline + CPU Classification Verification

**Files:**
- Modify: `ARCHITECTURE.md`
- Modify: `.harness/source/guides/shared-main-agent.md` (+ run `uv run python tools/sync_harness_adapters.py`)
- Modify: `docs/runbooks/v212-easy-hybrid-and-auto-operations.md`

- [ ] **Step 1: Update architecture, shared guide, and runbook**

Document concisely (with relative links, zero private paths or IDs):
- `easy-v2` as the new default revision for `--engine auto` / `--hybrid-quality-profile easy` while keeping `easy-v1` resume/QA/export compatibility.
- Bundled default `templates/calibration/v2130-gemma4-26b-qat.json` (`v2130-features-v1`, anchor-only OOD gate on `transliteration_dots_per_1k` and `foreign_entities_per_1k`, `cross_reads = 0`).
- Local runtime & calibration preflight pause (`exit_code = 2`, `local_runtime_remediation_required` / `calibration_remediation_required`) and automatic `.env` reload on `--resume`.
- Balanced 3-chapter/2-chapter parallel `final_qa` (`max_workers=5`, anti-orphan tail rebalance, `checked_last_region` retry), soft `<archaic_diction_hints>`, foreign `·` term locking, and `verify_author_note_fidelity`.
- Explicit note that global CLI default stays `--engine agy` until Chặng 2 (`v2.13-acceptance`) passes and unseals chapters `1100–1139`.

- [ ] **Step 2: Sync harness adapters and run full offline quality suite**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python tools/sync_harness_adapters.py
uv lock --check --offline
uv run ruff check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run ruff format --check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py
uv run python tools/sync_harness_adapters.py --check
uv run python tools/check_privacy_hygiene.py
uv run python -m pytest -q
```
Expected: ALL commands exit `0`.

- [ ] **Step 3: Read-only CPU classification check on local books (without touching sealed `1100–1139`)**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"; $env:PYTHONPATH="$PWD\src;$PWD"
uv run python -c "
from pathlib import Path
from dich_truyen_agent.orchestrator.calibration import BUNDLED_DEFAULT_CALIBRATION_DIGEST, BUNDLED_DEFAULT_CALIBRATION_RELPATH, load_calibration
from dich_truyen_agent.orchestrator.difficulty import classify
from dich_truyen_agent.orchestrator.difficulty_features import extract_windows, read_allowed_chapters
from tools.hybrid_benchmark.v2120.manifest import excluded_chapters_for_book
import yaml

cal = load_calibration(Path(BUNDLED_DEFAULT_CALIBRATION_RELPATH), BUNDLED_DEFAULT_CALIBRATION_DIGEST)
anchors = cal['anchors']
for slug in ('gou-zai-chu-sheng-mo-men-dang-ren-cai', 'long-tang-clean-60', 'kiem-lai', 'shu-shi-shou-ce', 'bang-hoc-tap-hogwarts'):
    bdir = Path('books') / slug
    cat = yaml.safe_load((bdir / 'chapters.yaml').read_text(encoding='utf-8')) or {}
    excl = excluded_chapters_for_book(slug)
    cids = [int(e['chapter_id']) for e in (cat.get('chapters') or []) if int(e['chapter_id']) not in excl and (bdir / 'raw' / str(e['raw_filename'])).is_file()]
    if len(cids) > 120:
        step = max(1, (len(cids) - 30) // 3)
        sel = {c for q in range(4) for c in cids[min(len(cids)-30, q*step):min(len(cids)-30, q*step)+30]}
        cids = sorted(sel)
    fmap = {int(e['chapter_id']): str(e['raw_filename']) for e in (cat.get('chapters') or [])}
    rows, _ = read_allowed_chapters(cids, excl, lambda cid: ((bdir / 'raw' / fmap[cid]).read_text(encoding='utf-8'), ''))
    res = classify(extract_windows(rows), anchors)
    print(f'{slug:40s} label={res[\"label\"]:9s} score={res[\"score\"]:.2f} ood={res[\"ood\"][\"triggered\"]} reasons={res[\"ood\"][\"reasons\"]}')
"
```
Expected:
- `gou-zai-chu-sheng-mo-men-dang-ren-cai`: `label=easy`, `ood=False`
- `long-tang-clean-60`: `label=easy`, `ood=False`
- `kiem-lai`: `label=hard`, `ood=False`
- `shu-shi-shou-ce`: `label=uncertain`, `ood=True`
- `bang-hoc-tap-hogwarts`: `label=uncertain`, `ood=True`

- [ ] **Step 4: Commit docs & synced adapters**

```powershell
git add ARCHITECTURE.md .harness/source/guides/shared-main-agent.md docs/runbooks/v212-easy-hybrid-and-auto-operations.md .agents .claude .codex .opencode AGENTS.md CLAUDE.md
git commit -m "docs(v2.13-core): document easy-v2, bundled v2130 OOD calibration, and remediation flow"
```
