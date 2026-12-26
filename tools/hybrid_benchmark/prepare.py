"""Prepare the fixed, history-reviewed v2113 sample without invoking a model."""

from dataclasses import asdict
import os
from pathlib import Path
import shutil

from dich_truyen_agent.checkpoints import check_gate, check_orchestrator_gate
from dich_truyen_agent.models import (
    BookGlossary,
    BookState,
    ChapterCatalog,
    CheckpointType,
    OperationStatus,
)
from dich_truyen_agent.storage import sha256_file
from tools.hybrid_benchmark import workspace as ws
from tools.hybrid_benchmark.manifest import (
    default_slices,
    manifest_digest,
    chapter_keys,
)
from tools.hybrid_benchmark.run import _digest, _load, _save

GATE = CheckpointType.CRAWL_APPROVED
SNAPS = Path("checkpoints/glossary-snapshots")
GZ_COUNTS = {"chapter-1470.yaml": 2469, "chapter-1485.yaml": 2495}


def stage_legacy(source: Path, root: Path, specs) -> Path:
    """Upgrade only the missing-catalog legacy approval on a new full raw clone."""
    for rel in (
        "book.yaml",
        "style.yaml",
        "chapters.yaml",
        "state.yaml",
        "crawl-profile.yaml",
        "reports/catalog_intro.txt",
        "reports/source-scope.yaml",
        "checkpoints/crawl-approved.yaml",
        "reports/crawl.yaml",
    ):
        ws._straight(source / rel)
    approval = ws._read(source / "checkpoints/crawl-approved.yaml")
    hashes = approval["evidence_hashes"]
    catalog = ChapterCatalog.model_validate(ws._read(source / "chapters.yaml"))
    count = len(catalog.chapters)
    start = max(s.start for s in specs)
    if (
        ws._read(source / "book.yaml")["book_slug"] != source.name
        or approval.get("scope", "full") != "full"
        or approval["report_path"] != "reports/crawl.yaml"
        or count < max(s.end for s in specs)
        or len(BookState.model_validate(ws._read(source / "state.yaml")).chapters)
        != count
    ):
        raise ValueError("incomplete legacy catalog or approval")
    expected = {"reports/crawl.yaml"}
    for ch in catalog.chapters:
        ws._filename(ch.raw_filename)
        expected.add("raw/" + ch.raw_filename)
        ws._straight(source / "raw" / ch.raw_filename)
    if (
        set(hashes) != expected
        or check_gate(source, GATE).status != OperationStatus.OK
        or not (check_orchestrator_gate(source, GATE).reason or "").startswith(
            "legacy crawl approval missing chapters.yaml"
        )
    ):
        raise ValueError("legacy approval must cover all raw files and report")
    records = ws._prefix(source, count, start)
    if any(
        hashes[f"raw/{ch.raw_filename}"] != rec["raw"]["sha256"]
        for ch, rec in zip(catalog.chapters, records, strict=True)
    ):
        raise ValueError("raw evidence changed")
    target = ws._new_target(source, root, source.name)
    # An explicit end rebuilds the report, blocks warnings, and approves full
    # crawl on the new clone. A null snapshot resets the glossary.
    ws._clone(source, target, start, count, None, records)
    (target / SNAPS).mkdir()
    for name in {s.snapshot for s in specs}:
        ws._filename(name)
        original = ws._straight(source / SNAPS / name)
        shutil.copyfile(original, target / SNAPS / name)
        if sha256_file(original) != sha256_file(target / SNAPS / name):
            raise ValueError("changed snapshot")
    return target


