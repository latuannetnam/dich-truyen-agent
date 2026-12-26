"""Create fresh benchmark workspaces from approved historical evidence."""

from collections.abc import Callable
from pathlib import Path
import re
import shutil
import tempfile

import yaml

from dich_truyen_agent.checkpoints import CheckpointType, check_orchestrator_gate
from dich_truyen_agent.models import BookGlossary, OperationStatus
from dich_truyen_agent.storage import sha256_file
from tools.clone_book_benchmark import (
    _filter_glossary_for_start_chapter,
    clone_book_for_benchmark,
)
from tools.hybrid_benchmark.manifest import SliceSpec

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STOP_LIST = "glossary-rejected-candidates.yaml"


def _read(path: Path) -> dict:
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected mapping in {path.name}")
    return value


def _straight(path: Path) -> Path:
    """Reject traversal and redirected ancestors, including Windows junctions."""
    absolute = path.absolute()
    if ".." in absolute.parts or absolute.resolve() != absolute:
        raise ValueError(f"redirected path: {path}")
    return absolute


def _overlap(left: Path, right: Path) -> bool:
    return left.is_relative_to(right) or right.is_relative_to(left)


def check_target(source: Path, root: Path, target: Path) -> Path:
    base = _straight(PROJECT_ROOT / ".tmp-bench")
    root = _straight(root)
    target = _straight(target)
    if (
        not root.is_relative_to(base)
        or target == root
        or not target.is_relative_to(root)
    ):
        raise ValueError("target must be below the benchmark root")
    if _overlap(root, source.resolve()) or _overlap(target, PROJECT_ROOT / "books"):
        raise ValueError("benchmark target overlaps protected data")
    if target.exists() or target.is_symlink():
        raise ValueError("target already exists")
    return target


