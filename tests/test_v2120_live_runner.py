from __future__ import annotations

import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import yaml

from dich_truyen_agent.storage import sha256_file
from tools.hybrid_benchmark.score import NOTE_CHECKS
from tools.hybrid_benchmark.v2120.cli import main
from tools.hybrid_benchmark.v2120.live_runner import run_dev_15
from tools.hybrid_benchmark.v2120.manifest import GOU_ZAI, suite
from tools.hybrid_benchmark.v2120.workspace import PROJECT_ROOT


def _make_dev_books(base: Path) -> Path:
    bdir = base / GOU_ZAI
    (bdir / "raw").mkdir(parents=True, exist_ok=True)
    (bdir / "translations").mkdir(parents=True, exist_ok=True)
    (bdir / "checkpoints" / "glossary-snapshots").mkdir(parents=True, exist_ok=True)
    (bdir / "book.yaml").write_text(
        f"book_slug: {GOU_ZAI}\ntitle: Test\nsource_url: http://example.com/{GOU_ZAI}\n",
        encoding="utf-8",
    )
    (bdir / "style.yaml").write_text(
        "name: tien_hiep\ndescription: Tiên hiệp\ntone: archaic\n",
        encoding="utf-8",
    )

    ids: set[int] = set()
    for s in suite():
        if s["group"] == "dev":
            ids.add(s["predecessor"])
            ids.update(range(s["start"], s["end"] + 1))
            snap = (
                bdir
                / "checkpoints"
                / "glossary-snapshots"
                / f"chapter-{s['snapshot']:04d}.yaml"
            )
            snap.write_text(
                yaml.safe_dump({"schema_version": 1, "terms": {}}), encoding="utf-8"
            )

    cat_rows = []
    state_rows = []
    for cid in sorted(ids):
        rf = bdir / "raw" / f"chuong-{cid:04d}.txt"
        tf = bdir / "translations" / f"chuong-{cid:04d}.txt"
        if cid == 1453:
            rf.write_text("请假条\n今天休息一天。", encoding="utf-8")
        else:
            rf.write_text(f"第{cid}章\n林青走进山门。", encoding="utf-8")
        tf.write_text(f"# Chương {cid}: T\n\nLâm Thanh bước vào.", encoding="utf-8")
        cat_rows.append(
            {
                "chapter_id": cid,
                "slug": f"chuong-{cid:04d}",
                "source_url": f"http://example.com/{cid}",
                "original_title": f"C{cid}",
                "raw_filename": rf.name,
                "translation_filename": tf.name,
            }
        )
        state_rows.append(
            {
                "chapter_id": cid,
                "raw": {
                    "status": "completed",
                    "canonical_path": f"raw/{rf.name}",
                    "sha256": sha256_file(rf),
                },
                "translation": {
                    "status": "completed",
                    "canonical_path": f"translations/{tf.name}",
                    "sha256": sha256_file(tf),
                },
            }
        )
    (bdir / "chapters.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": cat_rows}), encoding="utf-8"
    )
    (bdir / "state.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": state_rows}), encoding="utf-8"
    )
    return base


class FakeLlamaManager:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0
        self.owned_process = True

    def is_healthy(self) -> bool:
        return False

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1


class FakeLocalRunner:
    def translate_text(self, *, chapter_id: int, **_kwargs):
        return SimpleNamespace(
            content=f"# Chương {chapter_id}: T\n\nLâm Thanh bước vào sơn môn."
        )

    def _chat_complete(self, _messages, **_kwargs):
        return SimpleNamespace(content="# Chương X: T\n\nLâm Thanh bước vào sơn môn.")

    def _ensure_cjk_logit_bias(self):
        return None

    def audit_bilingual(self, payload: dict, *, max_tokens: int):
        return SimpleNamespace(
            content=json.dumps(
                {
                    "chapter_id": payload["chapter_id"],
                    "candidate_hash": payload["candidate_hash"],
                    "checked_ids": payload["checked_ids"],
                    "findings": [],
                }
            ),
            finish_reason="stop",
            usage={"input_tokens": 20, "output_tokens": 10},
        )


def test_dev_without_confirm_gpu_pauses(tmp_path: Path):
    root = tmp_path / "bench"
    root.mkdir()
    (root / "calibration.json").write_text(
        json.dumps({"separates_anchors": True, "digest": "d"}), encoding="utf-8"
    )
    assert main(["--root", str(root), "dev"]) == 2


def test_freeze_rejects_unseparated_calibration(tmp_path: Path):
    root = tmp_path / "bench-bad-cal"
    root.mkdir()
    (root / "calibration.json").write_text(
        json.dumps({"separates_anchors": False, "digest": "d"}), encoding="utf-8"
    )
    (root / "dev_metrics.json").write_text(
        json.dumps(
            {
                "complete": True,
                "local": 8.0,
                "hybrid": 8.5,
                "agy": 9.0,
                "cost_ratio": 0.1,
                "throughput_ratio": 1.0,
                "errors": 0,
                "failed_notes": 0,
                "qa_errors": 0,
                "brackets_failed": 0,
                "unknown_usage": 0,
            }
        ),
        encoding="utf-8",
    )
    assert main(["--root", str(root), "freeze"]) == 3


def test_run_dev_15_mocked_and_stops_owned_server(tmp_path: Path):
    books = _make_dev_books(tmp_path / "books")
    bench_root = PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-live-{tmp_path.name}"
    bench_root.mkdir(parents=True, exist_ok=True)
    (bench_root / "calibration.json").write_text(
        json.dumps(
            {
                "separates_anchors": True,
                "digest": "cal-d",
                "model_fingerprint": {"model": "mock"},
            }
        ),
        encoding="utf-8",
    )

    mgr = FakeLlamaManager()

    def fake_agy(prompt: str, *, model: str, phase: str):
        usage = {"input_tokens": 500, "cache_read_tokens": 0, "output_tokens": 250}
        if phase.startswith("A_ch"):
            return (
                "# Chương 1: T\n\nLâm Thanh bước vào sơn môn.",
                {"input_tokens": 3000, "cache_read_tokens": 0, "output_tokens": 1000},
                0.5,
            )
        if phase.startswith("label_ch"):
            cid = int(phase.split("ch")[1])
            lbl = "author_note" if cid == 1453 else "prose"
            return json.dumps({"chapter_id": cid, "label": lbl}), usage, 0.1
        if phase.startswith("gold_d_ch"):
            return json.dumps({"defects": []}), usage, 0.1
        if phase.startswith("blind_"):
            if "thông báo/lời tác giả" in prompt:
                note_ok = {k: True for k in NOTE_CHECKS}
                return (
                    json.dumps({"ratings": {f"text-{i}": note_ok for i in range(6)}}),
                    usage,
                    0.1,
                )
            rating = {
                "values": [8.5, 8.5, 8.5, 8.5, 8.5],
                "errors": 0,
                "findings": [],
                "brackets_ok": True,
            }
            return (
                json.dumps({"ratings": {f"text-{i}": rating for i in range(6)}}),
                usage,
                0.1,
            )
        return "# Chương 1: T\n\nLâm Thanh bước vào sơn môn.", usage, 0.5

    try:
        res = run_dev_15(
            bench_root,
            books,
            llama_manager=mgr,
            llama_runner=FakeLocalRunner(),
            agy_call_override=fake_agy,
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
        )
        assert mgr.started == 1
        assert mgr.stopped == 1
        assert res["ch_1453_label"] == "author_note"
        assert res["selective"]["complete"] is True
        assert res["full"]["complete"] is True
        assert res["selective"]["hybrid"] == 8.5
        assert res["selective"]["cost_ratio"] == 0.075
        assert res["winning_mode"] in ("selective", "none")
        assert (bench_root / "dev_metrics.json").is_file()
        saved = json.loads(
            (bench_root / "dev_metrics.json").read_text(encoding="utf-8")
        )
        assert saved["server_stopped"] is True
        assert saved["detection_on_D"]["gold_count"] == 0
    finally:
        if bench_root.exists():
            shutil.rmtree(bench_root, ignore_errors=True)


