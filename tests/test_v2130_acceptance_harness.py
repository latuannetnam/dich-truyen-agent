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
        yaml.safe_dump(
            {"schema_version": 1, "book_slug": SHU_SHI, "title": "术师手册"},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (bdir / "style.yaml").write_text(
        "name: tien_hiep\ntone: archaic\n", encoding="utf-8"
    )

    cat_rows, st_rows = [], []
    cids = list(range(1, 9)) + [890, 891, 892, 893, 894]
    for cid in cids:
        rf = bdir / "raw" / f"chuong-{cid:04d}.txt"
        tf = bdir / "translations" / f"chuong-{cid:04d}.txt"
        rf.write_text(f"第{cid}章\n亚修·希斯推开学院大门。", encoding="utf-8")
        tf.write_text(
            f"# Chương {cid}: Test\n\nÁ Tu · Hi Tư đẩy cửa.", encoding="utf-8"
        )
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
        [
            {
                "key": "ss_cross_ood",
                "book": SHU_SHI,
                "group": "cross",
                "start": 890,
                "end": 894,
                "predecessor": 889,
                "snapshot": 860,
            }
        ],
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


def test_run_dev_15_v2130_cross_root_reuse_and_4_draft_grading(tmp_path: Path):
    import shutil

    from tools.hybrid_benchmark.score import NOTE_CHECKS
    from tools.hybrid_benchmark.v2120.live_runner import run_dev_15
    from tools.hybrid_benchmark.v2120.manifest import GOU_ZAI, suite
    from tools.hybrid_benchmark.v2120.workspace import PROJECT_ROOT

    books = tmp_path / "books"
    bdir = books / GOU_ZAI
    (bdir / "raw").mkdir(parents=True)
    (bdir / "translations").mkdir(parents=True)
    (bdir / "checkpoints" / "glossary-snapshots").mkdir(parents=True)
    (bdir / "book.yaml").write_text(
        f"book_slug: {GOU_ZAI}\ntitle: Test\n", encoding="utf-8"
    )
    (bdir / "style.yaml").write_text(
        "name: tien_hiep\ntone: archaic\n", encoding="utf-8"
    )

    ids: set[int] = set()
    for s in suite("v2130"):
        if s["group"] == "dev":
            ids.add(s["predecessor"])
            ids.update(range(s["start"], s["end"] + 1))
            (
                bdir
                / "checkpoints"
                / "glossary-snapshots"
                / f"chapter-{s['snapshot']:04d}.yaml"
            ).write_text(
                yaml.safe_dump({"schema_version": 1, "terms": {}}), encoding="utf-8"
            )

    cat_rows, st_rows = [], []
    for cid in sorted(ids):
        rf = bdir / "raw" / f"chuong-{cid:04d}.txt"
        tf = bdir / "translations" / f"chuong-{cid:04d}.txt"
        rf.write_text(
            "请假条\n今天休息。" if cid == 1453 else f"第{cid}章\n林青走进山门。",
            encoding="utf-8",
        )
        tf.write_text(f"# Chương {cid}: T\n\nLâm Thanh bước vào.", encoding="utf-8")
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

    class _Mgr:
        owned_process = True

        def is_healthy(self):
            return False

        def start(self):
            pass

        def stop(self):
            pass

    class _Loc:
        def translate_text(self, *, chapter_id: int, **_kw):
            return SimpleNamespace(
                content=f"# Chương {chapter_id}: T\n\nL0 {chapter_id}."
            )

        def _chat_complete(self, _msgs, **_kw):
            return SimpleNamespace(content="# Chương X: T\n\nEasy v2.")

        def _ensure_cjk_logit_bias(self):
            return None

    def _make_agy(*, forbid_a: bool, max_cands_seen: list[int]):
        def _fn(prompt: str, *, model: str, phase: str):
            if phase.startswith("A_ch"):
                if forbid_a:
                    raise AssertionError(f"A must be reused, not called: {phase}")
                cid = int(phase.split("ch")[1])
                return (
                    f"# Chương {cid}: T\n\nBản A {cid}.",
                    {
                        "input_tokens": 3000,
                        "cache_read_tokens": 0,
                        "output_tokens": 1000,
                    },
                    0.1,
                )
            u = {"input_tokens": 500, "cache_read_tokens": 0, "output_tokens": 250}
            if phase.startswith("label_ch"):
                cid = int(phase.split("ch")[1])
                return (
                    json.dumps(
                        {
                            "chapter_id": cid,
                            "label": "author_note" if cid == 1453 else "prose",
                        }
                    ),
                    u,
                    0.01,
                )
            if phase.startswith("final_qa_batch_"):
                return json.dumps({"chapters": {}}), u, 0.01
            if phase.startswith("blind_"):
                cands = json.loads(
                    prompt.split("<candidates>\n")[1].split("\n</candidates>")[0]
                )
                max_cands_seen.append(len(cands))
                if "thông báo/lời tác giả" in prompt:
                    note_ok = {k: True for k in NOTE_CHECKS}
                    return (
                        json.dumps({"ratings": {k: note_ok for k in cands}}),
                        u,
                        0.01,
                    )
                rating = {
                    "values": [8.5] * 5,
                    "errors": 0,
                    "findings": [],
                    "brackets_ok": True,
                }
                return json.dumps({"ratings": {k: rating for k in cands}}), u, 0.01
            return "# Chương 1: T\n\nFallback.", u, 0.01

        return _fn

    src_root = PROJECT_ROOT / ".tmp-bench" / "v2120" / f"_pytest-src-{tmp_path.name}"
    dst_root = PROJECT_ROOT / ".tmp-bench" / "v2130" / f"_pytest-dst-{tmp_path.name}"
    bad_dst = PROJECT_ROOT / ".tmp-bench" / "v2130" / f"_pytest-bad-{tmp_path.name}"
    try:
        for r in (src_root, dst_root):
            r.mkdir(parents=True, exist_ok=True)
            (r / "calibration.json").write_text(
                json.dumps(
                    {
                        "separates_anchors": True,
                        "digest": "cal-d",
                        "model_fingerprint": {"model": "mock"},
                    }
                ),
                encoding="utf-8",
            )
        run_dev_15(
            src_root,
            books,
            llama_manager=_Mgr(),
            llama_runner=_Loc(),
            agy_call_override=_make_agy(forbid_a=False, max_cands_seen=[]),
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
            suite_name="v2120",
        )
        seen_cands: list[int] = []
        res = run_dev_15(
            dst_root,
            books,
            llama_manager=_Mgr(),
            llama_runner=_Loc(),
            agy_call_override=_make_agy(forbid_a=True, max_cands_seen=seen_cands),
            quota_guard=SimpleNamespace(
                check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
            ),
            suite_name="v2130",
            reuse_baselines_from=src_root,
        )
        assert res["selective"]["complete"] is True
        assert res["full"]["complete"] is True
        assert max(seen_cands) <= 4
        ckpt = json.loads(
            (dst_root / "dev" / "dev_checkpoint.json").read_text(encoding="utf-8")
        )
        ch4_g = ckpt["chapters"]["4"]["grades"]
        assert ch4_g["full_L"] == ch4_g["selective_L"]
        assert ch4_g["full_H"] == ch4_g["selective_H"]

        # Corrupt raw SHA on disk -> cross-root reuse MUST reject with ValueError
        bad_dst.mkdir(parents=True, exist_ok=True)
        (bad_dst / "calibration.json").write_text(
            json.dumps(
                {
                    "separates_anchors": True,
                    "digest": "cal-d",
                    "model_fingerprint": {"model": "mock"},
                }
            ),
            encoding="utf-8",
        )
        (bdir / "raw" / "chuong-0004.txt").write_text("tampered", encoding="utf-8")
        with pytest.raises(ValueError, match="sha256 mismatch"):
            run_dev_15(
                bad_dst,
                books,
                llama_manager=_Mgr(),
                llama_runner=_Loc(),
                agy_call_override=_make_agy(forbid_a=True, max_cands_seen=[]),
                quota_guard=SimpleNamespace(
                    check=lambda _m: SimpleNamespace(action="proceed", reason="ok")
                ),
                suite_name="v2130",
                reuse_baselines_from=src_root,
            )
    finally:
        for r in (src_root, dst_root, bad_dst):
            if r.exists():
                shutil.rmtree(r, ignore_errors=True)


def test_decide_book_route_v2130_fails_closed_on_malformed_source_review_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tools.hybrid_benchmark.v2120 import live_runner

    books = tmp_path / "books"
    bdir = books / SHU_SHI
    (bdir / "raw").mkdir(parents=True)
    (bdir / "translations").mkdir(parents=True)
    (bdir / "checkpoints" / "glossary-snapshots").mkdir(parents=True)
    (bdir / "book.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": 1, "book_slug": SHU_SHI, "title": "术师手册"},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (bdir / "style.yaml").write_text("name: tien_hiep\n", encoding="utf-8")

    cat_rows, st_rows = [], []
    for cid in (*range(1, 9), 890, 891, 892, 893, 894):
        rf = bdir / "raw" / f"chuong-{cid:04d}.txt"
        tf = bdir / "translations" / f"chuong-{cid:04d}.txt"
        rf.write_text(f"第{cid}章\n正文测试内容。", encoding="utf-8")
        tf.write_text(f"# Chương {cid}: Test\n\nNội dung.", encoding="utf-8")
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

    def fake_agy(_prompt: str, *, model: str, phase: str):
        phases.append(phase)
        if phase.startswith("probe_"):
            raise AssertionError("probe must not run on malformed source_review JSON")
        return (
            "not valid json at all",
            {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 15},
            0.05,
        )

    class _FailLocal:
        def _chat_complete(self, *_a, **_kw):
            raise AssertionError("local GPU must not be called on malformed JSON")

    res = _decide_book_route(
        books,
        SHU_SHI,
        [
            {
                "key": "ss_cross_ood",
                "book": SHU_SHI,
                "group": "cross",
                "start": 890,
                "end": 894,
                "predecessor": 889,
                "snapshot": 860,
            }
        ],
        anchors={"digest": "d", "feature_version": "v2130-features-v1"},
        locks={"eval_open": True, "freeze_digest": "f"},
        agy_call=fake_agy,
        local=_FailLocal(),
        models={"escalation": "gemini-4-neon-medium", "global": "gemini-4-neon-high"},
        suite_name="v2130",
        out_root=tmp_path / "bench",
        use_orchestrator=False,
    )
    assert res["router_choice"] == "agy"
    assert res["source_review"] == {
        "status": "error",
        "reason": "malformed_source_review_json",
    }
    assert res["probe_verdict"] is None
    assert phases == [f"source_review_{SHU_SHI}"]


def test_decide_book_route_v2130_probe_uses_llama_cfg_and_deterministic_is_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tools.hybrid_benchmark.v2120 import live_runner

    books = tmp_path / "books"
    bdir = books / SHU_SHI
    (bdir / "raw").mkdir(parents=True)
    (bdir / "translations").mkdir(parents=True)
    (bdir / "checkpoints" / "glossary-snapshots").mkdir(parents=True)
    (bdir / "book.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": 1, "book_slug": SHU_SHI, "title": "术师手册"},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (bdir / "style.yaml").write_text("name: tien_hiep\n", encoding="utf-8")

    cat_rows, st_rows = [], []
    for cid in (*range(1, 9), 890, 891, 892, 893, 894):
        rf = bdir / "raw" / f"chuong-{cid:04d}.txt"
        tf = bdir / "translations" / f"chuong-{cid:04d}.txt"
        rf.write_text(
            "请假条\n今天休息。" if cid == 6 else f"第{cid}章\n亚修推开学院大门。",
            encoding="utf-8",
        )
        tf.write_text(f"# Chương {cid}: Test\n\nÁ Tu đẩy cửa.", encoding="utf-8")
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

    monkeypatch.setattr(
        live_runner,
        "classify",
        lambda _w, _a: {"label": "uncertain", "score": 12.25, "prose_count": 120},
    )

    captured_cfg: dict[str, object] = {}

    class _FakeOrch:
        def start(self, cfg):
            captured_cfg["llama_url"] = cfg.llama_url
            captured_cfg["llama_model"] = cfg.llama_model
            for cid in range(4, 9):
                tf = cfg.workspace_root / "translations" / f"chuong-{cid:04d}.txt"
                tf.write_text(f"# Chương {cid}: T\n\nDraft.", encoding="utf-8")
            return SimpleNamespace(status="completed")

    monkeypatch.setattr(live_runner, "BookOrchestrator", _FakeOrch)

    captured_rows: list[dict] = []
    import dich_truyen_agent.orchestrator.book_router as book_router

    orig_eval = book_router.evaluate_probe_results

    def _spy_eval(rows):
        captured_rows.extend(rows)
        return orig_eval(rows)

    monkeypatch.setattr(book_router, "evaluate_probe_results", _spy_eval)

    def fake_agy(_prompt: str, *, model: str, phase: str):
        if phase.startswith("source_review_"):
            return (
                json.dumps({"role": "source", "label": "uncertain"}),
                {"input_tokens": 50, "cache_read_tokens": 0, "output_tokens": 10},
                0.05,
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
                    "is_note": False,  # intentionally wrong model flag
                }
            ),
            {"input_tokens": 50, "cache_read_tokens": 0, "output_tokens": 10},
            0.05,
        )

    res = _decide_book_route(
        books,
        SHU_SHI,
        [
            {
                "key": "ss_cross_ood",
                "book": SHU_SHI,
                "group": "cross",
                "start": 890,
                "end": 894,
                "predecessor": 889,
                "snapshot": 860,
            }
        ],
        anchors={"digest": "d", "feature_version": "v2130-features-v1"},
        locks={"eval_open": True, "freeze_digest": "f"},
        agy_call=fake_agy,
        local=SimpleNamespace(),
        models={
            "escalation": "gemini-4-neon-medium",
            "global": "gemini-4-neon-high",
            "translation": "gemini-helium-medium",
        },
        suite_name="v2130",
        out_root=tmp_path / "bench",
        use_orchestrator=True,
        llama_cfg={"base_url": "http://127.0.0.1:9999", "llama_model": None},
    )
    assert captured_cfg["llama_url"] == "http://127.0.0.1:9999"
    assert captured_cfg["llama_model"] is None
    assert res["probe_verdict"] is not None
    by_cid = {r["chapter_id"]: r for r in captured_rows}
    assert by_cid[6]["is_note"] is True
    assert by_cid[4]["is_note"] is False


