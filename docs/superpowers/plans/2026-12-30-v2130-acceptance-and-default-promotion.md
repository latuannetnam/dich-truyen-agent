# v2.13-acceptance (Anti-Overfit Benchmark, Sealed 40-Chapter Continuous & Default Promotion) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the isolated `--suite v2130` benchmark harness (anti-leakage unified exclusions, `easy-v2` execution, `_check_quota` fix, mid-book clone `translated_title` normalization, cross-root `dev` baseline reuse, zero-leakage `4–8` OOD probe), run the 4 sequential acceptance gates (`prepare/calibrate` → `dev 15 + freeze` → fresh `eval 15 + cross 15` → sealed `continuous 40`), publish `docs/benchmarks/2026-12-30-v2130-easy-v2-acceptance.md`, and — strictly if `full_acceptance == True` — promote `--engine auto` and `--hybrid-quality-profile easy` (`easy-v2`) to global `2.13.0` defaults.

**Architecture:** Extends `tools/hybrid_benchmark/v2120/` in-place via `--suite v2120|v2130` while keeping `.tmp-bench/v2120` and all historical `v2.12.0` tests immutable. All new benchmark clones, private blind-grading outputs, and logs stay strictly below `.tmp-bench/v2130/`. `books/*` stays strictly read-only (`Forward-Only Storage Rule`). Every cloud call uses isolated native `agy` (`"useG1Credits": false`) guarded by `UltraQuotaGuard` (`floor_5h = 0.10`, `floor_weekly = 0.10`).

**Tech Stack:** Python 3.13, `uv`, Pydantic v2, `jieba`, `httpx`, `pytest`, `ruff`, LangGraph, `llama-server` (`Gemma-4-26B-A4B-it QAT`), `tools/sync_harness_adapters.py`, `tools/check_privacy_hygiene.py`.

**Shell prefix (all commands on Windows PowerShell):**
```powershell
$env:PYTHONUTF8=1
$env:UV_CACHE_DIR="$PWD\.uv-cache"
```

---

## File Structure Map

| File | Responsibility |
| --- | --- |
| `tools/hybrid_benchmark/v2120/manifest.py` | Add `KIEM_DAO`, `_SUITE_V2130` (10 slices, 85 ch), `suite(name="v2120")`, `manifest_digest(name="v2120")`, union exclusions (`v2120 ∪ v2130 ∪ holdout`, `135` *Cẩu Tại* chapters), and dual-suite dev guard in `authorize_read()`. |
| `tools/hybrid_benchmark/v2120/workspace.py` | Allow clone targets under `.tmp-bench/v2120` or `.tmp-bench/v2130` while strictly barring overlap with `books/`. |
| `tools/hybrid_benchmark/v2120/cli.py` | Add `--suite {v2120,v2130}` (default `"v2120"`) and `dev --reuse-baselines-from <path>`. |
| `tools/hybrid_benchmark/v2120/live_runner.py` | Support `suite_name`, `easy-v2` revision, `_enforce_benchmark_quota()` using `_check_quota`, mid-book clone `translated_title` normalization, cross-root `dev` baseline reuse with SHA-256 verification, deduplicated 4-draft `v2130` dev grading, and production-faithful zero-leakage `source_review` + `4–8` sequential `probe` in `_decide_book_route()`. |
| `tests/test_v2120_manifest.py`, `tests/test_v2130_acceptance_harness.py` | Offline unit tests covering dual-suite manifest, `135`-ch union exclusions, `.tmp-bench/v2130` guard, `easy-v2` runner plumbing, `_enforce_benchmark_quota`, clone `translated_title` normalization, `dev` baseline reuse, and `4–8` OOD probe routing. |
| `templates/calibration/v2130-gemma4-26b-qat.json`, `src/dich_truyen_agent/orchestrator/calibration.py` | Re-calibrated artifact (`cross_reads = 0`, `135` *Cẩu Tại* excluded, `4/4` folds separated) and updated `BUNDLED_DEFAULT_CALIBRATION_DIGEST`. |
| `docs/benchmarks/2026-12-30-v2130-easy-v2-acceptance.md` | Privacy-clean quantitative acceptance report recording all gate outcomes, routing decisions, blind scores, tokens, wall clock, and monitor events. |
| `src/dich_truyen_agent/orchestrator/models.py`, `src/dich_truyen_agent/cli.py`, `pyproject.toml`, `src/dich_truyen_agent/__init__.py`, `uv.lock`, `ARCHITECTURE.md`, `.harness/source/guides/shared-main-agent.md`, `docs/runbooks/v212-easy-hybrid-and-auto-operations.md` | **Conditional (ONLY if `full_acceptance == True`):** Promote `DEFAULT_ENGINE = "auto"`, `DEFAULT_QUALITY_PROFILE = "easy"` (`easy-v2`), bump version to `2.13.0`, preserve legacy `--resume` pinning, sync adapters, and update docs/runbook. |

---

### Task 1: Parameterize `--suite v2120|v2130`, Unify Anti-Leakage Exclusions & Allow `.tmp-bench/v2130`