def test_grade_single_blind_deduplicates_identical_hashes():
    from tools.hybrid_benchmark.v2120.live_runner import _grade_single_blind

    seen_prompts: list[str] = []

    def fake_agy(prompt: str, *, model: str, phase: str):
        seen_prompts.append(prompt)
        rating = {
            "values": [8, 8, 8, 8, 8],
            "errors": 0,
            "findings": [],
            "brackets_ok": True,
        }
        return json.dumps({"ratings": {"text-0": rating, "text-1": rating}}), None, 0.1

    out = _grade_single_blind(
        4,
        "林青。",
        "prose",
        {
            "L0": "Giống nhau",
            "A": "Khác biệt",
            "sel_L": "Giống nhau",
            "sel_H": "Giống nhau",
        },
        agy_call=fake_agy,
        first_model="m1",
        second_model="m2",
        judge_model="m2",
        seed=42,
    )
    assert len(seen_prompts) == 2  # no judge needed
    # Only 2 unique texts sent (text-0, text-1), NOT 4 duplicates!
    assert "text-2" not in seen_prompts[0]
    assert out["L0"]["score"] == out["sel_L"]["score"] == out["sel_H"]["score"] == 8.0


def test_easy_tail_chains_and_normalizes_draft_d(tmp_path: Path):
    books = _make_dev_books(tmp_path / "books")
    bench_root = PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-tail-{tmp_path.name}"
    bench_root.mkdir(parents=True, exist_ok=True)
    (bench_root / "calibration.json").write_text(
        json.dumps(
            {
                "separates_anchors": True,
                "digest": "cal-d",
                "model_fingerprint": {"model": "mock"},
            }
        ),
        encoding="utf-8",
    )
    seen_prompts: list[str] = []

    class TailSpyLocal(FakeLocalRunner):
        def __init__(self) -> None:
            self.n = 0

        def _chat_complete(self, messages, **_kwargs):
            self.n += 1
            seen_prompts.append(json.dumps(messages, ensure_ascii=False))
            return SimpleNamespace(
                content=f"# Chương {self.n}: T\n\n【Linh thạch 100】 Đuôi_D_{self.n}."
            )

    def fake_agy(prompt: str, *, model: str, phase: str):
        usage = {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 50}
        if phase.startswith("label_ch"):
            cid = int(phase.split("ch")[1])
            return (
                json.dumps(
                    {
                        "chapter_id": cid,
                        "label": "author_note" if cid == 1453 else "prose",
                    }
                ),
                usage,
                0.05,
            )
        if phase.startswith("gold_d_ch"):
            return json.dumps({"defects": []}), usage, 0.05
        if phase.startswith("blind_"):
            if "thông báo/lời tác giả" in prompt:
                note_ok = {k: True for k in NOTE_CHECKS}
                return (
                    json.dumps({"ratings": {f"text-{i}": note_ok for i in range(6)}}),
                    usage,
                    0.05,
                )
            rating = {
                "values": [8.5, 8.5, 8.5, 8.5, 8.5],
                "errors": 0,
                "findings": [],
                "brackets_ok": True,
            }
            return (
                json.dumps({"ratings": {f"text-{i}": rating for i in range(6)}}),
                usage,
                0.05,
            )
        return "# Chương 1: T\n\nLâm Thanh bước vào.", usage, 0.1

    try:
        run_dev_15(
            bench_root,
            books,
            llama_manager=FakeLlamaManager(),
            llama_runner=TailSpyLocal(),
            agy_call_override=fake_agy,
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
        )
        # Mechanical normalization converted 【…】 -> […] before saving D
        d4 = (bench_root / "dev" / "private" / "D" / "ch-0004.txt").read_text(
            encoding="utf-8"
        )
        assert "【" not in d4 and "[Linh thạch 100]" in d4
        # Chapter 5 prompt must contain normalized tail from D of ch 4 (not only init_tail)
        assert len(seen_prompts) >= 2
        assert "Đuôi_D_1." in seen_prompts[1]
        # Author note ch 1453 (index 13 in 15 chapters) isolates both itself and ch 1454 (prev_is_note=True)
        assert "<tail>" not in json.loads(seen_prompts[13])[1]["content"]
        assert "<tail>" not in json.loads(seen_prompts[14])[1]["content"]
        assert "Đuôi_D_14." not in json.loads(seen_prompts[14])[1]["content"]
        assert "Đuôi_D_14." not in seen_prompts[14]
    finally:
        if bench_root.exists():
            shutil.rmtree(bench_root, ignore_errors=True)


def test_default_agy_call_timeout_and_retry():
    from tools.hybrid_benchmark.v2120.live_runner import (
        _phase_timeout_seconds,
        _run_agy_with_retry,
    )

    assert _phase_timeout_seconds("blind_rev1-4_ch4", "short") == 600
    assert _phase_timeout_seconds("blind_judge-672_ch672", "x" * 25000) == 600
    assert _phase_timeout_seconds("A_ch672", "x" * 25000) == 420
    assert _phase_timeout_seconds("label_ch4", "short") == 300

    attempts: list[int] = []

    def flaky(timeout_seconds: int):
        attempts.append(timeout_seconds)
        if len(attempts) == 1:
            raise RuntimeError(
                "agy phase blind_judge-672_ch672 failed (exit=1): stream turn timed out after 300s"
            )
        return "ok", {"input_tokens": 10}, 1.0

    txt, usage, _e = _run_agy_with_retry(
        flaky, phase="blind_judge-672_ch672", prompt="short"
    )
    assert txt == "ok"
    assert usage == {"input_tokens": 10}
    assert attempts == [600, 600]


