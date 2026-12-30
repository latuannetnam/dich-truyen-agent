from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

import pytest

from dich_truyen_agent.checkpoints import CheckpointType, approve_current_qa, check_gate
from dich_truyen_agent.models import (
    BookState,
    ChapterCatalog,
    OperationStatus,
    QAReport,
    StageRecord,
    StageStatus,
)
from dich_truyen_agent.orchestrator.easy_pipeline import run_easy_chapter
from dich_truyen_agent.orchestrator.final_qa import run_final_qa
from dich_truyen_agent.orchestrator.routing_store import RoutingStore
from dich_truyen_agent.qa_transaction import (
    begin_revision,
    commit_revision,
    recover_revision,
    repair_pending,
)
from dich_truyen_agent.storage import (
    atomic_write_text,
    atomic_write_yaml,
    load_yaml_model,
    sha256_file,
)
from orchestrator_support import build_crawl_approved_workspace
from tools.hybrid_benchmark.v2120.cli import PROJECT_ROOT, main


@pytest.fixture
def cli_case(tmp_path: Path):
    def _run(stage: str, *, locked: bool = True) -> int:
        root = tmp_path / "bench"
        root.mkdir(parents=True, exist_ok=True)
        return main(["--root", str(root), stage])

    return _run


def test_no_premature_open(cli_case):
    assert cli_case("continuous", locked=True) == 3
    assert cli_case("offline-check", locked=True) == 0
    assert cli_case("eval", locked=True) == 3


def test_cli_matrix_and_books_overlap_guard(tmp_path: Path):
    root = tmp_path / "bench-matrix"
    root.mkdir(parents=True, exist_ok=True)
    # dev without calibration -> blocked (3)
    assert main(["--root", str(root), "dev"]) == 3
    # dev with calibration -> paused awaiting GPU confirmation (2)
    (root / "calibration.json").write_text(
        json.dumps({"separates_anchors": True, "digest": "cal-d"}), encoding="utf-8"
    )
    assert main(["--root", str(root), "dev"]) == 2
    # freeze without dev_metrics -> blocked (3)
    assert main(["--root", str(root), "freeze"]) == 3
    # freeze with failing metrics -> blocked (3)
    (root / "dev_metrics.json").write_text(
        json.dumps(
            {
                "complete": True,
                "local": 7.0,
                "hybrid": 7.0,
                "agy": 9.0,
                "cost_ratio": 0.1,
                "throughput_ratio": 1.0,
            }
        ),
        encoding="utf-8",
    )
    assert main(["--root", str(root), "freeze"]) == 3
    # freeze with passing metrics -> ok (0)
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
                "qa_mode": "selective",
            }
        ),
        encoding="utf-8",
    )
    assert main(["--root", str(root), "freeze"]) == 0
    locks = json.loads((root / "locks.json").read_text(encoding="utf-8"))
    assert locks["eval_open"] is True
    assert locks["freeze_digest"]
    gm = json.loads((root / "group_metrics.json").read_text(encoding="utf-8"))
    assert "dev" in gm
    # After freeze, eval opens to GPU confirmation (2) while continuous stays blocked (3)
    assert main(["--root", str(root), "eval"]) == 2
    assert main(["--root", str(root), "continuous"]) == 3
    assert main(["--root", str(root), "report"]) == 0

    # Overlapping protected books directory is blocked (3)
    assert (
        main(["--root", str(PROJECT_ROOT / "books" / "forbidden"), "offline-check"])
        == 3
    )