def test_cli_blocks_suite_manifest_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    from tools.hybrid_benchmark.v2120.cli import main
    from tools.hybrid_benchmark.v2120.manifest import manifest_digest

    root = tmp_path / "bench-mismatch"
    root.mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps({"manifest_digest": manifest_digest("v2120")}), encoding="utf-8"
    )
    (root / "calibration.json").write_text(
        json.dumps({"separates_anchors": True, "digest": "cal-d"}), encoding="utf-8"
    )
    (root / "freeze.json").write_text(
        json.dumps(
            {
                "freeze_digest": "fz-1",
                "manifest_digest": manifest_digest("v2120"),
            }
        ),
        encoding="utf-8",
    )
    (root / "locks.json").write_text(
        json.dumps(
            {
                "eval_open": True,
                "continuous_open": True,
                "freeze_digest": "fz-1",
            }
        ),
        encoding="utf-8",
    )

    for stage in ("dev", "eval", "continuous"):
        rc = main(["--root", str(root), "--suite", "v2130", stage])
        out = json.loads(capsys.readouterr().out.strip())
        assert rc == 3, stage
        assert out == {"status": "blocked", "error_code": "suite_manifest_mismatch"}


def test_load_single_pass_easy_texts_verifies_snapshot_sha_and_note_fallback(
    tmp_path: Path,
):
    from hashlib import sha256

    from tools.hybrid_benchmark.v2120.live_runner import _load_single_pass_easy_texts

    br = tmp_path / "branch-easy"
    rid = "run-v2131"
    snap_dir = br / "reports" / "runs" / rid / "pre_qa_snapshots"
    trans_dir = br / "translations"
    snap_dir.mkdir(parents=True)
    trans_dir.mkdir(parents=True)

    pre_4 = "# Chương 4: T\n\nBản pre-QA."
    post_4 = "# Chương 4: T\n\nBản post-QA đã vá."
    note_5 = "# Chương 5: Nghỉ\n\nHôm nay tác giả nghỉ."
    pre_6 = "# Chương 6: T\n\nKhông có snapshot."
    post_6 = "# Chương 6: T\n\nSau QA."

    rows = []
    for cid, post in ((4, post_4), (5, note_5), (6, post_6)):
        fname = f"chuong-{cid:04d}.txt"
        (trans_dir / fname).write_text(post, encoding="utf-8", newline="\n")
        rows.append({"chapter_id": cid, "translation_filename": fname})
    (br / "chapters.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "chapters": rows}), encoding="utf-8"
    )
    (snap_dir / "ch-0004.txt").write_text(pre_4, encoding="utf-8", newline="\n")
    (snap_dir / "ch-0005.txt").write_text("stale note", encoding="utf-8", newline="\n")

    prov = {
        "4": {
            "revision": "easy-v2",
            "promoted_sha256": sha256(pre_4.encode("utf-8")).hexdigest(),
            "is_note": False,
        },
        "5": {
            "revision": "easy-v2",
            "promoted_sha256": sha256(note_5.encode("utf-8")).hexdigest(),
            "is_note": True,
        },
        "6": {
            "revision": "easy-v2",
            "promoted_sha256": sha256(pre_6.encode("utf-8")).hexdigest(),
            "is_note": False,
        },
    }
    (br / "reports" / "easy-provenance.json").write_text(
        json.dumps(prov), encoding="utf-8"
    )

    l_texts, h_texts = _load_single_pass_easy_texts(
        br, rid, [4, 5, 6], {4: "prose", 5: "prose", 6: "prose"}
    )
    assert l_texts[4] == pre_4
    assert h_texts[4] == post_4
    # is_note=True falls back to translations/
    assert l_texts[5] == note_5
    assert h_texts[5] == note_5
    # Missing snapshot falls back to translations/
    assert l_texts[6] == post_6
    assert h_texts[6] == post_6

    # Label author_note also falls back to translations/ even if provenance has is_note=False
    l_lbl, _ = _load_single_pass_easy_texts(br, rid, [4], {4: "author_note"})
    assert l_lbl[4] == post_4

    # Tampered snapshot fails SHA-256 verification
    (snap_dir / "ch-0004.txt").write_text("tampered", encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="pre_qa_snapshot sha256 mismatch"):
        _load_single_pass_easy_texts(br, rid, [4], {4: "prose"})


