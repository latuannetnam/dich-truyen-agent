from __future__ import annotations

from hashlib import sha256
import io
import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from dich_truyen_agent.orchestrator.runners.agy_stream import AgyStreamSession
from dich_truyen_agent.paths import workspace_paths
from dich_truyen_agent.workspace import get_staging_paths
from tools.hybrid_benchmark.v2133.stage import StageAttempt, match


@pytest.mark.parametrize(
    ("digits", "ok"),
    [
        ("026", True),
        ("26", True),
        ("0026", False),
        ("00026", False),
        ("025", False),
        ("２６", False),
        ("../26", False),
    ],
)
def test_filename(digits, ok):
    assert match(f"chuong-{digits}-attempt-02-staged.txt", 26, 2, "staged.txt") is ok


@pytest.mark.parametrize(
    ("name", "cid", "attempt", "suffix", "expected"),
    [
        ("chuong-1-attempt-01-staged.txt", 1, 1, "staged.txt", True),
        ("chuong-01-attempt-01-staged.txt", 1, 1, "staged.txt", True),
        ("chuong-001-attempt-01-staged.txt", 1, 1, "staged.txt", True),
        ("chuong-0001-attempt-01-staged.txt", 1, 1, "staged.txt", False),
        ("chuong-026-attempt-02-proposals.yaml", 26, 2, "proposals.yaml", True),
        ("chuong-026-attempt-03-staged.txt", 26, 2, "staged.txt", False),
        ("chuong-026-attempt-2-staged.txt", 26, 2, "staged.txt", False),
        ("chuong-026-attempt-02-other.txt", 26, 2, "other.txt", False),
        ("chuong-0-attempt-01-staged.txt", 0, 1, "staged.txt", False),
        ("chuong-1-attempt-00-staged.txt", 1, 0, "staged.txt", False),
        ("chuong-026-attempt-02-staged.txt:ads", 26, 2, "staged.txt", False),
    ],
)
def test_match_boundaries(name, cid, attempt, suffix, expected):
    assert match(name, cid, attempt, suffix) is expected


def _make_workspace(
    tmp_path: Path, run_id: str = "run-1", cid: int = 26, attempt: int = 2
):
    ws_root = tmp_path / "books" / "demo"
    paths = workspace_paths(ws_root.parent, ws_root.name)
    staged_txt, staged_yaml = get_staging_paths(
        paths, cid, run_id=run_id, attempt=attempt
    )
    staged_txt.parent.mkdir(parents=True, exist_ok=True)
    return tmp_path, paths, staged_txt, staged_yaml


def _init_event(cid: str = "conv-1") -> dict:
    return {"event": "init", "conversation_id": cid}


def _write_step(
    raw_path: str,
    *,
    step_index: int = 1,
    state: str = "DONE",
    tool_name: str = "write_file",
    conversation_id: str = "conv-1",
    error: str | None = None,
    tool_error: str | None = None,
) -> dict:
    tool_info: dict = {"parameters": {"Path": raw_path}}
    if tool_error is not None:
        tool_info["error"] = tool_error
    step: dict = {
        "step_index": step_index,
        "state": state,
        "tool_name": tool_name,
        "conversation_id": conversation_id,
        "tool_info": tool_info,
    }
    if error is not None:
        step["error"] = error
    return {"event": "step_update", "step_update": step}


def _result_event(
    status: str = "SUCCESS",
    *,
    conversation_id: str = "conv-1",
    error: str | None = None,
) -> dict:
    res: dict = {"conversation_id": conversation_id, "status": status}
    if error is not None:
        res["error"] = error
    return {"event": "result", "result": res}


def _drive_capture_with_mid_writes(
    tmp_path: Path,
    paths,
    *,
    run_id: str = "run-1",
    cid: int = 26,
    attempt: int = 2,
    worker_cwd: Path | None = None,
    events: list[dict],
    write_actions: dict[int, callable] | None = None,
    lock_held: bool = True,
    quota_exhausted: bool = False,
):
    """Replay events through AgyStreamSession with deterministic per-event disk writes."""
    import threading

    cwd = worker_cwd or tmp_path
    stage = StageAttempt.capture(
        paths, cid, run_id=run_id, attempt=attempt, worker_cwd=cwd
    )
    assert stage is not None

    actions = write_actions or {}
    gates = [threading.Event() for _ in range(len(events))]
    if gates:
        gates[0].set()

    def _on_event(event: dict) -> None:
        stage.on_event(event)
        for gate in gates:
            if not gate.is_set():
                gate.set()
                break

    class _DynamicStdout:
        def __init__(self, evts):
            self._evts = list(evts)
            self._pos = 0

        def __iter__(self):
            return self

        def __next__(self):
            if self._pos >= len(self._evts):
                raise StopIteration
            idx = self._pos
            gates[idx].wait(timeout=5.0)
            self._pos += 1
            if idx in actions:
                actions[idx]()
            return json.dumps(self._evts[idx]) + "\n"

        def close(self):
            pass

    proc = MagicMock()
    proc.stdin = io.StringIO()
    proc.stdout = _DynamicStdout(events)
    proc.stderr = io.BytesIO()
    proc.poll.return_value = 0

    with AgyStreamSession(
        argv=["agy", "--input-format", "stream-json", "--output-format", "stream-json"],
        cwd=cwd,
        log_dir=tmp_path / "harness",
        on_event=_on_event,
        proc_factory=lambda *_a, **_kw: proc,
    ) as sess:
        res = sess.send_turn("translate")

    evidence = stage.finish(res, lock_held=lock_held, quota_exhausted=quota_exhausted)
    return evidence, res