def _evidence(source, specs):
    ws._source(source, specs[0].book)
    records = ws._prefix(source, max(s.end for s in specs), max(s.start for s in specs))
    files = {
        name: sha256_file(ws._straight(source / name))
        for name in (
            "book.yaml",
            "chapters.yaml",
            "state.yaml",
            "style.yaml",
            "checkpoints/crawl-approved.yaml",
            "reports/crawl.yaml",
        )
    }
    snapshots = {}
    for name in {s.snapshot for s in specs}:
        seed = name == "seed-0003.yaml"
        path = ws._straight(source / SNAPS / ("chapter-0003.yaml" if seed else name))
        if seed and not path.exists():
            snapshots[name] = {"reconstruct": True}
            continue
        count = len(BookGlossary.model_validate(ws._read(path)).terms)
        if count != GZ_COUNTS.get(name, count):
            raise ValueError("snapshot count changed")
        snapshots[name] = {"terms": count, "sha256": sha256_file(path)}
    return dict(
        files=files,
        snapshots=snapshots,
        predecessors={
            s.key: records[s.predecessor - 1]["translation"]["sha256"] for s in specs
        },
        raw={
            str(i): records[i - 1]["raw"]["sha256"]
            for _, i in chapter_keys(tuple(specs))
        },
    )


def _annotations(root, slices, evidence):
    labels = _load(root / "labels.json")
    stats = _load(root / "kl-stats.json")
    for rows, expected in (
        (labels, {(slices[-1].book, i) for i in (1515, 1519)}),
        (stats, set(chapter_keys(tuple(s for s in slices if s.group == "kl_eval")))),
    ):
        if (
            len(rows) != len(expected)
            or {(r["book_slug"], r["chapter_id"]) for r in rows} != expected
        ):
            raise ValueError("missing or duplicate source annotation")
        for row in rows:
            if (
                row["source_sha256"]
                != evidence[row["book_slug"]]["raw"][str(row["chapter_id"])]
            ):
                raise ValueError("source annotation hash mismatch")
    if any(
        r["label"] not in {"prose", "author_note"} or not r["reason"].strip()
        for r in labels
    ):
        raise ValueError("invalid author note annotation")
    if any(
        not r["method"].strip() or not 0 <= r["dialogue_ratio"] <= 1 or r["chars"] <= 0
        for r in stats
    ):
        raise ValueError("invalid isolated statistics")
    return dict(labels=labels, stats=stats)


def prepare(books: Path, root: Path):
    books = ws._straight(Path(os.path.abspath(books)))
    ws.check_target(books, root, root / "manifest.json")
    slices = default_slices()
    digest = manifest_digest(slices)
    sources = {}
    evidence = {}
    for book in dict.fromkeys(s.book for s in slices):
        specs = [s for s in slices if s.book == book]
        source = ws._straight(books / book)
        if specs[0].group == "gz_eval":
            ws._straight(source / "checkpoints/crawl-approved.yaml")
            approval = ws._read(source / "checkpoints/crawl-approved.yaml")
            if "chapters.yaml" not in approval["evidence_hashes"]:
                source = stage_legacy(source, root, specs)
        sources[book] = str(source)
        evidence[book] = _evidence(source, specs)
    data = dict(
        slices=[asdict(s) for s in slices],
        manifest_digest=digest,
        sources=sources,
        evidence=evidence,
        **_annotations(root, slices, evidence),
    )
    _save(root / "manifest.json", dict(data, prepared_digest=_digest(data)))
    return data


def read_manifest(root):
    data = _load(root / "manifest.json")
    digest = data.pop("prepared_digest")
    slices = default_slices()
    if (
        digest != _digest(data)
        or data["manifest_digest"] != manifest_digest(slices)
        or data["slices"] != [asdict(s) for s in slices]
        or _annotations(root, slices, data["evidence"])
        != {k: data[k] for k in ("labels", "stats")}
    ):
        raise ValueError("changed preparation evidence")
    sources = {book: ws._straight(Path(path)) for book, path in data["sources"].items()}
    return slices, sources, data


def verify_sources(specs, sources, data):
    """Recheck only the book selected by the CLI."""
    for book in {s.book for s in specs}:
        evidence = data["evidence"][book]
        for name, digest in evidence["files"].items():
            if sha256_file(ws._straight(sources[book] / name)) != digest:
                raise ValueError("changed source metadata")
        for spec in specs:
            if spec.book != book:
                continue
            name = spec.snapshot
            path = ws._straight(
                sources[book]
                / SNAPS
                / ("chapter-0003.yaml" if name == "seed-0003.yaml" else name)
            )
            if evidence["snapshots"][name].get("sha256") != (
                sha256_file(path) if path.exists() else None
            ):
                raise ValueError("changed source snapshot")