def test_verify_patches_avoid_second_cloud_repair_call(tmp_path: Path):
    """Unified easy-v1 applies batched final_qa patches without per-chapter verify/repair calls."""
    books = _make_dev_books(tmp_path / "books")
    bench_root = (
        PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-vpatch-{tmp_path.name}"
    )
    bench_root.mkdir(parents=True, exist_ok=True)
    (bench_root / "calibration.json").write_text(
        json.dumps(
            {
                "separates_anchors": True,
                "digest": "cal-d",
                "model_fingerprint": {"model": "mock"},
            }
        ),
        encoding="utf-8",
    )
    repair_calls: list[str] = []

    class ErrorOnceLocal(FakeLocalRunner):
        def _chat_complete(self, _messages, **_kwargs):
            return SimpleNamespace(content="# Chương 4: T\n\nHắn đã đồng ý.")

    def fake_agy(prompt: str, *, model: str, phase: str):
        usage = {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 50}
        if phase.startswith("repair_") or phase.startswith("verify_"):
            repair_calls.append(phase)
            return json.dumps({"text": ""}), usage, 0.1
        if phase.startswith("final_qa_batch_"):
            return (
                json.dumps(
                    {
                        "chapters": {
                            "4": {
                                "defects": [
                                    {
                                        "code": "negation_flip",
                                        "line": 3,
                                        "source_ids": ["s2"],
                                    }
                                ],
                                "patches": [{"line": 3, "text": "Hắn không đồng ý."}],
                            }
                        }
                    }
                ),
                usage,
                0.1,
            )
        if phase.startswith("label_ch"):
            cid = int(phase.split("ch")[1])
            return (
                json.dumps(
                    {
                        "chapter_id": cid,
                        "label": "author_note" if cid == 1453 else "prose",
                    }
                ),
                usage,
                0.05,
            )
        if phase.startswith("blind_"):
            if "thông báo/lời tác giả" in prompt:
                note_ok = {k: True for k in NOTE_CHECKS}
                return (
                    json.dumps({"ratings": {f"text-{i}": note_ok for i in range(6)}}),
                    usage,
                    0.05,
                )
            rating = {
                "values": [8.5, 8.5, 8.5, 8.5, 8.5],
                "errors": 0,
                "findings": [],
                "brackets_ok": True,
            }
            return (
                json.dumps({"ratings": {f"text-{i}": rating for i in range(6)}}),
                usage,
                0.05,
            )
        return "# Chương 1: T\n\nHắn không đồng ý.", usage, 0.1

    try:
        run_dev_15(
            bench_root,
            books,
            llama_manager=FakeLlamaManager(),
            llama_runner=ErrorOnceLocal(),
            agy_call_override=fake_agy,
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
        )
        assert repair_calls == []
        h4 = (bench_root / "dev" / "private" / "selective" / "ch-0004-H.txt").read_text(
            encoding="utf-8"
        )
        assert "Hắn không đồng ý." in h4
    finally:
        if bench_root.exists():
            shutil.rmtree(bench_root, ignore_errors=True)


def test_per_chapter_checkpoint_resumes_mid_slice(tmp_path: Path):
    books = _make_dev_books(tmp_path / "books")
    bench_root = PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-ckpt-{tmp_path.name}"
    bench_root.mkdir(parents=True, exist_ok=True)
    (bench_root / "calibration.json").write_text(
        json.dumps(
            {
                "separates_anchors": True,
                "digest": "cal-d",
                "model_fingerprint": {"model": "mock"},
            }
        ),
        encoding="utf-8",
    )
    a_calls_run1: list[str] = []
    a_calls_run2: list[str] = []
    crash_on = {"active": True}

    def make_agy(a_log: list[str]):
        def _fn(prompt: str, *, model: str, phase: str):
            usage = {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 50}
            if phase.startswith("A_ch"):
                a_log.append(phase)
            if crash_on["active"] and phase == "A_ch6":
                raise RuntimeError("simulated mid-slice crash")
            if phase.startswith("label_ch"):
                cid = int(phase.split("ch")[1])
                return (
                    json.dumps(
                        {
                            "chapter_id": cid,
                            "label": "author_note" if cid == 1453 else "prose",
                        }
                    ),
                    usage,
                    0.05,
                )
            if phase.startswith("gold_d_ch"):
                return json.dumps({"defects": []}), usage, 0.05
            if phase.startswith("blind_"):
                if "thông báo/lời tác giả" in prompt:
                    note_ok = {k: True for k in NOTE_CHECKS}
                    return (
                        json.dumps(
                            {"ratings": {f"text-{i}": note_ok for i in range(6)}}
                        ),
                        usage,
                        0.05,
                    )
                rating = {
                    "values": [8.5, 8.5, 8.5, 8.5, 8.5],
                    "errors": 0,
                    "findings": [],
                    "brackets_ok": True,
                }
                return (
                    json.dumps({"ratings": {f"text-{i}": rating for i in range(6)}}),
                    usage,
                    0.05,
                )
            return "# Chương 1: T\n\nLâm Thanh bước vào.", usage, 0.1

        return _fn

    try:
        try:
            run_dev_15(
                bench_root,
                books,
                llama_manager=FakeLlamaManager(),
                llama_runner=FakeLocalRunner(),
                agy_call_override=make_agy(a_calls_run1),
                quota_guard=SimpleNamespace(
                    check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
                ),
            )
            raise AssertionError("expected simulated crash")
        except RuntimeError as exc:
            assert "simulated mid-slice crash" in str(exc)

        ckpt = json.loads(
            (bench_root / "dev" / "dev_checkpoint.json").read_text(encoding="utf-8")
        )
        assert "chapters" in ckpt
        assert "4" in ckpt["chapters"] and "5" in ckpt["chapters"]

        crash_on["active"] = False
        res = run_dev_15(
            bench_root,
            books,
            llama_manager=FakeLlamaManager(),
            llama_runner=FakeLocalRunner(),
            agy_call_override=make_agy(a_calls_run2),
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
        )
        assert res["selective"]["complete"] is True
        # Chapters 4 and 5 in branch A were reused from checkpoint & hash-verified!
        assert "A_ch4" not in a_calls_run2
        assert "A_ch5" not in a_calls_run2
        assert "A_ch6" in a_calls_run2
    finally:
        if bench_root.exists():
            shutil.rmtree(bench_root, ignore_errors=True)