**Files:**
- Modify: `tools/hybrid_benchmark/v2120/manifest.py`
- Modify: `tools/hybrid_benchmark/v2120/workspace.py`
- Modify: `tools/hybrid_benchmark/v2120/cli.py`
- Test: `tests/test_v2120_manifest.py`, `tests/test_v2120_cli.py`

- [ ] **Step 1: Write failing tests in `tests/test_v2120_manifest.py`**

Append to `tests/test_v2120_manifest.py`:
```python
def test_v2130_suite_union_exclusions_and_historical_digest_stability():
    from tools.hybrid_benchmark.v2120.manifest import (
        CROSS_BOOKS,
        KIEM_DAO,
        manifest_digest,
    )

    assert KIEM_DAO in CROSS_BOOKS
    # Default v2120 signature and digest remain unchanged
    assert manifest_digest() == manifest_digest("v2120")
    assert manifest_digest("v2130") != manifest_digest("v2120")

    sizes = Counter()
    for s in suite("v2130"):
        sizes[s["group"]] += s["end"] - s["start"] + 1
    assert sizes == {"dev": 15, "eval": 15, "cross": 15, "continuous": 40}

    # Union exclusions on GOU_ZAI: 50 holdout + 15 dev + 15 eval v2120 + 15 eval v2130 + 40 continuous = 135
    excl_gz = excluded_chapters_for_book(GOU_ZAI)
    assert len(excl_gz) == 135
    for cid in (220, 224, 950, 954, 1320, 1324, 100, 800, 1400, 1100, 1139, 1494):
        assert cid in excl_gz

    # Fresh v2130 eval slices are also blocked during dev phase
    assert not authorize_read(GOU_ZAI, 220, "raw", "dev", {})
    assert not authorize_read(GOU_ZAI, 950, "raw", "dev", {})
    assert not authorize_read(GOU_ZAI, 1320, "raw", "dev", {})
    assert not authorize_read(KIEM_DAO, 4, "raw", "calibrate", {})

    with pytest.raises(ValueError, match="unknown suite"):
        suite("v9999")
```

- [ ] **Step 2: Run test to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_v2120_manifest.py::test_v2130_suite_union_exclusions_and_historical_digest_stability -v
```
Expected: FAIL (`ImportError: cannot import name 'KIEM_DAO'`).

- [ ] **Step 3: Implement minimal edits in `manifest.py`, `workspace.py`, and `cli.py`**

In `tools/hybrid_benchmark/v2120/manifest.py`:
- Add `KIEM_DAO = "kiem-dao-de-nhat-tien"` and update `CROSS_BOOKS`:
```python
KIEM_DAO = "kiem-dao-de-nhat-tien"
CROSS_BOOKS: frozenset[str] = frozenset({KHAI_CUC, KIEM_DAO, MO_RI, SHU_SHI})
VALID_SUITES: tuple[str, ...] = ("v2120", "v2130")
```
- Rename `_SUITE` to `_SUITE_V2120`, keep `_SUITE = _SUITE_V2120`, and add `_SUITE_V2130`:
```python
_SUITE_V2130: tuple[dict[str, Any], ...] = (
    # dev (15)
    {
        "key": "gz_dev_early",
        "book": GOU_ZAI,
        "group": "dev",
        "start": 4,
        "end": 8,
        "predecessor": 3,
        "snapshot": 3,
        "notes": (),
    },
    {
        "key": "gz_dev_long",
        "book": GOU_ZAI,
        "group": "dev",
        "start": 670,
        "end": 674,
        "predecessor": 669,
        "snapshot": 640,
        "notes": (),
    },
    {
        "key": "gz_dev_probe",
        "book": GOU_ZAI,
        "group": "dev",
        "start": 1450,
        "end": 1454,
        "predecessor": 1449,
        "snapshot": 1420,
        "notes": (1453,),
    },
    # eval fresh (15)
    {
        "key": "gz_eval_v2_early",
        "book": GOU_ZAI,
        "group": "eval",
        "start": 220,
        "end": 224,
        "predecessor": 219,
        "snapshot": 190,
        "notes": (),
    },
    {
        "key": "gz_eval_v2_mid",
        "book": GOU_ZAI,
        "group": "eval",
        "start": 950,
        "end": 954,
        "predecessor": 949,
        "snapshot": 920,
        "notes": (),
    },
    {
        "key": "gz_eval_v2_late",
        "book": GOU_ZAI,
        "group": "eval",
        "start": 1320,
        "end": 1324,
        "predecessor": 1319,
        "snapshot": 1290,
        "notes": (),
    },
    # cross fresh (15)
    {
        "key": "kd_cross_early",
        "book": KIEM_DAO,
        "group": "cross",
        "start": 4,
        "end": 8,
        "predecessor": 3,
        "snapshot": 1,
        "notes": (),
    },
    {
        "key": "mr_cross_mid",
        "book": MO_RI,
        "group": "cross",
        "start": 600,
        "end": 604,
        "predecessor": 599,
        "snapshot": 569,
        "notes": (),
    },
    {
        "key": "ss_cross_ood",
        "book": SHU_SHI,
        "group": "cross",
        "start": 890,
        "end": 894,
        "predecessor": 889,
        "snapshot": 860,
        "notes": (),
    },
    # continuous sealed (40)
    {
        "key": "gz_continuous_40",
        "book": GOU_ZAI,
        "group": "continuous",
        "start": 1100,
        "end": 1139,
        "predecessor": 1099,
        "snapshot": 1099,
        "notes": (),
    },
)
_SUITES: dict[str, tuple[dict[str, Any], ...]] = {
    "v2120": _SUITE_V2120,
    "v2130": _SUITE_V2130,
}