def test_accepts_mismatched_txt_relative_and_absolute_without_writing_dest(tmp_path):
    project_root, paths, staged_txt, _staged_yaml = _make_workspace(tmp_path)
    wrong_txt = staged_txt.parent / "chuong-026-attempt-02-staged.txt"
    rel_wrong = wrong_txt.relative_to(project_root).as_posix()
    blob = "# Chương 26: Test\n\nNội dung.\n".encode("utf-8")

    # Relative path resolved against worker_cwd
    evidence, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        worker_cwd=project_root,
        events=[_init_event(), _write_step(rel_wrong, step_index=1), _result_event()],
        write_actions={1: lambda: wrong_txt.write_bytes(blob)},
    )
    assert evidence is not None
    assert len(evidence.files) == 1
    assert evidence.files[0].source == wrong_txt
    assert evidence.files[0].destination == staged_txt
    assert evidence.files[0].read_verified(paths.root.absolute()) == blob
    # Task 7 only gathers evidence — never creates or promotes destination.
    assert not staged_txt.exists()

    # Absolute path in a fresh attempt
    wrong_txt.unlink()
    evidence_abs, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        worker_cwd=project_root,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1),
            _result_event(),
        ],
        write_actions={1: lambda: wrong_txt.write_bytes(blob)},
    )
    assert evidence_abs is not None
    assert evidence_abs.files[0].source == wrong_txt
    assert not staged_txt.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows drive-letter case check")
def test_accepts_windows_drive_case_difference(tmp_path):
    project_root, paths, staged_txt, _ = _make_workspace(tmp_path)
    wrong_txt = staged_txt.parent / "chuong-026-attempt-02-staged.txt"
    drive, rest = os.path.splitdrive(str(wrong_txt))
    swapped = drive.swapcase() + rest
    blob = b"drive-case"
    evidence, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        worker_cwd=project_root,
        events=[_init_event(), _write_step(swapped, step_index=1), _result_event()],
        write_actions={1: lambda: wrong_txt.write_bytes(blob)},
    )
    assert evidence is not None
    assert evidence.files[0].read_verified(paths.root.absolute()) == blob


def test_accepts_canonical_txt_with_mismatched_yaml_and_duplicate_done(tmp_path):
    project_root, paths, staged_txt, staged_yaml = _make_workspace(tmp_path)
    wrong_yaml = staged_yaml.parent / "chuong-026-attempt-02-proposals.yaml"
    txt_blob = b"canonical text"
    yaml_blob = b"term: translation\n"

    events = [
        _init_event(),
        _write_step(str(staged_txt), step_index=2),
        _write_step(str(staged_txt), step_index=2),  # duplicate DONE notification
        _write_step(str(wrong_yaml), step_index=3),
        _result_event(),
    ]
    evidence, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=events,
        write_actions={
            1: lambda: staged_txt.write_bytes(txt_blob),
            3: lambda: wrong_yaml.write_bytes(yaml_blob),
        },
    )
    assert evidence is not None
    assert [f.source for f in evidence.files] == [staged_txt, wrong_yaml]
    assert [f.destination for f in evidence.files] == [staged_txt, staged_yaml]
    assert evidence.files[1].sha256 == sha256(yaml_blob).hexdigest()
    assert not staged_yaml.exists()


def test_accepts_mismatched_txt_and_yaml_pair(tmp_path):
    project_root, paths, staged_txt, staged_yaml = _make_workspace(tmp_path)
    wrong_txt = staged_txt.parent / "chuong-26-attempt-02-staged.txt"
    wrong_yaml = staged_yaml.parent / "chuong-26-attempt-02-proposals.yaml"

    evidence, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1),
            _write_step(str(wrong_yaml), step_index=2),
            _result_event(),
        ],
        write_actions={
            1: lambda: wrong_txt.write_bytes(b"txt"),
            2: lambda: wrong_yaml.write_bytes(b"yaml: 1\n"),
        },
    )
    assert evidence is not None
    assert len(evidence.files) == 2
    assert not staged_txt.exists()
    assert not staged_yaml.exists()


