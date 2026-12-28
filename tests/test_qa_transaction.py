from __future__ import annotations

from pathlib import Path

import pytest

from dich_truyen_agent.qa_transaction import (
    begin_revision,
    commit_revision,
    recover_revision,
    repair_pending,
)
from dich_truyen_agent.storage import atomic_write_text, sha256_file


@pytest.fixture
def revision_case(tmp_path: Path):
    def _run(*, crash: str | None = None, external_edit: bool = False):
        ws = tmp_path / f"ws-{crash or 'ok'}-{int(external_edit)}"
        trans = ws / "translations"
        trans.mkdir(parents=True)
        (ws / "checkpoints").mkdir(parents=True)
        (ws / "reports").mkdir(parents=True)
        f1 = trans / "chapter-0001.txt"
        f2 = trans / "chapter-0002.txt"
        atomic_write_text(f1, "Old 1")
        atomic_write_text(f2, "Old 2")
        atomic_write_text(ws / "checkpoints" / "qa-approved.yaml", "approved: true\n")
        state_file = ws / "state.yaml"
        atomic_write_text(
            state_file,
            f"schema_version: 1\nchapters:\n"
            f"- chapter_id: 1\n  translation:\n    status: completed\n    sha256: {sha256_file(f1)}\n"
            f"- chapter_id: 2\n  translation:\n    status: completed\n    sha256: {sha256_file(f2)}\n",
        )
        group = {
            "group_id": "g1",
            "scope_digest": "s" * 64,
            "epoch": 0,
            "chapter_ids": [1, 2],
        }
        rev = begin_revision(ws, group, {1: "New 1", 2: "New 2"})
        if crash == "after_first_text":
            try:
                commit_revision(ws, rev, failpoint="after_first_text")
            except RuntimeError:
                pass
        if external_edit:
            atomic_write_text(f2, "USER MANUAL EDIT")
        status = recover_revision(ws)
        return {
            "status": status,
            "external_preserved": f2.read_text(encoding="utf-8") == "USER MANUAL EDIT"
            if external_edit
            else True,
            "exportable": (ws / "checkpoints" / "qa-approved.yaml").exists()
            and not repair_pending(ws),
            "pending": repair_pending(ws),
            "f1": f1.read_text(encoding="utf-8"),
            "f2": f2.read_text(encoding="utf-8"),
        }

    return _run


def test_crash_cannot_publish_partial(revision_case):
    r = revision_case(crash="after_first_text", external_edit=True)
    assert r["status"] == "blocked"
    assert r["external_preserved"] and not r["exportable"]


@pytest.mark.parametrize(
    "fp",
    [
        "after_invalidate",
        "after_first_text",
        "before_state",
        "after_state",
        "after_commit_before_pointer",
    ],
)
def test_recover_rolls_forward_cleanly_at_every_failpoint(revision_case, fp: str):
    r = revision_case(crash=fp, external_edit=False)
    assert r["status"] == "committed"
    assert r["f1"] == "New 1" and r["f2"] == "New 2"
    assert r["pending"] is False
    # Prior QA approval MUST stay invalidated after revision
    assert r["exportable"] is False


def test_missing_after_backup_rolls_back_and_keeps_qa_invalid(tmp_path: Path):
    ws = tmp_path / "ws-rollback"
    trans = ws / "translations"
    trans.mkdir(parents=True)
    (ws / "checkpoints").mkdir(parents=True)
    (ws / "reports").mkdir(parents=True)
    f1 = trans / "chapter-0001.txt"
    f2 = trans / "chapter-0002.txt"
    atomic_write_text(f1, "Old 1")
    atomic_write_text(f2, "Old 2")
    atomic_write_text(ws / "checkpoints" / "qa-approved.yaml", "approved: true\n")
    atomic_write_text(
        ws / "state.yaml",
        f"schema_version: 1\nchapters:\n"
        f"- chapter_id: 1\n  translation:\n    status: completed\n    sha256: {sha256_file(f1)}\n"
        f"- chapter_id: 2\n  translation:\n    status: completed\n    sha256: {sha256_file(f2)}\n",
    )
    rev = begin_revision(
        ws, {"group_id": "g1", "scope_digest": "s" * 64}, {1: "New 1", 2: "New 2"}
    )
    try:
        commit_revision(ws, rev, failpoint="after_first_text")
    except RuntimeError:
        pass
    # Delete after_hash backup for ch.2 so roll-forward is impossible
    import json

    jp = ws / "reports" / "qa-revisions" / "journal" / f"{rev}.json"
    doc = json.loads(jp.read_text(encoding="utf-8"))
    after_h2 = doc["targets"][1]["after_hash"]
    (ws / "reports" / "qa-revisions" / "backups" / f"{after_h2}.bin").unlink()

    status = recover_revision(ws)
    assert status == "rolled_back"
    assert f1.read_text(encoding="utf-8") == "Old 1"
    assert f2.read_text(encoding="utf-8") == "Old 2"
    # Fresh QA is still required after rollback
    assert not (ws / "checkpoints" / "qa-approved.yaml").exists()


def test_missing_both_backups_blocks(tmp_path: Path):
    ws = tmp_path / "ws-both-missing"
    trans = ws / "translations"
    trans.mkdir(parents=True)
    (ws / "checkpoints").mkdir(parents=True)
    (ws / "reports").mkdir(parents=True)
    f1 = trans / "chapter-0001.txt"
    atomic_write_text(f1, "Old 1")
    atomic_write_text(
        ws / "state.yaml",
        f"schema_version: 1\nchapters:\n"
        f"- chapter_id: 1\n  translation:\n    status: completed\n    sha256: {sha256_file(f1)}\n",
    )
    _ = begin_revision(ws, {"group_id": "g1"}, {1: "New 1"})
    for b in (ws / "reports" / "qa-revisions" / "backups").glob("*.bin"):
        b.unlink()
    assert recover_revision(ws) == "blocked"
    assert repair_pending(ws) is True
