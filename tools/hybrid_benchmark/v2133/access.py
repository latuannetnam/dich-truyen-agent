"""Read gates and physical, single-use slice workspaces for v2133."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
import ntpath
import os
from pathlib import Path
import stat
from typing import Any

import yaml

from dich_truyen_agent.models import (
    BookMetadata,
    BookState,
    ChapterCatalog,
    ChapterState,
    StageStatus,
)
from dich_truyen_agent.paths import chapter_filename
from tools.hybrid_benchmark.v2120.manifest import (
    SEALED_CONTINUOUS_RANGE,
    authorize_read,
    excluded_chapters_for_book,
)
from tools.hybrid_benchmark.v2120.workspace import _filter_snapshot_glossary

PROJECT_ROOT = Path(__file__).absolute().parents[3]


def allowed(book, cid, kind, phase, locks, entries, exposed) -> None:
    """Raise before a manifest entry can be used to access chapter content."""
    if (
        type(cid) is not int
        or cid < 1
        or kind not in {"raw", "translation", "snapshot"}
        or (book, cid, kind) not in entries
    ):
        raise PermissionError("outside manifest")
    name, lo, hi = SEALED_CONTINUOUS_RANGE
    if (book == name and lo <= cid <= hi) or cid in excluded_chapters_for_book(book):
        raise PermissionError("reserved")
    if phase in {"eval", "cross"} and (book, cid) in exposed:
        raise PermissionError("exposed")
    if phase not in {"dev", "eval", "cross"} or not authorize_read(
        book, cid, kind, phase, locks
    ):
        raise PermissionError("phase denied")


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


def _regular(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def physical(root: Path, path: Path) -> Path:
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
            if not _regular(info):
                raise PermissionError("hardlink")
        elif not stat.S_ISDIR(info.st_mode):
            raise PermissionError("not a physical directory or regular file")
    return path


def _read(root: Path, path: Path) -> bytes:
    checked = physical(root, path)
    before = checked.lstat()
    if not _regular(before):
        raise PermissionError("not a regular file")
    with checked.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not _regular(opened) or not os.path.samestat(before, opened):
            raise PermissionError("source changed before read")
        data = stream.read()
    after = physical(root, checked).lstat()
    if (
        not os.path.samestat(before, after)
        or before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
    ):
        raise PermissionError("source changed during read")
    return data


def _check_target(source: Path, target: Path, project_root: Path) -> Path:
    if any(part.casefold() == "books" for part in project_root.parts[1:]):
        raise PermissionError("benchmark root must be outside every books tree")
    physical(project_root, project_root)
    if any(
        part.casefold() == "books"
        for part in project_root.resolve(strict=True).parts[1:]
    ):
        raise PermissionError("benchmark root must be outside every books tree")
    root = project_root / ".tmp-bench" / "v2133"
    target = _absolute(target)
    if not target.is_relative_to(root) or len(target.relative_to(root).parts) != 4:
        raise PermissionError("target must be a registered workspace path")
    if any(part.casefold() == "books" for part in target.parts[1:]):
        raise PermissionError("benchmark target must be outside every books tree")
    if root.is_relative_to(source) or source.is_relative_to(root):
        raise PermissionError("benchmark root overlaps source")
    for parent in reversed(target.parents):
        try:
            existing = physical(parent, parent)
        except FileNotFoundError:
            break
        if not existing.is_dir():
            raise PermissionError("target parent is not a directory")
    resolved_root = root.resolve()
    resolved_source = physical(source, source).resolve(strict=True)
    if resolved_root.is_relative_to(resolved_source) or resolved_source.is_relative_to(
        resolved_root
    ):
        raise PermissionError("benchmark root overlaps source")
    if any(part.casefold() == "books" for part in target.resolve().parts[1:]):
        raise PermissionError("benchmark target must be outside every books tree")
    try:
        target.lstat()
    except FileNotFoundError:
        return target
    raise FileExistsError(target)


@contextmanager
def _pinned_parent(root: Path, parent: Path):
    """Keep each checked ancestor pinned for a single mutation."""
    parent = physical(root, parent)
    with ExitStack() as stack:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            open_directory = kernel32.CreateFileW
            open_directory.argtypes = (
                wintypes.LPCWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.HANDLE,
            )
            open_directory.restype = wintypes.HANDLE
            close_handle = kernel32.CloseHandle
            close_handle.argtypes = (wintypes.HANDLE,)
            close_handle.restype = wintypes.BOOL
            list_directory = 1
            share_read = 1
            open_existing = 3
            backup_semantics = 0x02000000
            open_reparse_point = 0x00200000
            chain = (*reversed(parent.parents), parent)
            for part in chain:
                if not part.is_relative_to(root):
                    continue
                handle = open_directory(
                    str(part),
                    list_directory,
                    share_read,
                    None,
                    open_existing,
                    backup_semantics | open_reparse_point,
                    None,
                )
                if handle == ctypes.c_void_p(-1).value:
                    raise ctypes.WinError(
                        ctypes.get_last_error(), "cannot pin benchmark directory"
                    )
                stack.callback(close_handle, handle)
                if not physical(part, part).is_dir():
                    raise PermissionError("target parent is not a directory")
            yield None
        else:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            descriptor = os.open(parent.anchor, flags)
            stack.callback(os.close, descriptor)
            for name in parent.parts[1:]:
                descriptor = os.open(name, flags, dir_fd=descriptor)
                stack.callback(os.close, descriptor)
            if not os.path.samestat(
                os.fstat(descriptor), physical(parent, parent).lstat()
            ):
                raise PermissionError("target parent changed")
            yield descriptor


def _mkdir(root: Path, path: Path, *, exist_ok: bool = False) -> None:
    with _pinned_parent(root, path.parent) as descriptor:
        try:
            if descriptor is None:
                path.mkdir()
            else:
                os.mkdir(path.name, dir_fd=descriptor)
        except FileExistsError:
            if not exist_ok:
                raise
        if not physical(path, path).is_dir():
            raise PermissionError("target parent is not a directory")


def _create_target(project_root: Path, target: Path) -> None:
    for parent in reversed(target.parents):
        if parent != project_root and parent.is_relative_to(project_root):
            _mkdir(project_root, parent, exist_ok=True)
    _mkdir(project_root, target)


def _write(target: Path, relative: Path, data: bytes) -> None:
    destination = target / relative
    with _pinned_parent(target, destination.parent) as descriptor:
        if descriptor is None:
            stream = destination.open("xb")
        else:
            fd = os.open(
                destination.name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=descriptor,
            )
            stream = os.fdopen(fd, "wb")
        with stream:
            stream.write(data)
        if sha256(_read(target, destination)).digest() != sha256(data).digest():
            raise ValueError("clone copy hash mismatch")


def _yaml_bytes(value: Any) -> bytes:
    return yaml.safe_dump(value, allow_unicode=True, sort_keys=False).encode("utf-8")


def prepare_slice(
    source: Path,
    target: Path,
    spec: dict[str, Any],
    locks: dict[str, Any],
    *,
    entries: set[tuple[str, int, str]],
    exposed: set[tuple[str, int]],
    project_root: Path = PROJECT_ROOT,
) -> Path:
    """Create a slice usable by chapter workers, with its scope receipt written last.

    Lookahead is optional contiguous raw context after the slice. The caller
    must cap translation to the receipt's end. No approval or run state is
    synthesized. Use a fresh crawl for a run starting at chapter 1.
    """
    book, phase = spec["book"], spec["group"]
    start, end = spec["start"], spec["end"]
    predecessor, snapshot = spec["predecessor"], spec["snapshot"]
    if any(type(cid) is not int for cid in (start, end, predecessor, snapshot)) or not (
        1 <= snapshot <= predecessor == start - 1 < end
    ):
        raise ValueError("invalid slice, predecessor, or snapshot")
    lookahead = tuple(spec.get("lookahead", ()))
    if any(type(cid) is not int for cid in lookahead) or lookahead != tuple(
        range(end + 1, end + 1 + len(lookahead))
    ):
        raise ValueError("lookahead must immediately follow the slice")

    raw_ids = range(start, end + 1 + len(lookahead))
    allowed(book, predecessor, "translation", phase, locks, entries, exposed)
    allowed(book, snapshot, "snapshot", phase, locks, entries, exposed)
    for cid in raw_ids:
        allowed(book, cid, "raw", phase, locks, entries, exposed)

    source = _absolute(source)
    project_root = _absolute(project_root)
    target = _check_target(source, target, project_root)
    snapshot_rel = Path(
        "checkpoints", "glossary-snapshots", f"chapter-{snapshot:04d}.yaml"
    )
    inputs: dict[Path, bytes] = {}

    def read(relative: Path) -> bytes:
        inputs[relative] = _read(source, source / relative)
        return inputs[relative]

    book_rel = Path("book.yaml")
    style_rel = Path("style.yaml")
    catalog_rel = Path("chapters.yaml")
    state_rel = Path("state.yaml")
    for relative in (book_rel, style_rel, catalog_rel, state_rel, snapshot_rel):
        physical(source, source / relative)

    metadata = BookMetadata.model_validate(yaml.safe_load(read(book_rel)))
    if metadata.book_slug != book:
        raise PermissionError("source book identity mismatch")
    catalog = ChapterCatalog.model_validate(yaml.safe_load(read(catalog_rel)))
    state = BookState.model_validate(yaml.safe_load(read(state_rel)))
    catalog_by_id = {chapter.chapter_id: chapter for chapter in catalog.chapters}
    state_by_id = {chapter.chapter_id: chapter for chapter in state.chapters}
    output_catalog = ChapterCatalog()
    output_state = BookState()
    artifacts = {}

    for cid in (predecessor, *raw_ids):
        chapter = catalog_by_id[cid]
        if any(
            name != chapter_filename(cid, chapter.original_title)
            for name in (chapter.raw_filename, chapter.translation_filename)
        ):
            raise PermissionError("catalog filename does not match chapter identity")
        previous = cid == predecessor
        relative = (
            Path("translations", chapter.translation_filename)
            if previous
            else Path("raw", chapter.raw_filename)
        )
        record = state_by_id[cid].translation if previous else state_by_id[cid].raw
        if (
            record.status != StageStatus.COMPLETED
            or record.canonical_path != relative.as_posix()
            or not record.sha256
        ):
            raise ValueError("missing verified chapter artifact")
        physical(source, source / relative)
        artifacts[relative] = record.sha256
        output_catalog.chapters.append(chapter)
        chapter_state = ChapterState(chapter_id=cid)
        if previous:
            chapter_state.translation = record
        else:
            chapter_state.raw = record
        output_state.chapters.append(chapter_state)

    glossary = _filter_snapshot_glossary(
        yaml.safe_load(read(snapshot_rel)) or {}, snapshot
    )
    outputs = {book_rel: inputs[book_rel], style_rel: read(style_rel)}
    for relative, digest in artifacts.items():
        data = read(relative)
        if sha256(data).hexdigest() != digest:
            raise ValueError("source artifact hash mismatch")
        outputs[relative] = data

    outputs.update(
        {
            catalog_rel: _yaml_bytes(output_catalog.model_dump(mode="json")),
            state_rel: _yaml_bytes(output_state.model_dump(mode="json")),
            Path("glossary.yaml"): _yaml_bytes(glossary),
        }
    )
    _create_target(project_root, target)
    with _pinned_parent(project_root, target):
        for directory in ("raw", "translations", "reports"):
            _mkdir(target, target / directory)
        for relative, data in outputs.items():
            _write(target, relative, data)

        source_hashes = {}
        for relative, data in inputs.items():
            digest = sha256(data).hexdigest()
            if sha256(_read(source, source / relative)).hexdigest() != digest:
                raise ValueError("source input changed during clone")
            source_hashes[relative.as_posix()] = digest
        output_hashes = {}
        for relative, data in outputs.items():
            digest = sha256(data).hexdigest()
            if sha256(_read(target, target / relative)).hexdigest() != digest:
                raise ValueError("clone output changed before receipt")
            output_hashes[relative.as_posix()] = digest
        receipt = {
            "book": book,
            "group": phase,
            "start": start,
            "end": end,
            "predecessor": predecessor,
            "snapshot": snapshot,
            "lookahead": lookahead,
            "source_hashes": source_hashes,
            "copied_hashes": output_hashes,
        }
        _write(
            target,
            Path("reports", "benchmark-scope.json"),
            json.dumps(receipt, indent=2, sort_keys=True).encode("utf-8"),
        )
    return target