@pytest.fixture
def run_flow(tmp_path: Path):
    def _run(
        *,
        chapters: int,
        audit_failures: list[int],
        confirmation_failures: int,
        late_error: int,
        crash: str,
        resume: bool,
    ) -> dict:
        wf = build_crawl_approved_workspace(tmp_path / "flow41", chapter_count=chapters)
        cat = load_yaml_model(wf.catalog, ChapterCatalog)
        st = load_yaml_model(wf.state, BookState).model_copy(
            update={"easy_revision_managed": True}
        )
        run_dir = wf.root / "reports" / "runs" / "run-1"
        store = RoutingStore(run_dir)
        scope = "f" * 64

        engine_by_chapter: dict[int, str] = {}
        audit_ids: list[int] = []
        committed_repairs: list[int] = []
        official_count = 0
        streak = 0
        first_fail: int | None = None
        current_engine = "hybrid"
        between_passages: list[dict] = []
        prior_passages: list[dict] = []

        for idx, ch in enumerate(cat.chapters):
            cid = ch.chapter_id
            engine_by_chapter[cid] = current_engine
            tf = wf.root / "translations" / ch.translation_filename
            tf.parent.mkdir(parents=True, exist_ok=True)
            if current_engine == "hybrid":
                raw = f"第{cid}章\n林青走进山门。"
                res = run_easy_chapter(
                    cid,
                    {
                        "workspace": wf.root,
                        "run_dir": run_dir,
                        "scope_digest": scope,
                        "epoch": 0,
                        "store": store,
                        "official_count": official_count,
                        "streak": streak,
                        "first_fail_chapter": first_fail,
                        "raw": raw,
                        "ahead": [],
                        "locked": {},
                        "style": {"name": "tien_hiep"},
                        "tail": "",
                        "predecessor_ok": True,
                        "slot": 16384,
                        "qa_mode": "selective",
                        "local_generate": lambda _p, c=cid: (
                            f"# Chương {c}: Test\n\nBản dịch {c}.\n"
                        ),
                        "audit": lambda _r, _v, _c: {
                            "status": "ok",
                            "findings": [],
                            "coverage": {"complete": True},
                            "public_findings": [],
                            "usage": {},
                        },
                        "monitor_audit": lambda cand, c=cid: (
                            audit_ids.append(c)
                            or {
                                "status": "ok",
                                "result": {
                                    "score": 6.5 if c in audit_failures else 8.5,
                                    "errors": 1 if c in audit_failures else 0,
                                },
                            }
                        ),
                        "monitor_rescue": lambda cand: {
                            "status": "ok",
                            "candidate": cand,
                        },
                        "between_passages": between_passages,
                        "prior_passages": prior_passages,
                        "confirm": lambda _k, samples: {
                            "status": "ok",
                            "result": {
                                "passages": [
                                    {
                                        "chapter_id": s["chapter_id"],
                                        "score": 6.0
                                        if i < confirmation_failures
                                        else 8.5,
                                        "errors": 1 if i < confirmation_failures else 0,
                                        "brackets_ok": True,
                                    }
                                    for i, s in enumerate(samples)
                                ]
                            },
                        },
                        "promote": lambda _cid, txt, _d, _oh, p=tf: (
                            atomic_write_text(p, txt) or sha256_file(p)
                        ),
                    },
                )
                assert res["status"] == "ok"
                official_count = res["official_count"]
                if res["new_streak"] == 1 and streak == 0:
                    first_fail = cid
                streak = res["new_streak"]
                if res.get("should_lock"):
                    current_engine = "agy"
                passage_item = {
                    "chapter_id": cid,
                    "is_note": False,
                    "agy_replaced": False,
                    "raw": raw,
                    "vi": tf.read_text(encoding="utf-8"),
                }
                if cid <= 20:
                    prior_passages.append(passage_item)
                elif cid < 40:
                    between_passages.append(passage_item)
            else:
                atomic_write_text(tf, f"# Chương {cid}: Test\n\nAgy {cid}.\n")
            st.chapters[idx].translation = StageRecord(
                status=StageStatus.COMPLETED,
                canonical_path=f"translations/{ch.translation_filename}",
                sha256=sha256_file(tf),
            )

        atomic_write_yaml(wf.state, st)
        atomic_write_text(
            wf.root / "reports" / "qa-repair.yaml", "schema_version: 1\nrounds: 0\n"
        )
        atomic_write_text(
            wf.root / "reports" / "routing-pointer.json",
            '{"schema_version": 1, "locked_engine": "agy"}\n',
        )
        ok_rep = QAReport(
            summary={
                "total_chapters": chapters,
                "findings_count": 0,
                "error_count": 0,
                "warning_count": 0,
                "passed": True,
            }
        )
        assert approve_current_qa(wf.root, report=ok_rep).status == OperationStatus.OK

        # Inject late repairable error at chapter 12, crash after first text, then resume.
        ch_late_file = (
            wf.root / "translations" / cat.chapters[late_error - 1].translation_filename
        )
        rev = begin_revision(
            wf.root,
            {"group_id": "late-g1", "scope_digest": scope, "epoch": 0},
            {
                late_error: f"# Chương {late_error}: Test\n\nBản sửa cuối {late_error}.\n"
            },
        )
        try:
            commit_revision(wf.root, rev, failpoint=crash)
        except RuntimeError:
            pass
        if resume:
            rec_status = recover_revision(wf.root)
            assert rec_status == "committed"
            committed_repairs.append(late_error)

        # Re-scan final QA (must NOT re-run periodic audits and must NOT unlock agy!)
        fqa = run_final_qa(
            wf.root,
            {
                "store": store,
                "scope_digest": scope,
                "epoch": 0,
                "scan_findings": lambda _r: [],
                "provenance": lambda _r: {
                    "scope": list(range(1, chapters + 1)),
                    "chapters": {
                        ch.chapter_id: {
                            "revision": "easy-v1" if ch.chapter_id <= 40 else "agy",
                            "verified": True,
                            "content_hash": sha256_file(
                                wf.root / "translations" / ch.translation_filename
                            ),
                            "source_hash": sha256(b"s").hexdigest(),
                        }
                        for ch in cat.chapters
                    },
                },
            },
            mode="auto",
        )
        assert fqa["status"] == "ok"
        assert ch_late_file.read_text(encoding="utf-8").endswith(
            f"Bản sửa cuối {late_error}.\n"
        )
        old_approval_valid = (
            check_gate(wf.root, CheckpointType.QA_APPROVED).status == OperationStatus.OK
        )
        locked_after = store.load(scope)["locked_engine"]
        assert locked_after == "agy"
        return {
            "engine_by_chapter": engine_by_chapter,
            "audit_ids": audit_ids,
            "committed_repairs": committed_repairs,
            "old_approval_valid": old_approval_valid,
            "pending": repair_pending(wf.root),
            "qa_errors": 0,
        }

    return _run


