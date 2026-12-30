"""Isolated slice clone builder that never reads sealed or out-of-slice chapters."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

import yaml

from dich_truyen_agent.storage import sha256_file
from tools.hybrid_benchmark.v2120.manifest import authorize_read

PROJECT_ROOT = Path(__file__).resolve().parents[3]
_CH_NUM_RE = re.compile(r"chapter_(\d+)_")


def _straight(path: Path) -> Path:
    absolute = path.absolute()
    if ".." in absolute.parts or absolute.resolve() != absolute:
        raise ValueError(f"redirected or traversal path rejected: {path}")
    return absolute


def _overlap(left: Path, right: Path) -> bool:
    return left.is_relative_to(right) or right.is_relative_to(left)


def check_target(source: Path, root: Path, target: Path) -> Path:
    """Validate benchmark clone target under .tmp-bench/{v2120,v2130,v2131} without touching books/."""
    allowed_bases = (
        _straight(PROJECT_ROOT / ".tmp-bench" / "v2120"),
        _straight(PROJECT_ROOT / ".tmp-bench" / "v2130"),
        _straight(PROJECT_ROOT / ".tmp-bench" / "v2131"),
    )
    root_abs = _straight(root)
    target_abs = _straight(target)
    if (
        not any(root_abs.is_relative_to(base) for base in allowed_bases)
        or target_abs == root_abs
        or not target_abs.is_relative_to(root_abs)
    ):
        raise ValueError(
            "benchmark target must reside strictly below .tmp-bench/v2120, .tmp-bench/v2130, or .tmp-bench/v2131"
        )
    src_resolved = Path(source).resolve()
    if _overlap(root_abs, src_resolved) or _overlap(target_abs, PROJECT_ROOT / "books"):
        raise ValueError("benchmark target overlaps protected books directory")
    if target_abs.exists() or target_abs.is_symlink():
        raise ValueError("benchmark target already exists")
    return target_abs


def _filter_snapshot_glossary(
    glossary_data: dict[str, Any], snapshot_ch: int
) -> dict[str, Any]:
    terms = glossary_data.get("terms") or {}
    kept: dict[str, Any] = {}
    for k, entry in terms.items():
        if isinstance(entry, dict):
            src = str(entry.get("source") or "")
            m = _CH_NUM_RE.search(src)
            if m and int(m.group(1)) > snapshot_ch:
                continue
        kept[k] = entry
    return {"schema_version": glossary_data.get("schema_version", 1), "terms": kept}


def prepare_slice(
    source: Path,
    root: Path,
    spec: dict[str, Any],
    locks: dict[str, Any],
    *,
    read_hook: Any = None,
) -> Path:
    """Build an isolated slice clone verifying ONLY authorized chapters + predecessor.

    Never invokes full-prefix verification or hashes sealed continuous chapters.
    """
    book = str(spec["book"])
    group = str(spec["group"])
    start = int(spec["start"])
    end = int(spec["end"])
    predecessor = int(spec["predecessor"])
    snapshot_ch = int(spec["snapshot"])

    if predecessor != start - 1 or predecessor < 1:
        raise ValueError(f"invalid predecessor {predecessor} for start {start}")
    if snapshot_ch >= start or snapshot_ch < 1:
        raise ValueError(f"snapshot {snapshot_ch} must precede start {start}")
    if end < start:
        raise ValueError(f"invalid chapter range {start}..{end}")

    # Authorize every byte read BEFORE touching filesystem.
    for cid in range(start, end + 1):
        if not authorize_read(book, cid, "raw", group, locks):
            raise PermissionError(
                f"read denied for {book} ch.{cid} (raw) in phase {group}"
            )
    if not authorize_read(book, predecessor, "translation", group, locks):
        raise PermissionError(
            f"read denied for {book} ch.{predecessor} (translation) in phase {group}"
        )
    if not authorize_read(book, snapshot_ch, "snapshot", group, locks):
        raise PermissionError(
            f"read denied for {book} snapshot ch.{snapshot_ch} in phase {group}"
        )

    book_src = _straight(Path(source))
    if not book_src.is_dir():
        raise ValueError(f"source book directory missing: {book_src}")

    key = str(spec["key"])
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", key):
        raise ValueError(f"invalid slice key: {key!r}")

    Path(root).mkdir(parents=True, exist_ok=True)
    parent = Path(tempfile.mkdtemp(dir=root, prefix=f"{key}-"))
    target = check_target(book_src, root, parent / key)
    (target / "raw").mkdir(parents=True, exist_ok=True)
    (target / "translations").mkdir(parents=True, exist_ok=True)
    (target / "reports").mkdir(parents=True, exist_ok=True)

    # Copy style and book metadata read-only
    for meta_name in ("book.yaml", "style.yaml"):
        mp = book_src / meta_name
        if mp.is_file():
            shutil.copy2(_straight(mp), target / meta_name)

    # Read catalog YAML strictly to locate filenames (no hashing of forbidden chapters!)
    cat_raw = yaml.safe_load(
        _straight(book_src / "chapters.yaml").read_text(encoding="utf-8")
    )
    cat_entries = {int(e["chapter_id"]): e for e in (cat_raw.get("chapters") or [])}

    state_raw = yaml.safe_load(
        _straight(book_src / "state.yaml").read_text(encoding="utf-8")
    )
    state_entries = {int(e["chapter_id"]): e for e in (state_raw.get("chapters") or [])}

    copied_hashes: dict[str, str] = {}

    # Copy ONLY predecessor translation
    pred_cat = cat_entries.get(predecessor)
    pred_st = state_entries.get(predecessor)
    if not pred_cat or not pred_st:
        raise ValueError(f"missing predecessor {predecessor} in source catalog/state")
    if callable(read_hook):
        read_hook(book, predecessor, "translation")
    pred_name = str(pred_cat["translation_filename"])
    pred_file = _straight(book_src / "translations" / pred_name)
    if not pred_file.is_file():
        raise ValueError(f"missing predecessor translation file: {pred_name}")
    pred_hash = sha256_file(pred_file)
    expected_pred_hash = (pred_st.get("translation") or {}).get("sha256")
    if expected_pred_hash and pred_hash != expected_pred_hash:
        raise ValueError(f"predecessor hash mismatch for chapter {predecessor}")
    shutil.copy2(pred_file, target / "translations" / pred_name)
    copied_hashes[f"translations/{pred_name}"] = pred_hash

    # Copy ONLY authorized slice raw files
    slice_cat: list[dict[str, Any]] = [pred_cat]
    slice_state: list[dict[str, Any]] = [pred_st]
    for cid in range(start, end + 1):
        c_entry = cat_entries.get(cid)
        s_entry = state_entries.get(cid)
        if not c_entry or not s_entry:
            raise ValueError(f"missing chapter {cid} in source catalog/state")
        if callable(read_hook):
            read_hook(book, cid, "raw")
        raw_name = str(c_entry["raw_filename"])
        raw_file = _straight(book_src / "raw" / raw_name)
        if not raw_file.is_file():
            raise ValueError(f"missing raw file: {raw_name}")
        r_hash = sha256_file(raw_file)
        expected_raw = (s_entry.get("raw") or {}).get("sha256")
        if expected_raw and r_hash != expected_raw:
            raise ValueError(f"raw hash mismatch for chapter {cid}")
        shutil.copy2(raw_file, target / "raw" / raw_name)
        copied_hashes[f"raw/{raw_name}"] = r_hash
        slice_cat.append(c_entry)
        slice_state.append(
            {
                **s_entry,
                "translation": {"status": "pending"},
            }
        )

    # Filter glossary snapshot strictly to snapshot_ch (no future terms!)
    snap_path = (
        book_src
        / "checkpoints"
        / "glossary-snapshots"
        / f"chapter-{snapshot_ch:04d}.yaml"
    )
    if snap_path.is_file():
        snap_data = (
            yaml.safe_load(_straight(snap_path).read_text(encoding="utf-8")) or {}
        )
        filtered = _filter_snapshot_glossary(snap_data, snapshot_ch)
        (target / "glossary.yaml").write_text(
            yaml.safe_dump(filtered, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
    else:
        (target / "glossary.yaml").write_text(
            yaml.safe_dump({"schema_version": 1, "terms": {}}, sort_keys=False),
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
    # Scope-local benchmark provenance (never fabricates a production checkpoint).
    (target / "reports" / "benchmark-scope.json").write_text(
        json.dumps(
            {
                "slice_key": key,
                "book": book,
                "group": group,
                "start": start,
                "end": end,
                "predecessor": predecessor,
                "snapshot": snapshot_ch,
                "copied_hashes": copied_hashes,
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return target