def test_rejects_already_canonical_pair(tmp_path):
    project_root, paths, staged_txt, staged_yaml = _make_workspace(tmp_path)
    evidence, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(staged_txt), step_index=1),
            _write_step(str(staged_yaml), step_index=2),
            _result_event(),
        ],
        write_actions={
            1: lambda: staged_txt.write_bytes(b"txt"),
            2: lambda: staged_yaml.write_bytes(b"yaml: 1\n"),
        },
    )
    assert evidence is None


def test_rejects_declared_yaml_missing_on_disk(tmp_path):
    project_root, paths, staged_txt, staged_yaml = _make_workspace(tmp_path)
    wrong_txt = staged_txt.parent / "chuong-026-attempt-02-staged.txt"
    wrong_yaml = staged_yaml.parent / "chuong-026-attempt-02-proposals.yaml"

    evidence, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1),
            _write_step(str(wrong_yaml), step_index=2),
            _result_event(),
        ],
        write_actions={1: lambda: wrong_txt.write_bytes(b"txt")},
    )
    assert evidence is None


def test_rejects_preexisting_file_and_destination_conflict(tmp_path):
    project_root, paths, staged_txt, _ = _make_workspace(tmp_path)
    wrong_txt = staged_txt.parent / "chuong-026-attempt-02-staged.txt"
    wrong_txt.write_bytes(b"old")

    # Pre-existing wrong_txt
    evidence, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1),
            _result_event(),
        ],
    )
    assert evidence is None

    # Pre-existing canonical destination conflicts with attempt
    wrong_txt.unlink()
    staged_txt.write_bytes(b"existing dest")
    evidence2, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1),
            _result_event(),
        ],
        write_actions={1: lambda: wrong_txt.write_bytes(b"new wrong")},
    )
    assert evidence2 is None


def test_rejects_multiple_txt_candidates_or_extra_candidate(tmp_path):
    project_root, paths, staged_txt, _ = _make_workspace(tmp_path)
    w1 = staged_txt.parent / "chuong-026-attempt-02-staged.txt"
    w2 = staged_txt.parent / "chuong-26-attempt-02-staged.txt"

    # Two write_file calls for same suffix
    evidence, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(w1), step_index=1),
            _write_step(str(w2), step_index=2),
            _result_event(),
        ],
        write_actions={
            1: lambda: w1.write_bytes(b"a"),
            2: lambda: w2.write_bytes(b"b"),
        },
    )
    assert evidence is None

    # Extra unrecorded matching candidate present at finish
    w1.unlink()
    w2.unlink()
    evidence2, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[_init_event(), _write_step(str(w1), step_index=1), _result_event()],
        write_actions={
            1: lambda: w1.write_bytes(b"a"),
            2: lambda: w2.write_bytes(b"stray"),
        },
    )
    assert evidence2 is None


def test_rejects_other_run_dir_traversal_and_ads(tmp_path):
    project_root, paths, staged_txt, _ = _make_workspace(tmp_path, run_id="run-1")
    other_txt, _ = get_staging_paths(paths, 26, run_id="run-2", attempt=2)
    other_wrong = other_txt.parent / "chuong-026-attempt-02-staged.txt"
    other_wrong.parent.mkdir(parents=True, exist_ok=True)
    other_wrong.write_bytes(b"other run")

    # Different run dir
    ev_other, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        run_id="run-1",
        events=[
            _init_event(),
            _write_step(str(other_wrong), step_index=1),
            _result_event(),
        ],
    )
    assert ev_other is None

    # Traversal spelling with ..
    wrong_txt = staged_txt.parent / "chuong-026-attempt-02-staged.txt"
    traversal = f"{staged_txt.parent}/../staging/chuong-026-attempt-02-staged.txt"
    ev_trav, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[_init_event(), _write_step(traversal, step_index=1), _result_event()],
        write_actions={1: lambda: wrong_txt.write_bytes(b"ok")},
    )
    assert ev_trav is None

    # ADS suffix
    if wrong_txt.exists():
        wrong_txt.unlink()
    ev_ads, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(f"{wrong_txt}:stream", step_index=1),
            _result_event(),
        ],
        write_actions={1: lambda: wrong_txt.write_bytes(b"ok")},
    )
    assert ev_ads is None


def test_rejects_hardlink(tmp_path):
    project_root, paths, staged_txt, _ = _make_workspace(tmp_path)
    original = project_root / "orig.txt"
    original.write_bytes(b"linked content")
    wrong_txt = staged_txt.parent / "chuong-026-attempt-02-staged.txt"

    ev, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1),
            _result_event(),
        ],
        write_actions={1: lambda: os.link(original, wrong_txt)},
    )
    assert ev is None


