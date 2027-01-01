"""Verified isolated clone builder for Hy-MT3 benchmark blocks."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import json
import re
import shutil
import tempfile
from typing import Any

import yaml

from dich_truyen_agent.storage import atomic_write_text, sha256_file
from tools.hybrid_benchmark.v2120.live_runner import _prepare_orchestrator_branch_clone
from tools.hybrid_benchmark.v2120.workspace import _CH_NUM_RE, _filter_snapshot_glossary

from .access import (
    _is_link_or_junction,
    check_read,
    check_trusted_root,
    safe_file,
    safe_write_target,
)
from .suite import Block, validate_catalog_uniqueness

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_BENCH_BASE = PROJECT_ROOT / ".tmp-bench" / "hy-mt3-30b"
_PROMOTED_STATUSES = frozenset({"promoted", "completed", "done", "approved"})


def check_hash(path: Path, expected: str | None) -> None:
    """Verify a file's SHA-256 matches an explicit, non-empty expected digest."""
    if not expected or sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError("missing or mismatched source digest")


def verify_source(
    root: Path,
    block: Block,
    opened: Block | None,
    cid: int,
    kind: str,
    filename: str,
    expected: str | None,
) -> Path:
    """Authorize, validate path safety, and verify SHA-256 of one authorized source file."""
    check_read(block, cid, kind, opened)
    if kind not in {"raw", "translation", "snapshot"}:
        raise PermissionError("metadata only")
    directory = {
        "raw": "raw",
        "translation": "translations",
        "snapshot": "checkpoints/glossary-snapshots",
    }[kind]
    if not filename or any(c in filename for c in "/\\:") or filename in {".", ".."}:
        raise PermissionError("catalog filename")
    path = safe_file(root, f"{directory}/{filename}")
    check_hash(path, expected)
    return path


def check_target(
    source: Path,
    root: Path,
    target: Path,
    *,
    allowed_base: Path | None = None,
) -> Path:
    """Validate benchmark clone target under .tmp-bench/hy-mt3-30b without touching books/."""
    base = allowed_base if allowed_base is not None else DEFAULT_BENCH_BASE
    base_resolved = check_trusted_root(base, base)
    root_resolved = check_trusted_root(base_resolved, root)
    target_abs = target.absolute()
    if ".." in target_abs.parts:
        raise ValueError("traversal path rejected")
    if target_abs.exists() or target_abs.is_symlink():
        raise ValueError("benchmark target already exists")
    target_resolved = check_trusted_root(root_resolved, target_abs)
    if target_resolved == root_resolved:
        raise ValueError("benchmark target must reside strictly below run root")
    src_resolved = Path(source).resolve()
    if target_resolved.is_relative_to(src_resolved) or src_resolved.is_relative_to(
        target_resolved
    ):
        raise ValueError("benchmark target overlaps source")
    books_dir = (PROJECT_ROOT / "books").resolve()
    if target_resolved.is_relative_to(books_dir) or books_dir.is_relative_to(
        target_resolved
    ):
        raise ValueError("benchmark target overlaps protected books directory")
    return target_resolved


def _validate_snapshot_terms(snap_data: dict[str, Any], snapshot_ch: int) -> None:
    """Reject any glossary term whose origin chapter exceeds snapshot_ch."""
    terms = snap_data.get("terms")
    if not isinstance(terms, dict):
        raise ValueError("snapshot glossary missing terms mapping")
    for term_key, entry in terms.items():
        if isinstance(entry, dict):
            src = str(entry.get("source") or "")
            m = _CH_NUM_RE.search(src)
            if m and int(m.group(1)) > snapshot_ch:
                raise ValueError(
                    f"future term '{term_key}' from chapter {m.group(1)} > snapshot {snapshot_ch}"
                )


def _check_catalog_filename(filename: str) -> str:
    if (
        not isinstance(filename, str)
        or not filename
        or any(c in filename for c in "/\\:")
        or filename in {".", ".."}
    ):
        raise PermissionError("catalog filename")
    return filename