def _new_target(source: Path, root: Path, key: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", key):
        raise ValueError("invalid workspace name")
    check_target(source, root, root / key)
    root.mkdir(parents=True, exist_ok=True)
    parent = Path(tempfile.mkdtemp(dir=root, prefix=f"{key}-"))
    return check_target(source, root, parent / key)


def _gate(source: Path) -> None:
    result = check_orchestrator_gate(source, CheckpointType.CRAWL_APPROVED)
    if result.status != OperationStatus.OK:
        raise ValueError(f"crawl approval required: {result.reason}")


def _rows(source: Path, filename: str, end: int) -> list[dict]:
    rows = [
        row
        for row in _read(_straight(source / filename))["chapters"]
        if row["chapter_id"] <= end
    ]
    if [row["chapter_id"] for row in rows] != list(range(1, end + 1)):
        raise ValueError(f"incomplete or unordered chapter prefix in {filename}")
    return rows


def _filename(filename: str) -> None:
    if not filename or Path(filename).name != filename or Path(filename).drive:
        raise ValueError("unsafe chapter filename")


def _record(source: Path, record: dict, folder: str, filename: str) -> Path:
    _filename(filename)
    rel = Path(folder) / filename
    if (
        record.get("status") != "completed"
        or Path(record.get("canonical_path") or "") != rel
    ):
        raise ValueError(f"expected completed chapter at {rel}")
    file = _straight(source / rel)
    if not file.is_file() or sha256_file(file) != record.get("sha256"):
        raise ValueError(f"chapter hash mismatch for {rel}")
    return file


def _prefix(source: Path, end: int, start: int) -> list[dict]:
    catalog = _rows(source, "chapters.yaml", end)
    state = _rows(source, "state.yaml", end)
    for entry, row in zip(catalog, state, strict=True):
        _filename(entry["translation_filename"])
        _record(source, row["raw"], "raw", entry["raw_filename"])
        if row["chapter_id"] < start:
            _record(
                source,
                row["translation"],
                "translations",
                entry["translation_filename"],
            )
    return state


def _source(source: Path, book: str) -> None:
    _straight(source)
    for rel in (
        "book.yaml",
        "style.yaml",
        "crawl-profile.yaml",
        "reports/catalog_intro.txt",
        "checkpoints/crawl-approved.yaml",
        "reports/crawl.yaml",
        "reports/source-scope.yaml",
    ):
        _straight(source / rel)
    if _read(source / "book.yaml")["book_slug"] != book:
        raise ValueError("source book does not match slice")
    if not (source / "style.yaml").is_file():
        raise ValueError("missing source style")
    _gate(source)


def _clone(
    source: Path,
    target: Path,
    start: int,
    end: int,
    snapshot: Path | None,
    source_records: list[dict],
) -> None:
    clone_book_for_benchmark(
        source,
        target,
        target.name,
        reset_glossary=snapshot is None,
        start_chapter=start,
        end_chapter=end,
        glossary_snapshot=snapshot,
        require_new=True,
    )
    _gate(target)
    copied = _prefix(target, end, start)
    for expected, actual in zip(source_records, copied, strict=True):
        fields = ("raw", "translation") if expected["chapter_id"] < start else ("raw",)
        for field in fields:
            if actual[field]["sha256"] != expected[field]["sha256"]:
                raise ValueError(
                    f"chapter {expected['chapter_id']} {field} changed during clone"
                )
    if sha256_file(target / "style.yaml") != sha256_file(source / "style.yaml"):
        raise ValueError("style mismatch")


def bootstrap_seed(
    source: Path, root: Path, run_native: Callable[[Path], None]
) -> Path:
    """Run the native seed translation once and bind its inputs and promoted outputs."""
    book = _read(_straight(source / "book.yaml"))["book_slug"]
    _source(source, book)
    source_records = _prefix(source, 3, 1)
    target = _new_target(source, root, "seed")
    _clone(source, target, 1, 3, None, source_records)
    run_native(target)
    _gate(target)
    records = _prefix(target, 3, 4)
    snapshot = target / "seed-0003.yaml"
    glossary = _straight(target / "glossary.yaml")
    BookGlossary.model_validate(_read(glossary))
    with snapshot.open("xb") as dest:
        dest.write(glossary.read_bytes())
    stop = _straight(target / STOP_LIST)
    evidence = {
        "book": book,
        "stop_list": sha256_file(stop) if stop.is_file() else None,
        "glossary": sha256_file(snapshot),
        "raw": [r["raw"]["sha256"] for r in records],
        "translations": [r["translation"]["sha256"] for r in records],
    }
    with (target / "seed-evidence.yaml").open("x", encoding="utf-8") as dest:
        yaml.safe_dump(evidence, dest)
    return snapshot


def prepare_slice(source: Path, root: Path, spec: SliceSpec, snapshot: Path) -> Path:
    """Create a private slice; reconstructed seeds are taken from their frozen clone."""
    if not 1 < spec.start <= spec.end:
        raise ValueError("invalid chapter range")
    _source(source, spec.book)
    snapshot = _straight(snapshot)
    reconstructed = spec.snapshot == "seed-0003.yaml" and snapshot.name == spec.snapshot
    historical = (
        "chapter-0003.yaml" if spec.snapshot == "seed-0003.yaml" else spec.snapshot
    )
    match = re.fullmatch(r"chapter-([0-9]+)\.yaml", historical)
    if not match or not 0 < int(match[1]) < spec.start:
        raise ValueError("invalid snapshot chapter")
    if reconstructed:
        if spec.start != 4 or not snapshot.is_relative_to(
            _straight(PROJECT_ROOT / ".tmp-bench")
        ):
            raise ValueError("invalid reconstructed seed")
    elif snapshot != _straight(
        source / "checkpoints" / "glossary-snapshots" / historical
    ):
        raise ValueError("expected historical glossary snapshot from this book")
    glossary = _read(snapshot)
    BookGlossary.model_validate(glossary)
    start = 1 if reconstructed else spec.start
    records = _prefix(source, spec.end, start)
    if reconstructed:
        seed = snapshot.parent
        seeds = _prefix(seed, 3, 4)
        evidence = _read(_straight(seed / "seed-evidence.yaml"))
        stop = _straight(seed / STOP_LIST)
        if evidence != {
            "book": spec.book,
            "stop_list": sha256_file(stop) if stop.is_file() else None,
            "glossary": sha256_file(snapshot),
            "raw": [r["raw"]["sha256"] for r in records[:3]],
            "translations": [r["translation"]["sha256"] for r in seeds],
        } or any(
            a["raw"]["sha256"] != b["raw"]["sha256"]
            for a, b in zip(seeds, records[:3], strict=True)
        ):
            raise ValueError("reconstructed seed evidence changed")
    target = _new_target(source, root, spec.key)
    _clone(source, target, start, spec.end, snapshot, records)
    expected = _filter_glossary_for_start_chapter(glossary, spec.start)
    if reconstructed:
        copied_stop = _straight(target / STOP_LIST)
        if evidence["stop_list"] is None:
            if copied_stop.exists() or stop.exists():
                raise ValueError("unexpected seed stop-list")
        else:
            shutil.copy2(stop, copied_stop)
            if sha256_file(copied_stop) != evidence["stop_list"]:
                raise ValueError("copied seed stop-list hash mismatch")
        state = _read(target / "state.yaml")
        for src, dst in zip(seeds, state["chapters"][:3], strict=True):
            record = src["translation"]
            rel = record["canonical_path"]
            shutil.copy2(seed / rel, target / rel)
            dst["translation"] = record
        (target / "state.yaml").write_text(yaml.safe_dump(state), encoding="utf-8")
        (target / "glossary.yaml").write_text(
            yaml.safe_dump(expected, allow_unicode=True), encoding="utf-8"
        )
        _prefix(target, spec.end, spec.start)
    if _read(target / "glossary.yaml") != expected:
        raise ValueError("filtered glossary mismatch")
    return target