def test_repair_after_handoff_does_not_reset_route(run_flow):
    result = run_flow(
        chapters=41,
        audit_failures=[20, 40],
        confirmation_failures=2,
        late_error=12,
        crash="after_first_text",
        resume=True,
    )
    assert result["engine_by_chapter"][41] == "agy"
    assert result["audit_ids"] == [20, 40]
    assert result["committed_repairs"] == [12]
    assert result["old_approval_valid"] is False
    assert result["pending"] is False
    assert result["qa_errors"] == 0


def test_cli_suite_v2130_and_reuse_baselines_forwarding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from tools.hybrid_benchmark.v2120 import live_runner
    from tools.hybrid_benchmark.v2120.manifest import manifest_digest

    root = tmp_path / "bench-v2130"
    root.mkdir(parents=True, exist_ok=True)
    books = tmp_path / "books"
    books.mkdir()
    reuse_from = tmp_path / "prior-v2120"
    reuse_from.mkdir()

    assert main(["--root", str(root), "--suite", "v2130", "offline-check"]) == 0
    offline = json.loads((root / "offline.json").read_text(encoding="utf-8"))
    assert offline["manifest_digest"] == manifest_digest("v2130")
    assert offline["group_sizes"] == {
        "dev": 15,
        "eval": 15,
        "cross": 15,
        "continuous": 40,
    }

    # Invalid suite rejected by argparse
    with pytest.raises(SystemExit):
        main(["--root", str(root), "--suite", "v9999", "offline-check"])

    (root / "calibration.json").write_text(
        json.dumps({"separates_anchors": True, "digest": "cal-v2130"}),
        encoding="utf-8",
    )
    calls: list[tuple[str, dict]] = []

    def fake_dev(root_arg, books_arg, **kwargs):
        calls.append(("dev", kwargs))
        return {"passed": True, "winning_mode": "selective"}

    def fake_eval(root_arg, books_arg, **kwargs):
        calls.append(("eval", kwargs))
        return {"decision": {"main_45_pass": True, "can_open_continuous": True}}

    def fake_cont(root_arg, books_arg, **kwargs):
        calls.append(("continuous", kwargs))
        return {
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
            "qa_mode": "selective",
        }

    monkeypatch.setattr(live_runner, "run_dev_15", fake_dev)
    monkeypatch.setattr(live_runner, "run_eval_and_cross", fake_eval)
    monkeypatch.setattr(live_runner, "run_continuous_40", fake_cont)

    # Default v2120 omits non-default kwargs for backward compatibility
    assert (
        main(
            [
                "--root",
                str(root),
                "dev",
                "--books",
                str(books),
                "--confirm-gpu",
            ]
        )
        == 0
    )
    assert "suite_name" not in calls[-1][1]
    assert "reuse_baselines_from" not in calls[-1][1]

    # v2130 forwards suite_name and reuse_baselines_from
    assert (
        main(
            [
                "--root",
                str(root),
                "--suite",
                "v2130",
                "dev",
                "--books",
                str(books),
                "--reuse-baselines-from",
                str(reuse_from),
                "--confirm-gpu",
            ]
        )
        == 0
    )
    assert calls[-1][1]["suite_name"] == "v2130"
    assert calls[-1][1]["reuse_baselines_from"] == reuse_from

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
                "qa_mode": "selective",
            }
        ),
        encoding="utf-8",
    )
    assert main(["--root", str(root), "--suite", "v2130", "freeze"]) == 0
    fz = json.loads((root / "freeze.json").read_text(encoding="utf-8"))
    assert fz["manifest_digest"] == manifest_digest("v2130")

    assert (
        main(
            [
                "--root",
                str(root),
                "--suite",
                "v2130",
                "eval",
                "--books",
                str(books),
                "--confirm-gpu",
            ]
        )
        == 0
    )
    assert calls[-1][1]["suite_name"] == "v2130"

    locks = json.loads((root / "locks.json").read_text(encoding="utf-8"))
    locks["continuous_open"] = True
    (root / "locks.json").write_text(json.dumps(locks), encoding="utf-8")
    assert (
        main(
            [
                "--root",
                str(root),
                "--suite",
                "v2130",
                "continuous",
                "--books",
                str(books),
                "--confirm-gpu",
            ]
        )
        == 0
    )
    assert calls[-1][1]["suite_name"] == "v2130"
