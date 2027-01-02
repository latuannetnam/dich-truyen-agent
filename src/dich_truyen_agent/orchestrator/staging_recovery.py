"""Event-verified recovery for staging files written with shorter zero-padding."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
import json
import ntpath
import os
from pathlib import Path
import re
import stat
from typing import Any, Literal

from dich_truyen_agent.orchestrator.runners.base import HarnessRunResult
from dich_truyen_agent.paths import WorkspacePaths
from dich_truyen_agent.workspace import get_staging_paths

_SUFFIXES = ("staged.txt", "proposals.yaml")
type FileID = tuple[int, int]


def _safe_name(name: str) -> bool:
    return (
        bool(name)
        and not any(char in name for char in ':\\/<>"|?*')
        and not name.endswith((".", " "))
        and not any(ord(char) < 32 for char in name)
        and not ntpath.isreserved(name)
    )


def _absolute(path: Path) -> Path:
    path = path.absolute()
    if not all(_safe_name(part) for part in path.parts[1:]):
        raise PermissionError("unsafe path")
    return path


def _physical(root: Path, path: Path) -> Path:
    """Validate an existing physical path, including every ancestor."""
    root = _absolute(root)
    path = _absolute(path)
    if not path.is_relative_to(root):
        raise PermissionError("outside root")
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise PermissionError("link")
        if part == path and stat.S_ISREG(info.st_mode):
            if info.st_nlink != 1:
                raise PermissionError("hardlink")
        elif not stat.S_ISDIR(info.st_mode):
            raise PermissionError("non-directory")
    return path


def match(name: str, cid: int, attempt: int, suffix: str) -> bool:
    """Match only a shorter ASCII decimal representation of this chapter."""
    if suffix not in _SUFFIXES or cid < 1 or attempt < 1:
        return False
    chapter = f"{cid:04d}"
    matched = re.fullmatch(
        r"chuong-([0-9]+)-attempt-([0-9]{2})-" + re.escape(suffix), name
    )
    return bool(
        matched
        and len(matched[1]) < len(chapter)
        and int(matched[1]) == cid
        and matched[2] == f"{attempt:02d}"
    )


def _identity(info: os.stat_result) -> FileID:
    if not info.st_ino:
        raise PermissionError("missing stable file identity")
    return info.st_dev, info.st_ino


def _signature(info: os.stat_result) -> tuple[FileID, int, int]:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise PermissionError("expected a direct regular file")
    # Windows lstat() and fstat() can disagree on NTFS CreationTime for newly
    # created files until the directory entry catches up; compare identity, size,
    # and mtime_ns, backed by SHA-256 verification.
    return _identity(info), info.st_size, info.st_mtime_ns


def _read(root: Path, path: Path) -> tuple[bytes, FileID]:
    checked = _physical(root, path)
    before = _signature(checked.lstat())
    with checked.open("rb") as stream:
        if _signature(os.fstat(stream.fileno())) != before:
            raise PermissionError("file changed before read")
        data = stream.read()
        if _signature(os.fstat(stream.fileno())) != before:
            raise PermissionError("file changed during read")
    if _signature(_physical(root, checked).lstat()) != before:
        raise PermissionError("file changed during read")
    return data, before[0]


@dataclass(frozen=True)
class StageFile:
    source: Path
    destination: Path
    identity: FileID
    sha256: str

    def read_verified(self, root: Path) -> bytes:
        data, identity = _read(root, self.source)
        if identity != self.identity or sha256(data).hexdigest() != self.sha256:
            raise PermissionError("staged source changed since observed write")
        return data


@dataclass(frozen=True)
class StageEvidence:
    root: Path
    parent: Path
    run_id: str
    chapter_id: int
    attempt: int
    files: tuple[StageFile, ...]


class StageAttempt:
    """Use one private callback for a fresh session and exactly one turn."""

    def __init__(
        self,
        root: Path,
        destinations: tuple[Path, Path],
        worker_cwd: Path,
        run_id: str,
        chapter_id: int,
        attempt: int,
    ) -> None:
        self.root = root
        self.parent = _physical(root, destinations[0].parent)
        self._parent_identity = _identity(self.parent.lstat())
        self._destinations = dict(zip(_SUFFIXES, destinations, strict=True))
        self._worker_cwd = worker_cwd
        self._run_id = run_id
        self._chapter_id = chapter_id
        self._attempt = attempt
        before = self._scan()
        self._before_names = {name.casefold() for name in before}
        self._before_identities = set(before.values())
        self._conversation_id: str | None = None
        self._success = False
        self._invalid = any(
            path.name.casefold() in self._before_names for path in destinations
        )
        self._finished = False
        self._writes: dict[str, StageFile] = {}
        self._seen_write_steps: dict[int, tuple[str, str, FileID, str]] = {}

    @classmethod
    def capture(
        cls,
        paths: WorkspacePaths,
        chapter_id: int,
        *,
        run_id: str,
        attempt: int,
        worker_cwd: Path,
    ) -> StageAttempt | None:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
            return None
        if chapter_id < 1 or not 1 <= attempt <= 99:
            return None
        try:
            destinations = get_staging_paths(
                paths, chapter_id, run_id=run_id, attempt=attempt
            )
            return cls(
                paths.root.absolute(),
                tuple(path.absolute() for path in destinations),
                _physical(worker_cwd, worker_cwd),
                run_id,
                chapter_id,
                attempt,
            )
        except (OSError, ValueError):
            return None

    def _scan(self) -> dict[str, FileID]:
        parent = _physical(self.root, self.parent)
        if _identity(parent.lstat()) != self._parent_identity:
            raise PermissionError("staging directory changed")
        return {entry.name: _identity(entry.lstat()) for entry in parent.iterdir()}

    def _suffix(self, name: str) -> str | None:
        for suffix, destination in self._destinations.items():
            if destination.name == name or match(
                name, self._chapter_id, self._attempt, suffix
            ):
                return suffix
        return None

    def _path(self, raw: str) -> Path:
        path = Path(raw)
        if path.anchor and not path.is_absolute():
            raise PermissionError("partially rooted path")
        # Check raw components before pathlib drops dot or repeated separators.
        tail = raw[len(path.drive) :]
        if path.is_absolute():
            tail = tail[1:]
        if any(part in {"", ".", ".."} for part in re.split(r"[/\\]", tail)):
            raise PermissionError("noncanonical path spelling")
        if "\\" in raw and os.sep != "\\":
            raise PermissionError("foreign path separator")
        path = self._worker_cwd / path
        if os.path.normcase(str(path.parent)) != os.path.normcase(str(self.parent)):
            raise PermissionError("outside this staging directory")
        checked_parent = _physical(self.root, path.parent)
        if _identity(checked_parent.lstat()) != self._parent_identity:
            raise PermissionError("staging directory changed")
        return checked_parent / path.name

    def on_event(self, event: dict[str, Any]) -> None:
        if self._invalid or self._finished:
            return
        kind = event.get("event")
        if self._success:
            self._invalid = True
        elif kind == "init":
            conversation_id = event.get("conversation_id")
            if self._conversation_id or not isinstance(conversation_id, str):
                self._invalid = True
            else:
                self._conversation_id = conversation_id or None
                self._invalid = self._conversation_id is None
        elif kind == "result":
            result = event.get("result")
            self._success = bool(
                self._conversation_id
                and isinstance(result, dict)
                and result.get("conversation_id") == self._conversation_id
                and result.get("status") == "SUCCESS"
                and not result.get("error")
            )
            self._invalid = not self._success
        elif kind == "step_update":
            self._observe_write(event)

    def _observe_write(self, event: dict[str, Any]) -> None:
        step = event.get("step_update")
        if not isinstance(step, dict):
            return
        tool = step.get("tool_info")
        tool = tool if isinstance(tool, dict) else {}
        tool_names = {
            name
            for name in (step.get("tool_name"), tool.get("tool_name"))
            if isinstance(name, str)
        }
        if "write_file" not in tool_names:
            return
        state = step.get("state")
        if state != "DONE":
            if state == "ERROR" or step.get("error") or tool.get("error"):
                self._invalid = True
            return
        params = tool.get("parameters")
        raw_path = params.get("Path") if isinstance(params, dict) else None
        if (
            tool_names != {"write_file"}
            or not self._conversation_id
            or event.get("conversation_id", self._conversation_id)
            != self._conversation_id
            or step.get("conversation_id", self._conversation_id)
            != self._conversation_id
            or step.get("error")
            or tool.get("error")
            or not isinstance(raw_path, str)
        ):
            self._invalid = True
            return
        try:
            path = self._path(raw_path)
            if ":" in path.name:
                raise PermissionError("alternate data stream rejected")
            suffix = self._suffix(path.name)
            if suffix is None:
                raise PermissionError("unrecognized output")
            step_index = step.get("step_index")
            is_indexed = type(step_index) is int and step_index >= 0
            if is_indexed and step_index in self._seen_write_steps:
                prev_raw, prev_suffix, prev_id, prev_sha = self._seen_write_steps[
                    step_index
                ]
                if prev_raw != raw_path or prev_suffix != suffix:
                    raise PermissionError("conflicting duplicate write step")
                data, identity = _read(self.root, path)
                if identity != prev_id or sha256(data).hexdigest() != prev_sha:
                    raise PermissionError("file changed on duplicate write step")
                return
            if suffix in self._writes:
                raise PermissionError("ambiguous output")
            names = self._scan()
            if (
                path.name not in names
                or path.name.casefold() in self._before_names
                or names[path.name] in self._before_identities
            ):
                raise PermissionError("file was not newly created in this attempt")
            data, identity = _read(self.root, path)
            if identity != names[path.name]:
                raise PermissionError("file changed after scan")
            digest = sha256(data).hexdigest()
            self._writes[suffix] = StageFile(
                path, self._destinations[suffix], identity, digest
            )
            if is_indexed:
                self._seen_write_steps[step_index] = (
                    raw_path,
                    suffix,
                    identity,
                    digest,
                )
        except (OSError, ValueError):
            self._invalid = True

    def finish(
        self,
        result: HarnessRunResult,
        *,
        lock_held: bool,
        quota_exhausted: bool = False,
    ) -> StageEvidence | None:
        """Validate an eligible pair after closing the session, under the workspace lock."""
        if self._finished:
            return None
        self._finished = True
        if (
            not lock_held
            or quota_exhausted
            or self._invalid
            or not self._success
            or result.exit_code != 0
            or result.timed_out
            or result.cancelled
            or result.failure_detail
            or result.data.get("status") != "SUCCESS"
            or result.data.get("error")
            or result.data.get("conversation_id") != self._conversation_id
            or "staged.txt" not in self._writes
        ):
            return None
        files = tuple(
            self._writes[suffix] for suffix in _SUFFIXES if suffix in self._writes
        )
        if all(item.source == item.destination for item in files):
            return None
        try:
            names = self._scan()
            possible_names = {name for name in names if self._suffix(name.casefold())}
            if possible_names != {item.source.name for item in files}:
                return None
            for item in files:
                item.read_verified(self.root)
            if names != self._scan():
                return None
        except (OSError, ValueError):
            return None
        return StageEvidence(
            self.root, self.parent, self._run_id, self._chapter_id, self._attempt, files
        )


class StagingRecoveryError(RuntimeError):
    """Raised when a staging recovery journal or disk state cannot be reconciled."""


def create_verified(dest: Path, blob: bytes, digest: str) -> Path:
    """Create a file exclusively, fsync it, and verify its SHA-256 digest."""
    if sha256(blob).hexdigest() != digest:
        raise ValueError("source changed")
    if dest.parent.exists():
        _physical(dest.parent, dest.parent)
    with dest.open("xb") as out:
        out.write(blob)
        out.flush()
        os.fsync(out.fileno())
    if sha256(dest.read_bytes()).hexdigest() != digest:
        raise ValueError("incomplete staging")
    return dest


def _write_json_create_only(path: Path, payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as fh:
        fh.write(encoded)
        fh.flush()
        os.fsync(fh.fileno())
    return sha256(encoded.encode("utf-8")).hexdigest()


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
            + "\n"
        )
        fh.flush()


class StagingRecoveryHook:
    """Hook for shadow observation and journaled recovery of shorter-padded staging files."""

    def __init__(
        self,
        *,
        workspace_root: Path,
        run_dir: Path,
        lock_checker: Callable[[], bool],
        mode: Literal["shadow", "recover"] = "shadow",
        worker_cwd: Path | None = None,
        record_causes: bool = True,
    ) -> None:
        if mode not in ("shadow", "recover"):
            raise ValueError(f"unsupported staging recovery mode: {mode!r}")
        self.workspace_root = Path(workspace_root).absolute()
        self.run_dir = Path(run_dir).absolute()
        self.journal_dir = self.run_dir / "staging-recovery"
        self.lock_checker = lock_checker
        self.mode = mode
        self.worker_cwd = (
            Path(worker_cwd).absolute()
            if worker_cwd is not None
            else self.workspace_root
        )
        self.record_causes = bool(record_causes)
        self._active: dict[tuple[str, int, int], StageAttempt] = {}

    def _journal_paths(self, chapter_id: int, attempt: int) -> tuple[Path, Path]:
        stem = f"ch-{chapter_id:04d}-attempt-{attempt:02d}"
        return (
            self.journal_dir / f"{stem}.intent.json",
            self.journal_dir / f"{stem}.complete.json",
        )

    def record_cause(
        self, chapter_id: int, stage: str, reason: str, **meta: Any
    ) -> None:
        if not self.record_causes:
            return
        _append_jsonl(
            self.journal_dir / "staging-events.jsonl",
            {
                "chapter_id": int(chapter_id),
                "stage": str(stage),
                "reason": str(reason),
                **meta,
            },
        )

    def _load_json_dict(self, path: Path) -> dict[str, Any]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StagingRecoveryError(
                f"unreadable staging journal: {path.name}"
            ) from exc
        if not isinstance(data, dict):
            raise StagingRecoveryError(f"invalid staging journal format: {path.name}")
        return data

    def _validate_intent(
        self,
        intent: dict[str, Any],
        *,
        run_id: str,
        chapter_id: int,
        attempt: int,
    ) -> list[dict[str, Any]]:
        if (
            intent.get("status") != "intent"
            or intent.get("run_id") != run_id
            or intent.get("chapter_id") != chapter_id
            or intent.get("attempt") != attempt
        ):
            raise StagingRecoveryError("staging intent journal identity mismatch")
        files = intent.get("files")
        if not isinstance(files, list) or not files:
            raise StagingRecoveryError("staging intent journal missing files")
        validated: list[dict[str, Any]] = []
        for entry in files:
            if (
                not isinstance(entry, dict)
                or not isinstance(entry.get("source_rel"), str)
                or not isinstance(entry.get("destination_rel"), str)
                or type(entry.get("dev")) is not int
                or type(entry.get("ino")) is not int
                or not isinstance(entry.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
                or type(entry.get("needs_copy")) is not bool
            ):
                raise StagingRecoveryError("malformed staging journal file entry")
            validated.append(entry)
        return validated

    def _resolve_under_root(self, root: Path, rel: str) -> Path:
        candidate = Path(rel)
        if candidate.is_absolute() or ".." in candidate.parts or ":" in rel:
            raise StagingRecoveryError("staging journal path escapes workspace root")
        return root / candidate

    def before_attempt(
        self,
        paths: WorkspacePaths,
        *,
        run_id: str,
        chapter_id: int,
        attempt: int,
        staged_txt: Path,
        staged_yaml: Path,
    ) -> str | None:
        del staged_txt, staged_yaml
        root = paths.root.absolute()
        if self.journal_dir.is_dir():
            prefix = f"ch-{chapter_id:04d}-attempt-"
            for intent_p in sorted(self.journal_dir.glob(f"{prefix}*.intent.json")):
                stem = intent_p.name.removesuffix(".intent.json")
                if stem == f"ch-{chapter_id:04d}-attempt-{attempt:02d}":
                    continue
                if not (self.journal_dir / f"{stem}.complete.json").is_file():
                    raise StagingRecoveryError(
                        f"unresolved staging recovery journal for chapter {chapter_id}"
                    )

        intent_path, complete_path = self._journal_paths(chapter_id, attempt)
        if complete_path.is_file() and not intent_path.is_file():
            raise StagingRecoveryError("complete receipt missing intent journal")
        if not intent_path.is_file():
            return None
        if not self.lock_checker():
            raise StagingRecoveryError("workspace lock not held during recovery")

        intent_raw = intent_path.read_bytes()
        intent_sha = sha256(intent_raw).hexdigest()
        intent = self._load_json_dict(intent_path)
        entries = self._validate_intent(
            intent, run_id=run_id, chapter_id=chapter_id, attempt=attempt
        )

        if complete_path.is_file():
            receipt = self._load_json_dict(complete_path)
            if (
                receipt.get("status") != "complete"
                or receipt.get("run_id") != run_id
                or receipt.get("chapter_id") != chapter_id
                or receipt.get("attempt") != attempt
                or receipt.get("intent_sha256") != intent_sha
                or receipt.get("files") != entries
            ):
                raise StagingRecoveryError("staging recovery complete receipt mismatch")
            for entry in entries:
                dest = self._resolve_under_root(root, entry["destination_rel"])
                try:
                    data, _ = _read(root, dest)
                except (OSError, PermissionError) as exc:
                    raise StagingRecoveryError(
                        f"recovered destination missing or unreadable: {dest.name}"
                    ) from exc
                if sha256(data).hexdigest() != entry["sha256"]:
                    raise StagingRecoveryError(
                        f"recovered destination hash mismatch: {dest.name}"
                    )
            return "recovered"

        # Incomplete intent journal (crash mid-pair): verify every source before completing.
        verified_blobs: list[tuple[dict[str, Any], Path, bytes]] = []
        for entry in entries:
            source = self._resolve_under_root(root, entry["source_rel"])
            dest = self._resolve_under_root(root, entry["destination_rel"])
            stage_file = StageFile(
                source=source,
                destination=dest,
                identity=(entry["dev"], entry["ino"]),
                sha256=entry["sha256"],
            )
            try:
                blob = stage_file.read_verified(root)
            except (OSError, PermissionError) as exc:
                raise StagingRecoveryError(
                    f"source verification failed during crash recovery: {source.name}"
                ) from exc
            verified_blobs.append((entry, dest, blob))

        for entry, dest, blob in verified_blobs:
            if not entry["needs_copy"]:
                try:
                    existing, _ = _read(root, dest)
                except (OSError, PermissionError) as exc:
                    raise StagingRecoveryError(
                        f"canonical file missing during crash recovery: {dest.name}"
                    ) from exc
                if sha256(existing).hexdigest() != entry["sha256"]:
                    raise StagingRecoveryError(
                        f"canonical file hash mismatch during recovery: {dest.name}"
                    )
                continue
            if dest.exists():
                try:
                    existing, _ = _read(root, dest)
                except (OSError, PermissionError) as exc:
                    raise StagingRecoveryError(
                        f"destination unreadable during recovery: {dest.name}"
                    ) from exc
                if sha256(existing).hexdigest() != entry["sha256"]:
                    raise StagingRecoveryError(
                        f"destination hash conflict during recovery: {dest.name}"
                    )
            else:
                try:
                    create_verified(dest, blob, entry["sha256"])
                except (OSError, ValueError) as exc:
                    raise StagingRecoveryError(
                        f"failed to materialize staging file: {dest.name}"
                    ) from exc

        try:
            _write_json_create_only(
                complete_path,
                {
                    "status": "complete",
                    "run_id": run_id,
                    "chapter_id": chapter_id,
                    "attempt": attempt,
                    "intent_sha256": intent_sha,
                    "files": entries,
                },
            )
        except OSError as exc:
            raise StagingRecoveryError("failed to seal recovery receipt") from exc
        return "recovered"

    def prepare_turn(
        self,
        paths: WorkspacePaths,
        *,
        run_id: str,
        chapter_id: int,
        attempt: int,
        worker_cwd: Path | None = None,
    ) -> Callable[[dict[str, Any]], None] | None:
        key = (run_id, chapter_id, attempt)
        self._active.pop(key, None)
        cwd = worker_cwd or self.worker_cwd
        stage = StageAttempt.capture(
            paths, chapter_id, run_id=run_id, attempt=attempt, worker_cwd=cwd
        )
        if stage is None:
            return None
        self._active[key] = stage
        return stage.on_event

    def after_turn(
        self,
        result: HarnessRunResult,
        *,
        run_id: str,
        chapter_id: int,
        attempt: int,
        quota_exhausted: bool = False,
        model: str | None = None,
    ) -> str | None:
        stage = self._active.pop((run_id, chapter_id, attempt), None)
        if stage is None:
            return None
        evidence = stage.finish(
            result, lock_held=self.lock_checker(), quota_exhausted=quota_exhausted
        )
        if evidence is None:
            return None

        root = evidence.root
        entries: list[dict[str, Any]] = []
        for item in evidence.files:
            entries.append(
                {
                    "source_rel": item.source.relative_to(root).as_posix(),
                    "destination_rel": item.destination.relative_to(root).as_posix(),
                    "dev": item.identity[0],
                    "ino": item.identity[1],
                    "sha256": item.sha256,
                    "needs_copy": item.source != item.destination,
                }
            )

        if self.mode == "shadow":
            _append_jsonl(
                self.journal_dir / "shadow.jsonl",
                {
                    "run_id": run_id,
                    "chapter_id": chapter_id,
                    "attempt": attempt,
                    "model": model,
                    "eligible": True,
                    "action": "shadow_only",
                    "files": entries,
                },
            )
            return None

        if not self.lock_checker():
            raise StagingRecoveryError("workspace lock not held before recovery")

        # Re-verify full pair before writing intent journal or touching destinations.
        verified_blobs: list[tuple[StageFile, bytes]] = []
        for item in evidence.files:
            try:
                blob = item.read_verified(root)
            except (OSError, PermissionError) as exc:
                raise StagingRecoveryError(
                    f"staged source changed before recovery: {item.source.name}"
                ) from exc
            verified_blobs.append((item, blob))

        intent_path, complete_path = self._journal_paths(chapter_id, attempt)
        intent_payload = {
            "status": "intent",
            "run_id": run_id,
            "chapter_id": chapter_id,
            "attempt": attempt,
            "files": entries,
        }
        try:
            intent_sha = _write_json_create_only(intent_path, intent_payload)
        except OSError as exc:
            raise StagingRecoveryError("staging intent journal already exists") from exc

        for item, blob in verified_blobs:
            if item.source == item.destination:
                if sha256(item.read_verified(root)).hexdigest() != item.sha256:
                    raise StagingRecoveryError("canonical source hash mismatch")
                continue
            try:
                create_verified(item.destination, blob, item.sha256)
            except (OSError, ValueError) as exc:
                raise StagingRecoveryError(
                    f"failed to create recovered file: {item.destination.name}"
                ) from exc

        try:
            _write_json_create_only(
                complete_path,
                {
                    "status": "complete",
                    "run_id": run_id,
                    "chapter_id": chapter_id,
                    "attempt": attempt,
                    "intent_sha256": intent_sha,
                    "files": entries,
                },
            )
        except OSError as exc:
            raise StagingRecoveryError("failed to seal recovery receipt") from exc

        return "recovered"
