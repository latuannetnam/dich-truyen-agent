"""Versioned multi-chapter QA repair transaction journal and crash recovery."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

import yaml

from dich_truyen_agent.storage import (
    atomic_write_text,
    sha256_bytes,
    sha256_file,
)

REVISIONS_DIR_REL = Path("reports") / "qa-revisions"
ACTIVE_POINTER_NAME = "active.json"
JOURNAL_DIR_NAME = "journal"
BACKUPS_DIR_NAME = "backups"
_TERMINAL_OK = frozenset({"committed", "rolled_back"})


def _revisions_dir(root: Path) -> Path:
    return Path(root) / REVISIONS_DIR_REL


def _journal_path(root: Path, revision: str) -> Path:
    return _revisions_dir(root) / JOURNAL_DIR_NAME / f"{revision}.json"


def _active_path(root: Path) -> Path:
    return _revisions_dir(root) / ACTIVE_POINTER_NAME


def _backup_path(root: Path, digest: str) -> Path:
    return _revisions_dir(root) / BACKUPS_DIR_NAME / f"{digest}.bin"


def _safe_target(root: Path, rel_path: str) -> Path:
    root_abs = Path(root).absolute()
    if ".." in Path(rel_path).parts or Path(rel_path).is_absolute():
        raise ValueError(f"unsafe relative target path: {rel_path!r}")
    target = root_abs / rel_path
    if target.is_symlink():
        raise ValueError(f"symlink target rejected: {rel_path!r}")
    # Also detect Windows junctions or redirected parent directories.
    resolved_root = root_abs.resolve()
    resolved_target = target.resolve()
    if not resolved_target.is_relative_to(resolved_root):
        raise ValueError(f"redirected target outside workspace: {rel_path!r}")
    if target.parent.exists() and target.parent.resolve() != target.parent.absolute():
        raise ValueError(f"redirected parent directory rejected: {rel_path!r}")
    return target


def _write_backup(root: Path, data: bytes) -> str:
    digest = sha256_bytes(data)
    bpath = _backup_path(root, digest)
    bpath.parent.mkdir(parents=True, exist_ok=True)
    if not bpath.exists():
        bpath.write_bytes(data)
    elif sha256_file(bpath) != digest:
        raise ValueError(f"corrupted content-addressed backup {digest}")
    return digest


def _read_backup(root: Path, digest: str) -> bytes | None:
    bpath = _backup_path(root, digest)
    if not bpath.is_file() or bpath.is_symlink():
        return None
    data = bpath.read_bytes()
    if sha256_bytes(data) != digest:
        return None
    return data


def _save_journal(
    root: Path, doc: dict[str, Any], *, update_pointer: bool = True
) -> None:
    rev = str(doc["revision"])
    atomic_write_text(
        _journal_path(root, rev),
        json.dumps(doc, indent=2, sort_keys=True),
    )
    if update_pointer:
        atomic_write_text(
            _active_path(root),
            json.dumps(
                {
                    "revision": rev,
                    "group_id": doc.get("group_id"),
                    "scope_digest": doc.get("scope_digest"),
                    "epoch": doc.get("epoch", 0),
                    "status": doc["status"],
                    "updated_at": datetime.now(UTC).isoformat(),
                },
                indent=2,
                sort_keys=True,
            ),
        )


def _load_journal(root: Path, revision: str) -> dict[str, Any]:
    jp = _journal_path(root, revision)
    if not jp.is_file():
        raise ValueError(f"missing revision journal: {revision}")
    return json.loads(jp.read_text(encoding="utf-8"))


def _resolve_chapter_rel_path(root: Path, chapter_id: int) -> str:
    catalog_path = Path(root) / "chapters.yaml"
    if catalog_path.is_file():
        try:
            loaded = yaml.safe_load(catalog_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("chapters"), list):
                for entry in loaded["chapters"]:
                    if isinstance(entry, dict) and int(
                        entry.get("chapter_id", -1)
                    ) == int(chapter_id):
                        fname = str(entry.get("translation_filename") or "").strip()
                        if fname:
                            return f"translations/{fname}"
        except Exception:
            pass
    for candidate in (
        f"translations/chapter-{int(chapter_id):04d}.txt",
        f"translations/chuong-{int(chapter_id):04d}.txt",
    ):
        if (Path(root) / candidate).is_file():
            return candidate
    return f"translations/chapter-{int(chapter_id):04d}.txt"


def _updated_state_bytes(state_bytes: bytes, new_hashes: dict[int, str]) -> bytes:
    text = state_bytes.decode("utf-8")
    loaded = yaml.safe_load(text)
    if not isinstance(loaded, dict) or not isinstance(loaded.get("chapters"), list):
        return state_bytes
    for row in loaded["chapters"]:
        if not isinstance(row, dict):
            continue
        cid = row.get("chapter_id")
        if cid in new_hashes:
            trans = row.get("translation")
            if isinstance(trans, dict):
                trans["sha256"] = new_hashes[int(cid)]
    return yaml.safe_dump(loaded, allow_unicode=True, sort_keys=False).encode("utf-8")


def _invalidate_qa_approval(root: Path) -> None:
    approval = Path(root) / "checkpoints" / "qa-approved.yaml"
    if approval.exists() or approval.is_symlink():
        approval.unlink()


def repair_pending(root: Path) -> bool:
    """Return True if any QA repair transaction is pending or blocked."""
    rev_dir = _revisions_dir(root)
    if not rev_dir.is_dir():
        return False
    active = _active_path(root)
    if active.is_file():
        try:
            ptr = json.loads(active.read_text(encoding="utf-8"))
            if ptr.get("status") in ("pending", "blocked"):
                return True
        except Exception:
            return True
    jdir = rev_dir / JOURNAL_DIR_NAME
    if jdir.is_dir():
        for jp in sorted(jdir.glob("*.json")):
            try:
                doc = json.loads(jp.read_text(encoding="utf-8"))
                if doc.get("status") in ("pending", "blocked"):
                    return True
            except Exception:
                return True
    return False


def begin_revision(
    root: Path,
    group: dict[str, Any],
    replacements: dict[int, str],
) -> str:
    """Create a pending versioned multi-chapter revision journal and backups."""
    root = Path(root)
    if repair_pending(root):
        raise ValueError(
            "cannot begin revision while another repair is pending or blocked"
        )
    if not replacements:
        raise ValueError("replacements must not be empty")

    revision = f"rev-{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:8]}"
    targets: list[dict[str, Any]] = []
    new_hashes: dict[int, str] = {}

    state_file = _safe_target(root, "state.yaml")
    if not state_file.is_file():
        raise ValueError("missing state.yaml for QA revision transaction")
    state_before = state_file.read_bytes()
    state_loaded = yaml.safe_load(state_before.decode("utf-8"))
    state_hashes: dict[int, str] = {}
    if isinstance(state_loaded, dict) and isinstance(
        state_loaded.get("chapters"), list
    ):
        for row in state_loaded["chapters"]:
            if isinstance(row, dict) and row.get("chapter_id") is not None:
                trans = row.get("translation") or {}
                if isinstance(trans, dict) and trans.get("sha256"):
                    state_hashes[int(row["chapter_id"])] = str(trans["sha256"])

    expected_bases = {
        int(k): str(v) for k, v in (group.get("base_hashes") or {}).items()
    }
    for cid in sorted(replacements):
        rel = _resolve_chapter_rel_path(root, int(cid))
        target = _safe_target(root, rel)
        if not target.is_file():
            raise ValueError(f"target translation missing for chapter {cid}: {rel}")
        before_bytes = target.read_bytes()
        before_hash = sha256_bytes(before_bytes)
        if int(cid) in expected_bases and before_hash != expected_bases[int(cid)]:
            raise ValueError(
                f"external_hash_conflict: chapter {cid} disk hash {before_hash} "
                f"does not match expected base_hash {expected_bases[int(cid)]}"
            )
        if int(cid) in state_hashes and before_hash != state_hashes[int(cid)]:
            raise ValueError(
                f"external_hash_conflict: chapter {cid} disk hash {before_hash} "
                f"does not match state.yaml hash {state_hashes[int(cid)]}"
            )
        after_bytes = str(replacements[cid]).encode("utf-8")
        _write_backup(root, before_bytes)
        after_hash = _write_backup(root, after_bytes)
        new_hashes[int(cid)] = after_hash
        targets.append(
            {
                "chapter_id": int(cid),
                "rel_path": rel,
                "before_hash": before_hash,
                "after_hash": after_hash,
            }
        )

    state_after = _updated_state_bytes(state_before, new_hashes)
    state_before_hash = _write_backup(root, state_before)
    state_after_hash = _write_backup(root, state_after)

    doc: dict[str, Any] = {
        "schema_version": 1,
        "revision": revision,
        "group_id": str(group.get("group_id") or revision),
        "scope_digest": str(group.get("scope_digest") or ""),
        "epoch": int(group.get("epoch", 0)),
        "status": "pending",
        "targets": targets,
        "state_before_hash": state_before_hash,
        "state_after_hash": state_after_hash,
        "approval_invalidated": False,
        "created_at": datetime.now(UTC).isoformat(),
    }
    _save_journal(root, doc, update_pointer=True)
    return revision


def commit_revision(
    root: Path,
    revision: str,
    *,
    failpoint: str | None = None,
) -> None:
    """Apply a pending revision across all targets, invalidating QA approval first."""
    root = Path(root)
    doc = _load_journal(root, revision)
    if doc["status"] == "committed":
        return
    if doc["status"] != "pending":
        raise ValueError(f"cannot commit revision in status {doc['status']!r}")

    # Invalidate prior QA approval BEFORE touching the first target file.
    _invalidate_qa_approval(root)
    doc["approval_invalidated"] = True
    _save_journal(root, doc, update_pointer=True)
    if failpoint == "after_invalidate":
        raise RuntimeError("crash:after_invalidate")

    # Replace each target file atomically using verified backups.
    for idx, tgt in enumerate(doc["targets"]):
        path = _safe_target(root, tgt["rel_path"])
        data = _read_backup(root, tgt["after_hash"])
        if data is None:
            raise ValueError(f"missing after_hash backup for {tgt['rel_path']}")
        atomic_write_text(path, data.decode("utf-8"))
        if idx == 0 and failpoint == "after_first_text":
            raise RuntimeError("crash:after_first_text")

    if failpoint == "before_state":
        raise RuntimeError("crash:before_state")

    # Write state.yaml LAST after all target texts are replaced.
    state_data = _read_backup(root, doc["state_after_hash"])
    if state_data is None:
        raise ValueError("missing state_after_hash backup")
    atomic_write_text(_safe_target(root, "state.yaml"), state_data.decode("utf-8"))
    if failpoint == "after_state":
        raise RuntimeError("crash:after_state")

    # Verify every target hash and state hash before marking committed.
    for tgt in doc["targets"]:
        path = _safe_target(root, tgt["rel_path"])
        if not path.is_file() or sha256_file(path) != tgt["after_hash"]:
            raise ValueError(f"target hash mismatch after write: {tgt['rel_path']}")
    if sha256_file(_safe_target(root, "state.yaml")) != doc["state_after_hash"]:
        raise ValueError("state.yaml hash mismatch after write")

    doc["status"] = "committed"
    doc["committed_at"] = datetime.now(UTC).isoformat()
    if failpoint == "after_commit_before_pointer":
        _save_journal(root, doc, update_pointer=False)
        raise RuntimeError("crash:after_commit_before_pointer")
    _save_journal(root, doc, update_pointer=True)


def _find_unfinalized_journal(root: Path) -> dict[str, Any] | None:
    active = _active_path(root)
    if active.is_file():
        ptr = json.loads(active.read_text(encoding="utf-8"))
        rev = ptr.get("revision")
        if rev and _journal_path(root, rev).is_file():
            doc = _load_journal(root, rev)
            if doc["status"] in ("pending", "blocked"):
                return doc
            if ptr.get("status") != doc["status"]:
                # Crash happened after journal commit before pointer update.
                return doc
    jdir = _revisions_dir(root) / JOURNAL_DIR_NAME
    if jdir.is_dir():
        for jp in sorted(jdir.glob("*.json")):
            doc = json.loads(jp.read_text(encoding="utf-8"))
            if doc["status"] in ("pending", "blocked"):
                return doc
    return None


def recover_revision(root: Path) -> str:
    """Recover a crashed/pending revision strictly by verifying every target hash."""
    root = Path(root)
    rev_dir = _revisions_dir(root)
    if not rev_dir.is_dir():
        return "clean"
    doc = _find_unfinalized_journal(root)
    if doc is None:
        return "clean"

    if doc["status"] in _TERMINAL_OK:
        # Sync stale pointer after crash between journal commit and pointer write.
        _save_journal(root, doc, update_pointer=True)
        return doc["status"]

    # Inspect every target and ensure NO symlink or third-party hash exists.
    all_after = True
    all_in_tx = True
    for tgt in doc["targets"]:
        try:
            path = _safe_target(root, tgt["rel_path"])
        except ValueError:
            doc["status"] = "blocked"
            doc["blocked_reason"] = "unsafe_or_symlink_target"
            _save_journal(root, doc, update_pointer=True)
            return "blocked"
        if not path.is_file():
            all_in_tx = False
            all_after = False
            break
        cur_hash = sha256_file(path)
        if cur_hash != tgt["after_hash"]:
            all_after = False
        if cur_hash not in (tgt["before_hash"], tgt["after_hash"]):
            all_in_tx = False
            break

    try:
        state_file = _safe_target(root, "state.yaml")
    except ValueError:
        doc["status"] = "blocked"
        doc["blocked_reason"] = "unsafe_or_symlink_state"
        _save_journal(root, doc, update_pointer=True)
        return "blocked"
    state_hash = sha256_file(state_file) if state_file.is_file() else ""
    if state_hash not in (doc["state_before_hash"], doc["state_after_hash"]):
        all_in_tx = False

    if not all_in_tx:
        doc["status"] = "blocked"
        doc["blocked_reason"] = "external_hash_conflict"
        _save_journal(root, doc, update_pointer=True)
        return "blocked"

    _invalidate_qa_approval(root)

    if all_after and state_hash == doc["state_after_hash"]:
        doc["status"] = "committed"
        _save_journal(root, doc, update_pointer=True)
        return "committed"

    # Attempt roll-forward if all after_hash backups are intact.
    after_blobs = {
        tgt["rel_path"]: _read_backup(root, tgt["after_hash"]) for tgt in doc["targets"]
    }
    state_after_blob = _read_backup(root, doc["state_after_hash"])
    if (
        all(b is not None for b in after_blobs.values())
        and state_after_blob is not None
    ):
        for tgt in doc["targets"]:
            blob = after_blobs[tgt["rel_path"]]
            assert blob is not None
            atomic_write_text(_safe_target(root, tgt["rel_path"]), blob.decode("utf-8"))
        atomic_write_text(state_file, state_after_blob.decode("utf-8"))
        doc["status"] = "committed"
        _save_journal(root, doc, update_pointer=True)
        return "committed"

    # Otherwise attempt full rollback using before_hash backups (still requires fresh QA).
    before_blobs = {
        tgt["rel_path"]: _read_backup(root, tgt["before_hash"])
        for tgt in doc["targets"]
    }
    state_before_blob = _read_backup(root, doc["state_before_hash"])
    if (
        all(b is not None for b in before_blobs.values())
        and state_before_blob is not None
    ):
        for tgt in doc["targets"]:
            blob = before_blobs[tgt["rel_path"]]
            assert blob is not None
            atomic_write_text(_safe_target(root, tgt["rel_path"]), blob.decode("utf-8"))
        atomic_write_text(state_file, state_before_blob.decode("utf-8"))
        doc["status"] = "rolled_back"
        _save_journal(root, doc, update_pointer=True)
        return "rolled_back"

    doc["status"] = "blocked"
    doc["blocked_reason"] = "missing_backup"
    _save_journal(root, doc, update_pointer=True)
    return "blocked"


def list_revisions(root: Path) -> list[dict[str, Any]]:
    jdir = _revisions_dir(root) / JOURNAL_DIR_NAME
    if not jdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for jp in sorted(jdir.glob("*.json")):
        if re.fullmatch(r"rev-[0-9a-zA-Z_-]+\.json", jp.name):
            out.append(json.loads(jp.read_text(encoding="utf-8")))
    return out