def test_run_slices_stage_v2131_single_pass_calls_orchestrator_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from hashlib import sha256

    from tools.hybrid_benchmark.v2120 import live_runner

    books = tmp_path / "books"
    bdir = books / SHU_SHI
    (bdir / "raw").mkdir(parents=True)
    (bdir / "translations").mkdir(parents=True)
    (bdir / "checkpoints" / "glossary-snapshots").mkdir(parents=True)
    (bdir / "book.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": 1, "book_slug": SHU_SHI, "title": "术师手册"},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (bdir / "style.yaml").write_text("name: tien_hiep\n", encoding="utf-8")

    cat_rows, st_rows = [], []
    for cid in (1049, 1050, 1051):
        rf = bdir / "raw" / f"chuong-{cid:04d}.txt"
        tf = bdir / "translations" / f"chuong-{cid:04d}.txt"
        rf.write_text(f"第{cid}章\n正文测试。", encoding="utf-8")
        tf.write_text(f"# Chương {cid}: T\n\nNội dung.", encoding="utf-8")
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
    (bdir / "checkpoints" / "glossary-snapshots" / "chapter-1020.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "terms": {}}), encoding="utf-8"
    )

    easy_calls: list[dict[str, object]] = []

    class _FakeOrch:
        def start(self, cfg):
            if cfg.hybrid_quality_profile == "easy":
                easy_calls.append(
                    {
                        "start_at": cfg.start_at,
                        "stop_after": cfg.stop_after,
                        "qa_repair": cfg.qa_repair,
                        "revision": cfg.hybrid_quality_revision,
                        "llama_autostart": cfg.llama_autostart,
                    }
                )
            snap_dir = (
                cfg.workspace_root
                / "reports"
                / "runs"
                / cfg.run_id
                / "pre_qa_snapshots"
            )
            snap_dir.mkdir(parents=True, exist_ok=True)
            prov = {}
            for cid in (1050, 1051):
                pre = f"# Chương {cid}: T\n\nPre {cid}."
                post = f"# Chương {cid}: T\n\nPost {cid}."
                (
                    cfg.workspace_root / "translations" / f"chuong-{cid:04d}.txt"
                ).write_text(post, encoding="utf-8", newline="\n")
                if cfg.hybrid_quality_profile == "easy":
                    (snap_dir / f"ch-{cid:04d}.txt").write_text(
                        pre, encoding="utf-8", newline="\n"
                    )
                    prov[str(cid)] = {
                        "revision": "easy-v2",
                        "promoted_sha256": sha256(pre.encode("utf-8")).hexdigest(),
                        "is_note": False,
                    }
            if prov:
                (cfg.workspace_root / "reports" / "easy-provenance.json").write_text(
                    json.dumps(prov), encoding="utf-8"
                )
            return SimpleNamespace(status="completed", error_code=None)

    monkeypatch.setattr(live_runner, "BookOrchestrator", _FakeOrch)

    def fake_agy(prompt: str, *, model: str, phase: str):
        u = {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 20}
        if phase.startswith("blind_"):
            cands = json.loads(
                prompt.split("<candidates>\n")[1].split("\n</candidates>")[0]
            )
            rating = {
                "values": [8.5] * 5,
                "errors": 0,
                "findings": [],
                "brackets_ok": True,
            }
            return json.dumps({"ratings": {k: rating for k in cands}}), u, 0.01
        return json.dumps({"label": "prose"}), u, 0.01

    import shutil

    from tools.hybrid_benchmark.v2120.workspace import PROJECT_ROOT

    stage_dir = PROJECT_ROOT / ".tmp-bench" / "v2131" / f"_pytest-sp-{tmp_path.name}"
    try:
        per_slice, _, _ = live_runner._run_slices_stage(
            stage_dir=stage_dir,
            specs=[
                {
                    "key": "ss_cross_v3",
                    "book": SHU_SHI,
                    "group": "cross",
                    "start": 1050,
                    "end": 1051,
                    "predecessor": 1049,
                    "snapshot": 1020,
                    "notes": (),
                }
            ],
            books=books,
            locks={"eval_open": True, "freeze_digest": "f"},
            models={
                "global": "gemini-4-neon-high",
                "translation": "gemini-helium-medium",
                "escalation": "gemini-4-neon-medium",
            },
            llama_cfg={
                "base_url": "http://127.0.0.1:1235",
                "llama_model": None,
                "hybrid_glossary_mode": "local",
            },
            mgr=SimpleNamespace(
                is_healthy=lambda: True, start=lambda: None, stop=lambda: None
            ),
            local=SimpleNamespace(),
            agy_call=fake_agy,
            use_orchestrator=True,
            seed_prefix="v2131-test",
            presealed_labels={"ss_cross_v3": {1050: "prose", 1051: "prose"}},
            suite_name="v2131",
        )
        assert easy_calls == [
            {
                "start_at": "translate",
                "stop_after": "qa",
                "qa_repair": "auto",
                "revision": "easy-v2",
                "llama_autostart": False,
            }
        ]
        assert (stage_dir / "private" / "ss_cross_v3" / "L" / "ch-1050.txt").read_text(
            encoding="utf-8"
        ) == "# Chương 1050: T\n\nPre 1050."
        assert (stage_dir / "private" / "ss_cross_v3" / "H" / "ch-1050.txt").read_text(
            encoding="utf-8"
        ) == "# Chương 1050: T\n\nPost 1050."
        assert per_slice["ss_cross_v3"]["complete"] is True
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)


