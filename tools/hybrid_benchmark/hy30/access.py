"""Single-gate read authorization and safe filesystem path guards for hy30."""

from __future__ import annotations

from pathlib import Path

from .suite import BLOCKS, Block


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junc = getattr(path, "is_junction", None)
    return bool(is_junc()) if callable(is_junc) else False


def check_read(block: Block, cid: int, kind: str, opened: Block | None) -> None:
    """Authorize a single read request against the frozen manifest and open block."""
    if block not in BLOCKS:
        raise PermissionError("unknown block")
    allowed = {
        "raw": block.ids,
        "translation": (block.start - 1,),
        "snapshot": (block.snapshot,),
        "metadata": (*block.ids, block.start - 1, block.snapshot),
    }
    if cid not in allowed.get(kind, ()) or (kind != "metadata" and opened != block):
        raise PermissionError("read denied")


def check_trusted_root(
    trusted_base: Path,
    candidate: Path,
    *,
    repo_root: Path | None = None,
) -> Path:
    """Verify candidate root resides strictly within a resolved, unlinked trusted_base."""
    base_abs = trusted_base.absolute()
    if repo_root is not None:
        repo_abs = repo_root.absolute()
        if _is_link_or_junction(repo_abs):
            raise PermissionError("linked repo root")
        if base_abs.is_relative_to(repo_abs):
            cur = repo_abs
            for part in base_abs.relative_to(repo_abs).parts:
                cur = cur / part
                if _is_link_or_junction(cur):
                    raise PermissionError("linked path")
    if _is_link_or_junction(base_abs):
        raise PermissionError("linked trusted root")
    base_resolved = base_abs.resolve()
    cand_abs = candidate.absolute()
    if ".." in cand_abs.parts:
        raise PermissionError("traversal in root")
    # Check every ancestor from trusted_base down to candidate BEFORE resolve().
    rel = cand_abs.relative_to(base_abs) if cand_abs.is_relative_to(base_abs) else None
    if rel is not None:
        current = base_abs
        for part in rel.parts:
            current = current / part
            if _is_link_or_junction(current):
                raise PermissionError("linked path")
    else:
        for ancestor in (cand_abs, *cand_abs.parents):
            if _is_link_or_junction(ancestor):
                raise PermissionError("linked path")
    if not cand_abs.resolve().is_relative_to(base_resolved):
        raise PermissionError("root escapes trusted base")
    return cand_abs.resolve()


def safe_file(root: Path, relative: str) -> Path:
    """Validate a relative path under root against traversal, ADS, links, and hardlinks."""
    if not isinstance(relative, str) or not relative:
        raise PermissionError("invalid relative path")
    part = Path(relative)
    if (
        part.is_absolute()
        or part.anchor
        or ".." in part.parts
        or ":" in relative
        or relative.startswith(("/", "\\"))
    ):
        raise PermissionError("invalid relative path")
    current = root
    for item in (
        root,
        *(root.joinpath(*part.parts[:n]) for n in range(1, len(part.parts) + 1)),
    ):
        if _is_link_or_junction(item):
            raise PermissionError("linked path")
        current = item
    if not current.resolve().is_relative_to(root.resolve()) or (
        current.is_file() and current.stat().st_nlink != 1
    ):
        raise PermissionError("unsafe path")
    return current


def safe_write_target(write_root: Path, source_root: Path, relative: str) -> Path:
    """Ensure a write target under write_root cannot escape or point back into source_root."""
    target = safe_file(write_root, relative)
    src_resolved = source_root.resolve()
    tgt_resolved = target.resolve()
    if tgt_resolved.is_relative_to(src_resolved) or src_resolved.is_relative_to(
        tgt_resolved
    ):
        raise PermissionError("write target overlaps source")
    return target


def read_authorized_bytes(
    root: Path,
    block: Block,
    cid: int,
    kind: str,
    relative: str,
    opened: Block | None,
) -> bytes:
    """Single authorized byte-read entry point: check_read -> safe_file -> read_bytes."""
    check_read(block, cid, kind, opened)
    if kind == "metadata":
        raise PermissionError("metadata access cannot read file bytes")
    return safe_file(root, relative).read_bytes()
