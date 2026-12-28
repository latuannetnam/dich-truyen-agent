from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pytest

from dich_truyen_agent.models import (
    BookState,
    ChapterCatalog,
    StageRecord,
    StageStatus,
)
from dich_truyen_agent.orchestrator.final_qa import run_final_qa
from dich_truyen_agent.orchestrator.routing_store import RoutingStore
from dich_truyen_agent.storage import (
    atomic_write_text,
    atomic_write_yaml,
    load_yaml_model,
    sha256_file,
)
from orchestrator_support import build_crawl_approved_workspace


@pytest.fixture
def final_case(tmp_path: Path):
    def _run(
        *,
        new_dependent_error: bool = False,
        pause_after: int | None = None,
        resume: bool = False,
    ):
        wf = build_crawl_approved_workspace(tmp_path / "final-book", chapter_count=2)
        cat = load_yaml_model(wf.catalog, ChapterCatalog)
        st = load_yaml_model(wf.state, BookState)
        st = st.model_copy(update={"easy_revision_managed": True})
        for i, ch in enumerate(cat.chapters):
            tf = wf.root / "translations" / ch.translation_filename
            tf.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(
                tf, f"# Chương {ch.chapter_id}: Test\n\nBản cũ {ch.chapter_id}.\n"
            )
            st.chapters[i].translation = StageRecord(
                status=StageStatus.COMPLETED,
                canonical_path=f"translations/{ch.translation_filename}",
                sha256=sha256_file(tf),
            )
        atomic_write_yaml(wf.state, st)

        run_dir = wf.root / "reports" / "runs" / "run-1"
        store = RoutingStore(run_dir)
        scope = "s" * 64
        scan_calls = 0

        def scan(root: Path) -> list[dict]:
            nonlocal scan_calls
            scan_calls += 1
            ch1_file = root / "translations" / cat.chapters[0].translation_filename
            ch2_file = root / "translations" / cat.chapters[1].translation_filename
            if new_dependent_error:
                # Always reports a brand-new dependent error on alternating chapters
                target_ch = 1 if (scan_calls % 2 == 1) else 2
                tf = ch1_file if target_ch == 1 else ch2_file
                return [
                    {
                        "chapter_id": target_ch,
                        "severity": "error",
                        "reason_code": f"dep_err_{scan_calls}",
                        "content_hash": sha256_file(tf),
                        "source_hash": sha256(b"src").hexdigest(),
                    }
                ]
            return []

        def repair_group(group: dict, texts: dict[int, str], round_no: int) -> dict:
            if (
                pause_after is not None
                and round_no == pause_after
                and not resume_flag["active"]
            ):
                return {"status": "paused", "error_code": "quota_pause_weekly"}
            return {
                "status": "ok",
                "replacements": {
                    cid: txt.replace("Bản cũ", f"Bản mới r{round_no}")
                    for cid, txt in texts.items()
                },
            }

        resume_flag = {"active": False}
        ctx = {
            "store": store,
            "scope_digest": scope,
            "epoch": 0,
            "provenance": lambda root: {
                "scope": [1, 2],
                "chapters": {
                    ch.chapter_id: {
                        "revision": "easy-v1",
                        "verified": True,
                        "content_hash": sha256_file(
                            root / "translations" / ch.translation_filename
                        ),
                        "source_hash": sha256(b"src").hexdigest(),
                    }
                    for ch in cat.chapters
                },
            },
            "scan_findings": scan,
            "repair_group": repair_group,
        }
        res = run_final_qa(wf.root, ctx, mode="auto")
        if resume and res["status"] == "paused":
            resume_flag["active"] = True
            res = run_final_qa(wf.root, ctx, mode="auto")
        return res

    return _run


def test_two_rounds_survive_resume(final_case):
    r = final_case(new_dependent_error=True, pause_after=1, resume=True)
    assert r["rounds"] == 2 and r["status"] == "blocked"
    assert r["error_code"] == "needs_repair"