@pytest.mark.parametrize(
    ("pending_approval", "error_code", "should_raise"),
    [
        (None, "weekly_quota_floor_breached", True),
        ("qa_approval", None, False),
    ],
)
def test_run_slices_stage_v2131_single_pass_paused_handling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pending_approval: str | None,
    error_code: str | None,
    should_raise: bool,
):
    from hashlib import sha256
    import shutil

    from tools.hybrid_benchmark.v2120 import live_runner
    from tools.hybrid_benchmark.v2120.workspace import PROJECT_ROOT

    books = tmp_path / "books"
    bdir = books / SHU_SHI
    (bdir / "raw").mkdir(parents=True)
    (bdir / "translations").mkdir(parents=True)
    (bdir / "checkpoints" / "glossary-snapshots").mkdir(parents=True)
    (bdir / "book.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": 1, "book_slug": SHU_SHI, "title": "术师手册"},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (bdir / "style.yaml").write_text("name: tien_hiep\n", encoding="utf-8")

    cat_rows, st_rows = [], []
    for cid in (1049, 1050, 1051):
        rf = bdir / "raw" / f"chuong-{cid:04d}.txt"
        tf = bdir / "translations" / f"chuong-{cid:04d}.txt"
        rf.write_text(f"第{cid}章\n正文测试。", encoding="utf-8")
        tf.write_text(f"# Chương {cid}: T\n\nNội dung.", encoding="utf-8")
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
    (bdir / "checkpoints" / "glossary-snapshots" / "chapter-1020.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "terms": {}}), encoding="utf-8"
    )

    class _FakeOrch:
        def start(self, cfg):
            snap_dir = (
                cfg.workspace_root
                / "reports"
                / "runs"
                / cfg.run_id
                / "pre_qa_snapshots"
            )
            snap_dir.mkdir(parents=True, exist_ok=True)
            prov = {}
            for cid in (1050, 1051):
                pre = f"# Chương {cid}: T\n\nPre {cid}."
                post = f"# Chương {cid}: T\n\nPost {cid}."
                (
                    cfg.workspace_root / "translations" / f"chuong-{cid:04d}.txt"
                ).write_text(post, encoding="utf-8", newline="\n")
                if cfg.hybrid_quality_profile == "easy":
                    (snap_dir / f"ch-{cid:04d}.txt").write_text(
                        pre, encoding="utf-8", newline="\n"
                    )
                    prov[str(cid)] = {
                        "revision": "easy-v2",
                        "promoted_sha256": sha256(pre.encode("utf-8")).hexdigest(),
                        "is_note": False,
                    }
            if prov:
                (cfg.workspace_root / "reports" / "easy-provenance.json").write_text(
                    json.dumps(prov), encoding="utf-8"
                )
                return SimpleNamespace(
                    status="paused",
                    pending_approval=pending_approval,
                    error_code=error_code,
                    error_message=error_code,
                )
            return SimpleNamespace(
                status="completed",
                pending_approval=None,
                error_code=None,
                error_message=None,
            )

    monkeypatch.setattr(live_runner, "BookOrchestrator", _FakeOrch)

    def fake_agy(prompt: str, *, model: str, phase: str):
        u = {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 20}
        if phase.startswith("blind_"):
            cands = json.loads(
                prompt.split("<candidates>\n")[1].split("\n</candidates>")[0]
            )
            rating = {
                "values": [8.5] * 5,
                "errors": 0,
                "findings": [],
                "brackets_ok": True,
            }
            return json.dumps({"ratings": {k: rating for k in cands}}), u, 0.01
        return json.dumps({"label": "prose"}), u, 0.01

    stage_dir = PROJECT_ROOT / ".tmp-bench" / "v2131" / f"_pytest-sp-p-{tmp_path.name}"
    try:
        kwargs = dict(
            stage_dir=stage_dir,
            specs=[
                {
                    "key": "ss_cross_v3",
                    "book": SHU_SHI,
                    "group": "cross",
                    "start": 1050,
                    "end": 1051,
                    "predecessor": 1049,
                    "snapshot": 1020,
                    "notes": (),
                }
            ],
            books=books,
            locks={"eval_open": True, "freeze_digest": "f"},
            models={
                "global": "gemini-4-neon-high",
                "translation": "gemini-helium-medium",
                "escalation": "gemini-4-neon-medium",
            },
            llama_cfg={
                "base_url": "http://127.0.0.1:1235",
                "llama_model": None,
                "hybrid_glossary_mode": "local",
            },
            mgr=SimpleNamespace(
                is_healthy=lambda: True, start=lambda: None, stop=lambda: None
            ),
            local=SimpleNamespace(),
            agy_call=fake_agy,
            use_orchestrator=True,
            seed_prefix="v2131-test",
            presealed_labels={"ss_cross_v3": {1050: "prose", 1051: "prose"}},
            suite_name="v2131",
        )
        if should_raise:
            with pytest.raises(RuntimeError, match="easy translate\\+qa failed"):
                live_runner._run_slices_stage(**kwargs)
        else:
            per_slice, _, _ = live_runner._run_slices_stage(**kwargs)
            assert per_slice["ss_cross_v3"]["complete"] is True
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
