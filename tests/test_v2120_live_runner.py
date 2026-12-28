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
    (bdir / "book.yaml").write_text(f"book_slug: {GOU_ZAI}\n", encoding="utf-8")
    (bdir / "style.yaml").write_text("name: tien_hiep\n", encoding="utf-8")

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
                "original_title": f"C{cid}",
                "raw_filename": rf.name,
                "translation_filename": tf.name,
            }
        )
        state_rows.append(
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
        usage = {"input_tokens": 500, "cache_read_tokens": 0, "output_tokens": 500}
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
        assert res["selective"]["cost_ratio"] == 0.0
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