def test_unified_dev_15_runs_batched_final_qa_without_gemma_self_audit(tmp_path: Path):
    books = _make_dev_books(tmp_path / "books")
    bench_root = (
        PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-unified-{tmp_path.name}"
    )
    bench_root.mkdir(parents=True, exist_ok=True)
    (bench_root / "calibration.json").write_text(
        json.dumps(
            {
                "separates_anchors": True,
                "digest": "cal-d",
                "model_fingerprint": {"model": "mock"},
            }
        ),
        encoding="utf-8",
    )
    gemma_audit_calls = 0
    batch_qa_phases: list[str] = []

    class NoAuditLocal(FakeLocalRunner):
        def _chat_complete(self, _messages, **_kwargs):
            return SimpleNamespace(content="# Chương 4: T\n\nHắn đã đồng ý.")

        def audit_bilingual(self, payload: dict, *, max_tokens: int):
            nonlocal gemma_audit_calls
            gemma_audit_calls += 1
            return super().audit_bilingual(payload, max_tokens=max_tokens)

    def fake_agy(prompt: str, *, model: str, phase: str):
        if phase.startswith("A_ch"):
            return (
                "# Chương 1: T\n\nLâm Thanh bước vào.",
                {"input_tokens": 8000, "cache_read_tokens": 0, "output_tokens": 2000},
                0.1,
            )
        usage = {"input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 500}
        if phase.startswith("final_qa_batch_"):
            batch_qa_phases.append(phase)
            assert "<aligned_bilingual>" in prompt
            return (
                json.dumps(
                    {
                        "chapters": {
                            "4": {
                                "defects": [
                                    {
                                        "code": "negation_flip",
                                        "line": 3,
                                        "source_ids": ["s2"],
                                    }
                                ],
                                "patches": [{"line": 3, "text": "Hắn không đồng ý."}],
                            }
                        }
                    }
                ),
                usage,
                0.0,
            )
        if phase.startswith("label_ch"):
            cid = int(phase.split("ch")[1])
            return (
                json.dumps(
                    {
                        "chapter_id": cid,
                        "label": "author_note" if cid == 1453 else "prose",
                    }
                ),
                usage,
                0.05,
            )
        if phase.startswith("blind_"):
            if "thông báo/lời tác giả" in prompt:
                note_ok = {k: True for k in NOTE_CHECKS}
                return (
                    json.dumps({"ratings": {f"text-{i}": note_ok for i in range(6)}}),
                    usage,
                    0.05,
                )
            rating = {
                "values": [8.5, 8.5, 8.5, 8.5, 8.5],
                "errors": 0,
                "findings": [],
                "brackets_ok": True,
            }
            return (
                json.dumps({"ratings": {f"text-{i}": rating for i in range(6)}}),
                usage,
                0.05,
            )
        return "# Chương 1: T\n\nLâm Thanh bước vào.", usage, 0.1

    try:
        res = run_dev_15(
            bench_root,
            books,
            llama_manager=FakeLlamaManager(),
            llama_runner=NoAuditLocal(),
            agy_call_override=fake_agy,
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
        )
        # Gemma self-audit retired (0 calls!)
        assert gemma_audit_calls == 0
        # 2-ch QA batching with short-chapter tail merge (<= 6,000 CJK): [2, 3] + [2, 3] + [2, 2] = 6 batches
        assert len(batch_qa_phases) == 6
        h4 = (bench_root / "dev" / "private" / "selective" / "ch-0004-H.txt").read_text(
            encoding="utf-8"
        )
        assert "Hắn không đồng ý." in h4
        assert res["selective"]["complete"] is True
        assert res["selective"]["cost_ratio"] == 0.06
        assert res["selective"]["hybrid"] == 8.5
        assert res["selective"]["errors"] == 0
    finally:
        if bench_root.exists():
            shutil.rmtree(bench_root, ignore_errors=True)


def test_prepare_orchestrator_branch_clone_passes_strict_crawl_gate(tmp_path: Path):
    from dich_truyen_agent.checkpoints import check_gate
    from dich_truyen_agent.models import CheckpointType, OperationStatus
    from tools.hybrid_benchmark.v2120.live_runner import (
        _prepare_orchestrator_branch_clone,
    )
    from tools.hybrid_benchmark.v2120.workspace import prepare_slice

    books = _make_dev_books(tmp_path / "books")
    bench_root = (
        PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-bclone-{tmp_path.name}"
    )
    bench_root.mkdir(parents=True, exist_ok=True)
    try:
        spec = next(s for s in suite() if s["key"] == "gz_dev_long")
        slice_clone = prepare_slice(
            books / spec["book"], bench_root / "clones", spec, {}
        )
        branch_ws = _prepare_orchestrator_branch_clone(
            slice_clone, bench_root / "branch-A"
        )
        gate = check_gate(branch_ws, CheckpointType.CRAWL_APPROVED, strict=True)
        assert gate.status is OperationStatus.OK
    finally:
        if bench_root.exists():
            shutil.rmtree(bench_root, ignore_errors=True)


def test_slice_branch_clone_runs_book_orchestrator_qa_after_pruning_predecessor(
    tmp_path: Path,
):
    from uuid import uuid4

    from dich_truyen_agent.models import (
        BookState,
        ChapterCatalog,
        StageRecord,
        StageStatus,
    )
    from dich_truyen_agent.orchestrator.models import OrchestratorConfig
    from dich_truyen_agent.orchestrator.orchestrator import BookOrchestrator
    from dich_truyen_agent.storage import (
        atomic_write_text,
        atomic_write_yaml,
        load_yaml_model,
    )
    from tools.hybrid_benchmark.v2120.live_runner import (
        _prepare_orchestrator_branch_clone,
        _prune_predecessor_for_slice_qa,
    )
    from tools.hybrid_benchmark.v2120.workspace import prepare_slice

    books = _make_dev_books(tmp_path / "books")
    bench_root = PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-bqa-{tmp_path.name}"
    bench_root.mkdir(parents=True, exist_ok=True)
    try:
        spec = next(s for s in suite() if s["key"] == "gz_dev_long")
        slice_clone = prepare_slice(
            books / spec["book"], bench_root / "clones", spec, {}
        )
        branch_ws = _prepare_orchestrator_branch_clone(
            slice_clone, bench_root / "branch-easy"
        )
        cat = load_yaml_model(branch_ws / "chapters.yaml", ChapterCatalog)
        st = load_yaml_model(branch_ws / "state.yaml", BookState)
        by_cid = {c.chapter_id: c for c in cat.chapters}
        for ch_st in st.chapters:
            if ch_st.chapter_id == spec["predecessor"]:
                continue
            tf = (
                branch_ws
                / "translations"
                / by_cid[ch_st.chapter_id].translation_filename
            )
            atomic_write_text(
                tf,
                f"# Chương {ch_st.chapter_id}: Sơn Môn\n\nLâm Thanh bước vào sơn môn.\n",
            )
            ch_st.translation = StageRecord(
                status=StageStatus.COMPLETED,
                canonical_path=f"translations/{tf.name}",
                sha256=sha256_file(tf),
            )
        atomic_write_yaml(branch_ws / "state.yaml", st)
        _prune_predecessor_for_slice_qa(branch_ws, int(spec["predecessor"]))

        outcome = BookOrchestrator().start(
            OrchestratorConfig(
                run_id=str(uuid4()),
                workspace_root=branch_ws,
                engine="hybrid",
                requested_engine="hybrid",
                effective_engine="hybrid",
                hybrid_quality_profile="easy",
                hybrid_quality_revision="easy-v1",
                qa_repair="report",
                auto_approve=True,
                seed_chapters=0,
                start_at="qa",
                stop_after="qa",
                llama_autostart=False,
            )
        )
        assert outcome.status in ("completed", "paused") or (
            outcome.status == "blocked" and outcome.error_code == "needs_repair"
        ), outcome.error_message
        qa_rep = yaml.safe_load(
            (branch_ws / "reports" / "qa-report.yaml").read_text(encoding="utf-8")
        )
        slice_errs = [
            f
            for f in (qa_rep.get("findings") or [])
            if f.get("severity") == "error"
            and int(f.get("chapter_id", -1)) in range(670, 675)
        ]
        assert slice_errs == []
    finally:
        if bench_root.exists():
            shutil.rmtree(bench_root, ignore_errors=True)


def test_read_orchestrator_run_telemetry_uses_active_wall_clock_minus_quota_wait(
    tmp_path: Path,
):
    from tools.hybrid_benchmark.v2120.live_runner import (
        _read_orchestrator_run_telemetry,
    )

    ws = tmp_path / "ws-tel"
    run_id = "run-concurrent-qa"
    run_dir = ws / "reports" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    # 4 concurrent agy QA batches (50s each -> sum 200s), total wall = 120s, quota wait = 40s -> active = 80s
    payload = {
        "started_at": "2026-12-29T00:00:00+00:00",
        "finished_at": "2026-12-29T00:02:00+00:00",
        "quota_wait_events": [{"actual_seconds": 40.0}],
        "invocations": [
            {
                "backend": "agy",
                "duration_seconds": 50.0,
                "usage": {
                    "input_tokens": 1000,
                    "cache_read_tokens": 500,
                    "output_tokens": 200,
                },
            }
            for _ in range(4)
        ],
    }
    (run_dir / "run_summary.json").write_text(json.dumps(payload), encoding="utf-8")
    tok, unk, active_s = _read_orchestrator_run_telemetry(
        ws, run_id, wall_fallback=125.0
    )
    assert tok == 6800
    assert unk == 0
    assert active_s == 80.0

    # When finished_at is None, fall back to wall_fallback - quota_wait_seconds
    payload["finished_at"] = None
    (run_dir / "run_summary.json").write_text(json.dumps(payload), encoding="utf-8")
    tok2, unk2, active_s2 = _read_orchestrator_run_telemetry(
        ws, run_id, wall_fallback=125.0
    )
    assert tok2 == 6800
    assert unk2 == 0
    assert active_s2 == 85.0


def test_run_dev_15_reuse_baselines_preserves_a_and_l0_while_regenerating_easy_and_regrading(
    tmp_path: Path,
):
    books = _make_dev_books(tmp_path / "books")
    bench_root = (
        PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-reuse-{tmp_path.name}"
    )
    bench_root.mkdir(parents=True, exist_ok=True)
    (bench_root / "calibration.json").write_text(
        json.dumps(
            {
                "separates_anchors": True,
                "digest": "cal-d",
                "model_fingerprint": {"model": "mock"},
            }
        ),
        encoding="utf-8",
    )

    class VersionedLocal(FakeLocalRunner):
        def __init__(self, version: str) -> None:
            self.version = version

        def _chat_complete(self, _messages, **_kwargs):
            return SimpleNamespace(
                content=f"# Chương X: T\n\nLâm Thanh bước vào sơn môn ({self.version})."
            )

    def make_fake_agy(*, forbid_a: bool, blind_score: float):
        def _fn(prompt: str, *, model: str, phase: str):
            if phase.startswith("A_ch"):
                if forbid_a:
                    raise AssertionError(f"A should be reused, not called: {phase}")
                return (
                    "# Chương 1: T\n\nBản A gốc.",
                    {
                        "input_tokens": 3000,
                        "cache_read_tokens": 0,
                        "output_tokens": 1000,
                    },
                    0.5,
                )
            usage = {"input_tokens": 500, "cache_read_tokens": 0, "output_tokens": 250}
            if phase.startswith("label_ch"):
                cid = int(phase.split("ch")[1])
                lbl = "author_note" if cid == 1453 else "prose"
                return json.dumps({"chapter_id": cid, "label": lbl}), usage, 0.1
            if phase.startswith("final_qa_batch_"):
                return json.dumps({"chapters": {}}), usage, 0.1
            if phase.startswith("blind_"):
                if "thông báo/lời tác giả" in prompt:
                    note_ok = {k: True for k in NOTE_CHECKS}
                    return (
                        json.dumps(
                            {"ratings": {f"text-{i}": note_ok for i in range(6)}}
                        ),
                        usage,
                        0.1,
                    )
                rating = {
                    "values": [blind_score] * 5,
                    "errors": 0,
                    "findings": [],
                    "brackets_ok": True,
                }
                return (
                    json.dumps({"ratings": {f"text-{i}": rating for i in range(6)}}),
                    usage,
                    0.1,
                )
            return "# Chương 1: T\n\nFallback.", usage, 0.2

        return _fn

    try:
        r1 = run_dev_15(
            bench_root,
            books,
            llama_manager=FakeLlamaManager(),
            llama_runner=VersionedLocal("v1"),
            agy_call_override=make_fake_agy(forbid_a=False, blind_score=7.5),
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
        )
        assert r1["selective"]["complete"] is True
        assert r1["selective"]["agy_tokens"] == 60_000
        a_ch4_before = (bench_root / "dev" / "private" / "A" / "ch-0004.txt").read_text(
            encoding="utf-8"
        )
        l0_ch4_before = (
            bench_root / "dev" / "private" / "L0" / "ch-0004.txt"
        ).read_text(encoding="utf-8")

        r2 = run_dev_15(
            bench_root,
            books,
            llama_manager=FakeLlamaManager(),
            llama_runner=VersionedLocal("v2"),
            agy_call_override=make_fake_agy(forbid_a=True, blind_score=8.6),
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
            reuse_baselines=True,
        )
        assert r2["selective"]["complete"] is True
        assert r2["selective"]["agy_tokens"] == 60_000
        assert r2["selective"]["hybrid"] == 8.6
        # A and L0 untouched; D and selective regenerated with v2
        assert (bench_root / "dev" / "private" / "A" / "ch-0004.txt").read_text(
            encoding="utf-8"
        ) == a_ch4_before
        assert (bench_root / "dev" / "private" / "L0" / "ch-0004.txt").read_text(
            encoding="utf-8"
        ) == l0_ch4_before
        assert "(v2)" in (
            bench_root / "dev" / "private" / "D" / "ch-0004.txt"
        ).read_text(encoding="utf-8")
        assert "(v2)" in (
            bench_root / "dev" / "private" / "selective" / "ch-0004-H.txt"
        ).read_text(encoding="utf-8")
    finally:
        if bench_root.exists():
            shutil.rmtree(bench_root, ignore_errors=True)


def test_grade_single_blind_defines_note_checks_and_canonical_header_rule():
    from tools.hybrid_benchmark.v2120.live_runner import _grade_single_blind

    seen: list[str] = []

    def spy_agy(prompt: str, *, model: str, phase: str):
        seen.append(prompt)
        usage = {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 50}
        if "thông báo/lời tác giả" in prompt:
            note_ok = {k: True for k in NOTE_CHECKS}
            return (
                json.dumps({"ratings": {"text-0": note_ok}}),
                usage,
                0.05,
            )
        rating = {
            "values": [8.5, 8.5, 8.5, 8.5, 8.5],
            "errors": 0,
            "findings": [],
            "brackets_ok": True,
        }
        return json.dumps({"ratings": {"text-0": rating}}), usage, 0.05

    _grade_single_blind(
        1453,
        "聊聊近况\n各位书友晚上好！\n祝大家新年快乐！",
        "author_note",
        {"A": "# Chương 1453: Trò Chuyện\n\nChào các đạo hữu!\nChúc năm mới vui vẻ!"},
        agy_call=spy_agy,
        first_model="m1",
        second_model="m2",
        judge_model="m3",
        seed=1,
    )
    note_prompt = seen[0]
    assert "no_tail" in note_prompt
    assert "chương trước" in note_prompt
    assert "# Chương 1453:" in note_prompt

    seen.clear()
    _grade_single_blind(
        673,
        "第六百三十二章 试炼\n林青走进青云宗山门。",
        "prose",
        {"A": "# Chương 673: Thí Luyện\n\nLâm Thanh bước vào sơn môn Thanh Vân Tông."},
        agy_call=spy_agy,
        first_model="m1",
        second_model="m2",
        judge_model="m3",
        seed=2,
        glossary_text="- 青云宗 => Thanh Vân Tông (sect)",
    )
    prose_prompt = seen[0]
    assert "# Chương 673:" in prose_prompt
    assert "number_unit_error" in prose_prompt
    assert "catalog chapter_id" in prose_prompt
    assert "<canonical_glossary>" in prose_prompt
    assert "Thanh Vân Tông" in prose_prompt
    assert "wrong_canonical_name" in prose_prompt


def test_run_dev_15_reuse_baselines_refresh_l0_keeps_a_and_regenerates_l0_and_easy(
    tmp_path: Path,
):
    books = _make_dev_books(tmp_path / "books")
    bench_root = (
        PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-refresh-l0-{tmp_path.name}"
    )
    bench_root.mkdir(parents=True, exist_ok=True)
    (bench_root / "calibration.json").write_text(
        json.dumps(
            {
                "separates_anchors": True,
                "digest": "cal-d",
                "model_fingerprint": {"model": "mock"},
            }
        ),
        encoding="utf-8",
    )

    class VersionedLocal(FakeLocalRunner):
        def __init__(self, version: str) -> None:
            self.version = version

        def translate_text(self, *, chapter_id: int, **_kwargs):
            return SimpleNamespace(
                content=f"# Chương {chapter_id}: T\n\nL0 ({self.version})."
            )

        def _chat_complete(self, _messages, **_kwargs):
            return SimpleNamespace(content=f"# Chương X: T\n\nEasy ({self.version}).")

    def make_fake_agy(*, forbid_a: bool):
        def _fn(prompt: str, *, model: str, phase: str):
            if phase.startswith("A_ch"):
                if forbid_a:
                    raise AssertionError(f"A should be reused, not called: {phase}")
                return (
                    "# Chương 1: T\n\nBản A gốc.",
                    {
                        "input_tokens": 3000,
                        "cache_read_tokens": 0,
                        "output_tokens": 1000,
                    },
                    0.5,
                )
            usage = {"input_tokens": 750, "cache_read_tokens": 0, "output_tokens": 250}
            if phase.startswith("label_ch"):
                cid = int(phase.split("ch")[1])
                lbl = "author_note" if cid == 1453 else "prose"
                return json.dumps({"chapter_id": cid, "label": lbl}), usage, 0.1
            if phase.startswith("final_qa_batch_"):
                return json.dumps({"chapters": {}}), usage, 0.1
            if phase.startswith("blind_"):
                if "thông báo/lời tác giả" in prompt:
                    note_ok = {k: True for k in NOTE_CHECKS}
                    return (
                        json.dumps(
                            {"ratings": {f"text-{i}": note_ok for i in range(6)}}
                        ),
                        usage,
                        0.1,
                    )
                rating = {
                    "values": [8.5] * 5,
                    "errors": 0,
                    "findings": [],
                    "brackets_ok": True,
                }
                return (
                    json.dumps({"ratings": {f"text-{i}": rating for i in range(6)}}),
                    usage,
                    0.1,
                )
            return "# Chương 1: T\n\nFallback.", usage, 0.2

        return _fn

    try:
        run_dev_15(
            bench_root,
            books,
            llama_manager=FakeLlamaManager(),
            llama_runner=VersionedLocal("v1"),
            agy_call_override=make_fake_agy(forbid_a=False),
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
        )
        a_ch4_before = (bench_root / "dev" / "private" / "A" / "ch-0004.txt").read_text(
            encoding="utf-8"
        )
        assert "(v1)" in (
            bench_root / "dev" / "private" / "L0" / "ch-0004.txt"
        ).read_text(encoding="utf-8")

        r2 = run_dev_15(
            bench_root,
            books,
            llama_manager=FakeLlamaManager(),
            llama_runner=VersionedLocal("v2"),
            agy_call_override=make_fake_agy(forbid_a=True),
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
            reuse_baselines=True,
            refresh_l0=True,
        )
        assert r2["selective"]["complete"] is True
        assert r2["selective"]["agy_tokens"] == 60_000
        # A preserved, L0 and D regenerated with v2
        assert (bench_root / "dev" / "private" / "A" / "ch-0004.txt").read_text(
            encoding="utf-8"
        ) == a_ch4_before
        assert "(v2)" in (
            bench_root / "dev" / "private" / "L0" / "ch-0004.txt"
        ).read_text(encoding="utf-8")
        assert "(v2)" in (
            bench_root / "dev" / "private" / "D" / "ch-0004.txt"
        ).read_text(encoding="utf-8")
    finally:
        if bench_root.exists():
            shutil.rmtree(bench_root, ignore_errors=True)


def _make_group_books(base: Path, groups: tuple[str, ...]) -> Path:
    from tools.hybrid_benchmark.v2120.manifest import suite as _suite

    by_book: dict[str, set[int]] = {}
    snaps: dict[str, set[int]] = {}
    for s in _suite():
        if s["group"] not in groups:
            continue
        b = s["book"]
        by_book.setdefault(b, set()).add(int(s["predecessor"]))
        by_book[b].update(range(int(s["start"]), int(s["end"]) + 1))
        snaps.setdefault(b, set()).add(int(s["snapshot"]))

    for book, ids in by_book.items():
        bdir = base / book
        (bdir / "raw").mkdir(parents=True, exist_ok=True)
        (bdir / "translations").mkdir(parents=True, exist_ok=True)
        (bdir / "checkpoints" / "glossary-snapshots").mkdir(parents=True, exist_ok=True)
        (bdir / "book.yaml").write_text(
            f"book_slug: {book}\ntitle: Test\nsource_url: http://example.com/{book}\n",
            encoding="utf-8",
        )
        (bdir / "style.yaml").write_text(
            "name: tien_hiep\ndescription: Tiên hiệp\ntone: archaic\n",
            encoding="utf-8",
        )
        for sn in snaps.get(book, ()):
            (
                bdir / "checkpoints" / "glossary-snapshots" / f"chapter-{sn:04d}.yaml"
            ).write_text(
                yaml.safe_dump({"schema_version": 1, "terms": {}}), encoding="utf-8"
            )
        cat_rows = []
        state_rows = []
        for cid in sorted(ids):
            rf = bdir / "raw" / f"chuong-{cid:04d}.txt"
            tf = bdir / "translations" / f"chuong-{cid:04d}.txt"
            rf.write_text(f"第{cid}章\n林青走进山门。", encoding="utf-8")
            tf.write_text(f"# Chương {cid}: T\n\nLâm Thanh bước vào.", encoding="utf-8")
            cat_rows.append(
                {
                    "chapter_id": cid,
                    "slug": f"chuong-{cid:04d}",
                    "source_url": f"http://example.com/{cid}",
                    "original_title": f"C{cid}",
                    "raw_filename": rf.name,
                    "translation_filename": tf.name,
                }
            )
            state_rows.append(
                {
                    "chapter_id": cid,
                    "raw": {
                        "status": "completed",
                        "canonical_path": f"raw/{rf.name}",
                        "sha256": sha256_file(rf),
                    },
                    "translation": {
                        "status": "completed",
                        "canonical_path": f"translations/{tf.name}",
                        "sha256": sha256_file(tf),
                    },
                }
            )
        (bdir / "chapters.yaml").write_text(
            yaml.safe_dump({"schema_version": 1, "chapters": cat_rows}),
            encoding="utf-8",
        )
        (bdir / "state.yaml").write_text(
            yaml.safe_dump({"schema_version": 1, "chapters": state_rows}),
            encoding="utf-8",
        )
    return base


def test_run_dev_15_records_agy_errors_and_resumes_completed_checkpoint_without_gpu(
    tmp_path: Path,
):
    books = _make_dev_books(tmp_path / "books")
    bench_root = (
        PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-agyerr-{tmp_path.name}"
    )
    bench_root.mkdir(parents=True, exist_ok=True)
    (bench_root / "calibration.json").write_text(
        json.dumps(
            {
                "separates_anchors": True,
                "digest": "cal-d",
                "model_fingerprint": {"model": "mock"},
            }
        ),
        encoding="utf-8",
    )

    def fake_agy(prompt: str, *, model: str, phase: str):
        if phase.startswith("A_ch"):
            return (
                "# Chương 1: T\n\nBản A duy nhất.",
                {"input_tokens": 3000, "cache_read_tokens": 0, "output_tokens": 1000},
                0.5,
            )
        usage = {"input_tokens": 500, "cache_read_tokens": 0, "output_tokens": 250}
        if phase.startswith("label_ch"):
            cid = int(phase.split("ch")[1])
            lbl = "author_note" if cid == 1453 else "prose"
            return json.dumps({"chapter_id": cid, "label": lbl}), usage, 0.05
        if phase.startswith("final_qa_batch_"):
            return json.dumps({"chapters": {}}), usage, 0.0
        if phase.startswith("blind_"):
            if "thông báo/lời tác giả" in prompt:
                note_ok = {k: True for k in NOTE_CHECKS}
                return (
                    json.dumps({"ratings": {f"text-{i}": note_ok for i in range(6)}}),
                    usage,
                    0.05,
                )
            # Give ch 4: A gets 2 errors, H gets 1 error (paired non-inferiority: 1 <= 2 -> PASS!)
            is_ch4 = phase.endswith("_ch4")
            ratings = {}
            cands = json.loads(
                prompt.split("<candidates>\n")[1].split("\n</candidates>")[0]
            )
            for k, txt in cands.items():
                if is_ch4 and "Bản A duy nhất" in txt:
                    ratings[k] = {
                        "values": [9.0] * 5,
                        "errors": 2,
                        "findings": [
                            "[major_mistranslation@s1] a",
                            "[major_mistranslation@s2] b",
                        ],
                        "brackets_ok": True,
                    }
                elif is_ch4:
                    ratings[k] = {
                        "values": [8.4] * 5,
                        "errors": 1,
                        "findings": ["[major_mistranslation@s2] h"],
                        "brackets_ok": True,
                    }
                else:
                    ratings[k] = {
                        "values": [8.6] * 5,
                        "errors": 0,
                        "findings": [],
                        "brackets_ok": True,
                    }
            return json.dumps({"ratings": ratings}), usage, 0.05
        return "# Chương 1: T\n\nLâm Thanh bước vào sơn môn.", usage, 0.2

    class PacedLocal(FakeLocalRunner):
        def translate_text(self, *, chapter_id: int, **_kwargs):
            import time as _t

            _t.sleep(0.01)
            return super().translate_text(chapter_id=chapter_id, **_kwargs)

    try:
        r1 = run_dev_15(
            bench_root,
            books,
            llama_manager=FakeLlamaManager(),
            llama_runner=PacedLocal(),
            agy_call_override=fake_agy,
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
        )
        assert r1["errors"] == 1
        assert r1["agy_errors"] == 2
        assert r1["passed"] is True
        assert r1["winning_mode"] == "selective"

        # Resuming already-completed dev checkpoint MUST NOT start llama-server or call agy
        mgr2 = FakeLlamaManager()

        def forbid_agy(*_a, **_kw):
            raise AssertionError("must not call agy when all slices completed")

        r2 = run_dev_15(
            bench_root,
            books,
            llama_manager=mgr2,
            llama_runner=FakeLocalRunner(),
            agy_call_override=forbid_agy,
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
        )
        assert mgr2.started == 0
        assert r2["passed"] is True
        assert r2["errors"] == 1
        assert r2["agy_errors"] == 2
    finally:
        if bench_root.exists():
            shutil.rmtree(bench_root, ignore_errors=True)


def test_run_eval_and_cross_and_continuous_40_mocked(tmp_path: Path):
    from dich_truyen_agent.orchestrator.difficulty import fit_anchors
    from dich_truyen_agent.orchestrator.difficulty_features import extract_windows
    from tools.hybrid_benchmark.v2120.evidence import digest
    from tools.hybrid_benchmark.v2120.live_runner import (
        run_continuous_40,
        run_eval_and_cross,
    )
    from tools.hybrid_benchmark.v2120.manifest import (
        KHAI_CUC,
        MO_RI,
        SHU_SHI,
    )

    books = _make_group_books(tmp_path / "books", ("eval", "cross", "continuous"))
    bench_root = PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-t27-{tmp_path.name}"
    bench_root.mkdir(parents=True, exist_ok=True)

    # Minimal valid calibration anchors + freeze + locks
    easy_w = extract_windows([(i, f"第{i}章\n林青走进山门。") for i in range(1, 21)])
    hard_w = extract_windows(
        [
            (i, f"第{i}章\n是以老夫盖闻之乎者也，然则故而焉能不亦乐乎。")
            for i in range(1, 21)
        ]
    )
    anchors = fit_anchors(easy_w, hard_w, min_quartile_agreement=1)
    (bench_root / "calibration.json").write_text(
        json.dumps(
            {
                "separates_anchors": True,
                "digest": "cal-d",
                "anchors": anchors,
                "model_fingerprint": {"model": "mock"},
            }
        ),
        encoding="utf-8",
    )
    (bench_root / "freeze.json").write_text(
        json.dumps({"freeze_digest": "fz-1", "qa_mode": "selective"}), encoding="utf-8"
    )
    (bench_root / "locks.json").write_text(
        json.dumps({"eval_open": True, "freeze_digest": "fz-1"}), encoding="utf-8"
    )
    (bench_root / "group_metrics.json").write_text(
        json.dumps(
            {
                "dev": {
                    "complete": True,
                    "local": 8.0,
                    "hybrid": 8.4,
                    "agy": 9.0,
                    "cost_ratio": 0.12,
                    "throughput_ratio": 0.95,
                    "errors": 0,
                    "agy_errors": 1,
                    "failed_notes": 0,
                    "qa_errors": 0,
                    "brackets_failed": 0,
                    "unknown_usage": 0,
                }
            }
        ),
        encoding="utf-8",
    )

    # Compute sealed_continuous_meta_digest matching books/GOU_ZAI/state.yaml
    st_gz = yaml.safe_load((books / GOU_ZAI / "state.yaml").read_text("utf-8"))
    st_by_id = {int(r["chapter_id"]): r for r in st_gz["chapters"]}
    sealed_hashes = {
        cid: (st_by_id[cid].get("raw") or {}).get("sha256") for cid in range(1100, 1140)
    }
    (bench_root / "manifest.json").write_text(
        json.dumps({"sealed_continuous_meta_digest": digest(sealed_hashes)}),
        encoding="utf-8",
    )

    def fake_agy(prompt: str, *, model: str, phase: str):
        if phase.startswith("A_ch"):
            return (
                "# Chương 1: T\n\nBản A.",
                {"input_tokens": 3000, "cache_read_tokens": 0, "output_tokens": 1000},
                0.5,
            )
        usage = {"input_tokens": 200, "cache_read_tokens": 0, "output_tokens": 100}
        if phase.startswith("label_ch"):
            cid = int(phase.split("ch")[1])
            return json.dumps({"chapter_id": cid, "label": "prose"}), usage, 0.01
        if phase.startswith("probe_"):
            assert "<candidate>" in prompt
            return (
                json.dumps({"score": 8.5, "errors": 0, "brackets_ok": True}),
                usage,
                0.01,
            )
        if phase.startswith("final_qa_batch_"):
            return json.dumps({"chapters": {}}), usage, 0.0
        if phase.startswith("blind_"):
            rating = {
                "values": [8.5] * 5,
                "errors": 0,
                "findings": [],
                "brackets_ok": True,
            }
            return (
                json.dumps({"ratings": {f"text-{i}": rating for i in range(6)}}),
                usage,
                0.01,
            )
        return "# Chương 1: T\n\nLâm Thanh bước vào.", usage, 0.1

    try:
        mgr1 = FakeLlamaManager()
        ev_res = run_eval_and_cross(
            bench_root,
            books,
            llama_manager=mgr1,
            llama_runner=FakeLocalRunner(),
            agy_call_override=fake_agy,
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
        )
        assert mgr1.stopped == 1
        assert (bench_root / "router_decisions.json").is_file()
        assert (bench_root / "eval_metrics.json").is_file()
        assert (bench_root / "cross_metrics.json").is_file()
        assert set(ev_res["cross"]["books"].keys()) == {KHAI_CUC, MO_RI, SHU_SHI}
        assert ev_res["decision"]["main_45_pass"] is True
        locks_after = json.loads((bench_root / "locks.json").read_text("utf-8"))
        assert locks_after["continuous_open"] is True

        mgr2 = FakeLlamaManager()
        c_res = run_continuous_40(
            bench_root,
            books,
            llama_manager=mgr2,
            llama_runner=FakeLocalRunner(),
            agy_call_override=fake_agy,
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
        )
        assert mgr2.stopped == 1
        assert c_res["complete"] is True
        assert (bench_root / "continuous_metrics.json").is_file()
        locks_final = json.loads((bench_root / "locks.json").read_text("utf-8"))
        assert locks_final["continuous_labels_sealed"] is True
    finally:
        if bench_root.exists():
            shutil.rmtree(bench_root, ignore_errors=True)
