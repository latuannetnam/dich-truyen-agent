"""Tests for isolated hy30 CLI argument parsing and dispatch guards."""

import pytest

from tools.hybrid_benchmark.hy30.__main__ import parse
from tools.hybrid_benchmark.hy30.driver import dispatch
from tools.hybrid_benchmark.hy30.freeze import write_receipt


def test_offline_has_no_live_switch():
    args = parse(["offline-check", "--run", "demo"])
    assert args.command == "offline-check"
    with pytest.raises(SystemExit):
        parse(["run", "--run", "demo", "--stage", "continuous", "--open-anyway"])


@pytest.mark.parametrize(
    "bad_run", ["../escape", "a/b", "BAD", "-lead", "a" * 65, "a:b"]
)
def test_rejects_traversal_and_bad_run_ids(bad_run):
    with pytest.raises(SystemExit):
        parse(["status", "--run", bad_run])


def test_dispatch_guards_closed_stage_mac_and_duplicate_completed(tmp_path):
    # Closed stage
    code, s = dispatch(
        parse(["run", "--run", "r1", "--stage", "continuous"]), base_dir=tmp_path
    )
    assert code == 3 and "missing_prerequisite" in s["reason"]

    # Mac run without parent manifest
    code, s = dispatch(
        parse(["prepare", "--machine", "mac", "--run", "mac1"]), base_dir=tmp_path
    )
    assert code == 3 and s["reason"] == "missing_mac_parent_manifest"

    # Duplicate already-completed stage refused
    run_root = tmp_path / "r2"
    write_receipt(
        run_root,
        gate="smoke",
        run_id="r2",
        machine="windows",
        freeze_fp="fp",
        status="pass",
        evidence={"ok": True},
    )
    code, s = dispatch(
        parse(["run", "--run", "r2", "--stage", "smoke"]), base_dir=tmp_path
    )
    assert code == 3 and s["reason"] == "stage_already_completed"

    # Missing evidence on report returns 3 (never crashes with traceback/prompt leak)
    code, s = dispatch(parse(["report", "--run", "missing"]), base_dir=tmp_path)
    assert code == 3