def suite(name: str = "v2120") -> tuple[dict[str, Any], ...]:
    """Return immutable copies of the 10 slices for the named benchmark suite."""
    if name not in _SUITES:
        raise ValueError(f"unknown suite {name!r}; expected one of {VALID_SUITES}")
    return tuple(dict(row) for row in _SUITES[name])


def excluded_chapters_for_book(book: str) -> set[int]:
    """Return union of ALL excluded chapters: Phase 3 holdouts + v2.12 + v2.13 slices."""
    excluded: set[int] = set()
    for lo, hi in HOLDOUT_RANGES.get(book, ()):
        excluded.update(range(lo, hi + 1))
    for spec in (*_SUITE_V2120, *_SUITE_V2130):
        if spec["book"] == book:
            excluded.update(range(spec["start"], spec["end"] + 1))
    return excluded


def manifest_digest(name: str = "v2120") -> str:
    if name not in _SUITES:
        raise ValueError(f"unknown suite {name!r}; expected one of {VALID_SUITES}")
    raw = json.dumps(_SUITES[name], sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def _in_slice_range(book: str, chapter: int, group: str) -> bool:
    return any(
        s["book"] == book and s["group"] == group and s["start"] <= chapter <= s["end"]
        for s in (*_SUITE_V2120, *_SUITE_V2130)
    )
```

In `tools/hybrid_benchmark/v2120/workspace.py`:
```python
def check_target(source: Path, root: Path, target: Path) -> Path:
    """Validate benchmark clone target under .tmp-bench/{v2120,v2130} without touching books/."""
    allowed_bases = (
        _straight(PROJECT_ROOT / ".tmp-bench" / "v2120"),
        _straight(PROJECT_ROOT / ".tmp-bench" / "v2130"),
    )
    root_abs = _straight(root)
    target_abs = _straight(target)
    if (
        not any(root_abs.is_relative_to(base) for base in allowed_bases)
        or target_abs == root_abs
        or not target_abs.is_relative_to(root_abs)
    ):
        raise ValueError(
            "benchmark target must reside strictly below .tmp-bench/v2120 or .tmp-bench/v2130"
        )
    src_resolved = Path(source).resolve()
    if _overlap(root_abs, src_resolved) or _overlap(target_abs, PROJECT_ROOT / "books"):
        raise ValueError("benchmark target overlaps protected books directory")
    if target_abs.exists() or target_abs.is_symlink():
        raise ValueError("benchmark target already exists")
    return target_abs
```

In `tools/hybrid_benchmark/v2120/cli.py`:
- Update `_stage_prepare(root: Path, books: Path, suite_name: str = "v2120")` and `_stage_offline_check(root: Path, suite_name: str = "v2120")` to call `suite(suite_name)` and `manifest_digest(suite_name)`.
- Add on `parser`:
```python
    parser.add_argument(
        "--suite", choices=("v2120", "v2130"), default="v2120", help="Benchmark slice suite"
    )
```
- Add on `p_dev`:
```python
    p_dev.add_argument("--reuse-baselines-from", type=Path, default=None)
```
- Forward `suite_name=args.suite` into `_stage_prepare`, `_stage_offline_check`, `freeze` (`manifest_digest(args.suite)`), `run_dev_15(..., suite_name=args.suite, reuse_baselines_from=getattr(args, "reuse_baselines_from", None))`, `run_eval_and_cross(..., suite_name=args.suite)`, and `run_continuous_40(..., suite_name=args.suite)`.

- [ ] **Step 4: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_v2120_manifest.py tests/test_v2120_cli.py -q
```
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```powershell
git add tools/hybrid_benchmark/v2120/manifest.py tools/hybrid_benchmark/v2120/workspace.py tools/hybrid_benchmark/v2120/cli.py tests/test_v2120_manifest.py tests/test_v2120_cli.py
git commit -m "feat(bench): add --suite v2130 with union anti-leakage exclusions and .tmp-bench/v2130"
```

---

### Task 2: Upgrade `live_runner.py` for `easy-v2`, `_check_quota`, Mid-Book Clone Normalization, `dev` Baseline Reuse & `4–8` OOD Probe

**Files:**
- Modify: `tools/hybrid_benchmark/v2120/live_runner.py`
- Create: `tests/test_v2130_acceptance_harness.py`

- [ ] **Step 1: Write failing tests in `tests/test_v2130_acceptance_harness.py`**

Create `tests/test_v2130_acceptance_harness.py`:
```python
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from dich_truyen_agent.storage import sha256_file
from tools.hybrid_benchmark.v2120.live_runner import (
    _decide_book_route,
    _enforce_benchmark_quota,
    _prepare_orchestrator_branch_clone,
)
from tools.hybrid_benchmark.v2120.manifest import SHU_SHI


def test_enforce_benchmark_quota_uses_probe_and_evaluate():
    class _ProbeOnlyGuard:
        def __init__(self, action: str):
            self.action = action
            self.probed = 0

        def probe(self):
            self.probed += 1
            return {"snapshot": True}

        def evaluate(self, _snapshot, *, model: str):
            return SimpleNamespace(
                action=self.action, reason="floor_hit", reset_time=None
            )

    ok_guard = _ProbeOnlyGuard("proceed")
    _enforce_benchmark_quota(ok_guard, "gemini-4-neon-medium")
    assert ok_guard.probed == 1

    pause_guard = _ProbeOnlyGuard("pause_weekly")
    with pytest.raises(RuntimeError, match="quota_paused"):
        _enforce_benchmark_quota(pause_guard, "gemini-4-neon-medium")
    assert pause_guard.probed == 1


def test_prepare_branch_clone_populates_translated_title_only_on_mid_book_clone(
    tmp_path: Path,
):
    src = tmp_path / "src_slice"
    (src / "raw").mkdir(parents=True)
    (src / "translations").mkdir(parents=True)
    (src / "reports").mkdir(parents=True)
    (src / "book.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "book_slug": "shu-shi-shou-ce",
                "title": "术师手册",
                "author": "听日",
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    rows = []
    for cid in (889, 890, 891):
        rf = src / "raw" / f"chuong-{cid:04d}.txt"
        rf.write_text(f"第{cid}章\n正文", encoding="utf-8")
        rows.append(
            {
                "chapter_id": cid,
                "original_title": f"C{cid}",
                "raw_filename": rf.name,
                "translation_filename": rf.name,
            }
        )
    (src / "chapters.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": rows}), encoding="utf-8"
    )

    br = _prepare_orchestrator_branch_clone(src, tmp_path / "branch-A")
    cloned_meta = yaml.safe_load((br / "book.yaml").read_text(encoding="utf-8"))
    assert cloned_meta["translated_title"] == "术师手册"
    assert cloned_meta["translated_author"] == "听日"
    # Original source book.yaml remains untouched
    orig_meta = yaml.safe_load((src / "book.yaml").read_text(encoding="utf-8"))
    assert "translated_title" not in orig_meta


def test_decide_book_route_v2130_runs_source_review_and_non_leaking_probe_4_to_8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tools.hybrid_benchmark.v2120 import live_runner

    books = tmp_path / "books"
    bdir = books / SHU_SHI
    (bdir / "raw").mkdir(parents=True)
    (bdir / "translations").mkdir(parents=True)
    (bdir / "checkpoints" / "glossary-snapshots").mkdir(parents=True)
    (bdir / "book.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "book_slug": SHU_SHI, "title": "术师手册"}, allow_unicode=True),
        encoding="utf-8",
    )
    (bdir / "style.yaml").write_text("name: tien_hiep\ntone: archaic\n", encoding="utf-8")

    cat_rows, st_rows = [], []
    cids = list(range(1, 9)) + [890, 891, 892, 893, 894]
    for cid in cids:
        rf = bdir / "raw" / f"chuong-{cid:04d}.txt"
        tf = bdir / "translations" / f"chuong-{cid:04d}.txt"
        rf.write_text(f"第{cid}章\n亚修·希斯推开学院大门。", encoding="utf-8")
        tf.write_text(f"# Chương {cid}: Test\n\nÁ Tu · Hi Tư đẩy cửa.", encoding="utf-8")
        cat_rows.append(
            {
                "chapter_id": cid,
                "original_title": f"C{cid}",
                "raw_filename": rf.name,
                "translation_filename": tf.name,
            }
        )
        st_rows.append(
            {
                "chapter_id": cid,
                "raw": {"status": "completed", "sha256": sha256_file(rf)},
                "translation": {"status": "completed", "sha256": sha256_file(tf)},
            }
        )
    (bdir / "chapters.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": cat_rows}), encoding="utf-8"
    )
    (bdir / "state.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": st_rows}), encoding="utf-8"
    )
    (bdir / "checkpoints" / "glossary-snapshots" / "chapter-0003.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "terms": {}}), encoding="utf-8"
    )

    # Force classify -> uncertain (simulating OOD gate trigger)
    monkeypatch.setattr(
        live_runner,
        "classify",
        lambda _w, _a: {
            "label": "uncertain",
            "score": 12.25,
            "prose_count": 120,
            "ood": {"triggered": True, "reasons": ["transliteration_dots"]},
        },
    )

    phases: list[str] = []

    def fake_agy(prompt: str, *, model: str, phase: str):
        phases.append(phase)
        if phase.startswith("source_review_"):
            assert "第890章" not in prompt
            return (
                json.dumps(
                    {
                        "role": "source",
                        "label": "uncertain",
                        "confidence": "medium",
                        "insufficient_data": False,
                        "sample_ids": [],
                    }
                ),
                {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 20},
                0.1,
            )
        cid = int(phase.rsplit("ch", 1)[1])
        return (
            json.dumps(
                {
                    "role": "probe",
                    "chapter_id": cid,
                    "local_score": 8.0,
                    "hybrid_score": 8.5,
                    "final_errors": 0,
                    "note_passed": True,
                }
            ),
            {"input_tokens": 80, "cache_read_tokens": 0, "output_tokens": 20},
            0.1,
        )

    class _FakeLocal:
        def _chat_complete(self, _msgs, **_kw):
            return SimpleNamespace(content="# Chương X: Thử\n\nNội dung dịch thử.")

        def _ensure_cjk_logit_bias(self):
            return {}

    res = _decide_book_route(
        books,
        SHU_SHI,
        [{"key": "ss_cross_ood", "book": SHU_SHI, "group": "cross", "start": 890, "end": 894, "predecessor": 889, "snapshot": 860}],
        anchors={"digest": "d", "feature_version": "v2130-features-v1"},
        locks={"eval_open": True, "freeze_digest": "f"},
        agy_call=fake_agy,
        local=_FakeLocal(),
        models={"escalation": "gemini-4-neon-medium", "global": "gemini-4-neon-high"},
        suite_name="v2130",
        out_root=tmp_path / "bench",
        use_orchestrator=False,
    )
    assert res["router_choice"] == "hybrid"
    assert res["ood"]["triggered"] is True
    assert f"source_review_{SHU_SHI}" in phases
    probe_phases = [p for p in phases if p.startswith(f"probe_{SHU_SHI}_ch")]
    assert len(probe_phases) == 5
    assert all(int(p.rsplit("ch", 1)[1]) in range(4, 9) for p in probe_phases)
    assert res["probe_tokens"] == 120 + 5 * 100
```

- [ ] **Step 2: Run test to verify failure**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_v2130_acceptance_harness.py -v
```
Expected: FAIL (`ImportError: cannot import name '_enforce_benchmark_quota'`).

- [ ] **Step 3: Implement minimal edits in `tools/hybrid_benchmark/v2120/live_runner.py`**

1. Add `_enforce_benchmark_quota(guard, model)`:
```python
def _enforce_benchmark_quota(guard: Any, model: str) -> None:
    """Enforce UltraQuotaGuard via _check_quota (probe + evaluate)."""
    if guard is None:
        return
    from dich_truyen_agent.orchestrator.quality_agent import _check_quota

    while True:
        q_block = _check_quota(guard, model, auto_wait_5h=True)
        if q_block is None:
            return
        if q_block.get("status") == "quota_wait_5h":
            reset_dt = _parse_iso_dt(q_block.get("reset_time"))
            if reset_dt is not None:
                wait_s = max(5.0, (reset_dt - datetime.now(UTC)).total_seconds() + 5.0)
                time.sleep(min(wait_s, 18_000.0))
                continue
        raise RuntimeError(
            f"quota_paused:{q_block.get('error_code') or q_block.get('status')}:{q_block.get('reason')}"
        )
```
Replace all 3 `if guard is not None and hasattr(guard, "check"):` blocks in `run_dev_15`, `run_eval_and_cross`, and `run_continuous_40` with `_enforce_benchmark_quota(guard, model)`.

2. In `_prepare_orchestrator_branch_clone(slice_clone, branch_ws)`:
   Load `chapters.yaml` first, compute `cids = sorted(int(e["chapter_id"]) for e in (cat.get("chapters") or []) if isinstance(e, dict) and e.get("chapter_id") is not None)`, and when `len(cids) >= 2 and cids[1] > 1`, fill missing `translated_title` (and `translated_author` if `author` exists) inside the **clone's** `book.yaml` only:
```python
    is_mid_book = len(cids) >= 2 and cids[1] > 1
    if book_yaml.is_file():
        bdata = yaml.safe_load(book_yaml.read_text(encoding="utf-8")) or {}
        if isinstance(bdata, dict):
            bdata["scope_managed"] = False
            if is_mid_book and not str(bdata.get("translated_title") or "").strip():
                bdata["translated_title"] = str(
                    bdata.get("title") or bdata.get("book_slug") or "Benchmark Slice"
                )
                if bdata.get("author") and not str(bdata.get("translated_author") or "").strip():
                    bdata["translated_author"] = str(bdata["author"])
            book_yaml.write_text(
                yaml.safe_dump(bdata, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
```

3. Add `suite_name: str = "v2120"` (defaulting to `"v2120"`) and `easy_revision = "easy-v2" if suite_name == "v2130" else "easy-v1"` to `run_dev_15` (plus `reuse_baselines_from: Path | None = None`), `_run_slices_stage`, `run_eval_and_cross`, and `run_continuous_40`:
   - Pass `hybrid_quality_revision=easy_revision` to every `BookOrchestrator` `easy` translate & QA call.
   - Replace `suite()` calls with `suite(suite_name)`.
   - In `run_dev_15`, when `reuse_baselines_from is not None and not ckpt_path.is_file()`:
     - Read `src_dev = Path(reuse_baselines_from) / "dev"` and `src_ckpt = src_dev / "dev_checkpoint.json"`.
     - Raise `ValueError` if missing, and verify every `dev` slice chapter's raw SHA-256 on disk matches `books/<book>/state.yaml`.
     - Copy `dev_checkpoint.json`, `private/{key}-labels.json`, `private/A`, and `private/L0` into `dev_dir`, and set `reuse_baselines = True`.
   - In `run_dev_15` step `# 5. Isolated blind grading`: when `suite_name == "v2130"`, grade `{"L0": ..., "A": ..., "selective_L": ..., "selective_H": ...}` (4 drafts once) and alias `graded["full_L"] = graded["selective_L"]` and `graded["full_H"] = graded["selective_H"]`.

4. Upgrade `_decide_book_route(..., suite_name: str = "v2120", out_root: Path | None = None, use_orchestrator: bool = False)` so that when `suite_name == "v2130"` and `label == "uncertain"`:
   - Import `evaluate_probe_results` and `select_source_samples` from `dich_truyen_agent.orchestrator.book_router`.
   - Exclude evaluation slice IDs (`eval_cids`) before calling `select_source_samples(...)`.
   - Run `source_review` (`phase=f"source_review_{book}"`); accumulate `probe_tok` and `probe_sec`. If `insufficient_data` or (`label == "hard"` and `confidence == "high"`), return `router_choice = "agy"`.
   - Run sequential 5-chapter probe on `4..8` (`predecessor=3`, `snapshot=3`) in a disposable clone under `(out_root or Path(tempfile.gettempdir())) / "eval" / "probe_clones" / book` using `BookOrchestrator` `easy-v2` (when `use_orchestrator` is True) or `plan_easy` + `local._chat_complete` (when mocked in tests). Score each chapter `4..8` via `agy_call` (`phase=f"probe_{book}_ch{cid}"`), accumulate usage/elapsed, and run `evaluate_probe_results(probe_rows)`. Return `ood`, `source_review`, and `probe_verdict` fields in the decision dict.

- [ ] **Step 4: Run tests to verify pass**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_v2130_acceptance_harness.py tests/test_v2120_live_runner.py -q
```
Expected: ALL PASS.

- [ ] **Step 5: Commit**

```powershell
git add tools/hybrid_benchmark/v2120/live_runner.py tests/test_v2130_acceptance_harness.py
git commit -m "feat(bench): upgrade live_runner for easy-v2, quota guard, dev reuse, and 4-8 OOD probe"
```

---

### Task 3: Gate 0 (CPU Offline) — Re-Calibrate `v2130-gemma4-26b-qat.json` (`135` Excluded *Cẩu Tại* Chapters) & Prepare `.tmp-bench/v2130`

**Files:**
- Modify: `templates/calibration/v2130-gemma4-26b-qat.json`
- Modify: `src/dich_truyen_agent/orchestrator/calibration.py`
- Modify: `ARCHITECTURE.md`, `docs/runbooks/v212-easy-hybrid-and-auto-operations.md` (if referencing old digest)

- [ ] **Step 1: Run `prepare`, `calibrate`, and `offline-check` for `--suite v2130`**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2130 --suite v2130 prepare --books books && `
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2130 --suite v2130 calibrate --books books && `
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2130 --suite v2130 offline-check
```
Expected:
- `prepare`: `"ok": true`, `"raw_text_read": false`, `"group_sizes": {"dev": 15, "eval": 15, "cross": 15, "continuous": 40}`
- `calibrate`: `"cross_reads": 0`, `"separates_anchors": true`, `"excluded_counts": {"easy": 135, "hard": 73}`, `4/4` folds `"separated": true`
- `offline-check`: `"offline_ok": true`, `"sealed_reads_blocked": true`

- [ ] **Step 2: Copy artifact to `templates/calibration/v2130-gemma4-26b-qat.json` & update `BUNDLED_DEFAULT_CALIBRATION_DIGEST`**

Copy `.tmp-bench/v2130/calibration.json` → `templates/calibration/v2130-gemma4-26b-qat.json`, update `BUNDLED_DEFAULT_CALIBRATION_DIGEST` in `src/dich_truyen_agent/orchestrator/calibration.py` (plus any digest reference in `ARCHITECTURE.md` / `docs/runbooks/v212-easy-hybrid-and-auto-operations.md` to match the new 64-hex digest).

- [ ] **Step 3: Verify tests, ruff, privacy hygiene & commit**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m pytest tests/test_v2120_calibration.py tests/test_v2120_manifest.py tests/test_v2130_acceptance_harness.py tests/test_local_runtime_preflight.py -q && `
uv run ruff check src tests tools/hybrid_benchmark/v2120 && `
uv run python tools/check_privacy_hygiene.py && `
git add templates/calibration/v2130-gemma4-26b-qat.json src/dich_truyen_agent/orchestrator/calibration.py ARCHITECTURE.md docs/runbooks/v212-easy-hybrid-and-auto-operations.md && `
git commit -m "chore(calibration): recalibrate v2130 artifact with union v2120+v2130 exclusions"
```
Expected: ALL PASS and clean commit.

---

### Task 4: Gate 1 (Live GPU + `agy`) — Run `dev` 15 (`easy-v2`, Reusing `A`/`L0`) & Seal `.tmp-bench/v2130/freeze.json`

- [ ] **Step 1: Confirm GPU readiness & check/stop competing WSL Docker GPU containers**

Run:
```powershell
$env:PYTHONUTF8=1
Get-Process llama-server -ErrorAction SilentlyContinue
nvidia-smi --query-gpu=name,memory.used,memory.free,utilization.gpu --format=csv,noheader
wsl -e sh -c "docker ps --format '{{.ID}} {{.Names}}'" 2>$null
```
If any WSL Docker container holds GPU VRAM, stop it (`docker stop <id>`) and do NOT restart it after the benchmark completes.

- [ ] **Step 2: Run `dev` 15 with `--suite v2130 --reuse-baselines-from .tmp-bench/v2120 --confirm-gpu`**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2130 --suite v2130 dev --books books --reuse-baselines-from .tmp-bench/v2120 --confirm-gpu
```
Verify `NO_LLAMA_SERVER`:
```powershell
if (Get-Process llama-server -ErrorAction SilentlyContinue) { "LLAMA_STILL_RUNNING" } else { "NO_LLAMA_SERVER" }
```

- [ ] **Step 3: Inspect numeric `dev_metrics.json` & freeze if `passes(dev_metrics) == True`**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -c "
import json
from pathlib import Path
from tools.hybrid_benchmark.v2120.score import passes
m = json.loads(Path('.tmp-bench/v2130/dev_metrics.json').read_text(encoding='utf-8'))
print(json.dumps({k: m.get(k) for k in ('passed','local','hybrid','agy','L0_mean','cost_ratio','throughput_ratio','errors','agy_errors','failed_notes','qa_errors','brackets_failed','ch_1453_label','ch_1450_brackets_ok','server_stopped')}, indent=2))
print('PASSES=', passes(m))
"
```
**Hard Gate:** ONLY if `PASSES= True`, run:
```powershell
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2130 --suite v2130 freeze
```
If `PASSES= False`, **STOP** immediately and report metrics — do NOT run `freeze` or open fresh `eval`/`cross`.

---

### Task 5: Gate 2 (Live GPU + `agy`) — Run Fresh 30-Chapter `eval + cross` (`--suite v2130`)

- [ ] **Step 1: Verify GPU free VRAM & run `eval --suite v2130 --confirm-gpu`**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
nvidia-smi --query-gpu=name,memory.used,memory.free,utilization.gpu --format=csv,noheader
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2130 --suite v2130 eval --books books --confirm-gpu
if (Get-Process llama-server -ErrorAction SilentlyContinue) { "LLAMA_STILL_RUNNING" } else { "NO_LLAMA_SERVER" }
```

- [ ] **Step 2: Inspect numeric `router_decisions.json`, `eval_metrics.json`, `cross_metrics.json` & evaluate `main_45_pass`**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -c "
import json
from pathlib import Path
from tools.hybrid_benchmark.v2120.score import release_decision
r = Path('.tmp-bench/v2130')
print('--- ROUTER ---')
print((r / 'router_decisions.json').read_text(encoding='utf-8'))
gm = json.loads((r / 'group_metrics.json').read_text(encoding='utf-8'))
print('--- EVAL ---')
print(json.dumps(gm.get('eval'), indent=2))
print('--- CROSS ---')
print(json.dumps(gm.get('cross'), indent=2))
print('--- DECISION ---')
print(json.dumps(release_decision(gm), indent=2))
"
```
**Hard Unsealing Gate:**
- If `main_45_pass == True` (`can_open_continuous == True`): proceed to Task 6!
- If `main_45_pass == False`: **STOP BEFORE TASK 6** (keep `1100–1139` sealed, skip Task 6 and default promotion in Task 7, write honest `not_accepted` benchmark report only).

---

### Task 6: Gate 3 (Conditional on `main_45_pass == True`) — Unseal & Run 40-Chapter `continuous` (`1100–1139`)

- [ ] **Step 1: Verify GPU free VRAM & run `continuous --suite v2130 --confirm-gpu`**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
nvidia-smi --query-gpu=name,memory.used,memory.free,utilization.gpu --format=csv,noheader
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2130 --suite v2130 continuous --books books --confirm-gpu
if (Get-Process llama-server -ErrorAction SilentlyContinue) { "LLAMA_STILL_RUNNING" } else { "NO_LLAMA_SERVER" }
```

- [ ] **Step 2: Run `report` and inspect numeric `continuous_metrics.json` + `easy_monitor` milestone events**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv run python -m tools.hybrid_benchmark.v2120.cli --root .tmp-bench/v2130 --suite v2130 report
uv run python -c "
import json
from pathlib import Path
for p in sorted(Path('.tmp-bench/v2130/continuous/clones').glob('**/routing.jsonl')):
    for ln in p.read_text(encoding='utf-8').splitlines():
        if 'monitor' in ln or 'confirm' in ln or 'lock' in ln:
            print(ln)
"
```

---

### Task 7: Publish Benchmark Report & Promote Global `v2.13.0` Defaults (Strictly If `full_acceptance == True`)

**Files:**
- Create: `docs/benchmarks/2026-12-30-v2130-easy-v2-acceptance.md`
- Modify (ONLY if `full_acceptance == True`): `pyproject.toml`, `src/dich_truyen_agent/__init__.py`, `uv.lock`, `src/dich_truyen_agent/orchestrator/models.py`, `src/dich_truyen_agent/cli.py`, `ARCHITECTURE.md`, `.harness/source/guides/shared-main-agent.md` (+ `tools/sync_harness_adapters.py`), `docs/runbooks/v212-easy-hybrid-and-auto-operations.md`, and default-sensitive tests (`tests/test_orchestrator_models.py`, `tests/test_orchestrator_policy_resume.py`, `tests/test_orchestrator_cli.py`, `tests/test_hybrid_orchestrator.py`).

- [ ] **Step 1: Write `docs/benchmarks/2026-12-30-v2130-easy-v2-acceptance.md` (content-free, privacy-clean)**

Include exact `manifest_digest`, `calibration_digest`, `freeze_digest`, `router_decisions`, `dev` (15), fresh `eval` (15), fresh `cross` (15), `continuous` (40 — or state `CHƯA MỞ` if stopped at Gate 2), `easy_monitor` milestone events (`ch. 1119`, `ch. 1139`), exact `release_decision`, and final verdict. Zero chapter prose, zero OS usernames, zero machine-specific paths.

- [ ] **Step 2: (ONLY IF `full_acceptance == True`) Promote `--engine auto` & `--hybrid-quality-profile easy` (`easy-v2`) to `2.13.0` Defaults**

1. In `src/dich_truyen_agent/orchestrator/models.py`:
   - Add `DEFAULT_ENGINE = "auto"` and set `DEFAULT_QUALITY_PROFILE = "easy"`.
   - Keep `quality_snapshot(policy)` defaulting missing `hybrid_quality_profile` to `"legacy"` so historical `--resume` workspaces never drift.
   - In `resolve_easy_policy(saved, overrides, *, resume, env_file=None)`:
     - Keep `saved_req = saved.get("requested_engine") or saved.get("engine") or "agy"` when `resume=True`; use `DEFAULT_ENGINE` (`"auto"`) when `resume=False`.
     - When `resume=True` and `saved.get("hybrid_quality_profile")` is absent, keep `"legacy"`.
   - In `OrchestratorConfig`: set `engine: Literal["agy", "hybrid", "auto"] = DEFAULT_ENGINE`, `hybrid_quality_profile: str = DEFAULT_QUALITY_PROFILE`, `hybrid_quality_revision: str = QUALITY_REVISIONS[DEFAULT_QUALITY_PROFILE]`; update `resolve_hybrid_settings()` line 743 fallback to `DEFAULT_ENGINE`.
2. Bump package version to **`2.13.0`**:
   - `pyproject.toml`: `version = "2.13.0"`
   - `src/dich_truyen_agent/__init__.py`: `__version__ = "2.13.0"`
   - `ARCHITECTURE.md`: update header to `Translation Orchestration Architecture v2.13` and add `- **v2.13 - ...**` bullet + link `docs/benchmarks/2026-12-30-v2130-easy-v2-acceptance.md`.
   - `.harness/source/guides/shared-main-agent.md`: update `(`v2.13` / ...`, update default engine/profile docs, link `docs/benchmarks/2026-12-30-v2130-easy-v2-acceptance.md`.
   - Run `uv lock --offline` and `uv run python tools/sync_harness_adapters.py`.
3. Update default-sensitive tests (`tests/test_orchestrator_models.py`, `tests/test_orchestrator_policy_resume.py`, `tests/test_orchestrator_cli.py`, `tests/test_hybrid_orchestrator.py`) and add explicit legacy-resume regression test verifying a saved run without `requested_engine`/`hybrid_quality_profile` resumes as `"agy"` / `"legacy-v2112"`.

- [ ] **Step 3: Run full 6-gate offline verification & commit**

Run:
```powershell
$env:PYTHONUTF8=1; $env:UV_CACHE_DIR="$PWD\.uv-cache"
uv lock --check --offline && `
uv run ruff check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py tools/hybrid_benchmark/v2120 && `
uv run ruff format --check src tests main.py tools/sync_harness_adapters.py tools/check_privacy_hygiene.py .agents/hooks/check_external_llm.py .claude/hooks/check_external_llm.py tools/hybrid_benchmark/v2120 && `
uv run python tools/sync_harness_adapters.py --check && `
uv run python tools/check_privacy_hygiene.py && `
uv run python -m pytest -q
```
Expected: ALL 6 checks exit `0`. Commit the benchmark report (and, if `full_acceptance == True`, the `v2.13.0` default-promotion & version-bump changes) cleanly on `main`.
