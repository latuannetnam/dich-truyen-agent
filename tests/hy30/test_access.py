"""Tests for single-gate read authorization and safe filesystem access."""

import os
from pathlib import Path
import subprocess

import pytest

from tools.hybrid_benchmark.hy30.access import (
    check_read,
    check_trusted_root,
    read_authorized_bytes,
    safe_file,
    safe_write_target,
)
from tools.hybrid_benchmark.hy30.suite import BLOCKS


def test_closed_and_wrong_kind(tmp_path):
    b = BLOCKS[-1]
    check_read(b, 1000, "metadata", None)
    for i, kind, opened in [
        (1000, "raw", None),
        (1000, "translation", b),
        (1100, "raw", b),
        (1040, "raw", b),
    ]:
        with pytest.raises(PermissionError):
            check_read(b, i, kind, opened)
    with pytest.raises(PermissionError):
        safe_file(tmp_path, "../outside")


def test_rejects_absolute_drive_and_ads(tmp_path):
    for bad in (
        str(tmp_path / "file.txt"),
        "/etc/passwd",
        "\\windows\\system32",
        "raw/ch.txt:stream",
        "C:relative.txt",
        "raw/../outside.txt",
        "",
    ):
        with pytest.raises(PermissionError):
            safe_file(tmp_path, bad)


def test_rejects_hardlink(tmp_path):
    src = tmp_path / "orig.txt"
    src.write_bytes(b"hello")
    link = tmp_path / "hard.txt"
    os.link(src, link)
    with pytest.raises(PermissionError, match="unsafe path"):
        safe_file(tmp_path, "hard.txt")


def test_rejects_junction_or_symlink(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_bytes(b"secret")
    root = tmp_path / "root"
    root.mkdir()
    link = root / "redir"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            check=True,
            capture_output=True,
        )
    with pytest.raises(PermissionError, match="linked path"):
        safe_file(root, "redir/secret.txt")
    with pytest.raises(PermissionError, match="linked path"):
        check_trusted_root(root, link)


def test_safe_write_target_blocks_source_overlap(tmp_path):
    source = tmp_path / "books" / "demo"
    source.mkdir(parents=True)
    write_root = tmp_path / "bench"
    write_root.mkdir()
    assert (
        safe_write_target(write_root, source, "out/ch.txt")
        == write_root / "out" / "ch.txt"
    )
    with pytest.raises(PermissionError, match="overlaps source"):
        safe_write_target(source, source, "raw/ch.txt")


def test_zero_byte_reads_before_open(tmp_path, monkeypatch):
    b = BLOCKS[-1]
    target = tmp_path / "raw" / "ch1000.txt"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"sealed")
    read_count = 0
    orig_read_bytes = Path.read_bytes

    def spy_read_bytes(self):
        nonlocal read_count
        read_count += 1
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", spy_read_bytes)

    check_read(b, 1000, "metadata", None)
    with pytest.raises(PermissionError):
        read_authorized_bytes(tmp_path, b, 1000, "metadata", "raw/ch1000.txt", b)
    with pytest.raises(PermissionError):
        read_authorized_bytes(tmp_path, b, 1000, "raw", "raw/ch1000.txt", None)
    assert read_count == 0

    assert (
        read_authorized_bytes(tmp_path, b, 1000, "raw", "raw/ch1000.txt", b)
        == b"sealed"
    )
    assert read_count == 1


def test_check_trusted_root_checks_ancestors_when_nested_from_repo_root(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    link = repo / "mid"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            check=True,
            capture_output=True,
        )
    sub = link / "sub"
    sub.mkdir()
    with pytest.raises(PermissionError, match="linked path"):
        check_trusted_root(sub, sub, repo_root=repo)