def test_rejects_modified_source_and_swapped_file_id(tmp_path):
    project_root, paths, staged_txt, _ = _make_workspace(tmp_path)
    wrong_txt = staged_txt.parent / "chuong-026-attempt-02-staged.txt"

    # Content mutated between step_update and finish
    ev_mod, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1),
            _result_event(),
        ],
        write_actions={
            1: lambda: wrong_txt.write_bytes(b"initial"),
            2: lambda: wrong_txt.write_bytes(b"tampered!"),
        },
    )
    assert ev_mod is None

    # Content mutated after finish before StageFile.read_verified
    wrong_txt.unlink()
    ev_ok, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1),
            _result_event(),
        ],
        write_actions={1: lambda: wrong_txt.write_bytes(b"initial")},
    )
    assert ev_ok is not None
    wrong_txt.write_bytes(b"changed after finish")
    with pytest.raises(PermissionError):
        ev_ok.files[0].read_verified(paths.root.absolute())

    # File ID swapped with identical content before StageFile.read_verified
    wrong_txt.unlink()
    ev_swap, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1),
            _result_event(),
        ],
        write_actions={1: lambda: wrong_txt.write_bytes(b"same-bytes")},
    )
    assert ev_swap is not None
    keeper = staged_txt.parent / "keep-old-inode.tmp"
    wrong_txt.rename(keeper)
    wrong_txt.write_bytes(b"same-bytes")
    with pytest.raises(PermissionError):
        ev_swap.files[0].read_verified(paths.root.absolute())
    keeper.unlink()


def test_rejects_timeout_error_quota_lock_and_bad_events(tmp_path):
    project_root, paths, staged_txt, _ = _make_workspace(tmp_path)
    wrong_txt = staged_txt.parent / "chuong-026-attempt-02-staged.txt"

    # lock_held=False
    ev_lock, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1),
            _result_event(),
        ],
        write_actions={1: lambda: wrong_txt.write_bytes(b"x")},
        lock_held=False,
    )
    assert ev_lock is None

    # quota_exhausted=True
    wrong_txt.unlink()
    ev_quota, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1),
            _result_event(),
        ],
        write_actions={1: lambda: wrong_txt.write_bytes(b"x")},
        quota_exhausted=True,
    )
    assert ev_quota is None

    # result ERROR
    wrong_txt.unlink()
    ev_err, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1),
            _result_event("ERROR", error="boom"),
        ],
        write_actions={1: lambda: wrong_txt.write_bytes(b"x")},
    )
    assert ev_err is None

    # No write_file event (prose-only)
    wrong_txt.unlink()
    ev_none, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[_init_event(), _result_event()],
        write_actions={1: lambda: wrong_txt.write_bytes(b"x")},
    )
    assert ev_none is None

    # Wrong conversation_id on step_update
    wrong_txt.unlink()
    ev_conv, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event("conv-1"),
            _write_step(str(wrong_txt), step_index=1, conversation_id="conv-other"),
            _result_event("SUCCESS", conversation_id="conv-1"),
        ],
        write_actions={1: lambda: wrong_txt.write_bytes(b"x")},
    )
    assert ev_conv is None

    # Missing init event
    wrong_txt.unlink()
    ev_noinit, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[_write_step(str(wrong_txt), step_index=1), _result_event()],
        write_actions={1: lambda: wrong_txt.write_bytes(b"x")},
    )
    assert ev_noinit is None

    # Failed write_file step state=ERROR
    wrong_txt.unlink()
    ev_step_err, _ = _drive_capture_with_mid_writes(
        project_root,
        paths,
        events=[
            _init_event(),
            _write_step(str(wrong_txt), step_index=1, state="ERROR"),
            _write_step(str(wrong_txt), step_index=2, state="DONE"),
            _result_event(),
        ],
        write_actions={2: lambda: wrong_txt.write_bytes(b"x")},
    )
    assert ev_step_err is None

    # Timeout result
    wrong_txt.unlink()
    stage = StageAttempt.capture(
        paths, 26, run_id="run-1", attempt=2, worker_cwd=project_root
    )
    assert stage is not None
    stage.on_event(_init_event())
    wrong_txt.write_bytes(b"x")
    stage.on_event(_write_step(str(wrong_txt), step_index=1))
    stage.on_event(_result_event())
    from datetime import UTC, datetime
    from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult

    now = datetime.now(UTC)
    timed_out = HarnessRunResult(
        exit_code=0,
        timed_out=True,
        started_at=now,
        ended_at=now,
        stdout_path=tmp_path / "out",
        stderr_path=tmp_path / "err",
        data={"status": "SUCCESS", "conversation_id": "conv-1"},
    )
    assert stage.finish(timed_out, lock_held=True) is None