def test_report_warning_only_mixed_agy_hold_and_manual_manifest(tmp_path: Path):
    import json
    from dich_truyen_agent.orchestrator.final_qa import validate_manual_manifest

    wf = build_crawl_approved_workspace(tmp_path / "manual-book", chapter_count=2)
    cat = load_yaml_model(wf.catalog, ChapterCatalog)
    st = load_yaml_model(wf.state, BookState).model_copy(
        update={"easy_revision_managed": True}
    )
    files = {}
    for i, ch in enumerate(cat.chapters):
        tf = wf.root / "translations" / ch.translation_filename
        tf.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(tf, f"# Chương {ch.chapter_id}: T\n\nCũ {ch.chapter_id}.\n")
        st.chapters[i].translation = StageRecord(
            status=StageStatus.COMPLETED,
            canonical_path=f"translations/{ch.translation_filename}",
            sha256=sha256_file(tf),
        )
        files[ch.chapter_id] = tf
    atomic_write_yaml(wf.state, st)
    store = RoutingStore(wf.root / "reports" / "runs" / "run-1")
    scope = "m" * 64

    # 1. Warning-only -> zero repair calls
    rep_calls = 0

    def spy_repair(*_a):
        nonlocal rep_calls
        rep_calls += 1
        return {"status": "ok", "replacements": {}}

    w_res = run_final_qa(
        wf.root,
        {
            "store": store,
            "scope_digest": scope,
            "scan_findings": lambda _r: [
                {"chapter_id": 1, "severity": "warning", "reason_code": "style"}
            ],
            "repair_group": spy_repair,
        },
        mode="auto",
    )
    assert w_res["status"] == "ok"
    assert rep_calls == 0

    # 2. Report-only -> zero repair calls even on errors
    r_res = run_final_qa(
        wf.root,
        {
            "store": store,
            "scope_digest": scope,
            "scan_findings": lambda _r: [
                {
                    "chapter_id": 1,
                    "severity": "error",
                    "reason_code": "alias",
                    "content_hash": sha256_file(files[1]),
                }
            ],
            "repair_group": spy_repair,
        },
        mode="report",
    )
    assert r_res["status"] == "blocked"
    assert rep_calls == 0

    # 3. Easy + pure-agy dependency group held when agy check fails (never sent to Gemma!)
    h_res = run_final_qa(
        wf.root,
        {
            "store": store,
            "scope_digest": scope,
            "provenance": lambda _r: {
                "scope": [1, 2],
                "chapters": {
                    1: {
                        "revision": "easy-v1",
                        "verified": True,
                        "content_hash": sha256_file(files[1]),
                    },
                    2: {
                        "revision": "agy",
                        "verified": True,
                        "content_hash": sha256_file(files[2]),
                    },
                },
                "term_index": {"甲": {1, 2}},
            },
            "scan_findings": lambda _r: [
                {
                    "chapter_id": 1,
                    "severity": "error",
                    "reason_code": "alias",
                    "term": "甲",
                    "content_hash": sha256_file(files[1]),
                }
            ],
            "verify_agy_dependency": lambda _deps, _jobs: {"ok": False},
            "repair_group": spy_repair,
        },
        mode="auto",
    )
    assert h_res["status"] == "blocked"
    assert rep_calls == 0

    # 4. Manual manifest validates hash/path/group and rejects stale base_hash
    staging_fix = wf.root / "staging" / "ch1-fix.txt"
    staging_fix.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(staging_fix, "# Chương 1: T\n\nĐã sửa tay.\n")
    manifest = wf.root / "staging" / "fix.json"
    manifest.write_text(
        json.dumps(
            {
                "group_id": "g1",
                "entries": [
                    {
                        "chapter_id": 1,
                        "source_hash": "s1",
                        "base_hash": "STALE",
                        "finding_ids": ["f1"],
                        "path": "staging/ch1-fix.txt",
                        "proposed_sha256": sha256_file(staging_fix),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="stale base_hash"):
        validate_manual_manifest(
            wf.root, manifest, {"group_id": "g1", "chapter_ids": [1]}
        )

    # Fix base_hash -> passes validation
    manifest.write_text(
        json.dumps(
            {
                "group_id": "g1",
                "entries": [
                    {
                        "chapter_id": 1,
                        "source_hash": "s1",
                        "base_hash": sha256_file(files[1]),
                        "finding_ids": ["f1"],
                        "path": "staging/ch1-fix.txt",
                        "proposed_sha256": sha256_file(staging_fix),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    repl = validate_manual_manifest(
        wf.root, manifest, {"group_id": "g1", "chapter_ids": [1]}
    )
    assert repl[1] == "# Chương 1: T\n\nĐã sửa tay.\n"