def clone_block(
    source: Path,
    run_root: Path,
    block: Block,
    opened: Block | None,
    hashes: dict[str, str],
    *,
    allowed_base: Path | None = None,
    snapshot_appendix_path: Path | None = None,
) -> Path:
    """Create an isolated staging clone containing only predecessor, block raw, and snapshot."""
    check_read(block, block.start, "raw", opened)
    # Check source for symlinks/junctions BEFORE resolve() (C4).
    src_abs = Path(source).absolute()
    if _is_link_or_junction(src_abs):
        raise PermissionError("linked source path")
    if src_abs.is_relative_to(PROJECT_ROOT.absolute()):
        cur = PROJECT_ROOT.absolute()
        for part in src_abs.relative_to(PROJECT_ROOT.absolute()).parts:
            cur = cur / part
            if _is_link_or_junction(cur):
                raise PermissionError("linked source path")
    source_root = src_abs.resolve()
    if not source_root.is_dir():
        raise ValueError(f"source book directory missing: {source_root}")

    # Validate run_root containment BEFORE any mkdir/mkdtemp or appendix write (C4).
    base = allowed_base if allowed_base is not None else DEFAULT_BENCH_BASE
    base_resolved = check_trusted_root(base, base)
    run_root_resolved = check_trusted_root(base_resolved, run_root)
    if run_root_resolved.is_relative_to(source_root) or source_root.is_relative_to(
        run_root_resolved
    ):
        raise PermissionError("run_root overlaps source")
    books_dir = (PROJECT_ROOT / "books").resolve()
    if run_root_resolved.is_relative_to(books_dir) or books_dir.is_relative_to(
        run_root_resolved
    ):
        raise PermissionError("run_root overlaps protected books directory")

    # Validate optional snapshot_appendix_path before touching filesystem (C4).
    safe_appendix: Path | None = None
    if snapshot_appendix_path is not None:
        app_abs = Path(snapshot_appendix_path).absolute()
        if not app_abs.is_relative_to(run_root.absolute()):
            raise PermissionError("snapshot appendix escapes run_root")
        rel_app = app_abs.relative_to(run_root.absolute()).as_posix()
        safe_appendix = safe_write_target(run_root_resolved, source_root, rel_app)

    cat_path = safe_file(source_root, "chapters.yaml")
    state_path = safe_file(source_root, "state.yaml")
    cat_raw = yaml.safe_load(cat_path.read_text(encoding="utf-8")) or {}
    state_raw = yaml.safe_load(state_path.read_text(encoding="utf-8")) or {}
    cat_list = list(cat_raw.get("chapters") or [])
    validate_catalog_uniqueness(cat_list)

    cat_entries = {int(e["chapter_id"]): e for e in cat_list}
    state_entries = {int(e["chapter_id"]): e for e in (state_raw.get("chapters") or [])}

    # Verify predecessor is promoted and digest matches state + expected hashes.
    pred_id = block.predecessor
    pred_cat = cat_entries.get(pred_id)
    pred_st = state_entries.get(pred_id)
    if not pred_cat or not pred_st:
        raise ValueError(f"missing predecessor {pred_id} in catalog/state")
    pred_trans = pred_st.get("translation") or {}
    pred_status = str(pred_trans.get("status") or "").strip().lower()
    if pred_status not in _PROMOTED_STATUSES:
        raise ValueError(f"predecessor {pred_id} not promoted (status={pred_status!r})")
    pred_state_sha = pred_trans.get("sha256")
    pred_expected = hashes.get(f"translation:{pred_id}")
    if not pred_state_sha or (
        pred_expected is not None and pred_expected != pred_state_sha
    ):
        raise ValueError(f"predecessor {pred_id} missing or mismatched state digest")
    pred_name = _check_catalog_filename(str(pred_cat.get("translation_filename") or ""))
    pred_src = verify_source(
        source_root, block, opened, pred_id, "translation", pred_name, pred_state_sha
    )

    # Verify every raw file in the block before creating staging directory.
    raw_items: list[tuple[int, dict[str, Any], dict[str, Any], str, Path, str]] = []
    for cid in block.ids:
        c_entry = cat_entries.get(cid)
        s_entry = state_entries.get(cid)
        if not c_entry or not s_entry:
            raise ValueError(f"missing chapter {cid} in catalog/state")
        raw_state_sha = (s_entry.get("raw") or {}).get("sha256")
        raw_expected = hashes.get(f"raw:{cid}")
        if not raw_state_sha or (
            raw_expected is not None and raw_expected != raw_state_sha
        ):
            raise ValueError(f"chapter {cid} raw missing or mismatched state digest")
        raw_name = _check_catalog_filename(str(c_entry.get("raw_filename") or ""))
        raw_src = verify_source(
            source_root, block, opened, cid, "raw", raw_name, raw_state_sha
        )
        raw_items.append((cid, c_entry, s_entry, raw_name, raw_src, raw_state_sha))

    # Verify glossary snapshot exists and contains no future-chapter terms (never fallback to empty!).
    snap_filename = f"chapter-{block.snapshot:04d}.yaml"
    check_read(block, block.snapshot, "snapshot", opened)
    snap_path = safe_file(
        source_root, f"checkpoints/glossary-snapshots/{snap_filename}"
    )
    if not snap_path.is_file():
        raise ValueError(f"missing glossary snapshot: {snap_filename}")
    snap_digest = sha256_file(snap_path)
    snap_expected = hashes.get(f"snapshot:{block.snapshot}")
    if snap_expected is not None:
        check_hash(snap_path, snap_expected)
    snap_data = yaml.safe_load(snap_path.read_text(encoding="utf-8")) or {}
    _validate_snapshot_terms(snap_data, block.snapshot)
    filtered_glossary = _filter_snapshot_glossary(snap_data, block.snapshot)
    if not filtered_glossary.get("terms") and snap_data.get("terms"):
        raise ValueError("snapshot glossary filtered to empty unexpectedly")

    # Record newly verified snapshot digest in immutable appendix when no digest was supplied.
    if snap_expected is None and safe_appendix is not None:
        appendix: dict[str, Any] = {}
        if safe_appendix.is_file():
            appendix = json.loads(safe_appendix.read_text(encoding="utf-8"))
        key = f"{block.book}:{block.snapshot}"
        if key in appendix and appendix[key] != snap_digest:
            raise ValueError("snapshot appendix digest drift")
        appendix[key] = snap_digest
        atomic_write_text(
            safe_appendix,
            json.dumps(appendix, indent=2, sort_keys=True),
        )

    # Create staging target strictly under validated run_root_resolved.
    safe_key = re.sub(r"[^a-z0-9_-]+", "-", block.key.lower()).strip("-")
    run_root_resolved.mkdir(parents=True, exist_ok=True)
    parent = Path(tempfile.mkdtemp(dir=run_root_resolved, prefix=f"{safe_key}-"))
    target = check_target(
        source_root, run_root_resolved, parent / safe_key, allowed_base=base_resolved
    )
    (target / "raw").mkdir(parents=True, exist_ok=True)
    (target / "translations").mkdir(parents=True, exist_ok=True)
    (target / "reports").mkdir(parents=True, exist_ok=True)

    for meta_name in ("book.yaml", "style.yaml"):
        mp = source_root / meta_name
        if mp.is_file():
            shutil.copy2(safe_file(source_root, meta_name), target / meta_name)

    shutil.copy2(pred_src, target / "translations" / pred_name)
    copied_hashes: dict[str, str] = {f"translations/{pred_name}": pred_state_sha}

    slice_cat: list[dict[str, Any]] = [pred_cat]
    slice_state: list[dict[str, Any]] = [pred_st]
    for cid, c_entry, s_entry, raw_name, raw_src, raw_sha in raw_items:
        shutil.copy2(raw_src, target / "raw" / raw_name)
        copied_hashes[f"raw/{raw_name}"] = raw_sha
        slice_cat.append(c_entry)
        slice_state.append({**s_entry, "translation": {"status": "pending"}})

    (target / "glossary.yaml").write_text(
        yaml.safe_dump(filtered_glossary, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    (target / "chapters.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": 1, "chapters": slice_cat},
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (target / "state.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": 1, "chapters": slice_state},
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    copied_hashes[f"checkpoints/glossary-snapshots/{snap_filename}"] = snap_digest
    atomic_write_text(
        target / "reports" / "benchmark-scope.json",
        json.dumps(
            {
                "block_key": block.key,
                "phase": block.phase,
                "book": block.book,
                "start": block.start,
                "end": block.end,
                "predecessor": block.predecessor,
                "snapshot": block.snapshot,
                "copied_hashes": copied_hashes,
            },
            indent=2,
            sort_keys=True,
        ),
    )
    return target


def prepare_branch_clone(
    staging_clone: Path,
    branch_ws: Path,
    *,
    source_root: Path,
    run_root: Path,
    allowed_base: Path | None = None,
) -> Path:
    """Create a fresh crawl-approved branch workspace reusing v2120 live_runner helper."""
    check_target(source_root, run_root, branch_ws, allowed_base=allowed_base)
    return _prepare_orchestrator_branch_clone(staging_clone, branch_ws)
